"""CA2b: gelöschte Chatnachrichten im Geräteabgleich (Protokoll 31) und gegenüber älteren Geräten."""

import json
from datetime import timedelta

import pytest

from test_chat_versions_sync import SID, START, _add, _edited_chat, _record, _stored, _texts
from test_device_attachment_sync import _exchange, _ref, devices  # noqa: F401
import myai.assistant as assistant
from assistant_patch import patch_assistant
from myai import chat_delete
from myai.app import device_chat_records as records
from myai.app.device_sync_merge import digest
from myai.app.device_sync_store import read_peer
from myai.base.database import ChatDeletedMessage, ChatMessage, ChatMessageVersion, Session


def _settled():
    """Wait for the tidying that runs beside a deletion or a device sync."""
    import threading

    for thread in threading.enumerate():
        if thread.name == 'myai-nachraeumen':
            thread.join(30)


def _delete(device, message_id, monkeypatch):
    patch_assistant(monkeypatch, 'SessionLocal', device['sessions'])
    try:
        return chat_delete.delete(device['owner'], SID, message_id, upload_handler=device['uploads'].handler)
    finally:
        _settled()


def _deleted(device):
    with device['sessions']() as db:
        return {key for (key,) in db.query(ChatDeletedMessage.message_id).filter_by(session_id=SID)}


def _everything(device):
    """Every text this device still stores for the chat."""
    with device['sessions']() as db:
        return ' '.join(row.content for row in db.query(ChatMessage).filter_by(session_id=SID)) + ' '.join(
            row.messages for row in db.query(ChatMessageVersion).filter_by(session_id=SID)
        )


def _plain_chat(device, turns=2):
    with device['sessions'].begin() as db:
        db.add(
            Session(
                id=SID,
                owner=device['owner'],
                name='Löschen',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        for turn in range(1, turns + 1):
            _add(db, f'q{turn}', 'user', f'Frage {turn}', 2 * turn)
            _add(db, f'a{turn}', 'assistant', f'Antwort {turn}', 2 * turn + 1)


def test_two_new_devices_delete_together_and_neither_takes_it_back(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    assert _stored(desktop) == [['q2', 'a2']] and _deleted(desktop) == set()

    # The edited question goes with its answer and with its earlier version.
    _delete(phone, 'q2b', monkeypatch)
    assert _deleted(phone) == {'q2', 'a2', 'q2b', 'a2b'}
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _texts(desktop, monkeypatch) == ['Frage eins', 'Antwort eins']
    assert _stored(desktop) == [] and _deleted(desktop) == {'q2', 'a2', 'q2b', 'a2b'}
    assert 'zwei' not in _everything(desktop)

    # A copy of the deleted question that turns up again on the desktop (an older backup, say) does
    # not come back to the phone, and the next sync takes it from the desktop again.
    with desktop['sessions'].begin() as db:
        db.query(ChatDeletedMessage).delete()
        _add(db, 'q2b', 'user', 'Frage zwei, anders', 4)
        _add(db, 'a2b', 'assistant', 'Antwort zwei, anders', 5)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _texts(phone, monkeypatch) == ['Frage eins', 'Antwort eins']
    assert _texts(desktop, monkeypatch) == ['Frage eins', 'Antwort eins']
    assert _deleted(desktop) == {'q2', 'a2', 'q2b', 'a2b'}
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _texts(phone, monkeypatch) == _texts(desktop, monkeypatch) == ['Frage eins', 'Antwort eins']


def test_deleted_on_one_device_and_written_on_the_other_it_goes_on_both(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _plain_chat(phone)
    _exchange(devices, {}, monkeypatch)
    _delete(phone, 'q1', monkeypatch)
    with desktop['sessions'].begin() as db:
        _add(db, 'q3', 'user', 'Frage 3', 9)
        _add(db, 'a3', 'assistant', 'Antwort 3', 10)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _texts(phone, monkeypatch) == _texts(desktop, monkeypatch)
    assert _texts(desktop, monkeypatch) == ['Frage 2', 'Antwort 2', 'Frage 3', 'Antwort 3']
    assert _deleted(desktop) == _deleted(phone) == {'q1', 'a1'}
    assert 'Frage 1' not in _everything(desktop)


def test_what_is_deleted_is_no_part_of_the_hash_and_is_checked():
    plain = records.normalize(_record())
    marked = _record()
    marked['values']['deleted'] = ['a0', 'q0']
    checked = records.normalize(marked)
    assert checked['values']['deleted'] == ['a0', 'q0'] and 'deleted' not in plain['values']
    assert digest(checked) == digest(plain)
    for wrong in ([], ['q0', 'a0'], ['a0', 'a0'], ['q1'], ['../x'], 'a0', [1]):
        marked['values']['deleted'] = wrong
        with pytest.raises(ValueError):
            records.normalize(marked)
    # A message in another version counts as held, too.
    versioned = _record()
    versioned['values']['deleted'] = ['a1']
    with pytest.raises(ValueError):
        records.normalize(versioned)


def _used_long_ago(device):
    """The uploads of this device as they look two days after they were last used."""
    path = device['root'] / 'uploads' / 'uploads.json'
    index = json.loads(path.read_text(encoding='utf-8'))
    for row in index.values():
        for field in ('uploaded_at', 'created_at', 'last_accessed'):
            row[field] = '2020-01-01T00:00:00'
    path.write_text(json.dumps(index), encoding='utf-8')


def test_files_only_the_deleted_messages_named_go_on_both_devices(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    only, shared = b'only the deleted question names this file', b'another chat names this file too'
    refs = [_ref('a' * 32 + '.txt', only), _ref('b' * 32 + '.txt', shared)]
    for ref, data in zip(refs, (only, shared)):
        assert phone['uploads'].import_file(phone['owner'], ref, data)
    receipts = [{'type': 'attachment', 'id': ref['attachment_id'], 'name': ref['name']} for ref in refs]
    _plain_chat(phone)
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'q2').meta_data = json.dumps({'attachment_refs': refs, 'context_receipt': receipts})
        db.add(
            Session(
                id='other-chat',
                owner='phone',
                name='Anderer Chat',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        db.add(
            ChatMessage(
                id='other-q',
                session_id='other-chat',
                role='user',
                content='Dieselbe Datei',
                timestamp=START,
                meta_data=json.dumps({'attachment_refs': refs[1:], 'context_receipt': receipts[1:]}),
            )
        )
    _exchange(devices, {}, monkeypatch)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert all(desktop['uploads'].available('desktop', ref) for ref in refs)
    assert _texts(desktop, monkeypatch) == ['Frage 1', 'Antwort 1', 'Frage 2', 'Antwort 2']

    # A file that was uploaded or used a moment ago may wait in an input field: it stays for now.
    _used_long_ago(desktop)
    _delete(phone, 'q2', monkeypatch)
    assert [phone['uploads'].available('phone', ref) for ref in refs] == [True, True]
    with phone['sessions'].begin() as db:
        db.query(ChatDeletedMessage).delete()
        _add(db, 'q2', 'user', 'Frage 2', 4, {'attachment_refs': refs, 'context_receipt': receipts})
        _add(db, 'a2', 'assistant', 'Antwort 2', 5)
    _used_long_ago(phone)
    _delete(phone, 'q2', monkeypatch)
    assert [phone['uploads'].available('phone', ref) for ref in refs] == [False, True]
    assert not list((phone['root'] / 'uploads').rglob('a' * 32 + '.txt'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _texts(desktop, monkeypatch) == ['Frage 1', 'Antwort 1']
    assert [desktop['uploads'].available('desktop', ref) for ref in refs] == [False, True]
    assert not list((desktop['root'] / 'uploads').rglob('a' * 32 + '.txt'))
    index = json.loads((desktop['root'] / 'uploads' / 'uploads.json').read_text(encoding='utf-8'))
    assert [row['id'] for row in index.values()] == ['b' * 32 + '.txt']


def _second_chat(device, identifier, *messages):
    with device['sessions'].begin() as db:
        db.add(
            Session(
                id=identifier,
                owner=device['owner'],
                name='Anderer Chat',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        for minute, (key, role, content) in enumerate(messages):
            db.add(
                ChatMessage(
                    id=key,
                    session_id=identifier,
                    role=role,
                    content=content,
                    timestamp=START + timedelta(minutes=minute),
                )
            )


def _fits_a_backup(device):
    """What the backup checks: nothing that counts as deleted is still a message, shown or kept as a version."""
    with device['sessions']() as db:
        gone = {key for (key,) in db.query(ChatDeletedMessage.message_id)}
        held = {key for (key,) in db.query(ChatMessage.id)}
        for row in db.query(ChatMessageVersion):
            held.update(item['id'] for item in chat_delete.stored_messages(row.messages))
    return gone.isdisjoint(held)


def _ids(device, identifier):
    with device['sessions']() as db:
        return [
            row.id for row in db.query(ChatMessage).filter_by(session_id=identifier).order_by(ChatMessage.timestamp)
        ]


def test_a_list_that_names_a_message_of_another_chat_deletes_and_blocks_nothing(devices, monkeypatch):  # noqa: F811
    """A faulty device says for one chat that a message of another chat is deleted."""
    phone, desktop = devices
    _plain_chat(phone)
    _second_chat(phone, 'other-chat', ('other-q', 'user', 'Andere Frage'), ('other-a', 'assistant', 'Andere Antwort'))
    _exchange(devices, {}, monkeypatch)
    assert _ids(desktop, 'other-chat') == ['other-q', 'other-a']
    _delete(phone, 'q2', monkeypatch)
    with phone['sessions'].begin() as db:
        # The fault: the list of this chat also names the question of the other chat.
        db.add(ChatDeletedMessage(session_id=SID, message_id='other-q'))
    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch, paired=True)
        assert [state['result']['conflicts'] for state in states] == [0, 0]
        # The desktop takes what belongs to the chat and leaves the other chat alone.
        assert _deleted(desktop) == {'q2', 'a2'} and _texts(desktop, monkeypatch) == ['Frage 1', 'Antwort 1']
        assert _ids(desktop, 'other-chat') == ['other-q', 'other-a']
        assert _fits_a_backup(desktop)
    # The other chat still syncs: an answer written on the desktop reaches the phone.
    with desktop['sessions'].begin() as db:
        db.add(
            ChatMessage(
                id='other-q2',
                session_id='other-chat',
                role='user',
                content='Noch eine',
                timestamp=START + timedelta(minutes=5),
            )
        )
        db.get(Session, 'other-chat').last_message_at = START + timedelta(minutes=5)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _ids(phone, 'other-chat') == ['other-q', 'other-a', 'other-q2']
    # The same directly, as the step after a sync does it.
    assert chat_delete.sweep('desktop', {SID: ['other-a', 'q1']}, sessions=desktop['sessions']) == 1
    assert _deleted(desktop) == {'q1', 'q2', 'a2'} and _ids(desktop, 'other-chat') == ['other-q', 'other-a', 'other-q2']
    assert _fits_a_backup(desktop)


def test_a_chat_that_arrives_with_a_message_another_chat_calls_deleted_is_taken(devices, monkeypatch):  # noqa: F811
    """The other order: the list is there first, the chat that holds the message comes later."""
    phone, desktop = devices
    _plain_chat(phone)
    _exchange(devices, {}, monkeypatch)
    with phone['sessions'].begin() as db:
        db.add(ChatDeletedMessage(session_id=SID, message_id='later-q'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _deleted(desktop) == _deleted(phone) == {'later-q'}
    # A chat with that very message is written on the desktop and reaches the phone.
    with desktop['sessions'].begin() as db:
        db.query(ChatDeletedMessage).delete()
    _second_chat(
        desktop, 'later-chat', ('later-q', 'user', 'Spätere Frage'), ('later-a', 'assistant', 'Spätere Antwort')
    )
    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch, paired=True)
        assert [state['result']['conflicts'] for state in states] == [0, 0]
        assert _ids(phone, 'later-chat') == ['later-q', 'later-a']
        # The list gave way on both devices; neither a backup nor the sync of the new chat is blocked.
        assert _deleted(phone) == _deleted(desktop) == set()
        assert _fits_a_backup(phone) and _fits_a_backup(desktop)
    # The message cannot come back into the first chat: it lives in the other one.
    with phone['sessions']() as db:
        existing = records._snapshot(db, 'phone', SID, {'sessions', 'chat_messages', 'chat_deleted_messages'})[3]
        incoming = json.loads(json.dumps(existing))
        incoming['values']['messages'].append(
            {
                'id': 'later-q',
                'role': 'user',
                'content': 'Spätere Frage',
                'metadata': {},
                'timestamp': (START + timedelta(minutes=9)).isoformat(),
            }
        )
        assert not records.apply_change(db, 'phone', existing, incoming)
        db.rollback()


def _chat_name(device):
    with device['sessions']() as db:
        return db.get(Session, SID).name


def test_the_new_name_of_a_chat_reaches_the_other_device_and_settles(devices, monkeypatch):  # noqa: F811
    """The chat was called after its first question; that question is deleted on the phone."""
    phone, desktop = devices
    _plain_chat(phone)
    with phone['sessions'].begin() as db:
        db.get(Session, SID).name = 'Frage 1'
    _exchange(devices, {}, monkeypatch)
    assert _chat_name(desktop) == 'Frage 1'
    _delete(phone, 'q1', monkeypatch)
    assert _chat_name(phone) == 'Frage 2'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _chat_name(desktop) == 'Frage 2' and _texts(desktop, monkeypatch) == ['Frage 2', 'Antwort 2']
    # Nothing goes back and forth afterwards.
    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch, paired=True)
        assert [(state['result']['conflicts'], state['result']['updated']) for state in states] == [(0, 0), (0, 0)]
    assert _chat_name(phone) == _chat_name(desktop) == 'Frage 2'


def test_both_changed_the_chat_and_both_lose_the_name_of_the_deleted_question(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _plain_chat(phone)
    with phone['sessions'].begin() as db:
        db.get(Session, SID).name = 'Frage 1'
    _exchange(devices, {}, monkeypatch)
    _delete(phone, 'q1', monkeypatch)
    with desktop['sessions'].begin() as db:
        _add(db, 'q3', 'user', 'Frage 3', 9)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _chat_name(phone) == _chat_name(desktop) == 'Frage 2'
    assert 'Frage 1' not in _everything(desktop)
    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch, paired=True)
        assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _chat_name(phone) == _chat_name(desktop) == 'Frage 2'
