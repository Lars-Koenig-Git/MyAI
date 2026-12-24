"""Approval and provider encoding for synthetic outbound attachments."""

import base64
import hashlib
import json
from email import policy
from email.parser import BytesParser

import pytest
import test_assistant_credentials  # prepare the synthetic import settings
from myai.base.database import PendingExternalAction
from myai import mail_send, mail_send_approval as ledger
from test_managed_mail_send import mail_app, grant


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_attachment_approval_encrypts_and_sends_exact_bytes(mail_app, monkeypatch, provider):
    client, ids, draft, _, state = mail_app
    account = ids[provider]
    grant(client, provider, account)
    wire = []

    async def send(provider, target, access, body):
        wire.append((provider, target, body))
        return 'sent'

    monkeypatch.setattr(mail_send, '_dispatch', send)
    raw = b'confidential binary\x00\xff'
    item = {'name': 'Grüße.pdf', 'content': base64.b64encode(raw).decode()}
    url = f'/api/myai/mail/accounts/{account}/send-approvals'
    response = client.post(url, json={**draft, 'attachments': [item]})
    assert response.status_code == 201, response.text
    preview = response.json()
    assert preview['snapshot']['attachments'] == [
        {'name': item['name'], 'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
    ]
    assert item['content'] not in response.text and 'confidential binary' not in response.text
    with ledger.SessionLocal() as db:
        row = db.get(PendingExternalAction, preview['id'])
        assert item['content'] not in row.payload and 'confidential binary' not in row.payload
        assert json.loads(row.payload)['attachment_data'][0].startswith('enc:')
    status_url = '/api/myai/mail/send-approvals/' + preview['id']
    assert item['content'] not in client.get(status_url).text
    assert item['content'] not in client.get(url).text
    state['owner'] = 'bob'
    assert client.post(status_url + '/confirm', json={'digest': preview['digest']}).status_code == 404
    state['owner'] = 'alice'
    assert client.post(status_url + '/confirm', json={'digest': '0' * 64}).status_code == 409
    for _ in range(2):
        assert client.post(status_url + '/confirm', json={'digest': preview['digest']}).json()['status'] == 'sent'
    assert len(wire) == 1
    with ledger.SessionLocal() as db:
        row = db.get(PendingExternalAction, preview['id'])
        assert 'attachment_data' not in json.loads(row.payload)
    payload = wire[0][2]
    if provider == 'google':
        msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(payload['raw']))
        files = list(msg.iter_attachments())
        assert len(files) == 1 and files[0].get_filename() == item['name']
        assert files[0].get_content_type() == 'application/octet-stream' and files[0].get_payload(decode=True) == raw
    else:
        files = payload['message']['attachments']
        assert len(files) == 1 and files[0]['name'] == item['name']
        assert files[0]['@odata.type'] == '#microsoft.graph.fileAttachment'
        assert files[0]['contentType'] == 'application/octet-stream'
        assert base64.b64decode(files[0]['contentBytes'], validate=True) == raw


def test_reject_bad_names_encoding_and_limits_for_new_mail_and_replies(mail_app):
    client, ids, draft, _, _ = mail_app
    account = ids['google']
    grant(client, 'google', account)
    url = f'/api/myai/mail/accounts/{account}/send-approvals'
    for name in ['../evil', 'bad\\name', 'bad\nname', ' trailing ']:
        assert client.post(url, json={**draft, 'attachments': [{'name': name, 'content': 'YQ=='}]}).status_code == 422
    for encoded in ['abc', 'YQ==\n', '____', 'YR==']:
        assert client.post(url, json={**draft, 'attachments': [{'name': 'ok', 'content': encoded}]}).status_code == 422
    assert client.post(url, json={**draft, 'attachments': [{'name': 'ok', 'content': ''}] * 9}).status_code == 422
    data = base64.b64encode(b'a' * (1024 * 1024 + 1)).decode()
    assert (
        client.post(
            url, json={**draft, 'attachments': [{'name': 'a', 'content': data}, {'name': 'b', 'content': data}]}
        ).status_code
        == 413
    )
    reply = {'reply_to_message_id': 'original', 'html': '<p>Text</p>'}
    assert client.post(url, json={**reply, 'attachments': [{'name': '../bad', 'content': 'YQ=='}]}).status_code == 422
    assert client.post(url, json={**reply, 'attachments': []}).status_code == 201


def test_corrupt_encrypted_attachment_cannot_send(mail_app, monkeypatch):
    client, ids, draft, _, _ = mail_app
    account = ids['google']
    grant(client, 'google', account)
    url = f'/api/myai/mail/accounts/{account}/send-approvals'
    preview = client.post(url, json={**draft, 'attachments': [{'name': 'a', 'content': 'YQ=='}]}).json()
    with ledger.SessionLocal.begin() as db:
        row = db.get(PendingExternalAction, preview['id'])
        payload = json.loads(row.payload)
        payload['attachment_data'][0] = 'enc:corrupt'
        row.payload = json.dumps(payload)

    async def send(*args):
        raise AssertionError('corrupt data must never be sent')

    monkeypatch.setattr(mail_send, '_dispatch', send)
    result = client.post(
        '/api/myai/mail/send-approvals/' + preview['id'] + '/confirm', json={'digest': preview['digest']}
    )
    assert result.status_code == 422


def test_cancelling_an_attachment_approval_keeps_only_its_preview(mail_app):
    client, ids, draft, wire, _ = mail_app
    account = ids['google']
    grant(client, 'google', account)
    url = f'/api/myai/mail/accounts/{account}/send-approvals'
    preview = client.post(url, json={**draft, 'attachments': [{'name': 'a', 'content': 'YQ=='}]}).json()
    path = '/api/myai/mail/send-approvals/' + preview['id']
    assert client.delete(path).json()['status'] == 'cancelled'
    assert client.get(path).json()['snapshot'] == preview['snapshot']
    assert client.post(path + '/confirm', json={'digest': preview['digest']}).json()['status'] == 'cancelled'
    with ledger.SessionLocal() as db:
        assert 'attachment_data' not in json.loads(db.get(PendingExternalAction, preview['id']).payload)
    assert not wire
