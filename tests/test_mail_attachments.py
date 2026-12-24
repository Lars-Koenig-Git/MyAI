"""Synthetic managed-mail attachment tests; no account or network access."""

import base64
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from myai import mail_accounts, mail_attachments as attachments


@pytest.fixture
def setup(monkeypatch):
    state = {'provider': 'google', 'owner': 'alice', 'calls': [], 'size': 3, 'next': False}

    async def token(owner, account):
        if owner != 'alice' or account != 'allowed':
            raise HTTPException(404, 'Mailkonto nicht gefunden')
        return state['provider'], 'synthetic-token'

    async def bounded(url, headers):
        state['calls'].append(url)
        assert headers['Authorization'] == 'Bearer synthetic-token'
        if 'gmail.googleapis.com' in url:
            if '/attachments/' in url:
                return {'size': state['size'], 'data': 'YWJj'}
            return {
                'payload': {
                    'parts': [
                        {'filename': '../brief.txt', 'body': {'size': state['size'], 'attachmentId': 'attach/1'}},
                        {'filename': 'inline.txt', 'body': {'size': 3, 'data': 'eHl6'}},
                        {'filename': '', 'body': {'size': 3, 'data': 'bWFp'}},
                    ]
                }
            }
        assert url.startswith('https://graph.microsoft.com/v1.0/me/messages/')
        return {'@odata.type': '#microsoft.graph.fileAttachment', 'size': state['size'], 'contentBytes': 'YWJj'}

    async def graph(access, message_id, suffix, params=None, *, download=False):
        if download:
            return await bounded(
                'https://graph.microsoft.com/v1.0/me/messages/' + message_id + '/attachments' + suffix,
                {'Authorization': 'Bearer ' + access},
            )
        return {
            'value': [
                {
                    '@odata.type': '#microsoft.graph.fileAttachment',
                    'id': 'abc/=',
                    'name': '../brief.txt',
                    'size': state['size'],
                },
                {'@odata.type': '#microsoft.graph.referenceAttachment', 'id': 'external', 'name': 'link', 'size': 1},
            ],
            **({'@odata.nextLink': 'https://evil.invalid'} if state['next'] else {}),
        }

    monkeypatch.setattr(mail_accounts, '_mail_token', token)
    monkeypatch.setattr(attachments, '_bounded_get', bounded)
    monkeypatch.setattr(attachments, '_graph_get', graph)
    app = FastAPI()
    app.include_router(attachments.router)
    app.dependency_overrides[mail_accounts._owner] = lambda: state['owner']
    with TestClient(app) as client:
        yield client, state


def get(client, download=False, **params):
    return client.get(
        '/api/myai/mail/accounts/allowed/messages/attachments' + ('/download' if download else ''),
        params={'message_id': 'msg/1', **params},
    )


@pytest.mark.parametrize('provider,key', [('google', '0.0'), ('microsoft', 'abc/=')])
def test_listing_and_explicit_download(setup, provider, key):
    client, state = setup
    state['provider'] = provider
    listing = get(client)
    assert listing.status_code == 200
    assert listing.headers['cache-control'] == 'no-store'
    row = listing.json()['attachments'][0]
    assert row == {'id': key, 'name': 'brief.txt', 'size': 3, 'inline': False, 'downloadable': True}
    assert len(state['calls']) == (1 if provider == 'google' else 0)
    result = get(client, True, attachment_id=key)
    assert result.status_code == 200 and result.content == b'abc'
    assert result.headers['content-type'] == 'application/octet-stream'
    assert result.headers['content-disposition'].startswith('attachment;')
    assert result.headers['x-content-type-options'] == 'nosniff'
    assert state['calls'][-1].endswith('attach%2F1' if provider == 'google' else 'abc%2F%3D')


def test_gmail_inline_bytes_and_unknown_attachment(setup):
    client, _ = setup
    assert get(client, True, attachment_id='0.1').content == b'xyz'
    assert get(client, True, attachment_id='0.9').status_code == 404
    assert get(client, True, attachment_id='../evil').status_code == 422


@pytest.mark.parametrize('provider,key', [('google', '0.0'), ('microsoft', 'abc/=')])
def test_owner_size_and_message_binding(setup, provider, key):
    client, state = setup
    state['provider'] = provider
    state['owner'] = 'bob'
    assert get(client).status_code == 404
    state['owner'] = 'alice'
    state['size'] = attachments.MAX_ATTACHMENT_BYTES + 1
    assert get(client).json()['attachments'][0]['downloadable'] is False
    assert get(client, True, attachment_id=key).status_code == 413
    assert get(client, True, message_id='../evil', attachment_id=key).status_code == 422


def test_graph_references_and_untrusted_continuations_are_never_followed(setup):
    client, state = setup
    state['provider'] = 'microsoft'
    assert get(client, True, attachment_id='external').status_code == 404
    state['next'] = True
    assert get(client).status_code == 502
    assert state['calls'] == []


def test_decode_limits_and_corruption():
    large = b'x' * (10 * 1024 * 1024)
    encoded = base64.b64encode(large).decode()
    assert attachments._decode(encoded, len(large)) == large
    with pytest.raises(ValueError):
        attachments._decode(encoded, len(large) - 1)
    with pytest.raises(ValueError):
        attachments._decode('***', 1)


def test_stream_transport_caps_and_rejects_redirects(monkeypatch):
    import asyncio
    from contextlib import contextmanager
    import httpx

    state = {'status': 200, 'body': b'{"ok":true}'}

    @contextmanager
    def network(url, *, public_only):
        assert public_only and url.startswith('https://gmail.googleapis.com/')
        yield

    class Stream:
        status_code = 200

        async def __aenter__(self):
            self.status_code = state['status']
            return self

        async def __aexit__(self, *args):
            pass

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    'error',
                    request=httpx.Request('GET', 'https://gmail.googleapis.com/'),
                    response=httpx.Response(self.status_code),
                )

        async def aiter_bytes(self):
            yield state['body']

    class Client:
        def __init__(self, **kwargs):
            assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def stream(self, method, url, *, headers):
            assert method == 'GET'
            return Stream()

    monkeypatch.setattr(attachments, 'network_access', network)
    monkeypatch.setattr(attachments.httpx, 'AsyncClient', Client)
    url = 'https://gmail.googleapis.com/gmail/v1/users/me/messages/m'
    assert asyncio.run(attachments._bounded_get(url, {})) == {'ok': True}
    state['status'] = 302
    with pytest.raises(ValueError):
        asyncio.run(attachments._bounded_get(url, {}))
    state.update(status=200, body=b'x' * (attachments._MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError):
        asyncio.run(attachments._bounded_get(url, {}))
