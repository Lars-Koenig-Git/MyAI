"""„Nachfragen“ (CA2a): eine markierte Stelle aus einer Antwort steht als Zitat über der eigenen Frage.

Gespeichert wird das Zitat im Text der Frage, als Markdown-Zitat vor einer Leerzeile::

    > markierte Stelle
    > zweite Zeile

    Frage der Person

So geht es mit dem Chat in den Geräteabgleich, in die Sicherung und in die Suche, ohne neues
Speicherformat, und auch ältere MyAI zeigen es als Zitat. Das Modell bekommt es nie als Teil der Frage:
``split`` trennt es wieder ab, es geht als Bezugstext (Daten, keine Anweisung) vor die Frage.
``myai/web/js/myaiChatQuote.js`` hat dieselben zwei Regeln.
"""

import re

MAX_QUOTE_CHARS = 4000
# The edges trimmed here are exactly those of String.prototype.trim in the browser (with U+FEFF),
# so browser and server read the same stored text alike.
_EDGES = re.compile(
    '^[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+|'
    '[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+$'
)
_HALF_PAIR = re.compile('[\ud800-\udfff]')


def trim(text):
    """``text.trim()`` as in the browser."""
    return _EDGES.sub('', text)


QUOTE_LABEL = 'Textstelle aus einer früheren Antwort, auf die sich die folgende Frage der Person bezieht'


def clean(value):
    """The quote of a request: None without one; raises ValueError for anything that is not a usable quote."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('quote')
    text = trim(value.replace('\r\n', '\n').replace('\r', '\n'))
    # Half of a character pair (cut in the middle of an emoji) cannot be stored.
    if not text or len(text) > MAX_QUOTE_CHARS or _HALF_PAIR.search(text):
        raise ValueError('quote')
    return text


def compose(quote, question):
    """The stored text of a question with its quote."""
    if not quote:
        return question
    return '\n'.join('> ' + line if line else '>' for line in quote.split('\n')) + '\n\n' + question


def split(content):
    """``(quote, question)`` of a stored question; ``(None, content)`` for one without a quote."""
    if not isinstance(content, str) or not content.startswith('>'):
        return None, content
    lines = content.split('\n')
    quoted = []
    for index, line in enumerate(lines):
        if line.startswith('>'):
            quoted.append(line[2:] if line.startswith('> ') else line[1:])
            continue
        question = '\n'.join(lines[index + 1 :])
        quote = trim('\n'.join(quoted))
        if line == '' and quote and trim(question):
            return quote, question
        break
    return None, content


def model_messages(content):
    """The model's view of a stored question: the quote as reference data, then the question itself."""
    from myai.engine.prompt_security import untrusted_context_message

    quote, question = split(content)
    if quote is None:
        return [{'role': 'user', 'content': content}]
    return [untrusted_context_message(QUOTE_LABEL, quote), {'role': 'user', 'content': question}]
