"""Die Folien planen: Titel-, Text-, Tabellen-, Diagramm- und Schlussfolie, nichts läuft über den Rand.

Gerechnet wird in Punkt auf einer Folie von 960 × 540. Was nicht auf eine Folie passt, geht auf die nächste.
"""

from __future__ import annotations

from datetime import date

from myai.filemaker import layout, values
from myai.filemaker.spec import MAX_SLIDES, SpecError, numeric, total

WIDTH, HEIGHT = 960, 540
LEFT, ROOM = 48, 864
BODY_TOP, BODY_HEIGHT = 130, 370
BULLET_SIZE, BULLET_LINE, BULLET_GAP = 20, 26, 8
TABLE_SIZE, TABLE_LINE, TABLE_PAD = 14, 17, 9
MAX_OUTPUT_SLIDES = 2 * MAX_SLIDES
INDENT = 22


def title_size(title):
    for size in (30, 26, 22):
        if len(layout.wrap(title, size, ROOM, True)) <= (2 if size > 22 else 3):
            return size
    return 20


def _bullet_height(level, text):
    lines = layout.wrap(text, BULLET_SIZE, ROOM - 24 - INDENT * level)
    return len(lines) * BULLET_LINE + BULLET_GAP, lines


def _bullet_pages(bullets):
    pages, page, height = [], [], 0
    for level, text in bullets:
        tall, lines = _bullet_height(level, text)
        if tall > BODY_HEIGHT:
            # A single point longer than a slide goes on in pieces.
            size = max(1, int((BODY_HEIGHT - BULLET_GAP) // BULLET_LINE))
            for start in range(0, len(lines), size):
                if page:
                    pages.append(page)
                page, height = [(level, ' '.join(lines[start : start + size]))], size * BULLET_LINE
            continue
        if page and height + tall > BODY_HEIGHT:
            pages.append(page)
            page, height = [], 0
        page.append((level, text))
        height += tall
    if page:
        pages.append(page)
    return pages


def table_text(table):
    """The table as German words: header, rows, the sum row (or None), and whether each column is a number."""
    columns = table['columns']
    header = [column['name'] for column in columns]
    rows = [[_shown(column, value) for column, value in zip(columns, row)] for row in table['rows']]
    sums = None
    if table['totals'] and rows:
        sums = [''] * len(columns)
        label = next((i for i in range(len(columns)) if i not in table['totals']), None)
        if label is not None:
            sums[label] = 'Summe'
        for index in table['totals']:
            sums[index] = values.shown(columns[index]['type'], total(table, index), columns[index]['currency'])
    return header, rows, sums, [numeric(column) for column in columns]


def _shown(column, value):
    if isinstance(value, str) or value is None:
        return value or ''
    return values.shown('date' if isinstance(value, date) else column['type'], value, column['currency'])


def _table_pages(header, rows, sums, widths):
    """Rows per slide, each row with its wrapped lines; the header repeats on every slide."""

    def tall(cells, bold=False):
        lines = layout.table_row_lines(cells, widths, TABLE_SIZE, bold, most=8)
        return max(len(part) for part in lines) * TABLE_LINE + TABLE_PAD, lines

    head_height, head_lines = tall(header, True)
    pages, page, height = [], [], head_height
    entries = [(row, False) for row in rows] + ([(sums, True)] if sums else [])
    for row, bold in entries:
        row_height, lines = tall(row, bold)
        if page and height + row_height > BODY_HEIGHT:
            pages.append(page)
            page, height = [], head_height
        page.append((lines, row_height, bold))
        height += row_height
    pages.append(page)
    return head_lines, head_height, pages


def plan(spec, look):
    """The slides of ``spec``, in the order shown."""
    slides = [{'type': 'title', 'title': spec['title'], 'subtitle': spec['subtitle'] or _today()}]
    for item in spec['slides']:
        parts = []
        if item['bullets'] or not (item['table'] or item['chart']):
            parts.extend({'type': 'text', 'bullets': page} for page in _bullet_pages(item['bullets']) or [[]])
        if item['table']:
            header, rows, sums, right = table_text(item['table'])
            widths = layout.shares(header, rows + ([sums] if sums else []), ROOM, TABLE_SIZE, padding=16)
            head_lines, head_height, pages = _table_pages(header, rows, sums, widths)
            parts.extend(
                {
                    'type': 'table',
                    'head': head_lines,
                    'head_height': head_height,
                    'rows': page,
                    'widths': widths,
                    'right': right,
                }
                for page in pages
            )
        if item['chart']:
            parts.append({'type': 'chart', 'chart': item['chart']})
        for number, part in enumerate(parts, 1):
            title = item['title'] if len(parts) == 1 else f'{item["title"]} ({number}/{len(parts)})'
            slides.append({**part, 'title': title, 'notes': item['notes'] if number == 1 else ''})
        if len(slides) > MAX_OUTPUT_SLIDES:
            raise SpecError(f'Das ergäbe mehr als {MAX_OUTPUT_SLIDES} Folien. Kürze Punkte und Tabellen.')
    if closing := spec['closing']:
        slides.append({'type': 'closing', 'title': closing['title'], 'subtitle': closing['text'], 'notes': ''})
    return slides


def _today():
    return values.shown('date', date.today())
