"""M2: „Vergessen“ acts at once; „Rückgängig“ brings the memory back unchanged, also on other devices."""

from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from myai.api.memory import memory_routes
from myai.engine.memory import MemoryManager

from test_device_memory_sync import _entries, _memory, _pair, devices  # noqa: F401  the real sync session


def _rows():
    return [
        {
            "id": "other",
            "owner": "bob",
            "text": "Fremde Erinnerung",
            "timestamp": 1,
            "source": "user",
            "category": "fact",
            "uses": 0,
        },
        {
            "id": "keep",
            "owner": "alice",
            "text": "Erste",
            "timestamp": 2,
            "source": "user",
            "category": "fact",
            "uses": 1,
        },
        {
            "id": "pin",
            "owner": "alice",
            "text": "Angeheftet",
            "timestamp": 3,
            "source": "user",
            "category": "preference",
            "uses": 4,
            "pinned": True,
        },
        {
            "id": "last",
            "owner": "alice",
            "text": "Letzte",
            "timestamp": 4,
            "source": "user",
            "category": "fact",
            "uses": 0,
        },
    ]


def test_forget_and_restore_give_back_the_same_list(tmp_path):
    manager = MemoryManager(str(tmp_path))
    manager.save(_rows())
    before = manager.load_all()
    manager.forget("pin", "alice")
    assert [row["id"] for row in manager.load_all()] == ["other", "keep", "last"]
    with pytest.raises(KeyError):
        manager.restore("pin", "bob")  # only the person who forgot it
    manager.restore("pin", "alice")
    assert manager.load_all() == before, "unchanged, pinned and at its old place"
    with pytest.raises(KeyError):
        manager.restore("pin", "alice")  # once


def test_forget_touches_only_the_owner_and_restore_ends(tmp_path, monkeypatch):
    manager = MemoryManager(str(tmp_path))
    manager.save([*_rows(), {"id": "other", "owner": "alice", "text": "Gleiche Kennung", "timestamp": 5}])
    manager.forget("other", "alice")
    assert [row["owner"] for row in manager.load_all() if row["id"] == "other"] == ["bob"]
    with pytest.raises(KeyError):
        manager.forget("missing", "alice")
    monkeypatch.setattr(MemoryManager, "FORGOTTEN_SECONDS", -1)
    with pytest.raises(KeyError):
        manager.restore("other", "alice")  # too late: the message is long gone


def test_restore_refuses_when_the_memory_came_back_meanwhile(tmp_path):
    manager = MemoryManager(str(tmp_path))
    manager.save(_rows())
    gone = manager.forget("keep", "alice")
    manager.save([*manager.load_all(), deepcopy(gone)])  # e.g. a device sync brought it back
    with pytest.raises(ValueError):
        manager.restore("keep", "alice")
    assert [row["id"] for row in manager.load_all()].count("keep") == 1


def test_restore_takes_the_deleted_marks_off_a_replacement_chain(tmp_path):
    manager = MemoryManager(str(tmp_path))
    base = {"owner": "alice", "source": "user", "category": "fact", "uses": 0}
    manager.save(
        [
            {**base, "id": "old", "text": "Alt", "timestamp": 1, "superseded_by": "mid", "superseded_at": 2},
            {
                **base,
                "id": "mid",
                "text": "Mitte",
                "timestamp": 2,
                "replaces_id": "old",
                "superseded_by": "new",
                "superseded_at": 3,
            },
            {**base, "id": "new", "text": "Neu", "timestamp": 3, "replaces_id": "mid"},
        ]
    )
    before = manager.load_all()
    manager.forget("mid", "alice")
    marked = {row["id"]: row for row in manager.load_all()}
    assert marked["old"]["superseded_entry_deleted"] is True
    assert marked["new"]["replacement_origin_deleted"] is True
    manager.restore("mid", "alice")
    assert manager.load_all() == before


@pytest.mark.parametrize("forget_order", [("old", "new"), ("new", "old")])
@pytest.mark.parametrize("restore_order", [("old", "new"), ("new", "old")])
def test_forgetting_a_whole_chain_and_undoing_keeps_it_valid(tmp_path, forget_order, restore_order):
    from myai.app.device_memory_records import _components, _index, _valid_component

    base = {"owner": "alice", "source": "user", "category": "fact", "uses": 0}
    manager = MemoryManager(str(tmp_path))
    manager.save(
        [
            {**base, "id": "old", "text": "Alt", "timestamp": 1, "superseded_by": "new", "superseded_at": 2},
            {**base, "id": "new", "text": "Neu", "timestamp": 2, "replaces_id": "old"},
        ]
    )
    before = manager.load_all()
    for ident in forget_order:
        manager.forget(ident, "alice")
    for ident in restore_order:
        manager.restore(ident, "alice")
    entries = manager.load_all()
    # Undone in another order, the two may swap places; their content is exactly as before.
    assert sorted(entries, key=lambda row: row["id"]) == sorted(before, key=lambda row: row["id"])
    index = _index(entries)
    components = _components(index)
    assert all(_valid_component(index, components[ident], "alice") for ident in index)


def test_a_neighbour_gone_meanwhile_is_marked_on_undo(tmp_path):
    base = {"owner": "alice", "source": "user", "category": "fact", "uses": 0}
    manager = MemoryManager(str(tmp_path))
    manager.save(
        [
            {**base, "id": "old", "text": "Alt", "timestamp": 1, "superseded_by": "new", "superseded_at": 2},
            {**base, "id": "new", "text": "Neu", "timestamp": 2, "replaces_id": "old"},
        ]
    )
    manager.forget("new", "alice")
    manager.forget("old", "alice")
    manager.restore("new", "alice")
    assert {row["id"]: row for row in manager.load_all()}["new"]["replacement_origin_deleted"] is True


def test_routes_forget_and_undo(tmp_path, monkeypatch):
    manager = MemoryManager(str(tmp_path))
    manager.save(_rows())
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    app = FastAPI()
    app.include_router(memory_routes.setup_memory_routes(manager, None))
    client = TestClient(app)
    before = manager.load_all()
    assert client.delete("/api/memory/pin").status_code == 200
    assert client.delete("/api/memory/other").status_code == 404, "bob's memory is not alice's"
    restored = client.post("/api/memory/pin/restore")
    assert restored.status_code == 200 and restored.json()["memory"]["pinned"] is True
    assert manager.load_all() == before
    again = client.post("/api/memory/pin/restore")
    assert again.status_code == 404 and again.json()["detail"] == "Das lässt sich nicht mehr rückgängig machen."


def test_undo_reaches_the_other_device(devices):  # noqa: F811
    (phone, _phone_sessions, _, phone_memory), (desktop, _desktop_sessions, _, desktop_memory) = devices
    phone_memory.save(
        [
            _memory(phone_memory, phone, "undo-me", "Synthetische Lieblingsfarbe Grün", pinned=True),
            _memory(phone_memory, phone, "stays", "Synthetischer Fakt"),
        ]
    )
    for session in _pair(devices):
        session.stop()
    assert set(_entries(desktop_memory, desktop)) == {"undo-me", "stays"}

    # Forgotten and synced: gone there too. „Rückgängig“ afterwards: back there with its pin.
    phone_memory.forget("undo-me", phone)
    for session in _pair(devices):
        session.stop()
    assert set(_entries(desktop_memory, desktop)) == {"stays"}
    phone_memory.restore("undo-me", phone)
    for session in _pair(devices):
        session.stop()
    copied = _entries(desktop_memory, desktop)
    assert copied["undo-me"]["text"] == "Synthetische Lieblingsfarbe Grün" and copied["undo-me"]["pinned"] is True

    # Forgotten and undone before the next sync: nothing changes on the other device.
    phone_memory.forget("stays", phone)
    phone_memory.restore("stays", phone)
    for session in _pair(devices):
        session.stop()
    assert set(_entries(desktop_memory, desktop)) == {"undo-me", "stays"}
    assert set(_entries(phone_memory, phone)) == {"undo-me", "stays"}
