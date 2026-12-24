"""The one listening port of a paired device that waits for the other (role „listen“).

It stays open while the pairing exists, so the other device can also reach it while a sync runs or pauses. The port is
the sync's port, no other one; a connection is only looked at after mutual TLS with the pinned certificate, and the
negotiated protocol says what it is for: the sync (handed to the waiting sync session), a question of the phone about
the photos (a PC answers it here, beside the sync), or the PC's connection over which a waiting phone asks its next
question (kept until then). Anything else is closed.
"""

from collections import Counter
from contextlib import suppress
import errno
import hashlib
import hmac
import os
import socket
import threading
import time

from myai.app.direct_note_session import SYNC_ALPN, _address, through_tailnet, tls_context

PHOTO_ALPN = 'myai-photos/1'
# The PC connects to a phone that waits, so the phone can ask it over this connection.
WAIT_ALPN = 'myai-photos-wait/1'
# A connection has this long to show who it is.
HANDSHAKE_SECONDS = 4
# A sync connection that arrives while no sync session waits (its short pause) is kept this long for the next one.
HOLD_SECONDS = 10
# At most this many connections are being checked at once, from one address at most this many of them.
MAX_CHECKING = 6
MAX_CHECKING_EACH = 2
# Connections of photo questions that are open at once (answered or waiting for their turn).
MAX_TALKING = 6
# A port that could not be opened for every address of this device tries again after this.
REBIND_SECONDS = 30
# So many failed accepts in a row and the listening socket is opened anew.
_BROKEN = 10


def shut(sock):
    """Ends a connection from any thread; a blocked read or write returns at once."""
    with suppress(OSError):
        # Not SSLSocket.shutdown: that drops the TLS state while another thread may still be writing.
        socket.socket.shutdown(sock, socket.SHUT_RDWR)


def _close(sock):
    shut(sock)
    with suppress(OSError):
        sock.close()


class SharedPort:
    def __init__(
        self,
        *,
        host,
        port,
        certificate,
        key,
        peer_certificate,
        pin,
        any_private_ipv4=False,
        away=False,
        photos=None,
        park=False,
    ):
        """``photos``: called with a checked connection that asks about photos, and the pin check done.
        ``park``: this device is a phone; it keeps the PC's waiting connection for ``take_parked``."""
        host = _address(host)
        if any_private_ipv4 and ':' in host:
            raise ValueError('Automatic listener requires a private IPv4 address')
        self.host = host
        self.any_private_ipv4 = any_private_ipv4
        self._away = away
        self._pin = pin
        self._photos = photos
        self._park_waiting = park
        protocols = [SYNC_ALPN, PHOTO_ALPN, WAIT_ALPN]
        self._context = tls_context(certificate, key, peer_certificate, server=True, protocols=protocols)
        self._closed = threading.Event()
        self._checking = threading.BoundedSemaphore(MAX_CHECKING)
        self._unproven = Counter()  # address: connections from it that have not shown who they are
        self._talking = threading.BoundedSemaphore(MAX_TALKING)
        self._parked = None  # the PC's connection waiting for this phone's next question
        self._open = set()
        self._lock = threading.Lock()
        self._offered = None  # (connection, route) waiting for a sync session
        self._handover = threading.Condition(self._lock)
        self._listener = self._listen(port)
        self.port = self._listener.getsockname()[1]
        self.everywhere = self._all_addresses(self._listener)
        self._thread = threading.Thread(target=self._accept, name='myai-device-port', daemon=True)
        self._thread.start()

    def _all_addresses(self, listener):
        return self.any_private_ipv4 and listener.getsockname()[0] == '0.0.0.0'

    def _listen(self, port):
        listener = socket.socket(socket.AF_INET6 if ':' in self.host else socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == 'posix':
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(('0.0.0.0' if self.any_private_ipv4 else self.host, port))
            except OSError as exc:
                busy = exc.errno == errno.EADDRINUSE or getattr(exc, 'winerror', None) == 10048
                if not self.any_private_ipv4 or not busy:
                    raise
                # Keep an existing address-specific connection on a port that cannot be shared with another
                # interface on this machine.
                listener.bind((self.host, port))
            listener.listen(8)
            listener.settimeout(0.2)
        except OSError:
            listener.close()
            raise
        return listener

    def _reopen(self):
        """Opens the listening socket anew: for every address once that is possible, or after it broke."""
        if self._listener is not None:
            _close(self._listener)
            self._listener = None
        with suppress(OSError):  # still taken: tried again later
            self._listener = self._listen(self.port)
        self.everywhere = self._listener is not None and self._all_addresses(self._listener)

    def alive(self):
        return self._thread.is_alive()

    def _accept(self):
        failures, again = 0, time.monotonic() + REBIND_SECONDS
        while not self._closed.is_set():
            narrow = self._listener is None or (self.any_private_ipv4 and not self.everywhere)
            if failures >= _BROKEN or (narrow and time.monotonic() >= again):
                self._reopen()
                failures, again = 0, time.monotonic() + REBIND_SECONDS
            if self._listener is None:
                self._closed.wait(0.2)
                continue
            try:
                raw, peer = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                # The other side gave up in the queue, or no file is free just now: wait a moment and go on.
                failures += 1
                self._closed.wait(0.2)
                continue
            failures = 0
            with self._lock:
                admitted = self._unproven[peer[0]] < MAX_CHECKING_EACH and self._checking.acquire(blocking=False)
                if admitted:
                    self._unproven[peer[0]] += 1
            if not admitted:
                _close(raw)
                continue
            try:
                threading.Thread(target=self._check, args=(raw, peer), daemon=True).start()
            except RuntimeError:  # no thread to be had just now
                self._proven(peer[0])
                _close(raw)
        if self._listener is not None:
            _close(self._listener)

    def _proven(self, address):
        """The check of one connection from ``address`` is over."""
        with self._lock:
            self._unproven[address] -= 1
            if not self._unproven[address]:
                del self._unproven[address]
        self._checking.release()

    def _track(self, sock):
        with self._lock:
            if self._closed.is_set():
                _close(sock)
                raise OSError('Closed')
            self._open.add(sock)

    def _forget(self, *socks):
        with self._lock:
            self._open.difference_update(socks)

    def _check(self, raw, peer):
        checking = True
        handed_over = False
        conn = None
        try:
            self._track(raw)
            local = raw.getsockname()[0]
            through = self.any_private_ipv4 and self._away and through_tailnet(local, peer[0])
            if self.any_private_ipv4 and not through:
                # Check both the local destination and the remote source before TLS.
                for address in (local, peer[0]):
                    if ':' in _address(address):
                        raise ValueError('Private IPv4 required')
            raw.settimeout(HANDSHAKE_SECONDS)
            conn = self._context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
            self._forget(raw)
            self._track(conn)
            conn.settimeout(HANDSHAKE_SECONDS)
            conn.do_handshake()
            certificate = conn.getpeercert(binary_form=True)
            if not certificate or not hmac.compare_digest(hashlib.sha256(certificate).digest(), self._pin):
                raise ValueError('Peer certificate pin does not match')
            self._proven(peer[0])
            checking = False
            route = (local, peer[0]) if through else None
            handed = conn
            protocol = conn.selected_alpn_protocol()
            if protocol == SYNC_ALPN:
                handed_over, conn = True, None
                self._offer(handed, route)
            elif protocol == PHOTO_ALPN and self._photos is not None and self._talking.acquire(blocking=False):
                try:
                    self._photos(conn, self._pin)
                finally:
                    self._talking.release()
            elif protocol == WAIT_ALPN and self._park_waiting:
                handed_over, conn = True, None
                self._park(handed)
        except Exception:  # noqa: BLE001 - a stranger or a broken line: closed without a word
            pass
        finally:
            if checking:
                self._proven(peer[0])
            if conn is not None:
                self._forget(conn)
                _close(conn)
            if not handed_over:
                self._forget(raw)
                _close(raw)

    def _offer(self, conn, route):
        with self._handover:
            if self._offered is not None:
                self._open.discard(self._offered[0])
                _close(self._offered[0])
            self._offered = mine = (conn, route)
            self._handover.notify_all()
            deadline = time.monotonic() + HOLD_SECONDS
            while self._offered is mine and not self._closed.is_set() and time.monotonic() < deadline:
                self._handover.wait(0.2)
            if self._offered is mine:
                self._offered = None
                self._open.discard(conn)
                _close(conn)

    def take_sync(self, timeout, cancelled):
        """A checked sync connection and its route, else None after ``timeout``. The caller owns it from then on; a
        session that was stopped meanwhile takes nothing, so the connection stays for the next one."""
        with self._handover:
            if self._offered is None:
                self._handover.wait(timeout)
            if self._offered is None or cancelled.is_set():
                return None
            offered, self._offered = self._offered, None
            self._open.discard(offered[0])
            self._handover.notify_all()
            return offered

    def _park(self, conn):
        """Keeps one waiting connection of the PC; a newer one replaces it."""
        with self._handover:
            if self._closed.is_set():
                _close(conn)
                return
            if self._parked is not None:
                self._open.discard(self._parked)
                _close(self._parked)
            self._parked = conn

    def take_parked(self):
        """The PC's waiting connection, if one is here. The caller owns it from then on."""
        with self._lock:
            conn, self._parked = self._parked, None
            self._open.discard(conn)
            return conn

    def close(self):
        self._closed.set()
        with self._handover:
            self._offered = None
            self._parked = None
            sockets = list(self._open)
            self._open.clear()
            self._handover.notify_all()
        for sock in sockets:
            _close(sock)
        self._thread.join(timeout=2)
