import asyncio
import base64
from contextlib import nullcontext
import hashlib
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image

from test_assistant_credentials import database
from myai import role_images
from myai.api.gallery import gallery_routes


def _png_bytes():
    image = Image.new("RGB", (3, 2), (24, 80, 120))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body
        self.closed = False

    async def __aiter__(self):
        yield self.body

    async def aclose(self):
        self.closed = True


def _record(model="gpt-image-1"):
    return {
        "api": "openai-images",
        "provider": "openai",
        "model": model,
        "base_url": "https://api.example.test/v1",
        "key": "synthetic-key",
    }


def _together_record(model="Qwen/Qwen-Image"):
    return {
        "api": "together-images",
        "provider": "together",
        "model": model,
        "base_url": "https://api.together.xyz/v1",
        "key": "synthetic-together-key",
    }


def _create_gallery_tables(engine, core_db):
    core_db.GalleryAlbum.__table__.create(engine)
    core_db.GalleryImage.__table__.create(engine)


def test_image_role_uses_exact_record_and_persists_owner_metadata(monkeypatch, tmp_path, database):
    from myai.base import database as core_db

    _create_gallery_tables(database, core_db)
    monkeypatch.setattr(core_db, "SessionLocal", core_db.sessionmaker(bind=database))
    monkeypatch.setattr(role_images, "GENERATED_IMAGES_DIR", str(tmp_path / "images"))
    db = core_db.SessionLocal()
    try:
        db.add(
            core_db.Session(
                id="chat-a", owner="alice", name="Chat", endpoint_url="https://api.example.test/v1", model="gpt-image-1"
            )
        )
        db.commit()
    finally:
        db.close()
    calls = []

    async def fake_response(url, headers, payload):
        calls.append((url, headers, payload))
        return {"data": [{"b64_json": base64.b64encode(_png_bytes()).decode("ascii")}]}

    monkeypatch.setattr(role_images, "_response_json", fake_response)

    result = asyncio.run(role_images.generate_image("alice", _record(), "A small blue bird", "chat-a"))

    assert calls[0][0] == "https://api.example.test/v1/images/generations"
    assert calls[0][1]["Authorization"] == "Bearer synthetic-key"
    assert calls[0][2] == {
        "model": "gpt-image-1",
        "prompt": "A small blue bird",
        "n": 1,
        "size": "1024x1024",
        "quality": "medium",
    }
    assert result["image_url"] == f'/api/myai/assistant/images/by-id/{result["image_id"]}'
    assert result["image_model"] == "gpt-image-1"
    db = core_db.SessionLocal()
    try:
        row = db.query(core_db.GalleryImage).filter_by(id=result["image_id"]).one()
        assert (row.owner, row.session_id, row.prompt, row.model) == (
            "alice",
            "chat-a",
            "A small blue bird",
            "gpt-image-1",
        )
        assert row.width == 3 and row.height == 2
        assert (Path(tmp_path / "images" / row.filename)).is_file()
    finally:
        db.close()


def test_non_gpt_openai_image_model_requests_base64_only(monkeypatch, tmp_path, database):
    from myai.base import database as core_db

    _create_gallery_tables(database, core_db)
    monkeypatch.setattr(core_db, "SessionLocal", core_db.sessionmaker(bind=database))
    monkeypatch.setattr(role_images, "GENERATED_IMAGES_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(role_images, "_check_session_owner", lambda owner, session: None)
    calls = []

    async def fake_response(url, headers, payload):
        calls.append(payload)
        return {"data": [{"b64_json": base64.b64encode(_png_bytes()).decode("ascii")}]}

    monkeypatch.setattr(role_images, "_response_json", fake_response)

    asyncio.run(role_images.generate_image("alice", _record("dall-e-3"), "A mountain"))

    assert calls[0]["response_format"] == "b64_json"
    assert "quality" not in calls[0]


@pytest.mark.parametrize("model", ["Qwen/Qwen-Image", "openai/gpt-image-2"])
def test_together_uses_exact_record_and_together_payload(monkeypatch, tmp_path, model):
    original_client = httpx.AsyncClient
    requests = []

    async def handler(request):
        requests.append(request)
        body = json.dumps({"data": [{"b64_json": base64.b64encode(_png_bytes()).decode("ascii")}]}).encode()
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=_ResponseStream(body))

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        role_images.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs)
    )
    monkeypatch.setattr(role_images, "network_access", lambda url: nullcontext())
    monkeypatch.setattr(role_images, "_check_session_owner", lambda owner, session: None)
    saved = []
    monkeypatch.setattr(role_images, "_save_image", lambda *args, **kwargs: saved.append(args) or ("id", "a.png"))

    result = asyncio.run(role_images.generate_image("alice", _together_record(model), "A blue bird"))

    request = requests[0]
    assert str(request.url) == "https://api.together.xyz/v1/images/generations"
    assert request.headers["authorization"] == "Bearer synthetic-together-key"
    assert json.loads(request.content) == {
        "model": model,
        "prompt": "A blue bird",
        "n": 1,
        "response_format": "base64",
        "output_format": "png",
    }
    assert saved[0][1] is None
    assert result["image_quality"] == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"provider": "openai"},
        {"base_url": "https://api.together.ai/v1"},
        {"base_url": "http://api.together.xyz/v1"},
        {"base_url": "https://api.together.xyz.attacker.test/v1"},
        {"base_url": "https://api.together.xyz:444/v1"},
    ],
)
def test_together_rejects_mismatched_provider_or_endpoint(changes):
    with pytest.raises(role_images.ImageGenerationError):
        role_images._validate_record({**_together_record(), **changes})


def test_together_refuses_url_only_image_response(monkeypatch):
    monkeypatch.setattr(role_images, "_check_session_owner", lambda owner, session: None)

    async def response(url, headers, payload):
        return {"data": [{"url": "https://untrusted.example/image.png"}]}

    monkeypatch.setattr(role_images, "_response_json", response)
    with pytest.raises(role_images.ImageGenerationError):
        asyncio.run(role_images.generate_image("alice", _together_record(), "A tree"))


def test_cancelled_stream_closes_mock_transport_response(monkeypatch):
    original_client = httpx.AsyncClient
    started = asyncio.Event()

    class HangingStream(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b"never reached"

        async def aclose(self):
            self.closed = True

    stream = HangingStream()

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=stream)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        role_images.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs)
    )
    monkeypatch.setattr(role_images, "network_access", lambda url: nullcontext())

    async def run():
        task = asyncio.create_task(
            role_images._response_json("https://api.together.xyz/v1/images/generations", {}, {"prompt": "test"})
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed

    asyncio.run(run())


def test_image_role_rejects_unselected_protocol_and_remote_url_result(monkeypatch):
    async def should_not_call(*args, **kwargs):
        raise AssertionError("unsupported role must not start a request")

    monkeypatch.setattr(role_images, "_response_json", should_not_call)
    with pytest.raises(role_images.ImageGenerationError):
        asyncio.run(role_images.generate_image("alice", {**_record(), "api": "other"}, "A tree"))

    image_url_record = _record()
    monkeypatch.setattr(role_images, "_response_json", lambda *a, **k: None)

    async def url_response(*args, **kwargs):
        return {"data": [{"url": "https://untrusted.example/image.png"}]}

    monkeypatch.setattr(role_images, "_response_json", url_response)
    with pytest.raises(role_images.ImageGenerationError):
        asyncio.run(role_images.generate_image("alice", image_url_record, "A tree"))


def test_database_failure_removes_written_image(monkeypatch, tmp_path):
    from myai.base import database as core_db

    monkeypatch.setattr(role_images, "GENERATED_IMAGES_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(role_images, "_check_session_owner", lambda owner, session: None)

    class BrokenSession:
        def add(self, _row):
            pass

        def commit(self):
            raise RuntimeError("synthetic database failure")

        def close(self):
            pass

    monkeypatch.setattr(core_db, "SessionLocal", BrokenSession)

    async def fake_response(url, headers, payload):
        return {"data": [{"b64_json": base64.b64encode(_png_bytes()).decode("ascii")}]}

    monkeypatch.setattr(role_images, "_response_json", fake_response)

    with pytest.raises(RuntimeError):
        asyncio.run(role_images.generate_image("alice", _record(), "A small blue bird"))
    assert list((tmp_path / "images").glob("*")) == []


@pytest.fixture
def local_gallery(monkeypatch, tmp_path, database):
    from myai.base import database as core_db
    from myai.app import brain_json

    _create_gallery_tables(database, core_db)
    sessions = core_db.sessionmaker(bind=database)
    image_dir = tmp_path / "generated_images"
    image_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "SessionLocal", sessions)
    monkeypatch.setattr(gallery_routes, "GALLERY_IMAGE_DIR", image_dir)
    monkeypatch.setattr(brain_json, "_directory", None)
    monkeypatch.setattr(brain_json, "_codec", None)
    return sessions, image_dir


def test_assistant_image_route_requires_active_gallery_owner(local_gallery):
    from myai.base.database import GalleryImage

    sessions, image_dir = local_gallery
    image_path = image_dir / "legacy-photo.PNG"
    image_path.write_bytes(_png_bytes())
    untracked_path = image_dir / "orphan.png"
    untracked_path.write_bytes(_png_bytes())
    with sessions() as db:
        db.add(GalleryImage(id="image-a", filename=image_path.name, prompt="test", owner="alice"))
        db.commit()

    def request(owner, *, api_token=False, headers=None):
        return SimpleNamespace(state=SimpleNamespace(current_user=owner, api_token=api_token), headers=headers or {})

    with pytest.raises(Exception) as denied:
        role_images.serve_assistant_image(image_path.name, request("bob"))
    assert getattr(denied.value, "status_code", None) == 404
    with pytest.raises(Exception) as orphan:
        role_images.serve_assistant_image(untracked_path.name, request("alice"))
    assert getattr(orphan.value, "status_code", None) == 404
    for unauthenticated in (
        request(None),
        request("alice", api_token=True),
        request("alice", headers={gallery_routes.INTERNAL_TOOL_HEADER: "synthetic-token"}),
    ):
        with pytest.raises(Exception) as denied:
            role_images.serve_assistant_image(image_path.name, unauthenticated)
        assert getattr(denied.value, "status_code", None) == 401
    response = role_images.serve_assistant_image(image_path.name, request("alice"))
    assert response.body == _png_bytes()
    assert response.media_type == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"

    with sessions() as db:
        db.get(GalleryImage, "image-a").is_active = False
        db.commit()
    with pytest.raises(Exception) as deleted:
        role_images.serve_assistant_image(image_path.name, request("alice"))
    assert getattr(deleted.value, "status_code", None) == 404


def test_stable_id_route_resolves_local_protected_file_and_owner(local_gallery, gallery_client, monkeypatch):
    from myai.base.database import GalleryImage
    from myai.base.atomic_io import atomic_write_bytes
    from myai.app import brain_json

    sessions, directory = local_gallery
    brain_json.configure(directory.parent, b"h" * 32)
    ident = "b3dd170f-a2f0-4bf4-9033-9a64641839e7"
    path = directory / "different-local-name.png"
    atomic_write_bytes(path, _png_bytes())
    assert path.read_bytes().startswith(brain_json.MAGIC)
    with sessions.begin() as db:
        db.add(GalleryImage(id=ident, filename=path.name, owner="alice", prompt="test"))
    url = f"/api/myai/assistant/images/by-id/{ident}"
    assert gallery_client.get(url).status_code == 401
    assert gallery_client.get(url, headers={"x-test-owner": "bob"}).status_code == 404
    response = gallery_client.get(url, headers={"x-test-owner": "alice"})
    assert response.content == _png_bytes()
    assert response.headers["cache-control"] == "private, no-store"
    assert gallery_client.get(url.upper(), headers={"x-test-owner": "alice"}).status_code == 404
    monkeypatch.setattr(role_images, "MAX_IMAGE_BYTES", 1)
    assert gallery_client.get(url, headers={"x-test-owner": "alice"}).status_code == 503
    with sessions.begin() as db:
        db.get(GalleryImage, ident).is_active = False
    assert gallery_client.get(url, headers={"x-test-owner": "alice"}).status_code == 404


@pytest.fixture
def gallery_client(local_gallery):
    app = FastAPI()
    app.include_router(gallery_routes.setup_gallery_routes())
    app.include_router(role_images.router)

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        request.state.current_user = request.headers.get("x-test-owner")
        return await call_next(request)

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_protected_gallery_upload_and_download(local_gallery, gallery_client):
    from myai.base.database import GalleryImage
    from myai.app import brain_json

    sessions, image_dir = local_gallery
    brain_json.configure(image_dir.parent, b"g" * 32)
    client = gallery_client
    alice = {"x-test-owner": "alice"}
    bob = {"x-test-owner": "bob"}
    photo = _png_bytes()
    upload = {"file": ("Synthetic.png", photo, "application/octet-stream")}

    assert client.post("/api/gallery/upload", files=upload).status_code == 401
    for filename, data in (
        ("wrong.jpg", photo),
        ("bad.png", b"<svg />"),
        ("truncated.png", photo[:22]),
        ("unsupported.mp4", photo),
    ):
        response = client.post("/api/gallery/upload", headers=alice, files={"file": (filename, data)})
        assert response.status_code == 415, response.text
    assert list(image_dir.iterdir()) == []

    album = client.post("/api/gallery/albums", headers=alice, json={"name": "Synthetic album"}).json()
    album_id = album["id"]
    response = client.post("/api/gallery/upload", headers=alice, data={"album_id": album_id}, files=upload)
    result = response.raise_for_status().json()
    image_id = result["id"]
    path = image_dir / result["filename"]
    assert path.read_bytes().startswith(brain_json.MAGIC)
    with sessions() as db:
        row = db.get(GalleryImage, image_id)
        assert (row.file_hash, row.file_size, row.album_id) == (hashlib.sha256(photo).hexdigest(), len(photo), album_id)
    assert client.post("/api/gallery/upload", headers=alice, files=upload).json()["duplicate"]
    assert client.post("/api/gallery/upload", headers=bob, data={"album_id": album_id}, files=upload).status_code == 404

    items = client.get("/api/gallery/library", headers=alice).raise_for_status().json()["items"]
    assert [item["id"] for item in items] == [image_id]
    assert client.get("/api/gallery/library", headers=bob).raise_for_status().json()["items"] == []
    url = "/api/myai/assistant/images/" + path.name
    response = client.get(url, headers=alice).raise_for_status()
    assert response.content == photo
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert client.get(url, headers=bob).status_code == 404
    assert client.patch(f"/api/gallery/{image_id}", headers=bob, json={"favorite": True}).status_code == 404
    client.patch(f"/api/gallery/{image_id}", headers=alice, json={"favorite": True}).raise_for_status()
    assert client.delete(f"/api/gallery/{image_id}", headers=bob).status_code == 404

    path.write_bytes(photo)
    assert client.get(url, headers=alice).status_code == 503
    client.delete(f"/api/gallery/{image_id}", headers=alice).raise_for_status()
    assert not path.exists()
    assert client.get(url, headers=alice).status_code == 404


def test_gallery_upload_cleans_file_on_failed_db_commit(local_gallery, gallery_client, monkeypatch):
    from myai.base.database import GalleryImage
    from sqlalchemy.orm import Session, sessionmaker

    class FailedCommit(Session):
        def commit(self):
            raise RuntimeError("synthetic DB failure")

    sessions, image_dir = local_gallery
    monkeypatch.setattr(gallery_routes, "SessionLocal", sessionmaker(bind=sessions.kw["bind"], class_=FailedCommit))
    response = gallery_client.post(
        "/api/gallery/upload", headers={"x-test-owner": "alice"}, files={"file": ("Synthetic.png", _png_bytes())}
    )
    assert response.status_code == 500
    assert list(image_dir.iterdir()) == []
    with sessions() as db:
        assert db.query(GalleryImage).count() == 0


def test_gallery_upload_uses_device_attachment_limit(local_gallery, gallery_client):
    from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES

    photo = _png_bytes().ljust(MAX_ATTACHMENT_BYTES, b"\0")
    headers = {"x-test-owner": "alice"}
    rejected = gallery_client.post(
        "/api/gallery/upload", headers=headers, files={"file": ("Synthetic.png", photo + b"\0")}
    )
    assert rejected.status_code == 413
    accepted = gallery_client.post("/api/gallery/upload", headers=headers, files={"file": ("Synthetic.png", photo)})
    assert accepted.raise_for_status().json()["ok"]


def test_gallery_legacy_links_remain_owner_scoped(local_gallery, gallery_client):
    from myai.base.database import GalleryAlbum, GalleryImage, Session

    sessions, _ = local_gallery
    with sessions() as db:
        db.add_all(
            [
                Session(
                    id="foreign-chat", owner="bob", name="Foreign chat", endpoint_url="synthetic", model="synthetic"
                ),
                GalleryAlbum(id="album-a", owner="alice", name="Album A", cover_id="inactive"),
                GalleryImage(
                    id="photo-a", owner="alice", filename="my-photo.png", album_id="album-a", session_id="foreign-chat"
                ),
                GalleryImage(
                    id="inactive", owner="alice", filename="inactive.png", album_id="album-a", is_active=False
                ),
                GalleryImage(id="foreign", owner="bob", filename="foreign.png", album_id="album-a"),
            ]
        )
        db.commit()
    headers = {"x-test-owner": "alice"}
    photo = gallery_client.get("/api/gallery/photo-a", headers=headers).raise_for_status().json()
    assert photo["session_name"] is None and photo["session_id"] is None
    library = gallery_client.get("/api/gallery/library", headers=headers).raise_for_status().json()
    assert library["items"] == [photo]
    patched = (
        gallery_client.patch("/api/gallery/photo-a", headers=headers, json={"favorite": True}).raise_for_status().json()
    )
    assert patched["session_name"] is None and patched["session_id"] is None
    (album,) = gallery_client.get("/api/gallery/albums", headers=headers).raise_for_status().json()["albums"]
    assert (album["count"], album["cover_url"]) == (1, "/api/generated-image/my-photo.png")
    assert gallery_client.delete("/api/gallery/albums/album-a", headers=headers).status_code == 409
    with sessions() as db:
        assert db.get(GalleryAlbum, "album-a") is not None
        assert all(row.album_id == "album-a" for row in db.query(GalleryImage).all())
