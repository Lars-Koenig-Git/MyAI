"""MyAI itself checks that a quote stands on the page the chat read; the model cannot claim it (Paket 16a).

``flat`` and ``whole_words`` are the word-for-word test of ``literature_report.checked_quote``. ``check`` is the test of
one value of the comparison table, a pure function of the page text, the quote (Fundstelle), the subject (Bezug) and
the value, in five stages, each of which must hold:

* ``stelle``: the words and numbers of the quote stand on the page in the same order, one right after the other (a
  number is one piece with its decimal and thousands separators: „6,50“ is not „6 | 50“, „12,15“ is not „12 - 15“),
* ``wert``: the value stands in that place of the page (numbers as fractions: 6,50 = 6.50 €),
* ``bezug``: the words of the subject stand there before the value,
* ``zahl``: between the subject and the value stands no other number (not „Kleines 6,50 / Großes 9,50“ for Großes),
* ``adresse``: the quote, or the subject with the value, does not stand in the address of the page itself (a search page
  that repeats the question proves nothing).

Known limit, not solved: in a table laid flat („Kleines Frühstück Großes Frühstück 6,50 9,50“) the numbers stand apart from
their subjects; the check cannot tell which number belongs to which and lets a wrong pair pass („Großes Frühstück“ with 6,50).

Two honest outcomes, not all or nothing: ``stelle`` and ``adresse`` fail hard, nothing is kept: the quote is
not on the page, or the page only repeats the question. ``wert``, ``bezug`` and ``zahl`` fail softly (``Result.weich``): the
quote does stand on the page word for word, only the value cannot be confirmed in it („Di–Fr“ for „Dienstag bis Freitag“, the
subject named only by the column). The caller keeps such a value, with link, day and quote, and never calls it checked; the
person compares it. One exception: a value whose numbers do not stand in the quote at all (a price heard elsewhere, a made-up
one) is no find in that quote: ``wert`` fails hard.

``Result.stage`` names the first stage that failed, ``Result.sentence`` says in one sentence what to do. ``ausschnitt`` gives
the place of the page that fits the value or the subject (at most ``AUSSCHNITT`` characters), so that a second try can
succeed. The page text is foreign text: it is only compared and quoted, never read as an instruction.
"""

import re
from typing import NamedTuple
from urllib.parse import unquote_plus

from myai.tables import rechnen

STAGES = ('stelle', 'wert', 'bezug', 'zahl', 'adresse')
WEICH = ('wert', 'bezug', 'zahl')  # the quote stands on the page; the value is not confirmed in it
AUSSCHNITT = 200
SENTENCES = {
    'stelle': 'Die Fundstelle steht nicht wörtlich auf der Seite. Nimm einen kurzen Satz genau so, wie er dort steht.',
    'wert': 'Der Wert steht nicht in der Fundstelle. Nimm die Zeile, in der er steht.',
    'bezug': 'In der Fundstelle steht der Bezug nicht vor dem Wert. Nimm die Zeile mit dem Angebot und seinem Wert.',
    'zahl': 'Zwischen Bezug und Wert steht eine andere Zahl, der Wert gehört vielleicht zu etwas anderem. '
    'Nimm eine Fundstelle, in der der Wert gleich hinter dem Bezug steht.',
    'adresse': 'Die Fundstelle steht schon in der Adresse der Seite, etwa einer Suchseite. Nimm die Seite des Anbieters.',
}
# What the person reads when a value was not entered: one short sentence, no page text (the model gets ``SENTENCES``).
KURZ = {
    'seite': 'Die Seite wurde in dieser Antwort nicht gelesen.',
    'stelle': 'Die Textstelle steht so nicht auf der Seite.',
    'wert': 'Der Wert steht nicht in der Textstelle.',
    'bezug': 'Das Angebot steht nicht vor dem Wert.',
    'zahl': 'Zwischen Angebot und Wert steht eine andere Zahl.',
    'adresse': 'Die Textstelle steht nur in der Adresse der Seite.',
}
_TOKEN = re.compile(r'\d+(?:[.,]\d+)*|[^\W\d_]+')
_NOISE = {'eur', 'euro', 'uhr'}  # „6,50 Euro“ and „6,50 €“ are the same value


class Result(NamedTuple):
    ok: bool
    stage: str | None = None  # the first stage that failed (one of STAGES)
    sentence: str = ''
    weich: bool = False  # the quote stands on the page, only the value cannot be confirmed (stage in WEICH)
    ausschnitt: str = ''  # the place of the page that fits value or subject, for a failed stage (never for ``weich``)

    def __bool__(self):
        return self.ok


def flat(text):
    """The words of ``text`` in lower case, single spaces; punctuation, quotes and line breaks do not count."""
    return ' '.join(re.findall(r'\w+', str(text).casefold()))


def whole_words(wanted, text):
    """Whether the words of ``wanted`` stand in ``text`` as whole words, one after the other (both as ``flat``)."""
    return bool(wanted) and f' {wanted} ' in f' {flat(text)} '


def _stuecke(text):
    """The pieces of ``text`` as written, lower case: numbers whole (with their separators) and words, in order."""
    return [match[0].casefold() for match in _TOKEN.finditer(str(text))]


def _tokens_at(pieces):
    """``(token, index of its piece)`` for the pieces as numbers (exact fractions, German or English writing) and words;
    „Euro“ and „Uhr“ do not count."""
    found = []
    for index, piece in enumerate(pieces):
        if piece[0].isdigit():
            number = rechnen.zahl(piece)
            found.append((('n', number if number is not None else piece), index))
        elif piece not in _NOISE:
            found.append((('w', piece), index))
    return found


def _tokens(pieces):
    return [token for token, _ in _tokens_at(pieces)]


def _starts(tokens, wanted):
    return [i for i in range(len(tokens) - len(wanted) + 1) if tokens[i : i + len(wanted)] == wanted]


def check(page_text, stelle, bezug, wert, url=''):
    """Whether ``wert`` of ``bezug`` stands in the quote ``stelle`` on the page ``page_text`` (read from the address(es)
    ``url``, a string or a list): a ``Result``."""
    urls = [url] if isinstance(url, str) else list(url or ())
    page_text, stelle, bezug, wert = str(page_text or ''), str(stelle or ''), str(bezug or ''), str(wert or '')
    result = _check(page_text, stelle, bezug, wert, urls)
    if result.ok:
        return result
    ausschnitt = '' if result.weich else _ausschnitt(page_text, bezug, wert)
    return Result(False, result.stage, SENTENCES[result.stage], result.weich, ausschnitt)


def _check(page_text, stelle, bezug, wert, urls):
    page, quote = _stuecke(page_text), _stuecke(stelle)
    found = _starts(page, quote) if quote else []
    if not found:
        return Result(False, 'stelle')
    if any(_in_adresse(url, quote, _stuecke(bezug), _stuecke(wert)) for url in urls):
        return Result(False, 'adresse')
    tokens = _tokens(page[found[0] : found[0] + len(quote)])  # the place on the page, not the words of the quote
    wanted = _tokens(_stuecke(wert))
    if not wanted or not _starts(tokens, wanted):
        return Result(False, 'wert', weich=_teilweise(tokens, wanted))
    subject = _tokens(_stuecke(bezug))
    if not subject:
        return Result(False, 'bezug', weich=True)
    values = _starts(tokens, wanted)
    after = [(end, at) for end in (i + len(subject) for i in _starts(tokens, subject)) for at in values if at >= end]
    if not after:
        return Result(False, 'bezug', weich=True)
    if all(any(kind == 'n' for kind, _ in tokens[end:at]) for end, at in after):
        return Result(False, 'zahl', weich=True)
    return Result(True)


def _teilweise(tokens, wanted):
    """Whether the value is at least named in the place: all its numbers stand there, a value without numbers has a word there."""
    numbers = [token for token in wanted if token[0] == 'n']
    return all(number in tokens for number in numbers) if numbers else any(token in tokens for token in wanted)


def _ausschnitt(page_text, bezug, wert):
    """The place of the page where ``bezug`` stands right before ``wert``, else where ``wert`` stands, else ``bezug``: the
    text as written there, at most ``AUSSCHNITT`` characters around it, whitespace collapsed, quotes taken out. '' if
    neither stands on the page."""
    found = [(match[0].casefold(), match.start(), match.end()) for match in _TOKEN.finditer(page_text)]
    tokens = _tokens_at([piece for piece, _, _ in found])
    kinds = [kind for kind, _ in tokens]
    where = {'subject': _tokens(_stuecke(bezug)), 'value': _tokens(_stuecke(wert))}
    spans = {name: [(tokens[i][1], tokens[i + len(want) - 1][1]) for i in _starts(kinds, want)] if want else []
             for name, want in where.items()}  # fmt: skip
    best = None
    for first, last in spans['subject']:
        near = [
            end for start, end in spans['value'] if first <= start and found[end][2] - found[first][1] <= AUSSCHNITT
        ]
        if near:
            best = (first, near[0])
            break
    if best is None:
        best = (spans['value'] or spans['subject'] or [None])[0]
    if best is None:
        return ''
    start, end = found[best[0]][1], found[best[1]][2]
    room = max(0, AUSSCHNITT - (end - start)) // 2
    begin, stop = max(0, start - room), min(len(page_text), end + room)
    text = ' '.join(page_text[begin:stop].split()).replace('„', "'").replace('“', "'").replace('"', "'")
    if begin > 0 and page_text[begin - 1].strip():
        text = text.partition(' ')[2] or text  # no cut-off word at the beginning
    if stop < len(page_text) and page_text[stop].strip():
        text = text.rpartition(' ')[0] or text
    return ('…' if begin > 0 else '') + text + ('…' if stop < len(page_text) else '')


def _in_adresse(url, quote, subject, value):
    """Whether the quote, or subject and value both, stand in the decoded address (path and query) of the page."""
    address = _tokens(_stuecke(unquote_plus(str(url or ''))))
    quote, subject, value = _tokens(quote), _tokens(subject), _tokens(value)
    if quote and _starts(address, quote):
        return True
    return bool(subject and value and _starts(address, subject) and _starts(address, value))
