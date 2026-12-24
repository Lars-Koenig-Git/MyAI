"""U4: the assistant's name in one place."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from myai import assistant_name  # noqa: E402
from myai.app import desktop_notice  # noqa: E402


def test_names_are_plain():
    assert assistant_name.clean('  Nova   Zwei ') == 'Nova Zwei'
    assert assistant_name.clean('Jürgen-3') == 'Jürgen-3'
    for bad in ("Nova'; rm", 'x' * 31, '<b>', '', '-Nova', None, 7):
        assert assistant_name.clean(bad) is None


def test_routes_store_the_name_per_person(monkeypatch):
    prefs = {}
    patch_assistant(monkeypatch, '_owner', lambda request: 'alice')
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: prefs.get(owner, {}))
    monkeypatch.setattr(
        'myai.api.prefs_routes._update_for_user',
        lambda owner, change, inherit_legacy: change(prefs.setdefault(owner, {})),
    )
    assert assistant_name.read_name(None) == {'name': 'MyAI', 'default': 'MyAI'}
    assert assistant_name.save_name(assistant_name.NameInput(name='Nova'), None)['name'] == 'Nova'
    assert assistant_name.name_for('alice') == 'Nova' and assistant_name.name_for('bob') == 'MyAI'
    with pytest.raises(HTTPException):
        assistant_name.save_name(assistant_name.NameInput(name='<script>'), None)
    assert assistant_name.save_name(assistant_name.NameInput(name='  '), None)['name'] == 'MyAI'


def test_desktop_notices_use_only_a_checked_name(monkeypatch):
    monkeypatch.setattr(desktop_notice.os, 'name', 'posix')
    monkeypatch.setattr(desktop_notice, 'desktop_bus', lambda: 'unix:path=/run/bus')
    monkeypatch.setattr(desktop_notice.os, 'access', lambda path, mode: True)
    command = desktop_notice.notice_command(schedule=True, name='Nova')
    assert command[1:4] == ['--app-name=Nova', '--', 'Nova'] and 'Öffne Nova' in command[4]
    unsafe = desktop_notice.notice_command(schedule=True, name="x'; Remove-Item")
    assert unsafe[3] == 'MyAI'
