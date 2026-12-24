import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from test_assistant_credentials import database, save
from myai.base.database import ChatMessage, Document, DocumentEditorRecovery, DocumentProposal, DocumentVersion, Session
from myai import assistant, document_collaboration as collaboration
from myai.assistant_context import approved_model
from myai.api import document_routes
from myai.api.document_helpers import document_revision
from myai.engine import llm_core


ORIGINAL = "🌳 Privat und außerhalb der Auswahl.\nDoppelter Absatz.\nDoppelter Absatz."
REPLACEMENT = "  Neuer Absatz mit Einrückung."


@pytest.fixture
def writing(monkeypatch, database):
    for kind in (Document, DocumentVersion, DocumentProposal, DocumentEditorRecovery):
        kind.__table__.create(database)
    monkeypatch.setattr(collaboration, "SessionLocal", assistant.SessionLocal)
    doc_id, other_id, archived_id = (str(uuid4()) for _ in range(3))
    with assistant.SessionLocal() as db:
        db.add_all(
            [
                Document(
                    id=doc_id, owner="alice", title="Vertraulicher Titel", current_content=ORIGINAL, language="markdown"
                ),
                Document(id=other_id, owner="alice", current_content=ORIGINAL, language="markdown"),
                Document(id=archived_id, owner="alice", current_content=ORIGINAL, archived=True),
            ]
        )
        db.commit()
        revision = document_revision(db.get(Document, doc_id))

    save("alice", "anthropic", "synthetic-writer", "synthetic-key")
    record = assistant.read_provider("alice", "anthropic")
    model = {"provider": "anthropic", "model": record["model"], "base_url": record["base_url"]}
    calls = []

    async def fake_stream(url, model_name, messages, **kwargs):
        assert approved_model.get() == (url, model_name)
        calls.append((messages, kwargs))
        yield 'data: {"delta":"private thinking","thinking":true}\n\n'
        yield "data: " + json.dumps({"delta": REPLACEMENT}) + "\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)
    app = FastAPI()
    app.include_router(collaboration.router)
    app.state.auth_manager = SimpleNamespace(get_privileges=lambda user: {"can_use_documents": user != "limited"})

    @app.middleware("http")
    async def fake_auth(request: Request, call_next):
        request.state.current_user = request.headers.get("x-test-owner", "alice")
        return await call_next(request)

    start = len(ORIGINAL[: ORIGINAL.rindex("Doppelter")].encode("utf-16-le")) // 2
    return SimpleNamespace(
        app=app,
        doc_id=doc_id,
        other_id=other_id,
        archived_id=archived_id,
        path=f"/api/myai/documents/{doc_id}/proposals",
        model=model,
        calls=calls,
        body={
            **model,
            "start": start,
            "end": start + len("Doppelter Absatz."),
            "expected_revision": revision,
            "instruction": "Freundlicher schreiben.",
        },
    )


def test_editor_recovery_keeps_conflicts_and_tabs_separate(writing):
    async def run():
        path = f"/api/myai/documents/{writing.doc_id}/recovery"
        primary = f"{path}/{uuid4()}"
        second = f"{path}/{uuid4()}"
        snapshot = {"revision": writing.body["expected_revision"], "sequence": 1, "content": "Mein Entwurf 🪁"}
        transport = httpx.ASGITransport(app=writing.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get(path)).json() == {"drafts": []}
            assert (await client.put(primary, json=snapshot)).status_code == 204
            assert (await client.put(second, json={**snapshot, "content": ""})).status_code == 204
            assert (await client.get(primary, headers={"x-test-owner": "bob"})).status_code == 404
            assert (await client.get(primary, headers={"x-test-owner": "limited"})).status_code == 403
            assert (await client.get(primary.replace(writing.doc_id, writing.other_id))).status_code == 404
            assert (
                await client.put(primary.replace(writing.doc_id, writing.archived_id), json=snapshot)
            ).status_code == 404
            with assistant.SessionLocal() as db:
                assert db.get(Document, writing.doc_id).current_content == ORIGINAL
                db.get(Document, writing.doc_id).current_content = "Fassung des anderen Tabs"
                db.commit()
            assert (
                await client.put(primary, json={**snapshot, "sequence": 2, "content": "Spätere Eingabe"})
            ).status_code == 204
            assert (await client.put(primary, json=snapshot)).status_code == 204
            preview = await client.get(primary)
            assert preview.headers["cache-control"] == "no-store"
            draft = preview.json()
            assert draft["content"] == "Spätere Eingabe"
            assert draft["revision"] != draft["current_revision"]
            assert not writing.calls
            listing = (await client.get(path)).json()["drafts"]
            assert len(listing) == 2 and all("content" not in row for row in listing)
            assert (await client.delete(primary + "?sequence=1")).status_code == 409
            assert (await client.delete(primary + "?sequence=2")).status_code == 204
            assert (await client.put(primary, json={**snapshot, "sequence": 2})).status_code == 204
            assert (await client.get(primary)).status_code == 404
            assert (await client.get(second)).json()["content"] == ""
            assert (await client.put(second, json={**snapshot, "sequence": 2, "content": None})).status_code == 204
            assert (await client.get(path)).json() == {"drafts": []}
            assert (
                await client.put(second, json={**snapshot, "sequence": 3, "content": "💫" * (300 * 1024)})
            ).status_code == 413
            already_saved = [{**snapshot, "content": "Fassung des anderen Tabs"} for _ in range(8)]
            with assistant.SessionLocal() as db:
                db.add_all(
                    DocumentEditorRecovery(owner="alice", document_id=writing.doc_id, editor_id=str(uuid4()), **row)
                    for row in already_saved
                )
                db.commit()
            assert (await client.get(path)).json() == {"drafts": []}
            assert (await client.put(second, json={**snapshot, "sequence": 4})).status_code == 204
            assert (await client.get(second)).json()["content"] == snapshot["content"]

    asyncio.run(run())


def test_selected_occurrence_private_scope_and_simultaneous_accept(writing):
    async def run():
        transport = httpx.ASGITransport(app=writing.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(writing.path, json=writing.body)
            assert created.status_code == 200, created.text
            proposal = created.json()
            assert proposal["original"] == "Doppelter Absatz." and proposal["replacement"] == REPLACEMENT
            assert writing.calls and len(writing.calls) == 1
            messages, kwargs = writing.calls[0]
            assert [item["role"] for item in messages] == ["system", "user"]
            assert json.loads(messages[-1]["content"]) == {
                "instruction": "Freundlicher schreiben.",
                "selection": "Doppelter Absatz.",
            }
            assert not kwargs.get("tools") and "Vertraulicher Titel" not in str(messages)
            with assistant.SessionLocal() as db:
                assert db.get(Document, writing.doc_id).current_content == ORIGINAL
                assert db.get(DocumentProposal, proposal["id"]).original == proposal["original"]
            assert (await client.get(writing.path)).json()["proposals"] == [proposal]
            accept = f"{writing.path}/{proposal['id']}/accept"
            foreign = accept.replace(writing.doc_id, writing.other_id)
            assert (await client.post(foreign)).status_code == 404
            results = await asyncio.gather(client.post(accept), client.post(accept))
            assert set(item.status_code for item in results) <= {200, 409}
            saved = next(item.json() for item in results if item.status_code == 200)
            assert saved["current_content"] == ORIGINAL.removesuffix("Doppelter Absatz.") + REPLACEMENT
            assert saved["version_count"] == 2
            assert (await client.post(accept)).json()["revision"] == saved["revision"]
            assert not (await client.get(writing.path)).json()["proposals"]
            with assistant.SessionLocal() as db:
                assert [(row.source, row.content) for row in db.query(DocumentVersion)] == [
                    ("ai", saved["current_content"]),
                ]
                row = db.get(DocumentProposal, proposal["id"])
                assert row.state == "accepted" and row.replacement == ""

    asyncio.run(run())


def test_stale_open_archived_foreign_and_invalid_positions(writing):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url="http://test") as client:
            assert (await client.get(writing.path, headers={"x-test-owner": "limited"})).status_code == 403
            assert (
                await client.post(writing.path, headers={"x-test-owner": "bob"}, json=writing.body)
            ).status_code == 404
            archived = writing.path.replace(writing.doc_id, writing.archived_id)
            assert (await client.post(archived, json=writing.body)).status_code == 404
            assert (await client.post(writing.path, json={**writing.body, "start": 1, "end": 3})).status_code == 422
            assert (await client.post(writing.path, json={**writing.body, "model": "changed"})).status_code == 409
            assert not writing.calls
            proposal = (await client.post(writing.path, json=writing.body)).json()
            route = f"{writing.path}/{proposal['id']}"
            with assistant.SessionLocal() as db:
                db.get(Document, writing.doc_id).current_content += "\nBearbeitet im anderen Tab."
                db.commit()
            assert (await client.post(route + "/accept")).status_code == 409
            assert (await client.get(writing.path)).json()["proposals"] == [proposal]
            assert (await client.post(writing.path, json=writing.body)).status_code == 409
            assert (await client.delete(route)).json() == {"state": "discarded"}
            assert (await client.delete(route)).json() == {"state": "discarded"}
            assert not (await client.get(writing.path)).json()["proposals"]
            assert len(writing.calls) == 1

    asyncio.run(run())


def test_draft_returns_preview_without_creating_document(writing):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url="http://test") as client:
            draft = "/api/myai/documents/drafts"
            response = await client.post(draft, json={**writing.model, "instruction": "Entwirf eine Einladung."})
            assert response.json() == {"content": REPLACEMENT}
            assert json.loads(writing.calls[0][0][1]["content"]) == {"instruction": "Entwirf eine Einladung."}
            response = await client.post(draft, json={**writing.model, "instruction": "Entwurf", "history": "secret"})
            assert response.status_code == 422 and len(writing.calls) == 1
            with assistant.SessionLocal() as db:
                assert db.query(Document).count() == 3
                assert db.query(DocumentProposal).count() == 0

    asyncio.run(run())


def test_saved_chat_draft_records_the_instruction_and_document_once(writing, monkeypatch):
    monkeypatch.setattr(document_routes, 'SessionLocal', assistant.SessionLocal)
    writing.app.include_router(document_routes.setup_document_routes(None))
    session_id = str(uuid4())
    with assistant.SessionLocal.begin() as db:
        db.add(
            Session(
                id=session_id,
                name='Synthetisches Gespräch',
                owner='alice',
                endpoint_url=writing.model['base_url'],
                model=writing.model['model'],
            )
        )
    instruction = 'Entwirf mir eine klare Einladung.'
    body = {
        'title': 'Einladung',
        'content': REPLACEMENT,
        'session_id': session_id,
        'language': 'markdown',
        'chat_draft': {'turn_id': str(uuid4()), 'instruction': instruction},
    }

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url='http://test') as client:
            denied = await client.post('/api/document', json=body, headers={'x-test-owner': 'bob'})
            assert denied.status_code == 404
            assert (await client.post('/api/document', json={**body, 'session_id': None})).status_code == 422
            created = await client.post('/api/document', json=body)
            assert created.status_code == 200, created.text
            replay = await client.post('/api/document', json=body)
            assert replay.json() == created.json()
            altered = {**body, 'chat_draft': {**body['chat_draft'], 'instruction': 'Ein anderer Auftrag.'}}
            assert (await client.post('/api/document', json=altered)).status_code == 409
        return created.json()['id']

    doc_id = asyncio.run(run())
    with assistant.SessionLocal() as db:
        assert db.query(Document).filter_by(session_id=session_id).count() == 1
        assert db.query(DocumentVersion).filter_by(document_id=doc_id).one().source == 'ai'
        messages = db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.timestamp).all()
        assert [(row.role, row.content) for row in messages] == [
            ('user', instruction),
            ('assistant', f'Das Dokument ist bereit. [Dokument öffnen](#document-{doc_id})'),
        ]
        assert not writing.calls
        request_id = messages[0].id

    # CA1: while the request is being replaced by an edited one, no other draft is written into the chat;
    # and once it lies in a stored version, its turn stays used up.
    from myai import chat_versions

    async def later(turn_id):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url='http://test') as client:
            draft = {**body, 'chat_draft': {'turn_id': turn_id, 'instruction': instruction}}
            return await client.post('/api/document', json=draft)

    started = chat_versions.start('alice', session_id, request_id)
    try:
        busy = asyncio.run(later(str(uuid4())))
        assert busy.status_code == 409 and busy.json()['detail'] == chat_versions.BUSY
        with assistant.SessionLocal.begin() as db:
            db.add(ChatMessage(id=str(uuid4()), session_id=session_id, role='user', content='Anders, bitte.'))
    finally:
        assert chat_versions.undo('alice', started) is False
    again = asyncio.run(later(body['chat_draft']['turn_id']))
    assert again.status_code == 409 and again.json()['detail'] == 'Der Schreibauftrag wurde bereits verarbeitet.'
    with assistant.SessionLocal() as db:
        assert db.get(ChatMessage, request_id) is None
        assert db.query(Document).filter_by(session_id=session_id).count() == 1


def test_removed_document_keeps_proposal_but_blocks_model_work_until_restored(writing):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url="http://test") as client:
            proposal = (await client.post(writing.path, json=writing.body)).json()
            with assistant.SessionLocal.begin() as db:
                db.get(Document, writing.doc_id).is_active = False

            assert (await client.get(writing.path)).status_code == 404
            assert (await client.post(writing.path, json=writing.body)).status_code == 404
            assert (await client.post(f"{writing.path}/{proposal['id']}/accept")).status_code == 404
            assert len(writing.calls) == 1

            with assistant.SessionLocal.begin() as db:
                db.get(Document, writing.doc_id).is_active = True
            assert (await client.get(writing.path)).json()["proposals"] == [proposal]

    asyncio.run(run())


def test_suggestions_apply_only_at_the_place_the_editor_shows(writing):
    # P2F: the editor follows a suggestion through later changes and names its
    # place in the current saved text; the server checks exactly that place and
    # never searches for the text. "Alle übernehmen" makes one version.
    text = "# Brief\n\nMontag geht nicht. Wir kommen am Montag.\n\nBis bald 🌳\n\nViele Grüße"

    def utf16(value, needle, after=0):
        at = value.index(needle, after)
        start = len(value[:at].encode("utf-16-le")) // 2
        return start, start + len(needle.encode("utf-16-le")) // 2

    with assistant.SessionLocal() as db:
        doc = db.get(Document, writing.other_id)
        doc.current_content = text
        db.commit()
        revision = document_revision(doc)

        def proposal(original, replacement, after=0):
            start, end = utf16(text, original, after)
            return collaboration.store_proposal(db, "alice", doc, revision, start, end, original, replacement).id

        first_monday = proposal("Montag", "Dienstag")
        second_monday = proposal("Montag", "Sonntag", text.index("am Montag"))
        greeting = proposal("Viele Grüße", "Herzliche Grüße")
        closing = proposal("Bis bald 🌳", "Bis Sonntag 🌳")
        overlapping = proposal("Grüße", "Grüßen")
    path = f"/api/myai/documents/{writing.other_id}/proposals"

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=writing.app), base_url="http://test") as client:
            # Another device deletes the first "Montag": its suggestion must not move to the second one.
            changed = text.replace("Montag geht nicht. ", "")
            with assistant.SessionLocal() as db:
                db.get(Document, writing.other_id).current_content = changed
                db.commit()
                now = document_revision(db.get(Document, writing.other_id))
            assert (await client.post(f"{path}/{first_monday}/accept")).status_code == 409
            assert (await client.post(f"{path}/{first_monday}/accept", json={})).status_code == 409
            # A place that does not hold the original, or an older text, is refused.
            start, end = utf16(changed, "Wir")
            wrong = {"expected_revision": now, "start": start, "end": end}
            assert (await client.post(f"{path}/{second_monday}/accept", json=wrong)).status_code == 409
            start, end = utf16(changed, "Montag")
            old = {"expected_revision": revision, "start": start, "end": end}
            assert (await client.post(f"{path}/{second_monday}/accept", json=old)).status_code == 409
            assert (await client.post(f"{path}/{second_monday}/accept", json={"start": 1})).status_code == 422
            # The place the editor followed it to is taken.
            taken = await client.post(
                f"{path}/{second_monday}/accept", json={"expected_revision": now, "start": start, "end": end}
            )
            assert taken.status_code == 200, taken.text
            after = taken.json()["current_content"]
            assert after.startswith("# Brief\n\nWir kommen am Sonntag.")

            items = [
                {"id": greeting, **dict(zip(("start", "end"), utf16(after, "Viele Grüße")))},
                {"id": closing, **dict(zip(("start", "end"), utf16(after, "Bis bald 🌳")))},
                {"id": overlapping, **dict(zip(("start", "end"), utf16(after, "Grüße")))},
                {"id": first_monday, "start": 0, "end": 6},
                {"id": "unknown", "start": 0, "end": 1},
            ]
            outdated = await client.post(f"{path}/accept-all", json={"items": items, "expected_revision": "0" * 64})
            assert outdated.status_code == 409
            together = await client.post(
                f"{path}/accept-all", json={"items": items, "expected_revision": taken.json()["revision"]}
            )
            assert together.status_code == 200, together.text
            result = together.json()
            assert set(result["accepted"]) == {greeting, closing}
            # One overlaps a suggestion taken before, one is not at its place, one never existed.
            assert set(result["skipped"]) == {overlapping, first_monday, "unknown"}
            content = result["document"]["current_content"]
            assert content == "# Brief\n\nWir kommen am Sonntag.\n\nBis Sonntag 🌳\n\nHerzliche Grüße"
            assert result["document"]["version_count"] == taken.json()["version_count"] + 1
            left = (await client.get(path)).json()["proposals"]
            assert {item["id"] for item in left} == {overlapping, first_monday}
            with assistant.SessionLocal() as db:
                summaries = [row.summary for row in db.query(DocumentVersion).filter_by(document_id=writing.other_id)]
                assert summaries == ["MyAI-Vorschlag übernommen", "MyAI-Vorschläge übernommen"]

    asyncio.run(run())
