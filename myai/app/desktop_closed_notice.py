"""Opt-in device reminders containing only UTC instants and opaque revisions."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from tempfile import mkstemp
from threading import RLock

from myai.app.backup_journal import _is_link, _sync_dir
from myai.app.desktop_notice import notice_command, notify_desktop

FILENAME = 'briefing-desktop-notices.json'
HORIZON_DAYS = 30
_LIMIT = 24 * 1024
_MAX_PLANS = 32
lock = RLock()


def path_for_app():
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return None
    directory = os.environ.get('MYAI_DEMO_DATA_DIR')
    return Path(directory) / FILENAME if directory else None


def load(path):
    if path is None or _is_link(path) or not path.is_file():
        return {}
    try:
        with path.open('rb') as source:
            content = source.read(_LIMIT + 1)
        if len(content) > _LIMIT:
            return {}
        data = json.loads(content)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or len(data) > _MAX_PLANS:
        return {}
    plans = {}
    for revision, plan in data.items():
        if (
            not re.fullmatch('[a-f0-9]{32}', revision)
            or not isinstance(plan, dict)
            or set(plan) != {'at', 'through'}
            or type(plan['through']) is not int
            or not 0 <= plan['through'] < 2**40
            or not isinstance(plan['at'], list)
            or len(plan['at']) > HORIZON_DAYS
            or not all(type(value) is int and 0 < value < 2**40 for value in plan['at'])
        ):
            return {}
        plans[revision] = plan
    return plans


def save(path, plans):
    if _is_link(path):
        raise OSError('Der Hinweisordner ist verlinkt.')
    if not plans:
        if path.exists():
            path.unlink()
            _sync_dir(path.parent)
        return
    if len(plans) > _MAX_PLANS:
        raise ValueError('Zu viele Desktop-Briefinghinweise auf diesem Gerät.')
    fd, filename = mkstemp(prefix='.myai-briefing-', dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as target:
            json.dump(plans, target, separators=(',', ':'))
            target.flush()
            os.fsync(target.fileno())
        temporary.replace(path)
        _sync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def mark(path, revision, instant):
    """Claim an occurrence and return the previous cursor."""
    with lock:
        plans = load(path)
        plan = plans.get(revision)
        if plan is None:
            return True, 0
        previous = plan['through']
        if instant <= previous:
            return False, previous
        plan['through'] = instant
        save(path, plans)
        return True, previous


def release(path, revision, previous):
    with lock:
        plans = load(path)
        plan = plans.get(revision)
        if plan is not None and plan['through'] != previous:
            plan['through'] = previous
            save(path, plans)


def deliver_due(directory, now=None):
    """The desktop timer has the exclusive profile lock and no database key."""
    if notice_command() is None:
        return False
    now = int((now or datetime.now(timezone.utc)).timestamp())
    path = directory / FILENAME
    with lock:
        plans = load(path)
        updated = {}
        for revision, plan in plans.items():
            instant = max((at for at in plan['at'] if now - 3600 < at <= now), default=0)
            updated[revision] = {**plan, 'through': max(instant, plan['through'])}
        if updated == plans:
            return False
        save(path, updated)
        outcome = notify_desktop(locked=True)
        if outcome is False:
            save(path, plans)
        return outcome is True
