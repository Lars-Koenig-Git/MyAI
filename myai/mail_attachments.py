"""Explicit downloads of files attached to a selected managed-mail message."""

import asyncio
import base64
import binascii
import json
import re
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from myai import mail_accounts as mail
from myai.calendar_connectors import _microsoft_tenant
from myai.calendar_transport import CalendarTokenClient
from myai.mail_search import GRAPH
from myai.app.network import network_access

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
# Bound both decoded files and the encoded provider response.
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
_MAX_RESPONSE_BYTES = 15 * 1024 * 1024
_MAX_PARTS = 200
_GRAPH_ID = re.compile(r'[A-Za-z0-9_+=/-]{1,2000}')
_GMAIL_PART = re.compile(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))*')


def _size(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('Ungültige Anhangsgröße')
    return value


def _filename(value):
    # Keep the name informative without allowing paths, control characters or headers.
    name = str(value or '').replace('\\', '/').split('/')[-1]
    name = ''.join(
        c for c in name if c.isprintable() and c not in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
    ).strip(' .')
    return name[:180] or 'Anhang'


def _item(key, name, size, inline=False):
    return {
        'id': key,
        'name': _filename(name),
        'size': _size(size),
        'inline': bool(inline),
        'downloadable': size <= MAX_ATTACHMENT_BYTES,
    }


def _gmail_parts(payload):
    result = []
    stack = [('0', payload)]
    count = 0
    while stack:
        path, part = stack.pop()
        count += 1
        if count > _MAX_PARTS or not isinstance(part, dict):
            raise ValueError('Zu viele oder ungültige Nachrichtenteile')
        children = part.get('parts', [])
        if not isinstance(children, list):
            raise ValueError('Ungültige Nachrichtenteile')
        stack.extend((f'{path}.{i}', child) for i, child in reversed(list(enumerate(children))))
        if part.get('filename'):
            body = part.get('body') or {}
            headers = part.get('headers') or []
            inline = any(
                str(h.get('name', '')).lower() == 'content-disposition'
                and str(h.get('value', '')).lower().startswith('inline')
                for h in headers
                if isinstance(h, dict)
            )
            result.append((_item(path, part['filename'], body.get('size'), inline), body))
    return result


async def _bounded_get(url, headers):
    # URLs are constructed below from fixed provider origins and validated IDs.
    with network_access(url, public_only=True):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=25) as client:
            async with client.stream('GET', url, headers=headers) as response:
                if 300 <= response.status_code < 400:
                    raise ValueError('Anbieterumleitung wurde abgelehnt')
                if response.status_code in (401, 403):
                    raise HTTPException(409, 'Das Mailkonto braucht eine neue Lesefreigabe')
                if response.status_code == 404:
                    raise HTTPException(404, 'Nachricht oder Anhang nicht gefunden')
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ValueError('Anbieterantwort ist zu groß')
                    data.extend(chunk)
                return json.loads(data)


async def _graph_get(access, message_id, suffix, params=None, *, download=False):
    url = GRAPH + '/messages/' + mail._require_message_id(message_id) + '/attachments' + suffix
    if params:
        url += '?' + urlencode(params)
    headers = {'Authorization': f'Bearer {access}', 'Prefer': 'IdType="ImmutableId"'}
    if download:
        return await _bounded_get(url, headers)
    client = CalendarTokenClient('microsoft', tenant=_microsoft_tenant())
    response = await client._request('GET', url, headers=headers)
    if response.status_code in (401, 403):
        raise HTTPException(409, 'Das Mailkonto braucht eine neue Lesefreigabe')
    if response.status_code == 404:
        raise HTTPException(404, 'Nachricht oder Anhang nicht gefunden')
    response.raise_for_status()
    return response.json()


async def _listing(provider, access, message_id):
    if provider == mail.IMAP:
        from myai import mail_imap

        parts = await asyncio.to_thread(mail_imap.attachments, access, message_id)
        return [(_item(key, name, size, False), {'content': content}) for key, name, size, _, content in parts]
    if provider == 'google':
        url = mail._GOOGLE + '/' + mail._require_message_id(message_id) + '?format=full'
        row = await _bounded_get(url, {'Authorization': f'Bearer {access}'})
        return _gmail_parts(row.get('payload') or {})
    if provider != 'microsoft':
        raise ValueError('Unbekannter Mailanbieter')
    row = await _graph_get(access, message_id, '', {'$select': 'id,name,size,isInline', '$top': str(_MAX_PARTS)})
    values = row.get('value')
    if not isinstance(values, list) or len(values) > _MAX_PARTS or row.get('@odata.nextLink'):
        raise ValueError('Zu viele Anhänge')
    result = []
    for value in values:
        if value.get('@odata.type') != '#microsoft.graph.fileAttachment':
            continue  # Do not follow cloud references or open attached Outlook items.
        key = value.get('id')
        if not isinstance(key, str) or not _GRAPH_ID.fullmatch(key):
            raise ValueError('Ungültige Anhangs-ID')
        result.append((_item(key, value.get('name'), value.get('size'), value.get('isInline')), None))
    return result


def _decode(data, size, *, urlsafe=False):
    if not isinstance(data, str) or len(data) > ((MAX_ATTACHMENT_BYTES + 2) // 3) * 4 + 4:
        raise ValueError('Anhang ist zu groß oder ungültig')
    try:
        raw = base64.b64decode(data + '=' * (-len(data) % 4), altchars=b'-_' if urlsafe else None, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError('Ungültige Anhangskodierung') from None
    if len(raw) != size or len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError('Anhangsgröße stimmt nicht')
    return raw


@router.get('/accounts/{account_id}/messages/attachments')
async def list_attachments(account_id: str, message_id: str = Query(..., max_length=250), owner=Depends(mail._owner)):
    mail._require_message_id(message_id)
    try:
        provider, access = await mail._mail_token(owner, account_id)
        rows = await _listing(provider, access, message_id)
        return Response(
            content=json.dumps({'attachments': [item for item, _ in rows]}, ensure_ascii=False),
            media_type='application/json',
            headers=mail._HEADERS,
        )
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Die Anhänge konnten nicht gelesen werden') from None


@router.get('/accounts/{account_id}/messages/attachments/download')
async def download_attachment(
    account_id: str,
    message_id: str = Query(..., max_length=250),
    attachment_id: str = Query(..., max_length=2000),
    owner=Depends(mail._owner),
):
    mail._require_message_id(message_id)
    try:
        provider, access = await mail._mail_token(owner, account_id)
        valid = (
            re.fullmatch(r'\d{1,4}', attachment_id)
            if provider == mail.IMAP
            else _GMAIL_PART.fullmatch(attachment_id)
            if provider == 'google'
            else _GRAPH_ID.fullmatch(attachment_id)
        )
        if not valid:
            raise HTTPException(422, 'Ungültige Anhangs-ID')
        rows = await _listing(provider, access, message_id)
        selected = next(((item, body) for item, body in rows if item['id'] == attachment_id), None)
        if selected is None:
            raise HTTPException(404, 'Anhang nicht gefunden')
        item, body = selected
        if not item['downloadable']:
            raise HTTPException(413, 'Der Anhang ist für den Download zu groß')
        if provider == mail.IMAP:
            raw = body['content']
            if len(raw) != item['size'] or len(raw) > MAX_ATTACHMENT_BYTES:
                raise ValueError('Anhangsgröße stimmt nicht')
        elif provider == 'google':
            attachment = body.get('attachmentId')
            if attachment:
                if not isinstance(attachment, str) or not _GRAPH_ID.fullmatch(attachment):
                    raise ValueError('Ungültige Anhangs-ID')
                url = (
                    mail._GOOGLE
                    + '/'
                    + mail._require_message_id(message_id)
                    + '/attachments/'
                    + quote(attachment, safe='')
                )
                body = await _bounded_get(url, {'Authorization': f'Bearer {access}'})
                if _size(body.get('size')) != item['size']:
                    raise ValueError('Anhangsgröße stimmt nicht')
            raw = _decode(body.get('data', ''), item['size'], urlsafe=True)
        else:
            body = await _graph_get(access, message_id, '/' + quote(attachment_id, safe=''), download=True)
            if body.get('@odata.type') != '#microsoft.graph.fileAttachment' or _size(body.get('size')) != item['size']:
                raise ValueError('Anhang wurde geändert')
            raw = _decode(body.get('contentBytes'), item['size'])
        headers = {
            **mail._HEADERS,
            'Content-Disposition': "attachment; filename=attachment; filename*=UTF-8''" + quote(item['name'], safe=''),
            'X-Content-Type-Options': 'nosniff',
        }
        return Response(content=raw, media_type='application/octet-stream', headers=headers)
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(502, 'Der Anhang konnte nicht heruntergeladen werden') from None
