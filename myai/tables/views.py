"""Views a person keeps of a table (14c, „Auf die Pinnwand“) and their results.

A view (``Ansicht``) is one way to look at one table: which rows, how they are counted and shown, and a title. It
belongs to the project, like the readings (``myai.tables.store``), and goes with the project, the account and „Alle
Dateien löschen“; never with a single file, the add-on, its permission or its data.

- ``ProjectTableView``: ``id`` (32 hex digits, from the project, the first version and the click that kept it:
  the same click twice is the same view), ``tile`` (the pinboard tile that shows it, ``tabelle~<the
  first eight digits of id>``; whether it is on the board is the board's own state), ``current`` (the version it
  shows) and ``at`` (when ``tile`` or ``current`` last changed, in microseconds). A deleted view („Löschen“, also
  „Rückgängig“ after „Auf die Pinnwand“) stays as a mark: ``current`` '' and no versions, so that no other device
  brings it back (the later ``at`` wins as for any change). Marks count towards ``MAX_VIEWS`` and go first, oldest
  first; a device that has not synced since then can bring back a view whose mark went.
- ``ProjectTableViewVersion``: the unchanging versions of a view, ``id`` the SHA-256 of the canonical body
  (``checked_body``, at most ``MAX_VIEW_BYTES``). ``vorher`` names the version it came from, so that „Rückgängig“ and
  „Was hat sich geändert?“ know it. Per view the version shown and the three newest others stay.
- ``ProjectTableResult``: per version the result the add-on worked out with it (``checked_result``, at most
  ``MAX_RESULT_BYTES``), with every text finished: a device without the file shows tile, chart and „Wie
  gerechnet?“ from it without calculating anything. ``id`` is the SHA-256 of the canonical body.

A version names its table (``quelle``: revision, sheet and file name) and the reading it was worked out with
(``lesart``: a reading id, '' for MyAI's proposal), both filled in by MyAI from the table the command read, never by
the add-on. A result counts as fresh while its version is the one shown and its table still follows that reading;
otherwise the page says „Stand vom …“.

Within a project at most ``MAX_VIEWS`` views (marks included) and ``MAX_PROJECT_BYTES`` of versions and results.
Keeping one more lets the marks go first, oldest first. A view never goes to make room (each one is found under
„Alle Ansichten“); when the marks do not make enough, nothing is kept (413, ``FULL``, ``FULL_BYTES``).

Written by ``store.write`` in the transaction of the command (``Keep``, ``Change``, ``Back``, ``Pin``, ``Drop``),
under ``data.GUARD``
like the device sync's join (``myai.tables.sync``), which carries them in its part ``tables`` (``views`` and
``results``) and joins them view by view (``merge``).
"""

import hashlib
import json
import re
import unicodedata

from myai.base.database import (
    Project,
    ProjectTableCleared,
    ProjectTableResult,
    ProjectTableView,
    ProjectTableViewVersion,
)

from .prepare import TableError

V = 1
MAX_VIEWS = 200
MAX_VIEW_VERSIONS = 4  # the version shown and the three newest others (Paket 15 reads a former one)
MAX_VIEW_BYTES = 4096
MAX_RESULT_BYTES = 16384
MAX_PROJECT_BYTES = 1024 * 1024
MAX_TITLE = 120
MAX_DEPTH = 8
MAX_KEYS = 64
MAX_ITEMS = 1000
MAX_STAMP = 2**53
FULL = f'Es sind schon {MAX_VIEWS} Ansichten behalten. Lösche eine unter „Alle Ansichten“ und versuche es noch einmal.'
FULL_BYTES = (
    'Die behaltenen Ansichten belegen schon den ganzen Platz. Lösche eine unter „Alle Ansichten“ und versuche es '
    'noch einmal.'
)
MOVED = 'Diese Ansicht wurde inzwischen geändert. Sie ist neu geladen.'
GONE = 'Diese Ansicht gibt es nicht mehr.'
_HEX64 = re.compile(r'[0-9a-f]{64}\Z')
_HEX32 = re.compile(r'[0-9a-f]{32}\Z')
_FIELDS = {'v', 'quelle', 'lesart', 'auswahl', 'rechnung', 'darstellung', 'titel', 'vorher'}
_SOURCE = {'revision', 'sheet', 'name'}
_KEY = re.compile(r'[A-Za-z0-9_]{1,40}\Z')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def _hash(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def _plain_text(text, high, low=0):
    return (
        type(text) is str
        and low <= len(text) <= high
        and not any(unicodedata.category(c) in ('Cc', 'Cs') for c in text)
    )


def _plain(value, depth=0):
    """Only what JSON holds plainly: texts, whole numbers, yes/no, lists and objects with short keys; bounded."""
    if depth > MAX_DEPTH:
        raise ValueError('deep')
    if value is None or type(value) is bool:
        return
    if type(value) is int:
        if abs(value) >= MAX_STAMP:
            raise ValueError('number')
        return
    if type(value) is str:
        if not _plain_text(value, MAX_RESULT_BYTES):
            raise ValueError('text')
        return
    if type(value) is list:
        if len(value) > MAX_ITEMS:
            raise ValueError('list')
        for item in value:
            _plain(item, depth + 1)
        return
    if type(value) is dict:
        if len(value) > MAX_KEYS or not all(type(key) is str and _KEY.fullmatch(key) for key in value):
            raise ValueError('keys')
        for item in value.values():
            _plain(item, depth + 1)
        return
    raise ValueError('value')


def checked_body(body):
    """A view's version as it is stored, or ValueError: ``{'v', 'quelle': {'revision', 'sheet', 'name'}, 'lesart',
    'auswahl' (``query.checked``), 'rechnung', 'darstellung' (the add-on's, plain JSON), 'titel', 'vorher'}``."""
    from . import query

    if type(body) is not dict or set(body) != _FIELDS or body['v'] != V or type(body['v']) is not int:
        raise ValueError('view')
    source = body['quelle']
    if type(source) is not dict or set(source) != _SOURCE:
        raise ValueError('view source')
    if type(source['revision']) is not str or not _HEX64.fullmatch(source['revision']):
        raise ValueError('view source')
    if not _plain_text(source['sheet'], 255) or not _plain_text(source['name'], 1000, 1):
        raise ValueError('view source')
    for name in ('lesart', 'vorher'):
        if type(body[name]) is not str or (body[name] and not _HEX64.fullmatch(body[name])):
            raise ValueError('view ' + name)
    title = body['titel']
    if not _plain_text(title, MAX_TITLE, 1) or title != title.strip():
        raise ValueError('view title')
    try:
        if query.checked(body['auswahl']) != body['auswahl']:
            raise ValueError('view selection')
    except TableError:
        raise ValueError('view selection') from None
    for name in ('rechnung', 'darstellung'):
        if type(body[name]) is not dict:
            raise ValueError('view ' + name)
        _plain(body[name])
    if len(canonical(body).encode('utf-8')) > MAX_VIEW_BYTES:
        raise ValueError('view size')
    return body


def checked_result(body):
    """A result as it is stored, or ValueError: a plain JSON object of the add-on with ``v`` 1, within
    ``MAX_RESULT_BYTES``."""
    if type(body) is not dict or body.get('v') != V or type(body.get('v')) is not int:
        raise ValueError('result')
    _plain(body)
    if len(canonical(body).encode('utf-8')) > MAX_RESULT_BYTES:
        raise ValueError('result size')
    return body


def version_id(body):
    return _hash(body)


def result_id(body):
    return _hash(body)


def view_id(project_id, first, auftrag):
    """The id of a view: the same project, first version and click give the same view (a double click, a repeated
    delivery)."""
    return hashlib.sha256(canonical([project_id, version_id(first), auftrag]).encode('utf-8')).hexdigest()[:32]


def tile_of(kind, identity):
    return f'{kind}~{identity[:8]}'


def _size(item):
    return len(canonical(item['body']).encode('utf-8'))


# ---------------------------------------------------------------- What travels (myai.tables.sync)


def _time(value):
    if type(value) is not int or not 0 <= value < MAX_STAMP:
        raise ValueError('time')
    return value


def _version(item):
    if type(item) is not dict or set(item) != {'id', 'body', 'at'}:
        raise ValueError('view version')
    body = checked_body(item['body'])
    if version_id(body) != item['id']:
        raise ValueError('view version id')
    return {'id': item['id'], 'body': body, 'at': _time(item['at'])}


def _view(item):
    from myai.project_workspace import TILE_RE

    if type(item) is not dict or set(item) != {'id', 'tile', 'current', 'at', 'versions'}:
        raise ValueError('view')
    identity, tile = item['id'], item['tile']
    if type(identity) is not str or not _HEX32.fullmatch(identity):
        raise ValueError('view id')
    if type(tile) is not str or (tile and (not TILE_RE.fullmatch(tile) or not tile.endswith('~' + identity[:8]))):
        raise ValueError('view tile')
    if item['current'] == '':  # a deleted view: its mark
        if item['versions'] != []:
            raise ValueError('view mark')
        return {'id': identity, 'tile': tile, 'current': '', 'at': _time(item['at']), 'versions': []}
    if type(item['versions']) is not list or not 0 < len(item['versions']) <= MAX_VIEW_VERSIONS:
        raise ValueError('view versions')
    versions = [_version(version) for version in item['versions']]
    ids = [version['id'] for version in versions]
    if ids != sorted(set(ids)) or item['current'] not in ids:
        raise ValueError('view versions')
    return {'id': identity, 'tile': tile, 'current': item['current'], 'at': _time(item['at']), 'versions': versions}


def _result(item):
    if type(item) is not dict or set(item) != {'id', 'view', 'revision', 'body', 'at'}:
        raise ValueError('result')
    if type(item['view']) is not str or not _HEX32.fullmatch(item['view']):
        raise ValueError('result view')
    if type(item['revision']) is not str or not _HEX64.fullmatch(item['revision']):
        raise ValueError('result revision')
    body = checked_result(item['body'])
    if result_id(body) != item['id']:
        raise ValueError('result id')
    return {**item, 'body': body, 'at': _time(item['at'])}


def _result_key(item):
    return item['view'], item['revision']


def normalize(views, results, cleared):
    """The views and results of one project as they travel, checked, or ValueError: sorted, without doubles, every
    result of a version that is there, nothing from before ``cleared``, within the limits."""
    if type(views) is not list or type(results) is not list or len(views) > MAX_VIEWS:
        raise ValueError('views')
    if len(results) > MAX_VIEWS * MAX_VIEW_VERSIONS:
        raise ValueError('results')
    views = [_view(item) for item in views]
    results = [_result(item) for item in results]
    ids = [item['id'] for item in views]
    keys = [_result_key(item) for item in results]
    if ids != sorted(set(ids)) or keys != sorted(set(keys)):
        raise ValueError('order')
    held = {item['id']: {version['id'] for version in item['versions']} for item in views}
    if any(item['revision'] not in held.get(item['view'], ()) for item in results):
        raise ValueError('result without its view')
    stamps = [item['at'] for item in (*views, *results)] + [v['at'] for item in views for v in item['versions']]
    if any(at <= cleared for at in stamps):
        raise ValueError('cleared')
    if _bytes(views, results) > MAX_PROJECT_BYTES:
        raise ValueError('size')
    return views, results


def _bytes(views, results):
    return sum(_size(v) for item in views for v in item['versions']) + sum(map(_size, results))


def _head(item):
    return item['at'], canonical({key: item[key] for key in ('id', 'tile', 'current', 'at')})


def _kept_versions(current, versions):
    newest = sorted(versions, key=lambda item: (item['at'], item['id']), reverse=True)
    return [item for item in newest if item['id'] == current] + [item for item in newest if item['id'] != current][
        : MAX_VIEW_VERSIONS - 1
    ]


def merge(a_views, a_results, b_views, b_results, cleared):
    """Both sides' views joined, the same in either order: per view the later ``at`` holds ``tile`` and ``current``
    (equal times settled by the written form; a later mark deletes the view, a later version brings it back);
    versions of both sides (of one version the earlier time) that are not older than all of that view's own versions
    (kept anew after its deletion, the versions before it do not come back); then the version shown and the three
    newest others; per version the newest result. Then the views changed last stay within the limits, the marks in
    the room left, newest first. Nothing from before ``cleared``."""
    heads, versions, results = {}, {}, {}
    for item in (*a_views, *b_views):
        if item['at'] <= cleared:
            continue
        known = heads.get(item['id'])
        if known is None or _head(item) > _head(known):
            heads[item['id']] = item
    for identity, head in heads.items():
        # The versions the view holds itself stay as they are. Those of the other side join when they are not older
        # than all of them: a view kept anew after its deletion starts with its own versions, and what a device that
        # missed the deletion still holds from before does not come back.
        own = {version['id']: version for version in head['versions'] if version['at'] > cleared}
        floor = max(cleared + 1, min((version['at'] for version in head['versions']), default=0))
        found = versions[identity] = dict(own)
        for item in (*a_views, *b_views):
            if item['id'] != identity or item['at'] <= cleared:
                continue
            for version in item['versions']:
                other = found.get(version['id'])
                if (
                    version['id'] not in own
                    and version['at'] >= floor
                    and (other is None or version['at'] < other['at'])
                ):
                    found[version['id']] = version
    for item in (*a_results, *b_results):
        known = results.get(_result_key(item))
        if item['at'] > cleared and (known is None or (item['at'], item['id']) > (known['at'], known['id'])):
            results[_result_key(item)] = item
    joined, marks = [], []
    for identity, head in heads.items():
        if head['current'] == '':
            marks.append({'id': identity, 'tile': head['tile'], 'current': '', 'at': head['at'], 'versions': []})
            continue
        found = versions.get(identity, {})
        if head['current'] not in found:
            continue  # the version shown left with the mark: the view goes with it
        kept = sorted(_kept_versions(head['current'], found.values()), key=lambda item: item['id'])
        joined.append({'id': identity, 'tile': head['tile'], 'current': head['current'], 'at': head['at'],
                       'versions': kept})  # fmt: skip
    joined.sort(key=_head, reverse=True)
    views, room = [], MAX_PROJECT_BYTES
    kept_results = []
    for item in joined:
        held = {version['id'] for version in item['versions']}
        mine = [result for key, result in results.items() if key[0] == item['id'] and key[1] in held]
        size = sum(map(_size, item['versions'])) + sum(map(_size, mine))
        if len(views) < MAX_VIEWS and size <= room:
            views.append(item)
            kept_results += mine
            room -= size
    views += sorted(marks, key=_head, reverse=True)[: MAX_VIEWS - len(views)]
    return sorted(views, key=lambda item: item['id']), sorted(kept_results, key=_result_key)


def state(db, owner, project_id):
    """This project's views and results as they travel (not yet checked: ``normalize``)."""
    versions = {}
    for row in db.query(ProjectTableViewVersion).filter_by(owner=owner, project_id=project_id):
        versions.setdefault(row.view_id, []).append({'id': row.id, 'body': _loaded(row.body), 'at': row.at})
    views = [
        {
            'id': row.id,
            'tile': row.tile,
            'current': row.current,
            'at': row.at,
            'versions': sorted(versions.get(row.id, []), key=lambda item: item['id']),
        }  # fmt: skip
        for row in db.query(ProjectTableView).filter_by(owner=owner, project_id=project_id)
    ]
    results = [
        {'id': row.id, 'view': row.view_id, 'revision': row.revision, 'body': _loaded(row.body), 'at': row.at}
        for row in db.query(ProjectTableResult).filter_by(owner=owner, project_id=project_id)
    ]
    return sorted(views, key=lambda item: item['id']), sorted(results, key=_result_key)


def _loaded(text):
    try:
        return json.loads(text)
    except ValueError:
        return None  # refused by normalize: the part stays here


def _unpin(db, rows):
    """The tiles of views that go come off their boards (the board keeps no tile of a view that is gone)."""
    from myai import project_board

    for row in rows:
        if not row.tile:
            continue
        project = db.query(Project).filter_by(id=row.project_id, owner=row.owner).one_or_none()
        if project is not None:
            _board(project_board.unpin, project, {}, row.tile)


def write_joined(db, owner, project_id, views, results):
    """Store the joined views and results (``myai.tables.sync``): what is not among them goes, with its tile (a
    view that left with „Alle Dateien löschen“ or at the limits)."""
    staying = {item['id'] for item in views if item['current']}
    _unpin(db, [row for row in db.query(ProjectTableView).filter_by(owner=owner, project_id=project_id)
                if row.id not in staying])  # fmt: skip
    _forget(db, owner, project_id)
    for item in views:
        db.add(ProjectTableView(owner=owner, project_id=project_id, id=item['id'], tile=item['tile'],
                                current=item['current'], at=item['at']))  # fmt: skip
        for version in item['versions']:
            db.add(ProjectTableViewVersion(owner=owner, project_id=project_id, view_id=item['id'], id=version['id'],
                                           body=canonical(version['body']), at=version['at']))  # fmt: skip
    for item in results:
        db.add(ProjectTableResult(owner=owner, project_id=project_id, view_id=item['view'], revision=item['revision'],
                                  id=item['id'], body=canonical(item['body']), at=item['at']))  # fmt: skip
    db.flush()


def _forget(db, owner, project_id, identity=None):
    for model, key in ((ProjectTableResult, 'view_id'), (ProjectTableViewVersion, 'view_id'), (ProjectTableView, 'id')):
        query = db.query(model).filter_by(owner=owner, project_id=project_id)
        if identity is not None:
            query = query.filter_by(**{key: identity})
        query.delete(synchronize_session=False)


def forget(db, project_id=None, owner=None):
    """A deleted project or account, or „Alle Dateien löschen“ (``owner``): its views and results go."""
    from sqlalchemy import inspect

    if not inspect(db.connection()).has_table(ProjectTableView.__tablename__):
        return
    going = db.query(ProjectTableView)
    if project_id is not None:
        going = going.filter_by(project_id=project_id)
    if owner is not None:
        going = going.filter_by(owner=owner)
    _unpin(db, going.all())  # a project that is deleted keeps no board anyway
    for model in (ProjectTableResult, ProjectTableViewVersion, ProjectTableView):
        query = db.query(model)
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        if owner is not None:
            query = query.filter_by(owner=owner)
        query.delete(synchronize_session=False)


# ---------------------------------------------------------------- Reading (for the add-on)


def _stamp_text(micros):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(micros / 1_000_000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def listing(db, owner, project_id, *, results=False):
    """The project's views (not the marks of deleted ones), changed last first: ``[{'id', 'tile', 'current', 'at',
    'titel', 'quelle', 'pinned', 'vorher'}]``; ``pinned``: its tile is on the pinboard, ``vorher`` the version this one
    replaced (``''`` for the first). With ``results`` also ``result`` (of the version shown, None while none came) and
    ``result_at``."""
    from myai import project_workspace as shelf

    rows = (
        db.query(ProjectTableView)
        .filter_by(owner=owner, project_id=project_id)
        .filter(ProjectTableView.current != '')
        .order_by(ProjectTableView.at.desc(), ProjectTableView.id)
        .all()
    )
    project = db.query(Project).filter_by(id=project_id, owner=owner).one_or_none()
    board = (shelf.board(project) if project is not None else None) or {}
    found = []
    for row in rows:
        version = db.get(ProjectTableViewVersion, (owner, project_id, row.id, row.current))
        body = _loaded(version.body) if version else None
        if not isinstance(body, dict):
            continue
        item = {'id': row.id, 'tile': row.tile, 'current': row.current, 'at': _stamp_text(row.at),
                'titel': body['titel'], 'quelle': body['quelle'], 'vorher': body['vorher'],
                'pinned': bool(row.tile and (board.get(row.tile) or {}).get('on'))}  # fmt: skip
        if results:
            result = db.get(ProjectTableResult, (owner, project_id, row.id, row.current))
            item['result'] = _loaded(result.body) if result is not None else None
            item['result_at'] = _stamp_text(result.at) if result is not None else None
        found.append(item)
    return found


def _folded(text):
    return ' '.join(str(text or '').split()).casefold()


def column_map(old_reading, new_reading):
    """„Daten aktualisieren“: where each column of the old reading stands in the new one, ``{old col: new col}``. A
    role goes to the column of that role (``carry.carry`` found it by its heading); any other column to the one
    column with the same heading; without headings a column keeps its place. Unclear columns are left out."""
    found = {}
    for role, col in old_reading['roles'].items():
        if new_reading['roles'].get(role):
            found[col] = new_reading['roles'][role]
    heads = {}
    for rule in new_reading['columns']:
        heads.setdefault(_folded(rule['heading']), []).append(rule['col'])
    widths = {rule['col'] for rule in new_reading['columns']}
    for rule in old_reading['columns']:
        if rule['col'] in found:
            continue
        head = _folded(rule['heading'])
        cols = heads.get(head, []) if head else ([rule['col']] if rule['col'] in widths else [])
        if len(cols) == 1 and cols[0] not in found.values():
            found[rule['col']] = cols[0]
    return found


def carry_parts(body, old_reading, new_reading):
    """The parts of a view (``{auswahl, rechnung, darstellung, titel}``) with each column moved to where it stands in
    the new reading (``column_map``); None when one of its columns is not found again (the view stays as it is)."""
    moved = column_map(old_reading, new_reading)

    def walk(value):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key == 'col' and type(item) is int:
                    if item not in moved:
                        raise LookupError(item)
                    out[key] = moved[item]
                else:
                    out[key] = walk(item)
            return out
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    try:
        return {key: walk(body[key]) for key in ('auswahl', 'rechnung', 'darstellung')} | {'titel': body['titel']}
    except LookupError:
        return None


def shown(db, owner, project_id, identity, revision=None):
    """One view in the version shown (or the stored former ``revision``, only to read): ``{'id', 'tile', 'current',
    'revision', 'body', 'versions': [{'id', 'at', 'titel', 'vorher'}], 'result', 'result_at'}``; TableError 404."""
    row = db.get(ProjectTableView, (owner, project_id, identity)) if isinstance(identity, str) else None
    if row is None or not row.current:
        raise TableError(GONE, 404)
    versions = []
    for version in db.query(ProjectTableViewVersion).filter_by(owner=owner, project_id=project_id, view_id=row.id):
        body = _loaded(version.body)
        if isinstance(body, dict):
            versions.append((version, body))
    versions.sort(key=lambda pair: (pair[0].at, pair[0].id), reverse=True)
    wanted = revision or row.current
    chosen = next((body for version, body in versions if version.id == wanted), None)
    if chosen is None:
        raise TableError('Diese Fassung der Ansicht gibt es nicht mehr.', 404)
    result = db.get(ProjectTableResult, (owner, project_id, row.id, wanted))
    return {
        'id': row.id,
        'tile': row.tile,
        'current': row.current,
        'revision': wanted,
        'body': chosen,
        'versions': [
            {'id': version.id, 'at': _stamp_text(version.at), 'titel': body['titel'], 'vorher': body['vorher']}
            for version, body in versions
        ],
        'result': _loaded(result.body) if result is not None else None,
        'result_at': _stamp_text(result.at) if result is not None else None,
    }


# ---------------------------------------------------------------- Writing (with the command's other changes)


def _micros_after(db, owner, project_id, now, before=0):
    mark = db.get(ProjectTableCleared, (owner, project_id))
    now = max(now, mark.at + 1) if mark is not None else now
    return min(max(now, before + 1), MAX_STAMP - 1)


def _add_version(db, owner, project_id, identity, body, at):
    vid = version_id(body)
    if db.get(ProjectTableViewVersion, (owner, project_id, identity, vid)) is None:
        db.add(ProjectTableViewVersion(owner=owner, project_id=project_id, view_id=identity, id=vid,
                                       body=canonical(body), at=at))  # fmt: skip
    return vid


def _add_result(db, owner, project_id, identity, revision, result, at):
    row = db.get(ProjectTableResult, (owner, project_id, identity, revision))
    rid = result_id(result)
    if row is None:
        db.add(ProjectTableResult(owner=owner, project_id=project_id, view_id=identity, revision=revision, id=rid,
                                  body=canonical(result), at=at))  # fmt: skip
    elif row.id != rid:
        row.id, row.body, row.at = rid, canonical(result), max(at, row.at + 1)


def _trim_versions(db, owner, project_id, row):
    found = db.query(ProjectTableViewVersion).filter_by(owner=owner, project_id=project_id, view_id=row.id).all()
    kept = {item['id'] for item in _kept_versions(row.current, [{'id': v.id, 'at': v.at} for v in found])}
    for version in found:
        if version.id not in kept:
            db.query(ProjectTableResult).filter_by(owner=owner, project_id=project_id, view_id=row.id,
                                                   revision=version.id).delete()  # fmt: skip
            db.delete(version)


def _project(db, owner, project_id):
    project = db.query(Project).filter_by(id=project_id, owner=owner).one_or_none()
    if project is None:
        raise TableError('Dieses Projekt gibt es nicht mehr.', 404)
    return project


def _room(db, owner, project_id):
    """Within the limits after a write: the marks of deleted views go first, oldest first. A view never goes to make
    room (every one is found under „Alle Ansichten“); when the marks do not make enough, nothing is kept (413)."""
    from sqlalchemy import LargeBinary, cast, func

    def total():
        size = 0
        for model in (ProjectTableViewVersion, ProjectTableResult):
            found = (
                db.query(func.sum(func.length(cast(model.body, LargeBinary))))
                .filter_by(owner=owner, project_id=project_id)
                .scalar()
            )
            size += int(found or 0)
        return size

    db.flush()
    rows = db.query(ProjectTableView).filter_by(owner=owner, project_id=project_id).order_by(ProjectTableView.at).all()
    count, size = len(rows), total()
    for row in rows:
        if count <= MAX_VIEWS:
            break
        if not row.current:
            _forget(db, owner, project_id, row.id)
            count -= 1
    if count > MAX_VIEWS:
        raise TableError(FULL, 413)
    if size > MAX_PROJECT_BYTES:  # a mark holds no bytes
        raise TableError(FULL_BYTES, 413)


def _board(change, *args):
    from fastapi import HTTPException

    try:
        return change(*args)
    except HTTPException as exc:
        raise TableError(str(exc.detail), exc.status_code) from None


class Keep:
    """„Auf die Pinnwand“: a new view of one table with its first result, and its tile on the pinboard. The same
    click twice (``auftrag``) finds the view it kept and changes nothing. With ``pin`` False the view has its tile (the
    name its tile will have) but the board does not show it: it is found under „Alle Ansichten“ (a figure put into a
    document, Paket 15 Weg C)."""

    def __init__(self, owner, project_id, body, result, auftrag, kind, known, pin=True):
        self.owner, self.project_id = owner, project_id
        self.body = checked_body(body)
        self.result = checked_result(result)
        self.id = view_id(project_id, self.body, auftrag)
        self.tile = tile_of(kind, self.id) if kind else ''
        self.revision = version_id(self.body)
        self.known = known  # project -> the kinds of tiles there (myai.project_board.kinds)
        self.pin = pin
        self.fresh = False  # kept now (not by an earlier click with the same ``auftrag``)
        self.repinned = None  # the version shown, when the same request put the view's removed tile back

    def apply(self, db, now):
        from myai import project_board

        owner, project_id = self.owner, self.project_id
        project = _project(db, owner, project_id)
        kept = db.get(ProjectTableView, (owner, project_id, self.id))
        before = 0
        if kept is not None and not kept.current:  # deleted since: kept anew, later than its mark
            before = kept.at
            db.delete(kept)
            db.flush()
            kept = None
        if kept is not None:
            # Kept already by this very request; was its tile taken off the board since, it goes back on.
            if (
                self.pin
                and kept.tile
                and self.known is not None
                and _board(project_board.pin, project, self.known(project), kept.tile)
            ):
                self.repinned = kept.current
                db.flush()
            return
        at = _micros_after(db, owner, project_id, now, before)
        _add_version(db, owner, project_id, self.id, self.body, at)
        _add_result(db, owner, project_id, self.id, self.revision, self.result, at)
        db.add(ProjectTableView(owner=owner, project_id=project_id, id=self.id, tile=self.tile,
                                current=self.revision, at=at))  # fmt: skip
        _room(db, owner, project_id)
        if self.tile and self.pin:
            _board(project_board.pin, project, self.known(project), self.tile)
        db.flush()
        self.fresh = True


class Change:
    """„Änderung behalten“ or „Umbenennen“: a new version of a view that still shows ``expected`` (409 otherwise),
    with its result; ``vorher`` is the version before."""

    def __init__(self, owner, project_id, identity, expected, body, result):
        self.owner, self.project_id, self.id, self.expected = owner, project_id, identity, expected
        self.body = checked_body({**body, 'vorher': expected})
        self.result = checked_result(result)
        self.revision = version_id(self.body)

    def apply(self, db, now):
        owner, project_id = self.owner, self.project_id
        _project(db, owner, project_id)
        row = db.get(ProjectTableView, (owner, project_id, self.id))
        if row is None or not row.current:
            raise TableError(GONE, 404)
        if row.current != self.expected:
            raise TableError(MOVED, 409)
        at = _micros_after(db, owner, project_id, now, row.at)
        _add_version(db, owner, project_id, self.id, self.body, at)
        _add_result(db, owner, project_id, self.id, self.revision, self.result, at)
        row.current, row.at = self.revision, at
        db.flush()
        _trim_versions(db, owner, project_id, row)
        _room(db, owner, project_id)
        db.flush()


class Back:
    """„Rückgängig“: the view shows ``to`` (one of its stored versions) again, while it still shows ``expected``
    (409 otherwise: another device changed it meanwhile and keeps its change). With ``to`` None the view is taken
    back as a whole, with its tile: „Rückgängig“ after „Auf die Pinnwand“ (it stays as a mark, see the module). With
    ``to`` equal to ``expected`` only the tile goes off the board again: „Rückgängig“ after the same request put a
    removed tile back."""

    def __init__(self, owner, project_id, identity, expected, to, known):
        self.owner, self.project_id, self.id, self.expected, self.to = owner, project_id, identity, expected, to
        self.known = known

    def apply(self, db, now):
        from myai import project_board

        owner, project_id = self.owner, self.project_id
        project = _project(db, owner, project_id)
        row = db.get(ProjectTableView, (owner, project_id, self.id))
        if row is None or not row.current:
            raise TableError(GONE, 404)
        if row.current != self.expected:
            raise TableError('Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.', 409)
        if self.to is None or self.to == self.expected:
            if row.tile and self.known is not None:
                _board(project_board.unpin, project, self.known(project), row.tile)
            if self.to is None:
                _mark(db, owner, project_id, row, now)
            db.flush()
            return
        if db.get(ProjectTableViewVersion, (owner, project_id, self.id, self.to)) is None:
            raise TableError('Diese Fassung der Ansicht gibt es nicht mehr.', 404)
        row.current, row.at = self.to, _micros_after(db, owner, project_id, now, row.at)
        db.flush()


def _mark(db, owner, project_id, row, now):
    """The view goes, its mark stays (``current`` '', no versions, no results) with a later time."""
    db.query(ProjectTableResult).filter_by(owner=owner, project_id=project_id, view_id=row.id).delete()
    db.query(ProjectTableViewVersion).filter_by(owner=owner, project_id=project_id, view_id=row.id).delete()
    row.current, row.at = '', _micros_after(db, owner, project_id, now, row.at)


class Pin:
    """„Auf die Pinnwand“ / „Von der Pinnwand nehmen“ for a view kept already (the list of all views, „Kachel
    hinzufügen“): only its tile on the board changes; the view stays as it is. With ``old_place`` the tile goes back
    to where it stood („Rückgängig“ after „Von der Pinnwand nehmen“)."""

    def __init__(self, owner, project_id, identity, on, known, old_place=False):
        self.owner, self.project_id, self.id, self.on, self.known = owner, project_id, identity, on, known
        self.old_place = old_place

    def apply(self, db, now):
        from myai import project_board

        project = _project(db, self.owner, self.project_id)
        row = db.get(ProjectTableView, (self.owner, self.project_id, self.id))
        if row is None or not row.current:
            raise TableError(GONE, 404)
        if not row.tile or self.known is None:
            raise TableError('Diese Ansicht hat keine Kachel.', 409)
        if self.on:
            _board(project_board.pin, project, self.known(project), row.tile, self.old_place)
        else:
            _board(project_board.unpin, project, self.known(project), row.tile)
        db.flush()


class Drop:
    """„Löschen“: the view goes on every device (its tile off the board); it stays as a mark (see the module)."""

    def __init__(self, owner, project_id, identity, expected, known):
        self.owner, self.project_id, self.id, self.expected, self.known = owner, project_id, identity, expected, known

    def apply(self, db, now):
        from myai import project_board

        project = _project(db, self.owner, self.project_id)
        row = db.get(ProjectTableView, (self.owner, self.project_id, self.id))
        if row is None or not row.current:
            raise TableError(GONE, 404)
        if row.current != self.expected:
            raise TableError(MOVED, 409)
        if row.tile and self.known is not None:
            _board(project_board.unpin, project, self.known(project), row.tile)
        _mark(db, self.owner, self.project_id, row, now)
        db.flush()
