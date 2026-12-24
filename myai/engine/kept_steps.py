"""What a chat keeps of the steps of an answer for the next questions: the calls, their results and the text before them.

Kept is what ``result`` names tool by tool; everything else stays out. Before anything is stored, passwords and keys
go, and so do links to files of this device, which no other device could open. Long texts keep how they begin and end.
"""

import json
import re
import uuid

from myai.engine.settings_scrub import is_secret_key

RESULT_CHARS = 32_000
CALL_CHARS = 16_000
CLIP_HINT = '\n[… gekürzt …]\n'
ANSWER_CHARS = 128_000  # calls and results of one answer together
SAID_CHARS = 16_000  # what the model wrote before one round of calls
MAX_STEPS = 60
MAX_ROUND = 30
LEAST_CHARS = 800  # a text that has to be shortened keeps at least so much
PRIVATE_VALUE_CHARS = 200  # one value of a call that names people, pictures or memories
MOST_MAILS = 5

# The fields of a step the model gets back; the browser does not get them.
FIELDS = frozenset({'call', 'result', 'guard', 'call_id', 'said'})
CALL_ID = re.compile(r'[A-Za-z0-9]{9}')

GONE = '[entfernt]'
_LEFT_OUT = '[…]'  # shorter than every link it stands for, so no limit is exceeded by it

# The whole result is kept: what the person asked MyAI to look up, calculate or do.
_WHOLE = frozenset(
    {
        'web_search',
        'web_fetch',
        'search_literature',
        'plan_literature_review',
        'manage_documents',
        'manage_todos',
        'manage_calendar',
        'manage_schedules',
        'delegate_task',
        'delegate_team',
        'start_work',
        'ask_user',
        'update_plan',
        'project_action',
        'mcp_tools',
        # „Folie 3 kürzer“ needs the file_id of the earlier answer.
        'make_file',
    }
)
# Kept in part or not at all: mails, people, memories, pictures, other chats and the text of files.
PARTLY = frozenset(
    {'manage_mail', 'manage_contacts', 'manage_memory', 'search_photos', 'search_chats', 'read_attachment'}
)
_PRIVATE_CALLS = frozenset({'manage_contacts', 'manage_memory', 'search_photos'})

_LOOKUPS = frozenset(
    {'web_search', 'web_fetch', 'search_literature', 'search_chats', 'search_photos', 'read_attachment'}
)
_READING = {
    'manage_documents': {'read', 'read_many', 'search', 'list'},
    'manage_todos': {'list', 'search', 'view'},
    'manage_calendar': {'list_events', 'list_calendars'},
    'manage_mail': {'search', 'read', 'show'},
    'manage_memory': {'list', 'search'},
    'manage_contacts': {'list', 'search'},
    'manage_schedules': {'list'},
    'make_file': {'form', 'read'},
    'mcp_tools': {'find'},
}


def new_call_id():
    """Nine letters and digits, as the strictest providers take them. The step keeps it, so the start of the next
    request reads like the end of this one."""
    return uuid.uuid4().hex[:9]


def reads_only(tool, arguments):
    """Whether this call only looked something up."""
    if tool in _LOOKUPS:
        return True
    if tool not in _READING:
        return False
    try:
        args = json.loads(arguments or '')
    except (ValueError, RecursionError):
        return False
    return isinstance(args, dict) and isinstance(args.get('action'), str) and args.get('action') in _READING[tool]


# Passwords, keys and links to files of this device ------------------------------------------------------------

_SECRETS = (
    (
        re.compile(
            r'-----BEGIN[ A-Z]{0,40}PRIVATE KEY-----[A-Za-z0-9+/=\s\\]*(?:-----END[ A-Z]{0,40}PRIVATE KEY-----)?'
        ),
        GONE,
    ),
    (re.compile(r'\b(Bearer|Basic)\s+[\w.~+/=-]{16,}', re.I), rf'\1 {GONE}'),
    (re.compile(r'\benc:[A-Za-z0-9+/=_-]{8,}'), GONE),
    (re.compile(r'\b(Set-Cookie|Cookie)\s*:\s*[^\r\n"\']+', re.I), rf'\1: {GONE}'),
    (
        re.compile(
            r'\b(?:(?:sk|pk|rk)[-_](?=[\w-]*\d)[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}'
            r'|xox[abeoprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]+)'
        ),
        GONE,
    ),
    (re.compile(r'(\bhttps?://)[^/\s:@"\']+:[^/\s@"\']+@', re.I), r'\1'),
    (
        re.compile(
            r'([?&](?:access_token|refresh_token|token|api_?key|password|passwd|secret|client_secret|signature|sig'
            r'|x-amz-signature|auth)=)[^&\s"\'<>()\[\]\\]+',
            re.I,
        ),
        rf'\1{GONE}',
    ),
)
_LABELLED = re.compile(
    r'(?P<label>(?<![A-Za-z0-9])(?P<quote>\\?["\']?)(?:[A-Za-z0-9-]{0,40}[_-])?'
    r'(?:passwor[dt]|passwd|passphrase|kennwort|api[ _-]?key|api-?schlüssel|secret|token|pin|puk|cvv|cvc'
    r'|cookie|set-cookie|authorization|proxy-authorization)'
    r'(?P=quote)\s{0,3}(?:=>|[:=])\s{0,3})'
    r'(?P<value>\\"[^"\\]{1,400}\\"|"(?:[^"\\]|\\.){1,400}"|\'[^\'\n]{1,400}\'|[^\s"\',;<>{}\[\]()\\]{4,})',
    re.I,
)
_LABELLED_HINT = re.compile(
    r'(?:passw|kennw|key|schl[üu]ssel|secret|token|pin|puk|cvv|cvc|cookie|auth)',
    re.I,
)


def _without_value(match):
    value = match['value']
    if value in ('true', 'false', 'null', 'None'):
        return match[0]
    edge = '\\"' if value.startswith('\\"') else value[0] if value[0] in '"\'' else match['quote']
    return f'{match["label"]}{edge}{GONE}{edge}'


def without_secrets(text):
    """The text without passwords, keys and access tokens, as far as their form or their label gives them away."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    if not _LABELLED_HINT.search(text):
        return text
    return _LABELLED.sub(_without_value, text)


def _without_device_links(text):
    """Without embedded files and links into this device: a chat that holds one could not go to another device."""
    from myai.app.device_chat_fields import _LOCAL_GALLERY_URL, _LOCAL_MEDIA

    text = re.sub(r'\bdata:[^;\s]+;base64,[A-Za-z0-9+/=_-]*', _LEFT_OUT, text, flags=re.I)
    text = re.sub(r'\[Attachment: ', '[Anhang: ', text, flags=re.I)
    text = _LOCAL_GALLERY_URL.sub(_LEFT_OUT, _LOCAL_MEDIA.sub(_LEFT_OUT, text))
    return text.encode('utf-8', 'replace').decode('utf-8')


def clip(text, limit=RESULT_CHARS):
    """The beginning and the end of a long text, with a hint that the middle is left out; at most ``limit`` long."""
    if limit <= 0:
        return ''
    if len(text) <= limit:
        return text
    if limit <= len(CLIP_HINT):
        return text[:limit]
    half = (limit - len(CLIP_HINT)) // 2
    return text[:half] + CLIP_HINT + text[len(text) - half :]


def _stored(text, limit):
    # Links last: where a text was cut, the rest of one may look like a link into this device.
    return _without_device_links(clip(without_secrets(text), limit))


# Calls --------------------------------------------------------------------------------------------------------


_EXTRA_SECRET_KEYS = frozenset(
    {'cookie', 'set-cookie', 'authorization', 'proxy-authorization', 'pin', 'puk', 'cvv', 'cvc'}
)


def _clean(value, key=''):
    if isinstance(value, dict):
        return {_clean(name): _clean(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_clean(item, key) for item in value]
    if isinstance(value, str):
        if key != 'key' and value and (is_secret_key(key) or key.lower().strip() in _EXTRA_SECRET_KEYS):
            return GONE
        return _without_device_links(without_secrets(value))
    return value


def call(arguments, tool='', limit=CALL_CHARS):
    """The arguments of a call as the chat keeps them (``_shorter_call``)."""
    kept = without_secrets(_shorter_call(arguments, tool, limit))
    try:
        valid = isinstance(json.loads(kept), dict)
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        return '{}'
    # Two values next to each other can read like one link; then none of it is kept.
    return kept if _without_device_links(kept) == kept else '{}'


def _shorter_call(arguments, tool, limit):
    """The arguments of a call as one valid JSON object, at most ``limit`` long: as the model wrote them, or with its
    long values cut short."""
    try:
        args = json.loads(arguments) if arguments.strip() else {}
        words = not isinstance(args, dict)
        if words:
            # The words of a call written as text, in the form the tool takes.
            args = {'query' if tool in {'search_chats', 'web_search'} else 'input': arguments}
        clean = _clean(args)
    except (ValueError, RecursionError):
        words, clean = True, _clean({'query' if tool in {'search_chats', 'web_search'} else 'input': arguments})
        args = None
    most = PRIVATE_VALUE_CHARS if tool in _PRIVATE_CALLS else limit
    if not words and clean == args and 0 < len(arguments) <= min(most, limit):
        return arguments
    texts = {
        key: value if isinstance(value, str) else json.dumps(value, ensure_ascii=False) for key, value in clean.items()
    }
    while True:
        kept = {key: clip(texts[key], most) if len(texts[key]) > most else value for key, value in clean.items()}
        encoded = json.dumps(kept, ensure_ascii=False)
        if len(encoded) <= limit:
            return encoded
        if most <= 20:
            break
        most = most * 3 // 4
    # Still too long (many keys or very long key names): as many entries as fit.
    trimmed = {}
    for key, value in kept.items():
        more = {**trimmed, key: value, '…': f'{len(kept)} Angaben gekürzt'}
        if len(json.dumps(more, ensure_ascii=False)) > limit:
            break
        trimmed[key] = value
    encoded = json.dumps({**trimmed, '…': f'{len(kept) - len(trimmed)} Angaben gekürzt'}, ensure_ascii=False)
    return encoded if len(encoded) <= limit else '{}'


# Results ------------------------------------------------------------------------------------------------------


def _json_line(text, opening):
    """The line of a result that holds its data."""
    for line in text.split('\n'):
        if line.startswith(opening):
            try:
                return json.loads(line)
            except (ValueError, RecursionError):
                return None
    return None


def _mail(output, formatted):
    """Who wrote what and when, as the list under the answer shows it; never the text of a mail or an address."""
    if output.get('mail_draft') or output.get('mail_query'):
        return formatted  # MyAI's own sentence about the draft or the search the person sees
    text = str(output.get('output') or '')
    found, mail = _json_line(text, '['), _json_line(text, '{')
    shown = ('mailbox', 'message_id', 'mailbox_name', 'from', 'subject', 'date')
    if isinstance(found, list) and found:
        rows = [{key: row[key] for key in shown if key in row} for row in found if isinstance(row, dict)]
        rows = json.dumps(rows[:MOST_MAILS], ensure_ascii=False)
        return f'{len(found)} Mails gefunden. Ihr Text wird hier nicht wiederholt, öffne sie bei Bedarf neu:\n{rows}'
    if isinstance(mail, dict):
        row = json.dumps({key: mail[key] for key in shown if key in mail}, ensure_ascii=False)
        return f'Diese Mail gelesen. Ihr Text wird hier nicht wiederholt, öffne sie bei Bedarf neu:\n{row}'
    return 'Keine passenden Mails gefunden.' if output.get('mail_found') == 0 else None


def _attachment(output, formatted):
    """A calculation from a table stays whole; of a passage only where it stands, the file itself stays in the chat."""
    if output.get('chart'):
        return formatted
    data = _json_line(str(output.get('output') or ''), '{')
    if not isinstance(data, dict):
        return None
    place = json.dumps({key: value for key, value in data.items() if key != 'content'}, ensure_ascii=False)
    return f'In der Datei gelesen. Der Text wird hier nicht wiederholt, lies ihn bei Bedarf neu:\n{place}'


def _chats(output, _formatted):
    """How much was found. The passages stay in their own chats: those can be deleted or closed to MyAI."""
    data = _json_line(str(output.get('output') or ''), '{')
    matches = data.get('matches') if isinstance(data, dict) else None
    if not isinstance(matches, list):
        return None
    return f'{len(matches)} Treffer. Die Stellen werden hier nicht wiederholt, such bei Bedarf neu.'


_PARTS = {'manage_mail': _mail, 'read_attachment': _attachment, 'search_chats': _chats}


def result(tool, output, formatted):
    """What the chat keeps of a tool's result; None when nothing of it may stay. ``formatted``: as the model got it."""
    if output.get('exit_code') in (0, None) and not output.get('error') and tool not in _WHOLE:
        part = _PARTS.get(tool)
        formatted = part(output, formatted) if part else None
    return None if formatted is None else _stored(formatted, RESULT_CHARS)


# One answer ---------------------------------------------------------------------------------------------------


def size(event):
    return len(event.get('call') or '') + len(event.get('result') or '')


def shortened(event, spare):
    """The step about ``spare`` characters shorter, its result first; what is left can still be read."""
    event = dict(event)
    for field in ('result', 'call'):
        text = event.get(field) or ''
        if spare <= 0 or len(text) <= LEAST_CHARS:
            continue
        left = max(LEAST_CHARS, len(text) - spare)
        if field == 'call':
            event[field] = call(text, event.get('tool', ''), left)
        else:
            event[field] = _without_device_links(clip(text, left))
        spare -= len(text) - len(event[field])
    return event


def within(events, most=ANSWER_CHARS):
    """The steps of one answer within ``most`` characters: the oldest lookups are shortened first, then the rest."""
    over = sum(map(size, events)) - most
    if over <= 0:
        return events
    events = list(events)
    order = sorted(
        range(len(events)),
        key=lambda i: (not reads_only(events[i].get('tool'), events[i].get('call') or events[i].get('command')), i),
    )
    for index in order:
        if over <= 0:
            break
        shorter = shortened(events[index], over)
        over -= size(events[index]) - size(shorter)
        events[index] = shorter
    return events


def saved(events):
    """The steps of one answer as the chat keeps them: of very many the oldest lookups go, then the oldest others."""
    spare = len(events) - MAX_STEPS
    if spare > 0:
        older = sorted(
            range(len(events) - 1),
            key=lambda i: (events[i]['tool'] not in _LOOKUPS, events[i]['status'] != 'completed', i),
        )
        dropped = set(older[:spare])
        events = [event for index, event in enumerate(events) if index not in dropped]
    return within([{**event, 'round': min(event.get('round', 1), MAX_ROUND)} for event in events])
