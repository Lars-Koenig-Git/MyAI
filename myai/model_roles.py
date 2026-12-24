"""Owner-scoped model role choices bound to existing provider connections."""

from fastapi import APIRouter, HTTPException, Request

from myai import assistant, phone_model
from myai.engine.image_model_ids import looks_like_image_generation_model

router = APIRouter()
# upkeep, „Automatisch lernen“ (O1 Paket 2/5a): keeps the project sheet and „Über dich“ up to date (myai.upkeep).
ROLES = ("main", "research", "deep_research", "images", "mail", "upkeep")
IMAGE_APIS = {
    "openai": "openai-images",
    "custom": "openai-images",
    "local": "openai-images",
    "together": "together-images",
}
IMAGE_PROVIDERS = tuple(IMAGE_APIS)
# Mail follows the chat model unless the person picks another one, e.g. a
# local model for mail only.
# upkeep never follows the chat model by itself: without the person's choice (which may be the chat model) nothing
# is kept up to date, and nothing costs.
CHAT_DEFAULT_ROLES = frozenset({"research", "deep_research", "mail"})
_PREF_KEY = "myai_model_roles"


def _saved(owner):
    value = assistant._owner_preferences(owner).get(_PREF_KEY, {})
    return value if isinstance(value, dict) else {}


def _connection(owner, binding):
    if not isinstance(binding, dict) or binding.get("invalidated"):
        return None
    provider, model, target = (binding.get(k) for k in ("provider", "model", "base_url"))
    if not all(isinstance(x, str) and x for x in (provider, model, target)):
        return None
    spec = assistant._PROVIDER_SPECS.get(provider)
    if not spec:
        return None
    record = assistant.read_provider(owner, provider)
    if not record or record["base_url"] != target or (spec["requires_api_key"] and not record["key"]):
        return None
    if provider == phone_model.PROVIDER and model != record["model"]:
        return None  # the phone runs one model at a time; another one is not „this“ choice
    return {**record, "provider": provider, "model": model, **({"api": binding["api"]} if "api" in binding else {})}


def connected_model(owner, binding):
    """The named chat model, if its provider is still connected at that address; whatever is selected elsewhere.

    Contains credentials, like ``resolve_role``.
    """
    model = binding.get("model") if isinstance(binding, dict) else None
    if not isinstance(model, str) or len(model) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in model):
        return None
    if looks_like_image_generation_model(model):
        return None
    return _connection(owner, binding)


def resolve_role(owner, role, *, chat_model=None, inherit_chat=True):
    """Return the current, target-bound transport record, or None if unavailable.

    Contains credentials; use only inside an authorized request, never in a response.
    """
    if role not in ROLES:
        return None
    with assistant._lock:
        binding = _saved(owner).get(role)
        if binding is None and role in CHAT_DEFAULT_ROLES:
            # Inherit this turn's actual selected model, never a guessed provider.
            if not inherit_chat:
                return None
            candidate = chat_model or _connection(owner, _saved(owner).get("main"))
            if not candidate:
                return None
            return _connection(owner, candidate)
        if role == "images" and (
            not isinstance(binding, dict) or binding.get("api") != IMAGE_APIS.get(binding.get("provider"))
        ):
            return None
        return _connection(owner, binding)


def invalidate_provider(owner, provider):
    """Permanently invalidate roles when a provider is removed or changes target.

    Call inside assistant._lock before making the provider change.
    """
    from myai.api.prefs_routes import _update_for_user

    with assistant._lock:
        prefs = assistant._owner_preferences(owner)
        roles = prefs.get(_PREF_KEY)
        if not isinstance(roles, dict):
            return
        updated = dict(roles)
        changed = False
        for role, binding in roles.items():
            if isinstance(binding, dict) and binding.get("provider") == provider:
                updated[role] = {**binding, "invalidated": True}
                changed = True
        if changed:

            def invalidate(current):
                bindings = current.get(_PREF_KEY, {})
                if not isinstance(bindings, dict):
                    return
                current[_PREF_KEY] = {
                    role: (
                        {**binding, 'invalidated': True}
                        if isinstance(binding, dict) and binding.get('provider') == provider
                        else binding
                    )
                    for role, binding in bindings.items()
                }

            _update_for_user(owner, invalidate, inherit_legacy=False)


def _public(owner, roles):
    result = {}
    for role in ROLES:
        binding = roles.get(role)
        if not isinstance(binding, dict):
            result[role] = None
            continue
        valid_image = role != "images" or (
            binding.get("provider") in IMAGE_APIS and binding.get("api") == IMAGE_APIS[binding["provider"]]
        )
        record = _connection(owner, binding) if valid_image else None
        result[role] = {
            "provider": binding.get("provider"),
            "model": binding.get("model"),
            "base_url": binding.get("base_url"),
            "enabled": True,
            "ready": bool(record),
            "status": "ready" if record else "unavailable",
            "available": bool(record),
            **({"api": binding.get("api")} if role == "images" else {}),
        }
    return result


@router.get("/api/myai/assistant/model-roles")
def get_model_roles(request: Request):
    owner = assistant._owner(request)
    with assistant._lock:
        return _settings(owner, _saved(owner))


def _settings(owner, roles):
    return {
        "roles": _public(owner, roles),
        "supported_image_providers": list(IMAGE_PROVIDERS),
        "image_apis": dict(IMAGE_APIS),
        "defaults": {role: "chat" for role in sorted(CHAT_DEFAULT_ROLES)},
    }


@router.post("/api/myai/assistant/model-roles")
async def set_model_roles(request: Request):
    owner = assistant._owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if (
        not isinstance(body, dict)
        or set(body) != {"roles"}
        or not isinstance(body["roles"], dict)
        or not body["roles"]
        or set(body["roles"]) - set(ROLES)
    ):
        raise HTTPException(422, "Ungültige Modellrollen")
    from myai.api.prefs_routes import _update_for_user

    with assistant._lock:
        roles = dict(_saved(owner))
        for role, selection in body["roles"].items():
            if selection is None:
                roles[role] = None
                continue
            if not isinstance(selection, dict) or set(selection) != (
                {"provider", "model", "base_url", "api"} if role == "images" else {"provider", "model", "base_url"}
            ):
                raise HTTPException(422, "Ungültige Modellzuordnung")
            provider, model = selection["provider"], selection["model"]
            if (
                not isinstance(provider, str)
                or provider not in assistant._PROVIDER_SPECS
                or not isinstance(model, str)
                or not model.strip()
                or len(model) > 120
                or any(ord(c) < 32 or ord(c) == 127 for c in model)
            ):
                raise HTTPException(422, "Ungültiger Anbieter oder Modellname")
            if role == "images" and (provider not in IMAGE_APIS or selection["api"] != IMAGE_APIS[provider]):
                raise HTTPException(422, "Diese Bildschnittstelle ist für den Anbieter nicht verfügbar")
            if provider == phone_model.PROVIDER and role != "main":
                # L1b: research needs tools; mail on this phone is „Nur auf diesem Gerät“.
                raise HTTPException(422, phone_model.TEXT_ONLY)
            model = model.strip()
            if role in ("main", "research", "deep_research", "upkeep") and looks_like_image_generation_model(model):
                raise HTTPException(422, "Dieses Modell ist für Bilderzeugung statt Chat markiert")
            spec = assistant._PROVIDER_SPECS[provider]
            record = assistant.read_provider(owner, provider)
            if provider == phone_model.PROVIDER and record and model.strip() != record["model"]:
                phone_model.save(owner, {"model": model.strip()})  # another loaded model on this phone
                record = assistant.read_provider(owner, provider)
            if not record or (spec["requires_api_key"] and not record["key"]):
                raise HTTPException(409, "Anbieter ist nicht eingerichtet")
            if not isinstance(selection["base_url"], str) or selection["base_url"] != record["base_url"]:
                raise HTTPException(409, "Anbieteradresse hat sich geändert; bitte Auswahl prüfen")
            if record["key"] and record["key"] in model:
                raise HTTPException(422, "Ungültiger Modellname")
            roles[role] = {
                "provider": provider,
                "model": model,
                "base_url": record["base_url"],
                **({"api": selection["api"]} if role == "images" else {}),
            }

        def update_roles(current):
            saved = current.get(_PREF_KEY, {})
            saved = dict(saved) if isinstance(saved, dict) else {}
            saved.update({role: roles[role] for role in body['roles']})
            current[_PREF_KEY] = saved

        prefs = _update_for_user(owner, update_roles, inherit_legacy=False)
        roles = prefs[_PREF_KEY]
        return _settings(owner, roles)
