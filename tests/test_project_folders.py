"""Project folders for documents and to-dos: filing, the folder list, deletion, migration, sync and backup."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from test_assistant_credentials import database  # noqa: F401
from test_device_attachment_sync import _exchange, devices  # noqa: F401
from test_chat_versions_sync import _edited_chat, _stored, _texts
import myai.base.database as core_database
from myai.base.database import (
    Base,
    CalendarCal,
    CalendarEvent,
    ChatMessage,
    Document,
    DocumentVersion,
    Note,
    Project,
    ProjectChatMail,
    ProjectEvent,
    ProjectFileVersion,
    ProjectSource,
    Session,
)
from myai import action_log, assistant, project_overview
from myai.project_items import chat_project, file_item, release_project
from myai.app import device_calendar_records as calendars
from myai.app import device_document_records as documents
from myai.app import device_note_records as notes
from myai.app.device_sync_store import read_peer
from myai.api import document_routes, project_routes
from myai.api.note import note_routes

OLD = datetime(2025, 1, 2, 3, 4, 5)


def _tables(engine):
    for model in (
        Project,
        ProjectSource,
        ProjectFileVersion,
        ProjectEvent,
        ProjectChatMail,
        Document,
        DocumentVersion,
        Note,
    ):
        model.__table__.create(engine, checkfirst=True)


def _seed(db, owner='alice'):
    db.add_all(
        [
            Project(id='umzug', owner=owner, name='Umzug'),
            Project(id='bobs', owner='bob', name='Umzug'),
            Session(id='umzug-chat', owner=owner, name='Kisten', model='', endpoint_url='', headers={}, folder='Umzug'),
            Session(id='loose-chat', owner=owner, name='Frei', model='', endpoint_url='', headers={}),
        ]
    )
    db.flush()


@pytest.fixture
def app(monkeypatch, database):  # noqa: F811
    _tables(database)
    for module in (document_routes, project_routes, note_routes):
        monkeypatch.setattr(module, 'SessionLocal', assistant.SessionLocal)
    with assistant.SessionLocal.begin() as db:
        _seed(db)
    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {'can_use_documents': True}

    app.state.auth_manager = Auth()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user', 'alice')
        request.state.api_token = False
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))
    app.include_router(project_routes.router)
    app.include_router(note_routes.setup_note_routes())
    return app


def _run(app, exercise):
    async def wrapped():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            return await exercise(client)

    return asyncio.run(wrapped())


def test_new_items_take_the_chat_project_and_the_folder_list_counts(app):
    async def exercise(client):
        made = []
        for body in (
            {'title': 'Packliste', 'content': 'Kisten', 'session_id': 'umzug-chat'},
            {'title': 'Frei', 'content': 'Ohne', 'session_id': 'loose-chat'},
            {'title': 'Bewusst lose', 'content': 'x', 'session_id': 'umzug-chat', 'project_id': None},
            {'title': 'Direkt', 'content': 'y', 'project_id': 'umzug'},
        ):
            response = await client.post('/api/document', json=body)
            assert response.status_code == 200, response.text
            made.append(response.json())
        assert [doc['project_id'] for doc in made] == ['umzug', None, None, 'umzug']
        # Another person's project is not a place to file in.
        foreign = await client.post('/api/document', json={'title': 'x', 'content': 'x', 'project_id': 'bobs'})
        assert foreign.status_code == 404

        library = (await client.get('/api/documents/library')).json()
        assert library['folders'] == {
            'all': 4,
            'recent': 4,
            'none': 2,
            'projects': {'umzug': 2},
            'recent_days': 30,
        }
        names = {doc['title']: doc['project_name'] for doc in library['documents']}
        assert names == {'Packliste': 'Umzug', 'Frei': None, 'Bewusst lose': None, 'Direkt': 'Umzug'}
        in_project = (await client.get('/api/documents/library?project=umzug')).json()['documents']
        assert {doc['title'] for doc in in_project} == {'Packliste', 'Direkt'}
        loose = (await client.get('/api/documents/library?project=none')).json()['documents']
        assert {doc['title'] for doc in loose} == {'Frei', 'Bewusst lose'}

        # Filing is not an edit: the change time stays.
        doc = made[1]
        moved = await client.post(f"/api/document/{doc['id']}/project", json={'project_id': 'umzug'})
        assert moved.status_code == 200
        after = (await client.get(f"/api/document/{doc['id']}")).json()
        assert after['project_id'] == 'umzug' and after['updated_at'] == doc['updated_at']
        assert (await client.post(f"/api/document/{doc['id']}/project", json={'project_id': 'bobs'})).status_code == 404
        stranger = await client.post(
            f"/api/document/{doc['id']}/project", json={'project_id': None}, headers={'x-user': 'bob'}
        )
        assert stranger.status_code == 404

        # Old changes are not "Zuletzt".
        with assistant.SessionLocal.begin() as db:
            db.execute(text("UPDATE documents SET updated_at = :old WHERE title = 'Frei'"), {'old': OLD})
        recent = (await client.get('/api/documents/library?recent=true')).json()
        assert 'Frei' not in {doc['title'] for doc in recent['documents']} and recent['folders']['recent'] == 3

        task = (
            await client.post('/api/notes', json={'title': 'Kartons', 'note_type': 'todo', 'project_id': 'umzug'})
        ).json()
        assert task['project_id'] == 'umzug'
        assert (await client.post('/api/notes', json={'title': 'x', 'project_id': 'bobs'})).status_code == 404
        filed = await client.post(f"/api/notes/{task['id']}/project", json={'project_id': None})
        assert filed.status_code == 200
        assert (await client.get(f"/api/notes/{task['id']}")).json()['project_id'] is None
        await client.post(f"/api/notes/{task['id']}/project", json={'project_id': 'umzug'})

        # Deleting the project keeps every document and to-do, now without a project.
        assert (await client.delete('/api/projects/by-name/Umzug')).status_code == 200
        library = (await client.get('/api/documents/library')).json()
        assert library['folders']['all'] == 4 and library['folders']['none'] == 4
        assert (await client.get(f"/api/notes/{task['id']}")).json()['project_id'] is None
        with assistant.SessionLocal() as db:
            assert db.get(Project, 'bobs') is not None

    _run(app, exercise)


def test_a_project_unknown_here_counts_as_without_project(app):
    with assistant.SessionLocal.begin() as db:
        db.add(Document(id='synced', owner='alice', title='Vom Handy', current_content='x', project_id='not-here-yet'))
        db.add(Document(id='bobs-doc', owner='bob', title='Bob', current_content='x', project_id='bobs'))

    async def exercise(client):
        library = (await client.get('/api/documents/library')).json()
        assert library['folders']['none'] == 1 and library['folders']['projects'] == {}
        assert library['documents'][0]['project_id'] is None

    _run(app, exercise)


def test_a_todo_written_in_a_project_chat_lands_in_the_project(app, monkeypatch):
    monkeypatch.setattr(action_log, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(core_database, 'SessionLocal', assistant.SessionLocal)
    from myai import permission_ask

    monkeypatch.setattr(permission_ask, 'needs_asking', lambda owner, area: False)
    monkeypatch.setattr(action_log, 'logged', lambda *args, **kwargs: (None, ''))
    add = '{"action": "add", "title": "Umzugskartons", "note_type": "todo"}'
    result = asyncio.run(action_log.todo_tool(add, 'alice', 'umzug-chat'))
    assert result['exit_code'] == 0, result
    loose = asyncio.run(action_log.todo_tool(add.replace('Umzugskartons', 'Frei'), 'alice', 'loose-chat'))
    with assistant.SessionLocal() as db:
        assert db.get(Note, result['note_id']).project_id == 'umzug'
        assert db.get(Note, loose['note_id']).project_id is None
        assert chat_project(db, 'bob', 'umzug-chat') is None


def test_records_without_a_project_look_the_same_for_old_and_new_devices(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'records.db'}")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine).begin() as db:
        _seed(db)
        db.add(Document(id='plain', owner='alice', title='Ohne', current_content='x', created_at=OLD, updated_at=OLD))
        db.add(
            Document(
                id='filed',
                owner='alice',
                title='Mit',
                current_content='y',
                created_at=OLD,
                updated_at=OLD,
                project_id='umzug',
            )
        )
        db.add(Note(id='plain-task', owner='alice', title='Ohne', note_type='todo'))
        db.add(Note(id='filed-task', owner='alice', title='Mit', note_type='todo', project_id='umzug'))
    with sessionmaker(bind=engine).begin() as db:
        new_docs, _ = documents.export_with_blocked(db, 'alice', limit=10)
        new_notes, _ = notes.export_with_blocked(db, 'alice', limit=10)
    by_id = lambda records: {record['id']: record for record in records}  # noqa: E731
    assert (
        'project_id' not in by_id(new_docs)['plain']['values']
        and 'project_id' not in by_id(new_notes)['plain-task']['values']
    )
    assert by_id(new_docs)['filed']['values']['project_id'] == 'umzug'
    assert by_id(new_notes)['filed-task']['values']['project_id'] == 'umzug'
    with pytest.raises(ValueError):
        bad = {**by_id(new_notes)['filed-task'], 'values': {**by_id(new_notes)['filed-task']['values']}}
        bad['values']['project_id'] = None
        notes.normalize(bad)
    engine.dispose()


def _project_items(device, *, task_title='Kartons'):
    with device['sessions'].begin() as db:
        db.add(Project(id='umzug', owner=device['owner'], name='Umzug', created_at=OLD, updated_at=OLD))
        db.flush()
        db.add(
            Document(
                id='packliste',
                owner=device['owner'],
                title='Packliste',
                current_content='Kisten',
                language='markdown',
                created_at=OLD,
                updated_at=OLD,
                project_id='umzug',
            )
        )
        db.add(DocumentVersion(id='packliste-1', document_id='packliste', version_number=1, content='Kisten'))
        db.add(
            Note(
                id='kartons',
                owner=device['owner'],
                title=task_title,
                note_type='todo',
                board_status='todo',
                project_id='umzug',
            )
        )


def _filed(device):
    with device['sessions']() as db:
        doc, task = db.get(Document, 'packliste'), db.get(Note, 'kartons')
        return (doc and doc.project_id, task and task.project_id, task and task.title)


def test_two_new_devices_carry_the_project_both_ways(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project_items(desktop)
    _exchange(devices, {}, monkeypatch)
    assert _filed(phone) == ('umzug', 'umzug', 'Kartons')
    with phone['sessions'].begin() as db:
        assert file_item(db, 'phone', Note, 'kartons', None)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _filed(desktop) == ('umzug', None, 'Kartons')


def test_a_deleted_project_on_the_other_device_leaves_its_items_without_a_project(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project_items(desktop)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        release_project(db, 'desktop', 'umzug')
        db.delete(db.get(Project, 'umzug'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _filed(phone) == (None, None, 'Kartons')
    with phone['sessions']() as db:
        assert db.get(Project, 'umzug') is None and db.query(Document).count() == 1


def _filed_appointment(device, *, summary='Besichtigung'):
    """A project with one appointment of a local calendar filed in it, and a mail remembered for its chat."""
    owner = device['owner']
    with device['sessions'].begin() as db:
        db.add(Project(id='umzug', owner=owner, name='Umzug', created_at=OLD, updated_at=OLD))
        db.add(CalendarCal(id='privat', owner=owner, name='Privat', color='#4186af', source='local'))
        _project_chat(db, owner)
        db.flush()
        db.add(
            CalendarEvent(
                uid='besichtigung',
                calendar_id='privat',
                summary=summary,
                dtstart=datetime(2026, 12, 9, 9),
                dtend=datetime(2026, 12, 9, 10),
            )
        )
        db.add(ProjectEvent(event_uid='besichtigung', owner=owner, project_id='umzug'))
        db.add(
            ProjectChatMail(
                id='gemerkt',
                owner=owner,
                session_id='umzug-chat',
                account_id='mail-1',
                message_id='m1',
                sender='Anna',
                subject='Schlüssel',
            )
        )


def _appointment(device):
    with device['sessions']() as db:
        event, link = db.get(CalendarEvent, 'besichtigung'), db.get(ProjectEvent, 'besichtigung')
        return (event and event.summary, link and (link.owner, link.project_id))


def test_two_new_devices_carry_an_appointments_project_both_ways(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _filed_appointment(desktop)
    _exchange(devices, {}, monkeypatch)
    assert _appointment(phone) == ('Besichtigung', ('phone', 'umzug'))
    # The mails remembered for the project chat stay on the device they were opened on.
    with phone['sessions']() as db:
        assert db.query(ProjectChatMail).count() == 0 and db.get(Session, 'umzug-chat') is not None
    # Taking it out of the project on the phone reaches the desktop; the appointment stays.
    with phone['sessions'].begin() as db:
        db.delete(db.get(ProjectEvent, 'besichtigung'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _appointment(desktop) == ('Besichtigung', None)
    # Filed again on the desktop, deleted on the phone afterwards: nothing is left behind.
    with desktop['sessions'].begin() as db:
        db.add(ProjectEvent(event_uid='besichtigung', owner='desktop', project_id='umzug'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _appointment(phone) == ('Besichtigung', ('phone', 'umzug'))
    with phone['sessions'].begin() as db:
        db.delete(db.get(CalendarEvent, 'besichtigung'))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _appointment(desktop) == (None, None)
    with desktop['sessions']() as db:
        assert db.query(ProjectChatMail).count() == 1


def test_a_deleted_project_on_the_other_device_unfiles_its_appointments(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _filed_appointment(desktop)
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        project = db.get(Project, 'umzug')
        project_overview.forget_project(db, 'desktop', project)
        db.get(Session, 'umzug-chat').folder = None
        db.delete(project)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _appointment(phone) == ('Besichtigung', None)
    with phone['sessions']() as db:
        assert db.get(Project, 'umzug') is None


def test_an_appointment_record_carries_its_project_only_while_filed(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'events.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    _filed_appointment({'owner': 'alice', 'sessions': sessions})
    with sessions.begin() as db:
        db.add(Project(id='bobs', owner='bob', name='Umzug'))
        db.add(
            CalendarEvent(
                uid='frei',
                calendar_id='privat',
                summary='Frei',
                dtstart=datetime(2026, 12, 10, 9),
                dtend=datetime(2026, 12, 10, 10),
            )
        )
    with sessions.begin() as db:
        new, _ = calendars.export_with_blocked(db, 'alice', limit=10)
        by_id = lambda records: {record['id']: record for record in records}  # noqa: E731
        assert 'project_id' not in by_id(new)['frei']['values']
        filed = by_id(new)['besichtigung']
        assert filed['values']['project_id'] == 'umzug'
        plain = {**filed, 'values': {k: v for k, v in filed['values'].items() if k != 'project_id'}}
        with pytest.raises(ValueError):
            calendars.normalize({**filed, 'values': {**filed['values'], 'project_id': None}})
        assert calendars.current(db, 'alice', filed) == 'same'
        assert calendars.current(db, 'alice', plain) == 'different'
        # A filing in a project this person does not have here is refused, nothing is written.
        foreign = {**filed, 'values': {**filed['values'], 'project_id': 'bobs'}}
        assert calendars.apply_change(db, 'alice', filed, foreign)['status'] == 'blocked'
        unknown = {**by_id(new)['frei'], 'id': 'neu', 'values': {**by_id(new)['frei']['values'], 'project_id': 'x'}}
        assert calendars.apply_change(db, 'alice', None, unknown)['status'] == 'blocked'
        assert db.get(CalendarEvent, 'neu') is None
        # The expected state includes the filing: a change made here meanwhile is a conflict.
        assert (
            calendars.apply_change(db, 'alice', plain, by_id(new)['frei'] | {'id': 'besichtigung'})['status']
            == 'conflict'
        )
        assert calendars.apply_change(db, 'alice', filed, plain)['status'] == 'updated'
        assert db.get(ProjectEvent, 'besichtigung') is None
        assert calendars.apply_change(db, 'alice', plain, filed)['status'] == 'updated'
        assert db.get(ProjectEvent, 'besichtigung').project_id == 'umzug'
        # A change keeps the filing it names; a delete takes the filing along.
        renamed = {**filed, 'values': {**filed['values'], 'event': {**filed['values']['event'], 'summary': 'Neu'}}}
        assert calendars.apply_change(db, 'alice', filed, renamed)['status'] == 'updated'
        assert db.get(ProjectEvent, 'besichtigung').project_id == 'umzug'
        assert calendars.apply_change(db, 'alice', renamed, None)['status'] == 'deleted'
        assert db.get(ProjectEvent, 'besichtigung') is None
    engine.dispose()


def test_release_keeps_change_times(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'release.db'}")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine).begin() as db:
        _seed(db)
        db.add(Note(id='t', owner='alice', title='T', project_id='umzug', created_at=OLD, updated_at=OLD))
        db.add(Note(id='b', owner='bob', title='B', project_id='umzug'))
    with sessionmaker(bind=engine).begin() as db:
        release_project(db, 'alice', 'umzug')
    with sessionmaker(bind=engine)() as db:
        assert (db.get(Note, 't').project_id, db.get(Note, 't').updated_at) == (None, OLD)
        assert db.get(Note, 'b').project_id == 'umzug'
    assert OLD < datetime.now() - timedelta(days=30)
    engine.dispose()


def _project_chat(db, owner, *, folder='Umzug'):
    db.add(
        Session(
            id='umzug-chat',
            owner=owner,
            name='Kisten',
            model='m',
            endpoint_url='',
            headers={},
            mode='chat',
            folder=folder,
            created_at=OLD,
            last_message_at=OLD,
        )
    )
    db.flush()
    db.add(
        ChatMessage(id='umzug-message', session_id='umzug-chat', role='user', content='Was packe ich?', timestamp=OLD)
    )


def _drop_project_columns(engine):
    with engine.begin() as conn:
        for table in ('documents', 'notes'):
            conn.execute(text(f'DROP INDEX ix_{table}_project_id'))
            conn.execute(text(f'ALTER TABLE {table} DROP COLUMN project_id'))


def _doc_project(device):
    with device['sessions']() as db:
        return db.get(Document, 'packliste').project_id


def test_rename_and_delete_in_the_dialog_reach_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project_items(desktop)
    with desktop['sessions'].begin() as db:
        _project_chat(db, 'desktop')
    _exchange(devices, {}, monkeypatch)
    monkeypatch.setattr(project_routes, 'SessionLocal', desktop['sessions'])
    renamed = project_routes.rename_project(
        project_routes.ProjectRename(old_name='Umzug', new_name='Neue Wohnung'), owner='desktop'
    )
    assert renamed == {'name': 'Neue Wohnung', 'chat_count': 1}
    _exchange(devices, {}, monkeypatch, paired=True)
    with phone['sessions']() as db:
        # Projects travel by their id; the name comes along and the chat follows it.
        assert db.get(Project, 'umzug').name == 'Neue Wohnung'
        assert db.get(Session, 'umzug-chat').folder == 'Neue Wohnung'
    assert _filed(phone)[:2] == ('umzug', 'umzug')
    # Deleting keeps the chat, the document and the to-do, now without a project.
    no_files = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    project_routes.delete_project_context('Neue Wohnung', no_files, owner='desktop')
    _exchange(devices, {}, monkeypatch, paired=True)
    for device in devices:
        with device['sessions']() as db:
            assert db.get(Project, 'umzug') is None
            chat = db.get(Session, 'umzug-chat')
            assert chat is not None and chat.folder is None
            assert db.get(ChatMessage, 'umzug-message') is not None
        assert _filed(device) == (None, None, 'Kartons')


def test_delete_keeps_chats_and_rename_refuses_a_taken_name(app):
    with assistant.SessionLocal.begin() as db:
        db.add(Document(id='packliste', owner='alice', title='Packliste', current_content='x', project_id='umzug'))
        db.add(Session(id='old-folder', owner='alice', name='Alt', model='', endpoint_url='', headers={}, folder='Alt'))

    async def exercise(client):
        taken = await client.post('/api/projects/rename', json={'old_name': 'Umzug', 'new_name': 'Alt'})
        assert taken.status_code == 409 and taken.json()['detail'] == 'Ein Projekt mit diesem Namen gibt es schon.'
        assert (await client.delete('/api/projects/by-name/Umzug')).status_code == 200

    _run(app, exercise)
    with assistant.SessionLocal() as db:
        chat = db.get(Session, 'umzug-chat')
        assert chat is not None and chat.folder is None
        assert db.get(Project, 'umzug') is None and db.get(Document, 'packliste').project_id is None
        assert db.get(Session, 'old-folder').folder == 'Alt'


def _task(project=None):
    values = {
        'title': 'Kartons',
        'content': None,
        'items': None,
        'note_type': 'todo',
        'color': None,
        'label': None,
        'pinned': False,
        'archived': False,
        'due_date': None,
        'sort_order': 0,
        'repeat': 'none',
        'board_status': 'todo',
    }
    if project:
        values['project_id'] = project
    return {'kind': 'task', 'id': 'kartons', 'values': values}


def test_a_conflict_names_the_project_of_each_version():
    from myai.app.device_conflict_resolution import describe
    from myai.app.device_sync_operation import _conflict_details

    shown = describe('pin', ('note', 'kartons'), _task('umzug'), _task('gone'), project_names={'umzug': 'Umzug'})
    assert 'Projekt: Umzug' in shown['local'] and 'Ohne Projekt' in shown['peer']
    assert 'Ohne Projekt' in describe('pin', ('note', 'kartons'), _task(), _task('umzug'), project_names={})['local']
    project = {'kind': 'project', 'id': 'umzug', 'values': {'name': 'Umzug'}}
    details = _conflict_details(
        {'records': [project, _task('umzug')]},
        {'records': [_task()]},
        [('note', 'kartons')],
        set(),
        unresolved={('note', 'kartons')},
        queued={},
        pin='pin',
    )
    resolution = details[0]['resolution']
    assert 'Projekt: Umzug' in resolution['local'] and 'Ohne Projekt' in resolution['peer']
