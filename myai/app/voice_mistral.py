"""Optional online speech recognition through Mistral (Voxtral).

Local Whisper stays the default and the offline fallback. This module never stores
its own API key; it reads the existing Mistral provider key from
``myai.assistant_providers``. Only a finished recording is sent when the person
explicitly chose ``mistral`` and a Mistral key is saved.
"""

from contextlib import nullcontext
import json
import logging

import httpx

from myai.app.network import network_access
from myai.app.voice_process import SPEECH_LANGUAGES

PROVIDER = 'mistral'
ENDPOINT = 'https://api.mistral.ai/v1/audio/transcriptions'
MODEL = 'voxtral-mini-transcribe-3-1'
PREFERENCE = 'myai_voice_recognition'
LOCAL = 'local'
MISTRAL = 'mistral'
MODES = (LOCAL, MISTRAL)
TIMEOUT_SECONDS = 25.0
MAX_RESPONSE_BYTES = 256 * 1024

logger = logging.getLogger(__name__)


class MistralError(RuntimeError):
    """Short, user-facing recognition failure without secrets or raw responses."""


def mistral_key(owner: str) -> str:
    """Read the person's existing Mistral API key without returning it to the browser."""
    from myai.assistant_providers import read_provider

    record = read_provider(owner, PROVIDER)
    return str((record or {}).get('key') or '').strip()


def saved_mode(owner: str) -> str:
    from myai.assistant import _owner_preferences

    raw = _owner_preferences(owner).get(PREFERENCE)
    return MISTRAL if raw == MISTRAL else LOCAL


def status(owner: str) -> dict:
    available = bool(mistral_key(owner))
    chosen = saved_mode(owner)
    return {
        'mode': chosen if available else LOCAL,
        'saved_mode': chosen,
        'mistral_available': available,
        'model': MODEL,
    }


def save_mode(owner: str, body) -> dict:
    """Save ``{"mode": "local" | "mistral"}``; refuses ``mistral`` without a saved key."""
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock

    if not isinstance(body, dict) or set(body) != {'mode'} or body['mode'] not in MODES:
        raise ValueError('Bitte „Auf diesem Gerät“ oder „Über Mistral“ wählen.')
    selected = body['mode']
    if selected == MISTRAL and not mistral_key(owner):
        raise ValueError('Bitte trage zuerst einen Mistral-Schlüssel unter Einstellungen → Modelle ein.')

    def update(prefs):
        prefs[PREFERENCE] = selected

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
    return status(owner)


def _http_error(code: int) -> MistralError:
    if code in (401, 403):
        return MistralError('Dein Mistral-Schlüssel wurde abgelehnt.')
    if code == 402:
        return MistralError('Mistral meldet fehlendes Guthaben.')
    if code == 429:
        return MistralError('Mistral ist gerade ausgelastet.')
    return MistralError('Mistral konnte die Aufnahme nicht erkennen.')


def transcribe_audio(
    data: bytes,
    language: str,
    api_key: str,
    *,
    cancel=None,
    transport=None,
    endpoint: str = ENDPOINT,
    timeout: float = TIMEOUT_SECONDS,
) -> str:
    """Send one validated WAV recording to Mistral and return the recognized text."""
    if language not in SPEECH_LANGUAGES:
        raise MistralError('Nicht unterstützte Sprache.')
    if not api_key:
        raise MistralError('Kein Mistral-Schlüssel eingetragen.')
    if cancel is not None and cancel.is_set():
        raise MistralError('Sprachverarbeitung wurde gestoppt.')
    guard = nullcontext() if transport is not None else network_access(endpoint, public_only=True)
    headers = {'Authorization': f'Bearer {api_key}', 'Accept': 'application/json'}
    files = {'file': ('recording.wav', data, 'audio/wav')}
    form = {'model': MODEL, 'language': language}
    try:
        with guard:
            with httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                transport=transport,
            ) as client:
                with client.stream('POST', endpoint, headers=headers, data=form, files=files) as response:
                    if cancel is not None and cancel.is_set():
                        raise MistralError('Sprachverarbeitung wurde gestoppt.')
                    if response.status_code < 200 or response.status_code >= 300:
                        raise _http_error(response.status_code)
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if cancel is not None and cancel.is_set():
                            raise MistralError('Sprachverarbeitung wurde gestoppt.')
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            raise MistralError('Die Antwort von Mistral ist zu groß.')
    except MistralError:
        raise
    except httpx.TimeoutException as exc:
        logger.warning('Mistral speech recognition timed out')
        raise MistralError('Mistral hat nicht rechtzeitig geantwortet.') from exc
    except (httpx.ConnectError, httpx.NetworkError, PermissionError, OSError) as exc:
        logger.warning('Mistral speech recognition unreachable (%s)', type(exc).__name__)
        raise MistralError('Keine Verbindung zu Mistral.') from exc
    except httpx.HTTPError as exc:
        logger.warning('Mistral speech recognition failed (%s)', type(exc).__name__)
        raise MistralError('Mistral konnte die Aufnahme nicht erkennen.') from exc
    try:
        payload = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as exc:
        raise MistralError('Mistral hat eine ungültige Antwort geschickt.') from exc
    text = payload.get('text') if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise MistralError('Mistral hat keinen Text zurückgegeben.')
    return text.strip()
