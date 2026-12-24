import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # Load the modules with synthetic storage settings.
from myai.base.database import Base, GalleryImage
from myai.app import brain_json, device_gallery_files
from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES
from myai.app.device_gallery_files import DeviceGalleryFiles, is_device_gallery_filename, normalize_gallery_ref


PNG = b'\x89PNG\r\n\x1a\n' + b'synthetic raster payload'
JPEG = b'\xff\xd8\xff' + b'synthetic raster payload'
GIF = b'GIF89a' + b'synthetic raster payload'
WEBP = b'RIFF\x10\x00\x00\x00WEBPVP8 ' + b'synthetic raster payload'


@pytest.fixture
def device(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "synthetic.sqlite"}')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    root = tmp_path / 'generated_images'
    store = DeviceGalleryFiles(sessions, root)
    yield store, sessions, root
    engine.dispose()


def reference(store, root, data=PNG, *, identifier='gallery-1', filename='abcd1234.png'):
    root.mkdir(exist_ok=True)
    (root / filename).write_bytes(data)
    return store.reference('alice', GalleryImage(id=identifier, filename=filename, owner='alice', is_active=True))


@pytest.mark.parametrize(
    ('data', 'mime', 'extension'),
    [
        (PNG, 'image/png', 'png'),
        (JPEG, 'image/jpeg', 'jpg'),
        (GIF, 'image/gif', 'gif'),
        (WEBP, 'image/webp', 'webp'),
    ],
)
def test_reference_uses_actual_bytes_and_a_portable_gallery_identity(device, data, mime, extension):
    store, _, root = device
    ref = reference(store, root, data)
    assert ref == normalize_gallery_ref(ref)
    assert ref['gallery_id'] == 'gallery-1'
    assert len(ref['attachment_id']) == 32
    assert ref['name'] == f"{ref['attachment_id']}.{extension}"
    assert ref['mime'] == mime
    assert ref['size'] == len(data)
    assert ref['checksum_sha256'] == hashlib.sha256(data).hexdigest()
    assert ref == reference(store, root, data, filename='dcba4321.png')
    assert ref['attachment_id'] != reference(store, root, data, identifier='gallery-2')['attachment_id']


def test_read_checks_the_active_owner_and_exact_current_revision(device):
    store, sessions, root = device
    before = reference(store, root)
    with sessions.begin() as db:
        db.add(GalleryImage(id=before['gallery_id'], filename='abcd1234.png', owner='alice', is_active=True))
    assert store.read('alice', before) == PNG
    assert store.filename('alice', before) == 'abcd1234.png'
    assert not store.available('bob', before)
    assert not store.import_file('bob', before, PNG)
    assert store.read('bob', before) is None
    after = reference(store, root, JPEG, filename='dcba4321.png')
    assert after['attachment_id'] == before['attachment_id']
    assert store.import_file('alice', after, JPEG)
    assert store.read('alice', after) is None
    assert store.read('alice', before) == PNG
    staged = store.filename('alice', after)
    assert is_device_gallery_filename(staged)
    with sessions.begin() as db:
        row = db.get(GalleryImage, before['gallery_id'])
        assert row.filename == 'abcd1234.png'
        row.filename = staged
    assert store.read('alice', after) == JPEG
    assert store.read('alice', before) is None
    with sessions.begin() as db:
        db.get(GalleryImage, before['gallery_id']).is_active = False
    assert store.read('alice', after) is None


def test_staging_private_protected_bytes_is_atomic_and_repeatable(device, monkeypatch):
    store, sessions, root = device
    ref = reference(store, root)
    (root / 'abcd1234.png').unlink()
    root.rmdir()
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    brain_json.configure(root.parent, b'a' * 32)

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(lambda _: store.import_file('alice', ref, PNG), range(2))) == [True, True]
    assert store.import_file('bob', ref, PNG)
    assert store.reserve('alice', ref)
    alice = store.filename('alice', ref)
    bob = store.filename('bob', ref)
    assert is_device_gallery_filename(alice) and is_device_gallery_filename(bob) and alice != bob
    assert sorted(path.name for path in root.iterdir() if path.is_file()) == sorted((alice, bob))
    assert not store.available('charlie', ref)
    assert store.read('alice', ref) is None
    encrypted = (root / alice).read_bytes()
    assert encrypted.startswith(brain_json.MAGIC) and PNG not in encrypted
    assert store.import_file('alice', ref, PNG)
    assert (root / alice).read_bytes() == encrypted
    with sessions.begin() as db:
        assert db.get(GalleryImage, ref['gallery_id']) is None
        db.add(
            GalleryImage(
                id=ref['gallery_id'], filename=store.filename('alice', ref, db=db), owner='alice', is_active=True
            )
        )
    assert store.read('alice', ref) == PNG
    assert store.filename('bob', ref) is None


def test_wrong_bytes_names_and_existing_other_bindings_are_refused(device):
    store, sessions, root = device
    ref = reference(store, root)
    assert not store.import_file('alice', {**ref, 'gallery_id': 'gallery-other'}, PNG)
    assert not store.import_file('alice', {**ref, 'name': 'arbitrary.png'}, PNG)
    assert not store.import_file('alice', {**ref, 'width': 10}, PNG)
    fake = b'<svg>unsafe</svg>'
    assert not store.import_file(
        'alice', {**ref, 'size': len(fake), 'checksum_sha256': hashlib.sha256(fake).hexdigest()}, fake
    )
    assert store.import_file('alice', ref, PNG)
    staged = store.filename('alice', ref)
    path = root / staged
    with sessions.begin() as db:
        db.add(GalleryImage(id='another', owner='bob', filename=staged, is_active=True))
    assert not store.import_file('alice', ref, PNG)
    assert store.filename('alice', ref) is None
    with sessions.begin() as db:
        db.delete(db.get(GalleryImage, 'another'))
    path.write_bytes(b'preexisting unrelated data')
    assert not store.import_file('alice', ref, PNG)
    assert path.read_bytes() == b'preexisting unrelated data'


def test_reference_cache_tracks_byte_changes_and_returns_an_isolated_record(device, monkeypatch):
    store, _, root = device
    ref = reference(store, root, filename='Legacy-Photo.PNG')
    read = store._read_file
    calls = []

    def counted(name):
        calls.append(name)
        return read(name)

    monkeypatch.setattr(store, '_read_file', counted)
    row = GalleryImage(id=ref['gallery_id'], filename='Legacy-Photo.PNG', owner='alice', is_active=True)
    store.reference('alice', row)['checksum_sha256'] = 'untrusted edit'
    assert store.reference('alice', row) == ref
    assert not calls
    path = root / row.filename
    path.write_bytes(PNG[:-1] + b'x')
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
    assert store.reference('alice', row)['checksum_sha256'] != ref['checksum_sha256']
    assert calls == [row.filename]


def test_prunes_only_expired_prepared_copies_without_a_gallery_binding(device):
    store, sessions, root = device
    old, live, fresh = (reference(store, root, identifier=key) for key in ('old', 'live', 'fresh'))
    older = time.time() - 4 * 86400
    unmanaged = root / ('a11a' + 'f' * 60 + '.png')
    unmanaged.write_bytes(PNG)
    os.utime(unmanaged, (older, older))
    for ref in (old, live, fresh):
        assert store.import_file('alice', ref, PNG)
    old_file, live_file, fresh_file = (root / store.filename('alice', ref) for ref in (old, live, fresh))
    for file in (old_file, live_file):
        os.utime(file, (older, older))
    with sessions.begin() as db:
        db.add(GalleryImage(id=live['gallery_id'], filename=live_file.name, owner='alice', is_active=True))
    store.prune_abandoned()
    assert not old_file.exists()
    assert all(path.read_bytes() == PNG for path in (live_file, fresh_file, unmanaged))


def test_interrupted_directory_flush_blocks_binding_until_retry(device, monkeypatch):
    store, _, root = device
    ref = reference(store, root)

    def failure(_path):
        raise OSError('directory sync interrupted')

    with monkeypatch.context() as patch:
        patch.setattr(device_gallery_files, '_sync_dir', failure)
        assert not store.import_file('alice', ref, PNG)
        assert not store.available('alice', ref)
        (staged,) = [path for path in root.iterdir() if is_device_gallery_filename(path.name)]
        assert staged.read_bytes() == PNG
    assert store.filename('alice', ref) == staged.name
    assert store.import_file('alice', ref, PNG)
    assert store.read('alice', ref) is None


def test_nonregular_unbounded_and_unsupported_sources_are_refused(device, tmp_path):
    store, _, root = device
    assert reference(store, root, b'plain text') is None
    assert reference(store, root, PNG.ljust(MAX_ATTACHMENT_BYTES + 1, b'x')) is None
    row = GalleryImage(id='gallery-1', filename='abcd1234.png', owner='alice', is_active=True)
    path = root / row.filename
    path.unlink()
    path.mkdir()
    assert store.reference('alice', row) is None
    path.rmdir()
    other = tmp_path / 'other.png'
    other.write_bytes(PNG)
    try:
        path.symlink_to(other)
    except (NotImplementedError, OSError):
        pytest.skip('symlink creation is unavailable')
    assert store.reference('alice', row) is None
    row.filename = '../other.png'
    assert store.reference('alice', row) is None
    row.filename = 'abcd1234.png'
    path.unlink()
    path.write_bytes(PNG)
    assert store.reference('bob', row) is None
    row.is_active = False
    assert store.reference('alice', row) is None
    row.is_active = True
    renamed = tmp_path / 'renamed'
    root.rename(renamed)
    root.symlink_to(renamed, target_is_directory=True)
    assert store.reference('alice', row) is None


def test_discard_only_unreferenced_managed_files(device):
    store, sessions, root = device
    ref = reference(store, root)
    assert store.import_file('alice', ref, PNG)
    filename = store.filename('alice', ref)
    with sessions.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        db.add(GalleryImage(id=ref['gallery_id'], owner='alice', filename=filename, is_active=True))
        db.flush()
        assert not store.discard_retired(db, 'alice', filename)
        assert not store.discard_retired(db, 'alice', 'abcd1234.png')
    with sessions.begin() as db:
        db.get(GalleryImage, ref['gallery_id']).is_active = False
    with sessions.begin() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        assert not store.discard_retired(db, 'bob', filename)
        assert store.discard_retired(db, 'alice', filename)
    assert not os.path.lexists(root / filename)
    assert (root / 'abcd1234.png').read_bytes() == PNG
