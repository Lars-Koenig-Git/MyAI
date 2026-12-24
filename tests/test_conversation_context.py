import asyncio
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text

from test_assistant_credentials import database, request
import myai.assistant as assistant
import myai.conversation_context as context
from myai.base.database import Session, ChatMessage


def make_chat(n=14):
    db = assistant.SessionLocal()
    db.add(
        Session(id='chat', owner='alice', name='Synthetic', endpoint_url='https://example.test', model='m', headers={})
    )
    db.flush()
    for i in range(n):
        db.add(
            ChatMessage(
                id=f'{i:02}',
                session_id='chat',
                role='user' if i % 2 == 0 else 'assistant',
                content=f'message {i}',
                meta_data=json.dumps({'keep': i}),
            )
        )
    db.commit()
    db.close()


@pytest.fixture
def setup_chat(database, monkeypatch):
    make_chat()
    monkeypatch.setattr(context, 'window_info', lambda *_: (16000, 'provider_cache'))
    return {'provider': 'openai', 'base_url': 'https://example.test', 'model': 'm', 'key': 'synthetic'}


def fake_stream(summary='Summary', hook=None):
    async def stream(url, model, messages, **kwargs):
        if hook:
            hook()
        yield 'data: ' + json.dumps({'delta': summary}) + '\n\n'
        yield 'data: [DONE]\n\n'

    return stream


def test_checkpoint_preserves_original_and_recent_metadata(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm

    before = context.load_history('alice', 'chat')
    db = assistant.SessionLocal()
    row = db.query(ChatMessage).filter_by(id='13').one()
    row.meta_data = json.dumps(
        {'tool_events': [{'tool': 'manage_notes', 'command': 'x', 'output': 'recent result', 'exit_code': 0}]}
    )
    db.commit()
    db.close()
    before = context.load_history('alice', 'chat')
    monkeypatch.setattr(llm, 'stream_llm', fake_stream('synthetic summary\n' + context.END_MARKER))
    result = asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    after = context.load_history('alice', 'chat')
    assert [(r['id'], r['content']) for r in before] == [(r['id'], r['content']) for r in after]
    assert result['summarized_count'] == 8
    assert after[7]['metadata']['keep'] == 7
    model, info = context.compose_history(after)
    assert info['through_id'] == '07'
    assert 'synthetic summary' in model[0]['content'] and model[0]['role'] != 'system'
    assert 'recent result' in json.dumps(model)
    after[0]['content'] = 'changed'
    assert context.compose_history(after)[1] is None
    with pytest.raises(HTTPException) as exc:
        context.load_history('bob', 'chat')
    assert exc.value.status_code == 404


def test_chat_history_marks_where_older_messages_were_summarized(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm

    assert assistant.session_history('chat', request('alice'))['compaction'] is None
    monkeypatch.setattr(llm, 'stream_llm', fake_stream('Kurze Zusammenfassung\n' + context.END_MARKER))
    asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    history = assistant.session_history('chat', request('alice'))
    assert history['compaction'] == {
        'through_id': '07',
        'summarized_count': 8,
        'summary': 'Kurze Zusammenfassung',
    }
    # The full chat stays visible; the notice only marks the boundary.
    assert len(history['messages']) == 14
    assert assistant.session_history('chat', request('alice'), limit=2)['compaction']['through_id'] == '07'
    db = assistant.SessionLocal()
    db.query(ChatMessage).filter_by(id='00').one().content = 'changed'
    db.commit()
    db.close()
    assert assistant.session_history('chat', request('alice'))['compaction'] is None


@pytest.mark.parametrize('text', ['no marker', context.END_MARKER])
def test_incomplete_summary_does_not_write(setup_chat, monkeypatch, text):
    import myai.engine.llm_core as llm

    before = context.load_history('alice', 'chat')
    monkeypatch.setattr(llm, 'stream_llm', fake_stream(text))
    with pytest.raises(HTTPException):
        asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    assert context.load_history('alice', 'chat') == before


@pytest.mark.parametrize(('model', 'factor'), [('qwen3:4b', 2), ('qwen3:4b-instruct', 1)])
def test_native_ollama_summary_reserves_reasoning_and_only_saves_visible_text(setup_chat, monkeypatch, model, factor):
    import myai.engine.llm_core as llm

    window = 6400
    monkeypatch.setattr(context, 'window_info', lambda *_: (window, 'user_setting'))
    record = {**setup_chat, 'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': model}
    sent = []

    async def stream(url, model, messages, **kwargs):
        assert kwargs['max_tokens'] == factor * context.SUMMARY_MAX_TOKENS
        assert context.estimate_tokens(messages) + kwargs['max_tokens'] <= int(window * 0.70)
        sent.append(messages)
        yield 'data: {"delta":"structured reasoning","thinking":true}\n\n'
        yield 'data: ' + json.dumps({'delta': 'Vereinbart ist Donnerstag. ' + context.END_MARKER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm, 'stream_llm', stream)
    result = asyncio.run(context.compact('alice', 'chat', record, validate_record=lambda: True))
    assert result['summarized_count'] == 8 and len(sent) == 1
    assert context.load_context('alice', 'chat')[1][0]['summary'] == 'Vereinbart ist Donnerstag.'


def test_changed_history_or_model_aborts_save(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm

    def mutate():
        db = assistant.SessionLocal()
        db.query(ChatMessage).filter_by(id='00').one().content = 'edited'
        db.commit()
        db.close()

    monkeypatch.setattr(llm, 'stream_llm', fake_stream('text ' + context.END_MARKER, mutate))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    assert exc.value.status_code == 409
    assert context.compose_history(context.load_history('alice', 'chat'))[1] is None
    monkeypatch.setattr(llm, 'stream_llm', fake_stream('text ' + context.END_MARKER))
    checks = iter([True, False])
    with pytest.raises(HTTPException):
        asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: next(checks)))


def test_cancellation_does_not_write(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm

    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError()
        yield ''

    before = context.load_history('alice', 'chat')
    monkeypatch.setattr(llm, 'stream_llm', cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    assert context.load_history('alice', 'chat') == before


def test_repeat_summary_and_oversized_old_message(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm

    monkeypatch.setattr(llm, 'stream_llm', fake_stream('first ' + context.END_MARKER))
    asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    db = assistant.SessionLocal()
    for i in range(14, 20):
        db.add(
            ChatMessage(
                id=f'{i:02}', session_id='chat', role='user' if i % 2 == 0 else 'assistant', content=f'message {i}'
            )
        )
    db.commit()
    db.close()
    history = context.load_history('alice', 'chat')
    messages, end = context.build_summary_messages(history, setup_chat['base_url'], setup_chat['model'])
    assert 'first' in json.dumps(messages)
    assert end == 14
    db = assistant.SessionLocal()
    db.query(ChatMessage).filter_by(id='08').one().content = 'x' * 100000
    db.commit()
    db.close()
    with pytest.raises(HTTPException) as exc:
        context.build_summary_messages(
            context.load_history('alice', 'chat'), setup_chat['base_url'], setup_chat['model']
        )
    assert exc.value.status_code == 413


def test_failed_step_is_in_the_summary_request_and_the_younger_half_stays_word_for_word(setup_chat):
    db = assistant.SessionLocal()
    step = {
        'round': 1,
        'tool': 'manage_documents',
        'command': '{}',
        'output': 'Ungültige Dokumentaktion: Es fehlt: revision.',
        'exit_code': 1,
        'status': 'failed',
        'call': '{"action":"propose","document_id":"d1"}',
    }
    db.query(ChatMessage).filter_by(id='03').one().meta_data = json.dumps({'tool_events': [step]})
    db.commit()
    db.close()
    history = context.load_history('alice', 'chat')
    messages, end = context.build_summary_messages(history, setup_chat['base_url'], setup_chat['model'])
    asked = json.dumps(messages, ensure_ascii=False)
    assert 'Es fehlt: revision' in asked and 'propose' in asked
    assert 'missglückte Schritte' in messages[0]['content']
    sizes = [context.estimate_tokens(context.model_context([row], None)[0]) for row in history]
    assert context.newest_within(history, sum(sizes[-5:])) == 5
    assert context.newest_within(history, sum(sizes[-5:]) - 1) == 4
    assert context.newest_within(history, sum(sizes) * 2) == len(history)


def test_short_auto_compaction_keeps_trailing_unanswered_message(database, monkeypatch):
    import myai.engine.llm_core as llm

    make_chat(3)
    before = context.load_history('alice', 'chat')
    assert not context.can_compact_history(before, keep_recent=2)
    assert context.can_compact_history(before)
    assert not context.can_compact_history(before[-1:])

    async def stream(url, model, messages, **kwargs):
        assert 'message 0' in messages[1]['content']
        assert 'message 1' in messages[1]['content']
        assert 'message 2' not in messages[1]['content']
        yield 'data: {"delta":"Earlier exchange ' + context.END_MARKER + '"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(context, 'window_info', lambda *_: (16000, 'provider_cache'))
    monkeypatch.setattr(llm, 'stream_llm', stream)
    record = {'base_url': 'https://example.test', 'model': 'm', 'key': 'synthetic'}
    result = asyncio.run(
        context.compact('alice', 'chat', record, validate_record=lambda: True, keep_recent=0, split_oversized=True)
    )
    recent, checkpoint, _ = context.load_context('alice', 'chat')
    assert result == {'through_id': '01', 'summarized_count': 2}
    assert recent == before[-1:]
    assert checkpoint[0]['summary'] == 'Earlier exchange'


def test_oversized_auto_summary_uses_projected_history_and_saves_one_boundary(setup_chat, monkeypatch):
    import myai.engine.llm_core as llm
    from myai.assistant_context import approved_model

    monkeypatch.setattr(llm, 'stream_llm', fake_stream('Previous summary ' + context.END_MARKER))
    asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    with assistant.SessionLocal() as db:
        row = db.query(ChatMessage).filter_by(id='08').one()
        row.content = 'Begin\n' + 'Früheres Thema "Beispiel".\n' * 4500 + 'End.'
        row.meta_data = json.dumps(
            {
                'keep': 'not approved metadata',
                'tool_events': [
                    {'tool': 'web_search', 'exit_code': 0, 'output': 'approved result'},
                    {'tool': 'manage_contacts', 'exit_code': 0, 'output': 'not approved tool'},
                ],
            }
        )
        db.commit()
    before = context.load_history('alice', 'chat')
    requests = []

    async def stream(url, model, messages, **kwargs):
        assert approved_model.get() == (url, model) == (setup_chat['base_url'], setup_chat['model'])
        assert context.estimate_tokens(messages) + kwargs['max_tokens'] <= int(16000 * 0.70)
        assert messages[1]['metadata']['trusted'] is False
        assert context.load_history('alice', 'chat') == before
        payload = json.loads(messages[1]['content'].splitlines()[-2])
        requests.append(payload)
        yield 'data: ' + json.dumps({'delta': f'Part {len(requests)} {context.END_MARKER}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm, 'stream_llm', stream)
    result = asyncio.run(
        context.compact('alice', 'chat', setup_chat, validate_record=lambda: True, keep_recent=0, split_oversized=True)
    )
    assert 1 < len(requests) <= context.MAX_SUMMARY_FRAGMENTS
    assert [payload['fragment'] for payload in requests] == list(range(1, len(requests) + 1))
    assert [payload['last_fragment'] for payload in requests] == [False] * (len(requests) - 1) + [True]
    assert [payload['previous_summary'] for payload in requests] == (
        ['Previous summary'] + [f'Part {part}' for part in range(1, len(requests))]
    )
    projected = json.loads(''.join(payload['conversation_fragment'] for payload in requests))
    # Without the metadata of the messages: a result stands once in the request, not again as plain text.
    from myai.engine.prompt_security import _escape_guard_markers

    expected = json.loads(
        _escape_guard_markers(
            context._canonical(
                [
                    {k: v for k, v in item.items() if k != 'metadata'}
                    for item in assistant._history_for_model(before[8:10])
                ]
            )
        )
    )
    assert projected == expected
    assert 'approved result' in json.dumps(projected)
    assert 'not approved' not in json.dumps(projected)
    assert result == {'through_id': '09', 'summarized_count': 10}
    after = context.load_history('alice', 'chat')
    assert after[9]['metadata'].pop(context.CHECKPOINT)['summary'] == f'Part {len(requests)}'
    assert after == before


@pytest.mark.parametrize('problem', ['invalid output', 'cancelled', 'model changed', 'history changed'])
def test_oversized_auto_summary_aborts_without_saving_any_fragment(setup_chat, monkeypatch, problem):
    import myai.engine.llm_core as llm

    monkeypatch.setattr(llm, 'stream_llm', fake_stream('Previous summary ' + context.END_MARKER))
    asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    with assistant.SessionLocal() as db:
        db.query(ChatMessage).filter_by(id='08').one().content = 'old conversation\n' * 4000
        db.commit()
    before = context.load_history('alice', 'chat')
    requests = []

    async def stream(url, model, messages, **kwargs):
        requests.append(messages)
        if len(requests) == 1 and problem == 'history changed':
            with assistant.SessionLocal() as db:
                db.query(ChatMessage).filter_by(id='13').one().content = 'edited newer message'
                db.commit()
        if len(requests) == 2 and problem == 'cancelled':
            raise asyncio.CancelledError()
        marker = '' if len(requests) == 2 else context.END_MARKER
        yield 'data: ' + json.dumps({'delta': 'Some summary ' + marker}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm, 'stream_llm', stream)
    error = asyncio.CancelledError if problem == 'cancelled' else HTTPException
    with pytest.raises(error) as failure:
        asyncio.run(
            context.compact(
                'alice',
                'chat',
                setup_chat,
                keep_recent=0,
                split_oversized=True,
                validate_record=lambda: not requests or problem != 'model changed',
            )
        )
    if problem in {'model changed', 'history changed'}:
        assert len(requests) == 1
        assert failure.value.status_code == 409
    else:
        assert len(requests) == 2
    if problem == 'history changed':
        before[-1]['content'] = 'edited newer message'
    assert context.load_history('alice', 'chat') == before


def test_summary_budget_uses_cached_window_without_network(setup_chat, monkeypatch):
    from myai.context_usage import window_info

    monkeypatch.setattr(context, 'window_info', window_info)

    def blocked(*args, **kwargs):
        raise AssertionError('unexpected window probe')

    monkeypatch.setattr('socket.socket.connect', blocked)
    messages, end = context.build_summary_messages(
        context.load_history('alice', 'chat'), setup_chat['base_url'], setup_chat['model']
    )
    assert end == 8
    assert messages


def test_long_chat_reads_only_checkpoint_and_recent_rows(database, monkeypatch):
    import myai.engine.llm_core as llm

    make_chat(120)
    record = {'provider': 'openai', 'base_url': 'https://example.test', 'model': 'chosen', 'key': 'synthetic'}
    monkeypatch.setattr(context, 'window_info', lambda *_: (16000, 'provider_cache'))
    monkeypatch.setattr(
        llm, 'stream_llm', fake_stream('Korrektur: Termin am Dienstag. Aufgabe bleibt offen. ' + context.END_MARKER)
    )
    compacted = asyncio.run(context.compact('alice', 'chat', record, validate_record=lambda: True))
    assert compacted['summarized_count'] == 114
    loaded = []

    def count_rows(session, row):
        if isinstance(row, ChatMessage):
            loaded.append(row.id)

    event.listen(assistant.SessionLocal, 'loaded_as_persistent', count_rows)
    recent, checkpoint, revision = context.load_context('alice', 'chat')
    messages, info = context.model_context(recent, checkpoint)
    assert len(loaded) == 7 and len(messages) == 7
    assert info == compacted
    assert 'Termin am Dienstag' in messages[0]['content']
    assert context.history_revision('alice', 'chat') == revision
    assert len(loaded) == 7
    with pytest.raises(HTTPException) as forbidden:
        context.load_context('bob', 'chat')
    assert forbidden.value.status_code == 404
    with database.begin() as connection:
        connection.execute(text("UPDATE chat_messages SET content='Termin am Donnerstag' WHERE id='00'"))
    assert context.history_revision('alice', 'chat') != revision
    recent, checkpoint, _ = context.load_context('alice', 'chat')
    assert checkpoint is None and len(recent) == 120
    assert recent[0]['content'] == 'Termin am Donnerstag'


def test_upgrade_rechecks_checkpoints_with_old_memory_tool_results(setup_chat, database, monkeypatch):
    from myai.base.database import install_history_tracking
    from myai.engine import llm_core
    from myai.engine.prompt_security import untrusted_context_message

    old_memory = 'Erfundene frühere Adresse aus dem Brain'
    memory_event = {
        'tool': 'manage_memory',
        'command': 'search\nAdresse',
        'output': old_memory,
        'exit_code': 0,
        'status': 'completed',
    }
    with assistant.SessionLocal.begin() as db:
        db.get(ChatMessage, '05').meta_data = json.dumps({'tool_events': [memory_event]})
    history = context.load_history('alice', 'chat')
    projected = assistant._history_for_model(history[:8])
    projected.insert(
        5, untrusted_context_message('früheres Werkzeugergebnis', json.dumps(memory_event, ensure_ascii=False))
    )
    checkpoint = {
        'version': 1,
        'summary': old_memory,
        'through_id': '07',
        'prefix_hash': context._hash(
            {
                'rows': [{k: row[k] for k in ('id', 'role', 'content')} for row in history[:8]],
                'model_history': projected,
            }
        ),
    }
    with assistant.SessionLocal.begin() as db:
        db.get(ChatMessage, '07').meta_data = json.dumps({context.CHECKPOINT: checkpoint})
    with database.begin() as connection:
        connection.exec_driver_sql('ALTER TABLE myai_history_state DROP COLUMN verified_prefix_hash')
        connection.exec_driver_sql(
            "UPDATE myai_history_state SET through_id='07', summarized_count=8 WHERE session_id='chat'"
        )
    install_history_tracking(database)

    recent, summary, _ = context.load_context('alice', 'chat')
    assert len(recent) == 14 and summary is None
    assert old_memory not in json.dumps(context.model_context(recent, summary)[0], ensure_ascii=False)
    loaded = context.load_history('alice', 'chat')
    assert loaded[5]['metadata']['tool_events'] == [memory_event]
    assert loaded[7]['metadata'][context.CHECKPOINT] == checkpoint

    async def summarize(url, model, messages, **kwargs):
        payload = json.dumps(messages, ensure_ascii=False)
        assert old_memory not in payload and 'message 5' in payload
        yield 'data: {"delta":"Neue Zusammenfassung. ' + context.END_MARKER + '"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, 'stream_llm', summarize)
    result = asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    assert result['summarized_count'] == 8
    monkeypatch.setattr(context, '_read', lambda *_: pytest.fail('verified checkpoint should use the fast path'))
    recent, summary, _ = context.load_context('alice', 'chat')
    assert len(recent) == 6 and summary[0]['summary'] == 'Neue Zusammenfassung.'


@pytest.mark.parametrize(
    'operation',
    [
        "UPDATE chat_messages SET role='tool' WHERE id='00'",
        "DELETE FROM chat_messages WHERE id='07'",
        "UPDATE chat_messages SET timestamp=NULL WHERE id='13'",
        "INSERT INTO chat_messages (id, session_id, role, content) VALUES ('first','chat','user','before')",
        "UPDATE chat_messages SET metadata='{\"tool_events\":[{\"tool\":\"manage_notes\",\"exit_code\":0}]}' WHERE id='07'",
    ],
)
def test_legacy_database_keeps_valid_boundary_and_invalidates_prefix_writes(
    setup_chat, database, monkeypatch, operation
):
    import myai.engine.llm_core as llm

    monkeypatch.setattr(llm, 'stream_llm', fake_stream('summary ' + context.END_MARKER))
    asyncio.run(context.compact('alice', 'chat', setup_chat, validate_record=lambda: True))
    with database.begin() as connection:
        # A database snapshot from a pre-tracking version has only the v1
        # message metadata and receives the tracker on upgrade.
        connection.execute(text('DELETE FROM myai_history_state'))
    recent, checkpoint, revision = context.load_context('alice', 'chat')
    assert len(recent) == 6 and checkpoint[0]['through_id'] == '07'
    assert context.history_revision('alice', 'chat') == revision
    with database.begin() as connection:
        connection.execute(text("UPDATE chat_messages SET content='recent update' WHERE id='13'"))
    after, same_checkpoint, updated = context.load_context('alice', 'chat')
    assert after[-1]['content'] == 'recent update' and same_checkpoint == checkpoint and updated != revision
    with database.begin() as connection:
        connection.exec_driver_sql(operation)
    assert context.load_context('alice', 'chat')[1] is None
