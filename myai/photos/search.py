"""The one photo search: hard filters first, then what the sentence asks for (myai.photos.wording).

Galerie and (later) the chat tool both call search(). Candidates are the readable photos of the folders
and MyAI's own gallery pictures; one content appears once. How well a photo fits a motif is the dot product
of their normalised SigLIP 2 vectors, less how close the photo is to just any word (BACKGROUND_WEIGHT): over
all candidates at once (no vector index: 25 000 photos take a few milliseconds).

Cut-offs from tools/photo_eval/search.py (9.12.2026, 139 free photos): a result shows a photo whose fit is at
least MIN and within GAP of the best one; an album is stricter, because a wrong photo in an album is worse
than a missing one. „ohne …“ drops every photo that fits the unwanted motif by at least WITHOUT_MIN, rather
one too many: a person on a photo „ohne Menschen“ is worse than a missing landscape.

„ohne …“ is a guess of the model, never a proof, so a photo has one of three states for each unwanted motif:
seen (fit at least WITHOUT_MIN: dropped), unclear (just below it, within UNCLEAR_BAND: kept, but counted and
said so) and nothing seen (kept). Photos the model has not read yet are not in the result at all (``waiting``).
Hard exclusions (the person's own album exclusions, „ohne …“, screenshots) are applied to all candidates before
the best photo, the cut-off from it and the result limit are taken, so a filtered result is as full as the
photos allow: it holds ``limit`` photos whenever that many fit, and ``total`` counts all of them.

The person's own words for a photo (myai.photos.labels) are tiers, not scores: a photo labelled exactly with the
motif is in the result whatever the model thinks and comes first; „ohne …“ drops it for certain; a label, tag,
description or file name that shares a whole word with the motif only moves a photo up by LABEL_LIFT.

The text read from a photo (myai.photos.ocr: error codes on a screenshot, the number on an invoice) is a third kind
of evidence, kept apart from the labels: a photo whose text holds the motif's words whole and in a row is in the
result whatever the model thinks and comes after the exactly labelled ones (OCR_FIRST); „ohne …“ drops a photo whose
text says the unwanted motif, as with a label. The result item then carries ``ocr_text``, a short excerpt around the
match, to be shown as plain text only.

similar() lists the photos whose vector lies closest to one photo's: the same dot product, photo against photo.
"""

from dataclasses import dataclass
from datetime import date, datetime, time as day_time, timedelta
import json
import threading

from sqlalchemy import select

from myai.base.database import (
    GalleryImage,
    PhotoAlbum,
    PhotoAlbumExcluded,
    PhotoColours,
    PhotoFile,
    PhotoFolder,
    PhotoVector,
)
from myai.photos import colours, index, labels, model, ocr, places, wording

SHOW_MIN, SHOW_GAP = 0.036, 0.04
ALBUM_MIN, ALBUM_GAP = 0.04, 0.036
WITHOUT_MIN = 0.036
UNCLEAR_BAND = 0.012  # a third of WITHOUT_MIN: a rough band, not measured on its own
# How close a photo is to any word at all says nothing about this one: screenshots are close to everything, and
# came first in every search before their closeness to everyday words was taken off.
BACKGROUND_WEIGHT = 0.8
# A photo is a screenshot when it is that much closer to „Bildschirmfoto“ than to „ein Foto“; it comes a little
# later in a search that does not ask for one.
SCREENSHOT_MIN, SCREENSHOT_BEHIND = 0.022, 0.015
# The share of a photo that must have a colour before the photo counts as „rot“; nature is full of green and
# blue, and every photo has something black or grey. With a motif („rotes auto“) the colour only orders.
COLOUR_MIN = {
    **dict.fromkeys(colours.VIVID, 0.06),
    **{'grün': 0.12, 'blau': 0.12, 'braun': 0.2, 'schwarz': 0.3, 'grau': 0.4, 'weiß': 0.3},
}
COLOUR_LIFT = 0.03
LABEL_LIFT = labels.LIFT
LABEL_FIRST = 10  # more than any fit can be: photos labelled exactly with the motif lead
OCR_FIRST = 5  # photos whose recognised text holds the motif come next, still below the person's own labels
# Photo against photo, measured on the 96 test photos of tools/photo_eval (14 motifs, 21.12.2026): from SIMILAR_MIN on
# 63 % of the pairs of one motif show up and 3 % of the pairs of two motifs, as with the albums rather one too few;
# from SIMILAR_NEAR on it is nearly the same picture („Fast gleich“).
SIMILAR_MIN, SIMILAR_NEAR = 0.7, 0.9
MAX_SIMILAR = 24
COLOURLESS_MAX = 0.045  # strength of the strongest colour on a black-and-white photo
COLOURFUL_MIN = 0.3  # vivid colours together, at least three of them
MAX_RESULTS = 500
MAX_QUERY = 300
KINDS = ('photo', 'screenshot')
_cache_lock = threading.Lock()
_cache = {}
_texts = {}


class FilterError(ValueError):
    pass


@dataclass
class Candidate:
    key: str
    sha256: str
    taken: datetime | None
    place: str | None
    country: str | None
    kind: str
    source: str
    url: str
    thumb: str
    # Where the photo lies in its folder („Urlaub/berge_schnee-01.jpg“); empty for gallery pictures.
    name: str = ''
    folder: str = ''
    # What the person wrote: labels of their own (myai.photos.labels), the tags and the description of a Galerie picture.
    labels: tuple = ()
    tags: tuple = ()
    description: str = ''


def clean_filters(raw):
    """Only known filters with checked values: from, to (YYYY-MM-DD), place, country, kind."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise FilterError('Ungültige Filter')
    result = {}
    for name in ('from', 'to'):
        value = raw.get(name)
        if value:
            try:
                result[name] = date.fromisoformat(str(value)).isoformat()
            except ValueError:
                raise FilterError('Ungültiges Datum') from None
    place = raw.get('place')
    if place:
        if not isinstance(place, str) or len(place) > 200:
            raise FilterError('Ungültiger Ort')
        result['place'] = place
    country = raw.get('country')
    if country:
        if not isinstance(country, str) or len(country) != 2 or not country.isalpha():
            raise FilterError('Ungültiges Land')
        result['country'] = country.upper()
    kind = raw.get('kind')
    if kind:
        if kind not in KINDS:
            raise FilterError('Ungültige Art')
        result['kind'] = kind
    return result


def _gps(value):
    try:
        return float(value) if value not in (None, '') else None
    except ValueError:
        return None


def candidates(db, owner, filters):
    start = datetime.combine(date.fromisoformat(filters['from']), day_time.min) if 'from' in filters else None
    end = (
        datetime.combine(date.fromisoformat(filters['to']), day_time.min) + timedelta(days=1)
        if 'to' in filters
        else None
    )
    seen, result = set(), []
    own = labels.by_content(db, owner)

    def keep(item):
        if item.sha256 in seen:
            return
        if start and (item.taken is None or item.taken < start):
            return
        if end and (item.taken is None or item.taken >= end):
            return
        if filters.get('place') and item.place != filters['place']:
            return
        if filters.get('country') and item.country != filters['country']:
            return
        if filters.get('kind') and item.kind != filters['kind']:
            return
        seen.add(item.sha256)
        result.append(item)

    # Plain columns, not ORM objects: 25 000 photos load in a fraction of the time.
    rows = db.execute(
        select(
            PhotoFile.id,
            PhotoFile.sha256,
            PhotoFile.taken_at,
            PhotoFile.place,
            PhotoFile.country,
            PhotoFile.kind,
            PhotoFile.relpath,
            PhotoFolder.path,
        )
        .join(PhotoFolder, PhotoFolder.id == PhotoFile.folder_id)
        .where(PhotoFile.owner == owner, PhotoFile.state == 'ok', PhotoFile.sha256.isnot(None))
    ).all()
    sources = {}
    for row in rows:
        folder_path = row.path
        if folder_path not in sources:
            sources[folder_path] = folder_path.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1] or folder_path
        keep(
            Candidate(
                key=f'f:{row.id}',
                sha256=row.sha256,
                taken=row.taken_at,
                place=row.place,
                country=row.country,
                kind=row.kind,
                source=sources[folder_path],
                url=f'/api/photos/file/{row.id}?size=large',
                thumb=f'/api/photos/file/{row.id}?size=small',
                name=row.relpath.replace('\\', '/'),
                folder=folder_path,
                labels=own.get(row.sha256, ()),
            )
        )
    for image in db.execute(index.gallery_pictures(owner, GalleryImage)).scalars():
        place, country = places.nearest(_gps(image.gps_lat), _gps(image.gps_lng))
        keep(
            Candidate(
                key=f'g:{image.id}',
                sha256=image.file_hash,
                taken=image.taken_at or image.created_at,
                place=place,
                country=country,
                kind='photo',
                source='Galerie',
                url=f'/api/generated-image/{image.filename}',
                thumb=f'/api/generated-image/{image.filename}',
                labels=own.get(image.file_hash, ()),
                tags=tuple(tag.strip() for tag in (image.tags or '').split(',') if tag.strip()),
                description=(image.caption or '').strip(),
            )
        )
    return result


def _index(db, owner, model_id):
    """({sha256: row}, the vectors, the colours) of this owner's photos, kept until they change.

    The colours of a photo are its shares (colours.measure, 0 to 1), -1 while they are not measured yet.
    """
    import numpy as np

    key = (owner, model_id)
    current = index.generation(owner)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] == current:
            return cached[1:]
    rows = db.execute(
        select(PhotoVector.sha256, PhotoVector.vector, PhotoColours.shares)
        .outerjoin(
            PhotoColours,
            (PhotoColours.owner == PhotoVector.owner)
            & (PhotoColours.sha256 == PhotoVector.sha256)
            & (PhotoColours.version == colours.VERSION),
        )
        .where(PhotoVector.owner == owner, PhotoVector.model == model_id)
    ).all()
    positions = {sha256: position for position, (sha256, _, _) in enumerate(rows)}
    matrix = np.zeros((len(rows), model.DIMENSION), dtype=np.float32)
    shares = np.full((len(rows), colours.LENGTH), -1, dtype=np.float32)
    for position, (_, blob, measured) in enumerate(rows):
        matrix[position] = np.frombuffer(blob, dtype=np.float16)
        if measured is not None:
            shares[position] = np.frombuffer(measured, dtype=np.uint8) / 255
    with _cache_lock:
        _cache[key] = (current, positions, matrix, shares)
    return positions, matrix, shares


def _recognised_texts(db, owner):
    """{sha256: text} of the owner's photos with recognised text, kept until the index changes."""
    key = (owner, '#text')
    current = index.generation(owner)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] == current:
            return cached[1]
    found = ocr.all_texts(db, owner)
    with _cache_lock:
        _cache[key] = (current, found)
    return found


def _says(photos, motif, texts):
    """({positions that say the motif}, {position: excerpt}): the motif's words in a photo's recognised text."""
    import numpy as np

    wanted = ocr.pattern(motif)
    hits = np.zeros(len(photos), dtype=bool)
    shown = {}
    if wanted is None or not texts:
        return hits, shown
    for position, item in enumerate(photos):
        text = texts.get(item.sha256)
        found = wanted.search(text) if text else None
        if found:
            hits[position] = True
            shown[position] = ocr.excerpt(text, found)
    return hits, shown


def _text_vector(text):
    """Sentences repeat (albums, paging); each is encoded once per model."""
    key = (model.model_id(), text)
    with _cache_lock:
        vector = _texts.get(key)
    if vector is None:
        vector = model.encoder().texts([text])[0]
        with _cache_lock:
            _texts[key] = vector
            while len(_texts) > 256:
                _texts.pop(next(iter(_texts)))
    return vector


def _fit(matrix, motif):
    """How well each photo fits the motif (see the module's first lines)."""
    sentences = wording.sentences(motif)
    query = sum(_text_vector(text) for text in sentences) / len(sentences)
    return matrix @ (query - BACKGROUND_WEIGHT * model.direction('background'))


def _colour(shares, name):
    """How much each photo shows the colour, measured so that 1 is enough to count as „rot“."""
    import numpy as np

    strength = shares[:, -1]
    if name == wording.BLACK_AND_WHITE:
        return np.where((strength >= 0) & (strength <= COLOURLESS_MAX), 1.0, 0.0)
    if name == wording.COLOURFUL:
        vivid = shares[:, : len(colours.VIVID)]
        return np.where((vivid >= 0.05).sum(axis=1) >= 3, vivid.sum(axis=1) / COLOURFUL_MIN, 0.0)
    return np.maximum(shares[:, colours.NAMES.index(name)], 0) / COLOUR_MIN[name]


def _screenshots(matrix, photos):
    """Which photos are screenshots: what the model sees, or a screenshot's file name and no doubt about it."""
    import numpy as np

    closer = matrix @ model.direction('screenshot')
    named = np.array([item.kind == 'screenshot' for item in photos], dtype=bool)
    return (closer >= SCREENSHOT_MIN) | (named & (closer >= 0))


def _written(photos, motif):
    """How well the person's own words (labels, tags, description, file name) say the motif: labels.NONE/WORD/EXACT."""
    import numpy as np

    return np.array(
        [
            labels.tier(motif, item.labels, item.tags, (item.description, item.name.rsplit('/', 1)[-1]))
            for item in photos
        ],
        dtype=np.int8,
    )


def _item(candidate, score=None, said='', match=None):
    return {
        'key': candidate.key,
        'sha256': candidate.sha256,
        'url': candidate.url,
        'thumb': candidate.thumb,
        'taken_at': candidate.taken.isoformat() if candidate.taken else None,
        'place': candidate.place,
        'country': places.country_name(candidate.country) if candidate.country else None,
        'kind': candidate.kind,
        'source': candidate.source,
        'name': candidate.name,
        'labels': list(candidate.labels),
        'score': None if score is None else round(float(score), 4),
        **({'ocr_text': said} if said else {}),
        **({'match': match} if match else {}),
    }


def _waiting(owner, found, ready):
    """How many photos are still being prepared; not those that cannot be reached just now (drive unplugged)."""
    if len(found) == len(ready):
        return 0
    done, in_vain = {item.key for item in ready}, index.out_of_reach(owner)
    left = [item for item in found if item.key not in done and item.key[2:] not in in_vain]
    missing = {folder for folder in {item.folder for item in left} if folder and index.is_missing(folder)}
    return sum(item.folder not in missing for item in left)


def _excluded(db, album_id):
    return set(db.execute(select(PhotoAlbumExcluded.sha256).where(PhotoAlbumExcluded.album_id == album_id)).scalars())


def album(db, owner, album_id):
    row = db.execute(
        select(PhotoAlbum).where(PhotoAlbum.id == album_id, PhotoAlbum.owner == owner, PhotoAlbum.deleted_at.is_(None))
    ).scalar()
    if row is None:
        raise LookupError('Album nicht gefunden')
    return row


def _negation(seen, unclear, chosen):
    """What „ohne …“ could and could not promise: how many photos it dropped and how many kept ones are doubtful."""
    dropped, doubtful = int(seen.sum()), int((unclear & chosen).sum())
    note = 'Was du nicht sehen willst, erkennt die Suche nur am Bildinhalt; ganz sicher ist das nicht.'
    if doubtful:
        note += f' Bei {doubtful} {"Foto" if doubtful == 1 else "Fotos"} ist sie sich nicht sicher.'
    return {'excluded': dropped, 'unclear': doubtful, 'note': note}


def _negated(wish, seen, unclear, chosen):
    return {'negation': _negation(seen, unclear, chosen)} if wish.without else {}


def search(
    db, owner, text='', filters=None, *, album_id=None, strict=False, exact_only=False, limit=MAX_RESULTS, exclude=()
):
    """Ranked photos for a sentence (or newest first without one), within an album if given.

    ``exclude`` are contents (sha256) that must not come back; they go out before anything is ranked or cut.
    ``limit`` None gives all of them. Returns items, the number found, how many candidates are still being
    prepared, and the version of the index it looked at (status() has the current one); with „ohne …“ also
    ``negation`` (how many it dropped and how many it is unsure of).
    """
    import numpy as np

    wish = wording.understand((text or '').strip()[:MAX_QUERY])
    filters = clean_filters(filters)
    version = index.generation(owner)
    found = candidates(db, owner, filters)
    if album_id is not None:
        members = {item['sha256'] for item in album_items(db, owner, album_id, limit=None)}
        found = [item for item in found if item.sha256 in members]
    if exclude:
        found = [item for item in found if item.sha256 not in exclude]
    if not wish:
        found.sort(key=lambda item: item.taken or datetime.min, reverse=True)
        return {'items': [_item(item) for item in found[:limit]], 'total': len(found), 'waiting': 0, 'version': version}
    if not model.ready():
        raise model.ModelMissing('Die Fotosuche ist noch nicht eingerichtet.')
    positions, matrix, shares = _index(db, owner, model.model_id())
    ready = [item for item in found if item.sha256 in positions]
    if wish.colours or wish.without_colours:
        # With a motif a photo may come without its colours; by colour alone it has to wait for them.
        ready = [item for item in ready if wish.motif or shares[positions[item.sha256], 0] >= 0]
    result = {'items': [], 'total': 0, 'waiting': _waiting(owner, found, ready), 'version': version}
    if not ready:
        return result
    rows = [positions[item.sha256] for item in ready]
    matrix, shares = matrix[rows], shares[rows]
    texts = _recognised_texts(db, owner)
    keep = np.ones(len(ready), dtype=bool)
    seen = np.zeros(len(ready), dtype=bool)
    unclear = np.zeros(len(ready), dtype=bool)
    for motif in wish.without:
        fit = _fit(matrix, motif)
        seen |= (fit >= WITHOUT_MIN) | (_written(ready, motif) == labels.EXACT) | _says(ready, motif, texts)[0]
        unclear |= (fit < WITHOUT_MIN) & (fit >= WITHOUT_MIN - UNCLEAR_BAND)
    keep &= ~seen
    for name in wish.without_colours:
        keep &= _colour(shares, name) < 1
    asks_for_motif = bool(wish.motif or wish.colours)
    if wish.screenshots is not None or (asks_for_motif and not wish.names_screenshot):
        shots = _screenshots(matrix, ready)
    if wish.screenshots is not None:
        keep &= shots == wish.screenshots
    if not asks_for_motif:
        # Only „ohne …“ (or only screenshots): everything else, newest first.
        left = [ready[i] for i in np.flatnonzero(keep)]
        left.sort(key=lambda item: item.taken or datetime.min, reverse=True)
        return {
            **result,
            'items': [_item(item) for item in left[:limit]],
            'total': len(left),
            **_negated(wish, seen, unclear, keep),
        }
    excerpts = {}
    exact_hits = None
    if wish.motif:
        scores = _fit(matrix, wish.motif)
        if not wish.names_screenshot:
            scores = scores - SCREENSHOT_BEHIND * shots
        minimum, gap = (ALBUM_MIN, ALBUM_GAP) if strict else (SHOW_MIN, SHOW_GAP)
        written = _written(ready, wish.motif)
        read, excerpts = _says(ready, wish.motif, texts)
        exact_hits = (written == labels.EXACT) | read
        fits = scores >= max(minimum, float(np.max(scores, where=keep, initial=-1.0)) - gap)
        keep &= exact_hits if exact_only else (fits | exact_hits)
        if wish.colours:
            # „rotes auto“: cars; the reddest, and those the model itself takes for a red car, first.
            each = [np.minimum(_colour(shares, name) / 4, 1) for name in wish.colours]
            lift = np.maximum.reduce(each) if wish.either_colour else sum(each) / len(each)
            scores = (scores + _fit(matrix, wish.spoken)) / 2 + COLOUR_LIFT * lift
    else:
        # „rot und blau“ wants both, each then with half as much, „rot oder blau“ one of them; screenshots come
        # after all photos.
        each = [_colour(shares, name) for name in wish.colours]
        scores = (np.maximum if wish.either_colour else np.minimum).reduce(each)
        keep &= scores >= (1 if len(each) == 1 or wish.either_colour else 0.5)
        scores = scores - 1000 * shots
    ranking = scores
    if wish.motif:
        ranking = (
            scores + LABEL_LIFT * (written == labels.WORD) + OCR_FIRST * read + LABEL_FIRST * (written == labels.EXACT)
        )
    order = [int(i) for i in np.argsort(-ranking, kind='stable') if keep[i]]
    chosen = np.zeros(len(ready), dtype=bool)
    chosen[order] = True
    return {
        **result,
        'items': [
            _item(
                ready[i],
                scores[i],
                excerpts.get(i, ''),
                match=('exact' if exact_hits[i] else 'visual') if exact_hits is not None else None,
            )
            for i in order[:limit]
        ],
        'total': len(order),
        **({'exact_count': int(sum(exact_hits[i] for i in order))} if exact_hits is not None else {}),
        **_negated(wish, seen, unclear, chosen),
    }


def similar(db, owner, sha256, limit=MAX_SIMILAR):
    """The owner's photos that look most like this one (not the photo itself), closest first.

    LookupError: the content is none of the owner's photos. ``waiting`` is 1 while this photo has no vector yet.
    Each item has ``similarity``: ``near`` (nearly the same picture) or ``similar``.
    """
    import numpy as np

    if not model.ready():
        raise model.ModelMissing('Die Fotosuche ist noch nicht eingerichtet.')
    found = candidates(db, owner, {})
    if not any(item.sha256 == sha256 for item in found):
        raise LookupError('Foto nicht gefunden')
    positions, matrix, _ = _index(db, owner, model.model_id())
    result = {'items': [], 'total': 0, 'waiting': 0, 'version': index.generation(owner)}
    if sha256 not in positions:
        return {**result, 'waiting': 1}
    others = [item for item in found if item.sha256 != sha256 and item.sha256 in positions]
    if not others:
        return result
    scores = matrix[[positions[item.sha256] for item in others]] @ matrix[positions[sha256]]
    order = [int(i) for i in np.argsort(-scores, kind='stable') if scores[i] >= SIMILAR_MIN]
    return {
        **result,
        'items': [
            {**_item(others[i], scores[i]), 'similarity': 'near' if scores[i] >= SIMILAR_NEAR else 'similar'}
            for i in order[:limit]
        ],
        'total': len(order),
    }


def album_items(db, owner, album_id, limit=MAX_RESULTS):
    row = album(db, owner, album_id)
    excluded = _excluded(db, album_id)
    filters = json.loads(row.filters or '{}')
    return search(db, owner, row.query, filters, strict=True, limit=limit, exclude=excluded)['items']


def facets(db, owner):
    """What the filters offer: years, places and countries of the person's photos."""
    years, places_seen, countries = set(), {}, {}
    for item in candidates(db, owner, {}):
        if item.taken:
            years.add(item.taken.year)
        if item.place:
            key = (item.place, item.country)
            places_seen[key] = places_seen.get(key, 0) + 1
        if item.country:
            countries[item.country] = countries.get(item.country, 0) + 1
    return {
        'years': sorted(years, reverse=True),
        'places': [
            {'name': name, 'country': places.country_name(code), 'count': count}
            for (name, code), count in sorted(places_seen.items(), key=lambda entry: (-entry[1], entry[0][0]))
        ][:200],
        'countries': [
            {'code': code, 'name': places.country_name(code), 'count': count}
            for code, count in sorted(countries.items(), key=lambda entry: -entry[1])
        ],
    }
