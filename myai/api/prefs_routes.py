"""User preferences API — per-user key/value store backed by a JSON file."""

import json
from typing import Optional
from threading import RLock
from fastapi import APIRouter, Request
from myai.base.atomic_io import atomic_write_json, read_json_bytes
from myai.engine.auth_helpers import get_current_user
from myai.engine.constants import USER_PREFS_FILE

PREFS_FILE = USER_PREFS_FILE
_prefs_lock = RLock()


def _load(*, strict=False):
    """Load the raw prefs file (internal use only)."""
    try:
        data = json.loads(read_json_bytes(PREFS_FILE))
        if strict:
            if not isinstance(data, dict):
                raise ValueError('Ungültige Einstellungsdatei')
            users = data.get('_users', {})
            if not isinstance(users, dict) or any(not isinstance(prefs, dict) for prefs in users.values()):
                raise ValueError('Ungültige Profileinstellungen')
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        if strict:
            raise
        return {}


def _save(prefs):
    # Shared by all threads in this instance; the instance lock handles processes.
    with _prefs_lock:
        atomic_write_json(PREFS_FILE, prefs, indent=2)


def _load_for_user(user: Optional[str] = None) -> dict:
    """Load preferences for a specific user."""
    all_prefs = _load()
    if "_users" in all_prefs:
        if user is None:
            # Auth disabled — return first user's prefs for backward compat
            users = all_prefs["_users"]
            return dict(next(iter(users.values()), {}))
        return dict(all_prefs["_users"].get(user, {}))
    # Legacy flat format — return as-is
    return dict(all_prefs)


def _save_for_user(user: Optional[str], prefs: dict):
    """Save preferences for a specific user."""
    with _prefs_lock:
        all_prefs = _load(strict=True)
        if user is None:
            # Auth disabled. If the store is already multi-user (e.g. auth was
            # turned off on a deployment that previously ran multi-user), writing
            # `prefs` flat would overwrite the whole `_users` map and destroy every
            # other user's preferences. Instead write back into the same (first)
            # slot _load_for_user(None) reads from, preserving the others.
            if "_users" in all_prefs:
                users = all_prefs["_users"]
                first_key = next(iter(users), None)
                if first_key is not None:
                    users[first_key] = prefs
                    _save(all_prefs)
                    return
            _save(prefs)
            return
        if "_users" not in all_prefs:
            all_prefs = {"_users": {}}
        all_prefs["_users"][user] = prefs
        _save(all_prefs)


def _update_for_user(user: Optional[str], update, *, inherit_legacy=True):
    """Atomically apply a partial update to one user's current preferences.

    The callback mutates the supplied dictionary. MyAI's owner-bound data must
    use inherit_legacy=False because old flat preferences have no known owner.
    """
    with _prefs_lock:
        raw = _load(strict=True)
        if user is not None and not inherit_legacy and not isinstance(raw.get('_users'), dict):
            prefs = {}
        else:
            prefs = _load_for_user(user)
        update(prefs)
        _save_for_user(user, prefs)
        return prefs


def setup_prefs_routes():
    router = APIRouter(prefix="/api/prefs", tags=["preferences"])

    @router.get("")
    async def get_all_prefs(request: Request):
        user = get_current_user(request)
        return _load_for_user(user)

    return router
