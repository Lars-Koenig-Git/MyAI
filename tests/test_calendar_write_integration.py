"""Owner-bound calendar write previews using synthetic provider responses only."""

import hashlib
import json
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

# This import installs the repository's synthetic database/key fixture and path.
from test_assistant_credentials import database
from test_calendar_import_scope import setup_calendar
from myai.base.database import CalendarAccount, CalendarCal, CalendarEvent, PendingExternalAction
from myai import assistant, calendar_write as write, calendar_write_access as access

BASE = '/api/myai/calendar/write'
EVENT = {'summary': 'New appointment', 'dtstart': '2026-12-01T10:00:00Z', 'dtend': '2026-12-01T11:00:00Z'}


@pytest.fixture
def app_client(setup_calendar, monkeypatch):
    PendingExternalAction.__table__.create(setup_calendar, checkfirst=True)
    monkeypatch.setattr(write, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(access, '_logins', {})

    def no_network(*args, **kwargs):
        raise AssertionError('unexpected network connection')

    monkeypatch.setattr('socket.socket.connect', no_network)

    async def catalog(owner, account_id):
        with assistant.SessionLocal() as db:
            account = db.query(CalendarAccount).filter_by(owner=owner, id=account_id).one()
            revision = access.read._account_revision(account)
        return {'remote-calendar': {'accessRole': 'owner', 'canEdit': True}}, revision

    monkeypatch.setattr(access.read, '_selection_catalog', catalog)
    for provider in ('GOOGLE', 'MICROSOFT'):
        monkeypatch.setenv(provider + '_CALENDAR_OAUTH_CLIENT_ID', 'synthetic-client')

    async def refreshed(*args):
        return {'ok': True}

    monkeypatch.setattr(write, 'sync_account', refreshed)
    app = FastAPI()

    @app.middleware('http')
    async def user_cookie(request: Request, call_next):
        request.state.current_user = {'alice-session': 'alice', 'bob-session': 'bob'}.get(
            request.cookies.get('odysseus_session')
        )
        return await call_next(request)

    app.include_router(write.router)
    with TestClient(
        app, base_url='http://127.0.0.1:8765', follow_redirects=False, cookies={'odysseus_session': 'alice-session'}
    ) as client:
        yield client


def grant(client, monkeypatch, provider='google'):
    subject = 'synthetic-subject'
    account = 'oauth-' + hashlib.sha256(json.dumps(['alice', provider, subject]).encode()).hexdigest()
    calendar = provider + '-calendar'
    with assistant.SessionLocal() as db:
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
                id=calendar,
                owner='alice',
                name='Selected',
                source=provider,
                account_id=account,
                remote_id='remote-calendar',
                read_only=True,
            )
        )
        db.add(
            CalendarEvent(
                uid=provider + '-event',
                calendar_id=calendar,
                summary='Old appointment',
                dtstart=datetime(2026, 12, 1, 10),
                dtend=datetime(2026, 12, 1, 11),
                origin=provider,
                remote_id='remote-event',
            )
        )
        db.commit()
    start = client.get(f'{BASE}/targets/{calendar}/authorize')
    assert start.status_code == 307
    query = parse_qs(urlsplit(start.headers['location']).query)
    assert query['scope'][0] == access.SCOPES[provider]

    class TokenClient:
        def __init__(self, *args, **kwargs):
            pass

        async def post(self, url, *, data):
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
            return httpx.Response(200, json={'id': subject}, request=httpx.Request('GET', 'https://example.test'))

    monkeypatch.setattr(access, 'CalendarTokenClient', TokenClient)
    result = client.get(query['redirect_uri'][0], params={'code': 'synthetic-code', 'state': query['state'][0]})
    assert 'myai_calendar_write=connected' in result.headers['location']
    return calendar


class Provider:
    def __init__(self):
        self.calls = []
        self.etag = '"v1"'
        self.guests = False
        self.timeout = False

    def client(self, provider):
        outer = self

        class Client:
            async def get(self, token, calendar, event):
                outer.calls.append(('GET', provider, token, calendar, event))
                body = {
                    'id': event,
                    'etag': outer.etag,
                    'eventType': 'default',
                    'status': 'confirmed',
                    'organizer': {'self': True},
                    'attendees': [{'email': 'guest@example.test'}] if outer.guests else [],
                    'summary': 'Old appointment',
                    'start': {'dateTime': '2026-12-01T10:00:00Z'},
                    'end': {'dateTime': '2026-12-01T11:00:00Z'},
                }
                return httpx.Response(
                    200,
                    json=body,
                    headers={'etag': outer.etag},
                    request=httpx.Request('GET', 'https://example.test/event'),
                )

            async def create(self, token, calendar, approval, event):
                outer.calls.append(('POST', provider, token, calendar, approval, event))
                if outer.timeout:
                    raise httpx.ReadTimeout('synthetic timeout')
                result_id = approval if provider == 'google' else 'created'
                return httpx.Response(201, json={'id': result_id})

            async def update(self, token, calendar, event_id, etag, event):
                outer.calls.append(('PATCH', provider, token, calendar, event_id, etag, event))
                return httpx.Response(200, json={'id': event_id})

            async def delete(self, token, calendar, event_id, etag):
                outer.calls.append(('DELETE', provider, token, calendar, event_id, etag))
                return httpx.Response(204)

        return Client()


def stage(client, calendar, action='create'):
    body = {'action': action}
    if action != 'create':
        body['uid'] = 'google-event'
    if action != 'delete':
        body['event'] = EVENT
    response = client.post(f'{BASE}/targets/{calendar}/previews', json=body)
    assert response.status_code == 201, response.text
    return response.json()


def confirm(client, preview, digest=None):
    return client.post(f"{BASE}/previews/{preview['id']}/confirm", json={'digest': digest or preview['digest']})


def test_consent_ownership_preview_and_digest(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch)
    provider = Provider()
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    assert app_client.get(f'{BASE}/targets').json()['targets'][0]['authorized']
    assert app_client.get(f'{BASE}/targets', cookies={'odysseus_session': 'bob-session'}).json() == {'targets': []}
    preview = stage(app_client, calendar)
    assert preview['status'] == 'pending' and len(preview['digest']) == 64
    assert provider.calls == []
    assert (
        app_client.get(f"{BASE}/previews/{preview['id']}", cookies={'odysseus_session': 'bob-session'}).status_code
        == 404
    )
    assert confirm(app_client, preview, '0' * 64).status_code == 409
    assert provider.calls == []
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert [call[0] for call in provider.calls] == ['POST']
    with assistant.SessionLocal() as db:
        assert db.query(CalendarAccount).filter_by(id='acct').one().oauth_access_token == 'dummy-access'


@pytest.mark.parametrize('action,method', [('update', 'PATCH'), ('delete', 'DELETE')])
def test_google_conditional_writes_and_stale_read(app_client, monkeypatch, action, method):
    calendar = grant(app_client, monkeypatch)
    provider = Provider()
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    preview = stage(app_client, calendar, action)
    assert [c[0] for c in provider.calls] == ['GET']
    provider.etag = '"v2"'
    assert confirm(app_client, preview).status_code == 409
    assert [c[0] for c in provider.calls] == ['GET', 'GET']
    provider.etag = '"v1"'
    result = confirm(app_client, preview)
    assert result.json()['status'] == 'accepted'
    assert provider.calls[-1][:6] == (method, 'google', 'write-token', 'remote-calendar', 'remote-event', '"v1"')
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert sum(c[0] == method for c in provider.calls) == 1


def test_guest_event_rejected_before_mutation(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch)
    provider = Provider()
    provider.guests = True
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    response = app_client.post(f'{BASE}/targets/{calendar}/previews', json={'action': 'delete', 'uid': 'google-event'})
    assert response.status_code == 422
    assert [c[0] for c in provider.calls] == ['GET']


def test_microsoft_create_and_ambiguous_result_never_replayed(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch, 'microsoft')
    provider = Provider()
    provider.timeout = True
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    preview = stage(app_client, calendar)
    assert confirm(app_client, preview).json()['status'] == 'unknown'
    assert app_client.get(f"{BASE}/previews/{preview['id']}").json()['status'] == 'unknown'
    write.recover_interrupted()
    assert confirm(app_client, preview).json()['status'] == 'unknown'
    assert [c[0] for c in provider.calls] == ['POST']
    assert provider.calls[0][1:4] == ('microsoft', 'write-token', 'remote-calendar')


def test_revocation_after_observation_fails_closed(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch)
    provider = Provider()
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    preview = stage(app_client, calendar, 'delete')
    original = provider.client

    def revoking_client(provider_name):
        client = original(provider_name)
        get = client.get

        async def revoke_after_get(*args):
            response = await get(*args)
            access.revoke('alice', calendar)
            return response

        client.get = revoke_after_get
        return client

    monkeypatch.setattr(write, 'CalendarWriteClient', revoking_client)
    assert confirm(app_client, preview).status_code == 409
    assert [c[0] for c in provider.calls] == ['GET', 'GET']
    assert app_client.get(f"{BASE}/previews/{preview['id']}").json()['status'] == 'pending'
    assert (
        app_client.post(f'{BASE}/targets/{calendar}/previews', json={'action': 'create', 'event': EVENT}).status_code
        == 403
    )


def test_microsoft_create_succeeds_once(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch, 'microsoft')
    provider = Provider()
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    preview = stage(app_client, calendar)
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert [c[0] for c in provider.calls] == ['POST']
    assert provider.calls[0][1:4] == ('microsoft', 'write-token', 'remote-calendar')


def test_confirmed_write_finishes_before_revocation_can_succeed(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch)
    account = app_client.get(f'{BASE}/targets').json()['targets'][0]['account_id']
    provider = Provider()

    def active_client(provider_name):
        client = provider.client(provider_name)
        create = client.create

        async def before_provider_write(*args):
            with pytest.raises(HTTPException, match='Kalenderänderung läuft') as revoke_error:
                access.revoke('alice', calendar)
            assert revoke_error.value.status_code == 409
            with pytest.raises(HTTPException, match='Kalenderänderung läuft') as remove_error:
                await access.read.save_calendar_selection('alice', account, [])
            assert remove_error.value.status_code == 409
            with pytest.raises(HTTPException, match='Kalenderänderung läuft') as disconnect_error:
                await access.read.delete_account('alice', account)
            assert disconnect_error.value.status_code == 409
            return await create(*args)

        client.create = before_provider_write
        return client

    monkeypatch.setattr(write, 'CalendarWriteClient', active_client)
    preview = stage(app_client, calendar)
    assert confirm(app_client, preview).json()['status'] == 'accepted'
    assert app_client.delete(f'{BASE}/targets/{calendar}').json() is True
    assert len(provider.calls) == 1


def test_interrupted_write_recovers_unknown_without_replay(app_client, monkeypatch):
    calendar = grant(app_client, monkeypatch)
    provider = Provider()
    monkeypatch.setattr(write, 'CalendarWriteClient', provider.client)
    preview = stage(app_client, calendar)
    with assistant.SessionLocal.begin() as db:
        db.query(PendingExternalAction).filter_by(id=preview['id']).update({'status': 'executing'})
    write.recover_interrupted()
    assert app_client.get(f"{BASE}/previews/{preview['id']}").json()['status'] == 'unknown'
    assert confirm(app_client, preview).json()['status'] == 'unknown'
    assert provider.calls == []
