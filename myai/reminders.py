"""Erinnerungen (O1, ER1): Termine mit Erinnerung und To-dos mit Uhrzeit melden sich pünktlich,
auch wenn kein MyAI-Fenster offen ist.

Who speaks up – one notifier per device, never twice on the same device:

- PC: the running MyAI (window open, or „Im Hintergrund weiterlaufen“, A4) shows a desktop notice
  (``desktop_notice``). The page shows no reminder notices of its own.
- Android: the app's own alarms (``ReminderAlarms``) from the projection below, also while
  MyAI is closed and after a restart of the phone. The phone's server and page stay silent.
- The PC never forwards reminders to the phone: each device rings for itself, like a calendar on two
  devices.

Each occurrence is claimed once per device and person in ``myai_reminder_deliveries`` before the notice;
only a notice the desktop definitely refused is released and tried again (within ``GRACE``, the same
catch-up limit as the phone). The PC notice names the title and time („Zahnarzt um 14:00“);
on the phone the lock screen stays neutral and the title shows after unlocking. Floating times count in
the PC's current time zone.
Reminders are on unless the person switched them off on this device (``myai_reminder_settings``).
"""

import asyncio
from datetime import date, datetime, timedelta, timezone, tzinfo
import json
import logging
import os
import re
import time
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import Boolean, Column, DateTime, String, delete, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError

from myai.base.database import Base, Note, SessionLocal
from myai.api.calendar_routes import read_calendar_events
from myai.engine.user_time import resolve_user_timezone
from myai.legacy_notes import ALIAS

router = APIRouter()
logger = logging.getLogger(__name__)

_UPCOMING_HORIZON = timedelta(days=30)
_UPCOMING_LIMIT = 64
# A reminder missed while the PC slept or MyAI started still comes within this time, later not.
GRACE = timedelta(minutes=30)
POLL_SECONDS = 20
_KEEP = timedelta(days=2)
_CHECKLISTS = ('todo', 'goal', 'checklist')
_OPEN = {'calendar': 'calendar', 'todo': 'tasks'}


class ReminderSetting(Base):
    __tablename__ = 'myai_reminder_settings'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False)


class ReminderDelivery(Base):
    __tablename__ = 'myai_reminder_deliveries'
    owner = Column(String, primary_key=True)
    occurrence = Column(String, primary_key=True)
    at = Column(DateTime, primary_key=True)  # naive UTC alarm instant


def init_store(db):
    for table in (ReminderSetting.__table__, ReminderDelivery.__table__):
        table.create(db.connection(), checkfirst=True)


# ── When ───────────────────────────────────────────────────────────────────────────────────────


def _utc(value, zone):
    """A stored date-time as UTC; a floating time counts in ``zone``.

    A time in the gap of the spring clock change rings when the clock jumps past it (02:30 → 03:30);
    a time in the doubled autumn hour rings the first time (fold 0), as calendars do.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=zone, fold=0)
    return value.astimezone(timezone.utc)


def _clock(instant, zone):
    """„14:00“, „9:00“: the local time as people write it."""
    local = instant.astimezone(zone)
    return f'{local.hour}:{local.minute:02d}'


def _wall(instant, zone):
    return instant.astimezone(zone).replace(tzinfo=None).isoformat(timespec='minutes')


def _parse(raw):
    if not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None


def _calendar(db, owner, zone, lo, hi):
    local_lo, local_hi = lo.astimezone(zone).replace(tzinfo=None), hi.astimezone(zone).replace(tzinfo=None)
    # An alarm may lead its event by seven days; the extra day on each side covers local/UTC
    # boundaries and clock changes. Alarm instants are filtered below.
    events = read_calendar_events(
        db,
        owner,
        local_lo - timedelta(days=1),
        local_hi + timedelta(days=8),
        utc_start=(lo - timedelta(days=1)).replace(tzinfo=None),
        utc_end=(hi + timedelta(days=8)).replace(tzinfo=None),
    )['events']
    for event in events:
        uid, minutes = event.get('uid'), event.get('reminder_minutes')
        if event.get('source') != 'local' or type(minutes) is not int or not 0 <= minutes <= 10080:
            continue
        start = _parse(event.get('dtstart'))
        if not isinstance(uid, str) or not uid or start is None:
            continue
        try:
            begins = _utc(start, zone)
            instant = begins - timedelta(minutes=minutes) if begins else None
        except OverflowError:
            continue
        if instant is not None and lo < instant <= hi:
            yield {
                'id': uid,
                'at': instant,
                'kind': 'calendar',
                'title': event.get('summary') or '',
                'when': None if event.get('all_day') else _clock(begins, zone),
                'wall': _wall(instant, zone) if start.tzinfo is None else None,
            }


def _repeat_rule(repeat, first):
    """The note's repeat in the form the to-dos always used (legacy bare values read from the first date)."""
    if not repeat or repeat == 'none':
        return None
    if repeat in ('daily', 'yearly') or re.fullmatch(
        r'(?:weekly:[0-6]|monthly:day:\d{1,2}|monthly:nth:[1-5]:[0-6]'
        r'|monthly:last:[0-6])',
        repeat,
    ):
        return repeat
    weekday, nth = (first.weekday() + 1) % 7, (first.day + 6) // 7
    return {
        'weekly': f'weekly:{weekday}',
        'monthly': f'monthly:day:{first.day}',
        'monthly_nth_weekday': f'monthly:nth:{nth}:{weekday}',
        'monthly_last_weekday': f'monthly:last:{weekday}',
    }.get(repeat)


def _last_day(year, month):
    return (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day


def _step(wall, rule):
    """The next occurrence after ``wall`` (Sunday is 0, as in the to-do data)."""
    if rule == 'daily':
        return wall + timedelta(days=1)
    if rule == 'yearly':
        try:
            return wall.replace(year=wall.year + 1)
        except ValueError:  # 29 February moves to 1 March, as before
            return wall.replace(year=wall.year + 1, month=3, day=1)
    kind, *parts = rule.split(':')
    if kind == 'weekly':
        ahead = (int(parts[0]) - (wall.weekday() + 1) % 7) % 7 or 7
        return wall + timedelta(days=ahead)
    year, month = (wall.year + 1, 1) if wall.month == 12 else (wall.year, wall.month + 1)
    last = _last_day(year, month)
    if parts[0] == 'day':
        day = min(int(parts[1]), last)
    else:
        weekday = int(parts[-1])
        if parts[0] == 'nth':
            first = (weekday - (date(year, month, 1).weekday() + 1) % 7) % 7 + 1
            day = first + (int(parts[1]) - 1) * 7
            day = day - 7 if day > last else day
        else:
            day = last - ((date(year, month, last).weekday() + 1) % 7 - weekday) % 7
    return wall.replace(year=year, month=month, day=day)


def next_due(due_date, repeat, now=None):
    """For a repeating to-do whose first date has passed: the next one (as stored, server-local wall time).

    The to-do itself keeps its first date; ticking it off still ends the whole series.
    """
    first = _parse(due_date)
    rule = _repeat_rule(repeat, first) if first is not None and first.tzinfo is None else None
    if rule is None:
        return None
    now = now or datetime.now()
    timed = bool(re.search(r'T\d{2}:\d{2}', due_date))
    wall = first
    for _ in range(5000):
        if (wall if timed else wall.date()) >= (now if timed else now.date()):
            return wall.isoformat(timespec='minutes') if timed else wall.date().isoformat()
        try:
            wall = _step(wall, rule)
        except (OverflowError, ValueError):
            return None
    return None


def _fully_done(note):
    if note.note_type not in _CHECKLISTS:
        return False
    try:
        items = json.loads(note.items or '[]')
    except ValueError:
        return False
    return isinstance(items, list) and bool(items) and all(isinstance(i, dict) and i.get('done') for i in items)


def _notes(db, owner, zone, lo, hi):
    rows = db.scalars(
        select(Note).where(
            Note.owner == owner,
            or_(Note.archived.is_(False), Note.archived.is_(None)),
            Note.due_date.is_not(None),
            or_(Note.note_type != ALIAS, Note.note_type.is_(None)),
        )
    )
    for note in rows:
        if note.source == 'calendar' or note.label == 'calendar' or note.board_status == 'done' or _fully_done(note):
            continue
        first = _parse(note.due_date) if re.search(r'T\d{2}:\d{2}', note.due_date) else None
        if first is None:
            continue
        rule = _repeat_rule(note.repeat, first) if first.tzinfo is None else None
        wall = first
        for _ in range(5000):  # a very old daily to-do is still cheap; a broken one stops
            try:
                instant = _utc(wall, zone)
            except OverflowError:
                break
            if instant is not None and instant > hi:
                break
            if instant is not None and instant > lo:
                yield {
                    'id': f'note:{note.id}::{wall.isoformat(timespec="minutes")}',
                    'at': instant,
                    'kind': 'todo',
                    'title': note.title or '',
                    'when': _clock(instant, zone),
                    'wall': _wall(instant, zone) if first.tzinfo is None else None,
                }
            if rule is None:
                break
            try:
                wall = _step(wall, rule)
            except (OverflowError, ValueError):
                break


def reminder_occurrences(db, owner: str, zone: tzinfo, lo: datetime, hi: datetime) -> list[dict]:
    """Every reminder of ``owner`` whose alarm lies in (lo, hi]: id, at (UTC), kind, local start time."""
    if not owner or lo.tzinfo is None or hi.tzinfo is None:
        raise ValueError('owner and timezone-aware bounds required')
    lo, hi = lo.astimezone(timezone.utc), hi.astimezone(timezone.utc)
    items = [*_calendar(db, owner, zone, lo, hi), *_notes(db, owner, zone, lo, hi)]
    items.sort(key=lambda item: (item['at'], item['id']))
    return items


# ── Android: a projection for the phone's own alarms ────────────────────────────────────────────

_TITLE_LIMIT = 120


def _title(item):
    """One line, at most 120 characters: what the notice shows after unlocking."""
    text = ' '.join(str(item.get('title') or '').split())
    return text[:_TITLE_LIMIT] or ('To-do' if item['kind'] == 'todo' else 'Termin')


def _public(item):
    return {
        'id': item['id'],
        'at': item['at'].isoformat(),
        'open': _OPEN[item['kind']],
        'title': _title(item),
        'when': item['when'] or '',
        # A floating time moves with the phone's time zone; the app sets it anew after a zone change.
        'wall': item['wall'] or '',
    }


def upcoming_calendar_alarm_projection(db, owner: str, zone: tzinfo, now: datetime) -> list[dict]:
    """Future alarms of the next 30 days (at most 64): occurrence ID, UTC instant, where a tap opens,
    title and time for the unlocked notice, and the local wall time of a floating alarm.

    The phone keeps a hash of the ID and the rest in MyAI's private app storage. Read-only.
    """
    return _native_alarm_projection(db, owner, zone, now)[0]


def _native_alarm_projection(db, owner: str, zone: tzinfo, now: datetime):
    """Project future alarms and still-valid recently due alarms (within ``GRACE``) separately."""
    if not owner or now.tzinfo is None:
        raise ValueError('owner and timezone-aware now required')
    now = now.astimezone(timezone.utc)
    items = reminder_occurrences(db, owner, zone, now - GRACE, now + _UPCOMING_HORIZON)
    alarms = [_public(item) for item in items if item['at'] > now]
    recent = [_public(item) for item in reversed(items) if item['at'] <= now]
    return alarms[:_UPCOMING_LIMIT], recent[:_UPCOMING_LIMIT]


def _timezone(tz):
    try:
        return resolve_user_timezone(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(
            422, 'Die Gerätezeitzone wird nicht erkannt. Bitte die Zeitzone in den Geräteeinstellungen prüfen.'
        ) from None


@router.get('/api/myai/assistant/reminders/upcoming')
def upcoming_calendar_reminders(request: Request, tz: str):
    from myai.assistant import _owner

    owner = _owner(request)
    zone = _timezone(tz)
    with SessionLocal() as db:
        alarms, recent = _native_alarm_projection(db, owner, zone, datetime.now(timezone.utc))
        return {'alarms': alarms, 'recent': recent}


# ── PC: on or off, and the desktop notice ───────────────────────────────────────────────────────


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


def _enabled(db, owner):
    row = db.get(ReminderSetting, owner)
    return True if row is None else row.enabled


class _SystemZone(tzinfo):
    """The PC's own time-zone rules, asked per instant (no zone name needed, also on Windows)."""

    _EPOCH = datetime(1970, 1, 1)

    def _offset_at(self, seconds):
        return time.localtime(seconds).tm_gmtoff

    def utcoffset(self, dt):
        # A wall time: the offset before a clock change wins (fold=0), so a time in the gap moves forward.
        seconds = (dt.replace(tzinfo=None) - self._EPOCH).total_seconds()
        before, after = self._offset_at(seconds - 86400), self._offset_at(seconds + 86400)
        valid_after = self._offset_at(seconds - after) == after
        chosen = before if self._offset_at(seconds - before) == before or not valid_after else after
        return timedelta(seconds=chosen)

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None

    def fromutc(self, dt):
        seconds = (dt.replace(tzinfo=None) - self._EPOCH).total_seconds()
        return dt + timedelta(seconds=self._offset_at(seconds))


def system_zone():
    """The PC's current time zone, read anew each round (the PC may have travelled)."""
    if hasattr(time, 'tzset'):
        time.tzset()
    return _SystemZone()


def _state(enabled):
    from myai.app.desktop_notice import notice_command

    return {'enabled': enabled, 'desktop': notice_command() is not None}


@router.get('/api/myai/assistant/reminders/settings')
def read_settings(request: Request):
    from myai.assistant import _owner

    owner = _owner(request)
    with SessionLocal() as db:
        return _state(_enabled(db, owner))


@router.put('/api/myai/assistant/reminders/settings')
def save_settings(body: SettingsInput, request: Request):
    """Off and on again keeps what was already shown: nothing comes twice."""
    from myai.assistant import _owner

    owner = _owner(request)
    with SessionLocal.begin() as db:
        db.merge(ReminderSetting(owner=owner, enabled=body.enabled))
    return _state(body.enabled)


def forget_owner(owner):
    """A deleted person: their switch and what was shown to them go with them."""
    with SessionLocal.begin() as db:
        init_store(db)
        db.execute(delete(ReminderSetting).where(ReminderSetting.owner == owner))
        db.execute(delete(ReminderDelivery).where(ReminderDelivery.owner == owner))


def _notice(claimed):
    """What the desktop shows: the first title and time, plus how many more are due."""
    first = claimed[0]
    return {'kind': first['kind'], 'title': _title(first), 'when': first['when'], 'more': len(claimed) - 1}


def deliver_due(now, owners, *, notify=None) -> int:
    """Show what is due on this PC once; return how many reminders the desktop took."""
    from myai.app.backup_gate import gate
    from myai.app.desktop_notice import notice_command, notify_desktop
    from myai.assistant_name import name_for

    if os.environ.get('MYAI_RUNTIME') == 'android' or notice_command() is None:
        return 0
    notify = notify or notify_desktop
    now = now.astimezone(timezone.utc)
    shown, zone = 0, system_zone()
    for owner in owners:
        with gate.request(), SessionLocal.begin() as db:
            if not _enabled(db, owner):
                continue
            claimed = [
                item
                for item in reminder_occurrences(db, owner, zone, now - GRACE, now)
                if db.execute(
                    insert(ReminderDelivery)
                    .values(owner=owner, occurrence=item['id'], at=item['at'].replace(tzinfo=None))
                    .on_conflict_do_nothing()
                ).rowcount
                == 1
            ]
        if not claimed:
            continue
        # Kept after an uncertain outcome (None): a missing notice is better than a double one.
        if notify(reminder=_notice(claimed), name=name_for(owner)) is False:
            with gate.request(), SessionLocal.begin() as db:
                for item in claimed:
                    db.execute(
                        delete(ReminderDelivery).where(
                            ReminderDelivery.owner == owner,
                            ReminderDelivery.occurrence == item['id'],
                            ReminderDelivery.at == item['at'].replace(tzinfo=None),
                        )
                    )
            continue
        shown += len(claimed)
    with gate.request(), SessionLocal.begin() as db:
        db.execute(delete(ReminderDelivery).where(ReminderDelivery.at < (now - _KEEP).replace(tzinfo=None)))
    return shown


async def run_reminders(stop, owners):
    """The PC's reminder clock: runs while MyAI runs, with or without a window."""
    from myai.app.backup_gate import BackupBusy

    if os.environ.get('MYAI_RUNTIME') == 'android':
        return
    while not stop.is_set():
        try:
            await asyncio.to_thread(deliver_due, datetime.now(timezone.utc), owners())
        except BackupBusy:
            pass
        except (OSError, SQLAlchemyError, ValueError):
            logger.warning('Erinnerungen konnten diesmal nicht geprüft werden.')
        except Exception:  # the clock keeps going; the next round tries again
            logger.exception('Erinnerungen: unerwarteter Fehler')
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            continue
