import asyncio
import json

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai.base.database import CalendarCal, CalendarEvent, Note, PendingExternalAction  # noqa: E402
from myai import action_log  # noqa: E402

TABLES = (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__, PendingExternalAction.__table__)


def SessionLocal():
    return action_log.SessionLocal()


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    # Own database file: the shared synthetic one is used by parallel test workers.
    engine = create_engine(f'sqlite:///{tmp_path / "log.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    monkeypatch.setattr(action_log, 'SessionLocal', sessions)
    yield engine
    engine.dispose()


def todo(owner, **args):
    return asyncio.run(action_log.todo_tool(json.dumps(args), owner, 'chat-1'))


def titles(owner):
    with SessionLocal() as db:
        return sorted(note.title for note in db.query(Note).filter_by(owner=owner))


def test_new_task_is_logged_reported_and_can_be_undone_once():
    result = todo('alice', action='add', title='Zahnarzt anrufen', note_type='todo')
    assert result['exit_code'] == 0
    assert 'Im Protokoll: Aufgabe „Zahnarzt anrufen“ angelegt' in result['response']
    [entry] = action_log.entries('alice')
    assert entry['summary'] == 'Aufgabe „Zahnarzt anrufen“ angelegt'
    assert entry['status'] == 'ausgeführt' and entry['can_undo'] and entry['id'] == result['myai_log']['id']

    assert action_log.undo('alice', entry['id']) == {'status': 'rückgängig gemacht'}
    assert titles('alice') == []
    [entry] = action_log.entries('alice')
    assert entry['status'] == 'rückgängig gemacht' and not entry['can_undo']
    with pytest.raises(HTTPException) as again:
        action_log.undo('alice', entry['id'])
    assert again.value.status_code == 409


def test_undo_never_overwrites_a_later_edit():
    note_id = todo('alice', action='add', title='Einkauf', note_type='todo')['note_id']
    todo('alice', action='update', id=note_id[:8], title='Einkauf Samstag')
    with action_log.SessionLocal.begin() as db:
        db.query(Note).filter_by(id=note_id).one().title = 'Einkauf Sonntag'
    update = action_log.entries('alice')[0]
    with pytest.raises(HTTPException) as changed:
        action_log.undo('alice', update['id'])
    assert changed.value.status_code == 409
    assert titles('alice') == ['Einkauf Sonntag']
    # A failed undo changes nothing, so the entry keeps its state and time.
    assert action_log.entries('alice')[0] == update


def test_update_and_delete_are_undone_to_the_earlier_state():
    note_id = todo('alice', action='add', title='Steuer', note_type='todo')['note_id']
    todo('alice', action='update', id=note_id, title='Steuer abgeben')
    todo('alice', action='delete', id=note_id)
    assert titles('alice') == []
    delete, update, _ = action_log.entries('alice')
    assert delete['summary'] == 'Aufgabe „Steuer abgeben“ gelöscht'
    action_log.undo('alice', delete['id'])
    assert titles('alice') == ['Steuer abgeben']
    action_log.undo('alice', update['id'])
    assert titles('alice') == ['Steuer']


def test_entries_and_undo_are_owner_scoped_and_failures_are_not_logged():
    entry = todo('alice', action='add', title='Privat', note_type='todo')['myai_log']['id']
    assert action_log.entries('bob') == []
    with pytest.raises(HTTPException) as foreign:
        action_log.undo('bob', entry)
    assert foreign.value.status_code == 404
    assert todo('alice', action='delete', id='missing')['exit_code'] == 1
    assert todo('alice', action='list')['exit_code'] == 0
    assert len(action_log.entries('alice')) == 1


def test_payload_is_encrypted_at_rest(database):
    todo('alice', action='add', title='Geheimer Arzttermin', note_type='todo')
    with database.connect() as connection:
        raw = connection.exec_driver_sql('select payload from pending_external_actions').scalar_one()
    assert 'Geheimer Arzttermin' not in raw


def test_routes_list_and_undo_for_the_signed_in_owner():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(action_log.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    client = TestClient(app)
    entry = todo('alice', action='add', title='Route', note_type='todo')['myai_log']['id']
    assert client.get('/api/myai/assistant/protocol', headers={'x-user': 'bob'}).json() == {'entries': []}
    assert client.post(f'/api/myai/assistant/protocol/{entry}/undo', headers={'x-user': 'bob'}).status_code == 404
    [listed] = client.get('/api/myai/assistant/protocol', headers={'x-user': 'alice'}).json()['entries']
    assert listed['id'] == entry and listed['can_undo']
    undone = client.post(f'/api/myai/assistant/protocol/{entry}/undo', headers={'x-user': 'alice'})
    assert undone.json() == {'status': 'rückgängig gemacht'}
    assert client.post('/api/myai/assistant/protocol/../undo', headers={'x-user': 'alice'}).status_code == 404


def test_one_entry_by_id_only_for_its_owner_and_waiting_ones_stay_listed(memories):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(action_log.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    client = TestClient(app)
    target = _memory(memories, 'alice', 'Meine Lieblingsfrucht ist Sternapfel.')
    waiting = action_log.memory_change_request('alice', 'chat-1', 'delete', dict(target))['confirmation']['id']
    # More than a full list of newer entries: the waiting request is no longer among the newest.
    for number in range(action_log._LIST_LIMIT + 1):
        todo('alice', action='add', title=f'Neuer {number}', note_type='todo')
    found = client.get(f'/api/myai/assistant/protocol/{waiting}', headers={'x-user': 'alice'})
    assert found.status_code == 200
    assert found.json()['entry']['can_confirm'] and found.json()['entry']['details'] == {'old': target['text']}
    assert client.get(f'/api/myai/assistant/protocol/{waiting}', headers={'x-user': 'bob'}).status_code == 404
    assert client.get('/api/myai/assistant/protocol/' + 'f' * 32, headers={'x-user': 'alice'}).status_code == 404
    assert client.get('/api/myai/assistant/protocol/questions', headers={'x-user': 'alice'}).json() == {'questions': []}
    listed = client.get('/api/myai/assistant/protocol?limit=100', headers={'x-user': 'alice'}).json()['entries']
    assert listed[-1]['id'] == waiting, 'the protocol still offers the waiting request'
    assert waiting not in {item['id'] for item in action_log.entries('bob', limit=100)}


@pytest.fixture
def memories(monkeypatch, tmp_path):
    from myai.engine import ai_interaction
    from myai.engine.memory import MemoryManager

    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    return manager


def _memory(manager, owner, text):
    entry = manager.add_entry(text, source='ai_agent', category='fact', owner=owner)
    manager.save([*manager.load_all(), entry])
    return entry


def test_remembered_wording_is_logged_and_can_be_undone(memories):
    entry = _memory(memories, 'alice', 'Ich trinke Kaffee schwarz.')
    log, line = action_log.memory_added('alice', 'chat-1', entry)
    assert line.startswith('Im Protokoll: Gemerkt: „Ich trinke Kaffee schwarz.“')
    [logged] = action_log.entries('alice')
    assert log == {'id': logged['id'], 'summary': logged['summary'], 'item': entry['id']}
    action_log.undo('alice', logged['id'])
    assert memories.load_all() == []


def test_deleting_a_picked_memory_waits_for_the_click(memories):
    kept = _memory(memories, 'alice', 'Ich mag fiktive Papiersterne.')
    target = _memory(memories, 'alice', 'Meine Lieblingsfrucht ist Sternapfel.')
    request = action_log.memory_change_request('alice', 'chat-1', 'delete', dict(target))
    assert request['confirmation']['summary'] == 'Diese Erinnerung löschen?'
    assert 'Sternapfel' not in str(request), 'the memory text stays out of the chat history'
    assert len(memories.load_all()) == 2, 'nothing changes before the click'
    [pending] = action_log.entries('alice')
    assert pending['status'] == 'wartet auf deine Freigabe' and pending['can_confirm'] and not pending['can_undo']
    assert pending['details'] == {'old': 'Meine Lieblingsfrucht ist Sternapfel.'}

    assert action_log.confirm('alice', pending['id']) == {'status': 'ausgeführt'}
    assert [item['id'] for item in memories.load_all()] == [kept['id']]
    with pytest.raises(HTTPException):
        action_log.confirm('alice', pending['id'])
    action_log.undo('alice', pending['id'])
    assert {item['text'] for item in memories.load_all()} == {kept['text'], target['text']}


def test_cancelled_or_outdated_memory_changes_change_nothing(memories):
    target = _memory(memories, 'alice', 'Mein Auto ist blau.')
    cancelled = action_log.memory_change_request('alice', 'c', 'edit', dict(target), 'Mein Auto ist rot.')
    action_log.cancel('alice', cancelled['confirmation']['id'])
    assert memories.load_all()[0]['text'] == 'Mein Auto ist blau.'

    stale = action_log.memory_change_request('alice', 'c', 'edit', dict(target), 'Mein Auto ist grün.')
    changed = memories.load_all()
    changed[0]['text'] = 'Mein Auto ist gelb.'
    memories.save(changed)
    with pytest.raises(HTTPException) as outdated:
        action_log.confirm('alice', stale['confirmation']['id'])
    assert outdated.value.status_code == 409
    assert memories.load_all()[0]['text'] == 'Mein Auto ist gelb.'
    with pytest.raises(HTTPException) as foreign:
        action_log.confirm('bob', stale['confirmation']['id'])
    assert foreign.value.status_code == 404


def calendar(owner, **args):
    from myai.engine.tools.calendar import do_manage_calendar

    content = json.dumps(args)

    async def call():
        return 'manage_calendar', await do_manage_calendar(content, owner=owner)

    async def run():
        return (await action_log.calendar_tool(content, owner, call()))[1]

    return asyncio.run(run())


def events(owner):
    with SessionLocal() as db:
        rows = db.query(CalendarEvent).join(CalendarCal).filter(CalendarCal.owner == owner)
        return sorted(row.summary for row in rows)


def test_calendar_changes_are_logged_and_undone_without_touching_older_events():
    created = calendar(
        'alice', action='create', summary='Zahnarzt', start='2026-12-03T10:00:00', end='2026-12-03T11:00:00'
    )
    assert created['exit_code'] == 0, created
    assert 'Im Protokoll: Termin „Zahnarzt“ angelegt' in created['response']
    again = calendar(
        'alice', action='create', summary='Zahnarzt', start='2026-12-03T10:00:00', end='2026-12-03T11:00:00'
    )
    assert 'myai_log' not in again, 'an identical existing event is not logged as new'
    calendar('alice', action='update', uid=created['uid'], summary='Zahnarzt Dr. Weiß')
    calendar('alice', action='delete', uid=created['uid'])
    assert events('alice') == []
    delete, update, create = action_log.entries('alice')
    assert delete['summary'] == 'Termin „Zahnarzt Dr. Weiß“ gelöscht'
    action_log.undo('alice', delete['id'])
    assert events('alice') == ['Zahnarzt Dr. Weiß']
    action_log.undo('alice', update['id'])
    assert events('alice') == ['Zahnarzt']
    action_log.undo('alice', create['id'])
    assert events('alice') == []
    assert action_log.entries('bob') == []


def test_undoing_a_deleted_appointment_files_it_in_its_project_again():
    from myai.base.database import Project, ProjectEvent

    def filing(uid):
        with SessionLocal() as db:
            row = db.get(ProjectEvent, uid)
            return row and (row.owner, row.project_id)

    def deleted(summary, *, filed=True):
        made = calendar(
            'alice', action='create', summary=summary, start='2026-12-09T09:00:00', end='2026-12-09T10:00:00'
        )
        if filed:
            with SessionLocal() as db:
                db.add(ProjectEvent(event_uid=made['uid'], owner='alice', project_id='umzug'))
                db.commit()
        calendar('alice', action='delete', uid=made['uid'])
        assert summary not in events('alice') and filing(made['uid']) is None
        return made['uid'], action_log.entries('alice')[0]['id']

    with SessionLocal() as db:
        db.add_all([Project(id='umzug', owner='alice', name='Umzug'), Project(id='bobs', owner='bob', name='Umzug')])
        db.commit()
    uid, entry = deleted('Besichtigung')
    action_log.undo('alice', entry)
    assert events('alice') == ['Besichtigung'] and filing(uid) == ('alice', 'umzug')
    # An appointment that was in no project comes back in none.
    loose, entry = deleted('Zahnarzt', filed=False)
    action_log.undo('alice', entry)
    assert events('alice') == ['Besichtigung', 'Zahnarzt'] and filing(loose) is None
    # The project is gone meanwhile: the appointment still comes back, without a project.
    gone, entry = deleted('Übergabe')
    with SessionLocal() as db:
        db.query(ProjectEvent).delete()
        db.delete(db.get(Project, 'umzug'))
        db.commit()
    action_log.undo('alice', entry)
    assert 'Übergabe' in events('alice') and filing(gone) is None


def test_undo_data_and_deleted_memory_text_expire(memories):
    from datetime import timedelta

    target = _memory(memories, 'alice', 'Meine alte Adresse ist Lindenweg 3.')
    request = action_log.memory_change_request('alice', 'chat-1', 'delete', dict(target))
    action_log.confirm('alice', request['confirmation']['id'])
    waiting = action_log.memory_change_request(
        'alice', 'chat-1', 'delete', dict(_memory(memories, 'alice', 'Noch da.'))
    )
    with action_log.SessionLocal.begin() as db:
        for row in db.query(PendingExternalAction):
            row.created_at -= timedelta(days=action_log.UNDO_DAYS + 1)
    listed = {entry['id']: entry for entry in action_log.entries('alice')}
    assert listed[request['confirmation']['id']]['summary'] == 'Erinnerung gelöscht'
    assert not listed[request['confirmation']['id']]['can_undo']
    assert listed[waiting['confirmation']['id']]['status'] == 'verfallen'
    assert 'details' not in listed[waiting['confirmation']['id']]
    with action_log.SessionLocal() as db:
        texts = [row.payload for row in db.query(PendingExternalAction)]
    assert texts and not any('Lindenweg' in text for text in texts)
    with pytest.raises(HTTPException):
        action_log.undo('alice', request['confirmation']['id'])


def test_protocol_rows_carry_no_chat_link_for_device_sync():
    todo('alice', action='add', title='Ohne Chatbezug', note_type='todo')
    with action_log.SessionLocal() as db:
        assert [row.session_id for row in db.query(PendingExternalAction)] == [None]


def test_created_document_is_logged_and_removed_softly_until_edited():
    from myai.base.database import Document
    from myai.api.document_helpers import add_document, document_revision

    def create(title):
        with action_log.SessionLocal.begin() as db:
            doc = add_document(
                db, owner='alice', session_id=None, title=title, content='Text', language='markdown', source='ai'
            )
            db.flush()
            return doc.id, document_revision(doc)

    doc_id, revision = create('Brief an Vermieter')
    log, line = action_log.document_created('alice', doc_id, 'Brief an Vermieter', revision)
    assert line.startswith('Im Protokoll: Dokument „Brief an Vermieter“ angelegt') and log['item'] == doc_id
    edited_id, edited_revision = create('Später bearbeitet')
    action_log.document_created('alice', edited_id, 'Später bearbeitet', edited_revision)
    with action_log.SessionLocal.begin() as db:
        db.query(Document).filter_by(id=edited_id).one().current_content = 'Von Hand geändert'
    edited, first = action_log.entries('alice')
    with pytest.raises(HTTPException) as changed:
        action_log.undo('alice', edited['id'])
    assert changed.value.status_code == 409
    action_log.undo('alice', first['id'])
    with action_log.SessionLocal() as db:
        assert db.query(Document).filter_by(id=doc_id).one().is_active is False
        assert db.query(Document).filter_by(id=edited_id).one().is_active is True


def test_a_change_interrupted_by_a_stop_is_marked_uncertain_at_start():
    entry = todo('alice', action='add', title='Unterbrochen', note_type='todo')['myai_log']['id']
    with action_log.SessionLocal.begin() as db:
        db.query(PendingExternalAction).filter_by(id=entry).one().status = 'executing'
    action_log.recover()
    [listed] = action_log.entries('alice')
    assert listed['status'] == 'unsicher' and not listed['can_undo'] and not listed['can_confirm']


def test_switched_off_area_is_neither_offered_nor_run(monkeypatch):
    from myai import context_preferences, specialists
    from myai.assistant_context import specialist_request

    prefs = {'myai_allow_calendar': False}
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: dict(prefs))
    assert context_preferences.blocked_tools('alice') == {'manage_calendar'}
    assert context_preferences.blocked_tools('') == set()
    token = specialist_request.set({'owner': 'alice', 'active': True, 'mode': 'chat'})
    try:
        allowed = specialists.allowed_tools()
    finally:
        specialist_request.reset(token)
    assert 'manage_todos' in allowed and 'manage_calendar' not in allowed


def test_a_failed_protocol_write_does_not_undo_or_fail_the_change(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(action_log, 'record', broken)
    result = todo('alice', action='add', title='Trotzdem angelegt', note_type='todo')
    assert result['exit_code'] == 0 and 'myai_log' not in result
    assert 'nicht im Protokoll vermerkt' in result['response']
    assert titles('alice') == ['Trotzdem angelegt']


def test_external_approvals_show_recipient_subject_and_event():
    import uuid as _uuid

    rows = [
        (
            'managed_mail_send',
            'send',
            'sent',
            {'snapshot': {'to': ['anna@example.test', 'ben@example.test'], 'subject': 'Termin Dienstag'}},
        ),
        ('calendar_write', 'create', 'pending', {'snapshot': {'event': {'summary': 'Elternabend'}}}),
        ('managed_mail_rule', 'rule', 'enabled', {}),
    ]
    with action_log.SessionLocal.begin() as db:
        for domain, action, status, payload in rows:
            db.add(
                PendingExternalAction(
                    id=_uuid.uuid4().hex,
                    owner='alice',
                    domain=domain,
                    action=action,
                    status=status,
                    payload=json.dumps(payload),
                )
            )
    listed = {entry['area']: entry for entry in action_log.entries('alice')}
    assert listed['managed_mail_send']['summary'] == 'Mail an anna@example.test und 1 weitere: „Termin Dienstag“'
    assert listed['managed_mail_send']['status'] == 'ausgeführt' and not listed['managed_mail_send']['can_undo']
    assert listed['calendar_write']['summary'] == 'Termin „Elternabend“ im verbundenen Kalender'
    assert (
        listed['calendar_write']['status'] == 'wartet auf deine Freigabe'
        and not listed['calendar_write']['can_confirm']
    )
    assert 'managed_mail_rule' not in listed
