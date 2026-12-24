"""Read-only Gmail and Outlook connections backed by existing EmailAccount rows."""

from myai.mail_model import current
import asyncio
import base64
import hashlib
import html
import json
import logging
from math import ceil
import os
import re
import secrets
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, time as wall_time, timedelta, timezone
from email.errors import MessageError
from email.headerregistry import Address
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from myai.base.database import EmailAccount, SessionLocal
from myai.calendar_connectors import _local_session_matches, _microsoft_tenant, _provider_config
from myai.provider_sign_in import approved as sign_in_approved, offered as sign_in_offered
from myai.calendar_transport import CalendarTokenClient
from myai.desktop_oauth import loopback_redirect, pkce_pair, session_fingerprint
from myai.mail_search import Filters, GRAPH, GRAPH_FIELDS, GRAPH_PATHS, graph_continuation, remember_next, resume
from myai import mail_signature, mail_unanswered, web_html
from myai.engine.auth_helpers import require_user
from myai.base.secret_storage import decrypt as decrypt_secret, encrypt as encrypt_secret

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
_SCOPES = {
    'google': 'openid email profile https://www.googleapis.com/auth/gmail.readonly',
    'microsoft': 'offline_access User.Read Mail.Read',
}
_SEND_SCOPES = {
    'google': 'openid email profile https://www.googleapis.com/auth/gmail.send',
    'microsoft': 'offline_access User.Read Mail.Send',
}
# M4e: archive, delete, mark read; its own sign-in and grant, like sending.
_MODIFY_SCOPES = {
    'google': 'openid email profile https://www.googleapis.com/auth/gmail.modify',
    'microsoft': 'offline_access User.Read Mail.ReadWrite',
}
SEND, MODIFY = 'send', 'modify'
_GRANT_SCOPES = {SEND: _SEND_SCOPES, MODIFY: _MODIFY_SCOPES}
GRANT_NAMES = {SEND: 'MyAI Mailversand', MODIFY: 'MyAI Mails ändern'}
# U5 E: "Was darf MyAI mit deinen Mails?" asks once. The rights ticked there join
# the same sign-in; each one is still stored as its own grant row and taken back alone.
GRANTS = (SEND, MODIFY)
_ACCOUNT_ID = re.compile(r'mail-[a-f0-9]{64}')
IMAP = 'imap'  # Anderes Postfach über IMAP/SMTP (M4g), next to the two sign-ins.
_PROVIDERS = frozenset({'google', 'microsoft', IMAP})
_MESSAGE_ID = re.compile(r'[A-Za-z0-9_+=/-]{1,250}')
_GOOGLE = 'https://gmail.googleapis.com/gmail/v1/users/me/messages'
_MAIL_FIELDS = GRAPH_FIELDS
_HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
_MICROSOFT_NATIVE = '/native/microsoft'
_GOOGLE_NATIVE = '/native/google'
_ANDROID_GOOGLE_TOKEN_TTL = 3600
_GOOGLE_IDENTITY_SCOPES = {'openid', 'email', 'https://www.googleapis.com/auth/userinfo.email'}
READ_RECONNECT_REQUIRED = 'Bitte die Lesefreigabe für dieses Postfach erneuern.'
_LOGIN_FAILURES = {
    'access_denied': 'denied',
    'admin_policy_enforced': 'permission',
    'invalid_client': 'registration',
    'unauthorized_client': 'registration',
    'invalid_scope': 'registration',
    'invalid_grant': 'expired',
    'temporarily_unavailable': 'unavailable',
    'server_error': 'unavailable',
}


class MailPermissionMissing(ValueError):
    pass


class MailReadReconnect(HTTPException):
    def __init__(self):
        super().__init__(409, READ_RECONNECT_REQUIRED, headers={'X-MyAI-Mail-Reconnect': 'read'})


class MailAccessTokenRejected(MailReadReconnect):
    """The provider has rejected an access token with HTTP 401."""


class MailReadThrottled(HTTPException):
    def __init__(self, retry_seconds=0):
        self.retry_seconds = retry_seconds
        super().__init__(
            429,
            'Der Mailanbieter begrenzt den Abruf vorübergehend. Bitte später erneut versuchen.',
            headers={'Retry-After': str(retry_seconds)} if retry_seconds else None,
        )


@dataclass(frozen=True)
class Login:
    state: str
    session: bytes
    redirect: str
    verifier: str
    config: dict
    expires: float
    grant_account: tuple[str, datetime] | None = None
    read_account: tuple[str, datetime] | None = None
    grant: str | None = None
    also: tuple[str, ...] = ()


_logins = {}
_google_logins = {}
_read_token_locks = WeakValueDictionary()
_read_token_retry_at = {}


@dataclass(frozen=True)
class GoogleLogin:
    state: str
    session: bytes
    expires: float
    grant_account: tuple[str, datetime] | None
    grant: str = 'send'


class MailAssistRequest(BaseModel):
    message_id: str = Field(min_length=1, max_length=250)
    action: Literal['summary', 'draft']
    instruction: str = Field(default='', max_length=1500)


class MailChatRequest(BaseModel):
    message_ids: list[str] = Field(min_length=1, max_length=3)
    question: str = Field(min_length=1, max_length=1500)


def _owner(request: Request):
    owner = require_user(request)
    if not owner:
        raise HTTPException(401, 'Anmeldung erforderlich')
    return owner


@router.post('/accounts/{account_id}/chat')
async def chat_selected_mail(
    account_id: str, body: MailChatRequest, request: Request, response: Response, owner=Depends(_owner)
):
    """Answer a question about explicitly selected messages using only an on-device model."""
    from myai.mail_chat import answer_selected_mail

    response.headers.update(_HEADERS)
    require_mail_reading(owner)
    return await answer_selected_mail(account_id, body.message_ids, body.question, request, owner)


MAIL_READING_OFF = 'MyAI darf deine Mails gerade nicht lesen. Ändern im Mailbereich unter ⋯ → „Was darf MyAI?“.'


def mail_reading_allowed(owner):
    """U5 E: "Lesen und zusammenfassen". Off: no model, rule or follow-up reads mail; the person's own
    mail window (list, open mail, attachments) stays a normal mail program."""
    from myai.context_preferences import blocked_tools

    return 'manage_mail' not in blocked_tools(owner)


def require_mail_reading(owner):
    if not mail_reading_allowed(owner):
        raise HTTPException(409, MAIL_READING_OFF)


def _also(values, grant=None):
    """Rights asked for together with a sign-in, in a fixed order; never the sign-in's own."""
    if any(value not in GRANTS for value in values):
        raise HTTPException(422, 'Unbekannte Freigabe')
    return tuple(value for value in GRANTS if value in values and value != grant)


def _scopes(provider, grant=None, also=()):
    scopes = _GRANT_SCOPES.get(grant, _SCOPES)[provider].split()
    for extra in also:
        scopes += [scope for scope in _GRANT_SCOPES[extra][provider].split() if scope not in scopes]
    return ' '.join(scopes)


def _granted(provider, payload, grant=None):
    """Did the provider grant this right? Google lets people untick single rights."""
    scopes = {
        scope.lower().removeprefix('https://graph.microsoft.com/') for scope in str(payload.get('scope', '')).split()
    }
    wanted = {_GRANT_SCOPES.get(grant, _SCOPES)[provider].split()[-1].lower()}
    if grant is None:  # Changing mails includes reading them.
        wanted.add(_MODIFY_SCOPES[provider].split()[-1].lower())
    return bool(wanted & scopes)


def _config(provider, *, grant=None, also=()):
    if provider not in _SCOPES:
        raise HTTPException(404, 'Mailanbieter nicht gefunden')
    config = _provider_config(provider, connection='MAIL')
    prefix = f'{provider.upper()}_MAIL_OAUTH'
    if os.environ.get('MYAI_RUNTIME') == 'android':
        client_id = os.environ.get('MYAI_ANDROID_MICROSOFT_MAIL_CLIENT_ID', '') if provider == 'microsoft' else ''
        if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', client_id):
            client_id = ''
        config.update(client_id=client_id, client_secret='')
    else:
        # Accept both the existing provider-first names and the names shown in
        # the desktop setup documentation. Keep the ID and secret paired.
        documented = f'MYAI_MAIL_{provider.upper()}'
        selected = prefix if os.environ.get(f'{prefix}_CLIENT_ID') else documented
        if client_id := os.environ.get(f'{selected}_CLIENT_ID'):
            config.update(client_id=client_id, client_secret=os.environ.get(f'{selected}_CLIENT_SECRET', ''))
    return {**config, 'scopes': _scopes(provider, grant, also)}


def _android_google_mail():
    return os.environ.get('MYAI_RUNTIME') == 'android' and os.environ.get('MYAI_ANDROID_GOOGLE_MAIL') == '1'


def _mail_available(provider):
    if provider == IMAP:
        return True
    return bool(_config(provider)['client_id']) or (provider == 'google' and _android_google_mail())


# Microsoft ended passwords of other programs for Outlook.com on 16.9.2024 (support.microsoft.com, article
# c5d65390-9676-4763-b41f-d7986499a90d); the one way left is its sign-in, which needs MyAI's registration there.
MICROSOFT_NO_PASSWORD = (
    'Microsoft erlaubt bei Outlook, Hotmail und Live kein Passwort für andere Programme. '
    'Leite deine Mails in Outlook an ein anderes Postfach weiter und verbinde dieses.'
)


def _require_new_sign_in(provider):
    """A new mailbox can sign in only where the sign-in is offered; connected ones stay as they are."""
    if not sign_in_approved('MAIL', provider):
        raise HTTPException(409, 'Diese Anmeldung gibt es hier noch nicht. Verbinde das Postfach über seine Adresse.')


def _live_access_token(row):
    return int(row.oauth_token_expiry or 0) > time.time() + 60


def _managed(db, owner, account_id):
    if not _ACCOUNT_ID.fullmatch(account_id):
        raise HTTPException(404, 'Mailkonto nicht gefunden')
    row = db.query(EmailAccount).filter_by(id=account_id, owner=owner, enabled=True).first()
    if row is None or row.oauth_provider not in _PROVIDERS:
        raise HTTPException(404, 'Mailkonto nicht gefunden')
    return row


def require_connected_account(owner, account_id):
    with SessionLocal() as db:
        _managed(db, owner, account_id)


def _grant_id(account_id, grant):
    return f'mail-{grant}-' + account_id.removeprefix('mail-')


def _send_id(account_id):
    return _grant_id(account_id, SEND)


def _grant_row(db, owner, account_id, provider, grant):
    return (
        db.query(EmailAccount)
        .filter_by(id=_grant_id(account_id, grant), owner=owner, enabled=True, oauth_provider=provider)
        .first()
    )


def _send_row(db, owner, account_id, provider):
    return _grant_row(db, owner, account_id, provider, SEND)


def _send_grant_revision(grant):
    return grant.created_at.isoformat(timespec='microseconds')


def _cancel_grant_logins(owner, account, grants=(SEND, MODIFY)):
    """Stop open sign-ins of this mailbox that would still grant one of these rights, also via "also" (U5 E)."""
    for kind in ('read', SEND, MODIFY):
        key = (owner, account.oauth_provider, kind)
        login = _logins.get(key)
        mailbox = login and (login.grant_account or login.read_account)
        if mailbox and mailbox[0] == account.id and (kind in grants or set(login.also) & set(grants)):
            del _logins[key]
    native = _google_logins.get(owner)
    if account.oauth_provider == 'google' and native and native.grant_account and native.grant_account[0] == account.id:
        del _google_logins[owner]


@router.get('/accounts')
async def accounts(owner=Depends(_owner)):
    from myai.mail_workflows import mailboxes_awaiting_read_access

    desktop = os.environ.get('MYAI_RUNTIME') != 'android'
    available = {provider: _mail_available(provider) for provider in _SCOPES}
    with SessionLocal() as db:
        rows = db.query(EmailAccount).filter_by(owner=owner, enabled=True).filter(EmailAccount.id.like('mail-%')).all()
        awaiting_read = mailboxes_awaiting_read_access(db, owner) if rows else set()
        by_id = {(row.id, row.oauth_provider): row for row in rows}
        items = []
        for row in rows:
            provider = row.oauth_provider
            if provider == IMAP and _ACCOUNT_ID.fullmatch(row.id):
                # IMAP sends with the same password: no separate sign-in.
                items.append(
                    {
                        'id': row.id,
                        'label': row.name,
                        'provider': IMAP,
                        'send_available': True,
                        'send_enabled': by_id.get((_send_id(row.id), IMAP)) is not None,
                        # The password allows changes, but only once the person ticked "Aufräumen" (U5 E);
                        # each change is still their click.
                        'modify_available': True,
                        'modify_enabled': by_id.get((_grant_id(row.id, MODIFY), IMAP)) is not None,
                        'read_reconnect': False,
                    }
                )
                continue
            if not _ACCOUNT_ID.fullmatch(row.id) or provider not in _SCOPES:
                continue
            grant = by_id.get((_send_id(row.id), provider))
            item = {
                'id': row.id,
                'label': row.name,
                'provider': provider,
                'send_available': available[provider],
                'send_enabled': (desktop or available[provider]) and grant is not None,
                # M4e: Android signs in for changes natively, like sending.
                'modify_available': available[provider],
                'modify_enabled': (desktop or available[provider])
                and by_id.get((_grant_id(row.id, MODIFY), provider)) is not None,
                'read_reconnect': not _live_access_token(row) and not row.oauth_refresh_token,
            }
            if provider == 'google' and _android_google_mail():
                modify = by_id.get((_grant_id(row.id, MODIFY), provider))
                item.update(
                    read_reconnect=not _live_access_token(row),
                    send_reconnect=grant is not None and not _live_access_token(grant),
                    # Android Gmail grants last an hour without refresh: offer the sign-in again.
                    modify_reconnect=modify is not None and not _live_access_token(modify),
                )
            if row.id in awaiting_read:
                item.update(read_reconnect=True, workflows_waiting_for_read=True)
            items.append(item)
    # The same Gmail mailbox may be connected both ways; the lists then tell them apart.
    by_password = {item['label'].casefold() for item in items if item['provider'] == IMAP}
    for item in items:
        if item['provider'] == 'google' and item['label'].casefold() in by_password:
            item['label'] += ' (alte Anmeldung)'
    return {
        'accounts': items,
        'workflows_available': True,
        'providers': available,
        # What the page offers as a new sign-in: set up, and approved or the device's own (provider_sign_in.py).
        'sign_in': {provider: sign_in_offered('MAIL', provider, available[provider]) for provider in available},
        **({} if desktop else {'platform': 'android'}),
    }


def _read_login_url(provider, request, owner, account_id, also=()):
    reconnect = None
    if not account_id and provider in _SCOPES:
        _require_new_sign_in(provider)
    if account_id:
        with SessionLocal() as db:
            account = _managed(db, owner, account_id)
            if account.oauth_provider != provider:
                raise HTTPException(404, 'Mailkonto nicht gefunden')
            reconnect = (account.id, account.created_at)
    return _login_url(provider, request, owner, read_account=reconnect, also=also)


@router.get('/oauth/{provider}/authorize')
async def authorize(provider: str, request: Request, account_id: str = Query('', max_length=69), owner=Depends(_owner)):
    return RedirectResponse(_read_login_url(provider, request, owner, account_id), headers=_HEADERS)


@router.post('/oauth/{provider}/start')
async def start_read_login(
    provider: str,
    request: Request,
    account_id: str = Query('', max_length=69),
    also: list[str] = Query([], max_length=2),
    owner=Depends(_owner),
):
    """Reading, plus the rights ticked under "Was darf MyAI?" in the same sign-in (U5 E)."""
    url = _read_login_url(provider, request, owner, account_id, _also(also))
    return JSONResponse({'authorization_url': url}, headers=_HEADERS)


def _login_url(provider, request, owner, *, grant=None, grant_account=None, read_account=None, native=False, also=()):
    if (grant is None) != (grant_account is None):
        raise ValueError('grant and grant_account belong together')
    also = _also(also, grant)
    if native and also:
        raise ValueError('the Android sign-in asks for one right at a time')
    config = _config(provider, grant=grant, also=also)
    if native != (os.environ.get('MYAI_RUNTIME') == 'android') or not config['client_id']:
        raise HTTPException(409, 'Diese MyAI-Ausgabe hat noch keinen Anmeldedienst für dieses Mailkonto')
    CalendarTokenClient(provider, tenant=_microsoft_tenant())  # Validate the configured tenant before redirecting.
    redirect = loopback_redirect(request, f'/api/myai/mail/oauth/{provider}/callback')
    if native:
        redirect = f"msal{config['client_id']}://auth"
    verifier, challenge = pkce_pair()
    now = time.monotonic()
    for key in [key for key, login in _logins.items() if login.expires <= now]:
        del _logins[key]
    key = (owner, provider, grant or 'read')
    if len(_logins) >= 128 and key not in _logins:
        raise HTTPException(429, 'Zu viele Anmeldeversuche')
    login = Login(
        secrets.token_urlsafe(32),
        session_fingerprint(request),
        redirect,
        verifier,
        config,
        now + 600,
        grant_account=grant_account,
        read_account=read_account,
        grant=grant,
        also=also,
    )
    _logins[key] = login
    params = {
        'client_id': config['client_id'],
        'redirect_uri': redirect,
        'response_type': 'code',
        'scope': config['scopes'],
        'state': login.state,
        'code_challenge': challenge,
        'code_challenge_method': 'S256',
    }
    if provider == 'google':
        params.update(access_type='offline', prompt='consent')
    else:
        params.update(response_mode='query', prompt='select_account')
    return f"{config['authorize_url']}?{urlencode(params)}"


@router.post(_MICROSOFT_NATIVE + '/start')
async def native_microsoft_start(request: Request, owner=Depends(_owner)):
    _require_new_sign_in('microsoft')
    return JSONResponse({'authorize': _login_url('microsoft', request, owner, native=True)}, headers=_HEADERS)


@router.post(_MICROSOFT_NATIVE + '/{grant}/{account_id}/start')
async def native_microsoft_grant_start(grant: str, account_id: str, request: Request, owner=Depends(_owner)):
    """Sending or (M4e) "Mails ändern" for Outlook on Android."""
    if grant not in (SEND, MODIFY):
        raise HTTPException(404, 'Unbekannte Freigabe')
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        if account.oauth_provider != 'microsoft':
            raise HTTPException(404, 'Outlook-Konto nicht gefunden')
        connected = (account.id, account.created_at)
    url = _login_url('microsoft', request, owner, grant=grant, grant_account=connected, native=True)
    return JSONResponse({'authorize': url}, headers=_HEADERS)


def _login_result(status, native, *, reason=None, provider=None, also=(), partial=False, code=None):
    params = {'myai_workspace': 'mail', status: '1'}
    # Rights granted with a sign-in, and whether the provider left one of them out.
    params.update({f'mail_{grant}_connected': '1' for grant in also})
    if partial:
        params['mail_partial'] = '1'
    if reason and not native:
        params['mail_reason'] = reason
        # Google's own sign-in often fails (test registration); the account window then names the easier way.
        if provider == 'google' or (reason in ('registration', 'permission') and provider in _SCOPES):
            params['mail_provider'] = provider
    if code and not reason and not native:
        params['mail_code'] = code
    return RedirectResponse('/?' + urlencode(params), headers=_HEADERS, status_code=303 if native else 307)


def _require_native_google(request):
    if not _android_google_mail():
        raise HTTPException(409, 'Dieser Gmail-Anschluss ist hier nicht verfügbar')
    loopback_redirect(request, '/')
    return session_fingerprint(request)


def _start_native_google(request, owner, grant_account=None, grant=None):
    session = _require_native_google(request)
    now = time.monotonic()
    for name in [name for name, attempt in _google_logins.items() if attempt.expires <= now]:
        del _google_logins[name]
    if owner not in _google_logins and len(_google_logins) >= 128:
        raise HTTPException(429, 'Zu viele Anmeldeversuche')
    attempt = GoogleLogin(secrets.token_urlsafe(32), session, now + 600, grant_account, grant or SEND)
    _google_logins[owner] = attempt
    return JSONResponse({'request_id': attempt.state}, headers=_HEADERS)


@router.post(_GOOGLE_NATIVE + '/start')
async def native_google_start(request: Request, owner=Depends(_owner)):
    _require_new_sign_in('google')
    return _start_native_google(request, owner)


@router.post(_GOOGLE_NATIVE + '/send/{account_id}/start')
async def native_google_send_start(account_id: str, request: Request, owner=Depends(_owner)):
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        if account.oauth_provider != 'google':
            raise HTTPException(404, 'Gmail-Konto nicht gefunden')
        connected = (account.id, account.created_at)
    return _start_native_google(request, owner, connected)


@router.post(_GOOGLE_NATIVE + '/modify/{account_id}/start')
async def native_google_modify_start(account_id: str, request: Request, owner=Depends(_owner)):
    """M4e: "Mails ändern" for Gmail on Android (gmail.modify), its own sign-in like on the desktop."""
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        if account.oauth_provider != 'google':
            raise HTTPException(404, 'Gmail-Konto nicht gefunden')
        connected = (account.id, account.created_at)
    return _start_native_google(request, owner, connected, MODIFY)


async def _native_google_payload(request):
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 32768:
                raise HTTPException(413, 'Die Gmail-Anmeldung ist zu groß')
            raw.extend(chunk)
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(422, 'Die Gmail-Anmeldung ist ungültig') from None
    finally:
        raw[:] = bytes(len(raw))
    if not isinstance(payload, dict) or set(payload) not in (
        {'request_id', 'error'},
        {'request_id', 'access_token', 'scopes'},
    ):
        raise HTTPException(422, 'Die Gmail-Anmeldung ist ungültig')
    return payload


@router.post(_GOOGLE_NATIVE + '/callback')
async def native_google_callback(request: Request, owner=Depends(_owner)):
    session = _require_native_google(request)
    payload = await _native_google_payload(request)
    state = payload['request_id']
    attempt = _google_logins.get(owner)
    if (
        not attempt
        or attempt.expires <= time.monotonic()
        or not isinstance(state, str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{43}', state)
        or not secrets.compare_digest(attempt.state, state)
        or not secrets.compare_digest(attempt.session, session)
    ):
        return _login_result('mail_error', True)
    claimed = _google_logins[owner] = replace(attempt, state='')
    try:
        if 'error' in payload:
            return _login_result(
                'mail_services_unavailable' if payload['error'] == 'services_unavailable' else 'mail_error', True
            )
        scopes_for = _GRANT_SCOPES[attempt.grant] if attempt.grant_account else _SCOPES
        required = scopes_for['google'].split()[-1]
        access, scopes = payload['access_token'], payload['scopes']
        if (
            not isinstance(access, str)
            or not re.fullmatch(r'[!-~]{1,16384}', access)
            or not isinstance(scopes, list)
            or len(scopes) > 64
            or required not in scopes
            or not all(isinstance(scope, str) and scope in _GOOGLE_IDENTITY_SCOPES | {required} for scope in scopes)
        ):
            raise ValueError('Die Gmail-Freigabe wurde nicht erteilt')
        response = await CalendarTokenClient('google').identity(access)
        response.raise_for_status()
        profile = response.json()
        subject, email = profile.get('id'), profile.get('email')
        if (
            not isinstance(subject, str)
            or not 1 <= len(subject) <= 255
            or profile.get('verified_email') is not True
            or not isinstance(email, str)
            or not re.fullmatch(r'[^\s@\x00-\x20\x7f]+@[^\s@\x00-\x20\x7f]+', email)
            or len(email) > 320
            or _google_logins.get(owner) is not claimed
            or attempt.expires <= time.monotonic()
            or not _android_google_mail()
            or not _local_session_matches(request, owner)
        ):
            raise ValueError('Ungültiges Gmail-Konto')
        account_id = _account_id(owner, 'google', subject)
        expires = str(int(time.time()) + _ANDROID_GOOGLE_TOKEN_TTL)
        if attempt.grant_account:
            from myai.mail_send import connect_grant

            expected_account, connected_at = attempt.grant_account
            if account_id != expected_account:
                raise ValueError('Anderes Gmail-Konto ausgewählt')
            connect_grant(owner, account_id, connected_at, email, access, '', expires, grant=attempt.grant)
            return _login_result(f'mail_{attempt.grant}_connected', True)
        _save_read_access(owner, 'google', account_id, email, access, '', expires)
    except (HTTPException, httpx.HTTPError, OSError, ValueError, TypeError, AttributeError):
        return _login_result('mail_error', True)
    finally:
        if _google_logins.get(owner) is claimed:
            del _google_logins[owner]
    return _login_result('mail_connected', True)


@router.post(_MICROSOFT_NATIVE + '/callback')
async def native_microsoft_callback(request: Request, owner=Depends(_owner)):
    config = _config('microsoft')
    if os.environ.get('MYAI_RUNTIME') != 'android' or not config['client_id']:
        raise HTTPException(409, 'Dieser Outlook-Anschluss ist hier nicht verfügbar')
    loopback_redirect(request, '/')
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 8192:
            raise HTTPException(413, 'Die Anmeldung ist zu groß')
        raw.extend(chunk)
    redirect = f"msal{config['client_id']}://auth"
    try:
        result = raw.decode('ascii')
        if not result.startswith(redirect + '?') or '#' in result:
            return _login_result('mail_error', True)
        parameters = parse_qsl(
            result.removeprefix(redirect + '?'), strict_parsing=True, errors='strict', max_num_fields=12
        )
    except (UnicodeError, ValueError):
        return _login_result('mail_error', True)
    finally:
        raw[:] = bytes(len(raw))
    values = dict(parameters)
    if len(values) != len(parameters):
        return _login_result('mail_error', True)
    return await _finish_login(
        'microsoft',
        request,
        values.get('state', ''),
        '' if 'error' in values else values.get('code', ''),
        owner,
        redirect=redirect,
        native=True,
    )


def _tokens(provider, payload, old_refresh=None, *, grant=None):
    access, refresh, lifetime = (payload.get(key) for key in ('access_token', 'refresh_token', 'expires_in'))
    refresh = refresh or old_refresh
    if (
        not all(isinstance(value, str) and re.fullmatch(r'[!-~]{1,16384}', value) for value in (access, refresh))
        or type(lifetime) is not int
        or not 1 <= lifetime <= 31536000
    ):
        raise ValueError('Ungültige Mailanmeldung')
    if (old_refresh is None or 'scope' in payload) and not _granted(provider, payload, grant):
        raise MailPermissionMissing('Mailfreigabe wurde nicht erteilt')
    return access, refresh, str(int(time.time()) + lifetime)


@router.get('/oauth/{provider}/callback')
async def callback(
    provider: str, request: Request, state: str = '', code: str = '', error: str = '', owner=Depends(_owner)
):
    if os.environ.get('MYAI_RUNTIME') == 'android':
        raise HTTPException(409, 'Die Mailanmeldung erfolgt in der Android-App')
    redirect = loopback_redirect(request, f'/api/myai/mail/oauth/{provider}/callback')
    return await _finish_login(
        provider, request, state, code, owner, redirect=redirect, native=False, provider_error=error
    )


async def _finish_login(provider, request, state, code, owner, *, redirect, native, provider_error=''):
    key, login = next(
        (
            (key, entry)
            for key in ((owner, provider, kind) for kind in ('read', SEND, MODIFY))
            if (entry := _logins.get(key)) and state and state.isascii() and secrets.compare_digest(entry.state, state)
        ),
        (None, None),
    )
    grant = login.grant if login is not None else None
    also = login.also if login is not None else ()
    config = _config(provider, grant=grant, also=also)
    if (
        not login
        or not state.isascii()
        or not secrets.compare_digest(login.session, session_fingerprint(request))
        or login.redirect != redirect
    ):
        if native:
            return _login_result('mail_error', True)
        raise HTTPException(409, 'Diese Mailanmeldung ist abgelaufen')
    claimed = _logins[key] = replace(login, state='')
    step = 'code'

    def failed(reason=None, code=''):
        # The reason stands in the log, so a failed sign-in can be explained; never a token, code or address.
        code = re.sub(r'[^A-Za-z0-9_-]', '', f'{step}-{code}' if code else step)[:60]
        logging.getLogger(__name__).warning(
            'Mailanmeldung bei %s nicht abgeschlossen: %s (%s)', provider, reason or 'ohne bekannten Grund', code
        )
        return _login_result('mail_error', native, reason=reason, provider=provider, code=code)

    try:
        if login.expires <= time.monotonic():
            return failed('expired')
        if config != login.config:
            return failed('configuration_changed')
        if provider_error:
            return failed(_LOGIN_FAILURES.get(provider_error), provider_error)
        if not code or len(code) > 4096:
            raise ValueError('Kein gültiger Anmeldecode')
        client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
        form = {
            'grant_type': 'authorization_code',
            'client_id': config['client_id'],
            'code': code,
            'code_verifier': login.verifier,
            'redirect_uri': login.redirect,
        }
        if provider == 'microsoft':
            form['scope'] = config['scopes']
        step = 'token'
        payload = await _exchange(client, config, form)
        access, refresh, expires = _tokens(provider, payload, grant=grant)
        granted = tuple(extra for extra in also if _granted(provider, payload, extra))
        step = 'identity'
        identity = await client.identity(access)
        identity.raise_for_status()
        profile = identity.json()
        subject = profile.get('id')
        if (
            _logins.get(key) is not claimed
            or login.expires <= time.monotonic()
            or not _local_session_matches(request, owner)
        ):
            return failed('expired')
        if _config(provider, grant=grant, also=also) != config:
            return failed('configuration_changed')
        if not isinstance(subject, str) or not subject or len(subject) > 255:
            raise ValueError('Ungültiges Mailkonto')
        step = 'save'
        email = profile.get('email') or profile.get('mail') or profile.get('userPrincipalName') or ''
        account_id = _account_id(owner, provider, subject)
        if grant:
            from myai.mail_send import connect_grant

            expected_account_id, connected_at = login.grant_account
            if account_id != expected_account_id:
                return failed('different_mailbox')
            connect_grant(owner, account_id, connected_at, str(email), access, refresh, expires, grant=grant)
            stored = _store_also(owner, account_id, connected_at, str(email), (access, refresh, expires), granted)
            return _login_result(f'mail_{grant}_connected', native, also=stored, partial=len(stored) < len(also))
        if login.read_account and account_id != login.read_account[0]:
            return failed('different_mailbox')
        with SessionLocal() as db:
            new_mailbox = db.query(EmailAccount).filter_by(id=account_id, owner=owner, enabled=True).first() is None
        connected_at = _save_read_access(
            owner, provider, account_id, email, access, refresh, expires, expected=login.read_account
        )
        if not connected_at:
            return failed('expired')
        # A mailbox that was already connected keeps its rights; they change only under ⋯ (U5 E).
        stored = (
            _store_also(owner, account_id, connected_at, str(email), (access, refresh, expires), granted)
            if new_mailbox
            else ()
        )
        also = also if new_mailbox else ()
    except MailPermissionMissing:
        return failed('permission')
    except (httpx.TransportError, OSError) as error:
        return failed('unavailable', type(error).__name__)
    except httpx.HTTPStatusError as error:
        response = error.response
        reason = (
            'unavailable'
            if response.status_code == 429 or response.status_code >= 500
            else 'registration'
            if _secret_missing(response)
            else _LOGIN_FAILURES.get(_oauth_error(response))
        )
        return failed(reason, f'{response.status_code}-{_oauth_error(response) or ""}')
    except (HTTPException, httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        return failed(code=type(error).__name__)
    finally:
        if _logins.get(key) is claimed:
            del _logins[key]
    return _login_result('mail_connected', native, also=stored, partial=len(stored) < len(also))


def _store_also(owner, account_id, connected_at, email, tokens, granted):
    """Each right granted with the sign-in gets its own grant row, as if signed in for it alone."""
    from myai.mail_send import connect_grant

    stored = []
    for extra in granted:
        try:
            connect_grant(owner, account_id, connected_at, email, *tokens, grant=extra)
        except ValueError:
            continue  # e.g. no sender address: reading still works, the right stays off
        stored.append(extra)
    return tuple(stored)


def _account_id(owner, provider, subject):
    return 'mail-' + hashlib.sha256(json.dumps([owner, provider, subject]).encode()).hexdigest()


def _save_read_access(owner, provider, account_id, email, access, refresh, expires, *, expected=None):
    from myai.mail_workflows import resume_after_read_login

    with SessionLocal() as db:
        row = db.query(EmailAccount).filter_by(id=account_id, owner=owner).first()
        if expected and (
            row is None or not row.enabled or row.oauth_provider != provider or (row.id, row.created_at) != expected
        ):
            return False
        if row is None:
            row = EmailAccount(id=account_id, owner=owner, oauth_provider=provider)
            db.add(row)
        else:
            resume_after_read_login(db, owner, account_id)
        row.name = str(email)[:320] or ('Gmail' if provider == 'google' else 'Outlook')
        row.enabled = True
        _store_tokens(row, access, refresh, expires)
        db.commit()
        _read_token_retry_at.pop((owner, account_id), None)
        return row.created_at


def _store_tokens(row, access, refresh, expires):
    row.oauth_access_token = encrypt_secret(access)
    row.oauth_refresh_token = encrypt_secret(refresh)
    row.oauth_token_expiry = expires


async def _exchange(client, config, form):
    if config['client_secret']:
        form['client_secret'] = config['client_secret']
    response = await client.post(config['token_url'], data=form)
    response.raise_for_status()
    return response.json()


def _oauth_error(response):
    if response.status_code not in (400, 401, 403):
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    code = data.get('error') if isinstance(data, dict) else None
    return code if isinstance(code, str) else None


def _secret_missing(response):
    """Google's answer to a desktop registration without its secret: a plain „invalid_request“."""
    if _oauth_error(response) != 'invalid_request':
        return False
    return 'client_secret' in str(response.json().get('error_description', ''))


def _is_invalid_grant(response):
    return response.status_code in (400, 401) and _oauth_error(response) == 'invalid_grant'


async def _mail_token(owner, account_id, *, rejected=None):
    # The inbox, an open message and the rule runner can all need the same
    # grant at once. Recheck it after waiting for any overlapping renewal.
    lock = _read_token_locks.setdefault((owner, account_id), asyncio.Lock())
    async with lock:
        return await _load_read_token(owner, account_id, rejected=rejected)


async def _load_read_token(owner, account_id, *, rejected):
    with SessionLocal() as db:
        row = _managed(db, owner, account_id)
        if row.oauth_provider == IMAP:
            from myai import mail_imap

            return IMAP, mail_imap.from_row(row)
        provider, expiry = row.oauth_provider, row.oauth_token_expiry
        config = _config(provider)
        if os.environ.get('MYAI_RUNTIME') == 'android' and not _mail_available(provider):
            raise HTTPException(409, 'Dieser Mailanschluss ist auf Android nicht eingerichtet')
        if _live_access_token(row):
            access = decrypt_secret(row.oauth_access_token)
            if access != rejected:
                return provider, access
        encrypted_refresh = row.oauth_refresh_token
        refresh = decrypt_secret(encrypted_refresh)
    if not config['client_id'] and not (provider == 'google' and _android_google_mail()):
        raise HTTPException(
            409, 'Die Anmeldung für dieses Mailkonto ist in dieser MyAI-Ausgabe noch nicht eingerichtet'
        )
    if not refresh or not config['client_id']:
        raise MailReadReconnect()
    mailbox = (owner, account_id)
    if (retry_at := _read_token_retry_at.get(mailbox)) is not None:
        remaining = ceil(retry_at - time.monotonic())
        if remaining > 0:
            raise MailReadThrottled(remaining)
        _read_token_retry_at.pop(mailbox)
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    try:
        values = await _exchange(
            client, config, {'grant_type': 'refresh_token', 'client_id': config['client_id'], 'refresh_token': refresh}
        )
        access, new_refresh, expires = _tokens(provider, values, refresh)
    except MailPermissionMissing:
        raise MailReadReconnect() from None
    except httpx.HTTPStatusError as error:
        response = error.response
        throttled = response.status_code == 429
        if not throttled and not _is_invalid_grant(response):
            raise
        with SessionLocal() as db:
            row = _managed(db, owner, account_id)
            if row.oauth_refresh_token != encrypted_refresh or row.oauth_token_expiry != expiry:
                raise HTTPException(409, 'Das Mailkonto wurde geändert. Bitte erneut versuchen.') from None
            if throttled:
                # Waiting readers must not renew again as soon as the lock opens.
                retry_seconds = _retry_seconds(response) or 60
                _read_token_retry_at[mailbox] = time.monotonic() + retry_seconds
                raise MailReadThrottled(retry_seconds) from None
            row.oauth_access_token = row.oauth_refresh_token = row.oauth_token_expiry = None
            db.commit()
        raise MailReadReconnect() from None
    with SessionLocal() as db:
        row = _managed(db, owner, account_id)
        if row.oauth_refresh_token != encrypted_refresh or row.oauth_token_expiry != expiry:
            raise HTTPException(409, 'Das Mailkonto wurde geändert. Bitte erneut versuchen.')
        _store_tokens(row, access, new_refresh, expires)
        db.commit()
    return provider, access


async def _read_with_token(owner, account_id, read, *args):
    provider, access = await _mail_token(owner, account_id)
    try:
        return await read(provider, access, *args)
    except MailAccessTokenRejected:
        # A provider can reject a token before its stored expiry. Retry one
        # read after renewal. A second denial uses the normal reconnect path.
        provider, access = await _mail_token(owner, account_id, rejected=access)
        return await read(provider, access, *args)


def _require_message_id(message_id):
    if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
        raise HTTPException(422, 'Ungültige Nachrichten-ID')
    return quote(message_id, safe='')


def _gmail_refused_for(response, *names):
    """Whether Google names one of these reasons for its refusal."""
    try:
        body = response.json()
    except ValueError:
        return False
    error = body.get('error') if isinstance(body, dict) else None
    reasons = [
        item
        for key in ('errors', 'details')
        if isinstance(error, dict) and isinstance(error.get(key), list)
        for item in error[key]
    ]
    return any(isinstance(item, dict) and item.get('reason') in names for item in reasons)


def _gmail_quota_exceeded(response):
    return _gmail_refused_for(response, 'dailyLimitExceeded', 'rateLimitExceeded', 'userRateLimitExceeded')


# The sign-in works without it, every mail is refused: signing in again would never help.
GMAIL_SWITCHED_OFF = (
    'Die Anmeldung hat geklappt, aber Google gibt die Mails nicht heraus: In der Google-Registrierung von MyAI ist '
    'die „Gmail API“ nicht eingeschaltet. Öffne https://console.cloud.google.com/apis/library/gmail.googleapis.com, '
    'wähle dort das Projekt von MyAI und klicke auf „Aktivieren“. Nach ein paar Minuten lädst du das Postfach neu. '
    'Einfacher: Verbinde Gmail unter ⋯ → „Postfach hinzufügen“ mit einem App-Passwort.'
)


def _gmail_switched_off(response):
    return _gmail_refused_for(response, 'accessNotConfigured', 'SERVICE_DISABLED')


def _retry_seconds(response):
    value = response.headers.get('Retry-After', '').strip()
    if re.fullmatch(r'[0-9]{1,9}', value):
        return int(value)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is not None:
            return max(0, int(retry_at.timestamp() - time.time()) + 1)
    except (ValueError, OverflowError, OSError):
        pass
    return 0


async def _get(provider, access, *, message_id=None, params=None, folder='all', html=False):
    # Construct fixed provider URLs. Never use a returned continuation as a destination.
    url = _GOOGLE if provider == 'google' else GRAPH + GRAPH_PATHS[folder]
    if message_id is not None:
        url += '/' + _require_message_id(message_id)
    headers = {'Authorization': f'Bearer {access}'}
    if provider == 'microsoft':
        body = 'html' if html else 'text'
        headers['Prefer'] = f'outlook.body-content-type="{body}", IdType="ImmutableId"'
    if params:
        url += '?' + urlencode(params, doseq=True)
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    response = await client._request('GET', url, headers=headers)
    if response.status_code == 429 or (
        response.status_code == 403 and provider == 'google' and _gmail_quota_exceeded(response)
    ):
        raise MailReadThrottled(_retry_seconds(response))
    if response.status_code == 401:
        raise MailAccessTokenRejected()
    if response.status_code == 403:
        if provider == 'google' and _gmail_switched_off(response):
            logging.getLogger(__name__).warning('Gmail-Abruf abgelehnt: Die Gmail API ist nicht eingeschaltet.')
            raise HTTPException(409, GMAIL_SWITCHED_OFF)
        raise MailReadReconnect()
    if response.status_code == 404:
        raise HTTPException(404, 'Nachricht nicht gefunden')
    response.raise_for_status()
    return response.json()


def _preview_text(value):
    text = html.unescape(str(value or ''))
    if '<!--' in text or '<script' in text.lower() or '<style' in text.lower():
        text = web_html._without_hidden(text).replace('<!---->', '')
    return ' '.join(text.split())[:200]


def _gmail_meta(message):
    headers = {
        str(item.get('name', '')).lower(): str(item.get('value', ''))[:1000]
        for item in message.get('payload', {}).get('headers', [])
        if isinstance(item, dict)
    }
    instant = message.get('internalDate')
    received = (
        datetime.fromtimestamp(int(instant) / 1000, timezone.utc).isoformat()
        if isinstance(instant, str) and re.fullmatch(r'[0-9]{1,14}', instant)
        else None
    )
    return {
        'id': message['id'],
        'subject': headers.get('subject', ''),
        'from': headers.get('from', ''),
        'date': headers.get('date', ''),
        'received': received,
        'unread': 'UNREAD' in (message.get('labelIds') or []),
        'preview': _preview_text(message.get('snippet')),
    }


def _outlook_meta(message):
    address = (message.get('from') or {}).get('emailAddress') or {}
    received = str(message.get('receivedDateTime') or '')[:100]
    return {
        'id': message['id'],
        'subject': str(message.get('subject') or '')[:1000],
        'from': str(address.get('address') or '')[:500],
        'date': received,
        'received': received,
        'from_name': str(address.get('name') or '')[:500],
        'unread': message.get('isRead') is False,
        'has_attachments': message.get('hasAttachments'),
        'preview': _preview_text(message.get('bodyPreview')),
    }


def _gmail_body(payload, *, with_html=False):
    parts = [payload]
    plain, html = [], []
    while parts:
        part = parts.pop()
        if part.get('filename'):
            continue
        mime = part.get('mimeType')
        if mime in {'text/plain', 'text/html'}:
            encoded = part.get('body', {}).get('data') or ''
            decoded = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode('utf-8', errors='replace')
            (plain if mime == 'text/plain' else html).append(decoded)
        parts += reversed(part.get('parts') or [])
    text = '\n\n'.join(plain or [_html_to_text(text) for text in html])
    return (text, '\n'.join(html)) if with_html else text


_HTML_LIMIT = 400_000
_HTML_TAGS = {
    'a',
    'abbr',
    'b',
    'blockquote',
    'br',
    'caption',
    'center',
    'code',
    'col',
    'colgroup',
    'div',
    'em',
    'font',
    'h1',
    'h2',
    'h3',
    'h4',
    'h5',
    'h6',
    'hr',
    'i',
    'img',
    'li',
    'ol',
    'p',
    'pre',
    's',
    'small',
    'span',
    'strong',
    'sub',
    'sup',
    'table',
    'tbody',
    'td',
    'tfoot',
    'th',
    'thead',
    'tr',
    'u',
    'ul',
}
_HTML_ATTRIBUTES = {
    '*': {'style', 'align', 'valign', 'width', 'height', 'dir', 'title'},
    'a': {'href'},
    'img': {'src', 'alt'},
    'font': {'color', 'size', 'face'},
    'td': {'colspan', 'rowspan', 'bgcolor'},
    'th': {'colspan', 'rowspan', 'bgcolor'},
    'table': {'bgcolor', 'border', 'cellpadding', 'cellspacing'},
}


_UNSAFE_STYLE = re.compile(r'url\s*\(|image-set|@import|expression\s*\(|-moz-binding|behavior\s*:', re.I)
_MAX_TAGS = 15000


def _scheme(value):
    # Browsers ignore spaces and control characters inside a scheme.
    cleaned = re.sub(r'[\x00-\x20]', '', value).lower()
    return cleaned.split(':', 1)[0] if ':' in cleaned else ''


def _html_attribute(tag, name, value):
    if tag == 'img' and name == 'src':
        # Remote images are tracking pixels in many mails: only embedded images stay.
        return value if re.sub(r'[\x00-\x20]', '', value).lower().startswith('data:image/') else None
    if tag == 'a' and name == 'href':
        return value if _scheme(value) in {'http', 'https', 'mailto'} else None
    if name == 'style' and _UNSAFE_STYLE.search(value):
        return None
    return value


def _safe_html(value):
    """Mail HTML for display only, or None for the plain text.

    An allowlist without scripts, forms, frames, remote images, relative links
    or CSS that loads anything; the page shows it in a sandboxed frame whose
    policy blocks every remote load too. Deep markup falls back to text:
    sanitizing it would take too long.
    """
    if not value or len(value) > _HTML_LIMIT or value.count('<') > _MAX_TAGS:
        return None
    try:
        import nh3
    except ImportError:
        return None
    return (
        nh3.clean(
            value,
            tags=_HTML_TAGS,
            attributes=_HTML_ATTRIBUTES,
            url_schemes={'http', 'https', 'mailto', 'data'},
            attribute_filter=_html_attribute,
            link_rel='noopener noreferrer nofollow',
            set_tag_attribute_values={'a': {'target': '_blank'}},
            strip_comments=True,
            url_relative='deny',
        )
        or None
    )


def _html_to_text(value):
    return web_html.read_text(value)


def _plain_body(body):
    return {'body': body[:16000], 'truncated': len(body) > 16000}


async def _read_message_page(provider, access, filters, limit, continuation):
    if provider == IMAP:
        from myai import mail_imap

        return await asyncio.to_thread(mail_imap.page, access, filters, limit, continuation)
    if provider == 'google':
        params = filters.gmail(limit)
        if continuation:
            params['pageToken'] = continuation
        matched = await _get(provider, access, params=params)
        batch = matched.get('messages', [])[:limit]
        rows = []
        # One request per mail; only so many at the same time.
        for start in range(0, len(batch), 15):
            rows += await asyncio.gather(
                *(
                    _get(
                        provider,
                        access,
                        message_id=item['id'],
                        params={'format': 'metadata', 'metadataHeaders': ['Subject', 'From', 'Date']},
                    )
                    for item in batch[start : start + 15]
                ),
                return_exceptions=True,
            )
        messages = []
        for item in rows:
            if isinstance(item, HTTPException) and item.status_code == 404:
                continue  # A message was removed after the provider listed it.
            if isinstance(item, BaseException):
                raise item
            messages.append(_gmail_meta(item))
        next_page = matched.get('nextPageToken')
        if next_page and (not isinstance(next_page, str) or len(next_page) > 4000):
            raise ValueError('Ungültiger Gmail-Seitenzeiger')
    else:
        params = continuation if continuation is not None else filters.outlook(limit)
        matched = await _get(provider, access, params=params, folder=filters.folder)
        messages = [_outlook_meta(item) for item in matched.get('value', [])[:limit]]
        link = matched.get('@odata.nextLink')
        next_page = graph_continuation(link, filters.folder) if link else None
    return [row for row in messages if filters.matches(row, provider_dates=provider == 'google')], next_page


async def message_page(owner, account_id, filters, limit, continuation=None):
    try:
        rows, next_page = await _read_with_token(owner, account_id, _read_message_page, filters, limit, continuation)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Das Mailkonto konnte nicht abgefragt werden') from None
    mail_unanswered.note(owner, account_id, filters, continuation, rows)
    return rows, next_page


async def _read_gmail_ids(provider, access, message_ids):
    from myai import mail_imap

    return await asyncio.to_thread(mail_imap.gmail_ids, access, message_ids)


async def gmail_ids(owner, account_id, message_ids):
    """The ids Google's own sign-in gave these mails of a Gmail mailbox connected with a password."""
    try:
        return await _read_with_token(owner, account_id, _read_gmail_ids, message_ids)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Das Mailkonto konnte nicht abgefragt werden') from None


@router.get('/accounts/{account_id}/messages')
async def find_messages(
    account_id: str,
    response: Response,
    query: str = Query('', max_length=300),
    limit: int = Query(10, ge=1, le=200),
    sender: str = Query('', max_length=320),
    subject: str = Query('', max_length=160),
    folder: Literal['all', 'inbox', 'sentitems', 'drafts'] = 'all',
    unread: bool = False,
    attachments: bool = False,
    since: date | None = None,
    until: date | None = None,
    tz: str = Query('UTC', max_length=80),
    cursor: str = Query('', max_length=64),
    owner=Depends(_owner),
):
    from myai.mail_search import sender_address

    sender = sender.strip().lower()
    if sender and ('@' not in sender or sender_address(sender) != sender or any(c.isspace() for c in sender)):
        raise HTTPException(422, 'Bitte eine vollständige Absenderadresse eingeben')
    if since and until and since > until:
        raise HTTPException(422, 'Das Enddatum liegt vor dem Anfangsdatum')
    try:
        zone = ZoneInfo(tz)
        start = datetime.combine(since, wall_time.min, zone).astimezone(timezone.utc) if since else None
        end = (
            datetime.combine(until + timedelta(days=1), wall_time.min, zone).astimezone(timezone.utc) if until else None
        )
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        raise HTTPException(422, 'Ungültiger Zeitraum') from None
    filters = Filters(query.strip(), sender, subject.strip(), folder, unread, attachments, start, end)
    binding = (owner, account_id, filters, limit)
    continuation = resume(cursor, binding) if cursor else None
    rows, next_page = await message_page(owner, account_id, filters, limit, continuation)
    response.headers.update(_HEADERS)
    return {'messages': rows, 'more': bool(next_page), 'next_cursor': remember_next(binding, next_page)}


async def _read_message(provider, access, message_id, *, html=False):
    """The message for MyAI (plain text); with html=True also the sanitized HTML for display."""
    if provider == IMAP:
        from myai import mail_imap

        message = await asyncio.to_thread(mail_imap.read, access, message_id)
        markup = message.pop('_html')
        if html:
            message['body_html'] = await asyncio.to_thread(_safe_html, markup)
        return message
    if provider == 'google':
        row = await _get(provider, access, message_id=message_id, params={'format': 'full'})
        body, markup = await asyncio.to_thread(_gmail_body, row.get('payload') or {}, with_html=True)
        message = {**_gmail_meta(row), **_plain_body(body), 'has_plain_text': bool(body)}
        headers = (row.get('payload') or {}).get('headers') or []
        if any(str(item.get('name', '')).lower() == 'list-unsubscribe' for item in headers):
            message['bulk'] = True
    else:
        options = {'html': True} if html else {}
        row = await _get(provider, access, message_id=message_id, params={'$select': _MAIL_FIELDS + ',body'}, **options)
        data = row.get('body') or {}
        body, markup = str(data.get('content') or ''), ''
        if str(data.get('contentType')).lower() != 'text':
            body, markup = await asyncio.to_thread(_html_to_text, body), body
        message = {**_outlook_meta(row), **_plain_body(body), 'has_plain_text': bool(body)}
    if html:
        # nh3 frees the interpreter while it works; a deep mail must not stall the server.
        message['body_html'] = await asyncio.to_thread(_safe_html, markup)
    return message


async def _read_for_display(provider, access, message_id):
    return await _read_message(provider, access, message_id, html=True)


async def read_message(account_id, message_id, owner, *, html=False):
    """One message as plain text for MyAI; with html=True also the HTML for the reader."""
    _require_message_id(message_id)
    try:
        return await _read_with_token(owner, account_id, _read_for_display if html else _read_message, message_id)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Die Nachricht konnte nicht gelesen werden') from None


@router.get('/accounts/{account_id}/messages/read')
async def open_message(account_id: str, message_id: str = Query(..., max_length=250), owner=Depends(_owner)):
    return await read_message(account_id, message_id, owner, html=True)


class OpenedInChat(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=250)
    chat: str = Field(..., min_length=1, max_length=250)


@router.post('/accounts/{account_id}/messages/opened')
async def remember_opened_message(account_id: str, body: OpenedInChat, owner=Depends(_owner)):
    """AF3: the person opened this mail in a chat of a project; its sender and subject then stand in that
    project's overview. A change, so a POST (same-origin only, see myai.app.boundary). Nothing the page sends is
    kept: the mail is read here again. Does nothing outside a project or without „Mails lesen“."""
    from myai import project_overview

    if not await asyncio.to_thread(project_overview.may_remember_mail, owner, body.chat):
        return {'remembered': False}
    message = await read_message(account_id, body.message_id, owner)
    remembered = await asyncio.to_thread(
        project_overview.record_opened_mail, owner, body.chat, account_id, body.message_id, message
    )
    return {'remembered': bool(remembered)}


async def _offline_model(owner, chat_model=None):
    """The mail model: the chat model by default, a chosen one under „Für einzelne Aufgaben ein anderes Modell wählen“."""
    from myai.mail_model import get

    return await get(owner, chat_model)


@router.post('/accounts/{account_id}/assist')
async def assist(account_id: str, body: MailAssistRequest, request: Request, owner=Depends(_owner)):
    from myai.assistant import _await_connected
    from myai.mail_chat import local_mail_answer
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message
    from myai.prompts import asked

    require_mail_reading(owner)

    async def run():
        require_connected_account(owner, account_id)
        record = await _offline_model(owner)
        message = await read_message(account_id, body.message_id, owner)
        if not message['body'] or message['truncated']:
            raise HTTPException(422, 'Für die Auswertung wird ein vollständiger Nachrichtentext benötigt')
        require_connected_account(owner, account_id)
        if not current(owner, record):
            raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
        task, how = (
            ('Fasse die Nachricht zusammen.', 'mail_answer')
            if body.action == 'summary'
            else ('Schreibe einen Antwortentwurf.', 'mail_draft')
        )
        messages = [
            {
                'role': 'system',
                'content': asked(
                    owner,
                    how,
                    UNTRUSTED_CONTEXT_POLICY + '\n' + task,
                    'Verwende die Sprache der Nachricht, sofern die Person keine andere verlangt.',
                ),
            },
            untrusted_context_message(
                'Ausgewählte Mail', json.dumps({key: message[key] for key in ('subject', 'body')}, ensure_ascii=False)
            ),
            {'role': 'user', 'content': body.instruction.strip() or task},
        ]
        result = await local_mail_answer(owner, messages, record)
        require_connected_account(owner, account_id)
        if not current(owner, record):
            raise HTTPException(409, 'Das Mail-Modell wurde geändert. Bitte erneut versuchen.')
        return result

    try:
        async with asyncio.timeout(120):
            return await _await_connected(request, run())
    except TimeoutError:
        raise HTTPException(504, 'Das Mail-Modell braucht zu lange') from None


class ServerInput(BaseModel):
    model_config = {'extra': 'forbid'}
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    tls: str = Field(pattern=r'^(ssl|starttls)$')


class MailAddress(BaseModel):
    model_config = {'extra': 'forbid'}
    address: str = Field(min_length=3, max_length=254)


class ImapConnect(BaseModel):
    model_config = {'extra': 'forbid'}
    address: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=500)
    user: str | None = Field(default=None, max_length=254)
    imap: ServerInput | None = None
    smtp: ServerInput | None = None
    # U5 E: what was ticked under "Was darf MyAI mit deinen Mails?"; nothing unless asked for.
    send: bool = False
    modify: bool = False


def _mail_address(value):
    address = value.strip()
    try:
        parsed = Address(addr_spec=address)
    except (ValueError, IndexError, MessageError):
        parsed = None
    if parsed is None or not parsed.domain or '.' not in parsed.domain:
        raise HTTPException(422, 'Bitte eine vollständige Mailadresse eingeben.')
    return address


def _connected_imap(owner, address):
    """(imap, smtp, user) of this address if it is connected with a password already; None otherwise."""
    from myai import mail_imap

    with SessionLocal() as db:
        account_id = _account_id(owner, IMAP, address.lower())
        row = db.query(EmailAccount).filter_by(id=account_id, owner=owner, enabled=True).first()
        return (*mail_imap.servers_of(row), row.imap_user) if row is not None else None


def _old_google_sign_ins(db, owner, address):
    """The accounts of Google's own sign-in for this address."""
    rows = db.query(EmailAccount).filter_by(owner=owner, oauth_provider='google', enabled=True)
    return [
        row.id
        for row in rows.order_by(EmailAccount.created_at, EmailAccount.id)
        if _ACCOUNT_ID.fullmatch(row.id) and str(row.name).strip().casefold() == address.casefold()
    ]


@router.post('/imap/lookup')
async def lookup_mailbox(body: MailAddress, owner=Depends(_owner)):
    """Whose mailbox an address is, so that the account window can show the right steps; nothing is stored."""
    from myai import mail_imap

    address = _mail_address(body.address)
    if mail_imap.provider(address) == 'microsoft':
        return {'provider': 'microsoft', 'servers_known': True}
    known = _connected_imap(owner, address)
    servers = known[:2] if known else await mail_imap.discover(address)
    return {'provider': mail_imap.provider(address, servers), 'servers_known': servers is not None}


@router.post('/imap/connect', status_code=201)
async def connect_imap(body: ImapConnect, owner=Depends(_owner)):
    """Any mailbox with a(n app) password: check both servers with it, then store it encrypted."""
    from myai import mail_imap

    address = _mail_address(body.address)
    if mail_imap.provider(address) == 'microsoft':
        raise HTTPException(409, MICROSOFT_NO_PASSWORD)
    known_mailbox = _connected_imap(owner, address)
    user = (body.user or (known_mailbox[2] if known_mailbox else address)).strip()
    if body.imap and body.smtp:
        servers = (
            mail_imap.server(body.imap.host, body.imap.port, body.imap.tls),
            mail_imap.server(body.smtp.host, body.smtp.port, body.smtp.tls),
        )
    elif known_mailbox:
        servers = known_mailbox[:2]
    else:
        servers = await mail_imap.discover(address)
    if servers is None:
        raise HTTPException(
            409,
            {
                'code': 'servers_needed',
                'message': 'MyAI kennt die Einstellungen für diese Adresse nicht. '
                'Frag dein Rechenzentrum oder deinen Anbieter nach „IMAP“ und trag die Angaben hier ein.',
            },
        )
    if mail_imap.provider(address, servers) == 'microsoft':
        # An own domain at Microsoft 365 finds its servers through the public list; Microsoft takes no password there.
        raise HTTPException(409, MICROSOFT_NO_PASSWORD)
    password = mail_imap.clean_password(servers[0], body.password)
    mailbox = mail_imap.Mailbox(imap=servers[0], smtp=servers[1], user=user, password=password, address=address)
    await asyncio.to_thread(mail_imap.verify, mailbox)
    from myai import mail_away, mail_workflows

    account_id = _account_id(owner, IMAP, address.lower())
    with SessionLocal() as db:
        old_accounts = _old_google_sign_ins(db, owner, address)
    if not known_mailbox:
        for old in old_accounts:
            mail_signature.carry_over(owner, old, account_id)
    with SessionLocal() as db:
        row = db.query(EmailAccount).filter_by(id=account_id).first()
        if row is not None and row.owner != owner:
            raise HTTPException(409, 'Dieses Postfach gehört zu einem anderen Profil.')
        # Connecting a known mailbox again (e.g. a new password) keeps its rights; they change only under ⋯.
        known = row is not None and row.enabled
        if row is None:
            row = EmailAccount(id=account_id, owner=owner, oauth_provider=IMAP)
            db.add(row)
        row.name, row.enabled, row.from_address = address, True, address
        row.imap_host, row.imap_port = mailbox.imap.host, mailbox.imap.port
        row.imap_starttls, row.imap_user = mailbox.imap.tls == 'starttls', mailbox.user
        row.smtp_host, row.smtp_port, row.smtp_security = mailbox.smtp.host, mailbox.smtp.port, mailbox.smtp.tls
        row.smtp_user = mailbox.user
        row.imap_password = encrypt_secret(password)
        row.smtp_password = ''
        # Sending and changing use the same password; a grant row marks each as allowed, like a sign-in.
        for grant, wanted in ((SEND, body.send), (MODIFY, body.modify)):
            if known:
                continue
            old = db.query(EmailAccount).filter_by(id=_grant_id(account_id, grant)).first()
            if old is not None:
                db.delete(old)
                db.flush()
            if wanted:
                allow_imap(db, owner, account_id, address, grant)
        # The same mailbox once came in through Google's sign-in: what ran there goes on here.
        db.flush()
        moved_rules, moved_away = 0, None
        for old in old_accounts:
            moved_rules += mail_workflows.move_rules(
                db, owner, old, account_id, gmail=mail_imap.provider(address, servers) == 'gmail'
            )
            moved_away = mail_away.move_account(db, owner, old, account_id, address) or moved_away
        db.commit()
        enabled = {grant: _grant_row(db, owner, account_id, IMAP, grant) is not None for grant in GRANTS}
    return {
        'id': account_id,
        'label': address,
        'provider': IMAP,
        'send_enabled': enabled[SEND],
        'modify_enabled': enabled[MODIFY],
        'rights_kept': known,
        'moved': {'rules': moved_rules, 'away': moved_away},
    }


def allow_imap(db, owner, account_id, address, grant):
    """An IMAP mailbox needs no sign-in for a right: its grant row alone allows it."""
    if _grant_row(db, owner, account_id, IMAP, grant) is None:
        db.add(
            EmailAccount(
                id=_grant_id(account_id, grant),
                owner=owner,
                enabled=True,
                name=GRANT_NAMES[grant],
                oauth_provider=IMAP,
                from_address=address,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )


@router.delete('/accounts/{account_id}')
async def disconnect(account_id: str, owner=Depends(_owner)):
    from myai.mail_workflows import disconnect_workflows

    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        _cancel_grant_logins(owner, account)
        if account.oauth_provider == 'google':
            _google_logins.pop(owner, None)
        disconnect_workflows(db, owner, account_id)
        from myai.mail_away import forget_account as forget_away

        forget_away(db, owner, account_id)
        from myai.mail_watch import forget_account as forget_watched

        forget_watched(db, owner, account_id)
        from myai.app.composer_drafts import forget_mail_account

        forget_mail_account(db, owner, account_id)
        from myai.project_overview import forget_mail_account as forget_opened_mails

        forget_opened_mails(db, owner, account_id)
        for kind in (SEND, MODIFY):
            grant = _grant_row(db, owner, account_id, account.oauth_provider, kind)
            if grant is not None:
                db.delete(grant)
        db.delete(account)
        db.commit()
    _read_token_retry_at.pop((owner, account_id), None)
    mail_signature.forget(owner, account_id)
    # A prepared briefing must not keep naming mails of the removed mailbox.
    try:
        from myai.app.briefing_schedule import forget_mail

        forget_mail(owner)
    except Exception:  # noqa: BLE001 - the mailbox is removed; opening the briefing checks again
        logging.getLogger(__name__).warning(
            'Das vorbereitete Briefing konnte nach dem Trennen nicht bereinigt werden.', exc_info=True
        )
    return {'deleted': True}


class SignatureInput(BaseModel):
    model_config = {'extra': 'forbid'}
    # The signature as the mail editor writes it (mailHtml); any other HTML is refused (mail_html).
    html: str = Field(max_length=mail_signature.MAX_HTML)


@router.get('/accounts/{account_id}/signature')
async def read_signature(account_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
    text, html = mail_signature.get(owner, account_id)
    return {'text': text, 'html': html}


@router.put('/accounts/{account_id}/signature')
async def save_signature(account_id: str, body: SignatureInput, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
    text, html = mail_signature.put(owner, account_id, body.html)
    return {'text': text, 'html': html}
