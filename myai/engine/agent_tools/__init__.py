"""
agent_tools.py — Facade module.

Re-exports tool parsing, schemas, execution, and implementations
for backward compatibility. All importers continue to work unchanged.

Sub-modules:
  - tool_parsing.py: regex patterns, parse/strip functions
  - tool_schemas.py: FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
  - tool_execution.py: execute_tool_block, format_tool_result, MCP helpers
  - tool_implementations.py: all do_* tool functions
"""

import logging
from collections import namedtuple

from myai.engine.tool_security import BUILTIN_EMAIL_TOOLS
from myai.engine.tool_utils import _truncate, get_mcp_manager, set_mcp_manager  # noqa: F401

logger = logging.getLogger(__name__)

from myai.engine.agent_tools.web_tools import WebSearchTool, WebFetchTool
from myai.engine.agent_tools.document_tools import (
    CreateDocumentTool,
    UpdateDocumentTool,
    EditDocumentTool,
    SuggestDocumentTool,
    ManageDocumentTool,
)
from myai.engine.agent_tools.interaction_tools import AskUserTool, UpdatePlanTool

TOOL_HANDLERS = {
    "web_search": WebSearchTool().execute,
    "web_fetch": WebFetchTool().execute,
    "create_document": CreateDocumentTool().execute,
    "update_document": UpdateDocumentTool().execute,
    "edit_document": EditDocumentTool().execute,
    "suggest_document": SuggestDocumentTool().execute,
    "manage_documents": ManageDocumentTool().execute,
    "ask_user": AskUserTool().execute,
    "update_plan": UpdatePlanTool().execute,
}
# Config/integration admin tools (manage_endpoints/mcp/webhooks/tokens/settings).

# ---------------------------------------------------------------------------
# Constants (re-exported for backward compatibility — single source of truth
# is myai.engine.constants; always prefer importing from there for new code)
# ---------------------------------------------------------------------------
MAX_AGENT_ROUNDS = 50

# Tool types that trigger execution
TOOL_TAGS = {
    "web_search",
    "web_fetch",
    "todowrite",
    "create_document",
    "update_document",
    "edit_document",
    "make_file",
    "search_chats",
    "mcp_tools",
    "project_action",
    "chat_with_model",
    "create_session",
    "list_sessions",
    "send_to_session",
    "manage_session",
    "manage_memory",
    "list_models",
    "ui_control",
    "generate_image",
    "ask_user",
    "update_plan",
    "delegate_task",
    "start_work",
    "delegate_team",
    "manage_schedules",
    "manage_mail",
    "manage_contacts",
    "suggest_theme",
    "coding_workspace",
    "search_photos",
    "search_literature",
    "plan_literature_review",
    "read_attachment",
    "manage_tasks",
    "api_call",
    "ask_teacher",
    "manage_skills",
    "suggest_document",
    "manage_endpoints",
    "manage_mcp",
    "manage_webhooks",
    "manage_tokens",
    "manage_documents",
    "manage_settings",
    "manage_notes",
    "manage_todos",
    "manage_calendar",
    "resolve_contact",
    "manage_contact",
    # Email tool names come from BUILTIN_EMAIL_TOOLS (unioned below)
    # so the fence regex, dispatch, and non-admin blocklist all cover
    # the same set.
    # Cookbook tools (LLM serving + downloads). Without these
    # entries, native function calls to e.g. list_served_models
    # are rejected as "Unknown function call" before reaching
    # the dispatcher — silent failure for the whole cookbook
    # surface.
    "download_model",
    "serve_model",
    "list_served_models",
    "stop_served_model",
    "list_downloads",
    "cancel_download",
    "search_hf_models",
    "list_cached_models",
    "list_serve_presets",
    "serve_preset",
    "adopt_served_model",
    "list_cookbook_servers",
    # Other tools the agent reaches for that were also missing.
    "edit_image",
    "trigger_research",
    "manage_research",
    # Generic loopback to any UI-button endpoint (cookbook,
    # gallery, email folders, etc.) — agent uses this when
    # there's no named tool wrapper for the action.
    "app_api",
} | BUILTIN_EMAIL_TOOLS

ToolBlock = namedtuple("ToolBlock", ["tool_type", "content"])

# ---------------------------------------------------------------------------
# Re-exports from sub-modules
# ---------------------------------------------------------------------------

# Parsing
from myai.engine.tool_parsing import (  # noqa: E402, F401
    parse_tool_blocks,
    strip_tool_blocks,
    _TOOL_NAME_MAP,
    _TOOL_BLOCK_RE,
    _TOOL_CALL_RE,
    _XML_TOOL_CALL_RE,
    _XML_INVOKE_RE,
    _XML_PARAM_RE,
)

# Schemas
from myai.engine.tool_schemas import (  # noqa: E402, F401
    FUNCTION_TOOL_SCHEMAS,
    function_call_to_tool_block,
)

# Execution
from myai.engine.tool_execution import (  # noqa: E402, F401
    execute_tool_block,
    format_tool_result,
)

# Document functions
from myai.engine.agent_tools.document_tools import (  # noqa: F401
    set_active_document,
    set_active_model,
)

# Implementations
from myai.engine.tool_implementations import (  # noqa: E402, F401
    do_search_chats,
)
