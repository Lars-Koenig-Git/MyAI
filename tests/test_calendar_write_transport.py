import asyncio
import json
from contextlib import contextmanager

import httpx
import pytest

import test_assistant_credentials  # synthetic app environment
from myai import calendar_write_transport as transport


APPROVAL = 'd35f72b4-82a1-4750-9a23-0152a5538751'
TIMED = {
    'title': 'Termin',
    'start': {'dateTime': '2026-11-23T10:00:00Z', 'timeZone': 'UTC'},
    'end': {'dateTime': '2026-11-23T11:00:00Z', 'timeZone': 'UTC'},
    'description': 'Text',
    'location': 'Ort',
}
ALL_DAY = {'title': 'Tag', 'start': {'date': '2026-11-23'}, 'end': {'date': '2026-11-24'}}


@pytest.fixture
def mock_network(monkeypatch):
    requests, active = [], []
    original = httpx.AsyncClient

    @contextmanager
    def scope(url, **kwargs):
        assert kwargs == {'public_only': True}
        active.append(url)
        try:
            yield
        finally:
            active.pop()

    def handler(request):
        assert active == [str(request.url.copy_with(query=None))]
        requests.append(request)
        return httpx.Response(200, json={'id': 'event', '@odata.etag': 'W/"version"', 'attendees': []})

    monkeypatch.setattr(transport, 'network_access', scope)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    return requests


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_operations_are_scoped_and_bodies_are_narrow(mock_network, provider):
    client = transport.CalendarWriteClient(provider)

    async def run():
        response = await client.get('synthetic-token', 'cal/opaque=', 'event/opaque=')
        assert response.json()['attendees'] == []
        await client.create('synthetic-token', 'cal/opaque=', APPROVAL, TIMED)
        await client.update('synthetic-token', 'cal/opaque=', 'event/opaque=', 'W/"version"', ALL_DAY)
        await client.delete('synthetic-token', 'cal/opaque=', 'event/opaque=', 'W/"version"')

    asyncio.run(run())
    assert [r.method for r in mock_network] == ['GET', 'POST', 'PATCH', 'DELETE']
    assert all('cal%2Fopaque%3D/events' in str(r.url) for r in mock_network)
    assert all(r.headers['authorization'] == 'Bearer synthetic-token' for r in mock_network)
    assert all(r.headers['if-match'] == 'W/"version"' for r in mock_network[2:])
    create, update = [json.loads(r.content) for r in mock_network[1:3]]
    if provider == 'google':
        assert all(r.url.params['sendUpdates'] == 'none' for r in mock_network[1:])
        assert create['id'] == 'd35f72b482a147509a230152a5538751'
        assert create['summary'] == 'Termin'
        assert update['start'] == {'date': '2026-11-23'}
    else:
        assert create['isOnlineMeeting'] is False and create['responseRequested'] is False
        assert create['transactionId'] == APPROVAL
        assert create['start'] == {'dateTime': '2026-11-23T10:00:00', 'timeZone': 'UTC'}
        assert update['isAllDay'] is True
        assert update['end'] == {'dateTime': '2026-11-24T00:00:00', 'timeZone': 'UTC'}


def test_invalid_targets_versions_and_remote_features_never_send(mock_network):
    client = transport.CalendarWriteClient('google')

    async def attempt():
        for calendar in ('primary', '../other', '%2e%2e', '', 'x\\y'):
            with pytest.raises(ValueError):
                await client.get('synthetic', calendar, 'event')
        for version in ('*', '', '"ok"\r\nother: bad', None):
            with pytest.raises(ValueError):
                await client.delete('synthetic', 'calendar', 'event', version)
        for event in (
            {**TIMED, 'attendees': []},
            {**TIMED, 'recurrence': []},
            {**TIMED, 'end': TIMED['start']},
            {**TIMED, 'start': {'date': '2026-02-30'}},
            {**TIMED, 'start': {'dateTime': '2026-11-23T10:00:00+01:00', 'timeZone': 'UTC'}},
        ):
            with pytest.raises(ValueError):
                await client.create('synthetic', 'calendar', APPROVAL, event)
        with pytest.raises(ValueError):
            await client.create('synthetic', 'calendar', 'not-uuid', TIMED)

    asyncio.run(attempt())
    assert mock_network == []


def test_redirect_and_oversize_rejected_without_retry(monkeypatch):
    original = httpx.AsyncClient
    requests = []

    @contextmanager
    def scope(*args, **kwargs):
        yield

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(302, headers={'location': 'https://evil.invalid/'})
        return httpx.Response(200, content=b'x' * (1024 * 1024 + 1))

    monkeypatch.setattr(transport, 'network_access', scope)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    client = transport.CalendarWriteClient('microsoft')
    with pytest.raises(ValueError, match='umleitung'):
        asyncio.run(client.create('synthetic', 'calendar', APPROVAL, TIMED))
    with pytest.raises(ValueError, match='zu groß'):
        asyncio.run(client.get('synthetic', 'calendar', 'event'))
    assert len(requests) == 2
