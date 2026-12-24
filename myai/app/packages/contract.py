"""What an add-on may register. MyAI checks every field.

Version 2 (``'contract': 2``) is a real area with several kinds of tiles and named commands on JSON values::

    {
        'contract': 2,
        'area': {'name': 'Ideen', 'icon': 'web/icon.svg'},
        'tiles': [{'id': 'zaehler', 'name': 'Zähler', 'tool': 'Zählt weiter.'}, ...],  # 1 to 16
        'commands': [                                                    # 1 to 40
            {'id': 'zaehlen', 'name': 'Weiterzählen', 'description': 'Was der Befehl tut, für den Chat.',
             'input': {...}, 'output': {...}, 'run': run, 'undo': True},
        ],
        'connections': ['Besucherstatistik'],                            # optional, up to 8
        'chat_hint': 'Bei einer neuen Idee nach dem Thema fragen.',       # optional, up to 1000 characters
        'tables': True,                                                  # optional: reads tables the person opens
        'not_copied': ['w-'],                                            # optional, up to 24 beginnings of keys
        'runs': [{...}],                                                 # optional: runs of its own (see below)
        'sources': [{...}],                                              # optional: the catalog „Datenquellen“ (1 to 24 entries)
        'web': 'web/start.js',                                           # optional start module
    }

A kind of tile may add ``'tool': 'one sentence'`` (up to 120 characters, plain words): the tile is then a tool the person
picks under „Was brauchst du?“ in a new Vorhaben and under „Werkzeug hinzufügen“ on its board (``myai/web/js/myaiToolPicker.js``),
and the sentence says what it is for. It may add ``'default': True`` (on the board of a new Vorhaben) and ``'multiple': True`` (the person may
pin it more than once; each tile has its own id, which the page part gets as ``tile`` when it draws, so that two such
tiles can show different values). MyAI's own kinds and all others are pinned at most once (myai.project_board).

A command with ``'chat': False`` is only for the add-on's own page: the chat and its model never get it.

With ``tables`` the person may open CSV and Excel files of a Vorhaben as tables for the add-on (14a): MyAI reads
and prepares the file and gives the add-on only a short-lived access key per table. ``data.tables()`` lists the
tables opened in the Vorhaben (``{'access', 'name', 'sheet', 'sheet_key', 'revision', 'version', 'versions',
'opened', 'replaced', 'earlier', 'changed'}``; ``earlier`` of a replaced one is how it names itself when opened,
``{'title', 'line'}``, else None; ``revision`` and ``sheet_key`` name a table for good, the access key only for now),
``data.table(access)`` gives one of them (``extensions.TableUse``): ``describe()``, ``count()``, ``reading(plan)``
(how MyAI understands the table under the add-on's roles, 14a A2), then ``rows(start, stop, chars)``,
``rows_of(kinds, start, limit, chars)`` (rows of some kinds in the order of the file),
``window(auswahl, ordnung, anker, richtung, bei, ende, limit, chars)`` (rows of a checked selection in an order, in
windows from an anchor, 14b; ``myai.tables.query``), ``overview(auswahl)`` and ``groups(auswahl, nach)`` (counts,
sums, coverage and groups of a selection, 14c), ``summary(col)`` (one column over all bookings,
``myai.tables.summary``), ``cell(pos, column)``, ``versions()`` and
``changed(plan, wanted)``; never a path, never a query of its own. Each command says what it may do with tables: ``'tables': 'read'`` or
``'tables': 'change'`` (also ``keep(body, expected)`` and ``point(id, expected)``: the person's own reading, stored
with the command's other changes). Without it a command sees no table. ``change`` is only for the page
(``'chat': False``): the chat reads, it never decides how a file is read.

14c: with ``'tables': 'views'`` (page and chat; ``change`` includes it) a command may also keep views of a table
(``myai.tables.views``): ``table.keep_view(parts, result, auftrag)`` („Auf die Pinnwand“: ``parts`` are
``{'auswahl', 'rechnung', 'darstellung', 'titel'}``, MyAI adds the table and its reading; the view's tile goes on the
pinboard), ``data.change_view(id, expected, parts, result, table=None)`` („Änderung behalten“, 409 when the view
changed meanwhile) and ``data.view_back(id, expected, to)`` („Rückgängig“; ``to`` None takes the view back with its
tile). Every command with tables reads them: ``data.views()`` and ``data.view(id, revision=None)``. A result is the
add-on's plain JSON (``{'v': 1, …}``, at most 16 KB) with every text finished, so that a device without the file shows
it. A view's tile is MyAI's own kind ``tabelle`` (``myai.project_board``), in every project; tables are a function
of MyAI itself (``myai.tables.lauf``), the add-on only uses the same parts and may extend how a table is read:
``'reading'`` (optional) adds to the core reading plan (``myai.tables.befehle.deutung.ZUSATZ_FELDER``: roles, words,
formats, units, ways to calculate), checked by ``deutung.pruefen`` when the add-on is installed.
16b: with ``tables`` a command may ask ``data.bild_da(upload)``: whether an upload is a picture among the Vorhaben's own
files (a page keeps a picture there with ``host.storeImage``); the add-on stores only the id of such a picture.
Every command, with or without tables, may calculate with ``data.rechnen`` (``myai.tables.rechnen``: the fixed
ways to calculate, exact, a value or a reason).

The optional ``chat_hint`` guides the chat only in this area's authorized Vorhaben. The page module receives
the host defined in ``myai/web/js/myaiExtensions.js`` (``hostFor``, ``packagePart``). It registers the area,
start, view and tile renderers there. Both the page and the chat call the same named commands. A chat command may
answer with ``seite: {knopf, zustand}`` (a label up to 40 characters and a JSON object up to 4 KiB, 14c): the
model never sees it; MyAI shows the label as a button under the answer, and a click hands ``zustand`` to the
page's ``host.fromChat`` handler and opens the package's tab in that Vorhaben.

``input`` and ``output`` describe bounded JSON (``schema``, 16 KiB each, up to 1000 items per list). Input is
always an object. ``run(data, input) -> output`` uses ``extensions.Values`` for the open project's values.
``get`` and ``set`` access up to 4000 keys of 4096 bytes per value, with up to 100 keys changed per command.
``changed_at(*keys)`` gives the last change for a tile. ``conflict()`` refuses stale input with status 409.
``projects()`` lists this person's Vorhaben in this area. A command may also make up to ten changes through
``add_project(name)`` and ``rename_project(id, name)``. Deletion requires the person's confirmation on the page.
MyAI commits changes only after validating output and rechecking the permission and data state.

The optional command flag ``undo`` defaults to false. When true, the chat can undo changes to values through
the action log, provided the command made no project changes. A page offers its own undo through ``host.notify``
and must check the expected state before reversing a change.

File names (``icon``, ``web``) point into the add-on's own ``web/`` folder. Every file there must be JS, CSS,
SVG, JSON or PNG with a name of letters, digits, ``.``, ``_`` and ``-`` (``WEB_NAME``).

``not_copied`` names the values „Kopie anlegen …“ leaves behind, by how their keys begin (``myai.project_copy``): what
was measured or checked in one Vorhaben and would count wrongly in its copy. All other values go along.

``runs`` are runs of the add-on that MyAI supervises (``myai.package_runs``): each names ``id``, ``command`` (one of
the add-on's commands with ``'chat': False``, the only way the run stores) and ``steps``, a dict of names to
``{'run': async fn(run, input), 'input': schema, 'alone', 'keeps', 'stays', 'project', 'offline'}``. The page calls a step with
``host.runStep(projectId, run, step, input)``; the chat never does. ``run`` (``package_runs.Run``) gives the step the
command, the progress line and „Abbrechen“; a step with ``alone`` is the long run (one at a time per Vorhaben, ended by
„Abbrechen“, a lost connection, a withdrawn permission, an update or removal, after ``seconds``, only with the web switch
on unless ``offline``; ``keeps``: what is done stays; ``stays``: it goes on when the page is closed), ``project: False`` needs
no Vorhaben. ``stand`` and ``abbrechen`` are MyAI's own, ``tick`` is called by the schedule only.
``shares``: another run whose slot it takes (one at a time with it, seen and stopped through it); ``seconds``, ``again``,
``late`` and ``cancelled`` are then that run's unless it names its own.
``schedule`` (``{'key', 'title', 'how', 'page', 'done', 'rhythms', 'switch', 'paid'}``) calls the step ``tick`` by itself every day
or week where the value ``key`` says so, and shows a line under „Automationen“ with the add-on's words.

``sources`` names the data sources the add-on can use (``app.packages.sources``: topic, name, what it delivers, cost, and how the
data comes in: a file the person uploads, a key typed in the catalog, or an access that lives in the normal settings). They are
pure data; MyAI draws the catalog itself. A key never reaches the add-on: ``Values.zugang(service)`` only says ``'verbunden'`` or
``'fehlt'`` for a service its ``sources`` name.

The optional data_version (positive integer, default 1) identifies the format of stored values.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import logging
import re
from types import MappingProxyType
from typing import Any
import unicodedata

from myai import package_runs
from myai.tables.befehle import deutung

from . import data, schema, sources
from .code import ENTRY, Code
from .format import _validate_name

logger = logging.getLogger(__name__)
_MAX_CHAT_HINT = 1000
_MAX_TOOL = 120
_REFUSED_HINT_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})
_REQUIRED = frozenset({'contract', 'area', 'tiles', 'commands'})
_OPTIONAL = {
    'data_version',
    'connections',
    'web',
    'chat_hint',
    'tables',
    'reading',
    'not_copied',
    'runs',
    'sources',
}
WEB = 'web/'
# What MyAI serves from an add-on's web folder, and as what.
WEB_TYPES = MappingProxyType(
    {
        '.js': 'text/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8',
        '.svg': 'image/svg+xml',
        '.json': 'application/json',
        '.png': 'image/png',
    }
)


# File names below web/ that MyAI serves: the characters the access check lets through (myai.app.boundary).
WEB_NAME = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}(/[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}){0,7}', re.ASCII)


def web_type(path):
    """The content type of a file in the web folder, or None when MyAI does not serve it."""
    if not path.startswith(WEB) or not WEB_NAME.fullmatch(path[len(WEB) :]):
        return None
    for suffix, kind in WEB_TYPES.items():
        if path.endswith(suffix) and len(path) > len(WEB) + len(suffix):
            return kind
    return None


@dataclass(frozen=True)
class Command:
    id: str
    name: str
    description: str
    input: dict
    output: dict
    run: Callable[[Any, Any], Any]
    undo: bool = False
    chat: bool = True
    tables: str | None = None  # None, 'read', 'views' or 'change' (only with the registration's ``tables``)


@dataclass(frozen=True)
class Registration:
    area: str
    icon: str
    tiles: tuple[tuple[str, str], ...]
    commands: MappingProxyType
    connections: tuple[str, ...] = ()
    web: str | None = None
    default_tiles: tuple[str, ...] = ()
    multiple_tiles: tuple[str, ...] = ()
    tools: MappingProxyType = MappingProxyType({})  # kind of tile -> the sentence of a tool the person picks
    chat_hint: str | None = None
    tables: bool = False
    reading: dict = field(default_factory=dict)  # what the add-on adds to the core reading plan
    data_version: int = 1
    not_copied: tuple[str, ...] = ()  # beginnings of the keys a copy of the Vorhaben leaves behind
    runs: MappingProxyType = MappingProxyType({})  # name -> ``package_runs.Spec``
    sources: tuple = ()  # the entries of the catalog „Datenquellen“ (``app.packages.sources``)
    service: dict | None = None  # for a service package (``art: 'dienst'``): registers in ``myai.data_services``
    code: Code | None = None


def _data_version(raw):
    version = raw.get('data_version', 1)
    if type(version) is not int or not 1 <= version <= data.MAX_DATA_VERSION:
        raise ValueError('data_version')
    return version


def _named_list(raw, lowest, highest, what):
    if type(raw) not in (list, tuple) or not lowest <= len(raw) <= highest:
        raise ValueError(what)
    return raw


def _web_file(path, files, suffix):
    if type(path) is not str or not path.endswith(suffix) or web_type(path) is None or path not in files:
        raise ValueError('web')
    return path


def _validate_hint(raw):
    if type(raw) is not str:
        raise ValueError('chat_hint')
    text = raw.strip()
    if not 0 < len(text) <= _MAX_CHAT_HINT:
        raise ValueError('chat_hint')
    if any(char != '\n' and unicodedata.category(char) in _REFUSED_HINT_CATEGORIES for char in text):
        raise ValueError('chat_hint')
    return text


def _service(raw):
    if (
        type(raw) is not dict
        or not {'id', 'name', 'base_url', 'check'}
        <= raw.keys()
        <= {'id', 'name', 'base_url', 'check', 'description', 'fields', 'limit', 'adapter'}
        or type(raw['id']) is not str
        or not data.KEY_RE.fullmatch(raw['id'])
        or type(raw['base_url']) is not str
        or not raw['base_url'].startswith('https://')
        or not callable(raw['check'])
        or type(raw.get('limit', False)) is not bool
    ):
        raise ValueError('service')
    fields = raw.get('fields', ())
    if type(fields) not in (list, tuple) or len(fields) > 4:
        raise ValueError('service')
    clean_fields = []
    for item in fields:
        if (
            type(item) not in (list, tuple)
            or len(item) != 3
            or type(item[0]) is not str
            or not data.KEY_RE.fullmatch(item[0])
            or type(item[2]) is not bool
        ):
            raise ValueError('service')
        clean_fields.append((item[0], _validate_name(item[1]), item[2]))
    description = raw.get('description', '')
    if description != '':
        description = _validate_hint(description)
    return {
        'id': raw['id'],
        'name': _validate_name(raw['name']),
        'base_url': raw['base_url'].rstrip('/'),
        'check': raw['check'],
        'description': description,
        'fields': tuple(clean_fields),
        'limit': raw.get('limit', False),
        'adapter': raw.get('adapter'),
    }


def registration(raw, files, *, art=None):
    if type(raw) is not dict or type(raw.get('contract')) is not int or raw.get('contract') != 2:
        raise ValueError('register()')
    if art is not None and (art == 'dienst') != ('service' in raw):
        raise ValueError('art')
    if 'service' in raw:
        if raw.keys() != {'contract', 'service'} or any(path.startswith(WEB) for path in files):
            raise ValueError('service')
        return Registration(
            area='',
            icon='',
            tiles=(),
            commands=MappingProxyType({}),
            service=_service(raw['service']),
        )
    if not _REQUIRED <= raw.keys() <= _REQUIRED | _OPTIONAL:
        raise ValueError('register()')
    # Every file of the page part is one MyAI serves; a name or kind it would refuse makes the add-on unusable.
    if any(path.startswith(WEB) and web_type(path) is None for path in files):
        raise ValueError('web')
    area = raw['area']
    if type(area) is not dict or area.keys() != {'name', 'icon'}:
        raise ValueError('area')
    tiles = []
    default_tiles = []
    multiple_tiles = []
    tools = {}
    for item in _named_list(raw['tiles'], 1, 16, 'tiles'):
        if (
            type(item) is not dict
            or not {'id', 'name'} <= item.keys() <= {'id', 'name', 'default', 'multiple', 'tool'}
            or not data.KEY_RE.fullmatch(item['id'])
            or type(item.get('default', False)) is not bool
            or type(item.get('multiple', False)) is not bool
            or ('tool' in item and (type(item['tool']) is not str or not 0 < len(item['tool'].strip()) <= _MAX_TOOL))
        ):
            raise ValueError('tiles')
        tiles.append((item['id'], _validate_name(item['name'])))
        if 'tool' in item:
            tools[item['id']] = _validate_hint(item['tool'])
        if item.get('default'):
            default_tiles.append(item['id'])
        if item.get('multiple'):
            multiple_tiles.append(item['id'])
    commands = {}
    for item in _named_list(raw['commands'], 1, 40, 'commands'):
        if (
            type(item) is not dict
            or not {'id', 'name', 'description', 'input', 'output', 'run'}
            <= item.keys()
            <= {'id', 'name', 'description', 'input', 'output', 'run', 'undo', 'chat', 'tables'}
            or not data.KEY_RE.fullmatch(item['id'])
            or not callable(item['run'])
            or type(item['description']) is not str
            or not 0 < len(item['description']) <= 500
            or type(item.get('undo', False)) is not bool
            or type(item.get('chat', True)) is not bool
        ):
            raise ValueError('commands')
        right = item.get('tables')
        if right not in (None, 'read', 'views', 'change') or (right and raw.get('tables') is not True):
            raise ValueError('tables')
        if right == 'change' and item.get('chat', True):
            raise ValueError('tables')  # only the person on the page decides how a file is read
        given = schema.checked(item['input'])
        if given['type'] != 'object':
            raise ValueError('input')
        commands[item['id']] = Command(
            item['id'],
            _validate_name(item['name']),
            item['description'],
            given,
            schema.checked(item['output']),
            item['run'],
            undo=item.get('undo', False),
            chat=item.get('chat', True),
            tables=right,
        )
    connections = _named_list(raw.get('connections', []), 0, 8, 'connections')
    if len(dict(tiles)) != len(tiles) or len(commands) != len(raw['commands']):
        raise ValueError('ids')
    not_copied = _named_list(raw.get('not_copied', []), 0, 24, 'not_copied')
    if any(type(start) is not str or not data.KEY_RE.fullmatch(start) for start in not_copied):
        raise ValueError('not_copied')
    runs = package_runs.specs(raw['runs'], commands, data.KEY_RE) if 'runs' in raw else MappingProxyType({})
    catalog = sources.validate(raw['sources']) if 'sources' in raw else ()
    web = raw.get('web')
    hint = _validate_hint(raw['chat_hint']) if 'chat_hint' in raw else None
    if type(raw.get('tables', False)) is not bool:
        raise ValueError('tables')
    reading = raw.get('reading', {})
    if reading and raw.get('tables') is not True:
        raise ValueError('reading')
    try:
        reading = deutung.pruefen(reading)
    except ValueError:
        raise ValueError('reading') from None
    return Registration(
        area=_validate_name(area['name']),
        icon=_web_file(area['icon'], files, '.svg'),
        tiles=tuple(tiles),
        commands=MappingProxyType(commands),
        connections=tuple(_validate_name(name) for name in connections),
        web=None if web is None else _web_file(web, files, '.js'),
        default_tiles=tuple(default_tiles),
        multiple_tiles=tuple(multiple_tiles),
        tools=MappingProxyType(tools),
        chat_hint=hint,
        tables=raw.get('tables', False),
        reading=reading,
        data_version=_data_version(raw),
        not_copied=tuple(not_copied),
        runs=runs,
        sources=catalog,
    )


def load(package_id, files, *, art=None):
    """Start the add-on from exactly the verified bytes; None when it cannot be used."""
    try:
        code = Code(package_id, files)
        root = code.run_entry()
        found = registration(root.register(), files, art=art)
    except (Exception, SystemExit) as exc:
        logger.warning('Add-on %s: %s refused (%s)', package_id, ENTRY, type(exc).__name__)
        return None
    return replace(found, code=code)
