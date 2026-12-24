import sys
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]

from myai.base.database import CalendarCal, CalendarEvent, Project, ProjectEvent
from myai.app import device_calendar_records as records


def _engine():
    """The calendar and the filings of appointments in projects, as every device has them."""
    engine = create_engine('sqlite:///:memory:')
    for model in (CalendarCal, CalendarEvent, Project, ProjectEvent):
        model.__table__.create(engine)
    return engine


@pytest.fixture
def db():
    engine = _engine()
    with Session(engine) as session:
        yield session
    engine.dispose()


def sample(*, id='evt-1', calendar_id='cal-a', **changes):
    event = {
        'summary': 'Synthetic appointment',
        'description': 'Bring a notebook',
        'location': 'Room 2',
        'dtstart': '2026-12-01T09:15:00',
        'dtend': '2026-12-01T10:00:00',
        'all_day': False,
        'is_utc': True,
        'rrule': 'FREQ=WEEKLY;COUNT=4',
        'recurrence_exdates': '["2026-12-08T09:15"]',
        'color': '#123abc',
        'status': 'confirmed',
        'importance': 'high',
        'event_type': 'work',
        'reminder_minutes': 0,
    }
    event.update(changes)
    return {
        'kind': 'calendar',
        'id': id,
        'values': {
            'calendar': {'id': calendar_id, 'name': 'Synthetic calendar', 'color': '#abcdef'},
            'event': event,
        },
    }


def test_export_import_round_trip_preserves_event_settings_and_calendar(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Synthetic calendar', color='#abcdef', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Synthetic appointment',
            description='Bring a notebook',
            location='Room 2',
            dtstart=datetime(2026, 12, 1, 9, 15),
            dtend=datetime(2026, 12, 1, 10),
            is_utc=True,
            rrule='FREQ=WEEKLY;COUNT=4',
            recurrence_exdates='["2026-12-08T09:15"]',
            color='#123abc',
            importance='high',
            event_type='work',
            reminder_minutes=0,
        )
    )
    db.flush()
    exported, excluded = records.export_records(db, 'alice', limit=10)
    assert excluded == 0
    assert exported == [records.normalize(sample())]

    target_engine = _engine()
    with Session(target_engine) as target:
        assert records.current(target, 'alice', exported[0]) == 'missing'
        assert records.add_missing(target, 'alice', exported[0]) is True
        target.flush()
        assert records.current(target, 'alice', exported[0]) == 'same'
        cal = target.get(CalendarCal, 'cal-a')
        event = target.get(CalendarEvent, 'evt-1')
        assert (cal.owner, cal.name, cal.color, cal.source) == ('alice', 'Synthetic calendar', '#abcdef', 'local')
        assert (event.dtstart, event.dtend, event.all_day, event.is_utc) == (
            datetime(2026, 12, 1, 9, 15),
            datetime(2026, 12, 1, 10),
            False,
            True,
        )
        assert (event.rrule, event.recurrence_exdates, event.reminder_minutes) == (
            'FREQ=WEEKLY;COUNT=4',
            '["2026-12-08T09:15"]',
            0,
        )
        assert event.origin is None and event.remote_id is None and event.attendees is None
    target_engine.dispose()


def test_all_day_event_uses_calendar_dates_without_losing_flag(db):
    value = sample(
        all_day=True,
        dtstart='2026-12-24',
        dtend='2026-12-25',
        is_utc=False,
        rrule='',
        recurrence_exdates='',
        reminder_minutes=15,
    )
    normalized = records.normalize(value)
    assert normalized['values']['event']['dtstart'] == '2026-12-24T00:00:00'
    assert normalized['values']['event']['dtend'] == '2026-12-25T00:00:00'
    assert records.add_missing(db, 'alice', normalized)
    db.flush()
    event = db.get(CalendarEvent, 'evt-1')
    assert event.all_day is True and event.is_utc is False
    assert (event.dtstart, event.dtend) == (datetime(2026, 12, 24), datetime(2026, 12, 25))
    assert event.reminder_minutes == 15
    assert records.current(db, 'alice', normalized) == 'same'


def test_export_is_owner_scoped_and_excludes_external_or_provider_state(db):
    db.add_all(
        [
            CalendarCal(id='alice-local', owner='alice', name='Local', source='local'),
            CalendarCal(id='alice-google', owner='alice', name='Google', source='google'),
            CalendarCal(id='bob-local', owner='bob', name='Bob', source='local'),
        ]
    )
    base = dict(summary='synthetic', dtstart=datetime(2026, 12, 1, 9), dtend=datetime(2026, 12, 1, 10))
    db.add_all(
        [
            CalendarEvent(uid='local-ok', calendar_id='alice-local', **base),
            CalendarEvent(uid='local-provider', calendar_id='alice-local', remote_id='remote-x', **base),
            CalendarEvent(uid='cloud', calendar_id='alice-google', **base),
            CalendarEvent(uid='bob', calendar_id='bob-local', **base),
        ]
    )
    db.flush()
    found, excluded = records.export_records(db, 'alice', limit=10)
    assert [item['id'] for item in found] == ['local-ok']
    assert excluded == 1


def test_export_with_blocked_preserves_ids_for_unsupported_local_events(db):
    db.add(CalendarCal(id='local', owner='alice', name='Local', source='local'))
    db.add(CalendarCal(id='external', owner='alice', name='External', source='google'))
    db.add_all(
        [
            CalendarEvent(
                uid='supported',
                calendar_id='local',
                summary='ok',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
            CalendarEvent(
                uid='blocked-me',
                calendar_id='local',
                summary='has remote identity',
                remote_id='provider-object',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
            CalendarEvent(
                uid='not-in-local-scope',
                calendar_id='external',
                summary='external',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
        ]
    )
    db.flush()
    exported, blocked = records.export_with_blocked(db, 'alice', limit=10)
    assert [item['id'] for item in exported] == ['supported']
    assert blocked == ['blocked-me']


def test_conflicts_and_ownership_are_blocked_without_overwrite(db):
    db.add_all(
        [
            CalendarCal(id='cal-a', owner='alice', name='My local', source='local'),
            CalendarCal(id='cal-b', owner='bob', name='Bob', source='local'),
        ]
    )
    db.add_all(
        [
            CalendarEvent(
                uid='occupied',
                calendar_id='cal-b',
                summary='Bob data',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
            CalendarEvent(
                uid='change',
                calendar_id='cal-a',
                summary='Original',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
        ]
    )
    db.flush()
    occupied = sample(id='occupied')
    changed = sample(id='change', summary='Different')
    assert records.current(db, 'alice', occupied) == 'blocked'
    assert records.current(db, 'alice', changed) == 'different'
    with pytest.raises(ValueError):
        records.add_missing(db, 'alice', occupied)
    assert db.get(CalendarEvent, 'occupied').summary == 'Bob data'
    # Existing owner-local calendar metadata is never silently renamed.
    new_event = sample(id='new-event')
    assert records.add_missing(db, 'alice', new_event)
    db.flush()
    assert db.get(CalendarCal, 'cal-a').name == 'My local'


@pytest.mark.parametrize(
    'bad',
    [
        lambda r: r.update(extra='ignored'),
        lambda r: r['values']['event'].update(attendees='[]'),
        lambda r: r['values']['event'].update(reminder_minutes=True),
        lambda r: r['values']['event'].update(dtend='2026-12-01T08:00:00'),
        lambda r: r['values']['event'].update(description='x' * (records.MAX_DESCRIPTION + 1)),
        lambda r: r['values']['calendar'].update(remote_id='provider-event'),
    ],
)
def test_normalize_rejects_unknown_or_invalid_fields(bad):
    value = sample()
    bad(value)
    with pytest.raises(ValueError):
        records.normalize(value)


def test_existing_local_calendar_keeps_name_and_duplicate_recheck_is_idempotent(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Existing name', source='local'))
    db.flush()
    value = sample()
    assert records.add_missing(db, 'alice', value)
    db.flush()
    assert not records.add_missing(db, 'alice', value)
    assert db.get(CalendarCal, 'cal-a').name == 'Existing name'


def test_export_limit_fails_instead_of_returning_partial_records(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Local', source='local'))
    db.add_all(
        [
            CalendarEvent(
                uid=f'e-{i}',
                calendar_id='cal-a',
                summary='Synthetic',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            )
            for i in range(2)
        ]
    )
    db.flush()
    with pytest.raises(ValueError):
        records.export_records(db, 'alice', limit=1)


def test_apply_change_updates_only_after_expected_match_and_marks_alarm_reschedule(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Locally renamed', color='#111111', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Old title',
            description='old',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
            rrule='',
            reminder_minutes=15,
            last_pinged=datetime(2026, 11, 20, 8),
        )
    )
    db.flush()
    old = sample(
        summary='Old title',
        description='old',
        location='',
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
        is_utc=False,
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=15,
    )
    # Calendar name/color in the expected snapshot are historical metadata; local metadata wins.
    incoming = sample(
        summary='New title',
        description='updated',
        location='',
        dtstart='2026-12-01T10:00:00',
        dtend='2026-12-01T11:00:00',
        is_utc=False,
        rrule='FREQ=DAILY;COUNT=3',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=0,
    )
    result = records.apply_change(db, 'alice', old, incoming)
    assert result == {'status': 'updated', 'event_id': 'evt-1', 'reschedule_alarm': True}
    db.flush()
    event = db.get(CalendarEvent, 'evt-1')
    assert (event.summary, event.dtstart, event.rrule, event.reminder_minutes) == (
        'New title',
        datetime(2026, 12, 1, 10),
        'FREQ=DAILY;COUNT=3',
        0,
    )
    assert event.last_pinged == datetime(2026, 11, 20, 8)
    assert (db.get(CalendarCal, 'cal-a').name, db.get(CalendarCal, 'cal-a').color) == ('Locally renamed', '#111111')


def test_apply_change_stale_or_conflicting_snapshot_never_writes(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Local', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Newer local text',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
            reminder_minutes=5,
        )
    )
    db.flush()
    stale = sample(
        summary='Old snapshot',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=5,
        is_utc=False,
    )
    incoming = sample(
        summary='Remote overwrite',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=0,
        is_utc=False,
    )
    result = records.apply_change(db, 'alice', stale, incoming)
    assert result['status'] == 'conflict' and result['reschedule_alarm'] is False
    db.flush()
    assert db.get(CalendarEvent, 'evt-1').summary == 'Newer local text'
    assert db.get(CalendarEvent, 'evt-1').reminder_minutes == 5


def test_apply_change_deletes_only_exact_expected_local_record(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Local', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Delete me',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
        )
    )
    db.flush()
    expected = sample(
        summary='Delete me',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    result = records.apply_change(db, 'alice', expected, None)
    assert result == {'status': 'deleted', 'event_id': 'evt-1', 'reschedule_alarm': True}
    db.flush()
    assert db.get(CalendarEvent, 'evt-1') is None
    assert db.get(CalendarCal, 'cal-a') is not None


def test_apply_change_moves_event_and_creates_missing_local_calendar(db):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Old local', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Before move',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
        )
    )
    db.flush()
    old = sample(
        summary='Before move',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    incoming = sample(
        id='evt-1',
        calendar_id='cal-b',
        summary='After move',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    result = records.apply_change(db, 'alice', old, incoming)
    assert result == {'status': 'updated', 'event_id': 'evt-1', 'reschedule_alarm': False}
    db.flush()
    assert db.get(CalendarEvent, 'evt-1').calendar_id == 'cal-b'
    destination = db.get(CalendarCal, 'cal-b')
    assert (destination.owner, destination.source, destination.name) == ('alice', 'local', 'Synthetic calendar')


def test_apply_change_race_removes_temporary_destination_calendar(db, monkeypatch):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Old local', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Snapshot',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
        )
    )
    db.flush()
    old = sample(
        summary='Snapshot',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    incoming = sample(
        id='evt-1',
        calendar_id='cal-b',
        summary='Peer update',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    execute_cas = records._execute_cas

    def write_after_read(session, statement):
        session.execute(
            update(CalendarEvent).where(CalendarEvent.uid == 'evt-1').values(summary='Racer'),
            execution_options={'synchronize_session': False},
        )
        return execute_cas(session, statement)

    monkeypatch.setattr(records, '_execute_cas', write_after_read)
    result = records.apply_change(db, 'alice', old, incoming)
    assert result == {'status': 'conflict', 'event_id': 'evt-1', 'reschedule_alarm': False}
    db.expire_all()
    assert db.get(CalendarEvent, 'evt-1').summary == 'Racer'
    assert db.get(CalendarCal, 'cal-b') is None


def test_apply_change_blocks_provider_owned_and_foreign_rows(db):
    db.add_all(
        [
            CalendarCal(id='cloud', owner='alice', name='Cloud', source='google'),
            CalendarCal(id='bob', owner='bob', name='Bob', source='local'),
        ]
    )
    db.add_all(
        [
            CalendarEvent(
                uid='cloud-event',
                calendar_id='cloud',
                summary='Cloud data',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
            CalendarEvent(
                uid='bob-event',
                calendar_id='bob',
                summary='Bob data',
                dtstart=datetime(2026, 12, 1, 9),
                dtend=datetime(2026, 12, 1, 10),
            ),
        ]
    )
    db.flush()
    for identifier in ('cloud-event', 'bob-event'):
        result = records.apply_change(db, 'alice', None, sample(id=identifier))
        assert result['status'] == 'blocked'
    db.flush()
    assert db.get(CalendarEvent, 'cloud-event').summary == 'Cloud data'
    assert db.get(CalendarEvent, 'bob-event').summary == 'Bob data'


@pytest.mark.parametrize('operation', ['update', 'delete'])
def test_apply_change_cas_rejects_writer_between_read_and_write(db, monkeypatch, operation):
    db.add(CalendarCal(id='cal-a', owner='alice', name='Local', source='local'))
    db.add(
        CalendarEvent(
            uid='evt-1',
            calendar_id='cal-a',
            summary='Snapshot',
            dtstart=datetime(2026, 12, 1, 9),
            dtend=datetime(2026, 12, 1, 10),
        )
    )
    db.flush()
    old = sample(
        summary='Snapshot',
        location='',
        description='',
        rrule='',
        recurrence_exdates='',
        color=None,
        importance='normal',
        event_type=None,
        reminder_minutes=None,
        is_utc=False,
        dtstart='2026-12-01T09:00:00',
        dtend='2026-12-01T10:00:00',
    )
    incoming = (
        None
        if operation == 'delete'
        else sample(
            summary='Peer update',
            location='',
            description='',
            rrule='',
            recurrence_exdates='',
            color=None,
            importance='normal',
            event_type=None,
            reminder_minutes=None,
            is_utc=False,
            dtstart='2026-12-01T09:00:00',
            dtend='2026-12-01T10:00:00',
        )
    )
    execute_cas = records._execute_cas
    raced = False

    def write_after_read(session, statement):
        nonlocal raced
        if not raced:
            raced = True
            session.execute(
                update(CalendarEvent).where(CalendarEvent.uid == 'evt-1').values(summary='Racer'),
                execution_options={'synchronize_session': False},
            )
        return execute_cas(session, statement)

    monkeypatch.setattr(records, '_execute_cas', write_after_read)
    result = records.apply_change(db, 'alice', old, incoming)
    assert result == {'status': 'conflict', 'event_id': 'evt-1', 'reschedule_alarm': False}
    db.expire_all()
    assert db.get(CalendarEvent, 'evt-1').summary == 'Racer'
