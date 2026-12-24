#!/usr/bin/env python3
"""Verify and unpack four pinned Google toolchain archives in an owned cache.

Default mode prints the plan only. --prepare performs public downloads; it does
not run SDK tools, accept licenses, install globally, build or contact devices.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import shutil
import stat
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[3]
DEST = ROOT / '.work/android/core-build/toolchain'
BUILD_PINS = ROOT / 'tools/android/prepared-build-pins.json'
BASE = 'https://dl.google.com/android/repository/'
# Bound to the independently recorded Google repository XML evidence.
ALLOWLIST = {
    'platforms;android-35': ('platform-35_r02.zip', 64273788, '0bb560a90a7a2cbd0dd8348224d518b638fe7949'),
    'ndk;28.2.13676358': ('android-ndk-r28c-linux.zip', 722261334, 'a7b54a5de87fecd125a17d54f73c446199e72a64'),
    'build-tools;35.0.0': ('build-tools_r35_linux.zip', 61958799, '2cfaa0bbb2336e9ec18ed3ecea84fa2e2af607bc'),
    'cmdline-tools;19.0': (
        'commandlinetools-linux-13114758_latest.zip',
        164760899,
        '5fdcc763663eefb86a5b8879697aa6088b041e70',
    ),
}
MARKER = '.myai-toolchain-v1.json'
EXTRACT_MARKER = '.myai-extraction-v1.json'
MAX_ENTRIES = 250000
MAX_UNPACKED = 16 * 1024**3
MAX_FILE = 4 * 1024**3
CHUNK = 1024 * 1024


def load_plan(path=BUILD_PINS):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    recorded = data.get('android_archives')
    if not isinstance(recorded, dict) or set(recorded) != set(ALLOWLIST):
        raise ValueError('Archivliste stimmt nicht mit der gebundenen Freigabe überein')
    for key, (name, size, sha1) in ALLOWLIST.items():
        item = recorded[key]
        if not isinstance(item, dict) or (item.get('url'), item.get('bytes'), item.get('sha1_publisher')) != (
            BASE + name,
            size,
            sha1,
        ):
            raise ValueError('Archivdaten widersprechen den gebundenen Quellen')
    return recorded


def _pin_digest():
    return hashlib.sha256(json.dumps(ALLOWLIST, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _no_symlink_parents(path):
    path = Path(path).absolute()
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError('Symlink in Cachepfad nicht erlaubt')


@contextmanager
def owned_cache(path):
    path = Path(path).absolute()
    _no_symlink_parents(path)
    created = False
    try:
        path.mkdir(parents=True, mode=0o700)
        created = True
    except FileExistsError:
        if not path.is_dir():
            raise ValueError('Cacheziel ist kein Verzeichnis') from None
    if not created and ((path / MARKER).is_symlink() or not (path / MARKER).is_file()):
        raise ValueError('Vorhandener Cache ist nicht als eigener Cache markiert')
    lock_path = path / '.lock'
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Ungültige Cache-Sperre')
        fcntl.flock(fd, fcntl.LOCK_EX)
        marker = path / MARKER
        if marker.is_symlink():
            raise ValueError('Ungültiger Cachemarker')
        if not marker.exists():
            # A newly created directory may contain only our lock. Never claim
            # an unrelated pre-existing directory, even if it is empty.
            if not created or set(x.name for x in path.iterdir()) != {'.lock'}:
                raise ValueError('Vorhandener Cache ist nicht als eigener Cache markiert')
            marker.write_text(
                json.dumps({'format': 'myai-android-toolchain-v1', 'pin_sha256': _pin_digest()}) + '\n',
                encoding='utf-8',
            )
        else:
            data = json.loads(marker.read_text(encoding='utf-8'))
            if data != {'format': 'myai-android-toolchain-v1', 'pin_sha256': _pin_digest()}:
                raise ValueError('Cachemarker stimmt nicht mit den Archivpins überein')
        yield path
    finally:
        os.close(fd)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Archiv-Umleitung nicht erlaubt')


def _hash_file(path, size, sha1):
    dig1, dig256 = hashlib.sha1(), hashlib.sha256()
    count = 0
    with Path(path).open('rb') as src:
        while chunk := src.read(CHUNK):
            count += len(chunk)
            if count > size:
                return None
            dig1.update(chunk)
            dig256.update(chunk)
    return dig256.hexdigest() if count == size and dig1.hexdigest() == sha1 else None


def download(item, directory, *, opener=None):
    url, size, sha1 = item['url'], item['bytes'], item['sha1_publisher']
    if (url, size, sha1) not in {(BASE + n, s, h) for n, s, h in ALLOWLIST.values()}:
        raise ValueError('Archivadresse oder Prüfsumme nicht freigegeben')
    name = url.removeprefix(BASE)
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('Symlink als Archivverzeichnis nicht erlaubt')
    target = directory / name
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError('Ungültiges Archivziel')
    if target.exists():
        digest = _hash_file(target, size, sha1)
        if digest:
            return target, digest, True
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request(url, headers={'User-Agent': 'MyAI-Toolchain-Preparation/1'})
    fd, part = tempfile.mkstemp(prefix='.download-', suffix='.part', dir=directory)
    try:
        count, h1, h256 = 0, hashlib.sha1(), hashlib.sha256()
        with os.fdopen(fd, 'wb') as dst, opener.open(req, timeout=60) as src:
            final_url = src.geturl()
            if final_url != url:
                raise ValueError('Archivquelle wurde umgeleitet')
            while chunk := src.read(CHUNK):
                count += len(chunk)
                if count > size:
                    raise ValueError('Archiv ist größer als freigegeben')
                dst.write(chunk)
                h1.update(chunk)
                h256.update(chunk)
            if count != size or h1.hexdigest() != sha1:
                raise ValueError('Archivgröße oder Herausgeber-Prüfsumme stimmt nicht')
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(part, target)
        return target, h256.hexdigest(), False
    finally:
        if os.path.exists(part):
            os.unlink(part)


def _entries(zf):
    seen, regular, links, total, output = set(), set(), {}, 0, []
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ValueError('Archiv enthält zu viele Einträge')
    for info in infos:
        name = info.filename
        if (
            not name
            or name.startswith('/')
            or '\\' in name
            or '\x00' in name
            or ':' in name
            or any(part in ('', '.', '..') for part in name.rstrip('/').split('/'))
        ):
            raise ValueError('Ungültiger Archivpfad')
        parts = PurePosixPath(name).parts
        canonical = '/'.join(parts)
        if canonical == EXTRACT_MARKER or canonical in seen:
            raise ValueError('Doppelter oder reservierter Archivpfad')
        seen.add(canonical)
        mode = info.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if file_type not in (0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
            raise ValueError('Spezialdateien sind im Archiv nicht erlaubt')
        if info.flag_bits & 1:
            raise ValueError('Verschlüsselte Archiveinträge werden nicht unterstützt')
        is_dir = info.is_dir()
        is_link = stat.S_ISLNK(mode)
        if (is_dir and file_type == stat.S_IFREG) or (not is_dir and file_type == stat.S_IFDIR):
            raise ValueError('Widersprüchlicher Archiv-Dateityp')
        if is_link:
            if is_dir or info.file_size > 8192:
                raise ValueError('Ungültiger Archivlink')
            try:
                link = zf.read(info).decode('utf-8')
            except UnicodeError:
                raise ValueError('Ungültiges Linkziel') from None
            if not link or link.startswith('/') or '\\' in link or '\x00' in link or ':' in link:
                raise ValueError('Nur relative Archivlinks sind erlaubt')
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(canonical), link))
            root = canonical.split('/')[0]
            if not resolved.startswith(root + '/'):
                raise ValueError('Link verlässt die Archivwurzel')
            links[canonical] = (link, resolved)
        elif not is_dir:
            if info.file_size > MAX_FILE:
                raise ValueError('Archiveintrag ist zu groß')
            total += info.file_size
            if total > MAX_UNPACKED:
                raise ValueError('Archiv ist entpackt zu groß')
            regular.add(canonical)
        output.append((info, canonical, mode, is_dir, is_link))
    directories = set()
    for _, name, _, is_dir, _ in output:
        parts = name.split('/')
        directories.update('/'.join(parts[:i]) for i in range(1, len(parts)))
        if is_dir:
            directories.add(name)
        if any('/'.join(parts[:i]) in regular or '/'.join(parts[:i]) in links for i in range(1, len(parts))):
            raise ValueError('Archivpfad liegt unter einer Datei oder einem Link')
    for name, (link, resolved) in links.items():
        current = posixpath.dirname(name)
        segments = [segment for segment in link.split('/') if segment not in ('', '.')]
        for index, segment in enumerate(segments):
            current = posixpath.dirname(current) if segment == '..' else posixpath.join(current, segment)
            if index < len(segments) - 1 and current not in directories:
                raise ValueError('Archivlink enthält ein fehlendes oder verlinktes Zwischenverzeichnis')
        visited = {name}
        while resolved in links:
            if resolved in visited:
                raise ValueError('Archivlink enthält eine Schleife')
            visited.add(resolved)
            resolved = links[resolved][1]
        if resolved not in regular:
            raise ValueError('Archivlink muss auf eine vorhandene reguläre Datei zeigen')
    return output


def _case_sensitive(directory):
    with tempfile.TemporaryDirectory(prefix='.casecheck-', dir=directory) as tmp:
        root = Path(tmp)
        (root / 'Aa').write_bytes(b'a')
        try:
            with (root / 'aA').open('xb') as dst:
                dst.write(b'b')
        except FileExistsError:
            return False
        return (root / 'Aa').read_bytes() == b'a' and (root / 'aA').read_bytes() == b'b'


def _verify_extraction(target, archive_sha, archive):
    marker = target / EXTRACT_MARKER
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        manifest = json.loads(marker.read_text(encoding='utf-8'))
        if manifest.get('archive_sha256') != archive_sha or not isinstance(manifest.get('files'), dict):
            return False
        with zipfile.ZipFile(archive) as zf:
            entries = _entries(zf)
            expected_files, expected_dirs = set(), set()
            for info, name, mode, is_dir, is_link in entries:
                parts = name.split('/')
                expected_dirs.update('/'.join(parts[:i]) for i in range(1, len(parts)))
                if is_dir:
                    expected_dirs.add(name)
                    continue
                expected_files.add(name)
                path = target.joinpath(*parts)
                if any(target.joinpath(*parts[:i]).is_symlink() for i in range(1, len(parts))):
                    return False
                if is_link:
                    if not path.is_symlink() or os.readlink(path) != zf.read(info).decode('utf-8'):
                        return False
                    continue
                if path.is_symlink() or not path.is_file() or path.stat().st_size != info.file_size:
                    return False
                if stat.S_IMODE(path.stat().st_mode) != (0o755 if mode & 0o111 else 0o644):
                    return False
                # Read the verified ZIP itself, not only its mutable manifest.
                with zf.open(info) as src, path.open('rb') as dst:
                    while True:
                        a, b = src.read(CHUNK), dst.read(CHUNK)
                        if a != b:
                            return False
                        if not a:
                            break
            actual_files, actual_dirs = set(), set()
            for base, dirs, files in os.walk(target, followlinks=False):
                for name in dirs[:]:
                    path = Path(base) / name
                    relative = path.relative_to(target).as_posix()
                    if path.is_symlink():
                        actual_files.add(relative)
                        dirs.remove(name)
                    else:
                        actual_dirs.add(relative)
                for name in files:
                    path = Path(base) / name
                    if path != marker:
                        actual_files.add(path.relative_to(target).as_posix())
            return actual_files == expected_files and actual_dirs == expected_dirs
    except (OSError, ValueError, TypeError, zipfile.BadZipFile):
        return False


def extract(archive, sha256, directory, key):
    directory = Path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('Symlink als Extraktionsverzeichnis nicht erlaubt')
    if not _case_sensitive(directory):
        raise ValueError('Ziel-Dateisystem unterscheidet Groß-/Kleinschreibung nicht')
    target = directory / key
    if target.is_symlink():
        raise ValueError('Symlink als Extraktionsziel nicht erlaubt')
    if target.exists():
        if target.is_dir() and _verify_extraction(target, sha256, archive):
            return target, True
        raise ValueError('Bestehende Extraktion ist fremd oder beschädigt')
    tmp = Path(tempfile.mkdtemp(prefix='.extract-', dir=directory))
    try:
        manifest = {}
        with zipfile.ZipFile(archive) as zf:
            entries = _entries(zf)
            for info, name, mode, is_dir, is_link in entries:
                dest = tmp.joinpath(*name.split('/'))
                if is_dir:
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                if is_link:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                digest, count = hashlib.sha256(), 0
                with zf.open(info) as src, dest.open('xb') as dst:
                    while chunk := src.read(CHUNK):
                        count += len(chunk)
                        if count > info.file_size:
                            raise ValueError('Archiveintrag größer als deklariert')
                        dst.write(chunk)
                        digest.update(chunk)
                if count != info.file_size:
                    raise ValueError('Archiveintrag unvollständig')
                new_mode = 0o755 if mode & 0o111 else 0o644
                dest.chmod(new_mode)
                manifest[name] = {'bytes': count, 'sha256': digest.hexdigest(), 'mode': new_mode}
            for info, name, mode, is_dir, is_link in entries:
                if is_link:
                    dest = tmp.joinpath(*name.split('/'))
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(zf.read(info).decode('utf-8'), dest)
        (tmp / EXTRACT_MARKER).write_text(
            json.dumps({'archive_sha256': sha256, 'files': manifest}, sort_keys=True) + '\n', encoding='utf-8'
        )
        os.replace(tmp, target)
        return target, False
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def prepare(plan):
    _no_symlink_parents(DEST)
    with owned_cache(DEST) as cache:
        downloads, extracted = cache / 'archives', cache / 'extracted'
        if any(item.name not in {MARKER, '.lock', 'archives', 'extracted'} for item in cache.iterdir()):
            raise ValueError('Unbekannter Eintrag im eigenen Cache; nicht fortgesetzt')
        expected_archives = {name for name, _, _ in ALLOWLIST.values()}
        expected_trees = {key.replace(';', '-') for key in ALLOWLIST}
        for directory, allowed in ((downloads, expected_archives), (extracted, expected_trees)):
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise ValueError('Ungültiges Cache-Unterverzeichnis')
            if directory.exists() and any(item.name not in allowed for item in directory.iterdir()):
                raise ValueError('Unbekannter oder unterbrochener Cacheeintrag; bitte prüfen')
        for key, item in plan.items():
            print('Prüfe', key, flush=True)
            archive, sha, reused = download(item, downloads)
            safe_key = key.replace(';', '-')
            path, reused_tree = extract(archive, sha, extracted, safe_key)
            print(
                json.dumps(
                    {
                        'package': key,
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
    parser.add_argument('--prepare', action='store_true', help='Download and unpack the four pinned archives')
    args = parser.parse_args()
    try:
        plan = load_plan()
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
