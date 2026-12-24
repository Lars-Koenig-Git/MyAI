"""Sign in to a connected service: OAuth 2.1 with PKCE, published metadata and dynamic client registration.

Every address a service names is checked like the connection itself: public HTTPS (this device only for an own
loopback connection), no redirect is followed, answers are bounded. Tokens never reach a log or the model.
"""

import asyncio
from contextlib import asynccontextmanager
import json
import time
from urllib.parse import urlencode, urlsplit

import httpx2
from mcp.client.auth import OAuthFlowError
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
    extract_scope_from_www_auth,
    validate_metadata_issuer,
)
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed

from myai.app.mcp_transport import _endpoint, _Transport
from myai.app.network import resolved_network_access

TIMEOUT = 20
_EXPIRY_MARGIN = 60


class SignInError(Exception):
    """Nothing about the service's answer: its words are not shown. ``expired``: only signing in again helps."""


def _checked(url, local):
    try:
        is_local = _endpoint(str(url))
    except (ValueError, TypeError):
        raise SignInError('address') from None
    if is_local and not local:
        raise SignInError('address')
    return str(url), is_local


@asynccontextmanager
async def _http(url, local):
    url, is_local = _checked(url, local)
    async with asyncio.timeout(TIMEOUT):
        async with resolved_network_access(url, public_only=not is_local):
            async with httpx2.AsyncClient(
                transport=_Transport(),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx2.Timeout(TIMEOUT, connect=10),
                headers={'Accept-Encoding': 'identity'},
            ) as client:
                yield client, url


async def _get(url, local):
    async with _http(url, local) as (client, url):
        response = await client.get(url, headers={'Accept': 'application/json'})
        return response.status_code, await response.aread()


async def _post(url, local, **body):
    async with _http(url, local) as (client, url):
        response = await client.post(url, headers={'Accept': 'application/json'}, **body)
        return response.status_code, await response.aread()


async def challenge(endpoint, local):
    """The 401 answer of a service that wants a sign-in, else None."""
    async with _http(endpoint, local) as (client, url):
        request = client.build_request(
            'POST',
            url,
            headers={'Accept': 'application/json, text/event-stream'},
            json={
                'jsonrpc': '2.0',
                'id': 1,
                'method': 'initialize',
                'params': {
                    'protocolVersion': '2025-06-18',
                    'capabilities': {},
                    'clientInfo': {'name': 'MyAI', 'version': '1'},
                },
            },
        )
        response = await client.send(request, stream=True)
        try:
            return response if response.status_code == 401 else None
        finally:
            await response.aclose()


async def discover(endpoint, local, response):
    """What the sign-in needs: the resource, its authorization server's metadata and the scopes to ask for."""
    resource = None
    for url in build_protected_resource_metadata_discovery_urls(
        extract_resource_metadata_from_www_auth(response), endpoint
    ):
        status, body = await _get(url, local)
        if status == 200:
            try:
                resource = ProtectedResourceMetadata.model_validate_json(body)
            except ValueError:
                continue
            break
    server = None
    if resource is not None:
        if not check_resource_allowed(endpoint, str(resource.resource)):
            raise SignInError('resource')
        server = str(resource.authorization_servers[0])
        _checked(server, local)
    metadata = None
    for url in build_oauth_authorization_server_metadata_discovery_urls(server, endpoint):
        status, body = await _get(url, local)
        if status == 200:
            try:
                metadata = OAuthMetadata.model_validate_json(body)
            except ValueError:
                continue
            break
    if metadata is None:
        raise SignInError('metadata')
    if server is not None:
        try:
            validate_metadata_issuer(metadata, server)
        except OAuthFlowError:
            raise SignInError('issuer') from None
    if 'S256' not in (metadata.code_challenge_methods_supported or []):
        raise SignInError('pkce')
    if metadata.registration_endpoint is None:
        raise SignInError('registration')
    scope = extract_scope_from_www_auth(response)
    if not scope and resource is not None and resource.scopes_supported:
        scope = ' '.join(resource.scopes_supported)
    return {
        'resource': str(resource.resource) if resource is not None else endpoint,
        'authorize': str(metadata.authorization_endpoint),
        'token': str(metadata.token_endpoint),
        'registration': str(metadata.registration_endpoint),
        'issuer': str(metadata.issuer),
        'iss_required': bool(metadata.authorization_response_iss_parameter_supported),
        'scope': scope or '',
    }


async def register(found, local, redirect):
    """Register this MyAI as a public client; nothing about the person goes along."""
    body = {
        'client_name': 'MyAI',
        'redirect_uris': [redirect],
        'grant_types': ['authorization_code', 'refresh_token'],
        'response_types': ['code'],
        'token_endpoint_auth_method': 'none',
    }
    if found['scope']:
        body['scope'] = found['scope']
    status, raw = await _post(found['registration'], local, json=body)
    try:
        data = json.loads(raw) if status in (200, 201) else None
        client_id = data['client_id']
        assert isinstance(client_id, str) and 0 < len(client_id) <= 2048
    except (ValueError, KeyError, TypeError, AssertionError):
        raise SignInError('registration') from None
    secret = data.get('client_secret')
    return {'client_id': client_id, 'client_secret': secret if isinstance(secret, str) else ''}


def authorization_url(found, local, client_id, redirect, state, challenge_code):
    url = urlsplit(found['authorize'])
    loopback = url.hostname in ('127.0.0.1', 'localhost', '::1')
    if (
        url.username
        or url.password
        or url.fragment
        or not url.hostname
        or (url.scheme != 'https' and not (local and loopback and url.scheme == 'http'))
    ):
        raise SignInError('address')
    query = {
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': redirect,
        'state': state,
        'code_challenge': challenge_code,
        'code_challenge_method': 'S256',
        'resource': found['resource'],
    }
    if found['scope']:
        query['scope'] = found['scope']
    return found['authorize'] + ('&' if url.query else '?') + urlencode(query)


async def _tokens(endpoint, local, form, previous_refresh=''):
    status, raw = await _post(endpoint, local, data=form)
    if status in (400, 401):
        try:
            code = json.loads(raw).get('error')
        except (ValueError, AttributeError):
            code = None
        if code in ('invalid_grant', 'invalid_client', 'unauthorized_client'):
            raise SignInError('expired')
    try:
        data = json.loads(raw) if status == 200 else None
        access = data['access_token']
        assert isinstance(access, str) and 0 < len(access) <= 8192 and all(33 <= ord(c) <= 126 for c in access)
        assert str(data.get('token_type', 'bearer')).casefold() == 'bearer'
        refresh = data.get('refresh_token') or previous_refresh
        assert isinstance(refresh, str) and len(refresh) <= 8192
        lifetime = data.get('expires_in')
        expires = time.time() + float(lifetime) if lifetime is not None else 0
    except (ValueError, KeyError, TypeError, AssertionError):
        raise SignInError('token') from None
    return {'access': access, 'refresh': refresh, 'expires': expires}


def _client_form(secret):
    form = {'client_id': secret['client_id']}
    if secret.get('client_secret'):
        form['client_secret'] = secret['client_secret']
    return form


async def exchange(secret, local, code, verifier, redirect):
    return await _tokens(
        secret['token'],
        local,
        {
            'grant_type': 'authorization_code',
            'code': code,
            'code_verifier': verifier,
            'redirect_uri': redirect,
            'resource': secret['resource'],
            **_client_form(secret),
        },
    )


def expired(secret):
    return bool(secret.get('expires')) and secret['expires'] - _EXPIRY_MARGIN <= time.time()


async def refresh(secret, local):
    """A new access token for the stored sign-in; SignInError when the person has to sign in again."""
    if not secret.get('refresh'):
        raise SignInError('expired')
    return await _tokens(
        secret['token'],
        local,
        {
            'grant_type': 'refresh_token',
            'refresh_token': secret['refresh'],
            'resource': secret['resource'],
            **_client_form(secret),
        },
        previous_refresh=secret['refresh'],
    )
