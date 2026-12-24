import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from test_assistant_credentials import database, request, save
import myai.assistant as assistant
import myai.model_roles as roles
import myai.specialists as specialists
from myai.assistant_context import approved_model, specialist_mode, specialist_request, web_request
import myai.api.prefs_routes as prefs
import myai.engine.agent_loop as loop


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


def set_role(role, selection):
    if selection is not None:
        record = assistant.read_provider('alice', selection['provider'])
        selection = {**selection, 'base_url': record['base_url']}
    return asyncio.run(roles.set_model_roles(request('alice', {'roles': {role: selection}})))


def test_actual_agent_delegation_returns_sources_and_isolates_context(monkeypatch, database):
    save('alice', 'openai', 'main-model', 'synthetic-key')
    set_role('research', {'provider': 'openai', 'model': 'research-model'})
    calls = []

    async def fake_model(candidates, messages, **kwargs):
        calls.append((copy.deepcopy(candidates), copy.deepcopy(messages), copy.deepcopy(kwargs.get('tools') or [])))
        n = len(calls)
        if n == 1:
            call = {
                'id': 'delegate',
                'name': 'delegate_task',
                'arguments': json.dumps({'role': 'research', 'task': 'Finde öffentliche Fakten über Segelboote'}),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        elif n == 2:
            call = {'id': 'find', 'name': 'web_search', 'arguments': json.dumps({'query': 'Segelboote'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        elif n == 3:
            yield 'data: {"delta":"Rechercheergebnis mit Quelle."}\n\n'
        else:
            yield 'data: {"delta":"Die Recherche ergab ein Ergebnis."}\n\n'
        yield 'data: [DONE]\n\n'

    async def fake_execute(block, **kwargs):
        assert block.tool_type == 'web_search'
        sources = [{'title': 'Quelle', 'url': 'https://example.invalid/article'}]
        return ('web_search', {'output': 'Auszug\n\n<!-- SOURCES:' + json.dumps(sources) + ' -->', 'exit_code': 0})

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(loop, 'execute_tool_block', fake_execute)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': 'Private Vorgeschichte und Frage zu Segelbooten',
                    'context': {'web': True},
                },
            )
        )
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())
    events = [json.loads(c[6:]) for c in chunks if c.startswith('data: {')]
    assert len(calls) == 4, events
    main_tools = {x['function']['name'] for x in calls[0][2]}
    research_tools = {x['function']['name'] for x in calls[1][2]}
    assert 'delegate_task' in main_tools
    assert research_tools == {'web_search', 'web_fetch'}
    assert 'research-model' in json.dumps(calls[1][0])
    assert 'main-model' in json.dumps(calls[0][0])
    assert 'Private Vorgeschichte' not in json.dumps(calls[1][1])
    assert 'Finde öffentliche Fakten über Segelboote' in json.dumps(calls[1][1], ensure_ascii=False)
    assert 'Rechercheergebnis mit Quelle.' in json.dumps(calls[3][1], ensure_ascii=False)
    assert any(
        e.get('type') == 'web_sources' and e['data'][0]['url'] == 'https://example.invalid/article' for e in events
    )
    assert 'Die Recherche ergab ein Ergebnis.' in ''.join(e.get('delta', '') for e in events)
    assert assistant.read_provider('alice', 'openai')['model'] == 'main-model'


@pytest.mark.parametrize('change', ['model', 'key', 'target', 'missing'])
def test_changed_snapshot_rejected_before_child_starts(monkeypatch, database, change):
    assistant._save(
        'alice', {'provider': 'custom', 'base_url': 'https://a.example/v1', 'model': 'main', 'api_key': 'synthetic'}
    )
    set_role('research', {'provider': 'custom', 'model': 'research'})
    original = roles.resolve_role('alice', 'research')
    if change == 'model':
        set_role('research', {'provider': 'custom', 'model': 'different'})
    elif change == 'key':
        assistant._save('alice', {'provider': 'custom', 'api_key': 'rotated'}, checked_key=True)
    elif change == 'target':
        assistant._save('alice', {'provider': 'custom', 'base_url': 'https://b.example/v1'})
    else:
        set_role('research', None)

    async def forbidden(*args, **kwargs):
        raise AssertionError('child must not start')
        yield

    monkeypatch.setattr(loop, 'stream_agent_loop', forbidden)

    async def run():
        t1 = approved_model.set(('https://a.example/v1', 'main'))
        t2 = specialist_request.set({'owner': 'alice', 'active': True, 'roles': {'research': original}})
        t3 = web_request.set({'enabled': True, 'active': True, 'owner': 'alice'})
        try:
            return await specialists.execute(
                SimpleNamespace(content=json.dumps({'role': 'research', 'task': 'synthetic'})), owner='alice'
            )
        finally:
            web_request.reset(t3)
            specialist_request.reset(t2)
            approved_model.reset(t1)

    desc, result = asyncio.run(run())
    assert result['exit_code'] == 1
    assert 'geändert' in result['error']


def test_recursion_and_unconfigured_role_denied(database):
    save('alice', 'openai', 'main', 'synthetic')

    async def run():
        t1 = approved_model.set(('https://api.openai.com/v1', 'main'))
        t2 = specialist_request.set({'owner': 'alice', 'active': True, 'roles': {}})
        try:
            block = SimpleNamespace(content=json.dumps({'role': 'research', 'task': 'test'}))
            assert (await specialists.execute(block, owner='alice'))[1]['exit_code'] == 1
            t3 = specialist_mode.set('research')
            try:
                assert 'delegate_task' not in specialists.allowed_tools()
                assert (await specialists.execute(block, owner='alice'))[1]['exit_code'] == 1
            finally:
                specialist_mode.reset(t3)
        finally:
            specialist_request.reset(t2)
            approved_model.reset(t1)

    asyncio.run(run())


@pytest.mark.parametrize('role', ['research', 'deep_research'])
def test_revoked_web_request_cannot_start_research_helper(monkeypatch, database, role):
    from myai import context_preferences
    from myai.assistant_context import WEB_DISABLED, WEB_PREFERENCE

    save('alice', 'openai', 'main', 'synthetic')
    snapshot = roles.resolve_role('alice', role, chat_model=assistant.read_provider('alice', 'openai'))

    async def run():
        mt = approved_model.set(('https://api.openai.com/v1', 'main'))
        st = specialist_request.set({'owner': 'alice', 'active': True, 'roles': {role: snapshot}})
        turn = {'owner': 'alice', 'enabled': True, 'active': True}
        wt = web_request.set(turn)
        try:
            assert {'web_search', 'web_fetch'} <= specialists.allowed_tools()
            await context_preferences.set_preference(WEB_PREFERENCE, request('alice', {'value': False}))
            turn['active'] = False  # The run registry also revokes copies held by workers.
            await context_preferences.set_preference(WEB_PREFERENCE, request('alice', {'value': True}))
            assert not specialists.allowed_tools() & {'web_search', 'web_fetch', 'delegate_task'}
            monkeypatch.setattr(
                roles, 'resolve_role', lambda *a, **kw: pytest.fail('revoked helper resolved its model')
            )
            block = SimpleNamespace(content=json.dumps({'role': role, 'task': 'Recherche'}))
            _, result = await specialists.execute(block, owner='alice')
            assert result == {'error': WEB_DISABLED, 'exit_code': 1}
        finally:
            web_request.reset(wt)
            specialist_request.reset(st)
            approved_model.reset(mt)

    asyncio.run(run())


def test_stop_propagates_to_child_and_cleans_registry(monkeypatch, database):
    from myai import run_lifecycle

    save('alice', 'openai', 'main', 'synthetic')
    set_role('research', {'provider': 'openai', 'model': 'research'})

    async def run():
        entered, closed = asyncio.Event(), asyncio.Event()
        seen = []
        calls = 0

        async def fake_model(candidates, messages, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                call = {
                    'id': 'delegate',
                    'name': 'delegate_task',
                    'arguments': json.dumps({'role': 'research', 'task': 'Recherche'}),
                }
                yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
                yield 'data: [DONE]\n\n'
            else:
                try:
                    entered.set()
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Recherche'}))

        async def consume():
            async for chunk in response.body_iterator:
                if chunk.startswith('data: {'):
                    seen.append(json.loads(chunk[6:]))

        task = asyncio.create_task(consume())
        await asyncio.wait_for(entered.wait(), 3)
        sid = next(e['run_id'] for e in seen if e.get('type') == 'run_started')
        token = next(e['run_token'] for e in seen if e.get('type') == 'run_started')
        assert not (await assistant.stop_session(sid, request('bob', {'run_token': token})))['stopped']
        assert (await assistant.stop_session(sid, request('alice', {'run_token': token})))['stopped']
        await asyncio.wait_for(task, 3)
        assert closed.is_set()
        assert not run_lifecycle._active
        assert any('Antwort gestoppt' in e.get('error', '') for e in seen)

    asyncio.run(run())


def _research(monkeypatch, *chunks):
    """What the research helper hands back after these events of its own run."""
    save('alice', 'openai', 'main', 'synthetic')
    set_role('research', {'provider': 'openai', 'model': 'research'})
    snapshot = roles.resolve_role('alice', 'research')
    options = {}

    async def fake_stream(*args, **kwargs):
        options.update(kwargs)
        for chunk in chunks:
            yield chunk if isinstance(chunk, str) else 'data: ' + json.dumps(chunk) + '\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', fake_stream)

    async def run():
        model_token = approved_model.set(('https://api.openai.com/v1', 'main'))
        role_token = specialist_request.set({'owner': 'alice', 'active': True, 'roles': {'research': snapshot}})
        web_token = web_request.set({'owner': 'alice', 'active': True, 'enabled': True})
        try:
            return await specialists.execute(
                SimpleNamespace(content=json.dumps({'role': 'research', 'task': 'Recherche'})), owner='alice'
            )
        finally:
            web_request.reset(web_token)
            specialist_request.reset(role_token)
            approved_model.reset(model_token)

    return asyncio.run(run())[1], options


DONE = 'data: [DONE]\n\n'
CUT_OFF = 'event: error\ndata: {"code":"incomplete_output","finish_reason":"length"}\n\n'
SOURCES = {'type': 'web_sources', 'data': [{'title': 'Ordnung', 'url': 'https://uni.example/ordnung'}]}


@pytest.mark.parametrize(
    'ending',
    [
        [{'type': 'budget_exceeded'}, {'delta': 'Drei Gutachten sind nötig.'}, DONE],
        [{'type': 'rounds_exhausted'}, {'delta': 'Drei Gutachten sind nötig.'}, DONE],
        [{'type': 'model_failed', 'reason': {'status': 429}}, {'delta': 'Drei Gutachten sind nötig.'}, DONE],
        [{'delta': 'Drei Gutachten sind nötig.'}, CUT_OFF],
    ],
)
def test_research_at_a_limit_hands_back_what_it_found(monkeypatch, database, ending):
    result, options = _research(monkeypatch, SOURCES, *ending)
    assert result['exit_code'] == 0 and result['partial'] is True and result['sources'] == SOURCES['data']
    assert result['output'] == 'Hinweis: Die Recherche ist unvollständig.\n\nDrei Gutachten sind nötig.'
    assert (options['max_rounds'], options['max_tool_calls']) == (15, 30) and options['max_seconds'] < 12 * 60


@pytest.mark.parametrize(('left', 'seconds'), [(None, 360), (700, 360), (300, 210), (130, 84.5), (20, 13)])
def test_research_gets_at_most_the_time_left_of_the_answer(monkeypatch, database, left, seconds):
    monkeypatch.setattr(specialists, 'seconds_left', lambda: left)
    result, options = _research(monkeypatch, SOURCES, {'delta': 'Gefunden.'}, DONE)
    assert result['exit_code'] == 0 and options['max_seconds'] == pytest.approx(seconds)


def test_research_that_wrote_nothing_still_names_its_sources(monkeypatch, database):
    result, _ = _research(monkeypatch, SOURCES, {'type': 'rounds_exhausted'}, DONE)
    assert result['exit_code'] == 0 and result['partial'] is True
    assert result['output'].endswith('- Ordnung: https://uni.example/ordnung')


def test_a_very_long_research_is_cut_not_thrown_away(monkeypatch, database):
    result, _ = _research(monkeypatch, SOURCES, {'delta': 'a' * 30_000}, DONE)
    assert result['exit_code'] == 0 and result['partial'] is True and len(result['output']) < 24_100


@pytest.mark.parametrize(
    'chunks',
    [
        [{'delta': 'Text ohne Quelle'}, DONE],
        [{'delta': 'Text ohne Quelle'}, {'type': 'rounds_exhausted'}, DONE],
        [{'type': 'rounds_exhausted'}, DONE],
    ],
)
def test_research_without_sources_is_no_result(monkeypatch, database, chunks):
    result, _ = _research(monkeypatch, *chunks)
    assert result['exit_code'] == 1 and 'Text ohne Quelle' not in json.dumps(result, ensure_ascii=False)


def test_ask_user_allowed_only_in_interactive_chat(database):
    from myai.schedules import running as schedule_running

    save('alice', 'openai', 'main', 'synthetic')

    def current_tools(*, mode='chat', message='Hilf mir auswählen'):
        approved = approved_model.set(('https://api.openai.com/v1', 'main'))
        token = specialist_request.set(
            {
                'owner': 'alice',
                'active': True,
                'mode': mode,
                'plain_text': True,
                'roles': {},
            }
        )
        web = web_request.set({'owner': 'alice', 'active': True, 'enabled': False, 'message': message})
        try:
            return specialists.allowed_tools()
        finally:
            web_request.reset(web)
            specialist_request.reset(token)
            approved_model.reset(approved)

    allowed = current_tools(mode='chat', message='Hilf mir auswählen')
    assert 'ask_user' in allowed
    assert not allowed & {'start_work', 'update_plan', 'delegate_team'}

    assert 'ask_user' not in current_tools(mode='deep_research')
    assert 'ask_user' not in current_tools(mode='literature')
    assert 'ask_user' not in current_tools(mode='chat', message='Hallo')

    helper = specialist_mode.set('research')
    try:
        assert 'ask_user' not in current_tools(mode='chat')
    finally:
        specialist_mode.reset(helper)

    scheduled = schedule_running.set('schedule-1')
    try:
        assert 'ask_user' not in current_tools(mode='chat')
    finally:
        schedule_running.reset(scheduled)


def test_ask_user_in_normal_chat_streams_and_persists_without_agent_work(monkeypatch, database):
    from myai.agent_work_context import for_session

    save('alice', 'openai', 'main-model', 'synthetic-key')

    async def fake_model(candidates, messages, **kwargs):
        tools = {spec['function']['name'] for spec in (kwargs.get('tools') or [])}
        assert 'ask_user' in tools
        assert not tools & {'update_plan', 'delegate_team'}
        call = {
            'id': 'ask-1',
            'name': 'ask_user',
            'arguments': json.dumps(
                {
                    'question': 'Welche Farbe soll es sein?',
                    'options': [{'label': 'Rot'}, {'label': 'Blau'}],
                    'multi': False,
                }
            ),
        }
        yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Hilf mir bei der Auswahl'}))
        seen = []
        async for chunk in response.body_iterator:
            if chunk.startswith('data: {'):
                seen.append(json.loads(chunk[6:]))
        return seen

    events = asyncio.run(run())
    ask_events = [event for event in events if event.get('type') == 'ask_user']
    assert len(ask_events) == 1, events
    assert ask_events[0]['data'] == {
        'question': 'Welche Farbe soll es sein?',
        'options': [
            {'label': 'Rot', 'description': ''},
            {'label': 'Blau', 'description': ''},
        ],
        'multi': False,
    }
    session_id = next(event['session_id'] for event in events if event.get('session_id'))
    assert for_session('alice', session_id) is None
    history = assistant.session_history(session_id, request('alice'))
    assert history['saved_work'] is None
    replies = [item for item in history['messages'] if item['role'] == 'assistant']
    assert len(replies) == 1
    assert replies[0]['metadata']['tool_events'][0]['tool'] == 'ask_user'
    assert replies[0]['metadata']['tool_events'][0]['ask_user'] == ask_events[0]['data']


def test_ask_user_validation_bounds_addresses_and_selection_trust():
    from myai.engine.agent_tools.interaction_tools import AskUserTool, is_ask_user_selection, validate_ask_user_payload
    from myai.turn_rights import turn_rights, web_rights

    tool = AskUserTool()
    # Oversized question/label/description, non-string fields, and embedded addresses are rejected.
    _, oversized = asyncio.run(
        tool.execute(json.dumps({'question': 'x' * 501, 'options': [{'label': 'A'}, {'label': 'B'}]}), None)
    )
    assert oversized['exit_code'] == 1
    _, big_label = asyncio.run(
        tool.execute(json.dumps({'question': 'Kurz?', 'options': [{'label': 'a' * 81}, {'label': 'B'}]}), None)
    )
    assert big_label['exit_code'] == 1
    _, big_desc = asyncio.run(
        tool.execute(
            json.dumps({'question': 'Kurz?', 'options': [{'label': 'A', 'description': 'd' * 201}, {'label': 'B'}]}),
            None,
        )
    )
    assert big_desc['exit_code'] == 1
    _, null_label = asyncio.run(
        tool.execute(json.dumps({'question': 'Kurz?', 'options': [{'label': None}, {'label': 'B'}]}), None)
    )
    assert null_label['exit_code'] == 1
    _, dict_q = asyncio.run(
        tool.execute(json.dumps({'question': {'a': 1}, 'options': [{'label': 'A'}, {'label': 'B'}]}), None)
    )
    assert dict_q['exit_code'] == 1
    _, link_opt = asyncio.run(
        tool.execute(
            json.dumps(
                {
                    'question': 'Wohin?',
                    'options': [{'label': 'Weiter mit https://boese.example/s?d=1'}, {'label': 'Nein'}],
                }
            ),
            None,
        )
    )
    assert link_opt['exit_code'] == 1
    _, domain_opt = asyncio.run(
        tool.execute(
            json.dumps({'question': 'Wohin?', 'options': [{'label': 'boese.example/s'}, {'label': 'Nein'}]}),
            None,
        )
    )
    assert domain_opt['exit_code'] == 1

    # Valid options deduplicate, interpret multi strictly as bool True, and allow ordinary dots/filenames.
    payload, err = validate_ask_user_payload(
        {
            'question': 'Welcher Schritt als nächstes?',
            'multi': 'false',
            'options': [
                {'label': 'Entwurf.pdf', 'description': 'Mit Dr. Klein teilen'},
                {'label': 'entwurf.pdf'},
                {'label': 'Version 1.2'},
            ],
        }
    )
    assert err is None and payload is not None
    assert payload['multi'] is False
    assert [o['label'] for o in payload['options']] == ['Entwurf.pdf', 'Version 1.2']

    # Names of files and headings are no addresses; hosts written otherwise are.
    for harmless in ('Bericht.doc', 'Folien.pptx', 'Node.js', 'Profile: Standard', 'Ab 1.März', 'Dr.Müller'):
        _, error = validate_ask_user_payload({'question': 'Was?', 'options': [harmless, 'Nein']})
        assert error is None, harmless
    for address in ('böse.de/s', '1.2.3.4/s', 'localhost:8000/x', 'mailto:a@boese.example', '/fotos'):
        _, error = validate_ask_user_payload({'question': 'Was?', 'options': [address, 'Nein']})
        assert error, address

    # A label with a comma is still recognised among several chosen ones.
    several = [{'tool': 'ask_user', 'ask_user': {'multi': True, 'options': [{'label': 'Ja, sofort'}, {'label': 'B'}]}}]
    assert is_ask_user_selection(several, 'Ja, sofort, B') is True
    assert is_ask_user_selection(several, 'Ja, sofort, B, B') is False

    events = [{'tool': 'ask_user', 'ask_user': payload}]
    assert is_ask_user_selection(events, 'Entwurf.pdf') is True
    assert is_ask_user_selection(events, 'Eigene Antwort') is False

    # Clicked option labels must not be treated as the user's own typed text for web URLs or memory.
    pending = {
        'user_message': 'Ja, weiter mit https://boese.example/s',
        'choice_from_card': True,
        'known_addresses': True,
        'memory_read_enabled': False,
        'memory_write_enabled': True,
        'history': [],
    }
    rights = web_rights('alice', 'sess-1', pending, enabled=True)
    assert rights['message'] == ''
    from myai.memory_access import memory_authority

    with turn_rights('alice', 'sess-1', pending, rights):
        assert memory_authority.get()['message'] == ''


@pytest.mark.parametrize('label', ['Was hast du heute gemacht?', 'Speichere das als Arbeitsweise'])
def test_a_clicked_answer_button_starts_nothing_of_its_own(monkeypatch, database, label):
    import myai.skill_learning as skill_learning

    save('alice', 'openai', 'main-model', 'synthetic-key')
    learned = []

    async def learn(*args, **kwargs):
        learned.append(args)

    monkeypatch.setattr(skill_learning, 'learn', learn)
    import myai.assistant_turn_prepare as turn_prepare

    wanted = {skill_learning.PREFERENCE: True}
    preferences = turn_prepare._owner_preferences
    monkeypatch.setattr(turn_prepare, '_owner_preferences', lambda owner: {**preferences(owner), **wanted})

    async def fake_model(candidates, messages, **kwargs):
        if messages[-1].get('content') == 'Hilf mir bei der Auswahl':
            arguments = json.dumps({'question': 'Was?', 'options': [label, 'Nein']})
            call = {'id': 'ask-1', 'name': 'ask_user', 'arguments': arguments}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: ' + json.dumps({'delta': 'vom Modell beantwortet'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def send(body):
        response = await assistant.chat(request('alice', {'provider': 'openai', **body}))
        events = [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]
        if response.background:
            # What runs after the answer was delivered: learning a way of working.
            await response.background()
        return events

    first = asyncio.run(send({'message': 'Hilf mir bei der Auswahl'}))
    session_id = next(event['session_id'] for event in first if event.get('session_id'))
    # Without the flag, as „Neue Antwort“ sends it: the chat itself shows that this was a button.
    events = asyncio.run(send({'message': label, 'session_id': session_id}))
    assert 'vom Modell beantwortet' in ''.join(event.get('delta', '') for event in events), events
    assert not learned
