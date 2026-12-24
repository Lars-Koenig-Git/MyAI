"""Die geordneten Angaben des Modells prüfen und vereinheitlichen.

``normalize(raw, sources)`` liefert, was die Bauer lesen; alles Unklare endet in ``SpecError`` mit einem deutschen Satz,
mit dem das Modell nachbessern kann. ``sources`` liefert echte Daten: ``table(from)`` und ``document(id)``.

Ergebnis: ``{kind, title, subtitle, sheets|slides|blocks, closing}``. Eine Tabelle ist
``{columns: [{name, type, currency}], rows: [[Wert]], totals: [Spaltenindex]}``; Werte sind Decimal, ``date``, ``str``
oder None. Ein Diagramm ist ``{type, title, labels, series: [{name, values: [float]}], unit}``.
"""

from __future__ import annotations

from decimal import Decimal
import json
import re

from myai.filemaker import values
from myai.filemaker.values import NUMERIC, TYPES

KINDS = ('xlsx', 'pptx', 'docx', 'pdf')
KIND_NAMES = {'xlsx': 'Excel-Tabelle', 'pptx': 'Folien', 'docx': 'Word-Datei', 'pdf': 'PDF'}
CHARTS = ('bar', 'line', 'pie')
MAX_SPEC_CHARS = 200_000
MAX_TITLE = 160
MAX_SHEETS = 10
MAX_XLSX_ROWS = 20_000
MAX_XLSX_COLUMNS = 40
MAX_DOC_ROWS = 5_000
MAX_DOC_COLUMNS = 10
MAX_SLIDE_ROWS = 200
MAX_SLIDE_COLUMNS = 8
MAX_SLIDES = 40
MAX_BULLETS = 60
MAX_BULLET = 600
MAX_CELL = 2_000
MAX_SECTIONS = 80
MAX_SECTION_TEXT = 30_000
MAX_NOTES = 3_000
MAX_DOCUMENT = 500_000
MAX_LABELS = 30
MAX_SERIES = 5


class SpecError(ValueError):
    """Was nicht passt, als Satz für die Person und das Modell.

    ``foreign``: Der Satz kann Namen aus einer gelesenen Datei nennen und geht nur als fremder Inhalt an das Modell.
    """

    foreign = False


def _object(value, where, keys):
    if not isinstance(value, dict):
        raise SpecError(f'{where}: erwartet ein Objekt mit {", ".join(sorted(keys))}.')
    unknown = sorted(str(key) for key in value if key not in keys)
    if unknown:
        raise SpecError(f'{where}: unbekannte Angabe „{unknown[0]}“. Erlaubt sind {", ".join(sorted(keys))}.')
    return value


def _list(value, where, most, least=0):
    if value is None:
        value = []
    if not isinstance(value, list):
        raise SpecError(f'{where}: erwartet eine Liste.')
    if len(value) > most:
        raise SpecError(f'{where}: höchstens {most:,} Einträge, hier sind es {len(value):,}.'.replace(',', '.'))
    if len(value) < least:
        raise SpecError(f'{where}: mindestens {least} Eintrag.')
    return value


def _text(value, where, most, required=False):
    if value is None:
        value = ''
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise SpecError(f'{where}: erwartet Text.')
    text = values.clean(value).strip()
    if required and not text:
        raise SpecError(f'{where} fehlt.')
    if len(text) > most:
        raise SpecError(f'{where}: höchstens {most} Zeichen, hier sind es {len(text)}. Kürze oder teile den Text.')
    return text


def _line(value, where, most=MAX_TITLE, required=False):
    return ' '.join(_text(value, where, most, required).split())


def _columns(raw, where, most):
    columns = []
    for index, item in enumerate(_list(raw, f'{where}, Spalten', most, 1), 1):
        if isinstance(item, str):
            item = {'name': item}
        _object(item, f'{where}, Spalte {index}', {'name', 'type', 'currency'})
        kind = item.get('type') or 'text'
        if kind not in TYPES:
            raise SpecError(f'{where}, Spalte {index}: Art „{kind}“ gibt es nicht. Erlaubt: {", ".join(TYPES)}.')
        currency = item.get('currency') or 'EUR'
        if currency not in ('EUR', 'USD', 'GBP', 'CHF'):
            raise SpecError(f'{where}, Spalte {index}: Währung {currency!r} gibt es nicht (EUR, USD, GBP, CHF).')
        name = _line(item.get('name'), f'{where}, Spalte {index}, Name', 120, True)
        columns.append({'name': name, 'type': kind, 'currency': currency})
    if len({column['name'] for column in columns}) != len(columns):
        raise SpecError(f'{where}: Spaltennamen müssen verschieden sein.')
    return columns


def _rows(raw, columns, where, most):
    rows = []
    for number, row in enumerate(_list(raw, f'{where}, Zeilen', most), 1):
        if not isinstance(row, list) or len(row) > len(columns):
            raise SpecError(
                f'{where}, Zeile {number}: erwartet eine Liste mit höchstens {len(columns)} Werten (je Spalte einen).'
            )
        cells = []
        for column, value in zip(columns, [*row, *[None] * (len(columns) - len(row))]):
            try:
                cell = values.parse(column['type'], value, currency=column['currency'])
            except values.Unreadable:
                word = {'number': 'eine Zahl', 'currency': 'ein Geldbetrag', 'percent': 'ein Prozentwert'}
                raise SpecError(
                    f'{where}, Zeile {number}, Spalte „{column["name"]}“: „{str(value)[:60]}“ ist kein(e) '
                    f'{word.get(column["type"], "Datum (JJJJ-MM-TT oder TT.MM.JJJJ)")}.'
                ) from None
            if isinstance(cell, str) and len(cell) > MAX_CELL:
                raise SpecError(f'{where}, Zeile {number}: höchstens {MAX_CELL} Zeichen je Zelle.')
            cells.append(cell)
        rows.append(cells)
    return rows


def _totals(raw, columns, where):
    found = []
    for name in _list(raw, f'{where}, Summen', len(columns)):
        index = next((i for i, column in enumerate(columns) if column['name'] == name), None)
        if index is None or columns[index]['type'] not in ('number', 'currency'):
            raise SpecError(f'{where}: Summe für „{name}“ geht nicht. Nimm den Namen einer Zahlen- oder Geldspalte.')
        found.append(index)
    return found


def _table(raw, where, sources, max_rows, max_columns):
    _object(raw, where, {'name', 'columns', 'rows', 'totals', 'from'})
    if raw.get('from') is not None:
        if raw.get('rows') or raw.get('columns'):
            raise SpecError(f'{where}: entweder „from“ (echte Daten) oder eigene Spalten und Zeilen, nicht beides.')
        wanted = _object(raw['from'], f'{where}, from', {'file', 'sheet', 'columns'})
        table = sources.table(wanted, max_rows=max_rows, max_columns=max_columns)
        columns, rows = table['columns'], table['rows']
    else:
        columns = _columns(raw.get('columns'), where, max_columns)
        rows = _rows(raw.get('rows'), columns, where, max_rows)
    return {'columns': columns, 'rows': rows, 'totals': _totals(raw.get('totals'), columns, where)}


def _chart(raw, where, sources):
    _object(raw, where, {'type', 'title', 'labels', 'series', 'unit', 'from'})
    kind = raw.get('type') or 'bar'
    if kind not in CHARTS:
        raise SpecError(f'{where}: Diagrammart „{kind}“ gibt es nicht. Erlaubt: bar, line, pie.')
    title = _line(raw.get('title'), f'{where}, Titel')
    unit = _line(raw.get('unit'), f'{where}, Einheit', 20)
    if raw.get('from') is not None:
        if raw.get('labels') or raw.get('series'):
            raise SpecError(f'{where}: entweder „from“ (echte Daten) oder eigene labels und series, nicht beides.')
        wanted = _object(raw['from'], f'{where}, from', {'file', 'sheet', 'labels', 'values', 'operation'})
        labels, series, found_unit = sources.chart(wanted, max_labels=MAX_LABELS, max_series=MAX_SERIES)
        unit = unit or found_unit
    else:
        labels = [
            _line(label, f'{where}, Beschriftung', 80) for label in _list(raw.get('labels'), where, MAX_LABELS, 1)
        ]
        series = []
        for index, item in enumerate(_list(raw.get('series'), f'{where}, Reihen', MAX_SERIES, 1), 1):
            _object(item, f'{where}, Reihe {index}', {'name', 'values'})
            numbers = _list(item.get('values'), f'{where}, Reihe {index}', MAX_LABELS)
            if len(numbers) != len(labels):
                raise SpecError(f'{where}, Reihe {index}: {len(labels)} Werte nötig, hier sind es {len(numbers)}.')
            parsed = []
            for value in numbers:
                try:
                    number = values.parse('number', value)
                except values.Unreadable:
                    raise SpecError(f'{where}, Reihe {index}: „{str(value)[:60]}“ ist keine Zahl.') from None
                parsed.append(float(number or 0))
            series.append({'name': _line(item.get('name'), f'{where}, Name der Reihe', 80), 'values': parsed})
    if kind == 'pie' and (len(series) != 1 or any(value < 0 for value in series[0]['values'])):
        raise SpecError(f'{where}: Ein Kreisdiagramm braucht genau eine Reihe ohne negative Werte.')
    if not labels:
        raise SpecError(f'{where}: keine Daten für das Diagramm.')
    return {'type': kind, 'title': title, 'labels': labels, 'series': series, 'unit': unit}


def _bullets(raw, where):
    found = []
    for item in _list(raw, f'{where}, Punkte', MAX_BULLETS):
        level = 0
        if isinstance(item, dict):
            _object(item, f'{where}, Punkt', {'text', 'level'})
            level = item.get('level') or 0
            if level not in (0, 1):
                raise SpecError(f'{where}: „level“ ist 0 oder 1.')
            item = item.get('text')
        text = _line(item, f'{where}, Punkt', MAX_BULLET)
        if text:
            found.append((level, text.lstrip('-•* ').strip() or text))
    return found


def _untitled_twice(chart, heading):
    """A chart right under a heading with the same words shows them once."""
    if chart['title'].casefold() == heading.casefold():
        chart['title'] = ''
    return chart


def _slides(raw, sources):
    slides = []
    for index, item in enumerate(_list(raw, 'Folien', MAX_SLIDES, 1), 1):
        where = f'Folie {index}'
        _object(item, where, {'title', 'bullets', 'table', 'chart', 'notes'})
        slide = {
            'title': _line(item.get('title'), f'{where}, Titel', MAX_TITLE, True),
            'bullets': _bullets(item.get('bullets'), where),
            'notes': _text(item.get('notes'), f'{where}, Notizen', MAX_NOTES),
            'table': None,
            'chart': None,
        }
        if item.get('table') is not None:
            slide['table'] = _table(item['table'], f'{where}, Tabelle', sources, MAX_SLIDE_ROWS, MAX_SLIDE_COLUMNS)
        if item.get('chart') is not None:
            slide['chart'] = _untitled_twice(_chart(item['chart'], f'{where}, Diagramm', sources), slide['title'])
        slides.append(slide)
    return slides


_HEADING = re.compile(r'(#{1,6})\s+(.*)\Z')
_BULLET = re.compile(r'(\s*)(?:[-*•+]|(\d{1,3})[.)])\s+(.*)\Z')
_BOLD = re.compile(r'\*\*(.+?)\*\*|__(.+?)__')
# Each pattern ends its search early, so that a long text full of open marks costs no more than any other.
_LINK = re.compile(r'!?\[([^\[\]]*)\]\([^)\[]*\)')
_MARKS = re.compile(r'(?<![\w*])[*_`](?=\S)(.{1,200}?)(?<=\S)[*_`](?![\w*])')


def runs(text):
    """``[(text, bold)]`` of one line of markdown; links keep their words, addresses and pictures go."""
    text = _LINK.sub(r'\1', text)
    found, position = [], 0
    for match in _BOLD.finditer(text):
        found.append((text[position : match.start()], False))
        found.append((match.group(1) or match.group(2), True))
        position = match.end()
    found.append((text[position:], False))
    return [(_MARKS.sub(r'\1', part), bold) for part, bold in found if part]


def _cells(line):
    return [cell.strip() for cell in line.strip().strip('|').split('|')]


def markdown_blocks(text):
    """Blöcke eines Textes in einfachem Markdown: Überschriften, Absätze, Listen, Pipe-Tabellen, Code."""
    blocks, lines, index, fenced = [], values.clean(text).split('\n'), 0, False
    paragraph = []

    def flush():
        if paragraph:
            blocks.append(('para', runs(' '.join(paragraph))))
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith('```'):
            flush()
            fenced = not fenced
        elif fenced:
            blocks.append(('code', line))
        elif not stripped:
            flush()
        elif match := _HEADING.match(stripped):
            flush()
            blocks.append(('heading', min(3, len(match[1])), ''.join(part for part, _ in runs(match[2]))))
        elif stripped.startswith('|') and index + 1 < len(lines) and set(lines[index + 1].strip()) <= set('|-: '):
            flush()
            head = _cells(stripped)[:MAX_DOC_COLUMNS]
            rows = []
            index += 2
            while index < len(lines) and lines[index].strip().startswith('|'):
                cells = _cells(lines[index])[: len(head)]
                rows.append([''.join(p for p, _ in runs(cell)) for cell in cells] + [None] * (len(head) - len(cells)))
                index += 1
            columns = [{'name': name or ' ', 'type': 'text', 'currency': 'EUR'} for name in head]
            blocks.append(('table', {'columns': columns, 'rows': rows[:MAX_DOC_ROWS], 'totals': []}))
            continue
        elif match := _BULLET.match(line):
            flush()
            level = min(2, len(match[1].expandtabs(4)) // 2)
            blocks.append(('bullet', level, runs(match[3]), match[2] is not None))
        elif stripped.startswith('>'):
            flush()
            blocks.append(('para', runs(stripped.lstrip('> '))))
        else:
            paragraph.append(stripped)
        index += 1
    flush()
    return blocks


def _sections(raw, sources):
    blocks = []
    for index, item in enumerate(_list(raw, 'Abschnitte', MAX_SECTIONS), 1):
        where = f'Abschnitt {index}'
        _object(item, where, {'heading', 'text', 'table', 'chart'})
        heading = _line(item.get('heading'), f'{where}, Überschrift')
        if heading:
            blocks.append(('heading', 1, heading))
        blocks.extend(markdown_blocks(_text(item.get('text'), f'{where}, Text', MAX_SECTION_TEXT)))
        if item.get('table') is not None:
            blocks.append(('table', _table(item['table'], f'{where}, Tabelle', sources, MAX_DOC_ROWS, MAX_DOC_COLUMNS)))
        if item.get('chart') is not None:
            chart = _chart(item['chart'], f'{where}, Diagramm', sources)
            blocks.append(('chart', _untitled_twice(chart, heading)))
    return blocks


def _sheets(raw, sources):
    sheets, names = [], set()
    total = 0
    for index, item in enumerate(_list(raw, 'Blätter', MAX_SHEETS, 1), 1):
        where = f'Blatt {index}'
        _object(item, where, {'name', 'columns', 'rows', 'totals', 'from'})
        name = re.sub(r'[\[\]:*?/\\]', ' ', _line(item.get('name'), f'{where}, Name', 60)) or f'Blatt {index}'
        name = name.strip().strip("'")[:31] or f'Blatt {index}'
        while name.casefold() in names:
            name = f'{name[:27]} ({index})'
        names.add(name.casefold())
        table = _table(item, where, sources, MAX_XLSX_ROWS, MAX_XLSX_COLUMNS)
        total += len(table['rows'])
        if total > MAX_XLSX_ROWS:
            raise SpecError(f'Höchstens {MAX_XLSX_ROWS:,} Zeilen je Excel-Datei.'.replace(',', '.'))
        sheets.append({'name': name, **table})
    return sheets


_ALLOWED = {
    'xlsx': {'kind', 'title', 'sheets'},
    'pptx': {'kind', 'title', 'subtitle', 'slides', 'closing'},
    'docx': {'kind', 'title', 'subtitle', 'sections', 'document'},
    'pdf': {'kind', 'title', 'subtitle', 'sections', 'document'},
}


def normalize(raw, sources):
    if not isinstance(raw, dict):
        raise SpecError('Die Angaben sind kein Objekt. Sende kind, title und den Inhalt.')
    if len(json.dumps(raw, ensure_ascii=False, default=str)) > MAX_SPEC_CHARS:
        raise SpecError(
            f'Die Angaben sind zu lang (höchstens {MAX_SPEC_CHARS:,} Zeichen). Nimm große Tabellen mit „from“ '
            'direkt aus der Datei oder teile den Auftrag.'.replace(',', '.')
        )
    kind = raw.get('kind')
    if kind not in KINDS:
        raise SpecError('„kind“ muss xlsx, pptx, docx oder pdf sein.')
    _object(raw, f'Angaben für {KIND_NAMES[kind]}', _ALLOWED[kind])
    title, document = raw.get('title'), None
    if kind in ('docx', 'pdf') and raw.get('document') is not None:
        own_title, document = sources.document(raw['document'])
        title = title or own_title[:MAX_TITLE]
    result = {
        'kind': kind,
        'title': _line(title, 'Titel', MAX_TITLE, True),
        'subtitle': _line(raw.get('subtitle'), 'Untertitel', 200),
    }
    if kind == 'xlsx':
        result['sheets'] = _sheets(raw.get('sheets'), sources)
    elif kind == 'pptx':
        result['slides'] = _slides(raw.get('slides'), sources)
        closing = raw.get('closing')
        if closing is not None:
            _object(closing, 'Schlussfolie', {'title', 'text'})
            closing = {
                'title': _line(closing.get('title'), 'Schlussfolie, Titel', MAX_TITLE, True),
                'text': _line(closing.get('text'), 'Schlussfolie, Text', 300),
            }
        result['closing'] = closing
    else:
        blocks = _sections(raw.get('sections'), sources)
        if document is not None:
            blocks = markdown_blocks(document) + blocks
        if not blocks:
            raise SpecError('Kein Inhalt: Gib „sections“ (mit heading, text, table, chart) oder „document“ an.')
        result['blocks'] = blocks
    return result


def total(table, index):
    """Die Summe einer Zahlenspalte als Decimal (leere Zellen zählen nicht)."""
    return sum((row[index] for row in table['rows'] if isinstance(row[index], Decimal)), Decimal(0))


def numeric(column):
    return column['type'] in NUMERIC
