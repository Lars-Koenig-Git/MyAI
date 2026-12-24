"""Build myai/photos/places.tsv, the offline place names of the photo search.

Source: GeoNames (https://www.geonames.org, CC BY 4.0): cities15000.zip,
alternateNamesV2.zip and countryInfo.txt from https://download.geonames.org/export/dump/.
GeoNames changes these files daily and keeps no versions, so the derived table
lives in Git; the SHA-256 of the files used is printed and noted in
licenses/geonames/README.md. German names where GeoNames has one, otherwise its own.

    .venv/bin/python -B tools/prepare_places.py DIR_WITH_THE_THREE_FILES
"""

import argparse
import csv
import hashlib
import io
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'myai/photos/places.tsv'
csv.field_size_limit(sys.maxsize)


def _rows(stream):
    for line in io.TextIOWrapper(stream, encoding='utf-8'):
        if line and not line.startswith('#'):
            yield line.rstrip('\n').split('\t')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    for name in ('cities15000.zip', 'alternateNamesV2.zip', 'countryInfo.txt'):
        with (args.folder / name).open('rb') as stream:
            print(name, hashlib.file_digest(stream, 'sha256').hexdigest())
    countries = {}
    with (args.folder / 'countryInfo.txt').open('rb') as stream:
        for row in _rows(stream):
            if len(row) > 16 and row[16].isdigit():
                countries[row[16]] = [row[0], row[4]]
    cities = {}
    with zipfile.ZipFile(args.folder / 'cities15000.zip') as archive, archive.open('cities15000.txt') as stream:
        for row in _rows(stream):
            cities[row[0]] = [float(row[4]), float(row[5]), row[1], row[8]]
    german = {}
    with (
        zipfile.ZipFile(args.folder / 'alternateNamesV2.zip') as archive,
        archive.open('alternateNamesV2.txt') as stream,
    ):
        for row in _rows(stream):
            if len(row) < 8 or row[2] != 'de' or (row[1] not in cities and row[1] not in countries):
                continue
            if row[6] == '1' or row[7] == '1':  # colloquial or historic
                continue
            # Countries by their short name ("Deutschland", not "UK"), places by the preferred one.
            short = row[1] in countries and row[5] == '1' and len(row[3]) > 3
            rank = 2 if short else 1 if row[4] == '1' else 0
            if row[1] not in german or rank > german[row[1]][1]:
                german[row[1]] = (row[3], rank)
    for identifier, country in countries.items():
        if identifier in german:
            country[1] = german[identifier][0]
    lines = [f'C\t{code}\t{name}' for code, name in sorted(countries.values())]
    for identifier, (lat, lng, name, code) in sorted(cities.items(), key=lambda item: int(item[0])):
        name = german.get(identifier, (name,))[0]
        if '\t' not in name and '\n' not in name:
            lines.append(f'P\t{lat:.4f}\t{lng:.4f}\t{name}\t{code}')
    data = ('\n'.join(lines) + '\n').encode('utf-8')
    TARGET.write_bytes(data)
    print(TARGET, len(lines), 'Zeilen', len(data), 'Bytes')


if __name__ == '__main__':
    main()
