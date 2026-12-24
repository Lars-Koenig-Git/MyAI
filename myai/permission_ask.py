"""Beim ersten Mal je Art fragen (U5 B).

The first time the chat wants to change an area on its own – a to-do, an
appointment in the local calendar, a new document – MyAI asks
on a card in the chat: „Darf ich Termine künftig direkt eintragen, ändern und löschen?“
with „Ja, künftig ohne Fragen“, „Nur dieses Mal“ and „Nein“. Nothing changes
before the click; the click sets the area's existing right (A1) and then runs
the change or leaves it.

Storage: the rights stay where A1 keeps them, in the owner's preferences
(``user_prefs.json``) under ``myai_allow_todos``, ``myai_allow_calendar`` and
``myai_allow_documents``. A missing key means „noch nicht gefragt“, ``true``
„darf ändern“, ``"read"`` „nur lesen“ (what „Nein“ on the card sets: the chat
still reads the area but changes nothing) and ``false`` „gar nicht“ (only
chosen in the settings; the area's tool is not offered). Any other value counts
as ``false`` (fail closed). A memory needs no such card: the chat keeps only
what the person orders (myai.memory_access). Whoever set a right before keeps it and is not asked.
Like the other rights they stay on this device; device sync never carried them.

A consent covers exactly what its card names: the questions for to-dos and appointments
therefore say „löschen“ too, because the right also lets a delete run without asking.

Consent version: when a card's wording gets wider (the to-do and appointment cards say „löschen“), the rights
given under the old wording must not carry over. ``CONSENT_VERSION`` counts the wordings; each owner's
preferences keep the version they are on (``myai_consent_version``). ``renew_consent`` runs at every start,
once per owner and version: a ``true`` for the areas named in ``_RENEWED`` goes back to „noch nicht gefragt“
(an explicit „nur lesen“ or „gar nicht“ stays) and the keys are listed under ``myai_consent_renewed`` so the
settings can say why MyAI asks again. Answering the card (or choosing in the settings) clears that note.
Backups carry neither these rights nor the version, and device sync does not carry them either, so an older
copy cannot bring a ``true`` back; ``save_right`` stamps the current version for owners who answer later.

The waiting question is a protocol entry (A1, encrypted
``pending_external_actions``) with action ``ask`` under the area's domain. It
holds what to run and lapses after ``UNDO_DAYS`` like every request; once
answered only the summary, the answer and the resulting protocol entries stay.

Only the signed-in person answers, by a click (an HTTP request of their
session). The model has no tool that answers or sets a right, and a mail, web
page or document the chat read can at most make the model ask.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import threading
from datetime import datetime
import hashlib
import json
import logging

from fastapi import HTTPException

from myai import action_log

ASK = 'ask'
ALLOWED = 'allowed'
ONCE = 'allowed_once'
REFUSED = 'refused'
CHOICES = {'always': ALLOWED, 'once': ONCE, 'no': REFUSED}
READ = 'read'
_MISSING = object()
_WAITING = 'Noch nichts geändert, NICHT gespeichert: {}. Es fehlt die Erlaubnis der Person; sie muss zuerst auf der Karte im Chat '
_WAITING += 'klicken. Sag ihr genau das in einem Satz und schreib nicht, es sei angelegt oder erledigt.'


class _Area:
    def __init__(self, pref, domain, question):
        self.pref, self.domain, self.question = pref, domain, question


AREAS = {
    'todos': _Area(
        'myai_allow_todos', action_log.TODO, 'Darf ich Aufgaben künftig direkt anlegen, ändern und löschen?'
    ),
    'calendar': _Area(
        'myai_allow_calendar',
        action_log.CALENDAR,
        'Darf ich Termine in deinem Kalender künftig direkt eintragen, ändern und löschen?',
    ),
    'documents': _Area('myai_allow_documents', action_log.DOCUMENT, 'Darf ich Dokumente künftig direkt anlegen?'),
}
KEYS = {area.pref for area in AREAS.values()}

CONSENT_KEY = 'myai_consent_version'
RENEWED_KEY = 'myai_consent_renewed'
CONSENT_VERSION = 2
# Version → rights whose card wording became wider with it; a bigger wording later adds its own line.
_RENEWED = {1: ('myai_allow_todos', 'myai_allow_calendar')}

# Set only while a click runs the change, so the tools do not ask again.
answering = ContextVar('myai_permission_answering', default=False)
# An automation run collects what waits for the person's permission (a list, or None outside a run).
held = ContextVar('myai_permission_held', default=None)


def _hold(summary):
    waiting_here = held.get()
    if waiting_here is not None and summary not in waiting_here:
        waiting_here.append(summary)


def clean(prefs, key):
    """None (noch nicht gefragt), True (darf ändern), READ (nur lesen) or False (gar nicht).

    Only a missing key asks; anything unknown, even an explicit null, is False.
    """
    value = prefs.get(key, _MISSING) if isinstance(prefs, dict) else False
    if value is _MISSING:
        return None
    return value if value is True or value == READ else False


def state(owner, area):
    """The right as it holds now: in a turn of a personality narrowed by its own rights (P1)."""
    from myai.assistant import _owner_preferences
    from myai.persona_rights import effective

    return effective(_owner_preferences(owner), AREAS[area].pref)


# The card of a job that may change on its own anyway: it still changes nothing by itself.
JOB_QUESTION = 'Soll ich das für deinen Auftrag jetzt machen?'


def needs_asking(owner, area):
    """Whether a change waits for the person's click: at the first change of a kind, and always for a job from a chat."""
    if not owner or answering.get():
        return False
    from myai.agent_work_context import from_chat_job

    return state(owner, area) is None or from_chat_job() and state(owner, area) is True


def _fingerprint(wanted):
    return hashlib.sha256(json.dumps(wanted, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


_READ_ONLY = {
    'todos': 'Aufgaben',
    'calendar': 'Termine',
    'documents': 'Dokumente',
}


def refused(owner, area):
    """The tool result when the area may be read but not changed; None when a change may go on."""
    if not owner or answering.get() or state(owner, area) in (None, True):
        return None
    from myai.persona_rights import change_refusal

    # P1: the personality may not change this; it says so in its own sentence.
    if (persona := change_refusal(area)) is not None:
        return persona
    what = _READ_ONLY[area]
    return {
        'error': f'Nur lesen: {what} ändern ist unter Einstellungen → Protokoll nicht erlaubt. Nichts geändert. '
        'Sag der Person, dass sie es dort erlauben kann.',
        'exit_code': 1,
        'not_run': True,
    }


def _background():
    """An automation or a saved job runs without the person at the screen."""
    from myai.agent_work_context import current
    from myai.schedules import running

    return bool(running.get() or current.get())


_STILL_WAITING = (
    'Wartet noch auf die Antwort zur ersten Frage (im Chat oder unter Einstellungen → Protokoll). '
    'Nichts geändert; erst nach der Antwort geht es weiter. Sag das kurz.'
)


def _already_asked(db, owner, domain, chat, wanted):
    """Whether this job's chat already got a card for exactly this change, answered or not (a resumed job)."""
    from myai.base.database import PendingExternalAction

    for (raw,) in db.query(PendingExternalAction.payload).filter(
        PendingExternalAction.owner == (owner or ''), PendingExternalAction.domain == domain
    ):
        try:
            payload = json.loads(raw or '{}')
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get('chat') == chat and payload.get('wanted') == wanted:
            return True
    return False


JOB_CARDS = 8  # open cards one job may leave at once


def _open_cards(db, owner, chat):
    from myai.base.database import PendingExternalAction

    rows = db.query(PendingExternalAction.payload).filter(
        PendingExternalAction.owner == (owner or ''),
        PendingExternalAction.action == ASK,
        PendingExternalAction.status == action_log.PENDING,
    )
    return sum(chat in (raw or '') for (raw,) in rows)


def _open_question(db, owner, domain, chat):
    """Whether this chat already has an unanswered question for the area.

    Every chat asks for itself: an old open card in another chat never blocks this one.
    """
    from myai.base.database import PendingExternalAction

    rows = db.query(PendingExternalAction.payload).filter(
        PendingExternalAction.owner == (owner or ''),
        PendingExternalAction.domain == domain,
        PendingExternalAction.action == ASK,
        PendingExternalAction.status.in_((action_log.PENDING, 'executing')),
    )
    for (raw,) in rows:
        try:
            payload = json.loads(raw or '{}')
        except (TypeError, ValueError):
            payload = {}
        if (payload.get('chat') if isinstance(payload, dict) else None) == chat:
            return True
    return False


_STAGE_LOCK = threading.Lock()


def stage(owner, area, summary, call, *, details=None, chat=None):
    """Store the change as a waiting question; returns the tool result with the card.

    At most one open question per area and chat: further changes of that kind in the same chat wait
    for its answer (``chat`` is the chat's session id). Everything running in the background (automations,
    saved jobs; each has its own session id) shares one place: one open question per area for all of them.
    Check and insert happen under one lock and in one transaction.
    """
    import uuid

    from myai.base.database import PendingExternalAction

    spec = AREAS[area]
    _hold(summary)
    from myai.agent_work_context import current

    # A saved job asks in its own chat, where the person finds it (waiting_for_you); only automations share one place.
    job = current.get()
    background = _background() and not job
    question = JOB_QUESTION if job and job.get('from_chat') else spec.question
    payload = {'summary': summary, 'question': question, 'area': area, 'call': call, 'background': background}
    if job:
        chat, payload['job'], payload['work_id'] = job['session_id'], True, job['id']
        payload['wanted'] = _fingerprint(call.get('contents') or call.get('content') or call.get('title'))
    elif background:
        chat = None
    payload['chat'] = chat
    if details:
        payload['details'] = details
    entry = uuid.uuid4().hex
    with _STAGE_LOCK:
        action_log.expire(owner)  # a lapsed question no longer blocks
        with action_log.SessionLocal.begin() as db:
            if job and _already_asked(db, owner, spec.domain, chat, payload['wanted']):
                return {'output': 'Diese Karte liegt schon bei der Person. Nichts doppelt anlegen.', 'exit_code': 0}
            # A job's cards are single changes that wait side by side; in a chat one question per area is enough.
            full = _open_cards(db, owner, chat) >= JOB_CARDS if job else _open_question(db, owner, spec.domain, chat)
            if full:
                return {'error': _STILL_WAITING, 'exit_code': 1, 'not_run': True}
            db.add(
                PendingExternalAction(
                    id=entry,
                    owner=owner or '',
                    session_id=None,
                    domain=spec.domain,
                    action=ASK,
                    payload=json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                    status=action_log.PENDING,
                )
            )
    return {
        'output': _WAITING.format(summary),
        'confirmation': {
            'id': entry,
            'kind': 'ask',
            'summary': question,
            'action': summary,
            **({'once': True} if question == JOB_QUESTION else {}),
        },
        'exit_code': 0,
    }


def _timezone():
    from myai.engine.user_time import get_user_tz_name

    return get_user_tz_name()


def _absolute(value, *, all_day=False):
    """A relative time („morgen 10 Uhr“) as the moment it means now, so a later click keeps it."""
    if not isinstance(value, str) or not value.strip():
        return value
    try:
        datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        return value
    except ValueError:
        pass
    try:
        if all_day:
            from myai.api.calendar_routes import _parse_dt

            return _parse_dt(value).date().isoformat()
        from myai.api.calendar_routes import parse_due_for_user

        return parse_due_for_user(value)
    except Exception:  # noqa: BLE001 - the tool reports an unreadable time itself
        return value


def _when(value, all_day=False):
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return ''
    if all_day:
        return f': {moment:%d.%m.%Y}'
    if moment.tzinfo is not None:
        from myai.engine.user_time import user_timezone

        moment = moment.astimezone(user_timezone())
    return f': {moment:%d.%m.%Y, %H:%M} Uhr'


# To-dos ----------------------------------------------------------------------

_TODO_TEXT = {
    'add': 'Aufgabe „{}“ anlegen',
    'update': 'Aufgabe „{}“ ändern',
    'delete': 'Aufgabe „{}“ löschen',
    'toggle_item': 'Punkt in „{}“ abhaken oder öffnen',
}


def _unclear(message):
    """Fail closed: what cannot be described exactly on a card does not run unasked either."""
    return {'error': message + ' Nichts geändert.', 'exit_code': 1, 'not_run': True}


def stage_todo(owner, session_id, action, args, before):
    """The waiting question for a to-do change; an unclear call gets an error, never runs unasked."""
    if action == 'add':
        # The same checks the to-do tool makes first.
        if args.get('note_type') not in (None, 'todo', 'checklist') or args.get('board_status') not in (
            None,
            'todo',
            'doing',
            'done',
        ):
            return _unclear('Nur Aufgaben und Checklisten gehören hierher.')
        if not any(args.get(field) for field in ('note_type', 'board_status', 'due_date', 'checklist_items', 'items')):
            return _unclear('Für eine neue Aufgabe bitte note_type „todo“ oder „checklist“ angeben.')
        title = str(args.get('title') or args.get('content') or 'ohne Titel')
    elif before is None:
        return _unclear('Aufgabe nicht eindeutig gefunden; bitte zuerst list und die volle id verwenden.')
    else:
        title = str(before.get('title') or 'ohne Titel')
    values = dict(args)
    if before is not None:
        values['id'] = before['id']  # exactly the task the card names
    if values.get('due_date'):
        values['due_date'] = _absolute(values['due_date'])
    call = {'content': json.dumps(values, ensure_ascii=False), 'timezone': _timezone(), 'session_id': session_id}
    details = _todo_change(before, values) if action == 'update' else None
    return stage(
        owner, 'todos', _TODO_TEXT[action].format(action_log._short(title)), call, details=details, chat=session_id
    )


def _due_text(value):
    if not value:
        return ''
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return f', fällig {action_log._short(value)}'
    timed = 'T' in str(value) and moment.time() != datetime.min.time()
    return ', fällig' + (_when(value) if timed else f' {moment:%d.%m.%Y}')


# Review 3.12.: old → new only for calls that change nothing else; the same rules as the tool
# (notes.py: title and due_date apply only when not null).
_TODO_SHOWN = frozenset({'action', 'id', 'title', 'due_date'})


def _todo_change(before, values):
    """Old and new title and due date of a task change, read aloud and shown on the card.

    None (only the button) when the call touches anything the card does not show.
    """
    if before is None or set(values) - _TODO_SHOWN:
        return None
    old_title = str(before.get('title') or 'ohne Titel')
    new_title = str(values['title']) if values.get('title') is not None else old_title
    new_due = values['due_date'] if values.get('due_date') is not None else before.get('due_date')
    old = f'Aufgabe „{action_log._short(old_title)}“{_due_text(before.get("due_date"))}'
    new = f'Aufgabe „{action_log._short(new_title)}“{_due_text(new_due)}'
    return {'old': old, 'new': new} if old != new else None


# Calendar --------------------------------------------------------------------

_START = ('dtstart', 'start', 'start_time', 'when')
_END = ('dtend', 'end', 'end_time')
_CALENDAR_TEXT = {
    'create_event': 'Termin „{}“ eintragen',
    'update_event': 'Termin „{}“ ändern',
    'delete_event': 'Termin „{}“ löschen',
}


def _event(values):
    """One event's arguments with its times fixed to the moments they mean now."""
    values = dict(values)
    for field, target in (('start', 'dtstart'), ('end', 'dtend')):
        value = values.get(field)
        if isinstance(value, dict) and target not in values:
            values.pop(field)
            values[target] = value.get('dateTime', value.get('date'))
    all_day = bool(values.get('all_day', False))
    for field in (*_START, *_END):
        if field in values:
            values[field] = _absolute(values[field], all_day=all_day)
    return values


def stage_calendar(owner, args, action, before, session_id=None):
    """The waiting question for a local calendar change; the card text comes from the call that will run.

    An unclear call gets an error and never runs unasked.
    """
    details = None
    if action is None:
        events = args.get('events')
        if not isinstance(events, list) or args.get('action'):
            return None  # not a change
        # Only new events go in a batch (calendar_tool refuses the rest); each runs as create_event.
        events = [_event({**event, 'action': 'create_event'}) for event in events[:20] if isinstance(event, dict)]
        if not events or any(
            not event.get('summary') or not any(event.get(field) for field in _START) for event in events
        ):
            return _unclear('Jeder Termin braucht summary und dtstart.')
        titles = ', '.join(f'„{action_log._short(event.get("summary") or "ohne Titel")}“' for event in events[:5])
        summary = f'{len(events)} Termine eintragen: {titles}' if len(events) > 1 else ''
        contents = [json.dumps(event, ensure_ascii=False) for event in events]
        if not summary:
            event = events[0]
            start = next((event[field] for field in _START if event.get(field)), '')
            summary = _CALENDAR_TEXT['create_event'].format(action_log._short(event.get('summary') or 'ohne Titel'))
            summary += _when(start, bool(event.get('all_day')))
    else:
        values = _event({**args, 'action': action})
        if action == 'create_event':
            start = next((values[field] for field in _START if values.get(field)), '')
            if not values.get('summary') or not start:
                return _unclear('Ein neuer Termin braucht summary und dtstart.')
            summary = _CALENDAR_TEXT[action].format(action_log._short(values['summary']))
            summary += _when(start, bool(values.get('all_day')))
        elif before is None:
            return _unclear('Termin nicht eindeutig gefunden; bitte zuerst list_events und die uid verwenden.')
        else:
            # The real title from the calendar, not the model's words.
            summary = _CALENDAR_TEXT[action].format(action_log._short(before.get('summary') or 'ohne Titel'))
            if action == 'update_event':
                details = _event_change(before, values)
        contents = [json.dumps(values, ensure_ascii=False)]
    call = {'contents': contents, 'timezone': _timezone(), 'session_id': session_id}
    return stage(owner, 'calendar', summary, call, details=details, chat=session_id)


def _stored_start(before):
    """The stored start as a moment: naive UTC when is_utc, else the person's local time."""
    value = before.get('dtstart')
    if not value:
        return ''
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return ''
    if moment.tzinfo is None:
        from datetime import timezone

        from myai.engine.user_time import user_timezone

        moment = moment.replace(tzinfo=timezone.utc if before.get('is_utc') else user_timezone())
    return moment.isoformat()


def _event_text(title, start, all_day, location):
    text = f'Termin „{action_log._short(title or "ohne Titel")}“{_when(start, all_day)}'
    return text + (f', {action_log._short(location)}' if location else '')


# The fields calendar.py's update_event reads for these (dtstart only, values not null).
_EVENT_SHOWN = frozenset({'action', 'uid', 'summary', 'dtstart', 'location', 'all_day'})


def _event_change(before, values):
    """Old and new title, time and place of an appointment change (review 3.12.).

    None (only the button) when the call touches anything the card does not show,
    e.g. a description, an end, a series or a reminder.
    """
    if set(values) - _EVENT_SHOWN:
        return None
    all_day = bool(values['all_day'] if values.get('all_day') is not None else before.get('all_day'))
    new_start = values.get('dtstart')
    old = _event_text(before.get('summary'), _stored_start(before), bool(before.get('all_day')), before.get('location'))
    new = _event_text(
        values['summary'] if values.get('summary') is not None else before.get('summary'),
        new_start if new_start is not None else _stored_start(before),
        all_day,
        values['location'] if values.get('location') is not None else before.get('location'),
    )
    return {'old': old, 'new': new} if old != new else None


# Documents -------------------------------------------------------------------


def stage_document(owner, session_id, title, content):
    summary = f'Dokument „{action_log._short(title.strip())}“ anlegen'
    return stage(
        owner, 'documents', summary, {'session_id': session_id, 'title': title, 'content': content}, chat=session_id
    )


# Answer ----------------------------------------------------------------------


def save_right(owner, key, value):
    """Set one A1 right: True, READ, False or None (ask again next time)."""
    if value not in (None, True, False, READ):
        raise ValueError('unknown right')
    from myai.assistant import _lock
    from myai.api.prefs_routes import _update_for_user

    def change(prefs):
        if value is None:
            prefs.pop(key, None)
        else:
            prefs[key] = value
        # Whoever answers now answered the current wording; the note about asking again is done.
        prefs[CONSENT_KEY] = CONSENT_VERSION
        if isinstance(prefs.get(RENEWED_KEY), list):
            remaining = [item for item in prefs[RENEWED_KEY] if item != key]
            if remaining:
                prefs[RENEWED_KEY] = remaining
            else:
                prefs.pop(RENEWED_KEY)

    with _lock:
        _update_for_user(owner, change, inherit_legacy=False)
    if key == 'myai_allow_mail' and value is False:
        # U5 E: reading off also takes the mails out of a prepared briefing.
        try:
            from myai.app.briefing_schedule import forget_mail

            forget_mail(owner)
        except Exception:  # noqa: BLE001 - the right is saved; opening the briefing checks again
            logging.getLogger(__name__).warning(
                'Das vorbereitete Briefing konnte nicht bereinigt werden.', exc_info=True
            )


def renew_consent():
    """At start: rights given under an older, narrower card wording are asked for again, once.

    Idempotent: an owner on ``CONSENT_VERSION`` is skipped. Only ``true`` is reset; an explicit
    „nur lesen“ or „gar nicht“ stays. Returns how many rights were reset.
    """
    from myai.api import prefs_routes

    reset = 0
    with prefs_routes._prefs_lock:
        raw = prefs_routes._load(strict=True)
        users = raw.get('_users')
        if not isinstance(users, dict):
            return 0
        changed = False
        for prefs in users.values():
            if not isinstance(prefs, dict):
                continue
            have = prefs.get(CONSENT_KEY)
            have = have if type(have) is int else 0
            if have >= CONSENT_VERSION:
                continue
            noted = prefs.get(RENEWED_KEY)
            renewed = [item for item in noted if isinstance(item, str)] if isinstance(noted, list) else []
            for version, keys in sorted(_RENEWED.items()):
                for key in keys if version > have else ():
                    if prefs.get(key) is True:
                        del prefs[key]
                        reset += 1
                        if key not in renewed:
                            renewed.append(key)
            if renewed:
                prefs[RENEWED_KEY] = renewed
            else:
                prefs.pop(RENEWED_KEY, None)
            prefs[CONSENT_KEY] = CONSENT_VERSION
            changed = True
        if changed:
            prefs_routes._save(raw)
    return reset


def lapse_stale_questions():
    """At start: waiting cards whose wording is not the area's current one (or whose area no longer asks, like
    „merken“) lapse; the chat asks anew."""
    from myai.base.database import PendingExternalAction

    with action_log.SessionLocal() as db:
        waiting = [
            (row.id, row.owner, row.payload)
            for row in db.query(PendingExternalAction).filter(
                PendingExternalAction.action == ASK, PendingExternalAction.status == action_log.PENDING
            )
        ]
    lapsed = 0
    for entry, _owner, raw in waiting:
        try:
            payload = json.loads(raw or '{}')
        except (TypeError, ValueError):
            continue
        area = payload.get('area') if isinstance(payload, dict) else None
        current_wording = (AREAS[area].question, JOB_QUESTION) if area in AREAS else ()
        if area not in AREAS or payload.get('question') not in current_wording:
            # Of a memory no wording stays.
            summary = payload.get('summary') if area in AREAS else action_log._GENERIC[ASK]
            action_log._finish(entry, 'lapsed', {'summary': summary, 'area': area})
            lapsed += 1
    return lapsed


def renewed(prefs, key):
    """Whether the right is asked for again because its wording got wider (shown in the settings)."""
    notes = prefs.get(RENEWED_KEY) if isinstance(prefs, dict) else None
    return isinstance(notes, list) and key in notes and clean(prefs, key) is None


async def _calendar(owner, call):
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only

    local = local_calendar_only.set(True)
    try:
        results = []
        for content in call['contents']:

            async def execution(content=content):
                return 'manage_calendar', await do_manage_calendar(content, owner=owner)

            # AF3: with the chat named, a new appointment of a project chat is filed in that project.
            logged = await action_log.calendar_tool(content, owner, execution(), call.get('session_id'))
            results.append(logged[1])
        return results
    finally:
        local_calendar_only.reset(local)


async def _run(owner, area, call):
    """Run the staged change through the same tool code as the chat; returns the tool results."""
    if area == 'documents' and 'file' in call:
        from myai.filemaker.tool import allowed_after_click

        return [await asyncio.to_thread(allowed_after_click, owner, call)]
    if area == 'documents':
        from myai.document_read import create

        return [(await asyncio.to_thread(create, owner, call['session_id'], call['title'], call['content']))[1]]
    from myai.engine.user_time import bind_user_timezone

    with bind_user_timezone(call.get('timezone')):
        if area == 'todos':
            return [await action_log.todo_tool(call['content'], owner, call.get('session_id'))]
        return await _calendar(owner, call)


def _outcome(results):
    logs, cards, errors = [], [], []
    for result in results:
        if isinstance(result, dict) and result.get('exit_code') == 0 and not result.get('error'):
            if isinstance(result.get('myai_log'), dict):
                logs.append(result['myai_log'])
            if isinstance(result.get('chat_cards'), dict):
                cards.append(result['chat_cards'])
        else:
            error = result.get('error') if isinstance(result, dict) else None
            errors.append(action_log._short(error or 'Das ging nicht.'))
    return logs, cards, errors


DECLINED = 'declined'
_NOT_NOW = 'Diesmal nicht gemacht. Beim nächsten Mal frage ich wieder.'
_STALE = 'Erledigt, nur dieses Mal – diese Frage war veraltet, MyAI fragt beim nächsten Mal neu.'
_NO = 'Nicht gemacht. Ab jetzt nur lesen, nichts ändern; umstellen kannst du das unter Einstellungen → Protokoll.'


_STOPPED = 'Den Auftrag hast du gestoppt oder gelöscht. Nichts ausgeführt.'


def lapse_job_cards(owner, work_id):
    """A stopped job's open cards lapse: a click on them runs nothing any more."""
    from myai.base.database import PendingExternalAction

    with action_log.SessionLocal() as db:
        rows = db.query(PendingExternalAction.id, PendingExternalAction.payload).filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.domain.in_(action_log.DOMAINS),
            PendingExternalAction.status == action_log.PENDING,
        )
        found = [(entry, json.loads(raw)) for entry, raw in rows if raw and work_id in raw]
        found = [(entry, payload) for entry, payload in found if payload.get('work_id') == work_id]
    for entry, payload in found:
        kept = {'summary': payload.get('summary'), 'area': payload.get('area'), 'error': _STOPPED}
        action_log._finish(entry, 'lapsed', {**kept, 'job_stopped': True})


def _refuse_stopped(owner, entry_id):
    """409 in plain words for a card whose job was stopped or deleted, also on another device."""
    from myai.base.database import AgentWork, PendingExternalAction

    with action_log.SessionLocal() as db:
        row = db.query(PendingExternalAction).filter_by(id=entry_id, owner=owner).one_or_none()
        if row is None:
            return
        payload, status = json.loads(row.payload or '{}'), row.status
        work_id = payload.get('work_id')
        job = db.get(AgentWork, work_id) if work_id else None
        stopped = payload.get('job_stopped') or work_id and (job is None or job.state == 'cancelled')
    if not stopped:
        return
    if status == action_log.PENDING:
        lapse_job_cards(owner, work_id)
    raise HTTPException(409, _STOPPED)


async def answer(owner, entry_id, choice, via=None):
    """The person's click on the card: set the right, then run the change or leave it.

    A spoken answer (E1) is only „Ja“ for this one time or „Nein“; giving a lasting
    right and anything that deletes stay with the button.
    """
    final = CHOICES.get(choice)
    if final is None:
        raise HTTPException(422, 'Bitte „Ja, künftig ohne Fragen“, „Nur dieses Mal“ oder „Nein“ wählen.')
    if via is not None:
        if via != action_log.VOICE or final == ALLOWED:
            raise HTTPException(403, action_log.ONLY_BUTTON)
        action_log.require_spoken(owner, entry_id, ask=True)
    _refuse_stopped(owner, entry_id)
    _, payload = action_log._claim(owner, entry_id, action_log.PENDING, 'Darüber ist bereits entschieden.', ask=True)
    area = payload.get('area')
    if area not in AREAS:
        action_log._finish(entry_id, 'failed', {'summary': payload.get('summary')})
        raise HTTPException(409, 'Diese Frage gehört zu keinem Bereich mehr.')
    kept = {'summary': payload.get('summary'), 'question': payload.get('question'), 'area': area}
    if payload.get('job'):
        # Kept with the answer, so a resumed job does not ask again.
        kept.update(chat=payload.get('chat'), wanted=payload.get('wanted'))
    once_only = payload.get('question') == JOB_QUESTION
    if once_only and final == ALLOWED:
        final = ONCE
    stale = final == ALLOWED and payload.get('question') != AREAS[area].question
    if stale:
        # A card made before its wording grew (e.g. without „löschen“) never gives the lasting right.
        final = ONCE
    if via is not None:
        kept['by_voice'] = True
    if (via is not None or once_only) and final == REFUSED:
        # Review 3.12.: a spoken „Nein“ only says „diesmal nicht“; the right stays „noch nicht gefragt“. „Nein“ to one
        # change of a job changes no right either.
        action_log._finish(entry_id, DECLINED, kept)
        message = 'Nicht gemacht.' if once_only else _NOT_NOW
        return {'status': action_log.STATUS_TEXT[DECLINED], 'message': message, 'results': [], 'cards': []}
    try:
        if final == ALLOWED:
            save_right(owner, AREAS[area].pref, True)
        elif final == REFUSED and state(owner, area) is not False:
            # „Nein“ means: read, but change nothing. It never loosens „gar nicht“.
            save_right(owner, AREAS[area].pref, READ)
    except Exception:
        # Nothing changed: the question keeps waiting.
        action_log._finish(entry_id, action_log.PENDING, decided=False)
        raise HTTPException(503, 'Die Einstellung konnte nicht gespeichert werden.') from None
    if final == REFUSED:
        action_log._finish(entry_id, REFUSED, kept)
        return {'status': action_log.STATUS_TEXT[REFUSED], 'message': _NO, 'results': [], 'cards': []}
    token = answering.set(True)
    try:
        results = await _run(owner, area, {**payload['call'], 'entry': entry_id})
    except HTTPException as error:
        action_log._finish(entry_id, 'failed', {**kept, 'error': str(error.detail)})
        return {'status': action_log.STATUS_TEXT['failed'], 'message': str(error.detail), 'results': [], 'cards': []}
    except Exception:
        logging.getLogger(__name__).warning('Erlaubte Änderung fehlgeschlagen (%s)', area, exc_info=True)
        action_log._finish(entry_id, 'unknown', kept)
        raise HTTPException(500, 'Ausgang unklar. Bitte im Protokoll und im Bereich nachsehen.') from None
    finally:
        answering.reset(token)
    logs, cards, errors = _outcome(results)
    if not logs and errors:
        action_log._finish(entry_id, 'failed', {**kept, 'error': errors[0]})
        return {'status': action_log.STATUS_TEXT['failed'], 'message': errors[0], 'results': [], 'cards': []}
    action_log._finish(entry_id, final, {**kept, 'results': logs, 'cards': cards})
    message = (
        _STALE
        if stale
        else 'Erlaubt, ab jetzt ohne Fragen.'
        if final == ALLOWED
        else 'Gemacht.'
        if once_only
        else 'Nur dieses Mal erlaubt.'
    ) + (f' Nicht alles ging: {errors[0]}' if errors else '')
    return {'status': action_log.STATUS_TEXT[final], 'message': message, 'results': logs, 'cards': cards}
