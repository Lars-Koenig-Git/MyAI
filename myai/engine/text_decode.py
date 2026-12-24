"""Decode uploaded text consistently in chat and project previews."""

import codecs
import re


class AmbiguousEncoding(ValueError):
    """The fallback would turn whole words into strings of accented letters."""


CSV_ENCODING_HINT = (
    'Die Schrift ist nicht eindeutig. Bitte die Tabelle als CSV mit UTF-8 oder als Excel-Datei speichern.'
)


def decode_text(data: bytes, *, strict=False) -> str:
    errors = 'strict' if strict else 'replace'
    if strict and data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise ValueError('Unsupported UTF-32 encoding')
    if strict and data.startswith(codecs.BOM_UTF8):
        return data.decode('utf-8-sig')
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return data.decode('utf-16', errors=errors)
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1252', errors=errors)
        if strict:
            # A legacy single-byte alphabet can decode as Western text without any error.
            # Two entire high-byte words are suspect. Do not guess which language was intended.
            words = re.finditer(rb'(?<![A-Za-z\xc0-\xff])[\xc0-\xff]{4,}(?![A-Za-z\xc0-\xff])', data)
            if next(words, None) and next(words, None):
                raise AmbiguousEncoding(CSV_ENCODING_HINT)
        return text
