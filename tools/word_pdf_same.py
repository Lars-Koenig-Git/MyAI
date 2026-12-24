"""Prüft, dass Word und PDF desselben Dokuments dasselbe sagen (Paket 28).

Aufruf: word_pdf_same.py DATEI.docx DATEI.pdf KOPFZEILE [KOPFZEILE ...]
Gleiche Wörter in gleicher Folge (Absätze, Tabellenzeilen), gleiche Quellenlinks (als Link-Anmerkungen im PDF), die
Kopfzeile oben auf jeder PDF-Seite und die Seitenzahl unten, der Tabellenkopf auf jeder Folgeseite, die letzte Zeile am
Ende. Gleich viele Bilder (ein Logo in der Kopfzeile von Word steht im PDF auf jeder Seite). Die Ausgabe nennt Seiten,
Wörter, Links, Bilder und die Seiten, auf denen eine Tabelle weiterläuft.
"""

from __future__ import annotations

import re
import sys
import zipfile
from xml.etree import ElementTree as ET

from pypdf import PdfReader

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def word_content(path: str) -> tuple[list[str], list[str], str | None, int, int]:
    archive = zipfile.ZipFile(path)
    body = ET.fromstring(archive.read('word/document.xml')).find(W + 'body')
    text = lambda element: ''.join(t.text or '' for t in element.iter(W + 't'))  # noqa: E731
    lines: list[str] = []
    head_row = None
    for child in body:
        if child.tag == W + 'p':
            lines.append(text(child))
        elif child.tag == W + 'tbl':
            for index, row in enumerate(child.findall(W + 'tr')):
                line = ' '.join(text(cell) for cell in row.findall(W + 'tc'))
                if index == 0 and head_row is None:
                    head_row = line
                lines.append(line)
    rels = archive.read('word/_rels/document.xml.rels').decode('utf8')
    links = sorted({target.replace('&amp;', '&') for target in re.findall(r'Target="(https?://[^"]+)"', rels)})
    media = re.compile(r'Target="media/[^"]+"')
    in_header = sum(
        len(media.findall(archive.read(name).decode('utf8')))
        for name in archive.namelist()
        if re.fullmatch(r'word/_rels/header\d*\.xml\.rels', name)
    )
    return lines, links, head_row, len(media.findall(rels)), in_header


def pdf_content(path: str, kopf: list[str], head_row: str | None) -> tuple[list[str], set[str], list[int], int, int]:
    reader = PdfReader(path)
    words: list[str] = []
    links: set[str] = set()
    heads: list[int] = []
    images = 0
    for number, page in enumerate(reader.pages):
        lines = page.extract_text().split('\n')
        seen = [line for line in lines if line in kopf]
        foot = [line for line in lines if re.fullmatch(r'Seite \d+ von \d+', line)]
        assert seen == kopf, (number + 1, seen)
        assert foot == [f'Seite {number + 1} von {len(reader.pages)}'], (number + 1, foot)
        for line in lines:
            if line in kopf or line in foot:
                continue
            if head_row and line == head_row and number > 0:
                heads.append(number)
                continue
            words.extend(line.split())
        images += len(page.images)
        for note in page.get('/Annots') or []:
            uri = note.get_object().get('/A', {}).get('/URI')
            if uri:
                links.add(uri)
    return words, links, heads, len(reader.pages), images


def main(word: str, pdf: str, kopf: list[str]) -> str:
    lines, word_links, head_row, word_images, header_images = word_content(word)
    pdf_words, pdf_links, heads, pages, pdf_images = pdf_content(pdf, kopf, head_row)
    word_words = ' '.join(lines).split()
    assert pdf_words == word_words, [(i, a, b) for i, (a, b) in enumerate(zip(pdf_words, word_words)) if a != b][:5]
    assert sorted(pdf_links) == word_links, (sorted(pdf_links), word_links)
    assert pdf_images == word_images + header_images * pages, (pdf_images, word_images, header_images, pages)
    # A table that runs over a page repeats its head on every following page until it ends.
    assert heads == list(range(heads[0], heads[0] + len(heads))) if heads else True, heads
    last = [line for line in lines if line.strip()][-1].split()
    assert pdf_words[-len(last) :] == last, (last, pdf_words[-len(last) :])
    return f'ok pages={pages} words={len(word_words)} links={len(word_links)} images={pdf_images} head_repeats={heads}'


if __name__ == '__main__':
    print(main(sys.argv[1], sys.argv[2], sys.argv[3:]))
