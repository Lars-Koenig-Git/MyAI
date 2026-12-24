"""„Alle anhalten“ (AU1): the planners skip a paused person; „Alle fortsetzen“ restores and skips what was missed."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import uuid
from zoneinfo import ZoneInfo

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import pytest  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai.base.database import PendingExternalAction  # noqa: E402
from myai import action_log, automation_pause, mail_workflows, schedules  # noqa: E402
from myai.app import briefing_schedule  # noqa: E402
from myai.app import device_sync_store  # noqa: E402,F401  (its table, for the note's devices and a rename)
from myai.app.briefing_schedule import BriefingSchedule  # noqa: E402
from myai.schedules import Schedule  # noqa: E402

BERLIN = 'Europe/Berlin'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "pause.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    for module in (core_database, action_log, mail_workflows, briefing_schedule):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr('myai.app.desktop_notice.notify_desktop', lambda **kwargs: None)
    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'user_prefs.json'))
    yield sessions
    engine.dispose()


def plan_body(**values):
    return {
        'title': 'Täglich',
        'request': 'Was gibt es Neues?',
        'repeat': 'daily',
        'time': '08:00',
        'timezone': BERLIN,
        **values,
    }


def plan(**values):
    base = {'title': 'Täglich', 'request': 'Was gibt es Neues?', 'repeat': 'daily', 'time': '08:00'}
    return schedules.definition({**base, **values}, BERLIN)


def overdue(schedule_id, hours=2):
    with core_database.SessionLocal() as db:
        row = db.get(Schedule, schedule_id)
        row.next_run = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(tzinfo=None)
        db.commit()


def claim_all(now):
    claimed = []
    while item := schedules.claim_next(now):
        claimed.append(item['owner'])
    return claimed


def row(schedule_id):
    with core_database.SessionLocal() as db:
        return db.get(Schedule, schedule_id)


def paused_since(owner, hours):
    """The pause began ``hours`` ago (the test cannot wait that long)."""
    with core_database.SessionLocal() as db:
        db.get(automation_pause.AutomationPause, owner).since = (
            datetime.now(timezone.utc) - timedelta(hours=hours)
        ).replace(tzinfo=None)
        db.commit()


def test_paused_plans_wait_and_resume_skips_only_what_fell_into_the_pause():
    daily, _ = schedules.create('alice', plan())
    once, _ = schedules.create('alice', plan(title='Einmal', repeat='once', date=_tomorrow()))
    before, _ = schedules.create('alice', plan(title='Schon vorher fällig'))
    own_pause, _ = schedules.create('alice', plan(title='Schon pausiert'))
    schedules.set_active('alice', own_pause['id'], False)
    other, _ = schedules.create('bob', plan())
    for item in (daily, once, other):
        overdue(item['id'])
    overdue(before['id'], hours=5)  # due (or waiting) before the pause began
    now = datetime.now(timezone.utc)

    assert automation_pause.pause('alice')['paused']
    paused_since('alice', 3)
    assert automation_pause.paused('alice') and not automation_pause.paused('bob')
    # Only bob's plan runs; alice's stay due while paused.
    assert claim_all(now) == ['bob']
    assert row(daily['id']).next_run < now.replace(tzinfo=None)

    assert not automation_pause.resume('alice')['paused']
    # What fell into the pause is not caught up: the daily plan waits for its next time, the one-time plan says
    # it was skipped. What was due before the pause runs as it would have.
    assert row(daily['id']).active and row(daily['id']).next_run > now.replace(tzinfo=None)
    skipped = row(once['id'])
    assert not skipped.active and skipped.last_result == schedules.SKIPPED
    shown = {item['id']: item['last_state'] for item in schedules.list_schedules('alice')}
    assert shown[once['id']] == 'skipped' and shown[daily['id']] is None
    assert row(before['id']).last_result is None and row(before['id']).next_run < now.replace(tzinfo=None)
    assert claim_all(now) == ['alice']
    # What was paused on its own stays paused.
    assert not row(own_pause['id']).active


# B12: paused until a day ---------------------------------------------------------------------------------------------


def day(offset, zone=BERLIN):
    return (datetime.now(ZoneInfo(zone)) + timedelta(days=offset)).date().isoformat()


def test_a_pause_until_a_day_leaves_everything_out_and_ends_by_itself():
    item, _ = schedules.create('alice', plan())
    overdue(item['id'])  # due right now: the pause drops it, it is not caught up either
    paused = schedules.set_active('alice', item['id'], False, day(5))
    assert paused['active'] and paused['paused_until'] == day(5)
    # The first time is on that very day, in the automation's own zone.
    first = datetime.fromisoformat(paused['next_runs'][0])
    assert first.date().isoformat() == day(5) and first.strftime('%H:%M') == '08:00'
    assert datetime.fromisoformat(paused['next_run']) == first and len(paused['next_runs']) == 3
    assert claim_all(datetime.now(timezone.utc)) == [] and claim_all(first - timedelta(minutes=1)) == []
    # Once the day has come it runs exactly once, without anybody switching it on.
    assert claim_all(first + timedelta(minutes=1)) == ['alice']


def test_a_pause_until_a_day_counts_in_the_automations_zone_from_its_first_moment():
    tokyo = schedules.definition(
        {'title': 'Nachts', 'request': 'Neues?', 'repeat': 'daily', 'time': '00:00'}, 'Asia/Tokyo'
    )
    item, _ = schedules.create('alice', tokyo)
    until = day(3, 'Asia/Tokyo')
    paused = schedules.set_active('alice', item['id'], False, until)
    assert paused['next_runs'][0].startswith(f'{until}T00:00:00+09:00')


def test_switching_on_ends_a_pause_early_and_plain_off_forgets_the_day():
    item, _ = schedules.create('alice', plan())
    schedules.set_active('alice', item['id'], False, day(20))
    on = schedules.set_active('alice', item['id'], True)
    soon = datetime.now(timezone.utc) + timedelta(days=2)
    assert on['active'] and on['paused_until'] is None and datetime.fromisoformat(on['next_run']) < soon
    schedules.set_active('alice', item['id'], False, day(20))
    off = schedules.set_active('alice', item['id'], False)
    assert not off['active'] and off['paused_until'] is None and off['next_run'] is None and off['next_runs'] == []
    # A pause that already holds may get an end.
    assert schedules.set_active('alice', item['id'], False, day(2))['paused_until'] == day(2)


def test_a_change_and_an_undone_delete_keep_the_pause():
    item, _ = schedules.create('alice', plan())
    schedules.set_active('alice', item['id'], False, day(9))
    changed = schedules.edit('alice', item['id'], plan(time='10:00'))
    assert changed['paused_until'] == day(9) and changed['next_runs'][0].startswith(f'{day(9)}T10:00')
    # A one-time plan inside the pause would never run: it says so instead.
    with pytest.raises(HTTPException) as refused:
        schedules.edit('alice', item['id'], plan(repeat='once', date=day(3)))
    assert refused.value.status_code == 409 and 'angehalten' in refused.value.detail
    snapshot = schedules.delete('alice', item['id'])
    with core_database.SessionLocal() as db:
        schedules.replace(db, 'alice', item['id'], None, snapshot)
        db.commit()
    [restored] = schedules.list_schedules('alice')
    assert restored['paused_until'] == day(9) and restored['next_runs'][0].startswith(day(9))


def test_only_a_day_to_come_ends_a_pause(monkeypatch):
    monkeypatch.setattr(schedules, '_owner', lambda request: 'alice')
    item, _ = schedules.create('alice', plan())
    once, _ = schedules.create('alice', plan(repeat='once', date=day(3)))
    for bad in (day(0), day(-1), day(400), 'morgen', ''):
        with pytest.raises(HTTPException) as refused:
            schedules.change_schedule(item['id'], schedules.StateInput(active=False, until=bad), None)
        assert refused.value.status_code == 422
    with pytest.raises(HTTPException):
        schedules.change_schedule(item['id'], schedules.StateInput(active=True, until=day(3)), None)
    with pytest.raises(HTTPException) as refused:
        schedules.set_active('alice', once['id'], False, day(5))
    assert refused.value.status_code == 409
    assert all(entry['active'] and not entry['paused_until'] for entry in schedules.list_schedules('alice'))
    shown = schedules.change_schedule(item['id'], schedules.StateInput(active=False, until=day(4)), None)
    assert shown['paused_until'] == day(4)
    said = schedules.tool(json.dumps({'action': 'list'}), 'alice')['output']
    assert f'pausiert bis {datetime.fromisoformat(day(4)).strftime("%d.%m.%Y")}' in said


def test_a_follow_up_waiting_before_the_pause_keeps_waiting():
    waiting, _ = schedules.create('alice', plan(title='Nachfassen'))
    with core_database.SessionLocal() as db:
        db.get(Schedule, waiting['id']).kind = schedules.REPLY
        db.commit()
    overdue(waiting['id'], hours=6)  # _keep_waiting: due again as soon as mail may be read
    automation_pause.pause('alice')
    paused_since('alice', 1)
    automation_pause.resume('alice')
    kept = row(waiting['id'])
    assert kept.active and kept.last_result is None
    assert kept.next_run < (datetime.now(timezone.utc) - timedelta(hours=5)).replace(tzinfo=None)


def test_a_run_that_finished_meanwhile_keeps_its_own_result(monkeypatch):
    created, _ = schedules.create('alice', plan())
    entered, going_on = asyncio.Event(), asyncio.Event()

    async def tell(owner, state, schedule_id=''):
        entered.set()
        await going_on.wait()  # the result is saved, only its notice is still on the way

    async def chat_turn(app, item, session_id):
        return '', ''

    monkeypatch.setattr(schedules, '_run_task', chat_turn)
    monkeypatch.setattr('myai.run_completion.tell', tell)

    async def scenario():
        task = schedules._start(None, schedules.reserve('alice', created['id'], trigger=schedules.DUE))
        await entered.wait()
        await schedules.stop_runs('alice')
        going_on.set()
        await task

    asyncio.run(scenario())
    assert row(created['id']).last_result == 'Erledigt'


@pytest.mark.parametrize('button', ['Jetzt ausführen', 'Speichern und testen'])
def test_a_run_the_person_starts_goes_on_while_paused(monkeypatch, button):
    called = []

    async def execute(app, item):
        called.append(item['id'])

    monkeypatch.setattr(schedules, 'execute', execute)
    monkeypatch.setattr(schedules, '_owner', lambda request: 'alice')
    app = FastAPI()
    app.include_router(schedules.router)
    with TestClient(app) as client:
        if button == 'Speichern und testen':  # the form saves, then starts it like „Jetzt ausführen“
            saved = client.post('/api/myai/assistant/schedules', json=plan_body())
            assert saved.status_code in (200, 201), saved.text
            created = saved.json()
        else:
            created, _ = schedules.create('alice', plan())
        automation_pause.pause('alice')
        response = client.post(f'/api/myai/assistant/schedules/{created["id"]}/run')
        assert response.status_code == 202 and response.json() == {'started': True}
    assert called == [created['id']] and row(created['id']).last_result != schedules.STOPPED


def test_a_plan_taken_just_before_alle_anhalten_sends_no_request(monkeypatch):
    called = []

    async def execute(app, item):
        called.append(item['id'])

    monkeypatch.setattr(schedules, 'execute', execute)
    created, _ = schedules.create('alice', plan())
    item = schedules.reserve('alice', created['id'], trigger=schedules.DUE)
    automation_pause.pause('alice')

    async def scenario():
        await schedules._start(None, item)

    asyncio.run(scenario())
    assert called == [] and row(created['id']).last_result == schedules.STOPPED


def _tomorrow():
    return (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()


def test_alle_anhalten_ends_a_run_going_on_and_says_so(monkeypatch):
    started = asyncio.Event()

    async def execute(app, item):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(schedules, 'execute', execute)
    created, _ = schedules.create('alice', plan())
    item = schedules.reserve('alice', created['id'], trigger=schedules.DUE)

    async def scenario():
        task = schedules._start(None, item)
        await started.wait()
        await schedules.stop_runs('bob')
        assert not task.done()
        await schedules.stop_runs('alice')
        assert task.cancelled()

    asyncio.run(scenario())
    assert row(created['id']).last_result == schedules.STOPPED
    shown = schedules.list_schedules('alice')[0]
    assert shown['last_state'] == 'cancelled' and not shown['running'] and schedules._tasks == {}


def _rule(sessions, owner, *, long_ago):
    stamp = long_ago.isoformat()
    settings = {
        'sender': 'anna@example.test',
        'draft': True,
        'task': False,
        'calendar': False,
        'background': True,
        'started': stamp,
        'through': stamp,
        'revision': uuid.uuid4().hex,
        'continuation': 'old-page',
    }
    with sessions() as db:
        db.add(
            PendingExternalAction(
                id=uuid.uuid4().hex,
                owner=owner,
                session_id='mail-' + 'a' * 64,
                domain=mail_workflows._RULE,
                action='incoming',
                payload=json.dumps(settings),
                status='enabled',
            )
        )
        db.commit()


def test_mail_rules_wait_while_paused_and_go_on_where_they_stood(database, monkeypatch):
    monkeypatch.setattr(mail_workflows, 'mail_reading_allowed', lambda owner: True)
    monkeypatch.setattr(mail_workflows, '_managed', lambda db, owner, account: None)
    now = datetime.now(timezone.utc)
    long_ago = now - timedelta(days=3)
    _rule(database, 'alice', long_ago=long_ago)
    automation_pause.pause('alice')
    assert mail_workflows._background_candidate(lambda owner: True, now) == (None, False)

    automation_pause.resume('alice')
    (owner, _, _, settings), scan = mail_workflows._background_candidate(lambda owner: True, now)
    assert owner == 'alice' and scan
    # No mail is lost: the window and the page still stand where they stood before the pause.
    assert datetime.fromisoformat(settings['through']) == long_ago
    assert datetime.fromisoformat(settings['started']) == long_ago
    assert settings['continuation'] == 'old-page'


def test_alle_anhalten_ends_a_mail_rule_run_and_its_mail_stays_queued(database, monkeypatch):
    turns = []

    async def turn(owner, mailbox, rule_id, settings, authorize, *, scan=True):
        turns.append(owner)
        await asyncio.sleep(30)  # reading the mail or asking the model

    monkeypatch.setattr(mail_workflows, '_rule_turn', turn)

    async def scenario():
        alice = asyncio.create_task(mail_workflows._run_rule('alice', 'box', 'rule', {}, lambda: None))
        bob = asyncio.create_task(mail_workflows._run_rule('bob', 'box', 'rule', {}, lambda: None))
        await asyncio.sleep(0.05)
        await mail_workflows.stop_runs('alice')
        result = await alice
        assert not bob.done()
        bob.cancel()
        return result

    assert asyncio.run(scenario()) == {'queued': 0, 'processed': 0, 'paused': mail_workflows.ALL_PAUSED}
    assert turns == ['alice', 'bob'] and mail_workflows._running == {}


def test_a_mail_rule_asks_no_model_once_all_is_paused(monkeypatch):
    asked = []

    async def answer(owner, messages, record):
        asked.append(owner)
        return {'text': '{"draft": "", "task": "", "task_quote": ""}'}

    async def model(owner):
        return {'kind': 'cloud'}

    monkeypatch.setattr(mail_workflows, 'local_mail_answer', answer)
    monkeypatch.setattr(mail_workflows, '_offline_model', model)
    monkeypatch.setattr(mail_workflows, 'current', lambda owner, record: True)
    rule = {'draft': True, 'task': False}
    asyncio.run(mail_workflows._prepare_model('alice', rule, 'Hallo', 'Text', lambda: None))
    automation_pause.pause('alice')
    with pytest.raises(mail_workflows._AllPaused):
        asyncio.run(mail_workflows._prepare_model('alice', rule, 'Hallo', 'Text', lambda: None))
    assert asked == ['alice']


def test_the_morning_briefing_waits_and_is_not_prepared_afterwards(database, monkeypatch):
    built = []
    monkeypatch.setattr(briefing_schedule, 'to_answer', lambda *args, **kwargs: {'state': 'none', 'items': []})
    monkeypatch.setattr(
        briefing_schedule, 'build_briefing', lambda *args, **kwargs: built.append(args) or {'text': 'Guten Morgen!'}
    )
    with database() as db:
        db.add(
            BriefingSchedule(owner='alice', enabled=True, local_time='00:00', timezone_name='UTC', revision='a' * 32)
        )
        db.commit()
    now = datetime.now(timezone.utc).replace(hour=12)
    automation_pause.pause('alice')
    paused_since('alice', 25)  # today's time (00:00) fell into the pause
    briefing_schedule.prepare_due(now)
    assert built == []

    automation_pause.resume('alice')
    briefing_schedule.prepare_due(now)
    assert built == []
    with database() as db:
        saved = db.get(BriefingSchedule, 'alice')
        today = now.date().isoformat()
        assert (saved.ready_day, saved.opened_day, saved.text) == (today, today, None)
        assert briefing_schedule._public(saved, now)['ready_day'] is None
    # The next day it runs at its time again.
    briefing_schedule.prepare_due(now + timedelta(days=1))
    assert len(built) == 1


@pytest.mark.parametrize(
    'paused_at, resumed_at, recent_days, next_day',
    [
        ('06:30', '06:40', [], '2026-12-14'),  # before today's time: it still rings
        ('06:50', '07:32', [], '2026-12-15'),  # today's time fell into the pause, nothing prepared it: skipped
        # Due before the pause began, so not skipped; the phone keeps a ``recent`` one only if it still holds it.
        ('07:10', '07:32', ['2026-12-14'], '2026-12-15'),
    ],
)
def test_the_phones_briefing_alarms_go_while_paused(
    database, monkeypatch, paused_at, resumed_at, recent_days, next_day
):
    def berlin(at):
        return datetime.fromisoformat(f'2026-12-14T{at}:00+01:00')

    moment = berlin(paused_at)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(automation_pause, 'datetime', Clock)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: moment.astimezone(timezone.utc))
    with database() as db:
        db.add(
            BriefingSchedule(owner='alice', enabled=True, local_time='07:00', timezone_name=BERLIN, revision='a' * 32)
        )
        db.commit()
    # The Android app sets its briefing alarms from this list and removes those no longer in it.
    assert briefing_schedule.upcoming_notifications(owner='alice')['alarms']
    automation_pause.pause('alice')
    assert briefing_schedule.upcoming_notifications(owner='alice') == {'alarms': [], 'recent': []}
    moment = berlin(resumed_at)
    automation_pause.resume('alice')
    after = briefing_schedule.upcoming_notifications(owner='alice')
    assert [alarm['id'].rsplit(':', 1)[1] for alarm in after['recent']] == recent_days
    assert after['alarms'][0]['id'].rsplit(':', 1)[1] == next_day


def test_an_old_database_without_the_table_is_read_without_creating_it(tmp_path, monkeypatch):
    from sqlalchemy import inspect

    engine = create_engine(f'sqlite:///{tmp_path / "old.sqlite"}')
    # Everything of a database from before „Alle anhalten“, only without its table.
    tables = [table for table in core_database.Base.metadata.sorted_tables if table.name != 'myai_automation_pause']
    core_database.Base.metadata.create_all(engine, tables=tables)
    sessions = sessionmaker(bind=engine)
    for module in (core_database, action_log, mail_workflows, briefing_schedule):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    # A read (e.g. inside refresh_closed_notices' open session) creates nothing: nobody is paused there.
    assert automation_pause.paused_owners() == set() and not automation_pause.paused('alice')
    assert automation_pause.state('alice') == {'paused': False, 'since': None, 'other_devices': False}
    assert 'myai_automation_pause' not in inspect(engine).get_table_names()
    # „Alle anhalten“ on such a database makes the table instead of failing; resuming works as well.
    assert automation_pause.pause('alice')['paused']
    assert 'myai_automation_pause' in inspect(engine).get_table_names()
    assert not automation_pause.resume('alice')['paused']
    engine.dispose()


def test_a_deleted_account_takes_its_pause_along():
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from myai.api.auth_routes import setup_auth_routes

    automation_pause.switch('bob', True)  # the wish for all devices, in the preferences
    automation_pause.switch('alice', True)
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
    assert automation_pause.paused_owners() == {'alice'}
    # Paket P: the wish goes too; the next start pauses no account of that name again.
    assert automation_pause.stored_wish('bob') is None and automation_pause.stored_wish('alice')['paused']
    automation_pause.follow_all(lambda owner: owner == 'alice')
    assert automation_pause.paused_owners() == {'alice'}
    assert automation_pause.state('bob')['paused'] is False


def test_at_the_start_a_wish_of_an_account_that_is_gone_does_nothing():
    _store_wish('gone', True, datetime.now(timezone.utc))
    automation_pause.pause('old')  # left from before, the account no longer exists
    automation_pause.forget_owner('old')
    automation_pause.follow_all(lambda owner: owner == 'alice')
    assert automation_pause.paused_owners() == set()
    assert automation_pause.stored_wish('old') is None


def test_a_renamed_account_keeps_its_pause_under_the_new_name_only(tmp_path):
    from myai.base.auth import AuthManager
    from test_auth_display_name import _client

    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1')
    assert auth.create_user('Lena', 'Testpasswort1')
    automation_pause.switch('lena', True)
    with _client(auth) as client:
        response = client.put('/api/auth/users/lena/rename', json={'username': 'Helena'})
    assert response.status_code == 200, response.text
    assert automation_pause.paused_owners() == {'helena'}
    assert automation_pause.stored_wish('helena')['paused'] and automation_pause.stored_wish('lena') is None
    # Neither the next start nor a new „Lena“ brings a pause back under the old name.
    automation_pause.follow_all(lambda owner: owner in auth.users)
    assert automation_pause.paused_owners() == {'helena'}
    automation_pause.switch('helena', False)
    assert automation_pause.paused_owners() == set()


def test_a_wish_arriving_from_another_thread_ends_a_run_on_the_servers_loop(monkeypatch):
    """The device sync runs in its own thread: ``stop_soon`` ends the person's run on the server's event loop."""
    import threading
    import time

    created, _ = schedules.create('alice', plan())

    async def execute(app, item):
        await asyncio.sleep(60)

    monkeypatch.setattr(schedules, 'execute', execute)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:

        async def start():
            return schedules._start(None, schedules.reserve('alice', created['id'], trigger=schedules.DUE))

        task = asyncio.run_coroutine_threadsafe(start(), loop).result(5)
        monkeypatch.setattr(automation_pause, '_loop', loop)
        automation_pause.stop_soon('alice')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not task.done():
            time.sleep(0.02)
        assert task.cancelled()
        assert row(created['id']).last_result == schedules.STOPPED
        # Without a running loop (a test, the timer process) nothing runs that could be ended; nothing fails.
        monkeypatch.setattr(automation_pause, '_loop', None)
        automation_pause.stop_soon('alice')
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


def test_route_reads_and_switches_the_pause(monkeypatch):
    app = FastAPI()
    app.include_router(automation_pause.router)
    monkeypatch.setattr(automation_pause, '_owner', lambda request: 'alice')
    with TestClient(app) as client:
        assert client.get('/api/myai/assistant/automations/pause').json() == {
            'paused': False,
            'since': None,
            'other_devices': False,
        }
        paused = client.put('/api/myai/assistant/automations/pause', json={'paused': True}).json()
        assert paused['paused'] and paused['since']
        # Paket P: the switch is the wish for every device of the account (in the preferences, device sync 37).
        wish = automation_pause.stored_wish('alice')
        assert wish['paused'] is True
        assert client.put('/api/myai/assistant/automations/pause', json={'paused': 'ja'}).status_code == 422
        assert client.put('/api/myai/assistant/automations/pause', json={'paused': False}).json()['paused'] is False
        assert automation_pause.stored_wish('alice')['paused'] is False
        assert automation_pause.stored_wish('alice')['at'] > wish['at']


def _store_wish(owner, paused, at):
    from myai.api.prefs_routes import _update_for_user

    wish = {'paused': paused, 'at': at.isoformat(timespec='microseconds')}
    _update_for_user(owner, lambda prefs: prefs.update({automation_pause.WISH: wish}), inherit_legacy=False)


def test_a_switch_is_never_older_than_the_wish_this_device_holds():
    # A wish from another device whose clock runs ahead: the switch here still counts as the newer one.
    ahead = datetime.now(timezone.utc) + timedelta(hours=1)
    _store_wish('alice', True, ahead)
    assert automation_pause.follow('alice') == 'paused'
    automation_pause.switch('alice', False)
    assert automation_pause.stored_wish('alice')['at'] > ahead.isoformat(timespec='microseconds')
    assert not automation_pause.paused('alice')


def test_at_the_start_what_arrived_takes_effect_and_an_old_pause_becomes_the_wish():
    now = datetime.now(timezone.utc)
    _store_wish('alice', True, now)  # arrived with the sync, the device stopped before following it
    automation_pause.pause('bob')  # paused before Paket P: only on this device, no wish yet
    automation_pause.pause('carol')
    _store_wish('carol', False, now)  # resumed on another device meanwhile
    automation_pause.follow_all()
    assert automation_pause.paused_owners() == {'alice', 'bob'}
    assert automation_pause.stored_wish('bob')['paused'] is True
    # Following again changes nothing.
    assert [automation_pause.follow(owner) for owner in ('alice', 'bob', 'carol')] == [None, None, None]
