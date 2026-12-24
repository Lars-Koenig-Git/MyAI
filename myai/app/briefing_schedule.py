"""One daily briefing per configured local profile and device."""

import asyncio
from datetime import datetime, time, timedelta, timezone
import logging
import secrets
from subprocess import SubprocessError
from threading import Lock
from zoneinfo import ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import Boolean, Column, String, Text, inspect, or_, select, text as sql_text, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError

from myai.base.database import Base, SessionLocal
from myai.assistant import _owner
from myai.briefing import READING_OFF, REPLY_HEADING, _mailboxes, build_briefing, evening, to_answer
from myai.engine.user_time import resolve_user_timezone
from myai.wall_time import at_wall_time
from myai.app.backup_gate import BackupBusy, gate
from myai.automation_pause import paused, paused_owners
from myai.app.configuration import require_demo_environment
from myai.app import desktop_background as desktop_timer
from myai.app import desktop_closed_notice as closed_notice
from myai.app.desktop_notice import notice_command, notify_desktop

router = APIRouter(prefix='/api/myai/assistant/briefing/schedule')
logger = logging.getLogger(__name__)
POLL_SECONDS = 20
_TEXT_LIMIT = 24000
_NOTIFICATION_DAYS = 30
_timer_lock = Lock()


class BriefingSchedule(Base):
    __tablename__ = 'myai_briefing_schedules'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False)
    local_time = Column(String(5), nullable=False)
    timezone_name = Column(String(80), nullable=False)
    revision = Column(String(32), nullable=False)
    ready_day = Column(String(10))
    opened_day = Column(String(10))
    desktop_notice = Column(Boolean, nullable=False, server_default='0')
    notified_day = Column(String(10))
    text = Column(Text)


class ScheduleInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    local_time: StrictStr = Field(pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    timezone: StrictStr = Field(min_length=1, max_length=80)
    desktop_notice: StrictBool | None = None
    closed_desktop_notice: StrictBool | None = None


class DesktopTimerInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


def _desktop_timer_settings(request, owner, action):
    with _timer_lock:
        manager = getattr(request.app.state, 'auth_manager', None)
        if (
            manager is None
            or manager.get_username_for_token(request.cookies.get('odysseus_session')) != owner
            or not manager.is_admin(owner)
        ):
            raise HTTPException(403, 'Der Desktop-Zeitgeber gehört zu den Einstellungen für dieses Gerät.')
        directory = require_demo_environment()
        if not desktop_timer.installed_profile(directory):
            if action != 'status':
                raise HTTPException(409, 'Der Zeitgeber ist für die installierte Desktop-App verfügbar.')
            return {'available': False, 'enabled': False}
        try:
            enabled = desktop_timer.control_installed(directory, action)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, SubprocessError):
            raise HTTPException(409, 'Der Betriebssystem-Zeitgeber antwortet gerade nicht.') from None
        return {'available': True, 'enabled': enabled}


@router.get('/desktop-timer')
def desktop_timer_status(request: Request, owner=Depends(_owner)):
    return _desktop_timer_settings(request, owner, 'status')


@router.put('/desktop-timer')
def set_desktop_timer(settings: DesktopTimerInput, request: Request, owner=Depends(_owner)):
    return _desktop_timer_settings(request, owner, 'enable' if settings.enabled else 'disable')


def init_store(db):
    BriefingSchedule.__table__.create(db.connection(), checkfirst=True)
    columns = {column['name'] for column in inspect(db.connection()).get_columns(BriefingSchedule.__tablename__)}
    if 'desktop_notice' not in columns:
        db.execute(sql_text('ALTER TABLE myai_briefing_schedules ADD COLUMN desktop_notice BOOLEAN NOT NULL DEFAULT 0'))
    if 'notified_day' not in columns:
        db.execute(sql_text('ALTER TABLE myai_briefing_schedules ADD COLUMN notified_day VARCHAR(10)'))


def _now():
    return datetime.now(timezone.utc)


def _today(now, timezone_name):
    return now.astimezone(resolve_user_timezone(timezone_name)).date().isoformat()


def _occurrence(now, at, zone):
    instant = at_wall_time(now.astimezone(zone).date(), time.fromisoformat(at), zone)
    return int(instant.timestamp()) if instant is not None else 0


def _closed_plan(row, now, through):
    zone = resolve_user_timezone(row.timezone_name)
    today = now.astimezone(zone).date()
    at = time.fromisoformat(row.local_time)
    if today.isoformat() in {row.opened_day, row.notified_day}:
        through = max(through, _occurrence(now, row.local_time, zone))
    instants = (at_wall_time(today + timedelta(days=offset), at, zone) for offset in range(closed_notice.HORIZON_DAYS))
    return {'at': [int(instant.timestamp()) for instant in instants if instant is not None], 'through': through}


def _public(row, now):
    desktop = {
        'desktop_notice': bool(row and row.desktop_notice),
        'desktop_notice_available': notice_command() is not None,
    }
    path = closed_notice.path_for_app()
    with closed_notice.lock:
        desktop.update(
            closed_desktop_notice_available=path is not None,
            closed_desktop_notice=bool(row and row.revision in closed_notice.load(path)),
        )
    if row is None:
        return {
            'enabled': False,
            'local_time': '08:00',
            'timezone': None,
            'ready_day': None,
            'evening': False,
            **desktop,
        }
    current = row.enabled and row.ready_day == _today(now, row.timezone_name)
    return {
        'enabled': row.enabled,
        'local_time': row.local_time,
        'evening': evening(row.local_time),
        'timezone': row.timezone_name,
        'ready_day': row.ready_day if current and row.opened_day != row.ready_day else None,
        **desktop,
    }


@router.get('')
def read_schedule(owner=Depends(_owner)):
    with SessionLocal() as db:
        return _public(db.get(BriefingSchedule, owner), _now())


@router.get('/notifications')
def upcoming_notifications(owner=Depends(_owner)):
    """Only schedule identifiers and instants are needed by the Android host.

    „Alle anhalten“: no alarms while paused; the app asks again right after the switch (HostWebView) and removes
    the alarms it set. After „Alle fortsetzen“ today counts as opened, so a missed one does not ring.
    """
    alarms, recent = [], []
    now = _now()
    if paused(owner):
        return {'alarms': alarms, 'recent': recent}
    with SessionLocal() as db:
        row = db.get(BriefingSchedule, owner)
        if row is None or not row.enabled:
            return {'alarms': alarms, 'recent': recent}
        zone = resolve_user_timezone(row.timezone_name)
        date = now.astimezone(zone).date()
        at = time.fromisoformat(row.local_time)
        for offset in range(_NOTIFICATION_DAYS):
            day = date + timedelta(days=offset)
            value = day.isoformat()
            if value == row.opened_day:
                continue
            trigger = at_wall_time(day, at, zone)
            if trigger is None or trigger <= now - timedelta(hours=1):
                continue
            alarm = {'id': f'briefing:{row.revision}:{value}', 'at': trigger.isoformat()}
            (alarms if trigger > now else recent).append(alarm)
    return {'alarms': alarms, 'recent': recent}


@router.put('')
def save_schedule(settings: ScheduleInput, owner=Depends(_owner)):
    try:
        resolve_user_timezone(settings.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, 'Bitte eine gültige Zeitzone wählen.') from None
    table = BriefingSchedule
    values = dict(
        enabled=settings.enabled,
        local_time=settings.local_time,
        timezone_name=settings.timezone,
        revision=secrets.token_hex(16),
        ready_day=None,
        opened_day=None,
        text=None,
    )
    path = closed_notice.path_for_app()
    if settings.closed_desktop_notice and path is None:
        raise HTTPException(409, 'Desktop-Hinweise bei geschlossener App sind hier nicht verfügbar.')
    with closed_notice.lock, SessionLocal() as db:
        now = _now()
        today = _today(now, settings.timezone)
        plans = closed_notice.load(path)
        previous = db.get(table, owner)
        old_revision = previous.revision if previous is not None else None
        old_plan = plans.get(old_revision)
        notice_values = {} if settings.desktop_notice is None else {'desktop_notice': settings.desktop_notice}
        if previous is not None and _today(now, previous.timezone_name) == today:
            if previous.opened_day == today:
                values['opened_day'] = today
                if settings.enabled and previous.timezone_name == settings.timezone and previous.ready_day == today:
                    values.update(ready_day=today, text=previous.text)
            elif old_plan is not None:
                # A locked profile can record delivery before the database is open again.
                instant = _occurrence(now, previous.local_time, resolve_user_timezone(previous.timezone_name))
                if instant and old_plan['through'] >= instant:
                    notice_values['notified_day'] = today
        db.execute(
            insert(table)
            .values(owner=owner, **values)
            .on_conflict_do_update(
                index_elements=['owner'],
                set_=values,
                where=or_(
                    table.enabled != settings.enabled,
                    table.local_time != settings.local_time,
                    table.timezone_name != settings.timezone,
                ),
            )
        )
        if notice_values:
            db.execute(update(table).where(table.owner == owner).values(**notice_values))
        row = db.get(table, owner, populate_existing=True)
        keep = settings.closed_desktop_notice if settings.closed_desktop_notice is not None else old_plan is not None
        keep = keep and row.enabled and row.desktop_notice
        if old_plan is not None and (not keep or old_revision != row.revision):
            del plans[old_revision]
            closed_notice.save(path, plans)
        db.commit()
        if keep:
            revised = _closed_plan(row, now, old_plan['through'] if old_plan else 0)
            if plans.get(row.revision) != revised:
                plans[row.revision] = revised
                closed_notice.save(path, plans)
        return _public(row, now)


@router.post('/open')
def open_scheduled(unopened_only: bool = False, owner=Depends(_owner)):
    # A user can arrive from a reminder before the first scheduler tick.
    prepare_due(_now(), only_owner=owner)
    with SessionLocal() as db:
        row = db.get(BriefingSchedule, owner)
        stale = row is not None and _mail_gone(owner, row.text)
    if stale:
        forget_mail(owner)
        prepare_due(_now(), only_owner=owner)
    with closed_notice.lock, SessionLocal.begin() as db:
        now = _now()
        row = db.get(BriefingSchedule, owner)
        if (
            not row
            or not row.enabled
            or row.ready_day != _today(now, row.timezone_name)
            or not row.text
            or (unopened_only and row.opened_day == row.ready_day)
        ):
            if unopened_only:
                # Opening Automationen only asks whether a new briefing waits; „none“ is an answer, not an error (AU4).
                return Response(status_code=204)
            raise HTTPException(404, 'Für heute liegt kein neues geplantes Briefing vor.')
        # Open can be repeated after reload. Mark only the snapshot we read.
        about = datetime.fromisoformat(row.ready_day).date() + timedelta(days=1 if evening(row.local_time) else 0)
        result = {'day': about.isoformat(), 'timezone': row.timezone_name, 'text': row.text}
        updated = db.execute(
            update(BriefingSchedule)
            .where(
                BriefingSchedule.owner == owner,
                BriefingSchedule.revision == row.revision,
                BriefingSchedule.ready_day == row.ready_day,
            )
            .values(opened_day=row.ready_day)
        )
        if updated.rowcount != 1:
            raise HTTPException(409, 'Der Briefing-Zeitplan hat sich geändert.')
        closed_notice.mark(
            closed_notice.path_for_app(),
            row.revision,
            _occurrence(now, row.local_time, resolve_user_timezone(row.timezone_name)),
        )
        return result


def prepare_due(now, *, owner_exists=None, only_owner=None):
    """Keep a durable snapshot while the local runtime is running.

    The mailboxes are asked outside the backup gate; local reads and the write hold it.
    """
    table = BriefingSchedule
    with gate.request(), SessionLocal() as db:
        query = select(table.owner, table.local_time, table.timezone_name, table.revision, table.ready_day).where(
            table.enabled.is_(True)
        )
        if only_owner is not None:
            query = query.where(table.owner == only_owner)
        plans = db.execute(query).all()
    stopped = paused_owners() if plans else set()
    for owner, at, tz, revision, ready_day in plans:
        if owner in stopped or (owner_exists is not None and not owner_exists(owner)):
            continue
        zone = resolve_user_timezone(tz)
        local = now.astimezone(zone)
        day = local.date().isoformat()
        if ready_day is not None and day <= ready_day:
            continue
        trigger = at_wall_time(local.date(), time.fromisoformat(at), zone)
        if trigger is None or now < trigger:
            continue
        # Planned in the evening, the briefing is about the next day.
        about = local.date() + timedelta(days=1 if evening(at) else 0)
        replies = to_answer(owner, now, zone, guard=gate.request)
        with gate.request(), SessionLocal() as db:
            # Reading may have gone off (or a mailbox gone) while the mailboxes were asked.
            replies = _still_readable(owner, replies)
            text = build_briefing(owner, about, tz, zone, evening_before=evening(at), now=now, replies=replies)['text']
            if len(text) > _TEXT_LIMIT:
                text = text[:_TEXT_LIMIT] + '\n\nFür den vollständigen Inhalt das aktuelle Briefing anzeigen.'
            # Compare against the plan read above: a change meanwhile keeps its own state.
            db.execute(
                update(table)
                .where(
                    table.owner == owner,
                    table.revision == revision,
                    or_(table.ready_day.is_(None), table.ready_day < day),
                )
                .values(ready_day=day, text=text)
            )
            db.commit()


def skip_missed(owner, now, since):
    """„Alle fortsetzen“: a briefing whose time today fell into the pause (``since`` to ``now``) is not prepared
    afterwards.

    Today counts as prepared and opened (without text), so neither a notice nor „heute bereit“ comes; the
    briefing on request („Anzeigen“) is made as always. Tomorrow it runs at its time again.
    """
    with gate.request(), SessionLocal.begin() as db:
        row = db.get(BriefingSchedule, owner)
        if row is None or not row.enabled:
            return
        zone = resolve_user_timezone(row.timezone_name)
        local = now.astimezone(zone)
        day = local.date().isoformat()
        trigger = at_wall_time(local.date(), time.fromisoformat(row.local_time), zone)
        if trigger is None or not since <= trigger <= now or (row.ready_day is not None and row.ready_day >= day):
            return
        row.ready_day = row.opened_day = row.notified_day = day
        row.text = None


def _still_readable(owner, replies):
    """The mails read a moment ago, only as far as MyAI may still read them right now."""
    from myai.mail_accounts import mail_reading_allowed

    if replies['state'] in ('none', 'off'):
        return replies
    accounts = {account_id for account_id, _ in _mailboxes(owner)}
    if not accounts:
        return {'state': 'none', 'items': [], 'failed': 0}
    if not mail_reading_allowed(owner):
        return {'state': 'off', 'items': [], 'failed': 0}
    return {**replies, 'items': [item for item in replies['items'] if item.get('account') in accounts]}


def forget_mail(owner):
    """Reading switched off or a mailbox removed: a prepared briefing with mails is made anew when next opened."""
    with gate.request(), SessionLocal.begin() as db:
        db.execute(
            update(BriefingSchedule)
            .where(BriefingSchedule.owner == owner, BriefingSchedule.text.contains(REPLY_HEADING))
            .values(text=None, ready_day=None)
        )


def _mail_gone(owner, text):
    """The prepared text names mails, but MyAI may no longer read them (or the mailbox is gone)."""
    from myai.mail_accounts import mail_reading_allowed

    if not text or REPLY_HEADING not in text or READING_OFF in text:
        return False
    return not _mailboxes(owner) or not mail_reading_allowed(owner)


def notify_ready(now, *, owner_exists=None):
    if notice_command() is None:
        return
    table = BriefingSchedule
    unopened = or_(table.opened_day.is_(None), table.opened_day != table.ready_day)
    ready = (
        table.enabled.is_(True),
        table.desktop_notice.is_(True),
        table.ready_day.is_not(None),
        unopened,
        or_(table.notified_day.is_(None), table.notified_day < table.ready_day),
    )
    with gate.request(), SessionLocal() as db:
        plans = db.execute(
            select(
                table.owner, table.ready_day, table.timezone_name, table.revision, table.local_time, table.notified_day
            ).where(*ready)
        ).all()
    stopped = paused_owners() if plans else set()
    for owner, day, tz, revision, at, previous_day in plans:
        if owner in stopped or (owner_exists is not None and not owner_exists(owner)) or day != _today(now, tz):
            continue
        occurrence = _occurrence(now, at, resolve_user_timezone(tz))
        path = closed_notice.path_for_app()
        current = (table.owner == owner, table.revision == revision, table.ready_day == day)
        with gate.request():
            # Keep the claim after a crash or an uncertain outcome to avoid duplicate notices.
            with closed_notice.lock, SessionLocal.begin() as db:
                claimed = db.execute(update(table).where(*ready, *current).values(notified_day=day)).rowcount == 1
                if not claimed:
                    continue
                dispatch, previous = closed_notice.mark(path, revision, occurrence)
            if not dispatch or notify_desktop() is not False:
                continue
            with closed_notice.lock, SessionLocal.begin() as db:
                # Schedule edits can carry the provisional claim into the new revision.
                active = db.get(table, owner)
                if (
                    active is not None
                    and active.notified_day == day
                    and active.opened_day != _today(now, active.timezone_name)
                ):
                    active.notified_day = previous_day
                    closed_notice.release(path, active.revision, previous)
            logger.debug('Der Desktop konnte den Briefing-Hinweis diesmal nicht entgegennehmen.')


def refresh_closed_notices(now, *, owner_exists=None):
    path = closed_notice.path_for_app()
    with gate.request(), closed_notice.lock, SessionLocal() as db:
        previous = closed_notice.load(path)
        if not previous:
            return
        table = BriefingSchedule
        rows = db.scalars(
            select(table).where(
                table.revision.in_(list(previous)), table.enabled.is_(True), table.desktop_notice.is_(True)
            )
        )
        stopped = paused_owners()
        # „Alle anhalten“: the plan keeps its place without times, so that „Alle fortsetzen“ brings the notice back.
        plans = {
            row.revision: _closed_plan(row, now, previous[row.revision]['through'])
            if row.owner not in stopped
            else {'at': [], 'through': previous[row.revision]['through']}
            for row in rows
            if owner_exists is None or owner_exists(row.owner)
        }
        if plans != previous:
            closed_notice.save(path, plans)


async def run_scheduler(stop, *, owner_exists=None):
    while not stop.is_set():
        try:
            now = _now()
            await asyncio.to_thread(refresh_closed_notices, now, owner_exists=owner_exists)
            await asyncio.to_thread(prepare_due, now, owner_exists=owner_exists)
            if not stop.is_set():
                await asyncio.to_thread(notify_ready, now, owner_exists=owner_exists)
        except BackupBusy:
            pass
        except (OSError, SQLAlchemyError, ValueError, ZoneInfoNotFoundError):
            logger.warning('Lokales Briefing konnte diesmal nicht vorbereitet werden.')
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            continue
