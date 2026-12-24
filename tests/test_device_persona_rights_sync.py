"""P1: was eine Persönlichkeit darf, gleicht mit ab (Protokoll 36); ein älteres Gerät bekommt nie mehr Rechte."""

import json

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401


def _template(identifier, name, rights=None):
    item = {
        'id': identifier,
        'name': name,
        'system_prompt': f'Du bist {name}.',
        'inject_prefix': '',
        'inject_suffix': '',
        'temperature': 1.0,
        'max_tokens': 0,
        'enabled': True,
    }
    return {**item, 'rights': rights} if rights else item


def _write(device, templates):
    prefs = json.loads(device['preferences'].read_text())
    prefs['_users'][device['owner']]['persona_templates'] = templates
    device['preferences'].write_text(json.dumps(prefs))


def _held(device):
    mine = json.loads(device['preferences'].read_text())['_users'].get(device['owner'], {})
    return {item['id']: item for item in mine.get('persona_templates', [])}


@pytest.fixture
def paired(devices):  # noqa: F811
    for device in devices:
        device['preferences'] = device['root'] / 'user_prefs.json'
        device['preferences'].write_text(json.dumps({'_users': {device['owner']: {}}}))
    return devices


def test_the_rights_reach_the_other_device_with_the_personality(paired, monkeypatch):
    phone, desktop = paired
    _write(desktop, [_template('user-pruefer', 'Prüfer', {'mail': False}), _template('user-helfer', 'Helfer')])
    _exchange(paired, {}, monkeypatch)
    assert _held(phone)['user-pruefer']['rights'] == {'mail': False}
    assert 'rights' not in _held(phone)['user-helfer']
    # Loosened on the phone: the desktop follows.
    _write(phone, [_template('user-pruefer', 'Prüfer', {'mail': 'read'}), _template('user-helfer', 'Helfer')])
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(desktop)['user-pruefer']['rights'] == {'mail': 'read'}


def _texted(identifier, name, text, rights=None):
    item = _template(identifier, name, rights)
    item['system_prompt'] = text
    return item


def test_two_new_devices_changing_one_personality_at_once_agree_on_the_stricter_rights(paired, monkeypatch):
    phone, desktop = paired
    _write(desktop, [_template('user-pruefer', 'Prüfer', {'calendar': 'read'})])
    _exchange(paired, {}, monkeypatch)
    # At the same time: the desktop forbids mail, the phone changes the text and lets it read the calendar again.
    _write(desktop, [_template('user-pruefer', 'Prüfer', {'calendar': 'read', 'mail': False})])
    _write(phone, [_texted('user-pruefer', 'Prüfer', 'Du prüfst gründlich.')])
    _exchange(paired, {}, monkeypatch, paired=True)
    joined = _texted('user-pruefer', 'Prüfer', 'Du prüfst gründlich.', {'calendar': 'read', 'mail': False})
    assert _held(desktop)['user-pruefer'] == joined
    assert _held(phone)['user-pruefer'] == joined
    # No lasting conflict: the next sync agrees.
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _held(phone)['user-pruefer'] == _held(desktop)['user-pruefer'] == joined


def test_two_new_devices_changing_the_text_both_take_the_same_one(paired, monkeypatch):
    phone, desktop = paired
    _write(desktop, [_template('user-pruefer', 'Prüfer')])
    _exchange(paired, {}, monkeypatch)
    _write(desktop, [_texted('user-pruefer', 'Prüfer', 'Text vom PC.', {'mail': 'read'})])
    _write(phone, [_texted('user-pruefer', 'Prüfer', 'Text vom Handy.', {'web': False})])
    _exchange(paired, {}, monkeypatch, paired=True)
    held = _held(desktop)['user-pruefer']
    assert held == _held(phone)['user-pruefer']
    assert held['system_prompt'] in ('Text vom PC.', 'Text vom Handy.')
    assert held['rights'] == {'mail': 'read', 'web': False}
    states = _exchange(paired, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]


def test_the_join_keeps_the_text_of_the_device_that_changed_it_whichever_side_it_is():
    from myai.app.device_preference_records import join_persona
    from myai.app.device_sync_merge import digest

    def record(value):
        return {'id': 'user-pruefer', 'kind': 'preference', 'values': {'value': value}}

    base = digest(record(_template('user-pruefer', 'Prüfer', {'calendar': 'read'})))
    rights_only = record(_template('user-pruefer', 'Prüfer', {'calendar': 'read', 'mail': False}))
    for text in ('Du prüfst gründlich.', 'Anderer Text.', 'Noch einer.'):
        text_only = record(_texted('user-pruefer', 'Prüfer', text))
        joined = _texted('user-pruefer', 'Prüfer', text, {'calendar': 'read', 'mail': False})
        assert join_persona(rights_only, text_only, base)['values']['value'] == joined
        assert join_persona(text_only, rights_only, base)['values']['value'] == joined
    # A deleted personality on one side stays a conflict to look at.
    assert join_persona(rights_only, None, base) is None
