"""Filter provider-owned mail and keep pagination bound to the local owner."""

import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import getaddresses
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException

GRAPH = 'https://graph.microsoft.com/v1.0/me'
GRAPH_PATHS = {
    'all': '/messages',
    **{folder: f'/mailFolders/{folder}/messages' for folder in ('inbox', 'sentitems', 'drafts')},
}
GMAIL_LABELS = {'inbox': 'INBOX', 'sentitems': 'SENT', 'drafts': 'DRAFT'}
GRAPH_FIELDS = 'id,subject,from,receivedDateTime,isRead,hasAttachments,bodyPreview'
_cursors = OrderedDict()


def sender_address(value):
    parsed = getaddresses([value or ''])
    if len(parsed) == 1:
        return parsed[0][1].lower()
    return ''


def date_received(value):
    try:
        instant = datetime.fromisoformat(value)
        return instant.astimezone(timezone.utc) if instant.tzinfo else None
    except (ValueError, TypeError):
        return None


def _phrase(value):
    return re.sub(r'[\\"{}()\[\]:<>\r\n]', ' ', value).strip()


def _quoted(value):
    return '"' + _phrase(value) + '"'


@dataclass(frozen=True)
class Filters:
    query: str = ''
    sender: str = ''
    subject: str = ''
    folder: str = 'all'
    unread: bool = False
    attachments: bool = False
    start: datetime | None = None
    end: datetime | None = None
    sender_name: str = ''

    def gmail(self, limit):
        params = {'maxResults': limit, 'includeSpamTrash': 'false'}
        if label := GMAIL_LABELS.get(self.folder):
            params['labelIds'] = [label]
        words = [self.query.strip()]
        if self.sender or self.sender_name:
            words.append('from:' + _quoted(self.sender or self.sender_name))
        if self.subject:
            words.append('subject:' + _quoted(self.subject))
        if self.unread:
            params.setdefault('labelIds', []).append('UNREAD')
        if self.attachments:
            words.append('has:attachment')
        if self.start:
            words.append(f'after:{int(self.start.timestamp()) - 1}')
        if self.end:
            words.append(f'before:{int(self.end.timestamp())}')
        if query := ' '.join(word for word in words if word):
            params['q'] = query
        return params

    def outlook(self, limit):
        params = {'$select': GRAPH_FIELDS, '$top': limit}
        if self.query.strip() or self.subject or self.sender_name:
            # Graph's text search has its own query syntax. Apply the other
            # filters to the returned metadata on this and every next page.
            terms = [_phrase(self.query)] if self.query.strip() else []
            if self.subject:
                terms.append('subject:' + _quoted(self.subject))
            if self.sender_name or self.sender:
                terms.append('from:' + _quoted(self.sender_name or self.sender))
            params['$search'] = '"' + ' AND '.join(terms) + '"'
            return params
        clauses = []
        if self.start:
            clauses.append(f'receivedDateTime ge {self.start.isoformat()}')
        if self.end:
            clauses.append(f'receivedDateTime lt {self.end.isoformat()}')
        if self.sender:
            clauses.append("from/emailAddress/address eq '" + self.sender.replace("'", "''") + "'")
        if self.unread:
            clauses.append('isRead eq false')
        if self.attachments:
            clauses.append('hasAttachments eq true')
        if clauses:
            if not (self.start or self.end):
                clauses.insert(0, 'receivedDateTime ge 1900-01-01T00:00:00Z')
            params['$filter'] = ' and '.join(clauses)
        params['$orderby'] = 'receivedDateTime desc'
        return params

    def matches(self, row, *, provider_dates=False):
        if self.sender and sender_address(row['from']) != self.sender:
            return False
        if self.sender_name:
            sender = ' '.join((row.get('from_name') or row['from']).casefold().split())
            if not re.search(r'(?<!\w)' + re.escape(self.sender_name.casefold()) + r'(?!\w)', sender):
                return False
        if self.subject and self.subject.casefold() not in row['subject'].casefold():
            return False
        if self.unread and row.get('unread') is not True:
            return False
        if self.attachments and row.get('has_attachments') is False:
            return False
        if not (self.start or self.end):
            return True
        if date := date_received(row.get('received')):
            return (not self.start or date >= self.start) and (not self.end or date < self.end)
        # The Gmail metadata response may omit internalDate. The search was
        # already limited by Gmail's own received-time filter in that case.
        return provider_dates


def graph_continuation(value, folder):
    if not isinstance(value, str) or len(value) > 8192:
        raise ValueError('Ungültiger Microsoft-Seitenzeiger')
    received = urlsplit(value)
    expected = urlsplit(GRAPH + GRAPH_PATHS[folder])
    if (
        (received.scheme, received.netloc, received.path.lower())
        != (expected.scheme, expected.netloc, expected.path.lower())
        or received.fragment
        or not received.query
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError('Ungültiger Microsoft-Seitenzeiger')
    return parse_qsl(received.query, keep_blank_values=True, max_num_fields=20, strict_parsing=True)


def remember_next(binding, continuation):
    if not continuation:
        return None
    now = time.monotonic()
    while _cursors and (len(_cursors) >= 256 or next(iter(_cursors.values()))[0] <= now):
        _cursors.popitem(last=False)
    cursor = secrets.token_urlsafe(24)
    _cursors[cursor] = (now + 600, binding, continuation)
    return cursor


def resume(cursor, binding):
    state = _cursors.get(cursor)
    if state is None or state[0] <= time.monotonic() or state[1] != binding:
        raise HTTPException(409, 'Diese Ergebnisseite ist abgelaufen. Bitte neu suchen.')
    return state[2]
