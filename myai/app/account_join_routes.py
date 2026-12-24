"""U7 routes: sign in on a new device with the account, and see whether this device is ready.

The /api/auth/myai-join routes work without a login, but only while this
MyAI has no account yet (first start). The browser never sees an address: a
found device, or one named by a QR link, is a short-lived token here.
"""

import json
from datetime import UTC
import os
import secrets
import socket
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr
from sqlalchemy.exc import SQLAlchemyError

from myai.base.database import SessionLocal
from myai.assistant import _owner

from myai.app import account_join, account_password, account_store
from myai.app.account_join_service import apply_join, qr_image
from myai.app.account_join_start import (
    MAX_TRIES_PER_DEVICE,
    NOT_FOUND,
    REMOTE_HINT,
    discover_and_name,
    error_text,
    name,
    password_problem,
    read_link,
    start_join,
    this_device,
)
from myai.app.backup_gate import BackupBusy, gate
from myai.app.network import network_access

public_router = APIRouter(prefix='/api/auth/myai-join')
router = APIRouter(prefix='/api/myai/assistant/devices/account')
DISCOVERY_ENV = 'MYAI_JOIN_DISCOVERY_ADDRESS'  # Only the browser check points this at 127.0.0.1.
_FOUND_SECONDS = 300
_found = {}
_found_lock = threading.Lock()
_joining = threading.Lock()
_wrong = {}  # found device -> wrong passwords in this start


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    link: StrictStr = Field(max_length=account_join.MAX_LINK)


class JoinRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    device: StrictStr = Field(pattern=r'^[A-Za-z0-9_-]{16,64}$')
    password: StrictStr = Field(min_length=1, max_length=1024)


def _first_start(request):
    auth = request.app.state.auth_manager
    if auth.is_configured:
        raise HTTPException(409, 'Auf diesem Gerät gibt es schon ein Konto. Melde dich damit an.')
    return auth


def _guarded_connect(address, timeout):
    host, port = address
    with network_access(f'https://{host}:{port}'):
        return socket.create_connection((host, port), timeout)


def _remember(found):
    """[(Found, name, code or None)] -> [{'id', 'name'}] with short-lived tokens; old tokens go."""
    now = time.monotonic()
    devices = []
    with _found_lock:
        for token, entry in list(_found.items()):
            if now - entry[2] > _FOUND_SECONDS:
                del _found[token]
        for item, label, code in found:
            token = secrets.token_urlsafe(18)
            _found[token] = (item, label, now, code)
            devices.append({'id': token, 'name': label})
    return devices


@public_router.post('/search')
def search(request: Request):
    _first_start(request)
    try:
        found = discover_and_name(address=os.environ.get(DISCOVERY_ENV) or None)
    except (OSError, PermissionError, ValueError):
        found = []
    devices = _remember([(item, label, None) for item, label in found])
    return {'devices': devices, 'help': NOT_FOUND if not devices else '', 'remote': REMOTE_HINT}


@public_router.post('/link')
def link(body: LinkRequest, request: Request):
    """A QR link from the other device: no search, the code goes along with the password."""
    _first_start(request)
    target = read_link(body.link)
    if target is None:
        raise HTTPException(422, 'Dieser QR-Code passt nicht zu MyAI. Such dein anderes Gerät im WLAN.')
    found, code, label = target
    return {'devices': _remember([(found, label, code)])}


@public_router.post('')
def join(body: JoinRequest, request: Request):
    auth = _first_start(request)
    with _found_lock:
        entry = _found.get(body.device)
    if entry is None:
        raise HTTPException(404, 'Bitte noch einmal suchen.')
    found, label, _, code = entry
    problem = password_problem(body.password, protected=False)
    if problem:
        raise HTTPException(422, problem)
    where = (found.host, found.instance)  # the answering address too, not only the id it chose
    wrong = _wrong.get(where, 0)
    if wrong >= MAX_TRIES_PER_DEVICE:
        raise HTTPException(429, f'Mit „{label}“ hat es zu oft nicht geklappt. Prüfe, ob das dein MyAI ist.')
    if not _joining.acquire(blocking=False):
        raise HTTPException(409, 'Die Anmeldung läuft schon. Einen Moment bitte.')
    try:
        try:
            joined = start_join(found, body.password, code=code, connect=_guarded_connect)
        except account_join.WrongPassword as exc:
            _wrong[where] = wrong + 1
            raise HTTPException(401, error_text(exc, label, wrong_before=wrong)) from None
        except (account_join.Locked, account_join.SwitchedOff) as exc:
            raise HTTPException(429, error_text(exc, label)) from None
        except account_join.Declined as exc:
            raise HTTPException(403, error_text(exc, label)) from None
        except account_join.CodeExpired as exc:
            with _found_lock:
                _found.pop(body.device, None)
            raise HTTPException(410, error_text(exc, label)) from None
        except (account_join.JoinError, OSError, PermissionError, ValueError) as exc:
            raise HTTPException(502, error_text(exc, label)) from None
        username = joined['username']
        try:
            # The account exists here only together with the pairing, or not at all.
            with gate.request(), SessionLocal.begin() as db:
                account_store.init_store(db)
                pin = apply_join(db, username, joined, account_password.directory_for(SessionLocal))
                if not auth.setup(username, body.password):
                    raise _AlreadySetUp()
        except _AlreadySetUp:
            raise HTTPException(409, 'Auf diesem Gerät gibt es schon ein Konto. Melde dich damit an.') from None
        except (BackupBusy, SQLAlchemyError, ValueError):
            raise HTTPException(
                500, f'Die Anmeldung bei „{label}“ hat nicht geklappt. Versuch es noch einmal.'
            ) from None
        runner = getattr(request.app.state, 'device_sync', None)
        if runner is not None:
            runner.wake(username, pin)
        with _found_lock:
            _found.clear()
        return {'username': username, 'device': label}
    finally:
        _joining.release()


class _AlreadySetUp(Exception):
    pass


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    allow: StrictBool


def _service(request):
    return getattr(request.app.state, 'account_join', None)


@router.get('')
def status(request: Request, owner=Depends(_owner)):
    """Whether another device can join through this one now, and which paired devices belong to the account."""
    service = _service(request)
    lockout = service.lockout.state() if service is not None else {'failures': 0, 'last': 0, 'off': False}
    try:
        with SessionLocal() as db:
            account_store.init_store(db)
            devices = account_store.account_peers(db, owner)
            previous = _previous_data(db, owner)
            failures, last_failure = _recent_failures(db, owner)
            password_news = _latest(db, owner, 'password')
    except SQLAlchemyError:
        devices, previous, failures, last_failure, password_news = {}, None, 0, None, None
    return {
        'ready': service is not None and service.account() is not None,
        'open': service is not None and service.active(),
        'joining_off': lockout['off'],
        'failures': failures,
        'last_failure': last_failure,
        'this_device': name(this_device()),
        'account_devices': [{'pin': pin, 'name': name(kind)} for pin, kind in sorted(devices.items())],
        'previous_data': previous,
        'password_notice': account_password.newer_notice(SessionLocal),
        'password_news': password_news,
        'code': _code_state(service),
    }


def _code_state(service):
    state, seconds = service.code.state() if service is not None else ('none', 0)
    return {'state': state, 'seconds': seconds}


@router.post('/code')
def show_code(request: Request, owner=Depends(_owner)):
    """„Gerät hinzufügen“: a fresh QR code; it lasts three minutes, one device, and ends when the display closes."""
    service = _service(request)
    if service is None or service.lockout.disabled():
        raise HTTPException(409, 'Anmelden neuer Geräte ist hier gerade nicht möglich.')
    service.heartbeat()  # The person opened „Gerät hinzufügen“ on this page just now.
    try:
        link = service.show_code()
    except (OSError, ValueError):
        raise HTTPException(
            409,
            'Für den QR-Code muss dieses Gerät mit deinem WLAN verbunden sein. Prüfe das WLAN und versuch es noch einmal.',
        ) from None
    if link is None:
        raise HTTPException(
            409, 'Dieses Gerät ist gerade nicht bereit. Lass MyAI hier offen und versuch es noch einmal.'
        )
    shown = {'qr': qr_image(link), **_code_state(service)}
    if os.environ.get(DISCOVERY_ENV) == '127.0.0.1':
        shown['link'] = link  # Only the browser check reads the link; everyone else sees the picture.
    return shown


@router.delete('/code')
def close_code(request: Request, owner=Depends(_owner)):
    """The QR display closed: its code is gone."""
    service = _service(request)
    if service is not None:
        service.code.close()
    return _code_state(service)


FAILED_ATTEMPT = 'Ein Gerät hat versucht, sich mit einem falschen Passwort anzumelden.'


def _recent_failures(db, owner):
    """Wrong join passwords of the last day, from the protocol (a later success does not hide them)."""
    from datetime import datetime, timedelta

    from myai.base.database import PendingExternalAction

    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    rows = (
        db.query(PendingExternalAction)
        .filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.domain == 'device_setup',
            PendingExternalAction.action == 'join',
            PendingExternalAction.status == 'declined',
            PendingExternalAction.created_at >= since,
        )
        .all()
    )
    times = [row.created_at for row in rows if FAILED_ATTEMPT in (row.payload or '')]
    return len(times), int(max(times).replace(tzinfo=UTC).timestamp()) if times else None


def _previous_data(db, owner):
    return _latest(db, owner, 'previous')


def _latest(db, owner, action):
    from myai.base.database import PendingExternalAction

    row = (
        db.query(PendingExternalAction)
        .filter_by(owner=owner, domain='device_setup', action=action)
        .order_by(PendingExternalAction.created_at.desc())
        .first()
    )
    if row is None:
        return None
    try:
        return json.loads(row.payload)['summary']
    except (TypeError, ValueError, KeyError):
        return None


@router.get('/request')
def pending(request: Request, owner=Depends(_owner)):
    """The open MyAI page asks for a join question; this also keeps joining open while the page is open."""
    service = _service(request)
    if service is None:
        return {'request': None}
    if request.query_params.get('present') == '1':
        service.heartbeat()  # Only a visible, focused page keeps joining open.
    return {'request': service.requests.pending(), 'password_notice': account_password.newer_notice(SessionLocal)}


@router.post('/request/{identifier}')
def decide(identifier: str, body: Decision, request: Request, owner=Depends(_owner)):
    service = _service(request)
    if service is None or not service.requests.decide(identifier, body.allow):
        raise HTTPException(404, 'Diese Anfrage ist nicht mehr offen.')
    return {'state': 'allowed' if body.allow else 'declined'}


@router.post('/joining')
def switch_on(request: Request, owner=Depends(_owner)):
    """The person turns joining back on after too many wrong passwords."""
    service = _service(request)
    if service is None:
        raise HTTPException(409, 'Anmelden neuer Geräte ist hier nicht verfügbar.')
    service.lockout.enable()
    return {'joining_off': False}
