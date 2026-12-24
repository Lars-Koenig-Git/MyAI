"""Appointments that become the person's own: from a calendar file or from a connected calendar taken over for good.

A series stays a series. MyAI keeps one rule, a list of left-out dates and single appointments for moved ones (the
same shape „Nur dieser Termin“ leaves behind). What the source really means (left out, moved, added or foreign-zone
dates) is worked out by `recurring_ical_events`; whatever MyAI's rule says differently is corrected date by date."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import islice
import json
from time import monotonic
import uuid

from dateutil.rrule import rrulestr

from myai.caldav_read import event_fields
from myai.engine.upload_limits import OWN_EVENTS_MAX
from myai.ics_feed import IcsError, _checked, _COMPUTE_SECONDS

# How far ahead a series is compared with its source; an endless rule simply goes on after that.
_YEARS_AHEAD = 5
# A series MyAI's rule cannot express is kept as single appointments this far ahead.
_SINGLE_YEARS_AHEAD = 2
_MAX_EXDATES = 900
_MAX_SINGLES = 2000
_MAX_REMINDER = 10080
_LATER_DATES = 400  # beyond the compared years, looked at for a clock that no longer fits
_LINKS = ("X-GOOGLE-CONFERENCE", "X-MICROSOFT-SKYPETEAMSMEETINGURL", "URL")


def person_zone(name=""):
    """The zone of the page that asks; without one the zone of this device, with its clock changes."""
    from dateutil.tz import tzlocal

    from myai.engine.user_time import resolve_user_timezone

    try:
        return resolve_user_timezone(name)
    except (ValueError, OSError, KeyError):  # an unknown zone is a KeyError
        return tzlocal()


@dataclass
class OwnEvents:
    events: list = field(default_factory=list)  # {"key", "group", **columns of CalendarEvent}
    left_out: list = field(default_factory=list)  # titles of appointments that could not be read
    shortened: list = field(default_factory=list)  # titles of series that end after some years, unlike at the source
    partial: set = field(default_factory=set)  # their groups
    silent: int = 0  # coming appointments whose reminder MyAI cannot ring


def _text(value, limit):
    return "".join(char for char in str(value) if char in "\n\r\t" or ord(char) >= 32)[:limit]


def _title(comp):
    return _text(comp.get("summary", ""), 120).strip() or "Ohne Titel"


def _many(value):
    return value if isinstance(value, list) else [] if value is None else [value]


def _alarms(comp):
    alarms = [(alarm, alarm.get("trigger")) for alarm in comp.walk("VALARM")]
    return [
        trigger
        for alarm, trigger in alarms
        if str(alarm.get("action", "")).upper() != "NONE" and getattr(trigger, "dt", None) is not None
    ]


def _reminder(comp, start, end):
    """Minutes before the start; MyAI rings once, so the alarm closest to the start counts, a week ahead at most."""
    minutes = []
    for trigger in _alarms(comp):
        value = trigger.dt
        if isinstance(value, datetime):
            begin = comp.decoded("dtstart")
            if value.tzinfo is None or not isinstance(begin, datetime) or begin.tzinfo is None:
                continue
            lead = begin - value
        else:
            lead = -value - (end - start if trigger.params.get("RELATED", "").upper() == "END" else timedelta(0))
        lead = round(lead.total_seconds() / 60)
        if lead >= 0:
            minutes.append(min(lead, _MAX_REMINDER))
    return min(minutes, default=None)


def _fields(comp):
    """What MyAI stores of one single date. Guests and a meeting link go into the notes: an own appointment has no
    guests of its own, nobody is invited by it."""
    values = event_fields(comp)
    notes = [_text(values["description"], 17500).strip()]
    for name in _LINKS:
        link = _text(comp.get(name, ""), 500).strip()
        if link.startswith("https://") and link not in notes[0] and link not in str(comp.get("location", "")):
            notes.append(f"Link: {link}")
            break
    guests = [
        _text(guest.params.get("CN") or str(guest).removeprefix("mailto:").removeprefix("MAILTO:"), 80).strip()
        for guest in _many(comp.get("attendee"))
    ]
    guests = [guest for guest in guests if guest]
    if guests:
        more = f" und {len(guests) - 20} weitere" if len(guests) > 20 else ""
        notes.append(f"Teilnehmer: {', '.join(guests[:20])}{more}")
    return {
        "summary": _text(comp.get("summary", ""), 1000),
        "description": "\n\n".join(note for note in notes if note),
        "location": _text(comp.get("location", ""), 1000),
        "dtstart": values["dtstart"],
        "dtend": values["dtend"],
        "all_day": values["all_day"],
        "is_utc": values["is_utc"],
        "rrule": "",
        "recurrence_exdates": "",
        "reminder_minutes": _reminder(comp, values["dtstart"], values["dtend"]),
    }


def _mute(comp, fields):
    """The source rings for this appointment, MyAI cannot."""
    return bool(_alarms(comp)) and fields["reminder_minutes"] is None


class _Frame:
    """How a series is stored: whole days, the clock on the wall (like series made in MyAI) or UTC."""

    def __init__(self, kind, zone):
        self.kind, self.zone = kind, zone

    def store(self, instant):
        if self.kind != "wall":
            return instant
        return instant.replace(tzinfo=timezone.utc).astimezone(self.zone).replace(tzinfo=None)

    def instant(self, stored):
        if self.kind != "wall":
            return stored
        return stored.replace(tzinfo=self.zone).astimezone(timezone.utc).replace(tzinfo=None)

    def key(self, stored):
        return stored.strftime("%Y-%m-%d" if self.kind == "day" else "%Y-%m-%dT%H:%M")

    def until(self, value):
        if self.kind == "day":
            return value.strftime("%Y%m%d")
        if not isinstance(value, datetime):
            return value.strftime("%Y%m%dT235959")
        if value.tzinfo is None:
            return value.strftime("%Y%m%dT%H%M%S")
        return self.store(value.astimezone(timezone.utc).replace(tzinfo=None)).strftime("%Y%m%dT%H%M%S")

    def rule(self, comp):
        parts = []
        for part in comp["rrule"].to_ical().decode().split(";"):
            if part.upper().startswith("UNTIL="):
                until = _many(comp["rrule"].get("UNTIL"))[0]
                part = "UNTIL=" + self.until(until) + ("Z" if self.kind == "utc" else "")
            parts.append(part)
        return ";".join(parts)


def _floating(fields, zone):
    """A time without a zone means the person's clock; compared as an instant like every other."""
    if fields["all_day"] or fields["is_utc"]:
        return fields["dtstart"], fields["dtend"]
    wall = _Frame("wall", zone)
    return wall.instant(fields["dtstart"]), wall.instant(fields["dtend"])


_CONTENT = ("summary", "description", "location", "reminder_minutes")


def _rule_dates(rule, start, last):
    dates = []
    for value in rrulestr(rule, dtstart=start):
        if value > last:
            break
        dates.append(value)
    return dates


def _series(master, dates, zone, horizon):
    """(the series, its single dates, whether it ends early) in the form that needs the fewest corrections, or None."""
    base = _fields(master)
    begin, end = _floating(base, zone)
    best = None
    source = None if base["all_day"] else master.decoded("dtstart").tzinfo
    # Days the source itself leaves out say nothing about later ones.
    named = {value.dt.strftime("%Y-%m-%d") for listed in _many(master.get("exdate")) for value in listed.dts}
    kinds = ["day"] if base["all_day"] else ["wall", "utc"] if base["is_utc"] else ["wall"]
    for kind in kinds:
        frame = _Frame(kind, zone)
        start, finish = frame.store(begin), frame.store(end)
        rule = frame.rule(master)
        planned = _rule_dates(rule.replace("Z", "") if kind == "utc" else rule, start, frame.store(horizon))
        length = finish - start
        wanted = {}
        for index, (first, last, fields, _) in enumerate(dates):
            if fields is None or all(fields[name] == base[name] for name in _CONTENT):
                wanted[(first, last)] = index
        exdates, covered = [], set()
        for value in planned:
            index = wanted.get((frame.instant(value), frame.instant(value + length)))
            if index is None:
                exdates.append(frame.key(value))
            else:
                covered.add(index)
        singles = [index for index in range(len(dates)) if index not in covered]
        if covered and len(exdates) <= _MAX_EXDATES and (best is None or len(exdates) + len(singles) < best[0]):
            # Another clock or a series changed from some day on: MyAI's rule needs corrections to the end. Beyond the
            # compared years it would go on with wrong times, so it ends there.
            limit = frame.store(horizon)
            later = list(islice(rrulestr(rule.replace("Z", ""), dtstart=start).xafter(limit), _LATER_DATES))
            late = frame.key(limit - timedelta(days=366))
            wrong = any(day > late and day[:10] not in named for day in exdates)
            if source:  # the clock over there on every later date
                clock = master.decoded("dtstart").time()
                there = (frame.instant(value).replace(tzinfo=timezone.utc).astimezone(source) for value in later)
                wrong = wrong or any(moment.time() != clock for moment in there)
            cut = bool(wrong and later)
            if cut:
                kept = [part for part in rule.split(";") if not part.upper().startswith(("UNTIL=", "COUNT="))]
                last_day = limit.strftime("%Y%m%d" if kind == "day" else "%Y%m%dT%H%M%S")
                rule = ";".join([*kept, "UNTIL=" + last_day + ("Z" if kind == "utc" else "")])
            series = {
                **base,
                "dtstart": start,
                "dtend": finish,
                "is_utc": kind == "utc",
                "rrule": rule,
                "recurrence_exdates": json.dumps(sorted(set(exdates))) if exdates else "",
            }
            best = (len(exdates) + len(singles), series, singles, cut)
    return best and best[1:]


def _source_dates(master, others, zone, horizon):
    """[(start, end, fields or None for „as the series“, name)] of a series as its source means it, or None when only
    `recurring_ical_events` can tell. A plain rule is worked out here: many times faster, years of dates each."""
    start = master.decoded("dtstart")
    timed = isinstance(start, datetime)
    source = start.tzinfo if timed else None
    if (
        master.get("rdate")
        or master.get("exrule")
        or len(_many(master["rrule"])) != 1
        or any("RANGE" in comp["recurrence-id"].params for comp in others)
    ):
        return None

    def wall(value):  # the clock of the series' own zone
        if not isinstance(value, datetime):
            return datetime(value.year, value.month, value.day)
        return (value.astimezone(source) if source and value.tzinfo else value).replace(tzinfo=None)

    def instant(value):
        if not timed:
            return value
        return value.replace(tzinfo=source or zone).astimezone(timezone.utc).replace(tzinfo=None)

    first = wall(start)
    parts = []
    for part in master["rrule"].to_ical().decode().split(";"):
        if part.upper().startswith("UNTIL="):
            until = _many(master["rrule"].get("UNTIL"))[0]
            last = (
                wall(until)
                if isinstance(until, datetime) or not timed
                else wall(until) + timedelta(hours=24, seconds=-1)
            )
            part = f"UNTIL={last:%Y%m%dT%H%M%S}"
        parts.append(part)
    planned = []
    for value in rrulestr(";".join(parts), dtstart=first):
        if instant(value) > horizon:
            break
        planned.append(value)
    if not planned or planned[0] != first:
        return None  # the first appointment is not part of its own rule
    if "dtend" in master:
        length = wall(master.decoded("dtend")) - first
    else:
        length = master.decoded("duration", None) or (timedelta(hours=1) if timed else timedelta(days=1))
    if length <= timedelta(0):
        return None
    out_days, out = set(), set()
    for listed in _many(master.get("exdate")):
        for value in listed.dts:
            if timed and not isinstance(value.dt, datetime):
                out_days.add(value.dt)
            else:
                out.add(wall(value.dt))
    for comp in others:
        named = comp.decoded("recurrence-id")
        if timed and not isinstance(named, datetime):
            out_days.add(named)
        else:
            out.add(wall(named))
    dates = [
        (instant(value), instant(value + length), None, value.isoformat())
        for value in planned
        if value not in out and value.date() not in out_days
    ]
    if str(master.get("status", "")).upper() == "CANCELLED":
        dates = []  # called off as a whole; only dates that were confirmed on their own remain
    for comp in others:
        if str(comp.get("status", "")).upper() != "CANCELLED":
            fields = _fields(comp)
            dates.append((*_floating(fields, zone), fields, comp.decoded("recurrence-id").isoformat()))
    return dates


def _resolved_dates(zones, comps, zone, horizon):
    """The same through `recurring_ical_events`, for every other kind of series."""
    from icalendar import Calendar
    import recurring_ical_events

    whole = Calendar()
    for part in (*zones, *comps):
        whole.add_component(part)
    first = min(_floating(_fields(comp), zone)[0] for comp in comps) - timedelta(days=2)
    dates = []
    for comp in recurring_ical_events.of(whole).between(first, horizon):
        if str(comp.get("status", "")).upper() != "CANCELLED":
            fields = _fields(comp)
            named = comp.get("recurrence-id")
            name = named.dt.isoformat() if named else fields["dtstart"].isoformat()
            dates.append((*_floating(fields, zone), fields, name))
    return dates


def _version(comp):
    """(name of the single date, how new this version is); ValueError when the appointment says it twice."""
    named, sequence, changed = comp.get("recurrence-id"), comp.get("sequence"), comp.get("last-modified")
    if any(isinstance(value, list) for value in (named, sequence, changed)):
        raise ValueError("version")
    return named.dt.isoformat() if named else "", (int(sequence or 0), changed.to_ical() if changed else b"")


def _versions(comps):
    """The valid state of the appointments with one uid, as lists: of several versions of the same date the newest
    counts. Different appointments that wrongly share a uid each get a list of their own."""

    dates = {}
    for comp in comps:
        dates.setdefault(_version(comp)[0], []).append(comp)
    masters, moved = [], []
    for name, same in dates.items():
        newest = max(_version(comp)[1] for comp in same)
        same = list({comp.to_ical(): comp for comp in same if _version(comp)[1] == newest}.values())
        if name:
            moved.append(same[-1])
        else:
            masters = same
    return [[*masters[:1], *moved], *([comp] for comp in masters[1:])]


def own_events(calendars, zone, now=None):
    """OwnEvents of parsed calendars (`ics_feed.parse`). A broken appointment is left out and named, the rest stays."""
    now = now or datetime.now(timezone.utc)
    horizon = now + timedelta(days=366 * _YEARS_AHEAD)
    deadline = monotonic() + _COMPUTE_SECONDS
    result = OwnEvents()
    groups = {}
    for calendar in calendars:
        if calendar is None:
            result.left_out.append("Ohne Titel")
            continue
        zones = list(calendar.walk("VTIMEZONE"))
        for comp in calendar.walk("VEVENT"):
            if not str(comp.get("uid", "")).strip():
                comp.pop("dtstamp", None)
                comp.pop("uid", None)
                comp.add("uid", "ohne-" + hashlib.sha256(comp.to_ical()).hexdigest())
            try:
                _checked(comp, horizon)
                _version(comp)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                result.left_out.append(_title(comp))
                continue
            groups.setdefault(str(comp["uid"]).strip(), (zones, []))[1].append(comp)

    def add(uid, part, fields):
        key = f"{len(uid)}:{uid}:{part}"
        if key in keys:  # every later date of „this and all following“ carries the name of the first
            key += "@" + fields["dtstart"].isoformat()
        if key in keys:
            result.left_out.append(fields["summary"][:120].strip() or "Ohne Titel")
            return
        keys.add(key)
        result.events.append({"key": key, "group": uid, **fields})
        if len(result.events) > OWN_EVENTS_MAX:
            raise IcsError(
                f"Dieser Kalender hat zu viele Termine. MyAI fasst höchstens {OWN_EVENTS_MAX} eigene. "
                "Es wurde nichts übernommen."
            )

    keys = set()
    today = now.replace(tzinfo=None)
    series_of = [
        (uid if not number else f"{uid}#{number}", zones, version)
        for uid, (zones, comps) in groups.items()
        for number, version in enumerate(_versions(comps))
    ]
    for uid, zones, comps in series_of:
        if monotonic() > deadline:
            raise IcsError("Dieser Kalender ist zu aufwendig zu lesen.")
        masters = [comp for comp in comps if comp.get("recurrence-id") is None]
        try:
            if not any(comp.get("rrule") or comp.get("rdate") for comp in comps):
                for comp in comps:
                    if str(comp.get("status", "")).upper() != "CANCELLED":
                        fields = _fields(comp)
                        add(uid, _version(comp)[0], fields)
                        result.silent += fields["dtend"] >= today and _mute(comp, fields)
                continue
            last = horizon.replace(tzinfo=None)
            one_rule = len(masters) == 1 and bool(masters[0].get("rrule"))
            others = [comp for comp in comps if comp.get("recurrence-id") is not None]
            dates = _source_dates(masters[0], others, zone, last) if one_rule else None
            if dates is None:
                dates = _resolved_dates(zones, comps, zone, last)
            if not dates:  # every date was left out at the source, or it begins years after the compared ones
                if masters and _fields(masters[0])["dtstart"] > last:
                    result.left_out.append(_title(masters[0]))
                continue
            if any(date[1] >= today for date in dates):
                result.silent += _mute(comps[0], _fields(comps[0]))
            one_rule = one_rule and len(_many(masters[0]["rrule"])) == 1
            found = _series(masters[0], dates, zone, last) if one_rule else None
            if found:
                series, singles, cut = found
                add(uid, "serie", series)
                if cut:
                    result.shortened.append(_title(masters[0]))
                    result.partial.add(uid)
            else:
                until = (now + timedelta(days=366 * _SINGLE_YEARS_AHEAD)).replace(tzinfo=None)
                singles = [index for index, date in enumerate(dates) if date[0] <= until]
                if len(singles) > _MAX_SINGLES:
                    result.left_out.append(_title(comps[0]))
                    continue
                if len(singles) < len(dates):
                    result.shortened.append(_title(comps[0]))
                    result.partial.add(uid)
            for index in singles:
                begin, end, fields, name = dates[index]
                if fields is None:
                    fields = {**_fields(masters[0]), "dtstart": begin, "dtend": end}
                    fields["is_utc"] = not fields["all_day"]
                add(uid, name, fields)
        except IcsError:
            raise
        except Exception:
            result.left_out.append(_title(comps[0]))
    return result


# What calendars write instead of a title when only the times are shared.
_STATES = {
    *("", "beschäftigt", "gebucht", "mit vorbehalt", "vorläufig", "frei", "abwesend", "außer haus"),
    *("an einem anderen ort tätig", "arbeitet an einem anderen ort", "arbeitet woanders", "privat", "privater termin"),
    *("busy", "tentative", "free", "away", "out of office", "working elsewhere", "private", "private appointment"),
}


def only_busy(result):
    """The provider passed on no titles („Beschäftigt“ everywhere): the person shared the calendar without details."""
    titles = {event["summary"].strip().lower() for event in result.events}
    return bool(titles) and titles <= _STATES


class TooManyEvents(ValueError):
    """More own appointments than the device sync carries; nothing was stored."""


@dataclass
class Stored:
    added: int = 0
    known: int = 0
    changed: list = field(default_factory=list)  # titles taken over earlier that look different at the source
    gone: list = field(default_factory=list)  # titles taken over earlier that the source no longer has
    uids: dict = field(default_factory=dict)  # key of an appointment -> its uid in MyAI


_COMPARED = ("summary", "description", "location", "dtstart", "dtend", "all_day", "rrule", "recurrence_exdates")


def store(db, owner, target, result):
    """Put the appointments into the person's own calendar `target`. The same source once more adds only what is new:
    what was taken over earlier belongs to the person and stays as it is; where the source differs, that is said.
    A series counts as one, else a moved date would stand beside its old place. The caller commits."""
    from myai.base.database import CalendarCal, CalendarEvent

    def own_uid(key):
        # Version 8 (own scheme): tells what was taken over from what the person entered here (version 4).
        digest = bytearray(hashlib.sha256(json.dumps([owner, target.id, key]).encode()).digest()[:16])
        digest[6], digest[8] = digest[6] & 0x0F | 0x80, digest[8] & 0x3F | 0x80
        return str(uuid.UUID(bytes=bytes(digest)))

    stored = Stored()
    here = {row.uid: row for row in db.query(CalendarEvent).filter(CalendarEvent.calendar_id == target.id)}
    groups = {}
    for event in result.events:
        groups.setdefault(event["group"], []).append((own_uid(event["key"]), event))
    for group, events in groups.items():
        prefix = f"{len(group)}:{group}:"
        rows = {uid: here[uid] for uid, _ in events if uid in here}
        if rows or own_uid(prefix) in here or own_uid(prefix + "serie") in here:
            stored.known += len(rows) or 1
            stored.uids.update({event["key"]: uid for uid, event in events if uid in rows})
            # The dates of a shortened series move on with every year; only what they say is compared.
            partial = group in result.partial
            compared = _COMPARED[:3] if partial else _COMPARED
            if any(
                any((getattr(rows[uid], name) or "") != (event[name] or "") for name in compared)
                if uid in rows
                else not partial
                for uid, event in events
            ):
                stored.changed.append(events[0][1]["summary"][:120].strip() or "Ohne Titel")
            continue
        for uid, event in events:
            columns = {name: value for name, value in event.items() if name not in ("key", "group")}
            db.add(CalendarEvent(uid=uid, calendar_id=target.id, **columns))
            stored.uids[event["key"]] = uid
            stored.added += 1
    present = {own_uid(event["key"]) for event in result.events}
    stored.gone = [
        (row.summary or "")[:120].strip() or "Ohne Titel"
        for uid, row in here.items()
        if uid not in present and uid[14] == "8"
    ]
    db.flush()
    own = (
        db.query(CalendarEvent.uid).join(CalendarCal).filter(CalendarCal.owner == owner, CalendarCal.source == "local")
    )
    total = own.count()
    if stored.added and total > OWN_EVENTS_MAX:
        db.rollback()
        raise TooManyEvents(
            f"Zu viele Termine: Zusammen wären es {total}, MyAI fasst höchstens {OWN_EVENTS_MAX} eigene. "
            "Es wurde nichts übernommen."
        )
    return stored


def report(result, stored):
    """What the page says about it."""
    return {
        "imported": stored.added,
        "skipped": stored.known,
        "changed": sorted(set(stored.changed))[:20],
        "changed_count": len(stored.changed),
        "left_out": sorted(set(result.left_out))[:20],
        "left_out_count": len(result.left_out),
        "shortened": sorted(set(result.shortened))[:20],
        "silent": result.silent,
        "only_busy": only_busy(result),
    }
