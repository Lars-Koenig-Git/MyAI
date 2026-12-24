import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from myai.app import shared_search_service as service


def _access(*tokens):
    return {hashlib.sha256(token.encode()).hexdigest() for token in tokens}


def test_service_checks_credentials_and_limits_search_calls_across_restarts(tmp_path, monkeypatch):
    class ServiceClock(datetime):
        @classmethod
        def now(cls, zone):
            assert zone == timezone.utc
            return cls(2026, 11, 25, 23, 50, tzinfo=zone)

    monkeypatch.setattr(service, 'datetime', ServiceClock)
    first, second = 'a' * 43, 'b' * 43
    db = tmp_path / 'quota.db'
    calls = []

    async def search(data):
        calls.append(data.model_dump())
        return [{'title': 'Beleg', 'url': 'https://example.org/', 'snippet': 'Fiktive Inhalte'}]

    def application():
        return service.search_app(search, service.Quota(db, daily=2, per_installation=1), _access(first, second))

    path = '/v1/search'
    data = {'query': 'MyAI aktuelle Nachrichten', 'language': 'de', 'freshness': 'day'}
    first_headers = {'Authorization': f'Bearer {first}'}
    second_headers = {'Authorization': f'Bearer {second}'}
    with TestClient(application()) as client:
        assert client.post(path, json=data).status_code == 401
        assert client.post(path, json={**data, 'history': 'private'}, headers=first_headers).status_code == 422
        assert client.post(path, content=b'x' * 4097, headers=first_headers).status_code == 413
        assert not calls
        response = client.post(path, json=data, headers=first_headers)
        assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
        assert response.json()['results'][0]['title'] == 'Beleg'
    with TestClient(application()) as client:
        limited = client.post(path, json=data, headers=first_headers)
        assert limited.status_code == 429
        assert limited.headers['x-myai-search-limit'] == 'daily'
        assert limited.headers['retry-after'] == '600'
        assert client.post(path, json=data, headers=second_headers).status_code == 200
        assert client.post(path, json=data, headers=second_headers).status_code == 429
    assert calls == [data, data]
    assert b'MyAI aktuelle Nachrichten' not in db.read_bytes() and first.encode() not in db.read_bytes()


def test_brave_limit_is_distinct_from_the_service_daily_quota(tmp_path):
    token = 'a' * 43
    budget = service.Quota(tmp_path / 'quota.db', daily=2, per_installation=2)

    async def search(data):
        response = httpx.Response(429, request=httpx.Request('GET', service._BRAVE_URL), text='private diagnostics')
        response.raise_for_status()

    with TestClient(service.search_app(search, budget, _access(token))) as client:
        response = client.post(
            '/v1/search', headers={'Authorization': f'Bearer {token}'}, json={'query': 'Piper', 'language': 'de'}
        )
    assert response.status_code == 429
    assert response.headers['x-myai-search-limit'] == 'provider'
    assert 'private diagnostics' not in response.text


@pytest.mark.parametrize(
    ('limit_headers', 'wait'),
    [
        ({'X-RateLimit-Remaining': '0, 400', 'X-RateLimit-Reset': '2, 1400000'}, 2),
        ({'X-RateLimit-Remaining': '0, 0', 'X-RateLimit-Reset': '2, 1400000'}, 1400000),
        ({'Retry-After': '40', 'X-RateLimit-Remaining': '0, 400', 'X-RateLimit-Reset': '2, 1400000'}, 40),
        ({'Retry-After': 'Wed, 25 Nov 2026 08:00:45 GMT'}, 45),
        ({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': 'broken, 1400000'}, 30),
    ],
)
def test_brave_wait_applies_to_other_installations_across_service_restart(tmp_path, monkeypatch, limit_headers, wait):
    now = datetime(2026, 11, 25, 8, tzinfo=timezone.utc)

    class ServiceClock(datetime):
        @classmethod
        def now(cls, zone):
            return now.astimezone(zone)

    monkeypatch.setattr(service, 'datetime', ServiceClock)
    first, second = 'a' * 43, 'b' * 43
    db = tmp_path / 'quota.db'
    calls = []

    async def search(data):
        calls.append(data.query)
        if len(calls) == 1:
            httpx.Response(
                429, headers=limit_headers, request=httpx.Request('GET', service._BRAVE_URL)
            ).raise_for_status()
        return [{'title': 'Quelle', 'url': 'https://example.org/'}]

    def application():
        return service.search_app(search, service.Quota(db, daily=2, per_installation=1), _access(first, second))

    def lookup(client, token, query):
        return client.post(
            '/v1/search', headers={'Authorization': f'Bearer {token}'}, json={'query': query, 'language': 'de'}
        )

    with TestClient(application()) as client:
        limited = lookup(client, first, 'First attempt')
        assert limited.status_code == 429 and limited.headers['retry-after'] == str(wait)
    with TestClient(application()) as client:
        now += timedelta(seconds=wait - 1)
        paused = lookup(client, second, 'Wait for Brave')
        assert paused.status_code == 429 and paused.headers['x-myai-search-limit'] == 'provider'
        assert paused.headers['retry-after'] == '1' and calls == ['First attempt']
        now += timedelta(seconds=1)
        assert lookup(client, second, 'Retry after the pause').status_code == 200
        daily = lookup(client, second, 'Installation quota now exhausted')
        assert daily.status_code == 429 and daily.headers['x-myai-search-limit'] == 'daily'
    assert calls == ['First attempt', 'Retry after the pause']


def test_atomic_global_quota_and_next_day_reset(tmp_path):
    quota = service.Quota(tmp_path / 'quota.db', daily=5, per_installation=2)
    now = datetime(2026, 11, 25, 8, tzinfo=timezone.utc)
    with ThreadPoolExecutor(max_workers=8) as pool:
        limits = list(pool.map(lambda index: quota.reserve(f'{index % 4}', now), range(32)))
    assert limits.count(None) == 5
    assert quota.reserve('another', now) == ('daily', 16 * 60 * 60)
    assert quota.reserve('another', now + timedelta(days=1)) is None


def test_brave_adapter_uses_fixed_service_without_forwarding_installation_credentials(monkeypatch):
    requests = []
    redirect = False
    client_class = httpx.AsyncClient

    def handle(request):
        requests.append(request)
        if redirect:
            return httpx.Response(307, headers={'location': 'https://other.example/'})
        body = json.dumps(
            {
                'web': {
                    'results': [
                        {
                            'title': 'Source',
                            'url': 'https://example.org/',
                            'description': 'a' * 1500,
                            'full_document': 'unused',
                        }
                    ]
                }
            }
        ).encode()
        return httpx.Response(200, stream=httpx.ByteStream(body))

    def client(**options):
        assert options['trust_env'] is False and options['follow_redirects'] is False
        return client_class(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(service.httpx, 'AsyncClient', client)
    data = service.Lookup(query='Search topic', language='en', freshness='week')
    rows = asyncio.run(service._search_brave(data, 'server-only-synthetic-key'))
    assert rows == [{'title': 'Source', 'url': 'https://example.org/', 'snippet': 'a' * 1200}]
    (request,) = requests
    assert str(request.url.copy_with(query=None)) == service._BRAVE_URL
    assert request.url.params['q'] == 'Search topic' and request.url.params['freshness'] == 'pw'
    assert request.headers['x-subscription-token'] == 'server-only-synthetic-key'
    assert 'authorization' not in request.headers
    redirect = True
    try:
        asyncio.run(service._search_brave(data, 'server-only-synthetic-key'))
    except httpx.HTTPStatusError as exc:
        assert exc.response.status_code == 307
    else:
        raise AssertionError('The upstream redirect was accepted')
    assert len(requests) == 2
