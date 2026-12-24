"""What the PC answers its paired phone about photos (myai.app.device_photo_link carries it).

Everything is looked up for the one owner of the pairing. Out go hits and pictures: never a folder path, no model gets
anything, and neither the words searched for nor the hits are stored or logged.
"""

import base64
import logging
import re

from sqlalchemy.exc import SQLAlchemyError

from myai.app.backup_gate import BackupBusy, gate
from myai.photos import index, model, pictures, search

MAX_PAGE = 24
MAX_WORDS = 10
_ID = re.compile(r'([fg]):([0-9a-zA-Z-]{1,64})')
_HEX_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
logger = logging.getLogger(__name__)


class Invalid(ValueError):
    pass


def _fields(request, *names):
    if set(request) != {'v', 'op', *names}:
        raise Invalid()
    return [request[name] for name in names]


def _split(key):
    found = _ID.fullmatch(key) if isinstance(key, str) else None
    if found is None or (found[1] == 'f' and not _HEX_UUID.fullmatch(found[2])):
        raise Invalid()
    return found[1], found[2]


def answer(sessions, owner, request):
    """(header, picture bytes or None) for one question of the paired phone."""
    try:
        if not isinstance(request, dict) or type(request.get('v')) is not int or request['v'] != 1:
            raise Invalid()
        op = request.get('op')
        with gate.request():
            if op == 'status':
                _fields(request)
                return _status(sessions, owner), None
            if op == 'search':
                return _search(
                    sessions, owner, *_fields(request, 'text', 'filters', 'exact_only', 'offset', 'limit')
                ), None
            if op == 'image':
                return _image(sessions, owner, *_fields(request, 'id', 'size'))
        raise Invalid()
    except (Invalid, search.FilterError):
        return {'ok': False, 'error': 'invalid'}, None
    except model.ModelMissing:
        return {'ok': False, 'error': 'not_ready'}, None
    except pictures.TooLarge:
        return {'ok': False, 'error': 'too_large'}, None
    except LookupError:
        return {'ok': False, 'error': 'not_found'}, None
    except (BackupBusy, SQLAlchemyError):
        return {'ok': False, 'error': 'busy'}, None
    except Exception as error:  # noqa: BLE001 - only the type: a message could hold names or words
        logger.warning('Fotofrage des Handys fehlgeschlagen: %s', type(error).__name__)
        return {'ok': False, 'error': 'busy'}, None


def _status(sessions, owner):
    with sessions() as db:
        status = index.status(db, owner)
        facets = search.facets(db, owner)
    return {
        'ok': True,
        'ready': status['ready'],
        'folders': len(status['folders']),
        'photos': status['photos'],
        'waiting': status['waiting'],
        'scanning': status['scanning'],
        'paused': status['paused'],
        'not_yet': status['not_yet'],
        'facets': facets,
        'version': status['version'],
    }


def _thumb(sessions, owner, key):
    kind, identifier = _split(key)
    if kind == 'f':
        return pictures.preview(sessions, owner, identifier, 'small')
    return pictures.gallery_picture(sessions, owner, identifier, 'small')


def _item(item, thumb):
    """One hit as the phone shows it: only the file name, never where it lies on the PC."""
    name = item['name'].rsplit('/', 1)[-1] if item['key'].startswith('f:') else ''
    return {
        'key': item['key'],
        'sha256': item['sha256'],
        'taken_at': item['taken_at'],
        'place': item['place'],
        'country': item['country'],
        'kind': item['kind'],
        'name': name,
        'source': 'Galerie' if item['key'].startswith('g:') else '',
        'labels': [word[:80] for word in item['labels'][:MAX_WORDS]],
        **({'match': item['match']} if item.get('match') else {}),
        'thumb': base64.b64encode(thumb).decode('ascii'),
    }


def _search(sessions, owner, text, filters, exact_only, offset, limit):
    if (
        not isinstance(text, str)
        or len(text) > search.MAX_QUERY
        or type(exact_only) is not bool
        or type(offset) is not int
        or type(limit) is not int
        or not 0 <= offset <= search.MAX_RESULTS
        or not 1 <= limit <= MAX_PAGE
    ):
        raise Invalid()
    with sessions() as db:
        found = search.search(
            db, owner, text, filters, exact_only=exact_only, limit=min(offset + limit, search.MAX_RESULTS)
        )
    items = []
    for item in found['items'][offset:]:
        try:
            items.append(_item(item, _thumb(sessions, owner, item['key'])))
        except (LookupError, Invalid):
            continue  # moved or deleted a moment ago
    end = offset + len(found['items'][offset:])
    total = found['total']
    return {
        'ok': True,
        'items': items,
        'total': total,
        'next': end if end < min(total, search.MAX_RESULTS) and end > offset else None,
        'waiting': found['waiting'],
        'version': found['version'],
    }


def _image(sessions, owner, key, size):
    kind, identifier = _split(key)
    if size not in ('large', 'original'):
        raise Invalid()
    if size == 'large':
        data = (
            pictures.preview(sessions, owner, identifier, 'large')
            if kind == 'f'
            else pictures.gallery_picture(sessions, owner, identifier, 'large')
        )
        return {'ok': True, 'name': 'Foto.jpg'}, data
    name, data = (
        pictures.original(sessions, owner, identifier)
        if kind == 'f'
        else pictures.gallery_picture(sessions, owner, identifier)
    )
    return {'ok': True, 'name': name}, data
