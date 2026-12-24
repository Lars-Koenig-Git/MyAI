"""Build and sign the list of add-ons MyAI fetches (``myai.app.packages.official``).

    python tools/packages/build_list.py LIST.json --key KEY.pem --out offers.myai

LIST.json holds a number that rises with every new list and one entry per add-on:

    {"number": 1, "items": [{"package": "beispiel-1.myai", "url": "https://…/beispiel-1.myai",
                             "nutzen": "Ein Satz, was die Erweiterung bringt.", "tabellen": false}]}

``package`` is the signed package (path relative to LIST.json); id, name, version, fitting MyAI versions, kind and
needs are read from it. It has to be signed with the same key as the list. ``url`` is the https address the same
file is published at, in the add-on's own repository. MyAI follows no redirect: give the address of the raw file in the
repository, not that of a release download. ``tabellen`` says whether the add-on reads tables. The key
follows the rules of ``build_package.py``. The finished list is checked with MyAI's own reader before it is written.
"""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from myai.app.packages.format import MAX_PACKAGE_BYTES, verify_list, verify_package  # noqa: E402
from tools.packages.build_package import signing_key  # noqa: E402

_ENTRY = {'package', 'url', 'nutzen', 'tabellen'}


def _listed(folder, entry, public):
    if type(entry) is not dict or entry.keys() != _ENTRY:
        raise ValueError(f'Ein Eintrag braucht genau die Felder {", ".join(sorted(_ENTRY))}.')
    path = folder / entry['package']
    if path.stat().st_size > MAX_PACKAGE_BYTES:
        raise ValueError(f'{path.name} ist zu groß.')
    raw = path.read_bytes()
    manifest = json.loads(raw[64:])
    package = verify_package(raw, public_key=public, app_version=manifest['min_app'], expected_id=manifest['id'])
    return {
        'id': package.id,
        'name': package.name,
        'version': package.version,
        'min_app': manifest['min_app'],
        'max_app': manifest['max_app'],
        'art': package.art,
        'braucht': list(package.braucht),
        'url': entry['url'],
        'nutzen': entry['nutzen'],
        'tabellen': entry['tabellen'],
    }


def build(spec, key):
    """The signed list for ``spec`` (the path of LIST.json), signed with ``key`` (Ed25519PrivateKey)."""
    spec = Path(spec)
    data = json.loads(spec.read_text(encoding='utf-8'))
    if type(data) is not dict or data.keys() != {'number', 'items'} or type(data['items']) is not list:
        raise ValueError('Die Liste braucht genau die Felder number und items.')
    public = key.public_key().public_bytes_raw()
    items = [_listed(spec.parent, entry, public) for entry in data['items']]
    payload = json.dumps(
        {'format': 1, 'type': 'myai-list', 'number': data['number'], 'items': items},
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
    ).encode('utf-8')
    raw = key.sign(payload) + payload
    verify_list(raw, public_key=public)
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description='Die Liste der Erweiterungen bauen und signieren.')
    parser.add_argument('spec', type=Path, help='LIST.json')
    parser.add_argument('--key', type=Path, required=True, help='privater Ed25519-Schlüssel (PEM)')
    parser.add_argument('--out', type=Path, required=True, help='Ziel, z. B. .work/packages/offers.myai')
    args = parser.parse_args(argv)
    key = signing_key(args.key, parser, args.spec.resolve().parent)
    try:
        raw = build(args.spec, key)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))
    with args.out.open('xb') as handle:
        handle.write(raw)
    print(f'{args.out}: {len(raw)} Bytes')
    print('Öffentlicher Schlüssel:', key.public_key().public_bytes_raw().hex())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
