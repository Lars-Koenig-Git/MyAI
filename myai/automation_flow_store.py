"""Automations in steps (Phase 8A): where a person's flows are kept, and the routes of the flow editor.

A flow has at most two versions: the ``active`` one that runs and a ``draft`` being edited. Editing touches only the
draft; „Einschalten“ (``activate``) checks it once more, also against the chains of all the person's active flows,
and makes it the active version with the next ``revision``. An import is always a new draft. The checks themselves
live in ``myai.automation_flow``. Only ``run_active_flow`` („Jetzt ausführen“) reads, asks a model and writes, all of it
through ``myai.automation_flow_runner``.
It also keeps the newest ``KEPT_SEEN_KEYS`` feed entries each flow has handled, so a second run takes only new ones.

``run_background`` starts what is due by itself (``run_due_flows``): schedules at their time on this device's clock
(weekly on the chosen weekday, monthly on the chosen day), feeds every ``every_minutes``, mails every ``MAIL_MINUTES``, and a flow that
follows another one after a real run of that one, unless that ended with „Nichts Neues“. A ``manual`` flow starts only
by hand. A time that passed while MyAI was closed is made up once; one that fell into „Alle anhalten“ is not.

Every query names the owner, a person has at most ``MAX_FLOWS`` flows, and the flows stay on this device (they are
not part of the device sync). ``forget_owner`` removes a deleted person's flows in the caller's transaction.
"""

import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime, time, timedelta, timezone
import json
import logging
import threading
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import Column, DateTime, Integer, String, Text, func, select, update

import myai.base.database as _database
from myai import run_states
from myai.automation_flow import (
    MAX_IMPORT_BYTES,
    FlowError,
    check_chains,
    describe_trigger,
    diff_flows,
    export_flow,
    import_flow,
    plan_flow,
    simulate_flow,
    validate_flow,
)
from myai.automation_flow_runner import GONE, NO_NEW, add_chat, default_adapters, look_for_news, run_flow
from myai.base.database import Base
from myai.engine.kept_steps import without_secrets
from myai.wall_time import at_wall_time

logger = logging.getLogger(__name__)

MAX_FLOWS = 50
MAX_SAMPLE_BYTES = 256 * 1024
MAX_SEEN_KEYS = 5000
MAX_KEY_CHARS = 64
KEPT_SEEN_KEYS = 500
MAIL_MINUTES = 15  # how often a mail trigger looks
POLL_SECONDS = 30
DEFAULT_TIME = '08:00'  # a schedule without a time
REASON_CHARS = 300
_WORKED = (run_states.SUCCEEDED, run_states.PARTIAL)
_ID_LENGTH = 36
_UNKNOWN = 'Diesen Ablauf gibt es nicht.'
_INVALID = 'Dieser Ablauf ist ungültig.'
_BROKEN = 'Der Lauf ist abgebrochen.'

_running = set()  # (owner, flow id) of the runs going on right now that may write
_running_lock = threading.Lock()

router = APIRouter(prefix='/api/myai/assistant/flows')


class AutomationFlow(Base):
    """One flow of one person. ``active`` and ``draft`` hold the checked flow as JSON; empty = that version is
    missing. ``revision`` rises with every „Einschalten“."""

    __tablename__ = 'myai_automation_flows'
    id = Column(String(_ID_LENGTH), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    active = Column(Text, nullable=False, default='')
    draft = Column(Text, nullable=False, default='')
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class AutomationFlowChat(Base):
    """The one chat a flow writes its results into; made with the first result."""

    __tablename__ = 'myai_automation_flow_chats'
    flow_id = Column(String(_ID_LENGTH), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=False)


class AutomationFlowSeen(Base):
    """One feed entry a flow has handled; ``id`` rises, so the oldest go first."""

    __tablename__ = 'myai_automation_flow_seen'
    id = Column(Integer, primary_key=True)
    owner = Column(String, nullable=False)
    flow_id = Column(String(_ID_LENGTH), nullable=False, index=True)
    entry_key = Column(String(MAX_KEY_CHARS), nullable=False)


class AutomationFlowRun(Base):
    """When a switched-on flow starts by itself next, and how its last real run ended. ``since`` is when its trigger
    was switched on, ``chain_depth`` how many flows led to its next start, ``day_runs`` its own starts on ``day``."""

    __tablename__ = 'myai_automation_flow_runs'
    flow_id = Column(String(_ID_LENGTH), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    since = Column(DateTime, nullable=False)
    next_run_at = Column(DateTime, index=True)
    chain_depth = Column(Integer, nullable=False, default=0)
    day = Column(String(10), nullable=False, default='')
    day_runs = Column(Integer, nullable=False, default=0)
    last_run_at = Column(DateTime)
    last_state = Column(String(20), nullable=False, default='')
    last_outcome = Column(String(20), nullable=False, default='')
    last_reason = Column(String(REASON_CHARS), nullable=False, default='')


_MODELS = (AutomationFlow, AutomationFlowChat, AutomationFlowSeen, AutomationFlowRun)


def init_store(db):
    for model in _MODELS:
        model.__table__.create(db.connection(), checkfirst=True)


def forget_owner(db, owner):
    """A deleted person's flows, in the caller's transaction."""
    for model in _MODELS:
        db.query(model).filter(model.owner == owner).delete(synchronize_session=False)


def _db():
    return _database.SessionLocal()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _lock(db):
    """Hold the database for this transaction, so the count and the chains read here stay as they are until the
    commit. It has to be the first statement; the write itself matches no row."""
    db.execute(update(AutomationFlow).where(AutomationFlow.id == '').values(revision=1))


def _refuse(error):
    raise HTTPException(422, str(error)) from None


def _checked(raw, revision):
    """The flow as a checked draft with this revision, small enough to export again later."""
    try:
        flow = validate_flow(raw)
    except FlowError as error:
        _refuse(error)
    except (TypeError, AttributeError, KeyError, RecursionError):
        _refuse(_INVALID)
    flow['state'] = 'draft'
    flow['revision'] = revision
    if len(_dump(flow).encode('utf-8')) > MAX_IMPORT_BYTES:
        _refuse('Der Ablauf ist zu groß (höchstens 64 KB).')
    return flow


def _dump(flow):
    return json.dumps(flow, ensure_ascii=False, separators=(',', ':'))


def _load(text):
    return json.loads(text) if text else None


def _moment(value):
    return value.replace(tzinfo=timezone.utc).isoformat()


def _times(run):
    """When a flow starts by itself next, and its last real run; both ``None`` where there is none."""
    last = None
    if run is not None and run.last_run_at is not None:
        last = {
            'at': _moment(run.last_run_at),
            'state': run.last_state,
            'outcome': run.last_outcome,
            'reason': run.last_reason,
        }
    upcoming = _moment(run.next_run_at) if run is not None and run.next_run_at is not None else None
    return {'next_run_at': upcoming, 'last_run': last}


def _view(db, row):
    return {
        'id': row.id,
        'active': _load(row.active),
        'draft': _load(row.draft),
        'revision': row.revision,
        'updated_at': _moment(row.updated_at),
        **_times(db.get(AutomationFlowRun, row.id)),
    }


def _summary(row, run):
    flow = _load(row.draft or row.active)
    return {
        'id': row.id,
        'name': flow['name'],
        'state': 'active' if row.active else 'draft',
        'revision': row.revision,
        'has_draft': bool(row.draft),
        'trigger_summary': describe_trigger(flow['trigger']),
        'step_count': len(flow['steps']),
        'updated_at': _moment(row.updated_at),
        **_times(run),
    }


def _row(db, owner, flow_id):
    row = db.execute(
        select(AutomationFlow).where(AutomationFlow.id == flow_id, AutomationFlow.owner == owner)
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, _UNKNOWN)
    return row


def _count(db, owner):
    return db.execute(select(func.count()).select_from(AutomationFlow).where(AutomationFlow.owner == owner)).scalar()


def list_flows(owner):
    with _db() as db:
        rows = db.execute(
            select(AutomationFlow, AutomationFlowRun)
            .outerjoin(AutomationFlowRun, AutomationFlowRun.flow_id == AutomationFlow.id)
            .where(AutomationFlow.owner == owner)
            .order_by(AutomationFlow.updated_at.desc(), AutomationFlow.id)
        )
        return [_summary(row, run) for row, run in rows]


def read_flow(owner, flow_id):
    with _db() as db:
        return _view(db, _row(db, owner, flow_id))


def create_flow(owner, draft):
    """A new flow with only a draft (``draft`` is already checked)."""
    with _db() as db, db.begin():
        _lock(db)
        if _count(db, owner) >= MAX_FLOWS:
            raise HTTPException(409, f'Du hast schon {MAX_FLOWS} Abläufe. Lösche zuerst einen, den du nicht brauchst.')
        now = _now()
        row = AutomationFlow(
            id=str(uuid.uuid4()), owner=owner, active='', draft=_dump(draft), revision=1, created_at=now, updated_at=now
        )
        db.add(row)
        db.flush()
        return _view(db, row)


def save_draft(owner, flow_id, raw):
    with _db() as db, db.begin():
        _lock(db)
        row = _row(db, owner, flow_id)
        row.draft = _dump(_checked(raw, row.revision))
        row.updated_at = _now()
        return _view(db, row)


def activate(owner, flow_id):
    with _db() as db, db.begin():
        _lock(db)
        row = _row(db, owner, flow_id)
        if not row.draft:
            raise HTTPException(409, 'Es gibt keine Änderungen zum Einschalten.')
        flow = _checked(_load(row.draft), row.revision + 1)
        others = db.execute(
            select(AutomationFlow.id, AutomationFlow.active).where(
                AutomationFlow.owner == owner, AutomationFlow.active != '', AutomationFlow.id != row.id
            )
        ).all()
        try:
            check_chains({**{other_id: _load(active) for other_id, active in others}, row.id: flow})
        except FlowError as error:
            _refuse(error)
        flow['state'] = 'active'
        before = _load(row.active)
        run = db.get(AutomationFlowRun, row.id)
        if run is None or before is None or before['trigger'] != flow['trigger']:
            # Only a changed trigger starts anew; other changes do not put the next start off.
            now = _now()
            run = run or AutomationFlowRun(flow_id=row.id, owner=owner)
            run.since, run.next_run_at, run.chain_depth = now, _next_start(flow['trigger'], now), 0
            db.add(run)
        row.active, row.draft = _dump(flow), ''
        row.revision += 1
        row.updated_at = _now()
        return _view(db, row)


def discard_draft(owner, flow_id):
    with _db() as db, db.begin():
        _lock(db)
        row = _row(db, owner, flow_id)
        if not row.active:
            raise HTTPException(409, 'Dieser Ablauf war noch nie eingeschaltet. Lösche ihn stattdessen.')
        if row.draft:
            row.draft = ''
            row.updated_at = _now()
        return _view(db, row)


def delete_flow(owner, flow_id):
    with _db() as db, db.begin():
        db.delete(_row(db, owner, flow_id))
        db.query(AutomationFlowChat).filter_by(flow_id=flow_id).delete(synchronize_session=False)
        db.query(AutomationFlowSeen).filter_by(owner=owner, flow_id=flow_id).delete(synchronize_session=False)
        db.query(AutomationFlowRun).filter_by(owner=owner, flow_id=flow_id).delete(synchronize_session=False)


def flow_changes(owner, flow_id):
    """What „Einschalten“ would change; for a flow that never ran, what it would do."""
    row = _row_read(owner, flow_id)
    if not row.draft:
        return []
    draft = _load(row.draft)
    if not row.active:
        name = f'„{draft["name"]}“' if draft['name'] else 'ohne Namen'
        count = len(draft['steps'])
        steps = '1 Schritt' if count == 1 else f'{count} Schritte'
        return [f'Neuer Ablauf {name}: {steps}, startet {describe_trigger(draft["trigger"])}.']
    return diff_flows(_load(row.active), draft)


def _row_read(owner, flow_id):
    with _db() as db:
        row = _row(db, owner, flow_id)
        db.expunge(row)
        return row


def _current(owner, flow_id):
    row = _row_read(owner, flow_id)
    return _load(row.draft or row.active)


def simulate(owner, flow_id, sample):
    if sample is not None and len(_dump(sample).encode('utf-8')) > MAX_SAMPLE_BYTES:
        _refuse('Die Testdaten sind zu groß (höchstens 256 KB).')
    flow = _current(owner, flow_id)
    try:
        trace = simulate_flow(flow, sample)
    except FlowError as error:
        _refuse(error)
    except (TypeError, AttributeError, KeyError, RecursionError):
        _refuse('Mit diesen Testdaten kann der Testlauf nicht laufen.')
    ran = sum(1 for entry in trace if entry['status'] == 'ran')
    skipped = len(trace) - ran
    summary = f'{ran} von {len(trace)} Schritten liefen'
    summary += f', {skipped} übersprungen.' if skipped else '.'
    return {'trace': trace, 'summary': f'{summary} Nichts gelesen, nichts geschrieben.'}


def _chat(owner, flow_id, name, still_there):
    """The flow's own chat; made again when the person deleted it or put it into the trash. ``still_there(db)`` is asked
    under the lock right before a new one is made, so a deleted account keeps no empty chat."""
    from myai.base.database import Session
    from myai.trash import chat_in_trash

    with _db() as db, db.begin():
        _lock(db)
        _row(db, owner, flow_id)
        kept = db.get(AutomationFlowChat, flow_id)
        if kept is not None:
            there = db.query(Session.id).filter_by(id=kept.session_id, owner=owner).first()
            if there and not chat_in_trash(db, kept.session_id):
                return kept.session_id
        if still_there(db) is not True:
            raise PermissionError(GONE)
        session_id = add_chat(db, owner, name)
        db.merge(AutomationFlowChat(flow_id=flow_id, owner=owner, session_id=session_id))
        return session_id


def _seen_keys(owner, flow_id):
    with _db() as db:
        kept = select(AutomationFlowSeen.entry_key).where(
            AutomationFlowSeen.owner == owner, AutomationFlowSeen.flow_id == flow_id
        )
        return list(db.execute(kept).scalars())


def _keep_seen(owner, flow_id, keys):
    """Remember what a run has handled; nothing for a flow deleted meanwhile."""
    with _db() as db, db.begin():
        _lock(db)
        there = select(AutomationFlow.id).where(AutomationFlow.id == flow_id, AutomationFlow.owner == owner)
        if db.execute(there).first() is None:
            return
        of_flow = (AutomationFlowSeen.owner == owner, AutomationFlowSeen.flow_id == flow_id)
        known = set(db.execute(select(AutomationFlowSeen.entry_key).where(*of_flow)).scalars())
        db.add_all(
            AutomationFlowSeen(owner=owner, flow_id=flow_id, entry_key=key)
            for key in dict.fromkeys(keys)
            if key not in known
        )
        db.flush()
        newest = select(AutomationFlowSeen.id).where(*of_flow).order_by(AutomationFlowSeen.id.desc())
        db.query(AutomationFlowSeen).filter(
            *of_flow, AutomationFlowSeen.id.not_in(newest.limit(KEPT_SEEN_KEYS))
        ).delete(synchronize_session=False)


@contextmanager
def _only_run(owner, flow_id):
    """One run of a flow at a time, so two clicks never pay for or write the same thing twice; 409 for the second."""
    key = (owner, flow_id)
    with _running_lock:
        if key in _running:
            raise HTTPException(409, 'Dieser Ablauf läuft gerade schon.')
        _running.add(key)
    try:
        yield
    finally:
        with _running_lock:
            _running.discard(key)


def _is_active(owner, flow_id, db=None):
    if db is None:
        with _db() as own:
            return _is_active(owner, flow_id, own)
    there = select(AutomationFlow.id).where(
        AutomationFlow.id == flow_id, AutomationFlow.owner == owner, AutomationFlow.active != ''
    )
    return db.execute(there).first() is not None


def run_active_flow(
    owner,
    flow_id,
    *,
    dry_run=False,
    trigger_input=None,
    seen_keys=None,
    model=None,
    documents_allowed=False,
    account_exists=False,
    automatic=False,
    chain_depth=0,
):
    """Run the switched-on version once and give its trace (``run_flow``), free of passwords and keys.

    A draft never runs: 404 without the flow, 409 when it was never switched on or is running already. A test run
    (``dry_run``) writes nothing and neither waits for a real run nor holds one up; a summary in it costs all the same.

    Without ``seen_keys`` a run skips the feed entries kept for this flow. A real run that succeeded, at least in
    part, keeps its new ones; a test run keeps none. How a real run ended stays with the flow (``last_run``).

    ``automatic`` is a start by the flow's trigger: a feed or mail trigger looks first and starts the steps only for
    something new, handed to them as ``{{trigger.…}}``. ``chain_depth`` as in ``run_flow``.

    ``documents_allowed`` and ``model`` as in ``default_adapters``. ``account_exists`` is a bool or a callable asked
    before every use of documents and every output, together with whether the flow is still switched on: without a clear
    yes the run uses no documents and writes nothing."""
    from myai.schedules import running

    def still_there(db=None):
        try:
            account = account_exists() if callable(account_exists) else account_exists
            return account is True and _is_active(owner, flow_id, db)
        except Exception:  # noqa: BLE001 - unknown means no
            return False

    def may_use_documents():
        # The account comes last: one deleted while its right is read would show the default rights.
        allowed = documents_allowed() if callable(documents_allowed) else documents_allowed
        return allowed is True and still_there()

    with nullcontext() if dry_run else _only_run(owner, flow_id):
        flow = _load(_row_read(owner, flow_id).active)
        if flow is None:
            raise HTTPException(409, 'Schalte den Ablauf zuerst ein.')
        name = flow['name'] or 'Ablauf'
        adapters = default_adapters(
            owner,
            documents_allowed=may_use_documents,
            model=model,
            name=name,
            chat=lambda: _chat(owner, flow_id, name, still_there),
            still_there=still_there,
        )
        if seen_keys is None:
            seen_keys = _seen_keys(owner, flow_id)
        look, news = automatic and flow['trigger']['kind'] in ('feed', 'mail'), []
        token = running.set(flow_id)  # the model's cost counts for this automation, and so under the monthly cap
        try:
            if look:
                result, trigger_input, news = _look(owner, flow_id, flow, adapters, seen_keys)
            if not look or trigger_input is not None:
                result = run_flow(
                    owner,
                    flow,
                    adapters=adapters,
                    trigger_input=trigger_input,
                    seen_keys=seen_keys,
                    chain_depth=chain_depth,
                    dry_run=dry_run,
                )
        except Exception:
            if not dry_run:
                broken = {'state': run_states.FAILED, 'outcome': run_states.NOTHING, 'reason': _BROKEN}
                _note_end(owner, flow_id, broken, automatic, chain_depth)
            raise
        finally:
            running.reset(token)
        if not dry_run:
            if result.get('state') in _WORKED:
                # A feed the steps read themselves keeps what they took: with a small limit the rest comes next time.
                read = look and _read_by_steps(flow, result)
                if keys := [*result.get('new_keys', ()), *(() if read else news)]:
                    _keep_seen(owner, flow_id, keys)
            _note_end(owner, flow_id, result, automatic, chain_depth)
        return result


def _look(owner, flow_id, flow, adapters, seen_keys):
    with _db() as db:
        since = db.get(AutomationFlowRun, flow_id).since.replace(tzinfo=timezone.utc)
    seconds = flow['limits']['step_timeout_seconds']
    return look_for_news(owner, flow['trigger'], adapters=adapters, seen_keys=seen_keys, since=since, seconds=seconds)


def _read_by_steps(flow, result):
    """Whether a step of this run read the trigger's own feed."""
    ran = {entry['id'] for entry in result['steps'] if entry['state'] == run_states.SUCCEEDED}
    url = flow['trigger'].get('url')
    return url is not None and any(step['id'] in ran and step.get('url') == url for step in flow['steps'])


def _note_end(owner, flow_id, result, automatic, chain_depth):
    """Keep how a real run ended and let the flows that follow this one start, unless it found nothing new;
    nothing for a flow deleted meanwhile."""
    with _db() as db, db.begin():
        _lock(db)
        run = db.get(AutomationFlowRun, flow_id)
        if run is None or run.owner != owner:
            return
        now = _now()
        run.last_run_at = now
        run.last_state, run.last_outcome = result.get('state', ''), result.get('outcome', '')
        run.last_reason = without_secrets(str(result.get('reason') or ''))[:REASON_CHARS]
        if automatic and run.last_reason != NO_NEW:  # a look that found nothing is not one of the day's runs
            today = _today(now).isoformat()
            run.day, run.day_runs = today, (run.day_runs if run.day == today else 0) + 1
        if run.last_state not in _WORKED or run.last_reason == NO_NEW:
            return
        others = db.execute(
            select(AutomationFlow.active, AutomationFlowRun)
            .join(AutomationFlowRun, AutomationFlowRun.flow_id == AutomationFlow.id)
            .where(AutomationFlow.owner == owner, AutomationFlow.active != '')
        )
        for active, other in others:
            trigger = _load(active)['trigger']
            if trigger['kind'] == 'automation_finished' and trigger['automation'] == flow_id:
                other.next_run_at, other.chain_depth = now, chain_depth + 1


# ---------------------------------------------------------------- Starting by itself


def _today(now):
    """The day on this device's clock."""
    return now.replace(tzinfo=timezone.utc).astimezone().date()


def _next_start(trigger, after):
    """When this trigger starts next after ``after`` (both UTC without zone); ``None`` when no time does it."""
    kind = trigger['kind']
    if kind == 'feed':
        return after + timedelta(minutes=trigger['every_minutes'])
    if kind == 'mail':
        return after + timedelta(minutes=MAIL_MINUTES)
    if kind != 'schedule':
        return None
    repeat, start = trigger['repeat'], after.replace(tzinfo=timezone.utc)
    if repeat == 'hourly':
        minute = time.fromisoformat(trigger.get('time', '00:00')).minute
        slot = start.astimezone().replace(minute=minute, second=0, microsecond=0)
        slot += timedelta(hours=slot <= start)
        return slot.astimezone(timezone.utc).replace(tzinfo=None)
    fits = {
        'daily': lambda day: True,
        'weekdays': lambda day: day.weekday() < 5,
        'weekly': lambda day: day.weekday() == trigger.get('weekday', 0),
        'monthly': lambda day: day.day == trigger.get('day', 1),
    }[repeat]
    at, first = time.fromisoformat(trigger.get('time', DEFAULT_TIME)), start.astimezone().date()
    for day in (first + timedelta(days=offset) for offset in range(33)):
        # Without a zone the wall time is this device's, with its summer time.
        slot = at_wall_time(day, at, None) if fits(day) else None
        if slot is not None and slot > start:
            return slot.replace(tzinfo=None)
    return None


_DUE = (AutomationFlow.active != '', AutomationFlowRun.next_run_at.is_not(None))


def _claim_due(owner, flow_id, now, held):
    """Move a due flow on to its next time before it runs, so a crash never repeats it. Gives the ``chain_depth`` to run
    it with, or ``None`` when it does not run: ``held`` by „Alle anhalten“, over its runs a day, or no longer due."""
    with _db() as db, db.begin():
        _lock(db)
        found = db.execute(
            select(AutomationFlow.active, AutomationFlowRun)
            .join(AutomationFlowRun, AutomationFlowRun.flow_id == AutomationFlow.id)
            .where(
                AutomationFlow.id == flow_id, AutomationFlow.owner == owner, *_DUE, AutomationFlowRun.next_run_at <= now
            )
        ).first()
        if found is None:
            return None
        flow, run = _load(found[0]), found[1]
        today, depth = _today(now), run.chain_depth
        full = run.day == today.isoformat() and run.day_runs >= flow['limits']['max_runs_per_day']
        after = now
        if full and not held:
            midnight = at_wall_time(today + timedelta(days=1), time(), None)
            after = midnight.replace(tzinfo=None) - timedelta(seconds=1)
        run.next_run_at, run.chain_depth = _next_start(flow['trigger'], after), 0
        return None if held or full else depth


def _app():
    from myai.app.application import app

    return app


def run_due_flows(*, now=None, limit=10):
    """Run the switched-on flows whose time has come, the longest waiting first and at most ``limit``; gives
    ``{'flow_id', 'state', 'outcome', 'reason'}`` for each that ran. ``now`` is a time with zone, default the present.

    Whether the account exists and may use documents comes from MyAI's accounts, asked again at every use; without a
    clear yes nothing runs. A flow running by hand right now is left to that run."""
    from myai.automation_pause import paused

    now = now.astimezone(timezone.utc).replace(tzinfo=None) if now is not None else _now()
    with _db() as db:
        due = db.execute(
            select(AutomationFlow.owner, AutomationFlow.id)
            .join(AutomationFlowRun, AutomationFlowRun.flow_id == AutomationFlow.id)
            .where(*_DUE, AutomationFlowRun.next_run_at <= now)
            .order_by(AutomationFlowRun.next_run_at, AutomationFlow.id)
        ).all()
    ran = []
    for owner, flow_id in due:
        if len(ran) >= limit:
            break
        try:
            if not _account_exists(_app(), owner):
                continue
        except Exception:  # noqa: BLE001 - unknown means no
            continue
        depth = _claim_due(owner, flow_id, now, paused(owner))
        if depth is None:
            continue
        try:
            result = run_active_flow(
                owner,
                flow_id,
                documents_allowed=lambda owner=owner: _documents_right(_app(), owner),
                account_exists=lambda owner=owner: _account_exists(_app(), owner),
                automatic=True,
                chain_depth=depth,
            )
        except HTTPException:
            continue  # running by hand, switched off or deleted just now
        except Exception:  # noqa: BLE001 - noted with the flow; the others still run
            logger.warning('Ein Ablauf ist von selbst gestartet und abgebrochen.', exc_info=True)
            result = {'state': run_states.FAILED, 'outcome': run_states.NOTHING, 'reason': _BROKEN}
        ran.append({'flow_id': flow_id, **{key: result[key] for key in ('state', 'outcome', 'reason')}})
    return ran


async def run_background(stop_event=None):
    """Start what is due until ``stop_event`` is set or the task is cancelled; a backup waits for a run and the runs
    for a backup."""
    from myai.app.backup_gate import BackupBusy, gate

    stop = stop_event or asyncio.Event()
    while not stop.is_set():
        try:
            ran = True
            while ran and not stop.is_set():
                with gate.request():
                    ran = await asyncio.to_thread(run_due_flows, limit=1)
        except BackupBusy:
            pass
        except Exception:  # noqa: BLE001 - the next look tries again
            logger.warning('Abläufe konnten diesmal nicht geprüft werden.', exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            continue


def _account_exists(app, owner):
    return owner in app.state.auth_manager.users


def _documents_right(app, owner):
    """Whether the account may use documents right now; only a clear yes counts. A deleted account shows the default
    rights here, so this counts only together with ``_account_exists``."""
    return app.state.auth_manager.get_privileges(owner)['can_use_documents'] is True


def export(owner, flow_id):
    try:
        return export_flow(_current(owner, flow_id))
    except FlowError as error:
        _refuse(error)


def preview(raw):
    """Check a flow without saving it; every problem is an answer, never a failure."""
    try:
        flow = validate_flow(raw)
        order = list(plan_flow(flow).order)
        return {'valid': True, 'errors': [], 'order': order, 'trigger_summary': describe_trigger(flow['trigger'])}
    except FlowError as error:
        message = str(error)
    except Exception:
        logger.warning('Ein Ablauf ließ sich nicht prüfen.', exc_info=True)
        message = _INVALID
    return {'valid': False, 'errors': [message], 'order': [], 'trigger_summary': ''}


# ---------------------------------------------------------------- Routes


def _owner(request: Request):
    from myai.assistant import _owner as owner_of

    return owner_of(request)


FlowId = Annotated[str, Path(min_length=1, max_length=_ID_LENGTH)]


class FlowInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    flow: dict


class SimulateInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sample: dict | None = None


class RunInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    dry_run: StrictBool = False
    trigger_input: dict | None = None
    seen_keys: list[StrictStr] | None = None


class ImportInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: StrictStr = Field(alias='json', max_length=4 * MAX_IMPORT_BYTES)


@router.get('')
def list_route(owner=Depends(_owner)):
    return {'flows': list_flows(owner)}


@router.post('', status_code=201)
def create_route(body: FlowInput, owner=Depends(_owner)):
    return create_flow(owner, _checked(body.flow, 1))


@router.post('/import', status_code=201)
def import_route(body: ImportInput, owner=Depends(_owner)):
    try:
        flow = import_flow(body.text)
    except FlowError as error:
        _refuse(error)
    return create_flow(owner, _checked(flow, 1))


@router.post('/preview')
def preview_route(body: FlowInput, owner=Depends(_owner)):
    return preview(body.flow)


@router.get('/{flow_id}')
def read_route(flow_id: FlowId, owner=Depends(_owner)):
    return read_flow(owner, flow_id)


@router.put('/{flow_id}/draft')
def draft_route(body: FlowInput, flow_id: FlowId, owner=Depends(_owner)):
    return save_draft(owner, flow_id, body.flow)


@router.post('/{flow_id}/activate')
def activate_route(flow_id: FlowId, owner=Depends(_owner)):
    return activate(owner, flow_id)


@router.post('/{flow_id}/discard-draft')
def discard_route(flow_id: FlowId, owner=Depends(_owner)):
    return discard_draft(owner, flow_id)


@router.delete('/{flow_id}')
def delete_route(flow_id: FlowId, owner=Depends(_owner)):
    delete_flow(owner, flow_id)
    return {'deleted': True}


@router.get('/{flow_id}/diff')
def diff_route(flow_id: FlowId, owner=Depends(_owner)):
    return {'changes': flow_changes(owner, flow_id)}


@router.post('/{flow_id}/simulate')
def simulate_route(flow_id: FlowId, body: SimulateInput | None = None, owner=Depends(_owner)):
    return simulate(owner, flow_id, body.sample if body else None)


@router.post('/{flow_id}/run')
def run_route(request: Request, flow_id: FlowId, body: RunInput | None = None, owner=Depends(_owner)):
    body = body or RunInput()
    try:
        size = len(_dump(body.trigger_input).encode('utf-8'))
    except (UnicodeError, RecursionError):
        _refuse('Die Startdaten sind nicht lesbar.')
    if size > MAX_SAMPLE_BYTES:
        _refuse('Die Startdaten sind zu groß (höchstens 256 KB).')
    given = body.seen_keys or []
    if len(given) > MAX_SEEN_KEYS or any(len(key) > MAX_KEY_CHARS for key in given):
        _refuse('Die Liste der schon gesehenen Einträge ist zu groß.')
    return run_active_flow(
        owner,
        flow_id,
        dry_run=body.dry_run,
        trigger_input=body.trigger_input,
        seen_keys=body.seen_keys,
        # Asked again at every step; without accounts or with an unreadable one it fails, which counts as no.
        documents_allowed=lambda: _documents_right(request.app, owner),
        account_exists=lambda: _account_exists(request.app, owner),
    )


@router.get('/{flow_id}/export')
def export_route(flow_id: FlowId, owner=Depends(_owner)):
    return {'json': export(owner, flow_id)}
