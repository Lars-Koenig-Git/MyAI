"""Routes of the photo search (Galerie). Folders can only be chosen on this PC itself."""

import asyncio
import json
import math
import mimetypes
import os
from pathlib import Path
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import delete, select

from myai.api.gallery.gallery_routes import _myai_gallery_owner
from myai.base.database import PhotoAlbum, PhotoAlbumExcluded, SessionLocal, utcnow_naive
from myai.library import folders
from myai.photos import caption, index, labels, model, ocr, people, search
from myai.photos.pictures import SIZES, TooLarge, forget_previews, original, preview

_HEADERS = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}
_FORWARDED = ('forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-real-ip', 'cf-connecting-ip')


def _owner(request: Request) -> str:
    return _myai_gallery_owner(request)


def _this_pc(request: Request):
    """Folders are chosen only in the browser on this PC: a direct loopback connection, no proxy, no phone."""
    host = request.client.host if request.client else None
    if (
        os.environ.get('MYAI_RUNTIME') == 'android'
        or host not in ('127.0.0.1', '::1')
        or any(request.headers.get(name) for name in _FORWARDED)
    ):
        raise HTTPException(403, 'Fotoordner lassen sich nur am PC selbst auswählen.')


def _refused(error):
    return HTTPException(400, str(error))


async def _json(request):
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, 'Ungültige Anfrage') from None
    if not isinstance(data, dict):
        raise HTTPException(400, 'Ungültige Anfrage')
    return data


def _album_dict(db, owner, row):
    items = search.album_items(db, owner, row.id) if model.ready() or not row.query else []
    return {
        'id': row.id,
        'name': row.name,
        'query': row.query,
        'filters': json.loads(row.filters or '{}'),
        'count': len(items),
        'cover': items[0]['thumb'] if items else None,
    }


router = APIRouter(tags=['photos'], dependencies=[Depends(_owner)])


@router.get('/api/photos/status')
def photo_status(request: Request):
    owner = _owner(request)
    with SessionLocal() as db:
        result = index.status(db, owner)
        result['facets'] = search.facets(db, owner)
    result['can_choose_folders'] = _can_choose(request)
    return result


def _can_choose(request):
    try:
        _this_pc(request)
    except HTTPException:
        return False
    return True


@router.post('/api/photos/search')
async def photo_search(request: Request):
    owner = _owner(request)
    data = await _json(request)
    text = data.get('text') or ''
    if not isinstance(text, str):
        raise HTTPException(400, 'Ungültige Anfrage')
    album_id = data.get('album_id')
    exact_only = data.get('exact_only', False)
    limit = data.get('limit', search.MAX_RESULTS)
    if type(exact_only) is not bool or type(limit) is not int or not 1 <= limit <= search.MAX_RESULTS:
        raise HTTPException(400, 'Ungültige Anfrage')

    def run():
        with SessionLocal() as db:
            return search.search(
                db, owner, text, data.get('filters'), album_id=album_id, exact_only=exact_only, limit=limit
            )

    try:
        return await asyncio.to_thread(run)
    except search.FilterError as error:
        raise HTTPException(400, str(error)) from None
    except LookupError:
        raise HTTPException(404, 'Album nicht gefunden') from None
    except model.ModelMissing:
        raise HTTPException(503, 'Die Fotosuche ist auf diesem Gerät noch nicht eingerichtet.') from None


@router.get('/api/photos/similar/{sha256}')
async def photo_similar(request: Request, sha256: str):
    """„Ähnliche Bilder“: the owner's photos closest to this one, by the vectors that are stored already."""
    owner = _owner(request)
    _valid_sha(sha256)

    def run():
        with SessionLocal() as db:
            return search.similar(db, owner, sha256)

    try:
        return await asyncio.to_thread(run)
    except LookupError:
        raise HTTPException(404, 'Foto nicht gefunden') from None
    except model.ModelMissing:
        raise HTTPException(503, 'Die Fotosuche ist auf diesem Gerät noch nicht eingerichtet.') from None


@router.get('/api/photos/file/{file_id}')
def photo_file(request: Request, file_id: str, size: str = Query('small')):
    owner = _owner(request)
    if size not in SIZES:
        raise HTTPException(400, 'Ungültige Größe')
    try:
        uuid.UUID(file_id)
    except ValueError:
        raise HTTPException(404, 'Foto nicht gefunden') from None
    try:
        data = preview(SessionLocal, owner, file_id, size)
    except LookupError:
        raise HTTPException(404, 'Foto nicht gefunden') from None
    return Response(data, media_type='image/jpeg', headers=_HEADERS)


@router.get('/api/photos/file/{file_id}/original')
def photo_original(request: Request, file_id: str):
    """Herunterladen (Daten verwalten, Paket 2): the photo as it lies in the folder, read only, byte for byte."""
    owner = _owner(request)
    try:
        uuid.UUID(file_id)
    except ValueError:
        raise HTTPException(404, 'Foto nicht gefunden') from None
    try:
        name, content = original(SessionLocal, owner, file_id)
    except TooLarge as error:
        raise HTTPException(413, str(error)) from None
    except LookupError:
        raise HTTPException(404, 'Foto nicht gefunden') from None
    return Response(
        content,
        media_type=mimetypes.guess_type(name)[0] or 'application/octet-stream',
        headers={**_HEADERS, 'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
    )


# ---- folders (only on this PC) ----


@router.get('/api/photos/folders/browse')
def browse(request: Request, path: str = Query(''), elsewhere: bool = Query(False)):
    _owner(request)
    _this_pc(request)
    if not path:
        return {'path': None, 'parent': None, 'folders': folders.starting_points()}
    try:
        return folders.listing(path, elsewhere=elsewhere)
    except folders.FolderRefused as error:
        raise _refused(error) from None


@router.post('/api/photos/folders')
async def add_folder(request: Request):
    owner = _owner(request)
    _this_pc(request)
    data = await _json(request)
    try:
        with SessionLocal.begin() as db:
            row = index.add_folder(db, owner, data.get('path'), elsewhere=data.get('elsewhere') is True)
            result = {'id': row.id, 'path': row.path, 'name': Path(row.path).name}
    except folders.FolderRefused as error:
        raise _refused(error) from None
    index.worker.wake()
    return result


@router.delete('/api/photos/folders/{folder_id}')
def remove_folder(request: Request, folder_id: str):
    owner = _owner(request)
    _this_pc(request)
    with SessionLocal.begin() as db:
        if not index.remove_folder(db, owner, folder_id):
            raise HTTPException(404, 'Ordner nicht gefunden')
    forget_previews()
    return {'ok': True}


@router.post('/api/photos/index/pause')
async def pause(request: Request):
    owner = _owner(request)
    data = await _json(request)
    with SessionLocal.begin() as db:
        index.set_paused(db, owner, data.get('paused') is True)
    index.worker.wake()
    return {'paused': data.get('paused') is True}


@router.post('/api/photos/index/delete')
def delete_index(request: Request):
    owner = _owner(request)
    with SessionLocal.begin() as db:
        index.delete_index(db, owner)
    forget_previews()
    return {'ok': True, 'paused': True}


# ---- albums: saved searches ----


def _album_values(data, *, partial=False):
    values = {}
    if 'name' in data or not partial:
        name = data.get('name')
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise HTTPException(400, 'Bitte gib dem Album einen Namen.')
        values['name'] = name.strip()
    if not partial:
        query = data.get('query') or ''
        if not isinstance(query, str) or len(query) > search.MAX_QUERY:
            raise HTTPException(400, 'Ungültige Suche')
        try:
            filters = search.clean_filters(data.get('filters'))
        except search.FilterError as error:
            raise HTTPException(400, str(error)) from None
        if not query.strip() and not filters:
            raise HTTPException(400, 'Ein Album braucht eine Suche oder einen Filter.')
        values['query'], values['filters'] = query.strip(), json.dumps(filters, sort_keys=True)
    return values


@router.get('/api/photos/albums')
def list_albums(request: Request):
    owner = _owner(request)
    with SessionLocal() as db:
        rows = db.execute(
            select(PhotoAlbum)
            .where(PhotoAlbum.owner == owner, PhotoAlbum.deleted_at.is_(None))
            .order_by(PhotoAlbum.created_at.desc())
        ).scalars()
        return {'albums': [_album_dict(db, owner, row) for row in rows]}


@router.post('/api/photos/albums')
async def create_album(request: Request):
    owner = _owner(request)
    values = _album_values(await _json(request))
    now = utcnow_naive()

    def create():
        with SessionLocal.begin() as db:
            row = PhotoAlbum(id=str(uuid.uuid4()), owner=owner, created_at=now, updated_at=now, **values)
            db.add(row)
            db.flush()
            return _album_dict(db, owner, row)

    return await asyncio.to_thread(create)


def _owned_album(db, owner, album_id):
    try:
        return search.album(db, owner, album_id)
    except LookupError:
        raise HTTPException(404, 'Album nicht gefunden') from None


@router.get('/api/photos/albums/{album_id}')
def get_album(request: Request, album_id: str):
    owner = _owner(request)
    with SessionLocal() as db:
        row = _owned_album(db, owner, album_id)
        try:
            version = index.generation(owner)
            items = search.album_items(db, owner, album_id)
        except model.ModelMissing:
            raise HTTPException(503, 'Die Fotosuche ist auf diesem Gerät noch nicht eingerichtet.') from None
        return {**_album_dict(db, owner, row), 'items': items, 'version': version}


@router.patch('/api/photos/albums/{album_id}')
async def rename_album(request: Request, album_id: str):
    owner = _owner(request)
    values = _album_values(await _json(request), partial=True)
    with SessionLocal.begin() as db:
        row = _owned_album(db, owner, album_id)
        row.name, row.updated_at = values['name'], utcnow_naive()
    return {'ok': True}


@router.delete('/api/photos/albums/{album_id}')
def delete_album(request: Request, album_id: str):
    owner = _owner(request)
    with SessionLocal.begin() as db:
        row = _owned_album(db, owner, album_id)
        # Kept as a tombstone, so a later device sync does not bring it back.
        row.deleted_at = row.updated_at = utcnow_naive()
    return {'ok': True}


@router.post('/api/photos/albums/{album_id}/restore')
def restore_album(request: Request, album_id: str):
    """Rückgängig after deleting an album."""
    owner = _owner(request)
    with SessionLocal.begin() as db:
        row = db.execute(
            select(PhotoAlbum).where(
                PhotoAlbum.id == album_id, PhotoAlbum.owner == owner, PhotoAlbum.deleted_at.isnot(None)
            )
        ).scalar()
        if row is None:
            raise HTTPException(404, 'Album nicht gefunden')
        row.deleted_at, row.updated_at = None, utcnow_naive()
    return {'ok': True}


def _valid_sha(sha256):
    if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in '0123456789abcdef' for c in sha256):
        raise HTTPException(400, 'Ungültiges Foto')
    return sha256


def _sha(data):
    return _valid_sha(data.get('sha256'))


@router.post('/api/photos/albums/{album_id}/exclude')
async def exclude_photo(request: Request, album_id: str):
    owner = _owner(request)
    sha256 = _sha(await _json(request))
    with SessionLocal.begin() as db:
        row = _owned_album(db, owner, album_id)
        known = db.execute(
            select(PhotoAlbumExcluded).where(
                PhotoAlbumExcluded.album_id == album_id, PhotoAlbumExcluded.sha256 == sha256
            )
        ).scalar()
        if known is None:
            db.add(PhotoAlbumExcluded(id=str(uuid.uuid4()), owner=owner, album_id=album_id, sha256=sha256))
        row.updated_at = utcnow_naive()
    return {'ok': True}


@router.post('/api/photos/albums/{album_id}/include')
async def include_photo(request: Request, album_id: str):
    """Rückgängig for „Aus diesem Album entfernen“."""
    owner = _owner(request)
    sha256 = _sha(await _json(request))
    with SessionLocal.begin() as db:
        row = _owned_album(db, owner, album_id)
        db.execute(
            delete(PhotoAlbumExcluded).where(
                PhotoAlbumExcluded.album_id == album_id, PhotoAlbumExcluded.sha256 == sha256
            )
        )
        row.updated_at = utcnow_naive()
    return {'ok': True}


# ---- the person's own words for a photo ----


async def _change_labels(request, change):
    owner = _owner(request)
    data = await _json(request)
    sha256 = _sha(data)
    try:
        with SessionLocal.begin() as db:
            return {'labels': change(db, owner, sha256, data.get('label'))}
    except labels.LabelError as error:
        raise _refused(error) from None
    except LookupError:
        raise HTTPException(404, 'Foto nicht gefunden') from None


@router.post('/api/photos/labels')
async def add_label(request: Request):
    return await _change_labels(request, labels.add)


@router.post('/api/photos/labels/remove')
async def remove_label(request: Request):
    """Rückgängig of this is add_label."""
    return await _change_labels(request, labels.remove)


@router.get('/api/photos/labels/{sha256}')
def photo_labels(request: Request, sha256: str):
    owner = _owner(request)
    _valid_sha(sha256)
    with SessionLocal() as db:
        if not labels.known(db, owner, sha256):
            raise HTTPException(404, 'Foto nicht gefunden')
        return {'labels': labels.of_photo(db, owner, sha256)}


# ---- optional local extras: text on pictures, descriptions, events, people ----

_PEOPLE_OFF = 'Personen-Erkennung ist ausgeschaltet.'
MAX_GAP_HOURS = 24 * 365
MAX_EVENT_DAYS = 366


def _explained(status):
    """The status with a reason that starts with what it means for the person; the module's own words follow as the
    detail."""
    if status['ready']:
        return status
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return {**status, 'reason': 'Diese Funktion ist nur auf dem PC verfügbar'}
    return {**status, 'reason': f'Auf diesem PC nicht eingerichtet: {status["reason"]}'}


@router.get('/api/photos/extras/status')
def extras_status(request: Request):
    """What of the optional local features works here; only looks, never loads, downloads or installs. The reasons say
    either that something is not set up on this PC, or that it runs on the PC only (asked on the phone)."""
    owner = _owner(request)
    faces = people.available()
    with SessionLocal() as db:
        enabled = people.is_enabled(db, owner)
    return {
        'ocr': _explained(ocr.available()),
        'caption': _explained(caption.available()),
        'people': {'available': faces['ready'], 'enabled': enabled, 'reason': _explained(faces)['reason']},
    }


def _known_photo(db, owner, sha256):
    if not labels.known(db, owner, sha256):
        raise HTTPException(404, 'Foto nicht gefunden')


@router.get('/api/photos/text/{sha256}')
def photo_text(request: Request, sha256: str):
    """The text read from this picture; '' when there is none (or it was not read yet)."""
    owner = _owner(request)
    _valid_sha(sha256)
    with SessionLocal() as db:
        _known_photo(db, owner, sha256)
        return {'sha256': sha256, 'text': ocr.text_of(db, owner, sha256)}


@router.get('/api/photos/caption/{sha256}')
def photo_caption(request: Request, sha256: str):
    """The description of this picture; '' when there is none (or it was not described yet)."""
    owner = _owner(request)
    _valid_sha(sha256)
    with SessionLocal() as db:
        _known_photo(db, owner, sha256)
        return {'sha256': sha256, 'caption': caption.caption_of(db, owner, sha256)}


@router.get('/api/photos/events')
def photo_events(request: Request, gap_hours: str = Query(''), max_days: str = Query('')):
    """Events from date and place of the owner's photos; needs no model."""
    owner = _owner(request)
    try:
        gap = float(gap_hours) if gap_hours else people.GAP_HOURS
        days = int(max_days) if max_days else people.MAX_DAYS
    except ValueError:
        raise HTTPException(422, 'Ungültiger Zeitraum') from None
    if not math.isfinite(gap) or not 0 < gap <= MAX_GAP_HOURS or not 1 <= days <= MAX_EVENT_DAYS:
        raise HTTPException(422, 'Ungültiger Zeitraum')
    with SessionLocal() as db:
        photos = [
            {'sha256': item.sha256, 'taken_at': item.taken, 'place': item.place, 'country': item.country}
            for item in search.candidates(db, owner, {})
        ]
    return {'events': people.group_events(photos, gap_hours=gap, max_days=days)}


def _with_people(work):
    """Runs ``work(db)`` in one transaction and answers the errors of myai.photos.people in plain words."""
    try:
        with SessionLocal.begin() as db:
            return work(db)
    except people.PeopleOff:
        raise HTTPException(409, _PEOPLE_OFF) from None
    except people.NotFound as error:
        raise HTTPException(404, f'{error}.') from None
    except ValueError as error:
        raise HTTPException(422, f'{error}.') from None


def _word(data, name):
    value = data.get(name)
    if not isinstance(value, str) or not value:
        raise HTTPException(422, 'Ungültige Anfrage')
    return value


@router.get('/api/photos/people/settings')
def people_settings(request: Request):
    owner = _owner(request)
    with SessionLocal() as db:
        return {'enabled': people.is_enabled(db, owner)}


@router.post('/api/photos/people/settings')
async def change_people_settings(request: Request):
    """Switching off deletes every face and person at once, unless ``wipe`` is false."""
    owner = _owner(request)
    data = await _json(request)
    enabled, wipe = data.get('enabled'), data.get('wipe', True)
    if not isinstance(enabled, bool) or not isinstance(wipe, bool):
        raise HTTPException(422, 'Ungültige Einstellung')
    # ``wipe`` means something only when switching off.
    result = _with_people(lambda db: people.set_enabled(db, owner, enabled, wipe=wipe and not enabled))
    if enabled:
        index.worker.wake()  # the faces of the photos read already are looked for at once
    return result


@router.get('/api/photos/faces/{sha256}')
def photo_faces(request: Request, sha256: str):
    """The faces found in this photo: id, box (parts of the picture) and person; never the feature vectors."""
    owner = _owner(request)
    _valid_sha(sha256)

    def read(db):
        people.require_enabled(db, owner)
        _known_photo(db, owner, sha256)
        return {'sha256': sha256, 'faces': people.faces_in_photo(db, owner, sha256)}

    return _with_people(read)


@router.get('/api/photos/people/unassigned')
def unassigned_faces(request: Request):
    """Suggested groups of faces without a person, with the name of a suggested person; assigns nothing."""
    owner = _owner(request)

    def read(db):
        groups = people.cluster_unassigned(db, owner)
        names = {person['id']: person['name'] for person in people.list_people(db, owner)}
        return {'groups': [{**group, 'suggested_name': names.get(group['suggested_person'])} for group in groups]}

    return _with_people(read)


@router.get('/api/photos/people')
def list_people(request: Request):
    owner = _owner(request)
    with SessionLocal() as db:
        if not people.is_enabled(db, owner):
            return {'enabled': False, 'people': []}
        return {'enabled': True, 'people': people.list_people(db, owner)}


@router.post('/api/photos/people')
async def create_person(request: Request):
    owner = _owner(request)
    data = await _json(request)
    return _with_people(lambda db: people.create_person(db, owner, data.get('name')))


@router.patch('/api/photos/people/{person_id}')
async def rename_person(request: Request, person_id: str):
    owner = _owner(request)
    data = await _json(request)
    return _with_people(lambda db: people.rename_person(db, owner, person_id, data.get('name')))


@router.post('/api/photos/people/merge')
async def merge_people(request: Request):
    """The faces of ``source_id`` go to ``target_id``; the source person is removed."""
    owner = _owner(request)
    data = await _json(request)
    source, target = _word(data, 'source_id'), _word(data, 'target_id')
    return _with_people(lambda db: people.merge_people(db, owner, target, [source]))


@router.post('/api/photos/people/assign')
async def assign_face(request: Request):
    owner = _owner(request)
    data = await _json(request)
    face, person = _word(data, 'face_id'), _word(data, 'person_id')
    _with_people(lambda db: people.assign_face(db, owner, face, person))
    return {'ok': True}


@router.post('/api/photos/people/unassign')
async def unassign_face(request: Request):
    owner = _owner(request)
    face = _word(await _json(request), 'face_id')
    _with_people(lambda db: people.unassign_face(db, owner, face))
    return {'ok': True}


@router.get('/api/photos/people/{person_id}/photos')
def person_photos(request: Request, person_id: str):
    owner = _owner(request)
    return _with_people(lambda db: {'photos': people.photos_of_person(db, owner, person_id)})


@router.delete('/api/photos/people/{person_id}')
def delete_person(request: Request, person_id: str):
    """The person goes; their faces stay without a name."""
    owner = _owner(request)
    return _with_people(lambda db: {'ok': True, 'faces': people.delete_person(db, owner, person_id)})
