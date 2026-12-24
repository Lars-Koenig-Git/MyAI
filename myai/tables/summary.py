"""The summary of one column over the whole table (14b), after the column summary of MyDL Studio „Daten & Ergebnisse“
(``products/studio/packages/data-results/src/summary.ts``, from MyDL Studio by the same author), carried over to the prepared table.

Only bookings count (rows of kind ``data``): check rows, open rows, notes and lines above the heading never do; the
reading line names them already. Missing values always stand apart: an empty cell, and a filled one the reading
could not read as a value of its kind.

By kind of the column:

- number, money, duration (``zahl``): count, sum, smallest and largest value, median (type 7: the middle value, or
  the mean of the two middle ones) and a histogram. Everything in whole units of the column (cents for money,
  seconds for a duration), exact; the mean is ``summe / gueltig`` and is rounded only where it is shown.
- date, time, instant (``zeit``): first and last value, count per weekday (Monday first) and per hour of the day.
- text: a category (``kategorie``) when there are at most ``MAX_CATEGORIES`` different values or each value comes
  about twice on average: the values with their counts, most frequent first, at most ``MAX_CATEGORIES`` and the
  rest as one sum (``weitere``); otherwise only how many cells hold text (``text``).

Histogram bounds as in MyDL: one bin per whole number for a short range of whole numbers, otherwise about Sturges'
number of bins (5 to 20) of a round width (1, 2, 2.5 or 5 times a power of ten); bins are left-closed, the last one
closed. Columns are named only by their checked number; every value is a parameter.
"""

from fractions import Fraction
import math

from . import query, reading
from .prepare import TableError

MAX_CATEGORIES = 20
MAX_BINS = 20
CATEGORY_CHARS = 120  # a category is told by its first characters
_STEPS = (Fraction(1), Fraction(2), Fraction(5, 2), Fraction(5), Fraction(10))
_NO_COLUMN = 'Diese Spalte gibt es nicht.'


def _exponent(value):
    """Exact ``floor(log10(abs(value)))`` of a positive fraction, from digit counts (as MyDL's ``exponent``)."""
    n, d = abs(value.numerator), value.denominator
    e = len(str(n)) - len(str(d))
    if (n < d * 10**e) if e >= 0 else (n * 10**-e < d):
        e -= 1
    return e


def bounds(low, high, count, whole):
    """Histogram bounds (exact fractions of the real values) for ``count`` values from ``low`` to ``high``; ``whole``
    when every value is a whole number. None when there would be more than 1000 bins."""
    if whole and high - low <= 20:
        return [low + i for i in range(int(high - low) + 2)]
    bins = min(MAX_BINS, max(5, math.ceil(math.log2(count)) + 1))
    raw = (high - low or abs(high) or 1) / bins
    power = Fraction(10) ** _exponent(raw)
    step = next(factor * power for factor in _STEPS if factor * power >= raw)
    start = math.floor(low / step) * step
    found = []
    while len(found) < 2 or found[-1] <= high:
        found.append(start + len(found) * step)
        if len(found) > 1002:
            return None
    return found


def _decimal(value):
    """An exact fraction with a terminating decimal as text (``2.5``, ``-0.25``, ``40``)."""
    sign = '-' if value < 0 else ''
    value = abs(value)
    whole, rest = divmod(value.numerator, value.denominator)
    digits = ''
    while rest and len(digits) < 30:
        rest *= 10
        digit, rest = divmod(rest, value.denominator)
        digits += str(digit)
    return sign + str(whole) + (f'.{digits}' if digits else '')


def _place(rule):
    if rule['kind'] == 'money':
        return 2
    if rule['kind'] == 'number':
        return int(rule['scale'])
    return 0


def _number(connection, n, col, rule, rows, empty):
    value = f'l.n{col}'
    base = f"FROM l{n} AS l WHERE l.k = 'data' AND {value} IS NOT NULL"
    scale = _place(rule)
    unit = 10**scale
    valid, total, low, high, broken = connection.execute(
        f'SELECT count(*), sum({value}), min({value}), max({value}), count(CASE WHEN {value} % ? != 0 THEN 1 END) '
        + base,
        (unit,),
    ).fetchone()
    found = {
        'art': 'zahl', 'stellen': scale, 'gueltig': valid, 'unlesbar': rows - empty - valid, 'summe': total or 0,
        'kleinster': low, 'groesster': high, 'median': None, 'histogramm': None,
    }  # fmt: skip
    if not valid:
        return found
    middle = connection.execute(
        f'SELECT {value} {base} ORDER BY {value} LIMIT ? OFFSET ?', (1 if valid % 2 else 2, (valid - 1) // 2)
    ).fetchall()
    median = Fraction(sum(item[0] for item in middle), len(middle))
    found['median'] = [median.numerator, median.denominator]
    edges = bounds(Fraction(low, unit), Fraction(high, unit), valid, not broken)
    if edges is None:
        return found
    # The bin of a value in whole units: floor((value - start) / step), as integers; the last bin is closed.
    start, step = edges[0] * unit, (edges[1] - edges[0]) * unit
    a, b, c, d = start.numerator, start.denominator, step.numerator, step.denominator
    if max(abs(low), abs(high)) * b * d >= 2**60 or abs(a) * d >= 2**60 or b * c >= 2**60:
        return found
    counts = [0] * (len(edges) - 1)
    for index, count in connection.execute(
        f'SELECT (({value} * ? - ?) * ?) / ?, count(*) {base} GROUP BY 1', (b, a, d, b * c)
    ):
        counts[min(int(index), len(counts) - 1)] += count
    found['histogramm'] = {'grenzen': [_decimal(edge) for edge in edges], 'anzahl': counts, 'ganz': not broken}
    return found


def _time(connection, n, col, rule, rows, empty):
    kind = rule['kind']
    value = f'l.m{col}' if kind == 'time' else f'l.d{col}'
    base = f"FROM l{n} AS l WHERE l.k = 'data' AND {value} IS NOT NULL"
    valid, first, last, minutes = connection.execute(
        f'SELECT count(*), min({value}), max({value}), count(l.m{col}) {base}'
    ).fetchone()
    found = {'art': 'zeit', 'gueltig': valid, 'unlesbar': rows - empty - valid, 'von': first, 'bis': last,
             'wochentage': None, 'stunden': None}  # fmt: skip
    if not valid:
        return found
    if kind != 'time':
        days = [0] * 7
        for day, count in connection.execute(f'SELECT l.w{col}, count(*) {base} GROUP BY 1'):
            days[int(day) - 1] = count
        found['wochentage'] = days
    if minutes:
        hours = [0] * 24
        for hour, count in connection.execute(
            f'SELECT l.m{col} / 60, count(*) {base} AND l.m{col} IS NOT NULL GROUP BY 1'
        ):
            hours[int(hour) % 24] += count
        found['stunden'] = hours
    return found


def _text(connection, n, col, rows, empty):
    text = f"trim(coalesce(r.t{col - 1}, ''))"
    base = f"FROM l{n} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.k = 'data' AND {text} != ''"
    valid = rows - empty
    different = connection.execute(f'SELECT count(DISTINCT substr({text}, 1, {CATEGORY_CHARS})) {base}').fetchone()[0]
    if not valid or (different > MAX_CATEGORIES and different * 2 > valid):
        return {'art': 'text', 'gueltig': valid, 'unlesbar': 0, 'verschieden': different}
    top = connection.execute(
        f'SELECT substr({text}, 1, {CATEGORY_CHARS}) AS v, count(*) AS c {base} '
        f'GROUP BY v ORDER BY c DESC, myai_order(v), v LIMIT {MAX_CATEGORIES}'
    ).fetchall()
    shown = sum(count for _, count in top)
    return {
        'art': 'kategorie', 'gueltig': valid, 'unlesbar': 0, 'verschieden': different,
        'werte': [{'text': value, 'anzahl': count} for value, count in top],
        'weitere': {'werte': different - len(top), 'anzahl': valid - shown},
    }  # fmt: skip


def column(connection, body, n, col):
    """The summary of column ``col`` (from 1) under the reading ``body`` and its layer ``n``:
    ``{'col', 'kind', 'art', 'zeilen', 'leer', 'unlesbar', 'gueltig', …}`` as described above. 409 while the
    column's values are still unclear or an instant has no local time yet (the question stays with the reading)."""
    held = reading.stored_layer(connection, reading.reading_id(body))
    if held is None or held[0] != n:
        raise TableError('Die Lesart wurde inzwischen geändert. Die Ansicht ist neu geladen.', 409)
    width = int(connection.execute('SELECT count(*) FROM columns').fetchone()[0])
    if type(col) is not int or not 1 <= col <= width:
        raise TableError(_NO_COLUMN, 400)
    rule = query._rule(body, col)
    kind = rule['kind'] if rule else 'text'
    facts = {entry['col']: entry for entry in held[1].get('columns', [])}.get(col, {})
    if kind in ('number', 'money', 'date') and (facts.get('undecided') or facts.get('order')):
        raise TableError(query._UNCLEAR, 409)
    if kind == 'instant' and body['zone'] is None:
        raise TableError(query._ZONE, 409)
    query.register(connection)
    with query._brake(connection):
        rows, empty = connection.execute(
            f"SELECT count(*), count(CASE WHEN trim(coalesce(r.t{col - 1}, '')) = '' THEN 1 END) "
            f"FROM l{int(n)} AS l JOIN rows AS r ON r.pos = l.pos WHERE l.k = 'data'"
        ).fetchone()
        if kind in ('number', 'money', 'duration'):
            found = _number(connection, int(n), col, rule, rows, empty)
        elif kind in ('date', 'time', 'instant'):
            found = _time(connection, int(n), col, rule, rows, empty)
        else:
            found = _text(connection, int(n), col, rows, empty)
    return {'col': col, 'kind': kind, 'zeilen': rows, 'leer': empty, **found}
