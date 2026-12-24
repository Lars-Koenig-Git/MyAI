import asyncio
import json

from test_assistant_credentials import database, request, save
import myai.assistant as assistant


def test_native_memory_turn_persists_in_existing_brain_and_records_tool(monkeypatch, tmp_path, database):
    import myai.api.prefs_routes as prefs
    import myai.engine.constants as constants
    import myai.engine.ai_interaction as interaction
    import myai.engine.agent_loop as loop
    from myai.engine.memory import MemoryManager
    from myai.memory_access import memory_authority

    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    monkeypatch.setattr(constants, 'MEMORY_FILE', str(tmp_path / 'memory.json'))
    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(interaction, '_memory_manager', manager)
    save('alice', 'openai', 'synthetic', 'synthetic-key')
    calls = []
    active_authorities = []

    async def model(candidates, messages, **kwargs):
        calls.append(kwargs)
        active_authorities.append(memory_authority.get())
        if len(calls) == 1:
            assert any(s['function']['name'] == 'manage_memory' for s in kwargs['tools'])
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [
                            {
                                'id': 'remember',
                                'name': 'manage_memory',
                                'arguments': json.dumps(
                                    {
                                        'action': 'add',
                                        'text': 'Ich mag Quasarviolett.',
                                        'source_excerpt': 'Ich mag Quasarviolett.',
                                    }
                                ),
                            }
                        ],
                    }
                )
                + '\n\n'
            )
        else:
            yield 'data: {"delta":"Ich habe deine Vorliebe gespeichert."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {'provider': 'openai', 'message': 'Merke dir: Ich mag Quasarviolett.', 'context': {'memories': False}},
            )
        )
        chunks = [chunk async for chunk in response.body_iterator]
        assert memory_authority.get() is None
        return [json.loads(c[6:]) for c in chunks if c.startswith('data: {')]

    events = asyncio.run(run())
    assert len(calls) == 2
    assert manager.load(owner='bob') == []
    saved = manager.load(owner='alice')
    assert len(saved) == 1 and saved[0]['text'] == 'Ich mag Quasarviolett.'
    assert all(a['active'] is False for a in active_authorities)
    assert any(
        e.get('type') == 'tool_output' and e.get('tool') == 'manage_memory' and e.get('exit_code') == 0 for e in events
    )
    sid = next(e['session_id'] for e in events if 'session_id' in e)
    stored = assistant._history('alice', sid, include_metadata=True)
    tool = stored[-1]['metadata']['tool_events'][0]
    assert tool['tool'] == 'manage_memory' and tool['status'] == 'completed'
    assert tool['exit_code'] == 0


def test_disconnected_turn_revokes_memory_authority(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from myai.memory_access import memory_authority

    save('alice', 'openai', 'synthetic', 'synthetic-key')
    authorities = []

    async def fake(*args, **kwargs):
        authorities.append(memory_authority.get())
        yield 'data: {"delta":"Ein Anfang."}\n\n'
        await asyncio.Future()

    monkeypatch.setattr(loop, 'stream_agent_loop', fake)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Hallo'}))
        async for chunk in response.body_iterator:
            if 'delta' in chunk:
                break
        await response.body_iterator.aclose()
        assert memory_authority.get() is None

    asyncio.run(run())
    assert authorities and all(not a['active'] for a in authorities)


def test_switch_revocation_during_native_model_response_blocks_write(monkeypatch, tmp_path, database):
    import myai.api.prefs_routes as prefs
    import myai.engine.ai_interaction as interaction
    import myai.engine.agent_loop as loop
    from myai.engine.memory import MemoryManager

    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(interaction, '_memory_manager', manager)
    save('alice', 'openai', 'synthetic', 'synthetic-key')
    calls = 0

    async def model(candidates, messages, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            prefs._save_for_user('alice', {'myai_memory_writes': False})
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [
                            {
                                'id': 'revoked',
                                'name': 'manage_memory',
                                'arguments': json.dumps(
                                    {'action': 'add', 'text': 'Ich mag Tee.', 'source_excerpt': 'Ich mag Tee.'}
                                ),
                            }
                        ],
                    }
                )
                + '\n\n'
            )
        else:
            yield 'data: {"delta":"Merken ist ausgeschaltet."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Merke dir: Ich mag Tee.'}))
        return [json.loads(c[6:]) async for c in response.body_iterator if c.startswith('data: {')]

    events = asyncio.run(run())
    assert manager.load_all() == []
    assert any(
        e.get('type') == 'tool_output' and e.get('tool') == 'manage_memory' and e.get('exit_code') == 1 for e in events
    )
