"""Aus geprüften Angaben die Datei bauen: Bytes, Dateiname und eine kleine Vorschau für die Karte."""

from __future__ import annotations

import re
import unicodedata

from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES
from myai.filemaker import docx, layout, pdf, pptx, slides, xlsx
from myai.filemaker.spec import KIND_NAMES, SpecError

MIME = {
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'pdf': 'application/pdf',
}
_PREVIEW_ROWS, _PREVIEW_COLUMNS, _PREVIEW_LINES = 5, 6, 9
_RESERVED = re.compile(r'(?:CON|PRN|AUX|NUL|COM\d|LPT\d)(?:\.|\Z)', re.I)


def filename(title, kind):
    """A file name every system takes, with the title's umlauts."""
    text = unicodedata.normalize('NFC', title)
    text = ''.join(' ' if char in '<>:"/\\|?*' or unicodedata.category(char)[0] == 'C' else char for char in text)
    text = ' '.join(text.split()).strip('. ')[:80].rstrip('. ') or KIND_NAMES[kind]
    if _RESERVED.match(text):
        text = f'_{text}'
    return f'{text}.{kind}'


def build(spec, look):
    """``(bytes, preview, note)``; note: what the person should know, or ''."""
    kind = spec['kind']
    note = ''
    if kind == 'xlsx':
        data = xlsx.build(spec, look)
        preview = _table_preview(spec)
    elif kind == 'pptx':
        data = pptx.build(spec, look)
        preview = _slide_preview(spec, look)
    else:
        preview = _page_preview(spec)
        if kind == 'docx':
            data = docx.build(spec, look)
        else:
            data, pages, missing = pdf.build(spec, look)
            preview['pages'] = pages
            if missing:
                note = f'{missing} Zeichen (z. B. Emojis) kann das PDF nicht zeigen; dort steht „?“.'
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise SpecError('Die Datei wäre größer als 10 MB. Nimm weniger Zeilen oder teile sie auf.')
    return data, preview, note


def _cut(value, most=60):
    return value if len(value) <= most else value[: most - 1] + '…'


def _table_preview(spec):
    sheet = spec['sheets'][0]
    header, rows, sums, right = slides.table_text(sheet)
    shown = rows[:_PREVIEW_ROWS]
    cut = lambda row: [_cut(cell, 30) for cell in row[:_PREVIEW_COLUMNS]]  # noqa: E731
    return {
        'type': 'table',
        'header': cut(header),
        'rows': [cut(row) for row in shown],
        'sum': cut(sums) if sums else None,
        'right': right[:_PREVIEW_COLUMNS],
        'count': len(rows),
        'columns': len(header),
        'sheets': len(spec['sheets']),
    }


def _slide_preview(spec, look):
    planned = slides.plan(spec, look)
    return {
        'type': 'slides',
        'title': _cut(spec['title'], 120),
        'subtitle': _cut(planned[0]['subtitle'], 120),
        'count': len(planned),
        'titles': [_cut(slide['title']) for slide in planned[1:7]],
    }


def _page_preview(spec):
    lines = []
    for block in spec['blocks']:
        if block[0] == 'heading':
            lines.append({'text': _cut(block[2], 80), 'head': True})
        elif block[0] in ('para', 'bullet'):
            text = ''.join(part for part, _ in (block[1] if block[0] == 'para' else block[2]))
            for line in layout.wrap(('• ' if block[0] == 'bullet' else '') + text, 10, 440)[:3]:
                lines.append({'text': _cut(line, 100), 'head': False})
        elif block[0] == 'table':
            header = ' · '.join(column['name'] for column in block[1]['columns'])
            lines.append({'text': _cut(f'Tabelle: {header}', 100), 'head': False})
        elif block[0] == 'chart':
            lines.append({'text': _cut(f'Diagramm: {block[1]["title"]}', 100), 'head': False})
        if len(lines) >= _PREVIEW_LINES:
            break
    return {'type': 'page', 'title': _cut(spec['title'], 120), 'lines': lines[:_PREVIEW_LINES]}
