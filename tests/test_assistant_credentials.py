import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
# One synthetic store per test process: about a hundred test files import this module, and with one
# fixed folder all pytest workers wrote to the same SQLite file („database is locked“, rows of one
# worker gone in another). On Windows the temporary folder also keeps SQLite on the local disk.
import atexit
import logging
from tempfile import TemporaryDirectory

_test_store = TemporaryDirectory(prefix="myai-assistant-tests-")
DATA = Path(_test_store.name)
os.chmod(DATA, 0o700)
os.environ["ODYSSEUS_DATA_DIR"] = str(DATA)
os.environ["DATABASE_URL"] = f"sqlite:///{DATA / 'test.sqlite'}"
from myai.app.brain_database import open_database

open_database()  # P05: importing opens no database; the synthetic store opens here, as at a start
import myai.assistant as assistant
from assistant_patch import patch_assistant
from myai.assistant import providers, read_provider, save_provider
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from myai.base.database import (
    AgentWork,
    AgentWorkInput,
    AgentWorkRun,
    ChatDeletedMessage,
    ChatMessage,
    ChatMessageVersion,
    Integration,
    ModelEndpoint,
    PendingExternalAction,
    Session,
    TrashEntry,
    install_history_tracking,
)
import myai.base.secret_storage as secret_storage
import asyncio

from myai.base.database import engine as _import_engine


@atexit.register
def _close_test_store():
    # Research tests can import the search logger after this fixture is
    # loaded. Windows needs its handle closed before deleting the store.
    logger = logging.getLogger("search_engine_error")
    for handler in logger.handlers[:]:
        if isinstance(handler, logging.FileHandler) and Path(handler.baseFilename).is_relative_to(DATA):
            logger.removeHandler(handler)
            handler.close()
    _import_engine.dispose()
    _test_store.cleanup()


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"))
    for table in (
        ModelEndpoint.__table__,
        Session.__table__,
        ChatMessage.__table__,
        ChatMessageVersion.__table__,
        ChatDeletedMessage.__table__,
        AgentWork.__table__,
        AgentWorkInput.__table__,
        AgentWorkRun.__table__,
        PendingExternalAction.__table__,
        Integration.__table__,  # every chat turn looks for connected services
        TrashEntry.__table__,
    ):
        table.create(engine)
    install_history_tracking(engine)
    patch_assistant(monkeypatch, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(secret_storage, "_fernet", None)
    yield engine
    engine.dispose()


def request(owner, body=None):
    async def get_json():
        return body

    return SimpleNamespace(state=SimpleNamespace(current_user=owner), json=get_json)


def save(owner, provider, model, key):
    return asyncio.run(save_provider(request(owner, {"provider": provider, "model": model, "api_key": key})))


def test_credentials_are_encrypted_and_owned(monkeypatch, tmp_path, database):
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", str(tmp_path))
    key = "synthetic-key-12345"
    assert key not in json.dumps(save("alice", "anthropic", "example-model", key))
    assert key not in json.dumps(providers(request("alice")))
    assert {k: read_provider("alice", "anthropic")[k] for k in ("model", "key")} == {
        "model": "example-model",
        "key": key,
    }
    assert read_provider("bob", "anthropic") is None
    with database.connect() as connection:
        raw = connection.execute(text("select api_key from model_endpoints")).scalar_one()
    assert raw.startswith("enc:")
    assert key not in raw
    if os.name == 'posix':
        assert (tmp_path / ".app_key").stat().st_mode & 0o077 == 0


def test_saving_does_not_use_network(monkeypatch, tmp_path):
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", str(tmp_path))

    def blocked(*args, **kwargs):
        raise AssertionError("unexpected network access")

    with asyncio.Runner() as runner, monkeypatch.context() as patch:
        patch.setattr("socket.socket.connect", blocked)
        runner.run(save_provider(request('alice', {'provider': 'openai', 'model': 'example', 'api_key': 'synthetic'})))


def test_unsupported_provider_is_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", str(tmp_path))
    with pytest.raises(Exception) as exc:
        save("alice", "other", "example", "synthetic")
    assert getattr(exc.value, "status_code", None) == 422


def test_approved_conversation_and_failed_partial(monkeypatch):
    import myai.engine.agent_loop as loop

    sent = []

    async def fake_stream(url, model, messages, **kwargs):
        sent.append((url, model, messages, kwargs))
        yield 'data: {"delta":"Antwort"}\n\n'
        if len(sent) == 1:
            yield 'data: [DONE]\n\n'
        else:
            yield 'event: error\ndata: {"error":"failure"}\n\n'

    monkeypatch.setattr(loop, "stream_agent_loop", fake_stream)
    save("alice", "anthropic", "model-1", "synthetic")
    first = asyncio.run(assistant.prepare(request("alice", {"provider": "anthropic", "message": "Hallo"})))
    assert first["messages"][-1]["content"] == "Hallo"
    response = asyncio.run(assistant.execute(request("alice", {"preview_id": first["preview_id"], "approved": True})))

    async def collect(response):
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(collect(response))
    sid = next(json.loads(x[6:])["session_id"] for x in chunks if "session_id" in x)
    assert assistant._history("alice", sid) == [
        {"role": "user", "content": "Hallo"},
        {"role": "assistant", "content": "Antwort"},
    ]
    with pytest.raises(Exception):
        asyncio.run(assistant.execute(request("alice", {"preview_id": first["preview_id"], "approved": True})))
    second = asyncio.run(
        assistant.prepare(request("alice", {"provider": "anthropic", "message": "Weiter", "session_id": sid}))
    )
    assert len(second["messages"]) == 3
    response = asyncio.run(assistant.execute(request("alice", {"preview_id": second["preview_id"], "approved": True})))
    chunks = asyncio.run(collect(response))
    assert any('error' in x for x in chunks)
    history = assistant._history("alice", sid)
    assert len(history) == 4
    assert history[-1]['content'].startswith('Antwort')
    assert 'kann unvollständig sein' in history[-1]['content']
    with assistant.SessionLocal() as db:
        saved = (
            db.query(ChatMessage)
            .filter(
                ChatMessage.session_id == sid,
                ChatMessage.role == 'assistant',
                ChatMessage.content.contains('Antwort abgebrochen'),
            )
            .one()
        )
        assert json.loads(saved.meta_data)['stopped'] is True
    with pytest.raises(Exception):
        assistant._history("bob", sid)


@pytest.mark.parametrize(
    'ending,detail',
    [
        ('limit', 'Ausgabelimit'),
        ('exception', 'Modellanfrage wurde vorzeitig beendet'),
        ('eof', 'Modellverbindung endete vor dem Abschluss'),
    ],
)
def test_partial_reply_of_new_chat_and_reason_are_saved(monkeypatch, ending, detail):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')

    async def model(*args, **kwargs):
        yield 'data: {"delta":"Erster Satz mit [DONE] im Text."}\n\n'
        if ending == 'limit':
            yield 'event: error\ndata: {"code":"incomplete_output","finish_reason":"length","raw":"internal provider text"}\n\n'
        elif ending == 'exception':
            raise RuntimeError('internal provider text')

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Erklär es mir.'}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    first, last = assistant._history('alice', sid, include_metadata=True)
    assert first['content'] == 'Erklär es mir.'
    assert last['content'].startswith('Erster Satz mit [DONE] im Text.\n\nAntwort abgebrochen;')
    assert detail in last['content']
    assert last['metadata']['stopped'] is True
    assert 'internal provider text' not in json.dumps([events, last])


def test_round_deadline_keeps_partial_chat_and_discards_late_frames(monkeypatch):
    import myai.engine.agent_loop as loop
    from time import time

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')
    now = 0
    monkeypatch.setattr(loop, 'time', SimpleNamespace(time=time, monotonic=lambda: now))

    async def model(*args, **kwargs):
        nonlocal now
        yield 'data: {"delta":"Sichtbarer Anfang."}\n\n'
        now += 3600
        yield 'data: {"delta":"Zu spät."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Erkläre den fiktiven Test.'})
        )
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    saved = assistant.session_history(sid, request('alice'))['messages'][-1]
    assert 'Sichtbarer Anfang.' in saved['content'] and 'Zu spät.' not in saved['content']
    assert 'Zeitlimit' in saved['content'] and saved['metadata']['stopped'] is True
    assert any('Zeitlimit' in event.get('error', '') for event in events)


@pytest.mark.parametrize(
    'ending', ['continued', 'repeats', 'truncated_tool', 'blocked', 'tool_in_continuation', 'revoked', 'second_limit']
)
def test_chat_continues_only_text_after_output_limit(monkeypatch, ending):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')
    calls = []
    prefix = 'Die vollständige Quelle für die Planung ist [hier](https://example.test/fach'
    suffix = 'artikel).\n\nDer letzte Abschnitt ist fertig.'
    limit = {'code': 'incomplete_output', 'finish_reason': 'length'}

    async def model(candidates, messages, **kwargs):
        calls.append(candidates[0][:2])
        if len(calls) == 1:
            yield 'data: ' + json.dumps({'delta': prefix}) + '\n\n'
            first_error = {
                'truncated_tool': {**limit, 'tool_started': True},
                'blocked': {**limit, 'finish_reason': 'content_filter'},
            }.get(ending, limit)
            yield 'event: error\ndata: ' + json.dumps(first_error) + '\n\n'
            return
        assert kwargs['tools'] is None
        assert messages[-2] == {'role': 'assistant', 'content': prefix}
        assert 'Finish any cut-off Markdown link' in messages[-1]['content']
        if ending == 'revoked':
            with assistant.SessionLocal.begin() as db:
                db.query(ModelEndpoint).delete()
        if ending == 'tool_in_continuation':
            yield 'data: {"type":"tool_calls","calls":[{"name":"manage_todos","arguments":"{}"}]}\n\n'
        repeated_start = prefix if ending == 'repeats' else prefix[-45:] + suffix
        yield 'data: ' + json.dumps({'delta': repeated_start}) + '\n\n'
        if ending == 'second_limit':
            yield 'event: error\ndata: ' + json.dumps(limit) + '\n\n'
            return
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Schreibe einen Testbericht.'})
        )
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    history = assistant.session_history(sid, request('alice'))['messages']
    assert len(history) == 2
    assert history[0]['content'] == 'Schreibe einen Testbericht.'
    assert not any(e.get('type') == 'tool_start' for e in events)
    assert len(calls) == (1 if ending in {'blocked', 'truncated_tool'} else 2)
    assert len(set(calls)) == 1
    deltas = ''.join(e.get('delta', '') for e in events)
    if ending == 'continued':
        assert deltas == history[-1]['content'] == prefix + suffix
        assert not any(e.get('error') for e in events)
        assert not history[-1].get('metadata', {}).get('stopped')
    else:
        assert deltas == prefix and history[-1]['content'].startswith(prefix + '\n\nAntwort abgebrochen')
        assert history[-1]['metadata']['stopped'] is True
        assert any(e.get('error') for e in events)


def test_closing_stream_keeps_partial_reply_without_changing_a_completed_reply(monkeypatch):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')

    async def model(*args, **kwargs):
        yield 'data: {"delta":"Sichtbarer Text."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def close_at(stop_after):
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Erklär es mir.'}))
        stream = response.body_iterator
        started = None
        async for chunk in stream:
            if not chunk.startswith('data: {'):
                continue
            event = json.loads(chunk[6:])
            if event.get('type') == 'run_started':
                started = event
            if event.get(stop_after):
                await stream.aclose()
                return started
        pytest.fail(f'event missing: {stop_after}')

    stopped_run = asyncio.run(close_at('delta'))
    done_run = asyncio.run(close_at('session_id'))
    user, stopped = assistant._history('alice', stopped_run['run_id'], include_metadata=True)
    done = assistant._history('alice', done_run['run_id'], include_metadata=True)[-1]
    assert user['id'] == stopped_run['user_message_id']
    assert stopped['metadata']['stopped'] is True and 'Die Verbindung zum Chat wurde unterbrochen' in stopped['content']
    assert done['content'] == 'Sichtbarer Text.' and not done.get('metadata', {}).get('stopped')


def test_changed_key_invalidates_preview():
    save("alice", "anthropic", "model-1", "synthetic")
    preview = asyncio.run(assistant.prepare(request("alice", {"provider": "anthropic", "message": "Hallo"})))
    # A key change the provider accepted (only checked keys replace a saved one).
    assistant._save("alice", {"provider": "anthropic", "model": "model-1", "api_key": "different"}, checked_key=True)
    with pytest.raises(Exception) as exc:
        asyncio.run(assistant.execute(request("alice", {"preview_id": preview["preview_id"], "approved": True})))
    assert getattr(exc.value, "status_code", None) == 409


def test_stream_cleanup_after_error(monkeypatch):
    from contextlib import contextmanager, aclosing
    import myai.engine.llm_core as llm_core
    import myai.app.network as network
    from myai.assistant_context import approved_model, transport_client

    state = {"network": False, "inner_closed": False}

    @contextmanager
    def fake_network(url):
        state["network"] = True
        try:
            yield
        finally:
            state["network"] = False

    async def inner(*args, **kwargs):
        try:
            yield 'event: error\ndata: {"status": 401}\n\n'
        finally:
            state["inner_closed"] = True

    monkeypatch.setattr(network, "network_access", fake_network)
    monkeypatch.setattr(llm_core, "_stream_llm_inner", inner)

    async def run():
        token = approved_model.set(("https://api.anthropic.com", "test"))
        try:
            async with aclosing(llm_core.stream_llm("https://api.anthropic.com", "test", [])) as stream:
                async for _ in stream:
                    break
            assert not state["network"]
            assert state["inner_closed"]
            assert transport_client.get() is None
        finally:
            approved_model.reset(token)

    asyncio.run(run())


def test_original_catalog_is_public_and_storage_is_owner_scoped():
    profile = assistant.load_product_profile()["model_providers"]
    listed = providers(request("alice"))["providers"]
    assert {p["id"] for p in profile} <= {p["provider"] for p in listed}
    for entry in profile:
        save("alice", entry["id"], "sample-model", "fake-key")
        assert read_provider("alice", entry["id"])["base_url"] == entry["base_url"]
        assert read_provider("bob", entry["id"]) is None
    assert "fake-key" not in json.dumps(providers(request("alice")))


def test_custom_endpoint_is_bound_to_approval_and_key_does_not_follow_url():
    asyncio.run(
        save_provider(
            request(
                "alice",
                {"provider": "custom", "model": "m", "api_key": "fake-key", "base_url": "https://first.invalid/v1"},
            )
        )
    )
    prepared = asyncio.run(assistant.prepare(request("alice", {"provider": "custom", "message": "Synthetic"})))
    assert prepared["origin"] == "https://first.invalid/v1"
    asyncio.run(
        save_provider(request("alice", {"provider": "custom", "model": "m", "base_url": "https://second.invalid/v1"}))
    )
    assert read_provider("alice", "custom")["key"] == ""
    with pytest.raises(Exception) as exc:
        asyncio.run(assistant.execute(request("alice", {"preview_id": prepared["preview_id"], "approved": True})))
    assert exc.value.status_code == 409
    with pytest.raises(Exception):
        asyncio.run(
            save_provider(
                request("alice", {"provider": "custom", "model": "m", "base_url": "http://remote.invalid/v1"})
            )
        )
    asyncio.run(
        save_provider(request("alice", {"provider": "local", "model": "m", "base_url": "http://127.0.0.1:12345/v1"}))
    )
    assert read_provider("alice", "local")["key"] == ""


def test_explicit_model_discovery_sends_only_credentials(monkeypatch):
    import httpx
    from contextlib import contextmanager
    import myai.app.network as network

    requests = []

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        requests.append(req)
        return httpx.Response(200, json={"data": [{"id": "fake-model"}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(network, "network_access", fake_network)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    with pytest.raises(Exception):
        asyncio.run(assistant.list_provider_models(request("alice", {"provider": "deepseek", "api_key": "fake-key"})))
    assert not requests
    result = asyncio.run(
        assistant.list_provider_models(
            request("alice", {"provider": "deepseek", "api_key": "fake-key", "approved": True})
        )
    )
    assert result["models"] == ["fake-model"]
    assert len(requests) == 1 and requests[0].method == "GET"
    assert requests[0].url == "https://api.deepseek.com/v1/models"
    assert requests[0].content == b""
    assert requests[0].headers["authorization"] == "Bearer fake-key"
    assert "fake-key" not in json.dumps(result)
    # Neutral: alphabetical by name, no provider first.
    labels = [item["label"] for item in providers(request("alice"))["providers"]]
    assert labels == sorted(labels, key=str.casefold) and labels[0] == "Anthropic"
    asyncio.run(save_provider(request("alice", {"provider": "deepseek", "model": "fake-model"})))
    assert read_provider("alice", "deepseek")["key"] == "fake-key"


def test_all_original_presets_use_existing_stream_transport(monkeypatch):
    import httpx
    from contextlib import contextmanager
    import myai.app.network as network
    import myai.engine.llm_core as llm_core
    from myai.assistant_context import approved_model

    sent = []

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        sent.append(req)
        if req.url.host == "api.anthropic.com":
            body = (
                'event: content_block_start\ndata: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}\n\n'
                'event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"synthetic-answer"}}\n\n'
                'event: message_stop\ndata: {"type":"message_stop"}\n\n'
            )
        elif req.url.host == "ollama.com":
            body = '{"message":{"role":"assistant","content":"synthetic-answer"},"done":true}\n'
        else:
            body = (
                'data: {"choices":[{"delta":{"content":"synthetic-answer"},"finish_reason":null}]}\n\ndata: [DONE]\n\n'
            )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(network, "network_access", fake_network)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs)
    )

    async def run(entry):
        base = entry["base_url"]
        token = approved_model.set((base, "synthetic-model"))
        from myai.context_usage import window_override

        window_token = window_override.set(
            {'provider': entry['id'], 'base_url': base, 'model': 'synthetic-model', 'context_window': 8192}
        )
        try:
            chunks = [
                x
                async for x in llm_core.stream_llm(
                    base,
                    "synthetic-model",
                    [{"role": "user", "content": "synthetic-message"}],
                    headers={"x-api-key": "fake-key"}
                    if entry["id"] == "anthropic"
                    else {"Authorization": "Bearer fake-key"},
                )
            ]
            assert "synthetic-answer" in "".join(chunks)
        finally:
            window_override.reset(window_token)
            approved_model.reset(token)

    presets = [
        entry for entry in assistant._PROVIDER_SPECS.values() if entry.get("base_url", "").startswith("https://")
    ]
    for entry in presets:
        asyncio.run(run(entry))
    assert len(sent) == len(presets)
    for req in sent:
        assert req.method == "POST"
        assert json.loads(req.content)["messages"][-1]["content"] == "synthetic-message"


def test_original_advanced_presets_are_present_without_subscription_logins():
    listed = {entry["id"]: entry for entry in providers(request("alice"))["providers"]}
    expected = {
        'ollama',
        'fireworks',
        'grok',
        'zhipu',
        'opencode',
        'opencode-opencode-go',
        'zhipu-z-ai-coding-plan',
        'nvidia',
        'venice',
        'kimi-code',
    }
    from myai.product_profile import load_product_profile

    advanced = {item['id']: item for item in load_product_profile()['advanced_model_providers']}
    assert set(advanced) == expected
    for provider in expected:
        assert listed[provider]['available'] is True
        assert listed[provider]['base_url'] == advanced[provider]['base_url']
    # Only the listed providers with API keys exist; any other id is refused.
    assert 'unbekannt' not in listed
    with pytest.raises(Exception) as exc:
        asyncio.run(save_provider(request("alice", {"provider": 'unbekannt', "api_key": "fake", "model": "m"})))
    assert exc.value.status_code == 422


def test_provider_model_list_uses_correct_native_url_and_auth(monkeypatch):
    import httpx
    from contextlib import contextmanager
    import myai.app.network as network

    seen = []

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        seen.append(req)
        if req.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(200, json={"models": [{"name": "models/fake-gemini"}]})
        if req.url.host == "ollama.com":
            return httpx.Response(200, json={"models": [{"name": "fake-ollama"}]})
        return httpx.Response(200, json={"data": [{"id": "fake-model"}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(network, "network_access", fake_network)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    for provider in ("anthropic", "gemini", "ollama"):
        data = asyncio.run(
            assistant.list_provider_models(
                request("alice", {"provider": provider, "api_key": "fake-key", "approved": True})
            )
        )
        assert data["models"] and "fake-key" not in json.dumps(data)
    assert str(seen[0].url) == "https://api.anthropic.com/v1/models"
    assert seen[0].headers["x-api-key"] == "fake-key"
    assert str(seen[1].url) == "https://generativelanguage.googleapis.com/v1beta/models"
    assert seen[1].headers["x-goog-api-key"] == "fake-key"
    assert str(seen[2].url) == "https://ollama.com/api/tags"
    assert all(req.content == b"" for req in seen)


def test_legacy_openai_endpoint_migrates_without_losing_owner_key(database):
    db = assistant.SessionLocal()
    db.add(
        ModelEndpoint(
            id=assistant._endpoint_id('alice', 'openai'),
            owner='alice',
            name='OpenAI',
            base_url='https://api.openai.com',
            api_key='legacy-synthetic',
            pinned_models='["example"]',
        )
    )
    db.commit()
    db.close()
    record = read_provider('alice', 'openai')
    assert record['base_url'] == 'https://api.openai.com/v1'
    assert record['key'] == 'legacy-synthetic'
    asyncio.run(save_provider(request('alice', {'provider': 'openai', 'model': 'new-example'})))
    assert read_provider('alice', 'openai')['key'] == 'legacy-synthetic'
    assert read_provider('bob', 'openai') is None


def test_model_list_path_builder_under_real_audit_guard(tmp_path):
    import subprocess
    from myai.app.configuration import local_environment

    code = '''
import asyncio, os, sys
from contextlib import nullcontext
from types import SimpleNamespace
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from myai.base.database import ModelEndpoint
import myai.assistant as assistant
import myai.base.secret_storage as secret_storage
import myai.app.network as network
from myai.app.guard import install_demo_guard
import httpx
from pathlib import Path
path = Path(os.environ['ASSISTANT_TEST_DIR'])
engine = create_engine('sqlite:///' + str(path / 'audit.db'))
ModelEndpoint.__table__.create(engine)
import myai.assistant_providers as assistant_providers
assistant.SessionLocal = assistant_providers.SessionLocal = sessionmaker(bind=engine)
secret_storage._KEY_PATH = path / '.app_key'
secret_storage._fernet = None
network.network_access = lambda url: nullcontext()
seen = []
def fake_transport(req):
    seen.append(str(req.url))
    return httpx.Response(200, json={'models': [{'name': 'synthetic'}]})
original = httpx.AsyncClient
httpx.AsyncClient = lambda **kwargs: original(transport=httpx.MockTransport(fake_transport), **kwargs)
async def body():
    return {'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'approved': True}
request = SimpleNamespace(state=SimpleNamespace(current_user='alice'), json=body)
async def check():
    install_demo_guard(allow_model_network=True, data_dir=path)
    return await assistant.list_provider_models(request)
result = asyncio.run(check())
assert result['models'] == ['synthetic']
assert seen == ['http://127.0.0.1:11434/api/tags']
print('audit-safe')
'''
    profile = tmp_path / 'audit-profile'
    env = local_environment(profile, 19879)
    env['ASSISTANT_TEST_DIR'] = str(profile)
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'audit-safe'


def test_agent_chat_uses_todo_tool_and_persists_receipts(monkeypatch, database):
    import copy
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import Note

    Note.__table__.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    sent = []

    async def fake_model(candidates, messages, **kwargs):
        sent.append((copy.deepcopy(messages), kwargs.get('tools')))
        if len(sent) == 1:
            call = {
                'id': 'test-call',
                'name': 'manage_todos',
                'arguments': json.dumps({'action': 'add', 'title': 'Synthetic task', 'board_status': 'todo'}),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Erledigt."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    response = asyncio.run(assistant.chat(request('alice', {'provider': 'openai', 'message': 'Lege eine Aufgabe an'})))

    async def collect():
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(collect())
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    assert not [event for event in events if event.get('error')], events
    assert any(event.get('type') == 'tool_output' for event in events), events
    visible = ''.join(event.get('delta', '') for event in events)
    assert 'Erledigt.' in visible and 'Note created' not in visible and 'View note' not in visible
    assert len(sent) >= 2
    assert {schema['function']['name'] for schema in sent[0][1]} == {
        'manage_todos',
        'manage_calendar',
        'manage_memory',
        'manage_documents',
        'search_chats',
        'start_work',
        'manage_schedules',
        'manage_contacts',
        'suggest_theme',
        'make_file',
        'search_photos',
        'ask_user',
    }
    assert 'manage_notes' not in json.dumps(sent[0])
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    messages = assistant._history('alice', sid, include_metadata=True)
    assert messages[-1]['metadata']['tool_events'][0]['tool'] == 'manage_todos'
    db = assistant.SessionLocal()
    try:
        note = db.query(Note).filter_by(owner='alice', title='Synthetic task').one()
        assert note.board_status == 'todo'
        assert db.query(Note).filter_by(owner='bob').count() == 0
    finally:
        db.close()


def test_direct_chat_no_ambient_notes_and_write_survives_model_error(monkeypatch, database):
    import copy
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import Note

    Note.__table__.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(Note(id='bob-private', owner='bob', title='Bob Secret', content='Bob Private Data', note_type='note'))
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    snapshots = []

    async def fake_model(candidates, messages, **kwargs):
        snapshots.append(copy.deepcopy(messages))
        if len(snapshots) == 1:
            call = {
                'id': 'x',
                'name': 'manage_todos',
                'arguments': json.dumps({'action': 'add', 'title': 'Alice Task', 'board_status': 'todo'}),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'event: error\ndata: {"status":503,"error":"synthetic"}\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    response = asyncio.run(
        assistant.chat(request('alice', {'provider': 'openai', 'message': 'Erstelle meine Aufgabe'}))
    )

    async def collect():
        return [part async for part in response.body_iterator]

    chunks = asyncio.run(collect())
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    assert any(event.get('type') == 'tool_output' and event.get('exit_code') == 0 for event in events), events
    assert any(event.get('error') for event in events), events
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    history = assistant._history('alice', sid, include_metadata=True)
    assert history[-1]['metadata']['tool_events'][0]['exit_code'] == 0
    assert 'Bob Private Data' not in json.dumps(snapshots)
    db = assistant.SessionLocal()
    try:
        assert db.query(Note).filter_by(owner='alice', title='Alice Task', board_status='todo').count() == 1
        assert db.query(Note).filter_by(owner='bob', title='Bob Secret').count() == 1
    finally:
        db.close()
    with pytest.raises(Exception):
        assistant._history('bob', sid)


def test_notes_tool_owner_scope_and_task_status(monkeypatch, database):
    import myai.base.database as core_database
    from myai.base.database import Note
    from myai.engine.tools.notes import do_manage_notes

    Note.__table__.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add_all(
        [
            Note(
                id='alice-note', owner='alice', title='Alice', content='A' * 250, note_type='note', board_status='todo'
            ),
            Note(id='bob-note', owner='bob', title='Bob', content='secret', note_type='note', board_status='todo'),
        ]
    )
    db.commit()
    db.close()

    async def tool(owner, **kwargs):
        return await do_manage_notes(json.dumps(kwargs), owner=owner)

    listing = asyncio.run(tool('alice', action='list', open_only=True))
    assert 'Alice' in str(listing) and 'Bob' not in str(listing)
    assert 'Alice' in asyncio.run(tool('alice', action='list', note_type='todo'))['results']
    assert 'results' not in asyncio.run(tool('alice', action='list', note_type='note'))
    task = asyncio.run(tool('alice', action='add', title='Neues To-do', note_type='todo'))
    assert task['note_kind'] == 'todo'
    with assistant.SessionLocal() as session:
        item = session.get(Note, task['note_id'])
        assert (item.note_type, item.board_status) == ('todo', 'todo')
    view = asyncio.run(tool('alice', action='view', id='alice-note'))
    assert 'A' * 250 in str(view)
    denied = asyncio.run(tool('alice', action='update', id='bob-note', title='Stolen'))
    assert denied['exit_code'] != 0
    with assistant.SessionLocal.begin() as db:
        db.add(Note(id='written', owner='alice', title='Alter Text', note_type='note', board_status='notes'))
    assert 'Alter Text' not in asyncio.run(do_manage_notes('{"action":"list"}', 'alice', tasks_only=True))['results']
    for args in (
        {'action': 'add', 'title': 'Textnotiz', 'note_type': 'note'},
        {'action': 'add', 'title': 'Text ohne Aufgabentyp'},
        {'action': 'update', 'id': 'alice-note', 'board_status': 'notes'},
        {'action': 'delete', 'id': 'written'},
    ):
        assert asyncio.run(do_manage_notes(json.dumps(args), 'alice', tasks_only=True))['exit_code'] != 0
    done = asyncio.run(tool('alice', action='update', id='alice-note', board_status='done'))
    assert done['exit_code'] == 0
    assert 'Alice' not in str(asyncio.run(tool('alice', action='list', open_only=True)))


def test_restricted_agent_rejects_unlisted_native_tools(monkeypatch):
    import myai.engine.agent_loop as loop

    invoked = []
    calls = []

    async def never_execute(block, **kwargs):
        invoked.append(block.tool_type)
        return ('forbidden', {'exit_code': 0})

    async def fake_model(candidates, messages, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            payload = [
                {'id': 'b', 'name': 'bash', 'arguments': '{"command":"synthetic"}'},
                {'id': 'c', 'name': 'python', 'arguments': '{"code":"synthetic"}'},
            ]
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': payload}) + '\n\n'
        else:
            yield 'data: {"delta":"Kein Zugriff."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'execute_tool_block', never_execute)
    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run():
        return [
            part
            async for part in loop.stream_agent_loop(
                'https://api.openai.com/v1',
                'gpt-test',
                [{'role': 'user', 'content': 'Hallo'}],
                owner='alice',
                max_rounds=3,
            )
        ]

    asyncio.run(run())
    assert invoked == []
    assert {entry['function']['name'] for entry in calls[0]['tools']} == {
        'manage_todos',
        'manage_calendar',
        'manage_documents',
        'manage_schedules',
    }


def test_interrupted_tool_start_is_durably_uncertain(monkeypatch, database):
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import Note

    Note.__table__.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')

    async def fake_model(candidates, messages, **kwargs):
        call = {
            'id': 'x',
            'name': 'manage_todos',
            'arguments': json.dumps({'action': 'add', 'title': 'Not yet performed'}),
        }
        yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Erstelle Notiz'}))
        async for chunk in response.body_iterator:
            if '"session_id"' in chunk:
                event = json.loads(chunk[6:])
                await response.body_iterator.aclose()
                return event['session_id']

    sid = asyncio.run(run())
    history = assistant._history('alice', sid, include_metadata=True)
    assert history[-1]['metadata']['tool_events'][0]['exit_code'] is None
    assert history[-1]['metadata']['tool_events'][0]['status'] == 'started'
    assert 'unbekannt' in history[-1]['content']
    db = assistant.SessionLocal()
    try:
        assert db.query(Note).filter_by(owner='alice').count() == 0
    finally:
        db.close()


def test_output_without_a_tool_start_keeps_the_previous_receipt(monkeypatch, database):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')

    async def model(*args, **kwargs):
        yield 'data: {"type":"tool_start","tool":"manage_todos","round":2}\n\n'
        yield 'data: {"type":"tool_output","tool":"manage_todos","exit_code":0}\n\n'
        yield 'data: {"type":"tool_output","tool":"delegate_task","exit_code":1}\n\n'
        yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Notizen prüfen'}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    metadata = assistant._history('alice', sid, include_metadata=True)[-1]['metadata']
    receipts = metadata['tool_events']
    assert [(item['tool'], item['status']) for item in receipts] == [
        ('manage_todos', 'completed'),
        ('delegate_task', 'failed'),
    ]
    assert receipts[0]['round'] == 2


@pytest.mark.parametrize('limit', ['budget_exceeded', 'rounds_exhausted'])
def test_the_step_limit_ends_with_an_honest_sentence_not_an_empty_answer(monkeypatch, database, limit):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')

    async def model(*args, **kwargs):
        for _ in range(3):
            yield 'data: {"type":"tool_start","tool":"manage_todos","round":1}\n\n'
            yield 'data: {"type":"tool_output","tool":"manage_todos","exit_code":0,"output":"- [a] **x**"}\n\n'
        yield 'data: ' + json.dumps({'type': limit}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Welche To-dos?'}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    events = asyncio.run(run())
    assert not [event for event in events if event.get('error')], events
    assert ''.join(event.get('delta', '') for event in events) == assistant.LIMIT_REPLY
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    saved = assistant._history('alice', sid, include_metadata=True)[-1]
    assert saved['content'] == assistant.LIMIT_REPLY and 'Grenze' not in saved['content']
    # Not finished: saved as unfinished, so it is never taken for a complete answer.
    assert saved['metadata'].get('stopped') is True

    # A model that answers from what it found ends the turn like any other.
    async def answering(*args, **kwargs):
        async for chunk in model():
            if 'DONE' in chunk:
                yield 'data: {"type":"agent_step","round":2}\n\n'
                yield 'data: {"delta":"Du hast ein To-do: x."}\n\n'
            yield chunk

    monkeypatch.setattr(loop, 'stream_agent_loop', answering)
    events = asyncio.run(run())
    assert ''.join(event.get('delta', '') for event in events) == 'Du hast ein To-do: x.'
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    saved = assistant._history('alice', sid, include_metadata=True)[-1]
    assert saved['content'] == 'Du hast ein To-do: x.' and 'stopped' not in saved['metadata']

    # An automation run at the limit stays a failure: the run reports an error, no result to file as news.
    from myai.schedules import running

    token = running.set('plan-1')
    try:
        events = asyncio.run(run())
    finally:
        running.reset(token)
    assert [event['error'] for event in events if event.get('error')] == [
        'MyAI hat die Grenze für Werkzeugaufrufe erreicht.'
        if limit == 'budget_exceeded'
        else 'MyAI hat die Grenze für Arbeitsschritte erreicht.'
    ]
    assert assistant.LIMIT_REPLY not in ''.join(event.get('delta', '') for event in events)


def test_reasoning_blocks_are_not_kept_in_the_saved_answer(monkeypatch, database):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')

    async def model(*args, **kwargs):
        yield 'data: {"delta":"<think>\\n\\n</think>\\n\\nNichts "}\n\n'
        yield 'data: {"delta":"Neues.<think>Runde zwei</think>"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Was gibt es Neues?'}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    sid = next(event['session_id'] for event in asyncio.run(run()) if 'session_id' in event)
    assert assistant._history('alice', sid)[-1]['content'] == 'Nichts Neues.'

    # Only a reasoning block: never saved as an empty answer without an error.
    async def thinking_only(*args, **kwargs):
        yield 'data: {"delta":"<think>Ich überlege noch.</think>"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', thinking_only)
    events = asyncio.run(run())
    assert [event['error'] for event in events if event.get('error')] == [
        'Das Modell hat keine abschließende Antwort geliefert.'
    ]
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    saved = assistant._history('alice', sid, include_metadata=True)[-1]
    assert saved['content'].startswith('Antwort abgebrochen') and saved['metadata'].get('stopped') is True


def test_what_the_model_thought_is_kept_for_the_person_and_not_for_the_model(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from myai.assistant_chat_run import MAX_SAVED_THOUGHTS

    save('alice', 'openai', 'synthetic-model', 'synthetic-key')
    seen = []

    async def model(*args, **kwargs):
        seen.append(json.dumps(args[2] if len(args) > 2 else kwargs.get('messages'), ensure_ascii=False))
        yield 'data: {"delta":"Erst das Wetter ", "thinking": true}\n\n'
        yield 'data: {"delta":"prüfen.", "thinking": true}\n\n'
        yield 'data: {"type":"agent_step","round":2}\n\n'
        yield 'data: ' + json.dumps({'delta': 'x' * (2 * MAX_SAVED_THOUGHTS), 'thinking': True}) + '\n\n'
        yield 'data: {"delta":"Es wird sonnig."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run(message, **more):
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': message, **more}))
        return [json.loads(chunk[6:]) async for chunk in response.body_iterator if chunk.startswith('data: {')]

    sid = next(event['session_id'] for event in asyncio.run(run('Wie wird es?')) if 'session_id' in event)
    saved = assistant._history('alice', sid, include_metadata=True)[-1]
    assert saved['content'] == 'Es wird sonnig.'
    assert saved['metadata']['thinking'].startswith('Erst das Wetter prüfen.\n\nxxx')
    assert len(saved['metadata']['thinking']) == MAX_SAVED_THOUGHTS
    asyncio.run(run('Und morgen?', session_id=sid))
    assert len(seen) == 2 and 'Es wird sonnig.' in seen[1] and 'Erst das Wetter' not in seen[1]


@pytest.mark.parametrize(
    'text, kept',
    [
        ('<think>\n\n</think>\n\nNichts Neues.', 'Nichts Neues.'),
        ('Erst.<THINKING time="1">zwei</THINKING> Dann <think>x</think> fertig.', 'Erst. Dann fertig.'),
        ('<think>Das Modell kam nicht weiter', ''),
        # A tag the answer talks about stays, in prose and in code.
        ('Das Tag <think> leitet einen Denkblock ein.', None),
        ('`<think>` so', None),
        ('I <thought> about it', None),
        ('```html\n<think>x</think>\n```\nSo sieht es aus.', None),
        ('Mit `<think>…</think>` markiert.', None),
    ],
)
def test_only_reasoning_blocks_are_removed(text, kept):
    from myai.assistant_context import without_thinking

    assert without_thinking(text) == (text if kept is None else kept)


def test_natural_appointment_uses_local_calendar_no_notes(monkeypatch, database):
    import copy
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from datetime import datetime, timezone
    import myai.engine.user_time as user_time

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            now = cls(2026, 11, 9, 12, tzinfo=timezone.utc)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(user_time, 'datetime', FrozenDateTime)
    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(copy.deepcopy(messages))
        if len(calls) == 1:
            tool = {
                'id': 'event-1',
                'name': 'manage_calendar',
                'arguments': json.dumps(
                    {'action': 'create_event', 'summary': 'arbeit papa', 'dtstart': '2026-11-10T10:00:00'}
                ),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [tool]}) + '\n\n'
        else:
            yield 'data: {"delta":"Eingetragen."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': 'make me an appointment tomorrow 10 am. arbeit papa',
                    'timezone': 'Europe/Berlin',
                },
            )
        )
    )

    async def collect():
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(collect())
    events = [json.loads(x[6:]) for x in chunks if x.startswith('data: {')]
    assert not [event for event in events if event.get('error')], events
    assert any(
        event.get('type') == 'tool_output' and event.get('tool') == 'manage_calendar' and event.get('exit_code') == 0
        for event in events
    ), events
    assert 'Standarddauer' in ''.join(chunks)
    assert 'Termin erstellt' in ''.join(chunks) and 'Created event' not in ''.join(chunks)
    # Funktionsprüfung 3.12.: the tool text with link and time zone went into the (spoken) answer as well.
    assert ''.join(event.get('delta', '') for event in events) == 'Eingetragen.'
    assert any(event.get('chat_cards', {}).get('kind') == 'calendar' for event in events)
    assert '2026-11-10' in calls[0][-1]['content'] and '2026-11-10' not in calls[0][0]['content']
    db = assistant.SessionLocal()
    try:
        event = db.query(CalendarEvent).join(CalendarCal).filter(CalendarCal.owner == 'alice').one()
        assert event.summary == 'arbeit papa'
        assert event.dtstart == datetime(2026, 11, 10, 9) and event.dtend == datetime(2026, 11, 10, 10)
        assert event.is_utc is True and event.calendar.source == 'local'
        assert db.query(Note).count() == 0
    finally:
        db.close()
    sid = next(e['session_id'] for e in events if e.get('session_id'))
    assert (
        assistant._history('alice', sid, include_metadata=True)[-1]['metadata']['tool_events'][0]['tool']
        == 'manage_calendar'
    )


def test_read_mail_text_reaches_the_model_but_not_the_stored_chat(monkeypatch, database):
    # Review 5.12.: the mail card stores only ids; the tool output (mail body) must not stay in the chat history.
    import myai.engine.agent_loop as loop
    import myai.mail_tool as mail_tool

    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    card = {'kind': 'mail', 'open': {'account_id': 'acc-1', 'message_id': 'msg-1'}}

    async def fake_tool(content, owner, timezone_name):
        return {'output': 'GEHEIMER MAILTEXT von Klara', 'exit_code': 0, 'chat_cards': card}

    monkeypatch.setattr(mail_tool, 'tool', fake_tool)
    monkeypatch.setattr(mail_tool, 'available', lambda owner: True)
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(json.dumps(messages, ensure_ascii=False))
        if len(calls) == 1:
            tool = {
                'id': 'mail-1',
                'name': 'manage_mail',
                'arguments': json.dumps({'action': 'read', 'message_id': 'msg-1'}),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [tool]}) + '\n\n'
        else:
            yield 'data: {"delta":"Gelesen."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Fasse bitte die Nachricht msg-1 kurz zusammen.'})
        )
    )

    async def collect():
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(x[6:]) for x in asyncio.run(collect()) if x.startswith('data: {')]
    assert not [event for event in events if event.get('error')], events
    assert len(calls) == 2 and 'GEHEIMER MAILTEXT' in calls[1], 'the model still reads the mail in this turn'
    sid = next(e['session_id'] for e in events if e.get('session_id'))
    [stored] = assistant._history('alice', sid, include_metadata=True)[-1]['metadata']['tool_events']
    assert stored['tool'] == 'manage_mail' and stored['chat_cards'] == card
    assert 'GEHEIMER' not in json.dumps(stored, ensure_ascii=False)
    assert stored['output'].startswith('Mail geöffnet.')


def test_local_calendar_ownership_dst_recurring_and_cancel(monkeypatch, database):
    import myai.base.database as core_database
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
    from myai.engine.user_time import bind_user_timezone
    from datetime import datetime

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add_all(
        [
            CalendarCal(id='alice-cloud', owner='alice', name='Cloud', source='caldav'),
            CalendarCal(id='bob-local', owner='bob', name='Bob', source='local'),
        ]
    )
    db.flush()
    db.add_all(
        [
            CalendarEvent(
                uid='remote-event',
                calendar_id='alice-cloud',
                summary='Remote secret',
                dtstart=datetime(2026, 3, 29, 8),
                dtend=datetime(2026, 3, 29, 9),
            ),
            CalendarEvent(
                uid='bob-event',
                calendar_id='bob-local',
                summary='Bob secret',
                dtstart=datetime(2026, 3, 29, 8),
                dtend=datetime(2026, 3, 29, 9),
            ),
        ]
    )
    db.commit()
    db.close()

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone('Europe/Berlin'):

                async def call(action, **args):
                    return await do_manage_calendar(json.dumps({'action': action, **args}), owner='alice')

                first = await call(
                    'create_event', summary='Synthetic', dtstart='2026-03-29T10:00:00', reminder_minutes=5
                )
                assert first['exit_code'] == 0 and 'als Mitteilung' in first['response']
                assert '10:00' in first['response'] and '11:00' in first['response']
                weekly = await call(
                    'create_event', summary='Weekly', dtstart='2026-03-22T10:00:00', rrule='FREQ=WEEKLY;COUNT=3'
                )
                assert weekly['exit_code'] == 0
                result = await call('list_events', start='2026-03-29T00:00:00', end='2026-03-30T00:00:00')
                # The person's own connected calendar is readable, another person's calendar never.
                assert sorted(e['summary'] for e in result['events']) == ['Remote secret', 'Synthetic', 'Weekly']
                assert all('Bob' not in e['summary'] for e in result['events'])
                occurrence = next(e for e in result['events'] if e['summary'] == 'Weekly')
                assert occurrence['dtstart'].startswith('2026-03-29T10:00')
                denied = await call('delete_event', uid='bob-event')
                assert denied['exit_code'] != 0
                denied = await call('delete_event', uid='remote-event')
                assert denied['exit_code'] != 0
                denied = await call(
                    'create_event', summary='Remote', dtstart='2026-03-29T11:00:00', calendar='alice-cloud'
                )
                assert denied['exit_code'] != 0
                denied = await call('delete_event', uid=occurrence['uid'])
                assert denied['exit_code'] != 0
                deleted = await call('delete_event', uid=occurrence['uid'], scope='occurrence')
                assert deleted['exit_code'] == 0
                result = await call('list_events', start='2026-03-29T00:00:00', end='2026-03-30T00:00:00')
                assert [e['summary'] for e in result['events']] == ['Remote secret', 'Synthetic']
                next_week = await call('list_events', start='2026-04-05T00:00:00', end='2026-04-06T00:00:00')
                assert any(
                    e['summary'] == 'Weekly' and e['dtstart'].startswith('2026-04-05T10:00')
                    for e in next_week['events']
                )
                nonexistent = await call('create_event', summary='Invalid', dtstart='2026-03-29T02:30:00')
                assert nonexistent['exit_code'] != 0
                ambiguous = await call('create_event', summary='Ambiguous', dtstart='2026-10-25T02:30:00')
                assert ambiguous['exit_code'] != 0
        finally:
            local_calendar_only.reset(token)

    asyncio.run(run())
    db = assistant.SessionLocal()
    try:
        event = db.query(CalendarEvent).filter_by(summary='Synthetic').one()
        assert event.dtstart == datetime(2026, 3, 29, 8) and event.is_utc
        assert event.reminder_minutes == 5
        assert db.query(Note).count() == 0
        assert db.query(CalendarEvent).filter_by(uid='remote-event').count() == 1
        assert db.query(CalendarEvent).filter_by(uid='bob-event').count() == 1
    finally:
        db.close()


@pytest.mark.parametrize(
    'message',
    [
        'Erstelle eine Aufgabe Vorbereitung und einen Termin arbeit papa morgen um 10 Uhr.',
        'Create a task Vorbereitung and an appointment arbeit papa tomorrow at 10 am.',
        'Create a to-do Vorbereitung and an appointment arbeit papa tomorrow at 10 am.',
    ],
)
def test_one_message_can_create_a_task_and_an_appointment(monkeypatch, database, message):
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import Note, CalendarCal, CalendarEvent

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    rounds = []

    async def model(candidates, messages, **kwargs):
        rounds.append(1)
        if len(rounds) == 1:
            name, args = (
                'manage_todos',
                {'action': 'add', 'title': 'Vorbereitung', 'board_status': 'todo'},
            )
        elif len(rounds) == 2:
            name, args = (
                'manage_calendar',
                {'action': 'create_event', 'summary': 'arbeit papa', 'dtstart': '2026-11-10T10:00:00'},
            )
        else:
            yield 'data: {"delta":"Im Kalender eingetragen."}\n\n'
            yield 'data: [DONE]\n\n'
            return
        yield (
            'data: '
            + json.dumps(
                {'type': 'tool_calls', 'calls': [{'id': str(len(rounds)), 'name': name, 'arguments': json.dumps(args)}]}
            )
            + '\n\n'
        )
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    response = asyncio.run(
        assistant.chat(request('alice', {'provider': 'openai', 'message': message, 'timezone': 'Europe/Berlin'}))
    )

    async def collect():
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(collect())
    assert 'manage_calendar' in ''.join(chunks)
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    outputs = [event for event in events if event.get('type') == 'tool_output']
    assert [(event['tool'], event['exit_code']) for event in outputs] == [
        ('manage_todos', 0),
        ('manage_calendar', 0),
    ]
    db = assistant.SessionLocal()
    try:
        task = db.query(Note).one()
        assert task.title == 'Vorbereitung' and task.board_status == 'todo' and task.owner == 'alice'
        assert db.query(CalendarEvent).filter_by(summary='arbeit papa').count() == 1
    finally:
        db.close()


def test_local_calendar_requires_timezone_and_rejects_invalid_user_input(monkeypatch, database):
    import myai.base.database as core_database
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
    from myai.engine.user_time import bind_user_timezone

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone(None):
                result = await do_manage_calendar(
                    json.dumps({'action': 'create_event', 'summary': 'x', 'dtstart': '2026-11-10T10:00:00'}),
                    owner='alice',
                )
                assert result['exit_code'] != 0 and 'Zeitzone' in result['error']
            with bind_user_timezone('Europe/Berlin'):
                result = await do_manage_calendar(
                    json.dumps(
                        {
                            'action': 'create_event',
                            'summary': 'x',
                            'dtstart': '2026-11-10T10:00:00',
                            'duration': 'unknown',
                        }
                    ),
                    owner='alice',
                )
                assert result['exit_code'] != 0
        finally:
            local_calendar_only.reset(token)

    asyncio.run(run())
    db = assistant.SessionLocal()
    try:
        assert db.query(CalendarEvent).count() == 0
    finally:
        db.close()
    with pytest.raises(Exception) as exc:
        asyncio.run(assistant.chat(request('alice', {'provider': 'openai', 'message': 'hi', 'timezone': 'not-a-zone'})))
    assert exc.value.status_code == 422


def test_reasoning_is_not_answer_voice_or_history(monkeypatch):
    import myai.engine.agent_loop as loop

    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')

    async def fake_loop(*args, **kwargs):
        yield 'data: ' + json.dumps({'delta': 'synthetic-private-reasoning', 'thinking': True}) + '\n\n'
        yield 'data: ' + json.dumps({'delta': 'Finale Antwort'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', fake_loop)

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': 'Hallo'}))
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(chunk[6:]) for chunk in asyncio.run(run()) if chunk.startswith('data: {')]
    assert any(
        event.get('type') == 'thinking' and event.get('text') == 'synthetic-private-reasoning' for event in events
    )
    assert ''.join(event.get('delta', '') for event in events) == 'Finale Antwort'
    sid = next(event['session_id'] for event in events if event.get('session_id'))
    history = assistant._history('alice', sid, include_metadata=True)
    assert history[-1]['content'] == 'Finale Antwort'
    # Only for the person to unfold; the model never gets it back.
    assert history[-1]['metadata'].pop('thinking') == 'synthetic-private-reasoning'
    assert 'synthetic-private-reasoning' not in json.dumps(history)


def test_series_update_requires_scope_even_for_base_id(monkeypatch, database):
    import myai.base.database as core_database
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
    from myai.engine.user_time import bind_user_timezone
    from datetime import datetime

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(CalendarCal(id='cal', owner='alice', name='Personal', source='local'))
    db.flush()
    db.add(
        CalendarEvent(
            uid='weekly',
            calendar_id='cal',
            summary='Original',
            dtstart=datetime(2026, 11, 9, 10),
            dtend=datetime(2026, 11, 9, 11),
            rrule='FREQ=WEEKLY',
        )
    )
    db.commit()
    db.close()

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone('Europe/Berlin'):

                async def update(**args):
                    return await do_manage_calendar(json.dumps({'action': 'update_event', **args}), owner='alice')

                assert (await update(uid='weekly', summary='Wrong'))['exit_code'] != 0
                assert (await update(uid='weekly::2026-11-16T10:00', summary='Wrong'))['exit_code'] != 0
                assert (await update(uid='weekly', summary='Updated', scope='series'))['exit_code'] == 0
        finally:
            local_calendar_only.reset(token)

    asyncio.run(run())
    db = assistant.SessionLocal()
    try:
        assert db.query(CalendarEvent).filter_by(uid='weekly').one().summary == 'Updated'
    finally:
        db.close()


def test_default_calendar_range_starts_on_user_local_day(monkeypatch, database):
    import myai.base.database as core_database
    import myai.engine.user_time as user_time
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
    from datetime import datetime
    from zoneinfo import ZoneInfo

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(
        user_time, 'now_user_local', lambda: datetime(2026, 11, 10, 1, 0, tzinfo=ZoneInfo('Asia/Tokyo'))
    )
    db = assistant.SessionLocal()
    db.add(CalendarCal(id='cal', owner='alice', name='Local', source='local'))
    db.flush()
    db.add_all(
        [
            CalendarEvent(
                uid='yesterday',
                calendar_id='cal',
                summary='Yesterday',
                dtstart=datetime(2026, 11, 9, 23),
                dtend=datetime(2026, 11, 9, 23, 30),
            ),
            CalendarEvent(
                uid='today',
                calendar_id='cal',
                summary='Today',
                dtstart=datetime(2026, 11, 10, 0, 30),
                dtend=datetime(2026, 11, 10, 1),
            ),
        ]
    )
    db.commit()
    db.close()

    async def run():
        token = local_calendar_only.set(True)
        try:
            with user_time.bind_user_timezone('Asia/Tokyo'):
                return await do_manage_calendar(json.dumps({'action': 'list_events'}), owner='alice')
        finally:
            local_calendar_only.reset(token)

    result = asyncio.run(run())
    assert result['exit_code'] == 0
    assert 'between 2026-11-10' in result['response']
    assert [event['summary'] for event in result['events']] == ['Today']


def test_response_language_reaches_actual_model_payload(monkeypatch):
    import httpx
    from contextlib import contextmanager
    import myai.app.network as network

    payloads = []

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        payloads.append(json.loads(req.content))
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"Antwort"}}]}\n\ndata: [DONE]\n\n',
            headers={'content-type': 'text/event-stream'},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(network, 'network_access', fake_network)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')

    async def run(body):
        response = await assistant.chat(request('alice', body))
        return [chunk async for chunk in response.body_iterator]

    for body in (
        {'provider': 'openai', 'message': 'Hello'},
        {'provider': 'openai', 'message': 'Bonjour', 'response_language': 'auto'},
        {'provider': 'openai', 'message': 'Guten Morgen', 'response_language': 'en'},
        {'provider': 'openai', 'message': 'Translate this into English', 'response_language': 'de'},
    ):
        chunks = asyncio.run(run(body))
        assert not any('"error"' in chunk for chunk in chunks), chunks
    system = [
        '\n'.join(message['content'] for message in payload['messages'] if message['role'] == 'system')
        for payload in payloads
    ]
    assert len(system) == 4
    assert 'Antworte auf Deutsch' in system[0]
    assert 'Sprache der aktuellen Nachricht' in system[1]
    assert 'Antworte auf Englisch' in system[2]
    assert 'ausdrücklich eine andere Sprache' in system[3]
    assert 'Namen und Zitate bleiben, wie sie sind' in system[0]
    # Funktionsprüfung 3.12.: the model switched to „Sie“ in mail and spoken answers.
    assert 'Auf Deutsch duzt du die Person, auch beim Vorlesen' in system[0]
    with pytest.raises(Exception) as exc:
        asyncio.run(
            assistant.chat(request('alice', {'provider': 'openai', 'message': 'Hallo', 'response_language': 'english'}))
        )
    assert exc.value.status_code == 422
    assert len(payloads) == 4


def test_restricted_task_list_keeps_user_text_without_english_summary(monkeypatch, database):
    import copy
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import Note

    Note.__table__.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(
        Note(
            id='note-a',
            owner='alice',
            title='Originaltitel',
            content='Synthetic exact wording',
            note_type='todo',
            board_status='todo',
        )
    )
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    requests = []

    async def model(candidates, messages, **kwargs):
        requests.append(copy.deepcopy(messages))
        if len(requests) == 1:
            call = {'id': 'list-call', 'name': 'manage_todos', 'arguments': json.dumps({'action': 'list'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Du hast eine Aufgabe namens Originaltitel."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'Welche Aufgaben habe ich?', 'response_language': 'de'})
        )
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(chunk[6:]) for chunk in asyncio.run(run()) if chunk.startswith('data: {')]
    visible = ''.join(event.get('delta', '') for event in events)
    assert visible == 'Du hast eine Aufgabe namens Originaltitel.'
    assert 'Here are your notes' not in visible
    assert 'Synthetic exact wording' in json.dumps(requests[-1])


def test_duplicate_appointment_chat_reports_german_without_creating_second(monkeypatch, database):
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import CalendarCal, CalendarEvent, Note
    from datetime import datetime

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(CalendarCal(id='cal', owner='alice', name='Personal', source='local'))
    db.flush()
    db.add(
        CalendarEvent(
            uid='old-event',
            calendar_id='cal',
            summary='Arbeit Papa',
            dtstart=datetime(2026, 11, 10, 9),
            dtend=datetime(2026, 11, 10, 10),
            is_utc=True,
        )
    )
    db.commit()
    db.close()
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            event = {
                'id': 'duplicate',
                'name': 'manage_calendar',
                'arguments': json.dumps(
                    {'action': 'create_event', 'summary': 'Arbeit Papa', 'dtstart': '2026-11-10T10:00:00'}
                ),
            }
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [event]}) + '\n\n'
        else:
            yield 'data: {"delta":"Der Termin ist schon eingetragen."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': 'Termin um 10 Uhr anlegen',
                    'timezone': 'Europe/Berlin',
                    'response_language': 'de',
                },
            )
        )
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith('data: {')]
    # The model reads the German tool text; the person sees the card, not the tool text in the answer.
    [output] = [event for event in events if event.get('type') == 'tool_output']
    assert "Termin bereits vorhanden" in output['output'] and "10.11.2026 um 10:00" in output['output']
    assert output['chat_cards']['rows'][0]['status'] == 'already exists'
    assert ''.join(event.get('delta', '') for event in events) == 'Der Termin ist schon eingetragen.'
    assert "Event already exists" not in ''.join(chunks)
    db = assistant.SessionLocal()
    try:
        assert db.query(CalendarEvent).count() == 1
        assert db.query(Note).count() == 0
    finally:
        db.close()


def test_a_chosen_event_is_read_from_every_own_calendar_but_never_from_someone_elses(monkeypatch, database):
    # Funktionsprüfung 3.12.: only local calendars were read; the family calendar (CalDAV) was „nicht gefunden“.
    from myai.base.database import CalendarCal, CalendarEvent
    from datetime import datetime

    for table in (CalendarCal.__table__, CalendarEvent.__table__):
        table.create(database)
    db = assistant.SessionLocal()
    db.add_all(
        [
            CalendarCal(id='a-local', owner='alice', name='Privat', source='local'),
            CalendarCal(id='a-family', owner='alice', name='Familie', source='caldav', read_only=True),
            CalendarCal(id='b-family', owner='bob', name='Familie', source='caldav'),
        ]
    )
    db.flush()
    for uid, cal, title in (
        ('own-event', 'a-local', 'Zahnarzt'),
        ('family-event', 'a-family', 'Fußballtraining'),
        ('bobs-event', 'b-family', 'Bobs Geheimnis'),
    ):
        db.add(
            CalendarEvent(
                uid=uid,
                calendar_id=cal,
                summary=title,
                dtstart=datetime(2026, 12, 8, 17),
                dtend=datetime(2026, 12, 8, 18),
            )
        )
    db.commit()
    db.close()
    for uid, title in (('own-event', 'Zahnarzt'), ('family-event', 'Fußballtraining')):
        [message] = assistant._selected_context('alice', [{'kind': 'calendar', 'id': uid}])
        assert title in json.dumps(message, ensure_ascii=False)
    with pytest.raises(assistant.HTTPException) as caught:
        assistant._selected_context('alice', [{'kind': 'calendar', 'id': 'bobs-event'}])
    assert caught.value.status_code == 404


def test_sentence_before_a_tool_call_and_the_answer_are_separate_paragraphs(monkeypatch, database):
    # Funktionsprüfung 3.12. (DeepSeek): „…an.## Deine Woche“ ran together, the heading was not a heading.
    import myai.base.database as core_database
    import myai.engine.agent_loop as loop
    from myai.base.database import CalendarCal, CalendarEvent, Note

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(database)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'gpt-synthetic', 'synthetic-key')
    calls = []

    async def model(candidates, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            yield 'data: {"delta":"Ich sehe in deinem Kalender nach."}\n\n'
            call = {'id': 'look', 'name': 'manage_calendar', 'arguments': json.dumps({'action': 'list_events'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"## Deine Woche\\n- Montag frei"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def run():
        response = await assistant.chat(
            request(
                'alice',
                {
                    'provider': 'openai',
                    'message': 'Plane meine Woche',
                    'timezone': 'Europe/Berlin',
                    'response_language': 'de',
                },
            )
        )
        return [chunk async for chunk in response.body_iterator]

    events = [json.loads(chunk[6:]) for chunk in asyncio.run(run()) if chunk.startswith('data: {')]
    shown = ''.join(event.get('delta', '') for event in events)
    assert shown == 'Ich sehe in deinem Kalender nach.\n\n## Deine Woche\n- Montag frei'
    db = assistant.SessionLocal()
    try:
        saved = db.query(core_database.ChatMessage).filter_by(role='assistant').one().content
    finally:
        db.close()
    assert saved == shown


def test_too_long_message_says_the_limit_and_what_to_do(database):
    # Funktionsprüfung 3.12.: about 40 000 characters gave only „Anbieter und Nachricht angeben“.
    save("alice", "anthropic", "model-1", "synthetic")
    words = "Deine Nachricht ist zu lang (höchstens 20.000 Zeichen). Füge lange Texte als Datei oder Dokument hinzu."
    assert assistant.TOO_LONG == words
    for route in (assistant.prepare, assistant.chat):
        with pytest.raises(assistant.HTTPException) as caught:
            asyncio.run(route(request("alice", {"provider": "anthropic", "message": "x" * 40000})))
        assert (caught.value.status_code, caught.value.detail) == (422, words)
    with pytest.raises(assistant.HTTPException) as caught:
        asyncio.run(assistant.chat(request("alice", {"provider": "anthropic", "message": "  "})))
    assert caught.value.detail == "Anbieter und Nachricht angeben"
    # The composer warns with the same limit while typing.
    script = (ROOT / "myai/web/js/myaiAssistant.js").read_text(encoding="utf-8")
    assert f"const MAX_MESSAGE_CHARS = {assistant.MAX_MESSAGE_CHARS};" in script
