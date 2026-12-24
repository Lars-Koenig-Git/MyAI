"""Fill and sign a PDF with pypdf (no native PDF library, so it also runs on Android).

A PDF is a foreign file. This module only reads its structure: nothing in it is
executed, no path or file name is taken from it, and the filled copy carries no
scripts, automatic actions, embedded files, launch or web actions. Sizes, pages,
fields and added pieces are bounded.

Positions of added pieces (text, cross, signature) are given the way the person
sees the page: in points from the top left corner of the displayed page.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
import logging
import math
import re
import time
import zlib
from typing import TYPE_CHECKING

from myai import pdf_png

if TYPE_CHECKING:
    from pypdf import PageObject, PdfReader, PdfWriter, Transformation
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        IndirectObject,
        NameObject,
        NumberObject,
        RectangleObject,
        StreamObject,
        TextStringObject,
    )

_PYPDF_NAMES = ('PageObject', 'PdfReader', 'PdfWriter', 'Transformation')
_GENERIC_NAMES = (
    'ArrayObject',
    'DecodedStreamObject',
    'DictionaryObject',
    'FloatObject',
    'IndirectObject',
    'NameObject',
    'NumberObject',
    'RectangleObject',
    'StreamObject',
    'TextStringObject',
)

MAX_PDF_BYTES = 10 * 1024 * 1024  # what the device sync carries for one attachment
MAX_PAGES = 200
MAX_FIELDS = 2000
MAX_ADDED = 300
MAX_TEXT = 4000
MAX_EXTRACT_CHARS = 200_000
# Reading the text costs about a second per megabyte of page content: bounded in total, per page
# and by the clock, so a small file that unpacks into a lot of drawing cannot hold MyAI up.
MAX_EXTRACT_SECONDS = 6.0
MAX_EXTRACT_CONTENT = 8 * 1024 * 1024
MAX_PAGE_CONTENT = 2 * 1024 * 1024
# What the description of a form (names, values, choices) may weigh in total.
MAX_DESCRIBE_CHARS = 2 * 1024 * 1024
MAX_SIGNATURE_BYTES = 1024 * 1024
MAX_SIGNATURE_SIDE = 2400
# Different pictures in one filled copy: as many as a person can keep as saved signatures.
MAX_SIGNATURE_PICTURES = 5

_READ_ONLY, _MULTILINE, _RADIO, _PUSHBUTTON, _COMBO, _EDIT = 1, 1 << 12, 1 << 15, 1 << 16, 1 << 17, 1 << 18
_HIDDEN, _NO_VIEW = 2, 32
# Catalog entries a filled copy keeps; everything else (start actions, name trees with scripts
# or files, collections, …) stays behind.
_ROOT_KEEP = frozenset(
    {
        '/Type',
        '/Version',
        '/Pages',
        '/AcroForm',
        '/Lang',
        '/MarkInfo',
        '/StructTreeRoot',
        '/ViewerPreferences',
        '/PageLabels',
        '/PageLayout',
        '/OutputIntents',
        '/OCProperties',
        '/Outlines',
        '/Dests',
    }
)
_DROP_KEYS = ('/AA', '/OpenAction', '/JavaScript', '/JS', '/EmbeddedFiles', '/EF', '/XFA', '/Collection')
# The kinds of action a PDF knows. Only a jump inside the document (`/GoTo`) stays.
_ACTION_KINDS = frozenset(
    {
        '/GoTo',
        '/GoToR',
        '/GoToE',
        '/GoToDp',
        '/Launch',
        '/Thread',
        '/URI',
        '/Sound',
        '/Movie',
        '/Hide',
        '/Named',
        '/SubmitForm',
        '/ResetForm',
        '/ImportData',
        '/JavaScript',
        '/SetOCGState',
        '/Rendition',
        '/Trans',
        '/GoTo3DView',
        '/RichMediaExecute',
    }
)
_ACTION_KEYS = ('/A', '/PA')
_INFO_KEEP = ('/Title', '/Author', '/Subject', '/Keywords', '/Creator', '/Producer', '/CreationDate', '/ModDate')
_DROP_ANNOTATIONS = frozenset({'/FileAttachment', '/RichMedia', '/Screen', '/Movie', '/Sound', '/3D'})
_MISMATCH = 'Die Angaben passen nicht zu diesem Formular.'


class PdfError(ValueError):
    """A message for the person; `status` is the HTTP status that fits."""

    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def _need_pypdf():
    """Load pypdf when a PDF is first touched: MyAI starts without it, and says so in plain words."""
    if 'PdfReader' in globals():
        return
    try:
        import pypdf
        from pypdf import generic
    except ImportError:
        raise PdfError('PDFs lassen sich auf diesem Gerät gerade nicht öffnen.', 503) from None
    # A strange PDF makes pypdf write a line per step, also as errors (a form that draws itself, a
    # font with an unknown encoding on every page: tens of thousands of lines in a few seconds) and
    # would push everything else out of the log. MyAI says itself in plain words when a PDF fails.
    logging.getLogger('pypdf').setLevel(logging.CRITICAL)
    globals().update({name: getattr(pypdf, name) for name in _PYPDF_NAMES})
    globals().update({name: getattr(generic, name) for name in _GENERIC_NAMES})


def open_pdf(data: bytes, *, pages: int | None = None, size: int | None = None) -> PdfReader:
    """A reader for a bounded, readable, unlocked PDF, or PdfError with a plain German sentence."""
    _need_pypdf()
    pages, size = pages or MAX_PAGES, size or MAX_PDF_BYTES
    if len(data) > size:
        raise PdfError(f'Das PDF ist größer als {size // (1024 * 1024)} MB.', 413)
    if b'%PDF-' not in data[:1024]:
        raise PdfError('Das ist kein PDF.', 415)
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(''):
            raise PdfError('Das PDF ist mit einem Kennwort geschützt. MyAI kann es so nicht öffnen.')
        count = len(reader.pages)
    except PdfError:
        raise
    except Exception:
        raise PdfError('Das PDF ist beschädigt und lässt sich nicht lesen.') from None
    if not count:
        raise PdfError('Das PDF hat keine Seiten.')
    if count > pages:
        raise PdfError(f'Das PDF hat mehr als {pages} Seiten.', 413)
    return reader


class _Stop(Exception):
    """Reading the text went past a bound; what was read so far is kept."""


def _page_content(page, limit):
    """Weight and fingerprint of what reading a page's text parses: its content and the forms it draws.

    `_Stop` beyond `limit` bytes. The fingerprint also names the page's resources, so two pages
    with the same content and the same fonts are read once.
    """
    digest = hashlib.blake2b(digest_size=16)
    weight = 0

    def weigh(stream, own):
        nonlocal weight
        data = stream.get_data()
        weight += len(data)
        if weight > limit:
            raise _Stop
        if own:
            digest.update(len(data).to_bytes(8, 'big') + data)

    contents = _resolved(page.get('/Contents'))
    for part in contents if isinstance(contents, (list, ArrayObject)) else (contents,):
        part = _resolved(part)
        if isinstance(part, StreamObject):
            weigh(part, True)
    node, raw, depth = page, None, 0
    while node is not None and depth < 32:
        if '/Resources' in node:
            raw = node.raw_get('/Resources')
            break
        node, depth = _parent(node), depth + 1
    place = (raw.idnum, raw.generation) if isinstance(raw, IndirectObject) else id(raw)
    seen, pending = set(), [_resolved(raw)]
    while pending:
        resources = pending.pop()
        forms = _resolved(resources.get('/XObject')) if isinstance(resources, DictionaryObject) else None
        for entry in forms.values() if isinstance(forms, DictionaryObject) else ():
            form = _resolved(entry)
            if not isinstance(form, StreamObject) or form.get('/Subtype') != '/Form' or id(form) in seen:
                continue
            seen.add(id(form))
            if len(seen) > 500:
                raise _Stop
            weigh(form, False)
            pending.append(_resolved(form.get('/Resources')))
    return weight, (digest.digest(), place)


def extract_text(
    data: bytes,
    *,
    pages: int | None = None,
    chars: int | None = None,
    seconds: float | None = None,
    content: int | None = None,
    size: int | None = None,
) -> tuple[str, bool]:
    """The readable text of a PDF and whether it was cut short.

    Cut short means: more text than `chars`, or pages whose content is too heavy to
    read within the bounds above. Pages with the same content are read once.
    """
    reader = open_pdf(data, pages=pages, size=size)
    parts, remaining, cut = [], chars or MAX_EXTRACT_CHARS, False
    deadline = time.monotonic() + (seconds or MAX_EXTRACT_SECONDS)
    content_left = content or MAX_EXTRACT_CONTENT
    known = {}

    def watch(*_):
        if time.monotonic() > deadline:
            raise _Stop

    try:
        for page in reader.pages:
            if time.monotonic() > deadline:
                cut = True
                break
            try:
                weight, same = _page_content(page, min(MAX_PAGE_CONTENT, content_left))
            except _Stop:
                cut = True
                continue
            text = known.get(same)
            if text is None:
                content_left -= weight
                try:
                    text = (page.extract_text(visitor_operand_before=watch) or '').strip()
                except _Stop:
                    cut = True
                    break
                known[same] = text
            if len(text) > remaining:
                text, cut = text[:remaining], True
            if text:
                parts.append(text)
            remaining -= len(text)
            if remaining <= 0:
                cut = True
                break
    except Exception:
        raise PdfError('Der Text des PDF lässt sich nicht lesen.') from None
    return '\n\n'.join(parts), cut


# ---------------------------------------------------------------------------
# Reading pages and fields


def _number(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _box(page):
    """The visible box of a page in its own coordinates: x, y, width, height."""
    try:
        box = page.cropbox
        left, bottom = _number(box.left), _number(box.bottom)
        width, height = _number(box.width), _number(box.height)
    except Exception:
        left = bottom = width = height = 0.0
    if not (1 <= width <= 14400 and 1 <= height <= 14400):
        raise PdfError('Eine Seite des PDF hat keine brauchbare Größe.')
    return left, bottom, width, height


def _rotation(page):
    try:
        return int(_number(page.rotation)) % 360 // 90 * 90
    except Exception:
        return 0


def _shown_size(page):
    _, _, width, height = _box(page)
    return (height, width) if _rotation(page) in (90, 270) else (width, height)


def _resolved(value):
    return value.get_object() if isinstance(value, IndirectObject) else value


def _parent(node):
    parent = _resolved(node.get('/Parent'))
    return parent if isinstance(parent, DictionaryObject) else None


def _inherited(node, key):
    """A field value, looked up on the field and then on its parents."""
    depth = 0
    while node is not None and depth < 32:
        if key in node:
            return _resolved(node[key])
        node, depth = _parent(node), depth + 1
    return None


def _terminal(widget):
    """The field a widget belongs to: the widget itself or the parent that carries the name."""
    node, depth = widget, 0
    while '/T' not in node and depth < 32:
        parent = _parent(node)
        if parent is None:
            break
        node, depth = parent, depth + 1
    return node


def _field_name(node):
    parts, depth = [], 0
    while node is not None and depth < 32:
        if '/T' in node:
            parts.append(str(_resolved(node['/T'])))
        node, depth = _parent(node), depth + 1
    return '.'.join(reversed(parts))


def _text(value, limit=MAX_TEXT):
    value = _resolved(value)
    if value is None:
        return ''
    if isinstance(value, (list, ArrayObject)):
        value = _resolved(value[0]) if value else ''
    text = str(value)
    return '' if text == '/Off' and isinstance(value, NameObject) else text[:limit]


def _states(widget):
    """The appearances a box can show, by state name; a text field has none."""
    try:
        normal = _resolved(_resolved(widget['/AP'])['/N'])
    except Exception:
        return {}
    if isinstance(normal, StreamObject) or not isinstance(normal, DictionaryObject):
        return {}
    return {str(key): value for key, value in normal.items()}


class _Budget:
    """What the description of a form may weigh in total, however its fields share their parts."""

    def __init__(self, left=None):
        self.left = MAX_DESCRIBE_CHARS if left is None else left

    def take(self, *texts, apart=64):
        self.left -= apart + sum(len(text) for text in texts if isinstance(text, str))
        if self.left < 0:
            raise PdfError('Das Formular ist zu umfangreich. MyAI kann es so nicht öffnen.', 413)


def _options(field, budget):
    result = []
    for entry in _inherited(field, '/Opt') or ():
        entry = _resolved(entry)
        if isinstance(entry, (list, ArrayObject)) and len(entry) >= 2:
            value, label = _text(entry[0], 500), _text(entry[1], 500)
        else:
            value = label = _text(entry, 500)
        budget.take(value, label or value, apart=32)
        result.append({'value': value, 'label': label or value})
        if len(result) >= 500:
            break
    return result


def _shown_rect(page, rect):
    """A rectangle of the page as the person sees it: x, y from the top left, width, height."""
    left, bottom, width, height = _box(page)
    x0, x1 = sorted((_number(rect[0]) - left, _number(rect[2]) - left))
    y0, y1 = sorted((_number(rect[1]) - bottom, _number(rect[3]) - bottom))
    turn = _rotation(page)
    if turn == 90:
        shown = (y0, x0, y1 - y0, x1 - x0)
    elif turn == 180:
        shown = (width - x1, y0, x1 - x0, y1 - y0)
    elif turn == 270:
        shown = (height - y1, width - x1, y1 - y0, x1 - x0)
    else:
        shown = (x0, height - y1, x1 - x0, y1 - y0)
    return [round(value, 2) for value in shown]


def _widgets(document):
    """(page index, page, widget) of every form widget on a page."""
    seen = 0
    for index, page in enumerate(document.pages):
        for entry in page.get('/Annots') or ():
            try:
                widget = entry.get_object()
            except Exception:
                continue
            if not isinstance(widget, DictionaryObject) or widget.get('/Subtype') != '/Widget':
                continue
            seen += 1
            if seen > MAX_FIELDS:
                raise PdfError('Das Formular hat zu viele Felder.', 413)
            yield index, page, widget


def _fields(document):
    """One entry per form field: text, check, choice (list) or radio (one of several boxes).

    `node` (the field) and `widgets` are for writing; the rest is what the page shows.
    """
    fields, order = {}, []
    budget = _Budget()
    # Boxes on a page without a form behind them are no fields: nothing could keep an answer.
    if not isinstance(_resolved(document.root_object.get('/AcroForm')), DictionaryObject):
        return []
    for index, page, widget in _widgets(document):
        node = _terminal(widget)
        name = _field_name(node)
        kind = _inherited(node, '/FT')
        flags = int(_number(_inherited(node, '/Ff')))
        rect = _resolved(widget.get('/Rect'))
        if not name or len(name) > 500 or rect is None or len(rect) != 4:
            continue
        if int(_number(widget.get('/F'))) & (_HIDDEN | _NO_VIEW):
            continue
        place = {'page': index, 'rect': _shown_rect(page, rect)}
        if place['rect'][2] < 2 or place['rect'][3] < 2:
            continue
        if kind == '/Tx':
            entry = {'type': 'text', 'multiline': bool(flags & _MULTILINE), 'value': _text(_inherited(node, '/V'))}
            limit = int(_number(_inherited(node, '/MaxLen')))
            if 0 < limit < MAX_TEXT:
                entry['max_length'] = limit
        elif kind == '/Ch':
            entry = {
                'type': 'choice',
                'options': _options(node, budget),
                'free': bool(flags & _COMBO and flags & _EDIT),
                'value': _text(_inherited(node, '/V'), 500),
            }
        elif kind == '/Btn' and not flags & _PUSHBUTTON:
            state = next((key for key in _states(widget) if key != '/Off'), '')
            if not state:
                continue
            place['state'] = state
            entry = {'type': 'radio' if flags & _RADIO else 'check', 'value': _text(_inherited(node, '/V'), 500)}
        else:
            continue  # signature fields and push buttons: the person places a signature freely
        if flags & _READ_ONLY:
            entry['readonly'] = True  # shown, not changed
        known = fields.get(name)
        if known is None:
            label = _inherited(node, '/TU')
            entry.update(
                name=name,
                label=re.sub(r'\s+', ' ', str(label)).strip()[:200] if label is not None else '',
                places=[place],
                node=node,
                widgets=[widget],
            )
            budget.take(name, entry['label'], entry['value'], place.get('state'), apart=160)
            fields[name] = entry
            order.append(name)
        elif known['type'] == entry['type'] and known['node'] is node:
            budget.take(place.get('state'), apart=96)
            known['places'].append(place)
            known['widgets'].append(widget)
    result = []
    for name in order:
        entry = fields[name]
        if entry['type'] == 'check':
            states = {place['state'] for place in entry['places']}
            if len(states) > 1:
                entry['type'] = 'radio'  # boxes of one field with different meanings: one of them
            else:
                entry['state'] = states.pop()
                entry['value'] = bool(entry['value'])
                for place in entry['places']:
                    del place['state']
        result.append(entry)
    return result


def describe(data: bytes) -> dict:
    """Page sizes as shown and the fillable fields, for the page that lays inputs over the PDF."""
    reader = open_pdf(data)
    try:
        pages = []
        for page in reader.pages:
            width, height = _shown_size(page)
            pages.append({'width': round(width, 2), 'height': round(height, 2)})
        fields = [
            {key: value for key, value in entry.items() if key not in ('node', 'widgets')} for entry in _fields(reader)
        ]
        return {'pages': pages, 'fields': fields}
    except PdfError:
        raise
    except Exception:
        raise PdfError('Das PDF ist beschädigt und lässt sich nicht lesen.') from None


# ---------------------------------------------------------------------------
# Writing: form answers


def _answers(fields, values, *, everything):
    """The checked answers by field name; unknown names and values are refused.

    `everything`: also the answers the PDF already holds, so all of them get drawn into the pages.
    """
    if not isinstance(values, dict) or len(values) > MAX_FIELDS:
        raise PdfError(_MISMATCH)
    known = {entry['name']: entry for entry in fields if not entry.get('readonly')}
    # Fields the person cannot change keep their value; it is drawn in like the others.
    result = {entry['name']: entry['value'] for entry in fields} if everything else {}
    for name, value in values.items():
        entry = known.get(name)
        if entry is None:
            raise PdfError(_MISMATCH)
        kind = entry['type']
        if kind == 'check':
            if not isinstance(value, bool):
                raise PdfError(_MISMATCH)
        elif not isinstance(value, str):
            raise PdfError(_MISMATCH)
        elif len(value) > MAX_TEXT:
            raise PdfError('Ein Feld enthält zu viel Text.')
        elif kind == 'radio':
            if value and value not in {place['state'] for place in entry['places']}:
                raise PdfError(_MISMATCH)
        elif kind == 'choice':
            if value and not entry['free'] and value not in {option['value'] for option in entry['options']}:
                raise PdfError(_MISMATCH)
        else:
            limit = entry.get('max_length')
            value = value.replace('\r\n', '\n').replace('\r', '\n')
            if not entry['multiline']:
                value = value.replace('\n', ' ')
            value = value[:limit] if limit else value
        result[name] = value
    return result


def _pdf_text(value):
    raw = value.encode('cp1252', 'replace')
    return raw.replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')


def _helvetica():
    return DictionaryObject(
        {
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
            NameObject('/Encoding'): NameObject('/WinAnsiEncoding'),
        }
    )


def _plain_appearance(widget, text, multiline):
    """A simple look for a text answer, for the fields pypdf cannot draw itself."""
    rect = _resolved(widget['/Rect'])
    width, height = abs(_number(rect[2]) - _number(rect[0])), abs(_number(rect[3]) - _number(rect[1]))
    size = min(10.0, max(4.0, height - 4)) if multiline else max(4.0, min(12.0, height * 0.7))
    base = height - size - 2 if multiline else (height - size) / 2 + 0.22 * size
    parts = [b'/Tx BMC q BT 0 g /MyAIHelv %.2f Tf %.2f TL 2 %.2f Td' % (size, 1.15 * size, base)]
    for line in text.split('\n') if multiline else [text.replace('\n', ' ')]:
        parts.append(b'(%s) Tj T*' % _pdf_text(line))
    parts.append(b'ET Q EMC')
    stream = DecodedStreamObject()
    stream.set_data(b'\n'.join(parts))
    stream.update(
        {
            NameObject('/Type'): NameObject('/XObject'),
            NameObject('/Subtype'): NameObject('/Form'),
            NameObject('/BBox'): ArrayObject(FloatObject(value) for value in (0, 0, width, height)),
            NameObject('/Resources'): DictionaryObject(
                {NameObject('/Font'): DictionaryObject({NameObject('/MyAIHelv'): _helvetica()})}
            ),
        }
    )
    return stream


def _write_answers(writer, fields, answers, *, fixed):
    """Put the answers into the form: values, which box is on, and how text fields look."""
    written = {}
    for entry in fields:
        if entry['name'] not in answers:
            continue
        # pypdf looks for the field type on the field itself.
        if '/FT' not in entry['node']:
            entry['node'][NameObject('/FT')] = _inherited(entry['node'], '/FT')
        if entry['type'] in ('text', 'choice'):
            value = answers[entry['name']]
            if entry['type'] == 'choice':
                value = next((option['label'] for option in entry['options'] if option['value'] == value), value)
            written[entry['name']] = value
    drawn = False
    # pypdf also accepts the last part of a field name; where that would reach a second field,
    # the text fields get the simple look instead.
    short = [(entry['name'], str(_resolved(entry['node'].get('/T', '')))) for entry in fields]
    clash = any(last == name and full != name for name in written for full, last in short)
    if written and not clash:
        try:
            writer.update_page_form_field_values(None, written, auto_regenerate=None)
            drawn = True
        except Exception:
            drawn = False
    for entry in fields:
        name = entry['name']
        if name not in answers:
            continue
        node, value = entry['node'], answers[name]
        if entry['type'] in ('check', 'radio'):
            state = (entry['state'] if value else '/Off') if entry['type'] == 'check' else (value or '/Off')
            node[NameObject('/V')] = NameObject(state)
            for widget in entry['widgets']:
                widget[NameObject('/AS')] = NameObject(state if state in _states(widget) else '/Off')
            continue
        node[NameObject('/V')] = TextStringObject(value)
        node.pop('/I', None)
        if not drawn:
            for widget in entry['widgets']:
                look = writer._add_object(_plain_appearance(widget, written[name], entry.get('multiline', False)))
                widget[NameObject('/AP')] = DictionaryObject({NameObject('/N'): look})
    # Fields that stay fields: every viewer may draw the answers anew in its own way.
    writer.set_need_appearances_writer(not fixed)


def _fit(look, rect):
    """The matrix that lays an appearance onto its rectangle (PDF 32000, 12.5.5)."""
    box = [_number(value) for value in _resolved(look.get('/BBox')) or (0, 0, 0, 0)]
    matrix = [_number(value) for value in _resolved(look.get('/Matrix')) or (1, 0, 0, 1, 0, 0)]
    if len(box) != 4 or len(matrix) != 6:
        return None
    a, b, c, d, e, f = matrix
    corners = [(a * x + c * y + e, b * x + d * y + f) for x in (box[0], box[2]) for y in (box[1], box[3])]
    left, right = min(x for x, _ in corners), max(x for x, _ in corners)
    low, high = min(y for _, y in corners), max(y for _, y in corners)
    x0, x1 = sorted((_number(rect[0]), _number(rect[2])))
    y0, y1 = sorted((_number(rect[1]), _number(rect[3])))
    if right - left <= 0 or high - low <= 0:
        return None
    sx, sy = (x1 - x0) / (right - left), (y1 - y0) / (high - low)
    return sx, 0.0, 0.0, sy, x0 - left * sx, y0 - low * sy


def _fix_form(writer):
    """Draw every visible answer into its page and take the form away: nothing can be changed quietly."""
    count = 0
    for page in writer.pages:
        annotations = page.get('/Annots')
        if annotations is None:
            continue
        kept, looks, parts = ArrayObject(), DictionaryObject(), []
        for entry in annotations:
            try:
                widget = entry.get_object()
            except Exception:
                continue
            if not isinstance(widget, DictionaryObject) or widget.get('/Subtype') != '/Widget':
                kept.append(entry)
                continue
            node = _terminal(widget)
            flags = int(_number(_inherited(node, '/Ff')))
            if int(_number(widget.get('/F'))) & (_HIDDEN | _NO_VIEW):
                continue
            if _inherited(node, '/FT') == '/Btn' and flags & _PUSHBUTTON:
                continue
            try:
                look = _resolved(widget['/AP'])['/N']
                if not isinstance(look, StreamObject):
                    look = look[str(widget['/AS'])]
                matrix = _fit(look, _resolved(widget['/Rect']))
                reference = look.indirect_reference
            except Exception:
                continue
            if matrix is None or reference is None or reference.pdf is not writer:
                continue
            name = '/MyAIFld%d' % count
            count += 1
            looks[NameObject(name)] = reference
            parts.append(b'q %.4f %.4f %.4f %.4f %.4f %.4f cm %s Do Q' % (*matrix, name.encode('ascii')))
        page[NameObject('/Annots')] = kept
        if parts:
            box = page.mediabox
            overlay = PageObject.create_blank_page(width=box.width, height=box.height)
            overlay.mediabox = RectangleObject([box.left, box.bottom, box.right, box.top])
            content = DecodedStreamObject()
            content.set_data(b'\n'.join(parts))
            overlay[NameObject('/Resources')] = DictionaryObject({NameObject('/XObject'): looks})
            overlay[NameObject('/Contents')] = content
            page.merge_page(overlay, over=True)
    writer._root_object.pop('/AcroForm', None)


# ---------------------------------------------------------------------------
# Writing: text, crosses and the signature placed on the pages


def signature_image(data: bytes) -> tuple[bytes, bytes, int, int]:
    """Colour and transparency of a drawn signature (PNG) as PDF image data, with its size."""
    bad = PdfError('Die Unterschrift ist kein brauchbares Bild.')
    if not data or len(data) > MAX_SIGNATURE_BYTES:
        raise bad
    try:
        return pdf_png.read_rgba(data, max_side=MAX_SIGNATURE_SIDE)
    except (ValueError, zlib.error, IndexError, OverflowError, MemoryError):
        raise bad from None


def _image_object(writer, colour, alpha, width, height):
    def stream(data, space):
        entry = StreamObject()
        entry._data = zlib.compress(data, 6)
        entry.update(
            {
                NameObject('/Type'): NameObject('/XObject'),
                NameObject('/Subtype'): NameObject('/Image'),
                NameObject('/Width'): NumberObject(width),
                NameObject('/Height'): NumberObject(height),
                NameObject('/ColorSpace'): NameObject(space),
                NameObject('/BitsPerComponent'): NumberObject(8),
                NameObject('/Filter'): NameObject('/FlateDecode'),
            }
        )
        return entry

    image = stream(colour, '/DeviceRGB')
    image[NameObject('/SMask')] = writer._add_object(stream(alpha, '/DeviceGray'))
    return writer._add_object(image)


def _added_pieces(reader, added):
    """Checked pieces by page: [(kind, values…)], with every number inside sensible bounds."""
    if not isinstance(added, list) or len(added) > MAX_ADDED:
        raise PdfError('Es sind zu viele Einträge auf dem PDF.')
    by_page, images = {}, {}
    bad = PdfError('Ein Eintrag auf dem PDF ist nicht lesbar.')
    for piece in added:
        if not isinstance(piece, dict):
            raise bad
        index = piece.get('page')
        if type(index) is not int or not 0 <= index < len(reader.pages):
            raise bad
        width, height = _shown_size(reader.pages[index])

        def number(key, low, high):
            value = piece.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise bad
            return float(value)

        x, y = number('x', -width, 2 * width), number('y', -height, 2 * height)
        kind = piece.get('type')
        if kind == 'text':
            text = piece.get('text')
            if not isinstance(text, str) or len(text) > MAX_TEXT:
                raise bad
            if text.strip():
                by_page.setdefault(index, []).append(('text', x, y, number('size', 4, 72), text))
        elif kind == 'cross':
            by_page.setdefault(index, []).append(('cross', x, y, number('size', 4, 200)))
        elif kind == 'signature':
            image = piece.get('image')
            if not isinstance(image, bytes):
                raise bad
            if image not in images:
                if len(images) >= MAX_SIGNATURE_PICTURES:
                    raise PdfError('Auf einem PDF können höchstens fünf verschiedene Unterschriften liegen.')
                images[image] = signature_image(image)
            box = (number('width', 4, 2 * width), number('height', 4, 2 * height))
            by_page.setdefault(index, []).append(('signature', x, y, *box, image))
        else:
            raise bad
    return by_page, images


def _overlay(writer, page, pieces, images):
    """A transparent page of the shown size carrying the added pieces."""
    width, height = _shown_size(page)
    overlay = PageObject.create_blank_page(width=width, height=height)
    fonts, pictures, names, parts = DictionaryObject(), DictionaryObject(), {}, []
    for piece in pieces:
        kind, x, y = piece[0], piece[1], piece[2]
        if kind == 'text':
            size, text = piece[3], piece[4]
            if not fonts:
                fonts[NameObject('/MyAIHelv')] = writer._add_object(_helvetica())
            # The page shows the text in lines 1.2 times the letter size; the first base line sits below the top.
            base = height - y - 0.95 * size
            parts.append(b'BT 0 g /MyAIHelv %.2f Tf %.2f TL 1 0 0 1 %.2f %.2f Tm' % (size, 1.2 * size, x, base))
            for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
                parts.append(b'(%s) Tj T*' % _pdf_text(line))
            parts.append(b'ET')
        elif kind == 'cross':
            size = piece[3]
            top, weight = height - y, max(0.8, size / 9)
            parts.append(
                b'q 0 G 1 J %.2f w %.2f %.2f m %.2f %.2f l %.2f %.2f m %.2f %.2f l S Q'
                % (weight, x, top, x + size, top - size, x, top - size, x + size, top)
            )
        else:
            box_width, box_height, image = piece[3], piece[4], piece[5]
            name = names.get(image)
            if name is None:
                name = names[image] = '/MyAISign%d' % len(names)
                pictures[NameObject(name)] = _image_object(writer, *images[image])
            parts.append(
                b'q %.2f 0 0 %.2f %.2f %.2f cm %s Do Q'
                % (box_width, box_height, x, height - y - box_height, name.encode('ascii'))
            )
    resources = DictionaryObject()
    if fonts:
        resources[NameObject('/Font')] = fonts
    if pictures:
        resources[NameObject('/XObject')] = pictures
    content = DecodedStreamObject()
    content.set_data(b'\n'.join(parts))
    overlay[NameObject('/Resources')] = resources
    overlay[NameObject('/Contents')] = content
    return overlay


def _shown_to_page(page):
    """The matrix that carries shown coordinates (from the bottom left) to the page's own."""
    left, bottom, width, height = _box(page)
    turn = _rotation(page)
    if turn == 90:
        return (0, 1, -1, 0, left + width, bottom)
    if turn == 180:
        return (-1, 0, 0, -1, left + width, bottom + height)
    if turn == 270:
        return (0, -1, 1, 0, left, bottom + height)
    return (1, 0, 0, 1, left, bottom)


# ---------------------------------------------------------------------------
# Writing: what a foreign PDF may carry and a filled copy must not


def _unwanted_action(value, *, by_place):
    """Whether this is an action that must go. A jump inside the document stays, without a follow-up.

    `by_place`: the entry sits where only an action can sit, so anything with a kind counts.
    """
    try:
        value = _resolved(value)
    except Exception:
        return True
    if not isinstance(value, DictionaryObject):
        return by_place and value is not None
    kind = value.get('/S')
    if not (value.get('/Type') == '/Action' or kind in _ACTION_KINDS or (by_place and kind is not None)):
        return False
    if kind != '/GoTo':
        return True
    value.pop('/Next', None)
    return False


def _strip_actions(container, depth=0):
    """Take every action but an inner jump out of a dictionary or list, whatever key it sits under."""
    if isinstance(container, DictionaryObject):
        for key in [key for key, value in container.items() if _unwanted_action(value, by_place=key in _ACTION_KEYS)]:
            del container[key]
        inner = [value for value in container.values() if isinstance(value, (list, ArrayObject))]
    else:
        for index in range(len(container) - 1, -1, -1):
            if _unwanted_action(container[index], by_place=False):
                del container[index]
        inner = [value for value in container if isinstance(value, (list, ArrayObject))]
    if depth < 8:
        # Lists reached through a reference come up as entries of their own dictionary or list.
        for value in inner:
            _strip_actions(value, depth + 1)


def _drop_odd_info(reader):
    """Document information that is no dictionary (a list, a broken reference) says nothing readable.

    It is left out, so the copy can still be made; the original file stays as it is.
    """
    info = reader.trailer.get('/Info')
    if info is None:
        return
    try:
        odd = not isinstance(info.get_object(), DictionaryObject)
    except Exception:
        odd = True
    if odd:
        del reader.trailer['/Info']


def _plain_info(writer):
    """The document information keeps its plain text entries (title, author, dates) and nothing else."""
    info = writer._info
    if info is None:
        return
    kept = {}
    for key in _INFO_KEEP:
        try:
            value = _resolved(info.get(key))
        except Exception:
            continue
        if isinstance(value, bytes):
            value = value.decode('latin-1')
        if isinstance(value, str) and not isinstance(value, NameObject):
            kept[key] = TextStringObject(str(value)[:500])
    info.clear()
    for key, value in kept.items():
        info[NameObject(key)] = value


def _strip_active(writer):
    """Leave scripts, automatic actions, embedded files, launch and web actions behind."""
    root = writer._root_object
    for key in [key for key in root.keys() if key not in _ROOT_KEEP]:
        del root[key]
    _plain_info(writer)
    for page in writer.pages:
        annotations = page.get('/Annots')
        if annotations is None:
            continue
        kept = ArrayObject()
        for entry in annotations:
            try:
                kind = entry.get_object().get('/Subtype')
            except Exception:
                continue
            if kind not in _DROP_ANNOTATIONS:
                kept.append(entry)
        page[NameObject('/Annots')] = kept
    for item in _reachable(writer, root)[1]:
        for key in _DROP_KEYS:
            if key in item:
                del item[key]
        _strip_actions(item)


def _reachable(writer, *starts):
    """Object numbers and dictionaries that the given objects lead to."""
    numbers, found, stack = set(), [], []
    for start in starts:
        reference = getattr(start, 'indirect_reference', None)
        if reference is not None:
            stack.append(reference)
    while stack:
        item = stack.pop()
        if isinstance(item, IndirectObject):
            if item.idnum in numbers or item.pdf is not writer:
                continue
            numbers.add(item.idnum)
            try:
                item = item.get_object()
            except Exception:
                continue
        if isinstance(item, DictionaryObject):
            found.append(item)
            stack.extend(item.values())
        elif isinstance(item, (list, ArrayObject)):
            stack.extend(item)
    return numbers, found


def _drop_unreachable(writer):
    """What the catalog no longer leads to (stripped scripts, files, a removed form) is not written."""
    numbers, _ = _reachable(writer, writer._root_object, writer._info, getattr(writer, '_ID', None))
    for index in range(len(writer._objects)):
        if index + 1 not in numbers:
            writer._objects[index] = None


def fill(data: bytes, values: dict, added: list) -> tuple[bytes, bool]:
    """A filled copy of the PDF and whether the answers are fixed in it.

    `values`: field name → text, True/False (check) or the chosen state/option.
    `added`: pieces placed on the pages. With a signature on the document the form
    answers are drawn into the pages and the form is removed; without one the
    fields stay fields, so the person can correct them later.
    """
    reader = open_pdf(data)
    try:
        by_page, images = _added_pieces(reader, added)
        fixed = bool(images)
        _drop_odd_info(reader)
        writer = PdfWriter(clone_from=reader)
        _strip_active(writer)
        fields = _fields(writer)
        answers = _answers(fields, values, everything=fixed)
        if answers:
            _write_answers(writer, fields, answers, fixed=fixed)
        if fixed:
            # Also without a form: boxes left on a page are drawn in and taken away.
            _fix_form(writer)
        for index, pieces in by_page.items():
            page = writer.pages[index]
            page.merge_transformed_page(
                _overlay(writer, page, pieces, images), Transformation(_shown_to_page(page)), over=True, expand=False
            )
        _drop_unreachable(writer)
        output = BytesIO()
        writer.write(output)
    except PdfError:
        raise
    except Exception:
        raise PdfError('Das PDF lässt sich nicht ausfüllen. Es ist beschädigt oder ungewöhnlich aufgebaut.') from None
    result = output.getvalue()
    if len(result) > MAX_PDF_BYTES:
        raise PdfError('Das ausgefüllte PDF wäre größer als 10 MB.', 413)
    return result, fixed
