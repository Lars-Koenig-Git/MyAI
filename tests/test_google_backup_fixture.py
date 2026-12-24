import asyncio
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from myai.drive_backup import AUTH, CALLBACK, FILES, JWKS, TOKEN, UPLOAD
from myai.app.backup_crypto import seal_with_password, open_with_password
from tools.google_backup_fixture import GoogleBackupFixture, _b64


def run(coro):
    return asyncio.run(coro)


def auth(fixture):
    verifier = 'a' * 43
    query = {
        'response_type': 'code',
        'code_challenge_method': 'S256',
        'code_challenge': _b64(hashlib.sha256(verifier.encode()).digest()),
        'client_id': 'synthetic-client',
        'nonce': 'nonce',
        'state': 'state',
        'redirect_uri': 'http://127.0.0.1:8765' + CALLBACK,
        'scope': 'openid https://www.googleapis.com/auth/drive.appdata',
    }
    callback = fixture.authorization_callback(AUTH + '?' + urlencode(query))
    code = parse_qs(urlsplit(callback).query)['code'][0]
    return code, verifier, query['redirect_uri']


def token_request(code, verifier, redirect):
    return httpx.Request(
        'POST',
        TOKEN,
        data={
            'grant_type': 'authorization_code',
            'code': code,
            'code_verifier': verifier,
            'client_id': 'synthetic-client',
            'redirect_uri': redirect,
        },
    )


def test_pkce_and_one_time_codes():
    fixture = GoogleBackupFixture()
    code, verifier, redirect = auth(fixture)
    assert run(fixture.handle(token_request(code, 'wrong', redirect))).status_code == 400
    assert run(fixture.handle(token_request(code, verifier, redirect))).status_code == 400
    code, verifier, redirect = auth(fixture)
    result = run(fixture.handle(token_request(code, verifier, redirect)))
    assert result.status_code == 200
    assert run(fixture.handle(token_request(code, verifier, redirect))).status_code == 400
    assert run(fixture.handle(httpx.Request('GET', JWKS))).json()['keys'][0]['kty'] == 'RSA'


def test_sealed_upload_download_and_plaintext_rejected():
    fixture = GoogleBackupFixture()
    code, verifier, redirect = auth(fixture)
    token = run(fixture.handle(token_request(code, verifier, redirect))).json()['access_token']
    frame = seal_with_password(b'synthetic payload', 'synthetic test password')

    def upload(content):
        metadata = json.dumps({'name': 'myai-recovery.backup', 'parents': ['appDataFolder']}).encode()
        body = (
            b'--test\r\nContent-Type: application/json\r\n\r\n'
            + metadata
            + b'\r\n--test\r\nContent-Type: application/octet-stream\r\n\r\n'
            + content
            + b'\r\n--test--\r\n'
        )
        request = httpx.Request(
            'POST',
            UPLOAD + '?uploadType=multipart',
            content=body,
            headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'multipart/related; boundary=test'},
        )
        return run(fixture.handle(request))

    assert upload(b'synthetic plaintext').status_code == 400
    item = upload(frame).json()
    list_request = httpx.Request('GET', FILES + '?spaces=appDataFolder', headers={'Authorization': 'Bearer ' + token})
    assert run(fixture.handle(list_request)).json()['files'][0]['id'] == item['id']
    url = FILES + '/' + item['id'] + '?alt=media'
    assert fixture.matches(url)
    download = httpx.Request('GET', url, headers={'Authorization': 'Bearer ' + token})
    assert open_with_password(run(fixture.handle(download)).content, 'synthetic test password') == b'synthetic payload'
    assert 'synthetic payload' not in json.dumps(fixture.stats())
    assert not fixture.matches('https://evil.example/' + item['id'])
    assert not fixture.matches(FILES + '/unrecognized')


def test_seed_requires_password_frame():
    fixture = GoogleBackupFixture()
    with pytest.raises(ValueError):
        fixture.seed(b'plain')
    item = fixture.seed(seal_with_password(b'content', 'synthetic test password'))
    assert item['id'].startswith('fixture_')
    assert fixture.stats()['files'][0]['sha256']
