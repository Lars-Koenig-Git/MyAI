"""Build and sign a MyAI add-on from a source folder.

    python tools/packages/build_package.py SOURCE --key KEY.pem --out PACKAGE.myai
    python tools/packages/build_package.py --new-key .work/packages/test-key.pem

SOURCE holds ``package.json`` (``id``, ``name``, ``version``, ``min_app``, ``max_app``) and the add-on's files, nothing
else: ``entry.py``, modules below ``python/`` and page files below ``web/`` (JS, CSS, SVG, JSON, PNG with names of
letters, digits, ``.``, ``_``, ``-``). Hidden files, caches and editor backups are left out; any other file stops the
build. The key is an unencrypted Ed25519 private key (PEM, PKCS #8) in a file outside the source folder and outside
any tracked Git folder; ``--new-key`` writes one that only you can read and refuses a place Git would track. The finished package is checked with MyAI's own reader before it is written, and the
public key the offer needs is printed (hex).
"""

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from myai.app.packages.code import ENTRY, FOLDER  # noqa: E402
from myai.app.packages.contract import web_type  # noqa: E402
from myai.app.packages.format import verify_package  # noqa: E402

MANIFEST = 'package.json'
_FIELDS = {'id', 'name', 'version', 'min_app', 'max_app'}
_OPTIONAL = {'art', 'braucht'}
# Left out without asking: caches, hidden files and the leftovers of editors.
_SKIPPED_DIRS = {'__pycache__'}
_BACKUPS = ('~', '.bak', '.orig', '.swp', '.tmp', '.pyc')


def _wanted(name):
    """Whether a file belongs in the package: entry.py, modules below python/, page files MyAI serves below web/."""
    if name == ENTRY:
        return True
    if name.startswith(FOLDER):
        parts = name[len(FOLDER) :].split('/')
        return name.endswith('.py') and all(
            part.isascii() and part.removesuffix('.py').isidentifier() for part in parts
        )
    return web_type(name) is not None


def source_paths(source):
    """``[(name in the package, path)]`` of the add-on's files below ``source``; ``ValueError`` for any other file."""
    source = Path(source)
    found = []
    for path in sorted(source.rglob('*')):
        relative = path.relative_to(source)
        name = relative.as_posix()
        if any(part in _SKIPPED_DIRS or part.startswith('.') for part in relative.parts) or name.endswith(_BACKUPS):
            continue
        if path.is_symlink():
            raise ValueError(f'Verknüpfungen werden nicht eingepackt: {name}')
        if path.is_dir() or name == MANIFEST:
            continue
        if not _wanted(name):
            raise ValueError(
                f'{name} gehört nicht in ein Paket (nur entry.py, python/**.py und web/** als JS, CSS, SVG, JSON, PNG'
                ' mit Namen aus Buchstaben, Ziffern, „.“, „_“, „-“).'
            )
        found.append((name, path))
    return found


def read_source(source, version=None):
    """``(fields of package.json, the manifest as signed packages carry it, as bytes)``."""
    source = Path(source)
    fields = json.loads((source / MANIFEST).read_text(encoding='utf-8'))
    if type(fields) is not dict or not _FIELDS <= fields.keys() <= _FIELDS | _OPTIONAL:
        raise ValueError(f'{MANIFEST} braucht genau die Felder {", ".join(sorted(_FIELDS))} (optional: art, braucht).')
    if version is not None:
        fields['version'] = version
    files = {name: base64.b64encode(path.read_bytes()).decode('ascii') for name, path in source_paths(source)}
    manifest = dict(format=1, **fields, files=files)
    return fields, json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def _inside(path, folder):
    return Path(path).resolve().is_relative_to(Path(folder).resolve())


def _tracked_place(path):
    """True when ``path`` lies in a Git working tree and Git would not ignore it there."""
    folder = Path(path).resolve().parent
    found = subprocess.run(['git', '-C', str(folder), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    if found.returncode:
        return False
    ignored = subprocess.run(['git', '-C', str(folder), 'check-ignore', '-q', str(Path(path).resolve())])
    return ignored.returncode != 0


def build(source, key, version=None):
    """The signed package bytes for ``source`` (a folder), signed with ``key`` (Ed25519PrivateKey)."""
    fields, payload = read_source(source, version)
    raw = key.sign(payload) + payload
    public = key.public_key().public_bytes_raw()
    verify_package(raw, public_key=public, app_version=fields['min_app'], expected_id=fields['id'])
    return raw


def signing_key(path, parser, inside):
    """The key for signing, refused in the folder it signs from and in a place Git would track."""
    if _inside(path, inside):
        parser.error('Der Schlüssel darf nicht im Quellordner liegen.')
    if _tracked_place(path):
        parser.error(f'{path} liegt in einem Git-Arbeitsbaum und wird nicht ignoriert.')
    return read_key(path)


def read_key(path):
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError('Der Schlüssel ist kein Ed25519-Schlüssel.')
    return key


def new_key(path):
    if _tracked_place(path):
        raise ValueError(f'{path} liegt in einem Git-Arbeitsbaum und wird nicht ignoriert. Schlüssel nie dorthin.')
    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as handle:
        handle.write(pem)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Ein MyAI-Paket bauen und signieren.')
    parser.add_argument('source', nargs='?', type=Path, help='Quellordner mit package.json')
    parser.add_argument('--key', type=Path, help='privater Ed25519-Schlüssel (PEM)')
    parser.add_argument('--out', type=Path, help='Ziel, z. B. .work/packages/beispiel.myai')
    parser.add_argument('--version', type=int, help='Paketversion statt der aus package.json')
    parser.add_argument('--new-key', type=Path, help='neuen Schlüssel in diese Datei schreiben und enden')
    args = parser.parse_args(argv)
    if args.new_key:
        try:
            new_key(args.new_key)
        except ValueError as exc:
            parser.error(str(exc))
        print('Öffentlicher Schlüssel:', read_key(args.new_key).public_key().public_bytes_raw().hex())
        return 0
    if not (args.source and args.key and args.out):
        parser.error('SOURCE, --key und --out sind nötig.')
    key = signing_key(args.key, parser, args.source)
    try:
        raw = build(args.source, key, args.version)
    except ValueError as exc:
        parser.error(str(exc))
    with args.out.open('xb') as handle:
        handle.write(raw)
    print(f'{args.out}: {len(raw)} Bytes')
    print('Öffentlicher Schlüssel:', key.public_key().public_bytes_raw().hex())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
