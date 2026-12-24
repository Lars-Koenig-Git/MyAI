"""End-to-end synthetic coverage for project sync over pinned loopback TLS."""

import json
import time
from datetime import datetime

import pytest
from test_device_attachment_sync import sync_stores
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # configure the synthetic import database
from myai.base.database import Base, ChatMessage, Note, Project, Session, install_history_tracking
from myai.app import device_sync_operation
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_runner import DeviceSyncRunner
from myai.app.device_sync_store import get_identity, init_store
from myai.app.direct_note_session import PreviewSession, persistent_identity
from myai.base import secret_storage


def _wait_for(predicate, *, tick=None, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tick:
            tick()
        if predicate():
            return
        time.sleep(0.025)
    raise AssertionError('Synthetic device sync did not converge')


@pytest.fixture
def devices(monkeypatch, tmp_path):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'sync-app-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    result, engines = [], []
    for owner in ('phone', 'desktop'):
        engine = create_engine(f'sqlite:///{tmp_path / (owner + ".sqlite")}')
        engines.append(engine)
        Base.metadata.create_all(engine)
        install_history_tracking(engine)
        sessions = sessionmaker(bind=engine)
        with sessions.begin() as db:
            init_store(db)
            identity = get_identity(db, owner, persistent_identity)
        sessions.stores = sync_stores(sessions, tmp_path / owner)
        result.append((owner, sessions, identity))
    try:
        yield result
    finally:
        for engine in engines:
            engine.dispose()


def _chat(db, identifier, owner, *, folder=None, content='Synthetic text', metadata=None):
    created = datetime(2026, 1, 2, 3, 4, 5)
    db.add(
        Session(
            id=identifier,
            owner=owner,
            name=identifier,
            model='synthetic-model',
            endpoint_url='',
            headers={},
            mode='chat',
            folder=folder,
            created_at=created,
            last_message_at=created,
        )
    )
    db.flush()
    db.add(
        ChatMessage(
            id=f'{identifier}-message',
            session_id=identifier,
            role='user',
            content=content,
            timestamp=created,
            meta_data=json.dumps(metadata) if metadata is not None else None,
        )
    )


def _project(db, identifier='project-stable-id', owner='phone', *, name='Research'):
    db.add(
        Project(
            id=identifier,
            owner=owner,
            name=name,
            instructions='Keep the answer concise.',
            context='Synthetic background.',
        )
    )


def _pair(devices, monkeypatch=None, *, versions=None):
    (left_owner, left_sessions, left_identity), (right_owner, right_sessions, right_identity) = devices
    real_call = DeviceSync.__call__

    def sync_with_version(self, conn, **kwargs):
        if versions is not None:
            versions[self.owner] = kwargs['protocol_version']
        return real_call(self, conn, **kwargs)

    if monkeypatch is not None:
        monkeypatch.setattr(DeviceSync, '__call__', sync_with_version)
    left = PreviewSession(
        owner=left_owner,
        synchronize=DeviceSync(left_owner, left_sessions, **left_sessions.stores),
        identity=left_identity,
        ready_timeout=10,
    )
    right = PreviewSession(
        owner=right_owner,
        synchronize=DeviceSync(right_owner, right_sessions, **right_sessions.stores),
        identity=right_identity,
        ready_timeout=10,
    )
    try:
        address = left.start_listener(
            host='127.0.0.1', port=0, peer_certificate=right_identity[0], peer_fingerprint=right_identity[2].hex()
        )
        right.start_connect(**address, peer_certificate=left_identity[0], peer_fingerprint=left_identity[2].hex())
        _wait_for(lambda: all(session.status()['state'] == 'complete' for session in (left, right)))
        return left, right
    except BaseException:
        left.stop()
        right.stop()
        raise


def _start_runners(devices, monkeypatch):
    monkeypatch.setattr('myai.app.device_sync_runner._CONNECT_INTERVAL', 0.04)
    monkeypatch.setattr('myai.app.device_sync_runner._RETRY_INTERVAL', 0.04)
    runners = [DeviceSyncRunner(item[1], lambda _: False, **item[1].stores) for item in devices]

    def tick():
        for runner in runners:
            runner.tick()

    return runners, tick


def _result(runner, owner, peer_identity):
    return runner.result(owner, peer_identity[2].hex()) or {}


def test_initial_transfer_rename_update_detach_and_delete(devices, monkeypatch):
    (phone, phone_sessions, phone_identity), (desktop, desktop_sessions, _) = devices
    with phone_sessions.begin() as db:
        _project(db)
        _chat(
            db,
            'project-chat',
            phone,
            folder='Research',
            content='Project conversation',
            metadata={
                'context_receipt': [
                    {'type': 'project', 'id': 'project-stable-id', 'name': 'Research', 'truncated': False}
                ],
                'attachment_refs': [],
            },
        )
        _chat(db, 'plain-chat', phone, content='Plain conversation')
        db.add(Note(id='portable-note', owner=phone, title='Synthetic note', content='Note body'))

    versions = {}
    packets = []
    real_exchange = device_sync_operation.exchange_records

    def capture_v4_packets(conn, *, local, **kwargs):
        packets.append(local)
        return real_exchange(conn, local=local, **kwargs)

    monkeypatch.setattr(device_sync_operation, 'exchange_records', capture_v4_packets)
    left, right = _pair(devices, monkeypatch, versions=versions)
    try:
        assert versions == {'phone': 50, 'desktop': 50}
        source_packet = next(
            packet
            for packet in packets
            if packet['version'] == 50 and any(record['id'] == 'project-stable-id' for record in packet['records'])
        )
        project_record = next(record for record in source_packet['records'] if record['kind'] == 'project')
        chat_record = next(record for record in source_packet['records'] if record['id'] == 'project-chat')
        assert project_record['id'] == 'project-stable-id'
        assert chat_record['values']['folder'] == 'project-stable-id'
        with desktop_sessions() as db:
            project = db.get(Project, 'project-stable-id')
            assert (project.owner, project.name, project.context, project.instructions) == (
                desktop,
                'Research',
                'Synthetic background.',
                'Keep the answer concise.',
            )
            attached = db.get(Session, 'project-chat')
            assert attached.owner == desktop and attached.folder == 'Research'
            assert db.get(ChatMessage, 'project-chat-message').content == 'Project conversation'
            assert json.loads(db.get(ChatMessage, 'project-chat-message').meta_data) == {
                'attachment_refs': [],
                'context_receipt': [
                    {'type': 'project', 'id': 'project-stable-id', 'name': 'Research', 'truncated': False}
                ],
            }
            assert db.get(Session, 'plain-chat').folder is None
            assert db.get(Note, 'portable-note').owner == desktop
    finally:
        left.stop()
        right.stop()

    runners, tick = _start_runners(devices, monkeypatch)
    try:
        with phone_sessions.begin() as db:
            project = db.get(Project, 'project-stable-id')
            project.name = 'Research Renamed'
            project.context = 'Updated synthetic background.'
            project.instructions = 'Use the new synthetic instructions.'
            db.get(Session, 'project-chat').folder = 'Research Renamed'
        _wait_for(
            lambda: _project_matches(
                desktop_sessions,
                desktop,
                'Research Renamed',
                'Updated synthetic background.',
                'Use the new synthetic instructions.',
            ),
            tick=tick,
        )
        with desktop_sessions() as db:
            assert db.get(Session, 'project-chat').folder == 'Research Renamed'

        # A move out of the project and its deletion arrive in one sync batch.
        with phone_sessions.begin() as db:
            db.get(Session, 'project-chat').folder = None
            db.delete(db.get(Project, 'project-stable-id'))
        _wait_for(
            lambda: (
                _project_missing(desktop_sessions, 'project-stable-id')
                and _chat_folder(desktop_sessions, 'project-chat') is None
            ),
            tick=tick,
        )
        with desktop_sessions() as db:
            assert db.get(ChatMessage, 'project-chat-message').content == 'Project conversation'
            assert db.get(Session, 'plain-chat').folder is None
    finally:
        for runner in runners:
            runner.close()


def _project_matches(sessions, owner, name, context, instructions):
    with sessions() as db:
        row = db.get(Project, 'project-stable-id')
        return bool(
            row and (row.owner, row.name, row.context, row.instructions) == (owner, name, context, instructions)
        )


def _project_missing(sessions, identifier):
    with sessions() as db:
        return db.get(Project, identifier) is None


def _chat_folder(sessions, identifier):
    with sessions() as db:
        row = db.get(Session, identifier)
        return row.folder if row else 'missing'


def test_parallel_project_edits_conflict_without_relinking_either_chat(devices, monkeypatch):
    (phone, phone_sessions, phone_identity), (desktop, desktop_sessions, _) = devices
    with phone_sessions.begin() as db:
        _project(db)
        _chat(db, 'project-chat', phone, folder='Research')
    left, right = _pair(devices, monkeypatch)
    left.stop()
    right.stop()
    runners, tick = _start_runners(devices, monkeypatch)
    try:
        with phone_sessions.begin() as db:
            db.get(Project, 'project-stable-id').name = 'Phone version'
            db.get(Session, 'project-chat').folder = 'Phone version'
        with desktop_sessions.begin() as db:
            db.get(Project, 'project-stable-id').name = 'Desktop version'
            db.get(Session, 'project-chat').folder = 'Desktop version'
        _wait_for(lambda: _result(runners[1], desktop, phone_identity).get('conflicts') == 1, tick=tick)
        with phone_sessions() as db:
            assert db.get(Project, 'project-stable-id').name == 'Phone version'
            assert db.get(Session, 'project-chat').folder == 'Phone version'
        with desktop_sessions() as db:
            assert db.get(Project, 'project-stable-id').name == 'Desktop version'
            assert db.get(Session, 'project-chat').folder == 'Desktop version'
    finally:
        for runner in runners:
            runner.close()


@pytest.mark.parametrize('collision', ('foreign-id', 'foreign-name', 'legacy-folder'))
def test_project_collision_preserves_existing_context_and_blocks_member_chat(devices, monkeypatch, collision):
    (phone, phone_sessions, _), (desktop, desktop_sessions, _) = devices
    with phone_sessions.begin() as db:
        _project(db, identifier='incoming-project', name='Shared research')
        _chat(db, 'incoming-chat', phone, folder='Shared research', content='Incoming private text')
    with desktop_sessions.begin() as db:
        if collision == 'foreign-id':
            db.add(
                Project(
                    id='incoming-project',
                    owner='other-profile',
                    name='Foreign context',
                    instructions='Do not replace.',
                    context='Foreign-only text.',
                )
            )
        elif collision == 'foreign-name':
            db.add(
                Project(
                    id='foreign-project',
                    owner='other-profile',
                    name='Shared research',
                    instructions='Keep foreign instructions.',
                    context='Keep foreign context.',
                )
            )
        else:
            # This is a legacy folder without project metadata; importing the
            # same name must not reinterpret its existing chats as project members.
            _chat(db, 'legacy-chat', desktop, folder='Shared research', content='Keep local')
    left, right = _pair(devices, monkeypatch)
    try:
        with desktop_sessions() as db:
            if collision == 'foreign-id':
                assert db.get(Project, 'incoming-project').owner == 'other-profile'
                assert db.get(Session, 'incoming-chat') is None
                project = db.get(Project, 'incoming-project')
                assert (project.name, project.instructions, project.context) == (
                    'Foreign context',
                    'Do not replace.',
                    'Foreign-only text.',
                )
                assert db.get(Session, 'legacy-chat') is None
            elif collision == 'foreign-name':
                project = db.get(Project, 'incoming-project')
                foreign = db.get(Project, 'foreign-project')
                chat = db.get(Session, 'incoming-chat')
                assert (project.owner, project.name) == (desktop, 'Shared research')
                assert (foreign.owner, foreign.instructions, foreign.context) == (
                    'other-profile',
                    'Keep foreign instructions.',
                    'Keep foreign context.',
                )
                assert (chat.owner, chat.folder) == (desktop, 'Shared research')
            else:
                assert db.get(Project, 'incoming-project') is None
                assert db.get(Session, 'incoming-chat') is None
                assert db.get(Session, 'legacy-chat').folder == 'Shared research'
                assert db.get(ChatMessage, 'legacy-chat-message').content == 'Keep local'
    finally:
        left.stop()
        right.stop()
