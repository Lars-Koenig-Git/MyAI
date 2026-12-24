"""Excel-Tabellen (XlsxWriter): echte Zahlen, Daten und Summenformeln mit gespeichertem Ergebnis.

Text bleibt Text: ``write_string`` schreibt nie eine Formel, und eine Zelle, die mit ``= + - @`` beginnt, bekommt dazu
das Zeichen, das Excel beim späteren Bearbeiten davon abhält, daraus eine zu machen. Die einzigen Formeln sind unsere
Summen.
"""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO

from myai.filemaker.values import NUMERIC
from myai.filemaker.layout import ACCENT
from myai.filemaker.spec import total

_FORMULA_STARTS = ('=', '+', '-', '@', '\t')
_CURRENCY = {
    'EUR': '#,##0.00 [$€-407]',
    'USD': '#,##0.00 [$$-409]',
    'GBP': '#,##0.00 [$£-809]',
    'CHF': '#,##0.00 "CHF"',
}


def _number_format(column, cells):
    kind = column['type']
    if kind == 'currency':
        return _CURRENCY[column['currency']]
    if kind == 'date':
        return 'dd.mm.yyyy'
    places = max((max(0, -value.normalize().as_tuple().exponent) for value in cells if value is not None), default=0)
    places = min(places, 6)
    if kind == 'percent':
        return ('0.' + '0' * min(places, 2) if places else '0') + ' %'
    return '#,##0.' + '0' * places if places else '#,##0'


def _width(column, cells):
    longest = len(column['name'])
    for value in cells[:500]:
        longest = max(longest, len(value) if isinstance(value, str) else 14 if value is not None else 0)
    return min(60, max(10, longest + 3))


def _letters(index):
    letters = ''
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def build(spec, look):
    import xlsxwriter

    output = BytesIO()
    options = {'in_memory': True, 'strings_to_formulas': False, 'strings_to_numbers': False, 'strings_to_urls': False}
    with xlsxwriter.Workbook(output, options) as book:
        base = {'font_name': look.get('schrift') or 'Calibri', 'font_size': 11, 'valign': 'top'}
        book.formats[0].set_font_name(base['font_name'])
        cache = {}

        def style(**extra):
            key = tuple(sorted(extra.items()))
            if key not in cache:
                cache[key] = book.add_format({**base, **extra})
            return cache[key]

        head = style(bold=True, font_color='#FFFFFF', bg_color=f'#{ACCENT}', text_wrap=True)
        head_right = style(bold=True, font_color='#FFFFFF', bg_color=f'#{ACCENT}', text_wrap=True, align='right')
        book.set_properties({'title': spec['title'], 'author': 'MyAI'})
        used = set()
        for sheet in spec['sheets']:
            name = sheet['name']
            if name.casefold() == 'history':
                name += ' '
            while name.casefold() in used:
                name = f'{name[:28]} {len(used)}'
            used.add(name.casefold())
            page = book.add_worksheet(name)
            _sheet(page, sheet, style, head, head_right)
            page.fit_to_pages(1, 0)
            page.set_paper(9)
            if look.get('kopf'):
                page.set_header('&L' + look['kopf'].replace('&', '&&'))
            footer = ('&L' + look['fuss'].replace('&', '&&') if look.get('fuss') else '') + '&RSeite &P von &N'
            page.set_footer(footer)
    return output.getvalue()


def _sheet(page, sheet, style, head, head_right):
    columns, rows = sheet['columns'], sheet['rows']
    cells = [[row[index] for row in rows] for index in range(len(columns))]
    formats = []
    for index, column in enumerate(columns):
        number = column['type'] != 'text'
        formats.append(style(num_format=_number_format(column, cells[index])) if number else style(text_wrap=True))
        page.set_column(index, index, _width(column, cells[index]))
        page.write_string(0, index, column['name'], head_right if column['type'] in NUMERIC else head)
    quoted = style(text_wrap=True, quote_prefix=True)
    for number, row in enumerate(rows, 1):
        for index, value in enumerate(row):
            kind = columns[index]['type']
            if value is None:
                continue
            if isinstance(value, str):
                page.write_string(
                    number,
                    index,
                    value,
                    quoted if value.startswith(_FORMULA_STARTS) else formats[index] if kind == 'text' else style(),
                )
            elif isinstance(value, date):
                page.write_datetime(number, index, datetime(value.year, value.month, value.day), formats[index])
            else:
                page.write_number(
                    number, index, float(value) / 100 if kind == 'percent' else float(value), formats[index]
                )
    page.freeze_panes(1, 0)
    if rows:
        page.autofilter(0, 0, len(rows), len(columns) - 1)
    if not sheet['totals'] or not rows:
        return
    line = len(rows) + 1
    label = next((i for i in range(len(columns)) if i not in sheet['totals']), None)
    if label is not None:
        page.write_string(line, label, 'Summe', style(bold=True, top=1))
    for index in sheet['totals']:
        letter = _letters(index)
        number = _number_format(columns[index], cells[index])
        page.write_formula(
            line,
            index,
            f'=SUM({letter}2:{letter}{line})',
            style(num_format=number, bold=True, top=1),
            float(total(sheet, index)),
        )
