import asyncio
import json

import pytest
import test_assistant_credentials  # installs the synthetic test environment
from myai import context_usage
from myai.engine import model_context


@pytest.fixture(autouse=True)
def unknown_window(monkeypatch):
    monkeypatch.setattr(model_context, '_context_cache', {})
    monkeypatch.setattr(model_context, '_lookup_known', lambda model: None)
    monkeypatch.setattr('myai.engine.settings.get_setting', lambda key, default=None: default)


def test_unknown_default_is_compaction_target_not_block():
    record = {'base_url': 'https://api.together.xyz/v1', 'model': 'synthetic'}
    # Instructions, tools and a short chat must not start a summary every turn.
    short = context_usage.snapshot([{'role': 'user', 'content': 'x' * 24000}], record)
    assert short['input_budget'] == context_usage.UNKNOWN_WINDOW_TARGET == 32000 and not short['over_budget']
    value = context_usage.snapshot([{'role': 'user', 'content': 'x' * 140000}], record)
    assert value['input_budget'] == 32000 and value['over_budget']
    assert value['context_length'] is None and value['window_source'] == 'unknown'
    assert not value['blocking'] and value['hard_budget'] == 200000
    assert value['hard_budget_source'] == 'auto_hard_max' and value['reason'] is None


def test_real_agent_loop_starts_unknown_api_request(monkeypatch):
    import myai.engine.agent_loop as loop

    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append((candidates, messages, kwargs))
        yield 'data: {"delta":"Antwort"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        return [
            part
            async for part in loop.stream_agent_loop(
                'https://api.together.xyz/v1',
                'synthetic',
                [{'role': 'user', 'content': 'x' * 140000}],
                owner='synthetic',
                max_rounds=1,
            )
        ]

    events = asyncio.run(run())
    usage = next(json.loads(e[6:])['data'] for e in events if '"context_usage"' in e)
    assert usage['input_tokens'] > 32000 and usage['over_budget']
    assert calls and calls[0][0][0][:2] == ('https://api.together.xyz/v1', 'synthetic')
    assert not any('"context_limit"' in e for e in events)


def test_known_window_and_explicit_budget_remain_hard(monkeypatch):
    record = {'base_url': 'https://api.together.xyz/v1', 'model': 'synthetic'}
    monkeypatch.setattr(model_context, '_context_cache', {(record['base_url'], record['model']): (8192, True)})
    value = context_usage.snapshot([{'role': 'user', 'content': 'x' * 15000}], record, max_tokens=4096)
    assert value['input_budget'] == 4096 and value['hard_budget'] == 4096
    assert value['blocking'] and value['reason'] == 'input_budget'
    assert value['hard_budget_source'] == 'model_window'
    monkeypatch.setattr(model_context, '_context_cache', {})
    monkeypatch.setattr(
        'myai.engine.settings.get_setting',
        lambda key, default=None: 3000 if key == 'agent_input_token_budget' else default,
    )
    value = context_usage.snapshot([{'role': 'user', 'content': 'x' * 11000}], record)
    assert value['blocking'] and value['hard_budget'] == 3000
    assert value['hard_budget_source'] == 'configured_budget' and value['reason'] == 'input_budget'
    monkeypatch.setattr(model_context, '_context_cache', {(record['base_url'], record['model']): (4096, True)})
    value = context_usage.snapshot([{'role': 'user', 'content': 'x' * 11000}], record, max_tokens=2048)
    assert value['hard_budget'] == 2048 and value['hard_budget_source'] == 'model_window'


def test_unknown_auto_hard_max_is_enforced(monkeypatch):
    monkeypatch.setattr(
        'myai.engine.settings.get_setting',
        lambda key, default=None: 7000 if key == 'agent_input_token_hard_max' else default,
    )
    record = {'base_url': 'https://api.together.xyz/v1', 'model': 'synthetic'}
    value = context_usage.snapshot([{'role': 'user', 'content': 'x' * 24000}], record)
    assert value['blocking'] and value['hard_budget'] == 7000
    assert value['reason'] == 'hard_max' and value['context_length'] is None


def test_ollama_unknown_window_still_blocks(monkeypatch):
    import myai.engine.agent_loop as loop

    calls = []

    async def model(*args, **kwargs):
        calls.append(True)
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        return [
            part
            async for part in loop.stream_agent_loop(
                'http://127.0.0.1:11434/api',
                'synthetic',
                [{'role': 'user', 'content': 'Hallo'}],
                owner='synthetic',
                max_rounds=1,
            )
        ]

    events = asyncio.run(run())
    limit = next(json.loads(e[6:])['data'] for e in events if '"context_limit"' in e)
    assert not calls and limit['blocking'] and limit['reason'] == 'window_unknown'


def test_override_is_scoped_and_reset():
    record = {'base_url': 'https://api.together.xyz/v1', 'model': 'one', 'provider': 'together'}
    token = context_usage.window_override.set({**record, 'context_window': 8192})
    try:
        assert context_usage.window_info(record) == (8192, 'user_setting')
        assert context_usage.window_info({**record, 'model': 'two'}) == (None, 'unknown')
        assert context_usage.window_info({**record, 'provider': 'other'}) == (None, 'unknown')
    finally:
        context_usage.window_override.reset(token)
    assert context_usage.window_info(record) == (None, 'unknown')


@pytest.mark.parametrize('delegation,is_specialist', [(False, False), (True, False), (False, True)])
def test_web_schema_names_only_available_research_tool(monkeypatch, delegation, is_specialist):
    import myai.engine.agent_loop as loop
    from myai.assistant_context import web_request, specialist_request, specialist_mode

    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append((kwargs['tools'], messages))
        yield 'data: {"delta":"Antwort"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        web = web_request.set({'enabled': True, 'owner': 'synthetic'})
        specialist = specialist_request.set(
            {'active': True, 'roles': {'research': {'model': 'synthetic', 'provider': 'together'}}}
            if delegation
            else None
        )
        mode = specialist_mode.set(is_specialist)
        try:
            return [
                e
                async for e in loop.stream_agent_loop(
                    'https://api.together.xyz/v1',
                    'synthetic',
                    [{'role': 'user', 'content': 'Hallo'}],
                    owner='synthetic',
                    max_rounds=1,
                )
            ]
        finally:
            specialist_mode.reset(mode)
            specialist_request.reset(specialist)
            web_request.reset(web)

    asyncio.run(run())
    schemas = {s['function']['name']: s['function'] for s in calls[0][0]}
    assert {'web_search', 'web_fetch'} <= schemas.keys()
    search_description = schemas['web_search']['description']
    fetch_description = schemas['web_fetch']['description']
    assert 'trigger_research' not in search_description + fetch_description
    assert ('delegate_task' in search_description) == delegation
    assert 'deep_research' not in search_description
    assert 'source_id' in fetch_description and 'delegate_task' not in fetch_description
    system = ' '.join(m['content'] for m in calls[0][1] if m['role'] == 'system')
    assert 'trigger_research' not in system and 'Deep Research sidebar' not in system
    assert 'time_filter' in schemas['web_search']['parameters']['properties']
    assert ('delegate_task' in system) == delegation
    assert 'role deep_research' not in system
