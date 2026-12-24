import asyncio
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
import myai.assistant as assistant
from myai import model_roles
import myai.api.prefs_routes as prefs


@pytest.fixture(autouse=True)
def preference_file(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


def put(owner, main=None, research=None, images=None):
    def bind(value):
        if value is None:
            return None
        record = assistant.read_provider(owner, value['provider'])
        return {**value, 'base_url': record['base_url'] if record else 'https://missing.example'}

    return asyncio.run(
        model_roles.set_model_roles(
            request(owner, {'roles': {'main': bind(main), 'research': bind(research), 'images': bind(images)}})
        )
    )


def test_role_preferences_are_owned_and_allow_independent_models(database):
    save('alice', 'openai', 'provider-default', 'synthetic-secret')
    selection = {'provider': 'openai', 'model': 'another-model'}
    result = put('alice', selection, selection)
    assert result['roles']['main']['available']
    assert result['roles']['research']['model'] == 'another-model'
    assert 'synthetic-secret' not in json.dumps(result)
    assert model_roles.resolve_role('alice', 'research')['model'] == 'another-model'
    assert model_roles.get_model_roles(request('bob'))['roles'] == dict.fromkeys(model_roles.ROLES)
    assert model_roles.resolve_role('bob', 'main') is None
    assert 'synthetic-secret' not in open(prefs.PREFS_FILE).read()


def test_rotation_and_target_change_invalidate_bindings(database):
    assistant._save(
        'alice',
        {'provider': 'custom', 'base_url': 'https://first.example/v1', 'model': 'default', 'api_key': 'synthetic'},
    )
    put('alice', {'provider': 'custom', 'model': 'special'})
    assistant._save('alice', {'provider': 'custom', 'api_key': 'rotated'}, checked_key=True)
    assert model_roles.resolve_role('alice', 'main')['key'] == 'rotated'
    model_roles.invalidate_provider('alice', 'custom')
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://second.example/v1'})
    assert model_roles.resolve_role('alice', 'main') is None
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://first.example/v1'})
    assert model_roles.resolve_role('alice', 'main') is None
    assert not model_roles.get_model_roles(request('alice'))['roles']['main']['available']
    put('alice', {'provider': 'custom', 'model': 'special'})
    assert model_roles.resolve_role('alice', 'main') is not None


def test_missing_provider_and_invalid_requests_never_overwrite(database):
    save('alice', 'openai', 'default', 'synthetic-secret')
    put('alice', {'provider': 'openai', 'model': 'manual'})
    for bad in ({'provider': 'anthropic', 'model': 'x'}, {'provider': 'openai', 'model': 'synthetic-secret'}):
        with pytest.raises(HTTPException):
            put('alice', bad)
        assert model_roles.resolve_role('alice', 'main')['model'] == 'manual'
    assistant.delete_provider('openai', request('alice'))
    assert model_roles.resolve_role('alice', 'main') is None


def test_saving_preserves_other_owner_and_preferences(database):
    save('alice', 'openai', 'default', 'synthetic')
    save('bob', 'openai', 'default', 'synthetic')
    prefs._save_for_user('alice', {'persona_custom': {'name': 'Alice'}})
    put('bob', {'provider': 'openai', 'model': 'b'})
    put('alice', {'provider': 'openai', 'model': 'a'})
    assert assistant._owner_preferences('alice')['persona_custom'] == {'name': 'Alice'}
    assert model_roles.resolve_role('bob', 'main')['model'] == 'b'


def test_partial_updates_and_explicit_image_protocol(database):
    save('alice', 'openai', 'default', 'synthetic')
    put('alice', {'provider': 'openai', 'model': 'chat'})
    result = asyncio.run(
        model_roles.set_model_roles(
            request(
                'alice',
                {
                    'roles': {
                        'images': {
                            'provider': 'openai',
                            'model': 'image-model',
                            'base_url': 'https://api.openai.com/v1',
                            'api': 'openai-images',
                        }
                    }
                },
            )
        )
    )
    assert result['roles']['main']['model'] == 'chat'
    assert model_roles.resolve_role('alice', 'images')['api'] == 'openai-images'
    assert result['supported_image_providers'] == ['openai', 'custom', 'local', 'together']
    for selection in (
        {'provider': 'openai', 'model': 'image-model', 'base_url': 'https://api.openai.com/v1'},
        {'provider': 'openai', 'model': 'image-model', 'base_url': 'https://api.openai.com/v1', 'api': 'chat'},
        {
            'provider': 'anthropic',
            'model': 'image-model',
            'base_url': 'https://api.anthropic.com',
            'api': 'openai-images',
        },
    ):
        with pytest.raises(HTTPException):
            asyncio.run(model_roles.set_model_roles(request('alice', {'roles': {'images': selection}})))
    with pytest.raises(HTTPException):
        asyncio.run(
            model_roles.set_model_roles(
                request(
                    'alice',
                    {
                        'roles': {
                            'research': {
                                'provider': 'openai',
                                'model': 'gpt-image-1',
                                'base_url': 'https://api.openai.com/v1',
                            }
                        }
                    },
                )
            )
        )
    assert model_roles.resolve_role('alice', 'images')['model'] == 'image-model'


def test_stale_displayed_target_is_rejected(database):
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://first.example/v1', 'model': 'default'})
    assistant._save('alice', {'provider': 'custom', 'base_url': 'https://second.example/v1'})
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            model_roles.set_model_roles(
                request(
                    'alice',
                    {
                        'roles': {
                            'research': {
                                'provider': 'custom',
                                'model': 'manual',
                                'base_url': 'https://first.example/v1',
                            }
                        }
                    },
                )
            )
        )
    assert error.value.status_code == 409
    assert model_roles.resolve_role('alice', 'research') is None


def test_learning_may_use_the_chat_model_but_only_when_chosen(database):
    """O1 Paket 5a: „Automatisch lernen“ (upkeep) is set alone, may be the chat model, never follows it by itself."""
    from myai import upkeep

    save('alice', 'openai', 'chat-model', 'synthetic-secret')
    put('alice', {'provider': 'openai', 'model': 'chat-model'})
    assert model_roles.resolve_role('alice', 'upkeep', inherit_chat=False) is None
    assert upkeep.model_for('alice') is None
    base_url = assistant.read_provider('alice', 'openai')['base_url']
    choice = {'provider': 'openai', 'model': 'chat-model', 'base_url': base_url}
    result = asyncio.run(model_roles.set_model_roles(request('alice', {'roles': {'upkeep': choice}})))
    assert result['roles']['upkeep']['ready'] and result['roles']['main']['model'] == 'chat-model'
    assert upkeep.model_for('alice')['model'] == 'chat-model'
