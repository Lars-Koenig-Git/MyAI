"""Narrow calendar event transport. Authorization and target eligibility belong to caller.

Each invocation sends at most one request. An exception after sending is an
ambiguous outcome and must not trigger an automatic replay. Graph's event API
does not document If-Match enforcement; callers must not assume it is atomic.
"""

from datetime import date, datetime
import re
from typing import NotRequired, TypedDict
from urllib.parse import quote
from uuid import UUID

import httpx

from myai.app.network import network_access
from myai.calendar_transport import _origin_path


class CalendarTime(TypedDict, total=False):
    date: str
    dateTime: str
    timeZone: str


class CalendarEvent(TypedDict):
    title: str
    start: CalendarTime
    end: CalendarTime
    description: NotRequired[str]
    location: NotRequired[str]


def _segment(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 2048
        or value in {'.', '..'}
        or any(c in value for c in ('%', '\\'))
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
        or any(part in {'.', '..'} for part in value.split('/'))
    ):
        raise ValueError('Ungültige Kalenderkennung')
    return quote(value, safe='')


def _text(value, *, maximum=10000):
    if not isinstance(value, str) or len(value) > maximum or '\x00' in value:
        raise ValueError('Ungültiges Terminfeld')
    return value


def _event(event: CalendarEvent, provider: str) -> dict:
    if (
        not isinstance(event, dict)
        or not {'title', 'start', 'end'} <= event.keys()
        or set(event) - {'title', 'start', 'end', 'description', 'location'}
    ):
        raise ValueError('Nur einzelne persönliche Termine sind erlaubt')
    title = _text(event['title'], maximum=1024)
    if not title.strip():
        raise ValueError('Termintitel fehlt')
    times = []
    for key in ('start', 'end'):
        value = event[key]
        if not isinstance(value, dict):
            raise ValueError('Ungültige Terminzeit')
        try:
            if (
                set(value) == {'date'}
                and isinstance(value['date'], str)
                and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value['date'])
            ):
                parsed = date.fromisoformat(value['date'])
                times.append(('date', parsed, value['date']))
            elif (
                set(value) == {'dateTime', 'timeZone'}
                and value['timeZone'] == 'UTC'
                and isinstance(value['dateTime'], str)
                and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z', value['dateTime'])
            ):
                parsed = datetime.fromisoformat(value['dateTime'][:-1])
                times.append(('dateTime', parsed, value['dateTime']))
            else:
                raise ValueError('Nur Datum oder UTC-Zeit ist erlaubt')
        except (ValueError, TypeError) as exc:
            raise ValueError('Ungültige Terminzeit') from exc
    if times[0][0] != times[1][0] or times[0][1] >= times[1][1]:
        raise ValueError('Terminende muss nach dem Beginn liegen')
    if provider == 'google':
        payload = {'summary': title, 'start': dict(event['start']), 'end': dict(event['end'])}
        for key in ('description', 'location'):
            if key in event:
                payload[key] = _text(event[key])
    else:
        all_day = times[0][0] == 'date'

        def graph_time(item):
            return {'dateTime': item[2] + 'T00:00:00' if all_day else item[2][:-1], 'timeZone': 'UTC'}

        payload = {'subject': title, 'start': graph_time(times[0]), 'end': graph_time(times[1]), 'isAllDay': all_day}
        if 'description' in event:
            payload['body'] = {'contentType': 'text', 'content': _text(event['description'])}
        if 'location' in event:
            payload['location'] = {'displayName': _text(event['location'])}
    return payload


class CalendarWriteClient:
    """One explicit calendar, one request per method, bounded streamed responses.

    GET returns the full provider resource without a field projection. The caller
    must reject invitations, recurrences, and unsupported remote event features
    before mutation, and bind the observed etag and target to the user's approval.
    """

    def __init__(self, provider: str):
        if provider not in {'google', 'microsoft'}:
            raise ValueError('Unbekannter Kalenderanbieter')
        self.provider = provider

    def _url(self, calendar_id: str, event_id: str | None = None) -> str:
        if calendar_id == 'primary':
            raise ValueError('Explizite Kalenderkennung erforderlich')
        calendar = _segment(calendar_id)
        root = (
            'https://www.googleapis.com/calendar/v3/calendars/'
            if self.provider == 'google'
            else 'https://graph.microsoft.com/v1.0/me/calendars/'
        )
        url = root + calendar + '/events'
        if event_id is not None:
            url += '/' + _segment(event_id)
        host, path = _origin_path(url)
        expected = 'www.googleapis.com' if self.provider == 'google' else 'graph.microsoft.com'
        pattern = (
            r'/calendar/v3/calendars/[^/]+/events(?:/[^/]+)?'
            if self.provider == 'google'
            else r'/v1\.0/me/calendars/[^/]+/events(?:/[^/]+)?'
        )
        if host != expected or not re.fullmatch(pattern, path):
            raise ValueError('Ungültiges Kalenderziel')
        return url

    async def get(self, token: str, calendar_id: str, event_id: str) -> httpx.Response:
        return await self._request('GET', self._url(calendar_id, event_id), token)

    async def create(self, token: str, calendar_id: str, approval_id: str, event: CalendarEvent) -> httpx.Response:
        try:
            identifier = UUID(str(approval_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError('Ungültige Freigabekennung') from exc
        payload = _event(event, self.provider)
        if self.provider == 'google':
            payload['id'] = identifier.hex
        else:
            payload['transactionId'] = str(identifier)
            payload['isOnlineMeeting'] = False
            payload['responseRequested'] = False
        return await self._request('POST', self._url(calendar_id), token, payload=payload)

    async def update(
        self, token: str, calendar_id: str, event_id: str, etag: str, event: CalendarEvent
    ) -> httpx.Response:
        return await self._request(
            'PATCH', self._url(calendar_id, event_id), token, etag=etag, payload=_event(event, self.provider)
        )

    async def delete(self, token: str, calendar_id: str, event_id: str, etag: str) -> httpx.Response:
        return await self._request('DELETE', self._url(calendar_id, event_id), token, etag=etag)

    async def _request(self, method: str, url: str, token: str, *, etag=None, payload=None) -> httpx.Response:
        if (
            not isinstance(token, str)
            or not token
            or len(token) > 16384
            or any(ord(c) <= 32 or ord(c) >= 127 for c in token)
        ):
            raise ValueError('Ungültiges Kalendertoken')
        headers = {'Authorization': f'Bearer {token}'}
        if method in {'PATCH', 'DELETE'}:
            if not isinstance(etag, str) or not re.fullmatch(r'(?:W/)?"[\x21\x23-\x7e]{1,1024}"', etag):
                raise ValueError('Gültige konkrete Terminversion erforderlich')
            headers['If-Match'] = etag
        kwargs = {'headers': headers}
        if payload is not None:
            kwargs['json'] = payload
        if self.provider == 'google' and method != 'GET':
            kwargs['params'] = {'sendUpdates': 'none'}
        with network_access(url, public_only=True):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=25) as client:
                async with client.stream(method, url, **kwargs) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError('Kalenderumleitung wurde abgelehnt')
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 1024 * 1024:
                            raise ValueError('Kalenderantwort ist zu groß')
                    response_headers = {
                        k: v
                        for k, v in response.headers.items()
                        if k.lower() not in {'content-encoding', 'content-length', 'transfer-encoding'}
                    }
                    return httpx.Response(
                        response.status_code, headers=response_headers, content=bytes(body), request=response.request
                    )
