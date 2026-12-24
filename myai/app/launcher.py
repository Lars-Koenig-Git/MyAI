"""Local startup checks and supervision; never installs or contacts providers."""

from collections import deque
import importlib.util
import json
import os
import signal
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from contextlib import suppress
from pathlib import Path

from myai.app.configuration import ROOT, validate_data_directory
from myai.app.brain_database import PASSWORD_PIPE_ENV, needs_protected_setup, profile_mode
from myai.app.desktop_password import notice, notice_shown, refresh_notice
from myai.app.desktop_start import show_problem
from myai.app.profile_signin import ACCOUNT_PIPE_ENV, START_KEY_ENV, TICKET_ENV, SignIn, start_key

CORE_MODULES = (
    'uvicorn',
    'fastapi',
    'httpx',
    'pydantic',
    'pydantic_settings',
    'sqlalchemy',
    'cryptography',
    'bcrypt',
    'multipart',
    'dotenv',
    'markdown',
    'nh3',
    'icalendar',
    'dateutil',
    'caldav',
    'pyotp',
    'qrcode',
    'mcp',
    'httpx2',
    'bs4',
    'charset_normalizer',
    'numpy',
    'youtube_transcript_api',
    'pypdf',
)
CORE_FILES = (
    'myai/app/server.py',
    'myai/app/boundary.py',
    'myai/app/application.py',
    'myai/web/index.html',
    'myai/web/js/myaiAssistant.js',
    'myai/web/js/myaiDevicePreview.js',
    'myai/web/js/myaiVoice.js',
    'myai/web/myai-base.css',
    'myai/web/tokens.css',
)


def check_start(port, *, root=ROOT, data_dir=None, create_encrypted_database=False, protect_new_profile=False):
    """Read-only checks; no app import, data folder, credentials or remote calls."""
    modules = CORE_MODULES + ('win32api', 'win32event') if os.name == 'nt' else CORE_MODULES
    missing_modules = [name for name in modules if importlib.util.find_spec(name) is None]
    missing_files = [name for name in CORE_FILES if not (root / name).is_file()]
    port_error = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if os.name == 'posix':
                # Match the server's bind behavior when a closed connection is in TIME_WAIT.
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', port))
    except OSError:
        port_error = (
            f'Port {port} ist belegt oder kann nicht geöffnet werden. Bestehendes MyAI verwenden oder --port wählen.'
        )
    data_error = None
    database_mode = None
    create_profile = create_encrypted_database
    if data_dir is not None:
        try:
            directory = validate_data_directory(data_dir)
            if protect_new_profile and needs_protected_setup(directory):
                create_profile = True
            database_mode = profile_mode(directory, create=create_profile)
            if database_mode == 'encrypted' and importlib.util.find_spec('sqlcipher3') is None:
                missing_modules.append('sqlcipher3')
        except (ValueError, OSError) as error:
            data_error = str(error)
    return {
        'ready': not (missing_modules or missing_files or port_error or data_error),
        'python': sys.version.split()[0],
        'platform': sys.platform,
        'missing_modules': missing_modules,
        'missing_files': missing_files,
        'port_error': port_error,
        'data_error': data_error,
        'database_mode': database_mode,
        'create_encrypted_database': create_profile,
        'limits': [
            'Die Prüfung installiert nichts und prüft keine Modellschlüssel.',
            'Sprache, Google-Konto und Geräteabgleich sind separate Einrichtungen.',
            'Schreibbarkeit und Datenordnersperre werden beim tatsächlichen Start geprüft.',
        ],
    }


def print_check(report, *, as_json=False):
    if as_json:
        print(json.dumps(report, indent=2))
        return
    print(f'MyAI-Startprüfung: {"bereit" if report["ready"] else "Einrichtung nötig"}')
    print(f'Python {report["python"]} auf {report["platform"]}')
    if report['missing_modules']:
        print('Python-Pakete fehlen: ' + ', '.join(report['missing_modules']))
        print('Siehe den Abschnitt Starten in README.md zur MyAI-Pythonumgebung.')
    if report['missing_files']:
        print('App-Dateien fehlen: ' + ', '.join(report['missing_files']))
    if report['port_error']:
        print(report['port_error'])
    if report.get('data_error'):
        print(report['data_error'])
    for limit in report['limits']:
        print(limit)


def start_problem(report):
    """The same in plain words, for a start without a terminal."""
    if report['port_error']:
        return (
            'MyAI kann nicht starten, weil ein anderes Programm seinen Platz im Netzwerk dieses PCs belegt. '
            'Starte den PC neu und öffne dann MyAI.'
        )
    if report.get('data_error'):
        return f'MyAI kann nicht starten: {report["data_error"]}'
    missing = report['missing_modules'] + report['missing_files']
    return 'MyAI ist nicht vollständig eingerichtet. Installiere MyAI noch einmal. Es fehlt: ' + ', '.join(missing)


def _stop_child(process):
    """Only our own child; give its ASGI shutdown and audio cleanup time."""
    if process.poll() is not None:
        return
    try:
        if os.name == 'nt':
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
        process.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                process.kill()
                process.wait()


def _write_instance(path, token):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, 'w', encoding='ascii') as target:
        target.write(token)


def instance_token(instance_file):
    try:
        return Path(instance_file).read_text(encoding='ascii').strip()
    except (OSError, ValueError):
        return ''


def running_instance(port, instance_file):
    """True if the MyAI on this port is the one that wrote the instance file."""
    token = instance_token(instance_file)
    if not token:
        return False
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with client.open(f'http://127.0.0.1:{port}/api/health', timeout=1) as response:
            return (
                response.status == 200
                and response.headers.get('X-MyAI-Mode') == 'local-assistant'
                and secrets.compare_digest(response.headers.get('X-MyAI-Instance', ''), token)
            )
    except (urllib.error.URLError, OSError, ValueError):
        return False


def running_version(port):
    """The build number of the MyAI that runs on this port, empty when it does not say."""
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with client.open(f'http://127.0.0.1:{port}/api/version', timeout=3) as response:
            return str(json.load(response).get('app') or '')
    except (OSError, ValueError, AttributeError):
        return ''


def signin_page(url, ticket):
    return f'{url}/login#myai-start={ticket}' if ticket else url


_APP_BROWSERS = {
    # Edge before Chrome. Windows: the name on PATH and the folder below the usual program folders.
    'win32': (
        ('msedge.exe', ('Microsoft', 'Edge', 'Application')),
        ('chrome.exe', ('Google', 'Chrome', 'Application')),
    ),
    'linux': ('microsoft-edge', 'google-chrome', 'chromium', 'chromium-browser'),
}


def _app_browser(which, platform):
    """An installed browser that can open an app window, else None. Only looks, never installs."""
    if platform == 'win32':
        for name, folder in _APP_BROWSERS[platform]:
            found = which(name)
            if found:
                return found
            for variable in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
                base = os.environ.get(variable)
                if base and os.path.isfile(candidate := os.path.join(base, *folder, name)):
                    return candidate
    elif platform == 'linux' and (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        # Without a screen a browser would start and end at once, and nobody would be told the address.
        for name in _APP_BROWSERS[platform]:
            found = which(name)
            if found:
                return found
    return None


def _local_page(url):
    if not url.startswith(('http://127.0.0.1:', 'http://localhost:')):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    # "http://127.0.0.1:1@example.org" starts local but leads elsewhere.
    return parts.hostname in ('127.0.0.1', 'localhost') and '@' not in parts.netloc


def open_app_window(url, *, which=None, popen=None, open_browser=None, platform=None):
    """Open MyAI in its own window without tabs and address bar, else in the usual browser.

    Only this PC's addresses are opened; False if nothing was opened. A start ticket in the address goes to
    the browser on its command line, so other programs on this PC could read it there; it is never sent
    over the network (it follows the #) and works only once.
    MYAI_OPEN_IN_BROWSER=1 always uses the usual browser. Runs in the launcher, which has no guard.
    """
    if not _local_page(url):
        return False
    # Looked up at call time, so a replaced webbrowser.open or subprocess.Popen is honoured.
    which = which or shutil.which
    popen = popen or subprocess.Popen
    open_browser = open_browser or webbrowser.open
    platform = platform or sys.platform
    if os.environ.get('MYAI_OPEN_IN_BROWSER') != '1':
        browser = _app_browser(which, platform)
        if browser:
            if platform == 'win32':
                # DETACHED_PROCESS and CREATE_NEW_PROCESS_GROUP; the names exist only on Windows.
                detached = {'creationflags': 0x00000008 | 0x00000200}
            else:
                detached = {'start_new_session': True}
            try:
                popen(
                    [browser, f'--app={url}', '--new-window'],
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **detached,
                )
                return True
            except OSError:
                pass  # The usual browser still works.
    return open_browser(url)


class _StartMessages:
    """What the server of a protected profile prints. It can hold private text, so none of it is written
    down, except when the server ends before it was ready: then the log gets the reason."""

    def __init__(self, source):
        self._lines = deque(maxlen=500)
        self._started = threading.Event()
        self._reader = threading.Thread(target=self._read, args=(source,), daemon=True)
        self._reader.start()

    def _read(self, source):
        with source:
            for line in source:
                if not self._started.is_set() and b' - INFO - ' not in line:
                    self._lines.append(line)

    def drop(self):
        """MyAI is ready: from now on everything the server prints is read and thrown away."""
        self._started.set()
        self._lines.clear()

    def write(self, log):
        self._reader.join(timeout=5)
        self._started.set()
        log.write(b''.join(self._lines).decode('utf-8', 'replace').replace('\r\n', '\n'))


def run_server(
    env,
    port,
    *,
    open_browser=False,
    database_password=None,
    background_log=None,
    instance_file=None,
    saved_key=None,
    on_ready=None,
):
    command = [
        sys.executable,
        '-B',
        '-m',
        'uvicorn',
        '--factory',
        'myai.app.server:create_app',
        '--host',
        '127.0.0.1',
        '--port',
        str(port),
        '--no-access-log',
        # An open page follows its terminal without end; MyAI closes all the same (inside the time of _stop_child).
        '--timeout-graceful-shutdown',
        '3',
    ]
    start_process = subprocess.Popen
    options = {'start_new_session': True}
    ready_timeout = 90  # A busy or slow computer can need a minute for the first import.
    if os.name == 'nt':
        from myai.app.windows_server import start_process

        executable = Path(sys.executable)
        if executable.name.lower() == 'pythonw.exe':
            # Started by pythonw: the server itself runs as python.exe without a window.
            executable = executable.with_name('python.exe')
        command = [str(executable), '-X', 'utf8', '-B', '-m', 'myai.app.windows_server']
        options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
        if background_log is not None:
            # Started by pythonw; the server must not open a console window.
            options['creationflags'] |= subprocess.CREATE_NO_WINDOW
        ready_timeout = 180  # A cold start can read the app over the WSL share.
    process = None
    start_messages = None
    stopped = False
    signals = (signal.SIGTERM, signal.SIGINT)
    if os.name == 'nt':
        signals += (signal.SIGBREAK,)
    old_signals = {number: signal.getsignal(number) for number in signals}

    def terminate(*_):
        nonlocal stopped
        stopped = True

    try:
        # Handlers defer cancellation until the child reference exists; a signal
        # during Popen must not strand a newly spawned process.
        for number in old_signals:
            signal.signal(number, terminate)
        instance = secrets.token_urlsafe(24)
        child_env = {**env, 'MYAI_INSTANCE_TOKEN': instance}
        signin_ticket = None
        if database_password is not None:
            options['stdin'] = subprocess.PIPE
            child_env[PASSWORD_PIPE_ENV] = '1'
            if saved_key is not None:
                child_env[START_KEY_ENV] = start_key(saved_key, instance).hex()
            if open_browser:
                signin_ticket = secrets.token_urlsafe(32)
                child_env[TICKET_ENV] = signin_ticket
            if isinstance(database_password, SignIn):
                child_env[ACCOUNT_PIPE_ENV] = '1'
                # O1 ST1: the name as typed goes over; the server keeps the lower-case sign-in name beside it.
                account = {
                    'username': database_password.shown_name or database_password.new_username,
                    'password': database_password.password,
                }
                if database_password.join is not None:
                    account['join'] = database_password.join  # U7: applied by the server after unlock
                database_password = json.dumps(account).encode('utf-8')
        if background_log is not None:
            # Without a window the server's messages go to a small log next to the profile.
            # A protected profile's log says only why a start failed.
            options['stdout'], options['stderr'] = background_log, subprocess.STDOUT
            if database_password is not None:
                options['stdout'] = subprocess.PIPE
        process = start_process(command, cwd=ROOT, env=child_env, **options)
        if options.get('stdout') == subprocess.PIPE:
            start_messages = _StartMessages(process.stdout)
        if database_password is not None:
            try:
                with process.stdin:
                    process.stdin.write(database_password)
            except BrokenPipeError:
                pass  # The child reports its startup failure on stderr.
            del database_password
        # Bypass inherited proxy settings. Read only our loopback health route.
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f'http://127.0.0.1:{port}'
        deadline = time.monotonic() + ready_timeout
        while not stopped and process.poll() is None and time.monotonic() < deadline:
            try:
                with client.open(url + '/api/health', timeout=0.5) as response:
                    ready = (
                        response.status == 200
                        and response.headers.get('X-MyAI-Mode') == 'local-assistant'
                        and secrets.compare_digest(response.headers.get('X-MyAI-Instance', ''), instance)
                    )
                if ready:
                    if start_messages is not None:
                        start_messages.drop()
                    if on_ready is not None:
                        on_ready()
                    if instance_file is not None:
                        # A4: a second start opens this MyAI only if it shows this secret.
                        _write_instance(instance_file, instance)
                    print(f'MyAI ist bereit: {url}', flush=True)
                    if open_browser:
                        # A missing browser never makes the running app unusable.
                        def open_page():
                            try:
                                if not open_app_window(signin_page(url, signin_ticket)):
                                    print(f'Bitte im Browser öffnen: {url}', flush=True)
                            except (OSError, webbrowser.Error):
                                print(f'Bitte im Browser öffnen: {url}', flush=True)

                        opener = threading.Thread(target=open_page, daemon=True)
                        opener.start()
                        if notice_shown():
                            # Windows lets the browser come to the front while MyAI's own window is there.
                            opener.join(timeout=5)
                    notice(None)
                    while not stopped:
                        try:
                            return process.wait(timeout=0.2)
                        except subprocess.TimeoutExpired:
                            pass
                    return 0
            except (urllib.error.URLError, OSError):
                pass
            refresh_notice()
            time.sleep(0.1)
        if stopped:
            return 0
        if process.poll() is not None:
            if start_messages is not None:
                start_messages.write(background_log)
            print('MyAI konnte nicht starten. Die Ursache steht in der Ausgabe darüber.', file=sys.stderr)
            show_problem('MyAI konnte nicht starten.')
            return process.returncode or 1
        print(f'MyAI wurde innerhalb von {ready_timeout} Sekunden nicht bereit. Start wird beendet.', file=sys.stderr)
        _stop_child(process)
        show_problem(
            f'MyAI war nach {ready_timeout // 60} Minuten noch nicht bereit. Vielleicht ist der PC gerade sehr '
            'beschäftigt. Öffne MyAI noch einmal.'
        )
        return 1
    except KeyboardInterrupt:
        return 0
    except OSError as error:
        print(f'Der MyAI-Startprozess konnte nicht ausgeführt werden: {error}', file=sys.stderr)
        show_problem('MyAI konnte nicht starten.')
        return 1
    finally:
        if instance_file is not None:
            with suppress(OSError):
                instance_file.unlink(missing_ok=True)
        try:
            if process is not None:
                _stop_child(process)
        finally:
            for number, handler in old_signals.items():
                signal.signal(number, handler)
