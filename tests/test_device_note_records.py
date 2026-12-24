import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configure the synthetic import settings
from myai.base.database import Note
from myai.app import device_note_records as records


@pytest.fixture
def sessions():
    engine = create_engine('sqlite:///:memory:')
    Note.__table__.create(engine)
    yield sessionmaker(bind=engine)
    engine.dispose()


def test_round_trip_and_owner_conflicts(sessions):
    with sessions.begin() as db:
        db.add_all(
            [
                Note(id='n-1', owner='alice', title='Note', content='Text', board_status='notes'),
                Note(
                    id='t-1',
                    owner='alice',
                    title='Task',
                    note_type='todo',
                    board_status='doing',
                    due_date='2026-11-24T10:00',
                    repeat='weekly',
                    items=json.dumps(
                        [{'id': 'item-1', 'text': 'Step', 'done': True, 'agent_session_id': 'local-only'}]
                    ),
                ),
                Note(id='foreign', owner='bob', title='private'),
                Note(id='attached', owner='alice', title='image', image_url='/local/private.png'),
            ]
        )
    with sessions() as db:
        exported, excluded = records.export_records(db, 'alice', limit=2)
        assert excluded == 1
        assert [r['kind'] for r in exported] == ['note', 'task']
        task = exported[1]
        assert task['values']['items'] == [{'id': 'item-1', 'text': 'Step', 'done': True}]
        assert task['values']['repeat'] == 'weekly'
        assert records.current(db, 'alice', task) == 'same'
        foreign = {**task, 'id': 'foreign'}
        assert records.current(db, 'alice', foreign) == 'blocked'
        changed = {**task, 'values': {**task['values'], 'title': 'Changed'}}
        assert records.current(db, 'alice', changed) == 'different'
        new = {**task, 'id': 'new'}
        assert records.current(db, 'bob', new) == 'missing'
        records.add_missing(db, 'bob', new)
        assert records.current(db, 'bob', new) == 'same'
        with pytest.raises(ValueError):
            records.add_missing(db, 'bob', new)
        db.rollback()
    with sessions() as db:
        assert records.current(db, 'bob', new) == 'missing'
        records.add_missing(db, 'bob', new)
        db.commit()
    with sessions() as db:
        assert records.current(db, 'bob', new) == 'same'
        with pytest.raises(ValueError):
            records.export_records(db, 'alice', limit=1)


def test_validation_and_unsupported_records(sessions):
    with sessions.begin() as db:
        db.add_all(
            [
                Note(id='valid', owner='a', title='x'),
                Note(id='invalid/items', owner='a', title='x'),
                Note(id='unknown-item', owner='a', items='[{"text":"x","done":false,"attachment":"x"}]'),
            ]
        )
    with sessions() as db:
        exported, excluded = records.export_records(db, 'a', limit=4)
        assert excluded == 2
        record = exported[0]
        for invalid in (
            {**record, 'owner': 'a'},
            {**record, 'kind': 'task'},
            {**record, 'values': {**record['values'], 'image_url': '/private'}},
            {**record, 'values': {**record['values'], 'pinned': 1}},
            {**record, 'id': '../a'},
        ):
            with pytest.raises(ValueError):
                records.normalize(invalid)


def test_apply_change_and_blocked_metadata(sessions):
    with sessions.begin() as db:
        db.add_all(
            [
                Note(
                    id='one',
                    owner='a',
                    title='old',
                    note_type='todo',
                    board_status='todo',
                    session_id='local-session',
                    items=json.dumps([{'id': 'i', 'text': 'step', 'done': False, 'agent_session_id': 'local-agent'}]),
                ),
                Note(id='image', owner='a', image_url='/local/x'),
                Note(id='foreign', owner='b', title='foreign'),
            ]
        )
    with sessions() as db:
        exported, blocked = records.export_with_blocked(db, 'a', limit=10)
        assert blocked == ['image']
        old = exported[0]
        new = {
            **old,
            'kind': 'note',
            'values': {**old['values'], 'title': 'new', 'note_type': 'note', 'board_status': 'notes'},
        }
        assert records.apply_change(db, 'a', old, new)
        assert records.current(db, 'a', new) == 'same'
        row = db.query(Note).filter_by(id='one').one()
        assert row.session_id == 'local-session'
        assert json.loads(row.items)[0]['agent_session_id'] == 'local-agent'
        assert not records.apply_change(db, 'a', old, None)
        assert not records.apply_change(db, 'a', new, None)
        dropped = {**new, 'values': {**new['values'], 'items': []}}
        assert not records.apply_change(db, 'a', new, dropped)
        foreign = {**new, 'id': 'foreign'}
        assert not records.apply_change(db, 'a', foreign, None)
        fresh = {**new, 'id': 'fresh'}
        assert records.apply_change(db, 'a', None, fresh)
        assert not records.apply_change(db, 'a', None, fresh)
        assert records.apply_change(db, 'a', fresh, None)
        db.rollback()
    with sessions() as db:
        assert records.current(db, 'a', old) == 'same'
        assert records.current(db, 'a', fresh) == 'missing'
