"""Herunterladen in der Android-App (N1 b).

A WebView passes no download from its page to anyone: a file made in the page (Word, PDF of a
chat) is only a ``blob:`` address there. So in the Android app the page puts each finished file
here for a moment and opens ``/myai/android/download/<id>``; the app (HostWebView) fetches it
once with the person's own cookie and puts it into „Downloads“. Same file, same name as on the
PC. Only in the Android app, only for the person who put it there, once, for five minutes; the
file stays in memory and is never written to disk here.
"""

import asyncio
import os
import re
import secrets
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import quote, unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from myai.app.backup_crypto import MAX_ENVELOPE_BYTES
from myai.engine.auth_helpers import require_user

router = APIRouter(prefix='/api/myai/assistant/downloads')

MAX_BYTES = MAX_ENVELOPE_BYTES
OWNER_BYTES = 128 * 1024 * 1024  # all files of one person waiting at once, uploads still arriving included
TTL = 5 * 60
PER_OWNER = 8  # e.g. „Herunterladen“ of several documents at once
NAME_CHARS = 150  # counted in characters (code points), as AppDownloads.java and myaiDownload.js count
NAME_BYTES = 240  # Android allows 255 bytes; room for the „ (1)“ it adds to a taken name
_ID = re.compile(r'[A-Za-z0-9_-]{43}')
_TYPE = re.compile(r'[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}')
# What Windows forbids, and control or direction characters: as myaiDownload.js downloadName.
_FORBIDDEN = re.compile(r'[\\/:*?"<>|]+')
_ENDING = re.compile(r'\.[^\W_]{1,10}$')
_GONE = '\x00'  # where forbidden characters were, until the ends are trimmed


@dataclass
class _File:
    owner: str
    name: str
    type: str
    data: bytes
    expires: float


_files: dict[str, _File] = {}
_arriving: defaultdict[str, int] = defaultdict(int)  # bytes of uploads still coming in, per person


def _owner(request: Request):
    owner = require_user(request)
    if not owner or getattr(request.state, 'api_token', False):
        raise HTTPException(401, 'Anmeldung erforderlich')
    return owner


def _same(one: str, other: str) -> bool:
    return secrets.compare_digest(one.encode(), other.encode())


def _android():
    if os.environ.get('MYAI_RUNTIME') != 'android':
        raise HTTPException(404, 'Nur in der Android-App')


def _cut(text: str, chars: int, size: int) -> str:
    text = text[:chars]
    while len(text.encode()) > size:
        text = text[:-1]
    return text


def file_name(raw: str) -> str:
    """The name as the person sees it; nothing that leaves the Downloads folder or hides the ending.

    The ending stays when a long name is shortened; what Windows forbids becomes one „_“, and not at
    the start or end („Und in Berlin?.pdf“ → „Und in Berlin.pdf“). Same rule as myaiDownload.js.
    """
    name = unicodedata.normalize('NFC', raw)
    name = ''.join(' ' if unicodedata.category(char).startswith('C') else char for char in name)
    name = re.sub(' {2,}', ' ', name).strip(' ')
    found = _ENDING.search(name)
    ending = found.group() if found else ''
    stem = _FORBIDDEN.sub(_GONE, name[: len(name) - len(ending)])
    stem = re.sub(f'{_GONE}+', _GONE, stem).strip(f' .{_GONE}')
    stem = _cut(stem, NAME_CHARS - len(ending), NAME_BYTES - len(ending.encode())).rstrip(f' .{_GONE}')
    stem = stem.replace(_GONE, '_')
    return (stem or 'Datei') + ending


def _drop_old(now=None):
    now = time.monotonic() if now is None else now
    for key in [key for key, item in _files.items() if item.expires <= now]:
        del _files[key]


def _clear_later():
    try:
        asyncio.get_running_loop().call_later(TTL + 1, _drop_old)
    except RuntimeError:
        pass


# ---- „Alle Dateien speichern“ (Ablage F): every file of the person, with the folders of the MyAI-Ordner ----

SERIES_TTL = 30 * 60  # renewed with every file the app takes
SERIES_FILES = 20000


@dataclass
class _Entry:
    folder: tuple
    name: str
    read: object  # () -> bytes, MyAI's own copy, read only when the app takes it
    taken: bool = False


@dataclass
class _Series:
    owner: str
    entries: list
    expires: float
    listed: bool = False


_series: dict[str, _Series] = {}


def _drop_old_series(now=None):
    now = time.monotonic() if now is None else now
    for key in [key for key, item in _series.items() if item.expires <= now]:
        del _series[key]


def _entries(owner):
    """The person's files as the PC files them in its MyAI-Ordner (``move.plan``): folders, a free name in each
    folder; and the names of those that stay in MyAI. A page (``.html``) only as a document's cleaned copy, never an
    attachment as it came; nothing larger than the app takes; nothing MyAI does not have here."""
    from myai.library import move, names

    found, left, taken = [], [], defaultdict(set)
    for item in move.plan():
        if item.owner != owner:
            continue
        folder, name = tuple(item.wish[:-1]), item.wish[-1]
        page = any(str(value).lower().endswith(('.html', '.htm')) for value in (name, item.ident))
        if (page and item.kind != 'document') or item.internal.size > MAX_BYTES or not item.internal.there():
            left.append(name)  # a page also when its project title names it otherwise: its stored name says it
            continue
        name = names.free(name, taken[folder])
        taken[folder].add(name)
        found.append(_Entry(folder, name, item.internal.read))
    return found, left


@router.post('/all')
def save_all(request: Request):
    """The page asks before it hands the app ``/myai/android/save-all/<id>``: how many files, under which id."""
    from myai.library import uploads

    _android()
    owner = _owner(request)
    if owner != uploads.keeper():
        raise HTTPException(403, 'Das darf nur die Person, die dieses Gerät verwaltet.')
    entries, left = _entries(owner)
    left += [entry.name for entry in entries[SERIES_FILES:]]
    entries = entries[:SERIES_FILES]
    _drop_old_series()
    for key in [key for key, item in _series.items() if item.owner == owner]:
        del _series[key]  # one series per person: a new tap starts again
    key = secrets.token_urlsafe(32)
    _series[key] = _Series(owner, entries, time.monotonic() + SERIES_TTL)
    # The page names what stays in MyAI: the first three names and how many.
    return {'id': key, 'count': len(entries), 'left_out': left[:3], 'left_out_count': len(left)}


def _mine(key, request):
    _android()
    owner = _owner(request)
    _drop_old_series()
    series = _series.get(key) if _ID.fullmatch(key) else None
    if series is None or not _same(series.owner, owner):
        raise HTTPException(404, 'Bitte noch einmal „Alle Dateien speichern“ tippen.')
    series.expires = time.monotonic() + SERIES_TTL
    return series


@router.get('/all/{key}')
def series_list(key: str, request: Request):
    """Once, for the app: where each file goes (``Documents/MyAI/<folder>/<name>``)."""
    series = _mine(key, request)
    if series.listed:
        raise HTTPException(404, 'Bitte noch einmal „Alle Dateien speichern“ tippen.')
    series.listed = True
    return {'files': [{'folder': list(entry.folder), 'name': entry.name} for entry in series.entries]}


@router.get('/all/{key}/{number}')
def series_file(key: str, number: int, request: Request):
    """One file of the series, once; read from MyAI's own copy just now (never held in memory beforehand)."""
    series = _mine(key, request)
    if not 0 <= number < len(series.entries) or series.entries[number].taken:
        raise HTTPException(404, 'Die Datei ist nicht mehr da.')
    entry = series.entries[number]
    entry.taken = True
    try:
        data = entry.read()
    except (OSError, ValueError):
        raise HTTPException(404, 'Die Datei ist nicht mehr da.') from None
    if len(data) > MAX_BYTES:
        raise HTTPException(413, 'Die Datei ist zu groß für das Handy.')
    return Response(
        data,
        media_type='application/octet-stream',
        headers={
            'Content-Disposition': f"attachment; filename*=UTF-8''{quote(entry.name, safe='')}",
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
        },
    )


@router.post('')
async def put(request: Request):
    _android()
    owner = _owner(request)
    try:
        name = file_name(unquote(request.headers.get('x-file-name', ''), errors='strict'))
    except UnicodeDecodeError:
        raise HTTPException(422, 'Der Dateiname ist ungültig.') from None
    kind = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if not _TYPE.fullmatch(kind):
        kind = 'application/octet-stream'
    declared = request.headers.get('content-length')
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BYTES):
        raise HTTPException(413, 'Die Datei ist zu groß für das Handy.')
    _drop_old()
    waiting = sum(len(item.data) for item in _files.values() if item.owner == owner)
    data = bytearray()
    try:
        async for chunk in request.stream():
            data.extend(chunk)
            _arriving[owner] += len(chunk)
            if len(data) > MAX_BYTES:
                raise HTTPException(413, 'Die Datei ist zu groß für das Handy.')
            if waiting + _arriving[owner] > OWNER_BYTES:
                raise HTTPException(429, 'Gerade warten zu viele Dateien. Bitte gleich noch einmal herunterladen.')
    finally:
        _arriving[owner] -= len(data)
        if _arriving[owner] <= 0:
            del _arriving[owner]
    now = time.monotonic()
    _drop_old(now)
    mine = sorted((item.expires, key) for key, item in _files.items() if item.owner == owner)
    for _, key in mine[: max(0, len(mine) - PER_OWNER + 1)]:
        del _files[key]
    if sum(len(item.data) for item in _files.values() if item.owner == owner) + len(data) > OWNER_BYTES:
        raise HTTPException(429, 'Gerade warten zu viele Dateien. Bitte gleich noch einmal herunterladen.')
    key = secrets.token_urlsafe(32)
    _files[key] = _File(owner, name, kind, bytes(data), now + TTL)
    _clear_later()
    return {'id': key, 'name': name}


@router.get('/{file_id}')
async def take(file_id: str, request: Request):
    """Once: the app fetches the file and the slot is gone."""
    _android()
    owner = _owner(request)
    _drop_old()
    item = _files.get(file_id) if _ID.fullmatch(file_id) else None
    if item is None or not _same(item.owner, owner):
        raise HTTPException(404, 'Die Datei ist nicht mehr da. Bitte noch einmal herunterladen.')
    del _files[file_id]
    return Response(
        item.data,
        media_type=item.type,
        headers={
            'Content-Disposition': f"attachment; filename*=UTF-8''{quote(item.name, safe='')}",
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
        },
    )
