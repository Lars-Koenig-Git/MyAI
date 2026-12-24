#!/usr/bin/env python3
"""Prepare pinned public local embedding weights; never load personal data."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sys
from tempfile import TemporaryDirectory
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from myai.app.configuration import memory_model_directory


def matches(path, row):
    if not path.is_file() or path.stat().st_size != row['bytes']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == row['sha256']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        '--from-experiment',
        action='store_true',
        help='Copy the verified files from the model comparison (.work/memory-models/gemma2) without network',
    )
    source.add_argument('--cache-dir', type=Path, help='Use verified files from this directory without a download')
    args = parser.parse_args()
    cache = ROOT / '.work/memory-models/gemma2' if args.from_experiment else args.cache_dir
    prepare(ROOT / 'docs/memory-runtime.json', memory_model_directory(), cache)


def prepare(manifest_file, target, cache=None):
    """Download (or copy from cache) exactly the pinned files of manifest_file into target."""
    manifest = json.loads(Path(manifest_file).read_text())
    if target.resolve() != target:
        raise ValueError('Modellpfad darf keinen Symlink enthalten')
    target.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    prefix = 'https://huggingface.co/' + manifest['source']['repo'] + '/resolve/' + manifest['source']['revision'] + '/'
    for row in manifest['files']:
        name = row['path']
        if name in {'', '..', '.'} or Path(name).name != name:
            raise ValueError('Ungültiger Modellpfad')
        # A file may sit in a subfolder of the public repository; locally all files share one folder.
        source_path = PurePosixPath(row.get('source', name))
        if source_path.is_absolute() or '..' in source_path.parts or source_path.name != name:
            raise ValueError('Ungültige öffentliche Modellquelle')
        path = target / name
        if path.is_symlink():
            raise ValueError('Modellpfad darf kein Symlink sein')
        if matches(path, row):
            continue
        with TemporaryDirectory(prefix='myai-memory-', dir=target) as scratch:
            temp = Path(scratch) / name
            if cache is not None:
                # Accept a flat folder and a copy of the repository layout.
                cached = cache / name
                if not cached.exists():
                    cached = cache / source_path
                if cached.is_symlink():
                    raise ValueError('Modellquelle darf kein Symlink sein')
                shutil.copyfile(cached, temp)
            else:
                if row['url'] != prefix + str(source_path):
                    raise ValueError('Ungültige öffentliche Modellquelle')
                print(f'Lade {name} ({row["bytes"]:,} Byte) …', flush=True)
                with opener.open(row['url'], timeout=120) as response, temp.open('xb') as output:
                    total = 0
                    while block := response.read(1024 * 1024):
                        total += len(block)
                        if total > row['bytes']:
                            raise ValueError('Modelldatei ist größer als erwartet')
                        output.write(block)
            if not matches(temp, row):
                raise ValueError('Modelldatei stimmt nicht mit dem geprüften Stand überein')
            temp.replace(path)
    print(f"Lokales Modell vorbereitet: {manifest['model']} ({sum(r['bytes'] for r in manifest['files'])} Byte)")


if __name__ == '__main__':
    main()
