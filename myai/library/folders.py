"""Folders on this PC MyAI may use, and the folder chooser: for the photo search („Fotoordner hinzufügen“)
and for the MyAI-Ordner („Ort ändern …“, ``myai.library.place``).

Rules (checked on the server, whatever the browser sends):
- only an existing folder given as a full path, without links on the way;
- inside the person's home folder, unless they chose a folder elsewhere on purpose (``elsewhere``);
- never a system folder, a drive root of the system drive, MyAI's own program or data folder,
  hidden folders or application data (``AppData``);
- the photo search adds: not inside or around a folder that is already added (``myai.photos.index``).
"""

import os
from pathlib import Path, PureWindowsPath
import sys

from myai.app.configuration import ROOT, desktop_install_root
from myai.app.guard import folder_reads
from myai.engine.constants import DATA_DIR

# Never descended into while reading a chosen folder.
SKIPPED_NAMES = {'appdata', 'node_modules', '__pycache__', '$recycle.bin', 'system volume information'}
MAX_LISTED = 500
_POSIX_SYSTEM = (
    '/bin',
    '/boot',
    '/dev',
    '/etc',
    '/lib',
    '/lib32',
    '/lib64',
    '/libx32',
    '/proc',
    '/root',
    '/sbin',
    '/sys',
    '/usr',
    '/var',
    '/snap',
    '/opt',
    '/tmp',
    '/run',
    '/srv',
)
# Places outside the home folder that are offered for photos (memory cards, other drives).
_POSIX_ELSEWHERE = ('/media', '/mnt', '/run/media')
_POSIX_NAMES = {
    '/media': 'USB-Sticks und Speicherkarten',
    '/mnt': 'Weitere Laufwerke',
    '/run/media': 'USB-Sticks und Laufwerke',
}


class FolderRefused(ValueError):
    """The message is shown to the person."""


def home():
    return Path.home().resolve()


def _windows():
    return os.name == 'nt'


def _system_folders():
    if _windows():
        names = (
            'SystemRoot',
            'ProgramFiles',
            'ProgramFiles(x86)',
            'ProgramW6432',
            'ProgramData',
            'LOCALAPPDATA',
            'APPDATA',
        )
        return [Path(os.environ[name]).resolve() for name in names if os.environ.get(name)]
    return [Path(name) for name in _POSIX_SYSTEM]


def own_folders():
    own = [ROOT.resolve(), Path(DATA_DIR).resolve(), Path(sys.prefix).resolve()]
    install = desktop_install_root()
    if install is not None:
        own.append(Path(install).resolve())
    return own


def _refuse_special(raw):
    """Network shares (\\\\server\\share) and device paths (\\\\?\\, \\\\.\\) are refused before anything
    touches them: looking at one could already reach out over the network."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096 or '\0' in raw:
        raise FolderRefused('Bitte wähle einen Ordner.')
    text = raw.strip()
    if text[:2] in ('\\\\', '//', '\\/', '/\\'):
        raise FolderRefused('Netzwerkordner kann MyAI noch nicht einbinden. Wähle bitte einen Ordner auf diesem PC.')


def _inside(path, folder):
    return path == folder or folder in path.parents


def _is_drive_root(path):
    return path.parent == path


def hidden(name):
    return name.startswith('.') or name.lower() in SKIPPED_NAMES


def check(raw, *, elsewhere=False):
    """The resolved folder, or FolderRefused with a German reason."""
    _refuse_special(raw)
    path = Path(raw.strip())
    if not path.is_absolute():
        raise FolderRefused('Bitte wähle einen Ordner.')
    probe = path
    while True:
        if probe.is_symlink() or getattr(probe, 'is_junction', lambda: False)():
            raise FolderRefused('Verknüpfte Ordner kann MyAI nicht einbinden. Wähle bitte den Ordner selbst.')
        if probe.parent == probe:
            break
        probe = probe.parent
    try:
        path = path.resolve(strict=True)
    except OSError:
        raise FolderRefused('Diesen Ordner gibt es nicht.') from None
    if not path.is_dir():
        raise FolderRefused('Bitte wähle einen Ordner, keine Datei.')
    # MyAI's own folders first: that is the truer reason, also where MyAI itself lies in a hidden folder.
    # A chosen folder around them is fine: reading skips them (own_folders()).
    if any(_inside(path, folder) for folder in own_folders()):
        raise FolderRefused('Das ist ein Ordner von MyAI selbst.')
    if any(hidden(part) for part in path.parts[1:]):
        raise FolderRefused('Versteckte Ordner und Programmdaten kann MyAI nicht einbinden.')
    if _is_drive_root(path) and (not _windows() or PureWindowsPath(str(path)).drive.upper() == _system_drive()):
        raise FolderRefused('Ein ganzes Laufwerk kann MyAI nicht einbinden. Wähle bitte einen Ordner darin.')
    if _inside(path, home()):
        return path
    for folder in _system_folders():
        if _inside(path, folder) and not any(
            _inside(path, Path(place)) for place in _POSIX_ELSEWHERE if not _windows()
        ):
            raise FolderRefused('Systemordner kann MyAI nicht einbinden.')
    if not elsewhere:
        raise FolderRefused('Dieser Ordner liegt außerhalb deines Benutzerordners. Bitte bestätige die Auswahl.')
    return path


def pictures(raw, *, elsewhere=False):
    """A folder for the photo search (``check``), but none inside the MyAI-Ordner: its pictures are the gallery's
    own already (Ablage Teil D, ``Bilder\\``), so they would stand there twice."""
    from myai.library import place

    path = check(raw, elsewhere=elsewhere)
    mine = place.current().folder
    if mine is not None and _inside(path, Path(mine).resolve()):
        raise FolderRefused('Dieser Ordner gehört zu deinem MyAI-Ordner. Seine Bilder zeigt die Galerie schon.')
    return path


def _system_drive():
    return (os.environ.get('SystemDrive') or 'C:').upper()


PICTURES = ('Bilder', ('Bilder', 'Pictures', 'Fotos', 'Photos'))
DOCUMENTS = ('Dokumente', ('Dokumente', 'Documents'))


def starting_points(first=PICTURES):
    """Where the chooser starts: the folder ``first`` names (Bilder for photos, Dokumente for the MyAI-Ordner),
    home, other drives and media."""
    points = [{'name': 'Persönlicher Ordner', 'path': str(home()), 'elsewhere': False}]
    label, names = first
    for name in names:
        candidate = home() / name
        if candidate.is_dir() and not candidate.is_symlink():
            points.insert(0, {'name': label, 'path': str(candidate), 'elsewhere': False})
            break
    if _windows():
        import string

        for letter in string.ascii_uppercase:
            drive = Path(f'{letter}:\\')
            if f'{letter}:' != _system_drive() and drive.exists():
                points.append({'name': f'Laufwerk {letter}:', 'path': str(drive), 'elsewhere': True})
    else:
        # O1 G3: plain names instead of /media and /mnt, and only where a drive or stick is.
        for place in _POSIX_ELSEWHERE:
            folder = Path(place)
            if folder.is_dir() and not folder.is_symlink() and _has_subfolder(folder):
                points.append({'name': _POSIX_NAMES[place], 'path': place, 'elsewhere': True})
    return points


def _has_subfolder(folder):
    try:
        with folder_reads(folder, listing_only=True), os.scandir(folder) as items:
            return any(not hidden(item.name) and item.is_dir(follow_symlinks=False) for item in items)
    except OSError:
        return False


def listing(raw, *, elsewhere=False):
    """Subfolders of one folder for the chooser; the same rules as adding, minus „already added“."""
    _refuse_special(raw)
    path = Path(raw)
    if not _windows() and str(path) in _POSIX_ELSEWHERE and path.is_dir():
        folder = path.resolve()
    else:
        try:
            folder = check(raw, elsewhere=elsewhere)
        except FolderRefused:
            if not (_windows() and _is_drive_root(Path(raw)) and elsewhere and Path(raw).exists()):
                raise
            folder = Path(raw)
    entries = []
    try:
        with folder_reads(folder, listing_only=True), os.scandir(folder) as items:
            for item in items:
                if hidden(item.name) or not item.is_dir(follow_symlinks=False):
                    continue
                entries.append({'name': item.name, 'path': os.path.join(folder, item.name)})
                if len(entries) >= MAX_LISTED:
                    break
    except OSError:
        raise FolderRefused('Dieser Ordner lässt sich nicht öffnen.') from None
    entries.sort(key=lambda entry: entry['name'].casefold())
    parent = None
    if folder.parent != folder and (_inside(folder.parent, home()) or elsewhere):
        parent = str(folder.parent)
    return {'path': str(folder), 'parent': parent, 'folders': entries}
