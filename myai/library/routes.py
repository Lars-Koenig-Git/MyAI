"""``/api/library``: „Deine Dateien“ in Einstellungen → Daten, the first start, „Im Ordner zeigen“.

Choosing, moving, copying and showing work only in the browser on this PC (a direct loopback connection, no
proxy, not the phone); every device may read where the files lie.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Query, Request

from myai.app import brain_json
from myai.engine.auth_helpers import require_user
from myai.library import folders, move, place, relink, scan, show, store, uploads

router = APIRouter()
_FORWARDED = ('forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-real-ip', 'cf-connecting-ip')
NOT_HERE = 'Den Ort deiner Dateien wählst du am PC selbst.'
NOT_YOURS = 'Das darf nur die Person, die dieses Gerät verwaltet.'


def _owner(request: Request):
    """The signed-in person – only the account that manages this device (one person per device)."""
    owner = require_user(request)
    if not owner or getattr(request.state, 'api_token', False):
        raise HTTPException(401, 'Anmeldung erforderlich')
    if owner != uploads.keeper():
        raise HTTPException(403, NOT_YOURS)
    return owner


def _phone():
    """The Android app: its files stay in MyAI; a folder of its own comes with part F."""
    return os.environ.get('MYAI_RUNTIME') == 'android'


def _here(request):
    host = request.client.host if request.client else None
    return not _phone() and host in ('127.0.0.1', '::1') and not any(request.headers.get(name) for name in _FORWARDED)


def this_pc(request):
    """Only on this PC (not the phone app, not from elsewhere): what opens a window or chooses a folder."""
    if not _here(request):
        raise HTTPException(403, NOT_HERE)


def _handler(request):
    handler = getattr(request.app.state, 'upload_handler', None)
    if handler is None or handler.library is None:
        raise HTTPException(503, 'Die Ablage ist noch nicht bereit.')
    return handler


async def _json(request):
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, 'Ungültige Anfrage') from None
    if not isinstance(data, dict):
        raise HTTPException(400, 'Ungültige Anfrage')
    return data


def _path(data):
    raw = data.get('path')
    if raw is not None and not isinstance(raw, str):
        raise HTTPException(400, 'Ungültige Anfrage')
    return raw


@router.get('/api/library/place')
def where(request: Request):
    _owner(request)
    return describe(here=_here(request))


def describe(*, here):
    """Where the files lie, as „Deine Dateien“ and the first start show it; choices only ``here``."""
    now = place.current()
    state, sentence = place.status(now)
    job = move.current()
    result = {
        'kind': now.kind,
        'chosen': place.chosen(),
        'path': str(now.path) if now.folder else None,
        'display': place.display(now.path) if now.folder else 'Nur in MyAI',
        'state': state,
        'message': sentence,
        'notes': place.notes(now.path) if now.folder else [],
        'job': job.view() if job is not None else None,
        'problem': store.problem(),
        'can_choose': here,
        'on_phone': _phone(),
        'protected': brain_json.active(),
        'internal_note': place.internal_note(),
        'counts': move.summary() if now.folder else {'in_folder': 0, 'waiting': 0},
    }
    if result['can_choose'] and not place.chosen():
        result['suggestions'] = place.suggestions()
    return result


@router.get('/api/library/suggestions')
def suggestions(request: Request):
    _owner(request)
    this_pc(request)
    return {'suggestions': place.suggestions()}


@router.get('/api/library/folders/browse')
def browse(request: Request, path: str = Query(''), elsewhere: bool = Query(False)):
    _owner(request)
    this_pc(request)
    if not path:
        return {'path': None, 'parent': None, 'folders': folders.starting_points(folders.DOCUMENTS)}
    try:
        return folders.listing(path, elsewhere=elsewhere)
    except folders.FolderRefused as error:
        raise HTTPException(400, str(error)) from None


@router.post('/api/library/check')
async def check(request: Request):
    """Where the files would lie for this choice, and what to say about it; nothing is created."""
    _owner(request)
    this_pc(request)
    data = await _json(request)
    try:
        target = place.target_for(_path(data) or '', elsewhere=data.get('elsewhere') is True)
        place.probe(target)
    except folders.FolderRefused as error:
        raise HTTPException(400, str(error)) from None
    return {'path': str(target), 'display': place.display(target), 'notes': place.notes(target)}


async def _start(request, *, copy):
    _owner(request)
    this_pc(request)
    data = await _json(request)
    kind = data.get('kind', place.FOLDER if copy else None)
    path = _path(data)
    # „Nur in MyAI“ only when it is said; a folder only with its path.
    if kind == place.INTERNAL and not copy and path is None:
        folder = None
    elif kind == place.FOLDER and path:
        folder = path
    else:
        raise HTTPException(400, 'Bitte wähle einen Ordner.')
    try:
        job = move.start(
            _handler(request),
            folder=folder,
            elsewhere=data.get('elsewhere') is True,
            copy=copy,
        )
    except folders.FolderRefused as error:
        raise HTTPException(400, str(error)) from None
    return job.view()


@router.post('/api/library/move')
async def change(request: Request):
    """„Ort ändern“: ``{"kind": "ordner", "path": …}`` or ``{"kind": "intern"}`` („Nur in MyAI“)."""
    return await _start(request, copy=False)


@router.post('/api/library/copy')
async def copy(request: Request):
    """„Alle Dateien als Ordner speichern …“: an open copy, the place stays."""
    return await _start(request, copy=True)


@router.get('/api/library/move')
def progress(request: Request):
    _owner(request)
    job = move.current()
    return job.view() if job is not None else {'state': None}


@router.delete('/api/library/move')
def stop(request: Request):
    _owner(request)
    this_pc(request)
    return {'cancelled': move.cancel()}


@router.post('/api/library/retry')
def retry(request: Request):
    """„Erneut versuchen“: look at the folder again and file what waits."""
    _owner(request)
    place.forget_cached()
    state, sentence = place.status()
    if state == place.REACHABLE:
        store.later(_handler(request).library.file_all)
    return {'state': state, 'message': sentence}


@router.post('/api/library/show')
async def show_folder(request: Request):
    """„Im Ordner zeigen“: the MyAI-Ordner, or one upload of this person marked in it."""
    owner = _owner(request)
    this_pc(request)
    data = await _json(request)
    target = None
    ident = data.get('upload')
    if ident is not None:
        handler = _handler(request)
        if not isinstance(ident, str) or not handler.validate_upload_id(ident):
            raise HTTPException(400, 'Ungültige Anfrage')
        info = handler.get_upload_info(ident)
        if not info or info.get('owner') != owner:
            raise HTTPException(404, 'Datei nicht gefunden.')
        located = handler.located(info)
        if not located:
            raise HTTPException(409, 'Diese Datei liegt nur in MyAI.')
        target = located
    if not show.show(target):
        raise HTTPException(409, 'Der Ordner lässt sich hier nicht öffnen.')
    return {'ok': True}


# ---- changes made outside MyAI (Teil B) ----


def _upload_of(request, owner, ident):
    handler = _handler(request)
    if not isinstance(ident, str) or not handler.validate_upload_id(ident):
        raise HTTPException(400, 'Ungültige Anfrage')
    info = handler.get_upload_info(ident)
    if not info or info.get('owner') != owner:
        raise HTTPException(404, 'Datei nicht gefunden.')
    return handler


def _file_of(request, owner, ident, kind):
    """An upload of this person, or a file of another store of the Ablage (only the device's account gets here)."""
    if kind == store.UPLOAD:
        return _upload_of(request, owner, ident)
    if not store.known(kind) or not isinstance(ident, str) or not 0 < len(ident) <= 200:
        raise HTTPException(400, 'Ungültige Anfrage')
    if store.entry(kind, ident) is None:
        raise HTTPException(404, 'Datei nicht gefunden.')
    return _handler(request)


def _done(work):
    try:
        return {'notices': work() or []}
    except relink.Refused as error:
        raise HTTPException(409, str(error)) from None


@router.get('/api/library/notices')
def notices(request: Request, project: str | None = Query(None)):
    """What MyAI followed in the folder (said once), and the folders it asks about."""
    _owner(request)
    return {'notices': scan.take(project), 'questions': scan.questions() if project is None else []}


@router.get('/api/library/missing/{upload}')
def missing(upload: str, request: Request, kind: str = Query(store.UPLOAD)):
    """„Datei fehlt“: where the same file lies now, and whether MyAI can put it back itself. ``kind``: the
    store of the file (uploads unless said)."""
    owner = _owner(request)
    this_pc(request)
    _file_of(request, owner, upload, kind)
    try:
        return relink.missing(upload, kind)
    except relink.Refused as error:
        raise HTTPException(409, str(error)) from None


@router.post('/api/library/missing/{upload}/assign')
async def assign(upload: str, request: Request, kind: str = Query(store.UPLOAD)):
    """„Datei zuordnen“: ``{"path": …}`` (found in the MyAI-Ordner) or, for an upload, ``{"upload": …}``."""
    owner = _owner(request)
    this_pc(request)
    handler = _file_of(request, owner, upload, kind)
    data = await _json(request)
    if isinstance(data.get('path'), str):
        return _done(lambda: relink.assign(handler, owner, upload, data['path'], kind))
    if kind != store.UPLOAD:
        raise HTTPException(400, 'Ungültige Anfrage')
    other = data.get('upload')
    _upload_of(request, owner, other)
    return _done(lambda: relink.assign_other(handler, owner, upload, other))


@router.post('/api/library/missing/{upload}/restore')
def restore(upload: str, request: Request, kind: str = Query(store.UPLOAD)):
    """„Wieder holen“."""
    owner = _owner(request)
    this_pc(request)
    _file_of(request, owner, upload, kind)
    return _done(lambda: relink.restore(owner, upload, kind))


@router.post('/api/library/undo')
async def undo(request: Request):
    """„Rückgängig“ after MyAI followed a change made in the folder."""
    owner = _owner(request)
    this_pc(request)
    data = await _json(request)
    if not isinstance(data.get('token'), str):
        raise HTTPException(400, 'Ungültige Anfrage')
    return _done(lambda: relink.undo(_handler(request), owner, data['token']))


@router.post('/api/library/questions')
async def answer(request: Request):
    """„‚Steuer 2026‘ (12 Dateien) als Projekt anlegen?“ – ``{"name": …, "yes": true|false}``."""
    owner = _owner(request)
    this_pc(request)
    data = await _json(request)
    if not isinstance(data.get('name'), str) or not isinstance(data.get('yes'), bool):
        raise HTTPException(400, 'Ungültige Anfrage')
    return _done(lambda: relink.answer(owner, data['name'], data['yes']))
