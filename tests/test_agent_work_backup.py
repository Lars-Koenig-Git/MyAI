"""Synthetic owner isolation and non-executable work archive checks."""

import copy
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_backup_archive import NoFiles
from myai.backup_archive import (
    ArchiveError,
    RestoreConflict,
    collect,
    prepare_restore,
    validate,
)
from assistant_patch import patch_assistant


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    from myai.base.database import Base, Session, AgentWork, AgentWorkInput

    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add_all(
        [
            Session(id='s1', owner='alice', name='work', model='', endpoint_url=''),
            Session(id='s2', owner='alice', name='parent', model='', endpoint_url=''),
            Session(id='sb', owner='bob', name='foreign', model='', endpoint_url=''),
        ]
    )
    db.flush()
    db.add_all(
        [
            AgentWork(
                id='w1',
                owner='alice',
                session_id='s1',
                parent_session_id='s2',
                creation_id='c1',
                creation_digest='a' * 64,
                title='Work',
                goal='Goal',
                plan='Plan',
                question={'question': 'Question'},
                result='Result',
                state='open',
                turn_status='running',
                revision=1,
                applied_revision=1,
                run_id='secret-run',
                process_id='secret-process',
                uncertain_action=False,
                pending_tool={
                    'name': 'manage_notes',
                    'description': 'manage_notes',
                    'command_hash': 'd' * 64,
                    'effectful': True,
                },
            ),
            AgentWork(
                id='wb',
                owner='bob',
                session_id='sb',
                creation_id='cb',
                creation_digest='b' * 64,
                title='Foreign',
                goal='Foreign',
            ),
        ]
    )
    db.flush()
    db.add(
        AgentWorkInput(
            id='i1', owner='alice', work_id='w1', request_id='r1', payload_digest='c' * 64, revision=1, text='input'
        )
    )
    db.commit()
    payload = collect('alice', session=db, data_dir=tmp_path, files_helper=NoFiles)
    yield db, payload, tmp_path, engine
    db.close()
    engine.dispose()


def test_roundtrip_stops_lease_and_preserves_work(scenario):
    from myai.base.database import Base, AgentWork, AgentWorkInput

    db, payload, root, _ = scenario
    work = payload['records']['agent_work'][0]
    assert work['turn_status'] == 'interrupted' and work['uncertain_action']
    assert work['run_id'] is None and work['process_id'] is None
    assert 'Foreign' not in json.dumps(payload) and 'secret-run' not in json.dumps(payload)
    # Even a forged live lease is never installed during restore.
    work.update(turn_status='running', run_id='forged', process_id='forged')
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    path = root / 'target'
    path.mkdir()
    prepare_restore(payload, 'carol', session=target, data_dir=path, files_helper=NoFiles).apply()
    restored = target.get(AgentWork, 'w1')
    assert (restored.owner, restored.turn_status, restored.run_id, restored.process_id) == (
        'carol',
        'interrupted',
        None,
        None,
    )
    assert restored.plan == 'Plan' and restored.question == {'question': 'Question'} and restored.result == 'Result'
    assert restored.uncertain_action and target.get(AgentWorkInput, 'i1').owner == 'carol'
    target.close()
    engine.dispose()


def test_target_work_blocks_restore(scenario):
    db, payload, root, _ = scenario
    with pytest.raises(RestoreConflict):
        prepare_restore(payload, 'bob', session=db, data_dir=root, files_helper=NoFiles)


@pytest.mark.parametrize(
    'mutation',
    [
        'foreign_session',
        'foreign_parent',
        'foreign_work',
        'owner',
        'duplicate_session',
        'duplicate_creation',
        'duplicate_request',
        'revision',
        'digest',
        'text',
        'manifest',
    ],
)
def test_rejects_invalid_work(scenario, mutation):
    _, payload, _, _ = scenario
    records = payload['records']
    w, i = records['agent_work'][0], records['agent_work_inputs'][0]
    if mutation == 'foreign_session':
        w['session_id'] = 'sb'
    elif mutation == 'foreign_parent':
        w['parent_session_id'] = 'sb'
    elif mutation == 'foreign_work':
        i['work_id'] = 'wb'
    elif mutation == 'owner':
        i['owner'] = 'bob'
    elif mutation == 'duplicate_session':
        records['agent_work'].append({**w, 'id': 'w2', 'creation_id': 'c2'})
    elif mutation == 'duplicate_creation':
        records['agent_work'].append({**w, 'id': 'w2', 'session_id': 's2'})
    elif mutation == 'duplicate_request':
        records['agent_work_inputs'].append({**i, 'id': 'i2'})
    elif mutation == 'revision':
        i['revision'] = 2
    elif mutation == 'digest':
        i['payload_digest'] = 'bad'
    elif mutation == 'text':
        i['text'] = 'x' * 8001
    else:
        payload['manifest']['included'].remove('agent_work')
    with pytest.raises(ArchiveError):
        validate(payload)


@pytest.mark.parametrize(
    'effectful,initial_uncertain,blocked', [(False, False, False), (True, False, True), (False, True, True)]
)
def test_export_restore_then_claim_pending_tool(scenario, monkeypatch, effectful, initial_uncertain, blocked):
    from myai.base.database import Base, AgentWork
    from test_assistant_credentials import assistant
    from myai import agent_work
    from fastapi import HTTPException

    db, _, root, _ = scenario
    original = db.get(AgentWork, 'w1')
    original.pending_tool = {
        'name': 'manage_notes',
        'description': 'manage_notes',
        'command_hash': 'd' * 64,
        'effectful': effectful,
    }
    original.uncertain_action = initial_uncertain
    db.commit()
    payload = collect('alice', session=db, data_dir=root, files_helper=NoFiles)
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    target = factory()
    path = root / 'claim-target'
    path.mkdir()
    prepare_restore(payload, 'carol', session=target, data_dir=path, files_helper=NoFiles).apply()
    target.close()
    patch_assistant(monkeypatch, 'SessionLocal', factory)
    if blocked:
        with pytest.raises(HTTPException) as exc:
            agent_work.claim('carol', 'w1', 1, 'r2', {'input': 'continue'}, 'new-process')
        assert exc.value.status_code == 409
    else:
        dto, lease, repeated = agent_work.claim('carol', 'w1', 1, 'r2', {'input': 'continue'}, 'new-process')
        assert lease and not repeated and dto['turn_status'] == 'running'
    engine.dispose()


@pytest.mark.parametrize('change', ['missing', 'nonboolean', 'bad_hash', 'description'])
def test_invalid_pending_classification_rejected(scenario, change):
    _, payload, _, _ = scenario
    pending = payload['records']['agent_work'][0]['pending_tool']
    if change == 'missing':
        del pending['effectful']
    elif change == 'nonboolean':
        pending['effectful'] = 0
    elif change == 'bad_hash':
        pending['command_hash'] = 'bad'
    else:
        pending['description'] = 'other'
    with pytest.raises(ArchiveError):
        validate(payload)


@pytest.mark.parametrize('trashed', ['s1', 's2'])
def test_a_chat_in_the_trash_is_not_backed_up_and_the_rest_restores(scenario, trashed):
    """Papierkorb: a chat in the trash is not part of a backup, the format stays the same.

    What was saved from it (document, note, the work started from it) is kept, without the link.
    """
    from myai.base.database import (
        AgentWork,
        AgentWorkInput,
        Base,
        ChatMessage,
        Document,
        Note,
        Session,
        TrashEntry,
    )

    db, _, root, _ = scenario
    db.add_all(
        [
            ChatMessage(id='m-s1', session_id='s1', role='user', content='Frage im Arbeitschat'),
            ChatMessage(id='m-s2', session_id='s2', role='user', content='Frage im Hauptchat'),
            Document(id='d-s2', owner='alice', title='Aus dem Chat', current_content='Text', session_id='s2'),
            Note(id='n-s2', owner='alice', title='Notiz', session_id='s2', agent_session_id='s2'),
            TrashEntry(kind='chat', item_id=trashed, owner='alice'),
        ]
    )
    db.commit()
    payload = collect('alice', session=db, data_dir=root, files_helper=NoFiles)
    assert validate(payload) == payload
    records = payload['records']
    text = json.dumps(payload, ensure_ascii=False)
    assert trashed not in {row['id'] for row in records['sessions']}
    assert ('Arbeitschat' if trashed == 's1' else 'Hauptchat') not in text

    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    target = sessionmaker(bind=engine)()
    path = root / f'target-{trashed}'
    path.mkdir()
    prepare_restore(payload, 'carol', session=target, data_dir=path, files_helper=NoFiles).apply()
    assert target.get(Session, trashed) is None
    assert target.query(ChatMessage).filter_by(session_id=trashed).count() == 0
    kept = 's2' if trashed == 's1' else 's1'
    assert target.get(Session, kept).owner == 'carol'
    if trashed == 's1':
        # The work of the trashed chat goes with it, its inputs too.
        assert target.get(AgentWork, 'w1') is None and target.get(AgentWorkInput, 'i1') is None
        assert target.get(Document, 'd-s2').session_id == 's2'
    else:
        # Work started from the trashed chat stays, without the link; so do the document and the note.
        assert target.get(AgentWork, 'w1').parent_session_id is None
        assert target.get(AgentWorkInput, 'i1').owner == 'carol'
        assert target.get(Document, 'd-s2').session_id is None
        assert target.get(Document, 'd-s2').current_content == 'Text'
    target.close()
    engine.dispose()

    # The device itself is unchanged: the chat still lies in its trash.
    assert db.get(Session, trashed) is not None and db.get(TrashEntry, ('chat', trashed)) is not None
