"""Focused integration tests for conversation context and confirmed memories."""

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json
import threading

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
import myai.assistant as assistant
from myai.base.database import ChatMessage, ModelEndpoint, Session
from myai import conversation_context
from myai.api import prefs_routes
from myai.engine import ai_interaction
from myai.engine.memory import MemoryManager


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs_routes, "PREFS_FILE", str(tmp_path / "prefs.json"))
    import myai.engine.constants as constants

    memory_file = tmp_path / "memory.json"
    memory_file.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(constants, "MEMORY_FILE", str(memory_file))
    return memory_file


def _session(owner, sid, provider="openai", model="gpt-4o"):
    save(owner, provider, model, "synthetic-key")
    record = assistant.read_provider(owner, provider)
    db = assistant.SessionLocal()
    try:
        db.add(
            Session(
                id=sid,
                owner=owner,
                name="Synthetic conversation",
                endpoint_url=record["base_url"],
                model=model,
                headers={},
            )
        )
        db.commit()
    finally:
        db.close()
    return record


def _messages(sid, values, *, metadata=None):
    db = assistant.SessionLocal()
    try:
        stamp = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=len(values))
        for index, (role, content) in enumerate(values):
            meta = metadata.get(index) if metadata else None
            db.add(
                ChatMessage(
                    id=f"{sid}-msg-{index:03d}",
                    session_id=sid,
                    role=role,
                    content=content,
                    meta_data=json.dumps(meta) if meta else None,
                    timestamp=stamp + timedelta(seconds=index),
                )
            )
        db.commit()
    finally:
        db.close()


def _events(chunks):
    return [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith("data: {")]


def _memory_manager(tmp_path, name):
    path = tmp_path / name
    path.mkdir()
    return MemoryManager(str(path))


def _collect(response):
    async def run():
        return [chunk async for chunk in response.body_iterator]

    return asyncio.run(run())


def test_context_status_reports_known_unknown_and_owner_bound_targets(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    sid = "context-status-synthetic"
    record = _session("alice", sid, model="unknown-synthetic-model")
    target = hashlib.sha256(('openai\n' + record["base_url"] + "\n" + record["model"]).encode()).hexdigest()
    _messages(
        sid,
        [("user", "Synthetic prior question"), ("assistant", "Synthetic prior answer")],
        metadata={1: {"context_usage": {"target": target, "input_tokens": 17}}},
    )

    unknown = asyncio.run(
        assistant.context_status(
            request(
                "alice",
                {
                    "provider": "openai",
                    "session_id": sid,
                    "model": "unknown-synthetic-model",
                    "base_url": record["base_url"],
                },
            )
        )
    )
    assert unknown["context_length"] is None
    assert unknown["remaining_tokens"] is None
    assert unknown["window_source"] == "unknown"
    assert unknown["target"] == target
    assert unknown["last_request"] == {"target": target, "input_tokens": 17}

    known_record = assistant.read_provider("alice", "openai")
    save("alice", "openai", "gpt-4o", "synthetic-key")
    known_record = assistant.read_provider("alice", "openai")
    known = asyncio.run(
        assistant.context_status(
            request(
                "alice",
                {
                    "provider": "openai",
                    "session_id": sid,
                    "model": "gpt-4o",
                    "base_url": known_record["base_url"],
                },
            )
        )
    )
    assert known["context_length"] == 128000
    assert known["window_source"] == "model_table"
    assert known["target"] != target
    assert known["last_request"] is None

    save("bob", "openai", "gpt-4o", "other-synthetic-key")
    with pytest.raises(HTTPException) as foreign_history:
        asyncio.run(
            assistant.context_status(
                request(
                    "bob",
                    {
                        "provider": "openai",
                        "session_id": sid,
                        "model": "gpt-4o",
                        "base_url": known_record["base_url"],
                    },
                )
            )
        )
    assert foreign_history.value.status_code == 404


def test_manual_compaction_uses_selected_model_and_preserves_original_rows(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    sid = "manual-compact-synthetic"
    record = _session("alice", sid)
    transcript = [
        ("user", f"Synthetic user message {index}")
        if index % 2 == 0
        else ("assistant", f"Synthetic assistant response {index}")
        for index in range(10)
    ]
    _messages(sid, transcript)
    captured = []

    async def fake_stream(url, model, messages, **kwargs):
        captured.append((url, model, messages, kwargs))
        yield "data: " + json.dumps({"delta": "Synthetic summary. " + conversation_context.END_MARKER}) + "\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("myai.engine.llm_core.stream_llm", fake_stream)
    request_body = {
        "provider": "openai",
        "model": "gpt-4o",
        "base_url": record["base_url"],
        "history_digest": conversation_context.history_digest(conversation_context.load_history("alice", sid)),
    }

    stale = dict(request_body, model="gpt-4o-mini")
    with pytest.raises(HTTPException) as stale_selection:
        asyncio.run(assistant.compact_session(sid, request("alice", stale)))
    assert stale_selection.value.status_code == 409
    assert captured == []

    result = asyncio.run(assistant.compact_session(sid, request("alice", request_body)))
    assert result["summarized_count"] == 4
    assert len(captured) == 1
    assert captured[0][0] == record["base_url"]
    assert captured[0][1] == "gpt-4o"
    after = assistant._history("alice", sid, include_metadata=True)
    assert [(row["role"], row["content"]) for row in after] == transcript
    checkpoint = after[3]["metadata"][conversation_context.CHECKPOINT]
    assert checkpoint["summary"] == "Synthetic summary."
    assert checkpoint["through_id"] == after[3]["id"]


@pytest.mark.parametrize("change", ["key", "removed", "other model"])
def test_manual_compaction_rechecks_the_connection_after_stream(monkeypatch, tmp_path, database, change):
    """A removed provider or a changed key ends it and nothing is kept; another chosen model changes nothing."""
    _isolate(monkeypatch, tmp_path)
    sid = "manual-compact-recheck-synthetic"
    record = _session("alice", sid)
    _messages(
        sid,
        [
            ("user", f"Synthetic user {i}") if i % 2 == 0 else ("assistant", f"Synthetic response {i}")
            for i in range(10)
        ],
    )
    sent = []

    async def fake_stream(url, model, messages, **kwargs):
        sent.append((url, model))
        if change == "key":
            assistant._save("alice", {"provider": "openai", "api_key": "rotated-key"}, checked_key=True)
        elif change == "removed":
            assistant.delete_provider("openai", request("alice"))
        else:
            assistant._save("alice", {"provider": "openai", "model": "gpt-4o-mini"})
        yield "data: " + json.dumps({"delta": "Synthetic summary. " + conversation_context.END_MARKER}) + "\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("myai.engine.llm_core.stream_llm", fake_stream)
    body = {"provider": "openai", "model": "gpt-4o", "base_url": record["base_url"]}

    def checkpoints():
        rows = assistant._history("alice", sid, include_metadata=True)
        return sum(conversation_context.CHECKPOINT in row.get("metadata", {}) for row in rows)

    if change == "other model":
        asyncio.run(assistant.compact_session(sid, request("alice", body)))
        assert checkpoints() == 1
    else:
        with pytest.raises(HTTPException) as changed:
            asyncio.run(assistant.compact_session(sid, request("alice", body)))
        assert changed.value.status_code == 409 and checkpoints() == 0
    assert sent == [(record["base_url"], "gpt-4o")]


def test_disabling_chat_history_skips_checkpoint_and_recall_history(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    sid = "history-disabled-synthetic"
    record = _session("alice", sid)
    values = [("user", "Synthetic old user turn"), ("assistant", "Synthetic old assistant turn")]
    _messages(sid, values)
    history = conversation_context.load_history("alice", sid)
    history[1]["metadata"][conversation_context.CHECKPOINT] = {
        "version": 1,
        "summary": "Synthetic prior summary",
        "through_id": history[1]["id"],
        "prefix_hash": conversation_context._prefix_hash(history),
    }
    db = assistant.SessionLocal()
    try:
        row = db.query(ChatMessage).filter_by(id=history[1]["id"]).one()
        row.meta_data = json.dumps(history[1]["metadata"])
        db.commit()
    finally:
        db.close()

    recall_history = []

    def fake_recall(owner, message, **kwargs):
        recall_history.append(kwargs.get("history"))
        return [], []

    patch_assistant(monkeypatch, "_relevant_saved_context", fake_recall)
    captured = []

    async def fake_agent(url, model, messages, **kwargs):
        captured.append((url, model, messages, kwargs))
        yield 'data: {"delta":"Synthetic response"}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("myai.engine.agent_loop.stream_agent_loop", fake_agent)
    body = {
        "provider": "openai",
        "model": "gpt-4o",
        "base_url": record["base_url"],
        "session_id": sid,
        "message": "Synthetic new turn",
        "context": {"chat_history": False, "memories": True},
    }
    chunks = _collect(asyncio.run(assistant.chat(request("alice", body))))
    prompt = json.dumps(captured[0][2], ensure_ascii=False)
    assert recall_history == [[]]
    assert "Synthetic old user turn" not in prompt
    assert "Synthetic prior summary" not in prompt
    assert captured[0][3]["session_id"] == sid
    latest = assistant._history("alice", sid, include_metadata=True)[-1]
    assert "context_checkpoint_used" not in latest.get("metadata", {})
    assert any(event.get("delta") == "Synthetic response" for event in _events(chunks))


@pytest.mark.parametrize('read_enabled', [True, False])
def test_chat_retrieves_only_current_allowed_brain_entries(monkeypatch, tmp_path, database, read_enabled):
    memory_file = _isolate(monkeypatch, tmp_path)
    prefs_routes._save_for_user('alice', {'memory_enabled': read_enabled})
    sid = 'memory-replay-synthetic'
    record = _session('alice', sid)
    old_text, new_text = 'Synthetische Adresse in Altstadt', 'Synthetische Adresse in Neustadt'
    memory_file.write_text(
        json.dumps(
            [
                {'id': 'old', 'owner': 'alice', 'text': old_text, 'superseded_by': 'new'},
                {'id': 'new', 'owner': 'alice', 'text': new_text},
            ]
        ),
        encoding='utf-8',
    )
    event = {'tool': 'manage_memory', 'command': 'search\nAdresse', 'output': old_text, 'exit_code': 0}
    _messages(
        sid, [('user', 'Frühere Frage'), ('assistant', 'Frühere Antwort')], metadata={1: {'tool_events': [event]}}
    )
    sent = []

    async def fake_agent(url, model, messages, **kwargs):
        sent.extend(messages)
        yield 'data: {"delta":"Synthetic response"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', fake_agent)
    body = {
        'provider': 'openai',
        'model': 'gpt-4o',
        'base_url': record['base_url'],
        'session_id': sid,
        'message': 'Wie lautet die Adresse?',
        'context': {'chat_history': True, 'memories': read_enabled},
    }
    _collect(asyncio.run(assistant.chat(request('alice', body))))
    prompt = json.dumps(sent, ensure_ascii=False)
    assert 'Frühere Antwort' in prompt
    assert old_text not in prompt
    assert (new_text in prompt) == read_enabled
    assert assistant._history('alice', sid, include_metadata=True)[1]['metadata']['tool_events'] == [event]


def test_auto_compaction_revoked_memory_rights_leaves_the_memories_out(monkeypatch, tmp_path, database):
    memory_file = _isolate(monkeypatch, tmp_path)
    prefs_routes._save_for_user(
        "alice", {"memory_enabled": True, "myai_context_auto_compact": True, "myai_context_compact_at": 0.5}
    )
    memory_file.write_text(
        json.dumps([{'id': 'mine', 'owner': 'alice', 'text': 'Synthetic private memory'}]), encoding='utf-8'
    )
    sid = "auto-compact-revoked-synthetic"
    record = _session("alice", sid)
    _messages(
        sid,
        [
            ("user", f"Synthetic old question {i}" + " Synthetic history text." * 130)
            if i % 2 == 0
            else ("assistant", f"Synthetic old answer {i}" + " Synthetic history text." * 130)
            for i in range(10)
        ],
    )
    started, release = threading.Event(), threading.Event()
    import myai.conversation_context as conversation

    async def fake_compact(
        owner,
        session_id,
        selected,
        *,
        expected_digest=None,
        validate_record=None,
        keep_recent=6,
        split_oversized=False,
        active_turn=(),
        require_reduction=False,
        request_budget=None,
    ):
        assert not active_turn and require_reduction and request_budget == 1000
        assert owner == "alice" and session_id == sid
        assert selected["model"] == "gpt-4o"
        started.set()
        if not await asyncio.to_thread(release.wait, 5):
            raise AssertionError("test did not release synthetic compaction")
        return {"through_id": f"{sid}-msg-003", "summarized_count": 4}

    monkeypatch.setattr(conversation, "compact", fake_compact)
    monkeypatch.setattr(
        "myai.context_usage.snapshot",
        lambda *args, **kwargs: {
            "input_tokens": 4000,
            "input_budget": 1000,
            "hard_budget_source": "auto_hard_max",
            "hard_budget": 32000,
            "context_length": 128000,
            "blocking": False,
        },
    )
    monkeypatch.setattr(ai_interaction, "_memory_manager", _memory_manager(tmp_path, "auto-memory"))
    main_calls = []

    async def main(candidates, messages, **kwargs):
        main_calls.append(json.dumps(messages, ensure_ascii=False))
        yield 'data: {"delta":"Synthetic response"}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("myai.engine.agent_loop.stream_llm_with_fallback", main)
    body = {
        "provider": "openai",
        "model": "gpt-4o",
        "base_url": record["base_url"],
        "session_id": sid,
        "message": "Synthetic current question",
        "context": {"chat_history": True, "memories": True},
    }
    response = asyncio.run(assistant.chat(request("alice", body)))

    async def collect_while_revoking():
        task = asyncio.create_task(_collect_async(response))
        if not await asyncio.to_thread(started.wait, 5):
            release.set()
            await task
            pytest.fail("automatic compaction did not start")
        prefs_routes._save_for_user(
            "alice", {"memory_enabled": False, "myai_context_auto_compact": True, "myai_context_compact_at": 0.5}
        )
        release.set()
        return await task

    try:
        chunks = asyncio.run(collect_while_revoking())
    finally:
        release.set()
    events = _events(chunks)
    assert not [event for event in events if event.get("error")]
    assert any(event.get("delta") == "Synthetic response" for event in events)
    assert len(main_calls) == 1
    assert "Synthetic private memory" not in main_calls[0] and "ausgeschaltet" in main_calls[0]


def test_repeated_automatic_compaction_carries_corrections_across_models(monkeypatch, tmp_path, database):
    from myai.engine import model_context, session_search

    _isolate(monkeypatch, tmp_path)
    sid = 'long-synthetic'
    first_model, next_model = 'synthetic-wide', 'synthetic-small'
    _session('alice', sid, model=first_model)
    windows = {first_model: 10500, next_model: 8300}
    monkeypatch.setattr(model_context, '_lookup_known', windows.get)
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    source = 'https://example.test/shipping'
    decision = 'Der Versand geht an Filiale Nord.'
    initial = [('user', decision + ' Archivcode RABE-17.'), ('assistant', 'Versandregel belegt durch ' + source)]
    for topic in range(9):
        detail = f'Abschnitt {topic} zum Transportplan. ' * 52
        initial.extend([('user', detail), ('assistant', detail)])
    _messages(sid, initial)
    correction = 'Korrektur: Der Versand geht an Filiale West. Der Termin am Freitag ist noch offen.'
    condensed = []
    requests = []

    async def summarize(url, model, messages, **kwargs):
        payload = json.loads(messages[1]['content'].splitlines()[-2])
        assert model_context.estimate_tokens(messages) + kwargs['max_tokens'] <= int(windows[model] * 0.70)
        condensed.append((model, payload))
        all_text = json.dumps(payload, ensure_ascii=False)
        if source in all_text:
            summary = f'Versandregel, Quelle {source}. '
            summary += correction if correction in all_text else decision
        else:
            summary = payload.get('previous_summary') or 'Weitere Hintergründe zum Transportplan.'
        yield 'data: ' + json.dumps({'delta': summary + ' ' + conversation_context.END_MARKER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def answer(candidates, messages, **kwargs):
        model = candidates[0][1]
        requests.append(model)
        summaries = [m['content'] for m in messages if m.get('metadata', {}).get('context_kind') == 'summary']
        assert len(summaries) == 1 and source in summaries[0]
        if model == first_model:
            assert decision in summaries[0] and correction in messages[-1]['content']
            reply = 'Die Korrektur ist erfasst. ' + 'Die Transportoption ist mit der Filiale abstimmbar. ' * 120
        else:
            assert correction in json.dumps(messages, ensure_ascii=False)
            if messages[-1]['role'] != 'tool':
                assert 'RABE-17' not in json.dumps(messages, ensure_ascii=False)
                schema = next(s['function'] for s in kwargs['tools'] if s['function']['name'] == 'search_chats')
                assert 'compacted' in schema['parameters']['properties']['scope']['enum']
                yield (
                    'data: '
                    + json.dumps(
                        {
                            'type': 'tool_calls',
                            'calls': [
                                {
                                    'id': 'archive',
                                    'name': 'search_chats',
                                    'arguments': json.dumps({'scope': 'compacted', 'query': 'Archivcode'}),
                                }
                            ],
                        }
                    )
                    + '\n\n'
                )
                yield 'data: [DONE]\n\n'
                return
            assert 'RABE-17' in messages[-1]['content']
            reply = f'Filiale West. Freitag ist offen. Archivcode RABE-17. Quelle: {source}'
        yield 'data: ' + json.dumps({'delta': reply}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', answer)

    def send(prompt):
        response = asyncio.run(
            assistant.chat(request('alice', {'session_id': sid, 'provider': 'openai', 'message': prompt}))
        )
        events = _events(_collect(response))
        assert not [e for e in events if e.get('error')], events
        assert any(e.get('type') == 'context_compaction' and e.get('state') == 'done' for e in events)
        for data in (e['data'] for e in events if e.get('type') == 'context_usage'):
            assert not data['blocking']
        return ''.join(e.get('delta', '') for e in events)

    send(correction)
    save('alice', 'openai', next_model, 'synthetic-key')
    assert send('Welche Filiale gilt, was ist offen und wie lautet der Archivcode?') == (
        f'Filiale West. Freitag ist offen. Archivcode RABE-17. Quelle: {source}'
    )
    assert requests == [first_model, next_model, next_model]
    assert {model for model, payload in condensed} == set(windows)
    assert any(
        model == next_model and source in (payload.get('previous_summary') or '') for model, payload in condensed
    )
    history = conversation_context.load_history('alice', sid)
    assert [(m['role'], m['content']) for m in history[: len(initial)]] == initial
    assert history[-4]['content'] == correction and len(history) == len(initial) + 4


async def _collect_async(response):
    return [chunk async for chunk in response.body_iterator]


@pytest.mark.parametrize('outcome', ['retry', 'reject_twice', 'history_off', 'partial', 'larger_summary'])
def test_provider_context_rejection_retries_only_with_a_smaller_authorized_request(
    outcome, monkeypatch, tmp_path, database
):
    _isolate(monkeypatch, tmp_path)
    sid = 'provider-context-limit'
    _session('alice', sid)
    old = [('user', 'Wir planen die Übergabe am Freitag. ' * 30), ('assistant', 'Die Bestätigung fehlt noch.')]
    _messages(sid, old)
    calls, summaries = [], []
    error = 'event: error\ndata: {"code":"context_length_exceeded","status":400}\n\n'
    current = 'Was muss ich für die Übergabe noch tun?'

    async def model(candidates, messages, **kwargs):
        calls.append(json.dumps(messages, ensure_ascii=False))
        assert messages[-1]['content'] == current
        if len(calls) == 1 or outcome == 'reject_twice':
            if outcome == 'partial':
                yield 'data: {"delta":"Bereits begonnen."}\n\n'
            yield error
            return
        assert 'Freitag: Bestätigung ausstehend.' in calls[-1]
        assert old[0][1].strip() not in calls[-1]
        yield 'data: {"delta":"Bestätigung einholen."}\n\n'
        yield 'data: [DONE]\n\n'

    async def summarize(url, model, messages, **kwargs):
        summaries.append(messages)
        assert current not in messages[-1]['content']
        summary = (
            'Überlange Zusammenfassung. ' * 100 if outcome == 'larger_summary' else 'Freitag: Bestätigung ausstehend.'
        )
        yield 'data: ' + json.dumps({'delta': summary + ' ' + conversation_context.END_MARKER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    monkeypatch.setattr('myai.engine.llm_core.stream_llm', summarize)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'session_id': sid,
                    'message': current,
                    'context': {'chat_history': outcome != 'history_off'},
                },
            )
        )
    )
    events = _events(_collect(response))
    assert len(calls) == (2 if outcome in ['retry', 'reject_twice'] else 1)
    assert len(summaries) == (0 if outcome in ['history_off', 'partial'] else 1)
    assert any(e.get('error') for e in events) == (outcome != 'retry')
    if outcome == 'retry':
        assert [e['data']['round'] for e in events if e.get('type') == 'context_usage'] == [1, 1]
        assert [e.get('delta') for e in events if 'delta' in e] == ['Bestätigung einholen.']
    after = conversation_context.load_history('alice', sid)
    assert [(m['role'], m['content']) for m in after[:2]] == old
    if outcome == 'larger_summary':
        assert conversation_context.CHECKPOINT not in after[1]['metadata']


@pytest.mark.parametrize("blocking", [False, True])
def test_failed_automatic_summary_keeps_the_question_while_history_fits(monkeypatch, tmp_path, database, blocking):
    from fastapi import HTTPException

    _isolate(monkeypatch, tmp_path)
    prefs_routes._save_for_user("alice", {"myai_context_auto_compact": True})
    sid = "summary-fails-synthetic"
    record = _session("alice", sid)
    _messages(
        sid,
        [
            ("user", f"Synthetic old question {i}" + " Synthetic history text." * 130)
            if i % 2 == 0
            else ("assistant", f"Synthetic old answer {i}" + " Synthetic history text." * 130)
            for i in range(10)
        ],
    )
    import myai.conversation_context as conversation

    async def failing_compact(*args, **kwargs):
        raise HTTPException(502, "Zusammenfassung unvollständig; Gespräch bleibt unverändert")

    monkeypatch.setattr(conversation, "compact", failing_compact)
    monkeypatch.setattr(
        "myai.context_usage.snapshot",
        lambda *args, **kwargs: {
            "input_tokens": 9000,
            "input_budget": 1000,
            "hard_budget_source": "auto_hard_max",
            "hard_budget": 32000,
            "context_length": None,
            "blocking": blocking,
        },
    )
    seen = []

    async def answer(candidates, messages, **kwargs):
        seen.append(messages)
        yield "data: " + json.dumps({"delta": "Keine offenen Aufgaben."}) + "\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("myai.engine.agent_loop.stream_llm_with_fallback", answer)
    body = {
        "provider": "openai",
        "model": "gpt-4o",
        "base_url": record["base_url"],
        "session_id": sid,
        "message": "Was steht auf meiner Aufgabenliste?",
        "context": {"chat_history": True},
    }
    events = _events(_collect(asyncio.run(assistant.chat(request("alice", body)))))
    if blocking:
        assert any("Zusammenfassung unvollständig" in e.get("error", "") for e in events) and not seen
        return
    assert not [e for e in events if e.get("error")], events
    assert {"type": "context_compaction", "state": "skipped", "reason": "summary_unavailable"} in events
    assert "Synthetic old answer 9" in json.dumps(seen[0], ensure_ascii=False)
    assert "".join(e.get("delta", "") for e in events) == "Keine offenen Aufgaben."
