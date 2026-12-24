import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
from myai.base.database import Document, DocumentProposal
from myai import assistant, context_sources, document_read
from myai.context_usage import reading_chars, window_override
import myai.engine.agent_loop as loop


def setup_docs(monkeypatch, database):
    Document.__table__.create(database)
    monkeypatch.setattr(document_read, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add_all(
        [
            Document(
                id='own',
                owner='alice',
                title='Reise',
                current_content=(
                    'Berge und Meer ' + 'x' * 13000 + '\n## Rückweg\nMit dem Zug.\n## Rückweg Alternative\nZu Fuß.'
                ),
            ),
            Document(id='other', owner='bob', title='Reise fremd', current_content='Berge geheim'),
            Document(id='ownerless', owner=None, title='Reise ohne Besitzer', current_content='Berge geheim'),
            Document(id='archived', owner='alice', title='Reise archiviert', current_content='Berge', archived=True),
            Document(id='inactive', owner='alice', title='Reise entfernt', current_content='Berge', is_active=False),
        ]
    )
    db.commit()
    db.close()


def with_proposals(database):
    DocumentProposal.__table__.create(database)


def call(args, owner='alice'):
    return document_read.execute(SimpleNamespace(content=json.dumps(args)), owner)[1]


def test_owner_scope_pagination_and_read_only(monkeypatch, database):
    setup_docs(monkeypatch, database)
    search = json.loads(call({'action': 'search', 'query': 'Reise Berge'})['output'])
    assert [doc['id'] for doc in search['documents']] == ['own']
    assert search['documents'][0]['link'] == '#document-own'
    assert not json.loads(call({'action': 'search', 'query': '%'})['output'])['documents']
    first = json.loads(call({'action': 'read', 'document_id': 'own'})['output'])
    size = reading_chars()
    assert first['truncated'] and first['next_offset'] == size
    second = json.loads(call({'action': 'read', 'document_id': 'own', 'offset': size})['output'])
    assert second['offset'] == size and second['next_offset'] is None
    assert (first['content'] + second['content']).startswith('Berge und Meer ' + 'x' * 13000)
    for doc_id in ('other', 'ownerless', 'archived', 'inactive', 'missing'):
        assert call({'action': 'read', 'document_id': doc_id})['error'] == 'Dokument nicht gefunden.'
    for args in (
        {'action': 'delete', 'document_id': 'own'},
        {'action': 'search', 'query': ''},
        {'action': 'read', 'document_id': 'own', 'offset': True},
        {'action': 'read', 'document_id': 'own', 'unexpected': 1},
    ):
        assert call(args)['exit_code'] == 1
    assert call({'action': 'read', 'document_id': 'own'}, owner=None)['exit_code'] == 1


def test_schema_and_parser_accept_the_same_fields(monkeypatch, database):
    setup_docs(monkeypatch, database)
    properties = set(document_read.SCHEMA['function']['parameters']['properties']) - {'action'}
    assert properties == {
        field for required, optional in document_read._FIELDS.values() for field in (*required, *optional)
    }
    samples = {
        'query': 'Berge',
        'document_id': 'own',
        'offset': 0,
        'revision': 'rev',
        'title': 'T',
        'content': 'C',
        'find': 'a',
        'replacement': '',
        'documents': [{'document_id': 'own', 'offset': 0, 'revision': 'rev'}],
    }
    for action, (required, optional) in document_read._FIELDS.items():
        args = {'action': action, **{field: samples[field] for field in (*required, *optional)}}
        assert document_read.request_problem(args) is None, action


def test_a_read_may_carry_its_revision_and_a_changed_document_is_named(monkeypatch, database):
    setup_docs(monkeypatch, database)
    first = json.loads(call({'action': 'read', 'document_id': 'own'})['output'])
    again = call(
        {'action': 'read', 'document_id': 'own', 'offset': first['next_offset'], 'revision': first['revision']}
    )
    assert again['exit_code'] == 0 and json.loads(again['output'])['offset'] == first['next_offset']
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'own').current_content = 'Neue Fassung'
    stale = call({'action': 'read', 'document_id': 'own', 'revision': first['revision']})
    assert stale['exit_code'] == 1 and 'inzwischen geändert' in stale['error'] and 'revision' in stale['error']
    assert json.loads(call({'action': 'read', 'document_id': 'own'})['output'])['content'] == 'Neue Fassung'


@pytest.mark.parametrize(
    ('args', 'words'),
    [
        ({'action': 'read', 'document_id': 'own', 'limit': 5}, ['Unbekannte Felder: limit', 'document_id']),
        ({'action': 'read'}, ['Es fehlt: document_id']),
        ({'action': 'read', 'document_id': 'own', 'offset': -1}, ['„offset“', 'ganze Zahl']),
        ({'action': 'read', 'document_id': 'own', 'revision': ''}, ['„revision“']),
        (
            {'action': 'search', 'query': 'a', 'document_id': 'own'},
            ['Unbekannte Felder: document_id', 'Für search: query'],
        ),
        ({'action': 'read_many', 'documents': [{'document_id': 'own', 'query': 'x'}]}, ['documents[1]', 'query']),
        ({'action': 'read_many', 'documents': ['own']}, ['documents[1]', 'Objekt']),
        ({'action': 'read_many', 'documents': []}, ['1 bis 5']),
        ({'action': 'read_many', 'documents': [{'document_id': 'a'}, {'document_id': 'a'}]}, ['nur einmal']),
        ({'action': [], 'document_id': 'own'}, ['„action“']),
        ({'action': 'read_many', 'documents': [{'document_id': 'own', 'action': 'read'}]}, ['documents[1]', 'action']),
        ({'action': 'delete', 'document_id': 'own'}, ['„action“', 'read_many']),
        ({'document_id': 'own'}, ['„action“']),
        ({'action': 'create', 'title': 'Neu'}, ['Es fehlt: content', 'nichts geändert']),
        (
            {'action': 'propose', 'document_id': 'own', 'find': 'Berge', 'replacement': 'Hügel'},
            ['Es fehlt: revision', 'nichts geändert'],
        ),
    ],
)
def test_an_invalid_request_names_what_to_correct(monkeypatch, database, args, words):
    setup_docs(monkeypatch, database)
    with_proposals(database)
    result = call(args)
    assert result['exit_code'] == 1 and result['error'].startswith('Ungültige Dokumentaktion: ')
    assert all(word in result['error'] for word in words), result['error']
    assert len(result['error']) <= 400
    with assistant.SessionLocal() as db:
        assert db.query(Document).count() == 5
        assert db.query(DocumentProposal).count() == 0


def test_a_broken_request_is_named_and_nothing_is_written(monkeypatch, database):
    setup_docs(monkeypatch, database)
    for content in ('', 'kein json', '[1]', 'null'):
        result = document_read.execute(SimpleNamespace(content=content), 'alice')[1]
        assert result['exit_code'] == 1 and result['error'].startswith('Ungültige Dokumentaktion')


def test_a_piece_fits_the_model_that_reads(monkeypatch, database):
    setup_docs(monkeypatch, database)
    sizes = []
    for window in (4096, 16000, 128_000):
        record = {'base_url': 'http://localhost:11434', 'model': 'klein', 'context_window': window}
        token = window_override.set(record)
        try:
            sizes.append(json.loads(call({'action': 'read', 'document_id': 'own'})['output'])['next_offset'])
        finally:
            window_override.reset(token)
    # A small local model keeps the small pieces; a large one reads this document in one go.
    assert sizes[0] == 4000 < sizes[1] < 13000 and sizes[2] is None


@pytest.mark.parametrize('where', ['chat', 'automation', 'job'])
def test_a_chat_creates_without_a_fixed_word_and_an_automation_only_on_order(monkeypatch, database, where):
    from myai.agent_work_context import current
    from myai.base.database import DocumentVersion, Session
    from myai.schedules import running

    setup_docs(monkeypatch, database)
    DocumentVersion.__table__.create(database)
    monkeypatch.setattr('myai.permission_ask.needs_asking', lambda *args: False)
    with assistant.SessionLocal.begin() as db:
        db.add(Session(id='chat', owner='alice', name='Chat', endpoint_url='', model='', headers={}))
    block = SimpleNamespace(content=json.dumps({'action': 'create', 'title': 'Checkliste', 'content': '- [ ] Zelt'}))

    def create(message):
        return document_read.execute(block, 'alice', session_id='chat', user_message=message)[1]

    tokens = []
    if where == 'automation':
        tokens.append((running, running.set({'id': 'a'})))
    elif where == 'job':
        tokens.append((current, current.set({'id': 'w'})))
    try:
        unasked = create('Wir fahren zelten, hilf mir beim Packen')
        assert bool(unasked.get('document_created')) is (where == 'chat'), unasked
        assert create('Erstelle ein Dokument mit der Packliste').get('document_created')
    finally:
        for var, token in tokens:
            var.reset(token)


def test_document_search_and_targeted_read_find_passage_after_initial_pages(monkeypatch, database):
    setup_docs(monkeypatch, database)
    search = json.loads(call({'action': 'search', 'query': 'Rückweg'})['output'])
    assert search['documents'][0]['preview_offset'] > 12000
    assert 'Mit dem Zug.' in search['documents'][0]['preview']

    params = {'action': 'read', 'document_id': 'own', 'query': '## RÜCKWEG'}
    receipt = call(params)
    passage = json.loads(receipt['output'])
    assert passage['match_found'] and passage['match_offset'] > 13000
    assert passage['truncated'] and passage['next_offset'] is None and passage['offset'] > 0
    assert 'Mit dem Zug.' in passage['content']
    assert 'Mit dem Zug.' not in receipt['display_output']
    following = json.loads(call({**params, 'offset': passage['next_match_offset']})['output'])
    assert following['match_offset'] > passage['match_offset'] and following['next_match_offset'] is None
    assert following['revision'] == passage['revision']
    assert json.loads(call({**params, 'query': 'R.ckweg'})['output']) == {'id': 'own', 'match_found': False}
    assert call({**params, 'query': None})['exit_code'] == 1
    assert call({**params, 'document_id': 'other'})['exit_code'] == 1


def test_batch_reads_are_scoped_and_detect_an_intervening_edit(monkeypatch, database):
    setup_docs(monkeypatch, database)
    items = [{'document_id': id} for id in ('own', 'other', 'archived', 'missing')]
    result = json.loads(call({'action': 'read_many', 'documents': items})['output'])['documents']
    first, *unavailable = result
    assert first['next_offset'] == 7500
    assert unavailable == [{'id': item['document_id'], 'status': 'not_found'} for item in items[1:]]
    next_page = {
        'action': 'read_many',
        'documents': [{'document_id': 'own', 'offset': first['next_offset'], 'revision': first['revision']}],
    }
    remaining = json.loads(call(next_page)['output'])['documents'][0]
    assert remaining['content'].endswith('Zu Fuß.') and remaining['next_offset'] is None
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'own').current_content = 'Neue Fassung'
    assert json.loads(call(next_page)['output']) == {'documents': [{'id': 'own', 'status': 'revision_changed'}]}
    for invalid in ([items[0], items[0]], [{'document_id': 'own', 'offset': True}], []):
        assert call({'action': 'read_many', 'documents': invalid})['exit_code'] == 1


@pytest.mark.parametrize(('history_enabled', 'constrained'), [(True, False), (True, True), (False, False)])
def test_read_all_followup_respects_history_and_uses_batches(monkeypatch, database, history_enabled, constrained):
    from myai.base.database import DocumentVersion
    from myai import context_usage

    setup_docs(monkeypatch, database)
    DocumentVersion.__table__.create(database)
    save('alice', 'openai', 'gpt-4.1', 'synthetic-key')
    sources = {f'beispiel-{index}': 'Beispiel Quelle. ' * 1000 + f' Schluss {index}.' for index in range(5)}
    with assistant.SessionLocal.begin() as db:
        db.add_all(Document(id=id, owner='alice', title=id, current_content=content) for id, content in sources.items())
    collected = {id: '' for id in sources}
    batch_source = 'Dokumente aus der vorherigen Antwort'
    snapshot = context_usage.snapshot

    def context_size(messages, record, *, tools=None, **kwargs):
        result = snapshot(messages, record, tools=tools, **kwargs)
        if (
            constrained
            and len(tools or ()) > 1
            and any(message.get('metadata', {}).get('source') == batch_source for message in messages)
        ):
            result.update(blocking=True, reason='input_budget')
        return result

    monkeypatch.setattr(context_usage, 'snapshot', context_size)

    def output(message):
        return json.loads(message['content'].split('```', 2)[1])

    async def model(candidates, messages, **kwargs):
        user_text = next(msg['content'] for msg in reversed(messages) if msg['role'] == 'user')
        # The tool answers of this answer; the steps of the earlier one stand above the question.
        asked = max(i for i, msg in enumerate(messages) if msg['role'] == 'user')
        results = [msg for msg in messages[asked:] if msg['role'] == 'tool']
        if user_text == 'Can you read the beispiel document?':
            if results:
                ids = [doc['id'] for doc in output(results[-1])['documents']]
                assert set(ids) == set(sources)
                links = '\n'.join(f'[{id}](http://127.0.0.1:8765/#document-{id})' for id in ids)
                yield 'data: ' + json.dumps({'delta': 'I found five documents.\n' + links}) + '\n\n'
                yield 'data: [DONE]\n\n'
                return
            arguments = {'action': 'search', 'query': 'beispiel'}
        elif not history_enabled:
            assert not results and not any(msg['role'] == 'assistant' for msg in messages)
            assert not any((msg.get('metadata') or {}).get('source') == batch_source for msg in messages)
            yield 'data: {"delta":"Which documents should I read?"}\n\n'
            yield 'data: [DONE]\n\n'
            return
        elif len(results) <= 2:
            if constrained:
                assert [schema['function']['name'] for schema in kwargs['tools']] == ['manage_documents']
            if results:
                page = output(results[-1])
            else:
                source = next(
                    msg['content'] for msg in messages if msg.get('metadata', {}).get('source') == batch_source
                )
                body = source.split('Source: ' + batch_source + '\n', 1)[1]
                page, _ = json.JSONDecoder().raw_decode(body)
            next_items = []
            for item in page['documents']:
                assert item['offset'] == len(collected[item['id']])
                collected[item['id']] += item['content']
                if item['next_offset'] is not None:
                    next_items.append(
                        {'document_id': item['id'], 'offset': item['next_offset'], 'revision': item['revision']}
                    )
            if next_items:
                arguments = {'action': 'read_many', 'documents': next_items}
            else:
                assert collected == sources
                arguments = {
                    'action': 'create',
                    'title': 'Beispiel overview',
                    'content': '\n'.join(f'- [{id}](#document-{id})' for id in collected),
                }
        else:
            assert output(results[-1])['created']
            yield 'data: {"delta":"The overview is ready."}\n\n'
            yield 'data: [DONE]\n\n'
            return
        yield (
            'data: '
            + json.dumps(
                {
                    'type': 'tool_calls',
                    'calls': [
                        {'id': str(len(results)), 'name': 'manage_documents', 'arguments': json.dumps(arguments)}
                    ],
                }
            )
            + '\n\n'
        )
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run(message, **fields):
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': message, **fields}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    first = asyncio.run(run('Can you read the beispiel document?'))
    sid = next(event['session_id'] for event in first if 'session_id' in event)
    events = asyncio.run(
        run(
            'Read all and create a new document with an overview.',
            session_id=sid,
            context={'chat_history': history_enabled},
        )
    )
    assert not [event for event in events if event.get('error')], events
    executed = [event for event in events if event.get('type') == 'tool_output']
    if not history_enabled:
        assert not executed
        with assistant.SessionLocal() as db:
            assert db.query(Document).filter_by(title='Beispiel overview', owner='alice').count() == 0
        return
    assert len(executed) == 4 and all(event['exit_code'] == 0 for event in executed)
    with assistant.SessionLocal() as db:
        document = db.query(Document).filter_by(title='Beispiel overview', owner='alice').one()
        assert document.session_id == sid
        assert all(f'#document-{id}' in document.current_content for id in sources)


def test_read_all_reference_is_limited_to_the_preceding_assistant_links():
    offers = {
        'role': 'assistant',
        'content': '[One](#document-a) [Two](#document-b) '
        '[Outside](https://example.test/#document-c) [Again](#document-a)',
    }
    assert document_read.offered_documents('Lies sie alle und erstelle eine Übersicht.', offers) == ['a', 'b']
    assert not document_read.offered_documents('Read all emails and summarize.', offers)
    assert not document_read.offered_documents('Read all and summarize.', {**offers, 'role': 'user'})


def test_prefetched_pages_skip_repeats_but_still_allow_new_pages_or_revisions():
    def repeats(*items):
        return document_read.repeats_prefetched_pages(
            json.dumps({'action': 'read_many', 'documents': items}), {'a': 'rev-a', 'b': 'rev-b'}
        )

    assert repeats({'document_id': 'b', 'revision': 'rev-b', 'offset': 0}, {'document_id': 'a'})
    assert not repeats({'document_id': 'a', 'revision': 'rev-different'})
    assert not repeats({'document_id': 'a'}, {'document_id': 'b', 'offset': 6000})
    assert not repeats({'document_id': 'a', 'offset': False})
    assert not repeats({'document_id': 'missing'})


@pytest.mark.parametrize('model_behavior', ['tool', 'repeated_tool'])
def test_chat_can_propose_using_active_document_without_search_or_read(monkeypatch, database, model_behavior):
    setup_docs(monkeypatch, database)
    DocumentProposal.__table__.create(database)
    monkeypatch.setattr(context_sources, 'SessionLocal', assistant.SessionLocal)
    patch_assistant(monkeypatch, 'require_privilege', lambda *args, **kwargs: True)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    changed = 'Ein Ausflug zu Bergen und Meer.'
    original = 'Berge und Meer'
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'own').current_content = original + '. Der Rückweg ist offen.'

    async def fake_model(candidates, messages, **kwargs):
        if not any(msg['role'] == 'tool' for msg in messages):
            source = next(
                msg['content'] for msg in messages if msg.get('metadata', {}).get('source') == 'ausgewähltes Dokument'
            )
            metadata, body = source.split('Source: ausgewähltes Dokument\n', 1)[1].split('\n\n', 1)
            target = json.loads(metadata)
            assert original in body and 'Berge geheim' not in body
            args = {
                'action': 'propose',
                'document_id': target['document_id'],
                'revision': target['revision'],
                'find': original,
                'replacement': changed,
            }
            calls = [{'id': 'proposal', 'name': 'manage_documents', 'arguments': json.dumps(args)}]
            if model_behavior == 'repeated_tool':
                calls.append({**calls[0], 'id': 'repeated-proposal'})
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        else:
            assert any('"state": "pending"' in msg['content'] for msg in messages if msg['role'] == 'tool')
            yield 'data: {"delta":"Die Änderung liegt zur Prüfung vor."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'context': {'document_id': 'own'},
                    'message': 'Ändere den Einstieg in diesem Dokument.',
                },
            )
        )
        return [json.loads(c[6:]) async for c in response.body_iterator if c.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    [receipt] = [event for event in events if event.get('type') == 'tool_output']
    assert receipt['tool'] == 'manage_documents' and receipt['exit_code'] == 0
    with assistant.SessionLocal() as db:
        proposal = db.query(DocumentProposal).one()
        assert proposal.document_id == 'own' and proposal.replacement == changed
        assert db.get(Document, 'own').current_content.startswith(original)


@pytest.mark.parametrize(
    ('batch_size', 'requests'),
    [
        # Tool call limit: 60 calls in 20 rounds, one more that is refused, then no tools and one last try.
        (3, 23),
        (1, 32),  # step limit: 30 rounds, then no tools and one last try
    ],
)
def test_document_loop_limit_is_saved_as_incomplete(monkeypatch, database, batch_size, requests):
    setup_docs(monkeypatch, database)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    rounds = 0

    async def fake_model(candidates, messages, **kwargs):
        nonlocal rounds
        rounds += 1
        # It never answers, not even when it gets no tools any more.
        calls = [
            {
                'id': f'{rounds}-{index}',
                'name': 'manage_documents',
                'arguments': json.dumps(
                    {'action': 'read', 'document_id': 'own', 'offset': rounds * batch_size + index}
                ),
            }
            for index in range(batch_size)
        ]
        yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Lies mein Dokument Reise.'})
        )
        return [json.loads(c[6:]) async for c in response.body_iterator if c.startswith('data: {')]

    events = asyncio.run(run())
    # Funktionsprüfung 3.12.: the person reads an honest sentence instead of an empty answer with an error;
    # the turn is still saved as unfinished, never as a complete reading.
    assert not any(event.get('error') for event in events), events
    assert ''.join(event.get('delta', '') for event in events) == assistant.LIMIT_REPLY
    assert [event['metadata'].get('stopped') for event in events if 'session_id' in event][-1] is True
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    saved = assistant.session_history(sid, request('alice'))['messages'][-1]
    assert saved['metadata']['stopped'] is True and saved['content'] == assistant.LIMIT_REPLY
    assert 'unbekannt' not in saved['content']
    receipts = saved['metadata']['tool_events']
    # Of so many steps the chat keeps 60 in at most 30 rounds; the oldest go.
    assert len(receipts) <= 60 and all(item['status'] == 'completed' for item in receipts)
    assert max(item['round'] for item in receipts) == min(30, 60 // batch_size)
    assert rounds == requests


def test_repeated_document_reads_do_not_spend_the_tool_budget(monkeypatch, database):
    setup_docs(monkeypatch, database)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    rounds = 0

    async def model(candidates, messages, **kwargs):
        nonlocal rounds
        rounds += 1
        if rounds <= 3:
            offsets = (
                [0, 100, 200, 300, 400, 500]
                if rounds == 1
                else ([0, 100, 200, 600, 700, 800] if rounds == 2 else [900, 1000, 1100, 0])
            )
            calls = [
                {
                    'id': f'{rounds}-{index}',
                    'name': 'manage_documents',
                    'arguments': json.dumps({'action': 'read', 'document_id': 'own', 'offset': offset}),
                }
                for index, offset in enumerate(offsets)
            ]
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        else:
            assert 'already above' in messages[-1]['content']
            yield 'data: {"delta":"Die Prüfung ist abgeschlossen."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Lies mein Dokument Reise.'})
        )
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    assert sum(event.get('type') == 'tool_start' for event in events) == 12
    assert any('abgeschlossen' in event.get('delta', '') for event in events)


def test_duplicate_document_creation_keeps_one_document_and_omits_raw_command(monkeypatch, database):
    from myai.base.database import DocumentVersion

    setup_docs(monkeypatch, database)
    DocumentVersion.__table__.create(database)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    content = 'Synthetischer Dokumentinhalt.'
    arguments = {'action': 'create', 'title': 'Neues Protokoll', 'content': content}
    requests = 0

    async def model(candidates, messages, **kwargs):
        nonlocal requests
        requests += 1
        if requests == 1:
            calls = [
                {'id': identifier, 'name': 'manage_documents', 'arguments': json.dumps(arguments)}
                for identifier in ('create-1', 'create-2')
            ]
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': calls}) + '\n\n'
        else:
            receipts = [message['content'] for message in messages if message['role'] == 'tool']
            assert len(receipts) == 2 and 'already completed' in receipts[-1]
            yield 'data: {"delta":"Das Protokoll ist gespeichert."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request(
                'alice', {'provider': 'openai', 'message': 'Erstelle ein neues Protokoll.', 'context': {'web': False}}
            )
        )
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    [started] = [event for event in events if event.get('type') == 'tool_start']
    assert 'full_command' not in started and 'creation_key' not in started
    # The steps shown while it runs carry no raw command; the saved step keeps the call for the next question.
    assert content not in json.dumps([event for event in events if event.get('type') in ('tool_start', 'tool_output')])
    with assistant.SessionLocal() as db:
        doc = db.query(Document).filter_by(title='Neues Protokoll').one()
        assert doc.current_content == content and db.query(DocumentVersion).count() == 1


@pytest.mark.parametrize('writes', ['link', 'none', 'fails'])
def test_a_new_document_is_linked_once(monkeypatch, database, writes):
    """The model's own link and MyAI's stood one after the other (9.12.)."""
    import re

    from myai.base.database import DocumentVersion

    setup_docs(monkeypatch, database)
    DocumentVersion.__table__.create(database)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')

    async def model(candidates, messages, **kwargs):
        receipts = [message['content'] for message in messages if message['role'] == 'tool']
        if not receipts:
            arguments = {'action': 'create', 'title': 'Packliste', 'content': '- [ ] Zelt'}
            call = {'id': 'create-1', 'name': 'manage_documents', 'arguments': json.dumps(arguments)}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        elif writes == 'fails':
            yield 'event: error\ndata: {"error": "kaputt", "status": 400}\n\n'
        else:
            ident = re.search(r'"document_id": "([^"]+)"|"id": "([^"]+)"', receipts[0])
            ident = ident[1] or ident[2]
            text = (
                f'Hier ist deine [Packliste](#document-{ident}).' if writes == 'link' else 'Deine Packliste ist fertig.'
            )
            yield 'data: ' + json.dumps({'delta': text}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        body = {'provider': 'openai', 'message': 'Mach mir eine Packliste als Dokument.', 'context': {'web': False}}
        response = await assistant.chat(request('alice', body))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    text = ''.join(event['delta'] for event in events if isinstance(event.get('delta'), str))
    with assistant.SessionLocal() as db:
        doc = db.query(Document).filter_by(title='Packliste').one()
    assert text.count(f'#document-{doc.id}') == 1, text
    assert text.startswith('Hier ist deine') if writes == 'link' else text.strip().endswith(f'](#document-{doc.id})')


@pytest.mark.parametrize('answer', ['ja', 'ja bitte', 'ja bitte, mach das', 'ja, als Dokument', 'Ja gerne!'])
@pytest.mark.parametrize('allowed', [True, False])
def test_a_yes_to_the_offered_document_creates_it(monkeypatch, database, answer, allowed):
    from myai.base.database import DocumentVersion

    setup_docs(monkeypatch, database)
    DocumentVersion.__table__.create(database)
    monkeypatch.setattr('myai.permission_ask.needs_asking', lambda owner, area: not allowed)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    receipts = []

    async def model(candidates, messages, **kwargs):
        results = [message['content'] for message in messages if message['role'] == 'tool']
        last = next(message['content'] for message in reversed(messages) if message['role'] == 'user')
        if results:
            receipts.extend(results)
            yield 'data: {"delta":"Fertig."}\n\n'
        elif answer in str(last):
            arguments = {'action': 'create', 'title': 'Packliste', 'content': '- [ ] Zelt'}
            call = {'id': 'create-1', 'name': 'manage_documents', 'arguments': json.dumps(arguments)}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Zelt, Schlafsack. Soll ich das als Dokument anlegen?"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def say(message, **fields):
        body = {'provider': 'openai', 'message': message, 'context': {'web': False}, **fields}
        response = await assistant.chat(request('alice', body))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    first = asyncio.run(say('Was brauche ich zum Zelten?'))
    session = next(event['session_id'] for event in first if event.get('session_id'))
    events = asyncio.run(say(answer, session_id=session))
    assert not [event for event in events if event.get('error')], events
    with assistant.SessionLocal() as db:
        assert db.query(Document).filter_by(title='Packliste').count() == int(allowed)
    [receipt] = receipts
    if allowed:
        assert '"created": true' in receipt
    else:
        # The model hears first that nothing is saved yet, the person gets the card.
        assert 'NICHT gespeichert: Dokument „Packliste“ anlegen' in receipt and 'Karte' in receipt
        assert any((event.get('confirmation') or {}).get('kind') == 'ask' for event in events)


def test_chat_research_uses_one_source_to_propose_an_edit(monkeypatch, database):
    from urllib.parse import parse_qs, urlsplit
    from myai import document_collaboration, search_settings, web_access
    from myai.base.database import DocumentVersion

    setup_docs(monkeypatch, database)
    DocumentProposal.__table__.create(database)
    DocumentVersion.__table__.create(database)
    for module in (context_sources, document_collaboration, search_settings):
        monkeypatch.setattr(module, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(document_collaboration, 'require_privilege', lambda *args, **kwargs: True)
    patch_assistant(monkeypatch, 'require_privilege', lambda *args, **kwargs: True)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'brave' if owner == 'alice' else None)
    asyncio.run(search_settings.save_search_settings(request('alice', {'api_key': 'synthetic-brave'})))
    original = 'Der Rückweg ist offen.'
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'own').current_content = original
    url = 'https://example.org/nordinsel'
    term = 'Fährverbindung der Nordinsel'
    transport = []
    rounds = 0

    def download(target, key=None):
        if key is not None:
            assert key == 'synthetic-brave' and parse_qs(urlsplit(target).query)['q'] == [term]
            transport.append('Brave')
            return {'text': json.dumps({'web': {'results': [{'title': term, 'url': url, 'description': 'Fahrplan'}]}})}
        assert target == url
        transport.append('Seite')
        return {
            'url': url,
            'text': '<article>Die fiktive Fähre fährt um 15 Uhr.</article>',
            'type': 'text/html',
            'partial': False,
        }

    async def model(candidates, messages, **kwargs):
        nonlocal rounds
        rounds += 1
        schemas = {tool['function']['name'] for tool in kwargs['tools'] or []}
        assert not schemas & {'manage_notes', 'create_document', 'update_document'}
        if rounds <= 3:
            if rounds == 1:
                name, arguments = 'web_search', {'query': term}
            elif rounds == 2:
                assert web_access.source_id(url) in messages[-1]['content']
                name, arguments = 'web_fetch', {'source_id': web_access.source_id(url)}
            else:
                assert 'fiktive Fähre fährt um 15 Uhr' in messages[-1]['content']
                selected = next(
                    message['content']
                    for message in messages
                    if message.get('metadata', {}).get('source') == 'ausgewähltes Dokument'
                )
                target = json.loads(selected.split('Source: ausgewähltes Dokument\n', 1)[1].split('\n\n', 1)[0])
                name, arguments = (
                    'manage_documents',
                    {
                        'action': 'propose',
                        'document_id': target['document_id'],
                        'revision': target['revision'],
                        'find': original,
                        'replacement': f'Rückfahrt um 15 Uhr. [Quelle]({url})',
                    },
                )
            assert name in schemas
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [{'id': f'research-{rounds}', 'name': name, 'arguments': json.dumps(arguments)}],
                    }
                )
                + '\n\n'
            )
        else:
            assert '"state": "pending"' in messages[-1]['content']
            yield 'data: {"delta":"Der Vorschlag liegt zur Prüfung vor."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(web_access, '_download', download)
    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': f'Recherchiere zur {term} und ergänze den Rückweg in diesem Dokument.',
                    'context': {'document_id': 'own', 'web': True},
                },
            )
        )
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    assert transport == ['Brave', 'Seite'] and rounds == 4
    assert [event['tool'] for event in events if event.get('type') == 'tool_start'] == [
        'web_search',
        'web_fetch',
        'manage_documents',
    ]
    with assistant.SessionLocal() as db:
        proposal = db.query(DocumentProposal).one()
        proposal_id = proposal.id
        assert proposal.state == 'pending' and url in proposal.replacement
        assert db.get(Document, 'own').current_content == original
    accept_request = request('alice')
    accept_request.app = SimpleNamespace(state=SimpleNamespace())
    accepted = document_collaboration.accept_document_proposal(accept_request, 'own', proposal_id)
    assert accepted['current_content'] == f'Rückfahrt um 15 Uhr. [Quelle]({url})'
    with assistant.SessionLocal() as db:
        assert db.query(DocumentVersion).count() == 1


def test_chat_model_search_read_receipts_and_schema(monkeypatch, database):
    setup_docs(monkeypatch, database)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    sent = []

    async def fake_model(candidates, messages, **kwargs):
        sent.append((copy.deepcopy(messages), copy.deepcopy(kwargs.get('tools'))))
        if len(sent) <= 2:
            args = (
                {'action': 'search', 'query': 'Berge'} if len(sent) == 1 else {'action': 'read', 'document_id': 'own'}
            )
            yield (
                'data: '
                + json.dumps(
                    {
                        'type': 'tool_calls',
                        'calls': [{'id': str(len(sent)), 'name': 'manage_documents', 'arguments': json.dumps(args)}],
                    }
                )
                + '\n\n'
            )
        else:
            yield 'data: {"delta":"[Reise](#document-own): Berge und Meer"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    response = asyncio.run(
        assistant.chat(request('alice', {'provider': 'openai', 'message': 'Finde mein Dokument über Berge'}))
    )

    async def collect():
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(c[6:]) for c in asyncio.run(collect()) if c.startswith('data: {')]
    assert not [e for e in events if e.get('error')], events
    assert (
        sum(
            e.get('type') == 'tool_output' and e.get('tool') == 'manage_documents' and e.get('exit_code') == 0
            for e in events
        )
        == 2
    )
    assert '[Reise](#document-own)' in ''.join(e.get('delta', '') for e in events)
    schema = next(s for s in sent[0][1] if s['function']['name'] == 'manage_documents')
    assert schema['function']['parameters']['properties']['action']['enum'] == [
        'search',
        'read',
        'read_many',
        'create',
        'propose',
    ]
    assert 'Berge und Meer' in json.dumps(sent[2][0], ensure_ascii=False)
    assert 'Berge geheim' not in json.dumps(sent[2][0], ensure_ascii=False)
    sid = next(e['session_id'] for e in events if e.get('session_id'))
    messages = assistant._history('alice', sid, include_metadata=True)
    assert [e['tool'] for e in messages[-1]['metadata']['tool_events']] == ['manage_documents', 'manage_documents']


def test_specialist_is_excluded_and_work_classifies_reads():
    from myai.specialists import allowed_tools
    from myai.assistant_context import specialist_mode
    from myai.agent_work import _tool

    assert 'manage_documents' in allowed_tools()
    token = specialist_mode.set('research')
    try:
        assert 'manage_documents' not in allowed_tools()
    finally:
        specialist_mode.reset(token)
    for action in ('search', 'read', 'read_many'):
        assert not _tool('manage_documents', json.dumps({'action': action}))['effectful']
    assert _tool('manage_documents', json.dumps({'action': 'delete'}))['effectful']


def test_document_authority_is_owner_bound_and_rechecked(monkeypatch, database):
    from myai.document_permissions import document_access
    from myai.specialists import allowed_tools

    setup_docs(monkeypatch, database)
    allowed = {'value': True}
    with document_access('alice', lambda: allowed['value']):
        assert 'manage_documents' in allowed_tools()
        assert call({'action': 'read', 'document_id': 'own'})['exit_code'] == 0
        assert call({'action': 'read', 'document_id': 'other'}, owner='bob')['exit_code'] == 1
        allowed['value'] = False
        assert 'manage_documents' not in allowed_tools()
        assert call({'action': 'read', 'document_id': 'own'})['exit_code'] == 1
        assert call({'action': 'search', 'query': 'Reise'})['exit_code'] == 1
    assert 'manage_documents' in allowed_tools()

    def broken():
        raise RuntimeError('synthetic auth failure')

    with document_access('alice', broken):
        assert 'manage_documents' not in allowed_tools()
        assert call({'action': 'read', 'document_id': 'own'})['exit_code'] == 1


def chat_events(monkeypatch, attempts, message='Lies mein Dokument Reise.'):
    """The events and the texts the model received, when it answers with these calls one after the other."""
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    received = []

    async def model(candidates, messages, **kwargs):
        received.append(json.dumps(messages, ensure_ascii=False))
        if len(received) <= len(attempts):
            call = {
                'id': str(len(received)),
                'name': 'manage_documents',
                'arguments': json.dumps(attempts[len(received) - 1]),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': message}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    chat_events.session = next(event['session_id'] for event in events if event.get('session_id'))
    return [event for event in events if event.get('type') == 'tool_output'], received


def test_a_corrected_read_succeeds_after_the_named_mistake(monkeypatch, database):
    setup_docs(monkeypatch, database)
    outputs, received = chat_events(
        monkeypatch,
        [
            {'action': 'read', 'document_id': 'own', 'limit': 5},
            {'action': 'read', 'document_id': 'own', 'revision': 'unbekannt'},
            {'action': 'read', 'document_id': 'own'},
        ],
    )
    assert [event['exit_code'] for event in outputs] == [1, 1, 0]
    assert 'Unbekannte Felder: limit' in received[1] and 'inzwischen geändert' in received[2]
    assert outputs[2]['output'].endswith('gelesen.')
    saved = assistant._history('alice', chat_events.session, include_metadata=True)[-1]['metadata']['tool_events']
    assert [event['exit_code'] for event in saved] == [1, 1, 0]


def test_a_request_that_stays_wrong_fails_every_time_and_writes_nothing(monkeypatch, database):
    setup_docs(monkeypatch, database)
    with_proposals(database)
    wrong = {'action': 'propose', 'document_id': 'own', 'find': 'Berge', 'replacement': 'Hügel'}
    outputs, received = chat_events(monkeypatch, [wrong, wrong], 'Ändere in meinem Dokument Reise Berge zu Hügel.')
    assert [event['exit_code'] for event in outputs] == [1, 1]
    assert all('Es fehlt: revision' in event['output'] for event in outputs)
    with assistant.SessionLocal() as db:
        assert db.query(DocumentProposal).count() == 0
        assert db.get(Document, 'own').current_content.startswith('Berge und Meer')
