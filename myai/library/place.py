"""Der Ort: where the person's files lie on this device – a folder on this PC or „Nur in MyAI“.

The place is kept in a small file beside the profile (``ablage.json`` in the data folder, no secrets), so that
it is known before the profile is unlocked. A folder carries the hidden mark ``.myai-ordner`` with the place's
identifier; MyAI uses the folder only while the mark is there and matches (``guard.library_folders``).
No place chosen yet is the same as „Nur in MyAI“, and MyAI asks once (``chosen``).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import threading
import uuid

from myai.app import brain_json, guard
from myai.library import folders, names
from myai.library.folders import FolderRefused

PLACE_FILE = 'ablage.json'
MARK = '.myai-ordner'
ABOUT = 'Über diesen Ordner.txt'
ABOUT_TEXT = (
    'Hier legt MyAI deine Dateien ab: Projektdateien und Anhänge aus Chats, unter ihren echten Namen.\n'
    'Du kannst sie hier öffnen und kopieren, auch ohne MyAI.\n'
    'Den Ort änderst du in MyAI unter Einstellungen → Daten → „Deine Dateien“.\n'
)
FOLDER, INTERNAL = 'ordner', 'intern'
SUBFOLDER = 'MyAI'
# Room kept free on the drive beyond what is written (a move checks its sum plus this).
RESERVE = 64 * 1024 * 1024
# Windows reads paths up to 260 characters; room for „Projekte\<150>\<name>“ below the folder is kept.
MAX_PATH_CHARS = 100
CLOUDS = (
    ('onedrive', 'OneDrive'),
    ('dropbox', 'Dropbox'),
    ('google drive', 'Google Drive'),
    ('googledrive', 'Google Drive'),
    ('nextcloud', 'Nextcloud'),
    ('iclouddrive', 'iCloud'),
    ('icloud drive', 'iCloud'),
)
CLOUD_SENTENCE = 'Dieser Ordner wird von {} ins Internet hochgeladen.'
DRIVE_SENTENCE = 'Ist das Laufwerk nicht da, siehst du deine Dateien nicht.'
ADOPT_SENTENCE = 'Hier liegen schon Dateien von MyAI. MyAI erkennt sie am Inhalt und legt nichts doppelt ab.'
OPEN_SENTENCE = 'Du findest sie auch ohne MyAI. Wer an deinen PC kommt, kann sie lesen.'
# The states of the place as a whole (``status``); a missing folder never makes a file „fehlt“.
REACHABLE, AWAY, NO_RIGHTS = 'da', 'nicht-erreichbar', 'keine-rechte'

_lock = threading.RLock()
_cache = {}


@dataclass(frozen=True)
class Place:
    kind: str = ''  # FOLDER, INTERNAL, or '' while the person has not chosen yet
    path: Path | None = None
    mark: str = ''

    @property
    def folder(self):
        return self.path if self.kind == FOLDER else None


def data_dir():
    from myai.engine import constants

    return Path(constants.DATA_DIR)


def _file():
    return data_dir() / PLACE_FILE


def _read():
    try:
        raw = json.loads(_file().read_bytes())
    except FileNotFoundError:
        return Place()
    except (OSError, ValueError):
        return Place()
    if raw.get('kind') == FOLDER and isinstance(raw.get('path'), str) and isinstance(raw.get('mark'), str):
        return Place(FOLDER, Path(raw['path']), raw['mark'])
    if raw.get('kind') == INTERNAL:
        return Place(INTERNAL)
    return Place()


def current():
    """The place now in use (read once, then kept until it changes here)."""
    with _lock:
        key = str(_file())
        if key not in _cache:
            _cache.clear()
            _cache[key] = _read()
            _open(_cache[key])
        return _cache[key]


def forget_cached():
    """After the data folder changed under MyAI (tests, a profile replaced): read the place again."""
    with _lock:
        _cache.clear()


def save(place):
    """Switch to ``place`` in one step: the file is replaced whole (temporary file, then rename)."""
    from myai.base.atomic_io import atomic_write_json

    with _lock:
        if place.kind == FOLDER:
            data = {'kind': FOLDER, 'path': str(place.path), 'mark': place.mark}
        else:
            data = {'kind': INTERNAL}
        if place.kind:
            atomic_write_json(_file(), data)
        else:
            Path(_file()).unlink(missing_ok=True)  # back to „nothing chosen yet“ (a move that did not work)
        _cache.clear()
        _cache[str(_file())] = place
        _open(place)


def _open(place, *also):
    """Let MyAI use the folder of ``place`` (and ``also``, a move target) – only with a matching mark."""
    folder = place.folder
    if folder is not None and read_mark(folder) != place.mark:
        folder = None
    guard.library_folders(folder, *also)


def also_open(*targets):
    """While a move or a copy runs: its target may be written too."""
    _open(current(), *targets)


def read_mark(folder):
    try:
        with guard.folder_reads(folder):
            path = Path(folder) / MARK
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
                return None
            data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return data.get('kennung') if isinstance(data, dict) and isinstance(data.get('kennung'), str) else None


def write_mark(folder, mark):
    """The hidden mark and the short note for people who open the folder."""
    from myai.base.atomic_io import atomic_write_bytes

    folder = Path(folder)
    payload = json.dumps({'ordner': 'MyAI', 'kennung': mark}).encode('utf-8')
    atomic_write_bytes(folder / MARK, payload)
    _hide(folder / MARK)
    if not (folder / ABOUT).exists():
        atomic_write_bytes(folder / ABOUT, ABOUT_TEXT.replace('\n', os.linesep).encode('utf-8'))


def _hide(path):
    if os.name != 'nt':
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
    except (AttributeError, OSError):
        pass


def new_mark():
    return uuid.uuid4().hex


def chosen():
    return current().kind != ''


def status(place=None):
    """Whether the folder can be used now: (state, sentence). „Nur in MyAI“ is always there."""
    place = place or current()
    folder = place.folder
    if folder is None:
        return REACHABLE, ''
    where = display(folder)
    try:
        present = folder.is_dir()
    except OSError:
        present = False
    if not present or read_mark(folder) != place.mark:
        if place == current():
            guard.library_folders()  # closed while it is away; it opens again once its mark is back
        return AWAY, f'Dein MyAI-Ordner ({where}) ist gerade nicht erreichbar.'
    if not os.access(folder, os.W_OK | os.X_OK):
        return NO_RIGHTS, f'MyAI darf in deinem MyAI-Ordner ({where}) gerade nichts speichern.'
    if place == current() and guard_closed(folder):
        _open(place)
    return REACHABLE, ''


def guard_closed(folder):
    return Path(folder).resolve() not in guard._library['folders']


def display(path, sep=os.sep):
    """„Dokumente\\MyAI“ inside the person's folder, else the whole path; with ``\\`` on Windows as in Explorer."""
    path = Path(path)
    try:
        shown = path.relative_to(folders.home())
    except ValueError:
        shown = path
    if not shown.parts:
        shown = path
    anchor = shown.anchor
    rest = shown.parts[1:] if anchor else shown.parts
    return anchor.replace('/', sep) + sep.join(rest)


INTERNAL_PROTECTED = 'Verschlüsselt, nur mit deinem Passwort zu sehen.'
INTERNAL_OPEN = 'Im Datenordner von MyAI, ohne MyAI nicht zu finden.'


def internal_note():
    """What „Nur in MyAI“ means here: encrypted in a protected profile, else hidden in MyAI's data folder."""
    return INTERNAL_PROTECTED if brain_json.active() else INTERNAL_OPEN


# ---- suggestions and checks for a new place ----


def documents():
    """The person's „Dokumente“ folder, where Windows really keeps it (it may lie in OneDrive)."""
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ('Data1', wintypes.DWORD),
                    ('Data2', wintypes.WORD),
                    ('Data3', wintypes.WORD),
                    ('Data4', wintypes.BYTE * 8),
                ]

            documents_id = GUID(
                0xFDD39AD0, 0x238F, 0x46AF, (wintypes.BYTE * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7)
            )
            found = ctypes.c_wchar_p()
            if (
                ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(documents_id), 0, None, ctypes.byref(found))
                == 0
            ):
                path = Path(found.value)
                ctypes.windll.ole32.CoTaskMemFree(found)
                return path
        except (AttributeError, OSError, ValueError):
            pass
    for name in ('Dokumente', 'Documents'):
        candidate = folders.home() / name
        if candidate.is_dir() and not candidate.is_symlink():
            return candidate
    return None


def cloud(path):
    """The name of the cloud service that uploads this folder, or None."""
    path = Path(path)
    for part in path.parts:
        lowered = part.casefold()
        for marker, name in CLOUDS:
            if lowered == marker or lowered.startswith(marker + ' -') or lowered.startswith(marker + '-'):
                return name
    for variable in ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial'):
        root = os.environ.get(variable)
        if root and (path == Path(root) or Path(root) in path.parents):
            return 'OneDrive'
    return None


def notes(path):
    """The sentences shown with a place: a MyAI-Ordner to take over, open folder, cloud, other drive."""
    found = [ADOPT_SENTENCE] if adoptable(path) else []
    found.append(OPEN_SENTENCE)
    service = cloud(path)
    if service:
        found.append(CLOUD_SENTENCE.format(service))
    if os.name == 'nt':
        drive = PureWindowsPath(str(path)).drive.upper()
        if drive and drive != (os.environ.get('SystemDrive') or 'C:').upper():
            found.append(DRIVE_SENTENCE)
    elif any(Path(path).is_relative_to(Path(base)) for base in ('/media', '/mnt', '/run/media')):
        found.append(DRIVE_SENTENCE)
    return found


def _offer(path):
    return {'path': str(path), 'display': display(path), 'notes': notes(path), 'cloud': cloud(path)}


def suggestions():
    """Where MyAI proposes to keep the files: „Dokumente\\MyAI“, or the person's own folder if „Dokumente“
    is uploaded by a cloud service (then that one comes second, with its sentence)."""
    docs = documents()
    home_choice = folders.home() / SUBFOLDER
    if docs is not None and cloud(docs) is None:
        return [_offer(docs / SUBFOLDER)]
    found = [_offer(home_choice)]
    if docs is not None:
        found.append(_offer(docs / SUBFOLDER))
    return found


def _around_own(target):
    for own in folders.own_folders():
        if target == own or own in target.parents or target in own.parents:
            return True
    return False


def target_for(raw, *, elsewhere=False):
    """The folder MyAI would use for the choice ``raw``: the folder itself if it is empty or a MyAI-Ordner (this
    place's, or another one to take over, ``adoptable``), else a new „MyAI“ in it. A suggested „…\\MyAI“ that is not there yet counts as
    its parent with „MyAI“ in it. Network and device paths are refused before anything looks at them, and every
    rule applies to the cleaned-up target. FolderRefused with a German reason; nothing is created here."""
    folders._refuse_special(raw)
    path = Path(raw.strip())
    if path.is_absolute() and not path.is_symlink() and not path.exists():
        parent = folders.check(str(path.parent), elsewhere=elsewhere)
        name = names.folder(path.name)
        if folders.hidden(name):
            raise FolderRefused('Versteckte Ordner und Programmdaten kann MyAI nicht einbinden.')
        target = parent / name
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise FolderRefused('Bitte wähle einen Ordner, keine Datei.')
    else:
        chosen_folder = folders.check(raw, elsewhere=elsewhere)
        if read_mark(chosen_folder) is not None or _empty(chosen_folder):
            target = chosen_folder  # a MyAI-Ordner (this one, or one to take over: ``adoptable``), or empty
        else:
            target = chosen_folder / SUBFOLDER
            marked = not target.is_symlink() and target.is_dir() and read_mark(target) is not None
            if target.exists() and not marked and (target.is_symlink() or not target.is_dir() or not _empty(target)):
                raise FolderRefused(
                    'Hier gibt es schon einen Ordner „MyAI“ mit anderen Dateien. Wähle bitte einen anderen Ordner.'
                )
    if _around_own(target):
        raise FolderRefused('Das ist ein Ordner von MyAI selbst.')
    if os.name == 'nt' and len(str(target)) > MAX_PATH_CHARS:
        raise FolderRefused('Der Pfad zu diesem Ordner ist zu lang. Wähle bitte einen Ordner weiter oben.')
    return target


def adoptable(target):
    """Whether ``target`` is a MyAI-Ordner that is not the one in use (an old one after a restore, a copy put back):
    „Diesen Ordner übernehmen“ – MyAI recognises its files there by their bytes (``move``)."""
    mark = read_mark(target)
    return mark is not None and mark != current().mark


def _empty(folder):
    try:
        with guard.folder_reads(folder, listing_only=True), os.scandir(folder) as items:
            return not any(item.name not in (MARK, ABOUT) for item in items)
    except OSError:
        return False


def probe(target):
    """Write once next to where MyAI will write: the folder (or its parent while it is not there yet).
    FolderRefused if that does not work."""
    existing = target if target.is_dir() else target.parent
    trial = existing / f'.myai-probe-{uuid.uuid4().hex}'
    try:
        with guard.folder_writes(existing):
            trial.write_bytes(b'MyAI')
            trial.unlink()
    except OSError:
        raise FolderRefused('In diesem Ordner darf MyAI nichts speichern. Wähle bitte einen anderen Ordner.') from None


def free_bytes(target):
    existing = target if target.is_dir() else target.parent
    try:
        return shutil.disk_usage(existing).free
    except OSError:
        return 0


def make(target):
    """Create the chosen folder (and its mark) for a move or a copy that starts now."""
    existing = target.parent
    with guard.folder_writes(existing):
        target.mkdir(exist_ok=True)
    if target.is_symlink() or not target.is_dir():
        raise FolderRefused('Diesen Ordner kann MyAI nicht anlegen.')
