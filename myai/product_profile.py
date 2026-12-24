"""Load and validate the public, user-data-free MyAI product profile."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any


DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "app" / "product_profile.json"

EXPECTED_WORKSPACES = ("chat", "mail", "calendar", "documents", "tasks", "brain")
EXPECTED_MAIL_SECTIONS = ("inbox", "contacts")
EXPECTED_ORGANIZER_SECTIONS = ("notes", "board", "list", "automations")
EXPECTED_CHAT_MODES = ("standard", "work", "research", "perspectives")


class ProductProfileError(ValueError):
    """Raised when the bundled MyAI profile violates the product contract."""


def _require_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProductProfileError(f"{field} must be an object")
    return value


def _require_id_sequence(value: Any, field: str, expected: tuple[str, ...]) -> None:
    if not isinstance(value, list):
        raise ProductProfileError(f"{field} must be an array")
    ids: list[str] = []
    for index, item in enumerate(value):
        entry = _require_mapping(item, f"{field}[{index}]")
        entry_id = entry.get("id")
        label = entry.get("label")
        if not isinstance(entry_id, str) or not entry_id:
            raise ProductProfileError(f"{field}[{index}].id must be a non-empty string")
        if not isinstance(label, str) or not label:
            raise ProductProfileError(f"{field}[{index}].label must be a non-empty string")
        ids.append(entry_id)
    if len(ids) != len(set(ids)):
        raise ProductProfileError(f"{field} contains duplicate ids")
    if tuple(ids) != expected:
        raise ProductProfileError(f"{field} ids must be {list(expected)} in that order")


def _validate_profile(profile: Any) -> dict[str, Any]:
    root = _require_mapping(profile, "profile")
    if root.get("schema_version") != 1:
        raise ProductProfileError("schema_version must be 1")
    if root.get("id") != "myai" or root.get("name") != "MyAI":
        raise ProductProfileError("profile identity must be myai/MyAI")
    if root.get("landing_workspace") != "chat":
        raise ProductProfileError("landing_workspace must be chat")

    _require_id_sequence(root.get("workspaces"), "workspaces", EXPECTED_WORKSPACES)
    _require_id_sequence(root.get("chat_modes"), "chat_modes", EXPECTED_CHAT_MODES)
    mail_workspace = next(item for item in root["workspaces"] if item["id"] == "mail")
    _require_id_sequence(mail_workspace.get("sections"), "workspaces.mail.sections", EXPECTED_MAIL_SECTIONS)
    organizer_workspace = next(item for item in root["workspaces"] if item["id"] == "tasks")
    _require_id_sequence(
        organizer_workspace.get("sections"),
        "workspaces.tasks.sections",
        EXPECTED_ORGANIZER_SECTIONS,
    )

    work_mode = _require_mapping(root.get("work_mode"), "work_mode")
    required_work_policy = {
        "runtime_mode": "agent",
        "visible_progress": True,
        "external_actions_require_approval": True,
        "skills_explained_in_ui": True,
        "context_explained_in_ui": True,
    }
    for key, expected in required_work_policy.items():
        if work_mode.get(key) != expected:
            raise ProductProfileError(f"work_mode.{key} must be {expected!r}")

    models = _require_mapping(root.get("models"), "models")
    required_model_policy = {
        "discovery": "cloud_first",
        "local_models": "advanced",
        "selection": "explicit",
        "silent_fallback": False,
    }
    for key, expected in required_model_policy.items():
        if models.get(key) != expected:
            raise ProductProfileError(f"models.{key} must be {expected!r}")

    providers = root.get("model_providers")
    if not isinstance(providers, list) or not providers:
        raise ProductProfileError("model_providers must be a non-empty array")
    provider_ids: list[str] = []
    provider_urls: list[str] = []
    for index, raw_provider in enumerate(providers):
        provider = _require_mapping(raw_provider, f"model_providers[{index}]")
        for field in ("id", "label", "base_url", "key_url", "key_placeholder", "description"):
            if not isinstance(provider.get(field), str) or not provider[field].strip():
                raise ProductProfileError(f"model_providers[{index}].{field} must be a non-empty string")
        if not provider["base_url"].startswith("https://") or not provider["key_url"].startswith("https://"):
            raise ProductProfileError(f"model_providers[{index}] URLs must use HTTPS")
        if provider.get("requires_api_key") is not True:
            raise ProductProfileError(f"model_providers[{index}].requires_api_key must be true")
        provider_ids.append(provider["id"])
        provider_urls.append(provider["base_url"].rstrip("/"))
    if len(provider_ids) != len(set(provider_ids)):
        raise ProductProfileError("model_providers contains duplicate ids")
    if len(provider_urls) != len(set(provider_urls)):
        raise ProductProfileError("model_providers contains duplicate base URLs")

    advanced = root.get("advanced_model_providers")
    if not isinstance(advanced, list):
        raise ProductProfileError("advanced_model_providers must be an array")
    seen_ids = set(provider_ids) | {"custom", "local"}
    seen_urls = set(provider_urls)
    for raw_provider in advanced:
        provider = _require_mapping(raw_provider, "advanced model provider")
        for field in ("id", "label", "description", "key_placeholder"):
            if not isinstance(provider.get(field), str) or not provider[field].strip():
                raise ProductProfileError(f"advanced provider {field} must be a non-empty string")
        provider_id = provider["id"]
        if provider_id in seen_ids:
            raise ProductProfileError("advanced_model_providers contains duplicate ids")
        seen_ids.add(provider_id)
        base_url = provider.get("base_url")
        if (
            provider.get("available") is not True
            or provider.get("requires_api_key") is not True
            or not isinstance(base_url, str)
            or not base_url.startswith("https://")
        ):
            raise ProductProfileError("available advanced providers must use HTTPS and require an API key")
        if base_url.rstrip("/") in seen_urls:
            raise ProductProfileError("advanced_model_providers contains duplicate base URLs")
        seen_urls.add(base_url.rstrip("/"))

    connectors = _require_mapping(root.get("connectors"), "connectors")
    for workspace in ("mail", "calendar"):
        values = connectors.get(workspace)
        if not isinstance(values, list) or not values or not all(isinstance(v, str) and v for v in values):
            raise ProductProfileError(f"connectors.{workspace} must be a non-empty string array")

    approvals = root.get("approval_required")
    if not isinstance(approvals, list) or not approvals or not all(isinstance(v, str) and v for v in approvals):
        raise ProductProfileError("approval_required must be a non-empty string array")
    if len(approvals) != len(set(approvals)):
        raise ProductProfileError("approval_required contains duplicates")

    return root


def load_product_profile(path: Path | None = None) -> dict[str, Any]:
    """Return a validated copy of the public product profile.

    This file deliberately contains capabilities and UI policy only.  It is
    safe to expose to an unauthenticated loopback app shell and must never grow
    account identifiers, credentials, connector state, or user content.
    """

    source = path or DEFAULT_PROFILE_PATH
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProductProfileError(f"cannot load MyAI product profile: {exc}") from exc
    return copy.deepcopy(_validate_profile(raw))
