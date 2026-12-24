"""N1 a: Ändern zwei Geräte fast gleichzeitig denselben Chat, löst sich das beim nächsten Abgleich von selbst.

Nichts geht verloren: jede Nachricht beider Geräte bleibt, gezeigt oder als Fassung ‹ 1/2 ›.
"""

import itertools
import json
import time
from datetime import timedelta

import pytest

from test_assistant_credentials import request
from assistant_patch import patch_assistant
from test_chat_versions_sync import SID, START, _add, _edited_chat, _shown, _stored, _texts
from test_device_attachment_sync import _exchange, devices  # noqa: F401
import myai.assistant as assistant
from myai import chat_versions
from myai.app import device_chat_records as records
from myai.app.device_chat_merge import join, settings
from myai.app.device_sync_merge import digest
from myai.base.database import ChatMessage, ChatMessageVersion, Session
from myai.trash import CHAT as TRASH_CHAT, chat_in_trash, mark as mark_trashed

PROPOSAL = {
    'id': 'proposal-a1',
    'source_message_id': 'q1',
    'text': 'Frage eins',
    'category': 'preference',
    'character': '',
    'status': 'pending',
}


def _ids(device):
    with device['sessions']() as db:
        shown = {identifier for (identifier,) in db.query(ChatMessage.id).filter_by(session_id=SID)}
        stored = [
            item['id'] for row in db.query(ChatMessageVersion) for item in chat_versions.stored_messages(row.messages)
        ]
    assert not shown & set(stored) and len(stored) == len(set(stored))
    return shown | set(stored)


def _settled(devices, monkeypatch):
    states = _exchange(devices, {}, monkeypatch, paired=True)
    return [state['result']['conflicts'] for state in states]


def test_paging_on_both_devices_at_once_settles_without_losing_anything(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    everything = _ids(phone)
    # Both devices page back to the first version before the next sync: each stores the shown one anew.
    for device in devices:
        previous = _shown(device, monkeypatch)[2]['versions']['previous']
        patch_assistant(monkeypatch, 'SessionLocal', device['sessions'])
        assistant.show_version(SID, previous, request(device['owner']))
    assert _settled(devices, monkeypatch) == [0, 0]
    assert (
        _texts(phone, monkeypatch)
        == _texts(desktop, monkeypatch)
        == [
            'Frage eins',
            'Antwort eins',
            'Frage zwei',
            'Antwort zwei',
        ]
    )
    assert _ids(phone) == _ids(desktop) == everything
    assert _stored(phone) == _stored(desktop) == [['q2b', 'a2b']]
    # And it stays settled: the chat syncs on as before.
    assert _settled(devices, monkeypatch) == [0, 0]
    with desktop['sessions'].begin() as db:
        _add(db, 'q3', 'user', 'Noch eine Frage', 9)
    assert _settled(devices, monkeypatch) == [0, 0]
    assert _texts(phone, monkeypatch)[-1] == 'Noch eine Frage'


def test_a_new_answer_here_and_paging_there_keep_both(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    # The phone writes a new answer to the edited question, the desktop pages back meanwhile.
    patch_assistant(monkeypatch, 'SessionLocal', phone['sessions'])
    started = chat_versions.start('phone', SID, 'a2b')
    with phone['sessions'].begin() as db:
        _add(db, 'a2c', 'assistant', 'Antwort zwei, ganz neu', 8)
    chat_versions.undo('phone', started)
    previous = _shown(desktop, monkeypatch)[2]['versions']['previous']
    patch_assistant(monkeypatch, 'SessionLocal', desktop['sessions'])
    assistant.show_version(SID, previous, request('desktop'))
    assert _settled(devices, monkeypatch) == [0, 0]
    assert _texts(phone, monkeypatch) == _texts(desktop, monkeypatch)
    assert _ids(phone) == _ids(desktop) == {'q1', 'a1', 'q2', 'a2', 'q2b', 'a2b', 'a2c'}
    assert _settled(devices, monkeypatch) == [0, 0]


def test_what_one_device_changed_stays_while_the_other_writes(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _propose(phone)
    _exchange(devices, {}, monkeypatch)
    # The desktop renames and marks the chat, says yes to the proposal and puts the chat in the trash; the
    # phone meanwhile writes on in it.
    with desktop['sessions'].begin() as db:
        chat = db.get(Session, SID)
        chat.name, chat.is_important = 'Umbenannt', True
        answer = db.get(ChatMessage, 'a1')
        answer.meta_data = json.dumps({'memory_proposals': [{**PROPOSAL, 'status': 'accepted'}]})
        mark_trashed(db, 'desktop', TRASH_CHAT, SID)
    with phone['sessions'].begin() as db:
        _add(db, 'q3', 'user', 'Noch eine Frage', 9)
        db.get(Session, SID).last_message_at = START + timedelta(minutes=9)
    assert _settled(devices, monkeypatch) == [0, 0]
    for device in devices:
        with device['sessions']() as db:
            chat = db.get(Session, SID)
            assert (chat.name, chat.is_important, chat_in_trash(db, SID)) == ('Umbenannt', True, True)
            assert json.loads(db.get(ChatMessage, 'a1').meta_data)['memory_proposals'][0]['status'] == 'accepted'
            assert db.get(ChatMessage, 'q3') is not None
    assert _settled(devices, monkeypatch) == [0, 0]


def _propose(device):
    with device['sessions'].begin() as db:
        db.get(ChatMessage, 'a1').meta_data = json.dumps({'memory_proposals': [PROPOSAL]})


def _two_copies(devices, monkeypatch, proposal=False):
    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    if proposal:
        _propose(phone)
    with phone['sessions']() as db:
        base = records.export_with_blocked(db, 'phone', limit=10)[0][0]
    return base


def _variants(base):
    """The agreed copy and five copies that each changed one part of it."""
    paged = records.normalize(base)
    shown, (version,) = paged['values']['messages'], paged['values']['versions']
    # Paged back: the version is shown, the shown part becomes a version with a new identity.
    paged['values']['messages'] = shown[:2] + version['messages']
    paged['values']['versions'] = [{**version, 'id': 'paged', 'messages': shown[2:]}]
    written = records.normalize(base)
    written['values']['messages'].append(
        {
            'id': 'q3',
            'role': 'user',
            'content': 'Noch eine Frage',
            'metadata': {},
            'timestamp': written['values']['messages'][-1]['timestamp'],
        }
    )
    written['values']['last_message_at'] = (START + timedelta(minutes=30)).isoformat()
    renamed = records.normalize(base)
    renamed['values'].update(name='Umbenannt', folder='projekt-1', is_important=True)
    trashed = records.normalize(base)
    trashed['values']['trashed'] = True
    decided = records.normalize(base)
    answer = next(m for m in decided['values']['messages'] if m['id'] == 'a1')
    answer['metadata']['memory_proposals'][0]['status'] = 'accepted'
    return [records.normalize(copy) for copy in (base, paged, written, renamed, trashed, decided)]


def _part(record, key):
    values = record['values']
    if key == 'decision':
        message = next(m for m in values['messages'] if m['id'] == 'a1')
        return message['metadata']['memory_proposals'][0]['status']
    if key == 'held':
        return {m['id'] for m in values['messages']} | {
            m['id'] for item in values.get('versions', ()) for m in item['messages']
        }
    return values.get(key, False)


@pytest.mark.parametrize('order', list(itertools.permutations(range(6), 2)))
def test_the_join_is_the_same_whichever_device_computes_it(devices, monkeypatch, order):  # noqa: F811
    base = _two_copies(devices, monkeypatch, proposal=True)
    copies = _variants(records.normalize(base))
    one, other = (copies[index] for index in order)
    agreed = digest(copies[0])
    # The agreed hash alone, nothing, the hash with the stored settings of that state.
    for known, stored in ((agreed, None), (None, None), (agreed, settings(copies[0]))):
        joined = join(one, other, known, stored)
        assert digest(joined) == digest(join(other, one, known, stored))
        assert _part(joined, 'held') == _part(one, 'held') | _part(other, 'held')
        # What one device changed and the other did not touch stays changed, …
        for key, value in (
            ('name', 'Umbenannt'),
            ('folder', 'projekt-1'),
            ('is_important', True),
            ('decision', 'accepted'),
        ):
            if known and value in (_part(one, key), _part(other, key)):
                assert _part(joined, key) == value, (key, order, known)
        # … and the trash counts when one device put the chat there, with or without the agreed state.
        assert _part(joined, 'trashed') == (4 in order)


def test_a_real_sized_chat_written_on_both_devices_keeps_every_message(devices, monkeypatch, capsys):  # noqa: F811
    from datetime import timedelta

    from test_device_chat_cards import SID as LONG, START, _chat

    phone, desktop = devices
    _chat(phone, messages=300, with_cards=40)
    _exchange(devices, {}, monkeypatch)
    # Both devices go on in the same chat before they meet again: 20 new messages each.
    for device in devices:
        with device['sessions'].begin() as db:
            for number in range(20):
                db.add(
                    ChatMessage(
                        id=f'{device["owner"]}-{number}',
                        session_id=LONG,
                        role='user' if number % 2 == 0 else 'assistant',
                        content=f'Weiter auf {device["owner"]}: {number}',
                        timestamp=START + timedelta(seconds=400 + number),
                    )
                )
    started = time.monotonic()
    assert _settled(devices, monkeypatch) == [0, 0]
    took = time.monotonic() - started
    assert _settled(devices, monkeypatch) == [0, 0]

    def held(device):
        with device['sessions']() as db:
            shown = {key for (key,) in db.query(ChatMessage.id).filter_by(session_id=LONG)}
            rows = db.query(ChatMessageVersion).filter_by(session_id=LONG)
            return shown | {m['id'] for row in rows for m in chat_versions.stored_messages(row.messages)}

    assert held(phone) == held(desktop) and len(held(phone)) == 340
    assert took < 10
    with capsys.disabled():
        print(f'\n340 Nachrichten auf zwei Geräten zusammengeführt: {took:.2f} s')


def test_a_real_sized_chat_renamed_here_and_written_there_keeps_both(devices, monkeypatch, capsys):  # noqa: F811
    from test_device_chat_cards import SID as LONG, START as BEGIN, _chat

    phone, desktop = devices
    _chat(phone, messages=300, with_cards=40)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        db.get(Session, LONG).name = 'Woche, umbenannt'
    with phone['sessions'].begin() as db:
        db.add(
            ChatMessage(id='neu', session_id=LONG, role='user', content='Und morgen?', timestamp=BEGIN + timedelta(1))
        )
        db.get(Session, LONG).last_message_at = BEGIN + timedelta(1)
    started = time.monotonic()
    assert _settled(devices, monkeypatch) == [0, 0]
    took = time.monotonic() - started
    for device in devices:
        with device['sessions']() as db:
            assert db.get(Session, LONG).name == 'Woche, umbenannt' and db.get(ChatMessage, 'neu') is not None
    assert took < 10
    with capsys.disabled():
        print(f'\n300 Nachrichten, hier umbenannt, dort geschrieben: {took:.2f} s')


@pytest.mark.parametrize('searched', [True, False])
def test_a_rename_with_writing_on_both_devices_keeps_the_name(devices, monkeypatch, searched):  # noqa: F811
    """The desktop renames the chat and writes in it, the phone writes too: the conversation changed on both, so the
    search finds no agreed state. The stored settings of the last agreed state keep the name all the same, also
    when the search gives up for the size of the chat (``searched`` False)."""
    from myai.app import device_chat_merge

    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    if not searched:
        monkeypatch.setattr(device_chat_merge, '_SEARCH_BYTES', 1)
    with desktop['sessions'].begin() as db:
        chat = db.get(Session, SID)
        chat.name, chat.is_important, chat.last_message_at = 'Umbenannt', True, START + timedelta(minutes=8)
        _add(db, 'q3', 'user', 'Frage vom Desktop', 8)
        db.get(ChatMessage, 'a1').content = 'Antwort eins, auf dem Desktop verbessert'
    with phone['sessions'].begin() as db:
        _add(db, 'q4', 'user', 'Frage vom Handy', 9)
        db.get(Session, SID).last_message_at = START + timedelta(minutes=9)
    assert _settled(devices, monkeypatch) == [0, 0]
    for device in devices:
        with device['sessions']() as db:
            chat = db.get(Session, SID)
            assert (chat.name, chat.is_important) == ('Umbenannt', True)
        assert {'q3', 'q4'} <= _ids(device)
    assert _settled(devices, monkeypatch) == [0, 0]


def test_a_chat_deleted_for_good_takes_its_agreed_settings_with_it(devices, monkeypatch):  # noqa: F811
    """The stored settings (with the chat's name) go with the chat at once, not only at the next sync: a paired
    device that never comes back leaves nothing behind."""
    from myai.app.device_sync_store import DeviceChatBase
    from myai.base.session_manager import delete_chat_rows

    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)

    def kept(device):
        with device['sessions']() as db:
            return db.query(DeviceChatBase).filter_by(chat_id=SID).count()

    assert kept(phone) and kept(desktop)
    with phone['sessions'].begin() as db:
        delete_chat_rows(db, SID)
    assert kept(phone) == 0
    _exchange(devices, {}, monkeypatch, paired=True)
    with desktop['sessions']() as db:
        assert db.get(Session, SID) is None
    assert kept(desktop) == 0


def test_settings_only_one_device_kept_are_not_used_so_both_join_alike(devices, monkeypatch):  # noqa: F811
    """The desktop lost its stored settings (an interrupted sync): both devices join by the rule without them in the
    very first pass, never each by another rule."""
    from myai.app.device_sync_store import DeviceChatBase

    phone, desktop = devices
    _edited_chat(phone, monkeypatch)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        db.query(DeviceChatBase).delete()
    with desktop['sessions'].begin() as db:
        chat = db.get(Session, SID)
        chat.name, chat.last_message_at = 'Umbenannt', START + timedelta(minutes=8)
        _add(db, 'q3', 'user', 'Frage vom Desktop', 8)
    with phone['sessions'].begin() as db:
        _add(db, 'q4', 'user', 'Frage vom Handy', 9)
        db.get(Session, SID).last_message_at = START + timedelta(minutes=9)
    assert _settled(devices, monkeypatch) == [0, 0]
    names = []
    for device in devices:
        with device['sessions']() as db:
            names.append(db.get(Session, SID).name)
    assert names[0] == names[1]
    assert _ids(phone) == _ids(desktop)
    assert _settled(devices, monkeypatch) == [0, 0]
