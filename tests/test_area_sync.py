"""Umbaupaket 13b: Vorhaben between a person's devices (device sync protocol 41). Synthetic data only."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

from datetime import datetime  # noqa: E402

import pytest  # noqa: E402

from myai.app import device_project_records as records  # noqa: E402
from myai.app.device_sync_store import read_peer  # noqa: E402
from myai.base.database import (  # noqa: E402
    CalendarCal,
    CalendarEvent,
    Document,
    DocumentVersion,
    Note,
    Project,
    ProjectEvent,
    Session,
)
from test_device_attachment_sync import _exchange, devices  # noqa: E402,F401
from test_literature_sync import OLD  # noqa: E402


def _sync(devices, monkeypatch, paired=True):  # noqa: F811
    return _exchange(devices, {}, monkeypatch, paired=paired)


def _fill(device):
    """A normal project and a Vorhaben, each with a chat, a document and a to-do."""
    owner = device['owner']
    with device['sessions'].begin() as db:
        for identifier, name, area in (('haus', 'Haus', None), ('toepferei', 'Töpferei', 'beispiel')):
            db.add(Project(id=identifier, owner=owner, name=name, package_id=area, created_at=OLD, updated_at=OLD))
            db.add(
                Session(
                    id=f'chat-{identifier}', owner=owner, name=f'Chat {name}', model='', endpoint_url='', headers={}
                )
            )
            db.get(Session, f'chat-{identifier}').folder = name
            db.flush()
            db.add(
                Document(
                    id=f'doc-{identifier}',
                    owner=owner,
                    title=f'Plan {name}',
                    current_content='x',
                    language='markdown',
                    created_at=OLD,
                    updated_at=OLD,
                    project_id=identifier,
                )
            )
            db.add(
                DocumentVersion(
                    id=f'doc-{identifier}-1', document_id=f'doc-{identifier}', version_number=1, content='x'
                )
            )
            db.add(
                Note(
                    id=f'task-{identifier}',
                    owner=owner,
                    title=f'Aufgabe {name}',
                    note_type='todo',
                    board_status='todo',
                    project_id=identifier,
                )
            )


def _held(device):
    with device['sessions']() as db:
        return {
            'projects': {row.id: (row.name, row.package_id) for row in db.query(Project)},
            'chats': {row.id: row.folder for row in db.query(Session)},
            'documents': {row.id: row.project_id for row in db.query(Document)},
            'tasks': {row.id: row.project_id for row in db.query(Note)},
        }


EVERYTHING = {
    'projects': {'haus': ('Haus', None), 'toepferei': ('Töpferei', 'beispiel')},
    'chats': {'chat-haus': 'Haus', 'chat-toepferei': 'Töpferei'},
    'documents': {'doc-haus': 'haus', 'doc-toepferei': 'toepferei'},
    'tasks': {'task-haus': 'haus', 'task-toepferei': 'toepferei'},
}


def test_the_area_travels_with_the_project_and_never_changes(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _fill(desktop)
    _sync(devices, monkeypatch, paired=False)
    assert _held(phone) == EVERYTHING
    # The other device renames the Vorhaben: the name and its chat follow, the area stays.
    with phone['sessions'].begin() as db:
        db.get(Project, 'toepferei').name = 'Töpferei bekannter machen'
        db.get(Session, 'chat-toepferei').folder = 'Töpferei bekannter machen'
    _sync(devices, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Project, 'toepferei').package_id == 'beispiel'
        assert db.get(Session, 'chat-toepferei').folder == 'Töpferei bekannter machen'
    # A record that would turn a Vorhaben into a normal project is not taken over.
    with phone['sessions'].begin() as db:
        db.get(Project, 'toepferei').package_id = None
    _sync(devices, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Project, 'toepferei').package_id == 'beispiel'


def _calendar(device):
    """A Vorhaben with an appointment and a note filed in it; another appointment in no project."""
    owner = device['owner']
    with device['sessions'].begin() as db:
        db.add(
            Project(id='toepferei', owner=owner, name='Töpferei', package_id='beispiel', created_at=OLD, updated_at=OLD)
        )
        db.add(CalendarCal(id='privat', owner=owner, name='Privat', color='#4186af', source='local'))
        db.flush()
        for uid, summary, day in (('markt', 'Töpfermarkt', 9), ('arzt', 'Zahnarzt', 10)):
            db.add(
                CalendarEvent(
                    uid=uid,
                    calendar_id='privat',
                    summary=summary,
                    dtstart=datetime(2026, 12, day, 9),
                    dtend=datetime(2026, 12, day, 10),
                )
            )
        db.add(ProjectEvent(event_uid='markt', owner=owner, project_id='toepferei'))
        db.add(Note(id='notiz', owner=owner, title='Glasuren', note_type='note', project_id='toepferei'))


def _dates(device):
    with device['sessions']() as db:
        return {
            'events': {row.uid: row.summary for row in db.query(CalendarEvent)},
            'filed': {row.event_uid: row.project_id for row in db.query(ProjectEvent)},
            'notes': {row.id: row.project_id for row in db.query(Note)},
        }


def test_appointments_and_notes_of_a_vorhaben_sync_with_the_area_kept(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _calendar(desktop)
    _sync(devices, monkeypatch, paired=False)
    assert _dates(phone) == _dates(desktop)
    with phone['sessions']() as db:
        assert db.get(Project, 'toepferei').package_id == 'beispiel'


def test_what_was_made_in_a_chat_of_a_vorhaben_waits_even_outside_it(devices, monkeypatch):  # noqa: F811
    """A document made in a Vorhaben's chat and then moved to no project: a device without that chat would refuse it
    at every sync. It waits with the chat instead."""
    phone, desktop = devices
    owner = desktop['owner']
    with desktop['sessions'].begin() as db:
        db.add(
            Project(id='toepferei', owner=owner, name='Töpferei', package_id='beispiel', created_at=OLD, updated_at=OLD)
        )
        db.add(Session(id='chat-v', owner=owner, name='Chat', model='', endpoint_url='', headers={}, folder='Töpferei'))
        db.flush()
        db.add(
            Document(
                id='doc-loose',
                owner=owner,
                session_id='chat-v',
                title='Lose',
                current_content='x',
                language='markdown',
                created_at=OLD,
                updated_at=OLD,
                project_id=None,
            )
        )
        db.add(DocumentVersion(id='doc-loose-1', document_id='doc-loose', version_number=1, content='x'))
    states = _sync(devices, monkeypatch, paired=False)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    with phone['sessions']() as db:
        assert db.get(Document, 'doc-loose').session_id == 'chat-v'


def test_the_area_is_known_only_from_protocol_41():
    record = {
        'id': 'toepferei',
        'kind': 'project',
        'values': {
            'name': 'Töpferei',
            'instructions': '',
            'context': '',
            'created_at': OLD.isoformat(),
            'updated_at': OLD.isoformat(),
            'sources': [],
            records.AREA: 'beispiel',
        },
    }
    assert records.normalize(record) == record
    for wrong in ('Beispiel', '../x', 7, ''):
        with pytest.raises(ValueError):
            records.normalize({**record, 'values': {**record['values'], records.AREA: wrong}})
