"""Synthetic fixtures for the bounded paired-device IPv4 discovery wire."""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from myai.app import device_discovery as discovery
from myai.app import network

PIN_A = bytes.fromhex("11" * 32)
PIN_B = bytes.fromhex("22" * 32)
PIN_WRONG = bytes.fromhex("33" * 32)


def test_query_response_and_canonical_pair():
    nonce = b"n" * 16
    query = discovery._make_query(PIN_A, PIN_B, nonce)
    response = discovery._answer_query(query, PIN_B, PIN_A, 45678, "192.168.2.4")
    assert len(query) == discovery._QUERY_SIZE
    assert len(response) == discovery._RESPONSE_SIZE
    assert discovery._parse_response(response, PIN_A, PIN_B, nonce, "192.168.2.4") == ("192.168.2.4", 45678)


def test_bad_pair_replay_mutated_port_and_bad_source_are_rejected():
    nonce = b"r" * 16
    query = discovery._make_query(PIN_A, PIN_B, nonce)
    assert discovery._answer_query(query, PIN_A, PIN_WRONG, 45678, "10.1.2.3") is None
    response = discovery._answer_query(query, PIN_B, PIN_A, 45678, "10.1.2.3")
    assert discovery._parse_response(response, PIN_A, PIN_WRONG, nonce, "10.1.2.3") is None
    assert discovery._parse_response(response, PIN_A, PIN_B, b"s" * 16, "10.1.2.3") is None
    changed = bytearray(response)
    changed[22] ^= 1  # Response TCP port bytes are covered by the HMAC.
    assert discovery._parse_response(bytes(changed), PIN_A, PIN_B, nonce, "10.1.2.3") is None
    assert discovery._parse_response(response, PIN_A, PIN_B, nonce, "8.8.8.8") is None
    assert discovery._parse_response(response, PIN_A, PIN_B, nonce, "fd00::1") is None
    assert discovery._answer_query(query, PIN_B, PIN_A, 45678, "8.8.8.8") is None


def test_exact_size_protocol_and_route_bounds():
    query = discovery._make_query(PIN_A, PIN_B, b"q" * 16)
    assert discovery._answer_query(query + b"x", PIN_B, PIN_A, 1234, "127.0.0.1") is None
    assert discovery._answer_query(query[:5] + b"\x02" + query[6:], PIN_B, PIN_A, 1234, "127.0.0.1") is None
    with pytest.raises(ValueError):
        discovery._normalize_routes(
            tuple((PIN_A, PIN_B.hex(), 1234) for _ in range(discovery.MAX_DISCOVERY_ROUTES + 1))
        )


def test_discover_once_and_responder_shutdown_on_empty_routes():
    responder = discovery.DiscoveryResponder(host="127.0.0.1")
    try:
        responder.update(((PIN_B, PIN_A.hex(), 39123),))
        assert responder._ready.wait(1)
        result = discovery.discover_once(PIN_A, PIN_B, timeout=0.6, broadcast_address="127.0.0.1")
        assert result == (("127.0.0.1", 39123),)
        responder.update(())
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and responder._ready.is_set():
            time.sleep(0.01)
        assert not responder._ready.is_set()
        assert discovery.discover_once(PIN_A, PIN_B, timeout=0.25, broadcast_address="127.0.0.1") == ()
    finally:
        responder.close()
    assert not responder._thread.is_alive()


def test_responder_rejects_non_private_listener_host():
    with pytest.raises(ValueError):
        discovery.DiscoveryResponder(host="8.8.8.8")


def test_route_probe_is_private_only_and_last_octet_255_is_not_special():
    assert network.discovery_route_source("127.0.0.1") == "127.0.0.1"
    with pytest.raises(ValueError):
        network.discovery_route_source("8.8.8.8")

    class FakeSocket:
        family = network.socket.AF_INET
        type = network.socket.SOCK_DGRAM

        def getsockname(self):
            return ("10.0.0.2", 0)

        def sendto(self, packet, destination):
            self.sent = (packet, destination)
            return len(packet)

    original = network.socket.socket
    fake = FakeSocket()
    try:
        network.socket.socket = FakeSocket
        packet = discovery._header(discovery._RESPONSE) + b"x" * 50
        assert network.send_discovery_packet(fake, packet, ("10.0.1.255", 12345)) == len(packet)
    finally:
        network.socket.socket = original

    unbound = network.socket.socket(network.socket.AF_INET, network.socket.SOCK_DGRAM)
    try:
        with pytest.raises(PermissionError):
            network.send_discovery_packet(
                unbound, discovery._header(discovery._QUERY) + b"x" * 48, ("127.0.0.1", network.DISCOVERY_PORT)
            )
    finally:
        unbound.close()


def test_audit_guard_allows_only_bounded_discovery_udp():
    code = '''
import socket
from myai.app import network
from myai.app.guard import install_demo_guard
from myai.app.network import discovery_route_source, send_discovery_packet
receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
# A free port stands in for the fixed one, which a running MyAI or a parallel test may hold.
receiver.bind(("127.0.0.1", 0))
DISCOVERY_PORT = network.DISCOVERY_PORT = receiver.getsockname()[1]
install_demo_guard(allow_model_network=True)
assert discovery_route_source("127.0.0.1") == "127.0.0.1"
sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sender.bind(("127.0.0.1", 0))
packet = b"MYAD\\x01\\x01" + b"n" * 16 + b"t" * 32
send_discovery_packet(sender, packet, ("127.0.0.1", DISCOVERY_PORT))
receiver.recvfrom(64)
def denied(call):
    try: call()
    except PermissionError: return
    raise AssertionError("unapproved UDP send unexpectedly passed")
denied(lambda: sender.sendto(packet, ("127.0.0.1", DISCOVERY_PORT)))
denied(lambda: send_discovery_packet(sender, b"anything", ("127.0.0.1", DISCOVERY_PORT)))
denied(lambda: send_discovery_packet(sender, packet, ("127.0.0.1", DISCOVERY_PORT + 1)))
denied(lambda: send_discovery_packet(sender, packet, ("8.8.8.8", DISCOVERY_PORT)))
receiver.close()
sender.close()
print("discovery network guard passed")
'''
    root = Path(__file__).resolve().parents[1]
    names = ('HOME', 'PATH', 'SystemRoot', 'WINDIR', 'USERPROFILE', 'TEMP', 'TMP')
    env = {name: os.environ[name] for name in names if name in os.environ}
    result = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "discovery network guard passed"
