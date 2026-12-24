"""Password-protected envelope for MyAI's local database key."""

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from myai.app.backup_crypto import _derive_password_key, _password_bytes


MAGIC = b"MYAIBRNK"
VERSION = b"\x01"
PURPOSE = b"MyAI Brain key envelope v1\x00"
ID_BYTES = 16
KEY_BYTES = 32
SALT_BYTES = 16
NONCE_BYTES = 12
TAG_BYTES = 16
HEADER_BYTES = len(MAGIC) + len(VERSION) + ID_BYTES + SALT_BYTES
ENVELOPE_BYTES = HEADER_BYTES + NONCE_BYTES + KEY_BYTES + TAG_BYTES


def _fixed_bytes(name: str, value: bytes, length: int) -> None:
    if not isinstance(value, bytes) or len(value) != length:
        raise ValueError(f"{name} must be exactly {length} bytes")


def wrap(key: bytes, identity: bytes, password: str) -> bytes:
    """Wrap a generated storage key for one persistent database identity."""
    _fixed_bytes("key", key, KEY_BYTES)
    _fixed_bytes("identity", identity, ID_BYTES)
    password_bytes = _password_bytes(password)
    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    header = MAGIC + VERSION + identity + salt
    kek = _derive_password_key(password_bytes, PURPOSE + salt)
    return header + nonce + AESGCM(kek).encrypt(nonce, key, PURPOSE + header)


def unwrap(envelope: bytes, identity: bytes, password: str) -> bytes:
    """Return the key only if format, identity and authentication all match."""
    _fixed_bytes("identity", identity, ID_BYTES)
    if not isinstance(envelope, bytes) or len(envelope) != ENVELOPE_BYTES:
        raise ValueError("Invalid Brain envelope")
    if not envelope.startswith(MAGIC + VERSION):
        raise ValueError("Invalid Brain envelope")
    identity_start = len(MAGIC) + len(VERSION)
    if envelope[identity_start : identity_start + ID_BYTES] != identity:
        raise ValueError("Invalid Brain envelope")
    salt = envelope[identity_start + ID_BYTES : HEADER_BYTES]
    nonce = envelope[HEADER_BYTES : HEADER_BYTES + NONCE_BYTES]
    kek = _derive_password_key(_password_bytes(password), PURPOSE + salt)
    try:
        return AESGCM(kek).decrypt(nonce, envelope[HEADER_BYTES + NONCE_BYTES :], PURPOSE + envelope[:HEADER_BYTES])
    except InvalidTag:
        raise ValueError("Incorrect password or damaged Brain envelope") from None


def rewrap(envelope: bytes, identity: bytes, old_password: str, new_password: str) -> bytes:
    """Rewrap the same key and identity; caller must replace storage safely."""
    return wrap(unwrap(envelope, identity, old_password), identity, new_password)


def envelope_salt(envelope: bytes) -> bytes:
    """U7: the public salt of an envelope; with it another device can address a change record to this one."""
    if not isinstance(envelope, bytes) or len(envelope) != ENVELOPE_BYTES:
        raise ValueError("Invalid Brain envelope")
    start = len(MAGIC) + len(VERSION) + ID_BYTES
    return envelope[start:HEADER_BYTES]


def password_kek(password: str, salt: bytes) -> bytes:
    """U7: exactly the key that unwraps an envelope with this salt for this password."""
    _fixed_bytes("salt", salt, SALT_BYTES)
    return _derive_password_key(_password_bytes(password), PURPOSE + salt)


def unwrap_with_kek(envelope: bytes, kek: bytes) -> bytes:
    """U7: unwrap with the derived key itself (from a change record), never with a password."""
    if not isinstance(envelope, bytes) or len(envelope) != ENVELOPE_BYTES or not envelope.startswith(MAGIC + VERSION):
        raise ValueError("Invalid Brain envelope")
    nonce = envelope[HEADER_BYTES : HEADER_BYTES + NONCE_BYTES]
    try:
        return AESGCM(kek).decrypt(nonce, envelope[HEADER_BYTES + NONCE_BYTES :], PURPOSE + envelope[:HEADER_BYTES])
    except (InvalidTag, ValueError):
        raise ValueError("Derived key does not open this envelope") from None
