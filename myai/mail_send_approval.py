"""Durable preview-bound mail send ledger; contains no transport or HTTP route.

A caller must obtain send permission separately and provide an actual transport.
Only ``begin`` returns a sendable snapshot; never replay an executing or unknown
attempt. Invoke ``recover_interrupted`` only at startup, before workers start.
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import uuid
from datetime import datetime, timezone
from email.errors import MessageError
from email.headerregistry import Address

from fastapi import HTTPException

from myai.base.database import PendingExternalAction, SessionLocal
from myai.mail_accounts import _managed, _send_grant_revision, _send_row
from myai.base.secret_storage import encrypt, decrypt

_DOMAIN = 'managed_mail_send'
_ACTION = 'send'
_GRANT_CHANGED = 'send_grant_changed'
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_FIELDS = {'account_id', 'to', 'cc', 'bcc', 'subject', 'body'}
# auto: an automatic answer of an Abwesenheit (myai.mail_away), marked so when it leaves.
_OPTIONAL = {'reply', 'attachments', 'html', 'auto'}
# body: the text part. html: the HTML part (mail editor, 6.12.); an approval from before has none
# and leaves as text only. Both are fixed by the digest: what leaves is exactly what was shown.
MAX_BODY = 100000
MAX_HTML = 400000
MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024
MAX_ATTACHMENTS = 8
_OUTCOMES = {'sent', 'failed', 'unknown'}
_MESSAGE_ID = re.compile(r'[A-Za-z0-9_+=/-]{1,250}')
_RFC_MESSAGE_ID = re.compile(r"<[!-~]{1,240}>")


def valid_reference(value):
    if not isinstance(value, str) or not _RFC_MESSAGE_ID.fullmatch(value):
        return False
    token = value[1:-1]
    return token.count('@') == 1 and all(token.split('@')) and not any(c in token for c in '<>\\"(),;')


def _reply(value):
    if not isinstance(value, dict):
        raise ApprovalError('Ungültige Antwortquelle')
    provider, message_id = value.get('provider'), value.get('message_id')
    keys = {'provider', 'message_id'}
    if 'all' in value:
        if value['all'] is not True:
            raise ApprovalError('Ungültige Antwortquelle')
        keys.add('all')
    if not isinstance(message_id, str) or not _MESSAGE_ID.fullmatch(message_id):
        raise ApprovalError('Ungültige Antwortquelle')
    # Microsoft carries the thread headers only for an Abwesenheit, which goes as a new mail (sendMail).
    threaded = provider in ('google', 'imap') or (provider == 'microsoft' and 'in_reply_to' in value)
    if threaded:
        # IMAP (Anderes Postfach) threads by the same headers as Gmail, without a thread ID.
        keys |= {'in_reply_to', 'references'} | ({'thread_id'} if provider == 'google' else set())
        thread, parent, references = value.get('thread_id'), value.get('in_reply_to'), value.get('references')
        if (
            (
                provider == 'google'
                and (not isinstance(thread, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,250}', thread))
            )
            or not valid_reference(parent)
            or not isinstance(references, list)
            or not 1 <= len(references) <= 20
            or references[-1] != parent
            or not all(valid_reference(ref) for ref in references)
        ):
            raise ApprovalError('Die Nachricht hat keine gültigen Verlaufsdaten')
    elif provider != 'microsoft':
        raise ApprovalError('Ungültige Antwortquelle')
    if set(value) != keys:
        raise ApprovalError('Ungültige Antwortquelle')
    return {key: list(item) if key == 'references' else item for key, item in value.items()}


class ApprovalError(ValueError):
    """Unavailable, invalid or already handled approval."""


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ApprovalError('Besitzer erforderlich')


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(snapshot):
    return hashlib.sha256(_canonical(snapshot).encode('utf-8')).hexdigest()


def _validate(snapshot):
    if not isinstance(snapshot, dict) or not _FIELDS <= snapshot.keys() <= _FIELDS | _OPTIONAL:
        raise ApprovalError('Ungültiger Mailentwurf')
    account_id = snapshot['account_id']
    if not isinstance(account_id, str) or not re.fullmatch(r'mail-[a-f0-9]{64}', account_id):
        raise ApprovalError('Ungültiges Mailkonto')
    for field in ('to', 'cc', 'bcc'):
        addresses = snapshot[field]
        if not isinstance(addresses, list) or len(addresses) > 50 or (field == 'to' and not addresses):
            raise ApprovalError('Ungültige Empfängerliste')
        for address in addresses:
            if (
                not isinstance(address, str)
                or not 3 <= len(address) <= 320
                or address.count('@') != 1
                or not all(address.split('@'))
                or any(c in address for c in '(),:;<>[]\\"')
                or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in address)
            ):
                raise ApprovalError('Ungültige Empfängeradresse')
            try:
                Address(addr_spec=address)
            except (ValueError, MessageError):
                raise ApprovalError('Ungültige Empfängeradresse') from None
    subject, body = snapshot['subject'], snapshot['body']
    if (
        not isinstance(subject, str)
        or len(subject) > 998
        or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in subject)
        or not isinstance(body, str)
        or len(body) > MAX_BODY
        or ('html' in snapshot and (not isinstance(snapshot['html'], str) or len(snapshot['html']) > MAX_HTML))
    ):
        raise ApprovalError('Ungültiger Betreff oder Nachrichtentext')
    try:
        _canonical(snapshot).encode('utf-8')
    except UnicodeEncodeError:
        raise ApprovalError('Ungültiger Nachrichtentext') from None
    # Construct a fresh snapshot, never retain caller-owned mutable lists.
    result = {
        key: list(snapshot[key]) if key in ('to', 'cc', 'bcc') else snapshot[key]
        for key in ('account_id', 'to', 'cc', 'bcc', 'subject', 'body')
    }
    if 'html' in snapshot:
        result['html'] = snapshot['html']
    if 'attachments' in snapshot:
        entries = snapshot['attachments']
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ATTACHMENTS:
            raise ApprovalError('Ungültige Anhänge')
        total = 0
        result['attachments'] = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {'name', 'size', 'sha256'}:
                raise ApprovalError('Ungültiger Anhang')
            name, size, digest = entry['name'], entry['size'], entry['sha256']
            if (
                not isinstance(name, str)
                or not name
                or len(name) > 180
                or name in ('.', '..')
                or name != name.strip(' .')
                or any(
                    c in '/\\' or not c.isprintable() or c in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
                    for c in name
                )
                or type(size) is not int
                or size < 0
                or not isinstance(digest, str)
                or not _HEX.fullmatch(digest)
            ):
                raise ApprovalError('Ungültiger Anhang')
            total += size
            result['attachments'].append({'name': name, 'size': size, 'sha256': digest})
        if total > MAX_ATTACHMENT_BYTES:
            raise ApprovalError('Anhänge sind zusammen zu groß')
    if 'reply' in snapshot:
        reply = _reply(snapshot['reply'])
        if (result['cc'] and not reply.get('all')) or result['bcc'] or not body.strip():
            raise ApprovalError('Die Antwort braucht Text und eigene Antwortempfänger')
        result['reply'] = reply
    if 'auto' in snapshot:
        # Abwesenheit (myai.mail_away): an automatic answer to one mail, text only, marked as such when it leaves.
        if snapshot['auto'] is not True or 'reply' not in result or 'attachments' in result or result['cc']:
            raise ApprovalError('Ungültige automatische Antwort')
        result['auto'] = True
    return result


def _payload(row):
    try:
        payload = json.loads(row.payload)
        required = {'snapshot', 'digest', 'attempt'}
        keys = set(payload)
        if (
            not required <= keys
            or keys - required - {'grant', 'sender', 'attachment_data'}
            or ('grant' in payload) != ('sender' in payload)
        ):
            raise ValueError()
        snapshot = _validate(payload['snapshot'])
        if not isinstance(payload['digest'], str) or not hmac.compare_digest(_digest(snapshot), payload['digest']):
            raise ValueError()
        stored = payload.get('attachment_data')
        if 'attachments' in snapshot and (row.status == 'pending' or stored is not None):
            if (
                not isinstance(stored, list)
                or len(stored) != len(snapshot['attachments'])
                or not all(isinstance(x, str) and x.startswith('enc:') for x in stored)
            ):
                raise ValueError()
        elif stored is not None:
            raise ValueError()
        if payload['attempt'] is not None and (
            not isinstance(payload['attempt'], str) or not _HEX.fullmatch(payload['attempt'])
        ):
            raise ValueError()
        return payload
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ApprovalError('Gespeicherte Vorschau ist ungültig') from None


def _row(db, owner, action_id):
    return db.query(PendingExternalAction).filter_by(id=action_id, owner=owner, domain=_DOMAIN, action=_ACTION).first()


def _view(row, payload):
    result = {'id': row.id, 'status': row.status, 'snapshot': payload['snapshot'], 'digest': payload['digest']}
    if 'sender' in payload:
        result['sender'] = payload['sender']
    if row.status == 'cancelled' and row.error == _GRANT_CHANGED:
        result['reason'] = _GRANT_CHANGED
    return result


def _grant_matches(db, owner, payload):
    account_id = payload['snapshot']['account_id']
    try:
        account = _managed(db, owner, account_id)
    except HTTPException as error:
        if error.status_code != 404:
            raise
        return False
    grant = _send_row(db, owner, account_id, account.oauth_provider)
    return (
        grant is not None
        and _send_grant_revision(grant) == payload['grant']
        and grant.from_address == payload['sender']
    )


def _pending(db, row):
    return (
        db.query(PendingExternalAction)
        .filter_by(id=row.id, owner=row.owner, domain=_DOMAIN, action=_ACTION, status='pending')
        .filter(PendingExternalAction.updated_at == row.updated_at)
    )


def _cancel_pending(db, row, payload, *, reason=None):
    payload.pop('attachment_data', None)
    return (
        _pending(db, row).update(
            {
                PendingExternalAction.status: 'cancelled',
                PendingExternalAction.payload: _canonical(payload),
                PendingExternalAction.decided_at: datetime.now(timezone.utc).replace(tzinfo=None),
                PendingExternalAction.error: reason,
            },
            synchronize_session=False,
        )
        == 1
    )


def stage(owner, snapshot, *, grant=None, sender=None, attachment_contents=None):
    """Persist and return the full exact preview; no permission to send is implied."""
    _owner(owner)
    snapshot = _validate(snapshot)
    payload = {'snapshot': snapshot, 'digest': _digest(snapshot), 'attempt': None}
    if 'attachments' in snapshot:
        if not isinstance(attachment_contents, list) or len(attachment_contents) != len(snapshot['attachments']):
            raise ApprovalError('Anhangsdaten fehlen')
        encrypted = []
        for meta, content in zip(snapshot['attachments'], attachment_contents):
            if (
                not isinstance(content, bytes)
                or len(content) != meta['size']
                or hashlib.sha256(content).hexdigest() != meta['sha256']
            ):
                raise ApprovalError('Anhangsdaten stimmen nicht')
            # Prefix avoids encrypt's empty-string passthrough for zero-byte files.
            encrypted.append(encrypt('base64:' + base64.b64encode(content).decode('ascii')))
        payload['attachment_data'] = encrypted
    elif attachment_contents:
        raise ApprovalError('Anhangsdaten ohne Vorschau')
    if grant is not None:
        payload.update(grant=grant, sender=sender)
    with SessionLocal() as db:
        _managed(db, owner, snapshot['account_id'])
        row = PendingExternalAction(
            id=uuid.uuid4().hex,
            owner=owner,
            domain=_DOMAIN,
            action=_ACTION,
            payload=_canonical(payload),
            status='pending',
        )
        db.add(row)
        db.commit()
        return _view(row, payload)


def get(owner, action_id):
    _owner(owner)
    with SessionLocal() as db:
        row = _row(db, owner, action_id)
        if row is None:
            raise ApprovalError('Freigabe nicht gefunden')
        payload = _payload(row)
        if row.status == 'pending' and 'grant' in payload and not _grant_matches(db, owner, payload):
            # Only an unclaimed preview is safe to close. A competing send keeps its receipt.
            if _cancel_pending(db, row, payload, reason=_GRANT_CHANGED):
                db.commit()
            else:
                db.rollback()
            db.refresh(row)
            payload = _payload(row)
        return _view(row, payload)


def recent(owner, account_id, *, limit=8):
    _owner(owner)
    with SessionLocal() as db:
        rows = (
            db.query(PendingExternalAction)
            .filter_by(owner=owner, domain=_DOMAIN, action=_ACTION)
            .filter(PendingExternalAction.status != 'cancelled')
            .order_by(PendingExternalAction.created_at.desc(), PendingExternalAction.id.desc())
            .limit(64)
        )
        results = []
        for row in rows:
            try:
                preview = _view(row, _payload(row))
            except ApprovalError:
                continue
            if preview['snapshot']['account_id'] == account_id:
                results.append(preview)
                if len(results) == limit:
                    break
        return results


def attachment_contents(owner, action_id, digest):
    """Load and verify the exact encrypted bytes of a pending approval."""
    _owner(owner)
    with SessionLocal() as db:
        row = _row(db, owner, action_id)
        if row is None or row.status != 'pending':
            raise ApprovalError('Freigabe nicht verfügbar')
        payload = _payload(row)
        if not isinstance(digest, str) or not hmac.compare_digest(payload['digest'], digest):
            raise ApprovalError('Vorschau stimmt nicht überein')
        result = []
        for meta, token in zip(payload['snapshot'].get('attachments', []), payload.get('attachment_data', [])):
            encoded = decrypt(token)
            if not encoded.startswith('base64:'):
                raise ApprovalError('Anhangsdaten sind nicht lesbar')
            try:
                content = base64.b64decode(encoded[7:], validate=True)
            except (binascii.Error, ValueError):
                raise ApprovalError('Anhangsdaten sind beschädigt') from None
            if len(content) != meta['size'] or not hmac.compare_digest(
                hashlib.sha256(content).hexdigest(), meta['sha256']
            ):
                raise ApprovalError('Anhangsdaten stimmen nicht')
            result.append(content)
        return result


def begin(owner, action_id, digest, *, grant=None):
    """Atomically consume a pending preview matching the exact displayed digest.

    The returned attempt token belongs only to the transport worker and must not
    be exposed as a user approval. Repeated calls can never reclaim this action.
    """
    _owner(owner)
    if not isinstance(digest, str) or not _HEX.fullmatch(digest):
        raise ApprovalError('Vorschau stimmt nicht überein')
    with SessionLocal() as db:
        row = _row(db, owner, action_id)
        if row is None or row.status != 'pending':
            raise ApprovalError('Freigabe nicht verfügbar')
        payload = _payload(row)
        if (
            payload['attempt'] is not None
            or not hmac.compare_digest(digest, payload['digest'])
            or payload.get('grant') != grant
        ):
            raise ApprovalError('Vorschau stimmt nicht überein')
        if 'grant' in payload:
            if not _grant_matches(db, owner, payload):
                raise ApprovalError('Die Erlaubnis zum Senden hat sich geändert')
        else:
            _managed(db, owner, payload['snapshot']['account_id'])
        token = secrets.token_hex(32)
        payload['attempt'] = token
        # The transport already holds verified bytes, and a claimed approval
        # can never be executed again. Retain only the preview metadata.
        payload.pop('attachment_data', None)
        changed = _pending(db, row).update(
            {PendingExternalAction.status: 'executing', PendingExternalAction.payload: _canonical(payload)},
            synchronize_session=False,
        )
        if changed != 1:
            db.rollback()
            raise ApprovalError('Freigabe nicht verfügbar')
        db.commit()
        return {'snapshot': payload['snapshot'], 'attempt': token, 'digest': digest}


def finish(owner, action_id, attempt, outcome):
    """Record a confirmed send, a definite non-send, or an ambiguous result."""
    _owner(owner)
    if (
        not isinstance(outcome, str)
        or outcome not in _OUTCOMES
        or not isinstance(attempt, str)
        or not _HEX.fullmatch(attempt)
    ):
        raise ApprovalError('Ungültiges Versandergebnis')
    with SessionLocal() as db:
        row = _row(db, owner, action_id)
        if row is None or row.status != 'executing':
            raise ApprovalError('Versuch nicht verfügbar')
        payload = _payload(row)
        if not payload['attempt'] or not hmac.compare_digest(payload['attempt'], attempt):
            raise ApprovalError('Versuch nicht verfügbar')
        changed = (
            db.query(PendingExternalAction)
            .filter_by(id=action_id, owner=owner, domain=_DOMAIN, action=_ACTION, status='executing')
            .filter(PendingExternalAction.updated_at == row.updated_at)
            .update(
                {
                    PendingExternalAction.status: outcome,
                    PendingExternalAction.decided_at: datetime.now(timezone.utc).replace(tzinfo=None),
                },
                synchronize_session=False,
            )
        )
        if changed != 1:
            db.rollback()
            raise ApprovalError('Versuch nicht verfügbar')
        db.commit()
        return outcome


def cancel(owner, action_id):
    _owner(owner)
    with SessionLocal() as db:
        row = _row(db, owner, action_id)
        if row is None or row.status != 'pending':
            raise ApprovalError('Freigabe nicht verfügbar')
        if not _cancel_pending(db, row, _payload(row)):
            db.rollback()
            raise ApprovalError('Freigabe nicht verfügbar')
        db.commit()


def recover_interrupted():
    """At process startup only, mark interrupted attempts unknown; never retry."""
    with SessionLocal() as db:
        count = (
            db.query(PendingExternalAction)
            .filter_by(domain=_DOMAIN, action=_ACTION, status='executing')
            .update(
                {
                    PendingExternalAction.status: 'unknown',
                    PendingExternalAction.decided_at: datetime.now(timezone.utc).replace(tzinfo=None),
                },
                synchronize_session=False,
            )
        )
        db.commit()
        return count
