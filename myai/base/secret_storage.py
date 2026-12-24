"""
secret_storage.py

Fernet-based symmetric encryption for secrets stored in the SQLite DB
(IMAP / SMTP passwords today; safe to extend). The key lives at
`.app_key` in the data folder, mode 0o600, generated on first call. The
start names that file (configure(), called by
myai.base.database.open_database); before that, nothing is read or written.

Threat model: protects against SQLite-file exfiltration (stolen
backup, leaked container layer, sibling-tenant read). Does **not**
protect against a process compromise — anyone who can read this
module's memory or the key file has plaintext.

Encrypted values carry an `enc:` prefix so the migration is
idempotent: passing an already-encrypted value to `encrypt()` is a
no-op; passing a plaintext value to `decrypt()` returns it
unchanged. That lets legacy rows coexist with new ones until a
single migration pass rewrites them.
"""

import logging
from pathlib import Path
from threading import Lock

from cryptography.fernet import Fernet, InvalidToken

from myai.base.atomic_io import atomic_write_bytes, read_file_bytes
from myai.base.platform_compat import safe_chmod

logger = logging.getLogger(__name__)

_KEY_PATH: Path | None = None
_PREFIX = "enc:"
_fernet: Fernet | None = None
_key_lock = Lock()


def configure(key_path) -> None:
    """Name the key file of this profile; a different file drops the key read so far."""
    global _KEY_PATH, _fernet
    key_path = Path(key_path)
    with _key_lock:
        if key_path != _KEY_PATH:
            _KEY_PATH, _fernet = key_path, None


def _require_key_place() -> None:
    if _KEY_PATH is None and _fernet is None:
        raise RuntimeError("Der Ort des App-Schlüssels ist noch nicht festgelegt.")


def _load_or_create_key() -> bytes:
    _require_key_place()
    if _KEY_PATH.exists():
        return read_file_bytes(_KEY_PATH, limit=256)
    _KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    atomic_write_bytes(_KEY_PATH, key)
    # POSIX: lock the key to 0o600. Windows: no-op (the user-profile data dir is
    # already ACL-restricted); safe_chmod swallows both cases.
    safe_chmod(_KEY_PATH, 0o600)
    logger.info(f"Generated new app key at {_KEY_PATH}")
    return key


def _get_fernet() -> Fernet:
    global _fernet
    with _key_lock:
        if _fernet is None:
            _fernet = Fernet(_load_or_create_key())
        return _fernet


def encrypt(plaintext: str) -> str:
    """Encrypt a string. Empty input passes through. Already-encrypted
    values pass through unchanged so re-encrypting is a no-op."""
    if not plaintext:
        return plaintext or ""
    if plaintext.startswith(_PREFIX):
        return plaintext
    token = _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return _PREFIX + token


def decrypt(value: str) -> str:
    """Decrypt an `enc:`-prefixed value. Plaintext (legacy) passes
    through unchanged. Returns "" on decryption failure so a corrupt
    or rotated-key row degrades to "unconfigured" rather than 500."""
    if not value:
        return value or ""
    if not value.startswith(_PREFIX):
        return value
    # Too early is an error: "" would look like „nothing set up“ and could be saved over the secret.
    _require_key_place()
    try:
        return _get_fernet().decrypt(value[len(_PREFIX) :].encode("ascii")).decode("utf-8")
    except InvalidToken:
        logger.error("Failed to decrypt stored secret — wrong key or corrupt token")
        return ""
    except Exception as e:
        logger.error(f"Decrypt failure: {e}")
        return ""


def is_encrypted(value: str) -> bool:
    return bool(value) and value.startswith(_PREFIX)
