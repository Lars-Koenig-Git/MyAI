"""Pictures in documents, kept in the owner's upload store.

A picture chosen on the device, pasted, dropped or taken from the MyAI gallery
is cleaned (see `myai.image_clean`), stored like any other upload of this
person (encrypted when the profile protects its files) and referenced in the
document's Markdown as ``![Beschreibung](/api/upload/<id>)``. That form is the
one the device sync and the backup already carry with a document.
"""

from __future__ import annotations

from io import BytesIO
import re
from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from myai.base.middleware import INTERNAL_TOOL_HEADER
from myai.assistant import _owner
from myai.image_clean import ImageError, clean_image
from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES, display_filename
from myai.engine.auth_helpers import require_privilege

router = APIRouter(prefix="/api/myai/documents/images")

TOO_BIG = "Das Bild ist größer als 10 MB."
# Gallery pictures may be larger than a document picture; the cleaned one must fit.
_GALLERY_READ_LIMIT = 32 * 1024 * 1024


def _image_owner(request: Request) -> str:
    owner = _owner(request)
    if request.headers.get(INTERNAL_TOOL_HEADER):
        raise HTTPException(401, "Anmeldung erforderlich")
    require_privilege(request, "can_use_documents", fail_closed=True)
    return owner


def _stem(name: str | None) -> str:
    """The name the person's picture goes by (a Vorhaben's „Dateien“ show it): as sent, without an extension of its own."""
    stem = re.sub(r"\.(?:png|jpe?g|webp|gif)\Z", "", display_filename(name, "bild"), flags=re.IGNORECASE)
    return stem.strip(" .") or "bild"


def _store(request: Request, owner: str, data: bytes, name: str | None = None) -> dict:
    try:
        image = clean_image(data)
    except ImageError as error:
        raise HTTPException(415, str(error)) from None
    handler = getattr(request.app.state, "upload_handler", None)
    if handler is None:
        raise HTTPException(503, "Bilder können gerade nicht gespeichert werden.")
    if len(image["data"]) > min(MAX_ATTACHMENT_BYTES, handler.max_upload_size):
        raise HTTPException(413, TOO_BIG)
    upload = UploadFile(BytesIO(image["data"]), filename=f"{_stem(name)}.{image['extension']}")
    client = request.client.host if request.client else "unknown"
    meta = handler.save_upload(upload, client, owner=owner)
    if meta.get("mime") != image["mime"] or meta.get("owner", owner) != owner:
        raise HTTPException(503, "Das Bild konnte nicht gespeichert werden.")
    return {
        "id": meta["id"],
        "url": f"/api/upload/{meta['id']}",
        "mime": image["mime"],
        "size": meta["size"],
        "width": image["width"],
        "height": image["height"],
    }


@router.post("")
async def add_image(request: Request):
    owner = _image_owner(request)
    async with request.form(max_files=1, max_fields=0) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise HTTPException(400, "Es wurde kein Bild mitgeschickt.")
        data = await file.read(MAX_ATTACHMENT_BYTES + 1)
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(413, TOO_BIG)
    return await run_in_threadpool(_store, request, owner, data, file.filename)


@router.post("/from-gallery")
async def add_gallery_image(
    request: Request,
    image_id: Annotated[str, Body(embed=True, alias="id", min_length=1, max_length=64)],
):
    owner = _image_owner(request)
    from myai.api.gallery.gallery_routes import serve_myai_gallery_image

    def copy():
        # Owner check, path checks and decryption as when the gallery shows it.
        shown = serve_myai_gallery_image(None, request, image_id=image_id, read_limit=_GALLERY_READ_LIMIT)
        return _store(request, owner, bytes(shown.body))

    return await run_in_threadpool(copy)
