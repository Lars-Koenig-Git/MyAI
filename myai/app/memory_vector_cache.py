"""Disposable embedding cache for the authoritative, protected memory file.

Each memory is stored under a digest of its owner, persona and text, so a
change only re-encodes the memories that changed. Before every canonical write
the cache is pruned to the memories of the new content, so deleted text leaves
no vector, even if the process stops right after the write.
"""

import hashlib
import json
import os
import stat
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Lock, RLock

from myai.app import brain_json


MAX_CHUNKS = 16384
# Must match myai.memory_recall.DIMENSION; the version byte changes with the format or model.
_DIMENSION = 768
_MAGIC = b'MYAIRECALL\x03'
_DIGEST = 32
_ROW = _DIGEST + 2
_MAX_BYTES = len(_MAGIC) + _DIGEST + 4 + MAX_CHUNKS * (_ROW + _DIMENSION * 4)
_MAX_MEMORY_BYTES = 64 * 1024 * 1024
_lock = RLock()
_listeners = []
_listeners_lock = Lock()


def entry_digest(owner, persona, text):
    """Cache key of one memory; owner and persona keep their vectors apart."""
    identity = json.dumps([owner or '', persona or '', text], separators=(',', ':'), ensure_ascii=True)
    return hashlib.sha256(identity.encode('ascii')).digest()


def _revision(memory):
    if brain_json._is_link(memory):
        raise OSError('Linked memory file')
    info = memory.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError('Memory is not a regular file')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def snapshot(path):
    """Capture the revision before the caller reads its canonical candidates."""
    if path is None:
        return None
    memory = Path(path)
    if not brain_json.is_canonical_memory(memory):
        return None
    try:
        return memory, _revision(memory)
    except OSError:
        return None


def _path(memory):
    return memory.with_name(brain_json.RECALL_CACHE_FILE)


def _current_digests(memory):
    """Digests of the memories in the canonical file; empty when it is gone."""
    try:
        return _digests(brain_json.read(memory, limit=_MAX_MEMORY_BYTES))
    except FileNotFoundError:
        return set()


def _digests(content):
    entries = json.loads(content)
    if not isinstance(entries, list):
        raise ValueError('Memory file is not a list')
    return {
        entry_digest(entry.get('owner'), entry.get('character'), entry['text'])
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get('text'), str) and not entry.get('superseded_by')
    }


def _decode(data, np):
    """Return (model id, {digest: vectors}) or None for a foreign or damaged file."""
    start = len(_MAGIC) + _DIGEST + 4
    if not data.startswith(_MAGIC) or len(data) < start:
        return None
    model_id = data[len(_MAGIC) : len(_MAGIC) + _DIGEST]
    (count,) = np.frombuffer(data, dtype='<u4', count=1, offset=start - 4).tolist()
    table_end = start + count * _ROW
    if count > MAX_CHUNKS or len(data) < table_end:
        return None
    rows = [data[start + index * _ROW : start + (index + 1) * _ROW] for index in range(count)]
    counts = [int.from_bytes(row[_DIGEST:], 'little') for row in rows]
    total = sum(counts)
    if not all(counts) or total > MAX_CHUNKS or len(data) != table_end + total * _DIMENSION * 4:
        return None
    vectors = np.frombuffer(data, dtype='<f4', offset=table_end).reshape(total, _DIMENSION)
    if not np.isfinite(vectors).all():
        return None
    entries = {}
    offset = 0
    for row, length in zip(rows, counts):
        digest = row[:_DIGEST]
        if digest in entries:
            return None
        entries[digest] = vectors[offset : offset + length]
        offset += length
    return model_id, entries


def _encode(model_id, entries, np):
    digests = sorted(entries)
    body = _MAGIC + model_id + len(digests).to_bytes(4, 'little')
    body += b''.join(digest + len(entries[digest]).to_bytes(2, 'little') for digest in digests)
    return body + b''.join(np.asarray(entries[digest], dtype='<f4').tobytes() for digest in digests)


def _read(memory, np):
    """Decoded cache, or None when it is missing, damaged or cannot be decrypted."""
    try:
        data = brain_json.read(_path(memory), limit=_MAX_BYTES)
    except FileNotFoundError:
        return None
    except ValueError:
        # Includes BrainFileError: a damaged cache is replaced, not repaired.
        return None
    return _decode(data, np)


def _write(memory, model_id, entries, np):
    from myai.base.atomic_io import atomic_write_bytes

    path = _path(memory)
    if not entries:
        path.unlink(missing_ok=True)
        return
    atomic_write_bytes(path, _encode(model_id, entries, np), require_protection=True)


def load(content_snapshot, model_id, np):
    """Stored vectors of this model as {digest: array}, or None without a usable cache."""
    memory, revision = content_snapshot
    if not brain_json.is_canonical_memory(memory):
        return None
    try:
        with _lock:
            if _revision(memory) != revision:
                return None
            decoded = _read(memory, np)
    except (OSError, ValueError):
        return None
    if decoded is None or decoded[0] != model_id:
        return None
    return decoded[1]


def store(content_snapshot, model_id, updated, np):
    """Add new vectors and keep only memories that still exist in the file."""
    memory, revision = content_snapshot
    if not brain_json.is_canonical_memory(memory) or not updated:
        return
    with _lock, suppress(OSError, ValueError):
        # A write after the snapshot has pruned the cache already; vectors of
        # text it removed must not come back.
        if _revision(memory) != revision:
            return
        decoded = _read(memory, np)
        entries = dict(decoded[1]) if decoded is not None and decoded[0] == model_id else {}
        entries.update(updated)
        current = _current_digests(memory)
        entries = {digest: vectors for digest, vectors in entries.items() if digest in current}
        if sum(len(vectors) for vectors in entries.values()) <= MAX_CHUNKS:
            _write(memory, model_id, entries, np)


def _prune(memory, content):
    if not os.path.lexists(_path(memory)):
        return
    if content is None:
        _path(memory).unlink(missing_ok=True)
        return
    import numpy as np

    decoded = _read(memory, np)
    if decoded is None:
        _path(memory).unlink(missing_ok=True)
        return
    model_id, entries = decoded
    current = _digests(content)
    kept = {digest: vectors for digest, vectors in entries.items() if digest in current}
    if len(kept) != len(entries):
        _write(memory, model_id, kept, np)


def on_write(callback):
    """Call callback (once registered) after every canonical memory write."""
    with _listeners_lock:
        if callback not in _listeners:
            _listeners.append(callback)


@contextmanager
def prune_on_write(memory, content):
    """Around a replacement of the canonical memory file, drop vectors of removed text.

    content is the new plaintext JSON, or None when the file is removed or
    restored from bytes the caller cannot read; then the whole cache goes.
    Pruning happens first: if the write fails, only vectors are missing.
    """
    if not brain_json.is_canonical_memory(memory):
        yield
        return
    with _lock:
        try:
            _prune(memory, content)
        except Exception:
            # Failed cleanup cannot block a canonical write; without a cache
            # the next search encodes again.
            with suppress(OSError):
                _path(memory).unlink(missing_ok=True)
        # The pruned cache must be durable before the new memory file can be.
        with suppress(OSError):
            brain_json._sync_dir(memory.parent)
        yield
    with _listeners_lock:
        listeners = list(_listeners)
    for callback in listeners:
        with suppress(Exception):
            callback()
