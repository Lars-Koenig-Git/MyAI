import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from test_assistant_credentials import database, request, save
import myai.assistant as assistant
import myai.search_settings as search
from myai.api import prefs_routes


@pytest.fixture(autouse=True)
def search_db(monkeypatch, database, tmp_path):
    monkeypatch.setattr(search, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


def test_brave_keys_are_encrypted_owned_separate_and_local(monkeypatch, database):
    def no_network(*args, **kwargs):
        raise AssertionError('saving must not use the network')

    async def save_without_network():
        with monkeypatch.context() as guard:
            guard.setattr('socket.socket.connect', no_network)
            result_a = await search.save_search_settings(request('alice', {'api_key': key_a}))
            result_b = await search.save_search_settings(request('bob', {'api_key': key_b}))
            return result_a, result_b

    key_a, key_b = 'synthetic-brave-alice', 'synthetic-brave-bob'
    save('alice', 'openai', 'sample-model', 'synthetic-model-key')
    result_a, result_b = asyncio.run(save_without_network())
    assert key_a not in json.dumps(result_a) and key_b not in json.dumps(result_b)
    assert key_a not in json.dumps(search.get_search_settings(request('alice')))
    assert search.read_search_key('alice') == key_a
    assert search.read_search_key('bob') == key_b
    assert search.read_search_key('carol') is None
    assert assistant.read_provider('alice', 'openai')['key'] == 'synthetic-model-key'
    with database.connect() as connection:
        rows = (
            connection.execute(
                text(
                    'select id, owner, api_key, base_url, is_enabled, cached_models, pinned_models, model_refresh_mode from model_endpoints'
                )
            )
            .mappings()
            .all()
        )
    brave = [row for row in rows if row['base_url'] == 'https://api.search.brave.com']
    assert len(brave) == 2 and len({row['id'] for row in brave}) == 2
    assert all(
        row['api_key'].startswith('enc:') and key_a not in row['api_key'] and key_b not in row['api_key']
        for row in brave
    )
    assert all(
        not row['is_enabled']
        and row['cached_models'] == '[]'
        and row['pinned_models'] == '[]'
        and row['model_refresh_mode'] == 'manual'
        for row in brave
    )
    assert search.delete_search_settings(request('alice'))['configured'] is False
    assert search.read_search_key('alice') is None and search.read_search_key('bob') == key_b
    assert assistant.read_provider('alice', 'openai')['key'] == 'synthetic-model-key'


def test_search_rejects_credentials_as_ciphertext_and_api_tokens():
    for body in (
        {'api_key': 'enc:plaintext'},
        {'api_key': ''},
        {'api_key': 'Klüß'},
        {'api_key': 'two words'},
        {'api_key': 'x' * 4097},
        {'api_key': 'fake', 'base_url': 'https://attacker.invalid'},
    ):
        with pytest.raises(Exception) as exc:
            asyncio.run(search.save_search_settings(request('alice', body)))
        assert exc.value.status_code == 422
    token_request = SimpleNamespace(state=SimpleNamespace(current_user='alice', api_token=True))
    with pytest.raises(Exception) as exc:
        search.get_search_settings(token_request)
    assert exc.value.status_code in (401, 403)


def test_brave_probe_uses_only_the_current_owners_saved_key_and_respects_web_off(monkeypatch):
    from myai import assistant_context, web_access

    async def probe(owner, key):
        assert (owner, key) == ('alice', 'synthetic-alice-brave')
        return {'ok': True}

    monkeypatch.setattr(web_access, 'test_brave_connection', probe)
    monkeypatch.setattr(assistant_context, 'web_enabled_for', lambda owner: True)
    asyncio.run(search.save_search_settings(request('alice', {'api_key': 'synthetic-alice-brave'})))
    result = asyncio.run(search.test_search_settings(request('alice')))
    assert result['ok'] is True and result['checked_at']
    assert search.get_search_settings(request('alice'))['verification']['checked_at'] == result['checked_at']
    with pytest.raises(Exception) as missing:
        asyncio.run(search.test_search_settings(request('bob')))
    assert missing.value.detail == search.SEARCH_KEY_REQUIRED
    monkeypatch.setattr(assistant_context, 'web_enabled_for', lambda owner: False)
    monkeypatch.setattr(web_access, 'test_brave_connection', lambda *_: pytest.fail('web is disabled'))
    with pytest.raises(Exception) as disabled:
        asyncio.run(search.test_search_settings(request('alice')))
    assert disabled.value.detail == assistant_context.WEB_DISABLED


def test_brave_verification_is_bound_to_the_key_and_survives_reopening(monkeypatch):
    from myai import web_access

    alice, bob = request('alice'), request('bob')

    async def exercise():
        async def probe(owner, key):
            assert owner == 'alice'
            return {'ok': key == 'known-key', 'message': 'Test result'}

        monkeypatch.setattr(web_access, 'test_brave_connection', probe)
        for owner in ('alice', 'bob'):
            await search.save_search_settings(request(owner, {'api_key': 'known-key'}))
        assert (await search.test_search_settings(alice))['ok'] is True
        assert search.get_search_settings(alice)['verification']['ok'] is True
        assert 'verification' not in search.get_search_settings(bob)
        changed = await search.save_search_settings(request('alice', {'api_key': 'rejected-key'}))
        assert changed['configured'] and 'verification' not in changed
        assert (await search.test_search_settings(alice))['ok'] is False
        assert search.get_search_settings(alice)['verification']['ok'] is False
        assert 'verification' not in search.delete_search_settings(alice)

    asyncio.run(exercise())


def test_brave_probe_cannot_verify_a_replaced_key(monkeypatch):
    from myai import web_access

    async def probe(owner, key):
        assert key == 'old-key'
        await search.save_search_settings(request(owner, {'api_key': 'new-key'}))
        return {'ok': True}

    monkeypatch.setattr(web_access, 'test_brave_connection', probe)
    asyncio.run(search.save_search_settings(request('alice', {'api_key': 'old-key'})))
    with pytest.raises(Exception) as changed:
        asyncio.run(search.test_search_settings(request('alice')))
    assert changed.value.status_code == 409
    assert 'verification' not in search.get_search_settings(request('alice'))


def test_web_authority_is_revoked_when_stream_closes(monkeypatch):
    import myai.engine.agent_loop as loop
    from myai.assistant_context import web_request, approved_model

    save('alice', 'openai', 'sample-model', 'synthetic-model-key')
    held = []

    async def model(*args, **kwargs):
        authority = web_request.get()
        held.append(authority)
        assert authority['owner'] == 'alice' and authority['active'] is True
        assert authority['message'] == 'aktuelle Suche' and authority['enabled'] is True
        yield 'data: {"delta":"synthetic"}\n\n'

    monkeypatch.setattr(loop, 'stream_agent_loop', model)

    async def run():
        response = await assistant.chat(
            request('alice', {'provider': 'openai', 'message': 'aktuelle Suche', 'context': {'web': True}})
        )
        async for chunk in response.body_iterator:
            if '"delta"' in chunk:
                await response.body_iterator.aclose()
                break
        assert held[0]['active'] is False
        assert web_request.get() is None and approved_model.get() is None

    asyncio.run(run())


def test_shared_search_consent_is_owner_scoped_and_bound_to_the_displayed_endpoint(monkeypatch, tmp_path):
    endpoint = 'https://search.example.test/v1/search'
    token = 's' * 43
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    monkeypatch.setenv('MYAI_SEARCH_SERVICE_URL', endpoint)
    monkeypatch.setenv('MYAI_SEARCH_SERVICE_TOKEN', token)
    assert search.get_search_settings(request('alice'))['shared'] == {'endpoint': endpoint, 'enabled': False}
    assert not search.search_available('alice')
    result = asyncio.run(search.set_shared_search(request('alice', {'enabled': True, 'endpoint': endpoint})))
    assert result['shared']['enabled'] and token not in json.dumps(result)
    assert not search.search_available('alice')
    asyncio.run(search.set_search_choice(request('alice', {'choice': 'shared'})))
    assert search.search_available('alice') and not search.search_available('bob')
    assert token not in (tmp_path / 'prefs.json').read_text()
    other = 'https://search2.example.test/v1/search'
    monkeypatch.setenv('MYAI_SEARCH_SERVICE_URL', other)
    assert not search.search_available('alice')
    with pytest.raises(Exception) as mismatch:
        asyncio.run(search.set_shared_search(request('alice', {'enabled': True, 'endpoint': endpoint})))
    assert mismatch.value.status_code == 409
    monkeypatch.setenv('MYAI_SEARCH_SERVICE_URL', endpoint)
    asyncio.run(search.set_shared_search(request('alice', {'enabled': False, 'endpoint': endpoint})))
    assert not search.search_available('alice')


def test_shared_access_saved_in_app_is_encrypted_owned_and_revocable(monkeypatch, database):
    monkeypatch.delenv('MYAI_SEARCH_SERVICE_URL', raising=False)
    monkeypatch.delenv('MYAI_SEARCH_SERVICE_TOKEN', raising=False)
    monkeypatch.setattr('socket.getaddrinfo', lambda *args, **kwargs: pytest.fail('setup must not contact the service'))
    endpoint, token = 'https://search.example.test/v1/search', 's' * 43
    body = {'endpoint': endpoint, 'token': token}
    configured = asyncio.run(search.save_shared_connection(request('alice', body)))
    assert configured['shared'] == {'endpoint': endpoint, 'enabled': True, 'stored': True}
    assert token not in json.dumps(search.get_search_settings(request('alice')))
    assert search.read_shared_search('alice') == (endpoint, token)
    assert search.read_shared_search('bob') is None
    with database.connect() as connection:
        stored_key, model_enabled = connection.execute(text('select api_key, is_enabled from model_endpoints')).one()
    assert stored_key.startswith('enc:') and token not in stored_key and not model_enabled

    alternate = 'https://different.example.test/v1/search'
    changed = asyncio.run(search.save_shared_connection(request('alice', {'endpoint': alternate, 'token': 't' * 43})))
    assert changed['shared']['endpoint'] == alternate
    assert search.read_shared_search('alice') == (alternate, 't' * 43)
    assert 'shared' not in search.delete_shared_connection(request('alice'))
    assert not search.search_available('alice')


@pytest.mark.parametrize(
    'url, token',
    [
        ('https://127.0.0.1/v1/search', 's' * 43),
        ('https://search.local/v1/search', 's' * 43),
        ('http://search.example.test/v1/search', 's' * 43),
        ('https://search.example.test:8080/v1/search', 's' * 43),
        ('https://secret@search.example.test/v1/search', 's' * 43),
        ('https://search.example.test/v1/search?other=true', 's' * 43),
        ('https://search.example.test/v1/token', 's' * 43),
        ('https://search.example.test/v1/search', 'short'),
    ],
)
def test_shared_access_rejects_unsafe_or_unusable_configuration(monkeypatch, url, token):
    monkeypatch.delenv('MYAI_SEARCH_SERVICE_URL', raising=False)
    monkeypatch.delenv('MYAI_SEARCH_SERVICE_TOKEN', raising=False)
    with pytest.raises(Exception) as error:
        asyncio.run(search.save_shared_connection(request('alice', {'endpoint': url, 'token': token})))
    assert error.value.status_code == 422
    assert search.read_shared_search('alice') is None
