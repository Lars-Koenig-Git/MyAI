"""Add a user-level timer for an installed MyAI profile after explicit opt-in."""

import base64
from contextlib import suppress
from contextvars import ContextVar
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from myai.app.brain_database import DB_NAME, profile_mode
from myai.app.configuration import ASSISTANT_MARKER, ROOT, desktop_install_root, validate_data_directory
from myai.app import desktop_closed_notice as closed_notice, stay_signed_in

_TIMER_ACTIONS = {'enable', 'disable', 'status'}
# A4: MyAI starts at login and keeps running without a window (no password, or kept on this PC).
_AUTOSTART_ACTIONS = {'autostart-enable', 'autostart-disable', 'autostart-status'}
_process_approval = ContextVar('myai_desktop_timer_process', default=None)


def installed_profile(data_dir):
    if os.environ.get('MYAI_RUNTIME') == 'android' or sys.platform not in {'linux', 'win32'}:
        return False
    root = desktop_install_root()
    return root is not None and Path(data_dir).resolve() == (root / 'assistant').resolve()


def audit_timer_process(args):
    approval = _process_approval.get()
    if approval is None:
        return False
    executable, argv, cwd, env = args
    command, directory, environment = approval
    expected = subprocess.list2cmdline(command) if os.name == 'nt' else command
    if executable != command[0] or argv != expected or cwd != directory or env != environment:
        raise PermissionError('Nur die feste Verwaltungsanfrage für den MyAI-Zeitgeber ist erlaubt.')
    return True


def control_installed(data_dir, action):
    """Invoke the installed timer manager without inheriting mail or unlock credentials."""
    if action not in _TIMER_ACTIONS | _AUTOSTART_ACTIONS or not installed_profile(data_dir):
        raise ValueError('Der Zeitgeber benötigt ein installiertes MyAI-Desktop-Profil.')
    command = [sys.executable, '-X', 'utf8', '-B', '-m', 'myai.app.desktop_background', action, str(data_dir)]
    directory = str(ROOT)
    keys = (
        'HOME',
        'USERPROFILE',
        'SYSTEMROOT',
        'WINDIR',
        'HOMEDRIVE',
        'HOMEPATH',
        'TEMP',
        'TMP',
        'LANG',
        'DBUS_SESSION_BUS_ADDRESS',
        'XDG_RUNTIME_DIR',
        'XDG_CONFIG_HOME',
    )
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env['PYTHONNOUSERSITE'] = '1'
    token = _process_approval.set((command.copy(), directory, env.copy()))
    try:
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
        result = subprocess.run(
            command,
            executable=command[0],
            cwd=directory,
            env=env,
            capture_output=True,
            encoding='utf-8',
            stdin=subprocess.DEVNULL,
            timeout=45,
            **options,
        )
    finally:
        _process_approval.reset(token)
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        raise ValueError('Der Betriebssystem-Zeitgeber antwortet gerade nicht.') from None
    if not isinstance(payload, dict) or result.returncode or type(payload.get('enabled')) is not bool:
        message = payload.get('error') if isinstance(payload, dict) else None
        raise ValueError(
            message if isinstance(message, str) else 'Der Betriebssystem-Zeitgeber antwortet gerade nicht.'
        )
    return payload['enabled']


def timer_name(root):
    identity = os.path.normcase(str(root.resolve()))
    return 'myai-background-' + sha256(os.fsencode(identity)).hexdigest()[:16]


def _checked(command):
    result = subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
    if result.returncode:
        raise ValueError(result.stderr.strip() or 'Der Betriebssystem-Zeitgeber ist nicht verfügbar.')
    return result.stdout.strip()


def _systemd_arg(value):
    # Both systemd specifier and environment expansion are active in ExecStart.
    escaped = str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')
    return f'"{escaped}"'


def linux_units(launcher):
    return {
        'service': '[Unit]\nDescription=MyAI-Hintergrundlauf\n[Service]\nType=oneshot\n'
        f'ExecStart=/bin/sh {_systemd_arg(launcher)} --background-once\nTimeoutStartSec=4min\n',
        'timer': '[Unit]\nDescription=MyAI-Hintergrundzeitgeber\n[Timer]\n'
        'OnCalendar=*-*-* *:00/2:00\nPersistent=true\nAccuracySec=15s\n[Install]\nWantedBy=timers.target\n',
    }


def _systemd_timer(root, name, action):
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not config.is_absolute():
        raise ValueError('XDG_CONFIG_HOME muss absolut sein.')
    directory = config / 'systemd/user'
    units = {directory / f'{name}.{kind}': content for kind, content in linux_units(root / 'start-myai.sh').items()}
    for path, content in units.items():
        encoded = content.encode('utf-8')
        if path.is_symlink() or (
            path.exists()
            and (not path.is_file() or path.stat().st_size != len(encoded) or path.read_bytes() != encoded)
        ):
            raise ValueError(f'Ein fremder Zeitgeber belegt bereits {path.name}.')
    timer = f'{name}.timer'
    systemctl = ['/usr/bin/systemctl', '--user']
    if action == 'enable':
        directory.mkdir(parents=True, exist_ok=True)
        for path, content in units.items():
            if not path.exists():
                with path.open('x', encoding='utf-8') as target:
                    target.write(content)
        _checked([*systemctl, 'daemon-reload'])
        _checked([*systemctl, 'start', timer])
        try:
            _checked([*systemctl, 'enable', timer])
        except (OSError, ValueError, subprocess.SubprocessError):
            with suppress(OSError, ValueError, subprocess.SubprocessError):
                _checked([*systemctl, 'stop', timer])
            raise
        return True
    if not (directory / timer).exists():
        return False
    if action == 'disable':
        _checked([*systemctl, 'stop', timer])
        _checked([*systemctl, 'disable', timer])
        return False
    result = subprocess.run([*systemctl, 'is-enabled', timer], capture_output=True, timeout=10)
    return result.stdout.strip() in {b'enabled', b'enabled-runtime'}


def _ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _encoded_powershell(program):
    return base64.b64encode(program.encode('utf-16-le')).decode('ascii')


def _windows_runner(root):
    # The Start menu launcher is replaced atomically by the normal updater.
    # Reading only its version line lets the timer follow that same release.
    return _encoded_powershell(f'''$ErrorActionPreference = 'Stop'
$root = {_ps_literal(root)}
$line = Get-Content -LiteralPath (Join-Path $root 'start-myai.cmd') -TotalCount 1
if ($line -cmatch '^@rem MyAI-Desktop-Release ([1-9][0-9]{{0,8}})$') {{ $version = $Matches[1] }} else {{ exit 1 }}
$release = Join-Path $root ('releases/' + $version)
& (Join-Path $release '.venv/Scripts/python.exe') -X utf8 -B (Join-Path $release 'run_myai.py') --background-once --data-dir (Join-Path $root 'assistant')
exit $LASTEXITCODE
''')


def _windows_timer(root, name, action):
    windows = Path(os.environ.get('SystemRoot', ''))
    shell = windows / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    if not shell.is_absolute() or not shell.is_file():
        raise ValueError('Windows PowerShell für die Aufgabenplanung fehlt.')
    script = f'''$ErrorActionPreference = 'Stop'
$name = {_ps_literal(name)}
$action = {_ps_literal(action)}
$description = 'MyAI local background timer ' + $name
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$task = Get-ScheduledTask -TaskName $name -TaskPath '\\' -ErrorAction SilentlyContinue
if ($task -and $task.Description -cne $description) {{ throw 'Der Zeitgebername ist bereits belegt.' }}
if ($action -eq 'enable') {{
    $start = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)
    $program = [Security.SecurityElement]::Escape({_ps_literal(shell)})
    $xml = @"
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<RegistrationInfo><Description>$description</Description></RegistrationInfo>
<Triggers><TimeTrigger><Repetition><Interval>PT2M</Interval></Repetition><StartBoundary>$start</StartBoundary></TimeTrigger></Triggers>
<Principals><Principal id="User"><UserId>$sid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><Enabled>true</Enabled><ExecutionTimeLimit>PT4M</ExecutionTimeLimit></Settings>
<Actions Context="User"><Exec><Command>$program</Command><Arguments>-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {_windows_runner(root)}</Arguments></Exec></Actions>
</Task>
"@
    Register-ScheduledTask -TaskName $name -TaskPath '\\' -Xml $xml -Force | Out-Null
    Write-Output 'enabled'
}} elseif ($action -eq 'disable') {{
    if ($task) {{ Disable-ScheduledTask -InputObject $task | Out-Null }}
    Write-Output 'disabled'
}} elseif ($task -and $task.State -ne 'Disabled') {{ Write-Output 'enabled' }}
else {{ Write-Output 'disabled' }}
'''
    return (
        _checked([str(shell), '-NoProfile', '-NonInteractive', '-EncodedCommand', _encoded_powershell(script)])
        == 'enabled'
    )


def autostart_name(root):
    return timer_name(root).replace('myai-background-', 'myai-autostart-', 1)


def linux_autostart(launcher):
    """An XDG autostart entry: the desktop session starts MyAI without a window."""
    exec_line = '/bin/sh ' + _desktop_arg(launcher) + ' --background'
    return (
        '[Desktop Entry]\nType=Application\nName=MyAI im Hintergrund\n'
        f'Exec={exec_line}\nTerminal=false\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n'
    )


def _desktop_arg(value):
    # Desktop entries escape twice; a path with these characters is refused instead.
    if any(char in str(value) for char in '"`$\\%'):
        raise ValueError('Der Installationspfad enthält Zeichen, die ein Autostart-Eintrag nicht sicher abbildet.')
    return f'"{value}"'


def _linux_autostart(root, name, action):
    config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not config.is_absolute():
        raise ValueError('XDG_CONFIG_HOME muss absolut sein.')
    path = config / 'autostart' / f'{name}.desktop'
    content = linux_autostart(root / 'start-myai.sh').encode('utf-8')
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.read_bytes() != content)):
        raise ValueError(f'Ein fremder Autostart-Eintrag belegt bereits {path.name}.')
    if action == 'autostart-enable':
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open('xb') as target:
                target.write(content)
        return True
    if action == 'autostart-disable':
        path.unlink(missing_ok=True)
        return False
    return path.exists()


def _windows_background_runner(root):
    # Same release as the Start menu launcher; pythonw has no console window.
    return _encoded_powershell(f'''$ErrorActionPreference = 'Stop'
$root = {_ps_literal(root)}
$line = Get-Content -LiteralPath (Join-Path $root 'start-myai.cmd') -TotalCount 1
if ($line -cmatch '^@rem MyAI-Desktop-Release ([1-9][0-9]{{0,8}})$') {{ $version = $Matches[1] }} else {{ exit 1 }}
$release = Join-Path $root ('releases/' + $version)
$script = Join-Path $release 'run_myai.py'
$profile = Join-Path $root 'assistant'
# Windows PowerShell joins -ArgumentList without quotes: quote paths with spaces ourselves.
Start-Process -WindowStyle Hidden -FilePath (Join-Path $release '.venv/Scripts/pythonw.exe') -ArgumentList ('-X utf8 -B "' + $script + '" --background --data-dir "' + $profile + '"')
''')


def _windows_autostart(root, name, action):
    windows = Path(os.environ.get('SystemRoot', ''))
    shell = windows / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    if not shell.is_absolute() or not shell.is_file():
        raise ValueError('Windows PowerShell für die Aufgabenplanung fehlt.')
    script = f'''$ErrorActionPreference = 'Stop'
$name = {_ps_literal(name)}
$action = {_ps_literal(action)}
$description = 'MyAI local background start ' + $name
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$task = Get-ScheduledTask -TaskName $name -TaskPath '\\' -ErrorAction SilentlyContinue
if ($task -and $task.Description -cne $description) {{ throw 'Der Autostart-Name ist bereits belegt.' }}
if ($action -eq 'autostart-enable') {{
    $program = [Security.SecurityElement]::Escape({_ps_literal(shell)})
    $xml = @"
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
<RegistrationInfo><Description>$description</Description></RegistrationInfo>
<Triggers><LogonTrigger><UserId>$sid</UserId><Delay>PT30S</Delay></LogonTrigger></Triggers>
<Principals><Principal id="User"><UserId>$sid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><Enabled>true</Enabled><ExecutionTimeLimit>PT2M</ExecutionTimeLimit><Priority>5</Priority></Settings>
<Actions Context="User"><Exec><Command>$program</Command><Arguments>-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {_windows_background_runner(root)}</Arguments></Exec></Actions>
</Task>
"@
    Register-ScheduledTask -TaskName $name -TaskPath '\\' -Xml $xml -Force | Out-Null
    Write-Output 'enabled'
}} elseif ($action -eq 'autostart-disable') {{
    if ($task) {{ Unregister-ScheduledTask -InputObject $task -Confirm:$false | Out-Null }}
    Write-Output 'disabled'
}} elseif ($task -and $task.State -ne 'Disabled') {{ Write-Output 'enabled' }}
else {{ Write-Output 'disabled' }}
'''
    return (
        _checked([str(shell), '-NoProfile', '-NonInteractive', '-EncodedCommand', _encoded_powershell(script)])
        == 'enabled'
    )


def configure_autostart(root, data_dir, action):
    if action not in _AUTOSTART_ACTIONS or root is None or Path(data_dir).resolve() != (root / 'assistant').resolve():
        raise ValueError('Der Hintergrundstart erwartet das Profil einer installierten MyAI-Desktop-App.')
    if any(ord(char) < 32 for char in str(root)):
        raise ValueError('Der Installationspfad ist für einen Hintergrundstart ungültig.')
    if action == 'autostart-enable':
        profile = validate_data_directory(data_dir)
        if not ((profile / ASSISTANT_MARKER).is_file() and (profile / DB_NAME).is_file()):
            raise ValueError('Bitte MyAI einmal mit diesem Profil starten und einrichten.')
        if profile_mode(profile) != 'sqlite' and not stay_signed_in.remembered(profile):
            raise ValueError(
                'Ein Profil mit MyAI-Passwort startet nicht ohne dich. Es läuft im Hintergrund weiter, '
                'solange du MyAI geöffnet und entsperrt hast.'
            )
    if os.name == 'nt':
        return _windows_autostart(root, autostart_name(root), action)
    if sys.platform == 'linux':
        return _linux_autostart(root, autostart_name(root), action)
    raise ValueError('Dieser Desktop unterstützt den Hintergrundstart nicht.')


def configure(root, data_dir, action):
    if action in _AUTOSTART_ACTIONS:
        return configure_autostart(root, data_dir, action)
    if action not in _TIMER_ACTIONS or root is None or Path(data_dir).resolve() != (root / 'assistant').resolve():
        raise ValueError('Der Zeitgeber erwartet das Profil einer installierten MyAI-Desktop-App.')
    if any(ord(char) < 32 for char in str(root)):
        raise ValueError('Der Installationspfad ist für einen Zeitgeber ungültig.')
    if action == 'enable':
        profile = validate_data_directory(data_dir)
        if not ((profile / ASSISTANT_MARKER).is_file() and (profile / DB_NAME).is_file()):
            raise ValueError('Bitte MyAI einmal mit diesem Profil starten und einrichten.')
        if profile_mode(profile) != 'sqlite' and not closed_notice.load(profile / closed_notice.FILENAME):
            raise ValueError(
                'Aktiviere im Briefing erst den Hinweis bei geschlossener App. Mailregeln brauchen den entsperrten MyAI-Dienst.'
            )
    if os.name == 'nt':
        return _windows_timer(root, timer_name(root), action)
    if sys.platform == 'linux':
        return _systemd_timer(root, timer_name(root), action)
    raise ValueError('Dieser Desktop unterstützt den MyAI-Zeitgeber nicht.')


if __name__ == '__main__':
    try:
        action, directory = sys.argv[1:]
        enabled = configure(desktop_install_root(), Path(directory), action)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        message = str(error).strip().partition('\n')[0][:320]
        print(json.dumps({'error': message or 'Der MyAI-Zeitgeber konnte nicht verwaltet werden.'}))
        raise SystemExit(1)
    print(json.dumps({'enabled': enabled}))
