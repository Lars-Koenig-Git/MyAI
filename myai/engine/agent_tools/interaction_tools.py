import json
import logging
import re

logger = logging.getLogger(__name__)

MAX_ASK_QUESTION_CHARS = 500
MAX_ASK_OPTION_LABEL_CHARS = 80
MAX_ASK_OPTION_DESC_CHARS = 200
MAX_ASK_OPTIONS = 6
MAX_ASK_RAW_OPTIONS = 12

_ASK_USER_SCHEME_RE = re.compile(r"(?<![A-Za-z])(?:https?|ftp|file|javascript|data|mailto):(?=\S)", re.I)
# A numbered or local host counts only with a port or a path: „Version 1.2.3.4“ is no address.
_ASK_USER_HOST_RE = re.compile(r"(?:(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}|\blocalhost)(?::\d|/)", re.I)
# A name ending in other letters counts only with a path, so „Ab 1.März“ and „Dr.Müller“ stay.
_ASK_USER_DOMAIN_RE = re.compile(
    r"(?<![\w@.-])(?:[\w-]+\.)+(?:[A-Za-z]{2,63}(?![^\W_])|[^\W\d_]{2,63}(?=/))(?:/[^\s<>\"'\]]*)?"
)
_SAFE_FILE_EXTENSIONS = frozenset(
    "pdf doc docx xls xlsx ppt pptx odt ods odp rtf csv txt md html htm js json png jpg jpeg heic webp zip".split()
)


def _contains_address(text: str) -> bool:
    if _ASK_USER_SCHEME_RE.search(text) or _ASK_USER_HOST_RE.search(text):
        return True
    for match in _ASK_USER_DOMAIN_RE.finditer(text):
        token = match.group(0).rstrip(".,;!?)")
        if "/" in token or token.lower().startswith("www."):
            return True
        if token.rsplit(".", 1)[-1].lower() not in _SAFE_FILE_EXTENSIONS:
            return True
    return False


def validate_ask_user_payload(raw_or_dict):
    """Validate and normalize an ask_user payload. Returns (payload, error_message)."""
    if isinstance(raw_or_dict, dict):
        parsed = raw_or_dict
    elif isinstance(raw_or_dict, str):
        raw = raw_or_dict.strip()
        try:
            parsed = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            parsed = {}
    else:
        parsed = {}

    if not isinstance(parsed, dict):
        return None, "ask_user expects a JSON object."

    raw_question = parsed.get("question")
    if not isinstance(raw_question, str):
        return None, "ask_user requires `question` as a non-empty string."
    question = raw_question.strip()
    if not question:
        return None, "ask_user requires a non-empty `question`."
    if len(question) > MAX_ASK_QUESTION_CHARS:
        return None, f"ask_user `question` exceeds {MAX_ASK_QUESTION_CHARS} characters."

    multi = (parsed.get("multi") is True) or (parsed.get("multiSelect") is True)

    raw_options = parsed.get("options")
    if not isinstance(raw_options, list) or len(raw_options) > MAX_ASK_RAW_OPTIONS:
        return None, f"ask_user requires `options` as a list of 2 to {MAX_ASK_OPTIONS} choices."

    options = []
    seen_labels = set()
    for opt in raw_options:
        if isinstance(opt, dict):
            raw_label = opt.get("label")
            raw_descr = opt.get("description")
            if not isinstance(raw_label, str):
                return None, "Each ask_user option requires a string `label`."
            if raw_descr is not None and not isinstance(raw_descr, str):
                return None, "Each ask_user option `description` must be a string."
            label = raw_label.strip()
            descr = (raw_descr or "").strip()
        elif isinstance(opt, str):
            label, descr = opt.strip(), ""
        else:
            return None, "Each ask_user option must be a string or an object with a `label`."

        if not label:
            continue
        if len(label) > MAX_ASK_OPTION_LABEL_CHARS:
            return None, f"ask_user option `label` exceeds {MAX_ASK_OPTION_LABEL_CHARS} characters."
        if len(descr) > MAX_ASK_OPTION_DESC_CHARS:
            return None, f"ask_user option `description` exceeds {MAX_ASK_OPTION_DESC_CHARS} characters."
        if _contains_address(label) or (descr and _contains_address(descr)):
            return None, "ask_user options must not contain links or web addresses."
        # A button that looks like a command would still start it when more is typed behind it.
        if label.casefold().startswith("/"):
            return None, "ask_user options must not be commands."

        key = label.casefold()
        if key in seen_labels:
            continue
        seen_labels.add(key)
        options.append({"label": label, "description": descr})

    if len(options) < 2:
        return (
            None,
            "ask_user needs a non-empty `question` and at least 2 unique `options` "
            "(each an object with a string `label`, optional string `description`).",
        )

    return {"question": question, "options": options[:MAX_ASK_OPTIONS], "multi": multi}, None


def _joined_from(text: str, labels: set) -> bool:
    """``text`` is some of these labels, each once, joined the way the card sends them; a label may hold a comma."""
    return text in labels or any(
        text.startswith(f"{label}, ") and _joined_from(text[len(label) + 2 :], labels - {label}) for label in labels
    )


def is_ask_user_selection(tool_events, message) -> bool:
    """Return True if message matches model-suggested ask_user options from tool_events."""
    msg = (message or "").strip() if isinstance(message, str) else ""
    if not msg or not isinstance(tool_events, list):
        return False
    for event in tool_events:
        if not isinstance(event, dict) or event.get("tool") != "ask_user":
            continue
        aq = event.get("ask_user")
        if not isinstance(aq, dict):
            continue
        labels = {
            opt["label"].strip()
            for opt in (aq.get("options") or [])
            if isinstance(opt, dict) and isinstance(opt.get("label"), str) and opt["label"].strip()
        }
        if not labels:
            continue
        if msg in labels or (aq.get("multi") is True and _joined_from(msg, labels)):
            return True
    return False


class AskUserTool:
    async def execute(self, content, ctx):
        """
        ask_user: the agent poses a multiple-choice question to the user to get a
        decision/clarification. This is a pure UI-control marker — no subprocess,
        no filesystem. It returns an `ask_user` payload that the agent loop turns
        into an `ask_user` SSE event and then ENDS the turn, so the chat waits for
        the user's selection (their choice arrives as the next message).
        """
        payload, error = validate_ask_user_payload(content)
        if error:
            return "ask_user: invalid", {"error": error, "exit_code": 1}

        desc = f"ask_user: {payload['question'][:80]}"
        labels = ", ".join(o["label"] for o in payload["options"])
        result = {
            "ask_user": payload,
            "output": f"Asked the user: {payload['question']}\nOptions: {labels}\nAwaiting their selection.",
            "exit_code": 0,
        }
        logger.info("Tool executed: %s (%d options, multi=%s)", desc, len(payload["options"]), payload["multi"])
        return desc, result


class UpdatePlanTool:
    async def execute(self, content, ctx):
        """
        update_plan: the agent writes back to the active plan — tick an item done
        or revise steps (e.g. when the user asks to change something). Pure UI
        marker: returns a `plan_update` payload the agent loop turns into a
        `plan_update` SSE event; the frontend replaces the stored plan and refreshes
        the docked plan window. Does NOT end the turn.
        """
        raw = (content or "").strip()
        plan = ""
        try:
            parsed = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            parsed = {}

        if isinstance(parsed, dict) and parsed.get("plan"):
            plan = str(parsed.get("plan", "")).strip()
        else:
            plan = raw

        if not plan:
            return "update_plan: invalid", {
                "error": "update_plan needs a non-empty `plan` (the full updated checklist as markdown).",
                "exit_code": 1,
            }

        plan = plan[:8192]
        done = plan.count("- [x]") + plan.count("- [X]")
        total = done + plan.count("- [ ]")
        desc = f"update_plan: {done}/{total} done" if total else "update_plan"
        result = {
            "plan_update": {"plan": plan},
            "output": f"Plan updated ({done}/{total} steps complete)." if total else "Plan updated.",
            "exit_code": 0,
        }
        logger.info("Tool executed: %s", desc)
        return desc, result
