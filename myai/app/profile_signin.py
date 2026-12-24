"""Bind a verified local profile unlock to one browser login on this boot."""

import base64
from dataclasses import dataclass, field
import hmac
import json
import re
import secrets
import struct
from threading import Lock
import time

from myai.app.backup_crypto import _password_bytes


TICKET_ENV = 'MYAI_PROFILE_SIGNIN_TICKET'
START_KEY_ENV = 'MYAI_PROFILE_START_KEY'
ACCOUNT_PIPE_ENV = 'MYAI_PROFILE_ACCOUNT_PIPE'
# U7: a join also carries certificates and API keys from the other device.
MAX_ACCOUNT_INPUT_BYTES = 512 * 1024
TICKET_SECONDS = 120


@dataclass
class SignIn:
    password: str = field(repr=False)
    new_username: str | None = None
    # U7: what joining the account on another device brought (account_join_service.start_join).
    join: dict | None = field(default=None, repr=False)
    # O1 ST1: the name as typed („Petra“); new_username is the lower-case sign-in name.
    shown_name: str | None = None


def new_account(username, password, join=None):
    if not isinstance(username, str):
        raise ValueError('Bitte einen MyAI-Benutzernamen eingeben.')
    shown = username.strip()
    username = shown.lower()
    if (
        not username
        or len(username) > 100
        or not username.isprintable()
        or username in {'internal-tool', 'api', 'demo', 'system'}
    ):
        raise ValueError('Bitte einen anderen MyAI-Benutzernamen wählen.')
    if len(_password_bytes(password)) > 72:
        raise ValueError('Das Passwort ist zu lang. Nimm ein kürzeres.')
    if join is not None and (not isinstance(join, dict) or join.get('username') != username):
        raise ValueError('Die Anmeldung bei deinem Konto konnte nicht gelesen werden.')
    return SignIn(password, username, join, shown)


def decode_account(raw):
    try:
        values = json.loads(raw)
        return new_account(values['username'], values['password'], values.get('join'))
    except (TypeError, KeyError, UnicodeError, json.JSONDecodeError, AttributeError):
        raise ValueError('Die Angaben für das MyAI-Konto konnten nicht gelesen werden.') from None


def start_key(saved_key, instance):
    """The key of one run of MyAI, from the key kept with „angemeldet bleiben“ (stay_signed_in)."""
    return hmac.digest(saved_key, instance.encode('ascii'), 'sha256')


def start_ticket(key):
    """A second start signs the browser in to the running MyAI: time, random bytes and their proof.

    Only who holds the key can make one. It works once, for two minutes, for this run of MyAI.
    """
    body = struct.pack('>I', int(time.time())) + secrets.token_bytes(12)
    return base64.urlsafe_b64encode(body + _proof(key, body)).decode('ascii').rstrip('=')


def _proof(key, body):
    return hmac.digest(key, b'MyAI start ticket\0' + body, 'sha256')[:16]


def _ticket_body(key, ticket):
    """The time and random bytes of a ticket with a right proof, else None."""
    try:
        raw = base64.b64decode(ticket + '=', altchars=b'-_', validate=True)
    except ValueError:
        return None
    if len(raw) != 32 or not hmac.compare_digest(_proof(key, raw[:16]), raw[16:]):
        return None
    return raw[:16]


def begin(auth, ticket, credentials, key=None):
    if ticket and not re.fullmatch(r'[A-Za-z0-9_-]{43}', ticket):
        ticket = None
    if credentials is None or not (ticket or key):
        return None
    if credentials.new_username and not auth.is_configured:
        auth.setup(credentials.shown_name or credentials.new_username, credentials.password)
    if len(auth.users) != 1:
        return None
    (username,) = auth.users
    if credentials.new_username not in (None, username) or auth.totp_enabled(username):
        return None
    try:
        if not auth.verify_password(username, credentials.password):
            return None
    except ValueError:
        return None
    password_hash = auth.users[username]['password_hash']
    expires = time.monotonic() + TICKET_SECONDS
    used = set()
    lock = Lock()

    def accepted(candidate):
        nonlocal ticket
        if ticket and time.monotonic() < expires and secrets.compare_digest(candidate, ticket):
            ticket = None
            return True
        body = _ticket_body(key, candidate) if key else None
        if body is None or body in used or abs(time.time() - struct.unpack('>I', body[:4])[0]) > TICKET_SECONDS:
            return False
        used.add(body)
        return True

    def redeem(candidate):
        with lock:
            if not accepted(candidate):
                return None
            if (
                len(auth.users) != 1
                or auth.totp_enabled(username)
                or auth.users.get(username, {}).get('password_hash') != password_hash
            ):
                return None
            session = auth.create_session_trusted(username)
            return (username, session) if session else None

    return redeem
