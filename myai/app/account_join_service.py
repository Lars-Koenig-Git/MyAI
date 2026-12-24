"""U7: both ends of a join, around the crypto in account_join.

Existing device (JoinService): while the person uses MyAI here (logged in, page
open) with one account and a current verifier, it answers "is there a MyAI
here?" in the home network and serves joins. After both password proofs it asks
the person („Zulassen?“); only then does it send its device certificate, the
account name and its API keys, and save the new device as a paired device that
waits for it ('listen'). From then on the existing mutual-TLS sync with pinned
certificates takes over; nothing here changes that sync. „Gerät hinzufügen“
can also show a QR code (show_code): this device's address in the home
network and a one-time code that the join then needs besides the password.

New device (apply_join): saves the identity it introduced itself with, the
other device as one to connect to, and the keys, like keys the person typed.
"""

import base64
import logging
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

from myai.app import account_join, account_password, account_store, profile_password
from myai.app import device_key_transfer as keys
from myai.app.account_join_start import NAMES, certificate_pin, name, previous_data_text
from myai.app.android_multicast import hold
from myai.app.backup_gate import BackupBusy, gate
from myai.app.device_sync_store import get_identity, read_peer, remove_peer, save_peer
from myai.app.direct_note_session import persistent_identity
from myai.app.network import JOIN_DISCOVERY_PORT, discovery_route_source, send_discovery_packet

_LOG = logging.getLogger(__name__)
_ARTICLES = {'pc': 'den PC', 'phone': 'das Handy'}
_HANDLERS = 8
_PER_ADDRESS = 2  # open connections per address; idle ones cannot hold every handler
_HELLOS_PER_MINUTE = 10
LINK_ADDRESS_ENV = 'MYAI_JOIN_DISCOVERY_ADDRESS'  # Only the browser check points this at 127.0.0.1.


def qr_image(link):
    """The QR code for a link as an SVG data URL (made here, nothing leaves the device)."""
    import qrcode
    from qrcode.image.svg import SvgPathImage

    image = qrcode.make(link, image_factory=SvgPathImage, border=4)
    return 'data:image/svg+xml;base64,' + base64.b64encode(image.to_string()).decode('ascii')


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('0.0.0.0', 0))
        return probe.getsockname()[1]


def _log(db, owner, summary, pin, status='done'):
    keys._log(db, owner, 'join', summary, status, pin=pin, domain=keys.SETUP_DOMAIN, lasting=True)


# ---------------------------------------------------------------- password verifier


_recording = threading.Lock()


def record_password(sessions, owner, password, password_hash):
    """Keep the join verifier and the account password record current for a password that was just checked."""
    with _recording:  # A setup and the login right after it must not race for the first rows.
        _record_password(sessions, owner, password, password_hash)


def _record_password(sessions, owner, password, password_hash):
    # The backup gate is held only for reading and writing: scrypt takes seconds when the device is busy, and a
    # backup started meanwhile would find MyAI busy.
    try:
        with gate.request(), sessions.begin() as db:
            account_store.init_store(db)
            if account_store.current_verifier(db, owner, password_hash) is not None:
                return
        verifier = account_join.new_verifier(password)
        with gate.request(), sessions.begin() as db:
            account_store.save_verifier(db, owner, password_hash, verifier)
    except (BackupBusy, SQLAlchemyError, ValueError, OSError) as exc:
        _LOG.warning('Account verifier not updated (%s)', type(exc).__name__)


def log_password_adoption(sessions, owner):
    """In the protocol once: a password changed on another device now holds here too."""
    notice = account_password.take_notice(sessions)
    if notice is None:
        return
    summary = (
        f'Dein neues Passwort (geändert auf „{profile_password.device_name(notice.get("device"))}“) '
        'gilt jetzt auch auf diesem Gerät. Das alte öffnet MyAI hier nicht mehr.'
    )
    try:
        with gate.request(), sessions.begin() as db:
            keys._log(db, owner, 'password', summary, 'done', domain=keys.SETUP_DOMAIN, lasting=True)
    except (BackupBusy, SQLAlchemyError):
        _LOG.warning('Password adoption not logged')


class _Unchanged(Exception):
    pass


def _undo_change(directory, before, rewrapped):
    from myai.app.brain_database import undo_password_change

    if directory is not None and before is not None:
        profile_password.save(directory, before)
    if rewrapped:
        undo_password_change()


def _set_password_hash(auth, username, password):
    """The account password in auth.json, when it was changed on another device."""
    from myai.base.auth import _hash_password

    with auth._config_lock:
        auth._config['users'][username]['password_hash'] = _hash_password(password)
        auth._save()


def watch_passwords(auth, sessions):
    """Wrap the auth manager so every checked, new or changed password keeps the account in step.

    The heavy work (scrypt) runs in a background thread; the password lives
    only as long as that thread.
    """

    def later(username, password):
        username = username.strip().lower()
        stored = auth.users.get(username, {}).get('password_hash')
        if stored:
            threading.Thread(target=record_password, args=(sessions, username, password, stored), daemon=True).start()

    verify, setup, change = auth.verify_password, auth.setup, auth.change_password

    def verify_password(username, password):
        ok = verify(username, password)
        if not ok:
            # Maybe the newer password from another device: adopted only if a record made for this
            # device proves it (only while such a record is known, a few tries a minute).
            name = username.strip().lower()
            try:
                record = account_password.login_with_newer(
                    sessions, password, lambda new: _set_password_hash(auth, name, new)
                )
            except (OSError, ValueError):
                record = None
            if record is not None:
                log_password_adoption(sessions, name)
                ok = True
        if ok:
            later(username, password)
        return ok

    def setup_account(username, password):
        ok = setup(username, password)
        if ok:
            later(username, password)
        return ok

    def change_password(username, current_password, new_password):
        # A protected profile opens with the new password too, or nothing changes.
        from fastapi import HTTPException

        from myai.app.backup_crypto import MIN_PASSWORD_CHARS
        from myai.app.brain_database import (
            DatabaseProfileError,
            begin_password_change,
            end_password_change,
            profile_protected,
        )

        if len(new_password.encode('utf-8')) > 72:
            raise HTTPException(400, 'Das Passwort ist zu lang.')
        if len(new_password) < MIN_PASSWORD_CHARS and profile_protected():
            raise HTTPException(400, f'Das neue Passwort braucht mindestens {MIN_PASSWORD_CHARS} Zeichen.')
        if not verify(username, current_password):
            return False
        name = username.strip().lower()
        failed = 'Das Passwort konnte nicht geändert werden. Es gilt weiter das bisherige. Versuch es noch einmal.'
        try:
            rewrapped = begin_password_change(current_password, new_password)
        except DatabaseProfileError as exc:
            raise HTTPException(400, str(exc)) from None
        directory = account_password.directory_for(sessions)
        before = profile_password.load(directory) if directory is not None else None
        changed_here = False
        try:
            # The records for the other devices belong to the change: without them, no change.
            change_records = account_password.prepare_change(
                sessions, name, keys.this_device(), current_password, new_password
            )
            with gate.request(), sessions.begin() as db:
                if change_records is not None:
                    account_password.commit_change(db, name, change_records)
                    profile_password.mark_changed(directory, change_records['generation'])
                if not change(username, current_password, new_password):
                    raise _Unchanged()
                changed_here = True
        except _Unchanged:
            _undo_change(directory, before, rewrapped)
            return False
        except Exception:  # noqa: BLE001 - any failure: everything back, a plain message
            if changed_here:
                change(username, new_password, current_password)
            _undo_change(directory, before, rewrapped)
            _LOG.warning('Password change rolled back')
            raise HTTPException(500, failed) from None
        if rewrapped:
            end_password_change()
        later(username, new_password)
        return True

    auth.verify_password, auth.setup, auth.change_password = verify_password, setup_account, change_password


# ---------------------------------------------------------------- existing device


class JoinRequests:
    """The question on the existing device: „Ein neues Gerät möchte sich anmelden. Zulassen?“"""

    def __init__(self):
        self._lock = threading.Lock()
        self._current = None

    def ask(self, kind, via='password'):
        request = {
            'id': secrets.token_urlsafe(18),
            'kind': kind,
            'qr': via == 'code',
            'event': threading.Event(),
            'allow': False,
        }
        with self._lock:
            self._current = request
        return request

    def pending(self):
        with self._lock:
            request = self._current
        if request is None:
            return None
        return {'id': request['id'], 'name': name(request['kind']), 'qr': request['qr']}

    def decide(self, identifier, allow):
        with self._lock:
            request = self._current
            if request is None or not secrets.compare_digest(request['id'], identifier):
                return False
            request['allow'] = allow is True
            request['event'].set()
            return True

    def clear(self, request):
        with self._lock:
            if self._current is request:
                self._current = None


def _signed_in(auth, owner):
    """Whether the person has a valid MyAI login on this device (Odysseus session store)."""
    now = time.time()
    sessions = getattr(auth, '_sessions', {})
    return any(item.get('username') == owner and item.get('expiry', 0) > now for item in list(sessions.values()))


class JoinService:
    """Lets a new device join while the person uses MyAI here, logged in and unlocked.

    Finding and the join port are open only while the MyAI page is open and
    logged in (`heartbeat` from the page) and joining is not switched off.
    Every join waits for the person's „Zulassen“ before anything leaves.
    """

    def __init__(
        self,
        sessions,
        auth,
        *,
        wake=None,
        udp_port=JOIN_DISCOVERY_PORT,
        ui_seconds=90,
        confirm_seconds=account_join.CONFIRM_SECONDS,
    ):
        self._sessions = sessions
        self._auth = auth
        self._wake = wake
        self._udp_port = udp_port
        self._ui_seconds = ui_seconds
        self.confirm_seconds = confirm_seconds
        self.requests = JoinRequests()
        self.lockout = account_join.Lockout(load=self._load_lockout, save=self._save_lockout, on_failure=self._failed)
        self.code = account_join.JoinCode()
        self._instance = secrets.token_bytes(8)
        self._stopped = threading.Event()
        self._seen = None
        self._active = (0.0, False)
        self._hellos = {}
        self._hello_lock = threading.Lock()
        self._handlers = threading.BoundedSemaphore(_HANDLERS)
        self._open = {}
        self._tcp = None
        self.port = None
        self._threads = [
            threading.Thread(target=self._serve_udp, name='myai-join-discovery', daemon=True),
            threading.Thread(target=self._serve_tcp, name='myai-join', daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    # -- state

    def heartbeat(self):
        """The logged-in MyAI page is open here (it polls for join questions)."""
        self._seen = time.monotonic()

    def owner(self):
        users = self._auth.users
        if len(users) != 1:
            return None
        (owner,) = users
        return None if self._auth.totp_enabled(owner) else owner

    def account(self):
        """(owner, salt, w) if the verifier belongs to the current password, else None."""
        owner = self.owner()
        if owner is None:
            return None
        try:
            with gate.request(), self._sessions() as db:
                account_store.init_store(db)
                verifier = account_store.current_verifier(db, owner, self._auth.users[owner].get('password_hash', ''))
        except (BackupBusy, SQLAlchemyError, ValueError, KeyError):
            return None
        return None if verifier is None else (owner, *verifier)

    def active(self):
        """Open for joining now: account ready, logged in, page open, not switched off."""
        checked, active = self._active
        if time.monotonic() - checked < 1:
            return active
        owner = self.owner()
        active = (
            owner is not None
            and self._seen is not None
            and time.monotonic() - self._seen <= self._ui_seconds
            and _signed_in(self._auth, owner)
            and self.account() is not None
            and not self.lockout.disabled()
        )
        self._active = (time.monotonic(), active)
        return active

    def _load_lockout(self):
        try:
            with gate.request(), self._sessions() as db:
                account_store.init_store(db)
                return account_store.load_lockout(db)
        except (BackupBusy, SQLAlchemyError):
            return {'failures': account_join.Lockout.SWITCH_OFF, 'last': time.time(), 'off': True}

    def _save_lockout(self, state):
        with gate.request(), self._sessions.begin() as db:
            account_store.init_store(db)
            account_store.save_lockout(db, state)
        self._active = (0.0, False)

    def _failed(self, state):
        owner = self.owner()
        if owner is None:
            return
        with gate.request(), self._sessions.begin() as db:
            _log(db, owner, 'Ein Gerät hat versucht, sich mit einem falschen Passwort anzumelden.', '', 'declined')
            if state['off']:
                _log(
                    db,
                    owner,
                    'Anmelden neuer Geräte ausgeschaltet: zu oft ein falsches Passwort. '
                    'Unter Einstellungen → Daten → „Gerät hinzufügen“ kannst du es wieder einschalten.',
                    '',
                    'declined',
                )

    # -- network

    def _hello_allowed(self, host):
        now = time.monotonic()
        with self._hello_lock:
            recent = [moment for moment in self._hellos.get(host, ()) if now - moment < 60]
            if len(recent) >= _HELLOS_PER_MINUTE:
                self._hellos[host] = recent
                return False
            self._hellos[host] = [*recent, now]
            if len(self._hellos) > 256:
                self._hellos = {key: value for key, value in self._hellos.items() if now - value[-1] < 60}
            return True

    def _serve_udp(self):
        """Answer „is there a MyAI here?“ only while joining is open; otherwise leave the port free."""
        sock = None
        while not self._stopped.is_set():
            if not self.active() or self.port is None:
                if sock is not None:
                    sock.close()
                    sock = None
                self._stopped.wait(0.3)
                continue
            if sock is None:
                try:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind(('0.0.0.0', self._udp_port))
                    sock.settimeout(0.5)
                except OSError:
                    sock.close()
                    sock = None
                    self._stopped.wait(5)
                    continue
            try:
                packet, source = sock.recvfrom(account_join.QUERY_SIZE + 1)
            except TimeoutError:
                continue
            except OSError:
                sock.close()
                sock = None
                continue
            nonce = account_join.parse_query(packet)
            host = account_join.private_ipv4(source[0])
            port = self.port
            if nonce is None or host is None or port is None or not self.active():
                continue
            reply = account_join.response_packet(nonce, port, keys.this_device(), self._instance)
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
                    out.bind((discovery_route_source(host), 0))
                    send_discovery_packet(out, reply, (host, source[1]))
            except (OSError, PermissionError):
                pass
        if sock is not None:
            sock.close()

    def _serve_tcp(self):
        cleaned = 0.0
        while not self._stopped.is_set():
            if time.monotonic() - cleaned > 600:
                cleaned = time.monotonic()
                self._remove_orphans()
            active = self.active()
            if active and self._tcp is None:
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    listener.bind(('0.0.0.0', 0))
                    listener.listen(8)
                    listener.settimeout(0.5)
                except OSError:
                    listener.close()
                    self._stopped.wait(5)
                    continue
                self._tcp, self.port = listener, listener.getsockname()[1]
                hold(True)
                _LOG.info('Joining open')
            elif not active and self._tcp is not None:
                self._close_listener()
                _LOG.info('Joining closed')
            if self._tcp is None:
                self._stopped.wait(1)
                continue
            try:
                conn, peer = self._tcp.accept()
            except (TimeoutError, OSError):
                continue
            # Each connection in its own short-lived thread; idle ones never block accepting.
            host = peer[0]
            with self._hello_lock:
                crowded = self._open.get(host, 0) >= _PER_ADDRESS
                if not crowded:
                    self._open[host] = self._open.get(host, 0) + 1
            if crowded or not self._handlers.acquire(blocking=False):
                if not crowded:
                    self._release_address(host)
                conn.close()
                continue
            threading.Thread(
                target=self._connection, args=(conn, peer), name='myai-join-connection', daemon=True
            ).start()

    def _close_listener(self):
        listener, self._tcp, self.port = self._tcp, None, None
        self.code.expire()
        if listener is not None:
            hold(False)
            try:
                listener.close()
            except OSError:
                pass

    def _connection(self, conn, peer):
        timer = threading.Timer(self.confirm_seconds + 90, conn.close)
        timer.start()
        try:
            self._handle(conn, peer)
        except (account_join.JoinError, OSError, ValueError, SQLAlchemyError, BackupBusy) as exc:
            _LOG.info('Join attempt ended (%s)', type(exc).__name__)
        except Exception:
            _LOG.exception('Join attempt failed')
        finally:
            timer.cancel()
            conn.close()
            self._handlers.release()
            self._release_address(peer[0])

    def _release_address(self, host):
        with self._hello_lock:
            count = self._open.get(host, 0) - 1
            if count > 0:
                self._open[host] = count
            else:
                self._open.pop(host, None)

    def _handle(self, conn, peer):
        local = account_join.private_ipv4(conn.getsockname()[0])
        remote = account_join.private_ipv4(peer[0])
        if local is None or remote is None or not self._hello_allowed(remote):
            return
        conn.settimeout(account_join.HELLO_SECONDS)
        account = self.account() if self.active() else None
        if account is None:
            account_join._receive_json(conn)
            account_join._send_json(conn, {'v': account_join.VERSION, 'type': 'unavailable'})
            return
        owner, salt, secret = account
        account_join.answer(
            conn, salt=salt, secret=secret, lockout=self.lockout, admit=self._admit(owner, local), code=self.code
        )

    def _admit(self, owner, local):
        def admit(device, via):
            kind = device.get('kind')
            if set(device) != {'certificate', 'kind'} or kind not in NAMES:
                raise account_join.JoinError('invalid device')
            certificate = device['certificate']
            pin = certificate_pin(certificate)
            # Written before anything leaves this device, whatever the person answers.
            with gate.request(), self._sessions.begin() as db:
                scanned = 'den QR-Code gescannt und ' if via == 'code' else ''
                _log(
                    db,
                    owner,
                    f'Ein neues Gerät ({name(kind)}) hat {scanned}das richtige Passwort eingegeben '
                    'und möchte sich anmelden.',
                    pin,
                    'pending',
                )
            request = self.requests.ask(kind, via)
            try:
                answered = request['event'].wait(self.confirm_seconds)
            finally:
                self.requests.clear(request)
            if not answered or not request['allow']:
                reason = 'declined' if answered else 'timeout'
                text = 'abgelehnt' if answered else 'nicht bestätigt (keine Antwort in zwei Minuten)'
                with gate.request(), self._sessions.begin() as db:
                    _log(
                        db,
                        owner,
                        f'Anmeldung des neuen Geräts ({name(kind)}) {text}. Nichts wurde gesendet.',
                        pin,
                        'declined',
                    )
                return reason
            port = _free_port()
            with gate.request(), self._sessions.begin() as db:
                own_certificate = get_identity(db, owner, persistent_identity)[0]
                account = {'generation': account_password.adopted(self._sessions)}
                offers = []
                for item in keys.local_keys(db, owner):
                    key, base_url, model = keys._local_key(db, owner, item['name'])
                    offers.append({'name': item['name'], 'key': key, 'base_url': base_url, 'model': model})
            bundle = {
                'v': account_join.VERSION,
                'username': owner,
                'certificate': own_certificate,
                'kind': keys.this_device(),
                'port': port,
                'keys': offers,
                'account': account,
            }

            def commit():
                with gate.request(), self._sessions.begin() as db:
                    save_peer(db, owner, certificate, pin, {}, expected=None, role='listen', host=local, port=port)
                    account_store.mark_account_peer(db, owner, pin, kind)
                    for offer in offers:
                        account_store.set_delivered(db, owner, pin, offer['name'], offer['key'])
                    _log(
                        db,
                        owner,
                        f'Neues Gerät zugelassen: {name(kind)}. Daten und Schlüssel gleichen sich jetzt ab.',
                        pin,
                    )
                if self._wake is not None:
                    self._wake(owner, pin)
                return pin

            return bundle, commit

        return admit

    def show_code(self):
        """A fresh QR link for „Gerät hinzufügen“, or None while joining is not open here.

        Raises OSError when this device has no address in a home network.
        """
        deadline = time.monotonic() + 3
        while self.port is None and time.monotonic() < deadline and self.active():
            time.sleep(0.05)  # The join port opens within a moment of the page being open.
        port = self.port
        if port is None or not self.active():
            return None
        host = discovery_route_source(os.environ.get(LINK_ADDRESS_ENV) or '255.255.255.255')
        return account_join.build_link(host, port, keys.this_device(), self.code.new())

    def _remove_orphans(self):
        """A device that joined but never completed a sync within a day is removed again."""
        owner = self.owner()
        if owner is None:
            return
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        try:
            with gate.request(), self._sessions.begin() as db:
                account_store.init_store(db)
                for pin in account_store.unconfirmed_before(db, owner, cutoff):
                    peer = read_peer(db, owner, pin)
                    if peer is None or remove_peer(db, owner, pin, expected=peer):
                        account_store.forget_peer(db, owner, pin)
                        _log(db, owner, 'Ein angemeldetes Gerät hat sich nie verbunden und wurde wieder entfernt.', pin)
        except (BackupBusy, SQLAlchemyError, ValueError):
            pass

    def close(self):
        self._stopped.set()
        for thread in self._threads:
            thread.join(timeout=2)
        self._close_listener()


# ---------------------------------------------------------------- new device


def apply_join(db, owner, joined, directory=None):
    """Save what the join brought, in the caller's transaction. Returns the other device's pin.

    `directory` (the profile folder) starts this device at the password generation of the other one.
    """
    bundle, identity = joined['bundle'], joined['identity']
    if owner != joined['username']:
        raise ValueError('join belongs to another account')
    own = (identity['certificate'], identity['key'].encode('ascii'), bytes.fromhex(identity['pin']))
    if get_identity(db, owner, lambda: own)[2] != own[2]:
        raise ValueError('this device already has another identity')
    pin = certificate_pin(bundle['certificate'])
    keys._parse_offers({'version': 1, 'device': bundle['kind'], 'offers': bundle['keys']})
    save_peer(
        db,
        owner,
        bundle['certificate'],
        pin,
        {},
        expected=None,
        role='connect',
        host=joined['host'],
        port=bundle['port'],
    )
    kind = bundle['kind']
    account_store.mark_account_peer(db, owner, pin, kind)
    if directory is not None:
        profile_password.set_adopted(directory, bundle['account']['generation'], kind)
    results = keys.receive(db, owner, bundle['keys'], f'vom {name(kind)}', pin=pin, replace=True)
    for offer in bundle['keys']:
        if results.get(offer['name']) in ('stored', 'same'):
            account_store.set_delivered(db, owner, pin, offer['name'], offer['key'])
    _log(db, owner, f'Mit deinem Konto verbunden über {_ARTICLES.get(kind, "das andere Gerät")}.', pin)
    if joined.get('previous'):
        summary = previous_data_text(Path(joined['previous']))
        keys._log(db, owner, 'previous', summary, 'done', pin=pin, domain=keys.SETUP_DOMAIN, lasting=True)
    return pin
