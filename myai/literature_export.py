"""Export einer Literatursammlung (Literatur 3): BibTeX, RIS and CSV, built here from the stored works.

No network and no other service: only what the collection holds. The files carry the description of each
work and the person's own note. Abstracts stay out of all three: they are other people's text, mostly under
copyright, and a list of references does not need them. What the chat model said about a work (kind of
study, how far it can be trusted, how well it fits the question) is in the CSV only, in columns that say so.

Titles, names and journals are foreign text. Each format gets them so that no character can end a field,
start a new entry or, in a spreadsheet, become a formula.

A retracted work keeps its place in the list, clearly marked: „RETRACTED: “ before the title (as publishers
mark such works, so it shows in every program and every printed list) and a note; in the CSV its own column.
"""

import csv
import io
import re
import unicodedata

FORMATS = {
    'bibtex': ('bib', 'application/x-bibtex; charset=utf-8'),
    'ris': ('ris', 'application/x-research-info-systems; charset=utf-8'),
    'csv': ('csv', 'text/csv; charset=utf-8'),
}
_RETRACTED = 'RETRACTED: '
_PREPRINT_NOTE = 'Preprint, not peer reviewed'
_RETRACTED_NOTE = 'Retracted'
_LATEX = {
    '\\': r'\textbackslash{}',
    '{': r'\{',
    '}': r'\}',
    '%': r'\%',
    '&': r'\&',
    '$': r'\$',
    '#': r'\#',
    '_': r'\_',
    '^': r'\^{}',
    '~': r'\~{}',
}
_VERBATIM = {'\\': '%5C', '{': '%7B', '}': '%7D'}
_STOP = {'a', 'an', 'the', 'of', 'on', 'in', 'and', 'for', 'to', 'der', 'die', 'das', 'ein', 'eine', 'und', 'von', 'zur', 'zum'}  # fmt: skip
_FORMULA = ('=', '+', '-', '@', '\t', '\r', '\n')


def _one_line(value):
    """Text as one line of printable characters."""
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in str(value or '')).split())


def _title(work):
    title = _one_line(work['title'])
    if work['retracted'] and not title.casefold().startswith('retracted'):
        return _RETRACTED + title
    return title


def _notes(work):
    return [text for flag, text in ((work['retracted'], _RETRACTED_NOTE), (work['preprint'], _PREPRINT_NOTE)) if flag]


def _pages(work, dash):
    first, last = _one_line(work['first_page']), _one_line(work['last_page'])
    return f'{first}{dash}{last}' if first and last and first != last else first


def _address(work):
    return work['doi'] or work['free_url']


def file_name(project_name, fmt):
    """„Literatur – Projektname.bib“ with only letters, digits, spaces and a few signs."""
    name = ''.join(c for c in _one_line(project_name) if c.isalnum() or c in ' -_.')[:60].strip(' .')
    return f'Literatur {name}.{FORMATS[fmt][0]}' if name else f'Literatur.{FORMATS[fmt][0]}'


# BibTeX ----------------------------------------------------------------------------------------------------


def _latex(value):
    return ''.join(_LATEX.get(c, c) for c in _one_line(value))


def _verbatim(value):
    """A DOI or an address as it is: programs read these fields letter by letter, so „_“ and „%“ stay.

    Only the three characters that could end the field or the entry are written the way an address
    writes them anyway.
    """
    return ''.join(_VERBATIM.get(c, c) for c in _one_line(value))


def _ascii(value):
    folded = unicodedata.normalize('NFKD', str(value).replace('ß', 'ss').replace('ø', 'o').replace('æ', 'ae'))
    return re.sub(r'[^a-z0-9]', '', folded.encode('ascii', 'ignore').decode().lower())


def _key(work, taken):
    """„muller2023fasting“: first author's last name, year, first telling word of the title; unique in the file."""
    names = work['authors']
    author = _ascii(_one_line(names[0]).split(' ')[-1]) if names else ''
    words = [_ascii(word) for word in re.split(r'\W+', work['title'])]
    word = next((item for item in words if len(item) > 2 and item not in _STOP), '')
    base = (author or 'work') + (str(work['year']) if work['year'] else '') + word[:20]
    key, number = base, 1
    while key in taken:
        number += 1
        key = f'{base}{number}'
    taken.add(key)
    return key


def _bibtex_name(name):
    name = _latex(name)
    # A name BibTeX would split or turn around (a comma, the word „and“) stays whole inside braces.
    return '{' + name + '}' if ',' in name or re.search(r'(?i)(?:^|\s)and(?:\s|$)', name) else name


def bibtex(works):
    entries, taken = [], set()
    for work in works:
        names = [_bibtex_name(name) for name in work['authors'] if _one_line(name)]
        if names and work['more_authors']:
            names.append('others')
        published = 'howpublished' if work['preprint'] else 'journal'
        fields = [
            ('author', ' and '.join(names)),
            ('title', _latex(_title(work))),
            (published, _latex(work['journal'])),
            ('year', str(work['year']) if work['year'] else ''),
            ('volume', _latex(work['volume'])),
            ('number', _latex(work['issue'])),
            ('pages', _latex(_pages(work, '--'))),
            ('doi', _verbatim(work['doi'].removeprefix('https://doi.org/'))),
            ('url', _verbatim(_address(work))),
            # ``note`` is printed in a list of references; the person's own note is not meant for that.
            ('note', _latex('. '.join(_notes(work)))),
            ('annote', _latex(work['note'])),
        ]
        body = ',\n'.join(f'  {name} = {{{value}}}' for name, value in fields if value)
        kind = 'misc' if work['preprint'] else 'article'
        entries.append(f'@{kind}{{{_key(work, taken)},\n{body}\n}}\n')
    return '\n'.join(entries)


# RIS -------------------------------------------------------------------------------------------------------


def _ris_name(name):
    """„Last, First“ as RIS wants it; a name that already has a comma or is one word stays."""
    name = _one_line(name)
    if ',' in name or ' ' not in name:
        return name
    first, last = name.rsplit(' ', 1)
    return f'{last}, {first}'


def ris(works):
    lines = []
    for work in works:
        rows = [('TY', 'UNPB' if work['preprint'] else 'JOUR')]
        rows += [('AU', _ris_name(name)) for name in work['authors'] if _one_line(name)]
        first, last = _one_line(work['first_page']), _one_line(work['last_page'])
        rows += [
            ('TI', _title(work)),
            ('JO', _one_line(work['journal'])),
            ('PY', str(work['year']) if work['year'] else ''),
            ('VL', _one_line(work['volume'])),
            ('IS', _one_line(work['issue'])),
            ('SP', first),
            ('EP', last if last != first else ''),
            ('DO', work['doi'].removeprefix('https://doi.org/')),
            ('UR', _address(work)),
        ]
        rows += [('N1', text) for text in _notes(work)]
        if work['more_authors']:
            rows.append(('N1', 'More authors than listed here'))
        rows.append(('N1', _one_line(work['note'])))
        # One tag per line; a line break inside a value would start a new tag, so every value is one line.
        lines += [f'{tag}  - {value}' for tag, value in rows if value]
        lines += ['ER  - ', '']
    return '\r\n'.join(lines)


# CSV -------------------------------------------------------------------------------------------------------

_COLUMNS = (
    'Titel', 'Autoren', 'Jahr', 'Zeitschrift', 'Art', 'DOI', 'Link', 'Frei lesbar', 'Lizenz', 'Zitierungen',
    'Preprint (nicht begutachtet)', 'Zurückgezogen', 'Studientyp (Einschätzung von MyAI)', 'Wie belastbar',
    'Passt zu deiner Frage (Einschätzung von MyAI)', 'Begründung (Einschätzung von MyAI)', 'Meine Bewertung', 'Meine Notiz',
    'Aufgenommen am', 'Gefunden über', 'OpenAlex-Kennung',
)  # fmt: skip
_KINDS = {'article': 'Artikel', 'review': 'Übersichtsarbeit', 'preprint': 'Preprint'}
_THUMBS = {1: 'passt', -1: 'passt nicht'}


def _cell(value):
    """A cell no spreadsheet reads as a formula: text that starts like one gets an apostrophe in front."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = ''.join(c if c.isprintable() or c == '\n' else ' ' for c in str(value or ''))
    return "'" + text if text.lstrip(' ').startswith(_FORMULA) else text


def _reliability_cell(reliability):
    """„Wie belastbar“: the level, then the reasons it rests on, as the collection shows them."""
    return f"{reliability['level']}: {'; '.join(reliability['reasons'])}"


def csv_table(works):
    out = io.StringIO()
    writer = csv.writer(out, delimiter=';', quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    writer.writerow(_COLUMNS)
    for work in works:
        names = '; '.join(_one_line(name) for name in work['authors']) + (' et al.' if work['more_authors'] else '')
        source = ('Literaturrecherche: ' if work['source']['kind'] == 'review' else 'Suche: ') + _one_line(
            work['source']['label']
        )
        model = work['model']
        writer.writerow(
            _cell(value)
            for value in (
                _one_line(work['title']),
                names,
                work['year'] if work['year'] else '',
                _one_line(work['journal']),
                _KINDS.get(work['type'], ''),
                work['doi'].removeprefix('https://doi.org/'),
                work['doi'],
                work['free_url'],
                work['license'],
                work['cited_by'],
                'ja' if work['preprint'] else 'nein',
                'ja' if work['retracted'] else 'nein',
                model['study'],
                _reliability_cell(work['reliability']),
                work['fit'],
                _one_line(model['reason']),
                _THUMBS.get(work['thumb'], ''),
                work['note'],
                (work['added_at'] or '')[:10],
                source if work['source']['label'] else source.rstrip(': '),
                work['openalex_id'],
            )
        )
    # The mark at the start lets a spreadsheet program read the umlauts; the semicolon is what a German one expects.
    return '﻿' + out.getvalue()


def export(works, fmt):
    """(text, media type) of the collection in one of FORMATS; ``works`` as ``literature_collection.listing``."""
    if fmt not in FORMATS:
        raise ValueError('unknown format')
    builder = {'bibtex': bibtex, 'ris': ris, 'csv': csv_table}[fmt]
    return builder(works), FORMATS[fmt][1]
