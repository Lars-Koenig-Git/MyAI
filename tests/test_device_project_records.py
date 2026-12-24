from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configure the synthetic import settings
from myai.base.database import Project, ProjectSource, ProjectTable, Session, ProjectFileVersion
from myai.app import device_project_records as records


@pytest.fixture
def sessions():
    engine = create_engine('sqlite:///:memory:')
    Project.__table__.create(engine)
    ProjectSource.__table__.create(engine)
    ProjectFileVersion.__table__.create(engine)
    Session.__table__.create(engine)
    ProjectTable.__table__.create(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def record(identifier='p', name='Work'):
    return {
        'id': identifier,
        'kind': 'project',
        'values': {
            'name': name,
            'sources': [],
            'instructions': 'Do this',
            'context': 'Background',
            'created_at': '2026-01-01T12:00:00',
            'updated_at': '2026-01-02T13:00:00',
        },
    }


def chat(identifier, owner, folder):
    stamp = datetime(2025, 1, 1)
    return Session(
        id=identifier,
        owner=owner,
        folder=folder,
        name='chat',
        model='m',
        endpoint_url='',
        headers={},
        created_at=stamp,
        updated_at=stamp,
        last_accessed=stamp,
    )


def test_roundtrip_identity_and_transaction(sessions):
    old = record()
    with sessions() as db:
        assert records.apply_change(db, 'a', None, old)
        assert records.current(db, 'a', old) == 'same'
        db.rollback()
    with sessions.begin() as db:
        assert records.current(db, 'a', old) == 'missing'
        assert records.apply_change(db, 'a', None, old)
        assert not records.apply_change(db, 'a', None, old)
    with sessions() as db:
        exported, blocked = records.export_with_blocked(db, 'a', limit=5)
        assert exported == [old] and blocked == []
        changed = {**old, 'values': {**old['values'], 'context': 'Changed'}}
        assert records.apply_change(db, 'a', old, changed)
        assert records.current(db, 'a', changed) == 'same'
        assert not records.apply_change(db, 'a', old, None)
        assert records.apply_change(db, 'a', changed, None)
        db.rollback()
    with sessions() as db:
        assert records.current(db, 'a', old) == 'same'


def test_collisions_export_and_legacy_folders(sessions):
    with sessions.begin() as db:
        db.add_all(
            [
                Project(id='foreign', owner='b', name='Private'),
                Project(id='other', owner='a', name='Existing'),
                chat('legacy', 'a', 'Legacy'),
                chat('foreign-chat', 'b', 'Free'),
            ]
        )
    with sessions() as db:
        assert records.current(db, 'a', record('foreign')) == 'blocked'
        assert records.current(db, 'a', record('fresh', 'Existing')) == 'blocked'
        assert records.current(db, 'a', record('fresh', 'Legacy')) == 'blocked'
        assert not records.apply_change(db, 'a', None, record('fresh', 'Existing'))
        assert not records.apply_change(db, 'a', None, record('fresh', 'Legacy'))
        assert records.apply_change(db, 'a', None, record('fresh', 'Free'))
        exported, blocked = records.export_with_blocked(db, 'a', limit=5, known_ids=['foreign', 'missing'])
        assert [item['id'] for item in exported] == ['fresh', 'other']
        assert blocked == ['foreign']
        with pytest.raises(ValueError):
            records.export_with_blocked(db, 'a', limit=1)


def test_rename_relinks_only_owner_without_touching_timestamps_and_delete_guard(sessions):
    old = record()
    new = {**old, 'values': {**old['values'], 'name': 'New'}}
    with sessions.begin() as db:
        assert records.apply_change(db, 'a', None, old)
        db.add_all([chat('owned', 'a', 'Work'), chat('other', 'b', 'Work'), chat('legacy', 'a', 'Taken')])
    with sessions() as db:
        taken = {**new, 'values': {**new['values'], 'name': 'Taken'}}
        assert not records.apply_change(db, 'a', old, taken)
        assert not records.apply_change(db, 'a', old, None)
        assert records.apply_change(db, 'a', old, new)
        own = db.query(Session).filter_by(id='owned').one()
        assert own.folder == 'New'
        assert own.updated_at == own.last_accessed == datetime(2025, 1, 1)
        assert db.query(Session).filter_by(id='other').one().folder == 'Work'
        assert not records.apply_change(db, 'a', new, None)
        db.rollback()
    with sessions() as db:
        assert records.current(db, 'a', old) == 'same'
        assert db.query(Session).filter_by(id='owned').one().folder == 'Work'


def test_validation_and_unsupported_owned_records(sessions):
    good = record()
    for bad in (
        {**good, 'id': '../private'},
        {**good, 'kind': 'chat'},
        {**good, 'values': {**good['values'], 'name': ' Tasks '}},
        {**good, 'values': {**good['values'], 'context': 'x' * 50001}},
        {**good, 'values': {**good['values'], 'created_at': '2026-01-01T00:00:00+00:00'}},
    ):
        with pytest.raises(ValueError):
            records.normalize(bad)
    with sessions.begin() as db:
        db.add(Project(id='bad/id', owner='a', name='Valid'))
    with sessions() as db:
        exported, blocked = records.export_with_blocked(db, 'a', limit=3)
        assert exported == [] and blocked == ['bad/id']


def test_inventory_budget_and_priority(sessions):
    with sessions.begin() as db:
        assert records.apply_change(db, 'a', None, record('one', 'One'))
        assert records.apply_change(db, 'a', None, record('two', 'Two'))
    with sessions() as db:
        assert records.identifiers(db, 'a', limit=2) == ['one', 'two']
        with pytest.raises(ValueError):
            records.identifiers(db, 'a', limit=1)
        all_records, _ = records.export_with_blocked(db, 'a', limit=2, priority=['two'])
        assert [item['id'] for item in all_records] == ['two', 'one']
        none, blocked = records.export_with_blocked(db, 'a', limit=2, byte_budget=0)
        assert none == [] and blocked == ['one', 'two']
        for budget in (-1, True):
            with pytest.raises(ValueError):
                records.export_with_blocked(db, 'a', limit=2, byte_budget=budget)
