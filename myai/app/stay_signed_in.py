"""„Auf diesem PC angemeldet bleiben“: the MyAI password, kept for the next start on this Windows PC.

Windows encrypts it for the person's own Windows account (DPAPI); nobody else's account and no other
PC opens it, and it only opens together with the path of the profile it belongs to. The file lies
beside the profile folder, never in it: backups and the device sync only ever see the profile.

It is written by the starter after MyAI opened with that password, and read by the starter alone. The
running MyAI only deletes it (signing out, a changed password). Whatever does not open any more is
deleted, and MyAI asks for the password as usual.

With the password lies a random key: with it, a second start proves to the running MyAI that it may
sign the browser in (profile_signin.start_ticket). The password itself is never sent for that.
"""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import secrets
import time

from myai.app.configuration import is_link

KEY_BYTES = 32
_LIMIT = 64 * 1024
_PURPOSE = b'MyAI: auf diesem PC angemeldet bleiben, v1\0'


@dataclass
class Choice:
    """The tick in the password window."""

    wanted: bool = True


@dataclass(frozen=True)
class Saved:
    password: str = field(repr=False)
    key: bytes = field(repr=False)


def new(password):
    return Saved(password, secrets.token_bytes(KEY_BYTES))


def available():
    return os.name == 'nt' and os.environ.get('MYAI_RUNTIME') != 'android'


def file(directory):
    directory = Path(directory).resolve()
    return directory.with_name(directory.name + '-angemeldet')


def remembered(directory):
    return available() and file(directory).is_file()


def load(directory):
    """What was saved for this profile, or None; a file that does not open any more is deleted."""
    if not available():
        return None
    path = file(directory)
    _delete(_temporary(path))  # Left behind by a start that ended while it wrote.
    try:
        if is_link(path) or path.stat().st_size > _LIMIT:
            raise ValueError
        values = json.loads(_unprotect(path.read_bytes(), _entropy(directory)))
        saved = Saved(values['password'], bytes.fromhex(values['key']))
        if not isinstance(saved.password, str) or not saved.password or len(saved.key) != KEY_BYTES:
            raise ValueError
        return saved
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        forget(directory)
        return None


def save(directory, saved):
    content = json.dumps({'password': saved.password, 'key': saved.key.hex()}).encode('utf-8')
    path = file(directory)
    temporary = _temporary(path)
    temporary.unlink(missing_ok=True)
    with open(temporary, 'xb') as target:
        target.write(_protect(content, _entropy(directory)))
    temporary.replace(path)


def forget(directory):
    """True when nothing is kept any more."""
    path = file(directory)
    return all([_delete(path), _delete(_temporary(path))])


def _temporary(path):
    return path.with_name(path.name + '.tmp')


def _delete(path):
    """Another program (a virus scanner) can hold a file for a moment: try for half a second."""
    for pause in (0.1, 0.2, 0.2, None):
        # Only what exists: the running MyAI's guard lets it delete the password file, nothing else here.
        if not os.path.lexists(path):
            return True
        try:
            path.unlink()
            return True
        except OSError:
            if pause is not None:
                time.sleep(pause)
    return not os.path.lexists(path)


def _entropy(directory):
    """Binds the file to this profile's path."""
    path = os.path.normcase(Path(directory).resolve())
    return hashlib.sha256(_PURPOSE + path.encode('utf-8')).digest()


# ---------------------------------------------------------------- Windows DPAPI, for the signed-in Windows user


def _protect(data, entropy):
    return _dpapi('CryptProtectData', data, entropy)


def _unprotect(data, entropy):
    return _dpapi('CryptUnprotectData', data, entropy)


def _dpapi(name, data, entropy):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]

    def blob(content):
        buffer = ctypes.create_string_buffer(content, len(content))
        return Blob(len(content), ctypes.addressof(buffer)), buffer

    call = getattr(ctypes.WinDLL('crypt32', use_last_error=True), name)
    pointer = ctypes.POINTER(Blob)
    call.argtypes = [pointer, ctypes.c_void_p, pointer, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pointer]
    call.restype = wintypes.BOOL
    free = ctypes.WinDLL('kernel32').LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    (source, source_buffer), (extra, _extra_buffer), result = blob(data), blob(entropy), Blob()
    ui_forbidden = 0x1
    try:
        if not call(ctypes.byref(source), None, ctypes.byref(extra), None, None, ui_forbidden, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.memset(source_buffer, 0, len(data))
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(result.data, 0, result.size)
        free(result.data)
