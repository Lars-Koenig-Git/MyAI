import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials
import myai.base.secret_storage as secrets
from myai.app import device_sync_store as store
from myai.app.direct_note_session import _identity


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setattr(secrets, '_fernet', Fernet(Fernet.generate_key()))
    engine = create_engine('sqlite:///:memory:')
    maker = sessionmaker(bind=engine, autoflush=False)
    with maker.begin() as db:
        store.init_store(db)
    yield maker
    engine.dispose()


def test_identity_encrypted_and_scoped(sessions):
    with sessions() as db:
        first = store.get_identity(db, 'alice', _identity)
        assert store.get_identity(db, 'alice', lambda: pytest.fail('factory called twice')) == first
        other = store.get_identity(db, 'bob', _identity)
        assert first[2] != other[2]
        raw = db.execute(
            text('select private_key from myai_device_sync_identity where owner=:owner'), {'owner': 'alice'}
        ).scalar_one()
        assert raw.startswith('enc:') and first[1].decode() not in raw
        db.rollback()
    with sessions() as db:
        assert db.query(store.DeviceIdentity).count() == 0


def test_peers_baselines_cas_and_delete(sessions):
    cert, _, pin = _identity()
    baseline = {('note', 'n'): 'a' * 64, ('calendar', 'c'): None}
    with sessions() as db:
        peer = store.save_peer(
            db, 'alice', cert, pin, baseline, expected=None, role='connect', host='192.168.1.5', port=1234
        )
        assert store.read_peer(db, 'alice', pin) == peer
        assert store.list_peers(db, 'bob') == []
        changed = store.save_peer(db, 'alice', cert, pin, {}, expected=peer, role='listen', host='0.0.0.0', port=1234)
        assert changed['revision'] == 2
        with pytest.raises(ValueError):
            store.save_peer(db, 'alice', cert, pin, baseline, expected=peer, role='connect', host='localhost', port=1)
        assert not store.remove_peer(db, 'alice', pin, expected=peer)
        db.commit()
    with sessions() as db:
        assert store.read_peer(db, 'alice', pin) == changed
        assert store.remove_peer(db, 'alice', pin, expected=changed)
        db.rollback()
    with sessions() as db:
        assert store.read_peer(db, 'alice', pin) == changed


def test_invalid_inputs(sessions):
    cert, key, pin = _identity()
    with sessions() as db:
        for args in [
            (cert, 'f' * 64, {}),
            (cert, pin, {('note', 'n'): 'bad'}),
            (cert, pin, {('task', 'n'): None}),
        ]:
            with pytest.raises(ValueError):
                store.save_peer(db, 'a', *args, expected=None, role='connect', host='localhost', port=1)
        with pytest.raises(ValueError):
            store.get_identity(db, 'a', lambda: (cert, b'invalid', pin))


def test_pending_projection_distinguishes_idle_empty_and_nonempty(sessions):
    cert, _, pin = _identity()
    baseline = {('note', 'one'): 'a' * 64}
    pending = {('note', 'one'): None}
    with sessions.begin() as db:
        peer = store.save_peer(
            db, 'a', cert, pin, baseline, expected=None, role='connect', host='localhost', port=1234, pending={}
        )
        assert peer['pending'] == {}
        peer = store.save_peer(
            db, 'a', cert, pin, baseline, expected=peer, role='connect', host='localhost', port=1234, pending=pending
        )
        assert peer['pending'] == pending and peer['baseline'] == baseline
    with sessions.begin() as db:
        peer = store.read_peer(db, 'a', pin)
        assert peer['pending'] == pending
        stale = peer
        peer = store.save_peer(db, 'a', cert, pin, pending, expected=peer, role='connect', host='localhost', port=1234)
        assert peer['pending'] is None
        with pytest.raises(ValueError):
            store.save_peer(
                db, 'a', cert, pin, baseline, expected=stale, role='connect', host='localhost', port=1234, pending={}
            )


def test_agreed_chat_settings_go_with_their_peer(sessions):
    maker = sessionmaker(bind=sessions.kw['bind'])
    cert, _, pin = _identity()
    with maker.begin() as db:
        assert store.read_chat_bases(db, 'a', pin) == {}
        store.init_store(db)
        peer = store.save_peer(db, 'a', cert, pin, {}, expected=None, role='listen', host='localhost', port=1234)
        store.remember_chat_bases(db, 'a', pin, set(), {('c1', 'a' * 64): {'name': 'Alt'}})
        store.remember_chat_bases(db, 'a', pin, {('c1', 'a' * 64)}, {('c1', 'b' * 64): {'name': 'Neu'}})
        assert store.read_chat_bases(db, 'a', pin) == {
            ('c1', 'a' * 64): {'name': 'Alt'},
            ('c1', 'b' * 64): {'name': 'Neu'},
        }
        store.remember_chat_bases(db, 'a', pin, {('c1', 'b' * 64)}, {})
        assert store.read_chat_bases(db, 'a', pin) == {('c1', 'b' * 64): {'name': 'Neu'}}
        assert store.remove_peer(db, 'a', pin, expected=peer)
        assert store.read_chat_bases(db, 'a', pin) == {}
