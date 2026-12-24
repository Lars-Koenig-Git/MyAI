from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from myai.engine.charts import chart_data

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def _sheet_xml(rows: list[list[tuple[str, str, str | None]]]) -> str:
    parts = [f'<worksheet xmlns="{NS}"><sheetData>']
    for row_index, row in enumerate(rows, 1):
        parts.append(f'<row r="{row_index}">')
        for address, value, kind in row:
            if kind == 'inlineStr':
                parts.append(f'<c r="{address}{row_index}" t="inlineStr"><is><t>{value}</t></is></c>')
            elif kind == 'formula_empty':
                parts.append(f'<c r="{address}{row_index}"><f>{value}</f><v/></c>')
            elif kind == 'date':
                parts.append(f'<c r="{address}{row_index}" s="1"><v>{value}</v></c>')
            else:
                parts.append(f'<c r="{address}{row_index}"><v>{value}</v></c>')
        parts.append('</row>')
    parts.append('</sheetData></worksheet>')
    return ''.join(parts)


def _xlsx_bytes(
    sheets: list[tuple[str, str, list[list[tuple[str, str, str | None]]]]],
    *,
    with_date_style: bool = False,
) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as archive:
        sheet_tags = []
        rel_tags = []
        for idx, (name, state, rows) in enumerate(sheets, 1):
            state_attr = '' if state == 'visible' else f' state="{state}"'
            sheet_tags.append(f'<sheet name="{name}" sheetId="{idx}"{state_attr} r:id="r{idx}"/>')
            rel_tags.append(f'<Relationship Type="{REL}/worksheet" Id="r{idx}" Target="worksheets/sheet{idx}.xml"/>')
            archive.writestr(f'xl/worksheets/sheet{idx}.xml', _sheet_xml(rows))
        archive.writestr(
            'xl/workbook.xml',
            f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>{"".join(sheet_tags)}</sheets></workbook>',
        )
        archive.writestr(
            'xl/_rels/workbook.xml.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(rel_tags)}</Relationships>',
        )
        if with_date_style:
            archive.writestr(
                'xl/styles.xml',
                f'<styleSheet xmlns="{NS}"><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>',
            )
    return buf.getvalue()


def test_csv_count_and_sum_preserve_zero_order_and_original_column_names() -> None:
    raw = (
        'Abteilung;Umsatz (EUR);Notiz\r\n'
        'Nord;1 250;Erster Posten\r\n'
        'Süd;0;Nullposten\r\n'
        'Nord;250 EUR;Mit gleicher Einheit\r\n'
        'Ost;0 €;Bleibt Null\r\n'
    ).encode('utf-8-sig')

    counted = chart_data(
        raw,
        'quartal.csv',
        {
            'title': 'Buchungen je Abteilung',
            'category': 'abteilung',
            'operation': 'count',
            'value': None,
            'sheet': None,
        },
    )
    assert counted == {
        'title': 'Buchungen je Abteilung',
        'category': 'Abteilung',
        'operation': 'count',
        'unit': 'Anzahl',
        'sheet': None,
        'rows': 4,
        'points': [
            {'label': 'Nord', 'value': 2},
            {'label': 'Süd', 'value': 1},
            {'label': 'Ost', 'value': 1},
        ],
    }

    summed = chart_data(
        raw,
        'quartal.CSV',
        {
            'title': 'Umsatz je Abteilung im Quartal',
            'category': 'Abteilung',
            'operation': 'sum',
            'value': 'umsatz (eur)',
        },
    )
    assert summed == {
        'title': 'Umsatz je Abteilung im Quartal',
        'category': 'Abteilung',
        'operation': 'sum',
        'unit': 'Umsatz (EUR)',
        'sheet': None,
        'rows': 4,
        'points': [
            {'label': 'Nord', 'value': 1500},
            {'label': 'Süd', 'value': 0},
            {'label': 'Ost', 'value': 0},
        ],
    }
    assert all(type(point['value']) is int for point in summed['points'])


def test_xlsx_single_and_multiple_visible_sheets_with_column_gaps() -> None:
    rows_mai = [
        [('A', 'Standort', 'inlineStr'), ('C', 'Stück', 'inlineStr')],
        [('A', 'Berlin', 'inlineStr'), ('C', '12', None)],
        [('A', 'Hamburg', 'inlineStr'), ('C', '0', None)],
        [('A', 'Berlin', 'inlineStr'), ('C', '8', None)],
    ]
    rows_juni = [
        [('A', 'Standort', 'inlineStr'), ('B', 'Stück', 'inlineStr')],
        [('A', 'Köln', 'inlineStr'), ('B', '5', None)],
    ]

    single_visible = _xlsx_bytes([('Mai', 'visible', rows_mai), ('Intern', 'hidden', rows_juni)])
    result = chart_data(
        single_visible,
        'lager.xlsx',
        {'title': 'Lieferungen nach Standort', 'category': 'Standort', 'operation': 'sum', 'value': 'Stück'},
    )
    assert result == {
        'title': 'Lieferungen nach Standort',
        'category': 'Standort',
        'operation': 'sum',
        'unit': 'Stück',
        'sheet': 'Mai',
        'rows': 3,
        'points': [
            {'label': 'Berlin', 'value': 20},
            {'label': 'Hamburg', 'value': 0},
        ],
    }

    multi_visible = _xlsx_bytes([('Mai', 'visible', rows_mai), ('Juni', 'visible', rows_juni)])
    with pytest.raises(ValueError):
        chart_data(
            multi_visible,
            'lager.xlsx',
            {'title': 'Lieferungen nach Standort', 'category': 'Standort', 'operation': 'count'},
        )

    juni = chart_data(
        multi_visible,
        'lager.XLSX',
        {'title': 'Einträge im Juni', 'category': 'Standort', 'operation': 'count', 'sheet': 'Juni'},
    )
    assert juni['sheet'] == 'Juni'
    assert juni['unit'] == 'Anzahl'
    assert juni['rows'] == 1
    assert juni['points'] == [{'label': 'Köln', 'value': 1}]

    with pytest.raises(ValueError):
        chart_data(
            single_visible,
            'lager.xlsx',
            {'title': 'Verstecktes Blatt', 'category': 'Standort', 'operation': 'count', 'sheet': 'Intern'},
        )


def test_manifestless_single_sheet_xlsx_returns_none_sheet() -> None:
    buf = BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as archive:
        archive.writestr(
            'xl/worksheets/sheet1.xml',
            _sheet_xml(
                [
                    [('A', 'Bereich', 'inlineStr'), ('C', 'Punkte', 'inlineStr')],
                    [('A', 'West', 'inlineStr'), ('C', '7', None)],
                ]
            ),
        )
    res = chart_data(
        buf.getvalue(),
        'export.xlsx',
        {'title': 'Punkte je Bereich', 'category': 'Bereich', 'operation': 'sum', 'value': 'Punkte'},
    )
    assert res['sheet'] is None
    assert res['points'] == [{'label': 'West', 'value': 7}]


@pytest.mark.parametrize(
    'bad_spec',
    [
        [],
        'title',
        {'title': 'Umsatz nach Ort', 'category': 'Ort'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'count', 'extra': 1},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'avg', 'value': 'Betrag'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'COUNT'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'count', 'value': 'Betrag'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'sum'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': None},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'count', 'sheet': 'Mai'},
        {'title': '', 'category': 'Ort', 'operation': 'count'},
        {'title': '12345', 'category': 'Ort', 'operation': 'count'},
        {'title': 'A' * 121, 'category': 'Ort', 'operation': 'count'},
        {'title': 'Umsatz nach Ort', 'category': 'O' * 81, 'operation': 'count'},
        {'title': 'Umsatz nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': 'B' * 81},
    ],
)
def test_rejects_invalid_spec_shapes_and_bounds(bad_spec) -> None:
    csv_data = b'Ort;Betrag\nBerlin;10\n'
    with pytest.raises(ValueError):
        chart_data(csv_data, 'umsatz.csv', bad_spec)


@pytest.mark.parametrize(
    ('bad_data', 'bad_filename'),
    [
        ('/etc/passwd', 'umsatz.csv'),
        (Path('umsatz.csv'), 'umsatz.csv'),
        (None, 'umsatz.csv'),
        (b'', 'umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', '../umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', '/tmp/umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', 'ordner\\umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', 'C:umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', 'https://evil.invalid/umsatz.csv'),
        (b'Ort;Betrag\nBerlin;10\n', 'umsatz.xls'),
        (b'Ort;Betrag\nBerlin;10\n', 'umsatz.txt'),
        (b'Ort;Betrag\nBerlin;10\n', '.csv'),
        (b'Ort;Betrag\nBerlin;10\n', 'umsatz\x00.csv'),
    ],
)
def test_rejects_paths_non_bytes_and_bad_filenames(bad_data, bad_filename) -> None:
    spec = {'title': 'Einträge nach Ort', 'category': 'Ort', 'operation': 'count'}
    with pytest.raises(ValueError):
        chart_data(bad_data, bad_filename, spec)


@pytest.mark.parametrize(
    'malicious_text',
    [
        'https://evil.invalid/exfil',
        'http://127.0.0.1:8765/api',
        'javascript:alert(1)',
        'data:text/html,Hallo',
        'mailto:test@example.com',
        '//evil.invalid/pfad',
        'www.evil.de',
        'bericht.evil.com',
        '[Klick](pfad)',
        '![Bild](bild.png)',
        '<script>alert(1)</script>',
        '<img src=x onerror=alert(1)>',
        '<b>Fett</b>',
        '&lt;script&gt;',
        '&#x3c;svg&#x3e;',
        'Zeile 1\nZeile 2',
        'Tab\tdrin',
        'Null\x00Byte',
        'Richtung\u202eFalsch',
        'Unsichtbar\u200bWort',
        'Leer\u3164Zeichen',
        '=SUM(A1:A5)',
        "=CMD|' /C calc'!A0",
        '+10+20',
        '@SUM(A1)',
        '`whoami`',
        '${7*7}',
        '{{geheim}}',
        'alert(1)',
        "eval('1')",
        'import os',
        "__import__('os')",
        'document.cookie',
        'SELECT * FROM nutzer',
        'Pfad\\Datei',
    ],
)
def test_rejects_links_html_control_chars_and_code_in_spec_and_labels(malicious_text: str) -> None:
    clean_csv = b'Ort;Betrag\nBerlin;10\n'
    with pytest.raises(ValueError):
        chart_data(clean_csv, 'daten.csv', {'title': malicious_text, 'category': 'Ort', 'operation': 'count'})
    with pytest.raises(ValueError):
        chart_data(
            clean_csv, 'daten.csv', {'title': 'Einträge je Ort', 'category': malicious_text, 'operation': 'count'}
        )
    with pytest.raises(ValueError):
        chart_data(
            clean_csv,
            'daten.csv',
            {'title': 'Summe je Ort', 'category': 'Ort', 'operation': 'sum', 'value': malicious_text},
        )

    quoted = '"' + malicious_text.replace('"', '""') + '"'
    dirty_csv = f'Ort;Betrag\n{quoted};10\n'.encode('utf-8')
    with pytest.raises(ValueError):
        chart_data(dirty_csv, 'daten.csv', {'title': 'Einträge je Ort', 'category': 'Ort', 'operation': 'count'})


@pytest.mark.parametrize(
    'csv_text',
    [
        'Ort;Betrag\n',
        'Andere;Betrag\nBerlin;10\n',
        'Ort;Ort;Betrag\nBerlin;Nord;10\n',
        'Ort;ort;Betrag\nBerlin;Nord;10\n',
        'Ort;Betrag;Betrag\nBerlin;10;20\n',
        'Ort;Betrag; betrag \nBerlin;10;20\n',
        'A;B,C;D\nx;y,eins;zwei\np;q,drei;vier\n',
        'Ort;Betrag\nBerlin;10;Zusatz\n',
        'Ort;Betrag;\nBerlin;10;USD\n',
        'Ort;Betrag\n;10\n',
        'Ort;Betrag\n' + 'L' * 121 + ';10\n',
    ],
)
def test_rejects_missing_ambiguous_or_malformed_columns_and_labels(csv_text: str) -> None:
    spec = {'title': 'Summe nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': 'Betrag'}
    with pytest.raises(ValueError):
        chart_data(csv_text.encode('utf-8'), 'daten.csv', spec)


def test_rejects_overwide_tables_and_more_than_50_categories() -> None:
    wide_header = ';'.join(f'S{i}' for i in range(129))
    wide_row = ';'.join('1' for _ in range(129))
    with pytest.raises(ValueError):
        chart_data(
            f'{wide_header}\n{wide_row}\n'.encode('utf-8'),
            'breit.csv',
            {'title': 'Breite Tabelle', 'category': 'S0', 'operation': 'count'},
        )

    fifty = 'Gruppe;Wert\n' + ''.join(f'Kategorie {i};{i}\n' for i in range(50))
    ok = chart_data(
        fifty.encode('utf-8'),
        'kategorien.csv',
        {'title': 'Fünfzig Gruppen im Vergleich', 'category': 'Gruppe', 'operation': 'sum', 'value': 'Wert'},
    )
    assert len(ok['points']) == 50
    assert ok['points'][0] == {'label': 'Kategorie 0', 'value': 0}

    fifty_one = fifty + 'Kategorie 50;50\n'
    with pytest.raises(ValueError):
        chart_data(
            fifty_one.encode('utf-8'),
            'kategorien.csv',
            {'title': 'Zu viele Gruppen', 'category': 'Gruppe', 'operation': 'sum', 'value': 'Wert'},
        )


@pytest.mark.parametrize(
    ('header', 'bad_value'),
    [
        ('Betrag', '3,50'),
        ('Betrag', '3.5'),
        ('Betrag', '0,00'),
        ('Betrag', '01067'),
        ('Betrag', '42.0'),
        ('Betrag', '1e3'),
        ('Betrag', ''),
        ('Betrag', 'keine Zahl'),
        ('Betrag', '-15'),
        ('Betrag', '+15'),
        ('Betrag', '25%'),
        ('Betrag', '25 %'),
        ('Betrag', '12‰'),
        ('Betrag', '25 Prozent'),
        ('Betrag', '1/4'),
        ('Betrag', '3:1'),
        ('Betrag', '2x'),
        ('Anteil (%)', '25'),
        ('Rabatt in Prozent', '10'),
        ('Fehlerquote', '4'),
        ('Umsatz pro Kopf', '120'),
        ('Tempo km/h', '80'),
    ],
)
def test_rejects_non_integer_relative_and_percentage_values(header: str, bad_value: str) -> None:
    raw = f'Ort;{header}\nBerlin;{bad_value}\n'.encode('utf-8')
    with pytest.raises(ValueError):
        chart_data(
            raw,
            'werte.csv',
            {'title': 'Werte nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': header},
        )


def test_rejects_mixed_or_foreign_units_and_formula_or_date_xlsx_values() -> None:
    for csv_text, col in [
        ('Ort;Umsatz (EUR)\nBerlin;100 EUR\nHamburg;200 USD\n', 'Umsatz (EUR)'),
        ('Ort;Betrag\nBerlin;100 EUR\nHamburg;200 USD\n', 'Betrag'),
        ('Ort;Umsatz\nBerlin;100 kg\nHamburg;200 kg\n', 'Umsatz'),
        ('Ort;Gewicht (kg)\nBerlin;10 kg\nHamburg;500 g\n', 'Gewicht (kg)'),
        ('Ort;Betrag;Währung\nBerlin;100;EUR\nHamburg;200;USD\n', 'Betrag'),
        ('Ort;Umsatz (EUR);Währung\nBerlin;100;USD\nHamburg;200;USD\n', 'Umsatz (EUR)'),
        ('Ort;Menge;Einheit\nBerlin;10;kg\nHamburg;500;g\n', 'Menge'),
    ]:
        with pytest.raises(ValueError):
            chart_data(
                csv_text.encode('utf-8'),
                'einheiten.csv',
                {'title': 'Summe nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': col},
            )

    missing_formula_xlsx = _xlsx_bytes(
        [
            (
                'Mai',
                'visible',
                [
                    [('A', 'Ort', 'inlineStr'), ('B', 'Stück', 'inlineStr')],
                    [('A', 'Berlin', 'inlineStr'), ('B', 'SUM(C1:C5)', 'formula_empty')],
                ],
            )
        ]
    )
    with pytest.raises(ValueError):
        chart_data(
            missing_formula_xlsx,
            'formel.xlsx',
            {'title': 'Stück nach Ort', 'category': 'Ort', 'operation': 'sum', 'value': 'Stück'},
        )

    date_xlsx = _xlsx_bytes(
        [
            (
                'Mai',
                'visible',
                [
                    [('A', 'Tag', 'inlineStr'), ('B', 'Wert', 'inlineStr')],
                    [('A', '46000', 'date'), ('B', '46000', 'date')],
                ],
            )
        ],
        with_date_style=True,
    )
    with pytest.raises(ValueError):
        chart_data(
            date_xlsx,
            'datum.xlsx',
            {'title': 'Summe der Tage', 'category': 'Tag', 'operation': 'sum', 'value': 'Wert'},
        )
    by_date = chart_data(
        date_xlsx,
        'datum.xlsx',
        {'title': 'Einträge je Tag', 'category': 'Tag', 'operation': 'count'},
    )
    assert by_date['points'] == [{'label': '2025-12-09', 'value': 1}]


def test_streams_200000_csv_rows_exactly_and_rejects_200001() -> None:
    row_count = 200_000
    labels = [f'Bereich {i:02d}' for i in range(50)]
    expected = {label: 0 for label in labels}
    lines = ['Zeile;Bereich;Stück']
    for i in range(1, row_count + 1):
        idx = i % 50
        label = labels[idx]
        amount = 0 if idx == 0 or i % 25 == 0 else (i % 997) + 1
        expected[label] += amount
        lines.append(f'{i};{label};{amount}')

    payload = ('\n'.join(lines) + '\n').encode('utf-8')
    result = chart_data(
        payload,
        'gross.csv',
        {'title': 'Stückzahl je Bereich im Gesamtjahr', 'category': 'Bereich', 'operation': 'sum', 'value': 'Stück'},
    )
    assert result['rows'] == row_count
    assert result['unit'] == 'Stück'
    assert result['sheet'] is None
    assert len(result['points']) == 50
    actual = {point['label']: point['value'] for point in result['points']}
    assert actual['Bereich 00'] == 0
    assert actual == expected

    too_many = payload + b'200001;Bereich 01;5\n'
    with pytest.raises(ValueError):
        chart_data(
            too_many,
            'gross.csv',
            {'title': 'Zu viele Zeilen', 'category': 'Bereich', 'operation': 'sum', 'value': 'Stück'},
        )


def test_unit_column_is_shown():
    spec = dict(title='Menge je Ort', category='Ort', value='Menge', operation='sum')
    assert chart_data(b'Ort;Menge;Einheit\nBonn;2;kg\n', 'x.csv', spec)['unit'] == 'Menge (kg)'


@pytest.mark.parametrize('cell', ['<f>1+1</f><v>9</v>', '<v>1.250</v>', '<v>1</v>'])
def test_unreliable_excel_amounts(cell):
    buf = BytesIO()
    with ZipFile(buf, 'w') as archive:
        style = ' s="1"' if cell == '<v>1</v>' else ''
        archive.writestr(
            'xl/styles.xml',
            f'<styleSheet xmlns="{NS}"><cellXfs><xf numFmtId="0"/><xf numFmtId="9"/></cellXfs></styleSheet>',
        )
        archive.writestr(
            'xl/worksheets/sheet1.xml',
            f'<worksheet xmlns="{NS}"><sheetData><row><c><v>Ort</v></c><c><v>Menge</v></c></row><row><c><v>Bonn</v></c><c{style}>{cell}</c></row></sheetData></worksheet>',
        )
    with pytest.raises(ValueError):
        chart_data(buf.getvalue(), 'x.xlsx', dict(title='Menge je Ort', category='Ort', value='Menge', operation='sum'))


@pytest.mark.parametrize('column,values', [('Anteil', '1'), ('Menge', '9007199254740991\nBonn;1'), ('Menge', '1.250')])
def test_ambiguous_or_inexact_sum(column, values):
    with pytest.raises(ValueError):
        chart_data(
            f'Ort;{column}\nBonn;{values}\n'.encode(),
            'x.csv',
            dict(title='Menge je Ort', category='Ort', value=column, operation='sum'),
        )


@pytest.mark.parametrize(
    'column',
    [
        'Marktanteil',
        'Prozentanteil',
        'Umsatzanteil',
        'Durchschnittspreis',
        'Preisindex',
        'Ø Preis',
        'Mittelwert Kosten',
    ],
)
def test_compound_relative_columns_are_not_summed(column):
    with pytest.raises(ValueError, match='Relative'):
        chart_data(
            f'Tag;{column}\nMo;40\nMo;60\n'.encode(),
            'x.csv',
            dict(title='Werte je Tag', category='Tag', value=column, operation='sum'),
        )


@pytest.mark.parametrize('unit_column', ['Mengeneinheit', 'Maßeinheit', 'ME', 'Einheit.', 'Whg', 'Währungscode'])
def test_mixed_units_in_any_unit_column_are_not_summed(unit_column):
    with pytest.raises(ValueError):
        chart_data(
            f'Tag;Menge;{unit_column}\nMo;5;kg\nMo;7;Stk\n'.encode(),
            'x.csv',
            dict(title='Menge je Tag', category='Tag', value='Menge', operation='sum'),
        )


def test_everyday_words_with_relative_looking_parts_still_sum():
    spec = dict(title='Ausgaben je Monat', category='Monat', value='Lebensmittel (EUR)', operation='sum')
    result = chart_data('Monat;Lebensmittel (EUR)\nMai;40\nMai;60\n'.encode(), 'x.csv', spec)
    assert result['points'] == [{'label': 'Mai', 'value': 100}]
    spec = dict(title='Menge je Ort', category='Ort', value='Menge', operation='sum')
    assert chart_data(b'Ort;Menge;Mengeneinheit\nBonn;2;kg\nBonn;3;kg\n', 'x.csv', spec)['points'][0]['value'] == 5


def test_scheme_names_inside_words_are_allowed_but_bare_schemes_are_not():
    spec = dict(title='Zeilen je Quelle', category='Rohdata: A', operation='count')
    assert chart_data('Rohdata: A\nX\n'.encode(), 'x.csv', spec)['category'] == 'Rohdata: A'
    with pytest.raises(ValueError):
        chart_data('http: A\nX\n'.encode(), 'x.csv', dict(spec, category='http: A'))


def test_multilingual_chart_matches_canonical_accents_and_decimal_digits():
    spec = dict(title='Gäste je Café', category='Café', value='Gäste', operation='sum')
    data = 'Cafe\u0301;Ga\u0308ste\nदिल्ल़ी;१२\nدبي;١٣\n東京;０\nQuébec;3\nQue\u0301bec;４\n'
    points = chart_data(data.encode(), 'Kasse.csv', spec)['points']
    assert [point['value'] for point in points] == [12, 13, 0, 7]
    assert points[-1]['label'] == 'Québec'
    with pytest.raises(ValueError, match='ambiguous'):
        chart_data('Café;Cafe\u0301;Gäste\nA;B;5'.encode(), 'Kasse.csv', spec)


def test_xlsx_non_latin_sheet_names_and_distinct_homoglyphs():
    rows = [
        [('A', 'Город', 'inlineStr'), ('B', 'Сумма', 'inlineStr')],
        [('A', 'А', 'inlineStr'), ('B', '7', None)],
        [('A', 'A', 'inlineStr'), ('B', '9', None)],
    ]
    data = _xlsx_bytes([('Cafe\u0301 東京', 'visible', rows)])
    spec = dict(title='Итого по городу', category='Город', value='Сумма', operation='sum', sheet='Café 東京')
    result = chart_data(data, '報告.xlsx', spec)
    assert result['points'] == [{'label': 'А', 'value': 7}, {'label': 'A', 'value': 9}]
    with pytest.raises(ValueError):
        chart_data(data, '報告.xlsx', dict(spec, value='Cумма'))


@pytest.mark.parametrize('value', ['١2', '０１', '²', '١٫٢', '٣٪', '١\u202e٢'])
def test_non_latin_numbers_must_be_unambiguous(value):
    with pytest.raises(ValueError):
        chart_data(
            f'Ort;Wert\nA;{value}'.encode(),
            'x.csv',
            dict(title='Wert je Ort', category='Ort', value='Wert', operation='sum'),
        )


@pytest.mark.parametrize('header', ['نسبة ٪', '份额％', 'Скидка %', 'التكلفة ﹪'])
def test_non_latin_percentages_never_become_absolute_values(header):
    with pytest.raises(ValueError):
        chart_data(
            f'Ort;{header}\nA;3'.encode(),
            'x.csv',
            dict(title='Wert je Ort', category='Ort', value=header, operation='sum'),
        )


@pytest.mark.parametrize(
    'header',
    ['النسبة', 'نِسْبَة', 'Процент', 'Доля', '百分比', '市場占比', 'प्रतिशत', 'אחוז', 'Porcentaje', 'Taux', 'Rate'],
)
def test_relative_headers_in_different_scripts_are_not_summed(header):
    with pytest.raises(ValueError):
        chart_data(
            f'Ort;{header}\nA;٣'.encode(),
            'x.csv',
            dict(title='Wert je Ort', category='Ort', value=header, operation='sum'),
        )
