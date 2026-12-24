"""Small, authenticated provider boundary for the independent MyAI runtime.

Saving credentials is deliberately local: it does not discover or probe models.
"""

import hashlib
import asyncio
import json
import ipaddress
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from myai.base.database import ModelEndpoint, SessionLocal
from myai import phone_model
from myai.product_profile import load_product_profile

from myai.assistant_base import router, _lock, _owner, _owner_preferences

# The public product profile is the canonical catalog. Endpoint credentials are
# stored in the existing owner-scoped ModelEndpoint table, never in this profile.
_PRODUCT_PROFILE = load_product_profile()
_PROFILE_PROVIDERS = {item["id"]: item for item in _PRODUCT_PROFILE["model_providers"]}
_ORIGINAL_ADVANCED = {item["id"]: item for item in _PRODUCT_PROFILE["advanced_model_providers"]}
_ADVANCED = {
    "custom": {
        "id": "custom",
        "label": "Eigener Server",
        "base_url": "",
        "requires_api_key": False,
        "description": "Ein eigener KI-Server mit https-Adresse",
        "key_url": "",
        "key_placeholder": "Optional",
    },
    "local": {
        "id": "local",
        "label": "Lokales Modell",
        "base_url": "http://127.0.0.1:11434/api",
        "requires_api_key": False,
        "description": "Modelle, die auf diesem Gerät laufen",
        "key_url": "",
        "key_placeholder": "Optional",
    },
}
# L1b: the model loaded on this phone, without an endpoint row (myai/phone_model.py).
_PROVIDER_SPECS = {**_PROFILE_PROVIDERS, **_ORIGINAL_ADVANCED, **_ADVANCED, phone_model.PROVIDER: phone_model.SPEC}
PROVIDERS = {key: (item["label"], item["base_url"]) for key, item in _PROVIDER_SPECS.items()}


def _endpoint_id(owner: str, provider: str) -> str:
    digest = hashlib.sha256((owner + "\0" + provider).encode("utf-8")).hexdigest()
    return "myai-" + digest


def _valid_base_url(value, *, local_only=False):
    if not isinstance(value, str) or not value or len(value) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise HTTPException(422, "Ungültige Endpunktadresse")
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        port = parts.port
        loopback = host == "localhost"
        try:
            loopback = loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if (
            not host
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.scheme not in ("http", "https")
            or (parts.scheme == "http" and not loopback)
            or (local_only and not loopback)
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "HTTPS erforderlich; HTTP nur für lokale Loopback-Adressen") from None
    return value.rstrip("/")


def _models(raw):
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def _canonicalize_old_openai(row, provider):
    if provider == "openai" and row.base_url == "https://api.openai.com":
        row.base_url = "https://api.openai.com/v1"
        return True
    return False


def read_provider(owner: str, provider: str) -> dict | None:
    """For internal transport only. Never return this value to the browser."""
    if provider not in _PROVIDER_SPECS:
        return None
    if provider == phone_model.PROVIDER:
        return phone_model.record(owner)
    db = SessionLocal()
    try:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(owner, provider), owner=owner).first()
        if not row:
            return None
        if _canonicalize_old_openai(row, provider):
            db.commit()
        spec = _PROVIDER_SPECS[provider]
        if provider not in _ADVANCED and row.base_url != spec["base_url"]:
            return None
        try:
            base_url = _valid_base_url(row.base_url, local_only=provider == "local")
        except HTTPException:
            return None
        models = _models(row.pinned_models)
        return {
            "model": models[0] if len(models) == 1 else None,
            "key": row.api_key or "",
            "base_url": base_url,
            "models": _models(row.cached_models),
        }
    finally:
        db.close()


def _public_provider(owner, provider):
    from myai.engine.image_model_ids import looks_like_image_generation_model

    spec = _PROVIDER_SPECS[provider]
    record = read_provider(owner, provider)
    key_present = bool(record and record["key"])
    ready = bool(record and record["model"] and (key_present or not spec["requires_api_key"]))
    return {
        "provider": provider,
        "id": provider,
        "label": spec["label"],
        "origin": record["base_url"] if record else spec["base_url"],
        "base_url": record["base_url"] if record else spec["base_url"],
        "configured": ready,
        "has_saved_key": key_present,
        "key_configured": key_present,
        # U6: the setup came from a paired device, the key did not.
        "key_missing": bool(record and spec["requires_api_key"] and not key_present),
        "chat_ready": ready and not looks_like_image_generation_model(record["model"]),
        "model": record["model"] if record else None,
        "models": record["models"] if record else [],
        "requires_api_key": spec["requires_api_key"],
        "description": spec.get("description", ""),
        "key_url": spec.get("key_url", ""),
        "key_placeholder": spec.get("key_placeholder", ""),
        "advanced": provider in _ADVANCED or provider in _ORIGINAL_ADVANCED,
        "available": spec.get("available", True),
        # L1b: writes and answers only; no tools, perspectives or other roles.
        "text_only": provider == phone_model.PROVIDER,
    }


def _request_model(owner, body):
    """Resolve the exact visible choice, including a saved main-role model."""
    provider = body.get("provider")
    role = body.get("model_role")
    if role not in (None, "main", "chat"):
        raise HTTPException(422, "Ungültige Modellrolle")
    if role == "chat":
        from myai.model_roles import connected_model

        # The model this chat was answered with: a choice made in another chat does not change it.
        record = connected_model(owner, body)
        if not record:
            raise HTTPException(
                409, "Das Modell dieses Chats ist nicht mehr verfügbar. Bitte im Chat ein Modell wählen."
            )
        return _with_context_window(owner, record)
    if role:
        from myai.model_roles import resolve_role

        record = resolve_role(owner, "main")
        if (
            not record
            or record["provider"] != provider
            or body.get("model") != record["model"]
            or body.get("base_url") != record["base_url"]
        ):
            raise HTTPException(409, "Hauptmodell hat sich geändert oder ist nicht verfügbar. Bitte Auswahl prüfen.")
        return _with_context_window(owner, {**record, 'provider': provider})
    record = read_provider(owner, provider) if isinstance(provider, str) else None
    if (
        record
        and ("model" in body or "base_url" in body)
        and (body.get("model") != record["model"] or body.get("base_url") != record["base_url"])
    ):
        raise HTTPException(409, "Modell oder Anbieteradresse hat sich geändert. Bitte erneut auswählen.")
    if record:
        from myai.engine.image_model_ids import looks_like_image_generation_model

        if looks_like_image_generation_model(record["model"]):
            raise HTTPException(
                409,
                "Dieses Bildmodell bitte unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“ bei „Bilder erzeugen“ wählen; zum Antworten ein Chatmodell wählen.",
            )
    return _with_context_window(owner, {**record, 'provider': provider}) if record else None


def _with_context_window(owner, record):
    from myai.context_usage import target_key

    if record.get('provider') == phone_model.PROVIDER:
        return phone_model.with_window(record)
    prefs = _owner_preferences(owner)
    windows = prefs.get('myai_context_windows', {})
    value = windows.get(target_key(record)) if isinstance(windows, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 2000000:
        return {**record, 'context_window': value}
    catalogs = prefs.get('myai_model_catalog_windows', {})
    provider = record.get('provider')
    catalog = catalogs.get(provider) if isinstance(catalogs, dict) else None
    saved = read_provider(owner, provider) if isinstance(provider, str) else None
    if (
        isinstance(catalog, dict)
        and saved
        and catalog.get('base_url') == record.get('base_url')
        and saved['base_url'] == record.get('base_url')
        and record.get('model') in saved['models']
    ):
        values = catalog.get('windows')
        value = values.get(record['model']) if isinstance(values, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 2000000:
            return {**record, 'catalog_window': value}
    return record


@router.get("/api/myai/assistant/providers")
def providers(request: Request):
    owner = _owner(request)
    # Alphabetical by name, so no provider stands first (no recommendation).
    names = sorted(
        (name for name in _PROVIDER_SPECS if name != phone_model.PROVIDER or phone_model.on_phone()),
        key=lambda name: _PROVIDER_SPECS[name]["label"].casefold(),
    )
    return {"providers": [_public_provider(owner, name) for name in names]}


def _checked_key(settings):
    """The typed key, or None; an empty key means „no key given“ and never clears a saved one."""
    key = settings.get("api_key")
    if key is not None and (
        not isinstance(key, str) or len(key) > 4096 or any(ord(c) < 32 for c in key) or key.strip().startswith("enc:")
    ):
        raise HTTPException(422, "Ungültiger Schlüssel")
    return key.strip() or None if key is not None else None


def _proposed_endpoint(owner, settings):
    """Address and key a save would use, without writing anything (check first, then save)."""
    provider = settings.get("provider")
    if not isinstance(provider, str) or provider not in _PROVIDER_SPECS or provider == phone_model.PROVIDER:
        raise HTTPException(422, "Unbekannter Anbieter")
    spec = _PROVIDER_SPECS[provider]
    key = _checked_key(settings)
    db = SessionLocal()
    try:
        row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(owner, provider), owner=owner).first()
        stored_url = row.base_url if row else None
        if row and provider == "openai" and stored_url == "https://api.openai.com":
            stored_url = "https://api.openai.com/v1"
        stored_key = (row.api_key or "") if row else ""
    finally:
        db.close()
    if "expected_base_url" in settings and settings["expected_base_url"] != stored_url:
        raise HTTPException(409, "Anbieteradresse hat sich geändert. Bitte erneut auswählen.")
    supplied_url = settings.get("base_url")
    if provider in _ADVANCED:
        base_url = _valid_base_url(supplied_url or stored_url or spec["base_url"], local_only=provider == "local")
    else:
        base_url = spec["base_url"]
        if supplied_url is not None and supplied_url != base_url:
            raise HTTPException(422, "Die feste Anbieteradresse kann nicht geändert werden")
    # A key never follows a changed address implicitly (as in _save).
    saved_key = stored_key if stored_url == base_url else ""
    candidate = key if key else saved_key
    if spec["requires_api_key"] and not candidate:
        raise HTTPException(422, "API-Schlüssel erforderlich")
    return {
        "base_url": base_url,
        "key": candidate,
        "new_key": bool(key) and key != saved_key,
        "had_key": bool(saved_key),
    }


def _save(owner, settings, *, checked_key=False):
    """Save a provider. A saved key is replaced only by one the provider accepted (`checked_key`).

    The only other way to replace a saved key is the explicit device transfer
    (myai/app/device_key_transfer.py, `replace=True`, same address), which writes the row itself.
    """
    provider = settings.get("provider")
    if not isinstance(provider, str) or provider not in _PROVIDER_SPECS:
        raise HTTPException(422, "Unbekannter Anbieter")
    if provider == phone_model.PROVIDER:
        phone_model.save(owner, settings)
        return _public_provider(owner, provider)
    spec = _PROVIDER_SPECS[provider]
    model, key = settings.get("model"), _checked_key(settings)
    if model is not None and (not isinstance(model, str) or len(model) > 120 or any(ord(c) < 32 for c in model)):
        raise HTTPException(422, "Ungültiger Modellname")
    if model is not None:
        model = model.strip()
    with _lock:
        db = SessionLocal()
        try:
            endpoint_id = _endpoint_id(owner, provider)
            row = db.query(ModelEndpoint).filter_by(id=endpoint_id, owner=owner).first()
            if row:
                _canonicalize_old_openai(row, provider)
            if "expected_base_url" in settings and (not row or settings["expected_base_url"] != row.base_url):
                raise HTTPException(409, "Anbieteradresse hat sich geändert. Bitte erneut auswählen.")
            supplied_url = settings.get("base_url")
            if provider in _ADVANCED:
                base_url = _valid_base_url(
                    supplied_url or (row.base_url if row else spec["base_url"]), local_only=provider == "local"
                )
            else:
                base_url = spec["base_url"]
                if supplied_url is not None and supplied_url != base_url:
                    raise HTTPException(422, "Die feste Anbieteradresse kann nicht geändert werden")
            if row is None:
                row = ModelEndpoint(
                    id=endpoint_id, owner=owner, name=spec["label"], base_url=base_url, model_refresh_mode="manual"
                )
                db.add(row)
            elif row.base_url != base_url:
                # A key approved for one endpoint must never follow a changed endpoint implicitly.
                from myai.model_roles import invalidate_provider

                invalidate_provider(owner, provider)
                row.api_key = None
                row.cached_models = "[]"
                row.pinned_models = "[]"
                row.base_url = base_url
            if key is not None and row.api_key and row.api_key != key and not checked_key:
                # Check first, then save: a working key is never replaced by an unchecked one.
                raise HTTPException(409, KEY_NOT_CHECKED)
            if key is not None and (row.api_key or '') != key:
                # Another key may belong to another OpenRouter account: its credit and limit are asked anew.
                from myai.usage_costs import forget_account

                forget_account(owner)
                # Catalog access can vary with credentials. Do not reuse another
                # account's list after a key change, even at the same URL.
                from myai.api.prefs_routes import _update_for_user

                prefs = _owner_preferences(owner)
                catalogs = prefs.get('myai_model_catalog_windows', {})
                if isinstance(catalogs, dict) and provider in catalogs:

                    def clear_catalog(current):
                        values = current.get('myai_model_catalog_windows', {})
                        values = dict(values) if isinstance(values, dict) else {}
                        values.pop(provider, None)
                        current['myai_model_catalog_windows'] = values

                    _update_for_user(owner, clear_catalog, inherit_legacy=False)
                row.cached_models = '[]'
            if key is not None:
                row.api_key = key
            if spec["requires_api_key"] and not row.api_key:
                raise HTTPException(422, "API-Schlüssel erforderlich")
            if model is not None:
                row.pinned_models = json.dumps([model] if model else [])
            row.model_refresh_mode = "manual"
            db.commit()
            # U6: a paired device takes over the key-free part of this setup.
            from myai.model_setup import remember

            remember(db, owner, provider)
        finally:
            db.close()
    return _public_provider(owner, provider)


@router.post("/api/myai/assistant/providers")
async def save_provider(request: Request):
    owner = _owner(request)
    try:
        settings = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(settings, dict):
        raise HTTPException(422, "Ungültige Anfrage")
    return _save(owner, settings)


# The provider refused the key (401/403): the setup asks for a new one instead of showing „Verbunden“.
KEY_REJECTED_HEADER = "X-MyAI-Key-Rejected"
KEY_NOT_CHECKED = (
    "Einen neuen Schlüssel prüft MyAI zuerst beim Anbieter. Tippe auf „Neuen Schlüssel prüfen“ "
    "oder trenne die Verbindung und verbinde neu."
)


@router.post("/api/myai/assistant/providers/models")
async def list_provider_models(request: Request):
    """An explicit user action; send only credentials to the selected models endpoint."""
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(body, dict) or body.get("approved") is not True:
        raise HTTPException(422, "Freigabe für den Modelllistenabruf erforderlich")
    provider = body.get("provider")
    if provider == phone_model.PROVIDER:
        raise HTTPException(422, "Dieser Anbieter unterstützt hier keine Modellliste")
    # Check first, then save: a mistyped or refused new key never replaces the stored one.
    record = _proposed_endpoint(owner, body)
    from myai.engine.endpoint_resolver import build_headers, build_models_url
    from myai.app.network import network_access
    import httpx

    base_url = record["base_url"]
    url = build_models_url(base_url, resolve_host=False)
    headers = build_headers(record["key"], base_url)
    if provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key": record["key"]} if record["key"] else {}
    if not url:
        raise HTTPException(422, "Dieser Anbieter unterstützt hier keine Modellliste")
    label = _PROVIDER_SPECS[provider]["label"]
    kept = (
        " Dein bisheriger Schlüssel bleibt gespeichert."
        if record["new_key"] and record["had_key"]
        else " Der Schlüssel wurde nicht gespeichert."
        if record["new_key"]
        else ""
    )

    async def fetch(client, target, limit):
        with network_access(target):
            async with client.stream("GET", target, headers=headers) as response:
                if response.status_code != 200:
                    rejected = response.status_code in (401, 403)
                    raise HTTPException(
                        502,
                        _setup_error(label, response.status_code) + kept,
                        headers={KEY_REJECTED_HEADER: "1"} if rejected else None,
                    )
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        raise HTTPException(502, "Modellliste ist zu groß")
        return json.loads(data)

    account = None
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=15.0) as client:
            if provider == "openrouter" and base_url == _PROFILE_PROVIDERS["openrouter"]["base_url"]:
                # OpenRouter lists models without a key; only this call shows whether the key is valid.
                account = _openrouter_account(await fetch(client, base_url + "/key", 64_000))
            payload = await fetch(client, url, 2_000_000)
    except HTTPException:
        raise
    except (httpx.TransportError, OSError):
        raise HTTPException(502, _setup_error(label, None) + kept) from None
    except Exception:
        raise HTTPException(502, _setup_error(label, 0) + kept) from None
    # Exactly the checked address and key; the address may not have moved in the meantime (custom/local).
    _save(owner, {**body, "base_url": record["base_url"]}, checked_key=True)
    entries = (
        payload
        if isinstance(payload, list)
        else payload.get("data", payload.get("models", []))
        if isinstance(payload, dict)
        else []
    )
    ids = []
    if isinstance(entries, list):
        for item in entries[:5000]:
            value = item.get("id") or item.get("name") if isinstance(item, dict) else item
            if isinstance(value, str):
                if provider == "gemini" and value.startswith("models/"):
                    value = value[7:]
                if (
                    value
                    and len(value) <= 120
                    and not any(ord(c) < 32 for c in value)
                    and (not record["key"] or record["key"] not in value)
                    and value not in ids
                ):
                    ids.append(value)
    from myai.model_catalog import catalog_windows, openrouter_choices, together_choices

    catalog = catalog_windows(provider, base_url, entries, ids)
    choices = openrouter_choices(entries, ids) if account is not None else None
    # Together AI: a checked suggestion and the list prices instead of hundreds of bare names.
    together = provider == "together" and base_url == _PROFILE_PROVIDERS["together"]["base_url"]
    suggested = together_choices(entries, ids) if together else None
    from myai.usage_costs import catalog_prices, save_prices

    prices = catalog_prices(entries, ids) if account is not None else None
    with _lock:
        db = SessionLocal()
        try:
            row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(owner, provider), owner=owner).first()
            if not row or row.base_url != base_url or (row.api_key or "") != (record["key"] or ""):
                raise HTTPException(409, "Anbieter hat sich geändert; bitte erneut abrufen")
            row.cached_models = json.dumps(ids)
            db.commit()
            from myai.api.prefs_routes import _update_for_user

            def save_catalog(current):
                catalogs = current.get('myai_model_catalog_windows', {})
                catalogs = dict(catalogs) if isinstance(catalogs, dict) else {}
                catalogs[provider] = {'base_url': base_url, 'windows': catalog}
                current['myai_model_catalog_windows'] = catalogs

            _update_for_user(owner, save_catalog, inherit_legacy=False)
        finally:
            db.close()
    if prices is not None:
        # List prices let MyAI estimate what a request costs when the provider does not say it.
        await asyncio.to_thread(save_prices, owner, prices)
    if suggested is not None:
        # Together's own list prices (per million) count the same way, never guessed.
        from myai.usage_costs import together_prices

        await asyncio.to_thread(save_prices, owner, together_prices(suggested["prices"]), "together")
    result = {"provider": provider, "base_url": base_url, "models": ids}
    if choices is not None:
        result.update(choices=choices, account=account)
    elif suggested is not None:
        result["choices"] = suggested
    return result


def _openrouter_account(payload):
    """Only what the setup explains: whether credit was ever bought and what the key may still spend."""
    from myai.usage_costs import parse_key

    info = parse_key(payload)
    return {"free_tier": info["free_tier"], "limit_remaining": info["limit_remaining"]}


def _setup_error(label, status):
    """Plain words and the next step when checking a key or loading the model list fails."""
    if status is None:
        return f"Keine Verbindung zu {label}. Prüfe, ob dein Gerät mit dem Internet verbunden ist, und versuche es noch einmal."
    if status in (401, 403):
        return f"{label} kennt diesen Schlüssel nicht. Kopiere ihn noch einmal vollständig von der Schlüsselseite und füge ihn hier ein."
    if status == 402:
        return f"Bei {label} ist kein Guthaben mehr. Lade dort Guthaben auf und versuche es dann noch einmal."
    if status == 429:
        return f"{label} meldet gerade zu viele Anfragen. Warte eine Minute und versuche es dann noch einmal."
    return f"{label} antwortet gerade nicht richtig. Versuche es in ein paar Minuten noch einmal."


@router.delete("/api/myai/assistant/providers/{provider}")
def delete_provider(provider: str, request: Request):
    owner = _owner(request)
    if provider not in _PROVIDER_SPECS:
        raise HTTPException(404, "Unbekannter Anbieter")
    if provider == phone_model.PROVIDER:
        phone_model.stop(owner)
        return {"deleted": True}
    with _lock:
        db = SessionLocal()
        try:
            row = db.query(ModelEndpoint).filter_by(id=_endpoint_id(owner, provider), owner=owner).first()
            if row:
                from myai.model_roles import invalidate_provider

                invalidate_provider(owner, provider)
                db.delete(row)
                db.commit()
                from myai.model_setup import remember

                remember(db, owner, provider)
        finally:
            db.close()
    return {"deleted": True}
