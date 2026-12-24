"""Regression checks for explicit calendar targets and local defaults."""

from datetime import datetime
from pathlib import Path
import sys

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


from myai.base.database import CalendarCal, CalendarEvent
from myai import own_calendar
from myai.api import calendar_routes


@pytest.fixture
def calendar_api(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'calendar-targets.sqlite'}")
    CalendarCal.__table__.create(engine)
    CalendarEvent.__table__.create(engine)
    db_factory = sessionmaker(bind=engine)
    monkeypatch.setattr(calendar_routes, "SessionLocal", db_factory)

    app = FastAPI()

    @app.middleware("http")
    async def synthetic_identity(request: Request, call_next):
        request.state.current_user = request.headers.get("x-user", "alice")
        return await call_next(request)

    app.include_router(calendar_routes.setup_calendar_routes())
    with TestClient(app) as client:
        yield client, db_factory
    engine.dispose()


def event_body(**updates):
    return {
        "summary": "Synthetic appointment",
        "dtstart": "2026-11-18T10:00:00",
        "dtend": "2026-11-18T10:30:00",
        **updates,
    }


def test_existing_external_calendar_is_never_implicit_default(calendar_api):
    client, db_factory = calendar_api
    db = db_factory()
    db.add(CalendarCal(id="remote", owner="alice", name="Connected", source="google"))
    db.commit()
    db.close()

    response = client.post("/api/calendar/events", json=event_body())
    assert response.status_code == 200, response.text

    db = db_factory()
    try:
        event = db.query(CalendarEvent).one()
        calendar = db.query(CalendarCal).filter_by(id=event.calendar_id).one()
        assert calendar.source == "local"
        assert calendar.owner == "alice"
        assert event.summary == "Synthetic appointment"
    finally:
        db.close()


@pytest.mark.parametrize("target", ["missing", "bob-calendar"])
def test_invalid_or_foreign_explicit_target_is_404_without_fallback(calendar_api, target):
    client, db_factory = calendar_api
    db = db_factory()
    db.add(CalendarCal(id="bob-calendar", owner="bob", name="Bob", source="local"))
    db.commit()
    db.close()

    response = client.post("/api/calendar/events", json=event_body(calendar_href=target))
    assert response.status_code == 404

    db = db_factory()
    try:
        assert db.query(CalendarEvent).count() == 0
        assert db.query(CalendarCal).count() == 1
        assert db.query(CalendarCal).filter_by(owner="alice").count() == 0
    finally:
        db.close()


def test_read_only_external_calendar_rejects_create_update_and_delete(calendar_api):
    client, db_factory = calendar_api
    db = db_factory()
    db.add(CalendarCal(id="remote-readonly", owner="alice", name="Read only", source="google", read_only=True))
    db.add(
        CalendarEvent(
            uid="remote-event",
            calendar_id="remote-readonly",
            summary="Original",
            dtstart=datetime(2026, 11, 18, 10),
            dtend=datetime(2026, 11, 18, 10, 30),
        )
    )
    db.commit()
    db.close()

    assert client.post("/api/calendar/events", json=event_body(calendar_href="remote-readonly")).status_code == 403
    assert client.put("/api/calendar/events/remote-event", json={"summary": "Changed"}).status_code == 403
    assert client.delete("/api/calendar/events/remote-event").status_code == 403

    db = db_factory()
    try:
        event = db.query(CalendarEvent).filter_by(uid="remote-event").one()
        assert event.summary == "Original"
        assert db.query(CalendarEvent).count() == 1
    finally:
        db.close()


def test_local_calendar_create_update_delete_still_works(calendar_api):
    client, db_factory = calendar_api
    created = client.post("/api/calendar/events", json=event_body())
    assert created.status_code == 200, created.text
    uid = created.json()["uid"]

    db = db_factory()
    try:
        event = db.query(CalendarEvent).filter_by(uid=uid).one()
        assert db.query(CalendarCal).filter_by(id=event.calendar_id, source="local").one()
    finally:
        db.close()

    updated = client.put(f"/api/calendar/events/{uid}", json={"summary": "Updated"})
    assert updated.status_code == 200, updated.text
    db = db_factory()
    try:
        assert db.query(CalendarEvent).filter_by(uid=uid).one().summary == "Updated"
    finally:
        db.close()
    deleted = client.delete(f"/api/calendar/events/{uid}")
    assert deleted.status_code == 200, deleted.text
    db = db_factory()
    try:
        assert db.query(CalendarEvent).filter_by(uid=uid).count() == 0
    finally:
        db.close()


def test_ics_import_with_same_name_stays_separate_from_provider_calendar(calendar_api):
    client, db_factory = calendar_api
    with db_factory() as db:
        db.add(
            CalendarCal(
                id="remote",
                owner="alice",
                name="Privat",
                source="google",
                account_id="oauth-" + "a" * 64,
                read_only=True,
            )
        )
        db.commit()

    data = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//MyAI test//EN\r\n"
        "BEGIN:VEVENT\r\nUID:synthetic-local-ics\r\nDTSTAMP:20261118T090000Z\r\n"
        "DTSTART:20261118T100000Z\r\nDTEND:20261118T110000Z\r\n"
        "SUMMARY:Synthetic ICS appointment\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    response = client.post(
        "/api/calendar/import?calendar_name=Privat", files={"file": ("calendar.ics", data, "text/calendar")}
    )
    assert response.status_code == 200, response.text
    assert client.delete("/api/calendar/calendars/remote").status_code == 403
    with db_factory() as db:
        event = db.query(CalendarEvent).one()
        assert event.calendar.name == "Privat"
        assert event.calendar.source == "local" and event.calendar.account_id is None


def test_a_calendar_file_with_more_than_the_sync_carries_is_refused_as_a_whole(calendar_api, monkeypatch):
    client, db_factory = calendar_api
    monkeypatch.setattr(own_calendar, "OWN_EVENTS_MAX", 3)

    def upload(name, count):
        events = "".join(
            f"BEGIN:VEVENT\r\nUID:{name}-{n}\r\nDTSTART:202611{n + 10}T100000Z\r\nSUMMARY:{name} {n}\r\nEND:VEVENT\r\n"
            for n in range(count)
        )
        data = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//MyAI test//EN\r\n{events}END:VCALENDAR\r\n"
        return client.post("/api/calendar/import", files={"file": (f"{name}.ics", data, "text/calendar")})

    assert upload("a", 2).json()["imported"] == 2
    refused = upload("b", 2)
    assert refused.status_code == 413 and "höchstens 3" in refused.json()["detail"]
    with db_factory() as db:
        assert db.query(CalendarEvent).count() == 2 and [cal.name for cal in db.query(CalendarCal)] == ["a"]
    assert upload("a", 2).json()["skipped"] == 2  # the same file once more is no problem
