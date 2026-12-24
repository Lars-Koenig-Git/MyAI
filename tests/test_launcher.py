"""Startup checks and the actual local launcher, with disposable user data."""

import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import time
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from myai.app import configuration, launcher

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_start_check_does_not_import_app_or_create_data(tmp_path):
    target = tmp_path / 'never-created'
    result = subprocess.run(
        [
            sys.executable,
            '-B',
            str(ROOT / 'run_myai.py'),
            '--check',
            '--json',
            '--port',
            str(free_port()),
            '--data-dir',
            str(target),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)['ready']
    assert not target.exists()


def test_managed_start_creates_only_a_new_protected_profile(tmp_path):
    fresh = tmp_path / 'new-profile'
    port = free_port()
    startup = launcher.check_start(port, data_dir=fresh, protect_new_profile=True)
    assert startup['database_mode'] == 'encrypted' and startup['create_encrypted_database']
    assert not fresh.exists()

    from myai.app.brain_database import DB_NAME, KEY_FILE, SQLITE_HEADER, STAGING

    configuration.local_environment(fresh, port)
    stage = fresh / STAGING
    stage.mkdir()
    assert launcher.check_start(port, data_dir=fresh, protect_new_profile=True)['create_encrypted_database']
    (stage / KEY_FILE).write_bytes(b'synthetic-staged-envelope-marker')
    resumed = launcher.check_start(port, data_dir=fresh, protect_new_profile=True)
    assert resumed['database_mode'] == 'encrypted' and not resumed['create_encrypted_database']

    legacy = tmp_path / 'existing-profile'
    configuration.local_environment(legacy, port)
    database = legacy / DB_NAME
    database.write_bytes(SQLITE_HEADER)
    reopened = launcher.check_start(port, data_dir=legacy, protect_new_profile=True)
    assert reopened['database_mode'] == 'sqlite' and not reopened['create_encrypted_database']
    assert database.read_bytes() == SQLITE_HEADER


def test_missing_dependency_and_files_are_reported_without_app_import(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher.importlib.util, 'find_spec', lambda name: None if name == 'uvicorn' else object())
    report = launcher.check_start(free_port(), root=tmp_path)
    assert not report['ready'] and report['missing_modules'] == ['uvicorn']
    assert 'myai/app/application.py' in report['missing_files']
    assert not list(tmp_path.iterdir())


def test_busy_port_is_reported_without_creating_data(tmp_path):
    target = tmp_path / 'unused'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        result = subprocess.run(
            [
                sys.executable,
                '-B',
                str(ROOT / 'run_myai.py'),
                '--check',
                '--json',
                '--port',
                str(sock.getsockname()[1]),
                '--data-dir',
                str(target),
            ],
            capture_output=True,
            text=True,
        )
    report = json.loads(result.stdout)
    assert result.returncode == 1 and 'Port' in report['port_error']
    assert not target.exists()


def test_private_app_directory_preserves_mode_and_drops_inherited_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-not-inherited')
    monkeypatch.setenv('HTTPS_PROXY', 'https://synthetic.invalid')
    folder = tmp_path / 'app-private'
    env = configuration.local_environment(folder, 8765)
    assert (folder / configuration.ASSISTANT_MARKER).is_file()
    assert not {'OPENAI_API_KEY', 'HTTPS_PROXY'} & env.keys()
    assert env['DATABASE_URL'] == 'sqlite:///' + str(folder / 'app.db')
    monkeypatch.setattr(os, 'environ', env)
    assert configuration.require_demo_environment() == folder


def test_desktop_background_launcher_uses_the_same_mail_registration(tmp_path, monkeypatch):
    from myai.app import background_once

    path = tmp_path / configuration.MAIL_REGISTRATION
    path.write_text(
        json.dumps(
            {
                'google': {'client_id': 'saved-google', 'client_secret': 'saved-secret'},
                'microsoft': {'client_id': 'saved-microsoft'},
            }
        )
    )
    path.chmod(0o600)
    monkeypatch.setattr(configuration, 'desktop_install_root', lambda: tmp_path)
    monkeypatch.setenv('MYAI_MAIL_GOOGLE_CLIENT_ID', 'explicit-google')
    monkeypatch.delenv('MYAI_MAIL_GOOGLE_CLIENT_SECRET', raising=False)
    monkeypatch.delenv('MYAI_MAIL_MICROSOFT_CLIENT_ID', raising=False)
    profile = tmp_path / 'assistant'
    env = configuration.local_environment(profile, 8765)
    assert env['GOOGLE_MAIL_OAUTH_CLIENT_ID'] == 'explicit-google'
    assert 'GOOGLE_MAIL_OAUTH_CLIENT_SECRET' not in env
    assert env['MICROSOFT_MAIL_OAUTH_CLIENT_ID'] == 'saved-microsoft'

    monkeypatch.delenv('MYAI_MAIL_GOOGLE_CLIENT_ID')
    monkeypatch.setenv('MYAI_MAIL_GOOGLE_CLIENT_SECRET', 'unbound-secret')
    starts = []

    def start(_command, *, env, **_kwargs):
        starts.append(
            (
                env['GOOGLE_MAIL_OAUTH_CLIENT_ID'],
                env['GOOGLE_MAIL_OAUTH_CLIENT_SECRET'],
                env['MICROSOFT_MAIL_OAUTH_CLIENT_ID'],
            )
        )
        return subprocess.CompletedProcess([], 0)

    monkeypatch.setattr(background_once.subprocess, 'run', start)
    assert background_once.launch(profile, 8765) == 0
    assert starts == [('saved-google', 'saved-secret', 'saved-microsoft')]


def test_desktop_calendar_registration_prefers_complete_client_pairs(tmp_path, monkeypatch):
    monkeypatch.setattr(configuration, 'desktop_install_root', lambda: tmp_path)
    for connection in ('CALENDAR', 'MAIL'):
        for provider in ('GOOGLE', 'MICROSOFT'):
            for field in ('CLIENT_ID', 'CLIENT_SECRET'):
                monkeypatch.delenv(f'MYAI_{connection}_{provider}_{field}', raising=False)
    mail = tmp_path / configuration.MAIL_REGISTRATION
    mail.write_text(json.dumps({'google': {'client_id': 'mail-google', 'client_secret': 'mail-test-value'}}))
    mail.chmod(0o600)
    calendar = tmp_path / configuration.CALENDAR_REGISTRATION
    calendar.write_text(json.dumps({'microsoft': {'client_id': 'calendar-microsoft'}}))
    profile = tmp_path / 'assistant'

    env = configuration.local_environment(profile, 8765)
    assert env['GOOGLE_CALENDAR_OAUTH_CLIENT_ID'] == env['GOOGLE_MAIL_OAUTH_CLIENT_ID'] == 'mail-google'
    assert env['GOOGLE_CALENDAR_OAUTH_CLIENT_SECRET'] == env['GOOGLE_MAIL_OAUTH_CLIENT_SECRET'] == 'mail-test-value'
    assert env['MICROSOFT_CALENDAR_OAUTH_CLIENT_ID'] == 'calendar-microsoft'
    assert 'MICROSOFT_MAIL_OAUTH_CLIENT_ID' not in env

    calendar.write_text(
        json.dumps({'google': {'client_id': 'calendar-google', 'client_secret': 'calendar-test-value'}})
    )
    calendar.chmod(0o600)
    env = configuration.local_environment(profile, 8765)
    assert env['GOOGLE_CALENDAR_OAUTH_CLIENT_ID'] == 'calendar-google'
    assert env['GOOGLE_CALENDAR_OAUTH_CLIENT_SECRET'] == 'calendar-test-value'
    assert env['GOOGLE_MAIL_OAUTH_CLIENT_SECRET'] == 'mail-test-value'

    monkeypatch.setenv('MYAI_CALENDAR_GOOGLE_CLIENT_ID', 'override-google')
    env = configuration.local_environment(profile, 8765)
    assert env['GOOGLE_CALENDAR_OAUTH_CLIENT_ID'] == 'override-google'
    assert 'GOOGLE_CALENDAR_OAUTH_CLIENT_SECRET' not in env
    assert env['GOOGLE_MAIL_OAUTH_CLIENT_SECRET'] == 'mail-test-value'


def test_invalid_desktop_mail_registration_leaves_other_providers_and_local_start_available(
    tmp_path, monkeypatch, caplog
):
    path = tmp_path / configuration.MAIL_REGISTRATION
    path.write_text(
        json.dumps({'google': {'client_id': 'invalid\nsecret-marker'}, 'microsoft': {'client_id': 'saved-microsoft'}})
    )
    monkeypatch.setattr(configuration, 'desktop_install_root', lambda: tmp_path)
    for provider in ('GOOGLE', 'MICROSOFT'):
        monkeypatch.delenv(f'MYAI_MAIL_{provider}_CLIENT_ID', raising=False)
    profile = tmp_path / 'assistant'
    env = configuration.local_environment(profile, 8765)
    assert 'GOOGLE_MAIL_OAUTH_CLIENT_ID' not in env and env['MICROSOFT_MAIL_OAUTH_CLIENT_ID'] == 'saved-microsoft'
    assert 'Ungültige google-Registrierung' in caplog.text
    assert 'secret-marker' not in caplog.text
    path.write_bytes(b' ' * 8193)
    assert 'MICROSOFT_MAIL_OAUTH_CLIENT_ID' not in configuration.local_environment(profile, 8765)
    assert (profile / configuration.ASSISTANT_MARKER).is_file()


def test_guard_allows_only_marked_private_data_inside_home(tmp_path):
    home = tmp_path / 'synthetic-home'
    home.mkdir()
    data = home / 'myai-data'
    other = home / 'unrelated.txt'
    other.write_text('synthetic unrelated data')
    env = configuration.local_environment(data, 19879)
    env['HOME'] = str(home)
    code = '''
from pathlib import Path
import os
from myai.app.guard import install_demo_guard
from myai.app.configuration import require_demo_environment
data = require_demo_environment()
install_demo_guard(allow_model_network=True, data_dir=data)
(data / 'own.txt').write_text('synthetic own data')
assert (data / 'own.txt').read_text() == 'synthetic own data'
for path in (Path.home() / 'unrelated.txt', data / '.local-preserved' / 'denied.txt'):
    try:
        path.read_text()
    except PermissionError:
        pass
    else:
        raise AssertionError('Unrelated private contents must remain blocked')
'''
    result = subprocess.run(
        [sys.executable, '-B', '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_temporary_files_stay_in_the_private_data_folder_when_the_system_temp_is_in_home(tmp_path, monkeypatch):
    # Like Windows: the user's temp folder lies inside home, where the guard forbids writing.
    home = tmp_path / 'synthetic-home'
    system_temp = home / 'AppData' / 'Local' / 'Temp'
    system_temp.mkdir(parents=True)
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(system_temp))
    data = home / 'myai-data'
    env = configuration.local_environment(data, 19879)
    env['HOME'] = str(home)
    private = data / 'tmp'
    assert env['TEMP'] == env['TMP'] == env['TMPDIR'] == str(private)
    if os.name != 'nt':
        assert stat.S_IMODE(private.stat().st_mode) == 0o700
    code = """
import tempfile
from pathlib import Path
from myai.app.guard import install_demo_guard
from myai.app.configuration import require_demo_environment
data = require_demo_environment()
install_demo_guard(allow_model_network=True, data_dir=data)
with tempfile.TemporaryDirectory(prefix='myai-preview-') as directory:
    (Path(directory) / 'key.pem').write_bytes(b'synthetic')
    assert Path(directory).parent == data / 'tmp', directory
with tempfile.SpooledTemporaryFile(max_size=1) as spill:
    spill.write(b'more than one byte')
    spill.rollover()
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr
    assert list(system_temp.iterdir()) == []
    assert list(private.iterdir()) == []


def test_leftovers_of_a_crashed_run_are_removed_without_following_links(tmp_path):
    data = tmp_path / 'data'
    configuration.local_environment(data, 19879)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.txt').write_text('synthetic foreign file')
    private = data / 'tmp'
    (private / 'myai-preview-crash').mkdir()
    (private / 'myai-preview-crash' / 'key.pem').write_bytes(b'synthetic key')
    (private / 'stray.tmp').write_bytes(b'synthetic')
    (private / 'link').symlink_to(outside)
    configuration.clear_private_temp(data)
    assert list(private.iterdir()) == []
    assert (outside / 'keep.txt').read_text() == 'synthetic foreign file'


def test_temp_folder_link_in_the_data_folder_is_refused(tmp_path):
    data = tmp_path / 'data'
    configuration.local_environment(data, 19879)
    (data / 'tmp').rmdir()
    (data / 'tmp').symlink_to(tmp_path)
    with pytest.raises(ValueError):
        configuration.local_environment(data, 19879)


def test_guard_does_not_accept_a_different_private_directory(tmp_path):
    env = configuration.local_environment(tmp_path / 'data', 19879)
    code = '''
from myai.app.guard import install_demo_guard
try:
    install_demo_guard(allow_model_network=True, data_dir='.')
except ValueError:
    pass
else:
    raise AssertionError('Arbitrary directory was authorized')
'''
    result = subprocess.run(
        [sys.executable, '-B', '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_unmarked_nonempty_or_symlinked_marker_is_never_adopted(tmp_path):
    folder = tmp_path / 'unrelated'
    folder.mkdir()
    (folder / 'existing.txt').write_text('synthetic')
    with pytest.raises(ValueError):
        configuration.local_environment(folder, 8765)
    assert launcher.check_start(free_port(), data_dir=folder)['data_error']
    assert not (folder / configuration.ASSISTANT_MARKER).exists()
    folder = tmp_path / 'symlinked'
    folder.mkdir()
    marker = tmp_path / 'marker'
    marker.touch()
    (folder / configuration.ASSISTANT_MARKER).symlink_to(marker)
    with pytest.raises(ValueError):
        configuration.local_environment(folder, 8765)


def test_foreign_health_response_cannot_mark_our_failed_child_ready(tmp_path, monkeypatch, capsys):
    class ForeignApp(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('X-MyAI-Mode', 'local-assistant')
            self.send_header('X-MyAI-Instance', 'different-instance')
            self.end_headers()

        def log_message(self, *args):
            pass

    foreign = HTTPServer(('127.0.0.1', 0), ForeignApp)
    thread = threading.Thread(target=foreign.serve_forever, daemon=True)
    thread.start()
    opened = []
    monkeypatch.setattr(launcher.webbrowser, 'open', lambda url: opened.append(url))
    port = foreign.server_address[1]
    env = configuration.local_environment(tmp_path / 'own-data', port)
    try:
        assert launcher.run_server(env, port, open_browser=True) != 0
        assert not opened
        assert 'MyAI ist bereit:' not in capsys.readouterr().out
    finally:
        foreign.shutdown()
        thread.join()
        foreign.server_close()


PAGE = 'http://127.0.0.1:8765/login#myai-start=synthetic-ticket'


@pytest.fixture
def window(monkeypatch):
    """open_app_window with recorded starts; nothing real is launched."""
    monkeypatch.delenv('MYAI_OPEN_IN_BROWSER', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.setenv('DISPLAY', ':99')
    for variable in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        monkeypatch.delenv(variable, raising=False)
    calls = SimpleNamespace(started=[], browsed=[])

    def run(url=PAGE, *, installed=(), platform='linux', error=None):
        def popen(command, **options):
            if error:
                raise error
            calls.started.append((command, options))

        return launcher.open_app_window(
            url,
            which=lambda name: f'/synthetic/{name}' if name in installed else None,
            popen=popen,
            open_browser=lambda page: calls.browsed.append(page) or True,
            platform=platform,
        )

    calls.run = run
    return calls


@pytest.mark.parametrize(
    ('platform', 'installed', 'chosen'),
    [
        ('linux', ('microsoft-edge', 'google-chrome'), 'microsoft-edge'),
        ('linux', ('google-chrome', 'chromium'), 'google-chrome'),
        ('linux', ('chromium',), 'chromium'),
        ('linux', ('chromium-browser',), 'chromium-browser'),
        ('win32', ('chrome.exe', 'msedge.exe'), 'msedge.exe'),
        ('win32', ('chrome.exe',), 'chrome.exe'),
    ],
)
def test_app_window_is_started_without_a_shell(window, platform, installed, chosen):
    assert window.run(installed=installed, platform=platform)
    ((command, options),) = window.started
    assert command == [f'/synthetic/{chosen}', f'--app={PAGE}', '--new-window']
    assert options['shell'] is False
    assert options['stdin'] == options['stdout'] == options['stderr'] == subprocess.DEVNULL
    if platform == 'win32':
        assert options['creationflags'] and 'start_new_session' not in options
    else:
        assert options['start_new_session'] and 'creationflags' not in options
    assert not window.browsed


@pytest.mark.parametrize('variable', ['ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'])
@pytest.mark.parametrize(
    'program', [('Microsoft', 'Edge', 'Application', 'msedge.exe'), ('Google', 'Chrome', 'Application', 'chrome.exe')]
)
def test_windows_browser_outside_path_is_found(window, tmp_path, monkeypatch, variable, program):
    monkeypatch.setenv(variable, str(tmp_path))
    executable = tmp_path.joinpath(*program)
    executable.parent.mkdir(parents=True)
    executable.touch()
    assert window.run(platform='win32')
    assert window.started[0][0][0] == str(executable)
    assert not window.browsed


@pytest.mark.parametrize('url', ['http://localhost:8765', PAGE])
def test_both_local_names_are_opened(window, url):
    assert window.run(url, installed=('chromium',))
    assert window.started[0][0][1] == f'--app={url}'


@pytest.mark.parametrize(
    'url',
    [
        'https://example.org/',
        'http://127.0.0.1.example.org:80/',
        'http://127.0.0.1:80@example.org/',
        'http://localhost:pw@example.org/',
        'https://127.0.0.1:8765/',
        'file:///etc/hostname',
        '--no-sandbox',
        '',
    ],
)
def test_other_addresses_are_not_opened_at_all(window, url):
    assert not window.run(url, installed=('chromium',))
    assert not window.started and not window.browsed


def test_usual_browser_on_request(window, monkeypatch):
    monkeypatch.setenv('MYAI_OPEN_IN_BROWSER', '1')
    assert window.run(installed=('chromium',))
    assert not window.started and window.browsed == [PAGE]


@pytest.mark.parametrize('platform', ['linux', 'win32', 'darwin'])
def test_usual_browser_without_a_suitable_one(window, platform):
    installed = ('chromium', 'msedge.exe') if platform == 'darwin' else ('firefox',)
    assert window.run(installed=installed, platform=platform)
    assert not window.started and window.browsed == [PAGE]


def test_usual_browser_without_a_screen(window, monkeypatch):
    monkeypatch.delenv('DISPLAY')
    assert window.run(installed=('chromium',))
    assert not window.started and window.browsed == [PAGE]


def test_no_test_and_no_myai_started_by_one_can_open_a_window():
    code = "import os; print([n for n in ('DISPLAY', 'WAYLAND_DISPLAY', 'BROWSER') if n in os.environ], os.environ['MYAI_OPEN_IN_BROWSER'])"
    child = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True, timeout=20)
    assert child.stdout.strip() == '[] 1'
    assert launcher._app_browser(lambda name: f'/synthetic/{name}', 'linux') is None


def test_usual_browser_when_the_window_cannot_start(window):
    assert window.run(installed=('chromium',), error=OSError('synthetic'))
    assert window.browsed == [PAGE]


@pytest.mark.skipif(
    os.name != 'posix', reason='Tests Linux SIGTERM supervision; Windows needs its own runtime acceptance'
)
def test_actual_launcher_terminates_own_backend_and_reopens_private_data(tmp_path):
    port = free_port()
    data = tmp_path / 'private-app'
    log = tmp_path / 'startup.log'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    instances = []
    for attempt in range(2):
        with log.open('a') as output:
            process = subprocess.Popen(
                [sys.executable, '-B', str(ROOT / 'run_myai.py'), '--port', str(port), '--data-dir', str(data)],
                cwd=ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    assert process.poll() is None, log.read_text()[-3000:]
                    try:
                        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=0.5) as response:
                            if (
                                response.headers.get('X-MyAI-Mode') == 'local-assistant'
                                and log.read_text().count('MyAI ist bereit:') == attempt + 1
                            ):
                                instances.append(response.headers['X-MyAI-Instance'])
                                break
                    except OSError:
                        pass
                    time.sleep(0.1)
                else:
                    pytest.fail('Synthetic launcher did not become ready')
                process.send_signal(signal.SIGTERM)
                assert process.wait(timeout=20) == 0
                with socket.socket() as sock:
                    assert sock.connect_ex(('127.0.0.1', port)) != 0, 'Launcher left an orphaned backend'
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGTERM)
                    process.wait(timeout=20)
    text = log.read_text()
    assert text.count('MyAI ist bereit:') == 2
    assert text.count('Application shutdown complete.') >= 2
    assert (data / 'app.db').is_file()
    assert instances[0] and instances[1] and instances[0] != instances[1]


@pytest.mark.skipif(os.name != 'nt', reason='Exercises native Windows process handles')
@pytest.mark.parametrize('protected', [False, True])
def test_windows_backend_exits_when_only_launcher_is_killed(tmp_path, protected):
    import win32api
    import win32con
    import win32event

    port = free_port()
    data = tmp_path / 'profile'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # Run the actual launcher entry point. Replace only the local password
    # prompt so the synthetic protected profile can run without a console.
    start = """
import os
import run_myai
run_myai._profile_password = lambda **_: b'MyAI launcher test password only'
print(f'Test launcher process [{os.getpid()}]', flush=True)
raise SystemExit(run_myai.main())
"""
    profile_option = ['--protect-new-profile'] if protected else []
    rights = win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE
    for attempt in range(2):
        log = tmp_path / f'startup-{attempt}.log'
        with log.open('wb') as output:
            process = subprocess.Popen(
                [
                    sys.executable,
                    '-X',
                    'utf8',
                    '-B',
                    '-c',
                    start,
                    '--port',
                    str(port),
                    '--data-dir',
                    str(data),
                    *profile_option,
                ],
                cwd=ROOT,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            child = None
            try:
                deadline = time.monotonic() + 65
                while time.monotonic() < deadline:
                    text = log.read_text(encoding='utf-8', errors='replace')
                    assert process.poll() is None, text
                    if 'MyAI ist bereit:' in text:
                        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=2) as response:
                            assert response.headers['X-MyAI-Mode'] == 'local-assistant'
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail('Synthetic Windows launcher did not become ready')
                child_pid = int(re.search(r'Started server process \[(\d+)\]', text)[1])
                launcher_pid = int(re.search(r'Test launcher process \[(\d+)\]', text)[1])
                child = win32api.OpenProcess(rights, False, child_pid)
                starter = win32api.OpenProcess(rights, False, launcher_pid)
                try:
                    win32api.TerminateProcess(starter, 1)
                finally:
                    starter.Close()
                process.wait(timeout=20)
                assert win32event.WaitForSingleObject(child, 20_000) == win32event.WAIT_OBJECT_0
                assert 'Application shutdown complete.' in log.read_text(encoding='utf-8', errors='replace')
                with socket.socket() as sock:
                    assert sock.connect_ex(('127.0.0.1', port)) != 0
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=15)
                if child is not None:
                    if win32event.WaitForSingleObject(child, 0) == win32event.WAIT_TIMEOUT:
                        win32api.TerminateProcess(child, 1)
                        win32event.WaitForSingleObject(child, 5_000)
                    child.Close()
    assert (data / 'app.db').is_file()
