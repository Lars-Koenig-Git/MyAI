"""Dauerläufer (A4): settings for starting at login and ending MyAI."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import asyncio  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from myai.app import background_mode  # noqa: E402


def request(owner='alice', admin=True):
    manager = SimpleNamespace(
        get_username_for_token=lambda token: owner if token == 't' else None, is_admin=lambda name: admin
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(auth_manager=manager)), cookies={'odysseus_session': 't'}
    )


def test_status_and_switch_use_the_installed_timer_manager(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(background_mode, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(background_mode.desktop_background, 'installed_profile', lambda directory: True)
    monkeypatch.setattr(background_mode, 'profile_mode', lambda directory: 'sqlite')
    monkeypatch.setattr(
        background_mode.desktop_background,
        'control_installed',
        lambda directory, action: calls.append(action) or action == 'autostart-enable',
    )
    monkeypatch.setenv(background_mode.BACKGROUND_ENV, '1')
    state = background_mode.set_background(background_mode.AutostartInput(enabled=True), request(), 'alice')
    assert {key: state[key] for key in ('available', 'enabled', 'protected', 'background')} == {
        'available': True,
        'enabled': True,
        'protected': False,
        'background': True,
    } and state['version']
    assert background_mode.background_status(request(), 'alice')['enabled'] is False
    assert calls == ['autostart-enable', 'autostart-status']
    for denied in (request(admin=False), request(owner='bob')):
        with pytest.raises(HTTPException) as refused:
            background_mode.set_background(background_mode.AutostartInput(enabled=False), denied, 'alice')
        assert refused.value.status_code == 403


def test_a_development_run_shows_no_switch(monkeypatch, tmp_path):
    monkeypatch.setattr(background_mode, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(background_mode.desktop_background, 'installed_profile', lambda directory: False)
    monkeypatch.setattr(background_mode, 'profile_mode', lambda directory: 'sqlite')
    assert background_mode.background_status(request(), 'alice')['available'] is False
    with pytest.raises(HTTPException) as refused:
        background_mode.set_background(background_mode.AutostartInput(enabled=True), request(), 'alice')
    assert refused.value.status_code == 409


def test_stop_ends_the_server_after_answering(monkeypatch):
    raised = []
    monkeypatch.setattr(background_mode.signal, 'raise_signal', raised.append)

    async def run():
        result = await background_mode.stop(request(), 'alice')
        assert raised == []
        await asyncio.sleep(0.7)
        return result

    assert asyncio.run(run()) == {'stopping': True} and raised == [background_mode.signal.SIGINT]
    with pytest.raises(HTTPException):
        asyncio.run(background_mode.stop(request(admin=False), 'alice'))


def test_myai_learns_for_a_signed_in_person_or_when_it_may_run_in_the_background(monkeypatch, tmp_path):
    from myai.base.auth import AuthManager

    auth = AuthManager(str(tmp_path / 'auth.json'))
    auth.setup('alice', 'synthetic-password')
    clock, calls, on = {'now': 1000.0}, [], {'value': False}
    monkeypatch.setattr(background_mode, '_known', {})
    monkeypatch.setattr(background_mode.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(background_mode, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(background_mode.desktop_background, 'installed_profile', lambda directory: True)
    monkeypatch.setattr(
        background_mode.desktop_background,
        'control_installed',
        lambda directory, action: calls.append(action) or on['value'],
    )
    token = auth.create_session_trusted('alice')
    assert background_mode.may_learn(auth, 'alice') and calls == []
    assert not background_mode.may_learn(auth, 'bob') and not background_mode.may_learn(None, 'alice')
    auth.revoke_token(token)  # signed out
    assert not background_mode.may_learn(auth, 'alice') and not background_mode.may_learn(auth, 'alice')
    assert calls == ['autostart-status']  # the PC is not asked every minute
    on['value'] = True
    clock['now'] += background_mode._ASK_EVERY
    assert background_mode.may_learn(auth, 'alice')
    # A session that ran out is signed out as well; a PC that does not answer says no.
    on['value'] = False
    background_mode._known.clear()
    auth.create_session_trusted('alice')
    for session in auth._sessions.values():
        session['expiry'] = 1
    assert not background_mode.may_learn(auth, 'alice')
    background_mode._known.clear()

    def silent(directory, action):
        raise ValueError('antwortet nicht')

    monkeypatch.setattr(background_mode.desktop_background, 'control_installed', silent)
    assert not background_mode.may_learn(auth, 'alice')
