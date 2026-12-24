"""Short-lived outbound access for an explicitly authorised model transport.

This is a trusted-code guard, not an operating-system sandbox. The HTTP caller
must also disable redirects/proxies and bind the request to its approved URL.
"""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import ipaddress
import os
import socket
from urllib.parse import urlsplit


@dataclass
class _Access:
    host: str
    port: int
    addresses: set[str] = field(default_factory=set)
    active: bool = True


_access: ContextVar[_Access | None] = ContextVar("myai_network_access", default=None)
_discovery_send: ContextVar[tuple | None] = ContextVar("myai_discovery_send", default=None)
_discovery_route_probe: ContextVar[tuple | None] = ContextVar("myai_discovery_route_probe", default=None)

DISCOVERY_PORT = 45827
_DISCOVERY_QUERY_PREFIX = b"MYAD\x01\x01"
_DISCOVERY_RESPONSE_PREFIX = b"MYAD\x01\x02"
_DISCOVERY_QUERY_SIZE = 54
_DISCOVERY_RESPONSE_SIZE = 56
# U7: a new device asks "is there a MyAI here?" before its owner signs in (account_join).
# Only the browser check moves the port, so check runs side by side never answer each other.
_JOIN_PORT_ENV = os.environ.get("MYAI_JOIN_DISCOVERY_PORT", "")
JOIN_DISCOVERY_PORT = (
    int(_JOIN_PORT_ENV) if _JOIN_PORT_ENV.isdigit() and 1024 <= int(_JOIN_PORT_ENV) <= 65535 else 45828
)
_JOIN_QUERY_PREFIX = b"MYAJ\x01\x01"
_JOIN_RESPONSE_PREFIX = b"MYAJ\x01\x02"
_JOIN_QUERY_SIZE = 22
_JOIN_RESPONSE_SIZE = 33
_DISCOVERY_V4 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
    )
)


def _discovery_private_ipv4(value):
    try:
        address = ipaddress.ip_address(value)
    except (TypeError, ValueError):
        return None
    if address.version != 4 or not any(address in network for network in _DISCOVERY_V4):
        return None
    return str(address)


def discovery_route_source(destination):
    """Select a private IPv4 source with a payload-free, exact UDP route probe."""
    target = destination if destination == '255.255.255.255' else _discovery_private_ipv4(destination)
    if target is None:
        raise ValueError("Discovery route probes require private IPv4")
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    token = _discovery_route_probe.set((probe, (target, DISCOVERY_PORT)))
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        probe.connect((target, DISCOVERY_PORT))
        source = _discovery_private_ipv4(probe.getsockname()[0])
        if source is None or (target == '255.255.255.255' and source.startswith('127.')):
            raise PermissionError("No private IPv4 source route for MyAI discovery")
        return source
    except OSError as exc:
        raise OSError("No usable private IPv4 route for MyAI discovery") from exc
    finally:
        _discovery_route_probe.reset(token)
        probe.close()


def _discovery_packet_kind(packet):
    """('query', its UDP port) or ('response', None) for a bounded MyAI packet, else None."""
    if not isinstance(packet, bytes):
        return None
    if len(packet) == _DISCOVERY_QUERY_SIZE and packet.startswith(_DISCOVERY_QUERY_PREFIX):
        return 'query', DISCOVERY_PORT
    if len(packet) == _JOIN_QUERY_SIZE and packet.startswith(_JOIN_QUERY_PREFIX):
        return 'query', JOIN_DISCOVERY_PORT
    if (len(packet) == _DISCOVERY_RESPONSE_SIZE and packet.startswith(_DISCOVERY_RESPONSE_PREFIX)) or (
        len(packet) == _JOIN_RESPONSE_SIZE and packet.startswith(_JOIN_RESPONSE_PREFIX)
    ):
        return 'response', None
    return None


def send_discovery_packet(sock, packet, destination):
    """Send one bounded MyAI discovery packet under exact socket/destination authority."""
    if (
        not isinstance(sock, socket.socket)
        or sock.family != socket.AF_INET
        or sock.type & 0xF != socket.SOCK_DGRAM
        or _discovery_packet_kind(packet) is None
    ):
        raise PermissionError("Only bounded MyAI IPv4 discovery packets may be sent")
    if not isinstance(destination, tuple) or len(destination) < 2:
        raise PermissionError("Invalid MyAI discovery destination")
    host, port = destination[:2]
    if type(port) is not int or not 1 <= port <= 65535:
        raise PermissionError("Invalid MyAI discovery destination")
    try:
        host = str(ipaddress.ip_address(host))
    except (TypeError, ValueError):
        raise PermissionError("MyAI discovery requires an IPv4 destination") from None
    if ipaddress.ip_address(host).version != 4:
        raise PermissionError("MyAI discovery requires an IPv4 destination")
    broadcast = host == "255.255.255.255"
    if host != "255.255.255.255" and _discovery_private_ipv4(host) is None:
        raise PermissionError("MyAI discovery destination must be private IPv4")
    kind, query_port = _discovery_packet_kind(packet)
    if kind == 'query' and port != query_port or kind == 'response' and broadcast:
        raise PermissionError("MyAI discovery packet does not match its destination")
    try:
        local_host = sock.getsockname()[0]
    except OSError:
        raise PermissionError("MyAI discovery socket is not ready") from None
    if _discovery_private_ipv4(local_host) is None:
        raise PermissionError("MyAI discovery source must be private IPv4")
    authorized = (sock, (host, port))
    token = _discovery_send.set(authorized)
    try:
        return sock.sendto(packet, (host, port))
    finally:
        _discovery_send.reset(token)


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """Carry the short-lived authority through asyncio's DNS worker thread."""

    def submit(self, fn, /, *args, **kwargs):
        context = copy_context()
        return super().submit(context.run, fn, *args, **kwargs)


def _address(value):
    return str(ipaddress.ip_address(value.split("%", 1)[0]))


def audit_network(event, args):
    if event == "socket.sendto":
        authorized = _discovery_send.get()
        if authorized is not None and len(args) >= 2:
            sock, destination = authorized
            if args[0] is sock:
                try:
                    address = (str(ipaddress.ip_address(args[1][0])), args[1][1])
                except (TypeError, ValueError, IndexError):
                    address = None
                if address == destination:
                    return
        raise PermissionError("UDP ist nur für freigegebene MyAI-Geräteerkennung erlaubt")
    if event == "socket.connect":
        route_probe = _discovery_route_probe.get()
        if route_probe is not None and len(args) >= 2:
            probe, destination = route_probe
            if args[0] is probe and probe.family == socket.AF_INET and probe.type & 0xF == socket.SOCK_DGRAM:
                try:
                    address = (str(ipaddress.ip_address(args[1][0])), args[1][1])
                except (TypeError, ValueError, IndexError):
                    address = None
                if address == destination and (
                    address[0] == '255.255.255.255' or _discovery_private_ipv4(address[0]) is not None
                ):
                    return
        # Otherwise this is handled by the existing model-network authority below.
    access = _access.get()
    if access is None or not access.active:
        raise PermissionError("Netzwerkzugriff benötigt eine konkrete Modellfreigabe")
    if event == "socket.getaddrinfo":
        host, port = args[:2]
        if isinstance(host, bytes):
            host = host.decode("ascii")
        target = str(host).lower().rstrip('.')
        if (target != access.host and target not in access.addresses) or port != access.port:
            raise PermissionError("DNS-Ziel stimmt nicht mit der Modellfreigabe überein")
    elif event == "socket.connect":
        sock, destination = args[:2]
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            raise PermissionError("Nur der freigegebene Modelltransport ist erlaubt")
        try:
            allowed = destination[1] == access.port and _address(destination[0]) in access.addresses
        except (ValueError, TypeError, IndexError):
            allowed = False
        if not allowed:
            raise PermissionError("Verbindungsziel stimmt nicht mit der Modellfreigabe überein")
    else:
        raise PermissionError("Nicht freigegebener Netzwerktransport")


# Addresses that look global but carry an address of this device or home network inside (IPv4-compatible, NAT64).
_INWARD = tuple(ipaddress.ip_network(net) for net in ('::/96', '64:ff9b::/96', '64:ff9b:1::/48'))
RESOLVE_SECONDS = 10


def public_address(value):
    address = ipaddress.ip_address(value)
    return (
        address.is_global
        and not address.is_multicast
        and getattr(address, 'ipv4_mapped', None) is None
        and not any(address in net for net in _INWARD)
    )


def run_with_network(coroutine):
    """``asyncio.run`` for code that opens connections: the name look-up keeps the approval, as in the server."""

    async def main():
        asyncio.get_running_loop().set_default_executor(ContextThreadPoolExecutor(thread_name_prefix='myai-network'))
        return await coroutine

    return asyncio.run(main())


def _target(url, public_only):
    parsed = urlsplit(url)
    host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
    if not host or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise ValueError("Ungültiges Modellziel")
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        raise ValueError("Cloudmodelle benötigen HTTPS; HTTP ist nur lokal erlaubt")
    if public_only and (parsed.scheme != 'https' or parsed.port not in (None, 443)):
        raise ValueError('Webzugriff benötigt öffentliches HTTPS auf Port 443')
    return _Access(host=host, port=parsed.port or (443 if parsed.scheme == "https" else 80)), loopback


def _admit(access, results, loopback, public_only):
    for result in results:
        access.addresses.add(_address(result[4][0]))
    if not access.addresses:
        raise PermissionError("Modellziel konnte nicht aufgelöst werden")
    if loopback and any(not ipaddress.ip_address(address).is_loopback for address in access.addresses):
        raise PermissionError('Die lokale Adresse zeigt nicht ausschließlich auf dieses Gerät')
    if public_only and not all(public_address(address) for address in access.addresses):
        raise PermissionError('Private oder spezielle Netzwerkziele sind kein Webzugriff')


@contextmanager
def network_access(url: str, *, public_only: bool = False):
    access, loopback = _target(url, public_only)
    token = _access.set(access)
    try:
        results = socket.getaddrinfo(access.host, access.port, type=socket.SOCK_STREAM)
        _admit(access, results, loopback, public_only)
        yield access
    finally:
        access.active = False
        _access.reset(token)


@asynccontextmanager
async def resolved_network_access(url: str, *, public_only: bool = False):
    """``network_access`` inside an event loop: the look-up runs in a thread and has a time limit."""
    access, loopback = _target(url, public_only)
    token = _access.set(access)
    try:
        async with asyncio.timeout(RESOLVE_SECONDS):
            results = await asyncio.to_thread(socket.getaddrinfo, access.host, access.port, type=socket.SOCK_STREAM)
        _admit(access, results, loopback, public_only)
        yield access
    finally:
        access.active = False
        _access.reset(token)
