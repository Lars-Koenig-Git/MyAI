"""Tests for optional Mistral (Voxtral) speech recognition and local Whisper fallback."""

import io
import json
import struct
import threading
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from myai.app import voice, voice_mistral, voice_routes


_REAL_TRANSCRIBE = voice_mistral.transcribe_audio


def _wav(seconds: float = 0.25, *, silent: bool = False) -> bytes:
    frames = int(16000 * seconds)
    samples = b'\x00\x00' * frames if silent else struct.pack('<h', 800) * frames
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(samples)
    return buffer.getvalue()


@pytest.fixture
def env(monkeypatch):
    state = {'prefs': {}, 'key': '', 'whisper_ready': True, 'whisper_calls': [], 'mistral_calls': []}

    monkeypatch.setattr(voice_mistral, 'mistral_key', lambda owner: state['key'] if owner == 'alice' else '')
    monkeypatch.setattr('myai.assistant._owner_preferences', lambda owner: dict(state['prefs']))

    def update(owner, fn, inherit_legacy=False):
        assert owner == 'alice'
        fn(state['prefs'])

    monkeypatch.setattr('myai.api.prefs_routes._update_for_user', update)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': state['whisper_ready'], 'tts': True, 'max_seconds': 30})

    def fake_local(data, frames, samples, language, prompt, *, cancel=None):
        state['whisper_calls'].append((language, prompt))
        return f'lokal-{language}'

    monkeypatch.setattr(voice, '_transcribe_local', fake_local)
    monkeypatch.setattr('myai.app.voice_dictionary.prompt', lambda owner: 'MyAI, Voxtral')
    monkeypatch.setattr(voice_routes, '_owner', lambda request: None)
    monkeypatch.setattr(voice_routes, '_owner_name', lambda request: 'alice')

    app = FastAPI()
    app.include_router(voice_routes.router)
    state['client'] = TestClient(app)
    return state


def test_without_mistral_key_option_is_unavailable_and_refused(env):
    client = env['client']
    info = client.get('/api/myai/voice/recognition').json()
    assert info == {
        'mode': 'local',
        'saved_mode': 'local',
        'mistral_available': False,
        'model': voice_mistral.MODEL,
    }
    res = client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    assert res.status_code == 422
    assert 'Mistral-Schlüssel' in res.json()['detail']


def test_with_key_default_stays_local_and_invalid_values_are_rejected(env):
    env['key'] = 'synthetic-mistral-key'
    client = env['client']
    info = client.get('/api/myai/voice/recognition').json()
    assert info['mistral_available'] is True
    assert info['mode'] == 'local'

    assert client.put('/api/myai/voice/recognition', json={'mode': 'other'}).status_code == 422
    assert client.put('/api/myai/voice/recognition', json={'mode': 'mistral', 'extra': 1}).status_code == 422

    saved = client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    assert saved.status_code == 200 and saved.json()['mode'] == 'mistral'

    # Removing the key hides the option and falls back to local.
    env['key'] = ''
    after = client.get('/api/myai/voice/recognition').json()
    assert after['mistral_available'] is False and after['mode'] == 'local'


def test_mistral_success_sends_exact_multipart_request_and_language(env, monkeypatch):
    env['key'] = 'synthetic-mistral-key'
    client = env['client']
    client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                'method': request.method,
                'url': str(request.url),
                'auth': request.headers.get('authorization'),
                'body': request.read(),
            }
        )
        return httpx.Response(200, json={'model': voice_mistral.MODEL, 'text': '  Hallo aus Mistral  '})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        voice_mistral,
        'transcribe_audio',
        lambda data, lang, key, *, cancel=None: _call_with_transport(data, lang, key, transport, cancel=cancel),
    )
    wav = _wav()
    res = client.post('/api/myai/voice/transcribe?language=en', content=wav)
    assert res.status_code == 200
    assert res.headers['x-myai-recognition'] == 'mistral'
    assert res.json() == {'text': 'Hallo aus Mistral', 'engine': 'mistral'}
    assert env['whisper_calls'] == []
    assert len(seen) == 1
    assert seen[0]['method'] == 'POST'
    assert seen[0]['url'] == 'https://api.mistral.ai/v1/audio/transcriptions'
    assert seen[0]['auth'] == 'Bearer synthetic-mistral-key'
    assert b'voxtral-mini-transcribe-3-1' in seen[0]['body']
    assert b'name="language"\r\n\r\nen' in seen[0]['body']
    assert wav in seen[0]['body']

    # Standby wake-word check never leaves the device.
    wake = client.post('/api/myai/voice/transcribe?language=de&standby=true', content=wav)
    assert wake.status_code == 200
    assert wake.headers['x-myai-recognition'] == 'local'
    assert wake.json() == {'text': 'lokal-de'}
    assert len(seen) == 1
    assert env['whisper_calls'] == [('de', '')]


def _call_with_transport(data, language, key, transport, *, cancel=None):
    return _REAL_TRANSCRIBE(data, language, key, cancel=cancel, transport=transport)


@pytest.mark.parametrize(
    ('handler', 'expected_hint'),
    [
        (lambda req: httpx.Response(401, json={'message': 'secret-key-detail'}), 'abgelehnt'),
        (lambda req: httpx.Response(402, json={}), 'Guthaben'),
        (lambda req: httpx.Response(500, json={}), 'nicht erkennen'),
        (lambda req: httpx.Response(200, content=b'not-json'), 'ungültige Antwort'),
        (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout('slow')), 'nicht rechtzeitig'),
        (lambda req: (_ for _ in ()).throw(httpx.ConnectError('offline')), 'Keine Verbindung'),
    ],
)
def test_mistral_errors_fall_back_to_whisper_with_honest_notice(env, monkeypatch, handler, expected_hint):
    env['key'] = 'secret-test-key'
    client = env['client']
    client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        voice_mistral,
        'transcribe_audio',
        lambda data, lang, key, *, cancel=None: _call_with_transport(data, lang, key, transport, cancel=cancel),
    )

    res = client.post('/api/myai/voice/transcribe?language=de', content=_wav())
    assert res.status_code == 200
    body = res.json()
    assert res.headers['x-myai-recognition'] == 'local'
    assert body['text'] == 'lokal-de'
    assert body['engine'] == 'local'
    assert expected_hint in body['notice']
    assert 'lokal auf diesem Gerät erkannt' in body['notice']
    assert 'secret-test-key' not in body['notice']
    assert 'secret-key-detail' not in body['notice']
    assert env['whisper_calls'] == [('de', 'MyAI, Voxtral')]


def test_without_whisper_failure_says_honestly_what_is_missing(env, monkeypatch):
    env['key'] = 'synthetic-mistral-key'
    env['whisper_ready'] = False
    client = env['client']
    client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    transport = httpx.MockTransport(lambda req: httpx.Response(401))
    monkeypatch.setattr(
        voice_mistral,
        'transcribe_audio',
        lambda data, lang, key, *, cancel=None: _call_with_transport(data, lang, key, transport, cancel=cancel),
    )

    res = client.post('/api/myai/voice/transcribe?language=de', content=_wav())
    assert res.status_code == 422
    assert 'abgelehnt' in res.json()['detail']
    assert 'Whisper' in res.json()['detail']
    assert 'nicht eingerichtet' in res.json()['detail']


def test_cancelled_request_does_not_fall_back_to_whisper(env):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(voice.VoiceError, match='gestoppt'):
        voice.transcribe_with_fallback(
            _wav(),
            'de',
            provider='mistral',
            api_key='k',
            cancel=cancel,
            mistral_fn=lambda *a, **kw: (_ for _ in ()).throw(voice_mistral.MistralError('gestoppt')),
        )
    assert env['whisper_calls'] == []


def test_oversized_response_is_rejected(monkeypatch):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=b'{"text":"' + b'a' * (voice_mistral.MAX_RESPONSE_BYTES + 10) + b'"}')
    )
    with pytest.raises(voice_mistral.MistralError, match='zu groß'):
        voice_mistral.transcribe_audio(_wav(), 'de', 'k', transport=transport)


def test_silent_audio_makes_no_network_call(env, monkeypatch):
    env['key'] = 'synthetic-mistral-key'
    client = env['client']
    client.put('/api/myai/voice/recognition', json={'mode': 'mistral'})
    called = []
    monkeypatch.setattr(voice_mistral, 'transcribe_audio', lambda *a, **kw: called.append(True))
    res = client.post('/api/myai/voice/transcribe?language=de', content=_wav(silent=True))
    assert res.status_code == 200
    assert res.json()['text'] == ''
    assert called == [] and env['whisper_calls'] == []
    assert json.loads(res.content)['engine'] == 'mistral'
