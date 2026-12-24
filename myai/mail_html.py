"""The HTML part of an outgoing mail and the text part made from it (mail editor, 6.12.).

The mail window writes with the document editor and sends the person's own text as HTML from its
own serializer (mailHtml in myai/web/js/myaiMailText.js); the signature is written the same way.
The server never trusts that HTML and never repairs it: it reads exactly the form mailHtml writes
(read below, one pass over the text, nesting at most MAX_DEPTH deep) and refuses everything else.
That form holds only these elements, a web or mail link and the first number of a list, no
pictures, styles, scripts or comments. From the same tree the server writes the text part, so text
and HTML always say the same. The quoted mail is plain text; the server adds it, and the
signature, to both parts the same way. The window compares the HTML it shows with the mail the
server fixed (sameMailAsShown) before it may skip the question.
"""

import re

BLOCKS = frozenset({'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'pre', 'blockquote', 'table', 'ul', 'ol'})
INLINE = frozenset({'br', 'strong', 'em', 's', 'code', 'a'})
VOID = frozenset({'br', 'hr'})
# What may stand inside each element; text only where "text" is listed.
_INLINE = INLINE | {'text'}
CONTENT = {
    '': BLOCKS,
    'blockquote': BLOCKS,
    'li': BLOCKS | _INLINE,
    'ul': frozenset({'li'}),
    'ol': frozenset({'li'}),
    'table': frozenset({'tr'}),
    'tr': frozenset({'th', 'td'}),
    'pre': frozenset({'text'}),
    'code': frozenset({'text'}),
    **{tag: _INLINE for tag in ('p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'th', 'td', 'strong', 'em', 's', 'a')},
}
MAX_DEPTH = 50
# Links go only to web pages and mail addresses; the same rule as mailHref in myaiMailText.js.
LINK = re.compile(r'(?:https?://|mailto:)[^\x00-\x20\x7f\\<>"]*', re.I)
MAX_LINK = 2000
SEPARATOR = '-- '
MARKERS = ('---------- Weitergeleitete Nachricht ----------', '---------- Ursprüngliche Nachricht ----------')
# Control characters are no text of a mail (tab and line end are), nor is half a character pair
# (a cut emoji): it cannot be written as UTF-8.
CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]')
_TOKEN = re.compile(r'<(/?)([a-z][a-z0-9]*)((?: href="[^"<>]*"| start="[0-9]{1,9}")?)>|([^<>]+)')
_ENTITY = re.compile(r'&(amp|lt|gt|quot|#39);')
_CHARS = {'amp': '&', 'lt': '<', 'gt': '>', 'quot': '"', '#39': "'"}


class Invalid(ValueError):
    """Not the HTML the mail window writes."""


def escape(value):
    """The same escaping as escapeHtml in myaiRichText.js."""
    return (
        value.replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
        .replace('"', '&quot;')
        .replace("'", '&#39;')
    )


def safe_link(value):
    return value if isinstance(value, str) and len(value) <= MAX_LINK and LINK.fullmatch(value) else ''


def _unescape(value):
    """The text of escaped HTML, only when it is escaped exactly as escape() writes it."""
    text = _ENTITY.sub(lambda match: _CHARS[match.group(1)], value)
    if escape(text) != value or CONTROL.search(text):
        raise Invalid('Der Text der Mail ist ungültig.')
    return text


def _attributes(tag, raw):
    if tag == 'a':
        href = _unescape(raw[7:-1]) if raw.startswith(' href="') else ''
        if not safe_link(href):
            raise Invalid('Der Text der Mail ist ungültig.')
        return {'href': href}
    if tag == 'ol' and raw:
        start = raw[8:-1] if raw.startswith(' start="') else ''
        if not start.isdigit() or str(int(start)) != start or int(start) < 2:
            raise Invalid('Der Text der Mail ist ungültig.')
        return {'start': start}
    if raw:
        raise Invalid('Der Text der Mail ist ungültig.')
    return {}


def parse(html):
    """The tree of HTML exactly as mailHtml writes it; Invalid for anything else.

    One pass from left to right: each piece is a tag of CONTENT or escaped text, every element
    is closed in order, nothing deeper than MAX_DEPTH, no link inside a link.
    """
    root = ('', {}, [])
    open_ = [root]
    links = 0
    at = 0
    while at < len(html):
        match = _TOKEN.match(html, at)
        if not match:
            raise Invalid('Der Text der Mail ist ungültig.')
        at = match.end()
        closing, tag, raw, text = match.groups()
        parent = open_[-1]
        if text is not None:
            if 'text' not in CONTENT[parent[0]]:
                raise Invalid('Der Text der Mail ist ungültig.')
            children = parent[2]
            value = _unescape(text)
            if children and isinstance(children[-1], str):
                children[-1] += value
            else:
                children.append(value)
            continue
        if closing:
            if raw or tag != parent[0] or len(open_) == 1:
                raise Invalid('Der Text der Mail ist ungültig.')
            open_.pop()
            links -= tag == 'a'
            continue
        if tag not in CONTENT[parent[0]] or (tag == 'a' and links):
            raise Invalid('Der Text der Mail ist ungültig.')
        node = (tag, _attributes(tag, raw), [])
        parent[2].append(node)
        if tag not in VOID:
            if len(open_) > MAX_DEPTH:
                raise Invalid('Der Text der Mail ist ungültig.')
            open_.append(node)
            links += tag == 'a'
    if len(open_) != 1:
        raise Invalid('Der Text der Mail ist ungültig.')
    return root


def _html(node):
    if isinstance(node, str):
        return escape(node)
    tag, attrs, children = node
    inner = ''.join(_html(child) for child in children)
    if not tag:
        return inner
    attributes = ''.join(f' {name}="{escape(value)}"' for name, value in attrs.items())
    return f'<{tag}{attributes}>' if tag in VOID else f'<{tag}{attributes}>{inner}</{tag}>'


def sanitize(html):
    """The HTML again from its tree: exactly what came in, or Invalid."""
    return _html(parse(html))


# ---- Text part -----------------------------------------------------------------------------
# Every piece of text in the tree comes out here: the reader above allows nothing that this part
# would leave out.


def _clean(text):
    lines = [line.strip(' ') for line in text.split('\n')]
    return '\n'.join(lines).strip('\n')


def _inline(node):
    if isinstance(node, str):
        # Spaces and line ends in HTML text read as one space, like the recipient sees them.
        return re.sub(r'[ \t\n]+', ' ', node)
    tag, attrs, children = node
    if tag == 'br':
        return '\n'
    if tag == 'code':
        return ''.join(children)
    inner = ''.join(_inline(child) for child in children)
    if tag == 'a':
        href = attrs['href']
        target = href[7:] if href.lower().startswith('mailto:') else href
        label = inner.strip()
        if not label:
            return target
        return inner if label in (target, href) else f'{inner} <{target}>'
    return inner


def _item(marker, blocks):
    if not blocks:
        return marker.rstrip()
    lines = '\n'.join(blocks).split('\n')
    pad = ' ' * len(marker)
    return '\n'.join([marker + lines[0], *((pad + line) if line else '' for line in lines[1:])])


def _block(node):
    tag, attrs, children = node
    if tag == 'hr':
        return '---'
    if tag == 'pre':
        return ''.join(children).strip('\n')
    if tag == 'blockquote':
        inner = '\n\n'.join(_blocks(children))
        return '\n'.join(f'> {line}' if line else '>' for line in inner.split('\n')) if inner else ''
    if tag in ('ul', 'ol'):
        number = int(attrs.get('start', '1'))
        items = []
        for item in children:
            items.append(_item(f'{number}. ' if tag == 'ol' else '- ', _blocks(item[2])))
            number += 1
        return '\n'.join(items)
    if tag == 'table':
        rows = (' | '.join(_clean(''.join(_inline(x) for x in cell[2])) for cell in row[2]) for row in children)
        return '\n'.join(row for row in rows if row.strip(' |'))
    # p, h1–h6
    return _clean(''.join(_inline(child) for child in children))


def _blocks(children):
    """Blocks of an element; in a list item the text before its blocks is one more block."""
    out, run = [], []

    def flush():
        text = _clean(''.join(run))
        run.clear()
        if text:
            out.append(text)

    for node in children:
        if isinstance(node, str) or node[0] not in BLOCKS:
            run.append(_inline(node))
            continue
        flush()
        text = _block(node)
        if text.strip():
            out.append(text)
    flush()
    return out


def text(tree):
    return '\n\n'.join(_blocks(tree[2]))


# ---- Signature and quoted mail ---------------------------------------------------------------


def _lines(value):
    return '<br>'.join(escape(line) for line in value.split('\n'))


def text_html(value):
    """Plain text (a signature from before formatting) as one paragraph with its line breaks."""
    return f'<p>{_lines(value)}</p>' if value else ''


def signature_html(signature):
    """The signature (its HTML) under the own text, with the usual line „-- “ above it."""
    return f'<p>{escape(SEPARATOR)}</p>{signature}' if signature else ''


def quote(value):
    """The quoted mail under a reply or forward as the window wrote it (quoteMail), made uniform
    once: line ends as \\n, no control characters, no empty lines before it. Its first line must be
    one of the MARKERS exactly; Invalid otherwise. This string is the one both parts use.
    """
    value = CONTROL.sub('', value.replace('\r\n', '\n').replace('\r', '\n')).lstrip('\n')
    if value and value.split('\n', 1)[0] not in MARKERS:
        raise Invalid('Das Zitat der Mail ist ungültig.')
    return value


def quote_html(quoted):
    """A quote made uniform by quote(): its head lines, then the original text quoted."""
    parts = [part for part in re.split(r'\n{2,}', quoted) if part]
    if not parts:
        return ''
    head, *rest = parts
    body = ''.join(f'<p>{_lines(part)}</p>' for part in rest)
    return f'<p>{_lines(head)}</p>' + (f'<blockquote>{body}</blockquote>' if body else '')


def compose(own_html, signature=('', ''), quoted=''):
    """(own text, text part, HTML part): own text, signature (text, HTML), then the quoted mail.

    own_html must be what mailHtml writes (Invalid otherwise); quoted is the raw quote, made
    uniform here once and then used for both parts.
    """
    tree = parse(own_html)
    own_text = text(tree)
    quoted = quote(quoted)
    signature_text, signature_markup = signature
    html = _html(tree) + signature_html(signature_markup) + quote_html(quoted)
    parts = [own_text] if own_text else []
    if signature_text:
        parts.append(f'{SEPARATOR}\n{signature_text}')
    if quoted:
        parts.append(quoted)
    return own_text, '\n\n'.join(parts), html
