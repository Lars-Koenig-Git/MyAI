"""Runs of automations: reserved once, written only while they are the automation's own, ended honestly."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import time
from types import SimpleNamespace
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from assistant_patch import patch_assistant
from test_schedules import FakeResponse, LOOKED, answering, counted, database, due_run, future, plan, run_once  # noqa: F401
import myai.base.database as core_database
from myai import context_preferences, mail_followup, run_states, schedule_runs, schedules
from myai.app import desktop_notice
from myai.base.database import ChatMessage, Document, EmailAccount, PendingExternalAction, Session
from myai.schedule_runs import ScheduleRun
from myai.schedules import Schedule

BOX = 'mail-' + '1' * 64
NOTIFY = desktop_notice.notify_desktop  # the real one, before the fixture's stand-in


def shown(schedule_id=None, owner='alice'):
    items = schedules.list_schedules(owner)
    return items[0] if schedule_id is None else next(item for item in items if item['id'] == schedule_id)


def runs(**values):
    with core_database.SessionLocal() as db:
        return db.query(ScheduleRun).filter_by(**values).order_by(ScheduleRun.created_at).all()


def documents():
    with core_database.SessionLocal() as db:
        return [doc.current_content for doc in db.query(Document).order_by(Document.created_at)]


def put(schedule_id, **values):
    with core_database.SessionLocal() as db:
        row = db.get(Schedule, schedule_id)
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()


def crash(run_id, *, step, state=run_states.RUNNING, **values):
    """As the database looks after MyAI ended in the middle of this run."""
    with core_database.SessionLocal() as db:
        run = db.get(ScheduleRun, run_id)
        run.state, run.step, run.holder, run.attempts = state, step, 'an earlier start', 1
        for key, value in values.items():
            setattr(run, key, value)
        db.commit()


def message(text, steps=(), **meta):
    message_id, session_id = str(uuid.uuid4()), str(uuid.uuid4())
    with core_database.SessionLocal() as db:
        db.add(Session(id=session_id, owner='alice', name='Auto', endpoint_url='', model='', headers={}))
        db.flush()
        meta = json.dumps({'tool_events': list(steps), **meta})
        db.add(ChatMessage(id=message_id, session_id=session_id, role='assistant', content=text, meta_data=meta))
        db.commit()
    return session_id, message_id


# A1: only the automation the run was reserved for gets its result -----------------


@pytest.mark.parametrize('change', ['edit', 'delete', 'instruction', 'undo'])
def test_a_changed_or_deleted_automation_gets_no_old_result(monkeypatch, database, change):
    item, snapshot = schedules.create('alice', plan(title='Preise', output='replace'))
    real = schedules._judge

    def meanwhile(*args):
        if change == 'edit':
            schedules.edit('alice', item['id'], plan(title='Preise', output='replace', request='Etwas anderes?'))
        elif change == 'delete':
            schedules.delete('alice', item['id'])
        elif change == 'instruction':
            schedules.change_instruction('alice', item['id'], 'Kürzer.', '')
        else:
            with core_database.SessionLocal() as db:
                schedules.replace(db, 'alice', item['id'], snapshot, {**snapshot, 'title': 'Alt'})
                db.commit()
        return real(*args)

    answering(monkeypatch, ['Veralteter Stand', 'Neuer Stand'])
    monkeypatch.setattr(schedules, '_judge', meanwhile)
    asyncio.run(schedules._guarded(None, due_run(item['id'])))
    assert documents() == [] and database == []
    if change == 'delete':
        assert schedules.list_schedules('alice') == [] and runs() == []
        return
    left = shown()
    assert left['document_id'] is None and left['last_state'] is None and not left['running']
    # The automation as it is now runs as usual.
    monkeypatch.setattr(schedules, '_judge', real)
    assert run_once(item['id']).startswith('Erledigt, im Dokument')
    [content] = documents()
    assert 'Neuer Stand' in content and 'Veralteter' not in content


def test_an_edit_without_a_change_keeps_the_run(monkeypatch):
    item, _ = schedules.create('alice', plan())
    schedules.reserve('alice', item['id'])
    assert schedules.edit('alice', item['id'], plan())['stopped_run'] is False
    assert shown()['running'] and schedules.edit('alice', item['id'], plan(time='09:00'))['stopped_run'] is True


# A2: stopping a run and switching off the automation ---------------------------------


def held_chat(monkeypatch, entered, steps=()):
    """A chat turn that has begun (and maybe started a step) and then waits."""
    answering(monkeypatch, [])

    async def chat(request):
        body = await request.json()

        async def stream():
            message_id = str(uuid.uuid4())
            with core_database.SessionLocal() as db:
                meta = json.dumps({'tool_events': list(steps)})
                row = ChatMessage(id=message_id, session_id=body['session_id'], role='assistant', content='…')
                row.meta_data = meta
                db.add(row)
                db.commit()
            yield 'data: ' + json.dumps({'type': 'run_started', 'message_id': message_id}) + '\n\n'
            entered.set()
            await asyncio.sleep(30)

        response = FakeResponse([])
        response.body_iterator = stream()
        return response

    patch_assistant(monkeypatch, 'chat', chat)


STARTED = {'tool': 'manage_todos', 'command': '{"action": "add"}', 'exit_code': None, 'status': 'started'}


@pytest.mark.parametrize('steps, state', [((), 'cancelled'), ((STARTED,), 'outcome_unclear')])
def test_stopping_a_run_leaves_the_automation_on(monkeypatch, database, steps, state):
    item, _ = schedules.create('alice', plan())

    async def scenario():
        entered = asyncio.Event()
        held_chat(monkeypatch, entered, steps)
        task = schedules._start(None, schedules.reserve('alice', item['id']))
        await asyncio.wait_for(entered.wait(), 10)
        after = await schedules.stop_run('alice', item['id'])
        assert task.done()
        # A second click finds nothing to stop and says so.
        assert (await schedules.stop_run('alice', item['id']))['stopped_run'] is False
        return after

    after = asyncio.run(scenario())
    assert after['stopped_run'] and after['active'] and after['next_run'] and not after['running']
    assert after['last_state'] == state and database == []
    assert ('unklar' in after['last_result']) == (state == 'outcome_unclear')


def test_switching_off_also_ends_what_is_going_on(monkeypatch):
    item, _ = schedules.create('alice', plan())

    async def scenario():
        entered = asyncio.Event()
        held_chat(monkeypatch, entered)
        task = schedules._start(None, schedules.reserve('alice', item['id']))
        await asyncio.wait_for(entered.wait(), 10)
        after = await asyncio.to_thread(schedules.set_active, 'alice', item['id'], False)
        await asyncio.wait([task], timeout=10)
        assert task.cancelled()
        return after

    after = asyncio.run(scenario())
    assert after['stopped_run'] and not after['active'] and not after['running']
    assert after['last_state'] == 'cancelled' and after['last_result'] == schedules.PAUSED


# A3: one reservation, for good, before anybody hears „läuft“ ----------------------------


def test_the_start_is_reserved_before_the_answer_and_only_once(monkeypatch):
    started = []
    monkeypatch.setattr(schedules, '_start', lambda app, item: started.append(item['run_id']))
    monkeypatch.setattr(schedules, '_owner', lambda request: 'alice')
    app = FastAPI()
    app.include_router(schedules.router)
    item, _ = schedules.create('alice', plan())
    path = f'/api/myai/assistant/schedules/{item["id"]}'
    with TestClient(app) as client:
        assert client.post(path + '/run').status_code == 202
        [run] = runs()
        assert started == [run.id] and run.state == 'queued' and run.trigger == 'manual' and run.lease_until
        assert client.post(path + '/run').status_code == 409
        assert client.post(path + '/stop').json()['stopped_run'] is True
        assert client.post(path + '/run').status_code == 202


def test_a_backup_in_between_loses_no_run(monkeypatch):
    from myai.app.backup_gate import gate

    answering(monkeypatch, ['Ergebnis'])
    item, _ = schedules.create('alice', plan())

    async def scenario():
        async with gate.exclusive():
            await schedules._guarded(None, schedules.reserve('alice', item['id']))
        assert shown()['running'] and shown()['last_state'] is None  # still reserved, nothing begun
        with pytest.raises(HTTPException):
            schedules.reserve('alice', item['id'])
        waiting = schedules.claim_next(datetime.now(timezone.utc))
        assert waiting['id'] == item['id'] and waiting['manual']
        await schedules._guarded(None, waiting)

    asyncio.run(scenario())
    assert shown()['last_state'] == 'succeeded'


# A4: what an end of MyAI in the middle leaves behind -------------------------------------


def test_after_a_crash_a_run_that_had_not_begun_starts_again(monkeypatch, database):
    calls = counted(monkeypatch, ['Ergebnis'])
    once, _ = schedules.create('alice', plan(repeat='once', weekdays=[], date=future()))
    put(once['id'], next_run=datetime(2026, 1, 1, 7))
    claimed = schedules.claim_next(datetime.now(timezone.utc))
    crash(claimed['run_id'], step=schedule_runs.CHECKING, state=run_states.QUEUED)
    asyncio.run(schedules.recover(None))
    again = schedules.claim_next(datetime.now(timezone.utc))
    assert again['run_id'] == claimed['run_id']
    asyncio.run(schedules._guarded(None, again))
    assert shown()['last_state'] == 'succeeded' and shown()['done'] and len(calls) == 1


@pytest.mark.parametrize('steps, state', [([], 'interrupted'), ([STARTED], 'outcome_unclear')])
def test_after_a_crash_in_the_middle_nothing_is_repeated(monkeypatch, database, steps, state):
    calls = counted(monkeypatch, [])
    item, _ = schedules.create('alice', plan())
    run = due_run(item['id'])
    session_id, message_id = message('Halb fertig', steps)
    put(item['id'], session_id=session_id)
    crash(run['run_id'], step=schedule_runs.ASKING, message_id=message_id)
    asyncio.run(schedules.recover(None))
    after = shown()
    assert after['last_state'] == state and not after['running'] and calls == []
    assert schedules.claim_next(datetime.now(timezone.utc)) is None
    # It says so on the same ways as every other end.
    assert database == [{'schedule': 'attention', 'name': 'MyAI', 'place': f'automation-{item["id"]}'}]
    with core_database.SessionLocal() as db:
        assert json.loads(db.get(ChatMessage, message_id).meta_data)['notice']['kind'] == 'error'


def test_after_a_crash_a_finished_answer_still_reaches_the_document(monkeypatch, database):
    calls = counted(monkeypatch, [])
    item, _ = schedules.create('alice', plan(title='Preise', output='append', research='off'))
    run = due_run(item['id'])
    session_id, message_id = message('Fertiger Stand')
    put(item['id'], session_id=session_id)
    crash(run['run_id'], step=schedule_runs.DELIVERING, message_id=message_id, session_id=session_id)
    asyncio.run(schedules.recover(None))
    [content] = documents()
    assert 'Fertiger Stand' in content and calls == [] and len(database) == 1
    assert shown()['last_state'] == 'succeeded'
    asyncio.run(schedules.recover(None))
    assert len(documents()) == 1 and len(database) == 1


# A5, A6: every end has its state and its notice ----------------------------------------


def test_ends_carry_a_state_and_the_same_notices(monkeypatch, database):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    from myai.phone_notices import PhoneNotice

    answering(monkeypatch, ['Ergebnis'])
    good, _ = schedules.create('alice', plan(title='Gut'))
    late, _ = schedules.create('alice', plan(title='Zu lang'))
    broken, _ = schedules.create('alice', plan(title='Kaputt'))
    run_once(good['id'])

    async def slow(app, item, session_id):
        await asyncio.sleep(5)

    async def fails(app, item, session_id):
        raise RuntimeError('kaputt')

    monkeypatch.setattr(schedules, 'RUN_SECONDS', 0.05)
    monkeypatch.setattr(schedules, '_run_task', slow)
    asyncio.run(schedules._guarded(None, due_run(late['id'])))
    monkeypatch.setattr(schedules, 'RUN_SECONDS', 30)
    monkeypatch.setattr(schedules, '_run_task', fails)
    asyncio.run(schedules._guarded(None, due_run(broken['id'])))
    assert [shown(item['id'])['last_state'] for item in (good, late, broken)] == ['succeeded', 'failed', 'failed']
    assert shown(late['id'])['last_result'] == 'Fehler: zu lange gelaufen'
    assert [notice['schedule'] for notice in database] == [True, 'attention', 'attention']
    with core_database.SessionLocal() as db:
        queued = {row.title: (row.kind, row.chat) for row in db.query(PhoneNotice)}
    assert queued == {
        item['title']: (kind, shown(item['id'])['session_id'])
        for item, kind in ((good, 'result'), (late, 'error'), (broken, 'error'))
    }


# A7, A8: gaps are named, a whole document stays, a missing output is made up --------------

PAGES = ['https://example.org/a', 'https://example.org/b']


def fetched(*pages):
    return {'tool_events': [{'tool': 'web_fetch', 'command': json.dumps({'url': p}), 'exit_code': 0} for p in pages]}


def test_a_gap_is_named_and_the_whole_document_stays(monkeypatch, database):
    item, _ = schedules.create('alice', plan(title='Preise', sites=PAGES, output='replace', only_new=True))
    monkeypatch.setattr('myai.web_access.page_digest', lambda owner, url, sites=(): 'same')
    answering(monkeypatch, ['Ganzer Stand'], meta=fetched(*PAGES))
    assert run_once(item['id']) == 'Erledigt, im Dokument „Preise“'
    whole = documents()
    monkeypatch.setattr('myai.web_access.page_digest', lambda owner, url, sites=(): 'changed')
    answering(monkeypatch, ['Halber Stand'], meta=fetched(PAGES[0]))
    result = run_once(item['id'])
    assert result.startswith('1 von 2 Quellen geprüft. Nicht geprüft: example.org/b.')
    assert 'letzten vollständigen Stand' in result and documents() == whole
    after = shown()
    assert (after['last_state'], after['last_checked'], after['last_planned']) == ('partial', 1, 2)
    # The gap does not count as seen: the next run asks again, although nothing changed since.
    calls = counted(monkeypatch, ['Wieder ganz'])
    assert run_once(item['id']).startswith('Nicht geprüft') is False and len(calls) == 1
    # A result with a gap is no earlier result to compare with.
    assert 'Ganzer Stand' in calls[0]['earlier_results'] and 'Halber Stand' not in calls[0]['earlier_results']


def test_a_first_result_with_a_gap_says_so_in_the_document_until_a_whole_one_comes(monkeypatch):
    item, _ = schedules.create('alice', plan(title='Preise', sites=PAGES, output='replace'))
    for text, pages in (('Stand eins', PAGES[:1]), ('Stand zwei', PAGES)):
        answering(monkeypatch, [text], meta=fetched(*pages))
        run_once(item['id'])
        [content] = documents()
        assert text in content and ('> Unvollständig: 1 von 2' in content) == (len(pages) == 1)


def test_a_missing_document_is_made_up_without_the_model(monkeypatch, database):
    calls = counted(monkeypatch, ['Neuer Stand'])
    item, _ = schedules.create(
        'alice', plan(title='Doku', output='append', research='off', sources=['calendar'], only_new=True)
    )
    real = schedules._write_document

    def locked(*args):
        raise HTTPException(409, 'gerade gespeichert')

    monkeypatch.setattr(schedules, '_write_document', locked)
    assert run_once(item['id']).startswith('Das Ergebnis steht im Chat.')
    assert shown()['last_state'] == 'partial' and documents() == [] and len(database) == 1
    with core_database.SessionLocal() as db:
        assert db.get(Schedule, item['id']).source_mark == ''
    monkeypatch.setattr(schedules, '_write_document', real)
    asyncio.run(schedules.recover(None))
    [content] = documents()
    assert 'Neuer Stand' in content and len(calls) == 1 and len(database) == 1
    assert shown()['last_state'] == 'succeeded'
    # Only now does the state of the places count as seen.
    assert run_once(item['id']) == 'Nichts Neues' and len(calls) == 1


def test_a_document_that_never_works_is_given_up_honestly(monkeypatch, database):
    answering(monkeypatch, ['Stand'])
    item, _ = schedules.create('alice', plan(output='append'))
    monkeypatch.setattr(schedules, '_write_document', _refuse)
    run_once(item['id'])
    for _ in range(schedule_runs.MAX_ATTEMPTS + 2):
        asyncio.run(schedules.deliver_waiting(None))
    [run] = runs()
    assert (run.state, run.delivery, run.attempts) == ('partial', 'chat_only', schedule_runs.MAX_ATTEMPTS)
    assert shown()['last_result'] == 'Das Ergebnis steht nur im Chat, nicht im Dokument.' and len(database) == 1


def _refuse(*args):
    raise HTTPException(409, 'nein')


# A9: results belong to their run ------------------------------------------------------


def test_only_own_results_of_the_same_question_are_compared(monkeypatch):
    calls = counted(monkeypatch, ['Neu: A', 'Neu: B', 'Neu: C', 'Neu: D'])
    item, _ = schedules.create('alice', plan(only_new=True))
    run_once(item['id'])
    [run] = runs()
    with core_database.SessionLocal() as db:
        assert db.get(ChatMessage, run.message_id).content == 'Neu: A'
        # An answer to a question the person asked in the automation's chat.
        chat = db.get(Schedule, item['id']).session_id
        db.add(ChatMessage(id='eigene', session_id=chat, role='assistant', content='Gern erklärt'))
        db.commit()
    # Another shape or time keeps the comparison, another question starts afresh.
    schedules.edit('alice', item['id'], plan(only_new=True, style='short', time='10:00'))
    run_once(item['id'])
    assert 'Neu: A' in calls[1]['earlier_results'] and 'Gern erklärt' not in calls[1]['earlier_results']
    schedules.edit('alice', item['id'], plan(only_new=True, request='Eine andere Frage?'))
    run_once(item['id'])
    assert 'Es gibt noch kein früheres Ergebnis' in calls[2]['message'] and 'earlier_results' not in calls[2]


# A10, A11: the awaited answer -----------------------------------------------------------


def follow_up(**values):
    base = {'kind': 'reply_check', 'title': 'Anna', 'sender': 'anna@example.org', 'date': future(), 'time': '09:00'}
    return schedules.definition({**base, **values}, 'Europe/Berlin')


MAIL = {'account': BOX, 'id': 'sent-1', 'message_id': '<frage@myai>', 'thread': 't1', 'subject': 'Angebot'}


def mailbox(monkeypatch, inbox, heads, *, boxes=(BOX,), broken=()):
    async def page(owner, account_id, filters, limit, continuation=None):
        if account_id in broken:
            raise HTTPException(502, 'nicht erreichbar')
        return [{'id': mail_id, 'from': f'Anna <{filters.sender}>'} for mail_id in inbox], None

    async def covered(owner, account_id):
        return True

    async def head(owner, account_id, message_id):
        empty = {'message_id': '', 'answers': [], 'thread': '', 'subject': '', 'received': ''}
        return {**empty, **heads.get(message_id, {})}

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    monkeypatch.setattr(mail_followup, '_head', head)
    monkeypatch.setattr(mail_followup, '_covers_all', covered)
    with core_database.SessionLocal() as db:
        for number, account_id in enumerate(boxes, 1):
            db.add(EmailAccount(id=account_id, owner='alice', name=f'Postfach {number}', enabled=True))
        db.commit()


@pytest.mark.parametrize(
    'head, outcome, words',
    [
        ({'answers': ['<andere@x>', '<frage@myai>']}, 'reply_found', 'hat auf „Angebot“ geantwortet'),
        ({'thread': 't1'}, 'reply_found', 'hat auf „Angebot“ geantwortet'),
        ({'answers': ['<andere@x>'], 'thread': 't2'}, 'no_reply', 'keine Antwort. Eine andere Mail'),
    ],
)
def test_only_an_answer_to_the_chosen_mail_counts(monkeypatch, database, head, outcome, words):
    mailbox(monkeypatch, ['m1'], {'m1': head})
    item, _ = schedules.create('alice', follow_up(), mail=json.dumps(MAIL))
    assert item['mail'] == {'account': BOX, 'id': 'sent-1', 'subject': 'Angebot'}
    assert words in run_once(item['id'])
    [run] = runs()
    assert (run.outcome, run.state) == (outcome, 'succeeded') and len(database) == (outcome == 'no_reply')


def test_an_unread_mailbox_claims_nothing(monkeypatch, database):
    other = 'mail-' + '2' * 64
    mailbox(monkeypatch, [], {}, boxes=(BOX, other), broken=(other,))
    item, _ = schedules.create('alice', follow_up())
    result = run_once(item['id'])
    assert 'keine Antwort' not in result and 'Nicht ganz geprüft: Postfach 2.' in result
    after = shown()
    assert (after['last_state'], after['last_checked'], after['last_planned']) == ('partial', 1, 2)
    assert len(database) == 1
    # More mails than MyAI looks through are not „keine Antwort“ either.
    monkeypatch.setattr(mail_followup, '_look', _never_whole)
    assert shown()['last_state'] == 'partial' and 'ließ sich nicht prüfen' in run_once(item['id'])


async def _never_whole(*args):
    return False


def test_the_chat_names_the_awaited_mail_and_the_mailbox_decides(monkeypatch, database):
    from myai import action_log

    mailbox(monkeypatch, [], {'sent-1': {**MAIL, 'received': '2026-12-20T10:00:00+00:00'}})
    monkeypatch.setattr('myai.mail_tool._mailboxes', lambda owner: [(BOX, 'Privat')])
    call = {'action': 'follow_up', 'title': 'Anna', 'sender': 'anna@example.org', 'date': future(), 'time': '09:00'}
    staged = schedules.tool(json.dumps({**call, 'mailbox': 1, 'message_id': 'sent-1'}), 'alice')
    assert staged['confirmation']['summary'].endswith('Antwort auf „Angebot“?')
    action_log.confirm('alice', staged['confirmation']['id'])
    with core_database.SessionLocal() as db:
        # Counted from when the mail went out, not from when the follow-up was set up.
        assert db.get(Schedule, shown()['id']).since == datetime(2026, 12, 20, 10)
    assert shown()['mail']['subject'] == 'Angebot'


def test_a_later_deadline_keeps_the_beginning_another_address_starts_anew():
    item, _ = schedules.create('alice', follow_up(), mail=json.dumps(MAIL))
    begun = datetime(2026, 12, 1, 8)
    put(item['id'], since=begun)

    def since():
        with core_database.SessionLocal() as db:
            return db.get(Schedule, item['id']).since

    schedules.edit('alice', item['id'], follow_up(date=future(9)), mail=json.dumps(MAIL))
    assert since() == begun
    schedules.edit('alice', item['id'], follow_up(date=future(9)), mail='')
    assert since() > begun
    put(item['id'], since=begun)
    schedules.edit('alice', item['id'], follow_up(sender='bob@example.org'))
    assert since() > begun


# A20, A21: once now, and which model ----------------------------------------------------


def test_once_now_plans_nothing(monkeypatch):
    started = []
    monkeypatch.setattr(schedules, '_start', lambda app, item: started.append(item))
    monkeypatch.setattr(schedules, '_owner', lambda request: 'alice')
    monkeypatch.setattr(schedules, 'check_choices', lambda owner, plan: None)
    app = FastAPI()
    app.include_router(schedules.router)
    body = {'title': 'Kurz', 'request': 'Wetter?', 'time': '08:00', 'timezone': 'Europe/Berlin', 'start': 'now'}
    with TestClient(app) as client:
        made = client.post('/api/myai/assistant/schedules', json=body)
        assert made.status_code == 201, made.text
        made = made.json()
        assert made['running'] and not made['active'] and made['next_run'] is None and made['repeat'] == 'once'
        assert [item['id'] for item in started] == [made['id']] and started[0]['manual']
        reply = {**body, 'kind': 'reply_check', 'sender': 'anna@example.org'}
        assert client.post('/api/myai/assistant/schedules', json=reply).status_code == 422
    answering(monkeypatch, ['Sonnig'])
    asyncio.run(schedules._guarded(None, started[0]))
    assert shown()['done'] and shown()['last_state'] == 'succeeded'


def test_the_shown_model_is_the_one_that_runs(monkeypatch):
    roles = {
        'main': {'provider': 'together', 'model': 'main-m', 'base_url': 'https://t', 'key': 'k'},
        'deep_research': {'provider': 'openai', 'model': 'deep-m', 'base_url': 'https://o', 'key': 'k'},
    }
    monkeypatch.setattr('myai.model_roles.resolve_role', lambda owner, role, **kwargs: roles.get(role))
    record = {'model': 'persona-m', 'key': 'k', 'base_url': 'https://o', 'models': []}
    patch_assistant(monkeypatch, 'read_provider', lambda owner, name: record if name == 'openai' else None)
    prefs = {'myai_persona_models': {'user-x': 'openai'}}

    def model(**item):
        return schedules.shown_model('alice', item, prefs)

    assert model()['model'] == 'main-m'
    assert model(research='deep')['model'] == 'deep-m'
    assert (
        model(persona='user-x')['model']
        == 'persona-m'
        == schedules._model('alice', {'persona': 'user-x'}, prefs)['model']
    )
    assert 'nicht mehr eingerichtet' in model(provider='together')['error']


def test_old_runs_go_and_those_going_on_stay():
    item, _ = schedules.create('alice', plan())
    with core_database.SessionLocal() as db:
        for number in range(schedule_runs.KEEP_RUNS + 5):
            created = datetime(2026, 1, 1) + timedelta(hours=number)
            db.add(
                ScheduleRun(
                    id=str(uuid.uuid4()),
                    schedule_id=item['id'],
                    owner='alice',
                    revision=1,
                    trigger='due',
                    state='succeeded',
                    created_at=created,
                )
            )
        db.commit()
    schedules.reserve('alice', item['id'])
    schedules.tidy(datetime.now(timezone.utc))
    assert len(runs()) == schedule_runs.KEEP_RUNS + 1 and shown()['running']


def test_the_revision_alone_keeps_an_old_run_from_writing():
    # Should a run ever go on although its automation changed (another way than edit), the revision still refuses it.
    item, _ = schedules.create('alice', plan())
    run = due_run(item['id'])
    schedules._begin(run)
    with core_database.SessionLocal() as db:
        schedule_runs.raise_revision(db, item['id'])
        db.commit()
    end = schedules.End(run_states.SUCCEEDED, 'Erledigt', line='alt')
    with pytest.raises(schedule_runs.RunLost):
        schedules._save_end({**run, 'session_id': 'x'}, end)
    with core_database.SessionLocal() as db:
        assert db.query(ChatMessage).count() == 0 and db.get(Schedule, item['id']).last_result is None


# Security review of 21.12.: nothing old is reserved, written or inherited --------------------


@pytest.mark.parametrize('change', ['revoke', 'pause', 'delete'])
def test_a_change_between_looking_and_reserving_never_starts_the_old_plan(monkeypatch, change):
    item, _ = schedules.create('alice', plan(research='off', sources=['mail', 'documents']))
    due = datetime(2026, 1, 1, 7)
    put(item['id'], next_run=due)

    def meanwhile():
        # The planner has just seen that this automation is due.
        if change == 'revoke':
            schedules.edit('alice', item['id'], plan(research='off', sources=['calendar']))
            put(item['id'], next_run=due)
        elif change == 'pause':
            schedules.set_active('alice', item['id'], False)
        else:
            schedules.delete('alice', item['id'])
        return set()

    monkeypatch.setattr('myai.automation_pause.paused_owners', meanwhile)
    claimed = schedules.claim_next(datetime.now(timezone.utc))
    if change != 'revoke':
        assert claimed is None and runs() == []
        return
    [run] = runs()
    assert claimed['sources'] == 'calendar' and run.revision == 2


def test_a_reservation_waits_for_an_edit_going_on(monkeypatch):
    item, _ = schedules.create('alice', plan(research='off', sources=['mail']))
    with ThreadPoolExecutor(1) as pool, core_database.SessionLocal() as db:
        schedule_runs.lock(db)
        db.get(Schedule, item['id']).sources = 'calendar'
        schedule_runs.raise_revision(db, item['id'])
        db.flush()
        reserving = pool.submit(schedules.reserve, 'alice', item['id'])
        time.sleep(0.3)
        assert not reserving.done()
        db.commit()
        assert reserving.result(10)['sources'] == 'calendar'
    assert runs()[0].revision == 2


def waiting_document(monkeypatch, **values):
    """An automation whose result is in the chat while its document could not be written yet."""
    answering(monkeypatch, ['Alter Stand'])
    item, _ = schedules.create('alice', plan(title='Doku', output='append', **values))
    real = schedules._write_document
    monkeypatch.setattr(schedules, '_write_document', _refuse)
    run_once(item['id'])
    monkeypatch.setattr(schedules, '_write_document', real)
    assert runs()[0].delivery == schedule_runs.PENDING
    return item


def test_a_paused_automation_writes_no_document_afterwards(monkeypatch):
    item = waiting_document(monkeypatch)
    after = schedules.set_active('alice', item['id'], False)
    assert after['last_result'] == schedule_runs.ONLY_IN_CHAT
    asyncio.run(schedules.recover(None))
    schedules.set_active('alice', item['id'], True)
    asyncio.run(schedules.recover(None))
    assert documents() == [] and runs()[0].delivery == schedule_runs.CHAT_ONLY


def test_while_everything_is_paused_a_missing_document_waits(monkeypatch):
    waiting_document(monkeypatch)
    paused = {'alice'}
    monkeypatch.setattr('myai.automation_pause.paused', lambda owner: owner in paused)
    asyncio.run(schedules.recover(None))
    assert documents() == [] and runs()[0].delivery == schedule_runs.PENDING
    paused.clear()
    asyncio.run(schedules.recover(None))
    assert 'Alter Stand' in documents()[0]


def test_a_deleted_person_leaves_no_automation_behind(monkeypatch):
    from myai import action_log, mail_away
    from myai.api.auth_routes import setup_auth_routes

    monkeypatch.setattr('myai.automation_pause.forget_owner', lambda owner: None)
    answering(monkeypatch, ['Ergebnis', 'Ergebnis'])
    domains = (mail_away.AWAY, mail_away._ITEM, mail_away._SENDER, mail_away._WINDOW)
    for owner in ('alice', 'bob'):
        item, _ = schedules.create(owner, plan(title=owner))
        asyncio.run(schedules.execute(None, due_run(item['id'], owner)))
        schedules.reserve(owner, item['id'])
        action_log.record(owner, None, action_log.SCHEDULE, 'create', 'Zeitplan angelegt', after={'id': item['id']})
        with core_database.SessionLocal() as db:
            for domain in domains:
                db.add(
                    PendingExternalAction(id=f'{owner}-{domain}', owner=owner, domain=domain, action='x', payload='{}')
                )
            db.commit()
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'alice' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'alice',
        delete_user=lambda username, requesting: username.strip().lower() == 'bob',
    )
    app = FastAPI()
    app.include_router(setup_auth_routes(manager))
    with TestClient(app) as client:
        client.cookies.set('odysseus_session', 'admin-session')
        assert client.request('DELETE', '/api/auth/users', json={'username': 'Bob'}).json() == {'ok': True}
    # A new account named bob begins without any of it.
    assert schedules.list_schedules('bob') == [] and action_log.entries('bob') == []
    assert shown()['running'] and shown()['title'] == 'alice'
    with core_database.SessionLocal() as db:
        for model in (Schedule, ScheduleRun, PendingExternalAction):
            assert {row.owner for row in db.query(model)} == {'alice'}
        assert db.query(schedule_runs.ScheduleVersion).count() == 1
        assert {row.domain for row in db.query(PendingExternalAction)} == {*domains, action_log.SCHEDULE}


@pytest.mark.parametrize('left', ['document', 'asking', 'answered'])
def test_what_a_deleted_person_left_unfinished_is_dropped_and_not_recovered(monkeypatch, database, left):
    if left == 'document':
        waiting_document(monkeypatch)
    else:
        item, _ = schedules.create('alice', plan(output='append', research='off'))
        run = due_run(item['id'])
        session_id, message_id = message('Fertiger Stand')
        step = schedule_runs.DELIVERING if left == 'answered' else schedule_runs.ASKING
        crash(run['run_id'], step=step, message_id=message_id, session_id=session_id)
    told = len(database)
    asyncio.run(schedules.recover(None, lambda owner: False))
    assert runs() == [] and documents() == [] and len(database) == told
    # A new account of the same name gets nothing of it either.
    asyncio.run(schedules.recover(None, lambda owner: True))
    assert documents() == [] and len(database) == told


# B10, B6, B11: what happened, the spending cap, and what helps ------------------------------


def test_the_history_keeps_every_revision_newest_first(monkeypatch):
    answering(monkeypatch, ['Eins', 'Nichts Neues.'])
    item, _ = schedules.create('alice', plan(title='Preise', output='append'))
    run_once(item['id'])
    schedules.edit('alice', item['id'], plan(title='Preise', only_new=True, notify='new'))
    run_once(item['id'])
    new, old = schedules.history('alice', item['id'])
    assert (new['state'], new['outcome'], new['current'], new['delivery']) == ('succeeded', 'nothing', True, '')
    assert (old['state'], old['outcome'], old['current'], old['delivery']) == (
        'succeeded',
        'result',
        False,
        'delivered',
    )
    assert old['result'] == 'Erledigt, im Dokument „Preise“' and old['revision'] < new['revision']
    assert old['started_at'].endswith('+00:00') and old['ended_at'] >= old['started_at']
    with pytest.raises(HTTPException) as gone:
        schedules.history('bob', item['id'])
    assert gone.value.status_code == 404
    with core_database.SessionLocal() as db:
        for n in range(40):
            run = ScheduleRun(id=str(uuid.uuid4()), schedule_id=item['id'], owner='alice', revision=1, trigger='due')
            schedule_runs.end(run, run_states.FAILED, 'Fehler', datetime(2026, 1, 1))
            run.created_at = datetime(2026, 1, 1) + timedelta(hours=n)
            db.add(run)
        db.commit()
    runs_shown = schedules.history('alice', item['id'])
    assert len(runs_shown) == schedule_runs.HISTORY and runs_shown[0]['id'] == new['id']


def paying(monkeypatch, *, main='https://api.together.xyz/v1', helper=None):
    """The model of the runs, and one the person chose for research; what a run costs as a rule: 10 cents."""
    records = {'main': main, 'research': helper}
    monkeypatch.setattr(
        'myai.model_roles.resolve_role',
        lambda owner, role, **kwargs: (
            {'provider': 'together', 'model': 'm', 'base_url': records[role], 'key': 'k'} if records.get(role) else None
        ),
    )
    monkeypatch.setattr('myai.usage_costs.estimate', lambda *args, **kwargs: 0.1)


def spend(usd, automation):
    from myai import usage_costs

    usage_costs.add('alice', 'together', 'm', 'reported', 1, 1, usd, automation=automation)


def test_the_spending_cap_stops_a_run_before_its_model_is_asked(monkeypatch, database):
    from myai import usage_costs

    asked = counted(monkeypatch, ['Eins', 'Zwei', 'Drei'])
    paying(monkeypatch)
    item, _ = schedules.create('alice', plan(title='Preise'))
    usage_costs.set_cap('alice', 1)
    # „Automatisch lernen“, chats and another person do not count.
    spend(5, usage_costs.LEARN)
    spend(5, '')
    usage_costs.add('bob', 'together', 'm', 'reported', 1, 1, 5, automation='x')
    spend(0.85, item['id'])
    assert run_once(item['id']) == 'Erledigt'
    spend(0.1, item['id'])
    # 95 cents: the next run would as a rule go past the cap.
    text = run_once(item['id'])
    assert text.startswith('Deine Monatsgrenze von 1 $ für Automationen reicht') and 'etwa 95 Cent' in text
    assert len(asked) == 1
    card = shown()
    assert (card['last_state'], card['last_outcome']) == ('needs_user', 'budget')
    [run, _] = schedules.history('alice', item['id'])
    assert run['outcome'] == 'budget' and run['step'] == 'checking'
    # Said once, not at every due run; started by hand it says so again.
    told = len(database)
    spend(0.1, item['id'])
    assert 'ist erreicht' in run_once(item['id']) and len(database) == told
    asyncio.run(schedules.execute(None, schedules.reserve('alice', item['id'])))
    assert len(database) == told + 1 and len(asked) == 1
    # Without the cap, or with a higher one, it goes on.
    usage_costs.set_cap('alice', 5)
    assert run_once(item['id']) == 'Erledigt' and len(asked) == 2


def test_the_cap_leaves_free_models_and_follow_ups_alone(monkeypatch):
    from myai import usage_costs

    usage_costs.set_cap('alice', 0)
    asked = counted(monkeypatch, ['Eins'])
    item, _ = schedules.create('alice', plan())
    paying(monkeypatch, main='http://127.0.0.1:11434/v1')
    assert run_once(item['id']) == 'Erledigt' and len(asked) == 1
    # A helper the run may ask is paid: then the cap holds.
    paying(monkeypatch, main='http://127.0.0.1:11434/v1', helper='https://api.together.xyz/v1')
    assert 'ist erreicht' in run_once(item['id']) and len(asked) == 1
    assert [problem.about for problem in schedules.preflight('alice', follow_up(), prefs={})[1]] == ['mail']


def test_each_problem_names_the_place_that_solves_it(monkeypatch):
    from myai import persona_rights, usage_costs

    answering(monkeypatch, [])
    paying(monkeypatch)
    item, _ = schedules.create('alice', plan())
    prefs = {}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: prefs)
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: prefs)
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: prefs.get('mail', True))
    monkeypatch.setattr('myai.search_settings.search_available', lambda owner: False)
    monkeypatch.setattr('myai.mail_tool.available', lambda owner: False)

    def solutions(**values):
        wanted = {**plan(research='off'), **values}
        found = schedules.preflight('alice', wanted, prefs=prefs)[1]
        return {p['about']: p['solution'] for p in schedules._shown_problems('alice', wanted, found, prefs)}

    assert solutions() == {}
    assert solutions(research='web') == {'web': 'search'}
    assert solutions(sources='mail') == {'mail': 'mail'}
    monkeypatch.setattr('myai.mail_followup.mailboxes', lambda owner: [(BOX, 'Privat')])
    assert solutions(sources='mail') == {'mail': 'model'}
    assert solutions(persona='user-weg') == {'persona': 'edit_persona'}
    prefs.update(myai_allow_calendar=False, mail=False)
    assert solutions(sources='mail,calendar') == {'mail': 'rights', 'calendar': 'rights'}
    assert solutions(kind='reply_check') == {'mail': 'rights'}
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: False)
    assert solutions(research='web') == {'web': 'rights'}
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: True)
    limits = {'id': 'user-p', 'name': 'Prüfer', 'system_prompt': '', 'rights': {'web': False}}
    prefs['persona_templates'] = [limits]
    monkeypatch.setattr(persona_rights, 'allows', lambda area, limits=None: area != 'web')
    assert solutions(research='web', persona='user-p')['web'] == 'persona'
    usage_costs.set_cap('alice', 0)
    assert solutions() == {'budget': 'budget'}
    monkeypatch.setattr('myai.model_roles.resolve_role', lambda *args, **kwargs: None)
    assert solutions() == {'model': 'model'} and solutions(provider='weg') == {'model': 'edit_model'}


def test_the_check_says_what_a_month_will_cost_and_has_cost(monkeypatch):
    answering(monkeypatch, [])
    paying(monkeypatch)
    item, _ = schedules.create('alice', plan(research='off', repeat='daily'))
    spend(0.3, item['id'])
    saved = schedules.preview_run('alice', plan(research='off', repeat='daily'), schedule_id=item['id'])['month']
    assert (saved['runs'], saved['least'], saved['most'], saved['free']) == (30, 3.0, 3.0, False)
    assert saved['spent']['usd'] == 0.3
    # Unchanged pages cost nothing: a span, not one number.
    watch = plan(repeat='daily', sites=['https://shop.example/preise'], only_new=True)
    month = schedules.preview_run('alice', watch)['month']
    assert (month['least'], month['most'], month['spent']) == (0.0, 3.0, None)
    waits = schedules.preview_run('alice', follow_up())['month']
    assert waits['free'] and waits['runs'] is None


def test_a_chosen_mailbox_is_the_only_one_read(monkeypatch, database):
    # B14: Nachfassen in one mailbox only; one that is gone is named and refused when saved.
    other = 'mail-' + '2' * 64
    mailbox(monkeypatch, [], {}, boxes=(BOX, other), broken=(other,))
    item, _ = schedules.create('alice', follow_up(mailbox_id=BOX))
    assert item['mailbox_id'] == BOX
    result = run_once(item['id'])
    assert 'Nicht ganz geprüft' not in result and 'keine Antwort' in result
    assert (shown()['last_checked'], shown()['last_planned']) == (1, 1)
    [problem] = schedules.preflight('alice', follow_up(mailbox_id='mail-' + '3' * 64))[1]
    assert problem.about == 'mailbox' and problem.refuses
    assert schedules._solution('alice', follow_up(), 'mailbox', {}) == 'edit_mailbox'
    with pytest.raises(HTTPException):
        follow_up(mailbox_id='Arbeit')
    # In a running automation the mail tool sees only the chosen mailbox; outside of one all of them.
    from myai import automation_sources, mail_tool

    with core_database.SessionLocal() as db:
        for row in db.query(EmailAccount).all():
            row.oauth_provider = 'imap'
        db.commit()
    assert len(mail_tool._mailboxes('alice')) == 2
    running, chosen = schedules.running.set('x'), automation_sources.mailbox.set(other)
    try:
        assert mail_tool._mailboxes('alice') == [(other, 'Postfach 2')]
    finally:
        automation_sources.mailbox.reset(chosen)
        schedules.running.reset(running)
    # A task without mails keeps no mailbox.
    assert plan(mailbox_id=BOX)['mailbox_id'] == '' and plan(mailbox_id=BOX, sources=['mail'])['mailbox_id'] == BOX


def test_runs_starting_together_share_the_cap(monkeypatch):
    # Several automations at 08:00: what the ones already going will cost counts before the next may start.
    from myai import usage_costs

    paying(monkeypatch)
    usage_costs.set_cap('alice', 0.25)
    model = {'base_url': 'https://api.together.xyz/v1', 'model': 'm'}
    first, held = usage_costs.claim('alice', 'automation', model)
    second, also = usage_costs.claim('alice', 'automation', model)
    third, none = usage_costs.claim('alice', 'automation', model)
    assert first == second == '' and held and also
    assert 'reicht für diesen Durchgang voraussichtlich nicht mehr' in third and none is None
    usage_costs.release('alice', held)
    fourth, again = usage_costs.claim('alice', 'automation', model)
    assert fourth == ''
    usage_costs.release('alice', also)
    usage_costs.release('alice', again)
    assert usage_costs._held == {}
    assert usage_costs.over_cap('bob', 'automation', model) == ''


def test_a_click_on_the_notice_opens_only_a_checked_local_address(monkeypatch):
    # B23: Windows hands a click on the balloon to the browser; only MyAI's own address with the automation's id.
    monkeypatch.setenv('APP_PORT', '8791')
    place = 'automation-' + str(uuid.uuid4())
    assert desktop_notice.place_address(place) == f'http://127.0.0.1:8791/?myai_open={place}'
    for bad in ('chat-1', 'automation-', 'automation-a b', 'automation-x&y=1', None, 'automation-' + 'a' * 101):
        assert desktop_notice.place_address(bad) is None
    monkeypatch.setenv('APP_PORT', '99999')
    assert desktop_notice.place_address(place) is None
    monkeypatch.setenv('APP_PORT', '8791')

    started = []
    monkeypatch.setattr(desktop_notice.os, 'name', 'nt')
    monkeypatch.setenv('SystemRoot', 'C:\\Windows')
    monkeypatch.setattr(desktop_notice, 'Path', _PowerShell)

    def run(command, **options):
        started.append(options['env'])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(desktop_notice.subprocess, 'CREATE_NO_WINDOW', 0, raising=False)
    monkeypatch.setattr(desktop_notice.subprocess, 'run', run)
    script = desktop_notice.notice_command(schedule=True)[-1]
    assert 'add_BalloonTipClicked' in script and 'Start-Process -FilePath $env:MYAI_NOTICE_PLACE' in script
    assert NOTIFY(schedule=True, place=place) is True
    assert NOTIFY(schedule=True, place='chat-1') is True
    assert started[0]['MYAI_NOTICE_PLACE'] == f'http://127.0.0.1:8791/?myai_open={place}'
    # Neither a title nor a result goes along; a place that is not an automation adds nothing.
    assert 'MYAI_NOTICE_PLACE' not in started[1] and started[0]['MYAI_NOTICE_TEXT'] == started[1]['MYAI_NOTICE_TEXT']


class _PowerShell:
    def __init__(self, value):
        self.value = str(value)

    def __truediv__(self, other):
        return _PowerShell(f'{self.value}\\{other}')

    def is_absolute(self):
        return True

    def is_file(self):
        return True

    def __str__(self):
        return self.value
