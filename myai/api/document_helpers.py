"""document_helpers.py — Pydantic models, doc serializers, owner gating, file-locator helpers shared with document_routes.py."""

"""Document routes — CRUD for living documents with version history."""

import logging
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
import os
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from myai.base.database import Document, DocumentVersion
from myai.base.database import Session as DbSession
from myai.engine.auth_helpers import _auth_disabled

logger = logging.getLogger(__name__)


# ---- Request schemas ----


class ChatDocumentDraft(BaseModel):
    turn_id: str
    instruction: str = Field(min_length=1, max_length=4050)


class DocumentCreate(BaseModel):
    session_id: Optional[str] = None
    # MyAI project folder; left out: the project of the chat, if any.
    project_id: Optional[str] = None
    title: str = "Ohne Titel"
    language: Optional[str] = None
    content: str = ""
    chat_draft: Optional[ChatDocumentDraft] = None


class DocumentUpdate(BaseModel):
    content: str
    summary: Optional[str] = None
    force_version: bool = False
    expected_revision: Optional[str] = None


class DocumentRestore(BaseModel):
    expected_revision: Optional[str] = None


class DocumentPatch(BaseModel):
    title: Optional[str] = None
    language: Optional[str] = None
    session_id: Optional[str] = None  # link/unlink document to a session
    expected_revision: Optional[str] = None


# ---- Helpers ----


def add_document(
    db,
    *,
    owner,
    title,
    content,
    language,
    session_id=None,
    identifier=None,
    source="user",
    project_id=None,
    project_given=False,
):
    """Stage a document and its first version in the caller's transaction.

    Without an explicit project, a document written in a project chat is
    filed in that project (MyAI).
    """
    if not project_given:
        from myai.project_items import chat_project

        project_id = chat_project(db, owner, session_id)
    doc = Document(
        id=identifier or str(uuid.uuid4()),
        owner=owner,
        title=title,
        current_content=content,
        language=language,
        session_id=session_id,
        version_count=1,
        is_active=True,
        archived=False,
        project_id=project_id,
    )
    db.add(doc)
    db.add(
        DocumentVersion(
            id=str(uuid.uuid4()),
            document_id=doc.id,
            version_number=1,
            content=content,
            summary="Initial version",
            source=source,
        )
    )
    return doc


def document_revision(doc: Document) -> str:
    """Opaque token for the saved text, history position and last write."""
    state = json.dumps(
        [doc.current_content, doc.version_count, doc.updated_at.isoformat() if doc.updated_at else None],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def claim_document_revision(
    db, doc: Document, expected_revision: Optional[str], content: str, version_count: int
) -> None:
    """Atomically replace the observed document state, or report a conflict.

    Caller owns the transaction and adds/updates history before committing.
    The compare includes the text because rapid user saves can coalesce into
    the same history version. It also applies to legacy unguarded callers.
    """
    if expected_revision is not None and expected_revision != document_revision(doc):
        raise HTTPException(409, "Document changed; reload before saving")
    old_content, old_count, old_updated = doc.current_content, doc.version_count, doc.updated_at
    new_updated = datetime.now(timezone.utc).replace(tzinfo=None)
    if old_updated and new_updated <= old_updated:
        new_updated = old_updated + timedelta(microseconds=1)
    with db.no_autoflush:
        changed = (
            db.query(Document)
            .filter(
                Document.id == doc.id,
                Document.current_content == old_content,
                Document.version_count == old_count,
                Document.updated_at == old_updated,
            )
            .update(
                {
                    Document.current_content: content,
                    Document.version_count: version_count,
                    Document.updated_at: new_updated,
                },
                synchronize_session=False,
            )
        )
    if changed != 1:
        raise HTTPException(409, "Document changed; reload before saving")
    # Refresh only these fields: pending metadata changes must not be discarded.
    from sqlalchemy.orm.attributes import set_committed_value

    set_committed_value(doc, "current_content", content)
    set_committed_value(doc, "version_count", version_count)
    set_committed_value(doc, "updated_at", new_updated)


def apply_document_revision(
    db, doc: Document, content: str, expected_revision: str, source: str = "ai", summary: str = "AI edit"
) -> None:
    """Save a guarded history entry in the caller's transaction.

    Caller must verify ownership and content/upload permissions before calling.
    """
    if not expected_revision:
        raise HTTPException(409, "Document revision required")
    new_count = (doc.version_count or 1) + 1
    claim_document_revision(db, doc, expected_revision, content, new_count)
    db.add(
        DocumentVersion(
            id=str(uuid.uuid4()),
            document_id=doc.id,
            version_number=new_count,
            content=content,
            summary=summary,
            source=source,
        )
    )


def _doc_to_dict(doc: Document) -> Dict[str, Any]:
    return {
        "id": doc.id,
        "session_id": doc.session_id,
        "title": doc.title,
        "language": doc.language,
        "current_content": doc.current_content,
        "revision": document_revision(doc),
        "version_count": doc.version_count,
        "is_active": doc.is_active,
        "archived": bool(getattr(doc, "archived", False)),
        "project_id": doc.project_id,
        "created_at": (doc.created_at.isoformat() + "Z") if doc.created_at else None,
        "updated_at": (doc.updated_at.isoformat() + "Z") if doc.updated_at else None,
        # Source-email provenance (set when doc was created from an email
        # attachment) — drives the "Send signed reply" menu item.
        "source_email_uid": getattr(doc, "source_email_uid", None),
        "source_email_folder": getattr(doc, "source_email_folder", None),
        "source_email_account_id": getattr(doc, "source_email_account_id", None),
        "source_email_message_id": getattr(doc, "source_email_message_id", None),
    }


def ablage_states(identifiers) -> Dict[str, Dict[str, bool]]:
    """Ablage Teil E: which documents have a copy in the MyAI-Ordner („Im Ordner zeigen“) and which code copy was
    changed outside MyAI. Never fails the list: without the folder nothing is said."""
    from myai.library import documents as copies

    try:
        return copies.states(list(identifiers))
    except Exception:
        logger.warning("Ablage: der Stand der Lesekopien ließ sich nicht lesen.", exc_info=True)
        return {}


def _version_to_dict(v: DocumentVersion) -> Dict[str, Any]:
    return {
        "id": v.id,
        "document_id": v.document_id,
        "version_number": v.version_number,
        "content": v.content,
        "summary": v.summary,
        "source": v.source,
        # Stored as naive UTC like documents; the Z keeps browsers from reading local time.
        "created_at": (v.created_at.isoformat() + "Z") if v.created_at else None,
    }


def _verify_doc_owner(db, doc: Document, user: str):
    """Verify `user` owns this document. Raise 404 if not.

    Documents now carry their own `owner` column, so a doc whose session
    was deleted (session_id → NULL) can still prove ownership and stay
    openable / cloneable. We trust that column first and only fall back to
    the session join for any not-yet-backfilled legacy row.
    """
    if user is None:
        if _auth_disabled():
            return  # Single-user / no-auth mode: allow access
        raise HTTPException(403, "Authentication required")
    if doc.owner is not None:
        if doc.owner != user:
            raise HTTPException(404, "Document not found")
        return
    # Legacy fallback: derive ownership from the linked session.
    if not doc.session_id:
        raise HTTPException(404, "Document not found")
    session = db.query(DbSession).filter(DbSession.id == doc.session_id).first()
    if not session or session.owner != user:
        raise HTTPException(404, "Document not found")


def _owner_session_filter(q, user):
    """Restrict a documents query to those owned by `user`.

    Documents now carry their own `owner` column (backfilled at boot from
    the linked session, or assigned to the admin user for legacy/orphaned
    docs). We filter on that directly rather than on a session join, so a
    document whose session was deleted (session_id → NULL) still shows up
    for its owner instead of silently vanishing from the Library + search.

    The owner backfill runs in init_db before the app serves requests, so
    by the time this filter is live there are no NULL-owner rows to leak;
    we therefore match the owner strictly for authenticated callers."""
    if not user:
        if user == "" or _auth_disabled():
            return q
        return q.filter(False)
    return q.filter(Document.owner == user)


# DPI scale for the interactive PDF view. ~150 DPI (2x of 72 PDF user-units).


def _upload_path_inside(upload_dir: str, path: str) -> bool:
    base = os.path.realpath(upload_dir)
    p = os.path.realpath(path)
    try:
        return os.path.commonpath([base, p]) == base
    except Exception:
        return False


def _resolve_user_upload_path(
    upload_handler: Any,
    upload_id: str,
    owner: Optional[str],
    auth_manager=None,
) -> Optional[str]:
    """Resolve an upload id to a filesystem path the caller may read."""
    if upload_handler is None:
        return None
    resolved = upload_handler.resolve_upload(
        upload_id,
        owner=owner,
        auth_manager=auth_manager,
    )
    if not isinstance(resolved, dict) or not resolved:
        return None
    path = resolved.get("path")
    upload_dir = getattr(upload_handler, "upload_dir", None)
    held = getattr(upload_handler, "library", None) is not None and upload_handler.library.holds(path)
    if path and upload_dir and not held and not _upload_path_inside(upload_dir, path):
        logger.warning("Upload path outside upload directory: %s", path)
        return None
    return path


def _assert_pdf_marker_upload_owned(
    request: Request,
    content: str,
    user: Optional[str],
    upload_handler: Any,
) -> None:
    """Reject document content whose pdf_source marker points at another user's upload."""
    if upload_handler is None:
        return
    from myai.engine.pdf_source import find_source_upload_id

    upload_id = find_source_upload_id(content or "")
    if not upload_id:
        return
    auth_manager = getattr(getattr(request.app, "state", None), "auth_manager", None)
    if not _resolve_user_upload_path(upload_handler, upload_id, user, auth_manager):
        raise HTTPException(
            400,
            "Document PDF marker references an upload you do not own",
        )
