"""Unread mails from people that MyAI has already loaded, for the start page.

The start page never asks a mailbox. It shows what was read anyway (the Mail window, the morning briefing, rules),
kept in memory only: a restart forgets it, and the next look at the inbox fills it again.
"""

from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
import re

# Unread mails older than this are no longer „needs an answer“.
DAYS = 3
_AUTOMATED = re.compile(
    r'(?:^|[._+-])(?:no-?reply|do-?not-?reply|donotreply|newsletter|notifications?|mailer-daemon|postmaster|bounces?)'
    r'(?:[._+-]|$)',
    re.IGNORECASE,
)

_seen: dict[tuple[str, str], list[dict]] = {}


def from_person(row):
    """(name, address) of a mail row sent by a person, else None."""
    name, address = parseaddr(str(row.get('from') or ''))
    if not address or _AUTOMATED.search(address.split('@')[0]):
        return None
    return str(row.get('from_name') or name or address), address.lower()


def note(owner, account_id, filters, continuation, rows):
    """Remember the unread mails of a first inbox page. A search or a later page says nothing about the inbox."""
    if continuation is not None or filters.folder not in ('inbox', 'all'):
        return
    if filters.query or filters.sender or filters.subject or filters.attachments or filters.end:
        return
    found = []
    for row in rows:
        if not isinstance(row, dict) or not row.get('unread'):
            continue
        person = from_person(row)
        if person is None:
            continue
        found.append(
            {
                'id': str(row.get('id') or ''),
                'account': account_id,
                'name': person[0],
                'subject': str(row.get('subject') or '').strip() or '(ohne Betreff)',
                'received': str(row.get('received') or ''),
            }
        )
    _seen[owner, account_id] = found


def forget(owner, account_id, message_id):
    """The person moved, deleted or marked this mail: it asks for nothing any more."""
    found = _seen.get((owner, account_id))
    if found:
        _seen[owner, account_id] = [item for item in found if item['id'] != message_id]


def _received(item):
    try:
        value = datetime.fromisoformat(item['received'].replace('Z', '+00:00'))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def recent(owner, account_ids, now):
    """The newest first, of these mailboxes."""
    found = []
    for account_id in account_ids:
        for item in _seen.get((owner, account_id), ()):
            received = _received(item)
            if received is not None and now - received <= timedelta(days=DAYS):
                found.append((received, item))
    return [item for _, item in sorted(found, key=lambda pair: pair[0], reverse=True)]
