"""Synthetic Google Drive/OIDC fixture for the dedicated test launcher only.

No network is used. Keys, authorization codes, tokens and files live only in
this instance's memory. Never mount this helper in the normal application.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from myai.drive_backup import AUTH, CALLBACK, FILES, JWKS, TOKEN, UPLOAD
from myai.app.backup_crypto import PASSWORD_MAGIC, PASSWORD_VERSION, MAX_ENVELOPE_BYTES


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def _integer(value: int) -> str:
    return _b64(value.to_bytes((value.bit_length() + 7) // 8, 'big'))


def _frame_ok(value: bytes) -> bool:
    return (
        isinstance(value, bytes)
        and 53 <= len(value) <= MAX_ENVELOPE_BYTES
        and value.startswith(PASSWORD_MAGIC)
        and value[len(PASSWORD_MAGIC)] == PASSWORD_VERSION
    )


class GoogleBackupFixture:
    def __init__(self):
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._codes = {}
        self._refresh = {}
        self._access = set()
        self._files = {}
        self._counts = {'token': 0, 'jwks': 0, 'list': 0, 'upload': 0, 'download': 0}

    def matches(self, url) -> bool:
        target = urlsplit(str(url))
        origin_path = target._replace(query='', fragment='').geturl()
        if target.username or target.password or target.fragment:
            return False
        if origin_path in {TOKEN, JWKS, FILES, UPLOAD}:
            return True
        prefix = FILES + '/'
        return origin_path.startswith(prefix) and origin_path[len(prefix) :] in self._files

    def authorization_callback(self, auth_url: str) -> str:
        parsed = urlsplit(auth_url)
        if parsed._replace(query='', fragment='').geturl() != AUTH or parsed.fragment:
            raise ValueError('Unexpected authorization URL')
        query = parse_qs(parsed.query, strict_parsing=True)

        def one(key):
            values = query.get(key, [])
            if len(values) != 1 or not values[0]:
                raise ValueError('Invalid synthetic authorization request')
            return values[0]

        if one('response_type') != 'code' or one('code_challenge_method') != 'S256':
            raise ValueError('PKCE S256 required')
        redirect = one('redirect_uri')
        target = urlsplit(redirect)
        if (
            target.scheme != 'http'
            or target.hostname != '127.0.0.1'
            or not target.port
            or target.path != CALLBACK
            or target.query
            or target.fragment
            or target.username
            or target.password
        ):
            raise ValueError('Unexpected synthetic callback')
        code = secrets.token_urlsafe(32)
        self._codes[code] = {
            'client': one('client_id'),
            'challenge': one('code_challenge'),
            'nonce': one('nonce'),
            'redirect': redirect,
            'scope': one('scope'),
        }
        return redirect + '?' + urlencode({'state': one('state'), 'code': code})

    def _id_token(self, record):
        header = _b64(json.dumps({'alg': 'RS256', 'kid': 'fixture-key', 'typ': 'JWT'}, separators=(',', ':')).encode())
        payload = _b64(
            json.dumps(
                {
                    'iss': 'https://accounts.google.com',
                    'aud': record['client'],
                    'sub': 'synthetic-google-account',
                    'nonce': record['nonce'],
                    'exp': int(time.time()) + 600,
                },
                separators=(',', ':'),
            ).encode()
        )
        message = (header + '.' + payload).encode()
        return message.decode() + '.' + _b64(self._key.sign(message, padding.PKCS1v15(), hashes.SHA256()))

    def seed(self, frame: bytes) -> dict:
        if not _frame_ok(frame):
            raise ValueError('Invalid synthetic encrypted backup frame')
        file_id = 'fixture_' + secrets.token_hex(12)
        created = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        self._files[file_id] = {
            'id': file_id,
            'name': 'myai-recovery.backup',
            'createdTime': created,
            'size': str(len(frame)),
            'frame': frame,
        }
        return self._metadata(self._files[file_id])

    @staticmethod
    def _metadata(row):
        return {key: row[key] for key in ('id', 'name', 'createdTime', 'size')}

    def stats(self):
        return {
            'counts': dict(self._counts),
            'files': [
                {**self._metadata(row), 'sha256': hashlib.sha256(row['frame']).hexdigest()}
                for row in self._files.values()
            ],
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if not self.matches(request.url):
            raise ValueError('Unexpected synthetic Google endpoint')
        base = str(request.url.copy_with(query=None))
        if base == TOKEN and request.method == 'POST':
            self._counts['token'] += 1
            form = parse_qs((await request.aread()).decode('utf-8'))
            grant = form.get('grant_type', [''])[0]
            if grant == 'authorization_code':
                code = form.get('code', [''])[0]
                record = self._codes.pop(code, None)
                verifier = form.get('code_verifier', [''])[0]
                challenge = _b64(hashlib.sha256(verifier.encode()).digest())
                if (
                    not record
                    or not secrets.compare_digest(record['challenge'], challenge)
                    or form.get('client_id') != [record['client']]
                    or form.get('redirect_uri') != [record['redirect']]
                ):
                    return httpx.Response(400, json={'error': 'invalid_grant'})
                access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                self._access.add(access)
                self._refresh[refresh] = record['client']
                return httpx.Response(
                    200,
                    json={
                        'access_token': access,
                        'refresh_token': refresh,
                        'id_token': self._id_token(record),
                        'scope': record['scope'],
                        'token_type': 'Bearer',
                        'expires_in': 3600,
                    },
                )
            if grant == 'refresh_token':
                refresh = form.get('refresh_token', [''])[0]
                if not self._refresh.get(refresh) or form.get('client_id') != [self._refresh[refresh]]:
                    return httpx.Response(400, json={'error': 'invalid_grant'})
                access = secrets.token_urlsafe(32)
                self._access.add(access)
                return httpx.Response(200, json={'access_token': access, 'token_type': 'Bearer', 'expires_in': 3600})
            return httpx.Response(400, json={'error': 'invalid_grant'})
        if base == JWKS and request.method == 'GET':
            self._counts['jwks'] += 1
            public = self._key.public_key().public_numbers()
            return httpx.Response(
                200,
                json={
                    'keys': [
                        {
                            'kid': 'fixture-key',
                            'kty': 'RSA',
                            'alg': 'RS256',
                            'n': _integer(public.n),
                            'e': _integer(public.e),
                        }
                    ]
                },
            )
        if request.headers.get('Authorization', '').removeprefix('Bearer ') not in self._access:
            return httpx.Response(401, json={'error': 'unauthorized'})
        if base == FILES and request.method == 'GET':
            self._counts['list'] += 1
            if request.url.params.get('spaces') != 'appDataFolder':
                return httpx.Response(400, json={'error': 'invalid_space'})
            return httpx.Response(
                200, json={'files': [self._metadata(row) for row in reversed(list(self._files.values()))]}
            )
        if base == UPLOAD and request.method == 'POST':
            self._counts['upload'] += 1
            content_type = request.headers.get('content-type', '')
            prefix = 'multipart/related; boundary='
            if not content_type.startswith(prefix) or request.url.params.get('uploadType') != 'multipart':
                return httpx.Response(400, json={'error': 'invalid_upload'})
            boundary = content_type[len(prefix) :].encode('ascii')
            content = await request.aread()
            parts = content.split(b'--' + boundary)
            if len(parts) != 4 or parts[0] or parts[-1] != b'--\r\n':
                return httpx.Response(400, json={'error': 'invalid_multipart'})
            try:
                metadata = json.loads(parts[1].split(b'\r\n\r\n', 1)[1].removesuffix(b'\r\n'))
                frame = parts[2].split(b'\r\n\r\n', 1)[1].removesuffix(b'\r\n')
            except (ValueError, IndexError):
                return httpx.Response(400, json={'error': 'invalid_multipart'})
            if metadata != {'name': 'myai-recovery.backup', 'parents': ['appDataFolder']} or not _frame_ok(frame):
                return httpx.Response(400, json={'error': 'invalid_backup'})
            return httpx.Response(200, json=self.seed(frame))
        if base.startswith(FILES + '/') and request.method == 'GET' and request.url.params.get('alt') == 'media':
            self._counts['download'] += 1
            return httpx.Response(200, content=self._files[base[len(FILES) + 1 :]]['frame'])
        return httpx.Response(405, json={'error': 'method_not_allowed'})
