"""Fail closed on external work in this trusted-code development process.

Python audit hooks are not an OS sandbox. This carrier runs synthetic data only;
verification additionally uses a Linux network namespace where available.
"""

from contextlib import contextmanager
import os
from pathlib import Path
import sys
import threading

from myai.app import stay_signed_in
from myai.app.configuration import ROOT, memory_model_directory, photo_model_directory
from myai.app.voice_process import ASSETS, MANAGED, installed_voice_paths


_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Changing files and folders: blocked in the person's home outside MyAI's own folders, like writing.
_CHANGES = {
    'os.remove',
    'os.rename',
    'os.rmdir',
    'os.mkdir',
    'os.chmod',
    'os.chown',
    'os.truncate',
    'os.link',
    'os.symlink',
    'os.utime',
    'shutil.rmtree',
}
# Folders the person chose (photo folders, the MyAI-Ordner while it is chosen): usable only while the code
# that names them runs. Keyed by thread: a thread, task or generator started inside a block does not take
# the permission along.
_grants = {}
_LIST, _READ, _WRITE = 'list', 'read', 'write'
# Ablage (myai.library): the MyAI-Ordner in use and, while a move or a copy runs, its target. Set only by
# myai.library.place after its checks (no system or hidden folder, not MyAI's own, the mark .myai-ordner).
_library = {'folders': ()}


@contextmanager
def _granted(folder, mode):
    thread = threading.get_ident()
    grant = (Path(folder).resolve(), mode)
    grants = _grants.setdefault(thread, [])
    grants.append(grant)
    try:
        yield
    finally:
        grants.remove(grant)
        if not grants:
            _grants.pop(thread, None)


def folder_reads(folder, *, listing_only=False):
    """While this block runs, this thread may read one chosen folder: its files read-only and its folders
    listed; with listing_only only the folder names. Nothing else in home becomes readable, nothing writable.

    The permission belongs to this thread and ends with the block. Put it only around plain synchronous
    code: no await and no yield inside, or other code of the same thread could use it meanwhile."""
    return _granted(folder, _LIST if listing_only else _READ)


def folder_writes(folder):
    """Like ``folder_reads``, and this thread may also write in the folder: for choosing the MyAI-Ordner
    (a write test, its folder „MyAI“, the mark), before ``library_folders`` lets MyAI use it."""
    return _granted(folder, _WRITE)


def library_folders(*folders):
    """The MyAI-Ordner (and the target of a running move or copy) MyAI may read and write from now on; all
    other folders in home stay closed. Called only by myai.library.place."""
    _library['folders'] = tuple(Path(folder).resolve() for folder in folders if folder is not None)


def _library_use(path):
    return any(path == folder or path.is_relative_to(folder) for folder in _library['folders'])


def _chosen(event, path, args):
    for folder, mode in tuple(_grants.get(threading.get_ident(), ())):
        if path == folder or path.is_relative_to(folder):
            if mode != _WRITE and (
                event in _CHANGES
                or (event == 'open' and (mode == _LIST or (isinstance(args[2], int) and args[2] & _WRITES)))
            ):
                raise PermissionError('Gewählte Ordner werden hier nur gelesen')
            return True
    return False


def _changed_paths(event, args):
    """The paths a changing event touches, with the directory descriptor each is relative to."""
    if event in ('os.rename', 'os.link'):
        return [(args[0], args[2]), (args[1], args[3])]
    if event == 'os.symlink':
        return [(args[1], args[2])]
    if event == 'os.truncate':
        return [(args[0], None)]
    return [(args[0], args[-1])]


def _changed_path(raw, dir_fd):
    """Where a change lands: the folder resolved, the last part itself (a link is changed, not its target)."""
    text = os.fsdecode(raw)
    if dir_fd is not None and not os.path.isabs(text):
        try:
            base = os.readlink(f'/proc/self/fd/{dir_fd}')
        except OSError:
            raise PermissionError('Unbekannter Ordner für eine Änderung') from None
        text = os.path.join(base, text)
    path = Path(os.path.abspath(text))
    return path.parent.resolve() / path.name


def install_demo_guard(*, allow_model_network=False, data_dir=None):
    home = Path.home()
    allowed = (ROOT, Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve())
    managed_voice = installed_voice_paths() if MANAGED else None
    managed_memory = memory_model_directory() if MANAGED else None
    managed_photos = photo_model_directory() if MANAGED else None
    # Further voices are loaded on choice into their own folder and checked before use;
    # the Silero VAD files are installed with the voice and only read here.
    from myai.app import voice_choices, voice_vad

    managed_choices = voice_choices.VOICE_ROOT if MANAGED else None
    managed_vad = voice_vad.VAD_ROOT if MANAGED else None
    remembered_signin = None
    if data_dir is not None:
        # The host has already validated this exact, marked private directory.
        # It may live under the user's home (desktop) or app files (Android).
        # Never grant the rest of home or an unvalidated caller-supplied path.
        from myai.app.configuration import require_demo_environment

        validated = require_demo_environment()
        if Path(data_dir).resolve() != validated:
            raise ValueError('Der freigegebene Datenordner passt nicht zum MyAI-Start.')
        allowed += (validated,)
        # Signing out deletes this one file beside the profile; nothing else may be done with it here.
        remembered_signin = stay_signed_in.file(validated)
    blocked = {
        "socket.connect",
        "socket.sendto",
        "socket.getaddrinfo",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
    }

    def check_change(event, path, args):
        """Removing, renaming, creating or changing a file: like writing it."""
        if ".local-preserved" in path.parts:
            raise PermissionError("Private Referenzbestände sind ausgeschlossen")
        if managed_choices is not None and path.is_relative_to(managed_choices):
            return
        for managed in (ASSETS if managed_voice is not None else None, managed_vad, managed_memory, managed_photos):
            if managed is not None and path.is_relative_to(managed):
                raise PermissionError('Installierte Dateien dürfen nicht verändert werden')
        if _chosen(event, path, args) or _library_use(path):
            return
        if event == 'os.remove' and path == remembered_signin:
            return
        if path.is_relative_to(home) and not any(path.is_relative_to(base) for base in allowed):
            raise PermissionError("Persönliche Dateien außerhalb des Demo sind ausgeschlossen")

    def audit(event, args):
        if event in blocked:
            if event == 'subprocess.Popen':
                # 14a A3: the table process, local only, started with its fixed command (myai.tables.worker).
                from myai.tables.worker import audit_table_process

                if audit_table_process(args):
                    return
                # Ablage: „Im Ordner zeigen“ opens the MyAI-Ordner with the system's fixed file manager.
                from myai.library.show import audit_show

                if audit_show(args):
                    return
                # Programmieren (10.2): scoped, allowlisted checks inside an explicitly registered project folder.
                from myai.coding_workspace import audit_coding_process

                if audit_coding_process(args):
                    return
                # Terminal: the person's own shell, started only by their click (myai.terminal_routes).
                from myai.terminal import audit_terminal_process

                if audit_terminal_process(args):
                    return
            if allow_model_network and event == 'subprocess.Popen':
                from myai.app.desktop_notice import audit_notice_process

                if audit_notice_process(args):
                    return
                from myai.app.desktop_background import audit_timer_process

                if audit_timer_process(args):
                    return
                from myai.app.voice_process import audit_voice_process

                audit_voice_process(args)
                return
            if allow_model_network and event in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}:
                from myai.app.network import audit_network

                audit_network(event, args)
                return
            raise PermissionError("Externe Verbindungen und Unterprozesse sind im Demo deaktiviert")
        if event in _CHANGES:
            for raw, dir_fd in _changed_paths(event, args):
                if raw is None or isinstance(raw, int):
                    continue
                check_change(event, _changed_path(raw, dir_fd if isinstance(dir_fd, int) else None), args)
            return
        if event not in {"open", "os.listdir", "os.scandir"}:
            return
        raw = args[0]
        if raw is None or isinstance(raw, int):
            return
        path = Path(os.fsdecode(raw)).resolve()
        if ".local-preserved" in path.parts:
            raise PermissionError("Private Referenzbestände sind ausgeschlossen")
        if managed_voice is not None and path.is_relative_to(ASSETS):
            if path not in managed_voice:
                raise PermissionError('Nur geprüfte installierte Sprachdateien sind freigegeben')
            if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise PermissionError('Installierte Sprachdateien dürfen nur gelesen werden')
            return
        if managed_choices is not None and path.is_relative_to(managed_choices):
            return
        if managed_vad is not None and path.is_relative_to(managed_vad):
            if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise PermissionError('Installierte Dateien der Sprechpausen-Erkennung dürfen nur gelesen werden')
            return
        if managed_memory is not None and path.is_relative_to(managed_memory):
            if event == 'open' and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise PermissionError('Installierte Dateien des Suchmodells dürfen nur gelesen werden')
            return
        if managed_photos is not None and path.is_relative_to(managed_photos):
            if event == 'open' and args[2] & _WRITES:
                raise PermissionError('Installierte Dateien der Fotosuche dürfen nur gelesen werden')
            return
        if _chosen(event, path, args) or _library_use(path):
            return
        if path.is_relative_to(home) and not any(path.is_relative_to(base) for base in allowed):
            raise PermissionError("Persönliche Dateien außerhalb des Demo sind ausgeschlossen")

    sys.addaudithook(audit)
