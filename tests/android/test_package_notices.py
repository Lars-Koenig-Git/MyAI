import hashlib
import json
from pathlib import Path

import pytest

from tools.android import package_notices


def write(path, data=b'license text'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fixture_tree(tmp_path, arch='arm64-v8a'):
    root = tmp_path / 'repo'
    for rel in (
        'LICENSE',
        'NOTICE.md',
        'licenses/ACKNOWLEDGMENTS.md',
        'tools/android/licenses/PYTHON-FOR-ANDROID-LICENSE',
        'tools/android/licenses/CFFI-LICENSE',
    ):
        write(root / rel)
    sqlcipher_license = 'tools/android/licenses/SQLCIPHER-COMMUNITY-LICENSE.md'
    write(root / sqlcipher_license, (Path(__file__).resolve().parents[2] / sqlcipher_license).read_bytes())
    build = tmp_path / 'build'
    native = build / ('native-x86_64' if arch == 'x86_64' else 'native')
    target = arch + '__ndk_target_21'
    paths = [
        native
        / 'p4a/build/other_builds/python3'
        / target
        / 'python3/android-build/android-root/lib/python3.13/LICENSE.txt',
        native / 'p4a/build/other_builds/openssl' / target / 'openssl3/LICENSE.txt',
        native / 'p4a/build/other_builds/sqlite3' / target / 'sqlite3/LICENSE.md',
    ]
    for path in paths:
        write(path)
    distribution = tmp_path / 'dist'
    site = distribution / ('_python_bundle__' + arch) / '_python_bundle/site-packages'
    write(site / 'sqlcipher3/LICENSE')
    write(site / 'cryptography-1.dist-info/licenses/LICENSE.APACHE')
    return root, build, distribution


def test_stage_copies_exact_sources_and_hash_inventory(tmp_path):
    root, build, distribution = fixture_tree(tmp_path)
    app = tmp_path / 'app'
    result = package_notices.stage(root, build, 'arm64-v8a', distribution, app, digest)

    inventory_path = app / 'third-party-notices/SOURCES.json'
    inventory = json.loads(inventory_path.read_text())
    paths = {row['path'] for row in inventory['files']}
    assert 'android/cpython/LICENSE.txt' in paths
    assert 'android/openssl/LICENSE.txt' in paths
    assert 'android/sqlite/LICENSE.md' in paths
    assert 'android/sqlcipher/LICENSE.md' in paths
    assert 'python/sqlcipher3/LICENSE' in paths
    assert 'python/cryptography-1.dist-info/licenses/LICENSE.APACHE' in paths
    for row in inventory['files']:
        assert digest(app / 'third-party-notices' / row['path']) == row['sha256']
    assert result['index_sha256'] == digest(inventory_path)


def test_stage_fails_when_a_required_source_notice_is_missing(tmp_path):
    root, build, distribution = fixture_tree(tmp_path, 'x86_64')
    (build / 'native-x86_64/p4a/build/other_builds/openssl/x86_64__ndk_target_21/openssl3/LICENSE.txt').unlink()
    with pytest.raises(ValueError, match='Android notice source is missing'):
        package_notices.stage(root, build, 'x86_64', distribution, tmp_path / 'app', digest)


def test_google_authorization_carries_kotlin_notice_without_voice(tmp_path):
    root, build, distribution = fixture_tree(tmp_path)
    path = Path('platforms/android/voice_notices/KOTLIN-LICENSE.txt')
    license_bytes = (Path(__file__).resolve().parents[2] / path).read_bytes()
    write(root / path, license_bytes)
    app = tmp_path / 'app'
    result = package_notices.stage(root, build, 'arm64-v8a', distribution, app, digest, google_authorization=True)
    target = 'android/kotlin-stdlib/LICENSE.txt'
    assert (app / 'third-party-notices' / target).read_bytes() == license_bytes
    assert {
        'path': target,
        'source': 'source/' + path.as_posix(),
        'sha256': package_notices.KOTLIN_LICENSE_SHA256,
    } in result['files']


def test_the_pdf_library_carries_its_licence_into_the_package(tmp_path):
    import importlib.metadata as metadata

    installed = metadata.distribution('pypdf')
    licences = [item for item in installed.files if item.name == 'LICENSE' and '.dist-info' in str(item)]
    assert len(licences) == 1
    root, build, distribution = fixture_tree(tmp_path)
    site = distribution / '_python_bundle__arm64-v8a/_python_bundle/site-packages'
    text = Path(installed.locate_file(licences[0])).read_bytes()
    write(site / str(licences[0]), text)
    app = tmp_path / 'app'
    result = package_notices.stage(root, build, 'arm64-v8a', distribution, app, digest)
    target = 'python/' + licences[0].as_posix()
    assert target in {row['path'] for row in result['files']}
    assert (app / 'third-party-notices' / target).read_bytes() == text
