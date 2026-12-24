"""Das Logo für die Dateien: nur PNG und JPEG, mit seinen Maßen; für das PDF ohne Zusatzbibliothek entpackt."""

from __future__ import annotations

import struct
import zlib

_MOST_PIXELS = 4_000_000


def _png(data):
    if len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n' or data[12:16] != b'IHDR':
        return None
    return struct.unpack('>IIBBBBB', data[16:29])


def _jpeg(data):
    """``(width, height, components)`` from the frame header, or None."""
    if data[:2] != b'\xff\xd8':
        return None
    position = 2
    while position + 9 < len(data):
        if data[position] != 0xFF:
            return None
        marker = data[position + 1]
        if marker == 0xFF:
            position += 1
            continue
        if marker in (0x01, *range(0xD0, 0xD9)):
            position += 2
            continue
        length = struct.unpack('>H', data[position + 2 : position + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack('>HH', data[position + 5 : position + 9])
            return width, height, data[position + 9]
        position += 2 + length
    return None


def picture(data, mime):
    """``{data, mime, ext, width, height}`` of a logo, or None when it is not one MyAI can use."""
    if mime == 'image/png' and (header := _png(data)):
        width, height, ext = header[0], header[1], 'png'
    elif mime == 'image/jpeg' and (frame := _jpeg(data)):
        width, height, ext = frame[0], frame[1], 'jpeg'
    else:
        return None
    if not width or not height or width * height > _MOST_PIXELS:
        return None
    return {'data': data, 'mime': mime, 'ext': ext, 'width': width, 'height': height}


def _unfilter(raw, width, height, channels):
    stride = width * channels
    out = bytearray()
    previous = bytearray(stride)
    position = 0
    for _ in range(height):
        kind = raw[position]
        line = bytearray(raw[position + 1 : position + 1 + stride])
        position += 1 + stride
        for i in range(stride):
            left = line[i - channels] if i >= channels else 0
            up = previous[i]
            corner = previous[i - channels] if i >= channels else 0
            if kind == 1:
                line[i] = (line[i] + left) & 255
            elif kind == 2:
                line[i] = (line[i] + up) & 255
            elif kind == 3:
                line[i] = (line[i] + (left + up) // 2) & 255
            elif kind == 4:
                guess = left + up - corner
                distances = (abs(guess - left), abs(guess - up), abs(guess - corner))
                line[i] = (line[i] + (left, up, corner)[distances.index(min(distances))]) & 255
            elif kind:
                raise ValueError('unknown PNG filter')
        out += line
        previous = line
    return bytes(out)


def pdf_image(logo):
    """``(dictionary, stream)`` of an image XObject, or None for a picture the PDF cannot take (interlaced PNG …)."""
    width, height = logo['width'], logo['height']
    if logo['ext'] == 'jpeg':
        components = _jpeg(logo['data'])[2]
        space = {1: '/DeviceGray', 3: '/DeviceRGB'}.get(components)
        if space is None:
            return None
        head = f'/ColorSpace {space} /BitsPerComponent 8 /Filter /DCTDecode'
        return head, logo['data']
    header = _png(logo['data'])
    _width, _height, depth, color, _c, _f, interlace = header
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if depth != 8 or interlace or channels is None or width * height > 500_000:
        return None
    try:
        data, position = b'', 8
        compressed, palette = bytearray(), b''
        while position + 8 <= len(logo['data']):
            length = struct.unpack('>I', logo['data'][position : position + 4])[0]
            kind = logo['data'][position + 4 : position + 8]
            chunk = logo['data'][position + 8 : position + 8 + length]
            if kind == b'IDAT':
                compressed += chunk
            elif kind == b'PLTE':
                palette = chunk
            position += 12 + length
        limit = height * (1 + width * channels)
        data = _unfilter(zlib.decompressobj().decompress(bytes(compressed), limit), width, height, channels)
    except (zlib.error, IndexError, ValueError, struct.error):
        return None
    # Transparency goes onto white paper; palettes become plain colour.
    rgb = bytearray()
    for i in range(0, len(data), channels):
        if color == 3:
            pixel = palette[data[i] * 3 : data[i] * 3 + 3]
            rgb += pixel if len(pixel) == 3 else b'\xff\xff\xff'
        elif color in (0, 2):
            rgb += data[i : i + channels] * (3 // channels)
        else:
            alpha = data[i + channels - 1]
            base = data[i : i + 3] if color == 6 else data[i : i + 1] * 3
            rgb += bytes((value * alpha + 255 * (255 - alpha)) // 255 for value in base)
    return '/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode', zlib.compress(bytes(rgb))
