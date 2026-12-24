"""Nachfassen: did the answer come? Reads the mailboxes itself, never asks a model and changes nothing.

With a sent mail to hold on to (its Message-ID and the provider's conversation) only a mail that answers it counts.
With just an address MyAI can say that a mail came, not that it is the awaited answer. A mailbox that could not be
read to the end is named: then „keine Antwort“ is not claimed. That includes an IMAP mailbox with no folder for all
mail, where only the inbox is searched. A mail counts only when its sender is exactly the awaited address (parsed, never
a part of a text) and, with a sent mail to hold on to, its headers or conversation also lead to that mail.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re

import httpx
from fastapi import HTTPException

from myai import mail_accounts
from myai.base.database import EmailAccount
from myai.mail_search import Filters, sender_address
import myai.base.database as _database

PAGE, PAGES = 25, 4
SENT_SHOWN = 8
_MESSAGE_ID = re.compile(r'<[^<>\s]{1,900}>')
_NO_ANSWER = (HTTPException, httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError)


@dataclass
class Checked:
    answered: bool = False  # a mail that answers the one waited for
    seen: bool = False  # some mail from the address
    mailboxes: int = 0
    unread: list = field(default_factory=list)  # names of mailboxes not read (to the end)


def mailboxes(owner):
    """Mailboxes only; send and change permissions share the 'mail-' prefix."""
    with _database.SessionLocal() as db:
        rows = db.query(EmailAccount).filter_by(owner=owner, enabled=True).filter(EmailAccount.id.like('mail-%'))
        return [(row.id, row.name or 'Mailkonto') for row in rows if mail_accounts._ACCOUNT_ID.fullmatch(row.id)]


async def _read_head(provider, access, message_id):
    """What ties a mail to its conversation: its own id, the ids it answers, the provider's conversation."""
    if provider == mail_accounts.IMAP:
        from myai import mail_imap

        head, received = await asyncio.to_thread(mail_imap.headers, access, message_id)
        fields = {
            name: ' '.join(map(str, head.get_all(name, []))) for name in ('Message-ID', 'In-Reply-To', 'References')
        }
        return {
            'message_id': _first_id(fields['Message-ID']),
            'answers': _ids(fields['In-Reply-To'] + ' ' + fields['References']),
            'thread': '',
            'subject': mail_imap._header(head.get('Subject')),
            'received': received,
        }
    if provider == 'google':
        wanted = ['Message-ID', 'In-Reply-To', 'References', 'Subject']
        row = await mail_accounts._get(
            provider, access, message_id=message_id, params={'format': 'metadata', 'metadataHeaders': wanted}
        )
        fields = {}
        for entry in (row.get('payload') or {}).get('headers') or ():
            name = str(entry.get('name') or '').lower()
            fields[name] = f'{fields.get(name, "")} {entry.get("value") or ""}'.strip()
        return {
            'message_id': _first_id(fields.get('message-id', '')),
            'answers': _ids(fields.get('in-reply-to', '') + ' ' + fields.get('references', '')),
            'thread': str(row.get('threadId') or ''),
            'subject': fields.get('subject', ''),
            'received': mail_accounts._gmail_meta(row)['received'],
        }
    chosen = 'id,subject,conversationId,internetMessageId,receivedDateTime,internetMessageHeaders'
    row = await mail_accounts._get(provider, access, message_id=message_id, params={'$select': chosen})
    answers = ' '.join(
        str(entry.get('value') or '')
        for entry in row.get('internetMessageHeaders') or ()
        if str(entry.get('name') or '').lower() in ('in-reply-to', 'references')
    )
    return {
        'message_id': _first_id(str(row.get('internetMessageId') or '')),
        'answers': _ids(answers),
        'thread': str(row.get('conversationId') or ''),
        'subject': str(row.get('subject') or ''),
        'received': str(row.get('receivedDateTime') or ''),
    }


def _ids(text):
    return _MESSAGE_ID.findall(text or '')


def _first_id(text):
    return next(iter(_ids(text)), '')


async def _read_covers(provider, access):
    """Whether a search of this mailbox reaches all of its mail, not only the inbox."""
    if provider != mail_accounts.IMAP:
        return True
    from myai import mail_imap

    return await asyncio.to_thread(mail_imap.covers_all_mail, access)


async def _covers_all(owner, account_id):
    return await mail_accounts._read_with_token(owner, account_id, _read_covers)


async def _head(owner, account_id, message_id):
    mail_accounts._require_message_id(message_id)
    return await mail_accounts._read_with_token(owner, account_id, _read_head, message_id)


def _allowed(owner, account_id):
    if not mail_accounts.mail_reading_allowed(owner):
        raise HTTPException(409, 'MyAI darf deine Mails nicht lesen. Einschalten im Mailbereich unter ⋯.')
    if account_id not in dict(mailboxes(owner)):
        raise HTTPException(404, 'Dieses Postfach gibt es nicht mehr.')


async def anchor(owner, account_id, message_id):
    """The sent mail whose answer is awaited, as the automation keeps it: JSON text and when the mail went out."""
    _allowed(owner, account_id)
    try:
        head = await _head(owner, account_id, message_id)
    except HTTPException:
        raise
    except _NO_ANSWER:
        raise HTTPException(502, 'Die Mail, auf die du wartest, ließ sich nicht lesen. Bitte noch einmal.') from None
    if not head['message_id'] and not head['thread']:
        raise HTTPException(
            409, 'Diese Mail lässt sich keiner Unterhaltung zuordnen. Bitte ohne bestimmte Mail anlegen.'
        )
    kept = {
        'account': account_id,
        'id': message_id,
        'message_id': head['message_id'],
        'thread': head['thread'],
        'subject': ' '.join(head['subject'].split())[:200] or '(ohne Betreff)',
    }
    return json.dumps(kept, ensure_ascii=False), _moment(head['received'])


def _moment(text):
    try:
        moment = datetime.fromisoformat(str(text).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


async def sent_to(owner, address):
    """The newest mails the person sent to this address, to choose the one whose answer is awaited."""
    if not mail_accounts.mail_reading_allowed(owner):
        return {'mails': [], 'unread': []}
    mails, unread = [], []
    for account_id, name in mailboxes(owner):
        try:
            rows, _ = await mail_accounts.message_page(
                owner, account_id, Filters(query=address, folder='sentitems'), SENT_SHOWN
            )
        except _NO_ANSWER:
            unread.append(name)
            continue
        for row in rows:
            mails.append(
                {
                    'account': account_id,
                    'id': row['id'],
                    'subject': ' '.join(str(row.get('subject') or '').split())[:200] or '(ohne Betreff)',
                    'date': row.get('received') or '',
                }
            )
    mails.sort(key=lambda mail: mail['date'], reverse=True)
    return {'mails': mails[:SENT_SHOWN], 'unread': unread}


async def check(owner, sender, since, mail=None, only=''):
    """Look through every mailbox, or the one chosen (``only``), all folders: an archived or sorted answer counts
    as well."""
    boxes = [box for box in mailboxes(owner) if not only or box[0] == only]
    result = Checked(mailboxes=len(boxes))
    for account_id, name in boxes:
        try:
            whole = await _look(owner, account_id, sender, since, mail, result)
            # Searched in full only if the mailbox lets all of its mail be searched; else this is the inbox alone.
            if whole and not (result.answered or (result.seen and not mail)):
                whole = await _covers_all(owner, account_id)
        except _NO_ANSWER:
            whole = False
        if result.answered or (result.seen and not mail):
            return result
        if not whole:
            result.unread.append(name)
    return result


async def _look(owner, account_id, sender, since, mail, result):
    """One mailbox; False when there is more than could be looked through."""
    sender = sender.strip().lower()
    filters, continuation = Filters(sender=sender, folder='all', start=since), None
    for _ in range(PAGES):
        rows, continuation = await mail_accounts.message_page(
            owner, account_id, filters, PAGE, *([continuation] if continuation else [])
        )
        # Whatever the provider's search found, only the exact sender counts, never a part of an address or a name.
        rows = [row for row in rows if sender_address(row.get('from')) == sender]
        result.seen = result.seen or bool(rows)
        if rows and not mail:
            return True
        for row in rows:
            head = await _head(owner, account_id, row['id'])
            if mail['message_id'] and head['message_id'] == mail['message_id']:
                continue  # the awaited mail itself is no answer
            same_thread = mail['thread'] and mail['account'] == account_id and head['thread'] == mail['thread']
            if same_thread or (mail['message_id'] and mail['message_id'] in head['answers']):
                result.answered = True
                return True
        if not continuation:
            return True
    return False
