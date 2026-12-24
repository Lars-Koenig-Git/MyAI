import base64
from pathlib import Path
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from myai.app import desktop_background as timer
from myai.app import desktop_notice
from myai.app.configuration import ASSISTANT_MARKER
import run_myai


def test_installed_background_launch_handles_normal_launcher_arguments(tmp_path, monkeypatch):
    profile = tmp_path / 'assistant'
    monkeypatch.setattr(run_myai, 'desktop_install_root', lambda: tmp_path)

    def launched(data_dir, port):
        assert data_dir == profile and port == 8765
        return 42

    monkeypatch.setattr('myai.app.background_once.launch', launched)
    monkeypatch.setattr(
        sys,
        'argv',
        [
            'run_myai.py',
            '--data-dir',
            str(profile),
            '--open-browser',
            '--password-dialog',
            '--protect-new-profile',
            '--background-once',
        ],
    )
    assert run_myai.main() == 42


def test_protected_profile_never_enrolls_os_timer(tmp_path, monkeypatch):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    (profile / ASSISTANT_MARKER).touch()
    (profile / 'app.db').touch()
    monkeypatch.setattr(timer, 'profile_mode', lambda _directory: 'encrypted')
    monkeypatch.setattr(timer, '_windows_timer', lambda *_: pytest.fail('must not enroll a protected profile'))
    monkeypatch.setattr(timer, '_systemd_timer', lambda *_: pytest.fail('must not enroll a protected profile'))
    with pytest.raises(ValueError, match='Hinweis bei geschlossener App'):
        timer.configure(tmp_path, profile, 'enable')


def test_protected_profile_can_enroll_its_explicit_closed_notice(tmp_path, monkeypatch):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    (profile / ASSISTANT_MARKER).touch()
    (profile / 'app.db').touch()
    timer.closed_notice.save(profile / timer.closed_notice.FILENAME, {'a' * 32: {'at': [1800000000], 'through': 0}})
    monkeypatch.setattr(timer, 'profile_mode', lambda _directory: 'encrypted')

    def schedule(root, name, action):
        assert root == tmp_path and name == timer.timer_name(root) and action == 'enable'
        return True

    monkeypatch.setattr(timer, '_windows_timer', schedule)
    monkeypatch.setattr(timer, '_systemd_timer', schedule)
    assert timer.configure(tmp_path, profile, 'enable') is True


def test_linux_service_passes_the_launcher_as_a_literal_argument(tmp_path):
    launcher = Path(tmp_path, "Mein & Jonas' 100% $HOME", 'start-myai.sh')
    unit = timer.linux_units(launcher)['service']
    assert 'ExecStart=/bin/sh "' in unit
    assert "Mein & Jonas' 100%% $$HOME/start-myai.sh\" --background-once" in unit.replace('\\\\', '/')


def test_linux_timer_leaves_foreign_units_alone(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(timer, '_checked', lambda _command: pytest.fail('must not change a foreign unit'))
    root = tmp_path / 'installed myai'
    existing = tmp_path / 'config/systemd/user' / f'{timer.timer_name(root)}.timer'
    existing.parent.mkdir(parents=True)
    existing.write_text('foreign timer', encoding='utf-8')
    with pytest.raises(ValueError, match='fremder Zeitgeber'):
        timer._systemd_timer(root, timer.timer_name(root), 'disable')
    assert existing.read_text(encoding='utf-8') == 'foreign timer'


def test_guarded_timer_process_has_fixed_arguments_and_no_credentials(tmp_path, monkeypatch):
    data_dir = tmp_path / 'assistant'
    monkeypatch.setattr(timer, 'desktop_install_root', lambda: tmp_path)
    monkeypatch.setenv('MYAI_SEARCH_SERVICE_TOKEN', 'test-secret-marker')
    monkeypatch.setenv('MYAI_DATABASE_PASSWORD_PIPE', '1')

    def run(command, *, executable, cwd, env, **_options):
        args = subprocess.list2cmdline(command) if os.name == 'nt' else command
        assert timer.audit_timer_process((executable, args, cwd, env)) is True
        assert command[-3:] == ['myai.app.desktop_background', 'enable', str(data_dir)]
        assert 'MYAI_SEARCH_SERVICE_TOKEN' not in env and 'MYAI_DATABASE_PASSWORD_PIPE' not in env
        with pytest.raises(PermissionError, match='feste Verwaltungsanfrage'):
            timer.audit_timer_process((executable, args, cwd, {**env, 'OTHER': 'anything'}))
        return SimpleNamespace(returncode=0, stdout='{"enabled":true}')

    monkeypatch.setattr(timer.subprocess, 'run', run)
    assert timer.control_installed(data_dir, 'enable') is True
    assert timer.audit_timer_process(()) is False


def test_notification_timeout_is_uncertain(monkeypatch):
    monkeypatch.setattr(desktop_notice, 'notice_command', lambda **_: ['synthetic-notify'])

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs['timeout'])

    monkeypatch.setattr(desktop_notice.subprocess, 'run', timeout)
    assert desktop_notice.notify_desktop() is None


@pytest.mark.skipif(
    not sys.platform.startswith('linux') or not Path('/usr/bin/notify-send').is_file(),
    reason='Linux notify-send required',
)
def test_notification_without_session_bus_reports_definite_failure(tmp_path, monkeypatch):
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', f'unix:path={tmp_path / "missing-socket"}')
    assert desktop_notice.notify_desktop() is False


@pytest.mark.skipif(os.name != 'nt', reason='Windows PowerShell required')
def test_notification_powershell_reports_setup_failure_without_showing_a_notice(monkeypatch):
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    command = desktop_notice.notice_command()
    assert command is not None
    script = command[-1].replace('Add-Type -AssemblyName System.Windows.Forms', 'throw "synthetic setup failure"')
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    result = subprocess.run(
        [*command[:-2], '-EncodedCommand', encoded],
        timeout=10,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert result.returncode == desktop_notice._WINDOWS_SETUP_FAILED, result.stderr


def test_schedule_notice_has_its_own_fixed_text(monkeypatch):
    monkeypatch.setattr(desktop_notice.os, 'access', lambda path, mode: True)
    monkeypatch.setattr(desktop_notice, 'desktop_bus', lambda: 'unix:path=/run/user/1/bus')
    monkeypatch.setattr(desktop_notice.os, 'name', 'posix')
    command = desktop_notice.notice_command(schedule=True)
    assert command[-1] == 'Eine Automation hat ein neues Ergebnis. Öffne MyAI für den Chat.'
    assert desktop_notice.notice_command()[-1] == 'Dein Morning-Briefing ist bereit.'


# A4: start at login and keep running without a window ---------------------------


def _profile(tmp_path):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    (profile / ASSISTANT_MARKER).touch()
    (profile / 'app.db').touch()
    return profile


@pytest.mark.skipif(os.name == 'nt', reason='Linux autostart entry')
def test_linux_autostart_entry_is_written_checked_and_removed(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(timer.sys, 'platform', 'linux')
    monkeypatch.setattr(timer.os, 'name', 'posix')
    monkeypatch.setattr(timer, 'profile_mode', lambda _directory: 'sqlite')
    profile = _profile(tmp_path)
    entry = tmp_path / 'config/autostart' / f'{timer.autostart_name(tmp_path)}.desktop'
    assert timer.configure(tmp_path, profile, 'autostart-status') is False
    assert timer.configure(tmp_path, profile, 'autostart-enable') is True
    text = entry.read_text(encoding='utf-8')
    assert f'Exec=/bin/sh "{tmp_path / "start-myai.sh"}" --background' in text and 'Terminal=false' in text
    assert timer.configure(tmp_path, profile, 'autostart-status') is True
    assert timer.configure(tmp_path, profile, 'autostart-disable') is False and not entry.exists()
    entry.write_text('foreign', encoding='utf-8')
    with pytest.raises(ValueError, match='fremder Autostart'):
        timer.configure(tmp_path, profile, 'autostart-disable')
    assert entry.read_text(encoding='utf-8') == 'foreign'


def test_autostart_refuses_protected_profiles_and_odd_paths(tmp_path, monkeypatch):
    profile = _profile(tmp_path)
    monkeypatch.setattr(timer, 'profile_mode', lambda _directory: 'encrypted')
    monkeypatch.setattr(timer, '_windows_autostart', lambda *_: pytest.fail('no autostart for a protected profile'))
    monkeypatch.setattr(timer, '_linux_autostart', lambda *_: pytest.fail('no autostart for a protected profile'))
    with pytest.raises(ValueError, match='MyAI-Passwort'):
        timer.configure(tmp_path, profile, 'autostart-enable')
    with pytest.raises(ValueError):
        timer.linux_autostart(Path('/opt/my $HOME/start-myai.sh'))


def test_windows_autostart_starts_the_installed_release_without_a_window(tmp_path):
    script = base64.b64decode(timer._windows_background_runner(tmp_path)).decode('utf-16-le')
    assert 'pythonw.exe' in script and '--background --data-dir' in script and 'start-myai.cmd' in script
    # Paths with spaces are quoted: Windows PowerShell joins -ArgumentList without quotes.
    assert "'-X utf8 -B \"' + $script + '\" --background --data-dir \"' + $profile + '\"'" in script
    assert '-WindowStyle Hidden' in script and '--open-browser' not in script


def test_a_running_myai_is_opened_instead_of_a_second_copy(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(run_myai, 'running_instance', lambda port, path: True)
    monkeypatch.setattr('webbrowser.open', lambda url: opened.append(url) or True)
    monkeypatch.setattr(run_myai, 'run_server', lambda *a, **k: pytest.fail('no second server'))
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--open-browser'])
    assert run_myai.main() == 0 and opened == ['http://127.0.0.1:8765']
    monkeypatch.setattr(
        sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--background', '--open-browser']
    )
    assert run_myai.main() == 0 and len(opened) == 1


def test_background_start_refuses_a_protected_profile(tmp_path, monkeypatch, capsys):
    _profile(tmp_path)
    monkeypatch.setattr(run_myai, 'running_instance', lambda port, path: False)
    monkeypatch.setattr(
        run_myai,
        'check_start',
        lambda *a, **k: {'ready': True, 'database_mode': 'encrypted', 'create_encrypted_database': False},
    )
    monkeypatch.setattr(
        run_myai, '_profile_password', lambda **k: pytest.fail('never ask for a password in the background')
    )
    monkeypatch.setattr(
        sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--background', '--password-dialog']
    )
    with pytest.raises(SystemExit):
        run_myai.main()
    assert 'Passwort startet nicht im Hintergrund' in capsys.readouterr().err


def test_background_start_needs_a_set_up_profile(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run_myai, 'running_instance', lambda port, path: False)
    monkeypatch.setattr(run_myai, 'check_start', lambda *a, **k: pytest.fail('no new profile in the background'))
    monkeypatch.setattr(sys, 'argv', ['run_myai.py', '--data-dir', str(tmp_path / 'assistant'), '--background'])
    with pytest.raises(SystemExit):
        run_myai.main()
    assert (
        'eingerichtetes Profil'
        in (tmp_path / 'myai-background.log').read_text(encoding='utf-8') + capsys.readouterr().err
    )


def test_only_the_myai_that_wrote_the_instance_file_is_reused(tmp_path):
    import http.server
    import threading

    from myai.app import launcher

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('X-MyAI-Mode', 'local-assistant')
            self.send_header('X-MyAI-Instance', 'secret-token')
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(('127.0.0.1', 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port, marker = server.server_address[1], tmp_path / 'myai-instance'
        assert not launcher.running_instance(port, marker)
        launcher._write_instance(marker, 'other-token')
        assert not launcher.running_instance(port, marker)
        launcher._write_instance(marker, 'secret-token')
        assert launcher.running_instance(port, marker)
        assert oct(marker.stat().st_mode & 0o777) == '0o600' or os.name == 'nt'
    finally:
        server.shutdown()
