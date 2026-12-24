"""What the cells of one column hold: a date, a time, a point in time with its offset, money with its currency, a
number or text.

German and English writing both count: ``07.12.2026``, ``2026-12-07``, ``12/31/2026``; ``9:30``, ``9:30 pm``;
``3,50 €``, ``€3.50``, ``EUR 1.234,56``; ``1.234,5`` and ``1,234.5``. Number cells of an Excel file come as
``NumberValue`` and count as exact numbers (Excel keeps 15 digits). A point in time names its offset
(``2026-03-31T22:30:00Z``, ``2026-04-01T08:00:00+02:00``): it is kept as seconds since 1970 in UTC, never turned into
a local day here (``instant``).

A column gets a kind when nearly all of its filled cells fit (``fits``): at most one in ten, at least one, may
differ. Those keep their text and stay without a value. Where a cell can be read two ways (``1.234``), the
column's other cells decide, then the whole file (``Stats.evidence``). Dates with slashes stay text when both
orders (day/month, month/day) fit every cell. Money is kept as whole cents and numbers as whole multiples of
``10**-scale``, never as binary fractions.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
import re

from myai.engine.xlsx_reader import NumberValue

KINDS = ('datum', 'uhrzeit', 'zeitpunkt', 'geld', 'zahl', 'text')
NOTATIONS = ('de', 'en')
MAX_SCALE = 6
_LIMIT = 2**63 - 1
_EXCEL_DIGITS = 15
# Cells that say „no value“ (a dash, n/a, „(not set)“): never 0, never an amount, and not counted as filled.
MISSING = frozenset({'--', '-', '–', '—', 'n/a', '(not set)'})
MAX_EXPONENT = 30  # Excel numbers beyond 10**±30 stay text: rounding them would take ages or overflow

_TIME = r'(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(am|pm|a\.m\.|p\.m\.|uhr))?'
_TIME_RE = re.compile(_TIME + r'\Z', re.I)
_DOTS = re.compile(r'(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})(?:(?:,?\s+|T)' + _TIME + r')?\Z', re.I)
_ISO = re.compile(r'(\d{4})-(\d{2})-(\d{2})(?:(?:\s+|T)' + _TIME + r')?\Z', re.I)
_INSTANT = re.compile(
    r'(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,]\d{1,9})?)?\s*(Z|UTC|[+-]\d{2}:?\d{2})\Z', re.I
)
_COMPACT = re.compile(r'(20\d{2})(\d{2})(\d{2})\Z')  # 20260105, wie manche Berichte Tage schreiben
_SLASH = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})(?:,?\s+' + _TIME + r')?\Z', re.I)
_DE = re.compile(r"(\d{1,3}(?:([.  ' ])\d{3}(?:\2\d{3})*)?|\d+)(?:,(\d+))?\Z")
_EN = re.compile(r"(\d{1,3}(?:([,  ' ])\d{3}(?:\2\d{3})*)?|\d+)(?:\.(\d+))?\Z")
_NOT_DIGIT = re.compile(r'\D')
_SIGNS = ('€', 'us$', 'eur', 'usd', '$', '£', 'gbp', 'chf', 'fr.')
_CURRENCY = {'€': 'EUR', 'eur': 'EUR', 'us$': 'USD', 'usd': 'USD', '$': 'USD', '£': 'GBP', 'gbp': 'GBP', 'chf': 'CHF',
             'fr.': 'CHF'}  # fmt: skip
_HEADING = re.compile(r'€|\$|£|\b(?:eur|usd|gbp|chf)\b', re.I)


def minute(text):
    """Minute of the day (0 to 1439) of a time such as ``9:30``, ``09:30:15``, ``9:30 pm``, ``9:30 Uhr``; or None."""
    found = _TIME_RE.fullmatch(text.strip())
    return None if found is None else _minute(*found.groups())


def _minute(hours, minutes, seconds, suffix):
    hours, minutes = int(hours), int(minutes)
    if minutes > 59 or (seconds is not None and int(seconds) > 59):
        return None
    suffix = (suffix or '').lower().replace('.', '')
    if suffix in ('am', 'pm'):
        if not 1 <= hours <= 12:
            return None
        hours = hours % 12 + (12 if suffix == 'pm' else 0)
    elif hours > 23:
        return None
    return hours * 60 + minutes


def _day(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def dates(text):
    """Every reading of ``text`` as a date: ``{order: (date, minute or None)}``.

    Orders: ``iso`` (2026-12-07, also written without dashes: 20261207, years 2000 to 2099), ``de`` (07.12.2026,
    two-digit years are 20xx), ``dmy`` and ``mdy`` (slashes).
    """
    text = text.strip()
    readings = {}
    if found := _ISO.fullmatch(text):
        readings['iso'] = _day(int(found[1]), int(found[2]), int(found[3])), found.groups()[3:]
    elif found := _COMPACT.fullmatch(text):
        readings['iso'] = _day(int(found[1]), int(found[2]), int(found[3])), (None,) * 4
    elif found := _DOTS.fullmatch(text):
        year = int(found[3]) + (2000 if len(found[3]) == 2 else 0)
        readings['de'] = _day(year, int(found[2]), int(found[1])), found.groups()[3:]
    elif found := _SLASH.fullmatch(text):
        first, second, year = int(found[1]), int(found[2]), int(found[3])
        readings['dmy'] = _day(year, second, first), found.groups()[3:]
        readings['mdy'] = _day(year, first, second), found.groups()[3:]
    result = {}
    for order, (day, clock) in readings.items():
        at = None if clock[0] is None else _minute(*clock)
        if day is not None and (clock[0] is None or at is not None):
            result[order] = day, at
    return result


def instant(text):
    """Seconds since 1970-01-01 in UTC of a point in time with its offset (``2026-03-31T22:30:00Z``,
    ``2026-04-01 08:00+02:00``), or None. Fractions of a second are dropped."""
    found = _INSTANT.fullmatch(text.strip())
    if found is None:
        return None
    year, month, day, hours, minutes = (int(found[index]) for index in range(1, 6))
    seconds = int(found[6] or 0)
    offset = found[7].upper()
    if offset in ('Z', 'UTC'):
        shift = 0
    else:
        digits = offset[1:].replace(':', '')
        shift = int(digits[:2]) * 60 + int(digits[2:])
        if int(digits[:2]) > 23 or int(digits[2:]) > 59:
            return None
        shift = -shift if offset[0] == '-' else shift
    day_found = _day(year, month, day)
    if day_found is None or hours > 23 or minutes > 59 or seconds > 59:
        return None
    days = (day_found - date(1970, 1, 1)).days
    return days * 86400 + hours * 3600 + minutes * 60 + seconds - shift * 60


def _signed(text):
    text = text.strip()
    if text[:1] in ('-', '−'):
        return True, text[1:].lstrip()
    if text[:1] == '+':
        return False, text[1:].lstrip()
    if text.endswith('-'):
        return True, text[:-1].rstrip()
    return False, text


def numbers(text):
    """Every reading of ``text`` as a plain number: ``{'de': Decimal, 'en': Decimal}`` (one, both or none).

    A leading zero (``0012``, an article number or postcode) is no number: it would be lost.
    """
    negative, body = _signed(text)
    result = {}
    for notation, pattern in (('de', _DE), ('en', _EN)):
        found = pattern.fullmatch(body)
        if found:
            whole = _NOT_DIGIT.sub('', found[1])
            if len(whole) > 1 and whole[0] == '0':
                continue
            value = Decimal(f'{whole}.{found[3]}' if found[3] else whole)
            result[notation] = -value if negative else value
    return result


def ambiguous(readings):
    """Whether the readings of one text differ (``1.234`` is 1234 or 1,234): then the text alone does not say."""
    return len(set(readings.values())) > 1


def amount(text):
    """``(currency, {notation: Decimal})``: every reading of an amount with a currency sign, or None."""
    negative, body = _signed(text)
    lowered = body.lower()
    currency = None
    for sign in _SIGNS:
        if lowered.startswith(sign):
            currency, body = _CURRENCY[sign], body[len(sign) :]
            break
        if lowered.endswith(sign):
            currency, body = _CURRENCY[sign], body[: -len(sign)]
            break
    if currency is None:
        return None
    body = body.strip()
    if not body or not body[0].isdigit() and body[0] not in '+-−':
        return None
    readings = {notation: -value if negative else value for notation, value in numbers(body).items()}
    return (currency, readings) if readings else None


def excel_number(value):
    """The exact value of an Excel number cell, rounded to Excel's own 15 digits; None when unreadable."""
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    if not number.is_finite() or number and abs(number.adjusted()) > MAX_EXPONENT:
        return None  # 1E999999999 is no number of a sales list; its text stays, marked as doubtful
    if number and len(number.as_tuple().digits) > _EXCEL_DIGITS:
        number = number.quantize(Decimal(1).scaleb(number.adjusted() - _EXCEL_DIGITS + 1), rounding=ROUND_HALF_EVEN)
    return number


def scale(value):
    """How many decimal places ``value`` really needs (``3.50`` needs one)."""
    return max(0, -value.normalize().as_tuple().exponent) if value else 0


def whole_units(value, places):
    """``value`` as a whole number of ``10**-places`` (cents for 2), or None when it needs more places or is too big."""
    if scale(value) > places:
        return None
    units = int(value.scaleb(places))
    return units if abs(units) <= _LIMIT else None


def heading_currency(heading):
    """The currency a column heading names (``Betrag (€)``, ``Umsatz in EUR``), or None."""
    found = _HEADING.search(heading or '')
    return None if found is None else _CURRENCY[found[0].lower()]


@dataclass(frozen=True)
class Reading:
    """How the cells of a column are read: its kind and, depending on it, notation, date order, currency, scale.

    ``plain``: in a money column whose heading names the currency, numbers without a sign count as amounts.
    """

    kind: str = 'text'
    notation: str = 'de'
    order: str | None = None
    currency: str | None = None
    scale: int = 0
    plain: bool = False


def fits(hits, filled):
    """Whether ``hits`` of ``filled`` cells are enough for a kind: all but one in ten (at least one may differ)."""
    return hits > 0 and hits > filled - hits and hits >= filled - max(1, filled // 10)


_DIGIT = re.compile(r'\d')
# Quick refusals, each a superset of what the full reading accepts: a date or time starts with a digit, a plain
# number has only digits, separators and a sign, an amount names a currency.
_NUMBER_CHARS = re.compile(r"[\d.,'\s+\-−]*\Z")
_ANY_SIGN = re.compile(r'€|\$|£|eur|usd|gbp|chf|fr\.', re.I)
_NO_NUMBERS = {}


def _look(text):
    """Everything ``Stats.add`` asks of one stripped text with a digit: ``(date orders, slash date, time, point in
    time, amount, numbers, their scales)``."""
    if _DIGIT.match(text):
        found_dates = dates(text)
        slash = 'dmy' in found_dates or 'mdy' in found_dates or bool(_SLASH.fullmatch(text))
        is_time = minute(text) is not None
        at = instant(text) if not found_dates and not is_time else None
    else:
        found_dates, slash, is_time, at = (), False, False, None
    values = numbers(text) if _NUMBER_CHARS.match(text) else _NO_NUMBERS
    return (
        tuple(found_dates),
        slash,
        is_time,
        at is not None,
        amount(text) if _ANY_SIGN.search(text) else None,
        values,
        {notation: scale(number) for notation, number in values.items()},
    )


class Stats:
    """What the filled cells of one column could be. ``add`` takes each different value once with how often it
    occurs (``times``); the counts are the same as cell by cell. No cell text is kept."""

    def __init__(self, heading=''):
        self.filled = 0
        self.hint = heading_currency(heading)
        self.dates = Counter()
        self.times = 0
        self.instants = 0
        self.unsure = 0  # cells whose text reads two ways (``1.234``): the column decides, or the person
        self.money = Counter()  # (currency, notation): cells with this currency sign readable this way
        self.currencies = Counter()
        self.numbers = Counter()  # notation: plain numbers with at most MAX_SCALE places
        self.small = Counter()  # notation: plain numbers with at most two places (amounts for a heading currency)
        self.scales = dict.fromkeys(NOTATIONS, 0)
        self.evidence = Counter()  # notation: cells that read only this way, for the whole file

    def _number(self, notation, places, times):
        if places <= MAX_SCALE:
            self.numbers[notation] += times
            self.scales[notation] = max(self.scales[notation], places)
        if places <= 2:
            self.small[notation] += times

    def add(self, value, times=1):
        text = value.strip()
        if not text or text.casefold() in MISSING:
            return
        self.filled += times
        if isinstance(value, NumberValue):
            number = excel_number(value)
            if number is None or value.percent:
                return  # a percentage is no plain number and no amount (1,9 % is stored as 0.019)
            places = scale(number)
            for notation in NOTATIONS:
                self._number(notation, places, times)
                if value.currency and places <= 2:
                    self.money[value.currency, notation] += times
            if value.currency:
                self.currencies[value.currency] += times
            return
        if not _DIGIT.search(text):
            return  # no date, time, amount or number without a digit
        found_dates, slash, is_time, is_instant, found, values, places = _look(text)
        for order in found_dates:
            self.dates[order] += times
        if slash:
            self.dates['slash'] += times
        if is_time:
            self.times += times
        if is_instant:
            self.instants += times
        if found:
            currency, readings = found
            self.currencies[currency] += times
            # Every way the text reads counts, also one without whole cents (1,659 € a litre): so 3,505 € never
            # tips a column to 3.505,00 €. Only a text that reads one way at all tells the file's writing.
            for notation in readings:
                self.money[currency, notation] += times
            if len(readings) == 1:
                self.evidence[next(iter(readings))] += times
            elif ambiguous(readings):
                self.unsure += times
        for notation in values:
            self._number(notation, places[notation], times)
        if len(values) == 1:
            self.evidence[next(iter(values))] += times
        elif ambiguous(values):
            self.unsure += times

    def reading(self, default='de'):
        """The kind this column gets; ``default`` is the file's notation for cells that read both ways."""
        filled = self.filled
        orders = [order for order in ('dmy', 'mdy') if self.dates['slash'] and self.dates[order] == self.dates['slash']]
        order = orders[0] if len(orders) == 1 else None
        if fits(self.dates['de'] + self.dates['iso'] + (self.dates[order] if order else 0), filled):
            return Reading('datum', order=order)
        if fits(self.times, filled):
            return Reading('uhrzeit')
        if fits(self.instants, filled):
            return Reading('zeitpunkt')
        preference = (default, *(notation for notation in NOTATIONS if notation != default))
        currency = self.currencies.most_common(1)[0][0] if self.currencies else self.hint
        if currency:
            plain = self.small if currency == self.hint else Counter()
            notation = max(preference, key=lambda n: self.money[currency, n] + plain[n])
            if fits(self.money[currency, notation] + plain[notation], filled):
                return Reading('geld', notation=notation, currency=currency, scale=2, plain=currency == self.hint)
        notation = max(preference, key=lambda n: self.numbers[n])
        if fits(self.numbers[notation], filled):
            return Reading('zahl', notation=notation, scale=self.scales[notation])
        return Reading('text')


def file_notation(stats, fallback='de'):
    """The notation of a whole file: the one more cells read only one way in, else ``fallback``."""
    total = Counter()
    for column in stats:
        total.update(column.evidence)
    if total['de'] != total['en']:
        return 'de' if total['de'] > total['en'] else 'en'
    return fallback


def typed(reading, value):
    """The typed values of one cell under ``reading``: ``(number, iso date, weekday, minute, doubt)``, None where
    none. ``number`` is in whole units of ``10**-reading.scale`` (cents for an amount, only one in its column's
    currency). ``doubt`` says that what was read is only one of several readings of the text (``03/04/2026``,
    ``1.234``, ``3,505 €``): a proposal from the column, not from the cell. Excel's own numbers are in doubt only
    when MyAI cannot read them (``1E999999``)."""
    text = value.strip()
    if not text or reading.kind == 'text':
        return None, None, None, None, False
    if reading.kind == 'datum':
        found = dates(text)
        doubt = not ('iso' in found or 'de' in found) and len({day for day, _ in found.values()}) > 1
        for order in ('iso', 'de', reading.order):
            if order in found:
                day, at = found[order]
                return None, day.isoformat(), day.isoweekday(), at, doubt
        return None, None, None, None, doubt
    if reading.kind == 'uhrzeit':
        return None, None, None, minute(text), False
    if isinstance(value, NumberValue):
        number = excel_number(value)
        doubt = number is None and not value.percent
        if number is None or value.percent or (reading.kind == 'geld' and value.currency not in ('', reading.currency)):
            return None, None, None, None, doubt
        return whole_units(number, reading.scale), None, None, None, doubt
    found = amount(text) if reading.kind == 'geld' else None
    if found:
        currency, readings = found
        cents = None
        if currency == reading.currency and reading.notation in readings:
            cents = whole_units(readings[reading.notation], 2)
        return cents, None, None, None, ambiguous(readings)
    readings = numbers(text)
    if reading.kind == 'geld' and not reading.plain:
        return None, None, None, None, ambiguous(readings)
    number = readings.get(reading.notation)
    return (None if number is None else whole_units(number, reading.scale)), None, None, None, ambiguous(readings)
