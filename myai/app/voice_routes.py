"""Authenticated, bounded local speech processing for the foreground UI."""

import asyncio
from functools import partial
import json
import os
import threading

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.responses import FileResponse, JSONResponse, Response
from myai.engine.auth_helpers import require_user

from myai.app import voice, voice_choices, voice_dictionary, voice_mistral, voice_vad

router = APIRouter(prefix='/api/myai/voice')
# Recognition and the voice have separate slots on the desktop: an interruption
# is recognized while the next sentence is still being prepared. Each slot still
# runs one job at a time (one Whisper process, one Piper worker).
_recognition = asyncio.Semaphore(1)
_speech = asyncio.Semaphore(1)


def _slot(kind):
    # Android keeps one shared slot: whether Whisper and the voice together
    # overload the S21 is not measured yet (voice review, Nr. 12).
    if kind == 'tts' and os.environ.get('MYAI_RUNTIME') != 'android':
        return _speech
    return _recognition


def _owner(request):
    if not require_user(request) or getattr(request.state, 'api_token', False):
        raise HTTPException(401, 'Anmeldung erforderlich')


async def _body(request, maximum):
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > maximum:
            raise HTTPException(413, 'Sprachdaten sind zu groß')
    return bytes(data)


async def _execute(request, kind, function, *args):
    # The task owning the semaphore outlives a disconnected/cancelled request.
    # Its thread only releases the slot after the process has exited and cleaned up.
    cancel = threading.Event()
    slot = _slot(kind)

    async def run():
        async with slot:
            if cancel.is_set():
                return None
            return await asyncio.to_thread(function, *args, cancel=cancel)

    task = asyncio.create_task(run())

    # Consume failures even if the request itself has already been cancelled.
    def consume(done):
        if not done.cancelled():
            done.exception()

    task.add_done_callback(consume)

    async def wait_for_disconnect():
        while True:
            message = await request.receive()
            if message['type'] == 'http.disconnect':
                return

    watcher = asyncio.create_task(wait_for_disconnect())
    try:
        done, _ = await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if watcher in done:
            watcher.result()
            cancel.set()
            raise HTTPException(499, 'Sprachauftrag abgebrochen')
        return task.result()
    except BaseException:
        cancel.set()
        raise
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass


@router.get('/status')
async def status(request: Request):
    _owner(request)
    return voice.status()


@router.post('/warmup', status_code=204)
async def warmup(
    request: Request, target: str = 'stt', voice_id: str = Query('thorsten', alias='voice', max_length=40)
):
    _owner(request)
    if target not in ('tts', 'stt'):
        raise HTTPException(422, 'Unbekannte Sprachfunktion')
    try:
        if target == 'tts':
            await _execute(request, target, partial(voice.warmup_reply, voice=voice_id))
        else:
            await _execute(request, target, voice.warmup)
    except voice.VoiceError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})


@router.post('/transcribe')
async def transcribe(request: Request, language: str = 'de', standby: bool = False):
    _owner(request)
    data = await _body(request, voice.MAX_AUDIO_BYTES)
    owner = _owner_name(request)
    # The person's own word list helps local recognition; the short name check goes without and stays local.
    prompt = '' if standby else await asyncio.to_thread(voice_dictionary.prompt, owner)
    provider = 'local'
    api_key = ''
    if not standby:
        choice = await asyncio.to_thread(voice_mistral.status, owner)
        if choice['mode'] == voice_mistral.MISTRAL:
            api_key = await asyncio.to_thread(voice_mistral.mistral_key, owner)
            if api_key:
                provider = voice_mistral.MISTRAL
    try:
        if provider == voice_mistral.MISTRAL and api_key:
            job = partial(voice.transcribe_with_fallback, provider=provider, api_key=api_key)
            text, used, notice = await _execute(request, 'stt', job, data, language, standby, prompt)
            payload = {'text': text, 'engine': used}
            if notice:
                payload['notice'] = notice
            return JSONResponse(payload, headers={'Cache-Control': 'no-store', 'X-MyAI-Recognition': used})
        text = await _execute(request, 'stt', voice.transcribe, data, language, standby, prompt)
        return JSONResponse({'text': text}, headers={'Cache-Control': 'no-store', 'X-MyAI-Recognition': 'local'})
    except voice.VoiceError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post('/synthesize')
async def synthesize(request: Request):
    _owner(request)
    try:
        body = json.loads(await _body(request, 16 * 1024))
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültiger Sprachtext') from None
    if not isinstance(body, dict):
        raise HTTPException(422, 'Ungültiger Sprachtext')
    # A chosen voice that is not loaded (or changed) speaks as Thorsten; the header says which.
    used = await asyncio.to_thread(voice_choices.usable, body.get('voice'))
    try:
        audio = await _execute(request, 'tts', voice.synthesize_live, body.get('text'), used)
        return Response(audio, media_type='audio/wav', headers={'Cache-Control': 'no-store', 'X-MyAI-Voice': used})
    except voice.VoiceError as exc:
        raise HTTPException(422, str(exc)) from None


def _owner_name(request):
    from myai.assistant import _owner as owner

    return owner(request)


# Weitere Stimmen: list, load on choice, choose, try, remove.
@router.get('/voices')
async def voices(request: Request):
    return voice_choices.status(_owner_name(request))


@router.post('/voices/{voice_id}/download', status_code=202)
async def download_voice(voice_id: str, request: Request):
    owner = _owner_name(request)
    try:
        return await voice_choices.start(owner, voice_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


@router.delete('/voices/download')
async def cancel_voice_download(request: Request):
    return voice_choices.cancel(_owner_name(request))


@router.delete('/voices/{voice_id}')
async def remove_voice(voice_id: str, request: Request):
    owner = _owner_name(request)
    try:
        return await voice_choices.remove(owner, voice_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


@router.put('/choice')
async def choose_voice(request: Request):
    owner = _owner_name(request)
    try:
        body = json.loads(await _body(request, 1024))
        return voice_choices.save_choice(owner, body)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, str(exc) if isinstance(exc, ValueError) and str(exc) else 'Ungültige Wahl') from None


@router.post('/voices/{voice_id}/sample')
async def sample_voice(voice_id: str, request: Request):
    """„Probe hören“: one fixed sentence in exactly this voice, only once it is loaded."""
    _owner_name(request)
    entry = voice_choices.voice(voice_id)
    if entry is None:
        raise HTTPException(404, 'Diese Stimme gibt es hier nicht.')
    if await asyncio.to_thread(voice_choices.usable, voice_id) != voice_id:
        raise HTTPException(409, 'Bitte die Stimme zuerst laden.')
    try:
        audio = await _execute(
            request, 'tts', voice.synthesize_live, voice_choices.SAMPLES[entry['language']], voice_id
        )
        return Response(audio, media_type='audio/wav', headers={'Cache-Control': 'no-store', 'X-MyAI-Voice': voice_id})
    except voice.VoiceError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get('/recognition')
async def recognition_status(request: Request):
    return voice_mistral.status(_owner_name(request))


@router.put('/recognition')
async def choose_recognition(request: Request):
    owner = _owner_name(request)
    try:
        body = json.loads(await _body(request, 1024))
        return voice_mistral.save_mode(owner, body)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(422, str(exc) if isinstance(exc, ValueError) and str(exc) else 'Ungültige Wahl') from None


@router.get('/dictionary')
async def dictionary(request: Request):
    return voice_dictionary.status(_owner_name(request))


@router.put('/dictionary')
async def save_dictionary(request: Request):
    owner = _owner_name(request)
    try:
        return voice_dictionary.save(owner, json.loads(await _body(request, 32 * 1024)))
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(
            422, str(exc) if isinstance(exc, ValueError) and str(exc) else 'Ungültiges Wörterbuch'
        ) from None


@router.get('/vad/{name}')
async def vad_file(name: str, request: Request):
    """E3: the pinned Silero VAD runtime for this page; missing or changed files are not served."""
    _owner(request)
    path = voice_vad.checked(name)
    if path is None:
        raise HTTPException(404, 'Spracherkennung für Pausen ist hier nicht eingerichtet.')
    return FileResponse(
        path, media_type=voice_vad.files()[name]['type'], headers={'Cache-Control': 'private, max-age=86400'}
    )
