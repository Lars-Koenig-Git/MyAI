"""Standard-library CSV decoding and streaming row reader."""

from __future__ import annotations

import collections
from collections.abc import Iterator
import csv
import io
import re

from myai.engine.text_decode import decode_text

_CANDIDATE_DELIMITERS = ("\t", ";", ",")
_SAMPLE_ROWS = 100

_GERMAN_DECIMAL_RE = re.compile(
    r"""^\s*
    (?:(?:€|EUR)\s*)?
    [+-]?
    (?:[1-9]\d{0,2}(?:[.\u00a0\u202f']\d{3})+|0|[1-9]\d*)
    ,\d+
    (?:-)?
    (?:[eE][+-]?\d+)?
    (?:\s*(?:€|EUR|%))?
    \s*$""",
    re.VERBOSE,
)

_UNAMBIGUOUS_GERMAN_DECIMAL_RE = re.compile(
    r"""^\s*
    (?:
        (?:€|EUR)\s*[+-]?(?:[1-9]\d{0,2}(?:[.\u00a0\u202f']\d{3})+|0|[1-9]\d*),\d+
        | [+-]?[1-9]\d{0,2}(?:[.\u00a0\u202f']\d{3})+,\d+(?:\s*(?:€|EUR|%))?
        | [+-]?(?:[1-9]\d{0,2}(?:[.\u00a0\u202f']\d{3})+|0|[1-9]\d*),\d+\s*(?:€|EUR|%)
        | -0,\d+
    )
    \s*$""",
    re.VERBOSE,
)

_MAX_COLUMNS = 16_384
_MAX_ROW_CHARS = 512 * 1024


def decode_csv(data: bytes) -> str:
    """Decode CSV bytes (UTF-8 with/without BOM, UTF-16 with BOM, Windows-1252) without altering text."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("CSV data must be bytes")
    raw = data if isinstance(data, bytes) else bytes(data)
    text = decode_text(raw, strict=True)
    if "\x00" in text:
        raise ValueError("CSV data contains NUL bytes")
    return text


def _rows(stream, delimiter, *, strict):
    """Bound each record before handing it to the standard parser, including multiline fields."""
    stream.seek(0)
    remaining = _MAX_ROW_CHARS

    def lines():
        nonlocal remaining
        while line := stream.readline(remaining + 1):
            remaining -= len(line)
            if remaining < 0:
                raise ValueError("CSV record too large")
            yield line

    try:
        for row in csv.reader(lines(), delimiter=delimiter, strict=strict):
            if len(row) > _MAX_COLUMNS:
                raise ValueError("Too many CSV columns")
            remaining = _MAX_ROW_CHARS
            yield row
    except csv.Error as exc:
        if "field larger than field limit" in str(exc):
            raise ValueError("CSV field too large") from exc
        raise ValueError("Invalid CSV format") from exc


def _detect_delimiter(stream: io.StringIO) -> str:
    # Sample permissively so broken quotes do not make a wrong separator win by default.
    # Parse the chosen format strictly, from the first record through the last.
    scores = {}
    failed = False
    too_large = None
    for delimiter in _CANDIDATE_DELIMITERS:
        widths = collections.Counter()
        records = decimals = 0
        multiline = False
        all_decimal = True
        strong_decimal = False
        try:
            for row in _rows(stream, delimiter, strict=False):
                if not row:
                    continue
                records += 1
                if len(row) > 1:
                    widths[len(row)] += 1
                    multiline |= any("\n" in field or "\r" in field for field in row)
                    if delimiter == ",":
                        raw = ",".join(row)
                        all_decimal &= bool(_GERMAN_DECIMAL_RE.fullmatch(raw))
                        strong_decimal |= bool(_UNAMBIGUOUS_GERMAN_DECIMAL_RE.fullmatch(raw))
                    else:
                        decimals += sum(bool(_GERMAN_DECIMAL_RE.fullmatch(field)) for field in row)
                if records >= _SAMPLE_ROWS and (widths or scores):
                    break
        except ValueError as exc:
            failed = True
            if str(exc) in ("CSV field too large", "CSV record too large"):
                too_large = too_large or str(exc)
            if not widths:
                continue
        if not widths:
            continue
        multi = sum(widths.values())
        if delimiter == "," and all_decimal and (multi < records or strong_decimal):
            continue
        matches = max(widths.values())
        # Prefer consistent records, then coverage. A decimal comma inside a
        # whole field is stronger evidence than the number of columns.
        scores[delimiter] = ((matches + multi) / records, multiline, bool(decimals), matches / records)
    if not scores:
        if failed:
            raise ValueError(too_large or "Invalid CSV format")
        return "\t"
    best = max(scores, key=scores.get)
    if list(scores.values()).count(scores[best]) != 1:
        raise ValueError("Ambiguous CSV delimiter")
    return best


def iter_csv_rows(data: bytes, *, delimiter: str | None = None) -> Iterator[list[str]]:
    """Yield literal fields within csv.field_size_limit(), 16,384 columns and 512 Ki characters per row."""
    if delimiter is not None and delimiter not in _CANDIDATE_DELIMITERS:
        raise ValueError("Unsupported CSV delimiter")
    stream = io.StringIO(decode_csv(data), newline="")
    return _rows(stream, delimiter or _detect_delimiter(stream), strict=True)
