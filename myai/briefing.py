"""Local, authenticated morning briefing over the existing personal data.

Assistants review (3.12.), list 1 no. 7: besides appointments and tasks the
briefing names what needs an answer (unread mails from people, only while
MyAI may read mail), what the person still waits for (follow-ups) and
appointments that overlap today or tomorrow. It is built without a model.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta, timezone
import json
import logging
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from myai import mail_unanswered
from myai.base.database import EmailAccount, Note, SessionLocal
from myai.api.calendar_routes import read_calendar_events
from myai.engine.auth_helpers import require_user
from myai.engine.user_time import resolve_user_timezone

router = APIRouter()
logger = logging.getLogger(__name__)
# A briefing planned from this time on is the overview for the next day, read the evening before.
EVENING = '17:00'
REPLY_LIMIT = 5
MAIL_SECONDS = 10
REPLY_HEADING = 'Darauf solltest du antworten'
READING_OFF = 'Entfällt: MyAI darf deine Mails nicht lesen. Einschalten im Mailbereich unter ⋯ → „Was darf MyAI?“.'


@router.get('/api/myai/briefing')
def morning_briefing(request: Request, day: date | None = None, tz: str = 'Europe/Berlin'):
    """Today defaults to the current date in tz; floating events use that local time."""
    owner = require_user(request)
    if not owner:
        raise HTTPException(401, 'Anmeldung erforderlich')
    try:
        zone = resolve_user_timezone(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(
            422, 'Die Gerätezeitzone wird nicht erkannt. Bitte die Zeitzone in den Geräteeinstellungen prüfen.'
        )
    day = day or datetime.now(zone).date()
    return build_briefing(owner, day, tz, zone)


def evening(local_time):
    return local_time >= EVENING


def _bounds(day, zone):
    start = datetime.combine(day, time.min)
    end = datetime.combine(day + timedelta(days=1), time.min)
    utc_start = start.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    utc_end = end.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    return start, end, utc_start, utc_end


def _local(value, zone):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.astimezone(zone).replace(tzinfo=None) if parsed.tzinfo else parsed


def _open_tasks(db, owner):
    tasks = []
    for note in db.query(Note).filter(Note.owner == owner, Note.archived.is_(False)).all():
        if note.board_status == 'done':
            continue
        try:
            items = json.loads(note.items or '[]')
        except (ValueError, TypeError):
            items = []
        open_items = (
            [item for item in items if isinstance(item, dict) and not item.get('done')]
            if isinstance(items, list)
            else []
        )
        is_task = note.board_status in ('todo', 'doing')
        if note.note_type == 'checklist' and not open_items:
            continue
        if not is_task and not (note.note_type == 'checklist' and open_items):
            continue
        tasks.append(
            {
                'id': note.id,
                'title': note.title or '',
                'status': note.board_status,
                'due_date': note.due_date,
                'items': open_items,
            }
        )
    tasks.sort(key=lambda task: (task['due_date'] or '9999', task['title']))
    return tasks


def overlaps(events, zone):
    """Timed appointments of one day that overlap, as pairs."""
    timed = sorted(
        (
            (_local(event['dtstart'], zone), _local(event['dtend'], zone), event)
            for event in events
            if not event['all_day']
        ),
        key=lambda entry: (entry[0], entry[1]),
    )
    pairs = []
    for index, (start, end, event) in enumerate(timed):
        for other_start, other_end, other in timed[index + 1 :]:
            if other_start >= end:
                break
            if other_end > start:
                pairs.append(
                    {'first': event, 'second': other, 'starts': (start, other_start), 'ends': (end, other_end)}
                )
    return pairs


def _day_name(day, today):
    return {0: 'Heute', 1: 'Morgen', 2: 'Übermorgen'}.get((day - today).days, f'Am {day.strftime("%d.%m.")}')


def _received_name(day, today):
    return {0: 'heute', 1: 'gestern'}.get((today - day).days, f'vom {day.strftime("%d.%m.")}')


_loop = None


def use_loop(loop):
    """The server's event loop: mail is read there, so its per-mailbox token locks stay in one loop."""
    global _loop
    _loop = loop


def _run(make, timeout):
    """Run a coroutine from this synchronous code (a worker thread, a timer process or a test)."""
    try:
        current = asyncio.get_running_loop()
    except RuntimeError:
        current = None
    if _loop is not None and _loop.is_running() and current is not _loop:
        return asyncio.run_coroutine_threadsafe(make(), _loop).result(timeout)
    if current is None:
        return asyncio.run(make())
    # This thread already runs a loop (the background timer process): a fresh loop in a helper thread.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(make())).result(timeout)


def _mailboxes(owner):
    from myai.mail_accounts import _ACCOUNT_ID

    with SessionLocal() as db:
        return sorted(
            (row.id, row.name or 'Mailkonto')
            for row in db.query(EmailAccount)
            .filter_by(owner=owner, enabled=True)
            .filter(EmailAccount.id.like('mail-%'))
            if _ACCOUNT_ID.fullmatch(row.id)
        )


def to_answer(owner, now, zone, *, guard=nullcontext):
    """Unread mails from people of the last days.

    {'state': none, off, failed or ok, 'items': [...], 'failed': mailboxes that did not answer}.
    guard wraps the local reads only (the backup gate), not the questions to the mailboxes.
    """
    from myai.mail_accounts import mail_reading_allowed

    with guard():
        accounts = _mailboxes(owner)
        allowed = bool(accounts) and mail_reading_allowed(owner)
    if not accounts:
        return {'state': 'none', 'items': [], 'failed': 0}
    if not allowed:
        return {'state': 'off', 'items': [], 'failed': 0}

    async def read():
        from myai.mail_accounts import message_page
        from myai.mail_search import Filters

        found, failed = [], 0
        filters = Filters(folder='inbox', unread=True, start=now - timedelta(days=mail_unanswered.DAYS))
        for account_id, _ in accounts:
            try:
                rows, _ = await asyncio.wait_for(message_page(owner, account_id, filters, 15), MAIL_SECONDS)
            except Exception:  # noqa: BLE001 - one mailbox that does not answer leaves the others
                failed += 1
                continue
            found.extend({**row, 'account': account_id} for row in rows)
        return found, failed

    try:
        rows, failed = _run(read, MAIL_SECONDS * len(accounts) + 5)
    except Exception:  # noqa: BLE001
        logger.debug('Postfach für das Briefing nicht lesbar.', exc_info=True)
        return {'state': 'failed', 'items': [], 'failed': len(accounts)}
    items = []
    for row in rows:
        person = mail_unanswered.from_person(row)
        if person is None:
            continue
        name, address = person
        try:
            received = datetime.fromisoformat(str(row.get('received'))).astimezone(zone)
        except (TypeError, ValueError):
            received = None
        items.append(
            {
                'from': name,
                'address': address,
                'subject': str(row.get('subject') or '').strip() or '(ohne Betreff)',
                'account': row.get('account'),
                'received': received.isoformat() if received else None,
            }
        )
    items.sort(key=lambda item: item['received'] or '', reverse=True)
    if not items and failed == len(accounts):
        return {'state': 'failed', 'items': [], 'failed': failed}
    return {'state': 'ok', 'items': items[:REPLY_LIMIT], 'failed': failed}


def waiting_for(owner, now, zone):
    """Follow-ups: answers still awaited, and those that did not come in the last week."""
    from myai import run_states, schedule_runs
    from myai.schedules import REPLY, Schedule

    items = []
    try:
        with SessionLocal() as db:
            rows = db.query(Schedule).filter_by(owner=owner, kind=REPLY).order_by(Schedule.created_at).all()
            for row in rows:
                since = row.since.replace(tzinfo=timezone.utc).astimezone(zone) if row.since else None
                if row.active and row.next_run:
                    check = row.next_run.replace(tzinfo=timezone.utc).astimezone(zone)
                    items.append({'sender': row.sender, 'since': since, 'check': check, 'missing': False})
                elif (
                    row.last_run
                    and (run := schedule_runs.latest(db, row.id)) is not None
                    and run.outcome == run_states.NO_REPLY
                    and now - row.last_run.replace(tzinfo=timezone.utc) <= timedelta(days=7)
                ):
                    checked = row.last_run.replace(tzinfo=timezone.utc).astimezone(zone)
                    items.append({'sender': row.sender, 'since': since, 'check': checked, 'missing': True})
    except SQLAlchemyError:
        logger.debug('Nachfassen für das Briefing nicht lesbar.', exc_info=True)
    return items


def build_briefing(owner, day, tz, zone, *, evening_before=False, now=None, replies=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(zone).date()
    db = SessionLocal()
    try:
        start, end, utc_start, utc_end = _bounds(day, zone)
        calendar = read_calendar_events(db, owner, start, end, utc_start=utc_start, utc_end=utc_end)
        start, end, utc_start, utc_end = _bounds(day + timedelta(days=1), zone)
        following = read_calendar_events(db, owner, start, end, utc_start=utc_start, utc_end=utc_end)['events']
        tasks = _open_tasks(db, owner)
    finally:
        db.close()
    events = calendar['events']
    clashes = [(day, pair) for pair in overlaps(events, zone)]
    clashes += [(day + timedelta(days=1), pair) for pair in overlaps(following, zone)]
    mail = replies if replies is not None else to_answer(owner, now, zone)
    reply_state, replies = mail['state'], mail['items']
    waiting = waiting_for(owner, now, zone)

    greeting = (
        'Guten Abend! Dein Überblick für morgen, den' if evening_before else 'Guten Morgen! Dein Überblick für den'
    )
    lines = [f'{greeting} {day.strftime("%d.%m.%Y")}:', 'Termine:']
    for event in events:
        # Written so the voice reads it well too: "10:00 Uhr – Zahnarzt".
        if event['all_day']:
            lines.append(f"- ganztägig: {event['summary']}")
            continue
        start = _local(event['dtstart'], zone)
        on = '' if start.date() == day else f'am {start:%d.%m.}, '
        lines.append(f"- {on}{start:%H:%M} Uhr – {event['summary']}")
    if not events:
        lines.append('- Keine Termine.')
    if clashes:
        lines.append('Termine, die sich überschneiden:')
        for clash_day, pair in clashes:
            first = f"von {pair['starts'][0]:%H:%M} bis {pair['ends'][0]:%H:%M} „{pair['first']['summary']}“"
            second = f"von {pair['starts'][1]:%H:%M} bis {pair['ends'][1]:%H:%M} „{pair['second']['summary']}“"
            lines.append(f'- {_day_name(clash_day, today)} {first} und {second}')
    lines.append('Offene Aufgaben und Checklisten:')
    for task in tasks:
        lines.append(f"- {task['title']}")
        lines.extend(f"  - {item.get('text', '')}" for item in task['items'])
    if not tasks:
        lines.append('- Keine offenen Aufgaben oder Checklisten.')
    if reply_state != 'none':
        lines.append(f'{REPLY_HEADING} (ungelesene Mails der letzten {mail_unanswered.DAYS} Tage):')
        if reply_state == 'off':
            lines.append(f'- {READING_OFF}')
        elif reply_state == 'failed':
            lines.append('- Das Postfach ließ sich gerade nicht prüfen.')
        for item in replies:
            received = datetime.fromisoformat(item['received']).date() if item['received'] else None
            when = f', {_received_name(received, today)}' if received else ''
            lines.append(f"- {item['from']}: „{item['subject']}“{when}")
        if reply_state == 'ok' and mail['failed']:
            # Not "Nichts offen": a mailbox that did not answer may hold something.
            lines.append('- Ein Postfach ließ sich gerade nicht prüfen.')
        elif reply_state == 'ok' and not replies:
            lines.append('- Nichts offen.')
    if waiting:
        lines.append('Darauf wartest du noch:')
        for item in waiting:
            since = f" seit dem {item['since']:%d.%m.}" if item['since'] else ''
            if item['missing']:
                lines.append(f"- Keine Antwort von {item['sender']}, geprüft am {item['check']:%d.%m.}")
            else:
                check = f"{_day_name(item['check'].date(), today).lower()} um {item['check']:%H:%M}"
                lines.append(f"- Antwort von {item['sender']}{since}, Prüfung {check}")
    if calendar['truncated']:
        lines.append('Die Terminliste ist gekürzt.')
    return {
        'day': day.isoformat(),
        'timezone': tz,
        'text': '\n'.join(lines),
        'tasks': tasks,
        'events': events,
        'truncated': calendar['truncated'],
        'overlaps': [
            {'day': clash_day.isoformat(), 'first': pair['first']['summary'], 'second': pair['second']['summary']}
            for clash_day, pair in clashes
        ],
        'replies': {'state': reply_state, 'items': replies, 'failed': mail['failed']},
        'waiting': [
            {'sender': item['sender'], 'check': item['check'].isoformat(), 'missing': item['missing']}
            for item in waiting
        ],
    }
