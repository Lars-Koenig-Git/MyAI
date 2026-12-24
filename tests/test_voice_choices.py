"""Weitere Stimmen: loaded only on choice, pinned by SHA-256, Thorsten stays the default."""

import asyncio
from contextlib import nullcontext
import hashlib
import json
import os
import re

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import httpx  # noqa: E402
import pytest  # noqa: E402

REAL_CLIENT = httpx.AsyncClient

from myai.app import network, voice_choices, voice_process  # noqa: E402
from myai.api import prefs_routes  # noqa: E402

REVISION = 'cf910fb59f1d79ab3b625a63993a108751c6c25d'
CONTENT = {'tiny.onnx': b'synthetic voice model', 'tiny.onnx.json': b'{"audio": {}}', 'MODEL_CARD': b'License: CC0'}


def _row(name, content=None):
    data = CONTENT[name] if content is None else content
    return {
        'path': name,
        'url': f'https://huggingface.co/rhasspy/piper-voices/resolve/{REVISION}/x/{name}',
        'bytes': len(data),
        'sha256': hashlib.sha256(data).hexdigest(),
    }


@pytest.fixture
def tiny(monkeypatch, tmp_path):
    """A listed synthetic voice with tiny files, in its own folder."""
    entries = [
        {'id': 'thorsten', 'name': 'Thorsten', 'language': 'de', 'description': 'eingebaut', 'builtin': True},
        {
            'id': 'tiny',
            'name': 'Tiny',
            'language': 'de',
            'description': 'Testlaut',
            'license': 'CC0',
            'files': [_row(name) for name in CONTENT],
        },
        {'id': 'echo', 'name': 'Echo', 'language': 'en', 'description': 'Englisch', 'files': [_row('MODEL_CARD')]},
    ]
    monkeypatch.setattr(voice_choices, 'catalog', lambda: entries)
    monkeypatch.setattr(voice_choices, 'VOICE_ROOT', tmp_path / 'voice-choices')
    monkeypatch.setattr(voice_choices, '_job', None)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    voice_choices._verified.clear()
    return tmp_path / 'voice-choices'


def _serve(monkeypatch, files):
    """Answer downloads from `files` (name → bytes, or a redirect URL string)."""

    def handler(request):
        name = request.url.path.rsplit('/', 1)[-1]
        body = files.get(name)
        if isinstance(body, str):
            return httpx.Response(302, headers={'location': body})
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, stream=httpx.ByteStream(body), headers={'content-length': str(len(body))})

    monkeypatch.setattr(
        httpx, 'AsyncClient', lambda **kwargs: REAL_CLIENT(transport=httpx.MockTransport(handler), **kwargs)
    )
    monkeypatch.setattr(network, 'network_access', lambda url, public_only=False: nullcontext())


def _load(owner, voice_id):
    async def run():
        await voice_choices.start(owner, voice_id)
        await voice_choices._job.task
        return voice_choices.status(owner)

    return asyncio.run(run())


def test_the_catalog_pins_every_further_voice_with_size_hash_licence_and_one_revision():
    entries = voice_choices.catalog()
    assert entries[0]['id'] == voice_choices.DEFAULT == 'thorsten' and entries[0]['builtin']
    assert len({entry['id'] for entry in entries}) == len(entries)
    further = [entry for entry in entries if not entry.get('builtin')]
    assert {entry['language'] for entry in further} == {'de', 'en'}, 'a further German and an English voice'
    assert any('eiblich' in entry['description'] and entry['language'] == 'de' for entry in further)
    for entry in further:
        assert entry['license'] and {row['path'] for row in entry['files']} >= {'MODEL_CARD'}
        assert sum(row['path'].endswith('.onnx') for row in entry['files']) == 1
        for row in entry['files']:
            assert row['url'].startswith(f'https://huggingface.co/rhasspy/piper-voices/resolve/{REVISION}/')
            assert row['url'].endswith('/' + row['path']) and row['bytes'] > 0
            assert re.fullmatch(r'[0-9a-f]{64}', row['sha256'])


def test_a_chosen_voice_loads_with_progress_and_is_checked_before_use(tiny, monkeypatch):
    _serve(monkeypatch, CONTENT)
    assert voice_choices.usable('tiny') == 'thorsten', 'not loaded yet: Thorsten speaks'
    done = _load('alice', 'tiny')
    assert done['download']['state'] == 'installed'
    assert done['download']['received_bytes'] == done['download']['total_bytes'] == sum(map(len, CONTENT.values()))
    assert next(row for row in done['voices'] if row['id'] == 'tiny')['installed'] is True
    assert {path.name for path in tiny.iterdir()} == {'tiny'}, 'no partial folder is left'
    assert voice_choices.usable('tiny') == 'tiny'
    assert voice_choices.status('bob')['download'] == {'state': 'idle'}, 'another person sees no foreign progress'
    # A file changed afterwards is never used: Thorsten speaks instead.
    changed = tiny / 'tiny' / 'MODEL_CARD'
    before = changed.stat().st_mtime_ns
    changed.write_bytes(b'License: XX0')
    os.utime(changed, ns=(before + 10**9, before + 10**9))
    assert voice_choices.usable('tiny') == 'thorsten'
    with pytest.raises(PermissionError):
        voice_choices.verify('tiny')
    # An extra file in the voice folder is not the checked set either.
    (tiny / 'tiny' / 'MODEL_CARD').write_bytes(CONTENT['MODEL_CARD'])
    (tiny / 'tiny' / 'extra.py').write_text('print(1)')
    assert voice_choices.usable('tiny') == 'thorsten'


def test_a_wrong_checksum_or_foreign_redirect_loads_nothing(tiny, monkeypatch):
    _serve(monkeypatch, {**CONTENT, 'tiny.onnx': b'synthetic voice modeL'})
    failed = _load('alice', 'tiny')
    assert failed['download']['state'] == 'failed'
    assert failed['download']['error'] == voice_choices.FAILED
    assert not (tiny / 'tiny').exists() and list(tiny.iterdir()) == []
    _serve(monkeypatch, {**CONTENT, 'tiny.onnx': 'https://example.org/tiny.onnx'})
    assert _load('alice', 'tiny')['download']['state'] == 'failed'
    assert not (tiny / 'tiny').exists()


def test_only_listed_further_voices_load_and_never_on_the_phone(tiny, monkeypatch):
    for unknown in ('thorsten', 'nobody', '../tiny'):
        with pytest.raises(LookupError):
            asyncio.run(voice_choices.start('alice', unknown))
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    with pytest.raises(LookupError):
        asyncio.run(voice_choices.start('alice', 'tiny'))
    assert voice_choices.status('alice')['available'] is False
    assert voice_choices.usable('tiny') == 'thorsten'


def test_the_piper_process_guard_knows_further_voices_and_their_own_pins(tiny, monkeypatch, tmp_path):
    import sys

    _serve(monkeypatch, CONTENT)
    _load('alice', 'tiny')
    monkeypatch.setattr(voice_process, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice_process, '_verify_piper', lambda interpreter: None)
    worker = str(voice_process.PIPER_WORKER)
    env = {'PATH': '/usr/bin:/bin'}

    def audit(*extra):
        argv = [sys.executable, '-I', '-B', worker, '--serve', *extra]
        with voice_process.voice_execution():
            voice_process.audit_voice_process((sys.executable, argv, None, env))

    if voice_process.os.name == 'nt':
        pytest.skip('Linux process arguments')
    audit()
    audit('--voice', 'tiny')
    for extra in (('--voice', 'nobody'), ('--voice', 'thorsten'), ('--voice',), ('--voice', 'tiny', 'x')):
        with pytest.raises(PermissionError):
            audit(*extra)
    model = tiny / 'tiny' / 'tiny.onnx'
    before = model.stat().st_mtime_ns
    model.write_bytes(b'Synthetic voice model')
    os.utime(model, ns=(before + 10**9, before + 10**9))
    with pytest.raises(PermissionError):
        audit('--voice', 'tiny')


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


ALICE = {'x-user': 'alice'}


def test_choice_per_language_and_personality_and_sample_only_once_loaded(tiny, monkeypatch):
    client = _client()
    assert client.get('/api/myai/voice/voices').status_code == 401
    listed = client.get('/api/myai/voice/voices', headers=ALICE).json()
    assert listed['choice'] == {'de': 'thorsten', 'en': None, 'personas': {}}
    assert [row['id'] for row in listed['voices']] == ['thorsten', 'tiny', 'echo']
    put = lambda body: client.put('/api/myai/voice/choice', content=json.dumps(body), headers=ALICE)  # noqa: E731
    assert put({'language': 'de', 'voice': 'echo'}).status_code == 422, 'an English voice is no German choice'
    assert put({'language': 'fr', 'voice': 'tiny'}).status_code == 422
    assert put({'persona': '../x', 'voice': 'tiny'}).status_code == 422
    assert put({'language': 'de', 'voice': 'tiny', 'x': 1}).status_code == 422
    assert put({'language': 'de', 'voice': 'tiny'}).json()['de'] == 'tiny'
    assert put({'language': 'en', 'voice': 'echo'}).json()['en'] == 'echo'
    assert put({'persona': 'user-anna', 'voice': 'tiny'}).json()['personas'] == {'user-anna': 'tiny'}
    assert put({'persona': 'user-anna', 'voice': ''}).json()['personas'] == {}
    assert client.get('/api/myai/voice/voices', headers={'x-user': 'bob'}).json()['choice']['de'] == 'thorsten'
    sample = client.post('/api/myai/voice/voices/tiny/sample', headers=ALICE)
    assert sample.status_code == 409 and sample.json()['detail'] == 'Bitte die Stimme zuerst laden.'
    assert client.post('/api/myai/voice/voices/nobody/sample', headers=ALICE).status_code == 404


def test_speech_uses_the_chosen_voice_only_when_checked_and_says_which(tiny, monkeypatch):
    from myai.app import voice, voice_routes

    spoken = []
    monkeypatch.setattr(voice, 'synthesize_live', lambda text, used, cancel=None: spoken.append(used) or b'RIFF')
    client = _client()
    first = client.post('/api/myai/voice/synthesize', json={'text': 'Hallo', 'voice': 'tiny'}, headers=ALICE)
    assert first.headers['x-myai-voice'] == 'thorsten' and spoken == ['thorsten']
    _serve(monkeypatch, CONTENT)
    _load('alice', 'tiny')
    second = client.post('/api/myai/voice/synthesize', json={'text': 'Hallo', 'voice': 'tiny'}, headers=ALICE)
    assert second.headers['x-myai-voice'] == 'tiny' and spoken[-1] == 'tiny'
    assert client.post('/api/myai/voice/voices/tiny/sample', headers=ALICE).headers['x-myai-voice'] == 'tiny'
    assert voice_routes.voice_choices is voice_choices


def test_removing_a_voice_frees_its_folder_and_falls_back(tiny, monkeypatch):
    from myai.app import piper_live

    closed = []
    monkeypatch.setattr(piper_live, 'close_voice', closed.append)
    _serve(monkeypatch, CONTENT)
    _load('alice', 'tiny')
    client = _client()
    assert client.delete('/api/myai/voice/voices/thorsten', headers=ALICE).status_code == 404
    removed = client.delete('/api/myai/voice/voices/tiny', headers=ALICE).json()
    assert closed == ['tiny'] and not (tiny / 'tiny').exists()
    assert next(row for row in removed['voices'] if row['id'] == 'tiny')['installed'] is False
    assert voice_choices.usable('tiny') == 'thorsten'


def test_leftovers_space_reserve_links_and_voices_others_use(tiny, monkeypatch):
    import shutil as shell
    from collections import namedtuple

    from myai.app import piper_live

    monkeypatch.setattr(piper_live, 'close_voice', lambda voice: None)
    # (b) A partial download from an earlier run is removed on the next start.
    tiny.mkdir(parents=True)
    (tiny / '.tiny.part').mkdir()
    (tiny / '.tiny.part' / 'tiny.onnx').write_bytes(b'half')
    voice_choices.tidy()
    assert list(tiny.iterdir()) == []
    # (c) Without room for the voice plus the reserve nothing is loaded.
    Usage = namedtuple('Usage', 'total used free')
    _serve(monkeypatch, CONTENT)
    with monkeypatch.context() as patch:
        patch.setattr(shell, 'disk_usage', lambda path: Usage(0, 0, voice_choices.RESERVE))
        full = _load('alice', 'tiny')
    assert full['download']['state'] == 'failed' and 'zu wenig Speicher' in full['download']['error']
    assert _load('alice', 'tiny')['download']['state'] == 'installed'
    # (e) A voice another person or a personality speaks with is not removed.
    client = _client()
    client.put(
        '/api/myai/voice/choice', content=json.dumps({'language': 'de', 'voice': 'tiny'}), headers={'x-user': 'bob'}
    )
    refused = client.delete('/api/myai/voice/voices/tiny', headers=ALICE)
    assert refused.status_code == 409 and 'andere Person' in refused.json()['detail'] and (tiny / 'tiny').is_dir()
    client.put(
        '/api/myai/voice/choice', content=json.dumps({'language': 'de', 'voice': 'thorsten'}), headers={'x-user': 'bob'}
    )
    client.put('/api/myai/voice/choice', content=json.dumps({'persona': 'user-anna', 'voice': 'tiny'}), headers=ALICE)
    assert client.delete('/api/myai/voice/voices/tiny', headers=ALICE).status_code == 409
    client.put('/api/myai/voice/choice', content=json.dumps({'persona': 'user-anna', 'voice': ''}), headers=ALICE)
    # (a) A linked voice folder is never emptied.
    real = tiny.parent / 'elsewhere'
    tiny.rename(real)
    tiny.symlink_to(real)
    monkeypatch.setattr(voice_choices, 'VOICE_ROOT', tiny)
    linked = client.delete('/api/myai/voice/voices/tiny', headers=ALICE)
    assert linked.status_code == 409 and (real / 'tiny').is_dir()


def test_two_requests_at_once_start_only_one_download(tiny, monkeypatch):
    """Review 3.12.: the job is checked again after the content check ran off the event loop."""
    import time

    _serve(monkeypatch, CONTENT)
    _load('alice', 'tiny')
    started = []

    async def slow_download(job, entry):
        started.append(job.owner)
        await asyncio.sleep(0.3)
        job.state = 'installed'

    def slow_check(voice_id):
        time.sleep(0.1)
        return False  # e.g. a changed file: both requests want to load again

    monkeypatch.setattr(voice_choices, '_download', slow_download)
    monkeypatch.setattr(voice_choices, 'checked', slow_check)

    async def both():
        first = asyncio.create_task(voice_choices.start('alice', 'tiny'))
        await asyncio.sleep(0.05)  # bob asks while alice's check still runs; his ends after her job started
        second = await asyncio.gather(voice_choices.start('bob', 'tiny'), return_exceptions=True)
        await first
        await voice_choices._job.task
        return second[0]

    second = asyncio.run(both())
    assert started == ['alice'] and isinstance(second, RuntimeError), (started, second)
