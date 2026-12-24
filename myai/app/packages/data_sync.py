"""The values of add-ons between a person's devices (device sync).

The values of one project travel with the project record (``myai.app.device_project_records``): as
``{'erased': [[add-on, time]], 'groups': [[add-on, data version, [[key, value, time]]]]}``, only while there is
anything, outside the project's hash. After the sync is saved each device joins what it got into its own
(``merge_into``), so the two end with the same values in whatever order they meet. The add-on need not be
installed: values are only stored, no add-on code is ever run.

Joining (``merge_states``), for one add-on in one project:

- ``erased`` holds the person's deletion marks (``data.erase``) over all projects; the later time of a mark wins.
  A value written at or before the mark of its add-on is gone, one written after it stays. A deletion thus
  reaches a device that has the values, and a device that did not hear of it cannot bring them back. While a
  deletion can still be undone it is not sent (``data.erase`` with ``until``): the other devices keep the marks
  from before, so a deletion never reaches them only to be undone; here its mark keeps what arrives covered.
- The higher data version wins as a whole: the values of the lower one are dropped, not mixed into the newer
  version.
- Within one data version each key keeps the later time; equal times are settled by the written form of the
  value, so no result depends on which device sends first.
- Nothing is deleted because a key is missing on one side.
- Keys of both sides together beyond ``data.MAX_KEYS``: nothing is joined for that add-on in that project, each
  device keeps its own values and the sync names the project (``merge_into``'s ``crowded``). Nothing is lost.

Two devices that change values of the same add-on in different data versions or delete it meanwhile can end
differently depending on the order of three devices; they still agree once all pairs have synced.
"""

from datetime import datetime
import hashlib
import json

from sqlalchemy import delete, inspect, select

from myai.base.database import PackageData, PackageErased, Project

from . import data
from .format import PACKAGE_ID_RE

MAX_GROUPS = 100  # add-ons with values in one project


def _time(value):
    """A time exactly as ``datetime.isoformat`` writes a naive time: such texts compare like the times."""
    if type(value) is not str or len(value) > 32:
        raise ValueError('time')
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('time') from None
    if stamp.tzinfo is not None or stamp.isoformat() != value or not data.in_range(stamp):
        raise ValueError('time')
    return value


def _package(value):
    if type(value) is not str or not PACKAGE_ID_RE.fullmatch(value):
        raise ValueError('add-on')
    return value


def _canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def _sorted_unique(items, what):
    if any(left[0] >= right[0] for left, right in zip(items, items[1:])):
        raise ValueError(what)


def normalize(value):
    """The canonical form of what travels, or ValueError. Exactly what ``state`` writes: sorted, no doubles."""
    if type(value) is not dict or set(value) != {'erased', 'groups'}:
        raise ValueError('packages')
    erased, groups = value['erased'], value['groups']
    if type(erased) is not list or type(groups) is not list or len(erased) > data.MAX_ERASED:
        raise ValueError('packages')
    if len(groups) > MAX_GROUPS or not (erased or groups):
        raise ValueError('packages')
    marks = []
    for item in erased:
        if type(item) is not list or len(item) != 2:
            raise ValueError('erased')
        marks.append([_package(item[0]), _time(item[1])])
    _sorted_unique(marks, 'erased')
    kept = []
    for item in groups:
        if type(item) is not list or len(item) != 3:
            raise ValueError('group')
        package, version, rows = _package(item[0]), item[1], item[2]
        if type(version) is not int or not 1 <= version <= data.MAX_DATA_VERSION:
            raise ValueError('data version')
        if type(rows) is not list or not 1 <= len(rows) <= data.MAX_KEYS:
            raise ValueError('values')
        values = []
        for row in rows:
            if type(row) is not list or len(row) != 3 or type(row[0]) is not str or not data.KEY_RE.fullmatch(row[0]):
                raise ValueError('key')
            try:
                stored = data.encode(row[1])
                same = json.loads(stored) == row[1]
            except (data.DataError, ValueError, RecursionError):
                raise ValueError('value') from None
            if not same:
                raise ValueError('value')
            values.append([row[0], row[1], _time(row[2])])
        _sorted_unique(values, 'values')
        kept.append([package, version, values])
    _sorted_unique(kept, 'groups')
    return {'erased': marks, 'groups': kept}


def is_empty(value):
    return not (value['erased'] or value['groups'])


def mark(value):
    """What two devices compare to see whether their values of one project agree."""
    return hashlib.sha256(_canon(value).encode('utf-8')).hexdigest()


def has_tables(db):
    names = inspect(db.connection()).get_table_names()
    return PackageData.__tablename__ in names and PackageErased.__tablename__ in names


def _readable(version, key, text, when):
    """Whether a stored row could travel. One that could not (a time outside the range from an old clock or a
    damaged copy) stays here and never stops the other values, projects or add-ons from travelling."""
    if type(version) is not int or not 1 <= version <= data.MAX_DATA_VERSION or not data.KEY_RE.fullmatch(key):
        return False
    if data.expired(key, text):
        return False
    try:
        json.loads(text)
    except ValueError:
        return False
    return data.in_range(when)


def _stored(rows):
    """Rows of ``(package, version, key, value text, time)`` as groups: the newest data version of each add-on."""
    found = {}
    for package, version, key, text, when in rows:
        if PACKAGE_ID_RE.fullmatch(package) and _readable(version, key, text, when):
            found.setdefault(package, {}).setdefault(version, []).append([key, json.loads(text), when.isoformat()])
    return [[package, max(versions), sorted(versions[max(versions)])] for package, versions in sorted(found.items())]


def state(db, owner, project_id):
    """This person's values of one project with all their deletion marks, as they travel (``data.shared_marks``:
    a deletion that can still be undone is not among them).
    """
    marks = [
        [package, when.isoformat()]
        for package, when in sorted(data.shared_marks(db, owner).items())
        if PACKAGE_ID_RE.fullmatch(package) and data.in_range(when)
    ]
    rows = db.execute(
        select(
            PackageData.package_id, PackageData.data_version, PackageData.key, PackageData.value, PackageData.changed_at
        ).where(PackageData.owner == owner, PackageData.project_id == project_id)
    ).all()
    return {'erased': marks, 'groups': _stored(rows)}


def merge_marks(a, b):
    """Two lists of deletion marks joined: the later time of each add-on, the newest ``MAX_ERASED`` of them."""
    erased = {}
    for package, when in (*a, *b):
        erased[package] = max(when, erased.get(package, when))
    newest = sorted(erased.items(), key=lambda item: (item[1], item[0]), reverse=True)[: data.MAX_ERASED]
    return [[package, when] for package, when in sorted(newest)]


def merge_states(a, b):
    """Two states of one project joined: the same result in whatever order devices meet (see the module text).

    A group may hold more than ``data.MAX_KEYS`` values then; ``merge_into`` stores no such group."""
    marks = merge_marks(a['erased'], b['erased'])
    erased = dict(marks)
    sides = {}
    for state_ in (a, b):
        for package, version, rows in state_['groups']:
            floor = erased.get(package)
            live = [
                row
                for row in rows
                if (floor is None or row[2] > floor) and not data.expired(row[0], data.encode(row[1]))
            ]
            if live:
                sides.setdefault(package, []).append((version, live))
    groups = []
    for package, found in sorted(sides.items()):
        top = max(version for version, _ in found)
        keys = {}
        for version, rows in found:
            if version != top:
                continue
            for key, value, when in rows:
                known = keys.get(key)
                if known is None or (when, _canon(value)) > (known[2], _canon(known[1])):
                    keys[key] = [key, value, when]
        groups.append([package, top, sorted(keys.values())])
    return {'erased': marks, 'groups': groups}


def _apply_marks(db, owner, wanted):
    """Store the deletion marks and delete what they cover in every project; returns the add-ons that lost values."""
    have = data.final_marks(db, owner)
    lost = set()
    for package, when in wanted:
        at = datetime.fromisoformat(when)
        if package not in have:
            db.add(PackageErased(owner=owner, package_id=package, erased_at=at))
        elif at > have[package]:
            db.get(PackageErased, (owner, package)).erased_at = at
        else:
            continue
        db.flush()
        covered = delete(PackageData).where(
            PackageData.owner == owner, PackageData.package_id == package, PackageData.changed_at <= at
        )
        if db.execute(covered).rowcount:
            lost.add(package)
    names = {package for package, _ in wanted}
    gone = [package for package in have if package not in names]
    if gone:
        db.execute(delete(PackageErased).where(PackageErased.owner == owner, PackageErased.package_id.in_(gone)))
    db.flush()
    return lost


def merge_into(db, owner, project_id, incoming, crowded=None):
    """Join what another device holds for this project into what is stored here.

    Returns the add-ons whose values here changed (to void commands that read them before). The caller owns the
    transaction and holds ``data.GUARD`` until it has counted the change (``data.note_moved``). Nothing is done
    for a project that is not this person's. ``crowded`` (a set) gets the add-ons whose values of both devices
    together are too many: they stay as they are on each device.
    """
    data._tables(db)
    if db.query(Project.id).filter_by(id=project_id, owner=owner).first() is None:
        return set()
    incoming = normalize(incoming)
    changed = data.settle(db, owner)
    held = {package: when.isoformat() for package, when in data.held_marks(db, owner).items()}
    mine = state(db, owner, project_id)
    marks = merge_marks(mine['erased'], incoming['erased'])
    changed |= _apply_marks(db, owner, marks)
    if changed:
        mine = state(db, owner, project_id)  # values were deleted, here or in other projects
    mine['erased'] = marks
    # A deletion held here keeps what it covers away while it can be undone, without travelling.
    arriving = [
        [package, version, [row for row in rows if package not in held or row[2] > held[package]]]
        for package, version, rows in incoming['groups']
    ]
    merged = merge_states(mine, {**incoming, 'groups': [group for group in arriving if group[2]]})
    have = {package: (version, rows) for package, version, rows in mine['groups']}
    for package, version, rows in merged['groups']:
        if package in have and _canon(have[package]) == _canon((version, rows)):
            continue
        if len(rows) > data.MAX_KEYS:
            if crowded is not None:
                crowded.add(package)
            continue
        db.execute(
            delete(PackageData).where(
                PackageData.owner == owner, PackageData.package_id == package, PackageData.project_id == project_id
            )
        )
        db.add_all(
            PackageData(
                owner=owner,
                package_id=package,
                project_id=project_id,
                key=key,
                data_version=version,
                value=data.encode(value),
                changed_at=datetime.fromisoformat(when),
            )
            for key, value, when in rows
        )
        changed.add(package)
    db.flush()
    return changed
