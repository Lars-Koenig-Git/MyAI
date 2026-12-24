"""Sicherung als Datei: the Drive envelope as a download, checked and restored from an upload."""

import json
import struct
from pathlib import Path
from runpy import run_path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_assistant_credentials  # noqa: F401  (only the established synthetic import setup)
from myai.app import backup_crypto, backup_routes
from myai.app.backup_gate import BackupGateMiddleware
from myai.base.database import ChatMessage, Document, Note, Project, Session
from myai import backup_archive
from test_backup_files import SOURCE_OWNER, UPLOAD_ID
from test_backup_integration import DOC_ID, PASSWORD, stores  # noqa: F401  (stores is a fixture)

BACKUP = '/api/myai/assistant/backup'
TARGET_OWNER = 'restored-user'


@pytest.fixture
def client(stores):  # noqa: F811
    state, target, factory, gate = stores
    owner = {'name': SOURCE_OWNER}
    app = FastAPI()
    app.include_router(backup_routes.router)

    @app.middleware('http')
    async def synthetic_user(request, call_next):
        request.state.current_user = owner['name']
        return await call_next(request)

    with TestClient(app, base_url='http://127.0.0.1:8765') as http:
        yield http, owner, stores


def upload(fields, frame):
    head = json.dumps(fields).encode()
    return struct.pack('>I', len(head)) + head + frame


def save(http):
    response = http.post(BACKUP + '/file', json={'password': PASSWORD, 'confirm_password': PASSWORD})
    assert response.status_code == 200, response.text
    return response


def to_target(owner, state, target, factory):
    owner['name'] = TARGET_OWNER
    state.update(directory=target, factory=factory)


def unchanged(target, factory):
    """What a refused file must leave: the other person's data as it was, nothing of the backup."""
    memory = (target / 'memory.json').read_bytes()
    with factory() as db:
        rows = sorted((type(row).__name__, row.id) for model in (Note, Session, Document) for row in db.query(model))

    def check(gate):
        assert (target / 'memory.json').read_bytes() == memory
        with factory() as db:
            assert sorted((type(r).__name__, r.id) for m in (Note, Session, Document) for r in db.query(m)) == rows
        assert not gate.restart_required

    return check


def test_the_file_is_the_drive_envelope_and_restores_into_an_empty_account(client):
    http, owner, (state, target, factory, gate) = client
    response = save(http)
    assert response.headers['content-type'] == 'application/octet-stream'
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['content-disposition'] == 'attachment; filename="MyAI-Sicherung.myai"'
    frame = response.content
    # The same password envelope as in Google Drive: no new storage format.
    assert frame.startswith(backup_crypto.PASSWORD_MAGIC + bytes((backup_crypto.PASSWORD_VERSION,)))
    assert PASSWORD.encode() not in frame and PASSWORD not in json.dumps(dict(response.headers))
    payload = json.loads(backup_crypto.open_with_password(frame, PASSWORD))
    assert payload['format'] == backup_archive.FORMAT and payload['version'] == backup_archive.VERSION
    summary = json.loads(response.headers['x-myai-backup-summary'])
    assert summary['records']['sessions'] == len(payload['records']['sessions']) >= 1
    assert summary['records']['memories'] == 1 and summary['files'] == len(payload['files']) >= 4
    # Before anything is sealed the dialog counts the same rows.
    overview = http.get(BACKUP + '/overview').json()
    counted = overview['records']
    assert counted == {key: summary['records'][key] for key in counted}
    assert set(counted) == {
        'sessions',
        'documents',
        'notes',
        'projects',
        'gallery_albums',
        'calendar_events',
        'photo_albums',
        'memories',
        'contacts',
    }

    to_target(owner, state, target, factory)
    checked = http.post(BACKUP + '/file/verify', content=upload({'password': PASSWORD}, frame))
    assert checked.status_code == 200, checked.text
    assert checked.json()['authenticated'] and checked.json()['summary']['records'] == summary['records']
    assert checked.json()['summary']['add_ons'] == overview['add_ons'] == {'vorhaben': 0, 'projects': 0}
    assert not gate.restart_required
    restored = http.post(BACKUP + '/file/restore', content=upload({'password': PASSWORD, 'confirmed': True}, frame))
    assert restored.status_code == 200, restored.text
    assert restored.json()['restored'] and restored.json()['restart_required'] and gate.restart_required
    assert 'starte es neu' in restored.json()['note']
    with factory() as db:
        assert db.get(Session, 'own-session').owner == TARGET_OWNER
        assert db.get(Project, 'project-backup').owner == TARGET_OWNER
        assert db.get(Document, DOC_ID).owner == TARGET_OWNER
        assert db.get(ChatMessage, 'own-message').content.endswith(UPLOAD_ID)
        assert db.get(Note, 'own-note').owner == TARGET_OWNER
        assert db.get(Note, 'preserved-foreign').title == 'Keep B intact'
    memories = json.loads((target / 'memory.json').read_text())
    assert {m['text'] for m in memories if m['owner'] == TARGET_OWNER} == {'My private preference'}
    # Everything else waits for the restart.
    assert http.post(BACKUP + '/file/verify', content=upload({'password': PASSWORD}, frame)).status_code == 409


def test_prepared_files_are_refused_in_plain_words_and_change_nothing(client, monkeypatch):
    http, owner, (state, target, factory, gate) = client
    frame = save(http).content
    to_target(owner, state, target, factory)
    check = unchanged(target, factory)
    restore = {'password': PASSWORD, 'confirmed': True}
    cases = [
        ('abgeschnitten', upload(restore, frame[: len(frame) // 2]), 422, 'Passwort falsch oder Sicherung beschädigt'),
        ('nur der Kopf', upload(restore, frame[:20]), 422, 'Passwort falsch oder Sicherung beschädigt'),
        ('ein Byte anders', upload(restore, frame[:-1] + bytes((frame[-1] ^ 1,))), 422, 'Passwort falsch'),
        ('falsches Passwort', upload({**restore, 'password': 'wrong password 2026'}, frame), 422, 'Passwort falsch'),
        ('falsche Magie', upload(restore, b'PK\x03\x04' + frame[4:]), 422, 'keine MyAI-Sicherung'),
        ('leere Datei', upload(restore, b''), 422, 'keine MyAI-Sicherung'),
        ('neuere Fassung', upload(restore, frame[:8] + b'\x02' + frame[9:]), 422, 'neueren MyAI'),
        ('riesige Länge im Kopf', struct.pack('>I', 0xFFFFFFFF) + frame, 422, 'Ungültige Sicherungsanfrage'),
        ('Länge ohne Felder', struct.pack('>I', 40) + b'{}', 422, 'Ungültige Sicherungsanfrage'),
        ('drei Bytes', b'\x00\x00\x00', 422, 'Ungültige Sicherungsanfrage'),
        ('fremde Felder', upload({**restore, 'file_id': 'x'}, frame), 422, 'Ungültige Sicherungsanfrage'),
        ('kurzes Passwort', upload({**restore, 'password': 'kurz'}, frame), 422, '12 bis 1024 Zeichen'),
        ('nicht bestätigt', upload({**restore, 'confirmed': False}, frame), 422, 'ausdrücklich bestätigen'),
    ]
    for label, body, status, text in cases:
        response = http.post(BACKUP + '/file/restore', content=body)
        assert response.status_code == status, (label, response.text)
        assert text in response.json()['detail'], (label, response.text)
        assert PASSWORD not in response.text, label
        check(gate)
    verify = http.post(BACKUP + '/file/verify', content=upload({'password': PASSWORD}, b'MYAIPWBP\x01' + b'\0' * 60))
    assert verify.status_code == 422 and 'Passwort falsch' in verify.json()['detail']
    # Too large: refused by its announced length before reading, and while streaming without one.
    huge = {'content-length': str(backup_crypto.MAX_ENVELOPE_BYTES + 4 + backup_routes.MAX_FIELDS_BYTES + 1)}
    response = http.post(BACKUP + '/file/restore', content=upload(restore, frame), headers=huge)
    assert response.status_code == 413 and 'zu groß' in response.json()['detail']
    monkeypatch.setattr(backup_routes, 'MAX_ENVELOPE_BYTES', len(frame) - 1)

    def chunks():
        body = upload(restore, frame)
        for start in range(0, len(body), 4096):
            yield body[start : start + 4096]

    response = http.post(BACKUP + '/file/restore', content=chunks())
    assert response.status_code == 413 and 'höchstens 64 MB' in response.json()['detail']
    check(gate)


def test_a_file_never_goes_into_an_account_with_data(client):
    http, owner, (state, target, factory, gate) = client
    frame = save(http).content
    to_target(owner, state, target, factory)
    with factory() as db:
        db.add(Note(id='existing-own', owner=TARGET_OWNER, title='Keep my existing note'))
        db.commit()
    check = unchanged(target, factory)
    response = http.post(BACKUP + '/file/restore', content=upload({'password': PASSWORD, 'confirmed': True}, frame))
    assert response.status_code == 409 and 'nur in ein leeres MyAI' in response.json()['detail']
    check(gate)


def test_saving_needs_two_equal_passwords_and_says_nothing_of_them(client):
    http, _, (_, _, _, gate) = client
    response = http.post(BACKUP + '/file', json={'password': PASSWORD, 'confirm_password': PASSWORD + '!'})
    assert response.status_code == 422 and PASSWORD not in response.text
    assert http.post(BACKUP + '/file', json={'password': 'kurz', 'confirm_password': 'kurz'}).status_code == 422
    assert not gate.restart_required


@pytest.mark.parametrize('drive', [False, True])
def test_file_routes_keep_the_backup_gate_and_require_the_android_shell(drive):
    for path in ('/file', '/file/verify', '/file/restore'):
        assert BACKUP + path in BackupGateMiddleware.OPERATIONS
    guard = run_path(str(Path(__file__).resolve().parents[1] / 'platforms/android/shell_capability.py'))['guard']
    app = FastAPI()

    @app.api_route(BACKUP + '/{rest:path}', methods=['GET', 'POST'])
    def reached(rest: str):
        return {'reached': rest}

    with TestClient(guard(app, 'synthetic', google_drive=drive), base_url='http://127.0.0.1:8765') as http:
        cookie = {'Cookie': 'myai_shell_cap=synthetic'}
        assert http.get(BACKUP + '/overview', headers=cookie).json() == {'reached': 'overview'}
        for path in ('/file', '/file/verify', '/file/restore'):
            assert http.post(BACKUP + path).status_code == 403
            assert http.post(BACKUP + path, headers=cookie).json() == {'reached': path.lstrip('/')}
        assert http.post(BACKUP + '/create', headers=cookie).status_code == (200 if drive else 503)
        assert http.post(BACKUP + '/google', headers=cookie).status_code == 503
