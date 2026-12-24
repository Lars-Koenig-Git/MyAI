"""Bereich leeren (B2): clear an area through MyAI's own delete path.

Odysseus' wipe routes were removed in Z4. Clearing memories happens here,
so nothing of them stays behind: the recall index drops their vectors on
the same save, and the protocol's undo copies of memories go at once.
Other areas (chats, projects, …) are cleared in the interface through their
normal single delete routes, so the device sync carries each deletion to
paired devices.
The literature collections (Literatur 3) are cleared here in one go: every
work goes as "removed", which is what the device sync carries on.
The saved signatures (PDF) lie on this device only and go here in one go.

O1 Paket 2: clearing documents or attachments also takes what the project sheets said about them (part C,
the person's corrections included).

Paket 3c: all documents go into the Papierkorb the way one
„Löschen“ puts one there (inactive with a new change time, so the sync
carries it). All attachments: every chat message and every project of the
person stops naming its uploaded files, a chat says „Anhang gelöscht“ in
their place, and the files go unless something else still needs them (a
document, a picture, a memory). Each change is an ordinary change of the
chat or project, so paired devices take it with the next sync and drop
their copies of the files too (``device_sync_operation._tidy_dropped``).

Before each clear the page asks how many entries it takes (``GET /clear/…``).
"""

import json
import logging
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictStr

router = APIRouter(prefix='/api/myai/assistant/data')
logger = logging.getLogger(__name__)
CONFIRM = 'Bitte zur Bestätigung LEEREN eingeben.'


class ClearInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirm: StrictStr


def clear_memories(owner):
    """Every memory of this person; returns how many went."""
    from myai import action_log
    from myai.engine.ai_interaction import _memory_manager as manager

    with manager.transaction:
        # Undo clicks waiting for this lock see the clear and refuse (action_log._replace_memory).
        action_log.memory_cleared[owner] = action_log.memory_cleared.get(owner, 0) + 1
        entries = manager.load_all()
        keep = [entry for entry in entries if not (isinstance(entry, dict) and entry.get('owner') == owner)]
        removed = len(entries) - len(keep)
        if removed:
            # The memory store prunes the recall index (vector cache) on this write.
            manager.save(keep)
        action_log.expire(owner, domains=(action_log.MEMORY,), everything=True)
    # O1 Paket 2: the page „Über dich“ belongs to the memory; both its parts go, its switches stay.
    from myai import about_me

    about_me.change(owner, about_me.clear)
    return removed


@router.post('/clear/memories')
def clear_memories_route(body: ClearInput, request: Request):
    from myai.assistant import _owner
    from myai.app.backup_gate import BackupBusy, gate

    owner = _owner(request)
    if body.confirm != 'LEEREN':
        raise HTTPException(422, 'Bitte zur Bestätigung LEEREN eingeben.')
    try:
        with gate.request():
            return {'removed': clear_memories(owner)}
    except BackupBusy as error:
        raise HTTPException(409, str(error)) from None


@router.post('/clear/literature')
def clear_literature_route(body: ClearInput, request: Request):
    from myai import literature_collection
    from myai.app.backup_gate import BackupBusy, gate
    from myai.assistant import SessionLocal, _owner

    owner = _owner(request)
    if body.confirm != 'LEEREN':
        raise HTTPException(422, 'Bitte zur Bestätigung LEEREN eingeben.')
    try:
        with gate.request(), SessionLocal.begin() as db:
            return {'removed': literature_collection.clear_all(db, owner)}
    except BackupBusy as error:
        raise HTTPException(409, str(error)) from None


def clear_signatures(db, owner):
    """Every saved signature of this person on this device; returns how many went."""
    from myai.base.database import Signature

    return db.query(Signature).filter(Signature.owner == owner).delete(synchronize_session=False)


@router.post('/clear/signatures')
def clear_signatures_route(body: ClearInput, request: Request):
    from myai.base.database import SessionLocal
    from myai.pdf_routes import _pdf_owner

    # Like every route of the signatures: the person's own page with the right to documents only.
    owner = _pdf_owner(request)
    if body.confirm != 'LEEREN':
        raise HTTPException(422, 'Bitte zur Bestätigung LEEREN eingeben.')
    with SessionLocal.begin() as db:
        return {'removed': clear_signatures(db, owner)}


# ---------------------------------------------------------------- documents and attachments


def _person(request, privilege=None):
    """The person's own page (never a tool call of a model), with the right to this area."""
    from myai.assistant import _owner
    from myai.base.middleware import INTERNAL_TOOL_HEADER
    from myai.engine.auth_helpers import require_privilege

    owner = _owner(request)
    if request.headers.get(INTERNAL_TOOL_HEADER):
        raise HTTPException(401, 'Anmeldung erforderlich')
    if privilege:
        require_privilege(request, privilege, fail_closed=True)
    return owner


def _sessions():
    from myai.assistant import SessionLocal

    return SessionLocal


def _active_documents(db, owner):
    from myai.base.database import Document

    return db.query(Document).filter(Document.owner == owner, Document.is_active.is_(True))


def clear_documents(db, owner):
    """Every document of this person (archived ones too) into the Papierkorb; returns how many went.

    The same as „Löschen“ of one: inactive with a new change time, which the sync carries; the 30 days
    start now. Nothing else of a document changes, so „Zurückholen“ brings each back whole.
    """
    from datetime import timedelta

    from myai.base.database import utcnow_naive
    from myai.trash import document_deleted

    now = utcnow_naive()
    documents = _active_documents(db, owner).all()
    for document in documents:
        changed = now
        if document.updated_at is not None and changed <= document.updated_at:
            changed = document.updated_at + timedelta(microseconds=1)
        document.is_active = False
        document.updated_at = changed
        document_deleted(db, owner, document.id, now)
    if documents:
        # O1 Paket 2: what the project sheets said about these documents goes too, the person's lines included;
        # MyAI writes the sheets anew at its next look.
        from myai.project_sheet import prune

        db.flush()
        prune(db, owner, yours=True, rebuild=True)
    return [document.id for document in documents]


GONE = '[Anhang gelöscht: {}]'
# What older chats keep in the text of a question for each file (myai.base.attachment_refs._ref_line).
_LEGACY = re.compile(
    r'^\[Attachment: (?P<name>[^\n]*?) \| id=(?P<id>[0-9A-Fa-f]{32}(?:\.[A-Za-z0-9]+)?)(?: \|[^\n]*)?\]\n?'
    r'(?:\[Attachment description: [^\n]*\]\n?)?',
    re.MULTILINE,
)
# Messages, versions and project sources that may name a file: a cheap look before reading them.
_MAY_NAME = '%ttachment%'


def _gone_name(name):
    text = ''.join(char for char in str(name or '') if char.isprintable()).replace('[', '(').replace(']', ')')
    return text.strip()[:120] or 'Datei'


def without_attachments(content, stored):
    """One message without its files: (content, stored metadata, upload ids), or None if it names none.

    The files leave the metadata (``attachment_refs``, older ``attachments``, the receipts) and the
    text of older chats; one line per file says „Anhang gelöscht: name“, also to the model later.
    """
    from myai.chat_delete import _metadata
    from myai.base.attachment_refs import attachment_refs_from_metadata
    from myai.engine.upload_handler import is_valid_upload_id

    ids, names = set(), []

    def note(identifier, name):
        identifier = str(identifier or '').strip()
        if is_valid_upload_id(identifier):
            ids.add(identifier)
        name = _gone_name(name)
        if name not in names:
            names.append(name)

    metadata = _metadata(stored) if stored else None
    if metadata:
        refs = metadata.get('attachment_refs')
        if isinstance(refs, list) and refs:
            for ref in refs:
                if isinstance(ref, dict):
                    note(ref.get('attachment_id'), ref.get('name'))
            del metadata['attachment_refs']
        if metadata.get('attachments'):
            for ref in attachment_refs_from_metadata(metadata):
                note(ref.get('attachment_id'), ref.get('name'))
            del metadata['attachments']
        receipts = metadata.get('context_receipt')
        if isinstance(receipts, list):
            kept = [item for item in receipts if not (isinstance(item, dict) and item.get('type') == 'attachment')]
            if len(kept) != len(receipts):
                for item in receipts:
                    if isinstance(item, dict) and item.get('type') == 'attachment':
                        note(item.get('id'), item.get('name'))
                if kept:
                    metadata['context_receipt'] = kept
                else:
                    del metadata['context_receipt']
    text = content if isinstance(content, str) else ''
    for match in _LEGACY.finditer(text):
        note(match['id'], match['name'])
    if not names:
        return None
    text = _LEGACY.sub('', text).rstrip()
    lines = '\n'.join(GONE.format(name) for name in names)
    text = f'{text}\n\n{lines}' if text else lines
    return text, (json.dumps(metadata, ensure_ascii=False) if metadata else None), ids


def _chats_with_files(db, owner):
    from sqlalchemy import or_, select

    from myai.base.database import ChatMessage, ChatMessageVersion, Session

    shown = select(ChatMessage.session_id).where(
        or_(ChatMessage.meta_data.like(_MAY_NAME), ChatMessage.content.like('%[Attachment: %'))
    )
    kept = select(ChatMessageVersion.session_id).where(ChatMessageVersion.messages.like(_MAY_NAME))
    return [
        identifier
        for (identifier,) in db.query(Session.id)
        .filter(Session.owner == owner, Session.id.in_(shown) | Session.id.in_(kept))
        .order_by(Session.id)
    ]


def _chat_changes(db, session_id):
    """What clearing changes in one chat: [(row, content, metadata)], [(version, messages)], upload ids."""
    from myai.base.database import ChatMessage, ChatMessageVersion
    from myai.chat_versions import stored_messages

    rows, versions, ids = [], [], set()
    for row in db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.id):
        changed = without_attachments(row.content, row.meta_data)
        if changed:
            rows.append((row, *changed[:2]))
            ids |= changed[2]
    for version in db.query(ChatMessageVersion).filter_by(session_id=session_id).order_by(ChatMessageVersion.id):
        try:
            messages = stored_messages(version.messages)
        except ValueError:
            continue
        touched = False
        for item in messages:
            changed = without_attachments(item['content'], item['metadata'])
            if changed:
                item['content'], item['metadata'] = changed[:2]
                ids |= changed[2]
                touched = True
        if touched:
            versions.append((version, json.dumps(messages, ensure_ascii=False)))
    return rows, versions, ids


def _project_files(db, owner):
    from myai.base.database import Project, ProjectSource

    return (
        db.query(ProjectSource)
        .join(Project, Project.id == ProjectSource.project_id)
        .filter(Project.owner == owner, ProjectSource.kind == 'file')
        .order_by(ProjectSource.id)
    )


def _earlier_versions(db, owner):
    from myai.base.database import Project, ProjectFileVersion

    return (
        upload
        for (upload,) in db.query(ProjectFileVersion.upload)
        .join(Project, Project.id == ProjectFileVersion.project_id)
        .filter(Project.owner == owner)
    )


def count_attachments(db, owner):
    """How many different files the chats and projects of this person name."""
    ids = set()
    for session_id in _chats_with_files(db, owner):
        ids |= _chat_changes(db, session_id)[2]
    ids |= {source.reference for source in _project_files(db, owner)}
    return len(ids)


def clear_attachments(owner, *, sessions=None, upload_handler=None, session_manager=None):
    """Every chat and project of this person stops naming its files; then the files go.

    A chat that is being answered right now stays as it is (``busy``). A file goes only if nothing else
    names it any more (a document, a picture, a memory); those are ``kept``. A file used in the last
    day goes with the regular tidying a day later (``chat_delete.remove_files``).
    """
    from myai.chat_delete import _referenced, remove_files
    from myai.trash import _begin, _reserved

    sessions = sessions or _sessions()
    files, busy = set(), 0
    with sessions() as db:
        chats = _chats_with_files(db, owner)
    for session_id in chats:
        try:
            with _reserved(owner, session_id), sessions() as db:
                _begin(db)
                rows, versions, ids = _chat_changes(db, session_id)
                for row, content, metadata in rows:
                    row.content, row.meta_data = content, metadata
                for version, messages in versions:
                    version.messages = messages
                db.commit()
                files |= ids
            if session_manager is not None:
                session_manager.sessions.pop(session_id, None)
        except HTTPException:
            busy += 1
    with sessions() as db:
        _begin(db)
        files |= set(_earlier_versions(db, owner))  # they go with their sources (ondelete CASCADE)
        for source in _project_files(db, owner).all():
            files.add(source.reference)
            db.delete(source)
        from myai.tables import files as table_files

        table_files.forget(db, owner=owner)  # the table files of the Vorhaben too (14a A3)
        db.flush()
        # O1 Paket 2: what the project sheets said about these files goes too.
        from myai.project_sheet import prune

        prune(db, owner, yours=True, rebuild=True)
        db.commit()
    from myai.tables import store as table_store

    try:
        table_store.forget_unreachable(owner=owner)
        with sessions() as db:
            _begin(db)
            table_store.clear_readings(db, owner)  # how the files were read goes too, on every device (14a)
            db.commit()
    except Exception:
        logger.warning('Tables of cleared project files stay bound for now.', exc_info=True)
    kept = set()
    if files and upload_handler is not None:
        import os

        data_dir = os.path.dirname(os.path.abspath(upload_handler.upload_dir))
        try:
            kept = _referenced(owner, files, sessions, data_dir)
        except Exception:
            kept = set(files)
        remove_files(owner, files - kept, upload_handler, sessions)
    return {'removed': len(files - kept), 'kept': len(kept), 'busy': busy}


_COUNTS = {
    'documents': 'can_use_documents',
    'attachments': 'can_use_documents',
    'memories': None,
    'literature': None,
    'signatures': 'can_use_documents',
    'usage': None,
}


@router.get('/clear/{area}')
def count_route(area: str, request: Request):
    """How many entries clearing this area takes, for the question before it."""
    if area not in _COUNTS:
        raise HTTPException(404, 'Diesen Bereich gibt es nicht.')
    owner = _person(request, _COUNTS[area])
    with _sessions()() as db:
        if area == 'documents':
            return {'count': _active_documents(db, owner).count()}
        if area == 'attachments':
            return {'count': count_attachments(db, owner)}
        if area == 'signatures':
            from myai.base.database import Signature

            return {'count': db.query(Signature).filter(Signature.owner == owner).count()}
        if area == 'literature':
            from myai import literature_collection as collection

            if not collection.has_tables(db):
                return {'count': 0}
            return {'count': db.query(collection.ProjectLiterature).filter_by(owner=owner).count()}
    if area == 'memories':
        from myai.engine.ai_interaction import _memory_manager as manager

        from myai import about_me

        page = about_me.stored(owner)
        # „Über dich“ counts with its own text, each line of part 2 and each open question.
        own = int(bool((page['mine'] or {}).get('text'))) + sum(1 for item in about_me.sections(page) if item['text'])
        own += len(about_me.open_questions(page))
        return {
            'count': own
            + sum(1 for entry in manager.load_all() if isinstance(entry, dict) and entry.get('owner') == owner)
        }
    from myai import usage_costs

    return {'count': usage_costs.count(owner)}


@router.post('/clear/documents')
def clear_documents_route(body: ClearInput, request: Request):
    owner = _person(request, 'can_use_documents')
    if body.confirm != 'LEEREN':
        raise HTTPException(422, CONFIRM)
    from myai.trash import _begin

    with _sessions()() as db:
        _begin(db)
        gone = clear_documents(db, owner)
        db.commit()
    try:
        from myai.engine.agent_tools.document_tools import clear_active_document

        for identifier in gone:
            clear_active_document(identifier)
    except Exception:
        pass
    return {'removed': len(gone)}


@router.post('/clear/attachments')
def clear_attachments_route(body: ClearInput, request: Request):
    owner = _person(request, 'can_use_documents')
    if body.confirm != 'LEEREN':
        raise HTTPException(422, CONFIRM)
    state = request.app.state
    return clear_attachments(
        owner,
        upload_handler=getattr(state, 'upload_handler', None),
        session_manager=getattr(state, 'session_manager', None),
    )


# ---------------------------------------------------------------- Alle meine Daten auf diesem Gerät löschen

WIPE_WORD = 'LÖSCHEN'
_WIPE_TRIALS = 5  # wrong passwords per ten minutes, then the route waits
_wipe_attempts = []


class WipeInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirm: StrictStr
    password: StrictStr


def _profile_directory():
    from myai.app.configuration import require_demo_environment

    return require_demo_environment()


def _on_phone():
    import os

    return os.environ.get('MYAI_RUNTIME') == 'android'


def _wipe_rights(request, owner):
    """Only the device's own administrator, only from the signed-in page; the others on this device."""
    manager = getattr(request.app.state, 'auth_manager', None)
    if (
        manager is None
        or manager.get_username_for_token(request.cookies.get('odysseus_session')) != owner
        or not manager.is_admin(owner)
    ):
        raise HTTPException(403, 'Das darf nur die Person, die dieses Gerät verwaltet.')
    return sorted(user['username'] for user in manager.list_users() if user['username'] != owner)


def _stop_soon():
    """MyAI ends after this answer (as „MyAI beenden“); the launcher then deletes and starts anew."""
    import asyncio
    import signal

    asyncio.get_running_loop().call_later(0.5, signal.raise_signal, signal.SIGINT)


@router.get('/device-wipe')
def device_wipe_status(request: Request):
    """Whether the settings offer it here: not on the phone yet, only to the device's administrator."""
    from myai.app import device_wipe

    owner = _person(request)
    if _on_phone():
        return {'offered': False}
    try:
        others = _wipe_rights(request, owner)
    except HTTPException:
        return {'offered': False}
    return {'offered': True, 'others': others, 'previous': device_wipe.previous_folders(_profile_directory())}


@router.post('/device-wipe')
async def device_wipe_route(body: WipeInput, request: Request):
    import asyncio
    import time

    from myai.app import device_wipe
    from myai.app.backup_gate import gate

    owner = _person(request)
    if _on_phone():
        raise HTTPException(409, 'Auf dem Handy geht das noch nicht.')
    others = _wipe_rights(request, owner)
    if others:
        raise HTTPException(
            409,
            'Auf diesem Gerät gibt es noch weitere Personen. Entferne sie zuerst unter Einstellungen → Benutzer.',
        )
    if body.confirm.strip().upper() != WIPE_WORD:
        raise HTTPException(422, f'Bitte zur Bestätigung {WIPE_WORD} eingeben.')
    now = time.monotonic()
    _wipe_attempts[:] = [entry for entry in _wipe_attempts if now - entry[0] < 600]
    if len(_wipe_attempts) >= _WIPE_TRIALS:
        raise HTTPException(429, 'Zu viele falsche Passwörter. Bitte warte zehn Minuten.')
    # Counted before the check (no await in between): requests sent at the same time cannot all try.
    attempt = object()
    _wipe_attempts.append((now, attempt))
    manager = request.app.state.auth_manager
    if not await asyncio.to_thread(manager.verify_password, owner, body.password):
        raise HTTPException(403, 'Das Passwort stimmt nicht. Es wurde nichts gelöscht.')
    _wipe_attempts[:] = [entry for entry in _wipe_attempts if entry[1] is not attempt]
    directory = _profile_directory()
    try:
        await asyncio.to_thread(device_wipe.request, directory)
    except ValueError:
        raise HTTPException(409, 'Dieser Datenordner lässt sich so nicht löschen. Es wurde nichts gelöscht.') from None
    # From now on every other request waits for the restart; the device sync stops with them.
    gate.require_restart()
    _stop_soon()
    return {'state': 'restarting'}
