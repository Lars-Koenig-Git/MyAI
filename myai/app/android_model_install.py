"""Manage one explicitly requested download of a listed Android model at a time (L1)."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool

from myai.assistant import _owner
from myai.app import android_local_model as runtime
from myai.app.network import network_access

router = APIRouter(prefix='/api/myai/assistant/local-model', tags=['myai-local-model'])
_CDN = re.compile(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.cdn\.hf\.co')
_job = None


class Preference(BaseModel, extra='forbid'):
    enabled: StrictBool
    model: str | None = Field(default=None, max_length=40)


class Choice(BaseModel, extra='forbid'):
    model: str | None = Field(default=None, max_length=40)


def model_url(file):
    return f'https://huggingface.co/{file.repository}/resolve/{file.revision}/{file.filename}'


@dataclass
class Download:
    owner: str
    model_id: str = runtime.DEFAULT_MODEL
    task: asyncio.Task | None = None
    state: str = 'downloading'
    received: int = 0
    error: str | None = None


def _status(owner):
    result = runtime.status(owner)
    if _job is not None and _job.owner == owner:
        result['download'] = {
            'model_id': _job.model_id,
            'state': _job.state,
            'received_bytes': _job.received,
            'error': _job.error,
            'can_cancel': _job.state == 'downloading',
        }
    elif _job is not None and _job.task and not _job.task.done():
        result['download'] = {'state': 'busy'}
    else:
        result['download'] = {'state': 'idle'}
    return result


@router.get('')
async def status(owner=Depends(_owner)):
    return _status(owner)


@router.put('/preference')
async def preference(body: Preference, owner=Depends(_owner)):
    """„Verwenden“ (selectable in the chat) or „Nicht mehr verwenden“ (L1b)."""
    from myai import phone_model

    if not body.enabled:
        phone_model.stop(owner)
        return {**_status(owner), 'main': False}
    runtime.set_enabled(owner, True, body.model)
    record = phone_model.record(owner)
    # Without another working model it becomes the chat model at once.
    main = bool(record) and phone_model.adopt_as_main(
        owner, phone_model.PROVIDER, record['model'], phone_model.BASE_URL
    )
    return {**_status(owner), 'main': main}


def _redirect(current, location):
    if not location:
        raise ValueError('Missing download location')
    target = urljoin(current, location)
    parsed = urlsplit(target)
    host = parsed.hostname or ''
    if (
        parsed.scheme != 'https'
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or not (
            host in {'cas-bridge.xethub.hf.co', 'cdn-lfs.hf.co', 'cdn-lfs-us-1.hf.co'}
            or _CDN.fullmatch(host)
            # Small files come from the same house's own cache.
            or (host == 'huggingface.co' and parsed.path.startswith('/api/resolve-cache/models/'))
        )
    ):
        raise ValueError('Untrusted model download location')
    return target


async def _receive(client, job, out, file):
    url = model_url(file)
    digest = hashlib.sha256()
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
                    or response.headers.get('content-length', str(file.size)) != str(file.size)
                ):
                    raise ValueError('Unexpected model response')
                async for chunk in response.aiter_raw(chunk_size=1024 * 1024):
                    job.received += len(chunk)
                    if job.received > file.size:
                        raise ValueError('Unexpected model response length')
                    digest.update(chunk)
                    out.write(chunk)
                if job.received != file.size or digest.hexdigest() != file.sha256:
                    raise ValueError('Model checksum failed')
                return
    raise ValueError('Too many model redirects')


async def _download(job, destination, file):
    part = destination.with_suffix('.gguf.part')
    try:
        part.unlink(missing_ok=True)
        if shutil.disk_usage(destination.parent).free < file.size:
            job.error = 'Für das Modell ist auf diesem Gerät zu wenig Speicher frei.'
            job.state = 'failed'
            return
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client:
            with part.open('xb') as out:
                await _receive(client, job, out, file)
                out.flush()
                os.fsync(out.fileno())
        part.replace(destination)
        # L1b: loading never switches the model in use; „Verwenden“ is the next, explicit step.
        job.state = 'installed'
    except asyncio.CancelledError:
        job.state = 'cancelled'
        raise
    except (ValueError, OSError, httpx.HTTPError):
        job.state = 'failed'
        job.error = 'Das Modell konnte nicht vollständig und geprüft geladen werden.'
    finally:
        with suppress(OSError):
            part.unlink(missing_ok=True)


@router.post('/download', status_code=202)
async def download(body: Choice | None = None, owner=Depends(_owner)):
    global _job
    model_id = (body.model if body else None) or runtime.chosen(owner)
    file = runtime.phone_file(model_id)
    path = runtime.model_path(model_id)
    if file is None or not runtime.status(owner)['available'] or path is None:
        raise HTTPException(404, 'Dieses Modell ist hier nicht verfügbar')
    if _job is not None and _job.task is not None and not _job.task.done():
        if _job.owner != owner:
            raise HTTPException(409, 'Auf diesem Gerät läuft bereits ein Modell-Download')
        return _status(owner)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise HTTPException(507, 'Der Modellordner konnte nicht angelegt werden') from None
    _job = Download(owner, model_id)
    _job.task = asyncio.create_task(_download(_job, Path(path), file))
    return _status(owner)


@router.delete('/files/{model_id}')
async def remove(model_id: str, owner=Depends(_owner)):
    """Free the space of a loaded model that is not in use."""
    if runtime.phone_file(model_id) is None:
        raise HTTPException(404, 'Modell nicht gefunden')
    if model_id == runtime.chosen(owner) and runtime.status(owner)['enabled']:
        raise HTTPException(409, 'Dieses Modell ist in Verwendung. Bitte zuerst „Nicht mehr verwenden“ wählen.')
    if model_id in runtime.chosen_by_anyone(besides=owner):
        raise HTTPException(409, 'Ein anderes Profil auf diesem Handy nutzt dieses Modell.')
    if _job is not None and _job.model_id == model_id and _job.task is not None and not _job.task.done():
        raise HTTPException(409, 'Dieses Modell wird gerade geladen.')
    path = runtime._installed_file(model_id)
    if path is not None:
        try:
            path.unlink()
        except OSError:
            raise HTTPException(507, 'Die Modelldatei konnte nicht entfernt werden.') from None
    return _status(owner)


@router.delete('/download')
async def cancel(owner=Depends(_owner)):
    if _job is None or _job.owner != owner or _job.task is None or _job.task.done():
        return _status(owner)
    task = _job.task
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    if _job.task is task and _job.state == 'downloading':
        _job.state = 'cancelled'
    return _status(owner)


async def shutdown():
    if _job and _job.task and not _job.task.done():
        _job.task.cancel()
        with suppress(asyncio.CancelledError):
            await _job.task
