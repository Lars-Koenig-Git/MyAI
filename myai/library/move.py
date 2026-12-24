"""„Ort ändern …“ and „Alle Dateien als Ordner speichern …“: one way for every move between places, per person.

A move checks the room (sum of the files plus ``place.RESERVE``), copies every file of this person (from MyAI's
own place decrypted, into it protected), compares size and SHA-256, and only then switches in one step: the
journal first names the new rows and what to empty, then the place file is replaced whole, then the rows are
written (a crash in between: ``recover`` writes them). After that the old place is emptied – only files that
are still exactly what was copied. Until the switch the old place counts; „Abbrechen“, an error or a crash
removes what was copied (a crash: at the next start, ``recover``). Files already in MyAI's own place stay where
they are on the way back to „Nur in MyAI“.

A file the person changed in the folder moves as it is and stays „geändert“; one missing there stays „fehlt“
in the new folder. A file whose path would be too long for the system waits in MyAI and is named. The way back
to „Nur in MyAI“ takes no changed file: MyAI's own place holds only MyAI's version (other devices know that one),
so the move stops with a sentence naming the file.

While a move runs, MyAI can be used: files are read from the old place, new files wait in the Eingang
(``store._lock`` is held, so the Ablage worker waits) and go to the new place right after the switch.
A copy („Alle Dateien als Ordner speichern …“) is the same without switching and without emptying.

„Diesen Ordner übernehmen“: the chosen folder is another MyAI-Ordner (``place.adoptable``: the old one after a
restore, a copy put back). A move there first looks for each file's bytes in its own folder there
(``store.Contents``) and takes the file where it lies (its wished name first); a copy in another folder is the
person's and is never taken. Only what is not there is written – also a file MyAI itself does not have (left out
of a backup) is taken where it lies. What else lies there stays as it is and is not taken into a project
(``scan.leave_all``, named in the journal before the switch). Files only in the cloud (placeholders, never read)
stop it before anything is written. The folder gets this place's new mark; taken back, it gets its old one again.
Only the files of the account that manages this device (``uploads.keeper``) move.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import threading

from myai.library import place, store
from myai.library.folders import FolderRefused

JOURNAL = 'ablage-umzug.json'
MOVE, COPY = 'umzug', 'kopie'
RUNNING, DONE, CANCELLED, FAILED = 'läuft', 'fertig', 'abgebrochen', 'fehler'

log = logging.getLogger(__name__)
_lock = threading.Lock()
_jobs = {'current': None}


@dataclass
class Item:
    kind: str
    ident: str
    owner: str
    source: Path | None  # in the MyAI-Ordner; None: MyAI's own place (``internal``)
    sha256: str  # MyAI's version of the file
    wish: tuple
    internal: store.Internal  # the file's copy in MyAI's own place
    in_folder: bool  # the source lies in the person's MyAI-Ordner
    gone: bool = False  # „fehlt“ in the folder and not in MyAI either

    @property
    def name(self):
        return self.wish[-1]


@dataclass
class Job:
    what: str
    target: place.Place
    items: list
    total: int = 0
    done: int = 0
    state: str = RUNNING
    message: str = ''
    changed: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    too_long: list = field(default_factory=list)
    left: list = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    adopted: str | None = None  # the mark of a MyAI-Ordner taken over („Diesen Ordner übernehmen“)
    contents: store.Contents | None = None
    claimed: set = field(default_factory=set)  # paths taken there as they are (casefolded)

    def view(self):
        return {
            'what': self.what,
            'state': self.state,
            'done': self.done,
            'total': self.total,
            'skipped': len(self.too_long) + len(self.missing),
            'message': self.message,
            'target': place.display(self.target.path) if self.target.folder else 'Nur in MyAI',
        }


def _journal():
    return place.data_dir() / JOURNAL


def _write_journal(data):
    from myai.base.atomic_io import atomic_write_json

    atomic_write_json(_journal(), data)


def current():
    return _jobs['current']


def running():
    job = _jobs['current']
    return job is not None and job.state == RUNNING


# ---- what moves ----


def plan(handler=None):
    """Every file of every store that belongs in the MyAI-Ordner, read from where it lies now."""
    from myai.base.database import LibraryFile, SessionLocal

    folder = place.current().folder
    items = {}
    with SessionLocal() as db:
        for kind, owner, ident, wish in store.planned(db):
            found = store.internal(kind, ident)
            if found is not None:
                items[kind, ident] = Item(kind, ident, owner, None, found.sha256, wish, found, False)
        for row in db.query(LibraryFile):
            found = store.internal(row.kind, row.ident)
            if found is None:
                continue
            wish = tuple(row.path.split('/'))
            if row.state == store.WARTET or folder is None:
                item = Item(row.kind, row.ident, row.owner, None, found.sha256, wish, found, False)
            elif row.state == store.FEHLT:
                # Its path may be another file's now: never read there. MyAI's own copy moves, if there is one.
                there = found.there()
                item = Item(row.kind, row.ident, row.owner, None, found.sha256, wish, found, not there, not there)
            else:
                source = store.at(folder, row.path)
                item = Item(row.kind, row.ident, row.owner, source, found.sha256, wish, found, True)
            items[row.kind, row.ident] = item
    return sorted(items.values(), key=lambda item: item.wish)


def _size(item):
    if item.source is None:
        return (item.internal.size or 0) if item.internal.there() else 0  # without its own copy nothing is written
    try:
        return Path(item.source).stat().st_size
    except OSError:
        return 0


# ---- starting ----


def start(handler, *, folder=None, elsewhere=False, copy=False):
    """Move to ``folder`` (None: „Nur in MyAI“), or copy there. Returns the job; FolderRefused with a reason."""
    with _lock:
        if running():
            raise FolderRefused('MyAI zieht gerade um. Warte bitte, bis das fertig ist.')
        now = place.current()
        adopted = contents = None
        if folder is None:
            if copy:
                raise FolderRefused('Bitte wähle einen Ordner.')
            if now.folder is None:
                place.save(place.Place(place.INTERNAL))
                job = Job(MOVE, place.Place(place.INTERNAL), [], state=DONE)
                _jobs['current'] = job
                return job
            target = place.Place(place.INTERNAL)
        else:
            path = place.target_for(folder, elsewhere=elsewhere)
            if now.folder is not None and path == Path(now.folder).resolve():
                if copy:
                    raise FolderRefused('Das ist schon dein MyAI-Ordner. Wähle für die Kopie einen anderen Ordner.')
                if place.read_mark(path) == now.mark:
                    return _repoint(now, path)
            if not copy and now.folder is not None and now.mark and place.read_mark(path) == now.mark:
                return _repoint(now, path)  # „Diesen Ordner übernehmen“: moved, or the drive renamed
            adopted = place.read_mark(path) if place.adoptable(path) else None
            if adopted is not None and copy:
                raise FolderRefused('Hier liegt schon ein MyAI-Ordner. Wähle für die Kopie einen anderen Ordner.')
            contents = _contents(path) if adopted is not None else None
            place.probe(path)
            target = place.Place(place.FOLDER, path, now.mark if copy else place.new_mark())
        if now.folder is not None and not copy and place.status(now)[0] != place.REACHABLE:
            raise FolderRefused(
                'Dein MyAI-Ordner ist gerade nicht erreichbar, so kann MyAI die Dateien nicht umziehen. '
                'Wähle den Ordner, in dem sie jetzt liegen, oder schließe das Laufwerk wieder an.'
            )
        items = plan(handler)
        moving = [item for item in items if target.folder or item.in_folder]
        need = sum(_size(item) for item in moving) + place.RESERVE
        room = place.free_bytes(target.path) if target.folder else place.free_bytes(place.data_dir())
        if room < need:
            raise FolderRefused(
                f'Auf dem Laufwerk ist zu wenig Platz: MyAI braucht {need // (1024 * 1024) + 1} MB, '
                f'frei sind {room // (1024 * 1024)} MB.'
            )
        job = Job(COPY if copy else MOVE, target, items, total=len(items), adopted=adopted)
        job.contents = contents
        _jobs['current'] = job
        job.thread = threading.Thread(target=_run, args=(job, now), name='myai-ablage-umzug', daemon=True)
        job.thread.start()
        return job


def _contents(path):
    """What lies in a MyAI-Ordner to take over; FolderRefused while files there lie only in the cloud (MyAI cannot
    read them, so it cannot know whose they are, and would write its own beside them)."""
    place.also_open(path)
    try:
        contents = store.Contents(path)
    finally:
        place._open(place.current())
    online = len(contents.online)
    if online:
        lying = '1 Datei liegt' if online == 1 else f'{online} Dateien liegen'
        raise FolderRefused(
            f'In diesem Ordner {lying} nur in der Cloud. Lade sie zuerst auf diesen PC herunter '
            '(im Explorer: „Immer auf diesem Gerät behalten“), dann übernimmt MyAI den Ordner.'
        )
    return contents


def _repoint(now, path):
    """The same MyAI-Ordner at another path (its mark matches): no copy, MyAI uses it from now on."""
    target = place.Place(place.FOLDER, path, now.mark)
    place.save(target)
    job = Job(MOVE, target, [], state=DONE, message='MyAI nutzt deinen MyAI-Ordner an seinem neuen Platz.')
    _jobs['current'] = job
    store.later(store.settle)
    return job


def cancel():
    job = current()
    if job is None or job.state != RUNNING:
        return False
    job.cancel.set()
    return True


# ---- running ----


def _read(path):
    """The bytes at ``path``, or None if the file is not there."""
    from myai.base.atomic_io import read_file_bytes

    try:
        return read_file_bytes(path, limit=store.MAX_FILE_BYTES)
    except FileNotFoundError:
        return None


def _read_internal(found):
    """The bytes of a copy in MyAI's own place (decrypted), or None if there is none."""
    try:
        return found.read()
    except FileNotFoundError:
        return None


def _source(item):
    if item.gone:
        return None
    return _read_internal(item.internal) if item.source is None else _read(item.source)


def _internal_entry(item):
    return {'kind': item.kind, 'ident': item.ident}


def _write_internal(item, data):
    """Into MyAI's own place (protected there). Returns whether a copy was created (only that one is undone)."""
    existed = item.internal.there()
    item.internal.put(data)
    if _read_internal(item.internal) != data:
        raise OSError('Eine Datei kam in MyAI nicht vollständig an.')
    return not existed


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _names(found):
    shown = ', '.join(f'„{name}“' for name in found[:3])
    return shown + (f' und {len(found) - 3} weitere' if len(found) > 3 else '')


def _run(job, before):
    journal = {
        'what': job.what,
        'phase': 'kopieren',
        'target': _place_data(job.target),
        'before': _place_data(before),
        'made': False,
        'created': [],
        'adopted': job.adopted,
    }
    with store._lock:
        try:
            _write_journal(journal)
            if job.target.folder:
                existed = Path(job.target.path).exists()
                place.also_open(job.target.path)
                place.make(job.target.path)
                journal['made'] = not existed
                if job.what == MOVE:
                    place.write_mark(job.target.path, job.target.mark)
                _write_journal(journal)
            rows, empty = [], []
            for item in job.items:
                if job.cancel.is_set():
                    raise _Cancelled
                _take(job, item, journal, rows, empty)
                job.done += 1
            if job.cancel.is_set():
                raise _Cancelled
            if job.what == COPY:
                place._open(place.current())
                _drop_journal()
                job.state = DONE
                job.message = f'{job.done - len(job.missing) - len(job.too_long)} Dateien liegen jetzt auch in ' + (
                    f'{place.display(job.target.path)}.'
                )
                job.message += _notes(job)
                return
            journal['leave'] = _the_rest(job)
            _switch(job, before, rows, empty, journal)
            job.state = DONE
            job.message = (
                f'Deine Dateien liegen jetzt in {place.display(job.target.path)}.'
                + (f' {len(job.claimed)} davon waren schon dort.' if job.adopted is not None else '')
                if job.target.folder
                else 'Deine Dateien liegen jetzt nur in MyAI. Im Papierkorb von Windows oder in der Cloud '
                'können noch Kopien liegen.'
            ) + _notes(job)
        except _Cancelled:
            _undo(journal)
            job.state = CANCELLED
            job.message = 'Umzug abgebrochen. Deine Dateien liegen weiter am alten Ort.'
        except Exception as error:
            log.warning('Ablage: Umzug fehlgeschlagen', exc_info=True)
            _undo(journal)
            job.state = FAILED
            job.message = (str(error) if isinstance(error, (FolderRefused, store.Full)) else '') or (
                'Der Umzug hat nicht geklappt. Deine Dateien liegen weiter am alten Ort.'
            )
    store.later(store.settle)


def _take(job, item, journal, rows, empty):
    """One file: copy it, and note its row in the new place and what to empty after the switch."""
    to_folder = job.target.folder is not None
    if not to_folder and not item.in_folder:
        return  # already in MyAI's own place: it stays as it is
    try:
        data = _source(item)
    except OSError:
        raise FolderRefused(f'„{item.name}“ ließ sich nicht lesen. Deine Dateien liegen weiter am alten Ort.') from None
    wished = '/'.join(item.wish)
    if data is None and job.contents is not None and job.what == MOVE and item.internal.size:
        # Not in MyAI (left out of a backup, say), but in the MyAI-Ordner taken over: taken where it lies.
        relative = _already_there(job, item, item.internal.size, item.sha256)
        if relative is not None:
            rows.append(_row(item, relative, store.at(job.target.path, relative), store.DA))
            return
    if data is None:
        job.missing.append(item.name)
        if to_folder and job.what == MOVE:
            rows.append(_row(item, wished, None, store.FEHLT))
        return
    digest = _digest(data)
    changed = digest != item.sha256
    if changed:
        job.changed.append(item.name)
    if not to_folder:
        if changed:
            raise FolderRefused(
                f'„{item.name}“ hast du außerhalb von MyAI geändert. Solange sie im Ordner anders ist als in MyAI, '
                'kann MyAI nicht nach „Nur in MyAI“ umziehen. Deine Dateien liegen weiter am alten Ort.'
            )
        if _write_internal(item, data):
            journal['created'].append(_internal_entry(item))
            _write_journal(journal)
        empty.append([str(item.source), len(data), digest])
        return
    if job.contents is not None:
        relative = _already_there(job, item, len(data), digest)
        if relative is not None:
            state = store.GEAENDERT if changed else store.DA
            rows.append(_row(item, relative, store.at(job.target.path, relative), state))
            old = str(item.source) if item.source is not None else _internal_entry(item)
            empty.append([old, len(data), digest])
            return
    try:
        relative = store.write_into(job.target.path, item.wish, data, digest, reuse=False)
    except store.TooLong:
        job.too_long.append(item.name)
        if job.what == COPY:
            return
        if changed:
            job.left.append(item.name)  # the person's own version stays where it is
            return
        if item.in_folder:
            if _write_internal(item, data):
                journal['created'].append(_internal_entry(item))
                _write_journal(journal)
            empty.append([str(item.source), len(data), digest])
        rows.append(_row(item, wished, None, store.WARTET))
        return
    written = store.at(job.target.path, relative)
    journal['created'].append(str(written))
    _write_journal(journal)
    if job.what == MOVE:
        rows.append(_row(item, relative, written, store.GEAENDERT if changed else store.DA))
        old = str(item.source) if item.source is not None else _internal_entry(item)
        empty.append([old, len(data), digest])


def _already_there(job, item, size, digest):
    """In a MyAI-Ordner taken over: where this file's bytes lie already in its own folder (its wished name first),
    not taken by another file of this move; None if they are not there. A copy elsewhere is the person's."""
    wished = '/'.join(item.wish).casefold()
    home = '/'.join(item.wish[:-1]).casefold()
    found = [
        path
        for path in job.contents.find(size, digest)
        if path.casefold() not in job.claimed and path.rpartition('/')[0].casefold() == home
    ]
    if not found:
        return None
    relative = next((path for path in found if path.casefold() == wished), found[0])
    job.claimed.add(relative.casefold())
    return relative


def _the_rest(job):
    """In a MyAI-Ordner taken over, what MyAI did not recognise: it stays as it is (never a new project file)."""
    if job.contents is None:
        return []
    return [list(item) for item in job.contents.files if item[0].casefold() not in job.claimed]


def _leave(journal):
    from myai.library import scan

    try:
        if journal.get('leave'):
            scan.leave_all([tuple(item) for item in journal['leave']])
    except (OSError, TypeError, ValueError):
        log.warning('Ablage: was im übernommenen Ordner liegt, sieht MyAI beim nächsten Durchsehen.', exc_info=True)


def _row(item, relative, written, state):
    info = written.stat() if written is not None else None
    return {
        'kind': item.kind,
        'ident': item.ident,
        'owner': item.owner,
        'path': relative,
        'sha256': item.sha256,
        'size': info.st_size if info else item.internal.size or 0,  # known: the look at the folder finds it again
        'mtime_ns': info.st_mtime_ns if info else 0,
        'state': state,
    }


def _notes(job):
    found = []
    if job.changed and job.target.folder:
        found.append(f'{_names(job.changed)} hattest du außerhalb von MyAI geändert; so liegen sie jetzt auch dort.')
    if job.missing:
        found.append(f'{_names(job.missing)} fehlten am alten Ort.')
    waiting = [name for name in job.too_long if name not in job.left]
    if waiting:
        found.append(f'{_names(waiting)}: der Pfad wäre zu lang, sie bleiben in MyAI.')
    if job.left:
        found.append(f'{_names(job.left)}: der Pfad wäre zu lang, sie bleiben am alten Ort.')
    return ''.join(' ' + sentence for sentence in found)


class _Cancelled(Exception):
    pass


def _place_data(value):
    if value.folder is not None:
        return {'kind': place.FOLDER, 'path': str(value.path), 'mark': value.mark}
    return {'kind': value.kind or place.INTERNAL}


def _place_from(data):
    if data.get('kind') == place.FOLDER:
        return place.Place(place.FOLDER, Path(data['path']), data['mark'])
    return place.Place(place.INTERNAL)


def _switch(job, before, rows, empty, journal):
    """The journal names the new rows and what to empty; then the place file in one step; then the rows (a crash
    in between: ``recover`` writes them); then the old place is emptied. If the rows cannot be written, the old
    place counts again and the error goes on (``_run`` takes the copies out). Once they are written the new place
    counts for good: an error after that takes nothing back, the journal stays and the next start finishes it."""
    journal.update(phase='leeren', rows=rows, empty=empty)
    _write_journal(journal)
    place.save(job.target)
    try:
        _rows(journal)
    except BaseException:
        place.save(before)
        raise
    try:
        _leave(journal)
        _empty(before, empty)
        _drop_journal()
    except Exception:
        log.warning('Ablage: der alte Ort wird beim nächsten Start fertig geleert.', exc_info=True)


def _rows(journal):
    """The rows become exactly the journal's (none for „Nur in MyAI“)."""
    from myai.base.database import LibraryFile, SessionLocal

    with SessionLocal() as db:
        db.query(LibraryFile).delete()
        for row in journal.get('rows') or ():
            db.add(LibraryFile(**row))
        db.commit()


def _empty(before, entries):
    """Take MyAI's copies out of the old place – only a file that is still exactly what was copied (size and
    SHA-256); in an old folder then its mark."""
    old = before.folder
    if old is not None:
        place.also_open(old)
    try:
        for raw, size, digest in entries:
            found = store.internal(raw['kind'], raw['ident']) if isinstance(raw, dict) else None
            if isinstance(raw, dict) and found is None:
                continue
            try:
                data = _read_internal(found) if found is not None else _read(raw)
                if data is None:
                    continue
                if len(data) != size or _digest(data) != digest:
                    log.warning('Ablage: eine Datei am alten Ort hat sich seit dem Kopieren geändert und bleibt.')
                    continue
                if found is not None:
                    found.drop()
                    continue
                Path(raw).unlink()
            except OSError:
                log.warning('Ablage: eine alte Kopie bleibt liegen.', exc_info=True)
                continue
            if old is not None:
                store._tidy(old, Path(raw).parent)
        if old is not None:
            for name in (place.MARK, place.ABOUT):
                (Path(old) / name).unlink(missing_ok=True)
            try:
                Path(old).rmdir()
            except OSError:
                pass
    finally:
        place._open(place.current())


def _undo(journal):
    """Before the switch: take out what was copied; the old place stays as it was."""
    target = _place_from(journal.get('target') or {})
    if target.folder:
        place.also_open(target.path)
    try:
        for raw in journal.get('created', ()):
            if isinstance(raw, dict):
                found = store.internal(raw.get('kind'), raw.get('ident'))
                if found is not None:
                    found.drop()  # created by this move: the file's other copy is still at the old place
                continue
            path = Path(raw)
            path.unlink(missing_ok=True)
            if target.folder:
                store._tidy(target.path, path.parent)
        if target.folder and journal.get('what') == MOVE and journal.get('adopted'):
            place.write_mark(target.path, journal['adopted'])  # a MyAI-Ordner taken over keeps its own mark
        elif target.folder and journal.get('what') == MOVE:
            for name in (place.MARK, place.ABOUT):
                (Path(target.path) / name).unlink(missing_ok=True)
        if target.folder and journal.get('made'):
            try:
                Path(target.path).rmdir()
            except OSError:
                pass
    except OSError:
        log.warning('Ablage: Reste eines abgebrochenen Umzugs bleiben liegen.', exc_info=True)
    finally:
        place._open(place.current())
        _drop_journal()


def _drop_journal():
    _journal().unlink(missing_ok=True)


def recover():
    """At start: finish a move that switched (its rows, then emptying), take back one that did not."""
    try:
        journal = json.loads(_journal().read_bytes())
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        log.warning('Ablage: das Umzugsprotokoll ist unlesbar und bleibt liegen.')
        return
    target = _place_from(journal.get('target') or {})
    now = place.current()
    switched = journal.get('phase') == 'leeren' and (
        (now.folder is None and target.folder is None)
        or (
            now.folder is not None
            and target.folder is not None
            and Path(now.folder) == Path(target.path)
            and now.mark == target.mark
        )
    )
    if journal.get('what') == MOVE and switched:
        _rows(journal)
        _leave(journal)
        _empty(_place_from(journal.get('before') or {}), journal.get('empty') or ())
        _drop_journal()
    else:
        _undo(journal)


def start_up(handler):
    """Once at start: recover an interrupted move, then file what waits."""
    with store._lock:
        try:
            recover()
        except Exception:
            log.warning('Ablage: ein unterbrochener Umzug ließ sich nicht aufräumen.', exc_info=True)
    if place.current().folder is not None:
        store.later(store.file_all)


def summary():
    """For „Deine Dateien“: how many files lie in the folder, how many wait."""
    counts = store.counts()
    return {'in_folder': counts.get(store.DA, 0), 'waiting': counts.get(store.WARTET, 0)}
