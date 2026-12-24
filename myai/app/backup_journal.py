"""Local crash rollback for a quiescent restore; no application imports.

The caller must exclude all concurrent application readers/writers and close or
roll back its SQLAlchemy transaction before leaving on error. Startup recovery
runs before importing the application. This is operation metadata, not another
personal data store or a cloud backup format.
"""

from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _open_directory = _kernel32.CreateFileW
    _open_directory.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _open_directory.restype = wintypes.HANDLE
    _flush_buffers = _kernel32.FlushFileBuffers
    _flush_buffers.argtypes = [wintypes.HANDLE]
    _flush_buffers.restype = wintypes.BOOL
    _close_handle = _kernel32.CloseHandle
    _close_handle.argtypes = [wintypes.HANDLE]
    _close_handle.restype = wintypes.BOOL

MAX_PREIMAGE_BYTES = 512 * 1024 * 1024
DIRECTORY = '.backup-restore'


class JournalError(ValueError):
    pass


def _sync_dir(path):
    if os.name == 'nt':
        # GENERIC_WRITE, read/write/delete sharing, OPEN_EXISTING, BACKUP_SEMANTICS.
        handle = _open_directory(str(path), 0x40000000, 7, None, 3, 0x02000000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not _flush_buffers(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _close_handle(handle)
        return
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_file(path):
    with path.open('r+b' if os.name == 'nt' else 'rb') as source:
        os.fsync(source.fileno())


def _is_link(path):
    try:
        details = path.lstat()
    except FileNotFoundError:
        return False
    return (
        stat.S_ISLNK(details.st_mode) or getattr(details, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _write(path, data):
    with open(path, 'xb') as target:
        os.chmod(path, 0o600)
        target.write(data)
        target.flush()
        os.fsync(target.fileno())


def _mark(directory, name):
    temporary = directory / (name + '.tmp')
    temporary.unlink(missing_ok=True)
    _write(temporary, b'1')
    os.replace(temporary, directory / name)
    _sync_dir(directory)


def _cleanup(directory):
    base = directory.parent
    # A crash during rmtree must not leave an apparent PREPARED transaction
    # whose preimages were already partially deleted.
    if not directory.name.startswith('cleanup-'):
        target = base / ('cleanup-' + directory.name)
        os.replace(directory, target)
        _sync_dir(base)
        directory = target
    shutil.rmtree(directory)
    _sync_dir(base)


def _target(root, value):
    path = Path(value)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            raise JournalError('Ungültiger Wiederherstellungspfad.') from None
    if not path.parts or any(part in {'.', '..'} for part in path.parts) or path.parts[0] == DIRECTORY:
        raise JournalError('Ungültiger Wiederherstellungspfad.')
    target = root / path
    for parent in [root, *list(target.parents)[:-1], target]:
        if _is_link(parent):
            raise JournalError('Symbolische Verknüpfungen sind keine Wiederherstellungsziele.')
    if not target.resolve().is_relative_to(root):
        raise JournalError('Ungültiger Wiederherstellungspfad.')
    return target


def _open_sqlite(path, *, read_only=False):
    if read_only:
        return sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    return sqlite3.connect(path)


def _sqlite_copy(source, target, open_database):
    with closing(open_database(source, read_only=True)) as connection:
        page_count = int(connection.execute('PRAGMA page_count').fetchone()[0])
        page_size = int(connection.execute('PRAGMA page_size').fetchone()[0])
        if page_count * page_size > MAX_PREIMAGE_BYTES:
            raise JournalError('Der lokale Rückrollbestand überschreitet die Sicherungsgrenze.')
        with closing(open_database(target)) as destination:
            os.chmod(target, 0o600)
            connection.backup(destination)
    _sync_file(target)


def _hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for part in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(part)
    return digest.hexdigest()


def _load_plan(root, directory):
    path = directory / 'plan.json'
    if _is_link(path) or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise JournalError('Das Wiederherstellungsjournal ist beschädigt.')
    try:
        plan = json.loads(path.read_bytes())
        if (
            set(plan) != {'format', 'database', 'files', 'created_dirs'}
            or plan['format'] != 'myai-restore-journal-v1'
            or not isinstance(plan['files'], list)
            or len(plan['files']) > 20000
            or not isinstance(plan['created_dirs'], list)
        ):
            raise ValueError()
        seen = set()
        for row in plan['files']:
            if (
                not isinstance(row, dict)
                or set(row) != {'path', 'existed', 'preimage', 'sha256'}
                or type(row['existed']) is not bool
            ):
                raise ValueError()
            target = _target(root, row['path'])
            if target in seen:
                raise ValueError()
            seen.add(target)
            if row['existed']:
                preimage = directory / row['preimage']
                if (
                    preimage.parent != directory
                    or _is_link(preimage)
                    or not preimage.is_file()
                    or _hash(preimage) != row['sha256']
                ):
                    raise ValueError()
        database = plan['database']
        if database is not None:
            if (
                set(database) != {'sha256'}
                or _is_link(directory / 'database.sqlite')
                or _hash(directory / 'database.sqlite') != database['sha256']
            ):
                raise ValueError()
        for value in plan['created_dirs']:
            _target(root, value)
        return plan
    except (ValueError, KeyError, TypeError, OSError):
        raise JournalError('Das Wiederherstellungsjournal ist beschädigt; Appstart angehalten.') from None


def _rollback(root, directory, plan, open_database):
    # Keep preimages and plan until all operations are durable. An interrupted
    # rollback is repeated from the same verified preimages on the next start.
    if plan['database'] is not None:
        _sqlite_copy(directory / 'database.sqlite', root / 'app.db', open_database)
    for index, row in enumerate(plan['files']):
        target = _target(root, row['path'])
        guard = nullcontext()
        if target.name == 'memory.json':
            from myai.app.memory_vector_cache import prune_on_write

            # Restored bytes are not parsed here; the whole cache is rebuilt.
            guard = prune_on_write(target, None)
        if row['existed']:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = directory / f'rollback-{index:08d}'
            temporary.unlink(missing_ok=True)
            _write(temporary, (directory / row['preimage']).read_bytes())
            with guard:
                os.replace(temporary, target)
        else:
            if target.is_dir():
                raise JournalError('Wiederherstellungsziel ist unerwartet ein Verzeichnis.')
            with guard:
                target.unlink(missing_ok=True)
        if target.parent.exists():
            _sync_dir(target.parent)
    for value in sorted(plan['created_dirs'], key=lambda x: len(Path(x).parts), reverse=True):
        target = _target(root, value)
        if target.is_dir():
            try:
                target.rmdir()
            except OSError:
                continue
            _sync_dir(target.parent)
    _sync_dir(root)


def recover_pending_restores(data_dir, *, open_database=_open_sqlite):
    root = Path(data_dir).resolve()
    base = root / DIRECTORY
    if _is_link(base):
        raise JournalError('Ungültiger Wiederherstellungsordner.')
    if not base.exists():
        return
    if not base.is_dir():
        raise JournalError('Ungültiger Wiederherstellungsordner.')
    for directory in sorted(base.iterdir()):
        if _is_link(directory) or not directory.is_dir() or not directory.name.startswith(('tx-', 'cleanup-')):
            raise JournalError('Unerwartetes Wiederherstellungsjournal; Appstart angehalten.')
        if (
            directory.name.startswith('cleanup-')
            or (directory / 'COMMITTED').is_file()
            or (directory / 'ROLLEDBACK').is_file()
        ):
            _cleanup(directory)
        elif (directory / 'PREPARED').is_file():
            plan = _load_plan(root, directory)
            _rollback(root, directory, plan, open_database)
            _mark(directory, 'ROLLEDBACK')
            _cleanup(directory)
        else:
            # Application mutation is forbidden before PREPARED is fsynced.
            _cleanup(directory)
        _sync_dir(base)


@contextmanager
def transaction(data_dir, mutable_paths, *, open_database=_open_sqlite):
    """Use one database opener for snapshots, durability and crash rollback.

    A protected profile must use a keyed opener for both the live database
    and its journal copy, including when calling recover_pending_restores.
    """
    root = Path(data_dir).resolve()
    if not root.is_dir():
        raise JournalError('Der lokale Datenordner fehlt.')
    base = root / DIRECTORY
    if _is_link(base):
        raise JournalError('Ungültiger Wiederherstellungsordner.')
    base.mkdir(exist_ok=True, mode=0o700)
    os.chmod(base, 0o700)
    if any(base.iterdir()):
        raise JournalError('Eine Wiederherstellung muss zuerst beim Appstart bereinigt werden.')
    directory = base / ('tx-' + secrets.token_hex(12))
    directory.mkdir(mode=0o700)
    prepared = False
    finished = False
    try:
        targets = sorted({_target(root, value) for value in mutable_paths})
        if len(targets) > 20000 or any(root / name in targets for name in ('app.db', 'app.db-wal', 'app.db-shm')):
            raise JournalError('Ungültige Wiederherstellungsdateien.')
        plan = {'format': 'myai-restore-journal-v1', 'database': None, 'files': [], 'created_dirs': []}
        database = root / 'app.db'
        if _is_link(database) or not database.is_file():
            raise JournalError('Die lokale Datenbank fehlt.')
        _sqlite_copy(database, directory / 'database.sqlite', open_database)
        plan['database'] = {'sha256': _hash(directory / 'database.sqlite')}
        total = (directory / 'database.sqlite').stat().st_size
        created_dirs = set()
        for index, target in enumerate(targets):
            relative = target.relative_to(root).as_posix()
            existed = target.exists()
            if existed and not target.is_file():
                raise JournalError('Ungültiges Wiederherstellungsziel.')
            row = {'path': relative, 'existed': existed, 'preimage': None, 'sha256': None}
            if existed:
                total += target.stat().st_size
                if total > MAX_PREIMAGE_BYTES:
                    raise JournalError('Der lokale Rückrollbestand überschreitet die Sicherungsgrenze.')
                row['preimage'] = f'file-{index:08d}'
                _write(directory / row['preimage'], target.read_bytes())
                row['sha256'] = _hash(directory / row['preimage'])
            for parent in target.parents:
                if parent == root:
                    break
                if not parent.exists():
                    created_dirs.add(parent.relative_to(root).as_posix())
            plan['files'].append(row)
        plan['created_dirs'] = sorted(created_dirs)
        _write(directory / 'plan.json', json.dumps(plan, ensure_ascii=False).encode())
        _write(directory / 'PREPARED', b'1')
        _sync_dir(directory)
        _sync_dir(base)
        _sync_dir(root)
        prepared = True
        try:
            yield
            # The caller commits SQLite and fsyncs restored files before this.
            for target in targets:
                if target.is_file():
                    _sync_file(target)
                    _sync_dir(target.parent)
            directories = {root}
            for target in targets:
                for parent in target.parents:
                    if parent.is_relative_to(root) and parent.is_dir():
                        directories.add(parent)
            for parent in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                _sync_dir(parent)
            with closing(open_database(root / 'app.db')) as connection:
                checkpoint = connection.execute('PRAGMA wal_checkpoint(FULL)').fetchone()
                if checkpoint and checkpoint[0]:
                    raise JournalError('Die Datenbank konnte nicht vollständig gesichert werden.')
            for path in (root / 'app.db', root / 'app.db-wal'):
                if path.is_file():
                    _sync_file(path)
            _sync_dir(root)
            _mark(directory, 'COMMITTED')
            finished = True
        except BaseException:
            # Once the terminal decision is visible it must never be rolled
            # back, even if directory fsync or cleanup reports an I/O failure.
            # Startup sees either a durable COMMITTED or the durable PREPARED
            # preimage and can choose a complete state in either case.
            if (directory / 'COMMITTED').exists():
                raise
            _rollback(root, directory, _load_plan(root, directory), open_database)
            _mark(directory, 'ROLLEDBACK')
            finished = True
            raise
    finally:
        # A failed rollback deliberately leaves PREPARED for fail-closed startup.
        if directory.exists() and (not prepared or finished):
            _cleanup(directory)
