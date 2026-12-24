"""Text recognition for screenshots and documents in the photo search (RapidOCR over ONNX, CPU, local only).

What it reads is stored per photo content (``PhotoText``, not the person's labels) and found by the sentence
search: an error code or an invoice number on a screenshot leads to the screenshot.

Setup (once, by hand; MyAI never installs or downloads anything here, at run time or at all):

    python tools/prepare_photo_ocr.py --install   # RapidOCR 1.2.3, headless OpenCV, Latin text reader

The wheel carries the PP-OCR text finder and angle classifier; the script puts the Latin text reader (PP-OCRv5, about
8 MB) beside them in ``rapidocr_onnxruntime/models``, because the wheel's own Chinese and English reader misses
most umlauts, „ß“ and „€“. All are Apache-2.0 and open no connection. Without the package, or without one of the
three model files, ``available()`` says so and nothing else changes: no error, no slowdown. Like the SigLIP 2 vectors
the text is derived from the photo: in no backup, gone with „Suchindex löschen“, read again when the photo is read
again.

The engine reads one photo at a time (a lock), at the priority of the indexing thread that asks.
"""

import importlib.util
import logging
import os
from pathlib import Path
import re
import threading
import unicodedata

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert

from myai.base.database import PhotoText, utcnow_naive

logger = logging.getLogger(__name__)
# Stored with each text; another name has every photo read again.
ENGINE = 'rapidocr-onnx-latin'
MAX_CHARS = 4000
# As in photos/model.py: few threads, indexing runs in the background and must not slow the PC down.
THREADS = 2
# Longer sides are scaled down first: a 4K screenshot would take far longer for the same readable text.
MAX_SIDE = 2000
MIN_SCORE = 0.5
EXCERPT = 160
MIN_MOTIF = 3
# The file carries its own list of characters, so the package needs no separate one.
_READER = 'latin_PP-OCRv5_rec_mobile.onnx'
_MODELS = ('ch_PP-OCRv3_det_infer.onnx', 'ch_ppocr_mobile_v2.0_cls_infer.onnx', _READER)
_PACKAGES = ('rapidocr_onnxruntime', 'cv2', 'onnxruntime', 'numpy', 'PIL')
_lock = threading.Lock()
_engine = None
_failed = False


class OcrMissing(RuntimeError):
    """The text recognition is not set up (package or model files missing), or it could not be started."""


def _model_directory():
    spec = importlib.util.find_spec('rapidocr_onnxruntime')
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent / 'models'


def available():
    """{'ready', 'engine', 'reason'}: whether text can be read here; no weights are loaded, nothing is downloaded."""
    status = {'ready': False, 'engine': ENGINE, 'reason': ''}
    if os.environ.get('MYAI_RUNTIME') == 'android':
        status['reason'] = 'Texterkennung läuft noch nicht auf dem Handy'
    # No directory although there is a spec: the package was removed and only the text reader's folder is left.
    elif any(importlib.util.find_spec(name) is None for name in _PACKAGES) or _model_directory() is None:
        status['reason'] = 'Paket rapidocr_onnxruntime ist nicht eingerichtet'
    elif not all((_model_directory() / name).is_file() for name in _MODELS):
        status['reason'] = 'Modelldateien der Texterkennung fehlen'
    elif _failed:
        status['reason'] = 'Texterkennung konnte nicht gestartet werden'
    else:
        status['ready'] = True
    return status


def ready():
    return available()['ready']


class _Rapid:
    """The real engine: lines(image) are the lines of text of a PIL picture, top to bottom."""

    def __init__(self):
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR, utils

        self._np = np
        original = utils.SessionOptions

        def limited():
            options = original()
            options.intra_op_num_threads = THREADS
            options.inter_op_num_threads = 1
            options.add_session_config_entry('session.intra_op.allow_spinning', '0')
            return options

        # The package builds its ONNX sessions itself and has no thread option: they are made with few threads here.
        utils.SessionOptions = limited
        try:
            self._ocr = RapidOCR(rec_model_path=str(_model_directory() / _READER))
        finally:
            utils.SessionOptions = original

    def lines(self, image):
        # The package expects the channel order of OpenCV (BGR).
        array = self._np.ascontiguousarray(self._np.asarray(image.convert('RGB'))[:, :, ::-1])
        found, _ = self._ocr(array)
        return [text for _, text, score in found or [] if float(score) >= MIN_SCORE]


def engine():
    """The shared engine, made on first use; OcrMissing when it cannot be (and then it is not tried again)."""
    global _engine, _failed
    with _lock:
        if _engine is None:
            status = available()
            if not status['ready']:
                raise OcrMissing(status['reason'])
            try:
                _engine = _Rapid()
            except Exception as error:
                _failed = True
                logger.warning('Texterkennung konnte nicht gestartet werden (%s).', type(error).__name__)
                raise OcrMissing('Texterkennung konnte nicht gestartet werden') from None
        return _engine


def clean(text, max_chars=MAX_CHARS):
    """Text as it is stored: composed, no control characters, single spaces, at most ``max_chars`` characters."""
    text = unicodedata.normalize('NFC', str(text or ''))
    text = ''.join(
        ' ' if char.isspace() else char
        for char in text
        if char.isspace() or unicodedata.category(char) not in ('Cc', 'Cf')
    )
    return ' '.join(text.split())[: max(int(max_chars), 0)].rstrip()


def extract_text(source, *, max_chars=MAX_CHARS, reader=None):
    """The text on a picture (bytes, path or PIL picture), cleaned and at most ``max_chars`` long.

    ``reader`` stands in for the engine (tests): an object with ``lines(PIL picture) -> [str]``.
    OcrMissing: not set up. A file that is no readable picture raises what PIL raises.
    """
    from PIL import Image

    reader = reader or engine()
    if isinstance(source, Image.Image):
        picture = source
        picture.load()
        if max(picture.size) > MAX_SIDE:
            picture = picture.convert('RGB')
            picture.thumbnail((MAX_SIDE, MAX_SIDE))
    else:
        from pathlib import Path

        from myai.photos import files

        if isinstance(source, (bytes, bytearray)):
            data, name = bytes(source), 'photo'
        else:
            path = Path(source)
            data, name = path.read_bytes(), path.name
        picture = files.picture(data, name, MAX_SIDE)
    with _lock:
        lines = reader.lines(picture)
    return clean(' '.join(str(line) for line in lines), max_chars)


# ---- storage: one text per photo content and person ----


def save_text(db, owner, sha256, text, engine=ENGINE):
    """Stores (or replaces) the text of this content for this owner; '' says „nothing found“.

    An upsert: the two indexing threads may both have the same content."""
    values = {
        'owner': owner,
        'sha256': sha256,
        'text': clean(text),
        'engine': str(engine)[:40],
        'updated_at': utcnow_naive(),
    }
    statement = insert(PhotoText).values(**values)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=['owner', 'sha256'],
            set_={name: value for name, value in values.items() if name not in ('owner', 'sha256')},
        )
    )


def text_of(db, owner, sha256):
    """The recognised text of this owner's photo, '' when there is none (or it was not read yet)."""
    row = db.execute(select(PhotoText.text).where(PhotoText.owner == owner, PhotoText.sha256 == sha256)).first()
    return row[0] if row else ''


def texts_for(db, owner, sha_list):
    """{sha256: text} of the owner's photos in the list that have a text."""
    result = {}
    sha_list = list(dict.fromkeys(sha_list))
    for start in range(0, len(sha_list), 500):
        rows = db.execute(
            select(PhotoText.sha256, PhotoText.text).where(
                PhotoText.owner == owner, PhotoText.sha256.in_(sha_list[start : start + 500]), PhotoText.text != ''
            )
        )
        result.update(rows.all())
    return result


def delete_text(db, owner, sha256):
    db.execute(delete(PhotoText).where(PhotoText.owner == owner, PhotoText.sha256 == sha256))


def read_by(db, owner, engine=ENGINE):
    """The contents this engine already looked at (also those with no text)."""
    return set(
        db.execute(select(PhotoText.sha256).where(PhotoText.owner == owner, PhotoText.engine == engine)).scalars()
    )


def all_texts(db, owner):
    """{sha256: text} of everything the owner's photos say."""
    return dict(
        db.execute(select(PhotoText.sha256, PhotoText.text).where(PhotoText.owner == owner, PhotoText.text != '')).all()
    )


# ---- finding words in a text ----


def pattern(motif):
    """A regex for the motif's words, whole and in a row; any punctuation between them counts
    („re-2026-042“ finds „RE 2026 042“, „err_connection_refused“ finds „ERR CONNECTION REFUSED“). None: too short."""
    words = re.findall(r'[^\W_]+', unicodedata.normalize('NFC', motif or ''))
    if sum(map(len, words)) < MIN_MOTIF:
        return None
    body = r'[\W_]+'.join(re.escape(word) for word in words)
    return re.compile(rf'(?<![^\W_]){body}(?![^\W_])', re.IGNORECASE)


def excerpt(text, found, width=EXCERPT):
    """A short piece of the text around the match (a regex match), for showing why a photo was found."""
    end = min(max(found.start() - width // 4, 0) + width, len(text))
    start = max(end - width, 0)
    return ('…' if start else '') + text[start:end].strip() + ('…' if end < len(text) else '')
