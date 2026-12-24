import asyncio

import httpx
from fastapi import FastAPI, Request

from test_assistant_credentials import database
from myai import assistant
from myai.base.database import Document, DocumentVersion
from myai.api import document_routes


def test_document_routes_enforce_revoked_privilege(monkeypatch, database):
    Document.__table__.create(database)
    DocumentVersion.__table__.create(database)
    monkeypatch.setattr(document_routes, "SessionLocal", assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(Document(id="doc", owner="alice", title="Synthetic", current_content="private", version_count=1))
    db.add(DocumentVersion(id="version", document_id="doc", version_number=1, content="private", source="user"))
    db.commit()
    db.close()

    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {"can_use_documents": user != "alice_denied"}

    app.state.auth_manager = Auth()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.current_user = request.headers.get("x-user", "alice")
        request.state.api_token = request.headers.get("x-token") == "yes"
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/document/doc")).status_code == 200
            assert (await client.get("/api/document/doc", headers={"x-user": "bob"})).status_code == 404
            # Revocation applies to reads, writes, history and bulk operations.
            # Map the authenticated principal to Alice while denying the flag.
            app.state.auth_manager.get_privileges = lambda user: {"can_use_documents": False}
            for method, path, kwargs in [
                ("GET", "/api/document/doc", {}),
                ("PUT", "/api/document/doc", {"json": {"content": "changed"}}),
                ("GET", "/api/document/doc/versions", {}),
                ("POST", "/api/document/doc/archive", {}),
                ("GET", "/api/documents/library/removed", {}),
                ("POST", "/api/document/doc/restore-removed", {"json": {"expected_revision": "synthetic"}}),
                ("DELETE", "/api/document/doc/user-delete", {"json": {"expected_revision": "synthetic"}}),
                ("GET", "/api/documents/library", {}),
            ]:
                response = await client.request(method, path, **kwargs)
                assert response.status_code == 403, (path, response.text)
            app.state.auth_manager.get_privileges = lambda user: {"can_use_documents": True}
            assert (await client.get("/api/document/doc", headers={"x-token": "yes"})).status_code == 403
            assert (await client.get("/api/document/doc")).json()["current_content"] == "private"

    asyncio.run(exercise())
