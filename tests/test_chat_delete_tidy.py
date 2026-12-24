"""CA2b Nachräumen: eine Datei, die nur wegen der Tagesfrist liegen blieb, geht später doch."""

import io
import json

import pytest
from starlette.datastructures import UploadFile

from test_chat_delete_sync import _delete, _plain_chat, _settled, _used_long_ago
from test_chat_versions_sync import SID, START, _add
from test_device_attachment_sync import _exchange, _ref, devices  # noqa: F401
import myai.assistant as assistant
from assistant_patch import patch_assistant
from myai import chat_delete
from myai.base.database import ChatMessage, Session

FILE_ID = 'a' * 32 + '.txt'
DATA = b'only the deleted question names this file'


def _index(device):
    path = device['root'] / 'uploads' / 'uploads.json'
    return json.loads(path.read_text(encoding='utf-8'))


def _row(device, identifier=FILE_ID):
    return next((row for row in _index(device).values() if row['id'] == identifier), None)


def _on_disk(device, identifier=FILE_ID):
    return bool(list((device['root'] / 'uploads').rglob(identifier)))


def _question_with_a_file(device, *, used_long_ago=False):
    """A chat whose second question names a file nothing else names."""
    ref = _ref(FILE_ID, DATA)
    assert device['uploads'].import_file(device['owner'], ref, DATA)
    _plain_chat(device)
    with device['sessions'].begin() as db:
        db.get(ChatMessage, 'q2').meta_data = json.dumps({'attachment_refs': [ref]})
    if used_long_ago:
        _used_long_ago(device)
    return ref


def _noted(device, monkeypatch):
    """The question is deleted while its file was used a moment ago: the file stays and is noted."""
    ref = _question_with_a_file(device)
    before = _row(device)
    _delete(device, 'q2', monkeypatch)
    assert _on_disk(device) and device['uploads'].available(device['owner'], ref)
    # The note is a time in the file's own row: no name, no text, nothing else.
    row = _row(device)
    assert {name: value for name, value in row.items() if name != 'released_at'} == before
    assert row['released_at'][:4].isdigit()
    return ref


def _upload_again(device):
    """The same file through the upload path, as the input field sends it."""
    return device['uploads'].handler.save_upload(
        UploadFile(io.BytesIO(DATA), filename='synthetic.txt'), '192.0.2.10', owner=device['owner']
    )


def test_a_file_that_was_just_used_is_noted_and_stays_until_its_day_is_over(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    _noted(phone, monkeypatch)
    assert phone['uploads'].handler.released() == []
    assert chat_delete.tidy(phone['uploads'].handler) == 0
    assert _on_disk(phone) and 'released_at' in _row(phone)


@pytest.mark.parametrize('occasion', ['start', 'the next deletion', 'a device sync'])
def test_after_its_day_the_noted_file_goes_with_its_note(devices, monkeypatch, occasion):  # noqa: F811
    phone = devices[0]
    _noted(phone, monkeypatch)
    _used_long_ago(phone)
    assert phone['uploads'].handler.released('phone') == [('phone', FILE_ID)]
    if occasion == 'start':
        # As the start of MyAI calls it: for every account, beside the start.
        monkeypatch.setattr(chat_delete, '_db', lambda: phone['sessions'])
        assert chat_delete.tidy_later(phone['uploads'].handler) is True
    elif occasion == 'the next deletion':
        _delete(phone, 'q1', monkeypatch)
    else:
        _exchange(devices, {}, monkeypatch)
    _settled()
    assert not _on_disk(phone) and _row(phone) is None
    assert _index(phone) == {}
    assert phone['uploads'].handler.released() == []


def test_a_noted_file_that_something_names_again_stays_and_loses_its_note(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    ref = _noted(phone, monkeypatch)
    with phone['sessions'].begin() as db:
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
                meta_data=json.dumps({'attachment_refs': [ref]}),
            )
        )
    _used_long_ago(phone)
    assert chat_delete.tidy(phone['uploads'].handler, 'phone', sessions=phone['sessions']) == 0
    assert _on_disk(phone) and 'released_at' not in _row(phone)
    # Nothing waits any more; the file is the other question's now.
    assert phone['uploads'].handler.released() == []
    assert chat_delete.tidy(phone['uploads'].handler, 'phone', sessions=phone['sessions']) == 0
    assert phone['uploads'].available('phone', ref)


@pytest.mark.parametrize('again', ['uploaded', 'used', 'sent by the other device'])
def test_a_noted_file_that_is_uploaded_or_used_again_stays(devices, monkeypatch, again):  # noqa: F811
    phone = devices[0]
    ref = _noted(phone, monkeypatch)
    _used_long_ago(phone)
    if again == 'uploaded':
        answer = _upload_again(phone)
        assert answer['id'] == FILE_ID and answer['is_duplicate'] is True
    elif again == 'used':
        assert phone['uploads'].reserve('phone', ref)
    else:
        assert phone['uploads'].import_file('phone', ref, DATA)
    assert 'released_at' not in _row(phone)
    # It may wait in the input field for longer than a day: without a note nothing removes it.
    _used_long_ago(phone)
    assert phone['uploads'].handler.released() == []
    assert chat_delete.tidy(phone['uploads'].handler, 'phone', sessions=phone['sessions']) == 0
    assert _on_disk(phone) and phone['uploads'].available('phone', ref)


def test_the_same_file_uploaded_again_survives_the_deletion_of_its_old_question(devices, monkeypatch):  # noqa: F811
    """The file was used long ago. Uploaded again for a new question, it answers to the same identifier."""
    phone = devices[0]
    ref = _question_with_a_file(phone, used_long_ago=True)
    answer = _upload_again(phone)
    assert answer['id'] == FILE_ID and answer['is_duplicate'] is True
    _delete(phone, 'q2', monkeypatch)
    assert _on_disk(phone) and phone['uploads'].available('phone', ref)
    assert (phone['root'] / 'uploads').rglob(FILE_ID).__next__().read_bytes() == DATA
    # The new question is sent with it and saved; a day later the file is still there.
    assert phone['uploads'].reserve('phone', ref)
    with phone['sessions'].begin() as db:
        _add(db, 'q3', 'user', 'Neue Frage mit derselben Datei', 8, {'attachment_refs': [ref]})
    _used_long_ago(phone)
    assert chat_delete.tidy(phone['uploads'].handler, 'phone', sessions=phone['sessions']) == 0
    assert _on_disk(phone) and 'released_at' not in _row(phone)


def test_without_the_second_upload_the_file_of_the_old_question_goes(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    _question_with_a_file(phone, used_long_ago=True)
    _delete(phone, 'q2', monkeypatch)
    assert not _on_disk(phone) and _row(phone) is None


def _file_of_another_account(device):
    """Another account on the same device has a noted file whose day is over."""
    other_id, data = 'b' * 32 + '.txt', b'the file of another account'
    assert device['uploads'].import_file('other', _ref(other_id, data), data)
    path = device['root'] / 'uploads' / 'uploads.json'
    index = json.loads(path.read_text(encoding='utf-8'))
    for row in index.values():
        if row['id'] == other_id:
            row['released_at'] = '2020-01-01T00:00:00'
    path.write_text(json.dumps(index), encoding='utf-8')
    return other_id


def test_tidying_one_account_leaves_the_files_of_another_alone(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    _noted(phone, monkeypatch)
    other_id = _file_of_another_account(phone)
    _used_long_ago(phone)
    handler = phone['uploads'].handler
    assert handler.released('phone') == [('phone', FILE_ID)]
    assert handler.released('other') == [('other', other_id)]
    # Nobody removes a file under another account's name.
    assert handler.remove_unreferenced(other_id, owner='phone', referenced=lambda names: False) is False
    assert chat_delete.tidy(handler, 'phone', sessions=phone['sessions']) == 1
    assert not _on_disk(phone) and _on_disk(phone, other_id)
    assert 'released_at' in _row(phone, other_id)
    # The start looks at every account, each under its own name.
    assert chat_delete.tidy(handler, sessions=phone['sessions']) == 1
    assert not _on_disk(phone, other_id) and _index(phone) == {}


def test_more_notes_than_an_account_may_hold_note_nothing_and_the_file_stays(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    other_id = _file_of_another_account(phone)
    monkeypatch.setattr(type(phone['uploads'].handler), 'MAX_RELEASED', 0)
    _question_with_a_file(phone)
    _delete(phone, 'q2', monkeypatch)
    assert _on_disk(phone) and 'released_at' not in _row(phone)
    assert 'released_at' in _row(phone, other_id)


def test_a_failure_while_tidying_disturbs_neither_the_deletion_nor_the_caller(devices, monkeypatch):  # noqa: F811
    from myai.app.backup_gate import gate

    phone = devices[0]
    handler = phone['uploads'].handler
    _noted(phone, monkeypatch)
    _used_long_ago(phone)

    def broken(*args):
        raise OSError('synthetic failure')

    def tidy():
        return chat_delete.tidy(handler, 'phone', sessions=phone['sessions'])

    with monkeypatch.context() as patch:
        patch.setattr(handler, 'released', broken)
        assert tidy() == 0
        assert _delete(phone, 'q1', monkeypatch)['deleted'] == ['a1', 'q1']
    # Not while a backup is made or restored: the files must not change under it.
    with monkeypatch.context() as patch:
        patch.setattr(gate, '_exclusive', True)
        assert tidy() == 0
        assert _on_disk(phone) and 'released_at' in _row(phone)
    # A check that cannot be made keeps the file and its note for the next time.
    with monkeypatch.context() as patch:
        patch.setattr(chat_delete, '_referenced', broken)
        assert tidy() == 0
        assert _on_disk(phone) and 'released_at' in _row(phone)
    assert tidy() == 1
    assert not _on_disk(phone)


def test_deleting_does_not_wait_for_the_tidying_and_one_pass_runs_at_a_time(devices, monkeypatch):  # noqa: F811
    import threading

    phone = devices[0]
    handler = phone['uploads'].handler
    _plain_chat(phone)
    started, release, calls = threading.Event(), threading.Event(), []

    def slow(upload_handler, owner=None, *, sessions=None):
        calls.append(owner)
        started.set()
        assert release.wait(30)
        return 0

    monkeypatch.setattr(chat_delete, 'tidy', slow)
    patch_assistant(monkeypatch, 'SessionLocal', phone['sessions'])
    try:
        assert chat_delete.delete('phone', SID, 'q2', upload_handler=handler)['deleted'] == ['a2', 'q2']
        # „Löschen“ has answered while the pass beside it is still at work.
        assert started.wait(30) and calls == ['phone']
        # What comes during a pass starts no second one, a deletion included ...
        assert chat_delete.tidy_later(handler, 'phone') is False
        assert chat_delete.delete('phone', SID, 'q1', upload_handler=handler)['deleted'] == ['a1', 'q1']
        assert chat_delete.tidy_later(handler, 'phone') is False
        assert calls == ['phone']
    finally:
        release.set()
    _settled()
    # ... and all of it is made up for with one pass.
    assert calls == ['phone', 'phone']
    started.clear()
    release.clear()
    try:
        assert chat_delete.tidy_later(handler, 'phone') is True and started.wait(30)
        # Two accounts asked meanwhile: one pass for every account.
        assert chat_delete.tidy_later(handler, 'phone') is False
        assert chat_delete.tidy_later(handler, 'other') is False
    finally:
        release.set()
    _settled()
    assert calls == ['phone', 'phone', 'phone', None]
    # Without an upload folder there is nothing to start.
    assert chat_delete.tidy_later(None) is False


def _two_files(device):
    """The second question names two files nothing else names; both were used long ago."""
    second_id, second = 'c' * 32 + '.txt', b'the second file of the deleted question'
    first = _question_with_a_file(device)
    assert device['uploads'].import_file(device['owner'], _ref(second_id, second), second)
    refs = [first, _ref(second_id, second)]
    with device['sessions'].begin() as db:
        db.get(ChatMessage, 'q2').meta_data = json.dumps({'attachment_refs': refs})
    _used_long_ago(device)
    return refs


def _free(lock):
    """Whether another thread could take this lock right now."""
    import threading

    taken = []

    def attempt():
        if lock.acquire(blocking=False):
            lock.release()
            taken.append(True)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join()
    return bool(taken)


def test_one_look_serves_every_file_and_does_not_hold_up_uploads(devices, monkeypatch):  # noqa: F811
    from myai import backup_archive

    phone = devices[0]
    handler = phone['uploads'].handler
    refs = _two_files(phone)
    looks, collected = [], []
    look, collect = chat_delete._referenced, backup_archive._select_records

    def watched(owner, identifiers, sessions, data_dir):
        looks.append(sorted(identifiers))
        # Uploading and sending are not held up while the database is read.
        assert _free(handler._index_lock) and _free(chat_delete._lock())
        return look(owner, identifiers, sessions, data_dir)

    def counted(db, owner, **options):
        collected.append(owner)
        # The look keeps chats in the Papierkorb in view: they still name their files.
        assert options == {'with_trash': True}
        return collect(db, owner, **options)

    monkeypatch.setattr(chat_delete, '_referenced', watched)
    monkeypatch.setattr(backup_archive, '_select_records', counted)
    _delete(phone, 'q2', monkeypatch)
    assert looks == [sorted(ref['attachment_id'] for ref in refs)] and collected == ['phone']
    assert _index(phone) == {} and not _on_disk(phone) and not _on_disk(phone, refs[1]['attachment_id'])


@pytest.mark.parametrize('use', ['reserved for a message', 'uploaded again', 'given another name'])
def test_a_file_taken_into_use_while_the_look_runs_stays(devices, monkeypatch, use):  # noqa: F811
    phone = devices[0]
    refs = _two_files(phone)
    look = chat_delete._referenced

    def meanwhile(owner, identifiers, sessions, data_dir):
        named = look(owner, identifiers, sessions, data_dir)
        # Nothing names the file yet: the message that will name it is saved after this.
        if use == 'uploaded again':
            assert _upload_again(phone)['id'] == FILE_ID
        elif use == 'reserved for a message':
            assert phone['uploads'].reserve('phone', refs[0])
        else:
            # Whatever has changed the row since it was read: the look no longer speaks for it.
            path = phone['root'] / 'uploads' / 'uploads.json'
            index = json.loads(path.read_text(encoding='utf-8'))
            next(row for row in index.values() if row['id'] == FILE_ID)['aliases'] = ['f' * 32 + '.txt']
            path.write_text(json.dumps(index), encoding='utf-8')
        return named

    with monkeypatch.context() as patch:
        patch.setattr(chat_delete, '_referenced', meanwhile)
        _delete(phone, 'q2', monkeypatch)
    # The other file of the question went; this one is there for the message that takes it.
    assert _on_disk(phone) and phone['uploads'].available('phone', refs[0])
    assert not _on_disk(phone, refs[1]['attachment_id'])
    assert [row['id'] for row in _index(phone).values()] == [FILE_ID]
    assert 'released_at' not in _row(phone)


def test_a_noted_file_taken_into_use_while_the_tidying_looks_stays(devices, monkeypatch):  # noqa: F811
    phone = devices[0]
    handler = phone['uploads'].handler
    ref = _noted(phone, monkeypatch)
    _used_long_ago(phone)
    look = chat_delete._referenced

    def meanwhile(owner, identifiers, sessions, data_dir):
        named = look(owner, identifiers, sessions, data_dir)
        assert phone['uploads'].reserve('phone', ref)
        return named

    with monkeypatch.context() as patch:
        patch.setattr(chat_delete, '_referenced', meanwhile)
        assert chat_delete.tidy(handler, 'phone', sessions=phone['sessions']) == 0
    assert _on_disk(phone) and 'released_at' not in _row(phone)
