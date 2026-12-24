"""The empty chat: first the three steps of setting up, afterwards the day at a glance.

One request on opening MyAI. It reads only what is stored or already loaded (no mailbox, no cost), waits for no model and
writes nothing; the local memory search gets ready in the background; only the person's own tap on a step changes something.
"""

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import SQLAlchemyError

from myai import mail_unanswered, mail_watch, memory_recall, run_states, schedule_runs
from myai.api import prefs_routes
from myai.api.calendar_routes import read_calendar_events
from myai.assistant import _owner
from myai.base.database import CalendarCal, SessionLocal
from myai.briefing import _bounds, _local, _mailboxes, _open_tasks
from myai.engine.user_time import resolve_user_timezone
from myai.schedules import Schedule

router = APIRouter(prefix='/api/myai/assistant/start')
logger = logging.getLogger(__name__)

PREF = 'myai_setup'
MODEL, CONNECT, WATCH = 'model', 'connect', 'watch'
STEPS = (MODEL, CONNECT, WATCH)
BRIEFING_AT = '07:00'
EVENTS, MAILS, TASKS, FOUND = 8, 3, 3, 3
# How many lines the page shows before „Mehr“ (myaiStart.js).
SHOWN = 5
# A result of an automation counts as news for this long.
FRESH = timedelta(hours=24)
_NEWS = (run_states.RESULT, run_states.REPLY_FOUND, run_states.MAIL_FOUND)


# ---- the three steps ----


def _passed(owner):
    stored = prefs_routes._load_for_user(owner).get(PREF)
    return [step for step in STEPS if isinstance(stored, list) and step in stored]


def _has_model(owner):
    from myai.self_report import _models

    return bool(_models(owner))


def _has_calendar(owner):
    with SessionLocal() as db:
        return (
            db.query(CalendarCal.id).filter(CalendarCal.owner == owner, CalendarCal.source != 'local').first()
            is not None
        )


def setup_state(owner):
    """The step to show, or None once every step is done or skipped."""
    passed = _passed(owner)
    open_steps = [step for step in STEPS if step not in passed]
    # A model that is there already needs no step of its own.
    if open_steps[:1] == [MODEL] and _has_model(owner):
        open_steps = open_steps[1:]
    if not open_steps:
        return None
    state = {'step': open_steps[0], 'number': STEPS.index(open_steps[0]) + 1, 'of': len(STEPS)}
    if state['step'] == CONNECT:
        state.update(mailbox=bool(_mailboxes(owner)), calendar=_has_calendar(owner))
    return state


def watch_on(owner, timezone_name):
    """„Ja, pass für mich auf“: switches on what watches for the person at no cost.

    This is the place where further watchers are switched on: the mail watcher (without a model) and the morning
    briefing.
    """
    mail_watch.change(owner, enabled=True)
    from myai.app.briefing_schedule import BriefingSchedule, ScheduleInput, save_schedule

    with SessionLocal() as db:
        row = db.get(BriefingSchedule, owner)
        if row is not None and row.enabled:
            return  # planned already, at a time of their own
    save_schedule(
        ScheduleInput(enabled=True, local_time=BRIEFING_AT, timezone=timezone_name, desktop_notice=True), owner
    )


def _default_place(request):
    """A new, empty MyAI keeps files in the usual folder („Dokumente/MyAI“) without a question; Settings change it.

    Returns how the folder is shown, or None where nothing was done: a place is chosen, not this PC, or the choice
    is the person's own (files are there already, a protected profile would lose its protection for them, or the
    folder belongs to another MyAI).
    """
    from myai.app import brain_json
    from myai.library import folders, move, place, routes

    try:
        if place.chosen() or not routes._here(request) or move.running() or brain_json.active():
            return None
        if move.plan(routes._handler(request)):
            return None
        offer = place.suggestions()[0]
        if place.adoptable(Path(offer['path'])):
            return None
        move.start(routes._handler(request), folder=offer['path'])
        return offer['display']
    except (folders.FolderRefused, OSError, HTTPException):
        logger.info('Der übliche Ordner ließ sich nicht einrichten.', exc_info=True)
        return None


# ---- the day ----


def _event_items(owner, zone, now):
    day = now.astimezone(zone).date()
    start, end, utc_start, utc_end = _bounds(day, zone)
    with SessionLocal() as db:
        events = read_calendar_events(db, owner, start, end, utc_start=utc_start, utc_end=utc_end)['events']
    local_now = now.astimezone(zone).replace(tzinfo=None)
    items = []
    for event in events:
        if not event['all_day'] and _local(event['dtend'], zone) <= local_now:
            continue  # over
        begins = None if event['all_day'] else _local(event['dtstart'], zone)
        items.append(
            {
                'kind': 'event',
                'title': event['summary'],
                'detail': 'ganztägig' if begins is None else f'{begins:%H:%M} Uhr',
                'target': {'type': 'calendar'},
            }
        )
    items.sort(key=lambda item: (item['detail'] != 'ganztägig', item['detail']))
    return items[:EVENTS]


def _mail_items(owner, now):
    from myai.mail_accounts import mail_reading_allowed

    accounts = [account for account, _ in _mailboxes(owner)]
    if not accounts or not mail_reading_allowed(owner):
        return []
    return [
        {
            'kind': 'mail',
            'title': mail['subject'],
            'detail': mail['name'],
            'target': {'type': 'mail', 'account': mail['account'], 'message': mail['id']},
        }
        for mail in mail_unanswered.recent(owner, accounts, now)[:MAILS]
    ]


def _task_items(owner, zone, now):
    today = now.astimezone(zone).date().isoformat()
    with SessionLocal() as db:
        due = [task for task in _open_tasks(db, owner) if (task['due_date'] or '9999')[:10] <= today]
    # Due today first, then the ones that became due most recently.
    due.sort(key=lambda task: task['due_date'][:10], reverse=True)
    items = []
    for task in due[:TASKS]:
        day = task['due_date'][:10]
        items.append(
            {
                'kind': 'task',
                'title': task['title'] or 'To-do',
                'detail': 'heute fällig' if day == today else f'fällig seit {day[8:10]}.{day[5:7]}.',
                'target': {'type': 'task', 'id': task['id']},
            }
        )
    if len(due) > TASKS:
        items.append(
            {
                'kind': 'task',
                'title': f'{len(due) - TASKS} weitere fällige To-dos',
                'detail': '',
                'target': {'type': 'tasks'},
            }
        )
    return items


def _watch_items(owner, zone, now):
    """What the mail watcher found: who, what, until when, how much."""
    from myai.mail_accounts import mail_reading_allowed

    if not mail_reading_allowed(owner):
        return []
    try:
        found = mail_watch.findings(owner, now, today=now.astimezone(zone).date())
    except SQLAlchemyError:
        logger.debug('Funde des Aufpassers nicht lesbar.', exc_info=True)
        return []
    return [
        {
            'kind': 'found',
            'title': f'{item["headline"]} · {item["who"]}',
            'detail': ' · '.join(part for part in (item['day'], item['amount'], item['about']) if part),
            'target': {'type': 'mail', 'account': item['account'], 'message': item['message']},
            'finding': item['id'],
        }
        for item in found
    ]


def _found_items(owner, now):
    since = (now - FRESH).astimezone(timezone.utc).replace(tzinfo=None)
    found = []
    try:
        with SessionLocal() as db:
            for row in db.query(Schedule).filter_by(owner=owner):
                run = schedule_runs.latest(db, row.id)
                if (
                    run is None
                    or run.state not in (run_states.SUCCEEDED, run_states.PARTIAL)
                    or run.outcome not in _NEWS
                    or run.ended_at is None
                    or run.ended_at < since
                ):
                    continue
                target = {'type': 'automation', 'schedule_id': row.id, 'session_id': run.session_id}
                found.append(
                    (run.ended_at, {'kind': 'found', 'title': row.title, 'detail': run.result, 'target': target})
                )
    except SQLAlchemyError:
        logger.debug('Funde der Automationen nicht lesbar.', exc_info=True)
    return [item for _, item in sorted(found, key=lambda pair: pair[0], reverse=True)][:FOUND]


def day_items(owner, zone, now):
    """All lines of the day. The first ones hold something of every kind, kept together; the rest follow."""
    groups = [
        (_event_items(owner, zone, now), 2),
        (_mail_items(owner, now), 1),
        (_task_items(owner, zone, now), 1),
        ((_watch_items(owner, zone, now) + _found_items(owner, now))[:FOUND], 1),
    ]
    shares = [share for _, share in groups]
    spare = SHOWN - sum(min(share, len(items)) for items, share in groups)
    # A kind with nothing to say leaves its place to the others, in the same order.
    for index, (items, _) in enumerate(groups):
        more = max(0, min(spare, len(items) - shares[index]))
        shares[index] += more
        spare -= more
    first = [item for (items, _), share in zip(groups, shares) for item in items[:share]]
    return first + [item for (items, _), share in zip(groups, shares) for item in items[share:]]


# ---- routes ----


def _zone(name):
    try:
        return resolve_user_timezone(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, 'Die Gerätezeitzone wird nicht erkannt.') from None


@router.get('')
def read_start(request: Request, tz: str = Query('Europe/Berlin', max_length=64), owner=Depends(_owner)):
    zone = _zone(tz)
    memory_recall.prepare(owner)
    setup = setup_state(owner)
    if setup:
        return {'setup': setup, 'day': None}
    items = day_items(owner, zone, datetime.now(timezone.utc))
    waiting = False
    if not items:
        from myai.waiting_for_you import waiting_items

        waiting = bool(waiting_items(owner, learning=False))
    return {'setup': None, 'day': {'items': items, 'waiting': waiting}}


class Step(BaseModel):
    model_config = ConfigDict(extra='forbid')
    step: str = Field(pattern=f'^({"|".join(STEPS)})$')
    watch: StrictBool = False
    timezone: str = Field('Europe/Berlin', max_length=64)


@router.post('/step')
def pass_step(body: Step, request: Request, owner=Depends(_owner)):
    """The person finished or skipped a step; „watch“ is their yes to the last one."""
    _zone(body.timezone)
    if body.step == WATCH and body.watch:
        watch_on(owner, body.timezone)

    def add(prefs):
        passed = {step for step in prefs.get(PREF) or () if step in STEPS} | {body.step}
        if _has_model(owner):
            passed.add(MODEL)
        prefs[PREF] = [step for step in STEPS if step in passed]

    prefs_routes._update_for_user(owner, add, inherit_legacy=False)
    return {'setup': setup_state(owner), 'files': _default_place(request)}
