"""The paired phone asks its PC about photos: one bounded question per connection, over the sync's port and pins.

Normally the phone connects to the PC. If the phone was set up first, it is the one that waits: the PC then keeps one
connection open to the phone's port, and the phone asks its next question over that (``Offer``). With several PCs the
phone takes whichever answers first. Frames are a length and JSON; a picture follows its frame as raw bytes of the announced size. Nothing here is logged:
neither the words searched for nor what was found.
"""

from collections import defaultdict
from contextlib import contextmanager, suppress
import hashlib
import hmac
import itertools
import queue
import select
import socket
import ssl
import struct
import threading
import time

from sqlalchemy.exc import SQLAlchemyError

from myai.app import account_store, tailnet
from myai.app.backup_gate import BackupBusy, gate
from myai.app.device_discovery import DISCOVERY_PORT, discover_once
from myai.app.device_port import PHOTO_ALPN, WAIT_ALPN, shut
from myai.app.device_sync_store import get_identity, list_peers, read_away, read_peer
from myai.app.direct_note_preview import _receive_message, frame_message
from myai.app.direct_note_session import persistent_identity, tls_context
from myai.app.network import network_access

MAX_REQUEST = 4096
MAX_HEADER = 4 * 1024 * 1024
MAX_PICTURE = 100 * 1024 * 1024
# The phone: to reach the PC at one address, and for all addresses together.
CONNECT_SECONDS = 3
CONNECT_TOTAL_SECONDS = 20
# Both: without a byte.
SILENT_SECONDS = 30
# A whole question, however the bytes trickle: the PC reads it, a search is answered, a picture is carried.
REQUEST_SECONDS = 30
SEARCH_SECONDS = 60
ANSWER_SECONDS = 5 * 60
# A waiting connection of the PC ends after this; the sync replaces it long before.
WAIT_SECONDS = 15 * 60
# The PC that answered last is asked alone this long, so that the next page and the large picture come from it too.
HEAD_START_SECONDS = 1.5
# The PC answers at most this many questions of one phone at once; the next waits this long, then hears „busy“.
MAX_PHOTOS = 3
BUSY_SECONDS = 10
# The phone asks at most this many questions at once; the next waits its turn this long.
MAX_ASKING = 2
TURN_SECONDS = 60
_CHUNK = 256 * 1024
_asking = threading.BoundedSemaphore(MAX_ASKING)
# One connection at a time is set up per PC: it takes only two unproven ones from an address, one is the sync's.
_connecting = defaultdict(threading.Lock)
_last = {}  # (owner, pin): the address that answered last
_answered = {}  # owner: the pin of the PC that answered last
waiting_ports = {}  # (owner, pin): the open port of this phone, where the PC's waiting connection arrives


class Unreachable(Exception):
    """``reason``: no_pc (nothing paired), busy, cancelled, unreachable."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Cancellation:
    """Ends a question from another thread: whatever connection it uses is shut down."""

    def __init__(self):
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._sock = None

    def cancel(self):
        with self._lock:
            self.event.set()
            if self._sock is not None:
                shut(self._sock)

    def watch(self, sock):
        with self._lock:
            self._sock = sock
            if self.event.is_set():
                shut(sock)


@contextmanager
def _deadline(conn, seconds):
    """Shuts the connection down once ``seconds`` are over, also while bytes still trickle in; yields whether that
    happened."""
    late = threading.Event()

    def over():
        late.set()
        shut(conn)

    timer = threading.Timer(seconds, over)
    timer.daemon = True
    timer.start()
    try:
        yield late
    finally:
        timer.cancel()


class _Begun:
    """A connection whose first byte has been read already."""

    def __init__(self, conn, first):
        self._conn = conn
        self._first = first

    def recv(self, length):
        if self._first:
            first, self._first = self._first, b''
            return first
        return self._conn.recv(length)


def serve(conn, sessions, owner, *, authorized, slots, idle=None, taken=None):
    """The PC's side, on a connection whose pin is checked: read one question, answer it for this owner only.

    ``slots`` bounds the questions of this phone answered at once. A waiting connection is ``idle`` seconds long
    without a question; ``taken`` is called when one begins."""
    from myai.photos import remote

    reader = conn
    if idle is not None:
        conn.settimeout(idle)
        first = conn.recv(1)
        if not first:
            return
        taken()
        reader = _Begun(conn, first)
    conn.settimeout(SILENT_SECONDS)
    with _deadline(conn, REQUEST_SECONDS):
        request = _receive_message(reader, MAX_REQUEST)
    if not authorized():
        return
    if not slots.acquire(timeout=BUSY_SECONDS):
        _send(conn, {'ok': False, 'error': 'busy'}, None, authorized)
        return
    try:
        header, payload = remote.answer(sessions, owner, request)
        if payload is not None and len(payload) > MAX_PICTURE:
            header, payload = {'ok': False, 'error': 'too_large'}, None
        _send(conn, header, payload, authorized)
    finally:
        slots.release()


def _send(conn, header, payload, authorized):
    if payload is not None:
        header = {**header, 'size': len(payload)}
    frame = frame_message(header, MAX_HEADER)
    # Unpaired while the photos were looked up: nothing leaves this device.
    if not authorized():
        return
    with _deadline(conn, ANSWER_SECONDS):
        conn.sendall(frame)
        if payload is not None:
            view = memoryview(payload)
            for start in range(0, len(view), _CHUNK):
                if start % (16 * _CHUNK) == 0 and not authorized():
                    return
                conn.sendall(view[start : start + _CHUNK])
        # Waits for the phone to close, so the last bytes are not cut off.
        with suppress(OSError):
            conn.recv(1)


def _pc_peers(db, owner):
    """The paired PCs, those this device connects to and those it waits for - else there is none."""
    kinds = account_store.account_peers(db, owner)
    if found := [peer for peer in list_peers(db, owner) if kinds.get(peer['pin_hex']) != 'phone']:
        return found[:4]
    raise Unreachable('no_pc')


def _candidates(sessions, owner, peer, identity, discovery_port):
    pin = peer['pin_hex']
    home = (peer['host'], peer['port'])
    last = _last.get((owner, pin))
    if last:
        yield last
    yield home
    broadcast = '127.0.0.1' if peer['host'].startswith('127.') else '255.255.255.255'
    with suppress(OSError):  # no home network to search in
        yield from itertools.islice(
            discover_once(identity[2], pin, udp_port=discovery_port, broadcast_address=broadcast), 4
        )
    with gate.request(), sessions() as db:
        away = read_away(db, owner, pin)
    if away and tailnet.own_address():
        yield away, peer['port']


def _dial(identity, certificate, pin, address, protocol, cancel, timeout):
    """A checked connection to ``address`` that speaks ``protocol``; raises OSError when there is none."""
    context = tls_context(identity[0], identity[1], certificate, server=False, protocols=[protocol])
    host, port = address
    raw = socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        raw.settimeout(timeout)
        cancel.watch(raw)
        destination = f'[{host}]' if ':' in host else host
        with network_access(f'https://{destination}:{port}'):
            raw.connect((host, port))
        conn = context.wrap_socket(raw)
    except BaseException:
        raw.close()
        raise
    try:
        cancel.watch(conn)
        shown = conn.getpeercert(binary_form=True)
        if not shown or not hmac.compare_digest(hashlib.sha256(shown).digest(), bytes.fromhex(pin)):
            raise ssl.SSLError('Peer certificate pin does not match')
        if conn.selected_alpn_protocol() != protocol:
            raise ssl.SSLError('No answer about photos here')
    except BaseException:
        conn.close()
        raise
    return conn


def _connect(sessions, owner, peer, identity, deadline, discovery_port, cancel):
    seen = set()
    for address in _candidates(sessions, owner, peer, identity, discovery_port):
        if address in seen or time.monotonic() >= deadline or cancel.event.is_set():
            continue
        seen.add(address)
        timeout = min(CONNECT_SECONDS, max(0.1, deadline - time.monotonic()))
        try:
            with _connecting[peer['pin_hex']]:
                conn = _dial(identity, peer['certificate'], peer['pin_hex'], address, PHOTO_ALPN, cancel, timeout)
        except (OSError, ssl.SSLError, ValueError, PermissionError):
            continue
        _last[(owner, peer['pin_hex'])] = address
        return conn
    _last.pop((owner, peer['pin_hex']), None)
    return None


def _parked(owner, peer):
    """The PC's waiting connection to this phone, if one is here and still open."""
    port = waiting_ports.get((owner, peer['pin_hex']))  # not there just after the start
    conn = port and port.take_parked()
    # The PC says nothing on its own: something to read means it has closed.
    if conn is not None and select.select([conn], [], [], 0)[0]:
        conn.close()
        return None
    return conn


def _reach(sessions, owner, peers, identity, deadline, discovery_port, cancel):
    """(connection, PC) from whichever paired PC is there first, else (None, None): the ones this phone connects to are
    dialled and the ones it waits for are watched, all at the same time."""
    waiting = sorted(peers, key=lambda peer: peer['pin_hex'] != _answered.get(owner))
    others_from = time.monotonic() + HEAD_START_SECONDS
    found, lock, over = queue.Queue(), threading.Lock(), threading.Event()
    watched, dials = [], {}  # dials: pin -> (thread, its cancellation)
    winner = None

    def dial(peer, own):
        try:
            conn = _connect(sessions, owner, peer, identity, deadline, discovery_port, own)
        except (BackupBusy, SQLAlchemyError):
            conn = None
        with lock:
            if over.is_set() and conn is not None:
                conn.close()
            else:
                found.put((conn, peer))

    try:
        while time.monotonic() < deadline and not cancel.event.is_set():
            while waiting and (len(waiting) == len(peers) or time.monotonic() >= others_from):
                peer = waiting.pop(0)
                if peer['role'] == 'listen':
                    watched.append(peer)
                else:
                    own = Cancellation()
                    thread = threading.Thread(target=dial, args=(peer, own), daemon=True)
                    dials[peer['pin_hex']] = (thread, own)
                    thread.start()
            for peer in watched:
                if conn := _parked(owner, peer):
                    winner = peer['pin_hex']
                    return conn, peer
            try:
                conn, peer = found.get(timeout=0.05)
            except queue.Empty:
                if not (waiting or watched or any(thread.is_alive() for thread, _ in dials.values()) or found.qsize()):
                    break
                continue
            if conn is not None:
                winner = peer['pin_hex']
                return conn, peer
            others_from = 0  # this one is not there: the others now
        return None, None
    finally:
        with lock:
            over.set()
        for pin, (_, own) in dials.items():
            if pin != winner:
                own.cancel()
        while not found.empty():
            if (late := found.get()[0]) is not None:
                late.close()


def _read(conn, length):
    data = bytearray()
    while len(data) < length:
        part = conn.recv(min(_CHUNK, length - len(data)))
        if not part:
            raise ValueError('Truncated picture')
        data.extend(part)
    return bytes(data)


def _header(conn, message):
    conn.sendall(frame_message(message, MAX_REQUEST))
    header = _receive_message(conn, MAX_HEADER)
    if not isinstance(header, dict) or type(header.get('ok')) is not bool:
        raise ValueError('Invalid answer')
    size = header.get('size')
    if size is not None and (type(size) is not int or not 0 < size <= MAX_PICTURE):
        raise ValueError('Invalid answer')
    return header


def _still_paired(sessions, owner, pin):
    with gate.request(), sessions() as db:
        return read_peer(db, owner, pin) is not None


def _question(conn, message):
    """(header, bytes) over ``conn``, or None if it broke before any answer."""
    conn.settimeout(SILENT_SECONDS)
    with _deadline(conn, ANSWER_SECONDS if message.get('op') == 'image' else SEARCH_SECONDS) as late:
        try:
            header = _header(conn, message)
        except (ConnectionError, ssl.SSLEOFError):
            return None
        except ValueError as error:
            if str(error) == 'Truncated frame' and not late.is_set():
                return None
            raise
        size = header.get('size')
        return header, None if size is None else _read(conn, size)


def ask(sessions, owner, message, *, discovery_port=DISCOVERY_PORT, cancel=None):
    """(header, picture bytes or None) from the paired PC; raises Unreachable."""
    cancel = cancel or Cancellation()
    turn = time.monotonic() + TURN_SECONDS
    while not _asking.acquire(timeout=0.2):
        if cancel.event.is_set() or time.monotonic() > turn:
            raise Unreachable('cancelled' if cancel.event.is_set() else 'busy')
    try:
        with gate.request(), sessions() as db:
            peers = _pc_peers(db, owner)
        with gate.request(), sessions.begin() as db:
            identity = get_identity(db, owner, persistent_identity)
        deadline = time.monotonic() + CONNECT_TOTAL_SECONDS
        # A connection that broke before any answer is replaced once: a question only reads.
        for _attempt in range(2):
            conn, peer = _reach(sessions, owner, peers, identity, deadline, discovery_port, cancel)
            if conn is None:
                break
            cancel.watch(conn)
            try:
                answer = _question(conn, message)
            except (OSError, ssl.SSLError, ValueError, struct.error):
                break
            finally:
                conn.close()
            if answer is None:
                time.sleep(0.2)
                continue
            # Unpaired while the question was on its way: the answer is thrown away.
            if not _still_paired(sessions, owner, peer['pin_hex']):
                raise Unreachable('no_pc')
            _answered[owner] = peer['pin_hex']
            return answer
        raise Unreachable('cancelled' if cancel.event.is_set() else 'unreachable')
    except (BackupBusy, SQLAlchemyError):
        raise Unreachable('unreachable') from None
    finally:
        _asking.release()


class Offer:
    """The PC's side of a phone that waits: one connection to it, on which its next question arrives."""

    def __init__(self, sessions, owner, identity, certificate, pin, address, *, authorized, slots, taken, answered):
        """``taken`` and ``answered``: called with this offer when a question begins on it and when it is over."""
        self._cancel = Cancellation()

        def run():
            began = threading.Event()

            def begin():
                began.set()
                taken(self)

            try:
                conn = _dial(identity, certificate, pin, address, WAIT_ALPN, self._cancel, CONNECT_SECONDS)
                try:
                    serve(
                        conn,
                        sessions,
                        owner,
                        authorized=authorized,
                        slots=slots,
                        idle=WAIT_SECONDS,
                        taken=begin,
                    )
                finally:
                    conn.close()
            except Exception:  # noqa: BLE001 - the phone is away or the line broke: the next sync offers anew
                pass
            if began.is_set():
                answered(self)

        self._thread = threading.Thread(target=run, name='myai-photo-offer', daemon=True)
        self._thread.start()

    def alive(self):
        return self._thread.is_alive()

    def close(self):
        self._cancel.cancel()
