import asyncio
import copy
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from test_assistant_credentials import database, request
from assistant_patch import patch_assistant
from test_context_memory_flow import _collect, _events, _isolate, _messages, _session
from test_local_chat_search import myai_client
from myai.base.database import ChatMessage, Document, DocumentVersion, Project, Session
from myai import assistant, conversation_search, document_read
from sqlalchemy import text
from myai.engine import session_search


def test_compacted_search_only_returns_matches_at_or_before_its_owned_boundary(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'current')
    _session('alice', 'other')
    _session('bob', 'foreign')
    _messages(
        'current',
        [
            ('user', 'Archivcode ALT-17'),
            ('assistant', 'Festgehalten.'),
            ('user', 'Archivcode NEU-32'),
            ('assistant', 'Neue Nachricht.'),
        ],
    )
    _messages('other', [('user', 'Archivcode ANDERER')])
    _messages('foreign', [('user', 'Archivcode FREMDER')])
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    assert session_search.search_compacted_session('Archivcode', 'alice', 'current', 'other-msg-000') == []
    assert session_search.search_compacted_session('Archivcode', 'bob', 'current', 'current-msg-001') == []
    (match,) = session_search.search_compacted_session('Archivcode', 'alice', 'current', 'current-msg-001')
    assert match.content == 'Archivcode ALT-17'


@pytest.mark.parametrize('use_fts', [False, True])
def test_requested_chat_tool_sends_short_own_excerpts_only(monkeypatch, tmp_path, database, use_fts):
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'past')
    _session('alice', 'current')
    _session('bob', 'foreign')
    _session('alice', 'private')
    _session('alice', 'legacy-private')
    with assistant.SessionLocal.begin() as db:
        db.get(Session, 'private').name = 'Nobody'
        db.get(Session, 'legacy-private').name = '\tIncognito\u2003'
    _messages('past', [('user', 'Nordsee mit dem Zug. ' + 'innen ' * 1500 + 'ENDE-NICHT-SENDEN')])
    _messages('current', [('user', 'Nordsee aktuell')] * 6)
    _messages('foreign', [('user', 'Nordsee fremde Daten')])
    _messages('private', [('user', 'Nordsee vertraulich eins')] * 6)
    _messages('legacy-private', [('user', 'Nordsee vertraulich zwei')] * 6)
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    if use_fts:
        with database.begin() as db:
            db.execute(text('CREATE VIRTUAL TABLE chat_messages_fts USING fts5(content, message_id UNINDEXED)'))
            db.execute(text('INSERT INTO chat_messages_fts SELECT content, id FROM chat_messages'))

    sent = []

    async def model(candidates, messages, **kwargs):
        sent.append((copy.deepcopy(messages), copy.deepcopy(kwargs.get('tools'))))
        if len(sent) == 1:
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [{'id': 'tool1', 'name': 'search_chats', 'arguments': '{"query":"Nordsee"}'}],
                    }
                )
                + '\n\n'
            )
        else:
            yield 'data: {"delta":"[Unser früheres Gespräch](#session-past): Mit dem Zug."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    events = _events(
        _collect(
            asyncio.run(
                assistant.chat(
                    request(
                        'alice',
                        {
                            'provider': 'openai',
                            'session_id': 'current',
                            'message': 'Was hatten wir zur Nordsee entschieden?',
                        },
                    )
                )
            )
        )
    )
    assert not [e for e in events if e.get('error')], events
    schema = [s for s in sent[0][1] if s['function']['name'] == 'search_chats']
    assert len(schema) == 1 and set(schema[0]['function']['parameters']['properties']) == {
        'query',
        'message_id',
        'offset',
    }
    output = next(e['output'] for e in events if e.get('type') == 'tool_output' and e.get('tool') == 'search_chats')
    (match,) = json.loads(output)['matches']
    assert match['session_id'] == 'past' and match['message_id'] == 'past-msg-000'
    assert len(match['excerpt']) <= 240
    prompt = json.dumps(sent[1][0], ensure_ascii=False)
    assert 'Nordsee mit dem Zug' in prompt
    assert 'ENDE-NICHT-SENDEN' not in prompt and 'fremde Daten' not in prompt
    assert 'vertraulich eins' not in prompt and 'vertraulich zwei' not in prompt
    receipt = assistant._history('alice', 'current', include_metadata=True)[-1]['metadata']['tool_events'][0]
    assert receipt['tool'] == 'search_chats' and 'mit dem Zug' not in receipt['output']
    assert receipt['sources'] == [{'session_id': 'past', 'message_id': 'past-msg-000'}]
    manual = session_search.search_session_messages('Nordsee', owner='alice', limit=30, context_messages=0)
    assert {'private', 'legacy-private'} <= {item.session_id for item in manual}


@pytest.mark.parametrize('use_fts', [False, True])
def test_project_search_scopes_results_and_rechecks_moved_chat(monkeypatch, tmp_path, database, use_fts):
    _isolate(monkeypatch, tmp_path)
    for owner, sid in [('alice', 'same'), ('alice', 'other'), ('bob', 'foreign')]:
        _session(owner, sid)
        _messages(sid, [('assistant', 'Nordlicht ' + sid)])
    with assistant.SessionLocal.begin() as db:
        db.get(Session, 'same').folder = 'Entwurf'
        db.get(Session, 'other').folder = 'Anderes'
        db.get(Session, 'foreign').folder = 'Entwurf'
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    if use_fts:
        with database.begin() as db:
            db.execute(text('CREATE VIRTUAL TABLE chat_messages_fts USING fts5(content, message_id UNINDEXED)'))
            db.execute(text('INSERT INTO chat_messages_fts SELECT content, id FROM chat_messages'))
    access = {
        'owner': 'alice',
        'active': True,
        'other_chats': True,
        'remaining': 2,
        'matches': {},
        'reads_left': 2,
        'project_name': 'Entwurf',
    }
    token = conversation_search.authority.set(access)
    try:

        def tool(payload):
            return conversation_search.execute(SimpleNamespace(content=payload), 'alice')[1]

        (match,) = json.loads(tool('Nordlicht')['output'])['matches']
        assert match['session_id'] == 'same'
        assert 'Nordlicht same' in tool('{"message_id":"same-msg-000"}')['output']
        with assistant.SessionLocal.begin() as db:
            db.get(Session, 'same').folder = None
        assert tool('{"message_id":"same-msg-000"}')['exit_code'] == 1
    finally:
        conversation_search.authority.reset(token)


@pytest.mark.parametrize('use_fts', [False, True])
def test_a_chat_without_memory_is_never_a_source_for_another_chat(monkeypatch, tmp_path, database, use_fts):
    """N1 f: what MyAI takes from earlier chats (search, reading a hit) never comes from a chat
    „Nichts über mich mitgeben“; the person's own search still finds it, and so it is no hole in the list of chats."""
    from myai import about_me
    from myai.engine.tools.search import do_search_chats

    _isolate(monkeypatch, tmp_path)
    for chat in ('offen', 'ruhig', 'jetzt'):
        _session('alice', chat)
        _messages(chat, [('user', f'Nordsee im Chat {chat}')])
    page = about_me.empty()
    page['quiet']['ruhig'] = {'on': True, 'at': 5}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {about_me.PREF: page})
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    if use_fts:
        with database.begin() as db:
            db.execute(text('CREATE VIRTUAL TABLE chat_messages_fts USING fts5(content, message_id UNINDEXED)'))
            db.execute(text('INSERT INTO chat_messages_fts SELECT content, id FROM chat_messages'))
    access = {
        'owner': 'alice',
        'active': True,
        'other_chats': True,
        'session_id': 'jetzt',
        'remaining': 2,
        'matches': {'ruhig-msg-000': 'ruhig'},
        'reads_left': 2,
    }
    token = conversation_search.authority.set(access)
    try:

        def tool(payload):
            return conversation_search.execute(SimpleNamespace(content=payload), 'alice')[1]

        (match,) = json.loads(tool('Nordsee')['output'])['matches']
        assert match['session_id'] == 'offen'
        # A hit found before the chat was switched to „Nichts über mich mitgeben“ cannot be read any more.
        assert tool('{"message_id":"ruhig-msg-000"}')['exit_code'] == 1
    finally:
        conversation_search.authority.reset(token)
    # The agent's own tool (do_search_chats) and the person's search list.
    found = asyncio.run(do_search_chats('Nordsee', owner='alice'))['results']
    assert 'Chat offen' in found or 'offen' in found
    assert 'ruhig' not in found
    own = session_search.search_session_messages('Nordsee', owner='alice', limit=30, context_messages=0)
    assert {'offen', 'ruhig', 'jetzt'} <= {item.session_id for item in own}


def test_chat_search_context_gate_and_bounds():
    from myai.assistant_context import specialist_mode
    from myai.specialists import allowed_tools

    assert conversation_search.allowed_for_turn({})
    assert not conversation_search.allowed_for_turn({'chat_history': False, 'previous_chats': True})
    assert not conversation_search.allowed_for_turn({'previous_chats': False})
    assert 'search_chats' not in allowed_tools()
    token = conversation_search.authority.set({'active': True, 'other_chats': True})
    try:
        assert 'search_chats' in allowed_tools()
        specialist = specialist_mode.set('research')
        try:
            assert 'search_chats' not in allowed_tools()
        finally:
            specialist_mode.reset(specialist)
    finally:
        conversation_search.authority.reset(token)


def test_search_reads_only_current_hits_and_rechecks_privacy(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'past')
    _messages('past', [('assistant', 'Nordsee ' + 'a' * conversation_search.READ_SIZE + ' Endpunkt')])
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    access = {'owner': 'alice', 'active': True, 'other_chats': True, 'remaining': 2, 'matches': {}, 'reads_left': 2}
    token = conversation_search.authority.set(access)

    def tool(content):
        return conversation_search.execute(SimpleNamespace(content=content), 'alice')[1]

    try:
        target = {'message_id': 'past-msg-000'}
        assert tool(json.dumps(target))['exit_code'] == 1
        assert tool('Nordsee')['exit_code'] == 0
        first = json.loads(tool(json.dumps(target))['output'])
        assert first['truncated'] and 'Endpunkt' not in first['content']
        second = json.loads(tool(json.dumps({**target, 'offset': first['next_offset']}))['output'])
        assert second['next_offset'] is None and second['content'].endswith(' Endpunkt')
        assert tool(json.dumps(target))['exit_code'] == 1

        access['reads_left'] = 2
        with assistant.SessionLocal.begin() as db:
            db.get(Session, 'past').name = 'Incognito'
        assert tool(json.dumps(target))['exit_code'] == 1
    finally:
        conversation_search.authority.reset(token)


@pytest.mark.parametrize('scenario', ['clear', 'ambiguous', 'history-disabled'])
def test_turn_uses_an_earlier_report_to_create_a_chat_document(monkeypatch, tmp_path, database, scenario):
    _isolate(monkeypatch, tmp_path)
    for model in (Document, DocumentVersion):
        model.__table__.create(database)
    _session('alice', 'past')
    _session('alice', 'current')
    report = '# Garten-Research\n\n' + ('Konkrete Forschungsergebnisse. ' * 20) + '\nDie Kennzahl war 37,8 Prozent.'
    _messages('past', [('assistant', report)])
    if scenario == 'ambiguous':
        _session('alice', 'other-report')
        _messages('other-report', [('assistant', '# Garten-Research\nBericht mit den Daten der zweiten Kampagne.')])
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(document_read, 'SessionLocal', assistant.SessionLocal)
    calls = []
    phrase = 'Die Kennzahl war 37,8 Prozent.'

    async def model(candidates, messages, **kwargs):
        context = json.dumps(messages, ensure_ascii=False)
        calls.append(context)
        tools = {schema['function']['name'] for schema in kwargs['tools']}
        if scenario == 'history-disabled':
            assert 'search_chats' not in tools
            assert phrase not in context
            yield 'data: {"delta":"Der Gesprächsverlauf ist ausgeschaltet."}\n\n'
        elif len(calls) == 1:
            assert {'manage_documents', 'search_chats'} <= tools
            assert phrase not in context
            name, args = 'search_chats', {'query': 'Garten'}
        elif scenario == 'ambiguous':
            assert '# Garten-Research' in context and 'other-report' in context and 'past-msg-000' in context
            yield 'data: {"delta":"Welchen Bericht meinst du, den ersten oder den zur zweiten Kampagne?"}\n\n'
        elif len(calls) == 2:
            assert 'past-msg-000' in context and phrase not in context
            name, args = 'search_chats', {'message_id': 'past-msg-000'}
        elif len(calls) == 3:
            assert phrase in context
            name, args = (
                'manage_documents',
                {
                    'action': 'create',
                    'title': 'Garten-Research',
                    'content': '# Bericht\n' + phrase + '\n[Quelle](#session-past)',
                },
            )
        else:
            assert 'herunterladen kann es die Person im Dokument' in context
            yield 'data: {"delta":"Als Word herunterladen kannst du es im Dokument."}\n\n'
        if 'name' in locals():
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [{'id': f'tool{len(calls)}', 'name': name, 'arguments': json.dumps(args)}],
                    }
                )
                + '\n\n'
            )
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'session_id': 'current',
                    'message': 'Das mit dem Garten-Research hatten wir doch schon besprochen. Mach mir daraus eine Word-Datei.',
                    'context': {'chat_history': scenario != 'history-disabled'},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert not [event for event in events if event.get('error')], events
    reply = ''.join(event.get('delta', '') for event in events)
    with assistant.SessionLocal() as db:
        documents = db.query(Document).all()
        if scenario == 'clear':
            (doc,) = documents
            assert doc.session_id == 'current' and doc.owner == 'alice'
            assert phrase in doc.current_content and '#session-past' in doc.current_content
            assert f'#document-{doc.id}' in reply and 'Als Word herunterladen' in reply
        else:
            assert not documents
            assert ('Welchen Bericht' if scenario == 'ambiguous' else 'ausgeschaltet') in reply
    if scenario == 'clear':
        steps = [event for event in events if event.get('type') == 'tool_output']
        assert [event['tool'] for event in steps] == ['search_chats', 'search_chats', 'manage_documents']
        assert phrase not in steps[1]['output']
        metadata = assistant._history('alice', 'current', include_metadata=True)[-1]['metadata']
        assert metadata['tool_events'][1]['sources'] == [{'session_id': 'past', 'message_id': 'past-msg-000'}]
        # What was read stays out of the saved steps; the call that creates the document carries what the model wrote.
        assert phrase not in json.dumps(metadata['tool_events'][:2])


def test_chat_lists_and_history_can_be_read_in_pages(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    Project.__table__.create(database)  # the chat list names the area of a chat in a Vorhaben
    for owner, sid in [('alice', 'chat-a'), ('alice', 'chat-b'), ('alice', 'chat-c'), ('bob', 'chat-z')]:
        _session(owner, sid)
    _messages('chat-a', [('user', 'A'), ('assistant', 'B'), ('user', 'C'), ('assistant', 'D')])
    _messages('chat-b', [('user', 'Private cursor')])
    with assistant.SessionLocal.begin() as db:
        stamp = db.get(Session, 'chat-a').created_at
        db.query(Session).update({Session.created_at: stamp})
        stamp = db.get(ChatMessage, 'chat-a-msg-001').timestamp
        db.query(ChatMessage).filter(ChatMessage.session_id == 'chat-a').update({ChatMessage.timestamp: stamp})
        db.get(ChatMessage, 'chat-a-msg-000').timestamp = None

    with myai_client(monkeypatch) as client:
        path, headers = '/api/myai/assistant/sessions', {'x-synthetic-user': 'alice'}
        first = client.get(path, params={'limit': 2}, headers=headers).json()
        assert [item['id'] for item in first['sessions']] == ['chat-c', 'chat-b']
        second = client.get(path, params={'limit': 2, 'before': first['next_before']}, headers=headers).json()
        assert [item['id'] for item in second['sessions']] == ['chat-a'] and second['next_before'] is None
        assert client.get(path, params={'before': 'chat-z'}, headers=headers).status_code == 404
        history = path + '/chat-a'
        head = client.head(history, headers=headers)
        assert head.status_code == 204 and head.content == b''
        assert client.head(path + '/chat-z', headers=headers).status_code == 404
        assert client.head(path + '/missing', headers=headers).status_code == 404
        assert client.head(history).status_code == 401
        recent = client.get(history, params={'limit': 2}, headers=headers).json()
        assert [message['content'] for message in recent['messages']] == ['C', 'D']
        older = client.get(history, params={'limit': 2, 'before': recent['next_before']}, headers=headers).json()
        assert [message['content'] for message in older['messages']] == ['A', 'B'] and older['next_before'] is None
        assert client.get(history, params={'before': 'chat-b-msg-000'}, headers=headers).status_code == 404
        assert client.get(history, params={'limit': 101}, headers=headers).status_code == 422
        assert 'next_before' not in client.get(history, headers=headers).json()


@pytest.mark.parametrize('provider_rejects', [False, True])
def test_compacted_chat_uses_past_decision_memory_and_web_in_document(
    monkeypatch, tmp_path, database, provider_rejects
):
    from myai.base.database import DocumentProposal
    from myai import (
        context_sources,
        context_usage,
        conversation_context,
        document_collaboration,
        search_settings,
        web_access,
    )

    memory_file = _isolate(monkeypatch, tmp_path)
    memory = 'Für Piper bevorzuge ich Deutsch als Sprache.'
    memory_file.write_text(
        json.dumps(
            [
                {'id': 'language', 'owner': 'alice', 'text': memory},
                {'id': 'foreign-language', 'owner': 'bob', 'text': 'Piper: geheime Fremdsprache'},
            ]
        ),
        encoding='utf-8',
    )
    for table in (Document, DocumentVersion, DocumentProposal):
        table.__table__.create(database)
    for store in (session_search, context_sources, document_read, document_collaboration):
        monkeypatch.setattr(store, 'SessionLocal', assistant.SessionLocal)
    patch_assistant(monkeypatch, 'require_privilege', lambda *args, **kwargs: True)
    _session('alice', 'past')
    _session('alice', 'current')
    decision = 'Wir haben uns für Piper entschieden.'
    _messages('past', [('user', 'Welche Sprachsoftware?'), ('assistant', decision)])
    old = [
        ('user', 'Zunächst Linux verwenden. ' + 'Notizen zum Testablauf: nur Hintergrund. ' * 150),
        ('assistant', 'Linux vorgemerkt.'),
        ('user', 'Korrektur: Windows prüfen.'),
        ('assistant', 'Windows ist noch zu prüfen.'),
        ('user', 'Wann soll ich den Entwurf lesen?'),
        ('assistant', 'Der Entwurf ist noch offen.'),
    ]
    _messages('current', old)
    document_id = uuid4()
    original = '## Sprache\nOffene Auswahl.'
    with assistant.SessionLocal.begin() as db:
        db.add(
            Document(
                id=str(document_id), owner='alice', session_id='current', title='Sprachplan', current_content=original
            )
        )

    source_url = 'https://voice.example/releases'
    search_requests = []
    page_requests = []
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'brave' if owner == 'alice' else None)
    monkeypatch.setattr(
        search_settings, 'read_search_key', lambda owner: 'synthetic-brave' if owner == 'alice' else None
    )

    def public_download(url, search_key=None):
        if search_key is None:
            assert url == source_url
            page_requests.append(url)
            return {
                'text': 'Geprüfter Seiteninhalt: Beispielversion 9.0',
                'type': 'text/plain',
                'url': url,
                'partial': False,
            }
        assert urlsplit(url).hostname == 'api.search.brave.com' and search_key == 'synthetic-brave'
        (query,) = parse_qs(urlsplit(url).query)['q']
        search_requests.append(query)
        return {
            'text': json.dumps(
                {
                    'web': {
                        'results': [
                            {'title': 'Piper Versionshinweise', 'url': source_url, 'description': 'Beispielversion 9.0'}
                        ]
                    }
                }
            )
        }

    def measure(messages, *args, **kwargs):
        if any(m.get('metadata', {}).get('context_kind') == 'summary' for m in messages):
            tokens = 600
        else:
            tokens = 1020 if not provider_rejects and sum(m['role'] == 'tool' for m in messages) >= 2 else 900
        return {
            'input_tokens': tokens,
            'input_budget': 1000,
            'context_length': 128000,
            'blocking': tokens > 1000,
            'reason': 'input_budget' if tokens > 1000 else None,
            'hard_budget': 1000,
            'hard_budget_source': 'model_window',
        }

    async def summarize(url, model, messages, **kwargs):
        payload = messages[1]['content']
        # The last questions and answers stay word for word, unless the provider refuses the whole.
        assert 'Linux' in payload and ('Windows prüfen' in payload) == provider_rejects
        assert 'Beispielversion' not in payload and memory not in payload
        yield (
            'data: '
            + json.dumps(
                {
                    'delta': 'Korrektur: Windows ist noch zu prüfen. Linux war der alte Plan. '
                    + conversation_context.END_MARKER
                }
            )
            + '\n\n'
        )
        yield 'data: [DONE]\n\n'

    calls = []
    replacement = f'Piper, Beispielsprache Deutsch. Beispielversion 9.0. [Quelle]({source_url})'

    async def model(candidates, messages, **kwargs):
        payload = json.dumps(messages, ensure_ascii=False)
        assert memory in payload and 'geheime Fremdsprache' not in payload
        tools = {item['function']['name']: item['function'] for item in kwargs['tools']}
        assert {'search_chats', 'web_search', 'web_fetch', 'manage_documents'} <= tools.keys()
        # MyAI gives every call its own identifier; the order tells which one it was.
        done = sum(m['role'] == 'tool' for m in messages)
        receipt_ids = ['history', 'brave', 'page', 'repeat-page', 'document'][:done]
        calls.append(receipt_ids)
        if not receipt_ids:
            assert decision not in payload
            call_id, name, args = 'history', 'search_chats', {'query': 'Piper'}
        elif receipt_ids == ['history']:
            assert decision in payload
            assert (
                'Choose the words yourself' in tools['web_search']['parameters']['properties']['query']['description']
            )
            call_id, name, args = 'brave', 'web_search', {'query': 'Piper aktuelle Version'}
        elif receipt_ids == ['history', 'brave']:
            assert decision in payload and source_url in payload and 'Beispielversion 9.0' in payload
            if provider_rejects and calls.count(receipt_ids) == 1:
                yield 'event: error\ndata: {"code":"context_length_exceeded","status":400}\n\n'
                return
            assert any(
                m.get('metadata', {}).get('context_kind') == 'summary' and 'Windows ist noch zu prüfen' in m['content']
                for m in messages
            )
            assert 'source_id' in tools['web_fetch']['parameters']['properties']
            search_result = messages[-1]['content']
            assert search_result.count(source_url) == 1
            source_id = next(
                line.removeprefix('source_id: ')
                for line in search_result.splitlines()
                if line.startswith('source_id: ')
            )
            call_id, name, args = 'page', 'web_fetch', {'source_id': source_id}
        elif receipt_ids == ['history', 'brave', 'page']:
            assert 'Geprüfter Seiteninhalt: Beispielversion 9.0' in messages[-1]['content']
            call_id, name, args = 'repeat-page', 'web_fetch', {'url': source_url}
        elif receipt_ids == ['history', 'brave', 'page', 'repeat-page']:
            assert 'successful result of this exact read is already above' in messages[-1]['content']
            assert payload.count('Geprüfter Seiteninhalt') == 1
            selected = next(
                m['content'] for m in messages if m.get('metadata', {}).get('source') == 'ausgewähltes Dokument'
            )
            revision = json.loads(selected.split('Source: ausgewähltes Dokument\n', 1)[1].split('\n\n', 1)[0])[
                'revision'
            ]
            call_id, name, args = (
                'document',
                'manage_documents',
                {
                    'action': 'propose',
                    'document_id': str(document_id),
                    'revision': revision,
                    'find': 'Offene Auswahl.',
                    'replacement': replacement,
                },
            )
        else:
            assert receipt_ids == ['history', 'brave', 'page', 'repeat-page', 'document']
            yield 'data: {"delta":"Die Änderung liegt zur Prüfung vor."}\n\n'
            yield 'data: [DONE]\n\n'
            return
        yield (
            'data: '
            + json.dumps(
                {'type': 'tool_calls', 'calls': [{'id': call_id, 'name': name, 'arguments': json.dumps(args)}]}
            )
            + '\n\n'
        )
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(web_access, '_download', public_download)
    monkeypatch.setattr(context_usage, 'snapshot', measure)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'session_id': 'current',
                    'message': 'Was hatten wir zu Piper besprochen? Überprüfe im Web Piper aktuelle Version und ergänze das geöffnete Dokument mit der bevorzugten Sprache.',
                    'context': {'web': True, 'memories': True, 'document_id': str(document_id)},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert not [event for event in events if event.get('error')], events
    assert search_requests == ['Piper aktuelle Version']
    assert page_requests == [source_url]
    expected = [
        [],
        ['history'],
        ['history', 'brave'],
        ['history', 'brave', 'page'],
        ['history', 'brave', 'page', 'repeat-page'],
        ['history', 'brave', 'page', 'repeat-page', 'document'],
    ]
    if provider_rejects:
        expected.insert(3, ['history', 'brave'])
    assert calls == expected
    assert [e['tool'] for e in events if e.get('type') == 'tool_start'] == [
        'search_chats',
        'web_search',
        'web_fetch',
        'manage_documents',
    ]
    assert [e['state'] for e in events if e.get('type') == 'context_compaction'] == ['running', 'done']
    history = conversation_context.load_history('alice', 'current')
    assert [(m['role'], m['content']) for m in history[: len(old)]] == old
    assert source_url in [source['url'] for source in history[-1]['metadata']['web_sources']]
    with assistant.SessionLocal() as db:
        proposal = db.query(DocumentProposal).one()
        assert proposal.state == 'pending' and proposal.replacement == replacement
        assert db.get(Document, str(document_id)).current_content == original
        proposal_id = proposal.id

    confirm = request('alice')
    confirm.app = SimpleNamespace(state=SimpleNamespace(upload_handler=None))
    document_collaboration.accept_document_proposal(confirm, document_id, proposal_id)
    with assistant.SessionLocal() as db:
        assert db.get(Document, str(document_id)).current_content == '## Sprache\n' + replacement
        assert db.query(DocumentVersion).filter_by(document_id=str(document_id)).count() == 1


def test_a_project_chat_looks_outside_only_when_asked_and_says_so(monkeypatch, tmp_path, database):
    """O1: chats outside the project only on an explicit wish; the result tells the model to say so."""
    _isolate(monkeypatch, tmp_path)
    for owner, sid in [('alice', 'same'), ('alice', 'loose'), ('bob', 'foreign')]:
        _session(owner, sid)
        _messages(sid, [('assistant', 'Nordlicht ' + sid)])
    with assistant.SessionLocal.begin() as db:
        db.get(Session, 'same').folder = 'Entwurf'
        db.get(Session, 'foreign').folder = 'Entwurf'
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    outside = json.dumps({'query': 'Nordlicht', 'where': 'outside_project'})

    def run(access, payload):
        token = conversation_search.authority.set(access)
        try:
            return conversation_search.execute(SimpleNamespace(content=payload), 'alice')[1]
        finally:
            conversation_search.authority.reset(token)

    base = {
        'owner': 'alice',
        'active': True,
        'other_chats': True,
        'remaining': 2,
        'matches': {},
        'reads_left': 2,
        'project_name': 'Entwurf',
    }
    inside = json.loads(run(dict(base, matches={}), 'Nordlicht')['output'])
    assert [match['session_id'] for match in inside['matches']] == ['same'] and 'outside_project' not in inside
    # On request the search reaches the person's other chats (never another person's), the model is told
    # to say so, and a hit found outside can be read.
    asked = dict(base, matches={})
    token = conversation_search.authority.set(asked)
    try:
        where = conversation_search.tool_schema()['function']['parameters']['properties']['where']
        assert where['enum'] == ['outside_project'] and 'Only when the person asks' in where['description']
    finally:
        conversation_search.authority.reset(token)
    found = run(asked, outside)
    result = json.loads(found['output'])
    assert sorted(match['session_id'] for match in result['matches']) == ['loose', 'same']
    assert result['outside_project'] is True and 'outside the project' in result['note']
    assert found['display_output'] == 'Auch außerhalb des Projekts in früheren Chats nachgesehen.'
    assert 'Nordlicht loose' in run(asked, '{"message_id":"loose-msg-000"}')['output']


def test_search_takes_the_shapes_models_write_and_refuses_only_empty_or_long_words(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'current')
    _session('alice', 'other')
    _messages('other', [('user', 'Reiseplan Museum')])
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    description = conversation_search.SCHEMA['function']['description']
    assert 'not this one' in description and 'only when the person asks' in description
    access = {
        'owner': 'alice',
        'active': True,
        'other_chats': True,
        'session_id': 'current',
        'remaining': 20,
        'matches': {},
        'reads_left': 2,
        'compacted_through': 'current-msg-000',
    }
    token = conversation_search.authority.set(access)
    try:

        def tool(payload):
            return conversation_search.execute(SimpleNamespace(content=payload), 'alice')[1]

        for payload in (
            'Museum',
            '{"query":"Museum"}',
            '{"query":"Museum","offset":0}',
            '{"query":"Museum","limit":5}',
            '{"query":"Museum","where":"outside_project","offset":0}',
            'Reiseplan\nMuseum',
        ):
            result = tool(payload)
            assert result['exit_code'] == 0, (payload, result)
        assert tool('{"query":"Museum","scope":"compacted","offset":0}')['exit_code'] == 0
        # Inside this chat is not „outside the project“, also when both are asked.
        access['project_name'] = 'Entwurf'
        both = tool('{"query":"Museum","scope":"compacted","where":"outside_project"}')
        del access['project_name']
        assert both['exit_code'] == 0 and 'outside_project' not in both['output']
        for payload in ('', '   ', '{"query":""}', '{"offset":0}', 'x' * 161):
            assert tool(payload)['exit_code'] == 1, payload
        assert 'zu lang' in tool('x' * 161)['error']
        # Reading takes more than the id and the offset, too.
        found = json.loads(tool('Museum')['output'])['matches'][0]['message_id']
        assert tool(json.dumps({'message_id': found, 'offset': 0, 'query': 'Museum'}))['exit_code'] == 0
    finally:
        conversation_search.authority.reset(token)


# 1.3: the older part of this chat is no other chat -------------------------------------------------------------


def _own_part(monkeypatch, tmp_path, *, other_chats=False, through='current-msg-001', **more):
    _isolate(monkeypatch, tmp_path)
    for owner, sid in (('alice', 'current'), ('alice', 'other'), ('bob', 'foreign')):
        _session(owner, sid)
    _messages('current', [('user', 'Archivcode ALT'), ('assistant', 'Gemerkt.'), ('user', 'Archivcode NEU')])
    _messages('other', [('user', 'Archivcode ANDERER')])
    _messages('foreign', [('user', 'Archivcode FREMDER')])
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    return {
        'owner': 'alice',
        'session_id': 'current',
        'active': True,
        'other_chats': other_chats,
        'compacted_through': through,
        'remaining': 10,
        'reads_left': 10,
        'matches': {},
        **more,
    }


def _search(access, content, owner='alice'):
    token = conversation_search.authority.set(access)
    try:
        content = content if isinstance(content, str) else json.dumps(content)
        return conversation_search.execute(SimpleNamespace(content=content), owner)[1]
    finally:
        conversation_search.authority.reset(token)


def test_without_the_right_to_other_chats_only_the_summarised_part_of_this_one_is_found(
    monkeypatch, tmp_path, database
):
    access = _own_part(monkeypatch, tmp_path)
    for call in ('Archivcode', {'query': 'Archivcode'}, {'query': 'Archivcode', 'scope': 'compacted'}):
        found = json.loads(_search(access, call)['output'])['matches']
        assert [hit['message_id'] for hit in found] == ['current-msg-000'], call
    assert 'ALT' in json.loads(_search(access, {'message_id': 'current-msg-000'})['output'])['content']
    # A call cannot name another chat, another boundary or a message the search did not bring.
    for call in (
        {'query': 'Archivcode', 'session_id': 'other', 'compacted_through': 'current-msg-002'},
        {'query': 'Archivcode', 'where': 'outside_project'},
    ):
        found = json.loads(_search(access, call)['output'])['matches']
        assert [hit['message_id'] for hit in found] == ['current-msg-000'], call
    assert _search(access, {'message_id': 'current-msg-002'})['exit_code'] == 1
    assert _search(access, 'Archivcode', owner='bob')['exit_code'] == 1


def test_a_hit_is_read_only_up_to_the_boundary_and_only_with_the_right_it_needs(monkeypatch, tmp_path, database):
    # Even a hit that should not be there: every reading checks owner, chat and boundary again.
    hits = {'current-msg-002': 'current', 'other-msg-000': 'other', 'foreign-msg-000': 'foreign'}
    access = _own_part(monkeypatch, tmp_path, matches=dict(hits))
    assert [_search(access, {'message_id': key})['exit_code'] for key in hits] == [1, 1, 1]
    access['other_chats'] = True
    assert [_search(access, {'message_id': key})['exit_code'] for key in hits] == [1, 0, 1]


def test_without_a_summary_and_without_the_right_there_is_no_search(monkeypatch, tmp_path, database):
    access = _own_part(monkeypatch, tmp_path, through=None)
    assert _search(access, 'Archivcode')['exit_code'] == 1 and access['remaining'] == 10
    access.update(compacted_through='current-msg-001', active=False)
    assert _search(access, 'Archivcode')['exit_code'] == 1 and access['remaining'] == 10
    access.update(active=True, remaining=1)
    assert [_search(access, 'Archivcode')['exit_code'] for _ in range(2)] == [0, 1]


@pytest.mark.parametrize('other_chats, summary', [(True, True), (True, False), (False, True), (False, False)])
def test_the_model_is_told_exactly_where_it_may_search(monkeypatch, tmp_path, database, other_chats, summary):
    from myai.engine.agent_loop import system_prompt_parts
    from myai.specialists import allowed_tools

    through = 'current-msg-001' if summary else None
    token = conversation_search.authority.set(
        _own_part(monkeypatch, tmp_path, other_chats=other_chats, through=through)
    )
    try:
        assert ('search_chats' in allowed_tools()) is (other_chats or summary)
        function = conversation_search.tool_schema()['function']
        names = [name for name, _text in system_prompt_parts({'search_chats'}, 'Europe/Berlin', True)]
        text = '\n'.join(text for _name, text in system_prompt_parts({'search_chats'}, 'Europe/Berlin', True))
    finally:
        conversation_search.authority.reset(token)
    if summary:
        assert 'older part of this chat' in function['description']
        assert 'nur als Zusammenfassung' in text
    assert ('scope' in function['parameters']['properties']) is (other_chats and summary)
    if other_chats or summary:
        assert ("Searches the person's other chats" in function['description']) is other_chats
        assert ('never looks into other chats' in function['description']) is not other_chats
    assert ('chats' in names) is other_chats
