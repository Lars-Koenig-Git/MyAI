import sys
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session

from myai.base.database import CalendarCal, CalendarEvent
from myai.app import device_calendar_catalog as catalog


@pytest.fixture
def db():
    engine = create_engine('sqlite:///:memory:')
    CalendarCal.__table__.create(engine)
    CalendarEvent.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def record(identifier='cal', name='Local', color='#abcdef'):
    return {'kind': 'calendar_catalog', 'id': identifier, 'values': {'name': name, 'color': color}}


def event(identifier='event', calendar='cal'):
    return CalendarEvent(
        uid=identifier,
        calendar_id=calendar,
        summary='synthetic',
        dtstart=datetime(2026, 12, 1),
        dtend=datetime(2026, 12, 2),
    )


def test_roundtrip_null_color_and_timestamps(db):
    value = record(color=None)
    assert catalog.apply_change(db, 'alice', None, value)
    row = db.get(CalendarCal, 'cal')
    assert row.color is None
    created, updated = row.created_at, row.updated_at
    assert catalog.export_with_blocked(db, 'alice', limit=10) == ([value], [])
    changed = record(name='Renamed', color='#123456')
    assert catalog.apply_change(db, 'alice', value, changed)
    row = db.get(CalendarCal, 'cal')
    assert (row.id, row.created_at, row.updated_at) == ('cal', created, updated)
    assert catalog.apply_change(db, 'alice', changed, None)
    assert db.get(CalendarCal, 'cal') is None


def test_scope_blocking_and_known_provenance_changes(db):
    db.add_all(
        [
            CalendarCal(id='local', owner='alice', name='Local', source='local'),
            CalendarCal(id='invalid', owner='alice', name='', source='local'),
            CalendarCal(id='cloud', owner='alice', name='Cloud', source='google'),
            CalendarCal(id='bound', owner='alice', name='Bound', source='local', remote_id='x'),
            CalendarCal(id='other', owner='bob', name='Other', source='local'),
        ]
    )
    db.flush()
    assert catalog.identifiers(db, 'alice', limit=10) == ['invalid', 'local']
    records, blocked = catalog.export_with_blocked(db, 'alice', limit=10, known_ids=['cloud', 'other', 'missing'])
    assert [r['id'] for r in records] == ['local']
    assert blocked == ['cloud', 'invalid', 'other']
    assert not catalog.apply_change(db, 'alice', None, record(identifier='other'))
    assert not catalog.apply_change(db, 'alice', None, record(identifier='bound'))
    assert db.get(CalendarCal, 'other').owner == 'bob'


def test_budget_priority_and_limits(db):
    db.add_all([CalendarCal(id=i, owner='alice', name='Local', source='local') for i in ('a', 'b')])
    db.flush()
    exported, blocked = catalog.export_with_blocked(db, 'alice', limit=1, priority=['b'])
    assert [r['id'] for r in exported] == ['b'] and blocked == ['a']
    assert catalog.export_with_blocked(db, 'alice', limit=10, byte_budget=0)[1] == ['a', 'b']
    with pytest.raises(ValueError):
        catalog.identifiers(db, 'alice', limit=1)
    with pytest.raises(ValueError):
        catalog.export_with_blocked(db, 'alice', limit=10, byte_budget=-1)


def test_nonempty_calendar_never_deleted_even_if_event_inserted_after_read(db, monkeypatch):
    db.add(CalendarCal(id='cal', owner='alice', name='Local', color='#abcdef', source='local'))
    db.flush()
    execute = catalog._execute_cas

    def race(session, statement):
        session.add(event())
        session.flush()
        return execute(session, statement)

    monkeypatch.setattr(catalog, '_execute_cas', race)
    assert not catalog.apply_change(db, 'alice', record(), None)
    assert db.get(CalendarCal, 'cal') is not None
    assert db.get(CalendarEvent, 'event') is not None


@pytest.mark.parametrize('delete', [False, True])
def test_cas_rejects_changed_row_after_read(db, monkeypatch, delete):
    db.add(CalendarCal(id='cal', owner='alice', name='Local', color='#abcdef', source='local'))
    db.flush()
    execute = catalog._execute_cas

    def race(session, statement):
        session.execute(
            update(CalendarCal).where(CalendarCal.id == 'cal').values(name='Racer'),
            execution_options={'synchronize_session': False},
        )
        return execute(session, statement)

    monkeypatch.setattr(catalog, '_execute_cas', race)
    assert not catalog.apply_change(db, 'alice', record(), None if delete else record(name='Remote'))
    db.expire_all()
    assert db.get(CalendarCal, 'cal').name == 'Racer'


@pytest.mark.parametrize(
    'value', [record(name=''), record(color='red'), {'kind': 'calendar_catalog', 'id': 'cal', 'values': {'name': 'x'}}]
)
def test_invalid_records_rejected(value):
    with pytest.raises(ValueError):
        catalog.normalize(value)


def test_provenance_change_during_cas_is_not_overwritten(db, monkeypatch):
    db.add(CalendarCal(id='cal', owner='alice', name='Local', color='#abcdef', source='local'))
    db.flush()
    execute = catalog._execute_cas

    def race(session, statement):
        session.execute(
            update(CalendarCal).where(CalendarCal.id == 'cal').values(remote_id='provider'),
            execution_options={'synchronize_session': False},
        )
        return execute(session, statement)

    monkeypatch.setattr(catalog, '_execute_cas', race)
    assert not catalog.apply_change(db, 'alice', record(), record(name='Remote'))
    db.expire_all()
    assert db.get(CalendarCal, 'cal').remote_id == 'provider'
    assert catalog.export_with_blocked(db, 'alice', limit=10, known_ids=['cal']) == ([], ['cal'])


def test_existing_event_blocks_deletion_without_cascade(db):
    db.add(CalendarCal(id='cal', owner='alice', name='Local', color='#abcdef', source='local'))
    db.add(event())
    db.flush()
    assert not catalog.apply_change(db, 'alice', record(), None)
    assert db.get(CalendarCal, 'cal') is not None
    assert db.get(CalendarEvent, 'event') is not None
