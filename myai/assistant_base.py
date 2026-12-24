"""What all assistant modules share: the one router of their routes, the lock and the state of running
turns, the owner of a request and their saved preferences.
"""

from threading import RLock

from fastapi import APIRouter, HTTPException, Request

from myai.engine.auth_helpers import require_user

router = APIRouter()
_lock = RLock()
_pending = {}
_active_sessions = set()
_active_client_turns = set()


def _owner(request: Request) -> str:
    owner = require_user(request)
    if not owner or getattr(request.state, "api_token", False):
        raise HTTPException(401, "Anmeldung erforderlich")
    return owner


def _owner_preferences(owner):
    # Legacy flat preferences have no owner; do not expose them to another user.
    from myai.api.prefs_routes import _load

    raw = _load()
    users = raw.get("_users")
    return dict(users.get(owner, {})) if isinstance(users, dict) and isinstance(users.get(owner), dict) else {}
