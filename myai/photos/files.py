"""Read photo files from the person's own folders, bounded and without trusting them.

A file is read once into memory (at most MAX_FILE_BYTES), identified by its
content (SHA-256), and decoded only as far as needed: JPEGs are decoded at a
reduced size ("draft"), pixel counts are checked before decoding. Formats MyAI
cannot read yet (HEIC, RAW, videos) are counted, never decoded.
"""

from dataclasses import dataclass
from datetime import datetime
import hashlib
from io import BytesIO
import logging
import os
from pathlib import Path
import stat
import threading
import warnings

# Pillow logs every odd chunk of a strange file; a folder full of them must not flood the log.
for _name in ('PIL', 'PIL.Image', 'PIL.TiffImagePlugin', 'PIL.PngImagePlugin', 'PIL.JpegImagePlugin'):
    logging.getLogger(_name).setLevel(logging.ERROR)

READABLE = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP', '.gif': 'GIF'}
# Counted as "kann MyAI noch nicht lesen" instead of silently missing.
NOT_YET = {
    '.heic',
    '.heif',
    '.avif',
    '.dng',
    '.cr2',
    '.cr3',
    '.nef',
    '.arw',
    '.orf',
    '.rw2',
    '.raf',
    '.srw',
    '.pef',
    '.tif',
    '.tiff',
    '.bmp',
    '.mp4',
    '.mov',
    '.m4v',
    '.avi',
    '.mkv',
    '.webm',
    '.3gp',
    '.mts',
}
MAX_FILE_BYTES = 100 * 1024 * 1024
# Above 200 megapixels nothing is decoded (phones take up to 200). JPEGs are decoded at a reduced size;
# PNG, WebP and GIF only whole, so for them 40 megapixels (about 160 MB in memory) is the limit.
MAX_PIXELS = 200_000_000
MAX_PIXELS_WHOLE = 40_000_000
# At most two photos are read and decoded at once (background reading and previews together).
working = threading.BoundedSemaphore(2)
SCREENSHOT_WORDS = ('screenshot', 'bildschirmfoto', 'screen shot', 'bildschirmaufnahme')


class Unreadable(ValueError):
    """The file is no photo MyAI can read; it is counted, not shown as an error."""


class NotYet(Unreadable):
    """A photo MyAI cannot read yet (too large to decode safely); counted like HEIC and videos."""


@dataclass
class Photo:
    sha256: str
    width: int
    height: int
    taken_at: datetime | None
    gps_lat: float | None
    gps_lng: float | None
    kind: str  # 'photo' or 'screenshot'


def kind_of(name):
    suffix = Path(name).suffix.lower()
    if suffix in READABLE:
        return 'readable'
    if suffix in NOT_YET:
        return 'not_yet'
    return None


def looks_like_photo(data):
    """Whether the bytes start like one of the READABLE formats (JPEG, PNG, WEBP, GIF)."""
    return (
        data.startswith(b'\xff\xd8\xff')
        or data.startswith(b'\x89PNG\r\n\x1a\n')
        or data.startswith((b'GIF87a', b'GIF89a'))
        or (data[:4] == b'RIFF' and data[8:12] == b'WEBP')
    )


def read_bytes(path, limit=MAX_FILE_BYTES):
    """A regular file, not a link, at most limit bytes."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise Unreadable('keine Datei')
        if info.st_size > limit:
            raise Unreadable('zu groß')
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Unreadable('zu groß')
    return data


def _open(data, name):
    from PIL import Image

    expected = READABLE.get(Path(name).suffix.lower())
    try:
        image = Image.open(BytesIO(data), formats=list(set(READABLE.values())))
    except MemoryError:
        raise  # says nothing about the file
    except Exception as error:
        raise Unreadable('kein lesbares Bild') from error
    if expected and image.format != expected and not {expected, image.format} <= {'JPEG', 'PNG', 'WEBP', 'GIF'}:
        raise Unreadable('falscher Typ')
    width, height = image.size
    if width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise NotYet('zu viele Bildpunkte')
    if image.format != 'JPEG' and width * height > MAX_PIXELS_WHOLE:
        raise NotYet('zu viele Bildpunkte')
    return image


def _ratio(value):
    try:
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _gps(exif):
    try:
        info = exif.get_ifd(0x8825)
    except Exception:
        return None, None
    if not info or 2 not in info or 4 not in info:
        return None, None
    try:
        lat_parts = [_ratio(value) for value in info[2]]
        lng_parts = [_ratio(value) for value in info[4]]
        if None in lat_parts or None in lng_parts or len(lat_parts) != 3 or len(lng_parts) != 3:
            return None, None
        lat = lat_parts[0] + lat_parts[1] / 60 + lat_parts[2] / 3600
        lng = lng_parts[0] + lng_parts[1] / 60 + lng_parts[2] / 3600
    except (TypeError, ValueError):
        return None, None
    if info.get(1) == 'S':
        lat = -lat
    if info.get(3) == 'W':
        lng = -lng
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        return None, None
    return round(lat, 6), round(lng, 6)


def _taken(exif):
    try:
        detail = exif.get_ifd(0x8769)
    except Exception:
        detail = {}
    for raw in (detail.get(36867), detail.get(36868), exif.get(306)):
        if not raw:
            continue
        try:
            taken = datetime.strptime(str(raw).strip()[:19], '%Y:%m:%d %H:%M:%S')
        except ValueError:
            continue
        if 1900 <= taken.year <= 2100:
            return taken
    return None


def describe(data, name):
    """Hash, size, date, place and kind from the bytes; decodes no pixels."""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        image = _open(data, name)
        try:
            exif = image.getexif()
        except Exception:
            exif = {}
        width, height = image.size
        if exif and exif.get(274) in (5, 6, 7, 8):
            width, height = height, width
        lat, lng = _gps(exif) if exif else (None, None)
        taken = _taken(exif) if exif else None
        camera = bool(exif and (exif.get(271) or exif.get(272)))
        lowered = Path(name).name.lower()
        screenshot = any(word in lowered for word in SCREENSHOT_WORDS) or (image.format == 'PNG' and not camera)
        image.close()
    return Photo(
        sha256=hashlib.sha256(data).hexdigest(),
        width=width,
        height=height,
        taken_at=taken,
        gps_lat=lat,
        gps_lng=lng,
        kind='screenshot' if screenshot else 'photo',
    )


def picture(data, name, size):
    """The photo upright, as RGB, at most size x size pixels."""
    from PIL import ImageOps

    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        image = _open(data, name)
        try:
            if image.format == 'JPEG':
                image.draft('RGB', (size, size))
            image = ImageOps.exif_transpose(image) or image
            image = image.convert('RGB')
            image.thumbnail((size, size))
            image.load()
        except (Unreadable, MemoryError):
            raise
        except Exception as error:
            raise Unreadable('kein lesbares Bild') from error
    return image
