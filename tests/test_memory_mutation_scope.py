"""Mutations must affect only the unique authorized memory object."""

import asyncio
from copy import deepcopy

import pytest
import test_assistant_credentials  # synthetic environment and import path
from assistant_patch import patch_assistant
import myai.assistant as assistant
from myai.memory_access import memory_authority
from myai.engine import ai_interaction
from myai.engine.memory import MemoryManager


@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize("collision", ["prefix_other_owner", "id_other_owner", "id_other_persona"])
def test_mutation_keeps_colliding_foreign_entry(tmp_path, monkeypatch, action, collision):
    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(ai_interaction, "_memory_manager", manager)
    monkeypatch.setattr(ai_interaction, "_memory_vector", None)
    patch_assistant(monkeypatch, "_owner_preferences", lambda owner: {})
    own = {"id": "abc-001", "owner": "alice", "character": "work", "text": "Eigene Erinnerung"}
    other = {
        "id": "abc-002" if collision == "prefix_other_owner" else "abc-001",
        "owner": "alice" if collision == "id_other_persona" else "bob",
        "character": "private" if collision == "id_other_persona" else "work",
        "text": "Andere Erinnerung",
    }
    manager.save([other, own])
    original_other = deepcopy(manager.load_all()[0])
    selected_id = "abc" if collision == "prefix_other_owner" else own["id"]
    message = (
        f"Korrigiere Erinnerung {selected_id}: Neue Erinnerung"
        if action == "edit"
        else f"Vergiss Erinnerung {selected_id}"
    )
    token = memory_authority.set(
        {
            "owner": "alice",
            "session_id": "session",
            "active": True,
            "message": message,
            "read_enabled": False,
            "write_enabled": True,
            "persona_name": "work",
        }
    )
    try:
        command = (
            f"edit\n{selected_id}\nNeue Erinnerung\nNeue Erinnerung" if action == "edit" else f"delete\n{selected_id}"
        )
        result = asyncio.run(ai_interaction.do_manage_memory(command, "session", "alice"))
    finally:
        memory_authority.reset(token)
    assert result.get("action") == action, result
    # The model picked the entry; the change runs after the person's click.
    assert manager.load_all()[1]["text"] == "Eigene Erinnerung"
    from myai.action_log import confirm

    confirm("alice", result["confirmation"]["id"])
    actual = manager.load_all()
    assert actual[0] == original_other
    if action == "edit":
        assert len(actual) == 2
        assert actual[1]["text"] == "Neue Erinnerung"
        assert actual[1]["owner"] == "alice"
        assert actual[1]["character"] == "work"
    else:
        assert actual == [original_other]


@pytest.mark.parametrize("action", ["edit", "delete"])
def test_ambiguous_authorized_entries_remain_unchanged(tmp_path, monkeypatch, action):
    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(ai_interaction, "_memory_manager", manager)
    monkeypatch.setattr(ai_interaction, "_memory_vector", None)
    patch_assistant(monkeypatch, "_owner_preferences", lambda owner: {})
    manager.save(
        [{"id": "same", "owner": "alice", "text": "Erste"}, {"id": "same", "owner": "alice", "text": "Zweite"}]
    )
    original = deepcopy(manager.load_all())
    message = "Korrigiere Erinnerung same: Neuer Text" if action == "edit" else "Vergiss Erinnerung same"
    token = memory_authority.set(
        {
            "owner": "alice",
            "session_id": "session",
            "active": True,
            "message": message,
            "read_enabled": False,
            "write_enabled": True,
            "persona_name": "",
        }
    )
    try:
        command = "edit\nsame\nNeuer Text\nNeuer Text" if action == "edit" else "delete\nsame"
        result = asyncio.run(ai_interaction.do_manage_memory(command, "session", "alice"))
    finally:
        memory_authority.reset(token)
    assert "ambiguous" in result.get("error", "")
    assert manager.load_all() == original


@pytest.mark.parametrize("foreign_first", [True, False])
def test_manual_delete_keeps_other_owners_duplicate_id(tmp_path, monkeypatch, foreign_first):
    from myai.api.memory import memory_routes

    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    own = {"id": "duplicate", "owner": "alice", "text": "Eigene Erinnerung"}
    other = {"id": "duplicate", "owner": "bob", "text": "Fremde Erinnerung"}
    manager.save([other, own] if foreign_first else [own, other])
    foreign = deepcopy(next(m for m in manager.load_all() if m["owner"] == "bob"))
    router = memory_routes.setup_memory_routes(manager, None)
    delete = next(r.endpoint for r in router.routes if r.path == "/api/memory/{memory_id}" and "DELETE" in r.methods)
    assert delete(object(), "duplicate")["ok"] is True
    assert manager.load_all() == [foreign]


def test_manual_delete_rejects_same_owner_duplicate_ids(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from myai.api.memory import memory_routes

    manager = MemoryManager(str(tmp_path))
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    manager.save(
        [
            {"id": "duplicate", "owner": "alice", "text": "Erste"},
            {"id": "duplicate", "owner": "alice", "text": "Zweite"},
        ]
    )
    original = deepcopy(manager.load_all())
    router = memory_routes.setup_memory_routes(manager, None)
    delete = next(r.endpoint for r in router.routes if r.path == "/api/memory/{memory_id}" and "DELETE" in r.methods)
    with pytest.raises(HTTPException) as error:
        delete(object(), "duplicate")
    assert error.value.status_code == 409
    assert manager.load_all() == original


@pytest.mark.parametrize("action", ["add", "edit", "delete"])
def test_assistant_never_writes_legacy_global_vector_index(tmp_path, monkeypatch, action):
    class Vector:
        healthy = True

        def add(self, *args):
            raise AssertionError("legacy vector write")

        def remove(self, *args):
            raise AssertionError("legacy vector delete")

    # Calls are tracked separately because legacy handlers intentionally catch errors.
    calls = []
    vector = Vector()
    vector.add = lambda *args: calls.append(("add", args))
    vector.remove = lambda *args: calls.append(("remove", args))
    manager = MemoryManager(str(tmp_path))
    manager.save([{"id": "own-id", "owner": "alice", "text": "Alter Text"}])
    monkeypatch.setattr(ai_interaction, "_memory_manager", manager)
    monkeypatch.setattr(ai_interaction, "_memory_vector", vector)
    patch_assistant(monkeypatch, "_owner_preferences", lambda owner: {})
    message, command = {
        "add": ("Merke dir: Neuer Text", "add\nNeuer Text\nfact\nNeuer Text"),
        "edit": ("Korrigiere Erinnerung own-id: Neuer Text", "edit\nown-id\nNeuer Text\nNeuer Text"),
        "delete": ("Vergiss Erinnerung own-id", "delete\nown-id"),
    }[action]
    token = memory_authority.set(
        {
            "owner": "alice",
            "session_id": "session",
            "active": True,
            "message": message,
            "read_enabled": False,
            "write_enabled": True,
            "persona_name": "",
        }
    )
    try:
        result = asyncio.run(ai_interaction.do_manage_memory(command, "session", "alice"))
    finally:
        memory_authority.reset(token)
    assert result.get("action") == action, result
    assert calls == []


def test_manual_assistant_delete_never_writes_legacy_global_vector_index(tmp_path, monkeypatch):
    from myai.api.memory import memory_routes

    class Vector:
        healthy = True

        def __init__(self):
            self.removed = []

        def remove(self, value):
            self.removed.append(value)

    vector = Vector()
    manager = MemoryManager(str(tmp_path))
    manager.save([{"id": "same", "owner": "alice", "text": "Eigene"}, {"id": "same", "owner": "bob", "text": "Fremde"}])
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    router = memory_routes.setup_memory_routes(manager, None, vector)
    delete = next(r.endpoint for r in router.routes if r.path == "/api/memory/{memory_id}" and "DELETE" in r.methods)
    assert delete(object(), "same")["ok"] is True
    assert vector.removed == []
    assert len(manager.load_all()) == 1 and manager.load_all()[0]["owner"] == "bob"


@pytest.mark.parametrize("action", ["add", "edit"])
def test_manual_add_edit_never_touch_the_global_vector(tmp_path, monkeypatch, action):
    from myai.api.memory import memory_routes
    from myai.engine.request_models import MemoryAddRequest
    import myai.engine.auth_helpers

    class Vector:
        healthy = True

        def __init__(self):
            self.calls = []

        def add(self, *args):
            self.calls.append(("add", args))

        def remove(self, *args):
            self.calls.append(("remove", args))

    vector = Vector()
    manager = MemoryManager(str(tmp_path))
    manager.save([{"id": "owned-id", "owner": "alice", "text": "Alter Text"}])
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    monkeypatch.setattr(myai.engine.auth_helpers, "require_privilege", lambda request, key: "alice")
    router = memory_routes.setup_memory_routes(manager, None, vector)
    if action == "add":
        add = next(r.endpoint for r in router.routes if r.path == "/api/memory/add")
        result = asyncio.run(add(object(), MemoryAddRequest(text="Neuer Fakt")))
        assert any(m["text"] == "Neuer Fakt" and m["owner"] == "alice" for m in manager.load_all())
    else:
        edit = next(r.endpoint for r in router.routes if r.path == "/api/memory/{memory_id}" and "PUT" in r.methods)
        result = edit(object(), "owned-id", text="Korrigierter Fakt", category=None)
        assert manager.load_all()[0]["text"] == "Korrigierter Fakt"
    assert result["ok"] is True
    assert vector.calls == []
