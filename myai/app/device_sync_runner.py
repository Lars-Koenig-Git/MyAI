"""Run authorized, paired LAN connections while the local MyAI host is open."""

from contextlib import suppress
import itertools
import os
import threading
import time

from sqlalchemy.exc import SQLAlchemyError

from myai.app import account_store, device_photo_link, tailnet
from myai.app.backup_gate import BackupBusy, gate
from myai.app.device_discovery import DISCOVERY_PORT, MAX_DISCOVERY_ROUTES, DiscoveryResponder, discover_once
from myai.app.device_port import SharedPort
from myai.app.device_sync_operation import DeviceSync
from myai.app.device_sync_quiet import Quiet
from myai.app.device_sync_store import DeviceAway, DevicePeer, get_identity, prove_away, read_peer
from myai.app.direct_note_session import PreviewSession, persistent_identity
from myai.app.network import discovery_route_source

_ACTIVE = {'ready', 'starting', 'listening', 'connecting', 'finishing'}
_CONNECT_INTERVAL = 30
_RETRY_INTERVAL = 5
# A device that does not answer is asked less often, up to this many times the usual pause (the phone's battery).
_MAX_BACKOFF = 8
# Reached through Tailscale, every so often the home address is asked first again (a new one is learned there).
_HOME_EVERY = 10
# A way through Tailscale that did not work at home is tried again after this, or when the person looks.
_PROOF_PAUSE = 3600
# A port that is taken by another program is tried again after this.
_PORT_PAUSE = 30


def _network():
    """This device's address in the network it is in now; another one means it moved."""
    try:
        return discovery_route_source('255.255.255.255')
    except OSError:
        return None


class DeviceSyncRunner:
    def __init__(
        self,
        sessions,
        manual_active,
        *,
        memory_manager=None,
        upload_store=None,
        preferences_path=None,
        gallery_store=None,
        skills_manager=None,
        discovery_port=DISCOVERY_PORT,
        phone=None,
    ):
        """``phone``: whether this device is the phone (it asks about photos and answers none)."""
        self.sessions = sessions
        self.manual_active = manual_active
        self.memory_manager = memory_manager
        self.upload_store = upload_store
        self.gallery_store = gallery_store
        self.skills_manager = skills_manager
        self.preferences_path = preferences_path
        self._discovery_port = discovery_port
        self._phone = os.environ.get('MYAI_RUNTIME') == 'android' if phone is None else phone
        self._responder = DiscoveryResponder(port=discovery_port)
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._running = {}
        self._results = {}
        self._due = {}
        self._chat_turns = {}
        self._quiet = {}
        self._misses = {}  # tries in a row in which the other device did not answer
        self._away_used = {}  # reached through Tailscale last: [network then, tries since]
        self._attempts = {}  # (proving, own address, its address, network) of each running connection
        self._proof_failed = {}  # (addresses, when): at home it answered, but not through Tailscale
        self._ports = {}  # (owner, pin): (what it was opened for, the port that waits for that device)
        self._fingerprints = {}  # (owner, pin) with a port: this device's own fingerprint, for the search at home
        self._port_failed = {}  # (owner, pin): no new try to open its port before this
        # This PC and a phone that waits (photos): the connection waiting for its question, those being answered, where
        # and through which sync connection the phone was reached last, and the bound on answers at once.
        self._offers = {}
        self._answering = {}
        self._reached = {}
        self._offered_by = {}
        self._slots = {}

    def result(self, owner, pin):
        with self._lock:
            return self._results.get((owner, pin))

    def wake(self, owner, pin):
        """Connect to this paired device at the next tick: a key to deliver, or the person looks."""
        with self._lock:
            self._due.pop((owner, pin), None)
            if (owner, pin) in self._proof_failed:
                self._proof_failed[(owner, pin)] = (self._proof_failed[(owner, pin)][0], float('-inf'))

    def unreachable(self, owner, pin):
        """Whether the other device has not answered. One miss may be the listener's short pause."""
        with self._lock:
            return self._misses.get((owner, pin), 0) >= 2

    def proof_failed(self, owner, pin, addresses):
        with self._lock:
            return self._proof_failed.get((owner, pin), (None,))[0] == addresses

    def _authorized(self, owner, pin, address, attempt=None):
        if self._stopped.is_set() or self.manual_active(owner):
            return False
        try:
            with gate.request(), self.sessions() as db:
                peer = read_peer(db, owner, pin)
        except (BackupBusy, ValueError, SQLAlchemyError):
            return False
        if peer is None:
            return False
        saved = (peer['role'], peer['host'], peer['port'])
        return saved == address or (attempt is not None and saved == ('connect', *attempt))

    def _paired(self, owner, pin, address):
        """Whether the pairing still holds for a question about the photos: also while a sync is prepared by hand."""
        if self._stopped.is_set():
            return False
        try:
            with gate.request(), self.sessions() as db:
                peer = read_peer(db, owner, pin)
        except (BackupBusy, ValueError, SQLAlchemyError):
            return False
        return peer is not None and (peer['role'], peer['host'], peer['port']) == address

    def _paired_as(self, owner, pin, role, certificate):
        """Whether this device is still paired in this way, wherever it is now."""
        if self._stopped.is_set():
            return False
        try:
            with gate.request(), self.sessions() as db:
                peer = read_peer(db, owner, pin)
        except (BackupBusy, ValueError, SQLAlchemyError):
            return False
        return peer is not None and (peer['role'], peer['certificate']) == (role, certificate)

    def _port(self, owner, pin, role, host, port, certificate):
        """The port this device waits on for that one; opened once and kept while the pairing is unchanged."""
        wanted = (host, port, certificate)
        opened = self._ports.get((owner, pin))
        if opened and opened[0] == wanted and opened[1].alive():
            return opened[1]
        self._close_port((owner, pin))
        if time.monotonic() < self._port_failed.get((owner, pin), 0):
            raise OSError('The port is taken')
        with gate.request(), self.sessions.begin() as db:
            own_certificate, key, fingerprint = get_identity(db, owner, persistent_identity)
        address = (role, host, port)

        slots = threading.BoundedSemaphore(device_photo_link.MAX_PHOTOS)

        def photos(conn, peer_pin):
            device_photo_link.serve(
                conn, self.sessions, owner, authorized=lambda: self._paired(owner, pin, address), slots=slots
            )

        try:
            shared = SharedPort(
                host=host,
                port=port,
                certificate=own_certificate,
                key=key,
                peer_certificate=certificate,
                pin=bytes.fromhex(pin),
                any_private_ipv4=':' not in host,
                away=':' not in host,
                # A phone answers no question about photos; it asks over the PC's waiting connection.
                photos=None if self._phone else photos,
                park=self._phone,
            )
        except OSError:
            self._port_failed[(owner, pin)] = time.monotonic() + _PORT_PAUSE
            raise
        if self._phone:
            device_photo_link.waiting_ports[(owner, pin)] = shared
        self._ports[(owner, pin)] = (wanted, shared)
        self._fingerprints[(owner, pin)] = fingerprint
        return shared

    def _close_port(self, key):
        opened = self._ports.pop(key, None)
        if opened:
            if device_photo_link.waiting_ports.get(key) is opened[1]:
                del device_photo_link.waiting_ports[key]
            opened[1].close()
            self._fingerprints.pop(key, None)

    def _offer(self, key, device):
        """A fresh connection to the waiting phone, in place of the one before: its next question finds a way here."""
        owner, pin = key
        role, _, _, certificate = device
        self._drop_offer(key)
        if len(self._answering.get(key, ())) > device_photo_link.MAX_PHOTOS:
            return  # offered again when one of these is answered
        with suppress(OSError, ValueError, SQLAlchemyError, BackupBusy):
            with gate.request(), self.sessions.begin() as db:
                identity = get_identity(db, owner, persistent_identity)
            self._offers[key] = device_photo_link.Offer(
                self.sessions,
                owner,
                identity,
                certificate,
                pin,
                self._reached[key],
                # Bound to the pairing, not to an address: the phone's may change while the connection waits.
                authorized=lambda: self._paired_as(owner, pin, role, certificate),
                slots=self._slots.setdefault(key, threading.BoundedSemaphore(device_photo_link.MAX_PHOTOS)),
                taken=lambda offer: self._taken(key, device, offer),
                answered=lambda offer: self._answered(key, device, offer),
            )

    def _drop_offer(self, key):
        if offer := self._offers.pop(key, None):
            offer.close()

    def _taken(self, key, device, offer):
        """A question began on the waiting connection: the next one waits from now on."""
        with self._lock:
            if self._stopped.is_set() or self._offers.get(key) is not offer:
                return
            self._answering.setdefault(key, set()).add(self._offers.pop(key))
            self._offer(key, device)

    def _answered(self, key, device, offer):
        with self._lock:
            busy = self._answering.get(key, set())
            if self._stopped.is_set() or offer not in busy:
                return
            busy.discard(offer)
            if key not in self._offers:
                self._offer(key, device)

    def _close_offers(self, key):
        self._drop_offer(key)
        for offer in self._answering.pop(key, ()):
            offer.close()
        for state in (self._reached, self._offered_by, self._slots):
            state.pop(key, None)

    def _keep_offers(self, devices, phones):
        """One waiting connection for each phone this PC connects to, renewed by every sync connection that reaches it:
        an old one may be dead without this side knowing."""
        wanted = set() if self._phone else {key for key in phones if devices.get(key, (None,))[0] == 'connect'}
        for key in set(itertools.chain(self._offers, self._answering)) - wanted:
            self._close_offers(key)
        for key in wanted:
            session = self._running.get(key)
            if session is not None and session.reached and self._offered_by.get(key) is not session:
                self._offered_by[key] = session
                self._reached[key] = session.endpoint
                self._offer(key, devices[key])

    def _start(self, owner, pin, role, host, port, certificate, away_host=None, proven=None):
        address = (role, host, port)
        ipv4 = ':' not in host
        recover_address = role == 'connect' and ipv4
        # Without Tailscale here the address may belong to a stranger in a mobile network: it is not asked.
        mine = tailnet.own_address() if recover_address and away_host else None
        away = (away_host, port) if mine else None
        with gate.request(), self.sessions.begin() as db:
            identity = get_identity(db, owner, persistent_identity)
        synchronize = DeviceSync(
            owner,
            self.sessions,
            paired_only=True,
            chat_turn=self._chat_turns.get((owner, pin), 1),
            memory_manager=self.memory_manager,
            upload_store=self.upload_store,
            preferences_path=self.preferences_path,
            gallery_store=self.gallery_store,
            skills_manager=self.skills_manager,
            rebind_from=address if recover_address else None,
            away=away,
            quiet=self._quiet.setdefault((owner, pin), Quiet()),
        )
        session = PreviewSession(
            owner=owner,
            synchronize=synchronize,
            identity=identity,
            authorize=lambda: self._authorized(owner, pin, address, session.endpoint if recover_address else None),
        )
        try:
            if role == 'listen':
                session.start_on_port(
                    self._port(owner, pin, role, host, port, certificate),
                    peer_certificate=certificate,
                    peer_fingerprint=pin,
                    timeout=120,
                )
            else:
                discover = None
                if recover_address:
                    broadcast = '127.0.0.1' if host.startswith('127.') else '255.255.255.255'

                    # After the address that worked last: the home address, the search at home, then Tailscale.
                    def discover():
                        yield host, port
                        with suppress(OSError):  # no home network to search in
                            yield from discover_once(
                                identity[2], pin, udp_port=self._discovery_port, broadcast_address=broadcast
                            )
                        if away:
                            yield away

                first = (host, port)
                proving, network = False, None
                if away:
                    network = _network()
                    failed = self._proof_failed.get((owner, pin))
                    addresses = f'{mine} {away_host}'
                    proving = proven != addresses and (
                        failed is None or failed[0] != addresses or time.monotonic() - failed[1] >= _PROOF_PAUSE
                    )
                    used = self._away_used.get((owner, pin))
                    if proving:
                        first = away
                    elif used and used[0] == network:
                        used[1] += 1
                        if used[1] % _HOME_EVERY:
                            first = away
                    self._attempts[(owner, pin)] = (proving, mine, away_host, network)
                session.start_connect(
                    host=first[0],
                    port=first[1],
                    away=away,
                    peer_certificate=certificate,
                    peer_fingerprint=pin,
                    timeout=15,
                    discover=discover,
                )
        except (OSError, ValueError):
            session.stop()
            raise
        return session

    def tick(self):
        if self._stopped.is_set():
            return
        try:
            with gate.request(), self.sessions() as db:
                aways = {(row.owner, row.pin_hex): (row.host, row.proven) for row in db.query(DeviceAway).all()}
                devices = {
                    (row.owner, row.pin_hex): (row.role, row.host, row.port, row.certificate)
                    for row in db.query(DevicePeer).all()
                }
                phones = {
                    (owner, pin)
                    for owner in {owner for owner, _ in devices}
                    for pin, kind in account_store.account_peers(db, owner).items()
                    if kind == 'phone'
                }
        except (BackupBusy, SQLAlchemyError):
            return
        now = time.monotonic()
        proofs = []  # (owner, pin, own address, its address) of connections that went through Tailscale
        with self._lock:
            if self._stopped.is_set():
                return
            self._keep_offers(devices, phones)
            for key, session in list(self._running.items()):
                if key not in devices or self.manual_active(key[0]):
                    session.stop()
                    del self._running[key]
                    continue
                value = session.status()
                if value['state'] in _ACTIVE:
                    continue
                del self._running[key]
                if value['state'] == 'complete':
                    self._results[key] = {**value['result'], 'completed_at': int(time.time())}
                    if devices[key][0] == 'connect':
                        self._chat_turns[key] = self._chat_turns.get(key, 1) + 1
                result = value['result'] or {}
                quick_retry = devices[key][0] == 'listen' or result.get('attachments_progress') is True
                pause = _RETRY_INTERVAL if quick_retry else _CONNECT_INTERVAL
                if session.tailnet_route:
                    proofs.append((*key, *session.tailnet_route))
                proving, mine, theirs, network = self._attempts.pop(key, (False, None, None, None))
                if devices[key][0] == 'connect':
                    if session.reached:
                        self._misses.pop(key, None)
                        if session.endpoint[0] == theirs:
                            self._proof_failed.pop(key, None)
                            proofs.append((*key, mine, theirs))
                            # A try only to prove the way: home stays the first address.
                            if not proving and self._away_used.get(key, (None,))[0] != network:
                                self._away_used[key] = [network, 0]
                        else:
                            self._away_used.pop(key, None)
                            if proving:
                                self._proof_failed[key] = (f'{mine} {theirs}', now)
                    else:
                        self._drop_offer(key)
                        misses = self._misses[key] = self._misses.get(key, 0) + 1
                        # The first miss may be the other side's pause between two connections.
                        pause = (
                            min(_RETRY_INTERVAL * 2, _CONNECT_INTERVAL)
                            if misses == 1
                            else _CONNECT_INTERVAL * min(2 ** (misses - 2), _MAX_BACKOFF)
                        )
                        # Stretching spares a phone that dials; a phone that is dialled waits for this PC.
                        if key in phones and not self._phone:
                            pause = min(pause, _CONNECT_INTERVAL)
                self._due[key] = now + pause
                session.stop()
            for key in set(itertools.chain(self._results, self._due, self._quiet)) - devices.keys():
                self._misses.pop(key, None)
                self._away_used.pop(key, None)
                self._proof_failed.pop(key, None)
                self._attempts.pop(key, None)
                self._quiet.pop(key, None)
                self._results.pop(key, None)
                self._due.pop(key, None)
                self._chat_turns.pop(key, None)
            for key in list(self._ports):
                if key not in devices or devices[key][0] != 'listen':
                    self._close_port(key)
            for key, device in devices.items():
                # Open also while nothing is due or a sync is prepared by hand: the phone asks about photos here.
                if device[0] == 'listen':
                    with suppress(OSError, ValueError, SQLAlchemyError, BackupBusy):
                        self._port(*key, *device[:4])
            for key, device in devices.items():
                if (
                    self._stopped.is_set()
                    or key in self._running
                    or now < self._due.get(key, 0)
                    or self.manual_active(key[0])
                ):
                    continue
                try:
                    self._running[key] = self._start(*key, *device, *aways.get(key, (None, None)))
                except (OSError, ValueError, SQLAlchemyError):
                    self._due[key] = now + _CONNECT_INTERVAL
            listeners = [
                (self._fingerprints[key], key[1], port.port)
                for key, (_, port) in self._ports.items()
                if port.everywhere
            ]
            self._responder.update(tuple(listeners[:MAX_DISCOVERY_ROUTES]))
        if proofs:
            # Only a note for the device view: if it cannot be written now, a later connection proves it again.
            with suppress(BackupBusy, SQLAlchemyError), gate.request(), self.sessions.begin() as db:
                for proof in proofs:
                    prove_away(db, *proof)

    def close(self):
        self._stopped.set()
        with self._lock:
            for session in self._running.values():
                session.stop()
            self._running.clear()
            for key in list(self._ports):
                self._close_port(key)
            for key in set(itertools.chain(self._offers, self._answering)):
                self._close_offers(key)
            self._responder.close()
