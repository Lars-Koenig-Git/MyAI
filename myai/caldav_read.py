"""Read-only CalDAV requests bound to the server entered in MyAI."""

from datetime import datetime, timedelta
import hashlib
import re
from threading import Lock
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import ParseError
from xml.sax.saxutils import escape

import httpx

from myai.app.network import network_access


DAV = "{DAV:}"
CALDAV = "{urn:ietf:params:xml:ns:caldav}"
APPLE = "{http://apple.com/ns/ical/}"
SERVER = "{http://calendarserver.org/ns/}"
BODY_LIMIT = 8 * 1024 * 1024
ACCOUNT_LIMIT = 32 * 1024 * 1024
ITEM_LIMIT = 25000
MULTIGET = 40  # files asked for in one request
CALENDAR_LIMIT = 200


class CalDavError(ValueError):
    """A safe, user-facing CalDAV failure."""


def server_url(value):
    message = "Gib eine öffentliche HTTPS-Adresse für den CalDAV-Server ein."
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise CalDavError(message)
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        raise CalDavError(message)
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or "?" in value
            or "#" in value
        ):
            raise CalDavError(message)
        for segment in parsed.path.split("/"):
            decoded = unquote(segment)
            if (
                decoded in {".", ".."}
                or any(c in decoded for c in ("/", "\\", "%"))
                or any(ord(c) < 32 for c in decoded)
            ):
                raise CalDavError(message)
        url = httpx.URL(value)
        if not url.host or url.host.endswith("."):
            raise CalDavError(message)
        return str(url.copy_with(path=parsed.path or "/"))
    except (ValueError, httpx.InvalidURL):
        raise CalDavError(message) from None


def _properties(response):
    properties = {}
    for item in response.findall(DAV + "propstat"):
        prop = item.find(DAV + "prop")
        if prop is not None and _success(item.findtext(DAV + "status")):
            properties.update({entry.tag: entry for entry in prop})
    return properties


def _success(status):
    return bool(status and re.fullmatch(r"HTTP/\d(?:\.\d)? 2\d\d(?: .*)?", status.strip()))


def _property_text(properties, key, child=None):
    prop = properties.get(key)
    if prop is None:
        return ""
    return prop.findtext(child, "") if child else prop.text or ""


def _propfind(*names):
    props = "".join(f"<{name}/>" for name in names)
    return f'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/" xmlns:cs="http://calendarserver.org/ns/"><d:prop>{props}</d:prop></d:propfind>'


ICLOUD = "caldav.icloud.com"
# Apple answers from numbered servers (p12-caldav.icloud.com). Only the one address of Apple may lead there.
ICLOUD_SERVER = re.compile(r"p\d+-caldav\.icloud\.com")


def _calendar_identity(server, url):
    """The same calendar keeps its id when Apple moves it to another numbered server."""
    if server != ICLOUD:
        return url
    parts = urlsplit(url)
    return url.replace(parts.netloc, ICLOUD, 1) if ICLOUD_SERVER.fullmatch(parts.hostname or "") else url


class CalDavReadClient:
    def __init__(self, url, username, password):
        self.url = server_url(url)
        self.host = urlsplit(self.url).hostname
        self.authority = urlsplit(self.url).netloc
        self.auth = httpx.BasicAuth(username, password)
        self.bytes_read = 0

    def _target(self, base, href):
        if not href or href.startswith("//") or any(c in href for c in ("\\", "?", "#")):
            raise CalDavError("Ungültiger CalDAV-Pfad")
        # Check before joining because urljoin removes literal dot segments.
        server_url(href if "://" in href else f"https://{self.authority}/{href.lstrip('/')}")
        target = server_url(urljoin(base, href))
        host = urlsplit(target).hostname
        if host != self.host and not (self.host == ICLOUD and ICLOUD_SERVER.fullmatch(host)):
            raise CalDavError("CalDAV verweist auf einen anderen Server.")
        return target

    async def _exchange(self, method, url, depth, body):
        from defusedxml import ElementTree
        from defusedxml.common import DefusedXmlException

        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=15) as client:
            for _ in range(4):
                with network_access(url, public_only=True):
                    headers = {
                        "Depth": str(depth),
                        "Content-Type": "application/xml; charset=utf-8",
                        "Accept": "application/xml, text/xml",
                    }
                    async with client.stream(
                        method, url, content=body.encode(), auth=self.auth, headers=headers
                    ) as response:
                        if response.status_code in {301, 302, 307, 308}:
                            url = self._target(url, response.headers.get("location", ""))
                            continue
                        if response.status_code in {401, 403}:
                            raise CalDavError("Prüfe Benutzername und App-Passwort.")
                        if response.status_code != 207:
                            raise CalDavError("Der Server hat keine CalDAV-Liste geliefert.")
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            self.bytes_read += len(chunk)
                            if len(data) + len(chunk) > BODY_LIMIT or self.bytes_read > ACCOUNT_LIMIT:
                                raise CalDavError("Die CalDAV-Antwort ist zu groß.")
                            data.extend(chunk)
                try:
                    parsed = ElementTree.fromstring(data, forbid_dtd=True)
                except (ParseError, DefusedXmlException):
                    raise CalDavError("Ungültige CalDAV-Antwort.") from None
                if parsed.tag != DAV + "multistatus":
                    raise CalDavError("Ungültige CalDAV-Antwort.")
                return url, parsed.findall(DAV + "response"), parsed
        raise CalDavError("Zu viele CalDAV-Weiterleitungen.")

    async def _discover(self, url):
        url, responses, _ = await self._exchange(
            "PROPFIND",
            url,
            0,
            _propfind(
                "d:current-user-principal",
                "c:calendar-home-set",
                "d:resourcetype",
                "d:displayname",
                "a:calendar-color",
                "c:supported-calendar-component-set",
            ),
        )
        if len(responses) != 1:
            raise CalDavError("Der Server hat kein eindeutiges CalDAV-Ziel geliefert.")
        return url, _properties(responses[0])

    def _calendar(self, base, href, props):
        kind = props.get(DAV + "resourcetype")
        if kind is None or kind.find(CALDAV + "calendar") is None:
            return None
        supported = props.get(CALDAV + "supported-calendar-component-set")
        if supported is not None and not any(item.get("name") == "VEVENT" for item in supported):
            return None
        url = self._target(base, href)
        color = _property_text(props, APPLE + "calendar-color")
        return {
            "id": hashlib.sha256(_calendar_identity(self.host, url).encode()).hexdigest(),
            "url": url,
            "name": _property_text(props, DAV + "displayname"),
            "color": color[:7] if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", color) else "#5b8abf",
        }

    async def calendars(self):
        discovery = self.url
        if urlsplit(discovery).path == "/":
            discovery = urljoin(discovery, "/.well-known/caldav")
        base, props = await self._discover(discovery)
        direct = self._calendar(base, base, props)
        if direct:
            return {direct["id"]: direct}
        home = _property_text(props, CALDAV + "calendar-home-set", DAV + "href")
        if not home:
            principal = self._target(base, _property_text(props, DAV + "current-user-principal", DAV + "href"))
            base, props = await self._discover(principal)
            home = _property_text(props, CALDAV + "calendar-home-set", DAV + "href")
        base, responses, _ = await self._exchange(
            "PROPFIND",
            self._target(base, home),
            1,
            _propfind(
                "d:resourcetype",
                "d:displayname",
                "a:calendar-color",
                "c:supported-calendar-component-set",
            ),
        )
        calendars = {}
        for response in responses:
            calendar = self._calendar(base, response.findtext(DAV + "href"), _properties(response))
            if calendar:
                if calendar["id"] in calendars:
                    raise CalDavError("Uneindeutiger CalDAV-Kalender.")
                calendars[calendar["id"]] = calendar
                if len(calendars) > CALENDAR_LIMIT:
                    raise CalDavError("Zu viele CalDAV-Kalender.")
        return calendars

    async def snapshot(self, calendar, start, end):
        begin = start.strftime("%Y%m%dT%H%M%SZ")
        finish = end.strftime("%Y%m%dT%H%M%SZ")
        body = f"""<c:calendar-query xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:d="DAV:">
<d:prop><d:getetag/><c:calendar-data><c:expand start="{begin}" end="{finish}"/></c:calendar-data></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
<c:time-range start="{begin}" end="{finish}"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"""
        target = self._target(self.url, calendar["url"])
        _, responses, _ = await self._exchange("REPORT", target, 1, body)
        events = {}
        for response in responses:
            props = _properties(response)
            data = _property_text(props, CALDAV + "calendar-data")
            if not data:
                raise CalDavError("Ein CalDAV-Termin fehlt in der Serverantwort.")
            href = self._target(target, response.findtext(DAV + "href"))
            for item in _events(data, _property_text(props, DAV + "getetag"), href):
                if item["remote_id"] in events or len(events) >= ITEM_LIMIT:
                    raise CalDavError("Uneindeutige oder zu viele CalDAV-Termine.")
                events[item["remote_id"]] = item
        return self._result(calendar, list(events.values()))

    async def everything(self, calendar):
        """Every file of the calendar as it is, series unresolved and without a window of dates (None: a file
        that is no calendar). A file the server leaves out is asked for once more, then the reading fails."""
        target = self._target(self.url, calendar["url"])
        calendars, missing = [], sorted(await self._members(target, whole=True))
        for _ in range(2):
            asked, missing = missing, []
            for first in range(0, len(asked), MULTIGET):
                found, left = await self._whole(target, asked[first : first + MULTIGET])
                calendars += found
                missing += left
        if missing:
            raise CalDavError("Der Server hat nicht alle Termine geliefert.")
        return calendars

    async def _whole(self, target, urls):
        """(the calendars behind these addresses, the addresses without an answer)"""
        from myai.ics_feed import IcsError, parse

        missing = {unquote(urlsplit(url).path): url for url in urls}
        hrefs = "".join(f"<d:href>{escape(urlsplit(url).path)}</d:href>" for url in urls)
        body = (
            '<c:calendar-multiget xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:d="DAV:"><d:prop><d:getetag/>'
            f"<c:calendar-data/></d:prop>{hrefs}</c:calendar-multiget>"
        )
        _, responses, _ = await self._exchange("REPORT", target, 1, body)
        calendars = []
        for response in responses:
            path = unquote(urlsplit(self._target(target, response.findtext(DAV + "href"))).path)
            data = _property_text(_properties(response), CALDAV + "calendar-data")
            gone = " 404" in (response.findtext(DAV + "status") or "")  # deleted since the list was read
            if path not in missing or not (data or gone):
                continue
            del missing[path]
            if gone:
                continue
            try:
                calendars.append(parse(data.encode()))
            except IcsError:
                calendars.append(None)
        return calendars, list(missing.values())

    @staticmethod
    def _result(calendar, events, **more):
        return {
            "id": calendar["id"],
            "name": calendar["name"],
            "color": calendar["color"],
            "events": events,
            "read_only": True,
            **more,
        }

    # ── Changes only: what the server says changed since the last sync ──
    # RFC 6578 (WebDAV sync-collection) where the server offers it; else the collection's ctag, then a comparison of
    # the ETag of every file. The reference for the requests is python-caldav 3.7 (Apache-2.0 / GPL-3.0), which is
    # not used here because its requests would pass by this client's address checks.

    async def _tags(self, target):
        """(ctag, sync-token) of the calendar; an empty text where the server does not say."""
        _, responses, _ = await self._exchange("PROPFIND", target, 0, _propfind("cs:getctag", "d:sync-token"))
        props = _properties(responses[0]) if len(responses) == 1 else {}
        return _property_text(props, SERVER + "getctag"), _property_text(props, DAV + "sync-token")

    async def _members(self, target, whole=False):
        """{file address: ETag} of every file in the calendar. With `whole` a file without an ETag counts too, and a
        list the server cut short is an error."""
        _, responses, _ = await self._exchange("PROPFIND", target, 1, _propfind("d:getetag"))
        members = {}
        for response in responses:
            url = self._target(target, response.findtext(DAV + "href"))
            status = response.findtext(DAV + "status")
            if whole and status and not _success(status) and " 404" not in status:
                raise CalDavError("Der Server hat nicht alle Termine geliefert.")
            etag = _property_text(_properties(response), DAV + "getetag")
            if url.rstrip("/") == target.rstrip("/") or not (etag or whole and not status and not url.endswith("/")):
                continue
            members[url] = etag
            if len(members) > ITEM_LIMIT:
                raise CalDavError("Zu viele CalDAV-Termine.")
        return members

    async def _sync_collection(self, target, token):
        """(new token, {changed file: ETag}, {removed files}) since `token`; an empty token lists every file."""
        body = (
            '<d:sync-collection xmlns:d="DAV:"><d:sync-token>' + escape(token) + "</d:sync-token>"
            "<d:sync-level>1</d:sync-level><d:prop><d:getetag/></d:prop></d:sync-collection>"
        )
        _, responses, root = await self._exchange("REPORT", target, 0, body)
        new_token = (root.findtext(DAV + "sync-token") or "").strip()
        if not new_token:
            raise CalDavError("Der Server nennt keinen Änderungsstand.")
        changed, removed = {}, set()
        for response in responses:
            url = self._target(target, response.findtext(DAV + "href"))
            if url.rstrip("/") == target.rstrip("/"):
                continue
            if "404" in (response.findtext(DAV + "status") or ""):
                removed.add(url)
                continue
            etag = _property_text(_properties(response), DAV + "getetag")
            if etag:
                changed[url] = etag
            if len(changed) + len(removed) > ITEM_LIMIT:
                raise CalDavError("Zu viele CalDAV-Termine.")
        return new_token, changed, removed

    async def memory(self, calendar):
        """What to remember of this moment for the next sync (None: the server offers no way to ask for changes).
        Taken before the window is read, so that a change in between is picked up next time."""
        target = self._target(self.url, calendar["url"])
        try:
            token, changed, _ = await self._sync_collection(target, "")
            return {"sync_token": token, "etags": changed}
        except CalDavError:
            pass
        try:
            ctag, _ = await self._tags(target)
            return {"ctag": ctag, "etags": await self._members(target)}
        except CalDavError:
            return None

    async def changes(self, calendar, state, start, end):
        """Only what changed since `state` (a delta snapshot), or None when the whole window must be read again."""
        target = self._target(self.url, calendar["url"])
        etags = dict(state.get("etags") or {})
        memory = {}
        if state.get("sync_token"):
            try:
                token, changed, removed = await self._sync_collection(target, state["sync_token"])
            except CalDavError:
                return None  # the server no longer knows the token
            etags.update(changed)
            for url in removed:
                etags.pop(url, None)
            memory = {"sync_token": token, "etags": etags}
        else:
            ctag, _ = await self._tags(target)
            if ctag and ctag == state.get("ctag"):
                return self._result(calendar, [], delta=True, state=state)
            members = await self._members(target)
            changed = {url: etag for url, etag in members.items() if etags.get(url) != etag}
            removed = set(etags) - set(members)
            memory = {"ctag": ctag, "etags": members}
        events = await self._files(target, sorted(changed), start, end)
        return self._result(
            calendar,
            events,
            delta=True,
            removed_hrefs=sorted(removed),
            replaced_hrefs=sorted(changed),
            memory=memory,
        )

    async def _files(self, target, urls, start, end):
        begin, finish = start.strftime("%Y%m%dT%H%M%SZ"), end.strftime("%Y%m%dT%H%M%SZ")
        events = {}
        for first in range(0, len(urls), MULTIGET):
            hrefs = "".join(f"<d:href>{escape(urlsplit(url).path)}</d:href>" for url in urls[first : first + MULTIGET])
            body = (
                '<c:calendar-multiget xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:d="DAV:"><d:prop><d:getetag/>'
                f'<c:calendar-data><c:expand start="{begin}" end="{finish}"/></c:calendar-data></d:prop>{hrefs}'
                "</c:calendar-multiget>"
            )
            _, responses, _ = await self._exchange("REPORT", target, 1, body)
            for response in responses:
                props = _properties(response)
                data = _property_text(props, CALDAV + "calendar-data")
                if not data:
                    continue  # a file that is gone: its dates leave with it
                href = self._target(target, response.findtext(DAV + "href"))
                for item in _events(data, _property_text(props, DAV + "getetag"), href, empty_ok=True):
                    if item["remote_id"] in events or len(events) >= ITEM_LIMIT:
                        raise CalDavError("Uneindeutige oder zu viele CalDAV-Termine.")
                    events[item["remote_id"]] = item
        return list(events.values())


_ZONES = Lock()


def read_ical(text):
    """The parsed calendar. The library remembers a zone described in a file under its name for the whole process;
    two files may mean different clocks by the same name („Customized Time Zone“), so each file starts afresh."""
    from icalendar import Calendar
    from icalendar.timezone import tzp

    with _ZONES:
        tzp.use_default()
        return Calendar.from_ical(text)


def _events(data, etag, href, *, empty_ok=False):
    calendar = read_ical(data)
    components = calendar.walk("VEVENT")
    if calendar.name != "VCALENDAR" or calendar.errors or not (components or empty_ok):
        raise CalDavError("Ungültige Kalenderdaten in der CalDAV-Antwort.")
    for comp in components:
        uid = str(comp.get("uid", "")).strip()
        recurrence = comp.get("recurrence-id")
        # RFC 4791 expand returns individual instances. A server that silently
        # ignores it can otherwise make a series look like a single old event.
        if comp.errors or not uid:
            raise CalDavError("Ungültige Termindaten in der CalDAV-Antwort.")
        if any(key in comp for key in ("rrule", "rdate", "exrule", "exdate")):
            raise CalDavError("CalDAV-Terminserie wurde vom Server nicht aufgelöst.")
        remote_id = f"{len(uid)}:{uid}:{recurrence.dt.isoformat() if recurrence else ''}"
        if comp.get("status") == "CANCELLED":
            yield {"remote_id": remote_id, "status": "cancelled"}
            continue
        yield {"remote_id": remote_id, **event_fields(comp), "etag": etag, "remote_href": href}


def event_fields(comp):
    """The stored fields of one single (already expanded) VEVENT; shared with the calendar-address feeds."""
    from myai.api.calendar_routes import _ensure_positive_duration
    from myai.engine.caldav_sync import _to_utc_naive

    source_start = comp.decoded("dtstart")
    start, all_day = _to_utc_naive(source_start)
    if "dtend" in comp:
        end, _ = _to_utc_naive(comp.decoded("dtend"))
    else:
        duration = comp.decoded("duration", None)
        end = start + (duration if duration is not None else timedelta(days=1) if all_day else timedelta(hours=1))
    return {
        "summary": str(comp.get("summary", ""))[:300],
        "description": str(comp.get("description", "")),
        "location": str(comp.get("location", "")),
        "dtstart": start,
        "dtend": _ensure_positive_duration(start, end, all_day),
        "all_day": all_day,
        "is_utc": isinstance(source_start, datetime) and source_start.tzinfo is not None,
        "rrule": "",
        "status": "confirmed",
    }
