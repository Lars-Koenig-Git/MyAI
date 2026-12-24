import asyncio
import json

import pytest

from test_assistant_credentials import database, request, save
from myai import assistant, model_roles, run_lifecycle
import myai.api.prefs_routes as prefs
import myai.engine.agent_loop as loop


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


def test_main_role_model_is_used_without_mutating_provider_default(monkeypatch, database):
    save('alice', 'openai', 'provider-default', 'synthetic')
    selected = {'provider': 'openai', 'model': 'selected-main', 'base_url': 'https://api.openai.com/v1'}
    asyncio.run(model_roles.set_model_roles(request('alice', {'roles': {'main': selected}})))
    seen = []

    async def fake(url, model, messages, **kwargs):
        seen.append(model)
        yield 'data: {"delta":"Fertig"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', fake)

    async def run():
        response = await assistant.chat(request('alice', {**selected, 'model_role': 'main', 'message': 'Hallo'}))
        chunks = [chunk async for chunk in response.body_iterator]
        created = await assistant.create_session(
            request('alice', {**selected, 'model_role': 'main', 'name': 'Persona'})
        )
        assert created['model'] == 'selected-main'
        return chunks

    assert 'Fertig' in ''.join(asyncio.run(run()))
    assert seen == ['selected-main']
    assert assistant.read_provider('alice', 'openai')['model'] == 'provider-default'


def test_stale_picker_and_legacy_chat_targets_are_rejected(database):
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://a.example/v1', 'model': 'first'})
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://b.example/v1', 'model': 'second'})
    with pytest.raises(Exception) as exc:
        assistant._save('alice', {'provider': 'custom', 'model': 'first', 'expected_base_url': 'https://a.example/v1'})
    assert exc.value.status_code == 409
    with pytest.raises(Exception) as exc:
        asyncio.run(
            assistant.chat(
                request(
                    'alice',
                    {
                        'provider': 'custom',
                        'model': 'first',
                        'base_url': 'https://a.example/v1',
                        'message': 'Nicht an den neuen Host senden',
                    },
                )
            )
        )
    assert exc.value.status_code == 409
    assert assistant.read_provider('alice', 'custom')['model'] == 'second'


def test_provider_delete_and_recreate_does_not_revive_role(database):
    save('alice', 'openai', 'main', 'synthetic')
    asyncio.run(
        model_roles.set_model_roles(
            request(
                'alice',
                {
                    'roles': {
                        'research': {'provider': 'openai', 'model': 'research', 'base_url': 'https://api.openai.com/v1'}
                    }
                },
            )
        )
    )
    assistant.delete_provider('openai', request('alice'))
    save('alice', 'openai', 'main', 'replacement')
    assert model_roles.resolve_role('alice', 'research') is None
    assert not model_roles.get_model_roles(request('alice'))['roles']['research']['ready']


def test_timeout_ends_stream_and_keeps_started_action_truthful(monkeypatch, database):
    save('alice', 'openai', 'main', 'synthetic')
    monkeypatch.setattr(run_lifecycle, 'IDLE_SECONDS', 0.02)
    closed = []

    async def fake(*args, **kwargs):
        try:
            yield 'data: {"type":"tool_start","tool":"manage_todos","command":"synthetic action","round":1}\n\n'
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(loop, 'stream_agent_loop', fake)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'synthetic'}))
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    assert any('15 Minuten' in event.get('error', '') for event in events)
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    history = assistant.session_history(sid, request('alice'))['messages']
    assert history[-1]['metadata']['tool_events'][0]['status'] == 'started'
    assert 'Das Ergebnis einer begonnenen Aktion ist noch unbekannt.' in history[-1]['content']
    assert closed and not run_lifecycle._active and not assistant._active_sessions
