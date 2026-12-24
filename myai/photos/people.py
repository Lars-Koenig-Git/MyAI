"""Ereignisse und Personen in den Fotos: what happened when (for everyone) and who is in a photo (only when asked).

Ereignisse (``group_events``) need nothing but what the photo index already read: date, place, country. Photos
taken close together in time form one event („Berlin · 12.–14.08.2026“). Nothing is stored; the events are computed
again from the index whenever they are needed.

Personen are biometric data and therefore off until the person switches them on (``set_enabled``). While off, no
face is detected, stored, grouped or shown (``PeopleOff``). Faces, their boxes and their feature vectors stay on
this PC: they are in no backup, no device sync and never leave the device (``mobile_index_contract`` carries only
person ids). Names are the ones the person typed; nothing looks a face or a name up anywhere. Switching off with
``wipe=True`` and ``forget_owner`` delete every face and every person of the owner at once.

Faces are found by a local model that is set up by hand, like the picture description (``myai.photos.caption``),
and described by ``docs/photo-faces-runtime.json``:

    {
      "format": "myai-photo-faces-runtime-v1",
      "model": "opencv-zoo/yunet-sface",          # YuNet (MIT) finds faces, SFace (Apache-2.0) describes them
      "license": "mit+apache-2.0",
      "files": [{"path": "yunet.onnx", "bytes": 123, "sha256": "<64 hex digits>"}, ...]
    }

A runtime calls ``set_runtime`` with ``factory(paths, threads) -> detector``; the detector has one method,
``faces(PIL picture) -> [{'box': [x, y, w, h] in pixels, 'embedding': [floats]}]``. Nothing is downloaded or
installed here; until files, manifest and runtime are there, ``available()`` says what is missing.
"""

from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import logging
import math
import os
from pathlib import Path
import re
import struct
import threading
import uuid

from sqlalchemy import Boolean, Column, DateTime, Index, LargeBinary, String, Text, delete, select, update

from myai.app.configuration import ROOT, photo_model_directory
from myai.base.database import Base, utcnow_naive
from myai.photos import places

logger = logging.getLogger(__name__)

# ---- Ereignisse ----

GAP_HOURS = 18
MAX_DAYS = 14
_SHA = re.compile(r'[a-f0-9]{64}')


def _field(item, name):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _when(value):
    """A naive datetime from a datetime or an ISO text; None for anything else. Times with a zone become UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _text(value, limit=80):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def _photos(photos):
    """{sha256: {'sha256', 'taken_at', 'place', 'country'}} of the usable photos; the same content found in two
    folders counts once (its earliest date)."""
    found = {}
    for item in photos:
        sha = _field(item, 'sha256')
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            continue
        entry = {
            'sha256': sha,
            'taken_at': _when(_field(item, 'taken_at')),
            'place': _text(_field(item, 'place')),
            'country': _text(_field(item, 'country'), 2),
        }
        known = found.get(sha)
        if known is None or (
            entry['taken_at'] and (known['taken_at'] is None or entry['taken_at'] < known['taken_at'])
        ):
            found[sha] = entry
    return found


def _span(start, end):
    """„12.08.2026“, „12.–14.08.2026“, „28.08.–02.09.2026“ or „28.12.2026–03.01.2027“."""
    if start.date() == end.date():
        return start.strftime('%d.%m.%Y')
    if (start.year, start.month) == (end.year, end.month):
        return f'{start:%d}.–{end:%d.%m.%Y}'
    if start.year == end.year:
        return f'{start:%d.%m.}–{end:%d.%m.%Y}'
    return f'{start:%d.%m.%Y}–{end:%d.%m.%Y}'


def _event(members):
    start, end = members[0]['taken_at'], members[-1]['taken_at']
    named = Counter(item['place'] for item in members if item['place'])
    place = min(named, key=lambda name: (-named[name], name)) if named else None
    if place is None:
        countries = Counter(item['country'] for item in members if item['country'])
        if countries:
            place = places.country_name(min(countries, key=lambda code: (-countries[code], code))) or None
    identity = f'{start.isoformat()}|{members[0]["sha256"]}'
    return {
        'event_id': 'ev-' + hashlib.sha256(identity.encode()).hexdigest()[:16],
        'label': f'{place} · {_span(start, end)}' if place else _span(start, end),
        'place': place,
        'count': len(members),
        'start': start.isoformat(),
        'end': end.isoformat(),
        'cover': members[len(members) // 2]['sha256'],
        'photos': [item['sha256'] for item in members],
    }


def group_events(photos, *, gap_hours=GAP_HOURS, max_days=MAX_DAYS):
    """The events in the photos, oldest first.

    ``photos``: dicts or rows with ``sha256``, ``taken_at`` (datetime or ISO text) and optional ``place`` and
    ``country`` (as ``PhotoFile`` has them). A new event starts when more than ``gap_hours`` lie between two photos
    or when the event would span more than ``max_days`` calendar days. Photos without a date belong to no event.
    Each event: ``event_id`` (the same for the same first photo), ``label``, ``place``, ``count``, ``start``,
    ``end`` (ISO), ``cover`` (the photo in the middle) and ``photos`` (sha256 in time order)."""
    if not isinstance(gap_hours, (int, float)) or isinstance(gap_hours, bool) or not 0 < gap_hours < math.inf:
        raise ValueError('Ungültiger Abstand')
    if not isinstance(max_days, int) or isinstance(max_days, bool) or max_days < 1:
        raise ValueError('Ungültige Dauer')
    dated = sorted(
        (item for item in _photos(photos).values() if item['taken_at']),
        key=lambda item: (item['taken_at'], item['sha256']),
    )
    gap, events, members = timedelta(hours=gap_hours), [], []
    for item in dated:
        if members and (
            item['taken_at'] - members[-1]['taken_at'] > gap
            or (item['taken_at'].date() - members[0]['taken_at'].date()).days >= max_days
        ):
            events.append(_event(members))
            members = []
        members.append(item)
    if members:
        events.append(_event(members))
    return events


# ---- Personen: storage ----


class PeopleOff(PermissionError):
    """Personen are switched off for this owner: no face is detected, stored, grouped or shown."""


class NotFound(LookupError):
    """No such person or face of this owner."""


class FacesMissing(RuntimeError):
    """Face detection is not set up (manifest, model files or runtime missing), or it could not start."""


class PhotoPeopleSetting(Base):
    """Whether Personen are switched on for this owner; without a row they are off."""

    __tablename__ = 'photo_people_settings'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


class PhotoPerson(Base):
    """A person the owner named; the name is the owner's own word and is never looked up anywhere."""

    __tablename__ = 'photo_people'
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    name = Column(String(80), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


class PhotoFace(Base):
    """One face in one photo content: box ``[x, y, w, h]`` as parts of the picture (0..1) and the feature vector
    (unit length, float32). Only on this PC: in no backup and no sync."""

    __tablename__ = 'photo_faces'
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False)
    sha256 = Column(String(64), nullable=False)
    person_id = Column(String(32), nullable=True)
    box = Column(Text, nullable=False)
    embedding = Column(LargeBinary, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)
    __table_args__ = (
        Index('photo_faces_by_photo', 'owner', 'sha256'),
        Index('photo_faces_by_person', 'owner', 'person_id'),
    )


def init_store(db):
    for model in (PhotoPeopleSetting, PhotoPerson, PhotoFace):
        model.__table__.create(db.connection(), checkfirst=True)


def is_enabled(db, owner):
    row = db.execute(select(PhotoPeopleSetting.enabled).where(PhotoPeopleSetting.owner == owner)).first()
    return bool(row and row[0])


def require_enabled(db, owner):
    if not is_enabled(db, owner):
        raise PeopleOff('Personen sind ausgeschaltet')


def _wipe(db, owner):
    faces = db.execute(delete(PhotoFace).where(PhotoFace.owner == owner)).rowcount
    people = db.execute(delete(PhotoPerson).where(PhotoPerson.owner == owner)).rowcount
    return {'faces': faces, 'people': people}


def forget_faces(db, owner):
    """Removes every face of this owner (the feature vectors), not the names the owner gave; returns how many."""
    return db.execute(delete(PhotoFace).where(PhotoFace.owner == owner)).rowcount


def set_enabled(db, owner, enabled, *, wipe=None):
    """Switches Personen on or off. Off deletes every face and person of the owner at once, unless ``wipe=False`` is
    passed: then they stay hidden until switched on again. Returns {'enabled', 'removed': {'faces', 'people'}}."""
    if not isinstance(enabled, bool):
        raise ValueError('Ungültige Einstellung')
    if enabled and wipe:
        raise ValueError('Löschen geht nur beim Ausschalten')
    if wipe is None:
        wipe = not enabled
    row = db.get(PhotoPeopleSetting, owner)
    if row is None:
        db.add(PhotoPeopleSetting(owner=owner, enabled=enabled, updated_at=utcnow_naive()))
    else:
        row.enabled, row.updated_at = enabled, utcnow_naive()
    removed = _wipe(db, owner) if wipe else {'faces': 0, 'people': 0}
    db.flush()
    return {'enabled': enabled, 'removed': removed}


def forget_owner(db, owner):
    """Removes every face, person and the setting of this owner (account deleted); returns how many of each."""
    removed = _wipe(db, owner)
    db.execute(delete(PhotoPeopleSetting).where(PhotoPeopleSetting.owner == owner))
    return removed


# ---- vectors and boxes ----

MAX_DIMENSIONS = 4096
MAX_FACES = 50


def _vector(values):
    """The vector at unit length as a tuple of floats; ValueError for anything that is no finite, non-zero vector."""
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError('Ungültige Gesichtsmerkmale')
    try:
        numbers = [float(value) for value in values]
    except (TypeError, ValueError):
        raise ValueError('Ungültige Gesichtsmerkmale') from None
    if not 2 <= len(numbers) <= MAX_DIMENSIONS or not all(math.isfinite(value) for value in numbers):
        raise ValueError('Ungültige Gesichtsmerkmale')
    norm = math.sqrt(sum(value * value for value in numbers))
    if not norm or not math.isfinite(norm):
        raise ValueError('Ungültige Gesichtsmerkmale')
    return tuple(value / norm for value in numbers)


def _pack(vector):
    return struct.pack(f'<{len(vector)}f', *vector)


def _unpack(blob):
    if not isinstance(blob, (bytes, bytearray, memoryview)) or not blob or len(blob) % 4:
        raise ValueError('Ungültige Gesichtsmerkmale')
    blob = bytes(blob)
    return _vector(struct.unpack(f'<{len(blob) // 4}f', blob))


def _box(values):
    """[x, y, w, h] as parts of the picture, each in 0..1, inside the picture, w and h above 0."""
    if isinstance(values, (str, bytes)) or not hasattr(values, '__len__') or len(values) != 4:
        raise ValueError('Ungültiger Gesichtsrahmen')
    try:
        x, y, w, h = (float(value) for value in values)
    except (TypeError, ValueError):
        raise ValueError('Ungültiger Gesichtsrahmen') from None
    if not all(math.isfinite(value) for value in (x, y, w, h)):
        raise ValueError('Ungültiger Gesichtsrahmen')
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1 + 1e-9 or y + h > 1 + 1e-9:
        raise ValueError('Ungültiger Gesichtsrahmen')
    return [round(x, 6), round(y, 6), round(min(w, 1 - x), 6), round(min(h, 1 - y), 6)]


def _overlap(a, b):
    """Intersection over union of two boxes."""
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    both = width * height
    return both / (a[2] * a[3] + b[2] * b[3] - both)


# ---- face detection (local model, set up by hand) ----

MANIFEST = ROOT / 'docs/photo-faces-runtime.json'
FORMAT = 'myai-photo-faces-runtime-v1'
MODELS = {'opencv-zoo/yunet-sface': 'mit+apache-2.0'}
ENGINE = 'faces'
THREADS = 2
MAX_SIDE = 1024
_PACKAGES = ('onnxruntime', 'numpy', 'PIL')
_lock = threading.Lock()
_detector = None
_factory = None
_failed = False


def set_runtime(factory):
    """The function that turns the checked model files into a detector: ``factory(paths, threads)``."""
    global _factory, _detector, _failed
    with _lock:
        _factory, _detector, _failed = factory, None, False


def model_directory():
    return photo_model_directory() / 'faces'


def manifest(path=None):
    try:
        data = json.loads(Path(path or MANIFEST).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise FacesMissing('Beschreibung des Gesichtsmodells fehlt') from None
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise FacesMissing('Ungültiges Modellmanifest')
    model, licence = data.get('model'), data.get('license')
    if not isinstance(model, str) or not isinstance(licence, str) or MODELS.get(model) != licence:
        raise FacesMissing('Ungültiges Modell oder ungültige Lizenz')
    return data


def _files(data, *, hashes=False):
    from myai.photos.caption import CaptionMissing, verify_files

    try:
        return verify_files(data, model_directory(), hashes=hashes)
    except CaptionMissing as error:
        raise FacesMissing(str(error)) from None


def available():
    """{'ready', 'engine', 'reason'}: whether faces can be found here; nothing is loaded or downloaded."""
    status = {'ready': False, 'engine': ENGINE, 'reason': ''}
    if os.environ.get('MYAI_RUNTIME') == 'android':
        status['reason'] = 'Personen laufen nur auf dem PC'
        return status
    if any(importlib.util.find_spec(name) is None for name in _PACKAGES):
        status['reason'] = 'Pakete der Gesichtserkennung sind nicht eingerichtet'
        return status
    try:
        _files(manifest())
    except (FacesMissing, OSError) as error:
        status['reason'] = str(error) or 'Modelldateien der Gesichtserkennung fehlen'
        return status
    if _factory is None:
        status['reason'] = 'Laufzeit der Gesichtserkennung ist nicht eingerichtet'
    elif _failed:
        status['reason'] = 'Gesichtserkennung konnte nicht gestartet werden'
    else:
        status['ready'] = True
    return status


def _engine():
    global _detector, _failed
    with _lock:
        if _detector is None:
            status = available()
            if not status['ready']:
                raise FacesMissing(status['reason'])
            try:
                _detector = _factory(_files(manifest(), hashes=True), THREADS)
            except FacesMissing:
                raise
            except Exception as error:
                _failed = True
                logger.warning('Gesichtserkennung konnte nicht gestartet werden (%s).', type(error).__name__)
                raise FacesMissing('Gesichtserkennung konnte nicht gestartet werden') from None
        return _detector


def detect_faces(db, owner, source, *, detector=None):
    """The faces in a picture (bytes or path): [{'box': [x, y, w, h] in 0..1, 'embedding': unit vector}].

    Only while Personen are on for the owner (``PeopleOff`` otherwise). Files are decoded as everywhere in the photo
    search (``files.picture``). ``detector`` stands in for the model (tests). Faces with a box outside the picture or
    an unusable vector are left out; at most MAX_FACES."""
    from myai.photos import files

    require_enabled(db, owner)
    detector = detector or _engine()
    if isinstance(source, (bytes, bytearray)):
        data, name = bytes(source), 'photo'
    else:
        path = Path(source)
        data, name = files.read_bytes(path), path.name
    picture = files.picture(data, name, MAX_SIDE)
    width, height = picture.size
    with _lock:
        found = detector.faces(picture) or []
    faces = []
    for item in found[: MAX_FACES * 2]:
        try:
            x, y, w, h = (float(value) for value in item['box'])
            x, y = max(x, 0.0), max(y, 0.0)
            box = _box([x / width, y / height, min(w, width - x) / width, min(h, height - y) / height])
            vector = _vector(item['embedding'])
        except (KeyError, TypeError, ValueError):
            continue
        faces.append({'box': box, 'embedding': list(vector)})
        if len(faces) == MAX_FACES:
            break
    return faces


def _dimension(db, owner):
    blob = db.execute(
        select(PhotoFace.embedding).where(PhotoFace.owner == owner, PhotoFace.embedding.is_not(None)).limit(1)
    ).scalar()
    return len(blob) // 4 if blob else None


def save_faces(db, owner, sha256, faces):
    """Stores the faces found in this photo content; returns their ids.

    Faces of the photo that were not given to a person are replaced. A face that is already a person's stays, and a
    new face in the same place (overlap above one half) is not added again."""
    require_enabled(db, owner)
    if not isinstance(sha256, str) or not _SHA.fullmatch(sha256):
        raise ValueError('Ungültiges Foto')
    checked = []
    for item in list(faces)[:MAX_FACES]:
        embedding = item.get('embedding')
        checked.append((_box(item.get('box')), None if embedding is None else _vector(embedding)))
    dimension = _dimension(db, owner)
    for _, vector in checked:
        if vector is not None:
            if dimension is None:
                dimension = len(vector)
            elif len(vector) != dimension:
                raise ValueError('Gesichtsmerkmale passen nicht zusammen')
    db.execute(
        delete(PhotoFace).where(PhotoFace.owner == owner, PhotoFace.sha256 == sha256, PhotoFace.person_id.is_(None))
    )
    kept = [
        json.loads(box)
        for (box,) in db.execute(select(PhotoFace.box).where(PhotoFace.owner == owner, PhotoFace.sha256 == sha256))
    ]
    ids = []
    for box, vector in checked:
        if any(_overlap(box, other) > 0.5 for other in kept):
            continue
        face = PhotoFace(
            id=uuid.uuid4().hex,
            owner=owner,
            sha256=sha256,
            box=json.dumps(box),
            embedding=None if vector is None else _pack(vector),
            created_at=utcnow_naive(),
        )
        db.add(face)
        kept.append(box)
        ids.append(face.id)
    db.flush()
    return ids


def faces_in_photo(db, owner, sha256):
    """[{'id', 'box', 'person_id'}] of this photo; never the feature vectors."""
    require_enabled(db, owner)
    rows = db.execute(
        select(PhotoFace.id, PhotoFace.box, PhotoFace.person_id)
        .where(PhotoFace.owner == owner, PhotoFace.sha256 == sha256)
        .order_by(PhotoFace.created_at, PhotoFace.id)
    )
    return [{'id': id_, 'box': json.loads(box), 'person_id': person} for id_, box, person in rows]


# ---- grouping ----

# From this cosine similarity on two SFace descriptions count as the same person. It is the value OpenCV documents for
# this model (tutorial „DNN-based Face Detection And Recognition“: cosine at least 0.363, the same as an L2 distance of
# at most 1.128 between unit vectors), found on the LFW pairs. Much higher values split one person into many groups.
SFACE_THRESHOLD = 0.363


def _mean(vectors):
    return _vector([sum(column) for column in zip(*vectors)])


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cluster_unassigned(db, owner, *, threshold=SFACE_THRESHOLD, min_size=2):
    """Suggested groups of faces that no person has yet; nothing is assigned or stored.

    Faces are taken in the order they were found; each joins the group whose mean is closest when the cosine
    similarity is at least ``threshold``, else it starts a new group. A group whose mean is that close to a named
    person carries ``suggested_person`` (only a suggestion: the person decides). Returns
    [{'faces', 'photos', 'suggested_person', 'similarity'}] with at least ``min_size`` faces, largest first.
    ValueError when stored vectors are broken or of different lengths."""
    require_enabled(db, owner)
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not 0 < threshold <= 1:
        raise ValueError('Ungültige Schwelle')
    rows = db.execute(
        select(PhotoFace.id, PhotoFace.sha256, PhotoFace.person_id, PhotoFace.embedding)
        .where(PhotoFace.owner == owner, PhotoFace.embedding.is_not(None))
        .order_by(PhotoFace.created_at, PhotoFace.id)
    ).all()
    vectors = [(id_, sha, person, _unpack(blob)) for id_, sha, person, blob in rows]
    if len({len(vector) for *_, vector in vectors}) > 1:
        raise ValueError('Gesichtsmerkmale passen nicht zusammen')
    named = {}
    for _, _, person, vector in vectors:
        if person:
            named.setdefault(person, []).append(vector)
    centres = {person: _mean(items) for person, items in named.items()}
    groups = []
    for id_, sha, person, vector in vectors:
        if person:
            continue
        best, score = None, threshold
        for group in groups:
            similarity = _dot(vector, group['centre'])
            if similarity >= score:
                best, score = group, similarity
        if best is None:
            groups.append({'faces': [id_], 'photos': [sha], 'vectors': [vector], 'centre': vector})
        else:
            best['faces'].append(id_)
            best['photos'].append(sha)
            best['vectors'].append(vector)
            best['centre'] = _mean(best['vectors'])
    result = []
    for group in groups:
        if len(group['faces']) < min_size:
            continue
        suggested, similarity = None, threshold
        for person, centre in sorted(centres.items()):
            value = _dot(group['centre'], centre)
            if value >= similarity:
                suggested, similarity = person, value
        result.append(
            {
                'faces': group['faces'],
                'photos': list(dict.fromkeys(group['photos'])),
                'suggested_person': suggested,
                'similarity': round(similarity, 4) if suggested else None,
            }
        )
    result.sort(key=lambda group: -len(group['faces']))
    return result


# ---- people ----

MAX_NAME = 80


def _name(value):
    name = ' '.join(value.split()) if isinstance(value, str) else ''
    if not name or len(name) > MAX_NAME or any(ord(char) < 32 for char in name):
        raise ValueError('Bitte einen Namen eingeben')
    return name


def _person(db, owner, person_id):
    person = db.get(PhotoPerson, person_id) if isinstance(person_id, str) else None
    if person is None or person.owner != owner:
        raise NotFound('Person nicht gefunden')
    return person


def _face(db, owner, face_id):
    face = db.get(PhotoFace, face_id) if isinstance(face_id, str) else None
    if face is None or face.owner != owner:
        raise NotFound('Gesicht nicht gefunden')
    return face


def _public(person):
    return {'id': person.id, 'name': person.name}


def create_person(db, owner, name, *, faces=()):
    """A new person with the owner's own name, optionally with faces given to them at once."""
    require_enabled(db, owner)
    name = _name(name)
    chosen = [_face(db, owner, face_id) for face_id in faces]
    now = utcnow_naive()
    person = PhotoPerson(id=uuid.uuid4().hex, owner=owner, name=name, created_at=now, updated_at=now)
    db.add(person)
    for face in chosen:
        face.person_id = person.id
    db.flush()
    return _public(person)


def rename_person(db, owner, person_id, name):
    require_enabled(db, owner)
    person = _person(db, owner, person_id)
    person.name, person.updated_at = _name(name), utcnow_naive()
    db.flush()
    return _public(person)


def delete_person(db, owner, person_id):
    """Removes the person; their faces stay and have no person again. Returns how many faces were freed."""
    require_enabled(db, owner)
    person = _person(db, owner, person_id)
    freed = db.execute(
        update(PhotoFace).where(PhotoFace.owner == owner, PhotoFace.person_id == person.id).values(person_id=None)
    ).rowcount
    db.delete(person)
    db.flush()
    return freed


def merge_people(db, owner, target_id, source_ids):
    """Gives every face of the source people to the target and removes the sources; returns the target."""
    require_enabled(db, owner)
    target = _person(db, owner, target_id)
    sources = [_person(db, owner, person_id) for person_id in dict.fromkeys(source_ids)]
    if not sources or any(source.id == target.id for source in sources):
        raise ValueError('Bitte andere Personen zum Zusammenführen wählen')
    ids = [source.id for source in sources]
    db.execute(
        update(PhotoFace).where(PhotoFace.owner == owner, PhotoFace.person_id.in_(ids)).values(person_id=target.id)
    )
    for source in sources:
        db.delete(source)
    target.updated_at = utcnow_naive()
    db.flush()
    return _public(target)


def assign_face(db, owner, face_id, person_id):
    require_enabled(db, owner)
    face = _face(db, owner, face_id)
    face.person_id = _person(db, owner, person_id).id
    db.flush()


def unassign_face(db, owner, face_id):
    require_enabled(db, owner)
    _face(db, owner, face_id).person_id = None
    db.flush()


def photos_of_person(db, owner, person_id):
    """sha256 of the photos the person is in, each once, in the order their faces were found."""
    require_enabled(db, owner)
    person = _person(db, owner, person_id)
    rows = db.execute(
        select(PhotoFace.sha256)
        .where(PhotoFace.owner == owner, PhotoFace.person_id == person.id)
        .order_by(PhotoFace.created_at, PhotoFace.id)
    )
    return list(dict.fromkeys(sha for (sha,) in rows))


def list_people(db, owner):
    """[{'id', 'name', 'faces', 'photos', 'cover'}] by name; ``cover`` is the photo of their first face."""
    require_enabled(db, owner)
    people = db.execute(select(PhotoPerson).where(PhotoPerson.owner == owner)).scalars().all()
    rows = db.execute(
        select(PhotoFace.person_id, PhotoFace.sha256)
        .where(PhotoFace.owner == owner, PhotoFace.person_id.is_not(None))
        .order_by(PhotoFace.created_at, PhotoFace.id)
    )
    faces, photos = Counter(), {}
    for person, sha in rows:
        faces[person] += 1
        photos.setdefault(person, {})[sha] = True
    result = []
    for person in sorted(people, key=lambda item: (item.name.casefold(), item.id)):
        shas = list(photos.get(person.id, {}))
        result.append(
            {
                **_public(person),
                'faces': faces[person.id],
                'photos': len(shas),
                'cover': shas[0] if shas else None,
            }
        )
    return result


def people_by_photo(db, owner, sha_list):
    """{sha256: [person ids]} of the listed photos; {} while Personen are off (for the summary sent to the phone)."""
    if not is_enabled(db, owner):
        return {}
    result = {}
    sha_list = list(dict.fromkeys(sha_list))
    for start in range(0, len(sha_list), 500):
        rows = db.execute(
            select(PhotoFace.sha256, PhotoFace.person_id)
            .where(
                PhotoFace.owner == owner,
                PhotoFace.sha256.in_(sha_list[start : start + 500]),
                PhotoFace.person_id.is_not(None),
            )
            .order_by(PhotoFace.person_id)
        )
        for sha, person in rows:
            found = result.setdefault(sha, [])
            if person not in found:
                found.append(person)
    return result


# ---- summary for the phone ----

MOBILE_FORMAT = 'myai-photo-mobile-index-v1'
MAX_LABELS = 30


def mobile_index_contract(photos, *, labels=None, people=None, events=None):
    """The small summary of the photo index the phone may get: per photo only ``sha256``, ``taken_at``, ``place``,
    ``country``, ``labels``, ``person_ids`` and ``event_id``, plus the events (label, time, cover).

    Built field by field from an allow list, so faces, boxes, feature vectors, GPS and paths never get in, whatever
    the input rows carry. ``labels``: {sha256: [words]}; ``people``: {sha256: [person ids]} (``people_by_photo``,
    empty while Personen are off); ``events``: as from ``group_events`` (computed when not given)."""
    found = _photos(photos)
    events = group_events(found.values()) if events is None else events
    event_of = {sha: event['event_id'] for event in events for sha in event['photos']}
    labels, people = labels or {}, people or {}
    entries = []
    for sha, item in sorted(found.items(), key=lambda pair: (pair[1]['taken_at'] or datetime.max, pair[0])):
        words = [word.strip()[:40] for word in labels.get(sha) or [] if isinstance(word, str) and word.strip()]
        persons = [person for person in people.get(sha) or [] if isinstance(person, str) and person]
        entries.append(
            {
                'sha256': sha,
                'taken_at': item['taken_at'].isoformat() if item['taken_at'] else None,
                'place': item['place'],
                'country': item['country'],
                'labels': list(dict.fromkeys(words))[:MAX_LABELS],
                'person_ids': list(dict.fromkeys(persons)),
                'event_id': event_of.get(sha),
            }
        )
    return {
        'format': MOBILE_FORMAT,
        'photos': entries,
        'events': [
            {name: event[name] for name in ('event_id', 'label', 'place', 'count', 'start', 'end', 'cover')}
            for event in events
        ],
    }
