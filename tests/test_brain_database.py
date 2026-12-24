from contextlib import closing, contextmanager
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import secrets
import subprocess
import sys
import time

import httpx
import pytest

from myai.app import backup_journal, brain_database, brain_json, brain_migration, configuration
from myai.app.profile_signin import ACCOUNT_PIPE_ENV, TICKET_ENV
from test_launcher import free_port


PASSWORD = 'Synthetisches MyAI-Passwort'
NOTE = 'Nur in der verschlüsselten Datenbank vorhandener Testinhalt'
MEMORY = 'Synthetische Erinnerung mit eigenem Prüfwort'
UPLOAD_NAME = 'Synthetische-Anlage-Testwort.txt'
UPLOAD_CONTENT = b'Synthetische Anlage deutlich groesser als die normale Spoolschwelle.\n' * 20000

# Exercise the real archive routes with an artificial Drive file. The injected
# transport exists only in this child and makes no network requests.
DRIVE_FIXTURE = """
import asyncio
import os
from pathlib import Path
import uvicorn

async def serve():
    from myai.app.server import create_app

    app = create_app()
    from myai import drive_backup
    from myai.app.brain_database import engine_options

    if engine_options() is not None:
        from starlette import formparsers

        class NeverSpill(formparsers.SpooledTemporaryFile):
            def rollover(self):
                raise AssertionError("protected multipart wrote plaintext to disk")

        formparsers.SpooledTemporaryFile = NeverSpill

    archive = Path(os.environ['MYAI_DEMO_DATA_DIR']) / 'fixture-drive.encrypted'

    async def upload(owner, frame, *, request):
        archive.write_bytes(frame)
        return {'id': 'synthetic', 'size': str(len(frame))}

    async def download(owner, file_id, *, request):
        assert file_id == 'synthetic'
        return archive.read_bytes()

    drive_backup.upload_backup = upload
    drive_backup.download_backup = download
    config = uvicorn.Config(app, host='127.0.0.1', port=int(os.environ['APP_PORT']), access_log=False)
    await uvicorn.Server(config).serve()

asyncio.run(serve())
"""


def test_profile_preflight_refuses_legacy_overwrite_and_missing_encrypted_database(tmp_path):
    directory = tmp_path / 'profile'
    configuration.local_environment(directory, 8765)
    path = directory / 'app.db'
    with closing(sqlite3.connect(path)) as connection:
        connection.execute('CREATE TABLE existing (content TEXT)')
    assert brain_database.profile_mode(directory) == 'sqlite'
    plain = path.read_bytes()
    with pytest.raises(brain_database.DatabaseProfileError, match='leeren MyAI-Profil'):
        brain_database.profile_mode(directory, create=True)
    assert path.read_bytes() == plain
    (directory / brain_database.KEY_FILE).write_bytes(b'test marker')
    with pytest.raises(brain_database.DatabaseProfileError, match='passen nicht'):
        brain_database.profile_mode(directory)
    path.unlink()
    with pytest.raises(brain_database.DatabaseProfileError, match='Datenbankdatei fehlt'):
        brain_database.profile_mode(directory)
    assert not path.exists()


def test_finish_interrupted_initialization_and_use_keyed_journal(tmp_path, monkeypatch):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'synthetic'
    configuration.local_environment(directory, 8765)
    original = Path.replace

    def interrupt(path, target):
        if path.name == 'app.db':
            raise OSError('synthetic interruption before publishing database')
        return original(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'replace', interrupt)
        with pytest.raises(OSError, match='synthetic interruption'):
            brain_database.unlock(directory, PASSWORD, create=True)
    assert brain_database.profile_mode(directory) == 'encrypted'
    assert not (directory / 'app.db').exists()
    cipher, opener, key = brain_database.unlock(directory, PASSWORD)
    path = directory / 'app.db'
    assert not (directory / brain_database.STAGING).exists()
    monkeypatch.setattr(brain_database, '_database', (path, cipher))
    monkeypatch.setattr(brain_database, '_opener', opener)
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    brain_json.configure(directory, key)
    memory = directory / 'memory.json'
    before = b'[{"text": "synthetic memory before restore"}]'
    memory.write_bytes(brain_json.encode(memory, before))
    with closing(opener(path)) as conn:
        conn.execute('CREATE TABLE fixture (content TEXT)')
        conn.execute('INSERT INTO fixture VALUES (?)', (NOTE,))
        conn.commit()
    with pytest.raises(RuntimeError, match='synthetic rollback'):
        with backup_journal.transaction(directory, [memory], open_database=brain_database.journal_opener()):
            (tx,) = (directory / backup_journal.DIRECTORY).glob('tx-*')
            assert NOTE.encode() not in (tx / 'database.sqlite').read_bytes()
            assert (tx / 'file-00000000').read_bytes().startswith(brain_json.MAGIC)
            memory.write_bytes(brain_json.encode(memory, b'[]'))
            with closing(opener(path)) as conn:
                conn.execute('DELETE FROM fixture')
                conn.commit()
            raise RuntimeError('synthetic rollback')
    with closing(opener(path, read_only=True)) as conn:
        assert conn.execute('SELECT content FROM fixture').fetchall() == [(NOTE,)]
    assert brain_json.read(memory) == before


@pytest.mark.parametrize('interrupted_name', [brain_database.TEMP_KEY, brain_database.TEMP_DATABASE])
def test_repeat_interrupted_write_before_first_start(tmp_path, monkeypatch, interrupted_name):
    pytest.importorskip('sqlcipher3')
    profile = tmp_path / 'profile'
    configuration.local_environment(profile, 8765)
    original_write = backup_journal._write
    original_sync = backup_journal._sync_file

    def write(path, data):
        if path.name == interrupted_name:
            original_write(path, b'partial')
            raise OSError('synthetic file interruption')
        return original_write(path, data)

    def sync(path):
        if path.name == interrupted_name:
            raise OSError('synthetic file interruption')
        return original_sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(backup_journal, '_write', write)
        patch.setattr(backup_journal, '_sync_file', sync)
        with pytest.raises(OSError, match='synthetic file interruption'):
            brain_database.unlock(profile, PASSWORD, create=True)
    assert not (profile / 'app.db').exists()
    assert brain_database.profile_mode(profile, create=True) == 'encrypted'
    _, opener, _ = brain_database.unlock(profile, PASSWORD, create=True)
    assert not (profile / brain_database.STAGING).exists()
    with closing(opener(profile / 'app.db', read_only=True)) as connection:
        assert connection.execute('PRAGMA integrity_check').fetchone() == ('ok',)


def test_upgrade_legacy_protected_media_resumes_after_partial_conversion(tmp_path, monkeypatch):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'profile'
    configuration.local_environment(directory, 8765)
    _, opener, key = brain_database.unlock(directory, PASSWORD, create=True)
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    brain_json.configure(directory, key)
    index = directory / 'uploads' / 'uploads.json'
    image = directory / 'generated_images' / ('f' * 32 + '.png')
    app_key = directory / brain_json.APP_KEY
    app_key.write_bytes(b'Earlier API storage key')
    for path in (index, image):
        path.parent.mkdir()
        path.write_bytes(b'Earlier media bytes')

    sync = brain_json._sync_dir

    def interrupt(parent):
        if parent == index.parent:
            raise OSError('Synthetic interruption after replacing the index')
        return sync(parent)

    with closing(opener(directory / 'app.db')) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(brain_json, '_sync_dir', interrupt)
            with pytest.raises(OSError, match='Synthetic interruption'):
                brain_json.upgrade_media(directory, conn)
        assert conn.execute('PRAGMA user_version').fetchone() == (0,)
        assert index.read_bytes().startswith(brain_json.MAGIC)
        assert image.read_bytes() == b'Earlier media bytes'
        brain_json.upgrade_media(directory, conn)
        assert conn.execute('PRAGMA user_version').fetchone() == (brain_json.MEDIA_VERSION,)
        assert brain_json.read(index, limit=1024) == b'Earlier media bytes'
        assert brain_json.read(image, limit=1024) == b'Earlier media bytes'
        assert app_key.read_bytes().startswith(brain_json.MAGIC)
        assert brain_json.read(app_key, limit=256) == b'Earlier API storage key'
        # The upgrade can no longer reinterpret replacement plaintext as legacy.
        image.write_bytes(b'Plain replacement')
        brain_json.upgrade_media(directory, conn)
        with pytest.raises(brain_json.BrainFileError):
            brain_json.read(image, limit=1024)


def test_android_closing_at_the_earlier_password_question_ends_the_start(tmp_path):
    # „MyAI schließen“ on the ACCOUNT_ONLY question closes MyAI, as the button says.
    asked = []

    def close(create, error):
        asked.append((create, error))

    with pytest.raises(brain_database.UnlockCancelled):
        brain_database._adopt_android(tmp_path, close, 'konto-passwort-1', 'Frage')
    assert asked == [(False, 'Frage')]


def test_android_prompt_can_defer_only_for_new_profiles(tmp_path):
    directory = tmp_path / 'profile'
    configuration.local_environment(directory, 8765)
    (directory / '.host').mkdir()
    prompts = []

    def defer(create, error):
        prompts.append((create, error))
        return b''

    brain_database._prepare_android(directory, defer)
    assert prompts == [(True, '')]
    assert not (directory / 'app.db').exists()
    with closing(sqlite3.connect(directory / 'app.db')) as connection:
        connection.execute('CREATE TABLE fixture (body TEXT)')
    brain_database._prepare_android(directory, defer)
    assert prompts == [(True, '')]

    pytest.importorskip('sqlcipher3')
    protected = tmp_path / 'protected'
    configuration.local_environment(protected, 8765)
    brain_database.unlock(protected, PASSWORD, create=True)
    with pytest.raises(brain_database.UnlockCancelled):
        brain_database._prepare_android(protected, defer)
    assert prompts[-1] == (False, '')


@contextmanager
def server(directory, port, *, password=None, create=False, artificial_drive=False, ticket=None, username=None):
    env = configuration.local_environment(directory, port)
    if password is not None:
        env[brain_database.PASSWORD_PIPE_ENV] = '1'
    if create:
        env[brain_database.CREATE_ENV] = '1'
    if ticket:
        env[TICKET_ENV] = ticket
    if username:
        env[ACCOUNT_PIPE_ENV] = '1'
    # Allows testing the pinned wheel from an isolated site-packages directory.
    if 'PYTHONPATH' in os.environ:
        env['PYTHONPATH'] = os.environ['PYTHONPATH']
    command = [sys.executable, '-X', 'utf8', '-B']
    if artificial_drive:
        command += ['-c', DRIVE_FIXTURE]
    elif sys.platform == 'win32':
        command += ['-m', 'myai.app.windows_server']
    else:
        command += ['-m', 'uvicorn', '--factory', 'myai.app.server:create_app', '--port', str(port)]
    options = {'stdin': subprocess.PIPE} if password is not None else {}
    with (directory.parent / 'server.log').open('w+b') as log:
        process = subprocess.Popen(
            command, cwd=configuration.ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, **options
        )
        try:
            if password is not None:
                with process.stdin:
                    payload = json.dumps({'username': username, 'password': password}) if username else password
                    process.stdin.write(payload.encode())
            yield process, log
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=15)


def await_server(client, process, log):
    end = time.monotonic() + 60
    while time.monotonic() < end and process.poll() is None:
        try:
            response = client.get('/api/health')
            if response.headers.get('X-MyAI-Mode') == 'local-assistant':
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    log.seek(0)
    pytest.fail(log.read().decode('utf-8', errors='replace'))


def test_one_password_sets_up_protected_account_and_signs_in_after_restart(tmp_path):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'profile'
    previous_ticket = None
    for first_run in (True, False):
        port = free_port()
        url = f'http://127.0.0.1:{port}'
        ticket = secrets.token_urlsafe(32)
        with server(
            directory,
            port,
            password=PASSWORD,
            create=first_run,
            ticket=ticket,
            username='Testkonto' if first_run else None,
        ) as (process, log):
            with httpx.Client(base_url=url, trust_env=False) as client:
                await_server(client, process, log)
                status = client.get('/api/auth/status').json()
                assert status['configured'] and not status['authenticated']

                def redeem(value, origin=url):
                    return client.post(
                        '/api/auth/login',
                        headers={'Origin': origin},
                        json={'username': '', 'password': '', 'startup_ticket': value},
                    )

                assert redeem(previous_ticket or secrets.token_urlsafe(32)).status_code == 401
                assert redeem(ticket, 'http://unrelated.invalid').status_code == 403
                response = redeem(ticket)
                assert response.status_code == 200 and response.json()['username'] == 'testkonto'
                assert 'HttpOnly' in response.headers['set-cookie']
                assert client.get('/api/auth/status').json()['authenticated']
                assert client.post('/api/auth/logout').status_code == 200
                assert redeem(ticket).status_code == 401
        previous_ticket = ticket
    assert brain_database.profile_mode(directory) == 'encrypted'
    assert (directory / 'auth.json').read_bytes().startswith(brain_json.MAGIC)


def test_startup_signin_does_not_override_separate_password_or_second_factor(monkeypatch):
    from myai.app.profile_signin import SignIn, begin
    from types import SimpleNamespace

    auth = SimpleNamespace(
        is_configured=True,
        users={'alice': {'password_hash': 'synthetic-hash'}},
        totp_enabled=lambda _: False,
        verify_password=lambda *_: False,
        create_session_trusted=lambda _: 'synthetic-session',
    )
    ticket = secrets.token_urlsafe(32)
    assert begin(auth, ticket, SignIn(PASSWORD)) is None
    monkeypatch.setattr(auth, 'verify_password', lambda *_: True)
    monkeypatch.setattr(auth, 'totp_enabled', lambda _: True)
    assert begin(auth, ticket, SignIn(PASSWORD)) is None
    monkeypatch.setattr(auth, 'totp_enabled', lambda _: False)
    redeem = begin(auth, ticket, SignIn(PASSWORD))
    auth.users['alice']['password_hash'] = 'new-synthetic-hash'
    assert redeem(ticket) is None


def test_encrypted_server_start_wrong_password_and_reopen_written_note(tmp_path):
    pytest.importorskip('sqlcipher3')
    directory = tmp_path / 'protected'
    port = free_port()
    credentials = {'username': 'fixture@myai.invalid', 'password': 'Synthetische Anmeldephrase'}
    with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
        with server(directory, port, password=PASSWORD, create=True) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/setup', json=credentials).raise_for_status()
            client.post('/api/auth/login', json=credentials).raise_for_status()
            response = client.post('/api/notes', json={'title': 'Fixture', 'content': NOTE})
            note = response.raise_for_status().json()
            client.post('/api/memory/add', json={'text': MEMORY, 'category': 'fact'}).raise_for_status()
            client.put(
                '/api/myai/assistant/context/preferences/memory_enabled', json={'value': False}
            ).raise_for_status()
            client.post(
                '/api/myai/assistant/providers',
                json={
                    'provider': 'together',
                    'model': 'synthetic-model',
                    'api_key': 'synthetic-not-a-key',
                },
            ).raise_for_status()
        files_before = {path.name: path.read_bytes() for path in directory.glob('app.db*')}
        assert all(NOTE.encode() not in data for data in files_before.values())
        assert PASSWORD.encode() not in (directory / brain_database.KEY_FILE).read_bytes()
        assert (directory / brain_json.APP_KEY).read_bytes().startswith(brain_json.MAGIC)
        assert not (directory / 'logs' / 'app.log').exists()
        protected_files = {name: (directory / name).read_bytes() for name in brain_json.PROTECTED}
        assert all(
            data.startswith(brain_json.MAGIC) and MEMORY.encode() not in data and b'fixture@myai.invalid' not in data
            for data in protected_files.values()
        )
        with closing(sqlite3.connect(directory / 'app.db')) as ordinary:
            with pytest.raises(sqlite3.DatabaseError):
                ordinary.execute('SELECT * FROM notes')
        for password in (None, 'Falsches Passwort für den Test'):
            with server(directory, port, password=password) as (process, log):
                assert process.wait(timeout=25) != 0
                log.seek(0)
                message = log.read().decode('utf-8', errors='replace')
                assert ('MyAI-Passwort falsch' if password is not None else 'Desktop-Starter') in message
                assert {path.name: path.read_bytes() for path in directory.glob('app.db*')} == files_before
        # Even with the right password, a ciphertext copied to a different
        # file must not be interpreted as an empty or replacement profile.
        memory_path = directory / 'memory.json'
        memory_path.write_bytes(protected_files['user_prefs.json'])
        with server(directory, port, password=PASSWORD) as (process, log):
            assert process.wait(timeout=25) != 0
            log.seek(0)
            assert 'geschützte MyAI-Datei' in log.read().decode('utf-8', errors='replace')
            assert memory_path.read_bytes() == protected_files['user_prefs.json']
        memory_path.write_bytes(protected_files['memory.json'])
        client.cookies.clear()
        with server(directory, port, password=PASSWORD) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/login', json=credentials).raise_for_status()
            _assert_written_note_reopened(client, note)
            assert any(item['text'] == MEMORY for item in client.get('/api/memory').raise_for_status().json()['memory'])
            preferences = client.get('/api/myai/assistant/context/preferences').raise_for_status().json()
            assert preferences['memory_enabled'] is False


def _assert_written_note_reopened(client, note):
    target = client.get('/api/myai/documents/from-note/' + note['id']).raise_for_status().json()
    assert target == {'document_id': note['document_id']}
    doc = client.get('/api/document/' + note['document_id']).raise_for_status().json()
    assert doc['current_content'] == NOTE


def test_copy_existing_profile_with_own_password_without_changing_source(tmp_path):
    pytest.importorskip('sqlcipher3')
    source, target = tmp_path / 'legacy profile', tmp_path / 'protected profile'
    port = free_port()
    credentials = {'username': 'fixture@myai.invalid', 'password': 'Synthetische Anmeldephrase'}
    command = [
        sys.executable,
        '-X',
        'utf8',
        '-B',
        '-c',
        'from pathlib import Path; import sys; from myai.app.brain_migration import copy_profile; '
        'copy_profile(Path(sys.argv[1]), Path(sys.argv[2]), sys.stdin.read())',
        str(source),
        str(target),
    ]

    def run_copy():
        return subprocess.run(
            command, cwd=configuration.ROOT, input=PASSWORD, encoding='utf-8', capture_output=True, timeout=60
        )

    with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
        with server(source, port) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/setup', json=credentials).raise_for_status()
            client.post('/api/auth/login', json=credentials).raise_for_status()
            note = client.post('/api/notes', json={'title': 'Fixture', 'content': NOTE}).raise_for_status().json()
            client.post('/api/memory/add', json={'text': MEMORY, 'category': 'fact'}).raise_for_status()
            client.post(
                '/api/myai/assistant/providers',
                json={
                    'provider': 'together',
                    'model': 'synthetic-model',
                    'api_key': 'synthetic-not-a-key',
                },
            ).raise_for_status()
            (attachment,) = (
                client.post('/api/upload', files={'files': (UPLOAD_NAME, b'synthetic test file', 'text/plain')})
                .raise_for_status()
                .json()['files']
            )
            active_copy = run_copy()
            assert active_copy.returncode != 0 and 'bereits von einer anderen Instanz' in active_copy.stderr
            assert not target.exists()
        watched = [source / name for name in ('app.db', 'memory.json', 'uploads/uploads.json', brain_json.APP_KEY)]
        before = [path.read_bytes() for path in watched]
        receipt = run_copy()
        assert receipt.returncode == 0, receipt.stderr
        assert [path.read_bytes() for path in watched] == before
        assert (target / brain_json.APP_KEY).read_bytes().startswith(brain_json.MAGIC)
        assert not (target / 'logs').exists()
        client.cookies.clear()
        with server(target, port, password=PASSWORD) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/login', json=credentials).raise_for_status()
            _assert_written_note_reopened(client, note)
            assert client.get('/api/upload/' + attachment['id']).raise_for_status().content == b'synthetic test file'
            providers = client.get('/api/myai/assistant/providers').raise_for_status().json()['providers']
            assert any(
                item['provider'] == 'together' and item['model'] == 'synthetic-model' and item['configured']
                for item in providers
            )
            assert any(item['text'] == MEMORY for item in client.get('/api/memory').raise_for_status().json()['memory'])


def test_copy_publish_cannot_replace_concurrently_created_target(tmp_path):
    stage, target = tmp_path / 'staged', tmp_path / 'occupied'
    stage.mkdir()
    target.mkdir()
    (stage / 'fixture').write_bytes(b'synthetic')
    with pytest.raises(FileExistsError):
        brain_migration._publish(stage, target)
    assert not list(target.iterdir())
    assert (stage / 'fixture').read_bytes() == b'synthetic'


@pytest.mark.parametrize('source_password', [None, PASSWORD], ids=['legacy-source', 'protected-source'])
def test_backup_to_protected_profile_with_separate_recovery_password(tmp_path, source_password, monkeypatch):
    pytest.importorskip('sqlcipher3')
    from PIL import Image

    source, target = tmp_path / 'source', tmp_path / 'target'
    port = free_port()
    recovery_password = 'Eigenes synthetisches Wiederherstellungspasswort'
    target_password = 'Eigenes synthetisches Zielpasswort'
    credentials = {'username': 'fixture@myai.invalid', 'password': 'Synthetische Anmeldephrase'}
    api = '/api/myai/assistant/backup'
    pixel_data = BytesIO()
    Image.new('RGB', (3, 2), '#1a2b3c').save(pixel_data, 'PNG')
    image_data = pixel_data.getvalue()
    with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
        with server(
            source, port, password=source_password, create=source_password is not None, artificial_drive=True
        ) as (process, log):
            await_server(client, process, log)
            client.post('/api/auth/setup', json=credentials).raise_for_status()
            client.post('/api/auth/login', json=credentials).raise_for_status()
            note = client.post('/api/notes', json={'title': 'Fixture', 'content': NOTE}).raise_for_status().json()
            client.post('/api/memory/add', json={'text': MEMORY, 'category': 'fact'}).raise_for_status()
            client.put(
                '/api/myai/assistant/context/preferences/memory_enabled', json={'value': False}
            ).raise_for_status()
            attachments = (
                client.post(
                    '/api/upload',
                    files=[
                        ('files', (UPLOAD_NAME, UPLOAD_CONTENT, 'text/plain')),
                        ('files', ('Bild-Testwort.png', image_data, 'image/png')),
                    ],
                )
                .raise_for_status()
                .json()['files']
            )
            text_item, image_item = attachments
            assert image_item['width'] == 3 and image_item['gallery_id']
            assert client.get('/api/upload/' + text_item['id']).raise_for_status().content == UPLOAD_CONTENT
            thumbnail = client.get('/api/upload/' + image_item['id'], params={'thumb': 1}).raise_for_status()
            assert thumbnail.headers['content-type'] == 'image/jpeg'
            (gallery_path,) = (source / 'generated_images').glob('*.png')
            vision_path = Path('uploads') / '.vision' / (image_item['id'] + '.txt')
            if source_password:
                for dir_name in ('uploads', 'generated_images'):
                    for path in (source / dir_name).rglob('*'):
                        if path.is_file():
                            assert path.read_bytes().startswith(brain_json.MAGIC)
                assert not (source / 'uploads' / '.thumbs').exists()
            else:
                (source / vision_path).parent.mkdir()
                (source / vision_path).write_bytes(b'Synthetic edited upload text')
            saved = client.post(
                api + '/create', json={'password': recovery_password, 'confirm_password': recovery_password}
            )
            assert saved.status_code == 200, saved.text
            assert saved.json()['saved']
        archive = (source / 'fixture-drive.encrypted').read_bytes()
        assert NOTE.encode() not in archive and MEMORY.encode() not in archive
        client.cookies.clear()
        with server(target, port, password=target_password, create=True, artificial_drive=True) as (process, log):
            await_server(client, process, log)
            (target / 'fixture-drive.encrypted').write_bytes(archive)
            client.post('/api/auth/setup', json=credentials).raise_for_status()
            client.post('/api/auth/login', json=credentials).raise_for_status()
            restore = client.post(
                api + '/restore', json={'file_id': 'synthetic', 'password': recovery_password, 'confirmed': True}
            )
            assert restore.raise_for_status().json()['restart_required']
        for filename, text in (('app.db', NOTE), ('memory.json', MEMORY), ('user_prefs.json', 'memory_enabled')):
            assert text.encode() not in (target / filename).read_bytes()
        for dir_name in ('uploads', 'generated_images'):
            for path in (target / dir_name).rglob('*'):
                if path.is_file():
                    assert path.read_bytes().startswith(brain_json.MAGIC)
                    assert UPLOAD_NAME.encode() not in path.read_bytes()
        if source_password is None:
            _, _, key = brain_database.unlock(target, target_password)
            with monkeypatch.context() as patch:
                patch.setattr(brain_json, '_directory', None)
                patch.setattr(brain_json, '_codec', None)
                brain_json.configure(target, key)
                assert brain_json.read(target / vision_path, limit=128) == b'Synthetic edited upload text'
        client.cookies.clear()
        with server(target, port, password=target_password) as (process, log):
            await_server(client, process, log)
            image_url = '/api/myai/assistant/images/' + gallery_path.name
            assert client.get(image_url).status_code in (401, 403)
            client.post('/api/auth/login', json=credentials).raise_for_status()
            _assert_written_note_reopened(client, note)
            text_url = '/api/upload/' + text_item['id']
            assert client.get(text_url).raise_for_status().content == UPLOAD_CONTENT
            owned_image = client.get(image_url).raise_for_status()
            assert owned_image.content == image_data
            assert 'no-store' in owned_image.headers['cache-control']
            assert client.get('/api/upload/' + image_item['id']).raise_for_status().content == image_data
            (attachment_path,) = (target / 'uploads').rglob(text_item['id'])
            (source_image,) = (target / 'uploads').rglob(image_item['id'])
            attachment_path.write_bytes(source_image.read_bytes())
            assert client.get(text_url).status_code == 503
            assert any(item['text'] == MEMORY for item in client.get('/api/memory').raise_for_status().json()['memory'])
            preferences = client.get('/api/myai/assistant/context/preferences').raise_for_status().json()
            assert preferences['memory_enabled'] is False
