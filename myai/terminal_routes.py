"""Routes of the Terminal (``myai.terminal``) for MyAI's own page on this computer.

No model gets here: requests of MyAI's own tools are refused, whoever they speak for.
Who may: a signed-in person who may run commands on this device (``can_use_bash``, admins always) and who switched the
Terminal on, only from this computer itself. A terminal belongs to exactly one person; another person's is „not there“.
Switching it off ends their terminals.
"""

import asyncio
import base64
import json
import os
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy import Boolean, Column, DateTime, String, delete

from myai import terminal
from myai.api.auth_routes import SESSION_COOKIE
import myai.base.database as _database
from myai.base.database import Base, utcnow_naive
from myai.base.middleware import INTERNAL_TOOL_HEADER
from myai.coding_routes import CodingWorkspace, _may_run_commands

MAX_INPUT = 64 * 1024
CHECK_SECONDS = 2.0  # how soon an open page notices that it may no longer read
_FORWARDED = (
    'forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-real-ip', 'via', 'cf-connecting-ip', 'cf-ray', 'cf-visitor',
)  # fmt: skip
GONE = 'Dieses Terminal gibt es nicht mehr.'


class TerminalSetting(Base):
    """The person's switch, only for this device."""

    __tablename__ = 'terminal_settings'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


def init_store(db):
    TerminalSetting.__table__.create(db.connection(), checkfirst=True)


def forget_owner(db, owner) -> int:
    """A deleted account: its switch goes. After the commit, ``terminal.end_all(owner)`` ends its terminals."""
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('Person fehlt.')
    return db.execute(delete(TerminalSetting).where(TerminalSetting.owner == owner)).rowcount


def _enabled(owner) -> bool:
    with _database.SessionLocal() as db:
        row = db.get(TerminalSetting, owner)
        return row is not None and row.enabled is True


def _this_pc(request) -> bool:
    host = request.client.host if request.client else None
    refused = (*_FORWARDED, INTERNAL_TOOL_HEADER)
    return host in ('127.0.0.1', '::1') and not any(name in request.headers for name in refused)


def _person(request: Request):
    from myai.assistant import _owner as owner_of

    return owner_of(request)


def _possible(request, owner) -> bool:
    return (
        terminal.available()
        and _this_pc(request)
        and _may_run_commands(getattr(request.app.state, 'auth_manager', None), owner)
    )


def _allowed(request: Request, owner=Depends(_person)):
    if not _possible(request, owner):
        raise HTTPException(
            403, 'Das Terminal gibt es nur direkt am PC und nur für Personen, die dort Befehle ausführen dürfen.'
        )
    return owner


def _user(owner=Depends(_allowed)):
    if not _enabled(owner):
        raise HTTPException(
            403, 'Das Terminal ist ausgeschaltet. Du kannst es in den Einstellungen unter „Für Entwickler“ einschalten.'
        )
    return owner


def _signed_in(request, owner) -> bool:
    manager = getattr(request.app.state, 'auth_manager', None)
    try:
        return manager.get_username_for_token(request.cookies.get(SESSION_COOKIE)) == owner
    except AttributeError:
        return False


def _still_allowed(request, owner) -> bool:
    return _possible(request, owner) and _enabled(owner)


def _session(session_id: str, owner=Depends(_user)):
    session = terminal.get(owner, session_id)
    if session is None:
        raise HTTPException(404, GONE)
    return session


class _Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Switch(_Input):
    enabled: StrictBool


Size = Annotated[int, Field(strict=True, ge=1, le=1000)]


class Start(_Input):
    cols: Size = 80
    rows: Size = 24
    folder: StrictStr | None = None  # one of the person's project folders; without it their home folder


class Text(_Input):
    text: Annotated[StrictStr, Field(min_length=1, max_length=MAX_INPUT)]


class Window(_Input):
    cols: Size
    rows: Size


router = APIRouter(prefix='/api/myai/terminal', tags=['terminal'])


def _shown(session):
    return {'id': session.id, 'title': session.title, 'running': session.running}


def _folders(owner):
    with _database.SessionLocal() as db:
        rows = db.query(CodingWorkspace).filter(CodingWorkspace.owner == owner).order_by(CodingWorkspace.label).all()
        return [{'id': row.id, 'label': row.label, 'path': row.path} for row in rows]


@router.get('')
def state(request: Request, owner=Depends(_person)):
    possible = _possible(request, owner)
    enabled = possible and _enabled(owner)
    return {
        'possible': possible,
        'enabled': enabled,
        'terminals': [_shown(session) for session in terminal.sessions(owner)] if enabled else [],
        'folders': [{'id': row['id'], 'label': row['label']} for row in _folders(owner)] if enabled else [],
    }


@router.put('')
def switch(body: Switch, owner=Depends(_allowed)):
    with _database.SessionLocal.begin() as db:
        row = db.get(TerminalSetting, owner) or TerminalSetting(owner=owner)
        row.enabled, row.updated_at = body.enabled, utcnow_naive()
        db.add(row)
    if not body.enabled:
        terminal.end_all(owner)
    return {'enabled': body.enabled}


@router.post('/sessions', status_code=201)
def start(body: Start, owner=Depends(_user)):
    title, path = 'Terminal', None
    if body.folder is not None:
        chosen = next((row for row in _folders(owner) if row['id'] == body.folder), None)
        if chosen is None or not os.path.isdir(chosen['path']):
            raise HTTPException(404, 'Diesen Projektordner gibt es nicht mehr.')
        title, path = chosen['label'], chosen['path']
    try:
        return _shown(
            terminal.start(
                owner, title=title, cwd=path, cols=body.cols, rows=body.rows, allowed=lambda: _enabled(owner)
            )
        )
    except terminal.TerminalError as error:
        raise HTTPException(409, str(error)) from None
    except (OSError, ImportError):
        raise HTTPException(500, 'Das Terminal ließ sich nicht starten.') from None


@router.get('/sessions/{session_id}/output')
async def output(request: Request, after: Annotated[int, Query(ge=0)] = 0, session=Depends(_session)):
    """What the terminal writes, as events: first up to where it was already shown once, then the output, then the end.
    It stops soon after signing out, and terminals end when the right or the switch is taken away."""

    async def events():
        yield f'data: {json.dumps({"seen": session.seen})}\n\n'
        checked = time.monotonic()
        async for part in session.follow(after, CHECK_SECONDS):
            if time.monotonic() - checked >= CHECK_SECONDS:
                if not _signed_in(request, session.owner):
                    return
                if not await asyncio.to_thread(_still_allowed, request, session.owner):
                    await asyncio.to_thread(terminal.end_all, session.owner)
                    return
                checked = time.monotonic()
            if part is None:
                yield ': \n\n'
            else:
                begin, data = part
                yield f'data: {json.dumps({"from": begin, "data": base64.b64encode(data).decode()})}\n\n'
        yield 'data: {"ended": true}\n\n'

    return StreamingResponse(events(), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})


@router.post('/sessions/{session_id}/input', status_code=204)
def write(body: Text, session=Depends(_session)):
    try:
        session.write(body.text)
    except terminal.TerminalError as error:
        raise HTTPException(409, str(error)) from None


@router.post('/sessions/{session_id}/size', status_code=204)
def resize(body: Window, session=Depends(_session)):
    session.resize(body.cols, body.rows)


@router.delete('/sessions/{session_id}', status_code=204)
async def end(session=Depends(_session)):
    await asyncio.to_thread(terminal.end, session.owner, session.id)
