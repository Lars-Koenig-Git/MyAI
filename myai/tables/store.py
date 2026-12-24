"""The table files of a project (14a): file version, prepared table, and who may read which.

Keys, kept apart:

- ``revision`` (SHA-256 of the original's bytes) and ``sheet_key`` (the sheet's own id in the workbook) name a
  table for good: the same on every device and after a restore. The same content opened again is the same version,
  the same name with other content a new one (``version`` counts them for the display only).
- ``ProjectTable``: this device's binding of one revision and sheet to one project of one person, with the uploads
  it was opened from there. It is reachable while one of them still lies in the project; the same file in another
  project stays unreachable there. ``ProjectTable.prepared`` names the prepared file (``<folder>/<prepared>.sqlite``),
  shared by the person's projects with the same content and sheet and always rebuilt from the original.
- an access key (``grant``): short-lived (``GRANT_SECONDS`` after its last use, gone with a restart) and bound to
  person, project and binding. Only this goes to a page or an add-on. Every read checks it and the
  project's file again; a key whose file left the project is dropped.

Sheets keep their key, rows their number in the original and columns their position there, so that every cell
keeps its coordinate. Prepared files are SQLCipher with a key of their own, derived from the profile's, in a protected
profile (``brain_database.table_opener``, format 4). They belong to no backup and no device sync; neither do the rows
of ``project_tables``. Part files of an interrupted import and files without a table are removed by ``tidy``.

Preparing a file and working out a reading run as jobs (A3, ``myai.tables.jobs``): a read never prepares anything
itself; it starts the job or joins it and answers at once with ``Preparing`` (409 and the job).

How a table is read (A2, ``myai.tables.reading``) belongs to the project: ``project_table_choices`` (which reading a
table follows, none for MyAI's proposal) and ``project_table_readings`` (unchanging versions by content), written
by ``write`` in the transaction of the command that changed them. A reading stays when its file, the add-on, its
permission or its data go, and goes with the project or the account (``forget_kept``) and with „Alle Dateien
löschen“ on every device (``clear_readings``). Both travel with device sync and the backup (``myai.tables.sync``),
as do the table directory (``myai.tables.files``) and which file replaced which (``project_table_updates``; „Rückgängig“
empties ``to_revision`` instead of deleting the row, so that the other device lets go too).
Each reading has its layer in the prepared file (``reading.build``), made in turn with the imports.
"""

from contextlib import closing, contextmanager, nullcontext
import json
import logging
from pathlib import Path
import re
from secrets import token_urlsafe
from threading import Lock
from types import SimpleNamespace
from time import monotonic, sleep
from uuid import uuid4


from myai.base.database import (
    Project,
    ProjectSource,
    ProjectTable,
    ProjectTableChoice,
    ProjectTableCleared,
    ProjectTableReading,
    ProjectTableUpdate,
    utcnow_naive,
)
from . import carry, prepare as preparing, query, reading, source, summary
from .sync import MAX_STAMP
from .prepare import TableError

MAX_SOURCE_BYTES = 4 * 1024 * 1024  # as myai.project_sources: A1 opens what a project file may be today
GRANT_SECONDS = 3600
MAX_ROWS = 500
SUFFIX = '.sqlite'
# How long an import waits for its turn (``Turn``) before it ends with a sentence; waiting holds no thread.
MAX_WAIT_SECONDS = 600
# How long a read waits for a job it started (``_awaited``) before it answers with ``Preparing``.
QUICK_SECONDS = 0.1
_BUSY = 'Es wird schon eine Datei gelesen. Bitte öffne die nächste, wenn sie fertig ist.'
_CROWDED = 'Gerade werden viele Dateien gelesen. Bitte öffne die Tabelle gleich noch einmal.'
KINDS = {'.csv': 'csv', '.xlsx': 'xlsx'}
_KEY = re.compile(r'[A-Za-z0-9_-]{20,64}\Z')
_ID = re.compile(r'[0-9a-f]{32}\Z')
logger = logging.getLogger(__name__)

_lock = Lock()
_building = {}  # prepared file id: Lock, so that one import runs per prepared file
_binding = {}  # prepared file id: imports between start and binding; ``tidy`` leaves these files alone
_looking = set()  # people whose file is read and looked into right now (``_looking_at``)
_grants = {}  # access key: (owner, project, binding id, expiry)
_uploads = None


def use_uploads(handler):
    """The application's upload handler: where the originals are read when a prepared file must be rebuilt."""
    global _uploads
    _uploads = handler


def folder():
    from myai.engine.constants import DATA_DIR

    return Path(DATA_DIR) / 'tables'


def _path(table_id):
    return folder() / f'{table_id}{SUFFIX}'


def _opener():
    from myai.app.brain_database import table_opener

    return table_opener()


def _session():
    from myai.base import database

    return database.SessionLocal()


def table_kind(name):
    """'csv' or 'xlsx' for a file MyAI can open as a table, else None."""
    return KINDS.get(Path(name or '').suffix.lower())


def _owned(db, owner, project_id):
    return db.query(Project.id).filter_by(id=project_id, owner=owner).one_or_none() is not None


def _source(db, owner, project_id, reference):
    """The name of the file ``reference`` names in the person's own project, or None when it does not lie there: an
    upload of a project file (``ProjectSource``), or ``file:<revision>`` of the table directory (``files``) whose
    bytes lie on this device."""
    from . import files

    if type(reference) is not str or not _owned(db, owner, project_id):
        return None
    revision = files.revision_of(reference)
    if revision is not None:
        found = files.entry(db, owner, project_id, revision)
        return found.name if found is not None and files.local(db, owner, revision) else None
    found = db.query(ProjectSource).filter_by(project_id=project_id, kind='file', reference=reference).one_or_none()
    return None if found is None else found.title


def _present(db, row):
    """``{reference: name}`` of the files ``row`` was opened from that still lie in its project."""
    from . import files

    if not _owned(db, row.owner, row.project_id):
        return {}
    references = list(row.uploads or [])
    uploads = [reference for reference in references if files.revision_of(reference) is None]
    present = dict(
        db.query(ProjectSource.reference, ProjectSource.title).filter(
            ProjectSource.project_id == row.project_id,
            ProjectSource.kind == 'file',
            ProjectSource.reference.in_(uploads),
        )
    )
    for reference in references:
        if reference not in present and files.revision_of(reference) is not None:
            name = _source(db, row.owner, row.project_id, reference)
            if name is not None:
                present[reference] = name
    return present


def _reachable(db, row):
    """The file through which ``row`` is still reachable in its project (the last opened first), or None."""
    present = _present(db, row)
    return next((reference for reference in reversed(row.uploads or []) if reference in present), None)


def _original(handler, owner, reference):
    """The bytes of the file ``reference`` names (``files.Original``): an upload, or a file of the table directory
    (``files.read``), which may be large and is then read part by part."""
    from . import files

    revision = files.revision_of(reference)
    if revision is not None:
        return files.read(owner, revision, handler)
    return files.Original(upload_bytes(handler, owner, reference, MAX_SOURCE_BYTES))


def upload_bytes(handler, owner, upload, limit):
    from myai.base.atomic_io import read_file_bytes

    gone = TableError('Die Originaldatei ist nicht mehr da. Bitte lade sie noch einmal hoch.', 404)
    if handler is None or not handler.validate_upload_id(upload):
        raise gone
    info = handler.reserve_upload(upload, owner=owner, allow_admin=False)
    if not info or not info.get('path') or info.get('owner') != owner or not handler._inside_upload_dir(info['path']):
        raise gone
    try:
        return read_file_bytes(info['path'], limit=limit)
    except FileNotFoundError:
        raise gone from None
    except ValueError:
        raise TableError('Tabellen dürfen hier höchstens 4 MB groß sein.', 413) from None


def _key(prepared):
    """The key of one prepared file (``brain_database.table_key``), None in an unprotected profile."""
    from myai.app.brain_database import table_key

    return table_key(prepared)


def _build(row, original, cancel=None, progress=None):
    """Prepare sheet ``row.sheet`` of ``original`` (``files.Original``); refused when that sheet no longer carries ``row.sheet_key``.

    With ``progress`` (a job) it hears how far the work got, and on the PC the work runs in a child process
    (``worker``); otherwise, and on the phone, here with the same function (``source.build``)."""
    from . import files, jobs

    kind = table_kind(row.name)
    if _sheets(kind, original)[row.sheet][1] != row.sheet_key:
        raise TableError('Die Blätter dieser Datei passen nicht mehr. Bitte öffne sie noch einmal.', 409)
    target = _path(row.prepared)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = {
        'revision': row.revision,
        'sheet_key': row.sheet_key,
        'sheet_name': row.sheet_name or '',
        'line': 'record' if kind == 'csv' else 'row',
    }
    budget = 'pc' if original.size > files.LARGE_BYTES else 'normal'  # a large file opens only on the PC
    seconds = preparing.limit(budget, 'seconds')
    if progress is None:
        watch = preparing.Watch(cancel, seconds=seconds)
        return source.build(kind, original.whole(), row.sheet, target, _opener(), watch=watch, meta=meta, budget=budget)
    progress.report('reading', 0, 0)
    if jobs.processes():
        from . import worker

        summary = worker.build(
            kind,
            original,
            row.sheet,
            target,
            key=_key(row.prepared),
            meta=meta,
            budget=budget,
            cancel=cancel or (lambda: False),
            report=lambda rows, cells: progress.report('reading', rows, cells),
        )
    else:
        watch = preparing.Watch(
            cancel, seconds=seconds, report=lambda watch: progress.report('reading', watch.rows, watch.cells)
        )
        summary = source.build(
            kind, original.whole(), row.sheet, target, _opener(), watch=watch, meta=meta, budget=budget
        )
    progress.report('reading', summary['rows'], summary['rows'] * summary['columns'])
    return summary


def _meta(connection):
    return dict(connection.execute('SELECT key, value FROM meta').fetchall())


def _recover(path):
    """Roll back what a stopped write (a layer, ``Table._writing``) left half done: SQLite does it when the file is
    opened writable, with its journal. Called holding the building lock, so no write of this process runs; False
    when that fails (the file is then prepared anew).

    Assumes one MyAI process per profile (the profile lock of ``server.py``): a journal not rolled back here belongs
    to no live write. A second process writing the same file could lose its journal or its file to ``tidy``."""
    journal = preparing.journal(path)
    if not journal.exists():
        return True
    try:
        with closing(_opener()(path)) as connection:
            connection.execute('SELECT count(*) FROM meta').fetchone()  # a hot journal is rolled back here
    except Exception:
        logger.warning('Eine unterbrochene Tabellen-Lesart ließ sich nicht zurückrollen.', exc_info=True)
        return False
    # Still there: a journal SQLite does not need (never written to the end before the stop). The file is whole.
    journal.unlink(missing_ok=True)
    return True


def _usable(row):
    """Whether the prepared file of ``row`` is there, readable and of this format, revision and sheet."""
    path = _path(row.prepared)
    if not path.is_file():
        return False
    try:
        with closing(_opener()(path, read_only=True)) as connection:
            meta = _meta(connection)
    except Exception:
        return False
    return (
        meta.get('format') == str(preparing.FORMAT)
        and meta.get('revision') == row.revision
        and meta.get('sheet_key') == row.sheet_key
    )


def _sheets(kind, original):
    """The visible sheets of ``original`` (``files.Original``); a large workbook is looked into part by part."""
    return source.sheets(kind, original.file())


def _building_lock(prepared):
    with _lock:
        return _building.setdefault(prepared, Lock())


# ---------------------------------------------------------------- Taking turns


class Waiting(Exception):
    """Not this turn's go yet: a job waits without a thread until the line starts it again (``Turn.on_go``)."""


class Preparing(TableError):
    """The prepared file or a reading's layer is being made by ``job`` (``myai.tables.jobs``); the same read works
    when the job is done (409)."""

    def __init__(self, job, message):
        super().__init__(message, 409)
        self.job = job


class Turn:
    """One job's place in the line of imports (opening a file, building it anew, working out a reading).

    Imports run one at a time: Python gains nothing from running them side by side, and SQLite, which lets go of the
    interpreter at every step, would wait for the others each time (three at once took twenty times as long). People
    take turns: after one person's import the next waiting person goes first. Each person has at most one import
    running and one waiting; one more is refused at once (429). A job waits without a thread; when its turn comes the
    line calls ``on_go()``. Whoever makes a Turn calls ``leave()`` when done; it is safe to call more than once.
    """

    def __init__(self, owner):
        self.owner = owner
        self.state = 'new'  # waiting, running, done
        self.on_go = None  # called (outside the line's lock) when a waiting turn gets its go
        self.job = None  # the job (``myai.tables.jobs``) this turn is for: it hears how far the work got

    def enter(self):
        """True when it is this turn's go (it holds the line until ``leave``); else it waits in line."""
        return _line.enter(self)

    def leave(self):
        _line.leave(self)

    def _waiting(self, cancel=None):
        """Yields while it is not this turn's go; Cancelled when ``cancel()`` says so, TableError (503) after
        ``MAX_WAIT_SECONDS``, and then the turn has left the line."""
        deadline = monotonic() + MAX_WAIT_SECONDS
        try:
            while not self.enter():
                if cancel is not None and cancel():
                    raise preparing.Cancelled()
                if monotonic() > deadline:
                    raise TableError(_CROWDED, 503)
                yield
        except BaseException:
            self.leave()
            raise

    def wait_here(self, cancel=None):
        """Wait for this turn's go in the caller's own thread (``_waiting``)."""
        for _ in self._waiting(cancel):
            sleep(0.1)


class _Line:
    def __init__(self):
        self._lock = Lock()
        self.running = None
        self.waiting = []
        self._last = None  # whose import ran last

    def enter(self, turn):
        with self._lock:
            if turn.state == 'running':
                return True
            if turn.state == 'waiting':
                return False
            if self.running is None and not self.waiting:
                turn.state, self.running = 'running', turn
                return True
            if any(other.owner == turn.owner for other in self.waiting):
                raise TableError(_BUSY, 429)
            turn.state = 'waiting'
            self.waiting.append(turn)
            return False

    def waits(self, owner):
        with self._lock:
            return any(other.owner == owner for other in self.waiting)

    def leave(self, turn):
        following = None
        with self._lock:
            if self.running is turn:
                self._last, self.running = turn.owner, None
                if self.waiting:
                    following = next((other for other in self.waiting if other.owner != self._last), self.waiting[0])
                    self.waiting.remove(following)
                    following.state, self.running = 'running', following
            elif turn in self.waiting:
                self.waiting.remove(turn)
            turn.state = 'done'
        if following is not None and following.on_go is not None:
            following.on_go()


_line = _Line()


def _ready(row, original, cancel=None, turn=None):
    """Make sure the prepared file of ``row`` is there, building it from ``original`` once, in turn (``Turn``).

    With ``turn`` (a job's) one that must wait raises Waiting and keeps its place; without it, it waits here. The
    turn's job hears how far the work got."""
    if _usable(row):
        return
    if turn is None:
        turn = Turn(row.owner)
        turn.wait_here(cancel)
    elif not turn.enter():
        raise Waiting()
    try:
        with _building_lock(row.prepared):
            if not (_recover(_path(row.prepared)) and _usable(row)):
                try:
                    _build(row, original, cancel, turn.job)
                except BaseException:
                    # Cancelled or refused just as the work got done: nothing of it stays (it was not usable before).
                    _path(row.prepared).unlink(missing_ok=True)
                    raise
    finally:
        turn.leave()


@contextmanager
def _looking_at(owner):
    """One file of a person at a time is read and looked into (its sheets) before its turn; refused (429) like a
    further import while one is waiting."""
    with _lock:
        if owner in _looking or _line.waits(owner):
            raise TableError(_BUSY, 429)
        _looking.add(owner)
    try:
        yield
    finally:
        with _lock:
            _looking.discard(owner)


def file_name(owner, project_id, reference):
    """The name of the file ``reference`` (an upload or ``file:<revision>``) in the person's project, or None when it
    does not lie there."""
    with _session() as db:
        return _source(db, owner, project_id, reference)


def _full(db, owner, project_id, revision, sheet_key):
    """TableError (413) when the project already has ``MAX_TABLES`` tables and this would be one more."""
    tables = db.query(ProjectTable).filter_by(owner=owner, project_id=project_id)
    if tables.filter_by(revision=revision, sheet_key=sheet_key).first() is None and tables.count() >= MAX_TABLES:
        raise TableError(f'Dieses Projekt hat schon {MAX_TABLES} Tabellen. Entferne eine, um eine neue zu öffnen.', 413)


def file_state(owner, project_id, upload):
    """How a file of the project's table directory is on this device, as „Dateien“ says it: ``{'state', 'note'}``,
    or None when it is not in the project (a page asks after it could not open the file)."""
    from . import files

    with _session() as db:
        found = db.get(files.ProjectTableFile, (owner, project_id, files.revision_of(upload) or ''))
        if found is None or not _owned(db, owner, project_id):
            return None
        code, words = files.state(found, db.get(files.ProjectTableCopy, (owner, found.revision)))
        return {'state': code, 'note': words or ''}


def found_file(owner, project_id, upload):
    """„Datei zuordnen“: where in the MyAI-Ordner a large file of the project that is missing here lies now with
    exactly its content (a path from the folder), or None (``files.search``)."""
    from . import files

    with _session() as db:
        return files.search(db, owner, project_id, files.revision_of(upload))


def assign_file(owner, project_id, upload, relative):
    """„Übernehmen“: the file found at ``relative`` is the project's file ``upload`` again: ``{'upload', 'name'}``.
    Checked, then taken by the Ablage, then written down; if writing fails, the Ablage lets go of it again."""
    from myai.library import store as library

    from . import files

    revision = files.revision_of(upload)
    with _assigning:  # a second „Übernehmen“ (a double tap) finds the file taken already
        with _session() as db:
            store_id, fresh = files.to_assign(db, owner, project_id, revision, relative)
        if not library.claim(files.LIBRARY_KIND, store_id, owner, relative, revision):
            raise TableError(files.NOT_THERE, 409)
        try:
            with _session() as db, db.begin():
                found = files.assigned(db, owner, project_id, revision, store_id, fresh)
                return {'upload': files.ref(found.revision), 'name': found.name}
        except BaseException:
            if fresh:
                files.released(store_id)
            raise


_assigning = Lock()


def _opened_before(owner, project_id, upload, sheet):
    """The table opened before from a file that was changed outside MyAI since (``files.ChangedOutside``), when it
    is clear which one and its prepared file is there: it opens as it was and says so (``files.changed_outside``)."""
    from . import files

    with _session() as db:
        rows = [
            row
            for row in db.query(ProjectTable).filter_by(
                owner=owner, project_id=project_id, revision=files.revision_of(upload)
            )
            if sheet is None or row.sheet == sheet
        ]
        if len(rows) != 1 or not _usable(rows[0]):
            return None
        db.expunge(rows[0])
        return rows[0]


def open_table(owner, project_id, handler, upload, sheet=None, cancel=None, turn=None):
    """Open the uploaded file ``upload`` of the person's project as a table: ``{'table': ProjectTable}``.

    A workbook with more than one visible sheet and no ``sheet`` (index among them) gives ``{'sheets': [names]}``
    for the person to choose. The same content again is the same table; nothing is imported twice. An import waits
    for its turn (``Turn``): with ``turn`` (a job's, ``myai.tables.jobs``) by raising Waiting, so that the job waits
    without a thread and is called again with the same turn; it must ``turn.leave()`` in the end.
    """
    from . import files

    use_uploads(handler)
    with _session() as db:
        name = _source(db, owner, project_id, upload)
        if name is None:
            raise TableError('Diese Datei liegt nicht in diesem Projekt.', 404)
    kind = table_kind(name)
    if kind is None:
        raise TableError('Als Tabelle lassen sich CSV- und Excel-Dateien (.xlsx) öffnen.', 415)
    # A request asked again when its turn came has been looked at already.
    with _looking_at(owner) if turn is None or turn.state == 'new' else nullcontext():
        try:
            original = _original(handler, owner, upload)
        except files.ChangedOutside:
            found = _opened_before(owner, project_id, upload, sheet)
            if found is None:
                raise
            return {'table': found}
        revision = original.revision
        sheets = _sheets(kind, original)
    if sheet is None and len(sheets) > 1:
        return {'sheets': [title or f'Blatt {index + 1}' for index, (title, _) in enumerate(sheets)]}
    index = sheet or 0
    if not 0 <= index < len(sheets):
        raise TableError('Dieses Blatt gibt es in der Datei nicht.', 404)
    sheet_name, sheet_key = sheets[index]
    with _session() as db:
        _full(db, owner, project_id, revision, sheet_key)
        shared = (
            db.query(ProjectTable.prepared)
            .filter_by(owner=owner, revision=revision, sheet_key=sheet_key)
            .order_by(ProjectTable.created_at)
            .first()
        )
    row = ProjectTable(
        id=uuid4().hex,
        owner=owner,
        project_id=project_id,
        name=name,
        revision=revision,
        sheet=index,
        sheet_key=sheet_key,
        sheet_name=sheet_name,
        uploads=[upload],
        prepared=shared[0] if shared else uuid4().hex,
        created_at=utcnow_naive(),
    )
    with _lock:
        _binding[row.prepared] = _binding.get(row.prepared, 0) + 1
    try:
        _ready(row, original, cancel, turn)
        with _lock, _session() as db, db.begin():
            if _source(db, owner, project_id, upload) is None:
                raise TableError('Diese Datei liegt nicht mehr in diesem Projekt.', 404)
            _full(db, owner, project_id, revision, sheet_key)
            found = (
                db.query(ProjectTable)
                .filter_by(owner=owner, project_id=project_id, revision=revision, sheet_key=sheet_key)
                .one_or_none()
            )
            if found is None:
                db.add(row)
                found = row
            else:
                # The same content opened again, maybe from another upload or a new link: it reads from this one now.
                found.uploads = [*(item for item in found.uploads or [] if item != upload), upload]
                found.name = name
            db.flush()
            db.expunge(found)
    finally:
        with _lock:
            left = _binding.pop(row.prepared) - 1
            if left:
                _binding[row.prepared] = left
    return {'table': found}


# ---------------------------------------------------------------- Access keys


def grant(owner, project_id, table_id):
    """A short-lived access key to one table for one person and project (the same one while it holds)."""
    now = monotonic()
    with _lock:
        for key in [key for key, held in _grants.items() if held[3] < now]:
            del _grants[key]
        for key, held in _grants.items():
            if held[:3] == (owner, project_id, table_id):
                _grants[key] = (*held[:3], now + GRANT_SECONDS)
                return key
        key = token_urlsafe(24)
        _grants[key] = (owner, project_id, table_id, now + GRANT_SECONDS)
        return key


def _granted(owner, project_id, key):
    if type(key) is not str or not _KEY.fullmatch(key):
        return None
    now = monotonic()
    with _lock:
        held = _grants.get(key)
        if held is None or held[3] < now or held[:2] != (owner, project_id):
            return None
        _grants[key] = (*held[:3], now + GRANT_SECONDS)
        return held[2]


def withdraw(owner=None, table_id=None):
    """End the access keys and the jobs (``myai.tables.jobs``) of a person and/or table at once (the person's
    access ended, the file is gone)."""
    from . import jobs

    with _lock:
        for key in [
            key
            for key, held in _grants.items()
            if (owner is None or held[0] == owner) and (table_id is None or held[2] == table_id)
        ]:
            del _grants[key]
    jobs.cancel(owner, table_id)


def _versions(db, owner, project_id, name):
    """The revisions of files of this name in the project, oldest first: their place is the file version."""
    rows = (
        db.query(ProjectTable.revision, ProjectTable.created_at)
        .filter_by(owner=owner, project_id=project_id, name=name)
        .order_by(ProjectTable.created_at, ProjectTable.revision)
        .all()
    )
    order = []
    for revision, _ in rows:
        if revision not in order:
            order.append(revision)
    return order


def _replaced(db, row):
    """Which newer file replaced this table („Daten aktualisieren“) and is still in the project, ``{'revision',
    'sheet_key'}``, or None: decided by the directory entry of the newer file, which travels (on another device, also
    where a large one never comes), or by a table of it here."""
    from . import files

    link = db.get(ProjectTableUpdate, (row.owner, row.project_id, row.revision, row.sheet_key))
    if link is None or not link.to_revision:
        return None
    newer = {'revision': link.to_revision, 'sheet_key': link.to_sheet_key}
    if files.entry(db, row.owner, row.project_id, link.to_revision) is not None:
        return newer
    found = db.query(ProjectTable.id).filter_by(
        owner=row.owner, project_id=row.project_id, revision=link.to_revision, sheet_key=link.to_sheet_key
    )
    return newer if found.first() is not None else None


def _described(db, row):
    """What a page may know of a table, apart from its access key (given outside any database work)."""
    from . import files

    from datetime import timezone

    from myai.project_workspace import earlier_words

    versions = _versions(db, row.owner, row.project_id, row.name)
    replaced = _replaced(db, row)
    return {
        'name': row.name,
        'sheet': row.sheet_name or '',
        'sheet_key': row.sheet_key,
        'revision': row.revision,
        'version': versions.index(row.revision) + 1 if row.revision in versions else 1,
        'versions': max(len(versions), 1),
        'opened': row.created_at.replace(microsecond=0).isoformat() + 'Z',
        'replaced': replaced is not None,
        'replaced_by': replaced,  # Paket 15: the table that replaced it (``{'revision', 'sheet_key'}``) or None
        # How it names itself when opened (as an earlier project file does, ``project_workspace.earlier_words``).
        'earlier': earlier_words(row.name, row.created_at.replace(tzinfo=timezone.utc))
        if replaced is not None
        else None,
        # Ablage C: the file in the MyAI-Ordner holds something else now; „Daten aktualisieren“ takes it.
        'changed': replaced is None and files.changed_outside(db, row.owner, row.revision),
    }


def listing(owner, project_id):
    """The tables opened in the person's project whose original still lies there, newest first, with access keys.

    ``revision`` and ``sheet_key`` name each for good; the access key only for now."""
    with _session() as db:
        rows = (
            db.query(ProjectTable)
            .filter_by(owner=owner, project_id=project_id)
            .order_by(ProjectTable.created_at.desc(), ProjectTable.id)
            .all()
        )
        found, gone = [], []
        for row in rows:
            if _reachable(db, row) is None:
                gone.append(row.id)
            else:
                found.append((row.id, _described(db, row)))
    for table_id in gone:
        withdraw(table_id=table_id)
    return [{'access': grant(owner, project_id, table_id), **shown} for table_id, shown in found]


def reopened(db, row, project_id):
    """``row``, a table opened in one project of the person, as it is open in ``project_id`` (a copy of that project,
    which holds the same files), or None when none of the files it was opened from lies there. The caller adds it.
    It shares the prepared file with ``row``, as the same content opened in a second project does."""
    clone = ProjectTable(
        id=uuid4().hex,
        owner=row.owner,
        project_id=project_id,
        name=row.name,
        revision=row.revision,
        sheet=row.sheet,
        sheet_key=row.sheet_key,
        sheet_name=row.sheet_name,
        uploads=list(row.uploads or []),
        prepared=row.prepared,
        created_at=row.created_at,
    )
    return clone if _reachable(db, clone) is not None else None


def elsewhere(owner, project_id):
    """The table files of the project with no bytes here (on the PC, coming, left out of a backup), as „Dateien“
    names their state: ``[{name, state, note}]``, newest first."""
    from . import files

    with _session() as db:
        return [{'name': item['title'], 'state': item['state'], 'note': item['note']}
                for item in files.listed(db, owner, project_id) if item['state'] != 'here']  # fmt: skip


def described(owner, project_id, row):
    """What a page may know of a table it just opened, with its access key."""
    with _session() as db:
        shown = _described(db, row)
    return {'access': grant(owner, project_id, row.id), **shown}


_MISSING = 'Diese Tabelle gibt es in diesem Projekt nicht mehr. Bitte öffne die Datei noch einmal.'


def _current(owner, project_id, key):
    """The binding behind an access key and the upload it is reachable through, checked now; TableError (404)."""
    table_id = _granted(owner, project_id, key)
    if table_id is None:
        raise TableError(_MISSING, 404)
    with _session() as db:
        row = db.get(ProjectTable, table_id)
        upload = None if row is None or (row.owner, row.project_id) != (owner, project_id) else _reachable(db, row)
        if upload is not None:
            db.expunge(row)
    if upload is None:
        withdraw(table_id=table_id)
        raise TableError(_MISSING, 404)
    return row, upload


def table(owner, project_id, key, patience=None):
    """The table behind an access key, for this person and project only; TableError (404) otherwise.

    ``patience``: how long a read waits for a job it needs (``_awaited``); a request gives ``QUICK_SECONDS`` and
    answers with ``Preparing`` after that, None waits until the job is done."""
    row, _ = _current(owner, project_id, key)
    return Table(row, key, (owner, project_id), patience)


class Table:
    """One table as a page or an add-on sees it: its reading, rows by position and kind, read from the prepared file.

    Every read checks the access key and the project's file again (``check``). ``reading(plan)`` comes first: it
    names the reading the table follows (the person's or MyAI's proposal) and makes sure its layer is there; rows are
    read through that layer."""

    def __init__(self, row, key, scope, patience=None):
        self._row = row
        self._scope = scope
        self._patience = patience
        self.access = key
        self._held = None  # (id, body, layer n, pointer seen) after ``reading``
        # 14c: after ``replacing`` in the same command, the reading carried over ``(id, body)`` and where it came from
        # ``(revision, sheet_key, body)``: views of the old table are worked out anew through it (``views.carry_parts``).
        self.following = None
        self.carried_from = None

    def check(self):
        """Raise TableError (404) unless the key still holds and the file still lies in the project."""
        self._row, upload = _current(*self._scope, self.access)
        return upload

    def _connect(self):
        """The prepared file, read-only. One that is missing (another format, a restore, tidied away) is never
        prepared here: a job does it (``_rebuilding``), and the read answers with ``Preparing``."""
        upload = self.check()
        row = self._row
        if not _usable(row) and not self._recovered():
            _awaited(
                _rebuilding(row, upload, self._scope[1]), f'„{row.name}“ wird gerade neu aufgebaut.', self._patience
            )
        # Opened writable but for reading only: SQLite takes the journal of a write that ends at this moment for one left
        # behind and wants to roll it back; on a read-only file that fails instead of finding nothing to do.
        connection = _opener()(_path(row.prepared))
        connection.execute('PRAGMA query_only = ON')
        return closing(connection)

    def _recovered(self):
        """A file left with a journal by a stopped write is rolled back here, under the building lock but outside
        the line of imports. While a job holds the lock for longer, the read answers with that job (``Preparing``)
        instead of waiting for it."""
        path = _path(self._row.prepared)
        if not (path.is_file() and preparing.journal(path).exists()):
            return False
        lock = _building_lock(self._row.prepared)
        if not lock.acquire(timeout=QUICK_SECONDS):
            return False
        try:
            return _recover(path) and _usable(self._row)
        finally:
            lock.release()

    def _writing(self, work, what):
        """Run ``work(connection, watch)`` on the prepared file, writable, as a job in turn with the imports
        (``Turn``): the same ``what`` (a layer, a proposal) asked for twice is one job. Its result when it is done
        within ``QUICK_SECONDS``, else ``Preparing``."""
        from . import jobs

        row = self._row

        def run(job):
            self.check()
            if not job.turn.enter():
                raise Waiting()
            try:
                job.report('understanding')
                return self._write_now(work, job.cancelled)
            finally:
                job.turn.leave()

        job = jobs.start(row.owner, self._scope[1], 'understand', row.name, run, key=(row.prepared, what), table=row.id)
        return _awaited(job, f'MyAI sieht sich „{row.name}“ gerade an.', self._patience)

    def _write_now(self, work, cancel):
        row = self._row
        with _building_lock(row.prepared):
            if not (_recover(_path(row.prepared)) and _usable(row)):
                raise TableError('Die Tabelle wurde gerade neu aufbereitet. Bitte noch einmal versuchen.', 409)
            watch = preparing.Watch(cancel)
            with closing(_opener()(_path(row.prepared))) as connection:
                connection.execute('PRAGMA temp_store = MEMORY')  # nothing of it unencrypted on disk
                page = int(connection.execute('PRAGMA page_size').fetchone()[0])
                connection.execute(f'PRAGMA max_page_count = {preparing.MAX_FILE_BYTES // page}')
                connection.set_progress_handler(watch.step, preparing.STEPS)
                try:
                    connection.execute('BEGIN IMMEDIATE')  # a stop leaves the file as it was (its journal)
                    result = work(connection, watch)
                    connection.set_progress_handler(None, 0)
                    connection.commit()
                except Exception as error:
                    connection.rollback()
                    if watch.stopped is not None:
                        raise watch.stopped from None
                    if preparing.database_error(error) and 'full' in str(error).lower():
                        raise TableError(_FULL, 507) from None
                    raise
            return result

    def describe(self):
        """``{'name', 'sheet', 'sheet_key', 'revision', 'rows', 'width'}``: ``rows`` counts the rows with any text,
        title and heading rows too; what they are says the reading."""
        with self._connect() as connection:
            meta = _meta(connection)
        return {
            'name': self._row.name,
            'sheet': self._row.sheet_name or '',
            'sheet_key': self._row.sheet_key,
            'revision': self._row.revision,
            'rows': int(meta['rows']),
            'width': int(meta['width']),
        }

    def count(self):
        with self._connect() as connection:
            return int(_meta(connection)['rows'])

    # ------------------------------------------------------------ The reading

    def _width(self):
        with self._connect() as connection:
            return int(_meta(connection)['width'])

    def view_source(self):
        """14c: what a view of this table names (``myai.tables.views``): ``({'revision', 'sheet', 'name'}, lesart)``,
        the reading this table follows now ('' for MyAI's proposal)."""
        pointer = self._choice()[0]
        row = self._row
        return {'revision': row.revision, 'sheet': row.sheet_key, 'name': row.name}, pointer or ''

    def _choice(self):
        """``(pointer, body, usable versions, broken)``: the reading chosen for this table, None (and ``broken``)
        when it cannot be followed (damaged, of a later MyAI, not fitting the table)."""
        width = self._width()
        with _session() as db:
            choice = db.get(ProjectTableChoice, (self._row.owner, self._row.project_id, self._row.revision,
                                                 self._row.sheet_key))  # fmt: skip
            pointer = choice.current if choice else None
            body = None
            if pointer:
                found = db.get(ProjectTableReading, (self._row.owner, self._row.project_id, pointer))
                body = _stored(found, pointer)
                if body is not None and not _fits(body, self._row, width):
                    body = None
            versions = [item['id'] for item in _usable_readings(db, self._row, width)]
        broken = bool(pointer) and body is None
        if self.following is not None:  # replaced in this command: the carried reading, as it is stored with it
            pointer, body = self.following
            return pointer, body, versions, False
        return (None if broken else pointer), body, versions, broken

    def proposal(self, plan):
        """MyAI's own reading of this table under the add-on's ``plan``: ``(body, info)`` (``reading.complete``),
        worked out once and kept in the prepared file."""
        key = reading.plan_id(reading.checked_plan(plan))
        with self._connect() as connection:
            stored = reading.stored_proposal(connection, key)
        if stored is not None:
            return stored

        def work(connection, watch):
            found = reading.stored_proposal(connection, key)
            if found is not None:
                return found
            body, info = reading.complete(connection, _meta(connection), plan)
            info = {'tie': info['tie'], 'measure': info['measure']}
            reading.keep_proposal(connection, key, body, info)
            return body, info

        return self._writing(work, 'plan:' + key)

    def reading(self, plan):
        """The reading this table follows and what its layer says: ``{'id', 'body', 'proposal', 'number', 'count',
        'facts', 'names', 'spalten', 'tie', 'measure', 'revision', 'sheet_key', 'pointer'}``; ``spalten``: the named
        columns of a known export (``reading.format_columns``).

        ``proposal`` is true while the person has chosen nothing (``pointer`` ''); ``number`` of ``count`` is the
        version's place among the stored ones (0 for a proposal not stored). ``tie`` (lines to offer for the
        headings) and ``measure`` (columns that could be the amount) belong to the proposal. ``unusable``: the stored
        reading the table should follow is damaged or of a later MyAI; the proposal is shown, and the next choice
        replaces it."""
        pointer, body, versions, broken = self._choice()
        proposal_body, info = self.proposal(plan)
        with self._connect() as connection:
            meta = _meta(connection)
        if body is None:
            body = proposal_body
        else:  # the question of the heading row stays while the person has not answered it
            info = {'tie': info['tie'] if body['header_by'] == 'proposal' else [], 'measure': []}
        identity = reading.reading_id(body)
        now = _micros()
        with self._connect() as connection:
            held = reading.stored_layer(connection, identity)
            used = reading.used_at(connection, held[0]) if held else None
        if held is None:
            held = self._layer_for(meta, body, identity, now)
        elif used is not None and now - used > TOUCH_MICROS:
            self._touch(held[0], now)
        n, facts = held
        with self._connect() as connection:
            names = reading.headings(connection, meta, body)
        self._held = identity, body, n, pointer or ''
        return {
            'id': identity,
            'body': body,
            'proposal': pointer is None,
            'pointer': pointer or '',
            'number': versions.index(identity) + 1 if identity in versions else 0,
            'count': len(versions),
            'facts': facts,
            'names': names,
            'spalten': reading.format_columns(plan, names)[1],
            'tie': info['tie'],
            'measure': info['measure'],
            'revision': self._row.revision,
            'sheet_key': self._row.sheet_key,
            'unusable': broken,
        }

    def _touch(self, n, now):
        """A layer read is a layer used: its time is renewed, so that a new reading pushes out the one unused longest
        (``reading.MAX_LAYERS``). Skipped while a layer is being built."""
        lock = _building_lock(self._row.prepared)
        if not lock.acquire(blocking=False):
            return
        try:
            with closing(_opener()(_path(self._row.prepared))) as connection:
                reading.touch(connection, n, now)
                connection.commit()
        except Exception:
            logger.warning('Die Nutzungszeit einer Tabellen-Lesart blieb alt.', exc_info=True)
        finally:
            lock.release()

    def _layer(self):
        if self._held is None:
            raise TableError('Erst die Lesart der Tabelle lesen.', 409)
        return self._held

    def _layer_in(self, connection):
        """``(body, n)`` of the reading held, its layer looked up again: another table view may have pushed it out
        (``reading.MAX_LAYERS``); then the view has to read anew (409)."""
        identity, body, _, _ = self._layer()
        found = reading.stored_layer(connection, identity)
        if found is None:
            raise TableError(_MOVED, 409)
        return body, found[0]

    def changed(self, plan, wanted):
        """A new reading from the one this table follows, with one typed change (``reading.change``)."""
        _, body, _, _ = self._layer()
        with self._connect() as connection:
            return reading.change(connection, _meta(connection), reading.checked_plan(plan), body, wanted)

    def preview(self, body):
        """What ``body`` would make of this table, before it is stored: ``{'id', 'body', 'facts', 'names'}``. Its
        layer is built (or found) in the prepared file like any other; nothing is kept for the project."""
        body = reading.checked(body)
        identity = reading.reading_id(body)
        now = _micros()
        with self._connect() as connection:
            meta = _meta(connection)
            reading.fits(body, meta)
            held = reading.stored_layer(connection, identity)
            names = reading.headings(connection, meta, body)
        if held is None:
            held = self._layer_for(meta, body, identity, now)
        return {'id': identity, 'body': body, 'facts': held[1], 'names': names}

    def _layer_for(self, meta, body, identity, now):
        """Build the layer of ``body`` as a job in turn (``_writing``). Requests for the same layer at the same time
        join that one job instead of each taking a place in the line (a third would be refused)."""

        def work(connection, watch):
            found = reading.stored_layer(connection, identity)
            return found if found is not None else reading.build(connection, meta, body, now, watch)

        return self._writing(work, identity)

    def versions(self):
        """The stored readings of this table, oldest first: ``[{'id', 'number', 'at', 'current'}]``."""
        pointer, _, _, _ = self._choice()
        width = self._width()
        with _session() as db:
            found = _usable_readings(db, self._row, width)
        return [{**item, 'number': index + 1, 'current': item['id'] == pointer} for index, item in enumerate(found)]

    def body_of(self, identity):
        """A stored reading of this table by its id, or None."""
        with _session() as db:
            found = db.get(ProjectTableReading, (self._row.owner, self._row.project_id, identity))
            if found is None or (found.revision, found.sheet_key) != (self._row.revision, self._row.sheet_key):
                return None
            return _stored(found, identity)

    def keeping(self, body, expected):
        """What storing ``body`` as the reading this table follows means, checked now and written by ``write``.

        ``expected`` is the id the page saw; another one is a conflict (409). While the table follows the proposal,
        the proposal is stored with it: „Rückgängig“ brings back exactly that version."""
        identity, held, _, pointer = self._layer()
        if expected != identity:
            raise TableError(_MOVED, 409)
        body = reading.checked(body)
        with self._connect() as connection:
            meta = _meta(connection)
        reading.fits(body, meta)
        bodies = [held] if pointer == '' else []
        return _tried(_Write(self._row, pointer, [*bodies, body], reading.reading_id(body), int(meta['width'])))

    def pointing(self, identity, expected):
        """What following the stored reading ``identity`` ('' for MyAI's proposal) means; written by ``write``."""
        current, _, _, pointer = self._layer()
        if expected != current:
            raise TableError(_MOVED, 409)
        body = self.body_of(identity) if identity else None
        if identity and body is None:
            raise TableError('Diese Fassung gibt es nicht mehr.', 404)
        with self._connect() as connection:
            width = int(_meta(connection)['width'])
        if body is not None and not _fits(body, self._row, width):
            raise TableError(_UNFIT, 422)
        return _tried(_Write(self._row, pointer, [], identity, width))

    # ------------------------------------------------------------ „Daten aktualisieren“

    def _other(self, old):
        if (old._row.revision, old._row.sheet_key) == (self._row.revision, self._row.sheet_key):
            raise TableError(SAME_FILE, 409)

    def _carried(self, before, plan, chosen):
        with self._connect() as connection:
            meta = _meta(connection)
            body, questions, dropped = carry.carry(before['body'], connection, meta, reading.checked_plan(plan), chosen)
        return body, questions, dropped, int(meta['width'])

    def updating(self, old, plan, chosen=None):
        """What replacing the table ``old`` by this one would show, nothing kept: ``{'id', 'body', 'facts', 'names',
        'questions', 'dropped', 'old', 'compare'}``. The reading follows the old one's (``carry.carry``; ``chosen``
        the person's answers to its questions), ``old`` is ``old.reading(plan)``, ``compare`` says what would change
        (``carry.compare``)."""
        self._other(old)
        before = old.reading(plan)
        body, questions, dropped, _ = self._carried(before, plan, chosen)
        shown = self.preview(body)
        with old._connect() as old_connection, self._connect() as connection:
            _, old_n = old._layer_in(old_connection)
            held = reading.stored_layer(connection, shown['id'])
            if held is None:
                raise TableError(_MOVED, 409)
            compared = carry.compare(
                (old_connection, before['body'], old_n, before['facts']), (connection, body, held[0], held[1])
            )
        old.check()
        self.check()
        return {**shown, 'questions': questions, 'dropped': dropped, 'old': before, 'compare': compared}

    def _stored_body(self, plan):
        """The reading this table follows, or MyAI's proposal if one is stored; nothing is worked out: None when
        neither is there."""
        _, body, _, _ = self._choice()
        if body is not None:
            return body
        with self._connect() as connection:
            found = reading.stored_proposal(connection, reading.plan_id(reading.checked_plan(plan)))
        return None if found is None else found[0]

    def same_build(self, olds, plan):
        """The index of the first table of ``olds`` this table is built like (``carry.same_build``: the headings of
        the old reading's roles stand in its heading row), or None. Looks at what is stored and at the first rows
        only; a table that cannot be read now (file elsewhere, being rebuilt) is passed over."""
        try:
            with self._connect() as connection:
                meta = _meta(connection)
                for index, old in enumerate(olds):
                    if (old._row.revision, old._row.sheet_key) == (self._row.revision, self._row.sheet_key):
                        continue
                    try:
                        body = old._stored_body(plan)
                    except TableError:
                        continue
                    if body is not None and carry.same_build(body, connection, meta):
                        return index
        except TableError:
            return None
        return None

    def replacing(self, old, plan, chosen, expected, identity):
        """„Übernehmen“: this table follows the carried reading and replaces ``old`` in the project; written by
        ``write``. ``expected`` and ``identity`` are the old and the new reading's ids as the page showed them (409
        otherwise). The same replacement twice is one."""
        self._other(old)
        before = old.reading(plan)
        if before['id'] != expected:
            raise TableError(_MOVED, 409)
        body, questions, _, width = self._carried(before, plan, chosen)
        if questions:
            raise TableError(_UNANSWERED, 409)
        if reading.reading_id(body) != identity:
            raise TableError(_MOVED, 409)
        pointer, _, _, _ = self._choice()
        following = _Write(self._row, pointer or '', [body], identity, width)
        link = _tried(_Link(old._row, before['pointer'], old._width(), self._row, following))
        self.following = identity, body
        self.carried_from = old._row.revision, old._row.sheet_key, before['body']
        self._held = None
        return link

    def held_body(self):
        """The reading read last (``reading``) as it is followed."""
        return self._layer()[1]

    def carried_later(self, old, lesart):
        """Paket 15, „Auf die neuen Daten bringen“: this table replaced ``old`` earlier („Daten aktualisieren“, still
        in force); ``(old revision, old sheet key, the reading a view of ``old`` was worked out with)``: the stored
        reading ``lesart``, or with '' the proposal while ``old`` still follows it (both read with ``reading``);
        the reading None when it is gone. TableError 409 when this table did not replace ``old``."""
        self._other(old)
        with _session() as db:
            link = db.get(ProjectTableUpdate, (old._row.owner, old._row.project_id, old._row.revision,
                                               old._row.sheet_key))  # fmt: skip
            if link is None or (link.to_revision, link.to_sheet_key) != (self._row.revision, self._row.sheet_key):
                raise TableError('Diese Datei hat die Tabelle nicht ersetzt.', 409)
        if lesart:
            body = old.body_of(lesart)
        else:
            _, held, _, pointer = old._layer()
            body = held if pointer == '' else None
        return old._row.revision, old._row.sheet_key, body

    def can_carry(self, old, lesart):
        """Whether a view of ``old`` worked out with ``lesart`` can be carried to this table („Auf die neuen Daten
        bringen“, ``carried_later``): this table replaced ``old`` and that reading is still there, stored, or
        ('' = MyAI's proposal) while ``old`` follows the proposal. Looks at what is stored only; reads no file and
        works out nothing."""
        if (old._row.revision, old._row.sheet_key) == (self._row.revision, self._row.sheet_key):
            return False
        row = old._row
        with _session() as db:
            link = db.get(ProjectTableUpdate, (row.owner, row.project_id, row.revision, row.sheet_key))
            if link is None or (link.to_revision, link.to_sheet_key) != (self._row.revision, self._row.sheet_key):
                return False
            if lesart:
                return old.body_of(lesart) is not None
            choice = db.get(ProjectTableChoice, (row.owner, row.project_id, row.revision, row.sheet_key))
            return choice is None or not choice.current

    def discarding(self, old):
        """„Abbrechen“ before „Übernehmen“ or „Rückgängig“ after it: see ``_Link``."""
        self._other(old)
        return _tried(_Link(old._row, '', old._width(), self._row))

    def from_folder(self):
        """Ablage C: this table's file in the MyAI-Ordner was changed outside MyAI; its content becomes a new file of
        the project (``files.from_folder``), for „Daten aktualisieren“: ``{'upload', 'name'}``."""
        from . import files

        self.check()
        row = self._row
        with _session() as db, db.begin():
            found = files.from_folder(db, row.owner, row.project_id, row.revision)
            return {'upload': files.ref(found.revision), 'name': found.name}

    def rows(self, start, stop, chars=None):
        """Rows ``start`` to ``stop`` (positions from 1, at most ``MAX_ROWS``) through the reading's layer:
        ``[{'pos', 'line', 'cells', 'cut', 'units', 'kind', 'why', 'values'}]`` (``reading.rows``)."""
        if type(start) is not int or type(stop) is not int or not 1 <= start <= stop or stop - start >= MAX_ROWS:
            raise TableError('Diesen Ausschnitt gibt es nicht.', 400)
        if chars is not None and (type(chars) is not int or chars < 1):
            raise TableError('Diesen Ausschnitt gibt es nicht.', 400)
        self._layer()
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = reading.rows(connection, body, n, 'r.pos BETWEEN ? AND ?', (start, stop), chars)
        self.check()
        return found

    def rows_of(self, kinds, start, limit, chars=None):
        """Up to ``limit`` rows of the given kinds (``reading.ROW_KINDS``) from position ``start`` on."""
        if (
            type(kinds) not in (list, tuple)
            or not kinds
            or not set(kinds) <= set(reading.ROW_KINDS)
            or type(start) is not int
            or start < 1
            or type(limit) is not int
            or not 1 <= limit <= MAX_ROWS
        ):
            raise TableError('Diesen Ausschnitt gibt es nicht.', 400)
        self._layer()
        marks = ', '.join('?' * len(kinds))
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = reading.rows(connection, body, n, f'r.pos >= ? AND l.k IN ({marks})', (start, *kinds), chars, limit)
        self.check()
        return found

    def window(self, auswahl, ordnung, anker=None, richtung='vor', bei=None, ende=False, limit=query.MAX_WINDOW,
               chars=None):  # fmt: skip
        """Rows of the selection ``auswahl`` in the order ``ordnung`` through the reading's layer, from the start, an
        anchor, around a row or at the end (``query.window``)."""
        self._layer()
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = query.window(connection, body, n, auswahl, ordnung, anker=anker, richtung=richtung, bei=bei,
                                 ende=ende, limit=limit, chars=chars)  # fmt: skip
        self.check()
        return found

    def overview(self, auswahl):
        """Counts, sums and coverage of a selection through the reading's layer (``query.overview``)."""
        self._layer()
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = query.overview(connection, body, n, auswahl)
        self.check()
        return found

    def groups(self, auswahl, nach='schluessel'):
        """The groups of a selection through the reading's layer (``query.groups``)."""
        self._layer()
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = query.groups(connection, body, n, auswahl, nach)
        self.check()
        return found

    def summary(self, col):
        """The summary of column ``col`` (from 1) over all bookings through the reading's layer (``summary.column``)."""
        self._layer()
        with self._connect() as connection:
            body, n = self._layer_in(connection)
            found = summary.column(connection, body, n, col)
        self.check()
        return found

    def fixed(self):
        """What a download holds fixed (``export``): the file (revision and prepared file) and the reading held by
        ``reading`` with its layer and column names. None of them changes, so a download made from them holds exactly
        one version."""
        identity, body, n, _ = self._layer()
        with self._connect() as connection:
            names = reading.headings(connection, _meta(connection), body)
        row = self._row
        return SimpleNamespace(table=row.id, revision=row.revision, prepared=row.prepared, name=row.name,
                               sheet=row.sheet_name or '', identity=identity, body=body, n=n, names=names)  # fmt: skip

    def bookings(self, fixed, auswahl, after, limit):
        """Up to ``limit`` rows of the checked selection ``auswahl`` (``query.checked``) after the position ``after``,
        in the order of the file, from exactly what ``fixed`` holds: TableError (409) when the table now reads
        another file or the layer is gone."""
        with self._connect() as connection:
            if (self._row.revision, self._row.prepared) != (fixed.revision, fixed.prepared):
                raise TableError(_MOVED, 409)
            held = reading.stored_layer(connection, fixed.identity)
            if held is None or held[0] != fixed.n:
                raise TableError(_MOVED, 409)
            query.register(connection)
            sql, args = query.where(fixed.body, auswahl)
            return reading.rows(connection, fixed.body, fixed.n, f'({sql}) AND r.pos > ?', [*args, after], None, limit)

    def cell(self, pos, column):
        """The whole text of one cell (position from 1, column from 0)."""
        if type(pos) is not int or type(column) is not int or pos < 1 or column < 0:
            raise TableError('Diese Zelle gibt es nicht.', 400)
        with self._connect() as connection:
            if column >= connection.execute('SELECT count(*) FROM columns').fetchone()[0]:
                raise TableError('Diese Zelle gibt es nicht.', 400)
            found = connection.execute(f'SELECT t{column} FROM rows WHERE pos = ?', (pos,)).fetchone()
        self.check()
        if found is None:
            raise TableError('Diese Zelle gibt es nicht.', 400)
        return found[0] or ''


def _awaited(job, message, patience):
    """The result of ``job`` when it is done within ``patience`` seconds (None: however long it takes), its sentence
    when it failed; else ``Preparing`` with ``message``: the read is asked again when the job is done."""
    if job.wait(patience):
        return job.outcome()
    raise Preparing(job, message + ' Bitte gleich noch einmal versuchen.')


def _rebuilding(row, upload, scope):
    """The job that prepares ``row``'s file anew from its original (``upload``), or the one already doing it."""
    from . import jobs

    def work(job):
        original = _original(_uploads, row.owner, upload)
        if original.revision != row.revision:
            raise TableError('Die Originaldatei hat sich geändert. Bitte öffne sie noch einmal.', 409)
        _ready(row, original, job.cancelled, job.turn)

    return jobs.start(row.owner, scope, 'rebuild', row.name, work, key=(row.prepared, 'file'), table=row.id)


# ---------------------------------------------------------------- Readings kept for the project

MAX_VERSIONS = 8  # the reading followed and the seven newest others
MAX_TABLES = 200  # tables per project, open ones (``open_table``) and with a reading
MAX_PROJECT_BYTES = 1024 * 1024  # of the stored readings, in bytes
TOUCH_MICROS = 60_000_000  # a layer's time of use is renewed at most once a minute
_MOVED = 'Die Lesart wurde inzwischen geändert. Die Ansicht ist neu geladen.'
SAME_FILE = 'Das ist dieselbe Datei wie bisher. Es ändert sich nichts.'
_REPLACED = 'Diese Tabelle wurde inzwischen durch eine andere Datei ersetzt. Die Ansicht ist neu geladen.'
_EARLIER = 'Diese Datei war schon einmal eine Fassung dieser Tabelle.'
_ONWARD = 'Die neue Fassung wurde inzwischen weiter aktualisiert.'
_UNANSWERED = 'Erst die offenen Fragen beantworten.'
_UNFIT = 'Diese Fassung passt nicht zu dieser Tabelle.'
_FULL = 'Die Tabelle ist zu groß, um sie noch auf eine weitere Art zu lesen.'


def _micros():
    from time import time_ns

    return time_ns() // 1000


class _Write:
    """A reading to store or follow for one table, written with the command's other changes (``write``)."""

    def __init__(self, row, seen, bodies, pointer, width):
        self.table_id = row.id
        self.key = row.owner, row.project_id, row.revision, row.sheet_key
        self.width = width  # columns of the prepared table, for checking that a stored reading still fits it
        self.name = row.name
        self.seen = seen
        self.bodies = bodies
        self.pointer = pointer
        self.dropped = []  # names of tables without a file whose readings make room (``write``)


class _Link:
    """„Daten aktualisieren“, written with the command's other changes (``write``). With ``following`` (the new
    table's reading, a ``_Write``) the new table replaces ``old`` in the project; without, a replacement is taken back
    or a new file not taken is let go, and its file leaves the project unless it is a version of another table."""

    def __init__(self, old, seen, width, new, following=None):
        self.old = SimpleNamespace(table_id=old.id, key=(old.owner, old.project_id, old.revision, old.sheet_key),
                                   width=width)  # fmt: skip
        self.seen = seen  # the reading the old table followed when the page showed the comparison
        self.new_id = new.id
        self.new = new.revision, new.sheet_key
        self.following = following
        self.dropped = []

    def apply(self, db, now):
        from . import files

        owner, project_id, revision, sheet_key = self.old.key
        for table_id in (self.old.table_id, self.new_id):
            row = db.get(ProjectTable, table_id)
            if row is None or (row.owner, row.project_id) != (owner, project_id) or _reachable(db, row) is None:
                raise TableError(_MISSING, 404)
        # A replacement taken back keeps its row without a newer table (``to_revision`` ''), so that the device sync
        # carries „Rückgängig“ too; it counts as none.
        links = [
            link
            for link in db.query(ProjectTableUpdate).filter_by(owner=owner, project_id=project_id)
            if link.to_revision
        ]
        stored = db.get(ProjectTableUpdate, self.old.key)
        found = stored if stored is not None and stored.to_revision else None
        if found is not None and (found.to_revision, found.to_sheet_key) != self.new:
            raise TableError(_REPLACED, 409)
        others = [link for link in links if link is not found]
        if self.following is not None:
            if _pointer(db, self.old) != self.seen:
                raise TableError(_MOVED, 409)
            if any(self.new in ((link.revision, link.sheet_key), (link.to_revision, link.to_sheet_key))
                   for link in others):  # fmt: skip
                raise TableError(_EARLIER, 409)
            _write_one(db, self.following, now)
            self.dropped = self.following.dropped
            files.adopted(db, owner, revision, self.new[0])
            if stored is None:
                db.add(ProjectTableUpdate(owner=owner, project_id=project_id, revision=revision, sheet_key=sheet_key,
                                          to_revision=self.new[0], to_sheet_key=self.new[1],
                                          at=files.stamp(db, owner, project_id, now)))  # fmt: skip
            elif found is None:
                stored.to_revision, stored.to_sheet_key = self.new
                stored.at = files.stamp(db, owner, project_id, now, stored.at)
            db.flush()
            return
        if any((link.revision, link.sheet_key) == self.new for link in others):
            raise TableError(_ONWARD, 409)
        if found is not None:
            found.to_revision, found.to_sheet_key = '', ''
            found.at = files.stamp(db, owner, project_id, now, found.at)
        kept = any((link.to_revision, link.to_sheet_key) == self.new for link in others)
        entry = files.entry(db, owner, project_id, self.new[0])
        if not kept and entry is not None and _fresh(db, self.new_id, entry):
            files.remove(db, owner, project_id, self.new[0])
            forget_unreachable_later(db, project_id=project_id)
        db.flush()


def _fresh(db, table_id, entry):
    """Whether the new table's file came into the project for this update, so that „Abbrechen“ and „Rückgängig“ may
    take it out again: its last upload brought it (``ProjectTableFile.came``: there was no entry, or a removed one),
    and no other table of the project reads the same file (another sheet of the workbook). No clocks compared."""
    row = db.get(ProjectTable, table_id)
    others = (
        db.query(ProjectTable.id)
        .filter(ProjectTable.owner == row.owner, ProjectTable.project_id == row.project_id)
        .filter(ProjectTable.revision == entry.revision, ProjectTable.id != table_id)
    )
    return entry.came and others.first() is None


def _usable_readings(db, row, width):
    """The usable stored readings of ``row``'s table (``width`` columns), oldest first: ``[{'id', 'at'}]`` (damaged
    ones and those not fitting the table left out)."""
    found = (
        db.query(ProjectTableReading)
        .filter_by(owner=row.owner, project_id=row.project_id, revision=row.revision, sheet_key=row.sheet_key)
        .order_by(ProjectTableReading.at, ProjectTableReading.id)
        .all()
    )
    usable = []
    for item in found:
        body = _stored(item, item.id, quiet=True)
        if body is not None and _fits(body, row, width):
            usable.append({'id': item.id, 'at': item.at})
    return usable


def _fits(body, row, width):
    """Whether ``body`` belongs to ``row``'s table of ``width`` columns (``reading.fits``)."""
    try:
        reading.fits(body, {'revision': row.revision, 'sheet_key': row.sheet_key, 'width': width})
    except reading.ReadingError:
        return False
    return True


def _stored(found, identity, quiet=False):
    """The body of a stored reading, only when it still has the form of a reading and is the one its id names."""
    if found is None:
        return None
    try:
        body = reading.checked(json.loads(found.body))
    except (ValueError, TableError):
        body = None
    if body is None or reading.reading_id(body) != identity:
        if not quiet:
            logger.warning('Eine gespeicherte Tabellen-Lesart passt nicht zu ihrer Kennung und bleibt unbeachtet.')
        return None
    return body


def _follows(found, identity, change):
    """Whether the table can follow the stored reading ``found``: of the form of a reading, the one its id names, and
    fitting the table of ``change`` (``reading.fits``, like ``Table.reading``)."""
    body = _stored(found, identity, quiet=True)
    _, _, revision, sheet_key = change.key
    return body is not None and _fits(body, SimpleNamespace(revision=revision, sheet_key=sheet_key), change.width)


def _tried(change):
    """``change`` once written and rolled back: refusals come now, and ``dropped`` names what it will make room
    for, so that the command can say so."""
    with _session() as db:
        try:
            with db.begin():
                write(db, [change])
                raise _Tried()
        except _Tried:
            pass
    return change


class _Tried(Exception):
    pass


def write(db, changes):
    """Store what ``changes`` (``_Write``) say in ``db``'s transaction, after checking again that each table's file
    still lies in its project and that nobody chose another reading meanwhile (409). Limits per project: readings
    of ``MAX_TABLES`` tables and ``MAX_PROJECT_BYTES``; per table the reading followed and the seven newest others,
    older ones go. Above a limit nothing is stored (413).

    Runs under ``data.GUARD`` (``extensions._commit``), like the join of readings from another device
    (``myai.tables.sync.merge_into``), so that this check of the pointer and the limits never interleave with it."""
    now = _micros()
    for change in changes:
        if hasattr(change, 'apply'):  # „Daten aktualisieren“ (``_Link``) and the views (``myai.tables.views``)
            change.apply(db, now)
        else:
            _write_one(db, change, now)


def _pointer(db, change):
    """The reading the table of ``change`` follows now, '' for the proposal: an unusable one counts as none (the table
    shows the proposal, the person may choose anew)."""
    owner, project_id, _, _ = change.key
    choice = db.get(ProjectTableChoice, change.key)
    current = (choice.current or '') if choice else ''
    if current and not _follows(db.get(ProjectTableReading, (owner, project_id, current)), current, change):
        return ''
    return current


def _write_one(db, change, now):
    owner, project_id, revision, sheet_key = change.key
    mark = db.get(ProjectTableCleared, (owner, project_id))
    now = max(now, mark.at + 1) if mark is not None else now  # after the files were cleared, also on a late clock
    row = db.get(ProjectTable, change.table_id)
    if row is None or (row.owner, row.project_id) != (owner, project_id) or _reachable(db, row) is None:
        raise TableError(_MISSING, 404)
    choice = db.get(ProjectTableChoice, change.key)
    if _pointer(db, change) != change.seen:
        raise TableError(_MOVED, 409)
    for offset, body in enumerate(change.bodies):
        identity = reading.reading_id(body)
        found = db.get(ProjectTableReading, (owner, project_id, identity))
        if found is not None and _stored(found, identity, quiet=True) is None:
            found.body = reading.canonical(body)  # a damaged copy of this very reading is mended
        if found is None:
            db.add(ProjectTableReading(owner=owner, project_id=project_id, id=identity, revision=revision,
                                       sheet_key=sheet_key, body=reading.canonical(body), at=now + offset))  # fmt: skip
    db.flush()
    if change.pointer:
        target = db.get(ProjectTableReading, (owner, project_id, change.pointer))
        if target is None:
            raise TableError('Diese Fassung gibt es nicht mehr.', 404)
        if not _follows(target, change.pointer, change):
            raise TableError(_UNFIT, 422)  # never follow a version that does not fit the table
    # Later than the choice it replaces, also when that came from a device whose clock ran ahead: the person's
    # newest choice wins the next sync (as ``project_workspace._now``).
    chosen = min(now if choice is None else max(now, choice.at + 1), MAX_STAMP - 1)
    if choice is None:
        choice = ProjectTableChoice(owner=owner, project_id=project_id, revision=revision, sheet_key=sheet_key,
                                    name=change.name, current=None, at=chosen)  # fmt: skip
        db.add(choice)
    choice.current = change.pointer or None
    choice.at = chosen
    choice.name = change.name
    db.flush()
    stored = (
        db.query(ProjectTableReading.id)
        .filter_by(owner=owner, project_id=project_id, revision=revision, sheet_key=sheet_key)
        .order_by(ProjectTableReading.at.desc(), ProjectTableReading.id.desc())
        .all()
    )
    others = [identity for (identity,) in stored if identity != choice.current]
    for identity in others[MAX_VERSIONS - 1 :]:
        db.query(ProjectTableReading).filter_by(owner=owner, project_id=project_id, id=identity).delete()
    db.flush()
    change.dropped = _limits(db, owner, project_id)


def _limits(db, owner, project_id):
    """Keep the project's readings within ``MAX_TABLES`` tables and ``MAX_PROJECT_BYTES``. Readings of tables
    without a file (removed one by one) do not count while there is room; past a limit the oldest of them go first
    and their names are returned. Never one of a table with a file: then nothing is stored (413)."""
    from sqlalchemy import LargeBinary, cast, func

    bound = set(db.query(ProjectTable.revision, ProjectTable.sheet_key).filter_by(owner=owner, project_id=project_id))
    choices = (
        db.query(ProjectTableChoice)
        .filter_by(owner=owner, project_id=project_id)
        .order_by(ProjectTableChoice.at, ProjectTableChoice.revision, ProjectTableChoice.sheet_key)
        .all()
    )
    sizes = dict.fromkeys(((choice.revision, choice.sheet_key) for choice in choices), 0)
    for revision, sheet_key, size in (
        db.query(
            ProjectTableReading.revision,
            ProjectTableReading.sheet_key,
            func.sum(func.length(cast(ProjectTableReading.body, LargeBinary))),
        )
        .filter_by(owner=owner, project_id=project_id)
        .group_by(ProjectTableReading.revision, ProjectTableReading.sheet_key)
    ):
        sizes[revision, sheet_key] = int(size or 0)
    with_file = [key for key in sizes if key in bound]
    if len(with_file) > MAX_TABLES:
        raise TableError(f'In einem Projekt lassen sich Lesarten für höchstens {MAX_TABLES} Tabellen merken.', 413)
    if sum(sizes[key] for key in with_file) > MAX_PROJECT_BYTES:
        raise TableError('Die Lesarten dieses Projekts sind zu groß zum Speichern (mehr als 1 MB).', 413)
    dropped = []
    count, total = len(sizes), sum(sizes.values())
    for choice in choices:
        key = choice.revision, choice.sheet_key
        if count <= MAX_TABLES and total <= MAX_PROJECT_BYTES:
            break
        if key in bound:
            continue
        db.query(ProjectTableReading).filter_by(
            owner=owner, project_id=project_id, revision=choice.revision, sheet_key=choice.sheet_key
        ).delete()
        db.delete(choice)
        count, total = count - 1, total - sizes.pop(key)
        dropped.append(choice.name)
    db.flush()
    return dropped


# ---------------------------------------------------------------- Tidying


def _remove_files(names):
    for name in names:
        try:
            (folder() / name).unlink(missing_ok=True)
        except OSError:
            logger.warning('Eine vorbereitete Tabelle ließ sich nicht entfernen.', exc_info=True)


def tidy(session=None):
    """Remove part files of interrupted imports, prepared files no table uses any more (project deleted …) and the
    journals of writes stopped half way (a kept file is rolled back with its journal, ``_recover``); then the
    originals of table files nothing names any more (``files.tidy``) and downloads no job holds (``export.tidy``)."""
    from . import export, files

    place = folder()
    if not place.is_dir():
        files.tidy(_uploads)
        return 0
    names = [entry.name for entry in place.iterdir() if entry.is_file()]
    parts = [name for name in names if name.endswith('.part')]
    journals = [name for name in names if name.endswith(SUFFIX + '-journal')]
    with _lock:
        running = any(lock.locked() for lock in _building.values())
        binding = set(_binding)
    if running:
        parts = []  # an import may be writing one of them right now (journals: under each file's lock)
    prepared = {name[: -len(SUFFIX)] for name in names if name.endswith(SUFFIX) and _ID.fullmatch(name[: -len(SUFFIX)])}
    prepared -= binding  # just built, about to be bound
    with session or _session() as db:
        kept = {row[0] for row in db.query(ProjectTable.prepared).filter(ProjectTable.prepared.in_(prepared)).all()}
    stale = [f'{prepared_id}{SUFFIX}' for prepared_id in prepared - kept]
    left = []
    for name in journals:
        main = name[: -len('-journal')]
        if main not in names or main in stale:
            left.append(name)
            continue
        lock = _building_lock(main[: -len(SUFFIX)])
        if not lock.acquire(blocking=False):
            continue  # being written right now
        try:
            if not _recover(place / main):
                left += [main, name]  # not to be rolled back: prepared anew from the original when opened
        finally:
            lock.release()
    gone = parts + stale + left
    _remove_files(gone)
    files.tidy(_uploads)
    export.tidy()
    from . import jobs

    if jobs.processes():
        from . import worker

        worker.end_orphans(place)
    return len(gone)


def forget_unreachable(project_id=None, owner=None):
    """Bindings let go of files that left their project and take the name of the file they still read from;
    bindings without any file go, and with them prepared files no binding uses any more (after removing a file,
    all files or an add-on, after device sync, at start after a restore).

    Like every path here it takes ``_lock`` before the database, never the other way round."""
    gone = []
    with _lock, _session() as db, db.begin():
        query = db.query(ProjectTable)
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        if owner is not None:
            query = query.filter_by(owner=owner)
        for row in query.all():
            present = _present(db, row)
            kept = [upload for upload in row.uploads or [] if upload in present]
            if not kept:
                gone.append(row.id)
                db.delete(row)
            elif kept != list(row.uploads or []):
                row.uploads = kept
                row.name = present[kept[-1]]
        db.flush()
    for table_id in gone:
        withdraw(table_id=table_id)
    tidy()
    return len(gone)


_AFTER = 'myai.tables.after_commit'


def _after_commit(db, job):
    """Run ``job`` once the outermost transaction of ``db`` is committed, when no database work of it is open any
    more: a released savepoint (``begin_nested``) is no commit, and ``_lock`` is never waited for inside a write
    transaction. The jobs only tidy what is unreachable by then, so one that waits past a rollback does no harm."""
    from sqlalchemy import event

    if _AFTER not in db.info:
        db.info[_AFTER] = []
        event.listen(db, 'after_commit', _committed)
    db.info[_AFTER].append(job)


def _committed(session):
    if session.in_nested_transaction():
        return
    jobs, session.info[_AFTER] = session.info[_AFTER], []
    for job in jobs:
        try:
            job()
        except Exception:
            logger.warning('Tables of removed files or projects stay for now.', exc_info=True)


def forget_unreachable_later(db, project_id=None, owner=None):
    """Files left a project in ``db`` (device sync): its bindings follow after the commit."""
    _after_commit(db, lambda: forget_unreachable(project_id, owner))


def forget_project(db, project_id):
    """A project deleted in ``db`` (also by device sync): its bindings go with it, keys and files after the commit.

    Only keys of bindings that are really gone then end: when the deletion lay in a savepoint that was rolled back
    (a device sync group), the project and its tables stay, and so do their keys."""
    gone = [table_id for (table_id,) in db.query(ProjectTable.id).filter_by(project_id=project_id)]
    db.query(ProjectTable).filter_by(project_id=project_id).delete(synchronize_session=False)
    forget_kept(db, project_id=project_id)

    def follow():
        with _session() as fresh:
            kept = {table_id for (table_id,) in fresh.query(ProjectTable.id).filter(ProjectTable.id.in_(gone))}
        for table_id in gone:
            if table_id not in kept:
                withdraw(table_id=table_id)
        tidy()

    _after_commit(db, follow)


def forget_owner(owner):
    """A deleted account: its tables and prepared files go."""
    withdraw(owner=owner)
    with _session() as db, db.begin():
        db.query(ProjectTable).filter_by(owner=owner).delete(synchronize_session=False)
        forget_kept(db, owner=owner)
    tidy()


def clear_readings(db, owner):
    """„Alle Dateien löschen“: how the person's files were read goes in every project, here at once
    and on the other devices with the next sync (the mark ``ProjectTableCleared``, ``myai.tables.sync``)."""
    from sqlalchemy import inspect

    if not inspect(db.connection()).has_table(ProjectTableCleared.__tablename__):
        return
    now = _micros()
    for (project_id,) in db.query(Project.id).filter_by(owner=owner).all():
        mark = db.get(ProjectTableCleared, (owner, project_id))
        if mark is None:
            db.add(ProjectTableCleared(owner=owner, project_id=project_id, at=now))
        else:
            mark.at = min(max(now, mark.at + 1), MAX_STAMP - 1)
    for model in (ProjectTableChoice, ProjectTableReading):
        db.query(model).filter_by(owner=owner).delete(synchronize_session=False)
    from . import views

    views.forget(db, owner=owner)  # 14c: the kept views and their results go with how the files were read


def forget_kept(db, project_id=None, owner=None):
    """What a deleted project or account kept of its tables goes with it: the readings and the table directory
    (``files.forget``; the bytes with the next ``tidy``). Never with a single file, an add-on or its data."""
    from sqlalchemy import inspect

    from . import files

    from . import views

    files.forget(db, project_id=project_id, owner=owner)
    views.forget(db, project_id=project_id, owner=owner)
    if not inspect(db.connection()).has_table(ProjectTableChoice.__tablename__):
        return
    for model in (ProjectTableChoice, ProjectTableReading, ProjectTableCleared):
        query = db.query(model)
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        if owner is not None:
            query = query.filter_by(owner=owner)
        query.delete(synchronize_session=False)
