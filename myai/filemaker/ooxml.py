"""Das Gemeinsame von Word- und Folien-Dateien: das Zip-Paket, Beziehungen und eingebettete Diagramme.

Die Pakete enthalten keine Makros und keine Verweise nach außen; jede Beziehung zeigt auf einen Teil im Paket.
"""

from __future__ import annotations

from io import BytesIO
import zipfile
from xml.sax.saxutils import escape

from myai.filemaker.layout import SERIES

XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_DATE = (1980, 1, 1, 0, 0, 0)
RELATION = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def text(value):
    return escape(str(value), {'"': '&quot;'})


def rels(entries):
    """``entries``: (Id, Art, Ziel) with the short relationship type."""
    body = ''.join(
        f'<Relationship Id="{ident}" Type="{kind if kind.startswith("http") else RELATION + kind}" Target="{target}"/>'
        for ident, kind, target in entries
    )
    return f'{XML}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>'


class Package:
    def __init__(self):
        self.parts = {}
        self.overrides = {}
        self.defaults = {
            'rels': 'application/vnd.openxmlformats-package.relationships+xml',
            'xml': 'application/xml',
        }

    def add(self, name, content, content_type=None):
        self.parts[name] = content.encode('utf-8') if isinstance(content, str) else content
        if content_type:
            self.overrides['/' + name] = content_type

    def core(self, title):
        self.add(
            'docProps/core.xml',
            f'{XML}<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{text(title)}</dc:title><dc:creator>MyAI</dc:creator>'
            '</cp:coreProperties>',
            'application/vnd.openxmlformats-package.core-properties+xml',
        )

    def data(self, main):
        """The finished file; ``main`` is the part the package opens with."""
        root = [('rId1', 'officeDocument', main)]
        if 'docProps/core.xml' in self.parts:
            root.append(
                ('rId2', 'http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties',
                 'docProps/core.xml')
            )  # fmt: skip
        self.add('_rels/.rels', rels(root))
        types = ''.join(f'<Default Extension="{ext}" ContentType="{kind}"/>' for ext, kind in self.defaults.items())
        types += ''.join(f'<Override PartName="{name}" ContentType="{kind}"/>' for name, kind in self.overrides.items())
        content = (
            f'{XML}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{types}</Types>'
        ).encode('utf-8')
        output = BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            for name, data in [('[Content_Types].xml', content), *self.parts.items()]:
                info = zipfile.ZipInfo(name, _DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        return output.getvalue()


# ---------------------------------------------------------------- charts


def _column(index):
    letters = ''
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _workbook(chart):
    """The numbers of a chart as a small workbook, so the chart can be edited in the program that opens the file."""
    import xlsxwriter

    output = BytesIO()
    with xlsxwriter.Workbook(
        output, {'in_memory': True, 'strings_to_formulas': False, 'strings_to_urls': False}
    ) as book:
        sheet = book.add_worksheet('Daten')
        for column, series in enumerate(chart['series'], 1):
            sheet.write_string(0, column, series['name'] or f'Reihe {column}')
        for row, label in enumerate(chart['labels'], 1):
            sheet.write_string(row, 0, label)
            for column, series in enumerate(chart['series'], 1):
                sheet.write_number(row, column, series['values'][row - 1])
    return output.getvalue()


def _cache(values, kind):
    points = ''.join(f'<c:pt idx="{i}"><c:v>{text(value)}</c:v></c:pt>' for i, value in enumerate(values))
    if kind == 'str':
        return f'<c:strCache><c:ptCount val="{len(values)}"/>{points}</c:strCache>'
    return f'<c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{len(values)}"/>{points}</c:numCache>'


def _series(chart):
    count = len(chart['labels'])
    parts = []
    for index, series in enumerate(chart['series']):
        column = _column(index + 1)
        color = SERIES[index % len(SERIES)]
        if chart['type'] == 'pie':
            style = ''.join(
                f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/><c:spPr><a:solidFill><a:srgbClr val="{SERIES[i % len(SERIES)]}"/>'
                '</a:solidFill></c:spPr></c:dPt>'
                for i in range(count)
            )
        elif chart['type'] == 'line':
            style = f'<c:spPr><a:ln w="28575"><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></a:ln></c:spPr><c:marker><c:symbol val="circle"/></c:marker>'
        else:
            style = (
                f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></c:spPr><c:invertIfNegative val="0"/>'
            )
        smooth = '<c:smooth val="0"/>' if chart['type'] == 'line' else ''
        parts.append(
            f'<c:ser><c:idx val="{index}"/><c:order val="{index}"/>'
            f'<c:tx><c:strRef><c:f>Daten!${column}$1</c:f>{_cache([series["name"] or f"Reihe {index + 1}"], "str")}</c:strRef></c:tx>'
            f'{style}<c:cat><c:strRef><c:f>Daten!$A$2:$A${count + 1}</c:f>{_cache(chart["labels"], "str")}</c:strRef></c:cat>'
            f'<c:val><c:numRef><c:f>Daten!${column}$2:${column}${count + 1}</c:f>{_cache(series["values"], "num")}</c:numRef></c:val>'
            f'{smooth}</c:ser>'
        )
    return ''.join(parts)


def chart_xml(chart):
    series = _series(chart)
    axes = (
        '<c:catAx><c:axId val="1"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/>'
        '<c:axPos val="b"/><c:numFmt formatCode="General" sourceLinked="0"/><c:majorTickMark val="none"/>'
        '<c:crossAx val="2"/><c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/></c:catAx>'
        '<c:valAx><c:axId val="2"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/>'
        '<c:axPos val="l"/><c:majorGridlines><c:spPr><a:ln w="6350"><a:solidFill><a:srgbClr val="D1D5DB"/></a:solidFill>'
        f'</a:ln></c:spPr></c:majorGridlines><c:numFmt formatCode="{_axis_format(chart)}" sourceLinked="0"/>'
        '<c:majorTickMark val="none"/><c:crossAx val="1"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
    )
    if chart['type'] == 'bar':
        plot = f'<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>{series}<c:gapWidth val="60"/><c:axId val="1"/><c:axId val="2"/></c:barChart>{axes}'
    elif chart['type'] == 'line':
        plot = f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{series}<c:marker val="1"/><c:axId val="1"/><c:axId val="2"/></c:lineChart>{axes}'
    else:
        plot = f'<c:pieChart><c:varyColors val="1"/>{series}<c:firstSliceAng val="0"/></c:pieChart>'
    legend = (
        '<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>'
        if chart['type'] == 'pie' or len(chart['series']) > 1
        else ''
    )
    title = (
        f'<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:pPr><a:defRPr sz="1600" b="1"/></a:pPr><a:r><a:rPr lang="de-DE" sz="1600" b="1"/>'
        f'<a:t>{text(chart["title"])}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>'
        if chart['title']
        else '<c:autoTitleDeleted val="1"/>'
    )
    return (
        f'{XML}<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<c:roundedCorners val="0"/><c:chart>{title}<c:plotArea><c:layout/>{plot}</c:plotArea>{legend}<c:plotVisOnly val="1"/></c:chart>'
        '<c:txPr><a:bodyPr/><a:p><a:pPr><a:defRPr sz="1200"/></a:pPr><a:endParaRPr lang="de-DE"/></a:p></c:txPr>'
        '<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData></c:chartSpace>'
    )


def _axis_format(chart):
    unit = chart['unit']
    if unit == '€':
        return '#,##0 [$€-407]'
    if unit == '%':
        return '0\\ &quot;%&quot;'
    return '#,##0.##'


def add_chart(package, folder, number, chart):
    """Writes ``folder``/charts/chartN.xml with its workbook; returns the part name."""
    name = f'{folder}/charts/chart{number}.xml'
    package.defaults['xlsx'] = XLSX_TYPE
    package.add(name, chart_xml(chart), 'application/vnd.openxmlformats-officedocument.drawingml.chart+xml')
    package.add(f'{folder}/embeddings/chart{number}.xlsx', _workbook(chart))
    package.add(f'{folder}/charts/_rels/chart{number}.xml.rels',
                rels([('rId1', 'package', f'../embeddings/chart{number}.xlsx')]))  # fmt: skip
    return name
