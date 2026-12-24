"""The start without a terminal window (Windows, pythonw): messages go to a log, problems appear as a window."""

import sys
from pathlib import Path
import time

from myai.app.desktop_password import notice, refresh_notice
from myai.app.device_wipe import LOG_NAME
from myai.app.message_box import show as _message_box
from myai.app.runtime_instance import ProfileBusyError, wait_lock

STARTING = 'MyAI startet … Das kann bis zu einer Minute dauern.'
PASSWORD_WAITS = 'Vielleicht wartet die Anmeldung hinter einem anderen Fenster.'
LOCK_NAME = '.myai-start.lock'
_WAIT_SECONDS = 180
_HINT_SECONDS = 5

without_terminal = sys.stdout is None or sys.stderr is None
_quiet = False
_log_path = None
_own_turn = None  # The lock of this start, held until the process ends.


def stay_quiet():
    """The start at the Windows sign-in shows no windows; everything goes to the log."""
    global _quiet
    _quiet = True


def _shows_windows():
    return without_terminal and not _quiet


def show_starting():
    if _shows_windows():
        notice(STARTING)


def close_starting():
    notice(None)


def open_log(data_dir):
    """The log next to the profile; without a terminal everything MyAI prints goes there."""
    global _log_path
    _log_path = Path(data_dir).resolve().parent / LOG_NAME
    _log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(_log_path, 'w', encoding='utf-8', buffering=1)  # noqa: SIM115 - kept open for the server
    if without_terminal:
        sys.stdout = sys.stderr = log
    return log


def take_turn(data_dir, running):
    """One start at a time (a second click while MyAI still loads): 'start', 'running' or 'busy'."""
    global _own_turn
    parent = Path(data_dir).resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    while True:
        if running():
            return 'running'
        try:
            _own_turn = wait_lock(parent / LOCK_NAME, 0)
            return 'start'
        except ProfileBusyError:
            waited = time.monotonic() - began
            if waited >= _WAIT_SECONDS:
                return 'busy'
        refresh_notice(f'{STARTING}\n\n{PASSWORD_WAITS}' if waited >= _HINT_SECONDS else None)
        time.sleep(0.3)


def show_problem(text):
    """What a terminal would have shown: why MyAI did not start, as a window."""
    if not _shows_windows():
        return
    notice(None)
    if _log_path is not None:
        text = f'{text}\n\nMehr dazu steht in dieser Datei:\n{_log_path}'
    _message_box(text, problem=True)


def show_info(text):
    if _shows_windows():
        notice(None)
        _message_box(text)
