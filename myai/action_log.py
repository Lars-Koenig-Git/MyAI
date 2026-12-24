"""Protokoll: what MyAI changed for its owner, with undo for local changes (A1).

Local changes (to-dos, local calendar, notes, new documents) run
at once, but the chat reports them and the protocol can undo them. Entries
reuse the encrypted `pending_external_actions` rows under their own domains,
so mail and calendar approvals and local changes share one history.

An undo only applies when the item is still exactly as MyAI left it; a later
edit by the person or on another device is never overwritten.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import uuid

from fastapi import APIRouter, HTTPException, Query, Request

import myai.base.database as _database
from myai.base.database import CalendarCal, CalendarEvent, Contact, Document, Note, PendingExternalAction


class _Sessions:
    """The application's session factory, looked up at each use like the tools do."""

    def __call__(self):
        return _database.SessionLocal()

    def begin(self):
        return _database.SessionLocal.begin()


SessionLocal = _Sessions()

TODO = 'local_todo'
CALENDAR = 'local_calendar'
MEMORY = 'local_memory'
DOCUMENT = 'local_document'
SCHEDULE = 'local_schedule'
CONTACT = 'local_contact'
PACKAGE = 'local_package'
# 13c: a tile the project chat added, moved or removed on the project's pinboard (myai.project_board).
BOARD = 'local_board'
# A table view the project chat kept or changed (myai.tables.lauf): „Rückgängig“ puts the view back as it was.
TABLE = 'local_table'
# A call to a connected service that waits for the person's click (myai.app.mcp_chat); it has no undo.
SERVICE = 'service_call'
# A file the chat made (myai.filemaker): „Rückgängig“ takes it out of the folder and its card counts as taken back.
FILE = 'local_file'
DOMAINS = (TODO, CALENDAR, MEMORY, DOCUMENT, SCHEDULE, CONTACT, PACKAGE, BOARD, TABLE, SERVICE, FILE)
PENDING = 'pending'
EXECUTED = 'executed'
UNDONE = 'undone'
CANCELLED = 'cancelled'
# One wording for every protocol entry, local or external.
STATUS_TEXT = {
    PENDING: 'wartet auf deine Freigabe',
    'executing': 'läuft',
    EXECUTED: 'ausgeführt',
    'approved': 'ausgeführt',
    'sent': 'ausgeführt',
    'done': 'ausgeführt',
    'failed': 'fehlgeschlagen',
    'cancelled': 'abgebrochen',
    'unknown': 'unsicher',
    'unknown_expired': 'unsicher',
    UNDONE: 'rückgängig gemacht',
    # After UNDO_DAYS the undo data is gone; the outcome stays readable.
    'expired': 'ausgeführt',
    'expired_undone': 'rückgängig gemacht',
    'expired_cancelled': 'abgebrochen',
    'lapsed': 'verfallen',
    'declined': 'nicht übernommen',
    # U5 B: answers to „Darf ich … künftig direkt …?“
    'allowed': 'erlaubt, künftig ohne Fragen',
    'allowed_once': 'nur dieses Mal erlaubt',
    'refused': 'Nein: nur lesen',
    'expired_allowed': 'erlaubt, künftig ohne Fragen',
    'expired_allowed_once': 'nur dieses Mal erlaubt',
    'expired_refused': 'Nein: nur lesen',
    'expired_failed': 'fehlgeschlagen',
}
# A question „Darf ich … künftig direkt …?“ (U5 B) waits under its area's domain.
ASK = 'ask'
_ASK_WAITING = 'wartet auf deine Erlaubnis'
_EXPIRED = {
    PENDING: 'lapsed',
    EXECUTED: 'expired',
    UNDONE: 'expired_undone',
    CANCELLED: 'expired_cancelled',
    'unknown': 'unknown',
    'allowed': 'expired_allowed',
    'allowed_once': 'expired_allowed_once',
    'refused': 'expired_refused',
    'failed': 'expired_failed',
}
_LIST_LIMIT = 100
# Mail rules and per-mail workflow results share the table but are not actions.
# U6: keys sent to or taken over from a paired device (names only, never the key),
# and model setup changes a paired device made here.
DEVICE_KEY = 'device_key'
DEVICE_SETUP = 'device_setup'
# P1: what a personality may do (myai.persona_rights) was changed here; a note without undo.
PERSONA_RIGHTS = 'persona_rights'
_LISTED = (
    *DOMAINS,
    'calendar',
    'calendar_write',
    'mail_action',
    'workspace_action',
    'managed_mail_send',
    DEVICE_KEY,
    DEVICE_SETUP,
    PERSONA_RIGHTS,
)
# How long undo data (and the text of a deleted memory) stays; a waiting
# request lapses after the same time.
UNDO_DAYS = 7
_GENERIC = {
    'add': 'Gemerkt',
    'edit': 'Erinnerung geändert',
    'delete': 'Erinnerung gelöscht',
    ASK: 'Erinnerung speichern (gefragt)',
}
# B2: how often an owner cleared all memories; an undo claimed before a clear must not bring text back.
memory_cleared = {}

# Sprachmodus E1: a clear spoken „Ja“ right after MyAI read the card
# aloud may create or change, never delete; mail goes through its own card and
# never through these routes. The spoken answer uses the same routes as the
# button and only works on a request made shortly before.
VOICE = 'voice'
VOICE_MINUTES = 10
ONLY_BUTTON = 'Das geht nur per Knopf auf der Karte.'
# Positive list (review 3.12.): what a spoken „Ja“ may run, per area and staged action.
# A change needs its old and new wording on the card, read aloud (details old/new).
_SPOKEN_CREATE = {'todos': {'add', 'create', 'new', 'save', 'remind'}, 'calendar': {'create', 'create_event'}}
_SPOKEN_CHANGE = {'todos': {'update'}, 'calendar': {'update', 'update_event'}}


def _spoken_call(payload):
    """'create', 'change' or None for a staged question (U5 B); anything unreadable is None."""
    area = payload.get('area')
    call = payload.get('call') if isinstance(payload.get('call'), dict) else {}
    if area == 'documents':
        return 'create'
    if area == 'todos':
        contents = [call.get('content')]
    elif area == 'calendar':
        contents = call.get('contents') if isinstance(call.get('contents'), list) else []
    else:
        return None
    kinds = set()
    for content in contents:
        try:
            args = json.loads(content)
        except (TypeError, ValueError):
            return None
        if not isinstance(args, dict):
            return None
        action = str(args.get('action') or ('create_event' if area == 'calendar' else '')).replace('-', '_')
        action = action.strip().lower()
        if action in _SPOKEN_CREATE[area]:
            kinds.add('create')
        elif action in _SPOKEN_CHANGE[area]:
            kinds.add('change')
        else:
            return None
    if not kinds:
        return None
    return 'change' if 'change' in kinds else 'create'


def _old_and_new(details):
    return (
        isinstance(details, dict)
        and isinstance(details.get('old'), str)
        and isinstance(details.get('new'), str)
        and details['old'].strip()
        and details['new'].strip()
        and details['old'].strip() != details['new'].strip()
    )


def spoken_allowed(row, payload):
    """True only for a waiting local create, or a change with old and new wording, of the last minutes (E1)."""
    if row.domain not in DOMAINS or row.status != PENDING or not isinstance(payload, dict):
        return False
    if row.created_at is None or _now() - row.created_at > timedelta(minutes=VOICE_MINUTES):
        return False
    if row.action == ASK:
        kind = _spoken_call(payload)
        return kind == 'create' or (kind == 'change' and bool(_old_and_new(payload.get('details'))))
    # Lead, 3.12.: a new automation runs again and again – only by button, never by a spoken „Ja“.
    if row.domain == MEMORY and row.action == 'edit':
        before, after = payload.get('before') or {}, payload.get('after') or {}
        return bool(_old_and_new({'old': before.get('text'), 'new': after.get('text')}))
    return False


def require_spoken(owner, entry_id, *, ask):
    """Refuse a spoken answer the card does not offer; the click stays possible."""
    kind = PendingExternalAction.action == ASK if ask else PendingExternalAction.action != ASK
    with SessionLocal() as db:
        row = (
            db.query(PendingExternalAction)
            .filter(
                PendingExternalAction.id == entry_id,
                PendingExternalAction.owner == (owner or ''),
                PendingExternalAction.domain.in_(DOMAINS),
                kind,
            )
            .one_or_none()
        )
        if row is None:
            raise HTTPException(404, 'Eintrag nicht gefunden.')
        try:
            payload = json.loads(row.payload or '{}')
        except (TypeError, ValueError):
            payload = None
        if row.status != PENDING:
            raise HTTPException(409, 'Darüber ist bereits entschieden.')
        if not spoken_allowed(row, payload):
            raise HTTPException(403, ONLY_BUTTON)


def _mark_spoken(entry_id):
    """The protocol notes „per Sprache bestätigt“ (or abgelehnt) for this entry."""
    with SessionLocal.begin() as db:
        row = db.query(PendingExternalAction).filter_by(id=entry_id).one()
        try:
            payload = json.loads(row.payload or '{}')
        except (TypeError, ValueError):
            payload = {}
        payload['by_voice'] = True
        row.payload = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _value(value):
    return value.isoformat() if isinstance(value, datetime) else value


def snapshot(row):
    return {column.name: _value(getattr(row, column.name)) for column in type(row).__table__.columns}


note_snapshot = snapshot


def _content(snapshot):
    """What counts as a later edit; the change time moves with every save, also an undo."""
    return None if snapshot is None else {key: value for key, value in snapshot.items() if key != 'updated_at'}


def _restore(model, values):
    restored = {}
    for column in model.__table__.columns:
        value = values.get(column.name)
        if value is not None and column.type.python_type is datetime:
            value = datetime.fromisoformat(value)
        restored[column.name] = value
    return model(**restored)


def _owned_event(db, owner, uid):
    """A local calendar event of this owner; the chat tool touches only those."""
    if not isinstance(uid, str) or not uid:
        return None
    return (
        db.query(CalendarEvent)
        .join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
        .filter(CalendarEvent.uid == uid, CalendarCal.owner == owner, CalendarCal.source == 'local')
        .one_or_none()
    )


def find_note(db, owner, prefix):
    """The task a to-do tool call addresses, resolved with the tool's own task filter."""
    from sqlalchemy import or_

    from myai.legacy_notes import ALIAS
    from myai.engine.tools.notes import TASK_LANES

    if not isinstance(prefix, str) or not prefix:
        return None
    matches = (
        db.query(Note)
        .filter(
            Note.owner == owner,
            or_(Note.note_type.is_(None), Note.note_type != ALIAS),
            or_(
                Note.note_type.in_(('todo', 'checklist', 'goal')),
                Note.board_status.in_(TASK_LANES),
                Note.due_date != '',
                ~Note.items.in_(('', '[]', 'null')),
            ),
            Note.id.startswith(prefix, autoescape=True),
        )
        .limit(2)
        .all()
    )
    return matches[0] if len(matches) == 1 else None


def _store(owner, session_id, domain, action, payload, status):
    if domain not in DOMAINS:
        raise ValueError('Unbekannter Protokollbereich')
    entry_id = uuid.uuid4().hex
    row = PendingExternalAction(
        id=entry_id,
        owner=owner or '',
        # No chat link: device sync keeps chats with linked actions local, and
        # the protocol is per device anyway.
        session_id=None,
        domain=domain,
        action=action,
        payload=json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
        status=status,
        decided_at=_now() if status == EXECUTED else None,
    )
    with SessionLocal.begin() as db:
        db.add(row)
    expire(owner or '')
    return entry_id


_NOT_LOGGED = 'Erledigt, aber nicht im Protokoll vermerkt; Rückgängig ist dafür nicht möglich.'


def logged(owner, domain, action, summary, **values):
    """Record a change that already happened; (entry id, chat line).

    A failing protocol write must not turn a done change into an error turn.
    """
    import logging

    try:
        entry = record(owner, None, domain, action, summary, **values)
    except Exception:
        logging.getLogger(__name__).warning('Protokolleintrag fehlgeschlagen (%s)', domain, exc_info=True)
        return None, _NOT_LOGGED
    return (
        entry,
        f'Im Protokoll: {summary}. Rückgängig direkt an der Karte im Chat oder unter Einstellungen → Protokoll.',
    )


def persona_rights_changed(owner, summary):
    """P1: one protocol line for a changed right of a personality (no undo; the settings change it back)."""
    with SessionLocal.begin() as db:
        db.add(
            PendingExternalAction(
                id=uuid.uuid4().hex,
                owner=owner or '',
                session_id=None,
                domain=PERSONA_RIGHTS,
                action='change',
                payload=json.dumps({'summary': summary}, ensure_ascii=False, separators=(',', ':')),
                status='done',
                decided_at=_now(),
            )
        )


def chat_log(entry, summary, item_id):
    """What the chat card needs for its „Rückgängig“ (U5 B)."""
    return {'id': entry, 'summary': summary, 'item': item_id} if entry else None


def record(owner, session_id, domain, action, summary, *, before=None, after=None, item_id=None, project_id=None):
    """Store one executed local change; returns the entry id.

    project_id: the project a deleted appointment was filed in, so „Rückgängig“ files it there again.
    """
    payload = {'summary': summary, 'item_id': item_id, 'before': before, 'after': after}
    if project_id:
        payload['project_id'] = project_id
    return _store(owner, session_id, domain, action, payload, EXECUTED)


def stage(owner, session_id, domain, action, summary, *, before=None, after=None, item_id=None, work_id=None):
    """Prepare a change that waits for the person's click; returns the entry id.

    ``work_id``: the job that prepared it; once that job is stopped, the card saves nothing any more.
    """
    payload = {'summary': summary, 'item_id': item_id, 'before': before, 'after': after}
    if work_id:
        payload['work_id'] = work_id
    return _store(owner, session_id, domain, action, payload, PENDING)


def _summary(row, payload):
    if row.domain in DOMAINS or row.domain in (DEVICE_KEY, DEVICE_SETUP, PERSONA_RIGHTS):
        return str(payload.get('summary') or '')
    snapshot = payload.get('snapshot') if isinstance(payload.get('snapshot'), dict) else {}
    if row.domain == 'managed_mail_send':
        to = [str(item) for item in snapshot.get('to') or [] if item]
        more = f' und {len(to) - 1} weitere' if len(to) > 1 else ''
        subject = _short(snapshot.get('subject') or 'ohne Betreff')
        return f'Mail an {to[0] if to else "?"}{more}: „{subject}“' if to else f'Mail: „{subject}“'
    if row.domain == 'calendar_write':
        event = snapshot.get('event') if isinstance(snapshot.get('event'), dict) else {}
        title = _short(event.get('summary') or 'Termin')
        return f'Termin „{title}“ im verbundenen Kalender'
    return {
        'calendar': 'Kalendertermin',
        'mail_action': 'Mail-Aktion',
        'workspace_action': 'Arbeitsbereich',
    }.get(row.domain, row.domain)


def _details(row, payload):
    """The whole old and new memory or contact, or a plan's request, only while the person still decides."""
    if row.action == ASK:
        details = payload.get('details') if row.status == PENDING else None
        return {'details': details} if isinstance(details, dict) else {}
    if row.domain == SCHEDULE and row.status == PENDING:
        after = payload.get('after') or {}
        request = after.get('request') or f'Prüft, ob von {after.get("sender")} eine Antwort kam.'
        return {'details': {'old': str(request)}}
    if row.domain == CONTACT and row.status == PENDING:
        from myai.contact_tool import wording

        before, after = payload.get('before'), payload.get('after') or {}
        return {'details': {'old': wording(before), 'new': wording(after)} if before else {'old': wording(after)}}
    if row.domain == SERVICE and row.status == PENDING:
        from myai.app.mcp_rules import card_fields, name_words

        return {
            'details': {
                'service_tool': ' '.join(name_words(payload.get('tool') or '')),
                'fields': card_fields(payload.get('arguments') or {}),
            }
        }
    if row.domain != MEMORY or row.status != PENDING:
        return {}
    before, after = payload.get('before') or {}, payload.get('after') or {}
    details = {'old': str(before.get('text') or '')}
    if after:
        details['new'] = str(after.get('text') or '')
    return {'details': details}


def _item(row):
    try:
        payload = json.loads(row.payload or '{}')
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    ask = row.domain in DOMAINS and row.action == ASK
    item = {
        'id': row.id,
        'area': row.domain,
        'action': row.action,
        'summary': _summary(row, payload),
        'status': _ASK_WAITING if ask and row.status == PENDING else STATUS_TEXT.get(row.status, row.status),
        'at': _value(row.decided_at or row.created_at),
        # „Was hast du heute gemacht?“ keeps an entry in its day after a later undo.
        'created': _value(row.created_at),
        'can_undo': row.domain in DOMAINS and row.domain != SERVICE and row.status == EXECUTED and not ask,
        'can_confirm': row.domain in DOMAINS and row.status == PENDING and not ask,
        **_details(row, payload),
    }
    if row.status == PENDING and row.domain in DOMAINS:
        item['voice'] = spoken_allowed(row, payload)
    if payload.get('by_voice') is True:
        item['by_voice'] = True
    if ask:
        item['question'] = str(payload.get('question') or '')
        item['can_answer'] = row.status == PENDING
        item['background'] = payload.get('background') is True and row.status == PENDING
        for key in ('results', 'cards'):
            if isinstance(payload.get(key), list):
                item[key] = payload[key]
        if payload.get('error'):
            item['error'] = str(payload['error'])
    return item


def entries(owner, *, limit=50):
    """Newest first: local changes and prepared or sent external actions.

    Requests still waiting for the person follow even when older than the
    newest `limit`, so the protocol can always decide them.
    """
    limit = max(1, min(int(limit), _LIST_LIMIT))
    expire(owner)
    with SessionLocal() as db:
        listed = db.query(PendingExternalAction).filter(
            PendingExternalAction.owner == (owner or ''), PendingExternalAction.domain.in_(_LISTED)
        )
        newest = PendingExternalAction.created_at.desc(), PendingExternalAction.id.desc()
        rows = listed.order_by(*newest).limit(limit).all()
        shown = {row.id for row in rows}
        waiting = listed.filter(
            PendingExternalAction.domain.in_(DOMAINS), PendingExternalAction.status == PENDING
        ).order_by(*newest)
        rows += [row for row in waiting.all() if row.id not in shown]
        return [_item(row) for row in rows]


def entry(owner, entry_id):
    """One entry of the signed-in person by id, whatever its age; None if not theirs."""
    expire(owner)
    with SessionLocal() as db:
        row = (
            db.query(PendingExternalAction)
            .filter(
                PendingExternalAction.id == entry_id,
                PendingExternalAction.owner == (owner or ''),
                PendingExternalAction.domain.in_(_LISTED),
            )
            .first()
        )
        return _item(row) if row is not None else None


def states(owner, ids):
    """Entries of the person by id, each with its plain ``state``."""
    ids = list(ids)
    if not ids:
        return {}
    expire(owner)
    with SessionLocal() as db:
        rows = db.query(PendingExternalAction).filter(
            PendingExternalAction.id.in_(ids),
            PendingExternalAction.owner == (owner or ''),
            PendingExternalAction.domain.in_(_LISTED),
        )
        return {row.id: {**_item(row), 'state': row.status} for row in rows}


def _claim(owner, entry_id, required, message, *, ask=False):
    """Atomically move a local entry from `required` to 'executing'; returns its domain and payload.

    The conditional UPDATE is the lock: of two clicks at once (chat card and
    protocol, two tabs) exactly one wins, also on SQLite. A question (U5 B) is
    only answered, never confirmed, cancelled or undone, and the other way round.
    """
    kind = PendingExternalAction.action == ASK if ask else PendingExternalAction.action != ASK
    with SessionLocal.begin() as db:
        claimed = (
            db.query(PendingExternalAction)
            .filter(
                PendingExternalAction.id == entry_id,
                PendingExternalAction.owner == (owner or ''),
                PendingExternalAction.domain.in_(DOMAINS),
                kind,
                PendingExternalAction.status == required,
            )
            .update({PendingExternalAction.status: 'executing'}, synchronize_session=False)
        )
        row = (
            db.query(PendingExternalAction)
            .filter(
                PendingExternalAction.id == entry_id,
                PendingExternalAction.owner == (owner or ''),
                PendingExternalAction.domain.in_(DOMAINS),
                kind,
            )
            .one_or_none()
        )
        if row is None:
            raise HTTPException(404, 'Eintrag nicht gefunden.')
        if claimed != 1:
            if required == EXECUTED and row.status not in (UNDONE, 'expired_undone'):
                raise HTTPException(409, 'Das lässt sich nicht mehr rückgängig machen.')
            raise HTTPException(409, message)
        return row.domain, json.loads(row.payload)


def _finish(entry_id, status, payload=None, *, decided=True):
    with SessionLocal.begin() as db:
        row = db.query(PendingExternalAction).filter_by(id=entry_id).one()
        row.status = status
        if decided:
            row.decided_at = _now()
        if payload is not None:
            row.payload = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def _package_id(payload):
    if not isinstance(payload, dict):
        return None
    for key in ('after', 'before'):
        part = payload.get(key)
        if isinstance(part, dict) and isinstance(part.get('package_id'), str):
            return part['package_id']
    return None


def _stripped_package_payload(payload):
    kept = {'summary': (payload.get('summary') if isinstance(payload, dict) else None) or 'Aktion einer Erweiterung'}
    if isinstance(payload, dict) and payload.get('by_voice') is True:
        kept['by_voice'] = True
    return kept


def _decide(owner, entry_id, required, final, message, change=None, *, packages=None):
    generation = memory_cleared.get(owner, 0)
    domain, payload = _claim(owner, entry_id, required, message)
    cleared = lambda: domain == MEMORY and memory_cleared.get(owner, 0) != generation  # noqa: E731
    package_id = _package_id(payload) if domain == PACKAGE else None
    recorded_erased = None
    if domain == PACKAGE and isinstance(payload, dict):
        part = payload.get('after') or payload.get('before') or {}
        if isinstance(part, dict) and 'erased' in part:
            recorded_erased = part['erased']
    package_erased = (
        packages.extensions.erased_count(owner, package_id) if packages is not None and package_id is not None else None
    )
    erased = lambda: (  # noqa: E731
        domain == PACKAGE
        and packages is not None
        and package_id is not None
        and (
            packages.extensions.erased_count(owner, package_id) != package_erased
            or (recorded_erased is not None and package_erased != recorded_erased)
        )
    )
    try:
        if change is not None:
            expected, wanted = change(payload)
            if domain == MEMORY:
                _replace_memory(owner, expected, wanted, generation=generation)
            elif domain == PACKAGE:
                _replace_package(owner, expected, wanted, packages)
            elif domain == BOARD:
                from myai.project_board import undo_logged

                undo_logged(owner, packages, expected, wanted)
            elif domain == TABLE:
                _replace_table(owner, expected, wanted, packages)
            else:
                with SessionLocal.begin() as db:
                    _replace(db, owner, domain, payload, expected, wanted)
    except BaseException:
        if cleared():
            # The memories were cleared meanwhile: keep no copy of the text.
            _finish(entry_id, _EXPIRED.get(required, 'expired'), {'summary': _CLEARED})
        elif erased():
            _finish(entry_id, _EXPIRED.get(required, 'expired'), _stripped_package_payload(payload))
        else:
            # Nothing changed: the entry keeps its state and its time.
            _finish(entry_id, required, decided=False)
        raise
    if cleared():
        _finish(entry_id, _EXPIRED.get(final, 'expired'), {'summary': _CLEARED})
    elif erased():
        _finish(entry_id, _EXPIRED.get(final, 'expired'), _stripped_package_payload(payload))
    else:
        _finish(entry_id, final)
        if domain == MEMORY and change is not None:
            from myai import about_me

            if wanted is None:
                about_me.memory_gone(owner, expected['text'])
            elif expected is None:
                about_me.memory_back(owner, wanted['text'])
    return {
        'status': STATUS_TEXT[final],
        **({'package_changed': True} if domain == PACKAGE else {}),
        **({'board_changed': True} if domain in (BOARD, TABLE) else {}),
    }


_CLEARED = 'Erinnerung (alle gelöscht)'


def _replace_row(db, model, current, expected, wanted):
    if _content(snapshot(current) if current is not None else None) != _content(expected):
        raise HTTPException(409, _CHANGED)
    if current is None:
        restored = _restore(model, wanted)
        restored.updated_at = _now()
        db.add(restored)
    elif wanted is None:
        db.delete(current)
    else:
        # Set the old values on the row, so its change time moves on and
        # device sync sees the undo as a new edit.
        old = _restore(model, wanted)
        for column in model.__table__.columns:
            if column.name not in ('id', 'uid', 'owner', 'created_at', 'updated_at'):
                setattr(current, column.name, getattr(old, column.name))


def _replace_event(db, owner, uid, expected, wanted, project_id=None):
    current = _owned_event(db, owner, uid)
    if current is None and wanted is not None:
        calendar = db.query(CalendarCal).filter_by(id=wanted.get('calendar_id'), owner=owner, source='local').first()
        if calendar is None:
            raise HTTPException(409, 'Der Kalender dieses Termins existiert nicht mehr.')
    _replace_row(db, CalendarEvent, current, expected, wanted)
    if current is None and wanted is not None and project_id:
        from myai.project_overview import refile_event

        # The deletion took the filing in its project along; the appointment comes back with it.
        db.flush()
        refile_event(db, owner, uid, project_id)


def _memory_manager():
    from myai.engine.ai_interaction import _memory_manager as manager

    if manager is None:
        raise HTTPException(503, 'Deine Erinnerungen sind gerade nicht verfügbar.')
    return manager


def _replace_memory(owner, expected, wanted, *, generation=None):
    """Swap one owner memory from `expected` to `wanted` (None means absent).

    Entries are matched as a whole: IDs can repeat across owners and personas.
    The memory lock keeps other writers (settings, proposals, device sync) out.
    """
    manager = _memory_manager()
    for value in (expected, wanted):
        if value is not None and value.get('owner') != owner:
            raise HTTPException(404, 'Eintrag nicht gefunden.')
    with manager.transaction:
        if generation is not None and memory_cleared.get(owner, 0) != generation:
            raise HTTPException(409, 'Deine Erinnerungen wurden inzwischen gelöscht.')
        memories = manager.load_all()
        if expected is None:
            same = ('id', 'owner', 'character')
            if any(all(entry.get(key) == wanted.get(key) for key in same) for entry in memories):
                raise HTTPException(409, _CHANGED)
            memories.append(wanted)
        else:
            index = next((i for i, entry in enumerate(memories) if entry == expected), None)
            if index is None:
                raise HTTPException(409, _CHANGED)
            if wanted is None:
                memories = manager.without_entry(memories, memories[index])
            else:
                memories[index] = wanted
        manager.save(memories)


_CHANGED = 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.'


def _remove_document(db, owner, document_id, revision):
    from myai.api.document_helpers import document_revision

    doc = db.query(Document).filter_by(id=document_id, owner=owner).one_or_none()
    if doc is None or not doc.is_active or document_revision(doc) != revision:
        raise HTTPException(409, _CHANGED)
    # Soft, like removing it from the library: it lies in the Papierkorb for 30 days.
    doc.is_active = False
    doc.updated_at = max(_now(), doc.updated_at or _now())
    from myai.trash import DOCUMENT, mark

    mark(db, owner, DOCUMENT, document_id)
    try:
        from myai.engine.agent_tools.document_tools import clear_active_document

        clear_active_document(document_id)
    except Exception:
        pass


def _withdraw_file(db, owner, upload):
    """The file leaves the person's MyAI-Ordner; its bytes stay with the chat that names them. A file a project took
    over stays where it is."""
    from myai.base.database import Project, ProjectSource
    from myai.library import store

    kept = (
        db.query(ProjectSource.id)
        .join(Project, Project.id == ProjectSource.project_id)
        .filter(Project.owner == owner, ProjectSource.reference == upload)
        .first()
    )
    if kept is None:
        store.withdraw(store.UPLOAD, upload)


def _replace_table(owner, expected, wanted, packages):
    from myai.tables import lauf
    from myai.tables.use import UseError

    if not isinstance(expected, dict) or not isinstance(wanted, dict) or type(expected.get('project_id')) is not str:
        raise HTTPException(409, _CHANGED)
    listings = packages.extensions.listings(owner) if packages is not None else ()
    try:
        lauf.restore_view(owner, expected['project_id'], expected.get('view'), wanted.get('view'), listings)
    except UseError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _replace_package(owner, expected, wanted, packages):
    from myai.app.packages.extensions import ExtensionError

    if packages is None:
        raise HTTPException(503, 'Erweiterungen sind gerade nicht verfügbar.')
    if (
        not isinstance(expected, dict)
        or not isinstance(wanted, dict)
        or not isinstance(expected.get('values'), dict)
        or not isinstance(wanted.get('values'), dict)
    ):
        raise HTTPException(409, _CHANGED)
    try:
        if 'view' in expected or 'view' in wanted:
            # A view kept or changed in the chat (14c): back to the version before, while it still shows this one.
            packages.extensions.restore_view(
                owner,
                expected['package_id'],
                expected['project_id'],
                expected['version'],
                expected.get('view'),
                wanted.get('view'),
            )
        if expected['values'] or wanted['values']:
            packages.extensions.restore_keys(
                owner,
                expected['package_id'],
                expected['project_id'],
                expected['version'],
                expected['values'],
                wanted['values'],
                erased=expected.get('erased'),
            )
    except ExtensionError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _replace(db, owner, domain, payload, expected, wanted):
    if domain == FILE:
        if wanted is not None:
            raise HTTPException(409, 'Eine zurückgenommene Datei baust du im Chat neu.')
        _withdraw_file(db, owner, payload.get('item_id'))
    elif domain == DOCUMENT:
        if wanted is not None:
            raise HTTPException(409, 'Ein entferntes Dokument stellst du in der Dokumentbibliothek wieder her.')
        _remove_document(db, owner, payload.get('item_id'), (expected or {}).get('revision'))
    elif domain == SCHEDULE:
        from myai.schedules import replace as replace_schedule

        replace_schedule(db, owner, payload.get('item_id'), expected, wanted)
    elif domain == TODO:
        current = db.query(Note).filter_by(id=payload.get('item_id'), owner=owner).one_or_none()
        _replace_row(db, Note, current, expected, wanted)
    elif domain == CONTACT:
        current = db.query(Contact).filter_by(id=payload.get('item_id'), owner=owner).one_or_none()
        if current is None and wanted is not None:
            from myai.contact_tool import refuse_double

            refuse_double(db, owner, wanted.get('name'))
        _replace_row(db, Contact, current, expected, wanted)
    else:
        _replace_event(db, owner, payload.get('item_id'), expected, wanted, payload.get('project_id'))


def _domain(owner, entry_id):
    with SessionLocal() as db:
        row = db.query(PendingExternalAction.domain).filter_by(id=entry_id, owner=owner or '').first()
        return row[0] if row else None


def undo(owner, entry_id, *, packages=None):
    """Reverse one local change if the item is still as MyAI left it."""
    domain = _domain(owner, entry_id)
    if domain == SERVICE:
        raise HTTPException(409, 'Das lässt sich nicht rückgängig machen.')
    result = _decide(
        owner,
        entry_id,
        EXECUTED,
        UNDONE,
        'Dieser Eintrag ist bereits rückgängig gemacht.',
        lambda payload: (payload.get('after'), payload.get('before')),
        packages=packages,
    )
    if domain == FILE:
        from myai.filemaker.tool import mark_undone

        mark_undone(owner, entry_id)
    return result


def confirm(owner, entry_id, via=None):
    """Carry out a prepared change after the person's click (or clear spoken „Ja“, E1)."""
    if via == VOICE:
        require_spoken(owner, entry_id, ask=False)
    from myai.permission_ask import _refuse_stopped

    _refuse_stopped(owner, entry_id)
    if _domain(owner, entry_id) == SERVICE:
        from myai.app.mcp_chat import confirm as run_service_call

        return run_service_call(owner, entry_id)
    result = _decide(
        owner,
        entry_id,
        PENDING,
        EXECUTED,
        'Darüber ist bereits entschieden.',
        lambda payload: (payload.get('before'), payload.get('after')),
    )
    if via == VOICE:
        _mark_spoken(entry_id)
    return result


def cancel(owner, entry_id, via=None):
    if via == VOICE:
        require_spoken(owner, entry_id, ask=False)
    result = _decide(owner, entry_id, PENDING, CANCELLED, 'Darüber ist bereits entschieden.')
    if via == VOICE:
        _mark_spoken(entry_id)
    return result


_MEMORY_TEXT = {
    'add': 'Gemerkt: „{}“',
    'edit': 'Erinnerung ändern in „{}“',
    'delete': 'Erinnerung „{}“ löschen',
}


def _short(text):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= 120 else text[:119] + '…'


def document_created(owner, document_id, title, revision):
    """Log a document the chat created on request; returns (card log or None, line for the chat)."""
    summary = f'Dokument „{_short(title)}“ angelegt'
    entry, line = logged(owner, DOCUMENT, 'create', summary, after={'revision': revision}, item_id=document_id)
    return chat_log(entry, summary, document_id), line


def memory_added(owner, session_id, entry):
    """Log a saved memory; returns (card log or None, line for the chat)."""
    summary = _MEMORY_TEXT['add'].format(_short(entry.get('text')))
    logged_entry, line = logged(owner, MEMORY, 'add', summary, after=entry, item_id=entry.get('id'))
    return chat_log(logged_entry, summary, entry.get('id')), line


def memory_change_request(owner, session_id, action, target, new_text=None):
    """Prepare deleting or editing a memory the model picked; nothing changes yet.

    The card shows the whole old and new text, so nothing slipped in by read
    content can hide behind a shortened line.
    """
    after = None
    if action == 'edit':
        import time

        after = {**target, 'text': new_text, 'timestamp': int(time.time())}
    summary = _MEMORY_TEXT[action].format(_short(new_text if action == 'edit' else target.get('text')))
    entry = stage(owner, session_id, MEMORY, action, summary, before=target, after=after, item_id=target.get('id'))
    question = 'Diese Erinnerung löschen?' if action == 'delete' else 'Diese Erinnerung ändern?'
    # The memory text stays out of the chat history: the card loads it from
    # the protocol while the request waits, so expiry also removes it there.
    return {
        'action': action,
        'memory_id': target.get('id'),
        'results': 'Noch nichts geändert. Die Karte im Chat zeigt den Wortlaut und wartet auf den Klick.',
        'confirmation': {'id': entry, 'summary': question, 'label': 'Löschen' if action == 'delete' else 'Ändern'},
    }


_TODO_ACTIONS = {
    'add': 'add',
    'create': 'add',
    'new': 'add',
    'save': 'add',
    'remind': 'add',
    'update': 'update',
    'delete': 'delete',
    'remove': 'delete',
    'toggle_item': 'toggle_item',
    'remove_item': 'toggle_item',
}
_TODO_TEXT = {
    'add': 'Aufgabe „{}“ angelegt',
    'update': 'Aufgabe „{}“ geändert',
    'delete': 'Aufgabe „{}“ gelöscht',
    'toggle_item': 'Punkt in „{}“ abgehakt oder geöffnet',
}


async def todo_tool(content, owner, session_id):
    """Run the chat's to-do tool and log every change it makes."""
    from myai.engine.tools._common import _parse_tool_args
    from myai.engine.tools.notes import do_manage_notes

    try:
        args = _parse_tool_args(content)
    except ValueError:
        args = {}
    action = _TODO_ACTIONS.get(str(args.get('action') or '').replace('-', '_').strip().lower())
    before = None
    if action in ('update', 'delete', 'toggle_item'):
        with SessionLocal() as db:
            note = find_note(db, owner, args.get('id'))
            before = note_snapshot(note) if note is not None else None
    if action is not None:
        from myai.permission_ask import needs_asking, refused, stage_todo

        # U5 B: the first change of this kind waits for „Darf ich …?“; „nur lesen“ changes nothing.
        staged = stage_todo(owner, session_id, action, args, before) if needs_asking(owner, 'todos') else None
        if staged is None:  # never runs unasked: stage_todo fails closed
            staged = refused(owner, 'todos')
        if staged is not None:
            return staged
    project_id = None
    if action == 'add':
        from myai.project_items import chat_project

        # A to-do written in a project chat is filed in that project.
        with SessionLocal() as db:
            project_id = chat_project(db, owner, session_id)
    result = await do_manage_notes(content, owner=owner, tasks_only=True, project_id=project_id)
    if action is None or not isinstance(result, dict) or result.get('exit_code') != 0:
        return result
    item_id = result.get('note_id') if action == 'add' else (before or {}).get('id')
    if not item_id:
        return result
    with SessionLocal() as db:
        note = db.query(Note).filter_by(id=item_id, owner=owner).one_or_none()
        after = note_snapshot(note) if note is not None and action != 'delete' else None
    title = ((after or before or {}).get('title') or 'ohne Titel')[:120]
    summary = _TODO_TEXT[action].format(title)
    entry, line = logged(owner, TODO, action, summary, before=before, after=after, item_id=item_id)
    if entry:
        result['myai_log'] = chat_log(entry, summary, item_id)
    result['response'] = f"{result.get('response', '')}\n{line}"
    return result


_CALENDAR_ACTIONS = {
    'create': 'create_event',
    'create_event': 'create_event',
    'update': 'update_event',
    'update_event': 'update_event',
    'delete': 'delete_event',
    'delete_event': 'delete_event',
}
_CALENDAR_TEXT = {
    'create_event': 'Termin „{}“ angelegt',
    'update_event': 'Termin „{}“ geändert',
    'delete_event': 'Termin „{}“ gelöscht',
}


async def calendar_tool(content, owner, execution, session_id=None):
    """Await the chat's local calendar tool call and log every change it made.

    `execution` is the not yet started tool call (desc, result); the snapshot
    before it is taken first.
    """
    from myai.api.calendar_routes import _resolve_base_uid
    from myai.engine.tools._common import _parse_tool_args

    try:
        return await _calendar_logged(content, owner, execution, _parse_tool_args, _resolve_base_uid, session_id)
    finally:
        execution.close()  # no-op once awaited; never leaves the tool call dangling


async def _calendar_logged(content, owner, execution, _parse_tool_args, _resolve_base_uid, session_id=None):
    try:
        args = _parse_tool_args(content)
    except ValueError:
        args = {}
    action = _CALENDAR_ACTIONS.get(str(args.get('action') or '').replace('-', '_').strip().lower())
    uid = before = known = project = None
    with SessionLocal() as db:
        if action == 'create_event':
            known = {
                row.uid
                for row in db.query(CalendarEvent.uid)
                .join(CalendarCal, CalendarCal.id == CalendarEvent.calendar_id)
                .filter(CalendarCal.owner == owner)
            }
        elif action is not None:
            try:
                uid = _resolve_base_uid(str(args.get('uid') or ''))
            except ValueError:
                uid = None
            event = _owned_event(db, owner, uid)
            before = snapshot(event) if event is not None else None
            if event is not None and action == 'delete_event':
                from myai.project_overview import filed_project

                project = filed_project(db, owner, uid)
    from myai.calendar_chat_preview import ONE_AT_A_TIME, batch_names_connected, connected_target
    from myai.permission_ask import needs_asking, refused, stage_calendar
    from myai.engine.tools.calendar import local_calendar_only

    # U5 B: the first local change waits for „Darf ich …?“, „nur lesen“ changes nothing;
    # a connected calendar keeps its own preview.
    batch = isinstance(args.get('events'), list) and not args.get('action')
    if batch and any(
        not isinstance(event, dict)
        or str(event.get('action') or 'create_event').replace('-', '_').strip().lower()
        not in ('create', 'create_event')
        for event in args['events']
    ):
        # Several events at once only to add them; changes and deletions go one by one, each logged.
        execution.close()
        return 'manage_calendar', {
            'error': 'Mehrere Termine auf einmal nur zum Eintragen. Ändern oder löschen bitte einzeln mit uid.',
            'exit_code': 1,
        }
    if batch and local_calendar_only.get() and batch_names_connected(owner, args):
        execution.close()
        return 'manage_calendar', {'error': ONE_AT_A_TIME, 'exit_code': 1}
    change = action is not None or batch
    if change:
        # Only a new entry has that preview; whatever else names such a calendar is asked like any change.
        connected = action == 'create_event' and local_calendar_only.get() and connected_target(owner, args) is not None
        from myai.agent_work_context import from_chat_job

        if connected and from_chat_job():
            execution.close()
            return 'manage_calendar', {
                'error': 'Ein Auftrag trägt nur in den Kalender von MyAI ein: Lass calendar weg. Nichts geändert.',
                'exit_code': 1,
            }
        asks = needs_asking(owner, 'calendar') and not connected
        staged = stage_calendar(owner, args, action, before, session_id) if asks else None
        if staged is None:
            staged = refused(owner, 'calendar')
        if staged is not None:
            execution.close()
            return 'manage_calendar', staged
    desc, result = await execution
    if action is None or not isinstance(result, dict) or result.get('exit_code') != 0:
        return desc, result
    if action == 'create_event':
        uid = result.get('uid')
        if not uid or uid in known:
            return desc, result  # an identical event already existed; nothing changed
        try:
            from myai.project_overview import file_chat_event

            # AF3: an appointment entered in a project chat is filed in that project.
            file_chat_event(owner, session_id, uid)
        except Exception:  # noqa: BLE001 - the appointment exists; its protocol entry and undo must not be lost
            import logging

            logging.getLogger(__name__).warning('Der Termin wurde keinem Projekt zugeordnet.', exc_info=True)
    elif before is None:
        return desc, result
    with SessionLocal() as db:
        event = _owned_event(db, owner, uid)
        after = snapshot(event) if event is not None else None
    if after == before:
        return desc, result
    title = _short((after or before or {}).get('summary') or 'ohne Titel')
    summary = _CALENDAR_TEXT[action].format(title)
    entry, line = logged(
        owner,
        CALENDAR,
        action,
        summary,
        before=before,
        after=after,
        item_id=uid,
        project_id=project if after is None else None,
    )
    if entry:
        result['myai_log'] = chat_log(entry, summary, uid)
    result['response'] = f"{result.get('response', '')}\n{line}"
    return desc, result


def _matches_package(row, payload, package_id):
    if row.domain != PACKAGE:
        return False
    if isinstance(row.action, str) and row.action.startswith(package_id + ':'):
        return True
    return any(
        isinstance(part := payload.get(key), dict) and part.get('package_id') == package_id
        for key in ('before', 'after')
    )


def expire(owner=None, *, domains=DOMAINS, everything=False, package_id=None):
    """Drop undo data after UNDO_DAYS; then „Vergiss …“ leaves no copy behind.

    Runs when the protocol is read, when an entry is written and at start.
    Each row is stripped once and gets a final status, so later runs skip it.
    """
    from datetime import timedelta

    # B2: clearing an area drops its undo copies at once (everything=True).
    cutoff = _now() + timedelta(seconds=1) if everything else _now() - timedelta(days=UNDO_DAYS)
    domain_filter = (
        PendingExternalAction.domain == PACKAGE if package_id is not None else PendingExternalAction.domain.in_(domains)
    )
    with SessionLocal.begin() as db:
        query = db.query(PendingExternalAction).filter(
            domain_filter,
            PendingExternalAction.status.in_(tuple(_EXPIRED)),
            PendingExternalAction.created_at < cutoff,
        )
        if owner is not None:
            query = query.filter(PendingExternalAction.owner == owner)
        for row in query.all():
            try:
                payload = json.loads(row.payload or '{}')
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if package_id is not None and not _matches_package(row, payload, package_id):
                continue
            summary = payload.get('summary') if row.domain != MEMORY else _GENERIC.get(row.action, 'Erinnerung')
            kept = {'summary': summary, **({'by_voice': True} if payload.get('by_voice') is True else {})}
            row.payload = json.dumps(kept, ensure_ascii=False)
            if row.status == 'unknown':
                row.status = 'unknown_expired'
            else:
                row.status = _EXPIRED[row.status]
                if row.status == 'lapsed':
                    row.decided_at = _now()


def recover():
    """At start: a change that was running when MyAI stopped is marked uncertain.

    It may or may not have happened; the snapshots stay until expiry so the
    person can compare, but no button acts on it any more.
    """
    with SessionLocal.begin() as db:
        db.query(PendingExternalAction).filter(
            PendingExternalAction.domain.in_(DOMAINS), PendingExternalAction.status == 'executing'
        ).update({PendingExternalAction.status: 'unknown'}, synchronize_session=False)
    expire()


def _router():
    def _owner(request):
        from myai.assistant import _owner as require_owner

        return require_owner(request)

    router = APIRouter(prefix='/api/myai/assistant/protocol')

    @router.get('')
    def list_entries(request: Request, limit: int = Query(50, ge=1, le=_LIST_LIMIT)):
        return {'entries': entries(_owner(request), limit=limit)}

    def _decide(decision, *, with_packages=False):
        def handle(entry_id: str, request: Request):
            owner = _owner(request)
            if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 64 or not entry_id.isalnum():
                raise HTTPException(404, 'Eintrag nicht gefunden.')
            if with_packages:
                return decision(owner, entry_id, packages=getattr(request.app.state, 'packages', None))
            return decision(owner, entry_id)

        return handle

    async def _via(request):
        """No body is the click; only {"via": "voice"} marks a spoken answer (E1)."""
        raw = await request.body()
        if not raw:
            return None
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            body = None
        if body != {'via': VOICE}:
            raise HTTPException(422, 'Ungültige Antwort.')
        return VOICE

    def _spoken(decision):
        async def handle(entry_id: str, request: Request):
            owner = _owner(request)
            if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 64 or not entry_id.isalnum():
                raise HTTPException(404, 'Eintrag nicht gefunden.')
            via = await _via(request)
            from starlette.concurrency import run_in_threadpool

            return await run_in_threadpool(decision, owner, entry_id, via)

        return handle

    router.post('/{entry_id}/undo')(_decide(undo, with_packages=True))
    router.post('/{entry_id}/confirm')(_spoken(confirm))
    router.post('/{entry_id}/cancel')(_spoken(cancel))

    @router.get('/questions')
    def waiting_questions(request: Request):
        """Questions an automation left while nobody was at the screen (U5 B)."""
        listed = entries(_owner(request), limit=_LIST_LIMIT)
        return {'questions': [entry for entry in listed if entry.get('can_answer') and entry.get('background')]}

    @router.get('/{entry_id}')
    def one_entry(entry_id: str, request: Request):
        """A chat card loads its own request directly, also when it is older than the list."""
        owner = _owner(request)
        found = entry(owner, entry_id) if entry_id.isalnum() and len(entry_id) <= 64 else None
        if found is None:
            raise HTTPException(404, 'Eintrag nicht gefunden.')
        return {'entry': found}

    @router.post('/{entry_id}/answer')
    async def answer_question(entry_id: str, request: Request):
        """Only the signed-in person answers „Darf ich …?“ (U5 B): by click, or by a clear spoken „Ja“ (E1)."""
        from myai.permission_ask import answer

        owner = _owner(request)
        if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 64 or not entry_id.isalnum():
            raise HTTPException(404, 'Eintrag nicht gefunden.')
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            body = None
        if not isinstance(body, dict) or set(body) not in ({'choice'}, {'choice', 'via'}):
            raise HTTPException(422, 'Bitte eine Antwort wählen.')
        if 'via' in body and body['via'] != VOICE:
            raise HTTPException(422, 'Ungültige Antwort.')
        return await answer(owner, entry_id, body['choice'], via=body.get('via'))

    return router


router = _router()
