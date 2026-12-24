import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request

from test_assistant_credentials import database, request, save
from test_context_memory_flow import _messages
from myai import answer_rewrite, assistant
from myai.base.database import ChatMessage, Session
from myai.assistant_context import approved_model
from myai.engine import llm_core

LONG = ("Das ist eine lange Antwort mit vielen Worten. " * 5).strip()
SID = "rewrite-synthetic"


@pytest.fixture
def rewriting(monkeypatch, database):
    save("alice", "anthropic", "synthetic-writer", "synthetic-key")
    record = assistant.read_provider("alice", "anthropic")
    with assistant.SessionLocal() as db:
        db.add(Session(id=SID, owner="alice", name="Umschreiben", endpoint_url="", model="", headers={}))
        db.commit()
    _messages(SID, [("user", "Frage"), ("assistant", LONG)])
    model = {"provider": "anthropic", "model": record["model"], "base_url": record["base_url"]}
    calls = []
    outcome = {"fail": False}

    async def fake_stream(url, model_name, messages, **kwargs):
        assert approved_model.get() == (url, model_name)
        calls.append(messages)
        if outcome["fail"]:
            yield 'event: error\ndata: {"error":"boom","status":503}\n\n'
            return
        yield 'data: {"delta":"nachdenken","thinking":true}\n\n'
        yield 'data: {"delta":"Kurz gesagt."}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)
    app = FastAPI()
    app.include_router(answer_rewrite.router)

    @app.middleware("http")
    async def fake_auth(request: Request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    return SimpleNamespace(app=app, model=model, calls=calls, outcome=outcome)


def post(rewriting, message=None, **body):
    async def run():
        transport = httpx.ASGITransport(app=rewriting.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                f"/api/myai/assistant/sessions/{SID}/messages/{message or SID + '-msg-001'}/rewrite",
                json={**rewriting.model, **body},
            )

    return asyncio.run(run())


def shown():
    return assistant.session_history(SID, request("alice"))["messages"]


def test_shorter_answer_is_saved_as_a_new_version_without_the_models_thinking(rewriting):
    response = post(rewriting, how="shorter")
    assert response.status_code == 200
    (messages,) = rewriting.calls
    prompt = json.loads(messages[1]["content"])
    assert prompt["selection"] == LONG.strip() and "kürzer" in prompt["instruction"]
    question, answer = shown()
    assert answer["content"] == "Kurz gesagt." and answer["id"] == response.json()["message_id"]
    assert answer["versions"]["current"] == 2 and answer["versions"]["total"] == 2
    # The earlier answer is still there, also after opening the chat again.
    assistant.show_version(SID, answer["versions"]["previous"], request("alice"))
    assert shown()[1]["content"] == LONG and shown()[1]["versions"]["current"] == 1


def test_simpler_uses_its_own_wish(rewriting):
    assert post(rewriting, how="simpler").status_code == 200
    assert "einfacher" in json.loads(rewriting.calls[0][1]["content"])["instruction"]


def test_unreachable_model_gets_a_plain_german_sentence_and_changes_nothing(rewriting):
    rewriting.outcome["fail"] = True
    response = post(rewriting, how="shorter")
    assert response.status_code == 502
    assert response.json()["detail"] == answer_rewrite._FAILED
    assert "Internet" in answer_rewrite._FAILED and "boom" not in response.text
    assert [m["content"] for m in shown()] == ["Frage", LONG] and "versions" not in shown()[1]


def test_only_known_wishes_answers_and_lengths_are_taken(rewriting):
    assert post(rewriting, how="anders").status_code == 422
    assert post(rewriting, how="shorter", text="eigener Text").status_code == 422
    assert post(rewriting, SID + "-msg-000", how="shorter").status_code == 404  # an own message
    assert post(rewriting, "unbekannt", how="shorter").status_code == 404
    with assistant.SessionLocal() as db:
        db.query(ChatMessage).filter_by(id=SID + "-msg-001").update({"content": "x" * 12001})
        db.commit()
    assert post(rewriting, how="shorter").status_code == 422
    assert not rewriting.calls
