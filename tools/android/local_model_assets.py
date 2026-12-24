"""Bind the audited offline llama.cpp builds to the optional APK feature."""

from pathlib import Path
import shutil


SOURCE_COMMIT = 'a9d27ac693ff0a1d3cba449c912c2b891904a4c7'  # llama.cpp b11556 (Ternary Bonsai)
SOURCE_ARCHIVE = '42472f55e3c83977e2475a47f3609ac6f25953f7883811ed7496fcdcdf49da9a'
LIBRARIES = {
    'x86_64': '91d03caa61d67bda5ab822ee47c4f8ca982acbbcb4ab3a8f3c8f476c77c35cc4',
    'arm64-v8a': '07001c1e2f2dde0b390be789f8d599af9e6fc2b51544bb5501f26a8719cdcb10',
}
RECIPE_FILES = {
    'CMakeLists.txt': '08a0d343e75ce5577c3f94d939923951038643594dd13cca669731abcb12cbdb',
    'build.sh': 'fdf133e2c086cc0e73d92fed291f9688848724977261920b479a4d05a6a3b5c3',
    'llama_bridge.cpp': '112bd1e191f91c8ccc4639d354d28228b9e96c850fd2e5a349e379d67ca84486',
    'LLAMA-LICENSE.txt': '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d',
}


def stage(root, arch, library, distribution, app, sha):
    library = Path(library)
    if library.is_symlink() or not library.is_file() or arch not in LIBRARIES or sha(library) != LIBRARIES[arch]:
        raise ValueError('Android local model library differs from the pinned build for ' + arch)
    recipe = root / 'platforms/android/local_llama'
    for name, digest in RECIPE_FILES.items():
        path = recipe / name
        if path.is_symlink() or not path.is_file() or sha(path) != digest:
            raise ValueError('Pinned local model build recipe changed: ' + name)
    target = distribution / 'libs' / arch / 'libmyai_llama.so'
    if target.is_symlink() or target.exists():
        raise ValueError('Unexpected compiled local model library in the staged Android distribution')
    shutil.copyfile(library, target)
    if sha(target) != LIBRARIES[arch]:
        raise ValueError('Android local model library changed while staging')
    (app / 'android_local_llama').write_bytes(b'1')
    return {
        'source_commit': SOURCE_COMMIT,
        'archive_sha256': SOURCE_ARCHIVE,
        'recipe_inputs': RECIPE_FILES,
        'library_sha256': LIBRARIES[arch],
        'weights_packaged': False,
    }
