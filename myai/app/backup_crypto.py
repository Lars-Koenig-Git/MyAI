"""Small authenticated frame codec for encrypted MyAI backup payloads.

This module deliberately does not persist keys or passwords. Callers are
responsible for obtaining and recovering keys/passwords.
"""

from __future__ import annotations

import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


MAGIC = b"MYAIBKUP"
VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
HEADER_BYTES = len(MAGIC) + 1
FRAME_OVERHEAD_BYTES = HEADER_BYTES + NONCE_BYTES + TAG_BYTES
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024
MAX_FRAME_BYTES = MAX_PAYLOAD_BYTES + FRAME_OVERHEAD_BYTES

PASSWORD_MAGIC = b"MYAIPWBP"
PASSWORD_VERSION = 1
PASSWORD_SALT_BYTES = 16
PASSWORD_HEADER_BYTES = len(PASSWORD_MAGIC) + 1
PASSWORD_ENVELOPE_OVERHEAD_BYTES = PASSWORD_HEADER_BYTES + PASSWORD_SALT_BYTES + NONCE_BYTES + TAG_BYTES
MAX_ENVELOPE_BYTES = MAX_PAYLOAD_BYTES + PASSWORD_ENVELOPE_OVERHEAD_BYTES
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_CHARS = 1024
MAX_PASSWORD_UTF8_BYTES = 4096
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1

_AAD = MAGIC + bytes((VERSION,))


def generate_key() -> bytes:
    """Return a fresh 256-bit key. The caller must store/recover it safely."""
    return os.urandom(KEY_BYTES)


def seal(payload: bytes, key: bytes) -> bytes:
    """Encrypt bytes into a versioned authenticated frame."""
    _require_bytes("payload", payload)
    _require_key(key)
    _validate_payload_size(payload)

    nonce = os.urandom(NONCE_BYTES)
    encrypted = AESGCM(key).encrypt(nonce, payload, _AAD)
    return MAGIC + bytes((VERSION,)) + nonce + encrypted


def open_frame(frame: bytes, key: bytes) -> bytes:
    """Authenticate and decrypt a frame, normalizing integrity failures."""
    _require_bytes("frame", frame)
    _require_key(key)
    if len(frame) > MAX_FRAME_BYTES:
        raise ValueError("Backup frame exceeds the size limit")
    if len(frame) < FRAME_OVERHEAD_BYTES:
        raise ValueError("Invalid backup frame or key")
    if frame[: len(MAGIC)] != MAGIC or frame[len(MAGIC)] != VERSION:
        raise ValueError("Invalid backup frame or key")

    nonce_start = HEADER_BYTES
    nonce_end = nonce_start + NONCE_BYTES
    nonce = frame[nonce_start:nonce_end]
    ciphertext_and_tag = frame[nonce_end:]
    if len(ciphertext_and_tag) - TAG_BYTES > MAX_PAYLOAD_BYTES:
        raise ValueError("Backup frame exceeds the size limit")

    try:
        return AESGCM(key).decrypt(nonce, ciphertext_and_tag, _AAD)
    except InvalidTag:
        raise ValueError("Invalid backup frame or key") from None


def seal_with_password(payload: bytes, password: str) -> bytes:
    """Encrypt a payload using a password-derived key in a bounded envelope."""
    _require_bytes("payload", payload)
    _validate_payload_size(payload)
    password_bytes = _password_bytes(password)
    salt = os.urandom(PASSWORD_SALT_BYTES)
    key = _derive_password_key(password_bytes, salt)
    nonce = os.urandom(NONCE_BYTES)
    aad = PASSWORD_MAGIC + bytes((PASSWORD_VERSION,)) + salt
    encrypted = AESGCM(key).encrypt(nonce, payload, aad)
    return aad + nonce + encrypted


def open_with_password(envelope: bytes, password: str) -> bytes:
    """Authenticate and decrypt a password envelope.

    A wrong password and authenticated corruption share one error so neither
    case reveals any payload bytes.
    """
    _require_bytes("envelope", envelope)
    if len(envelope) < PASSWORD_ENVELOPE_OVERHEAD_BYTES:
        raise ValueError("Invalid password envelope")
    if len(envelope) > MAX_ENVELOPE_BYTES:
        raise ValueError("Password envelope exceeds the size limit")
    if envelope[: len(PASSWORD_MAGIC)] != PASSWORD_MAGIC or envelope[len(PASSWORD_MAGIC)] != PASSWORD_VERSION:
        raise ValueError("Invalid password envelope")

    password_bytes = _password_bytes(password)
    salt_start = PASSWORD_HEADER_BYTES
    salt_end = salt_start + PASSWORD_SALT_BYTES
    salt = envelope[salt_start:salt_end]
    nonce_end = salt_end + NONCE_BYTES
    nonce = envelope[salt_end:nonce_end]
    ciphertext_and_tag = envelope[nonce_end:]
    if len(ciphertext_and_tag) - TAG_BYTES > MAX_PAYLOAD_BYTES:
        raise ValueError("Password envelope exceeds the size limit")

    key = _derive_password_key(password_bytes, salt)
    aad = envelope[:salt_end]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext_and_tag, aad)
    except InvalidTag:
        raise ValueError("Incorrect password or damaged envelope") from None


def _require_key(key: bytes) -> None:
    _require_bytes("key", key)
    if len(key) != KEY_BYTES:
        raise ValueError(f"key must be exactly {KEY_BYTES} bytes")


def _validate_payload_size(payload: bytes) -> None:
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError("Backup payload exceeds the size limit")


def _password_bytes(password: str) -> bytes:
    if not isinstance(password, str):
        raise TypeError("password must be str")
    if not MIN_PASSWORD_CHARS <= len(password) <= MAX_PASSWORD_CHARS:
        raise ValueError(f"password must be between {MIN_PASSWORD_CHARS} and {MAX_PASSWORD_CHARS} characters")
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("password must be valid UTF-8 text") from None
    if len(encoded) > MAX_PASSWORD_UTF8_BYTES:
        raise ValueError("password exceeds the UTF-8 size limit")
    return encoded


def _derive_password_key(password: bytes, salt: bytes) -> bytes:
    return Scrypt(
        salt=salt,
        length=KEY_BYTES,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
    ).derive(password)


def _require_bytes(name: str, value: bytes) -> None:
    if not isinstance(value, bytes):
        raise TypeError(f"{name} must be bytes")
