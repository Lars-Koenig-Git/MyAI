"""Artificial PDFs for the PDF tests and the browser run (built with pypdf, nothing from real documents)."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

A4 = (595, 842)


def _name(value):
    return NameObject(value)


def _rect(values):
    return ArrayObject(FloatObject(value) for value in values)


def _font():
    return DictionaryObject(
        {
            _name('/Type'): _name('/Font'),
            _name('/Subtype'): _name('/Type1'),
            _name('/BaseFont'): _name('/Helvetica'),
            _name('/Encoding'): _name('/WinAnsiEncoding'),
        }
    )


def _text(value):
    return value.encode('cp1252').replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')


def _page(writer, lines, *, size=A4, rotate=0, boxes=()):
    """A page with printed lines [(x, y, text)] and empty boxes [(x, y, w, h)] (y from the bottom)."""
    page = writer.add_blank_page(*size)
    font = writer._add_object(_font())
    page[_name('/Resources')] = DictionaryObject({_name('/Font'): DictionaryObject({_name('/F1'): font})})
    parts = [b'BT /F1 12 Tf']
    for x, y, text in lines:
        parts.append(b'1 0 0 1 %d %d Tm (%s) Tj' % (x, y, _text(text)))
    parts.append(b'ET')
    for x, y, w, h in boxes:
        parts.append(b'%d %d %d %d re S' % (x, y, w, h))
    stream = DecodedStreamObject()
    stream.set_data(b'\n'.join(parts))
    page[_name('/Contents')] = writer._add_object(stream)
    if rotate:
        page[_name('/Rotate')] = NumberObject(rotate)
    return page


def _appearance(writer, width, height, content=b''):
    stream = DecodedStreamObject()
    stream.set_data(content)
    stream.update(
        {
            _name('/Type'): _name('/XObject'),
            _name('/Subtype'): _name('/Form'),
            _name('/BBox'): _rect((0, 0, width, height)),
        }
    )
    return writer._add_object(stream)


def _widget(writer, page, rect, extra):
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    widget = DictionaryObject(
        {
            _name('/Type'): _name('/Annot'),
            _name('/Subtype'): _name('/Widget'),
            _name('/Rect'): _rect(rect),
            _name('/P'): page.indirect_reference,
            _name('/F'): NumberObject(4),
            _name('/MK'): DictionaryObject({_name('/BC'): _rect((0.3, 0.3, 0.3))}),
        }
    )
    widget.update(extra)
    if '/AS' in widget:  # a box: the cross other programs draw for it
        widget['/MK'][_name('/CA')] = TextStringObject('8')
    if '/AP' not in widget:
        widget[_name('/AP')] = DictionaryObject({_name('/N'): _appearance(writer, width, height)})
    reference = writer._add_object(widget)
    page.setdefault(_name('/Annots'), ArrayObject()).append(reference)
    return reference


def _check_states(writer, size, on):
    cross = b'q 1 w 2 2 m %d %d l 2 %d m %d 2 l S Q' % (size - 2, size - 2, size - 2, size - 2)
    return DictionaryObject(
        {
            _name('/N'): DictionaryObject(
                {
                    _name(on): _appearance(writer, size, size, cross),
                    _name('/Off'): _appearance(writer, size, size),
                }
            )
        }
    )


def form_pdf(*, rotate=0, extra=None):
    """A one-page form: two text fields, a checkbox, a choice list, a radio pair and a signature line."""
    writer = PdfWriter()
    page = _page(
        writer,
        [
            (60, 780, 'Anmeldung zum Lesekreis (erfundenes Formular)'),
            (60, 730, 'Name'),
            (60, 690, 'Bemerkung'),
            (84, 613, 'Ich bringe Kuchen mit'),
            (60, 570, 'Wochentag'),
            (84, 523, 'Vormittag'),
            (204, 523, 'Nachmittag'),
            (60, 420, 'Unterschrift'),
        ],
        rotate=rotate,
    )
    page_ref = page.indirect_reference
    appearance = TextStringObject('/Helv 11 Tf 0 g')
    fields = ArrayObject()

    def field(values, rect=None):
        entry = DictionaryObject(values)
        if rect is not None:
            return _widget(writer, page, rect, entry)
        return writer._add_object(entry)

    fields.append(
        field(
            {
                _name('/FT'): _name('/Tx'),
                _name('/T'): TextStringObject('name'),
                _name('/TU'): TextStringObject('Name'),
                _name('/V'): TextStringObject(''),
                _name('/DA'): appearance,
            },
            (150, 722, 420, 744),
        )
    )
    fields.append(
        field(
            {
                _name('/FT'): _name('/Tx'),
                _name('/T'): TextStringObject('bemerkung'),
                _name('/Ff'): NumberObject(1 << 12),
                _name('/V'): TextStringObject(''),
                _name('/DA'): appearance,
            },
            (150, 640, 420, 704),
        )
    )
    fields.append(
        field(
            {
                _name('/FT'): _name('/Btn'),
                _name('/T'): TextStringObject('kuchen'),
                _name('/V'): _name('/Off'),
                _name('/AS'): _name('/Off'),
                _name('/AP'): _check_states(writer, 14, '/Ja'),
            },
            (60, 610, 74, 624),
        )
    )
    fields.append(
        field(
            {
                _name('/FT'): _name('/Ch'),
                _name('/T'): TextStringObject('wochentag'),
                _name('/Ff'): NumberObject(1 << 17),
                _name('/Opt'): ArrayObject(
                    [
                        TextStringObject('Montag'),
                        ArrayObject([TextStringObject('mi'), TextStringObject('Mittwoch')]),
                        TextStringObject('Freitag'),
                    ]
                ),
                _name('/V'): TextStringObject('Montag'),
                _name('/DA'): appearance,
            },
            (150, 562, 320, 584),
        )
    )
    radio = DictionaryObject(
        {
            _name('/FT'): _name('/Btn'),
            _name('/T'): TextStringObject('zeit'),
            _name('/Ff'): NumberObject((1 << 15) | (1 << 14)),
            _name('/V'): _name('/Off'),
            _name('/Kids'): ArrayObject(),
        }
    )
    radio_ref = writer._add_object(radio)
    for state, x in (('/vormittag', 60), ('/nachmittag', 180)):
        radio['/Kids'].append(
            _widget(
                writer,
                page,
                (x, 520, x + 14, 534),
                {
                    _name('/Parent'): radio_ref,
                    _name('/AS'): _name('/Off'),
                    _name('/AP'): _check_states(writer, 14, state),
                },
            )
        )
    fields.append(radio_ref)
    fields.append(
        field(
            {_name('/FT'): _name('/Sig'), _name('/T'): TextStringObject('unterschrift')},
            (150, 400, 420, 450),
        )
    )
    assert page.indirect_reference == page_ref
    writer._root_object[_name('/AcroForm')] = writer._add_object(
        DictionaryObject(
            {
                _name('/Fields'): fields,
                _name('/DA'): appearance,
                _name('/DR'): DictionaryObject(
                    {_name('/Font'): DictionaryObject({_name('/Helv'): writer._add_object(_font())})}
                ),
            }
        )
    )
    if extra:
        extra(writer, page)
    return _bytes(writer)


def plain_pdf(*, pages=1, rotate=0, size=A4):
    """A printed form without fields: lines and boxes to write on."""
    writer = PdfWriter()
    for number in range(pages):
        _page(
            writer,
            [
                (60, size[1] - 62, f'Rückmeldung zum Sommerfest (erfunden), Seite {number + 1}'),
                (60, size[1] - 142, 'Name: ______________________________'),
                (84, size[1] - 199, 'Ich komme'),
                (60, size[1] - 422, 'Unterschrift: ______________________________'),
            ],
            size=size,
            rotate=rotate,
            boxes=[(60, size[1] - 202, 14, 14)],
        )
    return _bytes(writer)


def active_content(writer, page):
    """What a foreign PDF may carry and a filled copy must not: scripts, a file, launch and web actions."""

    def action(kind, **values):
        entry = DictionaryObject({_name('/Type'): _name('/Action'), _name('/S'): _name(kind)})
        for key, value in values.items():
            entry[_name('/' + key)] = value
        return entry

    script = action('/JavaScript', JS=TextStringObject('app.alert("MYAISKRIPTOEFFNEN")'))
    writer._root_object[_name('/OpenAction')] = writer._add_object(script)
    writer._root_object[_name('/AA')] = DictionaryObject(
        {_name('/WC'): action('/JavaScript', JS=TextStringObject('app.alert("MYAISKRIPTSCHLIESSEN")'))}
    )
    writer.add_attachment('beilage.txt', b'MYAIEINGEBETTETEDATEI')
    named = action('/JavaScript', JS=TextStringObject('app.alert("MYAISKRIPTNAMEN")'))
    writer._root_object['/Names'][_name('/JavaScript')] = DictionaryObject(
        {_name('/Names'): ArrayObject([TextStringObject('start'), writer._add_object(named)])}
    )
    page[_name('/AA')] = DictionaryObject(
        {_name('/O'): action('/JavaScript', JS=TextStringObject('app.alert("MYAISKRIPTSEITE")'))}
    )
    for annotation in page.get('/Annots', ()):
        widget = annotation.get_object()
        if widget.get('/T') == 'name':
            widget[_name('/AA')] = DictionaryObject(
                {_name('/K'): action('/JavaScript', JS=TextStringObject('event.value = "MYAISKRIPTFELD"'))}
            )
    for number, entry in enumerate(
        (
            action('/Launch', F=TextStringObject('MYAISTARTEPROGRAMM.exe')),
            action('/URI', URI=TextStringObject('https://myaifremdeseite.invalid/')),
        )
    ):
        link = DictionaryObject(
            {
                _name('/Type'): _name('/Annot'),
                _name('/Subtype'): _name('/Link'),
                _name('/Rect'): _rect((60, 300 - 30 * number, 200, 320 - 30 * number)),
                _name('/Border'): ArrayObject(NumberObject(0) for _ in range(3)),
                _name('/A'): entry,
            }
        )
        page.setdefault(_name('/Annots'), ArrayObject()).append(writer._add_object(link))
    # The same under other names: a link's second action, an entry of the PDF's own making, a list.
    for annotation in page['/Annots']:
        link = annotation.get_object()
        if link.get('/Subtype') == '/Link':
            link[_name('/PA')] = writer._add_object(
                action('/URI', URI=TextStringObject('https://myaizweiteseite.invalid/'))
            )
    page[_name('/MyAIEigenes')] = action('/Launch', F=TextStringObject('MYAIEIGENERSCHLUESSEL.exe'))
    page[_name('/MyAIListe')] = ArrayObject(
        [writer._add_object(action('/SubmitForm', F=TextStringObject('https://myailistenziel.invalid/')))]
    )
    # The document information: its title is text and stays; a file and a script hang on it.
    writer.add_metadata({'/Title': 'Anmeldung (erfunden)', '/Author': 'MYAIVERFASSERIN'})
    file = DecodedStreamObject()
    file.set_data(b'MYAIINFODATEI')
    file[_name('/Type')] = _name('/EmbeddedFile')
    writer._info[_name('/Beilage')] = writer._add_object(file)
    writer._info[_name('/Subject')] = writer._add_object(
        action('/JavaScript', JS=TextStringObject('app.alert("MYAISKRIPTINFO")'))
    )


ACTIVE_MARKS = (
    b'myaizweiteseite',
    b'MYAIEIGENERSCHLUESSEL',
    b'myailistenziel',
    b'MYAIINFODATEI',
    b'MYAISKRIPTINFO',
    b'MYAISKRIPTOEFFNEN',
    b'MYAISKRIPTSCHLIESSEN',
    b'MYAISKRIPTNAMEN',
    b'MYAISKRIPTSEITE',
    b'MYAISKRIPTFELD',
    b'MYAIEINGEBETTETEDATEI',
    b'MYAISTARTEPROGRAMM',
    b'myaifremdeseite',
)


def heavy_pdf(*, pages=40, shared=True, inside_form=False, megabytes=1.0):
    """A small file whose pages unpack into a lot of drawing without any text.

    `shared`: all pages use the same content and the same fonts. Otherwise every page has fonts
    of its own. `inside_form`: the drawing sits in a form that each page draws many times.
    """
    writer = PdfWriter()
    drawing = DecodedStreamObject()
    drawing.set_data(b'q Q\n' * int(megabytes * 250_000))
    if inside_form:
        drawing.update(
            {_name('/Type'): _name('/XObject'), _name('/Subtype'): _name('/Form'), _name('/BBox'): _rect((0, 0, 9, 9))}
        )
        form = writer._add_object(drawing.flate_encode())
        calls = DecodedStreamObject()
        calls.set_data(b'/Viel Do\n' * 200)
        content = writer._add_object(calls)
    else:
        form = None
        content = writer._add_object(drawing.flate_encode())
    font = writer._add_object(_font())

    def resources():
        entry = DictionaryObject({_name('/Font'): DictionaryObject({_name('/F1'): font})})
        if form is not None:
            entry[_name('/XObject')] = DictionaryObject({_name('/Viel'): form})
        return entry

    common = writer._add_object(resources())
    first = _page(writer, [(60, 780, 'Davor steht Text (erfunden)')])
    del first
    for _ in range(pages):
        page = writer.add_blank_page(*A4)
        page[_name('/Contents')] = content
        page[_name('/Resources')] = common if shared else resources()
    return _bytes(writer)


def many_choices_pdf(*, fields=400, options=400, length=400):
    """A small form whose choice lists all point at one long list of choices."""
    writer = PdfWriter()
    page = _page(writer, [(60, 780, 'Viele Listen (erfunden)')])
    choices = writer._add_object(
        ArrayObject(TextStringObject(f'{number:04d} ' + 'x' * length) for number in range(options))
    )
    kids = ArrayObject()
    for number in range(fields):
        left, bottom = 60 + (number % 20) * 24, 700 - (number // 20) * 14
        kids.append(
            _widget(
                writer,
                page,
                (left, bottom, left + 20, bottom + 10),
                {
                    _name('/FT'): _name('/Ch'),
                    _name('/Ff'): NumberObject(1 << 17),
                    _name('/T'): TextStringObject(f'liste{number}'),
                    _name('/Opt'): choices,
                },
            )
        )
    writer._root_object[_name('/AcroForm')] = DictionaryObject({_name('/Fields'): kids})
    return _bytes(writer)


def picture_pdf():
    """A page with a line of print and a red square stored as a JPEG 2000 picture (needs Pillow to build)."""
    from PIL import Image

    packed = BytesIO()
    Image.new('RGB', (64, 64), (200, 30, 30)).save(packed, 'JPEG2000')
    writer = PdfWriter()
    page = _page(writer, [(60, 780, 'Bild im PDF (erfunden)')])
    picture = DecodedStreamObject()
    picture._data = packed.getvalue()
    picture.update(
        {
            _name('/Type'): _name('/XObject'),
            _name('/Subtype'): _name('/Image'),
            _name('/Width'): NumberObject(64),
            _name('/Height'): NumberObject(64),
            _name('/ColorSpace'): _name('/DeviceRGB'),
            _name('/BitsPerComponent'): NumberObject(8),
            _name('/Filter'): _name('/JPXDecode'),
        }
    )
    page['/Resources'][_name('/XObject')] = DictionaryObject({_name('/Bild'): writer._add_object(picture)})
    content = page['/Contents'].get_object()
    # The square: 200 points wide, its lower left corner at (100, 400).
    content.set_data(content.get_data() + b'\nq 200 0 0 200 100 400 cm /Bild Do Q')
    return _bytes(writer)


def cyclic_form_pdf(*, pages=3, calls=200):
    """Pages that draw a form which draws itself: a reader that follows it never ends by itself."""
    writer = PdfWriter()
    loop = DecodedStreamObject()
    loop.set_data(b'/Selbst Do\n' * calls)
    loop.update(
        {_name('/Type'): _name('/XObject'), _name('/Subtype'): _name('/Form'), _name('/BBox'): _rect((0, 0, 9, 9))}
    )
    form = writer._add_object(loop)
    form.get_object()[_name('/Resources')] = DictionaryObject(
        {_name('/XObject'): DictionaryObject({_name('/Selbst'): form})}
    )
    for number in range(pages):
        page = _page(writer, [(60, 780, f'Schleife (erfunden), Seite {number + 1}')])
        page['/Resources'][_name('/XObject')] = DictionaryObject({_name('/Selbst'): form})
        content = page['/Contents'].get_object()
        content.set_data(content.get_data() + b'\n' + b'/Selbst Do\n' * calls)
    return _bytes(writer)


def odd_fonts_pdf(*, pages=3, fonts=30):
    """Pages with many fonts of an encoding nobody knows: a reader may complain once per font and page."""
    writer = PdfWriter()
    for number in range(pages):
        page = _page(writer, [(60, 780, f'Seltsame Schriften (erfunden), Seite {number + 1}')])
        lines = [b'BT']
        for index in range(fonts):
            font = _font()
            font[_name('/Encoding')] = _name(f'/MyAIUnbekannt{index}')
            page['/Resources']['/Font'][_name(f'/S{index}')] = writer._add_object(font)
            lines.append(b'/S%d 8 Tf 1 0 0 1 60 %d Tm (x) Tj' % (index, 700 - 10 * index))
        lines.append(b'ET')
        content = page['/Contents'].get_object()
        content.set_data(content.get_data() + b'\n' + b'\n'.join(lines))
    return _bytes(writer)


def locked_pdf():
    writer = PdfWriter()
    _page(writer, [(60, 780, 'Geschützt (erfunden)')])
    writer.encrypt('erfundenes-kennwort')
    return _bytes(writer)


def _bytes(writer):
    output = BytesIO()
    writer.write(output)
    return output.getvalue()
