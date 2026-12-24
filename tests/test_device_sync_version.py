"""Synthetic protocol-version checks for direct device sync."""

import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # prepare the synthetic import settings
from myai.app import device_records
from myai.app.direct_note_session import PreviewSession, persistent_identity


def test_packet_requires_exact_protocol_and_chat_bases():
    packet = {
        'version': 50,
        'records': [],
        'excluded': 0,
        'blocked': [],
        'baseline': [],
        'pending': None,
        'chat_bases': [],
    }
    assert device_records.normalize_packet(packet) == packet
    for wrong in (49, 51, 50.0, '50', None):
        with pytest.raises(ValueError):
            device_records.normalize_packet({**packet, 'version': wrong})
    del packet['chat_bases']
    with pytest.raises(ValueError):
        device_records.normalize_packet(packet)


def _wait_complete(*sessions):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if all(session.status()['state'] == 'complete' for session in sessions):
            return
        time.sleep(0.01)
    raise AssertionError([session.status() for session in sessions])


@pytest.mark.parametrize('peer_protocols', (None, [], ['myai-sync/49']))
def test_tls_requires_protocol_50(monkeypatch, peer_protocols):
    negotiated = {}

    def sync_for(owner):
        def run(conn, *, protocol_version, peer_fingerprint, initiator, check_access, **kwargs):
            device_records.confirm_sync_mode(
                conn,
                peer_fingerprint=peer_fingerprint,
                initiator=initiator,
                check_access=check_access,
            )
            negotiated[owner] = protocol_version
            return protocol_version

        return run

    left = PreviewSession(owner='left', synchronize=sync_for('left'), identity=persistent_identity(), ready_timeout=10)
    right = PreviewSession(
        owner='right', synchronize=sync_for('right'), identity=persistent_identity(), ready_timeout=10
    )
    if peer_protocols is not None:
        original_context = PreviewSession._context

        def no_alpn_context(self, peer_certificate, server):
            context = original_context(self, peer_certificate, server)
            if self is right:
                context.set_alpn_protocols(peer_protocols)
            return context

        monkeypatch.setattr(PreviewSession, '_context', no_alpn_context)
    try:
        address = left.start_listener(
            host='127.0.0.1',
            port=0,
            peer_certificate=right.offer['certificate'],
            peer_fingerprint=right.offer['fingerprint'],
        )
        right.start_connect(
            **address, peer_certificate=left.offer['certificate'], peer_fingerprint=left.offer['fingerprint']
        )
        if peer_protocols is None:
            _wait_complete(left, right)
            assert negotiated == {'left': 50, 'right': 50}
        else:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and any(x.status()['state'] != 'failed' for x in (left, right)):
                time.sleep(0.01)
            assert all(x.status()['state'] == 'failed' for x in (left, right))
            assert not negotiated
    finally:
        left.stop()
        right.stop()


def test_sync_and_note_compare_modes_fail_closed():
    from myai.app.device_records import confirm_sync_mode

    left = PreviewSession(
        owner='sync',
        synchronize=lambda conn, **kwargs: confirm_sync_mode(
            conn,
            peer_fingerprint=kwargs['peer_fingerprint'],
            initiator=kwargs['initiator'],
            check_access=kwargs['check_access'],
        ),
        identity=persistent_identity(),
        ready_timeout=10,
    )
    right = PreviewSession(owner='compare', notes={}, identity=persistent_identity(), ready_timeout=10)
    try:
        address = left.start_listener(
            host='127.0.0.1',
            port=0,
            peer_certificate=right.offer['certificate'],
            peer_fingerprint=right.offer['fingerprint'],
        )
        right.start_connect(
            **address, peer_certificate=left.offer['certificate'], peer_fingerprint=left.offer['fingerprint']
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            states = (left.status()['state'], right.status()['state'])
            if all(state in {'failed', 'expired'} for state in states):
                break
            time.sleep(0.01)
        assert (left.status()['state'], right.status()['state']) == ('failed', 'failed')
        assert left.status()['result'] is None and right.status()['result'] is None
    finally:
        left.stop()
        right.stop()
