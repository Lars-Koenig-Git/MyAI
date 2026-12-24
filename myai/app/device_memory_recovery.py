"""Crash-safe handoff between synchronized JSON files and SQLite baselines.

The intent is temporary coordination metadata. Its new snapshot is encrypted by
the existing ``EncryptedText`` type and is removed once the JSON replacement
has been verified.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from sqlalchemy import Column, String, inspect

from myai.base.atomic_io import atomic_write_bytes, read_file_bytes
from myai.base.database import Base, EncryptedText

from myai.app.backup_journal import _sync_dir


MAX_MEMORY_BYTES = 16 * 1024 * 1024
_SINGLETON = "memory.json"
_PREFERENCES = "user_prefs.json"


class MemorySyncRecoveryError(RuntimeError):
    """A committed JSON sync cannot be safely completed automatically."""


class DeviceMemoryIntent(Base):
    __tablename__ = "myai_device_memory_intent"

    intent_key = Column(String, primary_key=True)
    before_sha256 = Column(String(64), nullable=False)
    after_sha256 = Column(String(64), nullable=False)
    after_payload = Column(EncryptedText, nullable=False)


def _strict_json(raw: bytes, label: str):
    if not isinstance(raw, bytes) or len(raw) > MAX_MEMORY_BYTES:
        raise MemorySyncRecoveryError(f"{label} snapshot is missing or exceeds the size limit")
    try:
        text = raw.decode("utf-8", errors="strict")

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        def reject_constant(_value):
            raise ValueError("non-standard JSON number")

        return json.loads(text, object_pairs_hook=pairs, parse_constant=reject_constant)
    except (ValueError, TypeError, RecursionError):
        raise MemorySyncRecoveryError(f"{label} snapshot is not strict UTF-8 JSON") from None


def _strict_memory_json(raw: bytes) -> bytes:
    decoded = _strict_json(raw, 'Memory')
    if not isinstance(decoded, list) or any(not isinstance(entry, dict) for entry in decoded):
        raise MemorySyncRecoveryError("Memory snapshot must contain a list of entries")
    return raw


def _strict_preferences_json(raw: bytes) -> bytes:
    decoded = _strict_json(raw, 'Preferences')
    if not isinstance(decoded, dict) or (
        '_users' in decoded
        and (
            not isinstance(decoded['_users'], dict)
            or any(not isinstance(prefs, dict) for prefs in decoded['_users'].values())
        )
    ):
        raise MemorySyncRecoveryError('Invalid owner preferences snapshot')
    return raw


def read_memory_bytes(manager, *, max_bytes: int = MAX_MEMORY_BYTES) -> bytes:
    """Read the decoded protected file without normalizing any entry bytes."""
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_MEMORY_BYTES:
        raise ValueError("invalid memory snapshot size limit")
    try:
        raw = read_file_bytes(manager.memory_file, limit=max_bytes)
    except ValueError as exc:
        raise MemorySyncRecoveryError("Current memory snapshot exceeds the size limit or is invalid") from exc
    except Exception as exc:
        raise MemorySyncRecoveryError("Could not read the current memory snapshot") from exc
    return _strict_memory_json(raw)


def read_preferences_bytes(path) -> bytes:
    try:
        raw = read_file_bytes(path, limit=MAX_MEMORY_BYTES)
    except FileNotFoundError:
        raw = b'{}'
    except (OSError, ValueError) as exc:
        raise MemorySyncRecoveryError('Could not read the current preferences snapshot') from exc
    return _strict_preferences_json(raw)


def _table_exists(db) -> bool:
    try:
        return inspect(db.connection()).has_table(DeviceMemoryIntent.__tablename__)
    except Exception as exc:
        raise MemorySyncRecoveryError("Could not inspect memory recovery state") from exc


def _ensure_table(db) -> None:
    try:
        DeviceMemoryIntent.__table__.create(db.connection(), checkfirst=True)
    except Exception as exc:
        raise MemorySyncRecoveryError("Could not initialize memory recovery state") from exc


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def stage_memory_sync(db, manager, before_raw: bytes, after_raw: bytes) -> None:
    """Persist the intent in the caller's active SQLite transaction.

    Call this in the same transaction that advances the device peer baseline.
    The caller then invokes :func:`finish_memory_sync` after that transaction
    commits. Holding ``manager.transaction`` around both steps is recommended;
    this check still detects any intervening write.
    """
    with manager.transaction:
        _stage(
            db, _SINGLETON, read_memory_bytes(manager), _strict_memory_json(before_raw), _strict_memory_json(after_raw)
        )


def stage_preference_sync(db, path, before_raw, after_raw):
    """Caller holds the owner preference store's lock through commit and replay."""
    _stage(
        db,
        _PREFERENCES,
        read_preferences_bytes(path),
        _strict_preferences_json(before_raw),
        _strict_preferences_json(after_raw),
    )


def _stage(db, key, current, before, after):
    if current != before:
        raise MemorySyncRecoveryError(f"{key} changed before the sync intent was committed")
    _ensure_table(db)
    try:
        if db.get(DeviceMemoryIntent, key) is not None:
            raise MemorySyncRecoveryError(f"A previous {key} sync still needs recovery")
        db.add(
            DeviceMemoryIntent(
                intent_key=key,
                before_sha256=_hash(before),
                after_sha256=_hash(after),
                after_payload=after.decode('utf-8'),
            )
        )
        db.flush()
    except MemorySyncRecoveryError:
        raise
    except Exception as exc:
        raise MemorySyncRecoveryError(f"Could not stage {key} sync recovery") from exc


def pending_memory_sync(sessions) -> bool:
    """Return whether a persisted intent exists; old databases return False."""
    return _pending(sessions, _SINGLETON)


def pending_preference_sync(sessions) -> bool:
    return _pending(sessions, _PREFERENCES)


def _pending(sessions, key) -> bool:
    try:
        with sessions() as db:
            if not _table_exists(db):
                return False
            return db.get(DeviceMemoryIntent, key) is not None
    except MemorySyncRecoveryError:
        raise
    except Exception as exc:
        raise MemorySyncRecoveryError(f"Could not read {key} recovery state") from exc


def finish_memory_sync(sessions, manager) -> bool:
    """Finish a committed JSON update, or clean an already-applied intent.

    Returns False when no intent exists. A file matching neither the saved
    before nor after hash is left untouched and reported as a recovery error.
    """
    with manager.transaction:
        return _finish(
            sessions, _SINGLETON, manager.memory_file, lambda: read_memory_bytes(manager), _strict_memory_json
        )


def finish_preference_sync(sessions, path) -> bool:
    """Caller owns the preference store's lock or the server is still starting."""
    return _finish(sessions, _PREFERENCES, path, lambda: read_preferences_bytes(path), _strict_preferences_json)


def _finish(sessions, key, path, read_current, validate) -> bool:
    try:
        with sessions() as db:
            if not _table_exists(db):
                return False
            row = db.get(DeviceMemoryIntent, key)
            if row is None:
                return False
            before_hash, after_hash = row.before_sha256, row.after_sha256
            after = validate(row.after_payload.encode('utf-8'))
            if _hash(after) != after_hash:
                raise MemorySyncRecoveryError(f'Stored {key} recovery payload does not match its hash')
    except MemorySyncRecoveryError:
        raise
    except Exception as exc:
        raise MemorySyncRecoveryError(f"Could not load {key} recovery intent") from exc

    current_hash = _hash(read_current())
    if current_hash == before_hash:
        try:
            atomic_write_bytes(path, after)
        except Exception as exc:
            raise MemorySyncRecoveryError(f"Could not finish writing synchronized {key}") from exc
    elif current_hash != after_hash:
        raise MemorySyncRecoveryError(f"{key} changed after sync commit; recovery left it untouched")

    try:
        _sync_dir(Path(path).parent)
    except OSError as exc:
        raise MemorySyncRecoveryError(f'Could not make the {key} replacement durable') from exc

    try:
        with sessions.begin() as db:
            row = db.get(DeviceMemoryIntent, key)
            if row is None:
                return True
            if row.before_sha256 != before_hash or row.after_sha256 != after_hash:
                raise MemorySyncRecoveryError(f"{key} recovery intent changed while finishing")
            db.delete(row)
    except MemorySyncRecoveryError:
        raise
    except Exception as exc:
        # Recognize the after hash and retry cleanup if the file already changed.
        raise MemorySyncRecoveryError(f"Could not clear completed {key} recovery intent") from exc
    return True
