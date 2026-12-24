"""Exact browser fixed offsets alongside DST-aware names, with synthetic data."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import json

import pytest

from test_assistant_credentials import database, request, save
from test_context_memory_flow import _isolate, _collect, _events
from myai.base.database import CalendarCal, CalendarEvent, EmailAccount, Note
from myai import assistant, briefing, reminders
from myai.engine import user_time


@pytest.mark.parametrize(
    ('name', 'minutes'),
    [
        ('+00:00', 0),
        ('-00:00', 0),
        ('+05:30', 330),
        ('-04:30', -270),
        ('+12:45', 765),
        ('+14:00', 840),
        ('-14:00', -840),
    ],
)
def test_browser_fixed_offsets_are_exact_and_context_is_restored(name, minutes):
    instant = datetime(2026, 11, 17, 23, tzinfo=timezone.utc)
    with user_time.bind_user_timezone('Europe/Berlin'):
        before = user_time.get_user_tz_name()
        with user_time.bind_user_timezone(name):
            actual = user_time.now_user_local(instant)
            assert actual.utcoffset() == timedelta(minutes=minutes)
            assert user_time.get_user_tz_offset() == minutes
            assert actual.astimezone(timezone.utc) == instant
            assert name in user_time.timezone_label(actual)
        assert user_time.get_user_tz_name() == before
        assert user_time.get_user_tz_offset() is None


@pytest.mark.parametrize('name', ['+14:01', '+15:00', '-05:60', '5:30', '+5:30', '+00:00junk', 'Etc/Unknown', '', True])
def test_invalid_offsets_and_unknown_zones_are_never_guessed(name):
    with pytest.raises((ValueError, KeyError)):
        user_time.resolve_user_timezone(name)


def test_named_timezone_keeps_daylight_saving_rules():
    with user_time.bind_user_timezone('Europe/Berlin'):
        winter = user_time.now_user_local(datetime(2026, 1, 1, tzinfo=timezone.utc))
        summer = user_time.now_user_local(datetime(2026, 7, 1, tzinfo=timezone.utc))
        assert winter.utcoffset() == timedelta(hours=1)
        assert summer.utcoffset() == timedelta(hours=2)
        assert user_time.get_user_tz_offset() is None


def test_measured_webview_zero_offset_reaches_chat_without_cloud(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    save('alice', 'openai', 'synthetic-model', 'synthetic-key')
    seen = []

    async def loop(*args, **kwargs):
        seen.append(user_time.user_timezone().utcoffset(None))
        yield 'data: {"delta":"Synthetische Antwort in fester UTC-Zone."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', loop)
    response = asyncio.run(
        assistant.chat(request('alice', {'provider': 'openai', 'message': 'Hallo', 'timezone': '+00:00'}))
    )
    events = _events(_collect(response))
    assert seen == [timedelta(0)]
    assert any('fester UTC-Zone' in event.get('delta', '') for event in events)
    assert not [event for event in events if event.get('error')]


def test_fixed_offset_calendar_briefing_and_reminder_share_one_clock(database, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    import myai.base.database as core
    from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only

    for table in (CalendarCal.__table__, CalendarEvent.__table__, Note.__table__, EmailAccount.__table__):
        table.create(database)
    monkeypatch.setattr(core, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(briefing, 'SessionLocal', assistant.SessionLocal)
    db = assistant.SessionLocal()
    db.add(CalendarCal(id='cal', owner='alice', name='Synthetic local calendar', source='local'))
    db.commit()
    db.close()

    async def create():
        token = local_calendar_only.set(True)
        try:
            with user_time.bind_user_timezone('+14:00'):
                return await do_manage_calendar(
                    json.dumps(
                        {
                            'action': 'create_event',
                            'summary': 'Fiktiver Termin am lokalen Folgetag',
                            'dtstart': '2026-11-18T10:00:00',
                            'reminder_minutes': 10,
                        }
                    ),
                    owner='alice',
                )
        finally:
            local_calendar_only.reset(token)

    result = asyncio.run(create())
    assert result['exit_code'] == 0, result
    db = assistant.SessionLocal()
    event = db.query(CalendarEvent).one()
    assert event.dtstart.replace(tzinfo=None) == datetime(2026, 11, 17, 20)
    now = datetime(2026, 11, 17, 19, 50, 30, tzinfo=timezone.utc)
    due = reminders.reminder_occurrences(
        db, 'alice', user_time.resolve_user_timezone('+14:00'), now - timedelta(seconds=60), now
    )
    assert len(due) == 1 and due[0]['id'] == event.uid
    db.close()
    summary = briefing.morning_briefing(request('alice'), day=date(2026, 11, 18), tz='+14:00')
    assert len(summary['events']) == 1 and '- 10:00 Uhr – ' in summary['text']
