"""Hinweis aufs Handy (U3b, A3; Marktprüfung 3.12., Liste 1 Nr. 1).

What an automation reports – a new result, „nichts Neues“, „Wartet auf deine
Erlaubnis“ (U5 B), a reminder to follow up or a failed run – shows as an
Android notice; tapping it opens MyAI at the chat or document. Two ways, no
cloud service and no push server for what it says:

(a) The automation ran on this phone: the run puts the notice in the queue here.
(b) It ran on another device (the PC, A4): the run marks its answer in the chat
    with ``notice`` (kind and title, never content). The chat reaches the phone
    with the device sync (protocol 27); when the marked message arrives new, the
    phone queues the notice.

The Android shell asks the queue while MyAI runs (also in the background, as
long as Android lets it run), shows each notice and confirms it.

Not twice: a notice is keyed by owner and chat message, so the record coming
back from the other device or arriving again adds nothing; the shell keeps one
notice per automation chat (a newer result replaces the older one); results
older than ``FRESH`` are not announced (first pairing, phone was off). The PC
shows its own desktop notice and never queues phone notices. The automation's
„Mitteilung“ (immer / nur bei Neuem / nie) decides on the device that ran it:
only then is the answer marked. The mark counts when it is new on a message,
also when the message itself came earlier without it.

Read once, gone everywhere: opening the automation's chat marks
its notices read on this device; the shell takes back a notice already shown.
On the device that ran the automation the mark becomes ``seen`` as well, which
reaches the phone with the next sync: the phone shows that result no more or
takes it back. Only that device writes the mark, because it is the one adding
results to the chat; a second writer would make the chat conflict in the sync.

Quiet hours: between two times of the day the shell gets no notices of automations; they wait here and come together
once the window has ended (``myai.run_completion`` does the same for the desktop notice). Results are made as always.
The hours belong to this person on this device and are not synced.

Under way (Paket 6, off until switched on): see ``myai.away_notices``; the PC then also signals through an ntfy
server that something is there, never what.

Lock screen: the notice names the automation, never what it found; the public
version says only „<Name> hat etwas für dich.“ The briefing keeps its own
Android alarm (ReminderAlarms), which also works while MyAI is closed.
"""

from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import logging
import os
import re

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import Boolean, Column, DateTime, String, delete, inspect, text as sql_text, update
from sqlalchemy.dialects.sqlite import insert

import myai.base.database as _database
from myai.base.database import Base, ChatMessage, Session
from myai.engine.user_time import resolve_user_timezone
from myai.wall_time import at_wall_time

router = APIRouter(prefix='/api/myai/assistant/phone-notices')
logger = logging.getLogger(__name__)
MARK = 'notice'
KINDS = ('result', 'nothing', 'reply', 'approval', 'error')
FRESH = timedelta(hours=12)
KEEP = timedelta(days=7)
BATCH = 10
_WATCH = 'mailwatch'  # mail_watch.NOTICE_PLACE
TITLE_LIMIT = 120
_PLACE = re.compile(r'[A-Za-z0-9_-]{1,100}')
_KEY = re.compile(r'[0-9a-f]{32}')


class PhoneNotice(Base):
    __tablename__ = 'myai_phone_notices'
    # sha256(owner, source)[:32]: the chat message, or the run when it left no message.
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    kind = Column(String(12), nullable=False)
    title = Column(String(TITLE_LIMIT), nullable=False)
    chat = Column(String(256), nullable=False, default='')
    document = Column(String(64), nullable=False, default='')
    # True: it ran on another device, so a question waits there.
    remote = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False)
    delivered_at = Column(DateTime)
    # Read in MyAI (here or, for a result of another device, there): not shown, or taken back.
    seen_at = Column(DateTime)
    withdrawn_at = Column(DateTime)


class NoticeSource(Base):
    """The chat message behind a notice that reached this phone, also one already read: what its away signal
    (``myai.away_notices``) is matched against."""

    __tablename__ = 'myai_phone_notice_sources'
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    source = Column(String(256), nullable=False)
    created_at = Column(DateTime, nullable=False)


class QuietHours(Base):
    __tablename__ = 'myai_quiet_hours'
    owner = Column(String, primary_key=True)
    start = Column(String(5), nullable=False)
    end = Column(String(5), nullable=False)
    timezone_name = Column(String(80), nullable=False)


# Per database: do the notice and automation tables exist? Looked up once, not at each opened chat.
_tables = {}


def _ready(db):
    bind = db.get_bind()
    if bind not in _tables:
        names = set(inspect(bind).get_table_names())
        _tables[bind] = {PhoneNotice.__tablename__, 'myai_schedules'} <= names
    return _tables[bind]


def init_store(db):
    _tables.pop(db.get_bind(), None)
    PhoneNotice.__table__.create(db.connection(), checkfirst=True)
    QuietHours.__table__.create(db.connection(), checkfirst=True)
    NoticeSource.__table__.create(db.connection(), checkfirst=True)
    columns = {column['name'] for column in inspect(db.connection()).get_columns(PhoneNotice.__tablename__)}
    for name in ('seen_at', 'withdrawn_at'):
        if name not in columns:
            db.execute(sql_text(f'ALTER TABLE myai_phone_notices ADD COLUMN {name} DATETIME'))


def _db():
    return _database.SessionLocal()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def quiet_hours(owner):
    """{'start', 'end', 'timezone'}, each None without quiet hours."""
    with _db() as db:
        row = db.get(QuietHours, owner)
        if row is None:
            return {'start': None, 'end': None, 'timezone': None}
        return {'start': row.start, 'end': row.end, 'timezone': row.timezone_name}


def set_quiet_hours(owner, start, end, zone):
    """Two different times of the day (HH:MM) in a known time zone, checked by the caller; None: no quiet hours."""
    with _db() as db:
        if start is None:
            db.execute(delete(QuietHours).where(QuietHours.owner == owner))
        else:
            db.merge(QuietHours(owner=owner, start=start, end=end, timezone_name=zone))
        db.commit()


def _last_window(db, owner, now):
    """(start, end) of the quiet window that began last, in UTC like ``now``; None without quiet hours."""
    row = db.get(QuietHours, owner)
    if row is None:
        return None
    zone = resolve_user_timezone(row.timezone_name)
    start, end = time.fromisoformat(row.start), time.fromisoformat(row.end)
    today = now.replace(tzinfo=timezone.utc).astimezone(zone).date()
    for day in (today, today - timedelta(days=1), today - timedelta(days=2)):
        began = at_wall_time(day, start, zone).replace(tzinfo=None)
        if began <= now:
            over = at_wall_time(day if end > start else day + timedelta(days=1), end, zone)
            return began, over.replace(tzinfo=None)
    return None


def quiet_since(db, owner, now=None):
    """When the quiet window going on right now began (UTC), else None."""
    now = now or _now()
    window = _last_window(db, owner, now)
    return window[0] if window and now < window[1] else None


def on_phone():
    """Only the Android app shows phone notices; the PC has its desktop notice."""
    return os.environ.get('MYAI_RUNTIME') == 'android'


def check(value):
    """The portable mark on a chat message: kind, automation title, maybe its document, maybe read."""
    if not isinstance(value, dict) or not {'kind', 'title'} <= set(value) <= {'kind', 'title', 'document', 'seen'}:
        raise ValueError('invalid notice')
    if 'seen' in value and value['seen'] is not True:
        raise ValueError('invalid notice')
    title = value['title']
    if (
        value['kind'] not in KINDS
        or not isinstance(title, str)
        or not title.strip()
        or len(title) > TITLE_LIMIT
        or any(ord(char) < 32 or ord(char) == 127 for char in title)
    ):
        raise ValueError('invalid notice')
    if 'document' in value and (not isinstance(value['document'], str) or not _PLACE.fullmatch(value['document'])):
        raise ValueError('invalid notice')
    return dict(value)


def mark_for(kind, title, document=None):
    notice = {'kind': kind, 'title': ' '.join(str(title).split())[:TITLE_LIMIT] or 'Automation'}
    if document and _PLACE.fullmatch(document):
        notice['document'] = document
    return check(notice)


def _key(owner, source):
    return hashlib.sha256(f'{owner}\0{source}'.encode()).hexdigest()[:32]


def _known(db, owner, source):
    db.execute(
        insert(NoticeSource)
        .values(id=_key(owner, source), owner=owner, source=source, created_at=_now())
        .on_conflict_do_nothing(index_elements=['id'])
    )


def _queue(db, owner, source, notice, *, chat, remote, created):
    _known(db, owner, source)
    db.execute(
        insert(PhoneNotice)
        .values(
            id=_key(owner, source),
            owner=owner,
            kind=notice['kind'],
            title=notice['title'],
            chat=chat or '',
            document=notice.get('document', ''),
            remote=remote,
            created_at=created,
        )
        .on_conflict_do_nothing(index_elements=['id'])
    )


def forget_messages(db, owner, message_ids):
    """CA2b: a deleted chat message takes its notice along (in the caller's transaction)."""
    if message_ids and _ready(db):
        ids = [_key(owner, source) for source in message_ids]
        for model in (PhoneNotice, NoticeSource):
            db.execute(delete(model).where(model.id.in_(ids)))


def record(db, owner, session_id, message_id, notice, *, run_id):
    """At the end of a run whose „Mitteilung“ says so, in the caller's transaction: mark its message for the other
    devices; on a phone, queue it here. The run's id keeps a notice without a message from being queued twice."""
    notice = check(notice)
    marked = False
    if message_id:
        row = (
            db.query(ChatMessage)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(ChatMessage.id == message_id, ChatMessage.session_id == session_id, Session.owner == owner)
            .one_or_none()
        )
        if row is not None:
            try:
                meta = json.loads(row.meta_data) if row.meta_data else {}
            except ValueError:
                meta = None
            if isinstance(meta, dict):
                meta[MARK] = notice
                row.meta_data = json.dumps(meta, ensure_ascii=False)
                marked = True
    if on_phone():
        _queue(db, owner, message_id or f'run:{run_id}', notice, chat=session_id, remote=False, created=_now())
    elif marked or session_id == _WATCH:
        # Only what the phone can show gets a signal: a marked answer or a finding of the mail watcher.
        from myai import away_notices

        away_notices.queue(db, owner, message_id if marked else f'run:{run_id}')


def arrived(db, owner, chat_id, message, earlier, tables):
    """Device sync: a message came with a new or changed mark (in the sync's own transaction).

    ``earlier`` is this device's version of the message, or None when it is new here.
    """
    notice = message['metadata'].get(MARK)
    before = earlier['metadata'].get(MARK) if earlier is not None else None
    if notice is None or notice == before or not on_phone() or PhoneNotice.__tablename__ not in tables:
        return
    try:
        notice = check(notice)
    except ValueError:
        return
    if notice.get('seen'):
        # Read on the device that ran it: not shown here, or taken back.
        _known(db, owner, message['id'])
        db.execute(
            update(PhoneNotice)
            .where(PhoneNotice.id == _key(owner, message['id']), PhoneNotice.seen_at.is_(None))
            .values(seen_at=_now())
        )
        return
    if before is not None:
        return  # the same result, only its mark changed: already queued once
    try:
        sent = datetime.fromisoformat(message['timestamp']) if message['timestamp'] else None
    except (TypeError, ValueError):
        return
    if sent is None:
        return
    if sent.tzinfo is not None:
        sent = sent.astimezone(timezone.utc).replace(tzinfo=None)
    now = _now()
    if not now - FRESH <= sent <= now + timedelta(minutes=10):
        return  # an old result (first pairing, phone was off) or a clock far off: no notice
    _queue(db, owner, message['id'], notice, chat=chat_id, remote=True, created=min(sent, now))


def watch_arrived(db, owner, source, at):
    """Device sync on a phone: the mail watcher of the PC found something; the finding itself stays there.

    True if a notice was queued (the caller commits)."""
    if not re.fullmatch(r'run:[0-9a-f]{32}', source):
        return False
    try:
        sent = datetime.fromisoformat(at)
    except ValueError:
        return False
    now = _now()
    if sent.tzinfo is not None or not now - FRESH <= sent <= now + timedelta(minutes=10):
        return False
    if db.get(NoticeSource, _key(owner, source)) is not None:
        return False
    from myai.mail_watch import TITLE

    _queue(db, owner, source, mark_for('result', TITLE), chat=_WATCH, remote=True, created=min(sent, now))
    return True


def unread(meta):
    """The metadata (JSON) of a chat message carries a notice nobody has read yet."""
    try:
        notice = json.loads(meta or '{}').get(MARK)
    except (ValueError, AttributeError):
        return False
    return isinstance(notice, dict) and not notice.get('seen')


def opened(owner, session_id):
    """The person looks at a chat: its notices count as read here, and – where it ran – for the others too."""
    from myai.schedules import Schedule

    now = _now()
    with _db() as db:
        if not _ready(db):
            return  # a profile without these tables (older or partial): nothing to mark, nothing to say
        unseen = (PhoneNotice.owner == owner, PhoneNotice.chat == session_id, PhoneNotice.seen_at.is_(None))
        # Read first, write only when something changes: opening a chat stays a plain read almost always.
        if db.query(PhoneNotice.id).filter(*unseen).first() is not None:
            db.execute(update(PhoneNotice).where(*unseen).values(seen_at=now))
        ran_here = (
            db.query(Schedule.id).filter(Schedule.owner == owner, Schedule.session_id == session_id).first() is not None
        )
        if ran_here:
            rows = (
                db.query(ChatMessage)
                .join(Session, Session.id == ChatMessage.session_id)
                .filter(
                    ChatMessage.session_id == session_id,
                    Session.owner == owner,
                    ChatMessage.meta_data.like(f'%"{MARK}"%'),
                )
                .all()
            )
            for row in rows:
                try:
                    meta = json.loads(row.meta_data)
                except ValueError:
                    continue
                if isinstance(meta, dict) and isinstance(meta.get(MARK), dict) and not meta[MARK].get('seen'):
                    meta[MARK] = {**meta[MARK], 'seen': True}
                    row.meta_data = json.dumps(meta, ensure_ascii=False)
        db.commit()


def _text(row):
    if row.remote and row.chat == _WATCH:
        return f'{row.title}: neues Ergebnis, Einzelheiten am PC.'
    title = f'„{row.title}“'
    return {
        'result': f'{title} hat ein neues Ergebnis.',
        'nothing': f'{title}: nichts Neues.',
        'reply': f'Nachfassen {title}: Bitte nachsehen.',
        'approval': f'{title} wartet auf deine Erlaubnis.'
        + (' Antworte auf deinem anderen Gerät.' if row.remote else ''),
        'error': f'{title} hat nicht geklappt.',
    }[row.kind]


def _place(db, row):
    """Where a tap opens MyAI: the document the automation keeps, else its chat."""
    from myai.base.database import Document

    if row.document and row.kind != 'approval':
        document = db.get(Document, row.document)
        if document is not None and document.owner == row.owner and document.is_active:
            return 'document-' + row.document
    if _PLACE.fullmatch(row.chat or '') and db.query(Session.id).filter_by(id=row.chat, owner=row.owner).first():
        return 'chat-' + row.chat
    return ''


def _wanted(db, owner):
    """Something to tell, or an automation here that may speak up: ask for Android's permission."""
    from myai.schedules import Schedule

    return (
        db.query(Schedule.id)
        .filter(Schedule.owner == owner, Schedule.active.is_(True), Schedule.notify != 'never')
        .first()
        is not None
    )


def _group(owner, row):
    return hashlib.sha256(f'{owner}\0{row.chat or row.id}'.encode()).hexdigest()[:16]


def pending(owner):
    from myai.assistant_name import name_for

    now = _now()
    name = name_for(owner)
    with _db() as db:
        db.execute(delete(PhoneNotice).where(PhoneNotice.created_at < now - KEEP))
        db.execute(delete(NoticeSource).where(NoticeSource.created_at < now - KEEP))
        window, oldest = _last_window(db, owner, now), now - FRESH
        quiet = window is not None and now < window[1]
        if window is not None and window[1] >= oldest:
            oldest = min(oldest, window[0])  # what waited for a long night is not old by morning
        rows = (
            db.query(PhoneNotice)
            .filter(
                PhoneNotice.owner == owner,
                PhoneNotice.delivered_at.is_(None),
                PhoneNotice.seen_at.is_(None),
                PhoneNotice.created_at >= oldest,
            )
            .order_by(PhoneNotice.created_at.desc(), PhoneNotice.id)
            .limit(BATCH)
            .all()
        )
        notices = [
            {
                'id': row.id,
                # One notice per automation chat: a newer result replaces the older one.
                'group': _group(owner, row),
                'text': _text(row),
                'open': _place(db, row),
            }
            for row in (() if quiet else rows)
        ]
        taken_back = (
            db.query(PhoneNotice)
            .filter(
                PhoneNotice.owner == owner,
                PhoneNotice.delivered_at.is_not(None),
                PhoneNotice.seen_at.is_not(None),
                PhoneNotice.withdrawn_at.is_(None),
            )
            .order_by(PhoneNotice.seen_at, PhoneNotice.id)
            .limit(BATCH)
            .all()
        )
        withdraw = [{'id': row.id, 'group': _group(owner, row)} for row in taken_back]
        wanted = bool(rows) or _wanted(db, owner)
        sources = dict(
            db.query(NoticeSource.id, NoticeSource.source)
            .filter(NoticeSource.id.in_([row['id'] for row in notices]))
            .all()
        )
        for notice in notices:
            notice['source'] = sources.get(notice['id'], '')
        db.commit()
    return {
        'name': name,
        'public': f'{name} hat etwas für dich.',
        'wanted': wanted,
        'notices': notices,
        'withdraw': withdraw,
    }


def delivered(owner, ids, withdrawn=()):
    """The shell showed these notices, and took back those."""
    keys = [key for key in ids if _KEY.fullmatch(key)]
    back = [key for key in withdrawn if _KEY.fullmatch(key)]
    count = 0
    with _db() as db:
        if keys:
            count = db.execute(
                update(PhoneNotice)
                .where(PhoneNotice.owner == owner, PhoneNotice.id.in_(keys), PhoneNotice.delivered_at.is_(None))
                .values(delivered_at=_now())
            ).rowcount
        if back:
            db.execute(
                update(PhoneNotice)
                .where(
                    PhoneNotice.owner == owner,
                    PhoneNotice.id.in_(back),
                    PhoneNotice.seen_at.is_not(None),
                    PhoneNotice.withdrawn_at.is_(None),
                )
                .values(withdrawn_at=_now())
            )
        db.commit()
    return count


def _owner(request: Request):
    from myai.assistant import _owner as owner_of

    return owner_of(request)


class DeliveredInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ids: list[StrictStr] = Field(max_length=BATCH)
    withdrawn: list[StrictStr] = Field(default_factory=list, max_length=BATCH)


@router.get('')
def read_pending(owner=Depends(_owner)):
    from myai.automation_pause import paused

    # Paket P: the shell sets the briefing's alarms anew when „Alle anhalten“ changed, also by the device sync.
    answer = {**pending(owner), 'paused': paused(owner)}
    if on_phone():
        answer['away'] = away_for_shell(owner)
        answer['wanted'] = answer['wanted'] or bool(answer['away']['channels'])
    return answer


def away_for_shell(owner):
    """What the Android shell needs to listen while MyAI is closed: the channels, the quiet hours of this phone and
    the latest chat messages whose notice is here already, so their signal rings no second time."""
    from myai import away_notices

    hours = quiet_hours(owner)
    with _db() as db:
        known = (
            db.query(NoticeSource.source)
            .filter(NoticeSource.owner == owner, NoticeSource.created_at >= _now() - FRESH)
            .order_by(NoticeSource.created_at.desc(), NoticeSource.id)
            .limit(64)
            .all()
        )
    return {
        'channels': away_notices.channels(owner),
        'quiet': [hours['start'], hours['end']] if hours['start'] else None,
        'known': [source for (source,) in known],
    }


@router.post('/delivered')
def confirm_delivered(body: DeliveredInput, owner=Depends(_owner)):
    return {'delivered': delivered(owner, body.ids, body.withdrawn)}
