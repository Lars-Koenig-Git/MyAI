"""Rebuild a picture from only the parts a viewer needs to show it.

Pictures put into documents may come straight from a phone camera. They carry
EXIF data (place, time, device) and sometimes extra files appended after the
image or hidden in comments ("polyglot" files). Everything here works on the
bytes alone, so it runs the same on the PC and in the Android app, where
Pillow is not packaged:

- the type is read from the content, never from the file name;
- PNG, JPEG, WebP and GIF are walked block by block and written anew with
  only image data, colours and animation; EXIF, XMP, IPTC, comments, text
  chunks, embedded thumbnails and anything after the end marker are left out;
- a JPEG keeps only its rotation (the EXIF orientation), in a new minimal
  EXIF block, so photos are not shown sideways;
- colour profiles (ICC) are left out too: they are free-form data that could
  carry anything; pictures are then shown in standard colours;
- broken structure, missing end markers and huge pixel sizes (of the picture
  and of every single animation frame) are refused.

Where Pillow is installed, the cleaned picture is also decoded once.
"""

from __future__ import annotations

from io import BytesIO
import struct
from threading import Lock
import warnings
import zlib

MAX_SIDE = 20_000
MAX_PIXELS = 40_000_000
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}

UNSUPPORTED = "Nur Bilder im Format PNG, JPEG, WebP oder GIF lassen sich einfügen."
UNREADABLE = "Die Datei enthält kein lesbares Bild."
TOO_LARGE = "Das Bild hat zu viele Bildpunkte."
HEIF = "Dieses Fotoformat kann MyAI noch nicht einfügen. Speichere das Foto als JPEG und versuch es noch einmal."
_HEIF_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis")


class ImageError(ValueError):
    """A picture that is refused; the message is shown to the person."""


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_heif(data: bytes) -> bool:
    """HEIC/HEIF/AVIF photos (iPhone, some Android cameras)."""
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS


def _check_size(width: int, height: int) -> tuple[int, int]:
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise ImageError(TOO_LARGE if width > 0 and height > 0 else UNREADABLE)
    if width * height > MAX_PIXELS:
        raise ImageError(TOO_LARGE)
    return width, height


# ---------------------------------------------------------------------------
# PNG

# Image data, colours, transparency and APNG animation; no text, time, EXIF or ICC chunks.
_PNG_KEEP = frozenset(b"IHDR PLTE IDAT IEND tRNS cHRM gAMA sBIT sRGB cICP bKGD pHYs acTL fcTL fdAT".split())


def _png(data: bytes):
    out = [data[:8]]
    at, size, seen = 8, None, set()
    while True:
        if at + 12 > len(data):
            raise ImageError(UNREADABLE)
        length = struct.unpack(">I", data[at : at + 4])[0]
        kind = data[at + 4 : at + 8]
        end = at + 12 + length
        if length > 0x7FFFFFFF or end > len(data) or not kind.isalpha():
            raise ImageError(UNREADABLE)
        body = data[at + 8 : at + 8 + length]
        if struct.unpack(">I", data[at + 8 + length : end])[0] != zlib.crc32(kind + body):
            raise ImageError(UNREADABLE)
        if not seen and (kind != b"IHDR" or length != 13):
            raise ImageError(UNREADABLE)
        if kind == b"IHDR":
            if b"IHDR" in seen:
                raise ImageError(UNREADABLE)
            size = _check_size(*struct.unpack(">II", body[:8]))
        elif kind == b"fcTL":
            # An animation frame: its place and size must fit the limits, too.
            if length != 26:
                raise ImageError(UNREADABLE)
            width, height, left, top = struct.unpack(">IIII", body[4:20])
            _check_size(left + width, top + height)
        if kind in _PNG_KEEP:
            out.append(data[at:end])
        seen.add(kind)
        at = end
        if kind == b"IEND":
            break
    if b"IDAT" not in seen:
        raise ImageError(UNREADABLE)
    return b"".join(out), size


# ---------------------------------------------------------------------------
# JPEG

_TIFF_SHORT = 3


def _orientation(exif: bytes) -> int | None:
    """The EXIF orientation (1–8) of an APP1 body, or None."""
    if not exif.startswith(b"Exif\x00\x00"):
        return None
    tiff = exif[6:]
    if tiff[:4] == b"II*\x00":
        order = "<"
    elif tiff[:4] == b"MM\x00*":
        order = ">"
    else:
        return None
    try:
        (ifd,) = struct.unpack(order + "I", tiff[4:8])
        (count,) = struct.unpack(order + "H", tiff[ifd : ifd + 2])
        for k in range(min(count, 512)):
            entry = tiff[ifd + 2 + 12 * k : ifd + 14 + 12 * k]
            tag, kind, number = struct.unpack(order + "HHI", entry[:8])
            if tag == 0x0112 and kind == _TIFF_SHORT and number == 1:
                (value,) = struct.unpack(order + "H", entry[8:10])
                return value if 1 <= value <= 8 else None
    except struct.error:
        return None
    return None


def _orientation_segment(value: int) -> bytes:
    tiff = b"MM\x00*" + struct.pack(">I", 8) + struct.pack(">H", 1)
    tiff += struct.pack(">HHIHH", 0x0112, _TIFF_SHORT, 1, value, 0) + struct.pack(">I", 0)
    body = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def _jpeg(data: bytes):
    out, at, size, orientation = [], 2, None, None
    scans, adobe = 0, False
    while True:
        if at >= len(data) or data[at] != 0xFF:
            raise ImageError(UNREADABLE)
        while at < len(data) and data[at] == 0xFF:
            at += 1
        if at >= len(data):
            raise ImageError(UNREADABLE)
        marker = data[at]
        at += 1
        if marker == 0xD9:
            break
        if marker in (0x00, 0xD8) or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            raise ImageError(UNREADABLE)
        if at + 2 > len(data):
            raise ImageError(UNREADABLE)
        (length,) = struct.unpack(">H", data[at : at + 2])
        end = at + length
        if length < 2 or end > len(data):
            raise ImageError(UNREADABLE)
        body = data[at + 2 : end]
        segment = bytes((0xFF, marker)) + data[at:end]
        at = end
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if size is not None or len(body) < 6:
                raise ImageError(UNREADABLE)
            height, width = struct.unpack(">HH", body[1:5])
            size = _check_size(width, height)
            out.append(segment)
        elif marker == 0xDA:
            if size is None:
                raise ImageError(UNREADABLE)
            # Entropy-coded data runs to the next marker that is neither a
            # stuffed 0xFF00 nor a restart marker.
            start = at
            while True:
                at = data.find(b"\xff", at)
                if at < 0 or at + 1 >= len(data):
                    raise ImageError(UNREADABLE)
                following = data[at + 1]
                if following == 0x00 or 0xD0 <= following <= 0xD7 or following == 0xFF:
                    at += 1 if following == 0xFF else 2
                    continue
                break
            out.append(segment + data[start:at])
            scans += 1
        elif marker == 0xE1:
            orientation = orientation or _orientation(body)
        elif marker == 0xEE and len(body) == 12 and body.startswith(b"Adobe") and not adobe:
            # The fixed-size Adobe block tells how CMYK/YCCK colours are stored; only its
            # colour transform matters, so it is written anew and only once (no free bytes).
            adobe = True
            out.append(b"\xff\xee\x00\x0eAdobe\x00\x64\x00\x00\x00\x00" + body[11:12])
        elif marker in (0xC4, 0xCC, 0xDB, 0xDD, 0xDC, 0xDE, 0xDF):
            out.append(segment)
        # APP0, ICC profiles, other APPn (XMP, IPTC, MPF with extra pictures), COM: left out.
    if size is None or not scans:
        raise ImageError(UNREADABLE)
    head = [b"\xff\xd8"]
    if orientation and orientation != 1:
        head.append(_orientation_segment(orientation))
    return b"".join(head + out + [b"\xff\xd9"]), size


# ---------------------------------------------------------------------------
# WebP

_WEBP_KEEP = frozenset({b"VP8 ", b"VP8L", b"ALPH", b"ANIM"})
_FRAME_KEEP = frozenset({b"VP8 ", b"VP8L", b"ALPH"})


def _webp_chunks(data: bytes, at: int, end: int):
    """(kind, body, raw chunk) for each chunk between `at` and `end`."""
    while at < end:
        if at + 8 > end:
            raise ImageError(UNREADABLE)
        kind = data[at : at + 4]
        (length,) = struct.unpack("<I", data[at + 4 : at + 8])
        stop = at + 8 + length + (length & 1)
        if stop > end:
            raise ImageError(UNREADABLE)
        yield at, kind, data[at + 8 : at + 8 + length], data[at:stop]
        at = stop


def _webp_chunk(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) & 1 else b"")


def _vp8_size(kind: bytes, body: bytes):
    """Width and height of a VP8/VP8L bitstream, checked against the limits."""
    if kind == b"VP8L":
        if len(body) < 5 or body[0] != 0x2F:
            raise ImageError(UNREADABLE)
        bits = int.from_bytes(body[1:5], "little")
        return _check_size((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if len(body) < 10 or body[3:6] != b"\x9d\x01\x2a":
        raise ImageError(UNREADABLE)
    width, height = struct.unpack("<HH", body[6:10])
    return _check_size(width & 0x3FFF, height & 0x3FFF)


def _webp(data: bytes):
    (riff,) = struct.unpack("<I", data[4:8])
    end = 8 + riff
    if riff < 4 or riff % 2 or end > len(data):
        raise ImageError(UNREADABLE)
    chunks, size, pictures = [], None, 0
    for at, kind, body, raw in _webp_chunks(data, 12, end):
        if kind == b"VP8X":
            if at != 12 or len(body) < 10:
                raise ImageError(UNREADABLE)
            width = 1 + int.from_bytes(body[4:7], "little")
            height = 1 + int.from_bytes(body[7:10], "little")
            size = _check_size(width, height)
            # Clear the ICC (0x20), EXIF (0x08) and XMP (0x04) flags: those chunks are dropped.
            chunks.append(_webp_chunk(kind, bytes((body[0] & ~0x2C & 0xFF,)) + body[1:]))
        elif kind == b"ANMF":
            if len(body) < 16:
                raise ImageError(UNREADABLE)
            left, top = 2 * int.from_bytes(body[0:3], "little"), 2 * int.from_bytes(body[3:6], "little")
            width, height = 1 + int.from_bytes(body[6:9], "little"), 1 + int.from_bytes(body[9:12], "little")
            _check_size(left + width, top + height)
            frame = []
            for _, inner, inner_body, inner_raw in _webp_chunks(body, 16, len(body)):
                if inner in (b"VP8 ", b"VP8L"):
                    _vp8_size(inner, inner_body)
                    pictures += 1
                if inner in _FRAME_KEEP:
                    frame.append(inner_raw)
            chunks.append(_webp_chunk(kind, body[:16] + b"".join(frame)))
        elif kind in _WEBP_KEEP:
            if kind in (b"VP8 ", b"VP8L"):
                frame_size = _vp8_size(kind, body)
                size = size or frame_size
                pictures += 1
            chunks.append(raw)
    if size is None or not pictures:
        raise ImageError(UNREADABLE)
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body, size


# ---------------------------------------------------------------------------
# GIF


def _sub_blocks(data: bytes, at: int) -> int:
    """Position after a chain of data sub-blocks starting at `at`."""
    while True:
        if at >= len(data):
            raise ImageError(UNREADABLE)
        length = data[at]
        at += 1 + length
        if length == 0:
            return at


def _gif(data: bytes):
    if len(data) < 13:
        raise ImageError(UNREADABLE)
    width, height, packed = struct.unpack("<HHB", data[6:11])
    size = _check_size(width, height)
    at = 13 + (3 * 2 ** ((packed & 7) + 1) if packed & 0x80 else 0)
    if at > len(data):
        raise ImageError(UNREADABLE)
    out, frames = [data[:at]], 0
    while True:
        if at >= len(data):
            raise ImageError(UNREADABLE)
        kind = data[at]
        if kind == 0x3B:
            out.append(b"\x3b")
            break
        if kind == 0x2C:
            if at + 10 > len(data):
                raise ImageError(UNREADABLE)
            left, top, width, height, local = struct.unpack("<HHHHB", data[at + 1 : at + 10])
            # Every frame's place and size must fit the limits, not only the canvas.
            _check_size(left + width, top + height)
            start = at
            at += 10 + (3 * 2 ** ((local & 7) + 1) if local & 0x80 else 0)
            at = _sub_blocks(data, at + 1)  # after the LZW code size
            out.append(data[start:at])
            frames += 1
        elif kind == 0x21:
            if at + 2 > len(data):
                raise ImageError(UNREADABLE)
            label, start = data[at + 1], at
            at = _sub_blocks(data, at + 2)
            block = data[start:at]
            # Frame timing has exactly 4 bytes, the loop count exactly 3; nothing else fits in.
            timing = label == 0xF9 and len(block) == 8 and block[2] == 4
            looping = (
                label == 0xFF
                and len(block) == 19
                and block[2] == 0x0B
                and block[3:14] in (b"NETSCAPE2.0", b"ANIMEXTS1.0")
                and block[14] == 3
                and block[15] == 1
            )
            if timing or looping:
                out.append(block)
            # Comments, plain text and other application blocks (XMP) are left out.
        else:
            raise ImageError(UNREADABLE)
    if not frames:
        raise ImageError(UNREADABLE)
    return b"".join(out), size


# ---------------------------------------------------------------------------

_CLEANERS = {"image/png": _png, "image/jpeg": _jpeg, "image/webp": _webp, "image/gif": _gif}
_PIL_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP", "image/gif": "GIF"}
# One decoding at a time: a few large pictures at once must not exhaust memory.
_DECODING = Lock()


def _decode_check(data: bytes, mime: str) -> None:
    try:
        from PIL import Image
    except ImportError:
        return
    try:
        with _DECODING, warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.format != _PIL_FORMATS[mime]:
                    raise ImageError(UNREADABLE)
                image.load()
    except ImageError:
        raise
    except (
        OSError,
        ValueError,
        SyntaxError,
        struct.error,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise ImageError(UNREADABLE) from None


def clean_image(data: bytes) -> dict:
    """Return the cleaned picture: bytes, MIME type, width and height."""
    if not isinstance(data, bytes) or not data:
        raise ImageError(UNREADABLE)
    mime = sniff(data)
    if mime is None:
        raise ImageError(HEIF if is_heif(data) else UNSUPPORTED)
    try:
        cleaned, (width, height) = _CLEANERS[mime](data)
    except (struct.error, IndexError):
        raise ImageError(UNREADABLE) from None
    if sniff(cleaned) != mime:
        raise ImageError(UNREADABLE)
    _decode_check(cleaned, mime)
    return {"data": cleaned, "mime": mime, "width": width, "height": height, "extension": EXTENSIONS[mime]}
