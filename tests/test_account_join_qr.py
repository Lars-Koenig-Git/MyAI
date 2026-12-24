"""U7 QR code: „Gerät hinzufügen“ shows a link with a one-time code (synthetic data only)."""

import base64
import json
import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_account_join import (  # noqa: F401  the account fixture and helpers of the U7 tests
    KEY,
    OWNER,
    PASSWORD,
    _frames,
    _key,
    _recording,
    _setup_log,
    _until,
    account,
    start_join,
)
from myai.base.auth import AuthManager
from myai.app import account_join, account_join_routes, account_join_start, account_store
from myai.app.account_join_service import LINK_ADDRESS_ENV, apply_join, qr_image
from myai.app.account_join_start import JoinLink, join_before_start, read_link
from myai.app.profile_signin import SignIn

CODE = bytes(range(16))


@pytest.fixture(autouse=True)
def _loopback(monkeypatch):
    """Both MyAIs run on this machine, as in the browser check."""
    monkeypatch.setenv(LINK_ADDRESS_ENV, '127.0.0.1')


def _scan(service):
    """What the phone gets from the camera: the link on the screen, read back."""
    found, code, label = read_link(service.show_code())
    assert (found.host, found.port, found.kind, label) == ('127.0.0.1', service.port, 'pc', 'PC')
    return found, code


def _fresh_lockout(service):
    now = [1000.0]
    service.lockout = account_join.Lockout(clock=lambda: now[0])


# The join with the code ------------------------------------------------------------


def test_a_scanned_code_and_the_password_join_without_a_search(account):
    service, existing, new = account['service'], account['existing'], account['new']
    found, code = _scan(service)
    assert service.code.state()[0] == 'open' and 0 < service.code.state()[1] <= account_join.CODE_SECONDS
    recorders, connect = _recording()
    joined = start_join(found, PASSWORD, code=code, connect=connect)
    with new['sessions'].begin() as db:
        apply_join(db, OWNER, joined)
    assert _key(new) == KEY
    assert service.code.state() == ('used', 0)
    # The existing device writes „zugelassen“ only after the new one confirmed: wait for it.
    assert _until(lambda: len(_setup_log(existing)) == 2 and _setup_log(existing), 'the admission is logged') == [
        'Ein neues Gerät (PC) hat den QR-Code gescannt und das richtige Passwort eingegeben und möchte sich anmelden.',
        'Neues Gerät zugelassen: PC. Daten und Schlüssel gleichen sich jetzt ab.',
    ]
    # Neither the code nor the password went over the wire.
    (recorder,) = recorders
    wire = bytes(recorder.wire)
    for value in (code, code.hex().encode(), base64.urlsafe_b64encode(code).rstrip(b'='), PASSWORD.encode()):
        assert value not in wire
    # The hello names which code was scanned, by a short public name, never the code.
    assert json.loads(_frames(wire)[0]) == {'v': 1, 'type': 'hello', 'mode': 'code', 'code': account_join.code_id(code)}
    # One device per code: the same code again is refused before any proof.
    with pytest.raises(account_join.CodeExpired):
        start_join(found, PASSWORD, code=code)
    assert service.lockout.state()['failures'] == 0


def test_the_question_says_a_qr_code_was_scanned(account):
    service, person = account['service'], account['person']
    person.allow = None  # nobody answers yet
    service.confirm_seconds = 0.5
    found, code = _scan(service)
    asked = []

    def watch():
        request = service.requests.pending()
        if request is not None:
            asked.append(request)
        return request

    import threading

    worker = threading.Thread(target=lambda: _raises(start_join, found, PASSWORD, code=code), daemon=True)
    worker.start()
    _until(watch, 'the existing device asks')
    worker.join(5)
    assert asked[0]['name'] == 'PC' and asked[0]['qr'] is True


def _raises(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return type(exc)
    return None


def test_a_wrong_password_with_the_code_counts_and_three_end_the_code(account):
    service, existing = account['service'], account['existing']
    _fresh_lockout(service)
    found, code = _scan(service)
    for attempt in range(account_join.CODE_WRONG):
        with pytest.raises(account_join.WrongPassword):
            start_join(found, 'falsches-passwort-1234', code=code)
        assert service.lockout.state()['failures'] == attempt + 1
    assert service.code.state() == ('wrong', 0)
    with pytest.raises(account_join.CodeExpired):
        start_join(found, PASSWORD, code=code)
    with existing['sessions']() as db:
        assert db.query(account_store.AccountPeer).count() == 0


def test_an_old_or_a_guessed_code_is_plainly_expired_and_counts_nothing(account):
    service, existing = account['service'], account['existing']
    _fresh_lockout(service)
    found, code = _scan(service)
    # A made-up code (someone else in the WLAN) never reaches a proof: no count, the shown code keeps its tries.
    with pytest.raises(account_join.CodeExpired):
        start_join(found, PASSWORD, code=bytes(16))
    # The dialog was opened again (or a second tab): the code from before is old, not a wrong password.
    _, newer = _scan(service)
    assert newer != code
    with pytest.raises(account_join.CodeExpired):
        start_join(found, PASSWORD, code=code)
    assert service.lockout.state()['failures'] == 0
    assert _setup_log(existing) == []  # no warning about a wrong password on the PC
    for _ in range(account_join.CODE_WRONG - 1):
        with pytest.raises(account_join.WrongPassword):
            start_join(found, 'falsches-passwort-1234', code=newer)
    assert service.code.state()[0] == 'open'  # all its tries were still there
    # Closing the display ends the code.
    service.code.close()
    assert service.code.state() == ('none', 0)
    with pytest.raises(account_join.CodeExpired):
        start_join(found, PASSWORD, code=newer)
    assert account_join_start.error_text(account_join.CodeExpired('x'), 'PC') == (
        'Dieser QR-Code ist abgelaufen. Scanne den neuen Code am PC (unter „Gerät hinzufügen“).'
    )


class _Midway:
    """A connection that does something on the existing device right before the proof goes out."""

    def __init__(self, sock, before_proof):
        self.sock, self.before_proof, self.sent = sock, before_proof, 0

    def sendall(self, data):
        self.sent += 1
        if self.sent == 2:
            self.before_proof()
        self.sock.sendall(data)

    def recv(self, size):
        return self.sock.recv(size)

    def settimeout(self, value):
        self.sock.settimeout(value)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()


@pytest.mark.parametrize('what', ['closed', 'replaced'])
def test_a_code_closed_or_replaced_after_the_challenge_gets_no_welcome(account, what):
    service, existing = account['service'], account['existing']
    _fresh_lockout(service)
    found, code = _scan(service)
    change = service.code.close if what == 'closed' else service.code.new
    for password in (PASSWORD, 'falsches-passwort-1234'):
        if what == 'closed' or password != PASSWORD:
            found, code = _scan(service)
        with pytest.raises(account_join.CodeExpired):
            start_join(
                found,
                password,
                code=code,
                connect=lambda address, timeout: _Midway(socket.create_connection(address, timeout), change),
            )
    # No answer about the password either way: nothing counted, nothing paired, nobody asked.
    assert service.lockout.state()['failures'] == 0
    assert account['person'].asked == []
    with existing['sessions']() as db:
        assert db.query(account_store.AccountPeer).count() == 0


def test_the_lockout_also_holds_for_codes(account):
    service = account['service']
    _fresh_lockout(service)
    for _ in range(account_join.Lockout.FREE + 1):
        found, code = _scan(service)
        with pytest.raises(account_join.WrongPassword):
            start_join(found, 'falsches-passwort-1234', code=code)
    found, code = _scan(service)
    with pytest.raises(account_join.Locked):
        start_join(found, PASSWORD, code=code)
    assert service.code.state()[0] == 'open'  # a locked attempt does not use up the code


def test_a_password_join_still_works_while_a_code_is_shown(account):
    service = account['service']
    _scan(service)
    start_join(account_join.Found('127.0.0.1', service.port, 'pc', '00' * 8), PASSWORD)
    assert service.code.state()[0] == 'open'


def test_the_code_lives_three_minutes_and_ends_when_the_join_port_closes(account):
    now = [0.0]
    code = account_join.JoinCode(clock=lambda: now[0])
    assert code.state() == ('none', 0) and code.current() is None
    first = code.new()
    assert len(first) == account_join.CODE_BYTES and code.state() == ('open', account_join.CODE_SECONDS)
    now[0] += account_join.CODE_SECONDS - 1
    assert code.current() == first
    now[0] += 1
    assert code.current() is None and code.state() == ('expired', 0)
    code.new()
    code.expire()
    assert code.state() == ('expired', 0)
    # The join port closes (page gone): the code shown with its address is gone too.
    service = account['service']
    _scan(service)
    account['person'].stop()
    service._ui_seconds = 0.3
    service._active = (0.0, False)
    _until(lambda: service.port is None, 'no page: the join port closes')
    assert service.code.state() == ('expired', 0)
    assert service.show_code() is None


# The link ------------------------------------------------------------------------


def test_the_link_holds_only_where_which_kind_and_the_code():
    link = account_join.build_link('192.168.178.20', 40123, 'pc', CODE)
    assert link == 'myai://anmelden?v=1&a=192.168.178.20&p=40123&g=pc&k=AAECAwQFBgcICQoLDA0ODw'
    found, code = account_join.parse_link(link)
    assert (found.host, found.port, found.kind, code) == ('192.168.178.20', 40123, 'pc', CODE)
    for host in ('10.1.2.3', '172.16.0.9', '172.31.255.1'):
        assert account_join.parse_link(link.replace('192.168.178.20', host))[0].host == host
    with pytest.raises(ValueError):
        account_join.build_link('8.8.8.8', 40123, 'pc', CODE)


@pytest.mark.parametrize(
    'change',
    [
        ('192.168.178.20', '8.8.8.8'),  # public
        ('192.168.178.20', '127.0.0.1'),  # loopback only in the check run
        ('192.168.178.20', '172.32.0.1'),
        ('192.168.178.20', '169.254.1.1'),
        ('192.168.178.20', '192.168.178.020'),  # leading zero
        ('192.168.178.20', '192.168.178'),
        ('192.168.178.20', 'fritz.box'),
        ('192.168.178.20', '[fd00::1]'),
        ('p=40123', 'p=80'),
        ('p=40123', 'p=65536'),
        ('p=40123', 'p=040123'),
        ('p=40123', 'p=40123&p=40124'),
        ('g=pc', 'g=laptop'),
        ('v=1', 'v=2'),
        ('&k=AAECAwQFBgcICQoLDA0ODw', ''),
        ('k=AAECAwQFBgcICQoLDA0ODw', 'k=AAECAwQFBgcICQoLDA0ODx'),  # not the one spelling
        ('k=AAECAwQFBgcICQoLDA0ODw', 'k=AAECAwQFBgcICQoLDA0OD'),
        ('k=AAECAwQFBgcICQoLDA0ODw', 'k=AAECAwQFBgcICQoLDA0OD%77'),
        ('k=AAECAwQFBgcICQoLDA0ODw', 'k=AAECAwQFBgcICQoLDA0ODw&x=1'),
        ('k=AAECAwQFBgcICQoLDA0ODw', 'k=AAECAwQFBgcICQoLDA0ODw#x'),
        ('myai://anmelden', 'MYAI://anmelden'),
        ('myai://anmelden', 'myai://anmelden/'),
        ('myai://anmelden', 'myai://user@anmelden'),
        ('myai://anmelden', 'https://anmelden'),
        ('v=1', 'v=1' + '&' * 100),
    ],
)
def test_a_link_from_another_app_is_checked_strictly(change):
    link = account_join.build_link('192.168.178.20', 40123, 'pc', CODE)
    assert account_join.parse_link(link.replace(*change)) is None


def test_no_answer_asks_about_the_wlan_and_a_vpn():
    text = account_join_start.error_text(OSError('x'), 'PC')
    assert text == (
        '„PC“ antwortet nicht. Ist MyAI dort noch offen? Ist „PC“ im selben WLAN und ohne VPN? '
        'Dann versuch es noch einmal.'
    )


def test_odd_values_are_no_link():
    for value in (None, 42, '', 'myai://anmelden?' + 'a' * 200, 'myai://anmelden?v=1&a=10.0.0.1&p=4000&g=pc&k=ä'):
        assert account_join.parse_link(value) is None
    loop = account_join.build_link('127.0.0.1', 40123, 'phone', CODE)
    assert account_join.parse_link(loop) is None
    assert account_join.parse_link(loop, loopback=True)[0].kind == 'phone'


def test_the_qr_image_is_the_link_and_nothing_else():
    link = account_join.build_link('192.168.178.20', 40123, 'pc', CODE)
    image = qr_image(link)
    assert image.startswith('data:image/svg+xml;base64,')
    svg = base64.b64decode(image.split(',', 1)[1]).decode()
    assert svg.startswith('<svg') and '<path' in svg and 'script' not in svg and link not in svg
    assert qr_image(link) == image  # the same link always gives the same picture
    assert qr_image(link.replace('40123', '40124')) != image


# The start dialogs on the new device --------------------------------------------------


def test_the_start_dialog_opened_by_a_link_asks_only_for_the_password(monkeypatch):
    link = account_join.build_link('127.0.0.1', 40123, 'pc', CODE)
    searched = []
    monkeypatch.setattr(account_join_start, 'discover_and_name', lambda **_: searched.append(1) or [])
    used = []

    def fake_join(item, password, *, code=None):
        used.append((item.host, item.port, password, code))
        if len(used) == 1:
            raise account_join.CodeExpired('x')
        return {'username': OWNER, 'host': item.host, 'bundle': {}, 'identity': {}}

    monkeypatch.setattr(account_join_start, 'start_join', fake_join)
    asked = []
    answers = iter([PASSWORD, JoinLink(link), PASSWORD])

    def ask(device, message):
        asked.append((device, message))
        return next(answers)

    signin = join_before_start(ask, link=link)
    assert isinstance(signin, SignIn) and signin.new_username == OWNER
    assert asked[0] == ('PC', 'QR-Code von „PC“ erkannt. Gib dein MyAI-Passwort ein, dasselbe wie dort.')
    # The code was too old: MyAI searches; then the person scans a new code while the dialog is open.
    assert asked[1][0] is None and asked[1][1].startswith('Dieser QR-Code ist abgelaufen.')
    assert asked[2] == asked[0]
    # The Android dialog knows from the name itself that it came from a QR code, not from the text.
    assert isinstance(asked[0][0], account_join_start.Scanned) and not isinstance(
        asked[1][0], account_join_start.Scanned
    )
    assert used == [('127.0.0.1', 40123, PASSWORD, CODE)] * 2
    assert searched == [1]


def test_a_broken_link_falls_back_to_the_search(monkeypatch):
    found = account_join.Found('192.168.1.20', 4242, 'pc', '00' * 8)
    monkeypatch.setattr(account_join_start, 'discover_and_name', lambda **_: [(found, 'PC')])
    monkeypatch.setattr(
        account_join_start,
        'start_join',
        lambda item, password, *, code=None: {'username': OWNER, 'host': item.host, 'bundle': {}, 'code': code},
    )
    asked = []

    def ask(device, message):
        asked.append((device, message))
        return PASSWORD

    signin = join_before_start(ask, link='myai://anmelden?v=1&a=8.8.8.8&p=4000&g=pc&k=x')
    assert asked == [('PC', account_join_start.LINK_UNREADABLE)]
    assert signin.join['code'] is None


# The routes ---------------------------------------------------------------------------


def _owner_app(account, monkeypatch):
    app = FastAPI()
    app.include_router(account_join_routes.router)
    app.state.account_join = account['service']
    app.dependency_overrides[account_join_routes._owner] = lambda: OWNER
    monkeypatch.setattr(account_join_routes, 'SessionLocal', account['existing']['sessions'])
    return TestClient(app)


def test_the_existing_device_shows_and_closes_the_code(account, monkeypatch):
    client = _owner_app(account, monkeypatch)
    shown = client.post('/api/myai/assistant/devices/account/code')
    assert shown.status_code == 200, shown.text
    data = shown.json()
    assert data['qr'] == qr_image(data['link']) and data['state'] == 'open'
    assert client.get('/api/myai/assistant/devices/account').json()['code']['state'] == 'open'
    assert client.delete('/api/myai/assistant/devices/account/code').json() == {'state': 'none', 'seconds': 0}
    assert account['service'].code.current() is None
    # Outside the browser check the page gets only the picture, not the link in it.
    monkeypatch.setenv(LINK_ADDRESS_ENV, '')
    monkeypatch.setattr('myai.app.account_join_service.discovery_route_source', lambda _: '127.0.0.1')
    picture = client.post('/api/myai/assistant/devices/account/code').json()
    assert set(picture) == {'qr', 'state', 'seconds'} and picture['state'] == 'open'
    account['service'].lockout.enable()
    monkeypatch.setattr(
        'myai.app.account_join_service.discovery_route_source',
        lambda _: (_ for _ in ()).throw(PermissionError('no home network')),
    )
    offline = client.post('/api/myai/assistant/devices/account/code')
    assert offline.status_code == 409 and 'WLAN' in offline.json()['detail']


def test_the_first_start_takes_a_link_and_joins_with_its_code(account, tmp_path, monkeypatch):
    new = account['new']
    app = FastAPI()
    app.include_router(account_join_routes.public_router)
    app.state.auth_manager = AuthManager(str(tmp_path / 'new-auth.json'))
    monkeypatch.setattr(account_join_routes, 'SessionLocal', new['sessions'])
    monkeypatch.setattr(
        account_join_routes, '_guarded_connect', lambda address, timeout: socket.create_connection(address, timeout)
    )
    client = TestClient(app)
    bad = client.post('/api/auth/myai-join/link', json={'link': 'myai://anmelden?v=1&a=8.8.8.8'})
    assert bad.status_code == 422 and 'passt nicht zu MyAI' in bad.json()['detail']
    link = account['service'].show_code()
    found = client.post('/api/auth/myai-join/link', json={'link': link}).json()
    assert [device['name'] for device in found['devices']] == ['PC']
    assert '127.0.0.1' not in json.dumps(found) and link.rsplit('=', 1)[1] not in json.dumps(found)
    device = found['devices'][0]['id']
    joined = client.post('/api/auth/myai-join', json={'device': device, 'password': PASSWORD})
    assert joined.status_code == 200, joined.text
    assert app.state.auth_manager.verify_password(OWNER, PASSWORD)
    assert _key(new) == KEY
    assert account['service'].code.state()[0] == 'used'


def test_an_expired_code_in_the_browser_says_so_and_offers_the_search(account, tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(account_join_routes.public_router)
    app.state.auth_manager = AuthManager(str(tmp_path / 'new-auth.json'))
    monkeypatch.setattr(account_join_routes, 'SessionLocal', account['new']['sessions'])
    monkeypatch.setattr(
        account_join_routes, '_guarded_connect', lambda address, timeout: socket.create_connection(address, timeout)
    )
    client = TestClient(app)
    link = account['service'].show_code()
    device = client.post('/api/auth/myai-join/link', json={'link': link}).json()['devices'][0]['id']
    account['service'].code.close()
    gone = client.post('/api/auth/myai-join', json={'device': device, 'password': PASSWORD})
    assert gone.status_code == 410 and gone.json()['detail'].startswith('Dieser QR-Code ist abgelaufen.')
    again = client.post('/api/auth/myai-join', json={'device': device, 'password': PASSWORD})
    assert again.status_code == 404


def test_a_code_scanned_for_replacing_says_the_password_sentence_once(monkeypatch):
    link = account_join.build_link('127.0.0.1', 40123, 'pc', CODE)
    monkeypatch.setattr(
        account_join_start,
        'start_join',
        lambda item, password, *, code=None: {'username': OWNER, 'host': item.host, 'bundle': {}, 'identity': {}},
    )
    asked = []
    join_before_start(lambda device, message: asked.append((device, message)) or PASSWORD, replace=True, link=link)
    ((device, message),) = asked
    assert isinstance(device, account_join_start.Scanned)
    assert message == f'{account_join_start.REPLACE_WARNING} QR-Code von „PC“ erkannt. ' + (
        'Gib dein MyAI-Passwort ein, dasselbe wie dort.'
    )
