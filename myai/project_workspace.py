"""How a project is arranged as a place to work (O1, „Projekt als Arbeitsort“): folders, pinned chats, pinboard.

A project's files are its uploaded files (project sources of kind ``file``) and the documents filed in it.
``Project.workspace`` holds the folders, which file lies in which, the chats pinned in the project's bar and, from
Umbaupaket 13c on, the tiles of its pinboard (myai.project_board; only while there is any)::

    {"folders": {"<folder id>": {"name": "Verträge", "at": 1765…, "gone": false}, …},
     "places": {"<file id>": {"folder": "<folder id>" | null, "at": 1765…}, …},
     "pinned": {"<chat id>": {"on": true, "at": 1765…}, …},
     "board": {"<tile id>": {"on": true, "pos": 1048576, "at": 1765…}, …},
     "hidden": {"<page>": {"on": true, "at": 1765…}, …},
     "look": {"kopf": "…", "fuss": "…", "schrift": "Calibri", "at": 1765…, "logo": "<file id>", "logo_at": 1765…}}

A tile's id names its kind (``chats``, ``package:<add-on>:<kind>``), followed by ``~`` and eight hex digits for a
kind an add-on lets the person pin more than once. ``pos`` orders the tiles (ties by id); a removed tile stays with
``on`` false, like a loosened pin.

``hidden`` names the pages the person took out of the list of a Vorhaben (``on`` false: shown again): a page of its
add-on by the add-on's own word for it ('' for its main page), MyAI's own as ``myai:files`` and ``myai:knowledge``.

``look`` is the project's „Aussehen von Word und PDF“ (myai.project_look): one entry, not a set of them; it is kept
(with empty fields) once it has been set, so that a later change elsewhere does not bring an older look back. ``logo``
names one of the project's picture files. The texts (``kopf``, ``fuss``, ``schrift``) have their time ``at`` and the logo
its own ``logo_at``; the two are joined apart from each other, so a new logo on one device and a new Kopfzeile on the
other both stay.

Every entry carries ``at``, when it was last changed (microseconds). Two devices may change the same project
at the same time; they do not compare this as a whole but join it entry by entry (``merge``): of two versions
of one folder, one file's place or one chat's pin, the later one counts. A deleted folder stays as an entry with
``gone`` so that an older copy on another device does not bring it back; a file moved back to the top keeps an
entry with ``folder`` null for the same reason. The join is the same on both devices whichever way it runs, so
after one sync both hold the same.

A file whose place names a deleted folder lies at the top; „Rückgängig“ brings the folder back, and with it its
files. A place or pin may name a file or chat that is not here (removed, archived, in the trash, or not yet
arrived by sync): it is ignored when shown and kept, so the file finds its folder again when it comes back.
``None`` stands for "nothing arranged yet".
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
import uuid

from fastapi import HTTPException

MAX_FOLDERS = 50  # folders a person can have at one time
MAX_FOLDER_ENTRIES = 200  # with the deleted ones kept so they do not come back
MAX_NAME = 80
MAX_PLACES = 2000
MAX_PINNED = 20
MAX_PIN_ENTRIES = 200
MAX_STAMP = 2**53
_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}\Z')
_FOLDER_ID = re.compile(r'f[a-z0-9]{8,32}\Z')
_KEYS = {'folders', 'places', 'pinned'}
BOARD = 'board'
LOOK = 'look'
HIDDEN = 'hidden'
MAX_HIDDEN = 40  # pages of a Vorhaben: at most 16 of its add-on and MyAI's own, with room for former ones
MAX_LINE = 120  # Kopfzeile and Fußzeile of a printout
FONTS = ('Calibri', 'Arial', 'Times New Roman', 'Cambria', 'Verdana')
MAX_BOARD_ENTRIES = 200  # tiles of a pinboard, with the removed ones kept so that they do not come back
MAX_POS = 2**53 - 1
# A tile's kind: one of MyAI's own (any short name, so that an older device keeps a kind it does not know yet) or
# an add-on's (``package:<add-on id>:<kind>``); a kind pinned more than once adds ``~`` and its own eight hex digits.
_KIND = r'(?:package:[a-z][a-z0-9-]{0,47}:)?[a-z][a-z0-9-]{0,31}'
KIND_RE = re.compile(_KIND + r'\Z')
TILE_RE = re.compile(_KIND + r'(?:~[0-9a-f]{8})?\Z')
PAGE_RE = re.compile(r'(?:[a-z]{3,20}|myai:(?:files|knowledge))?\Z')
# Invisible format characters (such as a right-to-left mark) and line or paragraph separators make two names look
# alike that are not; control characters have no place in a name.
_REFUSED = {'Cc', 'Cf', 'Zl', 'Zp', 'Cs'}


def clean_name(value):
    """A folder name as shown: Unicode NFC, single spaces, no invisible or control characters, 1–80 characters."""
    name = unicodedata.normalize('NFC', str(value or ''))
    if any(unicodedata.category(char) in {'Cf', 'Zl', 'Zp'} for char in name):
        raise ValueError('Ungültiger Ordnername.')
    name = ' '.join(name.split())
    if not name or len(name) > MAX_NAME or any(unicodedata.category(char) in _REFUSED for char in name):
        raise ValueError('Ungültiger Ordnername.')
    name.encode('utf-8')
    return name


def _stamp(value):
    if type(value) is not int or not 0 < value < MAX_STAMP:
        raise ValueError('Ungültiger Zeitpunkt.')
    return value


def _entries(value, limit, message):
    if not isinstance(value, dict) or len(value) > limit:
        raise ValueError(message)
    for key, entry in value.items():
        if not isinstance(key, str) or not _ID.fullmatch(key) or key in ('.', '..') or not isinstance(entry, dict):
            raise ValueError(message)
    return value


def normalize(value):
    """The canonical stored form, or None for "nothing arranged"; ValueError for anything else."""
    if value is None:
        return None
    if not isinstance(value, dict) or not _KEYS <= set(value) <= _KEYS | {BOARD, LOOK, HIDDEN}:
        raise ValueError('Ungültige Projektordner.')
    folders = _entries(value['folders'], MAX_FOLDER_ENTRIES, 'Zu viele Projektordner.')
    places = _entries(value['places'], MAX_PLACES, 'Zu viele abgelegte Dateien.')
    pinned = _entries(value['pinned'], MAX_PIN_ENTRIES, 'Ungültige angeheftete Chats.')
    clean = {'folders': {}, 'places': {}, 'pinned': {}}
    for identifier, folder in sorted(folders.items()):
        if not _FOLDER_ID.fullmatch(identifier) or set(folder) != {'name', 'at', 'gone'}:
            raise ValueError('Ungültiger Projektordner.')
        if not isinstance(folder['name'], str) or clean_name(folder['name']) != folder['name']:
            raise ValueError('Ungültiger Ordnername.')
        if type(folder['gone']) is not bool:
            raise ValueError('Ungültiger Projektordner.')
        clean['folders'][identifier] = {'name': folder['name'], 'at': _stamp(folder['at']), 'gone': folder['gone']}
    for item, place in sorted(places.items()):
        if set(place) != {'folder', 'at'} or (place['folder'] is not None and place['folder'] not in clean['folders']):
            raise ValueError('Ungültige Ablage.')
        clean['places'][item] = {'folder': place['folder'], 'at': _stamp(place['at'])}
    for chat, pin in sorted(pinned.items()):
        if set(pin) != {'on', 'at'} or type(pin['on']) is not bool:
            raise ValueError('Ungültige angeheftete Chats.')
        clean['pinned'][chat] = {'on': pin['on'], 'at': _stamp(pin['at'])}
    board = value.get(BOARD, {})
    if not isinstance(board, dict) or len(board) > MAX_BOARD_ENTRIES:
        raise ValueError('Ungültige Pinnwand.')
    for tile, entry in sorted(board.items()):
        if (
            not isinstance(tile, str)
            or not TILE_RE.fullmatch(tile)
            or not isinstance(entry, dict)
            or set(entry) != {'on', 'pos', 'at'}
            or type(entry['on']) is not bool
            or type(entry['pos']) is not int
            or not 0 <= entry['pos'] <= MAX_POS
        ):
            raise ValueError('Ungültige Pinnwand.')
        clean.setdefault(BOARD, {})[tile] = {'on': entry['on'], 'pos': entry['pos'], 'at': _stamp(entry['at'])}
    hidden = value.get(HIDDEN, {})
    if not isinstance(hidden, dict) or len(hidden) > MAX_HIDDEN:
        raise ValueError('Ungültige ausgeblendete Seiten.')
    for page, entry in sorted(hidden.items()):
        if (
            not isinstance(page, str)
            or not PAGE_RE.fullmatch(page)
            or not isinstance(entry, dict)
            or set(entry) != {'on', 'at'}
            or type(entry['on']) is not bool
        ):
            raise ValueError('Ungültige ausgeblendete Seiten.')
        clean.setdefault(HIDDEN, {})[page] = {'on': entry['on'], 'at': _stamp(entry['at'])}
    if value.get(LOOK) is not None:
        clean[LOOK] = _look(value[LOOK])
    if not any(clean.values()):
        return None
    return clean


def _look(entry):
    if not isinstance(entry, dict) or set(entry) != {'kopf', 'fuss', 'schrift', 'logo', 'at', 'logo_at'}:
        raise ValueError('Ungültiges Aussehen.')
    for name in ('kopf', 'fuss'):
        text = entry[name]
        if not isinstance(text, str) or len(text) > MAX_LINE or any(unicodedata.category(c) in _REFUSED for c in text):
            raise ValueError('Ungültiges Aussehen.')
        text.encode('utf-8')
    if entry['schrift'] not in ('', *FONTS):
        raise ValueError('Ungültige Schrift.')
    if not isinstance(entry['logo'], str) or (entry['logo'] and not _ID.fullmatch(entry['logo'])):
        raise ValueError('Ungültiges Logo.')
    return {key: entry[key] for key in ('kopf', 'fuss', 'schrift', 'logo')} | {
        'at': _stamp(entry['at']),
        'logo_at': _stamp(entry['logo_at']),
    }


def look_time(entry):
    """The time of a look as one value (what a form is opened with): the later of its texts and its logo; 0 for none."""
    return max(entry['at'], entry['logo_at']) if entry else 0


def _empty():
    return {'folders': {}, 'places': {}, 'pinned': {}}


def stored(project):
    """What the project holds, or an empty state when the stored value is unreadable (it is then replaced)."""
    try:
        value = normalize(project.workspace)
    except ValueError:
        value = None
    return value or _empty()


def mark(value):
    """What two devices compare to see whether they arranged a project alike."""
    plain = json.dumps(normalize(value), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(plain.encode('utf-8')).hexdigest()


# Of two versions of one entry the later one counts; at the same moment the order below decides, the same way on
# every device.
_RANK = {
    'folders': lambda entry: (entry['at'], entry['gone'], entry['name']),
    'places': lambda entry: (entry['at'], entry['folder'] or ''),
    'pinned': lambda entry: (entry['at'], entry['on']),
    BOARD: lambda entry: (entry['at'], entry['on'], entry['pos']),
    HIDDEN: lambda entry: (entry['at'], entry['on']),
}


def _text_rank(entry):
    return (entry['at'], entry['kopf'], entry['fuss'], entry['schrift'])


def _logo_rank(entry):
    return (entry['logo_at'], entry['logo'])


def merge(mine, theirs):
    """Join two arrangements of one project entry by entry; both devices get the same, whichever way it runs."""
    mine, theirs = normalize(mine) or _empty(), normalize(theirs) or _empty()
    joined = {**_empty(), BOARD: {}, HIDDEN: {}}
    for part, rank in _RANK.items():
        for key in mine.get(part, {}).keys() | theirs.get(part, {}).keys():
            candidates = [side[part][key] for side in (mine, theirs) if key in side.get(part, {})]
            joined[part][key] = dict(max(candidates, key=rank))
    looks = [side[LOOK] for side in (mine, theirs) if LOOK in side]
    if looks:
        texts, logo = max(looks, key=_text_rank), max(looks, key=_logo_rank)
        joined[LOOK] = {
            **{key: texts[key] for key in ('kopf', 'fuss', 'schrift', 'at')},
            **{key: logo[key] for key in ('logo', 'logo_at')},
        }
    _trim(joined)
    return normalize(joined)


def _oldest_first(entries, unneeded):
    """Keys in the order they may go: entries that change nothing any more first, each kind the oldest first."""
    return sorted(entries, key=lambda key: (not unneeded(entries[key]), entries[key]['at'], key))


def _trim(state):
    """Keep within the limits; what goes first is what no longer shows anything."""
    folders = state['folders']
    for key in _oldest_first(folders, lambda entry: entry['gone'])[: max(0, len(folders) - MAX_FOLDER_ENTRIES)]:
        del folders[key]
    places = state['places']
    for item in [item for item, place in places.items() if place['folder'] and place['folder'] not in folders]:
        places[item] = {'folder': None, 'at': places[item]['at']}

    def idle(place):
        return place['folder'] is None or folders[place['folder']]['gone']

    for key in _oldest_first(places, idle)[: max(0, len(places) - MAX_PLACES)]:
        del places[key]
    pinned = state['pinned']
    for key in _oldest_first(pinned, lambda entry: not entry['on'])[: max(0, len(pinned) - MAX_PIN_ENTRIES)]:
        del pinned[key]
    board = state.get(BOARD, {})
    for key in _oldest_first(board, lambda entry: not entry['on'])[: max(0, len(board) - MAX_BOARD_ENTRIES)]:
        del board[key]
    hidden = state.get(HIDDEN, {})
    for key in _oldest_first(hidden, lambda entry: not entry['on'])[: max(0, len(hidden) - MAX_HIDDEN)]:
        del hidden[key]


def _now(entry=None):
    """Now, and in any case later than the entry it replaces (a clock set back does not undo a change)."""
    now = time.time_ns() // 1000
    if entry is not None:
        now = max(now, entry['at'] + 1)
    return min(now, MAX_STAMP - 1)


def later(entry=None):
    """The time for a changed entry: now, and later than ``entry`` (myai.project_board)."""
    return _now(entry)


def _store(project, value):
    """Write the arrangement without touching the project's change time.

    That time is part of the project as both devices compare it: were it to move with every folder, two devices
    arranging the same project at the same time would stop it at a conflict.
    """
    from sqlalchemy import update
    from sqlalchemy.orm import object_session
    from sqlalchemy.orm.attributes import set_committed_value

    db = object_session(project)
    if db is None:
        project.workspace = value
        return
    model = type(project)
    db.execute(
        update(model)
        .where(model.id == project.id)
        .values(workspace=value, updated_at=model.updated_at)
        .execution_options(synchronize_session=False)
    )
    set_committed_value(project, 'workspace', value)


def _save(project, state):
    _trim(state)
    _store(project, normalize(state))


def board(project):
    """The stored tiles of the pinboard, ``{tile id: entry}``, or None while none were ever stored."""
    return stored(project).get(BOARD)


def keep_board(project, entries):
    """Store the tiles of the pinboard (myai.project_board), keeping the rest of the arrangement as it is."""
    state = stored(project)
    state[BOARD] = entries
    _save(project, state)


def hidden_pages(project):
    """The pages taken out of the list of this Vorhaben."""
    return [page for page, entry in stored(project).get(HIDDEN, {}).items() if entry['on']]


def hide_pages(project, pages, hidden):
    """Take pages out of the list or bring them back; what is on them stays. Returns the pages hidden now."""
    if not all(PAGE_RE.fullmatch(page) for page in pages):
        raise HTTPException(422, 'Diese Seite gibt es hier nicht.')
    state = stored(project)
    entries = state.setdefault(HIDDEN, {})
    for page in pages:
        old = entries.get(page)
        if (old is not None and old['on']) != hidden:
            entries[page] = {'on': hidden, 'at': _now(old)}
    _save(project, state)
    return hidden_pages(project)


def look(project):
    """The stored „Aussehen von Word und PDF“ (``kopf``, ``fuss``, ``schrift``, ``at``, ``logo``, ``logo_at``), or None."""
    return stored(project).get(LOOK)


def keep_look(project, entry):
    """Store the look (myai.project_look), keeping the rest of the arrangement as it is."""
    state = stored(project)
    state[LOOK] = entry
    _save(project, state)


def _live(state):
    return {key: folder for key, folder in state['folders'].items() if not folder['gone']}


def folders(project):
    """The folders as shown, by name."""
    live = _live(stored(project))
    return [
        {'id': key, 'name': live[key]['name']}
        for key in sorted(live, key=lambda key: (live[key]['name'].casefold(), key))
    ]


def _folder(state, folder_id):
    folder = state['folders'].get(folder_id)
    if folder is None or folder['gone']:
        raise HTTPException(404, 'Diesen Ordner gibt es nicht mehr.')
    return folder


def _unique(state, name, own=''):
    if any(folder['name'].casefold() == name.casefold() and key != own for key, folder in _live(state).items()):
        raise HTTPException(409, f'Einen Ordner „{name}“ gibt es in diesem Projekt schon.')


def _name(value):
    try:
        return clean_name(value)
    except ValueError:
        raise HTTPException(422, f'Ein Ordnername hat 1 bis {MAX_NAME} Zeichen, ohne unsichtbare Zeichen.') from None


def _put(state, item, folder_id):
    old = state['places'].get(item)
    state['places'][item] = {'folder': folder_id, 'at': _now(old)}


def add_folder(project, name, *, folder_id=None, items=(), present=()):
    """A new folder; ``folder_id`` and ``items`` bring back a deleted one („Rückgängig“)."""
    state = stored(project)
    name = _name(name)
    _unique(state, name)
    if len(_live(state)) >= MAX_FOLDERS:
        raise HTTPException(409, f'Ein Projekt kann bis zu {MAX_FOLDERS} Ordner haben.')
    if folder_id is not None:
        old = state['folders'].get(folder_id)
        if not _FOLDER_ID.fullmatch(folder_id) or (old is not None and not old['gone']):
            raise HTTPException(409, 'Dieser Ordner lässt sich nicht wiederherstellen.')
    identifier = folder_id or f'f{uuid.uuid4().hex[:12]}'
    state['folders'][identifier] = {'name': name, 'at': _now(state['folders'].get(identifier)), 'gone': False}
    present = set(present)
    for item in items:
        if item in present:
            _put(state, item, identifier)
    _save(project, state)
    return {'id': identifier, 'name': name}


def rename_folder(project, folder_id, name):
    state = stored(project)
    folder = _folder(state, folder_id)
    name = _name(name)
    _unique(state, name, folder_id)
    state['folders'][folder_id] = {'name': name, 'at': _now(folder), 'gone': False}
    _save(project, state)
    return {'id': folder_id, 'name': name}


def remove_folder(project, folder_id, present=()):
    """Delete a folder; its files lie at the top. Returns the folder and its files for „Rückgängig“.

    The files keep naming the folder: should it come back, they are in it again.
    """
    state = stored(project)
    folder = _folder(state, folder_id)
    present = set(present)
    items = sorted(item for item, place in state['places'].items() if place['folder'] == folder_id and item in present)
    state['folders'][folder_id] = {'name': folder['name'], 'at': _now(folder), 'gone': True}
    _save(project, state)
    return {'id': folder_id, 'name': folder['name'], 'items': items}


def place(project, item, folder_id, present=()):
    """Put one file into a folder, or (None) back to the top."""
    state = stored(project)
    if item not in set(present):
        raise HTTPException(404, 'Diese Datei gehört nicht zu diesem Projekt.')
    if folder_id is not None:
        _folder(state, folder_id)
    elif item not in state['places']:
        return  # already at the top, and no other device knows a place for it
    _put(state, item, folder_id)
    _save(project, state)


def folder_named(project, name):
    """Ablage: the folder shown under this name (the MyAI-Ordner's subfolder, compared as Windows does), or None."""
    from myai.library import names

    wanted = names.folder(name).casefold()
    for folder in folders(project):
        if names.folder(folder['name']).casefold() == wanted:
            return folder['id']
    return None


def ensure_folder(project, name):
    """Ablage: the folder for a subfolder the person made in the MyAI-Ordner; made if it is not there yet."""
    found = folder_named(project, name)
    if found is not None:
        return found
    return add_folder(project, name)['id']


def folder_of(project, item):
    """The folder a file lies in, or None for the top."""
    state = stored(project)
    folder = (state['places'].get(item) or {}).get('folder')
    return folder if folder and not state['folders'][folder]['gone'] else None


def forget(project, item):
    """A file left the project for good (or for another project): when it comes back it lies at the top."""
    state = stored(project)
    old = state['places'].get(item)
    if old is not None and old['folder'] is not None:
        _put(state, item, None)
        _save(project, state)


MAX_LISTED_DOCUMENTS = 500


def project_files(db, owner, project):
    """The project's files, by name: its uploaded files and its documents (the newest 500).

    Each is ``{id, kind, title, changed}``; ``kind`` is ``file`` (an upload, ``upload`` names it), ``document``
    or ``note`` (a document that began as a note). Documents in the trash or archived are not listed.
    """
    from myai.base.database import Document, Note
    from myai.legacy_notes import ALIAS, document_id
    from myai.project_sources import sources_for

    files = [
        {'id': row.id, 'kind': 'file', 'title': row.title, 'upload': row.reference, 'changed': None}
        for row in sources_for(db, project.id).filter_by(kind='file')
    ]
    documents = (
        db.query(Document.id, Document.title, Document.updated_at, Document.created_at)
        .filter(
            Document.owner == owner,
            Document.project_id == project.id,
            Document.is_active.is_(True),
            Document.archived.is_not(True),
        )
        .order_by(Document.updated_at.desc(), Document.id)
        .limit(MAX_LISTED_DOCUMENTS)
        .all()
    )
    notes = set()
    if documents:
        notes = {
            document_id(note) for (note,) in db.query(Note.id).filter(Note.owner == owner, Note.note_type == ALIAS)
        }
    for identifier, title, updated, created in documents:
        changed = updated or created
        files.append(
            {
                'id': identifier,
                'kind': 'note' if identifier in notes else 'document',
                'title': title or 'Ohne Titel',
                'changed': changed.isoformat() + 'Z' if changed else None,
            }
        )
    return sorted(files, key=lambda item: (item['title'].casefold(), item['id']))


def earlier_words(name, when):
    """How an opened earlier version of a file names itself – project files and tables alike, so only here: the title
    „kasse.csv · Frühere Fassung“ (tab, window) and the line „Frühere Fassung vom 14.12., 18:40“ above it. ``when``:
    the version's time (aware, or naive in this device's time), shown in this device's time; without it the line says
    only „Frühere Fassung“."""
    line = 'Frühere Fassung'
    if when is not None:
        local = when.astimezone()
        line += f' vom {local.day}.{local.month}., {local:%H:%M}'
    return {'title': f'{name} · Frühere Fassung', 'line': line}


def _upload_time(upload):
    """When the upload came into MyAI on this device (its row in the upload index), or None."""
    from datetime import datetime

    from myai.engine.tool_utils import get_upload_handler

    handler = get_upload_handler()
    try:
        info = handler.get_upload_info(upload) if handler is not None else None
        return datetime.fromisoformat(info.get('uploaded_at') or info.get('created_at')) if info else None
    except (TypeError, ValueError):
        return None


def _kept_here(library, upload):
    """Whether the bytes of this upload are on this device (in the MyAI-Ordner or in MyAI's own place)."""
    if library.locate(library.UPLOAD, upload) is not None:
        return True
    copy = library.internal(library.UPLOAD, upload)
    return copy is not None and copy.there()


def listing(db, owner, project):
    """What the view „Projekt“ shows under „Dateien“: the folders and every file with its folder, the files opened
    as tables (``kind`` ``table``, 14a A3) among them, all by name."""
    from myai.tables import files as table_files

    from myai.library import place, store as library

    files = project_files(db, owner, project) + table_files.listed(db, owner, project.id)
    files.sort(key=lambda item: (item['title'].casefold(), item['id']))
    in_folder = place.current().folder is not None
    from myai.project_sources import versions

    earlier = versions(db, project.id)
    for item in files:
        item['folder'] = folder_of(project, item['id'])
        if item['kind'] == 'file':
            # Ablage: changed in the MyAI-Ordner (here or on another device), the file has an earlier version;
            # „Dateien“ shows the newest, „⋯ → Frühere Fassung öffnen“ the one before whose bytes are on this device.
            item['earlier'] = next(
                (
                    {
                        'id': f'{item["id"]}:{upload}',
                        'kind': 'file',
                        'title': item['title'],
                        'upload': upload,
                        'version': earlier_words(item['title'], _upload_time(upload)),
                    }
                    for upload in earlier.get(item['id'], ())
                    if _kept_here(library, upload)
                ),
                None,
            )
            # Ablage B: „fehlt“ (deleted or moved out of the MyAI-Ordner) or „geändert“; None while all is well.
            found = library.entry(library.UPLOAD, item['upload']) if in_folder else None
            item['state'] = found['state'] if found and found['state'] in (library.FEHLT, library.GEAENDERT) else None
    return {'folders': folders(project), 'files': files}


def pin(project, chat, pinned, chats=()):
    """Pin one of the project's chats in its bar (it goes last), or loosen it again."""
    state = stored(project)
    chats = set(chats)
    if chat not in chats:
        raise HTTPException(404, 'Dieser Chat gehört nicht zu diesem Projekt.')
    old = state['pinned'].get(chat)
    if pinned:
        if len([key for key in pinned_chats(project, chats) if key != chat]) >= MAX_PINNED:
            raise HTTPException(409, f'In einem Projekt lassen sich bis zu {MAX_PINNED} Chats anheften.')
        state['pinned'][chat] = {'on': True, 'at': _now(old)}
    elif old is not None and old['on']:
        state['pinned'][chat] = {'on': False, 'at': _now(old)}
    _save(project, state)
    return pinned_chats(project, chats)


def pinned_chats(project, chats=None):
    """The pinned chats (those still in the project, if ``chats`` names them), in the order they were pinned."""
    pins = stored(project)['pinned']
    on = [key for key, entry in pins.items() if entry['on'] and (chats is None or key in chats)]
    return sorted(on, key=lambda key: (pins[key]['at'], key))


def merge_into(db, owner, project_id, incoming):
    """Sync: join another device's arrangement of one project into the one here. True if it changed."""
    from myai.base.database import Project

    row = db.query(Project).filter_by(id=project_id, owner=owner).populate_existing().one_or_none()
    if row is None:
        return False  # deleted here, or not taken over: nothing is made for it
    try:
        mine = normalize(row.workspace)
    except ValueError:
        mine = None
    joined = merge(mine, incoming)
    if joined == mine:
        return False
    _store(row, joined)
    return True
