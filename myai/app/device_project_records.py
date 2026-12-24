"""Portable, owner-scoped project records for direct device sync.

Session.folder is a local name-based link. Renames relink owned sessions;
the caller coordinates dependent chat changes and owns commit or rollback.
"""

import hashlib
import json
import logging
import re
from datetime import datetime

from sqlalchemy import update

from myai import literature_collection, project_sheet, project_workspace
from myai.app.packages import data_sync
from myai.base.database import Project, ProjectSource, Session
from myai.project_sources import normalize_sources, source_values, sources_for

from myai.app.device_chat_records import _active_chats

_FIELDS = {'name', 'instructions', 'context', 'created_at', 'updated_at'}
# Literatur 3: the project's literature collection (works, removals, search strings), only
# while there is any. It is no part of the project's hash (device_sync_merge.digest) and is never taken
# over as a whole: after the sync each device joins it into its own, work by work
# (literature_collection.merge_states). A record without it changes and deletes nothing.
#
# The collections share the byte budget of the project records and take what those leave. They are
# looked at in the order of the records, which the two devices turn by one place each sync, so every
# collection is the first one at some sync. Room is given in two rounds. First each collection without
# its abstracts: one that does not fit waits for a later sync, its project travels as always. Then the
# abstracts, as far as there is room; where there is none the other device shows „Zusammenfassung fehlt“
# and keeps an abstract it has itself. Whether a collection travels thus depends only on what both
# devices hold alike once they agree, and ``literature_mark`` leaves the abstracts out: two devices that
# agree on everything else do not send their records again because one has abstracts it cannot send.
LITERATURE = 'literature'
# O1: the project as a place to work, i.e. the folders of its files and its pinned chats
# (myai.project_workspace), only while there is any. Like the literature it is no part of the project's hash and
# is never taken over as a whole: both devices may change it at the same time, and after the sync each joins the
# other's into its own, entry by entry (project_workspace.merge, device_sync_operation._take_workspace). So two
# devices that each made a folder end with both, and a project never stops at a conflict for it.
WORKSPACE = 'workspace'
# O1 Paket 2: the project sheet (part C kept by MyAI, the person's corrections, per source whether it
# goes along whole; myai.project_sheet), only while there is any. Like the arrangement: no part of the project's
# hash, joined line by line after the sync (project_sheet.merge, device_sync_operation._take_sheet).
SHEET = 'sheet'
# Umbaupaket 12: the values add-ons keep for the person in this project and the person's deletion
# marks (myai.app.packages.data_sync), only while there are any. Like the literature collection: no part of the
# project's hash, never taken over as a whole but joined after the sync (device_sync_operation._take_packages),
# and sharing the byte budget. They come first: they are small, and a mark must not wait behind abstracts.
# Whatever does not fit waits for a later sync: first the whole state, then only the marks (the devices compare
# what was sent, so two that agree on the rest do not send their records again for it).
PACKAGES = 'packages'
# 14a (A2): how the project's tables are read (myai.tables.sync: which reading each table follows and
# the versions), only while there is any. Like the add-on values: no part of the project's hash, joined after the
# sync (device_sync_operation._take_tables), sharing the byte budget after the add-on values and before the
# literature; a part that does not fit waits for a later sync and the device view names the project. A part that
# does not pass the check on arrival becomes ``tables.sync.REFUSED``: nothing of it is stored, the rest of the record
# and of the sync goes on, and the device view names the project.
TABLES = 'tables'
_JOINED = (LITERATURE, WORKSPACE, SHEET, PACKAGES, TABLES)
# Umbaupaket 13: the add-on whose area the project belongs to (a „Vorhaben“), only for such a project.
# It is part of the project and its hash (a normal project's record and hash stay as they were) and never changes:
# a record that would turn one kind into the other is not taken over.
AREA = 'area'
# Umbaupaket 13c: the pinboard of a project (which tiles, in which order) is part of its arrangement
# (project_workspace, key ``board``) and joined with it, tile by tile.


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('owner required')


def _identity(identifier):
    if (
        not isinstance(identifier, str)
        or not re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', identifier)
        or identifier in {'.', '..'}
    ):
        raise ValueError('invalid project identity')


def _date(value):
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value:
        raise ValueError('invalid project timestamp')
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError('invalid project timestamp') from exc
    if stamp.tzinfo is not None:
        raise ValueError('invalid project timestamp')
    return stamp.isoformat()


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'} or record['kind'] != 'project':
        raise ValueError('invalid project record')
    _identity(record['id'])
    values = record['values']
    if not isinstance(values, dict) or set(values) - set(_JOINED) - {AREA} != (_FIELDS | {'sources'}):
        raise ValueError('invalid project fields')
    values = dict(values)
    if AREA in values:
        from myai.app.packages.format import PACKAGE_ID_RE

        if (not isinstance(values[AREA], str)) or (not PACKAGE_ID_RE.fullmatch(values[AREA])):
            raise ValueError('invalid project area')
    if WORKSPACE in values:
        try:
            values[WORKSPACE] = project_workspace.normalize(values[WORKSPACE])
        except ValueError as exc:
            raise ValueError('invalid project workspace') from exc
        if values[WORKSPACE] is None:
            raise ValueError('invalid project workspace')
    if SHEET in values:
        try:
            values[SHEET] = project_sheet.normalize(values[SHEET])
        except ValueError as exc:
            raise ValueError('invalid project sheet') from exc
        if values[SHEET] is None:
            raise ValueError('invalid project sheet')
    if PACKAGES in values:
        try:
            values[PACKAGES] = data_sync.normalize(values[PACKAGES])
        except ValueError as exc:
            raise ValueError('invalid project packages') from exc
    if TABLES in values:
        from myai.tables import sync as table_sync

        try:
            values[TABLES] = table_sync.normalize(values[TABLES])
        except ValueError:
            if values[TABLES] != table_sync.REFUSED:
                logging.getLogger(__name__).warning(
                    'Wie die Tabellen eines Projekts gelesen werden, kam unbrauchbar an.'
                )
            values[TABLES] = table_sync.REFUSED
    if LITERATURE in values:
        values[LITERATURE] = literature_collection.normalize_state(values[LITERATURE])
        if literature_collection.is_empty(values[LITERATURE]):
            raise ValueError('invalid project literature')
    name = values['name']
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 120
        or name != ' '.join(name.strip().split())
        or name in {'Assistant', 'Tasks'}
    ):
        raise ValueError('invalid project name')
    name.encode('utf-8')
    for key, limit in (('instructions', 12000), ('context', 50000)):
        if not isinstance(values[key], str) or len(values[key]) > limit:
            raise ValueError('invalid project text')
        values[key].encode('utf-8')
    for key in ('created_at', 'updated_at'):
        values[key] = _date(values[key])
    values['sources'] = normalize_sources(values['sources'])
    return {'id': record['id'], 'kind': 'project', 'values': values}


def _without_literature(record):
    """The project itself: without what is joined after the sync (literature, arrangement, sheet, add-on values,
    readings of tables)."""
    if record is None or not set(_JOINED) & set(record['values']):
        return record
    values = {key: value for key, value in record['values'].items() if key not in _JOINED}
    return {'id': record['id'], 'kind': 'project', 'values': values}


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))


def _without_abstracts(collection):
    works = [{**work, 'abstract': '', 'level': 'title'} for work in collection['works']]
    return {**collection, 'works': works}


def literature_mark(collection):
    """What two devices compare to see whether their collections of one project agree: all but the abstracts."""
    plain = json.dumps(_without_abstracts(collection), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(plain.encode('utf-8')).hexdigest()


def _add_literature(db, records, budget):
    """Give the collections of these project records the room that is left (``None``: any)."""
    if not literature_collection.has_tables(db):
        return
    field = len(LITERATURE) + 4  # the name, its quotes, the colon and the comma in the record
    chosen = []
    for record in records:
        try:
            collection = literature_collection.normalize_state(literature_collection.state(db, record['id']))
        except ValueError:
            continue  # something stored here would not be accepted there: it stays here
        if literature_collection.is_empty(collection):
            continue
        plain = _without_abstracts(collection)
        size = _size(plain) + field
        if budget is not None and size > budget:
            continue
        if budget is not None:
            budget -= size
        record['values'][LITERATURE] = plain
        chosen.append((record, collection, _size(collection) + field - size))
    for record, collection, more in chosen:
        if budget is None or more <= budget:
            record['values'][LITERATURE] = collection
            if budget is not None:
                budget -= more


def _add_packages(db, owner, records, budget, waiting=None):
    """Give the add-on values of these project records the room that is left; returns what is left (``None``: any).

    ``waiting`` (a set) gets the names of the projects whose values did not fit or cannot travel."""
    if not data_sync.has_tables(db):
        return budget
    field = len(PACKAGES) + 4
    for record in records:
        found = data_sync.state(db, owner, record['id'])
        if data_sync.is_empty(found):
            continue  # nothing to send: nothing waits
        try:
            whole = data_sync.normalize(found)
        except ValueError:
            # Something stored here would not be accepted there: it stays here, and the device view says so.
            if waiting is not None:
                waiting.add(record['values']['name'])
            continue
        for chosen in (whole, {**whole, 'groups': []}):
            if data_sync.is_empty(chosen):
                break
            size = _size(chosen) + field
            if budget is None or size <= budget:
                record['values'][PACKAGES] = chosen
                if budget is not None:
                    budget -= size
                break
        if waiting is not None and whole['groups'] and record['values'].get(PACKAGES) is not whole:
            waiting.add(record['values']['name'])
    return budget


def _add_tables(db, owner, records, budget, waiting=None):
    """Give how the tables of these project records are read the room that is left; returns what is left
    (``None``: any). ``waiting`` (a set) gets the names of the projects whose part did not fit or cannot travel."""
    from myai.tables import sync as table_sync

    if not table_sync.has_tables(db):
        return budget
    field = len(TABLES) + 4
    for record in records:
        found = table_sync.state(db, owner, record['id'])
        if table_sync.is_empty(found):
            continue
        try:
            part = table_sync.normalize(found)
        except ValueError:
            part = None  # something stored here would not be accepted there: it stays here
        size = _size(part) + field if part is not None else None
        if part is not None and (budget is None or size <= budget):
            record['values'][TABLES] = part
            if budget is not None:
                budget -= size
        elif waiting is not None:
            waiting.add(record['values']['name'])
    return budget


def _record(db, project):
    values = {key: getattr(project, key) for key in _FIELDS}
    if project.package_id is not None:
        values[AREA] = project.package_id
    for key in ('created_at', 'updated_at'):
        values[key] = values[key].isoformat() if values[key] is not None else None
    values['sources'] = [source_values(row) for row in sources_for(db, project.id)]
    if project.workspace is not None:
        try:
            arranged = project_workspace.normalize(project.workspace)
        except ValueError:
            arranged = project.workspace  # refused below, the project is blocked as before
        if arranged is not None:
            values[WORKSPACE] = arranged
    if project.sheet is not None:
        values[SHEET] = project.sheet
    return normalize({'id': project.id, 'kind': 'project', 'values': values})


def identifiers(db, owner, *, limit):
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')
    rows = db.query(Project.id).filter_by(owner=owner).order_by(Project.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('project inventory limit exceeded')
    return [identifier for (identifier,) in rows]


def export_with_blocked(
    db,
    owner,
    *,
    limit,
    known_ids=(),
    byte_budget=None,
    priority=(),
    packages_waiting=None,
    tables_waiting=None,
):
    """Return records and known IDs that must not be interpreted as deleted.

    ``packages_waiting`` (a set) gets the names of the projects whose add-on values wait for a later sync,
    ``tables_waiting`` those whose readings of tables wait.
    """
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')
    if byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0):
        raise ValueError('invalid project byte budget')
    known = set(known_ids)
    for identifier in known:
        _identity(identifier)
    if len(known) > limit:
        raise ValueError('project export limit exceeded')
    rows = db.query(Project).filter_by(owner=owner).populate_existing().order_by(Project.id).limit(2 * limit + 1).all()
    if len(rows) > 2 * limit:
        raise ValueError('project export limit exceeded')
    if priority:
        positions = {identifier: index for index, identifier in enumerate(priority)}
        rows.sort(key=lambda row: (positions.get(row.id, len(positions)), row.id))
    records, blocked = [], set()
    owned_ids = {row.id for row in rows}
    for row in rows:
        try:
            record = _record(db, row)
            size = len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
            if byte_budget is not None and size > byte_budget:
                blocked.add(row.id)
                continue
            if byte_budget is not None:
                byte_budget -= size
            records.append(record)
        except ValueError:
            blocked.add(row.id)
    byte_budget = _add_packages(db, owner, records, byte_budget, packages_waiting)
    byte_budget = _add_tables(db, owner, records, byte_budget, tables_waiting)
    _add_literature(db, records, byte_budget)
    remaining = list(known - owned_ids)
    for start in range(0, len(remaining), 256):
        blocked.update(
            identifier for (identifier,) in db.query(Project.id).filter(Project.id.in_(remaining[start : start + 256]))
        )
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('project export limit exceeded')
    return records, sorted(blocked)


def export_records(db, owner, *, limit):
    records, blocked = export_with_blocked(db, owner, limit=limit)
    return records, len(blocked)


def _name_in_use(db, owner, name, identifier):
    return (
        db.query(Project.id).filter(Project.owner == owner, Project.name == name, Project.id != identifier).first()
        is not None
        or db.query(Session.id).filter_by(owner=owner, folder=name).first() is not None
    )


def current(db, owner, record):
    _owner(owner)
    # The collection is joined after the sync; whether the project itself is the same does not depend on it.
    record = _without_literature(normalize(record))
    row = db.query(Project).filter_by(id=record['id']).populate_existing().one_or_none()
    if row is None:
        return 'blocked' if _name_in_use(db, owner, record['values']['name'], record['id']) else 'missing'
    if row.owner != owner:
        return 'blocked'
    try:
        return 'same' if _without_literature(_record(db, row)) == record else 'different'
    except ValueError:
        return 'blocked'


def _file_later(db, owner, uploads):
    """After the commit: these project files go into the MyAI-Ordner (``myai.library``) once their bytes are here."""
    if not uploads:
        return
    from sqlalchemy import event

    from myai.engine.tool_utils import get_upload_handler

    library = getattr(get_upload_handler(), 'library', None)
    if library is not None:
        event.listen(db, 'after_commit', lambda _session: library.changed(owner, uploads), once=True)


def apply_change(db, owner, existing, incoming):
    """Stage a checked change; caller guards active chats and owns the transaction.

    The literature collection, the arrangement (folders, pinned chats), the sheet, the add-on values and the readings
    of tables of a record are not written here: they are joined after the sync (device_sync_operation._take_literature,
    _take_workspace, _take_sheet, _take_packages, _take_tables). A deleted project takes them along.
    """
    _owner(owner)
    if existing is None and incoming is None:
        raise ValueError('change requires a project')
    existing = _without_literature(normalize(existing)) if existing is not None else None
    incoming = _without_literature(normalize(incoming)) if incoming is not None else None
    identifier = (existing or incoming)['id']
    if incoming is not None and incoming['id'] != identifier:
        raise ValueError('project identity cannot change')
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    row = db.query(Project).filter_by(id=identifier).populate_existing().one_or_none()
    if row is not None and row.owner != owner:
        return False
    try:
        actual = _without_literature(_record(db, row)) if row is not None else None
    except ValueError:
        return False
    if actual != existing:
        return False
    if existing is not None and incoming is not None and existing['values'].get(AREA) != incoming['values'].get(AREA):
        return False  # a normal project never becomes a Vorhaben, nor the other way round
    old_name = existing['values']['name'] if existing else None
    new_name = incoming['values']['name'] if incoming else None
    if old_name != new_name:
        if (
            old_name
            and not new_name
            and db.query(Session.id).filter_by(owner=owner, folder=old_name).first() is not None
        ):
            return False
        if new_name and _name_in_use(db, owner, new_name, identifier):
            return False
    if old_name and new_name and old_name != new_name:
        active_chats = _active_chats(owner)
        if active_chats and any(
            identifier in active_chats for (identifier,) in db.query(Session.id).filter_by(owner=owner, folder=old_name)
        ):
            return False
        # Avoid the model's onupdate timestamp when only its folder changes.
        db.execute(
            update(Session)
            .where(Session.owner == owner, Session.folder == old_name)
            .values(folder=new_name, updated_at=Session.updated_at, last_accessed=Session.last_accessed)
            .execution_options(synchronize_session='fetch')
        )
    if incoming is None:
        from myai.project_sources import release_versions

        release_versions(db, identifier)
        sources_for(db, identifier).order_by(None).delete()
        # AF3: what this device remembered for the project (filed appointments, opened mails, the excerpt
        # switch, add-on data) goes with it.
        from myai import literature_collection, project_overview
        from myai.app.packages import data as package_data

        project_overview.forget_project(db, owner, row)
        literature_collection.forget_project(db, owner, identifier)
        package_data.forget_project(db, owner, identifier)
        from myai.tables import store as table_store

        table_store.forget_project(db, identifier)
        db.delete(row)
        db.flush()
        project_overview.set_excerpts(owner, identifier, False, db=db)
    else:
        values = dict(incoming['values'])
        desired_sources = values.pop('sources', None)
        if (
            desired_sources
            and db.query(ProjectSource.id)
            .filter(
                ProjectSource.id.in_([source['id'] for source in desired_sources]),
                ProjectSource.project_id != identifier,
            )
            .first()
        ):
            return False
        for key in ('created_at', 'updated_at'):
            values[key] = datetime.fromisoformat(values[key])
        area = values.pop(AREA, None)
        if row is None:
            db.add(Project(id=identifier, owner=owner, package_id=area, **values))
            db.flush()
        else:
            db.execute(update(Project).where(Project.id == identifier, Project.owner == owner).values(**values))
            db.expire(row)
        if desired_sources is not None:
            # Ablage: earlier versions of the project's files stay; a file another device read anew (changed in its
            # MyAI-Ordner) keeps the one before as an earlier version, and the new one takes its place here.
            from myai.project_sources import keep_versions, version_rows

            before = {row.id: row.reference for row in sources_for(db, identifier) if row.kind == 'file'}
            versions = version_rows(db, identifier)
            sources_for(db, identifier).order_by(None).delete()
            db.add_all(ProjectSource(project_id=identifier, **source) for source in desired_sources)
            db.flush()
            changed = {
                source['id']: (before[source['id']], source['reference'])
                for source in desired_sources
                if source['kind'] == 'file' and before.get(source['id'], source['reference']) != source['reference']
            }
            keep_versions(db, identifier, versions, changed)
            _file_later(db, owner, [new for _, new in changed.values()])
            from myai.tables import store as table_store

            table_store.forget_unreachable_later(db, identifier)
    return True
