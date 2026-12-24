"""Textbreite und Umbruch nach den Maßen von Helvetica, Farben und das Verteilen auf Folien."""

from __future__ import annotations

from functools import lru_cache
import unicodedata

INK, MUTED, ACCENT, SOFT, LINE = '1F2933', '6B7280', '2F5D8A', 'EEF2F7', 'D1D5DB'
SERIES = ('2F5D8A', 'E08A2E', '3E8E5A', '9A5FB5', 'C4475A')

# Adobe Font Metrics of Helvetica and Helvetica-Bold, in 1/1000 of the size, for the characters 32 to 126.
_REGULAR = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556,
    556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833,
    722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556,
    556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334,
    260, 334, 584,
)  # fmt: skip
_BOLD = (
    278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556,
    556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833,
    722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611,
    556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389,
    280, 389, 584,
)  # fmt: skip
_OTHERS = {'€': 556, '–': 556, '—': 1000, '„': 333, '“': 333, '”': 333, '‚': 222, '‘': 222, '’': 222, '•': 350,
           '…': 1000, '°': 400, '§': 556, 'ß': 611}  # fmt: skip


@lru_cache(4096)
def char_width(char, bold=False):
    table = _BOLD if bold else _REGULAR
    code = ord(char)
    if 32 <= code <= 126:
        return table[code - 32]
    if char in _OTHERS:
        return _OTHERS[char]
    base = unicodedata.normalize('NFD', char)[0]
    if 32 <= ord(base) <= 126:
        return table[ord(base) - 32]
    return 1000 if unicodedata.east_asian_width(char) in 'WF' else 600


def width(text, size, bold=False):
    return sum(char_width(char, bold) for char in text) * size / 1000


def fitting(text, size, room, bold=False):
    """How many characters of ``text`` fit into ``room``."""
    left = room * 1000 / size
    for index, char in enumerate(text):
        left -= char_width(char, bold)
        if left < 0:
            return index
    return len(text)


def wrap(text, size, room, bold=False):
    """The lines of ``text`` in ``room`` points; a word longer than a line is cut."""
    lines = []
    for paragraph in str(text).split('\n'):
        line = ''
        for word in paragraph.split():
            candidate = f'{line} {word}' if line else word
            if width(candidate, size, bold) <= room:
                line = candidate
                continue
            if line:
                lines.append(line)
            while len(word) > 1 and (cut := max(1, fitting(word, size, room, bold))) < len(word):
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        lines.append(line)
    return lines or ['']


def fit(text, size, room, bold=False):
    """``text`` on one line of ``room`` points, ending in „…“ if it does not fit."""
    text = ' '.join(str(text).split())
    if width(text, size, bold) <= room:
        return text
    return text[: fitting(text, size, room - width('…', size, bold), bold)].rstrip() + '…'


def shares(header, rows, room, size=11, padding=10):
    """The widths of the columns of a table in ``room``: as wide as their content asks, none below a fifth of even."""
    count = len(header)
    wanted = []
    for index in range(count):
        longest = max([width(header[index], size, True), *(width(row[index], size) for row in rows[:200])])
        wanted.append(min(longest + padding, room / 2 if count > 1 else room))
    even = room / count
    total = sum(wanted)
    if total <= room:
        return [value + (room - total) / count for value in wanted]
    floor = min(even, room / count * 0.6)
    scaled = [max(floor, value * room / total) for value in wanted]
    factor = room / sum(scaled)
    return [value * factor for value in scaled]


def table_row_lines(cells, widths, size, bold=False, padding=10, most=None):
    lines = [wrap(cell, size, max(20, width_ - padding), bold) for cell, width_ in zip(cells, widths)]
    if most:
        lines = [part[:most - 1] + [fit(' '.join(part[most - 1 :]), size, max(20, w - padding), bold)] if len(part) > most else part
                 for part, w in zip(lines, widths)]  # fmt: skip
    return lines
