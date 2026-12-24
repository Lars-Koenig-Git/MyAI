"""Fotosuche im Chat: „/fotos Urlaub am See“ and „Zeig mir Bilder vom Hund“.

„/fotos“ stays on this device: the words go into the metadata of one saved chat message with a fixed, neutral text.
The words reach neither a model nor a paired device, and no model ever gets the fixed text (``for_model``). On the
person's explicit request the model may use the tool: its words go out, the number of hits comes back, nothing else.
Either way the page itself loads the pictures (myaiChatPhotos.js); the chat keeps the search, never a picture.
"""

from __future__ import annotations

from datetime import timedelta
import json
import logging
import os
import uuid

from fastapi import HTTPException, Request

from myai.assistant_base import _lock, _owner, router
from myai.base.database import ChatMessage, Project, Session, SessionLocal, utcnow_naive

TOOL = 'search_photos'
FIELD = 'photo_search'
MAX_QUERY = 300
# The text of a „/fotos“ message where its pictures cannot be shown (a paired device, an export). A chat's model never gets it.
TEXT = 'Fotosuche. Die Bilder liegen auf deinem PC.'
CHAT_NAME = 'Fotosuche'
_JOINERS = {'\u200c', '\u200d', *map(chr, range(0xE0020, 0xE0080))}
logger = logging.getLogger(__name__)

SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': "Show the user their own photos. Call it only when the user explicitly asks to search for or "
        'show photos or pictures („Such Fotos vom Urlaub“, „Zeig mir Bilder vom Hund“). Never call it for questions or '
        'stories about a topic, such as „Wie war mein Urlaub?“, and never to find something out. The pictures appear '
        'under your answer; you get only their number and see neither pictures nor places, names or dates.',
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': 'What the photos show, in German, e.g. „Hund am Strand“.'},
            },
            'required': ['query'],
            'additionalProperties': False,
        },
    },
}


def on_phone():
    return os.environ.get('MYAI_RUNTIME') == 'android'


def offered():
    """Only where a person is in the chat and sees the pictures: no automation, no saved job."""
    from myai.agent_work_context import current as saved_work
    from myai.assistant_context import specialist_request
    from myai.schedules import running

    return (specialist_request.get() or {}).get('mode') == 'chat' and not running.get() and not saved_work.get()


def _query(value):
    text = ' '.join(value.split()) if isinstance(value, str) else ''
    # Joined emojis and flags hold signs that Python calls unprintable.
    if not all(char.isprintable() or char in _JOINERS for char in text):
        raise HTTPException(422, 'In der Suche ist ein unlesbares Zeichen. Bitte tippe sie neu ein.')
    if not 1 <= len(text) <= MAX_QUERY:
        raise HTTPException(422, f'Schreib, was auf den Fotos sein soll (höchstens {MAX_QUERY} Zeichen).')
    return text


def _found(owner, query):
    """What the model may know: the number of hits, or why there are none."""
    from myai.photos import index, model, search

    if on_phone():
        return _found_on_pc(owner, query)
    with SessionLocal() as db:
        status = index.status(db, owner)
        if not status['folders'] and not status['photos']:
            return 'Es ist noch kein Fotoordner ausgewählt. Der Knopf dafür steht unter deiner Antwort.'
        try:
            result = search.search(db, owner, query, limit=1)
        except model.ModelMissing:
            return 'Die Fotosuche ist auf diesem Gerät noch nicht eingerichtet.'
    return _counted(result['total'], result['waiting'])


def _counted(total, waiting):
    if not total:
        text = 'Keine passenden Fotos gefunden.'
    else:
        text = f'{total} {"Foto" if total == 1 else "Fotos"} gefunden. Die Bilder stehen unter deiner Antwort.'
    return text + (' Weitere Fotos werden noch vorbereitet.' if waiting else '')


_PC_BUSY = 'Der PC ist gerade beschäftigt. Frag gleich noch einmal.'


def _found_on_pc(owner, query):
    """The paired PC searches: only the number of hits comes back here, as at the PC itself."""
    from myai.app import device_photo_link as link

    message = {'v': 1, 'op': 'search', 'text': query, 'filters': {}, 'exact_only': False, 'offset': 0, 'limit': 1}
    try:
        header, _ = link.ask(SessionLocal, owner, message)
    except link.Unreachable as error:
        if error.reason == 'busy':
            return _PC_BUSY
        if error.reason == 'unreachable':
            return 'Der PC ist gerade nicht erreichbar.'
        return 'Dieses Handy ist noch mit keinem PC verbunden. Der Knopf dafür steht unter deiner Antwort.'
    if not header['ok']:
        if header.get('error') == 'busy':
            return _PC_BUSY
        return 'Die Fotosuche am PC ist gerade nicht möglich. Der Knopf unter deiner Antwort sagt mehr.'
    return _counted(header['total'], header['waiting'])


def tool(content, owner):
    """Run one search_photos call from the agent loop."""
    try:
        values = json.loads(content)
    except (TypeError, ValueError):
        values = None
    if not isinstance(values, dict) or not owner or not offered():
        return {'error': 'Fotos kann ich hier nicht suchen.', 'exit_code': 1}
    try:
        query = _query(values.get('query'))
        found = _found(owner, query)
    except HTTPException as error:
        return {'error': str(error.detail), 'exit_code': 1}
    except Exception as error:  # noqa: BLE001 - the turn goes on; only the type is logged
        logger.warning('Fotosuche im Chat fehlgeschlagen: %s', type(error).__name__)
        return {'error': 'Die Fotosuche war gerade nicht erreichbar.', 'exit_code': 1}
    return {
        'output': f'{found} Sag das in einem kurzen Satz; beschreibe die Bilder nicht, du siehst sie nicht.',
        'exit_code': 0,
        'chat_cards': {'kind': 'photos', 'query': query},
    }


def for_model(messages):
    """A chat's history without its „/fotos“ messages (recognised by their text, also after the device sync)."""
    return [item for item in messages if item.get('role') != 'assistant' or item.get('content') != TEXT]


@router.post('/api/myai/assistant/photos', status_code=201)
async def save_search(request: Request):
    """„/fotos …“: keep the search in the chat (a new one without ``session_id``). No model is involved."""
    from starlette.concurrency import run_in_threadpool

    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        body = None
    if not isinstance(body, dict) or set(body) - {'session_id', 'text', 'project'}:
        raise HTTPException(422, 'Ungültige Anfrage')
    session_id, project = body.get('session_id'), body.get('project')
    for value in (session_id, project):
        if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 200):
            raise HTTPException(422, 'Ungültige Anfrage')
    return await run_in_threadpool(_save, owner, session_id, project, _query(body.get('text')))


def name_by_question(db, owner, session_id, question):
    """A chat begun with „/fotos“ gets its name from the first real question, like any other chat."""
    chat = db.query(Session).filter_by(id=session_id, owner=owner, name=CHAT_NAME).first()
    if chat and not db.query(ChatMessage.id).filter_by(session_id=session_id, role='user').first():
        chat.name = question[:60] or CHAT_NAME


def _save(owner, session_id, project, query):
    from myai.agent_work_context import for_session
    from myai.assistant_chat_routes import _refuse_busy_chat
    from myai.assistant_model_context import _require_writable_chat

    if session_id:
        _refuse_busy_chat(owner, session_id)
        _require_writable_chat(owner, session_id)
        if for_session(owner, session_id):
            raise HTTPException(
                409, 'In einem gespeicherten Auftrag gibt es keine Fotosuche. Nimm dafür einen anderen Chat.'
            )
    with _lock, SessionLocal.begin() as db:
        now = utcnow_naive()
        if session_id:
            chat = db.query(Session).filter_by(id=session_id, owner=owner).first()
            if chat is None:
                raise HTTPException(404, 'Gespräch nicht gefunden')
            last = (
                db.query(ChatMessage.timestamp)
                .filter(ChatMessage.session_id == session_id, ChatMessage.timestamp.is_not(None))
                .order_by(ChatMessage.timestamp.desc())
                .first()
            )
            if last and last[0] >= now:
                now = last[0] + timedelta(microseconds=1)
        else:
            known = project and db.query(Project.name).filter_by(owner=owner, name=project).first()
            chat = Session(
                id=str(uuid.uuid4()),
                owner=owner,
                name=CHAT_NAME,
                mode='chat',
                endpoint_url='',
                model='',
                headers={},
                folder=project if known else None,
            )
            db.add(chat)
            db.flush()
        message = ChatMessage(
            id=str(uuid.uuid4()),
            session_id=chat.id,
            role='assistant',
            content=TEXT,
            meta_data=json.dumps({FIELD: {'query': query}}, ensure_ascii=False),
            timestamp=now,
        )
        db.add(message)
        db.flush()
        chat.message_count = db.query(ChatMessage).filter_by(session_id=chat.id).count()
        chat.last_message_at = chat.updated_at = now
        return {'session_id': chat.id, 'message_id': message.id}
