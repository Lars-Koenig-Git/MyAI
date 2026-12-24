"""„Im Ordner zeigen“: the system's file manager opens the MyAI-Ordner, or shows one file in it.

One fixed command per system (Explorer, Finder, xdg-open) with the folder or file as its only argument. The
guard lets exactly the command that ``show`` is starting right now through (``audit_show``), nothing else.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading

from myai.library import place, store

_lock = threading.Lock()
_starting = {'argv': None}


def command(target, *, select=False):
    target = str(target)
    if os.name == 'nt':
        explorer = str(Path(os.environ.get('SystemRoot') or r'C:\Windows') / 'explorer.exe')
        return [explorer, f'/select,{target}'] if select else [explorer, target]
    if sys.platform == 'darwin':
        return ['/usr/bin/open', '-R', target] if select else ['/usr/bin/open', target]
    # xdg-open cannot point at a file inside a folder: the folder opens.
    return ['/usr/bin/xdg-open', str(Path(target).parent) if select else target]


def show(path=None):
    """Open the MyAI-Ordner, or the folder of ``path`` with the file marked. False if that is not possible."""
    folder = place.current().folder
    if folder is None or place.status()[0] != place.REACHABLE:
        return False
    target = Path(folder) if path is None else Path(path)
    if path is not None and not (store.holds(target) and target.exists()):
        return False
    argv = command(target, select=path is not None)
    if not Path(argv[0]).is_file():
        return False
    with _lock:
        _starting['argv'] = tuple(argv)
        try:
            subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                # Its own session: the file manager outlives MyAI, and the start goes through the one audited
                # ``subprocess.Popen`` event (no ``os.posix_spawn``, which the guard refuses).
                start_new_session=True,
            )
        except OSError:
            return False
        finally:
            _starting['argv'] = None
    return True


def audit_show(args):
    """For the guard: True only for the command ``show`` is starting at this moment."""
    expected = _starting['argv']
    if expected is None:
        return False
    executable, argv = args[0], args[1]
    try:
        given = tuple(os.fsdecode(part) for part in argv)
    except TypeError:
        return False
    return given == expected and executable in (None, expected[0], os.fsencode(expected[0]))
