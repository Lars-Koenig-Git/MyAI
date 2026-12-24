"""Read local XLSX rows in display order. Never follow links or evaluate formulas."""

import re
import zipfile
import zlib
from io import BytesIO
from xml.parsers import expat

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from myai.engine.xlsx_dates import date_styles, format_serial

NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
SHEET = re.compile(r'xl/worksheets/[^/\\:]+[.]xml')
METADATA = ('xl/workbook.xml', 'xl/_rels/workbook.xml.rels', 'xl/styles.xml', 'xl/sharedStrings.xml')
MAX_XML = 8 * 1024 * 1024
MAX_SHEETS_BYTES = 128 * 1024 * 1024
# 14a A3: the shared texts of the tables' way (``iter_xlsx_table``), unpacked, apart from ``MAX_XML``: a review export
# keeps nearly all its text there (20,000 reviews: 8 to 42 MB). They are read piece by piece and bounded by the element
# budget and ``max_chars`` too. Provisional values.
MAX_SHARED_XML = 128 * 1024 * 1024


def _target_path(link):
    target = link.get('Target', '')
    return target[1:] if target.startswith('/') else 'xl/' + target


def _sheet_key(sheet, targets):
    given = sheet.get('sheetId')
    if given is None:
        link = targets.get(sheet.get('{' + REL + '}id'))
        return 'path:' + (_target_path(link) if link is not None else '')
    if not given.isascii() or not given.isdecimal() or len(given) > 10:
        raise ValueError('Invalid sheet id')
    return given


def _sheets(files, book, links):
    if book is None and links is None:
        # Some simple exports contain numbered worksheets without a workbook manifest.
        names = sorted(
            (n for n in files if re.fullmatch(r'xl/worksheets/sheet[0-9]{1,7}[.]xml', n)), key=lambda n: int(n[19:-4])
        )
        return [(None if len(names) == 1 else str(i), name, 'path:' + name) for i, name in enumerate(names, 1)]
    if book is None or links is None:
        raise ValueError('Incomplete workbook')
    targets = {}
    for link in links:
        key = link.get('Id')
        if not key or key in targets:
            raise ValueError('Invalid relationship')
        targets[key] = link
    seen = set()
    sheets = []
    entries = book.findall(NS + 'sheets/' + NS + 'sheet')
    # A sheet's own id (digits) names it for good (14a), else its path. Two sheets with the same key, hidden ones
    # included (a changed file), are refused whole.
    keys = [_sheet_key(sheet, targets) for sheet in entries]
    if len(keys) != len(set(keys)):
        raise ValueError('Invalid sheet id')
    for sheet, key in zip(entries, keys):
        if sheet.get('state', 'visible') != 'visible':
            continue
        link = targets[sheet.get('{' + REL + '}id')]
        if link.get('Type') == REL + '/chartsheet':
            continue
        if link.get('Type') != REL + '/worksheet' or link.get('TargetMode', 'Internal') != 'Internal':
            raise ValueError('Invalid worksheet relationship')
        path = _target_path(link)
        if not SHEET.fullmatch(path) or path not in files or path in seen:
            raise ValueError('Invalid worksheet path')
        seen.add(path)
        sheets.append((sheet.attrib['name'], path, key))
    return sheets


def _xlsx_cells(row):
    """Yield each cell and its one-based column."""

    row_number = row.get("r")
    previous = 0
    for cell in row.findall(NS + "c"):
        address = cell.get("r")
        column = previous + 1
        if address is not None:
            match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
            if not match or int(match[2]) > 1_048_576:
                raise ValueError("Invalid cell address")
            if row_number is None:
                row_number = match[2]
            elif row_number != match[2]:
                raise ValueError("Inconsistent cell row")
            column = 0
            for letter in match[1]:
                column = column * 26 + ord(letter) - ord("A") + 1
        if not previous < column <= 16_384:
            raise ValueError("Invalid cell order")
        yield cell, column
        previous = column


class DisplayValue(str):
    """Formatted text suitable for labels, never an unqualified quantity."""


def _value(cell, shared, styles, date1904, numeric_styles):
    value = cell.findtext(NS + 'v') or ''
    if cell.find(NS + 'f') is not None and (numeric_styles is not None or not value):
        return '[Formel ohne gespeichertes Ergebnis]'
    kind = cell.get('t', 'n')
    if kind == 's':
        index = int(value)
        if not 0 <= index < getattr(shared, 'total', len(shared)):
            raise ValueError('Invalid shared string')
        return shared[index] if index < len(shared) else '…'
    if kind == 'inlineStr':
        return ''.join(t.text or '' for t in cell.iter(NS + 't'))
    if kind == 'n' and value and styles:
        style = styles.get(int(cell.get('s', '0')))
        if style:
            return DisplayValue(format_serial(value, style, date1904))
    if numeric_styles is not None and (kind != 'n' or int(cell.get('s', '0')) not in numeric_styles):
        return DisplayValue(value)
    return value


class _SectionReader:
    """Stop oversized XML text before the parser buffers a whole worksheet."""

    def __init__(self, stream):
        self.stream = stream
        self.remaining = MAX_XML

    def read(self, size):
        chunk = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise ValueError('Worksheet section too large')
        return chunk


def _rows(stream):
    # Discard completed rows, including their parent references. Bound XML outside rows too.
    stack = []
    source = _SectionReader(stream)
    nodes = 0
    for event, elem in ET.iterparse(source, events=('start', 'end'), forbid_dtd=True):
        if event == 'start':
            if not stack and elem.tag != NS + 'worksheet':
                raise ValueError('Invalid worksheet')
            stack.append(elem)
            nodes += 1
            if len(stack) > 64 or nodes > 100_000:
                raise ValueError('Worksheet section too large')
            continue
        stack.pop()
        if len(stack) == 2 and stack[-1].tag == NS + 'sheetData' and elem.tag == NS + 'row':
            yield elem
            stack[-1].remove(elem)
            elem.clear()
            source.remaining = MAX_XML
            nodes = 0
        elif stack and (len(stack) <= 2 or stack[1].tag != NS + 'sheetData' or stack[2].tag != NS + 'row'):
            stack[-1].remove(elem)
            elem.clear()


_READ_ERRORS = (
    zipfile.BadZipFile,
    OSError,
    RuntimeError,
    EOFError,
    zlib.error,
    ET.ParseError,
    DefusedXmlException,
    LookupError,
    expat.ExpatError,
)
# Currency signs in a number format, outside quotes; "[$€-407]" style locale tags count by their sign.
_CURRENCIES = (('€', 'EUR'), ('eur', 'EUR'), ('£', 'GBP'), ('gbp', 'GBP'), ('chf', 'CHF'), ('usd', 'USD'), ('$', 'USD'))


class NumberValue(str):
    """A number cell as stored (``3.5``, ``1.5E-3``); ``currency`` (EUR, USD …) when its format names one,
    ``percent`` when it shows as a percentage (the stored ``0.019`` shows as ``1,9 %``)."""

    currency = ''
    percent = False


def _format_currency(code):
    text = code.split(';', 1)[0].lower().replace('"', '')
    for sign, currency in _CURRENCIES:
        if sign in text:
            return currency
    return None


_PERCENT_FORMATS = {9: '%', 10: '%'}


def _format_unit(code):
    """'%' for a percentage format, the currency a format names, else None (first section, quoted text aside)."""
    first = code.split(';', 1)[0]
    if '%' in re.sub(r'"[^"]*"|\\.', '', first):
        return '%'
    return _format_currency(code)


def _unit_styles(style_xml):
    """Cell style indexes whose number format shows a percentage or names a currency (currencies only from custom
    formats; built-in currency formats follow the locale of the program that wrote the file and say nothing
    certain)."""
    if style_xml is None:
        return {}
    codes = dict(_PERCENT_FORMATS)
    for fmt in style_xml.iter(NS + 'numFmt'):
        try:
            unit = _format_unit(fmt.attrib['formatCode'][:512])
            if unit:
                codes[int(fmt.attrib['numFmtId'])] = unit
        except (KeyError, ValueError):
            continue
    xfs = style_xml.find(NS + 'cellXfs')
    if xfs is None:
        return {}
    found = {}
    for index, xf in enumerate(xfs.findall(NS + 'xf')):
        try:
            unit = codes.get(int(xf.get('numFmtId', '0')))
        except ValueError:
            continue
        if unit:
            found[index] = unit
    return found


def _open_workbook(archive, strings=True, styles=True, max_sheet_bytes=None):
    """Workbook, styles, shared strings (an element tree; ``strings=False``: the name of their part, unread, or None;
    None: left unread) and the visible worksheets. ``styles=False`` leaves the styles unread (None).

    The element tree of the shared strings counts against ``MAX_XML`` with the workbook and styles; read piece by
    piece (``strings=False``) they have ``MAX_SHARED_XML`` of their own."""
    entries = archive.infolist()
    files = {entry.filename: entry for entry in entries}
    if len(files) > 500 or len(files) != len(entries):
        raise ValueError('Invalid workbook archive')
    if sum(files[n].file_size for n in (METADATA if strings else METADATA[:3]) if n in files) > MAX_XML:
        raise ValueError('Workbook metadata too large')
    book, links, style_xml = (
        ET.fromstring(archive.read(n), forbid_dtd=True) if n in files and (styles or n != METADATA[2]) else None
        for n in METADATA[:3]
    )
    shared = METADATA[3]
    if shared not in files or strings is None:
        shared_strings = None
    elif strings:
        shared_strings = ET.fromstring(archive.read(shared), forbid_dtd=True)
    else:
        if files[shared].file_size > MAX_SHARED_XML:
            raise ValueError('Shared strings too large')
        shared_strings = shared
    sheets = _sheets(files, book, links)
    limit = MAX_SHEETS_BYTES if max_sheet_bytes is None else max_sheet_bytes
    if not sheets:
        raise ValueError('Missing worksheets')
    if sum(files[path].file_size for _, path, _ in sheets) > limit:
        raise ValueError('Worksheets oversized')
    return book, style_xml, shared_strings, sheets


def xlsx_sheets(data):
    """The visible worksheets in file order as ``(title, key)``: the title is None for a nameless single sheet, the
    key is the workbook's own sheet id (digits), else ``path:`` and the sheet's part name. ``data`` may be a seekable
    file too (a large table file, read part by part)."""
    try:
        with zipfile.ZipFile(data if hasattr(data, 'seek') else BytesIO(data)) as archive:
            return [(name, key) for name, _, key in _open_workbook(archive, strings=None, styles=False)[3]]
    except _READ_ERRORS as exc:
        raise ValueError('Workbook could not be read') from exc


def _shared_texts(strings):
    """Per ``si`` the text of every ``t`` inside it; an ``si`` inside another is refused (it would repeat its text in
    each)."""
    if strings is None:
        return []
    items = strings.findall(NS + 'si')
    if sum(1 for _ in strings.iter(NS + 'si')) != len(items):
        raise ValueError('Nested shared string')
    return [''.join(t.text or '' for t in item.iter(NS + 't')) for item in items]


def iter_xlsx_rows(data, *, for_calculation=False, sheet=None, preview=None):
    """Yield (sheet title, sparse cells) pairs. None marks a sheet boundary, even for empty sheets.

    ``sheet``: only the visible worksheet with this index (0 is the first). ``preview``: the shared strings are read
    piece by piece (``MAX_SHARED_XML``) and only their first ``preview`` characters kept; a cell with a later one
    shows ``…`` (a glimpse of a review export does not hold all its texts).
    """
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            book, style_xml, strings, sheets = _open_workbook(archive, strings=preview is None)
            if sheet is not None:
                if not 0 <= sheet < len(sheets):
                    raise ValueError('No such worksheet')
                sheets = [sheets[sheet]]
            props = book.find(NS + 'workbookPr') if book is not None else None
            date1904 = props is not None and props.get('date1904') in ('1', 'true')
            styles = date_styles(style_xml) if style_xml is not None else {}
            numeric_styles = None
            if for_calculation:
                # Reject percentages, currencies, durations and unknown custom formats as amounts.
                xfs = style_xml.findall(NS + 'cellXfs/' + NS + 'xf') if style_xml is not None else []
                numeric_styles = (
                    {i for i, xf in enumerate(xfs) if int(xf.get('numFmtId', '0')) in range(5)} if xfs else {0}
                )
            if preview is None:
                shared = _shared_texts(strings)
            elif strings is None:
                shared = []
            else:
                with archive.open(strings) as stream:
                    shared = _shared_strings(stream, keep=preview)
            for name, path, _ in sheets:
                yield (name, None)
                with archive.open(path) as stream:
                    for row in _rows(stream):
                        yield (name, [
                            (column, _value(cell, shared, styles, date1904, numeric_styles))
                            for cell, column in _xlsx_cells(row)
                        ])  # fmt: skip
    except _READ_ERRORS as exc:
        raise ValueError('Workbook could not be read') from exc


# ---------------------------------------------------------------- The fast way for tables (14a)
#
# The values and checks of ``iter_xlsx_rows`` with the row number of every row and number cells as ``NumberValue``,
# read with expat directly instead of an element tree per row (about three times as fast). A document type, entity
# declarations and external references are refused as by defusedxml; the limits per row (``MAX_XML`` bytes, 100,000
# elements, depth 64) are the same, and ``max_elements`` bounds the shared strings and the sheet together.

_M = NS[1:]
_WORKSHEET, _SHEET_DATA, _ROW, _C, _V, _F, _T, _SI = (_M + name for name in ('worksheet', 'sheetData', 'row', 'c', 'v',
                                                                             'f', 't', 'si'))  # fmt: skip
_ADDRESS = re.compile(r'([A-Z]{1,3})([1-9][0-9]{0,6})')
_CHUNK = 64 * 1024


class TooWide(ValueError):
    """A row reaches beyond ``max_columns``."""


def _parser():
    parser = expat.ParserCreate(namespace_separator='}')
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def refuse(*_args):
        raise ValueError('Forbidden XML declaration')

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.UnparsedEntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    parser.buffer_text = True
    return parser


def _feed(parser, data, check):
    """Parse ``data`` (bytes or a stream) piece by piece, ``check()`` after each, and yield after each piece."""
    read = data.read if hasattr(data, 'read') else BytesIO(data).read
    while True:
        chunk = read(_CHUNK)
        parser.Parse(chunk, not chunk)
        if check is not None:
            check()
        yield len(chunk)
        if not chunk:
            return


class _Kept(list):
    """The first shared strings, as many as were kept; ``total`` says how many there are."""

    total = 0


def _shared_strings(xml, check=None, budget=None, max_chars=None, keep=None):
    """``_shared_texts`` read piece by piece: per ``si`` the text of every ``t`` inside it. An ``si``
    inside another is refused (it would repeat its text in each), and so are more than 64 levels; ``budget`` is a
    one-item list of how many elements may still come, ``max_chars`` how many characters all texts may have
    together (``'Shared strings too long'``), ``check()`` runs after every piece of the XML. With ``keep`` only the
    strings within the first ``keep`` characters are kept, the others counted (``_Kept``)."""
    if xml is None:
        return []
    found, stack = _Kept(), []
    item = None  # the parts of the open si
    chars = [0]
    parser = _parser()

    def start(tag, _attributes):
        nonlocal item
        if stack:
            stack[-1][1] = True
        stack.append([tag, False])
        if len(stack) > 64:
            raise ValueError('Shared strings too deep')
        if budget is not None:
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError('Worksheet too large')
        if tag == _SI:
            if item is not None:
                raise ValueError('Nested shared string')
            item = []
            found.total += 1
            if keep is None or chars[0] <= keep:
                found.append(item)

    def end(tag):
        nonlocal item
        stack.pop()
        if tag == _SI:
            item = None

    def text(data):
        top = stack[-1] if stack else None
        if item is not None and top[0] == _T and not top[1]:
            item.append(data)
            chars[0] += len(data)
            if max_chars is not None and chars[0] > max_chars:
                raise ValueError('Shared strings too long')

    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, text
    for _ in _feed(parser, xml, check):
        pass
    texts = _Kept(''.join(parts) for parts in found)
    texts.total = found.total
    return texts


def iter_xlsx_table(
    data, sheet, *, max_columns=16_384, max_elements=None, check=None, max_chars=None, max_sheet_bytes=None
):
    """``(row number, cells)`` of the visible worksheet ``sheet`` (index), ``cells`` by column from A with ``''``
    where the file has none.

    Raises ``TooWide`` for a cell beyond ``max_columns``, ValueError for anything unreadable or beyond the limits
    (``'Worksheet too large'`` when the shared strings and the sheet have more than ``max_elements`` elements,
    ``'Shared strings too large'`` beyond ``MAX_SHARED_XML`` unpacked, ``'Shared strings too long'`` beyond
    ``max_chars`` characters, ``'Worksheets oversized'`` beyond ``max_sheet_bytes`` unpacked, by default
    ``MAX_SHEETS_BYTES``). ``check()`` runs after every 64 KiB of XML, also where no row comes (a check that raises
    ends the reading)."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            book, style_xml, strings, sheets = _open_workbook(archive, strings=False, max_sheet_bytes=max_sheet_bytes)
            if not 0 <= sheet < len(sheets):
                raise ValueError('No such worksheet')
            props = book.find(NS + 'workbookPr') if book is not None else None
            date1904 = props is not None and props.get('date1904') in ('1', 'true')
            styles = date_styles(style_xml) if style_xml is not None else {}
            units = _unit_styles(style_xml)
            budget = None if max_elements is None else [max_elements]
            if strings is None:
                shared = []
            else:
                with archive.open(strings) as stream:
                    shared = _shared_strings(stream, check, budget, max_chars)
            with archive.open(sheets[sheet][1]) as stream:
                yield from _table_rows(stream, shared, styles, date1904, units, max_columns, budget, check)
    except _READ_ERRORS as exc:
        raise ValueError('Workbook could not be read') from exc


def _column_letters():
    """``'A'`` → 1 … ``'XFD'`` → 16384, once."""
    if not _LETTERS:
        for column in range(1, 16_385):
            name, left = '', column
            while left:
                left, rest = divmod(left - 1, 26)
                name = chr(65 + rest) + name
            _LETTERS[name] = column
    return _LETTERS


_LETTERS = {}
_ROW_DIGITS = re.compile(r'[1-9][0-9]{0,6}')


def _address(address):
    """Column and row digits of a cell address (``D42``), checked like ``_xlsx_cells``."""
    match = _ADDRESS.fullmatch(address)
    if not match or int(match[2]) > 1_048_576:
        raise ValueError('Invalid cell address')
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    return column, match[2]


def _table_rows(stream, shared, styles, date1904, units, max_columns, budget, check):
    parser = _parser()
    letters = _column_letters()
    ready = []
    depth = nodes = mark = number = 0
    in_data = in_row = in_cell = False
    row_r = digits = fast = None  # the row's own r; the row digits cells must name; the same when well-formed
    cells, previous = None, 0
    kind = style = stored = inline = None
    formula = False
    capture, capture_depth = None, 0

    def start(tag, attributes):
        nonlocal depth, nodes, in_data, in_row, in_cell, row_r, digits, fast, cells, previous
        nonlocal kind, style, stored, inline, formula, capture, capture_depth
        depth += 1
        nodes += 1
        if depth > 64 or nodes > 100_000:
            raise ValueError('Worksheet section too large')
        if budget is not None:
            budget[0] -= 1
            if budget[0] < 0:
                raise ValueError('Worksheet too large')
        capture = None  # text after a child element is no longer its parent's own text
        if depth == 4:
            if not in_row or tag != _C:
                return
            address = attributes.get('r')
            if address is None:
                column = previous + 1
            else:
                column = letters.get(address[: -len(fast)]) if fast is not None and address.endswith(fast) else None
                if column is None:
                    column, named = _address(address)
                    if digits is None:
                        digits = named
                        fast = named
                    elif digits != named:
                        raise ValueError('Inconsistent cell row')
            if not previous < column <= 16_384:
                raise ValueError('Invalid cell order')
            if column > max_columns:
                raise TooWide('Too many columns')
            if column - 1 > len(cells):
                cells.extend([''] * (column - 1 - len(cells)))
            previous = column
            in_cell = True
            kind = attributes.get('t', 'n')
            style = attributes.get('s')
            stored = inline = None
            formula = False
        elif depth > 4:
            if not in_cell:
                return
            if depth == 5 and tag == _V:
                if stored is None:
                    stored = []
                    capture, capture_depth = stored, depth
            elif depth == 5 and tag == _F:
                formula = True
            if tag == _T:
                if inline is None:
                    inline = []
                part = []
                inline.append(part)
                capture, capture_depth = part, depth
        elif depth == 3:
            in_row = in_data and tag == _ROW
            if in_row:
                row_r = attributes.get('r')
                digits = row_r
                fast = row_r if row_r is not None and _ROW_DIGITS.fullmatch(row_r) and int(row_r) <= 1_048_576 else None
                cells, previous = [], 0
        elif depth == 2:
            in_data = tag == _SHEET_DATA
        elif tag != _WORKSHEET:
            raise ValueError('Invalid worksheet')

    def end(_tag):
        nonlocal depth, nodes, in_data, in_row, in_cell, number, mark, capture
        if capture is not None and depth == capture_depth:
            capture = None
        if depth == 4:
            if in_cell:
                cells.append(_table_value(kind, style, stored, formula, inline, shared, styles, date1904, units))
                in_cell = False
        elif depth == 3:
            if in_row:
                if row_r is not None:
                    if not row_r.isascii() or not row_r.isdecimal() or not 0 < int(row_r) <= 1_048_576:
                        raise ValueError('Invalid row number')
                    given = int(row_r)
                else:
                    given = None if digits is None else int(digits)
                if given is None:
                    number += 1
                elif number < given:
                    number = given
                else:
                    raise ValueError('Invalid row number')
                ready.append((number, cells))
                in_row = False
                nodes = 0
                mark = parser.CurrentByteIndex
        elif depth == 2:
            in_data = False
        depth -= 1

    def text(data):
        if capture is not None:
            capture.append(data)

    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, text
    fed = 0
    for size in _feed(parser, stream, check):
        fed += size
        if ready:
            yield from ready
            ready.clear()
        if fed - mark > MAX_XML + _CHUNK:
            raise ValueError('Worksheet section too large')


def _table_value(kind, style, stored, formula, inline, shared, styles, date1904, units):
    """``_value`` for one cell read by ``_table_rows``; a number cell that is no date or time comes as ``NumberValue``
    with the currency or percentage its format shows."""
    text = None if stored is None else ''.join(stored)
    value = text or ''
    if formula and not value:
        return '[Formel ohne gespeichertes Ergebnis]'
    if kind == 's':
        index = int(value)
        if not 0 <= index < len(shared):
            raise ValueError('Invalid shared string')
        return shared[index]
    if kind == 'inlineStr':
        return '' if inline is None else ''.join(''.join(part) for part in inline)
    if kind != 'n':
        return value
    if value and styles:
        kept = styles.get(int(style if style is not None else '0'))
        if kept:
            value = DisplayValue(format_serial(value, kept, date1904))
    if text != value:
        return value
    number = NumberValue(value)
    unit = units.get(int(style if style is not None else '0'), '')
    number.percent = unit == '%'
    number.currency = '' if number.percent else unit
    return number


def xlsx_preview(data, limit):
    left = limit + 1
    parts = []

    def add(text):
        nonlocal left
        piece = text[:left]
        parts.append(piece)
        left -= len(piece)

    for name, cells in iter_xlsx_rows(data, preview=limit):
        if cells is None:
            if name is not None:
                add(f'Blatt: {name}\n')
        else:
            previous = 1
            for column, value in cells:
                add('\t' * min(column - previous, left))
                add(value)
                previous = column
                if not left:
                    break
            add('\n')
        if not left:
            break
    return ''.join(parts)[:limit], not left
