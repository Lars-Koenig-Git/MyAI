import asyncio
from base64 import b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import httpx
from urllib.parse import urlsplit
import pytest
from sqlalchemy import text

from test_assistant_credentials import database
from test_calendar_import_scope import setup_calendar
from test_calendar_oauth import oauth
from myai.base.database import CalendarCal, CalendarEvent
from myai import caldav_read, calendar_refresh


BASE = "/api/myai/calendar/connectors"
ALICE = {"Cookie": "odysseus_session=alice-session"}
BOB = {"Cookie": "odysseus_session=bob-session"}
SETTINGS = {"url": "https://dav.example.test", "username": "synthetic-user", "password": "synthetic-app-password"}
XML = '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'


def properties(href, values):
    return (
        f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{values}</d:prop>"
        "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
    )


def multistatus(*responses):
    return httpx.Response(207, text=XML + "".join(responses) + "</d:multistatus>")


@pytest.fixture
def provider(oauth, monkeypatch):
    calls, permitted = [], []
    state = {"report": "normal", "redirect": "/dav/"}
    async_client = httpx.AsyncClient
    credential = b64encode(f'{SETTINGS["username"]}:{SETTINGS["password"]}'.encode()).decode()

    @contextmanager
    def scope(url, *, public_only):
        assert public_only and url.startswith("https://dav.example.test/")
        permitted.append(url)
        try:
            yield
        finally:
            permitted.pop()

    def respond(request):
        url = request.url.path
        calls.append((request.method, url))
        assert [str(request.url)] == permitted
        assert request.headers["authorization"] == f"Basic {credential}"
        if url == "/.well-known/caldav":
            return httpx.Response(308, headers={"location": state["redirect"]})
        if url == "/dav/":
            return multistatus(
                properties(url, "<d:current-user-principal><d:href>/principal/</d:href></d:current-user-principal>")
            )
        if url == "/principal/":
            return multistatus(properties(url, "<c:calendar-home-set><d:href>/home/</d:href></c:calendar-home-set>"))
        if url == "/home/":
            assert request.headers["depth"] == "1"
            kind = "<d:resourcetype><c:calendar/></d:resourcetype>"
            return multistatus(
                properties("/home/private/", kind + "<d:displayname>Privat</d:displayname>"),
                properties("/home/work/", kind + "<d:displayname>Arbeit</d:displayname>"),
            )
        if request.method == "PROPFIND" or b"sync-collection" in request.content:
            return httpx.Response(405)  # this server cannot say what changed: every sync reads the window
        assert request.method == "REPORT" and url == "/home/private/"
        assert b"<c:expand " in request.content and b"<c:time-range " in request.content
        if state["report"] == "delete":
            return multistatus()
        if state["report"] == "failed":
            return httpx.Response(207, text="<!DOCTYPE bad><bad/>")
        start = datetime.now(timezone.utc) + timedelta(days=3)
        dates = [(start + timedelta(days=index)).strftime("%Y%m%dT090000Z") for index in range(2)]
        calendar = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MyAI//Test//EN"]
        for date in dates:
            calendar.extend(
                [
                    "BEGIN:VEVENT",
                    "UID:synthetic-series",
                    f"DTSTART:{date}",
                    f"RECURRENCE-ID:{date}",
                    "DURATION:PT1H",
                    "SUMMARY:Testtermin",
                    "END:VEVENT",
                ]
            )
        calendar.extend(["END:VCALENDAR", ""])
        ics = "\r\n".join(calendar)
        return multistatus(properties("/home/private/event.ics", f"<c:calendar-data>{ics}</c:calendar-data>"))

    monkeypatch.setattr(caldav_read, "network_access", scope)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(respond), **kwargs)
    )
    return calls, state


@pytest.mark.parametrize("runtime", ["desktop", "android"])
def test_caldav_reads_only_selected_calendar_and_removes_local_projection(
    oauth, setup_calendar, provider, runtime, monkeypatch
):
    monkeypatch.setenv("MYAI_RUNTIME", runtime)
    calls, state = provider
    assert oauth.post(BASE + "/caldav", json=SETTINGS).status_code == 401
    added = oauth.post(BASE + "/caldav", json=SETTINGS, headers=ALICE)
    assert added.is_success, added.text
    account_id = added.json()["account_id"]
    connector = f"{BASE}/{account_id}"
    with setup_calendar.connect() as connection:
        stored = connection.execute(
            text("SELECT oauth_access_token FROM calendar_accounts WHERE id=:id"), {"id": account_id}
        ).scalar_one()
    assert SETTINGS["password"] not in stored and SETTINGS["url"] not in stored
    assert oauth.get(connector + "/selection", headers=BOB).status_code == 404
    accounts = oauth.get(BASE, headers=ALICE)
    assert accounts.json()["platform"] == runtime
    assert accounts.json()["readiness"]["caldav"]["configured"]
    if runtime == "android":
        assert not accounts.json()["readiness"]["google"]["configured"]
        assert not accounts.json()["readiness"]["microsoft"]["configured"]
    assert SETTINGS["password"] not in accounts.text
    selection = oauth.get(connector + "/selection", headers=ALICE).json()["calendars"]
    assert {item["name"] for item in selection} == {"Privat", "Arbeit"}
    assert not any(item["selected"] for item in selection)
    assert not any(method == "REPORT" for method, _ in calls)

    selected = next(item["id"] for item in selection if item["name"] == "Privat")
    response = oauth.put(connector + "/selection", headers=ALICE, json={"calendar_ids": [selected]})
    assert response.json()["imported"] == 2, response.text
    with setup_calendar.connect() as connection:
        before = connection.execute(CalendarCal.__table__.select()).one().updated_at
    unchanged = oauth.post("/api/myai/calendar/sync", headers=ALICE).json()
    assert unchanged["updated"] == 0
    with setup_calendar.connect() as connection:
        assert connection.execute(CalendarCal.__table__.select()).one().updated_at == before
    state["report"] = "failed"
    assert not oauth.post("/api/myai/calendar/sync", headers=ALICE).json()["ok"]
    assert oauth.get(BASE, headers=ALICE).json()["accounts"][0]["last_sync_error"]
    with setup_calendar.connect() as connection:
        assert len(connection.execute(CalendarEvent.__table__.select()).all()) == 2
        assert connection.execute(CalendarCal.__table__.select()).one().read_only

    # A running MyAI retrieves the provider's deletion even when no browser requests a refresh.
    async def receive_deletion():
        stop = asyncio.Event()
        task = asyncio.create_task(calendar_refresh.run_calendar_refresh(stop, lambda: ("alice",)))
        try:
            await asyncio.sleep(0)
            state["report"] = "delete"
            async with asyncio.timeout(2):
                while True:
                    with setup_calendar.connect() as connection:
                        if not connection.execute(CalendarEvent.__table__.select()).first():
                            assert connection.execute(CalendarCal.__table__.select()).one().updated_at > before
                            break
                    await asyncio.sleep(0.01)
        finally:
            stop.set()
            await task

    monkeypatch.setattr(calendar_refresh, "REFRESH_SECONDS", 0.02)
    asyncio.run(receive_deletion())
    assert not oauth.get(BASE, headers=ALICE).json()["accounts"][0]["last_sync_error"]
    state["report"] = "normal"
    assert oauth.post("/api/myai/calendar/sync", headers=ALICE).json()["imported"] == 2
    assert oauth.delete(connector, headers=ALICE).is_success
    with setup_calendar.connect() as connection:
        assert not connection.execute(CalendarEvent.__table__.select()).all()
        assert not connection.execute(CalendarCal.__table__.select()).all()
    assert all(method in {"PROPFIND", "REPORT"} for method, _ in calls)


def test_caldav_redirect_across_hosts_and_credential_validation(oauth, provider, monkeypatch):
    calls, state = provider
    state["redirect"] = "https://other.example.test/calendar/"
    response = oauth.post(BASE + "/caldav", json=SETTINGS, headers=ALICE)
    assert response.status_code == 422
    assert calls == [("PROPFIND", "/.well-known/caldav")]
    assert "einen anderen Server" in response.text
    assert oauth.get(BASE, headers=ALICE).json()["accounts"] == []
    for url in (
        "http://dav.example.test",
        "https://user:pw@dav.example.test/",
        "https://dav.example.test/a/%2e%2e/",
        "https://dav.example.test:1234/",
    ):
        response = oauth.post(BASE + "/caldav", json={**SETTINGS, "url": url}, headers=ALICE)
        assert response.status_code == 422
        assert SETTINGS["password"] not in response.text
    assert len(calls) == 1


def test_writeback_keeps_cancelled_dates_of_a_series():
    # A series with one cancelled date must reach the server with that date excluded.
    from myai.engine.caldav_writeback import build_event_ical

    start = datetime(2026, 12, 7, 9, 0)
    timed = build_event_ical(
        {
            "uid": "series-1",
            "summary": "Sport",
            "dtstart": start,
            "dtend": start + timedelta(hours=1),
            "is_utc": True,
            "rrule": "FREQ=WEEKLY",
            "recurrence_exdates": ["2026-12-14T09:00:00"],
        }
    )
    assert "EXDATE:20261214T090000Z" in timed
    whole_day = build_event_ical(
        {
            "uid": "series-2",
            "summary": "Urlaub",
            "dtstart": start,
            "dtend": start + timedelta(days=1),
            "all_day": True,
            "rrule": "FREQ=WEEKLY",
            "recurrence_exdates": ["2026-12-14"],
        }
    )
    assert "EXDATE;VALUE=DATE:20261214" in whole_day


REAL_CLIENT = httpx.AsyncClient


def apple(shard, first="caldav.icloud.com", *, inner="/"):
    """An artificial Apple server: the first address names the principal, the calendars live on a numbered server."""
    seen = []

    def respond(request):
        host, path = request.url.host, request.url.path
        seen.append((host, path))
        if (host, path) == (first, "/.well-known/caldav"):
            return httpx.Response(308, headers={"location": inner})
        if (host, path) == (first, inner):
            return multistatus(
                properties(path, "<d:current-user-principal><d:href>/1/principal/</d:href></d:current-user-principal>")
            )
        if (host, path) == (first, "/1/principal/"):
            return multistatus(
                properties(
                    path,
                    f"<c:calendar-home-set><d:href>https://{shard}:443/1/calendars/</d:href></c:calendar-home-set>",
                )
            )
        if (host, path) == (shard, "/1/calendars/"):
            kind = "<d:resourcetype><c:calendar/></d:resourcetype>"
            return multistatus(properties("/1/calendars/home/", kind + "<d:displayname>Privat</d:displayname>"))
        return httpx.Response(404)

    return respond, seen


def read_apple(monkeypatch, shard, server="https://caldav.icloud.com"):
    respond, seen = apple(shard, urlsplit(server).hostname)
    async_client = REAL_CLIENT
    permitted = []

    @contextmanager
    def scope(url, *, public_only):
        assert public_only and url.startswith("https://")
        permitted.append(url)
        yield

    monkeypatch.setattr(caldav_read, "network_access", scope)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(respond), **kwargs)
    )
    client = caldav_read.CalDavReadClient(server, "synthetic-user", "synthetic-app-password")
    return asyncio.run(client.calendars()), seen


def test_icloud_may_lead_to_its_numbered_server_and_the_calendar_keeps_its_id(monkeypatch):
    first, seen = read_apple(monkeypatch, "p12-caldav.icloud.com")
    second, _ = read_apple(monkeypatch, "p77-caldav.icloud.com")
    assert list(first) == list(second) and len(first) == 1
    assert ("p12-caldav.icloud.com", "/1/calendars/") in seen


@pytest.mark.parametrize(
    "server,shard",
    [
        ("https://caldav.icloud.com", "pxx-caldav.icloud.com"),
        ("https://caldav.icloud.com", "p12-caldav.icloud.com.evil.test"),
        ("https://caldav.icloud.com", "evil-p12-caldav.icloud.com"),
        ("https://dav.example.test", "p12-caldav.icloud.com"),
    ],
)
def test_no_other_server_may_lead_to_a_numbered_icloud_server(monkeypatch, server, shard):
    with pytest.raises(caldav_read.CalDavError, match="anderen Server"):
        read_apple(monkeypatch, shard, server)
