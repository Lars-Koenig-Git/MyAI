import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from test_productivity import synthetic_db  # isolated synthetic SQLite fixture
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from myai.base.database import CalendarCal, CalendarEvent, Note, SessionLocal
from myai.reminders import reminder_occurrences, upcoming_calendar_alarm_projection, router
from myai.api.calendar_routes import setup_calendar_routes
from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only


def app_client():
    app = FastAPI()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        if request.headers.get('x-user'):
            request.state.current_user = request.headers['x-user']
        return await call_next(request)

    app.include_router(router)
    app.include_router(setup_calendar_routes())
    return TestClient(app)


def due(owner, now):
    # What became due in the last minute, as the PC's reminder clock reads it.
    db = SessionLocal()
    try:
        return reminder_occurrences(db, owner, ZoneInfo('Europe/Berlin'), now - timedelta(seconds=60), now)
    finally:
        db.close()


def upcoming(owner, now):
    db = SessionLocal()
    try:
        return upcoming_calendar_alarm_projection(db, owner, ZoneInfo('Europe/Berlin'), now)
    finally:
        db.close()


def test_route_persistence_user_scope_recurrence_cancel_and_delete():
    db = SessionLocal()
    db.add_all(
        [
            CalendarCal(id='alice', owner='alice', name='Alice', source='local'),
            CalendarCal(id='bob', owner='bob', name='Bob', source='local'),
        ]
    )
    db.commit()
    db.close()
    client = app_client()
    alice = {'x-user': 'alice'}
    bob = {'x-user': 'bob'}
    endpoint = '/api/calendar/events'
    series = {
        'summary': 'Wochenserie',
        'dtstart': '2026-03-22T10:00:00',
        'dtend': '2026-03-22T11:00:00',
        'rrule': 'FREQ=WEEKLY',
        'calendar_href': 'alice',
        'reminder_minutes': 10,
    }
    created = client.post(endpoint, json=series, headers=alice)
    assert created.status_code == 200, created.text
    uid = created.json()['uid']
    no_alarm = dict(series, summary='Ohne', reminder_minutes=None)
    assert client.post(endpoint, json=no_alarm, headers=alice).status_code == 200
    foreign = dict(series, summary='Bob', calendar_href='bob')
    assert client.post(endpoint, json=foreign, headers=bob).status_code == 200
    now = datetime(2026, 3, 29, 7, 50, 30, tzinfo=timezone.utc)  # 09:50 local after DST change
    assert [(r['id'], r['when']) for r in due('alice', now)] == [(uid + '::2026-03-29T10:00', '10:00')]
    assert len(due('bob', now)) == 1 and due('bob', now)[0]['id'] != due('alice', now)[0]['id']
    assert due('alice', datetime(2026, 3, 29, 7, 49, 59, tzinfo=timezone.utc)) == []
    assert client.put(f'{endpoint}/{uid}', json={'reminder_minutes': None}, headers=alice).status_code == 200
    assert due('alice', now) == []
    assert client.put(f'{endpoint}/{uid}', json={'reminder_minutes': 10}, headers=alice).status_code == 200
    assert client.delete(f'{endpoint}/{uid}::2026-03-29T10:00?scope=occurrence', headers=alice).status_code == 200
    assert due('alice', now) == []
    assert client.delete(f'{endpoint}/{uid}', headers=alice).status_code == 200
    assert due('alice', datetime(2026, 4, 5, 7, 50, 30, tzinfo=timezone.utc)) == []
    assert client.get('/api/myai/assistant/reminders/upcoming?tz=Europe/Berlin').status_code == 401
    assert client.get('/api/myai/assistant/reminders/upcoming?tz=bad', headers=alice).status_code == 422


def test_invalid_and_null_update():
    client = app_client()
    h = {'x-user': 'alice'}
    event = {'summary': 'Test', 'dtstart': '2026-03-29T10:00:00', 'reminder_minutes': 0}
    result = client.post('/api/calendar/events', json=event, headers=h)
    assert result.status_code == 200
    uid = result.json()['uid']
    assert client.put(f'/api/calendar/events/{uid}', json={'summary': 'Neu'}, headers=h).status_code == 200
    db = SessionLocal()
    assert db.query(CalendarEvent).filter_by(uid=uid).one().reminder_minutes == 0
    db.close()
    assert client.put(f'/api/calendar/events/{uid}', json={'reminder_minutes': -1}, headers=h).status_code == 422
    assert client.put(f'/api/calendar/events/{uid}', json={'reminder_minutes': None}, headers=h).status_code == 200
    db = SessionLocal()
    assert db.query(CalendarEvent).filter_by(uid=uid).one().reminder_minutes is None
    db.close()


def test_agent_explicit_zero_update_clear_and_no_reminder_note():
    from myai.engine.user_time import bind_user_timezone

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone('Europe/Berlin'):

                async def call(**kw):
                    return await do_manage_calendar(json.dumps(kw), owner='alice')

                result = await call(
                    action='create_event', summary='Agententermin', dtstart='2026-03-29T10:00:00', reminder_minutes=0
                )
                assert result['exit_code'] == 0 and 'als Mitteilung' in result['response']
                uid = result['uid']
                assert [r['id'] for r in due('alice', datetime(2026, 3, 29, 8, 0, 30, tzinfo=timezone.utc))] == [uid]
                assert (await call(action='update_event', uid=uid, reminder_minutes=None))['exit_code'] == 0
                assert due('alice', datetime(2026, 3, 29, 8, 0, 30, tzinfo=timezone.utc)) == []
                assert (await call(action='update_event', uid=uid, reminder_minutes=True))['exit_code'] != 0
                # Funktionsprüfung 3.12.: the model sent the minutes as text and the reminder was lost.
                assert (await call(action='update_event', uid=uid, reminder_minutes='15'))['exit_code'] == 0
                for wrong in ('fünfzehn', '-5', '15.5', '20000', ''):
                    assert (await call(action='update_event', uid=uid, reminder_minutes=wrong))['exit_code'] != 0
                text = await call(
                    action='create_event', summary='Jonas anrufen', dtstart='2026-03-27T09:30:00', reminder_minutes='0'
                )
                assert text['exit_code'] == 0 and 'Erinnerung 0 Minuten vorher' in text['response']
                db = SessionLocal()
                try:
                    assert db.query(Note).count() == 0
                    assert db.query(CalendarEvent).filter_by(uid=uid).one().reminder_minutes == 15
                    assert db.query(CalendarEvent).filter_by(uid=text['uid']).one().reminder_minutes == 0
                finally:
                    db.close()
        finally:
            local_calendar_only.reset(token)

    asyncio.run(run())


def test_migration_preserves_existing_rows(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text, inspect
    import myai.base.database as database

    isolated = create_engine('sqlite:///' + str(tmp_path / 'legacy.sqlite'))
    with isolated.begin() as conn:
        conn.execute(text('CREATE TABLE calendar_events (uid TEXT PRIMARY KEY)'))
        conn.execute(text("INSERT INTO calendar_events VALUES ('old')"))
    monkeypatch.setattr(database, 'engine', isolated)
    database._migrate_add_calendar_reminder_minutes()
    database._migrate_add_calendar_reminder_minutes()
    assert 'reminder_minutes' in {column['name'] for column in inspect(isolated).get_columns('calendar_events')}
    with isolated.connect() as conn:
        assert conn.execute(text('SELECT uid, reminder_minutes FROM calendar_events')).all() == [('old', None)]
    isolated.dispose()


def test_dst_gap_moves_forward_and_the_doubled_hour_counts_once():
    db = SessionLocal()
    db.add(CalendarCal(id='a', owner='alice', name='Alice', source='local'))
    db.add_all(
        [
            CalendarEvent(
                uid='gap',
                calendar_id='a',
                summary='Gap',
                dtstart=datetime(2026, 3, 22, 2, 30),
                dtend=datetime(2026, 3, 22, 3, 30),
                rrule='FREQ=WEEKLY',
                reminder_minutes=0,
            ),
            CalendarEvent(
                uid='fold',
                calendar_id='a',
                summary='Fold',
                dtstart=datetime(2026, 10, 18, 2, 30),
                dtend=datetime(2026, 10, 18, 3, 30),
                rrule='FREQ=WEEKLY',
                reminder_minutes=0,
            ),
        ]
    )
    db.commit()
    db.close()
    # 02:30 does not exist on 29 March: it comes at 03:30 summer time (01:30 UTC).
    assert [
        (item['id'], item['when']) for item in due('alice', datetime(2026, 3, 29, 1, 30, 30, tzinfo=timezone.utc))
    ] == [('gap::2026-03-29T02:30', '3:30')]
    # 02:30 happens twice on 25 October (both weekly series meet it): only the first one rings.
    assert sorted(item['id'] for item in due('alice', datetime(2026, 10, 25, 0, 30, 30, tzinfo=timezone.utc))) == [
        'fold::2026-10-25T02:30',
        'gap::2026-10-25T02:30',
    ]
    assert not due('alice', datetime(2026, 10, 25, 1, 30, 30, tzinfo=timezone.utc))


def test_cancelled_event_not_in_feed():
    db = SessionLocal()
    db.add(CalendarCal(id='a', owner='alice', name='Alice', source='local'))
    db.add(
        CalendarEvent(
            uid='cancelled',
            calendar_id='a',
            summary='Abgesagt',
            dtstart=datetime(2026, 3, 29, 10),
            dtend=datetime(2026, 3, 29, 11),
            status='cancelled',
            reminder_minutes=0,
        )
    )
    db.commit()
    db.close()
    assert due('alice', datetime(2026, 3, 29, 8, 0, 30, tzinfo=timezone.utc)) == []


def test_upcoming_projection_is_local_bounded_recurrent_sorted_with_titles():
    db = SessionLocal()
    db.add_all(
        [
            CalendarCal(id='local', owner='alice', name='Privat', source='local'),
            CalendarCal(id='google', owner='alice', name='Extern', source='google'),
            CalendarCal(id='foreign', owner='bob', name='Bob', source='local'),
        ]
    )
    db.add_all(
        [
            CalendarEvent(
                uid='single',
                calendar_id='local',
                summary='Privater Titel',
                dtstart=datetime(2026, 3, 29, 10),
                dtend=datetime(2026, 3, 29, 11),
                reminder_minutes=10,
            ),
            CalendarEvent(
                uid='weekly',
                calendar_id='local',
                summary='Serientitel',
                dtstart=datetime(2026, 3, 29, 10),
                dtend=datetime(2026, 3, 29, 11),
                rrule='FREQ=WEEKLY',
                recurrence_exdates='["2026-04-05T10:00"]',
                reminder_minutes=0,
            ),
            CalendarEvent(
                uid='too-late',
                calendar_id='local',
                summary='Zu spät',
                dtstart=datetime(2026, 5, 1, 10),
                dtend=datetime(2026, 5, 1, 11),
                reminder_minutes=0,
            ),
            CalendarEvent(
                uid='external',
                calendar_id='google',
                summary='Extern',
                dtstart=datetime(2026, 3, 29, 10),
                dtend=datetime(2026, 3, 29, 11),
                reminder_minutes=0,
            ),
            CalendarEvent(
                uid='foreign',
                calendar_id='foreign',
                summary='Fremd',
                dtstart=datetime(2026, 3, 29, 10),
                dtend=datetime(2026, 3, 29, 11),
                reminder_minutes=0,
            ),
        ]
    )
    db.commit()
    db.close()

    # 09:00 Berlin, immediately after the DST switch. The explicit lead-time
    # alarm and first recurrence are projected as separate vendor occurrences.
    result = upcoming('alice', datetime(2026, 3, 29, 7, 0, tzinfo=timezone.utc))
    assert [(item['id'], item['at'], item['open']) for item in result] == [
        ('single', '2026-03-29T07:50:00+00:00', 'calendar'),
        ('weekly::2026-03-29T10:00', '2026-03-29T08:00:00+00:00', 'calendar'),
        ('weekly::2026-04-12T10:00', '2026-04-12T08:00:00+00:00', 'calendar'),
        ('weekly::2026-04-19T10:00', '2026-04-19T08:00:00+00:00', 'calendar'),
        ('weekly::2026-04-26T10:00', '2026-04-26T08:00:00+00:00', 'calendar'),
    ]
    # The phone shows the title only after unlocking; a floating time keeps its wall time for a zone change.
    assert result[0] | result[1] == result[0] | {
        'id': 'weekly::2026-03-29T10:00',
        'at': '2026-03-29T08:00:00+00:00',
        'title': 'Serientitel',
        'when': '10:00',
        'wall': '2026-03-29T10:00',
    }
    assert (result[0]['title'], result[0]['when'], result[0]['wall']) == ('Privater Titel', '10:00', '2026-03-29T09:50')


def test_upcoming_projection_caps_results_and_skips_invalid_dtstart(monkeypatch):
    import myai.reminders as reminders

    events = [
        {
            'uid': f'id-{i:02}',
            'dtstart': f'2026-01-01T{i // 60:02}:{i % 60:02}:00',
            'reminder_minutes': 0,
            'source': 'local',
            'summary': 'must not escape',
        }
        for i in range(70)
    ]
    events.append(
        {'uid': 'bad', 'dtstart': 'not-a-datetime', 'reminder_minutes': 0, 'source': 'local', 'summary': 'bad'}
    )
    monkeypatch.setattr(reminders, 'read_calendar_events', lambda *args, **kwargs: {'events': events})
    result = upcoming_calendar_alarm_projection(
        SessionLocal(), 'alice', ZoneInfo('UTC'), datetime(2025, 12, 31, 23, 59, tzinfo=timezone.utc)
    )
    assert len(result) == 64
    assert [item['id'] for item in result] == [f'id-{i:02}' for i in range(64)]
    assert all(set(item) == {'id', 'at', 'open', 'title', 'when', 'wall'} for item in result)


def test_upcoming_projection_validates_owner_and_aware_now():
    import pytest

    with pytest.raises(ValueError):
        upcoming_calendar_alarm_projection(object(), '', ZoneInfo('UTC'), datetime.now(timezone.utc))
    with pytest.raises(ValueError):
        upcoming_calendar_alarm_projection(object(), 'alice', ZoneInfo('UTC'), datetime(2026, 1, 1))


def test_native_projection_confirms_only_still_existing_recent_alarms(monkeypatch):
    import myai.reminders as reminders

    events = [
        {'uid': uid, 'dtstart': instant, 'reminder_minutes': 0, 'source': 'local'}
        for uid, instant in [
            ('too-old', '2026-01-01T09:00:00'),
            ('pending', '2026-01-01T09:59:00'),
            ('future', '2026-01-01T10:01:00'),
        ]
    ]
    monkeypatch.setattr(reminders, 'read_calendar_events', lambda *args, **kwargs: {'events': events})
    now = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    future, recent = reminders._native_alarm_projection(SessionLocal(), 'alice', ZoneInfo('UTC'), now)
    assert [alarm['id'] for alarm in future] == ['future']
    assert [alarm['id'] for alarm in recent] == ['pending']
    events[1]['reminder_minutes'] = None
    assert reminders._native_alarm_projection(SessionLocal(), 'alice', ZoneInfo('UTC'), now)[1] == []


def test_native_recent_projection_is_bounded(monkeypatch):
    import myai.reminders as reminders

    events = [
        {'uid': f'id-{i:02}', 'dtstart': '2026-01-01T09:59:00', 'reminder_minutes': 0, 'source': 'local'}
        for i in range(70)
    ]
    monkeypatch.setattr(reminders, 'read_calendar_events', lambda *args, **kwargs: {'events': events})
    future, recent = reminders._native_alarm_projection(
        SessionLocal(), 'alice', ZoneInfo('UTC'), datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
    )
    assert future == []
    assert len(recent) == 64
    assert all(set(alarm) == {'id', 'at', 'open', 'title', 'when', 'wall'} for alarm in recent)


def test_native_projection_route_exposes_both_lists():
    response = app_client().get('/api/myai/assistant/reminders/upcoming?tz=UTC', headers={'x-user': 'alice'})
    assert response.status_code == 200
    assert response.json() == {'alarms': [], 'recent': []}


def test_agent_all_day_end_is_exclusive():
    # An all-day end is the day after the last day; end = start becomes one day.
    from myai.engine.user_time import bind_user_timezone
    import myai.engine.agent_loop  # loads the tool package before its schema list (import order)
    from myai.engine.tool_schemas import FUNCTION_TOOL_SCHEMAS

    async def run():
        token = local_calendar_only.set(True)
        try:
            with bind_user_timezone('Europe/Berlin'):
                result = await do_manage_calendar(
                    json.dumps(
                        {
                            'action': 'create_event',
                            'summary': 'Feier',
                            'dtstart': '2026-12-12',
                            'dtend': '2026-12-12',
                            'all_day': True,
                        }
                    ),
                    owner='alice',
                )
                assert result['exit_code'] == 0, result
                db = SessionLocal()
                try:
                    event = db.query(CalendarEvent).filter_by(uid=result['uid']).one()
                    assert (event.dtstart, event.dtend) == (datetime(2026, 12, 12), datetime(2026, 12, 13))
                finally:
                    db.close()
        finally:
            local_calendar_only.reset(token)

    asyncio.run(run())
    schema = next(tool for tool in FUNCTION_TOOL_SCHEMAS if tool['function']['name'] == 'manage_calendar')
    assert 'exclusive' in schema['function']['parameters']['properties']['dtend']['description']
