"""Exercise provider calendar sync through its scoped read-only transport."""

import asyncio
from contextlib import contextmanager
import time
from urllib.parse import urlsplit

import httpx
import pytest

from test_calendar_import_scope import event, read_rows, setup_calendar

# Register the exact database fixture required by the reused isolated fixture.
from test_assistant_credentials import database
import myai.calendar_connectors as connectors
from myai import calendar_transport
from myai.base.database import CalendarAccount, CalendarCal, CalendarEvent
import myai.assistant as assistant


def sync_through_read_client(monkeypatch, provider, handler):
    """Use real sync logic and CalendarReadClient, with only transport mocked."""
    db = assistant.SessionLocal()
    account = db.query(CalendarAccount).filter_by(id="acct").one()
    account.provider = provider
    account.oauth_access_token = "synthetic-access-token"
    account.oauth_token_expiry = str(int(time.time()) + 3600)
    db.commit()
    db.close()

    active_scopes, exchanges = [], []

    @contextmanager
    def scoped_network(url, *, public_only=False):
        assert public_only is True
        active_scopes.append((url, public_only))
        try:
            yield
        finally:
            active_scopes.pop()

    def checked_handler(request):
        assert active_scopes, "HTTP exchange escaped CalendarReadClient's network scope"
        scoped_url, public_only = active_scopes[-1]
        assert public_only is True
        scoped, actual = urlsplit(scoped_url), request.url
        assert (scoped.scheme, scoped.hostname, scoped.path) == (actual.scheme, actual.host, actual.path)
        assert request.headers.get("authorization") == "Bearer synthetic-access-token"
        exchanges.append(request)
        return handler(request)

    original_client = httpx.AsyncClient
    monkeypatch.setattr(calendar_transport, "network_access", scoped_network)
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(checked_handler), **kwargs),
    )

    async def run():
        return await connectors.sync_account(
            "alice", "acct", request_client=calendar_transport.CalendarReadClient(provider)
        )

    return asyncio.run(run()), exchanges


def provider_handler(provider, event_title="Synthetic meeting"):
    day_event = event(title=event_title)

    def handle(request):
        if provider == "google":
            if request.url.path.endswith("/calendarList"):
                return httpx.Response(
                    200, json={"items": [{"id": "cal-1", "summary": "Personal", "accessRole": "owner"}]}
                )
            return httpx.Response(200, json={"items": [day_event]})

        if request.url.path == "/v1.0/me/calendars":
            return httpx.Response(200, json={"value": [{"id": "cal-1", "name": "Work", "canEdit": True}]})
        day = day_event["start"]["dateTime"][:10]
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "id": day_event["id"],
                        "subject": event_title,
                        "start": {"dateTime": day + "T10:00:00", "timeZone": "UTC"},
                        "end": {"dateTime": day + "T11:00:00", "timeZone": "UTC"},
                    }
                ]
            },
        )

    return handle


@pytest.mark.parametrize("provider", ["google", "microsoft"])
def test_sync_imports_canonical_events_through_scoped_reader(setup_calendar, monkeypatch, provider):
    result, exchanges = sync_through_read_client(monkeypatch, provider, provider_handler(provider))
    assert result["ok"] and result["imported"] == 1
    assert len(exchanges) == 2
    assert {request.method for request in exchanges} == {"GET"}
    rows = read_rows()
    assert len(rows) == 1
    assert rows[0][1:] == ("Synthetic meeting", provider, "event1")
    db = assistant.SessionLocal()
    try:
        calendar = db.query(CalendarCal).one()
        event_row = db.query(CalendarEvent).one()
        assert calendar.source == provider and calendar.owner == "alice"
        assert event_row.calendar_id == calendar.id
    finally:
        db.close()


def test_untrusted_graph_next_link_is_stopped_before_second_exchange(setup_calendar, monkeypatch):
    def malicious(request):
        return httpx.Response(
            200,
            json={
                "value": [],
                "@odata.nextLink": "https://attacker.example/v1.0/me/calendars?page=2",
            },
        )

    result, exchanges = sync_through_read_client(monkeypatch, "microsoft", malicious)
    assert not result["ok"]
    assert len(exchanges) == 1
    assert exchanges[0].url.host == "graph.microsoft.com"
    assert read_rows() == []


def test_malformed_later_google_page_keeps_previous_snapshot(setup_calendar, monkeypatch):
    initial, _ = sync_through_read_client(monkeypatch, "google", provider_handler("google", "Before"))
    assert initial["ok"]
    before = read_rows()

    def malformed_later_page(request):
        if request.url.path.endswith("/calendarList"):
            return httpx.Response(200, json={"items": [{"id": "cal-1", "summary": "Personal", "accessRole": "owner"}]})
        if request.url.params.get("pageToken") == "later":
            return httpx.Response(200, json={"items": [{"id": "broken", "start": {}, "end": {}}]})
        return httpx.Response(
            200,
            json={
                "items": [event(title="Must not partially apply")],
                "nextPageToken": "later",
            },
        )

    result, _ = sync_through_read_client(monkeypatch, "google", malformed_later_page)
    assert not result["ok"]
    assert read_rows() == before


def test_removed_account_during_scoped_read_cannot_be_recreated(setup_calendar, monkeypatch):
    def remove_during_read(request):
        if request.url.path.endswith("/calendarList"):
            return httpx.Response(200, json={"items": [{"id": "cal-1", "summary": "Personal", "accessRole": "owner"}]})
        db = assistant.SessionLocal()
        db.query(CalendarAccount).filter_by(id="acct", owner="alice").delete()
        db.commit()
        db.close()
        return httpx.Response(200, json={"items": [event()]})

    result, exchanges = sync_through_read_client(monkeypatch, "google", remove_during_read)
    assert not result["ok"]
    assert len(exchanges) == 2
    db = assistant.SessionLocal()
    try:
        assert db.query(CalendarAccount).filter_by(id="acct").count() == 0
        assert db.query(CalendarCal).count() == 0
        assert db.query(CalendarEvent).count() == 0
    finally:
        db.close()
