import asyncio

import pytest
from fastapi import HTTPException

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant
from myai import assistant, mail_model, model_roles, offline_model

CLOUD = {'provider': 'together', 'model': 'chat-model', 'base_url': 'https://api.together.xyz/v1'}
OTHER = {'provider': 'openai', 'model': 'other', 'base_url': 'https://api.openai.com/v1'}
LOCAL = {'provider': 'local', 'model': 'qwen-local', 'base_url': 'http://127.0.0.1:11434'}


@pytest.fixture
def setup(monkeypatch):
    state = {'roles': {}, 'prefs': {}, 'available': [CLOUD, OTHER, LOCAL]}
    monkeypatch.setattr(model_roles, '_saved', lambda owner: state['roles'])
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: state['prefs'])
    monkeypatch.setattr(mail_model, '_prefs', lambda owner: {**state['prefs'], 'myai_model_roles': state['roles']})

    def connection(owner, binding):
        match = next(
            (item for item in state['available'] if binding and all(binding.get(k) == v for k, v in item.items())), None
        )
        return {**match, 'key': 'synthetic'} if match else None

    monkeypatch.setattr(model_roles, '_connection', connection)
    return state


def test_mail_follows_the_chat_model_by_default(setup):
    assert mail_model.resolve('alice', CLOUD)['model'] == 'chat-model'
    setup['roles']['main'] = OTHER
    assert mail_model.resolve('alice')['model'] == 'other'
    setup['roles'].clear()
    setup['prefs'][mail_model.LAST_CHAT] = CLOUD
    assert mail_model.resolve('alice')['model'] == 'chat-model', 'mail rules follow the chat model used last'
    setup['prefs'].clear()
    assert mail_model.resolve('alice') is None, 'without any chat model: the private local model as before'


def test_a_chosen_mail_model_wins_and_never_falls_back_to_another(setup):
    setup['roles']['mail'] = LOCAL
    assert mail_model.resolve('alice', CLOUD)['provider'] == 'local'
    setup['available'].remove(LOCAL)
    with pytest.raises(HTTPException) as unavailable:
        mail_model.resolve('alice', CLOUD)
    assert unavailable.value.status_code == 409


def test_local_mail_model_keeps_the_local_checks_and_current_tracks_changes(setup, monkeypatch):
    checked = []

    async def local_check(owner):
        checked.append(owner)
        return {'model': 'qwen-local', 'base_url': LOCAL['base_url'], 'key': ''}

    monkeypatch.setattr(offline_model, 'get', local_check)
    setup['roles']['mail'] = LOCAL
    record = asyncio.run(mail_model.get('alice', CLOUD))
    assert record['provider'] == 'local' and checked == ['alice']
    assert mail_model.current('alice', record)
    setup['roles']['mail'] = OTHER
    assert not mail_model.current('alice', record)

    setup['roles'].clear()
    fallback = asyncio.run(mail_model.get('alice'))
    assert fallback['model'] == 'qwen-local' and 'provider' not in fallback


def test_only_this_device_never_uses_the_chat_model(setup, monkeypatch):
    async def local_check(owner):
        return {'model': 'built-in', 'base_url': '', 'key': '', 'kind': 'android-llama'}

    monkeypatch.setattr(offline_model, 'get', local_check)
    setup['prefs'][mail_model.ON_DEVICE] = True
    assert mail_model.resolve('alice', CLOUD) is None
    assert asyncio.run(mail_model.get('alice', CLOUD))['model'] == 'built-in'


def test_a_running_rule_keeps_its_model_when_the_chat_model_changes(setup):
    setup['prefs'][mail_model.LAST_CHAT] = CLOUD
    record = asyncio.run(mail_model.get('alice'))
    setup['prefs'][mail_model.LAST_CHAT] = OTHER
    assert mail_model.current('alice', record)
    setup['prefs'][mail_model.ON_DEVICE] = True
    assert not mail_model.current('alice', record), 'a private choice made meanwhile stops it'


def test_unreadable_settings_stop_mail_and_odd_model_names_are_ignored(setup, monkeypatch):
    from myai.api import prefs_routes

    monkeypatch.undo()  # read the real settings file instead of the fixture's

    def broken(*, strict=False):
        raise ValueError('kaputt')

    monkeypatch.setattr(prefs_routes, '_load', broken)
    with pytest.raises(HTTPException) as unreadable:
        mail_model.resolve('alice', CLOUD)
    assert unreadable.value.status_code == 409
    assert mail_model._valid_chat_model({**CLOUD, 'model': 'bad\nname'}) is None
