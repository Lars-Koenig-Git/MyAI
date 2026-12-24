"""How one sheet of a table file is read (14a, A2): the reading (Lesart), MyAI's proposal, the layer and the check.

Three layers, kept apart: the original (bytes, ``revision``, ``sheet_key``), the reading (this module: which row
holds the headings, how each used column is read, what role it plays, which rows are exceptions) and the prepared
file with a layer per reading (``l<n>``: whole units, date, weekday, minute and the kind of every row), always
rebuilt from the original.

A reading is a small JSON object (``checked``), at most ``MAX_BYTES`` in its canonical form; its id is the SHA-256
of that form, so the same reading has the same id on every device. Its meaning is frozen per ``v``. It names the
original only by revision, sheet, original column (``col``, 1 = column A or the first field) and original row
(``line``), never by a place on a screen, an access key or a heading. Roles (``roles``: name → col) are words of
the add-on; the core checks only their form and that their column is read. ``by`` says whether MyAI proposed a rule
or the person set it.

Kinds of rows (``ROW_KINDS``), one per row with any text, by these rules in this order:

1. line before ``first``: ``header`` (the line ``header``) or ``above`` (titles over it);
2. an exception in ``lines`` (``data``, ``check``, ``note``, ``skip``);
3. the cell of the ``measure`` column empty or saying „no value“ (``formats.MISSING``: ``--``, ``n/a``): ``note`` (a
   row without an amount, never an amount of 0);
4. that cell filled but not clearly readable (undecided writing, another currency, no whole cents, no amount):
   ``open`` with its reason;
4a. the status cell (``voids.role``) is one of the ``voids.words`` (refunded, storniert …) and the amount is above 0 (a
   minus amount stays a booking): ``open`` with the reason
   ``void`` until the person has answered once whether such rows are taken off (``voids.answer`` ``skip``: kind
   ``skip``, reason ``void``) or counted (``data``); the answer goes with the reading, also to a file of the same build;
5. a required cell empty: ``open`` (``required:<role>``);
6. otherwise ``data``;
7. then sums (``_sums``), one decision table (``classify``) over features of each row with an amount: whether a
   cell consists of sum words alone (``checks.words``; weak ones ``checks.weak``; besides them only numbers,
   dates, punctuation, filler words ``checks.fill`` and words of the row's other cells), whether a receipt is
   filled, and whether the amount is the sum of a block of bookings right before it (beginning at the start, after
   the last check or asked row, at the start of the same day or of the same value in a column of texts; with a
   receipt only its own receipt, ending with the row). A row becomes a ``check`` row silently only with sum words,
   no receipt and a fitting block; every other row with either sign is ``open`` (``sum``, or ``off`` when its sum
   words fit no block) and asked together with all such rows.
   ``checks.sums`` keeps the person's answer for exactly such a set of rows (``rows_key``), never as a rule.

So read rows = above + header + data + check + note + skip + open, always. A check row is never added up but
checked: its amount against the block it was found by (``b`` in the layer); a block with an open row cannot be
checked.

Dates and times are local time of the source and never moved; ``instant`` (a point in time with its offset) is kept
in UTC, and its day, weekday and minute come only with ``zone``. SQL made from a reading takes columns only as
checked whole numbers, never text of the file: such texts go in as parameters.
"""

from decimal import Decimal
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import formats
from .prepare import TEXT, TableError, cell as _cell

V = 2
DETECTOR = 1
MAX_BYTES = 8192
MAX_COLUMNS = 64
MAX_TYPED = 60  # SQLite joins at most 64 tables in one statement
MAX_ROLES = 16
MAX_LINES = 200
MAX_WORDS = 90
MAX_CELLS = 200
MAX_LINE = 1_048_576
MAX_HEADING = 120
HEAD_ROWS = 50  # the headings are looked for among the first rows
SAMPLE = 200  # rows under a candidate heading row that decide it
MAX_LAYERS = 4  # per prepared file; the one unused longest goes
KINDS = ('text', 'number', 'money', 'date', 'time', 'instant', 'duration')
ROW_KINDS = ('above', 'header', 'data', 'check', 'note', 'skip', 'open')
EXCEPTIONS = ('data', 'check', 'note', 'skip')
SUM_ANSWERS = ('data', 'check')  # one answer for all rows asked about sums at once: bookings or sums
MAX_ANSWERS = 8  # such answers kept per reading, each for its own set of rows
VOID_ANSWERS = ('skip', 'data')  # rows of a refunded or cancelled order: taken off, or counted
MAX_VOIDS = 20
MAX_FORMATS = 32
MAX_SPALTEN = 24  # named columns of one known export (``format_columns``)
CURRENCIES = ('EUR', 'USD', 'GBP', 'CHF')
_KIND = {'datum': 'date', 'uhrzeit': 'time', 'zeitpunkt': 'instant', 'geld': 'money', 'zahl': 'number', 'text': 'text'}
_NAME = re.compile(r'[a-z][a-z0-9_]{0,31}\Z')
_HEX = re.compile(r'[0-9a-f]{64}\Z')
_KEY = re.compile(r'[0-9a-f]{16}\Z')
_ZONE = re.compile(r'[A-Za-z][A-Za-z0-9_+-]{0,30}(?:/[A-Za-z0-9_+-]{1,30}){0,2}\Z')
_WORD = re.compile(r'[^\W_]+')
# Cell states in a layer (``s<col>``): read only because the column decided (1); and why nothing was read.
DOUBT, UNDECIDED, CURRENCY, CENTS, UNREADABLE, ORDER = 1, 2, 3, 4, 5, 6
_WHY = {UNDECIDED: 'notation', CURRENCY: 'currency', CENTS: 'cents', UNREADABLE: 'amount', ORDER: 'order'}


class ReadingError(TableError):
    """A reading that does not fit its form, its table or the limits; with a sentence for the person."""

    def __init__(self, message='Diese Lesart passt nicht zur Tabelle.', status=422):
        super().__init__(message, status)


# ---------------------------------------------------------------- Form and id


def canonical(body):
    """The canonical form of a reading: sorted keys, no spaces, UTF-8."""
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def reading_id(body):
    return hashlib.sha256(canonical(body).encode()).hexdigest()


def _int(value, low=1, high=MAX_LINE):
    return type(value) is int and low <= value <= high


def _text(value, high=MAX_HEADING, low=0):
    return type(value) is str and low <= len(value) <= high


def _lines(value):
    return (
        type(value) is list
        and len(value) <= MAX_LINES
        and all(_int(item) for item in value)
        and value == sorted(set(value))
    )


_RULE_KEYS = {
    'text': set(),
    'number': {'notation', 'scale'},
    'money': {'notation', 'currency', 'scale', 'plain'},
    'date': {'order'},
    'time': set(),
    'instant': set(),
    'duration': set(),
}


def _rule_ok(rule):
    if type(rule) is not dict or rule.get('kind') not in KINDS:
        return False
    kind = rule['kind']
    if set(rule) != {'col', 'heading', 'kind', 'by'} | _RULE_KEYS[kind]:
        return False
    if not _int(rule['col'], 1, 256) or not _text(rule['heading']) or rule['by'] not in ('proposal', 'person'):
        return False
    if kind in ('number', 'money') and rule['notation'] not in ('de', 'en', None):
        return False
    if kind == 'number' and not _int(rule['scale'], 0, formats.MAX_SCALE):
        return False
    if kind == 'money' and (rule['currency'] not in (*CURRENCIES, None) or not _int(rule['scale'], 2, 2)
                            or type(rule['plain']) is not bool):  # fmt: skip
        return False
    return kind != 'date' or rule['order'] in ('dmy', 'mdy', None)


def zone_ok(zone):
    if zone is None:
        return True
    if type(zone) is not str or not _ZONE.fullmatch(zone):
        return False
    try:
        ZoneInfo(zone)
    except Exception:
        return False
    return True


class _Unfit(Exception):
    pass


def _need(condition):
    """A form check that also holds with ``python -O`` (which drops ``assert``)."""
    if not condition:
        raise _Unfit()


def checked(body):
    """``body`` when it has the form of a reading of version ``V`` within the limits; ReadingError otherwise.

    Checks the form only; whether it fits its table (columns, lines) is checked where it is used (``fits``). Every
    number is an ``int`` (never ``True`` or ``7.0``): column numbers go into SQL names."""
    keys = {'v', 'source', 'detector', 'header', 'header_by', 'first', 'columns', 'roles', 'unit', 'measure',
            'required', 'key', 'zone', 'checks', 'lines', 'cells', 'format', 'voids'}  # fmt: skip
    try:
        _need(type(body) is dict and set(body) == keys and _int(body['v'], V, V))
        source = body['source']
        _need(type(source) is dict and set(source) == {'revision', 'sheet'})
        _need(type(source['revision']) is str and _HEX.fullmatch(source['revision']))
        _need(_text(source['sheet'], 255))
        _need(_int(body['detector'], 1, 1000) and _int(body['first']))
        _need(body['header'] is None or (_int(body['header']) and body['header'] < body['first']))
        _need(body['header_by'] in ('proposal', 'person'))
        columns = body['columns']
        _need(type(columns) is list and len(columns) <= MAX_COLUMNS and all(map(_rule_ok, columns)))
        cols = [rule['col'] for rule in columns]
        _need(cols == sorted(set(cols)))
        _need(sum(rule['kind'] != 'text' for rule in columns) <= MAX_TYPED)
        roles = body['roles']
        _need(type(roles) is dict and len(roles) <= MAX_ROLES)
        _need(all(type(name) is str and _NAME.fullmatch(name) and _int(col, 1, 256) and col in cols
                   for name, col in roles.items()))  # fmt: skip
        _need(len(set(roles.values())) == len(roles))
        _need(type(body['unit']) is str and _NAME.fullmatch(body['unit']))
        _need(body['measure'] is None or (type(body['measure']) is str and body['measure'] in roles))
        for field in ('required', 'key'):
            names = body[field]
            _need(type(names) is list and all(type(name) is str and name in roles for name in names))
            _need(len(set(names)) == len(names))
        _need(zone_ok(body['zone']))
        _need(body['format'] is None or _text(body['format'], 60, 1))
        voids = body['voids']
        if voids is not None:
            _need(
                type(voids) is dict and set(voids) == {'role', 'words', 'partial', 'answer'} and voids['role'] in roles
            )
            _need(voids['answer'] in (None, *VOID_ANSWERS))
            for field in ('words', 'partial'):
                _need(type(voids[field]) is list and len(voids[field]) <= MAX_VOIDS)
                _need(voids[field] == sorted(set(voids[field])))
                _need(all(_text(word, 40, 1) and word == word.strip().casefold() for word in voids[field]))
            _need(len(voids['words']) > 0 and not set(voids['words']) & set(voids['partial']))
        checks = body['checks']
        _need(type(checks) is dict and set(checks) == {'words', 'fill', 'weak', 'sums'})
        sums = checks['sums']
        _need(type(sums) is list and len(sums) <= MAX_ANSWERS)
        _need(all(
            type(item) is dict and set(item) == {'rows', 'answer'} and type(item['rows']) is str
            and _KEY.fullmatch(item['rows']) and item['answer'] in SUM_ANSWERS for item in sums
        ))  # fmt: skip
        _need(len({item['rows'] for item in sums}) == len(sums))
        for field in ('words', 'fill', 'weak'):
            words = checks[field]
            _need(type(words) is list and len(words) <= MAX_WORDS and len(set(words)) == len(words))
            _need(all(_text(word, 40, 1) and word == _normal(word) for word in words))
        lines = body['lines']
        _need(type(lines) is dict and set(lines) == set(EXCEPTIONS) and all(map(_lines, lines.values())))
        listed = [line for kind in EXCEPTIONS for line in lines[kind]]
        _need(len(listed) == len(set(listed)))
        cells = body['cells']
        _need(type(cells) is list and len(cells) <= MAX_CELLS)
        _need(all(
            type(item) is dict and set(item) == {'line', 'col', 'notation'} and _int(item['line'])
            and _int(item['col'], 1, 256) and item['col'] in cols and item['notation'] in ('de', 'en')
            for item in cells
        ))  # fmt: skip
        places = [(item['line'], item['col']) for item in cells]
        _need(places == sorted(set(places)))
        size = len(canonical(body).encode())
    except (_Unfit, KeyError, TypeError, UnicodeError):
        raise ReadingError() from None
    if size > MAX_BYTES:
        raise ReadingError('Diese Lesart ist zu groß zum Speichern (mehr als 8 KB).', 413)
    return body


def fits(body, meta):
    """ReadingError unless ``body`` belongs to this prepared table (revision, sheet, columns, lines)."""
    width = int(meta.get('width', 0))
    if body['source'] != {'revision': meta.get('revision'), 'sheet': meta.get('sheet_key')} or any(
        rule['col'] > width for rule in body['columns']
    ):
        raise ReadingError()


def _rule(body, col):
    return next((rule for rule in body['columns'] if rule['col'] == col), None)


# ---------------------------------------------------------------- The add-on's plan of roles


def checked_plan(plan):
    """The words for a proposal (MyAI's own and those an add-on brings): roles (name, kinds, words, ``as``, ``fallback``, optional ``counts``: headings
    of things that are counted, such as visitors, which name the role but stay plain numbers), measure, required, key
    (``start``, ``extend``, ``same``), sum words (``checks``; the weak ones such as Netto or Umsatz in ``weak``) and
    filler words (``fill``), usual column names (``headings``) and units. ``formats`` are exports known by their
    headings (``name``; at least three ``words``, each the start of a heading in the heading row; ``pins``: role →
    one of these words, the column that role is taken from without asking; an export of free terms has no ``words``
    but ``terms``: ``first`` the words of its first heading and ``like`` a regular expression every other heading
    fits as a whole; ``zeitraum`` ``'titel'``: the period of the export stands only in the lines above the heading;
    ``spalten``: ``{label: [words]}``, further columns of the export by the start of their heading, each only if it is
    there, so that an add-on can tell which column means what without a role for each: ``format_columns``);
    ``voids`` (``role``, ``words``,
    ``partial``): cells of that role that say an order was refunded or cancelled (``words``) or only partly refunded
    (``partial``: counted in full, the line says so). Plain data, checked like a reading."""
    try:
        _need(
            type(plan) is dict
            and set(plan)
            == {
                'roles',
                'measure',
                'required',
                'key',
                'checks',
                'fill',
                'weak',
                'headings',
                'units',
                'formats',
                'voids',
            }
        )
        roles = plan['roles']
        _need(type(roles) is list and 0 < len(roles) <= MAX_ROLES)
        names = []
        for role in roles:
            _need(type(role) is dict and {'name', 'kinds', 'words', 'as', 'fallback'} <= set(role) <= {
                'name', 'kinds', 'words', 'as', 'fallback', 'counts'})  # fmt: skip
            _need(type(role['name']) is str and _NAME.fullmatch(role['name']) and role['name'] not in names)
            _need(type(role['kinds']) is list and role['kinds'] and set(role['kinds']) <= set(KINDS))
            _need(type(role['words']) is list and len(role['words']) <= 40)
            _need(all(_text(word, 40, 2) and word == word.casefold() for word in role['words']))
            _need(role['as'] in (None, 'text', 'money') and type(role['fallback']) is bool)
            counts = role.get('counts', [])
            _need(type(counts) is list and len(counts) <= 40)
            _need(all(_text(word, 40, 2) and word == word.casefold() for word in counts))
            names.append(role['name'])
        _need(plan['measure'] is None or plan['measure'] in names)
        _need(type(plan['required']) is list and set(plan['required']) <= set(names))
        key = plan['key']
        _need(type(key) is dict and set(key) == {'start', 'extend', 'same'})
        _need(key['start'] is None or key['start'] in names)
        _need(type(key['extend']) is list and set(key['extend']) <= set(names))
        _need(key['same'] is None or key['same'] in names)
        for field in ('checks', 'fill', 'weak', 'headings'):
            words = plan[field]
            _need(type(words) is list and len(words) <= MAX_WORDS)
            _need(all(_text(word, 40, 1) and word == word.casefold() for word in words))
        formats_ = plan['formats']
        _need(type(formats_) is list and len(formats_) <= MAX_FORMATS)
        for known in formats_:
            _need(
                type(known) is dict
                and {'name', 'words', 'pins'} <= set(known) <= {'name', 'words', 'pins', 'terms', 'zeitraum', 'spalten'}
            )
            spalten = known.get('spalten', {})
            _need(type(spalten) is dict and len(spalten) <= MAX_SPALTEN)
            for label, words in spalten.items():
                _need(type(label) is str and _NAME.fullmatch(label) and type(words) is list and 0 < len(words) <= 8)
                _need(all(_text(word, 40, 2) and word == word.casefold() and _tokens(word) for word in words))
            _need(_text(known['name'], 60, 1))
            _need(known.get('zeitraum') in (None, 'titel'))  # the period stands only in the lines above the heading
            terms = known.get('terms')
            if terms is not None:  # an export of free terms: the first heading, then headings of this shape
                _need(type(terms) is dict and set(terms) == {'first', 'like'} and known['words'] == [])
                _need(type(terms['first']) is list and 0 < len(terms['first']) <= 8)
                _need(all(_text(word, 40, 2) and word == word.casefold() for word in terms['first']))
                _need(_text(terms['like'], 120, 1))
                _need(re.compile(terms['like']) is not None)
            else:
                _need(type(known['words']) is list and 3 <= len(known['words']) <= 8)
            _need(all(_text(word, 40, 2) and word == word.casefold() and _tokens(word) for word in known['words']))
            _need(len(set(known['words'])) == len(known['words']))
            _need(type(known['pins']) is dict and set(known['pins']) <= set(names))
            _need(all(word in known['words'] for word in known['pins'].values()))
        voids = plan['voids']
        if voids is not None:
            _need(type(voids) is dict and set(voids) == {'role', 'words', 'partial'} and voids['role'] in names)
            for field in ('words', 'partial'):
                _need(type(voids[field]) is list and len(voids[field]) <= MAX_VOIDS)
                _need(all(_text(word, 40, 1) and word == word.strip().casefold() for word in voids[field]))
            _need(len(voids['words']) > 0 and not set(voids['words']) & set(voids['partial']))
        units = plan['units']
        _need(type(units) is list and len(units) <= 10)
        for unit in units:
            _need(type(unit) is dict and set(unit) == {'unit', 'roles', 'repeat'})
            _need(type(unit['unit']) is str and _NAME.fullmatch(unit['unit']))
            _need(type(unit['roles']) is list and set(unit['roles']) <= set(names))
            _need(type(unit['repeat']) is bool)
    except (_Unfit, KeyError, TypeError, re.error):
        raise ReadingError('Die Rollen für die Tabelle passen nicht.', 500) from None
    return plan


def plan_id(plan):
    return hashlib.sha256((canonical(plan) + f'|{DETECTOR}|{V}').encode()).hexdigest()


# ---------------------------------------------------------------- Columns and headings


def _cut(text):
    return ' '.join(str(text or '').split())[:MAX_HEADING]


def _unique(name, seen):
    unique, number = name, 2
    while unique.casefold() in seen:
        unique, number = f'{name} ({number})', number + 1
    seen.add(unique.casefold())
    return unique


def names(cells, width):
    """Every column's name, unique among all (case aside): its heading, else „Spalte 3“; a stand-in name also keeps
    clear of headings further right, so that those stay as written."""
    found_names = [_cut(cell) for cell in cells][:width]
    found_names += [''] * (width - len(found_names))
    headings = {name.casefold() for name in found_names if name}
    taken = set()
    found = []
    for index, name in enumerate(found_names):
        if name:
            found.append(_unique(name, taken))
        else:
            stand_in = _unique(f'Spalte {index + 1}', taken | headings)
            taken.add(stand_in.casefold())
            found.append(stand_in)
    return found


def _row_cells(connection, width, where, args=()):
    fields = ', '.join(f't{position}, x{position}' for position in range(width))
    return [
        (pos, line, [_cell(row[2 * i], row[2 * i + 1]) if row[2 * i] is not None else '' for i in range(width)])
        for pos, line, *row in connection.execute(f'SELECT pos, line, {fields} FROM rows WHERE {where}', args)
    ]


def headings(connection, meta, body):
    """The names of all columns under ``body``'s heading row (``names``)."""
    width = int(meta['width'])
    if body['header'] is None:
        return names([], width)
    found = _row_cells(connection, width, 'line = ?', (body['header'],))
    return names(found[0][2] if found else [], width)


def _shapes(value):
    """The kinds one cell could have on its own (for finding the heading row)."""
    text = value.strip()
    if not text:
        return None
    if isinstance(value, formats.NumberValue):
        return {'money', 'number'} if value.currency else {'number'}
    stats = formats.Stats()
    stats.add(value)
    found = set()
    if stats.dates['de'] or stats.dates['iso'] or stats.dates['dmy'] or stats.dates['mdy']:
        found.add('date')
    if stats.times:
        found.add('time')
    if stats.instants:
        found.add('instant')
    if stats.currencies:
        found.add('money')
    if stats.numbers['de'] or stats.numbers['en']:
        found.add('number')
    return found


_VALUES = {'date', 'time', 'instant', 'money'}  # a heading never holds a date, a time or an amount
_SHAPED = ('date', 'time', 'instant', 'money', 'number')


def _heading_row(connection, width, known=()):
    """``(line of the heading row or None, pos, doubt)``. A heading row holds texts (or plain numbers such as years)
    where the rows under it hold dates, times or numbers; a row with a date, a time or an amount is data. Only a row
    that differs in kind from the data in every such column is taken silently; ``doubt`` (lines to offer, the person
    may also say there is none) when two rows are equally good, when the row agrees with the data in some column,
    or when the first row of numbers stands over numbers. Where all columns hold texts, a row silently only when each
    of its filled cells is, as a whole, a usual column name (``known``); else no heading row and the first row
    asked."""
    rows = _row_cells(connection, width, 'pos <= ?', (HEAD_ROWS + SAMPLE,))
    if not rows:
        return None, 0, []
    shapes = [[_shapes(value) for value in cells] for _, _, cells in rows]
    best, found = 0, []
    for index in range(min(HEAD_ROWS, len(rows))):
        own_row = shapes[index]
        if sum(shape is not None for shape in own_row) < min(2, width):
            continue
        if any(shape and shape & _VALUES for shape in own_row):
            continue
        score = agree = 0
        below = shapes[index + 1 : index + 1 + SAMPLE]
        for col in range(width):
            own = own_row[col]
            cells = [row[col] for row in below if row[col] is not None]
            kinds = {
                kind for kind in _SHAPED if cells and formats.fits(sum(kind in shape for shape in cells), len(cells))
            }
            if own is None or not kinds:
                continue
            if own & kinds:
                agree += 1
            else:
                score += 1
        if score > best:
            best, found = score, [(index, agree)]
        elif score == best and score:
            found.append((index, agree))
    if best:
        index, agree = found[0]
        doubt = [rows[i][1] for i, _ in found] if len(found) > 1 or agree else []
        return rows[index][1], rows[index][0], doubt
    if any(shape and shape & _VALUES for shape in shapes[0]):
        return None, 0, []  # data from the first row on
    if _like_below(shapes, width):
        return None, 0, [rows[0][1]]  # numbers over numbers (years?): asked, meanwhile no row taken away
    # Texts over texts: the first row with texts is a heading row only when all its texts are usual column names
    # („Name“, „Kommentar“; not „Top Produkt“ or „Marktplatz“); else it is asked, and meanwhile no row is taken away.
    index = next((i for i, row in enumerate(shapes[:HEAD_ROWS]) if sum(shape is not None for shape in row) >=
                  min(2, width)), 0)  # fmt: skip
    names_known = {_normal(word) for word in known}
    filled = [_normal(str(value)) for value in rows[index][2] if str(value).strip()]
    if filled and all(text in names_known for text in filled):
        return rows[index][1], rows[index][0], []
    return None, 0, [rows[index][1]]


def _like_below(shapes, width):
    """Whether the first row holds, in the columns of dates, times or numbers below it, values of the same kind (a
    file without a heading row) and nowhere a text where the rows below hold such values."""
    below = shapes[1 : 1 + SAMPLE]
    alike = 0
    for col in range(width):
        cells = [row[col] for row in below if row[col] is not None]
        kinds = [kind for kind in ('date', 'time', 'instant', 'money', 'number') if cells
                 and formats.fits(sum(kind in shape for shape in cells), len(cells))]  # fmt: skip
        own = shapes[0][col]
        if not kinds or own is None:
            continue
        if not own & set(kinds):
            return False
        alike += 1
    return alike > 0


def _stats(connection, width, below_pos, cells_above, heads=()):
    """``formats.Stats`` of every column over the rows after ``below_pos``: the different values once each, minus the
    cells of the rows above (``cells_above``). A heading that names a currency (``Betrag (EUR)``) lets plain numbers
    under it count as amounts of that currency."""
    stats = [formats.Stats(_cut(heads[index]) if index < len(heads) else '') for index in range(width)]
    minus = [dict() for _ in range(width)]
    longs = [0] * width
    for cells in cells_above:
        for position, value in enumerate(cells):
            if not str(value).strip():
                continue
            if len(value) > 100 and not isinstance(value, formats.NumberValue):
                longs[position] += 1
                continue
            if isinstance(value, formats.NumberValue):
                key = str(value), '%' if value.percent else value.currency
            else:
                key = str(value), TEXT
            minus[position][key] = minus[position].get(key, 0) + 1
    for position, text, kept, times in connection.execute('SELECT p, t, x, n FROM vals ORDER BY p'):
        times -= minus[position].get((text, kept), 0)
        if times > 0:
            stats[position].add(_cell(text, kept), times)
    for position, long in connection.execute('SELECT position, long FROM columns'):
        stats[position].filled += max(0, long - longs[position])
    return stats


def _column_rule(col, heading, stats, reading, notation):
    kind = _KIND[reading.kind]
    rule = {'col': col, 'heading': heading, 'kind': kind, 'by': 'proposal'}
    if kind in ('number', 'money'):
        own_de, own_en = stats.evidence['de'], stats.evidence['en']
        if own_de != own_en:
            decided = 'de' if own_de > own_en else 'en'
        elif stats.unsure:
            decided = None  # no cell of the column says how 1.234 is meant: a question
        else:
            decided = reading.notation or notation
        rule['notation'] = decided
        if kind == 'number':
            rule['scale'] = stats.scales[decided or reading.notation]
        else:
            rule.update(currency=reading.currency, scale=2, plain=reading.plain)
    elif kind == 'date':
        rule['order'] = reading.order
    return rule


def _slash_both(stats):
    slash = stats.dates['slash']
    return (
        slash
        and stats.dates['dmy'] == stats.dates['mdy'] == slash
        and formats.fits(slash + stats.dates['de'] + stats.dates['iso'], stats.filled)
    )


def base(connection, meta, header=None, known=()):
    """MyAI's own reading of the columns: ``(heading line, first line, rules of all columns, tied lines)``.

    ``header`` (a line, or 0 for none) is the person's; else the heading row is looked for (``_heading_row``, with
    the usual column names ``known``)."""
    width = int(meta['width'])
    tie = []
    if header is None:
        line, pos, tie = _heading_row(connection, width, known)
    elif header == 0:
        line, pos = None, 0
    else:
        found = connection.execute('SELECT pos FROM rows WHERE line = ?', (header,)).fetchone()
        if found is None:
            raise ReadingError('Diese Zeile gibt es in der Tabelle nicht.')
        line, pos = header, found[0]
    following = connection.execute('SELECT line FROM rows WHERE pos > ? ORDER BY pos LIMIT 1', (pos,)).fetchone()
    first = following[0] if following else (line or 0) + 1
    above = [cells for _, _, cells in _row_cells(connection, width, 'pos <= ?', (pos,))]
    heads = above[-1] if line is not None and above else []
    stats = _stats(connection, width, pos, above, heads)
    notation = formats.file_notation(stats)
    rules = []
    for position, column in enumerate(stats):
        reading = column.reading(notation)
        if reading.kind == 'text' and _slash_both(column):
            reading = formats.Reading('datum', order=None)
        heading = _cut(heads[position]) if position < len(heads) else ''
        rule = _column_rule(position + 1, heading, column, reading, notation)
        rule['filled'] = column.filled
        rules.append(rule)
    return line, first, rules, tie


# ---------------------------------------------------------------- The proposal


def _tokens(heading):
    return _WORD.findall(heading.casefold())


def _named(heading, words):
    tokens = _tokens(heading)
    for word in words:
        parts = _tokens(word)
        if len(parts) > 1:
            if ' '.join(parts) in ' '.join(tokens):
                return True
            continue
        for token in tokens:
            if token == word or (len(word) >= 3 and (token.startswith(word) or token.endswith(word))):
                return True
    return False


def _first_named(rules, words):
    """The column a role takes among ``rules`` named by ``words``: the earlier word of the list wins, not the column
    further left; for one word the heading that is exactly this word comes before one that only starts with it."""
    for word in words:
        parts = _tokens(word)
        for found in (
            [rule for rule in rules if _tokens(rule['heading']) == parts],
            [rule for rule in rules if _named(rule['heading'], [word])],
        ):
            if found:
                return found[0]
    return None


def _as(rule, spec):
    """The rule of a column taken for a role: identifiers read as text, an amount without currency as money (a column
    named by ``counts`` stays a number: visitors are no euros)."""
    rule = {key: value for key, value in rule.items() if key != 'filled'}
    if spec['as'] == 'text' and rule['kind'] != 'text':
        return {'col': rule['col'], 'heading': rule['heading'], 'kind': 'text', 'by': rule['by']}
    if spec['as'] == 'money' and rule['kind'] == 'number' and not _named(rule['heading'], spec.get('counts', [])):
        return {
            'col': rule['col'],
            'heading': rule['heading'],
            'kind': 'money',
            'by': rule['by'],
            'notation': rule['notation'],
            'currency': None,
            'scale': 2,
            'plain': True,
        }
    return rule


def _assign(plan, rules, fixed=None, pins=None):
    """Roles by heading words and kinds, in the plan's order; ``fixed`` ({role: col}) the person's own choices
    (col None: the role is nobody's); ``pins`` ({role: col}) the columns a known export (``plan['formats']``) says,
    taken where the column is read as a kind the role takes. Returns ``(roles, rules by col, measure candidates)``."""
    fixed = fixed or {}
    roles, chosen, candidates = {}, {}, []
    taken = {col for col in fixed.values() if col is not None}
    for role, col in fixed.items():
        if col is not None:
            roles[role] = col
    by_col = {rule['col']: rule for rule in rules}
    for spec in plan['roles']:
        col = (pins or {}).get(spec['name'])
        rule = by_col.get(col)
        if spec['name'] not in fixed and rule and col not in taken and rule['filled'] and rule['kind'] in spec['kinds']:
            roles[spec['name']] = col
            taken.add(col)
    for spec in plan['roles']:
        name = spec['name']
        if name in fixed or name in roles:
            continue
        fitting = [
            rule for rule in rules if rule['col'] not in taken and rule['filled'] and rule['kind'] in spec['kinds']
        ]
        words = [*spec['words'], *spec.get('counts', [])]
        named = [rule for rule in fitting if _named(rule['heading'], words)]
        if not named and spec['fallback']:
            usual = [rule for rule in fitting if rule['kind'] == spec['kinds'][0]]
            named = usual if len(usual) == 1 or name == plan['measure'] else []
        if not named:
            continue
        if name == plan['measure'] and len(named) > 1:
            candidates = [rule['col'] for rule in named]
        chosen_rule = _first_named(named, words) or named[0]
        roles[name] = chosen_rule['col']
        taken.add(chosen_rule['col'])
    specs = {spec['name']: spec for spec in plan['roles']}
    for name, col in roles.items():
        chosen[col] = _as(by_col[col], specs[name])
    return roles, chosen, candidates


def _free_terms(terms, heads, cells):
    """Whether the heading row is that of an export of free terms (a first heading such as ``Woche`` and then one
    heading of one shape, ``Kaffee: (Deutschland)``, for each term): the first heading is one of ``first`` and every other filled heading fits ``like``
    (a regular expression for the whole heading, case folded)."""
    if len(heads) < 2 or cells[0] not in [_tokens(word) for word in terms['first']]:
        return False
    rest = [text.casefold().strip() for text in heads[1:] if text.strip()]
    pattern = re.compile(terms['like'])
    return bool(rest) and all(pattern.fullmatch(text) for text in rest)


def _match(plan, heads):
    """``(known, found)`` of the known export whose words all start a heading of the heading row ``heads`` (each in a
    cell of its own; ``found``: ``{word: col}``, a free-terms export has none), else ``(None, {})``."""
    cells = [_tokens(text) for text in heads]
    for known in plan['formats']:
        if known.get('terms'):
            if _free_terms(known['terms'], heads, cells):
                return known, {}
            continue
        found, used = {}, set()
        for word in known['words']:
            at = _heading_of(cells, _tokens(word), used)
            if at is None:
                break
            used.add(at)
            found[word] = at + 1
        else:
            return known, found
    return None, {}


def _free(cells, used):
    return [i for i, tokens in enumerate(cells) if i not in used]


def _same(cells, parts, used):
    return next((i for i in _free(cells, used) if cells[i] == parts), None)


def _starts(cells, parts, used):
    return next((i for i in _free(cells, used) if cells[i][: len(parts)] == parts), None)


def _heading_of(cells, parts, used):
    """The index of the free heading that is ``parts`` (the same heading first), else the first that starts with it."""
    at = _same(cells, parts, used)
    return at if at is not None else _starts(cells, parts, used)


def _known_format(plan, heads):
    """``(name, pins)`` of the known export (``_match``); ``pins`` is ``{role: col}`` (``checked_plan``: ``formats``)."""
    known, found = _match(plan, heads)
    if known is None:
        return None, {}
    return known['name'], {role: found[word] for role, word in known['pins'].items()}


def format_columns(plan, heads):
    """``(name, {label: col})`` of the known export the heading row ``heads`` fits: its columns by the labels of ``spalten``
    (columns from 1, each column for one label only; a heading that is one of the words before one that starts with a word); the
    name is None and the columns are empty when no known export fits."""
    known, _found = _match(plan, heads)
    if known is None:
        return None, {}
    cells = [_tokens(text) for text in heads]
    used, columns = set(), {}  # the words of the export may name the same columns again; the labels share none
    for label, words in known.get('spalten', {}).items():
        parts = [_tokens(word) for word in words]
        at = next(
            (i for part in parts if (i := _same(cells, part, used)) is not None), None
        )  # a heading of its own first
        if at is None:
            at = next((i for part in parts if (i := _starts(cells, part, used)) is not None), None)
        if at is not None:
            used.add(at)
            columns[label] = at + 1
    return known['name'], columns


def _empty(position):
    return f"trim(coalesce(t{position}, '')) = ''"


def _filled(position):
    return f"trim(coalesce(t{position}, '')) <> ''"


def _derive_key(connection, plan, roles, measure, first, skipped=()):
    """The roles that together name one receipt: start with the plan's start role, add the extending roles in their
    order where a value of the key has several of them; still several values of ``same`` in one group: no sure key."""
    key_plan = plan['key']
    start = key_plan['start']
    if start not in roles:
        return []
    where = [f'line >= {int(first)}', _filled(roles[start] - 1)]
    if measure in roles:
        where.append(_filled(roles[measure] - 1))
    if skipped:
        where.append(f'line NOT IN ({",".join(str(int(line)) for line in skipped)})')
    condition = ' AND '.join(where)

    def mixed(key, other):
        group = ', '.join(f"trim(coalesce(t{roles[name] - 1}, ''))" for name in key)
        found = connection.execute(
            f"SELECT 1 FROM rows WHERE {condition} GROUP BY {group} "
            f"HAVING count(DISTINCT trim(coalesce(t{roles[other] - 1}, ''))) > 1 LIMIT 1"
        ).fetchone()
        return found is not None

    key = [start]
    for name in key_plan['extend']:
        if name in roles and name != start and name not in key and mixed(key, name):
            key.append(name)
    same = key_plan['same']
    if same in roles and same not in key and mixed(key, same):
        return []
    order = [name for name in key_plan['extend'] if name in key]
    return order + [start]


def _normal(text):
    return ' '.join(_tokens(text))


class SumWords:
    """The sum words of a reading (``checks.words``), the weak ones among them (``checks.weak``: Netto, Umsatz …, also
    names of shops or kinds of entries) and its filler words (``checks.fill``)."""

    def __init__(self, words, fill=(), weak=()):
        self.single = {word for word in words if ' ' not in word}
        self.phrases = [tuple(word.split()) for word in words if ' ' in word]
        self.fill = set(fill)
        self.weak = set(weak)
        long = sorted((word for word in self.single if len(word) >= 5), key=len, reverse=True)
        self.end = re.compile(f'(?:{"|".join(map(re.escape, long))})\\Z') if long else None
        # A text without any of the words in it is passed over at once (most cells of a large file).
        parts = sorted({*self.single, *(phrase[0] for phrase in self.phrases)}, key=len, reverse=True)
        self.any = re.compile('|'.join(map(re.escape, parts))) if parts else None

    def look(self, text):
        """None when ``text`` holds no sum word; else ``(rest, weak)``: the words of it that are neither sum words,
        filler words nor numbers (empty: the cell consists of sum words), and whether all its sum words are weak. A
        sum word counts as a whole word, as words in a row (``grand total``) or as the end of a longer word
        (Tagessumme, Wochensumme), never as its start (Sumatra, Totalreiniger, Gesamtpaket)."""
        if not text or self.any is None or not self.any.search(text.casefold()):
            return None
        tokens = _tokens(text)
        found, strong, rest, index = False, False, [], 0
        while index < len(tokens):
            phrase = next((p for p in self.phrases if tuple(tokens[index : index + len(p)]) == p), None)
            if phrase:
                found, strong, index = True, strong or ' '.join(phrase) not in self.weak, index + len(phrase)
                continue
            token = tokens[index]
            ending = None if token in self.single or self.end is None else self.end.search(token)
            if token in self.single or ending:
                found = True
                strong = strong or (ending.group(0) if ending else token) not in self.weak
            elif not token.isdigit() and token not in self.fill:
                rest.append(token)
            index += 1
        return (tuple(rest), not strong) if found else None

    def rest(self, text):
        """The words of ``text`` besides its sum words (``look``); None without a sum word."""
        found = self.look(text)
        return None if found is None else found[0]


def sum_word(text, words):
    """Whether ``text`` holds a sum word (``SumWords.rest``)."""
    return SumWords(words).rest(text) is not None


def _unit(connection, plan, roles, first):
    for unit in plan['units']:
        if not all(name in roles for name in unit['roles']):
            continue
        if unit['repeat']:
            start = plan['key']['start']
            if start not in roles:
                continue
            position = roles[start] - 1
            found = connection.execute(
                f"SELECT 1 FROM rows WHERE line >= ? AND {_filled(position)} GROUP BY trim(t{position}) "
                'HAVING count(*) > 1 LIMIT 1',
                (first,),
            ).fetchone()
            if found is None:
                continue
        return unit['unit']
    return 'zeile'


def complete(connection, meta, plan, header=None, fixed=None, keep=None):
    """A whole reading from the plan: ``(body, info)``. ``header``/``fixed`` are the person's own choices (heading
    line, roles); ``keep`` a reading whose person-made rules, zone, exceptions and checks carry over.

    ``info``: ``{'tie': lines equally good for headings, 'measure': candidate columns, 'rules': all columns}``."""
    known = {*plan['headings'], *(word for spec in plan['roles'] for word in [*spec['words'], *spec.get('counts', [])])}
    line, first, rules, tie = base(connection, meta, header, sorted(known))
    heads = next((cells for _, found, cells in _row_cells(connection, int(meta['width']), 'line = ?', (line,))
                  if found == line), []) if line is not None else []  # fmt: skip
    name, pins = _known_format(plan, heads)
    roles, chosen, candidates = _assign(plan, rules, fixed, pins)
    # Amounts without a role (Netto beside Brutto) are read too: a sum row may show in them (rule 7). Whole numbers
    # without a role (a till, a table) are no amounts.
    for rule in rules:
        amount = rule['kind'] == 'money' or (rule['kind'] == 'number' and rule['scale'] > 0)
        if amount and rule['col'] not in chosen and rule['filled'] and rule['notation'] and len(chosen) < MAX_TYPED:
            chosen[rule['col']] = {key: value for key, value in rule.items() if key != 'filled'}
    if keep is not None:
        for rule in keep['columns']:
            if rule['by'] == 'person' and rule['col'] in chosen:
                chosen[rule['col']] = dict(rule)
    if fixed:
        for role, col in fixed.items():
            if col is not None and col in chosen:
                chosen[col]['by'] = 'person'
    measure = plan['measure'] if plan['measure'] in roles else None
    skipped = keep['lines']['skip'] if keep else []
    key = _derive_key(connection, plan, roles, measure, first, skipped)
    checks = {
        'words': [word for word in dict.fromkeys(_normal(word) for word in plan['checks']) if word],
        'fill': [word for word in dict.fromkeys(_normal(word) for word in plan['fill']) if word],
        'weak': [word for word in dict.fromkeys(_normal(word) for word in plan['weak']) if word],
        'sums': [dict(item) for item in keep['checks']['sums']] if keep else [],
    }
    voids = plan['voids']
    voids = None if voids is None or voids['role'] not in roles else {
        'role': voids['role'],
        'words': sorted(set(voids['words'])),
        'partial': sorted(set(voids['partial'])),
        'answer': keep['voids']['answer'] if keep and keep['voids'] else None,
    }  # fmt: skip
    body = {
        'v': V,
        'source': {'revision': meta['revision'], 'sheet': meta['sheet_key']},
        'detector': DETECTOR,
        'header': line,
        'header_by': 'person' if header is not None else 'proposal',
        'first': first,
        'columns': [chosen[col] for col in sorted(chosen)],
        'roles': roles,
        'unit': _unit(connection, plan, roles, first),
        'measure': measure,
        'required': [name for name in plan['required'] if name in roles],
        'key': key,
        'zone': keep['zone'] if keep else None,
        'checks': checks,
        'lines': {kind: list(keep['lines'][kind]) if keep else [] for kind in EXCEPTIONS},
        'cells': [item for item in keep['cells'] if item['col'] in chosen] if keep else [],
        'format': name,
        'voids': voids,
    }
    return checked(body), {
        'tie': tie if header is None else [],
        'measure': candidates,
        'rules': rules,
    }


# ---------------------------------------------------------------- Changing a reading


def change(connection, meta, plan, body, wanted):
    """A new reading from ``body`` with one typed change ``wanted`` (the person's): ``{'art': …}``.

    - ``schreibweise`` (``spalte``, ``wert`` de/en), ``reihenfolge`` (``spalte``, ``wert`` dmy/mdy), ``waehrung``
      (``spalte``, ``wert``): a rule of a column;
    - ``rolle`` (``spalte``, ``rolle``; '' for none): which role a column plays (the other columns keep theirs);
    - ``kopf`` (``zeile``; 0 for none): the heading row, the columns read anew below it;
    - ``zeile`` (``zeile``, ``wert`` data/check/note/skip or '' for MyAI's rule): one row's kind;
    - ``summen`` (``wert`` data/check, ``kennung``): all rows asked about sums at once; ``kennung`` names that set of
      rows (``facts.asked.rows``), and the answer holds for exactly this set (``checks.sums``), never as a rule;
    - ``erstattung`` (``wert`` skip/data): whether rows of refunded or cancelled orders are taken off or counted
      (``voids.answer``), asked once and kept for files built the same way;
    - ``zone`` (``wert``): the time zone for points in time;
    - ``zelle`` (``zeile``, ``spalte``, ``wert`` de/en): how one cell's number is meant.
    """
    art = wanted.get('art')
    new = json.loads(json.dumps(body))
    col = wanted.get('spalte')
    if art in ('schreibweise', 'reihenfolge', 'waehrung'):
        rule = _rule(new, col)
        if rule is None:
            raise ReadingError('Diese Spalte wird nicht gelesen.')
        field, allowed = {
            'schreibweise': ('notation', ('de', 'en')),
            'reihenfolge': ('order', ('dmy', 'mdy')),
            'waehrung': ('currency', CURRENCIES),
        }[art]
        if field not in rule or wanted.get('wert') not in allowed:
            raise ReadingError()
        rule[field] = wanted['wert']
        rule['by'] = 'person'
        if art == 'schreibweise' and rule['kind'] == 'number':
            rule['scale'] = max(rule['scale'], _scale(connection, col, wanted['wert']))
        return checked(new)
    if art == 'rolle':
        role = wanted.get('rolle')
        names_known = [spec['name'] for spec in plan['roles']]
        if not _int(col, 1, int(meta['width'])) or (role != '' and role not in names_known):
            raise ReadingError()
        fixed = {name: value for name, value in new['roles'].items()}
        for name, value in list(fixed.items()):
            if value == col:
                fixed[name] = None
        if role:
            fixed[role] = col
        for name in names_known:
            fixed.setdefault(name, None)
        header = (new['header'] or 0) if new['header_by'] == 'person' else None
        made, _ = complete(connection, meta, plan, header, fixed, keep=new)
        return made
    if art == 'kopf':
        line = wanted.get('zeile')
        if not _int(line, 0):
            raise ReadingError()
        made, _ = complete(connection, meta, plan, line, None, keep=None)
        made['zone'] = new['zone']
        return checked(made)
    if art == 'zeile':
        line, kind = wanted.get('zeile'), wanted.get('wert')
        if not _int(line) or kind not in (*EXCEPTIONS, ''):
            raise ReadingError()
        if connection.execute('SELECT 1 FROM rows WHERE line = ?', (line,)).fetchone() is None:
            raise ReadingError('Diese Zeile gibt es in der Tabelle nicht.')
        for name in EXCEPTIONS:
            new['lines'][name] = [item for item in new['lines'][name] if item != line]
        if kind:
            if len(new['lines'][kind]) >= MAX_LINES:
                raise ReadingError(f'Mehr als {MAX_LINES} Ausnahmen dieser Art lassen sich nicht merken.', 413)
            new['lines'][kind] = sorted({*new['lines'][kind], line})
        return checked(new)
    if art == 'summen':
        rows = wanted.get('kennung')
        if wanted.get('wert') not in SUM_ANSWERS or type(rows) is not str or not _KEY.fullmatch(rows):
            raise ReadingError()
        kept = [item for item in new['checks']['sums'] if item['rows'] != rows]
        new['checks']['sums'] = [*kept, {'rows': rows, 'answer': wanted['wert']}][-MAX_ANSWERS:]
        return checked(new)
    if art == 'erstattung':
        if new['voids'] is None or wanted.get('wert') not in VOID_ANSWERS:
            raise ReadingError('Diese Datei hat keine erstatteten Bestellungen.')
        new['voids']['answer'] = wanted['wert']
        return checked(new)
    if art == 'zone':
        if not zone_ok(wanted.get('wert')) or wanted.get('wert') is None:
            raise ReadingError('Diese Zeitzone kennt MyAI nicht.')
        new['zone'] = wanted['wert']
        return checked(new)
    if art == 'zelle':
        line, notation = wanted.get('zeile'), wanted.get('wert')
        if not _int(line) or _rule(new, col) is None or notation not in ('de', 'en'):
            raise ReadingError()
        cells = [item for item in new['cells'] if (item['line'], item['col']) != (line, col)]
        cells.append({'line': line, 'col': col, 'notation': notation})
        new['cells'] = sorted(cells, key=lambda item: (item['line'], item['col']))
        return checked(new)
    raise ReadingError('Diese Änderung gibt es nicht.')


def _scale(connection, col, notation):
    places = 0
    for (text,) in connection.execute('SELECT t FROM vals WHERE p = ? AND x = ?', (col - 1, TEXT)):
        value = formats.numbers(text).get(notation)
        if value is not None:
            places = max(places, formats.scale(value))
    return min(places, formats.MAX_SCALE)


# ---------------------------------------------------------------- The layer of a reading


def _typed(rule, value, zone, notation=None):
    """``(n, d, w, m, s)`` of one cell under ``rule``: whole units (or seconds of an instant), ISO date, weekday,
    minute of the day and its state (``DOUBT`` … ``ORDER``; None when read plainly or empty)."""
    text = value.strip()
    kind = rule['kind']
    if not text or kind == 'text':
        return None, None, None, None, None
    if kind in ('number', 'money'):
        person = notation is not None or (rule['by'] == 'person' and rule['notation'] is not None)
        notation = notation or rule['notation']
        if notation is None:
            if isinstance(value, formats.NumberValue):
                notation = 'de'
            else:
                found = formats.amount(text) if kind == 'money' else None
                readings = found[1] if found else formats.numbers(text)
                if formats.ambiguous(readings):
                    return None, None, None, None, UNDECIDED
                notation = 'de'
        reading = formats.Reading(
            'geld' if kind == 'money' else 'zahl',
            notation=notation,
            currency=rule.get('currency') or '',
            scale=rule['scale'],
            plain=rule.get('plain', False) or rule.get('currency') is None,
        )
        number, _, _, _, doubt = formats.typed(reading, value)
        if number is not None:  # the person's choice of the notation leaves no doubt
            return number, None, None, None, DOUBT if doubt and not person else None
        if kind == 'money':
            if isinstance(value, formats.NumberValue):
                return (
                    None,
                    None,
                    None,
                    None,
                    CURRENCY if value.currency and value.currency != rule['currency'] else UNREADABLE,
                )
            found = formats.amount(text)
            if found and rule['currency'] and found[0] != rule['currency']:
                return None, None, None, None, CURRENCY
            if found and rule['currency'] is None:
                return None, None, None, None, CURRENCY
            readings = found[1] if found else formats.numbers(text)
            if notation in readings and formats.scale(readings[notation]) > 2:
                return None, None, None, None, CENTS
        return None, None, None, None, UNREADABLE
    if kind == 'date':
        found = formats.dates(text)
        for order in ('iso', 'de', rule['order']):
            if order in found:
                day, at = found[order]
                return None, day.isoformat(), day.isoweekday(), at, None
        if 'dmy' in found and 'mdy' in found and rule['order'] is None:
            return None, None, None, None, ORDER
        return None, None, None, None, UNREADABLE
    if kind == 'time':
        at = formats.minute(text)
        return (None, None, None, at, None) if at is not None else (None, None, None, None, UNREADABLE)
    if kind == 'instant':
        seconds = formats.instant(text)
        if seconds is None:
            return None, None, None, None, UNREADABLE
        if zone is None:
            return seconds, None, None, None, None
        local = datetime.fromtimestamp(seconds, ZoneInfo(zone))
        return seconds, local.date().isoformat(), local.isoweekday(), local.hour * 60 + local.minute, None
    if kind == 'duration':
        found = re.fullmatch(r'(\d{1,4}):(\d{2})(?::(\d{2}))?', text)
        if found is None or int(found[2]) > 59 or (found[3] and int(found[3]) > 59):
            return None, None, None, None, UNREADABLE
        return int(found[1]) * 3600 + int(found[2]) * 60 + int(found[3] or 0), None, None, None, None
    return None, None, None, None, UNREADABLE


def _layer_columns(rule):
    col = rule['col']
    return f'n{col} INTEGER, d{col} TEXT, w{col} INTEGER, m{col} INTEGER, s{col} INTEGER'


def _directory(connection):
    connection.execute(
        # AUTOINCREMENT: a number once given never comes back, so ``l<n>`` never means another reading
        'CREATE TABLE IF NOT EXISTS layers (n INTEGER PRIMARY KEY AUTOINCREMENT, reading TEXT NOT NULL UNIQUE, '
        'built_at INTEGER NOT NULL, used_at INTEGER NOT NULL, facts TEXT NOT NULL)'
    )
    connection.execute(
        'CREATE TABLE IF NOT EXISTS proposals (plan TEXT PRIMARY KEY, body TEXT NOT NULL, info TEXT NOT NULL)'
    )


def stored_layer(connection, identity):
    """``(n, facts)`` of the layer of reading ``identity`` in this prepared file, or None."""
    try:
        found = connection.execute('SELECT n, facts FROM layers WHERE reading = ?', (identity,)).fetchone()
    except Exception as error:
        if 'no such table' in str(error):
            return None
        raise
    if found is None or found[1] == '{}':
        return None
    n = int(found[0])
    if (
        connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (f'l{n}',)).fetchone()
        is None
    ):
        return None  # its table went without its entry: built anew
    return n, json.loads(found[1])


def used_at(connection, n):
    found = connection.execute('SELECT used_at FROM layers WHERE n = ?', (n,)).fetchone()
    return found[0] if found else None


def stored_proposal(connection, plan_key):
    try:
        found = connection.execute('SELECT body, info FROM proposals WHERE plan = ?', (plan_key,)).fetchone()
    except Exception as error:
        if 'no such table' in str(error):
            return None
        raise
    return None if found is None else (json.loads(found[0]), json.loads(found[1]))


def keep_proposal(connection, plan_key, body, info):
    _directory(connection)
    connection.execute(
        'INSERT OR REPLACE INTO proposals VALUES (?, ?, ?)', (plan_key, canonical(body), json.dumps(info))
    )


def touch(connection, n, now):
    connection.execute('UPDATE layers SET used_at = ? WHERE n = ?', (now, n))


def build(connection, meta, body, now, check):
    """Make the layer of ``body`` (``l<n>``) in the prepared file open in ``connection`` (writable), with its facts;
    returns ``(n, facts)``. At most ``MAX_LAYERS`` stay: the one unused longest goes. ``check()`` raises to stop."""
    checked(body)
    fits(body, meta)
    identity = reading_id(body)
    connection.create_function('myai_casefold', 1, _casefold, deterministic=True)
    if not connection.in_transaction:
        connection.execute('BEGIN IMMEDIATE')  # everything below, tables made and dropped too, or nothing
    _directory(connection)
    found = stored_layer(connection, identity)
    if found is not None:
        touch(connection, found[0], now)
        return found
    for (n,) in connection.execute('SELECT n FROM layers WHERE reading = ?', (identity,)).fetchall():
        connection.execute(f'DROP TABLE IF EXISTS l{int(n)}')  # an entry left without its whole layer
        connection.execute('DELETE FROM layers WHERE n = ?', (n,))
    held = connection.execute('SELECT n FROM layers ORDER BY used_at, n').fetchall()
    for (n,) in held[: max(0, len(held) - MAX_LAYERS + 1)]:
        connection.execute(f'DROP TABLE IF EXISTS l{int(n)}')
        connection.execute('DELETE FROM layers WHERE n = ?', (n,))
    n = int(
        connection.execute(
            "INSERT INTO layers (reading, built_at, used_at, facts) VALUES (?, ?, ?, '{}') RETURNING n",
            (identity, now, now),
        ).fetchone()[0]
    )
    connection.execute(f'DROP TABLE IF EXISTS l{n}')
    typed = [rule for rule in body['columns'] if rule['kind'] != 'text']
    extra = ''.join(f', {_layer_columns(rule)}' for rule in typed)
    connection.execute(f'CREATE TABLE l{n} (pos INTEGER PRIMARY KEY, k TEXT, why TEXT, b INTEGER, u INTEGER{extra})')
    connection.execute('DROP TABLE IF EXISTS temp.found')
    connection.execute(
        'CREATE TEMP TABLE found (p INTEGER, t TEXT, x TEXT, a, b, c, d, s INTEGER, PRIMARY KEY (p, t, x)) '
        'WITHOUT ROWID'
    )
    zone = body['zone']
    batch, looked = [], 0
    for rule in typed:
        col = rule['col']
        for text, kept in connection.execute('SELECT t, x FROM vals WHERE p = ?', (col - 1,)).fetchall():
            number, day, weekday, at, state = _typed(rule, _cell(text, kept), zone)
            batch.append((col, text, kept, number, day, weekday, at, state))
            looked += 1
            if len(batch) >= 1000:
                connection.executemany('INSERT INTO temp.found VALUES (?, ?, ?, ?, ?, ?, ?, ?)', batch)
                batch.clear()
            if looked % 20_000 == 0:
                check()
    connection.executemany('INSERT INTO temp.found VALUES (?, ?, ?, ?, ?, ?, ?, ?)', batch)
    batch = None
    fields, values, joins = ['pos'], ['r.pos'], []
    for rule in typed:
        col, position = rule['col'], rule['col'] - 1
        fields += [f'n{col}', f'd{col}', f'w{col}', f'm{col}', f's{col}']
        values += [
            f'f{col}.a',
            f'f{col}.b',
            f'f{col}.c',
            f'f{col}.d',
            f"coalesce(f{col}.s, CASE WHEN f{col}.p IS NULL AND trim(coalesce(r.t{position}, '')) <> '' "
            f'THEN {UNREADABLE} END)',  # a long text is no value of any kind
        ]
        joins.append(
            f'LEFT JOIN temp.found AS f{col} ON f{col}.p = {col} AND f{col}.t = r.t{position} '
            f"AND f{col}.x = coalesce(r.x{position}, '{TEXT}')"
        )
    connection.execute(
        f'INSERT INTO l{n} ({", ".join(fields)}) SELECT {", ".join(values)} FROM rows AS r {" ".join(joins)}'
    )
    check()
    connection.execute('DROP TABLE temp.found')
    for item in body['cells']:
        rule = _rule(body, item['col'])
        if rule['kind'] not in ('number', 'money'):
            continue
        found = connection.execute(
            f'SELECT pos, t{item["col"] - 1}, x{item["col"] - 1} FROM rows WHERE line = ?', (item['line'],)
        ).fetchone()
        if found is None:
            continue
        number, _, _, _, state = _typed(rule, _cell(found[1] or '', found[2]), zone, item['notation'])
        col = item['col']
        connection.execute(
            f'UPDATE l{n} SET n{col} = ?, s{col} = ? WHERE pos = ?',
            (number, state, found[0]),
        )
    kind, why, params = _kinds(body, n)
    connection.execute(f'UPDATE l{n} SET k = {kind}, why = {why} FROM rows AS r WHERE r.pos = l{n}.pos', params)
    check()
    _sums(connection, body, n)
    facts = _facts(connection, body, n)
    connection.execute('UPDATE layers SET facts = ? WHERE n = ?', (json.dumps(facts, ensure_ascii=False), n))
    return n, facts


# What the words of a row say (feature W of ``classify``), weakest first.
NO_WORD, FREQUENT_WEAK, WEAK, STRONG = 0, 1, 2, 3


def classify(words, receipt, block):
    """How one row with an amount is taken (rule 7): ``'data'`` (a booking, added up), ``'check'`` (a check row,
    compared silently, never added) or ``'ask'`` (one of the rows asked about together).

    ``words`` (W): a cell of the row consists of sum words alone, besides filler words, numbers and words of the
    row's other cells: ``STRONG`` (Summe, Gesamt …), ``WEAK`` (only weak ones: Netto, Brutto, Umsatz, Total,
    Ergebnis, Zusammen, Saldo), ``FREQUENT_WEAK`` (a weak one standing in many rows of its column) or ``NO_WORD``.
    ``receipt`` (K): a receipt cell of the row is filled. ``block`` (B): the most rows of a block before the row whose
    sum is the row's amount, 0 for none (blocks: ``_sum_rows``).

    ============== ======= ============ =========
    W              K       B (rows)     the row
    ============== ======= ============ =========
    STRONG         no      ≥ 1          check
    WEAK           no      ≥ 2          check
    WEAK           no      1 (B1)       ask
    STRONG, WEAK   yes     ≥ 1          ask
    STRONG, WEAK   any     0            ask
    FREQUENT_WEAK  any     any          ask
    NO_WORD        any     ≥ 2          ask
    NO_WORD        any     0 or 1       data
    ============== ======= ============ =========
    """
    if words == NO_WORD:
        return 'ask' if block >= 2 else 'data'
    if words == FREQUENT_WEAK or receipt or block < (1 if words == STRONG else 2):
        return 'ask'
    return 'check'


def rows_key(lines):
    """The short name of a set of rows (``checks.sums``, ``facts.asked.rows``): it changes when the set does."""
    return hashlib.sha256(','.join(str(int(line)) for line in sorted(lines)).encode()).hexdigest()[:16]


def _text_columns(connection, body):
    """Columns read as text: those of a text rule and those without a rule (read as text, never typed)."""
    width = connection.execute('SELECT count(*) FROM columns').fetchone()[0]
    typed = {rule['col'] for rule in body['columns'] if rule['kind'] != 'text'}
    return [col for col in range(1, width + 1) if col not in typed]


def _sums(connection, body, n):
    """Check rows and rows asked about sums (module text, rule 7; ``classify``). Every check row keeps the sum it is
    checked against (``b``) and whether an open row lies in it (``u``); an asked row keeps the sum it was compared
    with. A stored answer (``checks.sums``) holds only for the set of rows it answered (``rows_key``); then the rows
    are looked at once more with it, so that a set changed by it is asked anew."""
    measure = body['roles'].get(body['measure']) if body['measure'] else None
    rule = _rule(body, measure) if measure else None
    if rule is None or rule['kind'] not in ('number', 'money'):
        return
    setup = _SumSetup(connection, body, n, measure)
    answers = {item['rows']: item['answer'] for item in body['checks']['sums']}
    forced = {}
    for _ in range(len(answers) + 1):
        changes, asked = _sum_rows(connection, setup, forced)
        key = rows_key(asked) if asked else None
        if key not in answers:
            break
        forced.update(dict.fromkeys(asked, answers[key]))
    connection.executemany(
        f'UPDATE l{int(n)} SET k = coalesce(?, k), why = CASE WHEN ? IS NULL THEN why ELSE ? END, b = ?, u = ? '
        'WHERE pos = ?',
        [(kind, kind, why, b, u, pos) for kind, why, b, u, pos in changes],
    )


class _SumSetup:
    """What ``_sum_rows`` reads per row and how: the query, columns of amounts (the measure first, then other roles of
    money and amounts without a role), the day, the columns that may hold sum words (texts, receipt, date) and the sum
    words found in each, the receipt columns and the columns of texts whose runs begin blocks."""

    def __init__(self, connection, body, n, measure):
        roles = body['roles']
        owner = {col: name for name, col in roles.items()}
        amounts = [measure] + [
            rule['col'] for rule in body['columns']
            if rule['col'] != measure and rule['kind'] in ('number', 'money')
            and (rule['col'] not in owner or rule['kind'] == 'money')
        ]  # fmt: skip
        day = next((roles[name] for name in roles if _rule(body, roles[name])['kind'] in ('date', 'instant')), None)
        texts = _text_columns(connection, body)
        # A sum word may also stand where a date or a receipt would be („Gesamt“ in the column of dates).
        worded = texts + [roles[name] for name in {*body['key'], *body['required']} if roles[name] not in texts]
        self.receipts = [index for index, col in enumerate(worded) if owner.get(col) in body['required']
                         and _rule(body, col)['kind'] not in ('date', 'time', 'instant')]  # fmt: skip
        self.categories = range(len(texts))  # ``texts`` come first in ``worded``
        self.width = len(amounts)
        checks = body['checks']
        words = SumWords(checks['words'], checks['fill'], checks['weak'])
        count = connection.execute(f"SELECT count(*) FROM l{int(n)} WHERE k IN ('data', 'open')").fetchone()[0]
        often = max(3, count // 20)  # more rows than this with one value: a usual value of its column
        self.found_at, hot = [], set()
        for col in worded:  # each different text looked at once
            found = {}
            for text, times in connection.execute('SELECT t, sum(n) FROM vals WHERE p = ? GROUP BY t', (col - 1,)):
                seen = words.look(text)
                if seen is not None:
                    rest, weak = seen
                    found[text] = (rest, STRONG if not weak else FREQUENT_WEAK if times > often else WEAK)
                    hot.add(text)
            self.found_at.append(found)
        self.hot = hot
        self.named = {line for kind in EXCEPTIONS for line in body['lines'][kind]}
        self.day = day is not None
        self.query = (
            f'SELECT l.pos, r.line, l.k, l.why, {f"l.d{int(day)}" if day else "NULL"}'
            + ''.join(f', l.n{int(col)}' for col in amounts)
            + ''.join(f', r.t{col - 1}' for col in worded)
            + f" FROM l{int(n)} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.k IN ('data', 'open', 'check') "
            'ORDER BY l.pos'
        )
        # The run of a receipt's own value begins its block (``_sum_rows``: ``starts``), when it is a column of texts.
        self.own = [3 + at if at < len(texts) else None for at in self.receipts]

    def words(self, cells):
        """``(W, cells consisting of sum words)`` of one row (``classify``); words of the row's other cells (a branch
        name) count as filler."""
        level, alone = NO_WORD, set()
        for at, text in enumerate(cells):
            seen = self.found_at[at].get(text) if text else None
            if seen is None:
                continue
            rest, strength = seen
            if rest:
                others = {token for other, cell in enumerate(cells) if other != at for token in _tokens(cell or '')}
                if not all(token in others for token in rest):
                    continue
            alone.add(at)
            level = max(level, strength)
        return level, alone


_MODE = {'data': 'as read', 'check': 'check', 'ask': 'ask'}


def _with_next(rows):
    """Each row with the one after it (None after the last): whether a row's receipt ends with it."""
    held = next(rows, None)
    for row in rows:
        yield held, row
        held = row
    if held is not None:
        yield held, None


def _sum_rows(connection, setup, forced):
    """One pass over the rows with an amount, in file order: ``(changes, lines asked)``. ``forced``: line → the answer a
    stored set of rows gave it (data or check).

    A row's block ends right before it and begins at the start of the file, after the last check or asked row, at
    the start of the same day, or at the start of the same value in a column of texts (each without a break; a row
    with no value there, or with sum words there, belongs to the run before it). A block adds up the bookings in it
    and, where open or asked rows lie in it, also with their amounts (an asked row may be a booking). Check rows and
    asked rows are never added up. A row with a receipt has one block only: its own receipt, and only where the
    receipt ends with this row (the next row names another receipt or there is none)."""
    width, day, hot, named = setup.width, setup.day, setup.hot, setup.named
    receipts, categories, own_starts = setup.receipts, setup.categories, setup.own
    added, opened = [0] * width, [0] * width
    count = open_count = unread = 0  # bookings, open and asked rows, open rows not asked
    seen_count, seen_open, seen_unread = [], [], []  # per row: how many before it
    seen_added, seen_opened = [[] for _ in range(width)], [[] for _ in range(width)]  # and their sums per column
    # Where the blocks of the next row begin: the start, after the last check or asked row, the day, each column.
    starts = [0, 0, 0] + [0] * len(categories)
    this_day = None
    current = [None] * len(categories)
    changes, asked = [], []
    for index, (row, following) in enumerate(_with_next(connection.execute(setup.query))):
        pos, line, kind, why, own_day = row[:5]
        amounts = row[5 : 5 + width]
        cells = row[5 + width :]
        seen_count.append(count)
        seen_open.append(open_count)
        seen_unread.append(unread)
        for at in range(width):
            seen_added[at].append(added[at])
            seen_opened[at].append(opened[at])
        words, alone = setup.words(cells) if hot and not hot.isdisjoint(cells) else (NO_WORD, ())
        if day and own_day is not None and own_day != this_day:
            this_day, starts[2] = own_day, index
        for at in categories:  # a new value begins a run here (its block before this row is empty)
            text = cells[at]
            if text and text != current[at] and at not in alone and not text.isspace():
                current[at], starts[3 + at] = text, index
        answer = forced.get(line) if forced else None
        if kind == 'check' or answer == 'check':
            mode = 'check'
        elif answer == 'data':
            mode = 'booking'
        elif line in named or amounts[0] is None or (kind == 'open' and not (why or '').startswith('required:')):
            mode = 'as read'
        else:
            mode = 'look'
        best, against, unsure = 0, None, 0
        receipt, blocks = False, starts
        if mode == 'look':
            # A row with a receipt may only be the sum of its own receipt, and only where that receipt ends with it.
            for index_of, at in enumerate(receipts):
                text = cells[at]
                if text and at not in alone and not text.isspace():
                    receipt = True
                    own = own_starts[index_of]
                    after_it = following[5 + width + at] if following is not None else None
                    ends = after_it is None or after_it.strip() != text.strip()
                    blocks = (starts[own],) if own is not None and ends else ()
        if mode == 'check' or mode == 'look':
            for at in range(width):
                value = amounts[at]
                if value is None or (value == 0 and words == NO_WORD):
                    continue
                before, wanted = seen_added[at], added[at] - value  # a block fits where the sum before it is this
                for start in blocks:
                    if before[start] == wanted and count - seen_count[start] > best:
                        best, unsure = count - seen_count[start], unread - seen_unread[start]
                        against = added[0] - seen_added[0][start]
                if open_count:  # with the amounts of open and asked rows in it
                    before_open, wanted = seen_opened[at], wanted + opened[at]
                    for start in blocks:
                        rows_in = count - seen_count[start] + open_count - seen_open[start]
                        if open_count - seen_open[start] and before[start] + before_open[start] == wanted and \
                                rows_in > best:  # fmt: skip
                            best, unsure = rows_in, 1
                            against = added[0] + opened[0] - seen_added[0][start] - seen_opened[0][start]
            if mode == 'look':
                mode = _MODE[classify(words, receipt, best)]
        if mode == 'check' or mode == 'ask':
            if not best:  # compared with the bookings since the last check or asked row, else since the start
                since = count - seen_count[starts[1]]
                against = added[0] - seen_added[0][starts[1]] if since else added[0] if count else None
            why = None if mode == 'check' else 'off' if words in (STRONG, WEAK) and not best else 'sum'
            changes.append(('check' if mode == 'check' else 'open', why, against, 1 if best and unsure else 0, pos))
            starts[1] = index + 1
            if mode == 'ask':
                asked.append(line)
                open_count += 1
                for at in range(width):
                    opened[at] += amounts[at] or 0
            continue
        if mode == 'booking' and kind != 'data':
            changes.append(('data', None, None, None, pos))
        if mode == 'booking' or kind == 'data':
            count += 1
            for at in range(width):
                added[at] += amounts[at] or 0
        else:  # an open row: its amount, if any, counts only where it makes a block fit
            open_count += 1
            unread += 1
            for at in range(width):
                opened[at] += amounts[at] or 0
    return changes, asked


def _missing_sql():
    return ', '.join("'" + word.replace("'", "''") + "'" for word in sorted(formats.MISSING))


def _void_sql(roles, voids, amount):
    """The status cell is one of the words of ``voids`` and the row's ``amount`` (an SQL column) is above 0: a row with a
    minus amount is a booking (a cancellation booked against the order), never an order taken off. The words go in as
    parameters (one ``?`` each)."""
    col = int(roles[voids['role']])
    return _status_sql(col, voids['words']) + f' AND {amount} > 0'


def _status_sql(col, words):
    """The status cell is one of ``words`` (case folded in Python: SQLite's ``lower`` knows only ASCII, never Ü)."""
    return f"myai_casefold(trim(coalesce(r.t{col - 1}, ''))) IN ({', '.join('?' for _ in words)})"


def _casefold(text):
    return None if text is None else str(text).casefold()


def _kinds(body, n):
    """The SQL of a row's kind and reason (rules 1–7 above), columns as checked whole numbers, texts as parameters."""
    roles, first, header = body['roles'], int(body['first']), body['header']
    kind = [f"CASE WHEN r.line < {first} THEN (CASE WHEN r.line = {int(header or -1)} THEN 'header' ELSE 'above' END)"]
    why = ['CASE WHEN r.line < ? THEN NULL']
    kind_params, why_params = [], [first]
    for name in EXCEPTIONS:
        lines = body['lines'][name]
        if lines:
            listed = ','.join(str(int(line)) for line in lines)
            kind.append(f"WHEN r.line IN ({listed}) THEN '{name}'")
            why.append(f'WHEN r.line IN ({listed}) THEN NULL')
    measure = roles.get(body['measure']) if body['measure'] else None
    if measure is not None:
        m = int(measure)
        rule = _rule(body, m)
        none = f"(trim(coalesce(r.t{m - 1}, '')) = '' OR lower(trim(r.t{m - 1})) IN ({_missing_sql()}))"
        kind.append(f"WHEN {none} THEN 'note'")
        why.append(f'WHEN {none} THEN NULL')
        if rule['kind'] != 'text':
            kind.append(f"WHEN l{n}.s{m} >= {UNDECIDED} THEN 'open'")
            why.append(
                f"WHEN l{n}.s{m} >= {UNDECIDED} THEN (CASE l{n}.s{m} "
                + ' '.join(f"WHEN {state} THEN '{reason}'" for state, reason in _WHY.items())
                + " ELSE 'amount' END)"
            )
        voids = body['voids']
        if voids is not None and voids['answer'] != 'data':
            asked = "'open'" if voids['answer'] is None else "'skip'"
            cond = _void_sql(roles, voids, f'l{n}.n{m}')
            kind.append(f'WHEN {cond} THEN {asked}')
            why.append(f"WHEN {cond} THEN 'void'")
            kind_params += list(voids['words'])
            why_params += list(voids['words'])
    for name in body['required']:
        col = int(roles[name])
        kind.append(f"WHEN trim(coalesce(r.t{col - 1}, '')) = '' THEN 'open'")
        why.append(f"WHEN trim(coalesce(r.t{col - 1}, '')) = '' THEN ?")
        why_params.append(f'required:{name}')
    kind.append("ELSE 'data' END")
    why.append('ELSE NULL END')
    return ' '.join(kind), ' '.join(why), kind_params + why_params


# ---------------------------------------------------------------- The check of a reading


def _facts(connection, body, n):
    """What the layer says: counts per kind and reason, sums, check rows, key, coverage and what is still open."""
    layer = f'l{n}'
    roles = body['roles']
    kinds = dict.fromkeys(ROW_KINDS, 0)
    for kind, count in connection.execute(f'SELECT k, count(*) FROM {layer} GROUP BY k'):
        kinds[kind] = count
    reasons = {
        why: count
        for why, count in connection.execute(
            f"SELECT why, count(*) FROM {layer} WHERE k = 'open' GROUP BY why ORDER BY why"
        )
    }
    facts = {'rows': sum(kinds.values()), 'kinds': kinds, 'open': reasons}
    measure = roles.get(body['measure']) if body['measure'] else None
    m_rule = _rule(body, measure) if measure else None
    typed_measure = m_rule is not None and m_rule['kind'] in ('number', 'money')
    facts['sum'] = None
    if typed_measure:
        facts['sum'] = connection.execute(f"SELECT sum(n{measure}) FROM {layer} WHERE k = 'data'").fetchone()[0] or 0
    # Orders that say they were refunded or cancelled (``voids``): how many and how much, counted or not.
    facts['voids'] = None
    voids = body['voids']
    if voids is not None and typed_measure:
        found = connection.execute(
            f"SELECT count(*), sum(l.n{measure}) FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos "
            f"WHERE l.k IN ('open', 'skip', 'data') AND {_void_sql(roles, voids, f'l.n{measure}')}",
            voids['words'],
        ).fetchone()
        partial = 0
        if voids['partial']:
            col = int(roles[voids['role']])
            partial = connection.execute(
                f"SELECT count(*) FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos "
                f"WHERE l.k IN ('open', 'skip', 'data') AND l.n{measure} > 0 AND {_status_sql(col, voids['partial'])}",
                voids['partial'],
            ).fetchone()[0]
        facts['voids'] = {'rows': found[0], 'sum': found[1] or 0, 'partial': partial}
    # Check rows: never added up, checked against the block they were found by (``_sums``: ``b``, ``u``).
    checks = []
    if typed_measure:
        texts = _text_columns(connection, body)
        texts += [roles[name] for name in {*body['key'], *body['required']} if roles[name] not in texts]
        fields = ''.join(f', r.t{col - 1}' for col in texts)
        for line, soll, ist, unsure, *cells in connection.execute(
            f"SELECT r.line, l.n{measure}, l.b, l.u{fields} FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos "
            f"WHERE l.k = 'check' ORDER BY l.pos LIMIT {MAX_LINES}"
        ):
            filled = [str(text).strip() for text in cells if text and str(text).strip()]
            label = next(
                (text for text in filled if sum_word(text, body['checks']['words'])), filled[0] if filled else ''
            )
            status = 'unknown' if soll is None or ist is None or unsure else 'ok' if soll == ist else 'off'
            checks.append({
                'line': line, 'label': label[:MAX_HEADING], 'soll': soll, 'ist': ist, 'status': status,
            })  # fmt: skip
    facts['checks'] = checks
    # The key: how many receipts the data rows name, or None without a sure key.
    key = body['key']
    if key:
        group = ', '.join(f"trim(coalesce(r.t{roles[name] - 1}, ''))" for name in key)
        facts['keys'] = connection.execute(
            f"SELECT count(*) FROM (SELECT 1 FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos "
            f"WHERE l.k = 'data' GROUP BY {group})"
        ).fetchone()[0]
    else:
        facts['keys'] = None
    # Coverage of the date: first and last day, days with data, gaps the file names itself (rows without amount).
    facts['coverage'] = None
    dated = [rule for rule in body['columns'] if rule['kind'] in ('date', 'instant')]
    day_col = next((roles[name] for name in roles if _rule(body, roles[name])['kind'] in ('date', 'instant')), None)
    if day_col is None and dated:
        day_col = dated[0]['col']
    if day_col is not None:
        low, high = connection.execute(
            f"SELECT min(d{day_col}), max(d{day_col}) FROM {layer} WHERE k IN ('data', 'note') "
            f'AND d{day_col} IS NOT NULL'
        ).fetchone()
        days = connection.execute(
            f"SELECT count(DISTINCT d{day_col}) FROM {layer} WHERE k = 'data' AND d{day_col} IS NOT NULL"
        ).fetchone()[0]
        role_cols = set(roles.values())
        texts = [
            rule['col'] for rule in body['columns'] if rule['kind'] == 'text' and rule['col'] not in
            {roles[name] for name in body['key']}
        ]  # fmt: skip
        width = connection.execute('SELECT count(*) FROM columns').fetchone()[0]
        texts += [col for col in range(1, width + 1) if col not in role_cols and col not in texts]
        fields = ', '.join(f'r.t{col - 1}' for col in texts) or 'NULL'
        gaps = []
        for line, day, *cells in connection.execute(
            f"SELECT r.line, l.d{day_col}, {fields} FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos "
            f"WHERE l.k = 'note' AND l.d{day_col} IS NOT NULL ORDER BY l.pos LIMIT 20"
        ):
            words = [str(text).strip() for text in cells if text and str(text).strip()]
            gaps.append({'line': line, 'day': day, 'text': max(words, key=len)[:MAX_HEADING] if words else ''})
        facts['coverage'] = {'from': low, 'to': high, 'days': days, 'gaps': gaps, 'col': day_col}
    # Per read column: how many cells were read, in doubt, undecided or unreadable; numbers with their range.
    columns = []
    for rule in body['columns']:
        col = rule['col']
        entry = {'col': col}
        if rule['kind'] != 'text':
            value = f'n{col}' if rule['kind'] in ('number', 'money', 'instant', 'duration') else (
                f'd{col}' if rule['kind'] == 'date' else f'm{col}'
            )  # fmt: skip
            read, doubt, undecided, unreadable = connection.execute(
                f'SELECT count({value}), count(CASE WHEN s{col} = {DOUBT} THEN 1 END), '
                f'count(CASE WHEN s{col} = {UNDECIDED} THEN 1 END), '
                f'count(CASE WHEN s{col} >= {CURRENCY} THEN 1 END) FROM {layer} '
                "WHERE k NOT IN ('above', 'header')"
            ).fetchone()
            entry.update(read=read, doubt=doubt, undecided=undecided, unreadable=unreadable)
            if rule['kind'] in ('number', 'money'):
                low, high, total = connection.execute(
                    f"SELECT min(n{col}), max(n{col}), sum(n{col}) FROM {layer} WHERE k = 'data'"
                ).fetchone()
                entry.update(low=low, high=high, total=total)
            if undecided or (rule['kind'] == 'date' and connection.execute(
                f'SELECT 1 FROM {layer} WHERE s{col} = {ORDER} LIMIT 1'
            ).fetchone()):  # fmt: skip
                state = UNDECIDED if undecided else ORDER
                example = connection.execute(
                    f'SELECT r.t{col - 1} FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.s{col} = {state} '
                    'ORDER BY l.pos LIMIT 1'
                ).fetchone()
                entry['example'] = (example[0] or '').strip()[:40] if example else ''
                if state == UNDECIDED:
                    entry['sums'] = _both_sums(connection, body, col)
                else:
                    entry['order'] = True
            if doubt and rule['kind'] in ('number', 'money'):
                example = connection.execute(
                    f'SELECT r.t{col - 1} FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.s{col} = {DOUBT} '
                    'ORDER BY l.pos LIMIT 1'
                ).fetchone()
                entry['doubt_example'] = (example[0] or '').strip()[:40] if example else ''
        columns.append(entry)
    facts['columns'] = columns
    # Single rows that need an answer: amounts without whole cents, amounts without the required texts.
    facts['rows_open'] = []
    if measure is not None:
        for line, text, why, value in connection.execute(
            f"SELECT r.line, r.t{measure - 1}, l.why, {f'l.n{measure}' if typed_measure else 'NULL'} FROM {layer} AS l "
            f"JOIN rows AS r ON r.pos = l.pos WHERE l.k = 'open' AND coalesce(l.why, '') NOT IN ('sum', 'off') "
            'ORDER BY l.pos LIMIT 5'
        ):
            facts['rows_open'].append({'line': line, 'text': (text or '').strip()[:40], 'why': why, 'value': value})
    # The rows asked about sums, all together: how many, the name of their set (``rows_key``) and the first.
    facts['asked'] = {'count': 0, 'rows': None, 'first': None}
    if typed_measure:
        lines = [line for (line,) in connection.execute(
            f"SELECT r.line FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.k = 'open' "
            "AND l.why IN ('sum', 'off') ORDER BY l.pos"
        )]  # fmt: skip
        if lines:
            line, value, why, ist = connection.execute(
                f'SELECT r.line, l.n{measure}, l.why, l.b FROM {layer} AS l JOIN rows AS r ON r.pos = l.pos '
                'WHERE r.line = ?',
                (lines[0],),
            ).fetchone()
            first = {'line': line, 'value': value, 'why': why, 'ist': ist}
            facts['asked'] = {'count': len(lines), 'rows': rows_key(lines), 'first': first}
    facts['zone_needed'] = body['zone'] is None and any(rule['kind'] == 'instant' for rule in body['columns'])
    return facts


def _both_sums(connection, body, col):
    """The column's sum read the German and the English way (``1.234`` = 1234 or 1,234), as exact decimal texts."""
    rule = _rule(body, col)
    sums = {'de': Decimal(0), 'en': Decimal(0)}
    first = int(body['first'])
    minus = {}
    for (text,) in connection.execute(f'SELECT t{col - 1} FROM rows WHERE line < ?', (first,)):
        if text:
            minus[text] = minus.get(text, 0) + 1
    for text, kept, times in connection.execute('SELECT t, x, n FROM vals WHERE p = ?', (col - 1,)):
        times -= minus.get(text, 0)
        if times <= 0:
            continue
        if kept != TEXT:
            number = formats.excel_number(text)
            if number is not None:
                for notation in sums:
                    sums[notation] += number * times
            continue
        found = formats.amount(text) if rule['kind'] == 'money' else None
        readings = found[1] if found else formats.numbers(text)
        for notation in sums:
            value = readings.get(notation)
            if value is not None:
                sums[notation] += value * times
    return {notation: format(value.normalize(), 'f') for notation, value in sums.items()}


# ---------------------------------------------------------------- Rows of a layer


def rows(connection, body, n, where, args, chars=None, limit=None):
    """Rows of the prepared table with their kind and the values of the layer ``n``: ``[{'pos', 'line', 'cells',
    'cut', 'units', 'kind', 'why', 'values': {col: (n, d, w, m, s)}}]``, at most ``limit``."""
    width = int(connection.execute('SELECT count(*) FROM columns').fetchone()[0])
    typed = [rule['col'] for rule in body['columns'] if rule['kind'] != 'text']
    fields = []
    for position in range(width):
        if chars is None:
            fields += [f'r.t{position}', '0']
        else:
            fields += [f'substr(r.t{position}, 1, {int(chars)})', f'length(r.t{position}) > {int(chars)}']
        fields.append(f'r.x{position}')
    for col in typed:
        fields += [f'l.n{col}', f'l.d{col}', f'l.w{col}', f'l.m{col}', f'l.s{col}']
    found = connection.execute(
        f'SELECT r.pos, r.line, l.k, l.why, {", ".join(fields)} FROM rows AS r JOIN l{int(n)} AS l ON l.pos = r.pos '
        f'WHERE {where} ORDER BY r.pos' + ('' if limit is None else f' LIMIT {int(limit)}'),
        args,
    ).fetchall()
    result = []
    for pos, line, kind, why, *values in found:
        cells, cut, units = [], [], []
        for position in range(width):
            text, longer, unit = values[3 * position : 3 * position + 3]
            cells.append(text or '')
            units.append(unit)
            if longer:
                cut.append(position)
        rest = values[3 * width :]
        typed_values = {col: tuple(rest[5 * index : 5 * index + 5]) for index, col in enumerate(typed)}
        result.append({
            'pos': pos, 'line': line, 'cells': cells, 'cut': cut, 'units': units, 'kind': kind, 'why': why,
            'values': typed_values,
        })  # fmt: skip
    return result
