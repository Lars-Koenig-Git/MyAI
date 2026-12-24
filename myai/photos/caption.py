"""Short descriptions of photos by a local picture-to-text model (optional, CPU, local only).

What the model writes („Ein Hund liegt auf einer Wiese“) is stored per photo content (``PhotoCaption``). It is neither
the person's own labels (``PhotoLabel``) nor text read from the picture (``PhotoText``, ``myai.photos.ocr``): the
three are never mixed, so a wrong guess of the model can always be told from what the person said.

Nothing here downloads, installs or starts anything. The model is set up by hand (once) and described by a
manifest, ``docs/photo-caption-runtime.json``, which says exactly which files it is made of:

    {
      "format": "myai-photo-caption-runtime-v1",
      "model": "microsoft/Florence-2-base",      # or "vikhyatk/moondream2"
      "license": "mit",                          # Florence-2-base: MIT; Moondream2: Apache-2.0
      "files": [{"path": "decoder.onnx", "bytes": 123, "sha256": "<64 hex digits>"}, ...]
    }

The files lie flat in ``model_directory()``: no sub folders, no links, size and SHA-256 as in the manifest. A file
that does not match is never loaded. How the files are run is the job of a runtime that calls ``set_runtime`` with a
function ``factory(paths, threads) -> reader`` (``paths``: {file name: Path}); the reader has one method,
``caption(PIL picture) -> str``. Until the files, the manifest and the runtime are there, ``available()`` says what
is missing and nothing else changes: no error, no slowdown. Like the SigLIP 2 vectors and the OCR text, a description
is derived from the photo: in no backup, gone with „Suchindex löschen“, written again when the photo is read again.

The reader describes one photo at a time (a lock), in the indexing thread that asks, with at most THREADS threads.
"""

import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import threading
import time

from sqlalchemy import Column, DateTime, String, Text, delete, select
from sqlalchemy.dialects.sqlite import insert

from myai.app.configuration import ROOT, photo_model_directory
from myai.base.database import Base, utcnow_naive
from myai.photos.ocr import clean

logger = logging.getLogger(__name__)
MANIFEST = ROOT / 'docs/photo-caption-runtime.json'
FORMAT = 'myai-photo-caption-runtime-v1'
# The models that may be set up and the licence each one has to carry in the manifest.
MODELS = {'microsoft/Florence-2-base': 'mit', 'vikhyatk/moondream2': 'apache-2.0'}
ENGINE = 'caption'
MAX_CHARS = 400
# As in photos/model.py and photos/ocr.py: few threads, indexing runs in the background.
THREADS = 2
# A description needs no more pixels than the model takes in; larger sides are scaled down first.
MAX_SIDE = 768
_PACKAGES = ('onnxruntime', 'numpy', 'tokenizers', 'PIL')
_lock = threading.Lock()
_engine = None
_factory = None
_failed = False


class CaptionMissing(RuntimeError):
    """The picture description is not set up (manifest, model files or runtime missing), or it could not start."""


def set_runtime(factory):
    """The function that turns the checked model files into a reader: ``factory(paths, threads)``."""
    global _factory, _engine
    with _lock:
        _factory, _engine = factory, None


def model_directory():
    return photo_model_directory() / 'caption'


def manifest(path=None):
    """The manifest of the model: format, model and licence are checked; the files are checked by ``verify_files``."""
    try:
        data = json.loads(Path(path or MANIFEST).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise CaptionMissing('Beschreibung des Bildmodells fehlt') from None
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise CaptionMissing('Ungültiges Modellmanifest')
    model, licence = data.get('model'), data.get('license')
    if not isinstance(model, str) or not isinstance(licence, str) or MODELS.get(model) != licence:
        raise CaptionMissing('Ungültiges Modell oder ungültige Lizenz')
    return data


def verify_files(data, directory, *, hashes=False):
    """{file name: Path} of the manifest's files when every one is the exact file (CaptionMissing otherwise).

    Without ``hashes`` only existence, kind and size are looked at (cheap, for ``available``); with them every file
    is read once and compared with its SHA-256 (before the model is loaded)."""
    items = data.get('files')
    if not isinstance(items, list) or not items:
        raise CaptionMissing('Modelldateien fehlen')
    directory = Path(directory)
    base = directory.resolve()
    found = {}
    for item in items:
        if not isinstance(item, dict):
            raise CaptionMissing('Ungültiges Modellmanifest')
        name, expected, size = item.get('path'), item.get('sha256'), item.get('bytes')
        if not isinstance(name, str) or not name or Path(name).name != name or name in ('.', '..') or name in found:
            raise CaptionMissing('Ungültiger Modellpfad')
        if not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected):
            raise CaptionMissing('Ungültiger Modellhash')
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise CaptionMissing('Ungültige Modellgröße')
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.resolve().parent != base:
            raise CaptionMissing('Modelldatei fehlt')
        if path.stat().st_size != size:
            raise CaptionMissing('Ungültige Modellgröße')
        if hashes:
            with path.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                    raise CaptionMissing('Ungültiger Modellhash')
        found[name] = path
    return found


def available():
    """{'ready', 'engine', 'reason'}: whether pictures can be described here; no weights are loaded, nothing is
    downloaded."""
    status = {'ready': False, 'engine': ENGINE, 'reason': ''}
    if os.environ.get('MYAI_RUNTIME') == 'android':
        status['reason'] = 'Bildbeschreibung läuft noch nicht auf dem Handy'
        return status
    if any(importlib.util.find_spec(name) is None for name in _PACKAGES):
        status['reason'] = 'Pakete der Bildbeschreibung sind nicht eingerichtet'
        return status
    try:
        verify_files(manifest(), model_directory())
    except (CaptionMissing, OSError) as error:
        status['reason'] = str(error) or 'Modelldateien der Bildbeschreibung fehlen'
        return status
    if _factory is None:
        status['reason'] = 'Laufzeit der Bildbeschreibung ist nicht eingerichtet'
    elif _failed:
        status['reason'] = 'Bildbeschreibung konnte nicht gestartet werden'
    else:
        status['ready'] = True
    return status


def ready():
    return available()['ready']


def engine():
    """The shared reader, made on first use after every model file was checked with its SHA-256; CaptionMissing when
    it cannot be made (and then it is not tried again)."""
    global _engine, _failed
    with _lock:
        if _engine is None:
            status = available()
            if not status['ready']:
                raise CaptionMissing(status['reason'])
            try:
                _engine = _factory(verify_files(manifest(), model_directory(), hashes=True), THREADS)
            except CaptionMissing:
                raise
            except Exception as error:
                _failed = True
                logger.warning('Bildbeschreibung konnte nicht gestartet werden (%s).', type(error).__name__)
                raise CaptionMissing('Bildbeschreibung konnte nicht gestartet werden') from None
        return _engine


def describe(source, *, max_chars=MAX_CHARS, reader=None):
    """The description of a picture (bytes, path or PIL picture), cleaned and at most ``max_chars`` long.

    Files are decoded as everywhere in the photo search (``files.picture``: JPEG at reduced size, turned upright,
    pixel limits). ``reader`` stands in for the model (tests): an object with ``caption(PIL picture) -> str``.
    CaptionMissing: not set up. A file that is no readable picture raises ``files.Unreadable``."""
    from PIL import Image

    from myai.photos import files

    reader = reader or engine()
    if isinstance(source, Image.Image):
        picture = source
        picture.load()
        if max(picture.size) > MAX_SIDE:
            picture = picture.convert('RGB')
            picture.thumbnail((MAX_SIDE, MAX_SIDE))
    else:
        if isinstance(source, (bytes, bytearray)):
            data, name = bytes(source), 'photo'
        else:
            path = Path(source)
            data, name = files.read_bytes(path), path.name
        picture = files.picture(data, name, MAX_SIDE)
    with _lock:
        text = reader.caption(picture)
    return clean(text, max_chars)


def _found(text, word):
    """Whether the word (or words in a row) stands whole in the text, ignoring case and punctuation."""
    words = re.findall(r'[^\W_]+', clean(word).casefold())
    if not words:
        return False
    body = r'[\W_]+'.join(re.escape(part) for part in words)
    return re.search(rf'(?<![^\W_]){body}(?![^\W_])', text.casefold()) is not None


def compare_quality(samples, reader, *, clock=time.perf_counter):
    """How well a reader describes a test set; nothing is stored, nothing leaves the PC.

    ``samples``: dicts with ``source`` (as for ``describe``), ``expect`` (words a good description names) and
    ``avoid`` (details that are not in the picture: naming one is a false detail). Returns the recall of the expected
    words, the number of false details, the mean CPU time per picture in ms, the longest description in characters,
    the number of pictures that failed (they count as misses, not in the time) and the single results."""
    results, expected, hit, false, longest, failed, spent = [], 0, 0, 0, 0, 0, 0.0
    for sample in samples:
        started = clock()
        try:
            text = describe(sample['source'], reader=reader)
        except Exception as error:
            failed += 1
            expected += len(sample.get('expect') or [])  # a picture that fails misses every expected word
            results.append({'text': '', 'hit': [], 'false': [], 'error': type(error).__name__})
            continue
        spent += (clock() - started) * 1000
        words = list(sample.get('expect') or [])
        wrong = [word for word in sample.get('avoid') or [] if _found(text, word)]
        right = [word for word in words if _found(text, word)]
        expected, hit, false, longest = (
            expected + len(words),
            hit + len(right),
            false + len(wrong),
            max(longest, len(text)),
        )
        results.append({'text': text, 'hit': right, 'false': wrong, 'error': ''})
    done = len(results) - failed
    return {
        'pictures': len(results),
        'failed': failed,
        'recall': hit / expected if expected else 0.0,
        'false_details': false,
        'ms_per_picture': spent / done if done else 0.0,
        'peak_chars': longest,
        'results': results,
    }


# ---- storage: one description per photo content and person ----


class PhotoCaption(Base):
    """The description of one photo content by the local picture model (``describe``), at most 400 characters.

    Not the person's words (PhotoLabel) and not text read from the picture (PhotoText). Part of the search index of
    this device: in no backup and no device sync, gone with „Suchindex löschen“, written again from the photo. An
    empty ``text`` means „looked, nothing to say“, so the photo is not described again and again."""

    __tablename__ = 'photo_captions'
    owner = Column(String, primary_key=True)
    sha256 = Column(String(64), primary_key=True)
    text = Column(Text, nullable=False, default='')
    engine = Column(String(40), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


def init_store(db):
    PhotoCaption.__table__.create(db.connection(), checkfirst=True)


def save_caption(db, owner, sha256, text, engine=ENGINE):
    """Stores (or replaces) the description of this content for this owner; '' says „nothing to say“.

    An upsert: the two indexing threads may both have the same content."""
    values = {
        'owner': owner,
        'sha256': sha256,
        'text': clean(text, MAX_CHARS),
        'engine': str(engine)[:40],
        'updated_at': utcnow_naive(),
    }
    db.execute(
        insert(PhotoCaption)
        .values(**values)
        .on_conflict_do_update(
            index_elements=['owner', 'sha256'],
            set_={name: value for name, value in values.items() if name not in ('owner', 'sha256')},
        )
    )


def caption_of(db, owner, sha256):
    """The description of this owner's photo, '' when there is none (or it was not described yet)."""
    row = db.execute(
        select(PhotoCaption.text).where(PhotoCaption.owner == owner, PhotoCaption.sha256 == sha256)
    ).first()
    return row[0] if row else ''


def captions_for(db, owner, sha_list):
    """{sha256: text} of the owner's photos in the list that have a description."""
    result = {}
    sha_list = list(dict.fromkeys(sha_list))
    for start in range(0, len(sha_list), 500):
        rows = db.execute(
            select(PhotoCaption.sha256, PhotoCaption.text).where(
                PhotoCaption.owner == owner,
                PhotoCaption.sha256.in_(sha_list[start : start + 500]),
                PhotoCaption.text != '',
            )
        )
        result.update(rows.all())
    return result


def delete_caption(db, owner, sha256):
    db.execute(delete(PhotoCaption).where(PhotoCaption.owner == owner, PhotoCaption.sha256 == sha256))


def forget_owner(db, owner):
    """Removes every description of this owner (account deleted); returns how many."""
    return db.execute(delete(PhotoCaption).where(PhotoCaption.owner == owner)).rowcount
