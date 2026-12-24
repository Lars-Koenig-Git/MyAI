"""Per-request user-local time helpers.

Chat routes set this context from browser headers. Prompt builders and tools
can then resolve relative dates against the user's clock instead of the server.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Dict, Optional


_USER_TZ_OFFSET_MIN: ContextVar[Optional[int]] = ContextVar("user_tz_offset_min", default=None)
_USER_TZ_NAME: ContextVar[Optional[str]] = ContextVar("user_tz_name", default=None)


def resolve_user_timezone(name: str) -> tzinfo:
    """Accept IANA or an exact browser fixed offset; never infer a region."""
    if not isinstance(name, str) or not name or len(name) > 80:
        raise ValueError('Invalid timezone')
    match = re.fullmatch(r'([+-])([0-9]{2}):([0-9]{2})', name)
    if match:
        hours, minutes = int(match[2]), int(match[3])
        if minutes > 59 or hours > 14 or (hours == 14 and minutes):
            raise ValueError('Invalid fixed timezone offset')
        offset = (hours * 60 + minutes) * (-1 if match[1] == '-' else 1)
        return timezone(timedelta(minutes=offset))
    from zoneinfo import ZoneInfo

    return ZoneInfo(name)


@contextmanager
def bind_user_timezone(name: Optional[str]):
    """Bind an exact named zone or fixed offset, restoring previous context."""
    zone = resolve_user_timezone(name) if name is not None else None
    offset = int(zone.utcoffset(None).total_seconds() // 60) if isinstance(zone, timezone) else None
    name_token = _USER_TZ_NAME.set(name)
    offset_token = _USER_TZ_OFFSET_MIN.set(offset)
    try:
        yield
    finally:
        _USER_TZ_OFFSET_MIN.reset(offset_token)
        _USER_TZ_NAME.reset(name_token)


def set_user_tz_offset(offset_min) -> None:
    """Set the current user's UTC offset in minutes east of UTC."""
    if offset_min in (None, ""):
        _USER_TZ_OFFSET_MIN.set(None)
        return
    try:
        value = int(offset_min)
    except (TypeError, ValueError):
        return
    if -14 * 60 <= value <= 14 * 60:
        _USER_TZ_OFFSET_MIN.set(value)


def get_user_tz_offset() -> Optional[int]:
    """Return minutes east of UTC for the current user, if known."""
    return _USER_TZ_OFFSET_MIN.get()


def set_user_tz_name(name) -> None:
    """Set a safe IANA timezone label for the current request context."""
    if not name:
        _USER_TZ_NAME.set(None)
        return
    first_token = str(name).strip().split()[0] if str(name).strip() else ""
    cleaned = re.sub(r"[^A-Za-z0-9_+\-./]", "", first_token)[:80]
    _USER_TZ_NAME.set(cleaned or None)


def get_user_tz_name() -> Optional[str]:
    """Return the current user's browser timezone name, if provided."""
    return _USER_TZ_NAME.get()


def clear_user_time_context() -> None:
    """Clear user-local time context for tests and non-browser entry points."""
    _USER_TZ_OFFSET_MIN.set(None)
    _USER_TZ_NAME.set(None)


def format_utc_offset(offset_min: Optional[int]) -> str:
    """Format minutes east of UTC as +HH:MM or -HH:MM."""
    if offset_min is None:
        offset_min = 0
    sign = "+" if offset_min >= 0 else "-"
    total = abs(int(offset_min))
    hours, minutes = divmod(total, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def user_timezone() -> timezone:
    """Return the best known user timezone as a fixed-offset tzinfo."""
    offset = get_user_tz_offset()
    if offset is None:
        name = get_user_tz_name()
        if name:
            try:
                from zoneinfo import ZoneInfo

                return ZoneInfo(name)
            except Exception:
                pass
        return datetime.now().astimezone().tzinfo or timezone.utc
    return timezone(timedelta(minutes=offset))


def now_user_local(now_utc: Optional[datetime] = None) -> datetime:
    """Return the current time in the user's timezone."""
    if now_utc is None:
        now_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(user_timezone())


_DAYS = ('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag')
_MONTHS = (
    *('Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli'),
    *('August', 'September', 'Oktober', 'November', 'Dezember'),
)


def _date_label(dt: datetime) -> str:
    return f"{_DAYS[dt.weekday()]}, der {dt.day}. {_MONTHS[dt.month - 1]} {dt.year} ({dt.strftime('%Y-%m-%d')})"


def timezone_label(dt: Optional[datetime] = None) -> str:
    """Return a concise display label such as Australia/Brisbane, UTC+10:00."""
    offset = get_user_tz_offset()
    if offset is None:
        if dt is None:
            dt = datetime.now().astimezone()
        offset = int((dt.utcoffset() or timedelta()).total_seconds() // 60)
    offset_label = f"UTC{format_utc_offset(offset)}"
    name = get_user_tz_name()
    return f"{name}, {offset_label}" if name else offset_label


def current_datetime_context_message_for_tz(
    iana_tz_name: Optional[str],
    now_utc: Optional[datetime] = None,
) -> Dict[str, str]:
    """Build the current-date/time context as a user-role message, resolved
    against an explicit IANA timezone name rather than browser ContextVars.

    It does not read or write any ContextVar and leaves no per-request state behind — it is safe
    to call from background tasks that have no browser request context.

    Timezone resolution:
    * ``iana_tz_name`` is a valid IANA name (e.g. ``"Europe/Berlin"``) → uses that zone.
    * ``iana_tz_name`` is ``None`` OR resolves to an invalid zone → falls back to UTC.
      This matches the existing scheduler behaviour: tasks without a linked crew
      timezone render in UTC, not server-local time.
    """
    if now_utc is None:
        utc_now = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        utc_now = now_utc.replace(tzinfo=timezone.utc)
    else:
        utc_now = now_utc.astimezone(timezone.utc)

    # Resolve the display timezone — UTC fallback on any failure.
    tz = timezone.utc
    resolved_name: Optional[str] = None
    if iana_tz_name:
        try:
            from zoneinfo import ZoneInfo

            tz = ZoneInfo(iana_tz_name)
            resolved_name = iana_tz_name
        except Exception:
            tz = timezone.utc  # invalid zone → UTC, no ContextVar touched

    local_now = utc_now.astimezone(tz)
    tomorrow = local_now + timedelta(days=1)

    _utc_offset = local_now.utcoffset()
    offset_min = int(_utc_offset.total_seconds() // 60) if _utc_offset is not None else 0
    offset_label = f"UTC{format_utc_offset(offset_min)}"
    tz_label = f"{resolved_name}, {offset_label}" if resolved_name else offset_label

    prompt = (
        f"Heute ist {_date_label(local_now)}. Es ist {local_now.strftime('%H:%M')} Uhr ({tz_label}), in UTC "
        f"{utc_now.strftime('%H:%M')} Uhr. Morgen ist {_date_label(tomorrow)}. Rechne damit „heute“, „morgen“ oder "
        "„diese Woche“ aus und frag deswegen nicht nach dem Datum."
    )
    return {"role": "user", "content": prompt}
