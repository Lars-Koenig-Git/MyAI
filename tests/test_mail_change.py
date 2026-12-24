"""Archivieren, Löschen, Markieren (M4e) on synthetic providers; no network, no real mailbox."""

import hashlib
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_mail_imap import client, connect, server  # noqa: F401  shared IMAP fixtures
from myai.base.database import EmailAccount, PendingExternalAction  # noqa: E402
from myai import assistant, mail_accounts, mail_change, mail_imap, mail_send, mail_send_approval  # noqa: E402
from myai.base import secret_storage  # noqa: E402

MODIFY_SCOPE = {'google': 'https://www.googleapis.com/auth/gmail.modify', 'microsoft': 'User.Read Mail.ReadWrite'}


@pytest.fixture
def oauth(monkeypatch, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'mail.sqlite3'))
    sessions = sessionmaker(bind=engine)
    EmailAccount.__table__.create(engine)
    PendingExternalAction.__table__.create(engine)
    ids = {}
    for provider in ('google', 'microsoft'):
        account = 'mail-' + hashlib.sha256(json.dumps(['alice', provider, provider + '-subject']).encode()).hexdigest()
        ids[provider] = account
        monkeypatch.setenv(provider.upper() + '_MAIL_OAUTH_CLIENT_ID', 'test-' + provider)
        with sessions.begin() as db:
            db.add(EmailAccount(id=account, owner='alice', name=provider, enabled=True, oauth_provider=provider))
    for module in (mail_accounts, mail_send, mail_send_approval, mail_change):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(mail_accounts, '_logins', {})
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.setenv('APP_PORT', '8765')
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    calls = []
    state = {'scope': MODIFY_SCOPE, 'labels': ['INBOX', 'UNREAD'], 'folder': 'inbox-id'}

    async def request(client, method, url, **kwargs):
        provider = 'google' if 'google' in url else 'microsoft'
        source = httpx.Request(method, url)
        if url == client.endpoint:
            return httpx.Response(
                200,
                request=source,
                json={
                    'access_token': 'change-key',
                    'refresh_token': 'change-refresh',
                    'expires_in': 3600,
                    'scope': state['scope'][provider],
                },
            )
        if url == client.identity_endpoint:
            return httpx.Response(200, request=source, json={'id': provider + '-subject', 'email': 'me@example.test'})
        assert kwargs['headers']['Authorization'] == 'Bearer change-key'
        calls.append((method, url, kwargs.get('json'), kwargs['headers'].get('Prefer')))
        if url.endswith('/move'):
            return httpx.Response(201, request=source, json={'id': 'same-immutable-id'})
        if url.endswith('format=minimal'):
            return httpx.Response(200, request=source, json={'id': 'm1', 'labelIds': state['labels']})
        if url.endswith('parentFolderId'):
            return httpx.Response(200, request=source, json={'parentFolderId': state['folder']})
        if '/mailFolders/' in url:
            return httpx.Response(200, request=source, json={'id': url.split('/mailFolders/')[1].split('?')[0] + '-id'})
        return httpx.Response(200, request=source, json={'id': 'm1'})

    monkeypatch.setattr(mail_change.CalendarTokenClient, '_request', request)
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(
        get_username_for_token=lambda token: 'alice' if token == 'synthetic-cookie' else None
    )
    for router in (mail_accounts.router, mail_send.router, mail_change.router):
        app.include_router(router)
    app.dependency_overrides[assistant._owner] = lambda: 'alice'
    app.dependency_overrides[mail_accounts._owner] = lambda: 'alice'
    with TestClient(app, base_url='http://127.0.0.1:8765') as test_client:
        test_client.cookies.set('odysseus_session', 'synthetic-cookie')
        yield test_client, ids, calls, state
    engine.dispose()


def allow(client, account):
    started = client.post(f'/api/myai/mail/accounts/{account}/modify-access')
    assert started.status_code == 200, started.text
    params = parse_qs(urlsplit(started.json()['authorization_url']).query)
    assert 'modify' in params['scope'][0].lower() or 'readwrite' in params['scope'][0].lower()
    assert 'send' not in params['scope'][0].lower()
    path = urlsplit(params['redirect_uri'][0]).path
    done = client.get(path, params={'state': params['state'][0], 'code': 'c'}, follow_redirects=False)
    return done.headers['location']


def change(client, account, action, message_id='m1', origin=None):
    body = {'message_id': message_id, 'action': action, **({'origin': origin} if origin else {})}
    return client.post(f'/api/myai/mail/accounts/{account}/messages/change', json=body)


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_changes_need_their_own_permission(oauth, provider):
    client, ids, calls, _ = oauth
    account = ids[provider]
    refused = change(client, account, 'archive')
    assert refused.status_code == 409 and 'Aufräumen' in refused.json()['detail'] and calls == []
    assert 'mail_modify_connected=1' in allow(client, account)
    [listed] = [row for row in client.get('/api/myai/mail/accounts').json()['accounts'] if row['id'] == account]
    assert listed['modify_enabled'] and not listed['send_enabled']  # changing is not sending
    moved = 'm1' if provider == 'google' else 'same-immutable-id'
    assert change(client, account, 'archive').json() == {
        'message_id': moved,
        'action': 'archive',
        'changed': True,
        'undo': {'message_id': moved, 'origin': 'inbox' if provider == 'google' else 'inbox-id'},
    }
    assert client.delete(f'/api/myai/mail/accounts/{account}/modify-access').json() == {'modify_enabled': False}
    assert change(client, account, 'delete').status_code == 409


def test_a_login_without_the_change_scope_grants_nothing(oauth):
    client, ids, calls, state = oauth
    state['scope'] = {'google': 'https://www.googleapis.com/auth/gmail.readonly', 'microsoft': 'Mail.Read'}
    assert 'mail_error=1' in allow(client, ids['google'])
    assert change(client, ids['google'], 'read').status_code == 409


def test_gmail_and_outlook_calls_and_undo_goes_back_where_it_was(oauth):
    client, ids, calls, state = oauth
    for provider in ('google', 'microsoft'):
        allow(client, ids[provider])
    gmail = ids['google']
    undo = change(client, gmail, 'archive').json()['undo']
    assert undo == {'message_id': 'm1', 'origin': 'inbox'}
    change(client, gmail, 'restore', origin=undo['origin'])
    assert change(client, gmail, 'delete').json()['undo']['origin'] == 'trash'
    change(client, gmail, 'restore', origin='trash')
    change(client, gmail, 'read')
    change(client, gmail, 'unread')
    state['labels'] = ['SENT']  # a sent mail is not in the inbox: archiving does nothing
    assert change(client, gmail, 'archive').json() == {
        'message_id': 'm1',
        'action': 'archive',
        'changed': False,
        'undo': None,
    }
    assert change(client, gmail, 'restore', origin='spam').status_code == 422
    sent = [
        (method, url.rsplit('/', 1)[-1], body) for method, url, body, _ in calls if 'google' in url and method == 'POST'
    ]
    assert sent == [
        ('POST', 'modify', {'removeLabelIds': ['INBOX']}),
        ('POST', 'modify', {'addLabelIds': ['INBOX']}),
        ('POST', 'trash', None),
        ('POST', 'untrash', None),
        ('POST', 'modify', {'removeLabelIds': ['UNREAD']}),
        ('POST', 'modify', {'addLabelIds': ['UNREAD']}),
    ]
    outlook = ids['microsoft']
    state['folder'] = 'sentitems-id'  # deleted from Sent: undo goes back to Sent, not the inbox
    undo = change(client, outlook, 'delete').json()['undo']
    assert undo == {'message_id': 'same-immutable-id', 'origin': 'sentitems-id'}
    change(client, outlook, 'restore', 'same-immutable-id', origin=undo['origin'])
    change(client, outlook, 'read')
    state['folder'] = 'archive-id'
    assert change(client, outlook, 'archive').json()['changed'] is False
    graph = [(method, url.rsplit('/', 1)[-1], body, prefer) for method, url, body, prefer in calls if 'graph' in url]
    assert [entry[:3] for entry in graph if entry[0] != 'GET'] == [
        ('POST', 'move', {'destinationId': 'deleteditems'}),
        ('POST', 'move', {'destinationId': 'sentitems-id'}),
        ('PATCH', 'm1', {'isRead': True}),
    ]
    assert all('ImmutableId' in prefer for *_, prefer in graph)
    assert change(client, gmail, 'archive', message_id='../x').status_code == 422


def test_imap_archive_delete_restore_and_flags(client, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mail_change, 'SessionLocal', client.sessions)
    client.app.include_router(mail_change.router)
    account = connect(client).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    inbox = lambda: [row['subject'] for row in client.get(base + '/messages').json()['messages']]  # noqa: E731
    assert change(client, account, 'read', 'x').status_code == 409  # U5 E: "Aufräumen" not ticked yet
    assert client.post(base + '/modify-access').json() == {'modify_enabled': True}
    newest = client.get(base + '/messages', params={'limit': 1}).json()['messages'][0]
    assert change(client, account, 'read', newest['id']).json()['message_id'] == newest['id']
    assert server['folders']['INBOX'][1]['seen']
    change(client, account, 'unread', newest['id'])
    assert not server['folders']['INBOX'][1]['seen']
    archived = change(client, account, 'archive', newest['id']).json()
    assert inbox() == ['Rechnung Dezember'] and len(server['folders']['Archiv']) == 1
    undo = archived['undo']
    assert undo['origin'] == 'INBOX'.encode().hex()
    back = change(client, account, 'restore', undo['message_id'], origin=undo['origin']).json()
    assert sorted(inbox()) == ['Projektplan', 'Rechnung Dezember'] and back['changed']
    # Without MOVE but with UIDPLUS: copy, mark deleted, remove only that one.
    server['abilities'] = ['UIDPLUS']
    deleted = change(client, account, 'delete', back['message_id']).json()
    assert len(server['folders']['Papierkorb']) == 1 and inbox() == ['Rechnung Dezember']
    # Already in the trash: nothing happens and nothing to undo.
    again = change(client, account, 'delete', deleted['undo']['message_id']).json()
    assert again['changed'] is False and again['undo'] is None
    # Without UIDPLUS the original stays only marked; nothing is removed for good.
    server['abilities'] = []
    first = client.get(base + '/messages').json()['messages'][0]['id']
    change(client, account, 'delete', first)
    assert server['folders']['INBOX'][0].get('deleted') and not server['folders']['INBOX'][0].get('gone')
    assert inbox() == []  # hidden like in other mail programs
    server['special'].pop('Archiv')
    server['folders'].pop('Archiv')
    server['folders']['INBOX'].append({'raw': server['folders']['Papierkorb'][0]['raw'], 'seen': True})
    last = client.get(base + '/messages', params={'limit': 1}).json()['messages'][0]['id']
    assert change(client, account, 'archive', last).status_code == 409


def test_a_customers_archive_subfolder_is_not_the_archive():
    class Conn:
        def list(self):
            return 'OK', [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "Kunden/Archiv"']

    assert mail_imap.folder(Conn(), 'archive') is None
