"""Stage the actual third-party notice files available to an Android build."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

SQLCIPHER_LICENSE_SHA256 = '2a2826f6acf46fa650730cf42cbb22a642be33a7ef119c9c4f4bf6daf3bef48e'
KOTLIN_LICENSE_SHA256 = 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'


def _regular(path: Path) -> Path:
    if path.is_symlink() or not path.is_file():
        raise ValueError('Android notice source is missing, linked, or not a file: ' + str(path))
    return path


def _android_build_licenses(build_root: Path, arch: str) -> dict[str, Path]:
    if arch not in ('arm64-v8a', 'x86_64'):
        raise ValueError('Unsupported Android notice architecture: ' + arch)
    native = build_root / ('native-x86_64' if arch == 'x86_64' else 'native')
    target = arch + '__ndk_target_21'
    return {
        'android/cpython/LICENSE.txt': native
        / 'p4a/build/other_builds/python3'
        / target
        / 'python3/android-build/android-root/lib/python3.13/LICENSE.txt',
        'android/openssl/LICENSE.txt': native / 'p4a/build/other_builds/openssl' / target / 'openssl3/LICENSE.txt',
        'android/sqlite/LICENSE.md': native / 'p4a/build/other_builds/sqlite3' / target / 'sqlite3/LICENSE.md',
    }


def stage(
    root: Path,
    build_root: Path,
    arch: str,
    distribution: Path,
    app: Path,
    sha,
    *,
    google_authorization: bool = False,
    local_llama: bool = False,
    memory: bool = False,
) -> dict:
    """Copy license/notice files present in this exact build into the APK payload.

    Entries deliberately carry source paths and hashes, not inferred license
    identifiers. Missing mandatory toolchain/project notices stop packaging;
    SQLCipher and other Python package notices are included when their actual
    build distribution contains them.
    """
    root = Path(root)
    build_root = Path(build_root)
    distribution = Path(distribution)
    app = Path(app)
    sources: dict[str, Path] = {
        'myai/LICENSE': root / 'LICENSE',
        'myai/NOTICE.md': root / 'NOTICE.md',
        'myai/ODYSSEUS-ACKNOWLEDGMENTS.md': root / 'licenses/ACKNOWLEDGMENTS.md',
        'build/python-for-android/LICENSE': root / 'tools/android/licenses/PYTHON-FOR-ANDROID-LICENSE',
        'build/cffi/LICENSE': root / 'tools/android/licenses/CFFI-LICENSE',
    }
    sources.update(_android_build_licenses(build_root, arch))
    if local_llama:
        sources['android/llama.cpp/LICENSE'] = root / 'platforms/android/local_llama/LLAMA-LICENSE.txt'
    if memory:
        # The meaning-search bridge loads its own libonnxruntime.so (same pinned 1.23.2 build).
        for name in ('ONNXRUNTIME-LICENSE.txt', 'ONNXRUNTIME-ThirdPartyNotices.txt'):
            sources['android/onnxruntime/' + name] = root / 'platforms/android/voice_notices' / name
        sources['android/embeddinggemma-2/README.md'] = root / 'runtime-assets/memory/model/README.md'
    if google_authorization:
        kotlin_license = _regular(root / 'platforms/android/voice_notices/KOTLIN-LICENSE.txt')
        if sha(kotlin_license) != KOTLIN_LICENSE_SHA256:
            raise ValueError('Pinned Kotlin stdlib license text differs')
        sources['android/kotlin-stdlib/LICENSE.txt'] = kotlin_license

    site = distribution / ('_python_bundle__' + arch) / '_python_bundle/site-packages'
    if site.is_dir() and not site.is_symlink():
        sqlcipher = site / 'sqlcipher3'
        if sqlcipher.exists():
            sources['python/sqlcipher3/LICENSE'] = _regular(sqlcipher / 'LICENSE')
            license_path = _regular(root / 'tools/android/licenses/SQLCIPHER-COMMUNITY-LICENSE.md')
            if sha(license_path) != SQLCIPHER_LICENSE_SHA256:
                raise ValueError('Pinned SQLCipher Community license text differs')
            sources['android/sqlcipher/LICENSE.md'] = license_path
        for candidate in sorted(site.rglob('*')):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            leaf = candidate.name.lower()
            if leaf.startswith(('license', 'copying', 'notice')) and candidate.suffix not in {'.py', '.pyc', '.so'}:
                relative = candidate.relative_to(site).as_posix()
                sources['python/' + relative] = candidate

    out = app / 'third-party-notices'
    out.mkdir(parents=True, exist_ok=True)
    rows = []

    def source_reference(path: Path) -> str:
        for label, base in (('source/', root), ('build/', build_root), ('distribution/', distribution)):
            try:
                return label + path.relative_to(base).as_posix()
            except ValueError:
                pass
        raise ValueError('Android notice source is outside the declared inputs: ' + str(path))

    for name, source in sorted(sources.items()):
        source = _regular(source)
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            raise ValueError('Android notice target already exists: ' + str(target))
        before = sha(source)
        shutil.copyfile(source, target)
        after = sha(target)
        if before != after:
            raise ValueError('Android notice changed while staging: ' + str(source))
        rows.append({'path': name, 'source': source_reference(source), 'sha256': before})

    index = {'format': 'myai-android-notice-inventory-v1', 'arch': arch, 'files': rows}
    index_path = out / 'SOURCES.json'
    with index_path.open('x', encoding='utf-8') as stream:
        json.dump(index, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    return {'files': rows, 'index_sha256': sha(index_path)}
