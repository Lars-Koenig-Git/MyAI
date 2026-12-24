"""Zellwerte: Zahl, Währung, Prozent, Datum und Text, gelesen aus deutschen oder englischen Angaben, gezeigt deutsch."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from myai.tables import formats

TYPES = ('text', 'number', 'currency', 'date', 'percent')
NUMERIC = ('number', 'currency', 'percent')
_SYMBOLS = {'EUR': '€', 'USD': '$', 'GBP': '£', 'CHF': 'CHF'}
_PERCENT = re.compile(r'\s*%\s*\Z')
# Excel keeps no more; a larger amount is no amount of a person's table.
_LIMIT = Decimal(10) ** 15
_CONTROL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff￾￿]')


class Unreadable(ValueError):
    """The value does not fit the column's type."""


def clean(text):
    """A text every file format can hold: no control characters, ``\r\n`` as ``\n``."""
    return _CONTROL.sub('', str(text).replace('\r\n', '\n').replace('\r', '\n'))


def _bounded(number):
    if not number.is_finite() or abs(number) >= _LIMIT:
        raise Unreadable(number)
    return number


def _number(text, notation='de'):
    readings = formats.numbers(text)
    if not readings:
        return None
    return readings.get(notation, next(iter(readings.values())))


def parse(kind, value, notation='de', currency='EUR'):
    """``value`` as a Decimal (number, currency, percent: 19 means 19 %), ``date`` or ``str``; None for empty.

    Raises ``Unreadable`` when a typed column gets something else.
    """
    if value is None or (isinstance(value, str) and (not value.strip() or value.strip() in formats.MISSING)):
        return None
    if kind == 'text':
        if isinstance(value, bool):
            return 'Ja' if value else 'Nein'
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return clean(value)
    if isinstance(value, bool):
        raise Unreadable(value)
    if kind == 'date':
        found = formats.dates(str(value).strip())
        for order in ('iso', 'de', 'dmy', 'mdy'):
            if order in found:
                return found[order][0]
        raise Unreadable(value)
    if isinstance(value, formats.NumberValue):
        number = formats.excel_number(value)
        if number is None:
            raise Unreadable(value)
        return _bounded(number * 100 if value.percent else number)
    if isinstance(value, (int, float)):
        return _bounded(Decimal(str(value)))
    text = str(value).strip()
    if kind == 'percent':
        text = _PERCENT.sub('', text)
    if kind == 'currency' and (found := formats.amount(text)):
        readings = found[1]
        return _bounded(readings.get(notation, next(iter(readings.values()))))
    number = _number(text, notation)
    if number is None:
        raise Unreadable(value)
    return _bounded(number)


def _grouped(number, places):
    text = f'{number:,.{places}f}'
    return text.replace(',', ' ').replace('.', ',').replace(' ', '.')


def shown(kind, value, currency='EUR'):
    """The German wording of a parsed value for slides and documents."""
    if value is None:
        return ''
    if kind == 'date' and isinstance(value, date):
        return f'{value.day:02d}.{value.month:02d}.{value.year}'
    if kind == 'currency':
        rounded = value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return f'{_grouped(rounded, 2)} {_SYMBOLS.get(currency, currency)}'
    if kind == 'percent':
        return f'{_grouped(value, min(2, formats.scale(value)))} %'
    if kind == 'number':
        return _grouped(value, min(6, formats.scale(value)))
    return str(value)
