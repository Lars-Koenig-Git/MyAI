import asyncio

import httpx
from fastapi import FastAPI, Request

from test_assistant_credentials import database
from myai import assistant
from myai.base.database import Document, DocumentProposal, DocumentVersion, Project, ProjectSource
from myai.api import document_routes


def test_library_archive_restore_clone_and_explicit_delete(monkeypatch, database):
    for model in (Document, DocumentVersion, DocumentProposal, Project, ProjectSource):  # P1: project files
        model.__table__.create(database)
    monkeypatch.setattr(document_routes, "SessionLocal", assistant.SessionLocal)

    with assistant.SessionLocal() as db:
        db.add(
            Document(
                id="source",
                owner="alice",
                title="Trip notes",
                language="markdown",
                current_content="# Trip\nPack a jacket.",
                version_count=1,
            )
        )
        db.add(
            DocumentVersion(
                id="source-v1", document_id="source", version_number=1, content="# Trip\nPack a jacket.", source="user"
            )
        )
        db.add(
            DocumentProposal(
                id="source-proposal",
                document_id="source",
                owner="alice",
                revision="old-revision",
                start=0,
                end=4,
                original="# Tr",
                replacement="# Trip",
            )
        )
        db.add(Document(id="foreign", owner="bob", title="Private", current_content="secret"))
        db.commit()

    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {"can_use_documents": user != "denied"}

    app.state.auth_manager = Auth()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.current_user = request.headers.get("x-user", "alice")
        request.state.api_token = False
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listing = await client.get("/api/documents/library")
            assert [doc["id"] for doc in listing.json()["documents"]] == ["source"]
            original = (await client.get("/api/document/source")).json()

            archived = await client.post("/api/document/source/archive?archived=true")
            assert archived.status_code == 200 and archived.json()["archived"] is True
            archived_doc = (await client.get("/api/document/source")).json()
            assert archived_doc["revision"] != original["revision"]
            assert archived_doc["current_content"] == original["current_content"]
            assert len((await client.get("/api/document/source/versions")).json()) == 1
            stale_archive_card = await client.request(
                "DELETE",
                "/api/document/source/user-delete",
                json={"expected_revision": original["revision"]},
            )
            assert stale_archive_card.status_code == 409
            assert (await client.get("/api/document/source")).json()["is_active"] is True
            assert (await client.get("/api/documents/library")).json()["total"] == 0
            archived_list = await client.get("/api/documents/library?archived=true")
            assert [doc["id"] for doc in archived_list.json()["documents"]] == ["source"]

            restored = await client.post("/api/document/source/archive?archived=false")
            assert restored.status_code == 200 and restored.json()["archived"] is False
            assert (await client.get("/api/documents/library")).json()["total"] == 1
            assert len((await client.get("/api/document/source/versions")).json()) == 1

            # Clones are new, owner-stamped documents with a fresh history.
            clone = await client.post(
                "/api/document",
                json={
                    "title": original["title"],
                    "language": original["language"],
                    "content": original["current_content"],
                },
            )
            assert clone.status_code == 200, clone.text
            cloned = clone.json()
            assert cloned["id"] != "source"
            assert cloned["title"] == "Trip notes"
            assert cloned["current_content"] == original["current_content"]
            assert cloned["version_count"] == 1

            # Existing internal editor callers use the plain DELETE route to
            # close transient docs; that path remains a recoverable soft delete.
            soft_deleted = await client.delete(f"/api/document/{cloned['id']}")
            assert soft_deleted.status_code == 200
            assert (await client.get(f"/api/document/{cloned['id']}")).json()["is_active"] is False
            assert len((await client.get(f"/api/document/{cloned['id']}/versions")).json()) == 1

            # A stale library card cannot remove edits saved after it loaded.
            source_revision = (await client.get("/api/document/source")).json()["revision"]
            with assistant.SessionLocal() as db:
                doc = db.get(Document, "source")
                doc.current_content = "# Changed in editor"
                db.commit()
            stale = await client.request(
                "DELETE", "/api/document/source/user-delete", json={"expected_revision": source_revision}
            )
            assert stale.status_code == 409
            # Laien-Klicktest D8: shown after „Löschen fehlgeschlagen:“, so plain German.
            assert stale.json()["detail"] == (
                "Das Dokument wurde inzwischen geändert. Bitte die Liste neu laden und es noch einmal versuchen."
            )
            current = (await client.get("/api/document/source")).json()
            assert current["current_content"] == "# Changed in editor" and current["is_active"] is True
            await client.post("/api/document/source/archive?archived=true")
            current = (await client.get("/api/document/source")).json()

            # Explicit library removal is revision-guarded and recoverable.
            denied = await client.delete("/api/document/foreign")
            assert denied.status_code == 404
            removed = await client.request(
                "DELETE", "/api/document/source/user-delete", json={"expected_revision": current["revision"]}
            )
            assert removed.status_code == 200
            assert removed.json() == {"status": "removed", "id": "source", "revision": removed.json()["revision"]}
            removed_doc = (await client.get("/api/document/source")).json()
            assert removed_doc["is_active"] is False
            assert removed_doc["current_content"] == "# Changed in editor"
            assert removed_doc["archived"] is True
            assert len((await client.get("/api/document/source/versions")).json()) == 1
            removed_listing = await client.get("/api/documents/library/removed")
            removed_docs = {doc["id"]: doc for doc in removed_listing.json()["documents"]}
            assert {"source", cloned["id"]} <= removed_docs.keys()
            stale_restore = await client.post(
                "/api/document/source/restore-removed",
                json={
                    "expected_revision": current["revision"] + "stale",
                },
            )
            assert stale_restore.status_code == 409 and stale_restore.json()["detail"].startswith("Das Dokument wurde")
            removed_revision = removed_docs["source"]["revision"]
            # „Rückgängig“ in the message after „Löschen“ restores with the revision the delete answered.
            assert removed.json()["revision"] == removed_revision
            restored_removed = await client.post(
                "/api/document/source/restore-removed",
                json={
                    "expected_revision": removed_revision,
                },
            )
            assert restored_removed.status_code == 200
            assert restored_removed.json()["revision"] == (await client.get("/api/document/source")).json()["revision"]
            recovered = (await client.get("/api/document/source")).json()
            assert recovered["is_active"] is True
            assert recovered["archived"] is True
            assert recovered["current_content"] == "# Changed in editor"
            assert len((await client.get("/api/document/source/versions")).json()) == 1
            remaining_removed = await client.get("/api/documents/library/removed")
            assert [doc["id"] for doc in remaining_removed.json()["documents"]] == [cloned["id"]]

            with assistant.SessionLocal() as db:
                assert db.get(Document, "source").is_active is True
                assert db.query(DocumentVersion).filter_by(document_id="source").count() == 1
                assert db.query(DocumentProposal).filter_by(document_id="source").count() == 1
                assert db.get(Document, cloned["id"]).owner == "alice"

            assert (
                await client.request(
                    "DELETE",
                    "/api/document/source/user-delete",
                    headers={"x-user": "denied"},
                    json={"expected_revision": current["revision"]},
                )
            ).status_code == 403
            assert (await client.get(f"/api/document/{cloned['id']}")).status_code == 200

    asyncio.run(exercise())


def test_versions_kept_by_hand_origin_and_empty_removed_documents(monkeypatch, database):
    # U5d: "Fassung merken" without a change adds no version, version times are
    # UTC, the origin chat is only named for documents MyAI wrote in a chat and
    # empty never-written documents do not fill the recovery list.
    from myai.base.database import Session as DbSession

    for model in (Document, DocumentVersion, DocumentProposal, Project, ProjectSource):  # P1: project files
        model.__table__.create(database)
    monkeypatch.setattr(document_routes, "SessionLocal", assistant.SessionLocal)
    with assistant.SessionLocal() as db:
        db.add(DbSession(id="chat", name="Erstelle eine Notiz", owner="alice", endpoint_url="", model=""))
        for identifier, source, session_id, content in (
            ("by-myai", "ai", "chat", "Von MyAI geschrieben."),
            ("by-hand", "user", "chat", "Selbst geschrieben."),
            ("empty", "user", "chat", ""),
            ("written", "user", None, "Text"),
        ):
            db.add(
                Document(
                    id=identifier,
                    owner="alice",
                    title=identifier,
                    language="markdown",
                    session_id=session_id,
                    current_content=content,
                    version_count=1,
                )
            )
            db.add(
                DocumentVersion(
                    id=identifier + "-v1",
                    document_id=identifier,
                    version_number=1,
                    content=content,
                    summary="Initial version",
                    source=source,
                )
            )
        db.commit()

    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.current_user = "alice"
        request.state.api_token = False
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listing = (await client.get("/api/documents/library")).json()["documents"]
            origin = {doc["id"]: doc["created_in_chat"] for doc in listing}
            assert origin == {"by-myai": True, "by-hand": False, "empty": False, "written": False}

            async def put(content, **extra):
                current = (await client.get("/api/document/written")).json()
                body = {"content": content, "expected_revision": current["revision"], **extra}
                response = await client.put("/api/document/written", json=body)
                assert response.status_code == 200, response.text
                return response.json()

            async def versions():
                return (await client.get("/api/document/written/versions?metadata_only=true")).json()

            # Keeping a version of the unchanged first text adds nothing.
            assert (await put("Text", force_version=True, summary="Saved version"))["version_count"] == 1
            assert [v["summary"] for v in await versions()] == ["Initial version"]
            # Typing creates one version; keeping it pins that version instead of copying it.
            assert (await put("Text mehr"))["version_count"] == 2
            assert (await put("Text mehr", force_version=True, summary="Saved version"))["version_count"] == 2
            assert (await put("Text mehr", force_version=True, summary="Saved version"))["version_count"] == 2
            rows = await versions()
            assert [(v["version_number"], v["summary"]) for v in rows] == [(2, "Saved version"), (1, "Initial version")]
            assert all(v["created_at"].endswith("Z") for v in rows)
            assert (await client.get("/api/document/written/version/2")).json()["created_at"].endswith("Z")
            # Later typing no longer overwrites the kept version.
            assert (await put("Text mehr und weiter"))["version_count"] == 3
            # A real change is still kept as a new version.
            assert (await put("Neuer Text", force_version=True, summary="Saved version"))["version_count"] == 4

            for identifier in ("empty", "by-hand"):
                assert (await client.delete(f"/api/document/{identifier}")).status_code == 200
            removed = (await client.get("/api/documents/library/removed")).json()["documents"]
            assert [doc["id"] for doc in removed] == ["by-hand"]

    asyncio.run(exercise())


def test_typing_makes_at_most_one_version_per_ten_minutes(monkeypatch, database):
    # P2F: automatic saving keeps one typing version for ten minutes from its
    # first change; closing ("Editing finished") ends it earlier.
    from datetime import datetime as real_datetime, timedelta, timezone

    for model in (Document, DocumentVersion, DocumentProposal, Project, ProjectSource):  # P1: project files
        model.__table__.create(database)
    monkeypatch.setattr(document_routes, "SessionLocal", assistant.SessionLocal)
    clock = {"now": real_datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)}

    class Clock(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"] if tz else clock["now"].replace(tzinfo=None)

    monkeypatch.setattr(document_routes, "datetime", Clock)
    with assistant.SessionLocal() as db:
        db.add(
            Document(
                id="typed", owner="alice", title="Brief", language="markdown", current_content="A", version_count=1
            )
        )
        db.add(DocumentVersion(id="typed-v1", document_id="typed", version_number=1, content="A", source="user"))
        db.commit()

    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.current_user = "alice"
        request.state.api_token = False
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

            async def put(content, minutes, **extra):
                clock["now"] = real_datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=minutes)
                current = (await client.get("/api/document/typed")).json()
                body = {"content": content, "expected_revision": current["revision"], **extra}
                response = await client.put("/api/document/typed", json=body)
                assert response.status_code == 200, response.text
                return response.json()["version_count"]

            assert await put("AB", 0) == 2
            # Pauses and more typing within ten minutes stay in the same version.
            assert await put("ABC", 3) == 2
            assert await put("ABCD", 9.5) == 2
            # After ten minutes the next change starts a new version.
            assert await put("ABCDE", 10.5) == 3
            assert await put("ABCDEF", 11) == 3
            # Closing ends the typing version; it keeps its text and needs no copy.
            assert await put("ABCDEF", 11.2, force_version=True, summary="Editing finished") == 3
            assert await put("ABCDEFG", 11.5) == 4
            rows = (await client.get("/api/document/typed/versions?metadata_only=true")).json()
            assert [(row["version_number"], row["summary"]) for row in rows] == [
                (4, "Manual edit"),
                (3, "Editing finished"),
                (2, "Manual edit"),
                (1, None),
            ]

    asyncio.run(exercise())
