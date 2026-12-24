"""Suchbegriffe für die Fachliteratur (Literatur 2).

Search strings for OpenAlex, also English ones, come from an own model request that sees only the
question the person typed (and their answers to MyAI's questions about it): no chat history, no
memories, no documents, no hits, no tools. The code then checks every string (``checked_search``).
So foreign text in a mail, a page or an abstract can never send something private out through a search.

The same step serves the Literaturrecherche (a whole plan) and Deep Research (a few strings for a question
that asks for research).
"""

import asyncio
from contextlib import aclosing
import json
import re
import unicodedata

MAX_CHARS = 200
MAX_OPERATORS = 5
MAX_WORD = 25  # characters of one word …
# … except a word of letters only, written like a word (no capitals after its first letter): German joins words
# into one („Arbeitsunfähigkeitsbescheinigung“, 32). A key or token mixes cases or digits and stays out.
MAX_COMPOUND = 40
MAX_MIXED_WORD = 10  # a word of letters and digits („CYP2D6“, „COVID19“); longer ones look like an identifier
MAX_DIGIT_RUN = 4  # a year; phone numbers, account numbers and the like are longer
MAX_DIGITS = 8
KINDS = ('core', 'synonym', 'counter', 'german')
_OPERATORS = {'AND', 'OR', 'NOT'}
_QUOTES = str.maketrans({'“': '"', '”': '"', '„': '"', '«': '"', '»': '"', '–': '-', '—': '-', '‐': '-', '‑': '-'})
_APOSTROPHES = str.maketrans('', '', "'’‘`´")
# Letters and digits of any script, space, hyphen, double quote, parentheses. No @ . / : _ # = & ? and so on:
# an e-mail address, a link, a file path or a key cannot be written with these characters.
_ALLOWED = re.compile(r'(?:[^\W_]|[ \-"()])+')
_WORD = re.compile(r'[^\W_]+')

PLAN_PROMPT = (
    'You plan a search for scientific literature in OpenAlex (it searches titles and abstracts). '
    'You get one research question and, if given, a period. Answer with one JSON object and nothing else: '
    '{"subtopics": ["..."], "searches": [{"kind": "core", "query": "..."}]}\n'
    '"subtopics": 3 or 4 short aspects of the question, in the language of the question.\n'
    '"searches": 8 to 10 search strings: for each subtopic one of kind "core" and one of kind "synonym" '
    '(other words for the same thing), one of kind "counter" that looks for the opposite position (for example '
    '"no effect", "null results", limitations), and one of kind "german" in German. The others are in English.\n'
    'A search string has at most 200 characters and at most 5 of the operators AND, OR, NOT (upper case). '
    'It uses only letters, digits, spaces, hyphens, double quotes around a phrase and parentheses. '
    'No names of persons, no addresses, no numbers except years.'
)
SHORT_PROMPT = (
    'You turn one question into search strings for scientific literature in OpenAlex (it searches titles and '
    'abstracts). Answer with one JSON object and nothing else: {"searches": [{"kind": "core", "query": "..."}]}\n'
    'Give exactly 3 search strings: kind "core" with the English technical terms of the question, kind "synonym" '
    'with other English words for the same thing, kind "german" in German. '
    'A search string has at most 200 characters and at most 5 of the operators AND, OR, NOT (upper case). '
    'It uses only letters, digits, spaces, hyphens, double quotes around a phrase and parentheses. '
    'No names of persons, no addresses, no numbers except years.'
)


class ModelFailure(Exception):
    """A model request that gave no usable text; the message is plain German for the person."""


class NoAnswer(ModelFailure):
    """The model was reached, but wrote nothing or stopped in the middle."""


def _digit(char):
    return char.isdigit() or char.isnumeric()


def _compound(word):
    """A long word that reads like a joined German word: letters only, lower case after the first letter."""
    return len(word) <= MAX_COMPOUND and word.isalpha() and word[1:].islower()


def checked_search(value):
    """The search string as it may go to OpenAlex, or None when it breaks one of the rules.

    One line of 3 to 200 characters; only letters, digits, spaces, hyphens, double quotes and parentheses;
    at most five AND/OR/NOT; quotes and parentheses in pairs; no run of more than four digits, at most
    eight digits in all; no word that looks like an identifier (longer than 25 characters only as a joined
    word of up to 40 letters). A digit is every character that stands for
    a number, also „Ⅻ“, „½“, „²“ or „三“.
    """
    if not isinstance(value, str) or len(value) > 4 * MAX_CHARS:
        return None
    # One form for every character first (NFC), so „é“ typed as e + accent is the same letter everywhere.
    value = unicodedata.normalize('NFC', value)
    if any(ord(c) < 32 for c in value.strip()):
        return None
    text = ' '.join(value.translate(_QUOTES).translate(_APOSTROPHES).split())
    if not 3 <= len(text) <= MAX_CHARS or not _ALLOWED.fullmatch(text):
        return None
    words = _WORD.findall(text)
    if sum(word in _OPERATORS for word in words) > MAX_OPERATORS:
        return None
    if text.count('"') % 2:
        return None
    depth = 0
    for char in text:
        depth += (char == '(') - (char == ')')
        if depth < 0:
            return None
    if depth:
        return None
    run = longest = 0
    for char in text:
        run = run + 1 if _digit(char) else 0
        longest = max(longest, run)
    if longest > MAX_DIGIT_RUN or sum(map(_digit, text)) > MAX_DIGITS:
        return None
    meaning = False
    for word in words:
        digits = sum(map(_digit, word))
        letters = len(word) - digits
        if len(word) > MAX_WORD and not _compound(word):
            return None
        if letters and digits and len(word) > MAX_MIXED_WORD:
            return None
        meaning = meaning or (letters >= 3 and word not in _OPERATORS)
    return text if meaning else None


def json_object(text):
    """The JSON object in a model answer (models like to wrap it in a sentence or a code block), or None."""
    if not isinstance(text, str):
        return None
    start, end = text.find('{'), text.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def ask_model(
    record, messages, *, max_tokens, temperature=0.2, timeout=180, count=None, thinking='quick', tries=2
):
    """One request to the approved model without tools; the text it wrote, reasoning left out.

    ``max_tokens``: for the answer itself; the model gets room on top to think before it. One that stops without
    an answer is asked a second time (``tries``).
    ``count``: a dict that collects what the requests cost, for the report: under „usage“ what MyAI's cost
    counter noted for them (usage_costs.note), and the characters sent and received (reasoning included) for
    the case that nothing was noted. The caller has set ``approved_model`` and ``payer`` (the chat turn does).
    """
    until = asyncio.get_running_loop().time() + timeout
    while True:
        tries -= 1
        try:
            return await _ask_once(record, messages, max_tokens, temperature, timeout, count, thinking)
        except NoAnswer:
            timeout = until - asyncio.get_running_loop().time()
            if tries < 1 or timeout < 5:
                raise


async def _ask_once(record, messages, max_tokens, temperature, timeout, count, thinking):
    from myai.assistant import _safe_model_error
    from myai.assistant_context import without_thinking
    from myai.context_usage import with_thinking_room
    from myai.engine.endpoint_resolver import build_headers
    from myai.engine.llm_core import stream_llm
    from myai.usage_costs import counting

    parts, size, thought, done = [], 0, 0, False
    if count is not None:
        count['input'] = count.get('input', 0) + sum(len(m['content']) for m in messages)
        count['requests'] = count.get('requests', 0) + 1
    try:
        with counting({} if count is None else count.setdefault('usage', {})):
            async with asyncio.timeout(timeout):
                async with aclosing(
                    stream_llm(
                        record['base_url'],
                        record['model'],
                        messages,
                        headers=build_headers(record['key'], record['base_url']),
                        temperature=temperature,
                        max_tokens=with_thinking_room(record, max_tokens),
                        timeout=timeout,
                        thinking=thinking,
                    )
                ) as stream:
                    async for chunk in stream:
                        if chunk.startswith('event: error'):
                            line = next((line[6:] for line in chunk.splitlines() if line.startswith('data: ')), '{}')
                            event = json.loads(line)
                            failure = NoAnswer if event.get('code') == 'incomplete_output' else ModelFailure
                            raise failure(_safe_model_error(event))
                        if chunk.startswith('data: [DONE]'):
                            done = True
                            continue
                        if not chunk.startswith('data: '):
                            continue
                        event = json.loads(chunk[6:])
                        if event.get('error'):
                            raise ModelFailure(_safe_model_error(event))
                        delta = event.get('delta')
                        if isinstance(delta, str) and event.get('thinking'):
                            thought += len(delta)  # reasoning is paid for like an answer
                        if isinstance(delta, str) and not event.get('thinking'):
                            size += len(delta)
                            if size > 60000:
                                raise ModelFailure('Die Modellantwort ist zu lang.')
                            parts.append(delta)
    except ModelFailure:
        raise
    except TimeoutError:
        raise ModelFailure('Die Modellanfrage hat zu lange gedauert.') from None
    except ValueError:
        raise ModelFailure('Das Modell hat keine lesbare Antwort geliefert.') from None
    finally:
        if count is not None:
            count['output'] = count.get('output', 0) + size + thought
    text = without_thinking(''.join(parts)).strip()
    if not done or not text:
        raise NoAnswer('Das Modell hat keine vollständige Antwort geliefert.')
    return text


def wishes(owner):
    """What the person wants in every literature search (myai.prompts), for the end of an instruction."""
    from myai.prompts import wish

    return wish(
        owner,
        'literature_search',
        '\nThe person wants this in every literature search; where it says something else than the above, it counts, '
        'but not for the form of your answer:',
    )


def _searches(data, limit):
    """The checked searches of a model answer; one that breaks a rule is left out."""
    rows = data.get('searches') if isinstance(data, dict) else None
    kept, seen = [], set()
    for row in rows[:20] if isinstance(rows, list) else []:
        query = checked_search(row.get('query')) if isinstance(row, dict) else None
        if not query or query.casefold() in seen:
            continue
        seen.add(query.casefold())
        kind = row.get('kind') if row.get('kind') in KINDS else 'core'
        kept.append({'kind': kind, 'query': query})
    return kept[:limit]


async def plan_searches(record, question, *, period='', short=False, count=None, owner=None):
    """{'subtopics', 'searches'} from the question alone; searches may be empty.

    The request holds the instruction (with the person's ``wishes``) and the question (with its period), nothing
    else. A model that gives no answer leaves the searches empty; the callers then search with the words of the question.
    """
    content = 'Question: ' + ' '.join(str(question).split())[:2000]
    if period:
        content += '\nPeriod: ' + period
    messages = [
        {'role': 'system', 'content': (SHORT_PROMPT if short else PLAN_PROMPT) + wishes(owner)},
        {'role': 'user', 'content': content},
    ]
    try:
        data = json_object(await ask_model(record, messages, max_tokens=500 if short else 1500, count=count))
    except NoAnswer:
        data = None
    searches = _searches(data, 3 if short else 10)
    topics = data.get('subtopics') if isinstance(data, dict) else None
    subtopics = [
        ' '.join(topic.split())[:120]
        for topic in (topics[:4] if isinstance(topics, list) else [])
        if isinstance(topic, str) and topic.strip()
    ]
    return {'subtopics': [] if short else subtopics, 'searches': searches}


def question_search(question):
    """The fallback when no planned string passed: the words of the question itself, as far as they pass."""
    kept = [word for word in _WORD.findall(str(question or '')) if len(word) >= 3 and word not in _OPERATORS]
    text = ''
    for word in kept[:12]:
        if checked_search((text + ' ' + word).strip()):
            text = (text + ' ' + word).strip()
    return checked_search(text)
