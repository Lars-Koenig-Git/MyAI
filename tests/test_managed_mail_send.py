"""Exercise consent, preview and exactly one accepted send against fake providers."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
import hashlib
import json
import logging
from threading import Event
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # prepare the synthetic import settings
from myai.base.database import EmailAccount, PendingExternalAction
from myai.calendar_transport import CalendarTokenClient
from myai import assistant, mail_accounts, mail_send, mail_send_approval
from myai.base import secret_storage

# The mail editor's HTML and the text part the server makes from it.
HTML = '<p>Hallo, <strong>hier</strong> ist der Text.</p>'
TEXT = 'Hallo, hier ist der Text.'


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_documented_desktop_mail_client_configuration(monkeypatch, provider):
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    prefix = provider.upper() + '_MAIL_OAUTH'
    documented = 'MYAI_MAIL_' + provider.upper()
    monkeypatch.delenv(prefix + '_CLIENT_ID', raising=False)
    monkeypatch.setenv(documented + '_CLIENT_ID', 'documented-client')
    monkeypatch.setenv(documented + '_CLIENT_SECRET', 'documented-secret')
    config = mail_accounts._config(provider)
    assert (config['client_id'], config['client_secret']) == ('documented-client', 'documented-secret')
    monkeypatch.setenv(prefix + '_CLIENT_ID', 'existing-client')
    monkeypatch.delenv(prefix + '_CLIENT_SECRET', raising=False)
    config = mail_accounts._config(provider)
    assert (config['client_id'], config['client_secret']) == ('existing-client', '')


@pytest.fixture
def mail_app(monkeypatch, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'mail.sqlite3'))
    sessions = sessionmaker(bind=engine)
    EmailAccount.__table__.create(engine)
    PendingExternalAction.__table__.create(engine)
    ids = {}
    for provider in ('google', 'microsoft'):
        subject = provider + '-subject'
        account = 'mail-' + hashlib.sha256(json.dumps(['alice', provider, subject]).encode()).hexdigest()
        ids[provider] = account
        monkeypatch.setenv(provider.upper() + '_MAIL_OAUTH_CLIENT_ID', 'test-' + provider)
        with sessions.begin() as db:
            db.add(EmailAccount(id=account, owner='alice', name=provider, enabled=True, oauth_provider=provider))
    from myai import mail_change

    for module in (mail_accounts, mail_send, mail_send_approval, mail_change):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(mail_accounts, '_logins', {})
    monkeypatch.setattr(mail_accounts, '_google_logins', {})
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.setenv('APP_PORT', '8765')
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)

    expected_draft = {
        'to': ['someone@example.test'],
        'cc': ['copy@example.test'],
        'bcc': ['hidden@example.test'],
        'subject': 'Termin nächste Woche',
        'html': HTML,
    }
    wire = []
    state = {'google': 200, 'microsoft': 202, 'owner': 'alice', 'refreshes': []}

    async def request(client, method, url, **kwargs):
        provider = 'google' if 'googleapis.com' in url else 'microsoft'
        source = httpx.Request(method, url)
        if url == client.endpoint:
            form = kwargs['data']
            state.setdefault('forms', []).append(form.copy())
            scope = 'https://www.googleapis.com/auth/gmail.send' if provider == 'google' else 'User.Read Mail.Send'
            scope = state.get('scope_override', scope)
            if form['grant_type'] == 'refresh_token':
                assert form['refresh_token'] == 'fake-refresh'
                state['refreshes'].append(provider)
                if failure := state.get('refresh_failure'):
                    return httpx.Response(failure[0], request=source, json={'error': failure[1]})
                return httpx.Response(
                    200, request=source, json={'access_token': 'fake-send-key', 'expires_in': 3600, 'scope': scope}
                )
            code = form['code']
            assert len(form['code_verifier']) >= 43
            if failure := state.get('token_failure'):
                return httpx.Response(
                    failure[0],
                    request=source,
                    json={'error': failure[1], 'error_description': (*failure, 'provider-private-diagnostics')[2]},
                )
            if code in ('fake-read-key', 'wrong-read-mailbox'):
                scope = 'https://www.googleapis.com/auth/gmail.readonly' if provider == 'google' else 'Mail.Read'
            if code == 'wrong-scope':
                scope = 'Mail.Read'
            return httpx.Response(
                200,
                request=source,
                json={'access_token': code, 'refresh_token': 'fake-refresh', 'expires_in': 3600, 'scope': scope},
            )
        if url == client.identity_endpoint:
            if pair := state.get('identity_wait'):
                reached, proceed = pair
                reached.set()
                assert await asyncio.to_thread(proceed.wait, 3)
            token = kwargs['headers']['Authorization']
            subject = (
                'someone-else' if token.endswith(('wrong-mailbox', 'wrong-read-mailbox')) else provider + '-subject'
            )
            return httpx.Response(
                200,
                request=source,
                json={
                    'id': subject,
                    'email': 'sender@example.test',
                    'verified_email': not token.endswith('unverified'),
                },
            )
        if method == 'GET':
            assert kwargs['headers']['Authorization'] == 'Bearer fake-read-key'
            if provider == 'microsoft' and source.url.path == '/v1.0/me/messages':
                assert 'IdType="ImmutableId"' in kwargs['headers']['Prefer']
                return httpx.Response(200, request=source, json={'value': [{'id': 'original', 'subject': 'Testmail'}]})
            target = state.get('reply_to', 'support@example.test')
            cc = state.get('reply_cc', 'copied@example.test')
            if provider == 'google':
                if source.url.path.endswith('/messages'):
                    state['gmail_query'] = source.url.params.get('q')
                    return httpx.Response(200, request=source, json={'messages': [{'id': 'original'}]})
                assert source.url.path.endswith('/messages/original')
                values = [
                    ('From', 'Author <author@example.test>'),
                    ('Reply-To', target),
                    ('Message-ID', '<parent@example.test>'),
                    ('References', '<old@example.test>'),
                    ('Subject', 'Originaler Termin'),
                    ('To', 'SENDER@example.test, teammate@example.test'),
                    ('Cc', f'{cc}, Teammate@example.test'),
                    ('Bcc', 'hidden@example.test'),
                ]
                return httpx.Response(
                    200,
                    request=source,
                    json={
                        'id': 'original',
                        'threadId': 'original-thread',
                        'payload': {'headers': [{'name': name, 'value': value} for name, value in values]},
                    },
                )
            assert source.url.path.endswith('/messages/original')
            return httpx.Response(
                200,
                request=source,
                json={
                    'id': 'original',
                    'from': {'emailAddress': {'address': 'author@example.test'}},
                    'replyTo': [{'emailAddress': {'address': target}}],
                    'subject': 'Originaler Termin',
                    'toRecipients': [
                        {'emailAddress': {'address': address}}
                        for address in ('SENDER@example.test', 'teammate@example.test')
                    ],
                    'ccRecipients': [
                        {'emailAddress': {'address': address}} for address in (cc, 'Teammate@example.test')
                    ],
                    'bccRecipients': [{'emailAddress': {'address': 'hidden@example.test'}}],
                },
            )
        assert method == 'POST' and kwargs['headers']['Authorization'] == 'Bearer fake-send-key'
        body = kwargs.get('json')
        if url.endswith(('/reply', '/replyAll')) or (body and body.get('threadId')):
            if body is None:
                body = kwargs['content']
            state['reply_wire'] = (url, kwargs['headers'], body)
            wire.append(url)
            return httpx.Response(state[provider], request=source, json={'id': 'synthetic-reply'})
        if provider == 'google':
            assert url == 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send'
            msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(body['raw']))
            assert str(msg['From']) == 'sender@example.test'
            for field in ('to', 'cc', 'bcc'):
                assert [a.addr_spec for a in msg[field].addresses] == expected_draft[field]
            assert msg['Subject'] == expected_draft['subject'] and msg.get_content_type() == 'multipart/alternative'
            assert msg.get_body(('plain',)).get_content().strip() == TEXT
            assert msg.get_body(('html',)).get_content().strip() == expected_draft['html']
        else:
            assert url == 'https://graph.microsoft.com/v1.0/me/sendMail'
            assert 'saveToSentItems' not in body  # Graph saves sent items by default.
            msg = body['message']
            for field in ('to', 'cc', 'bcc'):
                assert msg[field + 'Recipients'] == [{'emailAddress': {'address': a}} for a in expected_draft[field]]
            # With Bcc Graph gets fields of its own, with the approved HTML.
            assert msg['subject'] == expected_draft['subject']
            assert msg['body'] == {'contentType': 'HTML', 'content': expected_draft['html']}
        wire.append(url)
        if state[provider] == 'lost':
            raise httpx.ReadTimeout('response after acceptance unavailable')
        return httpx.Response(state[provider], json={'id': 'synthetic-receipt'})

    monkeypatch.setattr(mail_send.CalendarTokenClient, '_request', request)

    async def read_token(owner, account_id):
        with sessions() as db:
            return mail_accounts._managed(db, owner, account_id).oauth_provider, 'fake-read-key'

    monkeypatch.setattr(mail_send, '_mail_token', read_token)
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(
        get_username_for_token=lambda token: (
            state.get('session_owner', state['owner']) if token == 'synthetic-cookie' else None
        )
    )
    app.include_router(mail_accounts.router)
    app.include_router(mail_send.router)
    app.include_router(mail_change.router)
    app.dependency_overrides[assistant._owner] = lambda: state['owner']
    app.dependency_overrides[mail_accounts._owner] = lambda: state['owner']
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        client.cookies.set('odysseus_session', 'synthetic-cookie')
        yield client, ids, expected_draft, wire, state
    engine.dispose()


def grant(client, provider, account, code='fake-send-key'):
    access = client.post(f'/api/myai/mail/accounts/{account}/send-access')
    assert access.status_code == 200, access.text
    params = parse_qs(urlsplit(access.json()['authorization_url']).query)
    assert 'mail.read' not in params['scope'][0].lower().split()
    assert 'gmail.readonly' not in params['scope'][0]
    assert 'send' in params['scope'][0].lower()
    path = urlsplit(params['redirect_uri'][0]).path
    response = client.get(path, params={'state': params['state'][0], 'code': code}, follow_redirects=False)
    assert response.status_code == 307, response.text
    assert (
        client.get(path, params={'state': params['state'][0], 'code': code}, follow_redirects=False).status_code == 409
    )
    return response.headers['location']


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_desktop_login_denial_returns_to_mail_and_valid_retry_connects(mail_app, provider):
    client, ids, _, wire, state = mail_app
    account = ids[provider]
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))

    def start():
        response = client.post(f'/api/myai/mail/oauth/{provider}/start')
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'no-store'
        params = parse_qs(urlsplit(response.json()['authorization_url']).query)
        assert params['redirect_uri'] == [f'http://127.0.0.1:8765/api/myai/mail/oauth/{provider}/callback']
        assert params['code_challenge_method'] == ['S256']
        return urlsplit(params['redirect_uri'][0]).path, params['state'][0]

    callback, login = start()
    rejected = client.get(
        callback,
        params={'state': login, 'error': 'access_denied', 'error_description': 'external secret text'},
        follow_redirects=False,
    )
    assert rejected.status_code == 307 and rejected.headers['referrer-policy'] == 'no-referrer'
    # A refused Google sign-in names Google, so that the account window can point to the app password.
    named = '&mail_provider=google' if provider == 'google' else ''
    assert rejected.headers['location'] == f'/?myai_workspace=mail&mail_error=1&mail_reason=denied{named}'
    assert not state.get('forms') and not wire
    assert (
        client.get(callback, params={'state': login, 'code': 'fake-read-key'}, follow_redirects=False).status_code
        == 409
    )

    callback, login = start()
    state['session_owner'] = None
    expired = client.get(callback, params={'state': login, 'code': 'fake-read-key'}, follow_redirects=False)
    assert expired.headers['location'].endswith(f'mail_reason=expired{named}')
    assert all(item['id'] != account for item in client.get('/api/myai/mail/accounts').json()['accounts'])

    callback, login = start()
    state['session_owner'] = 'alice'
    completed = client.get(callback, params={'state': login, 'code': 'fake-read-key'}, follow_redirects=False)
    assert completed.headers['location'] == '/?myai_workspace=mail&mail_connected=1'
    (connected,) = [
        item for item in client.get('/api/myai/mail/accounts').json()['accounts'] if item['provider'] == provider
    ]
    assert connected['id'] == account and connected['send_enabled'] is False


@pytest.mark.parametrize(
    ('provider', 'status', 'code', 'reason'),
    [
        ('google', 401, 'invalid_client', 'registration'),
        ('microsoft', 400, 'unauthorized_client', 'registration'),
        ('microsoft', 400, 'invalid_grant', 'expired'),
        ('google', 503, 'unexpected', 'unavailable'),
    ],
)
def test_failed_desktop_token_exchange_returns_safe_reason(mail_app, provider, status, code, reason):
    client, ids, _, _, state = mail_app
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, ids[provider]))
    start = client.get(f'/api/myai/mail/oauth/{provider}/authorize', follow_redirects=False)
    assert start.status_code == 307
    params = parse_qs(urlsplit(start.headers['location']).query)
    path = urlsplit(params['redirect_uri'][0]).path
    state['token_failure'] = (status, code)
    result = client.get(path, params={'state': params['state'][0], 'code': 'synthetic-code'}, follow_redirects=False)
    assert result.status_code == 307
    assert parse_qs(urlsplit(result.headers['location']).query) == {
        'myai_workspace': ['mail'],
        'mail_error': ['1'],
        'mail_reason': [reason],
        **({'mail_provider': [provider]} if reason == 'registration' or provider == 'google' else {}),
    }
    assert 'provider-private-diagnostics' not in result.text
    assert all(item['provider'] != provider for item in client.get('/api/myai/mail/accounts').json()['accounts'])


@pytest.mark.parametrize(
    ('failure', 'expected'),
    [
        ((400, 'invalid_request', 'client_secret is missing.'), {'mail_reason': ['registration']}),
        ((400, 'redirect_uri_mismatch', 'geheim-1234'), {'mail_code': ['token-400-redirect_uri_mismatch']}),
    ],
)
def test_a_failed_sign_in_names_its_cause(mail_app, caplog, failure, expected):
    client, ids, _, _, state = mail_app
    # The test client logs its own requests; quiet as in the running app (myai/app/server.py).
    for name in ('httpx', 'httpx2'):
        caplog.set_level(logging.WARNING, logger=name)
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, ids['google']))
    start = client.get('/api/myai/mail/oauth/google/authorize', follow_redirects=False)
    params = parse_qs(urlsplit(start.headers['location']).query)
    state['token_failure'] = failure
    result = client.get(
        urlsplit(params['redirect_uri'][0]).path,
        params={'state': params['state'][0], 'code': 'geheim-code'},
        follow_redirects=False,
    )
    query = parse_qs(urlsplit(result.headers['location']).query)
    assert expected.items() <= query.items()
    assert f'token-400-{failure[1]}' in caplog.text
    assert 'geheim' not in caplog.text + result.headers['location'] and 'example.test' not in caplog.text


def test_gmail_not_switched_on_is_no_reason_to_sign_in_again(mail_app, monkeypatch):
    async def refuse(client, method, url, **kwargs):
        error = {
            'code': 403,
            'errors': [{'domain': 'usageLimits', 'reason': 'accessNotConfigured'}],
            'details': [{'reason': 'SERVICE_DISABLED'}],
        }
        return httpx.Response(403, request=httpx.Request(method, url), json={'error': error})

    monkeypatch.setattr(CalendarTokenClient, '_request', refuse)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(mail_accounts._get('google', 'fake-read-key'))
    assert refused.value.status_code == 409 and 'Gmail API' in refused.value.detail
    assert not isinstance(refused.value, mail_accounts.MailReadReconnect)


def test_changing_mails_includes_reading_them():
    scope = 'openid https://www.googleapis.com/auth/gmail.modify'
    assert mail_accounts._granted('google', {'scope': scope})
    assert not mail_accounts._granted('google', {'scope': scope}, 'send')
    assert not mail_accounts._granted('google', {'scope': 'openid https://www.googleapis.com/auth/gmail.send'})


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_desktop_read_reconnect_preserves_exact_mailbox_and_local_work(mail_app, provider):
    client, ids, _, wire, state = mail_app
    account = ids[provider]
    path = f'/api/myai/mail/accounts/{account}'
    assert 'mail_send_connected' in grant(client, provider, account)
    with mail_accounts.SessionLocal.begin() as db:
        row = db.get(EmailAccount, account)
        mail_accounts._store_tokens(row, 'fake-read-key', 'fake-refresh', '1')
        connected_at = row.created_at
        for identifier, domain, status, payload in (
            ('test-rule', 'managed_mail_rule', 'enabled', '{}'),
            ('test-draft', 'managed_mail_workflow_result', 'done', '{"draft":"lokaler Entwurf"}'),
        ):
            db.add(
                PendingExternalAction(
                    id=identifier,
                    owner='alice',
                    session_id=account,
                    domain=domain,
                    status=status,
                    action='incoming',
                    payload=payload,
                )
            )

    def read():
        return client.get(path + '/messages/read', params={'message_id': 'original'})

    def listed():
        return next(item for item in client.get('/api/myai/mail/accounts').json()['accounts'] if item['id'] == account)

    state['refresh_failure'] = (503, 'temporarily_unavailable')
    temporary = read()
    assert temporary.status_code == 502 and 'X-MyAI-Mail-Reconnect' not in temporary.headers
    assert listed()['read_reconnect'] is False
    state['refresh_failure'] = (400, 'invalid_grant')
    revoked = read()
    assert revoked.status_code == 409 and revoked.headers['X-MyAI-Mail-Reconnect'] == 'read'
    assert listed()['read_reconnect'] and listed()['send_enabled']
    assert read().headers['X-MyAI-Mail-Reconnect'] == 'read'
    assert state['refreshes'] == [provider, provider]
    with mail_accounts.SessionLocal.begin() as db:
        db.get(PendingExternalAction, 'test-rule').payload = json.dumps(
            {
                'read_reconnect': True,
                'last_check': '2026-11-25T01:00:00+00:00',
            }
        )
    assert listed()['workflows_waiting_for_read'] is True

    def reconnect(code):
        response = client.get(
            f'/api/myai/mail/oauth/{provider}/authorize', params={'account_id': account}, follow_redirects=False
        )
        assert response.status_code == 307
        params = parse_qs(urlsplit(response.headers['location']).query)
        assert 'account_id' not in params
        return client.get(
            urlsplit(params['redirect_uri'][0]).path,
            params={'state': params['state'][0], 'code': code},
            follow_redirects=False,
        )

    assert 'mail_reason=different_mailbox' in reconnect('wrong-read-mailbox').headers['location']
    assert listed()['read_reconnect'] and listed()['workflows_waiting_for_read']
    assert reconnect('fake-read-key').headers['location'].endswith('mail_connected=1')
    assert listed()['send_enabled'] and not listed()['read_reconnect']
    assert read().status_code == 200
    with mail_accounts.SessionLocal() as db:
        assert db.get(EmailAccount, account).created_at == connected_at
        rule = db.get(PendingExternalAction, 'test-rule')
        assert rule.session_id == account
        assert not {'read_reconnect', 'last_check'} & json.loads(rule.payload).keys()
        assert json.loads(db.get(PendingExternalAction, 'test-draft').payload)['draft'] == 'lokaler Entwurf'
    assert not wire


@pytest.mark.parametrize(
    ('provider', 'endpoint'),
    [
        ('google', 'messages'),
        ('google', 'messages/read'),
        ('microsoft', 'messages'),
        ('microsoft', 'messages/read'),
    ],
)
def test_read_renews_access_token_rejected_before_its_expiry(mail_app, monkeypatch, provider, endpoint):
    client, ids, _, wire, _ = mail_app
    account = ids[provider]
    with mail_accounts.SessionLocal.begin() as db:
        mail_accounts._store_tokens(db.get(EmailAccount, account), 'early-rejected-token', 'fake-refresh', '2147483647')
    original = mail_accounts.CalendarTokenClient._request
    calls = []

    async def transport(connector, method, url, **kwargs):
        request = httpx.Request(method, url)
        if url == connector.endpoint:
            calls.append('refresh')
            assert kwargs['data']['grant_type'] == 'refresh_token' and kwargs['data']['refresh_token'] == 'fake-refresh'
            scope = 'https://www.googleapis.com/auth/gmail.readonly' if provider == 'google' else 'Mail.Read'
            return httpx.Response(
                200, request=request, json={'access_token': 'fake-read-key', 'expires_in': 3600, 'scope': scope}
            )
        assert method == 'GET'
        if kwargs['headers']['Authorization'] == 'Bearer early-rejected-token':
            calls.append('old read')
            return httpx.Response(401, request=request)
        calls.append('new read')
        return await original(connector, method, url, **kwargs)

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    params = {'message_id': 'original'} if endpoint.endswith('/read') else {}
    response = client.get(f'/api/myai/mail/accounts/{account}/{endpoint}', params=params)
    assert response.status_code == 200, response.text
    assert calls[:3] == ['old read', 'refresh', 'new read']
    assert calls.count('refresh') == 1
    with mail_accounts.SessionLocal() as db:
        assert mail_accounts.decrypt_secret(db.get(EmailAccount, account).oauth_access_token) == 'fake-read-key'
    assert not wire


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['google', 'microsoft'])
@pytest.mark.parametrize('early_rejection', [False, True])
async def test_parallel_mail_reads_share_a_token_renewal(mail_app, monkeypatch, provider, early_rejection):
    from myai.mail_search import Filters

    _, ids, _, wire, _ = mail_app
    account = ids[provider]
    other = ids['microsoft' if provider == 'google' else 'google']
    with mail_accounts.SessionLocal.begin() as db:
        mail_accounts._store_tokens(
            db.get(EmailAccount, account), 'old-read-key', 'fake-refresh', '2147483647' if early_rejection else '1'
        )
        mail_accounts._store_tokens(db.get(EmailAccount, other), 'fake-read-key', 'other-refresh', '2147483647')

    entered = asyncio.Event()
    release = asyncio.Event()
    second_started = asyncio.Event()
    renewals = []
    original = mail_accounts.CalendarTokenClient._request

    async def transport(connector, method, url, **kwargs):
        request = httpx.Request(method, url)
        if url == connector.endpoint:
            renewals.append(kwargs['data']['refresh_token'])
            entered.set()
            await release.wait()
            return httpx.Response(
                200,
                request=request,
                json={'access_token': 'fake-read-key', 'refresh_token': 'rotated-read-refresh', 'expires_in': 3600},
            )
        if kwargs['headers']['Authorization'] == 'Bearer old-read-key':
            assert early_rejection
            return httpx.Response(401, request=request)
        return await original(connector, method, url, **kwargs)

    async def read_open_message():
        second_started.set()
        return await mail_accounts.read_message(account, 'original', 'alice')

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        listing = tasks.create_task(mail_accounts.message_page('alice', account, Filters(), 10))
        await entered.wait()
        opened = tasks.create_task(read_open_message())
        await second_started.wait()
        other_messages, _ = await mail_accounts.message_page('alice', other, Filters(), 10)
        assert [message['id'] for message in other_messages] == ['original']
        release.set()

    assert [message['id'] for message in listing.result()[0]] == ['original']
    assert opened.result()['id'] == 'original'
    assert renewals == ['fake-refresh'] and not wire
    with mail_accounts.SessionLocal() as db:
        assert mail_accounts.decrypt_secret(db.get(EmailAccount, account).oauth_refresh_token) == 'rotated-read-refresh'


@pytest.mark.parametrize(('status', 'expected'), [(401, ['read', 'refresh', 'read']), (403, ['read'])])
def test_read_token_renewal_stops_on_another_denial(mail_app, monkeypatch, status, expected):
    client, ids, _, wire, _ = mail_app
    account = ids['google']
    with mail_accounts.SessionLocal.begin() as db:
        mail_accounts._store_tokens(db.get(EmailAccount, account), 'old-read-token', 'fake-refresh', '2147483647')
    calls = []

    async def transport(connector, method, url, **kwargs):
        request = httpx.Request(method, url)
        if url == connector.endpoint:
            calls.append('refresh')
            return httpx.Response(
                200,
                request=request,
                json={
                    'access_token': 'new-read-token',
                    'expires_in': 3600,
                    'scope': 'https://www.googleapis.com/auth/gmail.readonly',
                },
            )
        assert method == 'GET'
        calls.append('read')
        return httpx.Response(status, request=request)

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    response = client.get(f'/api/myai/mail/accounts/{account}/messages/read', params={'message_id': 'original'})
    assert response.status_code == 409 and response.headers['X-MyAI-Mail-Reconnect'] == 'read'
    assert calls == expected and not wire


@pytest.mark.parametrize(
    ('provider', 'status', 'reason', 'retry_after'),
    [
        ('google', 403, 'userRateLimitExceeded', '240'),
        ('google', 403, 'rateLimitExceeded', ''),
        ('google', 403, 'dailyLimitExceeded', ''),
        ('microsoft', 429, '', '360'),
    ],
)
def test_mail_quota_response_keeps_read_authorization(mail_app, monkeypatch, provider, status, reason, retry_after):
    client, ids, _, wire, _ = mail_app
    account = ids[provider]
    with mail_accounts.SessionLocal.begin() as db:
        mail_accounts._store_tokens(db.get(EmailAccount, account), 'fake-read-key', 'fake-refresh', '2147483647')
    requests = []

    async def transport(connector, method, url, **kwargs):
        requests.append(method)
        return httpx.Response(
            status,
            request=httpx.Request(method, url),
            json={
                'error': {'errors': [{'reason': reason, 'message': 'private provider text'}]},
            },
            headers={'Retry-After': retry_after},
        )

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    response = client.get(f'/api/myai/mail/accounts/{account}/messages/read', params={'message_id': 'original'})
    assert response.status_code == 429
    assert 'X-MyAI-Mail-Reconnect' not in response.headers
    assert response.headers.get('Retry-After', '') == retry_after
    assert 'private provider text' not in response.text
    assert requests == ['GET'] and not wire
    connected = next(item for item in client.get('/api/myai/mail/accounts').json()['accounts'] if item['id'] == account)
    assert not connected['read_reconnect']


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
@pytest.mark.parametrize('retry_header', ['360', ''])
def test_mail_renewal_quota_retains_the_grant_and_waits(mail_app, monkeypatch, provider, retry_header):
    client, ids, _, wire, _ = mail_app
    account = ids[provider]
    other = ids['microsoft' if provider == 'google' else 'google']
    with mail_accounts.SessionLocal.begin() as db:
        mail_accounts._store_tokens(db.get(EmailAccount, account), 'expired-read-key', 'fake-refresh', '1')
        mail_accounts._store_tokens(db.get(EmailAccount, other), 'fake-read-key', 'other-refresh', '2147483647')
    renewals = []
    original = mail_accounts.CalendarTokenClient._request

    async def transport(connector, method, url, **kwargs):
        if url != connector.endpoint:
            return await original(connector, method, url, **kwargs)
        renewals.append(kwargs['data']['refresh_token'])
        request = httpx.Request(method, url)
        if len(renewals) == 1:
            return httpx.Response(
                429,
                request=request,
                headers={'Retry-After': retry_header},
                json={'error': 'temporarily_unavailable', 'error_description': 'private diagnostics'},
            )
        return httpx.Response(200, request=request, json={'access_token': 'fake-read-key', 'expires_in': 3600})

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    # Keep the test's pending deadlines isolated from other account fixtures.
    monkeypatch.setattr(mail_accounts, '_read_token_retry_at', {}, raising=False)
    endpoint = f'/api/myai/mail/accounts/{account}/messages'
    reply = client.get(endpoint)
    assert reply.status_code == 429, reply.text
    assert reply.headers['Retry-After'] == (retry_header or '60')
    assert 'X-MyAI-Mail-Reconnect' not in reply.headers and 'private diagnostics' not in reply.text
    blocked = client.get(endpoint + '/read', params={'message_id': 'original'})
    assert blocked.status_code == 429
    assert 0 < int(blocked.headers['Retry-After']) <= int(reply.headers['Retry-After'])
    assert renewals == ['fake-refresh']
    assert client.get(f'/api/myai/mail/accounts/{other}/messages').status_code == 200
    with mail_accounts.SessionLocal() as db:
        row = db.get(EmailAccount, account)
        assert mail_accounts.decrypt_secret(row.oauth_refresh_token) == 'fake-refresh'
        assert row.oauth_token_expiry == '1'

    mail_accounts._read_token_retry_at['alice', account] = 0
    assert client.get(endpoint).status_code == 200
    assert renewals == ['fake-refresh', 'fake-refresh'] and not wire


def test_cancelled_desktop_read_connection_cannot_restore_a_removed_mailbox(mail_app):
    client, ids, _, _, _ = mail_app
    account = ids['google']
    response = client.get(
        '/api/myai/mail/oauth/google/authorize', params={'account_id': account}, follow_redirects=False
    )
    params = parse_qs(urlsplit(response.headers['location']).query)
    client.delete(f'/api/myai/mail/accounts/{account}').raise_for_status()
    returned = client.get(
        urlsplit(params['redirect_uri'][0]).path,
        params={'state': params['state'][0], 'code': 'fake-read-key'},
        follow_redirects=False,
    )
    assert returned.headers['location'].endswith('mail_reason=expired&mail_provider=google')
    assert all(item['id'] != account for item in client.get('/api/myai/mail/accounts').json()['accounts'])


def test_android_outlook_reads_and_sends_with_separate_native_grants(mail_app, monkeypatch):
    client, ids, draft, wire, state = mail_app
    account = ids['microsoft']
    native = '/api/myai/mail/native/microsoft'
    app_id = '12345678-1234-4234-a234-123456789abc'
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setenv('MICROSOFT_MAIL_OAUTH_CLIENT_SECRET', 'desktop-secret-not-for-android')
    assert client.post(native + '/start').status_code == 409
    assert client.get('/api/myai/mail/accounts').json()['providers'] == {'google': False, 'microsoft': False}
    monkeypatch.setenv('MYAI_ANDROID_MICROSOFT_MAIL_CLIENT_ID', app_id)
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))

    def start(path, scope):
        response = client.post(native + path)
        assert response.status_code == 200, response.text
        params = parse_qs(urlsplit(response.json()['authorize']).query)
        assert params['redirect_uri'] == [f'msal{app_id}://auth'] and params['client_id'] == [app_id]
        assert params['code_challenge_method'] == ['S256'] and params['scope'] == [f'offline_access User.Read {scope}']
        return params

    def finish(params, code, *, session=None):
        redirect = params['redirect_uri'][0] + '?' + urlencode({'code': code, 'state': params['state'][0]})
        response = client.post(
            native + '/callback',
            content=redirect,
            follow_redirects=False,
            headers={'Cookie': 'odysseus_session=' + session} if session is not None else {},
        )
        assert response.status_code == 303, response.text
        assert response.headers['cache-control'] == 'no-store'
        return response.headers['location']

    read = start('/start', 'Mail.Read')
    assert 'mail_error=1' in finish(read, 'fake-read-key', session='wrong-session')
    assert not state.get('forms')
    assert 'mail_connected=1' in finish(read, 'fake-read-key')
    assert 'mail_error=1' in finish(read, 'fake-read-key')
    assert len(state['forms']) == 1
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(state['forms'][0]['code_verifier'].encode()).digest())
        .decode()
        .rstrip('=')
    )
    assert read['code_challenge'] == [expected] and 'client_secret' not in state['forms'][0]
    listing = client.get('/api/myai/mail/accounts').json()
    assert listing['platform'] == 'android' and listing['providers'] == {'google': False, 'microsoft': True}
    assert listing['workflows_available']
    assert next(row for row in listing['accounts'] if row['id'] == account)['send_enabled'] is False
    response = client.get(f'/api/myai/mail/accounts/{account}/messages')
    assert response.status_code == 200 and response.json()['messages'][0]['id'] == 'original', response.text
    path = f'/send/{account}/start'
    state['session_owner'] = None
    assert 'mail_error=1' in finish(start(path, 'Mail.Send'), 'fake-send-key')
    state['session_owner'] = 'alice'
    assert 'mail_error=1' in finish(start(path, 'Mail.Send'), 'wrong-mailbox')
    assert 'mail_send_connected=1' in finish(start(path, 'Mail.Send'), 'fake-send-key')
    # M4e: "Mails ändern" for Outlook on Android.
    assert client.post(f'/api/myai/mail/accounts/{account}/modify-access').json() == {
        'android_path': f'/myai/android/mail-microsoft-modify/{account}'
    }
    # A token with only Mail.Send is no change grant.
    assert 'mail_error=1' in finish(start(f'/modify/{account}/start', 'Mail.ReadWrite'), 'fake-send-key')
    state['scope_override'] = 'User.Read Mail.ReadWrite'
    assert 'mail_modify_connected=1' in finish(start(f'/modify/{account}/start', 'Mail.ReadWrite'), 'fake-send-key')
    del state['scope_override']
    assert client.post(native + f'/other/{account}/start').status_code == 404
    stage = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json=draft)
    assert stage.status_code == 201 and not wire, stage.text
    preview = stage.json()
    confirm = '/api/myai/mail/send-approvals/' + preview['id'] + '/confirm'
    for _ in range(2):
        assert client.post(confirm, json={'digest': preview['digest']}).json()['status'] == 'sent'
    assert wire == ['https://graph.microsoft.com/v1.0/me/sendMail']


def test_android_gmail_without_desktop_oauth_uses_separate_foreground_grants(mail_app, monkeypatch):
    client, ids, draft, wire, state = mail_app
    account = ids['google']
    native = '/api/myai/mail/native/google'
    mail = f'/api/myai/mail/accounts/{account}'
    monkeypatch.setenv('MYAI_ANDROID_GOOGLE_MAIL', '1')
    assert client.post(native + '/start').status_code == 409  # Desktop stays on its OAuth path.
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.delenv('MYAI_ANDROID_GOOGLE_MAIL')
    assert client.post(native + '/start').status_code == 409
    monkeypatch.setenv('MYAI_ANDROID_GOOGLE_MAIL', '1')
    assert client.get('/api/myai/mail/oauth/google/authorize', follow_redirects=False).status_code == 409
    assert client.post(f"{native}/send/{ids['microsoft']}/start").status_code == 404
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))

    def start(path='/start'):
        response = client.post(native + path)
        assert response.status_code == 200 and response.headers['cache-control'] == 'no-store', response.text
        return response.json()['request_id']

    def finish(request_id, token='fake-read-key', scope='readonly', *, cookie=None, error=None, extra=()):
        body = {'request_id': request_id}
        if error:
            body['error'] = error
        else:
            body.update(
                access_token=token,
                scopes=[
                    'openid',
                    'https://www.googleapis.com/auth/userinfo.email',
                    f'https://www.googleapis.com/auth/gmail.{scope}',
                    *extra,
                ],
            )
        response = client.post(
            native + '/callback',
            json=body,
            follow_redirects=False,
            headers={'Cookie': 'odysseus_session=' + cookie} if cookie else {},
        )
        assert response.status_code == 303 and response.headers['cache-control'] == 'no-store', response.text
        return response.headers['location']

    assert 'mail_services_unavailable=1' in finish(start(), error='services_unavailable')
    assert 'mail_error=1' in finish(start(), scope='send')
    assert 'mail_error=1' in finish(start(), extra=['https://www.googleapis.com/auth/gmail.send'])
    assert 'mail_error=1' in finish(start(), token='unverified')
    assert client.post(native + '/callback', content=b'x' * 32769).status_code == 413
    old = start()
    reading = start()
    assert 'mail_error=1' in finish(old)
    assert 'mail_error=1' in finish(reading, cookie='wrong-session')
    assert 'mail_connected=1' in finish(reading)
    assert 'mail_error=1' in finish(reading)

    def listed():
        listing = client.get('/api/myai/mail/accounts').json()
        assert listing['platform'] == 'android' and listing['workflows_available']
        assert listing['providers'] == {'google': True, 'microsoft': False}
        return next(row for row in listing['accounts'] if row['id'] == account)

    assert listed() == {
        'id': account,
        'label': 'sender@example.test',
        'provider': 'google',
        'send_available': True,
        'send_enabled': False,
        'modify_available': True,  # M4e: its own native sign-in on Android
        'modify_enabled': False,
        'read_reconnect': False,
        'send_reconnect': False,
        'modify_reconnect': False,
    }
    response = client.get(mail + '/messages', params={'query': 'Termin'})
    assert response.status_code == 200 and response.json()['messages'][0]['id'] == 'original', response.text
    assert 'Termin' in state['gmail_query']
    assert client.post(mail + '/send-approvals', json=draft).status_code == 409

    send = f'/send/{account}/start'
    assert 'mail_error=1' in finish(
        start(send), token='fake-send-key', scope='send', extra=['https://www.googleapis.com/auth/gmail.readonly']
    )
    assert 'mail_error=1' in finish(start(send), token='wrong-mailbox', scope='send')
    state['session_owner'] = None
    assert 'mail_error=1' in finish(start(send), token='fake-send-key', scope='send')
    state['session_owner'] = 'alice'
    assert 'mail_send_connected=1' in finish(start(send), token='fake-send-key', scope='send')
    assert listed()['send_enabled'] and not listed()['send_reconnect']
    # M4e: "Mails ändern" with its own native sign-in (gmail.modify only).
    assert client.post(mail + '/modify-access').json() == {
        'android_path': f'/myai/android/mail-google-modify/{account}'
    }
    modify = f'/modify/{account}/start'
    assert 'mail_error=1' in finish(start(modify), token='fake-send-key', scope='send')
    assert 'mail_error=1' in finish(start(send), token='fake-send-key', scope='modify')  # modify token is no send grant
    assert 'mail_modify_connected=1' in finish(start(modify), token='fake-send-key', scope='modify')
    assert listed()['modify_enabled']
    grant_id = mail_accounts._send_id(account)
    with mail_accounts.SessionLocal.begin() as db:
        for row_id in (account, grant_id):
            saved = db.get(EmailAccount, row_id)
            assert saved.oauth_access_token.startswith('enc:') and saved.oauth_refresh_token == ''
            saved.oauth_token_expiry = '1'
    assert listed()['send_reconnect'] and listed()['read_reconnect']
    assert client.get(mail + '/messages').status_code == 409
    stale = client.post(mail + '/send-approvals', json=draft).json()

    def confirm(preview):
        return client.post(f"/api/myai/mail/send-approvals/{preview['id']}/confirm", json={'digest': preview['digest']})

    assert confirm(stale).status_code == 409 and not wire
    assert 'mail_connected=1' in finish(start())  # Read renewal does not replace the separate send grant.
    assert listed()['send_reconnect'] and not listed()['read_reconnect']
    pending = start(send)
    assert client.delete(mail + '/send-access').status_code == 200
    assert 'mail_error=1' in finish(pending, token='fake-send-key', scope='send')
    assert 'mail_send_connected=1' in finish(start(send), token='fake-send-key', scope='send')
    assert confirm(stale).json()['reason'] == 'send_grant_changed' and not wire
    approved = client.post(mail + '/send-approvals', json=draft)
    assert approved.status_code == 201 and not wire, approved.text
    for _ in range(2):
        assert confirm(approved.json()).json()['status'] == 'sent'
    assert wire == ['https://gmail.googleapis.com/gmail/v1/users/me/messages/send']
    assert not state.get('forms') and not state['refreshes']


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_reply_uses_original_source_and_approved_reply_to(mail_app, provider):
    client, ids, _, wire, state = mail_app
    account = ids[provider]
    assert 'mail_send_connected=1' in grant(client, provider, account)
    staged_url = f'/api/myai/mail/accounts/{account}/send-approvals'
    value = {'reply_to_message_id': 'original', 'html': '<p>Bestätigung <em>zum</em> Termin.</p>'}
    assert client.post(staged_url, json={**value, 'to': ['evil@example.test']}).status_code == 422
    response = client.post(staged_url, json=value)
    assert response.status_code == 201, response.text
    preview = response.json()
    item = preview['snapshot']
    assert item['to'] == ['support@example.test'] and item['cc'] == item['bcc'] == []
    assert item['reply']['message_id'] == 'original' and wire == []
    url = '/api/myai/mail/send-approvals/' + preview['id'] + '/confirm'
    state['reply_to'] = 'changed@example.test'
    assert client.post(url, json={'digest': preview['digest']}).status_code == 409 and wire == []
    state['reply_to'] = 'support@example.test'
    for _ in range(2):
        assert client.post(url, json={'digest': preview['digest']}).json()['status'] == 'sent'
    assert len(wire) == 1
    url, headers, body = state['reply_wire']
    if provider == 'google':
        assert body['threadId'] == 'original-thread'
        msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(body['raw']))
        assert msg['In-Reply-To'] == '<parent@example.test>'
        assert msg['References'] == '<old@example.test> <parent@example.test>'
        assert msg['Subject'] == 'AW: Originaler Termin'
        assert msg['To'].addresses[0].addr_spec == 'support@example.test'
    else:
        # The approved parts go as MIME to Graph's answer in the conversation.
        assert url.endswith('/messages/original/reply') and headers['Prefer'] == 'IdType="ImmutableId"'
        assert headers['Content-Type'] == 'text/plain'
        msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(body, validate=True))
        assert msg['Subject'] == 'AW: Originaler Termin'
        assert [a.addr_spec for a in msg['To'].addresses] == ['support@example.test']
        assert msg['Cc'] is None and msg['Bcc'] is None
    assert msg.get_body(('plain',)).get_content().strip() == 'Bestätigung zum Termin.'
    assert msg.get_body(('html',)).get_content().strip() == value['html']
    assert item['body'] == 'Bestätigung zum Termin.' and item['html'] == value['html']


def test_bad_gmail_message_id_cannot_form_a_reply():
    row = {
        'threadId': 'thread',
        'payload': {
            'headers': [
                {'name': 'From', 'value': 'Author <author@example.test>'},
                {'name': 'Message-ID', 'value': '<x@example.test>\nBcc: hidden@example.test'},
            ]
        },
    }
    with pytest.raises(ValueError):
        mail_send._gmail_reply(row, 'original')


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
@pytest.mark.parametrize('with_file', [False, True])
def test_reply_all_approves_exact_to_and_cc_without_bcc_or_self(mail_app, provider, with_file):
    client, ids, _, wire, state = mail_app
    account = ids[provider]
    grant(client, provider, account)
    stage = f'/api/myai/mail/accounts/{account}/send-approvals'
    body = {'reply_to_message_id': 'original', 'reply_all': True, 'html': '<p>Termin bestätigt.</p>'}
    if with_file:
        body['attachments'] = [{'name': 'Termin.txt', 'content': 'YQ=='}]
    result = client.post(stage, json=body)
    assert result.status_code == 201, result.text
    preview = result.json()
    snapshot = preview['snapshot']
    assert snapshot['reply']['all'] is True
    assert snapshot['to'] == ['support@example.test', 'teammate@example.test']
    assert snapshot['cc'] == ['copied@example.test']
    assert not snapshot['bcc']
    confirm = '/api/myai/mail/send-approvals/' + preview['id'] + '/confirm'
    state['reply_cc'] = 'new-recipient@example.test'
    assert client.post(confirm, json={'digest': preview['digest']}).status_code == 409
    assert not wire
    state.pop('reply_cc')
    assert client.post(confirm, json={'digest': preview['digest']}).json()['status'] == 'sent'
    assert client.post(confirm, json={'digest': preview['digest']}).json()['status'] == 'sent'
    assert len(wire) == 1
    url, headers, payload = state['reply_wire']
    if provider == 'microsoft':
        assert url.endswith('/messages/original/replyAll')
        assert headers['Content-Type'] == 'text/plain'
        raw = base64.b64decode(payload, validate=True)
    else:
        assert payload['threadId'] == 'original-thread'
        raw = base64.urlsafe_b64decode(payload['raw'])
    message = BytesParser(policy=policy.default).parsebytes(raw)
    for key in ('to', 'cc'):
        assert [a.addr_spec for a in message[key].addresses] == snapshot[key]
    assert message['Bcc'] is None
    files = list(message.iter_attachments())
    assert [f.get_payload(decode=True) for f in files] == ([b'a'] if with_file else [])


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_send_needs_own_grant_and_one_exact_confirmation(mail_app, provider):
    client, ids, draft, wire, state = mail_app
    account = ids[provider]
    base = f'/api/myai/mail/accounts/{account}'
    assert client.post(base + '/send-approvals', json=draft).status_code == 409
    assert 'mail_send_connected=1' in grant(client, provider, account)
    staged = client.post(base + '/send-approvals', json=draft)
    assert staged.status_code == 201, staged.text
    preview = staged.json()
    sent = {key: value for key, value in draft.items() if key != 'html'}
    assert preview['snapshot'] == {**sent, 'body': TEXT, 'html': HTML, 'account_id': account}
    assert preview['sender'] == 'sender@example.test' and wire == []
    target = '/api/myai/mail/send-approvals/' + preview['id']
    state['owner'] = 'bob'
    assert client.post(target + '/confirm', json={'digest': preview['digest']}).status_code == 404
    state['owner'] = 'alice'
    assert client.post(target + '/confirm', json={'digest': '0' * 64}).status_code == 409
    for _ in range(2):
        sent = client.post(target + '/confirm', json={'digest': preview['digest']})
        assert sent.status_code == 200 and sent.json()['status'] == 'sent', sent.text
    assert len(wire) == 1
    assert client.get(base + '/send-approvals').json()['approvals'][0]['status'] == 'sent'


@pytest.mark.parametrize('code', ['wrong-mailbox', 'wrong-scope'])
def test_wrong_grants_leave_mail_disabled(mail_app, code):
    client, ids, draft, wire, _ = mail_app
    account = ids['microsoft']
    reason = 'different_mailbox' if code == 'wrong-mailbox' else 'permission'
    assert f'mail_error=1&mail_reason={reason}' in grant(client, 'microsoft', account, code=code)
    assert client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json=draft).status_code == 409
    assert not wire


@pytest.mark.parametrize('provider_status,outcome', [('lost', 'unknown'), (503, 'unknown'), (403, 'failed')])
def test_provider_outcomes_are_preserved_and_never_retried(mail_app, provider_status, outcome):
    client, ids, draft, wire, state = mail_app
    account = ids['google']
    assert 'mail_send_connected=1' in grant(client, 'google', account)
    state['google'] = provider_status
    preview = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json=draft).json()
    target = '/api/myai/mail/send-approvals/' + preview['id']
    assert client.post(target + '/confirm', json={'digest': preview['digest']}).json()['status'] == outcome
    assert client.delete(f'/api/myai/mail/accounts/{account}/send-access').status_code == 200
    receipt = client.post(target + '/confirm', json={'digest': preview['digest']}).json()
    assert receipt['status'] == outcome and 'reason' not in receipt
    assert len(wire) == 1 and client.get(target).json()['status'] == outcome


@pytest.mark.parametrize(('provider', 'disconnect'), [('google', True), ('microsoft', False)])
def test_revocation_invalidates_unconfirmed_preview_across_relink(mail_app, provider, disconnect):
    client, ids, draft, wire, state = mail_app
    account = ids[provider]
    base = f'/api/myai/mail/accounts/{account}'
    assert 'mail_send_connected=1' in grant(client, provider, account)
    staged = client.post(
        base + '/send-approvals',
        json={
            **draft,
            'attachments': [
                {'name': 'Entwurf.txt', 'content': 'VGVzdA=='},
            ],
        },
    )
    assert staged.status_code == 201, staged.text
    preview = staged.json()
    # Without the mail window's id the window asks before sending; the answer is no part of the fixed mail.
    assert preview.pop('question') == {'written': 'unknown', 'ask_own': True, 'ask': True}
    target = '/api/myai/mail/send-approvals/' + preview['id']
    assert client.get(target).json() == preview
    if disconnect:
        assert client.delete(base + '/send-access').json()['send_enabled'] is False
    else:
        assert 'mail_send_connected=1' in grant(client, provider, account)
    cancelled = {**preview, 'status': 'cancelled', 'reason': 'send_grant_changed'}
    assert client.post(target + '/confirm', json={'digest': preview['digest']}).json() == cancelled
    assert client.get(target).json() == cancelled
    assert client.delete(target).json() == {'status': 'cancelled', 'reason': 'send_grant_changed'}
    with mail_send.SessionLocal() as db:
        row = db.get(PendingExternalAction, preview['id'])
        assert 'attachment_data' not in json.loads(row.payload)
    if disconnect:
        assert 'mail_send_connected=1' in grant(client, provider, account)
    assert client.post(target + '/confirm', json={'digest': preview['digest']}).json() == cancelled
    assert not wire and not state['refreshes']
    fresh = client.post(base + '/send-approvals', json=draft).json()
    assert (
        client.post(f"/api/myai/mail/send-approvals/{fresh['id']}/confirm", json={'digest': fresh['digest']}).json()[
            'status'
        ]
        == 'sent'
    )
    assert len(wire) == 1


def test_send_can_refresh_without_changing_the_approval_binding(mail_app):
    client, ids, draft, wire, state = mail_app
    account = ids['microsoft']
    assert 'mail_send_connected=1' in grant(client, 'microsoft', account)
    preview = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json=draft).json()
    with mail_send.SessionLocal.begin() as db:
        permission = db.get(EmailAccount, mail_accounts._send_id(account))
        permission.oauth_token_expiry = '0'
    response = client.post(
        '/api/myai/mail/send-approvals/' + preview['id'] + '/confirm', json={'digest': preview['digest']}
    )
    assert response.json()['status'] == 'sent'
    assert state['refreshes'] == ['microsoft'] and len(wire) == 1


def test_disconnecting_during_oauth_cannot_restore_send_permission(mail_app):
    client, ids, draft, wire, state = mail_app
    account = ids['google']
    base = f'/api/myai/mail/accounts/{account}'
    reached, proceed = state['identity_wait'] = Event(), Event()
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(grant, client, 'google', account)
        try:
            assert reached.wait(3)
            assert client.delete(base + '/send-access').json() == {'send_enabled': False}
        finally:
            proceed.set()
        assert 'mail_error=1' in pending.result(timeout=3)
    assert client.post(base + '/send-approvals', json=draft).status_code == 409
    assert not wire


def test_removing_a_mailbox_removes_its_mail_drafts(mail_app):
    """A draft may quote mail from the mailbox; it goes when the mailbox goes (U5 Nr. 36)."""
    from myai.base.database import Session as ChatSession
    from myai.app.composer_drafts import ComposerDraft

    client, ids, _, _, _ = mail_app
    gone, kept = ids['google'], ids['microsoft']
    with mail_accounts.SessionLocal.begin() as db:
        ChatSession.__table__.create(db.connection())
        ComposerDraft.__table__.create(db.connection())
        for owner, scope, account in [
            ('alice', 'mailbox', gone),
            ('alice', 'mail:session:a', gone),
            ('alice', 'mail:new', kept),
            ('alice', 'session:a', ''),
            ('bob', 'mailbox', gone),
        ]:
            text = json.dumps({'account': account, 'body': 'Zitat'}) if account else 'Chattext'
            db.add(ComposerDraft(owner=owner, scope=scope, text=text, revision='a' * 32))
    client.delete(f'/api/myai/mail/accounts/{gone}').raise_for_status()
    with mail_accounts.SessionLocal() as db:
        left = {(row.owner, row.scope) for row in db.query(ComposerDraft)}
    assert left == {('alice', 'mail:new'), ('alice', 'session:a'), ('bob', 'mailbox')}


def test_outlook_gets_exactly_the_approved_parts_unless_bcc_needs_its_own_field():
    snapshot = {
        'account_id': 'mail-' + 'a' * 64,
        'to': ['a@example.test'],
        'cc': [],
        'bcc': [],
        'subject': 'Plan',
        'body': 'Plan *fett*',
        'html': '<p>Plan <strong>fett</strong></p>',
    }
    target, body = mail_send._outbound('microsoft', 'me@example.test', snapshot)
    assert target.endswith('/me/sendMail') and isinstance(body, bytes)
    msg = BytesParser(policy=policy.default).parsebytes(base64.b64decode(body))
    assert msg.get_content_type() == 'multipart/alternative' and msg['Bcc'] is None
    assert [part.get_content_type() for part in msg.iter_parts()] == ['text/plain', 'text/html']
    assert msg.get_body(('html',)).get_content().strip() == snapshot['html']
    target, body = mail_send._outbound('microsoft', 'me@example.test', {**snapshot, 'bcc': ['b@example.test']})
    assert body['message']['body'] == {'contentType': 'HTML', 'content': snapshot['html']}
    assert body['message']['bccRecipients'] == [{'emailAddress': {'address': 'b@example.test'}}]
    # An approval from before the editor has no HTML part and leaves as text, as approved.
    old = {key: value for key, value in snapshot.items() if key != 'html'}
    target, body = mail_send._outbound('microsoft', 'me@example.test', old)
    assert body['message']['body'] == {'contentType': 'Text', 'content': 'Plan *fett*'}
    raw = base64.urlsafe_b64decode(mail_send._outbound('google', 'me@example.test', old)[1]['raw'])
    assert BytesParser(policy=policy.default).parsebytes(raw).get_content_type() == 'text/plain'
