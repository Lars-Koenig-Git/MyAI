"""Per-task authority for a single explicitly approved model request."""

import re
import time
from contextvars import ContextVar

approved_model = ContextVar("myai_approved_model", default=None)
# Called before every model request; raises once the person removed that provider or changed its key or address.
connection_check = ContextVar("myai_connection_check", default=None)
transport_client = ContextVar("myai_transport_client", default=None)
web_request = ContextVar("myai_web_request", default=None)
specialist_request = ContextVar("myai_specialist_request", default=None)
specialist_mode = ContextVar("myai_specialist_mode", default=None)
# Until when (time.monotonic) the steps of this answer must be done; helpers stop in time for the answer itself.
answer_until = ContextVar("myai_answer_until", default=None)
WEB_PREFERENCE = "myai_web_enabled"
WEB_DISABLED = (
    "MyAI darf gerade nicht ins Internet. Du kannst es unter „Wissen und Verhalten“ bei „Internet“ wieder einschalten."
)
WEB_PREFERENCE_UNAVAILABLE = "Die gespeicherte Webfreigabe ist gerade nicht lesbar. Webzugriff bleibt aus."
_TAG = r'(?:think(?:ing)?|thought)'
# A closed reasoning block, and one still open at the very start (the model never got past its thinking).
_CLOSED_BLOCK = re.compile(rf'<({_TAG})(?:\s[^<>]*)?>.*?</\1\s*>(\s*)', re.I | re.S)
_OPEN_START = re.compile(rf'\A\s*<{_TAG}(?:\s[^<>]*)?>(?!.*</{_TAG}\s*>)', re.I | re.S)
_CODE = re.compile(r'```.*?(?:```|\Z)|`[^`\n]+`', re.S)


def without_thinking(text):
    """Model text as it is kept: reasoning blocks (<think>…</think>) never go into chats, documents or summaries.

    Only closed blocks and one open block at the very start go; a tag mentioned in prose
    („Das Tag <think> leitet …“) or in code (`<think>`) stays.
    """
    if not isinstance(text, str) or '<' not in text:
        return text
    if _OPEN_START.match(text):
        return ''
    code = [match.span() for match in _CODE.finditer(text)]

    def drop(match):
        if any(start <= match.start() < end for start, end in code):
            return match.group(0)
        # Between two words the space stays; at the start or after a space it goes with the block.
        return '' if match.start() == 0 or text[match.start() - 1].isspace() else match.group(2)

    cleaned = _CLOSED_BLOCK.sub(drop, text)
    return cleaned.strip() if cleaned != text else text


def seconds_left():
    """Seconds for the steps of this answer, None without a limit."""
    until = answer_until.get()
    return None if until is None else until - time.monotonic()


def read_web_preference(owner):
    from myai.api.prefs_routes import _load

    settings = _load(strict=True).get('_users', {}).get(owner, {})
    if WEB_PREFERENCE not in settings:
        return None
    return settings[WEB_PREFERENCE] is True


def web_enabled_for(owner):
    if not owner:
        return False
    try:
        return read_web_preference(owner) is not False
    except (OSError, ValueError):
        return False


def active_web_request(owner=None):
    from myai.persona_rights import allows

    request = web_request.get()
    if (
        isinstance(request, dict)
        and request.get('enabled') is True
        and request.get('active') is not False
        and (owner is None or request.get('owner') == owner)
        and web_enabled_for(request.get('owner'))
        # P1: a personality without „Im Web suchen“ gets no web tools, also not through a research helper.
        and allows('web')
    ):
        return request
    return None
