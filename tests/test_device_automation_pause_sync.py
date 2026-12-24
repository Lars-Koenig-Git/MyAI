"""Paket P: „Alle anhalten“ gilt auf allen gekoppelten Geräten (Abgleich).

Two synthetic devices (phone, desktop) over pinned TLS on this computer. The pause switched on one arrives on the
other and stops its planners there; „Alle fortsetzen“ brings back each device's own state; switched on both at once,
the newer switch counts on both.
"""

from datetime import datetime, timedelta, timezone
import json

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401
import myai.base.database as core_database
from myai import action_log, automation_pause, mail_workflows, schedules
from myai.app import briefing_schedule
from myai.app import device_preference_records as preferences
from myai.app.device_sync_operation import _read_owner_prefs
from myai.schedules import Schedule

BERLIN = 'Europe/Berlin'


def _wish(paused, at):
    return {'paused': paused, 'at': at.astimezone(timezone.utc).isoformat(timespec='microseconds')}


def _write(device, wish):
    path = device['preferences']
    prefs = json.loads(path.read_text())
    prefs['_users'].setdefault(device['owner'], {})[automation_pause.WISH] = wish
    path.write_text(json.dumps(prefs))


def _held(device):
    return json.loads(device['preferences'].read_text())['_users'][device['owner']].get(automation_pause.WISH)


def _switch(device, paused, at):
    """„Alle anhalten“/„Alle fortsetzen“ on this device, as the route does it (wish, then this device follows)."""
    _write(device, _wish(paused, at))
    return _follow(device)


def _follow(device):
    return automation_pause.follow(
        device['owner'],
        lambda owner: automation_pause.wish_of(_read_owner_prefs(device['preferences'], owner)),
        device['sessions'],
    )


def _switch_here(device, paused, monkeypatch):
    """The real switch of the route (``automation_pause.switch``, with its rule never to be older than the wish
    held), run against this device's preferences and database."""
    from myai.api import prefs_routes

    with monkeypatch.context() as patch:
        patch.setattr(prefs_routes, 'PREFS_FILE', str(device['preferences']))
        patch.setattr(core_database, 'SessionLocal', device['sessions'])
        return automation_pause.switch(device['owner'], paused)


def _paused_here(device):
    return automation_pause.state(device['owner'], device['sessions'])['paused']


@pytest.fixture
def paired(devices, monkeypatch):  # noqa: F811
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
        device['preferences'].write_text(json.dumps({'_users': {device['owner']: {}}}))
    # The planners of the desktop are the ones looked at (schedules, mail rules, briefing use the app's database).
    desktop = devices[1]['sessions']
    for module in (core_database, action_log, mail_workflows, briefing_schedule):
        monkeypatch.setattr(module, 'SessionLocal', desktop)
    monkeypatch.setattr('myai.app.desktop_notice.notify_desktop', lambda **kwargs: None)
    stopped = []
    monkeypatch.setattr(automation_pause, 'stop_soon', stopped.append)
    devices[1]['stopped'] = stopped
    return devices


def _plan(**values):
    base = {'title': 'Täglich', 'request': 'Was gibt es Neues?', 'repeat': 'daily', 'time': '08:00'}
    return schedules.definition({**base, **values}, BERLIN)


def _overdue(schedule_id, hours):
    with core_database.SessionLocal() as db:
        db.get(Schedule, schedule_id).next_run = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(
            tzinfo=None
        )
        db.commit()


def _claimed(now):
    claimed = []
    while item := schedules.claim_next(now):
        claimed.append(item['title'])
    return claimed


def test_the_wish_is_checked_like_the_settings_write_it():
    record = {'id': preferences.PAUSE, 'kind': 'preference', 'values': {'value': _wish(True, datetime.now())}}
    assert preferences.normalize(record) == record
    for broken in (
        {'paused': 'ja', 'at': record['values']['value']['at']},
        {'paused': True},
        {'paused': True, 'at': '2026-12-09T10:00:00'},  # no zone
        {'paused': True, 'at': '2026-12-09T10:00:00.000000+01:00'},  # not UTC
        {'paused': True, 'at': 'gestern'},
        {'paused': True, 'at': record['values']['value']['at'], 'extra': 1},
    ):
        with pytest.raises(ValueError):
            preferences.normalize({**record, 'values': {'value': broken}})


def test_the_pause_on_the_phone_reaches_the_desktop_and_stops_its_planners(paired, monkeypatch):
    phone, desktop = paired
    daily, _ = schedules.create('desktop', _plan())
    own, _ = schedules.create('desktop', _plan(title='Schon einzeln pausiert'))
    schedules.set_active('desktop', own['id'], False)
    assert not automation_pause.state('desktop', desktop['sessions'])['other_devices']  # not paired yet
    _exchange(paired, {}, monkeypatch)
    # Paired with a device that follows the pause: from now on the note speaks of all devices.
    assert automation_pause.state('desktop', desktop['sessions'])['other_devices']

    t0 = datetime.now(timezone.utc)
    assert _switch(phone, True, t0) == 'paused'
    assert not _paused_here(desktop) and desktop['stopped'] == []  # nothing has arrived yet
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(desktop) == _wish(True, t0)
    # Arrived: the desktop is paused itself and ends what runs there right now (automations, mail rules, learning).
    assert _paused_here(desktop) and automation_pause.paused_owners() == {'desktop'}
    assert desktop['stopped'] == ['desktop']
    _overdue(daily['id'], hours=2)
    assert _claimed(datetime.now(timezone.utc)) == []  # stays due while paused
    # „Automatisch lernen“ asks the same (server.py learning_owner).
    assert automation_pause.paused('desktop')

    # The pause on the desktop began 3 hours ago; on the phone „Alle fortsetzen“.
    with desktop['sessions']() as db:
        db.get(automation_pause.AutomationPause, 'desktop').since = (t0 - timedelta(hours=3)).replace(tzinfo=None)
        db.commit()
    assert _switch(phone, False, t0 + timedelta(minutes=1)) == 'resumed'
    _exchange(paired, {}, monkeypatch, paired=True)
    assert not _paused_here(desktop) and not _paused_here(phone)
    # The desktop's own state from before: what ran runs again, without what fell into its pause; what was paused
    # on its own there stays paused.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with core_database.SessionLocal() as db:
        assert db.get(Schedule, daily['id']).active and db.get(Schedule, daily['id']).next_run > now
        assert not db.get(Schedule, own['id']).active
    assert desktop['stopped'] == ['desktop']  # resuming ends nothing
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]


def test_switched_on_both_at_once_the_newer_switch_counts_on_both(paired, monkeypatch):
    phone, desktop = paired
    t0 = datetime.now(timezone.utc)
    _switch(phone, False, t0)
    _exchange(paired, {}, monkeypatch)
    # At the same time: the desktop pauses, a little later the phone resumes (it had paused before).
    _switch(desktop, True, t0 + timedelta(seconds=10))
    _switch(phone, True, t0 + timedelta(seconds=5))
    _switch(phone, False, t0 + timedelta(seconds=20))
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone) == _held(desktop) == _wish(False, t0 + timedelta(seconds=20))
    assert not _paused_here(phone) and not _paused_here(desktop)  # the desktop followed the newer „fortsetzen“
    # The other way round: the newer pause wins, on both.
    _switch(phone, False, t0 + timedelta(seconds=30))
    _switch(desktop, True, t0 + timedelta(seconds=40))
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone) == _held(desktop) == _wish(True, t0 + timedelta(seconds=40))
    assert _paused_here(phone) and _paused_here(desktop)
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone) == _held(desktop) == _wish(True, t0 + timedelta(seconds=40))


def test_two_real_switches_at_once_the_later_counts_also_after_a_wish_from_a_clock_ahead(paired, monkeypatch):
    phone, desktop = paired
    # The desktop's clock runs an hour ahead: its pause arrives on the phone with that time.
    ahead = datetime.now(timezone.utc) + timedelta(hours=1)
    _switch(desktop, True, ahead)
    _exchange(paired, {}, monkeypatch)
    assert _paused_here(phone)
    # Before the next sync: first the desktop resumes, then the phone pauses again… and resumes. Both through the
    # real switch; the phone's switch is never older than the wish it holds, so it counts as the later one.
    _write(desktop, _wish(False, ahead + timedelta(microseconds=1)))
    _follow(desktop)
    _switch_here(phone, True, monkeypatch)
    _switch_here(phone, False, monkeypatch)
    later = _held(phone)
    assert later['at'] > _held(desktop)['at']
    _write(desktop, _wish(True, ahead + timedelta(microseconds=1)))  # the desktop pauses once more, earlier
    _follow(desktop)
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone) == _held(desktop) == later
    assert not _paused_here(phone) and not _paused_here(desktop)


def test_the_note_names_all_devices_only_with_one_that_follows_the_pause(paired, monkeypatch):
    phone, desktop = paired
    _exchange(paired, {}, monkeypatch)
    assert automation_pause.state('desktop', desktop['sessions'])['other_devices']
    assert automation_pause.state('phone', phone['sessions'])['other_devices']


def test_the_newer_switch_is_the_same_on_both_devices():
    def record(paused, seconds):
        at = datetime(2026, 12, 9, 10, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        return {'id': preferences.PAUSE, 'kind': 'preference', 'values': {'value': _wish(paused, at)}}

    one, other = record(True, 5), record(False, 9)
    assert preferences.newer_pause(one, other)['values'] == preferences.newer_pause(other, one)['values']
    assert preferences.newer_pause(one, other)['values'] == other['values']
    # At the very same moment: „angehalten“ (nothing runs, nothing costs).
    assert preferences.newer_pause(record(False, 5), record(True, 5))['values'] == record(True, 5)['values']
    assert preferences.newer_pause(record(True, 5), {**record(True, 5), 'id': 'web-sites'}) is None
