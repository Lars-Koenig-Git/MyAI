"""N1 a: „Automatisch lernen“ pflegt auf genau einem Gerät der Person; nichts wird doppelt bezahlt."""

import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # synthetic settings before the application is imported
import myai.base.database as database
from myai import upkeep
from myai.app import account_store, device_key_transfer, device_sync_store
from myai.base.database import Base

OWN = 'b' * 64


@pytest.fixture
def device(tmp_path, monkeypatch):
    """A PC with its device code ``OWN`` and the coupled devices in ``peers`` (code: kind or None)."""
    engine = create_engine(f'sqlite:///{tmp_path / "device.sqlite"}')
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    with sessions.begin() as db:
        db.add(device_sync_store.DeviceIdentity(owner='lea', certificate='-', private_key='-', pin_hex=OWN))
    peers = {}
    monkeypatch.setattr(device_sync_store, 'list_peers', lambda db, owner: [{'pin_hex': pin} for pin in sorted(peers)])

    def couple(pin, kind, *, joined=True):
        peers[pin] = kind
        if joined:
            with sessions.begin() as db:
                account_store.mark_account_peer(db, 'lea', pin, kind)
        else:
            monkeypatch.setitem(device_key_transfer._kinds, ('lea', pin), kind)

    yield couple
    engine.dispose()


def test_exactly_one_of_two_pcs_looks_at_once(device):
    assert upkeep.turn('lea') == upkeep.NOW  # alone
    device('c' * 64, 'pc')
    assert upkeep.turn('lea') == upkeep.NOW  # the smaller device code goes first
    device('a' * 64, 'pc', joined=False)  # known from the last key exchange
    assert upkeep.turn('lea') == upkeep.LATER and not upkeep.runs_here('lea')


def test_a_coupled_phone_never_takes_the_looks_from_a_pc(device, monkeypatch):
    device('a' * 64, 'phone')
    assert upkeep.turn('lea') == upkeep.NOW
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert upkeep.turn('lea') == upkeep.NEVER  # the phone leaves it to the PC, as before


def test_after_a_restart_an_unknown_device_counts_as_a_pc(device):
    """Two PCs started anew, no key exchange yet: neither knows the other's kind. Still only one looks at once."""
    device('a' * 64, None, joined=False)
    assert upkeep.turn('lea') == upkeep.LATER  # the other has the smaller code
    device('a' * 64, 'phone', joined=False)
    assert upkeep.turn('lea') == upkeep.NOW


def test_the_other_pc_takes_over_only_what_stayed_due_for_an_hour(device, monkeypatch):
    device('a' * 64, 'pc')
    clock = {'now': 10_000.0}
    monkeypatch.setattr(upkeep, 'clock', lambda: clock['now'])

    class Kind:
        name = 'probe'
        due_now = [('lea', 'page')]
        looked = []

        def due(self, now, owner_exists=None):
            return list(self.due_now)

        async def look(self, owner, subject, app, forced):
            self.looked.append(clock['now'])
            return {'model': True}

    runner = upkeep.Runner()
    runner.add(Kind())
    asyncio.run(runner.round())
    clock['now'] += upkeep.TAKE_OVER - 60
    asyncio.run(runner.round())
    assert Kind.looked == []  # the first PC looks; its result comes with the sync
    # The first PC did look: the text is not due here any more, and the wait starts again next time.
    Kind.due_now = []
    asyncio.run(runner.round())
    Kind.due_now = [('lea', 'page')]
    clock['now'] += 120
    asyncio.run(runner.round())
    assert Kind.looked == []
    # It stays due (no model chosen there, or switched off): after an hour this PC takes over.
    clock['now'] += upkeep.TAKE_OVER
    asyncio.run(runner.round())
    assert Kind.looked == [clock['now']]
