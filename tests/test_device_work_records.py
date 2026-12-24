import copy
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials
from assistant_patch import patch_assistant
from myai.base.database import Session, AgentWork, AgentWorkInput, AgentWorkRun
from myai.app import device_work_records as records


@pytest.fixture
def factory():
    engine = create_engine('sqlite:///:memory:')
    for table in (Session.__table__, AgentWork.__table__, AgentWorkInput.__table__, AgentWorkRun.__table__):
        table.create(engine)
    factory = sessionmaker(bind=engine)
    with factory.begin() as db:
        for sid, owner in [('s', 'a'), ('p', 'a'), ('foreign', 'b')]:
            db.add(Session(id=sid, owner=owner, name='chat', model='', endpoint_url=''))
    yield factory
    engine.dispose()


def record():
    return {
        'id': 'w',
        'kind': 'work',
        'values': {
            'session_id': 's',
            'parent_session_id': 'p',
            'creation_id': 'create',
            'creation_digest': 'a' * 64,
            'title': 'Title',
            'goal': 'Goal',
            'done_when': '',
            'now_text': '',
            'plan': '',
            'question': None,
            'result': 'Result',
            'state': 'done',
            'turn_status': None,
            'revision': 2,
            'applied_revision': 2,
            'created_at': '2026-01-01T00:00:00',
            'updated_at': '2026-01-02T00:00:00',
            'inputs': [
                {
                    'id': 'i2',
                    'request_id': 'r2',
                    'payload_digest': 'b' * 64,
                    'revision': 2,
                    'text': 'Second',
                    'created_at': '2026-01-02T00:00:00',
                },
                {
                    'id': 'i1',
                    'request_id': 'r1',
                    'payload_digest': 'c' * 64,
                    'revision': 1,
                    'text': 'First',
                    'created_at': '2026-01-01T00:00:00',
                },
            ],
        },
    }


def test_roundtrip_cas_and_rollback(factory):
    original = records.normalize(record())
    with factory.begin() as db:
        assert records.apply_change(db, 'a', None, original)
    with factory() as db:
        assert records.identifiers(db, 'a', limit=3) == ['w']
        assert records.export_with_blocked(db, 'a', limit=3) == ([original], [])
        new = copy.deepcopy(original)
        new['values']['result'] = 'Changed'
        assert records.apply_change(db, 'a', original, new)
        assert not records.apply_change(db, 'a', original, None)
        assert records.export_with_blocked(db, 'a', limit=3) == ([new], [])
        db.rollback()
    with factory() as db:
        assert records.export_with_blocked(db, 'a', limit=3) == ([original], [])
        assert records.apply_change(db, 'a', original, None)
        db.commit()
        assert records.identifiers(db, 'a', limit=3) == []


@pytest.mark.parametrize(
    'field,value',
    [
        ('state', 'open'),
        ('turn_status', 'running'),
        ('created_at', '2026-01-01T00:00:00+00:00'),
        ('revision', True),
        ('goal', ''),
    ],
)
def test_rejects_bad_values(field, value):
    data = record()
    data['values'][field] = value
    with pytest.raises(ValueError):
        records.normalize(data)


def test_owner_and_input_collisions_no_partial_change(factory):
    original = records.normalize(record())
    with factory.begin() as db:
        assert records.apply_change(db, 'a', None, original)
    with factory() as db:
        changed = copy.deepcopy(original)
        changed['values']['parent_session_id'] = 'foreign'
        assert not records.apply_change(db, 'a', original, changed)
        assert records.export_with_blocked(db, 'a', limit=3) == ([original], [])
        db.add(
            AgentWorkInput(
                id='foreign-input',
                owner='b',
                work_id='w',
                request_id='other',
                payload_digest='d' * 64,
                revision=3,
                text='',
            )
        )
        db.flush()
        assert records.export_with_blocked(db, 'a', limit=3) == ([], ['w'])
        assert not records.apply_change(db, 'a', original, None)


def test_open_uncertain_leased_and_budget_are_blocked(factory):
    original = records.normalize(record())
    with factory.begin() as db:
        assert records.apply_change(db, 'a', None, original)
    with factory() as db:
        row = db.get(AgentWork, 'w')
        for field, value in [
            ('state', 'open'),
            ('uncertain_action', True),
            ('run_id', 'lease'),
            ('pending_tool', {'x': 1}),
        ]:
            old = getattr(row, field)
            setattr(row, field, value)
            db.flush()
            assert records.export_with_blocked(db, 'a', limit=3) == ([], ['w'])
            setattr(row, field, old)
            db.flush()
        assert records.export_with_blocked(db, 'a', limit=3, byte_budget=0) == ([], ['w'])


def test_terminal_routes_reject_resume(factory, monkeypatch):
    from myai import agent_work
    from fastapi import HTTPException
    from test_assistant_credentials import assistant

    patch_assistant(monkeypatch, 'SessionLocal', factory)
    for state in ('done', 'cancelled'):
        with factory.begin() as db:
            data = record()
            data['values']['state'] = state
            if db.get(AgentWork, 'w'):
                old = records.export_with_blocked(db, 'a', limit=3)[0][0]
                assert records.apply_change(db, 'a', old, None)
                db.flush()
            assert records.apply_change(db, 'a', None, data)
        with pytest.raises(HTTPException) as exc:
            agent_work.claim('a', 'w', 2, 'new', {'input': 'continue'}, 'process')
        assert exc.value.status_code == 409
        assert not agent_work.is_current('a', 'w', 'lease', 2)
        assert agent_work.recover('process') == 0


def test_foreign_work_and_creation_collision_are_blocked(factory):
    with factory.begin() as db:
        foreign = record()
        foreign['id'] = 'other'
        foreign['values']['session_id'] = 'foreign'
        foreign['values']['parent_session_id'] = None
        foreign['values']['inputs'] = []
        assert records.apply_change(db, 'b', None, foreign)
    with factory() as db:
        assert not records.apply_change(db, 'a', None, record())
        data = record()
        data['id'] = 'other'
        data['values']['creation_id'] = 'different'
        assert not records.apply_change(db, 'a', None, data)
        assert records.export_with_blocked(db, 'a', limit=3, known_ids=['other']) == ([], ['other'])
        assert records.identifiers(db, 'a', limit=3) == []
