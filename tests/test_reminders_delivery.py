"""Erinnerungen auch bei geschlossenem Fenster (O1, ER1): when, how often, which zone, never twice, on and off."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from test_productivity import synthetic_db  # noqa: F401 - isolated synthetic SQLite fixture
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest

from myai.app import desktop_notice
from myai.base.database import CalendarCal, CalendarEvent, Note, SessionLocal, engine
import myai.reminders as reminders
from myai.reminders import ReminderDelivery, ReminderSetting, deliver_due, reminder_occurrences

BERLIN = ZoneInfo('Europe/Berlin')
NOTICE_COMMAND = desktop_notice.notice_command  # the real one, before the fixture's stand-in


@pytest.fixture(autouse=True)
def reminder_tables(monkeypatch):
    for table in (ReminderSetting.__table__, ReminderDelivery.__table__):
        table.drop(engine, checkfirst=True)
        table.create(engine)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    # A desktop that takes notices; nothing reaches the real desktop.
    monkeypatch.setattr(desktop_notice, 'notice_command', lambda **_: ['/bin/true'])
    monkeypatch.setattr('myai.assistant_name.name_for', lambda owner: 'Nova')
    monkeypatch.setattr(reminders, 'system_zone', lambda: BERLIN)


def add(*rows):
    with SessionLocal.begin() as db:
        db.add_all(rows)


def calendar(owner='alice'):
    return CalendarCal(id=f'cal-{owner}', owner=owner, name='Privat', source='local')


def todo(id, due, owner='alice', **fields):
    fields = {'note_type': 'todo', 'archived': False, **fields}
    return Note(id=id, owner=owner, title=f'Geheimer Titel {id}', due_date=due, **fields)


def between(lo, hi, owner='alice', zone=BERLIN):
    with SessionLocal() as db:
        return reminder_occurrences(db, owner, zone, lo, hi)


def at(*args):
    return datetime(*args, tzinfo=timezone.utc)


class Desktop:
    def __init__(self, outcome=True):
        self.outcome, self.shown = outcome, []

    def __call__(self, *, reminder, name):
        self.shown.append((reminder, name))
        return self.outcome


def set_enabled(owner, enabled):
    with SessionLocal.begin() as db:
        db.merge(ReminderSetting(owner=owner, enabled=enabled))


# ── When ────────────────────────────────────────────────────────────────────────────────────────


def test_todos_with_a_time_remind_at_their_due_time_in_the_persons_zone():
    add(
        todo('timed', '2026-03-10T09:30'),
        todo('date-only', '2026-03-10'),
        todo('done', '2026-03-10T09:30', board_status='done'),
        todo('archived', '2026-03-10T09:30', archived=True),
        todo('ticked', '2026-03-10T09:30', note_type='checklist', items='[{"text": "a", "done": true}]'),
        todo('open-list', '2026-03-10T09:30', note_type='checklist', items='[{"text": "a", "done": false}]'),
        todo('from-calendar', '2026-03-10T09:30', source='calendar'),
        todo('foreign', '2026-03-10T09:30', owner='bob'),
    )
    found = between(at(2026, 3, 10, 0), at(2026, 3, 11, 0))
    assert [(item['id'], item['at'], item['kind'], item['when']) for item in found] == [
        ('note:open-list::2026-03-10T09:30', at(2026, 3, 10, 8, 30), 'todo', '9:30'),
        ('note:timed::2026-03-10T09:30', at(2026, 3, 10, 8, 30), 'todo', '9:30'),
    ]
    # The same floating time in New York comes five hours later in UTC.
    new_york = between(at(2026, 3, 10, 0), at(2026, 3, 11, 0), zone=ZoneInfo('America/New_York'))
    assert {item['at'] for item in new_york} == {at(2026, 3, 10, 13, 30)}


def test_repeating_todos_remind_at_every_occurrence_without_changing_the_todo():
    add(
        todo('daily', '2026-03-01T08:00', repeat='daily'),
        todo('monday', '2026-03-02T18:00', repeat='weekly'),  # legacy: the weekday of the first date
        todo('second-tuesday', '2026-01-13T07:00', repeat='monthly:nth:2:2'),
        todo('last-friday', '2026-01-30T07:00', repeat='monthly:last:5'),
        todo('31st', '2026-01-31T07:00', repeat='monthly:day:31'),
        todo('broken', '2026-03-01T08:00', repeat='weekly:9'),
    )
    found = between(at(2026, 3, 29, 0), at(2026, 4, 1, 0))
    assert [item['id'] for item in found] == [
        'note:daily::2026-03-29T08:00',  # after the change to summer time: still 08:00 local
        'note:daily::2026-03-30T08:00',
        'note:monday::2026-03-30T18:00',
        'note:31st::2026-03-31T07:00',
        'note:daily::2026-03-31T08:00',
    ]
    assert found[0]['at'] == at(2026, 3, 29, 6)
    april = [item['id'] for item in between(at(2026, 4, 1, 0), at(2026, 5, 1, 0)) if 'daily' not in item['id']]
    assert 'note:second-tuesday::2026-04-14T07:00' in april and 'note:last-friday::2026-04-24T07:00' in april
    assert 'note:31st::2026-04-30T07:00' in april  # a short month: its last day
    assert not [item for item in april if 'broken' in item]
    with SessionLocal() as db:
        assert db.get(Note, 'daily').due_date == '2026-03-01T08:00'


def test_a_daily_time_in_the_clock_change_hour_still_comes_once():
    add(todo('night', '2026-03-28T02:30', repeat='daily'))
    # Spring: 02:30 does not exist and moves forward to 03:30; autumn: the first 02:30 counts.
    spring = between(at(2026, 3, 28, 12), at(2026, 3, 29, 12))
    assert [(item['id'], item['at'], item['when']) for item in spring] == [
        ('note:night::2026-03-29T02:30', at(2026, 3, 29, 1, 30), '3:30'),
    ]
    autumn = between(at(2026, 10, 24, 12), at(2026, 10, 25, 12))
    assert [(item['id'], item['at'], item['when']) for item in autumn] == [
        ('note:night::2026-10-25T02:30', at(2026, 10, 25, 0, 30), '2:30'),
    ]


def test_the_pc_zone_follows_its_clock_changes(monkeypatch):
    if not hasattr(reminders.time, 'tzset'):
        pytest.skip('tzset required')
    monkeypatch.setenv('TZ', 'Europe/Berlin')
    try:
        zone = reminders._SystemZone()
        reminders.time.tzset()
        for wall in (datetime(2026, 3, 29, 2, 30), datetime(2026, 10, 25, 2, 30), datetime(2026, 7, 1, 12)):
            assert reminders._utc(wall, zone) == reminders._utc(wall, BERLIN)
            assert reminders._clock(reminders._utc(wall, zone), zone) == reminders._clock(
                reminders._utc(wall, BERLIN), BERLIN
            )
    finally:
        monkeypatch.undo()
        reminders.time.tzset()


def test_calendar_alarm_lead_time_recurrence_and_all_day():
    add(calendar())
    add(
        CalendarEvent(
            uid='weekly',
            calendar_id='cal-alice',
            summary='Chor',
            dtstart=datetime(2026, 3, 3, 19, 0),
            dtend=datetime(2026, 3, 3, 21, 0),
            rrule='FREQ=WEEKLY',
            reminder_minutes=30,
        ),
        CalendarEvent(
            uid='birthday',
            calendar_id='cal-alice',
            summary='Geburtstag',
            dtstart=datetime(2026, 3, 12),
            dtend=datetime(2026, 3, 13),
            all_day=True,
            reminder_minutes=0,
        ),
    )
    found = between(at(2026, 3, 9, 0), at(2026, 3, 12, 0))
    assert [(item['id'], item['at'], item['when']) for item in found] == [
        ('weekly::2026-03-10T19:00', at(2026, 3, 10, 17, 30), '19:00'),
        ('birthday', at(2026, 3, 11, 23, 0), None),
    ]


def test_the_phone_projection_includes_todos_and_says_where_a_tap_opens():
    add(calendar(), todo('timed', '2026-03-10T09:30'))
    add(
        CalendarEvent(
            uid='dentist',
            calendar_id='cal-alice',
            summary='Zahnarzt',
            dtstart=datetime(2026, 3, 10, 15),
            dtend=datetime(2026, 3, 10, 16),
            reminder_minutes=60,
        )
    )
    with SessionLocal() as db:
        future, recent = reminders._native_alarm_projection(db, 'alice', BERLIN, at(2026, 3, 10, 8, 45))
    assert future == [
        {
            'id': 'dentist',
            'at': '2026-03-10T13:00:00+00:00',
            'open': 'calendar',
            'title': 'Zahnarzt',
            'when': '15:00',
            'wall': '2026-03-10T14:00',
        },
    ]
    assert recent == [
        {
            'id': 'note:timed::2026-03-10T09:30',
            'at': '2026-03-10T08:30:00+00:00',
            'open': 'tasks',
            'title': 'Geheimer Titel timed',
            'when': '9:30',
            'wall': '2026-03-10T09:30',
        }
    ]


# ── Once, on this PC ────────────────────────────────────────────────────────────────────────────


def test_a_due_reminder_shows_once_with_title_and_time():
    add(todo('call', '2026-03-10T09:30'))
    desktop = Desktop()
    now = at(2026, 3, 10, 8, 30, 10)
    assert deliver_due(now, ['alice'], notify=desktop) == 1
    assert desktop.shown == [({'kind': 'todo', 'title': 'Geheimer Titel call', 'when': '9:30', 'more': 0}, 'Nova')]
    # The next round, a restart of MyAI or a second clock: not again.
    assert deliver_due(now + timedelta(seconds=20), ['alice'], notify=desktop) == 0
    assert deliver_due(now + timedelta(minutes=5), ['alice'], notify=desktop) == 0
    assert len(desktop.shown) == 1
    assert desktop_notice.reminder_text(desktop.shown[0][0]) == 'To-do: Geheimer Titel call um 9:30'


def test_several_at_once_make_one_notice_and_others_owners_count_separately():
    add(calendar(), todo('call', '2026-03-10T09:30'), todo('bob', '2026-03-10T09:30', owner='bob'))
    add(
        CalendarEvent(
            uid='meeting',
            calendar_id='cal-alice',
            summary='Treffen',
            dtstart=datetime(2026, 3, 10, 9, 40),
            dtend=datetime(2026, 3, 10, 10, 40),
            reminder_minutes=10,
        )
    )
    desktop = Desktop()
    assert deliver_due(at(2026, 3, 10, 8, 31), ['alice', 'bob'], notify=desktop) == 3
    assert [shown for shown, _ in desktop.shown] == [
        {'kind': 'calendar', 'title': 'Treffen', 'when': '9:40', 'more': 1},
        {'kind': 'todo', 'title': 'Geheimer Titel bob', 'when': '9:30', 'more': 0},
    ]
    assert desktop_notice.reminder_text(desktop.shown[0][0]) == 'Treffen um 9:40 (und eine weitere Erinnerung)'


def test_a_refused_notice_is_tried_again_an_uncertain_one_is_not():
    add(todo('call', '2026-03-10T09:30'), todo('bob', '2026-03-10T09:30', owner='bob'))
    refused = Desktop(outcome=False)
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=refused) == 0
    later = Desktop()
    assert deliver_due(at(2026, 3, 10, 8, 31), ['alice'], notify=later) == 1
    uncertain = Desktop(outcome=None)
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['bob'], notify=uncertain) == 1
    assert deliver_due(at(2026, 3, 10, 8, 31), ['bob'], notify=uncertain) == 0
    assert len(uncertain.shown) == 1


def test_missed_reminders_come_within_half_an_hour_later_not():
    add(todo('soon', '2026-03-10T09:30'), todo('old', '2026-03-10T09:10'))
    desktop = Desktop()
    # MyAI starts (or the PC wakes up) at 09:44 local.
    assert deliver_due(at(2026, 3, 10, 8, 44), ['alice'], notify=desktop) == 1
    assert desktop.shown == [({'kind': 'todo', 'title': 'Geheimer Titel soon', 'when': '9:30', 'more': 0}, 'Nova')]
    assert reminders.GRACE == timedelta(minutes=30)


def test_off_means_silent_and_on_again_does_not_repeat_what_was_shown(monkeypatch):
    add(todo('call', '2026-03-10T09:30'), todo('later', '2026-03-10T10:00'))
    desktop = Desktop()
    set_enabled('alice', False)
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=desktop) == 0
    set_enabled('alice', True)
    assert deliver_due(at(2026, 3, 10, 8, 30, 30), ['alice'], notify=desktop) == 1
    assert deliver_due(at(2026, 3, 10, 8, 31), ['alice'], notify=desktop) == 0
    assert deliver_due(at(2026, 3, 10, 9, 0, 5), ['alice'], notify=desktop) == 1
    assert len(desktop.shown) == 2


def test_switching_off_and_on_through_the_settings_keeps_what_was_shown():
    api, alice = client(), {'x-user': 'alice'}
    url = '/api/myai/assistant/reminders/settings'
    add(todo('call', '2026-03-10T09:30'))
    desktop = Desktop()
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=desktop) == 1
    assert api.put(url, json={'enabled': False}, headers=alice).json()['enabled'] is False
    assert api.put(url, json={'enabled': True}, headers=alice).json()['enabled'] is True
    assert deliver_due(at(2026, 3, 10, 8, 31), ['alice'], notify=desktop) == 0
    assert len(desktop.shown) == 1


def test_the_pc_zone_decides_floating_times(monkeypatch):
    add(todo('call', '2026-03-10T09:30'))
    monkeypatch.setattr(reminders, 'system_zone', lambda: ZoneInfo('America/New_York'))
    desktop = Desktop()
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=desktop) == 0
    assert deliver_due(at(2026, 3, 10, 13, 30, 5), ['alice'], notify=desktop) == 1


def test_a_deleted_person_leaves_no_reminder_rows():
    add(todo('call', '2026-03-10T09:30'), todo('bob', '2026-03-10T09:30', owner='bob'))
    set_enabled('alice', False)
    set_enabled('bob', True)
    set_enabled('alice', True)
    deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice', 'bob'], notify=Desktop())
    reminders.forget_owner('alice')
    with SessionLocal() as db:
        assert db.query(ReminderSetting).filter_by(owner='alice').count() == 0
        assert db.query(ReminderDelivery).filter_by(owner='alice').count() == 0
        assert db.query(ReminderDelivery).filter_by(owner='bob').count() == 1
        assert db.get(ReminderSetting, 'bob').enabled is True


def test_the_admin_route_deletes_a_persons_reminder_rows():
    from types import SimpleNamespace

    from myai.api.auth_routes import setup_auth_routes

    set_enabled('bob', False)
    set_enabled('alice', False)
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'alice' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'alice',
        delete_user=lambda username, requesting: username.strip().lower() == 'bob',
    )
    app = FastAPI()
    app.include_router(setup_auth_routes(manager))
    with TestClient(app) as api:
        api.cookies.set('odysseus_session', 'admin-session')
        assert api.request('DELETE', '/api/auth/users', json={'username': 'Bob'}).json() == {'ok': True}
    with SessionLocal() as db:
        assert db.get(ReminderSetting, 'bob') is None and db.get(ReminderSetting, 'alice') is not None


def test_no_desktop_notice_on_the_phone_or_without_a_desktop(monkeypatch):
    add(todo('call', '2026-03-10T09:30'))
    desktop = Desktop()
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=desktop) == 0
    monkeypatch.delenv('MYAI_RUNTIME')
    monkeypatch.setattr(desktop_notice, 'notice_command', lambda **_: None)
    assert deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=desktop) == 0
    assert desktop.shown == []
    # Nothing was claimed: once the desktop takes notices, the reminder still comes.
    monkeypatch.setattr(desktop_notice, 'notice_command', lambda **_: ['/bin/true'])
    assert deliver_due(at(2026, 3, 10, 8, 31), ['alice'], notify=desktop) == 1


def test_old_claims_are_tidied_away():
    add(todo('call', '2026-03-10T09:30'))
    deliver_due(at(2026, 3, 10, 8, 30, 5), ['alice'], notify=Desktop())
    deliver_due(at(2026, 3, 13, 8, 30), ['alice'], notify=Desktop())
    with SessionLocal() as db:
        assert db.query(ReminderDelivery).count() == 0


# ── The texts: title and time, checked, never part of a script ─────────────────────────────────


def notice(kind='calendar', title='Zahnarzt', when='14:00', more=0):
    return {'kind': kind, 'title': title, 'when': when, 'more': more}


def test_the_notice_names_title_and_time():
    text = desktop_notice.reminder_text
    assert text(notice()) == 'Zahnarzt um 14:00'
    assert text(notice('todo', 'Steuer abgeben', '9:00')) == 'To-do: Steuer abgeben um 9:00'
    assert text(notice(title='Geburtstag', when=None)) == 'Geburtstag'
    assert text(notice(more=3)) == 'Zahnarzt um 14:00 (und 3 weitere Erinnerungen)'
    assert text(notice(title='  Zeile\neins\r\x07zwei ' + 'x' * 300)).startswith('Zeile eins zwei x')
    assert len(text(notice(title='x' * 300))) == 120 + len(' um 14:00')
    assert text(notice(title=' ')) == 'Termin um 14:00'
    for wrong in (
        notice(when="15:00'; Remove-Item"),
        notice(when='25:00'),
        notice(kind='mail'),
        notice(more=-1),
        notice(more='3'),
        notice(title=None),
        {'count': 2},
        {'kind': 'todo', 'when': '9:30'},
    ):
        with pytest.raises(ValueError):
            text(wrong)


class PowerShell(str):
    """A stand-in for the Windows path on any system."""

    def __truediv__(self, other):
        return PowerShell(f'{self}\\{other}')

    def is_absolute(self):
        return True

    def is_file(self):
        return True


def test_a_title_never_becomes_part_of_a_command(monkeypatch):
    title = "x'; Remove-Item -Recurse C:\\ <b>fett</b> --urgency=critical"
    monkeypatch.setattr(desktop_notice.os, 'name', 'posix')
    monkeypatch.setattr(desktop_notice, 'desktop_bus', lambda: 'unix:path=/run/bus')
    monkeypatch.setattr(desktop_notice.os, 'access', lambda path, mode: True)
    monkeypatch.setattr(desktop_notice, 'notice_command', NOTICE_COMMAND)
    command = desktop_notice.notice_command(reminder=notice(title=title), name='Nova')
    assert command[:4] == ['/usr/bin/notify-send', '--app-name=Nova', '--', 'Nova']
    assert command[4] == "x'; Remove-Item -Recurse C:\\ &lt;b&gt;fett&lt;/b&gt; --urgency=critical um 14:00"
    monkeypatch.setattr(desktop_notice.os, 'name', 'nt')
    monkeypatch.setenv('SystemRoot', 'C:\\Windows')
    monkeypatch.setattr(desktop_notice, 'Path', PowerShell)
    script = desktop_notice.notice_command(reminder=notice(title=title), name='Nova')[-1]
    assert 'Remove-Item' not in script and '$env:MYAI_NOTICE_TEXT' in script
    assert desktop_notice.notice_text(reminder=notice(title=title)).startswith("x'; Remove-Item")


# ── Einstellungen → Benachrichtigungen ─────────────────────────────────────────────────────────


def client():
    app = FastAPI()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        if request.headers.get('x-user'):
            request.state.current_user = request.headers['x-user']
        return await call_next(request)

    app.include_router(reminders.router)
    return TestClient(app)


def test_settings_start_on_and_switch_off():
    api, alice = client(), {'x-user': 'alice'}
    url = '/api/myai/assistant/reminders/settings'
    assert api.get(url).status_code == 401
    assert api.get(url, headers=alice).json() == {'enabled': True, 'desktop': True}
    assert api.put(url, json={'enabled': False}, headers=alice).json()['enabled'] is False
    assert api.get(url, headers={'x-user': 'bob'}).json()['enabled'] is True
    assert api.put(url, json={'enabled': 'nein'}, headers=alice).status_code == 422
    assert api.put(url, json={'enabled': True, 'timezone': 'Europe/Berlin'}, headers=alice).status_code == 422
    assert api.get(url, headers=alice).json()['enabled'] is False


# ── The to-do list: a series shows its next date ───────────────────────────────────────────────


def test_a_repeating_todo_shows_its_next_date_and_ticking_off_ends_the_series():
    from myai.api.note.note_routes import _note_to_dict

    now = datetime(2026, 3, 10, 12, 0)
    assert reminders.next_due('2026-03-01T08:00', 'daily', now) == '2026-03-11T08:00'
    assert reminders.next_due('2026-03-01T13:00', 'daily', now) == '2026-03-10T13:00'
    assert reminders.next_due('2026-03-02', 'weekly', now) == '2026-03-16'
    assert reminders.next_due('2026-03-01', 'daily', now) == '2026-03-10'
    assert reminders.next_due('2026-01-31T07:00', 'monthly:day:31', now) == '2026-03-31T07:00'
    assert reminders.next_due('2026-03-01T08:00', 'none', now) is None
    assert reminders.next_due('2026-03-01T08:00Z', 'daily', now) is None
    assert reminders.next_due('kaputt', 'daily', now) is None
    series = todo('series', '2020-03-01T08:00', repeat='daily')
    shown = _note_to_dict(series)
    assert shown['due_date'] == '2020-03-01T08:00' and shown['next_due'] > '2026'
    assert _note_to_dict(todo('done', '2020-03-01T08:00', repeat='daily', board_status='done'))['next_due'] is None
    assert _note_to_dict(todo('once', '2020-03-01T08:00'))['next_due'] is None
