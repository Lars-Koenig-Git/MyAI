"""U6: model setup syncs without keys; a key moves only on an explicit push (synthetic keys only)."""

import json
import sys

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401
from myai.base.database import ModelEndpoint, PendingExternalAction
from myai import data_services, model_setup
from myai.assistant import _endpoint_id
from assistant_patch import patch_assistant
from myai.app import device_key_transfer as keys
from myai.app import device_preference_records as prefs
from myai.app.device_memory_recovery import pending_preference_sync
from myai.app.device_sync_store import DevicePeer, read_peer

OPENAI = 'https://api.openai.com/v1'
DESKTOP_KEY = 'sk-synthetic-desktop-0001'
PHONE_KEY = 'sk-synthetic-phone-0002'
SEARCH_KEY = 'synthetic-brave-key-0003'
SECRETS = (DESKTOP_KEY.encode(), PHONE_KEY.encode(), SEARCH_KEY.encode())


def record(identifier, value):
    return {'id': identifier, 'kind': 'preference', 'values': {'value': value}}


def role(provider='openai', model='gpt-synthetic', base_url=OPENAI):
    return {'provider': provider, 'model': model, 'base_url': base_url}


# Records ---------------------------------------------------------------------


def test_model_setup_records_exist_only_from_protocol_26_and_keep_device_only_choices_local():
    local = 'http://127.0.0.1:11434/api'
    owner = {
        'myai_assistant_name': 'Nova',
        'myai_provider_setup': {'openai': {'model': 'gpt-synthetic', 'base_url': OPENAI}},
        'myai_model_roles': {
            'main': role(),
            'mail': role('local', 'qwen-synthetic', local),
            'research': None,
        },
        'myai_persona_models': {'user-analyst': 'openai', 'user-local': 'local'},
        'myai_memory_threshold': 0.5,
    }
    records, blocked = prefs.export_with_blocked(owner, limit=10)
    assert [item['id'] for item in records] == [
        'model-provider-openai',
        'model-role-main',
        'myai_assistant_name',
        'myai_memory_threshold',
        'persona-model-user-analyst',
    ]
    # A role or personality on this device's local model blocks, so a peer never overwrites it.
    assert blocked == ['model-role-mail', 'persona-model-user-local']
    assert 'api_key' not in json.dumps(records) and 'key' not in records[0]['values']['value']
    prefs.check_identifier('model-provider-openai')
    for invalid in ('model-provider-local', 'model-role-unknown', 'persona-model-other', 'model-provider-'):
        with pytest.raises(ValueError):
            prefs.check_identifier(invalid)
    for identifier, value in (
        ('myai_assistant_name', 'Nova<script>'),
        ('model-provider-openai', {'model': 'x', 'base_url': 'https://evil.example/v1'}),
        ('model-provider-custom', {'model': 'x', 'base_url': 'http://127.0.0.1:8080/v1'}),
        ('model-provider-openai', {'model': 'x', 'base_url': OPENAI, 'api_key': 'sk-x'}),
        ('model-role-images', role()),
        ('persona-model-user-a', 'local'),
    ):
        with pytest.raises(ValueError):
            prefs.normalize(
                record(identifier, value),
            )


def test_map_records_compare_and_swap_their_own_entry():
    owner = {'myai_model_roles': {'main': role(), 'research': role(model='old')}, 'other': 1}
    updated, rejected = prefs.apply_batch(
        owner,
        [
            (record('model-role-main', role()), record('model-role-main', role(model='new'))),
            (record('model-role-research', role(model='stale')), None),
            (None, record('persona-model-user-a', 'openai')),
        ],
    )
    assert rejected == {'model-role-research'}
    assert updated['myai_model_roles'] == {'main': role(model='new'), 'research': role(model='old')}
    assert updated['myai_persona_models'] == {'user-a': 'openai'} and updated['other'] == 1
    removed, rejected = prefs.apply_batch(
        updated,
        [(record('model-role-main', role(model='new')), None)],
    )
    assert not rejected and removed['myai_model_roles'] == {'research': role(model='old')}


# Endpoints from a synced setup -------------------------------------------------


def _row(device, provider='openai'):
    with device['sessions']() as db:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(device['owner'], provider)).first()
        return None if row is None else {'key': row.api_key, 'base_url': row.base_url, 'pinned': row.pinned_models}


def _endpoint(device, provider='openai', *, key=None, model='gpt-synthetic', base_url=OPENAI):
    with device['sessions'].begin() as db:
        db.add(
            ModelEndpoint(
                id=_endpoint_id(device['owner'], provider),
                owner=device['owner'],
                name=provider,
                base_url=base_url,
                api_key=key,
                pinned_models=json.dumps([model]),
                model_refresh_mode='manual',
            )
        )


def test_synced_setup_never_writes_changes_or_clears_a_key(devices):
    phone, _ = devices
    custom = 'https://models.example.test/v1'
    _endpoint(phone, key=PHONE_KEY, model='phone-model')
    _endpoint(phone, 'custom', key=PHONE_KEY, base_url=custom)
    before = {
        'openai': {'model': 'phone-model', 'base_url': OPENAI},
        'custom': {'model': 'gpt-synthetic', 'base_url': custom},
    }
    after = {
        'openai': {'model': 'desktop-model', 'base_url': OPENAI},
        'custom': {'model': 'other', 'base_url': 'https://elsewhere.example.test/v1'},
        'anthropic': {'model': 'claude-synthetic', 'base_url': 'https://api.anthropic.com'},
    }
    with phone['sessions'].begin() as db:
        model_setup.apply_setup(db, 'phone', before, after)
    assert _row(phone) == {'key': PHONE_KEY, 'base_url': OPENAI, 'pinned': '["desktop-model"]'}
    # A key stays with the address it was given for.
    assert _row(phone, 'custom') == {'key': PHONE_KEY, 'base_url': custom, 'pinned': '["gpt-synthetic"]'}
    assert _row(phone, 'anthropic') == {
        'key': None,
        'base_url': 'https://api.anthropic.com',
        'pinned': '["claude-synthetic"]',
    }
    with phone['sessions'].begin() as db:
        model_setup.apply_setup(db, 'phone', after, {})
    assert _row(phone)['key'] == PHONE_KEY and _row(phone, 'custom')['key'] == PHONE_KEY
    assert _row(phone, 'anthropic') is None


# Two devices -------------------------------------------------------------------


def _prefs(device):
    return json.loads(device['preferences'].read_bytes())['_users'][device['owner']]


def _write_prefs(device, values):
    device['preferences'].write_text(json.dumps({'_users': {device['owner']: values}}), encoding='utf-8')


def _sync(devices, monkeypatch, *, paired=True):
    return _exchange(devices, {}, monkeypatch, paired=paired)


def _no_secret_left_in_sync_state(devices, states):
    assert not any(secret in json.dumps(states).encode() for secret in SECRETS)
    for device in devices:
        assert not any(secret in device['preferences'].read_bytes() for secret in SECRETS)
        with device['sessions']() as db:
            for peer in db.query(DevicePeer).all():
                stored = f'{peer.baseline_json}{peer.pending_json}{peer.choices_json}'
                assert not any(secret.decode() in stored for secret in SECRETS)
            for row in db.query(PendingExternalAction).all():
                assert not any(secret.decode() in row.payload for secret in SECRETS)
        assert not pending_preference_sync(device['sessions'])
        database = (device['root'] / 'test.sqlite').read_bytes()
        assert not any(secret in database for secret in SECRETS), 'keys are encrypted at rest'


def test_phone_takes_over_model_setup_but_never_a_key(devices, monkeypatch):
    phone, desktop = devices
    _endpoint(desktop, key=DESKTOP_KEY, model='gpt-synthetic')
    _endpoint(desktop, 'local', model='qwen-local', base_url='http://127.0.0.1:11434/api')
    # The desktop set up its model before U6: the first sync copies it once.
    _write_prefs(
        desktop,
        {
            'myai_assistant_name': 'Nova',
            'myai_model_roles': {'main': role(), 'mail': role('local', 'qwen-local', 'http://127.0.0.1:11434/api')},
            'myai_persona_models': {'user-analyst': 'openai'},
        },
    )
    _write_prefs(phone, {'myai_model_roles': {'mail': role('local', 'phone-local', 'http://127.0.0.1:11434/api')}})
    _sync(devices, monkeypatch, paired=False)
    states = _sync(devices, monkeypatch)
    assert _prefs(desktop)['myai_provider_setup'] == {'openai': {'model': 'gpt-synthetic', 'base_url': OPENAI}}
    received = _prefs(phone)
    assert received['myai_assistant_name'] == 'Nova'
    assert received['myai_persona_models'] == {'user-analyst': 'openai'}
    # The main role follows; each device keeps its own local mail model.
    assert received['myai_model_roles'] == {
        'main': role(),
        'mail': role('local', 'phone-local', 'http://127.0.0.1:11434/api'),
    }
    assert _row(phone) == {'key': None, 'base_url': OPENAI, 'pinned': '["gpt-synthetic"]'}
    assert _row(phone, 'local') is None
    with phone['sessions']() as db:
        notices = [
            json.loads(row.payload)['summary']
            for row in db.query(PendingExternalAction).filter_by(domain='device_setup')
        ]
    assert notices == ['Modell-Einrichtung vom PC übernommen: OpenAI → gpt-synthetic']
    _no_secret_left_in_sync_state(devices, states)

    # A key the phone has meanwhile is never touched by a later model change.
    with phone['sessions'].begin() as db:
        db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'openai')).update({'api_key': PHONE_KEY})
    values = _prefs(desktop)
    values['myai_provider_setup']['openai']['model'] = 'gpt-newer'
    _write_prefs(desktop, values)
    with desktop['sessions'].begin() as db:
        db.query(ModelEndpoint).filter_by(id=_endpoint_id('desktop', 'openai')).update(
            {'pinned_models': '["gpt-newer"]'}
        )
    states = _sync(devices, monkeypatch)
    assert _row(phone) == {'key': PHONE_KEY, 'base_url': OPENAI, 'pinned': '["gpt-newer"]'}
    # Deleting the provider on the desktop keeps the phone's own key.
    values = _prefs(desktop)
    del values['myai_provider_setup']['openai']
    _write_prefs(desktop, values)
    _sync(devices, monkeypatch)
    assert 'openai' not in _prefs(phone)['myai_provider_setup']
    assert _row(phone)['key'] == PHONE_KEY
    _no_secret_left_in_sync_state(devices, states)


# Key push ------------------------------------------------------------------------


def _pin(device):
    return device['identity'][2].hex()


def _search_key(device, key):
    with device['sessions'].begin() as db:
        db.add(
            ModelEndpoint(
                id=_endpoint_id(device['owner'], 'search-brave'),
                owner=device['owner'],
                name='Brave Search',
                base_url='https://api.search.brave.com',
                api_key=key,
                is_enabled=False,
            )
        )


def _log(device):
    with device['sessions']() as db:
        return [
            (row.action, json.loads(row.payload)['summary'], row.status)
            for row in db.query(PendingExternalAction)
            .filter_by(domain='device_key')
            .order_by(PendingExternalAction.created_at)
        ]


def test_tavily_key_moves_on_click_like_the_brave_key(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    with desktop['sessions'].begin() as db:
        db.add(
            ModelEndpoint(
                id=_endpoint_id(desktop['owner'], 'search-tavily'),
                owner=desktop['owner'],
                name='Tavily',
                base_url='https://api.tavily.com',
                api_key='synthetic-tavily-key',
                is_enabled=False,
            )
        )
    _sync(devices, monkeypatch, paired=False)
    phone_pin = _pin(phone)
    with desktop['sessions']() as db:
        assert keys.local_keys(db, desktop['owner']) == [
            {'name': 'tavily-search', 'label': 'Schlüssel für die Websuche (Tavily)'}
        ]
        keys.queue(db, desktop['owner'], phone_pin, 'tavily-search')
    _sync(devices, monkeypatch)
    with phone['sessions']() as db:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(phone['owner'], 'search-tavily')).one()
        assert (row.api_key, row.base_url, row.is_enabled) == ('synthetic-tavily-key', 'https://api.tavily.com', False)
    assert ('receive', 'Schlüssel für die Websuche (Tavily) vom PC übernommen', 'done') in _log(phone)
    assert not any('synthetic-tavily-key' in summary for _, summary, _ in _log(phone) + _log(desktop))


def test_key_moves_once_on_click_encrypted_and_logged_without_the_key(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    _endpoint(desktop, key=DESKTOP_KEY)
    _search_key(desktop, SEARCH_KEY)
    _sync(devices, monkeypatch, paired=False)
    phone_pin = _pin(phone)
    with desktop['sessions']() as db:
        assert [item['name'] for item in keys.local_keys(db, 'desktop')] == ['openai', 'brave-search']
        with pytest.raises(LookupError):
            keys.queue(db, 'desktop', 'f' * 64, 'openai')  # not paired
        with pytest.raises(KeyError):
            keys.queue(db, 'desktop', phone_pin, 'anthropic')  # no key here
        keys.queue(db, 'desktop', phone_pin, 'openai')
        keys.queue(db, 'desktop', phone_pin, 'brave-search')
    assert keys.status('desktop', phone_pin) == {'openai': 'waiting', 'brave-search': 'waiting'}
    states = _sync(devices, monkeypatch)
    assert _row(phone)['key'] == DESKTOP_KEY
    with phone['sessions']() as db:
        search = db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'search-brave')).one()
        assert search.api_key == SEARCH_KEY and search.is_enabled is False
    assert keys.status('desktop', phone_pin) == {'openai': 'stored', 'brave-search': 'stored'}
    phone_result, desktop_result = (state['result'] for state in states)
    assert phone_result['keys_received'] == {'openai': 'stored', 'brave-search': 'stored'}
    assert desktop_result['keys_sent'] == {'openai': 'stored', 'brave-search': 'stored'}
    assert phone_result['peer_device'] == 'pc'
    assert sorted(_log(phone)) == [
        ('receive', 'OpenAI-Schlüssel vom PC übernommen', 'done'),
        ('receive', 'Schlüssel für die Websuche (Brave) vom PC übernommen', 'done'),
    ]
    assert {entry[1] for entry in _log(desktop)} == {
        'OpenAI-Schlüssel an den PC gesendet',
        'Schlüssel für die Websuche (Brave) an den PC gesendet',
    }
    _no_secret_left_in_sync_state(devices, states)
    # Sent once: the next connection carries nothing, and a later deletion here stays here.
    with desktop['sessions'].begin() as db:
        db.query(ModelEndpoint).filter_by(id=_endpoint_id('desktop', 'openai')).delete()
    states = _sync(devices, monkeypatch)
    assert states[0]['result']['keys_received'] == {} and _row(phone)['key'] == DESKTOP_KEY


def test_a_push_never_replaces_a_different_key(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    _endpoint(desktop, key=DESKTOP_KEY)
    _endpoint(phone, key=PHONE_KEY)
    _sync(devices, monkeypatch, paired=False)
    with desktop['sessions']() as db:
        keys.queue(db, 'desktop', _pin(phone), 'openai')
    _sync(devices, monkeypatch)
    assert _row(phone)['key'] == PHONE_KEY
    assert keys.status('desktop', _pin(phone)) == {'openai': 'kept'}
    assert _log(phone) == [
        ('receive', 'OpenAI-Schlüssel vom PC nicht übernommen: Hier ist schon ein anderer gespeichert', 'declined')
    ]


def test_receiver_refuses_unknown_device_only_and_malformed_offers(devices):
    phone, _ = devices
    _endpoint(phone, 'custom', key=None, base_url='https://models.example.test/v1')
    offers = [
        {'name': 'unknown-provider', 'key': 'sk-x', 'base_url': OPENAI, 'model': ''},
        {'name': 'local', 'key': 'sk-x', 'base_url': 'http://127.0.0.1:11434/api', 'model': ''},
        {'name': 'openai', 'key': 'sk-x', 'base_url': 'https://evil.example/v1', 'model': ''},
        {'name': 'anthropic', 'key': 'bad\nkey', 'base_url': 'https://api.anthropic.com', 'model': ''},
        {'name': 'custom', 'key': 'sk-x', 'base_url': 'https://other.example.test/v1', 'model': ''},
        {'name': 'brave-search', 'key': 'enc:abc', 'base_url': '', 'model': ''},
    ]
    with phone['sessions'].begin() as db:
        results = keys.receive(db, 'phone', offers, 'vom PC')
    assert set(results.values()) == {'refused'}
    assert _row(phone, 'openai') is None and _row(phone, 'custom')['key'] is None
    for bad in (
        {'version': 1, 'device': 'pc', 'offers': [{**offers[0], 'key': 'x' * 4097}]},
        {'version': 1, 'device': 'pc', 'offers': [{**offers[0], 'extra': 1}]},
        {'version': 1, 'device': 'pc', 'offers': [offers[2], offers[2]]},
        {'version': 1, 'device': 'server', 'offers': []},
        {'version': 1, 'device': 'pc', 'offers': [offers[0]] * 33},
        {'version': 2, 'device': 'pc', 'offers': []},
    ):
        with pytest.raises(ValueError):
            keys._parse_offers(bad)


def test_unpaired_peer_gets_no_key_and_cannot_store_one(devices, monkeypatch):
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    _endpoint(desktop, key=DESKTOP_KEY)
    _sync(devices, monkeypatch, paired=False)
    with desktop['sessions']() as db:
        keys.queue(db, 'desktop', _pin(phone), 'openai')
    # The phone removed the pairing meanwhile: it refuses the key in the next session.
    with phone['sessions'].begin() as db:
        peer = read_peer(db, 'phone', _pin(desktop))
        assert peer is not None
    real = keys.read_peer
    monkeypatch.setattr(keys, 'read_peer', lambda db, owner, pin: None if owner == 'phone' else real(db, owner, pin))
    _sync(devices, monkeypatch)
    assert _row(phone)['key'] is None  # The key-free setup arrived, the key did not.
    assert keys.status('desktop', _pin(phone)) == {'openai': 'refused'}


def test_saving_a_provider_keeps_a_key_free_copy_and_shows_a_missing_key(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from myai import assistant
    from myai.api import prefs_routes
    from myai.base import secret_storage

    engine = create_engine(f'sqlite:///{tmp_path / "single.sqlite"}')
    ModelEndpoint.__table__.create(engine)
    patch_assistant(monkeypatch, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', tmp_path / 'prefs.json')
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'synthetic-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    assistant._save('alice', {'provider': 'openai', 'model': 'gpt-synthetic', 'api_key': DESKTOP_KEY})
    assistant._save('alice', {'provider': 'local', 'model': 'qwen', 'base_url': 'http://127.0.0.1:11434/api'})
    saved = prefs_routes._load_for_user('alice')
    assert saved['myai_provider_setup'] == {'openai': {'model': 'gpt-synthetic', 'base_url': OPENAI}}
    assert DESKTOP_KEY.encode() not in (tmp_path / 'prefs.json').read_bytes()
    with assistant.SessionLocal.begin() as db:
        model_setup.apply_setup(
            db, 'alice', {}, {'anthropic': {'model': 'claude', 'base_url': 'https://api.anthropic.com'}}
        )
    missing = assistant._public_provider('alice', 'anthropic')
    assert missing['key_missing'] is True and missing['configured'] is False
    assert assistant._public_provider('alice', 'openai')['key_missing'] is False
    request = SimpleNamespace(state=SimpleNamespace(current_user='alice'))
    assistant.delete_provider('openai', request)
    assert prefs_routes._load_for_user('alice')['myai_provider_setup'] == {}


# Review fixes ------------------------------------------------------------------


@pytest.mark.parametrize(
    'url',
    [
        'https://0.0.0.0',
        'https://0x7f000001',
        'https://2130706433',
        'https://127.1',
        'https://169.254.169.254',
        'https://192.168.1.1/v1',
        'https://10.1.2.3/v1',
        'https://[::1]/v1',
        'https://[::ffff:127.0.0.1]/v1',
        'https://[fe80::1]/v1',
        'https://box.local/v1',
        'https://api.localhost/v1',
        'http://localhost:1234/v1',
    ],
)
def test_device_and_network_addresses_never_sync_or_take_a_key(devices, url):
    phone, _ = devices
    assert model_setup.on_device(url)
    with pytest.raises(ValueError):
        model_setup.clean_setup('custom', {'model': 'x', 'base_url': url})
    with phone['sessions'].begin() as db:
        offer = {'name': 'custom', 'key': 'sk-x', 'base_url': url, 'model': ''}
        assert keys.receive(db, 'phone', [offer], 'vom PC') == {'custom': 'refused'}
    assert _row(phone, 'custom') is None


def test_public_addresses_still_sync():
    for url in ('https://api.openai.com/v1', 'https://8.8.8.8/v1', 'https://models.example.test/v1'):
        assert not model_setup.on_device(url)


def test_a_local_endpoint_is_blocked_and_never_replaced(devices):
    phone, _ = devices
    local = 'http://127.0.0.1:1234/v1'
    _endpoint(phone, 'custom', model='local-model', base_url=local)
    owner = {}
    with phone['sessions']() as db:
        assert model_setup.seed(db, 'phone', owner)
    assert owner['myai_provider_setup'] == {'custom': {'local_only': True}}
    records, blocked = prefs.export_with_blocked(owner, limit=10)
    assert records == [] and blocked == ['model-provider-custom']
    with phone['sessions'].begin() as db:
        model_setup.apply_setup(
            db, 'phone', {}, {'custom': {'model': 'remote', 'base_url': 'https://models.example.test/v1'}}
        )
        model_setup.apply_setup(db, 'phone', {'custom': {'model': 'x', 'base_url': 'https://a.example/v1'}}, {})
    assert _row(phone, 'custom') == {'key': None, 'base_url': local, 'pinned': '["local-model"]'}


def test_setup_or_role_that_cannot_work_here_is_rejected_not_drifting(devices):
    phone, _ = devices
    here, there = 'https://a.example.test/v1', 'https://b.example.test/v1'
    _endpoint(phone, 'custom', key=PHONE_KEY, base_url=here)
    before = {
        'myai_provider_setup': {'custom': {'model': 'gpt-synthetic', 'base_url': here}},
        'myai_model_roles': {'main': role('custom', 'gpt-synthetic', here)},
    }
    after = {
        'myai_provider_setup': {'custom': {'model': 'gpt-synthetic', 'base_url': there}},
        'myai_model_roles': {'main': role('custom', 'other', there), 'research': role()},
    }
    with phone['sessions'].begin() as db:
        result, rejected, notices = model_setup.apply_synced(db, 'phone', before, after)
    assert rejected == {'model-provider-custom', 'model-role-main'}
    assert result['myai_provider_setup'] == before['myai_provider_setup']
    assert result['myai_model_roles'] == {'main': before['myai_model_roles']['main'], 'research': role()}
    assert notices == [] and _row(phone, 'custom')['base_url'] == here


def test_a_peer_moving_an_address_or_the_main_model_leaves_a_notice(devices):
    phone, _ = devices
    _endpoint(phone, 'custom', base_url='https://a.example.test/v1')
    before = {'myai_provider_setup': {'custom': {'model': 'gpt-synthetic', 'base_url': 'https://a.example.test/v1'}}}
    after = {
        'myai_provider_setup': {'custom': {'model': 'gpt-x', 'base_url': 'https://b.example.test/v1'}},
        'myai_model_roles': {'main': role(model='gpt-x')},
    }
    with phone['sessions'].begin() as db:
        _, rejected, notices = model_setup.apply_synced(db, 'phone', before, after)
    assert not rejected
    assert notices == [
        ('address', 'Eigener Server', 'https://b.example.test/v1'),
        ('main', 'OpenAI', 'gpt-x'),
    ]
    keys.log_setup_notices(phone['sessions'], 'phone', 'ab' * 32, notices)
    with phone['sessions']() as db:
        summaries = [
            json.loads(row.payload)['summary']
            for row in db.query(PendingExternalAction).filter_by(domain='device_setup')
        ]
    assert sorted(summaries) == [
        'Adresse für Eigener Server vom gekoppelten Gerät (ababab) übernommen: https://b.example.test/v1',
        'Modell-Einrichtung vom gekoppelten Gerät (ababab) übernommen: OpenAI → gpt-x',
    ]


def test_receiving_logs_same_keys_skips_unknown_names_and_caps_entries(devices):
    phone, _ = devices
    _endpoint(phone, key=PHONE_KEY)
    unknown = [{'name': f'nobody-{index}', 'key': 'sk-x', 'base_url': OPENAI, 'model': ''} for index in range(20)]
    bad = [
        {'name': name, 'key': 'bad\nkey', 'base_url': '', 'model': ''}
        for name in (
            'anthropic',
            'gemini',
            'openrouter',
            'together',
            'deepseek',
            'mistral',
            'groq',
            'grok',
            'kimi-code',
        )
    ]
    same = [{'name': 'openai', 'key': PHONE_KEY, 'base_url': OPENAI, 'model': ''}]
    with phone['sessions'].begin() as db:
        results = keys.receive(db, 'phone', same + unknown + bad, 'vom PC')
    assert results['openai'] == 'same' and set(results.values()) == {'same', 'refused'}
    logged = _log(phone)
    assert len(logged) == 9, 'the arrived key and at most eight refusals, none for unknown names'
    assert ('receive', 'OpenAI-Schlüssel vom PC: war schon gleich vorhanden', 'done') in logged
    assert not any('nobody' in summary for _, summary, _ in logged)


def test_a_lost_answer_never_sends_the_key_twice(devices, monkeypatch):
    _, desktop = devices
    from myai.app.device_sync_store import save_peer
    from myai.app.direct_note_session import persistent_identity

    certificate, _, pin = persistent_identity()

    with desktop['sessions'].begin() as db:
        save_peer(db, 'desktop', certificate, pin.hex(), {}, expected=None, role='connect', host='127.0.0.1', port=9)
    _endpoint(desktop, key=DESKTOP_KEY)
    with desktop['sessions']() as db:
        keys.queue(db, 'desktop', pin.hex(), 'openai')
    sent = []

    def lost_answer(conn, *, message, parse, **kwargs):
        if 'offers' not in message:
            raise ConnectionError('answer lost')
        sent.append([offer['name'] for offer in message['offers']])
        return parse({'version': 1, 'device': 'phone', 'offers': []})

    monkeypatch.setattr(keys, 'exchange_message', lost_answer)
    connection = {'owner': 'desktop', 'sessions': desktop['sessions'], 'peer_fingerprint': pin}
    with pytest.raises(ConnectionError):
        keys.exchange(object(), **connection, initiator=True, check_access=lambda: None)
    assert keys.status('desktop', pin.hex()) == {'openai': 'sent'}
    with pytest.raises(ConnectionError):
        keys.exchange(object(), **connection, initiator=True, check_access=lambda: None)
    assert sent == [['openai'], []]


def test_two_paired_devices_of_one_kind_get_a_short_code(devices):
    from myai.app.device_sync_store import save_peer
    from myai.app.direct_note_session import persistent_identity

    phone, _ = devices
    pins = []
    with phone['sessions'].begin() as db:
        for port in (9, 10):
            certificate, _, pin = persistent_identity()
            save_peer(
                db, 'phone', certificate, pin.hex(), {}, expected=None, role='connect', host='127.0.0.1', port=port
            )
            pins.append(pin.hex())
    first, second = pins
    with phone['sessions']() as db:
        keys._kinds[('phone', first)] = 'pc'
        keys._kinds[('phone', second)] = 'phone'
        assert keys.who(db, 'phone', first) == ('vom PC', 'an den PC')
        keys._kinds[('phone', second)] = 'pc'
        assert keys.who(db, 'phone', first) == (f'vom PC ({first[:6]})', f'an den PC ({first[:6]})')


def test_peer_role_on_a_local_endpoint_is_rejected_without_notice(devices):
    phone, _ = devices
    local = 'http://127.0.0.1:1234/v1'
    _endpoint(phone, 'custom', model='local-model', base_url=local)
    remote = 'https://models.example.test/v1'
    before = {
        'myai_model_roles': {'main': role('custom', 'local-model', local)},
        'myai_persona_models': {},
    }
    # Seeded before the local_only marker existed: the setup entry looks shared.
    after = {
        'myai_provider_setup': {'custom': {'model': 'remote', 'base_url': remote}},
        'myai_model_roles': {'main': role('custom', 'remote', remote)},
        'myai_persona_models': {'user-analyst': 'custom'},
    }
    with phone['sessions'].begin() as db:
        result, rejected, notices = model_setup.apply_synced(db, 'phone', before, after)
    assert rejected == {'model-provider-custom', 'model-role-main', 'persona-model-user-analyst'}
    assert result['myai_model_roles'] == before['myai_model_roles']
    assert result['myai_provider_setup'] == {} and result['myai_persona_models'] == {}
    assert notices == [] and _row(phone, 'custom')['base_url'] == local


def test_keyless_endpoint_at_another_address_rejects_the_role(devices):
    phone, _ = devices
    _endpoint(phone, 'custom', base_url='https://a.example.test/v1')
    after = {'myai_model_roles': {'main': role('custom', 'x', 'https://b.example.test/v1')}}
    with phone['sessions'].begin() as db:
        result, rejected, notices = model_setup.apply_synced(db, 'phone', {}, after)
    assert rejected == {'model-role-main'} and result['myai_model_roles'] == {} and notices == []


def test_localhost_localdomain_is_on_device():
    assert model_setup.on_device('https://localhost.localdomain/v1')


def test_protocol_skips_repeats_keeps_peers_apart_and_stays_bounded(devices, monkeypatch):
    phone, _ = devices
    notice = [('main', 'OpenAI', 'gpt-x {source}')]
    for pin in ('aa' * 32, 'aa' * 32, 'bb' * 32):
        keys.log_setup_notices(phone['sessions'], 'phone', pin, notice)
    with phone['sessions']() as db:
        summaries = sorted(json.loads(row.payload)['summary'] for row in db.query(PendingExternalAction))
    assert summaries == [
        'Modell-Einrichtung vom gekoppelten Gerät (aaaaaa) übernommen: OpenAI → gpt-x {source}',
        'Modell-Einrichtung vom gekoppelten Gerät (bbbbbb) übernommen: OpenAI → gpt-x {source}',
    ]
    monkeypatch.setattr(keys, '_MAX_PROTOCOL_ROWS', 3)
    for index in range(5):
        keys.log_setup_notices(phone['sessions'], 'phone', 'cc' * 32, [('main', 'OpenAI', f'model-{index}')])
    with phone['sessions']() as db:
        rows = db.query(PendingExternalAction).order_by(PendingExternalAction.created_at).all()
        assert [json.loads(row.payload)['summary'][-7:] for row in rows] == ['model-2', 'model-3', 'model-4']


def test_forgetting_a_device_drops_what_it_said_it_is():
    keys._kinds[('phone', 'dd' * 32)] = 'pc'
    keys.forget('phone', 'dd' * 32)
    assert ('phone', 'dd' * 32) not in keys._kinds


def test_every_arrived_key_is_logged_and_never_pushed_out(devices, monkeypatch):
    phone, _ = devices
    _endpoint(phone, 'openai', model='gpt-x', base_url='https://api.openai.com/v1')
    pin = 'ee' * 32
    with phone['sessions'].begin() as db:
        keys._log(db, 'phone', 'receive', 'OpenAI-Schlüssel vom PC übernommen', 'done', pin=pin, lasting=True)
        keys._log(db, 'phone', 'receive', 'OpenAI-Schlüssel vom PC übernommen', 'done', pin=pin, lasting=True)
    monkeypatch.setattr(keys, '_MAX_PROTOCOL_ROWS', 2)
    for index in range(4):
        keys.log_setup_notices(phone['sessions'], 'phone', pin, [('main', 'OpenAI', f'model-{index % 2}')])
    with phone['sessions']() as db:
        summaries = [json.loads(row.payload)['summary'] for row in db.query(PendingExternalAction)]
    assert summaries.count('OpenAI-Schlüssel vom PC übernommen') == 2


def test_openalex_key_moves_like_a_search_key_and_an_older_device_refuses_it_without_breaking(devices, monkeypatch):
    """Literatur 1: a new key name, no new field; a device that does not know it answers „refused“."""
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    literature_key = 'synthetic-openalex-key-0004'
    _search_key(desktop, SEARCH_KEY)
    with desktop['sessions'].begin() as db:
        db.add(
            ModelEndpoint(
                id=_endpoint_id('desktop', 'literature-openalex'),
                owner='desktop',
                name='OpenAlex',
                base_url='https://api.openalex.org',
                api_key=literature_key,
                is_enabled=False,
            )
        )
    _sync(devices, monkeypatch, paired=False)
    phone_pin = _pin(phone)
    real_receive = keys.receive

    def older_phone(db, owner, offers, source, **options):
        # What a device without the name does: unknown names are refused, without a protocol entry.
        if owner != 'phone':
            return real_receive(db, owner, offers, source, **options)
        known = [offer for offer in offers if offer['name'] != keys.OPENALEX]
        results = real_receive(db, owner, known, source, **options)
        results.update({offer['name']: 'refused' for offer in offers if offer['name'] == keys.OPENALEX})
        return results

    monkeypatch.setattr(keys, 'receive', older_phone)
    with desktop['sessions']() as db:
        assert {'name': 'openalex-literature', 'label': 'Schlüssel für Fachliteratur (OpenAlex)'} in keys.local_keys(
            db, 'desktop'
        )
        keys.queue(db, 'desktop', phone_pin, 'openalex-literature')
        keys.queue(db, 'desktop', phone_pin, 'brave-search')
    states = _sync(devices, monkeypatch)
    phone_result, desktop_result = (state['result'] for state in states)
    assert phone_result['keys_received'] == {'openalex-literature': 'refused', 'brave-search': 'stored'}
    assert desktop_result['keys_sent'] == {'openalex-literature': 'refused', 'brave-search': 'stored'}
    with phone['sessions']() as db:
        assert db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'literature-openalex')).first() is None
        assert db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'search-brave')).one().api_key == SEARCH_KEY
    # A device that knows the name stores it like a typed key, encrypted, and logs only its name.
    monkeypatch.setattr(keys, 'receive', real_receive)
    with desktop['sessions']() as db:
        keys.queue(db, 'desktop', phone_pin, 'openalex-literature')
    states = _sync(devices, monkeypatch)
    assert states[0]['result']['keys_received'] == {'openalex-literature': 'stored'}
    with phone['sessions']() as db:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'literature-openalex')).one()
        assert (row.api_key, row.base_url, row.is_enabled) == (literature_key, 'https://api.openalex.org', False)
    assert ('receive', 'Schlüssel für Fachliteratur (OpenAlex) vom PC übernommen', 'done') in _log(phone)
    secrets = (*SECRETS, literature_key.encode())
    monkeypatch.setattr(sys.modules[__name__], 'SECRETS', secrets)
    _no_secret_left_in_sync_state(devices, states)


SERVICE_URL = 'https://messdienst.example'


def test_the_key_of_a_data_service_moves_like_the_search_keys_and_only_its_name_is_logged(devices, monkeypatch):
    """The access to a data service an add-on brought is a key like the others, for a device that has the same service."""
    monkeypatch.setitem(
        data_services.SERVICES,
        'messdienst',
        data_services.Service('messdienst', 'Messdienst', None, base_url=SERVICE_URL),
    )
    phone, desktop = devices
    for device in devices:
        _write_prefs(device, {})
    service_key = 'synthetic-service-key-0005'
    _search_key(desktop, SEARCH_KEY)
    with desktop['sessions'].begin() as db:
        db.add(
            ModelEndpoint(
                id=_endpoint_id('desktop', 'data-messdienst'),
                owner='desktop',
                name='Messdienst',
                base_url=SERVICE_URL,
                api_key=service_key,
                is_enabled=False,
            )
        )
    _sync(devices, monkeypatch, paired=False)
    phone_pin = _pin(phone)
    with desktop['sessions']() as db:
        assert {'name': 'messdienst-datenquelle', 'label': 'Schlüssel für Messdienst'} in keys.local_keys(db, 'desktop')
        keys.queue(db, 'desktop', phone_pin, 'messdienst-datenquelle')
    states = _sync(devices, monkeypatch)
    assert states[0]['result']['keys_received'] == {'messdienst-datenquelle': 'stored'}
    with phone['sessions']() as db:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id('phone', 'data-messdienst')).one()
        assert (row.api_key, row.base_url, row.is_enabled) == (
            service_key,
            SERVICE_URL,
            False,
        )
    assert ('receive', 'Schlüssel für Messdienst vom PC übernommen', 'done') in _log(phone)
    monkeypatch.setattr(sys.modules[__name__], 'SECRETS', (*SECRETS, service_key.encode()))
    _no_secret_left_in_sync_state(devices, states)
