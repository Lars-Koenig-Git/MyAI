"""Bounded calendar card payloads for the native chat renderer."""

from pathlib import Path
import sys


from myai.engine.tools.calendar import _calendar_chat_cards, _calendar_chat_row


def test_calendar_rows_are_bounded_and_preserve_utc_marker():
    row = _calendar_chat_row(
        {
            "uid": "synthetic-event",
            "summary": "A" * 500,
            "dtstart": "2026-11-18T09:00:00",
            "dtend": "2026-11-18T10:00:00",
            "is_utc": True,
            "source": "local",
            "description": "x" * 1000,
        },
        action="create",
        status="created",
    )

    assert row["dtstart"].endswith("Z")
    assert len(row["summary"]) == 241  # 240 chars plus the truncation marker
    assert len(row["description"]) == 241
    assert row["source"] == "local"


def test_calendar_card_rows_are_capped():
    rows = [_calendar_chat_row({"uid": str(index), "summary": str(index)}) for index in range(20)]
    cards = _calendar_chat_cards(rows)
    assert cards["kind"] == "calendar"
    assert len(cards["rows"]) == 8


def test_calendar_row_does_not_invent_external_review_target():
    row = _calendar_chat_row(
        {
            "uid": "remote-event",
            "summary": "Synthetic",
            "source": "google",
            "calendar": "Connected",
            "calendar_href": "remote-calendar",
        },
        action="create",
        status="pending approval",
    )
    assert "review" not in row
