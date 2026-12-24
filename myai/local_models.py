"""Local models: a checked list and whether each one fits this device (L1).

Like Odysseus, choose a local model in the app and see which
ones run here. Kept lean on purpose: a short list MyAI has checked, each
with the exact file (size and SHA-256) for the phone's built-in engine and
the Ollama name for the PC. No free model search.

The fit is an estimate from the file size, a small working reserve per
billion parameters and the memory of this device (graphics memory only for
NVIDIA, which reports it). Local models are good for mail and text; for
longer tasks with tools the cloud models stay better, and the list says so.
"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from myai.assistant import _owner

router = APIRouter(prefix='/api/myai/assistant/local-models', tags=['myai-local-models'])

# llama.cpp build of the phone's built-in engine (platforms/android/local_llama).
PHONE_ENGINE = 11556
GB = 1000**3
_KV_PER_BILLION = 0.08 * GB  # working memory for a 4k context, roughly
_PHONE_RESERVE = 3.5 * GB  # Android, MyAI itself and speech keep this
_PC_RESERVE = 4 * GB
# Without a measurement on this phone: seconds per answer per GB of model file, from the S21
# (3.12.: Qwen3 1.7B, 1,8 GB, 43–85 s per answer). A phone answer up to this long is „flott“.
_PHONE_SECONDS_PER_GB = 33
_PHONE_QUICK = 20


@dataclass(frozen=True)
class PhoneFile:
    repository: str
    revision: str
    filename: str
    size: int
    sha256: str
    engine: int = PHONE_ENGINE  # lowest llama.cpp build that runs it correctly


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    billions: float
    good_for: str
    license: str
    phone: PhoneFile | None = None
    ollama: str | None = None
    ollama_size: int = 0
    note: str = ''

    @property
    def size(self):
        return self.phone.size if self.phone else self.ollama_size


_BONSAI_NOTE = 'Besonders klein gepackt, braucht dadurch wenig Speicher.'

CATALOG = (
    Model(
        'qwen2.5-1.5b',
        'Qwen2.5 1.5B',
        1.5,
        'Mailentwürfe und kurze Zusammenfassungen',
        'Apache-2.0',
        PhoneFile(
            'Qwen/Qwen2.5-1.5B-Instruct-GGUF',
            '91cad51170dc346986eccefdc2dd33a9da36ead9',
            'qwen2.5-1.5b-instruct-q4_k_m.gguf',
            1117320736,
            '6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e',
        ),
        'qwen2.5:1.5b',
        986 * 1000**2,
    ),
    Model(
        'qwen3-1.7b',
        'Qwen3 1.7B',
        1.7,
        'Einfache Fragen und kurze Texte',
        'Apache-2.0',
        PhoneFile(
            'Qwen/Qwen3-1.7B-GGUF',
            '90862c4b9d2787eaed51d12237eafdfe7c5f6077',
            'Qwen3-1.7B-Q8_0.gguf',
            1834426016,
            '061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a',
        ),
        'qwen3:1.7b',
        1400 * 1000**2,
    ),
    Model(
        'qwen3-4b',
        'Qwen3 4B',
        4.0,
        'Guter Allrounder: Mails, Zusammenfassungen, Fragen zu Texten',
        'Apache-2.0',
        PhoneFile(
            'Qwen/Qwen3-4B-GGUF',
            'bc640142c66e1fdd12af0bd68f40445458f3869b',
            'Qwen3-4B-Q4_K_M.gguf',
            2497280256,
            '7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5',
        ),
        'qwen3:4b',
        2600 * 1000**2,
    ),
    Model(
        'qwen3-8b',
        'Qwen3 8B',
        8.0,
        'Deutlich besser bei längeren Texten; am PC',
        'Apache-2.0',
        None,
        'qwen3:8b',
        5200 * 1000**2,
    ),
    Model(
        'qwen3-14b',
        'Qwen3 14B',
        14.0,
        'Am besten lokal, braucht eine starke Grafikkarte',
        'Apache-2.0',
        None,
        'qwen3:14b',
        9300 * 1000**2,
    ),
    Model(
        'bonsai-4b',
        'Ternary Bonsai 4B',
        4.0,
        'Klein; Mails und kurze Texte',
        'Apache-2.0',
        PhoneFile(
            'prism-ml/Ternary-Bonsai-4B-gguf',
            'a3eb42bafe873f9686bc97486c43b72ef7d75ec8',
            'Ternary-Bonsai-4B-Q2_0.gguf',
            1074969344,
            '4e0bf8b737b0431552f8c2c97695ab7c0cb214c94bcdeb4f5f267e67ddf28b8b',
            engine=11556,
        ),
        'hf.co/prism-ml/Ternary-Bonsai-4B-gguf:Q2_0',
        1074969344,
        _BONSAI_NOTE,
    ),
    Model(
        'bonsai-8b',
        'Ternary Bonsai 8B',
        8.0,
        'Mehr Qualität bei kleiner Größe',
        'Apache-2.0',
        PhoneFile(
            'prism-ml/Ternary-Bonsai-8B-gguf',
            'c2aefbeb4b24469cd11579c3384b990404c17a30',
            'Ternary-Bonsai-8B-Q2_0.gguf',
            2182184672,
            '3c8d70470a5d97e5a2b9410ddd899cb740116591462626c60cb2fead6448f60b',
            engine=11556,
        ),
        'hf.co/prism-ml/Ternary-Bonsai-8B-gguf:Q2_0',
        2182184672,
        _BONSAI_NOTE,
    ),
    Model(
        'bonsai-2.5-27b',
        'Ternary Bonsai 2.5 27B',
        27.0,
        'Großes Modell in 7,7 GB; am PC mit viel Speicher',
        'Apache-2.0',
        None,
        'hf.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0',
        7673194848,
        _BONSAI_NOTE,
    ),
)
BY_ID = {model.id: model for model in CATALOG}


def _meminfo():
    values = {}
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, _, rest = line.partition(':')
            if key in ('MemTotal', 'MemAvailable'):
                values[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None, None
    return values.get('MemTotal'), values.get('MemAvailable')


def _windows_memory():
    class Status(ctypes.Structure):
        _fields_ = [
            ('length', ctypes.c_ulong),
            ('load', ctypes.c_ulong),
            ('total', ctypes.c_ulonglong),
            ('available', ctypes.c_ulonglong),
            ('page_total', ctypes.c_ulonglong),
            ('page_available', ctypes.c_ulonglong),
            ('virtual_total', ctypes.c_ulonglong),
            ('virtual_available', ctypes.c_ulonglong),
            ('extended', ctypes.c_ulonglong),
        ]

    status = Status()
    status.length = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
        return None, None
    return status.total, status.available


def _nvidia_places():
    """Where the driver puts nvidia-smi; MyAI's own PATH is shortened and misses them."""
    system = os.environ.get('SystemRoot') or os.environ.get('SYSTEMROOT') or r'C:\Windows'
    if os.name == 'nt':
        return (os.path.join(system, 'System32', 'nvidia-smi.exe'),)
    # WSL brings the Windows driver's tools to /usr/lib/wsl/lib.
    return ('/usr/lib/wsl/lib/nvidia-smi', '/usr/bin/nvidia-smi')


def _nvidia():
    """(name, bytes) of the largest NVIDIA graphics card, if nvidia-smi exists."""
    # Search only PATH and the driver's fixed places, never the current folder.
    program = shutil.which('nvidia-smi', path=os.environ.get('PATH', '')) or next(
        (place for place in _nvidia_places() if os.path.isfile(place) and os.access(place, os.X_OK)), None
    )
    if program and not os.path.isabs(program):
        return None, None
    if not program:
        return None, None
    try:
        output = subprocess.run(
            [program, '--query-gpu=name,memory.total', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
            # No console window flashing up on Windows.
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None, None
    best = (None, None)
    for line in output.splitlines()[:8]:
        match = re.fullmatch(r'\s*([^,]{1,80}),\s*(\d{1,7})\s*', line)
        if match and (best[1] is None or int(match[2]) * 1024**2 > best[1]):
            best = (match[1].strip(), int(match[2]) * 1024**2)
    return best


_device_cache = (0.0, None)


def device():
    """This device's memory; cached briefly, the list is opened rarely."""
    global _device_cache
    stamp, cached = _device_cache
    if cached is not None and time.monotonic() - stamp < 60:
        return cached
    phone = os.environ.get('MYAI_RUNTIME') == 'android'
    total, available = _windows_memory() if os.name == 'nt' else _meminfo()
    gpu_name, gpu_bytes = (None, None) if phone else _nvidia()
    cached = {
        'platform': 'android' if phone else 'desktop',
        'memory_bytes': total,
        'available_bytes': available,
        'gpu_name': gpu_name,
        'gpu_bytes': gpu_bytes,
    }
    _device_cache = (time.monotonic(), cached)
    return cached


def _gb(value):
    return f'{value / GB:.1f}'.replace('.', ',')


def _duration(seconds):
    if seconds < 45:
        return f'etwa {max(5, round(seconds / 5) * 5)} Sekunden'
    if seconds < 90:
        return 'etwa 1 Minute'
    return f'etwa {round(seconds / 60)} Minuten'


def phone_speed(model, info):
    """(seconds per answer, measured?) on this phone: measured answers first, else an estimate."""
    measured = (info.get('measured') or {}).get(model.id)
    if measured:
        return measured, True
    return model.phone.size / GB * _PHONE_SECONDS_PER_GB, False


def fit(model, info):
    """('good' | 'slow' | 'too_big' | 'later' | 'missing', text) for this model here."""
    phone = info['platform'] == 'android'
    if phone and model.phone is None:
        return 'missing', 'Nur am PC verfügbar.'
    if not phone and model.ollama is None:
        return 'missing', 'Nur auf dem Handy verfügbar.'
    need = model.size * 1.1 + model.billions * _KV_PER_BILLION
    total = info['memory_bytes']
    if not total:
        return 'slow', 'Speicher dieses Geräts unbekannt; Größe prüfen.'
    if phone:
        budget = total - _PHONE_RESERVE
        if need > budget:
            return 'too_big', f'Zu groß für dieses Handy: braucht etwa {_gb(need)} GB, frei sind etwa {_gb(budget)} GB.'
        if model.phone.engine > PHONE_ENGINE:
            return 'later', 'Passt, braucht aber die neue Laufzeit, die mit einem der nächsten App-Updates kommt.'
        seconds, measured = phone_speed(model, info)
        how_long = f'{_duration(seconds)} je Antwort ({"gemessen" if measured else "geschätzt"})'
        if need <= budget * 0.6 and model.billions <= 4.5 and seconds <= _PHONE_QUICK:
            return 'good', f'Passt gut zu diesem Handy: {how_long}.'
        return 'slow', f'Langsam auf diesem Handy: {how_long}.'
    gpu = info['gpu_bytes']
    if gpu and need <= gpu * 0.9:
        return 'good', f'Passt gut in die Grafikkarte ({info["gpu_name"]}).'
    if need > total - _PC_RESERVE:
        return 'too_big', f'Zu groß für diesen PC: braucht etwa {_gb(need)} GB Arbeitsspeicher.'
    if model.billions <= 4.5:
        return 'good', 'Passt gut zu diesem PC.'
    return 'slow', 'Läuft, aber ohne passende Grafikkarte eher langsam.'


def entry(model, info):
    rating, reason = fit(model, info)
    return {
        'id': model.id,
        'name': model.name,
        'good_for': model.good_for,
        'note': model.note,
        'license': model.license,
        'size_bytes': model.size,
        'fit': rating,
        'reason': reason,
    }


# PC: Ollama on this computer downloads and runs the models (no own engine to ship).
OLLAMA = 'http://127.0.0.1:11434'
OLLAMA_PROVIDER_URL = OLLAMA + '/api'
# L1b: without a known window the chat refused an Ollama model. MyAI sends this
# as num_ctx, so it is the model's real window; room for MyAI's tools and a reply.
OLLAMA_WINDOW = 16384
_pull = None


class Choice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = Field(min_length=1, max_length=40)


@dataclass
class Pull:
    owner: str
    model_id: str
    task: asyncio.Task | None = None
    state: str = 'downloading'
    completed: int = 0
    total: int = 0
    error: str | None = None


async def _ollama(method, path, body=None, timeout=3.0):
    from myai.app.network import network_access

    url = OLLAMA + path
    with network_access(url):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
            response = await client.request(method, url, **({'json': body} if body is not None else {}))
    return response


def _small_json(response):
    content = response.content if hasattr(response, 'content') else None
    if content is not None and len(content) > 2_000_000:
        raise ValueError('too large')
    value = response.json()
    if not isinstance(value, dict):
        raise ValueError('not an object')
    return value


async def ollama_state():
    """Running Ollama and its installed model names; None when it is not there (or not Ollama)."""
    try:
        version = _small_json(await _ollama('GET', '/api/version')).get('version')
        tags = _small_json(await _ollama('GET', '/api/tags')).get('models') or []
    except (httpx.HTTPError, OSError, ValueError, PermissionError, AttributeError):
        return None
    if not isinstance(tags, list):
        return None
    names = {item.get('name') for item in tags[:500] if isinstance(item, dict) and isinstance(item.get('name'), str)}
    # Ollama adds ':latest' to names without a tag.
    names |= {name.removesuffix(':latest') for name in names}
    return {'version': version if isinstance(version, str) else None, 'installed': names}


def _model(model_id, *, phone=False):
    model = BY_ID.get(model_id)
    if model is None or (model.phone is None if phone else model.ollama is None):
        raise HTTPException(404, 'Dieses Modell steht nicht in der Liste')
    return model


def _pull_status(owner):
    if _pull is None or _pull.owner != owner:
        return {'state': 'busy' if _pull and _pull.task and not _pull.task.done() else 'idle'}
    return {
        'model_id': _pull.model_id,
        'state': _pull.state,
        'completed_bytes': _pull.completed,
        'total_bytes': _pull.total,
        'error': _pull.error,
    }


async def _run_pull(job, tag):
    from myai.app.network import network_access

    url = OLLAMA + '/api/pull'
    done = {}
    try:
        with network_access(url):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=None) as client:
                async with client.stream('POST', url, json={'model': tag, 'stream': True}) as response:
                    response.raise_for_status()
                    async for line in _lines(response):
                        try:
                            item = json.loads(line) if line.strip() else {}
                        except ValueError:
                            continue
                        if not isinstance(item, dict):
                            continue
                        if item.get('error'):
                            raise ValueError(str(item['error'])[:300])
                        digest, total = item.get('digest'), item.get('total')
                        if isinstance(digest, str) and isinstance(total, int):
                            completed = item.get('completed') if isinstance(item.get('completed'), int) else 0
                            done[digest] = (min(completed, total), total)
                            job.completed = sum(value for value, _ in done.values())
                            job.total = sum(value for _, value in done.values())
                        if item.get('status') == 'success':
                            job.state = 'installed'
                            return
        raise ValueError('Ollama hat den Download nicht abgeschlossen.')
    except asyncio.CancelledError:
        job.state = 'cancelled'
        raise
    except (httpx.HTTPError, OSError, ValueError, PermissionError) as error:
        job.state = 'failed'
        job.error = (
            'Ollama kennt dieses Modell noch nicht. Bitte Ollama aktualisieren.'
            if 'file does not exist' in str(error) or 'unknown' in str(error).lower()
            else 'Das Modell konnte nicht geladen werden. Läuft Ollama noch?'
        )


async def _lines(response, limit=64_000):
    """NDJSON lines with a bounded buffer; an endless line is cut off, not collected."""
    buffer = b''
    async for chunk in response.aiter_bytes():
        buffer += chunk
        while b'\n' in buffer:
            line, buffer = buffer.split(b'\n', 1)
            yield line.decode('utf-8', 'replace')
        if len(buffer) > limit:
            raise ValueError('Ollama sendet unerwartete Daten.')
    if buffer:
        yield buffer.decode('utf-8', 'replace')


_starting = asyncio.Lock()


@router.post('/ollama/pull', status_code=202)
async def pull(body: Choice, owner=Depends(_owner)):
    global _pull
    model = _model(body.model)
    async with _starting:  # never two pulls at once, also from two tabs or profiles
        if _pull is not None and _pull.task is not None and not _pull.task.done():
            raise HTTPException(409, 'Es wird bereits ein Modell geladen.')
        if await ollama_state() is None:
            raise HTTPException(409, 'Ollama läuft auf diesem PC nicht. Bitte Ollama installieren und starten.')
        _pull = Pull(owner, model.id)
        _pull.task = asyncio.create_task(_run_pull(_pull, model.ollama))
    return _pull_status(owner)


@router.delete('/ollama/pull')
async def cancel_pull(owner=Depends(_owner)):
    if _pull is not None and _pull.owner == owner and _pull.task is not None and not _pull.task.done():
        _pull.task.cancel()
        with suppress(asyncio.CancelledError):
            await _pull.task
    return _pull_status(owner)


def _is_ollama(base_url):
    """This computer's Ollama, however the address was written."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(base_url or '')
        return parts.hostname in ('127.0.0.1', 'localhost', '::1') and (parts.port or 80) == 11434
    except ValueError:
        return False


def _selected_tag(owner):
    from myai.assistant import read_provider

    record = read_provider(owner, 'local')
    return record['model'] if record and _is_ollama(record['base_url']) else None


def _used_by_anyone(tag):
    """Ollama models are shared by all profiles on this PC."""
    from myai.base.database import ModelEndpoint, SessionLocal
    from myai.assistant import _endpoint_id, _models

    with SessionLocal() as db:
        for row in db.query(ModelEndpoint).all():
            if row.owner and row.id == _endpoint_id(row.owner, 'local') and _is_ollama(row.base_url):
                if tag in _models(row.pinned_models):
                    return True
    return False


class Use(Choice):
    replace: bool = False


def _default_window(owner, tag):
    """Give a listed model its window once; a window the person set stays."""
    from myai import assistant
    from myai.context_usage import target_key
    from myai.api.prefs_routes import _update_for_user

    key = target_key({'provider': 'local', 'base_url': OLLAMA_PROVIDER_URL, 'model': tag})

    def update(prefs):
        windows = prefs.get('myai_context_windows')
        windows = dict(windows) if isinstance(windows, dict) else {}
        windows.setdefault(key, OLLAMA_WINDOW)
        prefs['myai_context_windows'] = windows

    with assistant._lock:
        windows = assistant._owner_preferences(owner).get('myai_context_windows')
        if not isinstance(windows, dict) or key not in windows:
            _update_for_user(owner, update, inherit_legacy=False)


@router.post('/ollama/use')
async def use(body: Use, owner=Depends(_owner)):
    """Make a loaded model the local model of this profile, selectable in the chat."""
    from myai.assistant import _save, read_provider
    from myai.phone_model import adopt_as_main

    model = _model(body.model)
    state = await ollama_state()
    if state is None or model.ollama not in state['installed']:
        raise HTTPException(409, 'Dieses Modell ist in Ollama noch nicht geladen.')
    current = read_provider(owner, 'local')
    if current and not _is_ollama(current['base_url']) and not body.replace:
        raise HTTPException(
            409,
            {
                'code': 'replace_local_server',
                'message': f'Dein lokales Modell nutzt gerade einen anderen Server ({current["base_url"]}). '
                'Durch Ollama ersetzen?',
            },
        )
    _save(owner, {'provider': 'local', 'base_url': OLLAMA_PROVIDER_URL, 'model': model.ollama})
    _default_window(owner, model.ollama)
    # Without another working model it becomes the chat model at once.
    return {'selected': model.id, 'main': adopt_as_main(owner, 'local', model.ollama, OLLAMA_PROVIDER_URL)}


@router.delete('/ollama/models/{model_id}')
async def remove(model_id: str, owner=Depends(_owner)):
    model = _model(model_id)
    if _selected_tag(owner) == model.ollama:
        raise HTTPException(409, 'Das gewählte Modell kann nicht entfernt werden. Bitte zuerst ein anderes wählen.')
    if _used_by_anyone(model.ollama):
        raise HTTPException(409, 'Ein anderes Profil auf diesem PC nutzt dieses Modell.')
    try:
        response = await _ollama('DELETE', '/api/delete', {'model': model.ollama}, timeout=30)
    except (httpx.HTTPError, OSError, PermissionError):
        raise HTTPException(502, 'Ollama ist nicht erreichbar.') from None
    if response.status_code not in (200, 404):
        raise HTTPException(502, 'Ollama konnte das Modell nicht entfernen.')
    return {'removed': model.id}


async def _phone_state(owner):
    from myai.app import android_local_model as runtime
    from myai.app.android_model_install import _status

    state = _status(owner)
    return {
        'available': state['available'],
        'enabled': state['enabled'],
        'selected': state['model_id'],
        'installed': set(state['installed_models']),
        'download': state['download'],
        'runnable': set(runtime.phone_models()),
    }


@router.get('')
async def local_models(owner=Depends(_owner)):
    info = await asyncio.to_thread(device)
    order = {'good': 0, 'slow': 1, 'later': 2, 'too_big': 3, 'missing': 4}
    if info['platform'] == 'android':
        from myai.app import android_local_model

        info = {**info, 'measured': await asyncio.to_thread(android_local_model.measured_seconds)}
    models = sorted((entry(model, info) for model in CATALOG), key=lambda item: order[item['fit']])
    models = [item for item in models if item['fit'] != 'missing']
    if info['platform'] == 'android':
        phone = await _phone_state(owner)
        for item in models:
            item.update(installed=item['id'] in phone['installed'], selected=item['id'] == phone['selected'])
        runtime = {key: phone[key] for key in ('available', 'enabled', 'download')}
    else:
        state = await ollama_state()
        selected = _selected_tag(owner)
        for item in models:
            tag = BY_ID[item['id']].ollama
            item.update(installed=bool(state and tag in state['installed']), selected=selected == tag)
        runtime = {
            'ollama': state is not None,
            'version': state and state['version'],
            'download': _pull_status(owner),
        }
    return {
        'device': info,
        'models': models,
        'runtime': runtime,
        'hint': (
            'Modelle auf diesem Handy schreiben und antworten ohne Internet; deine Texte bleiben auf dem Gerät. '
            'Kalender, Mail und Aufgaben bedienen sie nicht, dafür sind Cloudmodelle da.'
            if info['platform'] == 'android'
            else 'Lokale Modelle sind gut für Mails und Texte. Für längere Aufgaben mit Kalender, Mail und Plänen '
            'sind Cloudmodelle zuverlässiger.'
        ),
    }


async def shutdown():
    if _pull and _pull.task and not _pull.task.done():
        _pull.task.cancel()
        with suppress(asyncio.CancelledError):
            await _pull.task
