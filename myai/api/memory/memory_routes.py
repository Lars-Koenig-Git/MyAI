# routes/memory_routes.py
from fastapi import APIRouter, Form, HTTPException, Request
from typing import Dict, Any, Optional
import time
import logging

# Leading list-marker like "1.", "12)", or "3:" plus surrounding whitespace.
# Strips one prefix per call so import-from-LLM-output doesn't leave the
# numbering inside the saved memory text. Bullet markers (-, *, •) are
# also peeled here for the same reason.


from myai.engine.memory import MemoryManager
from myai.base.session_manager import SessionManager
from myai.engine.request_models import MemoryAddRequest
from myai.engine.auth_helpers import get_current_user

logger = logging.getLogger(__name__)


def setup_memory_routes(memory_manager: MemoryManager, session_manager: SessionManager, memory_vector=None):
    """Set up memory-related routes."""
    router = APIRouter(prefix="/api/memory", tags=["memory"])

    def _owner(request: Request) -> Optional[str]:
        return get_current_user(request)

    def _assert_session_owner(session_obj, user):
        """SECURITY: 404 if the caller does not own this session.

        SessionManager.get_session is NOT owner-scoped — it returns any
        session by id. These routes accept a caller-supplied session id, so
        without this gate a user could target another tenant's session and
        leak their chat history, their session-scoped LLM credentials, or the
        session title. Mirrors session_routes / webhook_routes ownership.
        """
        if user is not None and getattr(session_obj, "owner", None) != user:
            raise HTTPException(404, "Session not found")

    def _verify_memory_owner(memory: dict, user: Optional[str]):
        """Raise 404 if user doesn't own this memory.

        SECURITY: strict ownership — previously `mem_owner and mem_owner != user`
        allowed any user to read/edit/delete memories with an empty/null owner
        field, which leaked legacy data across the multi-user deploy.
        """
        if user is None:
            return  # Auth disabled
        if memory.get("owner") != user:
            raise HTTPException(404, "Memory not found")

    @router.post("/add", response_model=Dict[str, Any])
    async def api_add_memory(request: Request, memory_data: Optional[MemoryAddRequest] = None):
        """Add a new memory entry with optional category, source, and session reference."""
        from myai.engine.auth_helpers import require_privilege

        require_privilege(request, "can_manage_memory")
        if memory_data is None:
            form = await request.form()
            memory_data = MemoryAddRequest(
                text=form.get("text"),
                category=form.get("category", "fact"),
                source=form.get("source", "user"),
                session_id=form.get("session_id"),
            )

        user = _owner(request)
        text = (memory_data.text or "").strip()
        if not text:
            raise HTTPException(400, "empty memory")
        with memory_manager.transaction:
            user_mem = memory_manager.load(owner=user)
            if memory_manager.find_duplicates(text, user_mem):
                return {"ok": True, "count": len(user_mem), "message": "Memory already exists"}

            if memory_data.session_id:
                try:
                    session_obj = session_manager.get_session(memory_data.session_id)
                except KeyError:
                    raise HTTPException(404, "Session not found")
                _assert_session_owner(session_obj, user)

            new_entry = memory_manager.add_entry(text, memory_data.source, memory_data.category, owner=user)
            if memory_data.session_id:
                new_entry["session_id"] = memory_data.session_id
            all_mem = memory_manager.load_all()
            all_mem.append(new_entry)
            memory_manager.save(all_mem)
            return {"ok": True, "count": len([m for m in all_mem if m.get("owner") == user])}

    @router.get("")
    def api_get_memory(request: Request):
        """Return all memory entries with their metadata."""
        user = _owner(request)
        return {"memory": memory_manager.load(owner=user)}

    @router.post("/{memory_id}/pin")
    def pin_memory(request: Request, memory_id: str, pinned: bool = Form(True)):
        """Pin or unpin a memory. Pinned memories are always included in context."""
        user = _owner(request)
        with memory_manager.transaction:
            all_mem = memory_manager.load_all()
            for i, memory in enumerate(all_mem):
                if memory["id"] == memory_id:
                    _verify_memory_owner(memory, user)
                    all_mem[i]["pinned"] = pinned
                    memory_manager.save(all_mem)
                    return {"ok": True, "pinned": pinned}
            raise HTTPException(404, f"Memory item {memory_id} not found")

    # Wildcard routes MUST come last — otherwise they swallow /import, /search, etc.
    @router.get("/{memory_id}")
    def get_memory_item(request: Request, memory_id: str):
        """Get a specific memory item by ID."""
        user = _owner(request)
        memories = memory_manager.load(owner=user)
        for memory in memories:
            if memory["id"] == memory_id:
                return {"memory": memory}

        raise HTTPException(404, "Memory not found")

    @router.put("/{memory_id}")
    def update_memory(request: Request, memory_id: str, text: str = Form(...), category: str = Form(None)):
        """Update an existing memory item with new text and optional category."""
        user = _owner(request)
        with memory_manager.transaction:
            all_mem = memory_manager.load_all()
            for i, memory in enumerate(all_mem):
                if memory["id"] == memory_id:
                    _verify_memory_owner(memory, user)
                    all_mem[i]["text"] = text.strip()
                    if category:
                        all_mem[i]["category"] = category
                    all_mem[i]["timestamp"] = int(time.time())

                    memory_manager.save(all_mem)
                    return {"ok": True, "message": "Memory updated successfully"}

            raise HTTPException(404, f"Memory item {memory_id} not found")

    @router.delete("/{memory_id}")
    def delete_memory(request: Request, memory_id: str):
        """Forget a memory item by its ID; „Rückgängig“ (``/restore``) can bring it back for a short while."""
        user = _owner(request)
        try:
            entry = memory_manager.forget(memory_id, user)
        except KeyError:
            raise HTTPException(404, f"Memory item {memory_id} not found") from None
        except ValueError:
            raise HTTPException(409, "Memory ID is ambiguous") from None
        from myai.about_me import memory_gone

        memory_gone(user, entry["text"])
        return {"ok": True, "message": "Memory deleted successfully"}

    @router.post("/{memory_id}/restore")
    def restore_memory(request: Request, memory_id: str):
        """„Rückgängig“ after „Vergessen“: the memory comes back unchanged, pinned if it was."""
        user = _owner(request)
        try:
            entry = memory_manager.restore(memory_id, user)
        except KeyError:
            raise HTTPException(404, "Das lässt sich nicht mehr rückgängig machen.") from None
        except ValueError:
            raise HTTPException(409, "Diese Erinnerung gibt es inzwischen wieder.") from None
        from myai.about_me import memory_back

        memory_back(user, entry["text"])
        return {"ok": True, "memory": entry}

    return router
