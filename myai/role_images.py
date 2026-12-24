"""Explicit OpenAI Images API execution for the assistant's image role."""

from __future__ import annotations

import asyncio
import base64
import binascii
from io import BytesIO
import hashlib
import json
import re
import uuid
import warnings
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request

from myai.base.atomic_io import atomic_write_bytes
from myai.app.network import network_access
from myai.engine.constants import GENERATED_IMAGES_DIR


router = APIRouter()

MAX_PROMPT_CHARS = 16_000
MAX_RESPONSE_BYTES = 24 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
_MODEL_RE = re.compile(r"^[^\x00-\x20\x7f]{1,120}$")
_ALLOWED_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


class ImageGenerationError(Exception):
    """A safe-to-display failure from the selected image model."""


def _image_runtime():
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as exc:
        raise ImageGenerationError(
            "Bildgenerierung ist auf diesem Gerät nicht verfügbar: Bildverarbeitung fehlt."
        ) from exc
    return Image, UnidentifiedImageError


def _validate_record(record: dict) -> tuple[str, str, dict[str, str]]:
    if not isinstance(record, dict) or record.get("api") not in {"openai-images", "together-images"}:
        raise ImageGenerationError("Diese Bildschnittstelle wird nicht unterstützt.")
    api = record["api"]
    provider = record.get("provider")
    model = record.get("model")
    base_url = record.get("base_url")
    key = record.get("key")
    if (
        not isinstance(provider, str)
        or not provider
        or not isinstance(model, str)
        or not _MODEL_RE.fullmatch(model)
        or not isinstance(base_url, str)
        or not base_url
        or not isinstance(key, str)
        or len(key) > 8192
        or any(ord(char) < 32 or ord(char) == 127 for char in key)
    ):
        raise ImageGenerationError("Die ausgewählte Bildverbindung ist ungültig.")

    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ImageGenerationError("Die ausgewählte Bildverbindung ist ungültig.")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ImageGenerationError("Bildverbindungen über das Internet benötigen HTTPS.")

    if api == "together-images":
        # Together records use the existing Together key and its original API
        # origin. Do not let a stored provider label route the key elsewhere.
        if (
            provider != "together"
            or parsed.scheme != "https"
            or parsed.hostname != "api.together.xyz"
            or parsed.port is not None
            or parsed.path.rstrip("/") != "/v1"
        ):
            raise ImageGenerationError("Die ausgewählte Bildverbindung ist ungültig.")

    endpoint = base_url.rstrip("/") + "/images/generations"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return endpoint, model, headers


def _image_bytes(encoded: str) -> tuple[bytes, str, int, int]:
    if not isinstance(encoded, str) or not encoded or len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
        raise ImageGenerationError("Das Modell hat ein ungültiges oder zu großes Bild geliefert.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ImageGenerationError("Das Modell hat ein ungültiges Bild geliefert.") from None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ImageGenerationError("Das Modellbild überschreitet die erlaubte Größe.")

    Image, UnidentifiedImageError = _image_runtime()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(BytesIO(raw))
            image_format = image.format
            width, height = image.size
            if image_format not in _ALLOWED_FORMATS or width < 1 or height < 1 or width * height > MAX_IMAGE_PIXELS:
                raise ImageGenerationError("Das Modell hat kein unterstütztes Rasterbild geliefert.")
            image.verify()
            image = Image.open(BytesIO(raw))
            image.load()
            # Re-encode to a clean PNG and discard untrusted metadata.
            clean = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            output = BytesIO()
            clean.save(output, format="PNG", optimize=False)
            result = output.getvalue()
            if not result or len(result) > MAX_IMAGE_BYTES:
                raise ImageGenerationError("Das Modellbild überschreitet die erlaubte Größe.")
            return result, ".png", width, height
    except ImageGenerationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ImageGenerationError("Das Modell hat ein ungültiges Rasterbild geliefert.") from None


async def _response_json(url: str, headers: dict[str, str], payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(connect=20.0, read=300.0, write=30.0, pool=20.0),
        ) as client:
            # Scope network access to the one stored provider origin and keep
            # DNS resolution/connect checks active for the lifetime of the call.
            with network_access(url):
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.is_redirect:
                        raise ImageGenerationError("Der Bildanbieter hat eine Weiterleitung zurückgegeben.")
                    if response.status_code != 200:
                        raise ImageGenerationError(f"Bildgenerierung fehlgeschlagen (HTTP {response.status_code}).")
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if content_type != "application/json":
                        raise ImageGenerationError("Der Bildanbieter hat keine gültige JSON-Antwort geliefert.")
                    content_encoding = response.headers.get("content-encoding", "").strip().lower()
                    if content_encoding not in {"", "identity"}:
                        raise ImageGenerationError("Komprimierte Antworten des Bildanbieters werden nicht unterstützt.")
                    try:
                        declared = int(response.headers.get("content-length", "0"))
                    except ValueError:
                        declared = 0
                    if declared > MAX_RESPONSE_BYTES:
                        raise ImageGenerationError("Die Bildanbieter-Antwort ist zu groß.")
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE_BYTES:
                            raise ImageGenerationError("Die Bildanbieter-Antwort ist zu groß.")
        parsed = json.loads(body)
    except ImageGenerationError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:
        raise ImageGenerationError("Der Bildanbieter ist gerade nicht erreichbar.") from None
    if not isinstance(parsed, dict):
        raise ImageGenerationError("Der Bildanbieter hat eine ungültige Antwort geliefert.")
    return parsed


def _check_session_owner(owner: str, session_id: str | None) -> None:
    if not session_id:
        return
    if not isinstance(session_id, str) or len(session_id) > 128:
        raise ImageGenerationError("Das ausgewählte Gespräch ist nicht verfügbar.")
    from myai.base.database import Session as ChatSession, SessionLocal

    db = SessionLocal()
    try:
        row = db.query(ChatSession).filter_by(id=session_id, owner=owner).first()
        if row is None:
            raise ImageGenerationError("Das ausgewählte Gespräch ist nicht verfügbar.")
    finally:
        db.close()


def _save_image(
    owner: str,
    session_id: str | None,
    prompt: str,
    model: str,
    image_data: bytes,
    extension: str,
    width: int,
    height: int,
    quality: str = "",
) -> tuple[str, str]:
    from myai.base.database import GalleryImage, SessionLocal

    directory = Path(GENERATED_IMAGES_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{extension}"
    path = directory / filename
    image_id = str(uuid.uuid4())
    stored = False
    try:
        atomic_write_bytes(path, image_data)
        stored = True
        db = SessionLocal()
        try:
            db.add(
                GalleryImage(
                    id=image_id,
                    filename=filename,
                    prompt=prompt,
                    model=model,
                    size=f"{width}x{height}",
                    quality=quality,
                    session_id=session_id,
                    owner=owner,
                    width=width,
                    height=height,
                    file_size=len(image_data),
                    file_hash=hashlib.sha256(image_data).hexdigest(),
                )
            )
            db.commit()
        finally:
            db.close()
    except BaseException:
        if stored:
            path.unlink(missing_ok=True)
        raise
    return image_id, filename


async def generate_image(owner: str, record: dict, prompt: str, session_id: str | None = None) -> dict:
    """Generate one image using an explicit owner-scoped image API record.

    The record is resolved by `model_roles`; this function never discovers,
    resolves, or substitutes a provider/model. Only inline raster base64 output
    is accepted.
    """
    if not isinstance(owner, str) or not owner:
        raise ImageGenerationError("Anmeldung erforderlich.")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ImageGenerationError("Bitte gib eine Bildbeschreibung mit höchstens 16.000 Zeichen ein.")
    prompt = prompt.strip()
    endpoint, model, headers = _validate_record(record)
    _check_session_owner(owner, session_id)
    _image_runtime()
    if record["api"] == "together-images":
        # Together has its own request contract, including for OpenAI models
        # served through Together. Its dimensions are model-specific.
        payload = {"model": model, "prompt": prompt, "n": 1, "response_format": "base64", "output_format": "png"}
        quality = ""
    else:
        payload = {"model": model, "prompt": prompt, "n": 1, "size": "1024x1024"}
        leaf = model.lower().split('/')[-1]
        quality = (
            "medium"
            if (leaf.startswith(("gpt-image", "chatgpt-image")) or (leaf.startswith("gpt-") and "-image" in leaf))
            else ""
        )
        if quality:
            payload["quality"] = quality
        else:
            payload["response_format"] = "b64_json"

    response = await _response_json(endpoint, headers, payload)
    await _count_cost(owner, record, model, response)
    items = response.get("data")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise ImageGenerationError("Der Bildanbieter hat kein Bild zurückgegeben.")
    image_data, extension, width, height = _image_bytes(items[0].get("b64_json"))
    image_id, filename = _save_image(owner, session_id, prompt, model, image_data, extension, width, height, quality)
    return {
        "output": f"Bild erstellt: {prompt[:100]}",
        "exit_code": 0,
        "image_url": f"/api/myai/assistant/images/by-id/{image_id}",
        "image_id": image_id,
        "image_prompt": prompt,
        "image_model": model,
        "image_size": f"{width}x{height}",
        "image_quality": quality,
    }


async def _count_cost(owner: str, record: dict, model: str, response: dict) -> None:
    """Guthaben und Verbrauch: an answered image request counts; image tokens have no text list price."""
    from myai.usage_costs import note, payer

    usage = response.get("usage")
    paying = payer.set(owner)
    try:
        await asyncio.to_thread(
            note, record.get("base_url"), model, usage if isinstance(usage, dict) else {}, priced=False
        )
    except Exception:  # noqa: BLE001 - counting never breaks the image
        pass
    finally:
        payer.reset(paying)


@router.get("/api/myai/assistant/images/{filename}")
def serve_assistant_image(filename: str, request: Request):
    """Serve an assistant image only to its owning signed-in account."""
    from myai.api.gallery.gallery_routes import serve_myai_gallery_image

    return serve_myai_gallery_image(filename, request, read_limit=MAX_IMAGE_BYTES)


@router.get("/api/myai/assistant/images/by-id/{image_id}")
def serve_assistant_image_by_id(image_id: str, request: Request):
    """Resolve a stable gallery ID to this owner's local protected image."""
    from myai.api.gallery.gallery_routes import serve_myai_gallery_image

    return serve_myai_gallery_image(None, request, image_id=image_id, read_limit=MAX_IMAGE_BYTES)
