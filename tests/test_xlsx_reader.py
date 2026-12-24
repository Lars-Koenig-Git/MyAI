from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from myai.engine.markitdown_runtime import extract_chat_office

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def sheet(rows):
    return f'<worksheet xmlns="{NS}"><sheetData>{rows}</sheetData></worksheet>'


def workbook(rows, target='worksheets/sheet2.xml', extra='', **parts):
    data = BytesIO()
    with ZipFile(data, 'w', ZIP_DEFLATED) as archive:
        archive.writestr(
            'xl/workbook.xml',
            f'<workbook xmlns="{NS}" xmlns:r="{REL}">{extra}<sheets>'
            '<sheet name="Mai" sheetId="2" r:id="a"/><sheet name="Juni" sheetId="1" r:id="b"/>'
            '<sheet name="Privat" state="hidden" sheetId="3" r:id="c"/></sheets></workbook>',
        )
        archive.writestr(
            'xl/_rels/workbook.xml.rels',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Type="{REL}/worksheet" Id="a" Target="{target}"/>'
            f'<Relationship Type="{REL}/worksheet" Id="b" Target="/xl/worksheets/sheet1.xml"/>'
            f'<Relationship Type="{REL}/worksheet" Id="c" Target="worksheets/sheet3.xml"/></Relationships>',
        )
        archive.writestr('xl/worksheets/sheet1.xml', sheet('<row><c><v>42</v></c></row>'))
        archive.writestr('xl/worksheets/sheet2.xml', sheet(rows))
        archive.writestr('xl/worksheets/sheet3.xml', sheet('<row><c><v>999</v></c></row>'))
        for name, value in parts.items():
            archive.writestr(name, value)
    return data.getvalue()


def test_visible_sheets_in_workbook_order_only_cached_formula_results():
    data = workbook('<row><c><f>DO_NOT_RUN()</f><v>0</v></c><c><f>1+1</f><v/></c></row>')
    text, cut = extract_chat_office(data, '.xlsx', 500)
    assert text == 'Blatt: Mai\n0\t[Formel ohne gespeichertes Ergebnis]\nBlatt: Juni\n42\n'
    assert not cut
    assert extract_chat_office(data, '.xlsx', 12) == (text[:12], True)


@pytest.mark.parametrize(
    'target',
    [
        '../sheet2.xml',
        'https://example.invalid/a',
        'worksheets/sheet1.xml',
        'worksheets/sheet2.xml" TargetMode="External',
    ],
)
def test_invalid_sheet_reference(target):
    with pytest.raises(ValueError):
        extract_chat_office(workbook('', target), '.xlsx', 500)


def test_date_system_styles_and_ordinary_numbers():
    styles = f'<styleSheet xmlns="{NS}"><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>'
    data = workbook(
        '<row><c s="1"><v>1</v></c><c><v>1</v></c></row>',
        extra='<workbookPr date1904="1"/>',
        **{'xl/styles.xml': styles},
    )
    assert '1904-01-02\t1\n' in extract_chat_office(data, '.xlsx', 500)[0]


def test_metadata_has_same_xml_protection_as_cells():
    with pytest.raises(ValueError):
        extract_chat_office(workbook('', **{'xl/styles.xml': '<!DOCTYPE x><x/>'}), '.xlsx', 500)


def test_full_reader_reaches_final_amount_beyond_preview():
    from myai.engine.xlsx_reader import iter_xlsx_rows

    data = workbook(''.join(f'<row r="{n}"><c r="C{n}"><v>{n}</v></c></row>' for n in range(1, 200_001)))
    assert extract_chat_office(data, '.xlsx', 40)[1]
    total = count = 0
    for name, cells in iter_xlsx_rows(data):
        if name == 'Mai' and cells is not None:
            [(column, value)] = cells
            assert column == 3
            total += int(value)
            count += 1
    assert (count, total) == (200_000, 20_000_100_000)


def test_archive_budget_is_checked_before_reading_rows(monkeypatch):
    from myai.engine import xlsx_reader

    monkeypatch.setattr(xlsx_reader, 'MAX_SHEETS_BYTES', 250)
    with pytest.raises(ValueError, match='oversized'):
        extract_chat_office(workbook(''), '.xlsx', 2)


def test_preview_of_a_text_rich_export_keeps_only_what_it_shows():
    """A3: 20.000 Bewertungen mit Texten bis 2.000 Zeichen (23 MB gemeinsame Texte) bekommen eine Vorschau, ohne alle
    Texte zu halten; ein Verweis hinter das Gelesene zeigt „…“, einer hinter alle Texte bleibt ein Fehler."""
    import tracemalloc

    from tools import table_samples

    data = table_samples.reviews_xlsx(20_000, 2_000)
    tracemalloc.start()
    try:
        text, cut = extract_chat_office(data, '.xlsx', 5_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert cut and text.startswith('Blatt: Bewertungen\nDatum\tSterne\tText\n2026-01-01\t1\tNr. 1: Schöner Kaffee')
    assert peak < 8 * 2**20
    strings = f'<sst xmlns="{NS}"><si><t>kurz</t></si><si><t>{"x" * 100}</t></si><si><t>spät</t></si></sst>'
    late = workbook('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>2</v></c></row>',
                    **{'xl/sharedStrings.xml': strings})  # fmt: skip
    assert extract_chat_office(late, '.xlsx', 50) == ('Blatt: Mai\nkurz\t…\nBlatt: Juni\n42\n', False)
    beyond = workbook('<row r="1"><c r="A1" t="s"><v>3</v></c></row>', **{'xl/sharedStrings.xml': strings})
    with pytest.raises(ValueError):
        extract_chat_office(beyond, '.xlsx', 50)
