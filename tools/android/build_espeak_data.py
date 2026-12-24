#!/usr/bin/env python3
"""Build and verify the native eSpeak data used by the Android Scratch voice."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory


PINS = Path(__file__).with_name('espeak-data-inputs.json')


def _archive_metadata(entry):
    if not (entry.isfile() or entry.isdir()):
        raise ValueError('Unexpected entry in generated eSpeak data: ' + entry.name)
    entry.mode = 0o755 if entry.isdir() else 0o644
    entry.mtime = entry.uid = entry.gid = 0
    entry.uname = entry.gname = ''
    return entry


def build(cmake, source_archive, output):
    pins = json.loads(PINS.read_text(encoding='utf-8'))
    if source_archive.is_symlink() or not source_archive.is_file():
        raise ValueError('Expected the pinned eSpeak source archive.')
    if output.exists() or output.is_symlink():
        raise ValueError('The eSpeak output path must be new.')
    cmake = cmake.resolve(strict=True)
    with TemporaryDirectory(prefix='myai-espeak-data-', dir=output.parent) as temporary:
        scratch = Path(temporary).resolve()
        with source_archive.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != pins['source_sha256']:
                raise ValueError('Different eSpeak source archive.')
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode='r:gz') as archive:
                archive.extractall(scratch, filter='data')
        source = scratch / ('espeak-ng-' + pins['revision'])
        objects = scratch / 'build'
        options = [f'-D{name}={value}' for name, value in pins['cmake_options'].items()]
        subprocess.run([cmake, '-G', 'Unix Makefiles', '-S', source, '-B', objects, *options], check=True)
        subprocess.run([cmake, '--build', objects, '--target', 'data', '--parallel', '4'], check=True)
        data = objects / 'espeak-ng-data'
        candidate = scratch / 'data.tar.bz2'
        with tarfile.open(candidate, 'x:bz2', format=tarfile.USTAR_FORMAT) as archive:
            archive.add(data, arcname=data.name, filter=_archive_metadata)
        with candidate.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != pins['output_sha256']:
                raise ValueError('Generated eSpeak data differs from the pinned archive.')
        os.link(candidate, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cmake', type=Path, required=True)
    parser.add_argument('--source-archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args.cmake, args.source_archive, args.output)
    except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')
    print('Built and verified eSpeak data.')


if __name__ == '__main__':
    main()
