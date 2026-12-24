"""Where add-ons keep their data and permissions.

Data is kept by person, package, project and key, never by installed version: removing an add-on and
installing it again finds the same values; deleting the project or the account deletes them. All rows of one
person, package and project carry the same data version.

Permissions are local to this device and are never part of a backup or device sync. The values are part of
the person's backup (``myai.backup_archive``) and come back without the add-on installed.

Deleting all values of an add-on (``erase``) leaves one small mark per person and add-on, the time of the
deletion: a value written at or before it is gone wherever the mark reaches (device sync,
``myai.app.packages.data_sync``), a value written after it stays. A value written after a deletion is always
stamped later than the mark, whatever the clock says.

While a deletion can still be undone (``erase`` with ``until``) its mark is held (PackageHeld): in force on this
device only, never sent and never in a backup, so a value that only another device has is not deleted there before
the time for „Rückgängig“ is over. The marks that travel (PackageErased, ``shared_marks``) stay as they were, and
the deletion pushes none of them out (``MAX_ERASED``) before it is final. Undoing it (``restore``) only ends the
hold, in the same transaction that writes the values back; a mark that came from another device meanwhile stays in
force. Once the undo is over, or after a restart, the held mark travels and becomes a stored one (``settle``).

Values with a time limit (keys that start with ``SHORT``) hold data of a service that may be kept only a while (the YouTube rules:
30 days): the value names the day it was fetched (``{"ab": "JJJJ-MM-TT", …}``). After ``KEEP_DAYS`` days it counts as gone
everywhere (reading, the device sync, a restore) and ``purge_expired`` deletes it; a backup never holds such a value. The day is in the
value, not in the row's time, so a sync or a restore never extends it. A copy of a project leaves such values out.

The caller opens the session and owns the transaction. The tables are made on first use.
"""

from datetime import date, datetime, timedelta
import json
import re
import secrets
from threading import RLock
from time import monotonic
from weakref import WeakSet

from sqlalchemy import delete, func, select

from myai.base.database import PackageData, PackageErased, PackageGrant, PackageHeld, Project, utcnow_naive

KEY_RE = re.compile(r'[a-z][a-z0-9-]{0,31}')
MAX_VALUE_BYTES = 4096
# Per person, package and project. An emptied key still counts (the device sync needs it), so a Vorhaben in use for years
# needs room for what was removed; the sync and the backup carry the values only as far as their byte limits let them.
MAX_KEYS = 4000
MAX_DATA_VERSION = 10_000
MAX_ERASED = 50  # deletion marks per person; the oldest go first
# A held mark travels only this long after its undo is over: an undo that is being saved at the last moment never
# meets an export that already counts the deletion as final.
GRACE = 60
_TICK = timedelta(microseconds=1)
SHORT = 'f30-'  # the beginning of the keys that are kept only ``KEEP_DAYS`` days
KEEP_DAYS = 30
# The times that travel between devices (data_sync) and are accepted from a backup lie in this range. Times written
# here never leave it: a clock outside it, or a stamp one tick after the end, would otherwise stop the whole sync.
EARLIEST, LATEST = datetime(2000, 1, 1), datetime(8999, 12, 31, 23, 59, 59)


class DataError(ValueError):
    """A key or value that cannot be stored, or data of another data version."""


_ready = WeakSet()  # engines whose tables were checked

# Values that arrive from another device (data_sync) change what a running command has read. A command stores
# its result only while ``moved`` is what it started with, checked while holding ``GUARD``, which the device
# sync also holds while it writes and counts.
GUARD = RLock()
_moved = {}
_BOOT = secrets.token_hex(8)  # this run of MyAI: a deletion held by an earlier run is final (PackageHeld.boot)


def moved(owner, package_id):
    """How often values of this person and add-on were changed by another device since this process started."""
    return _moved.get((owner, package_id), 0)


def note_moved(owner, package_id):
    _moved[owner, package_id] = moved(owner, package_id) + 1


def _tables(db):
    engine = db.get_bind()
    if engine in _ready:
        return
    connection = db.connection()
    for table in (PackageData.__table__, PackageGrant.__table__, PackageErased.__table__, PackageHeld.__table__):
        table.create(connection, checkfirst=True)
    _ready.add(engine)


def encode(value):
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError) as exc:
        raise DataError('value') from exc
    if len(text.encode()) > MAX_VALUE_BYTES:
        raise DataError('value')
    return text


def check_stored(text):
    """Raise DataError unless ``text`` is a value exactly as ``encode`` writes it (e.g. from a backup)."""
    if type(text) is not str:
        raise DataError('value')
    try:
        value = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise DataError('value') from exc
    if encode(value) != text:
        raise DataError('value')


def today():
    from myai import upkeep

    return date.fromtimestamp(upkeep.clock())


def expired(key, text, now=None):
    """Whether a stored value of a key with a time limit is past it. A value without a readable day, or one dated in the
    future (a wrong clock must not extend the time), counts as past it. Every other key never expires."""
    if not key.startswith(SHORT) or text == 'null':
        return False
    try:
        day = date.fromisoformat(json.loads(text)['ab'])
    except (ValueError, KeyError, TypeError, RecursionError):
        return True
    age = ((now or today()) - day).days
    return not -1 <= age < KEEP_DAYS


def purge_expired(db):
    """Delete every value past its time, of all people; returns how many."""
    _tables(db)
    rows = db.scalars(select(PackageData).where(PackageData.key.like(f'{SHORT}%'))).all()
    now = today()
    gone = [row for row in rows if expired(row.key, row.value, now)]
    for row in gone:
        db.delete(row)
    db.flush()
    return len(gone)


def _key(key):
    if type(key) is not str or not KEY_RE.fullmatch(key):
        raise DataError('key')
    return key


def in_range(when):
    return EARLIEST <= when <= LATEST


def _after(when):
    """The first time after ``when`` inside the range; at the end of the range there is no later time."""
    return LATEST if when >= LATEST else max(when + _TICK, EARLIEST)


def _stamp(db, owner, package_id, *replaced):
    """Stamp after deletion marks and any overwritten values, even if the clock runs behind."""
    stamp = min(max(utcnow_naive(), EARLIEST), LATEST)
    marked = db.scalars(
        select(PackageErased.erased_at).where(
            PackageErased.owner == owner,
            PackageErased.package_id == package_id,
        )
    ).all()
    held = db.scalars(
        select(PackageHeld.erased_at).where(PackageHeld.owner == owner, PackageHeld.package_id == package_id)
    ).all()
    for when in (*replaced, *marked, *held):
        stamp = max(stamp, _after(when))
    return stamp


def final_marks(db, owner):
    """``{package id: time of the last deletion}`` of a person, of the deletions that are final (PackageErased)."""
    _tables(db)
    rows = db.execute(select(PackageErased.package_id, PackageErased.erased_at).where(PackageErased.owner == owner))
    return {package_id: erased_at for package_id, erased_at in rows}


def _holds(db, owner):
    return db.scalars(select(PackageHeld).where(PackageHeld.owner == owner)).all()


def _travels(row, now):
    return row.boot != _BOOT or now >= row.until + GRACE


def _joined(found, package_id, when):
    found[package_id] = max(when, found.get(package_id, when))


def marks(db, owner):
    """``{package id: time of the last deletion}`` of a person as in force on this device, held deletions included."""
    found = final_marks(db, owner)
    for row in _holds(db, owner):
        _joined(found, row.package_id, row.erased_at)
    return found


def shared_marks(db, owner):
    """The marks the other devices and a backup may get: no held deletion before its undo is over; the newest
    ``MAX_ERASED`` (ties by package id, as ``keep_marks``)."""
    found = final_marks(db, owner)
    now = monotonic()
    for row in _holds(db, owner):
        if _travels(row, now):
            _joined(found, row.package_id, row.erased_at)
    return dict(sorted(found.items(), key=lambda item: (item[1], item[0]), reverse=True)[:MAX_ERASED])


def held_marks(db, owner):
    """``{package id: mark}`` of the deletions still held on this device (in force here only)."""
    return {row.package_id: row.erased_at for row in _holds(db, owner)}


def settle(db, owner):
    """Held deletions whose undo is over (or of an earlier run) become final marks; returns the add-ons that lost
    values to them (normally none: the values went with the deletion)."""
    _tables(db)
    now = monotonic()
    lost = set()
    for row in _holds(db, owner):
        if _travels(row, now):
            if _final(db, owner, row.package_id, row.erased_at):
                lost.add(row.package_id)
            db.delete(row)
    db.flush()
    keep_marks(db, owner)
    return lost


def _final(db, owner, package_id, at):
    """Store ``at`` as the final mark of this add-on unless a later one is there; delete what it covers."""
    mark = db.get(PackageErased, (owner, package_id))
    if mark is None:
        db.add(PackageErased(owner=owner, package_id=package_id, erased_at=at))
    elif at > mark.erased_at or not in_range(mark.erased_at):
        mark.erased_at = at
    db.flush()
    covered = delete(PackageData).where(
        PackageData.owner == owner, PackageData.package_id == package_id, PackageData.changed_at <= at
    )
    return bool(db.execute(covered).rowcount)


def _group(owner, package_id, project_id):
    return (
        PackageData.owner == owner,
        PackageData.package_id == package_id,
        PackageData.project_id == project_id,
    )


def stored(db, owner, package_id, project_id):
    """``(data version or None, {key: value})`` of one person, package and project."""
    _tables(db)
    rows = db.execute(
        select(PackageData.key, PackageData.value, PackageData.data_version).where(
            *_group(owner, package_id, project_id)
        )
    ).all()
    if not rows:
        return None, {}
    versions = {row.data_version for row in rows}
    if len(versions) != 1:
        raise DataError('data version')
    now = today()
    return versions.pop(), {row.key: json.loads(row.value) for row in rows if not expired(row.key, row.value, now)}


def times(db, owner, package_id, project_id):
    """``{key: when it last changed}`` of one person, package and project (UTC, without zone)."""
    _tables(db)
    rows = db.execute(
        select(PackageData.key, PackageData.changed_at).where(*_group(owner, package_id, project_id))
    ).all()
    return {row.key: row.changed_at for row in rows}


def _version(db, owner, package_id, project_id):
    """The stored data version and number of keys, rejecting mixed formats."""
    query = select(func.min(PackageData.data_version), func.max(PackageData.data_version), func.count()).where(
        *_group(owner, package_id, project_id)
    )
    lowest, highest, keys = db.execute(query).one()
    if lowest != highest:
        raise DataError('data version')
    return highest, keys


def put(db, owner, package_id, project_id, data_version, key, value):
    """Set one value. Refused when the stored values have another data version."""
    _tables(db)
    text = encode(value)
    current, keys = _version(db, owner, package_id, project_id)
    if current is not None and current != data_version:
        raise DataError('data version')
    row = db.get(PackageData, (owner, package_id, project_id, _key(key)))
    if row is None:
        if keys >= MAX_KEYS:
            raise DataError('too many keys')
        db.add(
            PackageData(
                owner=owner,
                package_id=package_id,
                project_id=project_id,
                key=key,
                data_version=data_version,
                value=text,
                changed_at=_stamp(db, owner, package_id),
            )
        )
    else:
        row.value, row.data_version = text, data_version
        row.changed_at = _stamp(db, owner, package_id, row.changed_at)
    db.flush()


def key_values(db, package_id, key, data_version, owner=None):
    """``[(owner, project id, project name, value)]`` of every Vorhaben that keeps ``key`` for this add-on (one person
    only with ``owner``); an emptied value is left out. For what runs by itself (``myai.package_runs``)."""
    _tables(db)
    query = (
        select(PackageData.owner, PackageData.project_id, Project.name, PackageData.value)
        .join(Project, (Project.id == PackageData.project_id) & (Project.owner == PackageData.owner))
        .where(
            PackageData.package_id == package_id,
            PackageData.key == key,
            PackageData.data_version == data_version,
            Project.package_id == package_id,
        )
        .order_by(PackageData.owner, PackageData.project_id)
    )
    if owner is not None:
        query = query.where(PackageData.owner == owner)
    found = [(who, project, name, json.loads(text)) for who, project, name, text in db.execute(query)]
    return [row for row in found if row[3] is not None]


def owned(db, owner):
    """Every value of a person, for the backup: rows by package, project and key."""
    _tables(db)
    query = select(PackageData).where(PackageData.owner == owner)
    query = query.where(~PackageData.key.like(f'{SHORT}%'))  # data with a time limit never goes into a backup
    return db.scalars(query.order_by(PackageData.package_id, PackageData.project_id, PackageData.key)).all()


def projects_with_values(db, owner):
    """Ids of the projects a person keeps values in, without reading them (the backup dialog names them)."""
    _tables(db)
    return set(db.scalars(select(PackageData.project_id).where(PackageData.owner == owner).distinct()))


def erased(db, owner):
    """Only final deletion marks travel in a backup."""
    return [
        PackageErased(owner=owner, package_id=package_id, erased_at=when)
        for package_id, when in sorted(shared_marks(db, owner).items())
    ]


def entries(db, owner):
    """``{package id: number of stored values}`` of a person, over all projects."""
    _tables(db)
    query = select(PackageData.package_id, func.count()).where(PackageData.owner == owner)
    return {package_id: count for package_id, count in db.execute(query.group_by(PackageData.package_id))}


def erase(db, owner, package_id, until=None):
    """Delete every value of one person and package (all projects) in the caller's transaction.

    Returns the deleted rows as ``(project id, key, data version, value, changed at)`` for ``restore``. When
    there were any, the deletion is marked (``marks``) so that it reaches the other devices; with ``until``
    (``monotonic``) it is held until then and can be undone, and the mark travels only afterwards.
    """
    _tables(db)
    settle(db, owner)
    where = PackageData.owner == owner, PackageData.package_id == package_id
    rows = db.execute(
        select(
            PackageData.project_id, PackageData.key, PackageData.data_version, PackageData.value, PackageData.changed_at
        )
        .where(*where)
        .order_by(PackageData.project_id, PackageData.key)
    ).all()
    db.execute(delete(PackageData).where(*where))
    if rows:
        held = db.get(PackageHeld, (owner, package_id))
        if held is not None:
            # A deletion before that is still held is final now: its undo is replaced by this one.
            _final(db, owner, package_id, held.erased_at)
            keep_marks(db, owner)
            db.delete(held)
            db.flush()
        at = _new_mark(db, owner, package_id, _after(max(row.changed_at for row in rows)))
        if until is None:
            _final(db, owner, package_id, at)
            keep_marks(db, owner)
        else:
            db.add(PackageHeld(owner=owner, package_id=package_id, erased_at=at, boot=_BOOT, until=until))
            db.flush()
    return [tuple(row) for row in rows]


def _new_mark(db, owner, package_id, at):
    """The time of a new deletion: never earlier than now or ``at``, later than the final mark it replaces."""
    at = min(max(at, utcnow_naive(), EARLIEST), LATEST)
    mark = db.get(PackageErased, (owner, package_id))
    return at if mark is None else max(at, _after(mark.erased_at))


def keep_marks(db, owner):
    """At most ``MAX_ERASED`` marks per person: the newest stay (ties by package id, the same on every device)."""
    rows = db.execute(
        select(PackageErased.package_id)
        .where(PackageErased.owner == owner)
        .order_by(PackageErased.erased_at.desc(), PackageErased.package_id.desc())
        .offset(MAX_ERASED)
    ).scalars().all()  # fmt: skip
    if rows:
        db.execute(delete(PackageErased).where(PackageErased.owner == owner, PackageErased.package_id.in_(rows)))


def restore(db, owner, package_id, rows):
    """Write rows from ``erase`` back exactly as they were, times included, while the deletion is held; returns how
    many came back. Ends the hold in the same transaction, so nothing of the deletion reaches the other devices.

    Refused when the person has stored new values for the package since or the deletion is no longer held. Rows
    of a project that no longer exists are left out, and so are rows that a deletion from another device covers.
    """
    _tables(db)
    if entries(db, owner).get(package_id):
        raise DataError('newer values')
    now = monotonic()
    ended = db.execute(
        delete(PackageHeld).where(
            PackageHeld.owner == owner,
            PackageHeld.package_id == package_id,
            PackageHeld.boot == _BOOT,
            PackageHeld.until > now,
        )
    )
    if not ended.rowcount:
        raise DataError('not held')
    shared = final_marks(db, owner).get(package_id)
    projects = set(db.scalars(select(Project.id).where(Project.owner == owner)))
    kept = [row for row in rows if row[0] in projects and (shared is None or row[4] > shared)]
    db.add_all(
        PackageData(
            owner=owner,
            package_id=package_id,
            project_id=project_id,
            key=key,
            data_version=version,
            value=value,
            changed_at=when,
        )
        for project_id, key, version, value, when in kept
    )
    db.flush()
    return len(kept)


def forget_project(db, owner, project_id):
    """A project is being deleted: the add-on data kept in it goes with it."""
    _tables(db)
    db.execute(delete(PackageData).where(PackageData.owner == owner, PackageData.project_id == project_id))


def grant(db, owner, package_id):
    """``(package version, token)`` of the person's permission, or None."""
    _tables(db)
    row = db.get(PackageGrant, (owner, package_id))
    return None if row is None else (row.package_version, row.token)


def allow(db, owner, package_id, package_version):
    """A new permission with a new token, replacing an earlier one."""
    _tables(db)
    token = secrets.token_hex(16)
    db.merge(
        PackageGrant(
            owner=owner, package_id=package_id, package_version=package_version, token=token, granted_at=utcnow_naive()
        )
    )
    db.flush()
    return package_version, token


def withdraw(db, *, owner=None, package_id=None):
    """Remove the permissions of a person, of a package, or of one person for one package."""
    _tables(db)
    conditions = []
    if owner is not None:
        conditions.append(PackageGrant.owner == owner)
    if package_id is not None:
        conditions.append(PackageGrant.package_id == package_id)
    if not conditions:
        raise ValueError('withdraw()')
    db.execute(delete(PackageGrant).where(*conditions))


def forget_owner(db, owner):
    """A deleted account: its permissions and every value it kept go with it."""
    withdraw(db, owner=owner)
    db.execute(delete(PackageData).where(PackageData.owner == owner))
    db.execute(delete(PackageErased).where(PackageErased.owner == owner))
    db.execute(delete(PackageHeld).where(PackageHeld.owner == owner))
