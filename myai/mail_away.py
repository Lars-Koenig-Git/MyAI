"""Abwesenheit (Laien-Durchklicken 3, Paket C): MyAI answers new mail by itself while you are away.

It is the first thing MyAI sends without a click, so it is held tight:

- A fixed text the person wrote. No model reads the mail or writes the answer: a mail cannot steer it, it costs
  nothing.
- One approval („Ja, so einrichten“) for exactly this automation, this mailbox and its sender address, this text and
  this period. The server keeps its fingerprint (``approval``) and checks it right before every answer; any change of
  text, period or mailbox needs a new one. Only mail that came after the approval is answered. The one exception:
  the same mailbox connected anew (Google's sign-in, then an app password) keeps it, as long as address, signature,
  text and period are exactly the approved ones (``move_account``).
- No answer to own addresses, automatic mail (``Auto-Submitted`` other than ``no``, ``X-Auto-Response-Suppress``),
  bulk and list mail (``Precedence: bulk/list/junk``, ``List-Id``, ``List-Unsubscribe``, ``List-Post``),
  noreply/mailer-daemon/postmaster, bounces (``Return-Path: <>``), an empty or unclear sender, spam (only the inbox
  is read, ``X-Spam-Flag``) and mail outside the period – RFC 3834 as the model. The answer itself goes out with
  ``Auto-Submitted: auto-replied``.
- Each sender (the normalised address the answer goes to) at most once per automation; at most 30 answers an hour
  and 200 a day for the person, then the automation stops and says why.
- Sent only over the existing way (``mail_send.send_automatic_reply``: send permission, reply source, ledger).
  After the period it ends by itself; „Alle anhalten“ and its own switch hold it.

Storage: rows of ``pending_external_actions`` on this device, like the mail rules. Neither the device sync nor a
backup carries that table, so an approval never travels to another device and sends there: only the device where it
was set up answers, and only while MyAI runs there.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from email.errors import MessageError
from email.headerregistry import Address
from email.utils import getaddresses
import hashlib
import hmac
import json
import logging
import re
import threading
import unicodedata
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from myai import mail_html, mail_signature
from myai.app.backup_gate import BackupBusy, gate
from myai.automation_pause import paused, paused_owners
from myai.base.database import EmailAccount, PendingExternalAction, SessionLocal
from myai.mail_accounts import (
    IMAP,
    MailReadReconnect,
    MailReadThrottled,
    READ_RECONNECT_REQUIRED,
    _get,
    _managed,
    _owner,
    _read_with_token,
    _require_message_id,
    mail_reading_allowed,
    message_page,
)
from myai.mail_search import Filters, date_received

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
logger = logging.getLogger(__name__)

AWAY = 'managed_mail_away'
_ITEM = 'managed_mail_away_item'  # one per inbox mail looked at: queued, answered, skipped or failed
_SENDER = 'managed_mail_away_sender'  # one per address answered: sending, sent or unknown (never twice)
# One per answer, with the time it was settled, per mailbox: the sliding window of the limits. It belongs to the
# mailbox (its verified address), not to the automation or to one connection: editing, switching, deleting, setting
# up anew or connecting the mailbox again never empties it. An answer still being sent counts however long it takes.
_WINDOW = 'managed_mail_away_window'
MAX_PER_PERSON = 5
MAX_DAYS = 92
MAX_TEXT = 4000
HOUR_LIMIT = 30
DAY_LIMIT = 200
_SCAN_EVERY = timedelta(seconds=60)
_PAGE = 25
_ITEMS_PER_TURN = 10
_READ_RETRIES = 3
_WAIT = timedelta(minutes=2)
_TICK_SECONDS = 15
_cycle = asyncio.Lock()
_claiming = threading.Lock()  # counting the window and noting the answer happen as one step

READING_OFF = 'Wartet: MyAI darf deine Mails nicht lesen. Einschalten im Mailbereich unter ⋯ → „Was darf MyAI?“.'
NOT_APPROVED = (
    'Angehalten: Absenderadresse oder Signatur haben sich geändert. Bitte unter ⋯ → „Bearbeiten“ neu bestätigen.'
)


def _limit_note(window):
    # Read when the note is made, so that tests may lower the limits.
    if window == timedelta(hours=1):
        return (
            f'Wartet: In der letzten Stunde gingen {HOUR_LIMIT} Antworten hinaus. '
            'Weitere schickt MyAI in der nächsten Stunde.'
        )
    return (
        f'Wartet: In den letzten 24 Stunden gingen {DAY_LIMIT} Antworten hinaus. Weitere schickt MyAI am nächsten Tag.'
    )


_NOREPLY = re.compile(
    r'(?:no|do[-_.]?not)[-_.]?reply|mailer[-_.]?daemon|postmaster',
    re.I,
)
_ADDRESS = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]')
# What a decision needs of a mail's head; nothing of its text is read.
HEADERS = (
    'From',
    'Return-Path',
    'Auto-Submitted',
    'Precedence',
    'List-Id',
    'List-Unsubscribe',
    'List-Post',
    'X-Auto-Response-Suppress',
    'X-Spam-Flag',
)


def _now():
    return datetime.now(timezone.utc)


def _naive(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def approval(owner, rule_id, account_id, sender, settings):
    """The fingerprint of what the person approved: automation, mailbox, sender address, signature, text, period."""
    value = {
        'what': 'myai-abwesenheit-2',
        'owner': owner,
        'id': rule_id,
        'account': account_id,
        'sender': str(sender or '').casefold(),
        # The signature goes out under the text: another one is another answer and asks again.
        'signature': mail_signature.get(owner, account_id)[1],
        'start': settings['start'],
        'end': settings['end'],
        'text': settings['text'],
    }
    return hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()


def text_html(text):
    """The person's plain text as the mail editor's HTML: a paragraph per block, line breaks kept."""
    blocks = [block.strip('\n') for block in re.split(r'\n[ \t]*\n', text.strip())]
    return ''.join(mail_html.text_html(block) for block in blocks if block.strip())


# ---- Which mail gets an answer (RFC 3834 as the model) -------------------------------------------------------


def sender_key(address):
    """One spelling per mailbox for „once per sender“, the limits and own addresses: Unicode and case evened out,
    a „+tag“ of the local part taken off (anna+1@ and Anna+2@ are the one anna@)."""
    value = unicodedata.normalize('NFKC', str(address or '')).strip().casefold()
    local, at, domain = value.rpartition('@')
    if not at:
        return value
    return f"{local.split('+', 1)[0] or local}@{domain}"


def _addresses(values):
    """The addresses of one header; None when it is missing more than once, unclear or invalid."""
    if len(values) != 1:
        return None
    found = getaddresses(values)
    result = []
    for _, address in found:
        address = address.strip().lower()
        if not address or not _ADDRESS.fullmatch(address):
            return None
        try:
            Address(addr_spec=address)
        except (ValueError, MessageError, IndexError):
            return None
        result.append(address)
    return result or None


def _first(headers, name):
    values = headers.get(name.lower()) or []
    return str(values[0]).strip() if values else ''


def decide(info, settings, own):
    """(reason, address): reason is why this mail gets no answer, else None and the address the answer goes to."""
    headers = info['headers']
    if not info.get('inbox', True):
        return 'spam', None
    received = date_received(info.get('received'))
    if received is None:
        return 'time', None
    if received < datetime.fromisoformat(settings['answer_from']) or received >= datetime.fromisoformat(
        settings['end']
    ):
        return 'period', None
    automatic = _first(headers, 'Auto-Submitted').split(';', 1)[0].strip().lower()
    if automatic and automatic != 'no':
        return 'automatic', None
    suppress = {part.strip().lower() for part in _first(headers, 'X-Auto-Response-Suppress').split(',')}
    if suppress & {'all', 'oof', 'autoreply'}:
        return 'automatic', None
    if _first(headers, 'Precedence').lower() in {'bulk', 'list', 'junk'}:
        return 'list', None
    if any(headers.get(name) for name in ('list-id', 'list-unsubscribe', 'list-post')):
        return 'list', None
    if _first(headers, 'X-Spam-Flag').lower() == 'yes':
        return 'spam', None
    if _first(headers, 'Return-Path').replace(' ', '') == '<>':
        return 'bounce', None
    # The answer goes only to the From address; a Reply-To is never followed (it could name anyone).
    sender = _addresses(headers.get('from') or [])
    if not sender or len(sender) != 1:
        return 'sender', None
    key = sender_key(sender[0])
    if key in {sender_key(address) for address in own}:
        return 'own', None
    if _NOREPLY.search(key.split('@', 1)[0]):
        return 'noreply', None
    return None, sender[0]


def _own_addresses(db, owner):
    return {
        str(address).strip().lower()
        for (address,) in db.query(EmailAccount.from_address).filter(EmailAccount.owner == owner)
        if address
    }


async def _read_headers(provider, access, message_id):
    if provider == IMAP:
        from myai import mail_imap

        message, received = await asyncio.to_thread(mail_imap.headers, access, message_id)
        values = {name.lower(): [str(value)[:2000] for value in message.get_all(name, [])] for name in HEADERS}
        return {'headers': values, 'received': received, 'inbox': True}
    if provider == 'google':
        row = await _get(
            provider, access, message_id=message_id, params={'format': 'metadata', 'metadataHeaders': list(HEADERS)}
        )
        values = {}
        for item in (row.get('payload') or {}).get('headers') or []:
            if isinstance(item, dict) and str(item.get('name', '')).lower() in {name.lower() for name in HEADERS}:
                values.setdefault(str(item['name']).lower(), []).append(str(item.get('value', ''))[:2000])
        instant = row.get('internalDate')
        received = (
            datetime.fromtimestamp(int(instant) / 1000, timezone.utc).isoformat()
            if isinstance(instant, str) and re.fullmatch(r'[0-9]{1,14}', instant)
            else None
        )
        labels = row.get('labelIds') or []
        return {'headers': values, 'received': received, 'inbox': 'INBOX' in labels and 'SPAM' not in labels}
    row = await _get(
        provider,
        access,
        message_id=message_id,
        params={'$select': 'id,receivedDateTime,internetMessageHeaders'},
    )
    values = {}
    for item in row.get('internetMessageHeaders') or []:
        if isinstance(item, dict) and str(item.get('name', '')).lower() in {name.lower() for name in HEADERS}:
            values.setdefault(str(item['name']).lower(), []).append(str(item.get('value', ''))[:2000])
    return {'headers': values, 'received': str(row.get('receivedDateTime') or '')[:100] or None, 'inbox': True}


async def message_headers(owner, account_id, message_id):
    """The head of one mail and when it arrived; the text is never read."""
    _require_message_id(message_id)
    try:
        return await _read_with_token(owner, account_id, _read_headers, message_id)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Die Nachricht konnte nicht gelesen werden') from None


# ---- Storage -----------------------------------------------------------------------------------------------------


def mailbox_key(address):
    """What the limits of a mailbox hang on: its verified address, one spelling, not the connection or the rule."""
    return hashlib.sha256(json.dumps(['away-mailbox', sender_key(address)]).encode()).hexdigest()


def _rules(db, owner):
    return db.query(PendingExternalAction).filter_by(owner=owner, domain=AWAY)


def _rule(db, owner, rule_id):
    row = _rules(db, owner).filter_by(id=rule_id).first()
    if row is None:
        raise HTTPException(404, 'Abwesenheit nicht gefunden')
    return row


def _sent(db, owner, rule_id):
    return (
        db.query(func.count(PendingExternalAction.id))
        .filter_by(owner=owner, domain=_SENDER, action=rule_id, status='sent')
        .scalar()
    )


def _forget_rows(db, owner, rule_id):
    db.query(PendingExternalAction).filter(
        PendingExternalAction.owner == owner,
        PendingExternalAction.domain.in_((_ITEM, _SENDER)),
        PendingExternalAction.action == rule_id,
    ).delete(synchronize_session=False)


def forget_owner(db, owner):
    """The person is deleted: every Abwesenheit, mail noted, sender answered and place of the limits goes."""
    db.query(PendingExternalAction).filter(
        PendingExternalAction.owner == owner,
        PendingExternalAction.domain.in_((AWAY, _ITEM, _SENDER, _WINDOW)),
    ).delete(synchronize_session=False)


def forget_account(db, owner, account_id):
    """The mailbox is disconnected: its Abwesenheit goes with it."""
    for row in _rules(db, owner).filter_by(session_id=account_id).all():
        _forget_rows(db, owner, row.id)
        db.delete(row)


def move_account(db, owner, old_id, new_id, address):
    """The same mailbox is connected anew: its Abwesenheit goes on there. None, or what happened with it.

    'moved': it goes on (or stays paused) as approved. 'confirm': something the approval covers differs, so it waits
    for a new one. 'stays': the new connection may not send. Senders answered before stay answered.
    """
    now = _now()

    def current(account_id):
        rows = _rules(db, owner).filter_by(session_id=account_id).filter(PendingExternalAction.status != 'done')
        return [row for row in rows if datetime.fromisoformat(json.loads(row.payload)['end']) > now]

    (row, *_) = current(old_id) or [None]
    if row is None or current(new_id):
        return None

    def sender(account_id):
        try:
            return _sender(db, owner, account_id)
        except HTTPException:
            return None

    new_sender = sender(new_id)
    if new_sender is None:
        return 'stays'
    settings = json.loads(row.payload)
    approved = (
        str(sender(old_id) or '').casefold() == new_sender.casefold() == address.casefold()
        and hmac.compare_digest(approval(owner, row.id, old_id, new_sender, settings), settings['approval'])
        and mail_signature.get(owner, old_id)[1] == mail_signature.get(owner, new_id)[1]
        and row.error != NOT_APPROVED
    )
    # Mails noted under the old connection cannot be told from the ones of the new: only mail from now on.
    db.query(PendingExternalAction).filter_by(owner=owner, domain=_ITEM, action=row.id).delete()
    for key in ('continuation', 'scan_end', 'last_check', 'retry_at'):
        settings.pop(key, None)
    settings.update(
        answer_from=max(datetime.fromisoformat(settings['start']), now).isoformat(),
        through=now.isoformat(),
        revision=uuid.uuid4().hex,
    )
    row.error = None
    if approved:
        settings['approval'] = approval(owner, row.id, new_id, new_sender, settings)
    else:
        row.status, row.error = 'paused', NOT_APPROVED
    row.session_id = new_id
    row.payload = json.dumps(settings, ensure_ascii=False)
    db.flush()
    return 'moved' if approved else 'confirm'


def _view(row, settings, names, sent, reading, now):
    over = row.status == 'done' or now >= datetime.fromisoformat(settings['end'])
    error = row.error
    if not error and row.status == 'enabled' and not over and not reading:
        error = READING_OFF
    return {
        'id': row.id,
        'account_id': row.session_id,
        'account_name': names.get(row.session_id) or 'Postfach',
        'start': settings['start'],
        'end': settings['end'],
        'text': settings['text'],
        'enabled': row.status == 'enabled' and not over,
        'over': over,
        'sent': sent,
        'error': error,
    }


# ---- Routes ------------------------------------------------------------------------------------------------------


class AwayInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    account_id: str = Field(pattern=r'^mail-[a-f0-9]{64}$')
    start: datetime
    end: datetime
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    id: str | None = Field(default=None, pattern=r'^[a-f0-9]{32}$')


class AwaySave(AwayInput):
    id: str = Field(pattern=r'^[a-f0-9]{32}$')
    approval: str = Field(pattern=r'^[a-f0-9]{64}$')


class AwayState(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


def _checked(body, now):
    if body.start.tzinfo is None or body.end.tzinfo is None:
        raise HTTPException(422, 'Bitte Beginn und Ende mit Uhrzeit angeben.')
    start, end = body.start.astimezone(timezone.utc), body.end.astimezone(timezone.utc)
    if end <= start:
        raise HTTPException(422, 'Das Ende muss nach dem Beginn liegen.')
    if end <= now:
        raise HTTPException(422, 'Das Ende liegt schon in der Vergangenheit.')
    if end - start > timedelta(days=MAX_DAYS):
        raise HTTPException(422, f'Eine Abwesenheit geht höchstens {MAX_DAYS} Tage.')
    text = body.text.replace('\r\n', '\n').replace('\r', '\n').strip()
    if not text:
        raise HTTPException(422, 'Bitte einen Antworttext schreiben.')
    if _CONTROL.search(text):
        raise HTTPException(422, 'Der Antworttext enthält ungültige Zeichen.')
    return {'start': start.isoformat(), 'end': end.isoformat(), 'text': text}


def _sender(db, owner, account_id):
    """The address answers go out from; the form explains how to allow sending when it is missing."""
    from myai.mail_send import _grant

    return _grant(db, owner, account_id).from_address


def _prepare(db, owner, body, now):
    _managed(db, owner, body.account_id)
    settings = _checked(body, now)
    rules = _rules(db, owner)
    if body.id is not None:
        _rule(db, owner, body.id)
    elif rules.count() >= MAX_PER_PERSON:
        raise HTTPException(409, f'Es sind höchstens {MAX_PER_PERSON} Abwesenheiten möglich. Bitte eine alte löschen.')
    for row in rules.filter_by(session_id=body.account_id).filter(PendingExternalAction.status != 'done'):
        other = json.loads(row.payload)
        if row.id != body.id and datetime.fromisoformat(other['end']) > now:
            raise HTTPException(409, 'Für dieses Postfach gibt es schon eine Abwesenheit. Bitte diese bearbeiten.')
    return settings, _sender(db, owner, body.account_id)


@router.get('/away')
def list_away(owner=Depends(_owner)):
    """Every Abwesenheit of this person on this device, for Automationen."""
    now = _now()
    reading = mail_reading_allowed(owner)
    with SessionLocal() as db:
        names = {row.id: row.name for row in db.query(EmailAccount).filter_by(owner=owner)}
        rows = _rules(db, owner).order_by(PendingExternalAction.created_at).all()
        return {
            'away': [
                _view(row, json.loads(row.payload), names, _sent(db, owner, row.id), reading, now)
                for row in rows
                if row.session_id in names
            ]
        }


@router.post('/away/check')
def check_away(body: AwayInput, owner=Depends(_owner)):
    """Before „Ja, so einrichten“: everything checked, and the fingerprint the approval is for."""
    now = _now()
    with SessionLocal() as db:
        settings, sender = _prepare(db, owner, body, now)
    rule_id = body.id or uuid.uuid4().hex
    return {
        'id': rule_id,
        'approval': approval(owner, rule_id, body.account_id, sender, settings),
        'sender': sender,
        **settings,
    }


def _approved(owner, body, settings, sender):
    expected = approval(owner, body.id, body.account_id, sender, settings)
    if not hmac.compare_digest(expected, body.approval):
        raise HTTPException(409, 'Die Angaben haben sich geändert. Bitte noch einmal bestätigen.')


@router.post('/away', status_code=201)
def add_away(body: AwaySave, owner=Depends(_owner)):
    now = _now()
    with SessionLocal() as db:
        if db.get(PendingExternalAction, body.id) is not None:
            raise HTTPException(409, 'Diese Abwesenheit gibt es schon.')
        settings, sender = _prepare(db, owner, body.model_copy(update={'id': None}), now)
        _approved(owner, body, settings, sender)
        settings.update(
            approval=body.approval,
            answer_from=max(datetime.fromisoformat(settings['start']), now).isoformat(),
            through=now.isoformat(),
            revision=uuid.uuid4().hex,
        )
        row = PendingExternalAction(
            id=body.id,
            owner=owner,
            session_id=body.account_id,
            domain=AWAY,
            action='away',
            payload=json.dumps(settings, ensure_ascii=False),
            status='enabled',
        )
        db.add(row)
        db.commit()
        names = {body.account_id: _managed(db, owner, body.account_id).name}
        return _view(row, settings, names, 0, mail_reading_allowed(owner), now)


@router.put('/away/{rule_id}')
def change_away(rule_id: str, body: AwaySave, owner=Depends(_owner)):
    """Text, period or mailbox changed: a new approval, and only mail from now on is answered."""
    if body.id != rule_id:
        raise HTTPException(422, 'Ungültige Abwesenheit')
    now = _now()
    with SessionLocal() as db:
        settings, sender = _prepare(db, owner, body, now)
        _approved(owner, body, settings, sender)
        row = _rule(db, owner, rule_id)
        if row.session_id != body.account_id:
            # Another mailbox starts afresh: its senders have not been answered.
            _forget_rows(db, owner, rule_id)
        else:
            db.query(PendingExternalAction).filter_by(owner=owner, domain=_ITEM, action=rule_id).delete()
        settings.update(
            approval=body.approval,
            answer_from=max(datetime.fromisoformat(settings['start']), now).isoformat(),
            through=now.isoformat(),
            revision=uuid.uuid4().hex,
        )
        row.session_id = body.account_id
        row.payload = json.dumps(settings, ensure_ascii=False)
        # Paused by the person stays paused; paused because the approval no longer fitted runs again; a period
        # that was over starts anew with the new one.
        kept = row.status == 'paused' and row.error != NOT_APPROVED
        row.status, row.error = ('paused' if kept else 'enabled'), None
        db.commit()
        names = {body.account_id: _managed(db, owner, body.account_id).name}
        return _view(row, settings, names, _sent(db, owner, rule_id), mail_reading_allowed(owner), now)


@router.patch('/away/{rule_id}')
def switch_away(rule_id: str, body: AwayState, owner=Depends(_owner)):
    """Its own switch: on and off without a new approval; after the period it stays off."""
    now = _now()
    with SessionLocal() as db:
        row = _rule(db, owner, rule_id)
        settings = json.loads(row.payload)
        if body.enabled and (row.status == 'done' or now >= datetime.fromisoformat(settings['end'])):
            raise HTTPException(409, 'Der Zeitraum ist vorbei. Bitte unter ⋯ → „Bearbeiten“ einen neuen wählen.')
        if body.enabled and row.error == NOT_APPROVED:
            raise HTTPException(409, NOT_APPROVED.removeprefix('Angehalten: '))
        settings['revision'] = uuid.uuid4().hex
        if body.enabled:
            settings.pop('retry_at', None)
        row.payload = json.dumps(settings, ensure_ascii=False)
        row.status, row.error = ('enabled' if body.enabled else 'paused'), None
        db.commit()
        names = {row.session_id: _managed(db, owner, row.session_id).name}
        return _view(row, settings, names, _sent(db, owner, rule_id), mail_reading_allowed(owner), now)


@router.delete('/away/{rule_id}')
def delete_away(rule_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        row = _rule(db, owner, rule_id)
        _forget_rows(db, owner, rule_id)
        db.delete(row)
        db.commit()
    return {'deleted': True}


# ---- The worker --------------------------------------------------------------------------------------------------


class _Refused(Exception):
    """Right before sending: the automation may not answer now (paused, changed, over or no longer approved)."""

    def __init__(self, error=None):
        super().__init__(error or '')
        self.error = error


def _current(db, owner, rule_id, revision):
    row = _rules(db, owner).filter_by(id=rule_id, status='enabled').first()
    if row is None:
        return None, None
    settings = json.loads(row.payload)
    return (row, settings) if settings['revision'] == revision else (None, None)


def _set_error(owner, rule_id, revision, error, *, stop=False, retry_at=None):
    with SessionLocal() as db:
        row, settings = _current(db, owner, rule_id, revision)
        if row is None:
            return
        row.error = error
        if stop:
            row.status = 'paused'
            settings['revision'] = uuid.uuid4().hex
        if retry_at is not None:
            settings['retry_at'] = retry_at.isoformat()
        row.payload = json.dumps(settings, ensure_ascii=False)
        db.commit()


def _guard(owner, account_id, rule_id, revision):
    """before_send of mail_send.send_automatic_reply: asked right before the answer leaves."""

    def check(sender):
        if paused(owner):
            raise _Refused()
        with SessionLocal() as db:
            row, settings = _current(db, owner, rule_id, revision)
            if row is None or row.session_id != account_id:
                raise _Refused()
            now = _now()
            if not datetime.fromisoformat(settings['answer_from']) <= now < datetime.fromisoformat(settings['end']):
                raise _Refused()
            expected = approval(owner, rule_id, account_id, sender, settings)
            if not hmac.compare_digest(expected, settings['approval']):
                raise _Refused(NOT_APPROVED)

    return check


async def _scan(owner, account_id, rule_id, settings, now):
    through = datetime.fromisoformat(settings['through'])
    end = (
        datetime.fromisoformat(settings['scan_end'])
        if 'scan_end' in settings
        else min(now - timedelta(seconds=30), datetime.fromisoformat(settings['end']))
    )
    start = max(datetime.fromisoformat(settings['answer_from']), through - timedelta(minutes=5))
    rows, next_page = [], None
    if end > start:
        with SessionLocal() as db:
            imap = _managed(db, owner, account_id).oauth_provider == IMAP
        # IMAP searches whole days in the server's own time zone: a day more on each side for this scan only; the
        # exact moment is checked per mail (decide, the server's INTERNALDATE).
        filters = (
            Filters(folder='inbox', start=start - timedelta(days=1), end=end + timedelta(days=2))
            if imap
            else Filters(folder='inbox', start=start, end=end)
        )
        rows, next_page = await message_page(owner, account_id, filters, _PAGE, settings.get('continuation'))
    with SessionLocal() as db:
        rule, current = _current(db, owner, rule_id, settings['revision'])
        if rule is None:
            return
        for row in rows:
            _require_message_id(row['id'])
            identity = hashlib.sha256(json.dumps(['away', rule_id, row['id']]).encode()).hexdigest()
            if db.get(PendingExternalAction, identity) is not None:
                continue
            db.add(
                PendingExternalAction(
                    id=identity,
                    owner=owner,
                    session_id=account_id,
                    domain=_ITEM,
                    action=rule_id,
                    payload=json.dumps({'message_id': row['id']}),
                    status='queued',
                )
            )
            db.flush()
        if next_page and next_page != current.get('continuation'):
            current.update(continuation=next_page, scan_end=end.isoformat())
        else:
            current.pop('continuation', None)
            current.pop('scan_end', None)
            if not next_page and end > start:
                current['through'] = end.isoformat()
        current['last_check'] = now.isoformat()
        current.pop('retry_at', None)
        rule.payload = json.dumps(current, ensure_ascii=False)
        rule.error = None
        # What was looked at three days ago is past every later look (IMAP: two days more): only the queue stays.
        db.query(PendingExternalAction).filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.domain == _ITEM,
            PendingExternalAction.action == rule_id,
            PendingExternalAction.status != 'queued',
            PendingExternalAction.created_at < _naive(now - timedelta(days=3)),
        ).delete(synchronize_session=False)
        db.commit()


def _finish_item(owner, item_id, status, note=None, *, retries=None):
    with SessionLocal() as db:
        item = db.query(PendingExternalAction).filter_by(id=item_id, owner=owner, domain=_ITEM).first()
        if item is None:
            return
        payload = json.loads(item.payload)
        payload['note'] = note
        if retries is not None:
            payload['retries'] = retries
        item.payload = json.dumps(payload, ensure_ascii=False)
        item.status = status
        db.commit()


def _claim(owner, account_id, rule_id, settings, address):
    """Mark the address as answered before anything leaves; None, or why it does not get an answer now."""
    now = _now()
    identity = hashlib.sha256(json.dumps(['away-sender', rule_id, sender_key(address)]).encode()).hexdigest()
    with _claiming, SessionLocal() as db:
        rule, current = _current(db, owner, rule_id, settings['revision'])
        if rule is None:
            return 'changed', identity
        if db.get(PendingExternalAction, identity) is not None:
            return 'answered', identity
        _prune(db, now)
        mailbox = mailbox_key(_sender(db, owner, account_id))
        counted = db.query(func.count(PendingExternalAction.id), func.min(PendingExternalAction.created_at)).filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.domain == _WINDOW,
            PendingExternalAction.session_id == mailbox,
        )
        for window, limit in ((timedelta(hours=1), HOUR_LIMIT), (timedelta(days=1), DAY_LIMIT)):
            number, oldest = counted.filter(
                or_(PendingExternalAction.created_at > _naive(now - window), PendingExternalAction.status == 'sending')
            ).one()
            if number >= limit:
                # Not off (a stranger could switch it off with a flood of mail): it waits until the oldest answer
                # of the window is past it; the mails stay queued and the card says why.
                again = oldest.replace(tzinfo=timezone.utc) + window
                rule.error = _limit_note(window)
                current['retry_at'] = max(again, now + timedelta(minutes=1)).isoformat()
                rule.payload = json.dumps(current, ensure_ascii=False)
                db.commit()
                return 'limit', identity
        for id_, domain, session, action in (
            (identity, _SENDER, account_id, rule_id),
            (uuid.uuid4().hex, _WINDOW, mailbox, identity),
        ):
            db.add(
                PendingExternalAction(
                    id=id_,
                    owner=owner,
                    session_id=session,
                    domain=domain,
                    action=action,
                    payload=json.dumps({'address': address}) if domain == _SENDER else '{}',
                    status='sending',
                    created_at=_naive(now),
                )
            )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return 'answered', identity
    return None, identity


def _prune(db, now):
    """Answers older than the longest window count for nothing: they go, so the table stays small.

    One still being sent stays, however old: it is not settled, so it still counts."""
    db.query(PendingExternalAction).filter(
        PendingExternalAction.domain == _WINDOW,
        PendingExternalAction.status != 'sending',
        PendingExternalAction.created_at <= _naive(now - timedelta(days=1)),
    ).delete(synchronize_session=False)


def _settle(owner, identity, outcome):
    with SessionLocal() as db:
        marks = db.query(PendingExternalAction).filter_by(
            owner=owner, action=identity, domain=_WINDOW, status='sending'
        )
        row = db.query(PendingExternalAction).filter_by(id=identity, owner=owner, domain=_SENDER).first()
        if outcome in ('sent', 'unknown'):
            # 'unknown': it may have left; never send it again, and it counts against the limits.
            # The window runs from when the answer was settled, not from when the send began.
            marks.update({'status': outcome, 'created_at': _naive(_now())})
            if row is not None:
                row.status = outcome
        else:
            # Nothing left: a later mail of this sender may still get the answer, and nothing was used up.
            marks.delete()
            if row is not None:
                db.delete(row)
        db.commit()


async def _answer(owner, account_id, rule_id, settings, item_id, message_id, retries):
    from myai import mail_send

    try:
        info = await message_headers(owner, account_id, message_id)
    except (MailReadReconnect, MailReadThrottled):
        raise
    except HTTPException as exc:
        if exc.status_code == 404:
            _finish_item(owner, item_id, 'skipped', 'gone')
        elif retries + 1 >= _READ_RETRIES:
            _finish_item(owner, item_id, 'failed', str(exc.detail))
        else:
            _finish_item(owner, item_id, 'queued', str(exc.detail), retries=retries + 1)
        return False
    with SessionLocal() as db:
        own = _own_addresses(db, owner)
    reason, address = decide(info, settings, own)
    if reason:
        _finish_item(owner, item_id, 'skipped', reason)
        return True
    try:
        claimed, identity = _claim(owner, account_id, rule_id, settings, address)
    except HTTPException as exc:
        # The mailbox may not send (any more): the mail waits, the card says why, MyAI looks again later.
        if exc.status_code == 409:
            _set_error(owner, rule_id, settings['revision'], f'Wartet: {exc.detail}', retry_at=_now() + _WAIT)
            return None
        _finish_item(owner, item_id, 'failed', str(exc.detail))
        return False
    if claimed == 'answered':
        _finish_item(owner, item_id, 'skipped', 'answered')
        return True
    if claimed == 'limit':
        return None  # at its limit: the mail stays queued, the turn ends
    if claimed is not None:
        return False  # changed: the mail stays queued
    outcome = 'unknown'  # ended in an unexpected way: it may have left, so this sender never gets it again
    try:
        outcome = await mail_send.send_automatic_reply(
            owner,
            account_id,
            message_id,
            text_html(settings['text']),
            recipient=address,
            before_send=_guard(owner, account_id, rule_id, settings['revision']),
        )
    except _Refused as refused:
        outcome = None  # refused before anything left
        if refused.error:
            _set_error(owner, rule_id, settings['revision'], refused.error, stop=True)
        return False
    except HTTPException as exc:
        outcome = None  # mail_send raises only before the mail leaves
        if exc.status_code == 409:
            # E.g. sending is not allowed (any more): the mail waits, the card says why, MyAI looks again later.
            _set_error(owner, rule_id, settings['revision'], f'Wartet: {exc.detail}', retry_at=_now() + _WAIT)
            return None
        _finish_item(owner, item_id, 'failed', str(exc.detail))
        return False
    finally:
        _settle(owner, identity, outcome)
    _finish_item(owner, item_id, 'done' if outcome == 'sent' else outcome)
    return True


async def _turn(owner, account_id, rule_id, settings, now):
    retry_at = settings.get('retry_at')
    if retry_at and datetime.fromisoformat(retry_at) > now:
        return
    last = settings.get('last_check')
    try:
        if not last or datetime.fromisoformat(last) <= now - _SCAN_EVERY or settings.get('continuation'):
            await _scan(owner, account_id, rule_id, settings, now)
        with SessionLocal() as db:
            rule, settings = _current(db, owner, rule_id, settings['revision'])
            if rule is None:
                return
            items = [
                (item.id, json.loads(item.payload))
                for item in db.query(PendingExternalAction)
                .filter_by(owner=owner, domain=_ITEM, action=rule_id, status='queued')
                .order_by(PendingExternalAction.created_at, PendingExternalAction.id)
                .limit(_ITEMS_PER_TURN)
            ]
        for item_id, payload in items:
            if paused(owner):
                return
            done = await _answer(
                owner, account_id, rule_id, settings, item_id, payload['message_id'], payload.get('retries', 0)
            )
            if done is None:
                return
            if not done:
                with SessionLocal() as db:
                    if _current(db, owner, rule_id, settings['revision'])[0] is None:
                        return
    except MailReadReconnect:
        _set_error(
            owner,
            rule_id,
            settings['revision'],
            f'Wartet: {READ_RECONNECT_REQUIRED}',
            retry_at=now + timedelta(minutes=5),
        )
    except MailReadThrottled as exc:
        _set_error(
            owner, rule_id, settings['revision'], None, retry_at=now + timedelta(seconds=max(60, exc.retry_seconds))
        )
    except HTTPException as exc:
        _set_error(owner, rule_id, settings['revision'], f'Wartet: {exc.detail}', retry_at=now + _WAIT)


async def background_tick(owner_exists):
    """One pass over every running Abwesenheit on this device; the server calls it every few seconds."""
    if _cycle.locked():
        return
    with gate.request():
        async with _cycle:
            now = _now()
            stopped = paused_owners()
            with SessionLocal() as db:
                _prune(db, now)
                db.commit()
                rules = [
                    (row.owner, row.session_id, row.id, json.loads(row.payload))
                    for row in db.query(PendingExternalAction)
                    .filter_by(domain=AWAY, status='enabled')
                    .order_by(PendingExternalAction.updated_at, PendingExternalAction.id)
                ]
            for owner, account_id, rule_id, settings in rules:
                if owner in stopped or not owner_exists(owner):
                    continue
                if now >= datetime.fromisoformat(settings['end']):
                    with SessionLocal() as db:
                        row, current = _current(db, owner, rule_id, settings['revision'])
                        if row is not None:
                            row.status, row.error = 'done', None
                            db.query(PendingExternalAction).filter_by(
                                owner=owner, domain=_ITEM, action=rule_id
                            ).delete()
                            db.commit()
                    continue
                if now < datetime.fromisoformat(settings['answer_from']) or not mail_reading_allowed(owner):
                    continue
                with SessionLocal() as db:
                    try:
                        _managed(db, owner, account_id)
                    except HTTPException:
                        continue
                await _turn(owner, account_id, rule_id, settings, now)


async def run_background(owner_exists):
    while True:
        try:
            await background_tick(owner_exists)
        except BackupBusy:
            pass
        except (SQLAlchemyError, ValueError, KeyError):
            logger.warning('Die Abwesenheit konnte diesmal nicht nachsehen.')
        await asyncio.sleep(_TICK_SECONDS)
