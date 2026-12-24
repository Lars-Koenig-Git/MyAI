from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# This test module sets a synthetic namespace before importing the application.
from test_assistant_credentials import assistant
from assistant_patch import patch_assistant
from myai.base.database import AgentWork, AgentWorkInput, AgentWorkRun, PendingExternalAction, Session
from myai import agent_work as work


@pytest.fixture
def store(monkeypatch, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'work.db'), connect_args={'timeout': 10})
    for model in (Session, AgentWork, AgentWorkInput, AgentWorkRun, PendingExternalAction):
        model.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    patch_assistant(monkeypatch, 'SessionLocal', factory)
    yield factory
    engine.dispose()


def new():
    return work.create('alice', 'Synthetic goal', 'Done', 'create-1')


def claim(row, request='input-1', payload=None, process='p1'):
    return work.claim('alice', row['id'], row['revision'], request, payload or {'input': 'start'}, process)


def conflict(fn, status=409):
    with pytest.raises(HTTPException) as exc:
        fn()
    assert exc.value.status_code == status


def test_owner_creation_and_deduplication(store):
    db = store()
    db.add(Session(id='foreign', owner='bob', name='foreign', endpoint_url='', model='', headers={}))
    db.commit()
    db.close()
    conflict(lambda: work.create('alice', 'a', '', 'p', 'foreign'), 404)
    row = new()
    assert row['turn_status'] == 'queued' and row['status'] == 'queued'
    assert new() == row
    conflict(lambda: work.create('alice', 'different', 'Done', 'create-1'))
    conflict(lambda: work.get('bob', row['id']), 404)
    assert work.list_work('bob') == []
    assert not {'run_id', 'process_id', 'pending_tool'} & row.keys()
    db = store()
    session = db.get(Session, row['session_id'])
    assert (session.owner, session.endpoint_url, session.model, session.headers) == ('alice', '', '', {})
    db.close()


def test_concurrent_claim_and_duplicate(store):
    row = new()

    def attempt(request):
        try:
            return claim(row, request)
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ('first', 'second')))
    assert sum(isinstance(x, tuple) for x in outcomes) == 1
    assert 409 in outcomes
    winner = next(x for x in outcomes if isinstance(x, tuple))
    db = store()
    req = db.query(AgentWorkInput).one().request_id
    db.close()
    duplicate = claim(row, req)
    assert duplicate[2] is True and duplicate[1] is None
    conflict(lambda: claim(row, req, {'input': 'changed'}))
    assert winner[0]['revision'] == 1


def test_wait_new_input_and_late_finish_stop(store):
    row = new()
    running, old, _ = claim(row)
    question = {'question': 'Which?', 'options': [{'label': 'A'}, {'label': 'B'}]}
    assert work.checkpoint('alice', row['id'], old, 1, plan='plan', question=question)
    assert work.finish('alice', row['id'], old, 1, True, 'waiting')
    waiting = work.get('alice', row['id'])
    assert waiting['turn_status'] == 'waiting' and waiting['status'] == 'needs_you'
    running, current, _ = claim(waiting, 'second', {'input': 'A'})
    assert not work.finish('alice', row['id'], old, 1, True, 'late')
    stopped = work.stop('alice', row['id'], running['revision'])
    assert stopped['state'] == 'cancelled' and stopped['revision'] == 3
    assert not work.finish('alice', row['id'], current, 2, True, 'late')
    conflict(lambda: claim(stopped, 'third'))


def test_recovery_and_effectful_uncertainty(store):
    row = new()
    _, run, _ = claim(row)
    cmd = {'action': 'create_event', 'title': 'synthetic'}
    assert work.tool_started('alice', row['id'], run, 1, 'manage_calendar', cmd)
    assert not work.tool_finished('alice', row['id'], run, 1, 'manage_calendar', {'action': 'other'}, 0)
    assert work.recover('p2') == 1
    recovered = work.get('alice', row['id'])
    assert recovered['turn_status'] == 'interrupted' and recovered['uncertain_action'] is True
    conflict(lambda: claim(recovered, 'retry'))
    assert not work.finish('alice', row['id'], run, 1, True, 'late')


def test_read_only_recovery_and_receipt(store):
    row = new()
    _, run, _ = claim(row)
    assert work.tool_started('alice', row['id'], run, 1, 'manage_notes', {'action': 'view'})
    work.recover('p2')
    recovered = work.get('alice', row['id'])
    assert not recovered['uncertain_action']
    running, run, _ = claim(recovered, 'retry', process='p2')
    cmd = {'action': 'create_event'}
    assert work.tool_started('alice', row['id'], run, running['revision'], 'manage_calendar', cmd)
    assert work.tool_finished('alice', row['id'], run, running['revision'], 'manage_calendar', cmd, 0)
    assert work.finish('alice', row['id'], run, running['revision'], True, 'done')
    assert work.get('alice', row['id'])['state'] == 'done'


def test_bounds_types_and_failed_effect(store):
    conflict(lambda: work.create('alice', '', '', 'x'), 400)
    conflict(lambda: work.create('alice', 'x' * 8001, '', 'x'), 400)
    conflict(lambda: work.create('alice', 'x', '', 'x' * 129), 400)
    row = new()
    conflict(lambda: work.claim('alice', row['id'], True, 'a', {}, 'p'), 400)
    running, run, _ = claim(row)
    conflict(lambda: work.checkpoint('alice', row['id'], run, 1, plan='x' * 8193), 400)
    conflict(
        lambda: work.checkpoint('alice', row['id'], run, 1, question={'question': 'q', 'options': [{'label': 'a'}]}),
        400,
    )
    conflict(lambda: work.finish('alice', row['id'], run, 1, 1, ''), 400)
    cmd = {'role': 'images', 'task': 'draw'}
    assert work.tool_started('alice', row['id'], run, 1, 'delegate_task', cmd)
    assert work.tool_finished('alice', row['id'], run, 1, 'delegate_task', cmd, 1)
    assert work.finish('alice', row['id'], run, 1, False, 'failed')
    assert work.get('alice', row['id'])['uncertain_action']


def test_deleting_sessions_retires_work_in_same_transaction(store, monkeypatch):
    from myai.base.database import Base
    import myai.base.session_manager as sessions
    import myai.agent_work_context as context

    engine = store.kw['bind']
    Base.metadata.create_all(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql('PRAGMA foreign_keys').scalar() == 1
    monkeypatch.setattr(sessions, 'SessionLocal', store)
    revoked = []
    monkeypatch.setattr(context, 'revoke', lambda owner, work_id: revoked.append((owner, work_id)))
    manager = sessions.SessionManager()
    db = store()
    db.add_all(
        [
            Session(id='parent', owner='alice', name='Parent', endpoint_url='', model='', headers={}),
            Session(id='bob-parent', owner='bob', name='Other', endpoint_url='', model='', headers={}),
        ]
    )
    db.commit()
    db.close()
    child = work.create('alice', 'Child', '', 'child', 'parent')
    other = work.create('bob', 'Other child', '', 'child', 'bob-parent')
    running, run, _ = claim(child)
    command = {'action': 'create_event'}
    assert work.tool_started('alice', child['id'], run, running['revision'], 'manage_calendar', command)
    assert manager.delete_session('parent')
    stopped = work.get('alice', child['id'])
    assert stopped['state'] == 'cancelled' and stopped['parent_session_id'] is None
    assert stopped['uncertain_action'] and stopped['revision'] == 2
    assert not work.finish('alice', child['id'], run, 1, True, 'late')
    assert ('alice', child['id']) in revoked
    assert work.get('bob', other['id'])['parent_session_id'] == 'bob-parent'
    assert manager.delete_session(child['session_id'])
    conflict(lambda: work.get('alice', child['id']), 404)
    db = store()
    assert db.query(AgentWorkInput).filter_by(work_id=child['id']).count() == 0
    assert db.query(AgentWork).filter_by(id=child['id']).count() == 0
    assert db.get(Session, other['session_id']) is not None
    db.close()


def test_cleanup_preserves_dedicated_work_session(store, monkeypatch):
    from datetime import timedelta
    from myai.base.database import Base, utcnow_naive
    import myai.base.session_manager as sessions

    Base.metadata.create_all(store.kw['bind'])
    monkeypatch.setattr(sessions, 'SessionLocal', store)
    row = new()
    db = store()
    db.get(Session, row['session_id']).created_at = utcnow_naive() - timedelta(days=1)
    db.commit()
    db.close()
    manager = sessions.SessionManager()
    manager.cleanup_empty_sessions()
    assert work.get('alice', row['id'])['state'] == 'open'
