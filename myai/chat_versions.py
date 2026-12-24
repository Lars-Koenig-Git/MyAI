"""Fassungen im Chat: eine bearbeitete Frage oder eine neue Antwort ersetzt ab ihrer Stelle, die alte bleibt.

``chat_messages`` holds exactly the conversation the chat shows. Every other version lies in
``chat_message_versions`` together with everything that followed it. So the model, the search, the
summary and an older paired device see only the shown version, and a chat without versions is stored
as before.

Versions that follow the same message belong together (``parent_id``); the chat shows them as ‹ 2/3 ›.
The shown one has no row; its place is the free one among the stored places.
"""

import asyncio
import json
import time
import uuid
from collections import defaultdict
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import IntegrityError

from myai.base.database import ChatMessage, ChatMessageVersion, Session, utcnow_naive
from myai.chat_quote import split as split_quote

BUSY = 'Bitte warte, bis die laufende Antwort fertig ist.'
GONE = 'Diese Nachricht gibt es in diesem Chat nicht mehr. Öffne den Chat noch einmal.'
_FIELDS = {'id', 'role', 'content', 'metadata', 'timestamp'}
# Chats whose shown version is being replaced right now, with the version that was hidden for it: from
# hiding the old one until the turn that replaces it has ended. Such a chat is also reserved like a chat
# that is being answered (``assistant._active_sessions``), so nothing else writes into it meanwhile.
replacing = {}
# The replacement the running request belongs to. Its own chat turn takes the reservation over.
turn = ContextVar('myai_chat_version_turn', default=None)


@dataclass(frozen=True)
class Started:
    session_id: str
    version_id: str
    # Set for a new answer: the question it answers again.
    question_id: str | None
    question: str | None
    attachments: tuple
    # CA2a: the quoted passage of the replaced question; the edited question and the new answer keep it.
    quote: str | None = None


def _db():
    from myai.assistant import SessionLocal

    return SessionLocal


def _lock():
    from myai.assistant import _lock as chat_lock

    return chat_lock


def _reserved():
    from myai.assistant import _active_sessions

    return _active_sessions


def holds(started):
    """Whether this replacement is still the one its chat is reserved for."""
    return started is not None and replacing.get(started.session_id) == started.version_id


def require_free(session_id):
    """A chat whose shown version is being replaced takes nothing but the turn that replaces it."""
    own = turn.get()
    if session_id in replacing and not (own is not None and own.session_id == session_id and holds(own)):
        raise HTTPException(409, BUSY)


async def free(session_id, wait=900.0):
    """For an automation's turn: waits until no version of this chat is being replaced."""
    end = time.monotonic() + wait
    while session_id in replacing:
        if time.monotonic() >= end:
            raise HTTPException(409, BUSY)
        await asyncio.sleep(0.1)


@contextmanager
def writing(session_id, wait=900.0):
    """For a line written into a chat outside a chat turn: waits until no version of this chat is
    being replaced and keeps it that way while the line is written. ``wait=0`` refuses at once."""
    end = time.monotonic() + wait
    while True:
        with _lock():
            if session_id not in replacing:
                yield
                return
        if time.monotonic() >= end:
            raise HTTPException(409, BUSY)
        time.sleep(0.05)


def _rows(db, session_id):
    return db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.timestamp, ChatMessage.id).all()


def _free(taken):
    place = 1
    while place in taken:
        place += 1
    return place


def stored_messages(text):
    """The messages of a stored version, checked. Raises ValueError for anything else."""
    try:
        messages = json.loads(text)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError('invalid stored version') from error
    if not isinstance(messages, list) or not messages:
        raise ValueError('invalid stored version')
    seen = set()
    for item in messages:
        if (
            not isinstance(item, dict)
            or set(item) != _FIELDS
            or not isinstance(item['id'], str)
            or not item['id']
            or item['id'] in seen
            or not isinstance(item['role'], str)
            or not isinstance(item['content'], str)
            or not isinstance(item['metadata'], (str, type(None)))
            or not isinstance(item['timestamp'], (str, type(None)))
        ):
            raise ValueError('invalid stored version message')
        seen.add(item['id'])
        if item['timestamp'] is not None and datetime.fromisoformat(item['timestamp']).tzinfo is not None:
            raise ValueError('invalid stored version time')
    return messages


def keeping(db, owner, message_id):
    """The chat of this account that keeps the own message ``message_id`` in a stored version, if one does."""
    held = (
        db.query(ChatMessageVersion.session_id, ChatMessageVersion.messages)
        .join(Session, Session.id == ChatMessageVersion.session_id)
        .filter(Session.owner == owner, ChatMessageVersion.messages.contains(json.dumps(message_id), autoescape=True))
    )
    for session_id, text in held:
        try:
            if any(item['id'] == message_id and item['role'] == 'user' for item in stored_messages(text)):
                return session_id
        except ValueError:
            continue
    return None


def _archive(db, session_id, rows, index):
    """Move the shown messages from ``index`` on into a stored version."""
    parent = rows[index - 1].id if index else None
    taken = {
        place for (place,) in db.query(ChatMessageVersion.position).filter_by(session_id=session_id, parent_id=parent)
    }
    version = ChatMessageVersion(
        id=str(uuid.uuid4()),
        session_id=session_id,
        parent_id=parent,
        position=_free(taken),
        created_at=utcnow_naive(),
        messages=json.dumps(
            [
                {
                    'id': row.id,
                    'role': row.role,
                    'content': row.content,
                    'metadata': row.meta_data,
                    'timestamp': row.timestamp.isoformat() if row.timestamp is not None else None,
                }
                for row in rows[index:]
            ],
            ensure_ascii=False,
        ),
    )
    db.add(version)
    for row in rows[index:]:
        db.delete(row)
    db.flush()
    return version


def _restore(db, version):
    """Show a stored version again: its messages return to the chat, its row goes. Returns its first message id."""
    try:
        messages = stored_messages(version.messages)
        for item in messages:
            db.add(
                ChatMessage(
                    id=item['id'],
                    session_id=version.session_id,
                    role=item['role'],
                    content=item['content'],
                    meta_data=item['metadata'],
                    timestamp=datetime.fromisoformat(item['timestamp']) if item['timestamp'] is not None else None,
                )
            )
        db.delete(version)
        db.flush()
        return messages[0]['id']
    except (ValueError, IntegrityError):
        raise HTTPException(409, 'Diese Fassung lässt sich gerade nicht zeigen.') from None


def _require_chat(db, owner, session_id):
    chat = db.query(Session.mode).filter_by(id=session_id, owner=owner).first()
    if chat is None:
        raise HTTPException(404, 'Gespräch nicht gefunden')
    if chat.mode not in (None, 'chat'):
        raise HTTPException(409, 'In diesem Gespräch gibt es keine Fassungen.')


def _require_idle(owner, session_id):
    from myai.agent_work_context import for_session
    from myai.app.device_chat_records import _active_chats

    if session_id in _active_chats(owner):
        raise HTTPException(409, BUSY)
    if for_session(owner, session_id):
        raise HTTPException(409, 'Dieses Gespräch gehört zu einem gespeicherten Auftrag.')


def _attachments(row):
    try:
        metadata = json.loads(row.meta_data) if row.meta_data else {}
    except ValueError:
        return ()
    refs = metadata.get('attachment_refs') if isinstance(metadata, dict) else None
    if not isinstance(refs, list):
        return ()
    return tuple(
        ref['attachment_id'] for ref in refs if isinstance(ref, dict) and isinstance(ref.get('attachment_id'), str)
    )


def start(owner, session_id, message_id):
    """Hide the shown version from this message on, so that the next turn takes its place.

    An own message is replaced by the edited one; an answer is written anew for the question before it.
    The caller ends with ``undo``: it shows the hidden version again if nothing took its place.
    """
    with _lock():
        _require_idle(owner, session_id)
        with _db().begin() as db:
            _require_chat(db, owner, session_id)
            rows = _rows(db, session_id)
            index = next((i for i, row in enumerate(rows) if row.id == message_id), None)
            if index is None or rows[index].role not in ('user', 'assistant'):
                raise HTTPException(404, GONE)
            question = None
            if rows[index].role == 'assistant':
                if not index or rows[index - 1].role != 'user':
                    raise HTTPException(409, 'Zu dieser Antwort gibt es keine Frage, die neu beantwortet werden kann.')
                question = rows[index - 1]
            source = question or rows[index]
            attachments = _attachments(source)
            quote, text = split_quote(source.content)
            question_id = question.id if question else None
            version = _archive(db, session_id, rows, index)
            started = Started(session_id, version.id, question_id, text if question else None, attachments, quote)
        replacing[session_id] = started.version_id
        _reserved().add(session_id)
        return started


def undo(owner, started):
    """End a replacement: if nothing took the place of the hidden version, show it again (returns True).

    Only the first call for a replacement does anything, so every way a turn can end may call it.
    """
    with _lock():
        if not holds(started):
            return False
        try:
            with _db().begin() as db:
                version = db.get(ChatMessageVersion, started.version_id)
                if version is None or version.session_id != started.session_id:
                    return False
                last = (
                    db.query(ChatMessage.id)
                    .filter_by(session_id=started.session_id)
                    .order_by(ChatMessage.timestamp.desc(), ChatMessage.id.desc())
                    .limit(1)
                    .scalar()
                )
                if last != version.parent_id:
                    return False
                _restore(db, version)
                return True
        except HTTPException:
            # It stays a stored version the person can page to.
            return False
        finally:
            del replacing[started.session_id]
            _reserved().discard(started.session_id)


class _Turn(StreamingResponse):
    """The answer of a replacement. However it ends, even before its first byte, the replacement ends."""

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                # A stream the browser left is closed first, so that what it saved until then counts.
                await self.body_iterator.aclose()
            finally:
                self.ended()


async def new_version_turn(owner, body, run):
    """One chat turn that replaces the shown version from ``new_version_of`` on.

    ``run(body, answer_to)`` is the normal chat turn. If it saves nothing (wrong request, model
    unreachable, stopped before the first word), the earlier version is shown again.
    """
    from myai.agent_work_context import current as work_current

    body = dict(body)
    message_id, session_id = body.pop('new_version_of'), body.get('session_id')
    if (
        not isinstance(message_id, str)
        or not 0 < len(message_id) <= 256
        or not isinstance(session_id, str)
        or not 0 < len(session_id) <= 100
    ):
        raise HTTPException(422, 'Ungültige Nachricht')
    if work_current.get() or body.get('mode', 'chat') != 'chat':
        raise HTTPException(409, 'Fassungen gibt es nur im normalen Chat.')
    started = start(owner, session_id, message_id)
    own = turn.set(started)
    try:
        if not body.get('attachments'):
            # The edited question and the new answer keep the files of the question.
            body['attachments'] = list(started.attachments)
        # The quote is the one stored with the question, whatever the request says.
        body['quote'] = started.quote
        if started.question_id:
            body['message'] = started.question
            body.pop('client_turn_id', None)
        response = await run(body, started.question_id)
    except BaseException:
        undo(owner, started)
        raise
    finally:
        turn.reset(own)

    async def guarded(stream):
        try:
            async with aclosing(stream) as chunks:
                async for chunk in chunks:
                    yield chunk
        finally:
            undo(owner, started)

    answer = _Turn(
        guarded(response.body_iterator),
        status_code=response.status_code,
        headers=response.headers,
        background=response.background,
    )
    answer.ended = lambda: undo(owner, started)
    return answer


def add_answer(owner, session_id, message_id, expected, text, cost=None):
    """Save ``text`` as a new version of the answer ``message_id`` (Kürzer, Einfacher); returns its id.

    ``cost``: what writing it cost (usage_costs.receipt).
    """
    with _lock():
        _require_idle(owner, session_id)
        with _db().begin() as db:
            _require_chat(db, owner, session_id)
            rows = _rows(db, session_id)
            index = next((i for i, row in enumerate(rows) if row.id == message_id), None)
            if index is None or rows[index].role != 'assistant':
                raise HTTPException(404, GONE)
            if rows[index].content != expected:
                raise HTTPException(409, 'Die Antwort wurde inzwischen geändert. Bitte noch einmal versuchen.')
            _archive(db, session_id, rows, index)
            identifier = str(uuid.uuid4())
            metadata = json.dumps({'cost': cost}) if cost else None
            db.add(
                ChatMessage(id=identifier, session_id=session_id, role='assistant', content=text, meta_data=metadata)
            )
            return identifier


def answer_text(owner, session_id, message_id):
    with _db()() as db:
        _require_chat(db, owner, session_id)
        row = db.query(ChatMessage.content).filter_by(id=message_id, session_id=session_id, role='assistant').first()
    if row is None:
        raise HTTPException(404, GONE)
    return row.content


def show(owner, session_id, version_id):
    """Show another version; the one shown until now is stored in its place. Returns its first message."""
    with _lock():
        _require_idle(owner, session_id)
        with _db().begin() as db:
            _require_chat(db, owner, session_id)
            version = db.get(ChatMessageVersion, version_id)
            if version is None or version.session_id != session_id:
                raise HTTPException(404, 'Diese Fassung gibt es nicht mehr. Öffne den Chat noch einmal.')
            rows = _rows(db, session_id)
            if version.parent_id is None:
                index = 0
            else:
                index = next((i + 1 for i, row in enumerate(rows) if row.id == version.parent_id), None)
                if index is None:
                    raise HTTPException(409, 'Diese Fassung gehört zu einer anderen Fassung weiter oben.')
            if index < len(rows):
                _archive(db, session_id, rows, index)
            return _restore(db, version)


def heal(owner, session_id):
    """After a crash between hiding a version and saving its successor: show the one stored last again.

    That is the version the person was looking at. Its place among the others says nothing about it:
    paged back to the first one, it is stored again in the first place.
    """
    with _db()() as db:
        if db.query(ChatMessageVersion.id).filter_by(session_id=session_id).first() is None:
            return
    from myai.app.device_chat_records import _active_chats

    with _lock():
        if session_id in _active_chats(owner):
            return
        with _db().begin() as db:
            if db.query(Session.id).filter_by(id=session_id, owner=owner).first() is None:
                return
            last = (
                db.query(ChatMessage.id)
                .filter_by(session_id=session_id)
                .order_by(ChatMessage.timestamp.desc(), ChatMessage.id.desc())
                .limit(1)
                .scalar()
            )
            version = (
                db.query(ChatMessageVersion)
                .filter_by(session_id=session_id, parent_id=last)
                .order_by(
                    ChatMessageVersion.created_at.desc().nulls_last(),
                    ChatMessageVersion.position.desc(),
                    ChatMessageVersion.id.desc(),
                )
                .first()
            )
            if version is not None:
                _restore(db, version)


def shown(db, session_id):
    """Per shown message with other versions: its place, their number and the neighbours to switch to."""
    groups = defaultdict(list)
    for identifier, parent, place in db.query(
        ChatMessageVersion.id, ChatMessageVersion.parent_id, ChatMessageVersion.position
    ).filter_by(session_id=session_id):
        groups[parent].append((place, identifier))
    if not groups:
        return {}
    result = {}
    previous = None
    for (identifier,) in (
        db.query(ChatMessage.id).filter_by(session_id=session_id).order_by(ChatMessage.timestamp, ChatMessage.id)
    ):
        stored = groups.get(previous)
        if stored:
            own = (_free({place for place, _ in stored}), '')
            order = sorted([*stored, own])
            at = order.index(own)
            result[identifier] = {
                'current': at + 1,
                'total': len(order),
                'previous': order[at - 1][1] if at else None,
                'next': order[at + 1][1] if at + 1 < len(order) else None,
            }
        previous = identifier
    return result
