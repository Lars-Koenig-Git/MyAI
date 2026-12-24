import asyncio
import gzip
import json
from contextlib import contextmanager

import httpx
import pytest

import test_assistant_credentials  # synthetic app environment
from myai import calendar_transport


def test_calendar_read_capability_rejects_write_cross_service_and_traversal(monkeypatch):
    touched = []

    @contextmanager
    def forbidden(*args, **kwargs):
        touched.append(args)
        raise AssertionError('Transport must not start')
        yield

    monkeypatch.setattr(calendar_transport, 'network_access', forbidden)
    google = calendar_transport.CalendarReadClient('google')
    microsoft = calendar_transport.CalendarReadClient('microsoft')

    async def attempt(client, method, url):
        async with client.stream(method, url):
            raise AssertionError('Unexpected calendar response')

    cases = [
        (google, 'POST', 'https://www.googleapis.com/calendar/v3/users/me/calendarList'),
        (google, 'GET', 'https://www.googleapis.com/drive/v3/files'),
        (google, 'GET', 'https://evil.example/calendar/v3/users/me/calendarList'),
        (google, 'GET', 'https://www.googleapis.com/calendar/v3/calendars/%2e%2e/events'),
        (google, 'GET', 'https://www.googleapis.com/calendar/v3/calendars/a%252fb/events'),
        (google, 'GET', 'https://user:secret@www.googleapis.com/calendar/v3/users/me/calendarList'),
        (google, 'GET', 'https://www.googleapis.com:8443/calendar/v3/users/me/calendarList'),
        (microsoft, 'GET', 'https://graph.microsoft.com/v1.0/me/messages'),
        (microsoft, 'GET', 'https://graph.microsoft.com/v1.0/users/someone/calendars'),
        (microsoft, 'GET', 'http://graph.microsoft.com/v1.0/me/calendars'),
    ]
    for client, method, url in cases:
        with pytest.raises(ValueError):
            asyncio.run(attempt(client, method, url))
    assert touched == []


def test_read_scope_expires_and_credentials_stay_on_exact_calendar_url(monkeypatch):
    active, exchanges = [], []

    @contextmanager
    def scope(url, **kwargs):
        active.append(url)
        try:
            yield
        finally:
            active.pop()

    original = httpx.AsyncClient

    def handler(request):
        assert active == [str(request.url.copy_with(query=None))]
        assert request.headers['authorization'] == 'Bearer synthetic-calendar-token'
        exchanges.append(str(request.url))
        return httpx.Response(200, json={'items': []})

    monkeypatch.setattr(calendar_transport, 'network_access', scope)
    monkeypatch.setattr(
        httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )

    async def run():
        client = calendar_transport.CalendarReadClient('google')
        url = 'https://www.googleapis.com/calendar/v3/calendars/test%40example.invalid/events'
        async with client.stream(
            'GET', url, headers={'Authorization': 'Bearer synthetic-calendar-token'}, params={'maxResults': 2}
        ) as response:
            assert b''.join([part async for part in response.aiter_bytes()]) == b'{"items":[]}'
        assert active == []

    asyncio.run(run())
    assert len(exchanges) == 1


def test_calendar_redirect_is_never_followed(monkeypatch):
    original = httpx.AsyncClient
    calls = []

    @contextmanager
    def scope(*args, **kwargs):
        yield

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={'location': 'https://evil.example/steal'})

    monkeypatch.setattr(calendar_transport, 'network_access', scope)
    monkeypatch.setattr(
        httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )

    async def run():
        async with calendar_transport.CalendarReadClient('microsoft').stream(
            'GET', 'https://graph.microsoft.com/v1.0/me/calendars'
        ):
            raise AssertionError('Unexpected response')

    with pytest.raises(ValueError):
        asyncio.run(run())
    assert len(calls) == 1


def test_token_client_is_provider_and_endpoint_bound(monkeypatch):
    calls = []

    @contextmanager
    def scope(url, **kwargs):
        calls.append(url)
        yield

    original = httpx.AsyncClient

    def handler(request):
        assert b'synthetic-refresh' in request.content
        return httpx.Response(200, json={'access_token': 'synthetic-access'})

    monkeypatch.setattr(calendar_transport, 'network_access', scope)
    monkeypatch.setattr(
        httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )
    token_client = calendar_transport.CalendarTokenClient('google')
    for url in (
        'https://www.googleapis.com/token',
        'https://oauth2.googleapis.com/token?other=1',
        'https://evil.example/token',
    ):
        with pytest.raises(ValueError):
            asyncio.run(token_client.post(url, data={'refresh_token': 'synthetic-refresh'}))
    assert calls == []
    response = asyncio.run(
        token_client.post('https://oauth2.googleapis.com/token', data={'refresh_token': 'synthetic-refresh'})
    )
    assert response.json() == {'access_token': 'synthetic-access'}
    assert calls == ['https://oauth2.googleapis.com/token']
    for tenant in ('../common', 'evil/tenant', 'common?x=1'):
        with pytest.raises(ValueError):
            calendar_transport.CalendarTokenClient('microsoft', tenant=tenant)


def test_provider_opaque_id_slashes_are_escaped_but_traversal_is_rejected():
    client = calendar_transport.CalendarReadClient('microsoft')
    client._validate('GET', 'https://graph.microsoft.com/v1.0/me/calendars/opaque%2Fcalendar%3D/calendarView')
    with pytest.raises(ValueError):
        client._validate('GET', 'https://graph.microsoft.com/v1.0/me/calendars/..%2Fmessages/calendarView')


def test_compressed_token_response_is_decoded_once(monkeypatch):
    original = httpx.AsyncClient

    @contextmanager
    def scope(*args, **kwargs):
        yield

    def handler(request):
        compressed = gzip.compress(json.dumps({'access_token': 'synthetic-access'}).encode())
        return httpx.Response(
            200, headers={'content-encoding': 'gzip', 'content-length': str(len(compressed))}, content=compressed
        )

    monkeypatch.setattr(calendar_transport, 'network_access', scope)
    monkeypatch.setattr(
        httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )
    response = asyncio.run(
        calendar_transport.CalendarTokenClient('google').post(
            'https://oauth2.googleapis.com/token', data={'refresh_token': 'synthetic-refresh'}
        )
    )
    assert response.json() == {'access_token': 'synthetic-access'}
    assert 'content-encoding' not in response.headers
