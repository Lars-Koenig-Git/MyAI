"""The pinboard of a project or Vorhaben (Umbaupaket 13c): which tiles it shows, in which order.

The tiles belong to the project, not to a device: they are stored with its arrangement (myai.project_workspace, key
``board``), travel with it in the device sync (protocol 45) and in the backup, and are joined tile by tile. Two
devices that each pin a tile end with both; a removed tile stays as an entry that is off, so that no other device
brings it back.

Each tile has its own id: the kind (``chats``, ``package:<add-on>:<kind>``) and, for a kind an add-on allows more
than once (``multiple`` in its ``tiles``), ``~`` and eight hex digits. MyAI's own kinds and every other kind are
pinned at most once, under the kind itself, so that two devices pinning the same one end with one tile.

What may be pinned (``kinds``) depends on the project: MyAI's own kinds everywhere (also ``tabelle``, a table view); in a Vorhaben the kinds of its
own add-on (the same rule as myaiExtensions.extensionsFor).
A stored tile of a kind not here (an add-on removed or not installed on this device) is kept and not shown.

While nothing is stored the board shows default tiles: in a normal project MyAI's first four kinds; in a Vorhaben the add-on's
default tiles first (if it has any), then the chats; its tools (``tool`` in its tiles) wait under „Werkzeug hinzufügen“ until the
person picks them, and so do files, calendar and to-dos. The first change stores these
with the time 1, earlier than any real change: a device that stored them later never brings back a tile another
device removed. A board once stored keeps its order; new defaults never change it.

Click and chat change the board through ``change`` only; ``undo`` reverses a logged change while the tile is still
as that change left it (myai.action_log).
"""

from __future__ import annotations

from dataclasses import dataclass
import secrets

from fastapi import HTTPException

from myai import project_workspace as shelf

FIXED = {
    'chats': 'Chats',
    'files': 'Dateien',
    'calendar': 'Kalender',
    'tasks': 'To-dos',
    'mail': 'Mails',
    'note': 'Notiz',
}
TABLE_VIEW = 'tabelle'  # the tile of a table view kept in any project (myai.tables.views)
FIRST = ('chats', 'files', 'calendar', 'tasks')
FIRST_IN_AREA = ('chats',)  # after the add-on's own default tiles; files wait under „Werkzeug hinzufügen“
MAX_TILES = 30  # tiles shown at one time
SPACING = 2**20  # between two positions given anew
FIRST_AT = 1  # the time of the default tiles when they are first stored
OPS = ('add', 'move', 'remove', 'restore', 'adopt')


@dataclass(frozen=True)
class Kind:
    name: str
    multiple: bool = False
    default: bool = False
    views: bool = False  # 14c: a tile of a view the person kept, pinned only with it (``pin``)


def kinds(project, listings=()):
    """What can be pinned in this project, ``{kind: Kind}`` in the order of the menu „Kachel hinzufügen“.

    ``listings`` are the person's add-ons as MyAI lists them (Extensions.listings).
    """
    found = {kind: Kind(name) for kind, name in FIXED.items()}
    found[TABLE_VIEW] = Kind('Tabelle', True, False, True)
    area = getattr(project, 'package_id', None)
    for item in listings:
        if item['id'] != area:
            continue
        for tile in item['tiles']:
            found[f"package:{item['id']}:{tile['id']}"] = Kind(
                tile['name'], bool(tile.get('multiple')), bool(tile.get('default'))
            )
    return found


def kind_of(tile):
    return tile.split('~', 1)[0]


def _defaults(project, known):
    own = [kind for kind, value in known.items() if value.default]
    if getattr(project, 'package_id', None):
        return own + [kind for kind in FIRST_IN_AREA if kind in known]
    return [kind for kind in FIRST if kind in known]


def _order(entries, known):
    """The ids of the tiles shown, in their order."""
    shown = [key for key, entry in entries.items() if entry['on'] and kind_of(key) in known]
    return sorted(shown, key=lambda key: (entries[key]['pos'], key))


def _stored(project, known):
    """The stored entries, or the default ones (time 1) while there are none."""
    entries = shelf.board(project)
    if entries is not None:
        return {key: dict(entry) for key, entry in entries.items()}, True
    defaults = {
        kind: {'on': True, 'pos': (index + 1) * SPACING, 'at': FIRST_AT}
        for index, kind in enumerate(_defaults(project, known))
    }
    return defaults, False


OFFERED_VIEWS = 5  # Paket 15: kept views off the board offered under „Kachel hinzufügen“, newest first
ALL_VIEWS = 'Alle Ansichten …'


def kept_views(db, owner, project):
    """The views kept in the project (``myai.tables.views``), newest first: ``[{tile, titel, datei}]``."""
    from myai.tables import sync, views

    if not sync.has_tables(db):
        return []
    return [
        {'tile': item['tile'], 'titel': item['titel'], 'datei': item['quelle']['name']}
        for item in views.listing(db, owner, project.id)
        if item['tile']
    ]


def shown(project, known, views=()):
    """``{'tiles': [{id, kind, name, view}], 'addable': [{kind, name, multiple}], 'stored'}`` as the page and chat
    see it. With the project's kept ``views`` (``kept_views``) the addable ones also name the newest five not on the
    board (``tile``, ``detail``: its file) and, while there are any, ``all`` („Alle Ansichten …“)."""
    entries, stored = _stored(project, known)
    order = _order(entries, known)
    tiles = [
        {'id': key, 'kind': kind_of(key), 'name': known[kind_of(key)].name, 'view': known[kind_of(key)].views}
        for key in order
    ]
    taken = {kind_of(key) for key in order}
    addable = []
    if len(order) < MAX_TILES:
        addable = [
            {'kind': kind, 'name': value.name, 'multiple': value.multiple}
            for kind, value in known.items()
            if not value.views and (value.multiple or kind not in taken)
        ]
        mine = [item for item in views if kind_of(item['tile']) in known and known[kind_of(item['tile'])].views]
        addable += [
            {
                'kind': kind_of(item['tile']),
                'tile': item['tile'],
                'name': item['titel'],
                'detail': item['datei'],
                'multiple': False,
            }  # fmt: skip
            for item in [item for item in mine if item['tile'] not in order][:OFFERED_VIEWS]
        ]
        if mine:
            addable.append({'kind': kind_of(mine[0]['tile']), 'all': True, 'name': ALL_VIEWS, 'multiple': False})
    return {'tiles': tiles, 'addable': addable, 'stored': stored}


def _refuse(status, text):
    raise HTTPException(status, text)


def _place(entries, order, tile, index):
    """Put ``tile`` (shown or not) at ``index`` among the tiles shown; gives new positions where there is no room."""
    others = [key for key in order if key != tile]
    index = max(0, min(index, len(others)))
    before = entries[others[index - 1]]['pos'] if index else None
    after = entries[others[index]]['pos'] if index < len(others) else None
    if after is None:
        pos = SPACING if before is None else before + SPACING
    elif before is None:
        pos = after - SPACING if after >= SPACING else (after // 2 if after else None)
        pos = None if pos is not None and pos >= after else pos
    else:
        pos = (before + after) // 2 if after - before >= 2 else None
    entry = entries.get(tile)
    if pos is not None and pos <= shelf.MAX_POS:
        entries[tile] = {'on': True, 'pos': pos, 'at': shelf.later(entry)}
        return
    # No room left between the two: every tile shown gets a new place, in the wanted order.
    others.insert(index, tile)
    for number, key in enumerate(others):
        old = entries.get(key)
        wanted = (number + 1) * SPACING
        if key == tile or old['pos'] != wanted:
            entries[key] = {'on': True, 'pos': wanted, 'at': shelf.later(old)}


def _known_tile(entries, known, tile):
    if not isinstance(tile, str) or not shelf.TILE_RE.fullmatch(tile) or kind_of(tile) not in known:
        _refuse(404, 'Diese Kachel gibt es hier nicht.')
    return entries.get(tile)


def change(project, known, op, *, tile=None, kind=None, index=None, order=None, since=None, views=()):
    """One change of the board, by click or chat; the caller holds the write lock and commits. ``add`` with the
    ``tile`` of a kept view (one of ``views``, see ``shown``) puts that view's tile back on the board.

    Returns what ``shown`` returns, with ``tile`` (the tile changed), ``index`` (its place among the tiles shown
    before a removal, after any other change) and ``before`` / ``after`` (its stored entry, None when new) for
    „Rückgängig“.
    """
    if op not in OPS:
        _refuse(422, 'Diese Änderung gibt es nicht.')
    if index is not None and (type(index) is not int or index < 0):
        _refuse(422, 'Ungültige Stelle.')
    entries, stored = _stored(project, known)
    current = _order(entries, known)
    if op == 'adopt':
        # The order this device kept before 13c (myaiProjectBoard.js), taken over once while nothing is stored.
        if stored:
            return {**shown(project, known, views), 'tile': None, 'index': None, 'before': None, 'after': None}
        if not isinstance(order, list) or len(order) > 2 * MAX_TILES:
            _refuse(422, 'Ungültige Anordnung.')
        wanted = [
            item
            for item in dict.fromkeys(order)
            if isinstance(item, str) and shelf.KIND_RE.fullmatch(item) and item in known
        ][:MAX_TILES]
        entries = {
            key: {'on': False, 'pos': entry['pos'], 'at': shelf.later(entry)}
            for key, entry in entries.items()
            if key not in wanted
        }
        for number, item in enumerate(wanted):
            entries[item] = {'on': True, 'pos': (number + 1) * SPACING, 'at': shelf.later()}
        shelf.keep_board(project, entries)
        return {**shown(project, known, views), 'tile': None, 'index': None, 'before': None, 'after': None}
    if op == 'add':
        if not isinstance(kind, str) or not shelf.KIND_RE.fullmatch(kind) or kind not in known:
            _refuse(404, 'Diese Kachel gibt es hier nicht.')
        if known[kind].views and (tile is None or kind_of(tile) != kind):
            _refuse(404, 'Diese Kachel gibt es hier nicht.')
        if len(current) >= MAX_TILES:
            _refuse(409, f'Eine Pinnwand hat höchstens {MAX_TILES} Kacheln.')
        if known[kind].views:
            if tile not in {item['tile'] for item in views}:
                _refuse(404, 'Diese Ansicht gibt es nicht mehr.')
            if tile in current:
                _refuse(409, 'Diese Ansicht ist schon auf der Pinnwand.')
        elif known[kind].multiple:
            tile = f'{kind}~{secrets.token_hex(4)}'
            while tile in entries:
                tile = f'{kind}~{secrets.token_hex(4)}'
        elif any(kind_of(key) == kind for key in current):
            _refuse(409, f'„{known[kind].name}“ ist schon auf der Pinnwand.')
        else:
            tile = kind
        before = entries.get(tile)
        _place(entries, current, tile, len(current) if index is None else index)
    else:
        before = _known_tile(entries, known, tile)
        if op == 'restore':
            if before is None or before['on']:
                _refuse(409, 'Diese Kachel ist schon wieder da.')
            if since is not None and before['at'] != since:
                _refuse(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')
            if len(current) >= MAX_TILES:
                _refuse(409, f'Eine Pinnwand hat höchstens {MAX_TILES} Kacheln.')
            _place(entries, current, tile, len(current) if index is None else index)
        elif before is None or not before['on']:
            _refuse(404, 'Diese Kachel ist nicht mehr auf der Pinnwand.')
        elif op == 'remove':
            index = current.index(tile)
            entries[tile] = {'on': False, 'pos': before['pos'], 'at': shelf.later(before)}
        else:
            if index is None:
                _refuse(422, 'Ungültige Stelle.')
            _place(entries, current, tile, index)
    shelf.keep_board(project, entries)
    after = shelf.board(project)[tile]
    if op != 'remove':
        index = _order(shelf.board(project), known).index(tile)
    return {
        **shown(project, known, views),
        'tile': tile,
        'index': index,
        'before': None if before is None else dict(before),
        'after': dict(after),
    }


def pin(project, known, tile, old_place=False):
    """14c: the tile of a view the person kept, at the end of the board (``myai.tables.views``); nothing when it is
    there already. With ``old_place`` a tile taken off the board before goes back to where it stood („Rückgängig“ after
    „Von der Pinnwand nehmen“, the place ``remove`` and ``restore`` use too). The caller holds the write lock and
    commits. True when it pinned it now."""
    entries, _stored_ = _stored(project, known)
    current = _order(entries, known)
    if tile in current:
        return False
    if len(current) >= MAX_TILES:
        _refuse(409, f'Eine Pinnwand hat höchstens {MAX_TILES} Kacheln.')
    index = len(current)
    if old_place and tile in entries:
        index = sum(entries[key]['pos'] < entries[tile]['pos'] for key in current)
    _place(entries, current, tile, index)
    shelf.keep_board(project, entries)
    return True


def unpin(project, known, tile):
    """14c: a view's tile off the board, when the view is taken back as a whole."""
    entries, _stored_ = _stored(project, known)
    entry = entries.get(tile)
    if entry is None or not entry['on']:
        return
    entries[tile] = {'on': False, 'pos': entry['pos'], 'at': shelf.later(entry)}
    shelf.keep_board(project, entries)


def undo(project, known, tile, expected, wanted):
    """Reverse a logged change of one tile while it is still as that change left it (``expected``, its entry then).

    ``wanted`` is ``{'on': bool, 'index': int | None}``: the tile off again, or on at that place.
    """
    entries = shelf.board(project)
    if not isinstance(tile, str) or entries is None or entries.get(tile) != expected:
        _refuse(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')
    if not wanted.get('on'):
        return change(project, known, 'remove', tile=tile)
    index = wanted.get('index') or 0
    if expected['on']:
        return change(project, known, 'move', tile=tile, index=index)
    return change(project, known, 'restore', tile=tile, index=index)


def listings(store, owner):
    """The person's add-ons as the page lists them (``store``: app.state.packages), or none without add-ons."""
    from myai.app.packages.format import PackageError

    if not store or not getattr(store, 'offers', None):
        return []
    try:
        return store.extensions.listings(owner)
    except PackageError:  # no person (anonymous mode): no add-ons, MyAI's own tiles only
        return []


# ---------------------------------------------------------------- The project chat (project_action)

TARGET = 'myai:pinnwand'
_ACTIONS = {'hinzufuegen': 'add', 'verschieben': 'move', 'entfernen': 'remove'}
_DONE = {'add': 'hinzugefügt', 'move': 'verschoben', 'remove': 'entfernt'}


def chat_label(project, known):
    """What the chat model learns of the board: the tiles shown, what can be added, and the input."""
    board = shown(project, known)
    tiles = ', '.join(f"{number}. {tile['name']} ({tile['id']})" for number, tile in enumerate(board['tiles'], 1))
    # A tool of an add-on has a long kind; its name names it just as well when adding.
    addable = (
        ', '.join(
            item['name'] + ('' if item['kind'].startswith('package:') else f" ({item['kind']})")
            for item in board['addable']
        )
        or 'nichts'
    )
    return (
        f'{TARGET} – Pinnwand dieses Projekts: eine Kachel hinzufügen, verschieben oder entfernen. '
        f'Jetzt: {tiles or "leer"}. Hinzufügen lässt sich: {addable}. '
        'Eingabe: {"aktion":"hinzufuegen"|"verschieben"|"entfernen","kachel":"<Kennung oder Art in Klammern, sonst der Name>",'
        f'"stelle":<1 = vorn, höchstens {MAX_TILES}>}}; „stelle“ braucht nur verschieben.'
    )


def _chosen(board, wanted, *, adding):
    """The tile (or for adding the kind) ``wanted`` names: its id, its kind or its name, when that is clear."""
    if adding:
        found = [item['kind'] for item in board['addable'] if wanted in (item['kind'], item['name'])]
        found = found or [item['kind'] for item in board['addable'] if item['name'].casefold() == wanted.casefold()]
    else:
        found = [tile['id'] for tile in board['tiles'] if wanted == tile['id']]
        found = found or [tile['id'] for tile in board['tiles'] if wanted in (tile['kind'], tile['name'])]
        found = found or [tile['id'] for tile in board['tiles'] if tile['name'].casefold() == wanted.casefold()]
    if len(found) != 1:
        _refuse(
            404 if not found else 409,
            'Diese Kachel ist nicht eindeutig.' if found else 'Diese Kachel gibt es hier nicht.',
        )
    return found[0]


def chat_change(owner, project_id, store, given):
    """One change by the project chat, through ``change`` like a click, logged with „Rückgängig“.

    Returns ``(the tiles' names in order, line for the chat card or None)``; HTTPException when refused.
    """
    from myai import action_log
    from myai.base import database

    if (
        not isinstance(given, dict)
        or not set(given) <= {'aktion', 'kachel', 'stelle'}
        or given.get('aktion') not in _ACTIONS
        or not isinstance(given.get('kachel'), str)
        or not 0 < len(given['kachel']) <= 120
        or ('stelle' in given and (type(given['stelle']) is not int or not 1 <= given['stelle'] <= MAX_TILES))
    ):
        _refuse(422, 'Die Angaben passen nicht zur Pinnwand.')
    op = _ACTIONS[given['aktion']]
    index = given['stelle'] - 1 if 'stelle' in given else None
    if op == 'move' and index is None:
        _refuse(422, 'Zum Verschieben fehlt die Stelle.')
    found = listings(store, owner)
    with database.SessionLocal.begin() as db:
        if db.bind.dialect.name == 'sqlite':
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        project = db.query(database.Project).filter_by(id=project_id, owner=owner).one_or_none()
        if project is None:
            _refuse(404, 'Projekt nicht gefunden.')
        known = kinds(project, found)
        board = shown(project, known)
        target = _chosen(board, given['kachel'], adding=op == 'add')
        old_index = None
        if op == 'add':
            result = change(project, known, 'add', kind=target, index=index)
        else:
            old_index = [tile['id'] for tile in board['tiles']].index(target)
            result = change(project, known, op, tile=target, index=index)
    tile = result['tile']
    name = known[kind_of(tile)].name
    summary = f'Kachel „{name}“ {_DONE[op]}'
    before = {'project_id': project_id, 'tile': tile, 'entry': result['before'], 'index': old_index}
    after = {'project_id': project_id, 'tile': tile, 'entry': result['after'], 'index': result['index']}
    entry, _line = action_log.logged(
        owner, action_log.BOARD, f'pinnwand:{op}', summary, before=before, after=after, item_id=project_id
    )
    return [item['name'] for item in result['tiles']], action_log.chat_log(entry, summary, project_id)


def undo_logged(owner, store, expected, wanted):
    """„Rückgängig“ of a change the chat made (myai.action_log): only while the tile is as that change left it."""
    from myai.base import database

    if not isinstance(expected, dict) or not isinstance(wanted, dict) or expected.get('tile') != wanted.get('tile'):
        _refuse(409, 'Seitdem geändert; MyAI überschreibt das nicht. Bitte selbst anpassen.')
    found = listings(store, owner)
    with database.SessionLocal.begin() as db:
        if db.bind.dialect.name == 'sqlite':
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        project = db.query(database.Project).filter_by(id=expected.get('project_id'), owner=owner).one_or_none()
        if project is None:
            _refuse(409, 'Dieses Projekt gibt es nicht mehr.')
        back = wanted.get('entry')
        undo(
            project,
            kinds(project, found),
            expected['tile'],
            expected.get('entry'),
            {'on': bool(back and back['on']), 'index': wanted.get('index')},
        )
