"""P05: the database opens on request, not on import; protected stores stay protected across starts."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest
from sqlalchemy import Column, MetaData, Table, create_engine, text
from sqlalchemy.schema import CreateTable

from myai import legacy_notes
from myai.app import brain_database, brain_json, configuration
from myai.base import database, secret_storage
from test_brain_database import PASSWORD, await_server, server
from test_launcher import free_port

SQLITE_HEADER = b'SQLite format 3\0'
MAIL_PASSWORD = 'synthetisches-postfach-passwort'
OLD_TEXT = 'Alter Eintrag aus der künstlichen Ablage mit Prüfwort Zaunkönig'
PICTURE = 'Bild: data:image/png;base64,' + 'A' * 64

# Two plain imports in a fresh interpreter: the database module and the module that supplies its settings.
IMPORT_PROBE = r"""
import json, sys
connections = []
sys.addaudithook(lambda event, args: connections.append(event) if event == 'sqlite3.connect' else None)
import myai.base.database as database
import myai.app.brain_database as brain_database
print(json.dumps({
    'connections': connections,
    'engine': database.engine is not None,
    'tables_bound': database.SessionLocal.kw.get('bind') is not None,
    'upper_modules': sorted(name for name in sys.modules if name.startswith(('myai.engine', 'myai.api'))),
    'driver': 'sqlcipher3' in sys.modules,
}))
"""


def test_two_plain_imports_create_no_folder_connection_or_table(tmp_path):
    data = tmp_path / 'nicht-angelegt'
    env = {
        **{key: value for key, value in os.environ.items() if key != 'DATABASE_URL'},
        'ODYSSEUS_DATA_DIR': str(data),
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    probe = subprocess.run(
        [sys.executable, '-X', 'utf8', '-c', IMPORT_PROBE],
        cwd=configuration.ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    result = json.loads(probe.stdout.strip().splitlines()[-1])
    assert result == {
        'connections': [],
        'engine': False,
        'tables_bound': False,
        'upper_modules': [],
        'driver': False,
    }
    assert not data.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def closed_database(monkeypatch):
    """The process-wide database of this test file is set aside and restored afterwards."""
    saved = database.engine, database.DATABASE_URL, database._data_dir, database.SessionLocal.kw.get('bind')
    monkeypatch.setattr(secret_storage, '_KEY_PATH', None)
    monkeypatch.setattr(secret_storage, '_fernet', None)
    database.engine = database.DATABASE_URL = database._data_dir = None
    database.SessionLocal.configure(bind=None)
    yield
    if database.engine is not None:
        database.engine.dispose()
    database.engine, database.DATABASE_URL, database._data_dir = saved[:3]
    database.SessionLocal.configure(bind=saved[3])


def test_open_creates_tables_once_and_refuses_a_second_store(tmp_path, closed_database):
    data = tmp_path / 'profil'
    url = f'sqlite:///{data / "app.db"}'
    with pytest.raises(RuntimeError):
        secret_storage.encrypt('noch kein Schlüsselort')
    with pytest.raises(RuntimeError):
        secret_storage.decrypt('enc:noch-kein-Schlüsselort')
    opened = database.open_database(url, data_dir=data)
    assert database.open_database(url, data_dir=data) is opened
    with database.SessionLocal.begin() as db:
        db.add(database.Note(id='n1', owner='alice', title='Notiz', content=OLD_TEXT))
    with pytest.raises(RuntimeError, match='anderen Ablage'):
        database.open_database(f'sqlite:///{tmp_path / "anders.db"}', data_dir=data)
    assert not (tmp_path / 'anders.db').exists()
    assert secret_storage.decrypt(secret_storage.encrypt('geheim')) == 'geheim'
    assert (data / '.app_key').is_file()
    database.close_database()
    assert not database.database_open()
    database.open_database(url, data_dir=data)
    with database.SessionLocal() as db:
        assert db.get(database.Note, 'n1').content == OLD_TEXT


def test_failed_migration_leaves_the_database_closed(tmp_path, closed_database, monkeypatch):
    def broken():
        raise OSError('künstlicher Fehler beim Umzug')

    monkeypatch.setattr(database, 'init_db', broken)
    with pytest.raises(OSError):
        database.open_database(f'sqlite:///{tmp_path / "app.db"}', data_dir=tmp_path)
    assert not database.database_open()
    assert database.SessionLocal.kw.get('bind') is None


@pytest.mark.parametrize('marker', [brain_database.KEY_FILE, brain_database.STAGING])
def test_locked_protected_profile_is_never_opened_as_plain_sqlite(tmp_path, closed_database, monkeypatch, marker):
    profile = tmp_path / 'geschuetzt'
    profile.mkdir()
    if marker == brain_database.STAGING:
        (profile / marker).mkdir()
    else:
        (profile / marker).write_bytes(b'x')
    monkeypatch.setattr('myai.engine.constants.DATA_DIR', str(profile))
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.setattr(brain_database, '_database', None)
    with pytest.raises(brain_database.DatabaseProfileError, match='nicht entsperrt'):
        brain_database.open_database()
    assert not database.database_open()
    assert not (profile / 'app.db').exists()


# ------------------------------------------------------------------ protected stores across real starts


def _legacy_table(table, *, drop=()):
    """The table as an older MyAI wrote it: without the columns later versions add on start."""
    columns = [Column(c.name, c.type, primary_key=c.primary_key) for c in table.columns if c.name not in drop]
    return str(CreateTable(Table(table.name, MetaData(), *columns)).compile(create_engine('sqlite://')))


LEGACY_SESSIONS = ('owner', 'folder', 'mode', 'total_input_tokens', 'total_output_tokens', 'last_message_at')
LEGACY_ROWS = {
    'sessions': {
        'id': 's-alt',
        'name': 'Alter Chat',
        'endpoint_url': 'http://127.0.0.1:9/v1',
        'model': 'kuenstlich',
        'created_at': '2026-01-02 03:04:05',
        'updated_at': '2026-01-02 03:04:05',
        'last_accessed': '2026-01-02 03:04:05',
    },
    'chat_messages': [
        {'id': 'm-1', 'session_id': 's-alt', 'role': 'user', 'content': OLD_TEXT, 'timestamp': '2026-01-02 03:04:06'},
        {'id': 'm-2', 'session_id': 's-alt', 'role': 'user', 'content': PICTURE, 'timestamp': '2026-01-02 03:04:07'},
    ],
    'notes': {'id': 'n-alt', 'owner': 'alice', 'title': 'Alte Notiz', 'content': OLD_TEXT, 'note_type': 'note'},
    'email_accounts': {
        'id': 'mail-alt',
        'owner': 'alice',
        'name': 'Künstliches Postfach',
        'is_default': 1,
        'enabled': 0,
        'imap_host': 'imap.invalid',
        'imap_user': 'alice@myai.invalid',
        'imap_password': MAIL_PASSWORD,
        'smtp_host': 'smtp.invalid',
        'smtp_user': 'alice@myai.invalid',
        'smtp_password': MAIL_PASSWORD,
    },
}


def _write_legacy_store(directory):
    """An encrypted store of an earlier version: SQLCipher key file, old table layout, plaintext mail password."""
    directory.mkdir(mode=0o700)
    (directory / configuration.ASSISTANT_MARKER).touch(mode=0o600)
    _, opener, _ = brain_database.unlock(directory, PASSWORD, create=True)
    with closing(opener(directory / brain_database.DB_NAME)) as connection:
        connection.execute(_legacy_table(database.Session.__table__, drop=LEGACY_SESSIONS))
        connection.execute(_legacy_table(database.ChatMessage.__table__))
        connection.execute(_legacy_table(database.Note.__table__, drop=('sort_order', 'board_status')))
        connection.execute(_legacy_table(database.EmailAccount.__table__, drop=('smtp_security',)))
        for table, rows in LEGACY_ROWS.items():
            for row in rows if isinstance(rows, list) else [rows]:
                names = ', '.join(row)
                connection.execute(
                    f'INSERT INTO {table} ({names}) VALUES ({", ".join("?" * len(row))})', tuple(row.values())
                )
        connection.commit()


def _read_store(directory):
    _, opener, _ = brain_database.unlock(directory, PASSWORD)
    with closing(opener(directory / brain_database.DB_NAME, read_only=True)) as connection:
        connection.row_factory = lambda cursor, row: {c[0]: v for c, v in zip(cursor.description, row)}
        return {
            'sessions': connection.execute('SELECT * FROM sessions').fetchall(),
            'chat_messages': connection.execute('SELECT * FROM chat_messages ORDER BY id').fetchall(),
            'notes': connection.execute('SELECT * FROM notes').fetchall(),
            'documents': connection.execute('SELECT * FROM documents').fetchall(),
            'email_accounts': connection.execute('SELECT * FROM email_accounts').fetchall(),
            'search': connection.execute(
                'SELECT message_id, content FROM chat_messages_fts ORDER BY message_id'
            ).fetchall(),
        }


def _assert_only_protected_files(directory):
    """No ordinary SQLite file and no plaintext of the synthetic entries anywhere in the profile."""
    for path in directory.rglob('*'):
        if path.is_file():
            data = path.read_bytes()
            assert not data.startswith(SQLITE_HEADER), path
            assert OLD_TEXT.encode() not in data and MAIL_PASSWORD.encode() not in data, path


def _start_and_stop(directory, port):
    with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
        with server(directory, port, password=PASSWORD) as (process, log):
            await_server(client, process, log)


def test_old_encrypted_store_starts_twice_and_keeps_every_entry(tmp_path, monkeypatch):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'alte-ablage'
    _write_legacy_store(directory)
    _assert_only_protected_files(directory)
    port = free_port()
    _start_and_stop(directory, port)
    first = _read_store(directory)
    _start_and_stop(directory, port)
    second = _read_store(directory)
    _assert_only_protected_files(directory)
    assert first == second

    session = second['sessions'][0]
    for name, value in LEGACY_ROWS['sessions'].items():
        assert session[name] == value
    assert {'owner', 'folder', 'mode', 'last_message_at', 'total_input_tokens'} <= session.keys()
    assert session['last_message_at'] == '2026-01-02 03:04:07'
    for stored, written in zip(second['chat_messages'], LEGACY_ROWS['chat_messages']):
        assert {name: stored[name] for name in written} == written
    # The start turns a written note into a document (myai.legacy_notes); its text stays readable there.
    assert {'sort_order', 'board_status'} <= second['notes'][0].keys()
    assert [row['current_content'] for row in second['documents']] == [OLD_TEXT]
    assert second['documents'][0]['id'] == legacy_notes.document_id('n-alt')
    # The search index of the old messages is built from text; the picture's bytes stay out of it.
    search = dict((row['message_id'], row['content']) for row in second['search'])
    assert search['m-1'] == OLD_TEXT and 'base64' not in search['m-2']
    # The old plaintext mail password is now encrypted with this profile's own app key.
    account = second['email_accounts'][0]
    assert account['smtp_security'] == 'ssl'
    assert account['imap_password'].startswith('enc:') and account['smtp_password'].startswith('enc:')
    _, _, key = brain_database.unlock(directory, PASSWORD)
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    monkeypatch.setattr(secret_storage, '_KEY_PATH', None)
    monkeypatch.setattr(secret_storage, '_fernet', None)
    assert (directory / brain_json.APP_KEY).read_bytes().startswith(brain_json.MAGIC)
    brain_json.configure(directory, key)
    secret_storage.configure(directory / brain_json.APP_KEY)
    assert secret_storage.decrypt(account['imap_password']) == MAIL_PASSWORD
    assert secret_storage.decrypt(account['smtp_password']) == MAIL_PASSWORD


def test_empty_encrypted_store_starts_twice_and_keeps_every_entry(tmp_path):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'leere-ablage'
    port = free_port()
    credentials = {'username': 'fixture@myai.invalid', 'password': 'Synthetische Anmeldephrase'}
    with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
        with server(directory, port, password=PASSWORD, create=True) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/setup', json=credentials).raise_for_status()
            client.post('/api/auth/login', json=credentials).raise_for_status()
            note = client.post('/api/notes', json={'title': 'Leer', 'content': OLD_TEXT}).raise_for_status().json()
        first = _read_store(directory)
        client.cookies.clear()
        with server(directory, port, password=PASSWORD) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/login', json=credentials).raise_for_status()
            target = client.get('/api/myai/documents/from-note/' + note['id']).raise_for_status().json()
            document = client.get('/api/document/' + target['document_id']).raise_for_status().json()
            assert document['current_content'] == OLD_TEXT
    second = _read_store(directory)
    assert [row['id'] for row in second['notes']] == [row['id'] for row in first['notes']] == [note['id']]
    assert [row['current_content'] for row in second['documents']] == [OLD_TEXT]
    assert second['documents'] == first['documents']
    _assert_only_protected_files(directory)
    assert not list(Path(directory).glob('*.sqlite'))
