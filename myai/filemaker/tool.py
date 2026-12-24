"""Das Chat-Werkzeug ``make_file``: eine fertige Datei mit Karte unter der Antwort.

Die Datei liegt wie jeder Anhang in MyAIs Ablage (mit gewähltem Ordner unter „Projekte/…/Aus Chats“ oder „Chats/…“),
geht in Sicherung und Geräteabgleich über die Karte der Antwort mit und bekommt „Rückgängig“ über das Protokoll. Eine
neue Fassung (``file_id``) ist eine neue Datei gleichen Namens; die alte bleibt an ihrer Antwort erreichbar.

Rechte: wie „Dokumente anlegen“ (nur lesen, gar nicht, beim ersten Mal fragen, je Persönlichkeit).
"""

from __future__ import annotations

import asyncio
from io import BytesIO
import json
import logging
import re

from fastapi import HTTPException, UploadFile

from myai.filemaker import build as builder
from myai.filemaker import pictures, spec as specs
from myai.filemaker.sources import Sources
from myai.filemaker.spec import KIND_NAMES, SpecError

log = logging.getLogger(__name__)
TOOL = 'make_file'
MAX_KEPT_SPEC = 60_000  # bytes; device sync takes a text of a card up to 80 000 (device_chat_cards.MAX_TEXT)
_ASKED = re.compile(r'datei|excel|tabelle|folie|präsentation|pdf|word|xlsx|pptx|docx|export', re.I)

# The tool's own description stays short, because it travels with every message and a small model has little room.
# What goes into ``content`` the model reads with action=form, only when a file is wanted.
SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': (
            'Erstellt eine fertige Datei zum Herunterladen: Excel, Folien, Word oder PDF. Erst action=form mit kind '
            '(sagt, was in content gehört), dann make. Zum Ändern erst read, dann make mit file_id. Design und Farben sind fest: Wünsche dazu '
            'zuerst ablehnen, nicht bauen.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['form', 'make', 'read']},
                'kind': {'type': 'string', 'enum': list(specs.KINDS)},
                'title': {'type': 'string'},
                'content': {'type': 'object'},
                'file_id': {'type': 'string'},
            },
            'required': ['action'],
        },
    },
}
_TABLE_FORM = (
    'Tabelle: {"columns":[{"name":"Betrag","type":"currency","currency":"EUR"}],"rows":[[12.5]],"totals":["Betrag"]}; '
    'type ist text, number, currency, date oder percent; totals nennt Spalten, die eine Summe bekommen. Zahlen aus '
    'einer CSV- oder Excel-Datei der Person nie abschreiben, sondern statt columns und rows '
    '"from":{"file":"Dateiname oder file_id","sheet":"...","columns":["..."]} (sheet und columns nur bei Bedarf).'
)
_CHART_FORM = (
    'Diagramm: {"type":"bar","title":"...","unit":"€","labels":["Jan"],"series":[{"name":"Umsatz","values":[3]}]}; '
    'type ist bar, line oder pie. Aus einer Datei der Person statt labels und series '
    '"from":{"file":"...","labels":"Spalte","values":["Spalte"],"operation":"sum"} (sum, count oder value).'
)
_PAGES_FORM = (
    'content: {"subtitle":"...","sections":[{"heading":"...","text":"...","table":Tabelle,"chart":Diagramm}]}. text '
    'kennt Absätze, Listen („- “) und **fett**; table und chart nur, wo sie passen. Statt sections geht "document" '
    f'mit der ID eines vorhandenen Dokuments. {_TABLE_FORM} {_CHART_FORM}'
)
_FORMS = {
    'xlsx': f'content: {{"sheets":[{{"name":"Blattname", dazu die Angaben einer Tabelle}}]}}. {_TABLE_FORM}',
    'pptx': (
        'content: {"subtitle":"...","slides":[{"title":"...","bullets":["..."],"table":Tabelle,"chart":Diagramm,'
        '"notes":"..."}],"closing":{"title":"...","text":"..."}}. Je Folie nur, was passt; die Titelfolie macht MyAI '
        f'aus title und subtitle. {_TABLE_FORM} {_CHART_FORM}'
    ),
    'docx': _PAGES_FORM,
    'pdf': _PAGES_FORM,
}
_AFTERWARDS = (
    'Gestaltung, Summen und Seiten macht MyAI. Danach kurz sagen, was die Datei enthält; die Karte mit '
    '„Herunterladen“ steht schon unter der Antwort, schreibe keinen Link.'
)

_DESIGN = (
    'Farben und Design sind fest, im Projekt kommen nur Logo, Kopf- und Fußzeile und Schrift aus dessen „Aussehen“. '
    'Will die Person ein anderes Design oder ihre eigene Folien- oder Word-Datei geändert haben, baue noch nichts: Sage '
    'zuerst in einem Satz, dass MyAI das Design nicht ändern oder übernehmen kann, und frage, ob es die Datei trotzdem '
    'in MyAIs Design erstellen soll.'
)
_PROGRAMS = {'pptx': 'PowerPoint', 'docx': 'Word'}


def _form(kind):
    if kind not in _FORMS:
        return _fail('Welche Art? Gib kind an: xlsx, pptx, docx oder pdf.')
    return {
        'output': f'make_file mit action=make, kind={kind}, title und content. {_FORMS[kind]} '
        + (f'{_DESIGN} ' if kind in _PROGRAMS else '')
        + _AFTERWARDS,
        'exit_code': 0,
    }


def _fail(message, *, rejected=True, foreign=False):
    if foreign:  # names from a file of the person: outside data, never MyAI's own words
        return {'error': message, 'exit_code': 1, 'guard': True}
    return {'error': message, 'exit_code': 1, **({'rejected': True} if rejected else {})}


def _look(db, owner, session_id, handler):
    """„Aussehen von Word und PDF“ of the chat's project; {} without one."""
    from myai import chat_files, project_look
    from myai.base.database import Project, Session

    name = db.query(Session.folder).filter_by(id=session_id, owner=owner).scalar()
    project = db.query(Project).filter_by(owner=owner, name=name).first() if name else None
    if project is None:
        return {}
    look = project_look.read(db, project)
    result = {'kopf': look['kopf'], 'fuss': look['fuss'], 'schrift': look['schrift']}
    if look['logo']:
        row = chat_files._rows(owner, handler, [look['logo']['upload']]).get(look['logo']['upload'])
        if row is not None:
            try:
                result['logo'] = pictures.picture(chat_files.load(row['path']), look['logo']['mime'])
            except HTTPException:
                log.warning('Das Logo ließ sich nicht lesen; die Datei entsteht ohne.')
    return result


def _events(owner, session_id):
    """Every file card of this chat, oldest first: (card, id of its protocol entry or None)."""
    from myai.base.database import ChatMessage, Session, SessionLocal

    found = []
    with SessionLocal() as db:
        rows = (
            db.query(ChatMessage.meta_data)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(Session.id == session_id, Session.owner == owner, ChatMessage.role == 'assistant')
            .filter(ChatMessage.meta_data.contains('"kind": "file"'))
            .order_by(ChatMessage.timestamp, ChatMessage.id)
        )
        for (raw,) in rows:
            try:
                events = json.loads(raw).get('tool_events') or []
            except (ValueError, TypeError, AttributeError):
                continue
            for event in events:
                card = event.get('chat_cards') if isinstance(event, dict) else None
                if isinstance(card, dict) and card.get('kind') == 'file':
                    log_entry = event.get('myai_log')
                    found.append((card, log_entry.get('id') if isinstance(log_entry, dict) else None))
    return found


def cards(owner, session_id, turn=None):
    """The file cards of this chat that were not taken back, oldest first (with those of the running answer)."""
    from myai import action_log

    found = _events(owner, session_id)
    found += [(card, entry) for card, entry in (turn or {}).get('made', ())]
    states = action_log.states(owner, {entry for _card, entry in found if entry})
    return [
        card
        for card, entry in found
        if not card.get('undone') and not (entry and states.get(entry, {}).get('state') == action_log.UNDONE)
    ]


def mark_undone(owner, entry_id):
    """„Rückgängig“ on the card itself: the protocol stays on this device, the card also tells the others."""
    from myai.base.models import get_session_manager_instance

    for db, row, metadata, index in _answers(owner, entry_id, lambda event: event.get('myai_log')):
        card = metadata['tool_events'][index].get('chat_cards')
        if isinstance(card, dict) and card.get('kind') == 'file':
            card['undone'] = True
            row.meta_data = json.dumps(metadata, ensure_ascii=False)
            session_id = row.session_id
            db.commit()
            manager = get_session_manager_instance()
            if manager is not None:
                manager.sessions.pop(session_id, None)


def _answers(owner, entry_id, link, session_id=None):
    """``(db, row, metadata, index)`` of each answer with a step whose ``link(step)`` is the protocol entry."""
    from myai.base.database import ChatMessage, Session, SessionLocal

    with SessionLocal() as db:
        rows = (
            db.query(ChatMessage)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(Session.owner == owner, ChatMessage.role == 'assistant')
            .filter(ChatMessage.meta_data.contains(entry_id))
        )
        if session_id is not None:
            rows = rows.filter(Session.id == session_id)
        for row in rows.all():
            metadata = json.loads(row.meta_data)
            events = metadata.get('tool_events') or ()
            index = next((i for i, event in enumerate(events) if (link(event) or {}).get('id') == entry_id), None)
            if index is not None:
                yield db, row, metadata, index


def _family(all_cards, wanted):
    """The newest card of the file ``wanted`` (its id or name) belongs to, or SpecError."""
    named = [c for c in all_cards if wanted in (c['id'], c['name'])]
    if not named:
        names = ', '.join(sorted({f'{c["name"]} (file_id {c["id"]})' for c in all_cards})) or 'keine'
        error = SpecError(f'Diese Datei hat der Chat nicht. Vorhanden: {names}.')
        error.foreign = bool(all_cards)
        raise error
    family = named[-1].get('family')
    return [c for c in all_cards if c.get('family') == family][-1]


def _design_note(owner, session_id, kind, sources, turn):
    """One line under the first version of slides or Word: whose design it has, also when the model did not say it."""
    if kind not in _PROGRAMS:
        return ''
    made = {card['id'] for card, _entry in _events(owner, session_id) + list((turn or {}).get('made', ()))}
    attached = sources.files or sources._attached()
    if any(ident not in made and name.lower().endswith(f'.{kind}') for ident, name in attached.items()):
        return 'Neue Datei in MyAIs Design. Das Design deiner angehängten Datei ist nicht übernommen.'
    return f'MyAIs Design. Ändern kannst du es nach dem Herunterladen in {_PROGRAMS[kind]}.'


def _upload(handler, owner, name, data):
    stored = handler.save_upload(UploadFile(BytesIO(data), filename=name), 'local', owner=owner, limited=False)
    if stored.get('mime') != builder.MIME[name.rsplit('.', 1)[1]]:
        stored = {**stored, 'mime': builder.MIME[name.rsplit('.', 1)[1]]}
    return stored


def _checked(values, sources, look):
    """The checked content and the built file; an error after a look into a file is marked as outside data."""
    try:
        checked = specs.normalize(values, sources)
        return checked, builder.build(checked, look)
    except SpecError as error:
        error.foreign = error.foreign or sources.used
        raise


def make(owner, session_id, raw, turn=None, *, handler=None):
    """Build and file the file of ``raw``; returns the tool result with card and „Rückgängig“."""
    from myai import action_log
    from myai.base.database import SessionLocal
    from myai.engine.tool_utils import get_upload_handler

    handler = handler or (turn or {}).get('handler') or get_upload_handler()
    if handler is None:
        raise SpecError('Die Dateiablage ist gerade nicht erreichbar.')
    values = dict(raw)
    wanted = values.pop('file_id', None)
    previous = None
    if wanted:
        previous = _family(cards(owner, session_id, turn), wanted)
        values.setdefault('kind', previous['format'])
        if values['kind'] != previous['format']:
            raise SpecError(
                f'Eine neue Fassung bleibt {KIND_NAMES[previous["format"]]}; für eine andere Art ohne file_id.'
            )
        values.setdefault('title', previous['title'])
    sources = Sources(owner, session_id, handler, (turn or {}).get('files'))
    with SessionLocal() as db:
        look = _look(db, owner, session_id, handler)
    checked, (data, preview, note) = _checked(values, sources, look)
    if not previous:
        note = ' '.join(filter(None, (note, _design_note(owner, session_id, checked['kind'], sources, turn))))
    name = previous['name'] if previous else builder.filename(checked['title'], checked['kind'])
    try:
        stored = _upload(handler, owner, name, data)
    except HTTPException as error:
        raise SpecError(str(error.detail)) from None
    ident = stored['id']
    mime = builder.MIME[checked['kind']]
    kept = json.dumps(values, ensure_ascii=False, separators=(',', ':'), default=str)
    card = {
        'kind': 'file',
        'id': ident,
        'name': name,
        'title': checked['title'],
        'format': checked['kind'],
        'size': len(data),
        'version': previous['version'] + 1 if previous else 1,
        'family': previous['family'] if previous else ident,
        'ref': {
            'type': 'attachment_ref',
            'attachment_id': ident,
            'name': name,
            'mime': mime,
            'size': len(data),
            'checksum_sha256': stored.get('checksum_sha256') or stored['hash'],
        },
        'preview': preview,
        'note': note,
        'spec': kept if len(kept.encode()) <= MAX_KEPT_SPEC else '',
    }
    summary = f'Datei „{name}“ erstellt' + (f' (Fassung {card["version"]})' if previous else '')
    entry, line = action_log.logged(owner, action_log.FILE, 'create', summary, after={'upload': ident}, item_id=ident)
    if turn is not None:
        turn.setdefault('made', []).append((card, entry))
        turn.setdefault('files', {})[ident] = name
    return {
        'output': f'{summary}. file_id {ident}. {line}' + (f' Hinweis für die Person: {note}' if note else ''),
        'exit_code': 0,
        'chat_cards': card,
        'myai_log': action_log.chat_log(entry, summary, ident),
        # Without a title of its own the file is named after a document: those words are outside data.
        **({} if raw.get('title') else {'guard': True}),
    }


def _check_only(owner, session_id, raw, turn):
    """The whole build without keeping anything, so that a question is only asked for a file that can be made."""
    handler = turn.get('handler')
    values = dict(raw)
    wanted = values.pop('file_id', None)
    if wanted:
        previous = _family(cards(owner, session_id, turn), wanted)
        values.setdefault('kind', previous['format'])
        values.setdefault('title', previous['title'])
    return _checked(values, Sources(owner, session_id, handler, turn.get('files')), {})[0]


def _read(owner, session_id, raw, turn):
    card = _family(cards(owner, session_id, turn), raw.get('file_id'))
    if not card.get('spec'):
        return _fail('Die Angaben dieser Datei sind zu groß zum Aufheben; baue sie neu aus dem Inhalt.', rejected=False)
    values = json.loads(card['spec'])
    head = {key: values.pop(key) for key in ('kind', 'title') if key in values}
    return {
        'output': json.dumps(
            {'file_id': card['id'], 'name': card['name'], 'version': card['version'], **head, 'content': values},
            ensure_ascii=False,
        ),
        'exit_code': 0,
        'guard': True,
    }


def execute(content, owner, session_id, user_message=''):
    from myai import chat_files, permission_ask
    from myai.document_permissions import documents_allowed

    if not isinstance(owner, str) or not owner or not session_id:
        return _fail('Dateien lassen sich nur in einem Chat erstellen.')
    if not documents_allowed(owner):
        return _fail('Dokumente anlegen ist nicht erlaubt.')
    try:
        raw = json.loads(content or '{}')
    except ValueError:
        raw = None
    if not isinstance(raw, dict):
        return _fail('Die Angaben sind kein JSON-Objekt.')
    turn = chat_files.authority.get()
    turn = turn if isinstance(turn, dict) and turn.get('owner') == owner else {}
    action = raw.pop('action', None) or 'make'
    try:
        if action == 'read':
            return _read(owner, session_id, raw, turn)
        content = raw.pop('content', None) or {}
        if not isinstance(content, dict):
            return _fail('„content“ ist ein Objekt. action=form sagt, was hineingehört.')
        raw = {**content, **raw}
        if action == 'form' or (action == 'make' and not raw.keys() - {'kind', 'title', 'file_id'}):
            return _form(raw.get('kind'))
        if action != 'make':
            return _fail('„action“ ist form, make oder read.')
        if permission_ask._background() and not _ASKED.search(user_message or ''):
            return _fail(
                'In einer Automation oder einem Auftrag geht das nur, wenn der Auftrag die Datei ausdrücklich verlangt.'
            )
        if refusal := permission_ask.refused(owner, 'documents'):
            return refusal
        if permission_ask.needs_asking(owner, 'documents'):
            checked = _check_only(owner, session_id, raw, turn)
            summary = f'{KIND_NAMES[checked["kind"]]} „{checked["title"]}“ erstellen'
            return permission_ask.stage(
                owner,
                'documents',
                summary,
                {'session_id': session_id, 'file': raw},
                chat=session_id,
            )
        return make(owner, session_id, raw, turn)
    except SpecError as error:
        return _fail(
            f'{error} Bitte passe die Angaben an (action=form zeigt sie) und rufe make_file erneut auf.',
            foreign=error.foreign,
        )
    except Exception:  # noqa: BLE001 - a broken builder must not end the answer
        log.warning('Datei konnte nicht gebaut werden.', exc_info=True)
        return _fail('Die Datei ließ sich nicht erstellen. Vereinfache die Angaben.')


async def tool(content, owner, session_id, user_message=''):
    return await asyncio.to_thread(execute, content, owner, session_id, user_message)


def allowed_after_click(owner, call):
    """„Ja“ on the question card: build the file now and put its card on the answer that asked (U5 B)."""
    try:
        result = make(owner, call['session_id'], call['file'])
    except SpecError as error:
        return {'error': str(error), 'exit_code': 1}
    attach(owner, call['session_id'], call['entry'], result)
    return result


def attach(owner, session_id, entry_id, result):
    """Put the card on the answer whose question was ``entry_id``: it then stays in the chat like every file card."""
    from myai.base.models import get_session_manager_instance
    from myai.engine.tool_utils import get_upload_handler

    for db, row, metadata, index in _answers(owner, entry_id, lambda event: event.get('confirmation'), session_id):
        events = metadata['tool_events']
        events.insert(
            index + 1,
            {
                'round': events[index].get('round', 1),
                'tool': TOOL,
                'desc': TOOL,
                'command': '',
                'output': result['output'],
                'exit_code': 0,
                'status': 'completed',
                'chat_cards': result['chat_cards'],
                'myai_log': result.get('myai_log'),
            },
        )
        row.meta_data = json.dumps(metadata, ensure_ascii=False)
        db.commit()
        # A chat held in memory reads the new card from the database again.
        manager = get_session_manager_instance()
        if manager is not None:
            manager.sessions.pop(session_id, None)
        handler = get_upload_handler()
        if handler is not None:
            handler.file_referenced(owner, [result['chat_cards']['id']], session_id)
        return True
    return False
