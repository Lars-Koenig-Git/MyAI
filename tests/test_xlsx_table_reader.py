"""The fast Excel reader of the tables (``iter_xlsx_table``) against random and hostile sheets; synthetic only."""

from io import BytesIO
import random
import struct
import time
import zipfile

import pytest

from myai.engine import xlsx_reader as xr

MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'
W = f'<worksheet xmlns="{MAIN}">'
STYLES = (
    f'<styleSheet xmlns="{MAIN}"><numFmts count="2"><numFmt numFmtId="164" formatCode="#,##0.00 &quot;€&quot;"/>'
    '<numFmt numFmtId="165" formatCode="yyyy-mm-dd"/></numFmts><cellXfs count="6"><xf numFmtId="0"/>'
    '<xf numFmtId="14"/><xf numFmtId="9"/><xf numFmtId="164"/><xf numFmtId="20"/><xf numFmtId="165"/></cellXfs>'
    '</styleSheet>'
)


def _book(sheet, shared=None, *, manifest=False, extra=None, level=6):
    out = BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=level) as archive:
        archive.writestr('xl/worksheets/sheet1.xml', sheet)
        if shared is not None:
            archive.writestr('xl/sharedStrings.xml', shared)
        if manifest:
            archive.writestr('xl/workbook.xml', f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
                             '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')  # fmt: skip
            archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" '
                             f'Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')  # fmt: skip
            archive.writestr('xl/styles.xml', STYLES)
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    return out.getvalue()


def _letters(column):
    name = ''
    while column:
        column, rest = divmod(column - 1, 26)
        name = chr(65 + rest) + name
    return name


class _Sheet:
    """A random sheet: mostly what spreadsheet programs write, now and then something they never would."""

    def __init__(self, rnd):
        self.rnd = rnd
        self.shared = rnd.randint(0, 4)
        self.tame = rnd.random() < 0.7  # only what spreadsheet programs write

    def pick(self, *options):
        return self.rnd.choice(options)

    def text(self):
        body = self.pick('a', 'Grüße', ' vor', '', '😀', '&amp;', '<![CDATA[<x>]]>', 'a<!--c-->b', '07.12.2026', '12')
        if self.rnd.random() < 0.1:
            body += '<t>innen</t>danach'
        return f'<t{self.pick("", " xml:space=\"preserve\"")}>{body}</t>'

    def rich(self):
        return ''.join(
            self.pick(self.text(), f'<r><rPr><b/></rPr>{self.text()}</r>', f'<rPh sb="0" eb="1">{self.text()}</rPh>',
                      '<!-- k -->', '<x>fremd</x>')
            for _ in range(self.rnd.randint(0, 3))
        )  # fmt: skip

    def value(self, kind):
        if kind == 's' and self.tame and self.shared:
            return str(self.rnd.randrange(self.shared))
        if kind == 's':
            return self.pick(*[str(n) for n in range(self.shared)] or ['0'], str(self.shared), 'x', '')
        return self.pick('42', '3.5', '1.5E-3', '46000.5', '0', '-1', '', ' 7 ', 'abc', '1e400', '0.019', '4<!--x-->2')

    def cell(self, row, state):
        kinds = (None, None, 'n', 's', 's', 'inlineStr', 'str', 'b', 'e')
        kind = self.pick(*(kind for kind in kinds if kind != 's' or self.shared or not self.tame))
        state['column'] += self.pick(1, 1, 2, 5) if self.tame else self.pick(1, 1, 1, 2, 5, 0, -1, 300)
        letters = _letters(max(state['column'], 1))
        if self.tame:
            address = self.pick(None, f'{letters}{row}') if state['named'] else None
        else:
            address = self.pick(
                None, f'{letters}{row}', f'{letters}{row + 1}', f'{letters.lower()}{row}', letters, 'XFE1'
            )
        attributes = '' if address is None else f' r="{address}"'
        attributes += '' if kind is None else f' t="{kind}"'
        attributes += self.pick(
            '', '', ' s="1"', ' s="2"', ' s="3"', ' s="4"', ' s="5"', ' s="9"', *[' s="x"'][self.tame :]
        )
        if self.tame and kind == 's':
            inner = self.pick('', '<f>A1+1</f>') + f'<v>{self.value(kind)}</v>'
        else:
            inner = ''.join(
                self.pick(f'<v>{self.value(kind)}</v>', f'<is>{self.rich()}</is>', '<f>A1+1</f>', self.text(), '<x/>')
                for _ in range(self.pick(0, 1, 1, 1, 2))
            )
        return f'<c{attributes}>{inner}</c>'

    def sheet(self):
        rows, number = [], 0
        for _ in range(self.pick(0, 1, 2, 3, 5, 8)):
            number += self.pick(1, 1, 1, 3) if self.tame else self.pick(1, 1, 1, 3, 0)
            given = self.pick(None, number) if self.tame else self.pick(None, number, number, number - 1, 0, 'x')
            state = {'column': 0, 'named': self.rnd.random() < 0.8}
            cells = ''.join(self.cell(max(number, 1), state) for _ in range(self.pick(0, 1, 2, 3, 4)))
            rows.append(f'<row{"" if given is None else f" r={chr(34)}{given}{chr(34)}"}>{cells}</row>')
            if self.rnd.random() < 0.05:
                rows.append('<grp><row r="99"><c><v>9</v></c></row></grp>')
        return W + '<sheetData>' + ''.join(rows) + '</sheetData></worksheet>'

    def strings(self):
        items = [f'<si>{self.rich()}</si>' for _ in range(self.shared)]
        if not self.tame and self.rnd.random() < 0.1:
            items.append(f'<si>{self.text()}<si>{self.text()}</si></si>')
        return f'<sst xmlns="{MAIN}">' + ''.join(items) + '</sst>'


def _outcome(read):
    try:
        return [[str(value) for value in cells] for cells in read()]
    except xr.TooWide:
        return 'zu breit'
    except ValueError:
        return 'abgelehnt'


def test_random_sheets_read_as_the_element_tree_reader_reads_them():
    """Was der schnelle Leser liest, liest der Elementbaum-Leser (Vorschau, Diagramme) genauso; was er ablehnt, ist
    nie ein Absturz. Er ist strenger (Zeilennummern), nie lockerer."""
    rnd = random.Random(14)
    kinds = set()
    for _ in range(1000):
        sheet = _Sheet(rnd)
        strings = sheet.strings() if sheet.tame or rnd.random() < 0.8 else None
        data = _book(sheet.sheet(), strings, manifest=rnd.random() < 0.8)

        def full():
            for _, cells in xr.iter_xlsx_rows(data, sheet=0):
                if cells is not None:
                    dense = [''] * (cells[-1][0] if cells else 0)
                    if len(dense) > 256:
                        raise xr.TooWide()
                    for column, value in cells:
                        dense[column - 1] = value
                    yield dense

        def fast():
            numbers = []
            for number, cells in xr.iter_xlsx_table(data, 0, max_columns=256, max_elements=10_000):
                assert 0 < number <= 1_048_576 and (not numbers or number > numbers[-1])
                numbers.append(number)
                yield cells

        old, new = _outcome(full), _outcome(fast)
        kinds.add(new if isinstance(new, str) else 'gelesen')
        if isinstance(new, list):
            assert new == old
        elif new == 'zu breit':
            assert old in ('zu breit', 'abgelehnt')
    assert kinds == {'gelesen', 'abgelehnt', 'zu breit'}


ROW = '<row r="1"><c r="A1" t="inlineStr"><is><t>Kopf</t></is></c></row>'
ONE = W + '<sheetData><row><c t="s"><v>0</v></c></row></sheetData></worksheet>'


def _lying_size():
    """The archive says 300 bytes, the stream holds 13 MB."""
    data = bytearray(_book(W + '<sheetData>' + ROW * 200_000 + '</sheetData></worksheet>', level=9))
    struct.pack_into('<I', data, data.rfind(b'PK\x01\x02') + 24, 300)
    struct.pack_into('<I', data, data.find(b'PK\x03\x04') + 22, 300)
    return bytes(data)


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(_book('<!DOCTYPE worksheet>' + W + f'<sheetData>{ROW}</sheetData></worksheet>'), id='doctype'),
        pytest.param(
            _book(
                (
                    '<!DOCTYPE w [<!ENTITY a "bbb">]>' + W + '<sheetData><row><c t="str"><v>&a;</v></c></row>'
                    '</sheetData></worksheet>'
                ).encode('utf-16')
            ),
            id='doctype-utf16',
        ),  # fmt: skip
        pytest.param(
            _book(W + '<sheetData><row><c t="str"><v>&fremd;</v></c></row></sheetData></worksheet>'),
            id='unknown-entity',
        ),  # fmt: skip
        pytest.param(_book(ONE, f'<!DOCTYPE sst><sst xmlns="{MAIN}"><si><t>a</t></si></sst>'), id='sst-doctype'),
        pytest.param(
            _book(
                ONE,
                f'<!DOCTYPE s [<!ENTITY x SYSTEM "file:///etc/hostname">]><sst xmlns="{MAIN}"><si>'
                '<t>&x;</t></si></sst>',
            ),
            id='sst-external',
        ),  # fmt: skip
        pytest.param(
            _book(
                ONE,
                f'<!DOCTYPE s [<!ENTITY % p SYSTEM "http://127.0.0.1:9/x"> %p;]><sst xmlns="{MAIN}">'
                '<si><t>a</t></si></sst>',
            ),
            id='sst-parameter',
        ),  # fmt: skip
        pytest.param(
            _book(ONE, f'<sst xmlns="{MAIN}">' + '<si>' * 8000 + '<t>a</t>' * 8000 + '</si>' * 8000 + '</sst>'),
            id='sst-nested',
        ),  # fmt: skip
        pytest.param(
            _book(W + '<sheetData><row><c>' + '<x>' * 61 + '</x>' * 61 + '<v>1</v></c></row></sheetData></worksheet>'),
            id='deep-cell',
        ),  # fmt: skip
        pytest.param(
            _book(W + '<sheetData>' + ROW + '<!--' + 'k' * (9 * 2**20) + '--></sheetData></worksheet>', level=9),
            id='9-mib-between-rows',
        ),  # fmt: skip
        pytest.param(_lying_size(), id='lying-size'),
    ],
)
def test_hostile_workbooks_are_refused_quickly(data):
    start = time.monotonic()
    with pytest.raises(ValueError):
        list(xr.iter_xlsx_table(data, 0, max_columns=256, max_elements=10_000_000))
    assert time.monotonic() - start < 5


def test_only_visible_worksheets_come_and_rows_keep_their_place():
    extra = {
        'xl/workbook.xml': f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets><sheet name="Geheim" sheetId="1" '
        'state="hidden" r:id="rId1"/><sheet name="Sehr geheim" sheetId="2" state="veryHidden" r:id="rId2"/>'
        '<sheet name="Offen" sheetId="3" r:id="rId3"/></sheets></workbook>',
        'xl/_rels/workbook.xml.rels': f'<Relationships xmlns="{PKG}">'
        + ''.join(
            f'<Relationship Id="rId{n}" Type="{REL}/worksheet" Target="worksheets/sheet{n}.xml"/>' for n in (1, 2, 3)
        )
        + '</Relationships>',
        'xl/worksheets/sheet2.xml': W
        + '<sheetData><row><c t="str"><v>SEHR GEHEIM</v></c></row></sheetData></worksheet>',
        'xl/worksheets/sheet3.xml': W
        + '<sheetData><row><c r="D42" t="str"><v>offen</v></c></row></sheetData></worksheet>',
    }
    data = _book(W + '<sheetData><row><c t="str"><v>GEHEIM</v></c></row></sheetData></worksheet>', extra=extra)
    assert xr.xlsx_sheets(data) == [('Offen', '3')]
    assert list(xr.iter_xlsx_table(data, 0)) == [(42, ['', '', '', 'offen'])]
    for sheet in (1, -1):
        with pytest.raises(ValueError):
            list(xr.iter_xlsx_table(data, sheet))
    outside = dict(extra)
    outside['xl/_rels/workbook.xml.rels'] = extra['xl/_rels/workbook.xml.rels'].replace(
        'Target="worksheets/sheet3.xml"', 'Target="../../../../etc/hostname"'
    )
    with pytest.raises(ValueError):
        xr.xlsx_sheets(_book(W + '<sheetData/></worksheet>', extra=outside))
