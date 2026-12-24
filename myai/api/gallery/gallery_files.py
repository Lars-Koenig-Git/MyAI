"""Ablage Teil D: the pictures of the gallery as real files in the MyAI-Ordner.

``Bilder\\IMG_0412.jpg``, an album is a folder: ``Bilder\\Urlaub 2026\\IMG_0412.jpg``. The name is the one the
gallery shows (its ``prompt``), with the file's ending. MyAI's own copy (``generated_images/<filename>``, protected
in a protected profile) is the Ablage's ``Internal``; once a picture lies in the folder, that file is the picture and
MyAI reads it there (``stored_path``). With „Nur in MyAI“ everything stays as before.

Whatever stores, moves or deletes a picture (upload, chat, a generated picture, device sync, restore, albums) is
followed after its commit (``_changed``): new and moved pictures are filed (``store.file``/``store.relocate``), a
deleted one leaves the folder at once, before its own copy goes – unless the person changed the file meanwhile,
then it stays where it is. Only the pictures of the account that manages the device (``uploads.keeper``).

What the person does in the folder (Ablage Teil B, ``scan``): a picture renamed or moved into another album folder
is renamed or moved in the gallery (``_follow``, the album with „Rückgängig“), a changed one is shown as it is now
(``_edited``), one laid into ``Bilder`` or an album folder joins the gallery (``_arrived``, a new folder is a new
album, with „Rückgängig“). Deleted outside, a picture is „Fehlt im MyAI-Ordner“, never deleted
(``relink``: „Datei zuordnen“). The notices are the gallery's (``NOTICES``).
"""

from __future__ import annotations

import hashlib
import logging
import uuid

from sqlalchemy import event
from sqlalchemy.orm import Session, object_session

from myai.base.database import GalleryAlbum, GalleryImage
from myai.library import names, place, store as library, uploads

KIND = 'image'
PICTURES = 'Bilder'
# A picture's name in the folder: the gallery's name for it, cut where a long description would make it unwieldy.
NAME_CHARS = 80
ENDINGS = {'png', 'jpg', 'jpeg', 'webp', 'gif', 'heic', 'heif', 'mp4', 'mov', 'webm', 'mkv', 'm4v'}
# What joins the gallery from the folder: the pictures its upload takes.
SHOWN = {'png', 'jpg', 'jpeg', 'webp', 'gif'}
NOTICES = 'bilder'  # the notices of the folder look for the gallery (``scan.take``)
QUIET = 'myai_bilder_still'  # a change that came from the folder: nothing is moved after its commit

log = logging.getLogger(__name__)


# ---- where a picture lies ----


def wish(row, album=None):
    """``('Bilder', [album,] name.ext)`` for a gallery picture."""
    ending = row.filename.rpartition('.')[2].lower() if '.' in row.filename else ''
    stem = ' '.join(str(row.prompt or '').split())
    head, dot, tail = stem.rpartition('.')
    if dot and head and tail.casefold() in ENDINGS:  # „IMG_0412.jpg“ as the gallery's name: no second ending
        stem = head
    stem = stem[:NAME_CHARS].rstrip(' .') or 'Bild'
    name = names.file(f'{stem}.{ending}' if ending else stem)
    if album is not None:
        return (PICTURES, names.folder(album.name), name)
    return (PICTURES, name)


def stored_path(row):
    """Where the bytes of a gallery picture lie now: its file in the MyAI-Ordner, or MyAI's own copy."""
    from myai.api.gallery.gallery_routes import _gallery_image_path

    found = library.locate(KIND, row.id) if place.current().folder is not None else None
    return found if found is not None else _gallery_image_path(row.filename)


def located(filename):
    """The file of the picture stored as ``filename`` in the MyAI-Ordner, or None (it lies in MyAI's own place)."""
    from myai.base.database import SessionLocal

    if place.current().folder is None or not isinstance(filename, str):
        return None
    with SessionLocal() as db:
        ident = db.query(GalleryImage.id).filter_by(filename=filename).scalar()
    return library.locate(KIND, ident) if ident else None


def missing(row):
    """Whether the picture's file is gone: from the MyAI-Ordner (deleted or moved out of it outside MyAI), or from
    MyAI's own place (left out of a backup)."""
    from myai.api.gallery.gallery_routes import _gallery_image_path

    known = library.entry(KIND, row.id) if place.current().folder is not None else None
    if known is not None and known['state'] != library.WARTET:
        found = library.locate(KIND, row.id)
        return found is None or not found.is_file()
    try:
        return not _gallery_image_path(row.filename).is_file()
    except Exception:
        return True


# ---- the Ablage's view of the gallery ----


def _internal(ident):
    from myai.api.gallery.gallery_routes import _gallery_image_path
    from myai.base.database import SessionLocal

    with SessionLocal() as db:
        row = db.get(GalleryImage, ident)
        if row is None or not row.is_active:
            return None
        filename, digest, size = row.filename, row.file_hash, row.file_size
    try:
        path = _gallery_image_path(filename)
    except Exception:
        return None
    if not digest:  # an older generated picture: its checksum from the bytes
        try:
            from myai.base.atomic_io import read_file_bytes

            digest = hashlib.sha256(read_file_bytes(path, limit=library.MAX_FILE_BYTES)).hexdigest()
        except (OSError, ValueError):
            return None
    # Without its file (left out of a backup) the picture's size still lets a MyAI-Ordner taken over find it.
    return library.Internal.file(path, digest, size)


def _plan(db):
    """Every active picture of the device's person: ``(owner, id, wish)``."""
    from sqlalchemy import inspect

    owner = uploads.keeper()
    if not owner or not inspect(db.get_bind()).has_table(GalleryImage.__tablename__):
        return []  # a profile without a gallery yet
    albums = {album.id: album for album in db.query(GalleryAlbum).filter_by(owner=owner)}
    rows = db.query(GalleryImage).filter(GalleryImage.owner == owner, GalleryImage.is_active.is_(True))
    return [(owner, row.id, wish(row, albums.get(row.album_id))) for row in rows]


def connect():
    """Once at start (``setup_gallery_routes``): the pictures hang into the Ablage and its look at the folder."""
    from myai.library import relink, scan

    library.register_kind(KIND, _internal, plan=_plan)
    scan.register(KIND, follow=_follow, changed=_edited)
    scan.register_area(PICTURES, _arrived)
    relink.register_undo('bild-neu', _undo_new)
    relink.register_undo('bild-album', _undo_album)


# ---- following the gallery after each commit ----


@event.listens_for(GalleryImage, 'after_insert')
@event.listens_for(GalleryImage, 'after_update')
def _picture(_mapper, _connection, row):
    _note(row, 'myai_bilder', row.id)


@event.listens_for(GalleryAlbum, 'after_update')
def _album(_mapper, _connection, album):
    _note(album, 'myai_bilder_alben', album.id)


def _note(row, key, ident):
    session = object_session(row)
    if session is not None:
        session.info.setdefault(key, set()).add(ident)


@event.listens_for(Session, 'after_commit')
def _stored(session):
    if session.in_nested_transaction():
        return
    pictures, albums = session.info.pop('myai_bilder', set()), session.info.pop('myai_bilder_alben', set())
    if session.info.pop(QUIET, False):
        return  # the folder said so: its file lies where it should
    if (pictures or albums) and place.current().folder is not None:
        _changed(pictures, albums)


@event.listens_for(Session, 'after_rollback')
def _dropped(session):
    if not session.in_nested_transaction():
        session.info.pop('myai_bilder', None)
        session.info.pop('myai_bilder_alben', None)
        session.info.pop(QUIET, None)


def _changed(pictures, albums):
    """Deleted pictures leave the folder now (their own copy goes right after the commit); new, moved and renamed
    albums' pictures follow on the Ablage's worker."""
    from myai.base.database import SessionLocal

    owner = uploads.keeper()
    if not owner:
        return
    with SessionLocal() as db:
        rows = db.query(GalleryImage).filter(GalleryImage.owner == owner)
        found = rows.filter(GalleryImage.id.in_(pictures)).all() if pictures else []
        if albums:
            found += rows.filter(GalleryImage.album_id.in_(albums)).all()
        gone = {row.id for row in found if not row.is_active}
        here = {row.id for row in found if row.is_active}
    for ident in gone:
        _discard(ident)
    if here:
        library.later(_file, owner, here)


def _file(owner, idents):
    """File new pictures, move those whose album or name changed (a picture changed outside MyAI stays where it
    is), and put a newer version from another device in its place (``_renew``)."""
    from myai.base.database import SessionLocal

    with SessionLocal() as db:
        wanted = {ident: item for _, ident, item in _plan(db) if ident in idents}
        hashes = dict(db.query(GalleryImage.id, GalleryImage.file_hash).filter(GalleryImage.id.in_(list(wanted))))
    for ident, item in wanted.items():
        known = library.entry(KIND, ident)
        if known is None:
            library.file(KIND, ident, owner, item)
        elif hashes.get(ident) and known['sha256'] and hashes[ident] != known['sha256'] and _arrived_here(ident):
            _renew(owner, ident, item, known)
        else:
            library.relocate(KIND, ident, item, exact=True)  # renamed, or into another album


def _arrived_here(ident):
    found = library.internal(KIND, ident)
    return found is not None and found.there()


def _renew(owner, ident, wish, known):
    """The same picture in a newer version (changed on another device; the sync brought its bytes into MyAI): the
    file in the folder becomes the new one – unless the person changed it here, then theirs stays and the new one
    lies beside it, as with project files (``store._NEWER``)."""
    from myai.library import scan

    path = library.locate(KIND, ident) if known['state'] == library.DA else None
    why = 'replaced'
    try:
        if path is not None and hashlib.sha256(path.read_bytes()).hexdigest() == known['sha256']:
            path.unlink()
        elif path is not None or known['state'] == library.GEAENDERT:
            why = 'changed'
    except OSError:
        why = 'unread'
    library.release(KIND, ident)  # the row only: what the person keeps there stays
    if library.file(KIND, ident, owner, wish) != library.DA:
        return
    now = library.entry(KIND, ident)['path'].rsplit('/', 1)[-1]
    text = f'„{wish[-1]}“ kam in einer neueren Fassung von deinem anderen Gerät.'
    if why != 'replaced':
        text += ' ' + library._NEWER[why].format(wish=wish[-1], beside=now)
    scan._publish([scan.notice(NOTICES, text)])


def _discard(ident):
    """A picture deleted in MyAI: its file in the folder goes too, unless the person changed it meanwhile (then it
    stays as it is). Either way the Ablage forgets it."""
    known = library.entry(KIND, ident)
    if known is None:
        return
    path = library.locate(KIND, ident) if known['state'] == library.DA else None
    try:
        if path is not None and hashlib.sha256(path.read_bytes()).hexdigest() == known['sha256']:
            path.unlink()
    except OSError:
        log.warning('Ein gelöschtes Bild bleibt im MyAI-Ordner liegen.', exc_info=True)
    library.release(KIND, ident)


# ---- what the person did in the folder (Ablage Teil B) ----


def look(upload_handler):
    """Opening the gallery: a look at the MyAI-Ordner first (it waits a few seconds; a long one goes on behind), then
    what it followed for the gallery, said once."""
    from myai.library import scan

    if place.current().folder is None:
        return []
    scan.soon(upload_handler)
    return scan.take(NOTICES)


def _stem(name):
    head, dot, tail = name.rpartition('.')
    return head if dot and head else name


def _album_of(db, owner, relative):
    """The album a path below ``Bilder/`` means: its first folder (made as an album if there is none), or None."""
    parts = relative.split('/')
    if len(parts) < 3 or parts[0].casefold() != PICTURES.casefold():
        return None
    for album in db.query(GalleryAlbum).filter_by(owner=owner):
        if names.folder(album.name).casefold() == parts[1].casefold():
            return album
    album = GalleryAlbum(id=str(uuid.uuid4()), name=parts[1], description='', owner=owner)
    db.add(album)
    db.flush()
    return album


def _follow(owner, ident, old, new):
    """A picture renamed or moved in the folder: the gallery shows the new name, and its album is the folder it
    lies in now (below ``Bilder``; elsewhere it keeps its album)."""
    from myai.base.database import SessionLocal
    from myai.library import scan

    notices = []
    old_name, new_name = old.rsplit('/', 1)[-1], new.rsplit('/', 1)[-1]
    with SessionLocal() as db:
        row = db.get(GalleryImage, ident)
        if row is None or not row.is_active or row.owner != owner:
            return []
        db.info[QUIET] = True
        if new_name != old_name:
            row.prompt = _stem(new_name)
            notices.append(scan.notice(NOTICES, f'„{old_name}“ heißt jetzt „{new_name}“.'))
        if new.split('/', 1)[0].casefold() == PICTURES.casefold():
            album = _album_of(db, owner, new)
            album_id = album.id if album is not None else None
            if album_id != row.album_id:
                action = {'do': 'bild-album', 'image': ident, 'album': row.album_id, 'old': old, 'new': new}
                row.album_id = album_id
                text = (
                    f'„{new_name}“ ist jetzt im Album „{album.name}“.'
                    if album is not None
                    else f'„{new_name}“ ist in keinem Album mehr.'
                )
                notices.append(scan.notice(NOTICES, text, scan.remember(action)))
        db.commit()
    return notices


def _undo_album(_handler, owner, action):
    """The picture is in its old album again, its file back in that album's folder."""
    from myai.base.database import SessionLocal
    from myai.library import relink

    with SessionLocal() as db:
        row = db.get(GalleryImage, action['image'])
        if row is None or not row.is_active or row.owner != owner:
            raise relink.Refused('Das lässt sich nicht mehr rückgängig machen.')
        if action['album'] is not None and db.get(GalleryAlbum, action['album']) is None:
            raise relink.Refused('Das Album gibt es nicht mehr.')
        db.info[QUIET] = True
        row.album_id = action['album']
        db.commit()
    known = library.entry(KIND, action['image'])
    if known is not None and known['path'] == action['new']:
        back = (*action['old'].split('/')[:-1], action['new'].rsplit('/', 1)[-1])  # a new name stays
        library.relocate(KIND, action['image'], back, exact=True)
    return []


def _edited(owner, folder, ident, relative, digest):
    """A picture changed in the folder (edited, rotated): the gallery shows it as it is now; it stays MyAI's
    picture at the same place."""
    from myai.base.database import SessionLocal
    from myai.library import scan

    from PIL import Image

    path = library.at(folder, relative)
    try:
        size = path.stat().st_size
    except OSError:
        return scan.again(KIND, ident)
    width = height = None
    try:
        with Image.open(path) as picture:
            width, height = picture.size
    except Exception:  # noqa: BLE001 - a picture PIL cannot measure keeps its old size
        pass
    if not library.claim(KIND, ident, owner, relative, digest):
        return scan.again(KIND, ident)  # changed again meanwhile
    with SessionLocal() as db:
        row = db.get(GalleryImage, ident)
        if row is None or not row.is_active:
            return []
        db.info[QUIET] = True
        row.file_hash, row.file_size = digest, size
        if width and height:
            row.width, row.height = width, height
        db.commit()
    return [scan.notice(NOTICES, f'„{relative.rsplit("/", 1)[-1]}“ wurde geändert.')]


def _arrived(owner, folder, items):
    """Pictures laid into ``Bilder`` (or an album folder) outside MyAI join the gallery where they lie: the file
    is the picture (``store.claim``), a new folder is a new album. What the gallery cannot show, or has already,
    stays as it is in the folder."""
    from fastapi import HTTPException

    from myai.api.gallery.gallery_routes import _myai_gallery_upload_exif
    from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES
    from myai.base.database import SessionLocal
    from myai.library import scan

    added, refused = [], {}
    for relative, seen in items:
        name = relative.rsplit('/', 1)[-1]
        ending = name.rpartition('.')[2].lower() if '.' in name else ''
        path = library.at(folder, relative)
        try:
            if ending not in SHOWN or not library.holds(path) or seen.size > MAX_ATTACHMENT_BYTES:
                raise _Stays(None)
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            try:
                exif = _myai_gallery_upload_exif(data, ending)
            except HTTPException:
                raise _Stays('Die Galerie kann es nicht zeigen.') from None
            with SessionLocal() as db:
                twin = (
                    db.query(GalleryImage.prompt)
                    .filter_by(owner=owner, file_hash=digest)
                    .filter(GalleryImage.is_active.is_(True))
                    .first()
                )
            if twin is not None:
                raise _Stays('Dasselbe Bild ist schon in der Galerie.')
            ident = str(uuid.uuid4())
            if not library.claim(KIND, ident, owner, relative, digest):
                continue  # changed while it was read: the next look reads it again
            try:
                with SessionLocal() as db:
                    db.info[QUIET] = True
                    album = _album_of(db, owner, relative)
                    db.add(
                        GalleryImage(
                            id=ident,
                            filename=f'{uuid.uuid4().hex}.{ending}',
                            prompt=_stem(name),
                            model='imported',
                            owner=owner,
                            file_hash=digest,
                            file_size=len(data),
                            width=exif.get('width'),
                            height=exif.get('height'),
                            taken_at=exif.get('taken_at'),
                            camera_make=exif.get('camera_make'),
                            camera_model=exif.get('camera_model'),
                            gps_lat=exif.get('gps_lat'),
                            gps_lng=exif.get('gps_lng'),
                            album_id=album.id if album is not None else None,
                        )
                    )
                    db.commit()
            except Exception:
                library.release(KIND, ident)
                raise
            added.append({'image': ident, 'relative': relative})
        except _Stays as reason:
            scan.leave(relative, seen.size, seen.mtime_ns)
            if reason.args[0]:
                refused.setdefault(reason.args[0], []).append(name)
        except OSError:
            continue
    notices = []
    for reason, left in refused.items():
        text = f'„{left[0]}“ bleibt nur im Ordner.' if len(left) == 1 else f'{len(left)} Bilder bleiben nur im Ordner.'
        notices.append(scan.notice(NOTICES, f'{text} {reason}'))
    if added:
        name = added[0]['relative'].rsplit('/', 1)[-1]
        text = f'„{name}“ ist jetzt in der Galerie.' if len(added) == 1 else f'{len(added)} neue Bilder in der Galerie.'
        notices.append(scan.notice(NOTICES, text, scan.remember({'do': 'bild-neu', 'items': added})))
    return notices


class _Stays(Exception):
    """A file in ``Bilder`` that stays only in the folder; the reason is said (None: nothing to say)."""


def _undo_new(_handler, owner, action):
    """The new pictures leave the gallery again; their files stay in the folder and MyAI leaves them alone."""
    from myai.base.database import SessionLocal
    from myai.library import scan

    folder = place.current().folder
    for item in action['items']:
        known = library.entry(KIND, item['image'])
        if known is not None and known['path'] == item['relative']:
            library.release(KIND, item['image'])  # first: the file is no longer the picture, so nothing deletes it
        with SessionLocal() as db:
            row = db.get(GalleryImage, item['image'])
            if row is not None and row.owner == owner and row.is_active:
                row.is_active = False
                db.commit()
        if folder is not None:
            try:
                info = library.at(folder, item['relative']).stat()
                scan.leave(item['relative'], info.st_size, info.st_mtime_ns)
            except OSError:
                pass
    return []
