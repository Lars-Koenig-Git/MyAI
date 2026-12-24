"""Local, foreground voice primitives. No audio or speech is retained."""

import importlib.util
import io
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import wave

from myai.app.configuration import require_demo_environment
from myai.app.voice_process import voice_execution
from myai.app.voice_process import (
    ASSETS as WORK,
    LINUX_WHISPER as WHISPER,
    LINUX_WHISPER_DECODING,
    LINUX_WHISPER_ENV,
    MANAGED,
    PIPER_MODEL,
    PIPER_WORKER,
    SPEECH_LANGUAGES,
    WHISPER_MODEL,
    WINDOWS_WHISPER_WORKER,
    linux_whisper_ready,
    valid_prompt,
    verify_windows_whisper,
    whisper_audio_context,
    whisper_threads,
    windows_piper_command,
    windows_voice_environment,
)

MODEL = WHISPER_MODEL
ESPEAK = WORK / 'tts/usr/bin/espeak-ng'
TTS_LIB = WORK / 'tts/usr/lib/x86_64-linux-gnu'
MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_SECONDS = 30
MAX_STANDBY_SECONDS = 8
MAX_TEXT = 4000
# Whisper invents these for noise or silence (subtitle credits of its training
# data). Only a transcript that is nothing but such a phrase is dropped.
_ANNOTATION = re.compile(
    r'(?:\s*[\[(*♪]+\s*(?:musik|music|blank_audio|silence|stille|applaus|applause)\s*[\])*♪]+\s*)+', re.IGNORECASE
)
_PHANTOM = re.compile(
    r'\s*(?:'
    r'untertitel(?:ung)?(?: (?:der|von der|durch die|aufgrund der))? amara\.org[- ]community'
    r'|untertitel(?:ung)?(?: im auftrag)? (?:des|von) (?:zdf|ard|wdr|swr|br|ndr|mdr|hr)\b[^.!?]*'
    r'|untertitel(?:ung)? von stephanie geiges'
    r'|(?:copyright )?(?:zdf|ard|wdr|swr|ndr|mdr) \d{4}'
    r'|(?:vielen )?dank(?:e)? (?:fürs|für\'s|für das) zuschauen'
    r'|(?:thanks|thank you) for watching'
    r'|subtitles by the amara\.org community'
    r')[\s.!?,]*',
    re.IGNORECASE,
)


class VoiceError(ValueError):
    """Safe, user-facing failure without command output or personal content."""


def status():
    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.voice_android import readiness

        stt, tts = readiness()
        return {'stt': stt, 'tts': tts, 'max_seconds': MAX_SECONDS}
    if os.name == 'nt':
        tts = (
            PIPER_WORKER.is_file()
            and PIPER_MODEL.is_file()
            and PIPER_MODEL.with_suffix('.onnx.json').is_file()
            and importlib.util.find_spec('piper') is not None
        )
        try:
            verify_windows_whisper(content=False)
            stt = MODEL.is_file() and WINDOWS_WHISPER_WORKER.is_file()
        except (OSError, ValueError):
            stt = False
        return {'stt': stt, 'tts': tts, 'max_seconds': MAX_SECONDS}
    piper_installed = (
        importlib.util.find_spec('piper') is not None if MANAGED else (WORK / 'piper/python/piper').is_dir()
    )
    return {
        'stt': linux_whisper_ready() and MODEL.is_file(),
        'tts': PIPER_WORKER.is_file()
        and PIPER_MODEL.is_file()
        and PIPER_MODEL.with_suffix('.onnx.json').is_file()
        and piper_installed,
        'max_seconds': MAX_SECONDS,
    }


def _run(args, *, env, timeout, input=None, stdin=None, cancel=None, cwd=None):
    if cancel is not None and cancel.is_set():
        raise VoiceError('Sprachverarbeitung wurde gestoppt.')
    process = None
    try:
        process_options = {'executable': args[0]} if os.name == 'nt' else {'start_new_session': True}
        if stdin is None:
            stdin = subprocess.PIPE if input is not None else subprocess.DEVNULL
        with voice_execution():
            process = subprocess.Popen(
                args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd, **process_options
            )
        deadline = time.monotonic() + timeout
        pending = input
        while True:
            if cancel is not None and cancel.is_set():
                raise VoiceError('Sprachverarbeitung wurde gestoppt.')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise VoiceError('Lokale Sprachverarbeitung dauerte zu lange.')
            try:
                output, _ = process.communicate(input=pending, timeout=min(0.1, remaining))
                break
            except subprocess.TimeoutExpired:
                pending = None
        if process.returncode:
            raise VoiceError('Lokale Sprachverarbeitung ist fehlgeschlagen.')
        return output
    except (OSError, PermissionError) as exc:
        raise VoiceError('Lokale Sprachverarbeitung konnte nicht gestartet werden.') from exc
    finally:
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.communicate()


def _temp_root():
    root = require_demo_environment() / 'voice-tmp'
    root.mkdir(mode=0o700, exist_ok=True)
    root.chmod(0o700)
    return root


def warmup(*, cancel=None):
    if os.environ.get('MYAI_RUNTIME') == 'android' and status()['stt']:
        from myai.app.voice_android import warmup as warm_android_whisper

        try:
            warm_android_whisper(cancel=cancel)
        except Exception as exc:
            logging.warning('Android speech preload failed (%s)', type(exc).__name__)
            raise VoiceError('Lokale Spracherkennung konnte nicht vorgeladen werden.') from None
    elif os.name == 'nt' and status()['stt']:
        from myai.app.whisper_windows import warmup as warm_windows_whisper

        warm_windows_whisper(cancel=cancel)


def warmup_reply(*, cancel=None, voice='thorsten'):
    if not status()['tts']:
        return
    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.voice_android import warmup_reply as warm_android_thorsten

        try:
            warm_android_thorsten(cancel=cancel)
        except Exception as exc:
            logging.warning('Android voice preload failed (%s)', type(exc).__name__)
            raise VoiceError('Lokale Stimme konnte nicht vorgeladen werden.') from None
    else:
        from myai.app.piper_live import warmup as warm_piper
        from myai.app.voice_choices import usable

        warm_piper(cancel=cancel, voice=usable(voice))


def _repeats_hint(text: str, prompt: str) -> bool:
    """Whisper sometimes answers noise with its own hint; a transcript of nothing else is dropped."""

    def plain(value):
        return ' '.join(re.sub(r'[^\w\s]', ' ', value.casefold()).split())

    return ',' in prompt and plain(text) == plain(prompt)


def _validate_wav(data: bytes, language: str, standby: bool, prompt: str) -> tuple[int, bytes, str]:
    """Validate audio bounds and return ``(frames, samples, clean_prompt)``."""
    if language not in SPEECH_LANGUAGES:
        raise VoiceError('Nicht unterstützte Sprache.')
    if standby:
        prompt = ''
    if prompt and not valid_prompt(prompt):
        raise VoiceError('Das Wörterbuch passt nicht.')
    if not data or len(data) > MAX_AUDIO_BYTES:
        raise VoiceError('Aufnahme ist leer oder zu groß.')
    try:
        with wave.open(io.BytesIO(data), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (
                1,
                2,
                16000,
                'NONE',
            ):
                raise VoiceError('Aufnahme muss 16-kHz-Mono-PCM sein.')
            frames = audio.getnframes()
            limit = MAX_STANDBY_SECONDS if standby else MAX_SECONDS
            if not frames or frames > 16000 * limit:
                raise VoiceError(f'Aufnahme muss zwischen 0 und {limit} Sekunden lang sein.')
            samples = audio.readframes(frames)
            if len(samples) != frames * 2:
                raise VoiceError('Aufnahme ist unvollständig.')
    except (wave.Error, EOFError) as exc:
        raise VoiceError('Ungültige WAV-Aufnahme.') from exc
    return frames, samples, prompt


def _transcribe_local(data: bytes, frames: int, samples: bytes, language: str, prompt: str, *, cancel=None) -> str:
    if not status()['stt']:
        raise VoiceError('Lokale Spracherkennung ist nicht eingerichtet.')
    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.voice_android import transcribe as native_transcribe

        try:
            text = native_transcribe(samples, language, cancel).strip()
        except Exception as exc:
            logging.warning('Android speech recognition failed (%s)', type(exc).__name__)
            raise VoiceError('Lokale Spracherkennung ist fehlgeschlagen.') from None
    elif os.name == 'nt':
        from myai.app.whisper_windows import transcribe as windows_transcribe

        hint = {'prompt': prompt} if prompt else {}
        text = windows_transcribe(samples, language, cancel=cancel, **hint).strip()
    else:
        # This OpenMP build can spend excessive CPU time waiting with eight
        # threads under load, including for short German recordings.
        threads = min(whisper_threads(), 4)
        # One candidate instead of the CLI's five (like Android): same text on
        # ten German test sentences, less waiting (voice review Nr. 5).
        command = [str(WHISPER), '-m', str(MODEL), '-f', '-', '-l', language, '-t', str(threads), '-nt', '-np']
        command.extend(LINUX_WHISPER_DECODING)
        context = whisper_audio_context(frames)
        if context:
            command.extend(['-ac', str(context)])
        if prompt:
            command.extend(['--prompt', prompt])
        # Whisper reads stdin until EOF. Use a seekable memory descriptor so
        # process startup, cancellation and long recordings need no WAV file.
        try:
            with os.fdopen(os.memfd_create('myai-speech', os.MFD_CLOEXEC), 'w+b') as incoming:
                incoming.write(data)
                incoming.seek(0)
                output = _run([*command, '-otxt'], stdin=incoming, env=LINUX_WHISPER_ENV, timeout=90, cancel=cancel)
        except OSError as exc:
            raise VoiceError('Aufnahme konnte nicht im Arbeitsspeicher verarbeitet werden.') from exc
        text = output.decode('utf-8', errors='replace').strip()
    if _ANNOTATION.fullmatch(text) or _PHANTOM.fullmatch(text) or (prompt and _repeats_hint(text, prompt)):
        return ''
    return text


def transcribe(data: bytes, language: str = 'de', standby: bool = False, prompt: str = '', *, cancel=None) -> str:
    """Local recognition. `prompt` is the person's own word list as one hint line (voice_dictionary.prompt).

    The hint goes only to the local recognizer. The short name check (standby) never uses it, and Android's
    native recognizer has no hint input yet.
    """
    frames, samples, prompt = _validate_wav(data, language, standby, prompt)
    if not any(samples):
        return ''
    return _transcribe_local(data, frames, samples, language, prompt, cancel=cancel)


def transcribe_with_fallback(
    data: bytes,
    language: str = 'de',
    standby: bool = False,
    prompt: str = '',
    *,
    provider: str = 'local',
    api_key: str = '',
    cancel=None,
    mistral_fn=None,
) -> tuple[str, str, str]:
    """Recognize through Mistral when explicitly selected, falling back to local Whisper on errors.

    Returns ``(text, engine, notice)`` where ``engine`` is ``'mistral'`` or ``'local'``.
    The short standby name check always stays on the device.
    """
    from myai.app import voice_mistral

    frames, samples, prompt = _validate_wav(data, language, standby, prompt)
    if not any(samples):
        return '', ('mistral' if provider == voice_mistral.MISTRAL and api_key and not standby else 'local'), ''
    if standby or provider != voice_mistral.MISTRAL or not api_key:
        return _transcribe_local(data, frames, samples, language, prompt, cancel=cancel), 'local', ''
    sender = mistral_fn or voice_mistral.transcribe_audio
    try:
        text = sender(data, language, api_key, cancel=cancel).strip()
        return text, 'mistral', ''
    except voice_mistral.MistralError as exc:
        if cancel is not None and cancel.is_set():
            raise VoiceError('Sprachverarbeitung wurde gestoppt.') from None
        reason = str(exc) or 'Mistral war gerade nicht erreichbar.'
        if not status()['stt']:
            raise VoiceError(
                f'{reason} Die lokale Spracherkennung (Whisper) ist auf diesem Gerät nicht eingerichtet.'
            ) from None
        text = _transcribe_local(data, frames, samples, language, prompt, cancel=cancel)
        return text, 'local', f'{reason} Deshalb wurde diesmal lokal auf diesem Gerät erkannt.'


def synthesize(text: str, *, cancel=None) -> bytes:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise VoiceError('Text zum Vorlesen ist leer oder zu lang.')
    if not status()['tts']:
        raise VoiceError('Lokale Sprachausgabe ist nicht eingerichtet.')
    if os.name == 'nt':
        audio = _run(
            windows_piper_command(),
            input=text.encode('utf-8'),
            env=windows_voice_environment(),
            timeout=90,
            cancel=cancel,
        )
        if audio[:4] != b'RIFF' or audio[8:12] != b'WAVE':
            raise VoiceError('Ungültige lokale Sprachausgabe.')
        return audio
    with tempfile.TemporaryDirectory(prefix='request-', dir=_temp_root()) as directory:
        filename = Path(directory) / 'speech.wav'
        filename.touch(mode=0o600)
        _run(
            [sys.executable, '-I', '-B', str(PIPER_WORKER), str(filename)],
            input=text.encode('utf-8'),
            env={'PATH': '/usr/bin:/bin'},
            timeout=90,
            cancel=cancel,
        )
        try:
            result = filename.read_bytes()
        except OSError as exc:
            raise VoiceError('Lokale Sprachausgabe ist fehlgeschlagen.') from exc
    return result


def synthesize_live(text: str, voice: str = 'thorsten', *, cancel=None) -> bytes:
    """Same local voice, kept warm for the foreground sentence queue.

    `voice` is an already checked choice (voice_choices.usable); Android keeps Thorsten.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise VoiceError('Text zum Vorlesen ist leer oder zu lang.')
    if not status()['tts']:
        raise VoiceError('Lokale Sprachausgabe ist nicht eingerichtet.')
    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.voice_android import synthesize as native_synthesize

        try:
            return native_synthesize(text, cancel)
        except Exception as exc:
            logging.warning('Android speech synthesis failed (%s)', type(exc).__name__)
            raise VoiceError('Lokale Sprachausgabe ist fehlgeschlagen.') from None
    from myai.app.piper_live import synthesize as live

    return live(text, cancel=cancel, voice=voice)
