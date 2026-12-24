"""Wall-clock times on a calendar day, turned into the real instant they ring.

A „daily at 02:30“ rule is a wall time, not an instant: twice a year the clock skips or repeats it.
The rule here, the same for every automation, briefing and notice:

- A wall time that does not exist (spring: the clock jumps 02:00 → 03:00) rings at the first valid minute after
  the gap (03:00), never skipped and never twice.
- A wall time that exists twice (autumn: 02:00–03:00 is lived through twice) rings the first time (fold 0).

The same calendar-interval idea as APScheduler's DST handling (MIT), written afresh with the standard library.
"""

from datetime import datetime, timedelta, timezone


def at_wall_time(day, at, zone):
    """The UTC instant of the wall time ``at`` (a ``time``) on ``day`` (a ``date``) in ``zone``.

    ``None`` only if the whole rest of the day does not exist, which no real zone does.
    """
    wall = datetime.combine(day, at)
    while wall.date() == day:
        instant = wall.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None) == wall:
            return instant
        wall += timedelta(minutes=1)
    return None
