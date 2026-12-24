"""Changes made outside MyAI in the MyAI-Ordner (Ablage Teil B): MyAI looks, and follows what the person did.

When MyAI looks: at start, when the person opens a project's files (``project_routes.list_files``) and every few
minutes while MyAI runs (``start_periodic``). No watcher of the system. Compared are name, size and time first
(like ``photos/index.scan``); SHA-256 only where they differ. Placeholders of cloud folders are never read
(``cloud.online_only``).

| In the file manager | MyAI |
|---|---|
| renamed | recognised by its bytes; the project shows the new name: „‚kasse.csv‘ heißt jetzt ‚kasse-dez.csv‘.“ |
| moved into a subfolder of the project | the folder is made in the project too, the file lies in it |
| moved into another project's folder | the file belongs to that project now, with „Rückgängig“ |
| changed | a project file is read anew (a new file in the same place, other devices get it as such); a chat
  attachment counts as „geändert“, its new bytes are what MyAI reads |
| deleted or moved out of the MyAI-Ordner | „fehlt“: the entry stays (``relink``: „Datei zuordnen“, „Wieder holen“,
  „Aus MyAI entfernen“). Missing is never an order to delete – not here, not in the device sync |
| new in ``Projekte/<Projekt>/`` | a project file: „2 neue Dateien im Projekt ‚Café‘“ with „Rückgängig“ |
| new folder right under ``Projekte/`` | asked once: „‚Steuer 2026‘ (12 Dateien) als Projekt anlegen?“ |
| new in ``Chats/`` or anywhere else | stays as it is; MyAI does not touch it |

Only the files of the account that manages this device (``uploads.keeper``). What MyAI was told to leave alone
(„Rückgängig“, „Nein“, a file it could not read) is kept in a small file beside the profile (``MEMORY``).

Other stores join in the same way as uploads (``register``: what follows when one of their files was renamed,
moved or changed) and as ``Projekte/`` (``register_area``: what happens to new files below a top folder such as
``Bilder``). Their hooks run inside the look: ``handler()`` is the upload handler of the look, ``notice`` and
``remember`` make notices with „Rückgängig“, ``again`` has the next look read a file again.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
import contextvars
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
import logging
import os
from pathlib import Path, PurePosixPath
import stat
import threading
import time
import uuid

from myai.library import cloud, names, place, store, uploads

MEMORY = 'ablage-gesehen.json'
SKIPPED = {'desktop.ini', 'thumbs.db', '.ds_store'}
# A file written to just now may still be growing (a download, a copy): it is looked at next time.
SETTLING_NS = 3 * 1_000_000_000
# A file's time only moves in steps (FAT: 2 s): a change right after MyAI saw it can keep size and time. Such a file
# is read once more by the next look (as git does with „racily clean“ entries).
RACY_NS = 3 * 1_000_000_000
WALK_LIMIT = 100_000
EVERY_SECONDS = 300
WAIT_SECONDS = 20
SOON_SECONDS = 3  # how long opening a project's files waits for its look; a longer one goes on behind
MAX_NOTICES = 50
UNDO_SECONDS = 3600

log = logging.getLogger(__name__)
_running = threading.Lock()
_lock = threading.Lock()
_notices = []
_undo = {}
_questions = {}
_hooks = {}  # kind -> {'follow': …, 'changed': …}
_areas = {}  # top folder (casefold) -> arrived
_handler = contextvars.ContextVar('ablage_scan_handler', default=None)


@dataclass(frozen=True)
class Seen:
    size: int
    mtime_ns: int
    cloud: bool


class Refused(Exception):
    """A new file stays in the folder, with this reason. ``lasting``: for this version of the file (it is left
    alone until it changes); otherwise for now (a full project: tried again after a while)."""

    def __init__(self, reason, *, lasting=True):
        super().__init__(reason)
        self.lasting = lasting


# ---- other stores join in ----


def register(kind, *, follow=None, changed=None):
    """What follows for the files of ``kind`` (rows of ``store``) that were changed outside MyAI:
    ``follow(owner, ident, old, new) -> notices`` – renamed or moved from ``old`` to ``new`` (relative paths);
    ``changed(owner, folder, ident, relative, digest) -> notices`` – other bytes (``digest``) at ``relative``.
    A file of a kind without hooks only gets its state (fehlt, geändert)."""
    _hooks[kind] = {'follow': follow, 'changed': changed}


def register_area(top, arrived):
    """New files below ``top/`` (a folder right in the MyAI-Ordner, e.g. ``Bilder``) that no store counts as its
    own, that are finished (not written to in the last seconds), not a placeholder of a cloud folder and not left
    alone (``leave``): ``arrived(owner, folder, [(relative, Seen)]) -> notices``."""
    _areas[top.casefold()] = arrived


def handler():
    """The upload handler of the look that runs (for the hooks)."""
    found = _handler.get()
    if found is None:
        from myai.engine.tool_utils import get_upload_handler

        found = get_upload_handler()
    return found


@contextmanager
def using(upload_handler):
    """Hooks called outside a look (``relink``) see this upload handler."""
    token = _handler.set(upload_handler)
    try:
        yield
    finally:
        _handler.reset(token)


def _call(hook, *args):
    try:
        return list(hook(*args) or [])
    except Exception:
        log.warning('Ablage: eine Änderung im MyAI-Ordner ließ sich nicht nachziehen.', exc_info=True)
        return None


# ---- looking ----


def _skip(name):
    lowered = name.casefold()
    return (
        name.startswith(('.', '~$', store.TEMPORARY))
        or lowered in SKIPPED
        or name in (place.MARK, place.ABOUT)
        or lowered.endswith(('.tmp', '.crdownload', '.part'))
    )


def _junction(item):
    is_junction = getattr(item, 'is_junction', None)
    return bool(is_junction and is_junction())


def walk(folder):
    """Every file below the folder: ({relative path: Seen}, complete). No links or junctions, no hidden folders.
    ``complete`` is False when a folder could not be read or ``WALK_LIMIT`` was reached: then nothing may count
    as missing."""
    found, pending, seen, complete = {}, [Path(folder)], 0, True
    while pending:
        if seen >= WALK_LIMIT:
            return found, False
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            complete = False
            continue
        for item in entries:
            seen += 1
            try:
                if item.is_symlink() or _junction(item):
                    continue
                if item.is_dir(follow_symlinks=False):
                    if not item.name.startswith('.'):
                        pending.append(Path(item.path))
                    continue
                if _skip(item.name) or not item.is_file(follow_symlinks=False):
                    continue
                info = item.stat(follow_symlinks=False)
            except OSError:
                complete = False
                continue
            relative = Path(item.path).relative_to(folder).as_posix()
            found[relative] = Seen(info.st_size, info.st_mtime_ns, cloud.online_only(info))
    return found, complete


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _stat(folder, relative):
    """The file at ``relative`` as it is now (Seen), or None: not there, not a plain file, or reached through a
    link or junction."""
    path = store.at(folder, relative)
    try:
        info = os.stat(path, follow_symlinks=False)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode) or not store.holds(path):
        return None
    return Seen(info.st_size, info.st_mtime_ns, cloud.online_only(info))


class _Row:
    """What a row said when the look began (read without the Ablage's lock)."""

    __slots__ = ('path', 'size', 'mtime_ns', 'state')

    def __init__(self, row):
        self.path, self.size, self.mtime_ns, self.state = row.path, row.size or 0, row.mtime_ns, row.state


def _compare(folder, disk, since=None, complete=True):
    """Rows against the folder: states, sizes and times, renamed and moved files. ``since``: when the look before
    began (None: never); a row whose time is not clearly older is read again even with the same size and time.
    Returns (relinks, edits, untracked) for what follows.

    Two steps, so that MyAI can file and move files while a look runs: first the reading (hashing) without the
    Ablage's lock, from the walk and the rows as they were; then, under the lock, the rows as they are now – a
    row whose file disagrees with the walk is looked at again right there, and a hash counts only for exactly the
    file it was made of. What does not fit any more waits for the next look; nothing counts as missing on an
    older picture."""
    from myai.base.database import LibraryFile, SessionLocal

    by_case = {relative.casefold(): relative for relative in disk}
    states = (store.DA, store.GEAENDERT, store.FEHLT)

    def racy(row):
        return since is None or row.mtime_ns + RACY_NS > since

    # 1. Reading, without the lock.
    hashed = {}

    def hash_now(relative):
        seen = _stat(folder, relative)
        if seen is None or seen.cloud or relative in hashed:
            return
        try:
            digest = _sha(store.at(folder, relative))
        except OSError:
            return
        if _stat(folder, relative) == seen:  # not changed while it was read
            hashed[relative] = (seen, digest)

    with SessionLocal() as db:
        before = [_Row(row) for row in db.query(LibraryFile).filter(LibraryFile.state.in_(states))]
    owned_before = {row.path.casefold() for row in before if row.state != store.FEHLT}
    sizes = set()
    for row in before:
        relative = by_case.get(row.path.casefold())
        seen = disk.get(relative) if relative else None
        if seen is None:
            sizes.add(row.size)
        elif not seen.cloud and (
            row.state == store.FEHLT or (seen.size, seen.mtime_ns) != (row.size, row.mtime_ns) or racy(row)
        ):
            hash_now(relative)
    if complete:
        for relative, seen in disk.items():
            if relative.casefold() not in owned_before and not seen.cloud and seen.size in sizes:
                hash_now(relative)

    def digest_of(relative, seen):
        found = hashed.get(relative)
        return found[1] if found is not None and found[0] == seen else None

    # 2. Deciding, under the lock, on the rows as they are now.
    relinks, edits, missing = [], [], []
    with store._lock, SessionLocal() as db:
        rows = db.query(LibraryFile).filter(LibraryFile.state.in_(states)).all()
        owned = {row.path.casefold() for row in rows if row.state != store.FEHLT}
        for row in rows:
            relative = by_case.get(row.path.casefold())
            seen = disk.get(relative) if relative else None
            if seen is None or (seen.size, seen.mtime_ns) != (row.size, row.mtime_ns):
                # The walk is older than the row, or the file changed: how it is now.
                relative, seen = row.path, _stat(folder, row.path)
            if seen is None:
                missing.append(row)
                continue
            if seen.cloud:
                continue
            differs = (seen.size, seen.mtime_ns) != (row.size, row.mtime_ns)
            if row.state == store.FEHLT:
                if relative.casefold() in owned:
                    continue
                differs = True  # its path holds a file again: the file come back, or a new version of it
            elif not (differs or racy(row)):
                continue
            digest = digest_of(relative, seen)
            if digest is None:
                continue  # read next time
            row.path, row.size, row.mtime_ns = relative, seen.size, seen.mtime_ns
            owned.add(relative.casefold())
            if digest == row.sha256:
                row.state = store.DA
            elif differs or row.state == store.DA:
                row.state = store.GEAENDERT
                edits.append((row.kind, row.ident, row.owner, relative, digest))
        untracked = {relative: seen for relative, seen in disk.items() if relative.casefold() not in owned}
        taken = set()
        if complete:
            by_size = defaultdict(list)
            for relative, seen in untracked.items():
                if not seen.cloud:
                    by_size[seen.size].append(relative)
            for row in missing:
                hits = [
                    relative
                    for relative in by_size.get(row.size or 0, ())
                    if relative not in taken and digest_of(relative, _stat(folder, relative)) == row.sha256
                ]
                if hits:
                    home = PurePosixPath(row.path).parent
                    relative = sorted(hits, key=lambda hit: (PurePosixPath(hit).parent != home, hit))[0]
                    taken.add(relative)
                    old = row.path
                    row.path, row.size, row.mtime_ns = relative, untracked[relative].size, untracked[relative].mtime_ns
                    row.state = store.DA
                    relinks.append((row.kind, row.ident, row.owner, old, relative))
                elif row.state != store.FEHLT:
                    row.state = store.FEHLT  # the entry stays; nothing is deleted anywhere
        db.commit()
    return relinks, edits, {relative: seen for relative, seen in untracked.items() if relative not in taken}


def scan(handler=None, wait=0):
    """One look at the MyAI-Ordner; the notices it made (also kept for ``take``). Nothing while the folder is
    not there: a folder away as a whole never makes a file „fehlt“. While another look runs: with ``wait``
    (seconds) until it is done – what it followed is then in place – otherwise at once."""
    if not _running.acquire(blocking=False):
        if wait and _running.acquire(timeout=wait):
            _running.release()
        return []
    try:
        from myai.library import move

        folder = place.current().folder
        owner = uploads.keeper()
        if folder is None or not owner or place.status()[0] != place.REACHABLE:
            return []
        if move.running() or move._journal().exists():
            return []  # mid-move the rows and the place disagree for a moment; the next look sees it settled
        started = time.time_ns()
        with using(handler):
            notices = _look(folder, owner, started)
            # What waits gets its next try (e.g. a new version whose earlier one was open in a program).
            store.settle()
        memory = _memory()
        memory['zuletzt'] = started
        _keep(memory)
        _publish(notices)
        return notices
    except Exception:
        log.warning('Ablage: das Durchsehen des MyAI-Ordners ist fehlgeschlagen.', exc_info=True)
        return []
    finally:
        _running.release()


def _look(folder, owner, started):
    disk, complete = walk(folder)
    relinks, edits, untracked = _compare(folder, disk, _memory()['zuletzt'], complete)
    notices = []
    for kind, ident, row_owner, old, new in relinks:
        follow = _hooks.get(kind, {}).get('follow')
        if follow is not None and row_owner == owner:
            notices += _call(follow, owner, ident, old, new) or []
    for kind, ident, row_owner, relative, digest in edits:
        changed = _hooks.get(kind, {}).get('changed')
        if changed is not None and row_owner == owner:
            done = _call(changed, owner, folder, ident, relative, digest)
            notices += done if done is not None else again(kind, ident)
    memory, groups = _memory(), defaultdict(list)
    for relative, seen in sorted(untracked.items()):
        top = relative.split('/', 1)[0].casefold() if '/' in relative else None
        if top not in _areas or seen.cloud or started - seen.mtime_ns < SETTLING_NS:
            continue  # read once it is here and finished
        if memory['liegen'].get(relative.casefold()) != [seen.size, seen.mtime_ns]:
            groups[top].append((relative, seen))
    for top, items in groups.items():
        notices += _call(_areas[top], owner, folder, items) or []
    return notices


# ---- following in the projects ----


def _projects(db, owner):
    """This person's projects by the name of their folder (as Windows compares)."""
    from myai.base.database import Project

    return {names.folder(project.name).casefold(): project for project in db.query(Project).filter_by(owner=owner)}


def _where(db, owner, relative):
    """(project, subfolder name or None) for a path below ``Projekte/<Projekt>/``, else (None, None). What lies in
    ``Projekte/<Projekt>/Aus Chats/`` are the chats' files, never the project's."""
    parts = relative.split('/')
    if len(parts) < 3 or parts[0].casefold() != names.PROJECTS.casefold():
        return None, None
    if len(parts) >= 4 and parts[2].casefold() == names.FROM_CHATS.casefold():
        return None, None
    project = _projects(db, owner).get(parts[1].casefold())
    if project is None:
        return None, None
    return project, parts[2] if len(parts) >= 4 else None


def notice(project, text, undo=None):
    """A notice for the project's files (``project`` None: for none), with an „Rückgängig“ token or None."""
    return {'id': uuid.uuid4().hex, 'project': project, 'text': text, 'undo': undo}


def _quoted(items, most=5):
    shown = ', '.join(f'„{item}“' for item in items[:most])
    return shown + (f' und {len(items) - most} weitere' if len(items) > most else '')


def _room(db, project_id):
    from myai import project_sources as sources

    return sources.MAX_SOURCES - sources.sources_for(db, project_id).count()


def _full(name):
    from myai import project_sources as sources

    return Refused(
        f'Im Projekt „{name}“ ist kein Platz mehr: höchstens {sources.MAX_SOURCES} Dateien, Antworten und Dokumente.',
        lasting=False,
    )


def _follow(owner, ident, old, new):
    """An upload of MyAI's was renamed or moved in the folder: the project follows."""
    from myai import project_sources as sources
    from myai.base.database import SessionLocal

    notices, joined, upload_handler = [], None, handler()
    with SessionLocal() as db:
        holders = sources.file_sources(db, owner, ident)
        target, sub = _where(db, owner, new)
        if holders:
            notices += _moved(db, upload_handler, ident, holders[0], target, sub, old, new)
            db.commit()
        elif target is not None:
            joined = (target.id, sub)
    if not holders:
        old_name, new_name = old.rsplit('/', 1)[-1], new.rsplit('/', 1)[-1]
        if new_name != old_name:
            upload_handler.library.rename(ident, new_name)
        if joined is not None:  # an attachment laid into a project's folder: it joins the project
            notices += _add(upload_handler, owner, joined[0], [(ident, new, joined[1])], known=True)
    return notices


def _moved(db, handler, ident, holder, target, sub, old, new):
    """A project file renamed, put into a subfolder, or into another project's folder."""
    from myai import project_sources as sources
    from myai import project_workspace as shelf

    project, source = holder
    old_name, new_name = old.rsplit('/', 1)[-1], new.rsplit('/', 1)[-1]
    notices = []
    if new_name != old_name:
        sources.rename_file(source, new_name)
        handler.library.rename(ident, new_name)
        notices.append(notice(project.id, f'„{old_name}“ heißt jetzt „{new_name}“.'))
    if target is not None and target.id != project.id:
        if sources.sources_for(db, target.id).filter_by(kind='file', reference=ident).first() is not None:
            text = f'„{new_name}“ ist schon im Projekt „{target.name}“ und bleibt auch in „{project.name}“.'
            return [*notices, notice(project.id, text)]
        if _room(db, target.id) <= 0:
            return [*notices, notice(project.id, f'„{new_name}“ bleibt in „{project.name}“. {_full(target.name)}')]
        before = shelf.folder_of(project, source.id)
        folder_id = shelf.ensure_folder(target, sub) if sub else None
        moved = sources.move_file(db, source, target, folder_id)
        undo = remember(
            {
                'do': 'projekt',
                'ident': ident,
                'source': moved.id,
                'from': project.id,
                'from_folder': before,
                'to': target.id,
                'old': old,
                'new': new,
            }
        )
        text = f'„{new_name}“ gehört jetzt zum Projekt „{target.name}“.'
        notices += [notice(target.id, text, undo), notice(project.id, text, undo)]
    elif target is not None:
        folder_id = shelf.ensure_folder(project, sub) if sub else None
        if folder_id != shelf.folder_of(project, source.id):
            shelf.place(project, source.id, folder_id, present={source.id})
    return notices


def _upload(handler, owner, data, name):
    """The bytes as an upload of this person (the same bytes give the same upload). Not counted against the
    upload rate: the files come from the person's own folder."""
    from fastapi import HTTPException
    from starlette.datastructures import UploadFile

    try:
        found = handler.save_upload(UploadFile(BytesIO(data), filename=name), 'MyAI-Ordner', owner=owner, limited=False)
    except HTTPException as error:
        log.info('Ablage: eine Datei aus dem MyAI-Ordner wurde nicht übernommen (%s).', error.detail)
        raise Refused('Diese Art Datei kann MyAI nicht übernehmen.') from None
    return found['id']


def _read(folder, relative):
    from myai.project_sources import MAX_SOURCE_BYTES

    path = store.at(folder, relative)
    if not store.holds(path):
        raise OSError(f'not a plain file in the MyAI-Ordner: {relative}')
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise Refused('Projektdateien dürfen höchstens 4 MB groß sein.')
    return path.read_bytes()


def _values(handler, owner, ident, pictures=False):
    from fastapi import HTTPException

    from myai import project_sources as sources

    try:
        return sources.file_values(handler, owner, ident, pictures=pictures)
    except HTTPException as error:
        raise Refused(str(error.detail)) from None


def _own(ident, owner, relative, digest):
    """The file in the folder is this upload's from now on (nothing written); MyAI's own copy goes only then."""
    if store.entry(store.UPLOAD, ident) is not None:
        return False
    if not store.claim(store.UPLOAD, ident, owner, relative, digest):
        return False
    found = store.internal(store.UPLOAD, ident)
    if found is not None:
        found.drop()
    return True


def _changed(owner, folder, ident, relative, digest):
    """An upload of MyAI's was changed in the folder. A project file is read anew in every project that names it
    (the original and its copy): a new file in its place – unless a chat (or another part of MyAI) still names the
    upload; then the projects read the new bytes of the same file, as the chat does."""
    from myai import project_sources as sources
    from myai.base.database import ProjectSource, SessionLocal

    upload_handler = handler()
    with SessionLocal() as db:
        found = sources.file_sources(db, owner, ident)
        if not found:
            return []  # a chat attachment: „geändert“, its new bytes are what MyAI reads
        holders = [(project.id, source.id, source.title) for project, source in found]
        picture = sources.is_picture(found[0][1])
    name = holders[0][2]
    shared = uploads.named_besides_projects(owner, ident)
    try:
        data = _read(folder, relative)
        if hashlib.sha256(data).hexdigest() != digest:
            return again(store.UPLOAD, ident)  # changed again meanwhile
        fresh = ident if shared else _upload(upload_handler, owner, data, name)
        values = _values(upload_handler, owner, fresh, pictures=picture)
    except Refused as reason:
        return [notice(project_id, f'„{title}“ wurde geändert. {reason}') for project_id, _, title in holders]
    except OSError:
        return again(store.UPLOAD, ident)
    notices, taken = [], False
    with SessionLocal() as db:
        for project_id, source_id, title in holders:
            source = db.get(ProjectSource, source_id)
            if source is None:
                continue
            twin = sources.sources_for(db, source.project_id).filter_by(kind='file', reference=fresh).first()
            if twin is not None and twin.id != source.id:
                notices.append(
                    notice(
                        project_id, f'„{title}“ hat jetzt denselben Inhalt wie „{twin.title}“ und bleibt, wie es war.'
                    )
                )
                continue
            sources.take_version(source, fresh, values)
            taken = True
            notices.append(notice(project_id, f'„{title}“ wurde geändert. MyAI hat die Datei neu gelesen.'))
        db.commit()
    if taken and fresh != ident:
        _own(fresh, owner, relative, digest)
        # The old version: MyAI no longer counts the folder's file as it; it stays as the earlier version
        # (``take_version``), with its bytes where another device still has them.
        store.release(store.UPLOAD, ident)
    return notices


def again(kind, ident):
    """The next look reads this file again (its row forgets the time it saw). Returns no notices."""
    from myai.base.database import LibraryFile, SessionLocal

    with store._lock, SessionLocal() as db:
        row = db.get(LibraryFile, (kind, ident))
        if row is not None:
            row.mtime_ns = 0
            db.commit()
    return []


def _arrived(owner, folder, items):
    """The area ``Projekte/``: new files in ``Projekte/<Projekt>/`` become project files; a new folder right under
    ``Projekte/`` is asked about once. ``Aus Chats`` holds the chats' files: what lies there stays as it is."""
    from myai.base.database import SessionLocal

    memory = _memory()
    groups, folders = defaultdict(list), defaultdict(int)
    with SessionLocal() as db:
        projects = _projects(db, owner)
        for relative, seen in items:
            parts = relative.split('/')
            if len(parts) < 3 or _held_back(relative, seen):
                continue
            project = projects.get(parts[1].casefold())
            if project is None:
                if parts[1].casefold() not in memory['kein_projekt']:
                    folders[parts[1]] += 1
                continue
            if len(parts) >= 4 and parts[2].casefold() == names.FROM_CHATS.casefold():
                continue
            groups[project.id].append((relative, parts[2] if len(parts) >= 4 else None, seen))
    notices = []
    for project_id, group in groups.items():
        notices += _add(handler(), owner, project_id, group, folder=folder)
    with _lock:
        for name, count in folders.items():
            _questions[name.casefold()] = {'name': name, 'count': count}
    return notices


def _add(upload_handler, owner, project_id, items, *, folder=None, known=False):
    """Files of the folder into the project: new ones (``items``: (relative, subfolder, Seen)) or, with ``known``,
    uploads of MyAI's that were moved there ((ident, relative, subfolder)). Only a file the project did not have
    is added (and taken back by „Rückgängig“); a copy of one of its files stays only in the folder. What does not
    fit is said once, with the names, per reason."""
    from fastapi import HTTPException

    from myai import project_sources as sources
    from myai import project_workspace as shelf
    from myai.base.database import Project, SessionLocal

    added, refused, memory = [], defaultdict(list), _memory()
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None:
            return []
        title, room = project.name, _room(db, project_id)
    for item in items:
        relative = item[1] if known else item[0]
        name = relative.rsplit('/', 1)[-1]
        try:
            if known:
                ident, _, sub = item
                digest = None
            else:
                _, sub, seen = item
                if room <= 0:
                    raise _full(title)
                data = _read(folder, relative)
                digest = hashlib.sha256(data).hexdigest()
                ident = _upload(upload_handler, owner, data, name)
            with SessionLocal() as db:
                twin = sources.sources_for(db, project_id).filter_by(kind='file', reference=ident).first()
                if twin is not None:
                    if known:
                        continue  # the project has it already
                    raise Refused(f'Denselben Inhalt hat schon „{twin.title}“.')
            if room <= 0:
                raise _full(title)
            values = _values(upload_handler, owner, ident)
            with SessionLocal() as db:
                project = db.get(Project, project_id)
                try:
                    source = sources.add_source(db, project, 'file', ident, values)
                except HTTPException as error:
                    raise Refused(str(error.detail), lasting=False) from None
                if sub:
                    shelf.place(project, source.id, shelf.ensure_folder(project, sub), present={source.id})
                db.commit()
                room -= 1
                added.append({'source': source.id, 'ident': ident, 'relative': relative, 'known': known})
            if not known and not _own(ident, owner, relative, digest):
                memory['liegen'][relative.casefold()] = [seen.size, seen.mtime_ns]  # the same bytes lie elsewhere
        except Refused as reason:
            refused[str(reason)].append(name)
            if not known:
                if reason.lasting:
                    memory['liegen'][relative.casefold()] = [seen.size, seen.mtime_ns]
                else:
                    _hold_back(relative, seen)
        except OSError:
            continue
    _keep(memory)
    notices = []
    for reason, left in refused.items():
        text = (
            f'„{left[0]}“ bleibt nur im Ordner.'
            if len(left) == 1
            else f'{len(left)} Dateien bleiben nur im Ordner: {_quoted(left)}.'
        )
        notices.append(notice(project_id, f'{text} {reason}'))
    if added:
        text = (
            f'„{added[0]["relative"].rsplit("/", 1)[-1]}“ ist jetzt im Projekt „{title}“.'
            if len(added) == 1
            else f'{len(added)} neue Dateien im Projekt „{title}“.'
        )
        notices.append(notice(project_id, text, remember({'do': 'neu', 'project': project_id, 'items': added})))
    return notices


# A file that did not fit for now (a full project): tried again after a while, not every look, said once.
HOLD_SECONDS = 3600
_held = {}


def _hold_back(relative, seen):
    with _lock:
        _held[relative.casefold()] = (seen.size, seen.mtime_ns, time.monotonic())


def _held_back(relative, seen):
    with _lock:
        found = _held.get(relative.casefold())
        if found is None:
            return False
        if found[:2] != (seen.size, seen.mtime_ns) or time.monotonic() - found[2] > HOLD_SECONDS:
            _held.pop(relative.casefold(), None)
            return False
        return True


# ---- what MyAI was told to leave alone ----


def _memory_file():
    return place.data_dir() / MEMORY


def _memory():
    try:
        raw = json.loads(_memory_file().read_bytes())
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    lying, no, last = raw.get('liegen'), raw.get('kein_projekt'), raw.get('zuletzt')
    return {
        'liegen': {key: value for key, value in (lying or {}).items() if isinstance(value, list)},
        'kein_projekt': [name for name in (no or []) if isinstance(name, str)],
        'zuletzt': last if isinstance(last, int) else None,  # when the last whole look began (ns)
    }


def _keep(memory):
    from myai.base.atomic_io import atomic_write_json

    atomic_write_json(_memory_file(), memory)


# ---- notices, „Rückgängig“, the question ----


def remember(action):
    """Keep ``action`` for „Rückgängig“ (an hour); its token goes with the notice. ``action['do']`` names what
    undoes it (``relink.register_undo``)."""
    token = uuid.uuid4().hex
    with _lock:
        now = time.monotonic()
        for key in [key for key, (stamp, _) in _undo.items() if now - stamp > UNDO_SECONDS]:
            _undo.pop(key, None)
        _undo[token] = (now, action)
    return token


def _publish(notices):
    with _lock:
        _notices.extend(notices)
        del _notices[:-MAX_NOTICES]


def take(project=None):
    """The notices for this project (or those for no project), each said once."""
    with _lock:
        mine = [notice for notice in _notices if notice['project'] == project]
        _notices[:] = [notice for notice in _notices if notice['project'] != project]
    return mine


def questions():
    """New folders right under ``Projekte/``: [{name, count}] – asked until answered."""
    with _lock:
        return sorted(_questions.values(), key=lambda item: item['name'].casefold())


def undo_action(token):
    with _lock:
        found = _undo.pop(token, None)
    return found[1] if found else None


def forget_question(name, *, never=False):
    with _lock:
        _questions.pop(name.casefold(), None)
    if never:
        memory = _memory()
        if name.casefold() not in memory['kein_projekt']:
            memory['kein_projekt'].append(name.casefold())
        _keep(memory)


def leave(relative, size, mtime_ns):
    """This file stays as it is in the folder from now on (until it changes)."""
    leave_all([(relative, size, mtime_ns)])


def leave_all(items):
    """``leave`` for many files: ``(relative, size, mtime_ns)`` each."""
    memory = _memory()
    for relative, size, mtime_ns in items:
        memory['liegen'][relative.casefold()] = [size, mtime_ns]
    _keep(memory)


def soon(upload_handler, wait=SOON_SECONDS):
    """A look on the Ablage's worker (never in the caller's thread, never under a request); waits at most ``wait``
    seconds for it. What a longer look finds comes with the next listing."""
    finished = threading.Event()

    def look():
        try:
            scan(upload_handler, wait=WAIT_SECONDS)
        finally:
            finished.set()

    store.later(look)
    return finished.wait(wait)


# ---- every few minutes ----

_periodic = {'thread': None}


def start_periodic(handler, every=EVERY_SECONDS):
    """While MyAI runs: a look every few minutes (on the Ablage's worker, one at a time)."""
    if _periodic['thread'] is not None:
        return

    def loop():
        while True:
            time.sleep(every)
            if place.current().folder is not None:
                store.later(scan, handler)

    _periodic['thread'] = threading.Thread(target=loop, name='myai-ablage-durchsehen', daemon=True)
    _periodic['thread'].start()


register(store.UPLOAD, follow=_follow, changed=_changed)
register_area(names.PROJECTS, _arrived)
