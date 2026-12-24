"""Synthetic linked-document sync and deletion safety regressions."""

import copy
import json
from datetime import datetime

import pytest

from test_device_memory_sync import devices, _pair
from myai.base.database import ChatMessage, Document, DocumentVersion, Session
from myai.app.device_records import capture, stage_changes


STAMP = datetime(2026, 1, 2, 3, 4, 5)


def _chat(db, ident, owner, *, name=None, metadata=None):
    db.add(
        Session(
            id=ident,
            owner=owner,
            name=name or ident,
            model='synthetic',
            endpoint_url='',
            headers={},
            mode='chat',
            created_at=STAMP,
            last_message_at=STAMP,
        )
    )
    db.flush()
    db.add(
        ChatMessage(
            id=ident + '-message',
            session_id=ident,
            role='assistant',
            content='Synthetischer Verlauf',
            timestamp=STAMP,
            meta_data=json.dumps(metadata) if metadata else None,
        )
    )


def _document(db, ident, owner, session_id):
    db.add(
        Document(
            id=ident,
            owner=owner,
            session_id=session_id,
            title='Synthetisches Dokument',
            language='markdown',
            current_content='Erste Fassung',
            version_count=1,
            created_at=STAMP,
            updated_at=STAMP,
        )
    )
    db.flush()
    db.add(
        DocumentVersion(
            id=ident + '-v1',
            document_id=ident,
            version_number=1,
            content='Erste Fassung',
            source='user',
            created_at=STAMP,
        )
    )


def _packet(db, owner):
    return capture(db, owner, {}, skills_manager=db.bind.skills, memory_entries=[])


def _record(packet, kind, ident):
    return next(r for r in packet['records'] if r['kind'] == kind and r['id'] == ident)


def _close(pair):
    for session in pair:
        session.stop()


def test_linked_document_receipts_and_reverse_edit_over_pinned_tls(devices, monkeypatch):
    (phone, phone_db, _, _), (desktop, desktop_db, _, _) = devices
    receipt = {'type': 'document', 'id': 'doc', 'name': 'Synthetisches Dokument', 'truncated': False}
    events = [
        {
            'tool': 'manage_documents',
            'command': json.dumps({'action': 'read', 'document_id': 'doc'}),
            'output': 'Erste Fassung',
            'exit_code': 0,
            'status': 'completed',
        },
        {
            'tool': 'manage_documents',
            'command': json.dumps({'action': 'read', 'document_id': 'missing'}),
            'output': 'Nicht gefunden',
            'exit_code': 1,
            'status': 'failed',
        },
    ]
    metadata = {'context_receipt': [receipt], 'tool_events': events, 'round_texts': ['', 'Fertig']}
    with phone_db.begin() as db:
        _chat(db, 'chat', phone, metadata=metadata)
        _document(db, 'doc', phone, 'chat')
    versions = {}
    pair = _pair(devices, versions=versions, monkeypatch=monkeypatch)
    try:
        assert versions == {'phone': 50, 'desktop': 50}
        with desktop_db() as db:
            doc = db.get(Document, 'doc')
            assert (doc.owner, doc.session_id, doc.current_content) == (desktop, 'chat', 'Erste Fassung')
            assert db.get(DocumentVersion, 'doc-v1').document_id == 'doc'
            assert json.loads(db.get(ChatMessage, 'chat-message').meta_data) == metadata
    finally:
        _close(pair)

    with desktop_db.begin() as db:
        doc = db.get(Document, 'doc')
        doc.current_content = 'Zweite Fassung am Computer'
        doc.version_count = 2
        db.add(
            DocumentVersion(
                id='doc-v2',
                document_id='doc',
                version_number=2,
                content=doc.current_content,
                source='user',
                created_at=STAMP,
            )
        )
    pair = _pair(devices)
    try:
        with phone_db() as db:
            doc = db.get(Document, 'doc')
            assert (doc.owner, doc.session_id, doc.current_content) == (phone, 'chat', 'Zweite Fassung am Computer')
            assert db.get(DocumentVersion, 'doc-v1').content == 'Erste Fassung'
            assert db.get(DocumentVersion, 'doc-v2').content == 'Zweite Fassung am Computer'
    finally:
        _close(pair)


def test_blocks_foreign_private_and_missing_chats(devices):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        _chat(db, 'ordinary', owner)
        _chat(db, 'foreign', 'other')
        _chat(db, 'private', owner, name='Incognito')
        for doc, chat in [('good', 'ordinary'), ('foreign-doc', 'foreign'), ('private-doc', 'private')]:
            _document(db, doc, owner, chat)
    with sessions() as db:
        current = _packet(db, owner)
        assert _record(current, 'document', 'good')['values']['session_id'] == 'ordinary'
        for ident in ('foreign-doc', 'private-doc'):
            assert ['document', ident] in current['blocked']
            assert not any(r['kind'] == 'document' and r['id'] == ident for r in current['records'])
        missing = copy.deepcopy(_record(current, 'document', 'good'))
    missing['id'] = 'missing-doc'
    missing['values']['session_id'] = 'absent'
    with sessions.begin() as db:
        assert stage_changes(db, owner, [(None, missing)])[1] == {('document', 'missing-doc')}


@pytest.mark.parametrize('status,exit_code', [('started', None), ('pending', None), ('executing', None)])
def test_active_document_tool_events_never_transfer(devices, status, exit_code):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        _chat(
            db,
            'active',
            owner,
            metadata={
                'tool_events': [
                    {
                        'tool': 'manage_documents',
                        'command': '{"action":"read","document_id":"doc"}',
                        'output': '',
                        'exit_code': exit_code,
                        'status': status,
                    }
                ]
            },
        )
    with sessions() as db:
        packet = _packet(db, owner)
        assert ['chat', 'active'] in packet['blocked']
        assert not any(r['id'] == 'active' for r in packet['records'])


def _delete_changes(db, owner):
    packet = _packet(db, owner)
    chat = _record(packet, 'chat', 'chat')
    doc = _record(packet, 'document', 'doc')
    detached = copy.deepcopy(doc)
    detached['values'].pop('session_id')
    return [(chat, None), (doc, detached)]


def test_chat_delete_with_detach_keeps_document_versions(devices):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        _chat(db, 'chat', owner)
        _document(db, 'doc', owner, 'chat')
    with sessions.begin() as db:
        changes = _delete_changes(db, owner)
        totals, rejected = stage_changes(db, owner, changes)
        assert rejected == set()
        assert totals['removed'] == 1
    with sessions() as db:
        assert db.get(Session, 'chat') is None
        assert db.get(Document, 'doc').session_id is None
        assert db.get(DocumentVersion, 'doc-v1').content == 'Erste Fassung'


@pytest.mark.parametrize('obstacle', ['edited', 'new-child'])
def test_chat_delete_rejects_unsafe_detach_and_rolls_back_partial_changes(devices, obstacle):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        _chat(db, 'chat', owner)
        _document(db, 'doc', owner, 'chat')
    with sessions.begin() as db:
        changes = _delete_changes(db, owner)
        if obstacle == 'edited':
            db.get(Document, 'doc').current_content = 'Lokale Änderung'
        else:
            _document(db, 'new-doc', owner, 'chat')
        db.flush()
        _, rejected = stage_changes(db, owner, changes)
        assert ('chat', 'chat') in rejected
    with sessions() as db:
        assert db.get(Session, 'chat') is not None
        assert db.get(Document, 'doc').session_id == 'chat'
        assert db.get(DocumentVersion, 'doc-v1').content == 'Erste Fassung'
        if obstacle == 'edited':
            assert db.get(Document, 'doc').current_content == 'Lokale Änderung'
        else:
            assert db.get(Document, 'new-doc').session_id == 'chat'
            assert db.get(DocumentVersion, 'new-doc-v1').content == 'Erste Fassung'


@pytest.mark.parametrize('collision', ['foreign-chat', 'private-chat', 'foreign-document', 'foreign-version'])
def test_incoming_link_never_overwrites_foreign_or_private_rows(devices, collision):
    (phone, phone_db, _, _), (desktop, desktop_db, _, _) = devices
    with phone_db.begin() as db:
        _chat(db, 'chat', phone)
        _document(db, 'doc', phone, 'chat')
    with desktop_db.begin() as db:
        if collision == 'foreign-chat':
            _chat(db, 'chat', 'other')
        elif collision == 'private-chat':
            _chat(db, 'chat', desktop, name='Incognito')
        elif collision == 'foreign-document':
            _document(db, 'doc', 'other', None)
        else:
            _document(db, 'local-doc', 'other', None)
            db.get(DocumentVersion, 'local-doc-v1').id = 'doc-v1'
    pair = _pair(devices)
    try:
        with desktop_db() as db:
            doc = db.get(Document, 'doc')
            if collision == 'foreign-document':
                assert (doc.owner, doc.session_id, doc.current_content) == ('other', None, 'Erste Fassung')
            else:
                assert doc is None
            if collision in ('foreign-chat', 'private-chat'):
                chat = db.get(Session, 'chat')
                assert (chat.owner, chat.name) == (
                    ('other', 'chat') if collision == 'foreign-chat' else (desktop, 'Incognito')
                )
            if collision == 'foreign-version':
                assert db.get(DocumentVersion, 'doc-v1').document_id == 'local-doc'
    finally:
        _close(pair)


def test_document_binds_to_chat_after_concurrent_renames_merge(devices):
    (phone, phone_db, _, _), (desktop, desktop_db, _, _) = devices
    with phone_db.begin() as db:
        _chat(db, 'chat', phone, name='Phone')
        _document(db, 'doc', phone, 'chat')
    with desktop_db.begin() as db:
        _chat(db, 'chat', desktop, name='Desktop')
    pair = _pair(devices)
    try:
        with desktop_db() as db:
            assert db.get(Document, 'doc').session_id == 'chat'
            name = db.get(Session, 'chat').name
        with phone_db() as db:
            assert db.get(Document, 'doc').session_id == 'chat'
            assert db.get(Session, 'chat').name == name
        assert pair[1].status()['result']['conflicts'] == 0
    finally:
        _close(pair)


def test_rejected_chat_proposal_update_also_waits_to_attach_new_document(devices):
    (phone, phone_db, _, _), (desktop, desktop_db, _, _) = devices
    with phone_db.begin() as db:
        _chat(db, 'chat', phone)
    _close(_pair(devices))

    def add_proposal(db, chat_id):
        text = 'Ich bevorzuge leise Morgen.'
        source = chat_id + '-question'
        db.add(ChatMessage(id=source, session_id=chat_id, role='user', content=text, timestamp=STAMP))
        message = db.get(ChatMessage, chat_id + '-message')
        message.meta_data = json.dumps(
            {
                'memory_proposals': [
                    {
                        'id': 'duplicate-proposal',
                        'source_message_id': source,
                        'text': text,
                        'category': 'preference',
                        'character': '',
                        'status': 'pending',
                    }
                ]
            }
        )

    with phone_db.begin() as db:
        add_proposal(db, 'chat')
        _document(db, 'doc', phone, 'chat')
    with desktop_db.begin() as db:
        _chat(db, 'colliding-chat', 'other-owner')
        add_proposal(db, 'colliding-chat')
    pair = _pair(devices)
    try:
        with desktop_db() as db:
            assert db.get(Session, 'chat').owner == desktop
            assert db.get(ChatMessage, 'chat-message').meta_data is None
            assert db.get(Document, 'doc') is None
        assert pair[1].status()['result']['conflicts'] == 2
    finally:
        _close(pair)


def test_conflicting_chat_deletion_keeps_existing_document_link(devices):
    (phone, phone_db, _, _), (desktop, desktop_db, _, _) = devices
    with phone_db.begin() as db:
        _chat(db, 'chat', phone)
        _document(db, 'doc', phone, 'chat')
    _close(_pair(devices))
    with desktop_db.begin() as db:
        db.get(ChatMessage, 'chat-message').content = 'Neue lokale Fassung des Chats'
    with phone_db.begin() as db:
        db.get(Document, 'doc').session_id = None
        db.flush()
        db.delete(db.get(ChatMessage, 'chat-message'))
        db.delete(db.get(Session, 'chat'))
    pair = _pair(devices)
    try:
        with desktop_db() as db:
            assert db.get(Document, 'doc').session_id == 'chat'
            assert db.get(DocumentVersion, 'doc-v1').content == 'Erste Fassung'
            assert db.get(ChatMessage, 'chat-message').content == 'Neue lokale Fassung des Chats'
    finally:
        _close(pair)


@pytest.mark.parametrize('source', ['private', 'foreign', 'mail'])
def test_local_document_sources_do_not_travel_inside_regular_chat_receipts(devices, source):
    (owner, sessions, _, _), _ = devices
    with sessions.begin() as db:
        if source == 'private':
            _chat(db, 'private', owner, name='\t Incognito ')
        _document(db, 'doc', 'other' if source == 'foreign' else owner, 'private' if source == 'private' else None)
        if source == 'mail':
            db.get(Document, 'doc').source_email_uid = 'synthetic-mail-ref'
        _chat(
            db,
            'read-from-doc',
            owner,
            metadata={
                'tool_events': [
                    {
                        'tool': 'manage_documents',
                        'command': '{"action":"read","document_id":"doc"}',
                        'output': 'Synthetischer lokaler Text',
                        'exit_code': 0,
                        'status': 'completed',
                    }
                ]
            },
        )
        _chat(
            db,
            'attach-context',
            owner,
            metadata={
                'context_receipt': [
                    {
                        'type': 'document',
                        'id': 'doc',
                        'name': 'Synthetisches lokales Dokument',
                        'truncated': False,
                    }
                ]
            },
        )
    with sessions() as db:
        captured = _packet(db, owner)
        assert ['chat', 'read-from-doc'] in captured['blocked']
        assert ['chat', 'attach-context'] in captured['blocked']
        assert not captured['records']
