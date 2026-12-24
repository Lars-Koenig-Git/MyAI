"""Herunterladen (14c): the result of an answer or the bookings of a selection as an Excel or CSV file, written in a
job (``jobs``, kind ``export``) with progress and „Abbrechen“; the page fetches the finished file over a route of its
own (``myai.app.packages.routes``).

The bookings are read in windows by position through exactly the file, reading and layer the answer used
(``store.Table.fixed``, ``bookings``): none of them ever changes, so a file holds one version, named in its sheet
„Angaben“. When the table reads another file meanwhile (data updated) or the layer is gone, the job ends with
``CHANGED`` instead of mixing versions. The result is small and comes finished from the add-on (``ergebnis``: column
kinds, texts and exact fractions); it is only rounded here, half up like its words.

Excel (XlsxWriter, ``in_memory``: no file of its own anywhere): money and numbers as numbers with their format, days
and times as dates, everything else as text cells, never a formula; one sheet „Ergebnis“ or „Buchungen“ and the sheet
„Angaben“ (title, file, sheet, period, filters, calculation, rows, time and the ids of the version). Kept in memory
until packed (about 250 bytes a cell), so at most ``MAX_SHEET_ROWS`` rows and ``MAX_XLSX_CELLS`` cells, more get a
sentence instead of a file (CSV has no such limit); and imports and downloads take turns (``store.Turn``): one at a
time on this device, one running and one waiting per person.

CSV for German spreadsheets: UTF-8 with byte order mark, semicolons, decimal comma, CRLF; only the table. A text that
a spreadsheet would run as a formula gets an apostrophe in front (``safe``, from MyDL ``spreadsheetSafe``).

The file lies in parts in its own folder under ``tables/exports`` (``_Parts``), protected in a protected profile like
the parts of large originals (``files.write_part``). It goes when its job is forgotten (``jobs.KEEP_SECONDS``), at
the next ``tidy`` (start, every new download); a cancelled or refused job removes it at once.
"""

import csv
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
import io
import re
import shutil
import threading

from . import files, jobs, store
from .prepare import Cancelled, TableError

FORMATS = {
    'csv': 'text/csv; charset=utf-8',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
SCOPES = ('ergebnis', 'buchungen')
SHEETS = {'ergebnis': 'Ergebnis', 'buchungen': 'Buchungen'}
MAX_SHEET_ROWS = 1_048_575  # rows of a worksheet under its heading row
MAX_XLSX_CELLS = (
    2_000_000  # cells of an Excel file in memory: about 500 MB at the peak (a large table has up to 8 Mio.)
)
CHUNK = 2000  # bookings read at once
MAX_RESULT_ROWS = 1000
MAX_RESULT_COLUMNS = 8
MAX_FACTS = 12
MAX_TEXT = 2000
MAX_NAME = 120
MAX_PLACES = 6
CURRENCIES = {'EUR': '€', 'USD': '$', 'GBP': '£', 'CHF': 'CHF'}
CHANGED = 'Der Export wurde abgebrochen, weil sich die Tabelle geändert hat. Bitte noch einmal.'
TOO_MANY = 'Das sind mehr als 1.048.575 Zeilen; so viele passen nicht auf ein Excel-Blatt. Als CSV geht es.'
TOO_BIG = 'Für eine Excel-Datei sind das zu viele Zellen (mehr als 2 Millionen). Als CSV geht es.'
_FORM = 'Diese Angaben zum Herunterladen passen nicht.'
_GONE = 'Diese Datei gibt es nicht mehr. Bitte noch einmal herunterladen.'
_CSV_BUFFER = 1024 * 1024

_lock = threading.Lock()
_writing = set()  # ids of jobs whose work is writing its folder right now


def folder():
    return store.folder() / 'exports'


# ---------------------------------------------------------------- Cells


_FORMULA = re.compile(r'[ \t\r\n]*[=+\-@]')
_NUMBER = re.compile(r'-?[0-9]+(?:[.,][0-9]+)?')


def safe(text):
    """A cell no spreadsheet runs as a formula (OWASP „CSV injection“): when its first character after spaces, tabs
    and line breaks is = + - or @, an apostrophe goes in front; plain numbers such as -3 or -0,5 stay numbers.
    Taken over from MyDL ``spreadsheetSafe`` (``NOTICE.md``)."""
    return "'" + text if _FORMULA.match(text) and not _NUMBER.fullmatch(text) else text


class Column:
    """One column of the file: its name and kind (``text``, ``zahl``, ``datum``, ``zeitpunkt``, ``uhrzeit``) with
    decimal places and currency of a number."""

    def __init__(self, name, kind='text', places=0, currency=''):
        self.name, self.kind, self.places, self.currency = name, kind, places, currency


def _clean(text, limit=MAX_TEXT):
    """Text for a cell or a fact: no control characters but line breaks, at most ``limit`` characters."""
    return ''.join(c if c.isprintable() or c in '\n\t' else ' ' for c in str(text))[:limit]


def _booking_columns(fixed):
    """The columns of the bookings: every column of the table with its name, typed as the reading reads it."""
    rules = {rule['col']: rule for rule in fixed.body['columns']}
    found = []
    for index, name in enumerate(fixed.names):
        rule = rules.get(index + 1) or {'kind': 'text'}
        kind = rule['kind']
        if kind == 'money':
            found.append(Column(name, 'zahl', 2, rule.get('currency') or ''))
        elif kind == 'number':
            found.append(Column(name, 'zahl', int(rule['scale'])))
        elif kind in ('date', 'instant'):
            found.append(Column(name, 'datum'))
        elif kind == 'time':
            found.append(Column(name, 'uhrzeit'))
        else:
            found.append(Column(name))
    return found, [rules.get(index + 1, {}).get('kind', 'text') for index in range(len(fixed.names))]


def _booking_cells(kinds, row):
    """One booking as cells: a value the reading read (amount, day, time), else the text of the file."""
    cells = []
    for index, kind in enumerate(kinds):
        text = row['cells'][index]
        n, day, _, minute, _ = row['values'].get(index + 1, (None,) * 5)
        value = None
        if kind == 'money' and n is not None:
            value = Decimal(n).scaleb(-2)
        elif kind == 'number' and n is not None:
            value = n  # whole units; the column's places make the number (``_number``)
        elif kind in ('date', 'instant') and day is not None:
            value = date.fromisoformat(day)
            if minute is not None:
                value = datetime.combine(value, time(minute // 60, minute % 60))
        elif kind == 'time' and minute is not None:
            value = time(minute // 60, minute % 60)
        cells.append(value if value is not None else (text or None))
    return cells


def _number(column, value):
    """A number cell as an exact Decimal: whole units of a number column, an amount already as Decimal."""
    if type(value) is int:
        return Decimal(value).scaleb(-column.places)
    return value


def _rounded(fraction, unit, places):
    """An exact fraction ``[p, q]`` of whole units of ``10**-unit`` (cents: 2) rounded half away from zero to
    ``places``, as the words of the answer round it (``rechnen.text``)."""
    exact = (Decimal(fraction[0]) / Decimal(fraction[1])).scaleb(-unit)
    return exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- The result from the add-on


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _text(value, limit=MAX_TEXT):
    return type(value) is str and len(value) <= limit


def _result(ergebnis):
    """``(columns, rows)`` of the add-on's result in its checked form: ``{'spalten': [{'name', 'art' ('text' or
    'zahl'), 'stellen', 'runden', 'waehrung'}], 'zeilen': [[text, {'wert': [p, q]} or None per column]]}``. A
    number is an exact fraction in whole units of ``10**-stellen`` as ``rechnen`` gives it (cents: 2), shown with
    ``runden`` places (at least ``stellen``, its default); TableError (400) for anything else."""
    if type(ergebnis) is not dict or set(ergebnis) != {'spalten', 'zeilen'}:
        raise TableError(_FORM, 400)
    spalten, zeilen = ergebnis['spalten'], ergebnis['zeilen']
    if type(spalten) is not list or not 1 <= len(spalten) <= MAX_RESULT_COLUMNS:
        raise TableError(_FORM, 400)
    if type(zeilen) is not list or len(zeilen) > MAX_RESULT_ROWS:
        raise TableError(_FORM, 400)
    columns, units = [], []
    for spalte in spalten:
        if (
            type(spalte) is not dict
            or not set(spalte) <= {'name', 'art', 'stellen', 'runden', 'waehrung'}
            or not _text(spalte.get('name'), 200)
            or spalte.get('art') not in ('text', 'zahl')
            or not _whole(spalte.get('stellen', 0), 0, MAX_PLACES)
            or not _whole(spalte.get('runden', spalte.get('stellen', 0)), spalte.get('stellen', 0), MAX_PLACES)
            or spalte.get('waehrung', '') not in ('', *CURRENCIES)
        ):
            raise TableError(_FORM, 400)
        unit = spalte.get('stellen', 0)
        units.append(unit)
        columns.append(Column(_clean(spalte['name'], 200), spalte['art'], spalte.get('runden', unit),
                              spalte.get('waehrung', '')))  # fmt: skip
    rows = []
    for zeile in zeilen:
        if type(zeile) is not list or len(zeile) != len(columns):
            raise TableError(_FORM, 400)
        cells = []
        for column, unit, cell in zip(columns, units, zeile):
            if cell is None:
                cells.append(None)
            elif type(cell) is str and len(cell) <= MAX_TEXT:
                cells.append(_clean(cell))
            elif (
                column.kind == 'zahl'
                and type(cell) is dict
                and set(cell) == {'wert'}
                and type(cell['wert']) is list
                and len(cell['wert']) == 2
                and all(type(part) is int and abs(part) < 10**30 for part in cell['wert'])
                and cell['wert'][1] > 0
            ):
                cells.append(_rounded(cell['wert'], unit, column.places))
            else:
                raise TableError(_FORM, 400)
        rows.append(cells)
    return columns, rows


def _facts(angaben):
    """The add-on's lines for „Angaben“ (title, period, filters, calculation): ``[[label, text]]``."""
    if type(angaben) not in (list, tuple) or len(angaben) > MAX_FACTS:
        raise TableError(_FORM, 400)
    found = []
    for item in angaben:
        if type(item) not in (list, tuple) or len(item) != 2 or not _text(item[0], 60) or not _text(item[1]):
            raise TableError(_FORM, 400)
        found.append((_clean(item[0], 60), _clean(item[1])))
    return found


def file_name(base, now, ending):
    """„Umsatz nach Wochentag – Stand 2026-12-14 14-02.xlsx“: what Windows forbids becomes „_“."""
    stem = re.sub(r'[\\/:*?"<>|]+', '_', _clean(base, MAX_NAME).replace('\n', ' ').replace('\t', ' ')).strip(' .')
    return f'{stem or "Tabelle"} – Stand {now:%Y-%m-%d %H-%M}.{ending}'


# ---------------------------------------------------------------- Parts on disk


class _Parts:
    """The bytes of a download, in parts of ``files.PART_BYTES`` in its own folder (``files.write_part``: protected
    in a protected profile). A stream for the writers: ``write``, ``tell``, ``flush``; it cannot seek, so the zip of
    an Excel file is written straight through."""

    def __init__(self, place):
        self.place = place
        self.size = 0
        self.count = 0
        self._buffer = bytearray()

    def write(self, data):
        self._buffer += data
        self.size += len(data)
        while len(self._buffer) >= files.PART_BYTES:
            self._part(files.PART_BYTES)
        return len(data)

    def _part(self, count):
        files.write_part(self.place / f'{self.count:04d}', bytes(self._buffer[:count]))
        del self._buffer[:count]
        self.count += 1

    def tell(self):
        return self.size

    def flush(self):
        pass

    def close(self):
        if self._buffer or not self.count:
            self._part(len(self._buffer))


def _csv(sink, columns, rows):
    """CSV for German spreadsheets: BOM, semicolons, decimal comma, CRLF."""
    text = io.StringIO()
    writer = csv.writer(text, delimiter=';', lineterminator='\r\n')
    sink.write('﻿'.encode())
    writer.writerow([safe(column.name) for column in columns])
    for cells in rows:
        writer.writerow([_csv_cell(column, cell) for column, cell in zip(columns, cells)])
        if text.tell() >= _CSV_BUFFER:
            sink.write(text.getvalue().encode())
            text.seek(0)
            text.truncate()
    sink.write(text.getvalue().encode())


def _csv_cell(column, cell):
    if cell is None:
        return ''
    if type(cell) is str:
        return safe(cell)
    if isinstance(cell, datetime):
        return f'{cell:%d.%m.%Y %H:%M}'
    if isinstance(cell, date):
        return f'{cell:%d.%m.%Y}'
    if isinstance(cell, time):
        return f'{cell:%H:%M}'
    return format(_number(column, cell), 'f').replace('.', ',')


def _xlsx(sink, sheet, columns, rows, facts):
    """An Excel file with the sheet ``sheet`` and „Angaben“; everything stays in memory until it is packed into
    ``sink`` (``in_memory``: no temporary file)."""
    import xlsxwriter

    book = xlsxwriter.Workbook(sink, {
        'in_memory': True,
        'strings_to_formulas': False,
        'strings_to_numbers': False,
        'strings_to_urls': False,
    })  # fmt: skip
    bold = book.add_format({'bold': True})
    formats = {}

    def number_format(column):
        key = ('zahl', column.places, column.currency)
        if key not in formats:
            code = '#,##0' + ('.' + '0' * column.places if column.places else '')
            symbol = CURRENCIES.get(column.currency)
            formats[key] = book.add_format({'num_format': f'{code} "{symbol}"' if symbol else code})
        return formats[key]

    day = book.add_format({'num_format': 'dd.mm.yyyy'})
    moment = book.add_format({'num_format': 'dd.mm.yyyy hh:mm'})
    clock = book.add_format({'num_format': 'hh:mm'})
    page = book.add_worksheet(sheet)
    page.freeze_panes(1, 0)
    for index, column in enumerate(columns):
        page.write_string(0, index, column.name, bold)
        page.set_column(index, index, min(40, max(10, len(column.name) + 2)))
    line = 0
    for line, cells in enumerate(rows, start=1):
        for index, (column, cell) in enumerate(zip(columns, cells)):
            if cell is None:
                continue
            if type(cell) is str:
                page.write_string(line, index, cell)
            elif isinstance(cell, datetime):
                page.write_datetime(line, index, cell, moment)
            elif isinstance(cell, date):
                page.write_datetime(line, index, datetime.combine(cell, time()), day)
            elif isinstance(cell, time):
                page.write_datetime(line, index, cell, clock)
            else:
                page.write_number(line, index, float(_number(column, cell)), number_format(column))
    notes = book.add_worksheet('Angaben')
    notes.set_column(0, 0, 22)
    notes.set_column(1, 1, 80)
    for index, (label, text) in enumerate([('Angabe', 'Wert'), *facts(line)]):
        notes.write_string(index, 0, label, bold if index == 0 else None)
        notes.write_string(index, 1, text, bold if index == 0 else None)
    book.close()


# ---------------------------------------------------------------- The job


def start(table, owner, scope, form, umfang, *, auswahl=None, ergebnis=None, angaben=(), titel='', stop=None):
    """Start writing a download of ``table`` (a ``store.Table`` after ``reading``) for ``owner`` and ``scope``
    (add-on, Vorhaben): ``form`` 'csv' or 'xlsx', ``umfang`` 'ergebnis' (the add-on's finished ``ergebnis``) or
    'buchungen' (the rows of ``auswahl``, its groups aside). ``angaben`` are the add-on's lines for „Angaben“,
    ``titel`` names the file. ``stop()`` gives a sentence when the job may no longer go on (permission). Returns the
    job (``jobs.Job``); TableError for a wrong form or too many rows."""
    if form not in FORMATS or umfang not in SCOPES or not _text(titel, 200):
        raise TableError(_FORM, 400)
    facts = _facts(angaben)
    fixed = table.fixed()
    if umfang == 'ergebnis':
        columns, result = _result(ergebnis)
        total, auswahl_id = len(result), ''
    else:
        if type(auswahl) is not dict:
            raise TableError(_FORM, 400)
        seen = table.overview({key: value for key, value in auswahl.items() if key != 'gruppen'})
        auswahl, total, auswahl_id = seen['auswahl'], seen['anzahl'], seen['auswahl_id']
        columns, kinds = _booking_columns(fixed)
    if form == 'xlsx' and total > MAX_SHEET_ROWS:
        raise TableError(TOO_MANY, 413)
    if form == 'xlsx' and total * len(columns) > MAX_XLSX_CELLS:
        raise TableError(TOO_BIG, 413)
    now = datetime.now()
    base = titel or (fixed.name.rsplit('.', 1)[0] + (' – Buchungen' if umfang == 'buchungen' else ''))
    name = file_name(base, now, form)

    def described(rows):
        return [
            *facts,
            ('Datei', fixed.name),
            *([('Blatt', fixed.sheet)] if fixed.sheet else []),
            ('Zeilen', f'{rows:,}'.replace(',', '.')),
            ('Stand', f'{now:%d.%m.%Y, %H:%M}'),
            ('Fassung der Datei', fixed.revision),
            ('Lesart', fixed.identity),
            *([('Auswahl', auswahl_id)] if auswahl_id else []),
        ]

    def bookings(job):
        after = done = 0
        while True:
            if job.cancelled():
                raise Cancelled()
            try:
                found = table.bookings(fixed, auswahl, after, CHUNK)
            except TableError as error:
                if error.status in (404, 409):
                    raise TableError(CHANGED, 409) from None
                raise
            if not found:
                return
            for row in found:
                yield _booking_cells(kinds, row)
            done += len(found)
            after = found[-1]['pos']
            job.report(rows=done)

    def work(job):
        if not job.turn.enter():
            raise store.Waiting()
        place = folder() / job.id
        with _lock:
            _writing.add(job.id)
        try:
            job.report('writing', 0, 0, total)
            rows = result if umfang == 'ergebnis' else bookings(job)
            sink = _Parts(place)
            if form == 'csv':
                _csv(sink, columns, rows)
            else:
                _xlsx(sink, SHEETS[umfang], columns, rows, described)
            sink.close()
            if job.cancelled():  # while the file was packed
                raise Cancelled()
            job.report(rows=total)
            return {'name': name, 'type': FORMATS[form], 'size': sink.size, 'parts': sink.count}
        except BaseException:
            shutil.rmtree(place, ignore_errors=True)
            raise
        finally:
            with _lock:
                _writing.discard(job.id)
            job.turn.leave()

    tidy()
    return jobs.start(owner, scope, 'export', name, work, stop=stop, table=fixed.table)


def opened(job):
    """The finished download of ``job`` (an ``export`` job that is done): ``(name, media type, size, parts)``, the
    parts read one after another; TableError (404) when its file is gone."""
    place = folder() / job.id
    result = job.result
    paths = [place / f'{index:04d}' for index in range(result['parts'])]
    if not all(path.is_file() for path in paths):
        raise TableError(_GONE, 404)
    return result['name'], result['type'], result['size'], (files.read_part(path) for path in paths)


def tidy():
    """Downloads no job holds any more go: those of jobs forgotten, cancelled or refused, and at the start all."""
    place = folder()
    if not place.is_dir():
        return
    kept = jobs.kept('export')
    with _lock:
        kept |= _writing
    for path in place.iterdir():
        if path.name not in kept:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
