"""Word-Datei (OOXML) aus den Blöcken von ``spec``, mit Kopfzeile, Fußzeile, Logo und Schrift des Projekts.

Echte Überschriften-Formate und Listen, Tabellen mit wiederholter Kopfzeile, bearbeitbare Diagramme. Keine Makros, keine
Verweise nach außen.
"""

from __future__ import annotations

from datetime import date

from myai.filemaker import layout, ooxml, slides, values
from myai.filemaker.ooxml import XML, text

NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
    'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
)
_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
TEXT_WIDTH = 9072  # twips: A4 with 2.5 cm margins
EMU_PER_TWIP = 635


def _run(value, bold=False, mono=False, size=None, color=None):
    properties = ''.join(
        part
        for part in (
            '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>' if mono else '',
            '<w:b/>' if bold else '',
            f'<w:color w:val="{color}"/>' if color else '',
            f'<w:sz w:val="{size * 2}"/>' if size else '',
        )
    )
    pieces = str(value).split('\t')
    content = '<w:tab/>'.join(f'<w:t xml:space="preserve">{text(piece)}</w:t>' for piece in pieces)
    return f'<w:r>{"<w:rPr>" + properties + "</w:rPr>" if properties else ""}{content}</w:r>'


def _paragraph(runs, style=None, extra=''):
    properties = (f'<w:pStyle w:val="{style}"/>' if style else '') + extra
    return f'<w:p>{"<w:pPr>" + properties + "</w:pPr>" if properties else ""}{runs}</w:p>'


def _field(instruction):
    return (
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        f'<w:r><w:instrText xml:space="preserve"> {instruction} </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
    )


def _table(table):
    header, rows, sums, right = slides.table_text(table)
    widths = layout.shares(header, rows + ([sums] if sums else []), TEXT_WIDTH / 20, 10, padding=12)
    widths = [int(width * 20) for width in widths]
    grid = ''.join(f'<w:gridCol w:w="{width}"/>' for width in widths)

    def row(cells, *, head=False, bold=False):
        parts = []
        for cell, width, is_right in zip(cells, widths, right):
            fill = layout.ACCENT if head else layout.SOFT if bold else None
            shade = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ''
            align = '<w:jc w:val="right"/>' if is_right else ''
            lines = str(cell).split('\n')
            content = ''.join(
                _paragraph(_run(line, bold=head or bold, color='FFFFFF' if head else None), 'TableText', align)
                for line in lines
            )
            parts.append(f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>{content}</w:tc>')
        properties = '<w:trPr><w:tblHeader/></w:trPr>' if head else '<w:trPr><w:cantSplit/></w:trPr>'
        return f'<w:tr>{properties}{"".join(parts)}</w:tr>'

    border = ''.join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="{layout.LINE}"/>'
        for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV')
    )
    body = row(header, head=True) + ''.join(row(item) for item in rows) + (row(sums, bold=True) if sums else '')
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{border}</w:tblBorders>'
        '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="90" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tblCellMar>'
        f'</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{body}</w:tbl>' + _paragraph('', 'TableText')
    )


def _drawing(ident, width, height, data, name):
    return (
        f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{width}" cy="{height}"/>'
        f'<wp:docPr id="{ident}" name="{name} {ident}"/><a:graphic>{data}</a:graphic></wp:inline></w:drawing></w:r>'
    )


def _logo_drawing(look, relation):
    logo = look['logo']
    scale = min(150 / logo['width'], 48 / logo['height'], 1)
    width, height = int(logo['width'] * scale * 12700), int(logo['height'] * scale * 12700)
    data = (
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>'
        '<pic:nvPicPr><pic:cNvPr id="1" name="Logo"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{width}" cy="{height}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        '</pic:pic></a:graphicData>'
    )
    return _drawing(900, width, height, data, 'Logo')


def build(spec, look):
    package = ooxml.Package()
    package.core(spec['title'])
    relations = [('rId1', 'styles', 'styles.xml'), ('rId2', 'numbering', 'numbering.xml')]
    body = [_paragraph(_run(spec['title']), 'Title')]
    subtitle = spec['subtitle'] or values.shown('date', date.today())
    body.append(_paragraph(_run(subtitle), 'Subtitle'))
    charts, lists, ordered = 0, [], None
    for block in spec['blocks']:
        kind = block[0]
        if kind != 'bullet':
            ordered = None
        if kind == 'heading':
            body.append(_paragraph(_run(block[2]), f'Heading{block[1]}'))
        elif kind == 'para':
            body.append(_paragraph(''.join(_run(value, bold) for value, bold in block[1])))
        elif kind == 'code':
            body.append(_paragraph(_run(block[1], mono=True, size=9), 'Code'))
        elif kind == 'bullet':
            _level, runs, numbered = block[1], block[2], block[3]
            if numbered:
                if ordered is None:
                    ordered = len(lists) + 2
                    lists.append(ordered)
                number = ordered
            else:
                number, ordered = 1, None
            extra = f'<w:numPr><w:ilvl w:val="{block[1]}"/><w:numId w:val="{number}"/></w:numPr>'
            body.append(_paragraph(''.join(_run(value, bold) for value, bold in runs), 'ListParagraph', extra))
        elif kind == 'table':
            body.append(_table(block[1]))
        elif kind == 'chart':
            charts += 1
            ooxml.add_chart(package, 'word', charts, block[1])
            ident = f'rId{len(relations) + 1}'
            relations.append((ident, 'chart', f'charts/chart{charts}.xml'))
            data = (
                '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
                f'<c:chart r:id="{ident}"/></a:graphicData>'
            )
            body.append(_paragraph(_drawing(charts, TEXT_WIDTH * EMU_PER_TWIP, 3_200_000, data, 'Diagramm')))
    header, footer = _header_footer(package, look, relations)
    section = (
        f'<w:sectPr>{header}{footer}<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1417" w:right="1417" w:bottom="1134" w:left="1417" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>'
    )
    package.add(
        'word/document.xml',
        f'{XML}<w:document {NS}><w:body>{"".join(body)}{section}</w:body></w:document>',
        _TYPE + 'document.main+xml',
    )
    package.add('word/styles.xml', _styles(look.get('schrift') or 'Calibri'), _TYPE + 'styles+xml')
    package.add('word/numbering.xml', _numbering(lists), _TYPE + 'numbering+xml')
    package.add('word/_rels/document.xml.rels', ooxml.rels(relations))
    return package.data('word/document.xml')


def _header_footer(package, look, relations):
    head, foot = '', ''
    logo = look.get('logo')
    if logo or look.get('kopf'):
        content = ''
        if logo:
            package.defaults[logo['ext']] = logo['mime']
            package.add(f'word/media/logo.{logo["ext"]}', logo['data'])
            package.add('word/_rels/header1.xml.rels', ooxml.rels([('rId1', 'image', f'media/logo.{logo["ext"]}')]))
            content += _paragraph(_logo_drawing(look, 'rId1'), 'Header', '<w:jc w:val="right"/>')
        if look.get('kopf'):
            content += _paragraph(_run(look['kopf'], bold=True), 'Header')
        package.add('word/header1.xml', f'{XML}<w:hdr {NS}>{content}</w:hdr>', _TYPE + 'header+xml')
        ident = f'rId{len(relations) + 1}'
        relations.append((ident, 'header', 'header1.xml'))
        head = f'<w:headerReference w:type="default" r:id="{ident}"/>'
    content = ''
    if look.get('fuss'):
        content += _paragraph(_run(look['fuss']), 'Footer')
    content += _paragraph(
        _run('Seite ') + _field('PAGE') + _run(' von ') + _field('NUMPAGES'), 'Footer', '<w:jc w:val="right"/>'
    )
    package.add('word/footer1.xml', f'{XML}<w:ftr {NS}>{content}</w:ftr>', _TYPE + 'footer+xml')
    ident = f'rId{len(relations) + 1}'
    relations.append((ident, 'footer', 'footer1.xml'))
    foot = f'<w:footerReference w:type="default" r:id="{ident}"/>'
    return head, foot


def _style(ident, name, run='', paragraph='', based='Normal', kind='paragraph'):
    base = f'<w:basedOn w:val="{based}"/>' if based else ''
    return (
        f'<w:style w:type="{kind}" w:styleId="{ident}"><w:name w:val="{name}"/>{base}<w:next w:val="Normal"/><w:qFormat/>'
        f'<w:pPr>{paragraph}</w:pPr><w:rPr>{run}</w:rPr></w:style>'
    )


def _heading(ident, name, level, size, before):
    return _style(
        ident, name, f'<w:b/><w:color w:val="{layout.ACCENT}"/><w:sz w:val="{size}"/>',
        f'<w:keepNext/><w:spacing w:before="{before}" w:after="100"/><w:outlineLvl w:val="{level}"/>',
    )  # fmt: skip


def _styles(font):
    font = text(font)
    normal = (
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:style>'
    )
    styles = (
        normal
        + _style(
            'Title', 'Title', f'<w:b/><w:color w:val="{layout.INK}"/><w:sz w:val="44"/>', '<w:spacing w:after="60"/>'
        )
        + _style(
            'Subtitle', 'Subtitle', f'<w:color w:val="{layout.MUTED}"/><w:sz w:val="22"/>', '<w:spacing w:after="360"/>'
        )
        + _heading('Heading1', 'heading 1', 0, 30, 320)
        + _heading('Heading2', 'heading 2', 1, 26, 240)
        + _heading('Heading3', 'heading 3', 2, 22, 200)
        + _style('ListParagraph', 'List Paragraph', paragraph='<w:spacing w:after="60"/>')
        + _style(
            'TableText', 'Table Text', '<w:sz w:val="19"/>', '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>'
        )
        + _style('Code', 'Code', paragraph='<w:spacing w:after="0"/>')
        + _style('Header', 'header', f'<w:color w:val="{layout.INK}"/><w:sz w:val="20"/>', '<w:spacing w:after="0"/>')
        + _style('Footer', 'footer', f'<w:color w:val="{layout.MUTED}"/><w:sz w:val="17"/>', '<w:spacing w:after="0"/>')
    )
    return (
        f'{XML}<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr>'
        f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:cs="{font}"/><w:sz w:val="21"/><w:lang w:val="de-DE"/></w:rPr></w:rPrDefault>'
        f'</w:docDefaults>{styles}</w:styles>'
    )


def _levels(fmt, texts):
    return ''.join(
        f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{mark}"/><w:lvlJc w:val="left"/>'
        f'<w:pPr><w:ind w:left="{720 * (level + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
        for level, mark in enumerate(texts)
    )


def _numbering(lists):
    bullets = f'<w:abstractNum w:abstractNumId="0">{_levels("bullet", ["•", "–", "▪"])}</w:abstractNum>'
    numbers = f'<w:abstractNum w:abstractNumId="1">{_levels("decimal", ["%1.", "%2.", "%3."])}</w:abstractNum>'
    nums = '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    nums += ''.join(
        f'<w:num w:numId="{number}"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>'
        for number in lists
    )
    return f'{XML}<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">{bullets}{numbers}{nums}</w:numbering>'
