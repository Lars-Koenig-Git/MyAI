"""The child process that prepares one table file on the PC (14a A3), and how the server starts and ends it.

``build`` starts it with a fixed command, folder and environment, approved for exactly that start in
``myai.app.guard`` (``audit_table_process``). The process runs ``source.build``, the same function with the same
readers as the thread on the phone, and nothing else: no network, no further process, writing only in the tables
folder (``_lock_down``). It reads one header line (JSON) and then the original's bytes on standard input and writes at
most four lines a second ``{"phase", "rows", "cells"}`` on standard output, at the end ``{"done": {…}}`` or
``{"error": {"message", "status"}}``: never the text of a cell, not even in an error. It gets the key of this one
prepared file (``brain_database.table_key``), never the profile's. When the server goes away (its end of standard
input closes), the process ends at once; one left over anyway is ended by ``end_orphans`` at the next tidy.

Cancelling ends the process (after 0.5 s hard) and removes its part file, whatever it is busy with.
"""

from contextvars import ContextVar
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
from time import monotonic

MAX_HEADER = 64 * 1024
MAX_LINE = 4 * 1024
REPORT_SECONDS = 0.25  # at most four progress lines a second
GRACE_SECONDS = 30  # beyond the budget's own brake, before the server ends a process that says nothing
_approval = ContextVar('myai_table_process', default=None)
_lock = threading.Lock()
_running = {}  # pid: process, of the processes this server started and has not ended yet
_FAILED = 'Die Tabelle ließ sich nicht aufbereiten. Bitte öffne sie noch einmal.'


def command(folder):
    """The one command that starts a table process for the tables folder ``folder``."""
    return [sys.executable, '-X', 'utf8', '-B', '-m', 'myai.tables.worker', str(folder)]


def _environment():
    return {'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1'}


def _directory():
    from myai.app.configuration import ROOT

    return str(ROOT)


def audit_table_process(args):
    """For ``myai.app.guard``: True for exactly the approved start of a table process, False when none is being
    started; anything else while one is being started is refused."""
    approval = _approval.get()
    if approval is None:
        return False
    executable, argv, cwd, env = args
    wanted, directory, environment = approval
    if executable != wanted[0] or list(argv or ()) != wanted or cwd != directory or env != environment:
        raise PermissionError('Nur der feste Tabellenprozess von MyAI ist erlaubt.')
    return True


def available():
    """Whether a table process can run here: the PC (Linux), not the phone and not Windows, where the same work runs
    in a thread."""
    return os.name == 'posix' and os.environ.get('MYAI_RUNTIME') != 'android' and sys.platform.startswith('linux')


# ---------------------------------------------------------------- The server's side


class Ended(Exception):
    """The process was ended on purpose (``cancel``); its part file is gone."""


def _message(line):
    try:
        found = json.loads(line)
    except ValueError:
        return None
    return found if type(found) is dict and len(found) <= 3 else None


def _error(found):
    from .prepare import TableError

    error = found.get('error')
    if type(error) is dict and type(error.get('message')) is str and type(error.get('status')) is int:
        if 0 < len(error['message']) <= 500 and 400 <= error['status'] <= 599:
            return TableError(error['message'], error['status'])
    return TableError(_FAILED, 500)


def _end(process):
    """End ``process``: its standard input closes (it leaves at once), after 0.5 s it is stopped, then killed."""
    for stream in (process.stdin, process.stdout):
        try:
            stream.close()
        except OSError:
            pass
    try:
        process.wait(0.5)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(0.5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    with _lock:
        _running.pop(process.pid, None)


def build(kind, original, sheet, target, *, key, meta, budget, cancel, report):
    """Prepare sheet ``sheet`` of ``original`` (``files.Original``) into ``target`` in a table process: ``{'rows',
    'columns'}``. The bytes go to the process piece by piece; a large original is never whole in the server.

    ``cancel()`` is asked at least every 0.25 s: True ends the process and raises ``prepare.Cancelled``;
    ``report(rows, cells)`` hears the progress. Raises TableError with the process's sentence. Nothing of a failed
    or cancelled run stays: its part file is removed here."""
    from . import prepare as preparing

    target = Path(target)
    part = preparing.part_of(target)
    header = {
        'kind': kind,
        'sheet': sheet,
        'target': target.name,
        'part': part.name,
        'budget': budget,
        'meta': meta,
        'key': None if key is None else key.hex(),
        'size': original.size,
    }
    argv, directory, environment = command(target.parent), _directory(), _environment()
    token = _approval.set((argv, directory, environment))
    try:
        process = subprocess.Popen(
            argv,
            executable=argv[0],
            cwd=directory,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    finally:
        _approval.reset(token)
    with _lock:
        _running[process.pid] = process
    summary = None
    try:
        try:
            process.stdin.write(json.dumps(header).encode() + b'\n')
            for chunk in original.chunks():
                if cancel():
                    raise preparing.Cancelled()
                process.stdin.write(chunk)
            process.stdin.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # it ended early; what it said comes below
        deadline = monotonic() + preparing.limit(budget, 'seconds') + GRACE_SECONDS
        pending, reader = b'', process.stdout.fileno()
        while True:
            if cancel():
                raise preparing.Cancelled()
            if monotonic() > deadline:
                raise preparing.TableError(_FAILED, 503)
            ready, _, _ = select.select([reader], [], [], REPORT_SECONDS)
            if not ready:
                continue
            chunk = os.read(reader, 65536)
            if not chunk:
                break
            pending += chunk
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                found = _message(line)
                if found is None:
                    raise preparing.TableError(_FAILED, 500)
                if 'error' in found:
                    raise _error(found)
                if 'done' in found:
                    done = found['done']
                    if type(done) is dict and all(type(done.get(name)) is int for name in ('rows', 'columns')):
                        summary = {'rows': done['rows'], 'columns': done['columns']}
                elif type(found.get('rows')) is int and type(found.get('cells')) is int:
                    report(found['rows'], found['cells'])
            if len(pending) > MAX_LINE:
                raise preparing.TableError(_FAILED, 500)
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            raise preparing.TableError(_FAILED, 500) from None
        if summary is None or process.returncode != 0 or not target.is_file():
            raise preparing.TableError(_FAILED, 500)
        return summary
    finally:
        _end(process)
        if summary is None:
            part.unlink(missing_ok=True)
            preparing.journal(part).unlink(missing_ok=True)


def end_orphans(folder):
    """End table processes for ``folder`` that this server did not start or no longer follows (left over after a
    hard end of an earlier server). Recognised by their fixed command line; Linux only."""
    wanted = '\0'.join(command(folder)).encode() + b'\0'
    with _lock:
        ours = set(_running)
    ended = 0
    try:
        entries = os.listdir('/proc')
    except OSError:
        return 0
    for entry in entries:
        if not entry.isdecimal() or int(entry) in ours or int(entry) == os.getpid():
            continue
        try:
            with open(f'/proc/{entry}/cmdline', 'rb') as source:
                line = source.read(4096)
        except OSError:
            continue
        if line == wanted:
            try:
                os.kill(int(entry), signal.SIGKILL)
                ended += 1
            except OSError:
                pass
    return ended


# ---------------------------------------------------------------- The process's side

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_CHANGES = {
    'os.remove',
    'os.rename',
    'os.rmdir',
    'os.mkdir',
    'os.chmod',
    'os.chown',
    'os.truncate',
    'os.link',
    'os.symlink',
    'os.utime',
    'shutil.rmtree',
}
_BLOCKED = {
    'socket.connect',
    'socket.bind',
    'socket.sendto',
    'socket.getaddrinfo',
    'subprocess.Popen',
    'os.system',
    'os.exec',
    'os.posix_spawn',
    'os.spawn',
    'os.fork',
    'os.forkpty',
    'pty.spawn',
}


def _lock_down(folder):
    """No network, no further process, writing only inside ``folder`` (Python's audit events; SQLite opens only the
    part file it is given)."""

    def inside(raw):
        if raw is None or isinstance(raw, int):
            return True
        path = Path(os.path.abspath(os.fsdecode(raw)))
        return path.parent.resolve() == folder

    def audit(event, args):
        if event in _BLOCKED:
            raise PermissionError('Der Tabellenprozess darf das nicht.')
        if event == 'open' and len(args) > 2 and isinstance(args[2], int) and args[2] & _WRITES:
            if not inside(args[0]):
                raise PermissionError('Der Tabellenprozess schreibt nur in den Tabellenordner.')
        elif event in _CHANGES:
            paths = args[:2] if event in ('os.rename', 'os.link') else args[:1]
            if not all(inside(path) for path in paths):
                raise PermissionError('Der Tabellenprozess schreibt nur in den Tabellenordner.')
        elif event == 'sqlite3.connect' and args and not inside(str(args[0]).removeprefix('file:').split('?')[0]):
            raise PermissionError('Der Tabellenprozess schreibt nur in den Tabellenordner.')

    sys.addaudithook(audit)


def _opener(key):
    if key is None:
        import sqlite3

        def plain(path, *, read_only=False, create=False):
            mode = 'ro' if read_only else 'rwc' if create else 'rw'
            return sqlite3.connect(Path(path).as_uri() + '?mode=' + mode, uri=True)

        return plain
    from sqlcipher3 import dbapi2 as cipher

    from myai.app.brain_database import _connect

    raw = bytes.fromhex(key)

    def protected(path, *, read_only=False, create=False):
        return _connect(Path(path), cipher=cipher, key=raw, read_only=read_only, create=create)

    return protected


def _read(stream, size):
    parts, left = [], size
    while left:
        chunk = stream.read(min(left, 1024 * 1024))
        if not chunk:
            raise EOFError()
        parts.append(chunk)
        left -= len(chunk)
    return b''.join(parts)


def _send(out, message):
    out.write(json.dumps(message, separators=(',', ':')).encode() + b'\n')
    out.flush()


def _server_gone(descriptor):
    """Ends the process as soon as the server's end of standard input closes (the server ended or cancelled). Reads
    the descriptor itself: a thread waiting in the buffered reader would block the end of the process."""
    try:
        os.read(descriptor, 1)
    finally:
        os._exit(3)


def main(argv):
    folder = Path(argv[0]).resolve()
    from myai.tables import prepare as preparing, source

    _lock_down(folder)
    stdin, out = sys.stdin.buffer, sys.stdout.buffer
    try:
        header = json.loads(stdin.readline(MAX_HEADER))
        kind, sheet, budget, size = header['kind'], header['sheet'], header['budget'], header['size']
        target, part = folder / header['target'], folder / header['part']
        if (
            kind not in ('csv', 'xlsx')
            or budget not in preparing.BUDGETS
            or type(size) is not int
            or size < 0
            or (sheet is not None and type(sheet) is not int)
            or target.parent != folder
            or part.parent != folder
            or not part.name.startswith(target.name + '.')
        ):
            raise ValueError('header')
        data = _read(stdin, size)
        opener = _opener(header['key'])
    except Exception:
        _send(out, {'error': {'message': _FAILED, 'status': 500}})
        return 1
    threading.Thread(target=_server_gone, args=(stdin.fileno(),), daemon=True).start()
    last = [0.0]

    def report(watch):
        now = monotonic()
        if now - last[0] >= REPORT_SECONDS:
            last[0] = now
            _send(out, {'phase': 'reading', 'rows': watch.rows, 'cells': watch.cells})

    watch = preparing.Watch(seconds=preparing.limit(budget, 'seconds'), report=report)
    try:
        summary = source.build(
            kind, data, sheet or 0, target, opener, watch=watch, meta=header['meta'], budget=budget, part=part
        )
    except preparing.TableError as error:
        _send(out, {'error': {'message': str(error), 'status': error.status}})
        return 1
    except Exception:
        _send(out, {'error': {'message': _FAILED, 'status': 500}})
        return 1
    _send(out, {'done': summary})
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
