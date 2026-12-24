"""Atomic JSON file writes.

Use this everywhere a JSON config file is persisted. A plain `open("w") +
json.dump` truncates the file on first write and only fills it with new
content afterwards — a kill -9 / power loss / OOM in between produces a
truncated or empty file. For password DBs (`auth.json`) and live state
(`sessions.json`, `settings.json`, `integrations.json`, `cookbook_state.json`),
that's a data-loss event.

`atomic_write_json` writes to a sibling tmp file, fsyncs, then `os.replace`s
into place. On POSIX `os.replace` is atomic on the same filesystem.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import mkstemp
from typing import Any, Optional


class ProtectedJSONError(ValueError):
    pass


def protects_file(path: str | os.PathLike[str]) -> bool:
    storage = sys.modules.get("myai.app.brain_json")
    return storage is not None and storage.protects(path)


def encode_file(path: str | os.PathLike[str], data: bytes) -> bytes:
    storage = sys.modules.get("myai.app.brain_json")
    return storage.encode(path, data) if storage is not None else data


def read_file_bytes(path: str | os.PathLike[str], *, limit: int) -> bytes:
    storage = sys.modules.get("myai.app.brain_json")
    if storage is not None:
        return storage.read(path, limit=limit)
    with open(path, "rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("MyAI-Datei überschreitet die erlaubte Größe.")
    return raw


def read_json_bytes(path: str | os.PathLike[str]) -> bytes:
    storage = sys.modules.get("myai.app.brain_json")
    if storage is not None:
        try:
            return storage.read(path)
        except storage.BrainFileError as exc:
            raise ProtectedJSONError(str(exc)) from None
    return Path(path).read_bytes()


def atomic_write_json(
    path: str | os.PathLike[str],
    data: Any,
    *,
    indent: Optional[int] = None,
    ensure_ascii: bool = True,
    allow_nan: bool = True,
) -> None:
    """Write complete JSON with a private temporary file per write."""
    payload = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii, allow_nan=allow_nan).encode("utf-8")
    atomic_write_bytes(path, payload)


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes, *, require_protection: bool = False) -> None:
    target = Path(path)
    if require_protection:
        storage = sys.modules.get("myai.app.brain_json")
        if storage is None:
            raise ProtectedJSONError('Der geschützte MyAI-Speicher ist nicht geöffnet.')
        payload = storage.encode(target, data, require_protection=True)
    else:
        payload = encode_file(target, data)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = mkstemp(prefix=".myai-write-", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        guard = nullcontext()
        if target.name == "memory.json" and protects_file(target):
            from myai.app.memory_vector_cache import prune_on_write

            guard = prune_on_write(target, data)
        with guard:
            temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
