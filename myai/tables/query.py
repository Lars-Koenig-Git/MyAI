"""Which rows of a table, in which order (14b): the selection (Auswahl), the order and windows from an anchor.

The selection is a small JSON object like a reading (``checked``): canonical (sorted keys, no spaces), at most
``MAX_BYTES``, its id the SHA-256 of that form. It names columns only by ``col`` (the original column of the
reading), never by a heading, a place on a screen or an access key. Version 1 holds the kinds of rows shown
(``zeilen``, ``reading.ROW_KINDS``; only bookings when it is missing), up to ``MAX_FILTERS`` filters that all hold
at once (``filter``, 14c) and up to two groupings (``gruppen``). A selection without filters and groups has the same
form and id as in 14b.

A filter is ``{'col', 'teil', 'op', …}``: the part of the column it looks at (``FILTER_PARTS``, which parts fit a
kind of column: ``PARTS_OF``) and one of the fixed operations ``OPS_OF``: ``eins`` (one of ``texte`` or ``zahlen``),
``bereich`` (``von``/``bis`` in whole units or minutes, ``tag_von``/``tag_bis`` as days; always from inclusive to
exclusive, „vor 12 Uhr“ is ``bis: 720``), ``enthaelt`` (``text``, or any of ``texte``; case does not matter), ``leer`` and ``gefuellt``
(the cell in the file). Days, weekdays and minutes come from the layer (local time of the source), never from the
device. A cell without a value of the part never meets a filter on it; ``overview`` counts such rows (``ohne_wert``)
instead of dropping them silently. Text is compared exactly („0012“ is not „12“), trimmed at both ends.

``overview`` counts and sums a selection, ``groups`` its groups (key, count, sum, receipts, days). Sums are of the
measure over bookings only (rows of kind ``data``): check rows never stand in a sum. Receipts are counted only with
a sure key (``reading.facts['keys']``), otherwise they are None („Bons unbekannt“). A group without rows does not
exist: it is missing, never 0.

The order is no part of the selection: up to ``MAX_ORDER`` entries ``{'col', 'teil', 'ab'}`` (``ab`` true: largest,
newest or Z first), and after them always ``pos``, the order of the file. Empty cells stand last in both
directions; equal values keep the order of the file, and the same query gives the same rows every time, because
original, reading and layer never change.

Rows come in windows from an anchor, never from an offset: the anchor is a text made here (``_anchor``: the place
of a row, its sort values and its ``pos``), read back as a list of numbers and texts and used only as parameters.
``bei`` gives the window around one row with its place, ``ende`` the last window.

SQL is made from fixed pieces only: column names from checked whole numbers, comparisons from a fixed table, every
value a parameter. Texts are ordered by ``myai_order`` (registered on the connection: case and accents folded, so
„Äpfel“ stands beside „apfel“). Every query runs under an emergency brake (``MAX_SECONDS``).
"""

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
from datetime import date
import re
from time import monotonic
import unicodedata

from . import reading
from .prepare import TableError

V = 1
MAX_BYTES = 4096
MAX_FILTERS = 12
MAX_GROUPINGS = 2
MAX_VALUES = 50  # texts or numbers of one ``eins``
MAX_CONTAINS = 80  # characters of ``enthaelt``
MAX_TEXT = 255  # characters of one text of ``eins``
MAX_GROUPS = 400  # groups per answer; the rest is counted (``weitere``)
MAX_ORDER = 2
MAX_WINDOW = 200
MAX_ANCHOR = 2048
SORT_CHARS = 120  # a text is ordered by its first characters; the rest decides nothing (then ``pos`` does)
MAX_SECONDS = 5
STEPS = 100_000
PARTS = ('text', 'wert', 'tag', 'wochentag', 'minute')
FILTER_PARTS = PARTS
GROUP_PARTS = (*PARTS, 'monat', 'stunde')
_DAY = ('tag', 'wochentag', 'minute', 'monat', 'stunde')
# Which parts of a column of each kind a filter or a grouping may look at (a column without a rule is read as text).
PARTS_OF = {
    'text': ('text',),
    'number': ('wert',),
    'money': ('wert',),
    'duration': ('wert',),
    'date': _DAY,
    'instant': _DAY,
    'time': ('minute', 'stunde'),
}
OPS_OF = {
    'text': ('eins', 'enthaelt', 'leer', 'gefuellt'),
    'wert': ('eins', 'bereich', 'leer', 'gefuellt'),
    'tag': ('bereich', 'leer', 'gefuellt'),
    'wochentag': ('eins',),
    'minute': ('bereich', 'leer', 'gefuellt'),
}
_FIELDS = {
    ('text', 'eins'): {'texte'},
    ('text', 'enthaelt'): {'text', 'texte'},
    ('wert', 'eins'): {'zahlen'},
    ('wert', 'bereich'): {'von', 'bis'},
    ('tag', 'bereich'): {'tag_von', 'tag_bis'},
    ('wochentag', 'eins'): {'zahlen'},
    ('minute', 'bereich'): {'von', 'bis'},
}
_ISO_DAY = re.compile(r'\d{4}-\d{2}-\d{2}\Z')
# Which parts a column of each kind is ordered by (a column without a rule is read as text).
ORDER_PARTS = {
    'text': ('text',),
    'number': ('wert',),
    'money': ('wert',),
    'duration': ('wert',),
    'date': ('tag', 'wochentag', 'minute'),
    'instant': ('tag', 'wochentag', 'minute'),
    'time': ('minute',),
}
_SLOW = 'Das hat zu lange gedauert. Bitte die Auswahl enger fassen.'
_FORM = 'Diese Auswahl gibt es nicht.'
_UNCLEAR = 'Diese Spalte ist noch nicht eindeutig gelesen. Bitte zuerst die Frage dazu beantworten.'
_ZONE = 'Für diese Spalte fehlt noch die Ortszeit. Bitte zuerst die Frage dazu beantworten.'


def _refuse(message=_FORM, status=400):
    raise TableError(message, status)


# ---------------------------------------------------------------- The selection and the order


def checked(auswahl):
    """The selection in its canonical form: ``{'v': 1, 'zeilen': [kinds, sorted]}`` and, when there are any, the
    filters sorted by column and part and the groupings in their order; TableError (400) otherwise."""
    if type(auswahl) is not dict or not set(auswahl) <= {'v', 'zeilen', 'filter', 'gruppen'} or auswahl.get('v') != V:
        _refuse()
    if type(auswahl['v']) is not int:
        _refuse()
    kinds = auswahl.get('zeilen', ['data'])
    if (
        type(kinds) is not list
        or not kinds
        or not all(type(kind) is str and kind in reading.ROW_KINDS for kind in kinds)
        or len(set(kinds)) != len(kinds)
    ):
        _refuse()
    result = {'v': V, 'zeilen': sorted(kinds)}
    filters = auswahl.get('filter', [])
    if type(filters) is not list or len(filters) > MAX_FILTERS:
        _refuse()
    filters = sorted((_filter(item) for item in filters), key=lambda item: (item['col'], item['teil']))
    if len({(item['col'], item['teil']) for item in filters}) != len(filters):
        _refuse()
    if filters:
        result['filter'] = filters
    groupings = auswahl.get('gruppen', [])
    if type(groupings) is not list or len(groupings) > MAX_GROUPINGS:
        _refuse()
    found = []
    for item in groupings:
        if (
            type(item) is not dict
            or set(item) != {'col', 'teil'}
            or not _whole(item['col'], 1, 256)
            or item['teil'] not in GROUP_PARTS
            or {'col': item['col'], 'teil': item['teil']} in found
        ):
            _refuse()
        found.append({'col': item['col'], 'teil': item['teil']})
    if found:
        result['gruppen'] = found
    if len(canonical(result)) > MAX_BYTES:
        _refuse()
    return result


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _day(value):
    if type(value) is not str or not _ISO_DAY.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _filter(item):
    """One filter in its canonical form; TableError (400) for anything else."""
    if type(item) is not dict or not {'col', 'teil', 'op'} <= set(item):
        _refuse()
    col, part, op = item['col'], item['teil'], item['op']
    if not _whole(col, 1, 256) or part not in FILTER_PARTS or op not in OPS_OF[part]:
        _refuse()
    fields = _FIELDS.get((part, op), set())
    if not set(item) - {'col', 'teil', 'op'} <= fields:
        _refuse()
    result = {'col': col, 'op': op, 'teil': part}
    if fields == {'texte'}:
        texts = item.get('texte')
        if (
            type(texts) is not list
            or not 0 < len(texts) <= MAX_VALUES
            or not all(type(text) is str and 0 < len(text) <= MAX_TEXT and text == text.strip() for text in texts)
            or len(set(texts)) != len(texts)
        ):
            _refuse()
        result['texte'] = sorted(texts)
    elif fields == {'zahlen'}:
        numbers = item.get('zahlen')
        low, high = (1, 7) if part == 'wochentag' else (-(2**53) + 1, 2**53 - 1)
        if (
            type(numbers) is not list
            or not 0 < len(numbers) <= MAX_VALUES
            or not all(_whole(number, low, high) for number in numbers)
            or len(set(numbers)) != len(numbers)
        ):
            _refuse()
        result['zahlen'] = sorted(numbers)
    elif op == 'enthaelt':
        if ('text' in item) == ('texte' in item):  # one of the two, never both
            _refuse()
        if 'text' in item:
            text = item['text']
            if type(text) is not str or not 0 < len(text.strip()) <= MAX_CONTAINS:
                _refuse()
            result['text'] = text.strip()
        else:  # any of these words (a group of search terms): each already trimmed, once, case does not matter
            texts = item['texte']
            if (
                type(texts) is not list
                or not 0 < len(texts) <= MAX_VALUES
                or not all(
                    type(text) is str and 0 < len(text) <= MAX_CONTAINS and text == text.strip() for text in texts
                )
                or len({fold(text) for text in texts}) != len(texts)
            ):
                _refuse()
            result['texte'] = sorted(texts)
    elif fields:
        low_key, high_key = sorted(fields, key=lambda name: name.endswith('bis'))
        low, high = item.get(low_key), item.get(high_key)
        if low is None and high is None:
            _refuse()
        if part == 'tag':
            good = all(value is None or _day(value) for value in (low, high))
        else:
            limit = (0, 1440) if part == 'minute' else (-(2**53) + 1, 2**53 - 1)
            good = all(value is None or _whole(value, *limit) for value in (low, high))
        if not good or (low is not None and high is not None and not low < high):
            _refuse()
        result.update({key: value for key, value in ((low_key, low), (high_key, high)) if value is not None})
    return result


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def auswahl_id(auswahl):
    """The id of a selection: the SHA-256 of its canonical form, the same on every device."""
    return hashlib.sha256(canonical(checked(auswahl))).hexdigest()


def checked_order(ordnung):
    """The order in its canonical form: a list of ``{'ab', 'col', 'teil'}``, at most ``MAX_ORDER``, each column
    and part once; TableError (400) otherwise."""
    if type(ordnung) is not list or len(ordnung) > MAX_ORDER:
        _refuse()
    result, seen = [], set()
    for item in ordnung:
        if (
            type(item) is not dict
            or set(item) != {'col', 'teil', 'ab'}
            or type(item['col']) is not int
            or not 1 <= item['col'] <= reading.MAX_LINE
            or item['teil'] not in PARTS
            or type(item['ab']) is not bool
            or item['col'] in seen
        ):
            _refuse()
        seen.add(item['col'])
        result.append({'ab': item['ab'], 'col': item['col'], 'teil': item['teil']})
    return result


def _rule(body, col):
    return next((rule for rule in body['columns'] if rule['col'] == col), None)


def _readable(body, facts, col, part, width):
    """409 when a column's values are still unclear or an instant has no local time yet; 400 when the column does
    not exist."""
    if col > width:
        _refuse()
    rule = _rule(body, col)
    kind = rule['kind'] if rule else 'text'
    found = {entry['col']: entry for entry in facts.get('columns', [])}.get(col, {})
    if kind in ('number', 'money', 'date') and (found.get('undecided') or found.get('order')):
        _refuse(_UNCLEAR, 409)
    if kind == 'instant' and part not in ('tag', 'wert') and body['zone'] is None:
        _refuse(_ZONE, 409)
    return kind


def fits(ordnung, body, facts, width):
    """Whether the order fits this table under this reading: its columns exist, each part fits the column's kind,
    and nothing is ordered by values still unclear (409 with the reason, the question stays with the reading)."""
    for item in ordnung:
        col = item['col']
        if col > width:
            _refuse()
        rule = _rule(body, col)
        kind = rule['kind'] if rule else 'text'
        if item['teil'] not in ORDER_PARTS[kind]:
            _refuse()
        _readable(body, facts, col, item['teil'], width)  # an instant ordered by its day uses the moment itself


def fits_selection(auswahl, body, facts, width):
    """Whether the filters and groupings of a (checked) selection fit this table under this reading: each part fits
    the column's kind (400), nothing looks at values still unclear or at local times not yet chosen (409)."""
    for item in [*auswahl.get('filter', []), *auswahl.get('gruppen', [])]:
        rule = _rule(body, item['col'])
        kind = rule['kind'] if rule else 'text'
        if item['col'] > width or item['teil'] not in PARTS_OF[kind]:
            _refuse()
        _readable(body, facts, item['col'], 'minute' if kind == 'instant' else item['teil'], width)


# ---------------------------------------------------------------- SQL from fixed pieces


def order_key(text):
    """How a text is ordered: trimmed, case folded, accents and umlauts dropped (ä→a, ß→ss); None when empty."""
    if text is None:
        return None
    folded = text.strip().casefold()
    if not folded:
        return None
    if folded.isascii():
        return folded
    return ''.join(char for char in unicodedata.normalize('NFKD', folded) if not unicodedata.combining(char))


def register(connection):
    """The fixed functions the queries use, on a freshly opened connection; what a query sorts stays in memory,
    never in an unencrypted temporary file."""
    connection.execute('PRAGMA temp_store = MEMORY')
    connection.create_function('myai_order', 1, lru_cache(maxsize=65_536)(order_key), deterministic=True)
    connection.create_function('myai_fold', 1, lru_cache(maxsize=65_536)(fold), deterministic=True)


def fold(text):
    """How ``enthaelt`` compares: case folded (``Fenster`` finds „FENSTER“ and „fenster“)."""
    return None if text is None else text.casefold()


def _raw(col):
    return f"trim(coalesce(r.t{int(col) - 1}, ''))"


def value_of(body, col, part):
    """The SQL expression of one part of a column (``FILTER_PARTS``, ``GROUP_PARTS``), column as a checked number."""
    col = int(col)
    if part == 'text':
        return f"nullif(substr({_raw(col)}, 1, {SORT_CHARS}), '')"
    if part == 'wert':
        return f'l.n{col}'
    if part == 'tag':
        return f'l.d{col}'
    if part == 'wochentag':
        return f'l.w{col}'
    if part == 'monat':
        return f'substr(l.d{col}, 1, 7)'
    if part == 'stunde':
        return f'(l.m{col} / 60)'
    return f'l.m{col}'


def _condition(body, item):
    """``(sql, args)`` of one checked filter."""
    col, part, op = int(item['col']), item['teil'], item['op']
    if op == 'leer':
        return f"{_raw(col)} = ''", []
    if op == 'gefuellt':
        return f"{_raw(col)} <> ''", []
    if op == 'enthaelt':
        words = [fold(item['text'])] if 'text' in item else [fold(text) for text in item['texte']]
        return ' OR '.join([f'instr(myai_fold(r.t{col - 1}), ?) > 0'] * len(words)), words
    if op == 'eins':
        values = item['texte'] if part == 'text' else item['zahlen']
        expression = _raw(col) if part == 'text' else value_of(body, col, part)
        return f'{expression} IN ({", ".join("?" * len(values))})', list(values)
    low, high = ('tag_von', 'tag_bis') if part == 'tag' else ('von', 'bis')
    expression = value_of(body, col, part)
    parts, args = [], []
    if low in item:
        parts.append(f'{expression} >= ?')
        args.append(item[low])
    if high in item:
        parts.append(f'{expression} < ?')
        args.append(item[high])
    return ' AND '.join(parts), args


def where(body, auswahl, without=None):
    """``(sql, args)`` of the rows of a checked selection (its kinds and every filter but the one at ``without``),
    over ``rows AS r JOIN l<n> AS l``."""
    kinds = auswahl['zeilen']
    parts, args = [f'l.k IN ({", ".join("?" * len(kinds))})'], list(kinds)
    for index, item in enumerate(auswahl.get('filter', [])):
        if index == without:
            continue
        sql, values = _condition(body, item)
        parts.append(f'({sql})')
        args += values
    return ' AND '.join(parts), args


def _keys(body, ordnung):
    """``[(expression, descending)]`` of the order: per entry first whether the value is empty (empty last in both
    directions), then the value; ``r.pos`` last. Columns only as checked whole numbers."""
    keys = []
    for item in ordnung:
        col, part, down = int(item['col']), item['teil'], item['ab']
        rule = _rule(body, col)
        kind = rule['kind'] if rule else 'text'
        if part == 'text':
            values = [f'myai_order(substr(r.t{col - 1}, 1, {SORT_CHARS}))']
        elif part == 'wert' or (part == 'tag' and kind == 'instant'):
            values = [f'l.n{col}']
        elif part == 'tag':
            values = [f'l.d{col}', f'coalesce(l.m{col}, -1)']
        elif part == 'wochentag':
            values = [f'l.w{col}']
        else:
            values = [f'l.m{col}']
        keys.append((f'({values[0]} IS NULL)', False))
        keys += [(value, down) for value in values]
    keys.append(('r.pos', False))
    return keys


def _after(keys, backwards):
    """The condition „after the anchor“ (``backwards``: before it) on the columns ``k0 … kN`` of ``_keys``, one
    parameter per place: ``(k0 > ?) OR (k0 IS ? AND k1 > ?) OR …``. ``IS`` compares empty values too."""
    parts = []
    for index, (_, down) in enumerate(keys):
        sign = '<' if down != backwards else '>'
        same = [f'k{i} IS ?' for i in range(index)]
        parts.append('(' + ' AND '.join([*same, f'k{index} {sign} ?']) + ')')
    return '(' + ' OR '.join(parts) + ')'


def _after_args(values):
    args = []
    for index in range(len(values)):
        args += [*values[:index], values[index]]
    return args


def _texts(keys):
    return any('myai_order' in expression for expression, _ in keys)


def _rows_with_keys(n, keys, rows):
    values = ', '.join(f'{expression} AS k{index}' for index, (expression, _) in enumerate(keys))
    return f'SELECT {values} FROM rows AS r JOIN l{int(n)} AS l ON l.pos = r.pos WHERE {rows[0]}', list(rows[1])


def _source(n, keys, rows):
    """The rows of the selection with their sort values ``k0 … kN`` as ``s``: ``(prefix, args)`` of the statement.
    With a text among them it is made once (``MATERIALIZED``), so that ``myai_order`` runs once per row and not once
    per comparison."""
    select, args = _rows_with_keys(n, keys, rows)
    return f'WITH s AS {"" if _texts(keys) else "NOT "}MATERIALIZED ({select})', args


def _order_by(keys, backwards):
    return ', '.join(f'k{index} {"DESC" if down != backwards else "ASC"}' for index, (_, down) in enumerate(keys))


def _slice(connection, source, keys, anchor, backwards, limit):
    """Up to ``limit`` rows of the selection (``source``, from ``_source``) after (``backwards``: before) the sort
    values ``anchor`` (None: from the start or the end), nearest first: ``[(pos, values)]``."""
    source, args = source[0], list(source[1])
    where = ''
    if anchor is not None:
        where = ' WHERE ' + _after(keys, backwards)
        args += _after_args(anchor)
    columns = ', '.join(f'k{index}' for index in range(len(keys)))
    found = connection.execute(
        f'{source} SELECT {columns} FROM s{where} ORDER BY {_order_by(keys, backwards)} LIMIT ?', (*args, int(limit))
    ).fetchall()
    return [(row[-1], list(row)) for row in found]


def _count(connection, n, rows):
    """How many rows the selection holds."""
    return connection.execute(
        f'SELECT count(*) FROM rows AS r JOIN l{int(n)} AS l ON l.pos = r.pos WHERE {rows[0]}', rows[1]
    ).fetchone()[0]


def _before(connection, source, keys, anchor):
    """How many rows of the selection stand before the sort values ``anchor``."""
    return connection.execute(
        f'{source[0]} SELECT count(*) FROM s WHERE {_after(keys, True)}', (*source[1], *_after_args(anchor))
    ).fetchone()[0]


@contextmanager
def _brake(connection):
    """The emergency brake of one query: after ``MAX_SECONDS`` it ends with a sentence for the person (503)."""
    deadline = monotonic() + MAX_SECONDS
    stopped = []

    def step():
        if monotonic() > deadline:
            stopped.append(True)
            return 1
        return 0

    connection.set_progress_handler(step, STEPS)
    try:
        yield
    except Exception as error:
        if stopped:
            raise TableError(_SLOW, 503) from None
        if 'interrupt' in str(error).lower():
            raise TableError(_SLOW, 503) from None
        raise
    finally:
        connection.set_progress_handler(None, 0)


# ---------------------------------------------------------------- Anchors


def _anchor(place, values):
    return json.dumps([place, *values], ensure_ascii=False, separators=(',', ':'))


def _read_anchor(text, keys):
    """``(place, values)`` of an anchor made by ``_anchor``; TableError (400) for anything else."""
    if type(text) is not str or not 0 < len(text) <= MAX_ANCHOR:
        _refuse()
    try:
        found = json.loads(text)
    except ValueError:
        _refuse()
    if type(found) is not list or len(found) != len(keys) + 1:
        _refuse()
    place, *values = found
    if type(place) is not int or place < 1 or type(values[-1]) is not int or values[-1] < 1:
        _refuse()
    for value in values:
        if not (value is None or type(value) is int or (type(value) is str and len(value) <= SORT_CHARS * 2)):
            _refuse()
    return place, values


# ---------------------------------------------------------------- Windows


def window(connection, body, n, auswahl, ordnung, *, anker=None, richtung='vor', bei=None, ende=False,
           limit=MAX_WINDOW, chars=None):  # fmt: skip
    """One window of the selection in the order: from the start, after (``richtung`` 'vor') or before ('zurueck')
    the anchor ``anker``, around the row ``bei`` (a ``pos``) or the last one (``ende``).

    ``{'auswahl', 'auswahl_id', 'ordnung', 'rows', 'platz', 'treffer', 'vorher', 'nachher'}``: selection and order
    in their canonical form, ``rows`` as ``reading.rows`` gives them, in order, each with its ``anker``; ``platz`` the
    place of the first row (from 1, 0 without rows), ``treffer`` how many rows the selection holds,
    ``vorher``/``nachher`` whether rows stand before the first or after the last."""
    auswahl = checked(auswahl)
    ordnung = checked_order(ordnung)
    if type(limit) is not int or not 1 <= limit <= MAX_WINDOW or richtung not in ('vor', 'zurueck'):
        _refuse()
    if chars is not None and (type(chars) is not int or chars < 1):
        _refuse()
    if bei is not None and (type(bei) is not int or bei < 1):
        _refuse()
    if type(ende) is not bool or sum((anker is not None, bei is not None, ende)) > 1:
        _refuse()
    held = reading.stored_layer(connection, reading.reading_id(body))
    if held is None or held[0] != n:
        raise TableError('Die Lesart wurde inzwischen geändert. Die Ansicht ist neu geladen.', 409)
    width = int(connection.execute('SELECT count(*) FROM columns').fetchone()[0])
    fits(ordnung, body, held[1], width)
    fits_selection(auswahl, body, held[1], width)
    keys = _keys(body, ordnung)
    chosen = where(body, auswahl)
    register(connection)
    with _brake(connection):
        total = _count(connection, n, chosen)
        source = _source(n, keys, chosen)
        if bei is not None:
            target = _target(connection, n, keys, chosen, bei)
            if _texts(keys):  # three queries over the same sorted texts: made once for all of them
                select, args = _rows_with_keys(n, keys, chosen)
                connection.execute('DROP TABLE IF EXISTS temp.s')
                connection.execute(f'CREATE TEMP TABLE s AS {select}', args)
                source = ('', [])
            place = _before(connection, source, keys, target) + 1
            before = _slice(connection, source, keys, target, True, limit // 2 + 1)
            earlier = len(before) > limit // 2
            before = before[: limit // 2][::-1]
            after = _slice(connection, source, keys, target, False, limit - len(before))
            later = len(after) > limit - len(before) - 1
            found = [*before, (bei, target), *after[: limit - len(before) - 1]]
            first = place - len(before)
        elif ende:
            found = _slice(connection, source, keys, None, True, limit + 1)
            earlier, later = len(found) > limit, False
            found = found[:limit][::-1]
            first = total - len(found) + 1
        elif anker is not None:
            place, values = _read_anchor(anker, keys)
            backwards = richtung == 'zurueck'
            found = _slice(connection, source, keys, values, backwards, limit + 1)
            more = len(found) > limit
            found = found[:limit]
            if backwards:
                found = found[::-1]
                earlier, later, first = more, True, max(1, place - len(found))
            else:
                earlier, later, first = True, more, place + 1
        else:
            found = _slice(connection, source, keys, None, False, limit + 1)
            earlier, later = False, len(found) > limit
            found = found[:limit]
            first = 1
        positions = [pos for pos, _ in found]
        marks = ', '.join('?' * len(positions))
        rows = reading.rows(connection, body, n, f'r.pos IN ({marks})', positions, chars) if positions else []
    by_pos = {row['pos']: row for row in rows}
    result = []
    for index, (pos, values) in enumerate(found):
        row = by_pos[pos]
        row['anker'] = _anchor(first + index, values)
        result.append(row)
    return {
        'auswahl': auswahl,
        'auswahl_id': hashlib.sha256(canonical(auswahl)).hexdigest(),
        'ordnung': ordnung,
        'rows': result,
        'platz': first if result else 0,
        'treffer': total,
        'vorher': bool(result) and earlier,
        'nachher': bool(result) and later,
    }


def _target(connection, n, keys, rows, pos):
    """The sort values of the row ``pos``; TableError (404) when it is not part of the selection."""
    found = connection.execute(
        f'SELECT {", ".join(expression for expression, _ in keys)} FROM rows AS r JOIN l{int(n)} AS l '
        f'ON l.pos = r.pos WHERE r.pos = ? AND {rows[0]}',
        (pos, *rows[1]),
    ).fetchone()
    if found is None:
        _refuse('Diese Zeile gehört nicht zur Auswahl.', 404)
    return list(found)


# ---------------------------------------------------------------- Counts, sums and groups (14c)

_MOVED = 'Die Lesart wurde inzwischen geändert. Die Ansicht ist neu geladen.'
MAX_GAPS = 31  # days without bookings named one by one; the rest is counted
GROUP_ORDERS = ('schluessel', 'summe', 'anzahl')


def _held(connection, body, n):
    held = reading.stored_layer(connection, reading.reading_id(body))
    if held is None or held[0] != n:
        raise TableError(_MOVED, 409)
    return held[1], int(connection.execute('SELECT count(*) FROM columns').fetchone()[0])


def measure_of(body):
    """The column of the measure when it holds numbers or money (summed in whole units), else None."""
    col = body['roles'].get(body['measure']) if body['measure'] else None
    rule = _rule(body, col) if col else None
    return int(col) if rule and rule['kind'] in ('number', 'money') else None


def _receipt(body, facts):
    """The SQL of a receipt's key (its texts joined), or None without a sure key."""
    if facts.get('keys') is None or not body['key']:
        return None
    return " || char(31) || ".join(_raw(body['roles'][name]) for name in body['key'])


def day_of(body, facts):
    """The column whose day the coverage is told by, or None (no date, or an instant without local time)."""
    coverage = facts.get('coverage')
    if not coverage:
        return None
    rule = _rule(body, coverage['col'])
    if rule is None or (rule['kind'] == 'instant' and body['zone'] is None):
        return None
    return int(coverage['col'])


def _figures(body, facts, prefix=''):
    """The aggregate fields of a selection or a group: rows, bookings, sum, bookings with a value, receipts, days."""
    measure, receipt, day = measure_of(body), _receipt(body, facts), day_of(body, facts)
    data = "l.k = 'data'"
    return [
        'count(*)',
        f'count(CASE WHEN {data} THEN 1 END)',
        f'sum(CASE WHEN {data} THEN l.n{measure} END)' if measure else 'NULL',
        f'count(CASE WHEN {data} AND l.n{measure} IS NOT NULL THEN 1 END)' if measure else '0',
        f'count(DISTINCT CASE WHEN {data} THEN {receipt} END)' if receipt else 'NULL',
        f'count(DISTINCT CASE WHEN {data} THEN l.d{day} END)' if day else 'NULL',
        f'min(CASE WHEN {data} THEN l.d{day} END)' if day else 'NULL',
        f'max(CASE WHEN {data} THEN l.d{day} END)' if day else 'NULL',
    ]


def _named(values):
    count, bookings, total, valued, receipts, days, first, last = values
    return {'anzahl': count, 'buchungen': bookings, 'summe': total if total is not None or not valued else 0,
            'mit_wert': valued, 'bons': receipts, 'tage': days, 'von': first, 'bis': last}  # fmt: skip


def _coverage(connection, body, facts, n):
    """Coverage of the whole table, unfiltered: first and last day with bookings, days with bookings, the days in
    between (and up to the last row the file dates, a gap it names itself) without any booking, bookings without a
    day, and rows still open."""
    day = day_of(body, facts)
    found = {'von': None, 'bis': None, 'tage': 0, 'luecken': [], 'luecken_anzahl': 0, 'undatiert': 0,
             'offen': facts['kinds']['open']}  # fmt: skip
    if day is None:
        return found
    layer = f'l{int(n)}'
    days = [value for (value,) in connection.execute(
        f"SELECT DISTINCT d{day} FROM {layer} WHERE k = 'data' AND d{day} IS NOT NULL ORDER BY 1"
    )]  # fmt: skip
    found['undatiert'] = connection.execute(
        f"SELECT count(*) FROM {layer} WHERE k = 'data' AND d{day} IS NULL"
    ).fetchone()[0]
    if not days:
        return found
    end = max(days[-1], facts['coverage']['to'] or days[-1])
    found.update(von=days[0], bis=days[-1], tage=len(days))
    have, gaps, current = set(days), [], date.fromisoformat(days[0])
    last = date.fromisoformat(end)
    while current <= last:
        if current.isoformat() not in have:
            gaps.append(current.isoformat())
        current = date.fromordinal(current.toordinal() + 1)
    found['luecken'], found['luecken_anzahl'] = gaps[:MAX_GAPS], len(gaps)
    return found


def overview(connection, body, n, auswahl):
    """Counts and sums of a selection under the reading ``body`` and its layer ``n``:

    ``{'auswahl', 'auswahl_id', 'anzahl', 'buchungen', 'summe', 'mit_wert', 'bons', 'tage', 'von', 'bis', 'zeilen',
    'ohne_wert', 'abdeckung'}``: rows of the selection (``anzahl``), bookings among them, the sum of the measure over
    them in whole units (None without a measure in numbers or money), bookings with a value, receipts (None without
    a sure key), days with bookings and the first and last of them; ``zeilen`` the rows of these kinds without any
    filter; ``ohne_wert`` per filter how many rows meet all other filters but have no value of that part (0 for
    filters on text); ``abdeckung`` the coverage of the whole table (``_coverage``)."""
    auswahl = checked(auswahl)
    facts, width = _held(connection, body, n)
    fits_selection(auswahl, body, facts, width)
    register(connection)
    join = f'FROM rows AS r JOIN l{int(n)} AS l ON l.pos = r.pos'
    with _brake(connection):
        chosen = where(body, auswahl)
        found = _named(connection.execute(f'SELECT {", ".join(_figures(body, facts))} {join} WHERE {chosen[0]}',
                                          chosen[1]).fetchone())  # fmt: skip
        kinds = auswahl['zeilen']
        found['zeilen'] = connection.execute(
            f'SELECT count(*) FROM l{int(n)} WHERE k IN ({", ".join("?" * len(kinds))})', kinds
        ).fetchone()[0]
        missing = []
        for index, item in enumerate(auswahl.get('filter', [])):
            if item['teil'] == 'text' or item['op'] in ('leer', 'gefuellt'):
                missing.append(0)
                continue
            others = where(body, auswahl, without=index)
            missing.append(connection.execute(
                f'SELECT count(*) {join} WHERE {others[0]} AND {value_of(body, item["col"], item["teil"])} IS NULL',
                others[1],
            ).fetchone()[0])  # fmt: skip
        found['ohne_wert'] = missing
        found['abdeckung'] = _coverage(connection, body, facts, n)
    return {'auswahl': auswahl, 'auswahl_id': hashlib.sha256(canonical(auswahl)).hexdigest(), **found}


def groups(connection, body, n, auswahl, nach='schluessel'):
    """The groups of a selection with ``gruppen``: ``{'gruppen': [{'schluessel': [one or two values], 'anzahl',
    'buchungen', 'summe', 'mit_wert', 'bons', 'tage', 'von', 'bis'}], 'weitere': {'gruppen', 'anzahl'}}``, at most
    ``MAX_GROUPS``, ordered by key (``nach`` 'schluessel': empty last, texts as in the table), by sum or by count
    (largest first). A key is the value of its part: a text (its first characters), whole units, a day
    (``2026-12-07``), a weekday (1 = Monday), a minute of the day, a month (``2026-12``) or an hour; None for rows
    without a value of it."""
    auswahl = checked(auswahl)
    if not auswahl.get('gruppen') or nach not in GROUP_ORDERS:
        _refuse()
    facts, width = _held(connection, body, n)
    fits_selection(auswahl, body, facts, width)
    register(connection)
    keys = [value_of(body, item['col'], item['teil']) for item in auswahl['gruppen']]
    fields = [*(f'{key} AS g{index}' for index, key in enumerate(keys)),
              *(f'{figure} AS f{index}' for index, figure in enumerate(_figures(body, facts)))]  # fmt: skip
    order = []
    if nach == 'summe':
        order += ['f2 IS NULL', 'f2 DESC']
    elif nach == 'anzahl':
        order.append('f0 DESC')
    for index, item in enumerate(auswahl['gruppen']):
        order.append(f'g{index} IS NULL')
        if item['teil'] == 'text':
            order.append(f'myai_order(g{index})')
        order.append(f'g{index}')
    chosen = where(body, auswahl)
    grouped = ', '.join(f'g{index}' for index in range(len(keys)))
    statement = (
        f'SELECT {", ".join(fields)} FROM rows AS r JOIN l{int(n)} AS l ON l.pos = r.pos '
        f'WHERE {chosen[0]} GROUP BY {grouped}'
    )
    with _brake(connection):
        rows = connection.execute(f'{statement} ORDER BY {", ".join(order)} LIMIT ?',
                                  (*chosen[1], MAX_GROUPS + 1)).fetchall()  # fmt: skip
        more = {'gruppen': 0, 'anzahl': 0}
        if len(rows) > MAX_GROUPS:
            total, count = connection.execute(f'SELECT count(*), sum(f0) FROM ({statement})',
                                              chosen[1]).fetchone()  # fmt: skip
            rows = rows[:MAX_GROUPS]
            more = {'gruppen': total - MAX_GROUPS, 'anzahl': count - sum(row[len(keys)] for row in rows)}
    found = [{'schluessel': list(row[: len(keys)]), **_named(row[len(keys) :])} for row in rows]
    return {'auswahl': auswahl, 'auswahl_id': hashlib.sha256(canonical(auswahl)).hexdigest(), 'gruppen': found,
            'weitere': more}  # fmt: skip
