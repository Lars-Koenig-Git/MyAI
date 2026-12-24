"""Folien als PowerPoint-Datei (OOXML), aus dem Plan von ``slides.plan``.

Titel sind echte Platzhalter (Gliederung, Barrierefreiheit), Tabellen und Diagramme echte Objekte des Programms, die
sich dort weiter bearbeiten lassen. Keine Makros, keine Verweise nach außen.
"""

from __future__ import annotations

from myai.filemaker import layout, ooxml, slides as planning
from myai.filemaker.ooxml import XML, text

A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
NS = f'{A} {R} {P}'
_TYPE = 'application/vnd.openxmlformats-officedocument.presentationml.'
LOGO_ROOM = (150, 56)


def emu(points):
    return int(round(points * 12700))


def _xfrm(x, y, w, h, tag='a:xfrm'):
    return f'<{tag}><a:off x="{emu(x)}" y="{emu(y)}"/><a:ext cx="{emu(w)}" cy="{emu(h)}"/></{tag}>'


def _solid(color):
    return f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'


def _run(value, size, color=layout.INK, bold=False):
    return (
        f'<a:r><a:rPr lang="de-DE" sz="{int(size * 100)}" b="{int(bold)}" dirty="0">{_solid(color)}</a:rPr>'
        f'<a:t>{text(value)}</a:t></a:r>'
    )


def _paragraph(value, size, color=layout.INK, bold=False, align='l', bullet=None, level=0, space=0):
    if bullet is None:
        properties = f'<a:pPr algn="{align}" marL="0" indent="0"><a:buNone/></a:pPr>'
    else:
        margin = 22 + planning.INDENT * level
        properties = (
            f'<a:pPr algn="{align}" marL="{emu(margin)}" lvl="{level}" indent="{emu(-20)}"><a:spcAft><a:spcPts val="{space * 100}"/>'
            f'</a:spcAft><a:buClr><a:srgbClr val="{layout.ACCENT}"/></a:buClr><a:buFont typeface="Arial"/><a:buChar char="{bullet}"/></a:pPr>'
        )
    return f'<a:p>{properties}{_run(value, size, color, bold)}</a:p>'


class _Slide:
    def __init__(self):
        self.shapes = []
        self.next = 2
        self.relations = [('rId1', 'slideLayout', '../slideLayouts/slideLayout3.xml')]

    def relate(self, kind, target):
        ident = f'rId{len(self.relations) + 1}'
        self.relations.append((ident, kind, target))
        return ident

    def _id(self):
        self.next += 1
        return self.next

    def box(self, x, y, w, h, paragraphs, *, placeholder=None, anchor='t', fill=None, name='Text'):
        ident = self._id()
        kind = ' txBox="1"' if placeholder is None else ''
        nv = (
            f'<p:nvSpPr><p:cNvPr id="{ident}" name="{name} {ident}"/><p:cNvSpPr{kind}/>'
            f'<p:nvPr>{placeholder or ""}</p:nvPr></p:nvSpPr>'
        )
        properties = f'<p:spPr>{_xfrm(x, y, w, h)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{_solid(fill) if fill else "<a:noFill/>"}</p:spPr>'
        body = ''.join(paragraphs) or '<a:p><a:endParaRPr lang="de-DE"/></a:p>'
        self.shapes.append(
            f'<p:sp>{nv}{properties}<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="{anchor}">'
            f'<a:noAutofit/></a:bodyPr><a:lstStyle/>{body}</p:txBody></p:sp>'
        )

    def rectangle(self, x, y, w, h, color):
        ident = self._id()
        self.shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name="Fläche {ident}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr>{_xfrm(x, y, w, h)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{_solid(color)}<a:ln><a:noFill/></a:ln></p:spPr></p:sp>'
        )

    def picture(self, x, y, w, h, relation, name):
        ident = self._id()
        self.shapes.append(
            f'<p:pic><p:nvPicPr><p:cNvPr id="{ident}" name="{name}" descr="Logo"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
            f'<p:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr>{_xfrm(x, y, w, h)}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        )

    def frame(self, x, y, w, h, data, name):
        ident = self._id()
        self.shapes.append(
            f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{ident}" name="{name} {ident}"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
            f'{_xfrm(x, y, w, h, "p:xfrm")}<a:graphic>{data}</a:graphic></p:graphicFrame>'
        )

    def xml(self, background=None):
        bg = f'<p:bg><p:bgPr>{_solid(background)}<a:effectLst/></p:bgPr></p:bg>' if background else ''
        return (
            f'{XML}<p:sld {NS}><p:cSld>{bg}<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            f'<p:grpSpPr/>{"".join(self.shapes)}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
        )


def _cell(lines, size, fill, color, bold, align):
    body = ''.join(_paragraph(line, size, color, bold, align) for line in lines)
    border = ''.join(f'<a:{side} w="6350">{_solid(layout.LINE)}</a:{side}>' for side in ('lnL', 'lnR', 'lnT', 'lnB'))
    return (
        f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{body}</a:txBody><a:tcPr marL="{emu(7)}" marR="{emu(7)}" marT="{emu(4)}" marB="{emu(4)}" anchor="ctr">'
        f'{border}{_solid(fill)}</a:tcPr></a:tc>'
    )


def _table(slide, part):
    widths = part['widths']
    grid = ''.join(f'<a:gridCol w="{emu(width)}"/>' for width in widths)
    aligns = ['r' if right else 'l' for right in part['right']]

    def row(lines, height, bold=False, fill='FFFFFF', color=layout.INK):
        cells = ''.join(
            _cell(cell, planning.TABLE_SIZE, fill, color, bold, align) for cell, align in zip(lines, aligns)
        )
        return f'<a:tr h="{emu(height)}">{cells}</a:tr>'

    body = row(part['head'], part['head_height'], True, layout.ACCENT, 'FFFFFF')
    total_height = part['head_height']
    for index, (lines, height, bold) in enumerate(part['rows']):
        body += row(lines, height, bold, layout.SOFT if bold or index % 2 else 'FFFFFF')
        total_height += height
    data = (
        '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1"/><a:tblGrid>{grid}</a:tblGrid>{body}</a:tbl></a:graphicData>'
    )
    slide.frame(planning.LEFT, planning.BODY_TOP, sum(widths), total_height, data, 'Tabelle')


def _decorate(slide, part, look, number):
    title_size = planning.title_size(part['title'])
    slide.box(
        planning.LEFT, 36, planning.ROOM, 80, [_paragraph(part['title'], title_size, layout.INK, True)],
        placeholder='<p:ph type="title"/>', anchor='b', name='Titel',
    )  # fmt: skip
    slide.rectangle(planning.LEFT, 120, 60, 3, layout.ACCENT)
    if look.get('fuss'):
        slide.box(planning.LEFT, 512, 600, 16, [_paragraph(layout.fit(look['fuss'], 11, 600), 11, layout.MUTED)])
    slide.box(850, 512, 62, 16, [_paragraph(str(number), 11, layout.MUTED, align='r')])


def _logo(look, width=LOGO_ROOM[0], height=LOGO_ROOM[1]):
    logo = look.get('logo')
    if not logo:
        return None
    scale = min(width / logo['width'], height / logo['height'], 1)
    return logo['width'] * scale, logo['height'] * scale


def _slide(part, look, number, package, counters):
    slide = _Slide()
    background = None
    logo = _logo(look)
    if part['type'] == 'title':
        slide.relations[0] = ('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml')
        slide.rectangle(0, 0, 14, planning.HEIGHT, layout.ACCENT)
        lines = layout.wrap(part['title'], 40, planning.ROOM - 20, True)
        size = 40 if len(lines) <= 3 else 30
        if look.get('kopf'):
            slide.box(
                72, 86, planning.ROOM, 22, [_paragraph(layout.fit(look['kopf'], 14, planning.ROOM), 14, layout.MUTED)]
            )
        slide.box(72, 130, planning.ROOM - 40, 190, [_paragraph(part['title'], size, layout.INK, True)],
                  placeholder='<p:ph type="ctrTitle"/>', anchor='b', name='Titel')  # fmt: skip
        slide.rectangle(72, 338, 80, 4, layout.ACCENT)
        slide.box(72, 360, planning.ROOM - 40, 60, [_paragraph(part['subtitle'], 20, layout.MUTED)],
                  placeholder='<p:ph type="subTitle" idx="1"/>', name='Untertitel')  # fmt: skip
        if logo:
            relation = slide.relate('image', f'../media/logo.{look["logo"]["ext"]}')
            slide.picture(planning.WIDTH - 48 - logo[0], 40, logo[0], logo[1], relation, 'Logo')
        if look.get('fuss'):
            slide.box(
                72, 500, planning.ROOM, 16, [_paragraph(layout.fit(look['fuss'], 11, planning.ROOM), 11, layout.MUTED)]
            )
    elif part['type'] == 'closing':
        background = layout.ACCENT
        slide.box(96, 150, 768, 130, [_paragraph(part['title'], 36, 'FFFFFF', True, 'ctr')],
                  placeholder='<p:ph type="title"/>', anchor='b', name='Titel')  # fmt: skip
        slide.box(96, 310, 768, 90, [_paragraph(part['subtitle'], 20, 'FFFFFF', align='ctr')])
    else:
        _decorate(slide, part, look, number)
        if part['type'] == 'text':
            paragraphs = [
                _paragraph(value, planning.BULLET_SIZE, bullet='•' if level == 0 else '–', level=level,
                           space=planning.BULLET_GAP)
                for level, value in part['bullets']
            ]  # fmt: skip
            slide.box(planning.LEFT, planning.BODY_TOP, planning.ROOM, planning.BODY_HEIGHT, paragraphs,
                      placeholder='<p:ph idx="1"/>', name='Punkte')  # fmt: skip
            slide.relations[0] = ('rId1', 'slideLayout', '../slideLayouts/slideLayout2.xml')
        elif part['type'] == 'table':
            _table(slide, part)
        else:
            counters['chart'] += 1
            ooxml.add_chart(package, 'ppt', counters['chart'], part['chart'])
            relation = slide.relate('chart', f'../charts/chart{counters["chart"]}.xml')
            data = (
                '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
                f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" r:id="{relation}"/></a:graphicData>'
            )
            slide.frame(planning.LEFT, planning.BODY_TOP, planning.ROOM, planning.BODY_HEIGHT - 6, data, 'Diagramm')
    return slide, background


def build(spec, look):
    parts = planning.plan(spec, look)
    package = ooxml.Package()
    package.core(spec['title'])
    font = look.get('schrift') or 'Calibri'
    if look.get('logo'):
        package.defaults[look['logo']['ext']] = look['logo']['mime']
        package.add(f'ppt/media/logo.{look["logo"]["ext"]}', look['logo']['data'])
    counters = {'chart': 0}
    presentation_rels = [('rId1', 'slideMaster', 'slideMasters/slideMaster1.xml')]
    ids = []
    notes = [index for index, part in enumerate(parts, 1) if part.get('notes')]
    for number, part in enumerate(parts, 1):
        slide, background = _slide(part, look, number, package, counters)
        if part.get('notes'):
            slide.relate('notesSlide', f'../notesSlides/notesSlide{number}.xml')
            package.add(f'ppt/notesSlides/notesSlide{number}.xml', _notes(part['notes']), _TYPE + 'notesSlide+xml')
            package.add(
                f'ppt/notesSlides/_rels/notesSlide{number}.xml.rels',
                ooxml.rels([('rId1', 'notesMaster', '../notesMasters/notesMaster1.xml'),
                            ('rId2', 'slide', f'../slides/slide{number}.xml')]),
            )  # fmt: skip
        package.add(f'ppt/slides/slide{number}.xml', slide.xml(background), _TYPE + 'slide+xml')
        package.add(f'ppt/slides/_rels/slide{number}.xml.rels', ooxml.rels(slide.relations))
        presentation_rels.append((f'rId{number + 1}', 'slide', f'slides/slide{number}.xml'))
        ids.append(f'<p:sldId id="{255 + number}" r:id="rId{number + 1}"/>')
    extra = len(parts) + 2
    notes_list = ''
    if notes:
        presentation_rels.append((f'rId{extra}', 'notesMaster', 'notesMasters/notesMaster1.xml'))
        notes_list = f'<p:notesMasterIdLst><p:notesMasterId r:id="rId{extra}"/></p:notesMasterIdLst>'
        package.add('ppt/notesMasters/notesMaster1.xml', _NOTES_MASTER, _TYPE + 'notesMaster+xml')
        package.add(
            'ppt/notesMasters/_rels/notesMaster1.xml.rels', ooxml.rels([('rId1', 'theme', '../theme/theme2.xml')])
        )
        package.add('ppt/theme/theme2.xml', _theme(font), 'application/vnd.openxmlformats-officedocument.theme+xml')
        extra += 1
    presentation_rels.append((f'rId{extra}', 'theme', 'theme/theme1.xml'))
    presentation_rels.append((f'rId{extra + 1}', 'presProps', 'presProps.xml'))
    package.add(
        'ppt/presentation.xml',
        f'{XML}<p:presentation {NS} saveSubsetFonts="1"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'{notes_list}<p:sldIdLst>{"".join(ids)}</p:sldIdLst><p:sldSz cx="{emu(planning.WIDTH)}" cy="{emu(planning.HEIGHT)}"/>'
        '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>',
        _TYPE + 'presentation.main+xml',
    )
    package.add('ppt/_rels/presentation.xml.rels', ooxml.rels(presentation_rels))
    package.add('ppt/presProps.xml', f'{XML}<p:presentationPr {NS}/>', _TYPE + 'presProps+xml')
    package.add('ppt/theme/theme1.xml', _theme(font), 'application/vnd.openxmlformats-officedocument.theme+xml')
    _master(package)
    return package.data('ppt/presentation.xml')


def _notes(value):
    body = ''.join(f'<a:p><a:r><a:rPr lang="de-DE"/><a:t>{text(line)}</a:t></a:r></a:p>' for line in value.split('\n'))
    return (
        f'{XML}<p:notes {NS}><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Folienbild"/><p:cNvSpPr/><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notizen"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>{body}</p:txBody></p:sp></p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>'
    )


def _placeholder(ident, name, ph, x, y, w, h):
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{ident}" name="{name}"/><p:cNvSpPr/><p:nvPr>{ph}</p:nvPr></p:nvSpPr>'
        f'<p:spPr>{_xfrm(x, y, w, h)}</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="de-DE"/></a:p></p:txBody></p:sp>'
    )


def _tree(shapes):
    return (
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        f'{shapes}</p:spTree>'
    )


_MAP = (
    'bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" '
    'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"'
)
_TITLE_PH = _placeholder(2, 'Titel', '<p:ph type="title"/>', planning.LEFT, 36, planning.ROOM, 80)
_BODY_PH = _placeholder(3, 'Inhalt', '<p:ph type="body" idx="1"/>', planning.LEFT, 130, planning.ROOM, 370)
_NOTES_MASTER = (
    f'{XML}<p:notesMaster {NS}><p:cSld>'
    + _tree(
        _placeholder(2, 'Folienbild', '<p:ph type="sldImg" idx="2"/>', 54, 54, 432, 243)
        + _placeholder(3, 'Notizen', '<p:ph type="body" sz="quarter" idx="3"/>', 54, 330, 432, 300)
    )
    + f'</p:cSld><p:clrMap {_MAP}/></p:notesMaster>'
)


def _master(package):
    package.add(
        'ppt/slideMasters/slideMaster1.xml',
        f'{XML}<p:sldMaster {NS}><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        f'{_tree(_TITLE_PH + _BODY_PH)}</p:cSld><p:clrMap {_MAP}/><p:sldLayoutIdLst>'
        '<p:sldLayoutId id="2147483649" r:id="rId1"/><p:sldLayoutId id="2147483650" r:id="rId2"/>'
        '<p:sldLayoutId id="2147483651" r:id="rId3"/></p:sldLayoutIdLst><p:txStyles>'
        '<p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="3000" b="1"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill>'
        '<a:latin typeface="+mj-lt"/></a:defRPr></a:lvl1pPr></p:titleStyle>'
        '<p:bodyStyle><a:lvl1pPr marL="342900" indent="-342900"><a:buFont typeface="Arial"/><a:buChar char="•"/>'
        '<a:defRPr sz="2000"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr></p:bodyStyle>'
        '<p:otherStyle/></p:txStyles></p:sldMaster>',
        _TYPE + 'slideMaster+xml',
    )
    package.add(
        'ppt/slideMasters/_rels/slideMaster1.xml.rels',
        ooxml.rels([
            ('rId1', 'slideLayout', '../slideLayouts/slideLayout1.xml'),
            ('rId2', 'slideLayout', '../slideLayouts/slideLayout2.xml'),
            ('rId3', 'slideLayout', '../slideLayouts/slideLayout3.xml'),
            ('rId4', 'theme', '../theme/theme1.xml'),
        ]),
    )  # fmt: skip
    layouts = (
        ('title', 'Titelfolie', _placeholder(2, 'Titel', '<p:ph type="ctrTitle"/>', 72, 130, 824, 190)
         + _placeholder(3, 'Untertitel', '<p:ph type="subTitle" idx="1"/>', 72, 360, 824, 60)),
        ('obj', 'Titel und Inhalt', _TITLE_PH + _placeholder(3, 'Inhalt', '<p:ph idx="1"/>', 48, 130, 864, 370)),
        ('titleOnly', 'Nur Titel', _TITLE_PH),
    )  # fmt: skip
    for number, (kind, name, shapes) in enumerate(layouts, 1):
        package.add(
            f'ppt/slideLayouts/slideLayout{number}.xml',
            f'{XML}<p:sldLayout {NS} type="{kind}" preserve="1"><p:cSld name="{name}">{_tree(shapes)}</p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>',
            _TYPE + 'slideLayout+xml',
        )
        package.add(
            f'ppt/slideLayouts/_rels/slideLayout{number}.xml.rels',
            ooxml.rels([('rId1', 'slideMaster', '../slideMasters/slideMaster1.xml')]),
        )


def _theme(font):
    colors = (('dk1', layout.INK), ('lt1', 'FFFFFF'), ('dk2', '1F2933'), ('lt2', layout.SOFT))
    colors += tuple((f'accent{i + 1}', color) for i, color in enumerate((*layout.SERIES, '6B7280')))
    colors += (('hlink', layout.ACCENT), ('folHlink', '6B4C9A'))
    scheme = ''.join(f'<a:{name}><a:srgbClr val="{color}"/></a:{name}>' for name, color in colors)
    face = f'<a:latin typeface="{text(font)}"/><a:ea typeface=""/><a:cs typeface=""/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    line = f'<a:ln w="9525">{fill}<a:prstDash val="solid"/></a:ln>'
    effect = '<a:effectStyle><a:effectLst/></a:effectStyle>'
    return (
        f'{XML}<a:theme {A} name="MyAI"><a:themeElements><a:clrScheme name="MyAI">{scheme}</a:clrScheme>'
        f'<a:fontScheme name="MyAI"><a:majorFont>{face}</a:majorFont><a:minorFont>{face}</a:minorFont></a:fontScheme>'
        f'<a:fmtScheme name="MyAI"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>{line * 3}</a:lnStyleLst>'
        f'<a:effectStyleLst>{effect * 3}</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )
