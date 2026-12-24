"""Read one sheet of a table file and prepare it (14a): the one way, in a thread or in the child process.

``build`` is what both places run, with the same readers and ``prepare.prepare``: in the server's thread (phone,
Windows, tests) and in ``myai.tables.worker`` (the PC). It imports nothing of the database or the application, so that
the child process starts quickly and holds nothing else.
"""

from . import prepare as preparing
from .prepare import TableError

# Elements of one Excel sheet: a cell has two or three (c, v or is and t), formatted text more; with the cell budget
# of ``prepare`` this bounds what a sheet full of something else costs. The PC's budget (``prepare.PC``) has four times
# the cells and so about four times the elements.
MAX_ELEMENTS = 10_000_000
PC_ELEMENTS = 40_000_000
# Unpacked Excel sheets on the PC (A3, provisional): 888,000 rows × 9 are about 260 MB.
PC_SHEET_BYTES = 512 * 1024 * 1024


def rows(kind, data, sheet, check=None, *, max_elements=None, budget='normal'):
    """``(line, [cells])`` of one sheet: the CSV record number, or the Excel row number and the cells by column.
    ``check()`` runs while an Excel file is read, also where no row comes."""
    if kind == 'csv':
        from myai.engine.csv_reader import iter_csv_rows

        yield from enumerate(iter_csv_rows(data), start=1)
        return
    from myai.engine.xlsx_reader import TooWide, iter_xlsx_table

    pc = budget == 'pc'
    try:
        yield from iter_xlsx_table(
            data,
            sheet,
            max_columns=preparing.MAX_COLUMNS,
            max_elements=max_elements or (PC_ELEMENTS if pc else MAX_ELEMENTS),
            check=check,
            max_chars=preparing.limit(budget, 'chars'),
            max_sheet_bytes=PC_SHEET_BYTES if pc else None,
        )
    except TooWide:
        raise TableError(
            f'Die Tabelle hat mehr als {preparing.MAX_COLUMNS} Spalten. So viele lassen sich noch nicht öffnen.'
        ) from None


def _number(value):
    return f'{value:,}'.replace(',', '.')


def unreadable(kind, error, budget='normal'):
    """The sentence for a file the reader gave up on (``error``), naming the limit it met where there is one."""
    from myai.engine import xlsx_reader
    from myai.engine.text_decode import AmbiguousEncoding

    if isinstance(error, AmbiguousEncoding):
        return TableError(str(error))
    said = str(error)
    if said == 'CSV field too large':
        return TableError(
            'Ein Feld dieser CSV-Datei ist zu lang (mehr als 131.072 Zeichen). So lange Felder lassen sich nicht als '
            'Tabelle öffnen.'
        )
    if said == 'CSV record too large':
        return TableError('Eine Zeile dieser CSV-Datei ist zu lang (mehr als 524.288 Zeichen).')
    if said == 'Ambiguous CSV delimiter':
        return TableError('Die Spalten dieser CSV-Datei sind nicht eindeutig getrennt. Bitte mit Semikolon speichern.')
    if said in ('Worksheet too large', 'Worksheet section too large'):
        return TableError('Die Tabelle ist zu groß für die Vorschau: Das Blatt enthält zu viel.')
    if said == 'Shared strings too long':
        return TableError(
            'In dieser Excel-Datei steht mehr Text, als sich öffnen lässt (mehr als '
            f'{_number(preparing.limit(budget, "chars"))} Zeichen).'
        )
    if said == 'Shared strings too large':
        return TableError(
            'In dieser Excel-Datei steht mehr Text, als sich öffnen lässt (entpackt mehr als '
            f'{xlsx_reader.MAX_SHARED_XML // 2**20} MB).'
        )
    if said == 'Worksheets oversized':
        size = PC_SHEET_BYTES if budget == 'pc' else xlsx_reader.MAX_SHEETS_BYTES
        return TableError(
            f'Die Blätter dieser Excel-Datei sind entpackt größer als {size // 2**20} MB. So große Tabellen lassen sich '
            'noch nicht öffnen.'
        )
    if said == 'Workbook metadata too large':
        return TableError(
            f'Diese Excel-Datei hat zu viele Formate oder Verweise (mehr als {xlsx_reader.MAX_XML // 2**20} MB). So '
            'lässt sie sich nicht als Tabelle öffnen.'
        )
    word = 'CSV-Datei' if kind == 'csv' else 'Excel-Datei'
    return TableError(f'Diese {word} lässt sich nicht als Tabelle lesen. Sie ist beschädigt oder anders aufgebaut.')


def sheets(kind, data):
    """The visible sheets ``[(title, key)]``; a CSV file has one."""
    if kind == 'csv':
        return [(None, '')]
    from myai.engine.xlsx_reader import xlsx_sheets

    try:
        return xlsx_sheets(data)
    except ValueError as error:
        raise unreadable(kind, error) from None


def build(kind, data, sheet, target, opener, *, watch, meta, budget='normal', part=None):
    """Prepare sheet ``sheet`` of ``data`` into ``target`` (``prepare.prepare``): ``{'rows', 'columns'}``. A file
    the reader gives up on raises TableError with its sentence (``unreadable``)."""
    found = rows(kind, data, sheet, watch, budget=budget)
    try:
        return preparing.prepare(
            found,
            target,
            opener,
            cancel=watch,
            meta=meta,
            budget=budget,
            part=part,
        )
    except (TableError, preparing.Cancelled):
        raise
    except (ValueError, ArithmeticError) as error:
        raise unreadable(kind, error, budget) from None
