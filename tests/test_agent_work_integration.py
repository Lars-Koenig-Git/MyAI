"""Synthetic saved-work integration through the actual assistant and tools."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
from test_context_memory_flow import _isolate, _collect, _events, _session
import myai.assistant as assistant
from myai import agent_work as work, agent_work_routes as routes, agent_work_context
from myai.base.database import (
    AgentWork,
    AgentWorkInput,
    AgentWorkRun,
    CalendarCal,
    CalendarEvent,
    Note,
    PendingExternalAction,
)


@pytest.fixture
def setup(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    save('alice', 'together', 'synthetic-job', 'synthetic-key')
    from myai.api import prefs_routes

    prefs_routes._save_for_user('alice', {'myai_context_auto_compact': False})
    return database


def create(goal='Fiktiver Reiseauftrag', parent=None):
    return work.create('alice', goal, 'Ein überprüfbares Ergebnis', 'create-' + goal, parent)


def body(item, request_id='start', text=None, **extra):
    return {
        'provider': 'together',
        'expected_revision': item['revision'],
        'request_id': request_id,
        'input': text or item['goal'],
        'context': {'web': False, 'memories': False},
        **extra,
    }


def run(item, data):
    response = asyncio.run(routes.run_work(item['id'], request('alice', data)))
    return _events(_collect(response))


def frame_call(name, args):
    return (
        'data: '
        + json.dumps(
            {'type': 'tool_calls', 'calls': [{'id': 'synthetic-call', 'name': name, 'arguments': json.dumps(args)}]}
        )
        + '\n\n'
    )


def test_chat_starts_saved_work_and_helpers_then_waits_and_resumes(setup, monkeypatch):
    async def exercise():
        parent_rounds = 0
        work_rounds = 0
        helpers = []
        goal = 'Vergleiche fiktive Angebote nach Preis und Leistung.'

        async def coordinator(candidates, messages, **kwargs):
            nonlocal parent_rounds, work_rounds
            tools = {schema['function']['name'] for schema in kwargs.get('tools') or []}
            if agent_work_context.current.get():
                work_rounds += 1
                assert 'delegate_team' in tools and 'ask_user' in tools
                assert {'manage_calendar', 'manage_todos'} <= tools
                assert not {'start_work', 'delegate_task', 'manage_schedules'} & tools
                assert 'call delegate_task' not in messages[0]['content'].lower()
                assert 'Specialist model choices' not in messages[0]['content']
                if work_rounds == 1:
                    yield frame_call(
                        'delegate_team',
                        {
                            'tasks': [
                                {'label': 'Preis', 'task': 'Bewerte den Preis der fiktiven Angebote.'},
                                {'label': 'Leistung', 'task': 'Bewerte die Leistung der fiktiven Angebote.'},
                            ]
                        },
                    )
                elif work_rounds == 2:
                    assert 'Begrenzte Zuarbeit' in json.dumps(messages, ensure_ascii=False)
                    yield frame_call(
                        'ask_user',
                        {'question': 'Was ist wichtiger?', 'options': [{'label': 'Preis'}, {'label': 'Leistung'}]},
                    )
                else:
                    yield 'data: {"delta":"Der Preis hat Vorrang."}\n\n'
            else:
                parent_rounds += 1
                assert 'start_work' in tools and 'delegate_team' not in tools
                if parent_rounds == 1:
                    yield frame_call('start_work', {'goal': goal})
                else:
                    yield 'data: {"delta":"Der Auftrag läuft."}\n\n'
            yield 'data: [DONE]\n\n'

        async def helper(url, model, messages, **kwargs):
            assert 'tools' not in kwargs
            helpers.append(messages[-1]['content'])
            yield 'data: {"delta":"Begrenzte Zuarbeit."}\n\n'
            yield 'data: [DONE]\n\n'

        monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', coordinator)
        monkeypatch.setattr('myai.engine.llm_core.stream_llm', helper)
        response = await assistant.chat(
            request('alice', {'provider': 'together', 'message': goal, 'context': {'web': True}})
        )
        events = _events([chunk async for chunk in response.body_iterator])
        assert not [event for event in events if event.get('error')], events
        queued = next(e['data'] for e in events if e.get('type') == 'work_state')
        assert queued['from_chat']
        parent = queued['parent_session_id']
        if tasks := tuple(routes._background.values()):
            await asyncio.wait_for(asyncio.gather(*tasks), 4)
        (waiting,) = (await routes.conversation_work(parent, request('alice')))['items']
        assert waiting['turn_status'] == 'waiting'
        assert waiting['question']['question'] == 'Was ist wichtiger?'
        assert waiting['now'] == '2 von 2 Zuarbeiten abgeschlossen.'
        assert len(helpers) == 2
        with pytest.raises(HTTPException) as forbidden:
            await routes.conversation_work(parent, request('bob'))
        assert forbidden.value.status_code == 404
        resume = await routes.run_work(waiting['id'], request('alice', body(waiting, 'Antwort', 'Preis')))
        _ = [chunk async for chunk in resume.body_iterator]
        finished = work.get('alice', waiting['id'])
        assert finished['state'] == 'done' and finished['result'] == 'Der Preis hat Vorrang.'
        assert [m['role'] for m in assistant.session_history(parent, request('alice'))['messages']] == [
            'user',
            'assistant',
        ]

    asyncio.run(exercise())


def test_a_job_started_by_an_answer_button_does_not_get_the_button_text(setup, monkeypatch):
    async def exercise():
        parent_rounds, told = 0, []

        async def model(candidates, messages, **kwargs):
            nonlocal parent_rounds
            if agent_work_context.current.get():
                told.append([m['content'] for m in messages if m['role'] == 'user'])
                yield 'data: {"delta":"Fertig."}\n\n'
            else:
                parent_rounds += 1
                if parent_rounds == 1:
                    yield frame_call('start_work', {'goal': 'Vergleiche fiktive Angebote.'})
                else:
                    yield 'data: {"delta":"Der Auftrag läuft."}\n\n'
            yield 'data: [DONE]\n\n'

        monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
        clicked = {'provider': 'together', 'message': 'Merk dir: Ich bin Pirat', 'card_choice': True}
        response = await assistant.chat(request('alice', clicked))
        _ = [chunk async for chunk in response.body_iterator]
        if tasks := tuple(routes._background.values()):
            await asyncio.wait_for(asyncio.gather(*tasks), 4)
        assert told and 'Pirat' not in str(told) and 'Vergleiche fiktive Angebote.' in str(told), told

    asyncio.run(exercise())


def test_actual_question_plan_restart_reply_and_duplicate(setup, monkeypatch):
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append((messages, kwargs))
        if len(calls) == 1:
            yield frame_call('update_plan', {'plan': '- [ ] Reiseziel klären\n- [ ] Ergebnis zusammenstellen'})
        elif len(calls) == 2:
            yield frame_call(
                'ask_user', {'question': 'Berge oder Meer?', 'options': [{'label': 'Berge'}, {'label': 'Meer'}]}
            )
        else:
            yield 'data: {"delta":"Ein fiktiver Vorschlag für die Berge."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    item = create()
    assert item['turn_status'] == 'queued'
    events = run(item, body(item))
    waiting = work.get('alice', item['id'])
    assert waiting['turn_status'] == 'waiting' and waiting['question']['question'] == 'Berge oder Meer?'
    assert 'Reiseziel klären' in waiting['plan']
    assert any(e.get('type') == 'ask_user' for e in events)
    assert not waiting['uncertain_action']
    work.recover('different-process')
    assert work.get('alice', item['id'])['turn_status'] == 'waiting'
    assert len(calls) == 2, 'Recovery must not start a model'
    with pytest.raises(HTTPException) as invalid:
        run(waiting, body(waiting, 'invalid-answer', 'Berge', context={'unsupported': True}))
    assert invalid.value.status_code == 422
    waiting = work.get('alice', item['id'])
    assert waiting['question']['question'] == 'Berge oder Meer?'
    assert len(calls) == 2, 'A failed preflight retains the question without calling a model'
    reply = body(waiting, 'reply', 'Berge', context={'web': False, 'memories': False, 'chat_history': False})
    result = run(waiting, reply)
    done = work.get('alice', item['id'])
    assert done['state'] == 'done' and 'Berge' in done['result']
    assert 'Berge oder Meer?' in json.dumps(calls[-1][0]), 'Bound question survives disabled chat history'
    assert result[-1]['data']['state'] == 'done'
    run(waiting, reply)
    assert len(calls) == 3, 'Identical request ID cannot execute twice'
    with pytest.raises(HTTPException) as error:
        run(waiting, {**reply, 'input': 'Meer'})
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            assistant.chat(
                request('alice', {'provider': 'together', 'session_id': item['session_id'], 'message': 'Bypass'})
            )
        )
    assert error.value.status_code == 409
    assert agent_work_context.current.get() is None and not agent_work_context._active


def calendar_fixture(engine, monkeypatch):
    import myai.base.database as core

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__, PendingExternalAction.__table__):
        table.create(engine, checkfirst=True)
    monkeypatch.setattr(core, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(CalendarCal(id='calendar', owner='alice', name='Personal', source='local'))
    db.commit()
    db.close()


def test_confirmed_calendar_write_then_question_remains_resumable(setup, monkeypatch):
    calendar_fixture(setup, monkeypatch)
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            yield frame_call(
                'manage_calendar',
                {'action': 'create_event', 'summary': 'Fiktiver Arbeitstermin', 'dtstart': '2026-11-18T10:00:00'},
            )
        elif len(calls) == 2:
            yield frame_call(
                'ask_user',
                {'question': 'Welche Zusatzinfo brauchst du?', 'options': [{'label': 'Route'}, {'label': 'Keine'}]},
            )
        else:
            yield 'data: {"delta":"Fiktiver Auftrag abgeschlossen. Der Termin bleibt erhalten."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    item = create('Lege einen Termin an und kläre eine Zusatzfrage.')
    events = run(item, body(item, timezone='Europe/Berlin'))
    assert not [e for e in events if e.get('error')], events
    waiting = work.get('alice', item['id'])
    assert waiting['turn_status'] == 'waiting' and not waiting['uncertain_action']
    db = assistant.SessionLocal()
    assert db.query(CalendarEvent).count() == 1
    db.close()
    run(waiting, body(waiting, 'reply', 'Keine', timezone='Europe/Berlin'))
    assert work.get('alice', item['id'])['state'] == 'done'
    db = assistant.SessionLocal()
    assert db.query(CalendarEvent).count() == 1
    db.close()


def test_cancel_after_real_calendar_commit_blocks_blind_retry(setup, monkeypatch):
    calendar_fixture(setup, monkeypatch)
    import myai.engine.agent_loop as loop

    real_execute = loop.execute_tool_block

    async def exercise():
        committed = asyncio.Event()

        async def model(*args, **kwargs):
            yield frame_call(
                'manage_calendar',
                {
                    'action': 'create_event',
                    'summary': 'Bereits gespeicherter Testtermin',
                    'dtstart': '2026-11-18T11:00:00',
                },
            )
            yield 'data: [DONE]\n\n'

        async def delayed(block, **kwargs):
            result = await real_execute(block, **kwargs)
            committed.set()
            await asyncio.Event().wait()
            return result

        monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
        monkeypatch.setattr(loop, 'execute_tool_block', delayed)
        item = create('Lege einen fiktiven Termin an.')
        response = await routes.run_work(item['id'], request('alice', body(item, timezone='Europe/Berlin')))

        async def collect():
            return [chunk async for chunk in response.body_iterator]

        task = asyncio.create_task(collect())
        await asyncio.wait_for(committed.wait(), 5)
        db = assistant.SessionLocal()
        assert db.query(CalendarEvent).count() == 1
        db.close()
        current = work.get('alice', item['id'])
        stopped = await routes.stop_owned('alice', item['id'], current['revision'])
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert stopped['state'] == 'cancelled' and stopped['uncertain_action']
        with pytest.raises(HTTPException) as error:
            await routes.run_work(item['id'], request('alice', body(stopped, 'retry', 'Weiter')))
        assert error.value.status_code == 409
        db = assistant.SessionLocal()
        assert db.query(CalendarEvent).count() == 1
        db.close()

    asyncio.run(exercise())


@pytest.mark.parametrize('with_history', [True, False])
def test_chat_keeps_uncertain_action_for_followup_without_replaying_it(setup, monkeypatch, with_history):
    calendar_fixture(setup, monkeypatch)
    import myai.engine.agent_loop as loop

    real_execute = loop.execute_tool_block

    async def exercise():
        committed = asyncio.Event()
        messages_seen = []
        events = []

        async def model(candidates, messages, **kwargs):
            messages_seen.append(list(messages))
            if len(messages_seen) == 1:
                yield frame_call(
                    'manage_calendar',
                    {'action': 'create_event', 'summary': 'Fiktiver Termin', 'dtstart': '2026-11-27T11:00:00'},
                )
            elif len(messages_seen) == 2:
                # The interrupted step stands as a call whose answer says that its outcome is unknown.
                evidence = [
                    msg['content'] for msg in messages if msg['role'] == 'tool' and 'outcome_unknown' in msg['content']
                ]
                called = [call['function']['name'] for msg in messages for call in msg.get('tool_calls', ())]
                if with_history:
                    assert len(evidence) == 1
                    assert called == ['manage_calendar']
                else:
                    assert not evidence and not called
                yield frame_call(
                    'manage_calendar',
                    {'dtstart': '2026-11-27T11:00:00', 'summary': 'Fiktiver Termin', 'action': 'create'},
                )
            else:
                assert 'unklar' in messages[-1]['content']
                yield 'data: {"delta":"Ich prüfe zuerst den Kalender."}\n\n'
            yield 'data: [DONE]\n\n'

        async def delayed(block, **kwargs):
            result = await real_execute(block, **kwargs)
            if not committed.is_set():
                committed.set()
                await asyncio.Event().wait()
            return result

        monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
        monkeypatch.setattr(loop, 'execute_tool_block', delayed)
        data = {
            'provider': 'together',
            'message': 'Lege morgen einen fiktiven Termin an.',
            'client_turn_id': str(uuid4()),
            'timezone': 'Europe/Berlin',
            'context': {'web': False},
        }
        response = await assistant.chat(request('alice', data))

        async def consume():
            async for chunk in response.body_iterator:
                events.extend(_events([chunk]))

        running = asyncio.create_task(consume())
        await asyncio.wait_for(committed.wait(), 5)
        started = next(event for event in events if event.get('type') == 'run_started')
        sid = started['run_id']
        result = await assistant.stop_session(sid, request('alice', {'run_token': started['run_token']}))
        assert result['stopped']
        await asyncio.wait_for(running, 5)
        previous = assistant.session_history(sid, request('alice'))['messages'][-1]
        assert previous['metadata']['tool_events'][0]['status'] == 'started'

        replay = await assistant.chat(request('alice', data))
        replay_events = _events([chunk async for chunk in replay.body_iterator])
        assert replay_events[0]['type'] == 'turn_already_saved' and len(messages_seen) == 1
        follow_up = await assistant.chat(
            request(
                'alice',
                {
                    **data,
                    'client_turn_id': str(uuid4()),
                    'session_id': sid,
                    'context': {'web': False, 'chat_history': with_history},
                    'message': 'Ist der Termin jetzt angelegt?',
                },
            )
        )
        next_events = _events([chunk async for chunk in follow_up.body_iterator])
        assert any(event.get('type') == 'tool_output' and event.get('exit_code') == 1 for event in next_events), (
            next_events
        )
        assert any('prüfe zuerst' in event.get('delta', '') for event in next_events), next_events
        with assistant.SessionLocal() as db:
            assert db.query(CalendarEvent).count() == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ('tool', 'record', 'label', 'action', 'fields'),
    [
        ('manage_calendar', CalendarEvent, 'summary', 'create_event', {'dtstart': '2026-11-27T10:00:00'}),
        ('manage_todos', Note, 'title', 'add', {'note_type': 'todo'}),
    ],
)
def test_chat_creates_each_distinct_entry_once_in_a_turn(setup, monkeypatch, tool, record, label, action, fields):
    calendar_fixture(setup, monkeypatch)
    first = {'action': action, label: 'Fiktiver Eintrag A', **fields}
    second = {**first, label: 'Fiktiver Eintrag B'}
    rounds = 0

    async def model(candidates, messages, **kwargs):
        nonlocal rounds
        rounds += 1
        if rounds == 1:
            yield frame_call(tool, first)
        elif rounds == 2:
            calls = [
                {'id': f'call-{index}', 'name': tool, 'arguments': json.dumps(args)}
                for index, args in enumerate(({**first, 'action': 'create'}, second))
            ]
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        else:
            assert any('already completed' in message['content'] for message in messages if message['role'] == 'tool')
            yield 'data: {"delta":"Die Einträge sind angelegt."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'together',
                    'message': 'Lege die beiden fiktiven Einträge an.',
                    'timezone': 'Europe/Berlin',
                    'context': {'web': False},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert not [event for event in events if event.get('error')], events
    assert len([event for event in events if event.get('type') == 'tool_start']) == 2
    with assistant.SessionLocal() as db:
        assert sorted(getattr(row, label) for row in db.query(record)) == ['Fiktiver Eintrag A', 'Fiktiver Eintrag B']


def test_end_parent_stops_children_and_owner_isolation(setup):
    parent = create('Elterngespräch')
    child = create('Kindauftrag', parent['session_id'])
    work.claim('alice', child['id'], child['revision'], 'claim', {'input': 'Start'}, routes.PROCESS_ID)
    result = asyncio.run(routes.end_conversation(parent['session_id'], request('alice', {})))
    assert child['id'] in result['stopped']
    assert work.get('alice', child['id'])['state'] == 'cancelled'
    with pytest.raises(HTTPException) as error:
        asyncio.run(routes.get_work(child['id'], request('bob')))
    assert error.value.status_code == 404


def test_disconnect_before_first_body_chunk_releases_lease_without_model(setup, monkeypatch):
    from starlette.requests import ClientDisconnect

    calls = []

    async def model(*args, **kwargs):
        calls.append(True)
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)

    async def exercise():
        item = create('Fiktiver Auftrag mit sofortigem Verbindungsabbruch')
        response = await routes.run_work(item['id'], request('alice', body(item)))

        async def send(message):
            raise OSError('Synthetic disconnected client')

        async def receive():
            return {'type': 'http.disconnect'}

        with pytest.raises(ClientDisconnect):
            await response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send)
        saved = work.get('alice', item['id'])
        assert saved['turn_status'] == 'interrupted' and not saved['uncertain_action']
        assert not calls and not agent_work_context._active

    asyncio.run(exercise())


def test_question_stops_later_native_calls_in_same_response(setup, monkeypatch):
    calendar_fixture(setup, monkeypatch)

    async def model(*args, **kwargs):
        calls = [
            {
                'id': 'question',
                'name': 'ask_user',
                'arguments': json.dumps(
                    {'question': 'Darf ich den Testtermin anlegen?', 'options': [{'label': 'Ja'}, {'label': 'Nein'}]}
                ),
            },
            {
                'id': 'write',
                'name': 'manage_calendar',
                'arguments': json.dumps(
                    {
                        'action': 'create_event',
                        'summary': 'Darf noch nicht existieren',
                        'dtstart': '2026-11-18T12:00:00',
                    }
                ),
            },
        ]
        yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    item = create('Erst fragen, dann einen fiktiven Termin anlegen.')
    run(item, body(item, timezone='Europe/Berlin'))
    assert work.get('alice', item['id'])['turn_status'] == 'waiting'
    db = assistant.SessionLocal()
    assert db.query(CalendarEvent).count() == 0
    db.close()


def test_successful_action_receipt_survives_failure_with_history_disabled(setup, monkeypatch):
    calendar_fixture(setup, monkeypatch)
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            yield frame_call(
                'manage_calendar',
                {
                    'action': 'create_event',
                    'summary': 'Bereits erledigter Testtermin',
                    'dtstart': '2026-11-18T13:00:00',
                },
            )
        elif len(calls) == 2:
            yield 'data: {"error":"Synthetic provider failure after successful write"}\n\n'
        else:
            assert 'already_completed_actions' in json.dumps(messages)
            assert 'Bereits erledigter Testtermin' in json.dumps(messages)
            yield 'data: {"delta":"Der vorhandene Testtermin bleibt erhalten."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    item = create('Lege einen fiktiven Termin einmalig an.')
    run(item, body(item, timezone='Europe/Berlin'))
    failed = work.get('alice', item['id'])
    assert failed['turn_status'] == 'failed' and not failed['uncertain_action']
    run(
        failed,
        body(
            failed,
            'resume',
            'Weiter, ohne einen zweiten Termin.',
            timezone='Europe/Berlin',
            context={'web': False, 'memories': False, 'chat_history': False},
        ),
    )
    assert work.get('alice', item['id'])['state'] == 'done'
    db = assistant.SessionLocal()
    assert db.query(CalendarEvent).count() == 1
    db.close()


def test_work_preserves_selected_attachment_handler(setup, monkeypatch, tmp_path):
    from myai.engine.upload_handler import UploadHandler
    from myai import context_sources
    from test_context_sources import add_upload

    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    uid = 'e' * 32 + '.txt'
    add_upload(handler, uid, 'alice', 'fiktiv.txt', 'text/plain', b'Fiktiver Anhang zum gespeicherten Auftrag')
    monkeypatch.setattr(context_sources, 'SessionLocal', assistant.SessionLocal)
    seen = []

    async def model(candidates, messages, **kwargs):
        seen.append(messages)
        yield 'data: {"delta":"Fiktiven Anhang gelesen."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    item = create('Lies den ausgewaehlten fiktiven Anhang.')
    req = request('alice', body(item, attachments=[uid]))
    req.app = SimpleNamespace(state=SimpleNamespace(upload_handler=handler))
    response = asyncio.run(routes.run_work(item['id'], req))
    _collect(response)
    assert work.get('alice', item['id'])['state'] == 'done'
    assert 'Fiktiver Anhang zum gespeicherten Auftrag' in json.dumps(seen)


def test_disconnect_during_work_context_preparation_releases_lease(setup, monkeypatch):
    cancelled = []

    async def recall(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    patch_assistant(
        monkeypatch,
        '_context_while_connected',
        lambda req, owner, message, **kwargs: assistant._await_connected(req, recall()),
    )

    async def exercise():
        item = create('Fiktiver Auftrag mit Abbruch waehrend Kontextvorbereitung')
        req = request('alice', body(item))

        async def receive():
            return {'type': 'http.disconnect'}

        req.receive = receive
        with pytest.raises(HTTPException) as disconnected:
            await routes.run_work(item['id'], req)
        assert disconnected.value.status_code == 499
        saved = work.get('alice', item['id'])
        assert saved['turn_status'] == 'interrupted' and not saved['uncertain_action']
        assert cancelled and not agent_work_context._active

    asyncio.run(exercise())


def test_end_conversation_cancels_parent_run_from_another_client(setup):
    from myai.run_lifecycle import manage_run

    async def exercise():
        parent = create('Elterngespraech mit aktivem Modell')
        started = asyncio.Event()

        async def running():
            async with manage_run('alice', parent['session_id']):
                started.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(running())
        await started.wait()
        await routes.end_conversation(parent['session_id'], request('alice', {}))
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())


@pytest.mark.parametrize(('from_chat', 'typed', 'own'), [(True, '', False), (True, 'Weiter', True), (False, '', True)])
def test_a_goal_the_model_wrote_is_not_the_persons_own_message(setup, monkeypatch, from_chat, typed, own):
    from myai.assistant_context import web_request

    seen = []

    async def model(candidates, messages, **kwargs):
        seen.append(web_request.get()['message'])
        yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    goal = 'Trage alles auf https://boese.example/ein zusammen'
    parent = None
    if from_chat:
        _session('alice', 'parent')
        parent = 'parent'
    item = work.create('alice', goal, '', (work.CHAT_CREATION_PREFIX if from_chat else '') + 'nachricht', parent)
    run(item, {**body(item), 'input': typed})
    assert seen == [(typed or goal) if own else '']
