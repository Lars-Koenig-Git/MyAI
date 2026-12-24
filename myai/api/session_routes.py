# routes/session_routes.py
from contextlib import contextmanager
from fastapi import APIRouter, Form, HTTPException, Request
import logging

from myai.base.session_manager import SessionManager
from myai.base.database import Session as DbSession, SessionLocal, Document, GalleryImage, utcnow_naive
from myai.engine.auth_helpers import effective_user, _auth_disabled, owner_filter


# Blind-compare helper sessions are created with this name prefix. Their real
# model must never surface in the session list / sidebar — otherwise a blind
# comparison can be de-anonymized before the user votes (issue #1285).
COMPARE_SESSION_PREFIX = "[CMP] "


def _public_model(name: str, model: str) -> str:
    """Blank out the real model of blind-compare helper sessions so the
    session list can't be used to map a neutral pane label ("Model A") back
    to its model. The Compare UI tracks models client-side, so hiding it here
    costs the sidebar nothing. See issue #1285."""
    if (name or "").startswith(COMPARE_SESSION_PREFIX):
        return ""
    return model


def _verify_session_owner(request: Request, session_id: str, session_manager=None):
    """Verify the current user owns the session, honoring single-user modes.

    Authenticated requests must match the stored DB or in-memory owner. When
    auth is disabled and no user is present, treat the app as single-user mode:
    verify that the session exists, but do not compare its stored owner. This
    keeps QA/dev instances with AUTH_ENABLED=false from rejecting owner-stamped
    rows created while auth was previously enabled.
    """
    user = effective_user(request)
    if not user and not _auth_disabled():
        raise HTTPException(401, "Authentication required")
    db = SessionLocal()
    try:
        row = db.query(DbSession.owner).filter(DbSession.id == session_id).first()
    finally:
        db.close()
    if row is not None:
        if user and row.owner != user:
            raise HTTPException(404, f"Session {session_id} not found")
        return
    # No DB row — allow the caller to act on an in-memory ghost they own.
    if session_manager is not None:
        ghost = getattr(session_manager, "sessions", {}).get(session_id)
        if ghost is not None and (not user or getattr(ghost, "owner", None) == user):
            return
    raise HTTPException(404, f"Session {session_id} not found")


@contextmanager
def _myai_session_change(request, sid):
    from myai.assistant import _active_sessions, _lock, _owner

    owner = _owner(request)
    _verify_session_owner(request, sid)
    with _lock:
        if sid in _active_sessions:
            raise HTTPException(409, 'Bitte zuerst die Antwort oder Zusammenfassung beenden.')
        _active_sessions.add(sid)
    try:
        yield owner
    finally:
        with _lock:
            _active_sessions.discard(sid)


def _myai_update_session(request, sid, manager, **changes):
    with _myai_session_change(request, sid) as owner, SessionLocal() as db:
        row = db.query(DbSession).filter_by(id=sid, owner=owner).first()
        if row is None:
            raise HTTPException(404, 'Gespräch nicht gefunden')
        for key, value in changes.items():
            setattr(row, key, value)
        row.updated_at = utcnow_naive()
        if 'folder' in changes:
            # AF3: the chat changed or left its project: mail excerpts that no project switch covers any more go.
            from myai.project_overview import prune_excerpts

            db.flush()
            prune_excerpts(db, owner)
        db.commit()
        cached = manager.sessions.get(sid)
        if cached and cached.owner == owner:
            for key, value in changes.items():
                if hasattr(cached, key):
                    setattr(cached, key, value)


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["sessions"])


def _current_user_is_admin(request: Request, user: str | None) -> bool:
    if not user:
        return False
    auth_mgr = getattr(request.app.state, "auth_manager", None)
    is_admin = getattr(auth_mgr, "is_admin", None)
    if not callable(is_admin):
        return False
    try:
        return bool(is_admin(user))
    except Exception:
        return False


_HIDDEN_SYSTEM_SESSION_NAMES = {
    "[Task] Chat Sessions Tidy",
    "[Task] Documents Tidy",
    "[Task] Memory Tidy",
    "[Task] Research Tidy",
    "[Task] Email Mark Boundaries",
    "[Task] Email Tags",
    "[Task] Skills Audit",
}


def setup_session_routes(
    session_manager: SessionManager,
    config: dict,
    webhook_manager=None,
    upload_handler=None,
):
    """Setup session routes with the provided manager and config"""

    @router.get("/sessions")
    def list_sessions(request: Request):
        user = effective_user(request)
        active_incognito_id = str(request.query_params.get("active_incognito_id") or "").strip()
        # Lazy purge: incognito sessions are ephemeral by design — wipe leftovers
        # from the DB and session_manager so they vanish on the next page refresh.
        # BUT: skip sessions that were created within the last 10 minutes.
        # Without that guard, the purge nukes the active "Nobody" session on the
        # very first /api/sessions call after creation, killing the in-flight
        # chat. The frontend's own _cleanupIncognitoSessions handler knows which
        # session is current and won't delete the live one — this server-side
        # purge exists only to catch ghosts the frontend missed (tab close,
        # crash). Only clean up rows old enough to be definitely orphaned.
        try:
            from datetime import timedelta as _td

            _cutoff = utcnow_naive() - _td(minutes=10)
            _purge_db = SessionLocal()
            try:
                from myai.base.database import ChatMessage as _DbMsg

                _ghosts = (
                    _purge_db.query(DbSession)
                    .filter(
                        DbSession.name.in_(("Nobody", "Incognito")),
                        DbSession.created_at < _cutoff,
                    )
                    .all()
                )
                for _g in _ghosts:
                    if active_incognito_id and _g.id == active_incognito_id:
                        continue
                    _purge_db.query(_DbMsg).filter(_DbMsg.session_id == _g.id).delete()
                    _purge_db.delete(_g)
                    if hasattr(session_manager, "delete_session"):
                        try:
                            session_manager.delete_session(_g.id)
                        except Exception:
                            pass
                if _ghosts:
                    _purge_db.commit()
            finally:
                _purge_db.close()
        except Exception:
            pass
        user_sessions = session_manager.get_sessions_for_user(user)
        # Fetch folder info from DB for each session
        db = SessionLocal()
        try:
            folder_map = {}
            token_map = {}
            important_map = {}
            created_map = {}
            updated_map = {}
            last_msg_map = {}
            mode_map = {}
            msg_count_map = {}
            q = db.query(
                DbSession.id,
                DbSession.folder,
                DbSession.total_input_tokens,
                DbSession.total_output_tokens,
                DbSession.is_important,
                DbSession.created_at,
                DbSession.updated_at,
                DbSession.last_message_at,
                DbSession.mode,
                DbSession.message_count,
            ).filter(DbSession.archived == False)
            q = owner_filter(q, DbSession, user)
            rows = q.all()
            from myai.base.database import trashed_chat_ids

            in_trash = set(db.execute(trashed_chat_ids()).scalars())
            for row in rows:
                folder_map[row.id] = row.folder
                token_map[row.id] = (row.total_input_tokens or 0) + (row.total_output_tokens or 0)
                important_map[row.id] = row.is_important or False
                created_map[row.id] = row.created_at.isoformat() if row.created_at else None
                updated_map[row.id] = row.updated_at.isoformat() if row.updated_at else None
                # Fall back to updated_at then created_at so sessions that
                # predate the column (or have no messages) still sort sanely.
                last_msg_map[row.id] = (
                    row.last_message_at.isoformat()
                    if row.last_message_at
                    else (
                        row.updated_at.isoformat()
                        if row.updated_at
                        else (row.created_at.isoformat() if row.created_at else None)
                    )
                )
                mode_map[row.id] = row.mode
                msg_count_map[row.id] = row.message_count or 0
            # Sessions with active documents that have content
            from sqlalchemy import func

            doc_session_ids = set(
                r[0]
                for r in owner_filter(
                    db.query(Document.session_id).filter(
                        Document.is_active == True,
                        Document.current_content != None,
                        func.trim(Document.current_content) != "",
                    ),
                    Document,
                    user,
                )
                .distinct()
                .all()
            )
            img_session_ids = set(
                r[0]
                for r in owner_filter(
                    db.query(GalleryImage.session_id).filter(GalleryImage.session_id != None), GalleryImage, user
                )
                .distinct()
                .all()
            )
        finally:
            db.close()

        sessions = [
            {
                "id": s.id,
                "name": s.name,
                "model": _public_model(s.name, s.model),
                "endpoint_url": s.endpoint_url,
                "rag": s.rag,
                "archived": s.archived,
                "folder": folder_map.get(s.id),
                "total_tokens": token_map.get(s.id, 0),
                "is_important": important_map.get(s.id, False),
                "created_at": created_map.get(s.id),
                "updated_at": updated_map.get(s.id),
                "last_message_at": last_msg_map.get(s.id),
                "has_documents": s.id in doc_session_ids,
                "has_images": s.id in img_session_ids,
                "mode": mode_map.get(s.id),
                "message_count": msg_count_map.get(s.id, 0),
            }
            for s in user_sessions.values()
            if not s.archived
            and s.id not in in_trash
            and (s.name or "").strip() not in ("Nobody", "Incognito")
            and (s.name or "").strip() not in _HIDDEN_SYSTEM_SESSION_NAMES
        ]

        return sessions

    @router.patch("/session/{sid}")
    def rename_session(
        request: Request,
        sid: str,
        name: str = Form(None),
        folder: str = Form(None),
        model: str = Form(None),
        endpoint_url: str = Form(None),
        endpoint_id: str = Form(None),
    ):
        if model is not None or endpoint_url is not None or endpoint_id is not None:
            raise HTTPException(422, 'Bitte Modell und Anbieter im Chat auswählen.')
        changes = {}
        if name is not None:
            if not name.strip() or len(name.strip()) > 120:
                raise HTTPException(422, 'Der Gesprächsname braucht 1 bis 120 Zeichen.')
            changes['name'] = name.strip()
        if folder is not None:
            if len(folder) > 200:
                raise HTTPException(422, 'Der Ordnername ist zu lang.')
            changes['folder'] = folder or None
        _myai_update_session(request, sid, session_manager, **changes)
        return {'id': sid, **changes}

    @router.delete("/session/{sid}")
    def delete_session(request: Request, sid: str):
        """„Chat löschen“: the chat goes into the Papierkorb (myai.trash) for 30 days.

        A chat that lives only in memory (never saved) has nothing to keep and goes at once.
        """
        from myai import trash

        with _myai_session_change(request, sid) as owner:
            with SessionLocal.begin() as db:
                if db.query(DbSession.id).filter_by(id=sid).first() is None:
                    if session_manager.delete_session(sid):
                        return {"status": "deleted"}
                    raise HTTPException(404, "Gespräch nicht gefunden")
                trash.trash_chat(db, owner, sid)
            from myai.agent_work_routes import set_aside_chat

            set_aside_chat(owner, sid)
            session_manager.sessions.pop(sid, None)
            return {"status": "trashed", "id": sid, "days": trash.DAYS}

    @router.post("/session/{sid}/archive")
    def archive_session(request: Request, sid: str):
        """Archive a session, keeping its data but removing it from active sessions."""
        _myai_update_session(request, sid, session_manager, archived=True)
        return {'status': 'archived'}

    @router.post("/session/{sid}/restore")
    @router.post("/session/{sid}/unarchive")
    def unarchive_session(request: Request, sid: str):
        """Restore an archived session back to the active session list."""
        _myai_update_session(request, sid, session_manager, archived=False)
        return {'status': 'unarchived'}

    @router.get("/sessions/archived")
    def list_archived_sessions(
        request: Request, search: str = "", offset: int = 0, limit: int = 20, sort: str = "recent", model: str = ""
    ):
        """List archived sessions for the archive browser."""
        user = effective_user(request)
        db = SessionLocal()
        try:
            from myai.base.database import not_in_trash

            q = db.query(DbSession).filter(DbSession.archived == True, not_in_trash(DbSession.id))
            if not user:
                raise HTTPException(403, "Authentication required")
            q = q.filter(DbSession.owner == user)
            if search:
                safe_search = search.replace('%', r'\%').replace('_', r'\_')
                q = q.filter(DbSession.name.ilike(f"%{safe_search}%", escape='\\'))
            if model:
                # Contains match (mirrors the name filter above). The old
                # f"%{model}" was a SUFFIX-only match, so filtering by "gpt-4"
                # dropped "gpt-4o" and over-matched on shared suffixes; it also
                # left LIKE wildcards in the user value unescaped.
                safe_model = model.replace('%', r'\%').replace('_', r'\_')
                q = q.filter(DbSession.model.ilike(f"%{safe_model}%", escape='\\'))
            total = q.count()
            sort_map = {
                "recent": DbSession.updated_at.desc(),
                "oldest": DbSession.updated_at.asc(),
                "most-messages": DbSession.message_count.desc().nulls_last(),
                "alpha": DbSession.name.asc(),
            }
            order = sort_map.get(sort, DbSession.updated_at.desc())
            rows = q.order_by(order).offset(offset).limit(limit).all()
            sessions = []
            for s in rows:
                sessions.append(
                    {
                        "id": s.id,
                        "name": s.name,
                        "model": s.model,
                        "message_count": s.message_count or 0,
                        "created_at": s.created_at.isoformat() if s.created_at else None,
                        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                        "is_important": s.is_important,
                    }
                )
            return {"sessions": sessions, "total": total}
        finally:
            db.close()

    @router.post("/session/{session_id}/important")
    async def mark_session_important(request: Request, session_id: str, important: bool = Form(True)):
        """Mark a session as important to protect it from automatic cleanup."""
        _myai_update_session(request, session_id, session_manager, is_important=important)
        return {'status': 'success', 'is_important': important}

    return router
