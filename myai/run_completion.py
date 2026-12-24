"""The one way background work says that it ended: on this computer and, through the chat, on the phone.

``mark`` belongs into the transaction that saves how the run ended, so a saved end always has its phone notice.
``tell`` shows the desktop notice afterwards. Both go by the typed state (``myai.run_states``) and carry the run and
the place a tap opens; the text of a result never leaves the chat.

During the person's quiet hours (``phone_notices.QuietHours``) nothing speaks up: ``tell`` only notes that something
waits, and ``tell_waiting`` says so once afterwards, unless the person has read it all by then.
"""

import asyncio
import logging

from sqlalchemy import Column, DateTime, String

import myai.base.database as _database
from myai import phone_notices, run_states
from myai.base.database import Base, ChatMessage
from myai.schedule_runs import ScheduleRun

logger = logging.getLogger(__name__)
# Neither a result nor „nichts Neues“: the person has to look.
_TROUBLE = (run_states.FAILED, run_states.INTERRUPTED, run_states.OUTCOME_UNCLEAR, run_states.CANCELLED)


class WaitingNotice(Base):
    """This person's desktop notice waits for the end of the quiet window that began at ``since``."""

    __tablename__ = 'myai_waiting_notices'
    owner = Column(String, primary_key=True)
    since = Column(DateTime, nullable=False)


def init_store(db):
    WaitingNotice.__table__.create(db.connection(), checkfirst=True)


def forget_owner(db, owner):
    """A deleted person's quiet hours and what waited for their end, in the caller's transaction."""
    for model in (WaitingNotice, phone_notices.QuietHours):
        db.query(model).filter_by(owner=owner).delete(synchronize_session=False)


def needs_attention(state):
    return state in _TROUBLE or state == run_states.NEEDS_USER


def notice_kind(state, outcome):
    """The kind of the phone notice; these words travel with the device sync (``phone_notices.KINDS``)."""
    if state == run_states.NEEDS_USER:
        return 'approval'
    if state in _TROUBLE:
        return 'error'
    if outcome in (run_states.NO_REPLY, run_states.UNCHECKED, run_states.MAIL_FOUND, run_states.REPLY_FOUND):
        return 'reply'
    return 'nothing' if outcome == run_states.NOTHING else 'result'


def mark(db, owner, run_id, state, outcome, *, title, chat, message_id=None, document_id=None):
    """Note the end of this run for the phone, in the caller's transaction."""
    notice = phone_notices.mark_for(notice_kind(state, outcome), title, document_id)
    phone_notices.record(db, owner, chat, message_id, notice, run_id=run_id)


def _waits(owner):
    """Quiet hours right now: the notice is noted for their end."""
    with _database.SessionLocal() as db:
        since = phone_notices.quiet_since(db, owner)
        if since is None:
            return False
        if db.get(WaitingNotice, owner) is None:
            db.add(WaitingNotice(owner=owner, since=since))
            db.commit()
        return True


def _ended_quiet():
    """[(owner, state)] whose quiet hours are over: one notice each, about everything still unread."""
    from myai import mail_watch

    found = []
    with _database.SessionLocal() as db:
        for waiting in db.query(WaitingNotice).all():
            if phone_notices.quiet_since(db, waiting.owner) is not None:
                continue
            ended = (
                db.query(ScheduleRun.state, ChatMessage.meta_data)
                .outerjoin(ChatMessage, ChatMessage.id == ScheduleRun.message_id)
                .filter(ScheduleRun.owner == waiting.owner, ScheduleRun.ended_at >= waiting.since)
                .all()
            )
            unread = [state for state, meta in ended if meta is None or phone_notices.unread(meta)]
            if mail_watch.found_since(db, waiting.owner, waiting.since):
                unread.append(run_states.SUCCEEDED)
            if unread:
                found.append((waiting.owner, next(filter(needs_attention, unread), unread[0])))
            db.delete(waiting)
        db.commit()
    return found


async def tell_waiting():
    for owner, state in await asyncio.to_thread(_ended_quiet):
        await tell(owner, state)


async def tell(owner, state, schedule_id=''):
    """The desktop notice. The end is saved already, so one that fails is only logged.

    schedule_id: the automation a click on the notice opens (B23); several runs at once (``tell_waiting``) open the
    list. Only the id travels, never a title or a result.
    """
    from myai.app.desktop_notice import notify_desktop
    from myai.assistant_name import name_for

    try:
        if await asyncio.to_thread(_waits, owner):
            return
        name = await asyncio.to_thread(name_for, owner)
        kind = 'attention' if needs_attention(state) else True
        place = {'place': f'automation-{schedule_id}'} if schedule_id else {}
        await asyncio.to_thread(notify_desktop, schedule=kind, name=name, **place)
    except Exception:  # noqa: BLE001
        logger.warning('Hinweis zur Automation konnte nicht gezeigt werden.', exc_info=True)
