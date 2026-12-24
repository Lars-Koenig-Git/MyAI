"""Routes of the personalities: the active one, saved templates, their models and expansion."""

from contextlib import aclosing
import json
import re
import uuid

from fastapi import HTTPException, Request

from myai import phone_model

from myai.assistant_base import router, _lock, _owner, _owner_preferences
from myai.assistant_providers import _PROVIDER_SPECS, read_provider, _request_model


# AU8 (Laien-Durchklicken 3): the three everyday styles of the chat (PROMPT_TEMPLATES in presets.js) are also the
# personalities an automation offers, instead of the old English presets. presets.js keeps the chat's copy; a test
# checks that both say the same.
STYLES = {
    'kurz_und_knapp': {
        'name': 'Kurz und knapp',
        'temperature': 0.4,
        'system_prompt': (
            'Antworte kurz und klar. Komm direkt zum Punkt, ohne Einleitung und ohne Floskeln. Reicht ein '
            'Satz, nimm keine zwei. Nutze eine Aufzählung nur, wenn sie wirklich hilft.'
        ),
    },
    'geduldig_erklaeren': {
        'name': 'Geduldig erklären',
        'temperature': 0.7,
        'system_prompt': (
            'Erkläre geduldig und in einfachen Worten, so wie für jemanden, der sich mit dem Thema nicht '
            'auskennt. Geh Schritt für Schritt vor, nimm Beispiele aus dem Alltag und erkläre jedes '
            'Fachwort, das du brauchst. Frag am Ende kurz, ob noch etwas unklar ist.'
        ),
    },
    'kritisch_nachfragen': {
        'name': 'Kritisch nachfragen',
        'temperature': 0.7,
        'system_prompt': (
            'Nimm Aussagen und Pläne nicht einfach hin. Frag freundlich, aber deutlich nach: Was ist belegt, '
            'was nur angenommen? Wo gibt es Lücken, Risiken oder Widersprüche? Nenne die wichtigsten '
            'Einwände und schlag vor, wie man sie prüfen kann. Sei ehrlich, nie herablassend.'
        ),
    },
}


def _clean_persona(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise HTTPException(422, "Ungültige Persona")
    allowed = {"name", "system_prompt", "inject_prefix", "inject_suffix", "temperature", "max_tokens", "enabled", "id"}
    if set(value) - allowed:
        raise HTTPException(422, "Unbekannte Persona-Einstellung")
    cleaned = {}
    for key, limit in (("name", 100), ("system_prompt", 10000), ("inject_prefix", 10000), ("inject_suffix", 10000)):
        field = value.get(key, "")
        if not isinstance(field, str) or len(field) > limit:
            raise HTTPException(422, "Ungültige Persona-Einstellung")
        cleaned[key] = field
    enabled = value.get("enabled", True)
    if not isinstance(enabled, bool):
        raise HTTPException(422, "Ungültige Persona-Einstellung")
    temperature, max_tokens = value.get("temperature", 1.0), value.get("max_tokens", 0)
    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not 0 <= temperature <= 2
        or isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 0 <= max_tokens <= 65536
    ):
        raise HTTPException(422, "Ungültige Persona-Einstellung")
    cleaned.update(enabled=enabled, temperature=float(temperature), max_tokens=max_tokens)
    if "id" in value:
        # P1: the id of the saved personality, so that its rights are found after a rename too.
        if not isinstance(value["id"], str) or not re.fullmatch(r"user-[A-Za-z0-9_-]{1,80}", value["id"]):
            raise HTTPException(422, "Ungültige Vorlagen-ID")
        cleaned["id"] = value["id"]
    return cleaned


@router.get("/api/myai/assistant/persona")
def get_persona(request: Request):
    owner = _owner(request)
    prefs = _owner_preferences(owner)
    return {
        "custom": prefs.get("persona_custom"),
        "templates": prefs.get("persona_templates", []),
        "styles": {key: {"name": value["name"]} for key, value in STYLES.items()},
    }


@router.post("/api/myai/assistant/persona/custom")
async def set_persona(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Persona") from None
    persona = _clean_persona(body)
    if persona is None:
        raise HTTPException(422, "Ungültige Persona")
    persona.pop("id", None)  # the chosen personality is a copy; it is found by its name
    from myai.api.prefs_routes import _update_for_user

    def update(prefs):
        # „Vor/Nach jeder Nachricht“ of before: without effect, until the person keeps or drops it (myai.prompts.former).
        before = prefs.get('persona_custom')
        for key in ('inject_prefix', 'inject_suffix'):
            persona[key] = str(before.get(key) or '') if isinstance(before, dict) else ''
        prefs['persona_custom'] = persona

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
    return {"success": True, "custom": persona}


@router.post("/api/myai/assistant/persona/expand")
async def expand_persona(request: Request):
    """Explicitly rewrite the entered persona text with the selected model."""
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(body, dict) or set(body) - {"provider", "name", "prompt", "model_role", "model", "base_url"}:
        raise HTTPException(422, "Ungültige Anfrage")
    provider, name, prompt = body.get("provider"), body.get("name", ""), body.get("prompt", "")
    if (
        not isinstance(provider, str)
        or not isinstance(name, str)
        or not isinstance(prompt, str)
        or len(name) > 100
        or len(prompt) > 10000
        or not (name.strip() or prompt.strip())
    ):
        raise HTTPException(422, "Bitte Persona-Name oder Beschreibung angeben")
    record = _request_model(owner, body)
    if not record or not record["model"] or (_PROVIDER_SPECS[provider]["requires_api_key"] and not record["key"]):
        raise HTTPException(409, "Bitte zuerst Anbieter und Modell einrichten")
    if provider == phone_model.PROVIDER:
        raise phone_model.unsupported('Ausformulieren')
    from myai.engine.endpoint_resolver import build_headers
    from myai.engine.llm_core import stream_llm
    from myai.assistant_context import approved_model
    from myai.context_usage import with_thinking_room
    from myai.prompts import asked
    from myai.usage_costs import payer as cost_payer

    url, model = record["base_url"], record["model"]
    messages = [
        {
            "role": "system",
            "content": asked(
                owner, "persona", after="Antworte nur mit dem fertigen Text und führe keine Aktionen aus."
            ),
        },
        {"role": "user", "content": f"Name: {name}\nBeschreibung: {prompt}"},
    ]
    token = approved_model.set((url, model))
    paying = cost_payer.set(owner)
    parts = []
    completed = False
    try:
        async with aclosing(
            stream_llm(
                url,
                model,
                messages,
                headers=build_headers(record["key"], url),
                temperature=0.5,
                max_tokens=with_thinking_room(record, 500),
            )
        ) as stream:
            async for chunk in stream:
                if chunk.startswith("event: error"):
                    raise HTTPException(
                        502, "Persona konnte nicht ausgearbeitet werden; bitte Anbieter und Modell prüfen"
                    )
                if chunk.startswith("data: [DONE]"):
                    completed = True
                    continue
                if chunk.startswith("data: "):
                    try:
                        event = json.loads(chunk[6:])
                    except ValueError:
                        continue
                    if event.get("error"):
                        raise HTTPException(
                            502, "Persona konnte nicht ausgearbeitet werden; bitte Anbieter und Modell prüfen"
                        )
                    if isinstance(event.get("delta"), str) and not event.get("thinking"):
                        parts.append(event["delta"])
                        if sum(map(len, parts)) > 10000:
                            raise HTTPException(502, "Persona-Antwort ist zu lang")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502, "Persona konnte nicht ausgearbeitet werden; bitte Anbieter und Modell prüfen"
        ) from None
    finally:
        approved_model.reset(token)
        cost_payer.reset(paying)
    result = "".join(parts).strip()
    if not completed or not result:
        raise HTTPException(502, "Das Modell lieferte keine vollständige Persona-Antwort")
    return {"success": True, "prompt": result}


@router.post("/api/myai/assistant/persona/templates")
async def save_persona_template(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Persona") from None
    persona = _clean_persona(body)
    if not persona or not persona["name"].strip():
        raise HTTPException(422, "Name erforderlich")
    template_id = body.get("id") or "user-" + uuid.uuid4().hex
    if not isinstance(template_id, str) or not re.fullmatch(r"user-[A-Za-z0-9_-]{1,80}", template_id):
        raise HTTPException(422, "Ungültige Vorlagen-ID")
    persona["id"] = template_id
    from myai.api.prefs_routes import _update_for_user

    with _lock:

        def add_template(prefs):
            templates = prefs.get('persona_templates', [])
            if not isinstance(templates, list):
                templates = []
            # P1: editing name, text or style keeps what the personality may do (myai.persona_rights).
            kept = [
                item['rights']
                for item in templates
                if isinstance(item, dict) and item.get('id') == template_id and 'rights' in item
            ]
            templates = [item for item in templates if isinstance(item, dict) and item.get('id') != template_id]
            templates.append({**persona, 'rights': kept[0]} if kept else persona)
            prefs['persona_templates'] = templates

        _update_for_user(owner, add_template, inherit_legacy=False)
    return {"success": True, "template": persona}


_PERSONA_MODELS = 'myai_persona_models'


@router.get("/api/myai/assistant/persona/models")
def get_persona_models(request: Request):
    """P1: which model each own personality answers with ('' = the chat's model)."""
    owner = _owner(request)
    value = _owner_preferences(owner).get(_PERSONA_MODELS, {})
    return {"models": value if isinstance(value, dict) else {}}


@router.put("/api/myai/assistant/persona/models")
async def set_persona_model(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    template_id, provider = (body.get("template_id"), body.get("provider")) if isinstance(body, dict) else (None, None)
    if not isinstance(template_id, str) or not re.fullmatch(r"user-[A-Za-z0-9_-]{1,80}", template_id):
        raise HTTPException(422, "Ungültige Vorlagen-ID")
    if not isinstance(provider, str) or (provider and provider not in _PROVIDER_SPECS):
        raise HTTPException(422, "Unbekanntes Modell")
    if provider:
        record = read_provider(owner, provider)
        if not record or not record["model"] or (_PROVIDER_SPECS[provider]["requires_api_key"] and not record["key"]):
            raise HTTPException(409, "Dieses Modell ist nicht eingerichtet.")
    from myai.api.prefs_routes import _update_for_user

    def update(prefs):
        models = prefs.get(_PERSONA_MODELS)
        models = dict(models) if isinstance(models, dict) else {}
        if provider:
            models[template_id] = provider
        else:
            models.pop(template_id, None)
        prefs[_PERSONA_MODELS] = models

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
    return {"template_id": template_id, "provider": provider}


@router.delete("/api/myai/assistant/persona/templates/{template_id}")
def delete_persona_template(template_id: str, request: Request):
    owner = _owner(request)
    from myai.api.prefs_routes import _update_for_user

    with _lock:

        def remove_template(prefs):
            models = prefs.get(_PERSONA_MODELS)
            if isinstance(models, dict) and template_id in models:
                prefs[_PERSONA_MODELS] = {key: value for key, value in models.items() if key != template_id}
            templates = prefs.get('persona_templates', [])
            prefs['persona_templates'] = (
                [item for item in templates if isinstance(item, dict) and item.get('id') != template_id]
                if isinstance(templates, list)
                else []
            )

        _update_for_user(owner, remove_template, inherit_legacy=False)
    return {"success": True}
