"""Separate, owner- and selected-calendar-bound OAuth write capabilities.

The provider grants event access more broadly than one calendar.  Callers must
use only the returned remote calendar and recheck the version immediately
before a provider write. Tokens must never be exposed in a response or log.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import secrets
import threading
import time
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from myai.base.database import CalendarAccount, CalendarCal, PendingExternalAction
from myai import calendar_connectors as read
from myai.calendar_transport import CalendarTokenClient
from myai.desktop_oauth import loopback_redirect, pkce_pair, session_fingerprint

GOOGLE_WRITE = 'https://www.googleapis.com/auth/calendar.events'
SCOPES = {'google': f'openid email profile {GOOGLE_WRITE}', 'microsoft': 'offline_access User.Read Calendars.ReadWrite'}
PREFIX = 'write-'
DOMAIN = 'calendar_write'
_HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
_lock = threading.RLock()
_logins = {}


@dataclass
class _Login:
    state: str
    session: bytes
    redirect: str
    client_id: str
    verifier: str
    expires: float
    binding: tuple
    used: bool = False


def _id(owner, calendar_id):
    return PREFIX + hashlib.sha256(json.dumps([owner, calendar_id]).encode()).hexdigest()


def _binding(db, owner, calendar_id):
    cal = db.query(CalendarCal).filter_by(owner=owner, id=calendar_id).first()
    if not cal or cal.source not in read.PROVIDERS or not cal.remote_id:
        return None
    account = (
        db.query(CalendarAccount).filter_by(id=cal.account_id, owner=owner, provider=cal.source, enabled=True).first()
    )
    if not account or not account.id.startswith(read.MANAGED_PREFIX):
        return None
    # The local ID is the selection, and creation times invalidate deselection,
    # disconnection and subsequent recreation with the same deterministic IDs.
    return (account.id, cal.id, cal.source, cal.remote_id, str(account.created_at), str(cal.created_at))


def _metadata(row):
    try:
        data = json.loads(row.oauth_access_token or '')
        if (
            not isinstance(data, dict)
            or not isinstance(data.get('binding'), list)
            or not isinstance(data.get('version'), str)
            or not isinstance(data.get('access'), str)
        ):
            return None
        return data
    except (TypeError, ValueError):
        return None


def list_targets(owner):
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return []
    owner = read.calendar_owner(owner)
    with read.SessionLocal() as db:
        result = []
        for cal in db.query(CalendarCal).filter_by(owner=owner).order_by(CalendarCal.name, CalendarCal.id).all():
            binding = _binding(db, owner, cal.id)
            if not binding:
                continue
            row = (
                db.query(CalendarAccount)
                .filter_by(id=_id(owner, cal.id), owner=owner, provider='write-' + cal.source)
                .first()
            )
            data = _metadata(row) if row else None
            result.append(
                {
                    'calendar_id': cal.id,
                    'account_id': cal.account_id,
                    'provider': cal.source,
                    'name': cal.name,
                    'authorized': bool(data and tuple(data['binding']) == binding),
                }
            )
        return result


def authorize(owner, calendar_id, request: Request):
    owner = read.calendar_owner(owner)
    if os.environ.get('MYAI_RUNTIME') == 'android':
        raise HTTPException(409, 'Die native Kalenderanmeldung ist auf Android noch nicht verfügbar.')
    with read.SessionLocal() as db:
        binding = _binding(db, owner, calendar_id)
    if not binding:
        raise HTTPException(404, 'Ausgewählter Kalender wurde nicht gefunden.')
    provider = binding[2]
    config = read._provider_config(provider)
    if not config['client_id']:
        raise HTTPException(400, 'Kalenderanmeldung ist nicht eingerichtet.')
    try:
        CalendarTokenClient(provider, tenant=read._microsoft_tenant())
    except ValueError:
        raise HTTPException(400, 'Ungültiger Microsoft-Mandant') from None
    session = session_fingerprint(request)
    redirect = loopback_redirect(request, f'/api/myai/calendar/write/oauth/{provider}/callback')
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for key in [key for key, login in _logins.items() if login.expires <= now]:
            del _logins[key]
        key = (owner, provider)
        if key not in _logins and len(_logins) >= 128:
            raise HTTPException(429, 'Zu viele Anmeldeversuche')
        _logins[key] = _Login(state, session, redirect, config['client_id'], verifier, now + 600, binding)
    params = {
        'client_id': config['client_id'],
        'redirect_uri': redirect,
        'response_type': 'code',
        'scope': SCOPES[provider],
        'state': state,
        'code_challenge': challenge,
        'code_challenge_method': 'S256',
        'prompt': 'consent' if provider == 'google' else 'select_account',
    }
    if provider == 'google':
        params['access_type'] = 'offline'
    else:
        params['response_mode'] = 'query'
    return RedirectResponse(config['authorize_url'] + '?' + urlencode(params), headers=_HEADERS)


def _result(provider, error=''):
    return RedirectResponse(
        '/?' + urlencode({'myai_calendar_write': error or 'connected'}), status_code=303, headers=_HEADERS
    )


def _tokens(provider, tokens):
    if not isinstance(tokens, dict):
        raise ValueError('Invalid token response')
    access, refresh, expires = (tokens.get(k) for k in ('access_token', 'refresh_token', 'expires_in'))
    if (
        not all(
            isinstance(t, str) and 1 <= len(t) <= 16384 and all(33 <= ord(c) < 127 for c in t)
            for t in (access, refresh)
        )
        or type(expires) is not int
        or not 1 <= expires <= 31536000
    ):
        raise ValueError('Incomplete credentials')
    granted = set(str(tokens.get('scope', '')).split())
    if provider == 'google':
        valid = GOOGLE_WRITE in granted
    else:
        names = {s.lower().removeprefix('https://graph.microsoft.com/') for s in granted}
        valid = {'user.read', 'calendars.readwrite'}.issubset(names)
    if not valid:
        raise ValueError('Write permission declined')
    return access, refresh, expires


async def callback(provider, *, owner, request: Request, code=None, state=None, error=None):
    if provider not in read.PROVIDERS:
        raise HTTPException(404, 'Unknown calendar provider')
    owner = read.calendar_owner(owner)
    session = session_fingerprint(request)
    redirect = loopback_redirect(request, f'/api/myai/calendar/write/oauth/{provider}/callback')
    config = read._provider_config(provider)
    key = (owner, provider)
    with _lock:
        login = _logins.get(key)
        if (
            not login
            or login.used
            or login.expires <= time.monotonic()
            or not state
            or not state.isascii()
            or not secrets.compare_digest(login.state, state)
            or not secrets.compare_digest(login.session, session)
            or login.redirect != redirect
            or login.client_id != config['client_id']
        ):
            return _result(provider, 'invalid_state')
        login.used = True
    try:
        if error or not code or len(code) > 4096:
            return _result(provider, 'provider_error')
        form = {
            'code': code,
            'client_id': config['client_id'],
            'redirect_uri': redirect,
            'grant_type': 'authorization_code',
            'code_verifier': login.verifier,
        }
        if config['client_secret']:
            form['client_secret'] = config['client_secret']
        if provider == 'microsoft':
            form['scope'] = SCOPES[provider]
        client = CalendarTokenClient(provider, tenant=read._microsoft_tenant())
        response = await client.post(config['token_url'], data=form)
        response.raise_for_status()
        access, refresh, expires = _tokens(provider, response.json())
        response = await client.identity(access)
        response.raise_for_status()
        identity = response.json()
        subject = identity.get('id') if isinstance(identity, dict) else None
        if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
            raise ValueError('Invalid identity')
        expected = read.MANAGED_PREFIX + hashlib.sha256(json.dumps([owner, provider, subject]).encode()).hexdigest()
        if not secrets.compare_digest(expected, login.binding[0]):
            return _result(provider, 'wrong_account')
        try:
            catalog, revision = await read._selection_catalog(owner, login.binding[0])
        except HTTPException:
            return _result(provider, 'calendar_check_failed')
        remote = catalog.get(login.binding[3])
        writable = isinstance(remote, dict) and (
            remote.get('accessRole') in ('owner', 'writer') if provider == 'google' else remote.get('canEdit') is True
        )
        if not writable:
            return _result(provider, 'calendar_not_writable')
        with _lock, read.SessionLocal() as db:
            if db.get_bind().dialect.name == 'sqlite':
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            account = db.query(CalendarAccount).filter_by(id=login.binding[0], owner=owner).first()
            if (
                os.environ.get('MYAI_RUNTIME') == 'android'
                or not account
                or read._account_revision(account) != revision
                or _logins.get(key) is not login
                or login.expires <= time.monotonic()
                or read._provider_config(provider) != config
                or _binding(db, owner, login.binding[1]) != login.binding
            ):
                return _result(provider, 'invalid_state')
            row = db.query(CalendarAccount).filter_by(id=_id(owner, login.binding[1]), owner=owner).first()
            if row is None:
                row = CalendarAccount(
                    id=_id(owner, login.binding[1]), owner=owner, provider='write-' + provider, enabled=False
                )
                db.add(row)
            row.oauth_access_token = json.dumps(
                {'access': access, 'binding': login.binding, 'version': secrets.token_urlsafe(32)}
            )
            row.oauth_refresh_token = refresh
            row.oauth_token_expiry = str(int(time.time()) + expires)
            db.commit()
        return _result(provider)
    except (httpx.HTTPError, ValueError, OSError):
        return _result(provider, 'token_exchange_failed')
    finally:
        with _lock:
            if _logins.get(key) is login:
                del _logins[key]


def assert_current(db, owner, calendar_id, version, token=None):
    """Check a grant within the caller's transaction; never contact a provider."""
    owner = read.calendar_owner(owner)
    if not isinstance(version, str) or not version.isascii():
        return False
    binding = _binding(db, owner, calendar_id)
    if not binding:
        return False
    row = (
        db.query(CalendarAccount)
        .filter_by(id=_id(owner, calendar_id), owner=owner, provider='write-' + binding[2])
        .first()
    )
    data = _metadata(row) if row else None
    return bool(
        data
        and tuple(data['binding']) == binding
        and secrets.compare_digest(data['version'], version)
        and (token is None or (isinstance(token, str) and data['access'] == token))
    )


def _check_in_flight(db, owner, calendar_ids):
    if not calendar_ids:
        return
    rows = db.query(PendingExternalAction.payload).filter_by(owner=owner, domain=DOMAIN, status='executing')
    for (payload,) in rows:
        try:
            affected = json.loads(payload)['snapshot']['calendar_id']
        except (TypeError, ValueError, KeyError):
            affected = None
        if affected is None or affected in calendar_ids:
            raise HTTPException(409, 'Eine bestätigte Kalenderänderung läuft noch. Versuche es kurz danach erneut.')


def revoke_targets(db, owner, *, account_id, selected_ids=None):
    """Remove capabilities in the caller's account/selection transaction."""
    owner = read.calendar_owner(owner)
    keep = set(selected_ids) if selected_ids is not None else set()
    rows = db.query(CalendarAccount).filter(CalendarAccount.owner == owner, CalendarAccount.id.startswith(PREFIX)).all()
    revoked = []
    for row in rows:
        data = _metadata(row)
        binding = data.get('binding') if data else None
        if isinstance(binding, list) and len(binding) >= 2 and binding[0] == account_id and binding[1] not in keep:
            revoked.append((binding[1], row))
    _check_in_flight(db, owner, {calendar_id for calendar_id, _ in revoked})
    for _, row in revoked:
        db.delete(row)


def forget_logins(owner):
    """Consent that is still under way for a deleted person goes too."""
    with _lock:
        for key in [key for key in _logins if key[0] == owner]:
            del _logins[key]


def revoke(owner, calendar_id):
    owner = read.calendar_owner(owner)
    with _lock, read.SessionLocal() as db:
        if db.get_bind().dialect.name == 'sqlite':
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        _check_in_flight(db, owner, {calendar_id})
        row = db.query(CalendarAccount).filter_by(id=_id(owner, calendar_id), owner=owner).first()
        if row:
            db.delete(row)
            db.commit()
        # Cancel an in-flight consent even if there is no saved grant.
        for key, login in list(_logins.items()):
            if key[0] == owner and login.binding[1] == calendar_id:
                del _logins[key]
        return bool(row)


def _grant_data(db, owner, binding, version, token):
    cal = db.query(CalendarCal).filter_by(id=binding[1], owner=owner).one()
    account = db.query(CalendarAccount).filter_by(id=binding[0], owner=owner).one()
    return {
        'provider': binding[2],
        'account_id': binding[0],
        'calendar_id': binding[1],
        'remote_id': binding[3],
        'name': cal.name,
        'account_label': account.label,
        'version': version,
        'token': token,
    }


async def write_access(owner, local_calendar_id, version=None):
    """Return private routing/token data, or None. Recheck version before write.

    After any await between this call and a network write, call again with the
    returned version and use the freshly returned routing and token only.
    """
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return None
    owner = read.calendar_owner(owner)
    with read.SessionLocal() as db:
        binding = _binding(db, owner, local_calendar_id)
        if not binding:
            return None
        row = (
            db.query(CalendarAccount)
            .filter_by(id=_id(owner, local_calendar_id), owner=owner, provider='write-' + binding[2])
            .first()
        )
        data = _metadata(row) if row else None
        if (
            not data
            or tuple(data['binding']) != binding
            or (
                version is not None
                and (
                    not isinstance(version, str)
                    or not version.isascii()
                    or not secrets.compare_digest(data['version'], version)
                )
            )
        ):
            return None
        current_version = data['version']
        try:
            fresh = int(row.oauth_token_expiry or '0') - 60 > time.time()
        except (ValueError, TypeError):
            fresh = False
        if fresh:
            return _grant_data(db, owner, binding, current_version, data['access'])
        refresh = row.oauth_refresh_token
    if not refresh:
        return None
    config = read._provider_config(binding[2])
    if not config['client_id']:
        return None
    form = {'client_id': config['client_id'], 'refresh_token': refresh, 'grant_type': 'refresh_token'}
    if config['client_secret']:
        form['client_secret'] = config['client_secret']
    try:
        client = CalendarTokenClient(binding[2], tenant=read._microsoft_tenant())
        response = await client.post(config['token_url'], data=form)
        response.raise_for_status()
        values = response.json()
        token, expires = values.get('access_token'), values.get('expires_in')
        new_refresh = values.get('refresh_token', refresh)
        if (
            not all(
                isinstance(v, str) and 1 <= len(v) <= 16384 and all(33 <= ord(c) < 127 for c in v)
                for v in (token, new_refresh)
            )
            or type(expires) is not int
            or not 1 <= expires <= 31536000
        ):
            return None
        with _lock, read.SessionLocal() as db:
            if db.get_bind().dialect.name == 'sqlite':
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            row = (
                db.query(CalendarAccount)
                .filter_by(id=_id(owner, local_calendar_id), owner=owner, provider='write-' + binding[2])
                .first()
            )
            data = _metadata(row) if row else None
            if (
                not data
                or data['version'] != current_version
                or tuple(data['binding']) != binding
                or _binding(db, owner, local_calendar_id) != binding
                or row.oauth_refresh_token != refresh
                or read._provider_config(binding[2]) != config
            ):
                return None
            data['access'] = token
            row.oauth_access_token = json.dumps(data)
            row.oauth_refresh_token = new_refresh
            row.oauth_token_expiry = str(int(time.time()) + expires)
            result = _grant_data(db, owner, binding, current_version, token)
            db.commit()
        return result
    except (httpx.HTTPError, ValueError, OSError, AttributeError):
        return None
