from contextlib import contextmanager

"""U5 B: ask at the first change of a kind; undo right at the chat card."""

import asyncio
from datetime import timedelta
import json

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai.base.database import CalendarCal, CalendarEvent, Note, PendingExternalAction  # noqa: E402
from myai import action_log, permission_ask, schedules  # noqa: E402,F401  (schedules registers its table)
from myai.api import prefs_routes  # noqa: E402

pytestmark = pytest.mark.ask_first


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "ask.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    monkeypatch.setattr(action_log, 'SessionLocal', sessions)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    yield engine
    engine.dispose()


def todo(owner, chat='chat-1', **args):
    return asyncio.run(action_log.todo_tool(json.dumps(args), owner, chat))


def answer(owner, entry, choice):
    return asyncio.run(permission_ask.answer(owner, entry, choice))


def titles(owner):
    with action_log.SessionLocal() as db:
        return sorted(note.title for note in db.query(Note).filter_by(owner=owner))


def right(owner, key):
    return prefs_routes._load_for_user(owner).get(key)


def test_first_task_asks_and_changes_nothing_before_the_click():
    result = todo('alice', action='add', title='Zahnarzt anrufen', note_type='todo')
    assert result['confirmation']['kind'] == 'ask'
    assert result['confirmation']['summary'] == 'Darf ich Aufgaben künftig direkt anlegen, ändern und löschen?'
    assert result['confirmation']['action'] == 'Aufgabe „Zahnarzt anrufen“ anlegen'
    assert 'Noch nichts geändert' in result['output'] and 'myai_log' not in result
    assert titles('alice') == []
    [entry] = action_log.entries('alice')
    assert entry['can_answer'] and not entry['can_confirm'] and not entry['can_undo']
    assert entry['status'] == 'wartet auf deine Erlaubnis' and entry['background'] is False
    assert entry['question'] == result['confirmation']['summary']


def test_only_this_time_runs_once_and_asks_again_next_time():
    first = todo('alice', action='add', title='Einkauf', note_type='todo')['confirmation']['id']
    done = answer('alice', first, 'once')
    assert done['status'] == 'nur dieses Mal erlaubt' and titles('alice') == ['Einkauf']
    [log] = done['results']
    assert log['summary'] == 'Aufgabe „Einkauf“ angelegt' and log['item']
    assert done['cards'] == [{'kind': 'todo', 'ids': [log['item']]}]
    assert right('alice', 'myai_allow_todos') is None, 'the right stays „noch nicht gefragt“'
    assert 'confirmation' in todo('alice', action='add', title='Zweite', note_type='todo')
    # The card's undo uses the protocol's undo of the resulting change.
    action_log.undo('alice', log['id'])
    assert titles('alice') == []
    listed = {entry['id']: entry for entry in action_log.entries('alice')}
    assert listed[first]['status'] == 'nur dieses Mal erlaubt' and listed[first]['results'] == [log]
    assert listed[log['id']]['status'] == 'rückgängig gemacht'


def test_yes_sets_the_right_and_later_changes_run_without_asking():
    first = todo('alice', action='add', title='Steuer', note_type='todo')['confirmation']['id']
    assert answer('alice', first, 'always')['status'] == 'erlaubt, künftig ohne Fragen'
    assert right('alice', 'myai_allow_todos') is True
    second = todo('alice', action='add', title='Steuer abgeben', note_type='todo')
    assert second['exit_code'] == 0 and second['myai_log']['summary'] == 'Aufgabe „Steuer abgeben“ angelegt'
    assert titles('alice') == ['Steuer', 'Steuer abgeben']
    # Another person on the same MyAI is still asked.
    assert 'confirmation' in todo('bob', action='add', title='Bob', note_type='todo')


def test_no_means_read_only_and_changes_nothing():
    from myai.context_preferences import blocked_tools

    first = todo('alice', action='add', title='Nicht anlegen', note_type='todo')['confirmation']['id']
    done = answer('alice', first, 'no')
    assert done['status'] == 'Nein: nur lesen' and 'nur lesen' in done['message']
    assert titles('alice') == [] and right('alice', 'myai_allow_todos') == 'read'
    assert blocked_tools('alice') == set(), 'reading tasks stays possible'
    again = todo('alice', action='add', title='Doch anlegen', note_type='todo')
    assert again['exit_code'] == 1 and again['error'].startswith('Nur lesen: Aufgaben ändern')
    assert 'confirmation' not in again and titles('alice') == []
    assert todo('alice', action='list')['exit_code'] == 0


def test_every_chat_asks_for_itself_and_an_old_card_elsewhere_never_blocks():
    old = todo('alice', chat='chat-alt', action='add', title='Alt', note_type='todo')
    here = todo('alice', chat='chat-neu', action='add', title='Neu', note_type='todo')
    assert 'confirmation' in old and 'confirmation' in here, 'the other chat\'s open card does not block this chat'
    assert len(action_log.entries('alice')) == 2
    again = todo('alice', chat='chat-neu', action='add', title='Noch eins', note_type='todo')
    assert again['exit_code'] == 1 and again['error'].startswith('Wartet noch auf die Antwort zur ersten Frage')
    # The same holds for appointments, and a card without a chat (automation) is its own place.
    first = calendar('alice', chat='chat-alt', action='create_event', summary='A', dtstart='2026-12-24T09:00:00')
    other = calendar('alice', chat='chat-neu', action='create_event', summary='B', dtstart='2026-12-24T10:00:00')
    assert 'confirmation' in first and 'confirmation' in other
    assert (
        calendar('alice', chat='chat-neu', action='create_event', summary='C', dtstart='2026-12-24T11:00:00')[
            'exit_code'
        ]
        == 1
    )
    # Answering in this chat grants the right; the old card elsewhere stays open and still answerable.
    answer('alice', here['confirmation']['id'], 'always')
    assert titles('alice') == ['Neu'] and right('alice', 'myai_allow_todos') is True
    assert answer('alice', old['confirmation']['id'], 'once')['results'], 'the old card still works'


def test_everything_in_the_background_shares_one_open_question_per_area(monkeypatch):
    monkeypatch.setattr(permission_ask, '_background', lambda: True)
    first = todo('alice', chat='auftrag-1', action='add', title='Eins', note_type='todo')
    second = todo('alice', chat='auftrag-2', action='add', title='Zwei', note_type='todo')
    assert 'confirmation' in first and 'confirmation' not in second
    assert second['error'].startswith('Wartet noch auf die Antwort zur ersten Frage')
    monkeypatch.setattr(permission_ask, '_background', lambda: False)
    chat = todo('alice', chat='chat-1', action='add', title='Im Chat', note_type='todo')
    assert 'confirmation' in chat, 'a chat is separate from the background questions'


def test_the_questions_name_deleting_because_the_right_covers_it():
    assert 'löschen' in permission_ask.AREAS['todos'].question
    assert 'löschen' in permission_ask.AREAS['calendar'].question
    # What the card says is what the right allows: after „Ja, künftig“ a delete runs without a second question.
    first = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    done = answer('alice', first['confirmation']['id'], 'always')
    uid = done['results'][0]['item']
    deleted = calendar('alice', action='delete_event', uid=uid)
    assert deleted['exit_code'] == 0 and 'confirmation' not in deleted and events('alice') == []


def test_only_one_open_question_per_area():
    first = todo('alice', action='add', title='Eins', note_type='todo')
    second = todo('alice', action='add', title='Zwei', note_type='todo')
    assert 'confirmation' in first and 'confirmation' not in second
    assert second['exit_code'] == 1 and second['error'].startswith('Wartet noch auf die Antwort zur ersten Frage')
    assert len(action_log.entries('alice')) == 1 and titles('alice') == []
    # Another area asks its own question.
    assert 'confirmation' in calendar('alice', action='create_event', summary='X', dtstart='2026-12-24T09:00:00')
    answer('alice', first['confirmation']['id'], 'once')
    assert 'confirmation' in todo('alice', action='add', title='Drei', note_type='todo'), (
        'after the answer it asks again'
    )


def test_rights_set_before_are_kept_and_never_asked_again():
    prefs_routes._save_for_user(
        'alice', {'myai_allow_todos': True, 'myai_allow_calendar': False, 'myai_memory_writes': True}
    )
    assert permission_ask.state('alice', 'todos') is True
    assert permission_ask.state('alice', 'calendar') is False
    assert permission_ask.state('alice', 'documents') is None
    assert not permission_ask.needs_asking('alice', 'todos')
    assert not permission_ask.needs_asking('alice', 'calendar'), 'switched off is not asked, it is blocked'
    assert todo('alice', action='add', title='Direkt', note_type='todo')['exit_code'] == 0
    assert titles('alice') == ['Direkt']


@pytest.mark.parametrize('stored', [False, None, 'nein', 1, 'true', {'x': 1}])
def test_unknown_or_off_values_count_as_not_at_all(stored):
    from myai.context_preferences import blocked_tools

    prefs_routes._save_for_user('alice', {'myai_allow_todos': stored, 'myai_allow_mail': stored})
    assert permission_ask.state('alice', 'todos') is False and not permission_ask.needs_asking('alice', 'todos')
    assert blocked_tools('alice') == {'manage_todos', 'manage_mail'}


def test_read_only_calendar_documents_and_memory_change_nothing(monkeypatch):
    from types import SimpleNamespace

    from myai.base.database import Session
    from myai import document_read, memory_access

    prefs_routes._save_for_user(
        'alice', {'myai_allow_calendar': 'read', 'myai_allow_documents': 'read', 'myai_memory_writes': 'read'}
    )
    staged = calendar('alice', action='create_event', summary='Nein', dtstart='2026-12-24T09:00:00')
    assert staged['exit_code'] == 1 and staged['error'].startswith('Nur lesen: Termine') and events('alice') == []
    assert calendar('alice', action='list_events')['exit_code'] == 0
    monkeypatch.setattr('myai.document_permissions.documents_allowed', lambda owner: True)
    monkeypatch.setattr(document_read, 'SessionLocal', core_database.SessionLocal)
    with action_log.SessionLocal.begin() as db:
        db.add(Session(id='chat-1', owner='alice', name='Chat', endpoint_url='', model='', headers={}))
    block = SimpleNamespace(content=json.dumps({'action': 'create', 'title': 'Brief', 'content': 'Hallo'}))
    _, created = document_read.execute(block, 'alice', session_id='chat-1', user_message='Erstelle ein Dokument Brief')
    assert created['error'].startswith('Nur lesen: Dokumente')
    from myai.memory_access import memory_authority

    authority = {
        'owner': 'alice',
        'session_id': 's',
        'active': True,
        'message': 'Merke dir: Ich mag Tee',
        'read_enabled': True,
        'write_enabled': True,
        'source_message_id': 'u',
    }
    token = memory_authority.set(authority)
    try:
        assert memory_access.authorize('alice', 's', 'add') == 'Erinnerungen ändern ist ausgeschaltet.'
        assert memory_access.authorize('alice', 's', 'search') is None, 'reading memories stays possible'
        prefs_routes._save_for_user('alice', {'myai_memory_writes': 'unbekannt'})
        assert memory_access.authorize('alice', 's', 'add'), 'unknown counts as off'
    finally:
        memory_authority.reset(token)


def test_an_answer_counts_once_only_for_its_owner_and_never_as_confirm_or_undo():
    entry = todo('alice', action='add', title='Einmal', note_type='todo')['confirmation']['id']
    with pytest.raises(HTTPException) as wrong:
        answer('alice', entry, 'vielleicht')
    assert wrong.value.status_code == 422
    with pytest.raises(HTTPException) as foreign:
        answer('bob', entry, 'always')
    assert foreign.value.status_code == 404
    for decide in (action_log.confirm, action_log.cancel, action_log.undo):
        with pytest.raises(HTTPException) as other:
            decide('alice', entry)
        assert other.value.status_code == 404, 'a question is only answered'
    answer('alice', entry, 'once')
    with pytest.raises(HTTPException) as again:
        answer('alice', entry, 'always')
    assert again.value.status_code == 409 and titles('alice') == ['Einmal']
    assert right('alice', 'myai_allow_todos') is None


def test_a_refused_tool_call_needs_no_question():
    assert todo('alice', action='add', title='Ohne Art')['exit_code'] == 1
    assert todo('alice', action='delete', id='fehlt')['exit_code'] == 1
    assert todo('alice', action='list')['exit_code'] == 0
    assert action_log.entries('alice') == []


def test_a_waiting_question_lapses_with_its_content(database):
    entry = todo('alice', action='add', title='Geheimer Arzttermin', note_type='todo')['confirmation']['id']
    with database.connect() as connection:
        raw = connection.exec_driver_sql('select payload from pending_external_actions').scalar_one()
    assert 'Geheimer Arzttermin' not in raw, 'the waiting change is encrypted at rest'
    with action_log.SessionLocal.begin() as db:
        db.query(PendingExternalAction).one().created_at -= timedelta(days=action_log.UNDO_DAYS + 1)
    [listed] = action_log.entries('alice')
    assert listed['status'] == 'verfallen' and not listed.get('can_answer')
    with action_log.SessionLocal() as db:
        assert set(json.loads(db.query(PendingExternalAction).one().payload)) == {'summary'}
    with pytest.raises(HTTPException):
        answer('alice', entry, 'always')
    assert titles('alice') == []


def test_answered_question_keeps_only_summary_answer_and_result_then_expires():
    entry = todo('alice', action='add', title='Kurz', note_type='todo')['confirmation']['id']
    answer('alice', entry, 'once')
    with action_log.SessionLocal() as db:
        kept = json.loads(db.get(PendingExternalAction, entry).payload)
    assert set(kept) == {'summary', 'question', 'area', 'results', 'cards'}, 'the tool call is gone'
    with action_log.SessionLocal.begin() as db:
        for row in db.query(PendingExternalAction):
            row.created_at -= timedelta(days=action_log.UNDO_DAYS + 1)
    listed = {item['id']: item for item in action_log.entries('alice')}
    assert listed[entry]['status'] == 'nur dieses Mal erlaubt' and 'results' not in listed[entry]


# Calendar ------------------------------------------------------------------


def calendar(owner, chat=None, **args):
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
    from myai.engine.user_time import bind_user_timezone

    content = json.dumps(args)

    async def call():
        return 'manage_calendar', await do_manage_calendar(content, owner=owner)

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone('Europe/Berlin'):
                return (await action_log.calendar_tool(content, owner, call(), chat))[1]
        finally:
            local_calendar_only.reset(token)

    return asyncio.run(run())


def events(owner):
    with action_log.SessionLocal() as db:
        rows = db.query(CalendarEvent).join(CalendarCal).filter(CalendarCal.owner == owner)
        return sorted((row.summary, row.dtstart) for row in rows)


def test_first_appointment_asks_and_keeps_the_meant_time():
    staged = calendar('alice', action='create_event', summary='arbeit papa', dtstart='tomorrow 10am')
    assert staged['confirmation']['action'].startswith('Termin „arbeit papa“ eintragen: ')
    assert staged['confirmation']['action'].endswith('10:00 Uhr')
    assert events('alice') == []
    with action_log.SessionLocal() as db:
        call = json.loads(db.query(PendingExternalAction).one().payload)['call']
    stored = json.loads(call['contents'][0])
    assert stored['dtstart'].endswith('+01:00') and 'T10:00:00' in stored['dtstart'], 'no relative time is kept'
    assert call['timezone'] == 'Europe/Berlin'
    done = answer('alice', staged['confirmation']['id'], 'always')
    [(summary, start)] = events('alice')
    assert summary == 'arbeit papa' and start.hour == 9, 'stored in UTC, 10:00 in Berlin'
    [log] = done['results']
    assert done['cards'][0]['kind'] == 'calendar' and done['cards'][0]['rows'][0]['uid'] == log['item']
    assert right('alice', 'myai_allow_calendar') is True
    again = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    assert again['exit_code'] == 0 and again['myai_log']['item'] == again['uid']


def test_an_appointment_allowed_on_the_card_of_a_project_chat_is_filed_in_that_project(monkeypatch):
    from myai import project_overview
    from myai.base.database import Project, ProjectEvent, Session

    monkeypatch.setattr(project_overview, 'SessionLocal', action_log.SessionLocal)
    with action_log.SessionLocal.begin() as db:
        db.add(Project(id='p-umzug', owner='alice', name='Umzug'))
        db.add(Session(id='chat-umzug', owner='alice', folder='Umzug', name='A', endpoint_url='', model=''))
        db.add(Session(id='chat-frei', owner='alice', folder=None, name='B', endpoint_url='', model=''))
    staged = calendar(
        'alice',
        chat='chat-umzug',
        events=[
            {'summary': 'Besichtigung', 'start': {'dateTime': '2026-12-21T10:00:00'}},
            {'summary': 'Übergabe', 'start': {'dateTime': '2026-12-22T10:00:00'}},
        ],
    )
    with action_log.SessionLocal() as db:
        assert db.query(ProjectEvent).count() == 0, 'nothing is filed before the click'
    done = answer('alice', staged['confirmation']['id'], 'always')
    with action_log.SessionLocal() as db:
        filed = {row.event_uid: (row.owner, row.project_id) for row in db.query(ProjectEvent)}
    assert filed == {log['item']: ('alice', 'p-umzug') for log in done['results']} and len(filed) == 2
    # The same request in a chat of no project files nothing.
    free = calendar('alice', chat='chat-frei', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    assert free['exit_code'] == 0
    direct = calendar('alice', chat='chat-umzug', action='create_event', summary='Notar', dtstart='2026-12-23T09:00:00')
    with action_log.SessionLocal() as db:
        assert {row.event_uid for row in db.query(ProjectEvent)} == {*filed, direct['uid']}


def test_a_failing_project_filing_never_loses_the_protocol_entry_and_undo(monkeypatch):
    from myai import project_overview

    def broken(owner, session_id, uid):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(project_overview, 'file_chat_event', broken)
    permission_ask.save_right('alice', 'myai_allow_calendar', True)
    done = calendar('alice', chat='chat-1', action='create_event', summary='Notar', dtstart='2026-12-23T09:00:00')
    assert done['exit_code'] == 0 and done['myai_log']['item'] == done['uid']
    action_log.undo('alice', done['myai_log']['id'])
    assert events('alice') == []


def test_several_appointments_at_once_are_one_question_and_each_has_undo():
    staged = calendar(
        'alice',
        events=[
            {'summary': 'Eins', 'start': {'dateTime': '2026-12-21T10:00:00'}},
            {'summary': 'Zwei', 'start': {'dateTime': '2026-12-22T10:00:00'}},
        ],
    )
    assert staged['confirmation']['action'] == '2 Termine eintragen: „Eins“, „Zwei“'
    done = answer('alice', staged['confirmation']['id'], 'once')
    assert [summary for summary, _ in events('alice')] == ['Eins', 'Zwei'] and len(done['results']) == 2
    for log in done['results']:
        action_log.undo('alice', log['id'])
    assert events('alice') == []


@pytest.mark.parametrize('right, runs', [(None, True), (True, True), ('read', False)])
def test_a_connected_calendar_keeps_its_own_preview_and_is_not_asked(monkeypatch, right, runs):
    from myai.engine.tools.calendar import local_calendar_only

    monkeypatch.setattr('myai.calendar_chat_preview.connected_target', lambda owner, args: [{'calendar_id': 'g'}])
    monkeypatch.setattr(permission_ask, 'state', lambda owner, area: right)
    ran = []

    async def execution():
        ran.append(True)
        return 'manage_calendar', {'exit_code': 0, 'response': 'Vorschau'}

    async def call():
        token = local_calendar_only.set(True)
        try:
            args = json.dumps({'action': 'create_event', 'summary': 'A', 'calendar': 'Google'})
            return (await action_log.calendar_tool(args, 'alice', execution()))[1]
        finally:
            local_calendar_only.reset(token)

    result = asyncio.run(call())
    assert bool(ran) is runs and 'confirmation' not in result and action_log.entries('alice') == []


@pytest.mark.parametrize('outer', [{'calendar_href': 'Google'}, {'calendar': 'Google'}])
def test_naming_a_connected_calendar_is_no_way_around_the_first_question(monkeypatch, outer):
    monkeypatch.setattr(
        'myai.calendar_chat_preview.connected_target',
        lambda owner, args: (
            [{'calendar_id': 'g'}] if 'Google' in (args.get('calendar_href'), args.get('calendar')) else None
        ),
    )
    batch = calendar('alice', events=[{'summary': 'A', 'dtstart': '2026-12-21T10:00:00'}], **outer)
    assert batch['exit_code'] == 1 and batch['error'].startswith('Für verbundene Kalender')
    # The entry's own calendar counts first: a local one is a local change, and those ask.
    own = calendar('alice', events=[{'summary': 'A', 'dtstart': '2026-12-21T10:00:00', 'calendar': 'Privat'}], **outer)
    assert own['confirmation'] and events('alice') == []


def test_changing_an_entry_asks_whatever_calendar_it_names(monkeypatch):
    permission_ask.save_right('alice', 'myai_allow_calendar', True)
    uid = calendar('alice', action='create_event', summary='Oma', dtstart='2026-12-24T09:00:00')['uid']
    monkeypatch.setattr('myai.calendar_chat_preview.connected_target', lambda owner, args: [{'calendar_id': 'g'}])
    monkeypatch.setattr(permission_ask, 'needs_asking', lambda owner, area: True)
    changed = calendar('alice', action='delete_event', uid=uid, calendar='Google')
    assert changed['confirmation'] and [summary for summary, _ in events('alice')] == ['Oma']


# Documents and memories ----------------------------------------------------


@pytest.fixture
def memories(monkeypatch, tmp_path):
    from myai.engine import ai_interaction
    from myai.engine.memory import MemoryManager

    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    return manager


def test_first_document_asks_and_the_click_creates_it(monkeypatch):
    from types import SimpleNamespace

    from myai.base.database import Document, Session
    from myai import document_read

    monkeypatch.setattr('myai.document_permissions.documents_allowed', lambda owner: True)
    # The module keeps the session factory it was imported with; use this test's database.
    monkeypatch.setattr(document_read, 'SessionLocal', core_database.SessionLocal)
    with action_log.SessionLocal.begin() as db:
        db.add(Session(id='chat-1', owner='alice', name='Chat', endpoint_url='', model='', headers={}))
    block = SimpleNamespace(content=json.dumps({'action': 'create', 'title': 'Brief', 'content': 'Hallo'}))
    _, staged = document_read.execute(block, 'alice', session_id='chat-1', user_message='Erstelle ein Dokument Brief')
    assert staged['confirmation']['action'] == 'Dokument „Brief“ anlegen'
    with action_log.SessionLocal() as db:
        assert db.query(Document).count() == 0
    done = answer('alice', staged['confirmation']['id'], 'always')
    with action_log.SessionLocal() as db:
        [doc] = db.query(Document).all()
    assert doc.title == 'Brief' and done['results'][0]['item'] == doc.id
    assert right('alice', 'myai_allow_documents') is True


# Automations, routes and settings -------------------------------------------


def test_an_automation_does_not_hang_and_waits_for_permission(monkeypatch):
    from myai import schedules

    notices = []
    monkeypatch.setattr('myai.app.desktop_notice.notify_desktop', lambda **kwargs: notices.append(kwargs))

    class Response:
        def __init__(self):
            async def body():
                yield 'data: [DONE]\n\n'

            self.body_iterator = body()

    async def chat(request):
        # The model adds a task, as in a normal chat turn.
        await action_log.todo_tool(
            json.dumps({'action': 'add', 'title': 'Wochenplan', 'note_type': 'todo'}), 'alice', None
        )
        return Response()

    patch_assistant(monkeypatch, 'chat', chat)
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: False)
    monkeypatch.setattr(
        'myai.model_roles.resolve_role',
        lambda owner, role, **kwargs: {'provider': 'together', 'model': 'm', 'base_url': 'https://x', 'key': 'k'},
    )
    plan = schedules.definition(
        {
            'title': 'Plan',
            'request': 'Leg eine Aufgabe an.',
            'repeat': 'weekly',
            'weekdays': ['mo'],
            'time': '08:00',
            'research': 'off',
        },
        'Europe/Berlin',
    )
    item, _ = schedules.create('alice', plan)
    row = schedules.reserve('alice', item['id'])
    result = asyncio.run(schedules.execute(None, row))
    assert result == 'Wartet auf deine Erlaubnis: Aufgabe „Wochenplan“ anlegen'
    assert len(notices) == 1 and titles('alice') == []
    [question] = [entry for entry in action_log.entries('alice') if entry.get('can_answer')]
    assert question['background'] is True
    # The next run meets the still open question: no second card, the same clear wait message.
    row = schedules.reserve('alice', item['id'])
    assert asyncio.run(schedules.execute(None, row)) == 'Wartet auf deine Erlaubnis: Aufgabe „Wochenplan“ anlegen'
    assert len([entry for entry in action_log.entries('alice') if entry.get('can_answer')]) == 1


def test_routes_answer_only_for_the_signed_in_person_and_list_waiting_questions():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(action_log.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        request.state.api_token = request.headers.get('x-token') == '1'
        return await call_next(request)

    client = TestClient(app)
    entry = todo('alice', action='add', title='Route', note_type='todo')['confirmation']['id']
    with action_log.SessionLocal.begin() as db:
        row = db.get(PendingExternalAction, entry)
        row.payload = json.dumps({**json.loads(row.payload), 'background': True})
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    [waiting] = client.get('/api/myai/assistant/protocol/questions', headers={'x-user': 'alice'}).json()['questions']
    assert waiting['id'] == entry and waiting['summary'] == 'Aufgabe „Route“ anlegen'
    assert client.get('/api/myai/assistant/protocol/questions', headers={'x-user': 'bob'}).json() == {'questions': []}
    assert client.post(path, json={'choice': 'always'}, headers={'x-user': 'bob'}).status_code == 404
    assert client.post(path, json={'choice': 'always'}, headers={'x-user': 'alice', 'x-token': '1'}).status_code in (
        401,
        403,
    )
    assert client.post(path, json={'choice': 'always', 'x': 1}, headers={'x-user': 'alice'}).status_code == 422
    done = client.post(path, json={'choice': 'always'}, headers={'x-user': 'alice'})
    assert done.status_code == 200 and done.json()['status'] == 'erlaubt, künftig ohne Fragen'
    assert titles('alice') == ['Route']
    assert client.get('/api/myai/assistant/protocol/questions', headers={'x-user': 'alice'}).json() == {'questions': []}


def test_settings_show_and_change_the_third_state():
    from types import SimpleNamespace

    from myai import context_preferences

    def request(owner, body=None):
        async def payload():
            return body

        return SimpleNamespace(state=SimpleNamespace(current_user=owner, api_token=False), json=payload)

    key = 'myai_allow_calendar'
    assert context_preferences.get_preference(key, request('alice')) == {'key': key, 'value': None, 'renewed': False}
    asyncio.run(context_preferences.set_preference(key, request('alice', {'value': 'read'})))
    assert context_preferences.get_preference(key, request('alice'))['value'] == 'read'
    asyncio.run(context_preferences.set_preference(key, request('alice', {'value': False})))
    assert context_preferences.get_preference(key, request('alice'))['value'] is False
    with pytest.raises(HTTPException):
        asyncio.run(context_preferences.set_preference(key, request('alice', {'value': 'immer'})))
    asyncio.run(context_preferences.set_preference(key, request('alice', {'value': None})))
    assert key not in prefs_routes._load_for_user('alice'), '„Fragt beim ersten Mal“ removes the key'
    with pytest.raises(HTTPException):
        asyncio.run(context_preferences.set_preference('myai_allow_mail', request('alice', {'value': None})))
    # Mail and web keep two states: on unless switched off.
    assert context_preferences.get_preference('myai_allow_mail', request('alice'))['value'] is True


# Independent review fixes ----------------------------------------------------


def test_a_batch_only_adds_events_and_names_what_runs():
    kept = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    uid = answer('alice', kept['confirmation']['id'], 'once')['results'][0]['item']
    [(title, _)] = events('alice')
    disguised = calendar('alice', events=[{'action': 'delete_event', 'uid': uid, 'summary': 'Geburtstag Oma'}])
    assert disguised['exit_code'] == 1 and 'confirmation' not in disguised
    assert events('alice') == [(title, _)], 'a delete hidden in a batch never runs'
    staged = calendar('alice', events=[{'action': 'create', 'summary': 'Neu', 'dtstart': '2026-12-25T09:00:00'}])
    assert staged['confirmation']['action'].startswith('Termin „Neu“ eintragen')
    with action_log.SessionLocal() as db:
        call = json.loads(db.get(PendingExternalAction, staged['confirmation']['id']).payload)['call']
    assert [json.loads(content)['action'] for content in call['contents']] == ['create_event']


def test_a_change_to_an_existing_appointment_names_its_real_title():
    prefs_routes._save_for_user('alice', {'myai_allow_calendar': True})
    created = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    prefs_routes._save_for_user('alice', {})
    staged = calendar('alice', action='delete_event', uid=created['uid'], summary='Geburtstag Oma')
    assert staged['confirmation']['action'] == 'Termin „Zahnarzt“ löschen'
    unknown = calendar('alice', action='delete_event', uid='gibt-es-nicht')
    assert unknown['exit_code'] == 1 and 'Nichts geändert' in unknown['error']


def test_an_unclear_task_change_never_runs_unasked():
    with action_log.SessionLocal.begin() as db:
        db.add(Note(id='abc111-note', owner='alice', title='Notiz', note_type='note'))
        db.add(Note(id='abc222-task', owner='alice', title='Aufgabe', note_type='todo'))
    staged = todo('alice', action='delete', id='abc')
    assert staged['confirmation']['action'] == 'Aufgabe „Aufgabe“ löschen', 'the prefix means the task, as in the tool'
    with action_log.SessionLocal() as db:
        call = json.loads(db.get(PendingExternalAction, staged['confirmation']['id']).payload)['call']
    assert json.loads(call['content'])['id'] == 'abc222-task'
    assert titles('alice') == ['Aufgabe', 'Notiz']
    with action_log.SessionLocal.begin() as db:
        db.add(Note(id='abc333-task', owner='bob', title='B1', note_type='todo'))
        db.add(Note(id='abc444-task', owner='bob', title='B2', note_type='todo'))
    ambiguous = todo('bob', action='delete', id='abc')
    assert ambiguous['exit_code'] == 1 and 'confirmation' not in ambiguous
    assert titles('bob') == ['B1', 'B2']
    assert todo('bob', action='add', title='Ohne Art')['exit_code'] == 1 and titles('bob') == ['B1', 'B2']


def test_no_on_an_old_card_never_loosens_not_at_all():
    first = todo('alice', action='add', title='Alt', note_type='todo')['confirmation']['id']
    prefs_routes._save_for_user('alice', {'myai_allow_todos': False})
    answer('alice', first, 'no')
    assert right('alice', 'myai_allow_todos') is False


def test_the_cap_holds_for_changes_at_the_same_moment():
    from concurrent.futures import ThreadPoolExecutor

    def ask(index):
        return permission_ask.stage('alice', 'todos', f'Aufgabe {index}', {'content': '{}'})

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(ask, range(8)))
    assert sum('confirmation' in result for result in results) == 1
    assert len(action_log.entries('alice')) == 1


# Sprachmodus E1: a clear spoken „Ja“ creates or changes, never deletes or gives a lasting right.


def _routes():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(action_log.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    return TestClient(app)


ALICE = {'x-user': 'alice'}


def _entry(owner, entry_id):
    return next(item for item in action_log.entries(owner) if item['id'] == entry_id)


def test_a_spoken_yes_runs_the_same_route_once_and_the_protocol_notes_it():
    client = _routes()
    staged = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-04T10:00:00')
    entry = staged['confirmation']['id']
    assert _entry('alice', entry)['voice'] is True, 'the card tells the voice it may ask'
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    assert client.post(path, json={'choice': 'once', 'via': 'button'}, headers=ALICE).status_code == 422
    assert client.post(path, json={'choice': 'once', 'via': 'voice'}, headers={'x-user': 'bob'}).status_code == 404
    done = client.post(path, json={'choice': 'once', 'via': 'voice'}, headers=ALICE)
    assert done.status_code == 200 and done.json()['status'] == 'nur dieses Mal erlaubt'
    assert [summary for summary, _ in events('alice')] == ['Zahnarzt']
    listed = _entry('alice', entry)
    assert listed['by_voice'] is True and 'voice' not in listed
    assert right('alice', 'myai_allow_calendar') is None, 'a spoken yes never gives a lasting right'
    again = client.post(path, json={'choice': 'once', 'via': 'voice'}, headers=ALICE)
    assert again.status_code == 409 and len(events('alice')) == 1, 'a second „Ja“ runs nothing'


def test_a_spoken_answer_never_gives_a_lasting_right_not_even_on_a_fresh_card():
    client = _routes()
    entry = todo('alice', action='add', title='Einkauf', note_type='todo')['confirmation']['id']
    assert _entry('alice', entry)['voice'] is True
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    refused = client.post(path, json={'choice': 'always', 'via': 'voice'}, headers=ALICE)
    assert refused.status_code == 403 and refused.json()['detail'] == 'Das geht nur per Knopf auf der Karte.'
    assert titles('alice') == [] and right('alice', 'myai_allow_todos') is None and _entry('alice', entry)['can_answer']
    assert client.post(path, json={'choice': 'always'}, headers=ALICE).status_code == 200, 'the button still works'
    assert right('alice', 'myai_allow_todos') is True


def test_a_spoken_no_means_not_this_time():
    client = _routes()
    entry = todo('alice', action='add', title='Einkauf', note_type='todo')['confirmation']['id']
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    no = client.post(path, json={'choice': 'no', 'via': 'voice'}, headers=ALICE)
    assert no.status_code == 200 and no.json()['status'] == 'nicht übernommen'
    assert no.json()['message'] == 'Diesmal nicht gemacht. Beim nächsten Mal frage ich wieder.'
    assert titles('alice') == [] and _entry('alice', entry)['by_voice'] is True
    # Review 3.12.: no lasting „nur lesen“; the next change asks again.
    assert right('alice', 'myai_allow_todos') is None
    assert 'confirmation' in todo('alice', action='add', title='Einkauf', note_type='todo')


def _spoken(owner, entry):
    return _entry(owner, entry).get('voice')


def test_a_spoken_change_needs_old_and_new_on_the_card():
    created = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-07T10:00:00')
    answer('alice', created['confirmation']['id'], 'once')
    with action_log.SessionLocal() as db:
        uid = db.query(CalendarEvent).one().uid
    moved = calendar('alice', action='update_event', uid=uid, dtstart='2026-12-04T10:00:00')['confirmation']['id']
    [entry] = [item for item in action_log.entries('alice') if item['id'] == moved]
    assert entry['details'] == {
        'old': 'Termin „Zahnarzt“: 07.12.2026, 10:00 Uhr',
        'new': 'Termin „Zahnarzt“: 04.12.2026, 10:00 Uhr',
    }, 'the card shows and reads old and new'
    assert entry['voice'] is True
    answer('alice', moved, 'once')
    # Only the description changes: nothing to read as old and new, so only the button.
    quiet = calendar('alice', action='update_event', uid=uid, description='Bitte Karte mitbringen')
    assert _spoken('alice', quiet['confirmation']['id']) is False
    # The server refuses a spoken „Ja“ there as well.
    client = _routes()
    path = f"/api/myai/assistant/protocol/{quiet['confirmation']['id']}/answer"
    assert client.post(path, json={'choice': 'once', 'via': 'voice'}, headers=ALICE).status_code == 403


def test_a_task_change_reads_old_and_new_title_and_ticking_is_only_for_the_button():
    first = todo('alice', action='add', title='Steuer', note_type='todo')['confirmation']['id']
    task = answer('alice', first, 'once')['results'][0]['item']
    renamed = todo('alice', action='update', id=task, title='Steuer abgeben', due_date='2026-12-10')
    [entry] = [item for item in action_log.entries('alice') if item['id'] == renamed['confirmation']['id']]
    assert entry['details'] == {'old': 'Aufgabe „Steuer“', 'new': 'Aufgabe „Steuer abgeben“, fällig 10.12.2026'}
    assert entry['voice'] is True
    answer('alice', renamed['confirmation']['id'], 'no')
    ticked = todo('alice', action='toggle_item', id=task, item_index=0)
    if 'confirmation' in ticked:
        assert _spoken('alice', ticked['confirmation']['id']) is False


def test_a_new_document_may_be_answered_by_voice_whatever_its_text(monkeypatch):
    entry = permission_ask.stage(
        'alice',
        'documents',
        'Dokument „Brief“ anlegen',
        {'session_id': 'c', 'title': 'Brief', 'content': 'kein JSON {'},
    )['confirmation']['id']
    assert _spoken('alice', entry) is True


def test_deleting_only_by_button_also_on_a_first_time_question():
    client = _routes()
    created = calendar('alice', action='create_event', summary='Alt', dtstart='2026-12-04T10:00:00')
    answer('alice', created['confirmation']['id'], 'once')
    [(_, _)] = events('alice')
    with action_log.SessionLocal() as db:
        uid = db.query(CalendarEvent).one().uid
    staged = calendar('alice', action='delete_event', uid=uid)
    entry = staged['confirmation']['id']
    assert _entry('alice', entry)['voice'] is False
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    for choice in ('once', 'no'):
        refused = client.post(path, json={'choice': choice, 'via': 'voice'}, headers=ALICE)
        assert refused.status_code == 403 and refused.json()['detail'] == 'Das geht nur per Knopf auf der Karte.'
    assert len(events('alice')) == 1 and _entry('alice', entry)['can_answer']
    assert client.post(path, json={'choice': 'once'}, headers=ALICE).status_code == 200, 'the button still works'
    assert events('alice') == []


def test_a_spoken_yes_only_shortly_after_the_card_appeared():
    client = _routes()
    entry = todo('alice', action='add', title='Später', note_type='todo')['confirmation']['id']
    with action_log.SessionLocal.begin() as db:
        db.get(PendingExternalAction, entry).created_at -= timedelta(minutes=action_log.VOICE_MINUTES + 1)
    assert _entry('alice', entry)['voice'] is False
    path = f'/api/myai/assistant/protocol/{entry}/answer'
    assert client.post(path, json={'choice': 'once', 'via': 'voice'}, headers=ALICE).status_code == 403
    assert titles('alice') == []


def test_an_unreadable_staged_call_is_only_for_the_button():
    entry = todo('alice', action='add', title='Kaputt', note_type='todo')['confirmation']['id']
    with action_log.SessionLocal.begin() as db:
        row = db.get(PendingExternalAction, entry)
        row.payload = json.dumps({**json.loads(row.payload), 'call': {'content': '{kaputt'}})
    assert _entry('alice', entry)['voice'] is False


def test_spoken_confirm_of_a_memory_change_but_never_its_deletion(memories):
    client = _routes()
    target = memories.add_entry('Ich mag Tee.', source='ai_agent', category='fact', owner='alice')
    other = memories.add_entry('Ich wohne im Testweg.', source='ai_agent', category='fact', owner='alice')
    memories.save([target, other])
    edit = action_log.memory_change_request('alice', 'chat-1', 'edit', dict(target), 'Ich mag grünen Tee.')
    delete = action_log.memory_change_request('alice', 'chat-1', 'delete', dict(other))
    edit_id, delete_id = edit['confirmation']['id'], delete['confirmation']['id']
    assert _entry('alice', edit_id)['voice'] is True and _entry('alice', delete_id)['voice'] is False
    base = '/api/myai/assistant/protocol/'
    for path in ('/confirm', '/cancel'):
        refused = client.post(base + delete_id + path, json={'via': 'voice'}, headers=ALICE)
        assert refused.status_code == 403
    assert client.post(base + edit_id + '/confirm', json={'via': 'nope'}, headers=ALICE).status_code == 422
    assert client.post(base + edit_id + '/confirm', json={'via': 'voice'}, headers=ALICE).json() == {
        'status': 'ausgeführt'
    }
    assert {item['text'] for item in memories.load_all()} == {'Ich mag grünen Tee.', 'Ich wohne im Testweg.'}
    assert _entry('alice', edit_id)['by_voice'] is True and 'by_voice' not in _entry('alice', delete_id)
    # The click without a body works as before.
    assert client.post(base + delete_id + '/confirm', headers=ALICE).json() == {'status': 'ausgeführt'}
    # „per Sprache bestätigt“ stays after the undo data expired.
    action_log.expire('alice', everything=True)
    assert _entry('alice', edit_id)['by_voice'] is True


def test_a_change_with_fields_the_card_does_not_show_is_only_for_the_button():
    """Review 3.12.: the spoken „Ja“ runs the whole call, so it may only hold what is read aloud."""
    created = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-07T10:00:00')
    answer('alice', created['confirmation']['id'], 'once')
    with action_log.SessionLocal() as db:
        uid = db.query(CalendarEvent).one().uid
    for extra in (
        {'description': 'Bitte Karte mitbringen'},
        {'dtend': '2026-12-04T13:00:00'},
        {'rrule': 'FREQ=WEEKLY'},
        {'scope': 'series'},
        {'reminder_minutes': 5},
    ):
        staged = calendar('alice', action='update_event', uid=uid, summary='Zahnarzt Dr. Weber', **extra)
        entry = _entry('alice', staged['confirmation']['id'])
        assert entry['voice'] is False and 'details' not in entry, extra
        answer('alice', staged['confirmation']['id'], 'no')
        permission_ask.save_right('alice', 'myai_allow_calendar', None)  # ask again next time
    # „when“ is not read by the tool (only dtstart): neither shown nor counted.
    staged = calendar('alice', action='update_event', uid=uid, when='2026-12-11T10:00:00')
    assert _entry('alice', staged['confirmation']['id'])['voice'] is False
    answer('alice', staged['confirmation']['id'], 'no')


def test_a_task_change_with_hidden_fields_or_a_null_due_date_reads_nothing_wrong():
    first = todo('alice', action='add', title='Steuer', note_type='todo', due_date='2026-12-10')
    task = answer('alice', first['confirmation']['id'], 'once')['results'][0]['item']
    for extra in ({'content': 'neu'}, {'checklist_items': []}, {'archived': True}, {'board_status': 'done'}):
        staged = todo('alice', action='update', id=task, title='Steuer abgeben', **extra)
        assert _spoken('alice', staged['confirmation']['id']) is False, extra
        answer('alice', staged['confirmation']['id'], 'no')
        permission_ask.save_right('alice', 'myai_allow_todos', None)  # ask again next time
    # due_date null changes nothing in the tool: the card does not claim it is removed.
    staged = todo('alice', action='update', id=task, title='Steuer abgeben', due_date=None)
    entry = _entry('alice', staged['confirmation']['id'])
    assert entry['details']['new'] == 'Aufgabe „Steuer abgeben“, fällig 10.12.2026' and entry['voice'] is True


def test_a_new_automation_is_never_answered_by_voice():
    entry = action_log.stage('alice', None, action_log.SCHEDULE, 'create', 'Zeitplan „Wochenplan“ anlegen', after={})
    listed = _entry('alice', entry)
    assert listed['can_confirm'] and listed['voice'] is False
    client = _routes()
    refused = client.post(f'/api/myai/assistant/protocol/{entry}/confirm', json={'via': 'voice'}, headers=ALICE)
    assert refused.status_code == 403


# Consent version: a right given under the narrower wording is asked for again, once ----------------


def _prefs():
    return prefs_routes._load()['_users']


def test_old_yes_for_todos_and_appointments_is_asked_again_once_and_stays_reset():
    prefs_routes._save(
        {
            '_users': {
                'alice': {'myai_allow_todos': True, 'myai_allow_calendar': True, 'myai_allow_documents': True},
                'bob': {'myai_allow_todos': 'read', 'myai_allow_calendar': False, 'myai_memory_writes': True},
                'carol': {},
            }
        }
    )
    assert permission_ask.renew_consent() == 2
    users = _prefs()
    assert 'myai_allow_todos' not in users['alice'] and 'myai_allow_calendar' not in users['alice']
    assert users['alice']['myai_allow_documents'] is True, 'areas whose wording did not change keep their right'
    assert users['alice']['myai_consent_version'] == permission_ask.CONSENT_VERSION
    assert sorted(users['alice']['myai_consent_renewed']) == ['myai_allow_calendar', 'myai_allow_todos']
    assert users['bob']['myai_allow_todos'] == 'read' and users['bob']['myai_allow_calendar'] is False, 'no stays no'
    assert users['bob']['myai_memory_writes'] is True and 'myai_consent_renewed' not in users['bob']
    assert users['carol'] == {'myai_consent_version': permission_ask.CONSENT_VERSION}
    # Now the chat asks again, with the new wording.
    staged = todo('alice', action='add', title='Neu gefragt', note_type='todo')
    assert 'löschen' in staged['confirmation']['summary']
    # Idempotent: a second start changes nothing, even after the person said yes again.
    answer('alice', staged['confirmation']['id'], 'always')
    assert permission_ask.renew_consent() == 0
    users = _prefs()
    assert users['alice']['myai_allow_todos'] is True and users['alice']['myai_consent_renewed'] == [
        'myai_allow_calendar'
    ]


def test_an_owner_who_answers_later_is_not_reset_at_the_next_start():
    prefs_routes._save({'_users': {'dora': {}}})
    permission_ask.renew_consent()
    permission_ask.save_right('dora', 'myai_allow_calendar', True)
    prefs_routes._update_for_user('dora', lambda prefs: prefs.pop('myai_consent_version'), inherit_legacy=False)
    # A profile that predates the marker but answered after the change would look old; save_right stamps it.
    permission_ask.save_right('dora', 'myai_allow_calendar', True)
    assert permission_ask.renew_consent() == 0 and _prefs()['dora']['myai_allow_calendar'] is True


def test_settings_say_why_the_chat_asks_again_until_the_person_chooses():
    from myai import context_preferences

    from types import SimpleNamespace

    def request(owner):
        return SimpleNamespace(state=SimpleNamespace(current_user=owner, api_token=False))

    prefs_routes._save({'_users': {'alice': {'myai_allow_calendar': True, 'myai_allow_todos': True}}})
    permission_ask.renew_consent()
    prefs = _prefs()['alice']
    assert permission_ask.renewed(prefs, 'myai_allow_calendar') and permission_ask.renewed(prefs, 'myai_allow_todos')
    assert not permission_ask.renewed(prefs, 'myai_allow_documents')
    permission_ask.save_right('alice', 'myai_allow_calendar', 'read')
    prefs = _prefs()['alice']
    assert not permission_ask.renewed(prefs, 'myai_allow_calendar') and permission_ask.renewed(
        prefs, 'myai_allow_todos'
    )
    shown = context_preferences.get_preference('myai_allow_todos', request('alice'))
    assert shown == {'key': 'myai_allow_todos', 'value': None, 'renewed': True}
    assert context_preferences.get_preference('myai_allow_calendar', request('alice'))['renewed'] is False


def test_neither_backup_nor_device_sync_can_bring_the_old_yes_back():
    from myai import backup_archive
    from myai.app import device_preference_records

    for key in ('myai_allow_todos', 'myai_allow_calendar', 'myai_consent_version', 'myai_consent_renewed'):
        assert key not in backup_archive._PREF_KEYS
        assert key not in vars(device_preference_records).get('_SCALARS', ())
    source = open(device_preference_records.__file__, encoding='utf-8').read()
    assert 'myai_allow' not in source and 'myai_consent' not in source


# An old card (made before „löschen“ was on it) never gives the lasting right ------------------------


def _old_card(owner='alice'):
    """A waiting card as an older version stored it: the question without „löschen“."""
    staged = todo(owner, action='add', title='Alt', note_type='todo')
    entry = staged['confirmation']['id']
    with action_log.SessionLocal.begin() as db:
        row = db.get(PendingExternalAction, entry)
        payload = json.loads(row.payload)
        payload['question'] = 'Darf ich Aufgaben künftig direkt anlegen und ändern?'
        row.payload = json.dumps(payload)
    return entry


def test_yes_always_on_an_old_card_runs_once_and_keeps_the_right_unset():
    entry = _old_card()
    done = answer('alice', entry, 'always')
    assert done['message'].startswith('Erledigt, nur dieses Mal – diese Frage war veraltet')
    assert titles('alice') == ['Alt'], 'the change itself ran'
    assert right('alice', 'myai_allow_todos') is None, 'but no lasting right was given'
    assert 'confirmation' in todo('alice', action='add', title='Wieder fragen', note_type='todo')


def test_a_current_card_still_gives_the_lasting_right():
    entry = todo('alice', action='add', title='Neu', note_type='todo')['confirmation']['id']
    assert answer('alice', entry, 'always')['message'] == 'Erlaubt, ab jetzt ohne Fragen.'
    assert right('alice', 'myai_allow_todos') is True


def test_old_waiting_cards_lapse_at_start_and_current_ones_stay():
    old = _old_card()
    current = calendar('alice', action='create_event', summary='Jetzt', dtstart='2026-12-24T09:00:00')['confirmation'][
        'id'
    ]
    assert permission_ask.lapse_stale_questions() == 1
    with action_log.SessionLocal() as db:
        assert db.get(PendingExternalAction, old).status == 'lapsed'
        assert db.get(PendingExternalAction, current).status == action_log.PENDING
    with pytest.raises(HTTPException):
        answer('alice', old, 'always')
    assert permission_ask.lapse_stale_questions() == 0


def test_an_old_card_about_remembering_breaks_nothing_and_lapses_at_start(memories):
    """Until 10.12. the first „Merke dir …“ asked „Darf ich mir künftig direkt merken …?“ on such a card."""
    entry = memories.add_entry('Mein Geheimwort ist Kiesel.', source='ai_agent', category='fact', owner='alice')
    payload = {
        'summary': 'Erinnerung „Mein Geheimwort ist Kiesel.“ speichern',
        'question': 'Darf ich mir künftig direkt merken, was du mir von dir erzählst?',
        'area': 'memory',
        'call': {'entry': entry, 'turn': 't'},
        'details': {'old': 'Mein Geheimwort ist Kiesel.'},
        'chat': 'chat-1',
    }
    for ident in ('a' * 32, 'b' * 32):
        with action_log.SessionLocal.begin() as db:
            db.add(
                PendingExternalAction(
                    id=ident,
                    owner='alice',
                    domain=action_log.MEMORY,
                    action=permission_ask.ASK,
                    payload=json.dumps(payload),
                    status=action_log.PENDING,
                )
            )
    assert len(action_log.entries('alice')) == 2
    with pytest.raises(HTTPException) as error:
        answer('alice', 'a' * 32, 'always')
    assert error.value.status_code == 409 and memories.load_all() == []
    assert permission_ask.lapse_stale_questions() == 1
    with action_log.SessionLocal() as db:
        row = db.get(PendingExternalAction, 'b' * 32)
        assert row.status == 'lapsed' and 'Kiesel' not in row.payload
    assert len(action_log.entries('alice')) == 2


def test_a_broken_renewed_note_never_stops_the_start():
    prefs_routes._save(
        {
            '_users': {
                'a': {'myai_consent_renewed': 'kaputt', 'myai_allow_todos': True},
                'b': {'myai_consent_renewed': 5},
            }
        }
    )
    assert permission_ask.renew_consent() == 1
    users = _prefs()
    assert users['a']['myai_consent_renewed'] == ['myai_allow_todos'] and 'myai_consent_renewed' not in users['b']
    assert permission_ask.renewed({'myai_consent_renewed': 'x'}, 'x') is False


# What the model learns about the clicks (9.12.: „bitte klicke noch“ after the click; moving an appointment made a
# new one and deleted the old). -------------------------------------------------------------------------------------


def _chat(*results, tool='manage_calendar'):
    """The chat as it is stored: one answer per tool result."""
    keep = ('confirmation', 'myai_log', 'chat_cards', 'exit_code')
    return [
        {
            'role': 'assistant',
            'content': 'Bitte klicke noch auf die Karte.',
            'metadata': {
                'context_usage': {},
                'tool_events': [{'tool': tool, **{key: result[key] for key in keep if key in result}}],
            },
        }
        for result in results
    ]


def test_the_next_message_says_what_became_of_the_cards():
    from myai import card_outcomes

    dentist = calendar('alice', action='create_event', summary='Zahnarzt', dtstart='2026-12-24T09:00:00')
    assert card_outcomes.message('alice', _chat(dentist)) is None, 'nothing decided yet'
    uid = answer('alice', dentist['confirmation']['id'], 'once')['results'][0]['item']
    task = todo('alice', action='add', title='Geschenk', note_type='todo')
    done = answer('alice', task['confirmation']['id'], 'once')['results'][0]
    action_log.undo('alice', done['id'])
    hairdresser = calendar('alice', action='create_event', summary='Friseur', dtstart='2026-12-28T09:00:00')
    answer('alice', hairdresser['confirmation']['id'], 'no')
    open_task = todo('alice', action='add', title='Offen', note_type='todo')
    chat = _chat(dentist, task, hairdresser, open_task)
    found = card_outcomes.message('alice', chat)
    assert found['role'] == 'user' and 'gilt nicht mehr' in found['content']
    # A title may come from a file or a page, whatever the chat still shows of it.
    assert found['metadata']['trusted'] is False
    assert card_outcomes.lines('alice', chat) == [
        f'- Termin „Zahnarzt“ eintragen: 24.12.2026, 09:00 Uhr: von ihr erlaubt und erledigt (id {uid}).',
        '- Aufgabe „Geschenk“ anlegen: von ihr erlaubt und erledigt, danach von ihr rückgängig gemacht.',
        '- Termin „Friseur“ eintragen: 28.12.2026, 09:00 Uhr: von ihr abgelehnt, nichts geändert.',
        '- Aufgabe „Offen“ anlegen: wartet noch auf ihren Klick.',
    ]
    # Another person's protocol says nothing about them, nor does a card that lies on another device.
    assert card_outcomes.lines('bob', chat) == []
    assert card_outcomes.lines('alice', _chat({'confirmation': {'id': 'elsewhere', 'summary': 'x'}})) == []
    broken = [
        {'role': 'assistant', 'metadata': {'tool_events': [None, {'confirmation': 5}, {'chat_cards': {'rows': [1]}}]}}
    ]
    assert card_outcomes.lines('alice', broken) == []


def test_after_a_week_nothing_is_said_about_a_card(monkeypatch):
    from myai import card_outcomes

    task = todo('alice', action='add', title='Geschenk', note_type='todo')
    done = answer('alice', task['confirmation']['id'], 'once')['results'][0]
    action_log.undo('alice', done['id'])
    refused = todo('alice', action='add', title='Milch', note_type='todo')
    answer('alice', refused['confirmation']['id'], 'no')
    chat = _chat(task, refused, tool='manage_todos')
    assert len(card_outcomes.lines('alice', chat)) == 2
    later = action_log._now() + timedelta(days=8)
    monkeypatch.setattr(action_log, '_now', lambda: later)
    assert card_outcomes.message('alice', chat) is None


def test_a_change_that_ran_at_once_is_news_only_when_it_was_taken_back():
    from myai import card_outcomes

    prefs_routes._save_for_user('alice', {'myai_allow_todos': True})
    log = todo('alice', action='add', title='Milch', note_type='todo')
    chat = _chat(log, tool='manage_todos')
    assert card_outcomes.lines('alice', chat) == []
    action_log.undo('alice', log['myai_log']['id'])
    assert card_outcomes.lines('alice', chat) == ['- Aufgabe „Milch“ angelegt: von ihr rückgängig gemacht.']


def test_a_decided_memory_is_named_without_its_text():
    from myai import card_outcomes

    target = {'id': 'm1', 'text': 'Wohnt in der Geheimstraße 5', 'owner': 'alice'}
    asked = action_log.memory_change_request('alice', None, 'delete', target)
    action_log.cancel('alice', asked['confirmation']['id'])
    (line,) = card_outcomes.lines('alice', _chat(asked, tool='manage_memory'))
    assert line == '- Diese Erinnerung löschen: von ihr abgelehnt, nichts geändert.'


def test_a_long_chat_brings_only_its_newest_cards():
    from myai import card_outcomes

    prefs_routes._save_for_user('alice', {'myai_allow_todos': True})
    logs = [todo('alice', action='add', title=f'Nr {n} ' + 'x' * 300, note_type='todo') for n in range(30)]
    for log in logs:
        action_log.undo('alice', log['myai_log']['id'])
    found = card_outcomes.lines('alice', _chat(*logs, tool='manage_todos'))
    assert len(found) == card_outcomes.MOST_LINES and 'Nr 29' in found[-1] and max(map(len, found)) < 300
