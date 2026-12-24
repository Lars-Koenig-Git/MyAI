import asyncio

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save
import myai.assistant as assistant
from myai import model_roles
import myai.api.prefs_routes as prefs


@pytest.fixture(autouse=True)
def preference_file(monkeypatch, tmp_path):
    monkeypatch.setattr(prefs, "PREFS_FILE", str(tmp_path / "prefs.json"))


def _record(owner, provider, model):
    saved = assistant.read_provider(owner, provider)
    return {
        "provider": provider,
        "model": model,
        "base_url": saved["base_url"],
        "key": saved["key"],
    }


def _set_role(owner, role, provider, model, api=None):
    record = assistant.read_provider(owner, provider)
    selection = {"provider": provider, "model": model, "base_url": record["base_url"]}
    if api is not None:
        selection["api"] = api
    return asyncio.run(model_roles.set_model_roles(request(owner, {"roles": {role: selection}})))


def test_chat_default_roles_follow_current_turn_model_and_provider(database):
    save("alice", "openai", "configured-openai", "openai-secret")
    save("alice", "anthropic", "configured-anthropic", "anthropic-secret")

    first_turn = _record("alice", "openai", "turn-model-one")
    same_provider_switch = _record("alice", "openai", "turn-model-two")
    other_provider_switch = _record("alice", "anthropic", "turn-model-three")

    first = model_roles.resolve_role("alice", "research", chat_model=first_turn)
    assert (first["provider"], first["model"], first["key"]) == ("openai", "turn-model-one", "openai-secret")
    assert (
        model_roles.resolve_role("alice", "deep_research", chat_model=same_provider_switch)["model"] == "turn-model-two"
    )
    research = model_roles.resolve_role("alice", "research", chat_model=other_provider_switch)
    assert (research["provider"], research["model"], research["key"]) == (
        "anthropic",
        "turn-model-three",
        "anthropic-secret",
    )


def test_unset_default_can_use_configured_main_but_explicit_null_inherits_chat(database):
    save("alice", "openai", "configured-chat", "openai-secret")
    main = {
        "provider": "openai",
        "model": "saved-main",
        "base_url": assistant.read_provider("alice", "openai")["base_url"],
    }
    asyncio.run(model_roles.set_model_roles(request("alice", {"roles": {"main": main}})))

    assert model_roles.resolve_role("alice", "research")["model"] == "saved-main"
    _set_role("alice", "research", "openai", "explicit-research")
    asyncio.run(model_roles.set_model_roles(request("alice", {"roles": {"research": None}})))
    inherited = model_roles.resolve_role("alice", "research", chat_model=_record("alice", "openai", "current-chat"))
    assert inherited["model"] == "current-chat"


def test_research_and_deep_research_overrides_are_independent_and_resettable(database):
    save("alice", "openai", "default", "openai-secret")
    save("alice", "anthropic", "default", "anthropic-secret")
    _set_role("alice", "research", "openai", "research-specialist")
    _set_role("alice", "deep_research", "anthropic", "deep-research-specialist")
    chat = _record("alice", "openai", "current-chat")

    research = model_roles.resolve_role("alice", "research", chat_model=chat)
    deep = model_roles.resolve_role("alice", "deep_research", chat_model=chat)
    assert (research["provider"], research["model"]) == ("openai", "research-specialist")
    assert (deep["provider"], deep["model"]) == ("anthropic", "deep-research-specialist")

    asyncio.run(model_roles.set_model_roles(request("alice", {"roles": {"research": None, "deep_research": None}})))
    assert model_roles.resolve_role("alice", "research", chat_model=chat)["model"] == "current-chat"
    assert model_roles.resolve_role("alice", "deep_research", chat_model=chat)["model"] == "current-chat"


def test_invalid_explicit_research_binding_does_not_fall_back_to_valid_chat(database):
    save("alice", "openai", "configured", "openai-secret")
    _set_role("alice", "research", "openai", "saved-research")
    preferences = assistant._owner_preferences("alice")
    preferences[model_roles._PREF_KEY]["research"]["invalidated"] = True
    prefs._save_for_user("alice", preferences)

    current_chat = _record("alice", "openai", "valid-current-chat")
    assert model_roles.resolve_role("alice", "research", chat_model=current_chat) is None


def test_images_never_inherit_chat_and_together_requires_its_matching_protocol(database):
    save("alice", "openai", "chat", "openai-secret")
    save("alice", "together", "chat", "together-secret")
    current_chat = _record("alice", "openai", "selected-chat")

    assert model_roles.resolve_role("alice", "images", chat_model=current_chat) is None
    with pytest.raises(HTTPException) as error:
        _set_role("alice", "images", "together", "Qwen/Qwen-Image", api="openai-images")
    assert getattr(error.value, "status_code", None) == 422

    _set_role("alice", "images", "together", "Qwen/Qwen-Image", api="together-images")
    image = model_roles.resolve_role("alice", "images", chat_model=current_chat)
    assert (image["provider"], image["model"], image["api"], image["key"]) == (
        "together",
        "Qwen/Qwen-Image",
        "together-images",
        "together-secret",
    )
