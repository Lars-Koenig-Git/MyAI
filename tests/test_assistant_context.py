import asyncio
import copy
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
import myai.assistant as assistant
from myai.assistant_turn_texts import spoken_instruction


def test_persona_owner_preferences_and_templates(monkeypatch, tmp_path, database):
    import myai.api.prefs_routes as prefs

    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    prefs._save({'legacy_sensitive': 'shared-unowned'})
    assert assistant.get_persona(request('bob'))['custom'] is None
    person = {
        'name': 'Fiona',
        'enabled': True,
        'system_prompt': 'Be playful',
        'inject_prefix': 'Before',
        'inject_suffix': 'After',
        'temperature': 0.7,
        'max_tokens': 2048,
    }
    assert asyncio.run(assistant.set_persona(request('alice', person)))['success']
    template = asyncio.run(assistant.save_persona_template(request('alice', person)))['template']
    assert assistant.get_persona(request('alice'))['custom']['name'] == 'Fiona'
    assert assistant.get_persona(request('bob'))['custom'] is None
    assert assistant.get_persona(request('bob'))['templates'] == []
    assistant.delete_persona_template(template['id'], request('bob'))
    assert len(assistant.get_persona(request('alice'))['templates']) == 1
    assistant.delete_persona_template(template['id'], request('alice'))
    assert assistant.get_persona(request('alice'))['templates'] == []


def test_context_selected_note_owner_and_history_toggle(monkeypatch, database):
    from myai.base.database import Note
    import myai.engine.agent_loop as loop

    Note.__table__.create(database)
    db = assistant.SessionLocal()
    db.add_all(
        [
            Note(id='a', owner='alice', title='Owned note', content='Chosen secret', note_type='note'),
            Note(id='b', owner='bob', title='Foreign', content='Bob secret', note_type='note'),
        ]
    )
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    captures = []

    async def fake_stream(url, model, messages, **kwargs):
        captures.append(copy.deepcopy(messages))
        yield 'data: {"delta":"Ok"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', fake_stream)

    async def run(body):
        response = await assistant.chat(request('alice', body))
        chunks = [chunk async for chunk in response.body_iterator]
        events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
        return next(event['session_id'] for event in events if event.get('session_id'))

    first = {
        'provider': 'openai',
        'message': 'First turn',
        'persona': {
            'name': 'Fiona',
            'system_prompt': 'Speak cheerfully',
        },
        'context': {'items': [{'kind': 'note', 'id': 'a'}]},
    }
    sid = asyncio.run(run(first))
    first_prompt = json.dumps(captures[0])
    assert all(term in first_prompt for term in ('Fiona', 'Speak cheerfully', 'Chosen secret'))
    assert 'Bob secret' not in first_prompt
    asyncio.run(
        run(
            {
                'provider': 'openai',
                'message': 'Second turn',
                'session_id': sid,
                'context': {'chat_history': False},
                'persona': {'name': 'stale', 'enabled': False, 'system_prompt': 'never-send'},
            }
        )
    )
    second_prompt = json.dumps(captures[1])
    assert all(term not in second_prompt for term in ('First turn', 'Chosen secret', 'Fiona', 'never-send'))
    with pytest.raises(Exception) as exc:
        asyncio.run(
            assistant.chat(
                request(
                    'alice', {'provider': 'openai', 'message': 'x', 'context': {'items': [{'kind': 'note', 'id': 'b'}]}}
                )
            )
        )
    assert exc.value.status_code == 404
    with pytest.raises(Exception) as exc:
        asyncio.run(
            assistant.chat(
                request(
                    'alice',
                    {'provider': 'openai', 'message': 'x', 'context': {'items': [{'kind': 'email', 'id': 'x'}]}},
                )
            )
        )
    assert exc.value.status_code == 422


def test_tool_results_preserved_as_untrusted_in_followup(monkeypatch, database):
    from myai.base.database import ChatMessage, Session
    from myai.engine.prompt_security import GUARD_OPEN

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    db = assistant.SessionLocal()
    db.add(
        Session(
            id='s',
            owner='alice',
            name='Chat',
            endpoint_url='https://api.openai.com/v1',
            model='gpt-synthetic',
            headers={},
        )
    )
    db.flush()
    db.add(ChatMessage(id='u', session_id='s', role='user', content='Finde meine Notiz'))
    db.add(
        ChatMessage(
            id='a',
            session_id='s',
            role='assistant',
            content='Gefunden',
            meta_data=json.dumps(
                {
                    'tool_events': [
                        {
                            'tool': 'manage_documents',
                            'command': '{"action":"read","document_id":"note-123"}',
                            'call': '{"action":"read","document_id":"note-123"}',
                            'output': 'Dokument gelesen.',
                            'result': 'Notizinhalt 123',
                            'guard': True,
                            'exit_code': 0,
                            'status': 'completed',
                        }
                    ]
                }
            ),
        )
    )
    db.commit()
    db.close()
    captured = []
    import myai.engine.agent_loop as loop

    async def model(url, model, messages, **kwargs):
        captured.append(copy.deepcopy(messages))
        yield 'data: {"delta":"Ok"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Ändere diese', 'session_id': 's'})
        )
        return [chunk async for chunk in response.body_iterator]

    asyncio.run(run())
    model_messages = captured[0]
    # The earlier step stands as the call of the assistant and the guarded answer of the tool.
    assert any(
        call['function']['name'] == 'manage_documents' and 'note-123' in call['function']['arguments']
        for m in model_messages
        for call in m.get('tool_calls', ())
    )
    assert any(
        m['role'] == 'tool' and GUARD_OPEN in m['content'] and 'Notizinhalt 123' in m['content'] for m in model_messages
    )


def test_chat_retry_can_confirm_a_saved_turn_without_running_it_again(monkeypatch, database):
    import uuid
    from fastapi import HTTPException
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    turn = str(uuid.uuid4())
    body = {'provider': 'openai', 'message': 'Fiktive Frage', 'client_turn_id': turn}
    calls = []

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def model(*args, **kwargs):
            calls.append(True)
            entered.set()
            await release.wait()
            yield 'data: {"delta":"Fiktive Teilantwort."}\n\n'
            yield 'data: {"error":"incomplete_output","code":"incomplete_output","reason":"output_limit"}\n\n'

        monkeypatch.setattr(loop, 'stream_agent_loop', model)

        async def submit():
            reply = await assistant.chat(request('alice', body))
            return [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            first = group.create_task(submit())
            await entered.wait()
            overlap = await submit()
            assert any('bereits' in frame.get('error', '') for frame in overlap)
            release.set()

        receipt = assistant.saved_turn(turn, request('alice'))
        with pytest.raises(HTTPException) as denied:
            assistant.saved_turn(turn, request('bob'))
        assert denied.value.status_code == 404
        assert any(frame.get('session_id') == receipt['session_id'] for frame in first.result())
        assert await submit() == [{'type': 'turn_already_saved', **receipt}]
        saved = assistant.session_history(receipt['session_id'], request('alice'))['messages']
        assert [row['role'] for row in saved] == ['user', 'assistant']
        assert saved[0]['id'] == receipt['user_message_id']
        assert 'Fiktive Teilantwort.' in saved[1]['content'] and saved[1]['metadata']['stopped']

    asyncio.run(run())
    assert calls == [True]


def test_memory_and_skills_selected_only_relevant_and_owned(monkeypatch, tmp_path, database):
    import myai.engine.constants as constants
    import myai.api.prefs_routes as prefs
    from myai.services.memory.skills import SkillsManager

    monkeypatch.setattr(constants, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(constants, 'MEMORY_FILE', str(tmp_path / 'memory.json'))
    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    (tmp_path / 'memory.json').write_text(
        json.dumps(
            [
                {'owner': 'alice', 'text': 'Segeln Lieblingssport'},
                {'owner': 'bob', 'text': 'Segeln Bob geheim'},
                {'owner': 'alice', 'character': 'Other Persona', 'text': 'Segeln fremde Persona'},
                {'owner': 'alice', 'character': 'Fiona', 'text': 'Segeln Fiona Erinnerung'},
                {'owner': 'alice', 'text': 'Kuchen anderer Inhalt'},
            ]
        ),
        encoding='utf-8',
    )
    manager = SkillsManager(str(tmp_path))
    manager.add_skill(
        name='segeln',
        description='Segeln planen',
        when_to_use='Segeln planen',
        procedure=['Schritt Boot'],
        status='published',
        owner='alice',
    )
    manager.add_skill(
        name='fremd',
        description='Segeln planen',
        when_to_use='Segeln planen',
        procedure=['Bob Geheimschritt'],
        status='published',
        owner='bob',
    )
    selected, receipt = assistant._relevant_saved_context(
        'alice', 'Segeln planen', memories=True, skills=True, persona_name='Fiona'
    )
    assert {item['type'] for item in receipt} == {'memory', 'skill'}
    text = json.dumps(selected, ensure_ascii=False)
    assert 'Lieblingssport' in text and 'Schritt Boot' in text and 'Fiona Erinnerung' in text
    assert 'Bob geheim' not in text and 'Geheimschritt' not in text and 'fremde Persona' not in text
    # A small memory goes along whole; what did not match is only background.
    background = [item['content'] for item in selected if 'Kuchen anderer Inhalt' in item['content']]
    assert len(background) == 1 and assistant.SMALL_MEMORY_LABEL in background[0]
    assert assistant._relevant_saved_context('alice', 'Segeln planen', memories=False, skills=False) == ([], [])
    # A6: a skill named in the message, also when skills are not selected for the chat; never Bob's,
    # never a draft, and without matching words.
    manager.add_skill(
        name='segeln-zwei',
        description='Segeln planen',
        when_to_use='Segeln planen',
        procedure=['Zweiter Schritt'],
        status='published',
        owner='alice',
    )
    manager.add_skill(
        name='entwurf', description='x', when_to_use='y', procedure=['Entwurfsschritt'], status='draft', owner='alice'
    )
    manager.add_skill(
        name='bobs-plan', description='x', when_to_use='y', procedure=['Bobs Schritt'], status='published', owner='bob'
    )
    named, _ = assistant._relevant_saved_context(
        'alice', 'Führe den Skill „Segeln“ aus und plane Segeln', skills=True, named_skill_only=True
    )
    text = json.dumps(named, ensure_ascii=False)
    assert 'Schritt Boot' in text and 'Zweiter Schritt' not in text and len(named) == 1
    for name in ('Entwurf', 'Bobs Plan', 'fremd'):
        found, _ = assistant._relevant_saved_context(
            'alice', f'Führe den Skill „{name}“ aus', skills=True, named_skill_only=True
        )
        assert found == []
    bare, _ = assistant._relevant_saved_context(
        'alice', 'Skill „segeln-zwei“ bitte', skills=True, named_skill_only=True
    )
    assert 'Zweiter Schritt' in json.dumps(bare, ensure_ascii=False)
    prefs._save_for_user('alice', {'memory_enabled': False})
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    sent = []

    async def model(url, name, messages, **kwargs):
        sent.extend(messages)
        yield 'data: {"delta":"Gern."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', model)

    async def ask():
        # Another window still has the switch on: no error, the answer comes without the memories.
        body = {'provider': 'openai', 'message': 'Segeln planen', 'context': {'memories': True}}
        response = await assistant.chat(request('alice', body))
        return ''.join([chunk async for chunk in response.body_iterator])

    reply = asyncio.run(ask())
    assert 'Gern.' in reply and '"error"' not in reply
    assert 'Lieblingssport' not in json.dumps(sent, ensure_ascii=False)


def test_persona_and_selected_note_in_real_provider_payload(monkeypatch, database):
    import httpx
    import myai.app.network as network
    from contextlib import contextmanager
    from myai.base.database import Note

    Note.__table__.create(database)
    db = assistant.SessionLocal()
    db.add(Note(id='selected', owner='alice', title='Selected', content='Own source exactly', note_type='note'))
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    seen = []

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"Antwort"}}]}\n\ndata: [DONE]\n\n',
            headers={'content-type': 'text/event-stream'},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(network, 'network_access', fake_network)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': 'Fasse das zusammen',
                    'persona': {'name': 'Fiona', 'system_prompt': 'Speak kindly'},
                    'context': {'items': [{'kind': 'note', 'id': 'selected'}]},
                },
            )
        )
        return [chunk async for chunk in response.body_iterator]

    events = asyncio.run(run())
    assert not any('"error"' in chunk for chunk in events), events
    text = json.dumps(seen[0], ensure_ascii=False)
    assert all(value in text for value in ('Fiona', 'Speak kindly', 'Own source exactly', 'Antworte auf Deutsch'))
    assert any('context_receipt' in chunk for chunk in events)


def test_web_tools_opt_in_guard_and_context_cleanup(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from myai.assistant_context import web_request

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    model_calls, executions = [], []

    async def fake_model(candidates, messages, **kwargs):
        model_calls.append(kwargs)
        if len(model_calls) == 1:
            call = {'id': 'search', 'name': 'web_search', 'arguments': json.dumps({'query': 'aktuelle Preise'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Hier die Quellen."}\n\n'
        yield 'data: [DONE]\n\n'

    async def fake_execute(block, **kwargs):
        executions.append((block.tool_type, dict(web_request.get())))
        return ('web_search', {'response': 'synthetic source', 'exit_code': 0})

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(loop, 'execute_tool_block', fake_execute)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'aktuelle Preise', 'context': {'web': True}})
        )
        chunks = [chunk async for chunk in response.body_iterator]
        assert web_request.get() is None
        return chunks

    chunks = asyncio.run(run())
    assert executions == [
        (
            'web_search',
            {
                'enabled': True,
                'message': 'aktuelle Preise',
                'owner': 'alice',
                'active': True,
                'language': 'de',
                'session_id': executions[0][1]['session_id'],
                'known_addresses': True,
                'page_part': 12000,
            },
        )
    ]
    assert executions[0][1]['session_id']
    assert {'web_search', 'web_fetch'} <= {schema['function']['name'] for schema in model_calls[0]['tools']}
    assert any('web_search' in chunk and 'tool_output' in chunk for chunk in chunks)


def test_plain_greeting_skips_tools_and_keeps_language_instructions(monkeypatch, database):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls = []

    async def fake_model(candidates, messages, **kwargs):
        calls.append((messages, kwargs.get('tools')))
        yield 'data: {"delta":"Hallo!"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run(message, web):
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': message, 'context': {'web': web}})
        )
        chunks = [chunk async for chunk in response.body_iterator]
        assert not any('"error"' in chunk for chunk in chunks), chunks

    asyncio.run(run('Hi, wie gehts?', True))
    asyncio.run(run('Hallo, wer ist aktuell Bürgermeister?', True))
    asyncio.run(run('Hallo, wer ist aktuell Bürgermeister?', False))
    assert not calls[0][1]
    assert 'Antworte auf Deutsch' in str(calls[0][0])
    assert 'web_search' in {schema['function']['name'] for schema in calls[1][1]}
    assert 'web_search' not in {schema['function']['name'] for schema in calls[2][1]}


def test_spoken_message_adds_the_voice_instruction_after_name_and_personality(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from myai import assistant_name

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    monkeypatch.setattr(assistant_name, 'name_for', lambda owner: 'Jarvis')
    calls = []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(messages)
        yield 'data: {"delta":"Gern."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run(**extra):
        body = {'provider': 'openai', 'message': 'Hallo, wie geht es dir?', **extra}
        response = await assistant.chat(request('alice', body))
        chunks = [chunk async for chunk in response.body_iterator]
        assert not any('"error"' in chunk for chunk in chunks), chunks

    asyncio.run(run(spoken=True))
    asyncio.run(run())
    asyncio.run(run(spoken=False, persona={'name': 'Anna', 'system_prompt': 'Sprich freundlich.'}))
    asyncio.run(run(spoken=True, persona={'name': 'Anna', 'system_prompt': 'Sprich freundlich.'}))
    system = [[m['content'] for m in messages if m['role'] == 'system'] for messages in calls]
    instruction = spoken_instruction('alice')
    assert instruction in system[0] and instruction not in system[1] and instruction not in system[2]
    assert 'Diese Nachricht wurde gesprochen' not in json.dumps(calls[1], ensure_ascii=False)
    # Name, personality and language come first; the voice rule follows them.
    named = next(i for i, text in enumerate(system[0]) if 'Dein Name ist Jarvis' in text)
    language = next(i for i, text in enumerate(system[0]) if text.startswith('Antworte auf Deutsch.'))
    assert named < language < system[0].index(instruction)
    persona = next(i for i, text in enumerate(system[3]) if 'Sprich freundlich.' in text)
    assert persona < system[3].index(instruction)
    for text in ('Keine Listen', 'Emojis', 'am siebzehnten November', 'kurze Rückfrage'):
        assert text in instruction
    with pytest.raises(HTTPException) as invalid:
        asyncio.run(run(spoken='yes'))
    assert invalid.value.status_code == 422


def test_spoken_deep_research_keeps_its_report_form(monkeypatch, database):
    from myai import search_settings

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    monkeypatch.setattr(search_settings, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'brave' if owner == 'alice' else None)
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: 'synthetic-search-key')
    started = []
    patch_assistant(monkeypatch, '_start_chat', lambda owner, pending, **kwargs: started.append(pending) or 'started')
    body = {
        'provider': 'openai',
        'message': 'Recherchiere Segelboote.',
        'mode': 'deep_research',
        'spoken': True,
        'context': {'web': True},
    }
    assert asyncio.run(assistant.chat(request('alice', body))) == 'started'
    assert 'Diese Nachricht wurde gesprochen' not in json.dumps(started[0]['messages'], ensure_ascii=False)
    assert 'Antworte auf Deutsch' in json.dumps(started[0]['messages'], ensure_ascii=False)


def test_model_only_sees_memory_actions_authorized_for_this_turn(monkeypatch, database, tmp_path):
    import myai.engine.agent_loop as loop
    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls = []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(
            (messages[0]['content'], {tool['function']['name']: tool['function'] for tool in kwargs.get('tools') or []})
        )
        yield 'data: {"delta":"Verstanden."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    prefs_routes._save_for_user('alice', {'myai_memory_writes': False})

    async def send(memory):
        response = await assistant.chat(
            request(
                'alice',
                {'provider': 'openai', 'message': 'Sagt dir grüner Tee etwas?', 'context': {'memories': memory}},
            )
        )
        return [chunk async for chunk in response.body_iterator]

    for permission in (False, True):
        assert not any('"error"' in chunk for chunk in asyncio.run(send(permission)))
    assert 'manage_memory' not in calls[0][1] and 'manage_memory' not in calls[0][0]
    params = calls[1][1]['manage_memory']['parameters']['properties']
    assert params['action']['enum'] == ['list', 'search']
    assert 'source_excerpt' not in params and 'memory_id' not in params


def test_explicit_project_and_document_end_to_end_owner_and_receipts(monkeypatch, database):
    import myai.context_sources as sources
    import myai.engine.agent_loop as loop
    from myai.base.database import Project, ProjectSource, Document, Session, ProjectFileVersion

    for table in (Project.__table__, ProjectSource.__table__, ProjectFileVersion.__table__, Document.__table__):
        table.create(database)
    monkeypatch.setattr(sources, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add_all(
        [
            Project(
                id='pa', owner='alice', name='Alpha', instructions='Use project style', context='Project background'
            ),
            Project(id='pb', owner='bob', name='Other', instructions='Bob secret'),
        ]
    )
    db.add_all(
        [
            Document(id='da', owner='alice', title='Own', current_content='Own document'),
            Document(id='db', owner='bob', title='Other', current_content='Bob document'),
        ]
    )
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    captured = []

    async def model(url, model, messages, **kwargs):
        captured.append(copy.deepcopy(messages))
        yield 'data: {"delta":"Ok"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run(context):
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Nutze diese', 'context': context})
        )
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run({'project_id': 'pa', 'document_id': 'da'}))
    payload = json.dumps(captured[0])
    assert all(value in payload for value in ('Use project style', 'Project background', 'Own document'))
    assert 'Bob secret' not in payload and 'Bob document' not in payload
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    receipt = next(event['data'] for event in events if event.get('type') == 'context_receipt')
    assert {item['id'] for item in receipt} == {'pa', 'da'}
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    db = assistant.SessionLocal()
    try:
        assert db.query(Session).filter_by(id=sid, owner='alice').one().folder == 'Alpha'
    finally:
        db.close()
    with pytest.raises(Exception) as exc:
        asyncio.run(run({'document_id': 'db'}))
    assert exc.value.status_code == 404
    with pytest.raises(Exception) as exc:
        asyncio.run(run({'project_id': 'pb'}))
    assert exc.value.status_code == 404


def test_web_search_sources_survive_sse_and_history_metadata(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from myai.app.device_chat_records import export_with_blocked

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls = []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            call = {'id': 'search', 'name': 'web_search', 'arguments': json.dumps({'query': 'OpenAI example'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Mit Quelle."}\n\n'
        yield 'data: [DONE]\n\n'

    async def fake_execute(block, **kwargs):
        sources = [{'title': 'Synthetic source', 'url': 'https://example.invalid/article'}]
        return (
            'web_search',
            {'output': 'Synthetic excerpt\n\n<!-- SOURCES:' + json.dumps(sources) + ' -->', 'exit_code': 0},
        )

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(loop, 'execute_tool_block', fake_execute)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Suche OpenAI', 'context': {'web': True}})
        )
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    assert any(
        event.get('type') == 'web_sources' and event['data'][0]['url'] == 'https://example.invalid/article'
        for event in events
    )
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    metadata = assistant._history('alice', sid, include_metadata=True)[-1]['metadata']
    assert metadata['web_sources'][0]['url'] == 'https://example.invalid/article'
    from myai.base.database import Project

    with assistant.SessionLocal() as db:
        Project.__table__.create(db.connection(), checkfirst=True)
        records, blocked = export_with_blocked(db, 'alice', limit=10)
        assert not blocked
    (chat,) = records
    answer = chat['values']['messages'][-1]
    assert answer['role'] == 'assistant' and answer['metadata'] == metadata


def test_existing_web_tool_dispatch_uses_authorized_bridge(monkeypatch, database):
    import myai.engine.agent_loop as loop
    import myai.web_access as bridge
    from myai.assistant_context import approved_model, web_request

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls, seen = [], []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            call = {'id': 'q', 'name': 'web_search', 'arguments': json.dumps({'query': 'aktuelle Preise'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Gefunden."}\n\n'
        yield 'data: [DONE]\n\n'

    async def fake_bridge(content, ctx, *, include_cache_key=False):
        assert include_cache_key is True
        seen.append((approved_model.get(), web_request.get(), content))
        return {
            'output': 'Result\n\n<!-- SOURCES:[{"title":"Beleg","url":"https://example.invalid/"}] -->',
            'exit_code': 0,
        }

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(bridge, 'execute_search', fake_bridge)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'aktuelle Preise', 'context': {'web': True}})
        )
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(chunk[6:]) for chunk in asyncio.run(run()) if chunk.startswith('data: {')]
    assert seen and seen[0][0] == ('https://api.openai.com/v1', 'gpt-synthetic'), events
    assert seen[0][1]['message'] == 'aktuelle Preise'
    assert any(event.get('type') == 'web_sources' for event in events)
    assert any(
        event.get('type') == 'tool_output' and event.get('tool') == 'web_search' and event.get('exit_code') == 0
        for event in events
    )


def test_owner_scoped_session_creation_with_project_has_no_credentials(monkeypatch, database):
    from myai.base.database import Project, Session

    Project.__table__.create(database)
    db = assistant.SessionLocal()
    db.add_all([Project(id='pa', owner='alice', name='Alpha'), Project(id='pb', owner='bob', name='Beta')])
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    result = asyncio.run(
        assistant.create_session(
            request('alice', {'name': 'Fiona Chat', 'provider': 'openai', 'important': True, 'project_id': 'pa'})
        )
    )
    assert result['folder'] == 'Alpha' and result['is_important']
    assert 'synthetic-key' not in json.dumps(result)
    assert assistant.session_history(result['id'], request('alice'))['folder'] == 'Alpha'
    assert assistant.sessions(request('alice'))['sessions'][0]['folder'] == 'Alpha'
    db = assistant.SessionLocal()
    try:
        assert db.query(Session).filter_by(id=result['id']).one().headers == {}
    finally:
        db.close()
    with pytest.raises(Exception) as exc:
        asyncio.run(
            assistant.create_session(request('alice', {'name': 'Foreign', 'provider': 'openai', 'project_id': 'pb'}))
        )
    assert exc.value.status_code == 404
    with pytest.raises(Exception):
        assistant.session_history(result['id'], request('bob'))


def test_persona_expand_only_selected_model_without_tools_or_session(monkeypatch, database):
    import myai.engine.llm_core as core
    from myai.base.database import Session
    from myai.assistant_context import approved_model

    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    captured = []

    async def fake_stream(url, model, messages, **kwargs):
        captured.append((url, model, messages, kwargs, approved_model.get()))
        yield 'data: {"delta":"private thinking","thinking":true}\n\n'
        yield 'data: {"delta":"Hilfreiche Persona"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(core, 'stream_llm', fake_stream)
    result = asyncio.run(
        assistant.expand_persona(request('alice', {'provider': 'openai', 'name': 'Fiona', 'prompt': 'Sei freundlich'}))
    )
    assert result == {'success': True, 'prompt': 'Hilfreiche Persona'}
    assert captured[0][-1] == ('https://api.openai.com/v1', 'gpt-synthetic')
    assert 'tools' not in captured[0][3]
    assert approved_model.get() is None
    db = assistant.SessionLocal()
    try:
        assert db.query(Session).count() == 0
    finally:
        db.close()
    with pytest.raises(Exception):
        asyncio.run(assistant.expand_persona(request('bob', {'provider': 'openai', 'name': 'Fiona'})))


def test_web_is_neither_advertised_nor_executed_when_disabled(monkeypatch, database):
    import myai.engine.agent_loop as loop
    import myai.web_access as bridge

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls, reached = [], []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            call = {'id': 'q', 'name': 'web_search', 'arguments': json.dumps({'query': 'synthetic'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Nicht gesucht."}\n\n'
        yield 'data: [DONE]\n\n'

    async def forbidden(*args, **kwargs):
        reached.append(True)
        return {'output': 'should not run', 'exit_code': 0}

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(bridge, 'execute_search', forbidden)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'synthetic', 'context': {'web': False}})
        )
        return [chunk async for chunk in response.body_iterator]

    asyncio.run(run())
    assert reached == []
    assert not ({'web_search', 'web_fetch'} & {schema['function']['name'] for schema in calls[0]['tools']})


def test_branch_copies_through_exact_saved_message_and_keeps_project(database):
    from datetime import datetime
    from myai.base.database import ChatMessage, Project, Session

    Project.__table__.create(database)
    timestamp = datetime(2026, 11, 24, 12, 0)
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='p', owner='alice', name='Beispiel'))
        db.add(
            Session(
                id='original',
                owner='alice',
                folder='Beispiel',
                name='Werbung',
                model='synthetic',
                endpoint_url='',
                headers={},
            )
        )
        db.add_all(
            [
                ChatMessage(id='m-01', session_id='original', role='user', timestamp=timestamp, content='Erste Frage'),
                ChatMessage(
                    id='m-02',
                    session_id='original',
                    role='assistant',
                    timestamp=timestamp,
                    content='Erste Antwort',
                    meta_data=json.dumps({'tool_events': [{'status': 'started'}], 'memory_proposals': [{}]}),
                ),
                ChatMessage(id='m-03', session_id='original', role='user', timestamp=timestamp, content='Später'),
            ]
        )
    with pytest.raises(HTTPException) as error:
        assistant.branch_chat('original', 'm-02', request('bob'))
    assert error.value.status_code == 404
    result = assistant.branch_chat('original', 'm-02', request('alice'))
    branch = assistant.session_history(result['id'], request('alice'))
    assert branch['folder'] == 'Beispiel'
    assert [message['content'] for message in branch['messages']] == ['Erste Frage', 'Erste Antwort']
    assert all('metadata' not in message for message in branch['messages'])
    assert all(message['id'] not in ('m-01', 'm-02') for message in branch['messages'])
    assert len(assistant.session_history('original', request('alice'))['messages']) == 3
