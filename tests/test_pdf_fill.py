"""Filling and signing PDFs with pypdf: artificial PDFs only, results read back with pypdf."""

from io import BytesIO
import json
import logging
import struct
import time
import zlib

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
)

from myai import pdf_fill
from tools import pdf_samples

ANSWERS = {
    'name': 'Änne Müller',
    'bemerkung': 'Zeile eins\nZeile zwei',
    'kuchen': True,
    'wochentag': 'mi',
    'zeit': '/nachmittag',
}


def _signature(size=(300, 100)):
    image = Image.new('RGBA', size, (0, 0, 0, 0))
    ImageDraw.Draw(image).line([(10, 80), (100, 20), (150, 70), (290, 30)], fill=(10, 20, 120, 255), width=4)
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def _everything(data):
    """All bytes of a PDF with every stream unpacked: where hidden content would show."""
    reader = PdfReader(BytesIO(data))
    parts = [data]
    for number in range(1, reader.trailer['/Size']):
        try:
            item = IndirectObject(number, 0, reader).get_object()
        except Exception:
            continue
        if isinstance(item, StreamObject):
            parts.append(item.get_data())
    return b'\n'.join(parts)


def _values(data):
    return {name: field.get('/V') for name, field in (PdfReader(BytesIO(data)).get_fields() or {}).items()}


def test_form_fields_are_described_as_the_person_sees_them():
    described = pdf_fill.describe(pdf_samples.form_pdf())
    assert described['pages'] == [{'width': 595.0, 'height': 842.0}]
    fields = {field['name']: field for field in described['fields']}
    assert list(fields) == ['name', 'bemerkung', 'kuchen', 'wochentag', 'zeit'], 'no signature field, in page order'
    assert fields['name'] == {
        'type': 'text',
        'multiline': False,
        'value': '',
        'name': 'name',
        'label': 'Name',
        'places': [{'page': 0, 'rect': [150.0, 98.0, 270.0, 22.0]}],
    }
    assert fields['bemerkung']['multiline'] is True
    assert (fields['kuchen']['type'], fields['kuchen']['value'], fields['kuchen']['state']) == ('check', False, '/Ja')
    assert fields['wochentag']['options'] == [
        {'value': 'Montag', 'label': 'Montag'},
        {'value': 'mi', 'label': 'Mittwoch'},
        {'value': 'Freitag', 'label': 'Freitag'},
    ]
    assert (fields['wochentag']['value'], fields['wochentag']['free']) == ('Montag', False)
    assert [place['state'] for place in fields['zeit']['places']] == ['/vormittag', '/nachmittag']
    assert all('node' not in field and 'widgets' not in field for field in described['fields'])


def test_a_turned_page_gives_the_shown_size_and_field_places():
    described = pdf_fill.describe(pdf_samples.form_pdf(rotate=90))
    assert described['pages'] == [{'width': 842.0, 'height': 595.0}]
    name = next(field for field in described['fields'] if field['name'] == 'name')
    # The field lies 150…420 from the left and 722…744 from the bottom of the unturned page.
    assert name['places'][0]['rect'] == [722.0, 150.0, 22.0, 270.0]
    assert pdf_fill.describe(pdf_samples.plain_pdf(pages=2)) == {
        'pages': [{'width': 595.0, 'height': 842.0}] * 2,
        'fields': [],
    }


def test_filled_fields_stay_fields_without_a_signature():
    original = pdf_samples.form_pdf()
    filled, fixed = pdf_fill.fill(original, ANSWERS, [])
    assert fixed is False
    assert _values(filled) == {
        'name': 'Änne Müller',
        'bemerkung': 'Zeile eins\nZeile zwei',
        'kuchen': '/Ja',
        'wochentag': 'mi',
        'zeit': '/nachmittag',
        'unterschrift': None,
    }
    reader = PdfReader(BytesIO(filled))
    assert bool(reader.trailer['/Root']['/AcroForm']['/NeedAppearances']), 'viewers draw the answers their way'
    states = {
        str(widget.get('/T') or widget['/Parent'].get('/T')) + ':' + str(widget['/AS'])
        for widget in (entry.get_object() for entry in reader.pages[0]['/Annots'])
        if '/AS' in widget
    }
    assert states == {'kuchen:/Ja', 'zeit:/Off', 'zeit:/nachmittag'}
    radio = next(
        field for field in reader.trailer['/Root']['/AcroForm']['/Fields'] if field.get_object().get('/T') == 'zeit'
    )
    assert isinstance(radio.get_object()['/V'], NameObject), 'a box state is a name, not a text'
    # Filled again: the person corrects an answer, the rest stays.
    again, _ = pdf_fill.fill(filled, {'name': 'Bert Beispiel', 'kuchen': False, 'zeit': ''}, [])
    assert _values(again)['name'] == 'Bert Beispiel' and _values(again)['wochentag'] == 'mi'
    assert _values(again)['kuchen'] == '/Off' and _values(again)['zeit'] == '/Off'
    assert _values(original)['name'] == '', 'the original is untouched'


def test_a_signature_fixes_the_answers_in_the_page():
    pieces = [
        {'type': 'signature', 'page': 0, 'x': 150, 'y': 392, 'width': 150, 'height': 50, 'image': _signature()},
        {'type': 'text', 'page': 0, 'x': 60, 'y': 500, 'size': 12, 'text': 'Köln, 6.12.2026\n(zweite Zeile)'},
        {'type': 'cross', 'page': 0, 'x': 300, 'y': 500, 'size': 14},
    ]
    signed, fixed = pdf_fill.fill(pdf_samples.form_pdf(), ANSWERS, pieces)
    assert fixed is True
    reader = PdfReader(BytesIO(signed))
    assert reader.get_fields() in (None, {}) and '/AcroForm' not in reader.trailer['/Root']
    page = reader.pages[0]
    assert not [entry for entry in page.get('/Annots', []) if entry.get_object().get('/Subtype') == '/Widget']
    text = page.extract_text()
    for expected in ('Änne Müller', 'Zeile eins', 'Zeile zwei', 'Mittwoch', 'Köln, 6.12.2026', '(zweite Zeile)'):
        assert expected in text, expected
    assert 'Montag' not in text, 'the answer chosen before is gone'
    images = [image for image in page.images]
    assert len(images) == 1 and images[0].image.size == (300, 100)
    assert images[0].image.mode == 'RGBA', 'the signature stays see-through'
    # The same picture placed twice is stored once.
    twice, _ = pdf_fill.fill(pdf_samples.plain_pdf(), {}, [pieces[0], {**pieces[0], 'y': 600}])
    assert len(list(PdfReader(BytesIO(twice)).pages[0].images)) == 1


def test_fixing_draws_every_box_once_and_only_the_chosen_ones():
    signed, _ = pdf_fill.fill(
        pdf_samples.form_pdf(),
        {'zeit': '/vormittag'},
        [{'type': 'signature', 'page': 0, 'x': 150, 'y': 392, 'width': 150, 'height': 50, 'image': _signature()}],
    )
    page = PdfReader(BytesIO(signed)).pages[0]
    content = page.get_contents().get_data()
    drawn = [name for name in page['/Resources']['/XObject'] if b'%s Do' % name.encode() in content]
    forms = [name for name in drawn if page['/Resources']['/XObject'][name].get('/Subtype') == '/Form']
    # name, bemerkung, kuchen (off), wochentag, zeit ×2, unterschrift: one look each.
    assert len(forms) == 7
    crosses = [name for name in forms if b' l S' in page['/Resources']['/XObject'][name].get_data()]
    assert len(crosses) == 1, 'only „Vormittag“ is crossed; „Kuchen“ stays empty'
    assert 'Montag' in page.extract_text(), 'an answer the PDF already held is drawn too'


def test_text_cross_and_signature_land_where_they_were_placed_on_a_turned_page():
    for turn in (0, 90, 180, 270):
        data = pdf_samples.plain_pdf(rotate=turn)
        width, height = (842, 595) if turn in (90, 270) else (595, 842)
        result, fixed = pdf_fill.fill(
            data,
            {},
            [
                {'type': 'text', 'page': 0, 'x': 100, 'y': 200, 'size': 10, 'text': 'Erika Beispiel'},
                {'type': 'signature', 'page': 0, 'x': 40, 'y': 60, 'width': 120, 'height': 40, 'image': _signature()},
            ],
        )
        assert fixed is True
        page = PdfReader(BytesIO(result)).pages[0]
        assert page.rotation == turn
        found = []

        def visit(text, matrix, text_matrix, font, size):
            if 'Erika' in text:
                found.append((matrix, text_matrix))

        page.extract_text(visitor_text=visit)
        (matrix, text_matrix), *_ = found
        a, b, c, d, e, f = matrix
        x, y = text_matrix[4], text_matrix[5]
        own = (a * x + c * y + e, b * x + d * y + f)  # in the page's own coordinates
        # Shown: 100 from the left, base line 0.95 × 10 below 200 from the top.
        shown_x, shown_y = 100, 200 + 9.5
        expected = {
            0: (shown_x, 842 - shown_y),
            90: (595 - (595 - shown_y), shown_x),
            180: (595 - shown_x, shown_y),
            270: (595 - shown_y, 842 - shown_x),
        }[turn]
        assert own == pytest.approx(expected, abs=0.01), turn
        assert (width, height) == tuple(pdf_fill.describe(data)['pages'][0].values())


def test_scripts_files_and_actions_of_a_foreign_pdf_do_not_reach_the_copy():
    foreign = pdf_samples.form_pdf(extra=pdf_samples.active_content)
    assert all(mark in _everything(foreign) for mark in pdf_samples.ACTIVE_MARKS), 'the sample carries them all'
    for pieces in (
        [],
        [{'type': 'signature', 'page': 0, 'x': 1, 'y': 1, 'width': 60, 'height': 20, 'image': _signature()}],
    ):
        copy, _ = pdf_fill.fill(foreign, {'name': 'Änne Müller'}, pieces)
        everything = _everything(copy)
        for mark in pdf_samples.ACTIVE_MARKS:
            assert mark not in everything, mark
        reader = PdfReader(BytesIO(copy))
        root = reader.trailer['/Root']
        assert not {'/OpenAction', '/AA', '/Names'} & set(root.keys())
        assert not list(reader.attachment_list)
        page = reader.pages[0]
        assert '/AA' not in page
        links = [entry.get_object() for entry in page['/Annots'] if entry.get_object().get('/Subtype') == '/Link']
        assert len(links) == 2 and all('/A' not in link for link in links), 'the frames stay, where they lead does not'
        assert all('/PA' not in link for link in links) and '/MyAIEigenes' not in page and not page['/MyAIListe']
        info = reader.trailer['/Info']
        assert info['/Title'] == 'Anmeldung (erfunden)' and info['/Author'] == 'MYAIVERFASSERIN'
        assert not {'/Beilage', '/Subject'} & set(info.keys())
        assert all(isinstance(value, str) for value in info.values())
        for entry in page['/Annots']:
            assert '/AA' not in entry.get_object()
    # Describing and reading never runs or follows anything either: the sample opens like any other.
    assert [field['name'] for field in pdf_fill.describe(foreign)['fields']][0] == 'name'


def test_a_jump_inside_the_document_stays_but_leads_nowhere_else():
    def extra(writer, page):
        jump = DictionaryObject(
            {
                NameObject('/S'): NameObject('/GoTo'),
                NameObject('/D'): TextStringObject('ziel'),
                NameObject('/Next'): DictionaryObject(
                    {
                        NameObject('/S'): NameObject('/URI'),
                        NameObject('/URI'): TextStringObject('https://weiter.invalid/'),
                    }
                ),
            }
        )
        link = DictionaryObject(
            {
                NameObject('/Type'): NameObject('/Annot'),
                NameObject('/Subtype'): NameObject('/Link'),
                NameObject('/A'): jump,
            }
        )
        page['/Annots'].append(writer._add_object(link))

    copy, _ = pdf_fill.fill(pdf_samples.form_pdf(extra=extra), {}, [])
    links = [
        entry.get_object()
        for entry in PdfReader(BytesIO(copy)).pages[0]['/Annots']
        if entry.get_object().get('/Subtype') == '/Link'
    ]
    assert links[0]['/A'] == {'/S': '/GoTo', '/D': 'ziel'}


@pytest.mark.parametrize(
    'data, message, status',
    [
        (b'Hallo, ich bin ein Text.', 'Das ist kein PDF.', 415),
        (b'%PDF-1.7\nkaputt', 'Das PDF ist beschädigt und lässt sich nicht lesen.', 422),
        (pdf_samples.plain_pdf()[:700], 'Das PDF ist beschädigt und lässt sich nicht lesen.', 422),
        (pdf_samples.locked_pdf(), 'Das PDF ist mit einem Kennwort geschützt. MyAI kann es so nicht öffnen.', 422),
        (b'%PDF-1.7\n' + b'0' * pdf_fill.MAX_PDF_BYTES, 'Das PDF ist größer als 10 MB.', 413),
        (pdf_samples.plain_pdf(pages=pdf_fill.MAX_PAGES + 1), 'Das PDF hat mehr als 200 Seiten.', 413),
    ],
)
def test_unreadable_locked_and_oversized_pdfs_get_a_plain_reason(data, message, status):
    for use in (pdf_fill.describe, pdf_fill.extract_text, lambda value: pdf_fill.fill(value, {}, [])):
        with pytest.raises(pdf_fill.PdfError) as caught:
            use(data)
        assert (str(caught.value), caught.value.status) == (message, status)


def test_answers_that_do_not_belong_to_the_form_are_refused():
    form = pdf_samples.form_pdf()
    for values in (
        {'gibt-es-nicht': 'x'},
        {'unterschrift': 'x'},  # signature fields are not filled with text
        {'kuchen': 'ja'},
        {'name': True},
        {'wochentag': 'Sonntag'},
        {'zeit': '/abends'},
        {'../../etc/passwd': 'x'},
    ):
        with pytest.raises(pdf_fill.PdfError, match='passen nicht zu diesem Formular'):
            pdf_fill.fill(form, values, [])
    with pytest.raises(pdf_fill.PdfError, match='zu viel Text'):
        pdf_fill.fill(form, {'name': 'x' * (pdf_fill.MAX_TEXT + 1)}, [])


def test_a_locked_field_is_shown_but_not_changed():
    def extra(writer, page):
        for entry in page['/Annots']:
            widget = entry.get_object()
            if widget.get('/T') == 'name':
                widget[NameObject('/Ff')] = NumberObject(1)
                widget[NameObject('/V')] = TextStringObject('Kundennummer 4711')

    form = pdf_samples.form_pdf(extra=extra)
    name = next(field for field in pdf_fill.describe(form)['fields'] if field['name'] == 'name')
    assert (name['readonly'], name['value']) == (True, 'Kundennummer 4711')
    with pytest.raises(pdf_fill.PdfError, match='passen nicht zu diesem Formular'):
        pdf_fill.fill(form, {'name': 'geändert'}, [])
    filled, _ = pdf_fill.fill(form, {'kuchen': True}, [])
    assert _values(filled)['name'] == 'Kundennummer 4711'


def test_pieces_outside_the_bounds_and_bad_signatures_are_refused():
    plain = pdf_samples.plain_pdf()
    good = {'type': 'text', 'page': 0, 'x': 10, 'y': 10, 'size': 12, 'text': 'x'}
    for change in (
        {'page': 1},
        {'page': -1},
        {'page': True},
        {'x': float('nan')},
        {'x': 1e9},
        {'size': 500},
        {'size': None},
        {'text': 5},
        {'type': 'bild'},
    ):
        with pytest.raises(pdf_fill.PdfError, match='nicht lesbar'):
            pdf_fill.fill(plain, {}, [{**good, **change}])
    with pytest.raises(pdf_fill.PdfError, match='zu viele Einträge'):
        pdf_fill.fill(plain, {}, [good] * (pdf_fill.MAX_ADDED + 1))
    box = {'type': 'signature', 'page': 0, 'x': 10, 'y': 10, 'width': 100, 'height': 30}
    jpeg = BytesIO()
    Image.new('RGB', (10, 10)).save(jpeg, 'JPEG')
    huge = b'\x89PNG\r\n\x1a\n' + b''.join(
        struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
        for kind, body in ((b'IHDR', struct.pack('>IIBBBBB', 9000, 9000, 8, 6, 0, 0, 0)), (b'IEND', b''))
    )
    for image in (jpeg.getvalue(), b'\x89PNG\r\n\x1a\nkaputt', huge, b'', 'text'):
        with pytest.raises(pdf_fill.PdfError, match='Unterschrift ist kein brauchbares Bild|nicht lesbar'):
            pdf_fill.fill(plain, {}, [{**box, 'image': image}])


def test_fields_pypdf_cannot_draw_get_a_simple_look(monkeypatch):
    def broken(self, *args, **kwargs):
        raise RuntimeError('unusual form')

    monkeypatch.setattr(PdfWriter, 'update_page_form_field_values', broken)
    signed, _ = pdf_fill.fill(
        pdf_samples.form_pdf(),
        ANSWERS,
        [{'type': 'signature', 'page': 0, 'x': 150, 'y': 392, 'width': 150, 'height': 50, 'image': _signature()}],
    )
    text = PdfReader(BytesIO(signed)).pages[0].extract_text()
    for expected in ('Änne Müller', 'Zeile eins', 'Zeile zwei', 'Mittwoch'):
        assert expected in text, expected


def test_a_field_named_like_the_end_of_another_is_not_filled_by_mistake():
    def extra(writer, page):
        # A second field „name“ below a group: its full name is „gruppe.name“.
        group = writer._add_object(DictionaryObject({NameObject('/T'): TextStringObject('gruppe')}))
        widget = pdf_samples._widget(
            writer,
            page,
            (150, 200, 420, 222),
            {
                NameObject('/FT'): NameObject('/Tx'),
                NameObject('/T'): TextStringObject('name'),
                NameObject('/V'): TextStringObject('bleibt'),
                NameObject('/Parent'): group,
                NameObject('/DA'): TextStringObject('/Helv 11 Tf 0 g'),
            },
        )
        group.get_object()[NameObject('/Kids')] = pdf_samples.ArrayObject([widget])
        writer._root_object['/AcroForm']['/Fields'].append(group)

    form = pdf_samples.form_pdf(extra=extra)
    names = [field['name'] for field in pdf_fill.describe(form)['fields']]
    assert 'gruppe.name' in names and 'name' in names
    filled, _ = pdf_fill.fill(form, {'name': 'Änne Müller'}, [])
    values = _values(filled)
    assert values['name'] == 'Änne Müller' and values['gruppe.name'] == 'bleibt'
    reader = PdfReader(BytesIO(filled))
    looks = {
        str(widget['/V']): widget['/AP']['/N'].get_data()
        for widget in (entry.get_object() for entry in reader.pages[0]['/Annots'])
        if widget.get('/T') == 'name'
    }
    assert b'ller' in looks['Änne Müller'] and b'bleibt' not in looks['Änne Müller']
    assert b'ller' not in looks['bleibt']


def test_text_comes_out_of_a_pdf_and_is_cut_at_the_limit(monkeypatch):
    text, cut = pdf_fill.extract_text(pdf_samples.plain_pdf(pages=2))
    assert 'Seite 1' in text and 'Seite 2' in text and 'Unterschrift:' in text and cut is False
    monkeypatch.setattr(pdf_fill, 'MAX_EXTRACT_CHARS', 60)
    text, cut = pdf_fill.extract_text(pdf_samples.plain_pdf(pages=2))
    assert len(text) <= 60 and cut is True


def test_text_of_many_pages_with_the_same_heavy_content_is_read_once(monkeypatch):
    # Not the time bound is checked here: a busy computer must not cut the reading short.
    monkeypatch.setattr(pdf_fill, 'MAX_EXTRACT_SECONDS', 60)
    data = pdf_samples.heavy_pdf(pages=40)
    assert len(data) < 40_000
    started = time.monotonic()
    text, cut = pdf_fill.extract_text(data)
    assert time.monotonic() - started < 40  # one read ≈ 2.6 s, reading every page again would take ≈ 100 s
    assert (text, cut) == ('Davor steht Text (erfunden)', False)


@pytest.mark.parametrize('inside_form', [False, True])
def test_reading_text_stops_at_its_bounds_and_keeps_what_it_has(monkeypatch, inside_form):
    # Every page has fonts of its own here, so nothing is the same and the bounds must hold.
    data = pdf_samples.heavy_pdf(pages=40, shared=False, inside_form=inside_form, megabytes=0.25)
    monkeypatch.setattr(pdf_fill, 'MAX_EXTRACT_SECONDS', 1.0)
    started = time.monotonic()
    text, cut = pdf_fill.extract_text(data)
    assert time.monotonic() - started < 4
    assert (text, cut) == ('Davor steht Text (erfunden)', True)


def test_reading_text_skips_pages_beyond_the_content_bounds(monkeypatch):
    data = pdf_samples.heavy_pdf(pages=3, shared=False, megabytes=0.1)
    monkeypatch.setattr(pdf_fill, 'MAX_PAGE_CONTENT', 50_000)
    assert pdf_fill.extract_text(data) == ('Davor steht Text (erfunden)', True)
    monkeypatch.setattr(pdf_fill, 'MAX_PAGE_CONTENT', 2_000_000)
    monkeypatch.setattr(pdf_fill, 'MAX_EXTRACT_CONTENT', 150_000)
    started = time.monotonic()
    assert pdf_fill.extract_text(data) == ('Davor steht Text (erfunden)', True)
    assert time.monotonic() - started < 2
    for inside_form in (False, True):
        data = pdf_samples.heavy_pdf(pages=2, shared=False, inside_form=inside_form, megabytes=3)
        started = time.monotonic()
        assert pdf_fill.extract_text(data) == ('Davor steht Text (erfunden)', True)
        assert time.monotonic() - started < 2


def test_a_form_whose_lists_share_one_long_list_of_choices_is_refused():
    data = pdf_samples.many_choices_pdf()
    assert len(data) < 400_000
    for use in (pdf_fill.describe, lambda value: pdf_fill.fill(value, {'liste0': '0000 ' + 'x' * 400}, [])):
        started = time.monotonic()
        with pytest.raises(pdf_fill.PdfError) as caught:
            use(data)
        assert time.monotonic() - started < 3
        assert str(caught.value) == 'Das Formular ist zu umfangreich. MyAI kann es so nicht öffnen.'
        assert caught.value.status == 413
    small = pdf_fill.describe(pdf_samples.many_choices_pdf(fields=3, options=5, length=10))
    assert [len(field['options']) for field in small['fields']] == [5, 5, 5]
    assert len(json.dumps(pdf_fill.describe(pdf_samples.form_pdf()))) < 5000


def test_long_values_of_many_fields_count_against_the_same_bound(monkeypatch):
    monkeypatch.setattr(pdf_fill, 'MAX_DESCRIBE_CHARS', 300)
    with pytest.raises(pdf_fill.PdfError, match='zu umfangreich'):
        pdf_fill.describe(pdf_samples.form_pdf())


def test_a_jump_inside_the_document_stays_and_loses_what_would_follow_it():
    def extra(writer, page):
        def action(kind, **values):
            entry = DictionaryObject({NameObject('/S'): NameObject(kind)})
            entry.update({NameObject('/' + key): value for key, value in values.items()})
            return entry

        follow = action('/URI', URI=TextStringObject('https://myaidanach.invalid/'))
        jump = action('/GoTo', D=ArrayObject([page.indirect_reference, NameObject('/Fit')]), Next=follow)
        link = DictionaryObject(
            {
                NameObject('/Type'): NameObject('/Annot'),
                NameObject('/Subtype'): NameObject('/Link'),
                NameObject('/Rect'): ArrayObject(NumberObject(value) for value in (60, 200, 200, 220)),
                NameObject('/A'): writer._add_object(jump),
                # Where only an action can sit, a kind this reader has never heard of goes too.
                NameObject('/PA'): action('/MyAIUnbekannt', F=TextStringObject('MYAINEUEAKTION')),
            }
        )
        page[NameObject('/Annots')].append(writer._add_object(link))
        # A paragraph of the reading order is no action, though it carries a kind as well.
        page[NameObject('/MyAIAbsatz')] = DictionaryObject({NameObject('/S'): NameObject('/P')})

    copy, _ = pdf_fill.fill(pdf_samples.form_pdf(extra=extra), {}, [])
    everything = _everything(copy)
    assert b'myaidanach' not in everything and b'MYAINEUEAKTION' not in everything
    page = PdfReader(BytesIO(copy)).pages[0]
    link = next(entry.get_object() for entry in page['/Annots'] if entry.get_object().get('/Subtype') == '/Link')
    assert link['/A']['/S'] == '/GoTo' and '/Next' not in link['/A'] and '/PA' not in link
    assert page['/MyAIAbsatz']['/S'] == '/P'


def _without_form(writer, page):
    del writer._root_object['/AcroForm']
    for entry in page['/Annots']:
        widget = entry.get_object()
        if widget.get('/T') == 'name':
            widget[NameObject('/V')] = TextStringObject('Steht schon da')
            look = widget['/AP']['/N'].get_object()
            look.set_data(b'BT /F1 11 Tf 2 6 Td (Steht schon da) Tj ET')
            look[NameObject('/Resources')] = page['/Resources']


def test_boxes_without_a_form_are_not_offered_as_fields_and_never_dropped_quietly():
    loose = pdf_samples.form_pdf(extra=_without_form)
    assert pdf_fill.describe(loose)['fields'] == []
    with pytest.raises(pdf_fill.PdfError, match='passen nicht zu diesem Formular'):
        pdf_fill.fill(loose, {'name': 'Änne Müller'}, [])
    copy, fixed = pdf_fill.fill(loose, {}, [{'type': 'text', 'page': 0, 'x': 60, 'y': 300, 'size': 12, 'text': 'frei'}])
    assert fixed is False
    assert 'frei' in PdfReader(BytesIO(copy)).pages[0].extract_text()
    signed, fixed = pdf_fill.fill(
        loose,
        {},
        [{'type': 'signature', 'page': 0, 'x': 150, 'y': 392, 'width': 150, 'height': 50, 'image': _signature()}],
    )
    assert fixed is True
    page = PdfReader(BytesIO(signed)).pages[0]
    assert not [entry for entry in page.get('/Annots', ()) if entry.get_object().get('/Subtype') == '/Widget']
    assert 'Steht schon da' in page.extract_text(), 'what a box showed is drawn into the page'


@pytest.mark.parametrize('look', ['none', 'empty'])
def test_a_locked_field_without_a_look_is_still_drawn_into_the_signed_copy(look):
    def extra(writer, page):
        for entry in page['/Annots']:
            widget = entry.get_object()
            if widget.get('/T') in ('name', 'wochentag'):
                widget[NameObject('/Ff')] = NumberObject(int(widget.get('/Ff', 0)) | 1)
                if widget['/T'] == 'name':
                    widget[NameObject('/V')] = TextStringObject('Kundennummer 4711')
                if look == 'none':
                    del widget['/AP']
            if widget.get('/T') == 'kuchen':
                widget[NameObject('/Ff')] = NumberObject(1)
                widget[NameObject('/V')] = NameObject('/Ja')  # on, though the box still shows „off“

    form = pdf_samples.form_pdf(extra=extra)
    assert {field['name'] for field in pdf_fill.describe(form)['fields'] if field.get('readonly')} == {
        'name',
        'wochentag',
        'kuchen',
    }
    signed, fixed = pdf_fill.fill(
        form,
        {'bemerkung': 'von mir'},
        [{'type': 'signature', 'page': 0, 'x': 150, 'y': 392, 'width': 150, 'height': 50, 'image': _signature()}],
    )
    assert fixed is True
    reader = PdfReader(BytesIO(signed))
    page = reader.pages[0]
    assert '/AcroForm' not in reader.trailer['/Root']
    assert not [entry for entry in page.get('/Annots', ()) if entry.get_object().get('/Subtype') == '/Widget']
    text = page.extract_text()
    for expected in ('Kundennummer 4711', 'Montag', 'von mir'):
        assert expected in text, expected
    drawn = b''.join(
        item.get_object().get_data()
        for item in page['/Resources']['/XObject'].values()
        if item.get_object().get('/Subtype') == '/Form'
    )
    assert b' l S' in drawn, 'the cross of the locked box is drawn'


def test_five_different_signatures_fit_on_one_pdf_and_a_sixth_is_refused():
    def piece(number):
        image = Image.new('RGBA', (40, 20), (0, 0, 0, 0))
        ImageDraw.Draw(image).line([(2, 2 + number), (38, 18)], fill=(10, 20, 120, 255), width=2)
        output = BytesIO()
        image.save(output, 'PNG')
        return {'type': 'signature', 'page': 0, 'x': 60, 'y': 100 + 40 * number, 'width': 80, 'height': 40} | {
            'image': output.getvalue()
        }

    plain = pdf_samples.plain_pdf()
    signed, fixed = pdf_fill.fill(plain, {}, [piece(number) for number in range(5)] + [piece(0)])
    assert fixed is True and pdf_fill.MAX_SIGNATURE_PICTURES == 5
    assert len(list(PdfReader(BytesIO(signed)).pages[0].images)) == 5, 'the same picture twice is stored once'
    with pytest.raises(pdf_fill.PdfError, match='höchstens fünf verschiedene Unterschriften'):
        pdf_fill.fill(plain, {}, [piece(number) for number in range(6)])


def test_document_information_that_is_no_dictionary_is_left_out():
    def listed(writer, page):
        writer._info_obj = writer._add_object(ArrayObject([TextStringObject('Titel'), NumberObject(1)]))

    data = pdf_samples.form_pdf(extra=listed)
    assert isinstance(PdfReader(BytesIO(data)).trailer['/Info'].get_object(), ArrayObject)
    filled, fixed = pdf_fill.fill(data, {'name': 'Änne Müller'}, [])
    reader = PdfReader(BytesIO(filled))
    assert fixed is False and '/Info' not in reader.trailer
    assert reader.get_fields()['name']['/V'] == 'Änne Müller'
    assert 'Anmeldung zum Lesekreis' in pdf_fill.extract_text(data)[0]


def test_a_strange_pdf_does_not_flood_the_log(caplog, tmp_path):
    from myai.engine import personal_docs

    caplog.set_level('INFO')
    # A form that draws itself (120 000 warnings) and fonts of an unknown encoding (an error per font
    # and page): MyAI says itself when a PDF fails, pypdf's own lines stay out of the log.
    text, _ = pdf_fill.extract_text(pdf_samples.cyclic_form_pdf())
    assert 'Schleife (erfunden), Seite 3' in text
    odd = pdf_samples.odd_fonts_pdf()
    assert 'Seltsame Schriften (erfunden), Seite 3' in pdf_fill.extract_text(odd)[0]
    # A PDF in a folder MyAI indexes is read the same bounded way.
    (tmp_path / 'Schriften.pdf').write_bytes(odd)
    assert 'Seite 2' in personal_docs.extract_pdf_text(str(tmp_path / 'Schriften.pdf'))
    assert [record for record in caplog.records if record.name.startswith('pypdf')] == []
    assert logging.getLogger('pypdf').getEffectiveLevel() == logging.CRITICAL


def test_a_pdf_in_an_indexed_folder_is_read_within_bounds(tmp_path, monkeypatch):
    from myai.engine import personal_docs

    big = tmp_path / 'Groß.pdf'
    big.write_bytes(pdf_samples.plain_pdf() + b'%' * (pdf_fill.MAX_PDF_BYTES + 1))
    broken = tmp_path / 'Kaputt.pdf'
    broken.write_bytes(b'%PDF-1.7 kein PDF')
    assert personal_docs.extract_pdf_text(str(big)) == ''
    assert personal_docs.extract_pdf_text(str(broken)) == ''
    assert personal_docs.extract_pdf_text(str(tmp_path / 'fehlt.pdf')) == ''
    monkeypatch.setattr(pdf_fill, 'MAX_EXTRACT_SECONDS', 0.0)
    started = time.monotonic()
    assert personal_docs.extract_pdf_text(str(_write(tmp_path / 'Viel.pdf', pdf_samples.heavy_pdf(pages=40)))) == ''
    assert time.monotonic() - started < 3


def _write(path, data):
    path.write_bytes(data)
    return path
