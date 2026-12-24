"""Changing part of a series like in common calendars: only this, this and following, all."""

from datetime import datetime
from pathlib import Path
import sys

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


from myai.base.database import CalendarCal, CalendarEvent
from myai.api import calendar_routes


@pytest.fixture
def calendar_api(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'calendar-series.sqlite'}")
    CalendarCal.__table__.create(engine)
    CalendarEvent.__table__.create(engine)
    db_factory = sessionmaker(bind=engine)
    monkeypatch.setattr(calendar_routes, "SessionLocal", db_factory)

    app = FastAPI()

    @app.middleware("http")
    async def synthetic_identity(request: Request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(calendar_routes.setup_calendar_routes())
    with TestClient(app) as client:
        yield client, db_factory
    engine.dispose()


def series(client, rrule="FREQ=WEEKLY;BYDAY=MO", summary="Teamrunde"):
    created = client.post(
        "/api/calendar/events",
        json={"summary": summary, "dtstart": "2026-11-30T09:00:00", "dtend": "2026-11-30T09:30:00", "rrule": rrule},
    )
    assert created.status_code == 200, created.text
    return created.json()["uid"]


def december(client):
    events = client.get("/api/calendar/events", params={"start": "2026-11-30", "end": "2027-01-01"}).json()["events"]
    return sorted((event["dtstart"][:16], event["summary"]) for event in events)


def test_only_this_occurrence_becomes_its_own_event(calendar_api):
    client, _ = calendar_api
    uid = series(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-07T09:00",
        params={"scope": "occurrence"},
        json={"summary": "Sonderrunde", "dtstart": "2026-12-07T10:00:00", "dtend": "2026-12-07T10:45:00"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["uid"] != uid
    assert december(client) == [
        ("2026-11-30T09:00", "Teamrunde"),
        ("2026-12-07T10:00", "Sonderrunde"),
        ("2026-12-14T09:00", "Teamrunde"),
        ("2026-12-21T09:00", "Teamrunde"),
        ("2026-12-28T09:00", "Teamrunde"),
    ]
    single = client.get("/api/calendar/events?start=2026-12-07&end=2026-12-08").json()["events"][0]
    assert single["rrule"] == "" and single["dtend"].startswith("2026-12-07T10:45")


def test_this_and_following_starts_a_new_series(calendar_api):
    client, db_factory = calendar_api
    uid = series(client)
    # An earlier skipped date stays with the old part, a later one moves to the new part.
    for day in ("2026-12-07", "2026-12-21"):
        assert (
            client.delete(f"/api/calendar/events/{uid}::{day}T09:00", params={"scope": "occurrence"}).status_code == 200
        )
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        params={"scope": "following"},
        json={"summary": "Neue Runde", "dtstart": "2026-12-14T09:15:00", "dtend": "2026-12-14T10:00:00"},
    )
    assert changed.status_code == 200, changed.text
    assert december(client) == [
        ("2026-11-30T09:00", "Teamrunde"),
        ("2026-12-14T09:15", "Neue Runde"),
        ("2026-12-28T09:15", "Neue Runde"),
    ]
    db = db_factory()
    try:
        old = db.query(CalendarEvent).filter_by(uid=uid).one()
        assert old.rrule == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20261214T085959"
        assert old.recurrence_exdates == '["2026-12-07T09:00"]'
        new = db.query(CalendarEvent).filter_by(uid=changed.json()["uid"]).one()
        assert new.rrule == "FREQ=WEEKLY;BYDAY=MO" and new.recurrence_exdates == '["2026-12-21T09:15"]'
    finally:
        db.close()


def test_following_keeps_the_number_of_dates(calendar_api):
    client, _ = calendar_api
    uid = series(client, rrule="FREQ=WEEKLY;COUNT=4")
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00", params={"scope": "following"}, json={"summary": "Später"}
    )
    assert changed.status_code == 200, changed.text
    assert december(client) == [
        ("2026-11-30T09:00", "Teamrunde"),
        ("2026-12-07T09:00", "Teamrunde"),
        ("2026-12-14T09:00", "Später"),
        ("2026-12-21T09:00", "Später"),
    ]


def test_all_dates_from_one_occurrence_move_the_whole_series(calendar_api):
    client, _ = calendar_api
    uid = series(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        json={"summary": "Teamrunde neu", "dtstart": "2026-12-14T11:00:00", "dtend": "2026-12-14T12:00:00"},
    )
    assert changed.status_code == 200, changed.text
    shown = december(client)
    assert shown[0] == ("2026-11-30T11:00", "Teamrunde neu") and len(shown) == 5
    assert all(start.endswith("T11:00") and title == "Teamrunde neu" for start, title in shown)


def test_delete_this_and_following(calendar_api):
    client, _ = calendar_api
    uid = series(client)
    deleted = client.delete(f"/api/calendar/events/{uid}::2026-12-21T09:00", params={"scope": "following"})
    assert deleted.status_code == 200, deleted.text
    assert [start for start, _ in december(client)] == ["2026-11-30T09:00", "2026-12-07T09:00", "2026-12-14T09:00"]
    # From the first date on, "this and following" is the whole series.
    assert (
        client.delete(f"/api/calendar/events/{uid}::2026-11-30T09:00", params={"scope": "following"}).status_code == 200
    )
    assert december(client) == []


def test_series_parts_are_refused_where_they_cannot_work(calendar_api):
    client, db_factory = calendar_api
    uid = series(client)
    assert (
        client.put(
            f"/api/calendar/events/{uid}::2026-12-08T09:00", params={"scope": "occurrence"}, json={"summary": "x"}
        ).status_code
        == 400
    )
    assert (
        client.put(f"/api/calendar/events/{uid}", params={"scope": "occurrence"}, json={"summary": "x"}).status_code
        == 400
    )
    assert (
        client.put(
            f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "alles"}, json={"summary": "x"}
        ).status_code
        == 400
    )
    db = db_factory()
    db.add(CalendarCal(id="remote", owner="alice", name="Verbunden", source="google"))
    db.add(
        CalendarEvent(
            uid="remote-series",
            calendar_id="remote",
            summary="Fern",
            rrule="FREQ=DAILY",
            dtstart=datetime(2026, 11, 30, 9),
            dtend=datetime(2026, 11, 30, 10),
        )
    )
    db.commit()
    db.close()
    refused = client.put(
        "/api/calendar/events/remote-series::2026-12-02T09:00", params={"scope": "occurrence"}, json={"summary": "x"}
    )
    assert refused.status_code == 400 and "ganze Serie" in refused.json()["detail"]
    assert december(client)[0] == ("2026-11-30T09:00", "Fern")


def weekdays(client):
    return [(start, datetime.fromisoformat(start).strftime("%a")) for start, _ in december(client)]


def test_moving_all_dates_to_another_weekday_moves_the_rule_and_skipped_dates(calendar_api):
    # Review 3.12.: Monday → Tuesday with „Alle“ kept Mondays, lost 30.11. and brought back the deleted 7.12.
    client, _ = calendar_api
    uid = series(client)
    assert (
        client.delete(f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "occurrence"}).status_code
        == 200
    )
    moved = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        json={"dtstart": "2026-12-15T09:00:00", "dtend": "2026-12-15T09:30:00"},
    )
    assert moved.status_code == 200, moved.text
    assert weekdays(client) == [
        ("2026-12-01T09:00", "Tue"),
        ("2026-12-15T09:00", "Tue"),
        ("2026-12-22T09:00", "Tue"),
        ("2026-12-29T09:00", "Tue"),
    ]


def test_moving_following_dates_to_another_weekday_keeps_skipped_dates_away(calendar_api):
    client, _ = calendar_api
    uid = series(client)
    assert (
        client.delete(f"/api/calendar/events/{uid}::2026-12-21T09:00", params={"scope": "occurrence"}).status_code
        == 200
    )
    moved = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        params={"scope": "following"},
        json={"dtstart": "2026-12-15T09:00:00", "dtend": "2026-12-15T09:30:00"},
    )
    assert moved.status_code == 200, moved.text
    assert weekdays(client) == [
        ("2026-11-30T09:00", "Mon"),
        ("2026-12-07T09:00", "Mon"),
        ("2026-12-15T09:00", "Tue"),
        ("2026-12-29T09:00", "Tue"),
    ]


def test_monthly_rule_on_certain_days_asks_for_the_editor(calendar_api):
    client, db_factory = calendar_api
    uid = series(client, rrule="FREQ=MONTHLY;BYDAY=1MO")
    before = december(client)
    for scope in ("series", "following"):
        moved = client.put(
            f"/api/calendar/events/{uid}::2026-12-07T09:00",
            params={"scope": scope},
            json={"dtstart": "2026-12-08T09:00:00", "dtend": "2026-12-08T09:30:00"},
        )
        assert moved.status_code == 400 and moved.json()["detail"] == "Bitte die Wiederholung im Editor anpassen."
    assert december(client) == before
    # Only the time of day may change; the rule stays right.
    later = client.put(
        f"/api/calendar/events/{uid}::2026-12-07T09:00",
        json={"dtstart": "2026-12-07T10:00:00", "dtend": "2026-12-07T10:30:00"},
    )
    assert later.status_code == 200 and december(client) == [("2026-12-07T10:00", "Teamrunde")]


def restore(client, changed):
    previous = {key: value for key, value in changed["previous"].items() if key != "uid"}
    after = changed["after"]
    return client.post(
        f"/api/calendar/events/{changed['previous']['uid']}/restore", json={"previous": previous, **after}
    )


def test_previous_state_puts_a_split_series_back(calendar_api):
    # „Rückgängig“: the answer carries the series as it was; restoring puts it back and removes the new part.
    client, _ = calendar_api
    uid = series(client)
    assert (
        client.delete(f"/api/calendar/events/{uid}::2026-12-21T09:00", params={"scope": "occurrence"}).status_code
        == 200
    )
    original = december(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        params={"scope": "following"},
        json={"summary": "Neu", "dtstart": "2026-12-15T09:00:00", "dtend": "2026-12-15T09:30:00"},
    ).json()
    assert changed["previous"]["uid"] == uid and changed["previous"]["recurrence_exdates"] == ["2026-12-21T09:00"]
    assert changed["after"]["created"] == changed["uid"]
    assert restore(client, changed).status_code == 200
    assert december(client) == original
    moved = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00",
        json={"dtstart": "2026-12-15T09:00:00", "dtend": "2026-12-15T09:30:00"},
    ).json()
    assert "created" not in moved["after"]
    assert restore(client, moved).status_code == 200
    assert december(client) == original
    bad = client.put(f"/api/calendar/events/{uid}", json={"recurrence_exdates": ["morgen"]})
    assert bad.status_code == 400


def test_undo_after_a_later_change_is_refused_and_keeps_everything(calendar_api):
    # Review 3.12.: „Nur dieser Termin“, then the single date is renamed, then „Rückgängig“: 409, nothing lost.
    client, _ = calendar_api
    uid = series(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "occurrence"}, json={"summary": "Sonderrunde"}
    ).json()
    assert (
        client.put(f"/api/calendar/events/{changed['uid']}", json={"summary": "Sonderrunde mit Gast"}).status_code
        == 200
    )
    before = december(client)
    refused = restore(client, changed)
    assert refused.status_code == 409 and refused.json()["detail"] == "Inzwischen geändert – Rückgängig nicht möglich."
    assert december(client) == before and ("2026-12-07T09:00", "Sonderrunde mit Gast") in before
    # The same when the series itself changed in between.
    other = client.put(
        f"/api/calendar/events/{uid}::2026-12-14T09:00", params={"scope": "occurrence"}, json={"summary": "Zweite"}
    ).json()
    assert (
        client.put(f"/api/calendar/events/{uid}::2026-12-21T09:00", json={"summary": "Teamrunde neu"}).status_code
        == 200
    )
    assert restore(client, other).status_code == 409
    assert ("2026-12-14T09:00", "Zweite") in december(client)


def test_undo_writes_only_if_nothing_changed_in_the_meantime(calendar_api, monkeypatch):
    # Review 3.12.: someone changes the series between the check and the write: 409, nothing is touched.
    client, db_factory = calendar_api
    uid = series(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "occurrence"}, json={"summary": "Sonderrunde"}
    ).json()
    original = calendar_routes._get_or_404_event

    def loaded_then_changed(db, wanted, owner):
        event = original(db, wanted, owner)
        if wanted == uid:
            other = db_factory()
            other.query(CalendarEvent).filter(CalendarEvent.uid == uid).first().summary = "Gleichzeitig"
            other.commit()
            other.close()
        return event

    monkeypatch.setattr(calendar_routes, "_get_or_404_event", loaded_then_changed)
    refused = restore(client, changed)
    assert refused.status_code == 409 and refused.json()["detail"] == "Inzwischen geändert – Rückgängig nicht möglich."
    monkeypatch.setattr(calendar_routes, "_get_or_404_event", original)
    after = december(client)
    assert ("2026-12-07T09:00", "Sonderrunde") in after and ("2026-11-30T09:00", "Gleichzeitig") in after
    assert after.count(("2026-12-14T09:00", "Gleichzeitig")) == 1


def test_undo_checks_attachments_like_saving(calendar_api, monkeypatch):
    # Review 3.12.: the restore path reserves the attachments of the restored text like POST and PUT do.
    client, _ = calendar_api
    uid = series(client)
    changed = client.put(
        f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "occurrence"}, json={"summary": "Sonderrunde"}
    ).json()
    seen = []

    def reserve(handler, owner, *values):
        seen.append((owner, values))
        return "bild-weg" if "bild-weg" in str(values) else None

    monkeypatch.setattr(calendar_routes, "reserve_upload_references", reserve)
    changed["previous"]["description"] = "Bild bild-weg"
    refused = restore(client, changed)
    assert refused.status_code == 409 and "gibt es nicht mehr" in refused.json()["detail"]
    assert seen and seen[0][0] == "alice" and ("Sonderrunde" in december(client)[1])
    changed["previous"]["description"] = "Alles da"
    assert restore(client, changed).status_code == 200


def test_connected_calendars_offer_no_undo(calendar_api, monkeypatch):
    # Review 3.12.: restore refuses connected calendars, so changing their series must not offer it.
    client, db_factory = calendar_api

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(calendar_routes, "_push_caldav_event_after_commit", no_push)
    db = db_factory()
    db.add(CalendarCal(id="remote", owner="alice", name="Verbunden", source="caldav"))
    db.add(
        CalendarEvent(
            uid="remote-series",
            calendar_id="remote",
            summary="Fern",
            rrule="FREQ=DAILY",
            dtstart=datetime(2026, 11, 30, 9),
            dtend=datetime(2026, 11, 30, 10),
        )
    )
    db.commit()
    db.close()
    changed = client.put("/api/calendar/events/remote-series::2026-12-02T09:00", json={"summary": "Neu"})
    assert changed.status_code == 200 and "previous" not in changed.json() and "after" not in changed.json()
    # A local series still does.
    local = client.put(f"/api/calendar/events/{series(client)}::2026-12-07T09:00", json={"summary": "Neu"}).json()
    assert local["previous"] and local["after"]


def test_delete_with_unknown_choice_deletes_nothing(calendar_api):
    client, _ = calendar_api
    uid = series(client)
    assert client.delete(f"/api/calendar/events/{uid}::2026-12-07T09:00", params={"scope": "alles"}).status_code == 400
    assert len(december(client)) == 5


def test_all_day_end_is_exclusive(calendar_api):
    client, _ = calendar_api
    created = client.post(
        "/api/calendar/events",
        json={"summary": "Feier", "dtstart": "2026-12-12", "dtend": "2026-12-12", "all_day": True},
    )
    uid = created.json()["uid"]
    event = client.get("/api/calendar/events", params={"start": "2026-12-12", "end": "2026-12-14"}).json()["events"][0]
    assert (event["dtstart"], event["dtend"]) == ("2026-12-12", "2026-12-13")
    assert client.put(f"/api/calendar/events/{uid}", json={"dtend": "2026-12-12"}).status_code == 200
    event = client.get("/api/calendar/events", params={"start": "2026-12-12", "end": "2026-12-14"}).json()["events"][0]
    assert event["dtend"] == "2026-12-13"


def test_old_one_day_all_day_events_get_an_exclusive_end_once(monkeypatch, tmp_path):
    # Only old local all-day rows with end = start get +1 day; several days and connected stay.
    import myai.base.database as database

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-all-day.sqlite'}")
    CalendarCal.__table__.create(engine)
    CalendarEvent.__table__.create(engine)
    monkeypatch.setattr(database, "engine", engine)
    db = sessionmaker(bind=engine)()
    db.add_all(
        [
            CalendarCal(id="local", owner="alice", name="Privat", source="local"),
            CalendarCal(id="google", owner="alice", name="Google", source="google"),
            CalendarEvent(
                uid="one",
                calendar_id="local",
                summary="Ein Tag",
                all_day=True,
                dtstart=datetime(2026, 12, 12),
                dtend=datetime(2026, 12, 12),
            ),
            CalendarEvent(
                uid="three",
                calendar_id="local",
                summary="Drei Tage",
                all_day=True,
                dtstart=datetime(2026, 12, 21),
                dtend=datetime(2026, 12, 24),
            ),
            CalendarEvent(
                uid="remote",
                calendar_id="google",
                summary="Fern",
                all_day=True,
                dtstart=datetime(2026, 12, 5),
                dtend=datetime(2026, 12, 5),
            ),
            CalendarEvent(
                uid="timed",
                calendar_id="local",
                summary="Zeit",
                all_day=False,
                dtstart=datetime(2026, 12, 5, 9),
                dtend=datetime(2026, 12, 5, 9),
            ),
        ]
    )
    db.commit()
    db.close()
    for _ in range(2):
        database._migrate_calendar_all_day_end_exclusive()
    db = sessionmaker(bind=engine)()
    try:
        ends = {event.uid: event.dtend for event in db.query(CalendarEvent).all()}
    finally:
        db.close()
    assert ends == {
        "one": datetime(2026, 12, 13),
        "three": datetime(2026, 12, 24),
        "remote": datetime(2026, 12, 5),
        "timed": datetime(2026, 12, 5, 9),
    }
    engine.dispose()
