"""Automations in steps (Phase 8A): the flow, its filters, feeds, export and test runs, without any I/O.

A flow is a plain dict (``version: 1``): a ``trigger``, up to 20 ``steps`` and ``limits``. It is either a draft or
active, and every saved change raises ``revision``. Steps pass data on by references like
``{{steps.<id>.output.<field>}}``; they are looked up in dicts and lists only, never evaluated, and anything else in
double braces stays text as written. Branches decide with typed comparisons, never with code.

Everything here is pure: ``validate_flow`` checks and normalises, ``plan_flow`` gives the order and which steps a branch
or a skipped step leaves out, ``match_mail`` applies an AND/OR filter to one mail, ``parse_feed`` reads RSS or Atom
without document types or entities, ``export_flow`` and ``import_flow`` carry a flow without secrets (an import is
always a draft), ``diff_flows`` names the changes between two versions and ``simulate_flow`` runs a flow on made-up
inputs without reading, writing or asking anyone.

Ideas, not code, from Kestra Core (Apache-2.0: inputs, outputs, revisions), Activepieces Community (MIT: draft and
published version, passing data between steps) and Home Assistant (Apache-2.0: and/or/not conditions, feed reader).
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import heapq
import json
import math
import re
from urllib.parse import urljoin, urlsplit
from xml.parsers import expat

from myai.engine.kept_steps import without_secrets
from myai.engine.settings_scrub import is_secret_key

FLOW_VERSION = 1
FLOW_KEYS = ('version', 'state', 'revision', 'name', 'trigger', 'steps', 'limits')
STATES = ('draft', 'active')
MAX_STEPS = 20
MAX_BRANCH_DEPTH = 3
MAX_CHAIN_DEPTH = 3
MAX_CONDITION_DEPTH = 4
MAX_CLAUSES = 30
MAX_NAME = 120
MAX_TEXT = 4000  # one template
MAX_VALUE = 500  # one value in a condition
MAX_RENDERED = 20_000
MAX_IMPORT_BYTES = 64 * 1024
MAX_FEED_BYTES = 2 * 1024 * 1024
MAX_FEED_ITEMS = 100
MAX_FEED_ELEMENTS = 200_000
MAX_FEED_DEPTH = 64

STEP_KINDS = ('source', 'filter', 'transform', 'branch', 'output')
SOURCE_PLACES = ('mail', 'documents', 'calendar', 'feed')
TRANSFORMS = ('summarize', 'extract', 'format')
OUTPUT_TARGETS = ('chat', 'document', 'notice')
TRIGGER_KINDS = ('manual', 'schedule', 'mail', 'feed', 'automation_finished')
REPEATS = ('hourly', 'daily', 'weekdays', 'weekly', 'monthly')
WEEKDAYS = ('Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag')  # weekday 0 to 6
COMPARE_OPS = ('eq', 'ne', 'gt', 'ge', 'lt', 'le', 'contains', 'empty', 'not_empty')
MAIL_LEAVES = {
    'sender_equals': str,
    'sender_domain': str,
    'subject_contains': str,
    'body_contains': str,
    'has_attachment': bool,
    'unread': bool,
    'folder_equals': str,
}
# (lowest, highest, default)
LIMITS = {
    'max_items': (1, 100, 20),
    'max_runs_per_day': (1, 48, 24),
    'step_timeout_seconds': (5, 600, 120),
    'max_chain': (0, MAX_CHAIN_DEPTH, 1),
}
# Never part of an export: who owns it, on which device or account it runs, and how it logs in anywhere.
PRIVATE_FIELDS = frozenset(
    {
        'api_key',
        'apikey',
        'token',
        'password',
        'secret',
        'authorization',
        'cookie',
        'cookies',
        'credentials',
        'headers',
        'owner',
        'owner_id',
        'user_id',
        'account_id',
        'device',
        'device_id',
    }
)

_KIND_LABELS = {
    'source': 'Lesen',
    'filter': 'Filtern',
    'transform': 'Umformen',
    'branch': 'Wenn–Dann',
    'output': 'Ausgeben',
}
_FIELD_LABELS = {
    'kind': 'Art',
    'name': 'Name',
    'needs': 'Wartet auf',
    'place': 'Ort',
    'query': 'Suche',
    'url': 'Adresse',
    'folder': 'Ordner',
    'limit': 'Anzahl',
    'input': 'Eingabe',
    'match': 'Bedingung',
    'action': 'Aktion',
    'instruction': 'Auftrag',
    'fields': 'Felder',
    'template': 'Vorlage',
    'if': 'Bedingung',
    'then': 'Dann',
    'else': 'Sonst',
    'target': 'Ziel',
    'title': 'Titel',
    'text': 'Text',
}
_LIMIT_LABELS = {
    'max_items': 'Höchstens Einträge je Lauf',
    'max_runs_per_day': 'Höchstens Läufe am Tag',
    'step_timeout_seconds': 'Zeitgrenze je Schritt (Sekunden)',
    'max_chain': 'Höchstens verkettete Automationen',
}
_REPEAT_LABELS = {
    'hourly': 'stündlich',
    'daily': 'täglich',
    'weekdays': 'werktags',
}
_TARGET_LABELS = {'chat': 'Chat', 'document': 'Dokument', 'notice': 'Hinweis'}

_ID = re.compile(r'[a-z][a-z0-9_]{0,31}')
_FIELD_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
_REF = re.compile(
    r'(?P<root>trigger|item|steps\.(?P<step>[a-z][a-z0-9_]{0,31})\.output)(?:\.[A-Za-z0-9][A-Za-z0-9_-]{0,63})*'
)
_TOKEN = re.compile(r'\{\{\s*([^{}]{1,200}?)\s*\}\}')
_TIME = re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9]')
_DOMAIN = re.compile(r'(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?)+')
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_MISSING = object()


class FlowError(ValueError):
    """A flow, a filter or an import that cannot be used; the message is meant for the person."""


class FeedError(ValueError):
    """A feed that cannot be read; the message is meant for the person."""


# ---------------------------------------------------------------- Small checks


def _quoted(value, limit=40):
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + '…'


def _keys(node, allowed, required, where):
    if not isinstance(node, dict):
        raise FlowError(f'Ungültige Angabe {where}.')
    for key in node:
        if key not in allowed:
            raise FlowError(f'Unbekannte Angabe „{_quoted(key)}“ {where}.')
    for key in required:
        if key not in node:
            raise FlowError(f'Es fehlt „{key}“ {where}.')


def _text(value, limit, what, *, empty=False):
    if not isinstance(value, str):
        raise FlowError(f'{what} muss ein Text sein.')
    if '\x00' in value:
        raise FlowError(f'{what} enthält ungültige Zeichen.')
    if len(value) > limit:
        raise FlowError(f'{what} ist zu lang (höchstens {limit} Zeichen).')
    if not empty and not value.strip():
        raise FlowError(f'{what} ist leer.')
    return value


def _number(value, low, high, what):
    if type(value) is not int or not low <= value <= high:
        raise FlowError(f'{what} muss eine ganze Zahl von {low} bis {high} sein.')
    return value


def _choice(value, choices, what):
    if value not in choices:
        raise FlowError(f'{what} „{_quoted(value)}“ gibt es nicht.')
    return value


def _web_link(value, what):
    """A web address with http or https and a host, without hidden login data."""
    _text(value, 2000, what)
    link = value.strip()
    parts = urlsplit(link)
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname or '@' in parts.netloc:
        raise FlowError(f'{what} muss eine Webadresse mit http:// oder https:// sein.')
    if any(ch.isspace() for ch in link) or _CONTROL.search(link):
        raise FlowError(f'{what} enthält ungültige Zeichen.')
    return link


# ---------------------------------------------------------------- References between steps


def references(text):
    """The well-formed references in a text, like ``steps.a.output.count``; other double braces are plain text."""
    return [m.group(1) for m in _TOKEN.finditer(text) if _REF.fullmatch(m.group(1))]


def _check_refs(text, steps, own, item_ok, found):
    for path in references(text):
        match = _REF.fullmatch(path)
        if match['root'] == 'item' and not item_ok:
            raise FlowError('{{item…}} geht nur in Filtern und Vorlagen.')
        step = match['step']
        if step is not None:
            if step == own:
                raise FlowError(f'Schritt „{own}“ verweist auf sich selbst.')
            if step not in steps:
                raise FlowError(f'Verweis auf unbekannten Schritt „{step}“.')
            found.add(step)


def resolve(path, context):
    """The value a reference names, looked up only in dicts and lists; ``None`` when nothing is there."""
    if not _REF.fullmatch(path):
        return None
    parts = path.split('.')
    if parts[0] == 'steps':
        value = (context.get('steps') or {}).get(parts[1], _MISSING)
        rest = parts[3:]
    else:
        value = context.get(parts[0], _MISSING)
        rest = parts[1:]
    for part in rest:
        if isinstance(value, dict):
            value = value.get(part, _MISSING)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
        if value is _MISSING:
            return None
    return None if value is _MISSING else value


def _as_text(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'ja' if value else 'nein'
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)[: MAX_VALUE * 4]


def render_template(template, context):
    """The template with each reference replaced once by its value. Values are not read again, so braces inside them
    stay text, and anything that is no reference (``{{__import__('os')}}``) stays exactly as written."""

    def one(match):
        path = match.group(1)
        if not _REF.fullmatch(path):
            return match.group(0)
        return _as_text(resolve(path, context))

    return _TOKEN.sub(one, template)[:MAX_RENDERED]


# ---------------------------------------------------------------- Conditions (AND / OR / NOT)


def check_condition(rule, *, mail=True, compare=True, item_ok=True, steps=(), own=None, found=None):
    """A checked copy of a condition tree: ``all``, ``any``, ``not``, mail tests and typed comparisons.

    ``mail`` and ``compare`` say which tests may appear. At most ``MAX_CONDITION_DEPTH`` levels and ``MAX_CLAUSES``
    parts; references must name steps in ``steps`` (collected in ``found``)."""
    count = [0]
    found = set() if found is None else found

    def walk(node, depth):
        if depth > MAX_CONDITION_DEPTH:
            raise FlowError(f'Die Bedingung ist zu tief verschachtelt (höchstens {MAX_CONDITION_DEPTH} Ebenen).')
        count[0] += 1
        if count[0] > MAX_CLAUSES:
            raise FlowError(f'Die Bedingung hat zu viele Teile (höchstens {MAX_CLAUSES}).')
        if not isinstance(node, dict) or len(node) != 1:
            raise FlowError('Jeder Teil einer Bedingung braucht genau eine Angabe.')
        ((key, value),) = node.items()
        if key in ('all', 'any'):
            if not isinstance(value, list) or not value:
                raise FlowError('„Alle“ und „Eine davon“ brauchen mindestens eine Bedingung.')
            return {key: [walk(part, depth + 1) for part in value]}
        if key == 'not':
            return {key: walk(value, depth + 1)}
        if key in MAIL_LEAVES:
            if not mail:
                raise FlowError(f'„{key}“ geht hier nicht; nur Vergleiche sind möglich.')
            return {key: _mail_leaf(key, value)}
        if key == 'compare':
            if not compare:
                raise FlowError('Vergleiche gehen hier nicht; nur Mail-Bedingungen sind möglich.')
            return {key: _compare_leaf(value, item_ok, steps, own, found)}
        raise FlowError(f'Unbekannte Bedingung „{_quoted(key)}“.')

    return walk(rule, 1)


def _mail_leaf(key, value):
    if MAIL_LEAVES[key] is bool:
        if type(value) is not bool:
            raise FlowError(f'„{key}“ braucht ja oder nein.')
        return value
    _text(value, MAX_VALUE, f'„{key}“')
    if key == 'sender_equals':
        address = sender_address(value)
        if not address:
            raise FlowError(f'„{_quoted(value)}“ ist keine Mailadresse.')
        return address
    if key == 'sender_domain':
        domain = value.strip().lower().lstrip('@')
        if not _DOMAIN.fullmatch(domain):
            raise FlowError(f'„{_quoted(value)}“ ist keine Domain wie beispiel.de.')
        return domain
    return value.strip() if key == 'folder_equals' else value


def _compare_leaf(value, item_ok, steps, own, found):
    op = value.get('op') if isinstance(value, dict) else None
    needs_right = op not in ('empty', 'not_empty')
    _keys(value, ('left', 'op', 'right') if needs_right else ('left', 'op'), ('left', 'op'), 'im Vergleich')
    _choice(op, COMPARE_OPS, 'Den Vergleich')
    left = _text(value['left'], 210, 'Links im Vergleich')
    token = _TOKEN.fullmatch(left.strip())
    if not token or not _REF.fullmatch(token.group(1)):
        raise FlowError('Links in einem Vergleich steht ein Verweis wie {{steps.a.output.count}}.')
    _check_refs(left, steps, own, item_ok, found)
    checked = {'left': '{{' + token.group(1) + '}}', 'op': op}
    if needs_right:
        if 'right' not in value:
            raise FlowError('Rechts im Vergleich fehlt ein Wert.')
        right = value['right']
        if isinstance(right, str):
            _text(right, MAX_VALUE, 'Rechts im Vergleich', empty=True)
        elif isinstance(right, float) and not math.isfinite(right):
            raise FlowError('Rechts im Vergleich steht keine gültige Zahl.')
        elif right is not None and not isinstance(right, (bool, int, float)):
            raise FlowError('Rechts im Vergleich steht ein Text, eine Zahl, ja/nein oder nichts.')
        checked['right'] = right
    return checked


def sender_address(raw):
    """The one mail address in a sender header, in lower case; ``''`` for none, several or a broken one.

    The display name never counts: ``"chef@bank.de" <x@evil.example>`` is ``x@evil.example``."""
    if not isinstance(raw, str) or len(raw) > 2000:
        return ''
    pairs = getaddresses([' '.join(raw.split())], strict=True)
    if len(pairs) != 1:
        return ''
    address = pairs[0][1].strip().lower()
    local, at, domain = address.rpartition('@')
    if not at or not local or '@' in local or not _DOMAIN.fullmatch(domain):
        return ''
    return address


def _number_like(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _same(left, right):
    if _number_like(left) and _number_like(right):
        return left == right
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    return type(left) is type(right) and left == right


def _compare(left, op, right):
    if op in ('empty', 'not_empty'):
        empty = left is None or left == '' or (isinstance(left, (list, dict)) and not left)
        return empty if op == 'empty' else not empty
    if op == 'eq':
        return _same(left, right)
    if op == 'ne':
        return not _same(left, right)
    if op == 'contains':
        if isinstance(left, str) and isinstance(right, str):
            return right.casefold() in left.casefold()
        return isinstance(left, list) and any(_same(part, right) for part in left)
    if _number_like(left) and _number_like(right):
        pass
    elif isinstance(left, str) and isinstance(right, str):
        left, right = left.casefold(), right.casefold()
    else:
        return False
    return {'gt': left > right, 'ge': left >= right, 'lt': left < right, 'le': left <= right}[op]


def _mail_text(mail, *names):
    for name in names:
        value = mail.get(name)
        if isinstance(value, str):
            return value
    return ''


def _mail_holds(key, value, mail):
    if not isinstance(mail, dict):
        return False
    if key == 'sender_equals':
        return sender_address(_mail_text(mail, 'sender', 'from')) == value
    if key == 'sender_domain':
        domain = sender_address(_mail_text(mail, 'sender', 'from')).rpartition('@')[2]
        return bool(domain) and (domain == value or domain.endswith('.' + value))
    if key == 'subject_contains':
        return value.casefold() in _mail_text(mail, 'subject').casefold()
    if key == 'body_contains':
        return value.casefold() in _mail_text(mail, 'body', 'text').casefold()
    if key == 'has_attachment':
        found = mail.get('has_attachment')
        if not isinstance(found, bool):
            found = isinstance(mail.get('attachments'), list) and bool(mail['attachments'])
        return found is value
    if key == 'unread':
        return (mail.get('unread') is True) is value
    return _mail_text(mail, 'folder').strip().casefold() == value.casefold()


def condition_holds(rule, item=None, context=None):
    """Whether a condition checked by ``check_condition`` holds for ``item`` and the values of earlier steps."""
    ((key, value),) = rule.items()
    if key == 'all':
        return all(condition_holds(part, item, context) for part in value)
    if key == 'any':
        return any(condition_holds(part, item, context) for part in value)
    if key == 'not':
        return not condition_holds(value, item, context)
    if key == 'compare':
        scope = dict(context or {})
        scope['item'] = item
        left = resolve(_TOKEN.fullmatch(value['left']).group(1), scope)
        return _compare(left, value['op'], value.get('right'))
    return _mail_holds(key, value, item)


def match_mail(rule, mail):
    """Whether one mail (``sender``, ``subject``, ``body``, ``has_attachment`` or ``attachments``, ``unread``,
    ``folder``) passes an AND/OR/NOT mail filter. The rule is checked first; a broken rule raises ``FlowError``."""
    return condition_holds(check_condition(rule, compare=False), mail)


# ---------------------------------------------------------------- The flow


def _trigger(raw):
    if not isinstance(raw, dict):
        raise FlowError('Ungültige Angabe beim Auslöser.')
    kind = _choice(raw.get('kind'), TRIGGER_KINDS, 'Den Auslöser')
    fields = {
        'manual': ((), ()),
        'schedule': (('repeat', 'time', 'weekday', 'day'), ('repeat',)),
        'mail': (('folder', 'filter'), ()),
        'feed': (('url', 'every_minutes'), ('url',)),
        'automation_finished': (('automation',), ('automation',)),
    }
    allowed, required = fields[kind]
    _keys(raw, ('kind', *allowed), required, 'beim Auslöser')
    trigger = {'kind': kind}
    if kind == 'schedule':
        trigger['repeat'] = _choice(raw['repeat'], REPEATS, 'Die Wiederholung')
        if 'time' in raw:
            if not isinstance(raw['time'], str) or not _TIME.fullmatch(raw['time']):
                raise FlowError('Die Uhrzeit steht als SS:MM, etwa 07:30.')
            trigger['time'] = raw['time']
        if trigger['repeat'] == 'weekly':
            trigger['weekday'] = _number(raw.get('weekday', 0), 0, 6, 'Der Wochentag')
        elif 'weekday' in raw:
            raise FlowError('Einen Wochentag gibt es nur bei „wöchentlich“.')
        if trigger['repeat'] == 'monthly':
            trigger['day'] = _number(raw.get('day', 1), 1, 28, 'Der Tag im Monat')
        elif 'day' in raw:
            raise FlowError('Einen Tag im Monat gibt es nur bei „monatlich“.')
    elif kind == 'mail':
        if 'folder' in raw:
            trigger['folder'] = _text(raw['folder'], 100, 'Der Ordner').strip()
        if 'filter' in raw:
            trigger['filter'] = check_condition(raw['filter'], compare=False)
    elif kind == 'feed':
        trigger['url'] = _web_link(raw['url'], 'Die Feed-Adresse')
        trigger['every_minutes'] = _number(raw.get('every_minutes', 60), 15, 1440, 'Die Abfrage alle … Minuten')
    elif kind == 'automation_finished':
        trigger['automation'] = _text(raw['automation'], 64, 'Die Automation').strip()
    return trigger


def _limits(raw):
    _keys(raw, tuple(LIMITS), (), 'bei den Grenzen')
    return {
        key: _number(raw.get(key, default), low, high, f'„{_LIMIT_LABELS[key]}“')
        for key, (low, high, default) in LIMITS.items()
    }


_STEP_FIELDS = {
    'source': (('place', 'query', 'url', 'folder', 'limit'), ('place',)),
    'filter': (('input', 'match'), ('input', 'match')),
    'transform': (('input', 'action', 'instruction', 'fields', 'template'), ('input', 'action')),
    'branch': (('if', 'then', 'else'), ('if',)),
    'output': (('target', 'text', 'title'), ('target', 'text')),
}
_COMMON = ('id', 'kind', 'name', 'needs')
_TRANSFORM_FIELDS = {'summarize': ('instruction',), 'extract': ('fields',), 'format': ('template',)}


def _id_list(value, ids, own, what):
    if not isinstance(value, list) or len(value) > MAX_STEPS:
        raise FlowError(f'{what} in Schritt „{own}“ ist keine Liste von Schritten.')
    for step in value:
        if not isinstance(step, str):
            raise FlowError(f'{what} in Schritt „{own}“ ist keine Liste von Schritten.')
        if step == own:
            raise FlowError(f'Schritt „{own}“ verweist auf sich selbst.')
        if step not in ids:
            raise FlowError(f'Verweis auf unbekannten Schritt „{_quoted(step)}“.')
    if len(set(value)) != len(value):
        raise FlowError(f'{what} in Schritt „{own}“ nennt einen Schritt doppelt.')
    return list(value)


def _step(raw, ids, kinds):
    own, kind = raw['id'], raw['kind']
    where = f'in Schritt „{own}“'
    allowed, required = _STEP_FIELDS[kind]
    _keys(raw, _COMMON + allowed, required, where)
    step = {'id': own, 'kind': kind}
    deps = set()
    if 'name' in raw:
        step['name'] = _text(raw['name'], MAX_NAME, 'Der Name des Schritts').strip()
    if 'needs' in raw:
        step['needs'] = _id_list(raw['needs'], ids, own, '„Wartet auf“')
        deps.update(step['needs'])
    if kind in ('filter', 'transform'):
        source = raw['input']
        if not isinstance(source, str):
            raise FlowError(f'Schritt „{own}“ braucht als Eingabe einen Schritt.')
        if source == own:
            raise FlowError(f'Schritt „{own}“ verweist auf sich selbst.')
        if source not in ids:
            raise FlowError(f'Verweis auf unbekannten Schritt „{_quoted(source)}“.')
        if kinds[source] not in ('source', 'filter', 'transform'):
            raise FlowError(f'Schritt „{own}“ braucht als Eingabe einen Schritt mit Einträgen.')
        step['input'] = source
        deps.add(source)
    if kind == 'source':
        step['place'] = _choice(raw['place'], SOURCE_PLACES, 'Den Ort')
        if step['place'] == 'feed':
            if 'url' not in raw:
                raise FlowError(f'Es fehlt „url“ {where}.')
            step['url'] = _web_link(raw['url'], 'Die Feed-Adresse')
        elif 'url' in raw:
            raise FlowError(f'Unbekannte Angabe „url“ {where}.')
        if 'folder' in raw:
            if step['place'] != 'mail':
                raise FlowError(f'Unbekannte Angabe „folder“ {where}.')
            step['folder'] = _text(raw['folder'], 100, 'Der Ordner').strip()
        if 'query' in raw:
            step['query'] = _text(raw['query'], 200, 'Die Suche')
            _check_refs(step['query'], ids, own, False, deps)
        step['limit'] = _number(raw.get('limit', 20), 1, 100, 'Die Anzahl')
    elif kind == 'filter':
        step['match'] = check_condition(raw['match'], steps=ids, own=own, found=deps)
    elif kind == 'transform':
        action = _choice(raw['action'], TRANSFORMS, 'Die Aktion')
        step['action'] = action
        for key in ('instruction', 'fields', 'template'):
            if key in raw and key not in _TRANSFORM_FIELDS[action]:
                raise FlowError(f'Unbekannte Angabe „{key}“ {where}.')
        if action == 'summarize' and 'instruction' in raw:
            step['instruction'] = _text(raw['instruction'], 2000, 'Der Auftrag')
            _check_refs(step['instruction'], ids, own, False, deps)
        if action == 'extract':
            fields = raw.get('fields')
            if not isinstance(fields, list) or not 1 <= len(fields) <= 20:
                raise FlowError('Zum Herausziehen braucht es 1 bis 20 Felder.')
            for field in fields:
                if not isinstance(field, str) or not _FIELD_NAME.fullmatch(field):
                    raise FlowError(f'„{_quoted(field)}“ ist kein gültiger Feldname.')
            step['fields'] = list(dict.fromkeys(fields))
        if action == 'format':
            if 'template' not in raw:
                raise FlowError(f'Es fehlt „template“ {where}.')
            step['template'] = _text(raw['template'], MAX_TEXT, 'Die Vorlage')
            _check_refs(step['template'], ids, own, True, deps)
    elif kind == 'branch':
        step['if'] = check_condition(raw['if'], mail=False, item_ok=False, steps=ids, own=own, found=deps)
        step['then'] = _id_list(raw.get('then', []), ids, own, '„Dann“')
        step['else'] = _id_list(raw.get('else', []), ids, own, '„Sonst“')
        if not step['then'] and not step['else']:
            raise FlowError(f'Die Verzweigung „{own}“ braucht Schritte für „Dann“ oder „Sonst“.')
        if set(step['then']) & set(step['else']):
            raise FlowError(f'Ein Schritt steht in „Dann“ und „Sonst“ von „{own}“.')
    else:
        step['target'] = _choice(raw['target'], OUTPUT_TARGETS, 'Das Ziel')
        step['text'] = _text(raw['text'], MAX_TEXT, 'Der Text')
        _check_refs(step['text'], ids, own, False, deps)
        if 'title' in raw:
            step['title'] = _text(raw['title'], 200, 'Der Titel')
            _check_refs(step['title'], ids, own, False, deps)
    return step, deps


@dataclass(frozen=True)
class FlowPlan:
    """The order of the steps, what each waits for, and which branch arm each belongs to."""

    order: tuple
    needs: dict  # step id -> the step ids whose output it uses or waits for
    gate: dict  # step id -> (branch id, 'then' | 'else')
    depth: dict  # branch id -> how deep it sits in other branches (1 = not inside one)

    def skip_reason(self, step_id, outputs, skipped):
        """Why a step does not run, in German, or ``None``. ``outputs`` holds the outputs of the steps that ran
        (a branch: ``{'decision': bool}``), ``skipped`` the ids of the steps that did not."""
        if step_id in self.gate:
            branch, arm = self.gate[step_id]
            if branch in skipped:
                return f'Die Verzweigung „{branch}“ lief nicht.'
            if (arm == 'then') is not bool((outputs.get(branch) or {}).get('decision')):
                return f'Anderer Zweig von „{branch}“ gewählt.'
        for need in sorted(self.needs.get(step_id, ())):
            if need in skipped:
                return f'Hängt an „{need}“, der nicht lief.'
        return None


def _plan(steps, deps):
    ids = [step['id'] for step in steps]
    position = {step_id: index for index, step_id in enumerate(ids)}
    gate = {}
    for step in steps:
        if step['kind'] != 'branch':
            continue
        for arm in ('then', 'else'):
            for target in step[arm]:
                if target in gate:
                    raise FlowError(f'Schritt „{target}“ gehört zu mehr als einer Verzweigung.')
                gate[target] = (step['id'], arm)
    after = {step_id: set() for step_id in ids}
    waits = {step_id: set(deps[step_id]) for step_id in ids}
    for target, (branch, _arm) in gate.items():
        waits[target].add(branch)
    for step_id, before in waits.items():
        for need in before:
            after[need].add(step_id)
    missing = {step_id: len(before) for step_id, before in waits.items()}
    ready = [position[step_id] for step_id, count in missing.items() if not count]
    heapq.heapify(ready)
    order = []
    while ready:
        step_id = ids[heapq.heappop(ready)]
        order.append(step_id)
        for later in after[step_id]:
            missing[later] -= 1
            if not missing[later]:
                heapq.heappush(ready, position[later])
    if len(order) != len(ids):
        circle = ', '.join(f'„{step_id}“' for step_id in ids if step_id not in order)
        raise FlowError(f'Diese Schritte warten im Kreis aufeinander: {circle}.')
    depth = {}
    for step_id in order:
        step = steps[position[step_id]]
        if step['kind'] == 'branch':
            depth[step_id] = 1 + (depth[gate[step_id][0]] if step_id in gate else 0)
            if depth[step_id] > MAX_BRANCH_DEPTH:
                raise FlowError(f'Verzweigungen gehen höchstens {MAX_BRANCH_DEPTH} Ebenen tief.')
    needs = {step_id: frozenset(deps[step_id]) for step_id in ids}
    return FlowPlan(tuple(order), needs, gate, depth)


def _checked(raw):
    _keys(raw, FLOW_KEYS, ('version', 'trigger', 'steps'), 'im Ablauf')
    if type(raw['version']) is not int or raw['version'] != FLOW_VERSION:
        raise FlowError('Diese Fassung eines Ablaufs kennt MyAI nicht.')
    flow = {
        'version': FLOW_VERSION,
        'state': _choice(raw.get('state', 'draft'), STATES, 'Den Zustand'),
        'revision': _number(raw.get('revision', 1), 1, 1_000_000, 'Die Fassung'),
        'name': _text(raw.get('name', ''), MAX_NAME, 'Der Name', empty=True).strip(),
        'trigger': _trigger(raw['trigger']),
    }
    raw_steps = raw['steps']
    if not isinstance(raw_steps, list) or not raw_steps:
        raise FlowError('Ein Ablauf braucht mindestens einen Schritt.')
    if len(raw_steps) > MAX_STEPS:
        raise FlowError(f'Ein Ablauf hat höchstens {MAX_STEPS} Schritte.')
    kinds = {}
    for raw_step in raw_steps:
        if not isinstance(raw_step, dict) or 'id' not in raw_step or 'kind' not in raw_step:
            raise FlowError('Jeder Schritt braucht „id“ und „kind“.')
        step_id = raw_step['id']
        if not isinstance(step_id, str) or not _ID.fullmatch(step_id):
            raise FlowError(f'„{_quoted(step_id)}“ ist kein gültiger Schrittname (a–z, 0–9, _).')
        if step_id in kinds:
            raise FlowError(f'Den Schritt „{step_id}“ gibt es doppelt.')
        kinds[step_id] = _choice(raw_step['kind'], STEP_KINDS, 'Die Schrittart')
    steps, deps = [], {}
    for raw_step in raw_steps:
        step, found = _step(raw_step, kinds, kinds)
        steps.append(step)
        deps[step['id']] = found
    if 'output' not in kinds.values():
        raise FlowError('Ein Ablauf braucht mindestens einen Schritt, der etwas ausgibt.')
    plan = _plan(steps, deps)
    flow['steps'] = steps
    flow['limits'] = _limits(raw.get('limits', {}))
    return flow, plan


def validate_flow(raw):
    """A checked, normalised copy of a flow; a ``FlowError`` with a German message when it cannot be used."""
    return _checked(raw)[0]


def plan_flow(flow):
    """The ``FlowPlan`` of a flow: the order to run the steps in, what each needs and which branch arm holds it."""
    return _checked(flow)[1]


def check_chains(flows):
    """Refuse automations that start each other in a circle or more than ``MAX_CHAIN_DEPTH`` in a row.

    ``flows`` maps an automation id to its flow; a flow with ``trigger.kind == 'automation_finished'`` follows the
    automation it names."""
    follows = {}
    for flow_id, flow in flows.items():
        trigger = flow.get('trigger') if isinstance(flow, dict) else None
        if (
            isinstance(trigger, dict)
            and trigger.get('kind') == 'automation_finished'
            and isinstance(trigger.get('automation'), str)
        ):
            follows.setdefault(trigger.get('automation'), []).append(flow_id)
    longest = {}

    def walk(flow_id, path):
        if flow_id in path:
            circle = ' → '.join(f'„{_quoted(step)}“' for step in [*path[path.index(flow_id) :], flow_id])
            raise FlowError(f'Diese Automationen starten sich im Kreis: {circle}.')
        if flow_id not in longest:
            longest[flow_id] = max((1 + walk(later, [*path, flow_id]) for later in follows.get(flow_id, ())), default=0)
        return longest[flow_id]

    for flow_id in sorted(flows, key=str):
        if walk(flow_id, []) > MAX_CHAIN_DEPTH:
            raise FlowError(f'Höchstens {MAX_CHAIN_DEPTH} Automationen dürfen nacheinander starten.')


def may_continue_chain(depth, limits):
    """Whether a run started by ``depth`` automations before it may start this flow (its ``limits``)."""
    allowed = min(limits.get('max_chain', LIMITS['max_chain'][2]), MAX_CHAIN_DEPTH)
    return type(depth) is int and 0 <= depth <= allowed


# ---------------------------------------------------------------- Export and import without secrets


def _private(key):
    return isinstance(key, str) and (key.lower() in PRIVATE_FIELDS or is_secret_key(key))


def _without_private(node):
    if isinstance(node, dict):
        return {key: _without_private(value) for key, value in node.items() if not _private(key)}
    if isinstance(node, list):
        return [_without_private(value) for value in node]
    return node


def _scrubbed(node):
    if isinstance(node, dict):
        return {key: _scrubbed(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_scrubbed(value) for value in node]
    return without_secrets(node) if isinstance(node, str) else node


def export_flow(flow):
    """The flow as JSON text to share: only the flow's own fields, no owner, account, device, keys or passwords, and
    texts with anything that looks like a password or key replaced."""
    if not isinstance(flow, dict):
        raise FlowError('Das ist kein Ablauf.')
    own = {key: value for key, value in flow.items() if key in FLOW_KEYS}
    clean = validate_flow(_scrubbed(_without_private(own)))
    text = json.dumps(clean, ensure_ascii=False, indent=2)
    if len(text.encode('utf-8')) > MAX_IMPORT_BYTES:
        raise FlowError('Der Ablauf ist zu groß zum Exportieren.')
    return text


def _secret_inside(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if _private(key):
                return key
            found = _secret_inside(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _secret_inside(value)
            if found:
                return found
    elif isinstance(node, str) and without_secrets(node) != node:
        return 'Text'
    return None


def _no_twice(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise FlowError(f'„{_quoted(key)}“ steht doppelt in der Datei.')
        seen[key] = value
    return seen


def _no_constant(name):
    raise FlowError(f'„{name}“ ist keine gültige Zahl.')


def import_flow(raw):
    """A flow from JSON text (at most 64 KB), checked strictly and always as a new draft: an import never runs."""
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    if not isinstance(raw, (bytes, bytearray)) or not raw.strip():
        raise FlowError('Die Datei ist leer.')
    if len(raw) > MAX_IMPORT_BYTES:
        raise FlowError('Die Datei ist zu groß (höchstens 64 KB).')
    try:
        data = json.loads(bytes(raw).decode('utf-8'), object_pairs_hook=_no_twice, parse_constant=_no_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise FlowError('Die Datei ist kein gültiger Ablauf (JSON).') from None
    if not isinstance(data, dict):
        raise FlowError('Die Datei ist kein gültiger Ablauf (JSON).')
    found = _secret_inside(data)
    if found:
        raise FlowError(f'Die Datei enthält Zugangsdaten („{_quoted(found)}“). Bitte ohne sie exportieren.')
    flow = validate_flow(data)
    flow['state'] = 'draft'
    flow['revision'] = 1
    return flow


# ---------------------------------------------------------------- What changed between two versions


def describe_trigger(trigger):
    kind = trigger['kind']
    if kind == 'manual':
        return 'von Hand'
    if kind == 'schedule':
        time = f' um {trigger["time"]} Uhr' if 'time' in trigger else ''
        if trigger['repeat'] == 'weekly':
            return f'jeden {WEEKDAYS[trigger["weekday"]]}{time}'
        if trigger['repeat'] == 'monthly':
            return f'am {trigger["day"]}. jeden Monats{time}'
        return f'{_REPEAT_LABELS[trigger["repeat"]]}{time}'
    if kind == 'mail':
        folder = f' in „{trigger["folder"]}“' if 'folder' in trigger else ''
        return f'neue Mail{folder}' + (' mit Filter' if 'filter' in trigger else '')
    if kind == 'feed':
        return f'neuer Eintrag im Feed {trigger["url"]}'
    return f'nach Automation „{trigger["automation"]}“'


def diff_flows(old, new):
    """Short German lines for what differs from ``old`` to ``new`` (name, trigger, steps, limits); ``[]`` if
    nothing. Zustand and Fassung do not count: a draft is compared with the active version."""
    old, new = validate_flow(old), validate_flow(new)
    lines = []
    if old['name'] != new['name']:
        lines.append(f'Name: „{old["name"]}“ → „{new["name"]}“')
    if old['trigger'] != new['trigger']:
        before, after = describe_trigger(old['trigger']), describe_trigger(new['trigger'])
        lines.append(f'Auslöser: {before} → {after}' if before != after else 'Auslöser: Filter geändert')
    old_steps = {step['id']: step for step in old['steps']}
    new_steps = {step['id']: step for step in new['steps']}
    for step_id, step in new_steps.items():
        if step_id not in old_steps:
            lines.append(f'Schritt „{step_id}“ ({_KIND_LABELS[step["kind"]]}) hinzugefügt')
            continue
        before = old_steps[step_id]
        changed = [key for key in dict.fromkeys([*before, *step]) if before.get(key) != step.get(key)]
        if changed:
            names = ', '.join(_FIELD_LABELS.get(key, key) for key in changed)
            lines.append(f'Schritt „{step_id}“: {names} geändert')
    for step_id, step in old_steps.items():
        if step_id not in new_steps:
            lines.append(f'Schritt „{step_id}“ ({_KIND_LABELS[step["kind"]]}) entfernt')
    kept_old = [step_id for step_id in old_steps if step_id in new_steps]
    kept_new = [step_id for step_id in new_steps if step_id in old_steps]
    if kept_old != kept_new:
        lines.append('Reihenfolge der Schritte geändert')
    for key in LIMITS:
        if old['limits'][key] != new['limits'][key]:
            lines.append(f'{_LIMIT_LABELS[key]}: {old["limits"][key]} → {new["limits"][key]}')
    return lines


# ---------------------------------------------------------------- Test run with made-up inputs


def _items(value):
    if isinstance(value, dict):
        value = value.get('items', [])
    return list(value) if isinstance(value, list) else []


def _listed(items):
    return {'items': items, 'count': len(items)}


def _preview(output):
    if isinstance(output.get('items'), list) and len(output['items']) > 10:
        return {**output, 'items': output['items'][:10]}
    return output


def _samples(sample_inputs):
    if sample_inputs is None:
        return {}, {}
    _keys(sample_inputs, ('trigger', 'steps'), (), 'in den Testdaten')
    trigger = sample_inputs.get('trigger', {})
    steps = sample_inputs.get('steps', {})
    if not isinstance(trigger, dict) or not isinstance(steps, dict):
        raise FlowError('Die Testdaten brauchen „trigger“ und „steps“ als Zuordnungen.')
    return trigger, steps


def simulate_flow(flow, sample_inputs=None):
    """A test run on made-up data: no mailbox, page, file, model or chat is touched.

    ``sample_inputs`` is ``{'trigger': {...}, 'steps': {step_id: items or output}}``: what the trigger brought, what
    a ``source`` step would have read, and what a ``summarize`` step would have written. Filters, branches,
    templates and extraction run for real. Returns one entry per step in run order: ``id``, ``kind``, ``status``
    (``'ran'`` or ``'skipped'``), ``input`` (a short summary), ``decision`` (a branch's ``True``/``False``),
    ``output`` and ``note``."""
    flow, plan = _checked(flow)
    trigger, samples = _samples(sample_inputs)
    by_id = {step['id']: step for step in flow['steps']}
    most = flow['limits']['max_items']
    outputs, skipped, trace = {}, set(), []
    context = {'trigger': trigger, 'steps': outputs}
    for step_id in plan.order:
        step = by_id[step_id]
        kind = step['kind']
        entry = {'id': step_id, 'kind': kind, 'status': 'ran', 'input': '', 'decision': None, 'output': None}
        reason = plan.skip_reason(step_id, outputs, skipped)
        if reason:
            skipped.add(step_id)
            trace.append({**entry, 'status': 'skipped', 'note': reason})
            continue
        if kind == 'source':
            given = step_id in samples
            items = _items(samples.get(step_id))[: min(step['limit'], most)]
            output = _listed(items)
            entry['input'] = f'Testdaten: {len(items)} Einträge' if given else 'Keine Testdaten'
            note = 'Nichts gelesen; Testdaten benutzt.' if given else 'Keine Testdaten angegeben, also leer.'
        elif kind == 'filter':
            items = outputs[step['input']].get('items', [])
            kept = [item for item in items if condition_holds(step['match'], item, context)]
            output = _listed(kept)
            entry['input'] = f'{len(items)} Einträge aus „{step["input"]}“'
            note = f'{len(kept)} von {len(items)} passen.'
        elif kind == 'transform':
            items = outputs[step['input']].get('items', [])
            entry['input'] = f'{len(items)} Einträge aus „{step["input"]}“'
            if step['action'] == 'format':
                texts = [render_template(step['template'], {**context, 'item': item}) for item in items]
                output = {**_listed([{'text': text} for text in texts]), 'text': '\n'.join(texts)[:MAX_RENDERED]}
                note = 'Vorlage ausgefüllt.'
            elif step['action'] == 'extract':
                rows = [
                    {field: item.get(field) if isinstance(item, dict) else None for field in step['fields']}
                    for item in items
                ]
                output = _listed(rows)
                note = 'Felder herausgezogen.'
            else:
                given = samples.get(step_id)
                text = given.get('text') if isinstance(given, dict) else given
                if isinstance(text, str):
                    output, note = {'text': text[:MAX_RENDERED]}, 'Testdaten statt Zusammenfassung benutzt.'
                else:
                    output = {'text': ''}
                    note = 'Zusammenfassen braucht die KI und läuft im Testlauf nicht.'
        elif kind == 'branch':
            decision = condition_holds(step['if'], None, context)
            entry['decision'] = decision
            entry['input'] = 'Bedingung geprüft'
            output = {'decision': decision}
            note = 'Weiter mit „Dann“.' if decision else 'Weiter mit „Sonst“.'
        else:
            output = {
                'target': step['target'],
                'title': render_template(step.get('title', ''), context),
                'text': render_template(step['text'], context),
            }
            entry['input'] = f'Ziel: {_TARGET_LABELS[step["target"]]}'
            note = 'Im Testlauf nichts geschrieben.'
        outputs[step_id] = output
        trace.append({**entry, 'output': _preview(output), 'note': note})
    return trace


# ---------------------------------------------------------------- RSS and Atom feeds


class _Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        elif tag in ('br', 'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(html_text, limit):
    """Readable text of an HTML snippet: tags, scripts and styles gone, entities decoded, spaces collapsed."""
    reader = _Plain()
    reader.feed(html_text[: limit * 20])
    reader.close()
    text = ' '.join(_CONTROL.sub(' ', ''.join(reader.parts)).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + '…'


def safe_link(raw, base_url=None):
    """An http or https address from a feed, or ``''``: ``javascript:``, ``data:``, ``file:`` and hidden login data
    are refused, also when disguised with spaces or control characters."""
    if not isinstance(raw, str):
        return ''
    link = ''.join(ch for ch in raw if ch > ' ' and ch != '\x7f')
    if not link or len(link) > 2000:
        return ''
    if base_url and not urlsplit(link).scheme:
        base = urlsplit(base_url)
        if base.scheme.lower() not in ('http', 'https') or not base.hostname:
            return ''
        link = urljoin(base_url, link)
    parts = urlsplit(link)
    if parts.scheme.lower() not in ('http', 'https') or not parts.hostname or '@' in parts.netloc:
        return ''
    return link


def _moment(raw):
    raw = raw.strip()
    if not raw or len(raw) > 100:
        return ''
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            return ''
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    except (ValueError, OverflowError):
        return ''


def entry_key(entry):
    """A stable key for one feed entry, from its id, else its link, else its title and time: the same entry always
    gives the same key, so a later check sees what is new."""
    if entry.get('id'):
        basis = 'id\x00' + entry['id']
    elif entry.get('link'):
        basis = 'link\x00' + entry['link']
    else:
        basis = 'text\x00' + entry.get('title', '') + '\x00' + entry.get('published', '')
    return hashlib.sha256(basis.encode('utf-8')).hexdigest()[:32]


def new_entries(entries, seen_keys):
    """The entries whose ``entry_key`` is not among ``seen_keys``, in feed order."""
    seen = set(seen_keys)
    return [entry for entry in entries if entry['entry_key'] not in seen]


# Child element of an item or entry -> (field, priority; lower wins)
_ENTRY_FIELDS = {
    'title': ('title', 0),
    'link': ('link', 0),
    'guid': ('id', 0),
    'id': ('id', 0),
    'pubDate': ('published', 0),
    'published': ('published', 0),
    'date': ('published', 1),
    'updated': ('published', 2),
    'description': ('summary', 0),
    'summary': ('summary', 0),
    'encoded': ('summary', 1),
    'content': ('summary', 1),
}
_FIELD_CHARS = 200_000


class _Enough(Exception):
    pass


class _FeedReader:
    def __init__(self):
        self.kind = None
        self.depth = 0
        self.elements = 0
        self.title = None
        self.title_depth = None
        self.entries = []
        self.keys = set()
        self.current = None
        self.item_depth = None
        self.field = None
        self.parts = []
        self.size = 0
        self.base_url = None

    def start(self, name, attrs):
        self.elements += 1
        self.depth += 1
        if self.elements > MAX_FEED_ELEMENTS or self.depth > MAX_FEED_DEPTH:
            raise FeedError('Der Feed ist zu groß oder zu tief verschachtelt.')
        local = name.rpartition(' ')[2]
        if self.depth == 1:
            if local not in ('rss', 'feed', 'RDF'):
                raise FeedError('Das ist kein RSS- oder Atom-Feed.')
            self.kind = 'atom' if local == 'feed' else 'rss'
            return
        if self.current is None:
            if local in ('item', 'entry'):
                self.current, self.item_depth = {}, self.depth
            elif local == 'title' and self.title is None and self.depth <= 3:
                self.title_depth, self.field, self.parts, self.size = self.depth, ('title', 0), [], 0
            return
        if self.depth != self.item_depth + 1:
            return
        if local == 'link' and 'href' in attrs:
            if attrs.get('rel', 'alternate') == 'alternate' and 'link' not in self.current:
                self.current['link'] = (attrs['href'], 0)
            return
        if local in _ENTRY_FIELDS:
            self.field, self.parts, self.size = _ENTRY_FIELDS[local], [], 0

    def text(self, data):
        if self.field is not None and self.size < _FIELD_CHARS:
            self.parts.append(data)
            self.size += len(data)

    def end(self, _name):
        if self.current is None and self.title_depth == self.depth and self.field is not None:
            self.title = plain_text(''.join(self.parts), 300)
            self.field, self.title_depth = None, None
        elif self.current is not None and self.field is not None and self.depth == self.item_depth + 1:
            field, rank = self.field
            value = ''.join(self.parts)
            if value.strip() and (field not in self.current or rank < self.current[field][1]):
                self.current[field] = (value, rank)
            self.field = None
        elif self.current is not None and self.depth == self.item_depth:
            self.finish()
        self.depth -= 1

    def finish(self):
        raw = {field: value for field, (value, _rank) in self.current.items()}
        self.current = None
        entry = {
            'id': ' '.join(_CONTROL.sub(' ', raw.get('id', '')).split())[:500],
            'title': plain_text(raw.get('title', ''), 300),
            'link': safe_link(raw.get('link', ''), self.base_url),
            'published': _moment(raw.get('published', '')),
            'summary': plain_text(raw.get('summary', ''), 1000),
        }
        if not any(entry.values()):
            return
        entry['entry_key'] = entry_key(entry)
        if entry['entry_key'] in self.keys:
            return
        self.keys.add(entry['entry_key'])
        self.entries.append(entry)
        if len(self.entries) >= MAX_FEED_ITEMS:
            raise _Enough


def _refuse(*_args):
    raise FeedError('Der Feed enthält eine Dokumenttyp-Angabe und wird aus Sicherheitsgründen nicht gelesen.')


def parse_feed(data, base_url=None):
    """RSS 2.0, RSS 1.0 or Atom from raw bytes (at most 2 MB): ``{'kind', 'title', 'entries'}``.

    Each entry has ``id``, ``title``, ``link`` (http or https only, else ``''``), ``published`` (UTC, ISO 8601, or
    ``''``), ``summary`` (plain text) and ``entry_key``. At most ``MAX_FEED_ITEMS`` entries, repeated ones once. A
    document type, entities and external references are refused, as for every XML MyAI reads."""
    if isinstance(data, str):
        data = data.encode('utf-8')
    if not isinstance(data, (bytes, bytearray)) or not data.strip():
        raise FeedError('Der Feed ist leer.')
    if len(data) > MAX_FEED_BYTES:
        raise FeedError('Der Feed ist zu groß (höchstens 2 MB).')
    reader = _FeedReader()
    reader.base_url = base_url
    parser = expat.ParserCreate(namespace_separator=' ')
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.UnparsedEntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse
    parser.buffer_text = True
    parser.StartElementHandler = reader.start
    parser.EndElementHandler = reader.end
    parser.CharacterDataHandler = reader.text
    try:
        parser.Parse(bytes(data), True)
    except _Enough:
        pass
    except expat.ExpatError:
        raise FeedError('Der Feed ist kein gültiges XML.') from None
    if reader.kind is None:
        raise FeedError('Das ist kein RSS- oder Atom-Feed.')
    return {'kind': reader.kind, 'title': reader.title or '', 'entries': reader.entries}
