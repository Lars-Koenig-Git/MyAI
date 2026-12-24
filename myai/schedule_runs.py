"""The runs of the automations: who holds a run, how far it got and how it ended (``myai.schedules``).

A run is reserved in the database before anything starts. The index allows one run at a time per automation, so
„Jetzt ausführen“ and the planner never start the same one twice. The run remembers the revision of the automation it
was reserved for. Whoever reserves, changes, pauses or deletes takes the database first (``lock``) and reads the
automation only then, so nobody reserves a plan that was changed a moment ago. Whatever a run writes, it writes through
``hold``: the first statement of that transaction claims the run and checks that the automation still exists in this
revision, so a changed or deleted automation never gets an old result. That holds for its answer in the chat too
(``fence``). ``holder`` names the process: after a crash the next start finds what was left behind (``orphans``).

Three things are kept apart: the check of the places (``source_mark``), the result (``message_id``, its text stays in
the chat) and the output into the document (``delivery``). A missing output is made up without asking the model again.
"""

from contextvars import ContextVar
import uuid

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, delete, or_, text as sql_text, update
from sqlalchemy.exc import IntegrityError

from myai.base.database import Base
from myai.run_states import ENDED, IN_FLIGHT, PARTIAL, QUEUED, RUNNING

# This start of MyAI. The profile lock allows one process at a time, so every other holder is gone.
PROCESS = uuid.uuid4().hex
DUE, MANUAL = 'due', 'manual'
# How far a run got: looking at the places, asking the model, writing the output.
CHECKING, ASKING, DELIVERING = 'checking', 'asking', 'delivering'
# The output: nothing to write, to be made up, written, only in the chat.
NO_DELIVERY, PENDING, DELIVERED, CHAT_ONLY = '', 'pending', 'delivered', 'chat_only'
MAX_ATTEMPTS = 5
ONLY_IN_CHAT = 'Das Ergebnis steht nur im Chat, nicht im Dokument.'
KEEP_RUNS = 60
# How many of them „Verlauf“ on the card shows.
HISTORY = 30
# The outcome of a run the person's own spending cap stopped before it asked a model (``usage_costs.over_cap``).
OVER_BUDGET = 'budget'
# The id of the run going on here, for what writes on its behalf without knowing it (the chat).
current = ContextVar('myai_schedule_run', default=None)


class RunLost(Exception):
    """The run is no longer this one's to write for: stopped, or its automation was changed or deleted."""


class RunBusy(Exception):
    """This automation already has a run going on."""


class ScheduleVersion(Base):
    """The revision of an automation; every change of what it does raises it. ``mail``: the mail a follow-up waits
    for an answer to (``myai.mail_followup``), as JSON; empty = any mail from the address."""

    __tablename__ = 'myai_schedule_versions'
    schedule_id = Column(String(36), primary_key=True)
    revision = Column(Integer, nullable=False, default=1)
    mail = Column(Text, nullable=False, default='')


class ScheduleRun(Base):
    __tablename__ = 'myai_schedule_runs'
    id = Column(String(36), primary_key=True)
    schedule_id = Column(String(36), nullable=False, index=True)
    owner = Column(String, nullable=False, index=True)
    revision = Column(Integer, nullable=False)
    # What is asked and where, as a fingerprint: only results of the same question are compared.
    subject = Column(String(64), nullable=False, default='')
    trigger = Column(String(8), nullable=False)
    state = Column(String(16), nullable=False)
    step = Column(String(12), nullable=False, default=CHECKING)
    outcome = Column(String(12), nullable=False, default='')
    holder = Column(String(32), nullable=False, default='')
    lease_until = Column(DateTime)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False)
    started_at = Column(DateTime)
    ended_at = Column(DateTime)
    result = Column(String(300), nullable=False, default='')
    source_mark = Column(String(64), nullable=False, default='')
    checked = Column(Integer, nullable=False, default=0)
    planned = Column(Integer, nullable=False, default=0)
    session_id = Column(String(100))
    message_id = Column(String(100))
    document_id = Column(String(36))
    delivery = Column(String(12), nullable=False, default=NO_DELIVERY)
    # What MyAI itself saw being read in this run (automation_sources.Evidence), as JSON.
    evidence = Column(Text, nullable=False, default='')
    __table_args__ = (
        Index(
            'one_run_per_myai_schedule',
            'schedule_id',
            unique=True,
            sqlite_where=sql_text("state IN ('queued', 'running')"),
        ),
    )


def init_store(db):
    for model in (ScheduleVersion, ScheduleRun):
        model.__table__.create(db.connection(), checkfirst=True)


def version(db, schedule_id):
    """The automation's version row; made when it has none yet."""
    row = db.get(ScheduleVersion, schedule_id)
    if row is None:
        row = ScheduleVersion(schedule_id=schedule_id, revision=1, mail='')
        db.add(row)
        db.flush()
    return row


def lock(db):
    """Hold the database for this transaction: what is read from here on stays as it is until the commit.

    It has to be the first statement; the write itself matches no row.
    """
    db.execute(update(ScheduleVersion).where(ScheduleVersion.schedule_id == '').values(revision=1))


def reserve(db, schedule_id, owner, *, trigger, subject, now, lease):
    """Reserve the one run of this automation, in the caller's transaction; raises RunBusy.

    The caller holds the database (``lock``) since before it read the plan this run gets.
    """
    run = ScheduleRun(
        id=str(uuid.uuid4()),
        schedule_id=schedule_id,
        owner=owner,
        revision=version(db, schedule_id).revision,
        subject=subject,
        trigger=trigger,
        state=QUEUED,
        holder=PROCESS,
        lease_until=now + lease,
        created_at=now,
    )
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise RunBusy from None
    return run


def take(db, run_id, *, now, lease, again=False):
    """Begin a reserved run, or (``again``) one whose output is still missing; False when somebody else has it."""
    # The first statement is the write: the database lock is held before anything is read.
    allowed = (
        (ScheduleRun.state == PARTIAL) & (ScheduleRun.delivery == PENDING)
        if again
        else (ScheduleRun.state == QUEUED) & (ScheduleRun.holder == PROCESS)
    )
    values = {'state': RUNNING, 'holder': PROCESS, 'lease_until': now + lease, 'attempts': ScheduleRun.attempts + 1}
    if not again:
        values['started_at'] = now
    try:
        taken = db.execute(update(ScheduleRun).where(ScheduleRun.id == run_id, allowed).values(**values)).rowcount
    except IntegrityError:
        db.rollback()
        return False
    return taken == 1


def hold(db, run_id):
    """The first statement of every writing transaction of a run: it is still ours and its automation is unchanged."""
    held = db.execute(
        update(ScheduleRun)
        .where(ScheduleRun.id == run_id, ScheduleRun.state == RUNNING, ScheduleRun.holder == PROCESS)
        .values(holder=PROCESS)
    ).rowcount
    run = db.get(ScheduleRun, run_id, populate_existing=True) if held == 1 else None
    current = db.get(ScheduleVersion, run.schedule_id, populate_existing=True) if run is not None else None
    if current is None or current.revision != run.revision:
        raise RunLost(run_id)
    return run


def fence(db):
    """``hold`` for whoever writes for the run going on here; outside of an automation nothing happens."""
    if current.get():
        hold(db, current.get())


def end(run, state, result, now, **values):
    run.state, run.result, run.ended_at, run.lease_until = state, result[:300], now, None
    for key, value in values.items():
        setattr(run, key, value)


def in_flight(db, *, schedule_id=None, owner=None):
    query = db.query(ScheduleRun).filter(ScheduleRun.state.in_(IN_FLIGHT))
    if schedule_id is not None:
        query = query.filter(ScheduleRun.schedule_id == schedule_id)
    if owner is not None:
        query = query.filter(ScheduleRun.owner == owner)
    return query.all()


def stop(db, runs, state, result, now):
    """End these runs from outside; a run that ended meanwhile keeps its own result. Returns those ended."""
    ended = []
    for run in runs:
        changed = db.execute(
            update(ScheduleRun)
            .where(ScheduleRun.id == run.id, ScheduleRun.state.in_(IN_FLIGHT))
            .values(state=state, result=result[:300], ended_at=now, lease_until=None)
        ).rowcount
        if changed == 1:
            ended.append(run)
    return ended


def raise_revision(db, schedule_id):
    """The automation changed: results still to be written belong to the old revision and are dropped."""
    row = version(db, schedule_id)
    row.revision = ScheduleVersion.revision + 1
    drop_outputs(db, schedule_id)
    return row


def drop_outputs(db, schedule_id):
    """Results still to be written into the document stay in the chat only; True when there were any."""
    dropped = db.execute(
        update(ScheduleRun)
        .where(ScheduleRun.schedule_id == schedule_id, ScheduleRun.delivery == PENDING)
        .values(delivery=CHAT_ONLY, result=ONLY_IN_CHAT)
    )
    return dropped.rowcount > 0


def forget(db, schedule_id):
    for model in (ScheduleRun, ScheduleVersion):
        db.execute(delete(model).where(model.schedule_id == schedule_id))


def latest(db, schedule_id, *states):
    """The newest run of the automation's current revision, in one of these states."""
    row = db.get(ScheduleVersion, schedule_id)
    if row is None:
        return None
    return (
        db.query(ScheduleRun)
        .filter_by(schedule_id=schedule_id, revision=row.revision)
        .filter(ScheduleRun.state.in_(states or ENDED))
        .order_by(ScheduleRun.created_at.desc(), ScheduleRun.id)
        .first()
    )


def history(db, schedule_id, owner):
    """The newest runs of this person's automation, of every revision, for „Verlauf“."""
    return (
        db.query(ScheduleRun)
        .filter_by(schedule_id=schedule_id, owner=owner)
        .order_by(ScheduleRun.created_at.desc(), ScheduleRun.id)
        .limit(HISTORY)
        .all()
    )


def told_over_budget(db, run_id, month):
    """The run before this one already said in this month that the spending cap is reached."""
    run = db.get(ScheduleRun, run_id)
    before = (
        db.query(ScheduleRun)
        .filter(ScheduleRun.schedule_id == run.schedule_id, ScheduleRun.id != run.id, ScheduleRun.state.in_(ENDED))
        .order_by(ScheduleRun.created_at.desc())
        .first()
    )
    return before is not None and before.outcome == OVER_BUDGET and before.created_at.strftime('%Y-%m') == month


def orphans(db, now):
    """Runs nobody works on any more: of an earlier start of MyAI, or long past their time."""
    return (
        db.query(ScheduleRun)
        .filter(
            ScheduleRun.state.in_(IN_FLIGHT),
            ScheduleRun.holder != '',
            or_(ScheduleRun.holder != PROCESS, ScheduleRun.lease_until < now),
        )
        .all()
    )


def release(db, run_id):
    """Nothing has begun: the reserved run waits for the planner's next look."""
    db.execute(
        update(ScheduleRun)
        .where(ScheduleRun.id == run_id, ScheduleRun.state.in_(IN_FLIGHT))
        .values(state=QUEUED, step=CHECKING, holder='', lease_until=None)
    )


def claim_waiting(db, now, lease, owner_exists=None):
    """The oldest run waiting for a free moment, now held here."""
    for run in db.query(ScheduleRun).filter_by(state=QUEUED, holder='').order_by(ScheduleRun.created_at).all():
        if owner_exists is not None and not owner_exists(run.owner):
            continue
        changed = db.execute(
            update(ScheduleRun)
            .where(ScheduleRun.id == run.id, ScheduleRun.state == QUEUED, ScheduleRun.holder == '')
            .values(holder=PROCESS, lease_until=now + lease)
        ).rowcount
        if changed == 1:
            return run
    return None


def undelivered(db, schedule_id=None):
    query = db.query(ScheduleRun).filter_by(state=PARTIAL, delivery=PENDING)
    if schedule_id is not None:
        query = query.filter_by(schedule_id=schedule_id)
    return query.order_by(ScheduleRun.created_at).all()


def prune(db):
    """The newest runs stay for the card and the comparison, older ones go."""
    counted = {}
    rows = (
        db.query(ScheduleRun.id, ScheduleRun.schedule_id)
        .filter(ScheduleRun.state.in_(ENDED))
        .order_by(ScheduleRun.created_at.desc())
    )
    for run_id, schedule_id in rows.all():
        counted[schedule_id] = counted.get(schedule_id, 0) + 1
        if counted[schedule_id] > KEEP_RUNS:
            db.execute(delete(ScheduleRun).where(ScheduleRun.id == run_id))
