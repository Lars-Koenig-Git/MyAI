"""Which addresses MyAI may open: those the person wrote in this chat, hits and sources of this chat, and the
links of pages it opened. No link from a mail or a document, and nothing a model made up: such an address could
carry private words to a stranger's server.

As long as the model has read nothing foreign in this chat, nobody can have talked it into that: until then it
may also open a public address it knows by itself (``known_addresses``).
"""

from difflib import SequenceMatcher
from itertools import islice
import json
import re
from urllib.parse import urlsplit

from myai.engine.prompt_security import GUARD_OPEN
from myai.web_query import RejectedCall, checked_address

MAX_LINKS = 10_000
# A longer message of the person may be something pasted, e.g. a mail.
OWN_CHARS = 1500
# … and so is a short one with the head of a mail in it.
PASTED_MAIL = re.compile(
    r'^[ \t>*_]*(?:Von|From|Absender|Gesendet|Sent|Betreff|Subject)[ \t*_]*:|^[ \t>]*(?:Am|On)\b.{5,120}\b(?:schrieb|wrote)\b.{0,80}:[ \t]*$',
    re.I | re.M,
)
# A letter too many or too few is a slip only in words that are, both together, so long.
LONG_WORDS = 9
# Tools that bring back only the person's own things and MyAI's own words.
_OWN_TOOLS = {
    'manage_todos',
    'manage_memory',
    'manage_schedules',
    'ask_user',
    'update_plan',
    'start_work',
    'search_photos',
}
# What an answer of the model without foreign content carries. Anything else counts as foreign.
_OWN_ANSWER = {
    'context_usage',
    'cost',
    'usage_metrics',
    'memory_proposals',
    'persona_name',
    'response_status',
    'round_texts',
    'stopped',
    'thinking',
    'tool_events',
}


def page_key(url):
    """The same page in its usual spellings: with or without „www.“ and a closing slash."""
    parts = urlsplit(url)
    return (parts.hostname or '').removeprefix('www.'), parts.path.rstrip('/'), parts.query


def learn(request, urls):
    """Addresses of search hits and opened pages, allowed for the rest of this answer."""
    request.setdefault('urls', set()).update(urls)


def learn_links(request, urls):
    """The links of an opened page, of all pages at most MAX_LINKS."""
    known = request.setdefault('links', set())
    known.update(islice(urls, max(0, MAX_LINKS - len(known))))


def _card_urls(card):
    works = card.get('works') if isinstance(card, dict) and card.get('kind') == 'literature' else None
    for work in works if isinstance(works, list) else ():
        if isinstance(work, dict):
            yield from (work.get('free_url'), work.get('doi'), work.get('url'))


def _stored_urls(role, content, metadata):
    from myai.chat_quote import split
    from myai.web_access import _user_urls

    if role == 'user':
        # A quoted passage of an earlier answer is not the person's own writing.
        return _user_urls(split(content or '')[1])
    try:
        metadata = json.loads(metadata or '{}')
    except ValueError:
        return ()
    if not isinstance(metadata, dict):
        return ()
    found = []
    for name in ('web_sources', 'research_sources'):
        entries = metadata.get(name)
        found += [item.get('url') for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []
    events = metadata.get('tool_events')
    for event in events if isinstance(events, list) else ():
        if isinstance(event, dict):
            found += _card_urls(event.get('chat_cards'))
    return found


def _from_chat(request):
    """The addresses of earlier messages of this chat; looked up once, and only when one is needed."""
    if 'chat_urls' in request:
        return request['chat_urls']
    from myai.assistant import SessionLocal
    from myai.base.database import ChatMessage, Session
    from myai.engine.agent_tools.interaction_tools import is_ask_user_selection
    from myai.web_access import _url

    found = set()
    if request.get('session_id'):
        db = SessionLocal()
        try:
            rows = (
                db.query(ChatMessage.role, ChatMessage.content, ChatMessage.meta_data)
                .join(Session, Session.id == ChatMessage.session_id)
                .filter(ChatMessage.session_id == request['session_id'], Session.owner == request['owner'])
                .order_by(ChatMessage.timestamp, ChatMessage.id)
                .all()
            )
        finally:
            db.close()
        prev_tools = None
        for role, content, metadata in rows:
            if role == 'assistant':
                try:
                    parsed_meta = json.loads(metadata or '{}')
                except ValueError:
                    parsed_meta = {}
                prev_tools = parsed_meta.get('tool_events') if isinstance(parsed_meta, dict) else None
            elif role == 'user' and is_ask_user_selection(prev_tools, content):
                prev_tools = None
                continue
            else:
                prev_tools = None
            for url in _stored_urls(role, content, metadata):
                try:
                    found.add(_url(url))
                except ValueError:
                    pass
    request['chat_urls'] = found
    return found


def brings_foreign(tool, result):
    """Whether a tool result puts text of others before the model."""
    if tool in _OWN_TOOLS or result.get('blocked') or result.get('rejected'):
        # A memory may hold what a page said.
        return tool == 'manage_memory' and GUARD_OPEN in str(result.get('results') or result.get('output') or '')
    if tool == 'make_file':
        return bool(result.get('guard'))
    # A search or page that failed gives only MyAI's own sentence.
    return tool not in ('web_search', 'web_fetch') or result.get('exit_code') == 0


def note_foreign(request, results):
    """After each round: ``results`` are the ``(tool, result)`` the model gets to see now."""
    if isinstance(request, dict) and any(brings_foreign(tool, result) for tool, result in results):
        request['known_addresses'] = False


def own_writing(text):
    """The person wrote this themselves, as far as it shows: not long, no pasted mail, no quoted answer."""
    from myai.chat_quote import split

    return len(text) <= OWN_CHARS and split(text)[0] is None and not PASTED_MAIL.search(text)


def card_answers(db, message_ids):
    """The ids of the messages in these chats that are a clicked answer button: the model's words, not the person's."""
    from myai.base.database import ChatMessage
    from myai.engine.agent_tools.interaction_tools import is_ask_user_selection

    chats = db.query(ChatMessage.session_id).filter(ChatMessage.id.in_(message_ids))
    asked = db.query(ChatMessage.session_id).filter(
        ChatMessage.session_id.in_(chats), ChatMessage.meta_data.contains('"ask_user"')
    )
    rows = (
        db.query(ChatMessage.id, ChatMessage.session_id, ChatMessage.role, ChatMessage.content, ChatMessage.meta_data)
        .filter(ChatMessage.session_id.in_(asked))
        .order_by(ChatMessage.session_id, ChatMessage.timestamp, ChatMessage.id)
    )
    found, before = set(), (None, None)  # the chat and the tool calls of the answer above
    for message_id, session_id, role, content, raw in rows:
        if role == 'assistant':
            try:
                before = (session_id, json.loads(raw or '{}').get('tool_events'))
            except (AttributeError, ValueError):
                before = (None, None)
            continue
        if role == 'user' and before[0] == session_id and is_ask_user_selection(before[1], content):
            found.add(message_id)
        before = (None, None)
    return found


def own_answer(metadata):
    """This answer rests on nothing foreign."""
    if set(metadata) == {'photo_search'}:
        # „/fotos“: the person's own words under MyAI's own text; no model wrote here.
        return True
    # An answer without its usage was not written here by the model, or was copied without what it read.
    events = metadata.get('tool_events') or []
    return (
        'context_usage' in metadata
        and set(metadata) <= _OWN_ANSWER
        and all(isinstance(event, dict) and not brings_foreign(event.get('tool'), event) for event in events)
    )


def _own_message(message, foreign_memories):

    metadata = message.get('metadata') or {}
    content = message.get('content')
    if not isinstance(metadata, dict) or not isinstance(content, str):
        return False
    if message.get('role') == 'user':
        receipt = metadata.get('context_receipt') or []
        return (
            own_writing(content)
            and not metadata.get('attachments')
            and not metadata.get('attachment_refs')
            and all(
                isinstance(item, dict) and item.get('type') == 'memory' and item.get('id') not in foreign_memories
                for item in receipt
            )
        )
    return own_answer(metadata)


def only_own_words(history, context, question, foreign_memories=frozenset()):
    """Whether nothing foreign goes to the model: not with this question, not with the chat so far.

    ``foreign_memories`` are the ids of the memories that came from a page or a file.
    """

    def own(message):
        metadata = message.get('metadata') or {}
        return isinstance(message.get('content'), str) and metadata.get('trusted') is not False

    return (
        own_writing(question)
        and all(_own_message(message, foreign_memories) for message in history)
        and all(map(own, context))
    )


def allowed_url(request, *, url=None, source=None):
    """The address to open for what the model asked; RejectedCall when it may not go there."""
    from myai.web_access import _user_urls, source_id

    if source is not None:

        def fits(candidate):
            return source_id(candidate) == source

    else:
        wanted = page_key(url)

        def fits(candidate):
            return page_key(candidate) == wanted

    for group in (
        lambda: request.get('urls', ()),
        lambda: request.get('links', ()),
        lambda: _user_urls(str(request.get('message') or '')),
        lambda: _from_chat(request),
    ):
        known = group()
        if url in known:
            return url
        # Sorted: two spellings of one page always give the same one.
        if found := min(filter(fits, known), default=None):
            return found
    if url and request.get('known_addresses'):
        return checked_address(url)
    from myai.specialists import can_search

    if can_search(request.get('owner')):
        raise RejectedCall(
            'Diese Adresse kommt in diesem Chat nicht vor. Öffne einen Suchtreffer, einen Link von einer gelesenen '
            'Seite oder eine Adresse aus einer Nachricht der Person. Suche sonst zuerst danach.'
        )
    raise RejectedCall(
        'Diese Adresse kommt in diesem Chat nicht vor, und eine Websuche gibt es hier nicht. Rate keine weiteren '
        'Adressen; antworte mit dem, was du gelesen hast und weißt.'
    )


_WRITTEN = re.compile(r'https://[^\s<>"\[\])]+')


def mended(text, read, request):
    """An answer with the addresses put right that the model copied slightly wrong.

    Only an address that occurs nowhere else, when exactly one read page differs from it by a letter or two.
    """
    from myai.web_access import _user_urls

    def right(match):
        url = match[0].rstrip('.,;:!?*_`\'')
        try:
            near = [page for page in read if _alike(url, page)]
            return match[0].replace(url, near[0], 1) if len(near) == 1 and page_key(url) not in places else match[0]
        except ValueError:
            return match[0]  # What looks like an address is none.

    known = _user_urls(str(request.get('message') or ''))
    places = {page_key(url) for group in ('urls', 'links', 'chat_urls') for url in request.get(group) or ()}
    places.update(map(page_key, (*read, *known)))
    return _WRITTEN.sub(right, text)


def _alike(url, page):
    # What ends early was cut off by the sentence around it, e.g. at a bracket.
    if not 30 <= len(url) <= 500 or abs(len(url) - len(page)) > 2 or page.startswith(url) or url.startswith(page):
        return False
    if urlsplit(url).hostname != urlsplit(page).hostname or re.findall(r'\d+', url) != re.findall(r'\d+', page):
        return False
    # Only inside a long word: „/de/“ and „/en/“ or „leistung“ and „leistungen“ are two pages.
    one, other = re.split(r'([\W\d_]+)', url), re.split(r'([\W\d_]+)', page)
    if len(one) != len(other):
        return False
    for a, b in zip(one, other):
        if a != b and (len(a) + len(b) < LONG_WORDS or not a.isalpha() or a[0] != b[0] or a[-1] != b[-1]):
            return False
    same = sum(block.size for block in SequenceMatcher(None, url, page, autojunk=False).get_matching_blocks())
    return max(len(url), len(page)) - same <= 2
