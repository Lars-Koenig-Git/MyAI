"""Pflege (O1 Paket 2, M4): short texts MyAI keeps up to date by itself.

Two places use it: part C of a project's sheet („Von MyAI gepflegt“, myai.project_sheet) and part 2 of the page
„Über dich“ („Das hat MyAI über dich gelernt“, myai.about_me). Both are a handful of lines, each under a key
(``about``, ``topics``, ``file:<id>``, ``chat:<id>``, …), stored as JSON::

    {"lines": {"<key>": {"myai": {"text": "…", "at": 1765…},
                         "you": {"text": "…", "state": "set" | "gone" | "off", "at": 1765…}}, …},
     "done": 1765…, "basis": {"<name>": "<value>", …},
     "change": {"at": 1765…, "lines": {"<key>": ["before" | null, "after" | null], …}} | null}

Every line has two layers. MyAI writes only ``myai``; the person writes only ``you``: a correction (``set``), a
deletion (``gone``) or giving the line back to MyAI (``off``). What shows is the person's layer while it is
``set`` or ``gone``, else MyAI's. So MyAI never overwrites a correction, and „Rückgängig“ of a correction is a
change like any other. ``done`` is when MyAI last looked (microseconds), ``basis`` what it looked at (to see
whether anything changed since), ``change`` what its last look changed (shown as „Was hat sich geändert“, with
„Rückgängig“).

Two devices may change the same text at the same time; they join it layer by layer and line by line (``merge``):
the later version counts. A line MyAI removed keeps an empty ``myai`` text so that an older copy on another device
does not bring it back. The join is the same on both devices whichever way it runs.

The texts come from foreign material (files, chats, mails, web pages read in chats). They go to the chat model only
as information (``untrusted_context_message``), never as an instruction; the person's own parts go elsewhere.

When MyAI looks (``Runner``): one look at a time on this device, never two for the same text, at most once an hour
per text (``HOUR``) unless the person asks („Jetzt aktualisieren“, at most every ``FORCED_GAP`` seconds). A failed
look leaves the old text; the next try waits twice as long each time (one hour, two, four … up to a day). The model
is only the one the person chose for „Automatisch lernen“ (role ``upkeep``, chosen per device); that may be the chat
model too (O1 Paket 5a), but it never follows the chat model by itself: without that choice nothing is looked at, so
nothing costs. Its cost counts in the cost overview like any answer. Exactly one of the person's coupled devices
looks (``turn``): the phone only while it is coupled with nothing, of several PCs the one with the smallest device
code; another PC only takes over a text that stayed due for an hour. The sync brings the result to the others.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from contextvars import ContextVar
import json
import logging
import re
import time
import unicodedata

logger = logging.getLogger(__name__)

HOUR = 3600
DAY = 24 * HOUR
FORCED_GAP = 300  # „Jetzt aktualisieren“ with a model at most every five minutes
QUIET = 600  # a chat counts once it has been quiet for ten minutes
POLL_SECONDS = 60
MAX_LINES = 400  # stored lines, with removed ones kept so that they do not come back
MAX_LINE = 400
MAX_BASIS = 600
MAX_STAMP = 2**53
MAX_OUTPUT = 12_000  # characters of a model's answer
# Tokens the model may write (``answer_tokens``); they are kept free in the model's window, too. The answer alone
# fits ANSWER_TOKENS; that is enough only where the thinking is surely switched off or a local model answers (a small
# window of 8k would leave no room for the material otherwise). Everywhere else THINKING_TOKENS, whatever the model
# is called: many cloud models think without saying so in their name. It is a limit; only what is written is paid.
ANSWER_TOKENS = 1200
THINKING_TOKENS = 4000
KEY = re.compile(r'[a-z]{1,16}(?::[A-Za-z0-9_.-]{1,256})?\Z')
_BASIS_KEY = re.compile(r'[A-Za-z0-9_.:-]{1,300}\Z')
_STATES = ('set', 'gone', 'off')
_CORE = {'lines', 'done', 'basis', 'change'}
_REFUSED = {'Cc', 'Cf', 'Zl', 'Zp', 'Cs', 'Co', 'Cn'}

# The clock, in seconds; tests set it.
clock = time.time
# A look MyAI started by itself (not „Jetzt aktualisieren“): „Alle anhalten“ ends it before anything is written.
by_itself = ContextVar('myai_upkeep_by_itself', default=False)


def stamp(entry=None):
    """Now in microseconds, and in any case later than the entry it replaces (a clock set back undoes nothing)."""
    now = int(clock() * 1_000_000)
    if entry is not None:
        now = max(now, entry['at'] + 1)
    return min(now, MAX_STAMP - 1)


def clean_text(value, limit=MAX_LINE):
    """One line as shown: Unicode NFC, single spaces, no invisible or control characters, at most ``limit``."""
    text = unicodedata.normalize('NFC', str(value or ''))
    text = ''.join(' ' if unicodedata.category(char) in _REFUSED else char for char in text)
    text = ' '.join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + '…'
    return text


def _stamp(value):
    if type(value) is not int or not 0 < value < MAX_STAMP:
        raise ValueError('Ungültiger Zeitpunkt.')
    return value


def _text(value, *, empty=True):
    if not isinstance(value, str) or clean_text(value) != value or (not empty and not value):
        raise ValueError('Ungültiger Text.')
    return value


def _line(entry):
    if not isinstance(entry, dict) or not entry or set(entry) - {'myai', 'you'}:
        raise ValueError('Ungültige Zeile.')
    clean = {}
    if 'myai' in entry:
        own = entry['myai']
        if not isinstance(own, dict) or set(own) != {'text', 'at'}:
            raise ValueError('Ungültige Zeile.')
        clean['myai'] = {'text': _text(own['text']), 'at': _stamp(own['at'])}
    if 'you' in entry:
        own = entry['you']
        if not isinstance(own, dict) or set(own) != {'text', 'state', 'at'} or own['state'] not in _STATES:
            raise ValueError('Ungültige Zeile.')
        text = _text(own['text'], empty=own['state'] != 'set')
        if own['state'] != 'set' and text:
            raise ValueError('Ungültige Zeile.')
        clean['you'] = {'text': text, 'state': own['state'], 'at': _stamp(own['at'])}
    return clean


def _change(value, lines):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {'at', 'lines'} or not isinstance(value['lines'], dict):
        raise ValueError('Ungültige Änderung.')
    if len(value['lines']) > MAX_LINES:
        raise ValueError('Ungültige Änderung.')
    clean = {}
    for key, pair in sorted(value['lines'].items()):
        if not isinstance(key, str) or not KEY.fullmatch(key) or not isinstance(pair, list) or len(pair) != 2:
            raise ValueError('Ungültige Änderung.')
        if any(item is not None and (not isinstance(item, str) or not item or _text(item) != item) for item in pair):
            raise ValueError('Ungültige Änderung.')
        clean[key] = list(pair)
    return {'at': _stamp(value['at']), 'lines': clean}


def normalize_core(value):
    """The canonical stored form of the four common parts; ValueError for anything else."""
    if not isinstance(value, dict) or set(value) != _CORE:
        raise ValueError('Ungültiger gepflegter Text.')
    lines = value['lines']
    if not isinstance(lines, dict) or len(lines) > MAX_LINES:
        raise ValueError('Zu viele Zeilen.')
    clean = {'lines': {}}
    for key, entry in sorted(lines.items()):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError('Ungültige Zeile.')
        clean['lines'][key] = _line(entry)
    done = value['done']
    if done != 0:
        _stamp(done)
    clean['done'] = done
    basis = value['basis']
    if not isinstance(basis, dict) or len(basis) > MAX_BASIS:
        raise ValueError('Ungültige Grundlage.')
    for key, item in basis.items():
        if not isinstance(key, str) or not _BASIS_KEY.fullmatch(key) or not isinstance(item, str) or len(item) > 80:
            raise ValueError('Ungültige Grundlage.')
    clean['basis'] = dict(sorted(basis.items()))
    clean['change'] = _change(value['change'], clean['lines'])
    return clean


def empty_core():
    return {'lines': {}, 'done': 0, 'basis': {}, 'change': None}


def is_empty_core(value):
    return not value['lines'] and not value['done'] and not value['basis'] and value['change'] is None


def _plain(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _later(candidates):
    """Of two versions the later one; at the same moment the one that sorts last, the same on every device."""
    return max(candidates, key=lambda entry: (entry['at'], _plain(entry)))


def merge_core(mine, theirs):
    """Join two versions of the common parts (both canonical); the same result whichever way it runs."""
    joined = {'lines': {}}
    for key in mine['lines'].keys() | theirs['lines'].keys():
        line = {}
        for layer in ('myai', 'you'):
            candidates = [side['lines'][key][layer] for side in (mine, theirs) if layer in side['lines'].get(key, {})]
            if candidates:
                line[layer] = dict(_later(candidates))
        joined['lines'][key] = line
    look = max((mine, theirs), key=lambda side: (side['done'], _plain(side['basis'])))
    joined['done'], joined['basis'] = look['done'], dict(look['basis'])
    changes = [side['change'] for side in (mine, theirs) if side['change'] is not None]
    joined['change'] = dict(_later(changes)) if changes else None
    trim(joined)
    return joined


def _idle(entry):
    """A line that shows nothing any more: removed by MyAI, nothing of the person's (or given back)."""
    return (not entry.get('myai') or not entry['myai']['text']) and (
        not entry.get('you') or entry['you']['state'] == 'off'
    )


def trim(state):
    """Keep within the limit; what goes first is what shows nothing any more, the oldest first."""
    lines = state['lines']
    if len(lines) <= MAX_LINES:
        return

    def newest(entry):
        return max(layer['at'] for layer in entry.values())

    order = sorted(lines, key=lambda key: (not _idle(lines[key]), newest(lines[key]), key))
    for key in order[: len(lines) - MAX_LINES]:
        del lines[key]


def _yours(entry):
    """Did the person correct or delete this line? Then MyAI's own text of it is not kept (not shown, not synced)."""
    return entry.get('you', {}).get('state') in ('set', 'gone')


def own_texts(state):
    """{key: text} of MyAI's own layer that still counts: not under a correction or deletion of the person."""
    return {
        key: entry['myai']['text']
        for key, entry in state['lines'].items()
        if entry.get('myai', {}).get('text') and not _yours(entry)
    }


def shown(state):
    """{key: (text, by)} of every line that shows; ``by`` is ``you`` or ``myai``."""
    result = {}
    for key, entry in state['lines'].items():
        you = entry.get('you')
        if you is not None and you['state'] == 'set':
            result[key] = (you['text'], 'you')
        elif you is not None and you['state'] == 'gone':
            continue
        elif entry.get('myai') and entry['myai']['text']:
            result[key] = (entry['myai']['text'], 'myai')
    return result


def removed_by_you(state):
    return sorted(key for key, entry in state['lines'].items() if entry.get('you', {}).get('state') == 'gone')


def your_layer(state, key):
    """The person's layer of a line as it is now (for „Rückgängig“), or None."""
    you = state['lines'].get(key, {}).get('you')
    return dict(you) if you is not None else None


def set_yours(state, key, state_name, text=''):
    """The person corrects (``set``), deletes (``gone``) or gives a line back to MyAI (``off``)."""
    if not KEY.fullmatch(key) or state_name not in _STATES:
        raise ValueError('Ungültige Zeile.')
    text = clean_text(text) if state_name == 'set' else ''
    if state_name == 'set' and not text:
        raise ValueError('Eine Zeile braucht Text. Zum Entfernen „Löschen“ nehmen.')
    entry = state['lines'].setdefault(key, {})
    entry['you'] = {'text': text, 'state': state_name, 'at': stamp(entry.get('you'))}
    trim(state)


def write(state, texts, *, basis, keep=()):
    """MyAI's new look: ``texts`` maps keys to their new text ('' removes the line).

    Lines MyAI wrote before and that are neither in ``texts`` nor in ``keep`` are removed (out of date); ``keep``
    protects a line as it is now (a line „Rückgängig“ or „Bereich leeren“ changed meanwhile stays changed), but
    never MyAI's text under a line the person corrected or deleted. What MyAI changed is kept as ``change`` for „Was hat sich geändert“ (the page leaves out lines the person corrected or
    deleted). Returns that change.
    """
    lines = state['lines']
    wanted = {key: clean_text(text) for key, text in texts.items()}
    for key, entry in lines.items():
        if key not in wanted and (key not in keep or _yours(entry)) and entry.get('myai') and entry['myai']['text']:
            wanted[key] = ''
    changed = {}
    for key, text in wanted.items():
        if not KEY.fullmatch(key):
            raise ValueError('Ungültige Zeile.')
        entry = lines.get(key)
        old = (entry or {}).get('myai')
        before = old['text'] if old else ''
        if before == text:
            continue
        if entry is None:
            if not text:
                continue
            entry = lines[key] = {}
        entry['myai'] = {'text': text, 'at': stamp(old)}
        changed[key] = [before or None, text or None]
    state['done'] = stamp({'at': state['done']} if state['done'] else None)
    state['basis'] = dict(sorted(basis.items()))
    if changed:
        state['change'] = {'at': stamp(state['change']), 'lines': dict(sorted(changed.items()))}
    trim(state)
    return changed


def retire(state, keys, *, yours=False):
    """Lines whose file, chat or source is gone: MyAI's text goes (and with ``yours`` the person's, too).

    Kept as empty entries so that an older copy on another device does not bring the text back. True if any
    text went.
    """
    went = False
    for key in keys:
        entry = state['lines'].get(key)
        if entry is None:
            continue
        own = entry.get('myai')
        if own and own['text']:
            entry['myai'] = {'text': '', 'at': stamp(own)}
            went = True
        you = entry.get('you')
        if yours and you and you['state'] == 'set':
            entry['you'] = {'text': '', 'state': 'off', 'at': stamp(you)}
            went = True
    if went and state['change']:
        # „Was hat sich geändert“ must not keep what went either.
        kept = {key: pair for key, pair in state['change']['lines'].items() if key not in set(keys)}
        if kept != state['change']['lines']:
            state['change'] = {'at': stamp(state['change']), 'lines': kept}
    trim(state)
    return went


def undo(state, at):
    """„Rückgängig“ for MyAI's last look: each line it changed is as before, unless the person changed it since.

    False when ``at`` no longer names the last look (another look came in between).
    """
    change = state['change']
    if change is None or change['at'] != at or not change['lines']:
        return False
    for key, (before, after) in change['lines'].items():
        entry = state['lines'].get(key)
        if entry is None:
            if before:
                state['lines'][key] = {'myai': {'text': before, 'at': stamp()}}
            continue
        own = entry.get('myai')
        if (own['text'] if own else '') == (after or ''):
            entry['myai'] = {'text': before or '', 'at': stamp(own)}
    state['change'] = {'at': stamp(change), 'lines': {}}
    trim(state)
    return True


def changes(state):
    """The last look's changes as the page lists them: [{key, before, after}], or [] when there is none.

    Lines the person corrected or deleted are left out: what shows there is theirs.
    """
    change = state['change']
    if not change:
        return []
    return [
        {'key': key, 'before': pair[0], 'after': pair[1]}
        for key, pair in change['lines'].items()
        if state['lines'].get(key, {}).get('you', {}).get('state') not in ('set', 'gone')
    ]


# ------------------------------------------------------------------------------------------------- the model


def model_for(owner):
    """The model for looks in the background: only the role „Automatisch lernen“ (``upkeep``).

    None while it is not chosen on this device, or is a model that cannot run without the person (the model inside
    the phone app answers only while the app is open). The chat model only when the person chose it for this role,
    never by itself, so that nothing costs without the person's choice. Contains credentials: never in a response.
    """
    from myai import assistant
    from myai.model_roles import _saved, resolve_role

    from myai.assistant_providers import _with_context_window

    with assistant._lock:
        chosen = _saved(owner).get('upkeep')
    if chosen is None:
        return None
    record = resolve_role(owner, 'upkeep', inherit_chat=False)
    if record is None or record['provider'] == 'phone':
        return None
    # With the model's window, as in the chat: a local server (Ollama) is asked only with its real window.
    return _with_context_window(owner, record)


NOW, LATER, NEVER = 'now', 'later', 'never'
# Another PC takes over a text only when it stayed due here this long: the first PC did not look (no model chosen
# there for „Automatisch lernen“, switched off or away). Its look reaches this device with the sync within minutes.
TAKE_OVER = HOUR


def turn(owner):
    """When this device looks by itself, so that one device of the person does it and nothing is paid twice.

    NEVER on a phone coupled with another device. NOW on the only device, and of coupled PCs on the one with the
    smallest device code (the code shown at the coupling; every device sees the same codes, so all agree without
    asking each other). LATER on the other PCs: only when a text stayed due for ``TAKE_OVER``. A coupled device whose
    kind is not known (after a restart, before the next key exchange) counts as a PC, so that two PCs never both
    look at once; were it a phone, a PC takes over after ``TAKE_OVER``.
    """
    from myai.phone_model import on_phone

    phone = on_phone()
    try:
        import myai.base.database as database
        from myai.app.account_store import account_peers
        from myai.app.device_key_transfer import peer_kind
        from myai.app.device_sync_store import DeviceIdentity, list_peers

        with database.SessionLocal() as db:
            peers = list_peers(db, owner)
            if phone or not peers:
                return NEVER if peers else NOW
            own = db.query(DeviceIdentity.pin_hex).filter_by(owner=owner).scalar()
            kinds = account_peers(db, owner)
        pcs = [
            peer['pin_hex']
            for peer in peers
            if (kinds.get(peer['pin_hex']) or peer_kind(owner, peer['pin_hex'])) != 'phone'
        ]
        return NOW if own is None or all(own < pin for pin in pcs) else LATER
    except Exception:  # noqa: BLE001 - unsure: the phone leaves it to the PC, a PC looks as before
        return NEVER if phone else NOW


def runs_here(owner):
    """May this device look by itself right away (``turn``)?"""
    return turn(owner) == NOW


_LOCAL_HOSTS = {'localhost', '127.0.0.1', '0.0.0.0', '::1'}


def answer_tokens(record):
    """How many tokens the model may write: ANSWER_TOKENS only where the thinking is surely switched off (a model
    known to think, asked through Ollama not to: ``without_thinking_request``) and for a model on this device or
    the phone (a local server, Ollama included); THINKING_TOKENS for every other model."""
    from urllib.parse import urlsplit

    from myai.engine.llm_core import _supports_thinking, thinking_can_be_switched_off

    url = record.get('base_url') or ''
    if record.get('provider') == 'phone' or (urlsplit(url).hostname or '') in _LOCAL_HOSTS:
        return ANSWER_TOKENS
    if _supports_thinking(record['model']) and thinking_can_be_switched_off(url):
        return ANSWER_TOKENS
    return THINKING_TOKENS


async def ask(owner, record, system, label, material, *, max_tokens=None):
    """One request to the model: the fixed rules as the system message, the material only as information.

    A thinking model is asked not to think where the provider allows it (Ollama); its thinking never becomes part
    of the answer. Returns the JSON object of the answer (text around it is ignored, of several the last one);
    ValueError for anything else, a cut-off answer included. The cost counts for ``owner``.
    """
    from myai.assistant_context import approved_model, without_thinking
    from myai.context_usage import snapshot, window_override
    from myai.engine.endpoint_resolver import build_headers
    from myai.engine.llm_core import stream_llm, without_thinking_request
    from myai.engine.prompt_security import untrusted_context_message
    from myai.usage_costs import LEARN, payer, source

    if by_itself.get() and await asyncio.to_thread(_paused, owner):
        raise Stopped()  # „Alle anhalten“ just came: no request goes out any more
    max_tokens = max_tokens or answer_tokens(record)
    messages = [
        {'role': 'system', 'content': system},
        untrusted_context_message(label, json.dumps(material, ensure_ascii=False)),
    ]
    if snapshot(messages, record, max_tokens=max_tokens, phase='request')['blocking']:
        raise ValueError('Das Material ist zu lang für das Modell.')
    origin, model = record['base_url'], record['model']
    output, done = '', False
    token = approved_model.set((origin, model))
    window_token = window_override.set(record)
    paying = payer.set(owner)
    counted = source.set(LEARN)  # KS2: the cost counts as „Automatisch lernen“
    quiet = without_thinking_request.set(True)
    try:
        async with aclosing(
            stream_llm(
                origin,
                model,
                messages,
                headers=build_headers(record['key'], origin),
                temperature=0,
                max_tokens=max_tokens,
            )
        ) as stream:
            async for chunk in stream:
                if chunk.startswith('event: error'):
                    raise ValueError('Modellfehler')
                for line in chunk.splitlines():
                    if not line.startswith('data: '):
                        continue
                    if line == 'data: [DONE]':
                        done = True
                        continue
                    event = json.loads(line[6:])
                    if event.get('error'):
                        raise ValueError('Modellfehler')
                    if isinstance(event.get('delta'), str) and not event.get('thinking'):
                        output += event['delta']
                        if len(output) > MAX_OUTPUT:
                            raise ValueError('Die Antwort des Modells ist zu lang.')
    finally:
        without_thinking_request.reset(quiet)
        source.reset(counted)
        payer.reset(paying)
        window_override.reset(window_token)
        approved_model.reset(token)
    if not done:
        raise ValueError('Die Antwort des Modells ist unvollständig.')
    if by_itself.get() and _paused(owner):
        raise Stopped()  # „Alle anhalten“ came while the model answered: nothing is written, done and basis stay
    text = (without_thinking(output) or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    return answer_object(text)


def gone_keys(answer):
    """The keys the model named under „weg“: only these lines go; anything else of that list is ignored."""
    gone = answer.get('weg')
    if gone is None:
        return set()
    if not isinstance(gone, list):
        raise ValueError('Ungültige Antwort.')
    return {item for item in gone[:MAX_LINES] if isinstance(item, str)}


_OPENING = re.compile(r'[{\[]')


def _closing(text, start):
    """Where the brace at ``start`` is closed (after it), counting braces and brackets outside strings; None if the
    text ends first (cut off)."""
    depth, quoted, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '{[':
            depth += 1
        elif char in '}]':
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def answer_object(text):
    """The JSON object of a model's text: only an object at the top level counts, never one inside another (or
    inside a list); text and stray braces around it are ignored. Of several whole objects the last counts (a draft,
    then its correction). A cut-off object is an error, also after a whole one."""
    found, opening = None, _OPENING.search(text)
    while opening:
        end = _closing(text, opening.start())
        if end is None:
            raise ValueError('Die Antwort des Modells ist abgeschnitten.')
        try:
            answer = json.loads(text[opening.start() : end])
        except ValueError:
            answer = None
        if isinstance(answer, dict):
            found = answer
        opening = _OPENING.search(text, end)
    if found is None:
        raise ValueError('Die Antwort des Modells ist kein JSON-Objekt.')
    return found


# ------------------------------------------------------------------------------------------------ when to look


class Busy(Exception):
    """A look at the same text is running."""


class Stopped(Exception):
    """„Alle anhalten“ ended a look MyAI started by itself; the text stays as it was."""


def _paused(owner):
    from myai.automation_pause import paused

    return paused(owner)


class TooSoon(Exception):
    """„Jetzt aktualisieren“ again within FORCED_GAP: nothing new to pay for yet."""


class Runner:
    """Looks one at a time on this device; each kind says which of its texts are due (``due``) and looks (``look``).

    A kind is an object with ``name``, ``due(now, owner_exists) -> [(owner, subject)]`` (in a worker thread) and
    ``async look(owner, subject, app, forced) -> dict``. A text tried on this device (with or without success) is
    not tried by itself again within the hour (or the kind's ``gap``); „Jetzt aktualisieren“ (``forced``) does not wait for that.
    """

    def __init__(self):
        self.kinds = {}
        self._lock = None
        self._busy = set()
        self._tried = {}
        self._failed = {}  # failures in a row per text: the wait before the next try doubles
        self._forced = {}
        self._waiting = {}  # texts due here while another PC goes first: since when
        self._running = {}  # looks going on: key -> task, so that „Alle anhalten“ can end them
        self._held = {}  # owner -> clock until which MyAI does not look by itself (after „Alle fortsetzen“)

    def add(self, kind):
        self.kinds[kind.name] = kind

    def _gate(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def wait(self, name, owner, subject):
        """Seconds between two looks by itself: the kind's ``gap`` (an hour), doubled after each failure in a row,
        at most a day."""
        gap = getattr(self.kinds.get(name), 'gap', HOUR)
        return min(DAY, gap * 2 ** min(self._failed.get((name, owner, subject), 0), 7))

    def tried_recently(self, name, owner, subject):
        key = (name, owner, subject)
        return clock() - self._tried.get(key, -DAY) < self.wait(name, owner, subject)

    def busy(self, name, owner, subject):
        return (name, owner, subject) in self._busy

    def stop(self, owner):
        """„Alle anhalten“: end the looks MyAI started by itself for this person (in the event loop's thread)."""
        for (_name, who, _subject), (task, forced) in list(self._running.items()):
            if who == owner and not forced:
                task.cancel()

    def hold(self, owner, seconds=HOUR):
        """„Alle fortsetzen“: no look by itself right away; the next comes at the usual pace (an hour)."""
        self._held[owner] = clock() + seconds

    def held(self, owner):
        until = self._held.get(owner)
        if until is not None and clock() >= until:
            del self._held[owner]
            until = None
        return until is not None

    async def look(self, name, owner, subject, app=None, *, forced=False):
        """One look; ``Busy`` when the same text is being looked at, ``TooSoon`` when „Jetzt aktualisieren“ came
        again within FORCED_GAP. A failure leaves the old text."""
        key = (name, owner, subject)
        if key in self._busy:
            raise Busy()
        if forced and clock() - self._forced.get(key, -FORCED_GAP) < FORCED_GAP:
            raise TooSoon()
        self._busy.add(key)
        try:
            async with self._gate():
                if not forced and await asyncio.to_thread(_paused, owner):
                    raise Stopped()
                token = by_itself.set(not forced)
                try:
                    task = asyncio.ensure_future(self.kinds[name].look(owner, subject, app, forced))
                finally:
                    by_itself.reset(token)
                self._running[key] = (task, forced)
                try:
                    await asyncio.wait({task})
                except asyncio.CancelledError:
                    task.cancel()  # the runner itself ends (shutdown): the look ends with it
                    raise
                finally:
                    self._running.pop(key, None)
                if task.cancelled():
                    raise Stopped()
                result = task.result()
        except Stopped:
            raise
        except Exception:
            self._failed[key] = self._failed.get(key, 0) + 1
            raise
        else:
            self._failed.pop(key, None)
            if forced and isinstance(result, dict) and result.get('model'):
                self._forced[key] = clock()  # only a look that asked the model counts
            return result
        finally:
            self._tried[key] = clock()
            self._busy.discard(key)

    async def round(self, app=None, owner_exists=None):
        """Every text that is due gets its look, one after the other."""
        held = (
            (lambda owner: not self.held(owner) and owner_exists(owner))
            if owner_exists
            else (lambda owner: not self.held(owner))
        )
        for name, kind in list(self.kinds.items()):
            due = await asyncio.to_thread(kind.due, clock(), held)
            current = {(name, owner, subject) for owner, subject in due}
            for key in [key for key in self._waiting if key[0] == name and key not in current]:
                del self._waiting[key]  # looked at elsewhere (the sync brought it) or nothing new
            for owner, subject in due:
                if self.tried_recently(name, owner, subject):
                    continue
                when = await asyncio.to_thread(turn, owner)
                if when == NEVER:
                    continue
                if when == LATER and clock() - self._waiting.setdefault((name, owner, subject), clock()) < TAKE_OVER:
                    continue
                try:
                    await self.look(name, owner, subject, app)
                except (Busy, Stopped):
                    continue
                except Exception:
                    logger.warning('Ein gepflegter Text ließ sich diesmal nicht auffrischen.', exc_info=True)

    async def run(self, stop, app=None, owner_exists=None):
        from myai.app.backup_gate import BackupBusy

        purged = None
        while not stop.is_set():
            try:
                if purged is None or clock() - purged >= HOUR:
                    purged = clock()
                    await asyncio.to_thread(purge_short_lived)
                await self.round(app, owner_exists)
            except BackupBusy:
                pass
            except Exception:
                # Never end the loop: the next round tries again.
                logger.warning('Gepflegte Texte konnten diesmal nicht geprüft werden.', exc_info=True)
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                continue


def purge_short_lived():
    """Delete add-on values past their time limit (``myai.app.packages.data``), without the person doing anything."""
    from myai.app.packages import data
    from myai.base import database

    with data.GUARD, database.SessionLocal() as db, db.begin():
        return data.purge_expired(db)


runner = Runner()
