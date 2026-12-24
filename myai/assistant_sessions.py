"""Routes of saved chats: the list, one chat with its history, saved turns, branches, versions, deleting
single messages and the conversation search.
"""

import json
import re
from typing import Annotated
import uuid

from fastapi import Body, HTTPException, Query, Request
from starlette.responses import Response

from myai.base.database import SessionLocal, Session, ChatMessage

from myai.assistant_base import router, _lock, _owner
from myai.assistant_model_context import _utc, _message_dict, shown_metadata


@router.get('/api/myai/assistant/conversations/search')
def search_conversations(request: Request, q: str = Query('', max_length=1000), limit: int = Query(20, ge=1, le=100)):
    owner = _owner(request)
    from myai.engine.session_search import search_earlier_versions, search_session_messages

    results = search_session_messages(
        q, limit=limit, owner=owner, restrict_owner=True, include_legacy_owner=False, context_messages=0
    )
    hits = [result.to_dict() for result in results]
    # N1 f: text that stands only in an earlier version of a chat is found too, marked, after the others.
    hits += search_earlier_versions(q, owner)
    from myai.project_items import chat_areas

    # Umbaupaket 13: a hit in a chat of a Vorhaben carries its add-on's area, as the chat lists do.
    with SessionLocal() as db:
        areas = chat_areas(db, owner, [hit.get('session_id') for hit in hits])
    return [{**hit, 'area': areas.get(hit.get('session_id'))} for hit in hits]


@router.head("/api/myai/assistant/sessions/{session_id}", status_code=204)
def session_available(session_id: str, request: Request):
    owner = _owner(request)
    from myai.trash import chat_in_trash

    with SessionLocal() as db:
        if db.query(Session.id).filter_by(id=session_id, owner=owner).first() is None or chat_in_trash(db, session_id):
            raise HTTPException(404, "Gespräch nicht gefunden")
    return Response(status_code=204)


def _client_turn_message_id(owner, client_turn_id):
    if not isinstance(client_turn_id, str) or not re.fullmatch(
        r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', client_turn_id
    ):
        raise HTTPException(422, 'Ungültige Kennung für die Chatnachricht.')
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'myai:chat-turn:{owner}:{client_turn_id}'))


def _turn_receipt(owner, message_id):
    """Where the own message of a chat turn is saved, or None.

    CA1: a message that was edited since lies in a stored version of its chat (``archived``). Its
    turn is used up all the same: the same identifier must never be saved a second time. CA2b: the
    same holds for a message that was deleted.
    """
    from myai.chat_versions import keeping

    with SessionLocal() as db:
        session_id = (
            db.query(ChatMessage.session_id)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(ChatMessage.id == message_id, ChatMessage.role == 'user', Session.owner == owner)
            .scalar()
        )
        if session_id is not None:
            return {'session_id': session_id, 'user_message_id': message_id}
        session_id = keeping(db, owner, message_id)
        if session_id is None:
            from myai.chat_delete import deleted_in

            # CA2b: deleted since. Its turn is used up as well.
            session_id = deleted_in(db, owner, message_id)
    if session_id is None:
        return None
    return {'session_id': session_id, 'user_message_id': message_id, 'archived': True}


@router.get('/api/myai/assistant/turns/{client_turn_id}')
def saved_turn(client_turn_id: str, request: Request):
    owner = _owner(request)
    receipt = _turn_receipt(owner, _client_turn_message_id(owner, client_turn_id))
    if receipt is None:
        raise HTTPException(404, 'Für diese Nachricht liegt noch keine Speicherbestätigung vor.')
    return receipt


def _file_states(owner, messages):
    """Ablage B: a file that was changed in the MyAI-Ordner (or is missing there) says so at its card."""
    from myai.library import uploads as library_uploads

    refs = []
    for message in messages:
        metadata = message.get('metadata')
        listed = metadata.get('attachment_refs') if isinstance(metadata, dict) else None
        if isinstance(listed, list):
            refs += [ref for ref in listed if isinstance(ref, dict) and isinstance(ref.get('attachment_id'), str)]
    states = library_uploads.states(owner, [ref['attachment_id'] for ref in refs]) if refs else {}
    for ref in refs:
        if ref['attachment_id'] in states:
            ref['state'] = states[ref['attachment_id']]


@router.get("/api/myai/assistant/sessions/{session_id}")
def session_history(
    session_id: str,
    request: Request,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
):
    owner = _owner(request)
    paged = limit is not None or before is not None
    from myai import chat_versions

    if before is None:
        chat_versions.heal(owner, session_id)
    db = SessionLocal()
    try:
        session = db.query(Session).filter_by(id=session_id, owner=owner).first()
        if not session:
            raise HTTPException(404, "Gespräch nicht gefunden")
        from myai.trash import IN_TRASH, chat_in_trash

        if chat_in_trash(db, session_id):
            raise HTTPException(404, IN_TRASH)
        query = db.query(ChatMessage).filter(
            ChatMessage.session_id == session_id, ChatMessage.role.in_(('user', 'assistant'))
        )
        page = {}
        if paged:
            rows, cursor = _read_page(query, ChatMessage, ChatMessage.timestamp, limit or 50, before)
            # CA1: who wrote the message before this page. An answer that follows no own message
            # offers no „Neue Antwort“, also when that message is not loaded yet.
            earlier = _read_page(query, ChatMessage, ChatMessage.timestamp, 1, cursor)[0] if cursor else []
            rows = reversed(rows)
            page = {'next_before': cursor, 'role_before': earlier[0].role if earlier else None}
        else:
            rows = query.order_by(ChatMessage.timestamp, ChatMessage.id).all()
        messages = [_message_dict(row, True) for row in rows]
        for message in messages:
            if 'metadata' in message:
                message['metadata'] = shown_metadata(message['metadata'])
        _file_states(owner, messages)
        # CA1: ‹ 2/3 › at a question or answer that has other versions.
        versions = chat_versions.shown(db, session_id)
        for message in messages:
            if message['id'] in versions:
                message['versions'] = versions[message['id']]
        from myai.agent_work_context import for_session

        work_id = for_session(owner, session_id)
        from myai.agent_work import get as get_work

        result = {
            "session_id": session_id,
            "folder": session.folder,
            "messages": messages,
            'saved_work': get_work(owner, work_id) if work_id else None,
            # CA1: only a normal chat offers „Bearbeiten“ and „Neue Antwort“; while one is being
            # replaced, the page waits for the outcome.
            'replaceable': session.mode in (None, 'chat') and not work_id,
            'replacing': session_id in chat_versions.replacing,
            **page,
        }
    finally:
        db.close()
    from myai.conversation_context import visible_compaction

    # Read after closing this snapshot: checking the boundary may register it.
    result['compaction'] = visible_compaction(owner, session_id)
    if before is None:
        # Hinweis aufs Handy: the newest messages are on screen, so this chat's notices are read.
        from sqlalchemy.exc import SQLAlchemyError

        from myai.phone_notices import opened

        try:
            opened(owner, session_id)
        except SQLAlchemyError:
            import logging

            logging.getLogger(__name__).warning('Gelesene Mitteilungen konnten nicht vermerkt werden.', exc_info=True)
    return result


@router.post('/api/myai/assistant/sessions/{session_id}/reports/{message_id}/follow-up', status_code=201)
def follow_up_report(session_id: str, message_id: str, request: Request):
    """Start a local chat from a report the signed-in owner explicitly chose."""
    from myai.app.device_chat_records import PRIVATE_CHAT_NAMES, _active_chats, portable_research_report

    from myai.about_me import inherit_quiet

    owner = _owner(request)
    with _lock, SessionLocal.begin() as db:
        source = db.query(Session).filter_by(id=session_id, owner=owner).first()
        if (
            source is None
            or (source.name or '').strip() in PRIVATE_CHAT_NAMES
            or source.mode not in (None, 'chat', 'research')
        ):
            raise HTTPException(404, 'Recherchebericht nicht gefunden')
        if session_id in _active_chats(owner):
            raise HTTPException(409, 'Warte auf den Abschluss der laufenden Recherche')
        row = db.query(ChatMessage).filter_by(id=message_id, session_id=session_id, role='assistant').first()
        message = _message_dict(row, True) if row else {}
        metadata = message.get('metadata')
        if not isinstance(metadata, dict) or metadata.get('research') is not True:
            raise HTTPException(404, 'Recherchebericht nicht gefunden')
        try:
            report = portable_research_report(row.content, metadata)
        except (ValueError, RecursionError):
            raise HTTPException(
                422, 'Dieser Bericht ist zu groß oder enthält ungültige Quellen oder Dateiverweise'
            ) from None
        identifier = str(uuid.uuid4())
        inherit_quiet(owner, session_id, identifier)
        name = ('Nachfragen · ' + (source.name or 'Recherche'))[:120]
        db.add(
            Session(
                id=identifier,
                owner=owner,
                name=name,
                mode='chat',
                endpoint_url='',
                model='',
                headers={},
                folder=source.folder,
                message_count=1,
                last_message_at=row.timestamp,
            )
        )
        db.add(
            ChatMessage(
                id=str(uuid.uuid4()),
                session_id=identifier,
                role='assistant',
                content=row.content,
                meta_data=json.dumps(report, ensure_ascii=False),
                timestamp=row.timestamp,
            )
        )
    return {'id': identifier, 'name': name}


@router.post('/api/myai/assistant/sessions/{session_id}/branch/{message_id}', status_code=201)
def branch_chat(session_id: str, message_id: str, request: Request):
    """Copy a conversation prefix without duplicating pending tools or approvals."""
    from datetime import timedelta
    from sqlalchemy import or_, tuple_
    from myai.base.database import utcnow_naive
    from myai.about_me import inherit_quiet
    from myai.agent_work_context import for_session
    from myai.app.device_chat_records import PRIVATE_CHAT_NAMES, _active_chats

    owner = _owner(request)
    with _lock, SessionLocal.begin() as db:
        source = db.query(Session).filter_by(id=session_id, owner=owner).first()
        if source is None or (source.name or '').strip() in PRIVATE_CHAT_NAMES or source.mode not in (None, 'chat'):
            raise HTTPException(404, 'Gespräch nicht gefunden')
        if session_id in _active_chats(owner) or for_session(owner, session_id):
            raise HTTPException(409, 'Beende zuerst die laufende Antwort oder den Auftrag.')
        query = db.query(ChatMessage).filter(
            ChatMessage.session_id == session_id, ChatMessage.role.in_(('user', 'assistant'))
        )
        end = query.filter_by(id=message_id).one_or_none()
        if end is None:
            raise HTTPException(404, 'Nachricht nicht gefunden')
        if end.timestamp is None:
            query = query.filter(ChatMessage.timestamp.is_(None), ChatMessage.id <= end.id)
        else:
            query = query.filter(
                or_(
                    ChatMessage.timestamp.is_(None),
                    tuple_(ChatMessage.timestamp, ChatMessage.id) <= (end.timestamp, end.id),
                )
            )
        query = query.order_by(ChatMessage.timestamp.asc().nulls_first(), ChatMessage.id).limit(5001)
        identifier = str(uuid.uuid4())
        inherit_quiet(owner, session_id, identifier)
        name = ('Abzweigung · ' + (source.name or 'Gespräch'))[:120]
        copy = Session(
            id=identifier,
            owner=owner,
            name=name,
            mode='chat',
            endpoint_url=source.endpoint_url or '',
            model=source.model or '',
            headers={},
            folder=source.folder,
        )
        db.add(copy)
        stamp = None
        count = size = 0
        for count, row in enumerate(query.yield_per(64), 1):
            metadata = _message_dict(row, True).get('metadata')
            keep = {
                key: metadata[key]
                for key in (
                    'attachments',
                    'attachment_refs',
                    'web_sources',
                    'research',
                    'research_sources',
                    'research_findings',
                    'response_status',
                    'stopped',
                    'photo_search',
                )
                if isinstance(metadata, dict) and key in metadata
            }
            packed = json.dumps(keep, ensure_ascii=False) if keep else None
            size += len((row.content or '').encode('utf-8')) + len((packed or '').encode('utf-8'))
            if count > 5000 or size > 3 * 1024 * 1024:
                raise HTTPException(413, 'Der gewählte Verlauf ist zu groß. Wähle eine frühere Nachricht.')
            original = row.timestamp or source.created_at or utcnow_naive()
            stamp = max(original, stamp + timedelta(microseconds=1)) if stamp else original
            db.add(
                ChatMessage(
                    id=str(uuid.uuid4()),
                    session_id=identifier,
                    role=row.role,
                    content=row.content,
                    meta_data=packed,
                    timestamp=stamp,
                )
            )
        copy.message_count = count
        copy.last_message_at = stamp
    return {'id': identifier, 'name': name}


@router.post('/api/myai/assistant/sessions/{session_id}/versions/{version_id}/show')
def show_version(session_id: str, version_id: str, request: Request):
    """‹ › at a question or answer: show another version; the shown one is kept in its place."""
    from myai.chat_versions import show

    return {'message_id': show(_owner(request), session_id, version_id)}


def _message_path(session_id, message_id):
    if not 0 < len(session_id) <= 100 or not 0 < len(message_id) <= 256:
        raise HTTPException(422, 'Ungültige Nachricht')


@router.get('/api/myai/assistant/sessions/{session_id}/messages/{message_id}/deletion')
def message_deletion(session_id: str, message_id: str, request: Request):
    """CA2b: what „Löschen“ at this message would delete, for the question before it."""
    from myai.chat_delete import preview

    _message_path(session_id, message_id)
    return preview(_owner(request), session_id, message_id)


@router.delete('/api/myai/assistant/sessions/{session_id}/messages/{message_id}')
def delete_message(session_id: str, message_id: str, request: Request, body: Annotated[dict, Body()]):
    """CA2b „Löschen“: the question and its answer go, with their other versions, on all devices.

    The body repeats what the question before it named (``message_ids`` and ``versions`` of the
    preview): exactly that is deleted, or nothing when the chat has changed in between.
    """
    from myai.chat_delete import delete

    _message_path(session_id, message_id)
    named, versions = body.get('message_ids'), body.get('versions')
    if (
        set(body) - {'message_ids', 'versions'}
        or not isinstance(named, list)
        or not 0 < len(named) <= 1000
        or any(not isinstance(item, str) or not 0 < len(item) <= 256 for item in named)
        or type(versions) is not int
        or versions < 0
    ):
        raise HTTPException(422, 'Ungültige Angabe')
    upload_handler = getattr(getattr(getattr(request, 'app', None), 'state', None), 'upload_handler', None)
    return delete(
        _owner(request),
        session_id,
        message_id,
        upload_handler=upload_handler,
        expected={'message_ids': named, 'versions': versions},
    )


@router.get("/api/myai/assistant/sessions")
def sessions(
    request: Request,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    ids: Annotated[list[str] | None, Query(max_length=30)] = None,
):
    owner = _owner(request)
    db = SessionLocal()
    try:
        from myai.base.database import not_in_trash

        query = db.query(Session).filter_by(owner=owner, archived=False).filter(not_in_trash(Session.id))
        if ids:
            query = query.filter(Session.id.in_(ids))
        rows, cursor = _read_page(query, Session, Session.created_at, limit or 100, before)
        page = {'next_before': cursor, 'total': query.count()} if limit is not None or before is not None else {}
        from myai.project_items import area_names

        # Umbaupaket 13: a chat filed in a Vorhaben carries its add-on's area; lists show it there, never as a project.
        areas = area_names(db, owner)
        return {
            "sessions": [
                {
                    "id": row.id,
                    "name": row.name,
                    "model": row.model,
                    "folder": row.folder,
                    "area": areas.get(row.folder),
                    "is_important": bool(row.is_important),
                    "message_count": row.message_count or 0,
                    "created_at": _utc(row.created_at),
                    "updated_at": _utc(row.updated_at),
                    "last_message_at": _utc(row.last_message_at),
                }
                for row in rows
            ],
            **page,
        }
    finally:
        db.close()


def _before_page(query, model, time_column, before):
    from sqlalchemy import and_, or_

    if before is not None:
        boundary = query.with_entities(time_column).filter(model.id == before).first()
        if boundary is None:
            raise HTTPException(404, 'Seitenmarke nicht gefunden')
        stamp = boundary[0]
        if stamp is None:
            query = query.filter(time_column.is_(None), model.id < before)
        else:
            query = query.filter(
                or_(time_column < stamp, time_column.is_(None), and_(time_column == stamp, model.id < before))
            )
    return query


def _read_page(query, model, time_column, limit, before):
    rows = (
        _before_page(query, model, time_column, before)
        .order_by(time_column.desc().nulls_last(), model.id.desc())
        .limit(limit + 1)
        .all()
    )
    return rows[:limit], rows[limit - 1].id if len(rows) > limit else None
