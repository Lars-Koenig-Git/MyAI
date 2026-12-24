"""Owner-scoped portable records for direct transfer of local calendar events.

This module only inspects and stages rows in a caller-owned SQLAlchemy session.
The caller controls the transaction and must commit or roll it back.
Connected calendars and events carrying provider state are never transferred.

Protocol 30 (``with_projects``): the project an appointment is filed in (``project_events``)
travels as ``project_id`` next to the event, only while it is set; without a project the record
is the same as before. An older device never sends the field and never changes the filing here.
"""

import json
import re
from datetime import date, datetime

from sqlalchemy import delete, inspect, select, update

from myai.engine.upload_limits import OWN_EVENTS_MAX

MAX_RECORDS = OWN_EVENTS_MAX
MAX_ID = 256
MAX_NAME = 256
MAX_SUMMARY = 1000
MAX_DESCRIPTION = 20000
MAX_LOCATION = 1000
MAX_RRULE = 4096
MAX_EXDATES = 20000

_CALENDAR_FIELDS = frozenset({'id', 'name', 'color'})
_EVENT_FIELDS = frozenset(
    {
        'summary',
        'description',
        'location',
        'dtstart',
        'dtend',
        'all_day',
        'is_utc',
        'rrule',
        'recurrence_exdates',
        'color',
        'status',
        'importance',
        'event_type',
        'reminder_minutes',
    }
)
_DATE_RE = re.compile(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d{1,6})?)?\Z")
_LEFT_OUT_RE = re.compile(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d)?\Z")
_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\Z")
_EVENT_TYPES = frozenset({'work', 'personal', 'health', 'travel', 'meal', 'social', 'admin', 'other'})
_PROJECT_RE = re.compile(r"[A-Za-z0-9_.-]{1,256}\Z")


def _text(value, name, maximum, *, allow_empty=True):
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or (not allow_empty and not value.strip())
        or any(ord(char) < 32 and char not in '\n\r\t' for char in value)
    ):
        raise ValueError(f'Invalid {name}')
    return value


def _identifier(value, name='identifier'):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_ID or any(ord(char) < 32 for char in value):
        raise ValueError(f'Invalid {name}')
    return value


def _date_value(value, name):
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            raise ValueError(f'Invalid {name}')
        result = value.isoformat()
    elif isinstance(value, date):
        result = value.isoformat()
    else:
        result = value
    if not isinstance(result, str) or len(result) > 32 or not _DATE_RE.fullmatch(result):
        raise ValueError(f'Invalid {name}')
    try:
        parsed = datetime.fromisoformat(result)
    except ValueError:
        try:
            parsed_date = date.fromisoformat(result)
        except ValueError:
            raise ValueError(f'Invalid {name}') from None
        parsed = datetime.combine(parsed_date, datetime.min.time())
    return parsed.isoformat()


def _left_out_date(value, all_day):
    """A left-out date of a series, exactly as the calendar compares it: a day, or day and time to the minute."""
    if not isinstance(value, str) or not _LEFT_OUT_RE.fullmatch(value):
        raise ValueError('Invalid recurrence date')
    _date_value(value if len(value) == 10 else f'{value}:00', 'recurrence date')
    return value[:10] if all_day else value


def _validate_values(record):
    if not isinstance(record, dict) or set(record) != {'kind', 'id', 'values'}:
        raise ValueError('Invalid calendar record')
    if record['kind'] != 'calendar':
        raise ValueError('Invalid calendar record')
    event_id = _identifier(record['id'], 'event identifier')
    values = record['values']
    fields = [{'calendar', 'event'}, {'calendar', 'event', 'project_id'}]
    if not isinstance(values, dict) or set(values) not in fields:
        raise ValueError('Invalid calendar values')
    project = values.get('project_id')
    if 'project_id' in values and (
        not isinstance(project, str) or not _PROJECT_RE.fullmatch(project) or project in ('.', '..')
    ):
        raise ValueError('Invalid event project')
    calendar, event = values['calendar'], values['event']
    if not isinstance(calendar, dict) or set(calendar) != _CALENDAR_FIELDS:
        raise ValueError('Invalid calendar metadata')
    calendar_id = _identifier(calendar['id'], 'calendar identifier')
    name = _text(calendar['name'], 'calendar name', MAX_NAME, allow_empty=False)
    color = calendar['color']
    if color is not None and (not isinstance(color, str) or not _COLOR_RE.fullmatch(color)):
        raise ValueError('Invalid calendar color')
    if not isinstance(event, dict) or set(event) != _EVENT_FIELDS:
        raise ValueError('Invalid event values')

    checked = dict(event)
    checked['summary'] = _text(event['summary'], 'summary', MAX_SUMMARY)
    checked['description'] = _text(event['description'], 'description', MAX_DESCRIPTION)
    checked['location'] = _text(event['location'], 'location', MAX_LOCATION)
    checked['dtstart'] = _date_value(event['dtstart'], 'start')
    checked['dtend'] = _date_value(event['dtend'], 'end')
    start = datetime.fromisoformat(checked['dtstart'])
    end = datetime.fromisoformat(checked['dtend'])
    if end < start:
        raise ValueError('Invalid event range')
    for field in ('all_day', 'is_utc'):
        if type(event[field]) is not bool:
            raise ValueError(f'Invalid {field}')
    checked['rrule'] = _text(event['rrule'], 'recurrence rule', MAX_RRULE)
    exdates = _text(event['recurrence_exdates'], 'recurrence dates', MAX_EXDATES)
    try:
        parsed = json.loads(exdates) if exdates else []
    except (json.JSONDecodeError, RecursionError):
        raise ValueError('Invalid recurrence dates') from None
    if not isinstance(parsed, list) or len(parsed) > 1000:
        raise ValueError('Invalid recurrence dates')
    parsed = [_left_out_date(item, event['all_day']) for item in parsed]
    if len(parsed) != len(set(parsed)):
        raise ValueError('Invalid recurrence dates')
    checked['recurrence_exdates'] = json.dumps(sorted(parsed), separators=(',', ':')) if parsed else ''
    checked['color'] = event['color']
    if checked['color'] is not None and (
        not isinstance(checked['color'], str) or not _COLOR_RE.fullmatch(checked['color'])
    ):
        raise ValueError('Invalid event color')
    if event['status'] not in ('confirmed', 'cancelled'):
        raise ValueError('Invalid event status')
    if event['importance'] not in ('low', 'normal', 'high', 'critical'):
        raise ValueError('Invalid event importance')
    event_type = event['event_type']
    if event_type is not None and event_type not in _EVENT_TYPES:
        raise ValueError('Invalid event type')
    reminder = event['reminder_minutes']
    if reminder is not None and (type(reminder) is not int or not 0 <= reminder <= 10080):
        raise ValueError('Invalid reminder')
    checked_values = {'calendar': {'id': calendar_id, 'name': name, 'color': color}, 'event': checked}
    if project is not None:
        checked_values['project_id'] = project
    return event_id, calendar_id, checked_values


def normalize(record):
    """Validate and return a detached canonical record, or raise ``ValueError``."""
    event_id, _, values = _validate_values(record)
    return {'kind': 'calendar', 'id': event_id, 'values': values}


def _filings(db, owner, event_ids=None):
    """{event id: project id} for this person's filed appointments."""
    from myai.base.database import ProjectEvent

    with db.no_autoflush:
        query = db.query(ProjectEvent.event_uid, ProjectEvent.project_id).filter(ProjectEvent.owner == owner)
        if event_ids is not None:
            query = query.filter(ProjectEvent.event_uid.in_(list(event_ids)))
        return dict(query.all())


def _project_here(db, owner, project_id):
    """An incoming filing needs the person's own project on this device (it arrives before the events)."""
    from myai.base.database import Project

    with db.no_autoflush:
        return db.query(Project.id).filter(Project.id == project_id, Project.owner == owner).first() is not None


def _file(db, owner, event_id, project_id):
    """Set the filing of one appointment exactly to ``project_id`` (None: not filed)."""
    from myai.base.database import ProjectEvent

    statement = delete(ProjectEvent).where(ProjectEvent.event_uid == event_id)
    db.execute(statement.execution_options(synchronize_session=False))
    if project_id is not None:
        db.execute(ProjectEvent.__table__.insert().values(event_uid=event_id, owner=owner, project_id=project_id))


def _event_values(row):
    return {
        'summary': row.summary or '',
        'description': row.description or '',
        'location': row.location or '',
        'dtstart': row.dtstart.isoformat(),
        'dtend': row.dtend.isoformat(),
        'all_day': bool(row.all_day),
        'is_utc': bool(row.is_utc),
        'rrule': row.rrule or '',
        'recurrence_exdates': row.recurrence_exdates or '',
        'color': row.color,
        'status': row.status or 'confirmed',
        'importance': row.importance or 'normal',
        'event_type': row.event_type,
        'reminder_minutes': row.reminder_minutes,
    }


def _local_calendar(calendar, owner=None):
    return (
        (owner is None or calendar.owner == owner)
        and calendar.source == 'local'
        and not calendar.read_only
        and not calendar.account_id
        and not calendar.caldav_base_url
        and not calendar.remote_id
    )


def _portable(calendar, event):
    return (
        _local_calendar(calendar)
        and event.origin in (None, '', 'local')
        and not any(
            (
                event.remote_href,
                event.remote_etag,
                event.caldav_sync_pending,
                event.remote_id,
                event.organizer,
                event.attendees,
                event.response_status,
                event.online_meeting_url,
            )
        )
    )


def export_with_blocked(db, owner, *, limit):
    """Return portable records and IDs that must not be treated as deletions.

    The size limit is fail-closed: no partial export is ever returned. External
    calendars are not counted as intended local records. Every owner-local row
    that cannot be represented is returned as blocked by ID.
    """
    _identifier(owner, 'owner')
    if type(limit) is not int or not 1 <= limit <= MAX_RECORDS:
        raise ValueError('Invalid limit')
    from myai.base.database import CalendarCal, CalendarEvent

    attrs_cal = {p.key for p in inspect(CalendarCal).column_attrs}
    attrs_event = {p.key for p in inspect(CalendarEvent).column_attrs}
    required_cal = {'id', 'owner', 'name', 'color', 'source', 'account_id', 'caldav_base_url', 'remote_id', 'read_only'}
    required_event = _EVENT_FIELDS | {
        'uid',
        'calendar_id',
        'origin',
        'remote_href',
        'remote_etag',
        'caldav_sync_pending',
        'remote_id',
        'organizer',
        'attendees',
        'response_status',
        'online_meeting_url',
    }
    if not required_cal <= attrs_cal or not required_event <= attrs_event:
        raise ValueError('Unsupported calendar schema')
    with db.no_autoflush:
        rows = (
            db.query(CalendarEvent, CalendarCal)
            .join(CalendarCal, CalendarEvent.calendar_id == CalendarCal.id)
            .filter(CalendarCal.owner == owner, CalendarCal.source == 'local')
            .order_by(CalendarEvent.uid)
            .limit(limit + 1)
            .all()
        )
    if len(rows) > limit:
        raise ValueError('Too many local calendar events')
    records, blocked = [], []
    filed = _filings(db, owner)
    for event, calendar in rows:
        if not _portable(calendar, event):
            blocked.append(_identifier(event.uid, 'event identifier'))
            continue
        try:
            row_id = _identifier(event.uid, 'event identifier')
            metadata = {
                'id': _identifier(calendar.id, 'calendar identifier'),
                'name': calendar.name,
                'color': calendar.color,
            }
            values = {'calendar': metadata, 'event': _event_values(event)}
            if event.uid in filed:
                values['project_id'] = filed[event.uid]
            record = normalize({'kind': 'calendar', 'id': row_id, 'values': values})
        except ValueError:
            blocked.append(_identifier(event.uid, 'event identifier'))
            continue
        records.append(record)
    return records, sorted(set(blocked))


def export_records(db, owner, *, limit):
    """Compatibility wrapper returning portable records and an excluded count."""
    records, blocked = export_with_blocked(db, owner, limit=limit)
    return records, len(blocked)


def _owned_event(db, owner, event_id):
    from myai.base.database import CalendarCal, CalendarEvent

    with db.no_autoflush:
        rows = (
            db.query(CalendarEvent, CalendarCal)
            .join(CalendarCal, CalendarEvent.calendar_id == CalendarCal.id)
            .filter(CalendarEvent.uid == event_id)
            .all()
        )
    if not rows:
        return None
    event, calendar = rows[0]
    if calendar.owner != owner or calendar.source != 'local' or not _portable(calendar, event):
        return False
    return event, calendar


def current(db, owner, record):
    """Classify a record without writing: same, different, missing, or blocked."""
    _identifier(owner, 'owner')
    record = normalize(record)
    event_id, calendar_id, values = _validate_values(record)
    found = _owned_event(db, owner, event_id)
    if found is False:
        return 'blocked'
    if found is None:
        from myai.base.database import CalendarCal

        with db.no_autoflush:
            calendar = db.query(CalendarCal).filter_by(id=calendar_id).one_or_none()
        if calendar is not None and not _local_calendar(calendar, owner):
            return 'blocked'
        return 'missing'
    event, calendar = found
    if calendar.id != calendar_id:
        return 'different'
    current_values = {
        'calendar': {'id': calendar.id, 'name': calendar.name, 'color': calendar.color},
        'event': _event_values(event),
    }
    if (project := _filings(db, owner, [event.uid]).get(event.uid)) is not None:
        current_values['project_id'] = project
    try:
        current_record = normalize({'kind': 'calendar', 'id': event.uid, 'values': current_values})
    except ValueError:
        return 'blocked'
    return 'same' if current_record == record else 'different'


def add_missing(db, owner, record, *, require_catalog=False):
    """Stage one missing event, returning False if it ceased to be missing.

    The caller owns commit/rollback. A foreign or connected calendar/event ID
    collision raises ``ValueError``; no conflicting row is overwritten. So does
    a filing in a project this person does not have on this device.
    """
    _identifier(owner, 'owner')
    record = normalize(record)
    state = current(db, owner, record)
    if state == 'blocked':
        raise ValueError('Calendar record is blocked')
    if state != 'missing':
        return False
    from myai.base.database import CalendarCal, CalendarEvent

    event_id, calendar_id, values = _validate_values(record)
    project = values.get('project_id')
    if project is not None and not _project_here(db, owner, project):
        raise ValueError('Calendar record is blocked')
    calendar = db.query(CalendarCal).filter_by(id=calendar_id).one_or_none()
    if calendar is None:
        if require_catalog:
            return False
        metadata = values['calendar']
        calendar = CalendarCal(
            id=calendar_id,
            owner=owner,
            name=metadata['name'],
            color=metadata['color'] or '#5b8abf',
            source='local',
            read_only=False,
        )
        db.add(calendar)
        db.flush()
    elif not _local_calendar(calendar, owner):
        raise ValueError('Calendar record is blocked')
    # Recheck after creating/flushing the calendar; the primary key may have
    # appeared since the first classification in a concurrent session.
    state = current(db, owner, record)
    if state == 'blocked':
        raise ValueError('Calendar record is blocked')
    if state != 'missing':
        return False
    event = dict(values['event'])
    event['dtstart'] = datetime.fromisoformat(event['dtstart'])
    event['dtend'] = datetime.fromisoformat(event['dtend'])
    db.add(CalendarEvent(uid=event_id, calendar_id=calendar_id, **event, origin=None))
    db.flush()
    # A filing left behind by an appointment with this ID never becomes this one's.
    _file(db, owner, event_id, project)
    return True


def _same_expected_event(event, expected, filing):
    """Match event content and calendar ID, deliberately ignoring local names/colors.

    ``filing``: the project the appointment is filed in here; it must match too.
    """
    event_id, calendar_id, values = _validate_values(expected)
    if event.uid != event_id or event.calendar_id != calendar_id:
        return False
    if filing != values.get('project_id'):
        return False
    try:
        actual = normalize(
            {
                'kind': 'calendar',
                'id': event.uid,
                'values': {
                    'calendar': values['calendar'],
                    'event': _event_values(event),
                },
            }
        )
    except ValueError:
        return False
    return actual['values']['event'] == values['event']


def _raw_row_conditions(model, instance):
    """Compare every stored column to the value observed before conditional DML."""
    return [
        column.is_(None) if getattr(instance, column.key) is None else column == getattr(instance, column.key)
        for column in model.__table__.columns
    ]


def _safe_calendar_conditions(CalendarCal, calendar_id, owner):
    return (
        CalendarCal.id == calendar_id,
        CalendarCal.owner == owner,
        CalendarCal.source == 'local',
        CalendarCal.read_only.is_(False),
        CalendarCal.account_id.is_(None),
        CalendarCal.caldav_base_url.is_(None),
        CalendarCal.remote_id.is_(None),
    )


def _execute_cas(db, statement):
    """Small seam for deterministic race testing; caller owns the transaction."""
    with db.no_autoflush:
        return db.execute(statement.execution_options(synchronize_session=False))


def _alarm_fields(record):
    event = record['values']['event']
    return tuple(
        event[name]
        for name in (
            'dtstart',
            'dtend',
            'all_day',
            'is_utc',
            'rrule',
            'recurrence_exdates',
            'reminder_minutes',
            'status',
        )
    )


def apply_change(db, owner, existing, incoming, *, require_catalog=False):
    """Conditionally stage a local add, update, or delete after state verification.

    ``existing`` is the exact event state the caller believes is currently at
    this device; ``incoming`` is the peer's desired state. Either may be None.
    Return ``{'status': ..., 'event_id': ..., 'reschedule_alarm': bool}``.
    Status is added, updated, deleted, same, conflict, blocked, or unchanged.
    The caller owns commit/rollback and performs native alarm rescheduling when
    ``reschedule_alarm`` is true. No calendar name/color or ``last_pinged`` is
    overwritten; a successful event update replaces only portable event fields
    and, with ``with_projects``, the project the appointment is filed in. A
    deleted appointment always takes its filing along.
    """
    _identifier(owner, 'owner')
    old = normalize(existing) if existing is not None else None
    new = normalize(incoming) if incoming is not None else None
    if old is None and new is None:
        return {'status': 'unchanged', 'event_id': None, 'reschedule_alarm': False}
    if old is not None and new is not None and old['id'] != new['id']:
        raise ValueError('Calendar change IDs do not match')
    record = old or new
    event_id = record['id']
    from myai.base.database import CalendarCal, CalendarEvent

    touched = set(db.new) | set(db.dirty) | set(db.deleted)
    relevant_calendar_ids = {record['values']['calendar']['id']}
    if old is not None:
        relevant_calendar_ids.add(old['values']['calendar']['id'])
    if new is not None:
        relevant_calendar_ids.add(new['values']['calendar']['id'])
    for instance in touched:
        if isinstance(instance, CalendarEvent) and instance.uid == event_id:
            return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
        if (
            isinstance(instance, CalendarCal)
            and instance.id in relevant_calendar_ids
            and (instance in db.new or instance in db.deleted or db.is_modified(instance, include_collections=False))
        ):
            return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
    with db.no_autoflush:
        found_rows = (
            db.query(CalendarEvent, CalendarCal)
            .join(CalendarCal, CalendarEvent.calendar_id == CalendarCal.id)
            .filter(CalendarEvent.uid == event_id)
            .populate_existing()
            .all()
        )
    if len(found_rows) > 1:
        return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
    if not found_rows:
        found = None
    else:
        found = found_rows[0]
        if found[1].owner != owner or not _portable(found[1], found[0]):
            return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
    event_and_calendar = found

    if old is None:
        if event_and_calendar is not None:
            return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
        try:
            inserted = add_missing(db, owner, new, require_catalog=require_catalog)
        except ValueError:
            return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
        return {'status': 'added' if inserted else 'conflict', 'event_id': event_id, 'reschedule_alarm': bool(inserted)}

    if event_and_calendar is None:
        # A remote delete is safe only while the exact expected row still exists.
        if new is None:
            return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
        return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
    event, calendar = event_and_calendar
    filing = _filings(db, owner, [event_id]).get(event_id)
    if not _same_expected_event(event, old, filing):
        # An already-applied change is idempotent; any other difference is a conflict.
        if new is not None:
            try:
                if _same_expected_event(event, new, filing):
                    return {'status': 'same', 'event_id': event_id, 'reschedule_alarm': False}
            except ValueError:
                pass
        return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}

    if new is None:
        conditions = _raw_row_conditions(CalendarEvent, event)
        old_calendar_is_safe = (
            select(CalendarCal.id).where(*_safe_calendar_conditions(CalendarCal, calendar.id, owner)).exists()
        )
        statement = delete(CalendarEvent).where(
            *conditions, CalendarEvent.calendar_id == calendar.id, old_calendar_is_safe
        )
        result = _execute_cas(db, statement)
        if result.rowcount != 1:
            return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
        # This delete bypasses the ORM hook that removes the filing of a deleted appointment.
        _file(db, owner, event_id, None)
        db.expire_all()
        return {'status': 'deleted', 'event_id': event_id, 'reschedule_alarm': True}

    _, target_calendar_id, target_values = _validate_values(new)
    target_project = target_values.get('project_id')
    if target_project is not None and target_project != filing and not _project_here(db, owner, target_project):
        return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
    target_calendar = db.query(CalendarCal).filter_by(id=target_calendar_id).populate_existing().one_or_none()
    if target_calendar is not None and not _local_calendar(target_calendar, owner):
        return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
    temporary_calendar = False
    if target_calendar is None:
        if require_catalog:
            return {'status': 'blocked', 'event_id': event_id, 'reschedule_alarm': False}
        # Stage this in the caller's outer transaction. If the CAS below loses
        # a race, remove the unused row before returning the conflict.
        metadata = target_values['calendar']
        target_calendar = CalendarCal(
            id=target_calendar_id,
            owner=owner,
            name=metadata['name'],
            color=metadata['color'] or '#5b8abf',
            source='local',
            read_only=False,
        )
        db.add(target_calendar)
        db.flush()
        temporary_calendar = True
    old_alarm_state = _alarm_fields(old)
    new_alarm_state = _alarm_fields(new)
    event_values = {}
    for name, value in target_values['event'].items():
        if name in ('dtstart', 'dtend'):
            value = datetime.fromisoformat(value)
        event_values[name] = value
    conditions = _raw_row_conditions(CalendarEvent, event)
    old_calendar_is_safe = (
        select(CalendarCal.id).where(*_safe_calendar_conditions(CalendarCal, calendar.id, owner)).exists()
    )
    target_is_safe = (
        select(CalendarCal.id).where(*_safe_calendar_conditions(CalendarCal, target_calendar_id, owner)).exists()
    )
    statement = (
        update(CalendarEvent)
        .where(*conditions, CalendarEvent.calendar_id == calendar.id, old_calendar_is_safe, target_is_safe)
        .values(calendar_id=target_calendar_id, **event_values)
    )
    result = _execute_cas(db, statement)
    if result.rowcount != 1:
        if temporary_calendar:
            db.delete(target_calendar)
            db.flush()
        return {'status': 'conflict', 'event_id': event_id, 'reschedule_alarm': False}
    if target_project != filing:
        _file(db, owner, event_id, target_project)
    db.expire_all()
    return {'status': 'updated', 'event_id': event_id, 'reschedule_alarm': old_alarm_state != new_alarm_state}
