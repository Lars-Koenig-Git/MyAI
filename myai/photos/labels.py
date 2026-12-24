"""The person's own words for a photo (Stichwörter), and how the sentence search reads them.

A label belongs to a photo content (SHA-256), is lower case, at most MAX_LENGTH characters, and a photo has at
most MAX_LABELS of them. They live only in MyAI's database; the photo file is never touched.

In a search a label is a statement of the person, the model's fit only a guess, so they are not added up as
numbers; they are tiers (EXACT, WORD, NONE) that order a result:

* EXACT: the sentence's motif is one of the photo's own words („hund“ for a photo labelled „hund“), also a tag of a
  Galerie picture. The photo is part of the result whatever the model thinks, and comes first. For „ohne hund“ it
  is dropped for certain.
* WORD: a whole word of the photo's labels, tags, description or file name stands in the motif (or the motif in
  it). The photo only moves up a little (LIFT, as wide as the colour lift); it never gets in by this alone.
"""

import re
import unicodedata

from sqlalchemy import delete, func, select

from myai.base.database import GalleryImage, PhotoFile, PhotoLabel, utcnow_naive
from myai.photos import index

MAX_LABELS = 30
MAX_LENGTH = 40
NONE, WORD, EXACT = 0, 1, 2
LIFT = 0.03
_WORDS = re.compile(r'[^\W_]+')
_REFUSED = re.compile(r'[\x00-\x1f\x7f,;]')


class LabelError(ValueError):
    pass


def clean(raw):
    """One label as it is stored: trimmed, single spaces, lower case; LabelError says plainly what is wrong."""
    if not isinstance(raw, str):
        raise LabelError('Ungültiges Stichwort')
    text = ' '.join(unicodedata.normalize('NFC', raw).strip().lstrip('#').split()).lower()
    if not text:
        raise LabelError('Bitte gib ein Stichwort ein.')
    if len(text) > MAX_LENGTH:
        raise LabelError(f'Ein Stichwort darf höchstens {MAX_LENGTH} Zeichen haben.')
    if _REFUSED.search(text):
        raise LabelError('Ein Stichwort darf kein Komma und kein Semikolon enthalten.')
    return text


def known(db, owner, sha256):
    """Whether this content is one of the owner's photos (a folder photo that was read, or a Galerie picture)."""
    file = select(PhotoFile.id).where(PhotoFile.owner == owner, PhotoFile.sha256 == sha256, PhotoFile.state == 'ok')
    if db.execute(file.limit(1)).first():
        return True
    gallery = index.gallery_pictures(owner, GalleryImage.id).where(GalleryImage.file_hash == sha256)
    return db.execute(gallery.limit(1)).first() is not None


def of_photo(db, owner, sha256):
    rows = db.execute(
        select(PhotoLabel.label)
        .where(PhotoLabel.owner == owner, PhotoLabel.sha256 == sha256)
        .order_by(PhotoLabel.created_at, PhotoLabel.label)
    )
    return list(rows.scalars())


def add(db, owner, sha256, raw):
    """Gives the photo the label (once); returns all its labels. LookupError: not this person's photo."""
    text = clean(raw)
    if not known(db, owner, sha256):
        raise LookupError('Foto nicht gefunden')
    have = of_photo(db, owner, sha256)
    if text not in have:
        if len(have) >= MAX_LABELS:
            raise LabelError(f'Ein Foto kann höchstens {MAX_LABELS} Stichwörter haben.')
        db.add(PhotoLabel(owner=owner, sha256=sha256, label=text, created_at=utcnow_naive()))
        have.append(text)
    return have


def remove(db, owner, sha256, raw):
    """Takes the label off (also when it is not there); returns all labels left. LookupError: not their photo."""
    text = clean(raw)
    if not known(db, owner, sha256):
        raise LookupError('Foto nicht gefunden')
    db.execute(
        delete(PhotoLabel).where(PhotoLabel.owner == owner, PhotoLabel.sha256 == sha256, PhotoLabel.label == text)
    )
    return of_photo(db, owner, sha256)


def by_content(db, owner):
    """{sha256: (labels, …)} of everything the owner labelled."""
    result = {}
    rows = db.execute(
        select(PhotoLabel.sha256, PhotoLabel.label)
        .where(PhotoLabel.owner == owner)
        .order_by(PhotoLabel.created_at, PhotoLabel.label)
    )
    for sha256, label in rows:
        result.setdefault(sha256, []).append(label)
    return {sha256: tuple(items) for sha256, items in result.items()}


def count(db, owner):
    return db.execute(select(func.count()).select_from(PhotoLabel).where(PhotoLabel.owner == owner)).scalar() or 0


def _phrase(text):
    return ' '.join(_WORDS.findall(text.lower()))


def _inside(small, big):
    """Whether the words of ``small`` stand in ``big`` whole and in a row („hund“ in „hund am strand“)."""
    return bool(small) and f' {small} ' in f' {big} '


def tier(motif, own, tags=(), texts=()):
    """EXACT, WORD or NONE for one photo: its own labels and tags against the motif, its texts against its words."""
    wanted = _phrase(motif)
    if not wanted:
        return NONE
    words = [_phrase(item) for item in (*own, *tags)]
    if wanted in words:
        return EXACT
    if any(_inside(word, wanted) or _inside(wanted, word) for word in words):
        return WORD
    return WORD if any(_inside(wanted, _phrase(text)) for text in texts) else NONE
