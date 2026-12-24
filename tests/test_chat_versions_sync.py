"""CA1: der Geräteabgleich nimmt Fassungen mit (Protokoll 29); ein älteres Gerät sieht die gezeigte Fassung."""

import json
from datetime import datetime, timedelta

import pytest

from test_assistant_credentials import request
from assistant_patch import patch_assistant
from test_device_attachment_sync import _exchange, devices  # noqa: F401
import myai.assistant as assistant
from myai import chat_versions
from myai.app import device_chat_records as records
from myai.app.device_sync_store import read_peer
from myai.base.database import ChatMessage, ChatMessageVersion, Session

SID = 'versions-chat'
START = datetime(2026, 12, 1, 9, 0, 0)


def _add(db, identifier, role, content, minute, metadata=None):
    db.add(
        ChatMessage(
            id=identifier,
            session_id=SID,
            role=role,
            content=content,
            meta_data=json.dumps(metadata) if metadata else None,
            timestamp=START + timedelta(minutes=minute),
        )
    )


def _edited_chat(device, monkeypatch):
    """A chat whose second question was edited: the old question and its answer are a stored version."""
    owner = device['owner']
    with device['sessions'].begin() as db:
        db.add(
            Session(
                id=SID,
                owner=owner,
                name='Fassungen',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        _add(db, 'q1', 'user', 'Frage eins', 0)
        _add(db, 'a1', 'assistant', 'Antwort eins', 1)
        _add(db, 'q2', 'user', 'Frage zwei', 2)
        _add(db, 'a2', 'assistant', 'Antwort zwei', 3, {'automation': {'id': 'plan', 'feedback': 'ok'}})
    patch_assistant(monkeypatch, 'SessionLocal', device['sessions'])
    started = chat_versions.start(owner, SID, 'q2')
    with device['sessions'].begin() as db:
        _add(db, 'q2b', 'user', 'Frage zwei, anders', 4)
        _add(db, 'a2b', 'assistant', 'Antwort zwei, anders', 5)
    assert chat_versions.undo(owner, started) is False


def _shown(device, monkeypatch):
    patch_assistant(monkeypatch, 'SessionLocal', device['sessions'])
    return assistant.session_history(SID, request(device['owner']))['messages']


def _texts(device, monkeypatch):
    return [message['content'] for message in _shown(device, monkeypatch)]


def _stored(device):
    with device['sessions']() as db:
        return sorted(
            [item['id'] for item in chat_versions.stored_messages(row.messages)]
            for row in db.query(ChatMessageVersion).filter_by(session_id=SID)
        )


def test_two_new_devices_carry_versions_and_the_shown_one_both_ways(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    assert _texts(desktop, monkeypatch) == ['Frage eins', 'Antwort eins', 'Frage zwei, anders', 'Antwort zwei, anders']
    assert _stored(desktop) == [['q2', 'a2']]
    edited = _shown(desktop, monkeypatch)[2]
    assert edited['versions']['current'] == 2 and edited['versions']['total'] == 2
    with desktop['sessions']() as db:
        # The automation tag stays on the device it belongs to.
        version = chat_versions.stored_messages(db.query(ChatMessageVersion).one().messages)
        assert version[1]['metadata'] is None

    # The desktop shows the earlier version; the phone follows and keeps its own automation tag.
    assistant.show_version(SID, edited['versions']['previous'], request('desktop'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _texts(phone, monkeypatch) == ['Frage eins', 'Antwort eins', 'Frage zwei', 'Antwort zwei']
    assert _stored(phone) == [['q2b', 'a2b']]
    with phone['sessions']() as db:
        assert json.loads(db.get(ChatMessage, 'a2').meta_data) == {'automation': {'id': 'plan', 'feedback': 'ok'}}
    back = _shown(phone, monkeypatch)[2]
    assert back['versions']['current'] == 1 and back['versions']['total'] == 2

    # A new answer on the phone reaches the desktop as a version of that answer.
    patch_assistant(monkeypatch, 'SessionLocal', phone['sessions'])
    started = chat_versions.start('phone', SID, 'a2')
    with phone['sessions'].begin() as db:
        _add(db, 'a2c', 'assistant', 'Antwort zwei, neu', 6)
    chat_versions.undo('phone', started)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _texts(desktop, monkeypatch)[2:] == ['Frage zwei', 'Antwort zwei, neu']
    assert _stored(desktop) == [['a2'], ['q2b', 'a2b']]
    again = _shown(desktop, monkeypatch)
    assert again[2]['versions']['total'] == 2 and again[3]['versions'] == {**again[3]['versions'], 'current': 2}

    # Deleting the chat takes its versions along.
    with desktop['sessions'].begin() as db:
        db.delete(db.get(Session, SID))
    _exchange(devices, {}, monkeypatch, paired=True)
    with phone['sessions']() as db:
        assert db.get(Session, SID) is None and db.query(ChatMessageVersion).count() == 0


def _record(with_versions=True):
    def message(identifier, role, content, minute, metadata=None):
        stamp = (START + timedelta(minutes=minute)).isoformat()
        return {'id': identifier, 'role': role, 'content': content, 'metadata': metadata or {}, 'timestamp': stamp}

    values = {
        'name': 'Fassungen',
        'model': 'synthetic',
        'folder': None,
        'mode': 'chat',
        'archived': False,
        'is_important': False,
        'created_at': START.isoformat(),
        'last_message_at': START.isoformat(),
        'total_input_tokens': 0,
        'total_output_tokens': 0,
        'messages': [message('q1', 'user', 'Frage', 0), message('a1b', 'assistant', 'Neu', 3)],
    }
    if with_versions:
        values['versions'] = [
            {'id': 'v1', 'parent': 'q1', 'position': 1, 'messages': [message('a1', 'assistant', 'Alt', 1)]}
        ]
    return {'id': SID, 'kind': 'chat', 'values': values}


@pytest.mark.parametrize(
    'change',
    [
        lambda v: v.update(versions=[]),
        lambda v: v['versions'][0].update(position=0),
        lambda v: v['versions'][0].update(messages=[]),
        lambda v: v['versions'][0].update(extra=1),
        lambda v: v['versions'][0]['messages'][0].update(id='q1'),
        lambda v: v['versions'][0]['messages'][0].update(role='system'),
        lambda v: v['versions'][0]['messages'][0].update(metadata={'unknown': 1}),
        lambda v: v['versions'].append(dict(v['versions'][0])),
        # Nacharbeit 5: a version follows a message of this chat, never one of its own, and has its own place.
        lambda v: v['versions'][0].update(parent='unbekannt'),
        lambda v: v['versions'][0].update(parent='a1'),
        lambda v: v['versions'].append(
            {**v['versions'][0], 'id': 'v2', 'messages': [{**v['versions'][0]['messages'][0], 'id': 'a1c'}]}
        ),
    ],
)
def test_versions_are_checked_like_the_shown_messages(change):
    record = _record()
    assert records.normalize(record)['values']['versions'][0]['id'] == 'v1'
    change(record['values'])
    with pytest.raises(ValueError):
        records.normalize(record)


def test_versions_follow_the_start_or_a_message_in_another_version():
    record = _record()
    first = record['values']['versions'][0]
    record['values']['versions'] += [
        {**first, 'id': 'v2', 'position': 2, 'messages': [{**first['messages'][0], 'id': 'a1c'}]},
        {**first, 'id': 'v3', 'parent': 'a1', 'messages': [{**first['messages'][0], 'id': 'q2', 'role': 'user'}]},
        {**first, 'id': 'v4', 'parent': None, 'messages': [{**first['messages'][0], 'id': 'q0', 'role': 'user'}]},
    ]
    kept = records.normalize(record)['values']['versions']
    assert sorted((item['parent'], item['position']) for item in kept if item['parent']) == [
        ('a1', 1),
        ('q1', 1),
        ('q1', 2),
    ]
    assert [item['id'] for item in kept if item['parent'] is None] == ['v4']


def test_a_message_kept_in_a_version_of_another_chat_is_not_taken_twice(devices, monkeypatch):  # noqa: F811
    """Nacharbeit 5: shown again there, the message would exist twice."""
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    with desktop['sessions'].begin() as db:
        db.add(
            Session(
                id='other-chat',
                owner=desktop['owner'],
                name='Anderer Chat',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        db.add(ChatMessage(id='other-q', session_id='other-chat', role='user', content='Frage', timestamp=START))
        db.add(
            ChatMessageVersion(
                id='other-version',
                session_id='other-chat',
                parent_id='other-q',
                position=1,
                messages=json.dumps(
                    [{'id': 'q2b', 'role': 'assistant', 'content': 'Belegt', 'metadata': None, 'timestamp': None}]
                ),
            )
        )
    incoming = records.normalize(_record())
    incoming['values']['messages'][1]['id'] = 'q2b'
    with desktop['sessions']() as db:
        assert not records.apply_change(db, desktop['owner'], None, incoming)
        db.rollback()
        incoming['values']['messages'][1]['id'] = 'a1b'
        incoming['values']['versions'][0]['messages'][0]['id'] = 'q2b'
        assert not records.apply_change(db, desktop['owner'], None, incoming)
        db.rollback()
        incoming['values']['versions'][0]['messages'][0]['id'] = 'a1'
        assert records.apply_change(db, desktop['owner'], None, incoming)
        db.rollback()
