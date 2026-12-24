"""E3: the Silero VAD files reach the page only pinned and unchanged; without them loudness stays."""

import hashlib
import json
import os

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import pytest  # noqa: E402

from myai.app import voice_vad  # noqa: E402


def test_the_manifest_pins_runtime_and_model_with_licences():
    manifest = json.loads(voice_vad.MANIFEST.read_text(encoding='utf-8'))
    assert 'MIT' in manifest['source']['runtime'] and 'MIT' in manifest['source']['model']
    rows = voice_vad.files()
    assert set(rows) == {
        'ort.wasm.min.mjs',
        'ort-wasm-simd-threaded.mjs',
        'ort-wasm-simd-threaded.wasm',
        'package.json',
        'silero_vad.onnx',
    }
    for row in rows.values():
        assert row['url'].startswith(
            (
                'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.20.1/',
                'https://raw.githubusercontent.com/snakers4/silero-vad/6478567951ae5c9979ad7b234185b5515f4be7a1/',
            )
        )
        assert len(row['sha256']) == 64 and row['bytes'] > 0 and row['type']
    for notice in ('ONNXRUNTIME_WEB_LICENSE', 'SILERO_VAD_LICENSE'):
        assert 'MIT License' in (voice_vad.ROOT / 'docs/voice-notices' / notice).read_text(encoding='utf-8')
    notices = (voice_vad.ROOT / 'docs/voice-notices/ONNXRUNTIME_THIRD_PARTY_NOTICES.txt').read_text(encoding='utf-8')
    assert notices.startswith('THIRD PARTY SOFTWARE NOTICES')
    attribution = (voice_vad.ROOT / 'docs/voice-notices/VOICE-CHOICES.md').read_text(encoding='utf-8')
    assert 'CC BY 4.0' in attribution and 'Hi-Fi Multi-Speaker English TTS Dataset' in attribution


@pytest.fixture
def tiny(monkeypatch, tmp_path):
    content = b'export default 1;'
    rows = {
        'ort.wasm.min.mjs': {
            'path': 'ort.wasm.min.mjs',
            'bytes': len(content),
            'sha256': hashlib.sha256(content).hexdigest(),
            'type': 'text/javascript',
        }
    }
    monkeypatch.setattr(voice_vad, 'files', lambda: rows)
    monkeypatch.setattr(voice_vad, 'VAD_ROOT', tmp_path)
    voice_vad._verified.clear()
    (tmp_path / 'ort.wasm.min.mjs').write_bytes(content)
    return tmp_path


def _client():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from myai.app import voice_routes

    app = FastAPI()
    app.include_router(voice_routes.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    return TestClient(app)


def test_only_pinned_unchanged_files_are_served_to_the_signed_in_page(tiny):
    client = _client()
    path = '/api/myai/voice/vad/ort.wasm.min.mjs'
    assert client.get(path).status_code == 401
    served = client.get(path, headers={'x-user': 'alice'})
    assert served.status_code == 200 and served.content == b'export default 1;'
    assert served.headers['content-type'].startswith('text/javascript')
    for other in ('package.json', '..%2Fsecret', 'silero_vad.onnx'):
        assert client.get('/api/myai/voice/vad/' + other, headers={'x-user': 'alice'}).status_code == 404
    changed = tiny / 'ort.wasm.min.mjs'
    before = changed.stat().st_mtime_ns
    changed.write_bytes(b'export default 2;')
    os.utime(changed, ns=(before + 10**9, before + 10**9))
    assert client.get(path, headers={'x-user': 'alice'}).status_code == 404, 'a changed file is not served'


def test_a_linked_file_is_not_served(tiny):
    target = tiny / 'ort.wasm.min.mjs'
    real = tiny / 'real.mjs'
    target.rename(real)
    target.symlink_to(real)
    assert voice_vad.checked('ort.wasm.min.mjs') is None
