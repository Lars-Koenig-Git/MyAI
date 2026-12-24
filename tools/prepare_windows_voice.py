#!/usr/bin/env python3
"""Install the pinned Windows Whisper CPU runtime using the existing weights."""

import argparse
import hashlib
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from myai.app.voice_process import WINDOWS_WHISPER_DIR, verify_windows_whisper, windows_whisper_manifest


def install(archive=None):
    if WINDOWS_WHISPER_DIR.exists() or WINDOWS_WHISPER_DIR.is_symlink():
        verify_windows_whisper()
        return
    manifest = windows_whisper_manifest()
    asset = manifest['asset']
    with archive.open('rb') if archive else urlopen(asset['url'], timeout=30) as source:
        data = source.read(asset['bytes'] + 1)
    if len(data) != asset['bytes'] or hashlib.sha256(data).hexdigest() != asset['sha256']:
        raise ValueError('Das Windows-Whisper-Archiv stimmt nicht mit dem geprüften Stand überein.')

    WINDOWS_WHISPER_DIR.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='windows-whisper-', dir=WINDOWS_WHISPER_DIR.parent) as work:
        staged = Path(work) / 'runtime'
        staged.mkdir()
        with ZipFile(io.BytesIO(data)) as source:
            for row in manifest['files']:
                name = row['name']
                (staged / name).write_bytes(source.read('Release/' + name))
        verify_windows_whisper(staged)
        staged.rename(WINDOWS_WHISPER_DIR)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, help='Vorhandenes Originalarchiv aus dem Whisper-Release')
    args = parser.parse_args()
    try:
        install(args.archive)
    except (BadZipFile, KeyError, OSError, ValueError) as error:
        parser.exit(1, f'Windows-Spracherkennung: {error}\n')
    print('Windows-Whisper ist eingerichtet.')


if __name__ == '__main__':
    main()
