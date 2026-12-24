"""Tests for standard-library CSV decoding and row iteration."""

from __future__ import annotations

from collections.abc import Iterator
import csv

import pytest

from myai.engine.csv_reader import decode_csv, iter_csv_rows


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"", ""),
        (b"\xef\xbb\xbf", ""),
        (b"\xff\xfe", ""),
        (b"\xfe\xff", ""),
        (
            "Spalte;Betrag in €\r\nMüller;12,50\r\n  Leerzeichen ;0 \n".encode("utf-8"),
            "Spalte;Betrag in €\r\nMüller;12,50\r\n  Leerzeichen ;0 \n",
        ),
        (
            b"\xef\xbb\xbf" + "Äpfel;Größe\n1;2,5\n".encode("utf-8"),
            "Äpfel;Größe\n1;2,5\n",
        ),
        (
            b"\xff\xfe" + "Übersicht;Betrag €\r\nBäckerei;4,50\r\n".encode("utf-16-le"),
            "Übersicht;Betrag €\r\nBäckerei;4,50\r\n",
        ),
        (
            b"\xfe\xff" + "Übersicht;Betrag €\nBäckerei;4,50".encode("utf-16-be"),
            "Übersicht;Betrag €\nBäckerei;4,50",
        ),
        (
            "Posten;Notiz;Preis\r\nBüro – Süd;„Eilt“;19,90 €\r\n".encode("cp1252"),
            "Posten;Notiz;Preis\r\nBüro – Süd;„Eilt“;19,90 €\r\n",
        ),
    ],
)
def test_decode_csv_handles_supported_encodings_without_altering_text(raw: bytes, expected: str) -> None:
    assert decode_csv(raw) == expected


def test_decode_csv_accepts_bytearray_and_memoryview_and_rejects_non_bytes() -> None:
    payload = "Name;Wert\nAnna;0".encode("utf-8")
    assert decode_csv(bytearray(payload)) == "Name;Wert\nAnna;0"
    assert decode_csv(memoryview(payload)) == "Name;Wert\nAnna;0"

    for invalid in ("Name;Wert", None, 42, ["a;b"]):
        with pytest.raises(TypeError):
            decode_csv(invalid)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "broken",
    [
        b"\xff\xfea\x00b",  # truncated UTF-16 LE with odd byte count
        b"\xfe\xff\x00a\x00",  # truncated UTF-16 BE with odd byte count
        b"\xff\xfe\x00\xd8",  # lone UTF-16 LE high surrogate
        b"\xef\xbb\xbfName;Wert\n\xc3",  # truncated UTF-8 with UTF-8 BOM
        b"\xff\xfe\x00\x00a\x00\x00\x00",  # UTF-32 LE BOM
        b"\x00\x00\xfe\xff\x00\x00\x00a",  # UTF-32 BE BOM
        "Name;Wert\nAnna;1\n".encode("utf-16-le"),  # UTF-16 without BOM (contains NUL bytes)
        b"PK\x03\x04\x14\x00\x00\x00binary-zip",  # binary archive with NUL bytes
        b"Spalte;Wert\nTest;\x81",  # undefined byte in Windows-1252
    ],
)
def test_decode_csv_rejects_corrupted_or_binary_bytes(broken: bytes) -> None:
    with pytest.raises(ValueError):
        decode_csv(broken)
    with pytest.raises(ValueError):
        list(iter_csv_rows(broken))


@pytest.mark.parametrize(
    ("text", "encoding", "expected"),
    [
        (
            "Artikel;Menge;Einzelpreis\r\nKaffeebohnen;2;12,50\r\nFilter;0;0,00\r\n",
            "utf-8-sig",
            [
                ["Artikel", "Menge", "Einzelpreis"],
                ["Kaffeebohnen", "2", "12,50"],
                ["Filter", "0", "0,00"],
            ],
        ),
        (
            "id,label,amount\n1,Keyboard,49.90\n2,Cable,0.00\n",
            "utf-8",
            [
                ["id", "label", "amount"],
                ["1", "Keyboard", "49.90"],
                ["2", "Cable", "0.00"],
            ],
        ),
        (
            "Konto\tInhaber\tSaldo\n1000\tMüller, Hans\t-1.234,56 €\n2000\tSchmidt, Eva\t0,00 €\n",
            "cp1252",
            [
                ["Konto", "Inhaber", "Saldo"],
                ["1000", "Müller, Hans", "-1.234,56 €"],
                ["2000", "Schmidt, Eva", "0,00 €"],
            ],
        ),
        (
            "Posten;Steuer;Summe\r\nBücher;7,0 %;21,40\r\n",
            "utf-16",
            [
                ["Posten", "Steuer", "Summe"],
                ["Bücher", "7,0 %", "21,40"],
            ],
        ),
    ],
)
def test_iter_csv_rows_detects_delimiters_and_encodings(
    text: str,
    encoding: str,
    expected: list[list[str]],
) -> None:
    assert list(iter_csv_rows(text.encode(encoding))) == expected


@pytest.mark.parametrize(
    ("bom", "encoding"),
    [
        (b"\xef\xbb\xbf", "utf-8"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
    ],
)
def test_iter_csv_rows_preserves_multilingual_cells_and_associations(bom: bytes, encoding: str) -> None:
    expected = [
        ["Latin", "Café"],
        ["Arabic", "مَرْحَبًا"],
        ["Hebrew", "שלום"],
        ["Cyrillic", "Привет"],
        ["Chinese", "你好"],
        ["Devanagari", "नमस्ते"],
        ["Combining", "e\u0301"],
        ["Empty", ""],
        ["Zero", "0"],
        ["Emoji", "🧪🚀"],
        ["Direction", "\u2067שלום 123\u2069"],
    ]
    text = "Script;Text\n" + "".join(f"{script};{value}\n" for script, value in expected)

    assert list(iter_csv_rows(bom + text.encode(encoding))) == [["Script", "Text"], *expected]


@pytest.mark.parametrize(
    ("csv_text", "expected"),
    [
        # Headerless semicolon CSV where every row has equal semicolon and decimal-comma counts
        (
            "Anna;12,50\nBert;0,00\nClara;-1.234,56\n",
            [["Anna", "12,50"], ["Bert", "0,00"], ["Clara", "-1.234,56"]],
        ),
        # Header itself contains commas AND every data cell is a German decimal (more commas than semicolons!)
        (
            "Netto, EUR;MwSt, EUR;Brutto, EUR\n100,00;19,00;119,00\n50,50;9,60;60,10\n",
            [
                ["Netto, EUR", "MwSt, EUR", "Brutto, EUR"],
                ["100,00", "19,00", "119,00"],
                ["50,50", "9,60", "60,10"],
            ],
        ),
        # Single-column list of German decimal numbers with header
        (
            "Betrag\n12,50\n13,40\n0,00\n-1.250,99\n",
            [["Betrag"], ["12,50"], ["13,40"], ["0,00"], ["-1.250,99"]],
        ),
        # Headerless single-column unambiguous German decimals
        (
            "1.234,56\n-0,50\n19,99 €\n",
            [["1.234,56"], ["-0,50"], ["19,99 €"]],
        ),
        # Genuine two-column comma CSV where data rows look like integer pairs
        (
            "id,count\n1,20\n2,50\n3,00\n",
            [["id", "count"], ["1", "20"], ["2", "50"], ["3", "00"]],
        ),
        # Comma CSV whose text column contains semicolons (e.g. contact export)
        (
            "Name,Email,Ort\nAnna,a@example.org; b@example.org,Kiel\nBert,c@example.org; d@example.org,Bonn\n",
            [
                ["Name", "Email", "Ort"],
                ["Anna", "a@example.org; b@example.org", "Kiel"],
                ["Bert", "c@example.org; d@example.org", "Bonn"],
            ],
        ),
        # Comma CSV with quoted German decimals
        (
            'Name,Betrag,Steuer\n"Müller, Hans","12,50","2,38"\n"Schmidt, Eva","0,00","0,00"\n',
            [
                ["Name", "Betrag", "Steuer"],
                ["Müller, Hans", "12,50", "2,38"],
                ["Schmidt, Eva", "0,00", "0,00"],
            ],
        ),
        # Headerless comma CSV with multiline cells containing semicolons on every physical line
        (
            '01.01.2026,"Zeile 1; A\nZeile 2; B",ok\n02.01.2026,"Zeile 3; C\nZeile 4; D",ok\n',
            [
                ["01.01.2026", "Zeile 1; A\nZeile 2; B", "ok"],
                ["02.01.2026", "Zeile 3; C\nZeile 4; D", "ok"],
            ],
        ),
        # Semicolon CSV with unquoted inch marks in multiple columns and comma in header
        (
            'Artikel, Typ;Zubehör\nSchraube 1/2";Rohr 3/4"\nMutter 1/2";Dichtung 3/4"\n',
            [
                ["Artikel, Typ", "Zubehör"],
                ['Schraube 1/2"', 'Rohr 3/4"'],
                ['Mutter 1/2"', 'Dichtung 3/4"'],
            ],
        ),
    ],
)
def test_iter_csv_rows_handles_german_decimals_vs_commas(
    csv_text: str,
    expected: list[list[str]],
) -> None:
    assert list(iter_csv_rows(csv_text.encode("utf-8"))) == expected


def test_iter_csv_rows_handles_quotes_multiline_gaps_and_zero_values() -> None:
    raw = (
        'Pos;Beschreibung;Notiz;Menge;Einzelpreis;Zusatz\r\n'
        '1;"Kaffee, ganz; dunkel";"Zeile 1, Teil A\r\nZeile 2; Teil B\nZeile 3\tEnde";0;0,00;\r\n'
        ';;"";"0";0.0;NULL\r\n'
        '3;Schraube 1/2" verzinkt;"Zitat: ""geprüft""";-0,00;null;0\r\n'
    ).encode("utf-8")

    assert list(iter_csv_rows(raw)) == [
        ["Pos", "Beschreibung", "Notiz", "Menge", "Einzelpreis", "Zusatz"],
        ["1", "Kaffee, ganz; dunkel", "Zeile 1, Teil A\r\nZeile 2; Teil B\nZeile 3\tEnde", "0", "0,00", ""],
        ["", "", "", "0", "0.0", "NULL"],
        ["3", 'Schraube 1/2" verzinkt', 'Zitat: "geprüft"', "-0,00", "null", "0"],
    ]


def test_iter_csv_rows_never_executes_or_mutates_formulas() -> None:
    formulas = (
        "Feld;Formel;Weiteres\nSumme;=SUM(B2:B10);=1+1\nPlus;+10+20;-5+3\nAt;@SUM(A1:A5);\"=CMD|' /C calc'!A0\"\n"
    ).encode("utf-8")

    assert list(iter_csv_rows(formulas)) == [
        ["Feld", "Formel", "Weiteres"],
        ["Summe", "=SUM(B2:B10)", "=1+1"],
        ["Plus", "+10+20", "-5+3"],
        ["At", "@SUM(A1:A5)", "=CMD|' /C calc'!A0"],
    ]


def test_iter_csv_rows_handles_empty_and_single_column_inputs() -> None:
    assert list(iter_csv_rows(b"")) == []
    assert list(iter_csv_rows(b"\xef\xbb\xbf")) == []
    assert list(iter_csv_rows(b"\xff\xfe")) == []
    assert list(iter_csv_rows("Notizen\nErster Eintrag\nZweiter Eintrag\n".encode("utf-8"))) == [
        ["Notizen"],
        ["Erster Eintrag"],
        ["Zweiter Eintrag"],
    ]


def test_iter_csv_rows_preserves_ragged_and_preamble_formats_without_truncating() -> None:
    ragged = (
        "Umsätze Girokonto, Musterbank\n"
        "Stand 12.12.2026\n"
        "\n"
        "Tag;Text;Betrag\n"
        "01.12.2026;Miete;-850,00; Dauerauftrag ;Konto 7\n"
        "02.12.2026;Kurz\n"
    ).encode("utf-8")

    assert list(iter_csv_rows(ragged)) == [
        ["Umsätze Girokonto, Musterbank"],
        ["Stand 12.12.2026"],
        [],
        ["Tag", "Text", "Betrag"],
        ["01.12.2026", "Miete", "-850,00", " Dauerauftrag ", "Konto 7"],
        ["02.12.2026", "Kurz"],
    ]


@pytest.mark.parametrize(
    "malformed",
    [
        b'A;B\n"unclosed;1\n2;3\n',
        b'A;B\n"abc"def;1\n2;3\n',
        b'A;B\n1;"unclosed\n2;3\n',
        b'A;B\n1;"abc"def\n2;3\n',
        b'1;"unclosed\n2;3\n',
        b"A;B\n" + b"1;2\n" * 150 + b'"unclosed;9\n10;11\n',
        b"A;B\n" + b"1;2\n" * 150 + b'9;"unclosed\n10;11\n',
    ],
)
def test_iter_csv_rows_raises_instead_of_silently_truncating_on_broken_quotes(malformed: bytes) -> None:
    with pytest.raises(ValueError):
        list(iter_csv_rows(malformed))


def test_iter_csv_rows_does_not_modify_global_field_size_limit() -> None:
    limit_before = csv.field_size_limit()
    stream = iter_csv_rows(b"A;B\n1;2\n3;4\n")
    assert isinstance(stream, Iterator)
    assert next(stream) == ["A", "B"]
    assert csv.field_size_limit() == limit_before
    assert list(stream) == [["1", "2"], ["3", "4"]]
    assert csv.field_size_limit() == limit_before

    oversized = b"A;B\n" + b"x" * (limit_before + 10) + b";1\n"
    with pytest.raises(ValueError):
        list(iter_csv_rows(oversized))
    assert csv.field_size_limit() == limit_before


def test_iter_csv_rows_streams_200000_artificial_rows_to_exact_final_sum() -> None:
    row_count = 200_000
    lines = ["Zeile;Abteilung;Hinweis;Betrag_EUR"]
    expected_cents = 0

    for i in range(1, row_count + 1):
        # Mix positive German decimals, zeros, negative adjustments, gaps, and quoted text
        if i % 10 == 0:
            cents = 0
        elif i % 7 == 0:
            cents = -((i % 250) + 15)
        else:
            cents = (i % 10_000) * 3 + (i % 97)
        expected_cents += cents

        sign = "-" if cents < 0 else ""
        abs_cents = abs(cents)
        euros, rem = divmod(abs_cents, 100)
        euro_str = f"{euros:,}".replace(",", ".") if i % 5 == 0 and euros >= 1000 else str(euros)
        amount_de = f"{sign}{euro_str},{rem:02d}"

        dept = "" if i % 8 == 0 else f"Bereich {i % 12}"
        note = f'"Posten {i}, Gruppe; {i % 5}"' if i % 25 == 0 else f"Buchung {i}"
        lines.append(f"{i};{dept};{note};{amount_de}")

    data = ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")

    rows = iter_csv_rows(data)
    assert isinstance(rows, Iterator)
    header = next(rows)
    assert header == ["Zeile", "Abteilung", "Hinweis", "Betrag_EUR"]

    seen_rows = 0
    actual_cents = 0
    last_row: list[str] | None = None

    for row in rows:
        seen_rows += 1
        last_row = row
        raw_amount = row[3]
        neg = raw_amount.startswith("-")
        unsigned = raw_amount[1:] if neg else raw_amount
        whole_part, frac_part = unsigned.split(",")
        cents_val = int(whole_part.replace(".", "")) * 100 + int(frac_part)
        actual_cents += -cents_val if neg else cents_val

    assert seen_rows == row_count
    assert last_row is not None
    assert last_row[0] == "200000"
    assert last_row[1] == ""  # 200_000 % 8 == 0 -> preserved empty cell
    assert last_row[3] == "0,00"  # 200_000 % 10 == 0 -> preserved zero value
    assert actual_cents == expected_cents


def test_long_preamble_does_not_change_the_delimiter():
    data = b"Report\n" * 110 + b"Name;Preis\nTee;3,50\n"
    assert list(iter_csv_rows(data))[-1] == ["Tee", "3,50"]


def test_overwide_row_is_rejected_even_beyond_the_sample():
    data = b"A;B\n" * 110 + b";" * 20000
    with pytest.raises(ValueError):
        list(iter_csv_rows(data))


def test_decimal_commas_do_not_hide_invalid_quoting():
    with pytest.raises(ValueError):
        list(iter_csv_rows(b'Name;Preis, EUR\nTee;3,50\nKaffee;"2,99\n'))


def test_ambiguous_delimiter_needs_a_choice():
    data = b'A;B,C;D\nx;y,one;two\np;q,three;four\n'
    with pytest.raises(ValueError, match='Ambiguous'):
        list(iter_csv_rows(data))
    assert next(iter_csv_rows(data, delimiter=',')) == ['A;B', 'C;D']


def test_wide_first_row_is_not_reinterpreted_as_plain_text():
    with pytest.raises(ValueError):
        list(iter_csv_rows(b";" * 20000))


def test_unmarked_legacy_cyrillic_does_not_silently_turn_into_western_text():
    data = 'Город;Цена\nМосква;10\n'.encode('cp1251')
    with pytest.raises(ValueError, match='UTF-8'):
        decode_csv(data)
