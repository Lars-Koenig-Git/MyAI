"""Synthetic memory integration over the real pinned TLS sync session."""

import json
import time
from datetime import datetime

import pytest
from test_device_attachment_sync import sync_stores
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # establishes the synthetic import settings
from myai.base.database import Base, ChatMessage, Document, Note, Session
from myai.legacy_notes import ALIAS, document_id
from myai.app import device_memory_recovery, device_sync_operation, device_sync_runner
from myai.app.device_chat_records import export_with_blocked as portable_chats
from myai.app.device_memory_recovery import DeviceMemoryIntent
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_runner import DeviceSyncRunner
from myai.app.device_sync_store import get_identity, init_store
from myai.app.direct_note_session import (
    PreviewSession,
    persistent_identity,
)
from myai.engine.memory import MemoryManager
from myai.base import secret_storage


def _wait_for(predicate, *, tick=None, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tick:
            tick()
        if predicate():
            return
        time.sleep(0.025)
    raise AssertionError('Synthetic memory sync did not converge')


@pytest.fixture
def devices(monkeypatch, tmp_path):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'sync-app-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    result, engines = [], []
    for owner in ('phone', 'desktop'):
        engine = create_engine(f'sqlite:///{tmp_path / (owner + ".sqlite")}')
        engines.append(engine)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        manager = MemoryManager(str(tmp_path / (owner + '-brain')))
        with sessions.begin() as db:
            init_store(db)
            identity = get_identity(db, owner, persistent_identity)
        sessions.stores = sync_stores(sessions, tmp_path / owner, manager)
        engine.skills = sessions.stores['skills_manager']
        result.append((owner, sessions, identity, manager))
    try:
        yield result
    finally:
        for engine in engines:
            engine.dispose()


def _memory(manager, owner, identifier, text, *, uses=0, **extra):
    entry = manager.add_entry(text, owner=owner)
    entry.update(id=identifier, timestamp=123, uses=uses, **extra)
    return entry


def _chat(db, owner):
    created = datetime(2026, 1, 2, 3, 4, 5)
    db.add(
        Session(
            id='memory-chat',
            owner=owner,
            name='Synthetic memory chat',
            model='synthetic-model',
            endpoint_url='',
            headers={},
            mode='chat',
            created_at=created,
            last_message_at=created,
        )
    )
    messages = [
        ('question-pending', 'user', 'Ich mag Kräutertee am Morgen.', None),
        (
            'answer-pending',
            'assistant',
            'Soll ich mir das merken?',
            {
                'memory_proposals': [
                    {
                        'id': 'proposal-pending',
                        'source_message_id': 'question-pending',
                        'text': 'Ich mag Kräutertee am Morgen.',
                        'category': 'preference',
                        'character': '',
                        'status': 'pending',
                    }
                ]
            },
        ),
        ('question-accepted', 'user', 'Ich bevorzuge leise Morgen.', None),
        (
            'answer-accepted',
            'assistant',
            'Das habe ich gespeichert.',
            {
                'memory_proposals': [
                    {
                        'id': 'proposal-accepted',
                        'source_message_id': 'question-accepted',
                        'text': 'Ich bevorzuge leise Morgen.',
                        'category': 'preference',
                        'character': '',
                        'status': 'accepted',
                    }
                ]
            },
        ),
    ]
    for index, (ident, role, content, metadata) in enumerate(messages):
        db.add(
            ChatMessage(
                id=ident,
                session_id='memory-chat',
                role=role,
                content=content,
                timestamp=datetime(2026, 1, 2, 3, 4, 6 + index),
                meta_data=json.dumps(metadata) if metadata else None,
            )
        )


def _pair(devices, *, versions=None, monkeypatch=None, allow_failure=False):
    (a, a_sessions, a_identity, a_memory), (b, b_sessions, b_identity, b_memory) = devices
    real_call = DeviceSync.__call__

    def record_version(self, conn, **kwargs):
        if versions is not None:
            versions[self.owner] = kwargs['protocol_version']
        return real_call(self, conn, **kwargs)

    if monkeypatch is not None:
        monkeypatch.setattr(DeviceSync, '__call__', record_version)
    left = PreviewSession(
        owner=a,
        synchronize=DeviceSync(a, a_sessions, **a_sessions.stores),
        identity=a_identity,
        ready_timeout=10,
    )
    right = PreviewSession(
        owner=b,
        synchronize=DeviceSync(b, b_sessions, **b_sessions.stores),
        identity=b_identity,
        ready_timeout=10,
    )
    try:
        address = left.start_listener(
            host='127.0.0.1', port=0, peer_certificate=b_identity[0], peer_fingerprint=b_identity[2].hex()
        )
        right.start_connect(**address, peer_certificate=a_identity[0], peer_fingerprint=a_identity[2].hex())
        terminal = lambda: all(item.status()['state'] in ('complete', 'failed') for item in (left, right))
        _wait_for(terminal)
        if not allow_failure:
            assert [item.status()['state'] for item in (left, right)] == ['complete', 'complete']
        return left, right
    except BaseException:
        left.stop()
        right.stop()
        raise


def _runner_pair(devices, monkeypatch):
    monkeypatch.setattr(device_sync_runner, '_CONNECT_INTERVAL', 0.04)
    monkeypatch.setattr(device_sync_runner, '_RETRY_INTERVAL', 0.04)
    runners = [DeviceSyncRunner(item[1], lambda _: False, **item[1].stores) for item in devices]

    def tick():
        for runner in runners:
            runner.tick()

    return runners, tick


def _entries(manager, owner):
    return {entry['id']: entry for entry in manager.load(owner=owner)}


def test_current_peers_sync_memories_proposals_and_automatic_replacement(devices, monkeypatch):
    (
        (phone, phone_sessions, phone_identity, phone_memory),
        (desktop, desktop_sessions, _desktop_identity, desktop_memory),
    ) = devices
    phone_memory.save(
        [
            _memory(phone_memory, phone, 'edit-me', 'Kaffee nach dem Mittagessen', uses=7),
            _memory(phone_memory, phone, 'delete-me', 'Alter synthetischer Eintrag', uses=3),
            _memory(phone_memory, phone, 'replace-old', 'Früherer synthetischer Fakt', uses=5),
        ]
    )
    with phone_sessions.begin() as db:
        _chat(db, phone)
        db.add(Note(id='ordinary-note', owner=phone, title='Portable note', content='Still syncs'))

    versions = {}
    left, right = _pair(devices, versions=versions, monkeypatch=monkeypatch)
    try:
        assert versions == {'phone': 50, 'desktop': 50}
        copied = _entries(desktop_memory, desktop)
        assert set(copied) == {'edit-me', 'delete-me', 'replace-old'}
        assert copied['edit-me']['uses'] == copied['delete-me']['uses'] == 0
        with desktop_sessions() as db:
            assert db.get(Note, 'ordinary-note').note_type == ALIAS
            assert db.get(Note, 'ordinary-note').content is None
            assert db.get(Document, document_id('ordinary-note')).current_content == 'Still syncs'
            assert db.get(Session, 'memory-chat').owner == desktop
            receipts = {
                row.id: json.loads(row.meta_data) if row.meta_data else {}
                for row in db.query(ChatMessage).filter(ChatMessage.session_id == 'memory-chat').all()
            }
        assert receipts['answer-pending']['memory_proposals'][0]['status'] == 'pending'
        assert receipts['answer-accepted']['memory_proposals'][0]['status'] == 'accepted'
        assert 'proposal-pending' not in _entries(desktop_memory, desktop)
        assert 'proposal-accepted' not in _entries(desktop_memory, desktop)
    finally:
        left.stop()
        right.stop()

    # Local usage is deliberately different on each device before the automatic pass.
    local = _entries(phone_memory, phone)
    local['edit-me']['text'] = 'Kaffee nach dem späten Mittagessen'
    local['edit-me']['uses'] = 12
    local['replace-old'].update(superseded_by='replace-new', superseded_at=456)
    local['replace-new'] = _memory(
        phone_memory, phone, 'replace-new', 'Aktueller synthetischer Fakt', replaces_id='replace-old'
    )
    local.pop('delete-me')
    local['brand-new'] = _memory(phone_memory, phone, 'brand-new', 'Neuer synthetischer Eintrag', uses=4)
    phone_memory.save(list(local.values()))
    desktop_local = _entries(desktop_memory, desktop)
    desktop_local['edit-me']['uses'] = 9
    desktop_memory.save(list(desktop_local.values()))

    runners, tick = _runner_pair(devices, monkeypatch)
    try:

        def synchronized():
            entries = _entries(desktop_memory, desktop)
            return (
                'edit-me' in entries
                and entries['edit-me']['text'] == 'Kaffee nach dem späten Mittagessen'
                and 'delete-me' not in entries
                and {'replace-old', 'replace-new', 'brand-new'} <= entries.keys()
            )

        _wait_for(synchronized, tick=tick)
        copied = _entries(desktop_memory, desktop)
        assert copied['edit-me']['uses'] == 9
        assert copied['replace-old']['superseded_by'] == 'replace-new'
        assert copied['replace-new']['replaces_id'] == 'replace-old'
        assert copied['brand-new']['uses'] == 0
        assert _entries(phone_memory, phone)['edit-me']['uses'] == 12
        with desktop_sessions() as db:
            assert db.get(Document, document_id('ordinary-note')).current_content == 'Still syncs'
    finally:
        for runner in runners:
            runner.close()


def test_chat_checksum_survives_backfilled_activity_on_restart(devices):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        _chat(db, owner)
        db.get(Session, 'memory-chat').last_message_at = None
    with sessions() as db:
        before, blocked = portable_chats(db, owner, limit=10)
        assert blocked == []
    with sessions.begin() as db:
        latest = db.get(ChatMessage, 'answer-accepted').timestamp
        db.get(Session, 'memory-chat').last_message_at = latest
    with sessions() as db:
        after, blocked = portable_chats(db, owner, limit=10)
        assert blocked == [] and before == after
        assert after[0]['values']['last_message_at'] == latest.isoformat()


def test_foreign_proposal_ids_and_private_memory_sources_stay_local(devices):
    (a, a_sessions, _, a_manager), (b, b_sessions, _, b_manager) = devices
    with a_sessions.begin() as db:
        _chat(db, a)
        db.add(Session(id='private-chat', owner=a, name='Incognito', model='synthetic-model', endpoint_url=''))
    a_manager.save(
        [
            _memory(
                a_manager,
                a,
                'reserved-elsewhere',
                'Text aus einer bestätigten Erinnerung',
                source='confirmed_proposal',
                proposal_id='reserved-elsewhere',
                session_id='historical-chat',
                character='',
            ),
            _memory(a_manager, a, 'private-memory', 'Text aus einem privaten Gespräch', session_id='private-chat'),
        ]
    )
    with b_sessions.begin() as db:
        db.add(
            Session(
                id='other-proposal-chat', owner='other', name='Other chat', model='synthetic-model', endpoint_url=''
            )
        )
        db.add(
            ChatMessage(
                id='other-proposal-answer',
                session_id='other-proposal-chat',
                role='assistant',
                content='Anderer Vorschlag',
                meta_data=json.dumps(
                    {'memory_proposals': [{'id': 'reserved-elsewhere', 'status': 'pending', 'text': 'Anderer Inhalt'}]}
                ),
            )
        )
    b_manager.save([_memory(b_manager, 'other', 'proposal-pending', 'Fremde Erinnerung')])

    _pair(devices)
    assert [item['id'] for item in b_manager.load_all()] == ['proposal-pending']
    with b_sessions() as db:
        assert db.get(Session, 'memory-chat') is None
        assert db.get(Session, 'private-chat') is None
        assert 'reserved-elsewhere' in db.get(ChatMessage, 'other-proposal-answer').meta_data


def test_journal_recovers_a_committed_sql_memory_sync(devices, monkeypatch):
    (
        (phone, phone_sessions, _phone_identity, phone_memory),
        (desktop, desktop_sessions, _desktop_identity, desktop_memory),
    ) = devices
    phone_memory.save([_memory(phone_memory, phone, 'recover-me', 'Before operation')])
    left, right = _pair(devices)
    left.stop()
    right.stop()

    changed = _entries(phone_memory, phone)
    changed['recover-me']['text'] = 'Committed through SQL and journal'
    phone_memory.save(list(changed.values()))
    original_finish = device_sync_operation._complete_memory_write
    interrupted = []

    def stop_after_sql_commit(sessions, manager):
        if manager is desktop_memory and not interrupted:
            interrupted.append(True)
            raise RuntimeError('synthetic process exit after SQL commit')
        return original_finish(sessions, manager)

    monkeypatch.setattr(device_sync_operation, '_complete_memory_write', stop_after_sql_commit)
    # Reuse the authenticated pairing saved by the first session and exercise
    # the operation boundary where SQL has committed but memory.json is pending.
    _left, _right = _pair(devices, monkeypatch=monkeypatch, allow_failure=True)
    _left.stop()
    _right.stop()
    assert interrupted == [True]
    assert device_memory_recovery.pending_memory_sync(desktop_sessions)
    with desktop_sessions() as db:
        assert db.get(DeviceMemoryIntent, 'memory.json') is not None
    device_sync_recovery = device_memory_recovery.finish_memory_sync
    assert device_sync_recovery(desktop_sessions, desktop_memory)
    assert not device_memory_recovery.pending_memory_sync(desktop_sessions)
    assert _entries(desktop_memory, desktop)['recover-me']['text'] == 'Committed through SQL and journal'
