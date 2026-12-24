"""Adversarial read-only connector tests using synthetic HTTP and SQLite."""

import asyncio
import json
from urllib.parse import urlencode

import httpx
import pytest

from test_assistant_credentials import database
import myai.assistant as assistant
import myai.calendar_connectors as cc
from myai.base.database import CalendarEvent
from test_calendar_import_scope import setup_calendar, event, good_handler, run, read_rows


def test_graph_continuation_must_preserve_calendar_window():
    base = 'https://graph.microsoft.com/v1.0/me/calendars/c1/calendarView'
    params = {'startDateTime': '2026-01-01T00:00:00+00:00', 'endDateTime': '2027-01-01T00:00:00+00:00', '$top': '100'}
    calls = []

    async def execute():
        def handler(request):
            calls.append(str(request.url))
            if len(calls) == 1:
                next_params = {**params, 'endDateTime': '2026-02-01T00:00:00+00:00', '$skiptoken': 'x'}
                return httpx.Response(200, json={'value': [], '@odata.nextLink': base + '?' + urlencode(next_params)})
            return httpx.Response(200, json={'value': []})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(cc.CalendarImportError):
                await cc._get_all(client, base, {}, params)

    asyncio.run(execute())
    assert len(calls) == 1


def test_inflight_local_change_is_not_overwritten(setup_calendar):
    assert run(good_handler([event()]))['ok']
    changed = False

    def handler(req):
        nonlocal changed
        if req.url.path.endswith('/calendarList'):
            return httpx.Response(200, json={'items': [{'id': 'c1', 'summary': 'A', 'accessRole': 'owner'}]})
        if not changed:
            db = assistant.SessionLocal()
            row = db.query(CalendarEvent).filter_by(remote_id='event1').one()
            row.summary = 'Edit while fetch was running'
            db.commit()
            db.close()
            changed = True
        return httpx.Response(200, json={'items': [event(title='Old remote snapshot')]})

    result = run(handler)
    assert not result['ok']
    assert read_rows()[0][1] == 'Edit while fetch was running'


def test_paged_read_enforces_total_bytes_before_accumulating(monkeypatch):
    monkeypatch.setattr(cc, '_BODY_LIMIT', 200)
    monkeypatch.setattr(cc, '_ACCOUNT_DATA_LIMIT', 110)
    calls = []

    async def execute():
        class Chunked(httpx.AsyncByteStream):
            def __init__(self, data):
                self.data = data

            async def __aiter__(self):
                for i in range(0, len(self.data), 16):
                    yield self.data[i : i + 16]

        def handler(request):
            calls.append(request)
            body = json.dumps(
                {'items': [{'description': 'x' * 52}], **({'nextPageToken': 'next'} if len(calls) == 1 else {})}
            ).encode()
            return httpx.Response(200, stream=Chunked(body))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(cc.CalendarImportError):
                await cc._get_all(client, 'https://www.googleapis.com/calendar/v3/users/me/calendarList', {})

    asyncio.run(execute())
    assert len(calls) == 2
