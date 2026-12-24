"""One rule for wall times on the days the clock changes (myai/wall_time.py)."""

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from myai.wall_time import at_wall_time

BERLIN = ZoneInfo('Europe/Berlin')


def local(instant, zone=BERLIN):
    return instant.astimezone(zone).replace(tzinfo=None)


def test_a_normal_day_rings_at_the_wall_time():
    instant = at_wall_time(date(2026, 12, 3), time(8, 15), BERLIN)
    assert instant == datetime(2026, 12, 3, 7, 15, tzinfo=timezone.utc) and local(instant) == datetime(
        2026, 12, 3, 8, 15
    )


def test_a_time_in_the_spring_gap_rings_at_the_first_valid_minute_after_it():
    # 2026-03-29: the clock jumps 02:00 -> 03:00, so 02:30 does not exist.
    instant = at_wall_time(date(2026, 3, 29), time(2, 30), BERLIN)
    assert local(instant) == datetime(2026, 3, 29, 3, 0)
    assert instant == datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc)
    # The minute before the gap and the first one after it are unchanged.
    assert local(at_wall_time(date(2026, 3, 29), time(1, 59), BERLIN)) == datetime(2026, 3, 29, 1, 59)
    assert local(at_wall_time(date(2026, 3, 29), time(3, 0), BERLIN)) == datetime(2026, 3, 29, 3, 0)


def test_a_time_in_the_autumn_fold_rings_the_first_time():
    # 2026-10-25: 02:00-03:00 is lived through twice; 02:30 rings at the first one (still summer time, UTC+2).
    instant = at_wall_time(date(2026, 10, 25), time(2, 30), BERLIN)
    assert instant == datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)
    assert local(instant) == datetime(2026, 10, 25, 2, 30)


def test_utc_never_shifts():
    assert at_wall_time(date(2026, 3, 29), time(2, 30), timezone.utc) == datetime(
        2026, 3, 29, 2, 30, tzinfo=timezone.utc
    )
    assert at_wall_time(date(2026, 10, 25), time(2, 30), ZoneInfo('UTC')) == datetime(
        2026, 10, 25, 2, 30, tzinfo=timezone.utc
    )
