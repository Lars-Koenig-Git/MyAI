"""„Alle meine Daten auf diesem Gerät löschen“ (Paket 3c): this device becomes as new.

The person confirms in the settings (``myai.data_clear`` route). That only writes a marker into the
profile folder and stops MyAI; nothing is deleted while the app runs. The data goes at the next start
of the profile, before anything opens it (``finish``): the launcher does it right away and then starts
MyAI as the first time; a start without the launcher (Android, a check run) does it in the server
before the database opens. A start that was interrupted continues the deletion the next time.

Nothing of this travels: the device sync never sees a deletion, it only stops with the profile. The
device's own sync identity and its pairings lie in the deleted database, so the other devices keep
everything and can no longer reach this device; nothing is brought back unnoticed. Signing in again
with the account (first start, „Anmelden“) is the person's own choice.

Secure as far as an app can: the key files, the account file and the database are overwritten with
random bytes before everything is deleted (never into the system's trash). What the storage or the
operating system keeps elsewhere (copies of the system's own backup, blocks the disk keeps) is out of
reach; the settings say so.
"""

import json
import os
import time
from pathlib import Path

from myai.app import stay_signed_in
from myai.app.configuration import ASSISTANT_MARKER, PRIVATE_TEMP, is_link

MARKER = '.myai-alles-loeschen'
# Overwritten before they go: the keys, the account with its password hash, the database.
_SECRET_NAMES = ('auth.json', 'app.db', 'app.db-wal', 'app.db-shm', 'app.db-journal')
# And every file whose name says it holds a secret: keys, credentials (model_egress_runner_credential.json),
# password traces (.myai-password-changes), tokens.
_SECRET_WORDS = ('key', 'credential', 'password', 'secret', 'token')
_CHUNK = 1024 * 1024
LOG_NAME = 'myai-background.log'


def _keep():
    from myai.app.runtime_instance import FOREGROUND_LOCK, RUNTIME_LOCK

    # The marker that this folder is MyAI's, the locks held right now, the Android host's start files.
    return {ASSISTANT_MARKER, RUNTIME_LOCK, FOREGROUND_LOCK, '.host', MARKER}


def _profile(directory):
    """The real folder (as ``validate_data_directory``), and whether it carries MyAI's own profile mark.

    Only a folder with that mark as a real file is ever emptied; a folder that merely holds a deletion
    marker (copied, linked, made by hand) is left as it is, and no lock file is made in it.
    """
    directory = Path(directory).resolve()
    mark = directory / ASSISTANT_MARKER
    return directory, directory.is_dir() and mark.is_file() and not is_link(mark)


def request(directory):
    """Write the marker (synced to disk): from now on the next start deletes this profile."""
    from myai.app.backup_journal import _sync_dir, _write

    directory, ours = _profile(directory)
    if not ours:
        raise ValueError('Datenordner gehört nicht zu diesem MyAI-Modus')
    if pending(directory):
        return
    _write(directory / MARKER, json.dumps({'v': 1, 'at': time.time()}).encode('ascii'))
    _sync_dir(directory)


def pending(directory):
    directory, ours = _profile(directory)
    marker = directory / MARKER
    return ours and marker.is_file() and not is_link(marker)


def _secret(path):
    name = path.name.lower()
    return name in _SECRET_NAMES or any(word in name for word in _SECRET_WORDS) or name.endswith('.prev')


def _overwrite(path):
    """Random bytes over the whole file, written through to the disk; whatever fails, it is deleted anyway."""
    try:
        with open(path, 'r+b', buffering=0) as target:
            size = os.fstat(target.fileno()).st_size
            done = 0
            while done < size:
                part = min(_CHUNK, size - done)
                target.write(os.urandom(part))
                done += part
            os.fsync(target.fileno())
    except OSError:
        pass


def _remove(path):
    """Delete one entry; a link goes itself, never what it points to."""
    if is_link(path):
        try:
            path.unlink()
        except OSError:
            os.rmdir(path)  # A Windows junction to a folder goes as a folder entry; its target stays.
        return
    if not path.is_dir():
        if path.is_file() and _secret(path):
            _overwrite(path)
        path.unlink()
        return
    for child in sorted(path.iterdir()):
        _remove(child)
    path.rmdir()


def _wipe(directory):
    forgotten = stay_signed_in.forget(directory)
    keep = _keep()
    entries = [item for item in sorted(directory.iterdir()) if item.name not in keep]

    # The keys first: from then on nothing that is left can be read. Then the account and the database.
    def order(entry):
        if not entry.is_file() or is_link(entry) or not _secret(entry):
            return 2
        return 1 if entry.name.lower() in _SECRET_NAMES else 0

    for item in sorted(entries, key=order):
        if item.name == PRIVATE_TEMP and item.is_dir() and not is_link(item):
            for child in sorted(item.iterdir()):
                _remove(child)
            continue
        _remove(item)
    log = directory.parent / LOG_NAME
    if log.is_file() and not is_link(log):
        try:
            log.unlink()
        except OSError:
            pass  # Still open by the launcher (Windows). Of a protected profile it holds only start messages.
    if not forgotten:
        # The marker stays, so the next start tries again.
        raise OSError('das gemerkte Passwort auf diesem PC ließ sich nicht löschen')


def finish(directory, *, locked=False, timeout=25):
    """Delete the profile if the person asked for it; True if this start did that.

    ``locked``: the caller holds the profile lock already (the server). Otherwise this takes the
    same locks as a start, so no MyAI uses the folder meanwhile. The marker goes last: a start that
    stops halfway continues next time.
    """
    from myai.app.runtime_instance import FOREGROUND_LOCK, RUNTIME_LOCK, wait_lock

    directory, _ours = _profile(directory)
    if not pending(directory):
        return False
    descriptors = []
    if not locked:
        # As a foreground start: a background run that still holds the profile gets time to end.
        deadline = time.monotonic() + timeout
        descriptors.append(wait_lock(directory / FOREGROUND_LOCK, deadline))
        try:
            descriptors.append(wait_lock(directory / RUNTIME_LOCK, deadline))
        except BaseException:
            os.close(descriptors.pop())
            raise
    try:
        _wipe(directory)
        from myai.app.backup_journal import _sync_dir

        (directory / MARKER).unlink()
        _sync_dir(directory)
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
    return True


def previous_folders(directory):
    """Folders with the earlier data of this device from an account change (U7): they are not deleted."""
    directory = Path(directory)
    return sorted(
        folder.name
        for folder in directory.parent.glob(f'{directory.name}-vorher-*')
        if folder.is_dir() and not is_link(folder)
    )
