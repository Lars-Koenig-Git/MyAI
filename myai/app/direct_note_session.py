"""Explicit, one-shot direct note preview between two ephemeral identities.

The caller authenticates the local account and obtains its snapshot first. Both
users independently compare the SHA-256 certificate fingerprints before passing
one another's public certificate to start_listener/start_connect. No trust or
notes are saved here. Both the comparison and transfer use this transport.
"""

import copy
import datetime
import errno
import hashlib
import ipaddress
import hmac
import itertools
import os
import socket
import ssl
import tempfile
import threading
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from myai.app import tailnet
from myai.app.direct_note_preview import _identifier, _validate_snapshot, exchange
from myai.app.network import network_access

_ALLOWED = tuple(
    ipaddress.ip_network(n)
    for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', 'fc00::/7', '::1/128')
)
SYNC_VERSION = 50
SYNC_ALPN = f'myai-sync/{SYNC_VERSION}'
# A paired device may take this long for all its records, and this long without a word (it may be storing a year of data).
TRANSFER_SECONDS = 15 * 60
SILENT_SECONDS = 3 * 60


def _address(value):
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        raise ValueError('A private IP address is required') from None
    if not any(addr.version == network.version and addr in network for network in _ALLOWED):
        raise ValueError('A private IP address is required')
    return str(addr)


def _peer(pem, fingerprint):
    if not isinstance(pem, str) or len(pem) > 16384 or not isinstance(fingerprint, str):
        raise ValueError('Peer certificate and fingerprint required')
    try:
        cert = x509.load_pem_x509_certificate(pem.encode('ascii'))
        expected = bytes.fromhex(fingerprint.replace(':', '').replace(' ', ''))
    except (ValueError, UnicodeEncodeError):
        raise ValueError('Invalid peer certificate or fingerprint') from None
    actual = cert.fingerprint(hashes.SHA256())
    import hmac

    if len(expected) != 32 or not hmac.compare_digest(actual, expected):
        raise ValueError('Peer fingerprint does not match certificate')
    return actual, cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def _identity(*, persistent=False):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'MyAI preview session')])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + (datetime.timedelta(days=3650) if persistent else datetime.timedelta(minutes=10)))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM).decode('ascii'),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        cert.fingerprint(hashes.SHA256()).hex(),
    )


def through_tailnet(local, remote):
    """Whether a connection came in through Tailscale: the other end is in the range and it was addressed to this
    device's Tailscale address, so not to the 100.64 address a mobile provider gave it. The interface it came in on is
    not checked."""
    return tailnet.address(remote) is not None and local == tailnet.own_address()


def tls_context(certificate, key, peer_certificate, *, server, protocols=None):
    """Mutual TLS in which the peer has to show exactly the paired certificate (the pin is checked after it)."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if not server:
        context.check_hostname = False  # Exact independently confirmed certificate pin is used.
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=peer_certificate)
    if protocols:
        context.set_alpn_protocols(protocols)
    # Python's SSL API accepts certificate chains only through files. The
    # private temporary directory is removed immediately after load_cert_chain.
    with tempfile.TemporaryDirectory(prefix='myai-preview-') as directory:
        cert_path, key_path = Path(directory) / 'cert.pem', Path(directory) / 'key.pem'
        cert_path.write_text(certificate, encoding='ascii')
        key_path.write_bytes(key)
        key_path.chmod(0o600)
        context.load_cert_chain(str(cert_path), str(key_path))
    return context


def persistent_identity():
    certificate, key, fingerprint = _identity(persistent=True)
    return certificate, key, bytes.fromhex(fingerprint)


class PreviewSession:
    """One account, one explicit connection, one preview, then close.

    Create one instance per device. Display ``offer`` and compare fingerprints
    independently; supply the other side's certificate *and* confirmed fingerprint
    when starting. Status contains only state/error or ID classifications. The
    owner and snapshot cannot be replaced after construction. Cancel with stop().
    """

    def __init__(self, *, owner, notes=None, synchronize=None, identity=None, authorize=None, ready_timeout=120):
        if not _identifier(owner):
            raise ValueError('Invalid owner')
        if (notes is None) == (synchronize is None):
            raise ValueError('Choose one transfer mode')
        if notes is not None:
            _validate_snapshot(notes)
            self._payload = dict(notes)
        else:
            self._payload = None
        self._synchronize = synchronize
        self.transfers_records = synchronize is not None
        if authorize is not None and not callable(authorize):
            raise ValueError('Invalid authorization callback')
        if type(ready_timeout) not in (int, float) or not 0 < ready_timeout <= 300:
            raise ValueError('Invalid ready duration')
        self._authorize = authorize
        self._owner = owner
        if identity is None:
            self._certificate, self._key, self._fingerprint = _identity()
        else:
            self._certificate, self._key, pin = identity
            self._fingerprint = pin.hex()
        self._peer_certificate = None
        self._endpoint = None
        self._lock = threading.Lock()
        self._state = 'ready'
        self._result = None
        self._listener = None
        self._discoverable_listener = False
        self._tailnet_listener = False
        self._reached = False
        self._route = None
        self._connection = None
        self._thread = None
        self._timer = None
        self._cancelled = threading.Event()
        self._start_timer(time.monotonic() + ready_timeout)

    @property
    def endpoint(self):
        with self._lock:
            return self._endpoint

    @property
    def discoverable_listener(self):
        with self._lock:
            return self._state == 'listening' and self._discoverable_listener

    @property
    def reached(self):
        """Whether the pinned device answered: a failure after that is not one of the network."""
        with self._lock:
            return self._reached

    @property
    def tailnet_route(self):
        """(own, its) address when the pinned device came to this one through Tailscale, else None."""
        with self._lock:
            return self._route if self._reached else None

    @property
    def offer(self):
        return {'certificate': self._certificate, 'fingerprint': self._fingerprint}

    def status(self, *, include_result=True):
        with self._lock:
            result = copy.deepcopy(self._result) if include_result else None
            return {'state': self._state, 'result': result}

    def _context(self, peer_certificate, server):
        protocols = [SYNC_ALPN] if self.transfers_records else None
        return tls_context(self._certificate, self._key, peer_certificate, server=server, protocols=protocols)

    def _prepare(self, peer_certificate, fingerprint, timeout, server):
        if type(timeout) not in (int, float) or not 0 < timeout <= 300:
            raise ValueError('Invalid session duration')
        pin, peer_certificate = _peer(peer_certificate, fingerprint)
        with self._lock:
            if self._state != 'ready':
                raise ValueError('Session already started or closed')
            context = self._context(peer_certificate, server)
            self._peer_certificate = peer_certificate
            self._timer.cancel()
            self._state = 'starting'
        return pin, context, time.monotonic() + timeout

    def _start_timer(self, deadline):
        self._timer = threading.Timer(max(0, deadline - time.monotonic()), self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        with self._lock:
            if self._state in ('complete', 'finishing', 'failed', 'stopped', 'expired'):
                return
            self._state = 'expired'
        self.stop()

    def _expire_review(self):
        with self._lock:
            if self._state == 'complete':
                self._state = 'expired'
                self._result = None

    def start_listener(
        self, *, host, port, peer_certificate, peer_fingerprint, timeout=120, any_private_ipv4=False, away=False
    ):
        """``away``: also answer a paired device that comes through this device's Tailscale address."""
        host = _address(host)
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError('Invalid port')
        if type(any_private_ipv4) is not bool or (any_private_ipv4 and ':' in host):
            raise ValueError('Automatic listener requires a private IPv4 address')
        pin, context, deadline = self._prepare(peer_certificate, peer_fingerprint, timeout, True)
        listener = socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == 'posix':
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(('0.0.0.0' if any_private_ipv4 else host, port))
            except OSError as exc:
                if not any_private_ipv4 or (exc.errno != errno.EADDRINUSE and getattr(exc, 'winerror', None) != 10048):
                    raise
                # Keep an existing address-specific connection on a port that
                # cannot be shared with another interface on this machine.
                listener.bind((host, port))
            listener.listen(1)
            listener.settimeout(min(0.2, timeout))
            address = listener.getsockname()
            with self._lock:
                if self._cancelled.is_set():
                    raise ValueError('Session stopped')
                self._listener = listener
                self._endpoint = (host, address[1])
                self._discoverable_listener = any_private_ipv4 and address[0] == '0.0.0.0'
                self._tailnet_listener = away
                self._state = 'listening'
            self._thread = threading.Thread(
                target=self._serve, args=(listener, context, pin, deadline, any_private_ipv4), daemon=True
            )
            self._start_timer(deadline)
            self._thread.start()
            return {'host': host, 'port': address[1]}
        except Exception:
            listener.close()
            self.stop()
            raise

    def start_on_port(self, port, *, peer_certificate, peer_fingerprint, timeout=120):
        """Wait for the paired device on the port that stays open (device_port.SharedPort): one sync connection."""
        pin, _, deadline = self._prepare(peer_certificate, peer_fingerprint, timeout, True)
        with self._lock:
            if self._cancelled.is_set():
                raise ValueError('Session stopped')
            self._endpoint = (port.host, port.port)
            self._discoverable_listener = port.everywhere
            self._state = 'listening'
        self._thread = threading.Thread(target=self._serve_port, args=(port, pin, deadline), daemon=True)
        self._start_timer(deadline)
        self._thread.start()

    def _serve_port(self, port, pin, deadline):
        try:
            while not self._cancelled.is_set():
                self._remaining(deadline)
                taken = port.take_sync(0.2, self._cancelled)
                if taken is None:
                    continue
                conn, route = taken
                self._register(conn)
                with self._lock:
                    self._route = route
                    self._reached = True
                self._transfer(conn, pin, deadline, True)
                return
        except Exception as exc:
            self._failed(exc, deadline)
        finally:
            self._finish()

    def start_connect(self, *, host, port, peer_certificate, peer_fingerprint, timeout=120, discover=None, away=None):
        """``away``: the (address, port) of the paired device in Tailscale, the only one allowed outside the home
        network."""
        if away is not None and tailnet.address(away[0]) != away[0]:
            raise ValueError('A Tailscale address is required')
        if (host, port) != away:
            host = _address(host)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Invalid port')
        if discover is not None and not callable(discover):
            raise ValueError('Invalid discovery callback')
        pin, context, deadline = self._prepare(peer_certificate, peer_fingerprint, timeout, False)
        with self._lock:
            if self._cancelled.is_set():
                raise ValueError('Session stopped')
            self._endpoint = (host, port)
            self._state = 'connecting'
        self._thread = threading.Thread(
            target=self._connect, args=(host, port, context, pin, deadline, discover, away), daemon=True
        )
        self._start_timer(deadline)
        self._thread.start()

    def _register(self, conn):
        with self._lock:
            if self._cancelled.is_set():
                conn.close()
                raise OSError('Cancelled')
            self._connection = conn

    @staticmethod
    def _remaining(deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Expired')
        return remaining

    def _run_tls(self, raw, context, pin, deadline, server, authenticated=None, application_deadline=None):
        self._register(raw)
        raw.settimeout(self._remaining(deadline))
        conn = context.wrap_socket(raw, server_side=server, do_handshake_on_connect=False, server_hostname=None)
        self._register(conn)
        conn.settimeout(self._remaining(deadline))
        conn.do_handshake()
        if not hmac.compare_digest(hashlib.sha256(conn.getpeercert(binary_form=True)).digest(), pin):
            raise ssl.SSLError('Peer certificate pin does not match')
        with self._lock:
            self._reached = True
        self._transfer(conn, pin, deadline, server, authenticated, application_deadline)

    def _transfer(self, conn, pin, deadline, server, authenticated=None, application_deadline=None):
        negotiated_alpn = conn.selected_alpn_protocol()
        if self.transfers_records:
            if negotiated_alpn != SYNC_ALPN:
                raise ValueError('Unsupported negotiated sync protocol')
        else:
            if negotiated_alpn is not None:
                raise ValueError('Protocol negotiation is not valid for note comparison')

        def check_access():
            if self._cancelled.is_set() or (self._authorize is not None and self._authorize() is not True):
                raise PermissionError('Profile authorization expired')

        if authenticated is not None:
            authenticated()
        if self.transfers_records:
            # The time to find each other is over; a year of data needs its own, and a silent device ends it early.
            deadline = time.monotonic() + TRANSFER_SECONDS
            with self._lock:
                self._timer.cancel()
                if not self._cancelled.is_set():
                    self._start_timer(deadline)
        elif application_deadline is not None:
            deadline = application_deadline
        check_access()
        remaining = self._remaining(deadline)
        conn.settimeout(min(SILENT_SECONDS, remaining) if self.transfers_records else remaining)
        if self.transfers_records:
            result = self._synchronize(
                conn,
                peer_fingerprint=pin,
                certificate=self._peer_certificate,
                endpoint=self._endpoint,
                initiator=not server,
                check_access=check_access,
                protocol_version=SYNC_VERSION,
            )
        else:
            result = exchange(
                conn, peer_fingerprint=pin, local=self._payload, initiator=not server, check_access=check_access
            )
        with self._lock:
            if not self._cancelled.is_set():
                self._result = result
                self._state = 'finishing'

    def _close_attempt(self):
        with self._lock:
            conn, self._connection = self._connection, None
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def _through_tailnet(self, local, remote):
        return self._tailnet_listener and through_tailnet(local, remote)

    def _serve(self, listener, context, pin, deadline, any_private_ipv4=False):
        try:
            for _ in range(16 if any_private_ipv4 else 1):
                while not self._cancelled.is_set():
                    self._remaining(deadline)
                    try:
                        raw, peer = listener.accept()
                        break
                    except socket.timeout:
                        continue
                else:
                    return
                started = False

                def authenticated():
                    nonlocal started
                    started = True

                try:
                    local = raw.getsockname()[0]
                    through = any_private_ipv4 and self._through_tailnet(local, peer[0])
                    with self._lock:
                        self._route = (local, peer[0]) if through else None
                    if any_private_ipv4 and not through:
                        # Check both the local destination and the remote source before TLS.
                        for address in (local, peer[0]):
                            if ':' in _address(address):
                                raise ValueError('Private IPv4 required')
                    self._run_tls(
                        raw,
                        context,
                        pin,
                        min(deadline, time.monotonic() + 4) if any_private_ipv4 else deadline,
                        True,
                        authenticated,
                        application_deadline=deadline,
                    )
                    return
                except Exception:
                    raw.close()
                    self._close_attempt()
                    if started or not any_private_ipv4 or self._cancelled.is_set():
                        raise
            raise OSError('Too many connection attempts')
        except Exception as exc:
            self._failed(exc, deadline)
        finally:
            self._finish()

    def _connect(self, host, port, context, pin, deadline, discover=None, away=None):
        try:
            candidates = iter(())
            seen = set()
            candidate = (host, port)
            for attempt in range(16 if discover is not None else 1):
                if attempt:
                    if attempt == 1:
                        candidates = iter(itertools.islice(discover(), 16))
                    # Bound even invalid or duplicate callback results.
                    candidate = None
                    for item in itertools.islice(candidates, 16):
                        try:
                            candidate_host, candidate_port = item
                            if (candidate_host, candidate_port) != away:
                                candidate_host = _address(candidate_host)
                            if (
                                ':' in candidate_host
                                or type(candidate_port) is not int
                                or not 1 <= candidate_port <= 65535
                            ):
                                continue
                            if (candidate_host, candidate_port) in seen:
                                continue
                            candidate = (candidate_host, candidate_port)
                            break
                        except (TypeError, ValueError):
                            continue
                    if candidate is None:
                        raise OSError('No more discovery candidates')
                host, port = candidate
                seen.add(candidate)
                with self._lock:
                    self._endpoint = candidate
                started = False

                def authenticated():
                    nonlocal started
                    started = True

                raw = socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET, socket.SOCK_STREAM)
                try:
                    self._register(raw)
                    attempt_deadline = min(deadline, time.monotonic() + 4) if discover is not None else deadline
                    raw.settimeout(self._remaining(attempt_deadline))
                    destination = f'[{host}]' if ':' in host else host
                    with network_access(f'https://{destination}:{port}'):
                        raw.connect((host, port))
                    self._run_tls(
                        raw, context, pin, attempt_deadline, False, authenticated, application_deadline=deadline
                    )
                    return
                except (OSError, ssl.SSLError):
                    raw.close()
                    self._close_attempt()
                    if started or discover is None or self._cancelled.is_set():
                        raise
            raise OSError('Too many connection attempts')
        except Exception as exc:
            self._failed(exc, deadline)
        finally:
            self._finish()

    def _failed(self, exc, deadline):
        with self._lock:
            if not self._cancelled.is_set():
                self._state = 'expired' if isinstance(exc, TimeoutError) or time.monotonic() >= deadline else 'failed'

    def _finish(self):
        with self._lock:
            listener, conn = self._listener, self._connection
            self._listener = self._connection = None
            self._key = None
            self._payload = None
            self._authorize = None
        if self._timer is not None:
            self._timer.cancel()
        for sock in (conn, listener):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        with self._lock:
            if self._state == 'finishing':
                self._state = 'complete'
                if self.transfers_records:
                    self._timer = threading.Timer(180, self._expire_review)
                    self._timer.daemon = True
                    self._timer.start()

    def stop(self):
        self._cancelled.set()
        if self._timer is not None:
            self._timer.cancel()
        with self._lock:
            if self._state not in ('expired', 'failed'):
                self._state = 'stopped'
            self._result = None
            sockets = (self._connection, self._listener)
            if self._thread is None:
                self._key = None
                self._payload = None
                self._authorize = None
        for sock in sockets:
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
