import asyncio
import base64
import hashlib
import json
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from myai.base.database import ProviderAuthSession
import myai.base.secret_storage as secrets_store
import myai.drive_backup as drive
from myai.app.backup_crypto import seal_with_password


def run(coro):
    return asyncio.run(coro)


def req(owner='alice', body=None, cookie='session-a', host='127.0.0.1'):
    async def get_json():
        return body

    return SimpleNamespace(
        state=SimpleNamespace(current_user=owner),
        json=get_json,
        cookies={'odysseus_session': cookie},
        headers={'host': host + ':8765'},
        scope={'server': (host, 8765)},
    )


@pytest.fixture(autouse=True)
def db(monkeypatch, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'test.db'))
    ProviderAuthSession.__table__.create(engine)
    monkeypatch.setattr(drive, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(secrets_store, '_KEY_PATH', tmp_path / '.app_key')
    monkeypatch.setattr(secrets_store, '_fernet', None)
    monkeypatch.setattr(drive, 'network_access', lambda url, public_only=False: nullcontext())
    drive._pending.clear()
    drive._latest.clear()
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    monkeypatch.delenv('MYAI_ANDROID_GOOGLE_DRIVE', raising=False)
    monkeypatch.setattr(drive, '_native_requests', {})
    monkeypatch.setattr(drive, '_native_access', {})
    yield engine
    drive._pending.clear()
    drive._latest.clear()
    engine.dispose()


def configure(owner='alice'):
    return run(
        drive.google_config(
            req(owner, {'client_id': 'example.apps.googleusercontent.com', 'client_secret': 'synthetic-secret'})
        )
    )


@pytest.fixture
def android_client(monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MYAI_ANDROID_GOOGLE_DRIVE', '1')
    app = FastAPI()
    app.include_router(drive.router)
    from myai.app.backup_routes import router as archive_router

    app.include_router(archive_router)

    def owner_for_token(cookie):
        return {'session-a': 'alice', 'session-other': 'alice', 'session-b': 'bob'}.get(cookie)

    app.state.auth_manager = SimpleNamespace(get_username_for_token=owner_for_token)

    @app.middleware('http')
    async def synthetic_user(request, call_next):
        request.state.current_user = owner_for_token(request.cookies.get('odysseus_session'))
        return await call_next(request)

    guard = run_path(str(Path(__file__).resolve().parents[1] / 'platforms/android/shell_capability.py'))['guard']
    with TestClient(
        guard(app, 'synthetic', google_drive=True), base_url='http://127.0.0.1:8765', follow_redirects=False
    ) as client:
        yield app, client


def android_headers(session='session-a'):
    return {'Cookie': f'myai_shell_cap=synthetic; odysseus_session={session}'}


def start_native(client):
    result = client.post(drive.NATIVE + '/start', headers=android_headers())
    assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
    return result.json()['request_id']


def test_android_native_drive_is_session_bound_and_expires(android_client, monkeypatch, db):
    _, client = android_client
    scopes = [drive.APP_DATA_SCOPE]
    headers = android_headers()
    status = drive.NATIVE.removesuffix('/native')
    calls = []
    revoked = False

    async def google(method, url, **kwargs):
        calls.append((method, url))
        assert kwargs['headers'] == {'Authorization': 'Bearer synthetic-android-token'}
        if url == drive.USERINFO:
            return httpx.Response(
                200, json={'sub': 'test-user', 'email': 'test-account@example.test', 'email_verified': True}
            )
        assert url == drive.FILES and kwargs['params']['spaces'] == 'appDataFolder'
        if revoked:
            return httpx.Response(401)
        return httpx.Response(200, json={'files': []})

    original_client = httpx.AsyncClient

    def fake_client(**kwargs):
        async def respond(request):
            return await google(
                request.method,
                str(request.url.copy_with(query=None)),
                headers={'Authorization': request.headers['authorization']},
                params=request.url.params,
            )

        return original_client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(drive.httpx, 'AsyncClient', fake_client)
    assert client.post(drive.NATIVE + '/start').status_code == 403
    assert client.post(status + '/login', headers=headers).status_code == 503
    assert client.post(drive.NATIVE + '/start', headers={**headers, 'Host': 'foreign.test'}).status_code == 422
    assert not client.get(status, headers=headers).json()['connected']
    state = start_native(client)
    payload = {'request_id': state, 'access_token': 'synthetic-android-token', 'scopes': scopes}
    finish = drive.NATIVE + '/callback'
    for session in ('session-other', 'session-b'):
        result = client.post(finish, json=payload, headers=android_headers(session))
        assert result.headers['location'] == '/?myai_backup_error=invalid_state'
    assert not calls
    assert client.post(finish, json=payload, headers=headers).headers['location'] == '/?myai_backup_connected=1'
    assert client.post(finish, json=payload, headers=headers).headers['location'] == '/?myai_backup_error=invalid_state'
    assert calls == [('GET', drive.USERINFO), ('GET', drive.FILES)]
    assert client.get(status, headers=headers).json() == {
        'configured': True,
        'offered': True,
        'connected': True,
        'account_email': 'test-account@example.test',
    }
    assert client.get(status + '/files', headers=android_headers('session-other')).status_code == 409
    assert client.get(status + '/files', headers=android_headers('session-b')).status_code == 409
    assert client.get(status + '/files', headers=headers).json() == {'backups': []}
    with drive.SessionLocal() as database:
        assert database.query(ProviderAuthSession).count() == 0
    revoked = True
    assert client.get(status + '/files', headers=headers).status_code == 409
    assert not client.get(status, headers=headers).json()['connected']


def test_android_denied_drive_grant_disconnect_and_auth_revocation(android_client, monkeypatch):
    app, client = android_client
    headers = android_headers()
    status = drive.NATIVE.removesuffix('/native')
    finish = drive.NATIVE + '/callback'
    calls = []

    async def google(method, url, **kwargs):
        calls.append(url)
        if url == drive.USERINFO:
            return {'sub': 'test-user', 'email': 'test-account@example.test', 'email_verified': True}
        app.state.auth_manager.get_username_for_token = lambda _: None
        return {'files': []}

    monkeypatch.setattr(drive, '_json', google)
    for payload, error in [
        ({'access_token': 'a', 'scopes': ['openid']}, 'provider_error'),
        ({'error': 'services_unavailable'}, 'services_unavailable'),
        ({'error': 'access_denied'}, 'access_denied'),
    ]:
        body = {'request_id': start_native(client), **payload}
        result = client.post(finish, json=body, headers=headers)
        assert result.headers['location'] == '/?myai_backup_error=' + error
    assert not calls
    body = {'request_id': start_native(client), 'access_token': 'a', 'scopes': [drive.APP_DATA_SCOPE]}
    assert client.delete(status, headers=headers).json()['connected'] is False
    assert client.post(finish, json=body, headers=headers).headers['location'] == '/?myai_backup_error=invalid_state'
    body['request_id'] = start_native(client)
    assert client.post(finish, json=body, headers=headers).headers['location'] == '/?myai_backup_error=invalid_state'
    assert not drive._native_access


def test_android_and_desktop_use_the_same_encrypted_drive_archive(android_client, monkeypatch):
    _, client = android_client
    frame = seal_with_password(b'synthetic cross-device archive', 'long enough password')
    stored = {}

    async def provider(method, url, **kwargs):
        if url == drive.USERINFO:
            return {'sub': 'shared-google-account', 'email': 'same@example.test', 'email_verified': True}
        if url == drive.TOKEN:
            assert kwargs['data']['refresh_token'] == 'desktop-refresh'
            return {'access_token': 'desktop-grant'}
        assert kwargs['headers']['Authorization'] in {'Bearer android-grant', 'Bearer desktop-grant'}
        if url == drive.UPLOAD:
            assert method == 'POST' and b'"parents":["appDataFolder"]' in kwargs['content']
            assert b'synthetic cross-device archive' not in kwargs['content']
            assert kwargs['content'].count(frame) == 1
            stored['backup_1'] = frame
            return {'id': 'backup_1'}
        assert method == 'GET' and url == drive.FILES and kwargs['params']['spaces'] == 'appDataFolder'
        return {'files': [{'id': key, 'name': 'myai-recovery.backup'} for key in stored]}

    async def media(method, url, **kwargs):
        assert method == 'GET' and url == drive.FILES + '/backup_1'
        assert kwargs['headers']['Authorization'] in {'Bearer android-grant', 'Bearer desktop-grant'}
        return stored['backup_1']

    monkeypatch.setattr(drive, '_json', provider)
    monkeypatch.setattr(drive, '_request', media)
    payload = {'request_id': start_native(client), 'access_token': 'android-grant', 'scopes': [drive.APP_DATA_SCOPE]}
    assert client.post(drive.NATIVE + '/callback', json=payload, headers=android_headers()).status_code == 303
    assert run(drive.upload_backup('alice', frame, request=req()))['id'] == 'backup_1'
    assert run(drive.download_backup('alice', 'backup_1', request=req())) == frame

    monkeypatch.delenv('MYAI_RUNTIME')
    configure('desktop-owner')
    client_id, data, _ = drive._load('desktop-owner')
    data['sub'] = 'shared-google-account'
    drive._save_tokens(
        'desktop-owner', data, 'desktop-refresh', expected_client=client_id, expected_nonce=data['config_nonce']
    )
    assert [entry['id'] for entry in run(drive.list_backups('desktop-owner'))] == ['backup_1']
    assert run(drive.download_backup('desktop-owner', 'backup_1')) == frame


def test_configuration_local_encrypted_and_owned(db):
    configure()
    assert drive.google_status(req())['configured']
    assert not drive.google_status(req('bob'))['configured']
    with db.connect() as conn:
        value = conn.execute(text('select access_token from provider_auth_sessions')).scalar_one()
    assert value.startswith('enc:') and 'synthetic-secret' not in value


def test_state_session_owner_pkce_and_host():
    configure()
    url = drive.google_login(req())['authorization_url']
    params = parse_qs(urlsplit(url).query)
    state = params['state'][0]
    record = drive._pending[state]
    expected = base64.urlsafe_b64encode(hashlib.sha256(record['verifier'].encode()).digest()).rstrip(b'=').decode()
    assert params['code_challenge'] == [expected]
    assert params['redirect_uri'] == ['http://127.0.0.1:8765' + drive.CALLBACK]
    for request in (req('bob'), req(cookie='other'), req(host='evil.example')):
        with pytest.raises(HTTPException):
            run(drive.google_callback(request, state, 'code'))
    with pytest.raises(HTTPException):
        run(drive.google_callback(req(), state, error='access_denied'))
    with pytest.raises(HTTPException):
        run(drive.google_callback(req(), state, 'code'))


def test_identity_signature_nonce_and_audience(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = key.public_key().public_numbers()

    def b64(value):
        return base64.urlsafe_b64encode(value).rstrip(b'=').decode()

    def integer(value):
        return b64(value.to_bytes((value.bit_length() + 7) // 8, 'big'))

    async def fake_json(*args, **kwargs):
        return {'keys': [{'kid': 'k', 'kty': 'RSA', 'n': integer(public.n), 'e': integer(public.e)}]}

    monkeypatch.setattr(drive, '_json', fake_json)
    header = b64(json.dumps({'alg': 'RS256', 'kid': 'k'}).encode())
    payload = b64(
        json.dumps(
            {
                'iss': 'https://accounts.google.com',
                'aud': 'client',
                'nonce': 'nonce',
                'sub': 'account',
                'exp': time.time() + 300,
            }
        ).encode()
    )
    message = (header + '.' + payload).encode()
    jwt = message.decode() + '.' + b64(key.sign(message, padding.PKCS1v15(), hashes.SHA256()))
    assert run(drive._identity(jwt, 'client', 'nonce')) == 'account'
    with pytest.raises(HTTPException):
        run(drive._identity(jwt, 'client', 'wrong'))
    with pytest.raises(HTTPException):
        run(drive._identity(jwt, 'other', 'nonce'))


def test_transport_limits_redirects_and_ciphertext(monkeypatch):
    configure()
    client, data, _ = drive._load('alice')
    data['sub'] = 'account'
    drive._save_tokens('alice', data, 'refresh', expected_client=client, expected_nonce=data['config_nonce'])
    calls = []
    ciphertext = seal_with_password(b'synthetic archive', 'long enough password')

    def handler(request):
        calls.append(request)
        if request.url.host == 'oauth2.googleapis.com':
            return httpx.Response(200, json={'access_token': 'synthetic-access'})
        if request.url.path.endswith('/drive/v3/files') and request.method == 'GET':
            return httpx.Response(200, json={'files': [{'id': 'file_1', 'name': 'myai-recovery.backup'}]})
        if request.url.path.endswith('/file_1'):
            return httpx.Response(200, content=ciphertext)
        if request.url.path.endswith('/upload/drive/v3/files'):
            return httpx.Response(200, json={'id': 'file_1'})
        return httpx.Response(302, headers={'Location': 'https://evil.example'})

    original = httpx.AsyncClient
    monkeypatch.setattr(drive.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    with pytest.raises(HTTPException):
        run(drive.upload_backup('alice', b'plaintext'))
    assert run(drive.upload_backup('alice', ciphertext))['id'] == 'file_1'
    assert run(drive.download_backup('alice', 'file_1')) == ciphertext
    with pytest.raises(HTTPException):
        run(drive.download_backup('alice', 'https://evil.example'))
    with pytest.raises(HTTPException):
        run(drive._request('GET', 'https://www.googleapis.com/redirect'))
    assert all(c.url.host != 'evil.example' for c in calls)
    assert all(
        c.headers.get('authorization') != 'Bearer synthetic-access'
        for c in calls
        if c.url.host == 'oauth2.googleapis.com'
    )


def test_no_network_on_save_or_read_and_public_scope(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError('unexpected network access')

    monkeypatch.setattr(drive.httpx, 'AsyncClient', blocked)
    configure()
    drive.google_status(req())
    drive.google_login(req())


def test_refresh_failure_and_other_owner():
    configure()
    with pytest.raises(HTTPException) as exc:
        run(drive.list_backups('bob'))
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        run(drive.list_backups('alice'))
    assert exc.value.status_code == 409


def test_expired_state_and_invalid_frame():
    configure()
    state = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
    drive._pending[state]['expires'] = 0
    with pytest.raises(HTTPException):
        run(drive.google_callback(req(), state, 'code'))
    assert not drive._valid_frame(b'MYAIPWBP' + b'\x01' + b'x' * 43)
    assert not drive._valid_frame(b'MYAIPWBP' + b'\x02' + b'x' * 44)
    assert not drive._valid_frame(b'MYAIBKUP' + b'\x01' + b'x' * 44)


def test_disconnect_invalidates_pending():
    configure()
    state = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
    drive.google_disconnect(req())
    assert state not in drive._pending
    assert drive.google_status(req()) == {'configured': False, 'connected': False}


def test_network_scope_and_size_limit(monkeypatch):
    scopes = []

    class Scope:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def scope(url, *, public_only=False):
        scopes.append((url, public_only))
        return Scope()

    original = httpx.AsyncClient
    monkeypatch.setattr(drive, 'network_access', scope)
    monkeypatch.setattr(
        drive.httpx,
        'AsyncClient',
        lambda **kw: original(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b'12345')), **kw),
    )
    with pytest.raises(HTTPException):
        run(drive._request('GET', drive.JWKS, limit=4))
    assert scopes == [(drive.JWKS, True)]


def test_callback_exchanges_pkce_and_binds_google_identity(monkeypatch):
    configure()
    params = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)
    state = params['state'][0]
    verifier = drive._pending[state]['verifier']
    nonce = drive._pending[state]['nonce']

    async def exchange(method, url, **kw):
        assert method == 'POST' and url == drive.TOKEN
        assert kw['data']['code_verifier'] == verifier
        assert kw['data']['redirect_uri'] == params['redirect_uri'][0]
        return {'access_token': 'access', 'refresh_token': 'refresh', 'id_token': 'signed', 'scope': drive.SCOPE}

    async def identity(token, client, actual_nonce):
        assert (token, client, actual_nonce) == ('signed', 'example.apps.googleusercontent.com', nonce)
        return 'stable-google-sub'

    monkeypatch.setattr(drive, '_json', exchange)
    monkeypatch.setattr(drive, '_identity', identity)
    response = run(drive.google_callback(req(), state, 'code'))
    assert response.headers['referrer-policy'] == 'no-referrer'
    assert drive._load('alice')[1]['sub'] == 'stable-google-sub'
    assert drive.google_status(req())['connected']
    with pytest.raises(HTTPException):
        run(drive.google_callback(req(), state, 'code'))


def test_callback_reconfiguration_during_exchange(monkeypatch):
    configure()
    state = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]

    async def exchange(*args, **kwargs):
        await drive.google_config(
            req(body={'client_id': 'example.apps.googleusercontent.com', 'client_secret': 'new-secret'})
        )
        return {
            'access_token': 'old-access',
            'refresh_token': 'old-refresh',
            'id_token': 'signed',
            'scope': drive.SCOPE,
        }

    monkeypatch.setattr(drive, '_json', exchange)
    with pytest.raises(HTTPException) as exc:
        run(drive.google_callback(req(), state, 'code'))
    assert exc.value.status_code == 409
    _, data, refresh = drive._load('alice')
    assert data['client_secret'] == 'new-secret' and refresh is None and 'access_token' not in data


def test_callback_reconfiguration_during_identity(monkeypatch):
    configure()
    state = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]

    async def exchange(*args, **kwargs):
        return {
            'access_token': 'old-access',
            'refresh_token': 'old-refresh',
            'id_token': 'signed',
            'scope': drive.SCOPE,
        }

    async def identity(*args):
        await drive.google_config(
            req(body={'client_id': 'example.apps.googleusercontent.com', 'client_secret': 'new-secret'})
        )
        return 'old-sub'

    monkeypatch.setattr(drive, '_json', exchange)
    monkeypatch.setattr(drive, '_identity', identity)
    with pytest.raises(HTTPException) as exc:
        run(drive.google_callback(req(), state, 'code'))
    assert exc.value.status_code == 409
    assert drive._load('alice')[2] is None


def test_delete_during_refresh_stops_token(monkeypatch):
    configure()
    client, data, _ = drive._load('alice')
    data['sub'] = 'sub'
    drive._save_tokens('alice', data, 'refresh', expected_client=client, expected_nonce=data['config_nonce'])

    async def exchange(*args, **kwargs):
        drive.google_disconnect(req())
        return {'access_token': 'must-not-be-used'}

    monkeypatch.setattr(drive, '_json', exchange)
    with pytest.raises(HTTPException) as exc:
        run(drive._access('alice'))
    assert exc.value.status_code == 409


def test_pagination_and_explicit_limit(monkeypatch):
    async def access(owner, request):
        return 'access'

    requests = []

    async def pages(method, url, **kw):
        requests.append(kw['params'])
        return {
            'files': [{'id': 'file_' + str(len(requests)), 'name': 'myai-recovery.backup'}],
            **({'nextPageToken': 'next_' + str(len(requests))} if len(requests) < 2 else {}),
        }

    monkeypatch.setattr(drive, '_access', access)
    monkeypatch.setattr(drive, '_json', pages)
    result = run(drive.list_backups('alice'))
    assert [x['id'] for x in result] == ['file_1', 'file_2']
    assert requests[0]['orderBy'] == 'createdTime desc' and requests[1]['pageToken'] == 'next_1'
    assert all(p['spaces'] == 'appDataFolder' for p in requests)

    async def more(method, url, **kw):
        return {'files': [], 'nextPageToken': str(len(requests.append(1) or requests))}

    monkeypatch.setattr(drive, '_json', more)
    with pytest.raises(HTTPException) as exc:
        run(drive.list_backups('alice'))
    assert '1000' in exc.value.detail


def test_localhost_browser_requires_127_and_does_not_create_state():
    configure()
    request = req()
    request.headers['host'] = 'localhost:8765'
    with pytest.raises(HTTPException) as exc:
        drive.google_login(request)
    assert exc.value.status_code == 422
    assert '127.0.0.1:8765' in exc.value.detail
    assert not drive._pending


def test_new_login_invalidates_older_state():
    configure()
    first = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
    second = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
    assert first not in drive._pending and second in drive._pending
    with pytest.raises(HTTPException):
        run(drive.google_callback(req(), first, 'old-code'))


def test_delayed_first_callback_cannot_override_new_login(monkeypatch):
    configure()

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def exchange(method, url, **kw):
            code = kw['data']['code']
            if code == 'old':
                started.set()
                await release.wait()
            return {'access_token': code, 'refresh_token': code, 'id_token': code, 'scope': drive.SCOPE}

        async def identity(token, client, nonce):
            return token + '-sub'

        monkeypatch.setattr(drive, '_json', exchange)
        monkeypatch.setattr(drive, '_identity', identity)
        state1 = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
        old = asyncio.create_task(drive.google_callback(req(), state1, 'old'))
        await started.wait()
        state2 = parse_qs(urlsplit(drive.google_login(req())['authorization_url']).query)['state'][0]
        await drive.google_callback(req(), state2, 'new')
        release.set()
        with pytest.raises(HTTPException) as exc:
            await old
        assert exc.value.status_code == 409
        _, data, refresh = drive._load('alice')
        assert data['sub'] == 'new-sub' and refresh == 'new'

    run(scenario())


def test_android_drive_sign_in_waits_for_the_approval_but_a_connected_one_stays(android_client, monkeypatch):
    _, client = android_client
    status = drive.NATIVE.removesuffix('/native')
    headers = android_headers()
    monkeypatch.setenv('MYAI_ANDROID_REGISTRATION_GOOGLE', 'pending')
    assert client.get(status, headers=headers).json()['offered'] is False
    refused = client.post(drive.NATIVE + '/start', headers=headers)
    assert refused.status_code == 409 and 'Speichere die Sicherung vorerst auf diesem Handy' in refused.text
    monkeypatch.setenv('MYAI_ANDROID_REGISTRATION_GOOGLE', 'freigegeben')
    assert client.get(status, headers=headers).json()['offered'] is True
    assert client.post(drive.NATIVE + '/start', headers=headers).status_code == 200
