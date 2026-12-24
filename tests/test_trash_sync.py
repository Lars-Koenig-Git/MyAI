"""Papierkorb im Geräteabgleich (Protokoll 33): gelöscht, zurückgeholt und endgültig gelöscht kommt auf dem
anderen Gerät richtig an; nichts kommt ungewollt wieder oder verschwindet ungewollt."""

from datetime import datetime

import pytest

from test_chat_delete_sync import _plain_chat, _used_long_ago
from test_chat_versions_sync import SID
from test_device_attachment_sync import _chat, _exchange, _ref, devices  # noqa: F401
from myai import chat_delete, trash
from myai.base.database import ChatMessage, Document, DocumentVersion, Session, TrashEntry

DOC = '6f1d6a3e-2b7c-4c1e-9d55-0b0c5e1f7a21'


def _trash(device):
    with device['sessions']() as db:
        return {(row.kind, row.item_id) for row in db.query(TrashEntry)}


def _chat_there(device):
    with device['sessions']() as db:
        return db.get(Session, SID) is not None, db.query(ChatMessage).filter_by(session_id=SID).count()


def _put_in_trash(device):
    with device['sessions']() as db:
        trash.trash_chat(db, device['owner'], SID)
        db.commit()


def _document(device):
    with device['sessions'].begin() as db:
        db.add(
            Document(
                id=DOC,
                owner=device['owner'],
                title='Synthetischer Entwurf',
                language='markdown',
                current_content='Zweite Fassung',
                version_count=2,
                is_active=True,
                archived=False,
            )
        )
        db.add_all(
            [
                DocumentVersion(id='trash-v1', document_id=DOC, version_number=1, content='Erste Fassung'),
                DocumentVersion(id='trash-v2', document_id=DOC, version_number=2, content='Zweite Fassung'),
            ]
        )


def _set_active(device, active):
    with device['sessions'].begin() as db:
        db.get(Document, DOC).is_active = active
        if active:
            trash.unmark(db, trash.DOCUMENT, DOC)
        else:
            trash.mark(db, device['owner'], trash.DOCUMENT, DOC)


def _doc_state(device):
    with device['sessions']() as db:
        doc = db.get(Document, DOC)
        return None if doc is None else (doc.is_active, db.query(DocumentVersion).filter_by(document_id=DOC).count())


def _clean(states):
    assert [state['result']['conflicts'] for state in states] == [0, 0]


def test_a_chat_goes_to_the_trash_comes_back_and_goes_for_good_on_both(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _plain_chat(phone)
    _exchange(devices, {}, monkeypatch)
    assert _chat_there(desktop) == (True, 4) and _trash(desktop) == set()

    # In den Papierkorb: the desktop shows it there too, with every message kept.
    _put_in_trash(phone)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _trash(desktop) == {('chat', SID)} and _chat_there(desktop) == (True, 4)

    # Zurückholen on the desktop: back on the phone as well.
    trash.restore_chat(desktop['owner'], SID, sessions=desktop['sessions'])
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _trash(phone) == _trash(desktop) == set()
    assert _chat_there(phone) == (True, 4)

    # Again into the trash, then „Endgültig löschen“ on the phone: gone on the desktop too.
    _put_in_trash(phone)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    trash.purge_chat(phone['owner'], SID, sessions=phone['sessions'], upload_handler=phone['uploads'].handler)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _chat_there(desktop) == (False, 0) and _trash(desktop) == set()

    # The next exchange brings nothing back.
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _chat_there(phone) == _chat_there(desktop) == (False, 0)


def test_restored_on_one_device_while_deleted_for_good_on_the_other_loses_nothing(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _plain_chat(phone)
    _exchange(devices, {}, monkeypatch)
    _put_in_trash(phone)
    _exchange(devices, {}, monkeypatch, paired=True)

    trash.restore_chat(desktop['owner'], SID, sessions=desktop['sessions'])
    trash.purge_chat(phone['owner'], SID, sessions=phone['sessions'], upload_handler=phone['uploads'].handler)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    # Both changed it: a conflict, like any deletion against a change. The desktop keeps the whole chat it
    # brought back, and the phone, where it was deleted for good, does not get it back by itself.
    assert [state['result']['conflicts'] for state in states] == [1, 1]
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _chat_there(desktop) == (True, 4) and _trash(desktop) == set()
    assert _chat_there(phone) == (False, 0) and _trash(phone) == set()


def test_a_document_in_the_trash_travels_and_its_final_deletion_too(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _document(phone)
    _exchange(devices, {}, monkeypatch)
    assert _doc_state(desktop) == (True, 2)

    _set_active(phone, False)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _doc_state(desktop) == (False, 2) and _trash(desktop) == {('document', DOC)}

    _set_active(desktop, True)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _doc_state(phone) == (True, 2) and _trash(phone) == set()

    _set_active(phone, False)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    trash.purge_document(phone['owner'], DOC, sessions=phone['sessions'], upload_handler=phone['uploads'].handler)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _doc_state(desktop) is None and _trash(desktop) == set()
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _doc_state(phone) is None and _doc_state(desktop) is None


@pytest.mark.parametrize('active', [True, False])
def test_a_document_still_in_use_elsewhere_is_never_deleted_by_the_other(devices, monkeypatch, active):  # noqa: F811
    """Endgültig gelöscht on the phone, but changed on the desktop meanwhile: the desktop keeps it."""
    phone, desktop = devices
    _document(phone)
    _exchange(devices, {}, monkeypatch)
    _set_active(phone, False)
    _exchange(devices, {}, monkeypatch, paired=True)

    with desktop['sessions'].begin() as db:
        doc = db.get(Document, DOC)
        doc.title = 'Auf dem Rechner umbenannt'
        doc.updated_at = datetime(2026, 12, 2, 9, 0, 0)
    if active:
        _set_active(desktop, True)
    trash.purge_document(phone['owner'], DOC, sessions=phone['sessions'], upload_handler=phone['uploads'].handler)
    _exchange(devices, {}, monkeypatch, paired=True)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _doc_state(desktop) is not None
    assert _doc_state(desktop)[1] == 2


def test_a_chat_deleted_for_good_leaves_no_attachment_on_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    data = b'synthetic attachment for the trash\n'
    ref = _ref('d' * 32 + '.txt', data)
    assert phone['uploads'].import_file(phone['owner'], ref, data)
    _chat(phone, ref)
    _exchange(devices, {}, monkeypatch)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert desktop['uploads'].read(desktop['owner'], ref) == data

    with phone['sessions']() as db:
        trash.trash_chat(db, phone['owner'], 'attachment-chat')
        db.commit()
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    # In the trash the file stays, so „Zurückholen“ finds everything.
    assert desktop['uploads'].read(desktop['owner'], ref) == data
    # Also when tidying looks at it (old enough to go): the chat in the trash still names it, even though
    # a backup leaves that chat out.
    _used_long_ago(phone)
    assert (
        chat_delete.remove_files(phone['owner'], {ref['attachment_id']}, phone['uploads'].handler, phone['sessions'])
        == 0
    )
    assert phone['uploads'].read(phone['owner'], ref) == data

    # Files used a moment ago stay a day (the existing rule); these were used long ago.
    _used_long_ago(phone)
    _used_long_ago(desktop)
    trash.purge_chat(
        phone['owner'], 'attachment-chat', sessions=phone['sessions'], upload_handler=phone['uploads'].handler
    )
    assert not phone['uploads'].available(phone['owner'], ref)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    with desktop['sessions']() as db:
        assert db.get(Session, 'attachment-chat') is None
    assert not desktop['uploads'].available(desktop['owner'], ref)
