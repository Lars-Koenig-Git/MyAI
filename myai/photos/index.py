"""Read the photo folders in the background: list files, read date and place, compute one vector and the
colours of each photo, and, where the local text recognition is set up (myai.photos.ocr), the text on it. Where
Personen are switched on and the local face model is set up (myai.photos.people), the faces too. Both extras run on
the PC only, and neither one failing holds up the search.

Only new or changed files are read again (size and time), and a vector is computed once per content
(SHA-256) and model. MyAI's own gallery pictures get vectors the same way, so one search finds both; the
newest of them come first. Two threads share the work: a few waiting photos are done at once at normal
priority (ready in seconds also on a busy PC), many at low priority. Both stop at once when MyAI ends and
resume where they stopped: the progress is the tables themselves.

Only a file that is no readable photo is given up. One that just cannot be reached (drive unplugged, file
locked, memory short) keeps its state and is tried again later, less and less often.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import logging
import os
from pathlib import Path
import threading
import time
import uuid

from sqlalchemy import Column, DateTime, String, delete, event, func, inspect, or_, select, tuple_
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, object_session

from myai.base.atomic_io import read_file_bytes
from myai.base.database import (
    Base,
    GalleryImage,
    PhotoColours,
    PhotoFile,
    PhotoFolder,
    PhotoIndexState,
    PhotoText,
    PhotoVector,
    SessionLocal,
    utcnow_naive,
)
from myai.app.guard import folder_reads
from myai.library import folders
from myai.photos import caption, colours, files, model, ocr, people, places

logger = logging.getLogger(__name__)
MAX_FILES_PER_FOLDER = 300_000
SCAN_EVERY = timedelta(minutes=30)
BATCH = 8
# So many waiting photos (of the gallery, or of the folders) are „a few“: done at once at normal priority.
FEW = 64
DECODE_SIZE = 448
IDLE_UNLOAD_SECONDS = 600
# So long no faces are looked for after the model could not start although it looked set up (a damaged file).
FACES_AGAIN_SECONDS = 3600
_faces_resting_until = 0.0
_generation = {}
_generation_lock = threading.Lock()
# Gallery pictures that turned out to be no readable photo, {owner: {(id, content hash)}}: neither waiting nor found.
_broken = {}
# Photos that could not be reached just now, {owner: {id: (tries, when to try again)}}. From the third try on they
# no longer count as „wird vorbereitet“, or MyAI would promise them for as long as they cannot be reached.
TRY_AGAIN_SECONDS = (5, 30, 120, 600, 3600)
_put_off = {}
_put_off_lock = threading.Lock()
# How often the owner's index was deleted: a batch begun before that stores nothing any more.
_deletions = {}
# Owners of whom a gallery picture went (None: everyone, once per start): their vectors are looked through.
_gone = set()
# Unreadable files are given one more chance per start of MyAI (the drive may only have been unplugged).
_second_chance = set()


class PhotoFaceScan(Base):
    """This photo content was looked through for faces, also when there were none. ``since`` is the Personen setting
    it was looked through under: after switching off (which deletes the faces) and on again it is looked through
    anew."""

    __tablename__ = 'photo_face_scans'
    owner = Column(String, primary_key=True)
    sha256 = Column(String(64), primary_key=True)
    since = Column(DateTime, nullable=False)


def init_store(db):
    people.init_store(db)
    PhotoFaceScan.__table__.create(db.connection(), checkfirst=True)


def forget_face_scans(db, owner):
    """Removes the notes which photos of this owner were looked through for faces; returns how many."""
    return db.execute(delete(PhotoFaceScan).where(PhotoFaceScan.owner == owner)).rowcount


def generation(owner):
    """Changes whenever the owner's vectors change; the search keeps its matrix until then."""
    with _generation_lock:
        return _generation.get(owner, 0)


def _bump(owner):
    with _generation_lock:
        _generation[owner] = _generation.get(owner, 0) + 1


def _bump_with(db, owner):
    """_bump once db commits: a search in between must not keep the older vectors under the new number."""
    db.info.setdefault('myai_photo_index', set()).add(owner)


def _try_later(owner, key):
    with _put_off_lock:
        waiting = _put_off.setdefault(owner, {})
        tries = waiting.get(key, (0, 0))[0] + 1
        waiting[key] = (tries, time.monotonic() + TRY_AGAIN_SECONDS[min(tries, len(TRY_AGAIN_SECONDS)) - 1])


def _reached(owner, key):
    with _put_off_lock:
        _put_off.get(owner, {}).pop(key, None)


def _resting(owner):
    """The ids not to be tried just now."""
    now = time.monotonic()
    with _put_off_lock:
        return {key for key, (_, until) in _put_off.get(owner, {}).items() if until > now}


def _next_try(most):
    """In how many seconds a put-off photo is due, at most so many."""
    with _put_off_lock:
        untils = [until for waiting in _put_off.values() for _, until in waiting.values()]
    now = time.monotonic()
    return min([most, *(max(0.5, until - now) for until in untils if until > now)])


def out_of_reach(owner):
    """The ids that were tried several times in vain; tried again now and then, but nothing to wait for."""
    with _put_off_lock:
        return {key for key, (tries, _) in _put_off.get(owner, {}).items() if tries >= 3}


def _forget_failures(owner):
    _broken.pop(owner, None)
    with _put_off_lock:
        _put_off.pop(owner, None)


def is_missing(folder_path):
    """The folder is not there just now, for example on a drive that is not plugged in."""
    return not os.path.isdir(folder_path)


def gallery_pictures(owner, *columns):
    """The owner's gallery pictures the search can read: no videos, no unreadable files."""
    name = func.lower(GalleryImage.filename)
    broken = sorted(_broken.get(owner, ()))
    return select(*columns).where(
        GalleryImage.owner == owner,
        GalleryImage.is_active.is_(True),
        GalleryImage.file_hash.isnot(None),
        *([tuple_(GalleryImage.id, GalleryImage.file_hash).not_in(broken)] if broken else ()),
        or_(*(name.like(f'%{suffix}') for suffix in files.READABLE)),
    )


# ---- folders ----


def add_folder(db, owner, raw, *, elsewhere=False):
    path = folders.pictures(raw, elsewhere=elsewhere)
    for (existing,) in db.execute(select(PhotoFolder.path).where(PhotoFolder.owner == owner)):
        other = Path(existing)
        if path == other or other in path.parents:
            raise folders.FolderRefused('Dieser Ordner ist schon dabei.')
        if path in other.parents:
            raise folders.FolderRefused(
                f'Der Ordner „{other.name}“ darin ist schon dabei. Entferne ihn zuerst, dann geht der ganze Ordner.'
            )
    row = PhotoFolder(id=str(uuid.uuid4()), owner=owner, path=str(path))
    db.add(row)
    state = db.get(PhotoIndexState, owner) or PhotoIndexState(owner=owner, paused=False)
    state.scanned_at = None
    db.merge(state)
    return row


def remove_folder(db, owner, folder_id):
    folder = db.execute(select(PhotoFolder).where(PhotoFolder.id == folder_id, PhotoFolder.owner == owner)).scalar()
    if folder is None:
        return False
    db.execute(delete(PhotoFile).where(PhotoFile.folder_id == folder_id))
    db.delete(folder)
    db.flush()
    prune_vectors(db, owner)
    return True


def prune_vectors(db, owner, only=None):
    """Vectors, colours, texts and faces of photos that are no longer in any folder or in the gallery go too (only: of
    these contents). Faces the person gave a name stay: a file that was only touched is unknown until read again."""
    used = select(PhotoFile.sha256).where(PhotoFile.owner == owner, PhotoFile.sha256.isnot(None))
    gallery = select(GalleryImage.file_hash).where(
        GalleryImage.owner == owner, GalleryImage.is_active.is_(True), GalleryImage.file_hash.isnot(None)
    )
    init_store(db)
    removed = 0
    for table in (PhotoVector, PhotoColours, PhotoText, PhotoFaceScan, people.PhotoFace):
        gone = [table.owner == owner, table.sha256.not_in(used), table.sha256.not_in(gallery)]
        if table is people.PhotoFace:
            gone.append(table.person_id.is_(None))
        if only is not None:
            gone.append(table.sha256.in_(only))
        removed += db.execute(delete(table).where(*gone)).rowcount
    if removed:
        _bump_with(db, owner)


def delete_index(db, owner):
    """„Suchindex löschen“: all vectors, colours, texts, picture descriptions and faces and everything read from the files
    (date, place, GPS); the chosen folders and the names given to people stay. Reading pauses until „Fortsetzen“, which
    reads the folders again."""
    caption.init_store(db)
    init_store(db)
    caption.forget_owner(db, owner)
    people.forget_faces(db, owner)
    db.execute(delete(PhotoVector).where(PhotoVector.owner == owner))
    db.execute(delete(PhotoColours).where(PhotoColours.owner == owner))
    db.execute(delete(PhotoText).where(PhotoText.owner == owner))
    forget_face_scans(db, owner)
    db.execute(delete(PhotoFile).where(PhotoFile.owner == owner))
    state = db.get(PhotoIndexState, owner) or PhotoIndexState(owner=owner)
    state.paused, state.scanned_at = True, None
    db.merge(state)
    _deletions[owner] = _deletions.get(owner, 0) + 1
    _forget_failures(owner)
    _bump_with(db, owner)


def set_paused(db, owner, paused):
    state = db.get(PhotoIndexState, owner) or PhotoIndexState(owner=owner)
    state.paused = bool(paused)
    db.merge(state)
    if not paused:
        with _put_off_lock:  # „Fortsetzen“ tries everything again at once
            _put_off.pop(owner, None)


# ---- status ----


def status(db, owner):
    state = db.get(PhotoIndexState, owner)
    model_id = model.model_id() if model.ready() else None
    rows = []
    for folder in db.execute(
        select(PhotoFolder).where(PhotoFolder.owner == owner).order_by(PhotoFolder.path)
    ).scalars():
        counts = dict(
            db.execute(
                select(PhotoFile.state, func.count()).where(PhotoFile.folder_id == folder.id).group_by(PhotoFile.state)
            ).all()
        )
        rows.append(
            {
                'id': folder.id,
                'path': folder.path,
                'name': Path(folder.path).name or folder.path,
                'photos': counts.get('ok', 0),
                'waiting': counts.get('new', 0),
                'not_yet': counts.get('not_yet', 0),
                'unreadable': counts.get('unreadable', 0),
                'missing': is_missing(folder.path),
            }
        )
    readable = select(PhotoFile.sha256).where(PhotoFile.owner == owner, PhotoFile.state == 'ok')
    gallery = gallery_pictures(owner, GalleryImage.file_hash)
    wanted = db.execute(select(func.count()).select_from(readable.union(gallery).subquery())).scalar() or 0
    done = 0
    if model_id:
        done = (
            db.execute(
                select(func.count()).where(
                    PhotoVector.owner == owner,
                    PhotoVector.model == model_id,
                    PhotoVector.sha256.in_(readable.union(gallery)),
                )
            ).scalar()
            or 0
        )
    here = [row['id'] for row in rows if not row['missing']]
    in_vain = out_of_reach(owner)
    waiting = sum(row['waiting'] for row in rows if not row['missing'])
    if in_vain and waiting:
        new = select(PhotoFile.id).where(PhotoFile.folder_id.in_(here), PhotoFile.state == 'new')
        waiting -= sum(file_id in in_vain for file_id in db.execute(new).scalars())
    # Contents still without their vector, except those that cannot be reached just now.
    vectors = select(PhotoVector.sha256).where(PhotoVector.owner == owner, PhotoVector.model == model_id)
    lacking = [
        select(PhotoFile.id, PhotoFile.sha256).where(
            PhotoFile.folder_id.in_(here), PhotoFile.state == 'ok', PhotoFile.sha256.not_in(vectors)
        ),
        gallery_pictures(owner, GalleryImage.id, GalleryImage.file_hash).where(GalleryImage.file_hash.not_in(vectors)),
    ]
    waiting += len({sha256 for query in lacking for key, sha256 in db.execute(query) if key not in in_vain})
    return {
        'folders': rows,
        'paused': bool(state and state.paused),
        'ready': model_id is not None,
        'photos': wanted,
        'prepared': done,
        'waiting': waiting,
        'not_yet': sum(row['not_yet'] for row in rows),
        'unreadable': sum(row['unreadable'] for row in rows),
        # Changes whenever a photo became searchable (or left): the open search looks again then.
        'version': generation(owner),
        'scanning': state is not None and state.scanned_at is None and bool(rows) and not state.paused,
    }


# ---- scanning ----


def _walk(root, stop):
    """(relative path, size, mtime_ns, kind) of the files below root; no links, no hidden or own folders."""
    own = folders.own_folders()
    count = 0
    for directory, subfolders, names in os.walk(root, followlinks=False):
        if stop.is_set():
            return
        here = Path(directory)
        subfolders[:] = [
            name
            for name in subfolders
            if not folders.hidden(name)
            and not (here / name).is_symlink()
            and not any((here / name).resolve() == folder for folder in own)
        ]
        for name in names:
            kind = files.kind_of(name)
            if kind is None or name.startswith('.'):
                continue
            path = here / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if not path.is_file() or path.is_symlink():
                continue
            yield path.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns, kind
            count += 1
            if count >= MAX_FILES_PER_FOLDER:
                logger.warning('Fotoordner mit mehr als %s Dateien: der Rest wird nicht gelesen.', MAX_FILES_PER_FOLDER)
                return


def scan(owner, stop):
    """Bring photo_files in line with the folders; changed files are read again."""
    with SessionLocal() as db:
        folder_rows = [
            (row.id, row.path) for row in db.execute(select(PhotoFolder).where(PhotoFolder.owner == owner)).scalars()
        ]
    for folder_id, path in folder_rows:
        if is_missing(path) or Path(path).is_symlink():
            continue  # a drive that is not plugged in keeps its photos until it is back
        found = {}
        with folder_reads(path):
            for relpath, size, mtime_ns, kind in _walk(Path(path), stop):
                found[relpath] = (size, mtime_ns, kind)
        if stop.is_set():
            return
        with SessionLocal.begin() as db:
            known = {
                row.relpath: row
                for row in db.execute(select(PhotoFile).where(PhotoFile.folder_id == folder_id)).scalars()
            }
            for relpath, row in known.items():
                if relpath not in found:
                    db.delete(row)
            for relpath, (size, mtime_ns, kind) in found.items():
                row = known.get(relpath)
                state = 'new' if kind == 'readable' else 'not_yet'
                if row is None:
                    db.add(
                        PhotoFile(
                            id=str(uuid.uuid4()),
                            owner=owner,
                            folder_id=folder_id,
                            relpath=relpath,
                            size=size,
                            mtime_ns=mtime_ns,
                            state=state,
                        )
                    )
                elif row.size != size or row.mtime_ns != mtime_ns:
                    row.size, row.mtime_ns, row.state, row.sha256 = size, mtime_ns, state, None
                    _reached(owner, row.id)
                elif row.state == 'unreadable' and row.id not in _second_chance:
                    _second_chance.add(row.id)
                    row.state = state
    with SessionLocal.begin() as db:
        prune_vectors(db, owner)
        state = db.get(PhotoIndexState, owner) or PhotoIndexState(owner=owner, paused=False)
        state.scanned_at = utcnow_naive()
        db.merge(state)


# ---- reading and vectors ----


def _file_path(folder_path, relpath):
    root = Path(folder_path)
    path = root / relpath
    if '..' in Path(relpath).parts or Path(relpath).is_absolute():
        raise files.Unreadable('ungültiger Pfad')
    if root not in path.resolve().parents:
        raise files.Unreadable('außerhalb des Ordners')
    return path


def _faces_since(db, owner):
    """The Personen setting faces are looked for under; None where none are looked for (on the phone, without the
    local model, while Personen are off)."""
    if time.monotonic() < _faces_resting_until or not people.available()['ready'] or not people.is_enabled(db, owner):
        return None
    setting = people.PhotoPeopleSetting
    return db.execute(select(setting.updated_at).where(setting.owner == owner)).scalar()


def _scanned(owner, since):
    return select(PhotoFaceScan.sha256).where(PhotoFaceScan.owner == owner, PhotoFaceScan.since == since)


def _unfinished(owner, model_id, sha256):
    """The condition: this content still lacks its vector (of this model), its colours or, where they are set up, its
    text or its look for faces."""
    vectors = select(PhotoVector.sha256).where(PhotoVector.owner == owner, PhotoVector.model == model_id)
    measured = select(PhotoColours.sha256).where(PhotoColours.owner == owner, PhotoColours.version == colours.VERSION)
    missing = or_(sha256.not_in(vectors), sha256.not_in(measured))
    if ocr.ready():
        read = select(PhotoText.sha256).where(PhotoText.owner == owner, PhotoText.engine == ocr.ENGINE)
        missing = or_(missing, sha256.not_in(read))
    with SessionLocal() as db:
        since = _faces_since(db, owner)
    if since is not None:
        missing = or_(missing, sha256.not_in(_scanned(owner, since)))
    return missing


def _store(db, owner, model_id, vectors, measured, texts=()):
    import numpy as np

    def put(table, **values):
        # Both threads may have the same content (gallery and folder): the second one just writes it again.
        keys = {column.name for column in table.__table__.primary_key}
        statement = insert(table).values(**values)
        db.execute(
            statement.on_conflict_do_update(
                index_elements=sorted(keys), set_={name: value for name, value in values.items() if name not in keys}
            )
        )

    for sha256, vector in vectors:
        blob = np.asarray(vector, dtype=np.float16).tobytes()
        put(PhotoVector, owner=owner, sha256=sha256, model=model_id, vector=blob)
    for sha256, shares in measured:
        put(PhotoColours, owner=owner, sha256=sha256, version=colours.VERSION, shares=shares)
    for sha256, text in texts:
        ocr.save_text(db, owner, sha256, text)


class _Batch:
    """The photos of one step: which still need their vector, colours, text or faces, and the results."""

    def __init__(self, owner, model_id):
        self.owner, self.model_id = owner, model_id
        self.deletions = _deletions.get(owner, 0)
        with SessionLocal() as db:
            self.have = set(
                db.execute(
                    select(PhotoVector.sha256).where(PhotoVector.owner == owner, PhotoVector.model == model_id)
                ).scalars()
            )
            self.measured = set(
                db.execute(
                    select(PhotoColours.sha256).where(
                        PhotoColours.owner == owner, PhotoColours.version == colours.VERSION
                    )
                ).scalars()
            )
        self.pictures, self.shares, self.texts, self.faces = [], [], [], []
        # Only where the text recognition is set up: other installs read nothing more and lose no time.
        self.reading = ocr.ready()
        self.read = set()
        if self.reading:
            with SessionLocal() as db:
                self.read = ocr.read_by(db, owner)
        # Only where Personen are on and the face model is set up.
        with SessionLocal() as db:
            self.faces_since = self.setting = _faces_since(db, owner)
            self.looked = set()
            if self.faces_since is not None:
                self.looked = set(db.execute(_scanned(owner, self.faces_since)).scalars())

    def add(self, sha256, data, name):
        if self.reading and sha256 not in self.read:
            text = self._text(data)
            if text is not None:
                self.texts.append((sha256, text))
                self.read.add(sha256)
        if self.faces_since is not None and sha256 not in self.looked:
            found = self._find_faces(data)
            if found is not None:
                self.faces.append((sha256, found))
                self.looked.add(sha256)
        if sha256 in self.have and sha256 in self.measured:
            return
        picture = files.picture(data, name, DECODE_SIZE)
        if sha256 not in self.measured:
            self.shares.append((sha256, colours.measure(picture)))
            self.measured.add(sha256)
        if sha256 not in self.have:
            self.pictures.append((sha256, picture))
            self.have.add(sha256)

    @staticmethod
    def _text(data):
        """The text on one photo; '' when there is none or the photo cannot be read (it is not tried again), None
        when the text recognition just stopped working (the photo is tried again when it works)."""
        try:
            return ocr.extract_text(data)
        except ocr.OcrMissing:
            return None
        except Exception as error:  # one unreadable picture must not stop the others
            logger.info('Text auf dem Foto nicht lesbar (%s)', type(error).__name__)
            return ''

    def _find_faces(self, data):
        """The faces on one photo; [] when there are none or it cannot be looked through (it is not tried again), None
        when Personen were just switched off or the face model cannot start: then this step looks no further."""
        global _faces_resting_until
        try:
            with SessionLocal() as db:
                return people.detect_faces(db, self.owner, data)
        except people.PeopleOff:
            self.faces_since = None
        except people.FacesMissing:
            self.faces_since = None
            _faces_resting_until = time.monotonic() + FACES_AGAIN_SECONDS
        except Exception as error:  # one unreadable picture must not stop the others
            logger.info('Gesichter auf dem Foto nicht erkennbar (%s)', type(error).__name__)
            return []
        return None

    def _store_faces(self, db):
        """Stores the faces and that their photos were looked through, only while Personen are still on as they were
        when the step began. Returns the contents stored."""
        if not self.faces:
            return set()
        shas = [sha256 for sha256, _ in self.faces]
        # Writing first takes the write lock: from here until the commit nobody can switch Personen off.
        db.execute(delete(PhotoFaceScan).where(PhotoFaceScan.owner == self.owner, PhotoFaceScan.sha256.in_(shas)))
        setting = people.PhotoPeopleSetting
        since = db.execute(
            select(setting.updated_at).where(setting.owner == self.owner, setting.enabled.is_(True))
        ).scalar()
        if since != self.setting:  # None: switched off meanwhile
            return set()
        for sha256, found in self.faces:
            try:
                people.save_faces(db, self.owner, sha256, found)
            except ValueError as error:  # e.g. vectors of another length after another face model
                logger.info('Gesichter nicht speicherbar (%s)', type(error).__name__)
            db.add(PhotoFaceScan(owner=self.owner, sha256=sha256, since=since))
        db.flush()
        return set(shas)

    def finish(self, encoder, pool, also=None):
        """Compute the vectors and store everything; also(db) joins the same transaction.

        Paused or deleted meanwhile: nothing is stored. Photos deleted meanwhile leave nothing behind."""
        vectors = []
        if self.pictures:
            encoded = encoder.images([picture for _, picture in self.pictures], pool)
            vectors = [(sha256, vector) for (sha256, _), vector in zip(self.pictures, encoded)]
        with SessionLocal() as db:
            _store(db, self.owner, self.model_id, vectors, self.shares, self.texts)
            looked = self._store_faces(db)
            if also is not None:
                also(db)
            db.flush()
            # Asked after writing: from here until the commit nobody else can pause or delete.
            paused = db.execute(select(PhotoIndexState.paused).where(PhotoIndexState.owner == self.owner)).scalar()
            if paused or self.deletions != _deletions.get(self.owner, 0):
                db.rollback()
                return
            stored = looked | {sha256 for sha256, _ in (*vectors, *self.shares, *self.texts)}
            if stored:
                prune_vectors(db, self.owner, stored)
                _bump_with(db, self.owner)
            db.commit()


def process_files(owner, rows, encoder, model_id, pool=None):
    """Read a few files: describe, place, vector, colours. rows: (id, folder path, relpath)."""
    results = {}
    batch = _Batch(owner, model_id)
    for file_id, folder_path, relpath in rows:
        try:
            if is_missing(folder_path):
                raise FileNotFoundError
            path = _file_path(folder_path, relpath)
            with files.working:
                with folder_reads(folder_path):
                    data = files.read_bytes(path)
                photo = files.describe(data, path.name)
                batch.add(photo.sha256, data, path.name)
                del data
            results[file_id] = photo
        except files.NotYet:
            results[file_id] = 'not_yet'
        except files.Unreadable as error:
            # No path in the log: only what kind of problem it was.
            logger.info('Foto nicht lesbar (%s)', type(error).__name__)
            results[file_id] = 'unreadable'
        except Exception as error:  # it may work later, and must not stop the others
            logger.info('Foto gerade nicht lesbar (%s)', type(error).__name__)
            _try_later(owner, file_id)
        else:
            _reached(owner, file_id)

    def describe(db):
        for file_id, photo in results.items():
            row = db.get(PhotoFile, file_id)
            if row is None:
                continue
            if isinstance(photo, str):
                row.state = photo
                continue
            place, country = places.nearest(photo.gps_lat, photo.gps_lng)
            row.state, row.sha256, row.kind = 'ok', photo.sha256, photo.kind
            row.taken_at, row.gps_lat, row.gps_lng = photo.taken_at, photo.gps_lat, photo.gps_lng
            row.place, row.country, row.width, row.height = place, country, photo.width, photo.height

    batch.finish(encoder, pool, describe)


def process_gallery(owner, rows, encoder, model_id, pool=None):
    """MyAI's own gallery pictures (generated_images): rows of (id, file_hash, filename)."""
    from myai.api.gallery import gallery_files
    from myai.api.gallery.gallery_routes import _gallery_image_path

    batch = _Batch(owner, model_id)
    for image_id, file_hash, filename in rows:
        try:
            path = gallery_files.located(filename) or _gallery_image_path(filename)
            with files.working:
                # In a protected profile these files are encrypted; this reads them like the Galerie does.
                batch.add(file_hash, read_file_bytes(path, limit=files.MAX_FILE_BYTES), path.name)
        except files.Unreadable as error:
            logger.info('Galeriebild nicht lesbar (%s)', type(error).__name__)
            _broken.setdefault(owner, set()).add((image_id, file_hash))
            _bump(owner)
        except Exception as error:  # it may work later (the file comes after its row), and must not stop the others
            logger.info('Galeriebild gerade nicht lesbar (%s)', type(error).__name__)
            _try_later(owner, image_id)
        else:
            _reached(owner, image_id)
    batch.finish(encoder, pool)


# ---- the background threads ----


def _lower_priority():
    """This thread yields to everything else on the PC."""
    try:
        if hasattr(os, 'setpriority'):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        elif os.name == 'nt':
            import ctypes

            kernel = ctypes.WinDLL('kernel32')
            kernel.GetCurrentThread.restype = ctypes.c_void_p
            kernel.SetThreadPriority.argtypes = (ctypes.c_void_p, ctypes.c_int)
            kernel.SetThreadPriority(kernel.GetCurrentThread(), -2)  # THREAD_PRIORITY_LOWEST
    except (OSError, AttributeError, ValueError):
        pass


class Worker:
    """Two threads: „few“ takes a handful of waiting photos at normal priority, „many“ the rest at low."""

    LANES = ('few', 'many')

    def __init__(self):
        self._stop = threading.Event()
        self._wake = {lane: threading.Event() for lane in self.LANES}
        self._threads = {}
        # What one thread is working on just now, so the other does not do it again.
        self._taken = set()
        self._taken_lock = threading.Lock()

    def start(self):
        # Also on the phone, which reads no photos: renaming an account goes through every table with an owner.
        with SessionLocal.begin() as db:
            init_store(db)
        if os.environ.get('MYAI_RUNTIME') == 'android' or any(thread.is_alive() for thread in self._threads.values()):
            return
        self._stop.clear()
        _gone.add(None)
        for lane in self.LANES:
            thread = threading.Thread(target=self._run, args=(lane,), name=f'myai-photo-index-{lane}', daemon=True)
            self._threads[lane] = thread
            thread.start()

    def wake(self):
        for wake in self._wake.values():
            wake.set()

    def stop(self, timeout=10):
        self._stop.set()
        self.wake()
        for thread in self._threads.values():
            thread.join(timeout)

    def _run(self, lane):
        prepare = _lower_priority if lane == 'many' else None
        if prepare is not None:
            prepare()
        with ThreadPoolExecutor(model.THREADS, f'myai-photo-model-{lane}', initializer=prepare) as pool:
            while not self._stop.is_set():
                self._wake[lane].clear()
                try:
                    worked = self.step(lane, pool)
                except Exception as error:
                    # Only the kind: a database error names the files it was about.
                    logger.warning('Fotos konnten gerade nicht gelesen werden (%s).', type(error).__name__)
                    worked = False
                if not worked:
                    model.unload_idle(IDLE_UNLOAD_SECONDS)
                    self._wake[lane].wait(_next_try(60))

    def step(self, lane=None, pool=None):
        """One piece of work; False when there is nothing to do (for this lane; without one, at all)."""
        self._prune()
        with SessionLocal() as db:
            owners = set(db.execute(select(PhotoFolder.owner).distinct()).scalars())
            owners |= set(
                db.execute(
                    select(GalleryImage.owner)
                    .where(GalleryImage.is_active.is_(True), GalleryImage.owner.isnot(None))
                    .distinct()
                ).scalars()
            )
            paused = set(db.execute(select(PhotoIndexState.owner).where(PhotoIndexState.paused.is_(True))).scalars())
            states = {row.owner: row.scanned_at for row in db.execute(select(PhotoIndexState)).scalars()}
        active = sorted(owners - paused)
        if not active or not model.ready():
            return False
        # The gallery comes first: a picture just added must not wait for a whole photo folder.
        if self._work(self._waiting_gallery, process_gallery, active, lane, pool):
            return True
        now = utcnow_naive()
        for owner in active:
            if self._stop.is_set():
                return False
            scanned = states.get(owner)
            # A folder just chosen is looked through at once, the regular look runs at low priority.
            if (scanned is None and lane != 'many') or (
                scanned is not None and lane != 'few' and now - scanned > SCAN_EVERY
            ):
                scan(owner, self._stop)
                return True
        return self._work(self._waiting_files, process_files, active, lane, pool)

    @staticmethod
    def _prune():
        """Gallery pictures were deleted: their vectors and colours go at once, also while paused."""
        while True:
            try:
                owner = _gone.pop()
            except KeyError:
                return
            try:
                with SessionLocal.begin() as db:
                    init_store(db)
                    everyone = select(PhotoVector.owner).union(
                        select(PhotoColours.owner),
                        select(PhotoText.owner),
                        select(PhotoFaceScan.owner),
                        select(people.PhotoFace.owner),
                    )
                    for name in [owner] if owner is not None else db.execute(everyone).scalars().all():
                        prune_vectors(db, name)
            except Exception:
                _gone.add(owner)
                raise

    def _work(self, source, process, owners, lane, pool):
        model_id = model.model_id()
        for owner in owners:
            if self._stop.is_set():
                return False
            rows = self._take(source, owner, model_id, lane)
            if rows:
                try:
                    process(owner, rows, model.encoder(), model_id, pool)
                finally:
                    with self._taken_lock:
                        self._taken.difference_update((owner, row[0]) for row in rows)
                return True
        return False

    def _take(self, source, owner, model_id, lane):
        """The next photos of this source for this lane (or [] and the other lane is woken for them)."""
        query, resting = source(owner, model_id), _resting(owner)
        rows, number = [], 0
        with self._taken_lock:
            taken = {key for other, key in self._taken if other == owner}
            with SessionLocal() as db:
                for row in db.execute(query.execution_options(yield_per=FEW + BATCH)):
                    if row[0] in resting:
                        continue
                    number += 1
                    if row[0] not in taken and len(rows) < BATCH:
                        rows.append(row)
                    if number > FEW and len(rows) == BATCH:
                        break
            if not rows:
                return []
            wanted = 'few' if number <= FEW else 'many'
            if lane not in (None, wanted):
                self._wake[wanted].set()
                return []
            self._taken.update((owner, row[0]) for row in rows)
            return rows

    @staticmethod
    def _waiting_gallery(owner, model_id):
        """Newest first: the picture just added is the one looked for."""
        return (
            gallery_pictures(owner, GalleryImage.id, GalleryImage.file_hash, GalleryImage.filename)
            .where(_unfinished(owner, model_id, GalleryImage.file_hash))
            .order_by(GalleryImage.created_at.desc())
        )

    @staticmethod
    def _waiting_files(owner, model_id):
        """New or changed files, and read ones without vector or colours (index deleted, new model), in the folders
        that are there just now."""
        with SessionLocal() as db:
            rows = db.execute(select(PhotoFolder.id, PhotoFolder.path).where(PhotoFolder.owner == owner)).all()
        here = [folder_id for folder_id, path in rows if not is_missing(path)]
        return (
            select(PhotoFile.id, PhotoFolder.path, PhotoFile.relpath)
            .join(PhotoFolder, PhotoFolder.id == PhotoFile.folder_id)
            .where(
                PhotoFile.owner == owner,
                PhotoFile.folder_id.in_(here),
                (PhotoFile.state == 'new')
                | ((PhotoFile.state == 'ok') & _unfinished(owner, model_id, PhotoFile.sha256)),
            )
        )


worker = Worker()


# Every new or changed gallery picture (upload, chat, generated, device sync, out of the trash) starts the
# reading as soon as it is stored, wherever in MyAI that happens; a deleted one takes its vectors along.


@event.listens_for(GalleryImage, 'after_insert')
@event.listens_for(GalleryImage, 'after_update')
def _picture_changed(_mapper, _connection, image):
    _note_picture(image, gone=not image.is_active or bool(inspect(image).attrs.file_hash.history.deleted))


@event.listens_for(GalleryImage, 'after_delete')
def _picture_deleted(_mapper, _connection, image):
    _note_picture(image, gone=True)


def _note_picture(image, *, gone):
    session = object_session(image)
    if session is not None:
        owners = session.info.setdefault('myai_pictures_changed', {})
        owners[image.owner] = owners.get(image.owner, False) or gone


@event.listens_for(Session, 'after_commit')
def _stored(session):
    if session.in_nested_transaction():
        return
    for owner in session.info.pop('myai_photo_index', ()):
        _bump(owner)
    owners = session.info.pop('myai_pictures_changed', None)
    if owners:
        _gone.update(owner for owner, gone in owners.items() if gone and owner)
        worker.wake()


@event.listens_for(Session, 'after_rollback')
def _dropped(session):
    if not session.in_nested_transaction():
        session.info.pop('myai_photo_index', None)
        session.info.pop('myai_pictures_changed', None)
