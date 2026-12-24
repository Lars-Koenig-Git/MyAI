"""N1 a: Die Seitenlisten der Websuche gleichen sich ab (Protokoll 36); im Zweifel gilt die strengere Liste."""

import json

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401
from myai import web_sites
from myai.app import device_preference_records as preferences


def _lists(never=(), only=False, allowed=()):
    return {'never': list(never), 'only': only, 'allowed': list(allowed)}


def _write(device, lists):
    path = device['preferences']
    prefs = json.loads(path.read_text()) if path.exists() else {'_users': {}}
    mine = prefs['_users'].setdefault(device['owner'], {})
    mine.update({web_sites.NEVER: lists['never'], web_sites.ONLY: lists['only'], web_sites.ALLOWED: lists['allowed']})
    path.write_text(json.dumps(prefs))


def _held(device):
    mine = json.loads(device['preferences'].read_text())['_users'].get(device['owner'], {})
    return preferences.stored_sites(mine)


@pytest.fixture
def paired(devices):  # noqa: F811
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
        device['preferences'].write_text(json.dumps({'_users': {device['owner']: {}}}))
    return devices


def test_the_stricter_join_is_the_same_on_both_devices():
    one = _lists(['spam.example'], True, ['heise.de', 'zeit.de'])
    other = _lists(['werbung.example'], True, ['heise.de', 'wikipedia.org'])
    joined = preferences.stricter_sites(one, other)
    assert joined == preferences.stricter_sites(other, one)
    assert joined == _lists(['spam.example', 'werbung.example'], True, ['heise.de'])
    # Only one has „Nur bestimmte Seiten besuchen“ on: its allowed sites count, the switch stays on.
    assert preferences.stricter_sites(_lists(), _lists((), True, ['heise.de'])) == _lists((), True, ['heise.de'])


def test_the_lists_are_checked_like_the_settings_write_them():
    record = {'id': 'web-sites', 'kind': 'preference', 'values': {'value': _lists(['heise.de'])}}
    assert preferences.normalize(record) == record
    for broken in (_lists(['https://www.Heise.de/']), _lists(['nicht eine seite']), {'never': [], 'only': 1}):
        with pytest.raises(ValueError):
            preferences.normalize({**record, 'values': {'value': broken}})


def test_a_change_on_one_device_reaches_the_other_also_a_removal(paired, monkeypatch):
    phone, desktop = paired
    _write(desktop, _lists(['spam.example', 'werbung.example'], True, ['heise.de']))
    _exchange(paired, {}, monkeypatch)
    assert _held(phone) == _lists(['spam.example', 'werbung.example'], True, ['heise.de'])
    _write(phone, _lists(['spam.example'], False, ['heise.de']))
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(desktop) == _lists(['spam.example'], False, ['heise.de'])


def test_changed_on_both_devices_both_take_the_stricter_lists_and_settle(paired, monkeypatch):
    phone, desktop = paired
    _write(desktop, _lists(['spam.example'], False, ['heise.de']))
    _exchange(paired, {}, monkeypatch)
    # At the same time: the desktop blocks a site, the phone allows only certain sites and removes the block.
    _write(desktop, _lists(['spam.example', 'werbung.example'], False, ['heise.de']))
    _write(phone, _lists([], True, ['heise.de', 'zeit.de']))
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    stricter = _lists(['spam.example', 'werbung.example'], True, ['heise.de', 'zeit.de'])
    assert _held(phone) == _held(desktop) == stricter
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone) == _held(desktop) == stricter


def test_lists_that_together_pass_the_limit_stay_a_conflict_and_everything_else_syncs(paired, monkeypatch):
    """150 blocked sites here, 150 others there: together over the 200 a list may hold. Nothing is lifted silently:
    both devices keep their own lists, the device view asks to shorten them on one device, the rest syncs on."""
    from myai.base.database import Session

    phone, desktop = paired
    _write(desktop, _lists(['start.example']))
    _exchange(paired, {}, monkeypatch)
    here = _lists([f'hier{number}.example' for number in range(150)], True, ['heise.de'])
    there = _lists([f'dort{number}.example' for number in range(150)], False, ['zeit.de'])
    _write(desktop, here)
    _write(phone, there)
    with phone['sessions'].begin() as db:
        db.add(
            Session(id='nebenbei', owner='phone', name='Nebenbei', model='m', endpoint_url='', headers={}, mode='chat')
        )
    states = _exchange(paired, {}, monkeypatch, paired=True)
    for state in states:
        assert state['result']['conflicts'] == 1 and state['result']['sites_too_long'] == ['Nie besuchen']
    assert _held(desktop) == here and _held(phone) == there
    with desktop['sessions']() as db:
        assert db.get(Session, 'nebenbei') is not None  # the rest went on
    with pytest.raises(ValueError):
        preferences.stricter_sites(here, there)
    # Shortened on one device: the next sync joins them.
    _write(phone, _lists(there['never'][:40], False, ['zeit.de']))
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert len(_held(desktop)['never']) == 190 and _held(desktop) == _held(phone)
