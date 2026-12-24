"""U7: one account on every device; a new device joins with the account password (synthetic data only)."""

import hashlib
import json
import secrets
import socket
import struct
import threading
import time

import bcrypt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from spake2 import SPAKE2_A

import test_assistant_credentials  # noqa: F401  configures the synthetic import settings and synthetic database settings
from myai.base.auth import AuthManager
from myai.base.database import Base, ModelEndpoint, PendingExternalAction
from myai.assistant import _endpoint_id
from myai.app import account_join, account_join_routes, account_join_start, account_store, profile_password
from myai import data_services
from myai.app import device_key_transfer as keys
from myai.app import network
from myai.app.account_join_service import JoinService, apply_join, record_password, watch_passwords
from myai.app.account_join_start import JoinRequest, join_before_start, move_profile_aside
from myai.app.account_join_start import start_join as _start_join
from myai.app.device_gallery_files import DeviceGalleryFiles
from myai.app.device_sync_runner import DeviceSyncRunner
from myai.app.device_sync_store import DeviceIdentity, get_identity, init_store, read_peer
from myai.app.direct_note_session import persistent_identity
from myai.app.device_upload_store import DeviceUploadStore
from myai.app.launcher import run_server
from myai.app.profile_signin import SignIn, decode_account
from myai.services.memory.skills import SkillsManager
from myai.base import secret_storage
from myai.engine.memory import MemoryManager
from myai.engine.upload_handler import UploadHandler

OWNER = 'anna@myai.invalid'
PASSWORD = 'synthetisches-konto-2026'
OPENAI = 'https://api.openai.com/v1'
KEY = 'sk-synthetic-account-0001'
SEARCH_KEY = 'synthetic-brave-account-0002'


class Auth:
    """The parts of the Odysseus auth manager the join reads."""

    def __init__(self, password=PASSWORD):
        self.users = {OWNER: {'password_hash': bcrypt.hashpw(password.encode(), bcrypt.gensalt(4)).decode()}}
        self._sessions = {'synthetic-token': {'username': OWNER, 'expiry': time.time() + 3600}}  # logged in

    def totp_enabled(self, _):
        return False


def _device(root, *, identity=True):
    root.mkdir()
    engine = create_engine(f'sqlite:///{root / "test.sqlite"}')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        init_store(db)
    handler = UploadHandler(str(root), str(root / 'uploads'))
    handler.file_detector = None
    preferences = root / 'user_prefs.json'
    preferences.write_text(json.dumps({'_users': {OWNER: {}}}), encoding='utf-8')
    return {
        'root': root,
        'engine': engine,
        'sessions': sessions,
        'memory': MemoryManager(str(root / 'brain')),
        'uploads': DeviceUploadStore(handler),
        'preferences': preferences,
        'gallery': DeviceGalleryFiles(sessions, root / 'generated_images'),
        'skills': SkillsManager(str(root)),
    }


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'synthetic-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    existing, new = _device(tmp_path / 'pc'), _device(tmp_path / 'phone')
    auth = Auth()
    with existing['sessions'].begin() as db:
        account_store.save_verifier(db, OWNER, auth.users[OWNER]['password_hash'], account_join.new_verifier(PASSWORD))
        db.add(
            ModelEndpoint(
                id=_endpoint_id(OWNER, 'openai'),
                owner=OWNER,
                name='OpenAI',
                base_url=OPENAI,
                api_key=KEY,
                pinned_models=json.dumps(['gpt-synthetic']),
                model_refresh_mode='manual',
            )
        )
        db.add(
            ModelEndpoint(
                id=_endpoint_id(OWNER, 'search-brave'),
                owner=OWNER,
                name='Brave Search',
                base_url='https://api.search.brave.com',
                api_key=SEARCH_KEY,
                is_enabled=False,
            )
        )
    woken = []
    # Any free UDP port: these tests reach the service directly, discovery has its own test.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(('127.0.0.1', 0))
        udp = probe.getsockname()[1]
    service = JoinService(existing['sessions'], auth, wake=lambda *key: woken.append(key), udp_port=udp)
    person = Person(service)
    service.heartbeat()  # The MyAI page is open here.
    _until(lambda: service.port, 'joining opens while the person uses MyAI')
    yield {'existing': existing, 'new': new, 'auth': auth, 'service': service, 'woken': woken, 'person': person}
    person.stop()
    service.close()
    for device in (existing, new):
        device['engine'].dispose()


class Person(threading.Thread):
    """Someone at the existing device who answers the join question („Zulassen“ by default)."""

    def __init__(self, service):
        super().__init__(daemon=True)
        self.service, self.allow, self.asked = service, True, []
        self._stop = threading.Event()
        self.start()

    def run(self):
        while not self._stop.wait(0.02):
            self.service.heartbeat()
            request = self.service.requests.pending()
            if request is not None and self.allow is not None:
                self.asked.append(request['name'])
                self.service.requests.decide(request['id'], self.allow)

    def stop(self):
        self._stop.set()


class Recorder:
    """A client socket that keeps every byte that went over the wire, both ways."""

    def __init__(self, sock):
        self.sock, self.wire = sock, bytearray()

    def sendall(self, data):
        self.wire += data
        self.sock.sendall(data)

    def recv(self, size):
        data = self.sock.recv(size)
        self.wire += data
        return data

    def settimeout(self, value):
        self.sock.settimeout(value)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()


def start_join(*args, **kwargs):
    """After a successful join the existing device still saves it for a moment (other answers come when it is free)."""
    deadline = time.monotonic() + 5
    while True:
        try:
            return _start_join(*args, **kwargs)
        except account_join.Busy:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _here(service):
    return account_join.Found('127.0.0.1', service.port, 'pc', '00' * 8)


def _recording():
    recorders = []

    def connect(address, timeout):
        recorders.append(Recorder(socket.create_connection(address, timeout)))
        return recorders[-1]

    return recorders, connect


def _until(check, what):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(what)


def _frames(wire):
    frames, offset = [], 0
    while offset < len(wire):
        (size,) = struct.unpack('!I', wire[offset : offset + 4])
        frames.append(bytes(wire[offset + 4 : offset + 4 + size]))
        offset += 4 + size
    return frames


def _setup_log(device):
    with device['sessions']() as db:
        return [
            json.loads(row.payload)['summary']
            for row in db.query(PendingExternalAction).filter_by(domain='device_setup', action='join')
        ]


# The join itself ---------------------------------------------------------------


def test_right_password_pairs_both_devices_and_brings_the_keys_sealed(account):
    service, existing, new = account['service'], account['existing'], account['new']
    recorders, connect = _recording()
    joined = start_join(_here(service), PASSWORD, connect=connect)
    assert joined['username'] == OWNER and joined['host'] == '127.0.0.1'
    with new['sessions'].begin() as db:
        pin = apply_join(db, OWNER, joined)
    new_pin = joined['identity']['pin']
    peer = _until(lambda: _read(existing, new_pin), 'the existing device saves the new one')
    # Underneath: the same pinned pairing the manual flow creates, roles fixed by who waits.
    assert (peer['role'], peer['host'], peer['port']) == ('listen', '127.0.0.1', joined['bundle']['port'])
    assert peer['baseline'] == {}
    own = _read(new, pin)
    assert (own['role'], own['host'], own['port']) == ('connect', '127.0.0.1', joined['bundle']['port'])
    with existing['sessions']() as db:
        existing_pin = db.query(DeviceIdentity).filter_by(owner=OWNER).one().pin_hex
        assert account_store.is_account_peer(db, OWNER, new_pin)
    assert existing_pin == pin
    with new['sessions']() as db:
        assert db.query(DeviceIdentity).filter_by(owner=OWNER).one().pin_hex == new_pin
        assert account_store.is_account_peer(db, OWNER, pin)
        stored = {row.name: row.api_key for row in db.query(ModelEndpoint).filter_by(owner=OWNER)}
    assert stored == {'OpenAI': KEY, 'Brave Search': SEARCH_KEY}
    assert account['woken'] == [(OWNER, new_pin)]
    # The request is in the protocol before anything left, then the person's answer.
    assert _setup_log(existing) == [
        'Ein neues Gerät (PC) hat das richtige Passwort eingegeben und möchte sich anmelden.',
        'Neues Gerät zugelassen: PC. Daten und Schlüssel gleichen sich jetzt ab.',
    ]
    assert account['person'].asked == ['PC']
    assert _setup_log(new) == ['Mit deinem Konto verbunden über den PC.']
    # Keys, password and verifier never travel or rest in the clear.
    (recorder,) = recorders
    with existing['sessions']() as db:
        salt, secret = account_store.current_verifier(db, OWNER, account['auth'].users[OWNER]['password_hash'])
    for secret_value in (KEY.encode(), SEARCH_KEY.encode(), PASSWORD.encode(), secret, secret.hex().encode()):
        assert secret_value not in recorder.wire
        for device in (existing, new):
            assert secret_value not in (device['root'] / 'test.sqlite').read_bytes()
    assert salt.hex().encode() in recorder.wire  # The salt is public.


def _read(device, pin):
    with device['sessions']() as db:
        return read_peer(db, OWNER, pin)


def test_wrong_password_is_refused_counted_and_locks_out(account):
    service, existing = account['service'], account['existing']
    now = [1000.0]
    service.lockout = account_join.Lockout(clock=lambda: now[0])
    for _ in range(account_join.Lockout.FREE):
        with pytest.raises(account_join.WrongPassword):
            start_join(_here(service), 'falsches-passwort-1234')
    with pytest.raises(account_join.WrongPassword):
        start_join(_here(service), 'falsches-passwort-1234')
    # Now even the right password waits; the wait doubles with every further wrong guess.
    with pytest.raises(account_join.Locked) as locked:
        start_join(_here(service), PASSWORD)
    assert locked.value.wait == account_join.Lockout.FIRST_WAIT
    assert account_join_start.error_text(locked.value, 'PC') == (
        'Zu viele falsche Versuche. Warte eine Minute und versuch es dann noch einmal.'
    )
    now[0] += account_join.Lockout.FIRST_WAIT
    with pytest.raises(account_join.WrongPassword):
        start_join(_here(service), 'falsches-passwort-1234')
    with pytest.raises(account_join.Locked) as locked:
        start_join(_here(service), PASSWORD)
    assert locked.value.wait == 2 * account_join.Lockout.FIRST_WAIT
    now[0] += 2 * account_join.Lockout.FIRST_WAIT
    start_join(_here(service), PASSWORD)  # The right password resets the count.
    assert service.lockout.wait() == 0

    def paired():
        with existing['sessions']() as db:
            return db.query(account_store.AccountPeer).count()

    assert _until(paired, 'only the right password pairs') == 1


def test_the_transcript_gives_no_offline_test_for_the_password(account):
    """Even the right password cannot be confirmed from what went over the wire."""
    recorders, connect = _recording()
    start_join(_here(account['service']), PASSWORD, connect=connect)
    frames = _frames(recorders[0].wire)
    hello, proof = json.loads(frames[0]), json.loads(frames[2])
    challenge = json.loads(frames[1])
    welcome = json.loads(frames[3])
    assert hello['type'] == 'hello' and challenge['type'] == 'challenge' and welcome['type'] == 'welcome'
    salt = bytes.fromhex(challenge['salt'])
    message_existing = bytes.fromhex(challenge['pake'])
    message_new = bytes.fromhex(proof['pake'])

    def offline_guess(password):
        # Everything an eavesdropper can compute from a candidate and the transcript:
        # a SPAKE2 run with that password against the recorded challenge.
        attacker = SPAKE2_A(
            account_join.verifier(password, salt), idA=b'myai-join new device', idB=b'myai-join existing device'
        )
        attacker.start()
        shared = attacker.finish(message_existing)
        keys_ = account_join._schedule(shared, salt, message_new, message_existing)
        return keys_.confirm_new.hex() == proof['confirm'] or keys_.confirm_existing.hex() == welcome['confirm']

    assert not offline_guess(PASSWORD)
    assert not offline_guess('falsches-passwort-1234')
    # The sealed part looks the same for every password: random to anyone without K.
    assert all(b'certificate' not in frame and b'username' not in frame for frame in frames[4:])
    # Two runs with the same password share nothing but the salt.
    recorders2, connect2 = _recording()
    start_join(_here(account['service']), PASSWORD, connect=connect2)
    again = _frames(recorders2[0].wire)
    assert json.loads(again[1])['pake'] != challenge['pake'] and json.loads(again[2])['pake'] != proof['pake']


def test_a_device_that_does_not_know_the_password_gets_nothing_sealed():
    """A fake "MyAI" in the network answers welcome without knowing the password."""
    listener = socket.create_server(('127.0.0.1', 0))
    received = []

    def fake():
        conn, _ = listener.accept()
        with conn:
            account_join._receive_json(conn)
            salt, secret = account_join.new_verifier('ein-anderes-passwort-99')
            from spake2 import SPAKE2_B

            pake = SPAKE2_B(secret, idA=b'myai-join new device', idB=b'myai-join existing device')
            message = pake.start()
            account_join._send_json(conn, {'v': 1, 'type': 'challenge', 'salt': salt.hex(), 'pake': message.hex()})
            account_join._receive_json(conn)
            account_join._send_json(conn, {'v': 1, 'type': 'welcome', 'confirm': secrets.token_hex(32)})
            conn.settimeout(2)
            try:
                received.append(conn.recv(1024))
            except OSError:
                received.append(b'')

    thread = threading.Thread(target=fake)
    thread.start()
    with pytest.raises(account_join.JoinError) as failed:
        start_join(account_join.Found('127.0.0.1', listener.getsockname()[1], 'pc', '00' * 8), PASSWORD)
    thread.join(5)
    listener.close()
    assert type(failed.value) is account_join.JoinError
    assert received == [b'']  # Not even this device's certificate went out.


def test_a_device_without_a_current_verifier_cannot_be_joined(account):
    service = account['service']
    account['auth'].users[OWNER]['password_hash'] = bcrypt.hashpw(b'neu', bcrypt.gensalt(4)).decode()
    assert service.account() is None  # Password changed: the old verifier no longer counts.
    with pytest.raises(account_join.Unavailable):
        start_join(_here(service), PASSWORD)
    assert 'nicht bereit' in account_join_start.error_text(account_join.Unavailable('x'), 'PC')
    account['auth'].users['zweite@myai.invalid'] = {'password_hash': 'x'}
    assert service.account() is None  # Only a profile with one account answers.


def test_after_the_join_the_existing_sync_brings_the_account_data(account):
    existing, new = account['existing'], account['new']
    from myai.base.database import Note

    with existing['sessions'].begin() as db:
        db.add(Note(id='note-from-pc', owner=OWNER, title='Synthetische Notiz', content='vom PC'))
    joined = start_join(_here(account['service']), PASSWORD)
    with new['sessions'].begin() as db:
        pin = apply_join(db, OWNER, joined)
    new_pin = joined['identity']['pin']
    _until(lambda: _read(existing, new_pin), 'existing device saved the pairing')
    runners = [
        DeviceSyncRunner(
            device['sessions'],
            lambda _: False,
            memory_manager=device['memory'],
            upload_store=device['uploads'],
            preferences_path=device['preferences'],
            gallery_store=device['gallery'],
            skills_manager=device['skills'],
        )
        for device in (existing, new)
    ]
    try:
        for _ in range(400):
            for runner in runners:
                runner.tick()
            if runners[1].result(OWNER, pin) and runners[0].result(OWNER, new_pin):
                break
            time.sleep(0.05)
        else:
            raise AssertionError('the paired sync did not run')
        result = runners[1].result(OWNER, pin)
    finally:
        for runner in runners:
            runner.close()
    with new['sessions']() as db:
        assert db.get(Note, 'note-from-pc').title == 'Synthetische Notiz'
    assert result['peer_device'] == 'pc' and result['keys_received'] == {}  # Keys came with the join already.


# Keys stay in sync within the account -------------------------------------------


def _sync_pair(account):
    existing, new = account['existing'], account['new']
    joined = start_join(_here(account['service']), PASSWORD)
    with new['sessions'].begin() as db:
        pin = apply_join(db, OWNER, joined)
    new_pin = joined['identity']['pin']
    _until(lambda: _read(existing, new_pin), 'existing device saved the pairing')
    runners = {
        name: DeviceSyncRunner(
            device['sessions'],
            lambda _: False,
            memory_manager=device['memory'],
            upload_store=device['uploads'],
            preferences_path=device['preferences'],
            gallery_store=device['gallery'],
            skills_manager=device['skills'],
        )
        for name, device in (('existing', existing), ('new', new))
    }

    def once():
        before = {name: runner.result(OWNER, pin if name == 'new' else new_pin) for name, runner in runners.items()}
        for runner in runners.values():
            runner.wake(OWNER, pin)
            runner.wake(OWNER, new_pin)
        for _ in range(400):
            for runner in runners.values():
                runner.tick()
            after = {name: runner.result(OWNER, pin if name == 'new' else new_pin) for name, runner in runners.items()}
            if all(after[name] and after[name] is not before[name] for name in after):
                return after
            time.sleep(0.05)
        raise AssertionError('no paired sync')

    return runners, once, pin, new_pin


def _set_key(device, key):
    with device['sessions'].begin() as db:
        db.query(ModelEndpoint).filter_by(id=_endpoint_id(OWNER, 'openai')).one().api_key = key


def _key(device):
    with device['sessions']() as db:
        return db.query(ModelEndpoint).filter_by(id=_endpoint_id(OWNER, 'openai')).one().api_key


def test_a_changed_key_reaches_the_other_device_without_a_click_and_then_rests(account):
    runners, once, *_ = _sync_pair(account)
    try:
        once()  # First sync: records; the keys are already there.
        _set_key(account['new'], 'sk-synthetic-new-on-phone')
        results = once()
        assert _key(account['existing']) == 'sk-synthetic-new-on-phone'
        assert results['existing']['keys_received'] == {'openai': 'stored'}
        results = once()
        assert results['existing']['keys_received'] == {} and results['new']['keys_received'] == {}
        # Both changed it since the last session: the connecting device (here the new one) wins on both.
        _set_key(account['new'], 'sk-synthetic-phone-wins')
        _set_key(account['existing'], 'sk-synthetic-pc-loses')
        once()
        assert _key(account['existing']) == _key(account['new']) == 'sk-synthetic-phone-wins'
        results = once()
        assert results['existing']['keys_received'] == {} or results['existing']['keys_received'] == {'openai': 'same'}
        results = once()
        assert results['existing']['keys_received'] == {} and results['new']['keys_received'] == {}
    finally:
        for runner in runners.values():
            runner.close()


def test_the_key_of_a_service_follows_once_the_other_device_has_the_add_on(account, monkeypatch):
    """A device without the add-on refuses the key of its service; when it gets the add-on later, the key still comes."""
    spec = data_services.Service('messdienst', 'Messdienst', None, base_url='https://messdienst.example')
    monkeypatch.setitem(data_services.SERVICES, 'messdienst', spec)
    name, row_id = 'messdienst-datenquelle', _endpoint_id(OWNER, 'data-messdienst')
    there, real = {'yes': False}, keys.receive

    def receive(db, owner, offers, source, **options):
        known = [offer for offer in offers if there['yes'] or offer['name'] != name]
        refused = {offer['name']: 'refused' for offer in offers if offer not in known}
        return real(db, owner, known, source, **options) | refused

    monkeypatch.setattr(keys, 'receive', receive)
    runners, once, *_ = _sync_pair(account)
    try:
        once()
        with account['new']['sessions'].begin() as db:
            db.add(ModelEndpoint(id=row_id, owner=OWNER, name='Messdienst', base_url=spec.base_url,
                                 api_key='synthetic-service-key', is_enabled=False))  # fmt: skip
        assert once()['existing']['keys_received'] == {name: 'refused'}
        with account['existing']['sessions'].begin() as db:  # refused with every session: never a line in the protocol
            before = db.query(PendingExternalAction).count()
            offer = {'name': name, 'key': 'synthetic-service-key', 'base_url': 'https://other.example', 'model': ''}
            assert real(db, OWNER, [offer], 'vom Handy') == {name: 'refused'}
            assert db.query(PendingExternalAction).count() == before
        there['yes'] = True
        assert once()['existing']['keys_received'] == {name: 'stored'}
        with account['existing']['sessions']() as db:
            assert db.get(ModelEndpoint, row_id).api_key == 'synthetic-service-key'
        assert once()['existing']['keys_received'] == {}
    finally:
        for runner in runners.values():
            runner.close()


def test_a_hand_paired_device_still_needs_a_click_for_keys(account):
    """The developer flow keeps U6: no account peer, nothing goes without a click."""
    with account['existing']['sessions']() as db:
        assert keys._changed_for_account(db, OWNER, 'a' * 64) == ['openai', 'brave-search']
        assert not account_store.is_account_peer(db, OWNER, 'a' * 64)


# The verifier follows the password ------------------------------------------------


def test_the_verifier_follows_checked_and_changed_passwords(tmp_path, account):
    sessions = account['existing']['sessions']
    auth = AuthManager(str(tmp_path / 'auth.json'))
    watch_passwords(auth, sessions)
    assert auth.setup(OWNER, PASSWORD)

    def verifier():
        with sessions() as db:
            return account_store.current_verifier(db, OWNER, auth.users[OWNER]['password_hash'])

    first = _until(verifier, 'setup records the verifier')
    assert first[1] == account_join.verifier(PASSWORD, first[0])
    assert auth.verify_password(OWNER, PASSWORD)
    time.sleep(0.3)
    assert verifier() == first  # Same password hash: not recomputed.
    assert auth.change_password(OWNER, PASSWORD, 'ein-neues-passwort-2027')
    second = _until(verifier, 'a changed password gets a new verifier')
    assert second[1] == account_join.verifier('ein-neues-passwort-2027', second[0])
    assert not auth.verify_password(OWNER, 'falsch-falsch-falsch')
    record_password(sessions, OWNER, PASSWORD, auth.users[OWNER]['password_hash'])
    assert verifier() == second  # The hash decides, not whoever calls.


def test_the_slow_verifier_is_made_outside_the_backup_gate(account, monkeypatch):
    """scrypt takes seconds on a busy device; a backup started meanwhile must not find MyAI busy."""
    from myai.app.backup_gate import gate

    sessions = account['existing']['sessions']
    held = []
    made = account_join.new_verifier

    def slow(password):
        held.append(gate._readers)
        return made(password)

    monkeypatch.setattr(account_join, 'new_verifier', slow)
    record_password(sessions, OWNER, 'ein-anderes-passwort-2027', 'synthetic-other-hash')
    assert held == [0]
    with sessions() as db:
        salt, secret = account_store.current_verifier(db, OWNER, 'synthetic-other-hash')
    assert secret == account_join.verifier('ein-anderes-passwort-2027', salt)


# The start dialogs and the replace path ------------------------------------------


def test_join_before_start_searches_asks_and_returns_the_account(monkeypatch):
    found = account_join.Found('192.168.1.20', 4242, 'pc', '00' * 8)
    rounds = iter([[], [(found, 'PC')], [(found, 'PC')], [(found, 'PC')]])
    monkeypatch.setattr(account_join_start, 'discover_and_name', lambda **_: next(rounds))
    attempts = []

    def fake_join(item, password, *, code=None):
        assert code is None
        attempts.append(password)
        if password != PASSWORD:
            raise account_join.WrongPassword('x')
        return {'username': OWNER, 'host': item.host, 'bundle': {}, 'identity': {}}

    monkeypatch.setattr(account_join_start, 'start_join', fake_join)
    asked = []
    answers = iter(['', 'falsches-passwort', PASSWORD])

    def ask(device, message):
        asked.append((device, message))
        return next(answers)

    signin = join_before_start(ask, replace=True)
    assert isinstance(signin, SignIn) and signin.new_username == OWNER and signin.join['host'] == '192.168.1.20'
    assert attempts == ['falsches-passwort', PASSWORD]
    warning = account_join_start.REPLACE_WARNING
    assert asked[0][0] is None and asked[0][1].startswith(warning) and 'Kein MyAI gefunden' in asked[0][1]
    assert 'selben WLAN' in asked[0][1]
    assert asked[1] == ('PC', warning)
    assert asked[2] == (
        'PC',
        f'{warning} Das Passwort passt nicht. Nimm dasselbe Passwort wie auf deinem anderen Gerät.',
    )
    monkeypatch.setattr(account_join_start, 'discover_and_name', lambda **_: [])
    assert join_before_start(lambda *_: None) is None  # Zurück


def test_replacing_moves_this_devices_data_aside_and_deletes_nothing(tmp_path):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    for name in ('.myai-local-assistant-v1', '.myai-runtime.lock', 'app.db', '.myai-database-key', 'auth.json'):
        (profile / name).write_text(name)
    (profile / 'uploads').mkdir()
    (profile / 'uploads' / 'bild.png').write_text('x')
    aside = move_profile_aside(profile)
    assert sorted(item.name for item in profile.iterdir()) == ['.myai-local-assistant-v1', '.myai-runtime.lock']
    assert aside.parent == tmp_path and aside.name.startswith('assistant-vorher-')
    assert sorted(item.name for item in aside.iterdir()) == ['.myai-database-key', 'app.db', 'auth.json', 'uploads']
    assert (aside / 'uploads' / 'bild.png').read_text() == 'x'
    from myai.app.brain_database import needs_protected_setup

    assert needs_protected_setup(profile)  # Ready for a new protected profile with the account.


def test_the_join_travels_to_the_server_with_the_account(monkeypatch):
    joined = {'username': OWNER, 'host': '192.168.1.20', 'bundle': {'keys': []}, 'identity': {'pin': 'a' * 64}}
    signin = decode_account(json.dumps({'username': OWNER, 'password': PASSWORD, 'join': joined}).encode())
    assert signin.join == joined and signin.new_username == OWNER
    assert 'join' not in repr(signin) or joined['host'] not in repr(signin)
    with pytest.raises(ValueError):
        decode_account(json.dumps({'username': OWNER, 'password': PASSWORD, 'join': {'username': 'x'}}).encode())
    written = []

    class Child:
        stdin = type('Pipe', (), {'write': written.append, '__enter__': lambda s: s, '__exit__': lambda *a: None})()
        returncode = 0

        def poll(self):
            return 0

    monkeypatch.setattr('subprocess.Popen', lambda *a, **k: Child())
    monkeypatch.setattr('myai.app.launcher._stop_child', lambda process: None)
    run_server({}, 8765, database_password=signin)
    assert json.loads(written[0]) == {'username': OWNER, 'password': PASSWORD, 'join': joined}


# The first-start routes in the browser ---------------------------------------------


def test_first_start_routes_join_without_showing_an_address(account, tmp_path, monkeypatch):
    new = account['new']
    app = FastAPI()
    app.include_router(account_join_routes.public_router)
    app.state.auth_manager = AuthManager(str(tmp_path / 'new-auth.json'))
    monkeypatch.setattr(account_join_routes, 'SessionLocal', new['sessions'])
    monkeypatch.setattr(account_join_routes, 'discover_and_name', lambda **_: [(_here(account['service']), 'PC')])
    monkeypatch.setattr(
        account_join_routes, '_guarded_connect', lambda address, timeout: socket.create_connection(address, timeout)
    )
    client = TestClient(app)
    found = client.post('/api/auth/myai-join/search').json()
    assert [device['name'] for device in found['devices']] == ['PC']
    assert '127.0.0.1' not in json.dumps(found) and str(account['service'].port) not in json.dumps(found)
    device = found['devices'][0]['id']
    wrong = client.post('/api/auth/myai-join', json={'device': device, 'password': 'falsches-passwort-1'})
    assert wrong.status_code == 401 and wrong.json()['detail'].startswith('Das Passwort passt nicht.')
    assert not app.state.auth_manager.is_configured
    joined = client.post('/api/auth/myai-join', json={'device': device, 'password': PASSWORD})
    assert joined.status_code == 200, joined.text
    assert joined.json() == {'username': OWNER, 'device': 'PC'}
    assert app.state.auth_manager.verify_password(OWNER, PASSWORD)
    assert _key(new) == KEY
    # Only on the first start.
    again = client.post('/api/auth/myai-join/search')
    assert again.status_code == 409 and 'schon ein Konto' in again.json()['detail']


def test_discovery_packets_pass_the_network_guard_only_in_their_shape():

    nonce = b'n' * 16
    assert network._discovery_packet_kind(account_join.query_packet(nonce)) == ('query', network.JOIN_DISCOVERY_PORT)
    assert network._discovery_packet_kind(account_join.response_packet(nonce, 1, 'pc', b'i' * 8)) == ('response', None)
    assert network._discovery_packet_kind(b'MYAJ\x01\x01' + b'x' * 40) is None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        with pytest.raises(PermissionError):
            network.send_discovery_packet(sock, account_join.query_packet(nonce), ('127.0.0.1', network.DISCOVERY_PORT))
        with pytest.raises(PermissionError):
            network.send_discovery_packet(
                sock, account_join.query_packet(nonce), ('8.8.8.8', network.JOIN_DISCOVERY_PORT)
            )


def test_digests_never_contain_a_key():
    digest = account_store.key_digest('ab' * 32, 'openai', KEY)
    assert KEY not in digest and len(digest) == 64
    assert digest != account_store.key_digest('cd' * 32, 'openai', KEY)  # Bound to one device.
    assert hashlib.sha256(KEY.encode()).hexdigest() != digest


def test_a_changed_password_also_opens_the_protected_profile(tmp_path, account, monkeypatch):
    from fastapi import HTTPException

    from myai.app import brain_database, brain_key

    database_key = secrets.token_bytes(32)
    identity = secrets.token_bytes(16)
    (tmp_path / brain_database.KEY_FILE).write_bytes(brain_key.wrap(database_key, identity, PASSWORD))
    monkeypatch.setattr(brain_database, '_database', (tmp_path / brain_database.DB_NAME, None))
    auth = AuthManager(str(tmp_path / 'auth.json'))
    watch_passwords(auth, account['existing']['sessions'])
    assert auth.setup(OWNER, PASSWORD)
    with pytest.raises(HTTPException) as short:
        auth.change_password(OWNER, PASSWORD, 'kurz-1234')  # Enough for the web login, too short for the key.
    assert '12 Zeichen' in short.value.detail
    assert not auth.change_password(OWNER, 'falsches-passwort-1', 'ein-neues-passwort-2027')
    assert auth.change_password(OWNER, PASSWORD, 'ein-neues-passwort-2027')
    envelope = (tmp_path / brain_database.KEY_FILE).read_bytes()
    assert brain_key.unwrap(envelope, identity, 'ein-neues-passwort-2027') == database_key
    with pytest.raises(ValueError):
        brain_key.unwrap(envelope, identity, PASSWORD)  # The old password no longer opens it.
    assert auth.verify_password(OWNER, 'ein-neues-passwort-2027')
    assert not (tmp_path / (brain_database.KEY_FILE + '.tmp')).exists()


# Review fixes ------------------------------------------------------------------


def test_lockout_decays_switches_off_survives_a_restart_and_leaving_early_does_not_count(account):
    now = [10_000.0]
    store = {}
    lockout = account_join.Lockout(
        clock=lambda: now[0], load=lambda: dict(store or {'failures': 0, 'last': 0.0, 'off': False}), save=store.update
    )
    for _ in range(account_join.Lockout.FREE + 2):
        lockout.failed()
    assert lockout.wait() == 2 * account_join.Lockout.FIRST_WAIT
    now[0] += account_join.Lockout.DECAY  # A day without attempts: back to the free amount, not to zero.
    assert lockout.state()['failures'] == account_join.Lockout.FREE and lockout.wait() == 0
    for _ in range(account_join.Lockout.SWITCH_OFF):
        lockout.failed()
    assert lockout.disabled() and lockout.wait() == 0
    now[0] += 10 * account_join.Lockout.DECAY
    assert lockout.disabled()  # Off stays off until the person turns it back on.
    lockout.enable()
    assert not lockout.disabled() and lockout.state()['failures'] == 0
    # The service keeps the count in the profile database: a restart does not reset it.
    service = account['service']
    service.lockout.failed()
    service.lockout.failed()
    again = JoinService(account['existing']['sessions'], account['auth'], udp_port=0)
    try:
        assert again.lockout.state()['failures'] == 2
    finally:
        again.close()
    fresh = account_join.Lockout()
    salt, secret = account_join.new_verifier(PASSWORD)
    client, server = socket.socketpair()
    worker = threading.Thread(
        target=lambda: pytest.raises(
            account_join.JoinError, account_join.answer, server, salt=salt, secret=secret, lockout=fresh, admit=None
        )
    )
    worker.start()
    account_join._send_json(client, {'v': 1, 'type': 'hello'})
    assert account_join._receive_json(client)['type'] == 'challenge'
    client.close()  # Gone before any proof: nothing to learn, nothing to count.
    worker.join(5)
    assert fresh.state()['failures'] == 0


def test_switched_off_joining_says_how_to_turn_it_back_on_and_is_in_the_protocol(account):
    service = account['service']
    now = [time.time()]
    service.lockout._clock = lambda: now[0]
    for _ in range(account_join.Lockout.SWITCH_OFF):
        now[0] += account_join.Lockout.LONGEST_WAIT + 1  # every wait already over, within a day
        with pytest.raises(account_join.WrongPassword):
            start_join(_here(service), 'falsches-passwort-1234')
    service.lockout._clock = time.time
    assert service.lockout.disabled()
    _until(lambda: service.port is None, 'switched off: the join port closes')
    with account['existing']['sessions']() as db:
        rows = [
            json.loads(row.payload)['summary']
            for row in db.query(PendingExternalAction).filter_by(domain='device_setup')
        ]
    assert (
        rows.count('Ein Gerät hat versucht, sich mit einem falschen Passwort anzumelden.')
        == account_join.Lockout.SWITCH_OFF
    )
    assert any(row.startswith('Anmelden neuer Geräte ausgeschaltet') for row in rows)
    text = account_join_start.error_text(account_join.SwitchedOff('x'), 'PC')
    assert '„Gerät hinzufügen“ wieder ein' in text
    service.lockout.enable()
    service.heartbeat()
    _until(lambda: service.port, 'turned back on: the port opens again')
    with pytest.raises(OSError):  # eleven hellos from one address in a minute: the next is not answered
        start_join(_here(service), PASSWORD)
    service._hellos.clear()
    start_join(_here(service), PASSWORD)


class _SlowRelease:
    """The device's busy lock on a loaded machine: letting go takes a moment."""

    def __init__(self):
        self._lock = threading.Lock()

    def acquire(self, blocking=True):
        return self._lock.acquire(blocking)

    def release(self):
        time.sleep(0.3)
        self._lock.release()


def test_the_answer_comes_only_once_the_device_is_free_again(account):
    # Under load the existing device said „wrong“ (or „declined“) before it let go of the attempt:
    # the right password typed at once was then refused as „another device is signing in“.
    service, person = account['service'], account['person']
    service.lockout.busy = _SlowRelease()
    with pytest.raises(account_join.WrongPassword):
        _start_join(_here(service), 'falsches-passwort-1234')
    person.allow = False
    with pytest.raises(account_join.Declined):
        _start_join(_here(service), PASSWORD)
    person.allow = True
    assert _start_join(_here(service), PASSWORD)['username'] == OWNER  # no retry on Busy here


def test_nothing_leaves_without_zulassen_and_every_answer_is_in_the_protocol(account):
    service, existing, person = account['service'], account['existing'], account['person']
    person.allow = False
    with pytest.raises(account_join.Declined) as declined:
        start_join(_here(service), PASSWORD)
    assert declined.value.reason == 'declined'
    assert account_join_start.error_text(declined.value, 'PC') == 'Auf „PC“ wurde die Anmeldung abgelehnt.'
    person.allow = None  # Nobody answers.
    service.confirm_seconds = 0.5
    with pytest.raises(account_join.Declined) as timeout:
        start_join(_here(service), PASSWORD)
    assert timeout.value.reason == 'timeout' and 'Zulassen' in account_join_start.error_text(timeout.value, 'PC')
    with existing['sessions']() as db:
        assert db.query(account_store.AccountPeer).count() == 0  # nothing saved
    assert _setup_log(existing) == [
        'Ein neues Gerät (PC) hat das richtige Passwort eingegeben und möchte sich anmelden.',
        'Anmeldung des neuen Geräts (PC) abgelehnt. Nichts wurde gesendet.',
        'Ein neues Gerät (PC) hat das richtige Passwort eingegeben und möchte sich anmelden.',
        'Anmeldung des neuen Geräts (PC) nicht bestätigt (keine Antwort in zwei Minuten). Nichts wurde gesendet.',
    ]


def test_joining_is_open_only_while_someone_is_logged_in_with_the_page_open(account):
    service = account['service']
    account['person'].stop()
    service._ui_seconds = 0.3  # page gone
    service._active = (0.0, False)
    _until(lambda: service.port is None, 'no page: the join port closes')
    service._ui_seconds = 90
    service.heartbeat()
    _until(lambda: service.port, 'the page is back')
    account['auth']._sessions.clear()  # logged out
    service._active = (0.0, False)
    _until(lambda: service.port is None, 'logged out: the join port closes')


def test_hellos_are_rate_limited_and_idle_connections_do_not_block(account):
    service = account['service']
    idle = [socket.create_connection(('127.0.0.1', service.port))]  # says nothing
    start_join(_here(service), PASSWORD)  # still served
    for conn in idle:
        conn.close()
    service._hellos.clear()
    answered = 0
    for _ in range(account_join_start.MAX_TRIES_PER_DEVICE + 8):
        try:
            with socket.create_connection(('127.0.0.1', service.port), 2) as conn:
                account_join._send_json(conn, {'v': 1, 'type': 'hello'})
                conn.settimeout(2)
                if conn.recv(4):
                    answered += 1
        except OSError:
            pass
    assert answered <= 10


def test_a_point_off_the_curve_is_a_failed_attempt_not_a_crash():
    salt, secret = account_join.new_verifier(PASSWORD)
    lockout = account_join.Lockout()
    client, server = socket.socketpair()
    errors = []
    worker = threading.Thread(
        target=lambda: errors.append(
            _raises(account_join.answer, server, salt=salt, secret=secret, lockout=lockout, admit=None)
        )
    )
    worker.start()
    account_join._send_json(client, {'v': 1, 'type': 'hello'})
    account_join._receive_json(client)
    account_join._send_json(client, {'v': 1, 'type': 'proof', 'pake': ('41' + 'ff' * 32), 'confirm': '00' * 32})
    worker.join(5)
    assert errors == [account_join.JoinError] and lockout.state()['failures'] == 1
    pake = SPAKE2_A(b'x' * 32)
    pake.start()
    with pytest.raises(account_join.JoinError):
        account_join._finish(pake, b'B' + b'\xff' * 32)


def _raises(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return type(exc)
    return None


def test_wrong_passwords_against_one_device_question_that_device():
    assert 'mehrmals' not in account_join_start.error_text(account_join.WrongPassword('x'), 'PC', wrong_before=1)
    text = account_join_start.error_text(account_join.WrongPassword('x'), 'PC', wrong_before=2)
    assert 'Ist das wirklich dein MyAI?' in text


def test_a_short_or_too_long_password_is_explained_before_asking_the_other_device():
    assert 'weniger als 12 Zeichen' in account_join_start.password_problem('kurz-123', protected=True)
    assert account_join_start.password_problem('kurz-123', protected=False) is None
    assert 'zu lang' in account_join_start.password_problem('ä' * 40, protected=False)


def test_a_joined_device_that_never_connects_is_removed_after_a_day(account):
    from datetime import datetime, timedelta

    service, existing = account['service'], account['existing']
    joined = start_join(_here(service), PASSWORD)
    pin = joined['identity']['pin']
    _until(lambda: _read(existing, pin), 'saved')
    service._remove_orphans()
    assert _read(existing, pin) is not None  # Not yet a day.
    with existing['sessions'].begin() as db:
        db.get(account_store.AccountPeer, (OWNER, pin)).joined_at = datetime.now() - timedelta(days=2)
    service._remove_orphans()
    assert _read(existing, pin) is None
    with existing['sessions']() as db:
        assert not account_store.is_account_peer(db, OWNER, pin)


def test_the_new_side_rolls_back_the_account_if_saving_fails(account, tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(account_join_routes.public_router)
    app.state.auth_manager = AuthManager(str(tmp_path / 'rollback-auth.json'))
    monkeypatch.setattr(account_join_routes, 'SessionLocal', account['new']['sessions'])
    monkeypatch.setattr(account_join_routes, 'discover_and_name', lambda **_: [(_here(account['service']), 'PC')])
    monkeypatch.setattr(
        account_join_routes, '_guarded_connect', lambda address, timeout: socket.create_connection(address, timeout)
    )
    monkeypatch.setattr(account_join_routes, 'apply_join', lambda *_: (_ for _ in ()).throw(ValueError('x')))
    client = TestClient(app)
    device = client.post('/api/auth/myai-join/search').json()['devices'][0]['id']
    failed = client.post('/api/auth/myai-join', json={'device': device, 'password': PASSWORD})
    assert failed.status_code == 500 and failed.json()['detail'].startswith('Die Anmeldung bei „PC“')
    assert not app.state.auth_manager.is_configured  # no account without its pairing


def test_android_replace_needs_this_devices_password_and_moves_safely(tmp_path, monkeypatch):
    from myai.app import brain_database, brain_key

    profile = tmp_path / 'myai-data'
    profile.mkdir()
    (profile / 'app.db').write_text('alt')
    identity = secrets.token_bytes(16)
    (profile / '.myai-database-key').write_bytes(
        brain_key.wrap(secrets.token_bytes(32), identity, 'geraete-passwort-1')
    )
    opened = []
    monkeypatch.setattr(brain_database, 'profile_mode', lambda *_, **__: 'encrypted')
    monkeypatch.setattr(brain_database, '_open_profile', lambda directory, password, create: opened.append(create))
    signin = SignIn(PASSWORD, OWNER, {'username': OWNER})
    links = []
    monkeypatch.setattr(
        account_join_start,
        'join_before_start',
        lambda ask, replace, notice=None, link=None: links.append(link) or signin,
    )
    errors = []

    def prompt(create, error):
        errors.append(error)
        return answers.pop(0)

    answers = [JoinRequest(replace=True, current='falsches-geraetepasswort'), None]
    with pytest.raises(brain_database.UnlockCancelled):
        brain_database._prepare_android(profile, prompt, lambda *_: PASSWORD)
    assert errors[1].startswith('Dein jetziges MyAI-Passwort stimmt nicht.') and (profile / 'app.db').exists()
    answers = [JoinRequest(replace=True, current='geraete-passwort-1')]
    result = brain_database._prepare_android(profile, prompt, lambda *_: PASSWORD)
    assert result is signin and opened == [True] and not (profile / 'app.db').exists()
    (aside,) = [item for item in tmp_path.iterdir() if item.name.startswith('myai-data-vorher-')]
    assert (aside / 'app.db').read_text() == 'alt' and signin.join['previous'] == str(aside)
    text = account_join_start.previous_data_text(aside)
    assert aside.name in text and 'löscht sie nicht' in text
    # U7 QR: the link that opened MyAI goes on to the sign-in dialog.
    (profile / 'app.db').write_text('neu')
    links.clear()
    answers = [JoinRequest(link='myai://anmelden?v=1')]
    assert brain_database._prepare_android(profile, prompt, lambda *_: PASSWORD) is signin
    assert links == ['myai://anmelden?v=1']


def test_an_interrupted_move_goes_back(tmp_path, monkeypatch):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    for name in ('app.db', 'auth.json', 'zz-last'):
        (profile / name).write_text(name)
    original = type(profile).rename

    def failing(self, target):
        if self.name == 'zz-last':
            raise OSError('disk')
        return original(self, target)

    monkeypatch.setattr(type(profile), 'rename', failing)
    with pytest.raises(ValueError) as failed:
        move_profile_aside(profile)
    monkeypatch.undo()
    assert str(failed.value) == account_join_start.MOVE_FAILED
    assert sorted(item.name for item in profile.iterdir()) == ['app.db', 'auth.json', 'zz-last']
    assert [item.name for item in tmp_path.iterdir()] == ['assistant']
    # A crash in the middle: the next start puts everything back.
    partial = tmp_path / 'assistant-vorher-20261202-120000.partial'
    partial.mkdir()
    (partial / '.myai-move-from').write_text('assistant')
    (profile / 'app.db').rename(partial / 'app.db')
    account_join_start.recover_profile_move(profile)
    assert (profile / 'app.db').read_text() == 'app.db' and not partial.exists()


def test_discovery_answers_only_while_joining_is_open_and_says_only_where(account, monkeypatch):
    service = account['service']
    # An own port, so a MyAI or browser check running on this machine never answers instead.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(network, 'JOIN_DISCOVERY_PORT', port)
    monkeypatch.setattr(account_join, 'JOIN_DISCOVERY_PORT', port)
    try:
        responder = JoinService(account['existing']['sessions'], account['auth'], udp_port=port)
    except OSError:
        pytest.skip('loopback unavailable')
    responder.heartbeat()
    found = _until(lambda: account_join_start.discover_and_name(address='127.0.0.1', timeout=0.5), 'discovery')
    try:
        assert [(item.host, item.port, label) for item, label in found] == [('127.0.0.1', responder.port, 'PC')]
        monkeypatch.setattr(responder, 'active', lambda: False)
        time.sleep(1.2)
        assert account_join_start.discover_and_name(address='127.0.0.1', timeout=0.5) == []
    finally:
        responder.close()
    assert service.port != responder.port
    nonce = b'n' * 16
    packet = account_join.response_packet(nonce, 4242, 'phone', b'i' * 8)
    assert account_join.parse_response(packet, nonce, '192.168.1.20').kind == 'phone'
    assert account_join.parse_response(packet, nonce, '8.8.8.8') is None  # Only private senders.
    assert account_join.parse_response(packet, b'x' * 16, '192.168.1.20') is None


# One password everywhere -------------------------------------------------------

NEW_PASSWORD = 'neues-konto-passwort-2027'
LATER_PASSWORD = 'noch-ein-passwort-2028'
PIN_A, PIN_B, PIN_C, PIN_X = ('a' * 64, 'b' * 64, 'c' * 64, 'e' * 64)


def _envelope_for(folder, password=PASSWORD, *, protected=True):
    """A synthetic device folder: envelope (if protected) and auth.json; returns its database key."""
    from myai.app import brain_key

    database_key = secrets.token_bytes(32)
    if protected:
        (folder / profile_password.KEY_FILE).write_bytes(
            brain_key.wrap(database_key, secrets.token_bytes(16), password)
        )
    hash_ = bcrypt.hashpw(password.encode(), bcrypt.gensalt(4)).decode()
    (folder / 'auth.json').write_text(json.dumps({'users': {OWNER: {'password_hash': hash_}}}))
    return database_key


def _record(target_folder, generation, old, new, *, sender=PIN_A, target=PIN_C, device='pc', account=OWNER):
    unlock = profile_password.unlock_info(target_folder)
    return profile_password.make_record(account, generation, sender, device, target, unlock, old, new)


def _give(folder, records, sender=PIN_A, target=PIN_C):
    return profile_password.add_records(folder, records, account=OWNER, own_pin=target, sender_pin=sender)


def _opens_with(folder, password):
    return profile_password._opens(folder / profile_password.KEY_FILE, password)


def _protocol(device, action):
    with device['sessions']() as db:
        return [
            json.loads(row.payload)['summary']
            for row in db.query(PendingExternalAction).filter_by(domain='device_setup', action=action)
        ]


def test_a_record_holds_no_password_and_is_bound_to_its_place(tmp_path):
    _envelope_for(tmp_path)
    record = _record(tmp_path, 2, PASSWORD, NEW_PASSWORD)
    stored = json.dumps(record).encode()
    assert PASSWORD.encode() not in stored and NEW_PASSWORD.encode() not in stored
    k_new = profile_password.derive(profile_password.unlock_info(tmp_path), NEW_PASSWORD)
    k_old = profile_password.open_record(record, k_new)
    assert k_old == profile_password.derive(profile_password.unlock_info(tmp_path), PASSWORD)
    assert PASSWORD.encode() not in k_old  # a derived key, never the old password itself
    for changed in ({'generation': 3}, {'account': 'mallory@myai.invalid'}, {'sender': PIN_X}, {'target': PIN_B}):
        with pytest.raises(ValueError):
            profile_password.open_record({**record, **changed}, k_new)
    assert not profile_password.valid_record({key: value for key, value in record.items() if key != 'ct'})
    assert not profile_password.valid_record({**record, 'generation': 2**62})


def test_a_password_changed_on_one_device_opens_the_other_at_its_next_unlock(account, monkeypatch):
    from myai.app import account_password, brain_database

    existing, new = account['existing'], account['new']
    _envelope_for(existing['root'])
    keys_new = _envelope_for(new['root'])
    for device in (existing, new):
        account_password.configure(device['sessions'], device['root'])
    runners, once, *_ = _sync_pair(account)
    try:
        once()  # the devices learn each other's unlock salt
        with existing['sessions']() as db:
            assert all(row.unlock_salt for row in db.query(account_store.AccountPeer))
        # The password changes on the PC through the real change.
        monkeypatch.setattr(brain_database, '_database', (existing['root'] / brain_database.DB_NAME, None))
        auth = AuthManager(str(existing['root'] / 'auth.json'))
        watch_passwords(auth, existing['sessions'])
        assert auth.change_password(OWNER, PASSWORD, NEW_PASSWORD)
        once()
        for folder in (existing['root'], new['root']):
            for path in folder.rglob('*'):
                if path.is_file():
                    data = path.read_bytes()
                    assert PASSWORD.encode() not in data and NEW_PASSWORD.encode() not in data
        assert [record['generation'] for record in profile_password.newer(new['root'])] == [1]
        assert any('auf „PC“ geändert' in line for line in _protocol(new, 'password'))
        # Until it is typed here, the phone's own password keeps working, with one plain notice.
        assert profile_password.prepare_unlock(new['root'], PASSWORD) == 'ok-newer'
        assert profile_password.newer_notice(new['root']) == (
            'Dein MyAI-Passwort wurde auf „PC“ geändert. Gib beim nächsten Mal das neue ein, dann gilt es auch hier.'
        )
        assert profile_password.prepare_unlock(new['root'], NEW_PASSWORD) == 'changed'
        profile_password.confirm_open(new['root'])
        assert _opens_with(new['root'], NEW_PASSWORD) == keys_new
        assert profile_password.account_password_matches(new['root'], NEW_PASSWORD)
        assert profile_password.prepare_unlock(new['root'], PASSWORD) == 'old'
        assert profile_password.newer(new['root']) == []  # dropped on adoption
        once()  # the phone says it has generation 1: the PC stops sending
        with existing['sessions']() as db:
            assert db.query(account_store.PasswordRecordOut).count() == 0
    finally:
        for runner in runners.values():
            runner.close()


def test_a_device_several_changes_behind_walks_back_with_one_key_derivation(tmp_path, monkeypatch):
    _envelope_for(tmp_path)
    first = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A)
    second = _record(tmp_path, 2, NEW_PASSWORD, LATER_PASSWORD, sender=PIN_B, device='phone')
    _give(tmp_path, [first], sender=PIN_A)
    _give(tmp_path, [second], sender=PIN_B)
    derivations = []
    original = profile_password.derive
    monkeypatch.setattr(profile_password, 'derive', lambda *args: derivations.append(1) or original(*args))
    assert profile_password.prepare_unlock(tmp_path, LATER_PASSWORD) == 'changed'
    assert len(derivations) == 1
    profile_password.confirm_open(tmp_path)
    assert profile_password.load(tmp_path)['adopted'] == 2 and _opens_with(tmp_path, LATER_PASSWORD)


def test_probe_garbage_forged_and_huge_records_never_lock_out_or_block(tmp_path):
    _envelope_for(tmp_path)
    garbage = [{'generation': 5}, {'generation': 'x', 'ct': ''}, 'nonsense', None]
    forged = _record(tmp_path, 3, 'geratenes-altes-passwort', 'angreifer-passwort-1', sender=PIN_X)
    huge = _record(tmp_path, 2**62 - 1, 'kein-echtes-passwort', 'angreifer-passwort-2', sender=PIN_X)
    assert _give(tmp_path, [*garbage, forged, huge], sender=PIN_X) == [forged, huge]
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok-newer'  # never locked out
    for attacker in ('angreifer-passwort-1', 'angreifer-passwort-2'):
        assert profile_password.prepare_unlock(tmp_path, attacker) == 'wrong'  # never opens
    real = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A)
    assert _give(tmp_path, [real], sender=PIN_A) == [real]  # a huge generation blocks nothing
    assert profile_password.prepare_unlock(tmp_path, NEW_PASSWORD) == 'changed'


def test_probe_a_junk_filling_peer_cannot_block_a_real_change_from_another_device(tmp_path):
    _envelope_for(tmp_path)
    junk = [
        _record(tmp_path, n, f'altes-{n:03d}-passwort', f'junk-{n:03d}-passwort', sender=PIN_X) for n in range(1, 40)
    ]
    _give(tmp_path, junk, sender=PIN_X)
    # It cannot speak for another device either: a record claiming the PC as sender is refused.
    claimed = _record(tmp_path, 1, 'geratenes-altes-passwort', 'angreifer-passwort-1', sender=PIN_A)
    assert _give(tmp_path, [claimed], sender=PIN_X) == []
    real = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A)
    assert _give(tmp_path, [real], sender=PIN_A) == [real]
    assert profile_password.prepare_unlock(tmp_path, NEW_PASSWORD) == 'changed'


def test_probe_replays_and_rival_generations_change_nothing_that_unlocks(tmp_path):
    database_key = _envelope_for(tmp_path)
    real = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A)
    rival = _record(tmp_path, 1, 'geratenes-altes-passwort', 'angreifer-passwort-1', sender=PIN_X, device='phone')
    _give(tmp_path, [real], sender=PIN_A)
    _give(tmp_path, [rival], sender=PIN_X)
    assert profile_password.prepare_unlock(tmp_path, 'angreifer-passwort-1') == 'wrong'
    assert profile_password.prepare_unlock(tmp_path, NEW_PASSWORD) == 'changed'
    profile_password.confirm_open(tmp_path)
    assert _give(tmp_path, [real], sender=PIN_A) == []  # replays after adoption do nothing
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'old'
    assert _opens_with(tmp_path, NEW_PASSWORD) == database_key and _opens_with(tmp_path, PASSWORD) is None


def test_probe_two_changes_before_a_sync_are_named_plainly(tmp_path):
    _envelope_for(tmp_path)
    profile_password.mark_changed(tmp_path, 1)  # changed here
    crossing = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A)
    assert _give(tmp_path, [crossing], sender=PIN_A) == []
    assert profile_password.newer_notice(tmp_path) == (
        'Dein Passwort wurde auf zwei Geräten fast gleichzeitig geändert. Ändere es bitte noch einmal auf einem Gerät.'
    )
    profile_password.mark_changed(tmp_path, 2)  # changing once more settles it
    assert profile_password.newer_notice(tmp_path) is None


def test_crash_after_prev_before_the_new_envelope_adopts_nothing(tmp_path):
    """NEW-1: .prev written, envelope not yet replaced, then the old password."""
    _envelope_for(tmp_path)
    record = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD)
    _give(tmp_path, [record])
    state = profile_password.load(tmp_path)
    state['pending'] = {'adopted': 0, 'adopted_from': None, 'generation': 1, 'device': 'pc', 'sender': PIN_A}
    profile_password.save(tmp_path, state)
    (tmp_path / profile_password.PREV_FILE).write_bytes((tmp_path / profile_password.KEY_FILE).read_bytes())
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok-newer'
    state = profile_password.load(tmp_path)
    assert state['adopted'] == 0 and state['pending'] is None and state['notice'] is None
    assert profile_password.prepare_unlock(tmp_path, NEW_PASSWORD) == 'changed'  # still adoptable


def test_crash_between_envelope_and_auth_json_finishes_or_rolls_back(tmp_path):
    """N8 at unlock: the new envelope is in place, auth.json not yet."""
    database_key = _envelope_for(tmp_path)
    record = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD)
    _give(tmp_path, [record])
    k_current = profile_password.find_chain(tmp_path, NEW_PASSWORD)[1]
    profile_password.begin_adoption(tmp_path, record, k_current, NEW_PASSWORD)  # crash here
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok'  # old password: everything goes back
    assert _opens_with(tmp_path, PASSWORD) == database_key and profile_password.load(tmp_path)['adopted'] == 0
    assert profile_password.account_password_matches(tmp_path, PASSWORD)
    k_current = profile_password.find_chain(tmp_path, NEW_PASSWORD)[1]
    profile_password.begin_adoption(tmp_path, record, k_current, NEW_PASSWORD)  # crash again
    assert profile_password.prepare_unlock(tmp_path, NEW_PASSWORD) in ('ok', 'ok-newer')  # new password: finished
    assert profile_password.account_password_matches(tmp_path, NEW_PASSWORD)
    assert profile_password.load(tmp_path)['adopted'] == 1


def test_a_login_adoption_cut_off_before_auth_json_keeps_the_old_login(account, tmp_path):
    """N8 at a web login on a running device without envelope."""
    from myai.app import account_password

    sessions = account['existing']['sessions']
    account_password.configure(sessions, tmp_path)
    auth = AuthManager(str(tmp_path / 'auth.json'))
    watch_passwords(auth, sessions)
    assert auth.setup(OWNER, PASSWORD)
    with sessions.begin() as db:
        me = get_identity(db, OWNER, persistent_identity)[2].hex()
    forged = _record(tmp_path, 1, 'geratenes-altes-passwort', 'angreifer-passwort-1', sender=PIN_X, target=me)
    real = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD, sender=PIN_A, target=me)
    account_password._login_attempts.clear()
    profile_password.add_records(tmp_path, [forged], account=OWNER, own_pin=me, sender_pin=PIN_X)
    profile_password.add_records(tmp_path, [real], account=OWNER, own_pin=me, sender_pin=PIN_A)
    assert not auth.verify_password(OWNER, 'angreifer-passwort-1')
    assert auth.verify_password(OWNER, PASSWORD)  # until the new one is typed here, the own one works

    def cut(new):
        raise OSError('power off')

    with pytest.raises(OSError):
        account_password.login_with_newer(sessions, NEW_PASSWORD, cut)
    assert auth.verify_password(OWNER, PASSWORD) and profile_password.load(tmp_path)['adopted'] == 0
    assert auth.verify_password(OWNER, NEW_PASSWORD)  # the next login finishes it
    assert not auth.verify_password(OWNER, PASSWORD)
    assert any('gilt jetzt auch auf diesem Gerät' in line for line in _protocol(account['existing'], 'password'))


def test_failed_web_logins_try_records_only_while_one_is_known_and_rarely(account, tmp_path, monkeypatch):
    from myai.app import account_password

    sessions = account['existing']['sessions']
    account_password.configure(sessions, tmp_path)
    calls = []
    monkeypatch.setattr(profile_password, 'find_chain', lambda *args: calls.append(1))
    account_password._login_attempts.clear()
    assert account_password.login_with_newer(sessions, 'falsch-falsch-falsch', None) is None
    assert calls == []  # no record known: nothing tried
    _envelope_for(tmp_path, protected=False)
    _give(tmp_path, [_record(tmp_path, 1, PASSWORD, NEW_PASSWORD)])
    for _ in range(12):
        account_password.login_with_newer(sessions, 'falsch-falsch-falsch', None)
    assert len(calls) == 5  # a few a minute


def test_unadopted_records_expire_after_30_days(tmp_path):
    _envelope_for(tmp_path)
    old = _record(tmp_path, 1, PASSWORD, NEW_PASSWORD)
    profile_password.add_records(tmp_path, [old], account=OWNER, own_pin=PIN_C, sender_pin=PIN_A, now=0)
    later = _record(tmp_path, 2, NEW_PASSWORD, LATER_PASSWORD, sender=PIN_B)
    profile_password.add_records(
        tmp_path, [later], account=OWNER, own_pin=PIN_C, sender_pin=PIN_B, now=profile_password.EXPIRE_SECONDS + 1
    )
    assert [record['generation'] for record in profile_password.newer(tmp_path)] == [2]


def test_a_password_change_whose_records_fail_fails_as_a_whole(account, tmp_path, monkeypatch):
    from fastapi import HTTPException

    from myai.app import account_password, brain_database

    database_key = _envelope_for(tmp_path)
    sessions = account['existing']['sessions']
    account_password.configure(sessions, tmp_path)
    monkeypatch.setattr(brain_database, '_database', (tmp_path / brain_database.DB_NAME, None))
    auth = AuthManager(str(tmp_path / 'auth.json'))
    watch_passwords(auth, sessions)
    monkeypatch.setattr(account_password, 'prepare_change', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(HTTPException) as failed:
        auth.change_password(OWNER, PASSWORD, NEW_PASSWORD)
    assert failed.value.detail.startswith('Das Passwort konnte nicht geändert werden. Es gilt weiter das bisherige.')
    assert _opens_with(tmp_path, PASSWORD) == database_key and not (tmp_path / profile_password.PREV_FILE).exists()
    assert auth.verify_password(OWNER, PASSWORD)
    assert profile_password.load(tmp_path)['adopted'] == 0


def test_the_join_starts_the_new_device_at_the_current_generation(account, tmp_path):
    from myai.app import account_password

    account_password.configure(account['existing']['sessions'], account['existing']['root'])
    profile_password.mark_changed(account['existing']['root'], 1)
    joined = start_join(_here(account['service']), PASSWORD)
    assert joined['bundle']['account'] == {'generation': 1}
    with account['new']['sessions'].begin() as db:
        apply_join(db, OWNER, joined, tmp_path)
    assert profile_password.load(tmp_path)['adopted'] == 1


def test_lockout_fails_closed_and_decays_only_to_the_free_amount():
    now = [1000.0]

    def broken(state):
        raise OSError('busy')

    lockout = account_join.Lockout(clock=lambda: now[0], save=broken)
    with pytest.raises(OSError):
        lockout.failed()
    assert lockout.disabled()  # an uncounted failure stops joining in this process
    store = {}
    lockout = account_join.Lockout(
        clock=lambda: now[0], load=lambda: dict(store or {'failures': 0, 'last': 0.0, 'off': False}), save=store.update
    )
    for _ in range(account_join.Lockout.FREE + 3):
        lockout.failed()
    now[0] += account_join.Lockout.DECAY
    assert lockout.state()['failures'] == account_join.Lockout.FREE
    lockout.failed()
    assert lockout.wait() == account_join.Lockout.FIRST_WAIT  # no fresh free guesses


def test_idle_connections_from_one_address_cannot_hold_every_handler(account, monkeypatch):
    service = account['service']
    monkeypatch.setattr(account_join, 'HELLO_SECONDS', 2)
    idle = [socket.create_connection(('127.0.0.1', service.port)) for _ in range(2)]
    _until(lambda: service._open.get('127.0.0.1') == 2, 'both idle connections are counted')
    # A third connection from the same address is closed right away. Depending on timing the client sees a
    # reset (OSError) or an orderly close before the first reply (JoinError); both mean "refused".
    with pytest.raises((OSError, account_join.JoinError)):
        _start_join(_here(service), PASSWORD)  # without waiting: the idle ones must still be open
    for conn in idle:
        conn.close()
    time.sleep(2.3)
    service._hellos.clear()
    start_join(_here(service), PASSWORD)


def test_an_interrupted_move_with_its_marker_left_is_finished_or_undone(tmp_path):
    profile = tmp_path / 'assistant'
    profile.mkdir()
    (profile / 'app.db').write_text('alt')
    aside = move_profile_aside(profile)
    (aside / '.myai-move-from').write_text('assistant')  # crash before the marker went
    account_join_start.recover_profile_move(profile)
    assert (profile / 'app.db').read_text() == 'alt'  # no new profile yet: back
    aside = move_profile_aside(profile)
    (aside / '.myai-move-from').write_text('assistant')
    (profile / 'app.db').write_text('neu')
    account_join_start.recover_profile_move(profile)
    assert (profile / 'app.db').read_text() == 'neu' and (aside / 'app.db').read_text() == 'alt'
    assert not (aside / '.myai-move-from').exists()
    empty = tmp_path / 'assistant-vorher-20261202-000000.partial'
    empty.mkdir()
    account_join_start.recover_profile_move(profile)
    assert not empty.exists()


def test_an_unfinished_change_never_locks_out_and_a_failed_change_puts_the_envelope_back(
    tmp_path, account, monkeypatch
):
    from fastapi import HTTPException

    from myai.app import brain_database, brain_key

    database_key, identity = secrets.token_bytes(32), secrets.token_bytes(16)
    (tmp_path / profile_password.KEY_FILE).write_bytes(brain_key.wrap(database_key, identity, PASSWORD))
    # A crash after the new envelope, before the account changed: the old password still opens.
    profile_password.rewrap(tmp_path, PASSWORD, NEW_PASSWORD)
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok'
    assert profile_password._opens(tmp_path / profile_password.KEY_FILE, PASSWORD) == database_key
    # A change that raises puts the envelope back and re-raises.
    monkeypatch.setattr(brain_database, '_database', (tmp_path / brain_database.DB_NAME, None))
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup(OWNER, PASSWORD)
    monkeypatch.setattr(auth, 'change_password', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
    watch_passwords(auth, account['existing']['sessions'])
    with pytest.raises(HTTPException) as failed:
        auth.change_password(OWNER, PASSWORD, NEW_PASSWORD)
    assert 'Es gilt weiter das bisherige' in failed.value.detail
    assert profile_password._opens(tmp_path / profile_password.KEY_FILE, PASSWORD) == database_key
    assert not (tmp_path / profile_password.PREV_FILE).exists()
    with pytest.raises(HTTPException) as long:
        auth.change_password(OWNER, PASSWORD, 'ä' * 40)
    assert long.value.detail == 'Das Passwort ist zu lang.'


def test_a_profile_with_an_older_password_asks_for_it_once(tmp_path):
    from myai.app import brain_key

    database_key, identity = secrets.token_bytes(32), secrets.token_bytes(16)
    earlier = 'frueheres-profilpasswort'
    (tmp_path / profile_password.KEY_FILE).write_bytes(brain_key.wrap(database_key, identity, earlier))
    hash_ = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    (tmp_path / 'auth.json').write_text(json.dumps({'users': {OWNER: {'password_hash': hash_}}}))
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'account-only'
    assert profile_password.message('account-only').startswith('Dieses Gerät ist noch mit deinem früheren Passwort')
    with pytest.raises(ValueError):
        profile_password.adopt_account_password(tmp_path, 'falsches-frueheres-1', PASSWORD)
    profile_password.adopt_account_password(tmp_path, earlier, PASSWORD)
    profile_password.confirm_open(tmp_path)  # the database opened with it
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok'
    assert profile_password.prepare_unlock(tmp_path, earlier) == 'wrong'


def test_the_desktop_start_settles_the_password_before_the_server_starts(tmp_path, monkeypatch):
    import run_myai
    from myai.app import brain_key

    earlier = 'frueheres-profilpasswort'
    (tmp_path / profile_password.KEY_FILE).write_bytes(
        brain_key.wrap(secrets.token_bytes(32), secrets.token_bytes(16), earlier)
    )
    hash_ = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    (tmp_path / 'auth.json').write_text(json.dumps({'users': {OWNER: {'password_hash': hash_}}}))
    asked = []

    def answer(**kwargs):
        asked.append((kwargs.get('message'), kwargs.get('other_account', True)))
        return answers.pop(0)

    monkeypatch.setattr(run_myai, '_profile_password', answer)
    answers = [b'falsches-frueheres-1', earlier.encode()]
    # A wrong earlier password: asked again for the current one; the earlier still opens this profile.
    assert run_myai._settle_password(tmp_path, PASSWORD, dialog=True) == earlier
    answers = [earlier.encode()]
    asked.clear()
    assert run_myai._settle_password(tmp_path, PASSWORD, dialog=True) == PASSWORD
    assert asked == [(profile_password.ACCOUNT_ONLY, False)]
    assert profile_password.prepare_unlock(tmp_path, PASSWORD) == 'ok'
    answers = [None]
    assert run_myai._settle_password(tmp_path, 'ganz-falsches-passwort', dialog=True) is None


def test_unlock_salts_from_peers_must_be_real_and_cheap_bcrypt_salts():
    good = bcrypt.gensalt(rounds=12).decode('ascii')
    assert profile_password.valid_unlock({'scheme': 'bcrypt', 'salt': good})
    for bad in ('$2b$04$' + '!' * 22, '$2b$31$' + 'a' * 22, '$2y$12$' + 'a' * 22, '$2b$03$' + 'a' * 22):
        assert not profile_password.valid_unlock({'scheme': 'bcrypt', 'salt': bad}), bad


def test_one_unusable_peer_never_blocks_a_password_change(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from myai.app import account_password

    engine = create_engine(f'sqlite:///{tmp_path / "db.sqlite"}')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        init_store(db)
        account_store.init_store(db)
        db.add(DeviceIdentity(owner='me', pin_hex='aa' * 32, certificate='x', private_key='y'))
        for pin in ('bb' * 32, 'cc' * 32):
            db.add(
                account_store.AccountPeer(
                    owner='me',
                    pin_hex=pin,
                    joined_at=datetime.now(UTC).replace(tzinfo=None),
                    unlock_scheme='bcrypt',
                    unlock_salt=bcrypt.gensalt(rounds=4).decode('ascii'),
                )
            )
    account_password.configure(sessions, tmp_path)
    real = profile_password.make_record

    def flaky(owner, generation, sender, device, pin, *args):
        if pin == 'bb' * 32:
            raise ValueError('unusable salt')
        return real(owner, generation, sender, device, pin, *args)

    monkeypatch.setattr(profile_password, 'make_record', flaky)
    change = account_password.prepare_change(sessions, 'me', 'PC', 'altes Passwort 123', 'neues Passwort 456')
    assert [record['target'] for record in change['records']] == ['cc' * 32]
