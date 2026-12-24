"""„Verbindungen“: connect a service, say what MyAI may do there, disconnect."""

from dataclasses import dataclass
import hashlib
import hmac
import logging
import os
import re
import secrets
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from myai.app import mcp_oauth, mcp_rules, mcp_services, mcp_store
from myai.app.mcp_transport import _endpoint, normalize_endpoint
from myai.assistant import _owner
from myai.desktop_oauth import loopback_redirect, pkce_pair, session_fingerprint

router = APIRouter(prefix='/api/myai/assistant/mcp')
CALLBACK = '/api/myai/assistant/mcp/oauth/callback'
_ID = re.compile(r'[a-f0-9]{32}\Z')
_KEY = re.compile(r'[A-Za-z0-9._~+/=:-]{8,4096}\Z')
_LOGIN_SECONDS = 600
_MAX_LOGINS = 16
_logins: dict[str, dict] = {}
_login_lock = Lock()
logger = logging.getLogger(__name__)

_NOT_REACHED = 'Der Dienst hat nicht geantwortet. Prüfe die Adresse und versuche es noch einmal.'
_NOT_TAKEN = 'Dieser Dienst beschreibt seine Werkzeuge so, dass MyAI sie nicht annehmen kann.'
_REFUSED = 'Der Dienst hat die Anmeldung nicht angenommen. Prüfe den Schlüssel.'
_PC_ONLY = 'Diese Anmeldung geht nur am PC. Verbinde den Dienst dort.'
_MANUAL_ONLY = 'Dieser Dienst verlangt eine eigene Registrierung. MyAI kann ihn so nicht verbinden.'


class Connect(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    service: str | None = Field(default=None, max_length=40)
    name: str = Field(default='', max_length=60)
    endpoint: str = Field(default='', max_length=2048)
    key: str = Field(default='', max_length=4096)
    allow_host: str = Field(default='', max_length=253)  # the person agreed to sign in at this other host


class ToolChoice(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tool: str = Field(min_length=1, max_length=128)
    mode: Literal['auto', 'ask', 'off']
    revision: str = Field(pattern=r'^[a-f0-9]{32}$')


class Reading(BaseModel):
    model_config = ConfigDict(extra='forbid')
    on: bool
    revision: str = Field(pattern=r'^[a-f0-9]{32}$')


class ToolAgreement(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tool: str = Field(min_length=1, max_length=128)
    revision: str = Field(pattern=r'^[a-f0-9]{32}$')


@dataclass(frozen=True)
class Browser:
    owner: str
    session: bytes
    token: str
    auth: object

    def check(self):
        if self.auth.get_username_for_token(self.token) != self.owner:
            raise HTTPException(401, 'Bitte melde dich erneut an.')


def _browser(request: Request, owner: str = Depends(_owner)):
    auth = getattr(request.app.state, 'auth_manager', None)
    token = request.cookies.get('odysseus_session')
    if not auth or not token:
        raise HTTPException(401, 'Bitte melde dich an.')
    browser = Browser(owner, hashlib.sha256(token.encode()).digest(), token, auth)
    browser.check()
    return browser


def _android():
    return os.environ.get('MYAI_RUNTIME') == 'android'


def _change_of(before, tool):
    """What is different from the tool the person agreed to; ``before`` None for a new one."""
    if before is None:
        return {'before': None, 'added': [], 'removed': [], 'other': False}
    old, new = (set((item['inputSchema'].get('properties') or {})) for item in (before, tool))
    described = before['description'] if before['description'] != tool['description'] else ''
    added, removed = sorted(new - old), sorted(old - new)
    return {'before': described, 'added': added, 'removed': removed, 'other': not (described or added or removed)}


def public(identifier, name, config):
    tools = []
    for tool in config['tools']:
        mode = mcp_rules.mode(config, tool)
        shown = {
            'name': tool['name'],
            'title': mcp_rules.title(config, tool),
            'description': tool['description'],
            'reads': mcp_rules.unasked(config, tool),
            'mode': mode,
        }
        if mode == mcp_rules.NEW:
            shown['change'] = _change_of(config['accepted'].get(tool['name']), tool)
        tools.append(shown)
    unasked = None  # the switch exists only for an own address with something to read
    if not mcp_rules.listed(config) and any(mcp_rules.reads(config, tool) for tool in config['tools']):
        unasked = config['read_unasked']
    return {
        'id': identifier,
        'name': name,
        'service': config['service'],
        'endpoint': config['endpoint'],
        'sign_in': config['auth'],
        'state': 'reconnect' if config['reconnect'] else 'ok',
        'revision': config['revision'],
        'tools': tools,
        'unasked': unasked,
        'resting': sum(tool['mode'] == mcp_rules.NEW for tool in tools),
    }


def _read_body(model):
    async def read(request: Request):
        try:
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 16 * 1024:
                    raise ValueError
                raw.extend(chunk)
            return model.model_validate_json(bytes(raw) or b'{}')
        except (ValueError, ValidationError):
            raise HTTPException(422, 'Die Angaben sind ungültig.') from None

    return read


@router.get('')
def list_services(browser: Browser = Depends(_browser)):
    browser.check()
    connections = [public(*row) for row in mcp_store.all_of(browser.owner)]
    by_service = {item['service']: item for item in connections if item['service']}
    services = [
        {
            'id': service['id'],
            'name': service['name'],
            'about': service['about'],
            'sign_in': list(service['sign_in']),
            'key_page': service.get('key_page', ''),
            'here': not (_android() and 'key' not in service['sign_in']),
            'connection': by_service.get(service['id']),
        }
        for service in mcp_services.SERVICES
    ]
    return {
        'android': _android(),
        'services': services,
        'own': [item for item in connections if not item['service']],
    }


def _target(body, existing):
    """``(service entry or None, name, endpoint)`` for a new or renewed connection."""
    if existing:
        config = existing[2]
        service = mcp_services.BY_ID.get(config['service'])
        return service, existing[1], config['endpoint']
    if body.service:
        service = mcp_services.BY_ID.get(body.service)
        if service is None:
            raise HTTPException(404, 'Diesen Dienst gibt es hier nicht.')
        return service, service['name'], service['endpoint']
    name = body.name
    if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise HTTPException(422, 'Bitte gib der Verbindung einen Namen.')
    try:
        endpoint = normalize_endpoint(body.endpoint)
    except ValueError:
        raise HTTPException(
            422, 'Die Adresse muss mit https:// beginnen und im Internet liegen, oder auf diesem Gerät.'
        ) from None
    return None, name, endpoint


async def _tools(endpoint, token):
    async def work(session):
        return await session.list_tools()

    try:
        return await mcp_store.session_run(endpoint, token, work)
    except mcp_store.Reconnect:
        raise HTTPException(409, _REFUSED) from None
    except mcp_store.Unavailable as error:
        raise HTTPException(502, _NOT_TAKEN if error.catalog else _NOT_REACHED) from None


def _sign_in_host(found, endpoint, allowed):
    """For an own address: a sign-in elsewhere is named first, and never one of a hand-picked service."""
    host = (urlsplit(found['authorize']).hostname or '').rstrip('.')
    for service in mcp_services.BY_ID.values():
        if any(host == domain or host.endswith('.' + domain) for domain in service['domains']):
            raise HTTPException(
                409,
                f'Diese Adresse führt zur Anmeldung von {service["name"]}. Verbinde {service["name"]} oben in der Liste.',
            )
    return None if host in (urlsplit(endpoint).hostname, allowed) else host


def _store(owner, name, endpoint, service, auth, secret, tools, keep):
    token = secret.get('access')
    if token and mcp_store._leaks(token, tools):
        raise HTTPException(502, _NOT_REACHED)
    try:
        identifier = mcp_store.create(owner, name, endpoint, service, auth, secret, tools, keep=keep)
    except OverflowError:
        raise HTTPException(409, 'Bitte trenne zuerst eine Verbindung.') from None
    return {'connection': public(identifier, *mcp_store.get(owner, identifier))}


def _existing(owner, service):
    return next((row for row in mcp_store.all_of(owner) if service and row[2]['service'] == service), None)


async def _start(request, browser, body, existing):
    service, name, endpoint = _target(body, existing)
    service_id = service['id'] if service else None
    keep = existing or _existing(browser.owner, service_id)
    local = _endpoint(endpoint)
    if body.key:
        if not _KEY.fullmatch(body.key):
            raise HTTPException(422, 'Der Schlüssel enthält unerlaubte Zeichen.')
        if service and 'key' not in service['sign_in']:
            raise HTTPException(422, 'Dieser Dienst meldet sich nicht mit einem Schlüssel an.')
        tools = await _tools(endpoint, body.key)
        return _store(browser.owner, name, endpoint, service_id, 'key', {'access': body.key}, tools, keep)
    if service and 'oauth' not in service['sign_in']:
        raise HTTPException(422, 'Bitte gib deinen persönlichen Schlüssel ein.')
    try:
        wanted = await mcp_oauth.challenge(endpoint, local)
        if wanted is None:
            tools = await _tools(endpoint, None)
            return _store(browser.owner, name, endpoint, service_id, '', {}, tools, keep)
        if _android():
            raise HTTPException(409, _PC_ONLY)
        redirect = loopback_redirect(request, CALLBACK)
        if service and service.get('redirect_host'):
            redirect = redirect.replace('127.0.0.1', service['redirect_host'], 1)
        found = await mcp_oauth.discover(endpoint, local, wanted)
        if not service and (elsewhere := _sign_in_host(found, endpoint, body.allow_host)):
            return {'confirm_host': elsewhere}
        client = await mcp_oauth.register(found, local, redirect)
        verifier, challenge_code = pkce_pair()
        state = secrets.token_urlsafe(32)
        url = mcp_oauth.authorization_url(found, local, client['client_id'], redirect, state, challenge_code)
    except HTTPException:
        raise
    except mcp_oauth.SignInError as error:
        logger.warning('Anmeldung bei verbundenem Dienst nicht möglich (%s)', error)
        raise HTTPException(409, _MANUAL_ONLY if str(error) == 'registration' else _NOT_REACHED) from None
    except Exception as error:
        logger.warning('Anmeldung bei verbundenem Dienst nicht möglich (%s)', type(error).__name__)
        raise HTTPException(502, _NOT_REACHED) from None
    now = monotonic()
    with _login_lock:
        for key, item in tuple(_logins.items()):
            if item['expires'] <= now or (item['owner'] == browser.owner and item['endpoint'] == endpoint):
                del _logins[key]
        if len(_logins) >= _MAX_LOGINS:
            raise HTTPException(429, 'Zu viele offene Anmeldungen. Warte kurz.')
        _logins[state] = {
            'owner': browser.owner,
            'name': name,
            'endpoint': endpoint,
            'service': service_id,
            'keep': keep[0] if keep else None,
            'found': found,
            'client': client,
            'verifier': verifier,
            'redirect': redirect,
            'session': browser.session,
            'port': request.scope['server'][1],
            'expires': now + _LOGIN_SECONDS,
        }
    return {'authorization_url': url}


@router.post('/connect')
async def connect(request: Request, body: Connect = Depends(_read_body(Connect)), browser: Browser = Depends(_browser)):
    return await _start(request, browser, body, None)


@router.post('/{identifier}/reconnect')
async def reconnect(
    identifier: str,
    request: Request,
    body: Connect = Depends(_read_body(Connect)),
    browser: Browser = Depends(_browser),
):
    name, config = _found(browser.owner, identifier)
    return await _start(request, browser, body, (identifier, name, config))


@router.get('/oauth/callback')
async def callback(request: Request, state: str = '', code: str = '', error: str = '', iss: str | None = None):
    """The return from the service's sign-in page, only in the browser session that started it."""
    expired = HTTPException(409, 'Diese Anmeldung ist abgelaufen. Starte sie in MyAI noch einmal.')
    with _login_lock:
        login = _logins.get(state)
    if login is None or login['expires'] <= monotonic():
        raise expired
    if request.url.hostname == 'localhost':
        # The session lives at 127.0.0.1: pass the return on there, where the browser sends it along.
        return RedirectResponse(f'http://127.0.0.1:{login["port"]}{CALLBACK}?{request.url.query}', status_code=303)
    try:
        same = hmac.compare_digest(session_fingerprint(request), login['session'])
    except HTTPException:
        same = False
    with _login_lock:
        if not same or _logins.pop(state, None) is None:
            raise expired
    home = f"http://127.0.0.1:{login['port']}/"
    failed = RedirectResponse(home + '?service_error=1', status_code=303)
    found = login['found']
    if (iss is not None and iss != found['issuer']) or (found['iss_required'] and iss is None):
        return failed
    if error or not code or len(code) > 4096:
        return failed
    secret = {**login['client'], 'token': found['token'], 'resource': found['resource']}
    local = _endpoint(login['endpoint'])
    try:
        secret.update(await mcp_oauth.exchange(secret, local, code, login['verifier'], login['redirect']))
        tools = await _tools(login['endpoint'], secret['access'])
        keep = next((row for row in mcp_store.all_of(login['owner']) if row[0] == login['keep']), None)
        keep = keep or _existing(login['owner'], login['service'])
        _store(login['owner'], login['name'], login['endpoint'], login['service'], 'oauth', secret, tools, keep)
    except Exception as problem:
        logger.warning('Anmeldung bei verbundenem Dienst abgebrochen (%s)', type(problem).__name__)
        return failed
    return RedirectResponse(home + '?service_connected=1', status_code=303)


def _found(owner, identifier):
    try:
        if not _ID.fullmatch(identifier):
            raise mcp_store.Gone
        return mcp_store.get(owner, identifier)
    except mcp_store.Gone:
        raise HTTPException(404, 'Verbindung nicht gefunden.') from None


@router.get('/{identifier}')
async def details(identifier: str, browser: Browser = Depends(_browser)):
    """The connection with the service's tools as they are now."""
    _found(browser.owner, identifier)
    try:
        await mcp_store.refresh_catalog(browser.owner, identifier)
    except (mcp_store.Reconnect, mcp_store.Unavailable, mcp_store.Gone):
        pass  # the stored list still says what MyAI may do
    return public(identifier, *_found(browser.owner, identifier))


def _change(owner, identifier, tool, revision, change):
    _found(owner, identifier)

    def apply(config):
        current = next((item for item in config['tools'] if item['name'] == tool), None)
        if current is None:
            raise mcp_store.Changed
        return change(config, current)

    try:
        return public(identifier, *mcp_store.update(owner, identifier, apply, expect=revision))
    except mcp_store.Gone:
        raise HTTPException(404, 'Verbindung nicht gefunden.') from None
    except mcp_store.Changed:
        raise HTTPException(409, 'Die Liste hat sich geändert. Bitte sieh sie noch einmal an.') from None


@router.put('/{identifier}/tools')
def choose(identifier: str, body: ToolChoice, browser: Browser = Depends(_browser)):
    def change(config, tool):
        choice = dict(config['choice'])
        if body.mode == 'auto':
            choice.pop(body.tool, None)
        else:
            choice[body.tool] = body.mode
        return {**config, 'choice': choice}

    return _change(browser.owner, identifier, body.tool, body.revision, change)


@router.put('/{identifier}/reading')
def reading(identifier: str, body: Reading, browser: Browser = Depends(_browser)):
    """„Lesen ohne Nachfrage“ for an own address; the hand-picked services have their checked list."""
    _, config = _found(browser.owner, identifier)
    if mcp_rules.listed(config):
        raise HTTPException(409, 'Bei diesem Dienst steht schon fest, was ohne Nachfrage geht.')
    try:
        row = mcp_store.update(
            browser.owner, identifier, lambda current: {**current, 'read_unasked': body.on}, expect=body.revision
        )
    except mcp_store.Gone:
        raise HTTPException(404, 'Verbindung nicht gefunden.') from None
    except mcp_store.Changed:
        raise HTTPException(409, 'Die Liste hat sich geändert. Bitte sieh sie noch einmal an.') from None
    return public(identifier, *row)


@router.post('/{identifier}/agree')
def agree(identifier: str, body: ToolAgreement, browser: Browser = Depends(_browser)):
    """The person looked at a new or changed tool and lets MyAI use it again."""

    def change(config, tool):
        return {**config, 'accepted': {**config['accepted'], body.tool: tool}}

    return _change(browser.owner, identifier, body.tool, body.revision, change)


@router.delete('/{identifier}')
def disconnect(identifier: str, browser: Browser = Depends(_browser)):
    _found(browser.owner, identifier)
    mcp_store.remove(browser.owner, identifier)
    with _login_lock:
        for key, item in tuple(_logins.items()):
            if item['keep'] == identifier:
                del _logins[key]
    return {'status': 'removed'}
