#!/usr/bin/env python3
"""Plan or prepare two pinned public Android emulator archives.

Default prints metadata only. --prepare downloads and extracts to a dedicated
marked cache; it does not launch emulator, ADB, SDK manager, or accept licenses.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import urllib.request
import zipfile

import provision_toolchain as checked_zip

ROOT = Path(__file__).resolve().parents[3]
DEST = ROOT / '.work/android/core-build/emulator-tools'
EVIDENCE = ROOT / 'tools/android/inputs/android-emulator-candidate.json'
BASE = 'https://dl.google.com/android/repository/'
MARKER = '.myai-emulator-tools-v1.json'
PACKAGES = {
    'emulator_linux_x64': {
        'package_path': 'emulator',
        'revision': '37.3.9',
        'path': 'emulator-linux_x64-16863232.zip',
        'bytes': 350070672,
        'sha1': '5c3eeebb678f7f94a45a0b963409d8e875d1962d',
    },
    'api35_default_x86_64': {
        'package_path': 'system-images;android-35;default;x86_64',
        'revision': '2',
        'path': 'sys-img/android/x86_64-35_r02.zip',
        'bytes': 782404023,
        'sha1': '2d857d170c0d1b827149565da34b3383e5306f7f',
    },
}


def read_plan(path=EVIDENCE):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('format') != 'myai-android-emulator-candidate-v1':
        raise ValueError('Ungültiger Emulatorbeleg')
    packages = data.get('packages')
    if not isinstance(packages, dict):
        raise ValueError('Emulator-Paketliste fehlt')
    result = {}
    for name, pin in PACKAGES.items():
        recorded = packages.get(name)
        checksum = recorded.get('publisher_checksum') if isinstance(recorded, dict) else None
        if (
            not isinstance(checksum, dict)
            or checksum.get('algorithm') != 'SHA-1'
            or checksum.get('value') != pin['sha1']
            or recorded.get('bytes') != pin['bytes']
            or recorded.get('url') != BASE + pin['path']
            or recorded.get('package_path') != pin['package_path']
            or recorded.get('revision') != pin['revision']
            or recorded.get('license_reference') != 'android-sdk-license'
        ):
            raise ValueError('Paketdaten stimmen nicht mit den gepinnten Quellen: ' + name)
        result[name] = {
            'url': BASE + pin['path'],
            'bytes': pin['bytes'],
            'sha1_publisher': pin['sha1'],
            'license_reference': 'android-sdk-license',
        }
    return result


def _pin_digest():
    return hashlib.sha256(json.dumps(PACKAGES, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@contextmanager
def owned_cache(path):
    path = Path(path).absolute()
    checked_zip._no_symlink_parents(path)
    created = False
    try:
        path.mkdir(parents=True, mode=0o700)
        created = True
    except FileExistsError:
        if not path.is_dir():
            raise ValueError('Cacheziel ist kein Verzeichnis') from None
    marker = path / MARKER
    if not created and (marker.is_symlink() or not marker.is_file()):
        raise ValueError('Vorhandener Cache ist nicht als eigener Emulatorcache markiert')
    fd = os.open(path / '.lock', os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Ungültige Cachesperre')
        fcntl.flock(fd, fcntl.LOCK_EX)
        expected = {'format': 'myai-emulator-tools-v1', 'pin_sha256': _pin_digest()}
        if marker.is_symlink():
            raise ValueError('Ungültiger Cachemarker')
        if not marker.exists():
            if not created or {x.name for x in path.iterdir()} != {'.lock'}:
                raise ValueError('Cache ist nicht leer oder nicht selbst erstellt')
            marker.write_text(json.dumps(expected) + '\n', encoding='utf-8')
        elif json.loads(marker.read_text(encoding='utf-8')) != expected:
            raise ValueError('Emulatorcachemarker stimmt nicht mit den Pins überein')
        yield path
    finally:
        os.close(fd)


def download(name, item, directory, *, opener=None):
    pin = PACKAGES.get(name)
    if not pin or (item.get('url'), item.get('bytes'), item.get('sha1_publisher')) != (
        BASE + pin['path'],
        pin['bytes'],
        pin['sha1'],
    ):
        raise ValueError('Archiv oder Quelle ist nicht freigegeben')
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('Symlink als Archivverzeichnis nicht erlaubt')
    target = directory / Path(pin['path']).name
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError('Ungültiges Archivziel')
    if target.exists():
        sha = checked_zip._hash_file(target, pin['bytes'], pin['sha1'])
        if sha:
            return target, sha, True
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), checked_zip.NoRedirect())
    req = urllib.request.Request(item['url'], headers={'User-Agent': 'MyAI-Emulator-Preparation/1'})
    fd, part = tempfile.mkstemp(prefix='.download-', suffix='.part', dir=directory)
    try:
        count, h1, h256 = 0, hashlib.sha1(), hashlib.sha256()
        with os.fdopen(fd, 'wb') as dst, opener.open(req, timeout=60) as src:
            if src.geturl() != item['url']:
                raise ValueError('Archivquelle wurde umgeleitet')
            while chunk := src.read(checked_zip.CHUNK):
                count += len(chunk)
                if count > pin['bytes']:
                    raise ValueError('Archiv ist größer als freigegeben')
                dst.write(chunk)
                h1.update(chunk)
                h256.update(chunk)
            if count != pin['bytes'] or h1.hexdigest() != pin['sha1']:
                raise ValueError('Archivgröße oder Herausgeber-Prüfsumme stimmt nicht')
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(part, target)
        return target, h256.hexdigest(), False
    finally:
        if os.path.exists(part):
            os.unlink(part)


def prepare(plan):
    checked_zip._no_symlink_parents(DEST)
    with owned_cache(DEST) as cache:
        downloads, extracted = cache / 'archives', cache / 'extracted'
        if any(x.name not in {MARKER, '.lock', 'archives', 'extracted'} for x in cache.iterdir()):
            raise ValueError('Unbekannter Eintrag im Emulatorcache')
        expected_archives = {Path(v['path']).name for v in PACKAGES.values()}
        for directory, allowed in ((downloads, expected_archives), (extracted, set(PACKAGES))):
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise ValueError('Ungültiges Emulator-Unterverzeichnis')
            if directory.exists() and any(x.name not in allowed for x in directory.iterdir()):
                raise ValueError('Unbekannter oder unterbrochener Emulatorcache-Eintrag')
        for name, item in plan.items():
            print('Prüfe', name, flush=True)
            archive, sha, reused = download(name, item, downloads)
            path, reused_tree = checked_zip.extract(archive, sha, extracted, name)
            print(
                json.dumps(
                    {
                        'package': name,
                        'sha256': sha,
                        'archive_reused': reused,
                        'extract_reused': reused_tree,
                        'path': str(path),
                    }
                ),
                flush=True,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    try:
        plan = read_plan()
        if not args.prepare:
            print(
                json.dumps(
                    {'action': 'plan_only', 'destination': str(DEST), 'archives': plan, 'licenses_accepted': False},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        prepare(plan)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print('Vorbereitung fehlgeschlagen:', str(exc), flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
