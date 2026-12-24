"""Owner-scoped MyAI Projects.

The existing ``sessions.folder`` column remains the chat-to-project assignment
for backwards compatibility.  Project rows add shared instructions and
background context without duplicating chat history or exposing it across
owners.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func

from myai.base.database import ChatMessage, Project, ProjectSource, Session as DbSession, SessionLocal, not_in_trash
from myai import literature_collection as literature
from myai import project_board as pinboard
from myai import project_workspace as shelf
from myai.library import place as library_place
from myai.library import scan as library_scan
from myai.library.uploads import follow_project
from myai import project_overview as overview
from myai import project_sheet as sheet
from myai import project_sources as sources
from myai import project_copy
from myai import project_look
from myai import project_items as kinds
from myai import upkeep
from myai.engine.auth_helpers import require_privilege, require_user


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectWrite(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=12000)
    context: str = Field(default="", max_length=50000)


class ProjectUpdate(BaseModel):
    instructions: str = Field(default="", max_length=12000)
    context: str = Field(default="", max_length=50000)


class ProjectCopy(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


class ProjectCopyUndo(BaseModel):
    undo: str = Field(..., min_length=1, max_length=128)


class ProjectRename(BaseModel):
    old_name: str = Field(..., min_length=1, max_length=120)
    new_name: str = Field(..., min_length=1, max_length=120)


class ProjectSourceWrite(BaseModel):
    kind: Literal['file', 'document', 'answer']
    reference: str = Field(..., min_length=1, max_length=256)
    # „Rückgängig“ after „Entfernen“: the folder the file lay in (an upload only).
    folder: str | None = Field(default=None, max_length=40)
    # Paket 16b: a picture (``host.storeImage`` of an add-on); only in a Vorhaben of an add-on, only a cleaned picture.
    picture: bool = False


class LookWrite(BaseModel):
    """„Aussehen von Word und PDF“ (myai.project_look): the form as it was saved. ``upload``: the logo (None: none)."""

    kopf: str = Field(default='', max_length=400)
    fuss: str = Field(default='', max_length=400)
    schrift: str = Field(default='', max_length=40)
    upload: str | None = Field(default=None, max_length=256)
    # The look's time the form was opened with (0: nothing saved yet); a change made since is not overwritten.
    expected: int = Field(..., ge=0, lt=2**53)


class FolderWrite(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    # „Rückgängig“ after deleting a folder: the same folder with the files that lay in it.
    id: str | None = Field(default=None, max_length=40)
    items: list[str] = Field(default_factory=list, max_length=shelf.MAX_PLACES)


class FolderRename(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class FilePlace(BaseModel):
    folder: str | None = Field(default=None, max_length=40)


class ChatPin(BaseModel):
    pinned: bool


class PagesHidden(BaseModel):
    """Pages of a Vorhaben taken out of its list, or brought back (myai.project_workspace, key ``hidden``)."""

    pages: list[str] = Field(..., min_length=1, max_length=shelf.MAX_HIDDEN)
    hidden: bool


class BoardChange(BaseModel):
    """One change of the pinboard (myai.project_board.change); „Rückgängig“ of a removal is ``restore``."""

    op: Literal['add', 'move', 'remove', 'restore', 'adopt']
    tile: str | None = Field(default=None, max_length=120)
    kind: str | None = Field(default=None, max_length=120)
    index: int | None = Field(default=None, ge=0, le=1000)
    # ``adopt``: the order this device kept before the pinboard belonged to the project.
    order: list[str] | None = Field(default=None, max_length=2 * pinboard.MAX_TILES)
    # ``restore`` from the removal's message: the removal's stamp, so a change from elsewhere since is not undone.
    since: int | None = Field(default=None, ge=0, le=2**53 - 1)


class OverviewRequest(BaseModel):
    """One of the two: a chat (what MyAI gets there) or a project (its tab „Wissen“, without a chat's mails)."""

    session_id: str | None = Field(default=None, min_length=1, max_length=250)
    project_id: str | None = Field(default=None, min_length=1, max_length=250)
    timezone: str | None = Field(default=None, max_length=80)


class SheetLine(BaseModel):
    """The person's version of one line of part C: corrected („set“), deleted („gone“) or back to MyAI („off“)."""

    state: Literal['set', 'gone', 'off']
    text: str = Field(default='', max_length=upkeep.MAX_LINE)


class SheetLineBack(BaseModel):
    """„Rückgängig“ after a correction: the person's version before it (None: there was none)."""

    before: SheetLine | None = None


class SheetUndo(BaseModel):
    at: int = Field(..., gt=0, lt=upkeep.MAX_STAMP)


class SourceMode(BaseModel):
    always: bool


class MailExcerptSwitch(BaseModel):
    enabled: bool


class EventFiling(BaseModel):
    uid: str = Field(..., min_length=1, max_length=400)
    filed: bool = True


class LiteratureAdd(BaseModel):
    """Which works of which stored answer go into the collection; the works themselves come from that answer."""

    session_id: str = Field(..., min_length=1, max_length=250)
    message_id: str = Field(..., min_length=1, max_length=250)
    works: Literal['all'] | list[str] = Field(...)


class LiteratureRestore(BaseModel):
    undo: str = Field(..., min_length=1, max_length=64)


class LiteratureChange(BaseModel):
    thumb: Literal[-1, 0, 1] | None = None
    note: str | None = Field(default=None, max_length=literature.MAX_NOTE)


def _signed_in(request: Request) -> str:
    """The overview holds rights and mail lines: it needs a known person, never the anonymous mode."""
    owner = require_user(request)
    if not owner:
        raise HTTPException(401, "Anmeldung erforderlich")
    return owner


def _no_tool(request: Request) -> None:
    from myai.base.middleware import INTERNAL_TOOL_HEADER

    if (getattr(request, "headers", None) or {}).get(INTERNAL_TOOL_HEADER):
        raise HTTPException(401, "Anmeldung erforderlich")


def _person(request: Request) -> str:
    """The project sheet is changed by the person only, never by a tool call of a model (like „Über dich“)."""
    owner = _signed_in(request)
    _no_tool(request)
    return owner


def _clean_name(value: str) -> str:
    try:
        return kinds.clean_name(value)
    except kinds.ProjectError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _project_payload(
    project: Project | None, name: str, chat_count: int = 0, updated_at=None, *, source_count: int = 0
) -> dict:
    if project is not None:
        payload = project.to_dict()
        payload["has_context"] = bool(
            source_count or (project.instructions or "").strip() or (project.context or "").strip()
        )
        # O1: the chats pinned in the project's bar, first in it (a chat that left the project is skipped there).
        payload["pinned"] = shelf.pinned_chats(project)
        payload["hidden_pages"] = shelf.hidden_pages(project)
    else:
        payload = {
            "id": "",
            "name": name,
            "instructions": "",
            "context": "",
            "created_at": None,
            "updated_at": updated_at.isoformat() if updated_at else None,
            "has_context": False,
            "pinned": [],
        }
    # Umbaupaket 13: the add-on whose area a project belongs to (None: a normal project).
    payload["area"] = project.package_id if project is not None else None
    payload["chat_count"] = int(chat_count or 0)
    return payload


@router.get("")
def list_projects(areas: bool = False, owner: str = Depends(require_user)):
    """List real projects plus legacy session folders awaiting context setup.

    Normal projects only: a Vorhaben in an add-on's area is listed there and nowhere else (myai.project_items).
    ``areas`` adds them, each with its ``area``, for looking up the project of an open chat or tab, never to offer.
    """
    owner_key = owner or ""
    db = SessionLocal()
    try:
        rows = db.query(Project).filter(Project.owner == owner_key)
        project_rows = rows.all() if areas else rows.filter(kinds.NORMAL).all()
        hidden = {} if areas else kinds.area_names(db, owner_key)
        projects_by_name = {row.name: row for row in project_rows}
        source_counts = dict(
            db.query(ProjectSource.project_id, func.count(ProjectSource.id))
            .join(Project, Project.id == ProjectSource.project_id)
            .filter(Project.owner == owner_key)
            .group_by(ProjectSource.project_id)
            .all()
        )

        session_query = db.query(
            DbSession.folder,
            func.count(DbSession.id),
            func.max(DbSession.last_message_at),
            func.max(DbSession.updated_at),
        ).filter(
            DbSession.archived == False,  # noqa: E712
            not_in_trash(DbSession.id),
            DbSession.folder != None,  # noqa: E711
            DbSession.owner == owner_key,
        )
        session_rows = session_query.group_by(DbSession.folder).all()

        counts = {}
        activity = {}
        for folder, count, last_message_at, updated_at in session_rows:
            name = str(folder or "").strip()
            if not name or name in kinds.SYSTEM_NAMES or name in hidden:
                continue
            counts[name] = int(count or 0)
            activity[name] = last_message_at or updated_at

        names = set(projects_by_name) | set(counts)
        payload = [
            _project_payload(
                projects_by_name.get(name),
                name,
                counts.get(name, 0),
                activity.get(name),
                source_count=source_counts.get(projects_by_name[name].id, 0) if name in projects_by_name else 0,
            )
            for name in names
        ]
        payload.sort(
            key=lambda item: str(item.get("updated_at") or ""),
            reverse=True,
        )
        return payload
    finally:
        db.close()


def _refused(exc: kinds.ProjectError):
    return HTTPException(exc.status, str(exc))


@router.post("")
def create_project(data: ProjectWrite, owner: str = Depends(require_user)):
    """Create a normal project, or turn an existing legacy folder into one."""
    owner_key = owner or ""
    db = SessionLocal()
    try:
        try:
            project = kinds.find_or_add(db, owner_key, data.name)
        except kinds.ProjectError as exc:
            raise _refused(exc) from None
        if 'instructions' in data.model_fields_set:
            project.instructions = data.instructions.strip()
        if 'context' in data.model_fields_set:
            project.context = data.context.strip()
        db.commit()
        db.refresh(project)
        count_query = db.query(func.count(DbSession.id)).filter(
            DbSession.archived == False,  # noqa: E712
            not_in_trash(DbSession.id),
            DbSession.folder == project.name,
            DbSession.owner == owner_key,
        )
        return _project_payload(project, project.name, count_query.scalar() or 0)
    finally:
        db.close()


@router.get("/{project_id}/copy")
def copy_name(project_id: str, request: Request):
    """The name „Kopie anlegen …“ proposes: the next month when the name ends on one, else „… (Kopie)“."""
    _no_tool(request)
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        return {"name": project_copy.suggested_name(db, owner, project.name)}


@router.post("/{project_id}/copy")
def copy_project(project_id: str, data: ProjectCopy, request: Request):
    """„Kopie anlegen …“ of a project or Vorhaben: files, views, documents, add-on values (not the chats)."""
    from myai.app.backup_gate import BackupBusy

    _no_tool(request)
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    try:
        packages = getattr(request.app.state, 'packages', None)
        not_copied = {'not_copied': packages.extensions.not_copied} if packages else {}
        made = project_copy.copy(SessionLocal, owner, project_id, data.name, **not_copied)
    except kinds.ProjectError as exc:
        raise _refused(exc) from None
    except BackupBusy as exc:
        raise HTTPException(503, str(exc)) from None
    handler = getattr(request.app.state, 'upload_handler', None)
    for reference in made.pop('uploads'):
        # Ablage: the file lies once, in the folder of the oldest project naming it
        sources.file_changed(handler, owner, reference)
    with SessionLocal() as db:
        project = sources.get_project(db, owner, made['project']['id'])
        made['project'] = _project_payload(
            project, project.name, 0, source_count=len(sources.sources_for(db, project.id).all())
        )
    return made


@router.post("/{project_id}/copy/undo")
def undo_copy(project_id: str, data: ProjectCopyUndo, request: Request):
    """„Rückgängig“ after „Kopie anlegen …“: the copy goes with its documents, unless it was worked in meanwhile."""
    from myai.app.backup_gate import BackupBusy

    _no_tool(request)
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    try:
        return project_copy.undo(
            SessionLocal, owner, project_id, data.undo, getattr(request.app.state, 'upload_handler', None)
        )
    except kinds.ProjectError as exc:
        raise _refused(exc) from None
    except BackupBusy as exc:
        raise HTTPException(503, str(exc)) from None


@router.post("/rename")
def rename_project(data: ProjectRename, owner: str = Depends(require_user)):
    """Rename the durable Project and every chat assignment atomically."""
    owner_key = owner or ""
    new_name = _clean_name(data.new_name)
    with SessionLocal() as db:
        try:
            moved = kinds.rename(db, owner_key, data.old_name, data.new_name)
        except kinds.ProjectError as exc:
            raise _refused(exc) from None
        db.commit()
    follow_project(owner_key, data.old_name, new_name)  # Ablage: its folder in the MyAI-Ordner is renamed too
    return {"name": new_name, "chat_count": moved}


@router.delete("/by-name/{project_name}")
def delete_project_context(project_name: str, request: Request, owner: str = Depends(require_user)):
    """Delete a project; its chats, documents and to-dos stay and go to "Ohne Projekt".

    Its sources go with it; a file uploaded only for it is tidied away later, like after „Entfernen“.
    """
    owner_key = owner or ""
    name = _clean_name(project_name)
    with SessionLocal() as db:
        project_id, files = kinds.remove(db, owner_key, name)
        db.commit()
    kinds.after_remove(owner_key, project_id, files, getattr(request.app.state, 'upload_handler', None))
    return {"deleted": project_id is not None, "name": name}


def _documents_permitted(request):
    try:
        require_privilege(request, "can_use_documents", fail_closed=True)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return False
    return True


@router.post("/overview")
async def chat_overview(data: OverviewRequest, request: Request, owner: str = Depends(_signed_in)):
    """The project sheet's part C: the lists and lines of a project and the text MyAI gets in its chats.

    With ``session_id`` the text of that chat (with the mails opened in it; 404 while the chat is in no project); with
    ``project_id`` the tab „Wissen“ of the view „Projekt“. ``sheet`` holds what the tab shows to change. The same
    rights as in the chat decide what is in the text (myai.project_overview.areas_off). With the excerpt switch on,
    mails opened before it get their excerpt.
    """
    if (data.session_id is None) == (data.project_id is None):
        raise HTTPException(422, "Bitte einen Chat oder ein Projekt angeben.")
    documents_permitted = _documents_permitted(request)
    if data.session_id is not None:
        await overview.fill_excerpts(owner, data.session_id)

    def read():
        with SessionLocal() as db:
            if data.session_id is not None:
                project = overview.chat_project(db, owner, data.session_id)
                if project is None:
                    raise HTTPException(404, "Dieser Chat gehört zu keinem Projekt.")
            else:
                project = sources.get_project(db, owner, data.project_id)
            result = overview.collect(db, owner, project, data.session_id, data.timezone, documents_permitted)
            result["sheet"] = sheet.view(db, owner, project, permitted=documents_permitted)
            return result

    return await asyncio.to_thread(read)


@router.post("/{project_id}/sheet/refresh")
async def refresh_sheet(project_id: str, request: Request, owner: str = Depends(_person)):
    """„Jetzt aktualisieren“: MyAI looks at the project again now (without a model only the lists are tidied)."""
    with SessionLocal() as db:
        sources.get_project(db, owner, project_id)
    try:
        return await upkeep.runner.look(sheet.NAME, owner, project_id, request.app, forced=True)
    except upkeep.Busy:
        raise HTTPException(409, "MyAI aktualisiert das Projektblatt gerade. Gleich ist es fertig.") from None
    except upkeep.TooSoon:
        raise HTTPException(429, "Gerade erst aktualisiert. In ein paar Minuten geht es wieder.") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            503,
            "Das Modell hat gerade nicht geantwortet. Der alte Stand bleibt. Prüfe Internet und Guthaben "
            "und versuche es gleich noch einmal.",
        ) from None


@router.put("/{project_id}/sheet/lines/{key}")
def change_sheet_line(project_id: str, key: str, data: SheetLine, request: Request, owner: str = Depends(_person)):
    """Correct, delete or give back one line of part C. MyAI never writes over it. Answers the version before."""
    permitted = _documents_permitted(request)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        before = sheet.correct(db, owner, project, key, data.state, data.text, permitted=permitted)
    return {"before": before and {"state": before["state"], "text": before["text"]}}


@router.post("/{project_id}/sheet/lines/{key}/back")
def restore_sheet_line(project_id: str, key: str, data: SheetLineBack, request: Request, owner: str = Depends(_person)):
    permitted = _documents_permitted(request)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        sheet.restore(db, owner, project, key, data.before and data.before.model_dump(), permitted=permitted)
    return {"restored": True}


@router.post("/{project_id}/sheet/undo")
def undo_sheet(project_id: str, data: SheetUndo, owner: str = Depends(_person)):
    """„Rückgängig“ under „Was hat sich geändert“: MyAI's last look is undone, line by line."""
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        sheet.undo(project, data.at)
    return {"undone": True}


@router.get("/{project_id}/sheet.md")
def sheet_file(project_id: str, request: Request, owner: str = Depends(_person)):
    """„Als Datei speichern“: the whole sheet as Markdown."""
    from urllib.parse import quote

    permitted = _documents_permitted(request)
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        text = sheet.markdown(db, owner, project, permitted=permitted)
        name = sheet.file_name(project.name)
    return Response(
        text.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"Projektblatt.md\"; filename*=UTF-8''{quote(name, safe='')}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.put("/{project_id}/mail-excerpts")
def set_mail_excerpts(project_id: str, data: MailExcerptSwitch, owner: str = Depends(_signed_in)):
    """The project's second mail switch: may a short excerpt of an opened mail go into the overview?"""
    with SessionLocal() as db:
        sources.get_project(db, owner, project_id)
    allowed, reason = overview.mail_state(owner)
    if data.enabled and not allowed:
        raise HTTPException(409, reason)
    try:
        overview.set_excerpts(owner, project_id, data.enabled)
    except (OSError, ValueError):
        raise HTTPException(503, "Die lokalen Einstellungen konnten nicht gespeichert werden.") from None
    return {"enabled": data.enabled}


@router.get("/event-project")
def event_project(uid: str, owner: str = Depends(_signed_in)):
    """The ⋯ of an appointment (calendar, card in the chat): the project it is filed in, or none."""
    if not 0 < len(uid) <= 400:
        raise HTTPException(422, "Ungültige Angabe.")
    with SessionLocal() as db:
        project_id = overview.filed_project(db, owner, uid.split("::")[0])
        project = db.query(Project).filter_by(id=project_id, owner=owner).first() if project_id else None
        if project is None:
            return {"project": None}
        # A Vorhaben names its add-on's area; the appointment shows the area's sign there (calendar.js).
        area = {"area": project.package_id} if project.package_id else {}
        return {"project": {"id": project.id, "name": project.name, **area}}


# „Dem Projekt zuordnen …“ / „Aus dem Projekt nehmen“ in the ⋯ of an appointment (calendar and card in the chat).
@router.post("/{project_id}/events")
def file_event(project_id: str, data: EventFiling, owner: str = Depends(_signed_in)):
    """File one of the person's appointments in the project, or take it out again (it stays in the calendar)."""
    with SessionLocal.begin() as db:
        project = sources.get_project(db, owner, project_id)
        try:
            found = overview.file_event(db, owner, project, data.uid.split("::")[0], data.filed)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if not found:
            raise HTTPException(404, "Termin nicht gefunden.")
    return {"filed": data.filed}


@router.get("/literature/chat")
def chat_literature(session_id: str, owner: str = Depends(_signed_in)):
    """For the cards of a chat: its project (or none) and the works that are in that project's collection."""
    if not 0 < len(session_id) <= 250:
        raise HTTPException(422, "Ungültige Angabe.")
    with SessionLocal() as db:
        project = overview.chat_project(db, owner, session_id)
        if project is None:
            return {"project": None, "ids": []}
        return {
            "project": {"id": project.id, "name": project.name},
            "ids": literature.known_ids(db, owner, project.id),
        }


@router.post("/{project_id}/literature")
async def add_literature(project_id: str, data: LiteratureAdd, owner: str = Depends(_signed_in)):
    """„Ins Projekt übernehmen“ / „Zur Sammlung“: take works of a stored answer into the project's collection."""
    wanted = data.works
    if wanted != 'all' and (not 0 < len(wanted) <= 200 or any(not literature._WORK.fullmatch(item) for item in wanted)):
        raise HTTPException(400, literature.NOT_IN_CARD)
    return await literature.add(SessionLocal, owner, project_id, data.session_id, data.message_id, wanted)


@router.get("/{project_id}/literature")
def list_literature(project_id: str, owner: str = Depends(_signed_in)):
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        return {"works": literature.listing(db, owner, project.id), "limit": literature.MAX_WORKS}


@router.get("/{project_id}/literature/export")
def export_literature(project_id: str, format: str, owner: str = Depends(_signed_in)):
    """The collection as a file (BibTeX, RIS or CSV), built from what is stored; nothing is fetched."""
    from urllib.parse import quote

    from myai import literature_export

    if format not in literature_export.FORMATS:
        raise HTTPException(422, "Dieses Dateiformat gibt es nicht.")
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        works = literature.listing(db, owner, project.id)
        name = literature_export.file_name(project.name, format)
    text, media_type = literature_export.export(works, format)
    return Response(
        text.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename=\"Literatur.{literature_export.FORMATS[format][0]}\"; "
            f"filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{project_id}/literature/{work_id}")
def read_literature(project_id: str, work_id: str, owner: str = Depends(_signed_in)):
    """One work with its abstract („Zusammenfassung zeigen“)."""
    with SessionLocal() as db:
        sources.get_project(db, owner, project_id)
        return {"abstract": literature.abstract(db, owner, project_id, work_id)}


@router.patch("/{project_id}/literature/{work_id}")
def change_literature(project_id: str, work_id: str, data: LiteratureChange, owner: str = Depends(_signed_in)):
    """The person's thumb („passt“ / „passt nicht“) or note for one work."""
    if data.thumb is None and data.note is None:
        raise HTTPException(422, "Nichts zu ändern.")
    with SessionLocal.begin() as db:
        sources.get_project(db, owner, project_id)
        return literature.change(db, owner, project_id, work_id, thumb=data.thumb, note=data.note)


@router.delete("/{project_id}/literature/{work_id}")
def remove_literature(project_id: str, work_id: str, owner: str = Depends(_signed_in)):
    """Take one work out of the collection; it goes on every device at the next sync. ``undo``: the key for „Rückgängig“."""
    with SessionLocal.begin() as db:
        sources.get_project(db, owner, project_id)
        key = literature.remove(db, owner, project_id, work_id)
    return {"removed": True, "undo": key}


@router.post("/{project_id}/literature/restore")
def restore_literature(project_id: str, data: LiteratureRestore, owner: str = Depends(_signed_in)):
    """„Rückgängig“ after „Entfernen“: the work comes back with thumb and note, also on the other devices."""
    with SessionLocal.begin() as db:
        sources.get_project(db, owner, project_id)
        literature.restore(db, owner, project_id, data.undo)
    return {"restored": True}


@router.get("/{project_id}/sources")
def list_sources(project_id: str, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        rows = sources.sources_for(db, project.id).all()
        docs = sources.owned_documents(db, owner, [row.reference for row in rows if row.kind == 'document'])
        chosen = sheet.modes(db, owner, project)
        return [
            {
                **sources.public_source(row, docs.get(row.reference) if row.kind == 'document' else None),
                **chosen.get(row.id, {'always': False, 'short': False}),
            }
            for row in rows
        ]


@router.post("/{project_id}/sources")
def create_source(project_id: str, data: ProjectSourceWrite, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    values = None
    if data.kind == 'file':
        with SessionLocal() as db:
            project = sources.get_project(db, owner, project_id)
            if data.picture and project.package_id is None:
                raise HTTPException(415, 'Bilder lassen sich nur in einem Vorhaben eines Bereichs ablegen.')
        values = sources.file_values(
            getattr(request.app.state, 'upload_handler', None), owner, data.reference, pictures=data.picture
        )
    with SessionLocal.begin() as db:
        if db.bind.dialect.name == 'sqlite':
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        project = sources.get_project(db, owner, project_id)
        doc = None
        if data.kind == 'document':
            doc = sources.owned_documents(db, owner, [data.reference]).get(data.reference)
            if not doc:
                raise HTTPException(404, 'Dokument nicht gefunden.')
            values = {'title': doc.title[:255]}
        elif data.kind == 'answer':
            match = (
                db.query(ChatMessage, DbSession.name)
                .join(DbSession, DbSession.id == ChatMessage.session_id)
                .filter(
                    ChatMessage.id == data.reference,
                    ChatMessage.role == 'assistant',
                    DbSession.owner == owner,
                    DbSession.folder == project.name,
                    not_in_trash(DbSession.id),
                )
                .one_or_none()
            )
            if match is None:
                raise HTTPException(404, 'Antwort in diesem Projekt nicht gefunden.')
            from myai.base.attachment_refs import strip_inline_data_urls

            text = strip_inline_data_urls(match[0].content)
            values = {
                'title': f'Antwort – {match[1]}'[:255],
                'content': text[: sources.MAX_SOURCE_CHARS],
                'truncated': len(text) > sources.MAX_SOURCE_CHARS,
            }
        known = sources.sources_for(db, project.id).filter_by(kind=data.kind, reference=data.reference).count()
        row = sources.add_source(db, project, data.kind, data.reference, values)
        if data.folder and data.kind == 'file':
            present = {item['id'] for item in shelf.project_files(db, owner, project)}
            try:
                shelf.place(project, row.id, data.folder, present)
            except HTTPException:
                pass  # the folder is gone meanwhile: the file lies at the top
        created = {**sources.public_source(row, doc), 'created': not known}
    if data.kind == 'file':
        sources.file_changed(getattr(request.app.state, 'upload_handler', None), owner, data.reference)
    return created


@router.put("/{project_id}/sources/{source_id}/mode")
def set_source_mode(project_id: str, source_id: str, data: SourceMode, request: Request):
    """„Immer mitgeben“ (short sources only) or „Nur bei Bedarf nachsehen“."""
    _no_tool(request)
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        sheet.set_mode(db, owner, project, source_id, data.always)
    return {"always": data.always}


@router.get("/{project_id}/sources/{source_id}")
def preview_source(project_id: str, source_id: str, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        source = sources.sources_for(db, project.id).filter_by(id=source_id).one_or_none()
        if source is None or source.kind != 'answer':
            raise HTTPException(404, 'Gespeicherte Antwort nicht gefunden.')
        return {"content": source.content}


@router.delete("/{project_id}/sources/{source_id}")
def remove_source(project_id: str, source_id: str, request: Request):
    """Take one source out of the project; the answer names it for „Rückgängig“ (P3)."""
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        source = sources.sources_for(db, project.id).filter_by(id=source_id).one_or_none()
        if source is None:
            return {"removed": True}
        kind, reference, identifier = source.kind, source.reference, project.id
        folder = shelf.folder_of(project, source.id)
        if kind == 'file':
            sources.release_versions(db, project.id, source_id=source.id)
        db.delete(source)
        db.flush()
        if folder:
            shelf.forget(project, source.id)
    if kind == 'file':
        sources.release_file(getattr(request.app.state, 'upload_handler', None), owner, reference)
        _forget_tables(identifier)
    return {"removed": True, "kind": kind, "reference": reference, "folder": folder}


@router.get("/{project_id}/look")
def get_look(project_id: str, request: Request):
    """The project's „Aussehen von Word und PDF“; a project of someone else does not exist."""
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal() as db:
        return project_look.read(db, sources.get_project(db, owner, project_id))


@router.put("/{project_id}/look")
def set_look(project_id: str, data: LookWrite, request: Request):
    """Save the look; „Rückgängig“ saves the earlier one again. A replaced or removed logo stays under „Dateien“."""
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    handler = getattr(request.app.state, 'upload_handler', None)
    with SessionLocal() as db:
        sources.get_project(db, owner, project_id)
    values = project_look.check_logo(handler, owner, data.upload) if data.upload else None
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        project_look.save(db, project, owner, data.model_dump(), values)
        shown = project_look.read(db, project)
    if data.upload:
        sources.file_changed(handler, owner, data.upload)
    return shown


def _forget_tables(project_id):
    """14a: a table opened from the removed file loses it; with no file left, its prepared copy goes."""
    try:
        from myai.tables import store as table_store

        table_store.forget_unreachable(project_id)
    except Exception:
        logger.warning('Prepared tables of a removed file stay for now.', exc_info=True)


def _write(db):
    """One writer at a time: the folders are read, changed and stored as a whole."""
    if db.bind.dialect.name == 'sqlite':
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')


def _present(db, owner, project):
    from myai.tables import files as table_files

    found = {item['id'] for item in shelf.project_files(db, owner, project)}
    return found | {item['id'] for item in table_files.listed(db, owner, project.id)}


@router.delete("/{project_id}/tables/{revision}")
def remove_table_file(project_id: str, revision: str, request: Request):
    """14a A3: take a file opened as a table out of the project („Rückgängig“: ``restore``). Its tables let go of
    it, its reading stays; the bytes stay a day."""
    from myai.tables import files as table_files
    from myai.tables.prepare import TableError

    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    try:
        with SessionLocal.begin() as db:
            project = sources.get_project(db, owner, project_id)
            found = table_files.remove(db, owner, project.id, revision)
            name = found.name
    except TableError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    _forget_tables(project_id)
    return {"removed": True, "revision": revision, "name": name}


@router.post("/{project_id}/tables/{revision}/restore")
def restore_table_file(project_id: str, revision: str, request: Request):
    """„Rückgängig“ after ``remove_table_file``: the file is in the project again (its tables open anew)."""
    from myai.tables import files as table_files
    from myai.tables.prepare import TableError

    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    try:
        with SessionLocal.begin() as db:
            project = sources.get_project(db, owner, project_id)
            found = table_files.restore(db, owner, project.id, revision)
            return {"restored": True, "revision": revision, "name": found.name}
    except TableError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/{project_id}/files")
def list_files(project_id: str, request: Request, notices: bool = False):
    """O1, view „Projekt“: the folders and files of the project (uploads and documents filed in it). With
    ``notices`` (the view „Dateien“) also what MyAI followed in the MyAI-Ordner, said once."""
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal() as db:
        sources.get_project(db, owner, project_id)
    # Ablage B: a look at the MyAI-Ordner first – renamed, moved, changed, missing and new files – on the Ablage's
    # worker; the list waits a few seconds for it, a long look (the first one, many files) goes on behind.
    if library_place.current().folder is not None:
        library_scan.soon(getattr(request.app.state, 'upload_handler', None))
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
        return {
            "project": {"id": project.id, "name": project.name},
            **shelf.listing(db, owner, project),
            "literature": literature.count(db, owner, project.id),
            "notices": library_scan.take(project.id) if notices else [],
        }


@router.post("/{project_id}/folders")
def create_folder(project_id: str, data: FolderWrite, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        return shelf.add_folder(
            project, data.name, folder_id=data.id, items=data.items, present=_present(db, owner, project)
        )


@router.patch("/{project_id}/folders/{folder_id}")
def rename_folder(project_id: str, folder_id: str, data: FolderRename, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        renamed = shelf.rename_folder(project, folder_id, data.name)
        name = project.name
    follow_project(owner, name)
    return renamed


@router.delete("/{project_id}/folders/{folder_id}")
def delete_folder(project_id: str, folder_id: str, request: Request):
    """The files of a deleted folder stay in the project, at the top; the answer names them for „Rückgängig“."""
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        removed = shelf.remove_folder(project, folder_id, _present(db, owner, project))
        name = project.name
    follow_project(owner, name)
    return removed


@router.put("/{project_id}/files/{item_id}/folder")
def move_file(project_id: str, item_id: str, data: FilePlace, request: Request):
    owner = require_privilege(request, 'can_use_documents', fail_closed=True)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner, project_id)
        shelf.place(project, item_id, data.folder, _present(db, owner, project))
        name = project.name
    follow_project(owner, name)
    return {"folder": data.folder}


@router.put("/{project_id}/chats/{chat_id}/pin")
def pin_chat(project_id: str, chat_id: str, data: ChatPin, owner: str = Depends(require_user)):
    """O1: pin one of the project's chats in its bar, or loosen it. Answers the pinned chats in their order."""
    owner_key = owner or ""
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner_key, project_id)
        chats = {
            identifier
            for (identifier,) in db.query(DbSession.id).filter(
                DbSession.owner == owner_key,
                DbSession.folder == project.name,
                DbSession.archived == False,  # noqa: E712
                not_in_trash(DbSession.id),
            )
        }
        return {"pinned": shelf.pin(project, chat_id, data.pinned, chats)}


@router.post("/{project_id}/hidden-pages")
def hide_pages(project_id: str, data: PagesHidden, request: Request, owner: str = Depends(require_user)):
    """„Ausblenden“ in the list of pages of a Vorhaben, and „Ausgeblendet“ bringing them back."""
    _no_tool(request)
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner or "", project_id)
        return {"hidden_pages": shelf.hide_pages(project, data.pages, data.hidden)}


@router.get("/{project_id}/board")
def read_board(project_id: str, request: Request, owner: str = Depends(require_user)):
    """13c: the tiles of the project's pinboard in their order, and what can be added."""
    listings = pinboard.listings(getattr(request.app.state, 'packages', None), owner or "")
    with SessionLocal() as db:
        project = sources.get_project(db, owner or "", project_id)
        return pinboard.shown(project, pinboard.kinds(project, listings), pinboard.kept_views(db, owner or "", project))


@router.post("/{project_id}/board")
def change_board(project_id: str, data: BoardChange, request: Request, owner: str = Depends(require_user)):
    """13c: add, move, remove or bring back one tile; the same change as the project chat's (project_action)."""
    _no_tool(request)
    listings = pinboard.listings(getattr(request.app.state, 'packages', None), owner or "")
    with SessionLocal.begin() as db:
        _write(db)
        project = sources.get_project(db, owner or "", project_id)
        result = pinboard.change(
            project,
            pinboard.kinds(project, listings),
            data.op,
            tile=data.tile,
            kind=data.kind,
            index=data.index,
            order=data.order,
            since=data.since,
            views=pinboard.kept_views(db, owner or "", project),
        )
    answer = {key: result[key] for key in ('tiles', 'addable', 'stored', 'tile', 'index')}
    answer['at'] = result['after']['at'] if result['after'] else None
    return answer


@router.get("/{project_id}/settings")
def project_settings(project_id: str, owner: str = Depends(_signed_in)):
    """O1, „Einstellungen“: may MyAI read mails at all, and do excerpts of opened mails go along here?"""
    with SessionLocal() as db:
        project = sources.get_project(db, owner, project_id)
    allowed, reason = overview.mail_state(owner)
    return {
        "mail": {
            "allowed": allowed,
            "reason": reason,
            "excerpts": bool(allowed and overview.excerpts_enabled(owner, project.id)),
        }
    }


@router.patch("/{project_id}")
def update_project(project_id: str, data: ProjectUpdate, owner: str = Depends(require_user)):
    owner_key = owner or ""
    db = SessionLocal()
    try:
        project = (
            db.query(Project)
            .filter(
                Project.id == project_id,
                Project.owner == owner_key,
            )
            .first()
        )
        if project is None:
            raise HTTPException(404, "Dieses Projekt gibt es nicht mehr.")
        project.instructions = data.instructions.strip()
        project.context = data.context.strip()
        db.commit()
        db.refresh(project)
        count_query = db.query(func.count(DbSession.id)).filter(
            DbSession.archived == False,  # noqa: E712
            not_in_trash(DbSession.id),
            DbSession.folder == project.name,
            DbSession.owner == owner_key,
        )
        return _project_payload(project, project.name, count_query.scalar() or 0)
    finally:
        db.close()
