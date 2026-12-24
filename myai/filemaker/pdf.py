"""PDF aus den Blöcken von ``spec``: A4, Helvetica (WinAnsi: Deutsch und Euro), Kopf, Fuß und Logo des Projekts.

Der Text bleibt Text (durchsuchbar, kopierbar). Zeichen, die diese Schrift nicht kennt (z. B. Emojis), werden zu „?“;
``build`` sagt, wie viele es waren.
"""

from __future__ import annotations

from datetime import date
import math
import zlib

from myai.filemaker import layout, pictures, slides, values

PAGE_W, PAGE_H = 595.28, 841.89
MARGIN = 62
ROOM = PAGE_W - 2 * MARGIN
TOP, BOTTOM = PAGE_H - 70, 64
_PLAIN = str.maketrans({'−': '-', '→': '->', '←': '<-', '≥': '>=', '≤': '<=', '✓': 'x', '✔': 'x', ' ': ' ', '‑': '-'})


class _Doc:
    def __init__(self, look):
        self.look = look
        self.pages = []
        self.missing = 0
        self.ops = None
        self.y = 0
        self.new_page()

    # ---- drawing ----

    def encode(self, value):
        value = str(value).translate(_PLAIN)
        data = value.encode('cp1252', 'replace')
        self.missing += data.count(b'?') - value.count('?')
        return (
            data.replace(b'\\', b'\\\\')
            .replace(b'(', b'\\(')
            .replace(b')', b'\\)')
            .replace(b'\r', b' ')
            .replace(b'\n', b' ')
        )

    def text(self, x, y, value, size, font='F1', color=layout.INK):
        r, g, b = (int(color[i : i + 2], 16) / 255 for i in (0, 2, 4))
        self.ops.append(
            f'{r:.3f} {g:.3f} {b:.3f} rg BT /{font} {size} Tf {x:.2f} {y:.2f} Td ('.encode('ascii')
            + self.encode(value)
            + b') Tj ET'
        )

    def fill(self, x, y, w, h, color):
        r, g, b = (int(color[i : i + 2], 16) / 255 for i in (0, 2, 4))
        self.ops.append(f'{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f'.encode('ascii'))

    def line(self, points, color=layout.LINE, thickness=0.6):
        r, g, b = (int(color[i : i + 2], 16) / 255 for i in (0, 2, 4))
        first, *rest = points
        path = f'{first[0]:.2f} {first[1]:.2f} m ' + ' '.join(f'{x:.2f} {y:.2f} l' for x, y in rest)
        self.ops.append(f'{r:.3f} {g:.3f} {b:.3f} RG {thickness} w {path} S'.encode('ascii'))

    def wedge(self, cx, cy, radius, start, end, color):
        r, g, b = (int(color[i : i + 2], 16) / 255 for i in (0, 2, 4))
        path = f'{cx:.2f} {cy:.2f} m '
        steps = max(1, math.ceil((end - start) / (math.pi / 2)))
        size = (end - start) / steps
        kappa = 4 / 3 * math.tan(size / 4)
        angle = start
        x, y = cx + radius * math.cos(angle), cy + radius * math.sin(angle)
        path += f'{x:.2f} {y:.2f} l '
        for _ in range(steps):
            following = angle + size
            x2, y2 = cx + radius * math.cos(following), cy + radius * math.sin(following)
            path += (
                f'{x - kappa * radius * math.sin(angle):.2f} {y + kappa * radius * math.cos(angle):.2f} '
                f'{x2 + kappa * radius * math.sin(following):.2f} {y2 - kappa * radius * math.cos(following):.2f} '
                f'{x2:.2f} {y2:.2f} c '
            )
            angle, x, y = following, x2, y2
        self.ops.append(f'{r:.3f} {g:.3f} {b:.3f} rg {path}h f'.encode('ascii'))

    # ---- flow ----

    def new_page(self):
        self.ops = []
        self.pages.append(self.ops)
        self.y = TOP

    def need(self, height):
        """Start a new page unless ``height`` points are left (a page that is still empty takes anything)."""
        if self.y - height < BOTTOM and self.y < TOP:
            self.new_page()
            return True
        return False

    def gap(self, height):
        if self.y < TOP:
            self.y -= height

    def paragraph(self, runs, size=10.5, leading=15, indent=0, after=7, marker=None, color=layout.INK, font=None):
        lines = _wrap_runs(runs, size, ROOM - indent)
        for number, line in enumerate(lines):
            self.need(leading)
            self.y -= leading
            if marker and number == 0:
                self.text(MARGIN + indent - 14, self.y, marker, size, color=layout.ACCENT)
            x = MARGIN + indent
            for value, bold in line:
                self.text(x, self.y, value, size, font or ('F2' if bold else 'F1'), color)
                x += layout.width(value, size, bold)
        self.y -= after

    def heading(self, level, value):
        size = {1: 15, 2: 13, 3: 11.5}[level]
        lines = layout.wrap(value, size, ROOM, True)
        self.need(len(lines) * (size + 5) + 46)  # never alone at the foot of a page
        self.gap(8)
        for line in lines:
            self.y -= size + 4
            self.text(MARGIN, self.y, line, size, 'F2', layout.ACCENT)
        self.y -= 6

    def table(self, table):
        header, rows, sums, right = slides.table_text(table)
        size, leading, pad = 9.5, 12, 4
        widths = layout.shares(header, rows + ([sums] if sums else []), ROOM, size, padding=12)

        def measure(cells, bold=False):
            lines = layout.table_row_lines(cells, widths, size, bold, padding=10, most=30)
            return lines, max(len(part) for part in lines) * leading + 2 * pad

        def draw(lines, height, *, fill=None, color=layout.INK, bold=False):
            if fill:
                self.fill(MARGIN, self.y - height, ROOM, height, fill)
            x = MARGIN
            for part, width, is_right in zip(lines, widths, right):
                for index, line in enumerate(part):
                    at = x + width - 5 - layout.width(line, size, bold) if is_right else x + 5
                    self.text(at, self.y - pad - (index + 1) * leading + 3, line, size, 'F2' if bold else 'F1', color)
                x += width
            self.y -= height
            self.line([(MARGIN, self.y), (MARGIN + ROOM, self.y)])

        head_lines, head_height = measure(header, True)

        def head():
            draw(head_lines, head_height, fill=layout.ACCENT, color='FFFFFF', bold=True)

        first = measure(rows[0])[1] if rows else 0
        self.need(head_height + first)
        head()
        entries = [(row, False) for row in rows] + ([(sums, True)] if sums else [])
        for index, (row, bold) in enumerate(entries):
            lines, height = measure(row, bold)
            if self.need(height):
                head()
            draw(lines, height, fill=layout.SOFT if bold or index % 2 else None, bold=bold)
        self.y -= 12

    def chart(self, chart):
        height = 220
        self.need(height + (22 if chart['title'] else 0))
        if chart['title']:
            self.y -= 16
            self.text(MARGIN, self.y, layout.fit(chart['title'], 11, ROOM, True), 11, 'F2')
            self.y -= 6
        top = self.y
        base = top - height
        colors = layout.SERIES
        if chart['type'] == 'pie':
            self._pie(chart, MARGIN + 90, base + height / 2, 85, colors)
        else:
            self._axes(chart, base, height - 30, colors)
        self.y = base - 14

    def _legend(self, x, y, names, colors):
        for index, name in enumerate(names):
            self.fill(x, y - index * 14, 8, 8, colors[index % len(colors)])
            self.text(x + 13, y - index * 14, layout.fit(name, 9, 200), 9)

    def _pie(self, chart, cx, cy, radius, colors):
        amounts = chart['series'][0]['values']
        whole = sum(amounts)
        angle = math.pi / 2
        for index, amount in enumerate(amounts):
            if whole and amount:
                following = angle - 2 * math.pi * amount / whole
                self.wedge(cx, cy, radius, following, angle, colors[index % len(colors)])
                angle = following
        labels = [f'{label}: {_amount(chart, value)}' for label, value in zip(chart['labels'], amounts)]
        # A long legend takes a second column.
        for column, start in enumerate(range(0, len(labels), 14)):
            self._legend(cx + radius + 30 + column * 130, cy + radius - 12, labels[start : start + 14],
                         colors[start % len(colors):] + colors[: start % len(colors)])  # fmt: skip

    def _axes(self, chart, base, height, colors):
        every = [value for series in chart['series'] for value in series['values']]
        low, high = min(0, *every), max(0, *every)
        span = high - low or 1
        step = _nice(span / 4)
        low = math.floor(low / step) * step
        high = math.ceil(high / step) * step
        span = high - low or step
        left = MARGIN + 48
        width = ROOM - 48
        base += 24

        def y(value):
            return base + (value - low) / span * height

        value = low
        while value <= high + step / 2:
            self.line([(left, y(value)), (left + width, y(value))], thickness=0.4)
            label = _amount(chart, value)
            self.text(left - 6 - layout.width(label, 8), y(value) - 3, label, 8, color=layout.MUTED)
            value += step
        slot = width / len(chart['labels'])
        for index, label in enumerate(chart['labels']):
            shown = layout.fit(label, 8, slot - 3)
            self.text(
                left + index * slot + (slot - layout.width(shown, 8)) / 2, base - 13, shown, 8, color=layout.MUTED
            )
        for number, series in enumerate(chart['series']):
            color = colors[number % len(colors)]
            if chart['type'] == 'line':
                points = [(left + (i + 0.5) * slot, y(v)) for i, v in enumerate(series['values'])]
                if len(points) > 1:
                    self.line(points, color, 1.8)
                for x, at in points:
                    self.fill(x - 2.5, at - 2.5, 5, 5, color)
            else:
                bar = slot * 0.7 / len(chart['series'])
                for i, v in enumerate(series['values']):
                    x = left + i * slot + slot * 0.15 + number * bar
                    self.fill(x, min(y(0), y(v)), bar, abs(y(v) - y(0)), color)
        self.line([(left, y(0)), (left + width, y(0))], layout.MUTED, 0.8)
        if len(chart['series']) > 1:
            x = left
            for number, series in enumerate(chart['series']):
                name = layout.fit(series['name'] or f'Reihe {number + 1}', 9, 120)
                self.fill(x, base - 26, 8, 8, colors[number % len(colors)])
                self.text(x + 12, base - 26, name, 9)
                x += 24 + layout.width(name, 9)

    # ---- the file ----

    def finish(self, title):
        image = None
        logo = self.look.get('logo')
        if logo:
            image = pictures.pdf_image(logo)
        for number, ops in enumerate(self.pages, 1):
            self.ops = ops
            head = self.look.get('kopf')
            if head:
                self.text(MARGIN, PAGE_H - 42, layout.fit(head, 10, ROOM - 170, True), 10, 'F2')
            if image:
                scale = min(150 / logo['width'], 36 / logo['height'], 1)
                w, h = logo['width'] * scale, logo['height'] * scale
                ops.append(
                    f'q {w:.2f} 0 0 {h:.2f} {PAGE_W - MARGIN - w:.2f} {PAGE_H - 26 - h:.2f} cm /Im1 Do Q'.encode()
                )
            if self.look.get('fuss'):
                self.text(MARGIN, 34, layout.fit(self.look['fuss'], 8.5, ROOM - 90), 8.5, color=layout.MUTED)
            page = f'Seite {number} von {len(self.pages)}'
            self.text(PAGE_W - MARGIN - layout.width(page, 8.5), 34, page, 8.5, color=layout.MUTED)
        return _assemble(self.pages, title, self.encode, image, logo)


def _amount(chart, value):
    text = values.shown('number', values.parse('number', round(value, 2)))
    return f'{text} {chart["unit"]}' if chart['unit'] else text


def _nice(raw):
    power = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


def _wrap_runs(runs, size, room):
    """Lines of ``[(text, bold)]`` pieces that fit ``room``."""
    lines, line, used = [], [], 0.0
    for value, bold in runs:
        for index, word in enumerate(value.split(' ')):
            piece = (' ' if index else '') + word
            if not piece:
                continue
            wide = layout.width(piece, size, bold)
            if line and used + wide > room and piece.strip():
                lines.append(line)
                line, used, piece = [], 0.0, word
                wide = layout.width(piece, size, bold)
            if wide > room:
                while len(piece) > 1 and (cut := max(1, layout.fitting(piece, size, room, bold))) < len(piece):
                    lines.append([(piece[:cut], bold)])
                    piece = piece[cut:]
                wide = layout.width(piece, size, bold)
            if not line:
                piece = piece.lstrip()
                wide = layout.width(piece, size, bold)
            line.append((piece, bold))
            used += wide
    if line:
        lines.append(line)
    return lines or [[('', False)]]


def _assemble(pages, title, encode, image, logo):
    objects = []

    def add(body):
        objects.append(body)
        return len(objects)

    catalog, tree = add(b''), add(b'')
    fonts = [
        add(f'<< /Type /Font /Subtype /Type1 /BaseFont /{name} /Encoding /WinAnsiEncoding >>'.encode())
        for name in ('Helvetica', 'Helvetica-Bold', 'Courier')
    ]
    picture = None
    if image:
        head, data = image
        picture = add(
            f'<< /Type /XObject /Subtype /Image /Width {logo["width"]} /Height {logo["height"]} {head} /Length {len(data)} >>\nstream\n'.encode()
            + data
            + b'\nendstream'
        )
    resources = '/Font << ' + ' '.join(f'/F{i + 1} {ref} 0 R' for i, ref in enumerate(fonts)) + ' >>'
    if picture:
        resources += f' /XObject << /Im1 {picture} 0 R >>'
    kids = []
    for ops in pages:
        data = zlib.compress(b'\n'.join(ops))
        content = add(f'<< /Length {len(data)} /Filter /FlateDecode >>\nstream\n'.encode() + data + b'\nendstream')
        kids.append(
            add(
                f'<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Resources << {resources} >> '
                f'/Contents {content} 0 R >>'.encode()
            )
        )
    objects[catalog - 1] = f'<< /Type /Catalog /Pages {tree} 0 R /Lang (de-DE) >>'.encode()
    objects[tree - 1] = f'<< /Type /Pages /Kids [{" ".join(f"{k} 0 R" for k in kids)}] /Count {len(kids)} >>'.encode()
    # A title as UTF-16 keeps every character.
    info = add(b'<< /Title <FEFF' + title.encode('utf-16-be').hex().encode() + b'> /Producer (MyAI) >>')
    out = bytearray(b'%PDF-1.7\n%\xe2\xe3\xcf\xd3\n')
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f'{number} 0 obj\n'.encode() + body + b'\nendobj\n'
    start = len(out)
    out += f'xref\n0 {len(objects) + 1}\n0000000000 65535 f \n'.encode()
    out += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets)
    out += f'trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{start}\n%%EOF\n'.encode()
    return bytes(out)


def build(spec, look):
    """``(bytes, pages, characters the font lacks)``."""
    doc = _Doc(look)
    doc.paragraph([(spec['title'], True)], size=22, leading=28, after=4, font='F2')
    subtitle = spec['subtitle'] or values.shown('date', date.today())
    doc.paragraph([(subtitle, False)], size=10.5, after=16, color=layout.MUTED)
    number = 0
    for block in spec['blocks']:
        kind = block[0]
        number = number + 1 if kind == 'bullet' and block[3] else 0
        if kind == 'heading':
            doc.heading(block[1], block[2])
        elif kind == 'para':
            doc.paragraph(block[1])
        elif kind == 'code':
            doc.paragraph([(block[1], False)], size=9, leading=12, after=0, font='F3')
        elif kind == 'bullet':
            level = block[1]
            marker = f'{number}.' if block[3] else '•' if level == 0 else '–'
            doc.paragraph(block[2], indent=16 + 16 * level, after=3, marker=marker)
        elif kind == 'table':
            doc.gap(4)
            doc.table(block[1])
        elif kind == 'chart':
            doc.gap(4)
            doc.chart(block[1])
    data = doc.finish(spec['title'])
    return data, len(doc.pages), doc.missing
