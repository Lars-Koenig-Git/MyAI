"""Pair-specific IPv4 LAN discovery for already paired MyAI devices.

Discovery HMAC tags only route candidate paired peers. They do not establish
identity or grant connection authority; callers must use pinned mutual TLS.
"""

import hashlib
import hmac
import ipaddress
import logging
import secrets
import socket
import struct
import threading
import time

from myai.app.network import DISCOVERY_PORT, discovery_route_source, send_discovery_packet

_LOG = logging.getLogger(__name__)
_MAGIC = b"MYAD"
_VERSION = 1
_QUERY = 1
_RESPONSE = 2
_NONCE_BYTES = 16
_TAG_BYTES = 32
_QUERY_SIZE = 4 + 2 + _NONCE_BYTES + _TAG_BYTES
_RESPONSE_SIZE = _QUERY_SIZE + 2
_ALLOWED_V4 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
    )
)
_KEY_DOMAIN = b"myai-local-discovery-pair-key-v1\0"
_QUERY_DOMAIN = b"myai-local-discovery-query-v1\0"
_RESPONSE_DOMAIN = b"myai-local-discovery-response-v1\0"
MAX_DISCOVERY_ROUTES = 64
_MAX_CANDIDATES = 16
_INITIAL_DISCOVERY_PORT = DISCOVERY_PORT


def _pin_bytes(value):
    if isinstance(value, bytes):
        pin = value
    elif isinstance(value, str):
        if len(value) != 64:
            raise ValueError("certificate pin must be a SHA-256 hex digest")
        try:
            pin = bytes.fromhex(value)
        except ValueError:
            raise ValueError("certificate pin must be a SHA-256 hex digest") from None
    else:
        raise ValueError("certificate pin must be bytes or hexadecimal text")
    if len(pin) != 32:
        raise ValueError("certificate pin must be exactly 32 bytes")
    return pin


def _pair_key(local_pin, peer_pin):
    pair = b"".join(sorted((_pin_bytes(local_pin), _pin_bytes(peer_pin))))
    return hashlib.sha256(_KEY_DOMAIN + pair).digest()


def _private_ipv4(value):
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except (AttributeError, ValueError):
        return None
    if address.version != 4 or not any(address in network for network in _ALLOWED_V4):
        return None
    return str(address)


def _header(kind):
    return _MAGIC + bytes((_VERSION, kind))


def _validate_port(port):
    return type(port) is int and 1 <= port <= 65535


def _query_tag(key, nonce):
    return hmac.new(key, _QUERY_DOMAIN + nonce, hashlib.sha256).digest()


def _response_tag(key, nonce, port_bytes):
    return hmac.new(key, _RESPONSE_DOMAIN + nonce + port_bytes, hashlib.sha256).digest()


def _make_query(local_pin, peer_pin, nonce):
    key = _pair_key(local_pin, peer_pin)
    return _header(_QUERY) + nonce + _query_tag(key, nonce)


def _answer_query(packet, local_pin, peer_pin, tcp_port, source_ip):
    if (
        _private_ipv4(source_ip) is None
        or not isinstance(packet, bytes)
        or len(packet) != _QUERY_SIZE
        or packet[:6] != _header(_QUERY)
        or not _validate_port(tcp_port)
    ):
        return None
    nonce = packet[6 : 6 + _NONCE_BYTES]
    key = _pair_key(local_pin, peer_pin)
    if not hmac.compare_digest(packet[6 + _NONCE_BYTES :], _query_tag(key, nonce)):
        return None
    port_bytes = struct.pack("!H", tcp_port)
    return _header(_RESPONSE) + nonce + port_bytes + _response_tag(key, nonce, port_bytes)


def _parse_response(packet, local_pin, peer_pin, nonce, source_ip):
    source = _private_ipv4(source_ip)
    if (
        source is None
        or not isinstance(packet, bytes)
        or len(packet) != _RESPONSE_SIZE
        or packet[:6] != _header(_RESPONSE)
        or not isinstance(nonce, bytes)
        or len(nonce) != _NONCE_BYTES
    ):
        return None
    response_nonce = packet[6 : 6 + _NONCE_BYTES]
    if not hmac.compare_digest(response_nonce, nonce):
        return None
    port_start = 6 + _NONCE_BYTES
    port_bytes = packet[port_start : port_start + 2]
    port = struct.unpack("!H", port_bytes)[0]
    if not _validate_port(port):
        return None
    key = _pair_key(local_pin, peer_pin)
    if not hmac.compare_digest(packet[port_start + 2 :], _response_tag(key, nonce, port_bytes)):
        return None
    return source, port


def _private_destination(value):
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError):
        return None
    if address.version != 4 or address == ipaddress.ip_address("255.255.255.255"):
        return None
    return str(address) if any(address in network for network in _ALLOWED_V4) else None


def _discovery_destination(value):
    if value == "255.255.255.255":
        return value
    result = _private_destination(value)
    if result is None:
        raise ValueError("Discovery broadcast must be private IPv4")
    return result


def _send_from_private_source(packet, destination):
    source = discovery_route_source(destination[0])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((source, 0))
        return send_discovery_packet(sock, packet, destination)


def discover_once(local_pin, peer_pin, *, udp_port=DISCOVERY_PORT, timeout=1.25, broadcast_address="255.255.255.255"):
    """Send one pair-specific IPv4 query and return unique (source IP, TCP port) replies."""
    local_pin = _pin_bytes(local_pin)
    peer_pin = _pin_bytes(peer_pin)
    if udp_port == _INITIAL_DISCOVERY_PORT and DISCOVERY_PORT != _INITIAL_DISCOVERY_PORT:
        udp_port = DISCOVERY_PORT
    if type(udp_port) is not int or udp_port != DISCOVERY_PORT:
        raise ValueError("Discovery uses its fixed UDP port")
    if type(timeout) not in (int, float) or not 0 < timeout <= 10:
        raise ValueError("Discovery timeout must be greater than zero and at most 10 seconds")
    destination = _discovery_destination(broadcast_address)
    nonce = secrets.token_bytes(_NONCE_BYTES)
    packet = _make_query(local_pin, peer_pin, nonce)
    found = set()
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((discovery_route_source(destination), 0))
        sock.settimeout(timeout)
        send_discovery_packet(sock, packet, (destination, DISCOVERY_PORT))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                response, source = sock.recvfrom(_RESPONSE_SIZE + 1)
            except socket.timeout:
                break
            except ConnectionResetError as exc:
                # Winsock reports an ICMP port-unreachable reply on the UDP socket.
                # Another device may still answer before the deadline.
                if getattr(exc, 'winerror', None) != 10054:
                    raise
                continue
            endpoint = _parse_response(response, local_pin, peer_pin, nonce, source[0])
            if endpoint is not None:
                found.add(endpoint)
                if len(found) >= _MAX_CANDIDATES:
                    break
    return tuple(sorted(found))


def _normalize_routes(routes):
    if not isinstance(routes, tuple) or len(routes) > MAX_DISCOVERY_ROUTES:
        raise ValueError("Discovery routes must be a bounded tuple")
    normalized = set()
    for route in routes:
        if not isinstance(route, tuple) or len(route) != 3:
            raise ValueError("Invalid discovery route")
        local_pin = _pin_bytes(route[0])
        peer_pin = _pin_bytes(route[1])
        tcp_port = route[2]
        if not _validate_port(tcp_port):
            raise ValueError("Invalid discovery TCP port")
        normalized.add((local_pin, peer_pin, tcp_port))
    if len(normalized) > MAX_DISCOVERY_ROUTES:
        raise ValueError("Too many discovery routes")
    return tuple(sorted(normalized))


class DiscoveryResponder:
    """One shared, short-timeout listener for active paired IPv4 sync routes."""

    def __init__(self, port=DISCOVERY_PORT, host="0.0.0.0"):
        if port == _INITIAL_DISCOVERY_PORT and DISCOVERY_PORT != _INITIAL_DISCOVERY_PORT:
            port = DISCOVERY_PORT
        if type(port) is not int or port != DISCOVERY_PORT:
            raise ValueError("Discovery responder uses its fixed UDP port")
        if host != "0.0.0.0" and _private_ipv4(host) is None:
            raise ValueError("Discovery responder host must be private IPv4")
        self.port = port
        self.host = host
        self._lock = threading.Lock()
        self._routes = ()
        self._changed = threading.Event()
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="myai-device-discovery", daemon=True)
        self._thread.start()

    def update(self, routes):
        """Atomically replace the active listener routes; empty routes go silent."""
        normalized = _normalize_routes(routes)
        with self._lock:
            if self._stopped.is_set():
                raise RuntimeError("Discovery responder is closed")
            self._routes = normalized
            self._changed.set()

    def _route_snapshot(self):
        with self._lock:
            return self._routes

    def _run(self):
        sock = None
        last_error_report = 0.0
        while not self._stopped.is_set():
            routes = self._route_snapshot()
            if not routes:
                if sock is not None:
                    sock.close()
                    sock = None
                    self._ready.clear()
                self._changed.wait(0.2)
                self._changed.clear()
                continue
            if sock is None:
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind((self.host, self.port))
                    sock.settimeout(0.2)
                    self._ready.set()
                except OSError:
                    if sock is not None:
                        sock.close()
                        sock = None
                    now = time.monotonic()
                    if now - last_error_report >= 30:
                        _LOG.warning("Local device discovery listener unavailable")
                        last_error_report = now
                    self._stopped.wait(1.0)
                    continue
            try:
                packet, source = sock.recvfrom(_QUERY_SIZE + 1)
            except socket.timeout:
                continue
            except OSError:
                if self._stopped.is_set():
                    break
                sock.close()
                sock = None
                self._ready.clear()
                continue
            routes = self._route_snapshot()
            if not routes:
                continue
            source_ip = _private_ipv4(source[0])
            if source_ip is None:
                continue
            for local_pin, peer_pin, tcp_port in routes:
                response = _answer_query(packet, local_pin, peer_pin, tcp_port, source_ip)
                if response is not None:
                    try:
                        _send_from_private_source(response, (source_ip, source[1]))
                    except (OSError, PermissionError):
                        pass
                    break
        if sock is not None:
            sock.close()
            self._ready.clear()

    def close(self):
        self._stopped.set()
        self._changed.set()
        self._thread.join(timeout=2)
