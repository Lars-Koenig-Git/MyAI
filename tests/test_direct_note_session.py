import hashlib
import socket
import threading
import time

import pytest
from myai.app.direct_note_session import PreviewSession

DIGEST = hashlib.sha256(b'synthetic').hexdigest()


def device(owner, notes):
    return PreviewSession(owner=owner, notes=notes)


def peer(device):
    offer = device.offer
    return {'peer_certificate': offer['certificate'], 'peer_fingerprint': offer['fingerprint']}


def finished(session):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        state = session.status()['state']
        if state in {'complete', 'failed', 'expired', 'stopped'}:
            return session.status()
        time.sleep(0.01)
    raise AssertionError('session did not finish')


def test_listener_and_connect_are_single_preview():
    one = device('alice', {'same': DIGEST, 'left': DIGEST})
    two = device('local-account-two', {'same': DIGEST, 'right': DIGEST})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(two))
    two.start_connect(**address, timeout=3, **peer(one))
    result1, result2 = finished(one), finished(two)
    assert (
        result1
        == result2
        == {
            'state': 'complete',
            'result': [
                {'id': 'left', 'status': 'needs_common_base'},
                {'id': 'right', 'status': 'needs_common_base'},
                {'id': 'same', 'status': 'already_equal'},
            ],
        }
    )
    with pytest.raises(ValueError):
        one.start_listener(host='127.0.0.1', port=0, **peer(two))
    with pytest.raises(OSError):
        socket.create_connection((address['host'], address['port']), timeout=0.2)


def test_wrong_device_fails_and_listener_closes():
    one, expected, stranger = device('a', {}), device('b', {}), device('c', {})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(expected))
    stranger.start_connect(**address, timeout=3, **peer(one))
    assert finished(one)['state'] == 'failed'
    assert finished(stranger)['state'] == 'failed'
    expected.stop()


def test_expiry_and_explicit_stop():
    one, two = device('a', {}), device('b', {})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=0.15, **peer(two))
    assert finished(one)['state'] == 'expired'
    with pytest.raises(OSError):
        socket.create_connection((address['host'], address['port']), timeout=0.2)
    three = device('a', {})
    address = three.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(two))
    three.stop()
    assert finished(three)['state'] == 'stopped'
    with pytest.raises(OSError):
        socket.create_connection((address['host'], address['port']), timeout=0.2)
    two.stop()


def test_peer_fingerprint_and_private_address_required():
    a, b = device('a', {}), device('b', {})
    offer = peer(b)
    offer['peer_fingerprint'] = '00' * 32
    with pytest.raises(ValueError):
        a.start_listener(host='127.0.0.1', port=0, **offer)
    with pytest.raises(ValueError):
        a.start_listener(host='0.0.0.0', port=0, **peer(b))
    with pytest.raises(ValueError):
        a.start_connect(host='8.8.8.8', port=80, **peer(b))
    a.stop()
    b.stop()


def test_expiry_closes_stalled_tls_handshake():
    one, two = device('a', {}), device('b', {})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=0.2, **peer(two))
    with socket.create_connection((address['host'], address['port']), timeout=1) as raw:
        raw.settimeout(2)
        assert finished(one)['state'] == 'expired'
        assert raw.recv(1) == b''
    two.stop()


def test_stop_closes_stalled_tls_handshake():
    one, two = device('a', {}), device('b', {})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(two))
    with socket.create_connection((address['host'], address['port']), timeout=1) as raw:
        raw.settimeout(2)
        time.sleep(0.05)
        one.stop()
        assert raw.recv(1) == b''
        assert finished(one)['state'] == 'stopped'
    two.stop()


def test_ready_offer_expires_without_starting():
    one = PreviewSession(owner='a', notes={}, ready_timeout=0.1)
    assert finished(one)['state'] == 'expired'
    assert one._key is None
    two = device('b', {})
    with pytest.raises(ValueError):
        one.start_listener(host='127.0.0.1', port=0, **peer(two))
    two.stop()


def test_authorization_rechecked_before_exchange():
    one = PreviewSession(owner='a', notes={'secret': DIGEST}, authorize=lambda: False)
    two = device('b', {})
    address = one.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(two))
    two.start_connect(**address, timeout=3, **peer(one))
    assert finished(one)['state'] == 'failed'
    assert finished(one)['result'] is None
    assert finished(two)['state'] == 'failed'


def test_normalizes_peer_certificate_to_exact_pin():
    from myai.app.direct_note_session import _peer

    one, two = device('a', {}), device('b', {})
    cert = one.offer['certificate']
    _, normalized = _peer(cert + two.offer['certificate'], one.offer['fingerprint'])
    assert normalized == cert
    one.stop()
    two.stop()


def test_real_demo_network_guard_in_worker():
    import subprocess
    import sys

    script = '''
import time
from myai.app.guard import install_demo_guard
from myai.app.direct_note_session import PreviewSession
install_demo_guard(allow_model_network=True)
a = PreviewSession(owner='a', notes={})
b = PreviewSession(owner='b', notes={})
pa, pb = a.offer, b.offer
addr = a.start_listener(host='127.0.0.1', port=0, peer_certificate=pb['certificate'], peer_fingerprint=pb['fingerprint'], timeout=3)
b.start_connect(**addr, peer_certificate=pa['certificate'], peer_fingerprint=pa['fingerprint'], timeout=3)
end = time.monotonic() + 4
while time.monotonic() < end and (a.status()['state'] not in ('complete', 'failed', 'expired') or b.status()['state'] not in ('complete', 'failed', 'expired')):
    time.sleep(.01)
assert a.status()['state'] == b.status()['state'] == 'complete', (a.status(), b.status())
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=8)
    assert result.returncode == 0, result.stderr


def test_automatic_listener_retries_wrong_certificate_and_keeps_saved_host():
    one, expected, stranger = device('a', {}), device('b', {}), device('c', {})
    address = one.start_listener(host='192.168.254.254', port=0, timeout=3, any_private_ipv4=True, **peer(expected))
    assert one.endpoint == (address['host'], address['port'])
    stranger.start_connect(host='127.0.0.1', port=address['port'], timeout=2, **peer(one))
    assert finished(stranger)['state'] == 'failed'
    expected.start_connect(host='127.0.0.1', port=address['port'], timeout=2, **peer(one))
    assert finished(one)['state'] == finished(expected)['state'] == 'complete'


def test_discovery_retries_wrong_certificate_and_ignores_bad_candidates():
    client, expected, stranger = device('a', {}), device('b', {}), device('c', {})
    wrong = stranger.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(client))
    right = expected.start_listener(host='127.0.0.1', port=0, timeout=3, **peer(client))
    candidates = [
        ('8.8.8.8', 1),
        ('::1', 1),
        ('127.0.0.1', 0),
        (wrong['host'], wrong['port']),
        (right['host'], right['port']),
    ]
    client.start_connect(**wrong, timeout=3, discover=lambda: candidates, **peer(expected))
    assert finished(client)['state'] == finished(expected)['state'] == 'complete'
    assert finished(stranger)['state'] == 'failed'
    assert client.endpoint == (right['host'], right['port'])


def test_discovery_does_not_retry_after_application_failure():
    calls = []
    authenticated = threading.Barrier(2)

    def fail(*args, **kwargs):
        authenticated.wait(timeout=4)
        raise OSError('synthetic application failure')

    server = PreviewSession(owner='a', synchronize=fail)
    client = PreviewSession(owner='b', synchronize=fail)
    address = server.start_listener(host='127.0.0.1', port=0, timeout=6, any_private_ipv4=True, **peer(client))
    client.start_connect(**address, timeout=6, discover=lambda: calls.append(True) or [], **peer(server))
    assert finished(client)['state'] == finished(server)['state'] == 'failed'
    assert calls == []
