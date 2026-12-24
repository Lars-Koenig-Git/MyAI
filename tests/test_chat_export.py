"""Daten verwalten, Paket 2: a chat as a readable file (who, when, what; attachments by name only)."""

from datetime import datetime
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request  # noqa: F401
import myai.assistant as assistant
from myai import chat_export
from myai.base.database import ChatMessage, Session


@pytest.fixture
def stored(database, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chat_export, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr('myai.assistant_name.name_for', lambda owner: 'Nova')
    with assistant.SessionLocal.begin() as db:
        db.add(Session(id='s1', name='Sommerfest: Käse & Öl', owner='alice', endpoint_url='', model='m', headers={}))
        db.add(Session(id='s2', name='Fremd', owner='bob', endpoint_url='', model='m', headers={}))
        rows = [
            (
                'm1',
                'user',
                'Fass mir die Datei zusammen.\n[Attachment: Rückmeldung.pdf | id=abc | mime=application/pdf]',
                {
                    'attachment_refs': [
                        {'type': 'attachment_ref', 'attachment_id': 'abc', 'name': 'Rückmeldung Sommerfest.pdf'}
                    ]
                },
            ),
            ('m2', 'assistant', '<think>intern</think>Es geht um **Käse** für 20 Personen.', None),
            ('m3', 'user', '> Käse für 20 Personen\n\nWie viel ist das?', None),
            ('m4', 'assistant', 'Etwa 4 kg.', {'persona_name': 'Analyst'}),
            ('m5', 'assistant', '', None),
            ('m6', 'system', 'Interne Anweisung', None),
        ]
        for minute, (identifier, role, content, metadata) in enumerate(rows):
            db.add(
                ChatMessage(
                    id=identifier,
                    session_id='s1',
                    role=role,
                    content=content,
                    meta_data=json.dumps(metadata) if metadata else None,
                    timestamp=datetime(2026, 12, 7, 13, minute),
                )
            )
    return assistant.SessionLocal


def test_the_chat_reads_who_when_what(stored):
    result = chat_export.export_chat('s1', request('alice'), tz='Europe/Berlin')
    assert result['title'] == 'Sommerfest: Käse & Öl'
    assert result['file_name'] == 'Sommerfest_ Käse & Öl'
    # N1 b: a forbidden sign at the end or several in a row leave one „_“ at most.
    assert chat_export.file_title('Und in Berlin?') == 'Und in Berlin'
    assert chat_export.file_title('Plan 3/2026 ??') == 'Plan 3_2026'
    assert chat_export.file_title('???') == 'Chat'
    assert [(entry['who'], entry['when']) for entry in result['entries']] == [
        ('Du', '07.12.2026, 14:00'),
        ('Nova', '07.12.2026, 14:01'),
        ('Du', '07.12.2026, 14:02'),
        ('Analyst', '07.12.2026, 14:03'),
    ]
    first, answer, question, _ = result['entries']
    # The attachment by its name only; the marker for the model and the thinking stay out.
    assert first['text'] == 'Fass mir die Datei zusammen.' and first['attachments'] == ['Rückmeldung Sommerfest.pdf']
    assert answer['text'] == 'Es geht um **Käse** für 20 Personen.'
    assert question['quote'] == 'Käse für 20 Personen' and question['text'] == 'Wie viel ist das?'
    text = result['text']
    assert text.startswith('Chat „Sommerfest: Käse & Öl“\nHeruntergeladen am ')
    assert 'Du – 07.12.2026, 14:00\nFass mir die Datei zusammen.\nAnhang: Rückmeldung Sommerfest.pdf\n' in text
    assert 'Du – 07.12.2026, 14:02\nBezieht sich auf: „Käse für 20 Personen“\nWie viel ist das?\n' in text
    assert 'Analyst – 07.12.2026, 14:03\nEtwa 4 kg.' in text
    for hidden in ('intern', 'Attachment:', 'id=abc', 'Interne Anweisung'):
        assert hidden not in text


def test_only_the_owner_gets_the_chat(stored):
    for owner, session_id in (('bob', 's1'), ('alice', 's2'), ('alice', 'nichts')):
        with pytest.raises(HTTPException) as refused:
            chat_export.export_chat(session_id, request(owner), tz=None)
        assert refused.value.status_code == 404
    with pytest.raises(HTTPException) as anonymous:
        chat_export.export_chat('s1', request(''), tz=None)
    assert anonymous.value.status_code == 401


def test_an_unknown_time_zone_falls_back_to_this_device(stored):
    result = chat_export.export_chat('s1', request('alice'), tz='Mars/Olympus')
    assert len(result['entries']) == 4 and all(entry['when'].startswith('07.12.2026, ') for entry in result['entries'])
