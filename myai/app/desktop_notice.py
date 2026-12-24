"""Send a fixed notice (briefing, automation, reminder) to the current desktop session."""

from contextvars import ContextVar
import html
import os
from pathlib import Path
import re
import subprocess
import sys

_TEXT = 'Dein Morning-Briefing ist bereit.'
_LOCKED_TEXT = 'Zeit für dein Morning-Briefing. Öffne MyAI für die Übersicht.'
_SCHEDULE_TEXT = 'Eine Automation hat ein neues Ergebnis. Öffne MyAI für den Chat.'
_SCHEDULE_ATTENTION_TEXT = 'Eine Automation ist nicht wie geplant fertig geworden. Öffne MyAI und sieh kurz nach.'
# „Mitteilung testen“ under Automationen: so a notice of an automation reaches the person.
_SCHEDULE_TEST_TEXT = 'So kommen Mitteilungen deiner Automationen an.'
# Erinnerungen: the title and the time, e.g. „Zahnarzt um 14:00“ or „To-do: Steuer abgeben um 9:00“.
_REMINDER_TEXT = {'calendar': '{title} um {when}', 'todo': 'To-do: {title} um {when}'}
_REMINDER_UNTIMED = {'calendar': '{title}', 'todo': 'To-do: {title}'}
_REMINDER_MORE = (' (und eine weitere Erinnerung)', ' (und {more} weitere Erinnerungen)')
# Prüfung eines Vorhabens: „Warnung in „Plakate März““, with the Vorhaben's name checked like a reminder's title.
_CHECK_TEXT = ('Warnung in „{title}“', '{count} Warnungen in „{title}“')
_TITLE_LIMIT = 120
# The reminder text reaches PowerShell only through this variable, never inside the script.
_WINDOWS_TEXT_VARIABLE = 'MYAI_NOTICE_TEXT'
# B23: a click on an automation's notice opens MyAI at that automation. Only Windows reports the click (the balloon's
# own event); notify-send would have to wait for the click with „--wait“, which older versions do not know and which
# keeps the run's thread busy, so on Linux and in WSL the notice only says where to look. The address goes through
# this variable as well and is local and checked: http://127.0.0.1:<port>/?myai_open=automation-<id>, no name, no text.
_WINDOWS_PLACE_VARIABLE = 'MYAI_NOTICE_PLACE'
_PLACE = re.compile(r'automation-[A-Za-z0-9_-]{1,100}')
_WINDOWS_SETUP_FAILED = 3
_LINUX_UNAVAILABLE = (
    b'Could not connect:',
    b'Error calling StartServiceByName for org.freedesktop.Notifications:',
    b'GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown:',
    b'GDBus.Error:org.freedesktop.DBus.Error.NameHasNoOwner:',
)
_WINDOWS_SCRIPT = f"""$ErrorActionPreference = 'Stop'
$icon = $null
$attempted = $false
try {{
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $icon = New-Object System.Windows.Forms.NotifyIcon
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.Text = 'MyAI'
    $icon.Visible = $true
    $attempted = $true
    $global:myaiClicked = $false
    $icon.add_BalloonTipClicked({{ $global:myaiClicked = $true }})
    $icon.ShowBalloonTip(10000, 'MyAI', $env:{_WINDOWS_TEXT_VARIABLE}, [System.Windows.Forms.ToolTipIcon]::Info)
    # The balloon's click arrives as a window message: let them in for the ten seconds the notice shows.
    $until = (Get-Date).AddSeconds(10)
    while (-not $global:myaiClicked -and (Get-Date) -lt $until) {{
        [System.Windows.Forms.Application]::DoEvents()
        Start-Sleep -Milliseconds 100
    }}
    if ($global:myaiClicked -and $env:{_WINDOWS_PLACE_VARIABLE}) {{ Start-Process -FilePath $env:{_WINDOWS_PLACE_VARIABLE} }}
}} catch {{
    if (-not $attempted) {{ exit {_WINDOWS_SETUP_FAILED} }}
    throw
}} finally {{
    if ($null -ne $icon) {{ $icon.Dispose() }}
}}
"""
_approval = ContextVar('myai_desktop_notice', default=None)


def desktop_bus():
    address = os.environ.get('DBUS_SESSION_BUS_ADDRESS', '')
    return address if sys.platform.startswith('linux') and address.startswith('unix:') and ';' not in address else None


def reminder_text(reminder):
    """The reminder line: a checked kind, a one-line title, a checked time (H:MM) and a count."""
    if set(reminder) != {'kind', 'title', 'when', 'more'} or reminder['kind'] not in _REMINDER_TEXT:
        raise ValueError('Unbekannte Erinnerung')
    title, when, more = reminder['title'], reminder['when'], reminder['more']
    if not isinstance(title, str) or type(more) is not int or not 0 <= more <= 999:
        raise ValueError('Unbekannte Erinnerung')
    # One printable line: control characters and line breaks become spaces.
    title = ' '.join(''.join(char if char.isprintable() else ' ' for char in title).split())[:_TITLE_LIMIT]
    if not title:
        title = 'Termin' if reminder['kind'] == 'calendar' else 'Erinnerung'
    if when is None:
        text = _REMINDER_UNTIMED[reminder['kind']].format(title=title)
    elif isinstance(when, str) and re.fullmatch(r'(?:1?[0-9]|2[0-3]):[0-5][0-9]', when):
        text = _REMINDER_TEXT[reminder['kind']].format(title=title, when=when)
    else:
        raise ValueError('Unbekannte Erinnerung')
    if more:
        text += _REMINDER_MORE[more > 1].format(more=more)
    return text


def check_text(check):
    """The line of a weekly check: a checked name of the Vorhaben and a count of warnings (1 to 999)."""
    if set(check) != {'title', 'count'} or not isinstance(check['title'], str) or type(check['count']) is not int:
        raise ValueError('Unbekannte Prüfung')
    if not 1 <= check['count'] <= 999:
        raise ValueError('Unbekannte Prüfung')
    title = ' '.join(''.join(char if char.isprintable() else ' ' for char in check['title']).split())[:_TITLE_LIMIT]
    title = title.replace('„', '').replace('“', '') or 'Vorhaben'
    return _CHECK_TEXT[check['count'] > 1].format(title=title, count=check['count'])


def notice_command(*, locked=False, schedule=False, reminder=None, check=None, name='MyAI'):
    # Fixed texts, plus for a reminder its own checked one-line title.
    # The title is never part of a script: Windows reads it from a variable, notify-send takes it after „--“.
    # U4: the chosen name is checked to plain letters, digits, spaces and hyphens.
    from myai.assistant_name import DEFAULT, clean

    name = clean(name) or DEFAULT
    text = notice_text(locked=locked, schedule=schedule, reminder=reminder, check=check, name=name)
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return None
    if os.name == 'nt':
        root = os.environ.get('SystemRoot')
        if not root:
            return None
        binary = Path(root) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        if binary.is_absolute() and binary.is_file():
            script = _WINDOWS_SCRIPT.replace("'MyAI'", f"'{name}'")
            return [str(binary), '-NoProfile', '-NonInteractive', '-STA', '-Command', script]
    elif desktop_bus():
        binary = '/usr/bin/notify-send'
        if os.access(binary, os.X_OK):
            # notify-send reads simple markup in the body: escape it so a title shows as typed.
            return [binary, f'--app-name={name}', '--', name, html.escape(text, quote=False)]
    return None


def notice_text(*, locked=False, schedule=False, reminder=None, check=None, name='MyAI'):
    """The line the notice shows (Windows hands it to PowerShell through ``MYAI_NOTICE_TEXT``)."""
    from myai.assistant_name import DEFAULT, clean

    if reminder is not None:
        return reminder_text(reminder)
    if check is not None:
        return check_text(check)
    if schedule == 'attention':
        return _SCHEDULE_ATTENTION_TEXT.replace('MyAI', clean(name) or DEFAULT)
    if schedule == 'test':
        return _SCHEDULE_TEST_TEXT
    return (_SCHEDULE_TEXT if schedule else _LOCKED_TEXT if locked else _TEXT).replace('MyAI', clean(name) or DEFAULT)


def place_address(place):
    """The local address a click opens („automation-<id>“), or None for anything else or without a known port."""
    port = os.environ.get('APP_PORT', '')
    if not isinstance(place, str) or not _PLACE.fullmatch(place) or not re.fullmatch(r'[1-9][0-9]{0,4}', port):
        return None
    if int(port) > 65535:
        return None
    return f'http://127.0.0.1:{port}/?myai_open={place}'


def audit_notice_process(args):
    approved = _approval.get()
    if approved is None:
        return False
    executable, argv, cwd, env = args
    command, environment = approved
    expected = subprocess.list2cmdline(command) if os.name == 'nt' else command
    if executable != command[0] or argv != expected or cwd is not None or env != environment:
        raise PermissionError('Nur der feste Prozess für den Briefing-Hinweis ist erlaubt')
    return True


def notify_desktop(*, locked=False, schedule=False, reminder=None, check=None, name='MyAI', place=None) -> bool | None:
    """Report acceptance, a definite failure, or an uncertain outcome (None).

    place: where a click leads (``automation-<id>``), used only where the system reports the click (Windows).
    """
    command = notice_command(locked=locked, schedule=schedule, reminder=reminder, check=check, name=name)
    if command is None:
        return False
    windows = os.name == 'nt'
    keys = ('SystemRoot', 'WINDIR', 'TEMP', 'TMP') if windows else ('DBUS_SESSION_BUS_ADDRESS',)
    env = {key: os.environ[key] for key in keys if key in os.environ}
    if windows:
        env[_WINDOWS_TEXT_VARIABLE] = notice_text(
            locked=locked, schedule=schedule, reminder=reminder, check=check, name=name
        )
        address = place_address(place)
        if address:
            env[_WINDOWS_PLACE_VARIABLE] = address
    else:
        env['LC_ALL'] = 'C'
    token = _approval.set((command.copy(), env.copy()))
    try:
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if windows else {'start_new_session': True}
        result = subprocess.run(
            command,
            executable=command[0],
            env=env,
            timeout=17,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL if windows else subprocess.PIPE,
            **options,
        )
        if result.returncode == 0:
            return True
        if windows and result.returncode == _WINDOWS_SETUP_FAILED:
            return False
        if not windows and result.returncode > 0 and result.stderr.startswith(_LINUX_UNAVAILABLE):
            return False
        return None
    except OSError:
        return False
    except subprocess.TimeoutExpired:
        return None
    finally:
        _approval.reset(token)
