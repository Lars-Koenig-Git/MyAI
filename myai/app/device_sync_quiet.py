"""Nothing changed on either device since both last held the same: the sync says so in one line and is done.

Without this every sync reads, checks and hashes all records of the account, every few seconds, for as long as MyAI is
open. What this keeps lives only as long as the program; the first sync after a start always compares everything.
"""

import hashlib
import os
from pathlib import Path
import re
import time
import weakref

from myai.app.backup_gate import gate
from myai.app.device_sync_merge import digest, identity
from myai.app.direct_note_preview import exchange_message
from myai.app.direct_note_session import SYNC_VERSION

# Records left out (too large, in use) are looked at again at the latest after this long.
_LEFT_OUT_SECONDS = 600
_PAGE = 4096


def _file_mark(path):
    try:
        found = path.stat()
    except OSError:
        return None
    return [str(path), found.st_mtime_ns, found.st_size]


_open = weakref.WeakKeyDictionary()  # engine: (descriptor, which file)


def _first_page(engine, path):
    """The first page of the database file, which has to stay open here: on Linux and Android closing it would drop
    the locks SQLite holds on it, wherever in this process, and let another program write in between."""
    if os.name == 'nt':  # there a lock belongs to the handle that took it, and an open file could not be replaced
        with open(path, 'rb') as file:
            return file.read(_PAGE)
    found = os.stat(path)
    descriptor, which = _open.get(engine, (None, None))
    if which != (found.st_dev, found.st_ino):  # new, or another file since a backup was restored
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        opened = os.fstat(descriptor)
        _open[engine] = descriptor, (opened.st_dev, opened.st_ino)
        weakref.finalize(engine, os.close, descriptor)
    return os.pread(descriptor, _PAGE, 0)


def change_mark(sessions, *paths):
    """A mark of everything the sync reads; it differs after any commit. None without a database file.

    Every commit writes the first page of the database anew (its change counter; in a protected profile the whole page
    under a new nonce). ``paths``: the files and folders with memories, settings and skills."""
    with gate.request(), sessions() as db:
        connection = db.connection()
        engine = connection.engine
        if connection.dialect.name != 'sqlite':
            return None
        database = next((row[2] for row in connection.exec_driver_sql('PRAGMA database_list') if row[1] == 'main'), '')
    if not database:
        return None
    try:
        page = _first_page(engine, database).hex()
    except OSError:
        return None
    marks = [_file_mark(Path(database)), page]
    for path in map(Path, paths):
        marks.append(_file_mark(path))
        if path.is_dir():
            marks.extend(_file_mark(item) for item in sorted(path.rglob('*')))
    return hashlib.sha256(repr(marks).encode()).hexdigest()


def both_inventories(local, remote):
    """The records of both devices as one mark, the same on either."""
    sides = (sorted((*identity(record), digest(record)) for record in records) for records in (local, remote))
    return hashlib.sha256(repr(sorted(sides)).encode()).hexdigest()


class Quiet:
    """What one device remembers of its last complete comparison with one other device."""

    def __init__(self):
        self._agreed = self._mark = self._outcome = None
        self._until = 0
        self._last = None

    def offer(self, mark):
        """What both agreed on, while nothing here changed since; else ''."""
        return self._agreed if mark is not None and mark == self._mark and time.monotonic() < self._until else ''

    def outcome(self):
        return dict(self._outcome)

    def keep(self, inventory, mark, outcome):
        """Both saw ``inventory``; ``mark`` was taken before it was read. With records left out the devices take
        turns with the chats that do not fit into one sync, so only the same inventory twice in a row counts."""
        repeated, self._last = inventory == self._last, inventory
        if outcome.get('attachments_progress') or (outcome['excluded'] and not repeated):
            self._mark = None
            return
        self._agreed, self._mark, self._outcome = inventory, mark, dict(outcome)
        self._until = time.monotonic() + _LEFT_OUT_SECONDS if outcome['excluded'] else float('inf')


def both_unchanged(conn, offer, *, peer_fingerprint, initiator, check_access):
    """Whether both devices offer the same agreed inventory."""

    def parse(value):
        if (
            not isinstance(value, dict)
            or set(value) != {'version', 'unchanged'}
            or type(value['version']) is not int
            or value['version'] != SYNC_VERSION
            or not isinstance(value['unchanged'], str)
            or not re.fullmatch(r'(?:[0-9a-f]{64})?', value['unchanged'])
        ):
            raise ValueError('Invalid sync message')
        return value['unchanged']

    theirs = exchange_message(
        conn,
        message={'version': SYNC_VERSION, 'unchanged': offer},
        parse=parse,
        peer_fingerprint=peer_fingerprint,
        initiator=initiator,
        check_access=check_access,
    )
    return bool(offer) and theirs == offer
