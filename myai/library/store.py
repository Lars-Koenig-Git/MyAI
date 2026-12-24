"""Where the bytes of a file lie: in the MyAI-Ordner under its real name, or in MyAI's own place.

Every file store of MyAI hangs in here (the interface of ``myai.library``):

- ``register_kind(kind, internal, plan=None)`` once per store: ``internal(ident)`` gives the file's copy in MyAI's
  own place as ``Internal(sha256, read, put, drop)`` (or None): ``read()`` its bytes, ``put(data)`` them back
  (protected in a protected profile), ``drop()`` the copy. ``Internal.file(path, sha256)`` is one file at ``path``
  (uploads); a store may keep its copy in parts (large tables). ``plan(db)`` names every file of the store that
  belongs in the folder as ``(owner, ident, wish)`` (moves, filing at start).
- ``file(kind, ident, owner, wish)``: „Datei mit Wunschpfad anmelden“. ``wish`` are the parts of the path in the
  folder (``names.in_project``, ``names.from_chat`` …). With a folder chosen and reachable the bytes are written
  there under a free name near the wish (``kasse (2).csv``), checked (size, SHA-256), and only then taken out of
  MyAI's own place. Otherwise the file waits (``WARTET``) in MyAI's own place, the Eingang, and ``settle`` files it
  once the folder is back. The same bytes already at the wished place are taken as they are.
- ``locate(kind, ident)``: the path in the folder, or None while the bytes lie in MyAI's own place. Readers ask
  this before they read; ``holds(path)`` says whether a path is a file MyAI may read in the folder.
- ``withdraw(kind, ident)``: the file leaves the visible folder and goes back to MyAI's own place (deleted in MyAI,
  removed from a project: the Papierkorb is MyAI's own place, protected in a protected profile).
- ``forget(kind, ident)``: gone for good.
- ``entry(kind, ident)``: what the Ablage knows about one file (path, state, size, mtime_ns, sha256), read only.
- ``claim(kind, ident, owner, relative, sha256)``: a file that already lies in the folder with exactly these bytes
  is taken as this file, nothing is written; another file whose row named the same path counts as „fehlt“ from
  then on and is never deleted by the Ablage.
- ``release(kind, ident)``: the row goes, the file stays in the folder as it is (never deleted).
- ``find(size, sha256)``: where files with exactly these bytes lie in the folder now (relative paths), e.g. after
  the person renamed or moved one outside MyAI („Datei zuordnen“). Sizes first, SHA-256 only where they match.
  ``Contents(folder)`` does the same for many files at once, in any folder.

States of a file: ``DA`` (lies in the folder as written), ``FEHLT`` and ``GEAENDERT`` (set by the scan of changes
made outside MyAI, part B), ``WARTET`` (to be filed). A folder that is away as a whole never makes a file „fehlt“.
All writes in the folder go one at a time (``_lock``); new files are written to a temporary file in the same folder
and renamed, so no half file is ever seen under a real name.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import hashlib
import logging
import os
from pathlib import Path
import queue
import shutil
import threading
import uuid

from myai.library import cloud, names, place

DA, FEHLT, GEAENDERT, WARTET = 'da', 'fehlt', 'geändert', 'wartet'
STATES = (DA, FEHLT, GEAENDERT, WARTET)
UPLOAD = 'upload'
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
TEMPORARY = '.myai-neu-'
# The longest path the system opens: Windows (without long paths) 259 characters; elsewhere the system says it.
LONGEST_PATH = 259 if os.name == 'nt' else 4095

log = logging.getLogger(__name__)
_lock = threading.RLock()
_kinds = {}
_problem = {'text': ''}


class Full(OSError):
    """Not written: the drive has no room. The message is shown to the person."""


class TooLong(OSError):
    """Not written: the path in the folder would be longer than the system opens."""


@dataclass(frozen=True)
class Internal:
    """A file's copy in MyAI's own place, however the store keeps it."""

    sha256: str
    read: object  # () -> bytes; FileNotFoundError while there is no copy
    put: object  # (data) -> None: the copy, protected in a protected profile
    drop: object  # () -> None: the copy goes (missing is fine)
    present: object = None  # () -> bool; without it ``read`` tells
    size: int = 0  # about how many bytes it holds (the room a move needs)

    def there(self):
        if self.present is not None:
            return bool(self.present())
        try:
            self.read()
        except FileNotFoundError:
            return False
        return True

    @classmethod
    def file(cls, path, sha256, size=None):
        """One file at ``path`` (an upload): read decrypted, written protected by ``atomic_io``. ``size``: how
        large it is while the file is not there (left out of a backup: a MyAI-Ordner taken over finds it)."""
        from myai.base.atomic_io import atomic_write_bytes, read_file_bytes

        path = Path(path)
        try:
            size = path.stat().st_size
        except OSError:
            size = min(size, MAX_FILE_BYTES) if type(size) is int and size > 0 else 0
        return cls(
            sha256,
            read=lambda: read_file_bytes(path, limit=MAX_FILE_BYTES),
            put=lambda data: atomic_write_bytes(path, data),
            drop=lambda: path.unlink(missing_ok=True),
            present=path.exists,
            size=size,
        )


@dataclass(frozen=True)
class Kind:
    internal: object  # ident -> Internal or None
    plan: object = None  # db -> [(owner, ident, wish)]
    superseded: object = None  # (old, new) -> a project id when ``new`` is the newer version of ``old``, else None


def register_kind(kind, internal, plan=None, superseded=None):
    """A store of files for the MyAI-Ordner. ``superseded(old, new)``: whether the file ``new`` is the newer version
    of the file ``old`` and nothing else needs ``old`` where it lies – then ``new`` takes its place in the folder
    and ``old`` goes back into MyAI's own place (``file``); returns the project to tell, or None."""
    _kinds[kind] = Kind(internal, plan, superseded)


def known(kind):
    """Whether a store of this kind is registered (``register_kind``)."""
    return kind in _kinds


def internal(kind, ident):
    """The file's copy in MyAI's own place (``Internal``), or None for an unknown store or file."""
    found = _kinds.get(kind)
    return found.internal(ident) if found is not None else None


def planned(db):
    """Every file of every store that belongs in the folder: [(kind, owner, ident, wish)]."""
    found = []
    for kind, item in sorted(_kinds.items()):
        if item.plan is not None:
            found.extend((kind, owner, ident, tuple(wish)) for owner, ident, wish in item.plan(db))
    return found


def _sessions():
    from myai.base import database

    return database.SessionLocal


def _row(db, kind, ident):
    from myai.base.database import LibraryFile

    return db.get(LibraryFile, (kind, ident))


def problem():
    """The last sentence about a file that could not be written („kein Platz“), shown once."""
    text, _problem['text'] = _problem['text'], ''
    return text


def at(folder, relative):
    return Path(folder).joinpath(*relative.split('/'))


def locate(kind, ident):
    folder = place.current().folder
    if folder is None:
        return None
    with _sessions()() as db:
        row = _row(db, kind, ident)
        if row is None or row.state in (WARTET, FEHLT):
            return None  # MyAI reads its own place
        return at(folder, row.path)


def holds(path, folder=None):
    """Whether ``path`` is a file inside the MyAI-Ordner in use (or ``folder``), reached without links."""
    folder = folder or place.current().folder
    if folder is None or not isinstance(path, (str, os.PathLike)):
        return False
    try:
        path = Path(os.path.abspath(path))
        relative = path.relative_to(folder)
    except ValueError:
        return False
    current = Path(folder)
    if current.is_symlink():
        return False
    for part in relative.parts:
        if part in ('', '.', '..'):
            return False
        current = current / part
        if current.is_symlink() or getattr(os.path, 'isjunction', lambda _p: False)(current):
            return False
    try:
        return Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(folder)))
    except OSError:
        return False


def _taken(directory):
    try:
        return [entry.name for entry in os.scandir(directory)]
    except FileNotFoundError:
        return []


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def write_into(folder, wish, data, sha256, *, reuse=True):
    """Write ``data`` below ``folder`` at the wished parts, under a free name; the relative path.

    A file with the same bytes at the wished name is taken as it is. Checks room first (Full) and the written
    bytes after (size, SHA-256); never leaves a half file under a real name."""
    folder = Path(folder)
    directory = folder.joinpath(*wish[:-1])
    wanted = wish[-1]
    for existing in _taken(directory):
        if reuse and names.same(existing, wanted) and (directory / existing).is_file():
            if (directory / existing).stat().st_size == len(data) and _sha(directory / existing) == sha256:
                return '/'.join((*wish[:-1], existing))
    if shutil.disk_usage(folder).free < len(data) + place.RESERVE:
        raise Full(f'Auf dem Laufwerk ist kein Platz mehr. „{wanted}“ wurde nicht gespeichert.')
    name = names.free(wanted, _taken(directory))
    if len(str(directory / name)) > LONGEST_PATH or len(str(directory / f'{TEMPORARY}{"0" * 32}')) > LONGEST_PATH:
        raise TooLong(f'Der Pfad zu „{wanted}“ wäre zu lang.')
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            raise TooLong(f'Der Pfad zu „{wanted}“ wäre zu lang.') from None
        raise
    temporary = directory / f'{TEMPORARY}{uuid.uuid4().hex}'
    try:
        with open(temporary, 'xb') as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        if temporary.stat().st_size != len(data) or _sha(temporary) != sha256:
            raise OSError('Die Datei kam nicht vollständig an.')
        final = directory / name
        if final.exists():
            raise OSError('Der Name ist inzwischen vergeben.')
        os.replace(temporary, final)
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            raise TooLong(f'Der Pfad zu „{wanted}“ wäre zu lang.') from None
        raise
    finally:
        temporary.unlink(missing_ok=True)
    return '/'.join((*wish[:-1], name))


def _read_internal(found):
    data = found.read()
    if hashlib.sha256(data).hexdigest() != found.sha256:
        raise OSError('Die Datei in MyAI ist beschädigt.')
    return data


def file(kind, ident, owner, wish):
    """Datei mit Wunschpfad anmelden (see the module). Returns the state, or None with „Nur in MyAI“."""

    folder = place.current().folder
    if folder is None:
        return None
    wish = tuple(wish)
    with _lock:
        known = entry(kind, ident)
        if known is not None and known['state'] != WARTET:
            return known['state']
        project, why = _make_room(kind, ident, wish, folder)
        state = _file(kind, ident, owner, wish, folder, hold=why == 'wait')
    if project is not None and state == DA:
        entry_now = entry(kind, ident)
        if entry_now is not None:
            from myai.library import scan

            text = _NEWER[why].format(wish=wish[-1], beside=entry_now['path'].rsplit('/', 1)[-1])
            scan._publish(
                [scan.notice(project, f'„{wish[-1]}“ kam in einer neueren Fassung von deinem anderen Gerät. {text}')]
            )
    return state


_NEWER = {
    'replaced': 'Die bisherige öffnest du über „⋯ → Frühere Fassung öffnen“.',
    'changed': (
        'Weil du die Datei hier geändert hast, liegt die neue daneben: „{beside}“. MyAI nutzt ab jetzt „{beside}“, '
        'deine Fassung bleibt im Ordner.'
    ),
    'cloud': 'Die Datei hier liegt gerade nur in der Cloud, darum liegt die neue daneben: „{beside}“.',
    'unread': 'Die Datei hier ließ sich gerade nicht lesen, darum liegt die neue daneben: „{beside}“.',
}


def _make_room(kind, ident, wish, folder):
    """``file``: the wished path holds an earlier version of this file that nothing else needs: unchanged, it goes
    back into MyAI's own place and the new version takes the name; changed by the person (or not to be read), it is
    never written over (the new version goes beside it). Returns (the project to tell, why) – why: ``replaced``,
    ``changed``, ``cloud``, ``unread``; ``wait`` (the earlier one could not leave the folder: the new version waits
    and comes with the next try, never beside it); (None, None) for nothing to do."""
    from myai.base.database import LibraryFile

    superseded = getattr(_kinds.get(kind), 'superseded', None)
    found = internal(kind, ident)
    if superseded is None or found is None or not found.there():
        return None, None  # the new version is not here yet: nothing moves before it is
    wanted = '/'.join(wish).casefold()
    with _sessions()() as db:
        rows = db.query(LibraryFile).filter(LibraryFile.kind == kind, LibraryFile.ident != ident)
        occupant = next((row for row in rows if row.path.casefold() == wanted and row.state != WARTET), None)
        if occupant is None:
            return None, None
        old, state, sha256, path = occupant.ident, occupant.state, occupant.sha256, occupant.path
    project = superseded(old, ident)
    if project is None or state == FEHLT:
        return None, None
    source = at(folder, path)
    if cloud.online_only(source):
        return project, 'cloud'
    try:
        unchanged = state == DA and _sha(source) == sha256
    except FileNotFoundError:
        unchanged = True  # nothing of the person's there to keep
    except OSError:
        return project, 'unread'
    if not unchanged:
        return project, 'changed'
    return (project, 'replaced') if withdraw(kind, old) else (None, 'wait')


def _file(kind, ident, owner, wish, folder, hold=False):
    from myai.base.database import LibraryFile

    with _sessions()() as db:
        row = _row(db, kind, ident)
        if row is not None and row.state != WARTET:
            return row.state
        if row is None:
            row = LibraryFile(kind=kind, ident=ident, owner=owner, path='/'.join(wish), sha256='', state=WARTET)
            db.add(row)
        else:
            row.path = '/'.join(wish)
        found = internal(kind, ident)
        state, _ = place.status()
        if found is None or not found.there():
            db.rollback()
            return None  # nothing to file (a file a backup left out: „Ordner übernehmen“ may find it)
        sha256 = found.sha256
        row.sha256 = sha256
        if hold or state != place.REACHABLE:
            db.commit()
            return WARTET
        try:
            data = _read_internal(found)
            relative = write_into(folder, wish, data, sha256)
        except Full as error:
            _problem['text'] = str(error)
            db.commit()
            return WARTET
        except OSError:
            log.warning('Eine Datei bleibt vorerst in MyAI.', exc_info=True)
            db.commit()
            return WARTET
        written = at(folder, relative).stat()
        row.path, row.size, row.mtime_ns, row.state = relative, written.st_size, written.st_mtime_ns, DA
        db.commit()
    try:
        found.drop()  # the folder's copy was checked (size, SHA-256) before
    except OSError:
        log.warning('Die alte Ablage einer Datei bleibt liegen.', exc_info=True)
    return DA


def relocate(kind, ident, wish, *, exact=False):
    """A file in the folder belongs elsewhere now (another project, a project folder): it moves there, under a
    free name. A file changed outside MyAI stays where it is. ``exact``: exactly there, under the wished name too
    (a renamed picture) and out of a deeper folder (where a store's subfolders mean something, as albums do), which
    otherwise keeps a file the person put there."""
    folder = place.current().folder
    wish = tuple(wish)
    with _lock, _sessions()() as db:
        row = _row(db, kind, ident)
        if folder is None or row is None or row.state != DA or place.status()[0] != place.REACHABLE:
            return False
        here = tuple(row.path.split('/')[:-1])
        if here == wish[:-1] and (not exact or row.path.rsplit('/', 1)[-1].casefold() == wish[-1].casefold()):
            return True
        folded = [part.casefold() for part in here]
        if (
            not exact
            and len(here) >= len(wish)
            and folded[: len(wish) - 1] == [part.casefold() for part in wish[:-1]]
            and row.path.rsplit('/', 1)[-1].casefold() == wish[-1].casefold()
        ):
            return True  # in a deeper folder of its place (the person put it there): it stays
        source = at(folder, row.path)
        if cloud.online_only(source):
            return False  # never read a placeholder of a cloud folder; it stays where it is
        try:
            if _sha(source) != row.sha256:
                return False
            directory = Path(folder).joinpath(*wish[:-1])
            directory.mkdir(parents=True, exist_ok=True)
            name = names.free(wish[-1], _taken(directory))
            os.rename(source, directory / name)
        except OSError:
            log.warning('Eine Datei im MyAI-Ordner bleibt an ihrem Platz.', exc_info=True)
            return False
        row.path = '/'.join((*wish[:-1], name))
        row.mtime_ns = (directory / name).stat().st_mtime_ns
        db.commit()
        _tidy(folder, source.parent)
    return True


def withdraw(kind, ident):
    """The file leaves the MyAI-Ordner: back to MyAI's own place (protected there), row gone. False keeps it.
    A file that „fehlt“ is not touched in the folder: its path may be another file's now."""
    folder = place.current().folder
    with _lock, _sessions()() as db:
        row = _row(db, kind, ident)
        if row is None:
            return True
        found = internal(kind, ident)
        if row.state in (WARTET, FEHLT) or folder is None:
            db.delete(row)
            db.commit()
            return True
        if found is None or place.status()[0] != place.REACHABLE:
            return False
        sha256 = found.sha256
        source = at(folder, row.path)
        try:
            with open(source, 'rb') as reader:
                data = reader.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            data = None
        except OSError:
            return False
        if data is not None:
            if hashlib.sha256(data).hexdigest() != sha256:
                # Changed outside MyAI: the person's version stays in the folder, MyAI keeps its own.
                db.delete(row)
                db.commit()
                return True
            found.put(data)
            if _read_internal(found) != data:
                return False
            try:
                source.unlink(missing_ok=True)  # first out of the folder: a file open in a program stays, row and all
            except OSError:
                return False
        db.delete(row)
        db.commit()
        if data is not None:
            _tidy(folder, source.parent)
    return True


def synced(kind, ident, data):
    """Another device sent this file (MyAI's version, ``data``) and its row says it lies in the MyAI-Ordner.
    Nothing in the folder is ever written over: while the folder is away nothing is touched; a version the
    person changed stays and the file counts as „geändert“, the other device's version lies beside it as
    „kasse (von anderem Gerät).csv“; a file gone from the folder is kept in MyAI's own place („fehlt“)."""
    folder = place.current().folder
    with _lock, _sessions()() as db:
        row = _row(db, kind, ident)
        if row is None or row.state == WARTET or folder is None or place.status()[0] != place.REACHABLE:
            return True
        if row.state == FEHLT:
            found = internal(kind, ident)
            if found is None:
                return False
            if not found.there():
                found.put(data)
            return True
        path = at(folder, row.path)
        if cloud.online_only(path):
            # Only in the cloud: never read (it would be downloaded); MyAI keeps the sent version itself.
            found = internal(kind, ident)
            if found is not None and not found.there():
                found.put(data)
            return True
        try:
            with open(path, 'rb') as reader:
                current = reader.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            current = None
        except OSError:
            return True
        if current == data:
            return True
        if current is None:
            found = internal(kind, ident)
            if found is None:
                return False
            found.put(data)
            row.state = FEHLT
            db.commit()
            return True
        parts = row.path.split('/')
        stem, dot, suffix = parts[-1].rpartition('.')
        beside = f'{stem} (von anderem Gerät).{suffix}' if dot and stem else f'{parts[-1]} (von anderem Gerät)'
        try:
            write_into(folder, (*parts[:-1], beside), data, hashlib.sha256(data).hexdigest())
        except OSError:
            log.warning('Die Fassung eines anderen Geräts blieb in MyAI.', exc_info=True)
        row.state = GEAENDERT
        db.commit()
    return True


def states(kind, idents):
    """{ident: state} of those of these files that are „fehlt“ or „geändert“ in the MyAI-Ordner (for a list)."""
    from myai.base.database import LibraryFile

    idents = list(dict.fromkeys(ident for ident in idents if isinstance(ident, str)))
    if not idents or place.current().folder is None:
        return {}
    found = {}
    with _sessions()() as db:
        for start in range(0, len(idents), 500):
            rows = db.query(LibraryFile.ident, LibraryFile.state).filter(
                LibraryFile.kind == kind,
                LibraryFile.ident.in_(idents[start : start + 500]),
                LibraryFile.state.in_((FEHLT, GEAENDERT)),
            )
            found.update(dict(rows.all()))
    return found


def entry(kind, ident):
    """What the Ablage knows about one file, read only: {path, state, size, mtime_ns, sha256}, or None."""
    with _sessions()() as db:
        row = _row(db, kind, ident)
        if row is None:
            return None
        return {
            'path': row.path,
            'state': row.state,
            'size': row.size,
            'mtime_ns': row.mtime_ns,
            'sha256': row.sha256,
        }


def claim(kind, ident, owner, relative, sha256):
    """Take the file that already lies at ``relative`` in the MyAI-Ordner as this file, without writing: only if
    its bytes are exactly ``sha256``. Another file whose row named the same path counts as „fehlt“ from then on
    (never deleted). False if the folder is not there or the bytes differ."""
    from myai.base.database import LibraryFile

    folder = place.current().folder
    parts = tuple(relative.split('/')) if isinstance(relative, str) else ()
    if folder is None or not parts or any(part in ('', '.', '..') for part in parts):
        return False
    with _lock, _sessions()() as db:
        if place.status()[0] != place.REACHABLE:
            return False
        path = at(folder, '/'.join(parts))
        if not holds(path):
            return False
        try:
            if not path.is_file() or _sha(path) != sha256:
                return False
            info = path.stat()
        except OSError:
            return False
        wanted = '/'.join(parts).casefold()
        for other in db.query(LibraryFile).filter(LibraryFile.state != FEHLT):
            if (other.kind, other.ident) != (kind, ident) and other.path.casefold() == wanted:
                other.state = FEHLT
        row = _row(db, kind, ident) or LibraryFile(kind=kind, ident=ident)
        row.owner, row.path, row.sha256 = owner, '/'.join(parts), sha256
        row.size, row.mtime_ns, row.state = info.st_size, info.st_mtime_ns, DA
        db.merge(row)
        db.commit()
    return True


# How many entries ``find`` looks at, at most (a folder far larger than MyAI's own is not searched to the end).
FIND_LIMIT = 200_000


def find(size, sha256):
    """Relative paths of the files in the MyAI-Ordner with exactly these bytes, sorted; [] while the folder is not
    there. Looks at names and sizes first and reads only files of the right size; skips links, MyAI's mark and
    note, half-written files and hidden folders. Whose file a path is says ``entry`` – nothing is changed."""
    folder = place.current().folder
    if folder is None or not isinstance(size, int) or size < 0 or not isinstance(sha256, str):
        return []
    if place.status()[0] != place.REACHABLE:
        return []
    return Contents(folder).find(size, sha256)


class Contents:
    """What lies in ``folder`` as ``find`` sees it, walked once: for many files at a time (taking over a MyAI-Ordner
    after a restore). ``files``: ``(relative, size, mtime_ns)`` of each; each file is read at most once."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.files, self.online, self._by_size, self._sums = [], [], {}, {}
        seen, pending = 0, [self.folder]
        while pending and seen < FIND_LIMIT:
            directory = pending.pop()
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            for item in entries:
                seen += 1
                name = item.name
                if name in (place.MARK, place.ABOUT) or name.startswith(TEMPORARY) or item.is_symlink():
                    continue
                try:
                    if item.is_dir(follow_symlinks=False):
                        if not name.startswith('.'):
                            pending.append(Path(item.path))
                        continue
                    if not item.is_file(follow_symlinks=False):
                        continue
                    info = item.stat(follow_symlinks=False)
                except OSError:
                    continue
                path = Path(item.path)
                relative = path.relative_to(self.folder).as_posix()
                if cloud.online_only(info):
                    self.online.append(relative)  # a placeholder of a cloud folder is never read (downloaded)
                    continue
                self.files.append((relative, info.st_size, info.st_mtime_ns))
                self._by_size.setdefault(info.st_size, []).append(path)

    def find(self, size, sha256):
        found = []
        for path in self._by_size.get(size, ()):
            if path not in self._sums:
                try:
                    self._sums[path] = _sha(path) if holds(path, self.folder) else None
                except OSError:
                    self._sums[path] = None
            if self._sums[path] == sha256:
                found.append(path.relative_to(self.folder).as_posix())
        return sorted(found)


def release(kind, ident):
    """MyAI no longer counts this file as its own; the file stays in the folder as it is (never deleted)."""
    with _lock, _sessions()() as db:
        row = _row(db, kind, ident)
        if row is not None:
            db.delete(row)
            db.commit()


def forget(kind, ident):
    """Gone for good: the file in the folder (if it is still MyAI's version) and its row."""
    folder = place.current().folder
    with _lock, _sessions()() as db:
        row = _row(db, kind, ident)
        if row is None:
            return
        if folder is not None and row.state == DA and place.status()[0] == place.REACHABLE:
            path = at(folder, row.path)
            try:
                if path.is_file() and _sha(path) == row.sha256:
                    path.unlink()
                    _tidy(folder, path.parent)
            except OSError:
                log.warning('Eine Datei im MyAI-Ordner bleibt liegen.', exc_info=True)
        db.delete(row)
        db.commit()


def _tidy(folder, directory):
    """Remove folders MyAI emptied, up to the MyAI-Ordner itself."""
    folder = Path(folder)
    directory = Path(directory)
    while directory != folder and folder in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def settle():
    """File what waits, once the folder is reachable (start, „Erneut versuchen“, after a move)."""
    from myai.base.database import LibraryFile

    if place.current().folder is None or place.status()[0] != place.REACHABLE:
        return 0
    with _sessions()() as db:
        waiting = [
            (row.kind, row.ident, row.owner, tuple(row.path.split('/')))
            for row in db.query(LibraryFile).filter_by(state=WARTET)
        ]
    done = 0
    for kind, ident, owner, wish in waiting:
        if kind in _kinds and file(kind, ident, owner, wish) == DA:
            done += 1
    return done


def file_all():
    """Every file any store names for the folder that is not there yet (at start, „Erneut versuchen“, after a
    restore or a device sync brought files that wait in MyAI)."""
    if place.current().folder is None:
        return 0
    with _sessions()() as db:
        wanted = planned(db)
    done = 0
    for kind, owner, ident, wish in wanted:
        if locate(kind, ident) is None and file(kind, ident, owner, wish) == DA:
            done += 1
    return done


def counts():
    from sqlalchemy import func

    from myai.base.database import LibraryFile

    with _sessions()() as db:
        return dict(db.query(LibraryFile.state, func.count()).group_by(LibraryFile.state))


# ---- one worker, so that filing never slows a chat down ----

_jobs = queue.Queue()
_worker = {'thread': None}


def later(function, *args):
    """Run ``function(*args)`` on the Ablage worker, one job after the other."""
    _jobs.put((function, args))
    with _lock:
        thread = _worker['thread']
        if thread is None or not thread.is_alive():
            thread = threading.Thread(target=_work, name='myai-ablage', daemon=True)
            _worker['thread'] = thread
            thread.start()


def _work():
    while True:
        function, args = _jobs.get()
        try:
            function(*args)
        except Exception:
            log.warning('Ablage: eine Aufgabe ist fehlgeschlagen.', exc_info=True)
        finally:
            _jobs.task_done()


def wait():
    """Until every job given so far is done (tests, a move that starts)."""
    _jobs.join()
