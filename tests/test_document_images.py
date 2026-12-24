"""Pictures in documents: cleaning, storing and who may see them (synthetic data only)."""

import builtins
from io import BytesIO
from pathlib import Path
import re
import struct
from types import SimpleNamespace
import zlib

import pytest
from test_assistant_credentials import database  # noqa: F401  synthetic imports and database fixture
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image

from myai import document_images
from myai.app.boundary import DemoBoundary
from myai.image_clean import ImageError, clean_image

ROOT = Path(__file__).resolve().parents[1]
OTHER_SITE = {"origin": "http://evil.example"}


def _exif():
    exif = Image.Exif()
    exif[0x0112] = 6  # turned: the phone was held upright
    exif[0x010F] = "Fiktive Kamera"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2] = "N", (52.0, 31.0, 12.0)
    gps[3], gps[4] = "E", (13.0, 24.0, 36.0)
    return exif.tobytes()


def _picture(fmt, size=(48, 32), **options):
    image = Image.new("RGB", size, (30, 120, 200))
    for x in range(size[0] // 2):
        image.putpixel((x, 3), (250, 200, 0))
    output = BytesIO()
    image.save(output, fmt, **options)
    return output.getvalue()


def _pixels(data):
    with Image.open(BytesIO(data)) as image:
        return image.convert("RGB").tobytes()


def _png_chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


# ---------------------------------------------------------------------------
# Cleaning


def test_photo_loses_place_and_camera_data_but_stays_upright():
    photo = _picture("JPEG", exif=_exif(), quality=95)
    assert Image.open(BytesIO(photo)).getexif().get_ifd(0x8825)
    hidden = photo[:2] + b"\xff\xfe\x00\x1b<script>alert(1)</script>" + photo[2:] + b"PK\x03\x04<html>zip</html>"
    cleaned = clean_image(hidden)
    data = cleaned["data"]
    assert (cleaned["mime"], cleaned["width"], cleaned["height"]) == ("image/jpeg", 48, 32)
    exif = Image.open(BytesIO(data)).getexif()
    assert dict(exif) == {0x0112: 6}
    assert not exif.get_ifd(0x8825)
    for leftover in (b"Fiktive Kamera", b"<script", b"PK\x03\x04", b"<html"):
        assert leftover not in data
    assert data.endswith(b"\xff\xd9")
    assert _pixels(data) == _pixels(photo)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_png_and_webp_keep_pixels_and_lose_metadata(fmt):
    original = _picture(fmt, exif=_exif(), **({"lossless": True} if fmt == "WEBP" else {}))
    if fmt == "PNG":
        # A text chunk with markup and a page appended after the end.
        end = original.rindex(b"IEND") - 4
        original = original[:end] + _png_chunk(b"tEXt", b"Comment\x00<html>secret</html>") + original[end:]
        original += b"<html><script>alert(1)</script></html>"
    data = clean_image(original)["data"]
    assert _pixels(data) == _pixels(original)
    assert b"<html" not in data and b"script" not in data and b"Exif" not in data and b"eXIf" not in data
    assert not Image.open(BytesIO(data)).getexif()


def test_animated_gif_keeps_frames_and_loses_comments():
    frames = [Image.new("RGB", (10, 10), colour) for colour in ((255, 0, 0), (0, 0, 255))]
    output = BytesIO()
    frames[0].save(
        output, "GIF", save_all=True, append_images=frames[1:], loop=0, duration=80, comment=b"<b>geheim</b>"
    )
    data = clean_image(output.getvalue() + b"<html>")["data"]
    with Image.open(BytesIO(data)) as image:
        assert (image.n_frames, image.info.get("loop"), image.info.get("comment")) == (2, 0, None)
    assert b"geheim" not in data and data.endswith(b";")


@pytest.mark.parametrize(
    "data,message",
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "Nur Bilder"),
        (b"<html><body>Kein Bild</body></html>", "Nur Bilder"),
        (b"%PDF-1.7", "Nur Bilder"),
        (b"", "kein lesbares Bild"),
        (b"\x89PNG\r\n\x1a\n", "kein lesbares Bild"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "kein lesbares Bild"),
        (b"GIF89a\x01\x00\x01\x00\x00\x00\x00", "kein lesbares Bild"),
    ],
)
def test_other_files_and_broken_pictures_are_refused(data, message):
    with pytest.raises(ImageError, match=message):
        clean_image(data)


def test_truncated_and_huge_pictures_are_refused():
    png = _picture("PNG")
    with pytest.raises(ImageError):
        clean_image(png[: len(png) - 20])
    huge = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 30000, 30000, 8, 2, 0, 0, 0))
    huge += _png_chunk(b"IDAT", zlib.compress(b"\x00")) + _png_chunk(b"IEND", b"")
    with pytest.raises(ImageError, match="zu viele Bildpunkte"):
        clean_image(huge)


def test_cleaning_works_without_pillow_as_in_the_android_app(monkeypatch):
    real_import = builtins.__import__

    def no_pillow(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Pillow is not packaged on Android")
        return real_import(name, *args, **kwargs)

    photo = _picture("JPEG", exif=_exif())
    monkeypatch.setattr(builtins, "__import__", no_pillow)
    data = clean_image(photo)["data"]
    monkeypatch.undo()
    assert not Image.open(BytesIO(data)).getexif().get_ifd(0x8825)


@pytest.fixture
def without_pillow(monkeypatch):
    real_import = builtins.__import__

    def no_pillow(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Pillow is not packaged on Android")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pillow)


def _png_with(*chunks, size=(1, 1)):
    head = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", *size, 8, 2, 0, 0, 0))
    pixels = _png_chunk(b"IDAT", zlib.compress(b"\x00" + b"\x10\x20\x30" * size[0]))
    return b"\x89PNG\r\n\x1a\n" + head + b"".join(chunks) + pixels + _png_chunk(b"IEND", b"")


def _gif_with(*blocks, frame=(0, 0, 1, 1)):
    head = b"GIF89a" + struct.pack("<HHBBB", 10, 10, 0x80, 0, 0) + b"\x00\x00\x00\xff\xff\xff"
    image = b"\x2c" + struct.pack("<HHHHB", *frame, 0) + b"\x02\x02\x44\x01\x00"
    return head + b"".join(blocks) + image + b"\x3b"


def _riff(*chunks):
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _webp_chunk(kind, body):
    return kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")


def _vp8l(width, height):
    bits = (width - 1) | ((height - 1) << 14)
    return _webp_chunk(b"VP8L", b"\x2f" + bits.to_bytes(4, "little") + b"\x00" * 4)


def _animated_webp(frame_size, inner):
    canvas = _webp_chunk(b"VP8X", bytes((0x02, 0, 0, 0)) + (9).to_bytes(3, "little") * 2)
    header = (
        (0).to_bytes(6, "little")
        + (frame_size[0] - 1).to_bytes(3, "little")
        + (frame_size[1] - 1).to_bytes(3, "little")
    )
    return _riff(canvas, _webp_chunk(b"ANIM", b"\x00" * 6), _webp_chunk(b"ANMF", header + b"\x64\x00\x00\x00" + inner))


@pytest.mark.parametrize(
    "picture",
    [
        # 7000 × 6000 = 42 million picture points: above the 40 million limit.
        _png_with(size=(7000, 6000)),
        # A small canvas with one huge frame, in each format.
        _gif_with(frame=(0, 0, 9000, 9000)),
        _gif_with(frame=(19990, 0, 20, 1)),
        _png_with(
            _png_chunk(b"acTL", struct.pack(">II", 1, 0)),
            _png_chunk(b"fcTL", struct.pack(">IIIIIHHBB", 0, 9000, 9000, 0, 0, 1, 10, 0, 0)),
        ),
        _animated_webp((9000, 9000), _vp8l(1, 1)),
        _animated_webp((10, 10), _vp8l(9000, 9000)),
        _riff(_webp_chunk(b"VP8X", b"\x00" * 4 + (9).to_bytes(3, "little") * 2), _vp8l(9000, 9000)),
    ],
)
def test_picture_points_are_limited_for_every_frame_without_pillow(without_pillow, picture):
    with pytest.raises(ImageError, match="zu viele Bildpunkte"):
        clean_image(picture)


def test_hidden_data_in_colour_profiles_and_animation_blocks_is_left_out(without_pillow):
    secret = b"GEHEIMNIS-im-Bild"
    photo = _picture("JPEG")
    icc = b"\xff\xe2" + struct.pack(">H", 2 + 14 + len(secret)) + b"ICC_PROFILE\x00\x01\x01" + secret
    adobe = b"\xff\xee" + struct.pack(">H", 2 + 12 + len(secret)) + b"Adobe\x00\x64\x00\x00\x00\x00\x01" + secret
    assert secret not in clean_image(photo[:2] + icc + adobe + photo[2:])["data"]
    png = _png_with(_png_chunk(b"iCCP", b"Profil\x00\x00" + zlib.compress(secret)))
    assert b"iCCP" not in clean_image(png)["data"]
    loop = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    stuffed = b"\x21\xff\x0bNETSCAPE2.0\x14\x01\x00\x00" + secret + b"\x00"
    timing = b"\x21\xf9\x04\x00\x0a\x00\x00\x00"
    long_timing = b"\x21\xf9\x15\x00\x0a\x00\x00" + secret + b"\x00"
    gif = clean_image(_gif_with(loop, stuffed, timing, long_timing))["data"]
    assert loop in gif and timing in gif and secret not in gif
    webp = clean_image(_animated_webp((10, 10), _vp8l(10, 10) + _webp_chunk(b"XYZW", secret)))["data"]
    assert secret not in webp and b"VP8L" in webp
    assert struct.unpack("<I", webp[4:8])[0] == len(webp) - 8


def test_heic_photos_get_a_plain_reason():
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 40
    with pytest.raises(ImageError, match="Dieses Fotoformat kann MyAI noch nicht einfügen"):
        clean_image(heic)


# ---------------------------------------------------------------------------
# Storing and access through the routes


@pytest.fixture
def pictures(tmp_path, monkeypatch, database):
    from myai.base import database as core_db
    from myai.app import brain_json
    from myai.api.gallery import gallery_routes
    from myai.api import upload_routes
    from myai.engine.upload_handler import UploadHandler

    core_db.GalleryAlbum.__table__.create(database)
    core_db.GalleryImage.__table__.create(database)
    sessions = core_db.sessionmaker(bind=database)
    gallery_dir = tmp_path / "generated_images"
    gallery_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "SessionLocal", sessions)
    monkeypatch.setattr(gallery_routes, "GALLERY_IMAGE_DIR", gallery_dir)
    monkeypatch.setattr(brain_json, "_directory", None)
    monkeypatch.setattr(brain_json, "_codec", None)
    brain_json.configure(tmp_path, b"p" * 32)
    handler = UploadHandler(str(tmp_path), str(tmp_path / "uploads"))
    handler.file_detector = None

    app = FastAPI()
    app.state.upload_handler = handler
    app.state.auth_manager = SimpleNamespace(
        is_configured=True, is_admin=lambda user: False, get_privileges=lambda user: {}
    )
    app.include_router(document_images.router)
    # The upload routes are added to a module-level router; use a fresh one per test.
    monkeypatch.setattr(upload_routes, "router", APIRouter(prefix="/api/upload"))
    app.include_router(upload_routes.setup_upload_routes(handler))

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        request.state.current_user = request.headers.get("x-test-owner")
        return await call_next(request)

    app.add_middleware(DemoBoundary)
    monkeypatch.setenv("APP_PORT", "8765")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("LOCALHOST_BYPASS", "false")
    with TestClient(app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False) as client:
        yield SimpleNamespace(client=client, handler=handler, sessions=sessions, gallery_dir=gallery_dir, root=tmp_path)


ALICE = {"x-test-owner": "alice"}
BOB = {"x-test-owner": "bob"}


def _upload(pictures, data, headers=ALICE, name="IMG_0001.jpg"):
    return pictures.client.post(
        "/api/myai/documents/images", headers=headers, files={"file": (name, data, "image/jpeg")}
    )


def test_upload_stores_the_cleaned_picture_encrypted_for_the_person_only(pictures):
    from myai.base.atomic_io import read_file_bytes
    from myai.app import brain_json
    from myai.app.device_document_records import _LOCAL
    from myai.app.device_document_references import canonical_ref, content_ids
    from myai.app.device_upload_store import DeviceUploadStore
    from myai.engine.upload_handler import reserve_upload_references

    photo = _picture("JPEG", exif=_exif())
    response = _upload(pictures, photo)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert re.fullmatch(r"/api/upload/[0-9a-f]{32}\.jpg", saved["url"])
    assert (saved["mime"], saved["width"], saved["height"]) == ("image/jpeg", 48, 32)
    ident = saved["id"]
    row = pictures.handler.get_upload_info(ident)
    stored = Path(row["path"])
    assert stored.read_bytes().startswith(brain_json.MAGIC), "kept encrypted like the other files"
    data = read_file_bytes(stored, limit=10 * 1024 * 1024)
    assert not Image.open(BytesIO(data)).getexif().get_ifd(0x8825)

    # Shown to the person, as a picture that a browser cannot read as a page.
    shown = pictures.client.get(saved["url"], headers=ALICE)
    assert shown.status_code == 200 and shown.content == data
    assert shown.headers["content-type"] == "image/jpeg"
    assert shown.headers["x-content-type-options"] == "nosniff"
    # Nobody else sees it or can put it into their own document.
    assert pictures.client.get(saved["url"], headers=BOB).status_code == 404
    # Not even an admin of this installation sees another person's picture.
    pictures.client.app.state.auth_manager.is_admin = lambda user: user == "bob"
    assert pictures.client.get(saved["url"], headers=BOB).status_code == 404
    pictures.client.app.state.auth_manager.is_admin = lambda user: False
    assert pictures.client.get(saved["url"]).status_code == 403
    text = f"![Boot]({saved['url']})"
    assert reserve_upload_references(pictures.handler, "bob", text) == ident
    assert reserve_upload_references(pictures.handler, "alice", text) is None

    # The device sync and the backup take the picture with the document.
    assert content_ids(text, _LOCAL) == {ident}
    ref = DeviceUploadStore(pictures.handler).document_reference("alice", ident)
    assert canonical_ref(ref)["checksum_sha256"] == row["hash"]
    assert DeviceUploadStore(pictures.handler).document_reference("bob", ident) is None

    # The same picture again is the same file.
    assert _upload(pictures, photo).json()["id"] == ident


def test_upload_refuses_strangers_other_sites_and_other_files(pictures):
    photo = _picture("PNG")
    assert _upload(pictures, photo, headers={}).status_code == 401
    other_site = pictures.client.post(
        "/api/myai/documents/images", headers={**ALICE, **OTHER_SITE}, files={"file": ("a.png", photo)}
    )
    assert (other_site.status_code, other_site.json()["error"]) == (403, "SAME_ORIGIN_REQUIRED")
    cross = pictures.client.post(
        "/api/myai/documents/images",
        headers={**ALICE, "sec-fetch-site": "cross-site"},
        files={"file": ("a.png", photo)},
    )
    assert cross.status_code == 403
    svg = _upload(pictures, b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', name="bild.png")
    assert svg.status_code == 415 and "PNG, JPEG, WebP oder GIF" in svg.json()["detail"]
    assert _upload(pictures, b"\x89PNG\r\n\x1a\n" + b"\x00" * (10 * 1024 * 1024)).status_code == 413
    assert (
        pictures.client.post("/api/myai/documents/images", headers=ALICE, files={"other": ("a.png", photo)}).status_code
        == 400
    )
    # The sent name is only the name to show (a Vorhaben's „Dateien“): no path leaves the upload folder, no folder is kept.
    saved = _upload(pictures, photo, name="../../etc/passwd.png").json()
    row = pictures.handler.get_upload_info(saved["id"])
    assert Path(row["path"]).resolve().is_relative_to((pictures.root / "uploads").resolve())
    assert "passwd" not in row["path"] and "etc" not in row["original_name"]
    assert row["original_name"] == "passwd.png" and re.fullmatch(r"[0-9a-f]{32}\.png", Path(row["path"]).name)
    named = _upload(pictures, _picture("PNG", size=(40, 30)), name="Anzeige Café Lindner 15.12.").json()
    assert pictures.handler.get_upload_info(named["id"])["original_name"] == "Anzeige Café Lindner 15.12.png"
    # Only the two routes are open; nothing else under the picture path.
    assert pictures.client.post("/api/myai/documents/images/../../upload", headers=ALICE).status_code in {404, 405, 503}
    assert pictures.client.get("/api/myai/documents/images", headers=ALICE).status_code == 503


def test_gallery_picture_is_copied_for_its_owner_only(pictures):
    from myai.base.atomic_io import atomic_write_bytes
    from myai.base.database import GalleryImage

    photo = _picture("JPEG", exif=_exif())
    gallery_id = "0f6b7a9e-4b7a-4c55-9a51-6a3c1fbd2b10"
    atomic_write_bytes(pictures.gallery_dir / "urlaub.jpg", photo)
    with pictures.sessions.begin() as db:
        db.add(GalleryImage(id=gallery_id, filename="urlaub.jpg", owner="alice", prompt="Urlaub"))
    url = "/api/myai/documents/images/from-gallery"
    assert pictures.client.post(url, headers=BOB, json={"id": gallery_id}).status_code == 404
    assert pictures.client.post(url, json={"id": gallery_id}).status_code == 401
    assert pictures.client.post(url, headers={**ALICE, **OTHER_SITE}, json={"id": gallery_id}).status_code == 403
    for bad in ("../urlaub.jpg", "urlaub.jpg", gallery_id.upper()):
        assert pictures.client.post(url, headers=ALICE, json={"id": bad}).status_code == 404
    response = pictures.client.post(url, headers=ALICE, json={"id": gallery_id})
    assert response.status_code == 200, response.text
    copied = pictures.client.get(response.json()["url"], headers=ALICE)
    assert copied.status_code == 200, (copied.text, response.json())
    copied = copied.content
    assert not Image.open(BytesIO(copied)).getexif().get_ifd(0x8825)
    assert pictures.client.get(response.json()["url"], headers=BOB).status_code == 404


def test_the_adobe_block_keeps_no_free_bytes_and_appears_once(without_pillow):
    photo = _picture("JPEG")
    block = b"\xff\xee\x00\x0e" + b"AdobeSECRET7"
    clean = clean_image(photo[:2] + block + block + photo[2:])["data"]
    assert b"SECRET" not in clean
    assert clean.count(b"\xff\xee") == 1
    assert b"\xff\xee\x00\x0eAdobe\x00\x64\x00\x00\x00\x00" in clean


@pytest.mark.parametrize("kind", ["script", "worker", "serviceworker"])
def test_nothing_stored_ever_runs_as_a_script_of_the_page(pictures, kind):
    """MyAI's own scripts lie under /static; the Terminal makes this more than a matter of tidiness."""
    url = "/api/upload/" + "a" * 32
    refused = pictures.client.get(url, headers={**ALICE, "sec-fetch-dest": kind})
    assert refused.status_code == 403 and refused.json() == {"error": "NO_SCRIPT"}
    assert pictures.client.get(url, headers={**ALICE, "sec-fetch-dest": "image"}).status_code != 403


def test_the_checked_files_of_an_add_on_still_load_as_scripts(pictures):
    script = {**ALICE, "sec-fetch-dest": "script"}
    own = pictures.client.get("/api/myai/extensions/beispiel/web/1/start.js", headers=script)
    assert own.status_code == 404  # let through; this small app has no add-ons
    for path in ("/api/myai/extensions/beispiel/data", "/api/myai/extensions/beispiel/web/1/../../data"):
        assert pictures.client.get(path, headers=script).json() == {"error": "NO_SCRIPT"}


def test_the_speech_detection_of_myai_still_loads_as_a_script(pictures):
    script = {**ALICE, "sec-fetch-dest": "script"}
    for name in ("ort.wasm.min.mjs", "ort-wasm-simd-threaded.mjs"):
        loaded = pictures.client.get(f"/api/myai/voice/vad/{name}", headers=script)
        assert b"NO_SCRIPT" not in loaded.content
    other = pictures.client.get("/api/myai/voice/vad/other.mjs", headers=script)
    assert other.json() == {"error": "NO_SCRIPT"}
