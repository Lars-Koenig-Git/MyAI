"""Owner-scoped Google Drive app-data transport for encrypted recovery files."""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from myai.base.database import ProviderAuthSession, SessionLocal
from myai.assistant import _owner
from myai.desktop_oauth import loopback_redirect, pkce_pair, session_fingerprint
from myai.app.network import network_access
from myai.provider_sign_in import approved as sign_in_approved
from myai.app.backup_crypto import PASSWORD_MAGIC, PASSWORD_VERSION, MAX_ENVELOPE_BYTES

router = APIRouter()
AUTH = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN = 'https://oauth2.googleapis.com/token'
JWKS = 'https://www.googleapis.com/oauth2/v3/certs'
USERINFO = 'https://openidconnect.googleapis.com/v1/userinfo'
FILES = 'https://www.googleapis.com/drive/v3/files'
UPLOAD = 'https://www.googleapis.com/upload/drive/v3/files'
APP_DATA_SCOPE = 'https://www.googleapis.com/auth/drive.appdata'
SCOPE = 'openid ' + APP_DATA_SCOPE
CALLBACK = '/api/myai/assistant/backup/google/callback'
NATIVE = '/api/myai/assistant/backup/google/native'
MODE = 'myai-google-drive-backup-v1'
MAX_FILE = MAX_ENVELOPE_BYTES
_pending = {}
_latest = {}
_lock = threading.RLock()
_NATIVE_TTL = 600
_ACCESS_TTL = 900
_NATIVE_LIMIT = 256


@dataclass
class _NativeRequest:
    state: str
    expires: float
    used: bool = False


@dataclass(frozen=True, repr=False)
class _NativeAccess:
    token: str
    email: str
    expires: float


_native_requests: dict[tuple[str, bytes], _NativeRequest] = {}
_native_access: dict[tuple[str, bytes], _NativeAccess] = {}


DRIVE_PENDING = 'Google Drive gibt es hier noch nicht. Speichere die Sicherung vorerst auf diesem Handy.'


def _android_runtime():
    return os.environ.get('MYAI_RUNTIME') == 'android'


def _native_session(request, owner):
    if not _android_runtime() or os.environ.get('MYAI_ANDROID_GOOGLE_DRIVE') != '1':
        raise HTTPException(503, 'Google-Drive-Sicherung ist hier nicht eingerichtet.')
    loopback_redirect(request, '/')
    return owner, session_fingerprint(request)


def _live_native_access(key):
    with _lock:
        entry = _native_access.get(key)
        if entry and entry.expires <= time.monotonic():
            del _native_access[key]
            return None
        return entry


def _native_result(error=None):
    query = 'myai_backup_connected=1' if error is None else 'myai_backup_error=' + error
    return RedirectResponse(
        '/?' + query, status_code=303, headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
    )


@router.post(NATIVE + '/start')
def native_start(request: Request):
    session = _native_session(request, _owner(request))
    if not sign_in_approved('DRIVE', 'google') and _live_native_access(session) is None:
        raise HTTPException(409, DRIVE_PENDING)
    now = time.monotonic()
    attempt = _NativeRequest(secrets.token_urlsafe(32), now + _NATIVE_TTL)
    with _lock:
        for key in [key for key, pending in _native_requests.items() if pending.expires <= now]:
            del _native_requests[key]
        if session not in _native_requests and len(_native_requests) >= _NATIVE_LIMIT:
            raise HTTPException(429, 'Zu viele Anmeldeversuche')
        _native_requests[session] = attempt
    return JSONResponse({'request_id': attempt.state}, headers={'Cache-Control': 'no-store'})


@router.post(NATIVE + '/callback')
async def native_callback(request: Request):
    owner = _owner(request)
    session = _native_session(request, owner)
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 32768:
                raise HTTPException(413, 'Die Anmeldung ist zu groß.')
            raw.extend(chunk)
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Anmeldung.') from None
    finally:
        raw[:] = bytes(len(raw))
    if not isinstance(payload, dict):
        raise HTTPException(422, 'Ungültige Anmeldung.')
    state = payload.get('request_id')
    with _lock:
        attempt = _native_requests.get(session)
        if (
            not attempt
            or attempt.used
            or attempt.expires <= time.monotonic()
            or not isinstance(state, str)
            or not state.isascii()
            or not secrets.compare_digest(attempt.state, state)
        ):
            return _native_result('invalid_state')
        attempt.used = True
    try:
        error = payload.get('error')
        if error in ('services_unavailable', 'access_denied'):
            return _native_result(error)
        token, scopes = payload.get('access_token'), payload.get('scopes')
        if (
            not isinstance(token, str)
            or not 1 <= len(token) <= 16384
            or not all(33 <= ord(char) < 127 for char in token)
            or not isinstance(scopes, list)
            or APP_DATA_SCOPE not in scopes
        ):
            return _native_result('provider_error')
        headers = {'Authorization': 'Bearer ' + token}
        identity = await _json('GET', USERINFO, headers=headers)
        subject, email = identity.get('sub'), identity.get('email')
        if (
            not isinstance(subject, str)
            or not 1 <= len(subject) <= 255
            or identity.get('email_verified') is not True
            or not isinstance(email, str)
            or not 1 <= len(email) <= 320
            or not re.fullmatch(r'[^\s@]+@[^\s@]+', email)
            or any(ord(char) < 33 or ord(char) == 127 for char in email)
        ):
            return _native_result('provider_error')
        # Confirm the token works for this app's hidden folder before enabling backup actions.
        volume = await _json(
            'GET', FILES, headers=headers, params={'spaces': 'appDataFolder', 'pageSize': 1, 'fields': 'files(id)'}
        )
        if not isinstance(volume.get('files'), list):
            return _native_result('provider_error')
        auth = getattr(request.app.state, 'auth_manager', None)
        with _lock:
            now = time.monotonic()
            if (
                _native_requests.get(session) is not attempt
                or attempt.expires <= now
                or (auth is not None and auth.get_username_for_token(request.cookies.get('odysseus_session')) != owner)
            ):
                return _native_result('invalid_state')
            for key in [key for key, entry in _native_access.items() if entry.expires <= now]:
                del _native_access[key]
            if session not in _native_access and len(_native_access) >= _NATIVE_LIMIT:
                raise HTTPException(429, 'Zu viele Verbindungen')
            _native_access[session] = _NativeAccess(token, email, now + _ACCESS_TTL)
        asyncio.get_running_loop().call_later(_ACCESS_TTL, _live_native_access, session)
        return _native_result()
    except HTTPException:
        return _native_result('provider_error')
    finally:
        with _lock:
            if _native_requests.get(session) is attempt:
                del _native_requests[session]


def _id(owner):
    return 'myai-drive-' + hashlib.sha256(owner.encode()).hexdigest()


def _row(db, owner):
    return (
        db.query(ProviderAuthSession)
        .filter_by(id=_id(owner), owner=owner, provider='google', auth_mode=MODE, base_url='https://www.googleapis.com')
        .first()
    )


def _load(owner):
    if not isinstance(owner, str) or not owner:
        raise HTTPException(401, 'Anmeldung erforderlich')
    db = SessionLocal()
    try:
        row = _row(db, owner)
        if not row:
            raise HTTPException(409, 'Google Drive ist nicht eingerichtet')
        data = json.loads(row.access_token or '{}')
        return row.label, data, row.refresh_token
    finally:
        db.close()


def _check_config(owner, client, nonce, *, sub=None, refresh=None):
    current_client, data, current_refresh = _load(owner)
    if (
        current_client != client
        or not nonce
        or data.get('config_nonce') != nonce
        or (sub is not None and data.get('sub') != sub)
        or (refresh is not None and current_refresh != refresh)
    ):
        raise HTTPException(409, 'Google-Konfiguration wurde geändert')
    return data


def _save_tokens(owner, data, refresh, *, expected_client, expected_nonce, login_state=None):
    with _lock:
        if login_state is not None and _latest.get(owner) != login_state:
            raise HTTPException(409, 'Eine neuere Google-Anmeldung wurde gestartet')
        db = SessionLocal()
        try:
            row = _row(db, owner)
            current = json.loads(row.access_token or '{}') if row else {}
            if not row or row.label != expected_client or current.get('config_nonce') != expected_nonce:
                raise HTTPException(409, 'Google-Konfiguration wurde geändert')
            row.access_token = json.dumps(data)
            row.refresh_token = refresh
            db.commit()
            if login_state is not None:
                _latest.pop(owner, None)
        finally:
            db.close()


@router.get('/api/myai/assistant/backup/google')
def google_status(request: Request):
    owner = _owner(request)
    if _android_runtime():
        access = _live_native_access(_native_session(request, owner))
        return {
            'configured': True,
            'offered': sign_in_approved('DRIVE', 'google'),
            'connected': access is not None,
            'account_email': access.email if access else '',
        }
    try:
        client_id, data, refresh = _load(owner)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return {'configured': False, 'connected': False}
    return {'configured': True, 'connected': bool(refresh and data.get('sub')), 'client_id': client_id}


@router.post('/api/myai/assistant/backup/google')
async def google_config(request: Request):
    owner = _owner(request)
    if _android_runtime():
        raise HTTPException(409, 'Verbinde Google Drive über die Android-Anmeldung.')
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(422, 'Ungültige Anfrage') from None
    if not isinstance(body, dict) or set(body) - {'client_id', 'client_secret'}:
        raise HTTPException(422, 'Ungültige Anfrage')
    client = body.get('client_id')
    secret = body.get('client_secret', '')
    if (
        not isinstance(client, str)
        or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}\.apps\.googleusercontent\.com', client)
        or not isinstance(secret, str)
        or len(secret) > 512
        or any(ord(c) < 33 or ord(c) > 126 for c in secret)
    ):
        raise HTTPException(422, 'Ungültige Google-Clientdaten')
    with _lock:
        db = SessionLocal()
        try:
            row = _row(db, owner)
            if row is None:
                if db.get(ProviderAuthSession, _id(owner)) is not None:
                    raise HTTPException(409, 'Google-Konfiguration ist ungültig')
                row = ProviderAuthSession(
                    id=_id(owner), owner=owner, provider='google', auth_mode=MODE, base_url='https://www.googleapis.com'
                )
                db.add(row)
            row.label = client
            row.access_token = json.dumps({'client_secret': secret, 'config_nonce': secrets.token_urlsafe(32)})
            row.refresh_token = None
            db.commit()
        finally:
            db.close()
        _latest.pop(owner, None)
        for state in list(_pending):
            if _pending[state]['owner'] == owner:
                del _pending[state]
    return {'configured': True, 'connected': False, 'client_id': client}


@router.delete('/api/myai/assistant/backup/google')
def google_disconnect(request: Request):
    owner = _owner(request)
    if _android_runtime():
        key = _native_session(request, owner)
        with _lock:
            _native_requests.pop(key, None)
            _native_access.pop(key, None)
        return {'configured': True, 'connected': False}
    with _lock:
        _latest.pop(owner, None)
        for state in list(_pending):
            if _pending[state]['owner'] == owner:
                del _pending[state]
        db = SessionLocal()
        try:
            row = _row(db, owner)
            if row:
                db.delete(row)
                db.commit()
        finally:
            db.close()
    return {'configured': False, 'connected': False}


@router.post('/api/myai/assistant/backup/google/login')
def google_login(request: Request):
    owner = _owner(request)
    if _android_runtime():
        raise HTTPException(409, 'Verbinde Google Drive über die Android-Anmeldung.')
    client, config, _ = _load(owner)
    session = session_fingerprint(request)
    redirect = loopback_redirect(request, CALLBACK)
    state, nonce = (secrets.token_urlsafe(32) for _ in range(2))
    verifier, challenge = pkce_pair()
    with _lock:
        _check_config(owner, client, config.get('config_nonce'))
        now = time.monotonic()
        for key in list(_pending):
            if _pending[key]['expires'] <= now:
                del _pending[key]
        if len(_pending) >= 256:
            raise HTTPException(429, 'Zu viele Anmeldeversuche')
        for old_state in list(_pending):
            if _pending[old_state]['owner'] == owner:
                del _pending[old_state]
        _latest[owner] = state
        _pending[state] = {
            'owner': owner,
            'session': session,
            'redirect': redirect,
            'client': client,
            'verifier': verifier,
            'nonce': nonce,
            'config_nonce': config['config_nonce'],
            'expires': now + 600,
        }
    url = (
        AUTH
        + '?'
        + urlencode(
            {
                'client_id': client,
                'redirect_uri': redirect,
                'response_type': 'code',
                'scope': SCOPE,
                'state': state,
                'nonce': nonce,
                'code_challenge': challenge,
                'code_challenge_method': 'S256',
                'access_type': 'offline',
                'prompt': 'consent',
            }
        )
    )
    return {'authorization_url': url}


async def _request(method, url, *, limit=1024 * 1024, **kwargs):
    try:
        with network_access(url, public_only=True):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30) as client:
                async with client.stream(method, url, **kwargs) as response:
                    if response.status_code == 401 and _android_runtime():
                        authorization = kwargs.get('headers', {}).get('Authorization', '')
                        with _lock:
                            for key in [
                                key
                                for key, entry in _native_access.items()
                                if secrets.compare_digest('Bearer ' + entry.token, authorization)
                            ]:
                                del _native_access[key]
                        raise HTTPException(409, 'Google-Drive-Verbindung abgelaufen. Bitte erneut verbinden.')
                    if response.status_code < 200 or response.status_code >= 300:
                        raise HTTPException(502, 'Google-Anfrage fehlgeschlagen')
                    size = 0
                    parts = []
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(502, 'Google-Antwort ist zu groß')
                        parts.append(chunk)
                    return b''.join(parts)
    except HTTPException:
        raise
    except (httpx.HTTPError, OSError, ValueError, PermissionError):
        raise HTTPException(502, 'Google-Anfrage fehlgeschlagen') from None


async def _json(method, url, **kwargs):
    try:
        result = json.loads(await _request(method, url, **kwargs))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, UnicodeError):
        raise HTTPException(502, 'Ungültige Google-Antwort') from None


def _unbase(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


async def _identity(token, client_id, nonce):
    try:
        head, payload, signature = token.split('.')
        header, claims = json.loads(_unbase(head)), json.loads(_unbase(payload))
        if header.get('alg') != 'RS256':
            raise ValueError()
        keys = await _json('GET', JWKS)
        key = next(k for k in keys['keys'] if k.get('kid') == header.get('kid') and k.get('kty') == 'RSA')
        public = rsa.RSAPublicNumbers(
            int.from_bytes(_unbase(key['e']), 'big'), int.from_bytes(_unbase(key['n']), 'big')
        ).public_key()
        public.verify(_unbase(signature), (head + '.' + payload).encode(), padding.PKCS1v15(), hashes.SHA256())
        if (
            claims.get('iss') not in ('accounts.google.com', 'https://accounts.google.com')
            or claims.get('aud') != client_id
            or claims.get('nonce') != nonce
            or not isinstance(claims.get('exp'), (int, float))
            or claims['exp'] <= time.time()
            or not isinstance(claims.get('sub'), str)
            or not claims['sub']
            or len(claims['sub']) > 255
        ):
            raise ValueError()
        return claims['sub']
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, 'Google-Identität konnte nicht geprüft werden') from None


@router.get(CALLBACK)
async def google_callback(request: Request, state: str = '', code: str = '', error: str = ''):
    owner = _owner(request)
    if _android_runtime():
        raise HTTPException(409, 'Verbinde Google Drive über die Android-Anmeldung.')
    session = session_fingerprint(request)
    redirect = loopback_redirect(request, CALLBACK)
    with _lock:
        record = _pending.get(state)
        if (
            not record
            or record['expires'] <= time.monotonic()
            or record['owner'] != owner
            or not secrets.compare_digest(record['session'], session)
            or record['redirect'] != redirect
        ):
            raise HTTPException(400, 'Anmeldung abgelaufen oder ungültig')
        del _pending[state]
    if error or not code or len(code) > 4096:
        raise HTTPException(400, 'Google-Anmeldung abgebrochen')
    client = record['client']

    def check_login():
        with _lock:
            if _latest.get(owner) != state:
                raise HTTPException(409, 'Eine neuere Google-Anmeldung wurde gestartet')
            return _check_config(owner, client, record['config_nonce'])

    data = check_login()
    form = {
        'code': code,
        'client_id': client,
        'redirect_uri': redirect,
        'grant_type': 'authorization_code',
        'code_verifier': record['verifier'],
    }
    if data.get('client_secret'):
        form['client_secret'] = data['client_secret']
    tokens = await _json('POST', TOKEN, data=form)
    check_login()
    if (
        not isinstance(tokens.get('access_token'), str)
        or not isinstance(tokens.get('refresh_token'), str)
        or not isinstance(tokens.get('id_token'), str)
    ):
        raise HTTPException(502, 'Google-Anmeldung unvollständig')
    if not set(SCOPE.split()).issubset(set(str(tokens.get('scope', '')).split())):
        raise HTTPException(403, 'Google-Drive-Zugriff wurde nicht erteilt')
    sub = await _identity(tokens['id_token'], client, record['nonce'])
    check_login()
    data.update({'access_token': tokens['access_token'], 'sub': sub})
    _save_tokens(
        owner,
        data,
        tokens['refresh_token'],
        expected_client=client,
        expected_nonce=record['config_nonce'],
        login_state=state,
    )
    return RedirectResponse(
        '/?myai_backup_connected=1',
        status_code=303,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
    )


async def _access(owner, request=None):
    if _android_runtime():
        access = _live_native_access(_native_session(request, owner)) if request is not None else None
        if not access:
            raise HTTPException(409, 'Bitte Google Drive erneut verbinden.')
        return access.token
    client, data, refresh = _load(owner)
    if not refresh or not data.get('sub'):
        raise HTTPException(409, 'Google Drive ist nicht verbunden')
    form = {'client_id': client, 'refresh_token': refresh, 'grant_type': 'refresh_token'}
    if data.get('client_secret'):
        form['client_secret'] = data['client_secret']
    result = await _json('POST', TOKEN, data=form)
    with _lock:
        _check_config(owner, client, data.get('config_nonce'), sub=data['sub'], refresh=refresh)
    token = result.get('access_token')
    if not isinstance(token, str) or not token:
        raise HTTPException(502, 'Google-Anmeldung muss erneuert werden')
    return token


async def list_backups(owner, *, request=None):
    return await _list_backups(await _access(owner, request))


async def _list_backups(token):
    items = []
    page_token = None
    seen = set()
    for _ in range(10):
        params = {
            'spaces': 'appDataFolder',
            'pageSize': 100,
            'fields': 'nextPageToken,files(id,name,size,createdTime,mimeType)',
            'orderBy': 'createdTime desc',
            'q': "name = 'myai-recovery.backup' and trashed = false",
        }
        if page_token:
            params['pageToken'] = page_token
        result = await _json('GET', FILES, headers={'Authorization': 'Bearer ' + token}, params=params)
        entries = result.get('files')
        if not isinstance(entries, list) or len(entries) > 100:
            raise HTTPException(502, 'Ungültige Google-Dateiliste')
        items.extend(
            {'id': item['id'], 'created_time': item.get('createdTime'), 'size': item.get('size')}
            for item in entries
            if isinstance(item, dict)
            and isinstance(item.get('id'), str)
            and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', item['id'])
            and item.get('name') == 'myai-recovery.backup'
        )
        page_token = result.get('nextPageToken')
        if page_token is None:
            return items
        if not isinstance(page_token, str) or not page_token or len(page_token) > 4096 or page_token in seen:
            raise HTTPException(502, 'Ungültige Google-Dateiliste')
        seen.add(page_token)
    raise HTTPException(502, 'Mehr als 10 Seiten mit bis zu 1000 Sicherungen: Dateiliste ist zu groß')


def _valid_frame(value):
    """Check envelope structure only; this cannot prove encryption authenticity."""
    return (
        isinstance(value, bytes)
        and 53 <= len(value) <= MAX_FILE
        and value.startswith(PASSWORD_MAGIC)
        and value[len(PASSWORD_MAGIC)] == PASSWORD_VERSION
    )


async def upload_backup(owner, encrypted: bytes, *, request=None):
    if not _valid_frame(encrypted):
        raise HTTPException(422, 'Ungültige verschlüsselte Sicherung')
    token = await _access(owner, request)
    boundary = 'myai_' + secrets.token_hex(24)
    metadata = json.dumps(
        {'name': 'myai-recovery.backup', 'parents': ['appDataFolder']}, separators=(',', ':')
    ).encode()
    body = (
        b'--'
        + boundary.encode()
        + b'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n'
        + metadata
        + b'\r\n--'
        + boundary.encode()
        + b'\r\nContent-Type: application/octet-stream\r\n\r\n'
        + encrypted
        + b'\r\n--'
        + boundary.encode()
        + b'--\r\n'
    )
    result = await _json(
        'POST',
        UPLOAD,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'multipart/related; boundary=' + boundary},
        params={'uploadType': 'multipart', 'fields': 'id,createdTime,size'},
        content=body,
    )
    if not isinstance(result.get('id'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', result['id']):
        raise HTTPException(502, 'Ungültige Google-Antwort')
    return {'id': result['id'], 'created_time': result.get('createdTime'), 'size': result.get('size')}


async def download_backup(owner, file_id, *, request=None):
    if not isinstance(file_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', file_id):
        raise HTTPException(422, 'Ungültige Sicherungs-ID')
    token = await _access(owner, request)
    if file_id not in {row['id'] for row in await _list_backups(token)}:
        raise HTTPException(404, 'Sicherung nicht gefunden')
    result = await _request(
        'GET',
        FILES + '/' + file_id,
        params={'alt': 'media'},
        headers={'Authorization': 'Bearer ' + token},
        limit=MAX_FILE,
    )
    if not _valid_frame(result):
        raise HTTPException(422, 'Ungültige verschlüsselte Sicherung')
    return result
