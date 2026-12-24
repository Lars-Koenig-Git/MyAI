"""Per-turn tool policy composition for agent execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Set


_COMMON_TOOL_NAMES = {
    "api_call",
    "project_action",
    "app_api",
    "archive_email",
    "ask_teacher",
    "ask_user",
    "bulk_email",
    "builtin_browser",
    "cancel_download",
    "chat_with_model",
    "create_document",
    "create_session",
    "delete_email",
    "download_model",
    "edit_document",
    "edit_image",
    "generate_image",
    "list_cached_models",
    "list_cookbook_servers",
    "list_downloads",
    "list_emails",
    "list_models",
    "list_serve_presets",
    "list_served_models",
    "list_sessions",
    "manage_calendar",
    "manage_contact",
    "manage_documents",
    "manage_endpoints",
    "manage_mcp",
    "manage_memory",
    "manage_notes",
    "manage_research",
    "manage_session",
    "manage_settings",
    "manage_skills",
    "manage_tasks",
    "manage_tokens",
    "manage_webhooks",
    "mark_email_read",
    "read_email",
    "reply_to_email",
    "resolve_contact",
    "search_chats",
    "search_hf_models",
    "send_email",
    "send_to_session",
    "serve_model",
    "serve_preset",
    "stop_served_model",
    "suggest_document",
    "trigger_research",
    "ui_control",
    "update_document",
    "update_plan",
    "web_fetch",
    "web_search",
}


@dataclass(frozen=True)
class ToolPolicy:
    """Effective tool behavior for one agent turn."""

    disabled_tools: frozenset[str] = frozenset()
    disable_mcp: bool = False
    allowed_tools: Optional[frozenset[str]] = None

    def all_disabled_names(self) -> Set[str]:
        return set(self.disabled_tools)

    def blocks(self, tool_name: Optional[str]) -> bool:
        if not tool_name:
            return False
        return (
            (self.allowed_tools is not None and tool_name not in self.allowed_tools)
            or tool_name in self.disabled_tools
            or (self.disable_mcp and tool_name.startswith("mcp__"))
        )

    def reason_for(self, tool_name: Optional[str]) -> str:
        if tool_name and self.disable_mcp and tool_name.startswith("mcp__"):
            return "MCP tools are disabled for this background task."
        return "Tool use is disabled for this turn."


def known_tool_names() -> Set[str]:
    """Best-effort set of native tool names for prompt hiding and denylisting."""

    names = set(_COMMON_TOOL_NAMES)
    try:
        from myai.engine.tool_schemas import FUNCTION_TOOL_SCHEMAS

        for schema in FUNCTION_TOOL_SCHEMAS:
            name = (schema.get("function") or {}).get("name") or schema.get("name")
            if name:
                names.add(name)
    except Exception:
        pass
    try:
        from myai.engine.agent_loop import TOOL_SECTIONS

        names.update(TOOL_SECTIONS.keys())
    except Exception:
        pass
    try:
        from myai.engine.tool_security import PLAN_MODE_READONLY_TOOLS, _PLAN_MODE_KNOWN_MUTATORS

        names.update(PLAN_MODE_READONLY_TOOLS)
        names.update(_PLAN_MODE_KNOWN_MUTATORS)
    except Exception:
        pass
    return names
