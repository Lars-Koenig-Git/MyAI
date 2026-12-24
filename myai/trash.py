"""Papierkorb (Laien-Klicktest D7, D8, C3): Gelöschtes bleibt 30 Tage, dann geht es wirklich.

A document is in the trash while it is inactive (``Document.is_active``, which always meant „gelöscht“);
a chat while it has a row in ``myai_trash``. The row also says since when this device knows of it.
After ``DAYS`` days the item goes for good through the ways that already exist: a chat as
``delete_chat_rows`` deletes it (tasks, pictures, the document links) and then the files only it named;
a document with its versions and the files only it named. „Endgültig löschen“ and „Papierkorb leeren“
take the same way at once.

Several devices: whether something is in the trash travels with the device sync (document:
``is_active``; chat: ``trashed`` from protocol 33). Each device counts the 30 days itself, from when it
learned of the deletion, for its own regular pass. „Endgültig löschen“ (or the pass) on device A is
different: it arrives on device B as a deletion at the next sync, and B deletes its copy at once,
whatever B's own count says, as long as that copy lies unchanged in B's trash. A copy B changed or
brought back meanwhile stays (a conflict; nothing is lost) (``myai.app.device_document_records``,
``myai.app.device_chat_records``).

Backups leave chats in the trash out (``myai.backup_archive._select_records``).

Each item goes in one transaction: if anything fails, the item stays whole in the trash. The regular
pass (``purge_due``) never runs twice at once and never while a backup is made or restored.
"""

import logging
import math
import threading
from contextlib import contextmanager
from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictStr
from sqlalchemy import func, select

from myai.base.database import (
    Document,
    DocumentVersion,
    GalleryImage,
    Session,
    TrashEntry,
    utcnow_naive,
)

DAYS = 30
CHAT, DOCUMENT = 'chat', 'document'
# How often the regular pass looks for what is due (besides once at the start).
PASS_SECONDS = 6 * 60 * 60
STARRED = 'Wichtige Chats (mit Stern) lassen sich nicht löschen. Nimm zuerst den Stern weg.'
IN_TRASH = 'Dieser Chat liegt im Papierkorb. Hol ihn dort zurück, um weiterzuschreiben.'
GONE = 'Das liegt nicht mehr im Papierkorb. Lade die Ansicht bitte neu.'
BUSY = 'Bitte zuerst die laufende Antwort beenden.'

log = logging.getLogger(__name__)
router = APIRouter(prefix='/api/myai/trash')


def _db():
    from myai.assistant import SessionLocal

    return SessionLocal


# ---------------------------------------------------------------- state


def chat_in_trash(db, session_id):
    return db.query(TrashEntry.item_id).filter_by(kind=CHAT, item_id=session_id).first() is not None


def mark(db, owner, kind, item_id, when=None):
    """In the trash from now on; an earlier date stays (the 30 days do not start again)."""
    if db.get(TrashEntry, (kind, item_id)) is None:
        db.add(TrashEntry(kind=kind, item_id=item_id, owner=owner, deleted_at=when or utcnow_naive()))


def unmark(db, kind, item_id):
    db.query(TrashEntry).filter_by(kind=kind, item_id=item_id).delete(synchronize_session=False)


def document_deleted(db, owner, document_id, when):
    """A document goes into the trash now: its 30 days start at ``when`` (a date left from before starts anew)."""
    unmark(db, DOCUMENT, document_id)
    if owner:
        mark(db, owner, DOCUMENT, document_id, when)


def days_left(deleted_at, now=None):
    """Whole days until the item goes for good, at least 1 while it is still here."""
    remaining = (deleted_at + timedelta(days=DAYS)) - (now or utcnow_naive())
    return max(1, math.ceil(remaining.total_seconds() / 86400))


def document_dates(db, owner, identifiers):
    """Since when each of these deleted documents is in the trash; a missing date is set to now."""
    identifiers = list(identifiers)
    found = {}
    for start in range(0, len(identifiers), 256):
        part = identifiers[start : start + 256]
        found.update(
            db.query(TrashEntry.item_id, TrashEntry.deleted_at)
            .filter(TrashEntry.kind == DOCUMENT, TrashEntry.item_id.in_(part))
            .all()
        )
    now = utcnow_naive()
    for identifier in identifiers:
        if identifier not in found:
            mark(db, owner, DOCUMENT, identifier, now)
            found[identifier] = now
    return found


@contextmanager
def _reserved(owner, session_id):
    """Like a chat answer: nobody else writes into this chat meanwhile (answer, sync, version change)."""
    from myai.assistant import _active_sessions, _lock
    from myai.app.device_chat_records import _active_chats

    with _lock:
        if session_id in _active_chats(owner):
            raise HTTPException(409, BUSY)
        _active_sessions.add(session_id)
    try:
        yield
    finally:
        with _lock:
            _active_sessions.discard(session_id)


def _begin(db):
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')


# ---------------------------------------------------------------- chats


def trash_chat(db, owner, session_id):
    """„Chat löschen“: into the trash, in the caller's transaction. A starred chat stays (403)."""
    chat = db.query(Session).filter_by(id=session_id, owner=owner).first()
    if chat is None:
        raise HTTPException(404, 'Gespräch nicht gefunden')
    if chat.is_important:
        raise HTTPException(403, STARRED)
    mark(db, owner, CHAT, session_id)
    _files_follow(db, owner, session_id)


def restore_chat(owner, session_id, *, sessions=None):
    with (sessions or _db()).begin() as db:
        entry = db.get(TrashEntry, (CHAT, session_id))
        if entry is None or entry.owner != owner:
            raise HTTPException(404, GONE)
        unmark(db, CHAT, session_id)
        _files_follow(db, owner, session_id)


def _files_follow(db, owner, session_id):
    """Ablage: once the change is committed, the chat's files leave the MyAI-Ordner (into the Papierkorb, MyAI's
    own place) or come back, unless another chat or a project still names them."""
    from sqlalchemy import event

    from myai.engine.tool_utils import get_upload_handler

    library = getattr(get_upload_handler(), 'library', None)
    if library is None:
        return
    files = _chat_files(db, session_id)
    if files:
        event.listen(db, 'after_commit', lambda _session: library.changed(owner, files, gone=True), once=True)


def _chat_files(db, session_id):
    """The uploads every message of this chat (shown or in another version) refers to."""
    from myai.base.database import ChatMessage, ChatMessageVersion
    from myai.chat_delete import _uploads
    from myai.chat_versions import stored_messages

    found = set()
    for content, stored in db.query(ChatMessage.content, ChatMessage.meta_data).filter_by(session_id=session_id):
        found |= _uploads(content, stored)
    for (messages,) in db.query(ChatMessageVersion.messages).filter_by(session_id=session_id):
        for item in stored_messages(messages):
            found |= _uploads(item.get('content'), item.get('metadata'))
    return found


def chat_preview(owner, session_id, *, sessions=None):
    """What „Endgültig löschen“ takes along, for an honest question: files, pictures, kept documents."""
    with (sessions or _db())() as db:
        entry = db.get(TrashEntry, (CHAT, session_id))
        chat = db.query(Session.id).filter_by(id=session_id, owner=owner).first()
        if entry is None or entry.owner != owner or chat is None:
            raise HTTPException(404, GONE)
        pictures = (
            db.query(func.count(GalleryImage.id)).filter_by(owner=owner, session_id=session_id, is_active=True).scalar()
        )
        documents = (
            db.query(func.count(Document.id))
            .filter(Document.session_id == session_id, Document.owner == owner, Document.is_active.is_(True))
            .scalar()
        )
        return {'attachments': len(_chat_files(db, session_id)), 'pictures': pictures, 'documents': documents}


def purge_chat(owner, session_id, *, sessions=None, upload_handler=None, session_manager=None, due=None):
    """Endgültig: the chat goes with its messages, versions, pictures and the files only it named.

    ``due``: only if it is in the trash since then or longer (the regular pass). Returns whether it went.
    """
    from myai.base.session_manager import delete_chat_rows, finish_chat_deletion
    from myai.chat_delete import remove_files

    sessions = sessions or _db()
    with _reserved(owner, session_id):
        with sessions() as db:
            _begin(db)
            entry = db.get(TrashEntry, (CHAT, session_id))
            chat = db.query(Session.id).filter_by(id=session_id, owner=owner).first()
            if entry is None or entry.owner != owner or chat is None:
                raise HTTPException(404, GONE)
            if due is not None and entry.deleted_at > due:
                return False
            files = _chat_files(db, session_id)
            deleted = delete_chat_rows(db, session_id)
            unmark(db, CHAT, session_id)
            db.commit()
            finish_chat_deletion(db, deleted)
        if session_manager is not None:
            session_manager.sessions.pop(session_id, None)
    remove_files(owner, files, upload_handler, sessions)
    return True


def chat_listing(owner, *, sessions=None):
    """The chats of this person in the trash, newest deletion first. Empty chats are not shown.

    A chat counts as empty only if it stores no message (the cached count is not kept for every chat).
    """
    from myai.base.database import ChatMessage

    now = utcnow_naive()
    with (sessions or _db())() as db:
        stored = select(ChatMessage.id).where(ChatMessage.session_id == Session.id).exists()
        rows = (
            db.query(Session.id, Session.name, TrashEntry.deleted_at)
            .join(TrashEntry, (TrashEntry.item_id == Session.id) & (TrashEntry.kind == CHAT))
            .filter(Session.owner == owner, TrashEntry.owner == owner, stored)
            .order_by(TrashEntry.deleted_at.desc(), Session.id)
            .limit(500)
            .all()
        )
    return [
        {
            'id': identifier,
            'name': name,
            'deleted_at': deleted_at.isoformat() + 'Z',
            'days_left': days_left(deleted_at, now),
        }
        for identifier, name, deleted_at in rows
    ]


# ---------------------------------------------------------------- documents


def _document_files(db, document):
    from myai.engine.upload_handler import extract_internal_upload_ids

    found = set(extract_internal_upload_ids(document.current_content or ''))
    for (content,) in db.query(DocumentVersion.content).filter_by(document_id=document.id):
        found |= extract_internal_upload_ids(content or '')
    return found


def drop_document(db, document):
    """Stage the document's end in the caller's transaction: it goes with its versions and suggestions. Returns the
    uploads it named; once the commit is through they go through ``chat_delete.remove_files``, which keeps what
    anything else still names."""
    files = _document_files(db, document)
    db.delete(document)
    unmark(db, DOCUMENT, document.id)
    return files


def purge_document(owner, document_id, *, sessions=None, upload_handler=None, due=None):
    """Endgültig: the document goes with its versions, suggestions and the files only it named."""
    from myai.chat_delete import remove_files

    sessions = sessions or _db()
    with sessions() as db:
        _begin(db)
        document = db.query(Document).filter_by(id=document_id, owner=owner).populate_existing().one_or_none()
        if document is None or document.is_active is not False:
            raise HTTPException(404, GONE)
        if due is not None:
            entry = db.get(TrashEntry, (DOCUMENT, document_id))
            if entry is None or entry.deleted_at > due:
                return False
        files = drop_document(db, document)
        db.commit()
    try:
        from myai.engine.agent_tools.document_tools import clear_active_document

        clear_active_document(document_id)
    except Exception:
        pass
    remove_files(owner, files, upload_handler, sessions)
    return True


# ---------------------------------------------------------------- regular pass


_pass = threading.Lock()


def _heal(db):
    """Dates for deleted documents that have none (older data, other delete paths); rows of gone items go."""
    now = utcnow_naive()
    dated = select(TrashEntry.item_id).where(TrashEntry.kind == DOCUMENT)
    for identifier, owner in (
        db.query(Document.id, Document.owner)
        .filter(Document.is_active.is_(False), Document.owner.is_not(None), Document.id.not_in(dated))
        .all()
    ):
        mark(db, owner, DOCUMENT, identifier, now)
    stale_documents = select(Document.id).where(Document.is_active.is_not(False))
    existing_documents = select(Document.id)
    db.query(TrashEntry).filter(
        TrashEntry.kind == DOCUMENT,
        TrashEntry.item_id.in_(stale_documents) | TrashEntry.item_id.not_in(existing_documents),
    ).delete(synchronize_session=False)
    db.query(TrashEntry).filter(TrashEntry.kind == CHAT, TrashEntry.item_id.not_in(select(Session.id))).delete(
        synchronize_session=False
    )


def purge_due(*, sessions=None, upload_handler=None, session_manager=None, now=None):
    """Everything that has been in the trash for ``DAYS`` days goes for good. Returns how many went.

    Never twice at once (a second call returns None at once), never during a backup. An item that
    cannot go now (an answer is running, the database is busy) stays whole for the next pass.
    """
    from myai.app.backup_gate import BackupBusy, gate

    if not _pass.acquire(blocking=False):
        return None
    sessions = sessions or _db()
    try:
        with gate.request():
            with sessions.begin() as db:
                _begin(db)
                _heal(db)
            due = (now or utcnow_naive()) - timedelta(days=DAYS)
            with sessions() as db:
                rows = (
                    db.query(TrashEntry.kind, TrashEntry.item_id, TrashEntry.owner)
                    .filter(TrashEntry.deleted_at <= due)
                    .order_by(TrashEntry.deleted_at, TrashEntry.item_id)
                    .all()
                )
            gone = 0
            for kind, identifier, owner in rows:
                try:
                    if kind == CHAT:
                        gone += purge_chat(
                            owner,
                            identifier,
                            sessions=sessions,
                            upload_handler=upload_handler,
                            session_manager=session_manager,
                            due=due,
                        )
                    elif kind == DOCUMENT:
                        gone += purge_document(
                            owner, identifier, sessions=sessions, upload_handler=upload_handler, due=due
                        )
                except HTTPException:
                    continue
                except Exception:
                    log.warning(
                        'Etwas im Papierkorb blieb liegen; der nächste Durchgang versucht es wieder.', exc_info=True
                    )
            return gone
    except BackupBusy:
        return None
    except Exception:
        # The database is locked, say: everything stays as it is, the next pass tries again.
        log.warning('Der Papierkorb-Durchgang blieb stehen; der nächste versucht es wieder.', exc_info=True)
        return None
    finally:
        _pass.release()


async def keep_empty(stop, *, upload_handler=None, session_manager=None, every=None):
    """The regular pass: at the start, then every ``PASS_SECONDS`` until ``stop`` (an asyncio.Event) is set.

    Whatever goes wrong in one pass is logged and the next comes as planned; nothing ends the loop
    but ``stop``, so shutting down never meets an error from here.
    """
    import asyncio

    while not stop.is_set():
        try:
            await asyncio.to_thread(purge_due, upload_handler=upload_handler, session_manager=session_manager)
        except Exception:
            log.warning('Der Papierkorb-Durchgang blieb stehen; der nächste versucht es wieder.', exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=every or PASS_SECONDS)
        except TimeoutError:
            continue


# ---------------------------------------------------------------- routes


def _owner(request: Request):
    from myai.assistant import _owner as owner

    return owner(request)


def _helpers(request):
    state = request.app.state
    return getattr(state, 'upload_handler', None), getattr(state, 'session_manager', None)


@router.get('/chats')
def list_chats(request: Request):
    return {'days': DAYS, 'chats': chat_listing(_owner(request))}


@router.post('/chats/{session_id}/restore')
def restore_chat_route(session_id: str, request: Request):
    restore_chat(_owner(request), session_id)
    return {'status': 'restored', 'id': session_id}


@router.get('/chats/{session_id}')
def chat_preview_route(session_id: str, request: Request):
    return chat_preview(_owner(request), session_id)


@router.delete('/chats/{session_id}')
def purge_chat_route(session_id: str, request: Request):
    upload_handler, session_manager = _helpers(request)
    purge_chat(_owner(request), session_id, upload_handler=upload_handler, session_manager=session_manager)
    return {'status': 'deleted', 'id': session_id}


@router.delete('/documents/{document_id}')
def purge_document_route(document_id: str, request: Request):
    upload_handler, _ = _helpers(request)
    purge_document(_owner(request), document_id, upload_handler=upload_handler)
    return {'status': 'deleted', 'id': document_id}


class EmptyInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirm: StrictStr


@router.post('/empty')
def empty_route(body: EmptyInput, request: Request):
    """„Papierkorb leeren“: every chat and document of this person in the trash goes for good."""
    owner = _owner(request)
    if body.confirm != 'LEEREN':
        raise HTTPException(422, 'Bitte „Papierkorb leeren“ bestätigen.')
    upload_handler, session_manager = _helpers(request)
    with _db()() as db:
        chats = [
            identifier
            for (identifier,) in db.query(TrashEntry.item_id)
            .filter_by(kind=CHAT, owner=owner)
            .order_by(TrashEntry.item_id)
        ]
        documents = [
            identifier
            for (identifier,) in db.query(Document.id)
            .filter(Document.owner == owner, Document.is_active.is_(False))
            .order_by(Document.id)
        ]
    gone = kept = 0
    for identifier in chats:
        try:
            purge_chat(owner, identifier, upload_handler=upload_handler, session_manager=session_manager)
            gone += 1
        except HTTPException:
            kept += 1
    for identifier in documents:
        try:
            purge_document(owner, identifier, upload_handler=upload_handler)
            gone += 1
        except HTTPException:
            kept += 1
    return {'deleted': gone, 'kept': kept}
