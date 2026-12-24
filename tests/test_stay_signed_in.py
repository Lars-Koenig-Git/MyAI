"""„Auf diesem PC angemeldet bleiben“ and the start without a terminal window; Windows encryption replaced on Linux."""

from contextlib import contextmanager
import io
import os
from pathlib import Path
import runpy
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest
import run_myai
from sqlalchemy import create_engine, text as sql_text
from sqlalchemy.exc import SQLAlchemyError

from myai.api.auth_routes import SESSION_COOKIE, setup_auth_routes
from myai.app import background_mode, brain_database, brain_key, configuration, desktop_background
from myai.app import desktop_password, desktop_start, device_wipe
from myai.app import launcher, profile_password, profile_signin, stay_signed_in
from myai.app.profile_signin import SignIn, begin, start_key, start_ticket

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import install_desktop_release as installer

PASSWORD = 'Erfundenes Testpasswort 1'


@pytest.fixture
def windows_pc(monkeypatch):
    """The password file with a stand-in for the Windows encryption that refuses another profile's entropy."""

    def unprotect(data, entropy):
        if not data.startswith(entropy):
            raise OSError('synthetic refusal')
        return bytes(value ^ 0x5A for value in data[len(entropy) :])

    monkeypatch.setattr(stay_signed_in, 'available', lambda: True)
    monkeypatch.setattr(stay_signed_in, '_protect', lambda data, entropy: entropy + bytes(v ^ 0x5A for v in data))
    monkeypatch.setattr(stay_signed_in, '_unprotect', unprotect)


def _profile(tmp_path, password=PASSWORD):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    (profile / configuration.ASSISTANT_MARKER).touch()
    (profile / 'app.db').touch()
    (profile / profile_password.KEY_FILE).write_bytes(
        brain_key.wrap(secrets.token_bytes(32), secrets.token_bytes(16), password)
    )
    return profile


# ---------------------------------------------------------------- the file


def test_the_password_lies_beside_the_profile_and_opens_only_for_it(tmp_path, windows_pc):
    profile = _profile(tmp_path)
    saved = stay_signed_in.new(PASSWORD)
    assert PASSWORD not in repr(saved) and saved.key.hex() not in repr(saved)
    stay_signed_in.save(profile, saved)
    path = stay_signed_in.file(profile)
    assert path.parent == tmp_path and not path.is_relative_to(profile)
    assert stay_signed_in.load(profile) == saved and stay_signed_in.remembered(profile)
    other = tmp_path / 'other'
    path.replace(stay_signed_in.file(other))
    assert stay_signed_in.load(other) is None and not stay_signed_in.file(other).exists()


@pytest.mark.parametrize('content', [b'', b'damaged', b'x' * 70_000])
def test_a_damaged_file_goes_and_never_stops_the_start(tmp_path, windows_pc, content):
    profile = _profile(tmp_path)
    stay_signed_in.file(profile).write_bytes(content)
    assert stay_signed_in.load(profile) is None
    assert not stay_signed_in.file(profile).exists()


def test_a_readable_file_with_wrong_content_goes_too(tmp_path, windows_pc):
    profile = _profile(tmp_path)
    for content in (b'[]', b'{"password": 1, "key": ""}', b'{"password": "x", "key": "zz"}', b'\xff'):
        stay_signed_in.file(profile).write_bytes(stay_signed_in._protect(content, stay_signed_in._entropy(profile)))
        assert stay_signed_in.load(profile) is None
        assert not stay_signed_in.file(profile).exists()


@pytest.mark.skipif(os.name == 'nt', reason='Windows keeps the password')
def test_other_systems_keep_nothing(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    assert not stay_signed_in.available() and stay_signed_in.load(profile) is None
    monkeypatch.setattr(stay_signed_in.os, 'environ', {'MYAI_RUNTIME': 'android'})
    assert not stay_signed_in.available()


@pytest.mark.skipif(os.name != 'nt', reason='Windows encryption')
def test_windows_encryption_round_trip(tmp_path):
    secret = stay_signed_in._protect(b'synthetic', b'this profile')
    assert b'synthetic' not in secret
    assert stay_signed_in._unprotect(secret, b'this profile') == b'synthetic'
    with pytest.raises(OSError):
        stay_signed_in._unprotect(secret, b'another profile')


def test_deleting_all_data_forgets_the_password(tmp_path, windows_pc):
    profile = _profile(tmp_path)
    stay_signed_in.save(profile, stay_signed_in.new(PASSWORD))
    device_wipe.request(profile)
    assert device_wipe.finish(profile) and not stay_signed_in.file(profile).exists()


def test_what_an_interrupted_start_left_goes_at_the_next_one(tmp_path, windows_pc):
    profile = _profile(tmp_path)
    saved = stay_signed_in.new(PASSWORD)
    left = tmp_path / 'assistant-angemeldet.tmp'
    left.write_bytes(b'synthetic')
    assert stay_signed_in.load(profile) is None and not left.exists()
    stay_signed_in.save(profile, saved)
    left.write_bytes(b'synthetic')
    assert stay_signed_in.load(profile) == saved and not left.exists()
    left.write_bytes(b'synthetic')
    assert stay_signed_in.forget(profile) and not left.exists() and not stay_signed_in.file(profile).exists()


def test_a_file_that_cannot_be_deleted_is_not_called_deleted(tmp_path, windows_pc, monkeypatch):
    profile = _profile(tmp_path)
    monkeypatch.setattr(stay_signed_in.time, 'sleep', lambda _seconds: None)
    unlink, refusals = Path.unlink, []

    def held(path, *args, **kwargs):
        if path.name == 'assistant-angemeldet' and refusals:
            raise refusals.pop()
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', held)
    # Held for a moment: it works out. Held on: the answer is no.
    for count, deleted in ((2, True), (50, False)):
        stay_signed_in.save(profile, stay_signed_in.new(PASSWORD))
        refusals[:] = [PermissionError('synthetic')] * count
        assert stay_signed_in.forget(profile) is deleted
        assert stay_signed_in.file(profile).exists() is not deleted
    # „Alle meine Daten löschen“ is then not finished either; the next start goes on.
    device_wipe.request(profile)
    with pytest.raises(OSError, match='gemerkte Passwort'):
        device_wipe.finish(profile)
    assert device_wipe.pending(profile) and not (profile / 'app.db').exists()
    refusals.clear()
    assert device_wipe.finish(profile) and not stay_signed_in.file(profile).exists()


def test_the_guarded_server_may_only_delete_the_file(tmp_path):
    home = tmp_path / 'home'
    data = home / 'assistant'
    env = configuration.local_environment(data, 19879)
    env['HOME'] = env['USERPROFILE'] = str(home)
    (home / 'unrelated.txt').write_text('synthetic')
    stay_signed_in.file(data).write_bytes(b'synthetic')
    code = '''
from pathlib import Path
from myai.app import stay_signed_in
from myai.app.configuration import require_demo_environment
from myai.app.guard import install_demo_guard
data = require_demo_environment()
install_demo_guard(allow_model_network=True, data_dir=data)
path = stay_signed_in.file(data)
left = path.with_name(path.name + '.tmp')
for refused in (path.read_bytes, left.unlink, lambda: path.write_bytes(b'x'), lambda: path.rename(path.with_name('x')),
                (Path.home() / 'unrelated.txt').unlink):
    try:
        refused()
    except PermissionError:
        continue
    raise AssertionError('only deleting the remembered password is allowed')
assert stay_signed_in.forget(data)
assert not path.exists()
'''
    result = subprocess.run(
        [sys.executable, '-B', '-c', code], cwd=configuration.ROOT, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- what the start does with it


def test_a_password_that_no_longer_opens_is_forgotten_and_asked_for(tmp_path, windows_pc):
    profile = _profile(tmp_path)
    assert run_myai._saved_password(profile) == (None, None)
    saved = stay_signed_in.new(PASSWORD)
    stay_signed_in.save(profile, saved)
    assert run_myai._saved_password(profile) == (saved, None)
    stay_signed_in.save(profile, stay_signed_in.new('ein frueheres Passwort'))
    assert run_myai._saved_password(profile) == (None, run_myai.SAVED_REFUSED)
    assert not stay_signed_in.file(profile).exists()
    # Without the key file nothing proves that the password fits: ask.
    stay_signed_in.save(profile, saved)
    (profile / profile_password.KEY_FILE).unlink()
    assert run_myai._saved_password(profile) == (None, run_myai.SAVED_REFUSED)


def test_a_newer_password_from_another_device_is_asked_for(tmp_path, windows_pc, monkeypatch):
    profile = _profile(tmp_path)
    stay_signed_in.save(profile, stay_signed_in.new(PASSWORD))
    monkeypatch.setattr(profile_password, 'prepare_unlock', lambda *_: 'ok-newer')
    monkeypatch.setattr(profile_password, 'newer_notice', lambda _directory: 'auf dem Handy geändert')
    assert run_myai._saved_password(profile) == (None, 'auf dem Handy geändert')
    assert not stay_signed_in.file(profile).exists()


def _start(monkeypatch, profile, *options, answer=None, untick=False):
    """One start up to the server; returns what the server would get and how often a password was asked for."""
    asked, served = [], []

    def ask(**kwargs):
        asked.append(kwargs)
        if untick and kwargs['stay'] is not None:
            kwargs['stay'].wanted = False
        return answer

    def server(_env, _port, **kwargs):
        served.append(kwargs)
        if kwargs['on_ready'] is not None:
            kwargs['on_ready']()
        return 0

    monkeypatch.setattr(run_myai, 'ask_password', ask)
    monkeypatch.setattr(run_myai, 'run_server', server)
    monkeypatch.setattr(run_myai, 'running_instance', lambda *_: False)
    monkeypatch.setattr(
        run_myai,
        'check_start',
        lambda *a, **k: {'ready': True, 'database_mode': 'encrypted', 'create_encrypted_database': False},
    )
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(profile), '--password-dialog', *options])
    assert run_myai.main() == 0
    return served, asked


def test_the_first_start_asks_and_the_next_one_does_not(tmp_path, windows_pc, monkeypatch):
    profile = _profile(tmp_path)
    served, asked = _start(monkeypatch, profile, answer=PASSWORD.encode())
    assert len(asked) == 1 and asked[0]['stay'].wanted and served[0]['saved_key']
    saved = stay_signed_in.load(profile)
    assert saved.password == PASSWORD and saved.key == served[0]['saved_key']
    served, asked = _start(monkeypatch, profile)
    assert asked == [] and served[0]['database_password'] == PASSWORD.encode()
    assert served[0]['saved_key'] == saved.key and served[0]['on_ready'] is None
    # Also at the Windows sign-in, without any window.
    served, asked = _start(monkeypatch, profile, '--background')
    assert asked == [] and served[0]['database_password'] == PASSWORD.encode() and not served[0]['open_browser']


def test_without_the_tick_or_on_another_system_nothing_is_kept(tmp_path, windows_pc, monkeypatch):
    profile = _profile(tmp_path)
    served, _ = _start(monkeypatch, profile, answer=PASSWORD.encode(), untick=True)
    assert served[0]['saved_key'] is None and not stay_signed_in.file(profile).exists()
    monkeypatch.setattr(stay_signed_in, 'available', lambda: False)
    served, asked = _start(monkeypatch, profile, answer=PASSWORD.encode())
    assert asked[0]['stay'] is None and served[0]['on_ready'] is None and not stay_signed_in.file(profile).exists()


def test_a_password_that_cannot_be_kept_does_not_stop_the_start(tmp_path, windows_pc, monkeypatch, capsys):
    profile = _profile(tmp_path)

    def refuse(*_):
        raise OSError('synthetic refusal')

    monkeypatch.setattr(stay_signed_in, '_protect', refuse)
    _start(monkeypatch, profile, answer=PASSWORD.encode())
    printed = capsys.readouterr().out
    assert 'nicht merken' in printed and PASSWORD not in printed


# ---------------------------------------------------------------- a second start signs the browser in


def _auth():
    sessions = iter(range(100))
    return SimpleNamespace(
        is_configured=True,
        users={'alice': {'password_hash': 'synthetic-hash'}},
        totp_enabled=lambda _: False,
        verify_password=lambda *_: True,
        create_session_trusted=lambda _: f'session-{next(sessions)}',
    )


def test_only_the_kept_key_makes_a_ticket_and_it_works_once(monkeypatch):
    saved = stay_signed_in.new(PASSWORD)
    key = start_key(saved.key, 'this-run')
    redeem = begin(_auth(), None, SignIn(PASSWORD), key)
    ticket = start_ticket(key)
    assert len(ticket) == 43 and redeem(ticket)[0] == 'alice'
    assert redeem(ticket) is None
    # The same ticket spelled differently (unused bits of the last character) stays used.
    alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
    assert all(redeem(ticket[:-1] + last) is None for last in alphabet)
    for wrong in (saved.key, start_key(saved.key, 'an-earlier-run'), start_key(secrets.token_bytes(32), 'this-run')):
        assert redeem(start_ticket(wrong)) is None
    assert redeem(secrets.token_urlsafe(32)) is None
    assert redeem(start_ticket(key)) is not None
    now = time.time()
    monkeypatch.setattr(profile_signin.time, 'time', lambda: now - 130)
    late = start_ticket(key)
    monkeypatch.setattr(profile_signin.time, 'time', lambda: now)
    assert redeem(late) is None


def test_a_ticket_needs_the_kept_password_and_ends_with_a_changed_one():
    key = secrets.token_bytes(32)
    assert begin(_auth(), None, SignIn(PASSWORD)) is None
    assert begin(_auth(), None, SignIn(PASSWORD), b'') is None
    assert begin(_auth(), secrets.token_urlsafe(32), SignIn(PASSWORD))(start_ticket(key)) is None
    auth = _auth()
    redeem = begin(auth, None, SignIn(PASSWORD), key)
    auth.users['alice']['password_hash'] = 'changed'
    assert redeem(start_ticket(key)) is None
    auth = _auth()
    auth.totp_enabled = lambda _: True
    assert begin(auth, None, SignIn(PASSWORD), key) is None


@pytest.fixture
def auth_app():
    app = FastAPI()
    manager = SimpleNamespace(
        validate_token=lambda token: token == 'valid',
        get_username_for_token=lambda token: 'alice' if token == 'valid' else None,
        revoke_token=lambda token: None,
        revoke_user_sessions=lambda *_: 0,
        change_password=lambda user, current, new: current == PASSWORD,
        get_privileges=lambda user: {},
        signup_enabled=False,
        status=lambda token: {'authenticated': token == 'valid'},
    )
    app.include_router(setup_auth_routes(manager))
    app.state.forgotten = []
    app.state.signin_remembered = lambda: not app.state.forgotten
    app.state.forget_signin = lambda: app.state.forgotten.append(True) or True
    return app


def _client(app, token=None):
    from fastapi.testclient import TestClient

    return TestClient(app, cookies={SESSION_COOKIE: token} if token else None)


def test_signing_out_and_a_changed_password_forget_it(auth_app):
    forgotten = auth_app.state.forgotten
    # Another page or program without a session cannot end it.
    _client(auth_app).post('/api/auth/logout')
    _client(auth_app, 'expired').post('/api/auth/logout')
    assert _client(auth_app).delete('/api/auth/stay-signed-in').status_code == 401
    wrong = {'current_password': 'falsch', 'new_password': 'neues-passwort-1'}
    assert _client(auth_app, 'valid').post('/api/auth/change-password', json=wrong).status_code == 400
    assert forgotten == []
    assert _client(auth_app, 'valid').get('/api/auth/status').json()['stay_signed_in'] is True
    assert _client(auth_app).get('/api/auth/status').json()['stay_signed_in'] is False
    _client(auth_app, 'valid').post('/api/auth/logout')
    assert len(forgotten) == 1
    right = {**wrong, 'current_password': PASSWORD}
    assert _client(auth_app, 'valid').post('/api/auth/change-password', json=right).status_code == 200
    assert _client(auth_app, 'valid').delete('/api/auth/stay-signed-in').status_code == 200
    assert len(forgotten) == 3


def test_a_password_that_could_not_be_forgotten_is_said(auth_app):
    auth_app.state.forget_signin = lambda: False
    refused = _client(auth_app, 'valid').delete('/api/auth/stay-signed-in')
    assert refused.status_code == 500 and 'nicht löschen' in refused.json()['detail']
    out = _client(auth_app, 'valid').post('/api/auth/logout')
    assert out.status_code == 200 and 'ohne Passwort' in out.json()['notice']
    assert 'Max-Age=0' in out.headers['set-cookie']
    body = {'current_password': PASSWORD, 'new_password': 'neues-passwort-1'}
    changed = _client(auth_app, 'valid').post('/api/auth/change-password', json=body)
    assert changed.status_code == 200 and changed.json()['notice'].startswith('Passwort geändert.')
    # Signed out already: nothing to say.
    assert _client(auth_app).post('/api/auth/logout').json() == {'ok': True}


def test_the_start_signs_in_with_an_ordinary_session_cookie(auth_app, monkeypatch):
    monkeypatch.setenv('APP_PORT', '8765')
    auth_app.state.redeem_profile_signin = lambda ticket: ('alice', 'valid')
    body = {'username': '', 'password': '', 'remember': False, 'startup_ticket': 'a' * 43}
    headers = {'origin': 'http://127.0.0.1:8765'}
    signed_in = _client(auth_app).post('/api/auth/login', json=body, headers=headers)
    assert signed_in.status_code == 200 and f'{SESSION_COOKIE}=valid' in signed_in.headers['set-cookie']
    assert auth_app.state.signin_remembered() and 'max-age' not in signed_in.headers['set-cookie'].lower()


def test_the_start_at_login_is_offered_with_a_kept_password(tmp_path, windows_pc, monkeypatch):
    profile = _profile(tmp_path)
    monkeypatch.setattr(desktop_background, 'profile_mode', lambda _directory: 'encrypted')
    monkeypatch.setattr(background_mode, 'profile_mode', lambda _directory: 'encrypted')
    for name in ('_windows_autostart', '_linux_autostart'):
        monkeypatch.setattr(desktop_background, name, lambda *_: True)
    assert background_mode._state(profile, False)['protected'] is True
    with pytest.raises(ValueError, match='MyAI-Passwort'):
        desktop_background.configure_autostart(tmp_path, profile, 'autostart-enable')
    stay_signed_in.save(profile, stay_signed_in.new(PASSWORD))
    assert background_mode._state(profile, False)['protected'] is False
    assert desktop_background.configure_autostart(tmp_path, profile, 'autostart-enable') is True


# ---------------------------------------------------------------- the start without a terminal window


@pytest.fixture
def no_terminal(monkeypatch):
    shown = []
    monkeypatch.setattr(desktop_start, 'without_terminal', True)
    for name, value in (('_quiet', False), ('_log_path', None), ('_own_turn', None)):
        monkeypatch.setattr(desktop_start, name, value)
    monkeypatch.setattr(desktop_start, '_message_box', lambda text, problem=False: shown.append(text))
    for module in (desktop_start, launcher):
        monkeypatch.setattr(module, 'notice', lambda text: None)
    monkeypatch.setattr(sys, 'stdout', None)
    monkeypatch.setattr(sys, 'stderr', None)
    yield shown
    if desktop_start._own_turn is not None:
        os.close(desktop_start._own_turn)


def test_a_problem_shows_as_a_window_and_stands_in_the_log(tmp_path, no_terminal, monkeypatch):
    monkeypatch.setattr(run_myai, 'running_instance', lambda *_: False)
    report = {
        'ready': False, 'python': '3', 'platform': 'win32', 'missing_modules': [], 'missing_files': [],
        'port_error': 'Port 8765 ist belegt', 'data_error': None, 'limits': [],
    }  # fmt: skip
    monkeypatch.setattr(run_myai, 'check_start', lambda *a, **k: report)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--open-browser'])
    assert run_myai.run() == 1
    log = tmp_path / device_wipe.LOG_NAME
    assert len(no_terminal) == 1 and 'anderes Programm' in no_terminal[0] and str(log) in no_terminal[0]
    assert 'Port 8765 ist belegt' in log.read_text(encoding='utf-8')


def test_every_refusal_and_crash_of_the_start_shows_as_a_window(tmp_path, no_terminal, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--port', '80'])
    with pytest.raises(SystemExit):
        run_myai.run()
    assert no_terminal.pop() == 'Port muss zwischen 1024 und 65535 liegen'

    def crash(*_args):
        raise RuntimeError('synthetic crash')

    monkeypatch.setattr(run_myai, '_start', crash)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant')])
    assert run_myai.run() == 1
    assert no_terminal.pop().startswith('MyAI konnte nicht starten.')
    assert 'synthetic crash' in (tmp_path / device_wipe.LOG_NAME).read_text(encoding='utf-8')


def test_a_server_that_fails_to_start_shows_as_a_window(tmp_path, no_terminal, monkeypatch):
    failed = SimpleNamespace(poll=lambda: 3, returncode=3)
    monkeypatch.setattr(launcher.subprocess, 'Popen', lambda *a, **k: failed)
    monkeypatch.setattr('sys.stderr', io.StringIO())
    assert launcher.run_server({}, 8765) == 3
    assert no_terminal == ['MyAI konnte nicht starten.']


@pytest.mark.parametrize('background', [False, True])
def test_a_missing_package_shows_as_a_window(monkeypatch, background):
    from myai.app import message_box

    shown = []
    monkeypatch.setattr(message_box, 'show', lambda text, problem=False: shown.append(text))
    monkeypatch.setitem(sys.modules, 'myai.app.brain_database', None)
    monkeypatch.setattr(sys, 'stderr', None)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', *(['--background'] if background else [])])
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(run_myai.__file__, run_name='__main__')
    assert ended.value.code == 1
    if background:
        assert shown == []
    else:
        assert 'Installiere MyAI noch einmal' in shown[0] and 'brain_database' in shown[0]


SERVER = '''
import http.server
import os
import sys

print('2026-01-01 - myai - INFO - private before', flush=True)
if os.environ['APP_PORT'] == 'fails':
    raise SystemExit('ERROR: the reason')


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('X-MyAI-Mode', 'local-assistant')
        self.send_header('X-MyAI-Instance', os.environ['MYAI_INSTANCE_TOKEN'])
        self.end_headers()

    def log_message(self, *args):
        pass


server = http.server.HTTPServer(('127.0.0.1', int(os.environ['APP_PORT'])), Health)
print('ERROR: private while starting', file=sys.stderr, flush=True)
server.handle_request()
for _ in range(20_000):
    print('private afterwards', file=sys.stderr)
'''


@pytest.mark.skipif(os.name == 'nt', reason='Windows starts its own server module')
@pytest.mark.parametrize('protected', [True, False])
def test_the_log_of_a_protected_profile_holds_only_the_start(tmp_path, no_terminal, monkeypatch, protected):
    (tmp_path / 'uvicorn.py').write_text(SERVER, encoding='utf-8')
    monkeypatch.setattr(launcher, 'ROOT', tmp_path)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    password = PASSWORD.encode() if protected else None
    for app_port, code in ((str(port), 0), ('fails', 1)):
        with desktop_start.open_log(tmp_path / 'assistant') as log:
            env = {**os.environ, 'APP_PORT': app_port}
            # A server that kept on writing into a pipe nobody reads would never end.
            assert launcher.run_server(env, port, database_password=password, background_log=log) == code
        text = (tmp_path / device_wipe.LOG_NAME).read_text(encoding='utf-8')
        assert ('private' in text) is not protected
        assert ('MyAI ist bereit' in text) is (code == 0) and ('ERROR: the reason' in text) is (code == 1)


def test_an_error_text_of_a_protected_profile_names_no_content(tmp_path, monkeypatch):
    monkeypatch.setattr(brain_database, '_database', (tmp_path / 'app.db', sqlite3))
    monkeypatch.setattr(brain_database, '_opener', sqlite3.connect)
    engine = create_engine('sqlite://', **brain_database.engine_options())
    with pytest.raises(SQLAlchemyError) as error, engine.connect() as database:
        database.execute(sql_text('insert into missing values (:note)'), {'note': 'Geheimnis'})
    assert 'missing' in str(error.value) and 'Geheimnis' not in str(error.value)


def test_the_start_at_login_never_shows_a_window(tmp_path, no_terminal, monkeypatch):
    monkeypatch.setattr(run_myai, 'running_instance', lambda *_: False)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--background'])
    with pytest.raises(SystemExit):
        run_myai.run()
    assert no_terminal == []
    assert 'eingerichtetes Profil' in (tmp_path / device_wipe.LOG_NAME).read_text(encoding='utf-8')


def test_a_second_click_waits_for_the_first_start(tmp_path, no_terminal, monkeypatch):
    profile = tmp_path / 'assistant'
    first = desktop_start.wait_lock(tmp_path / desktop_start.LOCK_NAME, 0)
    answers = iter([False, False, True])
    assert desktop_start.take_turn(profile, lambda: next(answers)) == 'running'
    monkeypatch.setattr(desktop_start, '_WAIT_SECONDS', 0)
    assert desktop_start.take_turn(profile, lambda: False) == 'busy'
    os.close(first)
    assert desktop_start.take_turn(profile, lambda: False) == 'start'


def test_a_waiting_second_click_soon_says_where_to_look(tmp_path, no_terminal, monkeypatch):
    first = desktop_start.wait_lock(tmp_path / desktop_start.LOCK_NAME, 0)
    said, now = [], [0]
    monkeypatch.setattr(desktop_start.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(desktop_start.time, 'sleep', lambda _seconds: now.__setitem__(0, now[0] + 3))
    label = SimpleNamespace(configure=lambda text: said.append(text))
    window = SimpleNamespace(winfo_children=lambda: [label], update=lambda: said.append(None))
    monkeypatch.setattr(desktop_password, '_notice', window)
    answers = iter([False, False, False, True])
    assert desktop_start.take_turn(tmp_path / 'assistant', lambda: next(answers)) == 'running'
    os.close(first)
    # 0 and 3 seconds: only kept alive; 6 seconds: the text, in the window that is already there.
    assert said[:2] == [None, None] and 'Anmeldung hinter einem anderen Fenster' in said[2] and said[3:] == [None]


def test_a_running_myai_opens_signed_in_and_an_older_one_is_named(tmp_path, windows_pc, no_terminal, monkeypatch):
    profile = _profile(tmp_path)
    (tmp_path / 'myai-background.log').write_text('from the running MyAI')
    stay_signed_in.save(profile, stay_signed_in.new(PASSWORD))
    launcher._write_instance(tmp_path / 'myai-instance', 'this-run')
    opened = []
    monkeypatch.setattr(run_myai, 'running_instance', lambda *_: True)
    monkeypatch.setattr(run_myai, 'running_version', lambda _port: '1')
    monkeypatch.setenv('MYAI_OPEN_IN_BROWSER', '1')
    monkeypatch.setattr('webbrowser.open', lambda url: opened.append(url) or True)
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(profile), '--open-browser'])
    assert run_myai.run() == 0
    page, ticket = opened[0].split('#myai-start=')
    assert page == 'http://127.0.0.1:8765/login'
    key = start_key(stay_signed_in.load(profile).key, 'this-run')
    assert begin(_auth(), None, SignIn(PASSWORD), key)(ticket) is not None
    assert len(no_terminal) == 1 and 'bisherigen Fassung 1' in no_terminal[0]
    assert (tmp_path / 'myai-background.log').read_text() == 'from the running MyAI'


# ---------------------------------------------------------------- the installed starter


def test_the_windows_starter_needs_no_terminal_and_an_earlier_one_is_updated(tmp_path, monkeypatch):
    text = installer.windows_launcher(123).decode()
    assert text.splitlines()[0] == '@rem MyAI-Desktop-Release 123' and len(text) <= 1024
    start = next(line for line in text.splitlines() if line.startswith('start '))
    assert start.startswith('start "" "%MYAI_RELEASE%\\.venv\\Scripts\\pythonw.exe"') and '%*' not in start
    launcher_file = tmp_path / 'start-myai.cmd'
    launcher_file.write_bytes(installer.former_windows_launcher(101))
    monkeypatch.setattr(installer, 'os', SimpleNamespace(name='nt'))
    assert installer.active_version(launcher_file) == 101
    launcher_file.write_bytes(installer.windows_launcher(102))
    assert installer.active_version(launcher_file) == 102
    launcher_file.write_bytes(installer.windows_launcher(102) + b'echo other\r\n')
    with pytest.raises(ValueError, match='andere Datei'):
        installer.active_version(launcher_file)


# ---------------------------------------------------------------- the real server

START = """
import sys
import webbrowser
import run_myai
from myai.app import stay_signed_in
from myai.app.profile_signin import new_account

def unprotect(data, entropy):
    if not data.startswith(entropy):
        raise OSError('synthetic refusal')
    return data[len(entropy):][::-1]

stay_signed_in.available = lambda: True
stay_signed_in._protect = lambda data, entropy: entropy + data[::-1]
stay_signed_in._unprotect = unprotect

def ask(*, account, stay, **_options):
    print('ASKED', flush=True)
    return new_account('Petra', PASSWORD) if account else None

import os
os.environ['MYAI_OPEN_IN_BROWSER'] = '1'
run_myai.ask_password = ask
webbrowser.open = lambda url: print('BROWSER', url, flush=True) or True
raise SystemExit(run_myai.run())
"""


@contextmanager
def _myai(tmp_path, port, name):
    log = tmp_path / f'{name}.log'
    command = [sys.executable, '-B', '-c', START.replace('PASSWORD', repr(PASSWORD)), '--port', str(port)]
    command += ['--data-dir', str(tmp_path / 'profile'), '--open-browser', '--password-dialog', '--protect-new-profile']
    with log.open('wb') as output:
        process = subprocess.Popen(command, cwd=configuration.ROOT, stdout=output, stderr=subprocess.STDOUT)
    try:
        yield process, log
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            process.wait(timeout=30)
        assert PASSWORD not in log.read_text(encoding='utf-8')


def _browser_page(process, log):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        pages = [line for line in log.read_text(encoding='utf-8').splitlines() if line.startswith('BROWSER ')]
        if pages:
            return pages[0].removeprefix('BROWSER ')
        assert process.poll() in (None, 0), log.read_text(encoding='utf-8')
        time.sleep(0.1)
    pytest.fail(log.read_text(encoding='utf-8'))


@pytest.mark.skipif(os.name == 'nt', reason='Windows uses its own encryption')
def test_first_start_next_start_already_running_and_signed_out(tmp_path):
    pytest.importorskip('sqlcipher3')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    kept = stay_signed_in.file(tmp_path / 'profile')

    def sign_in(client, page):
        address, ticket = page.split('#myai-start=')
        assert address == url + '/login'
        body = {'username': '', 'password': '', 'remember': False, 'startup_ticket': ticket}
        return client.post('/api/auth/login', headers={'Origin': url}, json=body).status_code

    with httpx.Client(base_url=url, trust_env=False, timeout=30) as client:
        with _myai(tmp_path, port, 'first') as (process, log):
            assert sign_in(client, _browser_page(process, log)) == 200
            assert 'ASKED' in log.read_text() and kept.is_file() and PASSWORD.encode() not in kept.read_bytes()
        with _myai(tmp_path, port, 'next') as (process, log):
            assert sign_in(client, _browser_page(process, log)) == 200
            assert 'ASKED' not in log.read_text()
            with _myai(tmp_path, port, 'second') as (again, second):
                page = _browser_page(again, second)
                assert again.wait(timeout=30) == 0 and 'läuft bereits' in second.read_text()
                with httpx.Client(base_url=url, trust_env=False, timeout=30) as new_browser:
                    assert sign_in(new_browser, page) == 200
                    assert new_browser.get('/api/auth/status').json()['authenticated']
                    assert sign_in(new_browser, page) == 401
            client.cookies.clear()
            assert client.post('/api/auth/logout').status_code == 200 and kept.is_file()
            with _myai(tmp_path, port, 'third') as (again, third):
                assert sign_in(client, _browser_page(again, third)) == 200
            assert client.post('/api/auth/logout').status_code == 200 and not kept.exists()
            with _myai(tmp_path, port, 'fourth') as (again, fourth):
                assert _browser_page(again, fourth) == url
        with _myai(tmp_path, port, 'asks again') as (process, log):
            assert process.wait(timeout=60) == 0 and 'ASKED' in log.read_text()
