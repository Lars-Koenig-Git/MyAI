"""One answer of the public web, read within limits: packed or not, text, HTML or PDF; its links; a part of it."""

import codecs
from itertools import islice
import re
import time
from urllib.parse import unquote, urljoin, urlsplit
import zlib

from myai.web_html import MAX_ANCHORS, read_html

MAX_BYTES = 1024 * 1024  # of text, after unpacking
MAX_SECONDS = 20
MAX_LINKS = 300
SHOWN_LINKS = 50
SHOWN_LINK_CHARS = 4000
PART = 12000  # characters of one read …
LARGE_PART = 40000  # … for a model that takes in much at once, from …
LARGE_MODEL = 80000  # … so many tokens
_PDF = 'application/pdf'
_RAW_KINDS = {'text/plain', 'text/markdown', 'text/csv', 'application/json', _PDF}
_KINDS = _RAW_KINDS | {'', 'text/html', 'application/xhtml+xml', 'application/xml', 'text/xml'}
_PDF_KINDS = {_PDF, 'application/x-pdf', 'application/octet-stream', 'binary/octet-stream'}
_ALPHABETS = re.compile(
    r'ascii|utf-(?:8|8-sig|16|16-le|16-be)|iso8859-\d+|cp(?:437|85\d|866|874|932|949|950|125\d)|koi8-[ru]|mac-roman'
    r'|shift_jis|euc_jp|iso2022_jp|gb2312|gbk|gb18030|big5|big5hkscs|euc_kr|tis-620'
)
_ADDRESS = re.compile(r'https://[^\s<>"\]]{4,500}')


class _Unpacker:
    """A gzip or deflate answer, unpacked in bounded steps: a tiny file must not become a huge one in memory."""

    def __init__(self, encoding):
        self._deflate = encoding == 'deflate'
        self._stream = None
        if encoding in ('gzip', 'x-gzip'):
            self._stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif self._deflate:
            self._stream = zlib.decompressobj()
        elif encoding not in ('', 'identity'):
            raise ValueError('Diese Webseite ist in einer Form gepackt, die MyAI nicht lesen kann.')

    def __call__(self, chunk, most):
        """At most ``most`` bytes of the unpacked chunk."""
        if self._stream is None:
            return chunk[:most]
        try:
            return self._stream.decompress(chunk, most)
        except zlib.error:
            if not self._deflate:
                raise ValueError('Die gepackte Webseite ist beschädigt.') from None
        # Some servers send „deflate“ without its frame.
        self._deflate, self._stream = False, zlib.decompressobj(-zlib.MAX_WBITS)
        return self(chunk, most)


def _encoding(response, body):
    name = response.charset_encoding
    if not name:
        # Older pages name their letters only in the text.
        named = re.search(rb'<meta[^>]{0,200}?charset=["\']?([\w-]{1,30})', body[:4096], re.I)
        name = named[1].decode() if named else 'utf-8'
    try:
        name = codecs.lookup(name).name
    except (LookupError, ValueError):
        return 'utf-8'
    # Python knows more „letters“ than the web: hex or punycode would fail or take minutes.
    return name if _ALPHABETS.fullmatch(name) else 'utf-8'


def read_response(response, url, authorize):
    """The page behind a successful answer: ``{url, text, partial, type}``; a PDF as its text."""
    from myai.pdf_fill import MAX_PDF_BYTES, PdfError, extract_text

    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError('Die Quelle lieferte keine lesbare Antwort.')
    unpack = _Unpacker(response.headers.get('content-encoding', '').strip().lower())
    kind = response.headers.get('content-type', '').split(';')[0].strip().lower()
    if kind not in _KINDS | _PDF_KINDS:
        raise ValueError('Diese Webquelle ist keine Textseite und kein PDF.')
    body, partial = bytearray(), False
    limit = MAX_PDF_BYTES if kind in _PDF_KINDS | {''} else MAX_BYTES
    deadline = time.monotonic() + MAX_SECONDS
    for chunk in response.iter_raw():
        authorize()
        if time.monotonic() > deadline:
            raise ValueError('Die Webseite antwortet zu langsam.')
        body += unpack(chunk, limit - len(body) + 1)
        if len(body) > limit:
            del body[limit:]
            partial = True
            break
    pdf = body.startswith(b'%PDF-') if kind != _PDF else True
    if kind in _PDF_KINDS and not pdf:
        raise ValueError('Diese Webquelle ist keine Textseite und kein PDF.')
    if not pdf:
        partial = partial or len(body) > MAX_BYTES
        text = bytes(body[:MAX_BYTES]).decode(_encoding(response, body), errors='replace')
        return {'url': url, 'text': text, 'partial': partial, 'type': kind}
    if partial:
        raise ValueError(f'Dieses PDF ist größer als {MAX_PDF_BYTES // (1024 * 1024)} MB.')
    try:
        text, partial = extract_text(bytes(body))
    except PdfError as error:
        raise ValueError(str(error)) from None
    authorize()
    if not text.strip():
        raise ValueError('Das PDF enthält keinen lesbaren Text, vermutlich ist es eingescannt.')
    return {'url': url, 'text': text, 'partial': partial, 'type': _PDF}


def page_content(page):
    """``(title, text, links, complete)`` of a downloaded page: its readable text without scripts, menus and
    footers, and ``[(text, url)]`` of its public links, the content's before those of menus and footers."""
    if page['type'] in _RAW_KINDS:
        name = unquote(urlsplit(page['url']).path.rsplit('/', 1)[-1])
        title = name[:300] if page['type'] == _PDF and name else page['url']
        found = (('', match[0].rstrip('.,;!?)')) for match in islice(_ADDRESS.finditer(page['text']), MAX_ANCHORS))
        return title, page['text'], _links(page['url'], found), True
    title, text, anchors, base, complete = read_html(page['text'])
    return title or page['url'], text, _links(urljoin(page['url'], base), anchors, page['url']), complete


def _links(base, anchors, page=''):
    from myai.web_access import _url, encrypted

    found = {}
    for text, href in anchors:
        try:
            url = urljoin(base, href.strip())
            url = _url(encrypted(url)) if url.startswith('http') else None
        except ValueError:
            continue
        if not url or url == page:
            continue
        found[url] = found.get(url) or text
        if len(found) == MAX_LINKS:
            break
    return [(text, url) for url, text in found.items()]


def shown_links(links, find=''):
    """The links as lines for the model; with a search text only those that match it."""
    words = find.casefold().split()
    if words:
        links = [link for link in links if all(word in ' '.join(link).casefold() for word in words)]
    lines, room = [], SHOWN_LINK_CHARS
    for text, url in links[:SHOWN_LINKS]:
        line = f'- {text}: {url}' if text else f'- {url}'
        if len(line) > room:
            break
        room -= len(line)
        lines.append(line)
    return lines


def part_for(tokens):
    """How much of a page one read shows a model that takes in so many tokens; 0 when nobody knows."""
    return LARGE_PART if tokens >= LARGE_MODEL else PART


def part_of(text, offset=0, find='', part=PART):
    """``(start, end, note)`` of the part of a long text to show."""
    note = ''
    start = min(offset, len(text))
    if words := find.split():
        pattern = r'\s+'.join(re.escape(word) for word in words)
        places = [match.start() for match in re.finditer(pattern, text, re.I)]
        hit = next((place for place in places if place >= start), None)
        if hit is None:
            return (
                start,
                start,
                f'„{find}“ steht nicht in diesem Text.'
                if not places
                else (f'„{find}“ steht nur weiter vorn, ab Zeichen {places[0]}.'),
            )
        start = max(start, hit - 500)
        later = [str(place) for place in places if place >= start + part][:6]
        note = f'„{find}“ steht auch ab Zeichen {", ".join(later)}.' if later else ''
    return start, min(start + part, len(text)), note
