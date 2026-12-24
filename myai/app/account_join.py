"""U7: a new device joins the account with the account password alone.

This module is the whole crypto boundary of the join. It has no database and
no user interface, so it can be read and reviewed on its own.

* The password never leaves the device it was typed on. Every device of the
  account keeps a verifier w = scrypt(password, salt); the salt is public and
  travels in the clear.
* SPAKE2 (python-spake2 0.9, Ed25519 group, pure Python) turns w into a shared
  key K. Someone who only listens learns nothing to test passwords with offline.
  Someone who pretends to be either side gets one guess per connection; the
  existing device counts wrong guesses and locks out (Lockout).
* The new device proves K first; the existing device counts every wrong proof
  (Lockout, kept in the profile database). Then the existing device proves K.
* Even then nothing secret travels until the person on the existing device
  says yes („Zulassen“). A stolen verifier alone therefore gets nothing.
* Afterwards each message is AES-256-GCM with a key per direction and a counter
  nonce, both keys derived from K and the transcript with HKDF-SHA256.
* What travels in that channel is decided by the callers: the certificates that
  the existing mutual-TLS sync pins, the account name and the API keys.

Finding the other device is a plain UDP question in the home network. Its
answer only says where to connect; it grants nothing.

QR code („Gerät hinzufügen“): the existing device shows a link with its
address and a fresh one-time code (JoinCode: 128 bits, three minutes, used
up by the first right proof, gone when the display closes). The new device
then needs no search, and SPAKE2 runs on HKDF(w, code): it needs the code and
the password together. Someone with a photo of the code still needs the
password: every guess is a wrong proof, counted by Lockout, at most three
per code; and nothing travels before „Zulassen“. The link names only where
to connect and which kind of device it is; never the password or a lasting key.
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import struct
import threading
import time
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from spake2 import SPAKE2_A, SPAKE2_B

from myai.app.backup_crypto import _derive_password_key
from myai.app.network import JOIN_DISCOVERY_PORT, discovery_route_source, send_discovery_packet

VERSION = 1
SALT_BYTES = 16
SECRET_BYTES = 32
_VERIFIER_PURPOSE = b'MyAI account join verifier v1\0'
_ID_NEW = b'myai-join new device'
_ID_EXISTING = b'myai-join existing device'
_SCHEDULE = b'myai-join v1 key schedule'
_ID_NEW_CODE = b'myai-join new device (QR code)'
_ID_EXISTING_CODE = b'myai-join existing device (QR code)'
_CODE_PURPOSE = b'myai-join v1 QR code'
CODE_BYTES = 16
CODE_SECONDS = 180
CODE_WRONG = 3  # wrong proofs with one code before it is gone
_PAKE_MESSAGE_BYTES = 33  # side byte + Ed25519 element
_CONFIRM_BYTES = 32
MAX_FRAME = 256 * 1024
STEP_SECONDS = 20
HELLO_SECONDS = 5
CONFIRM_SECONDS = 120  # The person on the existing device says yes or no.
MAX_PASSWORD_BYTES = 4096

# Discovery packets; sizes are checked again by the network guard.
_QUERY = b'MYAJ' + bytes((VERSION, 1))
_RESPONSE = b'MYAJ' + bytes((VERSION, 2))
_NONCE_BYTES = 16
_INSTANCE_BYTES = 8
QUERY_SIZE = len(_QUERY) + _NONCE_BYTES
RESPONSE_SIZE = len(_RESPONSE) + _NONCE_BYTES + 2 + 1 + _INSTANCE_BYTES
KINDS = {1: 'pc', 2: 'phone'}
_KIND_CODES = {kind: code for code, kind in KINDS.items()}
_PRIVATE_V4 = tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8'))


class JoinError(Exception):
    """The join did not work; the message is for logs, never for the screen."""


class WrongPassword(JoinError):
    pass


class Locked(JoinError):
    def __init__(self, wait):
        super().__init__('locked')
        self.wait = wait


class Unavailable(JoinError):
    """The other MyAI is open but cannot let a device join right now."""


class Busy(JoinError):
    """Another device is joining there right now."""


class SwitchedOff(JoinError):
    """Too many wrong passwords: the other device let no one join until its owner turns it back on."""


class CodeExpired(JoinError):
    """The QR code is no longer shown there: too old, used, closed or tried too often."""


class Declined(JoinError):
    """The person on the other device said no ('declined') or did not answer ('timeout')."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def private_ipv4(value):
    try:
        address = ipaddress.ip_address(str(value).split('%', 1)[0])
    except ValueError:
        return None
    if address.version != 4 or not any(address in network for network in _PRIVATE_V4):
        return None
    return str(address)


def verifier(password, salt):
    """w = scrypt(password, purpose || salt): what both sides feed into SPAKE2."""
    if not isinstance(password, str) or not isinstance(salt, bytes) or len(salt) != SALT_BYTES:
        raise ValueError('invalid verifier input')
    encoded = password.encode('utf-8')
    if not 0 < len(encoded) <= MAX_PASSWORD_BYTES:
        raise ValueError('invalid password length')
    return _derive_password_key(encoded, _VERIFIER_PURPOSE + salt)


def new_verifier(password):
    salt = secrets.token_bytes(SALT_BYTES)
    return salt, verifier(password, salt)


def code_secret(secret, code):
    """What SPAKE2 runs on with a QR code: the verifier w and the one-time code together."""
    if len(secret) != SECRET_BYTES or len(code) != CODE_BYTES:
        raise ValueError('invalid code input')
    return HKDF(algorithm=hashes.SHA256(), length=SECRET_BYTES, salt=code, info=_CODE_PURPOSE).derive(secret)


def code_id(code):
    """A short, public name for a code: which QR code a new device scanned, not the code itself."""
    return hashlib.sha256(_CODE_PURPOSE + b' id' + code).hexdigest()[:16]


def _pake_input(secret, code):
    if code is None:
        return secret, _ID_NEW, _ID_EXISTING
    return code_secret(secret, code), _ID_NEW_CODE, _ID_EXISTING_CODE


# ---------------------------------------------------------------- framing


def _send(sock, payload):
    if len(payload) > MAX_FRAME:
        raise JoinError('frame too large')
    sock.sendall(struct.pack('!I', len(payload)) + payload)


def _receive_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise JoinError('connection closed')
        data += chunk
    return bytes(data)


def _receive(sock):
    (size,) = struct.unpack('!I', _receive_exact(sock, 4))
    if size > MAX_FRAME:
        raise JoinError('frame too large')
    return _receive_exact(sock, size)


def _send_json(sock, value):
    _send(sock, json.dumps(value, separators=(',', ':')).encode('utf-8'))


def _receive_json(sock):
    try:
        value = json.loads(_receive(sock))
    except (UnicodeError, ValueError):
        raise JoinError('invalid message') from None
    if not isinstance(value, dict) or value.get('v') != VERSION or not isinstance(value.get('type'), str):
        raise JoinError('invalid message')
    return value


def _hex(value, size):
    if not isinstance(value, str) or len(value) != 2 * size:
        raise JoinError('invalid field')
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise JoinError('invalid field') from None


# ---------------------------------------------------------------- keys


@dataclass(frozen=True)
class _Keys:
    confirm_new: bytes
    confirm_existing: bytes
    new_to_existing: bytes
    existing_to_new: bytes


def _schedule(shared, salt, message_new, message_existing):
    transcript = hashlib.sha256(_SCHEDULE + salt + message_new + message_existing).digest()
    material = HKDF(algorithm=hashes.SHA256(), length=128, salt=transcript, info=_SCHEDULE).derive(shared)
    return _Keys(material[:32], material[32:64], material[64:96], material[96:])


class _Channel:
    """AES-256-GCM frames after both sides proved the password; counter nonces per direction."""

    def __init__(self, sock, send_key, receive_key, send_label, receive_label):
        self._sock = sock
        self._send = AESGCM(send_key)
        self._receive = AESGCM(receive_key)
        self._labels = (send_label, receive_label)
        self._counters = [0, 0]

    def send(self, value):
        nonce = self._counters[0].to_bytes(12, 'big')
        self._counters[0] += 1
        plain = json.dumps(value, separators=(',', ':')).encode('utf-8')
        _send(self._sock, self._send.encrypt(nonce, plain, self._labels[0]))

    def receive(self):
        nonce = self._counters[1].to_bytes(12, 'big')
        self._counters[1] += 1
        try:
            plain = self._receive.decrypt(nonce, _receive(self._sock), self._labels[1])
            value = json.loads(plain)
        except (InvalidTag, UnicodeError, ValueError):
            raise JoinError('invalid sealed message') from None
        if not isinstance(value, dict):
            raise JoinError('invalid sealed message')
        return value


# ---------------------------------------------------------------- lockout


class Lockout:
    """Wrong passwords on the device being joined: a few free, then waiting that doubles.

    Only a wrong or malformed proof counts. Leaving before sending one gives no
    hint about the password, so it does not count. Failures decay after a day
    without attempts; after SWITCH_OFF failures joining stays off until the
    person turns it back on. `load`/`save` keep the state in the profile
    database (account_join_service); without them it lives in memory.
    """

    FREE = 4
    FIRST_WAIT = 60
    LONGEST_WAIT = 3600
    DECAY = 86400
    SWITCH_OFF = 10

    def __init__(self, clock=time.time, *, load=None, save=None, on_failure=None):
        self._clock = clock
        self._lock = threading.Lock()
        self._memory = {'failures': 0, 'last': 0.0, 'off': False}
        self._load = load or (lambda: dict(self._memory))
        self._save = save or self._memory.update
        self._on_failure = on_failure
        self._closed = False  # Saving a failure failed: no more joins in this process (fail closed).
        self.busy = threading.Lock()

    def state(self):
        """{'failures', 'last', 'off', 'wait'} after the daily decay."""
        with self._lock:
            state = self._current()
        over = state['failures'] - self.FREE
        wait = 0
        if over > 0 and not state['off']:
            until = state['last'] + min(self.LONGEST_WAIT, self.FIRST_WAIT * 2 ** (over - 1))
            wait = max(0, int(until - self._clock() + 0.999))
        return {**state, 'off': state['off'] or self._closed, 'wait': wait}

    def _current(self):
        state = self._load()
        if state['failures'] > self.FREE and not state['off'] and self._clock() - state['last'] >= self.DECAY:
            # A day without attempts lowers the count only to the free amount, never to zero:
            # no fresh free guesses every day.
            state = {'failures': self.FREE, 'last': state['last'], 'off': False}
            self._save(state)
        return state

    def wait(self):
        return self.state()['wait']

    def disabled(self):
        return self.state()['off']

    def failed(self):
        with self._lock:
            state = self._current()
            failures = state['failures'] + 1
            state = {'failures': failures, 'last': self._clock(), 'off': state['off'] or failures >= self.SWITCH_OFF}
            try:
                self._save(state)
            except Exception:  # noqa: BLE001 - an uncounted failure must not allow more guesses
                self._closed = True
                raise
        if self._on_failure is not None:
            self._on_failure(state)

    def succeeded(self):
        with self._lock:
            self._save({'failures': 0, 'last': self._clock(), 'off': False})

    def enable(self):
        """The person turned joining back on."""
        self.succeeded()
        self._closed = False


class JoinCode:
    """The one QR code the existing device shows at a time.

    States for the screen: 'none' (nothing shown), 'open', 'used' (a device
    proved it), 'expired' (too old or the join port closed) and 'wrong' (too
    many wrong proofs with it). A new code replaces the old one at once.
    """

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._code = None
        self._until = 0.0
        self._wrong = 0
        self._state = 'none'

    def new(self):
        with self._lock:
            self._code = secrets.token_bytes(CODE_BYTES)
            self._until = self._clock() + CODE_SECONDS
            self._wrong = 0
            self._state = 'open'
            return self._code

    def close(self):
        """The display closed: the code is gone."""
        with self._lock:
            self._code, self._state = None, 'none'

    def expire(self):
        """The join port closed, so the address in the code no longer leads anywhere."""
        with self._lock:
            if self._code is not None:
                self._code, self._state = None, 'expired'

    def _check(self):
        if self._code is not None and self._clock() >= self._until:
            self._code, self._state = None, 'expired'

    def current(self):
        with self._lock:
            self._check()
            return self._code

    def state(self):
        """(state, seconds left)."""
        with self._lock:
            self._check()
            left = max(0, int(self._until - self._clock() + 0.999)) if self._code is not None else 0
            return self._state, left

    def scanned(self, identifier):
        """The code on the screen now, if a device names it (code_id); None for an old or unknown one."""
        with self._lock:
            self._check()
            if self._code is None or not isinstance(identifier, str):
                return None
            return self._code if hmac.compare_digest(code_id(self._code), identifier) else None

    def _same(self, code):
        self._check()
        return self._code is not None and code is not None and hmac.compare_digest(self._code, code)

    def failed(self, code):
        """A wrong proof with this code. False if it is no longer the one shown (then nothing counts)."""
        with self._lock:
            if not self._same(code):
                return False
            self._wrong += 1
            if self._wrong >= CODE_WRONG:
                self._code, self._state = None, 'wrong'
            return True

    def used(self, code):
        """A right proof with this code: it is used up. False if it is no longer the one shown."""
        with self._lock:
            if not self._same(code):
                return False
            self._code, self._state = None, 'used'
            return True


# ---------------------------------------------------------------- existing device


def answer(sock, *, salt, secret, lockout, admit, code=None):
    """Serve one join attempt on an accepted connection.

    `admit(device, via)` gets the new device's sealed self-description after
    both proofs; `via` is 'password' or 'code' (QR). It asks the person and
    returns (bundle, commit), or a reason ('declined' or 'timeout') to send
    nothing. The bundle goes to the new device; commit() runs only after the
    new device confirmed it got it. Returns the result of commit(), or None if
    nothing was admitted. `code` is the JoinCode for joins from a QR code.
    """
    if len(salt) != SALT_BYTES or len(secret) != SECRET_BYTES:
        raise ValueError('invalid verifier')
    hello = _receive_json(sock)
    if hello['type'] != 'hello' or hello.get('mode', 'password') not in ('password', 'code'):
        raise JoinError('expected hello')
    via = hello.get('mode', 'password')
    sock.settimeout(STEP_SECONDS)
    if not lockout.busy.acquire(blocking=False):
        _send_json(sock, {'v': VERSION, 'type': 'busy'})
        return None
    held = True

    def free():
        nonlocal held
        if held:
            held = False
            lockout.busy.release()

    def last(message):
        # The last answer goes out only once this device is free again: the right password typed
        # right after a wrong one (or after „Ablehnen“) is never refused as busy, however loaded the device.
        free()
        _send_json(sock, message)

    try:
        state = lockout.state()
        if state['off']:
            last({'v': VERSION, 'type': 'off'})
            return None
        if state['wait']:
            last({'v': VERSION, 'type': 'locked', 'wait': state['wait']})
            return None
        shown = None
        if via == 'code':
            # An old code (the dialog was opened again, a second tab) or a made-up one: plainly expired.
            # Nothing counts, and the code on the screen keeps all its tries.
            shown = code.scanned(hello.get('code')) if code is not None else None
            if shown is None:
                last({'v': VERSION, 'type': 'expired'})
                return None
        pake_secret, id_new, id_existing = _pake_input(secret, shown)
        pake = SPAKE2_B(pake_secret, idA=id_new, idB=id_existing)
        message_existing = pake.start()
        _send_json(sock, {'v': VERSION, 'type': 'challenge', 'salt': salt.hex(), 'pake': message_existing.hex()})
        # Leaving here gives no hint about the password, so it does not count.
        proof = _receive_json(sock)
        try:
            if proof['type'] != 'proof':
                raise JoinError('expected proof')
            message_new = _hex(proof.get('pake'), _PAKE_MESSAGE_BYTES)
            confirm = _hex(proof.get('confirm'), _CONFIRM_BYTES)
            keys = _schedule(_finish(pake, message_new), salt, message_new, message_existing)
            correct = hmac.compare_digest(confirm, keys.confirm_new)
        except JoinError:
            if shown is None or code.failed(shown):
                lockout.failed()  # A malformed proof after the challenge counts like a wrong one.
            raise
        if shown is not None and not (code.used(shown) if correct else code.failed(shown)):
            # Closed, too old or replaced meanwhile: no answer about the password, no „welcome“.
            last({'v': VERSION, 'type': 'expired'})
            return None
        if not correct:
            lockout.failed()
            last({'v': VERSION, 'type': 'wrong'})
            return None
        lockout.succeeded()  # With a code, it is used up now: one device per code, whatever the person answers.
        _send_json(sock, {'v': VERSION, 'type': 'welcome', 'confirm': keys.confirm_existing.hex()})
        channel = _Channel(sock, keys.existing_to_new, keys.new_to_existing, b'existing', b'new')
        admitted = admit(channel.receive(), via)
        if isinstance(admitted, str):
            free()
            channel.send({'declined': admitted})
            return None
        bundle, commit = admitted
        channel.send(bundle)
        if channel.receive() != {'received': True}:
            raise JoinError('no confirmation')
        return commit()
    finally:
        free()


def _finish(pake, message):
    """python-spake2 raises its own errors and bare ones (e.g. a point off the curve): all are a failed proof."""
    try:
        return pake.finish(message)
    except Exception:  # noqa: BLE001 - any failure of the library on foreign input is a failed proof
        raise JoinError('invalid PAKE message') from None


# ---------------------------------------------------------------- new device


def join(
    host,
    port,
    password,
    device,
    *,
    code=None,
    connect=None,
    timeout=STEP_SECONDS,
    confirm_timeout=CONFIRM_SECONDS + 30,
):
    """Run the join against one found device; returns the existing device's sealed bundle.

    `device` is this device's self-description (sent only sealed). `code` is
    the one-time code from a QR link. `connect` opens the TCP connection, so
    callers can wrap it in their network guard.
    """
    host = private_ipv4(host)
    if host is None or type(port) is not int or not 1 <= port <= 65535:
        raise JoinError('invalid address')
    if code is not None and (not isinstance(code, bytes) or len(code) != CODE_BYTES):
        raise JoinError('invalid code')
    sock = (connect or socket.create_connection)((host, port), timeout)
    with sock:
        sock.settimeout(timeout)
        _send_json(sock, {'v': VERSION, 'type': 'hello', **({'mode': 'code', 'code': code_id(code)} if code else {})})
        challenge = _receive_json(sock)
        if challenge['type'] == 'locked':
            wait = challenge.get('wait')
            raise Locked(wait if type(wait) is int and 0 < wait <= 86400 else 60)
        if challenge['type'] == 'unavailable':
            raise Unavailable('not ready')
        if challenge['type'] == 'off':
            raise SwitchedOff('joining switched off')
        if challenge['type'] == 'busy':
            raise Busy('another join is running')
        if challenge['type'] == 'expired' and code is not None:
            raise CodeExpired('code no longer shown')
        if challenge['type'] != 'challenge':
            raise JoinError('expected challenge')
        salt = _hex(challenge.get('salt'), SALT_BYTES)
        message_existing = _hex(challenge.get('pake'), _PAKE_MESSAGE_BYTES)
        pake_secret, id_new, id_existing = _pake_input(verifier(password, salt), code)
        pake = SPAKE2_A(pake_secret, idA=id_new, idB=id_existing)
        message_new = pake.start()
        keys = _schedule(_finish(pake, message_existing), salt, message_new, message_existing)
        _send_json(sock, {'v': VERSION, 'type': 'proof', 'pake': message_new.hex(), 'confirm': keys.confirm_new.hex()})
        result = _receive_json(sock)
        if result['type'] == 'wrong':
            raise WrongPassword('wrong password')
        if result['type'] == 'expired' and code is not None:
            raise CodeExpired('code closed meanwhile')
        if result['type'] != 'welcome' or not hmac.compare_digest(
            _hex(result.get('confirm'), _CONFIRM_BYTES), keys.confirm_existing
        ):
            # The other side does not know the password: not the person's own MyAI.
            raise JoinError('other device failed its proof')
        channel = _Channel(sock, keys.new_to_existing, keys.existing_to_new, b'new', b'existing')
        channel.send(device)
        sock.settimeout(confirm_timeout)  # The person on the other device confirms first.
        bundle = channel.receive()
        if set(bundle) == {'declined'}:
            raise Declined('timeout' if bundle['declined'] == 'timeout' else 'declined')
        sock.settimeout(timeout)
        channel.send({'received': True})
        return bundle


# ---------------------------------------------------------------- QR link

LINK_PREFIX = 'myai://anmelden?'
MAX_LINK = 160
_RFC1918 = _PRIVATE_V4[:3]
_OCTET = r'(?:0|[1-9][0-9]{0,2})'
_LINK = re.compile(
    re.escape(LINK_PREFIX)
    + rf'v={VERSION}&a=({_OCTET}(?:\.{_OCTET}){{3}})&p=([1-9][0-9]{{3,4}})&g=(pc|phone)&k=([A-Za-z0-9_-]{{22}})',
    re.ASCII,
)


def build_link(host, port, kind, code):
    """myai://anmelden?v=1&a=<private IPv4>&p=<port>&g=<pc|phone>&k=<code>: what the QR code holds."""
    if private_ipv4(host) != host or type(port) is not int or not 1024 <= port <= 65535 or kind not in _KIND_CODES:
        raise ValueError('invalid link')
    if not isinstance(code, bytes) or len(code) != CODE_BYTES:
        raise ValueError('invalid link')
    key = base64.urlsafe_b64encode(code).rstrip(b'=').decode('ascii')
    return f'{LINK_PREFIX}v={VERSION}&a={host}&p={port}&g={kind}&k={key}'


def parse_link(link, *, loopback=False):
    """(Found, code) from a QR link, or None. Strict: only what build_link makes.

    The link may come from any app on the phone, so nothing in it is trusted
    beyond its shape: a private IPv4 address (loopback only for the local
    check run), a port from 1024, one of two device kinds and a 128-bit code.
    """
    if not isinstance(link, str) or not 0 < len(link) <= MAX_LINK:
        return None
    match = _LINK.fullmatch(link)
    if match is None:
        return None
    host, port, kind, key = match.groups()
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return None
    networks = _PRIVATE_V4 if loopback else _RFC1918
    if not any(address in network for network in networks):
        return None
    if not 1024 <= int(port) <= 65535:
        return None
    code = base64.urlsafe_b64decode(key + '==')
    if base64.urlsafe_b64encode(code).rstrip(b'=').decode('ascii') != key:
        return None  # only the one spelling build_link writes
    return Found(host, int(port), kind, 'qr-' + code_id(code)), code


# ---------------------------------------------------------------- finding


@dataclass(frozen=True)
class Found:
    host: str
    port: int
    kind: str
    instance: str


def query_packet(nonce):
    return _QUERY + nonce


def response_packet(nonce, port, kind, instance):
    if len(nonce) != _NONCE_BYTES or len(instance) != _INSTANCE_BYTES or kind not in _KIND_CODES:
        raise ValueError('invalid response')
    return _RESPONSE + nonce + struct.pack('!HB', port, _KIND_CODES[kind]) + instance


def parse_query(packet):
    if isinstance(packet, bytes) and len(packet) == QUERY_SIZE and packet.startswith(_QUERY):
        return packet[len(_QUERY) :]
    return None


def parse_response(packet, nonce, source):
    host = private_ipv4(source)
    if host is None or not isinstance(packet, bytes) or len(packet) != RESPONSE_SIZE:
        return None
    if not packet.startswith(_RESPONSE) or not hmac.compare_digest(packet[6:22], nonce):
        return None
    port, code = struct.unpack('!HB', packet[22:25])
    if not 1 <= port <= 65535 or code not in KINDS:
        return None
    return Found(host, port, KINDS[code], packet[25:].hex())


def discover(*, timeout=1.5, address='255.255.255.255'):
    """Ask the home network once; returns the MyAI devices that answered."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    found = {}
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind((discovery_route_source(address), 0))
        send_discovery_packet(sock, query_packet(nonce), (address, JOIN_DISCOVERY_PORT))
        while len(found) < 8:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                packet, source = sock.recvfrom(RESPONSE_SIZE + 1)
            except TimeoutError:
                break
            except ConnectionResetError:
                continue  # Windows reports an ICMP reply on UDP sockets.
            item = parse_response(packet, nonce, source[0])
            if item is not None:
                found.setdefault(item.instance, item)
    return sorted(found.values(), key=lambda item: (item.kind != 'pc', item.host, item.port))
