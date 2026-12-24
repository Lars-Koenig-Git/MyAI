"""Scanned pages: photos of paper become one PDF, and a scanned PDF becomes pictures for the model.

The page in the browser turns, crops and shrinks each photo and hands over plain JPEG pictures.
Here every page is cleaned (`myai.image_clean`: no place, camera or other extra data) and put
into a PDF as it is, without decoding it: a PDF shows JPEG data directly (DCTDecode). That needs
no image library, which the Android app does not carry. Nothing is stored here; the page then
attaches the PDF to the chat or keeps it in the documents through the usual ways.

The other way round, a PDF without text (a scan) is useless to a model that only gets the text.
`page_pictures` takes the JPEG picture of each page out of such a PDF, cleaned the same way, so
a model that can see pictures reads the scan.
"""

from __future__ import annotations

import struct

from myai.image_clean import ImageError, _orientation, clean_image

MAX_PAGES = 20
MAX_PAGE_BYTES = 4 * 1024 * 1024
MAX_SIDE = 5000
# What the device sync carries for one attachment (pdf_fill.MAX_PDF_BYTES).
MAX_PDF_BYTES = 10 * 1024 * 1024
# Pages handed to a model from a scanned PDF.
MAX_MODEL_PAGES = 10

NO_PAGES = 'Bitte zuerst mindestens eine Seite aufnehmen oder auswählen.'
TOO_MANY = f'Ein Scan hat höchstens {MAX_PAGES} Seiten.'
PAGE_TOO_BIG = 'Eine Seite ist zu groß. Bitte noch einmal aufnehmen.'
NOT_A_PAGE = 'Eine Seite ließ sich nicht lesen. Bitte noch einmal aufnehmen.'
PDF_TOO_BIG = 'Der Scan wird größer als 10 MB. Bitte weniger Seiten nehmen.'

# A4 in points: a page keeps the shape of its picture and fits into A4 (upright or lying).
_A4 = (595.28, 841.89)
# EXIF orientation → page rotation a viewer applies (mirrored photos are shown unmirrored).
_ROTATE = {3: 180, 4: 180, 5: 90, 6: 90, 7: 270, 8: 270}


class ScanError(ValueError):
    """A scan that is refused; the message is shown to the person."""


def _jpeg_layout(data: bytes) -> tuple[int, int, int, int]:
    """Width, height, colour components and EXIF orientation of a cleaned JPEG."""
    at, orientation = 2, 1
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            break
        marker = data[at + 1]
        (length,) = struct.unpack('>H', data[at + 2 : at + 4])
        body = data[at + 4 : at + 2 + length]
        if marker == 0xE1 and body.startswith(b'Exif\x00\x00'):
            orientation = _orientation(body) or 1
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if len(body) < 6:
                break
            height, width = struct.unpack('>HH', body[1:5])
            return width, height, body[5], orientation
        at += 2 + length
    raise ScanError(NOT_A_PAGE)


def _page(data: bytes) -> tuple[bytes, int, int, int, int]:
    if not isinstance(data, bytes) or not data:
        raise ScanError(NOT_A_PAGE)
    if len(data) > MAX_PAGE_BYTES:
        raise ScanError(PAGE_TOO_BIG)
    try:
        picture = clean_image(data)
    except ImageError:
        raise ScanError(NOT_A_PAGE) from None
    if picture['mime'] != 'image/jpeg':
        raise ScanError(NOT_A_PAGE)
    width, height, components, orientation = _jpeg_layout(picture['data'])
    if components not in (1, 3) or max(width, height) > MAX_SIDE:
        raise ScanError(NOT_A_PAGE if components not in (1, 3) else PAGE_TOO_BIG)
    return picture['data'], width, height, components, orientation


def _number(value: float) -> str:
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def build_pdf(pages: list[bytes], title: str = '') -> bytes:
    """One PDF page per JPEG picture, in the given order."""
    if not pages:
        raise ScanError(NO_PAGES)
    if len(pages) > MAX_PAGES:
        raise ScanError(TOO_MANY)
    checked = [_page(page) for page in pages]
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = add(b'')
    tree = add(b'')
    kids = []
    for data, width, height, components, orientation in checked:
        space = b'/DeviceGray' if components == 1 else b'/DeviceRGB'
        image = add(
            b'<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s /BitsPerComponent 8'
            b' /Filter /DCTDecode /Length %d >>\nstream\n' % (width, height, space, len(data)) + data + b'\nendstream'
        )
        box = _A4 if height >= width else _A4[::-1]
        scale = min(box[0] / width, box[1] / height)
        page_width, page_height = _number(width * scale), _number(height * scale)
        drawing = f'q {page_width} 0 0 {page_height} 0 0 cm /P Do Q'.encode()
        content = add(b'<< /Length %d >>\nstream\n' % len(drawing) + drawing + b'\nendstream')
        rotate = _ROTATE.get(orientation, 0)
        kids.append(
            add(
                f'<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {page_width} {page_height}]'
                f'{f" /Rotate {rotate}" if rotate else ""}'
                f' /Resources << /XObject << /P {image} 0 R >> >> /Contents {content} 0 R >>'.encode()
            )
        )
    objects[catalog - 1] = f'<< /Type /Catalog /Pages {tree} 0 R >>'.encode()
    objects[tree - 1] = (
        f'<< /Type /Pages /Kids [{" ".join(f"{kid} 0 R" for kid in kids)}] /Count {len(kids)} >>'.encode()
    )
    info = None
    clean_title = ''.join(char for char in (title or '') if char.isprintable())[:150]
    if clean_title:
        encoded = b'\xfe\xff' + clean_title.encode('utf-16-be')
        info = add(b'<< /Title <' + encoded.hex().encode() + b'> /Producer (MyAI) >>')
    output = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += b'%d 0 obj\n' % number + body + b'\nendobj\n'
    start = len(output)
    output += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objects) + 1)
    output += b''.join(b'%010d 00000 n \n' % offset for offset in offsets)
    trailer = b'<< /Size %d /Root %d 0 R' % (len(objects) + 1, catalog)
    if info:
        trailer += b' /Info %d 0 R' % info
    output += b'trailer\n' + trailer + b' >>\nstartxref\n%d\n%%%%EOF\n' % start
    if len(output) > MAX_PDF_BYTES:
        raise ScanError(PDF_TOO_BIG)
    return bytes(output)


def page_pictures(reader, *, limit: int = MAX_MODEL_PAGES, budget: int = MAX_PDF_BYTES) -> list[bytes]:
    """The cleaned JPEG picture of each of the first pages of a scanned PDF (pypdf reader).

    Only pictures stored as plain JPEG data are taken; they are passed on without decoding.
    A page without such a picture, or a picture that does not clean, is left out.
    """
    from pypdf.generic import ArrayObject, NameObject

    pictures, used = [], 0
    for page in list(reader.pages)[:limit]:
        try:
            objects = page.get('/Resources', {}).get_object().get('/XObject', {}).get_object()
            candidates = [objects[key].get_object() for key in objects]
        except Exception:
            continue
        best = None
        for item in candidates:
            try:
                kind = item.get('/Subtype')
                chain = item.get('/Filter')
                if isinstance(chain, ArrayObject) and len(chain) == 1:
                    chain = chain[0]
                if kind != '/Image' or not isinstance(chain, NameObject) or chain != '/DCTDecode':
                    continue
                raw = item._data
            except Exception:
                continue
            if isinstance(raw, bytes) and len(raw) <= MAX_PAGE_BYTES and (best is None or len(raw) > len(best)):
                best = raw
        if best is None:
            continue
        try:
            cleaned = clean_image(best)['data']
        except ImageError:
            continue
        if used + len(cleaned) > budget:
            break
        used += len(cleaned)
        pictures.append(cleaned)
    return pictures
