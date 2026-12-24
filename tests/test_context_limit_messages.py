"""Context safeguards and optional compaction over synthetic conversations."""

import asyncio
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
from test_context_memory_flow import _isolate, _session, _messages, _collect, _events
from myai.base.database import Document, DocumentVersion
import myai.assistant as assistant
from myai import conversation_context, context_usage


def test_context_preview_explains_required_ollama_window(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    from myai.engine import model_context

    monkeypatch.setattr(model_context, '_context_cache', {})
    monkeypatch.setattr(model_context, '_lookup_known', lambda _: None)
    save('alice', 'local', 'unknown-fixture', '')
    info = asyncio.run(assistant.context_status(request('alice', {'provider': 'local'})))
    assert info['context_length'] is None and info['requires_window'] is True
    save('alice', 'together', 'unknown-fixture', 'synthetic-key')
    info = asyncio.run(assistant.context_status(request('alice', {'provider': 'together'})))
    assert info['context_length'] is None and info['requires_window'] is False


@pytest.mark.parametrize(
    ('reason', 'expected'),
    [('window_unknown', 'Ollama'), ('hard_max', 'Schutzgrenze'), ('input_budget', 'Eingabebudget')],
)
def test_actual_limit_reports_its_cause(database, monkeypatch, tmp_path, reason, expected):
    _isolate(monkeypatch, tmp_path)
    save('alice', 'together', 'unknown-fixture', 'synthetic-key')

    async def stream(*args, **kwargs):
        yield 'data: ' + json.dumps({'type': 'context_limit', 'data': {'reason': reason}}) + '\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', stream)
    response = asyncio.run(assistant.chat(request('alice', {'provider': 'together', 'message': 'Hallo'})))
    errors = [e['error'] for e in _events(_collect(response)) if e.get('error')]
    assert len(errors) == 1 and expected in errors[0]
    assert 'Der Kontext ist zu groß' not in errors[0]


def test_oversized_summary_prefix_does_not_block_unknown_auto_chat(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    from myai.engine import model_context

    monkeypatch.setattr(model_context, '_context_cache', {})
    monkeypatch.setattr(model_context, '_lookup_known', lambda _: None)
    sid = 'unknown-summary-budget'
    _session('alice', sid, provider='together', model='unknown-fixture')
    values = [
        ('user' if i % 2 == 0 else 'assistant', 'x' * 140000 if i == 1 else f'Fiktiver Turn {i}') for i in range(8)
    ]
    _messages(sid, values)
    before = conversation_context.load_history('alice', sid)
    # Prove the actual summary builder cannot fit its first complete pair.
    with pytest.raises(HTTPException) as error:
        conversation_context.build_summary_messages(before, 'https://api.together.xyz/v1', 'unknown-fixture')
    assert error.value.status_code == 413
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(messages)
        yield 'data: {"delta":"Es geht weiter."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'together',
                    'session_id': sid,
                    'message': 'Und weiter?',
                    'context': {'memories': False, 'web': False},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert any(e.get('type') == 'context_compaction' and e.get('state') == 'skipped' for e in events)
    assert not any(e.get('error') for e in events)
    assert any(e.get('delta') == 'Es geht weiter.' for e in events)
    assert calls and any(m.get('content') == 'x' * 140000 for m in calls[0])
    after = conversation_context.load_history('alice', sid)
    assert [(m['id'], m['role'], m['content']) for m in after[:8]] == [
        (m['id'], m['role'], m['content']) for m in before
    ]
    assert not any(conversation_context.CHECKPOINT in m['metadata'] for m in after)


@pytest.mark.parametrize(
    ('start_tokens', 'summary_count', 'summary_fails'), [(949, 0, False), (951, 2, False), (950, 1, True)]
)
def test_default_compaction_rechecks_context_before_answering(
    database, monkeypatch, tmp_path, start_tokens, summary_count, summary_fails
):
    _isolate(monkeypatch, tmp_path)
    sid = 'automatic-budget-threshold'
    provider = 'local' if summary_fails else 'openai'
    _session('alice', sid, provider=provider, model='llama3.2:3b' if summary_fails else 'gpt-4.1')
    # Long enough that a summary pays off: the older part is far larger than the summary it becomes.
    filler = ' Fiktiver Verlaufstext.' * 120
    original = [
        ('user', 'Vorherige Frage eins' + filler),
        ('assistant', 'Vorherige Antwort eins' + filler),
        ('user', 'Vorherige Frage zwei' + filler),
        ('assistant', 'Vorherige Antwort zwei' + filler),
    ]
    _messages(sid, original)
    calls = []

    def size(messages, *args, **kwargs):
        tokens = start_tokens
        if not any(m.get('content') == original[1][1] for m in messages):
            tokens = 950 if any(m.get('content') == original[3][1] for m in messages) else 500
        return {
            'input_tokens': tokens,
            'input_budget': 1000,
            'hard_budget_source': 'auto_hard_max',
            'hard_budget': 32000,
            'context_length': 128000,
            'blocking': False,
        }

    async def summarize(url, model, messages, **kwargs):
        calls.append(('summary', messages))
        if summary_fails:
            yield 'event: error\ndata: {"error":"Synthetic summary failure"}\n\n'
            return
        yield 'data: {"delta":"Die früheren Fragen wurden geklärt. [[MYAI_SUMMARY_COMPLETE]]"}\n\n'
        yield 'data: [DONE]\n\n'

    async def answer(candidates, messages, **kwargs):
        calls.append(('answer', messages))
        yield 'data: {"delta":"Es geht weiter."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(context_usage, 'snapshot', size)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', answer)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice', {'provider': provider, 'session_id': sid, 'message': 'Und weiter?', 'context': {'web': False}}
            )
        )
    )
    events = _events(_collect(response))
    assert not any(e.get('error') for e in events), events
    assert [name for name, _ in calls] == ['summary'] * summary_count + ['answer']
    assert calls[-1][1][-1]['content'] == 'Und weiter?'
    assert [event['state'] for event in events if event.get('type') == 'context_compaction'] == [
        'running',
        'skipped' if summary_fails else 'done',
    ] * summary_count
    saved = conversation_context.load_history('alice', sid)
    assert [(m['role'], m['content']) for m in saved[:4]] == original
    assert (conversation_context.compose_history(saved)[1] or {}).get('summarized_count', 0) == (
        0 if summary_fails else summary_count * 2
    )


@pytest.mark.parametrize('history_enabled', [True, False])
def test_context_full_after_document_creation_keeps_the_tool_receipt(database, monkeypatch, tmp_path, history_enabled):
    import copy
    from myai import document_read

    _isolate(monkeypatch, tmp_path)
    for table in (Document.__table__, DocumentVersion.__table__):
        table.create(database)
    monkeypatch.setattr(document_read, 'SessionLocal', assistant.SessionLocal)
    sid = 'tool-round-summary'
    _session('alice', sid)
    filler = ' Fiktiver Verlaufstext.' * 120
    original = [
        ('user', 'Anfang der früheren Unterhaltung' + filler),
        ('assistant', 'Frühere Antwort' + filler),
        ('user', 'Noch eine Frage' + filler),
        ('assistant', 'Noch eine Antwort' + filler),
    ]
    _messages(sid, original)
    instruction = 'Erstelle eine Notiz zum Probentermin.'
    observations = []

    def size(messages, *args, **kwargs):
        first = not any(message['role'] == 'tool' for message in messages)
        summarized = any(message.get('metadata', {}).get('context_kind') == 'summary' for message in messages)
        tokens = 940 if first else (600 if summarized else 1050)
        return {
            'input_tokens': tokens,
            'input_budget': 1000,
            'hard_budget_source': 'auto_hard_max',
            'hard_budget': 32000,
            'context_length': 128000,
            'blocking': tokens > 1000,
            'reason': 'input_budget' if tokens > 1000 else None,
        }

    async def summarize(url, model, messages, **kwargs):
        observations.append('summary')
        assert 'Anfang der früheren Unterhaltung' in messages[1]['content']
        assert instruction not in messages[1]['content']
        assert 'Einmalige Testnotiz' not in messages[1]['content']
        yield 'data: {"delta":"Früheres Gespräch. [[MYAI_SUMMARY_COMPLETE]]"}\n\n'
        yield 'data: [DONE]\n\n'

    sent = []

    async def model(candidates, messages, **kwargs):
        observations.append('chat')
        sent.append(copy.deepcopy(messages))
        if len(sent) == 1:
            assert messages[-1]['content'] == instruction
            call = {
                'id': 'create-once',
                'name': 'manage_documents',
                'arguments': json.dumps(
                    {'action': 'create', 'title': 'Einmalige Testnotiz', 'content': 'Fiktiver Inhalt.'}
                ),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            assert any(message['content'] == instruction for message in messages)
            assert any('Früheres Gespräch' in (message.get('content') or '') for message in messages)
            assert any('Einmalige Testnotiz' in message['content'] for message in messages if message['role'] == 'tool')
            yield 'data: {"delta":"Die Notiz wurde gespeichert."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(context_usage, 'snapshot', size)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'session_id': sid,
                    'message': instruction,
                    'context': {'web': False, 'chat_history': history_enabled},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert [e['state'] for e in events if e.get('type') == 'context_compaction'] == (
        ['running', 'done'] if history_enabled else []
    )
    with assistant.SessionLocal() as db:
        assert db.query(Document).filter_by(owner='alice', title='Einmalige Testnotiz').count() == 1
    saved = conversation_context.load_history('alice', sid)
    assert [(m['role'], m['content']) for m in saved[:4]] == original
    assert saved[-2]['content'] == instruction
    assert [tool['status'] for tool in saved[-1]['metadata']['tool_events']] == ['completed']
    if history_enabled:
        assert observations == ['chat', 'summary', 'chat']
        assert not any(e.get('error') for e in events), events
        assert saved[-1]['content'].startswith('Die Notiz wurde gespeichert.\n\n[Dokument öffnen](#document-')
        assert saved[-1]['metadata']['context_checkpoint_used']['through_id'] == saved[1]['id']
    else:
        assert observations == ['chat']
        assert any('Eingabebudget' in e.get('error', '') for e in events)
        assert saved[-1]['metadata']['stopped'] is True
        assert conversation_context.compose_history(saved)[1] is None


@pytest.mark.parametrize('status', [409])
def test_summary_conflict_is_not_swallowed(database, monkeypatch, tmp_path, status):
    # A failed summary (502) while the chat still fits is answered with the
    # full history: test_context_memory_flow.py::test_failed_automatic_summary_*.
    _isolate(monkeypatch, tmp_path)
    sid = 'summary-failure'
    _session('alice', sid, provider='together', model='unknown-fixture')
    _messages(
        sid,
        [
            ('user' if i % 2 == 0 else 'assistant', f'Fiktiver Turn {i}' + ' Fiktiver Verlaufstext.' * 120)
            for i in range(8)
        ],
    )
    monkeypatch.setattr(
        context_usage,
        'snapshot',
        lambda *args, **kwargs: {
            'input_tokens': 9000,
            'input_budget': 6000,
            'hard_budget_source': 'auto_hard_max',
            'context_length': None,
            'blocking': False,
        },
    )

    async def fail(*args, **kwargs):
        raise HTTPException(status, 'Synthetischer Konflikt oder Modellfehler')

    monkeypatch.setattr(conversation_context, 'compact', fail)

    async def forbidden(*args, **kwargs):
        raise AssertionError('Main model must not start')
        yield ''

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', forbidden)
    response = asyncio.run(
        assistant.chat(request('alice', {'provider': 'together', 'session_id': sid, 'message': 'Weiter'}))
    )
    events = _events(_collect(response))
    assert any(e.get('error') == 'Synthetischer Konflikt oder Modellfehler' for e in events)
    assert not any(e.get('state') == 'skipped' for e in events)


def test_short_history_under_a_heavy_base_load_is_kept_and_the_reply_room_is_trimmed(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    sid = 'heavy-base-short-history'
    _session('alice', sid)
    original = [
        ('user', 'Hallo'),
        ('assistant', 'Guten Tag, wie kann ich helfen?'),
        ('user', 'Wie geht es dir?'),
        ('assistant', 'Gut, danke.'),
    ]
    _messages(sid, original)
    # A small window: the tool descriptions alone take more than half of it, the full reply reserve
    # (4096) would leave nothing for the conversation.
    monkeypatch.setattr(context_usage, 'window_info', lambda record: (8192, 'user_setting'))
    summaries, sent = [], []

    async def summarize(url, model, messages, **kwargs):
        summaries.append(messages)
        yield 'data: {"delta":"Zusammenfassung. [[MYAI_SUMMARY_COMPLETE]]"}\n\n'
        yield 'data: [DONE]\n\n'

    async def answer(candidates, messages, **kwargs):
        sent.append((messages, kwargs['max_tokens']))
        yield 'data: {"delta":"Es geht weiter."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', answer)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice', {'provider': 'openai', 'session_id': sid, 'message': 'Und weiter?', 'context': {'web': False}}
            )
        )
    )
    events = _events(_collect(response))
    assert not any(e.get('error') for e in events), events
    assert not summaries and not any(e.get('type') == 'context_compaction' for e in events)
    assert not any(e.get('type') == 'context_limit' for e in events)
    # The whole history reaches the model, and the reply keeps room for a useful answer.
    ((messages, max_tokens),) = sent
    for _, text in original:
        assert any(m.get('content') == text for m in messages)
    expected_reserve = context_usage.useful_reserve(8192, 4096)
    assert 1024 <= max_tokens <= expected_reserve
    usage = [e['data'] for e in events if e.get('type') == 'context_usage'][-1]
    assert usage['output_reserve'] == max_tokens and not usage['blocking']
    saved = conversation_context.load_history('alice', sid)
    assert conversation_context.compose_history(saved)[1] is None


def test_useful_reserve_only_trims_a_small_window():
    assert context_usage.useful_reserve(8192, 4096) == 2048
    assert context_usage.useful_reserve(9600, 4096) == 2400
    assert context_usage.useful_reserve(4096, 4096) == 1024
    assert context_usage.useful_reserve(128000, 4096) == 4096
    assert context_usage.useful_reserve(200000, 32000) == 32000
    assert context_usage.useful_reserve(None, 4096) == 4096


@pytest.mark.parametrize('failure', ['unavailable', 'no_reduction'])
def test_an_unsuccessful_summary_is_not_tried_again_in_the_same_answer(database, monkeypatch, tmp_path, failure):
    from myai import document_read

    _isolate(monkeypatch, tmp_path)
    for table in (Document.__table__, DocumentVersion.__table__):
        table.create(database)
    monkeypatch.setattr(document_read, 'SessionLocal', assistant.SessionLocal)
    sid = 'failed-summary-once'
    _session('alice', sid)
    filler = ' Fiktiver Verlaufstext.' * 120
    original = [
        ('user', 'Frage eins' + filler),
        ('assistant', 'Antwort eins' + filler),
        ('user', 'Frage zwei' + filler),
        ('assistant', 'Antwort zwei' + filler),
    ]
    _messages(sid, original)
    attempts = []

    async def failing_compact(*args, **kwargs):
        attempts.append(kwargs.get('require_reduction'))
        if failure == 'no_reduction':
            raise HTTPException(413, conversation_context.NO_REDUCTION)
        raise HTTPException(502, 'Zusammenfassung unvollständig; Gespräch bleibt unverändert')

    monkeypatch.setattr(conversation_context, 'compact', failing_compact)
    monkeypatch.setattr(
        context_usage,
        'snapshot',
        lambda *args, **kwargs: {
            'input_tokens': 1500,
            'input_budget': 1000,
            'hard_budget_source': 'auto_hard_max',
            'hard_budget': 32000,
            'context_length': 128000,
            'blocking': False,
        },
    )
    rounds = []

    async def model(candidates, messages, **kwargs):
        rounds.append(messages)
        if len(rounds) == 1:
            call = {
                'id': 'create-once',
                'name': 'manage_documents',
                'arguments': json.dumps({'action': 'create', 'title': 'Notiz', 'content': 'Fiktiver Inhalt.'}),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Die Notiz wurde gespeichert."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {'provider': 'openai', 'session_id': sid, 'message': 'Erstelle eine Notiz.', 'context': {'web': False}},
            )
        )
    )
    events = _events(_collect(response))
    assert not any(e.get('error') for e in events), events
    assert len(rounds) == 2
    # One attempt, with the guard that a summary which does not shrink the request is never stored.
    assert attempts == [True]
    states = [(e['state'], e.get('reason')) for e in events if e.get('type') == 'context_compaction']
    assert states == [
        ('running', None),
        ('skipped', 'summary_unavailable' if failure == 'unavailable' else 'no_reduction'),
    ]
    saved = conversation_context.load_history('alice', sid)
    assert [(m['role'], m['content']) for m in saved[:4]] == original
    assert conversation_context.compose_history(saved)[1] is None


def test_long_chat_uses_reported_window_for_each_followup(database, monkeypatch, tmp_path):
    """A model outside the built-in table must not fall back to 32k on the next turn."""
    from test_model_catalog_windows import discover

    _isolate(monkeypatch, tmp_path)
    sid = 'large-window-followups'
    model = 'vendor/synthetic-long-chat'
    _session('alice', sid, provider='together', model=model)
    discover(monkeypatch, 'alice', 'together', [{'id': model, 'type': 'chat', 'context_length': 1000000}])
    history = [(role, 'Beispiel aus dem Projekt. ' * 85) for _ in range(32) for role in ('user', 'assistant')]
    _messages(sid, history)
    calls = []

    async def answer(candidates, messages, **kwargs):
        calls.append(len(messages))
        yield 'data: {"delta":"Ja."}\n\n'
        yield 'data: [DONE]\n\n'

    async def unexpected_summary(*args, **kwargs):
        pytest.fail('A chat that fits must not start a separate summary request')
        yield ''

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', answer)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', unexpected_summary)
    for _ in range(3):
        body = {'provider': 'together', 'session_id': sid, 'message': 'Weiter bitte.'}
        events = _events(_collect(asyncio.run(assistant.chat(request('alice', body)))))
        assert not any(e.get('error') or e.get('type') == 'context_compaction' for e in events)
        usage = next(e['data'] for e in events if e.get('type') == 'context_usage')
        assert usage['context_length'] == 1000000
        assert 32000 < usage['input_tokens'] < usage['input_budget'] <= 200000
    assert len(calls) == 3
    assert conversation_context.visible_compaction('alice', sid) is None
