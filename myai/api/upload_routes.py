# routes/upload_routes.py
import os
import time
import shutil
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from fastapi import APIRouter, Request, File, UploadFile, HTTPException, Form
from fastapi.responses import FileResponse, Response
from typing import List, Optional
import logging
from myai.engine.text_decode import AmbiguousEncoding
from myai.library import cloud
from myai.base.atomic_io import atomic_write_bytes, protects_file, read_file_bytes
from myai.base.database import (
    SessionLocal,
    GalleryImage,
    Session as DbSession,
)
from myai.engine.auth_helpers import effective_user
from myai.engine.constants import GENERATED_IMAGES_DIR
from myai.base.attachment_refs import upload_display_name
from myai.engine.upload_handler import (
    count_recent_uploads,
    upload_row_has_id,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/upload", tags=["upload"])
UPLOAD_RESPONSE_HEADERS = {"X-Content-Type-Options": "nosniff"}


def setup_upload_routes(upload_handler):
    """Setup upload routes with the provided handler"""

    def _upload_root() -> str:
        from myai.engine.constants import UPLOAD_DIR

        return os.path.realpath(getattr(upload_handler, "upload_dir", UPLOAD_DIR))

    def _path_inside_upload_dir(path: str) -> bool:
        try:
            root = os.path.abspath(getattr(upload_handler, "upload_dir"))
            path = os.path.abspath(path)
            if os.path.commonpath([root, path]) != root:
                return False
            component = root
            if os.path.islink(component):
                return False
            for part in os.path.relpath(path, root).split(os.sep):
                component = os.path.join(component, part)
                if os.path.islink(component) or getattr(os.path, "isjunction", lambda _: False)(component):
                    return False
            return os.path.commonpath([_upload_root(), os.path.realpath(path)]) == _upload_root()
        except Exception:
            return False

    def _resolve_upload_path(file_id: str) -> str:
        from myai.engine.constants import UPLOAD_DIR

        upload_root = getattr(upload_handler, "upload_dir", UPLOAD_DIR)
        direct = os.path.join(upload_root, file_id)
        if os.path.lexists(direct):
            if not _path_inside_upload_dir(direct):
                raise HTTPException(403, "Access denied")
            if os.path.isfile(direct):
                return direct
            raise HTTPException(404, "File not found")

        for root, _dirs, files in os.walk(upload_root, followlinks=False):
            if file_id not in files:
                continue
            path = os.path.join(root, file_id)
            if not _path_inside_upload_dir(path):
                raise HTTPException(403, "Access denied")
            if os.path.isfile(path):
                return path
            raise HTTPException(404, "File not found")

        raise HTTPException(404, "File not found")

    def _valid_session_id_for_owner(db, session_id: str | None, owner: str | None) -> str | None:
        if not session_id:
            return None
        sess = db.query(DbSession).filter(DbSession.id == session_id).first()
        if not sess:
            return None
        if owner and sess.owner and sess.owner != owner:
            return None
        return session_id

    def _promote_chat_image_to_gallery(meta: dict, owner: str | None, session_id: str | None = None) -> str | None:
        """Make chat-uploaded images visible in Gallery without changing chat storage."""
        is_image_file = getattr(upload_handler, "is_image_file", None)
        if not callable(is_image_file):
            return None
        if not is_image_file(meta.get("name", ""), meta.get("mime", "")):
            return None

        source_path = meta.get("path")
        if not source_path or not os.path.isfile(source_path):
            return None

        db = SessionLocal()
        copied_path = None
        try:
            file_hash = meta.get("hash")
            if file_hash:
                q = db.query(GalleryImage).filter(
                    GalleryImage.file_hash == file_hash,
                    GalleryImage.is_active == True,  # noqa: E712
                )
                if owner:
                    q = q.filter(GalleryImage.owner == owner)
                existing = q.first()
                if existing:
                    return existing.id

            image_dir = Path(GENERATED_IMAGES_DIR)
            image_dir.mkdir(parents=True, exist_ok=True)
            ext = Path(meta.get("name") or source_path).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                mime_ext = {
                    "image/png": ".png",
                    "image/jpeg": ".jpg",
                    "image/jpg": ".jpg",
                    "image/webp": ".webp",
                    "image/gif": ".gif",
                }.get(meta.get("mime", ""))
                ext = mime_ext or ".png"
            filename = f"{uuid.uuid4().hex[:12]}{ext}"
            dest_path = image_dir / filename
            if protects_file(dest_path):
                content = read_file_bytes(source_path, limit=upload_handler.max_upload_size)
                atomic_write_bytes(dest_path, content)
            else:
                shutil.copy2(source_path, dest_path)
            copied_path = dest_path

            image_id = str(uuid.uuid4())
            db.add(
                GalleryImage(
                    id=image_id,
                    filename=filename,
                    prompt=meta.get("name") or "Chat upload",
                    model="chat-upload",
                    owner=owner,
                    session_id=_valid_session_id_for_owner(db, session_id, owner),
                    file_hash=file_hash,
                    width=meta.get("width"),
                    height=meta.get("height"),
                    file_size=meta.get("size"),
                )
            )
            db.commit()
            return image_id
        except Exception as e:
            db.rollback()
            if copied_path is not None:
                copied_path.unlink(missing_ok=True)
            logger.warning("Failed to add chat image upload to gallery: %s", e)
            return None
        finally:
            db.close()

    @router.post("")
    async def api_upload(
        request: Request,
        files: List[UploadFile] = File(...),
        session_id: Optional[str] = Form(None),
        chat_context: Optional[str] = Form(None),
    ):
        """Upload files with enhanced security and organization."""
        if not isinstance(session_id, str):
            session_id = None
        if not files:
            raise HTTPException(400, "No files uploaded")

        if chat_context == "myai":
            from myai.context_sources import classify_chat_attachment, unsupported_chat_attachment
            from myai.engine.markitdown_runtime import extract_chat_office
            from myai.context_sources import MAX_INLINE_ATTACHMENT_CHARS
            from myai.engine.upload_limits import get_chat_upload_max_bytes

            for index, upload in enumerate(files):
                name = upload.filename or ""
                mime = upload_handler.detect_content_type(upload.file, name)
                kind = classify_chat_attachment(name, mime)
                if kind is None:
                    raise HTTPException(400, unsupported_chat_attachment(name))
                if kind == "image":
                    # Photos keep no place, camera or other extra data (as pictures in documents);
                    # works on the bytes alone, also in the Android app without Pillow.
                    from myai.image_clean import ImageError, clean_image

                    limit = get_chat_upload_max_bytes()
                    upload.file.seek(0)
                    data = upload.file.read(limit + 1)
                    if len(data) > limit:
                        raise HTTPException(413, "Anlage überschreitet die Größenbegrenzung.")
                    try:
                        picture = clean_image(data)
                    except ImageError as error:
                        raise HTTPException(415, f"{name or 'Bild'}: {error}") from None
                    stem = os.path.splitext(os.path.basename(name.replace("\\", "/")))[0] or "bild"
                    files[index] = UploadFile(BytesIO(picture["data"]), filename=f"{stem}.{picture['extension']}")
                is_csv = kind == "text" and name.lower().endswith(".csv")
                if kind == "office" or is_csv:
                    limit = get_chat_upload_max_bytes()
                    upload.file.seek(0)
                    data = upload.file.read(limit + 1)
                    upload.file.seek(0)
                    if len(data) > limit:
                        raise HTTPException(413, "Anlage überschreitet die Größenbegrenzung.")
                    try:
                        if is_csv:
                            from myai.engine.csv_reader import decode_csv

                            decode_csv(data)
                        else:
                            extract_chat_office(data, os.path.splitext(name.lower())[1], MAX_INLINE_ATTACHMENT_CHARS)
                    except AmbiguousEncoding as error:
                        raise HTTPException(400, f"{name}: {error}") from None
                    except ValueError:
                        raise HTTPException(400, f"{name}: Das Dokument konnte nicht gelesen werden oder ist zu groß.")

        client_ip = request.client.host if request.client else "unknown"
        out = []

        # Limit concurrent uploads per IP. Count genuine recent upload events —
        # NOT the number of files in this batch. The previous check summed over
        # `files`, so a single multi-file request counted itself as N concurrent
        # uploads and tripped the limit (issue #1346: "attach more than one file
        # → the model doesn't even see them"). save_upload still enforces the
        # per-minute sliding-window rate limit per file.
        recent_uploads = count_recent_uploads(upload_handler.upload_rate_log.get(client_ip, []), time.time())

        if recent_uploads >= upload_handler.max_concurrent_uploads:
            raise HTTPException(
                status_code=429, detail=f"Maximum concurrent uploads ({upload_handler.max_concurrent_uploads}) exceeded"
            )

        for u in files:
            try:
                owner = effective_user(request)
                meta = upload_handler.save_upload(u, client_ip, owner=owner)
                gallery_id = _promote_chat_image_to_gallery(meta, owner, session_id)
                item = {
                    "id": meta["id"],
                    "name": upload_display_name(meta),
                    "mime": meta["mime"],
                    "size": meta["size"],
                    "hash": meta["hash"],
                    "checksum_sha256": meta.get("checksum_sha256") or meta["hash"],
                    "uploaded_at": meta["uploaded_at"],
                    "created_at": meta.get("created_at") or meta["uploaded_at"],
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                    "is_duplicate": meta.get("is_duplicate", False),
                }
                if gallery_id:
                    item["gallery_id"] = gallery_id
                out.append(item)
            except HTTPException:
                raise
            except Exception as e:
                logger.error("Failed to process upload (%s)", type(e).__name__)
                continue

        if not out:
            raise HTTPException(500, "All file uploads failed")

        return {"files": out}

    @router.get("/{file_id}")
    async def download_file(request: Request, file_id: str, thumb: int = 0):
        """Serve an uploaded file by its ID. `?thumb=1` returns a small cached
        JPEG thumbnail for images (used by chat attachment previews) so the
        client isn't downloading the full-resolution photo just to show it tiny."""
        if not upload_handler.validate_upload_id(file_id):
            raise HTTPException(400, "Invalid file ID")
        import mimetypes as _mt

        # Look up original filename and owner from uploads.json
        original_name = file_id
        # _load_upload_index() tolerates a missing/corrupt uploads.json (it falls
        # back to the .bak sibling, then to {}), so a truncated DB degrades to
        # "no metadata" instead of a 500 from an unhandled JSONDecodeError.
        db = upload_handler._load_upload_index()
        info = next((fi for fi in db.values() if upload_row_has_id(fi, file_id)), None)
        if info:
            original_name = upload_display_name(info)
        auth_mgr = getattr(request.app.state, "auth_manager", None)
        auth_configured = bool(auth_mgr and auth_mgr.is_configured)
        current_user = effective_user(request)
        file_owner = info.get("owner") if info else None
        # MyAI is personal: an upload is shown to its owner only, admins included.
        if auth_configured:
            if not current_user:
                raise HTTPException(403, "Access denied")
            if file_owner != current_user:
                raise HTTPException(404, "File not found")
        # Ablage: a file in the person's MyAI-Ordner is read there, in either kind of profile.
        located = upload_handler.located(info)
        if located or protects_file(os.path.join(upload_handler.upload_dir, "uploads.json")):
            path = located or (info or {}).get("path")
            if not path or not (
                upload_handler.library.holds(path) if located else _path_inside_upload_dir(path) and protects_file(path)
            ):
                raise HTTPException(404, "File not found")
            # Ablage B: a placeholder of a cloud folder comes down only when the person opens it, never for a preview.
            if located and thumb and cloud.online_only(path):
                raise HTTPException(409, cloud.ONLY_ONLINE)
            try:
                data = read_file_bytes(path, limit=upload_handler.max_upload_size)
            except FileNotFoundError:
                raise HTTPException(404, "File not found") from None
            except (OSError, ValueError):
                if located and cloud.online_only(path):
                    raise HTTPException(503, cloud.ONLY_ONLINE) from None
                raise HTTPException(503, "Der geschützte Upload konnte nicht gelesen werden.") from None
            mime = info.get("mime") or "application/octet-stream"
            if thumb and mime.startswith("image/"):
                try:
                    from PIL import Image, ImageOps

                    with Image.open(BytesIO(data)) as image:
                        preview = ImageOps.exif_transpose(image)
                        preview.thumbnail((320, 320))
                        if preview.mode not in ("RGB", "L"):
                            preview = preview.convert("RGB")
                        output = BytesIO()
                        preview.save(output, "JPEG", quality=80)
                    return Response(output.getvalue(), media_type="image/jpeg", headers=UPLOAD_RESPONSE_HEADERS)
                except Exception:
                    logger.warning("Could not render protected thumbnail")
            return Response(
                data,
                media_type=mime,
                headers={
                    **UPLOAD_RESPONSE_HEADERS,
                    "Content-Disposition": f"attachment; filename*=UTF-8''{quote(original_name, safe='')}",
                },
            )
        path = _resolve_upload_path((info or {}).get("id") or file_id)
        mime = (info or {}).get("mime") or _mt.guess_type(path)[0] or "application/octet-stream"
        # Downscaled thumbnail for image previews — generated once and cached.
        if thumb and mime.startswith("image/"):
            try:
                from PIL import Image, ImageOps

                thumb_dir = os.path.join(_upload_root(), ".thumbs")
                os.makedirs(thumb_dir, exist_ok=True)
                thumb_path = os.path.join(thumb_dir, file_id + ".jpg")
                if not os.path.exists(thumb_path) or os.path.getmtime(thumb_path) < os.path.getmtime(path):
                    im = Image.open(path)
                    # iPhone / camera JPEGs encode rotation in EXIF rather than
                    # the pixel data. Browsers honour that on the original via
                    # image-orientation:from-image, but PIL strips EXIF when it
                    # saves the JPEG thumb, leaving the pixels sideways. Bake
                    # the rotation into the pixels before thumbnailing.
                    im = ImageOps.exif_transpose(im)
                    im.thumbnail((320, 320))
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    im.save(thumb_path, "JPEG", quality=80)
                return FileResponse(thumb_path, media_type="image/jpeg", headers=UPLOAD_RESPONSE_HEADERS)
            except Exception as e:
                logger.warning(f"Thumbnail generation failed for {file_id}: {e}")
                # Fall through to the full image.
        return FileResponse(
            path,
            media_type=mime,
            filename=original_name,
            headers=UPLOAD_RESPONSE_HEADERS,
        )

    return router
