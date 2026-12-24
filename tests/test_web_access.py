import asyncio
from contextlib import contextmanager
from ipaddress import ip_address
import json
import socket
import ssl
import threading
import time
from types import SimpleNamespace
import sys
from pathlib import Path

import httpx
import pytest

import test_assistant_credentials  # synthetic settings before the application is imported
import myai.assistant  # noqa: F401 - search_settings needs it loaded first
from myai import web_access, web_pages
from myai.services.search import content
from myai.assistant_context import approved_model, web_request


@pytest.fixture(autouse=True)
def brave_only_by_default(monkeypatch):
    """Without a database: no OpenRouter, Tavily or SearXNG unless a test sets one up."""
    from myai import search_settings

    for name in ('read_openrouter_key', 'read_tavily_key', 'read_searxng'):
        monkeypatch.setattr(search_settings, name, lambda owner: None)
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'brave')


@pytest.fixture
def authority():
    token = approved_model.set(('https://synthetic.invalid', 'synthetic'))
    request = {
        'enabled': True,
        'active': True,
        'owner': 'alice',
        'message': 'Piper aktuelle Version https://public.example/',
    }
    web_token = web_request.set(request)
    yield request
    web_request.reset(web_token)
    approved_model.reset(token)


def test_secrets_and_made_up_addresses_never_leave(authority, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail('unauthorised outbound request')

    monkeypatch.setattr(web_access, '_download', fail)
    monkeypatch.setattr(web_access, '_search_route', lambda owner: ('brave', 'synthetic-key'))
    result = asyncio.run(web_access.execute_search('{"query":"Konto DE89 3704 0044 0532 0130 00"}', {}))
    assert result['exit_code'] == 1 and result['rejected'] is True and 'IBAN' in result['error']
    result = asyncio.run(web_access.execute_fetch('{"url":"https://public.example/?private=secret"}', {}))
    assert result['exit_code'] == 1 and result['rejected'] is True
    authority['active'] = False
    result = asyncio.run(web_access.execute_fetch('{"url":"https://public.example/"}', {}))
    assert result['exit_code'] == 1


def test_brave_credentials_scoped_to_search_and_result_urls(authority, monkeypatch):
    from myai import search_settings

    calls = []
    monkeypatch.setattr(
        search_settings, 'read_search_key', lambda owner: 'synthetic-search-key' if owner == 'alice' else None
    )

    def download(url, search_key=None):
        calls.append((url, search_key))
        if search_key:
            return {
                'text': json.dumps(
                    {
                        'web': {
                            'results': [
                                {
                                    'title': 'Piper',
                                    'url': 'https://voice.example/docs',
                                    'description': 'Local synthesis',
                                }
                            ]
                        }
                    }
                )
            }
        return {'text': 'Piper documentation', 'type': 'text/plain', 'partial': False, 'url': url}

    monkeypatch.setattr(web_access, '_download', download)
    result = asyncio.run(web_access.execute_search('{"query":"Piper aktuelle Version","time_filter":"week"}', {}))
    assert result['exit_code'] == 0 and result['sources'][0]['url'] == 'https://voice.example/docs'
    assert calls[0][1] == 'synthetic-search-key' and 'freshness=pw' in calls[0][0]
    source_id = next(
        line.removeprefix('source_id: ') for line in result['output'].splitlines() if line.startswith('source_id: ')
    )
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: None)
    result = asyncio.run(web_access.execute_fetch('{"url":"https://voice.example/docs"}', {}))
    assert result['exit_code'] == 0 and calls[-1][1] is None
    assert 'synthetic-search-key' not in result['output']
    result = asyncio.run(web_access.execute_fetch(json.dumps({'source_id': source_id}), {}))
    # Read once in this answer, not twice.
    assert result['exit_code'] == 0 and calls[-1] == ('https://voice.example/docs', None)
    assert len(calls) == 2
    new_turn = web_request.set({'active': True, 'enabled': True, 'owner': 'alice', 'message': 'Piper'})
    try:
        result = asyncio.run(web_access.execute_fetch(json.dumps({'source_id': source_id}), {}))
        assert result['exit_code'] == 1
        assert len(calls) == 2
    finally:
        web_request.reset(new_turn)


def test_missing_search_key_never_falls_back_to_another_provider(authority, monkeypatch):
    from myai import search_settings

    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: None)
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: None)
    monkeypatch.setattr(web_access, '_download', lambda *a, **k: pytest.fail('network before key setup'))
    result = asyncio.run(web_access.execute_search('{"query":"Piper"}', {}))
    assert result == {
        'exit_code': 1,
        'error': search_settings.SEARCH_KEY_REQUIRED,
        'code': search_settings.BRAVE_KEY_REQUIRED,
    }


def test_repeat_searches_reuse_the_same_sources_only_in_this_turn(authority, monkeypatch):
    from myai import search_settings

    calls = []
    authority['language'] = 'en'
    key = 'first-test-key'
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: key)

    def download(url, search_key):
        assert 'search_lang=en' in url
        calls.append(search_key)
        return {'text': json.dumps({'web': {'results': [{'title': 'Piper', 'url': 'https://voice.example/'}]}})}

    monkeypatch.setattr(web_access, '_download', download)
    query = '{"query":"Piper","time_filter":"week"}'
    assert web_access.cached_search_key(query) is None
    first = asyncio.run(web_access.execute_search(query, {}, include_cache_key=True))
    assert first['exit_code'] == 0
    original_key = first.pop('_myai_search_key')
    assert web_access.cached_search_key(query) == original_key
    assert asyncio.run(web_access.execute_search(query, {})) == first
    assert calls == ['first-test-key']
    assert asyncio.run(web_access.execute_search('{"query":"Piper"}', {})) == first
    key = 'rotated-test-key'
    assert web_access.cached_search_key(query) is None
    assert asyncio.run(web_access.execute_search(query, {})) == first
    assert web_access.cached_search_key(query) != original_key
    assert calls == ['first-test-key', 'first-test-key', 'rotated-test-key']
    other_turn = web_request.set({**authority, 'search_cache': {}})
    try:
        assert asyncio.run(web_access.execute_search(query, {})) == first
    finally:
        web_request.reset(other_turn)
    assert len(calls) == 4
    authority['active'] = False
    with pytest.raises(PermissionError):
        web_access.cached_search_key(query)


def test_search_can_retry_after_transient_network_failure(authority, monkeypatch):
    from myai import search_settings

    attempts = []
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: 'synthetic-key')

    def download(url, search_key):
        attempts.append(url)
        if len(attempts) == 1:
            raise httpx.ReadTimeout('synthetic timeout')
        return {'text': json.dumps({'web': {'results': [{'title': 'Piper', 'url': 'https://voice.example/'}]}})}

    monkeypatch.setattr(web_access, '_download', download)
    query = '{"query":"Piper"}'
    assert asyncio.run(web_access.execute_search(query, {}))['exit_code'] == 1
    assert web_access.cached_search_key(query) is None
    assert asyncio.run(web_access.execute_search(query, {}))['exit_code'] == 0
    assert web_access.cached_search_key(query) is not None and len(attempts) == 2


@pytest.mark.parametrize(
    'url',
    [
        'https://127.0.0.1/',
        'http://example.com/',
        'https://metadata.google.internal/',
        'https://user:secret@example.com/',
        'https://[::1]/',
        'https://example.com:8080/',
    ],
)
def test_nonpublic_or_credentialled_web_urls_rejected(url):
    with pytest.raises((ValueError, PermissionError)):
        web_access._url(url)


def test_public_network_scope_rejects_private_dns(monkeypatch):
    from myai.app import network

    monkeypatch.setattr(network.socket, 'getaddrinfo', lambda *a, **k: [(2, 1, 6, '', ('10.0.0.2', 443))])
    with pytest.raises(PermissionError):
        with network.network_access('https://public.example', public_only=True):
            pytest.fail('private DNS accepted')
    assert network._access.get() is None


def test_pinned_transport_uses_verified_httpx_trust_store(monkeypatch):
    from myai.services.search import content

    contexts = []
    create_context = httpx.create_ssl_context

    def capture_context(*, trust_env):
        assert trust_env is False
        return create_context(trust_env=trust_env)

    def capture_pool(*, ssl_context, **kwargs):
        contexts.append(ssl_context)

    monkeypatch.setattr(content.httpx, 'create_ssl_context', capture_context)
    monkeypatch.setattr(content.httpcore, 'ConnectionPool', capture_pool)
    content._PinnedTransport(ip_address('93.184.216.34'))

    (context,) = contexts
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


def test_download_is_streamed_capped_and_rejects_private_redirect(authority, monkeypatch):
    entered = []

    @contextmanager
    def scope(url, **kwargs):
        entered.append(url)
        yield SimpleNamespace(addresses={'93.184.216.34'})

    monkeypatch.setattr(web_access, 'network_access', scope)
    consumed = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            for i in range(1000):
                consumed.append(i)
                yield b'a' * 4096

        def close(self):
            consumed.append('closed')

    monkeypatch.setattr(
        web_access,
        '_PinnedTransport',
        lambda ip: httpx.MockTransport(
            lambda request: httpx.Response(200, headers={'content-type': 'text/plain'}, stream=Stream())
        ),
    )
    result = web_access._download('https://public.example/')
    assert len(result['text']) == web_pages.MAX_BYTES and result['partial']
    assert consumed[-1] == 'closed' and len(consumed) < 300
    monkeypatch.setattr(
        web_access,
        '_PinnedTransport',
        lambda ip: httpx.MockTransport(
            lambda request: httpx.Response(302, headers={'location': 'https://127.0.0.1/private'})
        ),
    )
    with pytest.raises(ValueError):
        web_access._download('https://public.example/')
    assert not any('127.0.0.1' in url for url in entered)


def test_page_request_names_itself_with_a_web_address_and_nothing_personal(authority, monkeypatch):
    # Funktionsprüfung 3.12.: Wikipedia answered 403 to a bare name; Wikimedia wants a descriptive agent with an address.
    @contextmanager
    def scope(url, **kwargs):
        yield SimpleNamespace(addresses={'93.184.216.34'})

    monkeypatch.setattr(web_access, 'network_access', scope)
    seen = []

    def answer(request):
        seen.append(request.headers['user-agent'])
        return httpx.Response(200, headers={'content-type': 'text/plain'}, stream=httpx.ByteStream(b'Hallo'))

    monkeypatch.setattr(web_access, '_PinnedTransport', lambda ip: httpx.MockTransport(answer))
    web_access._download('https://de.wikipedia.org/wiki/Berlin')
    (agent,) = seen
    assert agent == web_access.USER_AGENT and agent.startswith('MyAI/') and '+https://' in agent
    assert agent.isascii() and '@' not in agent


@pytest.mark.parametrize(
    'status, headers, retryable',
    [
        (None, {}, True),
        (503, {}, True),
        (503, {'Retry-After': '60'}, False),
        (404, {}, False),
        (429, {}, False),
    ],
)
def test_page_fetch_classifies_transient_failures(authority, monkeypatch, status, headers, retryable):
    def download(url):
        if status is None:
            raise httpx.ReadTimeout('test timeout')
        response = httpx.Response(status, headers=headers, request=httpx.Request('GET', url))
        response.raise_for_status()

    monkeypatch.setattr(web_access, '_download', download)
    result = asyncio.run(web_access.execute_fetch('{"url":"https://public.example/"}', {}))
    assert result['exit_code'] == 1
    assert result.get('retryable', False) is retryable


def test_revoked_turn_stops_reading_and_closes_stream(authority, monkeypatch):
    @contextmanager
    def scope(url, **kwargs):
        yield SimpleNamespace(addresses={'93.184.216.34'})

    monkeypatch.setattr(web_access, 'network_access', scope)
    consumed = []

    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'first'
            authority['active'] = False
            yield b'received after cancellation'
            consumed.append('read further')

        def close(self):
            consumed.append('closed')

    monkeypatch.setattr(
        web_access,
        '_PinnedTransport',
        lambda ip: httpx.MockTransport(
            lambda request: httpx.Response(200, headers={'content-type': 'text/plain'}, stream=Stream())
        ),
    )
    with pytest.raises(PermissionError):
        web_access._download('https://public.example/')
    assert consumed == ['closed']


def test_search_key_never_follows_redirect(authority, monkeypatch):
    @contextmanager
    def scope(*a, **k):
        yield SimpleNamespace(addresses={'93.184.216.34'})

    monkeypatch.setattr(web_access, 'network_access', scope)
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(302, headers={'location': 'https://other.example/'})

    monkeypatch.setattr(web_access, '_PinnedTransport', lambda ip: httpx.MockTransport(respond))
    with pytest.raises(PermissionError):
        web_access._download('https://api.search.brave.com/res/v1/web/search?q=Piper', 'synthetic-key')
    assert len(seen) == 1 and seen[0].headers['X-Subscription-Token'] == 'synthetic-key'


def test_shared_search_posts_only_search_fields_and_never_follows_redirect(authority, monkeypatch):
    from myai import search_settings

    service = ('https://search.example.test/v1/search', 's' * 43)
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: None)
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'shared' if owner == 'alice' else None)
    monkeypatch.setattr(search_settings, 'read_shared_search', lambda owner: service if owner == 'alice' else None)
    monkeypatch.setattr(web_access, '_download', lambda *args: pytest.fail('Brave must not be called'))
    calls = []
    redirect = False

    @contextmanager
    def scope(url, *, public_only=False):
        assert public_only and url == service[0]
        yield SimpleNamespace(addresses={'93.184.216.34'})

    def respond(request):
        calls.append(request)
        if redirect:
            return httpx.Response(307, headers={'location': 'https://other.example/v1/search'})
        payload = json.dumps(
            {
                'results': [
                    {'title': 'Unsafe', 'url': 'https://127.0.0.1/sensitive'},
                    {'title': '<b>Piper</b>', 'url': 'https://public.example/', 'snippet': 'Fiktive Quelle'},
                ]
            }
        ).encode()
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=httpx.ByteStream(payload))

    monkeypatch.setattr(web_access, 'network_access', scope)
    monkeypatch.setattr(web_access, '_PinnedTransport', lambda _: httpx.MockTransport(respond))
    query = '{"query":"Piper aktuelle Version","time_filter":"week"}'
    result = asyncio.run(web_access.execute_search(query, {}))
    assert result['provider'] == 'myai-shared' and result['sources'] == [
        {'title': 'Piper', 'url': 'https://public.example/', 'snippet': 'Fiktive Quelle'}
    ]
    assert asyncio.run(web_access.execute_search(query, {})) == result  # Within this turn only.
    (request,) = calls
    assert request.method == 'POST' and str(request.url) == service[0]
    assert request.headers['Authorization'] == f'Bearer {service[1]}'
    assert 'x-subscription-token' not in request.headers
    assert json.loads(request.content) == {'query': 'Piper aktuelle Version', 'language': 'de', 'freshness': 'week'}
    redirect = True
    failure = asyncio.run(web_access.execute_search('{"query":"Piper"}', {}))
    assert 'umgeleitet' in failure['error']
    assert len(calls) == 2 and all(str(request.url) == service[0] for request in calls)


def test_personal_brave_key_stays_preferred_and_does_not_fall_back_after_an_error(authority, monkeypatch):
    from myai import search_settings

    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: 'personal-synthetic-key')
    monkeypatch.setattr(search_settings, 'read_shared_search', lambda owner: pytest.fail('automatic fallback'))

    def reject(url, key):
        assert key == 'personal-synthetic-key'
        request = httpx.Request('GET', url)
        httpx.Response(429, request=request).raise_for_status()

    monkeypatch.setattr(web_access, '_download', reject)
    monkeypatch.setattr(web_access, 'SEARCH_PAUSES', (0,))
    result = asyncio.run(web_access.execute_search('{"query":"Piper"}', {}))
    assert 'Brave meldet ein Suchlimit' in result['error']


@pytest.mark.parametrize(
    ('status', 'code', 'message'),
    [
        (422, 'SUBSCRIPTION_TOKEN_INVALID', 'Suchschlüssel abgelehnt'),
        (422, 'VALIDATION', 'Suchanfrage zurückgewiesen'),
        (403, 'SUBSCRIPTION_TOKEN_FORBIDDEN', 'aktiven Search-Tarif'),
        (429, 'RATE_LIMITED', 'Suchlimit'),
    ],
)
def test_fixed_brave_probe_reports_provider_error_without_sending_model_context(monkeypatch, status, code, message):
    monkeypatch.setattr(web_access, 'web_enabled_for', lambda owner: owner == 'alice')

    @contextmanager
    def access(url, *, public_only):
        assert public_only
        yield SimpleNamespace(addresses={'1.1.1.1'})

    def upstream(request):
        assert request.url.params == httpx.QueryParams(q='Brave Search', count=1)
        assert request.headers['x-subscription-token'] == 'synthetic-test-key'
        return httpx.Response(
            status,
            stream=httpx.ByteStream(
                json.dumps({'error': {'code': code, 'detail': 'private provider diagnostic'}}).encode()
            ),
        )

    monkeypatch.setattr(web_access, 'network_access', access)
    monkeypatch.setattr(web_access, '_PinnedTransport', lambda address: httpx.MockTransport(upstream))
    result = asyncio.run(web_access.test_brave_connection('alice', 'synthetic-test-key'))
    assert result['ok'] is False and result['provider_status'] == status
    assert message in result['message'] and 'private provider diagnostic' not in result['message']
    assert (
        asyncio.run(web_access.test_brave_connection('bob', 'synthetic-test-key'))['message'] == web_access.WEB_DISABLED
    )


@pytest.mark.parametrize(
    ('limit', 'english'),
    [
        ('daily', '00:00 UTC'),
        ('provider', 'Brave has rate-limited the shared search service.'),
        ('', 'The shared search service has reached its quota.'),
    ],
)
def test_shared_search_limit_stops_further_lookups_in_the_same_turn(authority, monkeypatch, limit, english):
    from myai import search_settings

    endpoint, token = ('https://search.example.test/v1/search', 's' * 43)
    monkeypatch.setattr(search_settings, 'read_search_key', lambda owner: None)
    monkeypatch.setattr(search_settings, 'search_choice', lambda owner: 'shared' if owner == 'alice' else None)
    monkeypatch.setattr(search_settings, 'read_shared_search', lambda owner: (endpoint, token))
    monkeypatch.setattr(web_access, '_download', lambda *args: pytest.fail('automatic fallback'))
    calls = []

    def lookup(connection, payload):
        calls.append((connection, payload['query']))
        httpx.Response(
            429,
            request=httpx.Request('POST', endpoint),
            headers={'X-MyAI-Search-Limit': limit},
            text='private diagnostics',
        ).raise_for_status()

    monkeypatch.setattr(web_access, '_lookup_shared', lookup)
    first = asyncio.run(web_access.execute_search('{"query":"Piper"}', {}))
    assert first['exit_code'] == 1 and english in first['error_en']
    assert 'private diagnostics' not in str(first) and 'sources' not in first
    assert asyncio.run(web_access.execute_search('{"query":"Piper aktuelle Version"}', {})) == first
    assert calls == [((endpoint, token), 'Piper')]

    token = 't' * 43
    assert asyncio.run(web_access.execute_search('{"query":"Piper"}', {})) == first
    assert calls[-1] == ((endpoint, token), 'Piper') and len(calls) == 2

    new_turn = {key: value for key, value in authority.items() if key not in {'search_limits', 'search_cache'}}
    turn_token = web_request.set(new_turn)
    try:
        assert asyncio.run(web_access.execute_search('{"query":"Piper"}', {})) == first
    finally:
        web_request.reset(turn_token)
    assert len(calls) == 3


def _page(url, text):
    return {'url': url, 'title': 'Seite', 'text': text, 'partial': False, 'links': []}


def test_project_action_sees_the_pages_this_answer_read_with_the_time_of_reading(authority, monkeypatch):
    """Paket 16a, Schritt 1: ``project_action`` läuft im Thread (``asyncio.to_thread``) und sieht dieselben Seiten wie das
    Lesen der Antwort; ohne sie kein „geprüft“. Jede Seite trägt die Zeit ihres Abrufs."""
    from myai.assistant_context import active_web_request

    monkeypatch.setattr(web_access, '_read_page', lambda url: _page(url, 'Kleines Frühstück 6,50 €'))
    authority['message'] = 'Lies https://public.example/karte'

    async def answer():
        read = await web_access.execute_fetch('{"url":"https://public.example/karte"}', {})
        # So ruft der Agent-Lauf ``project_action`` auf.
        assert read['exit_code'] == 0, read
        seen = await asyncio.to_thread(lambda: active_web_request()['pages'])
        found = await asyncio.to_thread(web_access.page_of_answer, 'https://PUBLIC.example/karte')
        return read, seen, found

    read, seen, found = asyncio.run(answer())
    assert read['exit_code'] == 0
    assert seen is authority['pages'] and list(seen) == ['https://public.example/karte']
    assert found == {
        'text': 'Kleines Frühstück 6,50 €',
        'abgerufen': seen['https://public.example/karte']['abgerufen'],
        'url': 'https://public.example/karte',
    }
    # Es zählt nur die Antwort dieser Person: für eine andere gibt es die Seite nicht.
    assert web_access.page_of_answer('https://public.example/karte', 'alice') == found
    assert web_access.page_of_answer('https://public.example/karte', 'bob') is None
    assert f"Abruf: {found['abgerufen']}" in read['output']  # derselbe Zeitpunkt, nicht ein neuer bei jedem Zeigen
    assert asyncio.run(asyncio.to_thread(web_access.page_of_answer, 'https://other.example/')) is None
    assert web_access.page_of_answer('kein Link') is None
    authority['active'] = False
    assert web_access.page_of_answer('https://public.example/karte') is None


def test_a_page_pushed_out_of_the_sixteen_kept_pages_can_no_longer_be_checked(authority, monkeypatch):
    monkeypatch.setattr(web_access, '_read_page', lambda url: _page(url, f'Text von {url}'))
    numbers = range(web_access.MAX_PAGES_KEPT + 1)
    authority['message'] = ' '.join(f'https://public.example/seite{number}' for number in numbers)

    async def answer():
        for number in numbers:
            await web_access.execute_fetch(json.dumps({'url': f'https://public.example/seite{number}'}), {})

    asyncio.run(answer())
    assert len(authority['pages']) == web_access.MAX_PAGES_KEPT
    assert web_access.page_of_answer('https://public.example/seite0') is None
    assert web_access.page_of_answer('https://public.example/seite1')['text'].endswith('/seite1')
    assert web_access.page_of_answer('https://public.example/seite16')['text'].endswith('/seite16')


def test_a_website_that_drips_the_head_of_its_answer_is_given_up_after_the_whole_time():
    from ipaddress import ip_address

    server, stop = socket.create_server(('127.0.0.1', 0)), threading.Event()

    def drip():
        connection, _ = server.accept()
        with connection:
            connection.recv(4096)
            connection.sendall(b'HTTP/1.1 200 OK\r\nX-Lang: ')
            for _ in range(40):  # je Byte kürzer als die Wartezeit je Lesen, zusammen aber 4 Sekunden
                if stop.wait(0.1):
                    return
                try:
                    connection.sendall(b'a')
                except OSError:
                    return

    thread = threading.Thread(target=drip, daemon=True)
    thread.start()
    start = time.monotonic()
    try:
        with (
            httpx.Client(transport=content._PinnedTransport(ip_address('127.0.0.1')), timeout=1) as client,
            pytest.raises(httpx.ReadTimeout),
            client.stream('GET', f'http://localhost:{server.getsockname()[1]}/', extensions={'head_seconds': 0.5}),
        ):
            pass
        assert time.monotonic() - start < 2
    finally:
        stop.set()
        thread.join(5)
        server.close()


def test_every_page_and_search_is_read_with_the_limit_for_the_head(authority, monkeypatch):
    seen = []

    @contextmanager
    def scope(url, **kwargs):
        yield SimpleNamespace(addresses={'93.184.216.34'})

    monkeypatch.setattr(web_access, 'network_access', scope)

    def answer(request):
        seen.append(request.extensions.get('head_seconds'))
        return httpx.Response(200, headers={'content-type': 'text/html'}, stream=httpx.ByteStream(b'<p>x</p>'))

    monkeypatch.setattr(web_access, '_PinnedTransport', lambda ip: httpx.MockTransport(answer))
    web_access._download('https://shop.example/')
    assert seen == [web_access.HEAD_SECONDS]
