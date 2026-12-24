"""Literatur 3: the export of a collection as BibTeX, RIS and CSV; hostile titles must not break a file."""

import csv
import io
import re

import pytest

from myai import literature_export as export

FORMULAS = ('=1+1', '+SUMME(A1:A9)', '-2+3', '@SUM(1)', '\t=1', '  =cmd|" /C calc"!A0')
HOSTILE = '=HYPERLINK("https://evil.example";"Klick") {\\textbf{x}} 100% & $5 #1 a_b ^ ~ }}} @article{x,'


def _work(**changes):
    work = {
        'id': 'row-1',
        'openalex_id': 'W1',
        'title': 'Über Größe und Maß: Fasten & Gedächtnis',
        'authors': ['Jürgen Müller', 'Zoë van der Weiß', 'Li Wei'],
        'more_authors': False,
        'year': 2023,
        'journal': 'Zeitschrift für Ernährung',
        'type': 'article',
        'cited_by': 17,
        'has_abstract': True,
        'doi': 'https://doi.org/10.5555/synthetic.1',
        'free_url': 'https://repository.example.org/1.pdf',
        'license': 'cc-by',
        'preprint': False,
        'retracted': False,
        'volume': '12',
        'issue': '3',
        'first_page': '101',
        'last_page': '118',
        'model': {'note': 3, 'reason': 'Beantwortet die Frage direkt.', 'study': 'Meta-Analyse'},
        'reliability': {'level': 'hoch', 'reasons': ['Art der Studie (MyAI schätzt das): Meta-Analyse']},
        'fit': 'gut',
        'source': {'kind': 'review', 'label': 'Hilft Fasten dem Gedächtnis?'},
        'added_at': '2026-12-06T10:11:12',
        'thumb': 1,
        'note': 'Für Kapitel 2',
    }
    work.update(changes)
    return work


def _cells(text):
    assert text.startswith('﻿')
    return list(csv.reader(io.StringIO(text[1:]), delimiter=';'))


def _balanced(text):
    """Every brace that is not escaped closes again and none closes too early."""
    depth = 0
    for match in re.finditer(r'\\.|[{}]', text):
        if match.group() == '{':
            depth += 1
        elif match.group() == '}':
            depth -= 1
            assert depth >= 0
    return depth == 0


def test_bibtex_with_umlauts_pages_and_the_own_note_but_without_abstract_or_model_words():
    text, media = export.export([_work()], 'bibtex')
    assert media == 'application/x-bibtex; charset=utf-8'
    assert text == (
        '@article{muller2023uber,\n'
        '  author = {Jürgen Müller and Zoë van der Weiß and Li Wei},\n'
        '  title = {Über Größe und Maß: Fasten \\& Gedächtnis},\n'
        '  journal = {Zeitschrift für Ernährung},\n'
        '  year = {2023},\n'
        '  volume = {12},\n'
        '  number = {3},\n'
        '  pages = {101--118},\n'
        '  doi = {10.5555/synthetic.1},\n'
        '  url = {https://doi.org/10.5555/synthetic.1},\n'
        '  annote = {Für Kapitel 2}\n'
        '}\n'
    )
    assert 'Meta-Analyse' not in text and 'Beantwortet' not in text and 'abstract' not in text.lower()


def test_a_hostile_title_cannot_end_a_field_or_start_an_entry_in_bibtex():
    works = [
        _work(
            title=HOSTILE,
            journal='J} , evil = {x',
            note='}\n@misc{inject, title={x}}',
            authors=['A {B} and C', 'Müller, Jan'],
        ),
        _work(openalex_id='W2', title='Zeile eins\nZeile zwei\r\n\x00 Ende'),
    ]
    text = export.bibtex(works)
    assert _balanced(text)
    # Exactly two entries, each starting at the beginning of a line; nothing a title carried became one.
    assert re.findall(r'(?m)^@(\w+)\{', text) == ['article', 'article']
    assert len(re.findall(r'(?m)^\}$', text)) == 2
    fields = re.findall(r'(?m)^  (\w+) = \{', text)
    assert set(fields) <= {'author', 'title', 'journal', 'year', 'volume', 'number', 'pages', 'doi', 'url', 'annote'}
    assert '\\{\\textbackslash{}textbf\\{x\\}\\} 100\\% \\& \\$5 \\#1 a\\_b \\^{} \\~{} \\}\\}\\}' in text
    assert '  title = {Zeile eins Zeile zwei Ende},' in text
    # A name with a comma or the word „and“ stays one name.
    assert '  author = {{A \\{B\\} and C} and {Müller, Jan}},' in text
    assert '  annote = {\\} @misc\\{inject, title=\\{x\\}\\}}' in text


def test_doi_and_address_stay_as_they_are_in_bibtex_and_cannot_end_the_field():
    text = export.bibtex([_work(doi='https://doi.org/10.1002/abc_def%20(1)#x&y~z')])
    # Programs read these two fields letter by letter: no backslash before „_“, „%“, „#“, „&“ or „~“.
    assert '  doi = {10.1002/abc_def%20(1)#x&y~z},\n' in text
    assert '  url = {https://doi.org/10.1002/abc_def%20(1)#x&y~z},\n' in text

    hostile = export.bibtex([_work(doi='https://doi.org/10.1002/a}b{c\\d', title='T')])
    assert '  doi = {10.1002/a%7Db%7Bc%5Cd},\n' in hostile
    assert '  url = {https://doi.org/10.1002/a%7Db%7Bc%5Cd},\n' in hostile
    assert _balanced(hostile)
    assert re.findall(r'(?m)^@(\w+)\{', hostile) == ['article']

    free = export.bibtex([_work(doi='', free_url='https://repository.example.org/a_b/1%7E2.pdf?x=1&y=2')])
    assert '  url = {https://repository.example.org/a_b/1%7E2.pdf?x=1&y=2},\n' in free
    assert '  doi = ' not in free


def test_bibtex_keys_are_ascii_and_unique_and_missing_parts_are_left_out():
    works = [
        _work(),
        _work(openalex_id='W2'),
        _work(openalex_id='W3', authors=[], year=None, title='¿¡ 中文 标题', journal='', volume='', issue='', first_page='',
              last_page='', doi='', free_url='', note=''),
        _work(openalex_id='W4', authors=['Ærøskøbing Straße'], more_authors=True, first_page='7', last_page='7'),
    ]  # fmt: skip
    text = export.bibtex(works)
    keys = re.findall(r'(?m)^@\w+\{([^,]+),', text)
    assert keys == ['muller2023uber', 'muller2023uber2', 'work', 'strasse2023uber']
    assert all(re.fullmatch(r'[a-z0-9]+', key) for key in keys)
    bare = text.split('@article{work,')[1].split('\n}\n')[0]
    assert bare == '\n  title = {¿¡ 中文 标题}'
    assert '  author = {Ærøskøbing Straße and others},' in text and '  pages = {7},' in text


def test_preprints_and_retracted_works_are_marked_in_every_format():
    works = [
        _work(preprint=True, type='preprint', journal='Synthetic Preprints'),
        _work(openalex_id='W2', retracted=True),
        _work(openalex_id='W3', retracted=True, title='RETRACTED: Schon markiert'),
    ]
    bib = export.bibtex(works)
    assert bib.startswith('@misc{') and '  howpublished = {Synthetic Preprints},' in bib
    assert '  note = {Preprint, not peer reviewed},' in bib
    assert '  title = {RETRACTED: Über Größe und Maß: Fasten \\& Gedächtnis},' in bib
    assert '  title = {RETRACTED: Schon markiert},' in bib and 'RETRACTED: RETRACTED' not in bib
    assert bib.count('  note = {Retracted},') == 2
    ris = export.ris(works)
    assert ris.startswith('TY  - UNPB\r\n') and 'N1  - Preprint, not peer reviewed\r\n' in ris
    assert 'TI  - RETRACTED: Über Größe und Maß: Fasten & Gedächtnis\r\n' in ris
    assert ris.count('N1  - Retracted\r\n') == 2 and 'RETRACTED: RETRACTED' not in ris
    rows = _cells(export.csv_table(works))
    head = rows[0]
    assert [row[head.index('Zurückgezogen')] for row in rows[1:]] == ['nein', 'ja', 'ja']
    assert [row[head.index('Preprint (nicht begutachtet)')] for row in rows[1:]] == ['ja', 'nein', 'nein']
    assert rows[2][head.index('Titel')] == 'Über Größe und Maß: Fasten & Gedächtnis', (
        'the table keeps the title as it is'
    )


def test_ris_one_tag_per_line_whatever_a_title_holds():
    text, media = export.export([_work()], 'ris')
    assert media == 'application/x-research-info-systems; charset=utf-8'
    assert text.split('\r\n') == [
        'TY  - JOUR',
        'AU  - Müller, Jürgen',
        'AU  - Weiß, Zoë van der',
        'AU  - Wei, Li',
        'TI  - Über Größe und Maß: Fasten & Gedächtnis',
        'JO  - Zeitschrift für Ernährung',
        'PY  - 2023',
        'VL  - 12',
        'IS  - 3',
        'SP  - 101',
        'EP  - 118',
        'DO  - 10.5555/synthetic.1',
        'UR  - https://doi.org/10.5555/synthetic.1',
        'N1  - Für Kapitel 2',
        'ER  - ',
        '',
    ]
    hostile = export.ris(
        [
            _work(
                title='Titel\r\nER  - \r\nTY  - BOOK\nAU  - Böse, Bob',
                note='Notiz\nER  - \nTY  - JOUR',
                journal='J\u2028K',
            ),
            _work(openalex_id='W2', authors=['Müller, Jan', 'Einwort'], more_authors=True),
        ]
    )
    lines = hostile.split('\r\n')
    assert all(re.fullmatch(r'[A-Z][A-Z0-9]  - .*', line) or line == '' for line in lines)
    assert [line for line in lines if line.startswith('TY')] == ['TY  - JOUR', 'TY  - JOUR']
    assert lines.count('ER  - ') == 2 and not any(line.startswith('AU  - Böse') for line in lines)
    assert 'TI  - Titel ER - TY - BOOK AU - Böse, Bob' in lines and 'N1  - Notiz ER - TY - JOUR' in lines
    assert 'JO  - J K' in lines
    assert 'AU  - Müller, Jan' in lines and 'AU  - Einwort' in lines and 'N1  - More authors than listed here' in lines


def test_csv_for_a_german_spreadsheet_with_the_models_words_in_marked_columns():
    text, media = export.export([_work(), _work(openalex_id='W2', thumb=-1, more_authors=True)], 'csv')
    assert media == 'text/csv; charset=utf-8'
    assert text.endswith('\r\n') and text.count('\r\n') == 3
    head, first, second = _cells(text)
    row = dict(zip(head, first))
    assert row == {
        'Titel': 'Über Größe und Maß: Fasten & Gedächtnis',
        'Autoren': 'Jürgen Müller; Zoë van der Weiß; Li Wei',
        'Jahr': '2023',
        'Zeitschrift': 'Zeitschrift für Ernährung',
        'Art': 'Artikel',
        'DOI': '10.5555/synthetic.1',
        'Link': 'https://doi.org/10.5555/synthetic.1',
        'Frei lesbar': 'https://repository.example.org/1.pdf',
        'Lizenz': 'cc-by',
        'Zitierungen': '17',
        'Preprint (nicht begutachtet)': 'nein',
        'Zurückgezogen': 'nein',
        'Studientyp (Einschätzung von MyAI)': 'Meta-Analyse',
        'Wie belastbar': 'hoch: Art der Studie (MyAI schätzt das): Meta-Analyse',
        'Passt zu deiner Frage (Einschätzung von MyAI)': 'gut',
        'Begründung (Einschätzung von MyAI)': 'Beantwortet die Frage direkt.',
        'Meine Bewertung': 'passt',
        'Meine Notiz': 'Für Kapitel 2',
        'Aufgenommen am': '2026-12-06',
        'Gefunden über': 'Literaturrecherche: Hilft Fasten dem Gedächtnis?',
        'OpenAlex-Kennung': 'W1',
    }
    assert dict(zip(head, second))['Meine Bewertung'] == 'passt nicht'
    assert dict(zip(head, second))['Autoren'].endswith('Li Wei et al.')
    # Every cell is quoted, so a semicolon or a line break inside stays inside.
    line = text[1:].split('\r\n')[1]
    assert line.startswith('"') and line.endswith('"') and line.count('";"') == 20
    assert 'abstract' not in text.lower() and 'Zusammenfassung' not in text


@pytest.mark.parametrize('start', FORMULAS)
def test_csv_cells_that_look_like_a_formula_get_an_apostrophe(start):
    work = _work(
        title=start + ' Titel',
        authors=[start + ' Name'],
        journal=start,
        note=start + ' Notiz\nzweite; Zeile "mit" Zeichen',
        model={'note': None, 'reason': start, 'study': ''},
        fit='',
        source={'kind': 'search', 'label': start},
        license='',
    )
    head, row = _cells(export.csv_table([work]))
    cells = dict(zip(head, row))
    for name in ('Titel', 'Autoren', 'Zeitschrift', 'Meine Notiz', 'Begründung (Einschätzung von MyAI)'):
        assert cells[name].startswith("'"), name
    assert not any(cell.lstrip(' ').startswith(('=', '+', '-', '@', '\t', '\r')) for cell in row)
    assert cells['Meine Notiz'].endswith('zweite; Zeile "mit" Zeichen') and '\n' in cells['Meine Notiz']
    assert cells['Gefunden über'].startswith('Suche: ') and cells['Passt zu deiner Frage (Einschätzung von MyAI)'] == ''
    assert len(row) == len(head) == 21


def test_file_names_and_unknown_formats():
    assert export.file_name('Fasten & Gedächtnis: 2026', 'bibtex') == 'Literatur Fasten  Gedächtnis 2026.bib'
    assert export.file_name('../../etc/passwd', 'ris') == 'Literatur etcpasswd.ris'
    assert export.file_name('"; rm -rf', 'csv') == 'Literatur rm -rf.csv'
    assert export.file_name('///', 'csv') == 'Literatur.csv'
    with pytest.raises(ValueError):
        export.export([], 'docx')
    assert export.bibtex([]) == '' and export.ris([]) == '' and len(_cells(export.csv_table([]))) == 1
