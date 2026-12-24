"""Local model list and fit (L1); synthetic devices, no network."""

import asyncio
import json
import re

import pytest

import test_assistant_credentials  # noqa: F401  prepare the synthetic import settings
from assistant_patch import patch_assistant
from test_assistant_credentials import database  # noqa: F401  isolated endpoints for main-model checks
from myai import local_models  # noqa: E402

GB = local_models.GB


def phone(memory):
    return {'platform': 'android', 'memory_bytes': memory, 'available_bytes': None, 'gpu_name': None, 'gpu_bytes': None}


def pc(memory, gpu=None):
    return {
        'platform': 'desktop',
        'memory_bytes': memory,
        'available_bytes': None,
        'gpu_name': 'RTX Test' if gpu else None,
        'gpu_bytes': gpu,
    }


def rating(model_id, info):
    return local_models.fit(local_models.BY_ID[model_id], info)[0]


def test_catalog_files_are_pinned_exactly():
    for model in local_models.CATALOG:
        assert model.phone or model.ollama
        if model.phone:
            assert re.fullmatch(r'[0-9a-f]{40}', model.phone.revision)
            assert re.fullmatch(r'[0-9a-f]{64}', model.phone.sha256) and model.phone.size > 100_000_000
            assert model.phone.filename.endswith('.gguf') and '/' not in model.phone.filename
        assert model.license == 'Apache-2.0'


def test_a_phone_like_the_s21_gets_honest_ratings():
    s21 = phone(8 * GB)
    # S21 test 3.12.: Qwen3 1.7B took 43–85 s per answer; no phone model is „schnell“ there.
    assert local_models.fit(local_models.BY_ID['qwen3-1.7b'], s21) == (
        'slow',
        'Langsam auf diesem Handy: etwa 1 Minute je Antwort (geschätzt).',
    )
    assert rating('qwen2.5-1.5b', s21) == 'slow'
    assert rating('qwen3-4b', s21) == 'slow'
    assert rating('bonsai-4b', s21) == 'slow'  # the phone engine is llama.cpp b11556 (L1)
    assert rating('bonsai-8b', s21) == 'slow'
    assert not any('Schnell' in model.good_for or 'Bit' in model.note for model in local_models.CATALOG)
    assert rating('qwen3-8b', s21) == 'missing'  # PC only
    small = phone(4 * GB)
    assert rating('qwen3-4b', small) == 'too_big'


def test_measured_answers_on_this_phone_replace_the_estimate():
    s21 = {**phone(8 * GB), 'measured': {'qwen3-1.7b': 12.0, 'qwen2.5-1.5b': 130.0}}
    assert local_models.fit(local_models.BY_ID['qwen3-1.7b'], s21) == (
        'good',
        'Passt gut zu diesem Handy: etwa 10 Sekunden je Antwort (gemessen).',
    )
    assert local_models.fit(local_models.BY_ID['qwen2.5-1.5b'], s21)[1] == (
        'Langsam auf diesem Handy: etwa 2 Minuten je Antwort (gemessen).'
    )


def test_a_pc_with_and_without_graphics_card():
    assert rating('qwen3-14b', pc(12 * GB)) == 'too_big'
    assert rating('qwen3-8b', pc(16 * GB)) == 'slow'
    assert rating('qwen3-8b', pc(16 * GB, gpu=12 * GB)) == 'good'
    assert rating('bonsai-2.5-27b', pc(32 * GB, gpu=12 * GB)) == 'good'
    assert rating('qwen3-4b', pc(16 * GB)) == 'good'


def test_the_list_hides_what_this_device_cannot_use(monkeypatch):
    monkeypatch.setattr(local_models, 'device', lambda: phone(8 * GB))
    result = asyncio.run(local_models.local_models(owner='alice'))
    ids = [item['id'] for item in result['models']]
    assert 'qwen3-8b' not in ids and ids[0] == 'qwen2.5-1.5b'
    assert 'Cloudmodelle' in result['hint']


@pytest.mark.parametrize('line', ['RTX 4070, 12282', 'bad line'])
def test_nvidia_output_is_parsed_strictly(monkeypatch, line):
    monkeypatch.setattr(local_models.shutil, 'which', lambda name, path=None: '/usr/bin/nvidia-smi')

    class Done:
        stdout = line + '\n'

    monkeypatch.setattr(local_models.subprocess, 'run', lambda *a, **k: Done())
    name, size = local_models._nvidia()
    assert (name, size) == (('RTX 4070', 12282 * 1024**2) if ',' in line else (None, None))


def test_nvidia_smi_is_found_at_the_drivers_place_outside_the_shortened_path(monkeypatch, tmp_path):
    # Funktionsprüfung 3.12.: under WSL nvidia-smi lies in /usr/lib/wsl/lib, MyAI's PATH misses it.
    program = tmp_path / 'nvidia-smi'
    program.write_text('')
    program.chmod(0o755)
    used = []

    class Done:
        stdout = 'NVIDIA GeForce RTX 4070 Laptop GPU, 8188\n'

    monkeypatch.setenv('PATH', str(tmp_path / 'nothing'))
    monkeypatch.setattr(local_models, '_nvidia_places', lambda: (str(tmp_path / 'missing'), str(program)))
    monkeypatch.setattr(local_models.subprocess, 'run', lambda command, **k: used.append(command[0]) or Done())
    assert local_models._nvidia() == ('NVIDIA GeForce RTX 4070 Laptop GPU', 8188 * 1024**2)
    assert used == [str(program)]
    program.chmod(0o644)
    assert local_models._nvidia() == (None, None)


def test_pc_loads_and_uses_models_through_ollama(monkeypatch, tmp_path, database):
    import httpx
    from fastapi import HTTPException
    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))

    state = {'installed': ['qwen2.5:1.5b'], 'deleted': [], 'saved': []}

    class Response:
        def __init__(self, data, status=200):
            self.data, self.status_code = data, status

        def json(self):
            return self.data

    async def ollama(method, path, body=None, timeout=3.0):
        if path == '/api/version':
            return Response({'version': '0.20.0'})
        if path == '/api/tags':
            return Response({'models': [{'name': name} for name in state['installed']]})
        assert method == 'DELETE' and path == '/api/delete'
        state['deleted'].append(body['model'])
        return Response({})

    lines = [
        '{"status":"pulling manifest"}',
        '{"status":"downloading","digest":"sha256:a","total":100,"completed":40}',
        '{"status":"downloading","digest":"sha256:a","total":100,"completed":100}',
        '{"status":"success"}',
    ]

    def serve(request):
        assert str(request.url) == 'http://127.0.0.1:11434/api/pull'
        assert json.loads(request.content) == {'model': 'qwen3:4b', 'stream': True}
        state['installed'].append('qwen3:4b')
        return httpx.Response(200, content='\n'.join(lines).encode())

    actual = httpx.AsyncClient
    monkeypatch.setattr(local_models, '_ollama', ollama)
    monkeypatch.setattr(
        local_models.httpx, 'AsyncClient', lambda **kw: actual(transport=httpx.MockTransport(serve), **kw)
    )
    monkeypatch.setattr(local_models, 'device', lambda: pc(16 * GB))
    monkeypatch.setattr(local_models, '_pull', None)
    import myai.assistant as assistant

    patch_assistant(monkeypatch, '_save', lambda owner, settings: state['saved'].append((owner, settings)))
    selected = {'tag': 'qwen2.5:1.5b'}
    monkeypatch.setattr(local_models, '_selected_tag', lambda owner: selected['tag'])

    async def flow():
        listed = await local_models.local_models(owner='alice')
        by_id = {item['id']: item for item in listed['models']}
        assert listed['runtime']['ollama'] and by_id['qwen2.5-1.5b']['installed'] and by_id['qwen2.5-1.5b']['selected']
        assert not by_id['qwen3-4b']['installed']
        started = await local_models.pull(local_models.Choice(model='qwen3-4b'), owner='alice')
        assert started['state'] == 'downloading'
        await local_models._pull.task
        assert local_models._pull_status('alice')['state'] == 'installed'
        assert local_models._pull_status('alice')['completed_bytes'] == 100
        # L1b: with no other working model it becomes the chat model at once.
        used = await local_models.use(local_models.Choice(model='qwen3-4b'), owner='alice')
        assert used == {'selected': 'qwen3-4b', 'main': True}
        try:
            await local_models.remove('qwen2.5-1.5b', owner='alice')
        except HTTPException as error:
            assert error.status_code == 409  # still the chosen one
        selected['tag'] = 'qwen3:4b'
        assert await local_models.remove('qwen2.5-1.5b', owner='alice') == {'removed': 'qwen2.5-1.5b'}

    asyncio.run(flow())
    assert state['saved'] == [
        ('alice', {'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': 'qwen3:4b'})
    ]
    assert state['deleted'] == ['qwen2.5:1.5b']
    prefs = prefs_routes._load_for_user('alice')
    assert prefs['myai_model_roles']['main'] == {
        'provider': 'local',
        'model': 'qwen3:4b',
        'base_url': 'http://127.0.0.1:11434/api',
    }
    # The chat needs a known window for Ollama; MyAI sends it as num_ctx.
    assert list(prefs['myai_context_windows'].values()) == [local_models.OLLAMA_WINDOW]


def test_without_ollama_the_pc_says_so(monkeypatch):
    from fastapi import HTTPException

    async def missing():
        return None

    monkeypatch.setattr(local_models, 'ollama_state', missing)
    monkeypatch.setattr(local_models, '_pull', None)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(local_models.pull(local_models.Choice(model='qwen3-4b'), owner='alice'))
    assert refused.value.status_code == 409 and 'Ollama' in refused.value.detail


def test_something_else_on_the_ollama_port_is_not_ollama(monkeypatch):
    class Response:
        content = b'[]'

        def json(self):
            return []

    async def other(method, path, body=None, timeout=3.0):
        return Response()

    monkeypatch.setattr(local_models, '_ollama', other)
    assert asyncio.run(local_models.ollama_state()) is None


def test_ollama_addresses_are_recognised_however_written():
    assert local_models._is_ollama('http://localhost:11434/api')
    assert local_models._is_ollama('http://127.0.0.1:11434')
    assert not local_models._is_ollama('http://127.0.0.1:1234/v1')


def test_a_model_for_a_newer_engine_waits(monkeypatch):
    from myai import local_models

    monkeypatch.setattr(local_models, 'PHONE_ENGINE', 9000)
    assert rating('bonsai-4b', phone(8 * GB)) == 'later'
