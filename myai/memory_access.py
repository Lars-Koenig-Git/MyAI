"""Authority bound to a single foreground conversation turn."""

import hashlib
import re
import unicodedata
from contextvars import ContextVar

memory_authority = ContextVar("myai_memory_authority", default=None)

# „Merk dir …“ in the person's own message: a real request, not „ich merke, dass …“ or „das kann ich mir nicht merken“.
# Only what stands in or right next to such a request is kept without asking (``_ordered``).
_START = r"(?:\A|(?<=[.!?:;\n])|(?<=[.!?:;\n]\s)|\b(?:bitte|please)\s)\s*"
# „Vergiss nicht, dass …“ is a request to remember.
_NOT = r"(?:(?:bitte|das|dies|es)\s+){0,3}(?:nicht|nie|niemals)\b"
_COMMANDS = {
    "add": re.compile(
        r"\bmerke?\s+(?:(?:es|das|dies)\s+)?(?:dir|euch)\b|\bmerkst\s+du\s+dir\b|\bmerken\s+sie\s+sich\b|\bmerke?\s*:"
        rf"|{_START}merke?\s+(?:bitte|das|dies|es)\b"
        r"|\bbitte\s+(?:(?!mir\b)[^\s.!?,:;]+\s+){0,4}merken\b|\bdir\s+(?:(?!mir\b)[^\s.!?,:;]+\s+){0,8}merken\b"
        rf"|{_START}(?:remember|memorize)\b|\byou\s+(?:to\s+|please\s+)?(?:remember|memorize)\b(?=[^.!?]*(?:[.!:,]|\Z))"
        r"|\b(?:notier|speicher)e?\s+dir\b|\bbehalte?\b[^.!?]*\bim\s+(?:kopf|gedächtnis)\b"
        r"|\b(?:speicher[en]?|abspeichern|notiere?|halte?\s+fest)(?:\s+(?:bitte|ab))?,?\s+dass\b"
        r"|\bschreibe?\s+(?:es\s+|das\s+)?dir\s+(?:bitte\s+|das\s+|es\s+)?auf\b|\berinnere\s+dich\s+(?:bitte\s+)?daran,?\s+dass\b"
        rf"|\bvergiss\s+{_NOT}|{_START}(?:(?:bitte|das)\s+)?nicht\s+vergessen\b|\b(?:don.?t|do\s+not|never)\s+forget\b"
        r"|(?<!\bich\s)\bdenke?\s+(?:(?:bitte|immer|auch)\s+){0,2}(?:daran|dran)\b|\bkeep\s+in\s+mind\b",
        re.I,
    ),
    "edit": re.compile(r"\b(?:korrigiere|ändere|aendere|aktualisiere|correct|update)\b", re.I),
    "delete": re.compile(
        rf"\bvergiss\b(?!\s+{_NOT})|(?<!\bich\s)\bvergesse\b"
        r"|\b(?:bitte|du)\b[^.!?]*(?<!\bnicht\s)\bvergessen\b|(?<!\bi\s)(?<!n.t\s)(?<!not\s)\bforget\b",
        re.I,
    ),
}
_TARGET = re.compile(
    r"\b(?:erinnerung(?:en)?|gedächtnis|gedaechtnis|memory|memories|über mich|ueber mich|about me)\b", re.I
)
_EXTRA = {
    "add": re.compile(r"\b(?:speichere|save)\b", re.I),
    "delete": re.compile(r"\b(?:lösche|loesche|entferne|delete)\b", re.I),
}
_NEGATED_COMMAND = re.compile(
    r"(?<!\bi\s)\b(?:do\s+not|don.t|never)\s+(?:(?:need|have)\s+to\s+)?(?:remember|memorize)\b|\bno\s+need\s+to\s+remember\b"
    r"|\b(?:merk(?:e|en)?(?:\s+(?:dir|sie\s+sich))?|erinnere\s+dich|remember|memorize)"
    r"\s+(?:(?:das|dies|es|daran|davon|bitte|mal|this|that)\s+){0,3}(?:nicht(?!\s+nur\b)|nichts|nie|niemals|not|never)\b"
    # „nicht merken“, „musst du dir nicht merken“, „nichts davon merken“; not „kann ich mir nicht merken“.
    r"|\b(?:nicht|nichts|nie|niemals|kein\w*)\s+(?:(?!mir\b)[^\s.!?,:;]+\s+){0,3}(?:zu\s+)?merken\b"
    r"|\bohne\b[^.!?;]{0,40}\b(?:merken|merkst)\b",
    re.I,
)
_OWN_MEMORY = re.compile(r"\b(?:mir|uns)\s+(?:[^\s.!?,:;]+\s+){0,4}merken\b", re.I)


def negated(message):
    """„Merk dir das nicht“; what the person cannot keep in mind themselves says nothing to MyAI."""
    return bool(_NEGATED_COMMAND.search(_OWN_MEMORY.sub('', message)))


# Quotation marks and dashes models add or drop when they quote a message.
_QUOTE_MARKS = str.maketrans({mark: None for mark in '"\'„“”‚‘’«»‹›`'} | {'–': '-', '—': '-'})
_EDGE = ' \t\n.,;:!?-'


def _comparable(text):
    """Case, spacing, quotation marks and closing punctuation aside; the words stay as written."""
    text = unicodedata.normalize('NFKC', text if isinstance(text, str) else '').translate(_QUOTE_MARKS)
    return ' '.join(text.casefold().split()).strip(_EDGE)


_NEGATION = r'(?:nicht|kein(?:e[mnrs]?)?|nie|niemals|not|never|no)'
# One filler word may stand between: „nicht mehr allergisch …“, „Kaffee gar nicht“.
_NOT_FORGET = re.compile(rf'\bvergiss {_NOT}|\bnicht vergessen\b|\b(?:do not|dont|never) forget\b')
_FILLER = r'(?:mehr|gar|so|sehr|wirklich|überhaupt)'
_NEGATED_BEFORE = re.compile(rf'(?<![\w-]){_NEGATION}(?:\s+{_FILLER})?\s+\Z')
_NEGATED_AFTER = re.compile(rf'\A\s+(?:{_FILLER}\s+)?{_NEGATION}(?![\w-])')


def quoted(excerpt, message):
    """The excerpt stands in the person's own message as whole words, apart from case and spacing.

    "Meine Frau heißt Sabine" is in "… Tee. Und meine Frau heißt Sabine."; a quote never cuts a word
    ("einen Kaffee" in "keinen Kaffee", "Kaffee" in "Kaffee-Ersatz") and never leaves out a "nicht"
    or "kein" right before or after it ("allergisch gegen Nüsse" in "nicht allergisch gegen Nüsse").
    """
    part, whole = _comparable(excerpt), _comparable(message)
    if len(part) < 5:
        return False
    for match in re.finditer(r'(?<![\w-])' + re.escape(part) + r'(?![\w-])', whole):
        before, after = (_NOT_FORGET.sub('', side) for side in (whole[: match.start()], whole[match.end() :]))
        if not _NEGATED_BEFORE.search(before) and not _NEGATED_AFTER.match(after):
            return True
    return False


def allowed_id(memory_id):
    authority = memory_authority.get() or {}
    message = authority.get("message") or ""
    return bool(
        memory_id
        and (
            memory_id in authority.get("seen_memory_ids", set())
            or re.search(r"(?<![\w-])" + re.escape(memory_id) + r"(?![\w-])", message)
        )
    )


def record_ids(entries):
    authority = memory_authority.get()
    if isinstance(authority, dict) and authority.get("active"):
        authority.setdefault("seen_memory_ids", set()).update(
            entry["id"] for entry in entries if isinstance(entry.get("id"), str)
        )


def in_persona(entry):
    authority = memory_authority.get() or {}
    character = entry.get("character")
    return not character or character == authority.get("persona_name", "")


def source_chats(owner, entries):
    """Only cite existing, owned chats with a user message containing the saved quote."""
    from myai.base.database import ChatMessage, Session, not_in_trash
    from myai.assistant import SessionLocal

    source_ids = list(
        dict.fromkeys(
            entry['source_message_id']
            for entry in entries
            if entry.get('source') == 'confirmed_proposal' and isinstance(entry.get('source_message_id'), str)
        )
    )
    if not source_ids:
        return {}
    sources = {}
    with SessionLocal() as db:
        for offset in range(0, len(source_ids), 200):
            rows = (
                db.query(ChatMessage.id, ChatMessage.session_id, ChatMessage.content, Session.name)
                .join(Session, ChatMessage.session_id == Session.id)
                .filter(
                    Session.owner == owner,
                    not_in_trash(Session.id),
                    ChatMessage.role == 'user',
                    ChatMessage.id.in_(source_ids[offset : offset + 200]),
                )
            )
            for message_id, session_id, content, name in rows:
                if (name or '').strip().casefold() not in {'nobody', 'incognito'}:
                    sources[message_id] = (session_id, content)
    result = {}
    for entry in entries:
        source_id = entry.get('source_message_id')
        source = sources.get(source_id) if isinstance(source_id, str) else None
        if (
            source
            and isinstance(entry.get('id'), str)
            and source[0] == entry.get('session_id')
            and re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', source[0])
            and quoted(entry['text'], source[1] or '')
        ):
            result[entry['id']] = source[0]
    return result


def available_actions():
    authority = memory_authority.get() or {}
    actions = []
    if authority.get('active'):
        if authority.get('read_enabled'):
            actions.extend(('list', 'search'))
        if authority.get('write_enabled'):
            actions.extend(('add', 'edit', 'delete'))
    return actions


def own_words(entry):
    """The memory is the person's own knowledge; one that may carry read text stays marked as foreign."""
    return entry.get('source') not in ('auto', 'unknown')


def mark_foreign(key='foreign'):
    """This answer read something other people wrote (web, mail, file, MCP); ``'foreign_earlier'``: it may stand in
    what the chat or an earlier one brings along."""
    authority = memory_authority.get()
    if isinstance(authority, dict):
        authority[key] = True


def read_foreign(history):
    """An earlier answer of this chat read something foreign; it goes along with the next messages."""
    from myai.web_addresses import own_answer

    for message in history:
        metadata = message.get('metadata') or {}
        if message.get('role') == 'assistant' and not (isinstance(metadata, dict) and own_answer(metadata)):
            return True
    return False


def foreign_ids(owner):
    """The ids of the memories that may carry text someone else wrote."""
    from myai.engine import ai_interaction

    manager = ai_interaction._memory_manager
    return {entry.get('id') for entry in manager.load(owner) if not own_words(entry)} if manager else set()


def _explicit(message, action):
    """Where the person says it, or None."""
    if action == "add" and negated(message):
        return None
    command = _COMMANDS[action].search(message)
    if action in _EXTRA and _TARGET.search(message):
        command = command or _EXTRA[action].search(message)
    return command if action != "edit" or _TARGET.search(message) else None


def asked_for(action):
    """The person asked for this change; otherwise a refusal is no step they have to see."""
    message = (memory_authority.get() or {}).get('message') or ''
    return action != 'add' or bool(_explicit(message, 'add'))


def authorize(owner, session_id, action):
    """None, or why this run may not use the memory this way."""
    from myai.assistant_context import specialist_mode

    authority = memory_authority.get()
    if (
        not isinstance(authority, dict)
        or not authority.get("active")
        or not owner
        or authority.get("owner") != owner
        or authority.get("session_id") != session_id
        or specialist_mode.get()
    ):
        return "Für diesen Lauf ist kein Erinnerungszugriff erlaubt."
    # A setting revoked while the model is running takes effect immediately.
    # Never treat unowned legacy settings as an owner grant.
    from myai.assistant import _owner_preferences

    prefs = _owner_preferences(owner)
    if action in {"list", "search"} and prefs.get("memory_enabled") is False:
        return "Erinnerungen verwenden ist ausgeschaltet."
    from myai.permission_ask import clean as own_right
    from myai.persona_rights import effective, sentence

    # Missing or true: MyAI may remember; „nur lesen“, false or anything unknown stops writing.
    # P1: a personality that may not save memories says so in its own sentence, unless MyAI itself may not.
    if action in {"add", "edit", "delete"} and own_right(prefs, "myai_memory_writes") not in (None, True):
        return "Erinnerungen ändern ist ausgeschaltet."
    if action in {"add", "edit", "delete"} and effective(prefs, "myai_memory_writes") not in (None, True):
        return sentence('memory') or "Erinnerungen ändern ist ausgeschaltet."
    if action in {"list", "search"}:
        return None if authority.get("read_enabled") is True else "Erinnerungen verwenden ist ausgeschaltet."
    if action not in {"add", "edit", "delete"}:
        return "Unbekannte Erinnerungsaktion."
    if authority.get("write_enabled") is not True:
        return "Erinnerungen ändern ist ausgeschaltet."
    message = authority.get("message") or ""
    if action == "add" and negated(message):
        return "Du hast gesagt, dass ich mir das nicht merken soll."
    from myai.permission_ask import _background

    if action in {"edit", "delete"} and _background() and not _explicit(message, action):
        return "In einem Auftrag oder einer Automation ändere ich Erinnerungen nur, wenn dort steht, welche."
    return None


# Deciding what to remember ---------------------------------------------------

MAX_OWN_WORDING = 300  # what the model puts in its own words is a short sentence


def _plain(text):
    """Lower case and without umlauts and accents."""
    letters = unicodedata.normalize('NFKD', _comparable(text).replace('ß', 'ss'))
    return ''.join(char for char in letters if not unicodedata.combining(char))


_WORD = re.compile(r'[^\W_]{3,}')
_FUNCTION_WORDS = frozenset(
    _plain(
        'der die das den dem des ein eine einen einem einer und oder aber ich mir mich mein meine meinen meinem meiner '
        'du dir dich dein deine wir uns unser unsere sie ihr ihre ihren ihm ihn bin bist ist sind war habe hat haben '
        'hatte wird werde werden kann mag auch noch nur sehr immer gern gerne übrigens nicht kein keine keinen mit von '
        'vom für auf aus bei als wie was wenn weil dass dann doch mal bitte person nutzer nutzerin user the and for '
        'you your are has have was with that this not'
    ).split()
)


def _stems(text):
    """The content words by their first four letters, umlauts plain: „Vegetarier“ and „vegetarisch“ are one."""
    return {word[:4] for word in _WORD.findall(_plain(text)) if word not in _FUNCTION_WORDS}


def related(text, passage):
    """At least a third of the memory's content words stand in the person's passage."""
    wanted = _stems(text)
    return bool(wanted) and 3 * len(wanted & _stems(passage)) >= len(wanted)


def covers(known, text):
    """At least two thirds of the text's content words already stand in what is known."""
    wanted = _stems(text)
    return bool(wanted) and 3 * len(wanted & _stems(known)) >= 2 * len(wanted)


def said(known, text):
    """What is known says all of it already, numbers and a „nicht“ included."""
    numbers = re.compile(r'\d+')
    return (
        _stems(text) <= _stems(known)
        and set(numbers.findall(text)) <= set(numbers.findall(known))
        and not _turned_around(text, known)
    )


def gist(text):
    """The same short mark for the same content words, however they are put."""
    words = sorted(_stems(text)) + re.findall(r'\d+', text) + ['nicht'] * _says_no(text)
    return hashlib.sha256(' '.join(words).encode()).hexdigest()[:12]


def _says_no(text):
    return bool(_NO.search(_comparable(text)))


# Words that say how the person stands to something, not to what: „Mag Jazz“ and „Hört gern Jazz“ are about Jazz.
_VAGUE = _stems(
    'mag mögen möchte will wollen hört hören trinkt isst fährt reist geht macht spielt liest schaut nutzt heißt wohnt '
    'lebt arbeitet plant geplant sucht findet liebt hasst hasse bevorzugt lieber viel oft sich nach über unter jeden'
)
HINT = re.compile(r'(?:[0-9a-f]{4}|#[0-9a-f]{4}|!)\Z')  # what ``hints`` consists of
MAX_HINTS = 40


def hints(text):
    """What a text is about as short marks that do not show its wording: a content word, ``#`` a number, ``!`` a no."""

    def mark(word):
        return hashlib.sha256(word.encode()).hexdigest()[:4]

    stems = _stems(text)
    found = {mark(stem) for stem in stems - _VAGUE or stems}
    found |= {'#' + mark(number) for number in re.findall(r'\d+', text)} | ({'!'} if _says_no(text) else set())
    return sorted(found)[:MAX_HINTS]


def same_matter(kept, text):
    """The text says in other words what these ``hints`` stand for: at least half of its words, no other number, and
    both or neither with a „nicht“."""
    kept, new = set(kept), set(hints(text))
    words = {item for item in new if len(item) == 4}
    numbers = {item for item in new if len(item) == 5}
    return bool(words) and 2 * len(words & kept) >= len(words) and numbers <= kept and ('!' in kept) == ('!' in new)


def _sentences(message):
    return [part.strip() for part in re.split(r'(?<=[.!?])\s+|\n+', message) if part.strip()]


def _own_messages(authority):
    """What the person wrote in this chat, newest first; nothing from before a „merk dir das nicht“."""
    yield authority.get('source_message_id'), authority.get('message') or ''
    for ident, content in reversed(authority.get('own_messages') or []):
        if negated(content):
            return
        yield ident, content


_NO = re.compile(rf'(?<![\w-])(?:{_NEGATION}|nein|ohne|without)(?![\w-])')


def _turned_around(text, passage):
    """One of both says no and the other does not."""
    passage = _NOT_FORGET.sub('', _comparable(passage))
    return bool(_NO.search(_comparable(text))) != bool(_NO.search(passage))


def _evidence(authority, text, excerpt):
    """(message id, the person's literal sentence) the memory rests on, or None."""
    for ident, message in _own_messages(authority):
        for sentence in _sentences(message):
            if quoted(excerpt, sentence) and related(text, sentence):
                return ident, sentence
        # A quote over several sentences.
        if excerpt in message and quoted(excerpt, message) and related(text, excerpt):
            return ident, excerpt
    # Small models leave the quote out or change it: a sentence of the current message is enough.
    sentence = _nearest(authority, text)
    if sentence and not _turned_around(text, sentence):
        return authority.get('source_message_id'), sentence
    return None


def _nearest(authority, text):
    """The sentence of the current message that says most of it."""
    sentences = [part for part in _sentences(authority.get('message') or '') if related(text, part)]
    return max(sentences, key=lambda part: len(_stems(part) & _stems(text)), default=None)


SHORT_MESSAGE = 300

_IN_QUOTES = re.compile('[„“”"«»][^„“”"«»]*[„“”"«»]')


def _ordered(authority, ident, passage):
    """The person's own „Merk dir …“ covers this passage of theirs: it stands in the same sentence, or a „Merk dir das“
    on its own stands next to it (right after it, or before it at the start or with a colon; as a whole message:
    after the message). Not in a pasted or quoted text: in a message with paragraphs, or a long one, only an order it
    begins with counts („Fasse das zusammen: … Nicht vergessen: …“)."""
    from myai.web_addresses import own_writing

    message = authority.get('message') or ''
    if not own_writing(message):
        return False
    # The same sentences twice; in the second what stands in quotation marks gives no orders.
    parts = _sentences(message)
    heard = _sentences(_IN_QUOTES.sub(lambda quote: re.sub(r'\w', 'x', quote.group()), message))
    anywhere = len(message) <= SHORT_MESSAGE and message.strip().count('\n') <= 1
    covered, alone = set(), set()
    for index, part in enumerate(heard):
        order = _explicit(part, 'add')
        if order and (anywhere or (index == 0 and ':' not in part[: order.start()])):
            covered.add(index)
            if not _stems(_COMMANDS['add'].sub(' ', part)):
                alone.add(index)
                covered.add(index + 1 if index == 0 or part.endswith(':') else index - 1)
    if ident != authority.get('source_message_id'):
        earlier = (authority.get('own_messages') or [(None, '')])[-1]
        return len(alone) == len(parts) and ident == earlier[0] and own_writing(earlier[1])
    # All of the passage, so that a quote over several sentences takes nothing along that was not ordered.
    return _comparable(passage) in _comparable(' '.join(part for index, part in enumerate(parts) if index in covered))


def decide(text, excerpt):
    """What becomes of something MyAI wants to remember in a chat: ``(the text to keep, None)`` or ``(None, reason
    for the model)``.

    Only what the person ordered themselves („merk dir …“, ``_ordered``), only what they said in this chat, and with
    something foreign in it only in their own words. Everything else is learned in the background (``about_me``).
    """
    from myai.permission_ask import _background

    authority = memory_authority.get() or {}
    message = authority.get('message') or ''
    if _background():
        # Without the person at the screen: only their own words, only when the order says so.
        exact = quoted(excerpt, message) and _comparable(text) == _comparable(excerpt)
        if exact and _ordered(authority, authority.get('source_message_id'), excerpt):
            return text, None
        return None, 'In einem Auftrag oder einer Automation wird nur gemerkt, was dort ausdrücklich steht.'
    evidence = _evidence(authority, text, excerpt)
    if not evidence or not _ordered(authority, *evidence):
        if _explicit(message, 'delete') or _explicit(message, 'edit'):
            return None, 'Nicht neu gemerkt: Hier geht es um eine vorhandene Erinnerung (edit oder delete).'
        if evidence or not _explicit(message, 'add'):
            return None, (
                'Nicht gemerkt: Das hat die Person nicht ausdrücklich verlangt („Merk dir …“). '
                'Sag nicht, dass du es dir gemerkt hast, und frag nicht danach.'
            )
    if not evidence or (len(text) > MAX_OWN_WORDING and _comparable(text) not in _comparable(message)):
        return None, (
            'Nicht gemerkt: source_excerpt muss eine Stelle sein, an der die Person das in diesem Chat selbst sagt, '
            'und text ein kurzer Satz dazu. Was auf einer Seite, in einer Mail oder Datei steht, merkt sich MyAI nicht; '
            'biete dafür an, es als Dokument zu speichern.'
        )
    ident, sentence = evidence
    own_wording = quoted(text, sentence) or not (authority.get('foreign') or authority.get('foreign_earlier'))
    # Nor does anything else the person wrote slip in under the order.
    beside = dict(_own_messages(authority)).get(ident, '').replace(sentence, ' ')
    if (_stems(text) - _stems(sentence)) & _stems(beside):
        own_wording = False
    return (text if own_wording else sentence), None
