"""Authenticated encryption for selected files in the unlocked profile."""

import os
import json
import stat
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from myai.app.backup_journal import _is_link, _sync_dir, _write


MAGIC = b'MYAIBJSON\x01'
NONCE_BYTES = 12
FRAME_OVERHEAD = len(MAGIC) + NONCE_BYTES + 16
PROTECTED = ('auth.json', 'sessions.json', 'memory.json', 'user_prefs.json')
RECALL_CACHE_FILE = '.memory-recall.cache'
APP_KEY = '.app_key'
MEDIA_DIRECTORIES = ('uploads', 'generated_images')
SKILL_DIRECTORIES = ('skills',)
TABLE_ORIGINALS = ('tables', 'originals')  # 14a A3: the parts of large table files (myai.tables.files)
TABLE_EXPORTS = ('tables', 'exports')  # 14c: the parts of a download being made or ready (myai.tables.export)
SKILL_LEGACY = 'skills.json'
MEDIA_VERSION = 2
MEDIA_STAGE = '.myai-media-conversion.tmp'
MAX_MEDIA_MIGRATION_BYTES = 100 * 1024 * 1024
_directory = None
_codec = None


class BrainFileError(ValueError):
    pass


def configure(directory, database_key):
    global _directory, _codec
    file_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b'MyAI personal JSON file key v1').derive(
        database_key
    )
    _directory = directory
    _codec = AESGCM(file_key)


def verify_files(directory):
    if directory != _directory:
        return
    for name in PROTECTED:
        try:
            json.loads(read(directory / name))
        except FileNotFoundError:
            continue
        except (UnicodeError, json.JSONDecodeError):
            raise BrainFileError('Eine geschützte MyAI-Datei enthält ungültige Daten.') from None


def _protected_path(path):
    if _directory is None or not path.is_relative_to(_directory):
        return None
    relative = path.relative_to(_directory)
    if '..' in relative.parts:
        raise BrainFileError('Ungültiger Pfad einer geschützten MyAI-Datei.')
    if (
        len(relative.parts) == 1
        and relative.name in (*PROTECTED, APP_KEY, SKILL_LEGACY, RECALL_CACHE_FILE)
        or len(relative.parts) >= 2
        and relative.parts[0] in (*MEDIA_DIRECTORIES, *SKILL_DIRECTORIES)
        or len(relative.parts) >= 3
        and relative.parts[:2] in (TABLE_ORIGINALS, TABLE_EXPORTS)
    ):
        return relative
    return None


def active():
    """Whether a protected profile is open: its files are then written only protected."""
    return _directory is not None


def protects(path):
    return _protected_path(Path(path)) is not None


def is_canonical_memory(path):
    return _directory is not None and Path(path) == _directory / 'memory.json'


def _associated_data(path):
    relative = _protected_path(path)
    if relative is None:
        return None
    current = _directory
    for part in relative.parts:
        current = current / part
        if _is_link(current):
            raise BrainFileError('Geschützte MyAI-Dateien dürfen keine Dateiverknüpfungen verwenden.')
    identity = os.path.normcase(relative.as_posix()).replace(os.sep, '/')
    return MAGIC + identity.encode('utf-8')


def encode(path, plaintext, *, require_protection=False):
    aad = _associated_data(Path(path))
    if aad is None:
        if require_protection:
            raise BrainFileError('Die MyAI-Datei kann nur geschützt gespeichert werden.')
        return plaintext
    nonce = os.urandom(NONCE_BYTES)
    return MAGIC + nonce + _codec.encrypt(nonce, plaintext, aad)


def read(path, *, limit=None):
    path = Path(path)
    aad = _associated_data(path)
    if limit is None:
        raw = path.read_bytes()
    else:
        raw = read_bounded(path, limit + (FRAME_OVERHEAD if aad is not None else 0))
    if aad is None:
        return raw
    return _decrypt(raw, aad)


def _decrypt(raw, aad):
    if not raw.startswith(MAGIC) or len(raw) < FRAME_OVERHEAD:
        raise BrainFileError('Eine geschützte MyAI-Datei ist beschädigt oder im falschen Format.')
    nonce = raw[len(MAGIC) : len(MAGIC) + NONCE_BYTES]
    try:
        return _codec.decrypt(nonce, raw[len(MAGIC) + NONCE_BYTES :], aad)
    except InvalidTag:
        raise BrainFileError('Eine geschützte MyAI-Datei konnte nicht entschlüsselt werden.') from None


def read_bounded(path, limit):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError('MyAI-Datei ist keine reguläre Datei.')
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('MyAI-Datei überschreitet die erlaubte Größe.')
    return raw


def upgrade_media(directory, connection):
    """Convert earlier test-profile files in place under the existing instance lock."""
    (version,) = connection.execute('PRAGMA user_version').fetchone()
    if version == MEDIA_VERSION:
        return
    if version not in (0, 1):
        raise BrainFileError('Diese MyAI-Version kann das Speicherformat nicht öffnen.')

    temporary = directory / MEDIA_STAGE
    if _is_link(temporary):
        raise BrainFileError('Ungültiger Zwischenspeicher der MyAI-Dateiumstellung.')
    temporary.unlink(missing_ok=True)

    def convert(target):
        aad = _associated_data(target)
        raw = read_bounded(target, MAX_MEDIA_MIGRATION_BYTES + FRAME_OVERHEAD)
        if raw.startswith(MAGIC):
            _decrypt(raw, aad)
        else:
            if len(raw) > MAX_MEDIA_MIGRATION_BYTES:
                raise BrainFileError('Eine MyAI-Datei ist für die Umstellung zu groß.')
            _write(temporary, encode(target, raw))
            temporary.replace(target)
        _sync_dir(target.parent)

    for name in (APP_KEY, SKILL_LEGACY) if version == 0 else (SKILL_LEGACY,):
        target = directory / name
        if target.exists() or _is_link(target):
            convert(target)

    def traversal_failed(exc):
        raise exc

    for name in (*MEDIA_DIRECTORIES, *SKILL_DIRECTORIES) if version == 0 else SKILL_DIRECTORIES:
        root = directory / name
        if _is_link(root):
            raise BrainFileError('Geschützte MyAI-Ordner dürfen keine Dateiverknüpfungen verwenden.')
        if not root.exists():
            continue
        for current, dirs, files in os.walk(root, onerror=traversal_failed):
            for dirname in dirs:
                if _is_link(Path(current) / dirname):
                    raise BrainFileError('Geschützte MyAI-Ordner dürfen keine Dateiverknüpfungen verwenden.')
            for filename in files:
                convert(Path(current) / filename)
    _sync_dir(directory)
    connection.execute(f'PRAGMA user_version = {MEDIA_VERSION}')
    connection.commit()
