"""Terminal: a shell of this computer in MyAI's window, typed into by the person only.

It is the person's own terminal, not a tool: no model can open it, type into it or read it, nothing of it is stored,
logged, synced or backed up. The last output of a running terminal stays in memory, so that switching away and coming
back shows it again. The shell runs with the person's rights and their usual environment, without MyAI's own variables.

One reader thread per terminal fills the memory; the page follows it from a position on (``Session.after``).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import threading
import time

KEEP_BYTES = 1_000_000  # of the last output, for coming back to a terminal
CHUNK_BYTES = 64 * 1024
MAX_SESSIONS = 6
KILL_AFTER_SECONDS = 2.0
WRITE_SECONDS = 5.0
COLS, ROWS = (2, 500), (1, 300)
_CHILD = str(Path(__file__).with_name('terminal_child.py'))
# What a shell started from the desktop would have. The login shell adds the person's own settings itself.
_KEPT = frozenset(
    {
        'PATH', 'LANG', 'LANGUAGE', 'TZ', 'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'SSH_AUTH_SOCK', 'PULSE_SERVER',
        'DBUS_SESSION_BUS_ADDRESS', 'WSL_DISTRO_NAME', 'WSL_INTEROP', 'WSLENV', 'SHELL',
    }
)  # fmt: skip
_KEPT_PREFIXES = ('LC_', 'XDG_')
# MyAI starts its server with a small environment of its own; this one variable carries what was there before.
TERMINAL_ENVIRONMENT = 'MYAI_TERMINAL_ENVIRONMENT'
_starting = threading.local()


class TerminalError(Exception):
    """A refusal in plain German."""


def _clamp(value, limits):
    return max(limits[0], min(limits[1], value))


def pass_on_environment() -> str:
    """For the start of MyAI's server: the few variables a terminal needs, as they are before MyAI sets its own."""
    return json.dumps(
        {key: value for key, value in os.environ.items() if key in _KEPT or key.startswith(_KEPT_PREFIXES)}
    )


def _person_environment() -> dict[str, str]:
    raw = os.environ.get(TERMINAL_ENVIRONMENT)
    return json.loads(raw) if raw else json.loads(pass_on_environment())


def environment() -> dict[str, str]:
    if os.name == 'nt':
        return _windows_environment()
    import pwd

    name = pwd.getpwuid(os.getuid()).pw_name
    env = _person_environment()
    # Without the folders of MyAI's own Python, so that „python“ is the person's.
    own = {os.path.realpath(sys.prefix), os.path.realpath(os.path.dirname(sys.executable))}
    entries = [part for part in env.get('PATH', '').split(os.pathsep) if part]
    env['PATH'] = (
        os.pathsep.join(
            part for part in entries if not {os.path.realpath(part), os.path.realpath(os.path.dirname(part))} & own
        )
        or os.defpath
    )
    env.update(
        HOME=home(), USER=name, LOGNAME=name, SHELL=shell(), TERM='xterm-256color', COLORTERM='truecolor',
    )  # fmt: skip
    env.setdefault('LANG', 'C.UTF-8')
    return env


def _windows_environment() -> dict[str, str]:
    """What Windows gives a newly opened terminal of this person; nothing of MyAI's own process."""
    import ctypes
    from ctypes import wintypes

    advapi, userenv, kernel = (ctypes.WinDLL(name, use_last_error=True) for name in ('advapi32', 'userenv', 'kernel32'))
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    userenv.CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL]
    userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    token, block = wintypes.HANDLE(), ctypes.c_void_p()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x000A, ctypes.byref(token)):  # QUERY | DUPLICATE
        raise OSError(ctypes.get_last_error(), 'OpenProcessToken')
    try:
        if not userenv.CreateEnvironmentBlock(ctypes.byref(block), token, False):
            raise OSError(ctypes.get_last_error(), 'CreateEnvironmentBlock')
        env, position = {}, block.value
        try:
            while entry := ctypes.wstring_at(position):
                position += (len(entry.encode('utf-16-le')) // 2 + 1) * 2
                name, _, value = entry.partition('=')
                if name:  # not the hidden „=C:“ entries
                    env[name] = value
        finally:
            userenv.DestroyEnvironmentBlock(block)
        return env
    finally:
        kernel.CloseHandle(token)


def shell() -> str:
    """The person's own shell, or the usual one of the system."""
    if os.name == 'nt':
        root = Path(os.environ.get('SystemRoot') or r'C:\Windows')
        return str(root / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe')
    import pwd

    for chosen in (_person_environment().get('SHELL'), pwd.getpwuid(os.getuid()).pw_shell):
        # /usr/sbin/nologin and /bin/false are no shells one can work in.
        if (
            chosen
            and os.path.isabs(chosen)
            and os.access(chosen, os.X_OK)
            and os.path.basename(chosen) not in ('nologin', 'false', 'true')
        ):
            return chosen
    return '/bin/bash' if os.access('/bin/bash', os.X_OK) else '/bin/sh'


def home() -> str:
    if os.name == 'nt':
        return os.environ.get('USERPROFILE') or str(Path.home())
    import pwd

    own = os.environ.get('HOME') or ''
    return own if os.path.isabs(own) and os.path.isdir(own) else pwd.getpwuid(os.getuid()).pw_dir


def available() -> bool:
    """Only on a computer; the phone has no shell worth the name."""
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return False
    if os.name != 'nt':
        return True
    from importlib.util import find_spec

    return find_spec('winpty') is not None


def audit_terminal_process(args) -> bool:
    """For ``myai.app.guard``: True for exactly the shell that ``_Posix`` starts right now in this thread."""
    approved = getattr(_starting, 'argv', None)
    if approved is None:
        return False
    executable, argv = args[0], args[1]
    if executable != approved[0] or list(argv or ()) != approved:
        raise PermissionError('Nur die Shell des Terminals ist erlaubt.')
    return True


class _Posix:
    def __init__(self, cwd, cols, rows):
        import pty

        self._lock = threading.Lock()
        self._last = None  # when reading ends after the shell has
        self._master, slave = pty.openpty()
        try:
            os.set_blocking(self._master, False)
            self.resize(cols, rows)
            argv = [sys.executable, '-I', _CHILD, shell()]
            _starting.argv = argv
            try:
                self._process = subprocess.Popen(
                    argv, executable=argv[0], cwd=cwd, env=environment(), stdin=slave, stdout=slave, stderr=slave,
                    close_fds=True,
                )  # fmt: skip
            finally:
                _starting.argv = None
        except BaseException:
            os.close(self._master)
            raise
        finally:
            os.close(slave)

    def _ready(self, event, seconds) -> bool:
        import select

        poll = select.poll()
        poll.register(self._master, event)
        return bool(poll.poll(seconds * 1000))

    def read(self) -> bytes:
        try:
            while True:
                if self._last is None and self._process.poll() is not None:
                    # The shell is gone: as when a window closes, hang up what is left and show only what is still coming.
                    self._tell(signal.SIGHUP, self._groups())
                    self._last = time.monotonic() + 1.0
                ready = self._ready(1, 0.3)  # 1 = POLLIN
                if self._last is not None and (not ready or time.monotonic() > self._last):
                    return b''  # a program that asked to stay may still hold the other end
                if ready:
                    return os.read(self._master, CHUNK_BYTES)
        except OSError:  # EIO: nobody holds the other end any more
            return b''

    def write(self, text: str):
        data = memoryview(text.encode('utf-8', 'replace'))
        while data:
            if not self._ready(4, WRITE_SECONDS):  # 4 = POLLOUT
                raise TerminalError('Das Programm im Terminal nimmt gerade keine Eingabe an.')
            with self._lock:
                if self._master is None:
                    raise TerminalError('Dieses Terminal ist beendet.')
                try:
                    data = data[os.write(self._master, data) :]
                except BlockingIOError:
                    continue

    def resize(self, cols, rows):
        import fcntl
        import struct
        import termios

        with self._lock:
            if self._master is not None:
                fcntl.ioctl(self._master, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))

    def _groups(self) -> set[int]:
        """The process groups of this terminal's session as they are now: never a number that was given away since."""
        session, groups = self._process.pid, set()
        for entry in os.listdir('/proc') if os.path.isdir('/proc/self') else [str(session)]:
            if entry.isdigit():
                try:
                    if os.getsid(int(entry)) == session:
                        groups.add(os.getpgid(int(entry)))
                except (ProcessLookupError, PermissionError):
                    pass
        return groups

    @staticmethod
    def _tell(number, groups):
        for group in groups:
            try:
                os.killpg(group, number)
            except (ProcessLookupError, PermissionError):
                pass

    def stop(self):
        """As when a terminal window is closed: hang up, and end the shell and the program in front if they ignore it.
        A program the person detached on purpose (nohup) stays."""
        import fcntl
        import termios

        ends = {self._process.pid}
        try:
            ends.add(int.from_bytes(fcntl.ioctl(self._master, termios.TIOCGPGRP, b'\0' * 4), sys.byteorder))
        except (OSError, TypeError):
            pass
        groups = self._groups()
        if not groups:  # not a session of its own yet
            self._process.terminate()
        self._tell(signal.SIGHUP, groups)
        self._tell(signal.SIGCONT, groups)
        end = time.monotonic() + KILL_AFTER_SECONDS
        while self._process.poll() is None or self._groups() & ends:
            if time.monotonic() > end:
                self._tell(signal.SIGKILL, self._groups() & ends)
                if self._process.poll() is None:
                    self._process.kill()
                break
            time.sleep(0.02)

    def close(self):
        """After the last ``read``."""
        with self._lock:
            master, self._master = self._master, None
        if master is not None:
            os.close(master)
        self._process.wait()


class _Windows:
    def __init__(self, cwd, cols, rows):
        from winpty import PTY

        self._pty = PTY(cols, rows)
        block = ''.join(f'{key}={value}\0' for key, value in environment().items()) + '\0'
        if not self._pty.spawn(shell(), cmdline=' -NoLogo', cwd=cwd, env=block):
            raise OSError('ConPTY')

    def read(self) -> bytes:
        try:
            while True:
                text = self._pty.read(blocking=True)
                if text:
                    return text.encode('utf-8', 'replace')
                if self._pty.iseof() or not self._pty.isalive():
                    return b''
        except Exception:  # WinptyError: the shell has ended
            return b''

    def write(self, text: str):
        self._pty.write(text)

    def resize(self, cols, rows):
        self._pty.set_size(cols, rows)

    def stop(self):
        try:
            os.kill(self._pty.pid, signal.SIGTERM)
        except OSError:
            pass
        self._pty.cancel_io()

    def close(self):
        self._pty = None  # closes the console and with it the programs still in it


class Session:
    def __init__(self, owner, title, cwd, cols, rows):
        self.id = secrets.token_hex(16)
        self.owner = owner
        self.title = title
        self.running = True
        self.seen = 0  # up to here some page has already shown (and answered) the output
        self._lock = threading.Lock()
        self._writing = threading.Lock()
        self._kept = bytearray()
        self._start = 0  # position of the first kept byte
        self._waiting = set()
        self._shell = (_Windows if os.name == 'nt' else _Posix)(cwd, _clamp(cols, COLS), _clamp(rows, ROWS))
        self._reader = threading.Thread(target=self._read, name='myai-terminal', daemon=True)
        self._reader.start()

    def _read(self):
        try:
            while data := self._shell.read():
                with self._lock:
                    self._kept += data
                    if len(self._kept) > KEEP_BYTES + CHUNK_BYTES:
                        cut = len(self._kept) - KEEP_BYTES
                        del self._kept[:cut]
                        self._start += cut
                self._wake()
        finally:
            self.running = False
            self._shell.close()
            self._wake()

    def _wake(self):
        with self._lock:
            waiting = list(self._waiting)
        for loop, event in waiting:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:  # that page's connection is gone
                pass

    def after(self, position):
        """``(from, data)``: the next output from ``position`` on; a later ``from`` means that something is missing."""
        with self._lock:
            begin = max(position, self._start)
            offset = begin - self._start
            data = bytes(self._kept[offset : offset + CHUNK_BYTES])
            self.seen = max(self.seen, begin + len(data))
            return begin, data

    async def follow(self, position, pause=15.0):
        """The output from ``position`` on as ``(from, data)``, ``None`` after a while without any, until the end."""
        entry = (asyncio.get_running_loop(), asyncio.Event())
        with self._lock:
            self._waiting.add(entry)
        try:
            while True:
                entry[1].clear()
                running = self.running
                begin, data = self.after(position)
                if data:
                    position = begin + len(data)
                    yield begin, data
                elif not running:
                    return
                else:
                    try:
                        await asyncio.wait_for(entry[1].wait(), pause)
                    except TimeoutError:
                        yield None
        finally:
            with self._lock:
                self._waiting.discard(entry)

    def write(self, text):
        if not self.running:
            raise TerminalError('Dieses Terminal ist beendet.')
        with self._writing:
            try:
                self._shell.write(text)
            except (OSError, TypeError, AttributeError):  # ended in this moment
                raise TerminalError('Dieses Terminal ist beendet.') from None

    def resize(self, cols, rows):
        if self.running:
            try:
                self._shell.resize(_clamp(cols, COLS), _clamp(rows, ROWS))
            except (OSError, AttributeError):
                pass

    def stop(self):
        if self.running:
            try:
                self._shell.stop()
            except (OSError, AttributeError, TypeError):  # ended in this moment
                pass
        self._reader.join(KILL_AFTER_SECONDS)


_sessions: dict[str, Session] = {}
_registry = threading.Lock()


def sessions(owner) -> list[Session]:
    with _registry:
        return [session for session in _sessions.values() if session.owner == owner]


def get(owner, session_id) -> Session | None:
    with _registry:
        session = _sessions.get(session_id)
    return session if session is not None and session.owner == owner else None


def start(owner, *, title='Terminal', cwd=None, cols=80, rows=24, allowed=lambda: True) -> Session:
    """``allowed`` is asked once more where ``end_all`` cannot slip in between: switching off leaves no terminal behind."""
    if not available():
        raise TerminalError('Das Terminal gibt es nur am PC.')
    with _registry:
        if sum(session.owner == owner for session in _sessions.values()) >= MAX_SESSIONS:
            raise TerminalError(f'Es sind schon {MAX_SESSIONS} Terminals offen. Beende zuerst eines.')
        if not allowed():
            raise TerminalError('Das Terminal ist ausgeschaltet.')
        session = Session(owner, title, cwd or home(), cols, rows)
        _sessions[session.id] = session
    return session


def end(owner, session_id) -> bool:
    session = get(owner, session_id)
    if session is None:
        return False
    with _registry:
        _sessions.pop(session_id, None)
    session.stop()
    return True


def end_all(owner=None):
    """All terminals of a person, or every one when MyAI closes."""
    with _registry:
        chosen = [session for session in _sessions.values() if owner is None or session.owner == owner]
        for session in chosen:
            del _sessions[session.id]
    enders = [threading.Thread(target=session.stop) for session in chosen]
    for thread in enders:
        thread.start()
    for thread in enders:
        thread.join()
