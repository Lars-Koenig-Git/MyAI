"""The phone's routes for the photos of the paired PC. The phone keeps nothing: no index, no pictures on disk."""

import asyncio
import base64
import mimetypes
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from myai.api.gallery.gallery_routes import _myai_gallery_owner
from myai.app import device_photo_link as link
from myai.base.database import SessionLocal
from myai.base.attachment_refs import display_filename

_HEADERS = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
MAX_BODY = 4096
_KEY = re.compile(r'[fg]:[0-9a-zA-Z-]{1,64}')


def _owner(request: Request) -> str:
    return _myai_gallery_owner(request)


router = APIRouter(tags=['photos'], dependencies=[Depends(_owner)])


async def _closed(request):
    """Returns once the page has closed the connection."""
    while (await request.receive())['type'] != 'http.disconnect':
        pass


async def _ask(request, owner, message):
    """(state, header, bytes): state „ok“, or why there is nothing. A page that gave up (cancelled, typed on)
    ends the question to the PC too."""
    cancel = link.Cancellation()
    question = asyncio.ensure_future(
        asyncio.to_thread(link.ask, SessionLocal, owner, {'v': 1, **message}, cancel=cancel)
    )
    # Waited for, not polled: behind the app's middleware ``is_disconnected`` never says yes.
    gone = asyncio.ensure_future(_closed(request))
    try:
        await asyncio.wait({question, gone}, return_when=asyncio.FIRST_COMPLETED)
        if not question.done():
            cancel.cancel()
        header, payload = await question
    except asyncio.CancelledError:
        cancel.cancel()
        raise
    except link.Unreachable as error:
        return error.reason, None, None
    finally:
        gone.cancel()
    if header['ok']:
        return 'ok', header, payload
    return str(header.get('error') or 'busy'), header, None


@router.get('/api/photos/remote/status')
async def remote_status(request: Request):
    owner = _owner(request)
    state, header, _ = await _ask(request, owner, {'op': 'status'})
    if state != 'ok':
        return {'state': state}
    header.pop('ok')
    return {'state': 'ok', **header}


@router.post('/api/photos/remote/search')
async def remote_search(request: Request):
    owner = _owner(request)
    body = await request.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, 'Die Suche ist zu lang.')
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, 'Ungültige Anfrage') from None
    if not isinstance(data, dict):
        raise HTTPException(400, 'Ungültige Anfrage')
    message = {
        'op': 'search',
        'text': data.get('text') or '',
        'filters': data.get('filters'),
        'exact_only': data.get('exact_only', False),
        'offset': data.get('offset', 0),
        'limit': data.get('limit', 12),
    }
    state, header, _ = await _ask(request, owner, message)
    if state == 'invalid':
        raise HTTPException(400, 'Ungültige Anfrage')
    if state != 'ok':
        return {'state': state}
    items = []
    for item in header['items']:
        data = base64.b64decode(item.pop('thumb'), validate=True)
        items.append({**item, 'thumb': 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii')})
    header.pop('ok')
    return {'state': 'ok', **header, 'items': items}


@router.get('/api/photos/remote/image')
async def remote_image(request: Request, id: str = Query(''), size: str = Query('large')):
    owner = _owner(request)
    if not _KEY.fullmatch(id) or size not in ('large', 'original'):
        raise HTTPException(400, 'Ungültige Anfrage')
    state, header, payload = await _ask(request, owner, {'op': 'image', 'id': id, 'size': size})
    if state != 'ok' or payload is None:
        raise HTTPException(
            {'not_found': 404, 'too_large': 413}.get(state, 502),
            {
                'not_found': 'Dieses Foto gibt es am PC nicht mehr.',
                'too_large': 'Das Foto ist zu groß zum Herunterladen.',
            }.get(state, 'Dein PC ist gerade nicht erreichbar.'),
        )
    if size == 'large':
        return Response(payload, media_type='image/jpeg', headers=_HEADERS)
    name = display_filename(str(header.get('name') or ''), 'Foto')
    return Response(
        payload,
        media_type=mimetypes.guess_type(name)[0] or 'application/octet-stream',
        headers={**_HEADERS, 'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
    )
