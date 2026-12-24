#!/usr/bin/env python3
"""Prepare the pinned public face models of the photo search (PC only); never loads personal data.

Only the files, URLs, sizes and SHA-256 from docs/photo-faces-runtime.json. MyAI itself never downloads them; it uses
them after its next start, and only for people who switch Personen on.
"""

import argparse
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from myai.photos import people  # noqa: E402
from myai.photos.caption import verify_files  # noqa: E402
from prepare_memory_runtime import matches  # noqa: E402


def download(row, target):
    print(f'Lade {row["path"]} ({row["bytes"]:,} Byte) …', flush=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(row['url'], timeout=120) as response, target.open('xb') as output:
        total = 0
        while block := response.read(1024 * 1024):
            total += len(block)
            if total > row['bytes']:
                raise ValueError('Modelldatei ist größer als erwartet')
            output.write(block)


def prepare(target, cache=None):
    """Download (or copy from cache) exactly the pinned files into target; a file that differs never gets there."""
    if os.environ.get('MYAI_RUNTIME') == 'android':
        raise ValueError('Personen laufen nur auf dem PC')
    data = people.manifest()
    source = data['source']
    prefix = f'https://github.com/{source["repo"]}/raw/{source["revision"]}/'
    if target.resolve() != target:
        raise ValueError('Modellpfad darf keinen Symlink enthalten')
    target.mkdir(parents=True, exist_ok=True)
    for row in data['files']:
        name = row['path']
        if Path(name).name != name or name in {'', '.', '..'} or row['url'] != prefix + row['source']:
            raise ValueError('Ungültige öffentliche Modellquelle')
        path = target / name
        if path.is_symlink():
            raise ValueError('Modellpfad darf kein Symlink sein')
        if matches(path, row):
            continue
        with TemporaryDirectory(prefix='myai-faces-', dir=target) as scratch:
            temp = Path(scratch) / name
            if cache is None:
                download(row, temp)
            else:
                shutil.copyfile(cache / name, temp)
            if not matches(temp, row):
                raise ValueError('Modelldatei stimmt nicht mit dem geprüften Stand überein')
            temp.replace(path)
    return verify_files(data, target, hashes=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir', type=Path, help='Use verified files from this directory without a download')
    args = parser.parse_args()
    prepare(people.model_directory(), args.cache_dir)
    print('Gesichtserkennung (YuNet und SFace) liegt geprüft unter', people.model_directory())


if __name__ == '__main__':
    main()
