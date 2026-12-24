"""Confirmed, owner-bound mail (HTML and text part) via separately connected send credentials."""

import asyncio
import base64
import binascii
import hashlib
import secrets
from datetime import datetime, timezone
from email import policy
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import HeaderParser
from email.utils import formatdate, make_msgid
import os
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from myai.base.database import EmailAccount, SessionLocal
from myai import mail_compose
from myai import mail_html
from myai import mail_send_approval as ledger
from myai import mail_signature
from myai.assistant import _owner
from myai.calendar_transport import CalendarTokenClient
from myai.mail_accounts import (
    GRANT_NAMES,
    IMAP,
    MODIFY,
    SEND,
    _cancel_grant_logins,
    _config,
    _exchange,
    _get,
    _live_access_token,
    _login_url,
    _mail_available,
    _mail_token,
    _managed,
    _also,
    _microsoft_tenant,
    _require_message_id,
    allow_imap,
    _grant_id,
    _grant_row,
    _send_grant_revision,
    _send_row,
    _store_tokens,
    _tokens,
)
from myai.mail_search import GRAPH
from myai.base.secret_storage import decrypt

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
MAX_OWN_HTML = 300000


class OutboundAttachment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr = Field(min_length=1, max_length=180)
    content: StrictStr = Field(max_length=((ledger.MAX_ATTACHMENT_BYTES + 2) // 3) * 4)


class Draft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    to: list[str] = Field(min_length=1, max_length=50)
    cc: list[str] = Field(default_factory=list, max_length=50)
    bcc: list[str] = Field(default_factory=list, max_length=50)
    subject: str = Field(max_length=998)
    # The person's own text as the mail editor writes it (mailHtml in myaiMailText.js); the server
    # accepts only that form and makes the text part itself (mail_html).
    html: str = Field(max_length=MAX_OWN_HTML)
    # The quoted mail under a reply or forward, plain text as the window shows it.
    quote: str = Field(default='', max_length=100000)
    attachments: list[OutboundAttachment] = Field(default_factory=list, max_length=ledger.MAX_ATTACHMENTS)
    # The mail window's id for this mail (mail_compose): decides only whether the window asks first.
    compose_id: str | None = Field(default=None, pattern=mail_compose.ID_PATTERN)


class ReplyDraft(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reply_to_message_id: str = Field(min_length=1, max_length=250)
    html: str = Field(min_length=1, max_length=MAX_OWN_HTML)
    quote: str = Field(default='', max_length=100000)
    reply_all: StrictBool = False
    attachments: list[OutboundAttachment] = Field(default_factory=list, max_length=ledger.MAX_ATTACHMENTS)
    compose_id: str | None = Field(default=None, pattern=mail_compose.ID_PATTERN)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    digest: str = Field(pattern=r'^[a-f0-9]{64}$')


def connect_grant(owner, account_id, connected_at, sender, access, refresh, expires, *, grant=SEND):
    # Confirm the connected read account still denotes the selected mailbox.
    # Token refreshes do not change its creation time.
    try:
        if not Address(addr_spec=sender).domain:
            raise ValueError()
    except (ValueError, MessageError):
        raise ValueError('Der Anbieter hat keine Absenderadresse geliefert') from None
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        if account.created_at != connected_at:
            raise ValueError('Das Mailkonto wurde inzwischen neu verbunden')
        old = _grant_row(db, owner, account_id, account.oauth_provider, grant)
        if old is not None:
            db.delete(old)
            db.flush()
        db.add(
            row := EmailAccount(
                id=_grant_id(account_id, grant),
                owner=owner,
                enabled=True,
                name=GRANT_NAMES[grant],
                oauth_provider=account.oauth_provider,
                from_address=sender,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        _store_tokens(row, access, refresh, expires)
        db.commit()


# U5 E: the same names as under "Was darf MyAI?", the one place to change them.
_MISSING = {
    SEND: 'Senden ist für dieses Postfach nicht erlaubt. Ändern unter ⋯ → „Was darf MyAI?“.',
    MODIFY: 'Aufräumen ist für dieses Postfach nicht erlaubt. Ändern unter ⋯ → „Was darf MyAI?“.',
}
_RENEW = {SEND: 'Erlaubnis zum Senden', MODIFY: 'Erlaubnis zum Aufräumen'}


def _grant(db, owner, account_id, grant=SEND):
    account = _managed(db, owner, account_id)
    if os.environ.get('MYAI_RUNTIME') == 'android' and not _mail_available(account.oauth_provider):
        raise HTTPException(409, f'Die {_RENEW[grant]} ist in dieser Android-Ausgabe noch nicht verfügbar')
    row = _grant_row(db, owner, account_id, account.oauth_provider, grant)
    if row is None:
        raise HTTPException(409, _MISSING[grant])
    return row


async def _token(owner, account_id, expected=None, *, grant=SEND):
    """Access for sending (expected: the approved grant revision) or for changes."""
    if grant == SEND and expected is None:
        raise ValueError('Sending needs the approved grant revision')
    name = _RENEW[grant]
    with SessionLocal() as db:
        row = _grant(db, owner, account_id, grant)
        if expected is not None and _send_grant_revision(row) != expected:
            raise HTTPException(409, f'Die {name} hat sich geändert. Bitte die Mail erneut prüfen.')
        if row.oauth_provider == IMAP:
            from myai import mail_imap

            return mail_imap.from_row(_managed(db, owner, account_id))
        provider, expiry, revision = row.oauth_provider, row.oauth_token_expiry, _send_grant_revision(row)
        if _live_access_token(row):
            return decrypt(row.oauth_access_token)
        encrypted_refresh = row.oauth_refresh_token
        refresh = decrypt(encrypted_refresh)
    config = _config(provider, grant=grant)
    if not config['client_id'] or not refresh:
        raise HTTPException(409, f'Bitte die {name} erneut erteilen')
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    form = {'grant_type': 'refresh_token', 'client_id': config['client_id'], 'refresh_token': refresh}
    if provider == 'microsoft':
        form['scope'] = config['scopes']
    try:
        response = await _exchange(client, config, form)
        access, refresh, expires = _tokens(provider, response, refresh, grant=grant)
    except (httpx.HTTPError, OSError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, f'Die {name} konnte nicht erneuert werden') from None
    with SessionLocal() as db:
        row = _grant(db, owner, account_id, grant)
        if (
            _send_grant_revision(row) != revision
            or row.oauth_refresh_token != encrypted_refresh
            or row.oauth_token_expiry != expiry
        ):
            raise HTTPException(409, f'Die {name} hat sich geändert. Bitte erneut versuchen.')
        _store_tokens(row, access, refresh, expires)
        db.commit()
    return access


def _reply_addresses(target, sender, original_to=(), original_cc=()):
    seen = {sender.casefold()} if sender else set()
    result = []
    for group in ((*target, *original_to), original_cc):
        addresses = []
        for address in group:
            key = address.casefold()
            if key not in seen:
                addresses.append(address)
                seen.add(key)
        result.append(addresses)
    to, cc = result
    if not to and cc:
        to, cc = cc, []
    return {'to': to, 'cc': cc}


def _gmail_reply(row, message_id, *, reply_all=False, sender=None, to_sender=False):
    if 'DRAFT' in (row.get('labelIds') or []):
        raise ValueError('Entwurf als Quelle')
    lines = []
    wanted = {'from', 'reply-to', 'subject', 'message-id', 'references', 'in-reply-to'}
    if reply_all:
        wanted |= {'to', 'cc'}
    seen = set()
    for header in row['payload']['headers']:
        name = header['name'].lower()
        if name not in wanted:
            continue
        value = re.sub(r'\r?\n[ \t]+', ' ', header['value'])
        if name in seen or len(value) > 16000 or any(ch in value for ch in '\r\n\x00'):
            raise ValueError('Mehrdeutiger Mailkopf')
        lines.append(f'{name}: {value}')
        seen.add(name)
    headers = HeaderParser(policy=policy.default).parsestr('\n'.join(lines) + '\n\n')
    # to_sender: Abwesenheit answers only the From address; a Reply-To could send it to anyone.
    target = headers['Reply-To'] if 'reply-to' in seen and not to_sender else headers['From']

    def addresses(header):
        if header is None:
            return []
        if header.defects:
            raise ValueError('Ungültige Antwortempfänger')
        return [address.addr_spec for address in header.addresses]

    targets = addresses(target)
    if not targets:
        raise ValueError('Ungültige Antwortempfänger')
    parent = str(headers['Message-ID'] or '').strip()
    reference_header = str(headers['References'] or headers['In-Reply-To'] or '')
    references = [
        value
        for value in re.findall(r'<[^<>]+>', reference_header)
        if value != parent and ledger.valid_reference(value)
    ]
    recipients = (
        _reply_addresses(targets, sender, addresses(headers['To']), addresses(headers['Cc']))
        if reply_all
        else {'to': targets, 'cc': []}
    )
    reply = {
        'provider': 'google',
        'message_id': message_id,
        'thread_id': row['threadId'],
        'in_reply_to': parent,
        'references': list(dict.fromkeys(references))[-19:] + [parent],
    }
    if reply_all:
        reply['all'] = True
    return {**recipients, 'subject': _reply_subject(headers['Subject']), 'reply': reply}


_ANSWERED = re.compile(r'^\s*(?:re|aw|antw|sv)\s*:', re.I)


def _reply_subject(subject):
    """„AW: …“ as German mail programs write it; a subject that already answers keeps its prefix (no „AW: AW:“)."""
    text = str(subject or '').strip()
    return text if not text or _ANSWERED.match(text) else f'AW: {text}'


def _outlook_reply(row, message_id, *, reply_all=False, sender=None, to_sender=False):
    if row.get('isDraft'):
        raise ValueError('Entwurf als Quelle')

    def addresses(values):
        return [item['emailAddress']['address'] for item in values]

    targets = addresses([row['from']] if to_sender else (row.get('replyTo') or [row['from']]))
    subject = _reply_subject(row.get('subject'))
    recipients = (
        _reply_addresses(
            targets, sender, addresses(row.get('toRecipients') or []), addresses(row.get('ccRecipients') or [])
        )
        if reply_all
        else {'to': targets, 'cc': []}
    )
    reply = {'provider': 'microsoft', 'message_id': message_id}
    parent = str(row.get('internetMessageId') or '').strip()
    if to_sender and ledger.valid_reference(parent):
        # Abwesenheit goes as a new mail to the From address (sendMail, never Outlook's /reply, which could pick the
        # Reply-To by itself); the thread comes from these headers in the MIME.
        reply.update(in_reply_to=parent, references=[parent])
    if reply_all:
        reply['all'] = True
    return {**recipients, 'subject': subject, 'reply': reply}


async def _reply_source(owner, account_id, message_id, *, reply_all=False, sender=None, to_sender=False):
    _require_message_id(message_id)
    try:
        provider, access = await _mail_token(owner, account_id)
        if not access:
            raise HTTPException(409, 'Bitte das Mailkonto neu verbinden')
        if provider == IMAP:
            return await _imap_reply(access, message_id, reply_all=reply_all, sender=sender, to_sender=to_sender)
        params = (
            {
                'format': 'metadata',
                'metadataHeaders': ['From', 'Reply-To', 'Subject', 'Message-ID', 'References', 'In-Reply-To'],
            }
            if provider == 'google'
            else {'$select': 'id,from,replyTo,subject,isDraft' + (',internetMessageId' if to_sender else '')}
        )
        if reply_all:
            if provider == 'google':
                params['metadataHeaders'].extend(['To', 'Cc'])
            else:
                params['$select'] += ',toRecipients,ccRecipients'
        row = await _get(provider, access, message_id=message_id, params=params)
        if row['id'] != message_id:
            raise HTTPException(409, 'Die Nachricht hat sich geändert. Bitte erneut öffnen.')
        parse = _gmail_reply if provider == 'google' else _outlook_reply
        return parse(row, message_id, reply_all=reply_all, sender=sender, to_sender=to_sender)
    except httpx.HTTPError:
        raise HTTPException(502, 'Die Originalmail konnte nicht geprüft werden') from None
    except (ValueError, TypeError, KeyError, AttributeError, MessageError):
        raise HTTPException(422, 'Für diese Mail fehlt eine eindeutige Antwortadresse oder der Mailverlauf') from None


async def _imap_reply(mailbox, message_id, *, reply_all=False, sender=None, to_sender=False):
    """The same reply rules as for Gmail, from the original's headers on the IMAP server."""
    from myai import mail_imap

    original = await asyncio.to_thread(mail_imap.fetch, mailbox, message_id)
    wanted = ('From', 'Reply-To', 'Subject', 'Message-ID', 'References', 'In-Reply-To', 'To', 'Cc')
    headers = [{'name': name, 'value': str(value)} for name in wanted for value in original.get_all(name, [])]
    source = _gmail_reply(
        {'payload': {'headers': headers}, 'labelIds': [], 'threadId': ''},
        message_id,
        reply_all=reply_all,
        sender=sender,
        to_sender=to_sender,
    )
    source['reply'].pop('thread_id')
    source['reply']['provider'] = IMAP
    return source


def _mime_message(sender, snapshot, attachments, *, stamp=False):
    message = EmailMessage(policy=policy.SMTP)
    message['From'] = Address(addr_spec=sender)
    if stamp:
        # SMTP servers do not add these; Gmail and Outlook do it themselves.
        message['Date'] = formatdate(localtime=True)
        message['Message-ID'] = make_msgid(domain=sender.rsplit('@', 1)[-1])
    for field in ('to', 'cc', 'bcc'):
        if snapshot[field]:
            message[field.title()] = tuple(Address(addr_spec=address) for address in snapshot[field])
    message['Subject'] = snapshot['subject']
    if snapshot.get('auto'):
        # Abwesenheit (myai.mail_away): an automatic answer says so (RFC 3834), so other programs never answer it.
        message['Auto-Submitted'] = 'auto-replied'
        message['X-Auto-Response-Suppress'] = 'All'
    reply = snapshot.get('reply', {})
    if 'in_reply_to' in reply:
        message['In-Reply-To'] = reply['in_reply_to']
        message['References'] = ' '.join(reply['references'])
    message.set_content(snapshot['body'])
    if 'html' in snapshot:
        # multipart/alternative: the text part first, the HTML part last (the one mail programs prefer).
        message.add_alternative(snapshot['html'], subtype='html')
    for meta, content in zip(snapshot.get('attachments', []), attachments):
        message.add_attachment(content, maintype='application', subtype='octet-stream', filename=meta['name'])
    return message.as_bytes()


def _outbound(provider, sender, snapshot, attachments=()):
    reply = snapshot.get('reply')
    metadata = snapshot.get('attachments', [])
    if len(metadata) != len(attachments):
        raise ValueError('Anhangsdaten fehlen')
    if reply and reply['provider'] != provider:
        raise ValueError('Der Mailanbieter hat sich geändert')
    if provider == IMAP:
        # SMTP: Bcc goes only into the envelope, never into the message itself.
        recipients = [*snapshot['to'], *snapshot['cc'], *snapshot['bcc']]
        return recipients, _mime_message(sender, {**snapshot, 'bcc': []}, attachments, stamp=True)
    if provider == 'google':
        body = {'raw': base64.urlsafe_b64encode(_mime_message(sender, snapshot, attachments)).decode('ascii')}
        if reply:
            body['threadId'] = reply['thread_id']
        return 'https://gmail.googleapis.com/gmail/v1/users/me/messages/send', body
    if provider != 'microsoft':
        raise ValueError('Unbekannter Mailanbieter')
    endpoint = GRAPH + '/sendMail'
    html = snapshot.get('html')
    if snapshot.get('auto'):
        # Abwesenheit: a new mail in MIME, its To exactly the checked From address and the thread in its headers;
        # Outlook's /reply could address the answer itself (to a Reply-To).
        return endpoint, base64.b64encode(_mime_message(sender, snapshot, attachments))
    if reply:
        suffix = '/replyAll' if reply.get('all') else '/reply'
        endpoint = GRAPH + '/messages/' + _require_message_id(reply['message_id']) + suffix
    # MIME carries exactly the approved parts. Graph documents Bcc only as a field of its own, so a
    # new mail with Bcc goes as fields with the approved HTML (Outlook adds its own text part).
    if (reply and (metadata or html)) or (not reply and html and not snapshot['bcc']):
        return endpoint, base64.b64encode(_mime_message(sender, snapshot, attachments))
    content = {'contentType': 'HTML', 'content': html} if html else {'contentType': 'Text', 'content': snapshot['body']}
    message = {'subject': snapshot['subject'], 'body': content}
    for field in ('to', 'cc', 'bcc'):
        if snapshot[field] or reply:
            message[field + 'Recipients'] = [{'emailAddress': {'address': addr}} for addr in snapshot[field]]
    if metadata:
        message['attachments'] = [
            {
                '@odata.type': '#microsoft.graph.fileAttachment',
                'name': meta['name'],
                'contentType': 'application/octet-stream',
                'contentBytes': base64.b64encode(content).decode('ascii'),
            }
            for meta, content in zip(metadata, attachments)
        ]
    return endpoint, {'message': message}


async def _dispatch(provider, target, access, body):
    if provider == IMAP:
        from myai import mail_imap

        return await asyncio.to_thread(mail_imap.send, access, target, body)
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    headers = {'Authorization': 'Bearer ' + access}
    if provider == 'microsoft' and target.endswith(('/reply', '/replyAll')):
        headers['Prefer'] = 'IdType="ImmutableId"'
    if isinstance(body, bytes):
        headers['Content-Type'] = 'text/plain'
        payload = {'content': body}
    else:
        payload = {'json': body}
    async with asyncio.timeout(30):
        response = await client._request('POST', target, headers=headers, **payload)
    if provider == 'microsoft' and response.status_code == 202:
        return 'sent'
    if provider == 'google' and response.status_code == 200:
        value = response.json()
        if isinstance(value, dict) and isinstance(value.get('id'), str) and value['id']:
            return 'sent'
    if response.status_code in {400, 401, 403, 404, 413, 415, 422, 429}:
        return 'failed'
    return 'unknown'


async def authorize(account_id, request, owner, grant, also):
    """Allow a right; "also" asks for the other one in the same sign-in (U5 E)."""
    also = _also(also, grant)
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        provider, created_at = account.oauth_provider, account.created_at
        if provider == IMAP:
            # Same password as for reading: allow it without a sign-in.
            for item in (grant, *also):
                allow_imap(db, owner, account_id, account.from_address, item)
            db.commit()
            return {f'{item}_enabled': True for item in (grant, *also)}
    if os.environ.get('MYAI_RUNTIME') == 'android':
        if also:
            raise HTTPException(409, 'Auf dem Handy bitte jede Erlaubnis einzeln bestätigen.')
        if grant == MODIFY:
            if not _mail_available(provider):
                raise HTTPException(409, 'Diese Handy-Ausgabe hat für dieses Postfach keinen Anmeldedienst.')
            # M4e: the Android app signs in natively; the page hands over to it.
            return {'android_path': f'/myai/android/mail-{provider}-modify/{account_id}'}
    url = _login_url(provider, request, owner, grant=grant, grant_account=(account_id, created_at), also=also)
    return {'authorization_url': url}


@router.post('/accounts/{account_id}/send-access')
async def authorize_send(
    account_id: str, request: Request, also: list[str] = Query([], max_length=1), owner=Depends(_owner)
):
    return await authorize(account_id, request, owner, SEND, also)


@router.delete('/accounts/{account_id}/send-access')
async def disconnect_send(account_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        _cancel_grant_logins(owner, account, (SEND,))
        grant = _send_row(db, owner, account_id, account.oauth_provider)
        if grant is not None:
            db.delete(grant)
            db.commit()
    return {'send_enabled': False}


@router.post('/accounts/{account_id}/send-approvals', status_code=201)
async def stage_mail(account_id: str, draft: Draft | ReplyDraft, owner=Depends(_owner)):
    # The mail as it leaves, signature included: the server writes both parts from its one reading
    # of the window's HTML (never a text the browser sent alongside), before anything else happens.
    try:
        own, text, html = mail_html.compose(draft.html, mail_signature.get(owner, account_id), draft.quote)
    except mail_html.Invalid as error:
        raise HTTPException(422, str(error)) from None
    if isinstance(draft, ReplyDraft) and not own.strip():
        raise HTTPException(422, 'Schreib zuerst einen Antworttext.')
    if len(text) > ledger.MAX_BODY or len(html) > ledger.MAX_HTML:
        raise HTTPException(422, 'Der Text ist mit Signatur zu lang. Bitte kürzen.')
    with SessionLocal() as db:
        row = _grant(db, owner, account_id)
        sender, grant = row.from_address, _send_grant_revision(row)
    contents = []
    if isinstance(draft, ReplyDraft):
        source = await _reply_source(
            owner, account_id, draft.reply_to_message_id, reply_all=draft.reply_all, sender=sender
        )
        with SessionLocal() as db:
            row = _grant(db, owner, account_id)
            if _send_grant_revision(row) != grant or row.oauth_provider != source['reply']['provider']:
                raise HTTPException(409, 'Die Erlaubnis zum Senden hat sich geändert. Bitte erneut prüfen.')
        snapshot = {**source, 'bcc': []}
    else:
        snapshot = draft.model_dump(exclude={'attachments', 'compose_id', 'html', 'quote'})
    snapshot.update(body=text, html=html)
    metadata = []
    total = 0
    for entry in draft.attachments:
        try:
            data = base64.b64decode(entry.content, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(422, 'Ungültige Anhangskodierung') from None
        if base64.b64encode(data).decode('ascii') != entry.content:
            raise HTTPException(422, 'Ungültige Anhangskodierung')
        total += len(data)
        if total > ledger.MAX_ATTACHMENT_BYTES:
            raise HTTPException(413, 'Anhänge sind zusammen zu groß')
        contents.append(data)
        metadata.append({'name': entry.name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    if metadata:
        snapshot['attachments'] = metadata
    try:
        staged = ledger.stage(
            owner, {**snapshot, 'account_id': account_id}, grant=grant, sender=sender, attachment_contents=contents
        )
    except ledger.ApprovalError as error:
        raise HTTPException(422, str(error)) from None
    # question: whether the window shows its question first. Sending stays confirm_mail either way.
    return {**staged, 'question': mail_compose.question(owner, draft.compose_id)}


@router.get('/accounts/{account_id}/reply-recipients')
async def reply_recipients(
    account_id: str,
    message_id: str = Query(min_length=1, max_length=250),
    reply_all: bool = False,
    owner=Depends(_owner),
):
    """Whom an answer goes to, for the mail window: the same source as the mail the server fixes."""
    with SessionLocal() as db:
        sender = _grant(db, owner, account_id).from_address
    source = await _reply_source(owner, account_id, message_id, reply_all=reply_all, sender=sender)
    return {key: source[key] for key in ('to', 'cc', 'subject')}


@router.get('/accounts/{account_id}/send-approvals')
async def recent_mail(account_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        _managed(db, owner, account_id)
    return {'approvals': ledger.recent(owner, account_id)}


def _preview(owner, approval_id):
    try:
        return ledger.get(owner, approval_id)
    except ledger.ApprovalError:
        raise HTTPException(404, 'Mailfreigabe nicht gefunden') from None


@router.get('/send-approvals/{approval_id}')
async def mail_status(approval_id: str, owner=Depends(_owner)):
    return _preview(owner, approval_id)


@router.delete('/send-approvals/{approval_id}')
async def cancel_mail(approval_id: str, owner=Depends(_owner)):
    preview = _preview(owner, approval_id)
    if preview['status'] == 'cancelled':
        return {key: preview[key] for key in ('status', 'reason') if key in preview}
    try:
        ledger.cancel(owner, approval_id)
    except ledger.ApprovalError:
        raise HTTPException(409, 'Die Freigabe wurde bereits verarbeitet') from None
    return {'status': 'cancelled'}


@router.post('/send-approvals/{approval_id}/confirm')
async def confirm_mail(approval_id: str, confirmation: Confirmation, owner=Depends(_owner)):
    preview = _preview(owner, approval_id)
    if not secrets.compare_digest(preview['digest'], confirmation.digest):
        raise HTTPException(409, 'Die Mail hat sich geändert. Bitte die Vorschau erneut prüfen.')
    if preview['status'] != 'pending':
        return preview
    return await _deliver(owner, approval_id, preview)


async def _deliver(owner, approval_id, preview, *, same=('to', 'cc', 'subject', 'reply'), before_send=None):
    """Send one staged mail after every check; before_send(sender) may still refuse right before it leaves."""
    snapshot = preview['snapshot']
    account_id = snapshot['account_id']
    with SessionLocal() as db:
        row = _grant(db, owner, account_id)
        provider, sender, grant = row.oauth_provider, row.from_address, _send_grant_revision(row)
    if preview.get('sender') != sender:
        raise HTTPException(409, 'Die Absenderadresse hat sich geändert. Bitte die Mail erneut prüfen.')
    if reply := snapshot.get('reply'):
        latest = await _reply_source(
            owner,
            account_id,
            reply['message_id'],
            reply_all=reply.get('all', False),
            sender=sender,
            to_sender=bool(snapshot.get('auto')),
        )
        if any(snapshot[key] != latest[key] for key in same):
            raise HTTPException(
                409, 'Antwortadresse oder Mailverlauf hat sich geändert. Bitte eine neue Vorschau erstellen.'
            )
    try:
        contents = (
            ledger.attachment_contents(owner, approval_id, preview['digest']) if snapshot.get('attachments') else ()
        )
        target, body = _outbound(provider, sender, snapshot, contents)
    except ledger.ApprovalError as error:
        latest = _preview(owner, approval_id)
        if latest['status'] != 'pending':
            return latest
        raise HTTPException(422, str(error)) from None
    except (ValueError, MessageError):
        raise HTTPException(422, 'Der Entwurf kann so nicht gesendet werden') from None
    access = await _token(owner, account_id, expected=grant)
    if not access:
        raise HTTPException(409, 'Bitte die Erlaubnis zum Senden erneut erteilen')
    with SessionLocal() as db:
        current = _grant(db, owner, account_id)
        same_token = provider == IMAP or decrypt(current.oauth_access_token) == access
        if _send_grant_revision(current) != grant or not same_token:
            raise HTTPException(409, 'Die Erlaubnis zum Senden hat sich geändert. Bitte erneut prüfen.')
    if before_send is not None:
        before_send(sender)
    try:
        attempt = ledger.begin(owner, approval_id, preview['digest'], grant=grant)
    except ledger.ApprovalError:
        latest = _preview(owner, approval_id)
        if latest['status'] != 'pending':
            return latest
        raise HTTPException(
            409, 'Die Erlaubnis zum Senden gehört zu einer früheren Verbindung. Bitte erneut prüfen.'
        ) from None
    outcome = 'unknown'
    try:
        outcome = await _dispatch(provider, target, access, body)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError):
        pass
    finally:
        ledger.finish(owner, approval_id, attempt['attempt'], outcome)
    return _preview(owner, approval_id)


# Abwesenheit: a fixed subject, never the one of the mail it answers (that text comes from anyone).
AWAY_SUBJECT = 'Abwesend'


async def send_automatic_reply(owner, account_id, message_id, own_html, *, recipient, before_send):
    """Abwesenheit (myai.mail_away): the one fixed answer the person approved, without a click.

    The same way and checks as a confirmed mail (signature, reply source, send permission, ledger), marked
    ``Auto-Submitted: auto-replied``, with the fixed subject „Abwesend“. It goes only to ``recipient``, the From
    address the caller checked (never a Reply-To); before_send(sender) is asked right before the mail leaves and
    refuses by raising. Returns 'sent', 'failed' or 'unknown'; raises when nothing left.
    """
    try:
        _, text, html = mail_html.compose(own_html, mail_signature.get(owner, account_id))
    except mail_html.Invalid as error:
        raise HTTPException(422, str(error)) from None
    if len(text) > ledger.MAX_BODY or len(html) > ledger.MAX_HTML:
        raise HTTPException(422, 'Der Text ist mit Signatur zu lang. Bitte kürzen.')
    with SessionLocal() as db:
        row = _grant(db, owner, account_id)
        sender, grant = row.from_address, _send_grant_revision(row)
    source = await _reply_source(owner, account_id, message_id, sender=sender, to_sender=True)
    if [address.casefold() for address in source['to']] != [recipient.casefold()] or source['cc']:
        raise HTTPException(422, 'Die Antwortadresse passt nicht zur geprüften Absenderadresse.')
    before_send(sender)
    snapshot = {**source, 'bcc': [], 'body': text, 'html': html, 'subject': AWAY_SUBJECT}
    try:
        staged = ledger.stage(owner, {**snapshot, 'auto': True, 'account_id': account_id}, grant=grant, sender=sender)
    except ledger.ApprovalError as error:
        raise HTTPException(422, str(error)) from None
    try:
        result = await _deliver(owner, staged['id'], staged, same=('to', 'cc', 'reply'), before_send=before_send)
    except BaseException:
        # Nothing left: the staged answer is closed, never sent later by anyone.
        try:
            ledger.cancel(owner, staged['id'])
        except ledger.ApprovalError:
            pass
        raise
    return result['status'] if result['status'] in ('sent', 'failed', 'unknown') else 'unknown'
