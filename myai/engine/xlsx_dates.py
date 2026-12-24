"""Excel date style detection and serial date formatting."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from xml.etree.ElementTree import Element


_BUILTIN_KINDS = {
    **{i: "date" for i in (*range(14, 18), *range(27, 37), *range(50, 59))},
    **{i: "time" for i in (*range(18, 22), 45, 47)},
    22: "datetime",
}
_SERIAL_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)\Z")
_ESCAPED = re.compile(r'"(?:[^"]|"")*"|\\.|_.|\*.', re.DOTALL)
_BRACKET = re.compile(r"\[([^]]*)\]")
_DATE_EPOCH = date(1899, 12, 31)
_EPOCH_1904 = date(1904, 1, 1)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _format_kind(code: str) -> str | None:
    # Only the positive/first section controls the displayed value.
    if len(code) > 512:
        return None
    code = code.split(";", 1)[0].lower()
    code = _ESCAPED.sub(" ", code)
    elapsed = False

    def remove_bracket(match: re.Match[str]) -> str:
        nonlocal elapsed
        content = match.group(1).strip().lower()
        if content in {"h", "hh", "m", "mm", "s", "ss"}:
            elapsed = True
            return content
        return " "

    code = _BRACKET.sub(remove_bracket, code)
    if elapsed:
        # A duration such as 36 hours must not wrap around to noon.
        return None
    has_date = "y" in code or "d" in code or "mmm" in code
    has_clock = "h" in code or "s" in code
    # m is a month beside year/day, but minutes beside an hour/second or colon.
    has_minute = "m" in code and (has_clock or ":" in code)
    has_clock = has_clock or has_minute
    if has_date and has_clock:
        return "datetime"
    if has_date:
        return "date"
    if has_clock:
        return "time"
    return None


def date_styles(root: Element) -> dict[int, str]:
    """Return cell style indexes whose number formats represent dates or times."""
    formats: dict[int, str] = {}
    cell_xfs: Element | None = None
    for child in root.iter():
        name = _local_name(child.tag)
        if name == "numFmt":
            try:
                fmt_id = int(child.attrib["numFmtId"])
                kind = _format_kind(child.attrib["formatCode"])
            except (KeyError, ValueError):
                continue
            if kind:
                formats[fmt_id] = kind
        elif name == "cellXfs" and cell_xfs is None:
            cell_xfs = child

    if cell_xfs is None:
        return {}
    result: dict[int, str] = {}
    for style_index, xf in enumerate(cell_xfs):
        try:
            fmt_id = int(xf.attrib.get("numFmtId", "0"))
        except ValueError:
            continue
        kind = _BUILTIN_KINDS.get(fmt_id) or formats.get(fmt_id)
        if kind:
            result[style_index] = kind
    return result


def _parts(value: str, date1904: bool, include_time: bool) -> tuple[date, int] | None:
    if not isinstance(value, str) or len(value) > 64 or not _SERIAL_RE.fullmatch(value):
        return None
    try:
        serial = Decimal(value)
    except InvalidOperation:
        return None
    if not serial.is_finite() or serial < 0:
        return None
    days = int(serial)
    fraction = serial - days
    # Excel's 1900 system pretends 1900-02-29 exists. Refuse that day instead
    # of silently producing a different real calendar date.
    if not date1904 and (days == 60 or (not include_time and days == 0)):
        return None
    seconds = int((fraction * 86400).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if include_time else 0
    if seconds == 86400:
        days += 1
        if not date1904 and days == 60:
            return None
        seconds = 0
    try:
        if date1904:
            current = _EPOCH_1904 + timedelta(days=days)
        else:
            adjusted_days = days - 1 if days > 60 else days
            current = _DATE_EPOCH + timedelta(days=adjusted_days)
    except (OverflowError, ValueError):
        return None
    return current, seconds


def format_serial(value: str, kind: str, date1904: bool) -> str:
    """Format an Excel serial as ISO date/time; preserve unconvertible input."""
    if kind not in {"date", "time", "datetime"}:
        return value
    parsed = _parts(value, date1904, kind != "date")
    if parsed is None:
        return value
    current, seconds = parsed
    if kind == "date":
        return current.isoformat()
    clock = (datetime.min + timedelta(seconds=seconds)).time().isoformat(timespec="seconds")
    if kind == "time":
        return clock
    return f"{current.isoformat()}T{clock}"
