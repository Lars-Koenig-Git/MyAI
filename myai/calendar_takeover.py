"""„Ganz in MyAI übernehmen“: every appointment of a connected calendar becomes the person's own, series included.

Only reading at the provider; the connection stays until the person ends it. Unlike the regular reading there is no
window of dates, and series arrive as series (`own_calendar`)."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from urllib.parse import quote

from fastapi import HTTPException
import httpx

from myai import calendar_connectors as connectors, ics_feed
from myai.base.database import CalendarCal, CalendarEvent, ProjectEvent
from myai.own_calendar import TooManyEvents, only_busy, own_events, person_zone, report, store

# A Microsoft sign-in hands out series in a form of its own; there the way is the published calendar address.
PROVIDERS = {"ics", "caldav", "google"}
_FAILED = "Der Kalender konnte gerade nicht ganz gelesen werden. Es wurde nichts übernommen. Bitte später noch einmal."


def _google_time(value):
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    if value.get("date"):
        return date.fromisoformat(value["date"])
    moment = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
    try:
        zone = ZoneInfo(value.get("timeZone") or "")
    except (ZoneInfoNotFoundError, ValueError, OSError):  # none, or „GMT+02:00“: then the offset of the time counts
        if moment.tzinfo is None:
            raise ValueError("Missing event timezone") from None
        return moment.astimezone(timezone.utc)
    return moment.astimezone(zone) if moment.tzinfo else moment.replace(tzinfo=zone)


def _google_event(raw, defaults):
    """One appointment of Google's list as the VEVENT it stands for (series, moved and cancelled dates alike)."""
    from icalendar import Alarm, Event, vCalAddress, vText

    event = Event()
    event.add("uid", raw.get("recurringEventId") or raw["id"])
    event.add("summary", raw.get("summary") or "")
    if raw.get("status") == "cancelled":
        event.add("status", "CANCELLED")
    if raw.get("recurringEventId"):
        event.add("recurrence-id", _google_time(raw["originalStartTime"]))
    start = _google_time(raw.get("start") or raw["originalStartTime"])
    event.add("dtstart", start)
    if raw.get("end"):
        event.add("dtend", _google_time(raw["end"]))
    event.add("description", raw.get("description") or "")
    event.add("location", raw.get("location") or "")
    if raw.get("hangoutLink"):
        event.add("x-google-conference", raw["hangoutLink"])
    for guest in raw.get("attendees") or []:
        address = vCalAddress(f"mailto:{guest.get('email', '')}")
        if guest.get("displayName"):
            address.params["CN"] = vText(guest["displayName"])
        event.add("attendee", address, encode=0)
    reminders = raw.get("reminders") or {}
    if not isinstance(start, datetime):
        defaults = []  # Google does not say what its default for whole days is; the one for hours would ring at night
    for reminder in defaults if reminders.get("useDefault") else reminders.get("overrides") or []:
        if reminder.get("method") == "popup" and type(reminder.get("minutes")) is int:
            alarm = Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("trigger", timedelta(minutes=-reminder["minutes"]))
            event.add_component(alarm)
    return event, [line for line in raw.get("recurrence") or [] if isinstance(line, str)]


def google_calendar(items, defaults):
    """Google's list of appointments (series unresolved) as an iCalendar text."""
    from icalendar import Calendar, Event

    lines = []
    for raw in items:
        if raw.get("status") == "cancelled" and not raw.get("recurringEventId"):
            continue
        try:
            event, recurrence = _google_event(raw, defaults)
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            # Left out and counted by its title: a VEVENT without a start is what `own_events` reports.
            title = "".join(char for char in str(raw.get("summary") or "") if char.isprintable())
            event, recurrence = Event(), []
            event.add("uid", f"unlesbar-{raw.get('id', '')}")
            event.add("summary", title)
        text = event.to_ical().decode()
        # Google's own RRULE/EXDATE/RDATE lines, one property each.
        extra = "".join(line.replace("\r", "").replace("\n", "") + "\r\n" for line in recurrence)
        lines.append(text.replace("BEGIN:VEVENT\r\n", "BEGIN:VEVENT\r\n" + extra, 1))
    calendar = Calendar()
    calendar.add("version", "2.0")
    calendar.add("prodid", "-//MyAI//DE")
    whole = calendar.to_ical().decode()
    return ics_feed.parse(whole.replace("END:VCALENDAR", "".join(lines) + "END:VCALENDAR").encode())


async def _google(owner, account_id, wanted):
    client = connectors.CalendarReadClient("google")
    credentials = await connectors._access_token(
        account_id, owner, token_client=connectors.CalendarTokenClient("google"), require_enabled=False
    )
    if not credentials:
        raise HTTPException(409, "Bitte das Kalenderkonto erneut verbinden.")
    headers = {"Authorization": f"Bearer {credentials[1]}", "Accept": "application/json"}
    budget = {"bytes": 0}
    catalog = await connectors._list_remote_calendars(client, "google", headers, budget=budget)
    found = {}
    for remote_id in wanted:
        items = await connectors._get_all(
            client,
            f"https://www.googleapis.com/calendar/v3/calendars/{quote(remote_id, safe='')}/events",
            headers,
            # Series unresolved; their cancelled dates come along only when deleted ones are asked for.
            {"singleEvents": "false", "showDeleted": "true", "maxResults": 2500},
            budget=budget,
        )
        defaults = catalog[remote_id].get("defaultReminders") or []
        found[remote_id] = [await asyncio.to_thread(google_calendar, items, defaults)]
    return found


async def _read(owner, account_id, provider, credential, wanted):
    """{remote calendar id: [parsed calendars]}, everything the provider gives out."""
    if provider == "ics":
        (url,) = json.loads(credential)
        return {remote_id: [(await ics_feed.fetch(url)).calendar] for remote_id in wanted}
    if provider == "caldav":
        client = connectors._caldav_client(credential)
        catalog = await client.calendars()
        return {remote_id: await client.everything(catalog[remote_id]) for remote_id in wanted}
    return await _google(owner, account_id, wanted)


def _day_or_moment(text):
    """The name of a single date of a series, whatever zone it is written in."""
    if len(text) == 10:
        return text.replace("-", "")
    moment = datetime.fromisoformat(text)
    return (moment.astimezone(timezone.utc) if moment.tzinfo else moment).strftime("%Y%m%dT%H%M%S")


def _own_copy(provider, remote_id, uids):
    """The uid of the person's own appointment that stands for the connected copy `remote_id`, else None."""
    if provider == "google":
        if single := uids.get(f"{len(remote_id)}:{remote_id}:"):
            return single
        series, _, stamp = remote_id.rpartition("_")
        prefix, stamp = f"{len(series)}:{series}:", stamp.rstrip("Z")
    else:
        if remote_id in uids:
            return uids[remote_id]
        length, _, rest = remote_id.partition(":")
        series = rest[: int(length)] if length.isdigit() else ""
        prefix, stamp = f"{len(series)}:{series}:", rest[len(series) + 1 :]
        stamp = _day_or_moment(stamp) if stamp else ""
    for key, uid in uids.items():
        part = key[len(prefix) :].partition("@")[0]
        if key.startswith(prefix) and part not in ("", "serie") and _day_or_moment(part) == stamp:
            return uid
    return uids.get(prefix + "serie")


def _keep_filings(db, owner, provider, source_id, uids):
    """An appointment filed in a project stays filed: its own copy (for a series: the series) takes the place.
    Returns how many could not be matched."""
    filed = (
        db.query(ProjectEvent, CalendarEvent)
        .join(CalendarEvent, CalendarEvent.uid == ProjectEvent.event_uid)
        .filter(ProjectEvent.owner == owner, CalendarEvent.calendar_id == source_id)
        .all()
    )
    lost = 0
    for filing, copy in filed:
        own = _own_copy(provider, copy.remote_id or "", uids)
        if own is None:
            lost += 1
        elif db.get(ProjectEvent, own) is None:
            db.add(ProjectEvent(event_uid=own, owner=owner, project_id=filing.project_id))
            db.flush()
    return lost


def _store(owner, account_id, provider, sources, found):
    answers = []
    with connectors.SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = connectors._managed_account(db, owner, account_id)
        still = {row.id for row in connectors._calendar_copies(db, account)}
        if not {source[0] for source in sources} <= still:
            raise HTTPException(409, "Das Kalenderkonto wurde geändert. Bitte noch einmal versuchen.")
        for source_id, remote_id, name, color in sources:
            # The same calendar taken over once more meets its own copy, on every device of the person.
            target_id = "own-" + hashlib.sha256(json.dumps([owner, source_id]).encode()).hexdigest()[:32]
            target = db.get(CalendarCal, target_id)
            if target is None:
                target = CalendarCal(id=target_id, owner=owner, name=name, color=color, source="local")
                db.add(target)
                db.flush()
            stored = store(db, owner, target, found[remote_id])
            unfiled = _keep_filings(db, owner, provider, source_id, stored.uids)
            answers.append(
                {
                    "calendar": target.name,
                    "calendar_id": target_id,
                    **report(found[remote_id], stored),
                    "gone": sorted(set(stored.gone))[:20],
                    "gone_count": len(stored.gone),
                    "unfiled": unfiled,
                }
            )
        db.commit()
    return answers


async def take_over(owner, account_id, zone="", untitled=False):
    """Copy all selected calendars of a connected account into calendars of the person's own. A calendar shared without
    titles is only copied when the person wants it so (`untitled`): afterwards the titles could not be added."""
    owner = connectors.calendar_owner(owner)
    with connectors.SessionLocal() as db:
        account = connectors._managed_account(db, owner, account_id)
        provider, credential = account.provider, account.oauth_access_token
        sources = [
            (row.id, row.remote_id, row.name, row.color) for row in connectors._calendar_copies(db, account).all()
        ]
    if provider not in PROVIDERS:
        raise HTTPException(409, "Dieses Konto lässt sich nicht übernehmen. Verbinde den Kalender über seine Adresse.")
    if not sources:
        raise HTTPException(409, "Wähle zuerst aus, welche Kalender dazugehören.")
    here = person_zone(zone)
    try:
        read = await _read(owner, account_id, provider, credential, [source[1] for source in sources])
        found = {
            remote_id: await asyncio.to_thread(own_events, calendars, here) for remote_id, calendars in read.items()
        }
    except ics_feed.IcsError as error:
        raise HTTPException(422, str(error)) from None
    except (httpx.HTTPError, OSError, ValueError, KeyError):
        raise HTTPException(502, _FAILED) from None
    if not untitled and any(only_busy(result) for result in found.values()):
        return {"ok": False, "untitled": True, "calendars": []}
    try:
        calendars = await asyncio.to_thread(_store, owner, account_id, provider, sources, found)
    except TooManyEvents as error:
        raise HTTPException(413, str(error)) from None
    return {"ok": True, "calendars": calendars}
