import asyncio
import atexit
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
TEST_PROFILE = TemporaryDirectory(prefix='myai-productivity-test-')
DATA = Path(TEST_PROFILE.name)
os.environ['ODYSSEUS_DATA_DIR'] = str(DATA)
os.environ['DATABASE_URL'] = f'sqlite:///{DATA / "productivity.sqlite"}'
os.environ['MYAI_SYNTHETIC_DEMO'] = '1'

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from myai.app.brain_database import open_database

open_database()  # P05: the synthetic store opens explicitly, importing opens nothing
from myai.base.database import CalendarCal, CalendarEvent, Note, SessionLocal, engine
from myai.briefing import router
from myai.app import briefing_schedule
from myai.api.calendar_routes import setup_calendar_routes
from myai.engine.tools.calendar import do_manage_calendar
from myai.engine.tools.notes import do_manage_notes

# Close pooled SQLite connections before the temporary profile is removed on Windows.
atexit.register(engine.dispose)


@pytest.fixture(autouse=True)
def synthetic_db():
    for table in (CalendarEvent.__table__, CalendarCal.__table__, Note.__table__):
        table.drop(engine, checkfirst=True)
    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__):
        table.create(engine)
    yield


def run(tool, args, owner='alice'):
    return asyncio.run(tool(json.dumps(args), owner=owner))


def setup_data():
    db = SessionLocal()
    db.add_all([CalendarCal(id='a', owner='alice', name='Alice'), CalendarCal(id='b', owner='bob', name='Bob')])
    db.flush()
    db.add_all(
        [
            Note(
                id='long-note',
                owner='alice',
                title='Lang',
                content='A' * 200 + '\nEnde',
                note_type='note',
                archived=False,
            ),
            Note(id='bob-note', owner='bob', title='Geheim', content='fremd', archived=False),
            Note(id='task', owner='alice', title='Aufgabe', board_status='doing', note_type='note', archived=False),
            Note(
                id='done',
                owner='alice',
                title='Fertig',
                board_status='done',
                note_type='checklist',
                items='[{"text":"offen","done":false}]',
                archived=False,
            ),
            Note(id='arch', owner='alice', title='Archiv', board_status='todo', archived=True),
            Note(
                id='check',
                owner='alice',
                title='Liste',
                note_type='checklist',
                archived=False,
                items='[{"text":"offen","done":false},{"text":"fertig","done":true}]',
            ),
            CalendarEvent(
                uid='repeat',
                calendar_id='a',
                summary='Serie',
                dtstart=datetime(2025, 1, 1, 9),
                dtend=datetime(2025, 1, 1, 10),
                rrule='FREQ=DAILY',
                recurrence_exdates='["2025-01-03T09:00"]',
            ),
            CalendarEvent(
                uid='utc',
                calendar_id='a',
                summary='UTC',
                dtstart=datetime(2025, 3, 29, 23, 30),
                dtend=datetime(2025, 3, 30, 0, 30),
                is_utc=True,
            ),
            CalendarEvent(
                uid='foreign',
                calendar_id='b',
                summary='Fremd',
                dtstart=datetime(2025, 1, 2, 9),
                dtend=datetime(2025, 1, 2, 10),
            ),
        ]
    )
    db.commit()
    db.close()


def test_note_view_and_owner():
    setup_data()
    result = run(do_manage_notes, {'action': 'view', 'id': 'long-note'})
    assert 'A' * 200 + '\nEnde' in result['results']
    assert 'A' * 100 not in run(do_manage_notes, {'action': 'list'})['results']
    assert run(do_manage_notes, {'action': 'view', 'id': 'bob-note'})['exit_code'] == 1


def test_task_list_shows_status_and_due_date_and_search_takes_every_word():
    # Funktionsprüfung 3.12.: without the due date the model opened every task and hit the tool limit.
    db = SessionLocal()
    db.add_all(
        [
            Note(
                id='rechnung',
                owner='alice',
                title='Rechnung Stadtwerke 84,20 € überweisen',
                note_type='todo',
                board_status='todo',
                due_date='2026-12-15T00:00:00+01:00',
                archived=False,
            ),
            Note(
                id='reifen',
                owner='alice',
                title='Winterreifen wechseln',
                note_type='todo',
                board_status='doing',
                due_date='2026-12-05T14:30:00+01:00',
                archived=False,
            ),
            Note(
                id='frei',
                owner='alice',
                title='Steuer sortieren',
                note_type='todo',
                board_status='todo',
                archived=False,
            ),
        ]
    )
    db.commit()
    db.close()
    tasks = lambda args: asyncio.run(do_manage_notes(json.dumps(args), owner='alice', tasks_only=True))  # noqa: E731
    listed = tasks({'action': 'list', 'open_only': True})['results']
    assert '**Rechnung Stadtwerke 84,20 € überweisen** [todo] (due Tue 2026-12-15)' in listed
    assert '**Winterreifen wechseln** [doing] (due Sat 2026-12-05 14:30)' in listed
    assert '**Steuer sortieren** [todo]\n' in listed + '\n' and 'Steuer sortieren** [todo] (due' not in listed
    assert '(due Tue 2026-12-15)' in tasks({'action': 'view', 'id': 'rechnung'})['results']
    found = tasks({'action': 'search', 'query': 'Stadtwerke Rechnung'})['results']
    assert 'Rechnung Stadtwerke' in found and 'Winterreifen' not in found


def test_recurrence_overlap_exdate_and_owner():
    setup_data()
    args = {'action': 'list_events', 'start': '2025-01-02T00:00:00', 'end': '2025-01-03T00:00:00'}
    result = run(do_manage_calendar, args)
    assert [x['uid'] for x in result['events']] == ['repeat::2025-01-02T09:00']
    args.update(start='2025-01-03T00:00:00', end='2025-01-04T00:00:00')
    assert not run(do_manage_calendar, args)['events']


def test_briefing_auth_tasks_and_dst():
    setup_data()
    app = FastAPI()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        if request.headers.get('x-user'):
            request.state.current_user = request.headers['x-user']
        return await call_next(request)

    app.include_router(router)
    client = TestClient(app)
    assert client.get('/api/myai/briefing').status_code == 401
    response = client.get('/api/myai/briefing?day=2025-03-30&tz=Europe/Berlin', headers={'x-user': 'alice'})
    assert response.status_code == 200
    data = response.json()
    assert {t['id'] for t in data['tasks']} == {'task', 'check'}
    assert [i['text'] for t in data['tasks'] if t['id'] == 'check' for i in t['items']] == ['offen']
    assert 'utc' in {e['uid'] for e in data['events']}
    assert client.get('/api/myai/briefing?tz=Not/AZone', headers={'x-user': 'alice'}).status_code == 422
    db = SessionLocal()
    for day, start, end in [
        ('winter', datetime(2025, 1, 1, 23), datetime(2025, 1, 2, 23)),
        ('summer', datetime(2025, 7, 1, 22), datetime(2025, 7, 2, 22)),
    ]:
        db.add(
            CalendarEvent(
                uid=day + '-inside',
                calendar_id='a',
                summary=day,
                dtstart=start,
                dtend=start.replace(minute=30),
                is_utc=True,
            )
        )
        db.add(
            CalendarEvent(
                uid=day + '-end', calendar_id='a', summary=day, dtstart=end, dtend=end.replace(minute=30), is_utc=True
            )
        )
    db.commit()
    db.close()
    for date, name in [('2025-01-02', 'winter'), ('2025-07-02', 'summer')]:
        data = client.get(f'/api/myai/briefing?day={date}&tz=Europe/Berlin', headers={'x-user': 'alice'}).json()
        ids = {e['uid'] for e in data['events']}
        assert name + '-inside' in ids and name + '-end' not in ids
    assert client.get('/api/myai/briefing?day=2025-01-02', headers={'x-user': 'bob'}).json()['tasks'] == []


def test_truncation_is_reported():
    setup_data()
    db = SessionLocal()
    db.add(
        CalendarEvent(
            uid='dense',
            calendar_id='a',
            summary='Viele',
            dtstart=datetime(2025, 1, 2),
            dtend=datetime(2025, 1, 2, 0, 0, 1),
            rrule='FREQ=SECONDLY;COUNT=1002',
        )
    )
    db.commit()
    db.close()
    result = run(
        do_manage_calendar, {'action': 'list_events', 'start': '2025-01-02T00:00:00', 'end': '2025-01-02T01:00:00'}
    )
    assert result['truncated'] is True
    assert 'truncated' in result['response']
    assert len([event for event in result['events'] if event['series_uid'] == 'dense']) == 1000


@pytest.fixture
def briefing_client():
    with SessionLocal.begin() as db:
        briefing_schedule.BriefingSchedule.__table__.drop(db.connection(), checkfirst=True)
        briefing_schedule.init_store(db)
    app = FastAPI()

    @app.middleware('http')
    async def identity(request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    app.include_router(router)
    app.include_router(briefing_schedule.router)
    with TestClient(app) as client:
        yield client


def test_scheduled_briefing_generates_once_and_keeps_snapshot_local(briefing_client, monkeypatch):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    app = briefing_client
    now = datetime(2025, 1, 2, 6, 29, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    data = {'enabled': True, 'local_time': '07:30', 'timezone': 'Europe/Berlin'}
    assert app.get(url).status_code == 401
    assert app.get(url, headers=headers).json()['enabled'] is False
    assert app.put(url, headers=headers, json={**data, 'local_time': '25:00'}).status_code == 422
    assert app.put(url, headers=headers, json={**data, 'timezone': 'Nowhere/Invalid'}).status_code == 422
    assert app.put(url, headers=headers, json=data).json()['ready_day'] is None
    briefing_schedule.prepare_due(now)
    assert app.post(url + '/open', headers=headers).status_code == 404

    now = now.replace(minute=30)
    briefing_schedule.prepare_due(now)
    assert app.get(url, headers=headers).json()['ready_day'] == '2025-01-02'
    assert app.post(url + '/open', headers={'x-user': 'bob'}).status_code == 404
    shown = app.post(url + '/open', headers=headers).json()
    assert 'Aufgabe' in shown['text'] and 'Serie' in shown['text'] and 'Fremd' not in shown['text']
    assert shown['day'] == '2025-01-02'
    assert app.get(url, headers=headers).json()['ready_day'] is None

    with SessionLocal.begin() as db:
        db.get(Note, 'task').title = 'Später bearbeitet'
    assert app.put(url, headers=headers, json=data).status_code == 200
    briefing_schedule.prepare_due(now)
    assert app.post(url + '/open', headers=headers).json() == shown

    now = now.replace(day=3)
    briefing_schedule.prepare_due(now)
    assert app.get(url, headers=headers).json()['ready_day'] == '2025-01-03'
    assert 'Später bearbeitet' in app.post(url + '/open', headers=headers).json()['text']
    assert app.put(url, headers=headers, json={**data, 'enabled': False}).json()['enabled'] is False
    now = now.replace(day=4)
    briefing_schedule.prepare_due(now)
    assert app.post(url + '/open', headers=headers).status_code == 404


def test_opening_the_briefing_catches_up_before_the_scheduler_ticks(briefing_client, monkeypatch):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 6, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    plan = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC'}
    for owner in ('alice', 'bob'):
        briefing_client.put(url, headers={'x-user': owner}, json=plan).raise_for_status()
    assert briefing_client.post(url + '/open?unopened_only=true', headers=headers).status_code == 204

    # The tab opened yesterday and the device has just resumed after today's trigger.
    now = now.replace(day=3, hour=11)
    response = briefing_client.post(url + '/open?unopened_only=true', headers=headers)
    response.raise_for_status()
    briefing = response.json()
    assert briefing['day'] == '2025-01-03' and 'Aufgabe' in briefing['text']
    assert briefing_client.get(url, headers=headers).json()['ready_day'] is None
    assert briefing_client.post(url + '/open?unopened_only=true', headers=headers).status_code == 204
    assert briefing_client.post(url + '/open', headers=headers).json() == briefing
    with SessionLocal() as db:
        assert db.get(briefing_schedule.BriefingSchedule, 'bob').ready_day is None


def test_rescheduling_an_opened_briefing_keeps_it_read_until_tomorrow(briefing_client, monkeypatch):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    plan = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC'}
    briefing_client.put(url, headers=headers, json=plan).raise_for_status()
    opened = briefing_client.post(url + '/open', headers=headers)
    opened.raise_for_status()

    later = {**plan, 'local_time': '09:00'}
    assert briefing_client.put(url, headers=headers, json=later).json()['ready_day'] is None
    assert briefing_client.post(url + '/open', headers=headers).json() == opened.json()
    for enabled in (False, True):
        briefing_client.put(url, headers=headers, json={**later, 'enabled': enabled}).raise_for_status()
    projection = briefing_client.get(url + '/notifications', headers=headers).json()
    assert projection['alarms'][0]['at'] == '2025-01-03T09:00:00+00:00'
    now = now.replace(hour=9)
    assert briefing_client.post(url + '/open?unopened_only=true', headers=headers).status_code == 204
    now = now.replace(day=3)
    assert briefing_client.post(url + '/open?unopened_only=true', headers=headers).json()['day'] == '2025-01-03'


@pytest.mark.parametrize(
    ('month', 'day', 'first', 'later'),
    [
        (3, 30, (0, 59), (1, 0)),
        (10, 26, (0, 29), (0, 30)),
    ],
)
def test_briefing_schedule_across_dst(briefing_client, monkeypatch, month, day, first, later):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, month, day, *first, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    data = {'enabled': True, 'local_time': '02:30', 'timezone': 'Europe/Berlin'}
    assert briefing_client.put(url, headers=headers, json=data).status_code == 200
    briefing_schedule.prepare_due(now)
    assert briefing_client.get(url, headers=headers).json()['ready_day'] is None
    upcoming = briefing_client.get(url + '/notifications', headers=headers).json()
    alarm = upcoming['alarms'][0]
    assert set(alarm) == {'id', 'at'}
    assert alarm['at'] == now.replace(hour=later[0], minute=later[1]).isoformat()
    assert len(upcoming['alarms']) == 30 and not upcoming['recent']
    now = now.replace(hour=later[0], minute=later[1])
    briefing_schedule.prepare_due(now)
    shown = briefing_client.post(url + '/open', headers=headers).json()
    assert shown['day'] == now.date().isoformat()
    assert briefing_client.get(url + '/notifications', headers=headers).json()['recent'] == []
    now = now.replace(hour=now.hour + 1)
    briefing_schedule.prepare_due(now)
    assert briefing_client.get(url, headers=headers).json()['ready_day'] is None


def test_briefing_notice_projection_clears_after_disabling_and_is_owner_scoped(briefing_client, monkeypatch):
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 8, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    data = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC'}
    assert briefing_client.put(url, headers=headers, json=data).status_code == 200
    projection = briefing_client.get(url + '/notifications', headers=headers).json()
    assert len(projection['alarms']) == 29
    assert [item['at'] for item in projection['recent']] == ['2025-01-02T08:00:00+00:00']
    assert briefing_client.get(url + '/notifications').status_code == 401
    assert briefing_client.get(url + '/notifications', headers={'x-user': 'bob'}).json() == {'alarms': [], 'recent': []}
    assert briefing_client.put(url, headers=headers, json={**data, 'enabled': False}).status_code == 200
    assert briefing_client.get(url + '/notifications', headers=headers).json() == {'alarms': [], 'recent': []}


def test_desktop_notice_waits_for_the_snapshot_and_is_once_per_day(briefing_client, monkeypatch):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    monkeypatch.setattr(briefing_schedule, 'notice_command', lambda: ['synthetic-desktop'])
    sent = []
    monkeypatch.setattr(briefing_schedule, 'notify_desktop', lambda: sent.append(now) or True)
    data = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC'}
    assert briefing_client.put(url, headers={'x-user': 'bob'}, json=data).json()['desktop_notice'] is False
    plan = briefing_client.put(url, headers=headers, json={**data, 'desktop_notice': True}).json()
    assert plan['desktop_notice_available'] and plan['desktop_notice']

    briefing_schedule.notify_ready(now)
    assert not sent
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    briefing_schedule.notify_ready(now)
    assert len(sent) == 1
    assert briefing_client.get(url, headers=headers).json()['ready_day'] == '2025-01-02'

    now = now.replace(day=3)
    assert briefing_client.put(url, headers=headers, json=data).json()['desktop_notice'] is True
    briefing_schedule.prepare_due(now)
    assert briefing_client.post(url + '/open', headers=headers).status_code == 200
    briefing_schedule.notify_ready(now)
    assert len(sent) == 1

    now = now.replace(day=4)
    assert (
        briefing_client.put(url, headers=headers, json={**data, 'desktop_notice': False}).json()['desktop_notice']
        is False
    )
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    assert len(sent) == 1


def test_explicit_closed_notice_uses_only_instants_and_does_not_repeat_after_unlock(
    briefing_client, monkeypatch, tmp_path
):
    from myai.app import desktop_closed_notice as closed_notice

    setup_data()
    path = tmp_path / closed_notice.FILENAME
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    monkeypatch.setattr(closed_notice, 'notice_command', lambda: ['synthetic-desktop'])
    monkeypatch.setattr(briefing_schedule, 'notice_command', lambda: ['synthetic-desktop'])
    calls = []
    monkeypatch.setattr(closed_notice, 'notify_desktop', lambda *, locked: calls.append(locked) or True)
    monkeypatch.setattr(briefing_schedule, 'notify_desktop', lambda: calls.append(False) or True)
    now = datetime(2025, 3, 30, 0, 59, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    data = {'enabled': True, 'local_time': '02:30', 'timezone': 'Europe/Berlin', 'desktop_notice': True}
    assert not briefing_client.put(url, headers=headers, json=data).json()['closed_desktop_notice']
    assert not path.exists()
    assert briefing_client.put(url, headers=headers, json={**data, 'closed_desktop_notice': True}).json()[
        'closed_desktop_notice'
    ]
    assert not briefing_client.get(url, headers={'x-user': 'bob'}).json()['closed_desktop_notice']
    raw = path.read_text(encoding='utf-8')
    assert not any(value in raw for value in ('alice', 'Europe/Berlin', '02:30', 'Aufgabe'))
    [plan] = closed_notice.load(path).values()
    assert len(plan['at']) == 30
    assert plan['at'][0] == int(now.replace(hour=1, minute=0).timestamp())  # spring clock gap
    assert not closed_notice.deliver_due(tmp_path, now)
    now = now.replace(hour=1, minute=0)
    assert closed_notice.deliver_due(tmp_path, now)
    assert not closed_notice.deliver_due(tmp_path, now)
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    assert briefing_client.get(url, headers=headers).json()['ready_day'] == '2025-03-30'
    assert calls == [True]
    assert not briefing_client.put(url, headers=headers, json={**data, 'closed_desktop_notice': False}).json()[
        'closed_desktop_notice'
    ]
    assert not path.exists()
    assert not closed_notice.deliver_due(tmp_path, now)


@pytest.mark.parametrize('locked_first', [False, True])
@pytest.mark.parametrize('first_outcome', [False, None], ids=['unavailable', 'uncertain'])
def test_briefing_notice_retries_only_definite_failures(
    briefing_client, monkeypatch, tmp_path, locked_first, first_outcome
):
    from myai.app import desktop_closed_notice as closed_notice

    path = tmp_path / closed_notice.FILENAME
    now = datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    for module in (closed_notice, briefing_schedule):
        monkeypatch.setattr(module, 'notice_command', lambda: ['synthetic-desktop'])
    calls = []

    def send_notice(*, locked=False):
        calls.append(locked)
        return first_outcome if len(calls) == 1 else True

    for module in (closed_notice, briefing_schedule):
        monkeypatch.setattr(module, 'notify_desktop', send_notice)
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    briefing_client.put(
        url,
        headers=headers,
        json={
            'enabled': True,
            'local_time': '08:00',
            'timezone': 'UTC',
            'desktop_notice': True,
            'closed_desktop_notice': True,
        },
    ).raise_for_status()
    initial = closed_notice.load(path)
    if locked_first:
        assert not closed_notice.deliver_due(tmp_path, now)
    else:
        briefing_schedule.prepare_due(now)
        briefing_schedule.notify_ready(now)
    assert (closed_notice.load(path) == initial) == (first_outcome is False)

    # Switch runtimes between the first attempt and the next check.
    if locked_first:
        briefing_schedule.prepare_due(now)
        briefing_schedule.notify_ready(now)
    else:
        assert closed_notice.deliver_due(tmp_path, now) == (first_outcome is False)
    assert not closed_notice.deliver_due(tmp_path, now)
    briefing_schedule.notify_ready(now)
    expected = [locked_first, not locked_first] if first_outcome is False else [locked_first]
    assert calls == expected
    assert briefing_client.get(url, headers=headers).json()['ready_day'] == '2025-01-02'


def test_briefing_opened_during_a_failed_notice_is_not_retried(briefing_client, monkeypatch, tmp_path):
    from myai.app import desktop_closed_notice as closed_notice

    path = tmp_path / closed_notice.FILENAME
    now = datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    for module in (closed_notice, briefing_schedule):
        monkeypatch.setattr(module, 'notice_command', lambda: ['synthetic-desktop'])
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    briefing_client.put(
        url,
        headers=headers,
        json={
            'enabled': True,
            'local_time': '08:00',
            'timezone': 'UTC',
            'desktop_notice': True,
            'closed_desktop_notice': True,
        },
    ).raise_for_status()

    def open_then_fail():
        briefing_client.post(url + '/open', headers=headers).raise_for_status()
        return False

    monkeypatch.setattr(briefing_schedule, 'notify_desktop', open_then_fail)
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    assert briefing_client.get(url, headers=headers).json()['ready_day'] is None
    for module in (closed_notice, briefing_schedule):
        monkeypatch.setattr(
            module, 'notify_desktop', lambda **_: pytest.fail('An opened briefing was announced again.')
        )
    briefing_schedule.notify_ready(now)
    assert not closed_notice.deliver_due(tmp_path, now)


def test_briefing_rescheduled_during_a_failed_notice_can_notify_at_the_new_time(briefing_client, monkeypatch, tmp_path):
    from myai.app import desktop_closed_notice as closed_notice

    path = tmp_path / closed_notice.FILENAME
    now = datetime(2025, 1, 2, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    monkeypatch.setattr(briefing_schedule, 'notice_command', lambda: ['synthetic-desktop'])
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    data = {
        'enabled': True,
        'local_time': '08:00',
        'timezone': 'UTC',
        'desktop_notice': True,
        'closed_desktop_notice': True,
    }
    briefing_client.put(url, headers=headers, json=data).raise_for_status()
    sent = []

    def reschedule_then_fail():
        sent.append(now)
        if len(sent) == 1:
            briefing_client.put(url, headers=headers, json={**data, 'local_time': '08:05'}).raise_for_status()
            return False
        return True

    monkeypatch.setattr(briefing_schedule, 'notify_desktop', reschedule_then_fail)
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    [plan] = closed_notice.load(path).values()
    assert plan['through'] == 0
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    assert sent == [now]
    original = now
    now = now.replace(minute=5)
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    briefing_schedule.notify_ready(now)
    assert sent == [original, now]


def test_closed_notice_updates_with_schedule_and_removes_an_absent_owner(briefing_client, monkeypatch, tmp_path):
    from myai.app import desktop_closed_notice as closed_notice

    path = tmp_path / closed_notice.FILENAME
    now = datetime(2025, 1, 2, 8, tzinfo=timezone.utc)
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    data = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC', 'desktop_notice': True}
    briefing_client.put(url, headers=headers, json={**data, 'closed_desktop_notice': True}).raise_for_status()
    (old,) = closed_notice.load(path)
    briefing_client.put(url, headers=headers, json={**data, 'local_time': '10:00'}).raise_for_status()
    [new] = closed_notice.load(path).values()
    assert old not in closed_notice.load(path) and new['at'][0] == int(now.replace(hour=10).timestamp())
    briefing_schedule.refresh_closed_notices(now, owner_exists=lambda _: False)
    assert not path.exists()


def test_closed_notice_already_delivered_is_not_repeated_after_a_time_change(briefing_client, monkeypatch, tmp_path):
    from myai.app import desktop_closed_notice as closed_notice

    path = tmp_path / closed_notice.FILENAME
    now = datetime(2025, 1, 2, 7, 55, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    monkeypatch.setattr(closed_notice, 'path_for_app', lambda: path)
    sent = []
    for module in (closed_notice, briefing_schedule):
        monkeypatch.setattr(module, 'notice_command', lambda: ['synthetic-desktop'])
        monkeypatch.setattr(module, 'notify_desktop', lambda **_: sent.append(now) or True)
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    plan = {
        'enabled': True,
        'local_time': '08:00',
        'timezone': 'UTC',
        'desktop_notice': True,
        'closed_desktop_notice': True,
    }
    briefing_client.put(url, headers=headers, json=plan).raise_for_status()
    now = now.replace(hour=8, minute=0)
    assert closed_notice.deliver_due(tmp_path, now)
    first = now

    # MyAI was reopened and the schedule edited before the first scheduler tick.
    for enabled in (False, True):
        briefing_client.put(
            url,
            headers=headers,
            json={
                **plan,
                'enabled': enabled,
                'local_time': '09:00',
            },
        ).raise_for_status()
    now = now.replace(hour=9)
    assert not closed_notice.deliver_due(tmp_path, now)
    briefing_schedule.prepare_due(now)
    briefing_schedule.notify_ready(now)
    assert briefing_client.get(url, headers=headers).json()['ready_day'] == '2025-01-02'
    assert sent == [first]
    now = now.replace(day=3)
    assert closed_notice.deliver_due(tmp_path, now)
    assert sent == [first, now]


def test_installed_desktop_timer_requires_admin_browser_session_and_explicit_write(
    briefing_client, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    briefing_client.app.state.auth_manager = SimpleNamespace(
        is_admin=lambda owner: owner == 'alice', get_username_for_token=lambda cookie: cookie
    )
    monkeypatch.setattr(briefing_schedule, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(briefing_schedule.desktop_timer, 'installed_profile', lambda directory: directory == tmp_path)
    calls = []

    def command(directory, action):
        assert directory == tmp_path
        calls.append(action)
        return action == 'enable'

    monkeypatch.setattr(briefing_schedule.desktop_timer, 'control_installed', command)
    url = '/api/myai/assistant/briefing/schedule/desktop-timer'
    assert briefing_client.get(url, headers={'x-user': 'alice'}).status_code == 403
    briefing_client.cookies.set('odysseus_session', 'bob')
    assert briefing_client.put(url, headers={'x-user': 'bob'}, json={'enabled': True}).status_code == 403
    briefing_client.cookies.set('odysseus_session', 'alice')
    headers = {'x-user': 'alice'}
    assert briefing_client.put(url, headers=headers, json={'enabled': True, 'data_dir': '/unknown'}).status_code == 422
    assert not calls
    assert briefing_client.get(url, headers=headers).json() == {'available': True, 'enabled': False}
    assert briefing_client.put(url, headers=headers, json={'enabled': True}).json()['enabled'] is True
    assert briefing_client.put(url, headers=headers, json={'enabled': False}).json()['enabled'] is False
    assert calls == ['status', 'enable', 'disable']


def test_previous_briefing_schedule_is_migrated_without_enabling_desktop_notices(briefing_client):
    from sqlalchemy import text

    table = briefing_schedule.BriefingSchedule.__table__
    with SessionLocal.begin() as db:
        table.drop(db.connection())
        db.execute(
            text(
                'CREATE TABLE myai_briefing_schedules (owner VARCHAR PRIMARY KEY, '
                'enabled BOOLEAN NOT NULL, local_time VARCHAR(5) NOT NULL, timezone_name VARCHAR(80) NOT NULL, '
                'revision VARCHAR(32) NOT NULL, ready_day VARCHAR(10), opened_day VARCHAR(10), text TEXT)'
            )
        )
        db.execute(
            text(
                "INSERT INTO myai_briefing_schedules VALUES "
                "('alice', 1, '08:45', 'UTC', 'prior-version', '2025-01-02', NULL, 'synthetic briefing')"
            )
        )
        briefing_schedule.init_store(db)
        briefing_schedule.init_store(db)
        previous = db.get(briefing_schedule.BriefingSchedule, 'alice')
        assert previous.local_time == '08:45' and previous.text == 'synthetic briefing'
        assert previous.desktop_notice is False and previous.notified_day is None


def test_turning_briefing_off_while_running_discards_the_old_result(briefing_client, monkeypatch):
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    data = {'enabled': True, 'local_time': '08:00', 'timezone': 'UTC'}
    assert briefing_client.put(url, headers=headers, json=data).status_code == 200
    build = briefing_schedule.build_briefing

    def disable_during_build(*args, **kwargs):
        assert briefing_client.put(url, headers=headers, json={**data, 'enabled': False}).status_code == 200
        return build(*args, **kwargs)

    monkeypatch.setattr(briefing_schedule, 'build_briefing', disable_during_build)
    briefing_schedule.prepare_due(now)
    assert briefing_client.post(url + '/open', headers=headers).status_code == 404
    with SessionLocal() as db:
        row = db.get(briefing_schedule.BriefingSchedule, 'alice')
        assert row.enabled is False and row.text is None and row.ready_day is None


def test_deleting_occurrence_updates_tool_and_route():
    setup_data()
    app = FastAPI()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        request.state.current_user = 'alice'
        return await call_next(request)

    app.include_router(setup_calendar_routes())
    client = TestClient(app)
    params = {'start': '2025-01-02T00:00:00', 'end': '2025-01-03T00:00:00'}
    assert len(client.get('/api/calendar/events', params=params).json()['events']) == 1
    assert client.delete('/api/calendar/events/repeat::2025-01-02T09:00?scope=occurrence').status_code == 200
    assert client.get('/api/calendar/events', params=params).json()['events'] == []
    assert run(do_manage_calendar, {'action': 'list_events', **params})['events'] == []


def test_an_evening_briefing_is_prepared_for_the_next_day(briefing_client, monkeypatch):
    # Assistants review no. 7: in the evening, not minutes before; from 17:00 the briefing is about tomorrow.
    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 1, 19, 0, tzinfo=timezone.utc)  # 20:00 in Berlin
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    plan = {'enabled': True, 'local_time': '20:00', 'timezone': 'Europe/Berlin'}
    assert briefing_client.put(url, headers=headers, json=plan).json()['evening'] is True
    briefing_schedule.prepare_due(now)
    shown = briefing_client.post(url + '/open', headers=headers).json()
    assert shown['day'] == '2025-01-02'
    assert (
        shown['text'].startswith('Guten Abend! Dein Überblick für morgen, den 02.01.2025:') and 'Serie' in shown['text']
    )


def test_a_prepared_briefing_forgets_mails_when_reading_goes_off(briefing_client, monkeypatch):
    # The prepared text must not keep naming mails after reading went off or the mailbox left.
    from myai.base.database import EmailAccount
    from myai import briefing

    setup_data()
    url = '/api/myai/assistant/briefing/schedule'
    headers = {'x-user': 'alice'}
    now = datetime(2025, 1, 2, 6, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    reading = {'allowed': True}
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: reading['allowed'])

    async def page(owner, account_id, filters, limit, continuation=None):
        mail = {'id': '1', 'from': 'Anna <anna@example.org>', 'subject': 'Geheimes Angebot', 'received': None}
        return [mail], None

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    with SessionLocal.begin() as db:
        EmailAccount.__table__.create(db.connection(), checkfirst=True)
        db.query(EmailAccount).delete()
        db.add(EmailAccount(id='mail-' + 'c' * 64, owner='alice', name='Privat', enabled=True))
    plan = {'enabled': True, 'local_time': '07:30', 'timezone': 'Europe/Berlin'}
    briefing_client.put(url, headers=headers, json=plan).raise_for_status()
    briefing_schedule.prepare_due(now)
    assert 'Geheimes Angebot' in briefing_client.post(url + '/open', headers=headers).json()['text']
    # Reading off: opening again shows no mail, only why the section is missing.
    reading['allowed'] = False
    shown = briefing_client.post(url + '/open', headers=headers).json()['text']
    assert 'Geheimes Angebot' not in shown and briefing.READING_OFF in shown
    # Switching reading off (or removing the mailbox) also clears the stored text right away.
    reading['allowed'] = True
    briefing_schedule.forget_mail('alice')
    briefing_schedule.prepare_due(now)
    assert 'Geheimes Angebot' in briefing_client.post(url + '/open', headers=headers).json()['text']
    briefing_schedule.forget_mail('alice')
    with SessionLocal() as db:
        row = db.get(briefing_schedule.BriefingSchedule, 'alice')
        assert row.text is None and row.ready_day is None
    with SessionLocal.begin() as db:
        db.query(EmailAccount).delete()
    shown = briefing_client.post(url + '/open', headers=headers).json()['text']
    assert 'Darauf solltest du antworten' not in shown and 'Aufgabe' in shown


def test_reading_that_goes_off_while_the_mailboxes_answer_is_checked_before_saving(briefing_client, monkeypatch):
    # Right and mailboxes are checked again inside the gate, just before the write.
    from myai.base.database import EmailAccount
    from myai import briefing

    setup_data()
    now = datetime(2025, 1, 2, 6, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(briefing_schedule, '_now', lambda: now)
    answers = iter([True, False])
    monkeypatch.setattr('myai.mail_accounts.mail_reading_allowed', lambda owner: next(answers, False))

    async def page(owner, account_id, filters, limit, continuation=None):
        return [{'id': '1', 'from': 'Anna <anna@example.org>', 'subject': 'Geheimes Angebot', 'received': None}], None

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    with SessionLocal.begin() as db:
        EmailAccount.__table__.create(db.connection(), checkfirst=True)
        db.query(EmailAccount).delete()
        db.add(EmailAccount(id='mail-' + 'd' * 64, owner='alice', name='Privat', enabled=True))
    plan = {'enabled': True, 'local_time': '07:30', 'timezone': 'Europe/Berlin'}
    briefing_client.put(
        '/api/myai/assistant/briefing/schedule', headers={'x-user': 'alice'}, json=plan
    ).raise_for_status()
    briefing_schedule.prepare_due(now)
    with SessionLocal() as db:
        text = db.get(briefing_schedule.BriefingSchedule, 'alice').text
    assert 'Geheimes Angebot' not in text and briefing.READING_OFF in text
    with SessionLocal.begin() as db:
        db.query(EmailAccount).delete()
