"""Isolated adversarial checks for manually bound context windows."""

import asyncio
import json

import httpx
import pytest

from test_assistant_credentials import database, request
import myai.assistant as assistant
from myai.context_usage import window_info, window_override, target_key


@pytest.fixture
def isolated(database, monkeypatch, tmp_path):
    import myai.api.prefs_routes as prefs

    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    return database


def set_provider(owner, provider, model, url):
    assistant._save(owner, {'provider': provider, 'model': model, 'base_url': url, 'api_key': 'synthetic'})


def set_window(owner, provider, tokens):
    return asyncio.run(assistant.set_context_window(request(owner, {'provider': provider, 'tokens': tokens})))


def status(owner, provider):
    return asyncio.run(assistant.context_status(request(owner, {'provider': provider})))


def test_manual_window_owner_provider_model_and_endpoint_isolation(isolated):
    address = 'http://127.0.0.1:11434/api'
    for owner in ('alice', 'bob'):
        for provider in ('local', 'custom'):
            set_provider(owner, provider, 'synthetic-model', address)
    set_window('alice', 'local', 8192)
    assert status('alice', 'local')['window_setting'] == 8192
    assert status('alice', 'local')['context_length'] == 8192
    assert status('alice', 'custom')['window_setting'] == 0
    assert status('bob', 'local')['window_setting'] == 0
    set_window('alice', 'custom', 16384)
    assert status('alice', 'local')['window_setting'] == 8192
    assert status('alice', 'custom')['window_setting'] == 16384
    set_provider('alice', 'local', 'synthetic-other', address)
    assert status('alice', 'local')['window_setting'] == 0
    set_provider('alice', 'local', 'synthetic-model', 'http://127.0.0.1:11435/api')
    assert status('alice', 'local')['window_setting'] == 0
    set_provider('alice', 'local', 'synthetic-model', address)
    assert status('alice', 'local')['window_setting'] == 8192
    set_window('alice', 'local', 0)
    assert status('alice', 'local')['window_setting'] == 0
    assert status('alice', 'custom')['window_setting'] == 16384


def test_concurrent_override_tasks_do_not_cross_or_survive():
    async def exercise():
        a = {'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': 'm', 'context_window': 8192}
        b = {**a, 'provider': 'custom', 'context_window': 16384}

        async def one(record, other):
            token = window_override.set(record)
            try:
                await asyncio.sleep(0)
                anonymous = {'base_url': record['base_url'], 'model': record['model']}
                assert window_info(anonymous) == (record['context_window'], 'user_setting')
                assert target_key(anonymous) == target_key(record)
                # An explicit different provider must never inherit this task's value.
                assert window_info({k: v for k, v in other.items() if k != 'context_window'}) == (None, 'unknown')
            finally:
                window_override.reset(token)
            assert window_override.get() is None

        await asyncio.gather(one(a, b), one(b, a))
        assert window_override.get() is None

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ('size', 'model', 'purpose', 'expected_think'),
    [
        (8192, 'm', None, None),
        (128000, 'm', None, None),
        (8192, 'qwen3.5:4b', 'myai_context_summary', False),
        (8192, 'qwen3.5:4b', None, None),
        # „Automatisch lernen“: a thinking model is asked not to think, any other is left as it is.
        (8192, 'qwen3:8b', 'upkeep', False),
        (8192, 'm', 'upkeep', None),
    ],
)
def test_native_ollama_receives_explicit_window_without_probe(monkeypatch, size, model, purpose, expected_think):
    import myai.engine.llm_core as llm
    import myai.engine.model_egress as egress

    monkeypatch.setattr(egress, 'authorize_model_request', lambda *args, **kwargs: None)
    monkeypatch.setattr(llm, '_is_host_dead', lambda *_: False)
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, text=json.dumps({'message': {'content': 'OK'}, 'done': True}) + '\n')

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            monkeypatch.setattr(llm, '_get_http_client', lambda: client)
            token = window_override.set(
                {'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': model, 'context_window': size}
            )
            quiet = llm.without_thinking_request.set(purpose == 'upkeep')
            try:
                return [
                    chunk
                    async for chunk in llm._stream_llm_inner(
                        'http://127.0.0.1:11434/api',
                        model,
                        [{'role': 'user', 'content': 'hi'}],
                        prompt_type=None if purpose == 'upkeep' else purpose,
                    )
                ]
            finally:
                llm.without_thinking_request.reset(quiet)
                window_override.reset(token)

    chunks = asyncio.run(run())
    assert len(seen) == 1 and seen[0]['options']['num_ctx'] == size
    assert seen[0].get('think') is expected_think
    assert any('OK' in chunk for chunk in chunks)


def test_native_ollama_missing_window_fails_before_transport(monkeypatch):
    import myai.engine.llm_core as llm

    monkeypatch.setattr(llm, '_get_http_client', lambda: pytest.fail('unexpected transport'))

    async def run():
        token = window_override.set({'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': 'm'})
        try:
            return [
                chunk
                async for chunk in llm._stream_llm_inner(
                    'http://127.0.0.1:11434/api', 'm', [{'role': 'user', 'content': 'hi'}]
                )
            ]
        finally:
            window_override.reset(token)

    chunks = asyncio.run(run())
    assert len(chunks) == 1 and chunks[0].startswith('event: error')
    assert 'Modellfenster' in chunks[0]
