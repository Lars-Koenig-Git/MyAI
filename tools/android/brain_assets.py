"""Stage the pinned Android SQLCipher build for a protected-profile APK."""

import json
from pathlib import Path
import shutil
import tarfile


MANIFEST = Path(__file__).with_name('sqlcipher-build-inputs.json')
WRAPPER_FILES = ('sqlcipher3/__init__.py', 'sqlcipher3/dbapi2.py', 'LICENSE')


def _regular_file(path, label):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'{label} is not a regular file: {path}')
    return path


def _load_inputs(root, manifest):
    manifest = Path(manifest) if manifest is not None else MANIFEST
    if not manifest.is_absolute():
        manifest = Path(root) / manifest
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError('Android SQLCipher input manifest is not a regular file.')
    return json.loads(manifest.read_text(encoding='utf-8'))


def _input_path(path, root):
    path = Path(path)
    return path if path.is_absolute() else Path(root) / path


def stage(
    root,
    arch,
    distribution,
    app,
    sha,
    *,
    driver=None,
    source_archive=None,
    native_libraries=None,
    manifest=None,
    fresh_build=None,
):
    """Stage SQLCipher with pinned inputs, optionally supplied by the caller.

    The default paths keep existing local builds working. A clean publisher or
    test build can pass its prepared driver, source archive, and ABI libraries
    directly, without recreating this repository's historical build tree.
    """
    root = Path(root)
    distribution = Path(distribution)
    app = Path(app)
    build = _load_inputs(root, manifest)
    verified = build['architectures'][arch]

    if driver is None:
        raise ValueError('Android SQLCipher driver missing: build it with --brain-build-driver.')
    driver = _input_path(driver, root)
    package = _input_path(source_archive or build['default_source_archive'], root)
    driver = _regular_file(driver, 'Android SQLCipher driver')
    package = _regular_file(package, 'Android SQLCipher source archive')
    if fresh_build is not None and fresh_build.get('arch') != arch:
        raise ValueError('Android SQLCipher build receipt belongs to a different ABI.')
    if fresh_build is not None and fresh_build.get('flags') != build['flags']:
        raise ValueError('Android SQLCipher build flags differ from the pinned list.')
    linked = fresh_build if fresh_build is not None else verified
    if sha(driver) != linked['driver_sha256']:
        raise ValueError('Android SQLCipher-Treiber entspricht nicht dem festgelegten Hash.')
    if sha(package) != build['source']['sdist_sha256']:
        raise ValueError('Android SQLCipher-Quellarchiv entspricht nicht dem festgelegten Hash.')

    expected_libraries = linked['native_libraries']
    if set(expected_libraries) != set(verified['native_libraries']):
        raise ValueError('Android SQLCipher native library list differs from the prepared ABI.')
    if native_libraries is None:
        native_libraries = {name: distribution / 'libs' / arch / name for name in expected_libraries}
    elif set(native_libraries) != set(expected_libraries):
        raise ValueError('Android SQLCipher-native libraries do not match the pinned ABI inputs.')
    for name, digest in expected_libraries.items():
        library = _input_path(native_libraries[name], root)
        library = _regular_file(library, 'Android SQLCipher native dependency')
        if sha(library) != digest:
            raise ValueError(f'Android SQLCipher wurde gegen eine andere {arch}-Bibliothek gebaut: {name}')

    site = distribution / ('_python_bundle__' + arch) / '_python_bundle/site-packages/sqlcipher3'
    site.mkdir(parents=True)
    shutil.copyfile(driver, site / '_sqlite3.so')
    with tarfile.open(package, 'r:gz') as archive:
        for name in WRAPPER_FILES:
            member = archive.getmember(build['source']['archive_root'] + '/' + name)
            if not member.isfile():
                raise ValueError('Unerwarteter Android SQLCipher-Paketinhalt.')
            with archive.extractfile(member) as stream:
                (site / Path(name).name).write_bytes(stream.read())
    flag = app / 'android_protected_profile.json'
    flag.write_text('{"format":"myai-android-protected-profile-v1"}\n', encoding='utf-8')
    result = {
        'driver_sha256': sha(driver),
        'source_archive_sha256': sha(package),
        'staged_files': {item.name: sha(item) for item in sorted(site.iterdir())},
        'flag_sha256': sha(flag),
        'licenses': build['licenses'],
    }
    if fresh_build is not None:
        result['fresh_build'] = fresh_build
    return result
