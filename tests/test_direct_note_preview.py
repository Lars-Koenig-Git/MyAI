import hashlib
import socket
import ssl
import threading

import pytest
from sqlalchemy import Boolean, Column, DateTime, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker


from synthetic_certificates import identities  # reusable disposable certificate fixture
from myai.app.direct_note_preview import NOTE_FIELDS, exchange, preview, snapshot

Base = declarative_base()
attrs = {'__tablename__': 'notes', 'id': Column(String, primary_key=True)}
for field in NOTE_FIELDS - {'id'}:
    kind = (
        DateTime
        if field in {'created_at', 'updated_at'}
        else Boolean
        if field in {'pinned', 'archived'}
        else Integer
        if field == 'sort_order'
        else String
    )
    attrs[field] = Column(kind)
Note = type('Note', (Base,), attrs)


def test_snapshot_scopes_owner_and_does_not_flush():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all([Note(id='a', owner='alice', title='one'), Note(id='b', owner='bob', title='secret')])
    session.commit()
    before = snapshot(session, Note, owner='alice')
    session.add(Note(id='pending', owner='alice'))
    assert snapshot(session, Note, owner='alice') == before
    assert set(before) == {'a'}
    assert session.query(Note).filter_by(id='pending').count() == 1  # normal autoflush still works
    assert preview(before, before) == [{'id': 'a', 'status': 'already_equal'}]
    assert preview(before, {}) == [{'id': 'a', 'status': 'needs_common_base'}]
    with pytest.raises(ValueError):
        snapshot(session, Note, owner='')


def run_exchange(identities, *, client='paired', server_pin='server'):
    ca, ids = identities
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.minimum_version = ssl.TLSVersion.TLSv1_2
    server_context.load_cert_chain(*ids['server'][:2])
    server_context.load_verify_locations(cafile=str(ca))
    server_context.verify_mode = ssl.CERT_REQUIRED
    client_context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(ca))
    client_context.load_cert_chain(*ids[client][:2])
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    listener.settimeout(3)
    results = []
    digest = hashlib.sha256(b'synthetic').hexdigest()

    def server():
        try:
            with listener, listener.accept()[0] as raw:
                raw.settimeout(3)
                with server_context.wrap_socket(raw, server_side=True) as conn:
                    results.append(
                        exchange(
                            conn,
                            peer_fingerprint=ids['paired'][2],
                            local={'same': digest, 'only-server': digest},
                            initiator=False,
                        )
                    )
        except (ValueError, OSError) as exc:
            results.append(exc)

    worker = threading.Thread(target=server)
    worker.start()
    try:
        with socket.create_connection(listener.getsockname(), timeout=3) as raw:
            with client_context.wrap_socket(raw, server_hostname='127.0.0.1') as conn:
                client_result = exchange(
                    conn,
                    peer_fingerprint=ids[server_pin][2],
                    local={'same': digest, 'only-client': digest},
                    initiator=True,
                )
    except (ValueError, OSError) as exc:
        client_result = exc
    worker.join(5)
    assert not worker.is_alive()
    return client_result, results[0]


def test_two_devices_compare_without_applying(identities):
    first, second = run_exchange(identities)
    expected = [
        {'id': 'only-client', 'status': 'needs_common_base'},
        {'id': 'only-server', 'status': 'needs_common_base'},
        {'id': 'same', 'status': 'already_equal'},
    ]
    assert first == second == expected


def test_unpaired_peer_rejected(identities):
    _, server = run_exchange(identities, client='other')
    assert str(server) == 'Unpaired peer'
    client, _ = run_exchange(identities, server_pin='other')
    assert str(client) == 'Unpaired peer'


def test_invalid_frame_and_schema_rejected():
    from myai.app.direct_note_preview import _receive

    class Socket:
        def __init__(self, payload):
            self.payload = payload

        def recv(self, n):
            result, self.payload = self.payload[:n], self.payload[n:]
            return result

    import struct

    for payload in (
        b'{"version":2,"notes":{}}',
        b'{"version":1,"notes":{},"notes":{}}',
        b'{"version":1,"notes":{"n":"bad"}}',
    ):
        with pytest.raises(ValueError):
            _receive(Socket(struct.pack('!I', len(payload)) + payload))
    with pytest.raises(ValueError):
        _receive(Socket(struct.pack('!I', 2000000)))
