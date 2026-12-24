"""Archivieren, Löschen, gelesen/ungelesen markieren (M4e).

Mail like a normal mail program. Every change is the person's
own click in the mail view; MyAI does not change mail on its own. It needs the
right "Aufräumen" (U5 E), ticked when the mailbox is connected or later under
⋯ → „Was darf MyAI?“: Google and Outlook ask for gmail.modify or
Mail.ReadWrite in that sign-in; an IMAP mailbox uses its stored password. Deleting only moves to the trash, and "restore" brings a mail back
to the inbox, so every change can be undone.
"""

import asyncio
import re
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from myai import mail_unanswered
from myai.base.database import SessionLocal
from myai.calendar_transport import CalendarTokenClient
from myai.mail_accounts import (
    IMAP,
    MODIFY,
    _GOOGLE,
    _cancel_grant_logins,
    _grant_row,
    _managed,
    _microsoft_tenant,
    _owner,
    _require_message_id,
)
from myai.mail_search import GRAPH

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])

_GRAPH_FOLDERS = {'archive': 'archive', 'delete': 'deleteditems'}
_FOLDER_ID = re.compile(r'[A-Za-z0-9_+=/-]{1,250}')


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')

    message_id: str = Field(min_length=1, max_length=250)
    action: Literal['archive', 'delete', 'restore', 'read', 'unread']
    # For restore: where the mail was, exactly as the change returned it.
    origin: str | None = Field(default=None, max_length=500, pattern=r'^[A-Za-z0-9_+=/-]+$')


async def _call(provider, access, method, url, body=None):
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    headers = {'Authorization': 'Bearer ' + access}
    if provider == 'microsoft':
        # Immutable ids stay the same when a mail moves between folders.
        headers['Prefer'] = 'IdType="ImmutableId"'
    try:
        async with asyncio.timeout(30):
            response = await client._request(method, url, headers=headers, **({'json': body} if body else {}))
    except (httpx.HTTPError, OSError, TimeoutError, ValueError):
        raise HTTPException(502, 'Der Mailanbieter ist gerade nicht erreichbar. Bitte erneut versuchen.') from None
    if response.status_code in (401, 403):
        raise HTTPException(409, 'Bitte „Aufräumen“ für dieses Postfach erneut erlauben.')
    if response.status_code == 404:
        raise HTTPException(404, 'Nachricht nicht gefunden')
    if response.status_code == 429:
        raise HTTPException(429, 'Der Mailanbieter begrenzt gerade Änderungen. Bitte später erneut versuchen.')
    if not 200 <= response.status_code < 300:
        raise HTTPException(502, 'Der Mailanbieter hat die Änderung nicht angenommen.')
    return response


async def _google(access, message_id, action, origin):
    """Labels change, the id stays; restore undoes exactly the archive (INBOX) or the trash."""
    base = f'{_GOOGLE}/{_require_message_id(message_id)}'
    if action in ('read', 'unread'):
        key = 'removeLabelIds' if action == 'read' else 'addLabelIds'
        await _call('google', access, 'POST', base + '/modify', {key: ['UNREAD']})
        return message_id, True, None
    if action == 'restore':
        if origin == 'trash':
            await _call('google', access, 'POST', base + '/untrash')
        elif origin == 'inbox':
            await _call('google', access, 'POST', base + '/modify', {'addLabelIds': ['INBOX']})
        else:
            raise HTTPException(422, 'Unbekannter Ursprungsordner')
        return message_id, True, None
    labels = (await _call('google', access, 'GET', base + '?format=minimal')).json().get('labelIds') or []
    if action == 'archive':
        if 'INBOX' not in labels:
            return message_id, False, None  # sent or already archived: nothing to do
        await _call('google', access, 'POST', base + '/modify', {'removeLabelIds': ['INBOX']})
        return message_id, True, 'inbox'
    if 'TRASH' in labels:
        return message_id, False, None
    await _call('google', access, 'POST', base + '/trash')
    return message_id, True, 'trash'


def _folder_id(value):
    if not isinstance(value, str) or not _FOLDER_ID.fullmatch(value):
        raise HTTPException(502, 'Der Mailanbieter hat einen unbekannten Ordner gemeldet.')
    return value


async def _microsoft(access, message_id, action, origin):
    """Moves keep the immutable id; restore moves back to the folder the mail came from."""
    base = f'{GRAPH}/messages/{_require_message_id(message_id)}'
    if action in ('read', 'unread'):
        await _call('microsoft', access, 'PATCH', base, {'isRead': action == 'read'})
        return message_id, True, None
    if action == 'restore':
        if not origin or not _FOLDER_ID.fullmatch(origin):
            raise HTTPException(422, 'Unbekannter Ursprungsordner')
        target, source = origin, None
    else:
        current = (await _call('microsoft', access, 'GET', base + '?$select=parentFolderId')).json()
        source = _folder_id(current.get('parentFolderId'))
        wanted = (
            await _call('microsoft', access, 'GET', f'{GRAPH}/mailFolders/{_GRAPH_FOLDERS[action]}?$select=id')
        ).json()
        if _folder_id(wanted.get('id')) == source:
            return message_id, False, None
        target = _GRAPH_FOLDERS[action]
    moved = (await _call('microsoft', access, 'POST', base + '/move', {'destinationId': target})).json()
    new_id = moved.get('id') if isinstance(moved, dict) else None
    return (new_id if isinstance(new_id, str) and new_id else message_id), True, source


@router.post('/accounts/{account_id}/messages/change')
async def change_message(account_id: str, body: Change, owner=Depends(_owner)):
    """One change the person clicked; returns the mail's id afterwards (None if it cannot be found again)."""
    from myai import mail_imap
    from myai.mail_send import _token

    with SessionLocal() as db:
        provider = _managed(db, owner, account_id).oauth_provider
    access = await _token(owner, account_id, grant=MODIFY)
    if provider == IMAP:
        result = await asyncio.to_thread(mail_imap.change, access, body.message_id, body.action, body.origin)
    elif provider == 'google':
        result = await _google(access, body.message_id, body.action, body.origin)
    else:
        result = await _microsoft(access, body.message_id, body.action, body.origin)
    new_id, changed, origin = result
    if changed:
        mail_unanswered.forget(owner, account_id, body.message_id)
    # Undo puts the mail back where it was; only offered when it can be found again.
    undo = {'message_id': new_id, 'origin': origin} if changed and origin and new_id else None
    return {'message_id': new_id, 'action': body.action, 'changed': changed, 'undo': undo}


@router.post('/accounts/{account_id}/modify-access')
async def allow_changes(
    account_id: str, request: Request, also: list[str] = Query([], max_length=1), owner=Depends(_owner)
):
    """Allow "Aufräumen": a sign-in for Google and Outlook; an IMAP mailbox only needs the grant row."""
    from myai.mail_send import authorize

    return await authorize(account_id, request, owner, MODIFY, also)


@router.delete('/accounts/{account_id}/modify-access')
async def stop_changes(account_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        account = _managed(db, owner, account_id)
        _cancel_grant_logins(owner, account, (MODIFY,))
        grant = _grant_row(db, owner, account_id, account.oauth_provider, MODIFY)
        if grant is not None:
            db.delete(grant)
            db.commit()
    return {'modify_enabled': False}
