"""Resume authenticated attachments on a paired connection, one at a time in each direction."""

import base64
import binascii
import hashlib
import json
import re
import threading
import time
from contextlib import suppress
from pathlib import Path

from myai.base.atomic_io import atomic_write_bytes, read_file_bytes

from myai.app.backup_gate import gate
from myai.app.backup_journal import _is_link, _sync_dir
from myai.app.device_attachment_refs import record_attachment_refs
from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES
from myai.app.direct_note_preview import exchange_message


PART_BYTES = 1024 * 1024
_PARTS_PER_PASS = 8
# So long one sync brings files, one after the other, before it stores the records that came with them.
_FILES_SECONDS = 20
_MAX_PARTS = (MAX_ATTACHMENT_BYTES + PART_BYTES - 1) // PART_BYTES
_MAX_FRAME = (PART_BYTES + 2) // 3 * 4 + 1024
_LOCK = threading.RLock()


def _identity(ref):
    return ref['attachment_id'], ref['checksum_sha256'], ref['size'], ref['mime']


def catalog(records, *, references=record_attachment_refs):
    """Limit requested files to references present in the actual record exchange."""
    files = {}
    ambiguous = set()
    for record in records:
        for identifier, ref in references(record).items():
            first = files.setdefault(identifier, ref)
            if _identity(first) != _identity(ref):
                ambiguous.add(identifier)
    return {key: ref for key, ref in files.items() if key not in ambiguous}


def _directory(path, *, create):
    if _is_link(path):
        raise ValueError('Unsafe attachment staging directory')
    if not path.exists() and create:
        path.mkdir(mode=0o700)
        _sync_dir(path.parent)
    if path.exists() and not path.is_dir():
        raise ValueError('Invalid attachment staging directory')


class _Partial:
    def __init__(self, store, owner, peer_fingerprint):
        self.store = store
        self.owner = owner
        self.root = Path(store.staging_root) / '.paired-sync'
        token = hashlib.sha256(owner.encode('utf-8') + b'\0' + peer_fingerprint).hexdigest()
        self.slot = self.root / token
        self.marker = self.slot / 'ref.json'
        self.last = None  # the file chosen before; only that one can have arrived since

    def _markers(self):
        _directory(self.root.parent, create=False)
        _directory(self.root, create=False)
        _directory(self.slot, create=False)
        if not self.slot.exists():
            return None
        if _is_link(self.marker):
            raise ValueError('Unsafe attachment staging marker')
        try:
            return json.loads(read_file_bytes(self.marker, limit=1024))
        except FileNotFoundError:
            return None

    def _part(self, index):
        path = self.slot / f'part-{index:02d}'
        if _is_link(path):
            raise ValueError('Unsafe attachment staging chunk')
        return path

    def _clear_parts(self):
        for index in range(_MAX_PARTS):
            self._part(index).unlink(missing_ok=True)
        _sync_dir(self.slot)

    def _offset(self, size):
        offset = 0
        for index in range(_MAX_PARTS):
            if offset >= size or not self._part(index).is_file():
                break
            offset += min(PART_BYTES, size - offset)
        return offset

    def choose(self, wanted):
        """The next file to fetch and how much of it is here; what is here already leaves ``wanted``."""
        with _LOCK, gate.request():
            missing = wanted
            open_keys = list(missing) if self.last is None else [self.last] if self.last in missing else []
            for key in open_keys:
                if self.store.available(self.owner, missing[key]):
                    del missing[key]
            if not missing:
                return None
            marker = self._markers()
            keys = list(missing)
            if isinstance(marker, list) and len(marker) == 4 and isinstance(marker[0], str) and marker[0] in missing:
                current = missing[marker[0]]
                if marker == list(_identity(current)):
                    offset = self._offset(current['size'])
                    if offset == current['size']:
                        if self._finish(current):
                            missing.pop(marker[0])
                            if not missing:
                                return None
                    elif offset:
                        self.last = marker[0]
                        return current, offset
                index = (keys.index(marker[0]) + 1) % len(keys)
                keys = keys[index:] + keys[:index]
            self.last = next(key for key in keys if key in missing)
            ref = missing[self.last]
            _directory(self.root.parent, create=True)
            _directory(self.root, create=True)
            _directory(self.slot, create=True)
            self._clear_parts()
            atomic_write_bytes(self.marker, json.dumps(_identity(ref), ensure_ascii=False).encode('utf-8'))
            _sync_dir(self.slot)
            return ref, 0

    def add(self, ref, offset, data, check_access):
        with _LOCK, gate.request():
            check_access()
            if self._markers() != list(_identity(ref)) or self._offset(ref['size']) != offset:
                raise ValueError('Attachment transfer changed locally')
            atomic_write_bytes(self._part(offset // PART_BYTES), data)
            _sync_dir(self.slot)
            if offset + len(data) == ref['size']:
                return self._finish(ref)
            return True

    def _finish(self, ref):
        size, pieces = ref['size'], []
        try:
            for index in range((size + PART_BYTES - 1) // PART_BYTES):
                expected = min(PART_BYTES, size - index * PART_BYTES)
                piece = read_file_bytes(self._part(index), limit=expected)
                if len(piece) != expected:
                    raise ValueError('Damaged attachment chunk')
                pieces.append(piece)
        except (FileNotFoundError, ValueError):
            self._clear_parts()
            return False
        data = b''.join(pieces)
        committed = hashlib.sha256(data).hexdigest() == ref['checksum_sha256'] and self.store.import_file(
            self.owner, ref, data
        )
        self._clear_parts()
        if committed:
            self.marker.unlink(missing_ok=True)
            _sync_dir(self.slot)
            with suppress(OSError):
                self.slot.rmdir()
                _sync_dir(self.root)
        return committed

    def discard(self):
        with _LOCK, gate.request():
            self._markers()
            if self.slot.is_dir():
                self._clear_parts()
                self.marker.unlink(missing_ok=True)
                _sync_dir(self.slot)
                with suppress(OSError):
                    self.slot.rmdir()
                    _sync_dir(self.root)


def discard_partial(store, owner, peer_fingerprint):
    with suppress(OSError, ValueError):
        _Partial(store, owner, peer_fingerprint).discard()


def _requested(value, offered):
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) != {'id', 'sha256', 'size', 'offset'}
        or not isinstance(value['id'], str)
        or not isinstance(value['sha256'], str)
        or not re.fullmatch('[0-9a-f]{64}', value['sha256'])
        or type(value['size']) is not int
        or type(value['offset']) is not int
        or not 0 <= value['offset'] < value['size'] <= MAX_ATTACHMENT_BYTES
        or value['offset'] % PART_BYTES
    ):
        raise ValueError('Invalid attachment request')
    ref = offered.get(value['id'])
    if ref is None or (ref['checksum_sha256'], ref['size']) != (value['sha256'], value['size']):
        raise ValueError('Attachment was not offered by the peer records')
    return ref, value['offset']


def _wire_request(chosen):
    if chosen is None:
        return None
    ref, offset = chosen
    return {'id': ref['attachment_id'], 'sha256': ref['checksum_sha256'], 'size': ref['size'], 'offset': offset}


def synchronize(conn, *, owner, store, offered, wanted, peer_fingerprint, initiator, check_access):
    """Bring files over until both have what they want or the time for it is up; True when anything moved."""
    connection = {'peer_fingerprint': peer_fingerprint, 'initiator': initiator, 'check_access': check_access}
    partial = _Partial(store, owner, peer_fingerprint)
    wanted = dict(wanted)
    until = time.monotonic() + _FILES_SECONDS

    def going_on(value):
        if type(value) is not bool:
            raise ValueError('Invalid attachment continuation')
        return value

    progressed = False
    while True:
        asked, moved = _next_file(conn, connection, partial, owner=owner, store=store, offered=offered, wanted=wanted)
        progressed |= moved
        if not asked:
            break
        more = time.monotonic() < until
        theirs = exchange_message(conn, **connection, max_frame=32, message=more, parse=going_on)
        if not (more and theirs):
            break
    return progressed


def _next_file(conn, connection, partial, *, owner, store, offered, wanted):
    """Checkpoint authenticated chunks before exposing their verified file.

    Whether either device asked for a file, and whether anything moved: the same answer on both. A file that does not
    come (gone there, damaged, no room here) leaves ``wanted``, so that the others still get their turn."""
    check_access = connection['check_access']
    check_access()
    chosen = partial.choose(wanted)
    outgoing = exchange_message(
        conn,
        **connection,
        max_frame=1024,
        message=_wire_request(chosen),
        parse=lambda value: _requested(value, offered),
    )
    outgoing_data = None
    if outgoing is not None:
        with gate.request():
            outgoing_data = store.read(owner, outgoing[0])

    def ready(value):
        if type(value) is not bool or (value and chosen is None):
            raise ValueError('Invalid attachment readiness')
        return value

    receiving = exchange_message(conn, **connection, max_frame=32, message=outgoing_data is not None, parse=ready)
    receive_remaining = chosen[0]['size'] - chosen[1] if receiving else 0
    send_remaining = outgoing[0]['size'] - outgoing[1] if outgoing_data is not None else 0
    rounds = min(_PARTS_PER_PASS, (max(receive_remaining, send_remaining) + PART_BYTES - 1) // PART_BYTES)
    received_progress = False
    for step in range(rounds):
        position = step * PART_BYTES
        sent = None
        if position < send_remaining:
            ref, offset = outgoing
            data = outgoing_data[offset + position : offset + position + PART_BYTES]
            sent = {
                'id': ref['attachment_id'],
                'offset': offset + position,
                'data': base64.b64encode(data).decode('ascii'),
            }

        def parse(value):
            expected = min(PART_BYTES, max(0, receive_remaining - position))
            if not expected and value is None:
                return None
            if (
                not expected
                or not isinstance(value, dict)
                or set(value) != {'id', 'offset', 'data'}
                or value['id'] != chosen[0]['attachment_id']
                or value['offset'] != chosen[1] + position
                or type(value['offset']) is not int
                or not isinstance(value['data'], str)
            ):
                raise ValueError('Invalid attachment chunk')
            try:
                piece = base64.b64decode(value['data'], validate=True)
            except (ValueError, binascii.Error):
                raise ValueError('Invalid attachment chunk encoding') from None
            if len(piece) != expected:
                raise ValueError('Invalid attachment chunk length')
            return piece

        received = exchange_message(conn, **connection, max_frame=_MAX_FRAME, message=sent, parse=parse)
        if received is not None:
            received_progress = partial.add(chosen[0], chosen[1] + position, received, check_access)
    if chosen is not None and not received_progress:
        wanted.pop(chosen[0]['attachment_id'], None)
    asked = chosen is not None or outgoing is not None
    if not rounds:
        return asked, False

    def confirmed(value):
        if type(value) is not bool or (value and not send_remaining):
            raise ValueError('Invalid attachment progress acknowledgment')
        return value

    peer_progress = exchange_message(conn, **connection, max_frame=32, message=received_progress, parse=confirmed)
    return asked, received_progress or peer_progress
