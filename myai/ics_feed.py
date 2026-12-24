"""Read-only calendar address (iCal/ICS link) as a calendar source.

The address is a secret: whoever has it sees every appointment. It is checked here (https only, no local network),
and it never appears in an error text, a log line or an answer: callers get `shown(url)` at most.
"""

import asyncio
import hashlib
from datetime import datetime, timezone
from time import monotonic
from urllib.parse import unquote, urlsplit

import httpx

from myai.app.network import network_access
from myai.caldav_read import ITEM_LIMIT, event_fields, read_ical

URL_LIMIT = 2048
BODY_LIMIT = 8 * 1024 * 1024
FETCH_SECONDS = 30
REDIRECTS = 3
# What the page may show of an address: only a generic file name, never a part that could be the secret.
_SHOWN_NAMES = {"basic.ics", "calendar.ics"}


class IcsError(ValueError):
    """A safe, user-facing failure; never carries the address."""


def feed_url(value):
    """The address as MyAI keeps it: https, port 443, no login in the address. webcal:// means the same as https://."""
    message = "Gib die Kalender-Adresse so ein, wie du sie kopiert hast. Sie beginnt mit https://."
    if not isinstance(value, str):
        raise IcsError(message)
    value = value.strip()
    if value[:9].lower() == "webcal://":
        value = "https://" + value[9:]
    if not value or len(value) > URL_LIMIT or any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        raise IcsError(message)
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.hostname.endswith(".")
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or "#" in value
        ):
            raise IcsError(message)
        for segment in parsed.path.split("/"):
            decoded = unquote(segment)
            if decoded in {".", ".."} or "\\" in decoded or any(ord(c) < 32 for c in decoded):
                raise IcsError(message)
        return httpx.URL(value).__str__()
    except (ValueError, httpx.InvalidURL):
        raise IcsError(message) from None


def shown(url):
    """„…/basic.ics“: the only part of the address a page or a list may show."""
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()
    return f"…/{name}" if name in _SHOWN_NAMES else "…"


def host_of(url):
    return urlsplit(url).hostname or ""


class Feed:
    """What the address answered: the calendar (None when it is unchanged since the last time) and what lets the
    next request ask 'anything new?'."""

    def __init__(self, calendar, etag="", modified="", digest=""):
        self.calendar, self.etag, self.modified, self.digest = calendar, etag, modified, digest

    @property
    def unchanged(self):
        return self.calendar is None


async def _read(url, known):
    """(text, ETag, Last-Modified) of the address; text None when the provider says nothing changed. https only,
    public servers only, bounded in size and time."""
    headers = {"Accept": "text/calendar, text/plain;q=0.5, */*;q=0.1"}
    if known and known.get("etag"):
        headers["If-None-Match"] = known["etag"]
    if known and known.get("modified"):
        headers["If-Modified-Since"] = known["modified"]
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=15) as client:
        for _ in range(REDIRECTS + 1):
            with network_access(url, public_only=True):
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        url = feed_url(httpx.URL(url).join(response.headers.get("location", "")).__str__())
                        continue
                    if response.status_code == 304 and len(headers) > 1:
                        return None, "", ""
                    if response.status_code in {401, 403, 404, 410}:
                        raise IcsError(
                            "Unter dieser Kalender-Adresse gibt es keinen Kalender (mehr). Hol dir eine neue Adresse."
                        )
                    if response.status_code != 200:
                        raise IcsError("Der Kalender-Anbieter hat gerade nicht geantwortet. Bitte später noch einmal.")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > BODY_LIMIT:
                            raise IcsError("Dieser Kalender ist zu groß.")
                        data.extend(chunk)
                    return (
                        bytes(data),
                        response.headers.get("etag", "")[:200],
                        response.headers.get("last-modified", "")[:100],
                    )
    raise IcsError("Die Kalender-Adresse leitet zu oft weiter.")


async def fetch(url, known=None):
    """The calendar behind the address as a Feed. `known` is the memory of the last read (ETag, Last-Modified, a hash
    of the text): when the provider or the hash says nothing changed, the text is not read again."""
    try:
        data, etag, modified = await asyncio.wait_for(_read(url, known), FETCH_SECONDS)
    except IcsError:
        raise
    except (PermissionError, ValueError):
        raise IcsError("Diese Kalender-Adresse ist nicht erreichbar oder nicht erlaubt.") from None
    except (OSError, httpx.HTTPError, TimeoutError):
        raise IcsError("Der Kalender-Anbieter ist nicht erreichbar. Bitte später noch einmal.") from None
    if data is None:
        return Feed(None)
    digest = hashlib.sha256(data).hexdigest()
    if known and known.get("digest") == digest:
        return Feed(None, etag, modified, digest)
    # Checking a large calendar takes seconds: beside the app, never in its main loop.
    return Feed(await asyncio.to_thread(parse, data), etag, modified, digest)


def parse(data):
    """Check the text and keep what the calendar needs; the window of events is chosen by `between`."""
    text = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not text[:15].upper().startswith(b"BEGIN:VCALENDAR"):
        raise IcsError("Unter dieser Adresse liegt kein Kalender. Kopiere die Adresse noch einmal.")
    try:
        calendar = read_ical(text)
    except Exception:
        raise IcsError("Dieser Kalender ist beschädigt und kann nicht gelesen werden.") from None
    if calendar.name != "VCALENDAR" or calendar.errors:
        raise IcsError("Dieser Kalender ist beschädigt und kann nicht gelesen werden.")
    return calendar


def name_of(calendar):
    name = str(calendar.get("x-wr-calname", "")).strip()
    return "".join(c for c in name if c.isprintable())[:120]


# What a series may ask of MyAI: rules that repeat more often than daily, or from very far back, would only
# keep the computer busy. Such an appointment is left out and counted, the rest of the calendar stays.
_STEP_DAYS = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 28, "YEARLY": 365}
_RULE_STEPS = 60000
_YEARS = range(1900, 2201)
_COMPUTE_SECONDS = 20


def _first(value, default=None):
    if isinstance(value, (list, tuple)):
        return value[0] if value else default
    return default if value is None else value


def _moment(comp, name):
    """The decoded start/end, or None when it is missing, absurd or in an unknown time zone."""
    if name not in comp:
        return None
    value = comp.decoded(name)
    year = getattr(value, "year", None)
    if year not in _YEARS:
        raise ValueError(name)
    if isinstance(value, datetime) and comp[name].params.get("TZID") and value.tzinfo is None:
        raise ValueError(name)  # a zone nobody knows: its clock time could be anything
    return value


def _checked(comp, end):
    """Raise ValueError when this single VEVENT cannot be used; return its start otherwise."""
    uid = comp.get("uid")
    if not isinstance(uid, str) or not uid.strip() or comp.errors:
        raise ValueError("uid")
    start = _moment(comp, "dtstart")
    if start is None:
        raise ValueError("dtstart")
    _moment(comp, "dtend")
    comp.decoded("duration", None)
    rules = comp.get("rrule")
    for rule in rules if isinstance(rules, list) else [rules] if rules is not None else []:
        frequency = str(_first(rule.get("FREQ"), "")).upper()
        if frequency not in _STEP_DAYS or any(key in rule for key in ("BYSECOND", "BYMINUTE", "BYHOUR")):
            raise ValueError("rule")
        steps = (end.date() - (start.date() if isinstance(start, datetime) else start)).days
        steps /= max(1, int(_first(rule.get("INTERVAL"), 1))) * _STEP_DAYS[frequency]
        if "COUNT" in rule:
            steps = min(steps, int(_first(rule.get("COUNT"))))
        if steps > _RULE_STEPS:
            raise ValueError("rule")
    return start


def _naive(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def events_between(calendar, start, end):
    """({items}, skipped): the appointments in the window as stored items, series and moved dates resolved.

    One broken appointment is left out and counted, it does not block the calendar. The work is bounded: series are
    resolved one after the other and stop at ITEM_LIMIT or after _COMPUTE_SECONDS."""
    import recurring_ical_events
    from icalendar import Calendar

    deadline = monotonic() + _COMPUTE_SECONDS
    skipped = 0
    groups = {}
    for comp in calendar.walk("VEVENT"):
        try:
            _checked(comp, end)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            skipped += 1
            continue
        groups.setdefault(str(comp["uid"]).strip(), []).append(comp)
    zones = list(calendar.walk("VTIMEZONE"))
    items = {}

    def add(remote_id, fields):
        nonlocal skipped
        if remote_id in items:
            skipped += 1
        elif len(items) >= ITEM_LIMIT:
            raise IcsError("Dieser Kalender enthält zu viele Termine.")
        else:
            items[remote_id] = {"remote_id": remote_id, **fields}

    low, high = _naive(start), _naive(end)
    for uid, comps in groups.items():
        if monotonic() > deadline:
            raise IcsError("Dieser Kalender ist zu aufwendig zu lesen.")
        repeating = any(c.get("rrule") or c.get("rdate") for c in comps)
        try:
            if not repeating:
                # Single dates: the identity stays when the date moves, only a named recurrence date is part of it.
                for comp in comps:
                    if str(comp.get("status", "")).upper() == "CANCELLED":
                        continue
                    fields = event_fields(comp)
                    if fields["dtend"] < low or fields["dtstart"] > high:
                        continue
                    recurrence = comp.get("recurrence-id")
                    suffix = recurrence.dt.isoformat() if recurrence else ""
                    add(f"{len(uid)}:{uid}:{suffix}", fields)
                continue
            series = Calendar()
            for part in (*zones, *comps):
                series.add_component(part)
            for comp in recurring_ical_events.of(series).between(start, end):
                if str(comp.get("status", "")).upper() == "CANCELLED":
                    continue
                recurrence = comp.get("recurrence-id")
                add(f"{len(uid)}:{uid}:{recurrence.dt.isoformat() if recurrence else ''}", event_fields(comp))
        except IcsError:
            raise
        except Exception:
            skipped += len(comps)
    return list(items.values()), skipped
