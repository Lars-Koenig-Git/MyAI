"""Which search service MyAI uses, owner-scoped search keys and consent to a shared service.

Only the explicitly selected service may search, independently of the chat model.
"""

import ipaddress
import os
import re
from datetime import UTC, datetime
from threading import RLock
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from myai.base.database import ModelEndpoint, SessionLocal
from myai.assistant import _endpoint_id, _owner, _owner_preferences

router = APIRouter()
_lock = RLock()
_BASE_URL = "https://api.search.brave.com"
_KEY_URL = "https://brave.com/search/api/"
_NAMESPACE = "search-brave"
_SHARED_NAMESPACE = "search-shared"
# The code stays for every client that already knows it: "a search service is missing".
BRAVE_KEY_REQUIRED = 'BRAVE_SEARCH_KEY_REQUIRED'
SEARCH_KEY_REQUIRED = 'Öffne „Websuche“ und richte einen Suchdienst ein oder wähle einen vorhandenen aus.'
_SHARED_CONSENT = 'myai_shared_search_endpoint'
_BRAVE_CHECK = 'myai_brave_connection_check'
_CHOICE = 'myai_search_provider'
_SEARXNG = 'myai_searxng_url'
CHOICES = ('brave', 'shared', 'openrouter', 'searxng', 'tavily')
OPENROUTER_URL = 'https://openrouter.ai/api/v1'
# Tavily keys use the same encrypted, owner-scoped endpoint store as Brave keys.
_KEY_SERVICES = {
    'brave': {'namespace': _NAMESPACE, 'base_url': _BASE_URL, 'name': 'Brave Search', 'check': _BRAVE_CHECK},
    'tavily': {
        'namespace': 'search-tavily',
        'base_url': 'https://api.tavily.com',
        'name': 'Tavily',
        'check': 'myai_tavily_connection_check',
    },
    # Fachliteratur (Literatur 1): the OpenAlex key, same store and rules; it never chooses the web search.
    'openalex': {
        'namespace': 'literature-openalex',
        'base_url': 'https://api.openalex.org',
        'name': 'OpenAlex',
        'check': 'myai_openalex_connection_check',
    },
}


_BUILTIN_KEY_SERVICES = frozenset({'brave', 'tavily', 'openalex'})


def register_key_service(service_id: str, *, namespace: str, base_url: str, name: str, check: str) -> None:
    """Register an external data service in the encrypted owner-scoped key store."""
    if service_id in _BUILTIN_KEY_SERVICES:
        raise ValueError('Built-in key services cannot be replaced.')
    if not base_url.startswith('https://') or not namespace or not name or not check:
        raise ValueError('Invalid key service definition.')
    _KEY_SERVICES[service_id] = {
        'namespace': namespace,
        'base_url': base_url,
        'name': name,
        'check': check,
    }


def unregister_key_service(service_id: str) -> None:
    if service_id not in _BUILTIN_KEY_SERVICES:
        _KEY_SERVICES.pop(service_id, None)


def _row(db, owner, namespace=_NAMESPACE):
    return db.query(ModelEndpoint).filter_by(id=_endpoint_id(owner, namespace), owner=owner).first()


def _credential(owner, service='brave'):
    if not isinstance(owner, str) or not owner:
        return None
    spec = _KEY_SERVICES[service]
    with SessionLocal() as db:
        row = _row(db, owner, spec['namespace'])
        if row and row.base_url == spec['base_url'] and row.is_enabled is False and row.api_key:
            return row.api_key, row.updated_at.isoformat()
    return None


def read_search_key(owner: str) -> str | None:
    """Return a key only to the owner-scoped search transport, never to the client."""
    credential = _credential(owner)
    return credential[0] if credential else None


def read_tavily_key(owner: str) -> str | None:
    credential = _credential(owner, 'tavily')
    return credential[0] if credential else None


def read_openalex_key(owner: str) -> str | None:
    """The OpenAlex key for the literature search only (myai.literature_tool), never for the client."""
    credential = _credential(owner, 'openalex')
    return credential[0] if credential else None


def read_service_key(owner: str, service: str) -> str | None:
    """The key of a data service (``myai.data_services``) for the code that calls the service, never for the client."""
    credential = _credential(owner, service)
    return credential[0] if credential else None


def service_key_state(owner: str, service: str) -> dict:
    """What the page may learn of a saved service key: whether there is one and what its last check said."""
    credential = _credential(owner, service)
    state = {'configured': bool(credential)}
    if verification := _verification(_owner_preferences(owner), service, credential):
        state['verification'] = verification
    return state


def forget_service_key(owner: str, service: str) -> None:
    _forget_key(owner, service)


def read_openrouter_key(owner: str) -> str | None:
    """The OpenRouter key saved for chat models; it searches only at openrouter.ai itself."""
    from myai.assistant import read_provider

    if not isinstance(owner, str) or not owner:
        return None
    record = read_provider(owner, 'openrouter')
    if record and record['base_url'] == OPENROUTER_URL and record['key']:
        return record['key']
    return None


def _valid_searxng(value):
    """A SearXNG address the person typed: HTTPS anywhere, plain HTTP only on this device."""
    from myai.assistant import _valid_base_url

    if not isinstance(value, str) or len(value) > 300:
        return None
    try:
        url = _valid_base_url(value.strip())
    except HTTPException:
        return None
    from myai.web_access import searxng_addresses

    parts = urlsplit(url)
    host = (parts.hostname or '').lower().rstrip('.')
    if host in {'metadata', 'metadata.google.internal'}:
        return None
    try:
        searxng_addresses(url, {str(ipaddress.ip_address(host))})
    except ValueError:
        pass  # A name; its addresses are checked at every search.
    except PermissionError:
        return None
    if parts.path.rstrip('/').endswith('/search'):
        url = url[: -len('/search')]
    return url


def read_searxng(owner):
    if not isinstance(owner, str) or not owner:
        return None
    return _valid_searxng(_owner_preferences(owner).get(_SEARXNG))


def search_choice(owner):
    if not isinstance(owner, str) or not owner:
        return None
    value = _owner_preferences(owner).get(_CHOICE)
    return value if value in CHOICES else None


def search_route(owner):
    """Only read the chosen service. Missing access never authorizes a different service."""
    choice = search_choice(owner)
    read = {
        'brave': read_search_key,
        'shared': read_shared_search,
        'openrouter': read_openrouter_key,
        'searxng': read_searxng,
        'tavily': read_tavily_key,
    }.get(choice)
    if read and (access := read(owner)):
        return choice, access
    return None


def _validated_service(endpoint, token):
    from myai.web_access import _url

    if not isinstance(endpoint, str) or not isinstance(token, str):
        return None
    endpoint, token = endpoint.strip(), token.strip()
    if (
        not re.fullmatch(r'[A-Za-z0-9_-]{43,128}', token)
        or len(endpoint) > 300
        or any(ord(c) < 33 or ord(c) > 126 for c in endpoint)
    ):
        return None
    try:
        parts = urlsplit(endpoint)
        if parts.scheme != 'https' or parts.path != '/v1/search' or '?' in endpoint or '#' in endpoint:
            return None
        return _url(endpoint), token
    except ValueError:
        return None


def shared_search_config():
    return _validated_service(
        os.environ.get('MYAI_SEARCH_SERVICE_URL', ''), os.environ.get('MYAI_SEARCH_SERVICE_TOKEN', '')
    )


def _saved_shared_search(owner):
    with SessionLocal() as db:
        row = _row(db, owner, _SHARED_NAMESPACE)
        if row and row.is_enabled is False:
            return _validated_service(row.base_url, row.api_key)
    return None


def read_shared_search(owner):
    if not isinstance(owner, str) or not owner:
        return None
    service = shared_search_config()
    if service:
        return service if _owner_preferences(owner).get(_SHARED_CONSENT) == service[0] else None
    return _saved_shared_search(owner)


def search_available(owner):
    return search_route(owner) is not None


_MISSING = {
    'shared': 'Öffne „Websuche“ und prüfe den Zugang zum gemeinsamen Suchdienst.',
    'openrouter': 'Für die Suche über OpenRouter fehlt der OpenRouter-Schlüssel. '
    'Richte OpenRouter unter „Modelle“ ein oder wähle unter „Websuche“ einen anderen Suchdienst.',
    'brave': 'Für die Suche mit Brave fehlt der Brave-Schlüssel. Öffne „Websuche“ und trage ihn ein.',
    'tavily': 'Für die Suche mit Tavily fehlt der Tavily-Schlüssel. Öffne „Websuche“ und trage ihn ein.',
    'searxng': 'Für die Suche mit SearXNG fehlt die Adresse. Öffne „Websuche“ → „Für Entwickler“.',
}


def search_setup_message(owner=None):
    return _MISSING.get(search_choice(owner), SEARCH_KEY_REQUIRED)


# A sentence of an answer that says a search was missing: MyAI speaks of itself, of the web and of a no …
_NO_SEARCH = [
    re.compile(pattern, re.I)
    for pattern in (
        r'\b(?:ich|mir|websuche|i|web search)\b',
        r'\b(?:web|internet|online|websuche|nachschauen|nachsehen|nachschlagen|nachgesehen|nachgeschaut)\b',
        r'\b(?:nicht|kein\w*|ohne|not|no|cannot|without)\b|n.t\b',
    )
]
# … and a question that needs one.
_ASKS_FOR_NEW = re.compile(
    r'\b(?:aktuell\w*|neueste\w*|öffnungszeit\w*|geöffnet|öffnet|schließt|wetter|nachrichten|schlagzeilen|spielplan'
    r'|fahrplan|aktienkurs|latest|news|weather|opening hours)\b[^?]*\?\s*\Z',
    re.I,
)
_ASKS_TO_SEARCH = re.compile(
    r'\b(?:such\w*|schau\w*|recherchier\w*|search|look)\b[^.!?\n]{0,60}\b(?:web|internet|netz|online|google)\b'
    r'|\b(?:im|the) (?:web|internet|netz)\b[^.!?\n]{0,60}\b(?:such\w*|schau\w*|recherchier\w*)',
    re.I,
)


def search_was_missing(answer, owner, question='', failed=False):
    """Whether a search would have helped and none is set up. MyAI looks at that itself: at the person's question, at
    ``failed`` (pages the model tried to open without a search) and at what the answer says about it."""
    from myai.web_access import _PERSONAL_LOOKUP, _user_urls

    question = question[:2000]
    asked = _ASKS_TO_SEARCH.search(question) or (
        _ASKS_FOR_NEW.search(question) and not _PERSONAL_LOOKUP.search(question)
    )
    tried = failed and not _user_urls(question)
    said = any(all(part.search(sentence) for part in _NO_SEARCH) for sentence in re.split(r'[.!?\n]', answer))
    return bool(asked or tried or said) and not search_available(owner)


def _verification(prefs, service, credential):
    check = prefs.get(_KEY_SERVICES[service]['check'])
    if credential and isinstance(check, dict) and check.get('revision') == credential[1]:
        return {field: check[field] for field in ('ok', 'message', 'checked_at') if field in check}
    return None


def _status(owner):
    from myai.assistant_context import web_enabled_for

    credential = _credential(owner)
    tavily = _credential(owner, 'tavily')
    prefs = _owner_preferences(owner)
    route = search_route(owner)
    status = {
        'choice': search_choice(owner),
        'active': route[0] if route else None,
        'openrouter': {'available': bool(read_openrouter_key(owner))},
        'tavily': {'configured': bool(tavily)},
        'searxng': {'url': read_searxng(owner)},
        'provider': 'brave',
        'configured': bool(credential),
        'key_url': _KEY_URL,
        'status': 'configured' if credential else 'not_configured',
        'web_enabled': web_enabled_for(owner),
    }
    if verification := _verification(prefs, 'brave', credential):
        status['verification'] = verification
    if verification := _verification(prefs, 'tavily', tavily):
        status['tavily']['verification'] = verification
    if service := shared_search_config():
        status['shared'] = {'endpoint': service[0], 'enabled': prefs.get(_SHARED_CONSENT) == service[0]}
    elif service := _saved_shared_search(owner):
        status['shared'] = {'endpoint': service[0], 'enabled': True, 'stored': True}
    return status


@router.get('/api/myai/assistant/search')
def get_search_settings(request: Request):
    return _status(_owner(request))


async def _test_key(request, service):
    from myai import web_access
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)
    if not web_enabled_for(owner):
        raise HTTPException(409, WEB_DISABLED)
    credential = _credential(owner, service)
    if not credential:
        raise HTTPException(
            409, SEARCH_KEY_REQUIRED if service == 'brave' else 'Noch kein Tavily-Schlüssel gespeichert.'
        )
    probe = web_access.test_brave_connection if service == 'brave' else web_access.test_tavily_connection
    result = await probe(owner, credential[0])
    checked_at = datetime.now(UTC).isoformat(timespec='seconds')
    with _lock:
        if _credential(owner, service) != credential:
            raise HTTPException(409, 'Der Suchschlüssel wurde geändert. Bitte erneut prüfen.')
        if not web_enabled_for(owner):
            raise HTTPException(409, WEB_DISABLED)
        check = {
            'revision': credential[1],
            'ok': result['ok'],
            'checked_at': checked_at,
            'message': result.get('message', ''),
        }
        name = _KEY_SERVICES[service]['check']
        _update_for_user(owner, lambda prefs: prefs.update({name: check}), inherit_legacy=False)
    return {**result, 'checked_at': checked_at}


@router.post('/api/myai/assistant/search/test')
async def test_search_settings(request: Request):
    return await _test_key(request, 'brave')


@router.post('/api/myai/assistant/search/tavily/test')
async def test_tavily_settings(request: Request):
    return await _test_key(request, 'tavily')


async def _json_body(request, message):
    try:
        return await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, message) from None


@router.put('/api/myai/assistant/search/choice')
async def set_search_choice(request: Request):
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)
    body = await _json_body(request, 'Ungültige Auswahl')
    if not isinstance(body, dict) or set(body) != {'choice'} or body['choice'] not in CHOICES:
        raise HTTPException(422, 'Bitte einen der angebotenen Suchdienste wählen.')
    _update_for_user(owner, lambda prefs: prefs.update({_CHOICE: body['choice']}), inherit_legacy=False)
    return _status(owner)


@router.put('/api/myai/assistant/search/searxng')
async def save_searxng(request: Request):
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)
    body = await _json_body(request, 'Ungültige Adresse')
    url = _valid_searxng(body.get('url')) if isinstance(body, dict) and set(body) == {'url'} else None
    if not url:
        raise HTTPException(
            422,
            'Diese Adresse geht nicht. Erlaubt sind HTTPS-Adressen im Internet oder im Heimnetz; '
            'unverschlüsseltes http:// nur auf diesem Gerät (127.0.0.1).',
        )
    _update_for_user(owner, lambda prefs: prefs.update({_SEARXNG: url}), inherit_legacy=False)
    return _status(owner)


@router.delete('/api/myai/assistant/search/searxng')
def delete_searxng(request: Request):
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)

    def forget(prefs):
        prefs.pop(_SEARXNG, None)

    _update_for_user(owner, forget, inherit_legacy=False)
    return _status(owner)


@router.put('/api/myai/assistant/search/shared')
async def set_shared_search(request: Request):
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Freigabe') from None
    if not isinstance(body, dict) or set(body) != {'enabled', 'endpoint'} or not isinstance(body['enabled'], bool):
        raise HTTPException(422, 'Ungültige Freigabe')
    service = shared_search_config()
    if not service or body['endpoint'] != service[0]:
        raise HTTPException(409, 'Der Suchdienst hat sich geändert. Bitte Websuche erneut öffnen.')
    approved = service[0] if body['enabled'] else None
    _update_for_user(owner, lambda prefs: prefs.update({_SHARED_CONSENT: approved}), inherit_legacy=False)
    return _status(owner)


@router.put('/api/myai/assistant/search/shared/connection')
async def save_shared_connection(request: Request):
    owner = _owner(request)
    if shared_search_config():
        raise HTTPException(409, 'Diese Installation stellt bereits einen gemeinsamen Suchdienst bereit.')
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültiger Suchzugang') from None
    if not isinstance(body, dict) or set(body) != {'endpoint', 'token'}:
        raise HTTPException(422, 'Bitte Suchdienst-Adresse und Installationsschlüssel angeben.')
    service = _validated_service(body['endpoint'], body['token'])
    if not service:
        raise HTTPException(
            422,
            'Bitte eine öffentliche HTTPS-Adresse mit /v1/search und einen gültigen Installationsschlüssel angeben.',
        )
    endpoint, token = service
    with _lock, SessionLocal.begin() as db:
        row = _row(db, owner, _SHARED_NAMESPACE)
        if row is None:
            row = ModelEndpoint(id=_endpoint_id(owner, _SHARED_NAMESPACE), owner=owner, name='MyAI-Suchdienst')
            db.add(row)
        row.base_url = endpoint
        row.api_key = token
        row.is_enabled = False
        row.model_refresh_mode = 'manual'
    return _status(owner)


@router.delete('/api/myai/assistant/search/shared/connection')
def delete_shared_connection(request: Request):
    owner = _owner(request)
    with _lock, SessionLocal.begin() as db:
        if (row := _row(db, owner, _SHARED_NAMESPACE)) is not None:
            db.delete(row)
    return _status(owner)


async def typed_key(request):
    body = await _json_body(request, 'Ungültige Anfrage')
    if not isinstance(body, dict) or set(body) != {'api_key'} or not isinstance(body.get('api_key'), str):
        raise HTTPException(422, 'Bitte einen gültigen API-Schlüssel angeben')
    key = body['api_key'].strip()
    if key.startswith('enc:') or not re.fullmatch(r'[!-~]{1,4096}', key):
        raise HTTPException(422, 'Bitte einen gültigen API-Schlüssel angeben')
    return key


async def _save_key(request, service):
    owner = _owner(request)
    _store_key(owner, service, await typed_key(request))
    return _status(owner)


def _store_key(owner, service, key):
    spec = _KEY_SERVICES[service]
    with _lock:
        db = SessionLocal()
        try:
            row = _row(db, owner, spec['namespace'])
            if row and row.base_url != spec['base_url']:
                raise HTTPException(409, 'Suchanbieterkonfiguration ist ungültig')
            if not row:
                row = ModelEndpoint(
                    id=_endpoint_id(owner, spec['namespace']),
                    owner=owner,
                    name=spec['name'],
                    base_url=spec['base_url'],
                )
                db.add(row)
            row.api_key = key
            row.updated_at = datetime.now(UTC).replace(tzinfo=None)
            row.is_enabled = False
            row.pinned_models = '[]'
            row.cached_models = '[]'
            row.model_refresh_mode = 'manual'
            db.commit()
        finally:
            db.close()


def _delete_key(request, service):
    owner = _owner(request)
    _forget_key(owner, service)
    return _status(owner)


def _forget_key(owner, service):
    spec = _KEY_SERVICES[service]
    with _lock:
        db = SessionLocal()
        try:
            row = _row(db, owner, spec['namespace'])
            if row and row.base_url == spec['base_url']:
                db.delete(row)
                db.commit()
        finally:
            db.close()


@router.post('/api/myai/assistant/search')
async def save_search_settings(request: Request):
    return await _save_key(request, 'brave')


@router.delete('/api/myai/assistant/search')
def delete_search_settings(request: Request):
    return _delete_key(request, 'brave')


@router.post('/api/myai/assistant/search/tavily')
async def save_tavily_settings(request: Request):
    return await _save_key(request, 'tavily')


@router.delete('/api/myai/assistant/search/tavily')
def delete_tavily_settings(request: Request):
    return _delete_key(request, 'tavily')


# Fachliteratur (Literatur 1): the OpenAlex key. It is checked before it is kept: a key OpenAlex does not
# know is not saved; when OpenAlex cannot be reached it is saved with that said, like the web search keys.
_KEY_SAVED = 'Es ist schon ein Schlüssel gespeichert. Entferne ihn zuerst, wenn du einen neuen anfordern willst.'
_EMAIL = re.compile(r'[^@\s<>",;]{1,64}@[^@\s<>",;]{1,255}\.[^@\s<>",;.]{2,63}')


def _literature_status(owner):
    from myai.assistant_context import web_enabled_for
    from myai.literature_openalex import SIGNUP_URL

    credential = _credential(owner, 'openalex')
    status = {
        'configured': bool(credential),
        'web_enabled': web_enabled_for(owner),
        'signup_url': SIGNUP_URL,
    }
    if verification := _verification(_owner_preferences(owner), 'openalex', credential):
        status['verification'] = verification
    return status


def _web_guard(owner):
    from myai.assistant_context import WEB_DISABLED, web_enabled_for

    def authorize():
        if not web_enabled_for(owner):
            raise PermissionError(WEB_DISABLED)

    return authorize


def note_key_works(owner, service, key):
    """A search with this key worked: the settings need not call it unchecked any more."""
    import logging

    from sqlalchemy.exc import SQLAlchemyError

    try:
        credential = _credential(owner, service)
        known = _verification(_owner_preferences(owner), service, credential)
        if credential and not (known and known.get('ok')):
            _note_check(owner, key, {'ok': True, 'message': ''}, service)
    except (OSError, SQLAlchemyError, HTTPException):
        logging.getLogger(__name__).warning(
            'Der Suchschlüssel konnte nicht als geprüft vermerkt werden.', exc_info=True
        )


def _note_check(owner, key, result, service='openalex'):
    """The result belongs to the revision that holds exactly the checked key; a key saved in between
    (another tab, another device) keeps its own state and is never called „bestätigt“."""
    from myai.api.prefs_routes import _update_for_user

    with _lock:
        credential = _credential(owner, service)
        if not credential or credential[0] != key:
            return False
        check = {
            'revision': credential[1],
            'ok': result['ok'],
            'checked_at': datetime.now(UTC).isoformat(timespec='seconds'),
            'message': result['message'],
        }
        name = _KEY_SERVICES[service]['check']
        _update_for_user(owner, lambda prefs: prefs.update({name: check}), inherit_legacy=False)
    return True


@router.get('/api/myai/assistant/search/literature')
def get_literature_settings(request: Request):
    return _literature_status(_owner(request))


async def save_checked_key(owner, service, key, check):
    """Check a typed key (``check(key, authorize)`` -> ``{'ok', 'kind', 'message'}``) before it is kept, then keep it.

    A key the service does not know (``kind`` ``rejected``) is not saved (422). When the service cannot be reached, or the
    web is off, the key is saved and said to be unchecked. Returns whether it was checked."""
    import asyncio

    from myai.assistant_context import web_enabled_for

    result = None
    if web_enabled_for(owner):
        try:
            result = await asyncio.to_thread(check, key, _web_guard(owner))
        except PermissionError:
            result = None
        if result and result['kind'] == 'rejected':
            raise HTTPException(422, result['message'] + ' Der Schlüssel wurde nicht gespeichert.')
    _store_key(owner, service, key)
    if result:
        _note_check(owner, key, result, service)
    return result is not None


async def test_checked_key(owner, service, check):
    """Check the saved key again and note the result on the very key that was checked (409 when it changed meanwhile)."""
    import asyncio

    from myai.assistant_context import WEB_DISABLED, web_enabled_for

    if not web_enabled_for(owner):
        raise HTTPException(409, WEB_DISABLED)
    credential = _credential(owner, service)
    if not credential:
        raise HTTPException(409, f'Noch kein {_KEY_SERVICES[service]["name"]}-Schlüssel gespeichert.')
    try:
        result = await asyncio.to_thread(check, credential[0], _web_guard(owner))
    except PermissionError:
        raise HTTPException(409, WEB_DISABLED) from None
    with _lock:
        if _credential(owner, service) != credential or not _note_check(owner, credential[0], result, service):
            raise HTTPException(409, 'Der Schlüssel wurde gerade geändert. Bitte erneut prüfen.')
    return result


@router.post('/api/myai/assistant/search/literature')
async def save_literature_key(request: Request):
    from myai.literature_openalex import check_key

    owner = _owner(request)
    await save_checked_key(owner, 'openalex', await typed_key(request), check_key)
    return _literature_status(owner)


@router.post('/api/myai/assistant/search/literature/test')
async def test_literature_key(request: Request):
    from myai.literature_openalex import check_key

    owner = _owner(request)
    await test_checked_key(owner, 'openalex', check_key)
    return _literature_status(owner)


@router.post('/api/myai/assistant/search/literature/request')
async def request_literature_key(request: Request):
    """„Schlüssel besorgen“: the typed address goes to api.openalex.org only; it is not kept or logged."""
    import asyncio

    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.literature_openalex import MESSAGES, OpenAlexError, request_key

    owner = _owner(request)
    body = await _json_body(request, 'Ungültige Anfrage')
    email = body.get('email') if isinstance(body, dict) and set(body) == {'email'} else None
    if not isinstance(email, str) or len(email) > 320 or not _EMAIL.fullmatch(email.strip()):
        raise HTTPException(422, 'Bitte eine vollständige E-Mail-Adresse eintragen.')
    if not web_enabled_for(owner):
        raise HTTPException(409, WEB_DISABLED)
    if _credential(owner, 'openalex'):
        raise HTTPException(409, _KEY_SAVED)
    try:
        key = await asyncio.to_thread(request_key, email.strip(), _web_guard(owner))
    except PermissionError:
        raise HTTPException(409, WEB_DISABLED) from None
    except OpenAlexError as error:
        raise HTTPException(422 if error.kind in ('email', 'key_exists', 'pending') else 502, str(error)) from None
    with _lock:
        if _credential(owner, 'openalex'):  # saved meanwhile (another tab or device): it stays
            raise HTTPException(409, _KEY_SAVED)
        _store_key(owner, 'openalex', key)
        _note_check(owner, key, {'ok': False, 'message': MESSAGES['not_activated']})
    return {**_literature_status(owner), 'requested': True}


@router.delete('/api/myai/assistant/search/literature')
def delete_literature_key(request: Request):
    owner = _owner(request)
    _forget_key(owner, 'openalex')
    return _literature_status(owner)
