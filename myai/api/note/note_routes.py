# routes/note_routes.py
"""Google Keep-style notes / checklists API."""

import json
import uuid
import logging
from typing import Dict, Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from myai.base.database import SessionLocal, Note
from myai.base.middleware import INTERNAL_TOOL_USER
from myai.legacy_notes import ALIAS, document_id, is_written_note, migrate
from myai.engine.auth_helpers import require_privilege, require_user
from myai.engine.upload_handler import reserve_upload_references
from sqlalchemy import or_
from sqlalchemy.orm.attributes import flag_modified

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class NoteCreate(BaseModel):
    title: str = ""
    content: Optional[str] = None
    items: Optional[list] = None
    note_type: str = "note"
    color: Optional[str] = None
    label: Optional[str] = None
    pinned: bool = False
    due_date: Optional[str] = None
    source: str = "user"
    session_id: Optional[str] = None
    image_url: Optional[str] = None
    repeat: Optional[str] = "none"
    sort_order: Optional[int] = None
    board_status: Optional[str] = None
    # MyAI project folder of a new to-do; left out: "Ohne Projekt".
    project_id: Optional[str] = None


class NoteProjectMove(BaseModel):
    project_id: Optional[str] = None


class NoteUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    items: Optional[list] = None
    note_type: Optional[str] = None
    color: Optional[str] = None
    label: Optional[str] = None
    pinned: Optional[bool] = None
    archived: Optional[bool] = None
    due_date: Optional[str] = None
    image_url: Optional[str] = None
    repeat: Optional[str] = None
    sort_order: Optional[int] = None
    agent_session_id: Optional[str] = None
    board_status: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BOARD_STATUSES = {"notes", "todo", "doing", "done"}


def _normalized_board_status(value: Optional[str], note_type: str = "note") -> str:
    """Return a valid board lane while keeping older note rows compatible."""
    normalized = str(value or "").strip().lower()
    if normalized:
        if normalized not in _BOARD_STATUSES:
            raise HTTPException(422, "board_status must be notes, todo, doing, or done")
        return normalized
    return "notes" if (note_type or "note").lower() == "note" else "todo"


def _note_to_dict(note: Note) -> Dict[str, Any]:
    items = None
    if note.items:
        try:
            items = json.loads(note.items)
        except (json.JSONDecodeError, TypeError):
            items = None
    ai_cls = None
    raw_ai = getattr(note, "ai_classification", None)
    if raw_ai:
        try:
            ai_cls = json.loads(raw_ai)
        except (json.JSONDecodeError, TypeError):
            ai_cls = None
    return {
        "id": note.id,
        "owner": note.owner,
        "title": note.title,
        "content": note.content,
        "items": items,
        "note_type": note.note_type,
        "color": note.color,
        "label": note.label,
        "pinned": note.pinned,
        "archived": note.archived,
        "due_date": note.due_date,
        "source": note.source,
        "session_id": note.session_id,
        "sort_order": note.sort_order or 0,
        "image_url": note.image_url,
        "repeat": note.repeat or "none",
        # A repeating to-do shows its next date, not the first one as long past.
        "next_due": _next_due(note),
        "board_status": _normalized_board_status(getattr(note, "board_status", None), note.note_type or "note"),
        "ai_classification": ai_cls,
        "ai_content_hash": getattr(note, "ai_content_hash", None),
        "agent_session_id": getattr(note, "agent_session_id", None),
        "project_id": note.project_id,
        "created_at": note.created_at.isoformat() if note.created_at else None,
        "updated_at": note.updated_at.isoformat() if note.updated_at else None,
    }


def _next_due(note):
    from myai.reminders import next_due

    if not note.due_date or (note.repeat or "none") == "none" or getattr(note, "board_status", None) == "done":
        return None
    try:
        upcoming = next_due(note.due_date, note.repeat)
    except Exception:
        return None
    return upcoming if upcoming != note.due_date else None


# ---------------------------------------------------------------------------
# Router factory
# ---------------------------------------------------------------------------


def setup_note_routes(upload_handler=None):
    router = APIRouter(prefix="/api/notes", tags=["notes"])

    def _owner(request: Request) -> Optional[str]:
        # require_user, not bare get_current_user: a request that reaches
        # these owner-scoped routes with NO identity (auth-middleware
        # regression, SSRF from a sibling service) must fail closed (401)
        # when auth is configured — not be treated as the single-user mode
        # and handed blanket access to every account's notes. The documented
        # anonymous modes (AUTH_ENABLED=false, LOCALHOST_BYPASS on loopback,
        # unconfigured first-run) still resolve to None, the single-user
        # path. fire_reminder below already gated this way; the CRUD routes
        # did not.
        return require_user(request) or None

    def _reserve_note_uploads(owner: Optional[str], *values) -> None:
        missing_id = reserve_upload_references(upload_handler, owner, *values)
        if missing_id:
            raise HTTPException(409, f"Referenced upload is no longer available: {missing_id}")

    def _is_admin_or_single_user(request: Request, user: str | None) -> bool:
        if user == INTERNAL_TOOL_USER:
            return True
        if not user:
            # require_user() already admitted this request, which only happens
            # for auth-disabled, loopback-bypass, or unconfigured single-user
            # modes. There is no separate non-admin account boundary there.
            return True
        try:
            from myai.base.auth import AuthManager

            auth_mgr = getattr(request.app.state, "auth_manager", None) or AuthManager()
            if not getattr(auth_mgr, "is_configured", True):
                return True
            return bool(auth_mgr.is_admin(user))
        except Exception:
            return False

    # --- LIST ---
    @router.get("")
    def list_notes(
        request: Request,
        archived: Optional[bool] = None,
        label: Optional[str] = None,
        q: Optional[str] = None,
        limit: Optional[int] = None,
    ):
        user = _owner(request)
        db = SessionLocal()
        try:
            note_query = db.query(Note).filter(or_(Note.note_type != ALIAS, Note.note_type.is_(None)))
            if user is not None:
                note_query = note_query.filter(Note.owner == user)
            if archived is not None:
                note_query = note_query.filter(Note.archived == archived)
            else:
                note_query = note_query.filter(Note.archived == False)
            if label:
                note_query = note_query.filter(Note.label == label)
            search_text = str(q or "").strip()
            if search_text:
                pattern = f"%{search_text}%"
                note_query = note_query.filter(
                    or_(
                        Note.title.ilike(pattern),
                        Note.content.ilike(pattern),
                        Note.items.ilike(pattern),
                        Note.label.ilike(pattern),
                    )
                )
            # Archived view: most recently archived first. Active view: pin + manual order.
            if archived is True:
                note_query = note_query.order_by(Note.updated_at.desc())
            else:
                note_query = note_query.order_by(Note.pinned.desc(), Note.sort_order.asc(), Note.updated_at.desc())
            if limit is not None:
                note_query = note_query.limit(max(1, min(limit, 100)))
            notes = note_query.all()
            return {"notes": [_note_to_dict(n) for n in notes]}
        finally:
            db.close()

    # --- CREATE ---
    @router.post("")
    def create_note(request: Request, body: NoteCreate):
        user = _owner(request)
        if body.note_type == ALIAS:
            raise HTTPException(422, "Invalid note type")
        written = is_written_note(
            body.note_type, body.board_status, body.due_date, json.dumps(body.items) if body.items is not None else None
        )
        if written:
            require_privilege(request, "can_use_documents", fail_closed=True)
        _reserve_note_uploads(
            user,
            body.image_url,
            body.color,
            body.content,
            json.dumps(body.items) if body.items is not None else None,
        )
        db = SessionLocal()
        try:
            if body.project_id is not None:
                from myai.project_items import owned_project

                try:
                    owned_project(db, user, body.project_id)
                except ValueError as exc:
                    raise HTTPException(404, str(exc)) from None
            note = Note(
                id=str(uuid.uuid4()),
                owner=user,
                project_id=body.project_id,
                title=body.title,
                content=body.content,
                items=json.dumps(body.items) if body.items is not None else None,
                note_type=body.note_type,
                color=body.color,
                label=body.label,
                pinned=body.pinned,
                due_date=body.due_date,
                source=body.source,
                session_id=body.session_id,
                image_url=body.image_url,
                repeat=body.repeat or "none",
                sort_order=body.sort_order if body.sort_order is not None else 0,
                board_status=(
                    _normalized_board_status(body.board_status, body.note_type)
                    if body.board_status is not None or body.note_type in {"todo", "checklist", "goal"}
                    else None
                ),
            )
            db.add(note)
            if written:
                db.flush()
                response = _note_to_dict(note)
                migrate(db, user, note_id=note.id)
                if note.note_type != ALIAS:
                    raise HTTPException(409, "Die Notiz konnte dem Dokument nicht zugeordnet werden.")
                response["document_id"] = document_id(note.id)
                db.commit()
                return response
            db.commit()
            db.refresh(note)
            return _note_to_dict(note)
        finally:
            db.close()

    # --- GET ONE ---
    @router.get("/{note_id}")
    def get_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note = db.query(Note).filter(Note.id == note_id).first()
            if not note or note.note_type == ALIAS:
                raise HTTPException(404, "Note not found")
            # SECURITY: strict ownership — previously `note.owner and note.owner != user`
            # let any user touch a row whose owner field was null/empty.
            if user is not None and note.owner != user:
                raise HTTPException(404, "Note not found")
            return _note_to_dict(note)
        finally:
            db.close()

    # --- UPDATE ---
    @router.put("/{note_id}")
    def update_note(request: Request, note_id: str, body: NoteUpdate):
        user = _owner(request)
        db = SessionLocal()
        try:
            note = db.query(Note).filter(Note.id == note_id).first()
            if not note or note.note_type == ALIAS:
                raise HTTPException(404, "Note not found")
            # SECURITY: strict ownership — previously `note.owner and note.owner != user`
            # let any user touch a row whose owner field was null/empty.
            if user is not None and note.owner != user:
                raise HTTPException(404, "Note not found")

            _reserve_note_uploads(
                user,
                body.image_url,
                body.color,
                body.content,
                json.dumps(body.items) if body.items is not None else None,
            )
            if body.title is not None:
                note.title = body.title
            if body.content is not None:
                note.content = body.content
            if body.items is not None:
                note.items = json.dumps(body.items)
                flag_modified(note, "items")
            if body.note_type == ALIAS:
                raise HTTPException(422, "Invalid note type")
            if body.note_type is not None:
                note.note_type = body.note_type
            if body.color is not None:
                note.color = body.color
            if body.label is not None:
                note.label = body.label
            if body.pinned is not None:
                note.pinned = body.pinned
            if body.archived is not None:
                note.archived = body.archived
            if body.due_date is not None:
                note.due_date = body.due_date
            if body.image_url is not None:
                note.image_url = body.image_url
            if body.repeat is not None:
                note.repeat = body.repeat
            if body.sort_order is not None:
                note.sort_order = body.sort_order
            if body.agent_session_id is not None:
                note.agent_session_id = body.agent_session_id
            if body.board_status is not None:
                note.board_status = _normalized_board_status(body.board_status, note.note_type or "note")

            db.commit()
            db.refresh(note)
            return _note_to_dict(note)
        finally:
            db.close()

    # --- DELETE ---
    @router.delete("/{note_id}")
    def delete_note(request: Request, note_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            note = db.query(Note).filter(Note.id == note_id).first()
            if not note or note.note_type == ALIAS:
                raise HTTPException(404, "Note not found")
            # SECURITY: strict ownership — previously `note.owner and note.owner != user`
            # let any user touch a row whose owner field was null/empty.
            if user is not None and note.owner != user:
                raise HTTPException(404, "Note not found")
            db.delete(note)
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    # --- FILE IN A PROJECT (MyAI folders) ---
    @router.post("/{note_id}/project")
    def move_note_to_project(request: Request, note_id: str, body: NoteProjectMove):
        from myai.project_items import file_item

        user = _owner(request)
        if not user:
            raise HTTPException(404, "To-do nicht gefunden.")
        with SessionLocal.begin() as db:
            note = db.query(Note).filter(Note.id == note_id).first()
            if not note or note.note_type == ALIAS or note.owner != user:
                raise HTTPException(404, "To-do nicht gefunden.")
            try:
                moved = file_item(db, user, Note, note_id, body.project_id)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from None
            if not moved:
                raise HTTPException(404, "To-do nicht gefunden.")
        return {"ok": True, "id": note_id, "project_id": body.project_id}

    # --- TOGGLE CHECKLIST ITEM ---
    @router.post("/{note_id}/items/{index}/toggle")
    def toggle_item(request: Request, note_id: str, index: int):
        user = _owner(request)
        db = SessionLocal()
        try:
            note = db.query(Note).filter(Note.id == note_id).first()
            if not note:
                raise HTTPException(404, "Note not found")
            # SECURITY: strict ownership — previously `note.owner and note.owner != user`
            # let any user touch a row whose owner field was null/empty.
            if user is not None and note.owner != user:
                raise HTTPException(404, "Note not found")
            if not note.items:
                raise HTTPException(400, "Note has no checklist items")
            items = json.loads(note.items)
            if index < 0 or index >= len(items):
                raise HTTPException(400, f"Item index {index} out of range")
            items[index]["done"] = not items[index].get("done", False)
            note.items = json.dumps(items)
            flag_modified(note, "items")
            db.commit()
            return {"ok": True, "items": items}
        finally:
            db.close()

    return router
