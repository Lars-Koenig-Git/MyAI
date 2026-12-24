"""The title, readable text and links of a page, read in one pass without a tree.

Pages are written by strangers. A tree of one megabyte of broken HTML can keep a core busy for minutes,
and a thread cannot be stopped; here the work grows only with the size of the page, and it ends after MAX_SECONDS.
"""

from collections import Counter
from html.parser import HTMLParser
import re
import time

MAX_SECONDS = 5
MAX_ANCHORS = 3000
MAX_LINK_TEXT = 120
_STEP = 16 * 1024
_MOST_LEFT = 2000  # of an unfinished tag at the end that the parser may still try to make sense of
_VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
_SKIPPED = frozenset(('script', 'style', 'noscript', 'svg', 'nav', 'footer'))
_NO_TEXT = frozenset(('script', 'style', 'noscript', 'template'))
_REGIONS = ('main', 'article', 'body')
_HIDDEN = re.compile(r'<!--(-?>)?|<(script|style)\b', re.I)
# A picture inside the page: megabytes without a word.
_EMBEDDED = re.compile(r'\bdata:[\w/+.;=-]{0,100},[^"\'\s<>]{200,}', re.I)


class _TooSlow(Exception):
    pass


def _without_hidden(html):
    """The page without its scripts, comments and embedded pictures, so that none of them is parsed."""
    html = _EMBEDDED.sub('', html)
    parts, place = [], 0
    while match := _HIDDEN.search(html, place):
        parts.append(html[place : match.start()])
        name = (match[2] or '').lower()
        if match[1]:  # <!--> is a whole comment
            parts.append('<!---->')
            place = match.end()
            continue
        end = re.compile(f'</{name}' if name else '--!?>', re.I).search(html, match.end())
        if not end:
            return ''.join(parts)
        parts.append(f'<{name}>' if name else '<!---->')
        place = end.start() if name else end.end()
    return ''.join(parts) + html[place:]


class _Reader(HTMLParser):
    def __init__(self, skipped=_SKIPPED):
        super().__init__(convert_charrefs=True)
        self._skipped = skipped
        self.pieces, self.title, self.base = [], '', ''
        self.anchors = []  # [href, title, text pieces, in a menu or footer, number of pieces before it]
        self.regions = {}  # the first of each name: [first piece, piece after the last, its depth]
        self._open, self._counts, self._skipping = [], Counter(), 0
        self._data, self._anchor, self._room, self._seen = [], None, 0, 0
        self._until = time.monotonic() + MAX_SECONDS

    def _flush(self):
        text = ''.join(self._data).strip()
        self._data.clear()
        if not text:
            return
        if self._skipping == 0:
            self.pieces.append(text)
            if not self.title and self._open and self._open[-1] == 'title':
                self.title = text
        if self._anchor and self._room > 0:
            self._anchor[2].append(text[: self._room])
            self._room -= len(text) + 1

    def _tick(self):
        self._seen += 1
        if self._seen % 256 == 0 and time.monotonic() > self._until:
            raise _TooSlow

    def handle_data(self, data):
        self._tick()
        self._data.append(data)

    def handle_comment(self, data):
        self._flush()

    handle_decl = handle_pi = unknown_decl = handle_comment

    def handle_starttag(self, tag, attrs):
        self._tick()
        self._flush()
        if tag == 'base' and not self.base:
            self.base = next((value for name, value in attrs if name == 'href' and value), '')
        if tag in _VOID:
            return
        self._open.append(tag)
        self._counts[tag] += 1
        self._skipping += tag in self._skipped
        if tag in _REGIONS and tag not in self.regions and not self._skipping:
            self.regions[tag] = [len(self.pieces), None, len(self._open)]
        if tag == 'a':
            attributes = dict(reversed(attrs))
            self._anchor = None
            if attributes.get('href') and len(self.anchors) < MAX_ANCHORS:
                self._anchor = [
                    attributes['href'],
                    attributes.get('title') or '',
                    [],
                    self._skipping > 0,
                    len(self.pieces),
                ]
                self._room = MAX_LINK_TEXT
                self.anchors.append(self._anchor)

    def handle_endtag(self, tag):
        self._tick()
        self._flush()
        if tag == 'a':
            self._anchor = None
        while self._counts[tag]:
            if self._open[-1] in _REGIONS:
                region = self.regions.get(self._open[-1])
                if region and region[2] == len(self._open):
                    region[1:] = [len(self.pieces), None]
            closed = self._open.pop()
            self._counts[closed] -= 1
            self._skipping -= closed in self._skipped
            if closed == tag:
                break

    def read(self, html):
        """True when the whole page was read."""
        try:
            for start in range(0, len(html), _STEP):
                self.feed(html[start : start + _STEP])
                if time.monotonic() > self._until:
                    raise _TooSlow
            if len(self.rawdata) <= _MOST_LEFT or '<' not in self.rawdata:
                self.close()
        except _TooSlow:
            return False
        finally:
            self._flush()
        return True


def read_text(html):
    """All readable text, a line per piece: a mail has no menus to leave out."""
    reader = _Reader(_NO_TEXT)
    complete = reader.read(_without_hidden(html))
    return '\n'.join(reader.pieces if complete else [*reader.pieces, '[Der Rest ließ sich nicht lesen.]'])


def read_html(html):
    """``(title, text, anchors, base, complete)``; anchors as (text, href), what the page is about first."""
    reader = _Reader()
    complete = reader.read(_without_hidden(html))
    spans = [(reader.regions[name][0], reader.regions[name][1]) for name in _REGIONS if name in reader.regions]
    first, last = next((span for span in spans if any(reader.pieces[slice(*span)])), (0, None))

    def rank(anchor):
        inside = first <= anchor[4] and (last is None or anchor[4] <= last)
        return anchor[3], not inside

    anchors = []
    for href, title, pieces, *_ in sorted(reader.anchors, key=rank):
        anchors.append((' '.join(' '.join(pieces or [title]).split())[:MAX_LINK_TEXT], href))
    return reader.title[:300], ' '.join(reader.pieces[first:last]), anchors, reader.base, complete
