"""Connected services of one person: the stored connection, its sign-in and the calls to it.

Each connection is one ``Integration`` row of type ``myai_mcp`` on this device only (no sync, no backup). Its
config holds the address, the catalog of tools as last seen, the fingerprints the person agreed to (mcp_rules),
their choices per tool and the sign-in, encrypted like the other secrets. Tokens never reach a log or the model.
"""

import asyncio
import json
import logging
import secrets
from threading import Lock

from myai.app import mcp_oauth, mcp_rules
from myai.app.mcp_transport import CatalogError, connection, _endpoint
import myai.base.database as database
from myai.base.database import Integration
from myai.base.secret_storage import decrypt, encrypt

TYPE = 'myai_mcp'
MAX_CONNECTIONS = 12
CALL_SECONDS = 30
REFRESH_WAIT = 30
_LOCK = Lock()
_renewals: set = set()  # running renewals; the event loop itself holds a task only weakly
_refreshing: dict = {}  # one renewal at a time per connection; chats and clicks run in their own event loops
logger = logging.getLogger(__name__)


class Gone(Exception):
    """The connection was removed in the meantime."""


class Reconnect(Exception):
    """The sign-in ran out or was withdrawn: only the person can renew it."""


class Unavailable(Exception):
    """The service did not answer as it should; ``attempted`` when a change may have reached it, ``catalog``
    when it names its tools in a way MyAI does not take."""

    def __init__(self, attempted=False, *, catalog=False):
        super().__init__('unavailable')
        self.attempted = attempted
        self.catalog = catalog


class Changed(Exception):
    """The tool is not the one the person agreed to any more."""


def _rows(db, owner):
    return db.query(Integration).filter_by(owner=owner, type=TYPE, enabled=True)


def all_of(owner):
    """``[(id, name, config)]`` of the person's connections."""
    with database.SessionLocal() as db:
        return [(row.id, row.name, dict(row.config)) for row in _rows(db, owner).order_by(Integration.name)]


def get(owner, identifier):
    with database.SessionLocal() as db:
        row = _rows(db, owner).filter_by(id=identifier).one_or_none()
        if row is None:
            raise Gone
        return row.name, dict(row.config)


def update(owner, identifier, change, *, expect=None):
    """``change(config) -> config`` under the lock; ``expect`` is the revision the person saw."""
    with _LOCK, database.SessionLocal.begin() as db:
        row = _rows(db, owner).filter_by(id=identifier).one_or_none()
        if row is None:
            raise Gone
        config = dict(row.config)
        if expect is not None and config['revision'] != expect:
            raise Changed
        fresh = change(config)
        if fresh != row.config:
            row.config = {**fresh, 'revision': secrets.token_hex(16)}
        return row.name, dict(row.config)


def remove(owner, identifier):
    with _LOCK, database.SessionLocal.begin() as db:
        row = _rows(db, owner).filter_by(id=identifier).one_or_none()
        if row is None:
            raise Gone
        db.delete(row)
        _refreshing.pop(identifier, None)


def seal(secret):
    return encrypt(json.dumps(secret)) if secret else ''


def unseal(config):
    if not config.get('secret'):
        return {}
    try:
        value = json.loads(decrypt(config['secret']))
    except (ValueError, TypeError):
        value = None
    if not isinstance(value, dict) or not value.get('access'):
        raise Reconnect
    return value


def create(owner, name, endpoint, service, auth, secret, tools, *, keep=None):
    """Store a freshly connected service; every tool it names now is agreed to by connecting.

    ``keep`` is the earlier connection being renewed: its agreement and choices stay, so a tool that changed
    meanwhile still rests.
    """
    agreed = {tool['name']: tool for tool in tools}
    choice, read_unasked = {}, False
    if keep and keep[2]['endpoint'] == endpoint:
        old = keep[2]
        agreed = {name: value for name, value in old['accepted'].items() if name in agreed}
        choice, read_unasked = old['choice'], old['read_unasked']
    config = {
        'endpoint': endpoint,
        'service': service,
        'auth': auth,
        'secret': seal(secret),
        'tools': tools,
        'accepted': agreed,
        'choice': choice,
        'read_unasked': read_unasked,
        'reconnect': False,
        'revision': secrets.token_hex(16),
    }
    with _LOCK, database.SessionLocal.begin() as db:
        if keep:
            old_row = _rows(db, owner).filter_by(id=keep[0]).one_or_none()
            if old_row is not None:
                db.delete(old_row)
                db.flush()
        if _rows(db, owner).count() >= MAX_CONNECTIONS:
            raise OverflowError
        identifier = secrets.token_hex(16)
        db.add(Integration(id=identifier, owner=owner, type=TYPE, enabled=True, name=name, config=config))
    return identifier


def usable(owner):
    """Connections that offer the model at least one tool."""
    return [
        (identifier, name, config)
        for identifier, name, config in all_of(owner)
        if not config.get('reconnect')
        and any(mcp_rules.mode(config, tool) in (mcp_rules.READ, mcp_rules.ASK) for tool in config['tools'])
    ]


def _mark_reconnect(owner, identifier):
    try:
        update(owner, identifier, lambda config: {**config, 'reconnect': True})
    except Gone:
        pass


def _refresh_lock(identifier):
    with _LOCK:
        return _refreshing.setdefault(identifier, Lock())


async def _hold(lock):
    """Wait without a thread of its own: cancelled or out of time, nothing stays locked."""
    async with asyncio.timeout(REFRESH_WAIT):
        while not lock.acquire(blocking=False):
            await asyncio.sleep(0.05)


async def _access(owner, identifier, *, force=False):
    """The stored token of a connection, renewed first when it ran out."""
    _, config = get(owner, identifier)
    if config.get('reconnect'):
        raise Reconnect
    secret = unseal(config)
    if config['auth'] != 'oauth' or not (force or mcp_oauth.expired(secret)):
        return secret.get('access')
    lock = _refresh_lock(identifier)
    try:
        await _hold(lock)
    except TimeoutError:
        raise Unavailable from None
    # „Stopp“ in the middle must not lose the new token: many services take the old one only once.
    task = asyncio.create_task(_renew(owner, identifier, secret.get('access')))
    _renewals.add(task)

    def done(finished):
        lock.release()
        _renewals.discard(finished)
        if not finished.cancelled():
            finished.exception()  # after „Stopp“ nobody else asks for it

    task.add_done_callback(done)
    return await asyncio.shield(task)


async def _renew(owner, identifier, old_access):
    _, config = get(owner, identifier)
    fresh_secret = unseal(config)
    if fresh_secret.get('access') != old_access:
        return fresh_secret['access']
    try:
        renewed = await mcp_oauth.refresh(fresh_secret, _endpoint(config['endpoint']))
    except mcp_oauth.SignInError as error:
        if str(error) != 'expired':
            raise Unavailable from None  # busy or broken just now: the sign-in may well be fine
        _mark_reconnect(owner, identifier)
        raise Reconnect from None
    except Exception:
        raise Unavailable from None
    sealed = seal({**fresh_secret, **renewed})
    update(owner, identifier, lambda current: {**current, 'secret': sealed})
    return renewed['access']


async def session_run(endpoint, token, work, *, authorize=lambda: None):
    """``work(session)`` on one connection; raises Reconnect or Unavailable, never the service's words."""
    refused, done = [], []
    try:
        async with asyncio.timeout(CALL_SECONDS):
            async with connection(endpoint, token, authorize, refused) as session:
                done.append(await work(session))
    except Exception as error:
        if done:  # the answer is here; only closing the connection failed
            return done[0]
        if refused:
            raise Reconnect from None
        logger.warning('Verbundener Dienst nicht erreichbar (%s)', type(error).__name__)
        raise Unavailable(catalog=_catalog_error(error)) from None
    return done[0]


def _catalog_error(error):
    if isinstance(error, BaseExceptionGroup):
        return any(_catalog_error(item) for item in error.exceptions)
    return isinstance(error, CatalogError)


async def _with_sign_in(owner, identifier, work, sent=lambda: False):
    """``work(session)`` with the stored sign-in; one renewal if the service turns the token away.

    Once ``sent()`` says a call has left, it is never sent again, whatever the answer was."""
    name, config = get(owner, identifier)
    token = await _access(owner, identifier)

    def authorize():
        get(owner, identifier)

    try:
        return await session_run(config['endpoint'], token, work, authorize=authorize), token
    except Reconnect:
        if sent():
            raise Unavailable(attempted=True) from None
        if config['auth'] == 'oauth':
            try:
                token = await _access(owner, identifier, force=True)
                return await session_run(config['endpoint'], token, work, authorize=authorize), token
            except Reconnect:
                if sent():
                    raise Unavailable(attempted=True) from None
        _mark_reconnect(owner, identifier)
        raise


def _leaks(token, value):
    return bool(token) and token in json.dumps(value, ensure_ascii=False)


def _store_catalog(owner, identifier, tools):
    return update(owner, identifier, lambda config: {**config, 'tools': tools})[1]


async def refresh_catalog(owner, identifier):
    async def work(session):
        return await session.list_tools()

    tools, token = await _with_sign_in(owner, identifier, work)
    if _leaks(token, tools):
        raise Unavailable
    return _store_catalog(owner, identifier, tools)


async def call(owner, identifier, tool, arguments, agreed):
    """Run one tool once, only while it is still the one the person agreed to; returns the MCP result."""
    state = {'attempted': False, 'catalog': None}

    async def work(session):
        tools = await session.list_tools()
        current = next((item for item in tools if item['name'] == tool), None)
        if current is None or mcp_rules.fingerprint(current) != agreed:
            state['catalog'] = tools
            return None
        state['attempted'] = True
        return await session.call_tool(tool, arguments)

    try:
        result, token = await _with_sign_in(owner, identifier, work, sent=lambda: state['attempted'])
    except Unavailable:
        raise Unavailable(attempted=state['attempted']) from None
    if result is None:
        if state['catalog'] is not None and not _leaks(token, state['catalog']):
            _store_catalog(owner, identifier, state['catalog'])
        raise Changed
    if _leaks(token, result):
        return {'content': [], 'isError': True}
    return result
