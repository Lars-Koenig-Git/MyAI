"""The signature picture is read and written without an image library (the Android app has none)."""

from io import BytesIO
import random
import struct
import zlib

import pytest
from PIL import Image

from myai import pdf_png


def _chunk(kind, body):
    return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))


def _png(width, height, lines, *, header=(8, 6, 0, 0, 0), extra=b''):
    raw = b''.join(lines)
    return (
        pdf_png.SIGNATURE
        + _chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, *header))
        + extra
        + _chunk(b'IDAT', zlib.compress(raw))
        + _chunk(b'IEND', b'')
    )


def _noisy(size=(37, 23)):
    rng = random.Random(7)
    image = Image.new('RGBA', size)
    image.putdata([tuple(rng.randrange(256) for _ in range(4)) for _ in range(size[0] * size[1])])
    return image


def test_reads_what_an_image_library_reads_for_every_line_filter():
    image = _noisy()
    width, height = image.size
    points = image.tobytes()
    stride = width * 4
    rows = [points[row * stride : (row + 1) * stride] for row in range(height)]
    blank = bytes(stride)

    def filtered(kind, row):
        line, up = rows[row], rows[row - 1] if row else blank
        left = lambda index: line[index - 4] if index >= 4 else 0  # noqa: E731
        corner = lambda index: up[index - 4] if index >= 4 else 0  # noqa: E731

        def paeth(index):
            a, b, c = left(index), up[index], corner(index)
            guess = a + b - c
            return min((abs(guess - a), 0, a), (abs(guess - b), 1, b), (abs(guess - c), 2, c))[2]

        predict = {
            0: lambda index: 0,
            1: left,
            2: lambda index: up[index],
            3: lambda index: (left(index) + up[index]) >> 1,
            4: paeth,
        }[kind]
        return bytes([kind]) + bytes((line[index] - predict(index)) & 255 for index in range(stride))

    data = _png(width, height, [filtered(row % 5, row) for row in range(height)], extra=_chunk(b'tEXt', b'a\x00b'))
    assert Image.open(BytesIO(data)).tobytes() == points  # the artificial file itself is right
    colour, alpha, read_width, read_height = pdf_png.read_rgba(data, max_side=2400)
    assert (read_width, read_height) == (width, height)
    assert colour == image.convert('RGB').tobytes() and alpha == image.getchannel('A').tobytes()

    saved = BytesIO()
    image.save(saved, 'PNG')
    assert pdf_png.read_rgba(saved.getvalue(), max_side=2400)[:2] == (colour, alpha)


def test_writes_a_picture_an_image_library_reads_back():
    image = _noisy((19, 11))
    data = pdf_png.write_rgba(image.convert('RGB').tobytes(), image.getchannel('A').tobytes(), 19, 11)
    again = Image.open(BytesIO(data))
    assert again.mode == 'RGBA' and again.size == (19, 11) and again.tobytes() == image.tobytes()
    assert pdf_png.read_rgba(data, max_side=100)[2:] == (19, 11)
    assert data.count(b'IDAT') == 1 and b'tEXt' not in data
    with pytest.raises(ValueError):
        pdf_png.write_rgba(b'\x00' * 5, b'\x00' * 2, 2, 1)


def test_refuses_everything_that_is_not_a_plain_picture_with_transparency():
    line = b'\x00' + bytes(8)
    good = _png(2, 1, [line])
    assert pdf_png.read_rgba(good, max_side=10)[2:] == (2, 1)
    saved = {}
    for mode in ('RGB', 'L', 'P', 'LA', 'I;16'):
        output = BytesIO()
        Image.new(mode, (4, 4)).save(output, 'PNG')
        saved[mode] = output.getvalue()
    broken = bytearray(good)
    broken[-20] ^= 1
    bad = {
        **saved,
        'interlaced': _png(2, 1, [line], header=(8, 6, 0, 0, 1)),
        'sixteen bit': _png(2, 1, [b'\x00' + bytes(16)], header=(16, 6, 0, 0, 0)),
        'checksum': bytes(broken),
        'too short': _png(2, 2, [line]),
        'too long': _png(2, 1, [line, line]),
        'unknown filter': _png(2, 1, [b'\x05' + bytes(8)]),
        'unknown piece': _png(2, 1, [line], extra=_chunk(b'PLTE', bytes(3))),
        'no end': good[:-12],
        'cut off': good[:40],
        'after the end': good + b'x',
        'too wide': _png(11, 1, [b'\x00' + bytes(44)]),
        'too many points': _png(2000, 1000, [b'']),
        'no picture': b'kein Bild',
        'empty': pdf_png.SIGNATURE,
    }
    for name, data in bad.items():
        with pytest.raises((ValueError, zlib.error)):
            pdf_png.read_rgba(data, max_side=10 if name != 'too many points' else 2400)
        assert name


def test_a_packed_picture_cannot_grow_past_its_announced_size():
    bomb = (
        pdf_png.SIGNATURE
        + _chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 1, 8, 6, 0, 0, 0))
        + _chunk(b'IDAT', zlib.compress(bytes(50_000_000)))
        + _chunk(b'IEND', b'')
    )
    with pytest.raises(ValueError, match='length'):
        pdf_png.read_rgba(bomb, max_side=10)
