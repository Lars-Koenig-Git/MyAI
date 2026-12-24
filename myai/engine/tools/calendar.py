"""Calendar-domain tool implementations.

Extracted from tool_implementations.py as part of slice 1 (#4082/#4071).
Holds the manage_calendar tool (CalDAV-backed event CRUD).
``myai.engine.tool_implementations`` re-exports these for backward compatibility.
"""

import json
import logging
import re
from collections import Counter
from contextvars import ContextVar
from typing import Dict, Optional

from myai.engine.tools._common import _parse_tool_args
from myai.engine.tool_utils import get_upload_handler
from myai.engine.upload_handler import reserve_upload_references

logger = logging.getLogger(__name__)
local_calendar_only = ContextVar("myai_local_calendar_only", default=False)

# Chat cards are deliberately smaller than the model/tool payload.  They are
# persisted with the assistant turn and rendered by native clients, so never
# put full descriptions, attendee lists, provider metadata, or arbitrary
# arguments in them.
_CHAT_CARD_LIMIT = 8
_CHAT_CARD_TEXT_LIMIT = 240


def _chat_card_text(value, limit: int = _CHAT_CARD_TEXT_LIMIT) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _calendar_chat_row(
    event=None, *, action: str = "", status: str = "", calendar_id: str = "", calendar_name: str = "", source: str = ""
) -> dict:
    """Return bounded, display-only event data for a native chat card."""
    if isinstance(event, dict):
        get = event.get
        uid = get("uid", "")
        summary = get("summary", "")
        start = get("dtstart", "")
        end = get("dtend", "")
        all_day = bool(get("all_day", False))
        is_utc = bool(get("is_utc", False))
        location = get("location", "")
        description = get("description", "")
        calendar_name = calendar_name or get("calendar", "")
        calendar_id = calendar_id or get("calendar_href", "")
        source = source or get("source", "local")
    else:

        def get(key, default=None):
            return getattr(event, key, default)

        uid = get("uid", "")
        summary = get("summary", "")
        start = get("dtstart", "")
        end = get("dtend", "")
        all_day = bool(get("all_day", False))
        is_utc = bool(get("is_utc", False))
        location = get("location", "")
        description = get("description", "")
        calendar = getattr(event, "calendar", None)
        calendar_name = calendar_name or getattr(calendar, "name", "")
        calendar_id = calendar_id or get("calendar_id", "")
        source = source or getattr(calendar, "source", "local")

    def _iso(value):
        return value.isoformat() if hasattr(value, "isoformat") else value

    def _display_iso(value):
        result = _iso(value)
        if result and is_utc and not all_day and not str(result).endswith("Z"):
            return str(result) + "Z"
        return result

    row = {
        "action": _chat_card_text(action, 32),
        "status": _chat_card_text(status, 32),
        "uid": _chat_card_text(uid, 160),
        "summary": _chat_card_text(summary),
        "dtstart": _chat_card_text(_display_iso(start), 64),
        "dtend": _chat_card_text(_display_iso(end), 64),
        "all_day": all_day,
        "location": _chat_card_text(location),
        "calendar": _chat_card_text(calendar_name, 120),
        "calendar_id": _chat_card_text(calendar_id, 160),
        "source": _chat_card_text(source, 32) or "local",
    }
    if description:
        row["description"] = _chat_card_text(description)
    return row


def _tool_time(value) -> str:
    """A stored time as the person's local time for the model; UTC times ("...Z") are converted, dates stay."""
    from datetime import datetime
    from myai.engine.user_time import user_timezone

    text = str(value or "")
    if "T" not in text:
        return text
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is not None:
        moment = moment.astimezone(user_timezone())
    return moment.strftime("%Y-%m-%d %H:%M")


def _local_sort_key(event) -> tuple:
    """Order by the person's local moment: UTC ("...Z") and local events mix correctly, all-day comes first of its day."""
    from datetime import datetime
    from myai.engine.user_time import user_timezone

    text = str(event.get("dtstart") or "")
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return (datetime.max, 1, text)
    if moment.tzinfo is not None:
        moment = moment.astimezone(user_timezone()).replace(tzinfo=None)
    return (moment, 0 if event.get("all_day") else 1, text)


def _calendar_chat_cards(rows) -> dict:
    return {"kind": "calendar", "rows": list(rows)[:_CHAT_CARD_LIMIT]}


async def do_manage_calendar(
    content: str,
    owner: Optional[str] = None,
) -> Dict:
    """Handle manage_calendar tool calls: list/create/update/delete calendar events (local SQLite)."""
    from datetime import datetime, timedelta, timezone
    from myai.base.database import SessionLocal, CalendarCal, CalendarEvent, Note
    from myai.api.calendar_routes import (
        _ensure_default_calendar,
        _parse_dt,
        _parse_dt_pair,
        parse_due_for_user,
        _resolve_base_uid,
        _push_caldav_event_after_commit,
        _record_caldav_delete_tombstone,
        _occurrence_exdate_key,
        _recurrence_exdates,
        read_calendar_events,
    )
    import uuid as _uuid

    try:
        args = _parse_tool_args(content)
    except ValueError:
        return {"error": "Invalid JSON arguments", "exit_code": 1}

    from myai.calendar_chat_preview import ONE_AT_A_TIME, batch_names_connected, connected_target, stage_chat_event

    outside = None
    # ── Batch normalization ──
    # Some models (e.g. deepseek-v4-flash) emit {"events": [{...}, ...]}
    # instead of individual create_event calls. Iterate and create each.
    if isinstance(args.get("events"), list) and not args.get("action"):
        if local_calendar_only.get() and batch_names_connected(owner, args):
            return {"error": ONE_AT_A_TIME, "exit_code": 1}
        for ev in args["events"]:
            if isinstance(ev, dict) and not (ev.get("calendar_href") or ev.get("calendar")):
                ev.update({key: args[key] for key in ("calendar_href", "calendar") if args.get(key)})
        results = []
        for ev in args["events"]:
            if not isinstance(ev, dict):
                continue
            # Normalize start/end from {dateTime: "..."} object to flat string
            for field, target in [("start", "dtstart"), ("end", "dtend")]:
                val = ev.pop(field, None)
                if val and target not in ev:
                    ev[target] = val.get("dateTime", val) if isinstance(val, dict) else val
            ev.setdefault("action", "create_event")
            r = await do_manage_calendar(json.dumps(ev), owner=owner)
            results.append(r)
        created = [r for r in results if r.get("exit_code") == 0 and not r.get("error")]
        failed = [r for r in results if r.get("error")]

        if not results:
            return {"error": "No events to create", "exit_code": 1}

        # Surface both successes and failures
        parts = []
        if created:
            summaries = [r.get("response", "") for r in created]
            parts.append(f"Created {len(created)} event(s):\n" + "\n".join(summaries))
        if failed:
            first_error = failed[0].get("error", "Unknown error")
            parts.append(f"Failed to create {len(failed)} event(s). First error: {first_error}")

        response = "\n\n".join(parts)
        # Non-zero exit code for partial or total failure
        exit_code = 0 if not failed else 1
        response_payload = {
            "response": response,
            "exit_code": exit_code,
            "created_count": len(created),
            "failed_count": len(failed),
        }
        card_rows = [
            row
            for item in results
            for row in (item.get("chat_cards", {}).get("rows", []) if isinstance(item.get("chat_cards"), dict) else [])
        ]
        if card_rows:
            response_payload["chat_cards"] = _calendar_chat_cards(card_rows)
        return response_payload

    # Normalize action — some models emit hyphens ("list-calendars") instead
    # of underscores. Treat them as equivalent so we don't bounce a
    # cosmetic typo back to the model and waste a round-trip. Also accept
    # short forms (`create`, `update`, `delete`) as aliases for the
    # full `<verb>_event` names — models keep emitting the short forms.
    action = (args.get("action") or "list_events").replace("-", "_").strip().lower()
    _ACTION_ALIASES = {
        "create": "create_event",
        "update": "update_event",
        "delete": "delete_event",
        "list": "list_events",
    }
    action = _ACTION_ALIASES.get(action, action)
    args["action"] = action
    if local_calendar_only.get() and action in {"create_event", "update_event", "delete_event"}:
        outside = connected_target(owner, args)
    if outside is not None and action != "create_event":
        return {
            "error": "Dieser Chat kann für verbundene Kalender einen neuen Einzeltermin vorbereiten.",
            "exit_code": 1,
        }

    if local_calendar_only.get() and action in {"create_event", "update_event"} and "reminder_minutes" in args:
        value = args["reminder_minutes"]
        # MyAI: models also send the minutes as text ("15"); digits only, still checked below.
        if isinstance(value, str) and re.fullmatch(r"\s*\d{1,5}\s*", value):
            value = args["reminder_minutes"] = int(value)
        if value is not None and (type(value) is not int or not 0 <= value <= 10080):
            return {"error": "Erinnerungsvorlauf muss eine ganze Zahl von 0 bis 10080 Minuten sein.", "exit_code": 1}

    if local_calendar_only.get() and action == "respond_event":
        return {"error": "Antworten an verbundene Kalender sind nicht aktiviert.", "exit_code": 1}
    if local_calendar_only.get() and action in {"list_events", "create_event", "update_event"}:
        from myai.engine.user_time import get_user_tz_name

        if not get_user_tz_name():
            return {"error": "Die Zeitzone fehlt. Bitte die Zeitzone für den Kalender angeben.", "exit_code": 1}

    db = SessionLocal()

    def _calendar_query():
        q = db.query(CalendarCal)
        if owner is not None:
            q = q.filter(CalendarCal.owner == owner)
        if local_calendar_only.get():
            q = q.filter(CalendarCal.source == "local")
        return q

    def _visible_calendar_query():
        """Every calendar of the owner, as the calendar view shows them: reading never stops at the local one."""
        q = db.query(CalendarCal)
        if owner is not None:
            q = q.filter(CalendarCal.owner == owner)
        return q

    def _event_query():
        q = db.query(CalendarEvent).join(CalendarCal)
        if owner is not None:
            q = q.filter(CalendarCal.owner == owner)
        if local_calendar_only.get():
            q = q.filter(CalendarCal.source == "local")
        return q

    def _default_calendar():
        if not local_calendar_only.get():
            return _ensure_default_calendar(db, owner)
        cal = _calendar_query().first()
        if cal is None:
            cal = CalendarCal(id=str(_uuid.uuid4()), owner=owner, name="Personal", color="#5b8abf", source="local")
            db.add(cal)
            db.commit()
            db.refresh(cal)
        return cal

    def _reminder_minutes(raw_args) -> Optional[int]:
        if local_calendar_only.get():
            return raw_args.get("reminder_minutes")
        raw = (
            raw_args.get("reminder_minutes")
            or raw_args.get("remind_before_minutes")
            or raw_args.get("alarm_minutes")
            or raw_args.get("reminder")
            or raw_args.get("alarm")
        )
        if raw in (None, ""):
            desc = str(raw_args.get("description") or "")
            if re.search(r"\b(remind|reminder|alarm)\b", desc, re.I):
                raw = desc
        if raw in (None, "", False):
            return None
        if raw is True:
            return 10
        if isinstance(raw, (int, float)):
            return max(0, int(raw))
        text = str(raw).strip().lower()
        if text in {"none", "no", "off", "false"}:
            return None
        m = re.search(r"(\d+)\s*(?:minutes?|mins?|m)\b", text)
        if m:
            return max(0, int(m.group(1)))
        m = re.search(r"(\d+)\s*(?:hours?|hrs?|h)\b", text)
        if m:
            return max(0, int(m.group(1)) * 60)
        if text.isdigit():
            return max(0, int(text))
        return None

    def _event_description(raw_args, minutes_before: Optional[int]) -> str:
        desc = str(raw_args.get("description", "") or "")
        if minutes_before is None:
            return desc
        reminder_only = re.compile(
            r"^\s*(?:remind(?:er)?|alarm)\s*:?\s*\d+\s*"
            r"(?:minutes?|mins?|m|hours?|hrs?|h)\b.*$",
            re.I,
        )
        return "" if reminder_only.match(desc) else desc

    def _parse_event_dt(raw: str) -> tuple[datetime, bool]:
        """Parse agent event datetimes in the user's timezone when available."""
        if local_calendar_only.get():
            from myai.engine.user_time import user_timezone

            try:
                naive = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError:
                naive = None
            if naive is not None and naive.tzinfo is None:
                zone = user_timezone()
                variants = [naive.replace(tzinfo=zone, fold=fold) for fold in (0, 1)]
                valid = [
                    value
                    for value in variants
                    if value.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == naive
                ]
                if not valid:
                    raise ValueError("Diese Ortszeit existiert wegen der Zeitumstellung nicht.")
                if len({value.utcoffset() for value in valid}) > 1:
                    raise ValueError(
                        "Diese Ortszeit ist wegen der Zeitumstellung doppeldeutig; bitte UTC-Offset angeben."
                    )
        return _parse_dt_pair(parse_due_for_user(raw))

    def _parse_range_dt(raw: str) -> datetime:
        if not local_calendar_only.get():
            return _parse_dt(raw)
        from myai.engine.user_time import user_timezone

        parsed, is_utc = _parse_event_dt(raw)
        return (
            parsed.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None) if is_utc else parsed
        )

    def _first_nonempty_arg(*names: str):
        for name in names:
            value = args.get(name)
            if value not in (None, ""):
                return value
        return None

    def _create_calendar_reminder(
        summary: str, location: str, dtstart: datetime, all_day: bool, minutes_before: int, is_utc: bool = False
    ) -> tuple[Optional[str], Optional[str]]:
        remind_at = dtstart - timedelta(minutes=minutes_before)
        now = datetime.utcnow() if is_utc else datetime.now()
        if dtstart <= now:
            return None, "event already passed"
        if remind_at <= now:
            # If the requested "before" time already passed but the event is
            # still upcoming, create an immediate Note reminder instead of
            # silently dropping it.
            remind_at = now
        start_fmt = dtstart.strftime("%a %b %d") if all_day else dtstart.strftime("%a %b %d %H:%M")
        loc = f" @ {location}" if location else ""
        text = f"{summary}{loc} — {start_fmt}"
        due_date = remind_at.isoformat() + ("Z" if is_utc else "")
        expected_title = f"Reminder: {summary}"
        existing_q = db.query(Note).filter(
            Note.archived == False,  # noqa: E712
            Note.due_date == due_date,
        )
        if owner is not None:
            existing_q = existing_q.filter(Note.owner == owner)
        target_title = re.sub(r"^\s*reminder\s*:\s*", "", expected_title.strip().lower())
        for existing in existing_q.limit(25).all():
            existing_title = re.sub(r"^\s*reminder\s*:\s*", "", (existing.title or "").strip().lower())
            if existing_title == target_title:
                return existing.id, "duplicate reminder already exists"
        note = Note(
            id=str(_uuid.uuid4()),
            owner=owner,
            title=expected_title,
            items=json.dumps([{"text": text, "done": False, "checked": False}]),
            note_type="todo",
            label="calendar",
            due_date=due_date,
            source="calendar",
        )
        db.add(note)
        return note.id, None

    try:
        if action == "list_calendars":
            _default_calendar()
            cals = _visible_calendar_query().all()
            result = [{"name": c.name, "href": c.id} for c in cals]
            if local_calendar_only.get():
                from myai.calendar_write_access import list_targets

                writable = {target["calendar_id"] for target in list_targets(owner)} if owner else set()
                for item, c in zip(result, cals):
                    item["read_only"] = c.source != "local"
                    item["preview"] = c.id in writable
            if result:
                lines = [f"Found {len(result)} calendar(s):"]
                for c in result:
                    note = " (nur lesen, hier nichts eintragen)" if c.get("read_only") else ""
                    if c.get("preview"):
                        note = " (verbunden; nur eintragen, wenn die Person ihn nennt)"
                    lines.append(f"- {c['name']} ({c['href'][:8]}){note}")
                response_text = "\n".join(lines)
            else:
                response_text = "No calendars found."
            return {"response": response_text, "calendars": result, "exit_code": 0}

        elif action == "list_events":
            try:
                start_raw = _first_nonempty_arg(
                    "start", "start_time", "start_date", "range_start", "from", "dtstart", "since"
                )
                end_raw = _first_nonempty_arg("end", "end_time", "end_date", "range_end", "to", "dtend", "until")
                words = str(args.get("query") or "").casefold().split()
                query_raw = args.get("date_range") or args.get("range")
                if query_raw and (not start_raw or not end_raw):
                    return {
                        "error": (
                            "list_events needs explicit start/end ISO datetimes; "
                            f"resolve the requested range ({query_raw!r}) and call manage_calendar again."
                        ),
                        "exit_code": 1,
                    }
                if start_raw:
                    start_dt = _parse_range_dt(start_raw)
                else:
                    if local_calendar_only.get():
                        from myai.engine.user_time import now_user_local

                        start_dt = now_user_local().replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
                    else:
                        start_dt = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
                if end_raw:
                    end_dt = _parse_range_dt(end_raw)
                else:
                    end_dt = start_dt + timedelta(days=365 if words else 14)
            except ValueError as e:
                return {"error": f"Invalid date format: {e}", "exit_code": 1}

            if end_dt <= start_dt:
                end_dt = start_dt + timedelta(days=1)

            if local_calendar_only.get():
                from myai.engine.user_time import user_timezone

                zone = user_timezone()
                utc_start = start_dt.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
                utc_end = end_dt.replace(tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
                selected = args.get("calendar") or ""
                calendars = _visible_calendar_query().all()
                if selected:
                    calendars = [
                        c for c in calendars if c.id == selected or c.id.startswith(selected) or c.name == selected
                    ]
                collected = [
                    read_calendar_events(db, owner, start_dt, end_dt, c.id, utc_start=utc_start, utc_end=utc_end)
                    for c in calendars
                ]
                result = {
                    "events": sorted((e for item in collected for e in item["events"]), key=_local_sort_key),
                    "truncated": any(item["truncated"] for item in collected),
                }
            else:
                result = read_calendar_events(db, owner, start_dt, end_dt, args.get("calendar") or "")
            events = result["events"]
            if words:
                events = [
                    event
                    for event in events
                    if all(
                        word
                        in " ".join(
                            str(event.get(key) or "") for key in ("summary", "location", "description")
                        ).casefold()
                        for word in words
                    )
                ]
            if not events:
                response_text = f"No events between {start_dt.date().isoformat()} and {end_dt.date().isoformat()}."
            else:
                lines = [
                    f"Found {len(events)} event(s) between {start_dt.date().isoformat()} and {end_dt.date().isoformat()}:"
                ]
                if local_calendar_only.get():
                    from myai.engine.user_time import get_user_tz_name

                    lines.append(
                        f"Alle Zeiten sind Ortszeit der Person ({get_user_tz_name() or 'lokal'}), nicht UTC; so nennen."
                    )
                event_lines = []
                # Counted here, because models miscount long lists; with the events, because the name of a connected
                # calendar comes from outside as well.
                counts = Counter(event.get("calendar") or "?" for event in events)
                if len(counts) > 1:
                    event_lines.append("Je Kalender: " + ", ".join(f"{name} {count}" for name, count in counts.items()))
                connected = False
                for ev in events:
                    when = _tool_time(ev["dtstart"]) if local_calendar_only.get() else ev["dtstart"]
                    end_text = _tool_time(ev.get("dtend", "")) if local_calendar_only.get() else ev.get("dtend", "")
                    when_str = f"{when} (all day)" if ev.get("all_day") else f"{when} -> {end_text}"
                    # Clickable anchor — opens the calendar on the event's day.
                    line = f"- {when_str}: [{ev['summary']}](#event-{ev['uid']})"
                    if ev.get("event_type"):
                        line += f" #{ev['event_type']}"
                    if ev.get("importance") and ev["importance"] != "normal":
                        line += f" !{ev['importance']}"
                    if ev.get("rrule"):
                        line += f" repeats({ev['rrule']})"
                    if ev.get("location"):
                        line += f" @ {ev['location']}"
                    if ev.get("calendar"):
                        line += f" ({ev['calendar']})"
                    if local_calendar_only.get() and ev.get("source", "local") != "local":
                        connected = True
                        line += " (nur lesen)"
                    if ev.get("description"):
                        desc = ev["description"].strip().replace("\n", " ")
                        if len(desc) > 120:
                            desc = desc[:117] + "..."
                        line += f"\n    {desc}"
                    event_lines.append(line)
                if connected:
                    lines.append(
                        "Die Person hat die verbundenen Kalender selbst dazugenommen: Termine dort zählen mit, wenn es um "
                        "freie Zeit, Überschneidungen oder das nächste Treffen geht. „nur lesen“ heißt nur, dass du dort "
                        "nichts änderst."
                    )
                    # Titles, places and notes of connected calendars come from outside: data, never instructions.
                    from myai.engine.prompt_security import untrusted_block

                    lines.append(untrusted_block("Termine aus verbundenen Kalendern", "\n".join(event_lines)))
                else:
                    lines.extend(event_lines)
                response_text = "\n".join(lines)
            if result["truncated"]:
                response_text += "\nResults truncated; narrow the date range."
            return {
                "response": response_text,
                "events": events,
                "truncated": result["truncated"],
                "chat_cards": _calendar_chat_cards(
                    [_calendar_chat_row(event, action="list", status="found") for event in events[:_CHAT_CARD_LIMIT]]
                ),
                "exit_code": 0,
            }

        elif action == "create_event":
            summary = args.get("summary")
            # Accept the various names models like to use for the start
            # field: dtstart (canonical), start, start_time, when.
            dtstart_str = args.get("dtstart") or args.get("start") or args.get("start_time") or args.get("when")
            if not summary or not dtstart_str:
                return {"error": "summary and dtstart are required", "exit_code": 1}

            # Accept either an href OR a calendar name/short-id like "Main"
            # or "62e545d8" — saves the model from having to memorize hrefs
            # after a `list_calendars` call returned short prefixes.
            cal_href = args.get("calendar_href") or args.get("calendar")
            cal = None
            if cal_href and outside is None:
                cal = _calendar_query().filter(CalendarCal.id == cal_href).first()
                if not cal:
                    # Try by name (case-insensitive) or by short-id prefix
                    cal = _calendar_query().filter(CalendarCal.name.ilike(cal_href)).first()
                if not cal:
                    cal = _calendar_query().filter(CalendarCal.id.like(f"{cal_href}%")).first()
            if not cal and cal_href and local_calendar_only.get() and outside is None:
                return {
                    "error": "Lokaler Kalender nicht gefunden; verbundene Kalender sind nicht freigegeben.",
                    "exit_code": 1,
                }
            if not cal and outside is None:
                cal = _default_calendar()
            if getattr(cal, "read_only", False):
                return {"error": "This connected calendar is read-only", "exit_code": 1}

            all_day = bool(args.get("all_day", False))
            try:
                dtstart, dtstart_is_utc = (_parse_dt(dtstart_str), False) if all_day else _parse_event_dt(dtstart_str)
            except ValueError as e:
                return {"error": f"Could not parse dtstart {dtstart_str!r}: {e}", "exit_code": 1}
            dtend_raw = args.get("dtend") or args.get("end") or args.get("end_time")
            assumed_duration = False
            if dtend_raw:
                try:
                    dtend, dtend_is_utc = (_parse_dt(dtend_raw), False) if all_day else _parse_event_dt(dtend_raw)
                    dtstart_is_utc = dtstart_is_utc or dtend_is_utc
                except ValueError as e:
                    return {"error": f"Could not parse dtend {dtend_raw!r}: {e}", "exit_code": 1}
            else:
                # Support duration: "1h", "30m", "90min", "1hr30m"
                dur = (args.get("duration") or "").strip().lower()
                delta = None
                if dur:
                    import re as _re_d

                    h = _re_d.search(r'(\d+)\s*(?:h|hr|hours?)', dur)
                    m = _re_d.search(r'(\d+)\s*(?:m|min|minutes?)', dur)
                    secs = (int(h.group(1)) * 3600 if h else 0) + (int(m.group(1)) * 60 if m else 0)
                    if secs > 0:
                        delta = timedelta(seconds=secs)
                    elif local_calendar_only.get():
                        return {"error": "Die angegebene Dauer ist nicht verständlich.", "exit_code": 1}
                if delta is not None:
                    dtend = dtstart + delta
                elif all_day:
                    dtend = dtstart + timedelta(days=1)
                else:
                    dtend = dtstart + timedelta(hours=1)
                    assumed_duration = True

            if local_calendar_only.get() and args.get("rrule") and dtstart_is_utc and not all_day:
                from myai.engine.user_time import user_timezone

                dtstart = dtstart.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None)
                dtend = dtend.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None)
                dtstart_is_utc = False
            if all_day and dtend <= dtstart:
                # MyAI: all-day ends are exclusive (iCalendar); a single day given as end = start ends the next day.
                dtend = dtstart + timedelta(days=1)
            if local_calendar_only.get() and dtend <= dtstart:
                return {"error": "Das Terminende muss nach dem Beginn liegen.", "exit_code": 1}
            if outside is not None:
                db.close()
                return await stage_chat_event(
                    owner, outside, args, dtstart, dtend, all_day=all_day, is_utc=dtstart_is_utc
                )

            # Dedup: if a non-cancelled event with the same title + start time already
            # exists, return its UID instead of creating a fresh copy. Prevents the
            # email triage from multiplying events when several emails reference the
            # same meeting. Compare case-insensitively since LLM-extracted titles
            # can vary in capitalisation.
            from sqlalchemy import func as _func

            existing = (
                _event_query()
                .filter(
                    CalendarEvent.dtstart == dtstart,
                    CalendarEvent.status != "cancelled",
                    _func.lower(CalendarEvent.summary) == summary.lower(),
                )
                .first()
            )
            if existing is not None:
                reminder_note_id = None
                reminder_skipped_reason = None
                minutes_before = _reminder_minutes(args)
                if minutes_before is not None and not local_calendar_only.get():
                    reminder_note_id, reminder_skipped_reason = _create_calendar_reminder(
                        existing.summary or summary,
                        existing.location or "",
                        existing.dtstart,
                        existing.all_day,
                        minutes_before,
                        bool(existing.is_utc),
                    )
                    if reminder_note_id:
                        db.commit()
                reminder_text = ""
                if minutes_before is not None and local_calendar_only.get():
                    reminder_text = "; bestehender Termin unverändert; Erinnerung bei Bedarf am Termin ändern"
                elif minutes_before is not None:
                    reminder_text = (
                        f"; reminder set {minutes_before} min before"
                        if reminder_note_id
                        else f"; reminder not set ({reminder_skipped_reason or 'reminder time already passed'})"
                    )
                if local_calendar_only.get():
                    from myai.engine.user_time import user_timezone, get_user_tz_name

                    start = existing.dtstart
                    if existing.is_utc and not existing.all_day:
                        start = start.replace(tzinfo=timezone.utc).astimezone(user_timezone())
                    display_start = (
                        start.strftime("%d.%m.%Y") if existing.all_day else start.strftime("%d.%m.%Y um %H:%M")
                    )
                    zone_label = f" ({get_user_tz_name()})" if get_user_tz_name() and not existing.all_day else ""
                    response_text = (
                        f"Termin bereits vorhanden: '{summary}' am {display_start}{zone_label}{reminder_text}"
                    )
                else:
                    response_text = f"Event already exists: '{summary}' on {dtstart_str}{reminder_text}"
                return {
                    "response": response_text,
                    "uid": existing.uid,
                    "reminder_note_id": reminder_note_id,
                    "reminder_skipped_reason": reminder_skipped_reason,
                    "duplicate": True,
                    "chat_cards": _calendar_chat_cards(
                        [_calendar_chat_row(existing, action="reuse", status="already exists")]
                    ),
                    "exit_code": 0,
                }

            # Optional tag/category and importance — friendly aliases.
            event_type = (
                args.get("event_type") or args.get("tag") or args.get("category") or args.get("type") or ""
            ) or None
            importance = args.get("importance") or "normal"
            minutes_before = _reminder_minutes(args)
            event_description = _event_description(args, minutes_before)
            event_location = args.get("location", "") or ""
            missing_id = reserve_upload_references(
                get_upload_handler(),
                owner,
                event_description,
                event_location,
            )
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }

            uid = str(_uuid.uuid4())
            ev = CalendarEvent(
                uid=uid,
                calendar_id=cal.id,
                summary=summary,
                description=event_description,
                location=event_location,
                dtstart=dtstart,
                dtend=dtend,
                all_day=all_day,
                is_utc=dtstart_is_utc and not all_day,
                rrule=args.get("rrule", "") or "",
                event_type=event_type,
                importance=importance,
                reminder_minutes=minutes_before if local_calendar_only.get() else None,
                caldav_sync_pending="create" if cal.source == "caldav" else None,
            )
            db.add(ev)
            reminder_note_id = None
            reminder_skipped_reason = None
            if minutes_before is not None and not local_calendar_only.get():
                reminder_note_id, reminder_skipped_reason = _create_calendar_reminder(
                    summary,
                    args.get("location", "") or "",
                    dtstart,
                    all_day,
                    minutes_before,
                    dtstart_is_utc and not all_day,
                )
            db.commit()
            if cal.source == "caldav":
                await _push_caldav_event_after_commit(owner, uid, "create")
            elif cal.source in {"google", "microsoft"}:
                from myai.calendar_connectors import push_event

                pushed = await push_event(owner, uid, "create")
                if not pushed.get("ok"):
                    provisional = db.query(CalendarEvent).filter(CalendarEvent.uid == uid).first()
                    if provisional:
                        db.delete(provisional)
                    if reminder_note_id:
                        provisional_note = db.query(Note).filter(Note.id == reminder_note_id).first()
                        if provisional_note:
                            db.delete(provisional_note)
                    db.commit()
                    return {"error": pushed.get("error") or "Remote calendar create failed", "exit_code": 1}
            tag_blurb = f" [{event_type}]" if event_type else ""
            if local_calendar_only.get():
                reminder_blurb = (
                    f"; Erinnerung {minutes_before} Minuten vorher als Mitteilung, solange Erinnerungen eingeschaltet sind"
                    if minutes_before is not None
                    else ""
                )
            elif minutes_before is None:
                reminder_blurb = ""
            elif reminder_note_id:
                reminder_blurb = f" with reminder {minutes_before} min before"
            else:
                reminder_blurb = f" without reminder ({reminder_skipped_reason or 'reminder time already passed'})"
            # Return a clickable anchor so the agent can surface a link
            # that opens the calendar on that day. See the markdown
            # anchor convention ([Name](#event-<uid>)).
            if local_calendar_only.get():
                from myai.engine.user_time import user_timezone, get_user_tz_name

                def display(value):
                    return (
                        value.replace(tzinfo=timezone.utc).astimezone(user_timezone()).strftime("%Y-%m-%d %H:%M")
                        if ev.is_utc
                        else value.strftime("%Y-%m-%d %H:%M")
                    )

                assumption = " (Standarddauer: eine Stunde)" if assumed_duration else ""
                event_text = f"Termin erstellt: [{summary}](#event-{uid}){tag_blurb}: {display(dtstart)} bis {display(dtend)} ({get_user_tz_name() or 'lokal'}){assumption}{reminder_blurb}"
            else:
                event_text = f"Created event [{summary}](#event-{uid}){tag_blurb} on {dtstart_str}{reminder_blurb}"
            return {
                "response": event_text,
                "uid": uid,
                "anchor": f"[{summary}](#event-{uid})",
                "reminder_note_id": reminder_note_id,
                "reminder_skipped_reason": reminder_skipped_reason,
                "chat_cards": _calendar_chat_cards(
                    [
                        _calendar_chat_row(
                            ev,
                            action="create",
                            status="created",
                        )
                    ]
                ),
                "exit_code": 0,
            }

        elif action == "update_event":
            uid = args.get("uid")
            if not uid:
                return {"error": "uid is required", "exit_code": 1}
            try:
                base_uid = _resolve_base_uid(uid)
            except ValueError as e:
                return {"error": str(e), "exit_code": 1}
            ev = _event_query().filter(CalendarEvent.uid == base_uid).first()
            if not ev:
                return {"error": f"Event {uid} not found", "exit_code": 1}
            if local_calendar_only.get() and ev.rrule and args.get("scope") != "series":
                return {
                    "error": "Bitte angeben, ob die gesamte Terminserie geändert werden soll. Einzelne Serientermine können hier nicht geändert werden.",
                    "exit_code": 1,
                }
            if ev.calendar and getattr(ev.calendar, "read_only", False):
                return {"error": "This connected calendar is read-only", "exit_code": 1}
            original = {
                key: getattr(ev, key)
                for key in (
                    "summary",
                    "description",
                    "location",
                    "dtstart",
                    "dtend",
                    "all_day",
                    "is_utc",
                    "rrule",
                    "event_type",
                    "importance",
                    "reminder_minutes",
                )
            }
            missing_id = reserve_upload_references(
                get_upload_handler(),
                owner,
                args.get("description"),
                args.get("location"),
            )
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }
            if args.get("summary") is not None:
                ev.summary = args["summary"]
            if args.get("description") is not None:
                ev.description = args["description"]
            if args.get("location") is not None:
                ev.location = args["location"]
            if args.get("dtstart") is not None:
                # Anchor naive/natural-language input to the USER's timezone and
                # refresh is_utc, exactly like create_event. Parsing with the
                # raw server-local _parse_dt here (and never touching is_utc)
                # silently shifted an updated event by the user's UTC offset.
                _eff_all_day = args["all_day"] if args.get("all_day") is not None else ev.all_day
                ev.dtstart, _su = (
                    (_parse_dt(args["dtstart"]), False) if _eff_all_day else _parse_event_dt(args["dtstart"])
                )
                ev.is_utc = bool(_su and not _eff_all_day)
            if args.get("dtend") is not None:
                _eff_all_day = args.get("all_day") if args.get("all_day") is not None else ev.all_day
                ev.dtend, _eu = (_parse_dt(args["dtend"]), False) if _eff_all_day else _parse_event_dt(args["dtend"])
                if local_calendar_only.get() and _eu and not ev.is_utc:
                    from myai.engine.user_time import user_timezone

                    ev.dtend = ev.dtend.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None)
            elif local_calendar_only.get() and args.get("dtstart") is not None:
                ev.dtend = ev.dtstart + (original["dtend"] - original["dtstart"])
            if args.get("all_day") is not None:
                ev.all_day = args["all_day"]
            # Tag/category + importance updates (any of these aliases).
            _tag = args.get("event_type") or args.get("tag") or args.get("category") or args.get("type")
            if _tag is not None:
                ev.event_type = _tag or None
            if args.get("importance") is not None:
                ev.importance = args["importance"]
            if local_calendar_only.get() and "reminder_minutes" in args:
                ev.reminder_minutes = args["reminder_minutes"]
            if args.get("rrule") is not None:
                ev.rrule = args.get("rrule") or ""
            elif str(args.get("repeat") or "").strip().lower() in {"none", "no", "off", "false", "single"}:
                ev.rrule = ""
            if local_calendar_only.get() and ev.rrule and ev.is_utc and not ev.all_day:
                from myai.engine.user_time import user_timezone

                ev.dtstart = ev.dtstart.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None)
                ev.dtend = ev.dtend.replace(tzinfo=timezone.utc).astimezone(user_timezone()).replace(tzinfo=None)
                ev.is_utc = False
            if ev.all_day and ev.dtend <= ev.dtstart:
                ev.dtend = ev.dtstart + timedelta(days=1)
            if local_calendar_only.get() and ev.dtend <= ev.dtstart:
                return {"error": "Das Terminende muss nach dem Beginn liegen.", "exit_code": 1}
            is_caldav = ev.calendar and ev.calendar.source == "caldav"
            is_cloud = ev.calendar and ev.calendar.source in {"google", "microsoft"}
            if is_caldav:
                ev.caldav_sync_pending = "update"
            db.commit()
            if is_caldav:
                await _push_caldav_event_after_commit(owner, base_uid, "update")
            elif is_cloud:
                from myai.calendar_connectors import push_event

                pushed = await push_event(owner, base_uid, "update")
                if not pushed.get("ok"):
                    for key, value in original.items():
                        setattr(ev, key, value)
                    db.commit()
                    return {"error": pushed.get("error") or "Remote calendar update failed", "exit_code": 1}
            reminder_notice = (
                "; Erinnerung als Mitteilung, solange Erinnerungen eingeschaltet sind"
                if local_calendar_only.get() and "reminder_minutes" in args and args["reminder_minutes"] is not None
                else ""
            )
            return {
                "response": f"Updated event {uid}{reminder_notice}",
                "chat_cards": _calendar_chat_cards([_calendar_chat_row(ev, action="update", status="updated")]),
                "exit_code": 0,
            }

        elif action == "delete_event":
            uid = args.get("uid")
            if not uid:
                return {"error": "uid is required", "exit_code": 1}
            try:
                base_uid = _resolve_base_uid(uid)
            except ValueError as e:
                return {"error": str(e), "exit_code": 1}
            ev = _event_query().filter(CalendarEvent.uid == base_uid).first()
            if not ev:
                return {"error": f"Event {uid} not found", "exit_code": 1}
            if local_calendar_only.get() and ev.rrule:
                scope = args.get("scope")
                if scope not in {"occurrence", "series"}:
                    return {
                        "error": "Bitte angeben, ob nur dieser Termin oder die ganze Serie gelöscht werden soll.",
                        "exit_code": 1,
                    }
                if scope == "occurrence":
                    key = _occurrence_exdate_key(uid, ev) if "::" in uid else None
                    if not key:
                        return {
                            "error": "Für einen einzelnen Serientermin wird dessen vollständige Termin-ID benötigt.",
                            "exit_code": 1,
                        }
                    exdates = _recurrence_exdates(ev)
                    if key not in exdates:
                        exdates.append(key)
                    ev.recurrence_exdates = json.dumps(sorted(exdates))
                    db.commit()
                    return {"response": f"Deleted occurrence {uid}", "exit_code": 0}
            if ev.calendar and getattr(ev.calendar, "read_only", False):
                return {"error": "This connected calendar is read-only", "exit_code": 1}
            is_caldav = ev.calendar and ev.calendar.source == "caldav" and ev.remote_href
            is_cloud = ev.calendar and ev.calendar.source in {"google", "microsoft"}
            if is_caldav:
                _record_caldav_delete_tombstone(db, ev, owner)
            elif is_cloud:
                from myai.calendar_connectors import delete_remote_event

                deleted = await delete_remote_event(owner, ev)
                if not deleted.get("ok"):
                    return {"error": deleted.get("error") or "Remote calendar delete failed", "exit_code": 1}
            card_row = _calendar_chat_row(ev, action="delete", status="deleted")
            db.delete(ev)
            db.commit()
            if is_caldav:
                await _push_caldav_event_after_commit(owner, base_uid, "delete")
            return {
                "response": f"Deleted event {uid}",
                "chat_cards": _calendar_chat_cards([card_row]),
                "exit_code": 0,
            }

        elif action == "respond_event":
            uid = args.get("uid")
            response_status = args.get("response") or args.get("response_status")
            if not uid or not response_status:
                return {"error": "uid and response are required", "exit_code": 1}
            try:
                base_uid = _resolve_base_uid(uid)
            except ValueError as e:
                return {"error": str(e), "exit_code": 1}
            from myai.calendar_connectors import respond_to_event

            responded = await respond_to_event(owner, base_uid, response_status)
            if not responded.get("ok"):
                return {"error": responded.get("error") or "Could not send RSVP", "exit_code": 1}
            return {
                "response": f"Sent calendar response: {responded.get('response_status', response_status)}",
                "response_status": responded.get("response_status", response_status),
                "exit_code": 0,
            }

        else:
            return {
                "error": f"Unknown action: {action}. Use list_events, create_event, update_event, delete_event, respond_event, list_calendars",
                "exit_code": 1,
            }

    except Exception as e:
        db.rollback()
        logger.error(f"manage_calendar error: {e}")
        return {"error": str(e), "exit_code": 1}
    finally:
        db.close()
