"""Synthetic consent, identity, selection and revocation checks."""

import asyncio
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from test_calendar_import_scope import setup_calendar
from test_assistant_credentials import database
from myai.base.database import CalendarAccount, CalendarCal
from myai import calendar_connectors as read, calendar_write_access as write


@pytest.fixture
def client(setup_calendar, monkeypatch):
    monkeypatch.setattr(write, '_logins', {})

    async def catalog(owner, account_id):
        with read.SessionLocal() as db:
            account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner).one()
            return {'remote-selected': {'accessRole': 'owner', 'canEdit': True}}, read._account_revision(account)

    monkeypatch.setattr(read, '_selection_catalog', catalog)
    for p in ('GOOGLE', 'MICROSOFT'):
        monkeypatch.setenv(p + '_CALENDAR_OAUTH_CLIENT_ID', 'synthetic-client')
    app = FastAPI()

    @app.get('/start/{calendar}')
    def start(calendar: str, request: Request):
        return write.authorize('alice', calendar, request)

    @app.get('/api/myai/calendar/write/oauth/{provider}/callback')
    async def callback(provider: str, request: Request, code: str = '', state: str = '', error: str = ''):
        return await write.callback(provider, owner='alice', request=request, code=code, state=state, error=error)

    with TestClient(
        app,
        base_url='http://127.0.0.1:8765',
        follow_redirects=False,
        headers={'Cookie': 'odysseus_session=synthetic-session'},
    ) as c:
        yield c


def selected(provider='google', subject='subject'):
    account = 'oauth-' + hashlib.sha256(json.dumps(['alice', provider, subject]).encode()).hexdigest()
    with read.SessionLocal() as db:
        db.add(
            CalendarAccount(
                id=account,
                owner='alice',
                provider=provider,
                label='Synthetic account',
                enabled=True,
                oauth_access_token='read-token',
                oauth_refresh_token='read-refresh',
            )
        )
        db.add(
            CalendarCal(
                id='selected',
                owner='alice',
                name='Selected',
                source=provider,
                account_id=account,
                remote_id='remote-selected',
                read_only=True,
            )
        )
        db.commit()
    return account


def flow(client, monkeypatch, provider='google', subject='subject', grant=True):
    start = client.get('/start/selected')
    assert start.status_code == 307
    query = parse_qs(urlsplit(start.headers['location']).query)
    assert query['code_challenge_method'] == ['S256']
    assert query['scope'][0] == write.SCOPES[provider]

    class TokenClient:
        def __init__(self, provider, *, tenant):
            pass

        async def post(self, url, *, data):
            return httpx.Response(
                200,
                json={
                    'access_token': 'write-token',
                    'refresh_token': 'write-refresh',
                    'expires_in': 3600,
                    'scope': query['scope'][0] if grant else 'openid',
                },
                request=httpx.Request('POST', url),
            )

        async def identity(self, token):
            return httpx.Response(200, json={'id': subject}, request=httpx.Request('GET', 'https://example.test'))

    monkeypatch.setattr(write, 'CalendarTokenClient', TokenClient)
    result = client.get(query['redirect_uri'][0], params={'code': 'code', 'state': query['state'][0]})
    return query, result


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_consent_binds_account_and_selected_calendar(client, monkeypatch, setup_calendar, provider):
    account = selected(provider)
    _, result = flow(client, monkeypatch, provider)
    assert 'myai_calendar_write=connected' in result.headers['location']
    assert write.list_targets('alice') == [
        {'calendar_id': 'selected', 'account_id': account, 'provider': provider, 'name': 'Selected', 'authorized': True}
    ]
    access = asyncio.run(write.write_access('alice', 'selected'))
    assert access['remote_id'] == 'remote-selected' and access['token'] == 'write-token'
    assert asyncio.run(write.write_access('bob', 'selected')) is None
    assert asyncio.run(write.write_access('alice', 'selected', 'wrong')) is None
    with read.SessionLocal() as db:
        assert write.assert_current(db, 'alice', 'selected', access['version'], access['token'])
        read_account = db.query(CalendarAccount).filter_by(id=account).one()
        assert read_account.oauth_access_token == 'read-token'
    with setup_calendar.connect() as conn:
        raw = conn.execute(
            text("SELECT oauth_access_token FROM calendar_accounts WHERE id LIKE 'write-%'")
        ).scalar_one()
        assert raw.startswith('enc:') and 'write-token' not in raw
    assert write.revoke('alice', 'selected')
    assert asyncio.run(write.write_access('alice', 'selected', access['version'])) is None
    with read.SessionLocal() as db:
        assert db.query(CalendarAccount).filter_by(id=account).one().oauth_access_token == 'read-token'


def test_wrong_identity_scope_and_replay(client, monkeypatch):
    selected()
    _, result = flow(client, monkeypatch, subject='other')
    assert 'wrong_account' in result.headers['location']
    assert not write.list_targets('alice')[0]['authorized']
    query, result = flow(client, monkeypatch, grant=False)
    assert 'token_exchange_failed' in result.headers['location']
    result = client.get(query['redirect_uri'][0], params={'code': 'code', 'state': query['state'][0]})
    assert 'invalid_state' in result.headers['location']


def test_deselection_and_disconnect_invalidate_saved_capability(client, monkeypatch):
    account = selected()
    flow(client, monkeypatch)
    access = asyncio.run(write.write_access('alice', 'selected'))
    with read.SessionLocal() as db:
        db.query(CalendarCal).filter_by(id='selected').delete()
        db.commit()
    assert asyncio.run(write.write_access('alice', 'selected', access['version'])) is None
    with read.SessionLocal() as db:
        db.query(CalendarAccount).filter_by(id=account).delete()
        db.commit()
    assert write.list_targets('alice') == []


def test_revocation_cancels_inflight_consent(client):
    selected()
    start = client.get('/start/selected')
    query = parse_qs(urlsplit(start.headers['location']).query)
    assert not write.revoke('alice', 'selected')
    result = client.get(query['redirect_uri'][0], params={'code': 'code', 'state': query['state'][0]})
    assert 'invalid_state' in result.headers['location']


def test_state_is_session_bound_and_no_exchange_on_failure(client, monkeypatch):
    selected()
    start = client.get('/start/selected')
    query = parse_qs(urlsplit(start.headers['location']).query)

    class NoNetwork:
        def __init__(self, *args, **kwargs):
            raise AssertionError('unexpected provider access')

    monkeypatch.setattr(write, 'CalendarTokenClient', NoNetwork)
    result = client.get(
        query['redirect_uri'][0],
        headers={'Cookie': 'odysseus_session=other'},
        params={'code': 'code', 'state': query['state'][0]},
    )
    assert 'invalid_state' in result.headers['location']
    result = client.get(query['redirect_uri'][0], params={'code': 'code', 'state': 'bad'})
    assert 'invalid_state' in result.headers['location']


def test_refresh_rechecks_revocation_after_network(client, monkeypatch):
    selected()
    flow(client, monkeypatch)
    with read.SessionLocal() as db:
        row = db.query(CalendarAccount).filter(CalendarAccount.id.startswith('write-')).one()
        row.oauth_token_expiry = '0'
        db.commit()

    class Refresh:
        def __init__(self, *args, **kwargs):
            pass

        async def post(self, url, *, data):
            assert data['refresh_token'] == 'write-refresh'
            write.revoke('alice', 'selected')
            return httpx.Response(
                200, json={'access_token': 'new-token', 'expires_in': 3600}, request=httpx.Request('POST', url)
            )

    monkeypatch.setattr(write, 'CalendarTokenClient', Refresh)
    assert asyncio.run(write.write_access('alice', 'selected')) is None
    assert not write.list_targets('alice')[0]['authorized']


def test_transactional_cleanup_drops_only_removed_target(client, monkeypatch):
    account = selected()
    flow(client, monkeypatch)
    with read.SessionLocal() as db:
        write.revoke_targets(db, 'alice', account_id=account, selected_ids={'selected'})
        db.commit()
    assert write.list_targets('alice')[0]['authorized']
    with read.SessionLocal() as db:
        write.revoke_targets(db, 'alice', account_id=account, selected_ids=set())
        db.commit()
    assert not write.list_targets('alice')[0]['authorized']


def test_selection_removed_during_consent_is_not_restored(client, monkeypatch):
    selected()
    start = client.get('/start/selected')
    query = parse_qs(urlsplit(start.headers['location']).query)

    class TokenClient:
        def __init__(self, *args, **kwargs):
            pass

        async def post(self, url, *, data):
            with read.SessionLocal() as db:
                db.query(CalendarCal).filter_by(id='selected').delete()
                db.commit()
            return httpx.Response(
                200,
                json={
                    'access_token': 'write-token',
                    'refresh_token': 'write-refresh',
                    'expires_in': 3600,
                    'scope': query['scope'][0],
                },
                request=httpx.Request('POST', url),
            )

        async def identity(self, token):
            return httpx.Response(200, json={'id': 'subject'}, request=httpx.Request('GET', 'https://example.test'))

    monkeypatch.setattr(write, 'CalendarTokenClient', TokenClient)
    result = client.get(query['redirect_uri'][0], params={'code': 'code', 'state': query['state'][0]})
    assert 'invalid_state' in result.headers['location']
    with read.SessionLocal() as db:
        assert db.query(CalendarAccount).filter(CalendarAccount.id.startswith('write-')).count() == 0


@pytest.mark.parametrize('provider,remote', [('google', {'accessRole': 'reader'}), ('microsoft', {'canEdit': False})])
def test_read_only_remote_target_never_receives_grant(client, monkeypatch, provider, remote):
    selected(provider)

    async def catalog(owner, account_id):
        with read.SessionLocal() as db:
            account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner).one()
            return {'remote-selected': remote}, read._account_revision(account)

    monkeypatch.setattr(read, '_selection_catalog', catalog)
    _, result = flow(client, monkeypatch, provider)
    assert 'calendar_not_writable' in result.headers['location']
    assert not write.list_targets('alice')[0]['authorized']


def test_android_does_not_expose_or_use_desktop_grant(client, monkeypatch):
    selected()
    flow(client, monkeypatch)
    assert asyncio.run(write.write_access('alice', 'selected'))
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert write.list_targets('alice') == []
    assert asyncio.run(write.write_access('alice', 'selected')) is None
    assert client.get('/start/selected').status_code == 409


def test_account_change_during_catalog_invalidates_consent(client, monkeypatch):
    selected()

    async def catalog(owner, account_id):
        with read.SessionLocal() as db:
            account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner).one()
            revision = read._account_revision(account)
            account.label = 'changed'
            account.oauth_access_token = 'changed-read-token'
            db.commit()
            return {'remote-selected': {'accessRole': 'writer'}}, revision

    monkeypatch.setattr(read, '_selection_catalog', catalog)
    _, result = flow(client, monkeypatch)
    assert 'invalid_state' in result.headers['location']
    assert not write.list_targets('alice')[0]['authorized']
