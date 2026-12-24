"""Bounded pure-Python table aggregation for CSV and XLSX chart data."""

from __future__ import annotations

import re
import unicodedata

from myai.engine.csv_reader import iter_csv_rows
from myai.engine.xlsx_reader import DisplayValue, iter_xlsx_rows

MAX_ROWS = 200_000
MAX_CATEGORIES = 50
MAX_COLUMNS = 128
MAX_TITLE_CHARS = 120
MAX_COLUMN_CHARS = 80
MAX_SHEET_CHARS = 80
MAX_LABEL_CHARS = 120
MAX_DATA_BYTES = 128 * 1024 * 1024

_REQUIRED_KEYS = frozenset({'title', 'category', 'operation'})
_ALLOWED_KEYS = frozenset({'title', 'category', 'operation', 'value', 'sheet'})
_UNIT_COLUMN_NAMES = frozenset(
    {
        'einheit',
        'einheiten',
        'me',
        'währung',
        'waehrung',
        'whg',
        'währungscode',
        'waehrungscode',
        'unit',
        'units',
        'uom',
        'currency',
        'currency code',
    }
)
_FORMULA_MISSING = '[Formel ohne gespeichertes Ergebnis]'
_BLANK_LOOKALIKES = frozenset('\u115f\u1160\u2800\u3164\uffa0')
_FORBIDDEN_TEXT_CHARS = frozenset('<>`{}\\|=')
_BAD_NUM_CHARS = frozenset('+-%,‰‱/:=<>`{}|\\×')

_UNSAFE_TEXT_RE = re.compile(
    r'&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]{1,15});'
    r'|[A-Za-z][A-Za-z0-9+.-]{1,15}://'
    r'|//\S'
    r'|(?i:\b(?:https?|javascript|vbscript|data|blob|mailto|tel|about|file)\s*:)'
    r'|(?i:\bwww\.[A-Za-z0-9-])'
    r'|!?\[[^\]]*\]\([^)]*\)'
    r'|(?i:\b(?:[a-z0-9-]+\.)+[a-z]{2,}/\S*)'
    r'|\b\d{1,3}(?:\.\d{1,3}){3}(?:[:/]\S*)?\b'
    r'|(?i:\b(?:[a-z0-9-]+\.)+(?:com|org|net|edu|gov|mil|int|io|ai|app|dev|test|invalid|example'
    r'|localhost|local|onion|xyz|info|biz|de|at|ch|eu|uk|us|fr|nl|ru|cn)\b)'
    r'|__(?=[A-Za-z])[A-Za-z0-9_]+__'
    r'|\$(?:\(|[A-Za-z_])'
    r'|(?i:\b(?:alert|prompt|confirm|eval|exec|compile|getattr|setattr|delattr|globals|locals'
    r'|vars|open|system|popen|spawn|fetch|setTimeout|setInterval|Function|require)\s*\()'
    r'|\b(?:document|window|globalThis|process|console|localStorage|sessionStorage)\.[A-Za-z_$]'
    r'|\b(?:import\s+[a-z_][a-z0-9_.]*|from\s+[a-z_][a-z0-9_.]*\s+import\b'
    r'|def\s+[A-Za-z_]\w*\s*\(|class\s+[A-Za-z_]\w*\s*[:(]|lambda\b[^:]*:)'
    r'|(?i:\b(?:SELECT\s+\S+\s+FROM|DROP\s+TABLE|INSERT\s+INTO|DELETE\s+FROM|UPDATE\s+\S+\s+SET|UNION\s+SELECT)\b)'
    r'|/\*|\*/|&&'
)

_FORMULA_MINUS_RE = re.compile(r'-\s*(?:[A-Za-z_]+\s*\(|\d+\s*[+\-*/]|[-+@])')
_VALUE_RE = re.compile(
    r'^(?:(?P<pre>[€$£¥]|[A-Za-zÄÖÜäöüß]+)\s*)?'
    r'(?P<num>\d(?:[\d.\u00a0\u202f \']*\d)?)'
    r'(?:\s*(?P<post>[€$£¥]|[A-Za-zÄÖÜäöüß]+))?$'
)
_GROUPED_INT_RE = re.compile(r"[1-9]\d{0,2}(?:(?: \d{3})+|(?:\u00a0\d{3})+|(?:\u202f\d{3})+|(?:'\d{3})+)")

_RELATIVE_WORDS = frozenset(
    (
        'anteil',
        'anteile',
        'prozent',
        'prozentsatz',
        'prozentwert',
        'prozentpunkte',
        'promille',
        'percent',
        'percentage',
        'pct',
        'ppm',
        'ppb',
        'bp',
        'bps',
        'quote',
        'quoten',
        'verhältnis',
        'verhaeltnis',
        'ratio',
        'rate',
        'share',
        'average',
        'taux',
        'pourcentage',
        'porcentaje',
        'процент',
        'проценты',
        'доля',
        'نسبة',
        'النسبة',
        'معدل',
        'المعدل',
        'प्रतिशत',
        'अंश',
        'אחוז',
        'אחוזים',
        'index',
        'durchschnitt',
        'mittelwert',
    )
)
# Word parts that make a compound relative too: Marktanteil, Durchschnittspreis, Preisindex.
_RELATIVE_PARTS = (
    'anteil',
    'durchschnitt',
    'mittelwert',
    'index',
    'quote',
    'prozent',
    'promille',
    '百分比',
    '占比',
    '割合',
)
_RELATIVE_UNIT_TOKENS = _RELATIVE_WORDS | frozenset(('x', 'anteil', 'anteile'))

_UNIT_GROUPS = (
    ('EUR', ('€', 'eur', 'euro', 'euros')),
    ('CENT', ('cent', 'ct')),
    ('$', ('$',)),
    ('USD', ('usd',)),
    ('GBP', ('£', 'gbp')),
    ('JPY', ('¥', 'jpy')),
    ('CHF', ('chf', 'sfr')),
    ('KG', ('kg', 'kilogramm')),
    ('G', ('g', 'gramm')),
    ('MG', ('mg',)),
    ('T', ('t', 'tonnen')),
    ('KM', ('km', 'kilometer')),
    ('M', ('m', 'meter')),
    ('CM', ('cm',)),
    ('MM', ('mm',)),
    ('L', ('l', 'liter')),
    ('ML', ('ml',)),
    ('H', ('h', 'std', 'stunde', 'stunden')),
    ('MIN', ('min', 'minute', 'minuten')),
    ('S', ('s', 'sek', 'sekunde', 'sekunden')),
    ('DAY', ('tag', 'tage')),
    ('PCS', ('stück', 'stueck', 'stk')),
    ('KWH', ('kwh',)),
    ('WH', ('wh',)),
    ('MWH', ('mwh',)),
)
_UNIT_ALIASES = {alias: code for code, aliases in _UNIT_GROUPS for alias in aliases}


def _has_control_chars(text: str) -> bool:
    for ch in text:
        if ch in _BLANK_LOOKALIKES:
            return True
        cat = unicodedata.category(ch)
        if cat[0] == 'C' or cat in ('Zl', 'Zp'):
            return True
    return False


def _clean_text(value: object, limit: int, *, statement: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('Text value must be a string')
    raw = value if value.isascii() else unicodedata.normalize('NFC', value)
    if _has_control_chars(raw):
        raise ValueError('Control or invisible characters are not allowed')
    text = raw.strip()
    if not 1 <= len(text) <= limit:
        raise ValueError('Text length out of bounds')
    if statement and not any(ch.isalpha() for ch in text):
        raise ValueError('Title must be a statement')
    if any(ch in _FORBIDDEN_TEXT_CHARS for ch in text):
        raise ValueError('HTML, formulas or code characters are not allowed')
    if text[0] in '@+' or text == _FORMULA_MISSING or (text[0] == '-' and _FORMULA_MINUS_RE.match(text)):
        raise ValueError('Formulas are not allowed')
    if _UNSAFE_TEXT_RE.search(text):
        raise ValueError('Links, HTML or code are not allowed')
    return text


def _file_format(filename: object) -> str:
    if not isinstance(filename, str) or not 1 <= len(filename) <= 255 or filename != filename.strip():
        raise ValueError('Invalid filename')
    raw = filename if filename.isascii() else unicodedata.normalize('NFC', filename)
    if _has_control_chars(raw) or any(ch in '/\\:<>`{}|=' for ch in raw):
        raise ValueError('Invalid filename characters')
    lower = raw.lower()
    if lower.endswith('.csv'):
        stem, fmt = raw[:-4], 'csv'
    elif lower.endswith('.xlsx'):
        stem, fmt = raw[:-5], 'xlsx'
    else:
        raise ValueError('Unsupported table format')
    if not stem.strip(' .'):
        raise ValueError('Missing filename stem')
    return fmt


def _col_key(name: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', name).split()).casefold()


def _is_unit_column(name: str) -> bool:
    """Einheit, Mengeneinheit, Maßeinheit, ME, Whg …: a column naming the unit of each row."""
    key = _col_key(name).rstrip('.:').strip()
    return key in _UNIT_COLUMN_NAMES or key.endswith(('einheit', 'einheiten'))


def _match_column(headers: list[tuple[int, str]], target: str) -> tuple[int, str]:
    wanted = _col_key(target)
    matches = [(col, raw) for col, raw in headers if _col_key(raw) == wanted]
    if len(matches) != 1:
        raise ValueError('Missing or ambiguous column')
    col, raw = matches[0]
    return col, _clean_text(raw, MAX_COLUMN_CHARS)


def _header_unit_info(unit_name: str) -> tuple[str | None, frozenset[str]]:
    if any(ch in '%‰‱٪％﹪؉؊' for ch in unit_name):
        raise ValueError('Percentage columns cannot be summed')
    lowered = unit_name.casefold()
    # Keep vowel signs with their word. Arabic short vowel marks are optional.
    unmarked = re.sub(r'[\u064b-\u065f\u0670]', '', lowered)
    words = ''.join(ch if unicodedata.category(ch)[0] in 'LM' else ' ' for ch in unmarked).split()
    if any(ch in unit_name for ch in 'Øø⌀') or any(
        w in _RELATIVE_WORDS or any(part in w for part in _RELATIVE_PARTS) for w in words
    ):
        raise ValueError('Relative or percentage columns cannot be summed')
    if re.search(r'\b(?:pro|je|per)\s+[a-zäöüß]', lowered) or re.search(
        r'/\s*(?:h|std|stunde|stunden|min|s|sek|tag|monat|jahr|kopf|person|stück|stk|kg|g|m|km|l|100)\b', lowered
    ):
        raise ValueError('Rate columns cannot be summed')
    found = {_UNIT_ALIASES[sym] for sym in '€$£¥' if sym in unit_name}
    found.update(_UNIT_ALIASES[w] for w in words if w in _UNIT_ALIASES)
    if len(found) > 1:
        raise ValueError('Ambiguous units in column name')
    return (next(iter(found)) if found else None), frozenset(words)


def _parse_sum_value(raw_val: str, header_unit: str | None, header_words: frozenset[str]) -> int:
    if isinstance(raw_val, DisplayValue):
        raise ValueError('Formatted value is not a plain quantity')
    if 0 < len(raw_val) <= 20 and raw_val.isascii() and raw_val.isdigit() and (raw_val == '0' or raw_val[0] != '0'):
        return int(raw_val)
    if not isinstance(raw_val, str) or len(raw_val) > 64 or _has_control_chars(raw_val):
        raise ValueError('Invalid numeric cell')
    s = raw_val.strip()
    if not s or any(ch in _BAD_NUM_CHARS for ch in s):
        raise ValueError('Non-integer, signed, relative or percentage value')
    match = _VALUE_RE.fullmatch(s)
    if match is None or (match.group('pre') and match.group('post')):
        raise ValueError('Invalid integer format')
    num = match.group('num')
    if not num.isascii():
        # Decimal digits have a defined value. Never fold arbitrary symbols, fractions or superscripts.
        zeros = {ord(ch) - unicodedata.decimal(ch) for ch in num if ch.isdecimal()}
        if len(zeros) > 1:
            raise ValueError('Mixed digit systems in one number')
        num = ''.join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in num)
    if num.isascii() and num.isdigit() and len(num) <= 20 and (num == '0' or num[0] != '0'):
        amount = int(num)
    elif _GROUPED_INT_RE.fullmatch(num):
        digits = re.sub(r"[.\s']+", '', num)
        if len(digits) > 20 or not digits.isascii():
            raise ValueError('Integer out of bounds')
        amount = int(digits)
    else:
        raise ValueError('Non-integer value')
    raw_unit = match.group('pre') or match.group('post')
    if raw_unit is not None:
        u_low = raw_unit.casefold()
        if u_low in _RELATIVE_UNIT_TOKENS or u_low.endswith(('quote', 'prozent', 'promille')):
            raise ValueError('Relative or percentage value')
        canon = _UNIT_ALIASES.get(u_low) or _UNIT_ALIASES.get(raw_unit)
        if canon is not None:
            if header_unit != canon:
                raise ValueError('Foreign unit in value cell')
        elif header_unit is not None or u_low not in header_words:
            raise ValueError('Foreign unit in value cell')
    return amount


def _check_row_unit(raw_unit: str, header_unit: str | None, seen: dict[int, str], col: int) -> None:
    if len(raw_unit) > 64 or _has_control_chars(raw_unit):
        raise ValueError('Invalid unit cell')
    token = raw_unit.strip()
    if not token or any(ch in '%‰‱٪％﹪؉؊' for ch in token):
        raise ValueError('Missing or percentage unit')
    low = token.casefold()
    if low in _RELATIVE_UNIT_TOKENS or low.endswith(('quote', 'prozent', 'promille')):
        raise ValueError('Relative or percentage unit')
    canon = _UNIT_ALIASES.get(low)
    if not canon:
        raise ValueError('Unknown unit')
    if header_unit is not None and canon != header_unit:
        raise ValueError('Conflicting unit column')
    prev = seen.get(col)
    if prev is None:
        seen[col] = token
    elif _UNIT_ALIASES[prev.casefold()] != canon:
        raise ValueError('Mixed units across rows')


def chart_data(data: bytes, filename: str, spec: dict) -> dict:
    """Aggregate validated CSV or XLSX bytes into exact integer chart points."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or not 0 < len(data) <= MAX_DATA_BYTES:
        raise ValueError('Data must be non-empty bytes within size limit')
    fmt = _file_format(filename)
    if not isinstance(spec, dict) or not _REQUIRED_KEYS <= set(spec) or set(spec) - _ALLOWED_KEYS:
        raise ValueError('Invalid chart specification keys')

    operation = spec['operation']
    if not isinstance(operation, str) or operation not in ('count', 'sum'):
        raise ValueError('Operation must be count or sum')
    title = _clean_text(spec['title'], MAX_TITLE_CHARS, statement=True)
    category_req = _clean_text(spec['category'], MAX_COLUMN_CHARS)

    raw_value_spec = spec.get('value')
    if operation == 'count':
        if raw_value_spec is not None:
            raise ValueError('Value column is only allowed for sum')
        value_req = None
    else:
        if raw_value_spec is None:
            raise ValueError('Sum operation requires a value column')
        value_req = _clean_text(raw_value_spec, MAX_COLUMN_CHARS)

    raw_sheet_spec = spec.get('sheet')
    if fmt == 'csv':
        if raw_sheet_spec is not None:
            raise ValueError('Sheet is not allowed for CSV')
        sheet_req = None
    else:
        sheet_req = None if raw_sheet_spec is None else _clean_text(raw_sheet_spec, MAX_SHEET_CHARS)

    totals: dict[str, int] = {}
    label_cache: dict[str, str] = {}
    seen_row_units: dict[int, str] = {}
    rows = 0
    blank_rows = 0
    category_name = ''
    unit_name = 'Anzahl'
    cat_col = -1
    val_col = -1
    unit_cols: list[int] = []
    unit_col_set: frozenset[int] = frozenset()
    header_unit: str | None = None
    header_words: frozenset[str] = frozenset()
    header_width = 0
    has_header = False

    def bind_header(headers: list[tuple[int, str]], width: int) -> None:
        nonlocal has_header, header_width, cat_col, category_name, val_col, unit_name
        nonlocal header_unit, header_words, unit_cols, unit_col_set
        has_header = True
        header_width = width
        cat_col, category_name = _match_column(headers, category_req)
        if value_req is not None:
            val_col, unit_name = _match_column(headers, value_req)
            header_unit, header_words = _header_unit_info(unit_name)
            unit_cols = [c for c, h in headers if c != val_col and _is_unit_column(h)]
            if len(unit_cols) > 1:
                raise ValueError('Ambiguous unit columns')
            unit_col_set = frozenset(unit_cols)

    def add_row(raw_cat: str, raw_val: str) -> None:
        nonlocal rows
        rows += 1
        if rows > MAX_ROWS:
            raise ValueError('Too many data rows')
        label = label_cache.get(raw_cat)
        if label is None:
            label = _clean_text(raw_cat, MAX_LABEL_CHARS)
            if label not in totals and len(totals) >= MAX_CATEGORIES:
                raise ValueError('Too many categories')
            if len(label_cache) < 256:
                label_cache[raw_cat] = label
        amount = 1 if operation == 'count' else _parse_sum_value(raw_val, header_unit, header_words)
        totals[label] = totals.get(label, 0) + amount
        if totals[label] > 2**53 - 1:
            raise ValueError('Sum exceeds exact browser integer range')

    resolved_sheet: str | None = None
    if fmt == 'csv':
        for row in iter_csv_rows(data):
            if len(row) > MAX_COLUMNS:
                raise ValueError('Too many columns')
            if not row or not any(cell.strip() for cell in row):
                blank_rows += 1
                if blank_rows > MAX_ROWS:
                    raise ValueError('Too many blank rows')
                continue
            if not has_header:
                headers = [(idx, cell) for idx, cell in enumerate(row) if cell.strip()]
                bind_header(headers, max(idx for idx, _ in headers) + 1)
                continue
            if len(row) > header_width and any(cell.strip() for cell in row[header_width:]):
                raise ValueError('Data row exceeds header columns')
            for ucol in unit_cols:
                _check_row_unit(row[ucol] if ucol < len(row) else '', header_unit, seen_row_units, ucol)
            add_row(
                row[cat_col] if cat_col < len(row) else '',
                row[val_col] if operation == 'sum' and val_col < len(row) else '',
            )
    else:
        wanted_sheet_key = None if sheet_req is None else _col_key(sheet_req)
        visible_sheets = 0
        matched_sheets = 0
        active_sheet = False
        for sheet_name, cells in iter_xlsx_rows(data, for_calculation=True):
            if cells is None:
                visible_sheets += 1
                if wanted_sheet_key is None:
                    if visible_sheets > 1:
                        raise ValueError('Sheet name required when multiple sheets are visible')
                    resolved_sheet = None if sheet_name is None else _clean_text(sheet_name, MAX_SHEET_CHARS)
                    active_sheet = True
                elif sheet_name is not None and _col_key(sheet_name) == wanted_sheet_key:
                    matched_sheets += 1
                    if matched_sheets > 1:
                        raise ValueError('Ambiguous sheet name')
                    resolved_sheet = _clean_text(sheet_name, MAX_SHEET_CHARS)
                    active_sheet = True
                else:
                    active_sheet = False
                continue
            if not active_sheet:
                continue
            if cells and cells[-1][0] > MAX_COLUMNS:
                raise ValueError('Too many columns')
            if not cells or not any(val.strip() for _, val in cells):
                blank_rows += 1
                if blank_rows > MAX_ROWS:
                    raise ValueError('Too many blank rows')
                continue
            if not has_header:
                headers = [(col, val) for col, val in cells if val.strip()]
                bind_header(headers, max(col for col, _ in headers))
                continue
            raw_cat = ''
            raw_val = ''
            row_units: dict[int, str] = {}
            for col, val in cells:
                if col > header_width and val.strip():
                    raise ValueError('Data row exceeds header columns')
                if col == cat_col:
                    raw_cat = val
                if operation == 'sum' and col == val_col:
                    raw_val = val
                if col in unit_col_set:
                    row_units[col] = val
            for ucol in unit_cols:
                _check_row_unit(row_units.get(ucol, ''), header_unit, seen_row_units, ucol)
            add_row(raw_cat, raw_val)
        if wanted_sheet_key is not None and matched_sheets != 1:
            raise ValueError('Requested sheet not found')

    if not has_header or rows == 0:
        raise ValueError('Table has no data rows')

    if seen_row_units and header_unit is None:
        unit_name += f' ({seen_row_units[unit_cols[0]]})'
    return {
        'title': title,
        'category': category_name,
        'operation': operation,
        'unit': unit_name,
        'sheet': resolved_sheet,
        'rows': rows,
        'points': [{'label': label, 'value': value} for label, value in totals.items()],
    }
