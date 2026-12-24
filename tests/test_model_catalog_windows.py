import asyncio
import json
from contextlib import nullcontext

import httpx
import pytest

from test_assistant_credentials import database, request, save
from myai import assistant, context_usage
from myai.model_catalog import catalog_windows, documented_window, openrouter_choices, together_choices
from myai.api import prefs_routes

URL = 'https://openrouter.ai/api/v1'


@pytest.fixture(autouse=True)
def isolated_prefs(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


ACCOUNT = {'data': {'is_free_tier': True, 'limit_remaining': None, 'label': 'synthetic'}}


def discover(monkeypatch, owner, provider, models, key='synthetic-key', account=ACCOUNT, fail=None):
    payload = json.dumps({'data': models}).encode()
    urls = []

    class Response:
        def __init__(self, url):
            urls.append(url)
            self.status_code = fail.get(url, 200) if isinstance(fail, dict) else 200
            self.body = json.dumps(account).encode() if url.endswith('/key') else payload

        async def __aenter__(self):
            if fail == 'offline':
                raise httpx.ConnectError('synthetic offline')
            return self

        async def __aexit__(self, *args):
            pass

        async def aiter_bytes(self):
            yield self.body

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def stream(self, method, url, **kwargs):
            return Response(url)

    monkeypatch.setattr('httpx.AsyncClient', Client)
    monkeypatch.setattr('myai.app.network.network_access', lambda url: nullcontext())
    result = asyncio.run(
        assistant.list_provider_models(
            request(owner, {'provider': provider, 'approved': True, **({'api_key': key} if key is not None else {})})
        )
    )
    return result, urls


def window(owner, provider, model=None):
    record = assistant.read_provider(owner, provider)
    if model is not None:
        record['model'] = model
    record['provider'] = provider
    return context_usage.window_info(assistant._with_context_window(owner, record))


def test_catalog_parsing_is_strict_and_ambiguous_duplicates_are_discarded():
    rows = [
        {'id': 'ok', 'context_length': 32000},
        {'id': 'dup', 'context_length': 50000},
        {'id': 'dup', 'context_length': 60000},
        {'id': 'bool', 'context_length': True},
        {'id': 'float', 'context_length': 4096.0},
        {'id': 'str', 'context_length': '4096'},
        {'id': 'low', 'context_length': 1023},
        {'id': 'high', 'context_length': 2000001},
        {'id': 'other', 'context_length': 4000},
    ]
    ids = [x['id'] for x in rows if x['id'] != 'other']
    assert catalog_windows('openrouter', URL, rows, ids) == {'ok': 32000}
    assert catalog_windows('together', URL, rows, ids) == {}
    assert catalog_windows('openrouter', 'https://evil.example/v1', rows, ids) == {}


FLASH = 'deepseek-ai/DeepSeek-V4.1-Flash'
FLASH_IDS = tuple(
    FLASH + suffix for suffix in ('', '-1017', '-1017-fast', '-1017-spot', '-1214', '-1214-fast', '-1214-spot')
)
TOGETHER_URL = 'https://api.together.xyz/v1'


def test_together_list_precedes_documented_fallback_only_for_its_own_endpoint(monkeypatch):
    save('alice', 'together', FLASH, 'synthetic-key')
    rows = [{'id': FLASH, 'type': 'chat', 'context_length': 64000}]
    assert catalog_windows('together', 'https://other.example/v1', rows, [FLASH]) == {}
    assert catalog_windows('together', TOGETHER_URL, rows + rows, [FLASH]) == {}
    discover(monkeypatch, 'alice', 'together', rows)
    assert window('alice', 'together') == (64000, 'provider_cache')
    discover(monkeypatch, 'alice', 'together', [{'id': FLASH}])
    assert window('alice', 'together') == (1000000, 'model_table')


def test_documented_windows_are_exact_per_model_and_endpoint():
    for model in FLASH_IDS:
        assert documented_window(TOGETHER_URL, model) == 1000000
        assert documented_window('https://api.together.ai/v1', model) == 1000000
    for model in (
        FLASH + '-1215',
        FLASH.lower(),
        FLASH + ' ',
        'deepseek-ai/DeepSeek-V3.1',
        'deepseek-chat',
        'deepseek-ai/DeepSeek-V4.1',
        '',
        None,
        42,
        ['x'],
    ):
        assert documented_window(TOGETHER_URL, model) is None
    for url in (
        'https://api.deepseek.com/v1',
        'https://api.together.xyz.attacker.test/v1',
        'http://api.together.xyz/v1',
        TOGETHER_URL + '/',
        'https://api.together.xyz:444/v1',
        'http://127.0.0.1:11434/v1',
        'https://openrouter.ai/api/v1',
        None,
    ):
        assert documented_window(url, FLASH) is None
    assert documented_window('https://api.deepseek.com/v1', 'deepseek-flash') == 1000000
    assert documented_window(TOGETHER_URL, 'deepseek-flash') is None


def test_together_chat_window_uses_the_documented_model_value_without_a_catalog(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    for model in FLASH_IDS:
        save('alice', 'together', model, 'synthetic-key')
        assert window('alice', 'together') == (1000000, 'model_table')
        assert (
            context_usage.snapshot([], {**assistant.read_provider('alice', 'together'), 'provider': 'together'})[
                'context_length'
            ]
            == 1000000
        )
    # Another model, another host and invalid or missing list data never borrow it.
    save('alice', 'together', 'vendor/other', 'synthetic-key')
    assert window('alice', 'together') == (None, 'unknown')
    record = {'provider': 'custom', 'base_url': 'https://api.deepseek.com/v1', 'model': FLASH}
    assert context_usage.window_info(record) == (None, 'unknown')
    save('alice', 'together', FLASH, 'synthetic-key')
    for bad in (True, 'x', None, -1, 4096.0, 10**12):
        discover(monkeypatch, 'alice', 'together', [{'id': FLASH, 'context_length': bad}])
        assert window('alice', 'together') == (1000000, 'model_table')
    discover(monkeypatch, 'alice', 'together', 'not-a-list')
    assert window('alice', 'together') == (1000000, 'model_table')


def test_together_manual_window_precedes_the_documented_value(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    save('alice', 'together', FLASH, 'synthetic-key')
    body = {'provider': 'together', 'tokens': 16000}
    asyncio.run(assistant.set_context_window(request('alice', body)))
    assert window('alice', 'together') == (16000, 'user_setting')
    body['tokens'] = 0
    asyncio.run(assistant.set_context_window(request('alice', body)))
    assert window('alice', 'together') == (1000000, 'model_table')


def test_catalog_is_scoped_and_manual_precedes_it(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    monkeypatch.setattr('myai.engine.model_context._context_cache', {(URL, 'fictional'): (99999, True)})
    save('alice', 'openrouter', 'fictional', 'synthetic-key')
    save('bob', 'openrouter', 'fictional', 'synthetic-key')
    discover(monkeypatch, 'alice', 'openrouter', [{'id': 'fictional', 'context_length': 32000}])
    assert window('alice', 'openrouter') == (32000, 'provider_cache')
    assert window('bob', 'openrouter') == (None, 'unknown')
    assert window('alice', 'openrouter', 'absent') == (None, 'unknown')
    save('alice', 'together', 'fictional', 'synthetic-key')
    discover(monkeypatch, 'alice', 'together', [{'id': 'fictional', 'context_length': 64000}])
    assert window('alice', 'together') == (64000, 'provider_cache')
    body = {'provider': 'openrouter', 'tokens': 16000}
    asyncio.run(assistant.set_context_window(request('alice', body)))
    assert window('alice', 'openrouter') == (16000, 'user_setting')
    body['tokens'] = 0
    asyncio.run(assistant.set_context_window(request('alice', body)))
    assert window('alice', 'openrouter') == (32000, 'provider_cache')
    # A checked key change drops the catalog of the earlier key.
    assistant._save(
        'alice', {'provider': 'openrouter', 'model': 'fictional', 'api_key': 'new-synthetic-key'}, checked_key=True
    )
    assert window('alice', 'openrouter') == (None, 'unknown')


def test_refresh_removes_missing_and_malformed_catalog_windows(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    save('alice', 'openrouter', 'fictional', 'synthetic-key')
    discover(monkeypatch, 'alice', 'openrouter', [{'id': 'fictional', 'context_length': 32000}])
    assert window('alice', 'openrouter') == (32000, 'provider_cache')
    discover(monkeypatch, 'alice', 'openrouter', [{'id': 'fictional', 'context_length': False}])
    assert window('alice', 'openrouter') == (None, 'unknown')
    discover(monkeypatch, 'alice', 'openrouter', [{'id': 'other', 'context_length': 32000}])
    assert window('alice', 'openrouter') == (None, 'unknown')


def test_scoped_context_override_keeps_catalog_and_cannot_reach_ollama():
    record = {'provider': 'openrouter', 'base_url': URL, 'model': 'fictional', 'catalog_window': 32000}
    token = context_usage.window_override.set(record)
    try:
        assert context_usage.window_info({'base_url': URL, 'model': 'fictional'}) == (32000, 'provider_cache')
        assert context_usage.window_info(
            {'provider': 'local', 'base_url': 'http://127.0.0.1:11434/api', 'model': 'fictional'}
        ) == (None, 'unknown')
    finally:
        context_usage.window_override.reset(token)


def test_two_owner_refreshes_and_changed_endpoint_are_isolated(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    for owner in ('alice', 'bob'):
        save(owner, 'openrouter', 'fictional', 'synthetic-key')
    discover(monkeypatch, 'alice', 'openrouter', [{'id': 'fictional', 'context_length': 32000}])
    discover(monkeypatch, 'bob', 'openrouter', [{'id': 'fictional', 'context_length': 64000}])
    assert window('alice', 'openrouter') == (32000, 'provider_cache')
    assert window('bob', 'openrouter') == (64000, 'provider_cache')
    record = assistant.read_provider('alice', 'openrouter')
    record.update(provider='openrouter', base_url='https://other.example/v1')
    assert context_usage.window_info(assistant._with_context_window('alice', record)) == (None, 'unknown')
    discover(monkeypatch, 'alice', 'openrouter', [])
    assert window('alice', 'openrouter') == (None, 'unknown')
    assert window('bob', 'openrouter') == (64000, 'provider_cache')


def test_legacy_global_cache_is_not_used_with_scoped_owner_record(monkeypatch):
    monkeypatch.setattr('myai.engine.model_context._lookup_known', lambda _: None)
    monkeypatch.setattr('myai.engine.model_context._context_cache', {(URL, 'fictional'): (99999, True)})
    scoped = {'provider': 'openrouter', 'base_url': URL, 'model': 'fictional'}
    token = context_usage.window_override.set(scoped)
    try:
        assert context_usage.window_info({'base_url': URL, 'model': 'fictional'}) == (None, 'unknown')
    finally:
        context_usage.window_override.reset(token)


def model(model_id, prompt, *, tools=True, created=1, context=32000, outputs=('text',), name=None):
    return {
        'id': model_id,
        'name': name or model_id,
        'created': created,
        'context_length': context,
        'pricing': {'prompt': prompt, 'completion': prompt},
        'supported_parameters': ['tools'] if tools else ['temperature'],
        'architecture': {'output_modalities': list(outputs)},
    }


def test_openrouter_choices_come_only_from_the_list_data():
    rows = [
        model('vendor/free-old:free', '0', created=1),
        model('vendor/free-new:free', '0', created=5),
        model('vendor/free-no-tools:free', '0', created=9, tools=False),
        model('vendor/zero-price', '0', created=2),
        model('google/gemini-9-flash', '0.0000003', created=3, name='Google: Gemini 9 Flash'),
        model('google/gemini-9-flash-lite', '0.0000001', created=8),
        model('openai/gpt-9', '0.00001', created=7),
        model('vendor/embedder', '0.0000001', outputs=('embeddings',)),
        model('openrouter/auto', '-1'),
        model('not-accepted:free', '0'),
    ]
    ids = [row['id'] for row in rows if row['id'] != 'not-accepted:free']
    choices = openrouter_choices(rows, ids)
    assert choices['free'] == [
        'vendor/free-old:free',
        'vendor/free-new:free',
        'vendor/free-no-tools:free',
        'vendor/zero-price',
    ]
    assert choices['paid'] == ['google/gemini-9-flash', 'google/gemini-9-flash-lite', 'openai/gpt-9']
    assert choices['recommended'] == {'free': 'vendor/free-new:free', 'paid': 'google/gemini-9-flash'}
    assert choices['names']['google/gemini-9-flash'] == 'Google: Gemini 9 Flash'
    cheap_only = openrouter_choices(
        [model('vendor/cheap', '0.0000005'), model('vendor/dear', '0.00002')], ['vendor/cheap', 'vendor/dear']
    )
    assert cheap_only['recommended'] == {'free': None, 'paid': 'vendor/cheap'}
    assert openrouter_choices('broken', [])['recommended'] == {'free': None, 'paid': None}


def test_openrouter_setup_checks_the_key_and_reports_the_account(monkeypatch):
    result, urls = discover(monkeypatch, 'alice', 'openrouter', [model('vendor/a:free', '0')])
    assert urls == [URL + '/key', URL + '/models']
    assert result['account'] == {'free_tier': True, 'limit_remaining': None}
    assert result['choices']['recommended']['free'] == 'vendor/a:free'
    other, urls = discover(monkeypatch, 'alice', 'together', [{'id': 'x'}])
    assert len(urls) == 1 and 'account' not in other
    priced, _ = discover(monkeypatch, 'alice', 'together', [together_model('vendor/p', price=(0.2, 0.6))])
    assert priced['choices']['prices'] == {'vendor/p': [0.2, 0.6]}
    from myai import usage_costs

    # The list prices reach the cost estimate (per token), as OpenRouter's do.
    assert usage_costs.estimate('alice', 'together', 'vendor/p', 1_000_000, 1_000_000) == pytest.approx(0.8)
    assert other['choices'] == {'all': ['x'], 'names': {}, 'prices': {}, 'suggested': None}
    mistral, _ = discover(monkeypatch, 'alice', 'mistral', [{'id': 'x'}])
    assert 'choices' not in mistral


def together_model(model_id, kind='chat', name=None, price=(0.1, 0.2), cached=None):
    row = {'id': model_id, 'type': kind, 'display_name': name or model_id.split('/')[-1]}
    if price is not None:
        row['pricing'] = {'hourly': 0, 'input': price[0], 'output': price[1], 'base': 0, 'finetune': 0}
        if cached is not None:
            row['pricing']['cached_input'] = cached
    return row


def test_together_choices_suggest_a_checked_model_with_list_prices():
    rows = [
        together_model('Qwen/Qwen3.8-Flash', name='Qwen3.8 Flash', price=(0.15, 0.47)),
        together_model('deepseek-ai/DeepSeek-V4.1-Flash', price=(0.3, 1.2), cached='0.006'),
        together_model('deepseek-ai/DeepSeek-V4.1-Flash-1017', price=(0.3, 1.2), cached=0.006),
        together_model('vendor/base', kind='language', price=(0, 0)),
        together_model('vendor/no-price', price=None),
        together_model('vendor/bad-price', price=('0.1', True)),
        together_model('vendor/painter', kind='image'),
        together_model('vendor/embedder', kind='embedding'),
        together_model('vendor/twice'),
        together_model('vendor/twice'),
        together_model('not/accepted'),
    ]
    ids = [row['id'] for row in rows if row['id'] != 'not/accepted']
    ids = list(dict.fromkeys(ids))
    choices = together_choices(rows, ids)
    assert choices['suggested'] == 'deepseek-ai/DeepSeek-V4.1-Flash-1017'
    # Only chat models are offered; image and search helpers and ambiguous rows are not.
    assert choices['all'] == [
        'Qwen/Qwen3.8-Flash',
        'deepseek-ai/DeepSeek-V4.1-Flash',
        'deepseek-ai/DeepSeek-V4.1-Flash-1017',
        'vendor/base',
        'vendor/no-price',
        'vendor/bad-price',
    ]
    assert choices['names']['Qwen/Qwen3.8-Flash'] == 'Qwen3.8 Flash'
    # Prices only from Together's own list: never invented, never 0/0, never a string or a bool.
    assert choices['prices'] == {
        'Qwen/Qwen3.8-Flash': [0.15, 0.47],
        'deepseek-ai/DeepSeek-V4.1-Flash': [0.3, 1.2],
        'deepseek-ai/DeepSeek-V4.1-Flash-1017': [0.3, 1.2, 0.006],
    }
    # Without the checked models there is no suggestion; the list stays.
    other = together_choices([together_model('vendor/other')], ['vendor/other'])
    assert other['suggested'] is None and other['all'] == ['vendor/other']
    fallback = together_choices(
        [together_model('deepseek-ai/DeepSeek-V4.1-Flash')], ['deepseek-ai/DeepSeek-V4.1-Flash']
    )
    assert fallback['suggested'] == 'deepseek-ai/DeepSeek-V4.1-Flash'
    assert together_choices('broken', [])['suggested'] is None


@pytest.mark.parametrize(
    ('fail', 'words'),
    [
        ({URL + '/key': 401}, 'kennt diesen Schlüssel nicht'),
        ({URL + '/key': 402}, 'kein Guthaben'),
        ({URL + '/models': 429}, 'Warte eine Minute'),
        ('offline', 'Keine Verbindung zu OpenRouter'),
    ],
)
def test_openrouter_setup_errors_say_what_to_do(monkeypatch, fail, words):
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'alice', 'openrouter', [], fail=fail)
    assert words in caught.value.detail


TOGETHER = 'https://api.together.xyz/v1/models'


def test_a_wrong_new_key_never_replaces_the_working_one(monkeypatch):
    discover(monkeypatch, 'alice', 'together', [{'id': 'm'}], key='old-good-key')
    assert assistant.read_provider('alice', 'together')['key'] == 'old-good-key'
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'alice', 'together', [], key='new-typo-key', fail={TOGETHER: 401})
    assert 'kennt diesen Schlüssel nicht' in caught.value.detail
    assert 'Dein bisheriger Schlüssel bleibt gespeichert.' in caught.value.detail
    assert caught.value.headers == {assistant.KEY_REJECTED_HEADER: '1'}
    assert assistant.read_provider('alice', 'together')['key'] == 'old-good-key'
    # Not reachable: nothing is saved either, and the message says so.
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'alice', 'together', [], key='new-unchecked-key', fail='offline')
    assert 'Keine Verbindung zu Together AI' in caught.value.detail and 'bleibt gespeichert' in caught.value.detail
    assert not caught.value.headers
    assert assistant.read_provider('alice', 'together')['key'] == 'old-good-key'
    # A new key that the provider accepts replaces the old one.
    discover(monkeypatch, 'alice', 'together', [{'id': 'm'}], key='new-good-key')
    assert assistant.read_provider('alice', 'together')['key'] == 'new-good-key'


def test_a_first_key_is_saved_only_after_the_check(monkeypatch):
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'bob', 'together', [], key='typo-key', fail={TOGETHER: 403})
    assert 'Der Schlüssel wurde nicht gespeichert.' in caught.value.detail
    assert assistant.read_provider('bob', 'together') is None
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'bob', 'together', [], key='any-key', fail='offline')
    assert 'Der Schlüssel wurde nicht gespeichert.' in caught.value.detail
    assert assistant.read_provider('bob', 'together') is None


def test_a_saved_key_that_is_refused_later_is_reported_but_kept(monkeypatch):
    discover(monkeypatch, 'carol', 'together', [{'id': 'm'}], key='expired-later')
    with pytest.raises(assistant.HTTPException) as caught:
        discover(monkeypatch, 'carol', 'together', [], key=None, fail={TOGETHER: 401})
    assert caught.value.headers == {assistant.KEY_REJECTED_HEADER: '1'}
    assert 'bleibt gespeichert' not in caught.value.detail and 'nicht gespeichert' not in caught.value.detail
    assert assistant.read_provider('carol', 'together')['key'] == 'expired-later'


def test_chat_errors_name_key_credit_and_network():
    assert 'Schlüssel nicht an' in assistant._safe_model_error({'status': 401})
    assert 'kein Guthaben' in assistant._safe_model_error({'status': 402})
    assert 'nicht erreichbar' in assistant._safe_model_error({'status': 503})


def test_openrouter_account_ignores_numbers_that_cannot_be_sent_back():
    from myai.assistant import _openrouter_account

    assert _openrouter_account({'data': {'is_free_tier': True, 'limit_remaining': float('nan')}}) == {
        'free_tier': True,
        'limit_remaining': None,
    }
    assert _openrouter_account({'data': {'limit_remaining': float('inf')}})['limit_remaining'] is None
    assert _openrouter_account({'data': {'limit_remaining': 4.5}})['limit_remaining'] == 4.5


def test_an_empty_key_is_no_key_and_never_clears_the_saved_one(monkeypatch):
    discover(monkeypatch, 'dora', 'together', [{'id': 'm'}], key='saved-key')
    discover(monkeypatch, 'dora', 'together', [{'id': 'm'}], key='  ')
    assert assistant.read_provider('dora', 'together')['key'] == 'saved-key'
    asyncio.run(assistant.save_provider(request('dora', {'provider': 'together', 'api_key': ''})))
    assert assistant.read_provider('dora', 'together')['key'] == 'saved-key'


def test_saving_without_a_check_never_replaces_a_saved_key():
    save('erik', 'together', 'm', 'first-key')  # a first key without a model list is saved as before
    with pytest.raises(assistant.HTTPException) as caught:
        save('erik', 'together', 'm', 'unchecked-key')
    assert caught.value.status_code == 409 and 'Neuen Schlüssel prüfen' in caught.value.detail
    assert assistant.read_provider('erik', 'together')['key'] == 'first-key'
    save('erik', 'together', 'other-model', 'first-key')  # the same key, another model: fine
    assert assistant.read_provider('erik', 'together')['model'] == 'other-model'


def test_the_checked_key_is_saved_with_exactly_the_checked_address(monkeypatch):
    first = 'https://first.example.test/v1'
    asyncio.run(
        assistant.save_provider(
            request('fay', {'provider': 'custom', 'base_url': first, 'api_key': 'old', 'model': 'm'})
        )
    )
    moved = []

    def move_meanwhile(*args):
        # Another request moves the endpoint while the new key is being checked at the first address.
        if not moved:
            moved.append(True)
            db = assistant.SessionLocal()
            row = db.get(assistant.ModelEndpoint, assistant._endpoint_id('fay', 'custom'))
            row.base_url = 'https://other.example.test/v1'
            db.commit()
            db.close()
        return nullcontext()

    monkeypatch.setattr('myai.app.network.network_access', move_meanwhile)
    payload = json.dumps({'data': [{'id': 'm'}]}).encode()

    class Response:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def aiter_bytes(self):
            yield payload

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def stream(self, method, url, **kwargs):
            assert url.startswith(first)
            return Response()

    monkeypatch.setattr('httpx.AsyncClient', Client)
    asyncio.run(
        assistant.list_provider_models(request('fay', {'provider': 'custom', 'api_key': 'new', 'approved': True}))
    )
    record = assistant.read_provider('fay', 'custom')
    assert moved and record['base_url'] == first and record['key'] == 'new'
