"""Routes that start a turn: a new chat, prepare and execute, the chat itself and stopping a run."""

import hashlib
import secrets
import time
import uuid

from fastapi import HTTPException, Request

from myai.base.database import SessionLocal, Session
from myai.engine.auth_helpers import require_privilege

from myai.assistant_base import router, _lock, _pending, _active_sessions, _owner
from myai.assistant_turn_texts import MAX_MESSAGE_CHARS, TOO_LONG
from myai.assistant_providers import _PROVIDER_SPECS, PROVIDERS, read_provider, _request_model
from myai.assistant_model_context import _require_writable_chat, _history, _history_for_model
from myai.assistant_chat_run import _start_chat
from myai.assistant_turn_prepare import _chat_turn


@router.post("/api/myai/assistant/sessions")
async def create_session(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültiges Gespräch") from None
    if not isinstance(body, dict) or set(body) - {
        "name",
        "provider",
        "important",
        "project_id",
        "model_role",
        "model",
        "base_url",
    }:
        raise HTTPException(422, "Ungültiges Gespräch")
    name, provider = body.get("name"), body.get("provider")
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or not isinstance(provider, str):
        raise HTTPException(422, "Name und Anbieter sind erforderlich")
    important = body.get("important", False)
    if not isinstance(important, bool):
        raise HTTPException(422, "Ungültige Markierung")
    project_id = body.get("project_id")
    if project_id is not None and (not isinstance(project_id, str) or not project_id.strip() or len(project_id) > 200):
        raise HTTPException(422, "Ungültiges Projekt")
    record = _request_model(owner, body)
    if not record or not record["model"] or (_PROVIDER_SPECS[provider]["requires_api_key"] and not record["key"]):
        raise HTTPException(409, "Bitte zuerst Anbieter und Modell einrichten")
    db = SessionLocal()
    try:
        folder = None
        if project_id is not None:
            from myai.base.database import Project

            project = db.query(Project).filter_by(id=project_id, owner=owner).first()
            if not project:
                raise HTTPException(404, "Projekt nicht gefunden")
            folder = project.name
        sid = str(uuid.uuid4())
        db.add(
            Session(
                id=sid,
                owner=owner,
                name=name.strip(),
                endpoint_url=record["base_url"],
                model=record["model"],
                headers={},
                folder=folder,
                is_important=important,
            )
        )
        db.commit()
        return {
            "id": sid,
            "name": name.strip(),
            "model": record["model"],
            "endpoint_url": record["base_url"],
            "folder": folder,
            "is_important": important,
        }
    finally:
        db.close()


@router.post("/api/myai/assistant/prepare")
async def prepare(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Ungültige Anfrage")
    provider, message, session_id = body.get("provider"), body.get("message"), body.get("session_id")
    if (
        not isinstance(provider, str)
        or provider not in PROVIDERS
        or not isinstance(message, str)
        or not message.strip()
    ):
        raise HTTPException(422, "Anbieter und Nachricht angeben")
    if len(message) > MAX_MESSAGE_CHARS:
        raise HTTPException(422, TOO_LONG)
    if session_id is not None and (not isinstance(session_id, str) or len(session_id) > 100):
        raise HTTPException(422, "Ungültiges Gespräch")
    _require_writable_chat(owner, session_id)
    record = read_provider(owner, provider)
    if not record or not record["model"] or (_PROVIDER_SPECS[provider]["requires_api_key"] and not record["key"]):
        raise HTTPException(409, "Bitte zuerst Anbieter, Modell und Schlüssel speichern")
    history = _history(owner, session_id)
    # The same model form of the history as in the chat: a quoted passage (CA2a) is reference data.
    messages = _history_for_model(history) + [{"role": "user", "content": message}]
    from myai.engine.prompt_security import GUARD_OPEN, UNTRUSTED_CONTEXT_POLICY

    if any(
        item.get('metadata', {}).get('trusted') is False or GUARD_OPEN in str(item.get('content')) for item in messages
    ):
        messages.insert(0, {'role': 'system', 'content': UNTRUSTED_CONTEXT_POLICY})
    preview_id = secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        for key in list(_pending):
            if _pending[key]["expires"] < now:
                del _pending[key]
        _pending[preview_id] = {
            "owner": owner,
            "expires": now + 300,
            "provider": provider,
            "model": record["model"],
            "base_url": record["base_url"],
            "key_digest": hashlib.sha256(record["key"].encode()).digest(),
            "session_id": session_id,
            "history": history,
            "messages": messages,
            "user_message": message,
        }
    return {
        "preview_id": preview_id,
        "recipient": PROVIDERS[provider][0],
        "origin": record["base_url"],
        "model": record["model"],
        "messages": messages,
        "context": "Gesprächsverlauf und Nachricht; angeforderte Notizen oder Aufgaben können über das Notizwerkzeug verarbeitet werden.",
        "expires_seconds": 300,
    }


@router.post("/api/myai/assistant/execute")
async def execute(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(body, dict) or body.get("approved") is not True or not isinstance(body.get("preview_id"), str):
        raise HTTPException(422, "Freigabe erforderlich")
    with _lock:
        pending = _pending.get(body["preview_id"])
        if not pending or pending["owner"] != owner or pending["expires"] < time.monotonic():
            raise HTTPException(409, "Freigabe abgelaufen oder bereits verwendet")
        del _pending[body["preview_id"]]
        if pending["session_id"] and pending["session_id"] in _active_sessions:
            raise HTTPException(409, "Dieses Gespräch wird gerade beantwortet")
    provider = pending["provider"]
    record = read_provider(owner, provider)
    if (
        not record
        or record["model"] != pending["model"]
        or record["base_url"] != pending["base_url"]
        or not secrets.compare_digest(hashlib.sha256(record["key"].encode()).digest(), pending["key_digest"])
        or _history(owner, pending["session_id"]) != pending["history"]
    ):
        raise HTTPException(409, "Gespräch oder Modell hat sich geändert; bitte erneut freigeben")
    return _start_chat(
        owner,
        pending,
        document_check=lambda: require_privilege(request, 'can_use_documents', fail_closed=True),
        request=request,
    )


@router.post("/api/myai/assistant/sessions/{session_id}/stop")
async def stop_session(session_id: str, request: Request):
    from myai.run_lifecycle import cancel_run, _active

    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültiger Abbruchauftrag") from None
    if not isinstance(body, dict) or set(body) != {"run_token"} or not isinstance(body["run_token"], str):
        raise HTTPException(422, "Laufkennung fehlt")
    handle = _active.get((owner, session_id))
    from myai.agent_work_context import for_session

    work_id = for_session(owner, session_id)
    if work_id and handle and secrets.compare_digest(handle.token.encode(), body['run_token'].encode()):
        from myai.agent_work_routes import stop_owned

        await stop_owned(owner, work_id)
        stopped = True
    else:
        stopped = await cancel_run(owner, session_id, body["run_token"])
    return {"stopped": stopped}


def _refuse_busy_chat(owner, session_id):
    """A message for a chat that is being answered, as from a second window: the page sends it again afterwards."""
    from myai import chat_versions
    from myai.run_lifecycle import BUSY_MESSAGE, CHAT_BUSY, is_running
    from myai.schedules import running as schedule_running

    if not isinstance(session_id, str) or schedule_running.get():
        return
    if is_running(owner, session_id) or session_id in _active_sessions or session_id in chat_versions.replacing:
        raise HTTPException(409, {'code': CHAT_BUSY, 'message': BUSY_MESSAGE})


@router.post("/api/myai/assistant/chat")
async def chat(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Ungültige Anfrage") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "Ungültige Anfrage")
    if 'new_version_of' not in body:
        _refuse_busy_chat(owner, body.get('session_id'))
        return await _chat_turn(request, owner, body)
    from myai.chat_versions import new_version_turn

    # CA1: an edited question or a new answer replaces the shown version from that message on.
    return await new_version_turn(
        owner, body, lambda turn, answer_to: _chat_turn(request, owner, turn, answer_to=answer_to)
    )
