"""Read and write the one kind of PNG a signature is: 8 bit, red green blue with transparency.

That is what a drawing surface of a browser hands over. Anything else (palette, grey, 16 bit,
interlaced, a broken checksum, more data than the header announces) is refused, so the
picture needs no image library, which the Android app does not carry.
"""

from __future__ import annotations

import struct
import zlib

SIGNATURE = b'\x89PNG\r\n\x1a\n'
# Largest picture read here; the page sends at most 1200 points on its longer side.
MAX_PIXELS = 1_500_000


def _chunks(data: bytes):
    position = len(SIGNATURE)
    while position < len(data):
        if position + 12 > len(data):
            raise ValueError('cut off')
        (length,) = struct.unpack_from('>I', data, position)
        kind = data[position + 4 : position + 8]
        end = position + 8 + length
        if end + 4 > len(data):
            raise ValueError('cut off')
        body = data[position + 8 : end]
        if zlib.crc32(kind + body) != struct.unpack_from('>I', data, end)[0]:
            raise ValueError('checksum')
        yield kind, body
        position = end + 4
        if kind == b'IEND':
            if position != len(data):
                raise ValueError('more after the end')
            return
    raise ValueError('no end')


def _unfilter(raw: bytes, width: int, height: int) -> bytes:
    stride = width * 4
    out = bytearray(stride * height)
    previous = bytes(stride)
    blank = previous
    for row in range(height):
        start = row * (stride + 1)
        kind = raw[start]
        line = raw[start + 1 : start + 1 + stride]
        if kind == 0 or (line == blank and (kind == 1 or (kind in (3, 4) and previous == blank))):
            current = line
        elif kind == 2:
            current = previous if line == blank else bytes([(a + b) & 255 for a, b in zip(line, previous)])
        elif kind == 1:
            current = bytearray(line)
            for index in range(4, stride):
                current[index] = (current[index] + current[index - 4]) & 255
        elif kind == 3:
            current = bytearray(line)
            for index in range(stride):
                left = current[index - 4] if index >= 4 else 0
                current[index] = (current[index] + ((left + previous[index]) >> 1)) & 255
        elif kind == 4:
            current = bytearray(line)
            for index in range(stride):
                left = current[index - 4] if index >= 4 else 0
                up = previous[index]
                corner = previous[index - 4] if index >= 4 else 0
                guess = left + up - corner
                near_left, near_up, near_corner = abs(guess - left), abs(guess - up), abs(guess - corner)
                if near_left <= near_up and near_left <= near_corner:
                    best = left
                elif near_up <= near_corner:
                    best = up
                else:
                    best = corner
                current[index] = (current[index] + best) & 255
        else:
            raise ValueError('filter')
        previous = bytes(current)
        out[row * stride : (row + 1) * stride] = previous
    return bytes(out)


def read_rgba(data: bytes, *, max_side: int) -> tuple[bytes, bytes, int, int]:
    """Colour (3 bytes a point) and transparency (1 byte a point) with width and height.

    ValueError for everything that is not a plain 8 bit picture with transparency.
    """
    if not data.startswith(SIGNATURE):
        raise ValueError('no png')
    width = height = 0
    packed = []
    ended = False
    for number, (kind, body) in enumerate(_chunks(data)):
        if number == 0:
            if kind != b'IHDR' or len(body) != 13:
                raise ValueError('header')
            width, height, depth, colour, compression, filtering, interlace = struct.unpack('>IIBBBBB', body)
            if (depth, colour, compression, filtering, interlace) != (8, 6, 0, 0, 0):
                raise ValueError('kind of picture')
            if not (1 <= width <= max_side and 1 <= height <= max_side) or width * height > MAX_PIXELS:
                raise ValueError('size')
        elif kind == b'IDAT':
            packed.append(body)
        elif kind == b'IEND':
            ended = True
        elif not kind[:1].islower():
            # A piece a reader must understand, and this one does not.
            raise ValueError('unknown piece')
    if not ended or not packed:
        raise ValueError('incomplete')
    expected = height * (width * 4 + 1)
    unpacker = zlib.decompressobj()
    raw = unpacker.decompress(b''.join(packed), expected + 1)
    if len(raw) != expected or not unpacker.eof:
        raise ValueError('length')
    points = _unfilter(raw, width, height)
    colour = bytearray(width * height * 3)
    colour[0::3], colour[1::3], colour[2::3] = points[0::4], points[1::4], points[2::4]
    return bytes(colour), points[3::4], width, height


def write_rgba(colour: bytes, alpha: bytes, width: int, height: int) -> bytes:
    """A fresh PNG of nothing but these points."""
    if width < 1 or height < 1 or len(colour) != width * height * 3 or len(alpha) != width * height:
        raise ValueError('size')
    points = bytearray(width * height * 4)
    points[0::4], points[1::4], points[2::4], points[3::4] = colour[0::3], colour[1::3], colour[2::3], alpha
    stride = width * 4
    raw = b''.join(b'\x00' + points[row * stride : (row + 1) * stride] for row in range(height))

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return SIGNATURE + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')
