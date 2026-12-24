"""Owner-local calendar metadata for direct sync; caller owns the transaction."""

import json

from sqlalchemy import delete, insert, literal, select, update

from myai.app.device_calendar_records import (
    MAX_NAME,
    MAX_RECORDS,
    _COLOR_RE,
    _execute_cas,
    _identifier,
    _raw_row_conditions,
    _safe_calendar_conditions,
    _text,
)


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'kind', 'id', 'values'} or record['kind'] != 'calendar_catalog':
        raise ValueError('Invalid calendar catalog record')
    identifier = _identifier(record['id'], 'calendar identifier')
    values = record['values']
    if not isinstance(values, dict) or set(values) != {'name', 'color'}:
        raise ValueError('Invalid calendar metadata')
    name = _text(values['name'], 'calendar name', MAX_NAME, allow_empty=False)
    color = values['color']
    if color is not None and (not isinstance(color, str) or not _COLOR_RE.fullmatch(color)):
        raise ValueError('Invalid calendar color')
    # Serialization must be possible before a record is admitted to the sync.
    try:
        name.encode('utf-8')
        identifier.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError('Invalid calendar text') from exc
    return {'kind': 'calendar_catalog', 'id': identifier, 'values': {'name': name, 'color': color}}


def _validate(owner, limit, *, maximum=MAX_RECORDS):
    _identifier(owner, 'owner')
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise ValueError('Invalid calendar catalog limit')


def _local_query(db, owner):
    from myai.base.database import CalendarCal

    return db.query(CalendarCal).filter(
        CalendarCal.owner == owner,
        CalendarCal.source == 'local',
        CalendarCal.read_only.is_(False),
        CalendarCal.account_id.is_(None),
        CalendarCal.caldav_base_url.is_(None),
        CalendarCal.remote_id.is_(None),
    )


def _record(row):
    return normalize({'kind': 'calendar_catalog', 'id': row.id, 'values': {'name': row.name, 'color': row.color}})


def identifiers(db, owner, *, limit):
    _validate(owner, limit, maximum=2 * MAX_RECORDS)
    from myai.base.database import CalendarCal

    with db.no_autoflush:
        rows = _local_query(db, owner).with_entities(CalendarCal.id).order_by(CalendarCal.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('Calendar catalog inventory limit exceeded')
    result = []
    for (identifier,) in rows:
        try:
            _identifier(identifier).encode('utf-8')
            result.append(identifier)
        except (ValueError, UnicodeEncodeError):
            continue
    return result


def export_with_blocked(db, owner, *, limit, known_ids=(), byte_budget=None, priority=()):
    _validate(owner, limit)
    if byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0):
        raise ValueError('Invalid calendar catalog byte budget')
    known = set(known_ids)
    for identifier in known:
        _identifier(identifier).encode('utf-8')
    if len(known) > limit:
        raise ValueError('Calendar catalog inventory limit exceeded')
    from myai.base.database import CalendarCal

    with db.no_autoflush:
        rows = _local_query(db, owner).populate_existing().order_by(CalendarCal.id).limit(2 * limit + 1).all()
        if len(rows) > 2 * limit:
            raise ValueError('Calendar catalog inventory limit exceeded')
        remaining = sorted(known - {row.id for row in rows})
        blocked = set()
        for start in range(0, len(remaining), 256):
            blocked.update(
                identifier
                for (identifier,) in db.query(CalendarCal.id)
                .filter(CalendarCal.id.in_(remaining[start : start + 256]))
                .all()
            )
    positions = {identifier: index for index, identifier in enumerate(priority)}
    rows.sort(key=lambda row: (positions.get(row.id, len(positions)), row.id))
    records = []
    for row in rows:
        try:
            identifier = _identifier(row.id)
            identifier.encode('utf-8')
        except (ValueError, UnicodeEncodeError):
            continue
        try:
            record = _record(row)
            size = len(json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
            if len(records) < limit and (byte_budget is None or size <= byte_budget):
                records.append(record)
                if byte_budget is not None:
                    byte_budget -= size
                continue
        except (ValueError, TypeError, UnicodeEncodeError):
            pass
        blocked.add(identifier)
    if len(blocked) > limit:
        raise ValueError('Calendar catalog inventory limit exceeded')
    return records, sorted(blocked)


def apply_change(db, owner, existing, incoming):
    """Conditionally apply metadata; False signals a conflict or blocked row."""
    _identifier(owner, 'owner')
    if existing is None and incoming is None:
        raise ValueError('Change requires a calendar')
    before = normalize(existing) if existing is not None else None
    after = normalize(incoming) if incoming is not None else None
    identifier = (before or after)['id']
    if after is not None and after['id'] != identifier:
        raise ValueError('Calendar identity cannot change')
    from myai.base.database import CalendarCal, CalendarEvent

    for item in set(db.new) | set(db.dirty) | set(db.deleted):
        if isinstance(item, CalendarCal) and item.id == identifier:
            return False
        if isinstance(item, CalendarEvent) and item.calendar_id == identifier and after is None:
            return False
    with db.no_autoflush:
        row = db.query(CalendarCal).filter_by(id=identifier).populate_existing().one_or_none()
    if row is not None:
        if not (
            row.owner == owner
            and row.source == 'local'
            and row.read_only is False
            and row.account_id is None
            and row.caldav_base_url is None
            and row.remote_id is None
        ):
            return False
        try:
            actual = _record(row)
        except (ValueError, TypeError):
            return False
    else:
        actual = None
    if actual != before:
        return False
    if row is None:
        # The existence check and insertion are a single database statement.
        fields = ('id', 'owner', 'name', 'color', 'source', 'read_only')
        values = (identifier, owner, after['values']['name'], after['values']['color'], 'local', False)
        statement = insert(CalendarCal).from_select(
            fields,
            select(*(literal(v) for v in values)).where(
                ~select(CalendarCal.id).where(CalendarCal.id == identifier).exists()
            ),
        )
    else:
        conditions = [
            *_safe_calendar_conditions(CalendarCal, identifier, owner),
            *_raw_row_conditions(CalendarCal, row),
        ]
        if after is None:
            no_events = ~select(CalendarEvent.uid).where(CalendarEvent.calendar_id == identifier).exists()
            statement = delete(CalendarCal).where(*conditions, no_events)
        else:
            statement = (
                update(CalendarCal).where(*conditions).values(**after['values'], updated_at=CalendarCal.updated_at)
            )
    result = _execute_cas(db, statement)
    if result.rowcount == 1:
        db.expire_all()
        return True
    return False
