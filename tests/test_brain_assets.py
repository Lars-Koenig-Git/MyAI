import hashlib
import io
import json
import tarfile

import pytest

from tools.android import brain_assets


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepared_inputs(tmp_path):
    root = tmp_path / 'clean-checkout'
    root.mkdir()
    prepared = tmp_path / 'prepared'
    prepared.mkdir()
    driver_paths = {}
    native_paths = {}
    architectures = {}
    for arch, marker in [('arm64-v8a', b'arm'), ('x86_64', b'x86')]:
        driver = prepared / f'{arch}-_sqlite3.so'
        driver.write_bytes(b'synthetic SQLCipher extension ' + marker)
        driver_paths[arch] = driver
        libraries = {}
        paths = {}
        for name in ('libpython3.13.so', 'libcrypto.so'):
            library = prepared / f'{arch}-{name}'
            library.write_bytes(b'synthetic ' + marker + b' ' + name.encode())
            libraries[name] = digest(library)
            paths[name] = library
        native_paths[arch] = paths
        architectures[arch] = {
            'driver_sha256': digest(driver),
            'native_libraries': libraries,
        }

    archive = prepared / 'sqlcipher3-0.6.5.tar.gz'
    with tarfile.open(archive, 'w:gz') as output:
        for name, content in {
            'sqlcipher3-0.6.5/sqlcipher3/__init__.py': b'from .dbapi2 import connect\n',
            'sqlcipher3-0.6.5/sqlcipher3/dbapi2.py': b'def connect(*args): pass\n',
            'sqlcipher3-0.6.5/LICENSE': b'synthetic license\n',
        }.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            output.addfile(info, io.BytesIO(content))

    manifest = root / 'tools/android/sqlcipher-build-inputs.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                'source': {
                    'sdist_sha256': digest(archive),
                    'archive_root': 'sqlcipher3-0.6.5',
                },
                'default_source_archive': 'unused',
                'licenses': [{'component': 'synthetic', 'license': 'test'}],
                'architectures': architectures,
                'flags': ['-DSQLITE_HAS_CODEC=1'],
            }
        )
    )
    return root, prepared, driver_paths, archive, native_paths, manifest


@pytest.mark.parametrize('arch', ['arm64-v8a', 'x86_64'])
def test_stage_uses_caller_prepared_inputs_without_historical_tree(tmp_path, arch):
    root, prepared, drivers, archive, libraries, manifest = prepared_inputs(tmp_path)
    distribution = tmp_path / 'dist'
    app = tmp_path / 'app'
    distribution.mkdir()
    app.mkdir()

    result = brain_assets.stage(
        root,
        arch,
        distribution,
        app,
        digest,
        driver=drivers[arch],
        source_archive=archive,
        native_libraries=libraries[arch],
        manifest=manifest,
    )

    site = distribution / f'_python_bundle__{arch}/_python_bundle/site-packages/sqlcipher3'
    assert sorted(path.name for path in site.iterdir()) == [
        'LICENSE',
        '__init__.py',
        '_sqlite3.so',
        'dbapi2.py',
    ]
    assert (site / '_sqlite3.so').read_bytes() == drivers[arch].read_bytes()
    assert result['driver_sha256'] == digest(drivers[arch])
    assert result['source_archive_sha256'] == digest(archive)
    assert result['licenses'] == [{'component': 'synthetic', 'license': 'test'}]
    assert (app / 'android_protected_profile.json').is_file()


def test_stage_rejects_other_abi_native_libraries(tmp_path):
    root, prepared, drivers, archive, libraries, manifest = prepared_inputs(tmp_path)
    distribution = tmp_path / 'dist'
    distribution.mkdir()
    app = tmp_path / 'app'
    app.mkdir()
    with pytest.raises(ValueError, match='arm64-v8a'):
        brain_assets.stage(
            root,
            'arm64-v8a',
            distribution,
            app,
            digest,
            driver=drivers['arm64-v8a'],
            source_archive=archive,
            native_libraries=libraries['x86_64'],
            manifest=manifest,
        )


def test_rebuilt_driver_must_match_its_build_receipt_and_libraries(tmp_path):
    root, prepared, drivers, archive, libraries, manifest = prepared_inputs(tmp_path)
    arch = 'x86_64'
    distribution = tmp_path / 'dist'
    app = tmp_path / 'app'
    app.mkdir()
    lib_dir = distribution / 'libs' / arch
    lib_dir.mkdir(parents=True)
    for name in libraries[arch]:
        (lib_dir / name).write_bytes(b'rebuilt native library ' + name.encode())
    fresh = prepared / 'driver-rebuilt.so'
    fresh.write_bytes(b'rebuilt synthetic driver')
    proof = {
        'arch': arch,
        'driver_sha256': digest(fresh),
        'native_libraries': {path.name: digest(path) for path in lib_dir.iterdir()},
        'flags': ['-DSQLITE_HAS_CODEC=1'],
    }
    options = {'driver': fresh, 'source_archive': archive, 'manifest': manifest}
    with pytest.raises(ValueError, match='different ABI'):
        brain_assets.stage(root, arch, distribution, app, digest, **options, fresh_build={**proof, 'arch': 'arm64-v8a'})
    with pytest.raises(ValueError, match='build flags'):
        brain_assets.stage(root, arch, distribution, app, digest, **options, fresh_build={**proof, 'flags': []})
    library = lib_dir / 'libcrypto.so'
    native = library.read_bytes()
    library.write_bytes(b'changed after build')
    with pytest.raises(ValueError, match='libcrypto.so'):
        brain_assets.stage(root, arch, distribution, app, digest, **options, fresh_build=proof)
    library.write_bytes(native)
    assert (
        brain_assets.stage(root, arch, distribution, app, digest, **options, fresh_build=proof)['fresh_build'] == proof
    )


def test_stage_rejects_changed_or_symlinked_inputs(tmp_path):
    root, prepared, drivers, archive, libraries, manifest = prepared_inputs(tmp_path)
    distribution = tmp_path / 'dist'
    distribution.mkdir()
    app = tmp_path / 'app'
    app.mkdir()
    drivers['arm64-v8a'].write_bytes(b'drifted driver')
    with pytest.raises(ValueError, match='Treiber'):
        brain_assets.stage(
            root,
            'arm64-v8a',
            distribution,
            app,
            digest,
            driver=drivers['arm64-v8a'],
            source_archive=archive,
            native_libraries=libraries['arm64-v8a'],
            manifest=manifest,
        )

    foreign = prepared / 'foreign.so'
    foreign.write_bytes(b'foreign')
    link = prepared / 'linked-driver.so'
    link.symlink_to(foreign)
    with pytest.raises(ValueError, match='regular file'):
        brain_assets.stage(
            root,
            'arm64-v8a',
            distribution,
            app,
            digest,
            driver=link,
            source_archive=archive,
            native_libraries=libraries['arm64-v8a'],
            manifest=manifest,
        )
