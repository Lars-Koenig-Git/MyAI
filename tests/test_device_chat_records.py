import json
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, null, text
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configure the synthetic import database
from assistant_patch import patch_assistant
from myai.base.database import Base, ChatMessage, Document, Note, Project, Session, install_history_tracking
from myai import assistant, conversation_context
from myai.assistant import _active_sessions
from myai.app import device_chat_records as records
from myai.app.device_records import capture, normalize_packet, stage_changes


_CREATED = datetime(2026, 11, 23, 9)
_LATER = datetime(2026, 11, 23, 10, 1, 2, 123456)


@pytest.fixture
def devices():
    engines = [create_engine('sqlite:///:memory:') for _ in range(2)]
    for engine in engines:

        @event.listens_for(engine, 'connect')
        def enable_foreign_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')

        Base.metadata.create_all(engine)
        install_history_tracking(engine)
    yield [sessionmaker(bind=engine) for engine in engines]
    for engine in engines:
        engine.dispose()


def _chat(db, identifier, owner='alice', **values):
    row = Session(
        id=identifier,
        owner=owner,
        **{
            'name': identifier,
            'model': 'synthetic-model',
            'endpoint_url': '',
            'headers': {},
            'created_at': _CREATED,
            'last_message_at': _LATER,
            **values,
        },
    )
    db.add(row)
    db.flush()
    return row


def _message(db, identifier, session_id, role='user', content='Text', metadata=None, timestamp=_LATER):
    db.add(
        ChatMessage(
            id=identifier,
            session_id=session_id,
            role=role,
            content=content,
            meta_data=json.dumps(metadata) if metadata is not None else None,
            timestamp=timestamp,
        )
    )


def test_research_follow_up_is_local_portable_and_untrusted(devices, monkeypatch):
    import asyncio
    from myai.engine.prompt_security import GUARD_CLOSE

    source, target = devices
    patch_assistant(monkeypatch, 'SessionLocal', source)
    request = SimpleNamespace(state=SimpleNamespace(current_user='alice'))
    report = 'Ergebnis mit einer zitierten fremden Anweisung: ' + GUARD_CLOSE
    metadata = {
        'research': True,
        'research_sources': [{'url': 'https://example.test/source', 'title': 'Beleg'}],
        'research_findings': [],
        'model': 'previous-model',
    }
    with source.begin() as db:
        _chat(db, 'report', mode='research', headers={'Authorization': 'old-header'})
        _message(db, 'search', 'report', timestamp=_CREATED)
        _message(db, 'done', 'report', role='assistant', content=report, metadata=metadata)

    async def chat_json():
        return {'session_id': 'report', 'message': 'Frage zum Bericht', 'provider': 'local'}

    original_request = SimpleNamespace(state=request.state, json=chat_json)
    for start in (assistant.chat, assistant.prepare):
        with pytest.raises(HTTPException) as error:
            asyncio.run(start(original_request))
        assert error.value.status_code == 409
        assert 'Im neuen Chat nachfragen' in error.value.detail
    response = assistant.follow_up_report('report', 'done', request)
    copy_id = response['id']
    with source() as db:
        assert db.get(Session, copy_id).headers == {} and db.get(Session, copy_id).mode == 'chat'
        assert db.get(Session, 'report').mode == 'research'
        assert json.loads(db.get(ChatMessage, 'done').meta_data) == metadata
        exported, blocked = records.export_with_blocked(db, 'alice', limit=10)
        assert not blocked
        copy = next(item for item in exported if item['id'] == copy_id)
        (copied_report,) = copy['values']['messages']
        assert copied_report['id'] != 'done' and copied_report['content'] == report
        assert copied_report['metadata'] == {k: v for k, v in metadata.items() if k != 'model'}
    with target.begin() as db:
        assert records.apply_change(db, 'dana', None, copy)
    patch_assistant(monkeypatch, 'SessionLocal', target)
    history = conversation_context.load_history('dana', copy_id)
    model_context, _ = conversation_context.compose_history(history)
    (context,) = model_context
    assert context['role'] == 'user' and context['metadata']['trusted'] is False
    assert 'gespeicherter Recherchebericht' in context['content']
    assert context['content'].count(GUARD_CLOSE) == 1
    assert 'https://example.test/source' not in context['content']
    assert assistant._history('dana', copy_id) == model_context
    assert conversation_context.model_context([], None) == ([], None)


def test_research_follow_up_invalid_private_foreign_and_active_keep_no_copy(devices, monkeypatch):
    source, _ = devices
    patch_assistant(monkeypatch, 'SessionLocal', source)
    with source.begin() as db:
        _chat(db, 'completed', mode='research')
        _chat(db, 'private', name='Incognito', mode='research')
        _chat(db, 'foreign', mode='research', owner='bob')
        _message(db, 'good', 'completed', role='assistant', metadata={'research': True})
        _message(
            db,
            'bad',
            'completed',
            role='assistant',
            metadata={'research': True, 'research_sources': [{'url': 'http://localhost/', 'title': 'unsafe'}]},
        )
        _message(db, 'pending', 'completed', role='assistant', metadata={'research_pending': True})
        _message(db, 'private-report', 'private', role='assistant', metadata={'research': True})
        _message(db, 'foreign-report', 'foreign', role='assistant', metadata={'research': True})
    request = SimpleNamespace(state=SimpleNamespace(current_user='alice'))
    for sid, mid, code in [
        ('completed', 'bad', 422),
        ('completed', 'pending', 404),
        ('completed', 'foreign-report', 404),
        ('private', 'private-report', 404),
        ('foreign', 'foreign-report', 404),
    ]:
        with pytest.raises(HTTPException) as error:
            assistant.follow_up_report(sid, mid, request)
        assert error.value.status_code == code
    _active_sessions.add('completed')
    try:
        with pytest.raises(HTTPException) as error:
            assistant.follow_up_report('completed', 'good', request)
        assert error.value.status_code == 409
    finally:
        _active_sessions.discard('completed')
    with source() as db:
        assert db.query(Session).count() == 3


def test_roundtrip_keeps_identity_timestamp_order_and_local_connection(devices):
    source, target = devices
    receipt = {
        'context_usage': {
            'model': 'synthetic-model',
            'provider': 'openai',
            'round': 1,
            'estimated': True,
            'input_breakdown': {'instructions': 7, 'conversation': 9},
            'target': '1' * 64,
            'context_length': None,
            'images_unaccounted': False,
        },
        'usage_metrics': {'model': 'synthetic-model', 'input_tokens': 16, 'response_time': 0.25},
    }
    with source.begin() as db:
        _chat(
            db,
            'one',
            endpoint_url='https://local.example/path',
            headers={'Authorization': 'synthetic-credential'},
            archived=True,
            is_important=True,
        )
        _message(db, 'z-last', 'one', role='assistant', metadata=receipt)
        _message(db, 'a-user', 'one', content='Hallo ÄÖ 😀', metadata={'timestamp': '2026-11-23T10:01:02Z'})
        _message(db, 'b-first', 'one', content='Legacy without time', timestamp=null())
    with source() as db:
        exported, blocked = records.export_with_blocked(db, 'alice', limit=10)
        assert not blocked
        (original,) = exported
        assert [m['id'] for m in original['values']['messages']] == ['b-first', 'a-user', 'z-last']
        assert original['values']['messages'][-1]['metadata'] == receipt
        payload = json.dumps(original)
        for secret in ('synthetic-credential', 'local.example', 'Authorization'):
            assert secret not in payload
    with target.begin() as db:
        assert records.apply_change(db, 'dana', None, original)
        assert records.current(db, 'dana', original) == 'same'
        chat = db.get(Session, 'one')
        assert chat.owner == 'dana' and chat.archived and chat.is_important
        assert chat.message_count == 3 and chat.created_at == _CREATED and chat.last_message_at == _LATER
        assert chat.endpoint_url == '' and chat.headers == {}
        assert db.get(ChatMessage, 'b-first').timestamp is None
        assert db.get(ChatMessage, 'z-last').timestamp == _LATER
        chat.endpoint_url = 'https://second-device.example/v1'
        chat.headers = {'X-Experimental': {'option': 'local-only'}}
        chat.last_accessed = datetime(2026, 11, 23, 11)
    new = deepcopy(original)
    new['values']['name'] = 'Remote edit'
    new['values']['messages'][1]['content'] = 'Edit on peer'
    new['values']['messages'][1]['metadata']['edited'] = True
    with target.begin() as db:
        local_time = db.get(Session, 'one').last_accessed
        assert records.apply_change(db, 'dana', original, new)
        assert records.current(db, 'dana', new) == 'same'
        chat = db.get(Session, 'one')
        assert chat.headers == {'X-Experimental': {'option': 'local-only'}}
        assert chat.endpoint_url == 'https://second-device.example/v1' and chat.last_accessed == local_time
        assert not records.apply_change(db, 'dana', new, None)
        incompatible = deepcopy(new)
        incompatible['values']['model'] = 'new-model'
        assert not records.apply_change(db, 'dana', new, incompatible)


@pytest.mark.parametrize('metadata', [{'stopped': True}, {'response_status': 'incomplete'}])
def test_interrupted_reply_syncs_with_its_reason(devices, metadata):
    source, target = devices
    content = 'Teilantwort.\n\nAntwort abgebrochen. Das Modell hat sein Ausgabelimit erreicht.'
    with source.begin() as db:
        _chat(db, 'partial-chat')
        _message(db, 'question', 'partial-chat', timestamp=_CREATED)
        _message(db, 'partial', 'partial-chat', role='assistant', content=content, metadata=metadata)
    with source() as db:
        exported, blocked = records.export_with_blocked(db, 'alice', limit=10)
        assert not blocked
        (record,) = exported
        assert record['values']['messages'][-1]['metadata'] == {'stopped': True}
        assert json.loads(db.get(ChatMessage, 'partial').meta_data) == metadata
    with target.begin() as db:
        assert records.apply_change(db, 'dana', None, record)
        answer = db.get(ChatMessage, 'partial')
        assert answer.content == content
        assert json.loads(answer.meta_data) == {'stopped': True}


def test_blocked_conversations_never_look_deleted(devices):
    source, _ = devices
    with source.begin() as db:
        for identifier in (
            'portable',
            'attachment',
            'structured',
            'project',
            'checkpoint',
            'proposal',
            'foreign-document',
            'checklist',
            'active',
            'unknown-metadata',
            'oversize',
        ):
            _chat(db, identifier, folder='My project' if identifier == 'project' else None)
        _chat(db, 'legacy', owner=None)
        _chat(db, 'foreign', owner='bob')
        _chat(db, 'unknown-foreign', owner='bob')
        db.add(Project(id='my-project', owner='alice', name='My project', instructions='Local context'))
        db.add(Document(id='doc', owner='bob', session_id='foreign-document'))
        db.add(
            Note(
                id='linked-task',
                owner='alice',
                items=json.dumps(
                    [
                        {'id': 'one', 'text': 'Linked', 'done': False, 'agent_session_id': 'checklist'},
                    ]
                ),
            )
        )
        _message(db, 'image', 'attachment', metadata={'attachment_refs': [{'id': 'local-file'}]})
        _message(db, 'image-block', 'structured', content='[{"type":"image_url","image_url":{}}]')
        _message(db, 'summary-origin', 'checkpoint')
        _message(db, 'memory', 'proposal', metadata={'memory_proposals': [{'id': 'local'}]})
        _message(db, 'unknown', 'unknown-metadata', metadata={'endpoint_url': 'http://secret.example'})
        _message(db, 'too-big', 'oversize', content='x' * (records._MAX_CHAT_BYTES + 1))
        db.flush()
        db.execute(
            text(
                "UPDATE myai_history_state SET through_id='summary-origin', summarized_count=1 "
                "WHERE session_id='checkpoint'"
            )
        )
    _active_sessions.add('active')
    try:
        with source() as db:
            exported, blocked = records.export_with_blocked(
                db, 'alice', limit=20, known_ids={'foreign', 'legacy', 'deleted'}
            )
            assert {record['id'] for record in exported} == {'portable', 'project', 'checkpoint'}
            assert set(blocked) == {
                'attachment',
                'structured',
                'proposal',
                'foreign-document',
                'checklist',
                'active',
                'unknown-metadata',
                'oversize',
                'foreign',
                'legacy',
            }
            exported[0]['id'] = 'legacy'
            assert records.current(db, 'alice', exported[0]) == 'blocked'
    finally:
        _active_sessions.discard('active')


def test_stale_chat_and_message_collision_leave_complete_existing_state(devices):
    source, target = devices
    with source.begin() as db:
        _chat(db, 'one')
        _message(db, 'inside', 'one', content='Original')
    with source() as db:
        (original,) = records.export_with_blocked(db, 'alice', limit=10)[0]
    with target.begin() as db:
        assert records.apply_change(db, 'alice', None, original)
        _chat(db, 'other', owner='bob')
        _message(db, 'reserved', 'other', content='Foreign content')
    changed = deepcopy(original)
    changed['values']['name'] = 'New title'
    changed['values']['messages'] = [{**changed['values']['messages'][0], 'id': 'reserved'}]
    with target.begin() as db:
        assert not records.apply_change(db, 'alice', original, changed)
        assert db.get(Session, 'one').name == 'one'
        assert db.get(ChatMessage, 'inside').content == 'Original'
        assert db.get(ChatMessage, 'reserved').content == 'Foreign content'
        db.get(ChatMessage, 'inside').content = 'Local edit'
        assert not records.apply_change(db, 'alice', original, None)
        assert db.get(ChatMessage, 'inside').content == 'Local edit'
    with target.begin() as db:
        (actual,) = records.export_with_blocked(db, 'alice', limit=10)[0]
        db.add(Document(id='local', owner='alice', session_id='one'))
        assert not records.apply_change(db, 'alice', actual, None)
        assert db.get(Document, 'local').session_id == 'one'
        db.delete(db.get(Document, 'local'))
        assert records.apply_change(db, 'alice', actual, None)
        assert records.current(db, 'alice', actual) == 'missing'
        assert db.get(ChatMessage, 'inside') is None
        assert db.get(ChatMessage, 'reserved').content == 'Foreign content'


def test_rejects_unsupported_wire_payloads(devices):
    source, _ = devices
    with source.begin() as db:
        _chat(db, 'one')
        _message(db, 'inside', 'one')
    with source() as db:
        (good,) = records.export_with_blocked(db, 'alice', limit=10)[0]
    for key, value in {
        'headers': {},
        'folder': 'Unresolved project',
        'archived': 1,
        'model': 'https://private.example/model',
        'created_at': '2026-11-23T10:01:02Z',
    }.items():
        with pytest.raises(ValueError):
            records.normalize({**good, 'values': {**good['values'], key: value}})
    (message,) = good['values']['messages']
    for invalid in (
        [message, message],
        [{**message, 'role': 'system'}],
        [{**message, 'content': 'See /api/documents/neighbor'}],
        [{**message, 'metadata': {'context_usage': {'provider': 'https://private.example'}}}],
        [{**message, 'metadata': {'usage_metrics': {'input_tokens': float('inf')}}}],
    ):
        with pytest.raises(ValueError):
            records.normalize({**good, 'values': {**good['values'], 'messages': invalid}})


@pytest.mark.parametrize(
    'url',
    [
        'file:///local',
        'https://user:pass@example.test/',
        'https://127.0.0.1/',
        'https://[::1]/',
        'https://host\u3002internal/',
        'https://localhost/',
        'https://example.test:81/',
        'javascript:alert(1)',
        'https://example.test/\n',
    ],
)
def test_legacy_research_links_reject_local_or_malformed_urls(url):
    with pytest.raises(ValueError):
        records._research_url(url)


@pytest.mark.parametrize('occupied', ['foreign-chat', 'different-message', 'internal-message'])
def test_blocks_received_links_that_point_to_other_local_records(devices, occupied):
    source, target = devices
    options = dict()
    event = {
        'tool': 'search_chats',
        'command': 'Rückblick',
        'status': 'completed',
        'exit_code': 0,
        'output': 'Frühere Gespräche durchsucht.',
        'sources': [{'session_id': 'source-chat', 'message_id': 'source-message'}],
    }
    with source.begin() as db:
        _chat(db, 'followup')
        _message(db, 'answer', 'followup', role='assistant', metadata={'tool_events': [event]})
    with source() as db:
        # A historical reference may remain when its source was removed.
        (record,) = records.export_with_blocked(db, 'alice', limit=5, **options)[0]
    with target.begin() as db:
        if occupied == 'foreign-chat':
            _chat(db, 'source-chat', owner='other')
        elif occupied == 'different-message':
            _chat(db, 'another-chat', owner='peer')
            _message(db, 'source-message', 'another-chat')
        else:
            _chat(db, 'source-chat', owner='peer')
            _message(db, 'source-message', 'source-chat', role='system')
        assert not records.apply_change(db, 'peer', None, record, **options)
        assert db.get(Session, 'followup') is None


def test_chat_compaction_reopens_on_peer(devices, monkeypatch, tmp_path):
    from myai.services.memory.skills import SkillsManager

    skills = SkillsManager(str(tmp_path))

    source, target = devices
    with source.begin() as db:
        _chat(db, 'portable')
        receipt = {'type': 'memory', 'id': 'memory-one', 'name': 'Erinnerung'}
        _message(db, 'a-question', 'portable', metadata={'context_receipt': [receipt]})
        _message(db, 'b-answer', 'portable', role='assistant')
        _message(db, 'c-followup', 'portable')
    with source() as db:
        (baseline,) = capture(db, 'alice', {}, skills_manager=skills, memory_entries=[])['records']
    with target.begin() as db:
        assert stage_changes(db, 'dana', [(None, baseline)])[0]['added'] == 1
        old_receipt = json.loads(db.get(ChatMessage, 'a-question').meta_data)['context_receipt'][0]
        assert old_receipt == receipt
    key = conversation_context.CHECKPOINT
    with source.begin() as db:
        history = conversation_context._read(db, 'alice', 'portable')
        boundary = db.get(ChatMessage, 'b-answer')
        checkpoint = {
            'version': conversation_context.CHECKPOINT_VERSION,
            'through_id': boundary.id,
            'summary': 'Zusammenfassung des bisherigen Gesprächs.',
            'prefix_hash': conversation_context._prefix_hash(history[:2]),
        }
        boundary.meta_data = json.dumps({key: checkpoint})
        db.flush()
        revision = conversation_context._state(db, 'alice', 'portable').revision
        conversation_context._mark_checkpoint(db, 'portable', revision, checkpoint, 2)
    with source() as db:
        current = capture(db, 'alice', {}, skills_manager=skills, memory_entries=[])
    transferred = normalize_packet(json.loads(json.dumps(current)))['records'][0]
    with target.begin() as db:
        assert stage_changes(db, 'dana', [(baseline, transferred)])[0]['updated'] == 1
        state = conversation_context._state(db, 'dana', 'portable')
        assert state.through_id is None
    patch_assistant(monkeypatch, 'SessionLocal', target)
    recent, summary, _ = conversation_context.load_context('dana', 'portable')
    assert [row['id'] for row in recent] == ['c-followup']
    model_messages, _ = conversation_context.model_context(recent, summary)
    assert checkpoint['summary'] in model_messages[0]['content']
    assert [row['id'] for row in conversation_context.load_history('dana', 'portable')] == [
        'a-question',
        'b-answer',
        'c-followup',
    ]
    with target.begin() as db:
        _message(
            db,
            'd-reply',
            'portable',
            role='assistant',
            metadata={
                'context_checkpoint_used': {'through_id': 'b-answer', 'summarized_count': 2},
            },
        )
    with target() as db:
        (continued,) = capture(db, 'dana', {}, skills_manager=skills, memory_entries=[])['records']
    with source.begin() as db:
        assert stage_changes(db, 'alice', [(transferred, continued)])[0]['updated'] == 1
        assert 'context_checkpoint_used' in json.loads(db.get(ChatMessage, 'd-reply').meta_data)
    with target.begin() as db:
        db.get(ChatMessage, 'a-question').content = 'Korrigierte alte Nachricht.'
    assert conversation_context.load_context('dana', 'portable')[1] is None
    with target() as db:
        edited = capture(db, 'dana', {}, skills_manager=skills, memory_entries=[])
    assert checkpoint['summary'] not in json.dumps(edited, ensure_ascii=False)
    with source.begin() as db:
        assert stage_changes(db, 'alice', [(continued, edited['records'][0])])[0]['updated'] == 1
        assert not db.get(ChatMessage, 'b-answer').meta_data

    stale_packet = deepcopy(current)
    stale_packet['records'][0]['values']['messages'][0]['content'] = 'Alter Text entfernt.'
    canonical = normalize_packet(stale_packet)
    assert checkpoint['summary'] not in json.dumps(canonical, ensure_ascii=False)

    bad_packet = deepcopy(current)
    bad_packet['records'][0]['values']['messages'][1]['metadata'][key]['through_id'] = 'a-question'
    with pytest.raises(ValueError, match='checkpoint'):
        normalize_packet(bad_packet)


def test_size_budget_keeps_a_small_chat_and_blocks_larger_chats(devices):
    source, _ = devices
    with source.begin() as db:
        for key in ('a-large', 'b-small', 'c-small'):
            _chat(db, key)
        _message(db, 'large', 'a-large', content='x' * 5000)
        _message(db, 'small', 'b-small', content='Ä 😀')
    with source() as db:
        full, blocked = records.export_with_blocked(db, 'alice', limit=10)
        assert not blocked
        budget = records._wire_size(full[1])
        exported, blocked = records.export_with_blocked(db, 'alice', limit=10, byte_budget=budget)
        assert exported == [full[1]]
        assert blocked == ['a-large', 'c-small']


def test_missing_schema_cannot_be_reported_as_prior_chats_deleted():
    engine = create_engine('sqlite:///:memory:')
    try:
        with sessionmaker(bind=engine)() as db, pytest.raises(ValueError, match='unavailable'):
            records.export_with_blocked(db, 'alice', limit=10, known_ids={'synced-chat'})
    finally:
        engine.dispose()
