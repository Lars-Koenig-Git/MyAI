"""Narrow HTTPS transport adapters for existing external calendar readers.

No account is enabled here. The caller binds owner/account authority before
using these clients; each HTTP exchange gets its own existing network scope.
"""

from contextlib import asynccontextmanager
import re
from urllib.parse import unquote, urlsplit

import httpx

from myai.app.network import network_access


def _origin_path(url):
    value = str(url)
    if len(value) > 8192:
        raise ValueError('Kalenderadresse ist zu lang')
    parsed = urlsplit(value)
    if (
        parsed.scheme != 'https'
        or parsed.port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError('Kalenderzugriff benötigt ein erlaubtes HTTPS-Ziel')
    for segment in parsed.path.split('/'):
        decoded = unquote(segment)
        # Opaque provider IDs may contain an encoded slash. Preserve that ID,
        # but reject traversal parts and double-encoded path separators.
        if (
            any(part in {'.', '..'} for part in decoded.split('/'))
            or any(c in decoded for c in ('\\', '%'))
            or any(ord(c) < 32 for c in decoded)
        ):
            raise ValueError('Ungültiger Kalenderpfad')
    return parsed.hostname, parsed.path


class CalendarReadClient:
    """Streaming GET client compatible with calendar_connectors._get_all."""

    def __init__(self, provider):
        if provider not in {'google', 'microsoft'}:
            raise ValueError('Unbekannter Kalenderanbieter')
        self.provider = provider

    def _validate(self, method, url):
        host, path = _origin_path(url)
        if method != 'GET':
            raise ValueError('Dieser Kalenderanschluss erlaubt nur Lesen')
        if self.provider == 'google':
            allowed = host == 'www.googleapis.com' and (
                path == '/calendar/v3/users/me/calendarList'
                or re.fullmatch(r'/calendar/v3/calendars/[^/]+/events', path)
            )
        else:
            allowed = host == 'graph.microsoft.com' and (
                path == '/v1.0/me/calendars' or re.fullmatch(r'/v1\.0/me/calendars/[^/]+/calendarView(/delta)?', path)
            )
        if not allowed:
            raise ValueError('Ziel gehört nicht zum freigegebenen Kalenderabruf')

    @asynccontextmanager
    async def stream(self, method, url, *, headers=None, params=None):
        self._validate(method, url)
        with network_access(str(url), public_only=True):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=25) as client:
                async with client.stream(method, url, headers=headers, params=params) as response:
                    # Never follow a redirect carrying the calendar credential.
                    if 300 <= response.status_code < 400:
                        raise ValueError('Kalenderumleitung wurde abgelehnt')
                    yield response


class CalendarTokenClient:
    """Only contact the selected provider's fixed token and own-profile endpoints."""

    def __init__(self, provider, *, tenant='common'):
        if provider == 'google':
            self.endpoint = 'https://oauth2.googleapis.com/token'
            self.identity_endpoint = 'https://www.googleapis.com/oauth2/v2/userinfo'
        elif (
            provider == 'microsoft'
            and isinstance(tenant, str)
            and re.fullmatch(r'[A-Za-z0-9.-]{1,200}', tenant)
            and '..' not in tenant
        ):
            self.endpoint = f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'
            self.identity_endpoint = 'https://graph.microsoft.com/v1.0/me?$select=id,mail,userPrincipalName,displayName'
        else:
            raise ValueError('Ungültiger Kalenderanbieter oder Mandant')

    async def post(self, url, *, data):
        _origin_path(url)
        if str(url) != self.endpoint:
            raise ValueError('Token darf nur an den gewählten Anmeldedienst gehen')
        return await self._request('POST', self.endpoint, data=data)

    async def identity(self, token):
        return await self._request('GET', self.identity_endpoint, headers={'Authorization': f'Bearer {token}'})

    async def _request(self, method, url, **kwargs):
        with network_access(url, public_only=True):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=25) as client:
                async with client.stream(method, url, **kwargs) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError('Tokenumleitung wurde abgelehnt')
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 1024 * 1024:
                            raise ValueError('Tokenantwort ist zu groß')
                    headers = {
                        key: value
                        for key, value in response.headers.items()
                        if key.lower() not in {'content-encoding', 'content-length', 'transfer-encoding'}
                    }
                    return httpx.Response(
                        response.status_code, headers=headers, content=bytes(body), request=response.request
                    )
