"""The table directory of a project and where the originals lie (14a A3, step 3).

A table file opened by „Datei hochladen“ is no project source: it takes no place among the project's files for the
chat, and no text of it goes into the project's summary. It is one entry per file version in ``project_table_files``
(``ProjectTableFile``): name, size, whether it is large, on which device it was opened, and whether it was removed on
purpose (``removed``, with „Rückgängig“). Where its bytes lie on this device says ``project_table_copies``
(``ProjectTableCopy``):

- a normal file (up to ``LARGE_BYTES``) lies in the attachment store like any upload (``upload:<id>``); the copy row
  names it, so that the attachment tidy keeps it, and holds its reference: the device sync carries the directory
  with the project (``myai.tables.sync``) and the file like a project file; it arrives in the attachment store and
  gets its copy row here (``arrived``). The backup takes it with the other uploads;
- a large file lies here, in ``<tables>/originals/<id>/<n>``, in parts of ``PART_BYTES``, each protected on its own
  in a protected profile (``atomic_io``). It stays on this device: other devices show where it lies, a backup
  names it as left out (``state``).

The same content opened again in any project of the person is one copy. A removed file keeps its bytes for
``KEEP_REMOVED_SECONDS`` (for „Rückgängig“); a deleted project, account or „Alle Dateien löschen“ take them at once.
Sizes are checked before the first byte is kept where they are known, and again while the bytes come.
"""

import hashlib
import io
import logging
import os
from pathlib import Path
import re
import shutil
from secrets import token_hex
from threading import Lock
from time import time_ns

from myai.base.database import (
    ProjectSource,
    ProjectTable,
    ProjectTableCleared,
    ProjectTableCopy,
    ProjectTableFile,
    ProjectTableUpdate,
)

from .prepare import TableError

LARGE_BYTES = 4 * 1024 * 1024  # above this a file is large: it stays on this device
MAX_PC_BYTES = 64 * 1024 * 1024  # On the PC files up to 64 MB open
MAX_PHONE_BYTES = 4 * 1024 * 1024  # on the phone up to 4 MB
MAX_LARGE_TOTAL = 2 * 1024**3  # large originals of one person on one device together
PART_BYTES = 4 * 1024 * 1024
MAX_FILES = 400  # file versions in one project's table directory
MAX_NAME = 200
SPARE_BYTES = 64 * 1024 * 1024  # free space left over after the original and twice its content
KEEP_REMOVED_SECONDS = 86_400
KINDS = {'.csv': 'csv', '.xlsx': 'xlsx'}
REF = 'file:'
_REVISION = re.compile(r'[0-9a-f]{64}\Z')
_STORE_ID = re.compile(r'[0-9a-f]{32}\Z')
_TOO_BIG_PC = 'Diese Datei ist größer als 64 MB. So große Tabellen lassen sich noch nicht öffnen.'
_TOO_BIG_PHONE = 'Auf dem Handy lassen sich Tabellen bis 4 MB öffnen. Größere bitte am PC öffnen.'
_GONE = 'Die Originaldatei ist nicht mehr da. Bitte lade sie noch einmal hoch.'
CHANGED_OUTSIDE = (
    'Die Datei wurde außerhalb von MyAI geändert. Mit „Daten aktualisieren“ übernimmst du die neue Fassung.'
)


class ChangedOutside(TableError):
    """The file in the MyAI-Ordner holds something else than this version: a table opened from it before opens
    as it was (``store.open_table``), and the page offers „Daten aktualisieren“."""

    def __init__(self):
        super().__init__(CHANGED_OUTSIDE, 409)


MISSING_OUTSIDE = 'Die Datei fehlt in deinem MyAI-Ordner. Wähle sie mit „Datei zuordnen“ wieder aus.'
LIBRARY_KIND = 'table'  # a large original in the Ablage (``myai.library.store``), named by its store id


def phone():
    return os.environ.get('MYAI_RUNTIME') == 'android'


def limit():
    """How large a table file may be on this device."""
    return MAX_PHONE_BYTES if phone() else MAX_PC_BYTES


def too_big():
    return TableError(_TOO_BIG_PHONE if phone() else _TOO_BIG_PC, 413)


def this_device():
    """``(home, home_name)``: which device a file was opened on, in words for the person."""
    return ('phone', 'Handy') if phone() else ('pc', 'PC')


def _now():
    return time_ns() // 1000


def stamp(db, owner, project_id, now=None, before=None):
    """When a change to the project's directory happens, in microseconds: now, but after the entry's own stamp
    (``before``) and after the project's mark of clearing all files, so that a device whose clock ran ahead never
    holds the others back (the later stamp wins, and nothing may lie before the mark); capped like A2's."""
    from .sync import MAX_STAMP

    mark = db.get(ProjectTableCleared, (owner, project_id))
    floor = max(mark.at if mark is not None else 0, before or 0) + 1
    return min(max(_now() if now is None else now, floor), MAX_STAMP - 1)


def ref(revision):
    """How a binding (``ProjectTable.uploads``) names a file of the directory."""
    return REF + revision


def revision_of(reference):
    """The revision a binding's reference names, or None for an upload (a project file)."""
    if type(reference) is str and reference.startswith(REF) and _REVISION.fullmatch(reference[len(REF) :]):
        return reference[len(REF) :]
    return None


def table_kind(name):
    return KINDS.get(Path(name or '').suffix.lower())


def clean_name(name):
    """The file's name as the person sees it: without folders, control characters and overlong parts."""
    name = Path(str(name or '').replace('\\', '/')).name
    name = ''.join(char for char in name if char.isprintable()).strip()
    if not name or table_kind(name) is None:
        raise TableError('Als Tabelle lassen sich CSV- und Excel-Dateien (.xlsx) öffnen.', 415)
    if len(name) > MAX_NAME:
        stem, suffix = name.rsplit('.', 1)
        name = stem[: MAX_NAME - len(suffix) - 1] + '.' + suffix
    return name


# ---------------------------------------------------------------- The store of large originals


def folder():
    from . import store

    return store.folder() / 'originals'


def _part(store_id, index):
    return folder() / store_id / f'{index:04d}'


def write_part(path, data):
    """One part of a large original or of a download (``export``); in a protected profile only protected (rather an
    error than plain text), like the uploads (``brain_json``: ``tables/originals``, ``tables/exports``)."""
    from myai.app import brain_json
    from myai.base.atomic_io import ProtectedJSONError, atomic_write_bytes

    try:
        atomic_write_bytes(path, data, require_protection=brain_json.active())
    except (brain_json.BrainFileError, ProtectedJSONError):
        raise TableError('Die Datei ließ sich gerade nicht geschützt ablegen. Bitte MyAI neu starten.', 503) from None


def read_part(path):
    from myai.base.atomic_io import read_file_bytes

    return read_file_bytes(path, limit=PART_BYTES)


# Large files still coming in, per person: ``{owner: {receiving: bytes}}``, so that uploads side by side never go
# past ``MAX_LARGE_TOTAL`` together (``Receiving._reserve``).
_COMING = {}
_COMING_LOCK = Lock()
_FULL = 'Große Tabellen-Dateien belegen auf diesem Gerät schon 2 GB. Bitte entferne zuerst ältere.'


class Receiving:
    """One file coming in, piece by piece: its SHA-256, its size, and its bytes either in memory (normal) or already
    in parts in the store (large). Once it is large, before its first part: room on this device for the largest file
    it may become (where its size was not announced) and the person's 2 GB with what else is coming in. ``close``
    drops whatever was not taken (``done``) and what it held of the 2 GB."""

    def __init__(self, owner, declared):
        self.owner = owner
        self.size = 0
        self.declared = declared
        self._hash = hashlib.sha256()
        self._buffer = bytearray()
        self._parts = 0
        self._store_id = None
        self._stored = None  # the person's large originals kept so far, read once when this file becomes large
        self.done = False

    def add(self, chunk):
        self.size += len(chunk)
        if self.size > limit():
            raise too_big()
        if self.declared is not None and self.size > self.declared:
            raise TableError('Die Datei kam anders an als angekündigt. Bitte noch einmal hochladen.', 400)
        self._hash.update(chunk)
        self._buffer += chunk
        if self.size > LARGE_BYTES:
            self._reserve()
        while len(self._buffer) >= PART_BYTES and self.size > LARGE_BYTES:
            self._flush(PART_BYTES)

    def _reserve(self):
        if self._stored is None:
            if self.declared is None:
                check_space(limit())
            from . import store

            with store._session() as db:
                self._stored = large_total(db, self.owner)
        wanted = max(self.size, self.declared or 0)
        with _COMING_LOCK:
            coming = _COMING.setdefault(self.owner, {})
            others = sum(size for receiving, size in coming.items() if receiving is not self)
            if self._stored + others + wanted > MAX_LARGE_TOTAL:
                raise TableError(_FULL, 507)
            coming[self] = wanted

    def _flush(self, count):
        if self._store_id is None:
            self._store_id = token_hex(16)
            (folder() / self._store_id).mkdir(mode=0o700, parents=True)
        write_part(_part(self._store_id, self._parts), bytes(self._buffer[:count]))
        del self._buffer[:count]
        self._parts += 1

    @property
    def large(self):
        return self.size > LARGE_BYTES

    def finish(self):
        """The revision; the last bytes of a large file go into the store."""
        if self.declared is not None and self.size != self.declared:
            raise TableError('Die Datei kam anders an als angekündigt. Bitte noch einmal hochladen.', 400)
        if self.size == 0:
            raise TableError('Die Datei ist leer.', 400)
        if self.large and self._buffer:
            self._flush(len(self._buffer))
        return self._hash.hexdigest()

    def data(self):
        return bytes(self._buffer)

    def close(self):
        with _COMING_LOCK:
            coming = _COMING.get(self.owner, {})
            coming.pop(self, None)
            if not coming:
                _COMING.pop(self.owner, None)
        if not self.done and self._store_id is not None:
            shutil.rmtree(folder() / self._store_id, ignore_errors=True)


def check_space(size):
    """Refuse before the first byte when this device has too little room: the original, twice its content for the
    prepared file and ``SPARE_BYTES`` must fit."""
    place = folder()
    probe = place
    while not probe.exists():
        probe = probe.parent
    needed = size * 3 + SPARE_BYTES
    if shutil.disk_usage(probe).free < needed:
        raise TableError(f'Auf diesem Gerät ist zu wenig Platz frei (nötig etwa {needed // 2**20} MB).', 507)


def large_total(db, owner):
    return sum(size for (size,) in db.query(ProjectTableCopy.size).filter(ProjectTableCopy.owner == owner,
                                                                         ProjectTableCopy.place.like('store:%')))  # fmt: skip


class Original:
    """The bytes of a table file, without holding a large one whole: ``size``, ``revision`` (SHA-256, worked out once),
    ``chunks()`` (pieces of at most ``PART_BYTES``), ``file()`` (seekable; reads one part at a time) and ``whole()``
    (all of it, for the work in a thread). A large file's parts are read from the store only when asked for; a file
    in the MyAI-Ordner (``path``, Ablage) is read from there, piece by piece."""

    def __init__(self, data=None, parts=None, size=None, path=None):
        self._data = data
        self._parts = parts or []
        self._path = path
        self.size = len(data) if data is not None else size
        self._revision = None

    def chunks(self):
        if self._data is not None:
            for start in range(0, len(self._data), PART_BYTES):
                yield self._data[start : start + PART_BYTES]
            return
        if self._path is not None:
            yield from self._read_path()
            return
        total = 0
        for index, path in enumerate(self._parts):
            part = _piece(path, index)
            total += len(part)
            if total > self.size:
                raise TableError(_GONE, 404)
            yield part
        if total != self.size:
            raise TableError(_GONE, 404)

    @property
    def revision(self):
        if self._revision is None:
            digest = hashlib.sha256()
            for chunk in self.chunks():
                digest.update(chunk)
            self._revision = digest.hexdigest()
        return self._revision

    def _read_path(self):
        """The file in the folder, in pieces; TableError (404) when it is gone or its size is not the one MyAI knows
        (changed outside MyAI: the revision check says so)."""
        total = 0
        try:
            with open(self._path, 'rb') as source:
                for part in iter(lambda: source.read(PART_BYTES), b''):
                    total += len(part)
                    if total > self.size:
                        raise TableError(_GONE, 404)
                    yield part
        except OSError:
            raise TableError(_GONE, 404) from None
        if total != self.size:
            raise TableError(_GONE, 404)

    def whole(self):
        return self._data if self._data is not None else b''.join(self.chunks())

    def file(self):
        if self._data is not None:
            return io.BytesIO(self._data)
        if self._path is not None:
            return io.BytesIO(self.whole())
        return io.BufferedReader(_PartsFile(self._parts, self.size))


def _piece(path, index):
    """Part ``index`` of a large original. When the Ablage filed the original into the MyAI-Ordner meanwhile (its
    parts go then, after the folder's file is written down), the same bytes come from that file; whether they are
    still the right ones says the revision check."""
    try:
        return read_part(path)
    except FileNotFoundError:
        found = in_folder(path.parent.name)
        if found is None:
            raise TableError(_GONE, 404) from None
    try:
        with open(found, 'rb') as source:
            source.seek(index * PART_BYTES)
            return source.read(PART_BYTES)
    except OSError:
        raise TableError(_GONE, 404) from None


class _PartsFile(io.RawIOBase):
    """The parts of a large original as one seekable file; keeps one part in memory."""

    def __init__(self, parts, size):
        self._parts, self._size, self._at = parts, size, 0
        self._index, self._part = None, b''

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._at

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._at, io.SEEK_END: self._size}[whence]
        self._at = max(0, base + offset)
        return self._at

    def readinto(self, buffer):
        if self._at >= self._size:
            return 0
        index, offset = divmod(self._at, PART_BYTES)
        if index != self._index:
            self._part, self._index = _piece(self._parts[index], index), index
        count = min(len(buffer), len(self._part) - offset)
        if count <= 0:
            raise TableError(_GONE, 404)
        buffer[:count] = self._part[offset : offset + count]
        self._at += count
        return count


def read(owner, revision, handler):
    """The bytes of a table file of this person on this device (``Original``), checked against ``revision``;
    TableError (404) when they are not here or not the same any more."""
    from myai.base.database import SessionLocal

    with SessionLocal() as db:
        copy = db.get(ProjectTableCopy, (owner, revision))
        place, size = (None, 0) if copy is None or copy.absent else (copy.place, copy.size)
        if place is None:
            raise _elsewhere(db, owner, revision, copy)
    kind, _, identifier = place.partition(':')
    if kind == 'upload':
        from . import store

        try:
            original = Original(store.upload_bytes(handler, owner, identifier, LARGE_BYTES))
        except TableError:
            if _in_ablage(identifier):  # replaced in the MyAI-Ordner („Daten aktualisieren“ from the folder)
                raise ChangedOutside() from None
            raise
        if original.revision != revision and _in_ablage(identifier):
            raise ChangedOutside()
    elif kind == 'store' and _STORE_ID.fullmatch(identifier):
        parts = _parts_of(identifier, size)
        for _ in range(2):  # the Ablage may be filing it just now (its parts go then): asked once more
            found = in_folder(identifier)
            if found is not None and found.is_file():
                original = Original(path=found, size=size)
                try:
                    same = original.revision == revision
                except TableError:
                    same = False
                if not same:
                    raise ChangedOutside()
                return original
            if size and all(path.is_file() for path in parts):
                break
        else:
            raise _not_here()
        if size > MAX_PC_BYTES:
            raise TableError(_GONE, 404)
        original = Original(parts=parts, size=size)
    else:
        raise TableError(_GONE, 404)
    if original.revision != revision:
        raise TableError(_GONE, 404)
    return original


def _in_ablage(upload):
    """Whether a normal file's attachment is one the Ablage keeps in the MyAI-Ordner (its bytes are that file's)."""
    from myai.library import place, store as library

    return place.current().folder is not None and library.entry(library.UPLOAD, upload) is not None


def _not_here():
    """Why a large original's bytes are not here: the MyAI-Ordner is away (a stick, a network drive: nothing is
    „fehlt“ then), its file is gone from there, or it is gone from this PC."""
    from myai.library import place

    if place.current().folder is None:
        return TableError(_GONE, 404)
    status, text = place.status()
    if status != place.REACHABLE:
        return TableError(text, 503)
    return TableError(MISSING_OUTSIDE, 404)


def in_folder(store_id):
    """Where a large original lies in the MyAI-Ordner (a whole file under its real name), or None while it lies in
    parts here („Nur in MyAI“, or waiting for the folder)."""
    from myai.library import store as library

    return library.locate(LIBRARY_KIND, store_id)


_ELSEWHERE = {
    'on_pc': '{words} Öffne sie dort.',
    'coming': 'Diese Datei kommt beim nächsten Abgleich.',
    'omitted': 'Diese Datei war nicht in der Sicherung. Wähle sie mit „Datei zuordnen“ wieder aus.',
}


def _elsewhere(db, owner, revision, copy):
    """Why the bytes of a file are not on this device, as TableError (404): the state of its entry (``state``)."""
    found = (
        db.query(ProjectTableFile)
        .filter_by(owner=owner, revision=revision)
        .order_by((ProjectTableFile.state == 'here').desc(), ProjectTableFile.at.desc())
        .first()
    )
    code, words = state(found, copy) if found is not None else ('gone', None)
    if code in _ELSEWHERE:
        return TableError(_ELSEWHERE[code].format(words=words), 404)
    return TableError(_GONE, 404)


# ---------------------------------------------------------------- The directory


def accept(db, owner, project_id, name, receiving, *, upload_handler, client_ip='local', expected=None):
    """Keep a file that came in (``Receiving``) as a version in the project's table directory, in ``db``'s
    transaction: ``ProjectTableFile``. The same content kept before is not stored twice; one removed before is here
    again. Another content under a name the project already has gets a number (``free_name``). The store's parts of a
    large file are taken or dropped here. ``expected`` („Datei zuordnen“, for a file left out of a restored backup):
    only exactly this file, under the name it has here; nothing else is kept."""
    revision = receiving.finish()
    if expected is not None and revision != expected:
        raise TableError('Das ist eine andere Datei. Bitte wähle genau die Datei, die hier fehlt.', 409)
    entry = db.get(ProjectTableFile, (owner, project_id, revision))
    # „Datei zuordnen“ keeps the name the project shows, whatever the chosen file is called.
    name = (
        entry.name if expected is not None and entry is not None else free_name(db, owner, project_id, name, revision)
    )
    if entry is None:
        count = db.query(ProjectTableFile).filter_by(owner=owner, project_id=project_id).count()
        if count >= MAX_FILES:
            raise TableError(
                f'In diesem Projekt liegen schon {MAX_FILES} Tabellen-Dateien. Bitte entferne zuerst ältere.', 409
            )
    copy = db.get(ProjectTableCopy, (owner, revision))
    if copy is not None and (copy.absent or _lost(copy)):
        if not copy.absent:  # gone from the MyAI-Ordner: the Ablage forgets the old file, the new one is filed
            lost = copy.place.partition(':')[2]
            _after_commit(db, lambda: released(lost))
        db.delete(copy)
        db.flush()
        copy = None
    if copy is None:
        if receiving.large:
            if large_total(db, owner) + receiving.size > MAX_LARGE_TOTAL:
                raise TableError(_FULL, 507)
            place = 'store:' + receiving._store_id
            receiving.done = True
            attachment = None
        else:
            identifier, attachment = _save_upload(upload_handler, owner, name, receiving.data(), client_ip)
            place = 'upload:' + identifier
        db.add(ProjectTableCopy(owner=owner, revision=revision, place=place, size=receiving.size, absent=False,
                                attachment=attachment))  # fmt: skip
    home, home_name = this_device()
    at = stamp(db, owner, project_id, before=entry.at if entry is not None else None)
    came = entry is None or entry.state != 'here'  # the upload brought it into the project (``store._fresh``)
    if entry is None:
        entry = ProjectTableFile(owner=owner, project_id=project_id, revision=revision)
        db.add(entry)
    entry.name, entry.kind, entry.size, entry.large = name, table_kind(name), receiving.size, receiving.large
    entry.home, entry.home_name, entry.state, entry.at, entry.came = home, home_name, 'here', at, came
    db.flush()
    _after_commit(db, lambda: _file_tables(owner, {revision}))
    return entry


def free_name(db, owner, project_id, name, revision):
    """„kasse (2).csv“, as file stores do: a name another file of the project already has (a table file or an
    uploaded file, case aside) gets the next free number, so that two files never look the same under „Dateien“."""
    taken = {
        found.name.casefold()
        for found in db.query(ProjectTableFile).filter_by(owner=owner, project_id=project_id, state='here')
        if found.revision != revision
    }
    taken |= {title.casefold() for (title,) in db.query(ProjectSource.title).filter_by(project_id=project_id,
                                                                                      kind='file')}  # fmt: skip
    stem, _, suffix = name.rpartition('.')
    stem, number, wanted = stem[: MAX_NAME - len(suffix) - 8], 1, name
    while wanted.casefold() in taken:
        number += 1
        wanted = f'{stem} ({number}).{suffix}'
    return wanted


def _save_upload(handler, owner, name, data, client_ip):
    """``(id, reference)`` of the bytes kept in the attachment store; the reference (JSON) is what the device sync
    carries for them."""
    from io import BytesIO
    import json

    from fastapi import HTTPException, UploadFile

    from myai.base.attachment_refs import attachment_ref, normalize_ref, upload_display_name

    if handler is None:
        raise TableError('Die Datei ließ sich gerade nicht ablegen. Bitte noch einmal versuchen.', 503)
    try:
        saved = handler.save_upload(UploadFile(BytesIO(data), filename=name), client_ip, owner)
    except HTTPException as exc:
        if exc.status_code == 429:
            raise TableError('Gerade kamen sehr viele Dateien. Bitte gleich noch einmal versuchen.', 429) from None
        raise TableError('Die Datei ließ sich gerade nicht ablegen. Bitte noch einmal versuchen.', 503) from None
    identifier = saved.get('id') if isinstance(saved, dict) else None
    if not isinstance(identifier, str) or not handler.validate_upload_id(identifier):
        raise TableError('Die Datei ließ sich gerade nicht ablegen. Bitte noch einmal versuchen.', 503)
    try:
        reference = normalize_ref({**attachment_ref(saved), 'name': upload_display_name(saved)})
    except ValueError:
        raise TableError('Die Datei ließ sich gerade nicht ablegen. Bitte noch einmal versuchen.', 503) from None
    return identifier, json.dumps(reference, ensure_ascii=False, sort_keys=True)


def attachment(copy):
    """The reference of a normal file's bytes here (a dict) for the device sync, or None."""
    import json

    if copy is None or copy.absent or not copy.attachment or not copy.place.startswith('upload:'):
        return None
    return json.loads(copy.attachment)


def arrived(db, owner, items, available):
    """Copy rows for normal files of the directory whose bytes came with the device sync: ``items`` are entries as
    the sync carries them (``myai.tables.sync``), ``available(owner, reference)`` whether the attachment store holds
    those bytes. Bytes already here under another upload stay where they are."""
    import json

    for item in items:
        reference = item['attachment']
        if reference is None or item['state'] != 'here' or db.get(ProjectTableCopy, (owner, item['revision'])):
            continue
        if available(owner, reference):
            db.add(ProjectTableCopy(owner=owner, revision=item['revision'], place='upload:' + reference['attachment_id'],
                                    size=item['size'], absent=False,
                                    attachment=json.dumps(reference, ensure_ascii=False, sort_keys=True)))  # fmt: skip
    db.flush()
    _after_commit(db, lambda: _file_tables(owner))


def entry(db, owner, project_id, revision):
    """The directory entry of a file version in the person's project that is here (not removed), or None."""
    if type(revision) is not str or not _REVISION.fullmatch(revision):
        return None
    found = db.get(ProjectTableFile, (owner, project_id, revision))
    return found if found is not None and found.state == 'here' else None


def local(db, owner, revision):
    copy = db.get(ProjectTableCopy, (owner, revision))
    return copy is not None and not copy.absent


def entries(db, owner, project_id):
    """The table files of a project, newest first, removed ones too (they show their state)."""
    return (
        db.query(ProjectTableFile)
        .filter_by(owner=owner, project_id=project_id)
        .order_by(ProjectTableFile.at.desc(), ProjectTableFile.revision)
        .all()
    )


def listed(db, owner, project_id):
    """The table files of a project as „Dateien“ shows them, newest first: ``{id, kind: 'table', title, upload,
    changed, state, note, large, earlier}``; ``note`` is the state in words (``state``). A file a newer one replaced
    („Daten aktualisieren“) is not listed itself: it is the newer one's ``earlier`` (an item like these, „Frühere
    Fassung“ before its note), as file stores show earlier versions behind a file. Removed ones are not listed (they
    come back with „Rückgängig“ or by opening the same file again)."""
    from datetime import datetime, timezone

    if not _kept(db):
        return []
    bound = set(db.query(ProjectTable.revision, ProjectTable.sheet_key).filter_by(owner=owner, project_id=project_id))
    found_here = entries(db, owner, project_id)
    here = {found.revision for found in found_here if found.state == 'here'}
    # Replaced by a newer file that is in the project: its entry (it travels) or a table of it here (as store._replaced).
    former = {
        link.revision: (link.at, link.to_revision)
        for link in db.query(ProjectTableUpdate).filter_by(owner=owner, project_id=project_id)
        if link.to_revision and (link.to_revision in here or (link.to_revision, link.to_sheet_key) in bound)
    }
    items = []
    for found in found_here:
        if found.state == 'removed':
            continue
        code, words = state(found, db.get(ProjectTableCopy, (owner, found.revision)))
        if found.revision in former:
            words = ' · '.join(filter(None, ('Frühere Fassung', words)))
        changed = datetime.fromtimestamp(found.at / 1_000_000, timezone.utc).replace(microsecond=0)
        items.append({
            'id': found.revision,
            'kind': 'table',
            'title': found.name,
            'upload': ref(found.revision),
            'changed': changed.isoformat().replace('+00:00', 'Z'),
            'state': code,
            'note': words,
            'large': found.large,
        })  # fmt: skip
    by_id = {item['id']: item for item in items}
    shown = []
    for item in items:
        if item['id'] in former:
            continue
        earlier = [
            (at, revision) for revision, (at, newer) in former.items() if newer == item['id'] and revision in by_id
        ]
        item['earlier'] = by_id[max(earlier)[1]] if earlier else None
        shown.append(item)
    return shown


# What a file is on this device (Plan A3, section 4), worked out anew each time from four facts; never stored.
STATES = {
    'here': None,
    'on_pc': 'Diese Datei liegt auf dem {home}.',
    'coming': 'Kommt beim nächsten Abgleich.',
    'removed': 'Am {day} entfernt.',
    'omitted': 'War nicht in der Sicherung.',
    'missing': 'Fehlt in deinem MyAI-Ordner.',
    'lost': 'Die Datei fehlt auf diesem PC.',
}


def state(entry, copy, device=None):
    """``(code, words)`` of a table file here: ``here`` (with „Nur auf diesem PC · 38 MB“ for a large one), ``on_pc``
    (large, its bytes on the device it was opened on), ``coming`` (normal, bytes not here yet), ``removed`` (on
    purpose, with the day), ``omitted`` (left out of a restored backup), ``missing`` (large, gone from the MyAI-Ordner
    outside MyAI). A normal file without a copy row has not come
    yet, whichever device it was opened on: where it came in, its copy row is written with it (``accept``), and
    nothing takes that row while the file is here."""
    from datetime import datetime, timezone

    device = device or this_device()[0]
    if entry.state == 'removed':
        day = datetime.fromtimestamp(entry.at / 1_000_000, timezone.utc).astimezone()
        return 'removed', STATES['removed'].format(day=f'{day.day}.{day.month}.')
    present = copy is not None and not copy.absent
    if present and entry.large and _lost(copy):
        from myai.library import place

        return 'missing', STATES['missing'] if place.current().folder is not None else STATES['lost']
    if present:
        return 'here', (
            f'Nur auf diesem {entry.home_name or "Gerät"} · {_megabytes(entry.size)}' if entry.large else ''
        )
    if copy is not None and copy.absent:
        return 'omitted', STATES['omitted']
    if entry.large:  # never travels: on a phone or another PC it lies where it was opened
        return 'on_pc', STATES['on_pc'].format(home='anderen PC' if device == 'pc' else entry.home_name or 'PC')
    return 'coming', STATES['coming']


def _megabytes(size):
    return f'{max(1, round(size / 1_000_000))} MB'


def remove(db, owner, project_id, revision):
    """„Entfernen“: the file is marked removed (it may come back with „Rückgängig“). Its tables in the project
    let go of it after the commit (``store.forget_unreachable``); its reading stays. The bytes stay for
    ``KEEP_REMOVED_SECONDS``."""
    found = entry(db, owner, project_id, revision)
    if found is None:
        raise TableError('Diese Datei liegt nicht in diesem Projekt.', 404)
    found.state, found.at = 'removed', stamp(db, owner, project_id, before=found.at)
    db.flush()
    _after_commit(db, lambda: _leave_folder(owner, revision))
    return found


def restore(db, owner, project_id, revision):
    """„Rückgängig“: a removed file is here again while its bytes still lie on this device."""
    found = db.get(ProjectTableFile, (owner, project_id, revision)) if _REVISION.fullmatch(str(revision)) else None
    if found is None or found.state != 'removed':
        raise TableError('Diese Datei liegt nicht in diesem Projekt.', 404)
    if not local(db, owner, revision):
        raise TableError('Die Datei ist schon weg. Bitte lade sie noch einmal hoch.', 410)
    if _replaced_outside(db.get(ProjectTableCopy, (owner, revision)), revision):
        raise TableError(
            'Die Datei wurde inzwischen außerhalb von MyAI geändert. Lade sie neu hoch, um die neue Fassung zu sehen.',
            410,
        )
    found.state, found.at = 'here', stamp(db, owner, project_id, before=found.at)
    db.flush()
    _after_commit(db, lambda: _file_tables(owner, {revision}))
    return found


def forget(db, project_id=None, owner=None):
    """A deleted project or account, or „Alle Dateien löschen“ (``owner``): its directory and which table replaced
    which go in ``db``'s transaction; the bytes nothing names any more go with the next ``tidy``."""
    if not _kept(db):
        return
    for model in (ProjectTableFile, ProjectTableUpdate):
        query = db.query(model)
        if owner is not None:
            query = query.filter_by(owner=owner)
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        query.delete(synchronize_session=False)


def _kept(db):
    from sqlalchemy import inspect

    return inspect(db.connection()).has_table(ProjectTableFile.__tablename__)


def tidy(upload_handler=None):
    """Bytes of table files nothing names any more go: no entry here, or only entries removed longer than
    ``KEEP_REMOVED_SECONDS`` ago. A large file's parts go at once; a normal file goes from the attachments when
    nothing else names it either (``chat_delete.remove_files``). Store folders no copy names (an import that stopped
    half way, older than an hour) go too."""
    from myai.base.database import SessionLocal

    cutoff = _now() - KEEP_REMOVED_SECONDS * 1_000_000
    uploads, folders = {}, []
    with SessionLocal() as db, db.begin():
        if not _kept(db):
            return
        wanted = {
            (owner, revision)
            for owner, revision, state, at in db.query(
                ProjectTableFile.owner, ProjectTableFile.revision, ProjectTableFile.state, ProjectTableFile.at
            )
            if state == 'here' or at > cutoff
        }
        named = set()
        for copy in db.query(ProjectTableCopy).all():
            kind, _, identifier = copy.place.partition(':')
            if (copy.owner, copy.revision) in wanted:
                if kind == 'store':
                    named.add(identifier)
                continue
            if kind == 'store' and _STORE_ID.fullmatch(identifier):
                folders.append(identifier)
            elif kind == 'upload':
                uploads.setdefault(copy.owner, set()).add(identifier)
            db.delete(copy)
    from myai.library import store as library

    for identifier in set(folders) - named:  # a folder another version still reads stays
        library.forget(LIBRARY_KIND, identifier)
        shutil.rmtree(folder() / identifier, ignore_errors=True)
    place = folder()
    if place.is_dir():
        for path in place.iterdir():
            if path.is_dir() and _STORE_ID.fullmatch(path.name) and path.name not in named and _old(path):
                shutil.rmtree(path, ignore_errors=True)
    if uploads and upload_handler is not None:
        from myai.chat_delete import remove_files

        for owner, identifiers in uploads.items():
            remove_files(owner, identifiers, upload_handler)


def _old(path):
    """A store folder left by an import that stopped: older than an hour (a running import writes into its own)."""
    from time import time

    try:
        return time() - path.stat().st_mtime > 3600
    except OSError:
        return False


# ---------------------------------------------------------------- Ablage (Teil C): the originals in the MyAI-Ordner
#
# With a MyAI-Ordner chosen, a table file lies there whole under its real name, in its project's folder
# (``Projekte/Café/kasse.csv``), the way „Dateien“ shows it. A large original is a store of its own (``LIBRARY_KIND``,
# named by its store id): its copy in MyAI is the parts (``Internal``), protected in a protected profile; filed into
# the folder, the parts go. A normal one is an upload: this directory names it for the folder (``register_namer``).
# The folder's file is read where it lies (``read``); when it was changed outside MyAI, the table says so
# (``changed_outside``) and „Daten aktualisieren“ takes the new content (``from_folder``), never by itself.


def _copies_of(db, store_id):
    return db.query(ProjectTableCopy).filter_by(place='store:' + store_id, absent=False).all()


def _wish(db, owner, revision):
    """Where a file of the directory belongs in the folder: ``Projekte/<Projekt>/<Name>`` of the oldest project
    that has it here; None if none does."""
    from myai.base.database import Project
    from myai.library import names

    found = (
        db.query(Project.name, ProjectTableFile.name)
        .join(ProjectTableFile, ProjectTableFile.project_id == Project.id)
        .filter(Project.owner == owner, ProjectTableFile.owner == owner, ProjectTableFile.revision == revision,
                ProjectTableFile.state == 'here')
        .order_by(Project.created_at, Project.id)
        .first()
    )  # fmt: skip
    return names.in_project(*found) if found is not None else None


def _parts_of(store_id, size):
    count = -(-size // PART_BYTES)
    return [_part(store_id, index) for index in range(count)]


def _internal(store_id):
    """The copy of a large original in MyAI (``myai.library.store.Internal``): its parts. When two versions share
    one file in the folder („Daten aktualisieren“ from the folder), the copy is the version the folder's file is."""
    from myai.base.database import SessionLocal
    from myai.library import store as library

    if not _STORE_ID.fullmatch(str(store_id)):
        return None
    with SessionLocal() as db:
        if not _kept(db):
            return None
        copies = sorted(_copies_of(db, store_id), key=lambda copy: copy.revision)
    if not copies:
        return None
    known = library.entry(LIBRARY_KIND, store_id)
    copy = next((item for item in copies if known and item.revision == known['sha256']), copies[0])
    parts = _parts_of(store_id, copy.size)

    def read():
        if not all(path.is_file() for path in parts):
            raise FileNotFoundError(store_id)
        return Original(parts=parts, size=copy.size).whole()

    def put(data):
        (folder() / store_id).mkdir(mode=0o700, parents=True, exist_ok=True)
        for index, path in enumerate(parts):
            write_part(path, data[index * PART_BYTES : (index + 1) * PART_BYTES])

    return library.Internal(
        copy.revision,
        read=read,
        put=put,
        drop=lambda: shutil.rmtree(folder() / store_id, ignore_errors=True),
        present=lambda: all(path.is_file() for path in parts),
        size=copy.size,
    )


def _plan(db):
    """Every large original of the device's person that belongs in the folder: ``(owner, store_id, wish)``."""
    from myai.library.uploads import keeper

    owner = keeper()
    if not owner or not _kept(db):
        return []
    found = {}
    for copy in db.query(ProjectTableCopy).filter(ProjectTableCopy.owner == owner, ProjectTableCopy.absent.is_(False),
                                                  ProjectTableCopy.place.like('store:%')):  # fmt: skip
        store_id = copy.place.partition(':')[2]
        wish = _wish(db, owner, copy.revision) if _STORE_ID.fullmatch(store_id) else None
        if wish is not None and store_id not in found:
            found[store_id] = wish
    return [(owner, store_id, wish) for store_id, wish in found.items()]


def _named(db, owner):
    """The normal files of the directory, for the folder like project files (``uploads.register_namer``)."""
    if not _kept(db):
        return {}
    found = {}
    for copy in db.query(ProjectTableCopy).filter(ProjectTableCopy.owner == owner, ProjectTableCopy.absent.is_(False),
                                                  ProjectTableCopy.place.like('upload:%')):  # fmt: skip
        wish = _wish(db, owner, copy.revision)
        if wish is not None:
            found.setdefault(copy.place.partition(':')[2], wish)
    return found


def _follow_project(owner, _project_names):
    """A project was renamed (``uploads.also_follow_project``): its large originals move to its new folder."""
    from myai.base.database import SessionLocal
    from myai.library import store as library

    with SessionLocal() as db:
        wanted = [(store_id, wish) for item_owner, store_id, wish in _plan(db) if item_owner == owner]
    for store_id, wish in wanted:
        if library.entry(LIBRARY_KIND, store_id) is not None:
            library.relocate(LIBRARY_KIND, store_id, wish)


def _connect():
    from myai.library import store as library, uploads

    library.register_kind(LIBRARY_KIND, _internal, plan=_plan)
    uploads.register_namer(_named)
    uploads.also_follow_project(_follow_project)


_connect()


def _after_commit(db, work):
    """Run ``work`` on the Ablage worker once ``db``'s transaction is committed (never for a rolled back one)."""
    from sqlalchemy import event

    from myai.library import store as library

    event.listen(db, 'after_commit', lambda _session: library.later(work), once=True)


def _file_tables(owner, revisions=None):
    """File what belongs in the folder now: the large originals (``store.file``) and the normal files (the upload
    store asks this directory, ``_named``). Only for the person who manages the device."""
    from myai.base.database import SessionLocal
    from myai.library import place, store as library
    from myai.library.uploads import keeper

    if place.current().folder is None or owner != keeper():
        return
    with SessionLocal() as db:
        large = [item for item in _plan(db) if item[0] == owner]
        normal = [
            copy.place.partition(':')[2]
            for copy in db.query(ProjectTableCopy).filter(ProjectTableCopy.owner == owner,
                                                          ProjectTableCopy.place.like('upload:%'))
            if revisions is None or copy.revision in revisions
        ]  # fmt: skip
    for _, store_id, wish in large:
        if library.locate(LIBRARY_KIND, store_id) is None:
            library.file(LIBRARY_KIND, store_id, owner, wish)
    _uploads_changed(owner, normal, gone=False)


def _uploads_changed(owner, identifiers, gone):
    from myai.engine.tool_utils import get_upload_handler

    library = getattr(get_upload_handler(), 'library', None)
    if library is not None and identifiers:
        library.changed(owner, identifiers, gone=gone)


def _leave_folder(owner, revision):
    """A file left its project (removed). Another project still has it: it moves there (``_wish``: the oldest).
    Another version reads the same file („Daten aktualisieren“ from the folder): that version keeps it, under its own
    checksum (``_hand_back``). Else it leaves the visible folder – only MyAI's own version: a file changed or gone
    outside MyAI keeps its row („geändert“, „fehlt“), so that nothing is lost and „Rückgängig“ finds it again."""
    from myai.base.database import SessionLocal
    from myai.library import place, store as library

    if place.current().folder is None:
        return
    with SessionLocal() as db:
        copy = db.get(ProjectTableCopy, (owner, revision))
        if copy is None:
            return
        kind, _, identifier = copy.place.partition(':')
        wish = _wish(db, owner, revision)
        if wish is not None:
            if kind == 'upload':
                _uploads_changed(owner, [identifier], gone=False)
            else:
                library.later(library.relocate, LIBRARY_KIND, identifier, wish)
            return
        if kind == 'upload':
            mine = library.entry(library.UPLOAD, identifier)
            heir = _heir(db, owner, revision, mine['path']) if mine is not None else None
            if heir is None:
                _uploads_changed(owner, [identifier], gone=True)
                return
        else:
            known = library.entry(LIBRARY_KIND, identifier)
            shared = [item for item in _copies_of(db, identifier) if item.revision != revision]
            kept = next((item for item in shared if _wish(db, owner, item.revision) is not None), None)
            if kept is not None:
                if known is not None and known['sha256'] == revision:  # the file was taken as this version
                    _hand_back(LIBRARY_KIND, identifier, owner, known['path'], kept.revision)
                return
            if known is not None and known['state'] == library.DA and not _unchanged(identifier, known):
                return
            heir = None
    if heir is None:
        library.withdraw(LIBRARY_KIND, identifier)
        return
    _hand_back(library.UPLOAD, heir[0], owner, mine['path'], heir[1])
    library.release(library.UPLOAD, identifier)
    _forget_copy(owner, revision, identifier)


def _unchanged(store_id, known):
    """Whether the file of a large original still lies in the folder as MyAI put it there (unknown while the
    folder is away: then nothing is decided)."""
    from myai.library import place

    if place.status()[0] != place.REACHABLE:
        return True
    found = in_folder(store_id)
    try:
        return found is not None and Original(path=found, size=found.stat().st_size).revision == known['sha256']
    except (OSError, TableError):
        return False


def _hand_back(kind, ident, owner, path, sha256):
    """The file at ``path`` goes back to a version whose bytes it does not hold (the person's own version): the
    Ablage keeps it as „geändert“ under that version's checksum, so that it is never taken for MyAI's own and never
    deleted or moved back into MyAI. Written under the Ablage's lock, as its scan does."""
    from myai.base.database import LibraryFile, SessionLocal
    from myai.library import place, store as library

    try:
        info = library.at(place.current().folder, path).stat()
    except (OSError, TypeError):
        info = None
    with library._lock, SessionLocal() as db:
        row = db.get(LibraryFile, (kind, ident)) or LibraryFile(kind=kind, ident=ident)
        row.owner, row.path, row.sha256, row.state = owner, path, sha256, library.GEAENDERT
        row.size, row.mtime_ns = (info.st_size, info.st_mtime_ns) if info is not None else (0, 0)
        db.merge(row)
        db.commit()


def _forget_copy(owner, revision, upload):
    """A version whose file went back to another version keeps no bytes of its own (MyAI's copy went when it took
    the file): its copy row and attachment go at once, so that nothing (device sync, „Rückgängig“ of removing, the
    attachments) names bytes that are not there. Its entry stays removed and travels as such."""
    from myai.base.database import SessionLocal
    from myai.chat_delete import remove_files
    from myai.engine.tool_utils import get_upload_handler

    with SessionLocal() as db, db.begin():
        copy = db.get(ProjectTableCopy, (owner, revision))
        if copy is not None and copy.place == 'upload:' + upload:
            db.delete(copy)
    handler = get_upload_handler()
    if handler is not None:
        remove_files(owner, {upload}, handler)


def _heir(db, owner, revision, path):
    """Another version still in a project whose normal file the Ablage knows at ``path`` (``(ident, revision)``):
    it takes the file when this version goes (an update from the folder taken back or cancelled), so that the file
    stays where it is."""
    from myai.library import store as library

    wanted = path.casefold()
    for copy in db.query(ProjectTableCopy).filter(ProjectTableCopy.owner == owner,
                                                  ProjectTableCopy.place.like('upload:%')):  # fmt: skip
        if copy.revision == revision or copy.absent or _wish(db, owner, copy.revision) is None:
            continue
        identifier = copy.place.partition(':')[2]
        known = library.entry(library.UPLOAD, identifier)
        if known is not None and known['path'].casefold() == wanted:
            return identifier, copy.revision
    return None


def _filed(copy):
    """``(kind, ident)`` under which the Ablage knows the file of a copy here: a large original or a normal file."""
    from myai.library import store as library

    if copy is None or copy.absent:
        return None
    kind, _, identifier = copy.place.partition(':')
    if kind == 'store' and _STORE_ID.fullmatch(identifier):
        return LIBRARY_KIND, identifier
    if kind == 'upload' and identifier:
        return library.UPLOAD, identifier
    return None


_SEEN = {}  # (path, size, mtime_ns) -> SHA-256 of a file in the folder, so that each change is worked out once
_SEEN_MAX = 64


def changed_outside(db, owner, revision):
    """Whether the file this table was read from now holds something else in the MyAI-Ordner (changed outside
    MyAI). Name, size and time first; the content is worked out only when they differ, once per change."""
    from myai.library import place, store as library

    if place.current().folder is None:
        return False
    where = _filed(db.get(ProjectTableCopy, (owner, revision)))
    path = library.locate(*where) if where is not None else None
    if path is None:
        return False
    try:
        info = path.stat()
    except OSError:
        return False  # gone: reading says „fehlt“
    known = library.entry(*where)
    if (
        known
        and known['state'] == library.DA
        and known['sha256'] == revision
        and (known['size'], known['mtime_ns']) == (info.st_size, info.st_mtime_ns)
    ):
        return False
    key = (str(path), info.st_size, info.st_mtime_ns)
    if key not in _SEEN:
        try:
            _SEEN[key] = Original(path=path, size=info.st_size).revision
        except TableError:
            return False
        while len(_SEEN) > _SEEN_MAX:
            _SEEN.pop(next(iter(_SEEN)))
    return _SEEN[key] != revision


def _replaced_outside(copy, revision):
    """A large original whose only file, in the MyAI-Ordner, holds something else now (changed outside MyAI): this
    version's bytes are nowhere any more."""
    store_id = copy.place.partition(':')[2] if copy is not None and copy.place.startswith('store:') else ''
    if not _STORE_ID.fullmatch(store_id) or all(path.is_file() for path in _parts_of(store_id, copy.size)):
        return False
    found = in_folder(store_id)
    try:
        return found is not None and Original(path=found, size=found.stat().st_size).revision != revision
    except (OSError, TableError):
        return False


def _lost(copy):
    """A large original whose bytes are nowhere on this device: neither its parts nor its file in the MyAI-Ordner
    (deleted or moved outside MyAI). Not while the folder is away: then nothing is known. Nothing is deleted for it;
    „Datei zuordnen“ or the same file uploaded again brings it back."""
    from myai.library import place

    store_id = copy.place.partition(':')[2] if copy.place.startswith('store:') else ''
    if not _STORE_ID.fullmatch(store_id) or (
        copy.size and all(path.is_file() for path in _parts_of(store_id, copy.size))
    ):
        return False
    if place.current().folder is not None:
        if place.status()[0] != place.REACHABLE:
            return False
        found = in_folder(store_id)
        if found is not None and found.is_file():
            return False
    return True


def search(db, owner, project_id, revision):
    """„Datei zuordnen“ looks in the MyAI-Ordner first: where a file with exactly the bytes of this large version
    lies that MyAI keeps for nothing else (moved or renamed outside MyAI, or put back after a backup), as a path
    from the folder; None when nothing is missing or nothing is found (the person then chooses the file)."""
    from myai.base.database import LibraryFile
    from myai.library import store as library

    found = entry(db, owner, project_id, revision)
    copy = db.get(ProjectTableCopy, (owner, revision))
    if found is None or not found.large:
        return None
    own = copy.place.partition(':')[2] if copy is not None and not copy.absent else None
    if own is not None and not _lost(copy):
        # Found meanwhile: the look of the folder followed it (moved or renamed outside MyAI) while the table said
        # it was missing. „Datei zuordnen“ names where it lies now.
        there = library.entry(LIBRARY_KIND, own)
        return there['path'] if there is not None and there['state'] == library.DA and in_folder(own) else None
    paths = library.find(found.size, revision)
    copies = {item.place.partition(':')[2] for item in db.query(ProjectTableCopy).filter(
        ProjectTableCopy.place.like('store:%'))}  # fmt: skip
    taken = {
        row.path
        for row in db.query(LibraryFile).filter(LibraryFile.path.in_(paths))
        if (row.kind, row.ident) != (LIBRARY_KIND, own) and (row.kind != LIBRARY_KIND or row.ident in copies)
    }  # a table row no copy names (left by a crash right after taking a file) holds nothing
    return next((path for path in paths if path not in taken), None)


def to_assign(db, owner, project_id, revision, relative):
    """Before „Übernehmen“ after ``search``: ``(store_id, fresh)`` for the file found at ``relative`` (a new store id
    for a version that has no copy here); the Ablage then takes the file (``store.assign_file``), and ``assigned``
    writes it down. TableError (409) when the file no longer lies there."""
    if not isinstance(relative, str) or search(db, owner, project_id, revision) != relative:
        raise TableError(NOT_THERE, 409)
    found = entry(db, owner, project_id, revision)
    copy = db.get(ProjectTableCopy, (owner, revision))
    if copy is not None and not copy.absent:
        return copy.place.partition(':')[2], False
    if large_total(db, owner) + found.size > MAX_LARGE_TOTAL:
        raise TableError(_FULL, 507)
    return token_hex(16), True


NOT_THERE = 'Die Datei liegt dort nicht mehr. Bitte wähle noch einmal „Datei zuordnen“.'


def assigned(db, owner, project_id, revision, store_id, fresh):
    """The file the Ablage took for this version is its copy from now on, in ``db``'s transaction."""
    found = entry(db, owner, project_id, revision)
    if found is None:
        raise TableError('Diese Datei liegt nicht in diesem Projekt.', 404)
    if fresh:
        copy = db.get(ProjectTableCopy, (owner, revision))
        if copy is not None:
            db.delete(copy)
            db.flush()
        db.add(ProjectTableCopy(owner=owner, revision=revision, place='store:' + store_id, size=found.size,
                                absent=False))  # fmt: skip
    found.home, found.home_name = this_device()
    found.at = stamp(db, owner, project_id, before=found.at)
    db.flush()
    return found


def released(store_id):
    """The Ablage forgets a file it took for a table that did not keep it (the file stays as it is)."""
    from myai.library import store as library

    library.release(LIBRARY_KIND, store_id)


def from_folder(db, owner, project_id, revision):
    """„Daten aktualisieren“ for a table whose file in the MyAI-Ordner was changed outside MyAI: the file's content
    as a new version of the same file (same name) in the project's directory, in ``db``'s transaction (the entry;
    the update's preview goes on from there). A large one shares the old version's place; a normal one is a new
    attachment (it travels with its own bytes). The Ablage takes the folder's file as the new version only on
    „Übernehmen“ (``adopted``), so that „Abbrechen“ leaves the folder as the person left it."""
    from myai.library import store as library

    copy = db.get(ProjectTableCopy, (owner, revision))
    found = entry(db, owner, project_id, revision)
    where = _filed(copy) if found is not None else None
    path = library.locate(*where) if where is not None else None
    if path is None:
        raise TableError('Diese Tabelle liegt nicht in deinem MyAI-Ordner.', 404)
    try:
        size = path.stat().st_size
    except OSError:
        raise TableError(MISSING_OUTSIDE, 404) from None
    large = where[0] == LIBRARY_KIND
    if size > limit():
        raise too_big()
    if not large and size > LARGE_BYTES:
        raise TableError(f'„{found.name}“ ist jetzt größer als 4 MB. Bitte lade die Datei neu hoch.', 413)
    original = Original(path=path, size=size)
    new = original.revision
    if new == revision:
        raise TableError('Die Datei ist unverändert.', 409)
    entry_new = db.get(ProjectTableFile, (owner, project_id, new))
    if db.get(ProjectTableCopy, (owner, new)) is None:
        place, attachment = copy.place, None
        if not large:
            from myai.engine.tool_utils import get_upload_handler

            identifier, attachment = _save_upload(get_upload_handler(), owner, found.name, original.whole(), 'local')
            place = 'upload:' + identifier
        db.add(ProjectTableCopy(owner=owner, revision=new, place=place, size=size, absent=False,
                                attachment=attachment))  # fmt: skip
    home, home_name = this_device()
    at = stamp(db, owner, project_id, before=entry_new.at if entry_new is not None else None)
    came = entry_new is None or entry_new.state != 'here'
    if entry_new is None:
        entry_new = ProjectTableFile(owner=owner, project_id=project_id, revision=new)
        db.add(entry_new)
    entry_new.name, entry_new.kind, entry_new.size, entry_new.large = found.name, found.kind, size, large
    entry_new.home, entry_new.home_name, entry_new.state, entry_new.at, entry_new.came = (
        home,
        home_name,
        'here',
        at,
        came,
    )
    db.flush()
    return entry_new


def adopted(db, owner, old, new):
    """„Übernehmen“ of an update whose new version is the changed file in the folder (``from_folder``): once
    committed, the Ablage takes that file as the new version (``claim``; a normal file's own copy in MyAI goes
    then), so that the old one no longer names it. For any other update the bytes differ and nothing happens."""
    from myai.library import store as library

    before = _filed(db.get(ProjectTableCopy, (owner, old)))
    after = _filed(db.get(ProjectTableCopy, (owner, new)))
    if before is None or after is None or before[0] != after[0]:
        return

    def claim():
        from myai.base.database import SessionLocal

        known = library.entry(*before)
        if known is None or not library.claim(*after, owner, known['path'], new) or after == before:
            return
        found = library.internal(*after)
        try:
            if found is not None:
                found.drop()
        except OSError:
            logging.getLogger(__name__).warning(
                'Die eigene Kopie einer übernommenen Datei bleibt liegen.', exc_info=True
            )
        # The old version's attachment held what is in the folder no more: it is not carried to other devices.
        with SessionLocal() as db, db.begin():
            copy = db.get(ProjectTableCopy, (owner, old))
            if copy is not None:
                copy.attachment = None

    _after_commit(db, claim)
