"""Owner-authorized, bounded Streamable HTTP MCP transport.

Authority and credential ownership are supplied by the caller. This module does
not grant a tool permission, retry mutations, or interpret server annotations.
"""

from contextlib import asynccontextmanager
import asyncio
import hashlib
import ipaddress
import json
import re
import ssl
from urllib.parse import urlsplit

import certifi
import httpx2
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client

from myai.app.network import public_address, resolved_network_access

MAX_BODY = 1024 * 1024
MAX_TOOLS = 200
MAX_PAGES = 20
MAX_ARGUMENTS = 128 * 1024
MAX_CATALOG_BYTES = 256 * 1024
MAX_DESCRIPTION = 4000


class CatalogError(ValueError):
    """The service answered, but names its tools in a way MyAI does not take."""


def _endpoint(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2048
        or any(not 33 <= ord(c) <= 126 for c in value)
        or any(c in value for c in '\\?#')
    ):
        raise ValueError('Ungültige MCP-Adresse')
    p = urlsplit(value)
    if not p.hostname or '%' in p.hostname or p.username is not None or p.password is not None or p.port == 0:
        raise ValueError('MCP-Adresse darf keine Zugangsdaten, Abfrage oder Fragment enthalten')
    host = p.hostname.lower().rstrip('.')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and getattr(address, 'ipv4_mapped', None) is not None:
        raise ValueError('Ungültige MCP-Adresse')
    local = host == 'localhost' or (address is not None and address.is_loopback)
    if p.scheme not in ('http', 'https') or (not local and (p.scheme != 'https' or p.port not in (None, 443))):
        raise ValueError('MCP benötigt öffentliches HTTPS oder ausdrücklich lokales Loopback')
    if not local and address is not None and not public_address(address):
        raise ValueError('Private oder spezielle IP-Adressen sind kein öffentliches MCP-Ziel')
    return local


def normalize_endpoint(value):
    _endpoint(value)
    normalized = str(httpx2.URL(value))
    _endpoint(normalized)
    return normalized


class _LimitedStream(httpx2.AsyncByteStream):
    def __init__(self, stream):
        self.stream = stream

    async def __aiter__(self):
        size = 0
        async for chunk in self.stream:
            size += len(chunk)
            if size > MAX_BODY:
                raise ValueError('MCP-Antwort ist zu groß')
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


class _Transport(httpx2.AsyncBaseTransport):
    def __init__(self, refused=None):
        # Only an answer to a POST of our own says anything about the sign-in, not one to the side channel.
        self.refused = refused
        self.inner = httpx2.AsyncHTTPTransport(
            retries=0, trust_env=False, verify=ssl.create_default_context(cafile=certifi.where())
        )

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if self.refused is not None and request.method == 'POST' and response.status_code in (401, 403):
            self.refused.append(response.status_code)
        if response.headers.get('Content-Encoding', '').strip().lower() not in ('', 'identity'):
            await response.aclose()
            raise ValueError('Komprimierte MCP-Antworten werden nicht verarbeitet')
        response.stream = _LimitedStream(response.stream)
        return response

    async def aclose(self):
        await self.inner.aclose()


def _plain(value, limit=MAX_BODY):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    if len(raw.encode('utf-8')) > limit:
        raise ValueError('MCP-Daten sind zu groß')
    return json.loads(raw)


class _ClientSession(ClientSession):
    async def validate_tool_result(self, name, result):
        # The SDK has checked the shape of the protocol response. Treat the
        # peer's declared output schema as data and never evaluate it locally.
        return None


class _Session:
    def __init__(self, session, ensure_authorized):
        self.session = session
        self.ensure_authorized = ensure_authorized

    async def list_tools(self):
        result, cursor, seen = [], None, set()
        names, catalog_bytes = set(), 0
        for _ in range(MAX_PAGES):
            self.ensure_authorized()
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            page = await self.session.list_tools(params=params)
            for tool in page.tools:
                if (
                    not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', tool.name)
                    or tool.name in names
                    or not isinstance(tool.description or '', str)
                    or not isinstance(tool.input_schema, dict)
                ):
                    raise CatalogError('Ungültige MCP-Werkzeugbeschreibung')
                description = tool.description or ''
                metadata = {
                    'name': tool.name,
                    'description': description[:MAX_DESCRIPTION],
                    'inputSchema': tool.input_schema,
                    'outputSchema': tool.output_schema,
                    'annotations': tool.annotations.model_dump(mode='json', by_alias=True, exclude_none=True)
                    if tool.annotations
                    else None,
                }
                if len(description) > MAX_DESCRIPTION:  # a change behind the cut still counts as a change
                    metadata['descriptionHash'] = hashlib.sha256(description.encode('utf-8', 'replace')).hexdigest()
                try:
                    clean = _plain(metadata, MAX_ARGUMENTS)
                except ValueError:
                    raise CatalogError('MCP-Werkzeugbeschreibung ist zu groß') from None
                names.add(tool.name)
                catalog_bytes += len(json.dumps(clean, ensure_ascii=False, separators=(',', ':')).encode())
                result.append(clean)
                if len(result) > MAX_TOOLS or catalog_bytes > MAX_CATALOG_BYTES:
                    raise CatalogError('Zu viele MCP-Werkzeuge')
            cursor = page.next_cursor
            if not cursor:
                return sorted(result, key=lambda tool: tool['name'])
            if cursor in seen or len(cursor) > 1024:
                raise ValueError('Ungültige MCP-Fortsetzung')
            seen.add(cursor)
        raise CatalogError('Zu viele MCP-Seiten')

    async def call_tool(self, name, arguments):
        if not isinstance(name, str) or not name or len(name) > 128 or not isinstance(arguments, dict):
            raise ValueError('Ungültiger MCP-Werkzeugaufruf')
        self.ensure_authorized()
        arguments = _plain(arguments, MAX_ARGUMENTS)
        result = await self.session.call_tool(name, arguments, read_timeout_seconds=30)
        return _plain(result.model_dump(mode='json', by_alias=True, exclude_none=True))


@asynccontextmanager
async def connection(endpoint, token, ensure_authorized, refused=None):
    """Connect to one endpoint; caller supplies a synchronous revocation check.

    ``refused`` collects the status of an answer that turned the sign-in away (401, 403)."""
    endpoint = normalize_endpoint(endpoint)
    local = _endpoint(endpoint)
    if not callable(ensure_authorized):
        raise TypeError('Autorisierungsprüfung fehlt')
    if token is not None and (
        not isinstance(token, str) or not token or len(token) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in token)
    ):
        raise ValueError('Ungültiges MCP-Zugangstoken')
    ensure_authorized()

    async def check_request(request):
        ensure_authorized()
        if str(request.url) != endpoint or request.method not in ('POST', 'GET', 'DELETE'):
            raise PermissionError('MCP-Anfrageziel ist nicht freigegeben')

    headers = {'Accept-Encoding': 'identity'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    async with asyncio.timeout(50):
        async with resolved_network_access(endpoint, public_only=not local):
            async with httpx2.AsyncClient(
                transport=_Transport(refused),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx2.Timeout(30, connect=10),
                headers=headers,
                event_hooks={'request': [check_request]},
            ) as client:
                async with streamable_http_client(
                    endpoint, http_client=client, terminate_on_close=False, max_sse_event_size=MAX_BODY
                ) as streams:
                    async with _ClientSession(streams[0], streams[1], read_timeout_seconds=30) as session:
                        await asyncio.wait_for(session.initialize(), timeout=30)
                        yield _Session(session, ensure_authorized)
