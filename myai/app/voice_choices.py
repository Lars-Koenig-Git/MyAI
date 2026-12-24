"""Weitere Stimmen: Thorsten stays the default voice.

Other public Piper voices from ``docs/voice-choices.json`` are loaded on this
device only after the person picks one, with progress, pinned sizes and
SHA-256, into their own folder next to (never inside) the checked Piper files.
Every start of a voice checks its files again; a voice that is missing or
changed is not used. The choice is stored per owner: one German voice, one
English voice for English answers, and optionally one per own personality (P1).
"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
import shutil

from myai.app.configuration import ROOT, desktop_install_root

CATALOG = ROOT / 'docs/voice-choices.json'
DEFAULT = 'thorsten'
LANGUAGES = ('de', 'en')
PREFERENCE = 'myai_voice_choice'
SAMPLES = {
    'de': 'Hallo, so klinge ich. Soll ich den Termin beim Zahnarzt am Freitag um zehn Uhr eintragen?',
    'en': 'Hello, this is how I sound. Shall I add the dentist appointment on Friday at ten?',
}
FAILED = 'Die Stimme konnte nicht vollständig und geprüft geladen werden. Bitte später noch einmal versuchen.'


def _root():
    install = desktop_install_root()
    return install / 'voice-choices' if install is not None else ROOT / 'runtime-assets/voice-choices'


VOICE_ROOT = _root()
# Keep this much space free beyond the voice itself (review 3.12.).
RESERVE = 256 * 1024 * 1024
_verified = {}
_job = None
_tidied = False


@lru_cache(maxsize=1)
def catalog():
    return json.loads(CATALOG.read_text(encoding='utf-8'))['voices']


def voice(voice_id):
    return next((item for item in catalog() if item['id'] == voice_id), None)


def downloadable():
    return tuple(item['id'] for item in catalog() if not item.get('builtin'))


def available():
    """Loading more voices is a desktop feature for now; the phone keeps Thorsten."""
    return os.environ.get('MYAI_RUNTIME') != 'android'


def directory(voice_id):
    return VOICE_ROOT / voice_id


def model_file(voice_id):
    entry = voice(voice_id)
    if entry is None or entry.get('builtin'):
        return None
    return directory(voice_id) / next(row['path'] for row in entry['files'] if row['path'].endswith('.onnx'))


def installed(voice_id):
    """Quick check by name and size; `verify` compares the content before a voice starts."""
    entry = voice(voice_id)
    if entry is None:
        return False
    if entry.get('builtin'):
        return True
    folder = directory(voice_id)
    try:
        if folder.is_symlink() or not folder.is_dir():
            return False
        names = {path.name for path in folder.iterdir()}
        if names != {row['path'] for row in entry['files']}:
            return False
        return all(
            not (folder / row['path']).is_symlink() and (folder / row['path']).stat().st_size == row['bytes']
            for row in entry['files']
        )
    except OSError:
        return False


def verify(voice_id):
    """Raise PermissionError unless exactly the pinned files of this voice are there."""
    entry = voice(voice_id)
    if entry is None or entry.get('builtin'):
        raise PermissionError('Unbekannte Stimme')
    folder = directory(voice_id)
    if folder.is_symlink() or VOICE_ROOT.resolve() != VOICE_ROOT or folder.resolve() != folder:
        raise PermissionError('Der Stimmenordner ist verlinkt')
    if not installed(voice_id):
        raise PermissionError('Die Stimme ist nicht vollständig geladen')
    for row in entry['files']:
        path = folder / row['path']
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino, row['sha256'])
        if _verified.get(path) == key:
            continue
        with path.open('rb') as binary:
            if hashlib.file_digest(binary, 'sha256').hexdigest() != row['sha256']:
                raise PermissionError('Die Stimme stimmt nicht mit dem geprüften Stand überein')
        _verified[path] = key


def usable(voice_id):
    """The voice to speak with: the chosen one if loaded and unchanged, else Thorsten."""
    if not isinstance(voice_id, str) or voice_id == DEFAULT or voice(voice_id) is None or not available():
        return DEFAULT
    try:
        verify(voice_id)
    except (OSError, PermissionError):
        return DEFAULT
    return voice_id


# Choice ------------------------------------------------------------------------


def _clean_id(value, language):
    entry = voice(value) if isinstance(value, str) else None
    return value if entry is not None and entry['language'] == language else None


def choice(owner):
    from myai.assistant import _owner_preferences

    raw = _owner_preferences(owner).get(PREFERENCE)
    raw = raw if isinstance(raw, dict) else {}
    personas = raw.get('personas') if isinstance(raw.get('personas'), dict) else {}
    return {
        'de': _clean_id(raw.get('de'), 'de') or DEFAULT,
        'en': _clean_id(raw.get('en'), 'en'),
        'personas': {key: value for key, value in personas.items() if isinstance(key, str) and _clean_id(value, 'de')},
    }


def save_choice(owner, body):
    """{"language": "de"|"en", "voice": id} or {"persona": "user-…", "voice": id or ""}."""
    import re

    from myai.assistant import _lock
    from myai.api.prefs_routes import _update_for_user

    if not isinstance(body, dict) or set(body) not in ({'language', 'voice'}, {'persona', 'voice'}):
        raise ValueError('Bitte eine Stimme wählen.')
    selected = body['voice']
    if 'persona' in body:
        persona = body['persona']
        if not isinstance(persona, str) or not re.fullmatch(r'user-[A-Za-z0-9_-]{1,80}', persona):
            raise ValueError('Unbekannte Persönlichkeit.')
        if selected != '' and _clean_id(selected, 'de') is None:
            raise ValueError('Diese Stimme passt nicht.')
    else:
        language = body['language']
        if language not in LANGUAGES or _clean_id(selected, language) is None:
            raise ValueError('Diese Stimme passt nicht.')

    def update(prefs):
        stored = prefs.get(PREFERENCE)
        stored = dict(stored) if isinstance(stored, dict) else {}
        if 'persona' in body:
            personas = dict(stored.get('personas')) if isinstance(stored.get('personas'), dict) else {}
            if selected:
                personas[body['persona']] = selected
            else:
                personas.pop(body['persona'], None)
            stored['personas'] = personas
        else:
            stored[body['language']] = selected
        prefs[PREFERENCE] = stored

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
    return choice(owner)


# Download ----------------------------------------------------------------------


@dataclass
class Download:
    owner: str
    voice_id: str
    total: int
    task: asyncio.Task | None = None
    state: str = 'downloading'
    received: int = 0
    error: str | None = None


def _root_unlinked():
    return not VOICE_ROOT.is_symlink() and VOICE_ROOT.resolve() == VOICE_ROOT


def tidy():
    """Remove partial downloads an earlier run left behind (never while one is running)."""
    global _tidied
    _tidied = True
    if (_job is not None and _job.task is not None and not _job.task.done()) or not VOICE_ROOT.is_dir():
        return
    if not _root_unlinked():
        return
    for leftover in VOICE_ROOT.glob('.*.part'):
        if leftover.is_dir() and not leftover.is_symlink():
            shutil.rmtree(leftover, ignore_errors=True)


def checked(voice_id):
    """verify() as a yes/no; call it off the event loop (hashing reads the whole voice)."""
    try:
        verify(voice_id)
    except (OSError, PermissionError):
        return False
    return True


def chosen_elsewhere(owner, voice_id):
    """Whether another person, or one of this person's personalities, speaks with this voice."""
    from myai.api.prefs_routes import _load

    users = _load().get('_users')
    for name, prefs in users.items() if isinstance(users, dict) else []:
        stored = prefs.get(PREFERENCE) if isinstance(prefs, dict) else None
        if not isinstance(stored, dict):
            continue
        personas = stored.get('personas') if isinstance(stored.get('personas'), dict) else {}
        used = set(personas.values()) | ({stored.get('de'), stored.get('en')} if name != owner else set())
        if voice_id in used:
            return True
    return False


def status(owner):
    if not _tidied:
        tidy()
    rows = []
    for entry in catalog():
        rows.append(
            {
                'id': entry['id'],
                'name': entry['name'],
                'language': entry['language'],
                'description': entry['description'],
                'builtin': bool(entry.get('builtin')),
                'license': entry.get('license', ''),
                'bytes': sum(row['bytes'] for row in entry.get('files', [])),
                'installed': installed(entry['id']) and (entry.get('builtin') or available()),
            }
        )
    if _job is not None and _job.owner == owner:
        download = {
            'voice_id': _job.voice_id,
            'state': _job.state,
            'received_bytes': _job.received,
            'total_bytes': _job.total,
            'error': _job.error,
        }
    elif _job is not None and _job.task is not None and not _job.task.done():
        download = {'state': 'busy'}
    else:
        download = {'state': 'idle'}
    return {'available': available(), 'voices': rows, 'choice': choice(owner), 'download': download}


async def _receive(client, job, out, row):
    from myai.app.android_model_install import _redirect
    from myai.app.network import network_access

    url = row['url']
    digest = hashlib.sha256()
    received = 0
    for _ in range(4):
        with network_access(url, public_only=True):
            async with client.stream('GET', url, headers={'Accept-Encoding': 'identity'}) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    url = _redirect(url, response.headers.get('location'))
                    continue
                response.raise_for_status()
                if (
                    response.status_code != 200
                    or response.headers.get('content-encoding', 'identity') != 'identity'
                    or response.headers.get('content-length', str(row['bytes'])) != str(row['bytes'])
                ):
                    raise ValueError('Unexpected voice response')
                async for chunk in response.aiter_raw(chunk_size=1024 * 1024):
                    received += len(chunk)
                    job.received += len(chunk)
                    if received > row['bytes']:
                        raise ValueError('Unexpected voice response length')
                    digest.update(chunk)
                    out.write(chunk)
                if received != row['bytes'] or digest.hexdigest() != row['sha256']:
                    raise ValueError('Voice checksum failed')
                return
    raise ValueError('Too many voice redirects')


async def _download(job, entry):
    import httpx

    partial = VOICE_ROOT / f'.{entry["id"]}.part'
    target = directory(entry['id'])
    try:
        VOICE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        if VOICE_ROOT.resolve() != VOICE_ROOT or target.is_symlink():
            raise ValueError('Linked voice folder')
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(mode=0o700)
        if shutil.disk_usage(VOICE_ROOT).free < job.total + RESERVE:
            job.state = 'failed'
            job.error = 'Für diese Stimme ist auf diesem Gerät zu wenig Speicher frei.'
            return
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client:
            for row in entry['files']:
                with (partial / row['path']).open('xb') as out:
                    await _receive(client, job, out, row)
                    out.flush()
                    os.fsync(out.fileno())
        if target.exists():
            shutil.rmtree(target)  # an incomplete or changed earlier copy of the same voice
        partial.replace(target)
        verify(entry['id'])
        job.state = 'installed'
    except asyncio.CancelledError:
        job.state = 'cancelled'
        raise
    except (ValueError, OSError, PermissionError, httpx.HTTPError):
        job.state = 'failed'
        job.error = FAILED
    finally:
        with suppress(OSError):
            shutil.rmtree(partial, ignore_errors=True)


async def start(owner, voice_id):
    """Start loading one listed voice; one download per device at a time."""
    global _job
    entry = voice(voice_id)
    if entry is None or entry.get('builtin') or not available():
        raise LookupError('Diese Stimme gibt es hier nicht.')
    if _job is not None and _job.task is not None and not _job.task.done():
        if _job.owner != owner:
            raise RuntimeError('Auf diesem Gerät wird gerade eine Stimme geladen.')
        return status(owner)
    if installed(voice_id) and await asyncio.to_thread(checked, voice_id):
        return status(owner)
    # Another request may have started a download while the check ran (review 3.12.).
    if _job is not None and _job.task is not None and not _job.task.done():
        if _job.owner != owner:
            raise RuntimeError('Auf diesem Gerät wird gerade eine Stimme geladen.')
        return status(owner)
    tidy()
    _job = Download(owner, voice_id, sum(row['bytes'] for row in entry['files']))
    _job.task = asyncio.create_task(_download(_job, entry))
    return status(owner)


def cancel(owner):
    if _job is not None and _job.owner == owner and _job.task is not None and not _job.task.done():
        _job.task.cancel()
    return status(owner)


async def remove(owner, voice_id):
    """Free the space of a loaded voice; Thorsten stays."""
    entry = voice(voice_id)
    if entry is None or entry.get('builtin'):
        raise LookupError('Diese Stimme gibt es hier nicht.')
    if _job is not None and _job.voice_id == voice_id and _job.task is not None and not _job.task.done():
        raise RuntimeError('Diese Stimme wird gerade geladen.')
    if chosen_elsewhere(owner, voice_id):
        raise RuntimeError(
            f'{entry["name"]} spricht noch für eine Persönlichkeit oder eine andere Person auf diesem Gerät. '
            'Bitte dort zuerst eine andere Stimme wählen.'
        )
    folder = directory(voice_id)
    if not _root_unlinked() or folder.is_symlink():
        raise RuntimeError('Der Stimmenordner ist verlinkt.')
    from myai.app.piper_live import close_voice

    close_voice(voice_id)
    await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
    _verified.clear()
    return status(owner)


async def shutdown():
    if _job is not None and _job.task is not None and not _job.task.done():
        _job.task.cancel()
        with suppress(asyncio.CancelledError):
            await _job.task
