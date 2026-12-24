"""Portable, owner-scoped gallery metadata for direct device sync."""

import hashlib
import json
import re
from datetime import datetime

from sqlalchemy import delete, null, update

from myai.base.database import GalleryAlbum, GalleryImage, Session

from myai.app.device_chat_records import PRIVATE_CHAT_NAMES

from myai.app.device_gallery_files import normalize_gallery_ref

_MODELS = {'gallery': GalleryImage, 'gallery_album': GalleryAlbum}
_IMAGE_TEXT_LIMITS = {
    'prompt': 65536,
    'caption': 65536,
    'model': 4096,
    'size': 256,
    'quality': 256,
    'tags': 65536,
    'ai_tags': 65536,
    'camera_make': 4096,
    'camera_model': 4096,
    'gps_lat': 128,
    'gps_lng': 128,
}
_IMAGE_FIELDS = set(_IMAGE_TEXT_LIMITS) | {
    'album_id',
    'is_active',
    'favorite',
    'taken_at',
    'width',
    'height',
    'created_at',
    'updated_at',
    'file',
}
_ALBUM_FIELDS = {'name', 'description', 'cover_id', 'created_at', 'updated_at'}
_IDENTIFIER = re.compile(r'[A-Za-z0-9_.-]{1,256}')
_IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')


def attachment_refs(record):
    if record['kind'] != 'gallery' or (ref := record['values']['file']) is None:
        return {}
    return {ref['attachment_id']: ref}


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('owner required')


def _identity(identifier):
    if not isinstance(identifier, str) or not _IDENTIFIER.fullmatch(identifier) or identifier in ('.', '..'):
        raise ValueError('invalid gallery identity')


def _date(value):
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value:
        raise ValueError('invalid gallery timestamp')
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        raise ValueError('invalid gallery timestamp')
    return stamp.isoformat()


def _text(value, *, limit, optional=False):
    if value is None and optional:
        return
    if not isinstance(value, str) or len(value.encode('utf-8')) > limit:
        raise ValueError('invalid gallery text')


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'}:
        raise ValueError('invalid gallery record')
    identifier, kind, values = record['id'], record['kind'], record['values']
    if not isinstance(kind, str) or kind not in _MODELS or not isinstance(values, dict):
        raise ValueError('invalid gallery record')
    _identity(identifier)
    fields = _IMAGE_FIELDS if kind == 'gallery' else _ALBUM_FIELDS
    if (kind == 'gallery') and ('session_id' in values):
        fields = fields | {'session_id'}
        _identity(values['session_id'])
    if set(values) != fields:
        raise ValueError('invalid gallery fields')
    values = dict(values)
    for key in ('created_at', 'updated_at'):
        values[key] = _date(values[key])
    if kind == 'gallery_album':
        _text(values['name'], limit=4096)
        if not values['name'].strip():
            raise ValueError('album name required')
        _text(values['description'], limit=65536, optional=True)
        if values['cover_id'] is not None:
            _identity(values['cover_id'])
    else:
        for key, limit in _IMAGE_TEXT_LIMITS.items():
            _text(values[key], limit=limit, optional=key != 'prompt')
        if values['album_id'] is not None:
            _identity(values['album_id'])
        if values['taken_at'] is not None:
            values['taken_at'] = _date(values['taken_at'])
        if any(type(values[key]) is not bool for key in ('is_active', 'favorite')):
            raise ValueError('invalid gallery flags')
        for key in ('width', 'height'):
            dimension = values[key]
            if dimension is not None and (type(dimension) is not int or not 1 <= dimension <= 100_000):
                raise ValueError('invalid gallery dimensions')
        if values['is_active']:
            values['file'] = normalize_gallery_ref(values['file'])
            if values['file']['gallery_id'] != identifier:
                raise ValueError('gallery file identity does not match its record')
        elif values['file'] is not None:
            raise ValueError('inactive gallery record carries a file')
    return {'id': identifier, 'kind': kind, 'values': values}


def _find(db, model, identifier):
    return db.query(model).filter_by(id=identifier).populate_existing().one_or_none()


def _owned_chat(db, owner, identifier):
    if identifier is None:
        return True
    chat = _find(db, Session, identifier)
    return (
        chat is not None
        and chat.owner == owner
        and isinstance(chat.name, str)
        and chat.name.strip() not in PRIVATE_CHAT_NAMES
    )


def _image_ref(db, owner, row, gallery_store):
    linked = row.session_id is not None
    if (
        row.owner != owner
        or linked
        and (not _owned_chat(db, owner, row.session_id))
        or row.is_active not in (True, False)
        or not linked
        and not row.filename.lower().endswith(_IMAGE_SUFFIXES)
    ):
        raise ValueError('local gallery image is outside sync scope')
    if not row.is_active:
        # The gallery removes the bytes after committing a soft deletion.
        return None
    ref = gallery_store.reference(owner, row) if gallery_store is not None else None
    if ref is None:
        raise ValueError('local gallery file unavailable')
    return ref


def _cover_valid(db, owner, identifier, gallery_store, *, allow_missing=False):
    if identifier is None:
        return True
    if len(identifier) > 256 or not _IDENTIFIER.fullmatch(identifier) or identifier in ('.', '..'):
        return False
    cover = _find(db, GalleryImage, identifier)
    if cover is None:
        return allow_missing
    try:
        ref = _image_ref(db, owner, cover, gallery_store)
        return ref is None or normalize_gallery_ref(ref)['gallery_id'] == identifier
    except (OSError, ValueError):
        return False


def _owned_album(db, owner, identifier):
    if identifier is None:
        return True
    return db.query(GalleryAlbum.id).filter_by(owner=owner, id=identifier).first() is not None


def _record(db, owner, row, family, gallery_store):
    if row.owner != owner:
        raise ValueError('foreign gallery record')
    names = _IMAGE_FIELDS - {'file'} if family == 'gallery' else _ALBUM_FIELDS
    values = {key: getattr(row, key) for key in names}
    for key in ('created_at', 'updated_at', 'taken_at'):
        if values.get(key) is not None:
            values[key] = values[key].isoformat()
    if family == 'gallery':
        if not _owned_album(db, owner, row.album_id):
            raise ValueError('gallery album unavailable')
        values['file'] = _image_ref(db, owner, row, gallery_store)
        if row.session_id is not None:
            values['session_id'] = row.session_id
    else:
        if not _cover_valid(db, owner, row.cover_id, gallery_store):
            raise ValueError('gallery album cover unavailable')
    return normalize({'id': row.id, 'kind': family, 'values': values})


def identifiers(db, owner, *, limit, family):
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid gallery inventory limit')
    model = _MODELS[family]
    rows = db.query(model.id).filter_by(owner=owner).order_by(model.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('gallery inventory limit exceeded')
    return [identifier for (identifier,) in rows]


def export_with_blocked(db, owner, *, limit, family, known_ids=(), byte_budget=None, priority=(), gallery_store=None):
    _owner(owner)
    if (
        type(limit) is not int
        or limit < 1
        or byte_budget is not None
        and (type(byte_budget) is not int or byte_budget < 0)
    ):
        raise ValueError('invalid gallery export limit')
    known = set(known_ids)
    if len(known) > limit:
        raise ValueError('gallery export limit exceeded')
    model = _MODELS[family]
    ids = identifiers(db, owner, limit=limit * 2, family=family)
    positions = {identifier: index for index, identifier in enumerate(priority)}
    ids.sort(key=lambda identifier: (positions.get(identifier, len(positions)), identifier))
    records, blocked = [], set()
    for identifier in ids + sorted(known - set(ids)):
        row = _find(db, model, identifier)
        if row is None:
            continue
        if byte_budget == 0:
            blocked.add(identifier)
            continue
        try:
            record = _record(db, owner, row, family, gallery_store)
            size = len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
        except (OSError, ValueError):
            blocked.add(identifier)
            continue
        if byte_budget is not None:
            if size > byte_budget:
                blocked.add(identifier)
                continue
            byte_budget -= size
        records.append(record)
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('gallery export limit exceeded')
    return records, sorted(blocked)


def covers_valid(db, owner, records, *, gallery_store=None):
    """Check covers after their new image rows and album memberships are staged."""
    _owner(owner)
    return all(
        _cover_valid(db, owner, record['values']['cover_id'], gallery_store)
        for record in records
        if record is not None and record['kind'] == 'gallery_album'
    )


def _tombstone_filename(owner, identifier):
    seed = json.dumps([owner, identifier], ensure_ascii=True).encode('ascii')
    return hashlib.sha256(b'myai gallery tombstone\0' + seed).hexdigest() + '.png'


def _image_values(db, owner, identifier, row, values, gallery_store):
    if not _owned_album(db, owner, values['album_id']):
        return False
    if (
        row is None
        and db.query(GalleryAlbum.id)
        .filter(GalleryAlbum.cover_id == identifier)
        .filter(GalleryAlbum.owner.is_distinct_from(owner))
        .first()
        is not None
    ):
        return False
    ref = values.pop('file')
    if ref is not None:
        filename = gallery_store.filename(owner, ref, db=db) if gallery_store is not None else None
        if filename is None:
            return False
        values.update(file_hash=ref['checksum_sha256'], file_size=ref['size'])
    elif row is None:
        filename = _tombstone_filename(owner, identifier)
    else:
        filename = row.filename
    if (
        db.query(GalleryImage.id).filter(GalleryImage.filename == filename, GalleryImage.id != identifier).first()
        is not None
    ):
        return False
    values['filename'] = filename
    return True


def apply_change(db, owner, before, after, *, gallery_store=None, defer_cover=False):
    """Stage an exact metadata transition in the caller's transaction."""
    _owner(owner)
    if before is None and after is None:
        raise ValueError('change requires a gallery record')
    before = normalize(before) if before is not None else None
    after = normalize(after) if after is not None else None
    record = before or after
    family, identifier = record['kind'], record['id']
    if after is not None and (family, identifier) != (after['kind'], after['id']):
        raise ValueError('gallery identity cannot change')
    if family == 'gallery' and after is None:
        # Only the explicit, reversible inactive state can remove an image.
        return False
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    model = _MODELS[family]
    row = _find(db, model, identifier)
    try:
        actual = _record(db, owner, row, family, gallery_store) if row is not None else None
    except (OSError, ValueError):
        return False
    if actual != before:
        return False
    if family == 'gallery_album' and (row is None or after is None):
        if db.query(GalleryImage.id).filter_by(album_id=identifier).first() is not None:
            return False
    if after is None:
        db.execute(delete(model).where(model.id == identifier, model.owner == owner))
    else:
        values = dict(after['values'])
        try:
            if family == 'gallery':
                session_id = values.get('session_id')
                if not _owned_chat(db, owner, session_id):
                    return False
                values['session_id'] = session_id
                if not _image_values(db, owner, identifier, row, values, gallery_store):
                    return False
            elif not _cover_valid(db, owner, values['cover_id'], gallery_store, allow_missing=defer_cover):
                return False
        except (OSError, ValueError):
            return False
        for key in ('created_at', 'updated_at', 'taken_at'):
            if values.get(key) is not None:
                values[key] = datetime.fromisoformat(values[key])
        if row is None:
            # SQLAlchemy's client defaults otherwise change explicit NULLs.
            db.add(
                model(
                    id=identifier,
                    owner=owner,
                    **{key: null() if value is None else value for key, value in values.items()},
                )
            )
        else:
            db.execute(update(model).where(model.id == identifier, model.owner == owner).values(**values))
            db.expire(row)
    db.flush()
    return True
