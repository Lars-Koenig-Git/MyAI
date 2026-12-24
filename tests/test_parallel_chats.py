"""Mehrere Chats derselben Person antworten gleichzeitig; keiner greift in einen anderen ein."""

import asyncio
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
from test_context_memory_flow import _events, _isolate, _messages, _session
from myai import answer_rewrite, assistant, model_roles, run_lifecycle
from myai.assistant_context import web_request
import myai.engine.agent_loop as loop
from myai.engine import llm_core

ORIGIN = 'https://api.openai.com/v1'


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)


def question(messages):
    return next(m['content'] for m in reversed(messages) if m['role'] == 'user')


async def ask(message, **fields):
    body = {'provider': 'openai', 'model': 'gpt-4o', 'base_url': ORIGIN, 'message': message, **fields}
    response = await assistant.chat(request('alice', body))
    return _events([chunk async for chunk in response.body_iterator])


def saved(events):
    return next(event['session_id'] for event in events if event.get('session_id'))


def texts(sid):
    return [m['content'] for m in assistant.session_history(sid, request('alice'))['messages']]


def choose_main(model):
    target = {'provider': 'openai', 'model': model, 'base_url': ORIGIN}
    return model_roles.set_model_roles(request('alice', {'roles': {'main': target}}))


def test_two_answers_with_tools_at_the_same_time_stay_apart(monkeypatch):
    """Both stand in their tool at the same moment, with their own web request, and both end complete."""
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    in_tool, seen = {}, {}

    async def model(candidates, messages, **kwargs):
        message = question(messages)
        rounds = seen.setdefault(message, [])
        rounds.append(json.dumps(messages, ensure_ascii=False))
        if len(rounds) == 1:
            call = {'id': 'search', 'name': 'web_search', 'arguments': json.dumps({'query': message})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: ' + json.dumps({'delta': f'Ergebnis zu {message}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    both = asyncio.Event()

    async def execute(block, **kwargs):
        in_tool[json.loads(block.content)['query'] if block.content.startswith('{') else block.content] = dict(
            web_request.get()
        )
        if len(in_tool) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=10)
        return ('web_search', {'response': f'Fund für {block.content}', 'exit_code': 0})

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    monkeypatch.setattr(loop, 'execute_tool_block', execute)

    async def run():
        web = {'context': {'web': True}}
        return await asyncio.gather(ask('aktuelle Preise A', **web), ask('aktuelle Preise B', **web))

    first, second = asyncio.run(run())
    assert saved(first) != saved(second)
    assert texts(saved(first)) == ['aktuelle Preise A', 'Ergebnis zu aktuelle Preise A']
    assert texts(saved(second)) == ['aktuelle Preise B', 'Ergebnis zu aktuelle Preise B']
    assert {value['message'] for value in in_tool.values()} == {'aktuelle Preise A', 'aktuelle Preise B'}
    assert len({value['session_id'] for value in in_tool.values()}) == 2
    assert 'Preise B' not in ''.join(seen['aktuelle Preise A'])
    assert 'Preise A' not in ''.join(seen['aktuelle Preise B'])
    assert not run_lifecycle._active


def test_stopping_one_answer_lets_the_other_finish(monkeypatch):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    started = {}

    async def run():
        release = asyncio.Event()

        async def model(url, name, messages, **kwargs):
            yield 'data: {"delta":"Anfang. "}\n\n'
            await release.wait()
            yield 'data: {"delta":"Ende."}\n\n'
            yield 'data: [DONE]\n\n'

        monkeypatch.setattr(loop, 'stream_agent_loop', model)

        async def follow(message):
            body = {'provider': 'openai', 'message': message}
            response = await assistant.chat(request('alice', body))
            events = []
            async for chunk in response.body_iterator:
                for event in _events([chunk]):
                    events.append(event)
                    if event.get('delta') and message not in started:
                        started[message] = next(e for e in events if e.get('type') == 'run_started')
            return events

        first, second = (asyncio.create_task(follow(text)) for text in ('Frage eins', 'Frage zwei'))
        while len(started) < 2:
            await asyncio.sleep(0.01)
        assert len(run_lifecycle._active) == 2
        stop = started['Frage eins']
        assert await run_lifecycle.cancel_run('alice', stop['run_id'], stop['run_token'])
        await asyncio.wait([first])
        assert len(run_lifecycle._active) == 1
        release.set()
        return await second

    events = asyncio.run(run())
    assert texts(saved(events)) == ['Frage zwei', 'Anfang. Ende.']
    stopped = assistant.session_history(started['Frage eins']['run_id'], request('alice'))['messages']
    assert stopped[0]['content'] == 'Frage eins' and stopped[1]['content'].startswith('Anfang.')
    assert stopped[1]['metadata']['stopped'] is True


def test_another_model_chosen_meanwhile_does_not_end_the_running_answer(monkeypatch):
    save('alice', 'openai', 'provider-default', 'synthetic-key')
    asyncio.run(choose_main('gpt-4o'))

    async def model(url, name, messages, **kwargs):
        yield 'data: {"delta":"Erster Teil. "}\n\n'
        await choose_main('another-model')
        yield 'data: ' + json.dumps({'delta': f'Fertig mit {name}.'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)
    events = asyncio.run(ask('Hallo', model_role='main'))
    assert not any(event.get('error') for event in events)
    assert texts(saved(events))[1] == 'Erster Teil. Fertig mit gpt-4o.'
    # The next message of that chat stays with its model although another one is selected now.
    again = asyncio.run(ask('Und weiter?', session_id=saved(events), model_role='chat'))
    assert texts(saved(again))[3] == 'Erster Teil. Fertig mit gpt-4o.'


def real_transport(monkeypatch, answer):
    """The whole agent loop runs; only the provider itself is replaced. ``answer(number, url, messages)`` -> events."""
    asked = []

    async def transport(url, model, messages, **kwargs):
        asked.append(url)
        for event in answer(len(asked), url, messages):
            yield 'data: ' + json.dumps(event) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, '_stream_llm_inner', transport)
    return asked


def tool_call(name, **arguments):
    return {'type': 'tool_calls', 'calls': [{'id': name, 'name': name, 'arguments': json.dumps(arguments)}]}


CONNECTION = {
    'key': lambda: assistant._save('alice', {'provider': 'openai', 'api_key': 'rotated'}, checked_key=True),
    'removed': lambda: assistant.delete_provider('openai', request('alice')),
}


@pytest.mark.parametrize('role', [None, 'main', 'chat'])
@pytest.mark.parametrize('change', ['key', 'removed', 'other model'])
def test_the_connection_is_checked_before_every_model_request(monkeypatch, change, role):
    """Removing the provider or changing its key ends an answer in its tools; choosing another model does not."""
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    asyncio.run(choose_main('gpt-4o'))
    asked = real_transport(
        monkeypatch,
        lambda number, url, messages: (
            [{'delta': 'Ich sehe nach. '}, tool_call('web_search', query='x')]
            if number == 1
            else [{'delta': 'ZWEITE RUNDE'}]
        ),
    )

    async def execute(block, **kwargs):
        if change == 'other model':
            await choose_main('another-model')
        else:
            CONNECTION[change]()
        return ('web_search', {'response': 'Fund', 'exit_code': 0})

    monkeypatch.setattr(loop, 'execute_tool_block', execute)
    events = asyncio.run(
        ask('aktuelle Preise', context={'web': True}, **({'model_role': role, 'model': 'gpt-4o'} if role else {}))
    )
    if change == 'other model':
        assert len(asked) == 2 and texts(saved(events))[1].endswith('ZWEITE RUNDE')
        return
    assert len(asked) == 1
    assert any('geändert' in str(event.get('error')) for event in events), events
    # What was there stays in the chat.
    assert texts(saved(events))[1].startswith('Ich sehe nach.')
    if change == 'removed':
        with pytest.raises(HTTPException) as refused:
            asyncio.run(ask('weiter', session_id=saved(events), model_role='chat'))
        assert refused.value.status_code == 409 and len(asked) == 1


@pytest.mark.parametrize('change', ['key', 'removed'])
def test_a_research_helper_asks_no_further_model_either(monkeypatch, change):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')

    def answer(number, url, messages):
        if number == 1:
            return [tool_call('delegate_task', role='research', task='Preise vergleichen')]
        return [tool_call('web_search', query=f'x{number}')] if number == 2 else [{'delta': 'ZU VIEL'}]

    asked = real_transport(monkeypatch, answer)
    execute = loop.execute_tool_block

    async def tool(block, **kwargs):
        if block.tool_type != 'web_search':
            return await execute(block, **kwargs)
        CONNECTION[change]()
        return ('web_search', {'response': 'Fund', 'exit_code': 0})

    monkeypatch.setattr(loop, 'execute_tool_block', tool)
    monkeypatch.setattr('myai.search_settings.search_available', lambda owner: True)
    events = asyncio.run(ask('aktuelle Preise', context={'web': True}))
    assert len(asked) == 2, events
    assert any('geändert' in str(event.get('error')) for event in events), events


def test_deep_research_asks_no_further_model_either(monkeypatch):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')

    def answer(number, url, messages):
        CONNECTION['removed']()
        return [{'delta': '["erste Suche"]'}]

    asked = real_transport(monkeypatch, answer)
    for module in ('search_settings', 'deep_research_bridge'):
        monkeypatch.setattr(f'myai.{module}.search_available', lambda owner: True)

    async def search(*args):
        return {'exit_code': 0, 'sources': [{'url': 'https://example.org', 'title': 'x', 'snippet': 'y'}]}

    async def fetch(*args):
        return {'exit_code': 0, 'output': 'Ein langer Text. ' * 40, 'sources': []}

    monkeypatch.setattr('myai.deep_research_bridge.execute_search', search)
    monkeypatch.setattr('myai.deep_research_bridge.execute_fetch', fetch)
    events = asyncio.run(ask('Preise', mode='deep_research', context={'web': True}))
    assert len(asked) == 1
    assert 'Modell oder Anbieter wurde geändert' in json.dumps(events, ensure_ascii=False), events


def test_the_model_of_a_chat_needs_its_connection():
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    other_address = {'model_role': 'chat', 'base_url': 'https://elsewhere.example/v1'}
    for fields in (other_address, {'model_role': 'chat', 'model': ''}, {'model_role': 'chat', 'provider': 'custom'}):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(ask('Hallo', **fields))
        assert refused.value.status_code in (409, 422)
    assert model_roles.connected_model('alice', {'provider': 'openai', 'model': 'x', 'base_url': ORIGIN})['key']
    assert model_roles.connected_model('bob', {'provider': 'openai', 'model': 'x', 'base_url': ORIGIN}) is None


@pytest.mark.parametrize('role', [None, 'main', 'chat'])
def test_a_job_started_in_a_chat_runs_with_the_model_of_that_chat(monkeypatch, role):
    """Another model was chosen elsewhere meanwhile, so the model of the chat is no longer the selected one."""
    from myai import agent_work_context, agent_work_routes

    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    asyncio.run(choose_main('gpt-4o'))
    used = []

    async def transport(url, model, messages, **kwargs):
        if agent_work_context.current.get():
            used.append(model)
            yield 'data: ' + json.dumps({'delta': 'Ergebnis des Auftrags'}) + '\n\n'
        elif not any(m.get('role') == 'tool' for m in messages):
            await choose_main('another-model')
            assistant._save('alice', {'provider': 'openai', 'model': 'another-model'})
            yield 'data: ' + json.dumps(tool_call('start_work', goal='Reiseziele vergleichen')) + '\n\n'
        else:
            yield 'data: ' + json.dumps({'delta': 'Der Auftrag läuft.'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, '_stream_llm_inner', transport)

    async def run():
        events = await ask('Vergleiche Reiseziele im Hintergrund', **({'model_role': role} if role else {}))
        await asyncio.gather(*agent_work_routes._background.values())
        (work,) = (await agent_work_routes.conversation_work(saved(events), request('alice')))['items']
        return work

    work = asyncio.run(run())
    assert used == ['gpt-4o'], work
    assert work['state'] == 'done' and work['result'] == 'Ergebnis des Auftrags'


def test_a_second_window_of_the_same_chat_is_told_to_wait_and_then_answers(monkeypatch):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    _session('alice', 'shared')
    _messages('shared', [('user', 'Vorher'), ('assistant', 'Antwort vorher')])

    async def model(url, name, messages, **kwargs):
        yield 'data: ' + json.dumps({'delta': f'Antwort auf {question(messages)}'}) + '\n\n'
        await hold.wait()
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def scenario():
        first = asyncio.create_task(ask('Fenster eins', session_id='shared'))
        while not run_lifecycle.is_running('alice', 'shared'):
            await asyncio.sleep(0.01)
        with pytest.raises(HTTPException) as busy:
            await ask('Fenster zwei', session_id='shared')
        assert busy.value.status_code == 409 and busy.value.detail['code'] == 'CHAT_BUSY'
        hold.set()
        await first
        return await ask('Fenster zwei', session_id='shared')

    hold = asyncio.Event()
    assert not [event for event in asyncio.run(scenario()) if event.get('error')]
    assert texts('shared')[2:] == [
        'Fenster eins',
        'Antwort auf Fenster eins',
        'Fenster zwei',
        'Antwort auf Fenster zwei',
    ]


def test_the_web_switched_off_in_another_window_answers_without_it(monkeypatch):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    from myai import assistant_turn_prepare as prepare
    from myai.assistant_context import WEB_DISABLED

    seen, start = [], prepare._start_chat

    def switched_off(*args, **kwargs):
        run_lifecycle.cancel_web_runs('alice')
        return start(*args, **kwargs)

    async def model(url, name, messages, **kwargs):
        seen.append(dict(web_request.get()))
        yield 'data: {"delta":"Gern."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(prepare, '_start_chat', switched_off)
    monkeypatch.setattr(loop, 'stream_agent_loop', model)
    events = asyncio.run(ask('Frage', context={'web': True}))
    assert not [event for event in events if event.get('error')] and WEB_DISABLED not in str(events)
    assert len(seen) == 1 and seen[0]['enabled'] is False


def test_a_chat_that_went_on_meanwhile_is_read_again_by_itself(monkeypatch):
    """A second window saved something while the message was prepared: the page sends it again, nothing is lost."""
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    _session('alice', 'shared')
    _messages('shared', [('user', 'Vorher'), ('assistant', 'Antwort vorher')])
    from myai import assistant_turn_prepare as prepare
    from myai.base.database import ChatMessage

    start, meanwhile = prepare._start_chat, ['Zweites Fenster', 'Noch eine']

    def went_on(*args, **kwargs):
        if meanwhile:
            with assistant.SessionLocal() as db:
                db.add(ChatMessage(id=f'm-{len(meanwhile)}', session_id='shared', role='user', content=meanwhile.pop()))
                db.commit()
        return start(*args, **kwargs)

    async def model(url, name, messages, **kwargs):
        yield 'data: {"delta":"Gern."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(prepare, '_start_chat', went_on)
    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def scenario():
        while True:
            events = await ask('Frage', session_id='shared')
            if events[0].get('code') != 'CHAT_BUSY':
                return events

    events = asyncio.run(scenario())
    assert not meanwhile and not [event for event in events if event.get('error')]
    assert texts('shared')[-2:] == ['Frage', 'Gern.']


def test_a_failure_while_the_answer_is_set_up_frees_the_chat_at_once(monkeypatch):
    """Before the model is asked, the chat is reserved and settings are bound: any failure there puts them all back."""
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    _session('alice', 'shared')
    _messages('shared', [('user', 'Vorher'), ('assistant', 'Antwort vorher')])
    from myai import turn_rights, usage_costs
    from myai.assistant_base import _active_sessions
    from myai.assistant_context import approved_model, connection_check

    async def model(url, name, messages, **kwargs):
        yield 'data: {"delta":"Gern."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)
    real = turn_rights.turn_rights

    def broken(*args, **kwargs):
        raise RuntimeError('synthetic failure during setup')

    async def scenario():
        monkeypatch.setattr(turn_rights, 'turn_rights', broken)
        with pytest.raises(RuntimeError, match='synthetic failure'):
            await ask('Erster Versuch', session_id='shared')
        assert 'shared' not in _active_sessions
        assert not run_lifecycle.is_running('alice', 'shared')
        assert (approved_model.get(None), connection_check.get(None), usage_costs.payer.get(None)) == (None,) * 3
        monkeypatch.setattr(turn_rights, 'turn_rights', real)
        return await ask('Zweiter Versuch', session_id='shared')

    assert not [event for event in asyncio.run(scenario()) if event.get('error')]
    assert texts('shared')[-2:] == ['Zweiter Versuch', 'Gern.']
