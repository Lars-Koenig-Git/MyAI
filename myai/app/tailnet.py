"""This device's own address in the person's Tailscale network, read from the system without an extra program.

The range 100.64.0.0/10 is also used by mobile network providers, so an address counts only on a Tailscale
interface. It only says where to try: who is there is decided by the pinned certificates (direct_note_session).
"""

import ipaddress
import os
import socket
import struct

_NETWORK = ipaddress.ip_network('100.64.0.0/10')


def address(value):
    """The IPv4 address in the Tailscale range, else None."""
    try:
        found = ipaddress.ip_address(value)
    except ValueError:
        return None
    return str(found) if found.version == 4 and found in _NETWORK else None


def own_address():
    """None while Tailscale is off or not installed."""
    try:
        candidates = _windows() if os.name == 'nt' else _posix()
        return next((found for value in candidates if (found := address(value))), None)
    except OSError:
        return None


def _names():
    if os.environ.get('MYAI_RUNTIME') == 'android':
        # Android shows every VPN as tun*, mobile networks under other names (rmnet, ccmni). Apps may not list
        # the interfaces, but may ask each by name.
        return [f'tun{number}' for number in range(8)]
    return [name for _, name in socket.if_nameindex() if name.startswith('tailscale')]


def _posix():
    import fcntl

    names = _names()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for name in names:
            request = struct.pack('256s', name.encode('ascii')[:15])
            try:
                flags = struct.unpack_from('H', fcntl.ioctl(sock.fileno(), 0x8913, request), 16)[0]  # SIOCGIFFLAGS
                packed = fcntl.ioctl(sock.fileno(), 0x8915, request)[20:24]  # SIOCGIFADDR
            except OSError:
                continue  # no such interface, or without an address
            if flags & 1:  # IFF_UP
                yield socket.inet_ntoa(packed)


def _windows():
    """The addresses of the running adapter named „Tailscale“ (GetAdaptersAddresses)."""
    import ctypes
    from ctypes import wintypes

    class SocketAddress(ctypes.Structure):
        _fields_ = [('sockaddr', ctypes.POINTER(ctypes.c_ubyte)), ('length', ctypes.c_int)]

    class Unicast(ctypes.Structure):
        pass

    Unicast._fields_ = [
        ('header', ctypes.c_ulonglong),
        ('next', ctypes.POINTER(Unicast)),
        ('address', SocketAddress),
    ]

    class Adapter(ctypes.Structure):
        pass

    # Only the leading fields of IP_ADAPTER_ADDRESSES; the rest of each entry is never read.
    Adapter._fields_ = [
        ('header', ctypes.c_ulonglong),
        ('next', ctypes.POINTER(Adapter)),
        ('name', ctypes.c_char_p),
        ('unicast', ctypes.POINTER(Unicast)),
        ('anycast', ctypes.c_void_p),
        ('multicast', ctypes.c_void_p),
        ('dns', ctypes.c_void_p),
        ('suffix', ctypes.c_wchar_p),
        ('description', ctypes.c_wchar_p),
        ('friendly', ctypes.c_wchar_p),
        ('physical', ctypes.c_ubyte * 8),
        ('physical_length', wintypes.ULONG),
        ('flags', wintypes.ULONG),
        ('mtu', wintypes.ULONG),
        ('type', wintypes.DWORD),
        ('status', ctypes.c_int),
    ]
    query = ctypes.windll.iphlpapi.GetAdaptersAddresses
    size = wintypes.ULONG(16 * 1024)
    for _ in range(3):
        buffer = ctypes.create_string_buffer(size.value)
        # AF_INET, without anycast, multicast and DNS server lists.
        result = query(2, 0x2 | 0x4 | 0x8, None, buffer, ctypes.byref(size))
        if result != 111:  # ERROR_BUFFER_OVERFLOW: size now holds what is needed
            break
    if result != 0:
        return
    entry = ctypes.cast(buffer, ctypes.POINTER(Adapter))
    while entry:
        adapter = entry.contents
        named = (adapter.friendly or '').startswith('Tailscale') or (adapter.description or '').startswith('Tailscale')
        if named and adapter.status == 1:
            unicast = adapter.unicast
            while unicast:
                raw = unicast.contents.address.sockaddr
                yield socket.inet_ntoa(bytes(raw[4:8]))
                unicast = unicast.contents.next
        entry = adapter.next
