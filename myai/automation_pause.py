"""„Alle anhalten“ (Laien-Durchklicken 3, AU1): one switch for everything that runs by itself.

While a person's automations are paused, the planners on this device skip that person: own automations
(``myai.schedules``), mail rules (``myai.mail_workflows``), the morning briefing (``myai.app.briefing_schedule``)
and „Automatisch lernen“ (``myai.upkeep``, through the owner check its runner gets in ``myai.app.server``).
Each automation keeps its own state, so „Alle fortsetzen“ brings back exactly what ran before: what was paused
on its own stays paused. What fell due meanwhile is skipped, not caught up. A click on „Jetzt ausführen“ still
runs one automation: the person asked for it.

Paket P: the switch holds for the account on every paired device. The wish ({'paused', 'at'}) lives
in the person's preferences and travels with the device sync (``device_preference_records``;
switched on two devices at once, the newer switch counts). Each device follows it on its own (``follow``): the
pause here (table ``myai_automation_pause``, with the time it began *here*) is what the planners check, so only its
arrival here ends what runs here, and „Alle fortsetzen“ brings back this device's own state and skips only what
fell into this device's pause. The automations themselves stay on their device. No device confirms that it followed; the note therefore says what is so
here and that the others follow when they connect. Neither the wish nor the pause is
part of a backup: a restore must not stop or start everything at once, and a restore goes only into an empty account.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import threading

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import Column, DateTime, String
from sqlalchemy.exc import OperationalError

import myai.base.database as _database
from myai.base.database import Base

router = APIRouter(prefix='/api/myai/assistant/automations')
logger = logging.getLogger(__name__)
_lock = threading.RLock()
# The wish for every device of the account, in the person's preferences (travels with the device sync).
WISH = 'myai_automation_pause'
_loop = None


class AutomationPause(Base):
    __tablename__ = 'myai_automation_pause'
    owner = Column(String, primary_key=True)
    since = Column(DateTime, nullable=False)


class AutomationPausePeer(Base):
    """Paket P: the paired devices of a person that synced at least once and so follow the pause. Only with one of
    them the note speaks of all devices."""

    __tablename__ = 'myai_automation_pause_peers'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String, primary_key=True)


def init_store(db):
    """At the app's start and the desktop timer's (background_once), like the other stores: never inside a read."""
    AutomationPause.__table__.create(db.connection(), checkfirst=True)
    AutomationPausePeer.__table__.create(db.connection(), checkfirst=True)


def _session(sessions=None):
    return (sessions or _database.SessionLocal)()


def _missing(error):
    # A database from before the table, read before the start created it: nothing can be paused there yet.
    return 'no such table' in str(error)


def paused_owners():
    """Everyone whose automations are paused on this device."""
    try:
        with _session() as db:
            return {owner for (owner,) in db.query(AutomationPause.owner)}
    except OperationalError as error:
        if _missing(error):
            return set()
        raise


def _row(owner, sessions=None):
    try:
        with _session(sessions) as db:
            row = db.get(AutomationPause, owner)
            return None if row is None else row.since
    except OperationalError as error:
        if _missing(error):
            return None
        raise


def paused(owner):
    return _row(owner) is not None


def _other_devices(owner, sessions=None):
    """Whether the person has another paired device that follows the pause (it synced at least once). Unknown
    counts as no: the note then promises nothing about other devices."""
    from myai.app.device_sync_store import DevicePeer

    try:
        with _session(sessions) as db:
            return (
                db.query(DevicePeer.pin_hex)
                .join(
                    AutomationPausePeer,
                    (AutomationPausePeer.owner == DevicePeer.owner)
                    & (AutomationPausePeer.pin_hex == DevicePeer.pin_hex),
                )
                .filter(DevicePeer.owner == owner)
                .first()
                is not None
            )
    except OperationalError as error:
        if _missing(error):
            return False
        raise


def remember_peer(owner, pin_hex, sessions=None):
    """After a sync with this paired device: it follows the pause from now on."""
    with _session(sessions) as db:
        init_store(db)
        known = db.get(AutomationPausePeer, (owner, pin_hex))
        if known is None:
            db.add(AutomationPausePeer(owner=owner, pin_hex=pin_hex))
        db.commit()


def state(owner, sessions=None):
    since = _row(owner, sessions)
    return {
        'paused': since is not None,
        'since': since.replace(tzinfo=timezone.utc).isoformat() if since else None,
        'other_devices': _other_devices(owner, sessions),
    }


def _stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec='microseconds')


def clean_wish(value):
    """The wish as stored and synced: {'paused': bool, 'at': UTC time with microseconds}; raises ValueError."""
    if (
        not isinstance(value, dict)
        or set(value) != {'paused', 'at'}
        or type(value['paused']) is not bool
        or not isinstance(value['at'], str)
        or len(value['at']) > 40
    ):
        raise ValueError('invalid pause')
    try:
        at = datetime.fromisoformat(value['at'])
    except ValueError as error:
        raise ValueError('invalid pause time') from error
    if at.tzinfo is None or at.utcoffset() != timedelta(0):
        raise ValueError('invalid pause time')
    return {'paused': value['paused'], 'at': _stamp(at)}


def wish_of(prefs):
    """The wish in these owner preferences, or None (never switched, or unreadable)."""
    try:
        return clean_wish(prefs.get(WISH)) if isinstance(prefs, dict) and prefs.get(WISH) is not None else None
    except ValueError:
        return None


def forget_owner(owner):
    """A deleted person's pause goes with them: here, and the wish in their preferences, so that neither the next
    start nor a new account of the same name begins paused."""
    from myai.api.prefs_routes import _load, _prefs_lock, _save

    with _lock:
        try:
            with _session() as db:
                db.query(AutomationPause).filter_by(owner=owner).delete()
                db.query(AutomationPausePeer).filter_by(owner=owner).delete()
                db.commit()
        except OperationalError as error:
            if not _missing(error):
                raise
        with _prefs_lock:
            prefs = _load(strict=True)
            users = prefs.get('_users')
            mine = users.get(owner) if isinstance(users, dict) else None
            if isinstance(mine, dict) and WISH in mine:
                del mine[WISH]
                _save(prefs)


def renamed(old, new):
    """After an account was renamed (``auth_routes``): the pause here goes with the name like the wish in the
    preferences did, and the new name follows that wish at once. Nothing stays behind under the old name."""
    with _lock:
        try:
            with _session() as db:
                init_store(db)
                for model in (AutomationPause, AutomationPausePeer):
                    db.query(model).filter_by(owner=old).update({'owner': new}, synchronize_session=False)
                db.commit()
        except OperationalError as error:
            if not _missing(error):
                raise
        follow(new)


def pause(owner, sessions=None):
    """Stop everything here at once (a run going on for this person is ended by ``stop_runs``, on the event loop)."""
    with _lock:
        with _session(sessions) as db:
            init_store(db)  # normally made at the start; a database from before gets it here, not a server error
            if db.get(AutomationPause, owner) is None:
                db.add(AutomationPause(owner=owner, since=datetime.now(timezone.utc).replace(tzinfo=None)))
            db.commit()
    _refresh_briefing_notices()
    return state(owner, sessions)


def resume(owner, sessions=None):
    """Everything as before; a run whose time fell into the pause is skipped first, so the planners do not catch
    it up. What was due or waiting before the pause goes on as before; mail rules go on where they stood."""
    from myai import schedules
    from myai.app import briefing_schedule
    from myai.upkeep import runner as upkeep_runner

    with _lock:
        now = datetime.now(timezone.utc)
        since = _row(owner, sessions)
        if since is not None:
            since = since.replace(tzinfo=timezone.utc)
            schedules.skip_missed(owner, now, since)
            briefing_schedule.skip_missed(owner, now, since)
        # Mail rules go on where they stood (mail_workflows): no mail is lost.
        # „Automatisch lernen“ does not look right away, only at its usual pace.
        upkeep_runner.hold(owner)
        with _session(sessions) as db:
            init_store(db)
            db.query(AutomationPause).filter_by(owner=owner).delete()
            db.commit()
    from myai import agent_work, agent_work_routes

    if agent_work.release_held(owner):
        agent_work_routes.soon(owner)
    _refresh_briefing_notices()
    return state(owner, sessions)


def stored_wish(owner):
    from myai.api.prefs_routes import _load_for_user

    return wish_of(_load_for_user(owner))


def follow(owner, read_wish=None, sessions=None):
    """This device takes the account's switch: 'paused' or 'resumed' when that changed something here, else None.

    Called where the wish is set (the route), where it arrives (the device sync) and at the start. The wish is read
    under the lock, so that of two callers at once the later one never brings back an older wish."""
    with _lock:
        wish = (read_wish or stored_wish)(owner)
        if wish is None:
            return None
        here = _row(owner, sessions) is not None
        if wish['paused'] and not here:
            pause(owner, sessions)
            return 'paused'
        if not wish['paused'] and here:
            resume(owner, sessions)
            return 'resumed'
    return None


def switch(owner, paused):
    """„Alle anhalten“ / „Alle fortsetzen“: the wish for every device, then this device follows it at once."""
    from myai.api.prefs_routes import _update_for_user

    def update(prefs):
        # Never older than what this device holds: the newer switch counts when two devices switch at once.
        now = datetime.now(timezone.utc)
        held = wish_of(prefs)
        if held is not None:
            now = max(now, datetime.fromisoformat(held['at']) + timedelta(microseconds=1))
        prefs[WISH] = {'paused': paused, 'at': _stamp(now)}

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
        follow(owner)
        return state(owner)


def follow_all(owner_exists=None):
    """At the start: what arrived while this device was off (or the sync before a crash) takes effect. A pause from
    before Paket P (only on this device) becomes the account's wish once, so the note says the truth. Only for
    accounts that exist: a deleted one is neither paused nor given a wish."""
    from myai.api.prefs_routes import _load, _update_for_user

    def exists(owner):
        return owner_exists is None or owner_exists(owner)

    users = _load().get('_users')
    users = users if isinstance(users, dict) else {}
    for owner in users:
        if exists(owner):
            follow(owner)
    for owner in paused_owners() - {owner for owner, prefs in users.items() if wish_of(prefs) is not None}:
        if not exists(owner):
            continue
        since = _row(owner)
        if since is None:
            continue
        seed = {'paused': True, 'at': _stamp(since.replace(tzinfo=timezone.utc))}
        _update_for_user(owner, lambda prefs, seed=seed: prefs.setdefault(WISH, seed), inherit_legacy=False)


def use_loop(loop):
    """The server's event loop: runs going on there are ended from the device sync's thread."""
    global _loop
    _loop = loop


async def stop_runs(owner):
    """End what runs for this person right now: automations, mail rules, a look of „Automatisch lernen“."""
    from myai import agent_work_routes, mail_workflows, schedules
    from myai.upkeep import runner as upkeep_runner

    await agent_work_routes.hold(owner)
    await schedules.stop_runs(owner)
    await mail_workflows.stop_runs(owner)
    upkeep_runner.stop(owner)  # a look of „Automatisch lernen“ going on ends without writing


def stop_soon(owner):
    """From another thread (the device sync): end this person's runs on the server's loop, without waiting."""
    loop = _loop
    if loop is not None and loop.is_running():
        asyncio.run_coroutine_threadsafe(stop_runs(owner), loop)


def _refresh_briefing_notices():
    """The desktop notice of the briefing at a closed app follows at once, not only at the next poll."""
    from myai.app import briefing_schedule

    try:
        briefing_schedule.refresh_closed_notices(datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001 - the next poll of the briefing planner does it again
        logger.warning('Die Briefing-Hinweise konnten gerade nicht angepasst werden.', exc_info=True)


class PauseInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    paused: StrictBool


def _owner(request):
    from myai.assistant import _owner as require_owner

    return require_owner(request)


@router.get('/pause')
def read_pause(request: Request):
    return state(_owner(request))


@router.put('/pause')
async def set_pause(body: PauseInput, request: Request):
    owner = _owner(request)
    result = await asyncio.to_thread(switch, owner, body.paused)
    if body.paused:
        await stop_runs(owner)
    return result
