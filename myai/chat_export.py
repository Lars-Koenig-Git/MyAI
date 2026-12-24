"""Daten verwalten, Paket 2: a chat as a readable file (Text here, PDF in the browser from the same lines).

Who, when, what; attachments by name only. Nothing but the person's own saved chat is read.
"""

from datetime import datetime, timezone
import json
import re

from fastapi import APIRouter, HTTPException, Query, Request

from myai.base.database import ChatMessage, Session, SessionLocal
from myai.base.attachment_refs import display_filename, upload_display_name
from myai.engine.auth_helpers import require_user

router = APIRouter(prefix='/api/myai/assistant/sessions')

_THINKING = re.compile(r'<think>[\s\S]*?</think>|<think>[\s\S]*$')
# Markers MyAI keeps in a saved question for the model; the attachment itself is named below the text.
_MARKERS = re.compile(
    r'^\[(?:Attachment|Attachment description|Image attached|Attached (?:document|non-text) file)\b[^\n]*\]\n?', re.M
)


def _owner(request: Request):
    owner = require_user(request)
    if not owner or getattr(request.state, 'api_token', False):
        raise HTTPException(401, 'Anmeldung erforderlich')
    return owner


def _zone(name):
    from myai.engine.user_time import resolve_user_timezone

    try:
        return resolve_user_timezone(name) if name else datetime.now().astimezone().tzinfo
    except (ValueError, KeyError, OSError):
        return datetime.now().astimezone().tzinfo


def _when(value, zone):
    if value is None:
        return ''
    return value.replace(tzinfo=timezone.utc).astimezone(zone).strftime('%d.%m.%Y, %H:%M')


def _attachments(metadata):
    names = []
    for key in ('attachment_refs', 'attachments'):
        items = metadata.get(key)
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict):
                continue
            name = upload_display_name(item) if key == 'attachments' else display_filename(item.get('name'))
            if name not in names:
                names.append(name)
    return names


def _entry(row, owner_name, zone):
    try:
        metadata = json.loads(row.meta_data) if row.meta_data else {}
    except (TypeError, ValueError):
        metadata = {}
    metadata = metadata if isinstance(metadata, dict) else {}
    text = row.content if isinstance(row.content, str) else ''
    quote = None
    if row.role == 'user':
        from myai.chat_quote import split

        quote, text = split(text)
        who = 'Du'
    else:
        persona = metadata.get('persona_name')
        who = persona.strip() if isinstance(persona, str) and persona.strip() else owner_name
        text = _THINKING.sub('', text)
    text = _MARKERS.sub('', text).strip()
    return {
        'who': who,
        'when': _when(row.timestamp, zone),
        'quote': quote.strip() if quote else '',
        'text': text,
        'attachments': _attachments(metadata),
    }


def transcript(owner, session_id, zone):
    """The chat's title and its messages as {who, when, quote, text, attachments}, oldest first."""
    from myai.assistant_name import name_for

    with SessionLocal() as db:
        session = db.query(Session).filter_by(id=session_id, owner=owner).first()
        if session is None:
            raise HTTPException(404, 'Gespräch nicht gefunden')
        rows = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == session_id, ChatMessage.role.in_(('user', 'assistant')))
            .order_by(ChatMessage.timestamp, ChatMessage.id)
            .all()
        )
        title = (session.name or '').strip() or 'Chat'
        name = name_for(owner)
        entries = [_entry(row, name, zone) for row in rows]
    return title, [entry for entry in entries if entry['text'] or entry['attachments']]


def as_text(title, entries, now):
    lines = [f'Chat „{title}“', f'Heruntergeladen am {now}', '']
    for entry in entries:
        lines.append(f'{entry["who"]} – {entry["when"]}' if entry['when'] else entry['who'])
        if entry['quote']:
            lines.append('Bezieht sich auf: „' + ' '.join(entry['quote'].split()) + '“')
        if entry['text']:
            lines.append(entry['text'])
        for name in entry['attachments']:
            lines.append(f'Anhang: {name}')
        lines.append('')
    return '\n'.join(lines)


def file_title(title: str) -> str:
    """The chat's title as a file name, by the rule of myaiDownload.js downloadName: what Windows forbids
    becomes one „_“, though not at the start or end („Und in Berlin?“ → „Und in Berlin“, N1 b)."""
    marked = re.sub(r'[\\/<>:"|?*]+', '\x00', title or '').strip(' .\x00')
    return display_filename(marked.replace('\x00', '_'), 'Chat')


@router.get('/{session_id}/export')
def export_chat(session_id: str, request: Request, tz: str | None = Query(None, max_length=80)):
    owner = _owner(request)
    zone = _zone(tz)
    title, entries = transcript(owner, session_id, zone)
    now = datetime.now(timezone.utc).astimezone(zone).strftime('%d.%m.%Y um %H:%M')
    return {
        'title': title,
        'file_name': file_title(title),
        'downloaded': now,
        'entries': entries,
        'text': as_text(title, entries, now),
    }
