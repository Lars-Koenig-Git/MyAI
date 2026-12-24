"""One local server owns a data folder while its API is running."""

import atexit
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import time

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt
elif os.name == 'posix':
    import fcntl

_locks = []
RUNTIME_LOCK = '.myai-runtime.lock'
FOREGROUND_LOCK = '.myai-foreground.lock'
_LOCK_ERROR = (
    'Dieser MyAI-Datenordner kann nicht gesperrt werden oder wird bereits von einer anderen Instanz verwendet.'
)


class ProfileLockError(RuntimeError):
    pass


class ProfileBusyError(ProfileLockError):
    pass


def _open_windows(path):
    # No read/write/delete sharing while the handle is alive (metadata-only
    # opens are still possible). Open the reparse point itself, never its target.
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    info = kernel32.GetFileInformationByHandleEx
    info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    class AttributeTagInfo(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('reparse_tag', wintypes.DWORD)]

    handle = create(
        str(path), 0x80000000 | 0x40000000, 0, None, 4, 0x80 | 0x00200000, None
    )  # OPEN_ALWAYS, OPEN_REPARSE_POINT
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = AttributeTagInfo()
        if not info(handle, 9, ctypes.byref(attributes), ctypes.sizeof(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
        if attributes.attributes & (0x400 | 0x10):  # reparse point or directory
            raise OSError('Invalid lock file')
        # The new file inherits its parent directory's Windows ACL. There is no
        # POSIX chmod equivalent here; the data directory must be access-controlled.
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        close_handle(handle)
        raise
    return descriptor


def _lock(path):
    descriptor = None
    try:
        if os.name == 'nt':
            descriptor = _open_windows(path)
        elif os.name == 'posix':
            descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise OSError('Invalid lock file')
            os.fchmod(descriptor, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, PermissionError):
                raise ProfileBusyError(_LOCK_ERROR) from None
        else:
            raise OSError('Unsupported platform')
        return descriptor
    except BaseException as exc:
        if descriptor is not None:
            os.close(descriptor)
        if not isinstance(exc, Exception) or isinstance(exc, ProfileLockError):
            raise
        if getattr(exc, 'winerror', None) in (32, 33):  # sharing or lock violation
            raise ProfileBusyError(_LOCK_ERROR) from None
        raise ProfileLockError(_LOCK_ERROR) from None


def acquire(data_dir):
    _locks.append(_lock(Path(data_dir) / RUNTIME_LOCK))


@contextmanager
def foreground_gate(data_dir):
    descriptor = _lock(Path(data_dir) / FOREGROUND_LOCK)
    try:
        yield
    finally:
        os.close(descriptor)


def wait_lock(path, deadline):
    """Take one profile lock; while another MyAI holds it, wait until ``deadline`` (monotonic)."""
    while True:
        try:
            return _lock(path)
        except ProfileBusyError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


@contextmanager
def foreground_start(data_dir, *, timeout=25):
    """Reserve foreground startup and wait for a running timer to yield."""
    deadline = time.monotonic() + timeout
    directory = Path(data_dir)
    descriptor = wait_lock(directory / FOREGROUND_LOCK, deadline)
    try:
        # The server still acquires and owns the real profile lock. While the
        # foreground gate is held, no timer can race it to that lock.
        os.close(wait_lock(directory / RUNTIME_LOCK, deadline))
        yield
    finally:
        os.close(descriptor)


def close():
    while _locks:
        os.close(_locks.pop())


atexit.register(close)
