import hashlib
from datetime import datetime
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configure the synthetic import settings
from myai.base.database import GalleryAlbum, GalleryImage, Session
from myai.app import device_gallery_records as records
from myai.app.device_gallery_files import DeviceGalleryFiles, _attachment_id


@pytest.fixture
def gallery(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "test.sqlite"}')
    for table in (Session.__table__, GalleryAlbum.__table__, GalleryImage.__table__):
        table.create(engine)
    sessions = sessionmaker(bind=engine)
    yield sessions, DeviceGalleryFiles(sessions, tmp_path / 'gallery')
    engine.dispose()


def _png(color='blue'):
    png = BytesIO()
    Image.new('RGB', (3, 2), color).save(png, format='PNG')
    return png.getvalue()


def _file(identifier, data):
    attachment_id = _attachment_id(identifier)
    return {
        'type': 'attachment_ref',
        'attachment_id': attachment_id,
        'gallery_id': identifier,
        'name': f'{attachment_id}.png',
        'mime': 'image/png',
        'size': len(data),
        'checksum_sha256': hashlib.sha256(data).hexdigest(),
    }


def _image(identifier='photo', album_id=None, *, data=None):
    return {
        'id': identifier,
        'kind': 'gallery',
        'values': {
            'prompt': 'Über dem See',
            'caption': None,
            'model': 'local',
            'size': None,
            'quality': None,
            'tags': 'See, Reise',
            'ai_tags': None,
            'album_id': album_id,
            'is_active': True,
            'favorite': True,
            'taken_at': '2026-01-01T00:00:00',
            'camera_make': 'Test',
            'camera_model': 'Kamera',
            'gps_lat': '1.000000',
            'gps_lng': '-2.000000',
            'width': 3,
            'height': 2,
            'created_at': '2026-01-01T00:00:00',
            'updated_at': '2026-01-02T00:00:00',
            'file': _file(identifier, _png() if data is None else data),
        },
    }


def _album(identifier='album', cover_id=None):
    return {
        'id': identifier,
        'kind': 'gallery_album',
        'values': {
            'name': 'Reise',
            'description': None,
            'cover_id': cover_id,
            'created_at': '2026-01-01T00:00:00',
            'updated_at': '2026-01-02T00:00:00',
        },
    }


def _changed(record, **values):
    return {**record, 'values': {**record['values'], **values}}


def _apply(db, store, before, after, **kwargs):
    return records.apply_change(db, 'owner', before, after, gallery_store=store, **kwargs)


def _export(db, store, family='gallery', **kwargs):
    return records.export_with_blocked(db, 'owner', limit=10, family=family, gallery_store=store, **kwargs)


def test_cover_and_membership_round_trip_preserves_metadata_and_exact_before(gallery):
    sessions, store = gallery
    image = _image(album_id='album')
    album = _album(cover_id='photo')
    assert store.import_file('owner', image['values']['file'], _png())
    with sessions.begin() as db:
        assert not _apply(db, store, None, image)
        assert not _apply(db, store, None, album)
        assert _apply(db, store, None, album, defer_cover=True)
        assert not records.covers_valid(db, 'owner', [album], gallery_store=store)
        assert _apply(db, store, None, image)
        assert records.covers_valid(db, 'owner', [album, image], gallery_store=store)
    with sessions.begin() as db:
        assert _export(db, store) == ([image], [])
        assert _export(db, store, 'gallery_album') == ([album], [])
        row = db.get(GalleryImage, 'photo')
        assert row.filename != image['values']['file']['name']
        assert row.file_hash == image['values']['file']['checksum_sha256']
        assert row.file_size == image['values']['file']['size']
        changed = _changed(image, caption='Beschriftung')
        assert _apply(db, store, image, changed)
        assert _export(db, store) == ([changed], [])
        assert not _apply(db, store, image, _changed(image, favorite=False))
        assert not _apply(db, store, album, None)
        assert _apply(db, store, changed, _changed(changed, album_id=None))
        assert _apply(db, store, album, None)


def test_detects_local_replacement_and_uses_staged_bytes_only(gallery):
    sessions, store = gallery
    image = _image()
    replacement_bytes = _png('red')
    replacement = _changed(image, file=_file(image['id'], replacement_bytes))
    with sessions.begin() as db:
        assert not _apply(db, store, None, image)
    assert store.import_file('owner', image['values']['file'], _png())
    with sessions.begin() as db:
        assert _apply(db, store, None, image)
    with sessions.begin() as db:
        assert not _apply(db, store, image, replacement)
    assert store.import_file('owner', replacement['values']['file'], replacement_bytes)
    with sessions() as db:
        assert _apply(db, store, image, replacement)
        assert _export(db, store) == ([replacement], [])
        db.rollback()
    with sessions() as db:
        assert _export(db, store) == ([image], [])
        file = store.staging_root / db.get(GalleryImage, 'photo').filename
        file.write_bytes(replacement_bytes)
        assert _export(db, store) == ([replacement], [])
        assert not _apply(db, store, image, _changed(image, caption='Stale'))


def test_soft_deletion_survives_missing_bytes_and_fresh_peer(gallery):
    sessions, store = gallery
    image = _image()
    inactive = _changed(image, is_active=False, file=None)
    assert store.import_file('owner', image['values']['file'], _png())
    with sessions.begin() as db:
        assert _apply(db, store, None, image)
        filename = db.get(GalleryImage, 'photo').filename
        assert not _apply(db, store, image, None)
        assert _apply(db, store, image, inactive)
        assert db.get(GalleryImage, 'photo').filename == filename
    (store.staging_root / filename).unlink()
    with sessions.begin() as db:
        assert _export(db, store) == ([inactive], [])
        assert not _apply(db, store, image, _changed(image, favorite=False))
        assert not _apply(db, store, inactive, image)
        tombstone = _changed(_image('fresh'), is_active=False, file=None)
        assert _apply(db, store, None, tombstone)
        assert not (store.staging_root / db.get(GalleryImage, 'fresh').filename).exists()
        assert _apply(db, store, None, _album(cover_id='photo'))
        assert _export(db, store) == ([tombstone, inactive], [])
    assert store.import_file('owner', image['values']['file'], _png())
    with sessions.begin() as db:
        assert _apply(db, store, inactive, image)
        assert db.get(GalleryImage, 'photo').is_active is True


def test_foreign_ownership_and_chat_links_hold_deletions_and_names(gallery, monkeypatch):
    sessions, store = gallery
    with sessions.begin() as db:
        db.add_all(
            [
                Session(id='session', owner='owner', name='Chat', model='local', endpoint_url='', headers={}),
                GalleryAlbum(id='foreign_album', owner='other', name='Reise'),
                GalleryAlbum(id='foreign_cover', owner='other', name='Existing', cover_id='fresh'),
                GalleryAlbum(id='album', owner='owner', name='Reise'),
                GalleryAlbum(id='unsafe_cover', owner='owner', name='Existing', cover_id='foreign'),
            ]
        )
        db.flush()
        db.add_all(
            [
                GalleryImage(id='foreign', owner='other', filename='blocked.png', album_id='album'),
                GalleryImage(id='chat', owner='owner', filename='chat.png', session_id='session'),
                GalleryImage(id='local_missing', owner='owner', filename='missing.png'),
                GalleryImage(id='foreign_member', owner='owner', filename='member.png', album_id='foreign_album'),
            ]
        )
    with sessions.begin() as db:
        assert records.identifiers(db, 'owner', limit=10, family='gallery') == [
            'chat',
            'foreign_member',
            'local_missing',
        ]
        assert _export(db, store, known_ids=['foreign', 'absent']) == (
            [],
            ['chat', 'foreign', 'foreign_member', 'local_missing'],
        )
        albums, blocked = _export(db, store, 'gallery_album', known_ids=['foreign_album'])
        assert [record['id'] for record in albums] == ['album']
        assert blocked == ['foreign_album', 'unsafe_cover']
        assert not _apply(db, store, albums[0], None)
        assert not _apply(db, store, None, _album('foreign_album'))
        assert not _apply(db, store, None, _album('new_album', cover_id='foreign'), defer_cover=True)
        assert not _apply(db, store, None, _album('new_album', cover_id='chat'), defer_cover=True)
        assert not _apply(db, store, None, _image('fresh'))
        assert not _apply(db, store, None, _image('new', album_id='foreign_album'))
        monkeypatch.setattr(store, 'filename', lambda owner, ref, *, db: 'blocked.png')
        assert not _apply(db, store, None, _image('new'))
        assert db.get(GalleryImage, 'foreign').owner == 'other'


def test_budget_rotates_album_records_and_rejects_invalid_wire_fields(gallery):
    sessions, store = gallery
    with sessions.begin() as db:
        for identifier in ('one', 'two'):
            db.add(
                GalleryAlbum(
                    id=identifier,
                    owner='owner',
                    name='Same',
                    created_at=datetime(2026, 1, 1),
                    updated_at=datetime(2026, 1, 2),
                )
            )
    with sessions() as db:
        albums, blocked = _export(db, store, 'gallery_album', byte_budget=200, priority=['two'])
        assert [record['id'] for record in albums] == ['two']
        assert blocked == ['one']
        assert _export(db, store, 'gallery_album', byte_budget=0) == ([], ['one', 'two'])
        with pytest.raises(ValueError):
            records.identifiers(db, 'owner', limit=1, family='gallery_album')

    original = _image()
    for bad in (
        _changed(original, file=None),
        _changed(original, is_active=False),
        _changed(original, file=_file('another', _png())),
        _changed(original, file={**original['values']['file'], 'name': 'legacy.png'}),
        _changed(original, is_active=1),
        _changed(original, width=True),
        _changed(original, session_id='../local'),
        _changed(original, album_id='../private'),
        _changed(original, updated_at='2026-01-02T00:00:00+00:00'),
        _changed(_album(), name=' '),
        _changed(_album(), cover_id='../private'),
    ):
        with pytest.raises(ValueError):
            records.normalize(bad)


def test_linked_image_round_trip_cover_and_tombstone(gallery):
    sessions, store = gallery
    image = _changed(_image(), session_id='chat')
    album = _album(cover_id='photo')
    tombstone = _changed(image, is_active=False, file=None)
    detached = {**tombstone, 'values': {k: v for k, v in tombstone['values'].items() if k != 'session_id'}}
    assert store.import_file('owner', image['values']['file'], _png())
    with sessions.begin() as db:
        db.add(Session(id='chat', owner='owner', name='Chat', model='local', endpoint_url='', headers={}))
        db.flush()
        assert _apply(db, store, None, image)
        assert _export(db, store) == ([image], [])
        assert _apply(db, store, None, album)
        assert records.covers_valid(db, 'owner', [album], gallery_store=store)
        assert _apply(db, store, image, tombstone)
        assert _export(db, store) == ([tombstone], [])
        assert not _apply(db, store, image, detached)
        assert _apply(db, store, tombstone, detached)
        assert db.get(GalleryImage, 'photo').session_id is None
        assert _export(db, store) == ([detached], [])


def test_linked_images_require_existing_owned_nonprivate_chat(gallery):
    sessions, store = gallery
    assert store.import_file('owner', _image()['values']['file'], _png())
    with sessions.begin() as db:
        db.add_all(
            [
                Session(id='foreign', owner='other', name='Chat', model='local', endpoint_url='', headers={}),
                Session(id='private', owner='owner', name=' Incognito ', model='local', endpoint_url='', headers={}),
            ]
        )
        db.flush()
        for chat in ('foreign', 'private', 'absent'):
            image = _changed(_image(), session_id=chat)
            assert not _apply(db, store, None, image)
            tombstone = _changed(image, is_active=False, file=None)
            assert not _apply(db, store, None, tombstone)
        db.add_all(
            [
                GalleryImage(id='foreign_row', owner='other', filename='foreign.png', session_id='foreign'),
                GalleryImage(
                    id='private_row', owner='owner', filename='private.png', session_id='private', is_active=False
                ),
            ]
        )
        db.flush()
        assert _export(db, store, known_ids=['foreign_row']) == (
            [],
            ['foreign_row', 'private_row'],
        )
        assert not _apply(db, store, None, _changed(_image('foreign_row'), session_id='foreign'))


def test_optional_chat_link_wire_validation_and_standalone_stability():
    image = _image()
    assert records.normalize(image) == records.normalize(image) == image
    for invalid in (None, '', '../escape', '.', 42):
        with pytest.raises(ValueError):
            records.normalize(_changed(image, session_id=invalid))
    assert records.normalize(_changed(image, session_id='chat'))['values']['session_id'] == 'chat'
    with pytest.raises(ValueError):
        records.normalize(_changed(_album(), session_id='chat'))
