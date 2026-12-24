"""Notes-domain tool implementations.

Extracted from tool_implementations.py as part of slice 1 (#4082/#4071).
Holds the manage_notes tool (notes + checklists CRUD).
``myai.engine.tool_implementations`` re-exports these for backward compatibility.
"""

import json
import logging
import re
from typing import Dict, Optional

from sqlalchemy import or_

from myai.engine.tools._common import _parse_tool_args
from myai.engine.tool_utils import get_upload_handler
from myai.engine.upload_handler import reserve_upload_references

logger = logging.getLogger(__name__)
TASK_LANES = ("todo", "doing", "done")


def task_rows():
    """Which rows of the notes are to-dos and checklists; the others are written text."""
    from myai.base.database import Note

    return or_(
        Note.note_type.in_(("todo", "checklist", "goal")),
        Note.board_status.in_(TASK_LANES),
        Note.due_date != "",
        ~Note.items.in_(("", "[]", "null")),
    )


async def do_manage_notes(
    content: str, owner: Optional[str] = None, *, tasks_only=False, project_id: Optional[str] = None
) -> Dict:
    """Handle manage_notes tool calls: CRUD on notes and checklists.

    ``project_id`` files a newly added item in that MyAI project (its chat's project).
    """
    import uuid as _uuid
    from myai.base.database import SessionLocal, Note
    from myai.legacy_notes import ALIAS
    from sqlalchemy.orm.attributes import flag_modified

    try:
        args = _parse_tool_args(content)
    except ValueError:
        return {"error": "Invalid JSON arguments", "exit_code": 1}

    # Action aliases — match what models actually emit. `create` is the most
    # common alternative to `add`. Hyphenated forms also accepted.
    raw_action = (args.get("action") or "").replace("-", "_").strip().lower()
    action = raw_action
    _NOTE_ACTION_ALIASES = {
        "create": "add",
        "new": "add",
        "save": "add",
        "remind": "add",
        "remove": "delete",
        "remove_item": "toggle_item",
    }
    action = _NOTE_ACTION_ALIASES.get(action, action)
    if tasks_only and (
        args.get("note_type") not in (None, "todo", "checklist") or args.get("board_status") not in (None, *TASK_LANES)
    ):
        return {
            "error": "Only to-dos and checklists belong here. Use manage_documents for written text.",
            "exit_code": 1,
        }
    if (
        tasks_only
        and action == "add"
        and not any(args.get(field) for field in ("note_type", "board_status", "due_date", "checklist_items", "items"))
    ):
        return {"error": "Specify a to-do or checklist for a new task.", "exit_code": 1}
    db = SessionLocal()
    item_name = "Task" if tasks_only else "Note"

    def _organizer_query():
        query = db.query(Note).filter(or_(Note.note_type.is_(None), Note.note_type != ALIAS))
        if tasks_only:
            query = query.filter(task_rows())
        return query.filter(Note.owner == owner) if owner is not None else query

    def _norm_note_title(value: str) -> str:
        text = (value or "").strip().lower()
        text = re.sub(r"^\s*reminder\s*:\s*", "", text)
        return re.sub(r"\s+", " ", text)

    def _note_visible_to_owner(note, owner_value: Optional[str]) -> bool:
        # Empty owner_value is single-user / auth-disabled mode. A real
        # authenticated owner must match exactly; null/empty legacy rows are not
        # shared between accounts.
        if not owner_value:
            return True
        return getattr(note, "owner", None) == owner_value

    def _note_by_prefix(note_id: str):
        if not note_id:
            return None
        matches = _organizer_query().filter(Note.id.startswith(note_id, autoescape=True)).limit(2).all()
        return matches[0] if len(matches) == 1 else None

    def _items_for_note(note) -> list[dict]:
        try:
            value = json.loads(note.items) if isinstance(note.items, str) else note.items
        except (json.JSONDecodeError, TypeError):
            return []
        return [item for item in (value or []) if isinstance(item, dict)]

    def _with_task_cards(result, notes):
        if tasks_only and notes:
            result["chat_cards"] = {"kind": "todo", "ids": [note.id for note in notes[:8]]}
        return result

    def _due_text(value) -> str:
        # MyAI: the model needs the due date to answer "what is due next?"
        # without opening every task. Weekday included: models miscount them.
        from datetime import datetime as _dt

        raw = str(value or "").strip()
        if not raw:
            return ""
        try:
            parsed = _dt.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return f" (due {raw[:40]})"
        moment = "" if len(raw) <= 10 or parsed.strftime("%H:%M") == "00:00" else parsed.strftime(" %H:%M")
        weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[parsed.weekday()]
        return f" (due {weekday} {parsed.strftime('%Y-%m-%d')}{moment})"

    def _format_note_list(notes, *, open_only: bool = False, full_content: bool = False) -> str:
        lines = []
        for n in notes:
            pin = " [PINNED]" if n.pinned else ""
            typ = " [checklist]" if n.note_type == "checklist" else ""
            lbl = f" #{n.label}" if n.label else ""
            title = n.title or "(untitled)"
            status = f" [{n.board_status}]" if tasks_only and n.board_status in TASK_LANES else ""
            lines.append(f"- [{n.id[:8]}] **{title}**{pin}{typ}{status}{_due_text(n.due_date)}{lbl}")
            if n.note_type == "checklist" and n.items:
                for i, item in enumerate(_items_for_note(n)):
                    if open_only and item.get("done"):
                        continue
                    mark = "x" if item.get("done") else " "
                    lines.append(f"  [{mark}] {i}: {item.get('text', '')}")
            elif n.content:
                snippet = n.content if full_content else n.content[:80].replace("\n", " ")
                lines.append(f"  {snippet}")
        return "\n".join(lines)

    try:
        if action in ("list", "search", "find"):
            q = _organizer_query()
            label_filter = str(args.get("label") or "").strip()
            if label_filter and label_filter.lower() != "default":
                q = q.filter(Note.label == label_filter)
            show_archived = args.get("archived", False)
            q = q.filter(Note.archived == show_archived)
            note_type_filter = str(args.get("note_type") or "").strip().lower()
            open_only = bool(args.get("open_only", False))
            if note_type_filter == "todo":
                q = q.filter(
                    (Note.note_type == "todo") | ((Note.note_type == "note") & Note.board_status.in_(TASK_LANES))
                )
            elif note_type_filter == "note":
                q = q.filter(Note.note_type == "note", Note.board_status.is_(None) | ~Note.board_status.in_(TASK_LANES))
            elif note_type_filter == "checklist":
                q = q.filter(Note.note_type == "checklist")
            notes = q.order_by(Note.pinned.desc(), Note.updated_at.desc()).all()
            if action in ("search", "find"):
                query = (
                    str(args.get("query") or args.get("text") or args.get("title") or args.get("content") or "")
                    .strip()
                    .lower()
                )
                if query:
                    # MyAI: every word, in any order ("Stadtwerke Rechnung"
                    # finds "Rechnung Stadtwerke 84,20 €").
                    words = query.split()
                    filtered = []
                    for n in notes:
                        haystack = " ".join(str(part or "") for part in (n.title, n.content, n.label, n.items)).lower()
                        if all(word in haystack for word in words):
                            filtered.append(n)
                    notes = filtered
            if open_only:
                notes = [
                    note
                    for note in notes
                    if note.board_status != "done"
                    and (
                        (note.note_type == "checklist" and any(not item.get("done") for item in _items_for_note(note)))
                        or (note.note_type != "checklist" and note.board_status in ("todo", "doing"))
                    )
                ]
            if not notes:
                return {
                    "response": "No open to-dos found." if open_only else f"No {item_name.lower()}s found.",
                    "exit_code": 0,
                }
            return _with_task_cards(
                {
                    "results": _format_note_list(notes, open_only=open_only),
                    "open_only": open_only,
                    "exit_code": 0,
                },
                notes,
            )

        elif action == "view":
            note_id = args.get("id", "")
            note = _note_by_prefix(note_id)
            if not note:
                return {"error": f"{item_name} '{note_id}' not found", "exit_code": 1}
            if not _note_visible_to_owner(note, owner):
                return {"error": "Note not found", "exit_code": 1}
            return _with_task_cards({"results": _format_note_list([note], full_content=True), "exit_code": 0}, [note])

        elif action == "add":
            # Accept the various field names models emit: `text` is the most
            # common stand-in for "title or body content" when the model
            # treats the note as a single string. If text was supplied and
            # neither title nor content, use it as the title.
            title = (args.get("title") or "").strip()
            content_raw = args.get("content")
            text_raw = args.get("text") or args.get("body")
            if not title and not content_raw and text_raw:
                title = text_raw.strip()
            elif not content_raw and text_raw:
                content_raw = text_raw
            # Accept both `items` (legacy/internal field) and `checklist_items`
            # (the schema-exposed name used by native function calls). Models
            # following the schema emit `checklist_items`; older code paths
            # and direct API callers still use `items`.
            items_raw = args.get("checklist_items")
            if items_raw is None:
                items_raw = args.get("items")
            items_json = json.dumps(items_raw) if items_raw is not None else None
            board_status = args.get("board_status")
            if board_status is not None and board_status not in ("notes", *TASK_LANES):
                return {"error": "Invalid board_status", "exit_code": 1}
            note_type = args.get("note_type") or (
                "checklist" if items_raw else "todo" if tasks_only or board_status in TASK_LANES else "note"
            )
            # Accept natural-language due_date ("tomorrow at 1pm") in
            # addition to ISO. Use the user-tz-aware parser so the LLM's
            # naive times ("today at 9pm") are anchored to the USER's clock,
            # not the server's. Returns ISO with explicit offset so frontend
            # `new Date()` resolves the right absolute moment regardless of
            # where the user is.
            due_raw = args.get("due_date")
            if not due_raw:
                combined_text = " ".join(str(v or "") for v in (title, content_raw, text_raw)).strip()
                lower_combined = combined_text.lower()
                looks_like_reminder = raw_action in {"remind", "reminder"} or re.search(
                    r"\bremind(?:er)?\b", lower_combined
                )
                if looks_like_reminder:
                    temporal = re.search(
                        r"\b(?:today|tonight|tomorrow|tmrw|yesterday)\b(?:\s+(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)?)?"
                        r"|\b\d{1,2}(?::\d{2})?\s*(?:am|pm)?\s+(?:today|tonight|tomorrow|tmrw|yesterday)\b"
                        r"|\bin\s+\d+\s*(?:hour|hr|minute|min|day)s?\b",
                        lower_combined,
                    )
                    if temporal:
                        due_raw = temporal.group(0)
            due_iso = None
            if due_raw:
                try:
                    from myai.api.calendar_routes import parse_due_for_user as _pdt_user

                    due_iso = _pdt_user(due_raw)
                except Exception:
                    due_iso = due_raw  # fall through; trust the model
            if due_iso and title:
                # Calendar event reminders are represented as Notes. If the
                # model creates a calendar event with reminder_minutes and then
                # also creates a separate note reminder for the same title/time,
                # keep the existing note so the user gets only one dispatch.
                existing_q = db.query(Note).filter(
                    Note.archived == False,  # noqa: E712
                    Note.due_date == due_iso,
                )
                if owner is not None:
                    existing_q = existing_q.filter(Note.owner == owner)
                target_title = _norm_note_title(title)
                for existing in existing_q.limit(25).all():
                    if _norm_note_title(existing.title or "") == target_title:
                        return _with_task_cards(
                            {
                                "response": f"Reminder already exists: \"{existing.title or title}\" (id: {existing.id[:8]})",
                                "note_id": existing.id,
                                "duplicate": True,
                                "exit_code": 0,
                            },
                            [existing],
                        )
            missing_id = reserve_upload_references(
                get_upload_handler(),
                owner,
                content_raw,
                args.get("color"),
                items_json,
            )
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }
            note = Note(
                id=str(_uuid.uuid4()),
                owner=owner,
                title=title,
                content=content_raw,
                items=items_json,
                note_type=note_type,
                board_status=board_status or ("todo" if note_type in {"todo", "checklist"} else "notes"),
                color=args.get("color"),
                label=args.get("label"),
                pinned=args.get("pinned", False),
                due_date=due_iso,
                source="agent",
                session_id=args.get("session_id"),
                project_id=project_id,
            )
            db.add(note)
            db.commit()
            is_task = note_type in {"todo", "checklist"} or board_status in TASK_LANES
            kind = (
                "Checklist" if note_type == "checklist" else "To-do" if is_task else "Reminder" if due_iso else "Note"
            )
            return _with_task_cards(
                {
                    "response": f"{kind} created: \"{title or '(untitled)'}\" (id: {note.id[:8]})",
                    "note_id": note.id,
                    "note_title": title or "",
                    "note_kind": "todo" if is_task else "note",
                    "open_url": f"/#open=notes&note={note.id}",
                    "exit_code": 0,
                },
                [note],
            )

        elif action == "update":
            note_id = args.get("id", "")
            note = _note_by_prefix(note_id)
            if not note:
                return {"error": f"{item_name} '{note_id}' not found", "exit_code": 1}
            if not _note_visible_to_owner(note, owner):
                return {"error": "Note not found", "exit_code": 1}
            if "board_status" in args and args["board_status"] not in {"notes", "todo", "doing", "done"}:
                return {"error": "Invalid board_status", "exit_code": 1}
            missing_id = reserve_upload_references(
                get_upload_handler(),
                owner,
                args.get("content"),
                args.get("color"),
                args.get("checklist_items"),
                args.get("items"),
            )
            if missing_id:
                return {
                    "error": f"Referenced upload is no longer available: {missing_id}",
                    "exit_code": 1,
                }
            for field in ("title", "content", "note_type", "color", "label", "board_status"):
                if field in args and args[field] is not None:
                    setattr(note, field, args[field])
            # Parse due_date the same way the `add` action does. The schema
            # advertises natural language ("tomorrow at 9am"), and naive ISO
            # strings need the user's tz offset attached so the frontend's
            # `new Date()` resolves the right absolute moment. Storing the raw
            # value here left updated reminders as unparseable literals that
            # never fired.
            if args.get("due_date") is not None:
                due_raw = args["due_date"]
                try:
                    from myai.api.calendar_routes import parse_due_for_user as _pdt_user

                    note.due_date = _pdt_user(due_raw)
                except Exception:
                    note.due_date = due_raw  # fall through; trust the model
            new_items = args.get("checklist_items")
            if new_items is None:
                new_items = args.get("items")
            if new_items is not None:
                note.items = json.dumps(new_items)
                flag_modified(note, "items")
            if "pinned" in args:
                note.pinned = args["pinned"]
            if "archived" in args:
                note.archived = args["archived"]
            db.commit()
            return _with_task_cards(
                {"response": f"{item_name} updated: \"{note.title or '(untitled)'}\"", "exit_code": 0}, [note]
            )

        elif action == "delete":
            note_id = args.get("id", "")
            note = _note_by_prefix(note_id)
            if not note:
                return {"error": f"{item_name} '{note_id}' not found", "exit_code": 1}
            if not _note_visible_to_owner(note, owner):
                return {"error": "Note not found", "exit_code": 1}
            title = note.title
            db.delete(note)
            db.commit()
            return {"response": f"Deleted {item_name.lower()}: \"{title or '(untitled)'}\"", "exit_code": 0}

        elif action == "toggle_item":
            note_id = args.get("id", "")
            index = args.get("index", 0)
            note = _note_by_prefix(note_id)
            if not note:
                return {"error": f"{item_name} '{note_id}' not found", "exit_code": 1}
            if not _note_visible_to_owner(note, owner):
                return {"error": "Note not found", "exit_code": 1}
            if not note.items:
                return {"error": "Note has no checklist items", "exit_code": 1}
            items = json.loads(note.items)
            if index < 0 or index >= len(items):
                return {"error": f"Item index {index} out of range (0-{len(items) - 1})", "exit_code": 1}
            items[index]["done"] = not items[index].get("done", False)
            note.items = json.dumps(items)
            flag_modified(note, "items")
            db.commit()
            mark = "done" if items[index]["done"] else "undone"
            return _with_task_cards(
                {"response": f"Item '{items[index].get('text', '')}' marked {mark}", "exit_code": 0}, [note]
            )

        else:
            return {
                "error": f"Unknown action: {action}. Use list/search/view/add/update/delete/toggle_item",
                "exit_code": 1,
            }
    except Exception as e:
        logger.error(f"manage_notes error: {e}")
        return {"error": str(e), "exit_code": 1}
    finally:
        db.close()
