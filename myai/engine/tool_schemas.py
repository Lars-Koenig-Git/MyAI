"""
tool_schemas.py

OpenAI-compatible function tool schemas and the converter that turns
native function calls back into ToolBlocks for the execution pipeline.

Extracted from agent_tools.py to keep schema definitions separate from
tool parsing / execution logic.
"""

import json
import logging
from typing import Optional

from myai.engine.agent_tools import ToolBlock, TOOL_TAGS
from myai.engine.tool_parsing import _TOOL_NAME_MAP

logger = logging.getLogger(__name__)


_REQUIRED_NATIVE_TOOL_ARGS = {
    "web_search": ("query", "queries"),
    "web_fetch": ("url", "source_id"),
}

# ---------------------------------------------------------------------------
# OpenAI-compatible function tool schemas
# ---------------------------------------------------------------------------
FUNCTION_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Quick single web lookup for a fact or current event mid-task. NOT for 'research X' / 'do research on X' — those are deep-research jobs; use trigger_research instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "time_filter": {
                        "type": "string",
                        "enum": ["day", "week", "month", "year"],
                        "description": "Optional freshness filter for news/latest/today queries",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Fetch and read the text content of a specific URL the user names (e.g. 'check example.com', 'what's on this page <url>'). Use when you already have a concrete URL/domain. NOT for open-ended searches (use web_search) or 'research X' jobs (use trigger_research). Downloads are size-budgeted; a '[partial content: ...]' notice in the result means the body was cut short and you can re-call with full=true for the rest.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL or domain to fetch (http/https; a bare domain like example.com is fine)",
                    },
                    "full": {
                        "type": "boolean",
                        "description": "Raise the download budget to the hard cap for large pages/files. Use only after a result reported partial content.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_document",
            "description": "Create a new document in the editor panel. Use this when the user asks to write, create, build, make, or generate code, scripts, programs, games, apps, or any long-form or structured content that is more than a short paragraph, AND there is no already-open document/email draft that the request refers to. If an email compose draft is open, edit that draft instead of creating another document. NEVER put large generated content directly in chat — use this tool instead.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Document title"},
                    "language": {
                        "type": "string",
                        "description": "Programming language or format (e.g. python, javascript, markdown, text)",
                    },
                    "content": {"type": "string", "description": "The document content"},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_document",
            "description": "Edit a document OPEN IN THE EDITOR PANEL (created via create_document) — NOT a file on disk. Targeted find-and-replace with multiple FIND/REPLACE pairs per call; use for any edit smaller than a full rewrite. Do NOT send the whole file back via update_document for small edits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "edits": {
                        "type": "array",
                        "description": "List of find/replace edits (first match only per edit)",
                        "items": {
                            "type": "object",
                            "properties": {
                                "find": {"type": "string", "description": "Exact text to find in the document"},
                                "replace": {"type": "string", "description": "Text to replace it with"},
                            },
                            "required": ["find", "replace"],
                        },
                    }
                },
                "required": ["edits"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_document",
            "description": "Suggest improvements to the active document WITHOUT editing it. Creates inline comment bubbles the user can accept or reject. Use when the user asks for suggestions, review, improvements, or feedback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "suggestions": {
                        "type": "array",
                        "description": "List of suggested changes with reasons",
                        "items": {
                            "type": "object",
                            "properties": {
                                "find": {
                                    "type": "string",
                                    "description": "Exact text in the document to suggest changing",
                                },
                                "replace": {"type": "string", "description": "Suggested replacement text"},
                                "reason": {
                                    "type": "string",
                                    "description": "Brief explanation of why this change helps",
                                },
                            },
                            "required": ["find", "replace", "reason"],
                        },
                    }
                },
                "required": ["suggestions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_document",
            "description": "Replace the ENTIRE active document. ONLY use for genuine full rewrites (>50% of lines changed). For any smaller change, use edit_document — echoing back the whole file for small edits is wasteful.",
            "parameters": {
                "type": "object",
                "properties": {"content": {"type": "string", "description": "Complete new document content"}},
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_chats",
            "description": "Search the user's past session transcripts by keyword. Use when the user asks about previous chats, past conversations, or when direct transcript evidence is better than persistent memory. Returns matching sessions with clickable links and nearby context.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keyword(s) to find in past conversations"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_memory",
            "description": "The user's lasting memory across chats.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "add", "edit", "delete", "search"],
                        "description": "The action to perform",
                    },
                    "text": {
                        "type": "string",
                        "description": "For add/edit: one short sentence in your own words. For search: the query.",
                    },
                    "memory_id": {"type": "string", "description": "Memory ID (for edit/delete)"},
                    "source_excerpt": {
                        "type": "string",
                        "description": "For add: the passage of the user's own message in this chat that says it.",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["fact", "event", "contact", "preference"],
                        "description": "Memory category (for add/list filter)",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "Ask the user a multiple-choice question to get a decision or clarification when the task is genuinely ambiguous and the answer changes what you do next (e.g. pick between approaches, confirm an assumption, choose a target). The user sees clickable option buttons; calling this ENDS your turn and their selection arrives as your next message. Prefer sensible defaults over asking — only ask when you truly cannot proceed well without the user's input. Do NOT use it to confirm irreversible/destructive actions that have a dedicated confirmation flow.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The question to ask. Be specific and self-contained.",
                    },
                    "options": {
                        "type": "array",
                        "description": "2-6 choices. Each is an object with a short `label` and an optional `description` explaining the trade-off.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {
                                    "type": "string",
                                    "description": "Concise choice text the user clicks (1-5 words).",
                                },
                                "description": {
                                    "type": "string",
                                    "description": "Optional one-line explanation of this choice.",
                                },
                            },
                            "required": ["label"],
                        },
                    },
                    "multi": {
                        "type": "boolean",
                        "description": "Set true ONLY when the question explicitly allows choosing more than one option. Otherwise omit it or set false. Default false.",
                    },
                },
                "required": ["question", "options"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_plan",
            "description": "Write back to the ACTIVE PLAN: mark steps done or revise them. Use this while executing an approved plan — after you finish a step, call update_plan with the full checklist and that step marked `- [x]`; when the user asks to change the plan, call it with the revised checklist. The user's docked plan window updates live. Pass the COMPLETE checklist every time (not a diff). No effect if there is no active plan.",
            "parameters": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "string",
                        "description": "The full updated plan as a GitHub-style markdown checklist — one step per line, `- [ ]` for pending and `- [x]` for done. Always send the whole list.",
                    }
                },
                "required": ["plan"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_calendar",
            "description": "The user's calendar: list, create, update and delete events. Times are ISO, local to the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list_events", "create_event", "update_event", "delete_event", "list_calendars"],
                    },
                    "summary": {"type": "string", "description": "Title"},
                    "dtstart": {"type": "string", "description": "Start; YYYY-MM-DD if all_day"},
                    "dtend": {
                        "type": "string",
                        "description": "End; defaults to +1h. For all_day it is exclusive, the day AFTER the last day: 21.–23.12. → 2026-12-24; omit it for a single day",
                    },
                    "all_day": {"type": "boolean"},
                    "description": {"type": "string", "description": "Notes"},
                    "location": {"type": "string"},
                    "uid": {
                        "type": "string",
                        "description": "update/delete: the event, without the event- of its link",
                    },
                    "calendar_href": {
                        "type": "string",
                        "description": "URL of a calendar; defaults to the first one",
                    },
                    "calendar": {
                        "type": "string",
                        "description": "list_events: filter by calendar name. create_event: the calendar the user named, e.g. Google",
                    },
                    "start": {
                        "type": "string",
                        "description": "list_events: start of the range",
                    },
                    "end": {
                        "type": "string",
                        "description": "list_events: end of the range; without one 14 days",
                    },
                    "query": {
                        "type": "string",
                        "description": "list_events: only events with these words, e.g. a name; without a range the next 12 months",
                    },
                    "event_type": {
                        "type": "string",
                        "description": "Kind: work, personal, health, travel, meal, social, admin, other",
                    },
                    "importance": {
                        "type": "string",
                        "enum": ["low", "normal", "high", "critical"],
                    },
                    "reminder_minutes": {
                        "type": ["integer", "null"],
                        "description": "0 to 10080 minutes before the event, only when the user says when; null removes it on update. MyAI shows a notice then, unless reminders are switched off; on a PC only while MyAI runs (also in the background).",
                    },
                    "rrule": {
                        "type": "string",
                        "description": "iCalendar RRULE, e.g. 'FREQ=WEEKLY;BYDAY=MO', only when the user wants it repeated; empty on update ends the repetition.",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["occurrence", "series"],
                        "description": "Repeated event: occurrence deletes only the selected one, series acts on all. Ask if unclear.",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_notes",  # the model knows it as manage_todos (engine.agent_loop)
            "description": "The user's to-dos and lists of tasks. For open to-dos use action='list', open_only=true without a note_type.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "search", "view", "add", "update", "delete", "toggle_item"],
                    },
                    "id": {"type": "string", "description": "An existing task; a unique prefix is accepted."},
                    "query": {"type": "string", "description": "search: the words"},
                    "title": {"type": "string"},
                    "content": {"type": "string", "description": "Details of a task, not the entries of a list"},
                    "note_type": {
                        "type": "string",
                        "enum": ["todo", "checklist"],
                        "description": "Required for a new item: todo for a single task, checklist for a list of tasks. On list or search it filters.",
                    },
                    "board_status": {
                        "type": "string",
                        "enum": ["todo", "doing", "done"],
                        "description": "For a single task: todo when new, done when completed",
                    },
                    "checklist_items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}, "done": {"type": "boolean"}},
                            "required": ["text"],
                        },
                        "description": "The entries of a checklist",
                    },
                    "color": {"type": "string", "description": "e.g. 'yellow'"},
                    "label": {"type": "string", "description": "Category; filters a list"},
                    "pinned": {"type": "boolean", "description": "Pin the task to the top."},
                    "archived": {
                        "type": "boolean",
                        "description": "update: archive or unarchive. list: show archived tasks.",
                    },
                    "open_only": {"type": "boolean", "description": "list/search: only what is still open"},
                    "due_date": {"type": "string", "description": "Due date; it gives no notification."},
                    "index": {"type": "integer", "description": "toggle_item: the entry, 0-based"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_documents",
            "description": "Manage documents in the editor library: list, search titles AND document contents, read a document, delete it, or run tidy cleanup. For requests like 'find the document where I wrote about X', use action='search' with query='X'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "search", "read", "delete", "tidy"]},
                    "document_id": {"type": "string", "description": "Document ID (for read/delete)"},
                    "search": {
                        "type": "string",
                        "description": "Search query for title and body content (for list/search)",
                    },
                    "query": {"type": "string", "description": "Alias of search; use with action='search'"},
                    "language": {"type": "string", "description": "Filter by language (for list)"},
                    "limit": {
                        "type": "integer",
                        "description": "Max results for list/search, or max characters for read",
                    },
                    "offset": {"type": "integer", "description": "Character offset for reading a large document"},
                },
                "required": ["action"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Converter: native function call -> ToolBlock
# ---------------------------------------------------------------------------


def _decode_loose_json_string(value: str) -> str:
    """Decode common JSON string escapes without requiring inner quotes to be escaped."""
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch != "\\" or i + 1 >= len(value):
            out.append(ch)
            i += 1
            continue
        nxt = value[i + 1]
        if nxt == "n":
            out.append("\n")
        elif nxt == "r":
            out.append("\r")
        elif nxt == "t":
            out.append("\t")
        elif nxt == "b":
            out.append("\b")
        elif nxt == "f":
            out.append("\f")
        elif nxt in ('"', "\\", "/"):
            out.append(nxt)
        elif nxt == "u" and i + 5 < len(value):
            try:
                out.append(chr(int(value[i + 2 : i + 6], 16)))
                i += 4
            except ValueError:
                out.append("\\" + nxt)
        else:
            out.append("\\" + nxt)
        i += 2
    return "".join(out)


def _repair_document_function_args(tool_type: str, arguments: str) -> Optional[dict]:
    """Salvage obvious malformed document tool args from local model wrappers.

    The doc LoRA sometimes emits the right native tool call but puts raw quotes
    inside the document text, making the surrounding JSON invalid. Treat that as
    a wrapper parse failure, not a semantic tool-choice failure.
    """
    if tool_type != "update_document" or not isinstance(arguments, str):
        return None
    raw = arguments.strip()
    if not raw.startswith("{") or not raw.endswith("}"):
        return None
    for key in ("content", "conten"):
        marker = f'"{key}"'
        key_pos = raw.find(marker)
        if key_pos < 0:
            continue
        colon_pos = raw.find(":", key_pos + len(marker))
        if colon_pos < 0:
            continue
        first_quote = raw.find('"', colon_pos + 1)
        if first_quote < 0:
            continue
        close_brace = raw.rfind("}")
        last_quote = raw.rfind('"', first_quote + 1, close_brace)
        if last_quote <= first_quote:
            continue
        content = _decode_loose_json_string(raw[first_quote + 1 : last_quote])
        return {"content": content}
    return None


def function_call_to_tool_block(name: str, arguments: str) -> Optional[ToolBlock]:
    """Convert a native function call into a ToolBlock for the existing execution pipeline."""
    tool_type = _TOOL_NAME_MAP.get(name, name)
    try:
        if not arguments or (isinstance(arguments, str) and not arguments.strip()):
            args = {}
        else:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
    except (json.JSONDecodeError, TypeError):
        args = _repair_document_function_args(tool_type, arguments)
        if args is not None:
            logger.warning(f"Repaired malformed document function call arguments for {name}")
        else:
            logger.error(f"Failed to parse function call arguments for {name}: {arguments}")
            return None

    # Some models emit valid JSON that isn't an object (e.g. a bare array,
    # string, or number) as function arguments; treat that as an empty object.
    if not isinstance(args, dict):
        logger.warning(f"Non-object function call arguments for {name}: {args!r}; treating as empty")
        args = {}

    required_args = _REQUIRED_NATIVE_TOOL_ARGS.get(tool_type)
    if required_args and not any(str(args.get(key) or "").strip() for key in required_args):
        logger.warning(f"Rejecting empty required arguments for function call {name}: {args!r}")
        return None

    # Allow MCP tools through (namespaced as mcp__serverid__toolname)
    if tool_type.startswith("mcp__"):
        content = json.dumps(args) if args else "{}"
        return ToolBlock(tool_type, content)
    if tool_type not in TOOL_TAGS:
        logger.warning(f"Unknown function call: {name}")
        return None

    # Convert structured args back to the text format each tool expects
    if tool_type == "web_search":
        queries = args.get("queries")
        if isinstance(queries, list) and queries:
            content = str(queries[0])
        elif queries:
            content = str(queries)
        else:
            content = args.get("query", "")
        # Preserve the model-requested freshness filter — the web_search schema
        # advertises time_filter and the executor parses {"query","time_filter"},
        # but a bare query string dropped it.
        tf = args.get("time_filter")
        if content and isinstance(tf, str) and tf in ("day", "week", "month", "year"):
            content = json.dumps({"query": content, "time_filter": tf})
    elif tool_type == "create_document":
        parts = [args.get("title", "Ohne Titel")]
        if args.get("language"):
            parts.append(args["language"])
        parts.append(args.get("content", ""))
        content = "\n".join(parts)
    elif tool_type == "edit_document":
        blocks = []
        edits = args.get("edits", [])
        if not isinstance(edits, list):
            edits = []
        for edit in edits:
            if not isinstance(edit, dict):
                continue
            blocks.append(f'<<<FIND>>>\n{edit.get("find", "")}\n<<<REPLACE>>>\n{edit.get("replace", "")}\n<<<END>>>')
        content = "\n".join(blocks)
    elif tool_type == "suggest_document":
        blocks = []
        suggestions = args.get("suggestions", [])
        if not isinstance(suggestions, list):
            suggestions = []
        for s in suggestions:
            if not isinstance(s, dict):
                continue
            blocks.append(
                f'<<<FIND>>>\n{s.get("find", "")}\n<<<SUGGEST>>>\n{s.get("replace", "")}\n<<<REASON>>>\n{s.get("reason", "")}\n<<<END>>>'
            )
        content = "\n".join(blocks)
    elif tool_type == "update_document":
        content = args.get("content", "")
    elif tool_type == "search_chats":
        content = json.dumps(args, ensure_ascii=False) if set(args) - {"query"} else args.get("query", "")
    elif tool_type == "manage_memory":
        action = args.get("action", "")
        if action == "add":
            text = args.get("text") or args.get("value") or args.get("content") or ""
            if not text and args.get("key"):
                text = str(args.get("key") or "")
            # One line each: the text may carry line breaks.
            fields = (
                text,
                args.get("category") or args.get("key") or "fact",
                args.get("source_excerpt") or "",
            )
            content = "\n".join([action, *(" ".join(str(field).split()) for field in fields)])
        elif action == "edit":
            content = "edit\n" + args.get("memory_id", "") + "\n" + " ".join(str(args.get("text") or "").split())
        elif action == "delete":
            content = "delete\n" + args.get("memory_id", "")
        elif action == "search":
            content = "search\n" + (args.get("text") or args.get("tex") or args.get("query") or "")
        elif action == "list":
            content = "list"
            if args.get("category"):
                content += "\n" + args["category"]
        else:
            content = action
    elif tool_type == "ask_user":
        # Keep user-facing labels readable in the tool trace.  The outer SSE
        # JSON encoder will escape them for transport and JSON.parse restores
        # them once; pre-escaping here caused literal ``\u00f1`` sequences to
        # remain visible in the debug panel.
        content = json.dumps(args, ensure_ascii=False)
    else:
        content = json.dumps(args)

    return ToolBlock(tool_type, content)
