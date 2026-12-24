"""Owner-scoped, in-process Android llama.cpp adapter.

The opt-in is kept in protected user preferences and is deliberately not part
of the device-preference or backup allowlists. The native model is opened for
one answer at a time and closed afterward so speech can reclaim RAM.

L1b: the opt-in is „Verwenden“ in the local model list. It makes the chosen
model selectable in the chat (myai.phone_model) and lets the private helpers
(mail and memory on this device) use it; everything stays on the phone.
"""

import asyncio
import ctypes
import hashlib
import json
import os
from pathlib import Path
import statistics
import threading
import time

from fastapi import HTTPException


# L1: the person picks one model from the checked list (myai.local_models);
# the first built-in model stays the default, so existing installs keep working.
DEFAULT_MODEL = 'qwen2.5-1.5b'
CONTEXT_LENGTH = 4096
MODEL_PREFERENCE = 'myai_android_llama_enabled'
MODEL_CHOICE = 'myai_android_llama_model'
MAX_MESSAGES = 64
MAX_PROMPT_BYTES = 64 * 1024
MAX_MESSAGE_BYTES = 16 * 1024
MAX_OUTPUT_TOKENS = 1024
_OUTPUT_BYTES_PER_TOKEN = 32

# How long answers really took on this phone (seconds, newest last, per model): the local model
# list says „etwa 1 Minute je Antwort“ from these instead of a guess. Device data, not synced.
SPEED_FILE = 'speed.json'
_SPEED_KEEP = 5
_speed_lock = threading.Lock()

_native_lock = threading.Lock()
_verified_model_signature = None
CANCEL_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


def phone_file(model_id):
    """The pinned file of a listed model this engine can run, or None."""
    from myai.local_models import BY_ID, PHONE_ENGINE

    model = BY_ID.get(model_id) if isinstance(model_id, str) else None
    if model is None or model.phone is None or model.phone.engine > PHONE_ENGINE:
        return None
    return model.phone


def phone_models():
    from myai.local_models import CATALOG

    return [model.id for model in CATALOG if phone_file(model.id) is not None]


def model_path(model_id=DEFAULT_MODEL) -> Path | None:
    """Return the configured destination of one listed model, whether installed or not."""
    file = phone_file(model_id)
    if os.environ.get('MYAI_RUNTIME') != 'android' or file is None:
        return None
    directory = os.environ.get('MYAI_ANDROID_MODEL_DIR')
    if not directory:
        return None
    try:
        root = Path(directory)
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            return None
        return root / file.filename
    except (OSError, ValueError):
        return None


def _installed_file(model_id=DEFAULT_MODEL):
    path, file = model_path(model_id), phone_file(model_id)
    if path is None:
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != file.size:
            return None
    except OSError:
        return None
    return path


def _speed_path():
    directory = os.environ.get('MYAI_ANDROID_MODEL_DIR')
    if os.environ.get('MYAI_RUNTIME') != 'android' or not directory:
        return None
    root = Path(directory)
    return None if root.is_symlink() or not root.is_dir() else root / SPEED_FILE


def _read_speeds(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8')) if path.is_file() and not path.is_symlink() else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        key: [float(item) for item in items[-_SPEED_KEEP:] if type(item) in (int, float) and 0 < item < 3600]
        for key, items in value.items()
        if phone_file(key) is not None and isinstance(items, list)
    }


def record_speed(model_id, seconds):
    """Remember one finished answer's duration; a broken file only loses the measurements."""
    path = _speed_path()
    if path is None or phone_file(model_id) is None or not 0 < seconds < 3600:
        return
    with _speed_lock:
        speeds = _read_speeds(path)
        speeds[model_id] = [*speeds.get(model_id, []), max(0.1, round(seconds, 1))][-_SPEED_KEEP:]
        part = path.with_name(SPEED_FILE + '.part')
        try:
            part.write_text(json.dumps(speeds), encoding='utf-8')
            os.replace(part, path)
        except OSError:
            part.unlink(missing_ok=True)


def measured_seconds():
    """{model id: typical seconds per answer} from the answers measured on this phone."""
    path = _speed_path()
    if path is None:
        return {}
    with _speed_lock:
        speeds = _read_speeds(path)
    return {key: statistics.median(items) for key, items in speeds.items() if items}


def _native_library_path():
    if os.environ.get('MYAI_RUNTIME') != 'android':
        return None
    value = os.environ.get('MYAI_ANDROID_LLAMA_LIB')
    if not value:
        return None
    path = Path(value)
    try:
        return path if path.is_file() and not path.is_symlink() else None
    except OSError:
        return None


def _preferences():
    # Import lazily: this module is also imported by desktop code paths.
    from myai.api import prefs_routes

    return prefs_routes


def _enabled(owner):
    if not isinstance(owner, str) or not owner:
        return False
    try:
        return _preferences()._load_for_user(owner).get(MODEL_PREFERENCE) is True
    except (OSError, ValueError, TypeError):
        return False


def chosen(owner):
    """The model this profile picked; the default if none or no longer runnable."""
    if not isinstance(owner, str) or not owner:
        return DEFAULT_MODEL
    try:
        value = _preferences()._load_for_user(owner).get(MODEL_CHOICE)
    except (OSError, ValueError, TypeError):
        value = None
    return value if phone_file(value) is not None else DEFAULT_MODEL


def chosen_by_anyone(*, besides=None):
    """Models picked by any profile (other than `besides`); model files are shared on the device."""
    try:
        users = _preferences()._load(strict=True).get('_users')
    except (OSError, ValueError, TypeError):
        return set(phone_models())  # unreadable settings: protect everything
    if not isinstance(users, dict):
        return {DEFAULT_MODEL}
    picked = set()
    for user, values in users.items():
        if isinstance(values, dict) and user != besides:
            value = values.get(MODEL_CHOICE)
            picked.add(value if phone_file(value) is not None else DEFAULT_MODEL)
    return picked


def status(owner) -> dict:
    model_id = chosen(owner)
    file = phone_file(model_id)
    enabled = _enabled(owner)
    library = _native_library_path()
    return {
        'available': library is not None and model_path(model_id) is not None,
        'installed': _installed_file(model_id) is not None,
        'enabled': enabled,
        'model': file.filename,
        'model_id': model_id,
        'size_bytes': file.size,
        'installed_models': [item for item in phone_models() if _installed_file(item) is not None],
    }


def set_enabled(owner, enabled: bool, model_id=None) -> None:
    if not isinstance(owner, str) or not owner or type(enabled) is not bool:
        raise HTTPException(422, 'Ungültige lokale Modellauswahl.')
    if model_id is not None and phone_file(model_id) is None:
        raise HTTPException(422, 'Dieses Modell läuft hier nicht.')
    wanted = model_id or chosen(owner)
    if enabled:
        if _native_library_path() is None or _installed_file(wanted) is None:
            raise HTTPException(409, 'Das lokale Android-Modell ist nicht vollständig installiert.')
    values = {MODEL_PREFERENCE: enabled, **({MODEL_CHOICE: model_id} if model_id else {})}
    try:
        prefs = _preferences()
        prefs._update_for_user(owner, lambda current: current.update(values), inherit_legacy=False)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, 'Die lokale Modellauswahl konnte nicht gespeichert werden.') from None


def record(owner) -> dict | None:
    """Return a current owner-bound model record, or None when not opted in."""
    state = status(owner)
    if not state['enabled'] or not state['available'] or not state['installed']:
        return None
    file = phone_file(state['model_id'])
    return {
        'kind': 'android-llama',
        'model': file.filename,
        'model_id': state['model_id'],
        'context_length': CONTEXT_LENGTH,
        'owner': owner,
        'model_sha256': file.sha256,
        'model_size_bytes': file.size,
    }


def _validate_record(owner, value):
    current = record(owner)
    if current is None:
        raise HTTPException(409, 'Das lokale Android-Modell ist nicht aktiviert oder verfügbar.')
    # Changing the model in between invalidates a running answer's record.
    if not isinstance(value, dict) or value != current:
        raise HTTPException(409, 'Das lokale Modell ist für dieses Profil nicht freigegeben.')


def _normalize_messages(messages):
    if not isinstance(messages, (list, tuple)) or not messages or len(messages) > MAX_MESSAGES:
        raise HTTPException(422, 'Der lokale Modellkontext ist ungültig oder zu groß.')
    roles, texts, total = [], [], 0
    for message in messages:
        if not isinstance(message, dict):
            raise HTTPException(422, 'Der lokale Modellkontext ist ungültig.')
        role, content = message.get('role'), message.get('content', message.get('text'))
        if role not in ('system', 'user', 'assistant') or not isinstance(content, str) or '\x00' in content:
            raise HTTPException(422, 'Der lokale Modellkontext ist ungültig.')
        try:
            data = content.encode('utf-8', errors='strict')
        except UnicodeError:
            raise HTTPException(422, 'Der lokale Modellkontext enthält ungültigen Text.') from None
        if len(data) > MAX_MESSAGE_BYTES:
            raise HTTPException(413, 'Der lokale Modellkontext ist zu groß.')
        total += len(data)
        if total > MAX_PROMPT_BYTES:
            raise HTTPException(413, 'Der lokale Modellkontext ist zu groß.')
        roles.append(role.encode('ascii'))
        texts.append(data)
    return roles, texts


def _load_library(path):
    library = ctypes.CDLL(str(path))
    library.myai_llama_open.argtypes = (
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        CANCEL_CALLBACK,
        ctypes.c_void_p,
    )
    library.myai_llama_open.restype = ctypes.c_void_p
    library.myai_llama_close.argtypes = (ctypes.c_void_p,)
    library.myai_llama_close.restype = None
    library.myai_llama_answer.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_char_p),
        ctypes.POINTER(ctypes.c_char_p),
        ctypes.c_int,
        ctypes.c_int,
        CANCEL_CALLBACK,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_char),
        ctypes.c_int,
    )
    library.myai_llama_answer.restype = ctypes.c_int
    return library


def _hash_model(path, file, cancel):
    global _verified_model_signature
    digest = hashlib.sha256()
    try:
        if path.is_symlink():
            raise ValueError
        current = path.stat()
        signature = (
            file.sha256,
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
            current.st_ctime_ns,
        )
        if current.st_size != file.size:
            raise ValueError
        if signature == _verified_model_signature:
            return
        with path.open('rb') as source:
            before = os.fstat(source.fileno())
            opened_signature = (
                file.sha256,
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            )
            if opened_signature != signature:
                raise ValueError
            while True:
                if cancel.is_set():
                    raise HTTPException(499, 'Lokale Modellantwort abgebrochen.')
                block = source.read(4 * 1024 * 1024)
                if not block:
                    break
                digest.update(block)
            after = os.fstat(source.fileno())
        if (
            before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_dev != after.st_dev
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or after.st_size != file.size
            or path.is_symlink()
            or digest.hexdigest() != file.sha256
        ):
            raise ValueError
        final = path.stat()
        final_signature = (
            file.sha256,
            final.st_dev,
            final.st_ino,
            final.st_size,
            final.st_mtime_ns,
            final.st_ctime_ns,
        )
        if final_signature != signature:
            raise ValueError
        _verified_model_signature = signature
    except HTTPException:
        raise
    except (OSError, ValueError):
        raise HTTPException(409, 'Die lokale Modelldatei ist beschädigt oder wurde verändert.') from None


def _infer(owner, roles, texts, max_tokens, cancel, on_text=None):
    started = time.monotonic()
    worker = threading.get_ident()
    output = None
    shown = [0]

    def check(_userdata):
        # The engine asks before every token; the text so far is complete in the buffer then.
        # Reading it here streams the answer without changing the native engine.
        if on_text is not None and output is not None and threading.get_ident() == worker:
            try:
                raw = output.value
                if len(raw) != shown[0]:
                    shown[0] = len(raw)
                    on_text(raw.decode('utf-8', errors='ignore'))
            except Exception:  # noqa: BLE001  showing early must never break the answer
                pass
        return int(cancel.is_set())

    with _native_lock:
        if cancel.is_set():
            raise HTTPException(499, 'Lokale Modellantwort abgebrochen.')
        current = record(owner)
        if current is None:
            raise HTTPException(409, 'Das lokale Android-Modell ist nicht aktiviert oder verfügbar.')
        path, library_path = _installed_file(current['model_id']), _native_library_path()
        if path is None or library_path is None:
            raise HTTPException(503, 'Das lokale Android-Modell ist nicht verfügbar.')
        _hash_model(path, phone_file(current['model_id']), cancel)
        callback = CANCEL_CALLBACK(check)
        try:
            library = _load_library(library_path)
            model = library.myai_llama_open(os.fsencode(path), CONTEXT_LENGTH, 4, callback, None)
        except Exception:
            raise HTTPException(503, 'Die lokale Android-Modelllaufzeit konnte nicht gestartet werden.') from None
        if not model:
            if cancel.is_set():
                raise HTTPException(499, 'Lokale Modellantwort abgebrochen.')
            raise HTTPException(503, 'Die lokale Android-Modelllaufzeit konnte nicht gestartet werden.')
        try:
            role_array = (ctypes.c_char_p * len(roles))(*roles)
            text_array = (ctypes.c_char_p * len(texts))(*texts)
            capacity = max_tokens * _OUTPUT_BYTES_PER_TOKEN + 1
            output = ctypes.create_string_buffer(capacity)
            try:
                result = library.myai_llama_answer(
                    model,
                    role_array,
                    text_array,
                    len(roles),
                    max_tokens,
                    callback,
                    None,
                    output,
                    capacity,
                )
            except Exception:
                raise HTTPException(503, 'Die lokale Modellantwort ist fehlgeschlagen.') from None
            if result == -2 or cancel.is_set():
                raise HTTPException(499, 'Lokale Modellantwort abgebrochen.')
            if result == -3:
                raise HTTPException(413, 'Der Gesprächskontext überschreitet das lokale Modellfenster.')
            if result == -4 or result > capacity - 1:
                raise HTTPException(503, 'Die lokale Modellantwort überschreitet die erlaubte Größe.')
            if result < 0:
                raise HTTPException(503, 'Die lokale Modellantwort ist fehlgeschlagen.')
            try:
                answer = output.raw[:result].decode('utf-8', errors='strict')
            except UnicodeError:
                raise HTTPException(503, 'Die lokale Modellantwort enthält ungültigen Text.') from None
            if not answer.strip() or '\x00' in answer:
                raise HTTPException(503, 'Das lokale Modell hat keine Antwort erzeugt.')
            record_speed(current['model_id'], time.monotonic() - started)
            return answer
        finally:
            try:
                library.myai_llama_close(model)
            except Exception:
                pass


async def answer(owner, model_record, messages, *, max_tokens, cancel=None, on_text=None) -> str:
    """Run one bounded answer; an optional threading.Event propagates cancellation.

    on_text, if given, gets the whole text so far after each token, from the engine's thread.
    """
    _validate_record(owner, model_record)
    if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_OUTPUT_TOKENS:
        raise HTTPException(422, 'Die gewünschte lokale Antwortlänge ist ungültig.')
    roles, texts = _normalize_messages(messages)
    cancellation = cancel if cancel is not None else threading.Event()
    if not callable(getattr(cancellation, 'is_set', None)) or not callable(getattr(cancellation, 'set', None)):
        raise HTTPException(422, 'Ungültiger Abbruchstatus.')
    if on_text is not None and not callable(on_text):
        raise HTTPException(422, 'Ungültige Rückmeldung für die Antwort.')
    worker = asyncio.create_task(asyncio.to_thread(_infer, owner, roles, texts, max_tokens, cancellation, on_text))
    try:
        result = await asyncio.shield(worker)
        _validate_record(owner, model_record)
        return result
    except asyncio.CancelledError:
        cancellation.set()
        try:
            await asyncio.shield(worker)
        except (asyncio.CancelledError, Exception):
            pass
        raise
