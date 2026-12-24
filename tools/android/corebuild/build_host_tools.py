#!/usr/bin/env python3
"""Build pinned GNU host tools only inside the disposable MyAI Android cache."""

from __future__ import annotations
import hashlib
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile
import urllib.request
import uuid

import prepare_build_env as prep

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT / '.work/android/core-build'
WORK = BASE / 'host-tools'
PREFIX = BASE / 'host-env/host'
SIZES = {'m4': 2080016, 'autoconf': 1389680, 'automake': 1652632, 'libtool': 1056924}
MARKER = 'myai-gnu-host-tools-v1\n'


def _safe_components(path: Path):
    if '..' in path.parts:
        raise ValueError('Path traversal rejected')
    path = Path(os.path.abspath(path))
    for item in (*reversed(path.parents), path):
        if item.is_symlink():
            raise ValueError('Symlink component rejected')
    return path


def init_dirs(work=WORK, prefix=PREFIX):
    # Tests may supply a temporary root, but the CLI passes fixed constants only.
    work, prefix = _safe_components(work), _safe_components(prefix)
    if work.exists():
        marker = work / '.myai-gnu-owned'
        if marker.is_symlink() or not marker.is_file() or marker.read_text() != MARKER:
            raise ValueError('Unowned host-tool directory; refusing reuse')
    else:
        work.mkdir(parents=True, mode=0o700)
        (work / '.myai-gnu-owned').write_text(MARKER)
    for item in ('archives', 'sources', 'build', 'logs', 'status'):
        p = work / item
        _safe_components(p)
        p.mkdir(exist_ok=True, mode=0o700)
    _safe_components(prefix)
    if prefix.exists():
        marker = prefix / '.myai-gnu-prefix'
        if marker.is_symlink() or not marker.is_file() or marker.read_text() != MARKER:
            raise ValueError('Unowned prefix; refusing reuse')
    else:
        prefix.mkdir(parents=True, mode=0o700)
        (prefix / '.myai-gnu-prefix').write_text(MARKER)
    return work, prefix


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for part in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(part)
    return digest.hexdigest()


def verify_archive(path, size, digest):
    return path.is_file() and not path.is_symlink() and path.stat().st_size == size and sha256(path) == digest


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit

        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != 'https' or new.hostname != 'ftp.gnu.org' or new.netloc != old.netloc:
            raise ValueError('Unexpected download redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, target, size, digest):
    if target.exists() or target.is_symlink():
        if not verify_archive(target, size, digest):
            raise ValueError('Existing archive fails pinned size/hash')
        return
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), SameOriginRedirect())
    tmp = target.parent / ('.download-' + uuid.uuid4().hex)
    try:
        with opener.open(
            urllib.request.Request(url, headers={'User-Agent': 'MyAI-host-tools/1'}), timeout=60
        ) as response:
            hasher = hashlib.sha256()
            used = 0
            with tmp.open('xb') as out:
                while part := response.read(1024 * 256):
                    used += len(part)
                    if used > size:
                        raise ValueError('Archive exceeds pinned length')
                    hasher.update(part)
                    out.write(part)
                out.flush()
                os.fsync(out.fileno())
        if used != size or hasher.hexdigest() != digest:
            raise ValueError('Archive does not match pinned size/hash')
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()


def extract_safe(archive, destination, expected_top):
    if destination.exists() or destination.is_symlink():
        raise ValueError('Source already exists')
    with tarfile.open(archive, 'r:xz') as tf:
        members = tf.getmembers()
        if len(members) > 200000 or sum(m.size for m in members) > 1024 * 1024 * 1024:
            raise ValueError('Source archive too large')
        names = set()
        for member in members:
            parts = PurePosixPath(member.name).parts
            if (
                not parts
                or parts[0] != expected_top
                or member.name.startswith('/')
                or '..' in parts
                or member.name in names
                or member.issym()
                or member.islnk()
                or member.isdev()
                or member.isfifo()
            ):
                raise ValueError('Unsafe archive member')
            names.add(member.name)
            tarfile.data_filter(member, str(destination.parent))
        with tempfile.TemporaryDirectory(prefix='.extract-', dir=destination.parent) as tmp:
            tf.extractall(tmp, members=members, filter='data')
            extracted = Path(tmp) / expected_top
            if not extracted.is_dir() or extracted.is_symlink():
                raise ValueError('Expected source directory missing')
            os.rename(extracted, destination)


def source_tree_sha256(source):
    """Detect local edits before reusing an extracted source tree."""
    digest = hashlib.sha256()
    for item in sorted(source.rglob('*'), key=lambda p: p.relative_to(source).as_posix()):
        relative = item.relative_to(source).as_posix().encode()
        if item.is_symlink():
            kind, payload = b'L', os.readlink(item).encode()
        elif item.is_file():
            kind, payload = b'F', bytes.fromhex(sha256(item))
        elif item.is_dir():
            kind, payload = b'D', b''
        else:
            raise ValueError('Unexpected source file type')
        digest.update(kind + len(relative).to_bytes(4, 'big') + relative + len(payload).to_bytes(4, 'big') + payload)
    return digest.hexdigest()


def license_evidence(source):
    files = sorted(p for p in source.glob('COPYING*') if p.is_file() and not p.is_symlink())
    if not files:
        raise ValueError('Source license information missing')
    evidence = []
    for file in files:
        if file.stat().st_size > 1024 * 1024:
            raise ValueError('Unexpectedly large license file')
        data = file.read_bytes()
        evidence.append(
            {
                'file': file.name,
                'sha256': hashlib.sha256(data).hexdigest(),
                'bytes': len(data),
                'license_markers': [
                    s
                    for s in (
                        'GNU GENERAL PUBLIC LICENSE',
                        'GNU LESSER GENERAL PUBLIC LICENSE',
                        'exception',
                        'EXCEPTION',
                    )
                    if s.encode() in data
                ],
            }
        )
    if not any(x['license_markers'] for x in evidence):
        raise ValueError('GNU license text not recognized')
    return evidence


def run_one(name, work, prefix, env):
    version, digest, release = prep.GNU[name]
    top = f'{name}-{version}'
    archive = work / 'archives' / (top + '.tar.xz')
    source = work / 'sources' / top
    source_stamp = work / 'sources' / (top + '.json')
    completed = work / 'status' / (top + '.json')
    url = f'https://ftp.gnu.org/gnu/{name}/{top}.tar.xz'
    download(url, archive, SIZES[name], digest)
    # A completed package needs no further execution: verify its binary first.
    binary = prefix / 'bin' / name
    if completed.exists():
        previous = json.loads(completed.read_text())
        if not binary.is_file() or binary.is_symlink() or sha256(binary) != previous.get('binary_sha256'):
            raise ValueError('Installed binary differs from completed build marker')
        return previous
    if source.exists():
        if not source_stamp.is_file():
            raise ValueError('Existing source has no origin marker')
        stamp = json.loads(source_stamp.read_text())
        if stamp.get('archive_sha256') != digest or stamp.get('tree_sha256') != source_tree_sha256(source):
            raise ValueError('Existing source changed or lacks tree integrity marker')
    else:
        extract_safe(archive, source, top)
        with source_stamp.open('x') as out:
            json.dump({'archive_sha256': digest, 'tree_sha256': source_tree_sha256(source)}, out)
    licenses = license_evidence(source)
    build = work / 'build' / (top + '-' + uuid.uuid4().hex)
    build.mkdir(mode=0o700)
    log = work / 'logs' / (build.name + '.log')
    with log.open('x', encoding='utf-8') as out:
        for command in ([str(source / 'configure'), '--prefix=' + str(prefix)], ['make', '-j4'], ['make', 'install']):
            print('$ ' + repr(command), file=out, flush=True)
            subprocess.run(command, cwd=build, env=env, stdout=out, stderr=subprocess.STDOUT, check=True)
    if not binary.is_file() or binary.is_symlink():
        raise ValueError('Expected executable missing')
    version_output = subprocess.run(
        [str(binary), '--version'], env=env, text=True, capture_output=True, check=True
    ).stdout.splitlines()[0]
    if version not in version_output:
        raise ValueError('Unexpected installed tool version')
    record = {
        'name': name,
        'version': version,
        'url': url,
        'archive_bytes': SIZES[name],
        'archive_sha256': digest,
        'release': release,
        'licenses': licenses,
        'binary_sha256': sha256(binary),
        'version_output': version_output,
        'build_log': str(log.relative_to(BASE)),
    }
    with completed.open('x') as out:
        json.dump(record, out, indent=2)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rust-sysroot', type=Path, required=True)
    args = parser.parse_args()
    sysroot = args.rust_sysroot.resolve(strict=True)
    if not sysroot.is_dir() or not (sysroot / 'bin/rustc').is_file():
        parser.error('--rust-sysroot must point to a Rust toolchain')
    work, prefix = init_dirs()
    env = prep.isolated_env(BASE / 'host-env', sysroot)
    for name in ('m4', 'autoconf', 'automake', 'libtool'):
        print('START ' + name, flush=True)
        result = run_one(name, work, prefix, env)
        print('DONE ' + json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
