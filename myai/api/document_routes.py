"""Document routes — CRUD for living documents with version history."""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from sqlalchemy import and_, case, func, or_
from myai.base.database import ChatMessage, Project, ProjectSource, SessionLocal, Document, DocumentVersion
from myai.base.database import Session as DbSession
from myai.engine.auth_helpers import get_current_user, require_privilege, _auth_disabled
from myai.engine.upload_handler import reserve_upload_references

logger = logging.getLogger(__name__)
# What the person reads when deleting or bringing back a document fails (shown after „Löschen fehlgeschlagen:“).
_DOCUMENT_GONE = "Das Dokument gibt es nicht mehr."
_DOCUMENT_CHANGED = "Das Dokument wurde inzwischen geändert. Bitte die Liste neu laden und es noch einmal versuchen."


class DocumentUserDelete(BaseModel):
    expected_revision: str


class DocumentProjectMove(BaseModel):
    project_id: Optional[str] = None


# MyAI folders: "Zuletzt" is what changed in these days.
RECENT_DAYS = 30


def _get_session_or_404(db, session_id: str, user: Optional[str]):
    session = db.query(DbSession).filter(DbSession.id == session_id).first()
    if not session:
        raise HTTPException(404, "Session not found")
    if user and session.owner != user:
        raise HTTPException(404, "Session not found")
    return session


def _aggregate_language_facets(lang_rows):
    """Sum document counts per display language for the library facet.

    NULL-language and explicit "text" rows share the "text" bucket (the
    language filter treats them as one), so they must be ADDED. The old dict
    comprehension keyed both to "text", silently overwriting one group and
    undercounting the facet versus what the filter actually returns.
    """
    out = {}
    for lang, cnt in lang_rows:
        key = lang or "text"
        out[key] = out.get(key, 0) + cnt
    return out


def _library_language_for_document(doc: Document) -> str:
    """Return the display language used by the document library.

    PDF documents are stored as markdown wrappers that point at the stored
    file and carry its readable text. The library should still
    identify them as PDFs instead of exposing that internal wrapper format.
    """
    from myai.engine.pdf_source import find_source_upload_id

    if find_source_upload_id(doc.current_content or ""):
        return "pdf"
    return doc.language or "text"


def _written_in_chat(db, docs) -> set:
    """Ids of chat documents whose first version MyAI wrote."""
    ids = [doc.id for doc in docs if doc.session_id]
    if not ids:
        return set()
    rows = db.query(DocumentVersion.document_id).filter(
        DocumentVersion.document_id.in_(ids),
        DocumentVersion.version_number == 1,
        DocumentVersion.source == "ai",
    )
    return {row[0] for row in rows}


from myai.api.document_helpers import (
    DocumentCreate,
    DocumentUpdate,
    DocumentPatch,
    DocumentRestore,
    ablage_states,
    add_document,
    apply_document_revision,
    document_revision,
    claim_document_revision,
    _doc_to_dict,
    _version_to_dict,
    _verify_doc_owner,
    _owner_session_filter,
    _assert_pdf_marker_upload_owned,
)


def setup_document_routes(session_manager, upload_handler=None) -> APIRouter:
    def require_documents(request: Request):
        return require_privilege(request, "can_use_documents", fail_closed=True)

    router = APIRouter(tags=["documents"], dependencies=[Depends(require_documents)])
    # Ablage Teil E: after every save the document lies as a copy in the MyAI-Ordner.
    from myai.library import documents as copies

    copies.connect(upload_handler)

    def _reserve_document_uploads(user: Optional[str], content: str) -> None:
        missing_id = reserve_upload_references(upload_handler, user, content)
        if missing_id:
            raise HTTPException(
                409,
                f"Referenced upload is no longer available: {missing_id}",
            )

    # ---- POST /api/document ----
    @router.post("/api/document")
    async def create_document(request: Request, req: DocumentCreate) -> Dict[str, Any]:
        from myai.engine.auth_helpers import require_privilege

        user = require_privilege(request, "can_use_documents")
        db = SessionLocal()
        try:
            chat_message_id = None
            if req.chat_draft is not None:
                if not req.session_id:
                    raise HTTPException(422, 'Ein Schreibauftrag braucht ein MyAI-Gespräch.')
                from myai.assistant import _client_turn_message_id, _owner

                user = _owner(request)
                if not req.chat_draft.instruction.strip():
                    raise HTTPException(422, 'Bitte einen Schreibauftrag eingeben.')
                chat_message_id = _client_turn_message_id(user, req.chat_draft.turn_id)
            # session_id is optional: a doc can be a session-less "library" doc
            # (e.g. files imported from the library) — session_id is nullable and
            # the doc is owner-stamped, so it lives in the library on its own.
            session = None
            if req.session_id:
                # Match the lenient ownership model the rest of the app uses
                # (see _owner_filter): only block when an AUTHENTICATED user is
                # writing into a DIFFERENT user's session. In single-user /
                # unconfigured / localhost-bypass mode, falsey users preserve
                # the existing lenient path.
                session = _get_session_or_404(db, req.session_id, user)

            if chat_message_id:
                if session.mode == 'research':
                    raise HTTPException(409, 'Öffne beim Recherchebericht „Im neuen Chat nachfragen“.')
                from myai.chat_versions import require_free, writing

                # CA1: while a version of this chat is being replaced, nothing else is written into it.
                require_free(session.id)
                doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'myai:chat-document:{chat_message_id}'))
                previous = db.get(ChatMessage, chat_message_id)
                if previous:
                    existing = db.get(Document, doc_id)
                    if (
                        previous.role == 'user'
                        and previous.session_id == session.id
                        and previous.content == req.chat_draft.instruction
                        and existing
                        and existing.owner == user
                        and existing.session_id == session.id
                        and existing.is_active
                    ):
                        return _doc_to_dict(existing)
                    raise HTTPException(409, 'Der Schreibauftrag wurde bereits verarbeitet.')
                from myai.chat_versions import keeping

                if keeping(db, user, chat_message_id):
                    # CA1: the request was edited since and lies in a stored version; its turn is used up.
                    raise HTTPException(409, 'Der Schreibauftrag wurde bereits verarbeitet.')
            else:
                doc_id = str(uuid.uuid4())

            # If no language was supplied (e.g. cloning a doc whose language
            # was never set), detect it from the content rather than storing
            # NULL — which made the editor fall back to plain text. Defaults
            # to markdown for prose.
            language = req.language
            if not language:
                from myai.engine.agent_tools.document_tools import _sniff_doc_language

                language = _sniff_doc_language(req.content)
            if chat_message_id:
                language = 'markdown'

            _reserve_document_uploads(user, req.content)
            _assert_pdf_marker_upload_owned(request, req.content, user, upload_handler)

            owner = user or (session.owner if session else None)
            project_given = 'project_id' in req.model_fields_set
            if project_given:
                from myai.project_items import owned_project

                try:
                    owned_project(db, owner, req.project_id)
                except ValueError as exc:
                    raise HTTPException(404, str(exc)) from None
            doc = add_document(
                db,
                identifier=doc_id,
                session_id=req.session_id,
                title=req.title,
                language=language,
                content=req.content,
                owner=owner,
                source="ai" if chat_message_id else "user",
                project_id=req.project_id,
                project_given=project_given,
            )
            if chat_message_id:
                db.add(
                    ChatMessage(
                        id=chat_message_id, session_id=session.id, role='user', content=req.chat_draft.instruction
                    )
                )
                db.add(
                    ChatMessage(
                        id=str(uuid.uuid4()),
                        session_id=session.id,
                        role='assistant',
                        content=f'Das Dokument ist bereit. [Dokument öffnen](#document-{doc_id})',
                    )
                )
                with writing(session.id, wait=0):
                    db.commit()
            else:
                db.commit()
            db.refresh(doc)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to create document: {e}")
            raise HTTPException(500, f"Failed to create document: {e}")
        finally:
            db.close()

    # ---- GET /api/documents/library ----
    @router.get("/api/documents/library")
    async def documents_library(
        request: Request,
        search: Optional[str] = Query(None),
        language: Optional[str] = Query(None),
        sort: str = Query("recent"),
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=50),
        archived: bool = Query(False),
        project: Optional[str] = Query(None, max_length=256),
        recent: bool = Query(False),
    ) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            from sqlalchemy import or_

            # MyAI folders: a document is in a project only while that project
            # exists for its owner; anything else counts as "Ohne Projekt".
            project_join = and_(Project.id == Document.project_id, Project.owner == Document.owner)
            recent_since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=RECENT_DAYS)
            pdf_marker_cond = or_(
                Document.current_content.like('%<!-- pdf_source upload_id="%'),
                Document.current_content.like('%<!-- pdf_form_source upload_id="%'),
            )
            library_language_expr = case(
                (pdf_marker_cond, "pdf"),
                (Document.language.is_(None), "text"),
                else_=Document.language,
            )
            # Archived view shows ONLY archived docs; the default view excludes
            # them (NULL = legacy rows that predate the column = not archived).
            _arch_cond = (
                (Document.archived == True)
                if archived
                else or_(Document.archived == False, Document.archived.is_(None))
            )
            # Language facet counts (owner-filtered). PDF documents are stored
            # as markdown wrappers, so group by the library display language
            # instead of the raw stored language.
            lang_q = (
                db.query(library_language_expr, func.count(Document.id))
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True)
                .filter(_arch_cond)
            )
            lang_q = _owner_session_filter(lang_q, user)
            lang_rows = lang_q.group_by(library_language_expr).all()
            languages = _aggregate_language_facets(lang_rows)

            # Session count (owner-filtered)
            sc_q = (
                db.query(func.count(func.distinct(Document.session_id)))
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True)
                .filter(_arch_cond)
            )
            sc_q = _owner_session_filter(sc_q, user)
            session_count = sc_q.scalar()

            # Folder counts for the MyAI folder bar (all, recent, per project, none).
            folder_q = (
                db.query(
                    Project.id,
                    func.count(Document.id),
                    func.sum(case((Document.updated_at >= recent_since, 1), else_=0)),
                )
                .select_from(Document)
                .outerjoin(Project, project_join)
                .filter(Document.is_active == True)
                .filter(_arch_cond)
            )
            folder_q = _owner_session_filter(folder_q, user)
            by_project = {
                key: (count, recent_count or 0) for key, count, recent_count in folder_q.group_by(Project.id).all()
            }
            folders = {
                "all": sum(count for count, _ in by_project.values()),
                "recent": sum(recent_count for _, recent_count in by_project.values()),
                "none": by_project.get(None, (0, 0))[0],
                "projects": {key: count for key, (count, _) in by_project.items() if key is not None},
                "recent_days": RECENT_DAYS,
            }
            # Laien-Klicktest P1: the files uploaded into a project lie in its folder too (kind „Datei“).
            # They are no documents: they count only in their project's folder, never in „Alle“.
            files = []
            # The same owner rule as for documents (_owner_session_filter): without a login every project is shown.
            file_owner = user or ("" if user == "" or _auth_disabled() else None)
            if file_owner is not None and not archived:
                file_counts = (
                    db.query(ProjectSource.project_id, func.count(ProjectSource.id))
                    .join(Project, Project.id == ProjectSource.project_id)
                    .filter(Project.owner == file_owner, ProjectSource.kind == "file")
                    .group_by(ProjectSource.project_id)
                    .all()
                )
                for key, count in file_counts:
                    folders["projects"][key] = folders["projects"].get(key, 0) + count
                if project and project != "none" and offset == 0 and not language and not recent:
                    file_q = (
                        db.query(ProjectSource.id, ProjectSource.reference, ProjectSource.title)
                        .join(Project, Project.id == ProjectSource.project_id)
                        .filter(Project.owner == file_owner, Project.id == project, ProjectSource.kind == "file")
                    )
                    for tok in (search or "").split():
                        # „%“ and „_“ in the search are letters, not wildcards.
                        plain = tok.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                        file_q = file_q.filter(ProjectSource.title.ilike(f"%{plain}%", escape="\\"))
                    files = [
                        {"id": key, "upload_id": upload, "title": title, "href": f"/api/upload/{upload}"}
                        for key, upload, title in file_q.order_by(ProjectSource.title, ProjectSource.id).all()
                    ]

            # Base query
            q = (
                db.query(Document, DbSession.name, Project.id, Project.name, Project.package_id)
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .outerjoin(Project, project_join)
                .filter(Document.is_active == True)
                .filter(_arch_cond)
            )
            q = _owner_session_filter(q, user)
            if project == "none":
                q = q.filter(Project.id.is_(None))
            elif project:
                q = q.filter(Project.id == project)
            if recent:
                q = q.filter(Document.updated_at >= recent_since)

            # Search filter — split on whitespace and require EACH term to
            # match (title OR content). A single `%foo bar%` LIKE only matched
            # the exact adjacent phrase, so any multi-word query with a space
            # silently returned nothing. Per-term AND makes "machine learning"
            # match docs containing both words regardless of position/order.
            if search:
                for tok in search.split():
                    term = f"%{tok}%"
                    q = q.filter(Document.title.ilike(term) | Document.current_content.ilike(term))

            # Language filter. "pdf" is a display language derived from the
            # source marker; "markdown" excludes those wrappers.
            if language:
                if language == "text":
                    q = q.filter((Document.language == None) | (Document.language == "text"))
                elif language == "pdf":
                    q = q.filter(pdf_marker_cond)
                else:
                    q = q.filter(Document.language == language)
                    if language == "markdown":
                        q = q.filter(~pdf_marker_cond)

            # Total before pagination
            total = q.count()

            # Sorting
            if sort == "oldest":
                q = q.order_by(Document.created_at.asc())
            elif sort == "alpha":
                q = q.order_by(Document.title.asc())
            else:  # recent
                q = q.order_by(Document.updated_at.desc())

            rows = q.offset(offset).limit(limit).all()
            from_chat = _written_in_chat(db, [doc for doc, *_ in rows])
            ablage = ablage_states(doc.id for doc, *_ in rows)

            documents = []
            for doc, session_name, project_id, project_name, project_area in rows:
                documents.append(
                    {
                        "id": doc.id,
                        "session_id": doc.session_id,
                        "session_name": session_name,
                        "project_id": project_id,
                        "project_name": project_name,
                        # Umbaupaket 13: a document of a Vorhaben carries the add-on's area (None: a normal project).
                        "project_area": project_area,
                        "created_in_chat": doc.id in from_chat,
                        "title": doc.title,
                        "language": _library_language_for_document(doc),
                        "preview": (doc.current_content or "")[:500],
                        "revision": document_revision(doc),
                        "version_count": doc.version_count,
                        "created_at": (doc.created_at.isoformat() + "Z") if doc.created_at else None,
                        "updated_at": (doc.updated_at.isoformat() + "Z") if doc.updated_at else None,
                    }
                )

            for item in documents:
                item.update(ablage.get(item["id"], {}))
            return {
                "documents": documents,
                "files": files,
                "total": total,
                "languages": languages,
                "session_count": session_count,
                "folders": folders,
            }
        except Exception as e:
            logger.error(f"Failed to fetch document library: {e}")
            raise HTTPException(500, f"Failed to fetch document library: {e}")
        finally:
            db.close()

    @router.get("/api/documents/library/removed")
    async def removed_documents_library(request: Request) -> Dict[str, Any]:
        """List deleted documents for the Papierkorb (30 days, then they go for good: myai.trash)."""
        user = get_current_user(request)
        db = SessionLocal()
        try:
            q = (
                db.query(Document, DbSession.name)
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == False)
            )
            # An empty document that was never written holds nothing to recover.
            q = q.filter(or_(Document.version_count > 1, func.trim(func.coalesce(Document.current_content, "")) != ""))
            q = _owner_session_filter(q, user)
            rows = q.order_by(Document.updated_at.desc()).limit(100).all()
            from_chat = _written_in_chat(db, [doc for doc, _ in rows])
            from myai.trash import DAYS, days_left, document_dates

            # Papierkorb: since when each one lies there (a document deleted before the trash existed
            # starts its 30 days now).
            dates = document_dates(db, user, [doc.id for doc, _ in rows if doc.owner == user]) if user else {}
            db.commit()
            return {
                "days": DAYS,
                "documents": [
                    {
                        "id": doc.id,
                        "session_id": doc.session_id,
                        "session_name": session_name,
                        "created_in_chat": doc.id in from_chat,
                        "title": doc.title,
                        "language": _library_language_for_document(doc),
                        "preview": (doc.current_content or "")[:500],
                        "revision": document_revision(doc),
                        "version_count": doc.version_count,
                        "created_at": (doc.created_at.isoformat() + "Z") if doc.created_at else None,
                        "updated_at": (doc.updated_at.isoformat() + "Z") if doc.updated_at else None,
                        "archived": bool(doc.archived),
                        "is_removed": True,
                        "deleted_at": (dates[doc.id].isoformat() + "Z") if doc.id in dates else None,
                        "days_left": days_left(dates[doc.id]) if doc.id in dates else DAYS,
                    }
                    for doc, session_name in rows
                ],
            }
        except Exception as e:
            logger.error(f"Failed to fetch removed documents: {e}")
            raise HTTPException(500, f"Failed to fetch removed documents: {e}")
        finally:
            db.close()

    # ---- GET /api/documents/{session_id} ----
    @router.get("/api/documents/{session_id}")
    async def list_documents(request: Request, session_id: str, metadata_only: bool = False) -> List[Dict[str, Any]]:
        user = require_privilege(request, 'can_use_documents', fail_closed=True)
        db = SessionLocal()
        try:
            if not user:
                if not _auth_disabled():
                    raise HTTPException(403, "Authentication required")
            # v2 review HIGH-9: raise 403 explicitly when the caller
            # can't see this session, instead of returning [] which the
            # UI treats identically to "no docs" and silently masks
            # auth failures.
            _get_session_or_404(db, session_id, user)
            q = db.query(Document).filter(Document.session_id == session_id)
            if metadata_only:
                rows = (
                    q.filter(
                        Document.owner == user,
                        Document.is_active.is_(True),
                        or_(Document.archived.is_(False), Document.archived.is_(None)),
                    )
                    .with_entities(Document.id, Document.title)
                    .order_by(Document.created_at.desc(), Document.id)
                )
                return [{'id': identifier, 'title': title} for identifier, title in rows]
            if user:
                q = q.filter(or_(Document.owner == user, Document.owner.is_(None)))
            docs = q.order_by(Document.created_at.desc()).all()
            return [_doc_to_dict(d) for d in docs]
        finally:
            db.close()

    # ---- GET /api/document/{doc_id} ----
    @router.get("/api/document/{doc_id}")
    async def get_document(request: Request, doc_id: str) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            return {**_doc_to_dict(doc), **ablage_states([doc.id]).get(doc.id, {})}
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/show — „Im Ordner zeigen“ (Ablage Teil E) ----
    @router.post("/api/document/{doc_id}/show")
    async def show_document_copy(request: Request, doc_id: str) -> Dict[str, bool]:
        from myai.library import show
        from myai.library.routes import this_pc

        user = get_current_user(request)
        this_pc(request)  # the file manager opens on this PC only, as for „Deine Dateien“
        with SessionLocal() as db:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, _DOCUMENT_GONE)
            _verify_doc_owner(db, doc, user)
        path = copies.located(doc_id)
        if path is None:
            raise HTTPException(409, "Dieses Dokument liegt nur in MyAI.")
        if not show.show(str(path)):
            raise HTTPException(409, "Der Ordner lässt sich hier nicht öffnen.")
        return {"ok": True}

    # ---- POST /api/document/{doc_id}/outside — „Außerhalb geändert – als neue Fassung übernehmen?“ ----
    @router.post("/api/document/{doc_id}/outside")
    async def take_outside_version(request: Request, doc_id: str, req: DocumentRestore) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, _DOCUMENT_GONE)
            _verify_doc_owner(db, doc, user)
            found = copies.outside(doc_id)
            if found is None:
                raise HTTPException(409, "Die Datei im MyAI-Ordner ist unverändert.")
            _reserve_document_uploads(user, found["text"])
            _assert_pdf_marker_upload_owned(request, found["text"], user, upload_handler)
            before = doc.version_count or 1
            apply_document_revision(
                db, doc, found["text"], req.expected_revision or "", source="user", summary="Außerhalb geändert"
            )
            db.commit()
            db.refresh(doc)
            # „Rückgängig“ brings back the version from before (``/restore/{undo_version}``).
            return {**_doc_to_dict(doc), "undo_version": before}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Taking a changed copy failed (%s)", type(e).__name__)
            raise HTTPException(500, "Das hat nicht geklappt. Bitte gleich noch einmal versuchen.") from e
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/archive — soft-archive / restore ----
    @router.post("/api/document/{doc_id}/archive")
    async def archive_document(request: Request, doc_id: str, archived: bool = Query(True)) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            archived = bool(archived)
            if bool(doc.archived) != archived:
                # Archive/restore changes the library state represented by
                # the card. Advance the revision so a card loaded before this
                # transition cannot later remove the document as if it were
                # still current. Keep this metadata-only change out of the
                # content version history.
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                if doc.updated_at and now <= doc.updated_at:
                    now = doc.updated_at + timedelta(microseconds=1)
                doc.archived = archived
                doc.updated_at = now
            db.commit()
            return {"ok": True, "id": doc_id, "archived": doc.archived}
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/project — file in a MyAI project ----
    @router.post("/api/document/{doc_id}/project")
    async def move_document_to_project(request: Request, doc_id: str, req: DocumentProjectMove) -> Dict[str, Any]:
        from myai.project_items import file_item

        user = require_privilege(request, "can_use_documents", fail_closed=True)
        with SessionLocal.begin() as db:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Dokument nicht gefunden.")
            _verify_doc_owner(db, doc, user)
            before = doc.project_id
            try:
                moved = file_item(db, doc.owner, Document, doc_id, req.project_id)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from None
            if not moved:
                raise HTTPException(404, "Dokument nicht gefunden.")
            if before and req.project_id and req.project_id != before:
                # O1: in another project it lies at the top there; should it come back here, at the top here too.
                from myai import project_workspace

                left = db.query(Project).filter_by(id=before, owner=doc.owner).one_or_none()
                if left is not None:
                    project_workspace.forget(left, doc_id)
        return {"ok": True, "id": doc_id, "project_id": req.project_id}

    # ---- POST /api/documents/export-zip — bundle selected docs into a .zip ----

    # ---- PUT /api/document/{doc_id} — user manual edit ----
    # MyAI: typing goes into one version for up to VERSION_COALESCE_SECONDS
    # from its first change, so the history gets at most one new entry per
    # ten minutes of writing. Closing the document ("Editing finished"),
    # "Fassung merken" and every change by MyAI end it earlier. When the
    # typing version started is kept in memory; after a restart its last
    # change counts as the start.
    VERSION_COALESCE_SECONDS = 600
    typing_started = {}

    def _typing_start(version):
        started = typing_started.get(version.id)
        if started is None:
            started = version.created_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            typing_started[version.id] = started
        return started

    def _remember_typing(version_id, now):
        for key, started in list(typing_started.items()):
            if (now - started).total_seconds() > VERSION_COALESCE_SECONDS:
                del typing_started[key]
        typing_started[version_id] = now

    @router.put("/api/document/{doc_id}")
    async def update_document(request: Request, doc_id: str, req: DocumentUpdate) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            incoming_content = req.content
            if req.expected_revision is not None and req.expected_revision != document_revision(doc):
                raise HTTPException(409, "Document changed; reload before saving")

            # Skip if content is identical unless the caller explicitly wants
            # a checkpoint version from the current editor state.
            if doc.current_content == incoming_content and not req.force_version:
                return _doc_to_dict(doc)

            latest_ver = (
                db.query(DocumentVersion)
                .filter(
                    DocumentVersion.document_id == doc_id,
                )
                .order_by(DocumentVersion.version_number.desc())
                .first()
            )
            # MyAI: keeping a version of unchanged text adds no duplicate. A
            # typing version that already holds the text is kept as it is
            # instead of being overwritten by later typing.
            if (
                req.force_version
                and latest_ver
                and doc.current_content == incoming_content
                and latest_ver.content == incoming_content
            ):
                if latest_ver.source == "user" and latest_ver.summary == "Manual edit":
                    latest_ver.summary = req.summary or "Saved version"
                    db.commit()
                    db.refresh(doc)
                return _doc_to_dict(doc)

            _reserve_document_uploads(user, incoming_content)
            _assert_pdf_marker_upload_owned(request, incoming_content, user, upload_handler)

            # Check if we can coalesce with the latest version
            now = datetime.now(timezone.utc)
            coalesced = False
            if (
                latest_ver
                and latest_ver.version_number > 1
                and latest_ver.source == "user"
                and latest_ver.summary == "Manual edit"
                and not req.force_version
            ):
                age = (now - _typing_start(latest_ver)).total_seconds()
                if age < VERSION_COALESCE_SECONDS:
                    # Update the existing version in-place
                    latest_ver.content = incoming_content
                    latest_ver.created_at = now
                    if req.summary:
                        latest_ver.summary = req.summary
                    coalesced = True

            new_ver = doc.version_count if coalesced else (doc.version_count or 1) + 1
            claim_document_revision(db, doc, req.expected_revision, incoming_content, new_ver)

            if not coalesced:
                ver = DocumentVersion(
                    id=str(uuid.uuid4()),
                    document_id=doc_id,
                    version_number=new_ver,
                    content=incoming_content,
                    summary=req.summary or "Manual edit",
                    source="user",
                )
                db.add(ver)
                if ver.summary == "Manual edit":
                    _remember_typing(ver.id, now)

            db.commit()
            db.refresh(doc)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Failed to update document: {e}")
        finally:
            db.close()

    # ---- PATCH /api/document/{doc_id} — metadata only ----
    @router.patch("/api/document/{doc_id}")
    async def patch_document(request: Request, doc_id: str, req: DocumentPatch) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            if req.expected_revision is not None:
                claim_document_revision(db, doc, req.expected_revision, doc.current_content, doc.version_count)
            if req.title is not None:
                doc.title = req.title
            if req.language is not None:
                doc.language = req.language
            if req.session_id is not None:
                # Empty string = unlink from session
                if req.session_id:
                    _get_session_or_404(db, req.session_id, user)
                doc.session_id = req.session_id if req.session_id else None
                if not req.session_id:
                    # Tab closed / doc detached from its session — drop the
                    # in-memory active-doc pointer so the last-resort injection
                    # path doesn't re-surface this doc in a later chat (#1160).
                    try:
                        from myai.engine.agent_tools.document_tools import clear_active_document

                        clear_active_document(doc_id)
                    except Exception as e:
                        logger.warning("Failed to clear active document %r on detach", doc_id, exc_info=e)
            db.commit()
            db.refresh(doc)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- DELETE /api/document/{doc_id} — soft delete for transient editor flows ----

    @router.delete("/api/document/{doc_id}")
    async def delete_document(request: Request, doc_id: str) -> Dict[str, str]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            doc.is_active = False
            # Transient compose/editor flows use this endpoint to close a doc;
            # keep it recoverable (Papierkorb, 30 days) and retain its version history.
            if doc.owner:
                from myai.trash import DOCUMENT, mark

                mark(db, doc.owner, DOCUMENT, doc_id)
            try:
                from myai.engine.agent_tools.document_tools import clear_active_document

                clear_active_document(doc_id)
            except Exception:
                pass
            db.commit()
            return {"status": "deleted", "id": doc_id}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- DELETE /api/document/{doc_id}/user-delete — revision-guarded library delete ----
    @router.delete("/api/document/{doc_id}/user-delete")
    async def user_delete_document(request: Request, doc_id: str, req: DocumentUserDelete) -> Dict[str, str]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, _DOCUMENT_GONE)
            _verify_doc_owner(db, doc, user)
            if not req.expected_revision:
                raise HTTPException(409, _DOCUMENT_CHANGED)
            if req.expected_revision != document_revision(doc):
                raise HTTPException(409, _DOCUMENT_CHANGED)

            # This user-facing delete is soft: stale cards cannot remove newer
            # edits, and the document body/history remain available for recovery.
            old_content = doc.current_content
            old_count = doc.version_count
            old_updated = doc.updated_at
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if old_updated and now <= old_updated:
                now = old_updated + timedelta(microseconds=1)
            with db.no_autoflush:
                changed = (
                    db.query(Document)
                    .filter(
                        Document.id == doc_id,
                        Document.current_content == old_content,
                        Document.version_count == old_count,
                        Document.updated_at == old_updated,
                        Document.is_active == True,
                    )
                    .update({Document.is_active: False, Document.updated_at: now}, synchronize_session=False)
                )
            if changed != 1:
                raise HTTPException(409, _DOCUMENT_CHANGED)
            from myai.trash import document_deleted

            # Papierkorb: from now on it has 30 days (a date left from before starts anew).
            document_deleted(db, doc.owner, doc_id, now)
            # Drop the in-memory active-doc pointer so removed content is not
            # injected into a later, unrelated chat.
            try:
                from myai.engine.agent_tools.document_tools import clear_active_document

                clear_active_document(doc_id)
            except Exception:
                pass
            db.commit()
            db.refresh(doc)
            # „Rückgängig“ brings it back with this revision, the same check as „Zurückholen“.
            return {"status": "removed", "id": doc_id, "revision": document_revision(doc)}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Document removal or restore failed (%s)", type(e).__name__)
            raise HTTPException(500, "Das hat nicht geklappt. Bitte gleich noch einmal versuchen.") from e
        finally:
            db.close()

    @router.post("/api/document/{doc_id}/restore-removed")
    async def restore_removed_document(request: Request, doc_id: str, req: DocumentUserDelete) -> Dict[str, str]:
        """Restore a user-removed document without changing its archive state."""
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, _DOCUMENT_GONE)
            _verify_doc_owner(db, doc, user)
            if not req.expected_revision:
                raise HTTPException(409, _DOCUMENT_CHANGED)
            if req.expected_revision != document_revision(doc):
                raise HTTPException(409, _DOCUMENT_CHANGED)

            old_content = doc.current_content
            old_count = doc.version_count
            old_updated = doc.updated_at
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if old_updated and now <= old_updated:
                now = old_updated + timedelta(microseconds=1)
            with db.no_autoflush:
                changed = (
                    db.query(Document)
                    .filter(
                        Document.id == doc_id,
                        Document.current_content == old_content,
                        Document.version_count == old_count,
                        Document.updated_at == old_updated,
                        Document.is_active == False,
                    )
                    .update({Document.is_active: True, Document.updated_at: now}, synchronize_session=False)
                )
            if changed != 1:
                raise HTTPException(409, _DOCUMENT_CHANGED)
            from myai.trash import DOCUMENT, unmark

            unmark(db, DOCUMENT, doc_id)
            db.commit()
            db.refresh(doc)
            return {"status": "restored", "id": doc_id, "revision": document_revision(doc)}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Document removal or restore failed (%s)", type(e).__name__)
            raise HTTPException(500, "Das hat nicht geklappt. Bitte gleich noch einmal versuchen.") from e
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/versions ----
    @router.get("/api/document/{doc_id}/versions")
    async def list_versions(
        request: Request,
        doc_id: str,
        metadata_only: bool = False,
        limit: Optional[int] = Query(None, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> List[Dict[str, Any]]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # Verify ownership before listing versions
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            query = (
                db.query(DocumentVersion)
                .filter(DocumentVersion.document_id == doc_id)
                .order_by(DocumentVersion.version_number.desc())
                .offset(offset)
            )
            if limit is not None:
                query = query.limit(limit)
            if metadata_only:
                from sqlalchemy.orm import load_only

                query = query.options(
                    load_only(
                        DocumentVersion.id,
                        DocumentVersion.version_number,
                        DocumentVersion.summary,
                        DocumentVersion.source,
                        DocumentVersion.created_at,
                    )
                )
            versions = query.all()
            return [
                {
                    "id": v.id,
                    "version_number": v.version_number,
                    **({} if metadata_only else {"content": v.content}),
                    "summary": v.summary,
                    "source": v.source,
                    "created_at": (v.created_at.isoformat() + "Z") if v.created_at else None,
                }
                for v in versions
            ]
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/version/{num} ----
    @router.get("/api/document/{doc_id}/version/{num}")
    async def get_version(request: Request, doc_id: str, num: int) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # Verify ownership
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            ver = (
                db.query(DocumentVersion)
                .filter(
                    DocumentVersion.document_id == doc_id,
                    DocumentVersion.version_number == num,
                )
                .first()
            )
            if not ver:
                raise HTTPException(404, "Version not found")
            return _version_to_dict(ver)
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/restore/{num} ----
    @router.post("/api/document/{doc_id}/restore/{num}")
    async def restore_version(
        request: Request, doc_id: str, num: int, req: Optional[DocumentRestore] = None
    ) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            old_ver = (
                db.query(DocumentVersion)
                .filter(
                    DocumentVersion.document_id == doc_id,
                    DocumentVersion.version_number == num,
                )
                .first()
            )
            if not old_ver:
                raise HTTPException(404, "Version not found")

            if req and req.expected_revision is not None and req.expected_revision != document_revision(doc):
                raise HTTPException(409, "Document changed; reload before saving")
            _reserve_document_uploads(user, old_ver.content)
            _assert_pdf_marker_upload_owned(request, old_ver.content, user, upload_handler)
            new_ver_num = (doc.version_count or 1) + 1
            claim_document_revision(db, doc, req.expected_revision if req else None, old_ver.content, new_ver_num)
            ver = DocumentVersion(
                id=str(uuid.uuid4()),
                document_id=doc_id,
                version_number=new_ver_num,
                content=old_ver.content,
                summary=f"Restored from v{num}",
                source="user",
            )
            db.add(ver)
            db.commit()
            db.refresh(doc)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- POST /api/documents/tidy — clean up broken/empty documents ----

    # ---- POST /api/documents/ai-tidy — AI-powered cleanup of junk/test documents ----

    return router
