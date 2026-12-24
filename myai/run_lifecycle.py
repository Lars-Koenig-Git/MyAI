"""Lifetime of an active conversational run, without persisted background work."""

import asyncio
import secrets
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

from fastapi import HTTPException

IDLE_SECONDS = 900
# The page waits and sends the message again by itself: an answer is under way in this chat, in another window perhaps.
CHAT_BUSY = 'CHAT_BUSY'
BUSY_MESSAGE = 'In diesem Chat entsteht gerade noch eine Antwort.'
_active = {}
_activity = {}
_web_revisions = {}


@dataclass
class RunHandle:
    task: asyncio.Task
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    reason: str | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    activity_key: tuple | None = None
    web_authority: dict | None = None
    research: str = ''  # the question of a research in the chat, shown under „Läuft gerade“


def researches(owner):
    """(session id, question) of the researches this person's chats are doing right now."""
    return [(sid, handle.research) for (who, sid), handle in _active.items() if who == owner and handle.research]


def touch_conversation(owner, session_id):
    """Count an accepted user message, not model tokens or tool progress."""
    key = (owner, session_id)
    if session_id and key in _activity:
        _activity[key] = asyncio.get_running_loop().time()


class ChatBusy(HTTPException):
    def __init__(self):
        super().__init__(409, BUSY_MESSAGE)


def is_running(owner, session_id):
    return (owner, session_id) in _active


@asynccontextmanager
async def manage_run(owner, session_id, *, activity_session_id=None, web_authority=None):
    """Register the current streaming task until completion, cancellation or timeout."""
    key = (owner, session_id)
    if key in _active:
        raise ChatBusy()
    activity_key = (owner, activity_session_id or session_id)
    _activity.setdefault(activity_key, asyncio.get_running_loop().time())
    handle = RunHandle(task=asyncio.current_task(), activity_key=activity_key, web_authority=web_authority)
    _active[key] = handle

    async def expire():
        while _active.get(key) is handle and handle.reason is None and not handle.task.done():
            remaining = IDLE_SECONDS - (asyncio.get_running_loop().time() - _activity[activity_key])
            if remaining <= 0:
                handle.reason = "timeout"
                handle.task.cancel()
                return
            await asyncio.sleep(remaining)

    watchdog = asyncio.create_task(expire())
    try:
        yield handle
    finally:
        if web_authority is not None:
            web_authority['active'] = False
        if _active.get(key) is handle:
            del _active[key]
        if not any(other.activity_key == activity_key for other in _active.values()):
            _activity.pop(activity_key, None)
        watchdog.cancel()
        try:
            with suppress(asyncio.CancelledError):
                await watchdog
        finally:
            handle.finished.set()


async def cancel_run(owner, session_id, token):
    """Cancel only this owner's active run; return False without disclosing other owners."""
    handle = _active.get((owner, session_id))
    if (
        handle is None
        or handle.task.done()
        or not isinstance(token, str)
        or not secrets.compare_digest(handle.token.encode(), token.encode())
    ):
        return False
    if handle.reason is None:
        handle.reason = "stopped"
        handle.task.cancel()
    return True


async def cancel_owned_run(owner, session_id):
    """Internal cancellation after an authenticated work record was invalidated."""
    handle = _active.get((owner, session_id))
    if not handle or handle.task.done():
        return False
    if handle.reason is None:
        handle.reason = 'stopped'
        handle.task.cancel()
    return True


def web_revision(owner):
    return _web_revisions.get(owner, 0)


def cancel_web_runs(owner):
    _web_revisions[owner] = web_revision(owner) + 1
    for (run_owner, _), handle in _active.items():
        authority = handle.web_authority
        if run_owner == owner and authority and authority['enabled']:
            # A worker can still be unwinding after its asyncio task is cancelled.
            # Re-enabling web access must not restore this run's old permission.
            authority['active'] = False
            if handle.reason is None and not handle.task.done():
                handle.reason = 'web_disabled'
                handle.task.cancel()
