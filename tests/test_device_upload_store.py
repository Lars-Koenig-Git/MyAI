import hashlib
from pathlib import Path

import test_assistant_credentials  # configures the synthetic import settings and synthetic database settings
from myai.app.device_upload_store import DeviceUploadStore
from myai.engine import upload_handler
from myai.engine.upload_handler import UploadHandler


def ref(ident, data=b'hello', name='hello.txt'):
    return {
        'attachment_id': ident,
        'name': name,
        'mime': 'text/plain',
        'size': len(data),
        'checksum_sha256': hashlib.sha256(data).hexdigest(),
    }


def test_import_alias_owner_and_corruption(tmp_path):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    store = DeviceUploadStore(handler)
    a, b = ref('a' * 32 + '.txt'), ref('b' * 32 + '.txt')
    assert store.import_file('alice', a, b'hello')
    assert store.import_file('alice', b, b'hello')
    assert store.import_file('alice', b, b'hello')
    assert store.read('alice', b) == b'hello'
    assert store.available('alice', b)
    assert not store.available('bob', b)
    assert not store.import_file('bob', b, b'hello')
    reserved = handler.resolve_upload(b['attachment_id'], owner='alice')
    assert reserved['id'] == b['attachment_id']
    row = next(iter(handler._load_upload_index().values()))
    assert row['id'] == a['attachment_id']
    assert reserved['path'] == row['path']
    assert row['aliases'] == [b['attachment_id']]
    Path(row['path']).write_bytes(b'other')
    assert store.read('alice', b) is None
    assert not store.import_file('alice', b, b'other')
    assert store.import_file('alice', b, b'hello')
    assert Path(row['path']).read_bytes() == b'hello'
    assert store.available('alice', a)


def test_a_table_arrives_although_windows_calls_it_an_excel_file(tmp_path, monkeypatch):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    monkeypatch.setattr(upload_handler.mimetypes, 'guess_type', lambda name: ('application/vnd.ms-excel', None))
    table = {**ref('e' * 32 + '.csv', b'Datum;Betrag\n', 'kasse.csv'), 'mime': 'text/csv'}
    assert DeviceUploadStore(handler).import_file('alice', table, b'Datum;Betrag\n')


def test_reject_bad_metadata_and_symlink(tmp_path):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    store = DeviceUploadStore(handler)
    a = ref('c' * 32 + '.txt')
    assert not store.import_file('', a, b'hello')
    assert not store.import_file('alice', {**a, 'mime': 'image/png'}, b'hello')
    assert not store.import_file('alice', a, b'wrong')
    assert store.import_file('alice', a, b'hello')
    row = next(iter(handler._load_upload_index().values()))
    path = Path(row['path'])
    other = tmp_path / 'other'
    other.write_bytes(b'hello')
    path.unlink()
    path.symlink_to(other)
    assert not store.available('alice', a)
    assert store.read('alice', a) is None


def test_reservation_protects_a_file_after_cleanup_already_scanned_references(tmp_path):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    store = DeviceUploadStore(handler)
    kept, expired = ref('d' * 32 + '.txt'), ref('e' * 32 + '.txt', b'other')
    assert store.import_file('alice', kept, b'hello')
    assert store.import_file('alice', expired, b'other')
    stale = Path(handler.upload_dir) / '2000' / '01' / '01'
    stale.mkdir(parents=True)
    index = handler._load_upload_index()
    for row in index.values():
        target = stale / row['id']
        Path(row['path']).rename(target)
        row['path'] = str(target)
        for field in ('last_accessed', 'created_at', 'uploaded_at'):
            row[field] = '2000-01-01T00:00:00'
    handler._atomic_write_json(str(Path(handler.upload_dir) / 'uploads.json'), index, sync_backup=True)

    # These are the empty reference scan results from before the new sync write.
    referenced_ids, referenced_hashes = set(), set()
    assert store.reserve('alice', kept)
    assert handler.cleanup_old_uploads(referenced_ids, referenced_hashes) == 1
    assert store.available('alice', kept)
    assert not store.available('alice', expired)


def test_document_reference_alias_missing_bytes_and_repair(tmp_path):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    store = DeviceUploadStore(handler)
    data = b'synthetic png bytes'
    a = {**ref('d' * 32 + '.png', data, 'photo.png'), 'mime': 'image/png'}
    b = {**a, 'attachment_id': 'e' * 32 + '.png'}
    assert store.import_file('alice', a, data)
    assert store.import_file('alice', b, data)
    expected = {
        'type': 'attachment_ref',
        'attachment_id': b['attachment_id'],
        'name': b['attachment_id'],
        'mime': 'image/png',
        'size': len(data),
        'checksum_sha256': hashlib.sha256(data).hexdigest(),
    }
    assert store.document_reference('alice', b['attachment_id']) == expected
    assert store.document_reference('alice', a['attachment_id']) == {
        **expected,
        'attachment_id': a['attachment_id'],
        'name': a['attachment_id'],
    }
    assert store.document_reference('bob', b['attachment_id']) is None
    row = next(iter(handler._load_upload_index().values()))
    path = Path(row['path'])
    path.unlink()
    assert store.document_reference('alice', b['attachment_id']) == expected
    assert not store.available('alice', expected)
    assert store.read('alice', expected) is None
    assert store.import_file('alice', expected, data)
    assert store.read('alice', expected) == data
    path.unlink()
    path.symlink_to(tmp_path / 'elsewhere')
    assert store.document_reference('alice', b['attachment_id']) is None


def test_document_reference_rejects_conflicting_or_unsafe_metadata(tmp_path):
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    store = DeviceUploadStore(handler)
    data = b'synthetic pdf bytes'
    a = {**ref('f' * 32 + '.pdf', data, 'file.pdf'), 'mime': 'application/pdf'}
    assert store.import_file('alice', a, data)
    index = handler._load_upload_index()
    key, row = next(iter(index.items()))
    index_path = str(Path(handler.upload_dir) / 'uploads.json')

    def write(value):
        handler._atomic_write_json(index_path, value, sync_backup=True)

    assert store.document_reference('alice', a['attachment_id']) is not None
    assert store.document_reference('alice', 'invalid.pdf') is None
    unsafe_id = 'f' * 32 + '.exe'
    write({key: {**row, 'aliases': [unsafe_id]}})
    assert store.document_reference('alice', unsafe_id) is None
    for changes in (
        {'checksum_sha256': '0' * 64},
        {'size': True},
        {'mime': 'text/plain'},
        {'mime': 'image/svg+xml'},
        {'aliases': ['invalid']},
    ):
        write({key: {**row, **changes}})
        assert store.document_reference('alice', a['attachment_id']) is None
    write({key: row, 'duplicate': dict(row)})
    assert store.document_reference('alice', a['attachment_id']) is None
