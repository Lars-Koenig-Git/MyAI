"""Synthetic encrypted sync with two independent local databases."""

import socket
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_device_attachment_sync import sync_stores
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # prepare the synthetic import settings
from myai.base.database import (
    CalendarCal,
    CalendarEvent,
    ChatMessage,
    Document,
    DocumentVersion,
    Note,
    Project,
    Session,
)
from myai.app import (
    device_discovery,
    device_preview_routes,
    device_records,
    device_sync_operation,
    device_sync_runner as runner_module,
    network,
)
from myai.app.device_discovery import DiscoveryResponder
from myai.app.device_sync_merge import digest, plan, shared_bases
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_store import get_identity, init_store, read_peer, remove_peer, save_peer
from myai.app.direct_note_session import PreviewSession, persistent_identity
from myai.base import secret_storage


def wait_for(predicate, *, tick=lambda: None):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        tick()
        if predicate():
            return
        time.sleep(0.035)
    raise AssertionError('Sync did not converge')


@pytest.fixture
def devices(monkeypatch, tmp_path):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'sync-app-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    outputs = []
    engines = []
    for owner in ('phone', 'desktop'):
        engine = create_engine(f'sqlite:///{tmp_path / (owner + ".sqlite")}')
        engines.append(engine)
        from myai.base.database import Base

        Base.metadata.create_all(engine)
        db_sessions = sessionmaker(bind=engine)
        db_sessions.stores = sync_stores(db_sessions, tmp_path / owner)
        with db_sessions.begin() as db:
            init_store(db)
            identity = get_identity(db, owner, persistent_identity)
        outputs.append((owner, db_sessions, identity))
    try:
        yield outputs
    finally:
        for engine in engines:
            engine.dispose()


def test_initial_pair_followed_by_automatic_change_delete_conflict_and_revocation(devices, monkeypatch):
    ((a, a_sessions, a_identity), (b, b_sessions, b_identity)) = devices
    with a_sessions.begin() as db:
        db.add(
            Note(
                id='note-a',
                owner=a,
                title='Owner A synthetic reminder',
                content='original',
                due_date='2040-01-01T08:00:00',
            )
        )
        db.add(CalendarCal(id='local-cal', owner=a, name='Test calendar', source='local'))
        db.add(
            Session(
                id='chat-a',
                owner=a,
                name='Synthetischer Chat',
                model='fixture-model',
                endpoint_url='https://credential-bound.example.test',
                headers={'api-key': 'test-secret'},
                mode='chat',
            )
        )
        db.add(
            Document(
                id='doc-a',
                owner=a,
                title='Synthetisches Dokument',
                language='markdown',
                current_content='Erste Fassung',
            )
        )
        db.flush()
        db.add(ChatMessage(id='message-a', session_id='chat-a', role='user', content='Erste Nachricht'))
        db.add(
            DocumentVersion(
                id='version-a', document_id='doc-a', version_number=1, content='Erste Fassung', source='user'
            )
        )
        db.add(
            CalendarEvent(
                uid='local-event',
                calendar_id='local-cal',
                summary='Synthetic event',
                dtstart=datetime(2040, 1, 1, 9),
                dtend=datetime(2040, 1, 1, 10),
                reminder_minutes=15,
            )
        )
    with b_sessions.begin() as db:
        db.add(Note(id='task-b', owner=b, title='Synthetic task', board_status='todo'))
        db.add(Note(id='other-only', owner='different-owner', title='Foreign local row'))

    left = PreviewSession(owner=a, synchronize=DeviceSync(a, a_sessions, **a_sessions.stores), identity=a_identity)
    right = PreviewSession(owner=b, synchronize=DeviceSync(b, b_sessions, **b_sessions.stores), identity=b_identity)
    try:
        address = left.start_listener(
            host='127.0.0.1', port=0, peer_certificate=b_identity[0], peer_fingerprint=b_identity[2].hex()
        )
        right.start_connect(**address, peer_certificate=a_identity[0], peer_fingerprint=a_identity[2].hex())
        wait_for(lambda: all(session.status()['state'] == 'complete' for session in (left, right)))
        assert left.status()['result'] == {
            'keys_received': {},
            'keys_sent': {},
            'peer_device': 'pc',
            'added': 1,
            'updated': 0,
            'removed': 0,
            'conflicts': 0,
            'excluded': 0,
        }
        assert right.status()['result']['added'] == 5
    finally:
        left.stop()
        right.stop()

    with a_sessions.begin() as db:
        assert db.get(Note, 'task-b').owner == a and db.get(Note, 'other-only') is None
        db.get(Note, 'note-a').content = 'edited on the phone'
        db.delete(db.get(CalendarEvent, 'local-event'))
        db.add(ChatMessage(id='message-2', session_id='chat-a', role='assistant', content='Antwort nach dem Koppeln'))
        doc = db.get(Document, 'doc-a')
        doc.current_content = 'Zweite Fassung'
        doc.version_count = 2
        doc.archived = True
        db.add(
            DocumentVersion(
                id='version-b', document_id='doc-a', version_number=2, content='Zweite Fassung', source='user'
            )
        )
    with b_sessions.begin() as db:
        assert db.get(CalendarEvent, 'local-event').reminder_minutes == 15
        assert db.get(Note, 'note-a').owner == b
        chat = db.get(Session, 'chat-a')
        assert chat.owner == b and chat.endpoint_url == '' and not chat.headers
        assert db.get(ChatMessage, 'message-a').content == 'Erste Nachricht'
        assert db.get(Document, 'doc-a').owner == b and db.get(DocumentVersion, 'version-a').content == 'Erste Fassung'
        db.get(Note, 'task-b').board_status = 'done'

    # Recreate both workers without exchanging any codes or user interaction.
    monkeypatch.setattr(runner_module, '_CONNECT_INTERVAL', 0.06)
    monkeypatch.setattr(runner_module, '_RETRY_INTERVAL', 0.06)
    failed = []
    real_stage = device_sync_operation.stage_changes

    def interrupted_commit(db, owner, changes, **kwargs):
        result = real_stage(db, owner, changes, **kwargs)
        if owner == b and result[0]['removed'] and not failed:
            failed.append(True)
            raise RuntimeError('synthetic failure after staging, before commit')
        return result

    monkeypatch.setattr(device_sync_operation, 'stage_changes', interrupted_commit)
    a_runner = runner_module.DeviceSyncRunner(a_sessions, lambda _: False, **a_sessions.stores)
    b_runner = runner_module.DeviceSyncRunner(b_sessions, lambda _: False, **b_sessions.stores)

    def tick():
        a_runner.tick()
        b_runner.tick()

    def counts(runner, owner, other):
        return runner.result(owner, other[2].hex()) or {}

    def task_reached_phone():
        with a_sessions() as db:
            return db.get(Note, 'task-b').board_status == 'done'

    try:
        wait_for(lambda: counts(b_runner, b, a_identity).get('removed') == 1, tick=tick)
        wait_for(task_reached_phone, tick=tick)
        assert failed == [True]
        with b_sessions() as db:
            assert db.get(Note, 'note-a').content == 'edited on the phone'
            assert db.get(CalendarEvent, 'local-event') is None
            assert db.get(ChatMessage, 'message-2').content == 'Antwort nach dem Koppeln'
            doc = db.get(Document, 'doc-a')
            assert doc.archived and doc.version_count == 2 and doc.current_content == 'Zweite Fassung'
            assert [version.content for version in doc.versions] == ['Erste Fassung', 'Zweite Fassung']

        with a_sessions.begin() as db:
            db.get(Note, 'note-a').content = 'parallel A'
            db.delete(db.get(Note, 'task-b'))
            doc = db.get(Document, 'doc-a')
            doc.current_content = 'Fassung am Telefon'
            doc.version_count = 3
            db.add(
                DocumentVersion(
                    id='version-phone',
                    document_id='doc-a',
                    version_number=3,
                    content=doc.current_content,
                    source='user',
                )
            )
        with b_sessions.begin() as db:
            db.get(Note, 'note-a').content = 'parallel B'
            db.get(Note, 'task-b').content = 'parallel task edit'
            doc = db.get(Document, 'doc-a')
            doc.current_content = 'Fassung am Computer'
            doc.version_count = 3
            db.add(
                DocumentVersion(
                    id='version-desktop',
                    document_id='doc-a',
                    version_number=3,
                    content=doc.current_content,
                    source='user',
                )
            )
        wait_for(
            lambda: all(
                result.get('conflicts') == 3
                for result in (counts(b_runner, b, a_identity), counts(a_runner, a, b_identity))
            ),
            tick=tick,
        )
        details = counts(b_runner, b, a_identity)['conflict_details']
        # Each of the three can be decided here (the document by keeping a copy); sorted by kind and id.
        assert [(item['kind'], item['reason']) for item in details] == [
            ('document', 'divergent'),
            ('note', 'divergent'),
            ('task', 'divergent'),
        ]
        document, note, task = details
        assert all(item['local_present'] and item['peer_present'] for item in (note, document))
        assert note['title'] == 'Owner A synthetic reminder'
        assert note['reference'] == 'note-a'
        assert task['title'] == 'Synthetic task' and not task['peer_present']
        phone_task = next(
            item for item in counts(a_runner, a, b_identity)['conflict_details'] if item['reference'] == 'task-b'
        )
        assert phone_task['title'] == 'Synthetic task' and not phone_task['local_present']
        assert document['resolution']['action'] == 'keep_document_copy'
        assert 'resolution' in note and 'resolution' in task
        with a_sessions.begin() as db:
            assert db.get(Note, 'note-a').content == 'parallel A'
            assert db.get(Note, 'task-b') is None
            assert db.get(Document, 'doc-a').current_content == 'Fassung am Telefon'
            assert db.get(DocumentVersion, 'version-phone').version_number == 3
            assert db.get(DocumentVersion, 'version-desktop') is None
            peer = read_peer(db, a, b_identity[2].hex())
            assert remove_peer(db, a, b_identity[2].hex(), expected=peer)
        with b_sessions.begin() as db:
            assert db.get(Note, 'note-a').content == 'parallel B'
            assert db.get(Note, 'task-b').content == 'parallel task edit'
            assert db.get(Document, 'doc-a').current_content == 'Fassung am Computer'
            assert db.get(DocumentVersion, 'version-desktop').version_number == 3
            assert db.get(DocumentVersion, 'version-phone') is None
            db.add(Note(id='after-unpair', owner=b, title='Synthetic after unpair'))
        for _ in range(8):
            tick()
            time.sleep(0.035)
        with a_sessions() as db:
            assert db.get(Note, 'after-unpair') is None
    finally:
        a_runner.close()
        b_runner.close()


def test_reviewed_conflicts_apply_only_matching_peer_revisions_after_reopening(devices, monkeypatch):
    ((phone, phone_db, phone_id), (desk, desk_db, desk_id)) = devices
    phone_pin = phone_id[2].hex()
    host, port = '127.0.0.1', 0

    def exchange(*, paired):
        nonlocal port
        listener = PreviewSession(
            owner=phone,
            synchronize=DeviceSync(phone, phone_db, paired_only=paired, **phone_db.stores),
            identity=phone_id,
        )
        connector = PreviewSession(
            owner=desk, synchronize=DeviceSync(desk, desk_db, paired_only=paired, **desk_db.stores), identity=desk_id
        )
        try:
            address = listener.start_listener(
                host=host, port=port, peer_certificate=desk_id[0], peer_fingerprint=desk_id[2].hex()
            )
            port = address['port']
            connector.start_connect(**address, peer_certificate=phone_id[0], peer_fingerprint=phone_pin)
            wait_for(lambda: all(item.status()['state'] == 'complete' for item in (listener, connector)))
            return connector.status()['result']
        finally:
            connector.stop()
            listener.stop()

    with phone_db.begin() as db:
        db.add_all(
            [
                Note(
                    id='shared-note',
                    owner=phone,
                    title='Synthetic reminder',
                    content='Original',
                    due_date='2040-01-01T09:30:00',
                ),
                Note(id='shared-task', owner=phone, title='Synthetic task', board_status='todo'),
                CalendarCal(id='shared-calendar', owner=phone, name='Synthetic calendar', source='local'),
                CalendarEvent(
                    uid='shared-event',
                    calendar_id='shared-calendar',
                    summary='Original appointment',
                    dtstart=datetime(2040, 1, 1, 10),
                    dtend=datetime(2040, 1, 1, 11),
                ),
            ]
        )
    exchange(paired=False)
    with phone_db.begin() as db:
        db.get(Note, 'shared-note').content = 'Phone revision one'
        db.delete(db.get(Note, 'shared-task'))
        db.get(CalendarEvent, 'shared-event').summary = 'Phone appointment'
    with desk_db.begin() as db:
        db.get(Note, 'shared-note').content = 'Desk revision'
        db.get(Note, 'shared-task').content = 'Desk task edit'
        db.get(CalendarEvent, 'shared-event').summary = 'Desk appointment'
    last = exchange(paired=True)
    assert last['conflicts'] == 3
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(get_username_for_token=lambda token: {'desk-session': desk}.get(token))
    app.state.device_sync = SimpleNamespace(
        result=lambda owner, pin: last if (owner, pin) == (desk, phone_pin) else None
    )
    app.include_router(device_preview_routes.router)

    def owner(request: Request):
        return request.headers.get('X-Owner', '')

    app.dependency_overrides[device_preview_routes._owner] = owner
    monkeypatch.setattr(device_preview_routes, 'SessionLocal', desk_db)
    pair = '/api/myai/assistant/devices/preview/paired'
    url = f'{pair}/{phone_pin}/conflicts'

    def choices():
        return {item['reference']: item['resolution'] for item in last['conflict_details']}

    with TestClient(app, headers={'X-Owner': desk}, cookies={'odysseus_session': 'desk-session'}) as browser:
        first = choices()['shared-note']
        assert 'Desk revision' in first['local'] and 'Phone revision one' in first['peer']
        assert browser.post(url, json={'token': '0' * 64}).status_code == 409
        assert browser.post(url, json={'token': first['token']}, headers={'X-Owner': phone}).status_code == 401
        assert browser.post(url, json={'token': first['token']}).json() == {'state': 'queued'}
        assert browser.post(url, json={'token': first['token']}).json() == {'state': 'queued'}
        state = browser.get(pair + '/list').json()['devices'][0]
        visible = next(item for item in state['last']['conflict_details'] if item['reference'] == 'shared-note')
        assert visible['resolution'] == {**first, 'state': 'queued'}
        assert state['pending_conflict_choices'] == []
        app.state.device_sync = None
        restored = browser.get(pair + '/list').json()['devices'][0]
        assert restored['pending_conflict_choices'] == [
            {'kind': 'note', 'reference': 'shared-note', 'token': first['token']}
        ]
        assert browser.delete(url + '/' + first['token']).json() == {'state': 'cancelled'}
        app.state.device_sync = SimpleNamespace(result=lambda *_: last)
        assert browser.post(url, json={'token': first['token']}).json() == {'state': 'queued'}

        with phone_db.begin() as db:
            db.get(Note, 'shared-note').content = 'Phone revision two'
        last = exchange(paired=True)
        with desk_db() as db:
            assert db.get(Note, 'shared-note').content == 'Desk revision'
            assert read_peer(db, desk, phone_pin)['choices'] == {}
        assert browser.post(url, json={'token': first['token']}).status_code == 409
        assert 'fehlt' in choices()['shared-task']['peer']
        assert 'Phone appointment' in choices()['shared-event']['peer']
        for version in choices().values():
            assert browser.post(url, json={'token': version['token']}).json() == {'state': 'queued'}

        last = exchange(paired=True)
        assert (last['updated'], last['removed'], last['conflicts']) == (2, 1, 0)
        assert exchange(paired=True)['conflicts'] == 0
        with desk_db() as db:
            assert db.get(Note, 'shared-note').content == 'Phone revision two'
            assert db.get(Note, 'shared-task') is None
            assert db.get(CalendarEvent, 'shared-event').summary == 'Phone appointment'
            assert read_peer(db, desk, phone_pin)['choices'] == {}


def test_address_change_recovers_through_udp_then_pinned_tls(devices, monkeypatch):
    (phone, phone_db, phone_tls), (desktop, desktop_db, desktop_tls) = devices
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(('127.0.0.1', 0))
        discovery_port = udp.getsockname()[1]
    monkeypatch.setattr(network, 'DISCOVERY_PORT', discovery_port)
    monkeypatch.setattr(device_discovery, 'DISCOVERY_PORT', discovery_port)
    monkeypatch.setattr(runner_module, '_CONNECT_INTERVAL', 0.1)
    with socket.socket() as previous_endpoint, socket.socket() as current_endpoint:
        previous_endpoint.bind(('127.0.0.1', 0))
        current_endpoint.bind(('127.0.0.1', 0))
        previous_port, current_port = (endpoint.getsockname()[1] for endpoint in (previous_endpoint, current_endpoint))
    phone_pin, desktop_pin = phone_tls[2].hex(), desktop_tls[2].hex()
    history = {('note', 'previously-removed'): None}
    with phone_db.begin() as db:
        db.add(Note(id='kept-offline', owner=phone, title='Eintrag nach dem Netzwechsel'))
        save_peer(
            db,
            phone,
            desktop_tls[0],
            desktop_pin,
            history,
            expected=None,
            role='listen',
            host='192.168.254.254',
            port=current_port,
        )
    with desktop_db.begin() as db:
        before = save_peer(
            db,
            desktop,
            phone_tls[0],
            phone_pin,
            history,
            expected=None,
            role='connect',
            host='127.0.0.2',
            port=previous_port,
        )

    wrong = PreviewSession(owner='third-device', notes={})
    wrong_address = wrong.start_listener(
        host='127.0.0.1', port=0, peer_certificate=desktop_tls[0], peer_fingerprint=desktop_pin, timeout=6
    )
    spoofed = DiscoveryResponder(host='127.0.0.1', port=discovery_port)
    spoofed.update(((phone_tls[2], desktop_pin, wrong_address['port']),))
    stopped = runner_module.DeviceSyncRunner(
        desktop_db, lambda _: False, discovery_port=discovery_port, **desktop_db.stores
    )
    try:
        stopped.tick()
        wait_for(
            lambda: wrong.status()['state'] == 'failed' and stopped.result(desktop, phone_pin) is None,
            tick=stopped.tick,
        )
        with desktop_db() as db:
            assert read_peer(db, desktop, phone_pin) == before
            assert db.get(Note, 'kept-offline') is None
    finally:
        stopped.close()
        spoofed.close()
        wrong.stop()

    listener = runner_module.DeviceSyncRunner(
        phone_db, lambda _: False, discovery_port=discovery_port, **phone_db.stores
    )
    connector = runner_module.DeviceSyncRunner(
        desktop_db, lambda _: False, discovery_port=discovery_port, **desktop_db.stores
    )
    try:

        def tick():
            listener.tick()
            connector.tick()

        def synced():
            with desktop_db() as db:
                return db.get(Note, 'kept-offline') is not None

        wait_for(synced, tick=tick)
        with desktop_db() as db:
            after = read_peer(db, desktop, phone_pin)
        assert after['host'] == '127.0.0.1' and after['port'] == current_port
        assert after['certificate'] == before['certificate'] and after['baseline'] == history
        with phone_db() as db:
            assert read_peer(db, phone, desktop_pin)['host'] == '192.168.254.254'
    finally:
        connector.close()
        listener.close()


def test_bounded_chat_batches_eventually_sync_every_chat_and_deletion(devices, monkeypatch):
    ((a, a_sessions, a_identity), (b, b_sessions, b_identity)) = devices
    monkeypatch.setattr(device_records, '_CHAT_FRAME_BUDGET', 1800)
    monkeypatch.setattr(runner_module, '_CONNECT_INTERVAL', 0.06)
    monkeypatch.setattr(runner_module, '_RETRY_INTERVAL', 0.06)
    with a_sessions.begin() as db:
        for index in range(3):
            identifier = f'chat-{index}'
            db.add(Session(id=identifier, owner=a, model='fixture-model', endpoint_url='', name=identifier))
            db.add(ChatMessage(id=f'msg-{index}', session_id=identifier, role='user', content='x' * 1200))
        db.add(Session(id='private', owner=a, model='fixture-model', endpoint_url='', name='Incognito'))
        db.add(ChatMessage(id='private-message', session_id='private', role='user', content='private text'))

    left = PreviewSession(owner=a, synchronize=DeviceSync(a, a_sessions, **a_sessions.stores), identity=a_identity)
    right = PreviewSession(owner=b, synchronize=DeviceSync(b, b_sessions, **b_sessions.stores), identity=b_identity)
    try:
        address = left.start_listener(
            host='127.0.0.1', port=0, peer_certificate=b_identity[0], peer_fingerprint=b_identity[2].hex()
        )
        right.start_connect(**address, peer_certificate=a_identity[0], peer_fingerprint=a_identity[2].hex())
        wait_for(lambda: all(session.status()['state'] == 'complete' for session in (left, right)))
        assert right.status()['result']['added'] == 1
    finally:
        left.stop()
        right.stop()

    a_runner = runner_module.DeviceSyncRunner(a_sessions, lambda _: False, **a_sessions.stores)
    b_runner = runner_module.DeviceSyncRunner(b_sessions, lambda _: False, **b_sessions.stores)

    def tick():
        a_runner.tick()
        b_runner.tick()

    def chat_ids():
        with b_sessions() as db:
            return {item for (item,) in db.query(Session.id).filter_by(owner=b).all()}

    try:
        wait_for(lambda: chat_ids() == {'chat-0', 'chat-1', 'chat-2'}, tick=tick)
        with a_sessions.begin() as db:
            db.query(ChatMessage).filter_by(session_id='chat-2').delete()
            db.query(Session).filter_by(id='chat-2', owner=a).delete()
        wait_for(lambda: chat_ids() == {'chat-0', 'chat-1'}, tick=tick)
        with b_sessions() as db:
            assert db.get(ChatMessage, 'msg-2') is None and db.get(ChatMessage, 'private-message') is None
    finally:
        a_runner.close()
        b_runner.close()


def test_missing_common_history_and_delete_edit_preserve_each_version():
    key = ('note', 'note-a')
    base = {'kind': 'note', 'id': 'note-a', 'values': {'title': 'before'}}
    remote = {'kind': 'note', 'id': 'note-a', 'values': {'title': 'remote edit'}}
    before = {key: digest(base)}
    updated = {key: digest(remote)}
    missing_history = plan([], [remote], local_base={}, remote_base=updated)
    assert missing_history.conflicts == (key,) and missing_history.changes == ()
    delete_edit = plan([], [remote], local_base=before, remote_base=before)
    assert delete_edit.conflicts == (key,) and delete_edit.baseline == before
    excluded = plan([], [base], local_base=before, remote_base=before, blocked={key})
    assert excluded.changes == () and excluded.conflicts == () and excluded.baseline == before

    left, right = shared_bases(before, before, updated, None)
    retry = plan([base], [remote], local_base=left, remote_base=right)
    assert retry.changes == ((base, remote),)
    left, right = shared_bases(updated, before, None, updated)
    assert left == right == updated

    # A peer imported the original, then edited before the first peer could
    # save its local pending acknowledgement. Its unchanged record proves it.
    left, right = shared_bases({}, {}, None, before, local_current=before, remote_current=updated)
    retry = plan([base], [remote], local_base=left, remote_base=right)
    assert retry.changes == ((base, remote),)
    # Neither a missing record nor contradictory observations prove a base.
    assert shared_bases({}, {}, None, {key: None}, local_current={}) == ({}, {})
    assert shared_bases({}, {}, before, updated, local_current=updated, remote_current=before) == ({}, {})
