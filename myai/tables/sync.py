"""A project's tables between a person's devices (device sync protocol 45, archive 18): how they are read (A2), the
table directory and which file replaced which (A3).

The part ``tables`` travels with its project record (``myai.app.device_project_records``), only while there is
anything, outside the project's hash, and is joined after the sync like the add-on values (``merge_into``):

    {'choices': [{'revision', 'sheet', 'name', 'current', 'at'}],   which reading each table follows
     'readings': [{'id', 'body', 'at'}],                             the unchanging versions (``reading``)
     'views': [{'id', 'tile', 'current', 'at',                       14c: the views kept („Auf die Pinnwand“)
                'versions': [{'id', 'body', 'at'}]}],
     'results': [{'id', 'view', 'revision', 'body', 'at'}],          and their results (``myai.tables.views``)
     'files': [{'revision', 'name', 'kind', 'size', 'large',          the table directory (``files``)
                'home', 'home_name', 'state', 'at', 'attachment'}],
     'updates': [{'revision', 'sheet', 'to_revision', 'to_sheet',    „Daten aktualisieren“; '' when taken back
                  'at'}],
     'cleared': at}                                                  when all files were cleared, 0: never

``current`` is a reading's id or ``''`` for MyAI's proposal; ``at`` counts microseconds. Every list is sorted and
without doubles, so two devices with the same state send the same text. Each list names its own kind of entry, with
its own check and join; views and results have theirs in ``myai.tables.views`` (``normalize``, ``merge``).

A file's ``attachment`` is the reference of its bytes in the attachment store, only for a normal file whose bytes lie
on the sending device: the device sync carries them like a project file's (``device_attachment_refs``), and the
receiving device gets its copy row when they are there (``files.arrived``). A large file has none and never travels:
the other devices show where it lies.

Checked on arrival (``normalize``), and refused as a whole when anything is off: a reading whose id is not the hash
of its body, a body that is no reading (``reading.checked``, at most 8 KB), a reading or a followed version without
its table, more than ``store.MAX_VERSIONS`` versions of one table, ``store.MAX_TABLES`` tables or
``store.MAX_PROJECT_BYTES``, more than ``files.MAX_FILES`` files or replacements, a file whose name, kind, size or
reference do not fit together, an unknown field. Whether a reading fits its file is checked only where it is used:
the device may not have the file.

Joining (``merge_states``), the same in whatever order two devices meet:

- the later ``cleared`` holds („Alle Dateien löschen“ on every device): readings, choices, files and
  replacements from before it go, also a later choice of a reading from before it; what came after it stays;
- readings: both sides together; of a version both hold, the earlier time (the same body is the same version);
- choices: per table the later ``at``; equal times are settled by the written form, so no result depends on who
  sends first;
- then per table the version followed and the seven newest others stay (``store.MAX_VERSIONS``), as after a write;
- then the tables chosen last stay, as many as fit ``store.MAX_TABLES`` and ``store.MAX_PROJECT_BYTES``; the device
  view names once what drops out (``merge_into``'s ``dropped``);
- files and replacements: per file (per old table) the later ``at``, as choices; a file's reference comes from
  the other side when the later one has none (its bytes did not lie there); a removed file stays as such, so that
  „Entfernen“ and „Rückgängig“ travel; above ``files.MAX_FILES`` the files changed longest ago go, removed ones
  first.

Nothing is deleted because one side lacks it: a reading only goes with its project or account, or when newer
versions of its table or newer tables push it out; a file only with its project, account or „Alle Dateien
löschen“. Two devices that keep different old versions after meeting a third
in different orders agree again once all pairs have synced.
"""

import hashlib
import json
import re
import unicodedata

from sqlalchemy import inspect

from myai.base.database import (
    Project,
    ProjectTableChoice,
    ProjectTableCleared,
    ProjectTableCopy,
    ProjectTableFile,
    ProjectTableReading,
    ProjectTableResult,
    ProjectTableUpdate,
    ProjectTableView,
    ProjectTableViewVersion,
)

from . import files as directory, reading, views as kept_views
from .prepare import TableError

LISTS = ('choices', 'readings', 'views', 'results', 'files', 'updates')
_FILE = {'revision', 'name', 'kind', 'size', 'large', 'home', 'home_name', 'state', 'at', 'attachment'}
_HOMES = {'pc': 'PC', 'phone': 'Handy'}
# What a project record carries instead of a part that did not pass the check on arrival: the sync goes on and names
# the project (``device_sync_operation._take_tables``), nothing of it is stored.
REFUSED = 'refused'
MAX_NAME = 1000  # a file's name as it was uploaded
_HEX = re.compile(r'[0-9a-f]{64}\Z')
# Times count microseconds since 1970 and stay below this (the year 2255), as in ``project_workspace``: a time from a
# clock far ahead can be passed by one more microsecond (``store.write``), never fixed for good at the end.
MAX_STAMP = 2**53


def _limits():
    from . import store

    return store.MAX_VERSIONS, store.MAX_TABLES, store.MAX_PROJECT_BYTES


def _canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def _time(value):
    if type(value) is not int or not 0 <= value < MAX_STAMP:
        raise ValueError('time')
    return value


def _plain(text, high):
    """Text a person could have written: no control characters, no lone surrogates (they cannot be stored)."""
    return type(text) is str and len(text) <= high and not any(unicodedata.category(c) in ('Cc', 'Cs') for c in text)


def _choice(item):
    if type(item) is not dict or set(item) != {'revision', 'sheet', 'name', 'current', 'at'}:
        raise ValueError('choice')
    revision, sheet, name, current = item['revision'], item['sheet'], item['name'], item['current']
    if type(revision) is not str or not _HEX.fullmatch(revision):
        raise ValueError('choice')
    if not _plain(sheet, 255) or not _plain(name, MAX_NAME) or not name:
        raise ValueError('choice')
    if type(current) is not str or (current and not _HEX.fullmatch(current)):
        raise ValueError('choice')
    return {'revision': revision, 'sheet': sheet, 'name': name, 'current': current, 'at': _time(item['at'])}


def _reading(item):
    if type(item) is not dict or set(item) != {'id', 'body', 'at'} or type(item['id']) is not str:
        raise ValueError('reading')
    try:
        body = reading.checked(item['body'])
    except TableError:
        raise ValueError('reading') from None
    if reading.reading_id(body) != item['id']:
        raise ValueError('reading id')
    return {'id': item['id'], 'body': body, 'at': _time(item['at'])}


def _file(item):
    if type(item) is not dict or set(item) != _FILE:
        raise ValueError('file')
    revision, name, size, large = item['revision'], item['name'], item['size'], item['large']
    if type(revision) is not str or not _HEX.fullmatch(revision) or not _plain(name, directory.MAX_NAME):
        raise ValueError('file')
    try:
        fits = directory.clean_name(name) == name
    except TableError:
        fits = False
    if not fits or item['kind'] != directory.table_kind(name):
        raise ValueError('file')
    if type(size) is not int or not 0 < size <= directory.MAX_PC_BYTES or large is not (size > directory.LARGE_BYTES):
        raise ValueError('file')
    if _HOMES.get(item['home']) != item['home_name'] or item['state'] not in ('here', 'removed'):
        raise ValueError('file')
    reference = item['attachment']
    if reference is not None:
        from myai.base.attachment_refs import normalize_ref

        if large or item['state'] != 'here':
            raise ValueError('file')
        reference = normalize_ref(reference)
        if reference['checksum_sha256'] != revision or reference['size'] != size:
            raise ValueError('file')
    return {**item, 'at': _time(item['at']), 'attachment': reference}


def _update(item):
    if type(item) is not dict or set(item) != {'revision', 'sheet', 'to_revision', 'to_sheet', 'at'}:
        raise ValueError('update')
    revision, sheet, to_revision, to_sheet = item['revision'], item['sheet'], item['to_revision'], item['to_sheet']
    if type(revision) is not str or not _HEX.fullmatch(revision) or not _plain(sheet, 255):
        raise ValueError('update')
    if type(to_revision) is not str or not _plain(to_sheet, 255):
        raise ValueError('update')
    if not (_HEX.fullmatch(to_revision) or (to_revision == '' and to_sheet == '')):
        raise ValueError('update')
    return {**item, 'at': _time(item['at'])}


def _table(item):
    return item['revision'], item['sheet']


def _source(item):
    return item['body']['source']['revision'], item['body']['source']['sheet']


def _size(item):
    return len(reading.canonical(item['body']).encode())


def _check(choices, readings):
    """ValueError unless every reading has its table, every followed version is there and the limits hold."""
    versions, tables, total = _limits()
    held = {}
    for item in readings:
        held.setdefault(_source(item), set()).add(item['id'])
    named = {_table(item) for item in choices}
    if not held.keys() <= named or len(named) > tables:
        raise ValueError('tables')
    for item in choices:
        found = held.get(_table(item), set())
        if (item['current'] and item['current'] not in found) or len(found) > versions:
            raise ValueError('versions')
    if sum(map(_size, readings)) > total:
        raise ValueError('size')


def normalize(value):
    """The canonical form of what travels, or ValueError. Exactly what ``state`` writes: sorted, no doubles, nothing
    from before ``cleared``."""
    if type(value) is not dict or set(value) != {*LISTS, 'cleared'}:
        raise ValueError('tables')
    if any(type(value[name]) is not list for name in LISTS):
        raise ValueError('tables')
    cleared = _time(value['cleared'])
    views, results = kept_views.normalize(value['views'], value['results'], cleared)
    versions, tables, _ = _limits()
    if len(value['choices']) > tables or len(value['readings']) > tables * versions:
        raise ValueError('tables')
    if len(value['files']) > directory.MAX_FILES or len(value['updates']) > directory.MAX_FILES:
        raise ValueError('files')
    choices = [_choice(item) for item in value['choices']]
    readings = [_reading(item) for item in value['readings']]
    kept = [_file(item) for item in value['files']]
    updates = [_update(item) for item in value['updates']]
    keys = [_table(item) for item in choices]
    ids = [item['id'] for item in readings]
    revisions = [item['revision'] for item in kept]
    replaced = [_table(item) for item in updates]
    if keys != sorted(set(keys)) or ids != sorted(set(ids)) or not (choices or kept or updates or views or cleared):
        raise ValueError('order')
    if revisions != sorted(set(revisions)) or replaced != sorted(set(replaced)):
        raise ValueError('order')
    if any(item['at'] <= cleared for item in (*choices, *readings, *kept, *updates)):
        raise ValueError('cleared')
    _check(choices, readings)
    return {'choices': choices, 'readings': readings, 'views': views, 'results': results, 'files': kept,
            'updates': updates, 'cleared': cleared}  # fmt: skip


def is_empty(value):
    return not any(value[name] for name in LISTS) and not value['cleared']


def mark(value):
    """What two devices compare to see whether they read one project's tables alike."""
    return hashlib.sha256(_canon(value).encode('utf-8')).hexdigest()


def has_tables(db):
    names = inspect(db.connection()).get_table_names()
    models = (ProjectTableChoice, ProjectTableReading, ProjectTableCleared, ProjectTableFile, ProjectTableUpdate,
              ProjectTableCopy, ProjectTableView, ProjectTableViewVersion, ProjectTableResult)  # fmt: skip
    return {model.__tablename__ for model in models} <= set(names)


def state(db, owner, project_id):
    """This person's readings of one project's tables as they travel (not yet checked: ``normalize``)."""
    choices = [
        {'revision': row.revision, 'sheet': row.sheet_key, 'name': row.name, 'current': row.current or '', 'at': row.at}
        for row in db.query(ProjectTableChoice).filter_by(owner=owner, project_id=project_id)
    ]
    readings = []
    for row in db.query(ProjectTableReading).filter_by(owner=owner, project_id=project_id):
        try:
            body = json.loads(row.body)
        except ValueError:
            body = None  # refused by normalize: the part stays here
        readings.append({'id': row.id, 'body': body, 'at': row.at})
    kept = []
    for row in db.query(ProjectTableFile).filter_by(owner=owner, project_id=project_id):
        copy = db.get(ProjectTableCopy, (owner, row.revision)) if row.state == 'here' and not row.large else None
        kept.append({'revision': row.revision, 'name': row.name, 'kind': row.kind, 'size': row.size,
                     'large': row.large, 'home': row.home, 'home_name': row.home_name, 'state': row.state,
                     'at': row.at, 'attachment': directory.attachment(copy)})  # fmt: skip
    updates = [
        {
            'revision': row.revision,
            'sheet': row.sheet_key,
            'to_revision': row.to_revision,
            'to_sheet': row.to_sheet_key,
            'at': row.at,
        }  # fmt: skip
        for row in db.query(ProjectTableUpdate).filter_by(owner=owner, project_id=project_id)
    ]
    mark = db.get(ProjectTableCleared, (owner, project_id))
    views, results = kept_views.state(db, owner, project_id)
    return {
        'choices': sorted(choices, key=_table),
        'readings': sorted(readings, key=lambda item: item['id']),
        'views': views,
        'results': results,
        'files': sorted(kept, key=lambda item: item['revision']),
        'updates': sorted(updates, key=_table),
        'cleared': mark.at if mark is not None else 0,
    }


def _kept(choice, found):
    """Of one table's versions the one followed and the newest others, as ``store.write`` keeps them."""
    versions, _, _ = _limits()
    newest = sorted(found, key=lambda item: (item['at'], item['id']), reverse=True)
    others = [item for item in newest if item['id'] != choice['current']]
    return [item for item in newest if item['id'] == choice['current']] + others[: versions - 1]


def _after(a, b):
    """Both parts together without what the later ``cleared`` takes: ``(cleared, choices by table, readings by id)``."""
    cleared = max(a['cleared'], b['cleared'])
    readings = {}
    for item in (*a['readings'], *b['readings']):
        known = readings.get(item['id'])
        if item['at'] > cleared and (known is None or item['at'] < known['at']):
            readings[item['id']] = item
    choices = {}
    for item in (*a['choices'], *b['choices']):
        known = choices.get(_table(item))
        if known is None or (item['at'], _canon(item)) > (known['at'], _canon(known)):
            choices[_table(item)] = item
    # A choice from before the mark goes, and so does one that follows a reading from before it.
    choices = {
        key: item
        for key, item in choices.items()
        if item['at'] > cleared and (not item['current'] or item['current'] in readings)
    }
    return cleared, choices, readings


def _later(items, key, cleared):
    """Per ``key`` the entry with the later ``at`` (equal times settled by the written form), none from before
    ``cleared``."""
    found = {}
    for item in items:
        known = found.get(key(item))
        if item['at'] > cleared and (known is None or _order(item) > _order(known)):
            found[key(item)] = item
    return found


def _order(item):
    return item['at'], _canon({name: value for name, value in item.items() if name != 'attachment'})


def _files(a, b, cleared):
    """Both directories joined: the later entry per file, with the reference of the other side when it has none."""
    joined = _later((*a['files'], *b['files']), lambda item: item['revision'], cleared)
    references = {item['revision']: item['attachment'] for item in (*a['files'], *b['files']) if item['attachment']}
    for revision, item in joined.items():
        if item['attachment'] is None and item['state'] == 'here' and not item['large'] and revision in references:
            joined[revision] = {**item, 'attachment': references[revision]}
    newest = sorted(joined.values(), key=lambda item: (item['state'] == 'here', *_order(item)), reverse=True)
    return sorted(newest[: directory.MAX_FILES], key=lambda item: item['revision'])


def merge_states(a, b):
    """Two parts of one project joined (see the module text), within the project's limits."""
    cleared, choices, readings = _after(a, b)
    updates = sorted(_later((*a['updates'], *b['updates']), _table, cleared).values(), key=_order, reverse=True)
    grouped = {}
    for item in readings.values():
        grouped.setdefault(_source(item), []).append(item)
    _, tables, room = _limits()
    kept, chosen = [], []
    # The tables chosen last stay; those chosen longest ago make room.
    for choice in sorted(choices.values(), key=lambda item: (item['at'], _canon(item)), reverse=True):
        held = _kept(choice, grouped.get(_table(choice), []))
        size = sum(map(_size, held))
        if len(chosen) < tables and size <= room:
            chosen.append(choice)
            kept += held
            room -= size
    views, results = kept_views.merge(a['views'], a['results'], b['views'], b['results'], cleared)
    return {
        'choices': sorted(chosen, key=_table),
        'readings': sorted(kept, key=lambda item: item['id']),
        'views': views,
        'results': results,
        'files': _files(a, b, cleared),
        'updates': sorted(updates[: directory.MAX_FILES], key=_table),
        'cleared': cleared,
    }


def merge_into(db, owner, project_id, incoming, dropped=None, available=None):
    """Join what another device holds for this project into what is stored here; whether anything changed.

    The caller owns the transaction and holds ``data.GUARD``, like a command's write (``store.write``), so that an
    open page that read the old choice gets 409 when it writes. Nothing is done for a project that is not this
    person's. ``dropped`` (a set) gets the names of the tables and files held here that the project's limits push
    out. ``available(owner, reference)`` says whether a normal file's bytes arrived in the attachment store: such a
    file gets its copy row (``files.arrived``), also when nothing else changed.
    """
    if not has_tables(db) or db.query(Project.id).filter_by(id=project_id, owner=owner).first() is None:
        return False
    incoming = normalize(incoming)
    mine = state(db, owner, project_id)
    try:
        mine = normalize(mine) if not is_empty(mine) else mine
    except ValueError:
        return False  # something stored here is damaged: nothing is joined into it, the next sync tries again
    merged = merge_states(mine, incoming)
    changed = merged != mine
    if changed:
        _write(db, owner, project_id, mine, incoming, merged, dropped)
    if available is not None:
        directory.arrived(db, owner, merged['files'], available)
    return changed


def _write(db, owner, project_id, mine, incoming, merged, dropped):
    have = {item['id']: item for item in mine['readings']}
    wanted = {item['id']: item for item in merged['readings']}
    for identity in have.keys() - wanted.keys():
        db.query(ProjectTableReading).filter_by(owner=owner, project_id=project_id, id=identity).delete()
    for identity, item in wanted.items():
        if identity not in have:
            revision, sheet = _source(item)
            db.add(ProjectTableReading(owner=owner, project_id=project_id, id=identity, revision=revision,
                                       sheet_key=sheet, body=reading.canonical(item['body']), at=item['at']))  # fmt: skip
        elif have[identity]['at'] != item['at']:
            db.get(ProjectTableReading, (owner, project_id, identity)).at = item['at']
    staying = {_table(item) for item in merged['choices']}
    cleared, after_mark, _ = _after(mine, incoming)
    for item in mine['choices']:
        if _table(item) not in staying:
            db.query(ProjectTableChoice).filter_by(
                owner=owner, project_id=project_id, revision=item['revision'], sheet_key=item['sheet']
            ).delete()
            if dropped is not None and _table(item) in after_mark:
                dropped.add(item['name'])  # pushed out by the limits, not by the mark
    if merged['cleared'] > mine['cleared']:
        mark = db.get(ProjectTableCleared, (owner, project_id))
        if mark is None:
            db.add(ProjectTableCleared(owner=owner, project_id=project_id, at=merged['cleared']))
        else:
            mark.at = merged['cleared']
    for item in merged['choices']:
        key = (owner, project_id, item['revision'], item['sheet'])
        row = db.get(ProjectTableChoice, key)
        if row is None:
            row = ProjectTableChoice(owner=owner, project_id=project_id, revision=item['revision'],
                                     sheet_key=item['sheet'], name=item['name'], current=None, at=item['at'])  # fmt: skip
            db.add(row)
        row.name, row.current, row.at = item['name'], item['current'] or None, item['at']
    if _write_files(db, owner, project_id, mine, merged, cleared, dropped):
        from . import store

        store.forget_unreachable_later(db, project_id=project_id)  # tables of files that left let go of them
    staying = {_table(item) for item in merged['updates']}
    for item in mine['updates']:
        if _table(item) not in staying:
            db.query(ProjectTableUpdate).filter_by(
                owner=owner, project_id=project_id, revision=item['revision'], sheet_key=item['sheet']
            ).delete()
    for item in merged['updates']:
        row = db.get(ProjectTableUpdate, (owner, project_id, item['revision'], item['sheet']))
        if row is None:
            row = ProjectTableUpdate(owner=owner, project_id=project_id, revision=item['revision'],
                                     sheet_key=item['sheet'])  # fmt: skip
            db.add(row)
        row.to_revision, row.to_sheet_key, row.at = item['to_revision'], item['to_sheet'], item['at']
    if (merged['views'], merged['results']) != (mine['views'], mine['results']):
        kept_views.write_joined(db, owner, project_id, merged['views'], merged['results'])
    db.flush()


def _write_files(db, owner, project_id, mine, merged, cleared, dropped):
    """The directory as joined; whether a file that was here left (removed, or pushed out)."""
    wanted = {item['revision']: item for item in merged['files']}
    left = False
    for item in mine['files']:
        if item['revision'] not in wanted:
            db.query(ProjectTableFile).filter_by(owner=owner, project_id=project_id, revision=item['revision']).delete()
            left = left or item['state'] == 'here'
            if dropped is not None and item['state'] == 'here' and item['at'] > cleared:
                dropped.add(item['name'])  # pushed out by the limit of files, not by the mark
    for revision, item in wanted.items():
        row = db.get(ProjectTableFile, (owner, project_id, revision))
        if row is None:
            row = ProjectTableFile(owner=owner, project_id=project_id, revision=revision)
            db.add(row)
        elif row.state == 'here' and item['state'] != 'here':
            left = True
        for name in ('name', 'kind', 'size', 'large', 'home', 'home_name', 'state', 'at'):
            setattr(row, name, item[name])
    return left
