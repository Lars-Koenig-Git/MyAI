"""Bereich leeren (Paket 3c) im Geräteabgleich: Dokumente und Anhänge kommen geleert auf dem anderen Gerät an,
und dessen Kopien der Dateien gehen auch; nichts kommt zurück."""

import json

from test_chat_delete_sync import _used_long_ago
from test_device_attachment_sync import _chat, _exchange, _ref, devices  # noqa: F401
from test_trash_sync import DOC, _clean, _doc_state, _document, _trash
from myai import data_clear
from myai.base.database import ChatMessage


def test_all_documents_cleared_arrive_in_the_trash_of_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _document(phone)
    _exchange(devices, {}, monkeypatch)
    assert _doc_state(desktop) == (True, 2)

    with phone['sessions']() as db:
        assert data_clear.clear_documents(db, phone['owner']) == [DOC]
        db.commit()
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    # In the Papierkorb there too, with every version, so „Zurückholen“ works on either device.
    assert _doc_state(desktop) == (False, 2) and _trash(desktop) == {('document', DOC)}
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert _doc_state(phone) == (False, 2)


def test_all_attachments_cleared_arrive_and_the_other_copy_of_the_file_goes(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    data = b'synthetic attachment for Bereich leeren\n'
    ref = _ref('f' * 32 + '.txt', data)
    assert phone['uploads'].import_file(phone['owner'], ref, data)
    _chat(phone, ref)
    _exchange(devices, {}, monkeypatch)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert desktop['uploads'].read(desktop['owner'], ref) == data

    _used_long_ago(phone)
    _used_long_ago(desktop)
    result = data_clear.clear_attachments(
        phone['owner'], sessions=phone['sessions'], upload_handler=phone['uploads'].handler
    )
    assert result == {'removed': 1, 'kept': 0, 'busy': 0}
    assert not phone['uploads'].available(phone['owner'], ref)
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    with desktop['sessions']() as db:
        message = db.get(ChatMessage, 'attachment-message')
        assert message.content.endswith('[Anhang gelöscht: synthetic.txt]')
        assert 'attachment_refs' not in json.loads(message.meta_data or '{}')
    assert not desktop['uploads'].available(desktop['owner'], ref)
    # Nothing brings the file back.
    _clean(_exchange(devices, {}, monkeypatch, paired=True))
    assert not phone['uploads'].available(phone['owner'], ref)
    assert not desktop['uploads'].available(desktop['owner'], ref)
