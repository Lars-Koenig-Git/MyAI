"""What a connected service's tool may do without a card.

All on MyAI's side; a service's own words never decide alone:

1. A tool runs without a card only if it is on the reviewed reading list of a hand-picked service (mcp_services),
   or, for an own address, if the person switched „Lesen ohne Nachfrage“ on there and the service marks the tool
   read-only. Everything else waits for the card.
2. Even then every input must be one of the tool's own flat inputs and hold: whole words as the person wrote them,
   an id the same service gave in an id field, a small number in a named limit, a date of these years, or a
   choice from the tool's own list; at most six inputs, one of them an id. So nothing from mails, appointments, documents or memory leaves unseen.
3. The service's description, inputs and marks are fixed when the person connects. A tool that changes
   afterwards, or a new one, rests until the person agrees again.
"""

from datetime import date
import hashlib
import json
import re
import unicodedata

from myai.app import mcp_services

READ = 'read'
ASK = 'ask'
OFF = 'off'
NEW = 'new'  # changed or added after connecting: rests until the person agrees

_CHANGE_WORDS = frozenset(
    'create add new insert update edit modify set change rename move delete remove archive trash restore send share '
    'post publish invite reply comment complete close reopen assign upload write save run execute trigger start stop '
    'cancel approve reject merge duplicate copy import export sync mark toggle link unlink attach detach enable '
    'disable subscribe unsubscribe follow like react pay buy order book schedule submit apply replace clear reset '
    'rotate grant revoke accept decline draft generate'.split()
)
_SEND_WORDS = frozenset('send share post publish invite reply comment notify email message'.split())
_READ_WORDS = frozenset('get list search find fetch read query view show retrieve describe lookup count check'.split())
_LIMIT_FIELDS = frozenset('limit page pagesize perpage maxresults count numresults topk'.split())
_MAX_LIMIT = 100
_MAX_TEXT = 200
_YEARS = 3
_MAX_IDS = 2000
# So many inputs, one of them an id, may leave without a card: hundreds of yes/no inputs could spell out a text.
_MAX_INPUTS = 6
_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_WORD = re.compile(r'[^\W_]+')


def name_words(name):
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', name)
    return [word.casefold() for word in re.split(r'[^A-Za-z0-9]+', spaced) if word]


def words(text):
    return [word.casefold() for word in _WORD.findall(str(text))]


def listed(config):
    """The hand-picked service of a connection, or None for an own address."""
    service = mcp_services.BY_ID.get(config.get('service'))
    return service if service and config['endpoint'] == service['endpoint'] else None


def reads(config, tool):
    """True if the tool only looks something up, so that its answer is worth working with."""
    hints = tool.get('annotations') or {}
    if hints.get('readOnlyHint') is False or hints.get('destructiveHint') is True:
        return False
    service = listed(config)
    if service:
        return tool['name'] in service['reads']
    # An own address: the service's mark, and a name that says nothing about changing.
    return hints.get('readOnlyHint') is True and not set(name_words(tool['name'])) & (_CHANGE_WORDS | _SEND_WORDS)


def unasked(config, tool):
    return reads(config, tool) and (listed(config) is not None or config.get('read_unasked') is True)


def fingerprint(tool):
    return hashlib.sha256(
        json.dumps(tool, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()
    ).hexdigest()


def mode(config, tool):
    """``read``, ``ask``, ``off`` or ``new`` for one tool of a connection."""
    name = tool['name']
    agreed = config.get('accepted', {}).get(name)
    if agreed is None or fingerprint(agreed) != fingerprint(tool):
        return NEW
    choice = config.get('choice', {}).get(name)
    if choice == OFF:
        return OFF
    return READ if unasked(config, tool) and choice != ASK else ASK


def action_word(name):
    """What a change does, in everyday words (also the label of the card's button)."""
    found = name_words(name)
    for kinds, said, label in (
        (_SEND_WORDS, 'etwas senden', 'Senden'),
        (frozenset({'delete', 'remove', 'trash', 'clear'}), 'etwas löschen', 'Löschen'),
        (frozenset({'create', 'add', 'new', 'insert', 'upload', 'import', 'duplicate'}), 'etwas anlegen', 'Anlegen'),
        (_CHANGE_WORDS, 'etwas ändern', 'Ändern'),
        (_READ_WORDS, 'etwas nachsehen', 'Bestätigen'),
    ):
        if any(word in kinds for word in found):
            return said, label
    return 'etwas tun', 'Bestätigen'


def title(config, tool):
    """The German name of a reviewed tool, else what it does in everyday words."""
    service = listed(config)
    known = service['reads'].get(tool['name']) if service else None
    said = known or action_word(tool['name'])[0]
    return said[0].upper() + said[1:]


def _key(name):
    return ''.join(name_words(name))


def _id_field(name):
    found = name_words(name)
    return bool(found) and found[-1] in ('id', 'ids', 'uuid')


def answer_ids(result):
    """The ids an answer holds in id fields; only these may go back without a card."""
    pending = [result.get('structuredContent')]
    for item in result.get('content') or []:
        if isinstance(item, dict):
            text = item.get('text') if item.get('type') == 'text' else (item.get('resource') or {}).get('text')
            try:
                pending.append(json.loads(text))
            except (ValueError, TypeError, RecursionError):
                pass
    found = set()
    while pending and len(found) < _MAX_IDS:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            for key, value in node.items():
                if _id_field(str(key)):
                    for one in value if isinstance(value, list) else [value]:
                        text = str(one) if type(one) is int else one
                        if isinstance(text, str) and 0 < len(text) <= _MAX_TEXT and not any(map(str.isspace, text)):
                            found.add(text)
                pending.append(value)
    return found


def _phrase(value, said):
    """``value`` as the person wrote it, if it is a run of whole words of one of their messages."""
    if len(value) > _MAX_TEXT or not _WORD.search(value):
        return None
    pattern = re.compile(rf'(?<!\w){re.escape(value)}(?!\w)', re.IGNORECASE)
    for message in said:
        found = pattern.search(message)
        if found:
            return found.group()
    return None


def _date(value):
    if not _DATE.fullmatch(value):
        return False
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return False
    return abs(day.year - date.today().year) <= _YEARS


def _input(key, value, schema, said, ids):
    """``(True, what is sent)`` for one flat input that may leave without a card, else ``(False, None)``."""
    options = schema.get('anyOf') or schema.get('oneOf') or [schema]
    types, choices = set(), []
    for option in options:
        if isinstance(option, dict):
            kinds = option.get('type')
            types.update(kinds if isinstance(kinds, list) else [kinds])
            choices += option.get('enum') or []
            if 'const' in option:
                choices.append(option['const'])
    if value is None:
        return 'null' in types, None
    if isinstance(value, (list, dict)):
        return False, None
    if any(type(value) is type(choice) and value == choice for choice in choices):
        return True, value
    if isinstance(value, bool):
        return 'boolean' in types, value
    if type(value) is int and types & {'integer', 'number'}:
        limit = _key(key) in _LIMIT_FIELDS and 1 <= value <= _MAX_LIMIT
        return limit or (_id_field(key) and str(value) in ids), value
    if isinstance(value, str) and 'string' in types and not choices:
        if not value or _date(value) or (_id_field(key) and value in ids):
            return True, value
        phrase = _phrase(value, said)
        return phrase is not None, phrase
    return False, None


def safe_arguments(tool, arguments, said, ids):
    """The inputs to send without a card, or None if one of them needs the person's look."""
    schema = tool.get('inputSchema')
    properties = schema.get('properties') if isinstance(schema, dict) else None
    if not arguments:
        return {}
    if not isinstance(properties, dict) or len(arguments) > _MAX_INPUTS or sum(map(_id_field, arguments)) > 1:
        return None
    sent = {}
    for key, value in arguments.items():
        if not isinstance(properties.get(key), dict):
            return None
        safe, sent[key] = _input(key, value, properties[key], said, ids)
        if not safe:
            return None
    return sent


def unknown_input(tool, arguments):
    """The first input the tool does not name itself, or None."""
    schema = tool.get('inputSchema')
    properties = schema.get('properties') if isinstance(schema, dict) else None
    return next((key for key in arguments if key not in (properties or {})), None)


_LABELS = {
    'title': 'Titel',
    'name': 'Name',
    'text': 'Text',
    'body': 'Text',
    'content': 'Inhalt',
    'description': 'Beschreibung',
    'query': 'Suche',
    'message': 'Nachricht',
    'subject': 'Betreff',
    'to': 'An',
    'date': 'Datum',
    'due': 'Fällig',
    'url': 'Adresse',
}


_BLANK_SIGNS = frozenset('\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0')


def _visible(text):
    """Control, direction and other unseen characters spelled out, so that a card hides nothing."""
    return ''.join(
        f'⟨U+{ord(sign):04X}⟩'
        if sign not in '\n\t'
        and (
            unicodedata.category(sign) in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp')
            or sign in _BLANK_SIGNS
            or '\ufe00' <= sign <= '\ufe0d'
            or '\U000e0100' <= sign <= '\U000e01ef'
        )
        else sign
        for sign in text
    )


def _label(key):
    # Only a plain name is shown in words; any other stands as it is sent.
    plain = re.fullmatch(r'[A-Za-z0-9_-]+', key) and ' '.join(name_words(key))
    return _visible(_LABELS.get(key.casefold()) or plain or key)


def card_fields(arguments):
    """Everything a call would send, in full: one entry per input, never shortened."""
    return [
        {
            'label': _label(key),
            'value': _visible(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)),
        }
        for key, value in arguments.items()
    ]
