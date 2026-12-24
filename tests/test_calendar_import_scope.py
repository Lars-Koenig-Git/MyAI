import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from test_assistant_credentials import database
import myai.assistant as assistant
import myai.calendar_connectors as cc
from myai.base.database import CalendarAccount, CalendarCal, CalendarEvent, PendingExternalAction


@pytest.fixture
def setup_calendar(database, monkeypatch):
    for table in (
        CalendarAccount.__table__,
        CalendarCal.__table__,
        CalendarEvent.__table__,
        PendingExternalAction.__table__,
    ):
        table.create(database, checkfirst=True)
    monkeypatch.setattr(cc, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(
        CalendarAccount(
            id='acct',
            owner='alice',
            provider='google',
            label='synthetic',
            enabled=True,
            oauth_access_token='dummy-access',
            oauth_refresh_token='dummy-refresh',
            oauth_token_expiry=str(int(time.time()) + 3600),
        )
    )
    db.commit()
    db.close()
    return database


def event(eid='event1', *, title='Synthetic', start=None):
    day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    return {
        'id': eid,
        'summary': title,
        'start': {'dateTime': start or day + 'T10:00:00+01:00'},
        'end': {'dateTime': day + 'T11:00:00+01:00'},
    }


def run(handler, *, owner='alice'):
    async def execute():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            return await cc.sync_account(owner, 'acct', request_client=client, token_client=client)

    return asyncio.run(execute())


def good_handler(events):
    def handler(req):
        if req.url.path.endswith('/calendarList'):
            return httpx.Response(200, json={'items': [{'id': 'c1', 'summary': 'A', 'accessRole': 'owner'}]})
        return httpx.Response(200, json={'items': events})

    return handler


def read_rows():
    db = assistant.SessionLocal()
    try:
        return [(r.uid, r.summary, r.origin, r.remote_id) for r in db.query(CalendarEvent).order_by(CalendarEvent.uid)]
    finally:
        db.close()


def test_success_keeps_unsynced_local_events_and_owner_isolation(setup_calendar):
    assert run(good_handler([event()]))['imported'] == 1
    db = assistant.SessionLocal()
    cal = db.query(CalendarCal).one()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(
        CalendarEvent(
            uid='local-pending',
            calendar_id=cal.id,
            summary='local pending',
            dtstart=now,
            dtend=now + timedelta(hours=1),
            origin=None,
        )
    )
    db.commit()
    db.close()
    assert run(good_handler([event(title='Changed')]))['updated'] == 1
    assert {r[1] for r in read_rows()} == {'Changed', 'local pending'}
    assert not run(good_handler([]), owner='bob')['ok']
    assert {r[1] for r in read_rows()} == {'Changed', 'local pending'}


def test_invalid_event_or_later_calendar_failure_is_atomic(setup_calendar):
    assert run(good_handler([event()]))['ok']
    before = read_rows()

    def handler(req):
        if req.url.path.endswith('/calendarList'):
            return httpx.Response(200, json={'items': [{'id': 'c1'}, {'id': 'c2'}]})
        if '/c1/' in req.url.path:
            return httpx.Response(200, json={'items': [event(title='Must not commit')]})
        return httpx.Response(200, json={'items': [{'id': 'broken', 'start': {}, 'end': {}}]})

    assert not run(handler)['ok']
    assert read_rows() == before


def test_remote_disappearance_and_cancelled_tombstone(setup_calendar):
    assert run(good_handler([event(), event('event2')]))['imported'] == 2
    result = run(good_handler([{'id': 'event1', 'status': 'cancelled'}]))
    assert result['ok'] and result['deleted'] == 2 and read_rows() == []


def test_microsoft_nextlink_cannot_send_bearer_to_other_host_or_path():
    called = []

    async def execute(next_link):
        async def handler(req):
            called.append(str(req.url))
            return httpx.Response(200, json={'value': [], '@odata.nextLink': next_link})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(cc.CalendarImportError):
                await cc._get_all(
                    client, 'https://graph.microsoft.com/v1.0/me/calendars', {'Authorization': 'Bearer synthetic'}
                )

    for target in ('https://attacker.example/v1.0/me/calendars', 'https://graph.microsoft.com/v1.0/me/messages'):
        asyncio.run(execute(target))
    assert len(called) == 2 and all('attacker' not in x for x in called)


def test_bounded_repeated_pages_and_body(monkeypatch):
    monkeypatch.setattr(cc, '_BODY_LIMIT', 128)

    async def execute():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b'x' * 129))
        ) as client:
            with pytest.raises(cc.CalendarImportError):
                await cc._get_all(client, 'https://www.googleapis.com/calendar/v3/users/me/calendarList', {})

    asyncio.run(execute())


def test_removed_account_during_network_cannot_reappear(setup_calendar):
    def handler(req):
        if req.url.path.endswith('/calendarList'):
            db = assistant.SessionLocal()
            db.query(CalendarAccount).filter_by(id='acct').delete()
            db.commit()
            db.close()
            return httpx.Response(200, json={'items': [{'id': 'c1'}]})
        return httpx.Response(200, json={'items': [event()]})

    assert not run(handler)['ok']
    db = assistant.SessionLocal()
    try:
        assert db.query(CalendarCal).count() == 0 and db.query(CalendarEvent).count() == 0
    finally:
        db.close()


def test_strict_timed_zones_and_microsoft_all_day():
    good = event()
    assert cc._normalize_google_event(good)['is_utc']
    for start in ('2026-10-25T02:30:00', '2026-03-29T02:30:00'):
        with pytest.raises(ValueError):
            cc._parse_remote_datetime(start, 'Europe/Berlin')
    with pytest.raises(Exception):
        cc._parse_remote_datetime('2026-11-01T09:00:00', 'Not/AZone')
    all_day = {
        'id': 'd',
        'isAllDay': True,
        'start': {'dateTime': '2026-11-01T00:00:00', 'timeZone': 'Europe/Berlin'},
        'end': {'dateTime': '2026-11-02T00:00:00', 'timeZone': 'Europe/Berlin'},
    }
    result = cc._normalize_microsoft_event(all_day)
    assert result['dtstart'] == datetime(2026, 11, 1) and result['dtend'] == datetime(2026, 11, 2)
    assert not result['is_utc']


def test_refresh_uses_injected_token_client(setup_calendar, monkeypatch):
    db = assistant.SessionLocal()
    db.query(CalendarAccount).filter_by(id='acct').one().oauth_token_expiry = '0'
    db.commit()
    db.close()
    seen = []

    def handler(req):
        seen.append((req.method, req.url.host))
        if req.url.host == 'oauth2.googleapis.com':
            return httpx.Response(200, json={'access_token': 'refreshed', 'expires_in': 3600})
        if req.url.path.endswith('/calendarList'):
            return httpx.Response(200, json={'items': []})
        raise AssertionError('Unexpected request')

    assert run(handler)['ok']
    assert ('POST', 'oauth2.googleapis.com') in seen and ('GET', 'www.googleapis.com') in seen


def test_injected_transport_never_falls_back_to_unscoped_refresh(setup_calendar, monkeypatch):
    db = assistant.SessionLocal()
    db.query(CalendarAccount).filter_by(id='acct').one().oauth_token_expiry = '0'
    db.commit()
    db.close()

    async def run_without_token_client():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: pytest.fail('unexpected network'))
        ) as client:
            monkeypatch.setattr(cc.httpx, 'AsyncClient', lambda *a, **kw: pytest.fail('unscoped client constructed'))
            return await cc.sync_account('alice', 'acct', request_client=client)

    assert not asyncio.run(run_without_token_client())['ok']


def test_microsoft_pages_and_calendar_view_import(setup_calendar):
    db = assistant.SessionLocal()
    db.query(CalendarAccount).filter_by(id='acct').one().provider = 'microsoft'
    db.commit()
    db.close()
    day = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.path == '/v1.0/me/calendars' and '$skiptoken' not in req.url.params:
            return httpx.Response(
                200,
                json={
                    'value': [{'id': 'c1', 'name': 'Work', 'canEdit': True}],
                    '@odata.nextLink': 'https://graph.microsoft.com/v1.0/me/calendars?%24skiptoken=2',
                },
            )
        if req.url.path == '/v1.0/me/calendars':
            return httpx.Response(200, json={'value': []})
        return httpx.Response(
            200,
            json={
                'value': [
                    {
                        'id': 'event',
                        'subject': 'Graph event',
                        'start': {'dateTime': day + 'T10:00:00', 'timeZone': 'UTC'},
                        'end': {'dateTime': day + 'T11:00:00', 'timeZone': 'UTC'},
                    }
                ]
            },
        )

    result = run(handler)
    assert result['ok'] and result['imported'] == 1
    assert read_rows()[0][1] == 'Graph event'
    assert len(seen) == 3 and '%24skiptoken=2' in seen[1] or '$skiptoken=2' in seen[1]


@pytest.mark.parametrize(
    'provider,key,bad',
    [
        ('google', 'nextPageToken', 0),
        ('google', 'nextPageToken', False),
        ('google', 'nextPageToken', ''),
        ('microsoft', '@odata.nextLink', 0),
        ('microsoft', '@odata.nextLink', False),
        ('microsoft', '@odata.nextLink', ''),
    ],
)
def test_invalid_pagination_fields_rejected(provider, key, bad):
    url = (
        'https://www.googleapis.com/calendar/v3/users/me/calendarList'
        if provider == 'google'
        else 'https://graph.microsoft.com/v1.0/me/calendars'
    )

    async def run_page():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={('items' if provider == 'google' else 'value'): [], key: bad})
            )
        ) as client:
            with pytest.raises(cc.CalendarImportError):
                await cc._get_all(client, url, {})

    asyncio.run(run_page())


@pytest.mark.parametrize(
    'response',
    [
        {'access_token': None, 'expires_in': 3600},
        {'access_token': '', 'expires_in': 3600},
        {'access_token': 'x' * 16385, 'expires_in': 3600},
        {'access_token': 'new', 'expires_in': False},
        {'access_token': 'new', 'expires_in': 0},
        {'access_token': 'new', 'expires_in': 31536001},
        {'access_token': 'new', 'expires_in': 3600, 'refresh_token': ''},
        {'access_token': 'new', 'expires_in': 3600, 'refresh_token': 42},
    ],
)
def test_bad_refresh_payload_keeps_prior_credentials(setup_calendar, response):
    db = assistant.SessionLocal()
    db.query(CalendarAccount).filter_by(id='acct').one().oauth_token_expiry = '0'
    db.commit()
    db.close()

    async def execute():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response))
        ) as client:
            return await cc._access_token('acct', 'alice', token_client=client, allow_legacy_refresh=False)

    assert asyncio.run(execute()) is None
    db = assistant.SessionLocal()
    try:
        account = db.query(CalendarAccount).filter_by(id='acct').one()
        assert (account.oauth_access_token, account.oauth_refresh_token, account.oauth_token_expiry) == (
            'dummy-access',
            'dummy-refresh',
            '0',
        )
    finally:
        db.close()


def test_graph_calendarview_valid_continuation_preserves_scope():
    from urllib.parse import urlencode

    base = 'https://graph.microsoft.com/v1.0/me/calendars/c/calendarView'
    params = {'startDateTime': '2026-01-01T00:00:00+00:00', 'endDateTime': '2027-01-01T00:00:00+00:00', '$top': 999}
    called = []

    def handler(request):
        called.append(str(request.url))
        if len(called) == 1:
            return httpx.Response(
                200, json={'value': [], '@odata.nextLink': base + '?' + urlencode({**params, '$skiptoken': 'abc'})}
            )
        return httpx.Response(200, json={'value': [{'id': 'next'}]})

    async def execute():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await cc._get_all(client, base, {}, params)

    assert asyncio.run(execute()) == [{'id': 'next'}]
    assert len(called) == 2
