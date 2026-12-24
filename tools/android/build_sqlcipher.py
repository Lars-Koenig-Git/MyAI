"""Cross-compile the pinned SQLCipher Python driver for an Android distribution."""

from pathlib import Path
import re
import subprocess
import tarfile


SOURCE_SHA256 = '368a77f1bc8f6a5b88a7b0774bcf681dc8127511948727a359223629efd9d634'
SOURCE_ROOT = 'sqlcipher3-0.6.5'
SOURCE_NAMES = (
    'blob',
    'cache',
    'connection',
    'cursor',
    'microprotocols',
    'module',
    'prepare_protocol',
    'row',
    'statement',
    'util',
)
SOURCE_FILES = tuple(f'src/{name}.{extension}' for name in SOURCE_NAMES for extension in ('c', 'h')) + (
    'vendor/sqlite3.c',
    'vendor/sqlite3.h',
)
FLAGS = (
    '-DMODULE_NAME="sqlcipher3.dbapi2"',
    '-DSQLITE_ENABLE_FTS3=1',
    '-DSQLITE_ENABLE_FTS3_PARENTHESIS=1',
    '-DSQLITE_ENABLE_FTS4=1',
    '-DSQLITE_ENABLE_FTS5=1',
    '-DSQLITE_ENABLE_JSON1=1',
    '-DSQLITE_ENABLE_LOAD_EXTENSION=1',
    '-DSQLITE_ENABLE_RTREE=1',
    '-DSQLITE_ENABLE_STAT4=1',
    '-DSQLITE_ENABLE_UPDATE_DELETE_LIMIT=1',
    '-DSQLITE_SOUNDEX=1',
    '-DSQLITE_USE_URI=1',
    '-DSQLITE_HAS_CODEC=1',
    '-DSQLITE_TEMP_STORE=2',
    '-DSQLITE_THREADSAFE=1',
    '-DSQLITE_EXTRA_INIT=sqlcipher_extra_init',
    '-DSQLITE_EXTRA_SHUTDOWN=sqlcipher_extra_shutdown',
    '-DHAVE_STDINT_H=1',
    '-DSQLITE_MAX_VARIABLE_NUMBER=250000',
    '-DSQLITE_DEFAULT_PAGE_SIZE=4096',
    '-DSQLITE_DEFAULT_CACHE_SIZE=-8000',
    '-Dinline=__inline',
)
ARCHES = {
    'arm64-v8a': ('aarch64-linux-android21', 'AArch64'),
    'x86_64': ('x86_64-linux-android21', 'Advanced Micro Devices X86-64'),
}
NEEDED = {'libpython3.13.so', 'libcrypto.so', 'libm.so', 'liblog.so', 'libdl.so', 'libc.so'}


def _regular(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected regular build input: {path}')
    return path


def _run(command, *, env, cwd):
    return subprocess.run(
        [str(part) for part in command],
        cwd=cwd,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=300,
    ).stdout


def build_driver(archive, work, arch, *, native_dist, other_builds, ndk_bin, sha):
    """Build and inspect one ABI; return its driver and public-input provenance.

    `work` must be a new, empty private directory. `native_dist` is the p4a
    distribution root; `other_builds` is its locally built p4a build directory.
    No APK or Android execution is performed here.
    """
    if arch not in ARCHES:
        raise ValueError(f'Unsupported Android ABI: {arch}')
    archive = _regular(archive).resolve()
    if sha(archive) != SOURCE_SHA256:
        raise ValueError('Android SQLCipher source archive does not match its pinned SHA-256.')
    work = Path(work).resolve()
    work.mkdir(mode=0o700)
    native_dist, other_builds, ndk_bin = map(lambda x: Path(x).resolve(), (native_dist, other_builds, ndk_bin))
    triple, machine = ARCHES[arch]
    compiler = _regular(ndk_bin / f'{triple}-clang')
    readelf = ndk_bin / 'llvm-readelf'
    _regular(readelf.resolve())
    clang = _regular((ndk_bin / 'clang').resolve())
    python_headers = (
        other_builds / 'python3' / f'{arch}__ndk_target_21' / 'python3/android-build/android-root/include/python3.13'
    )
    ssl_headers = other_builds / 'openssl' / f'{arch}__ndk_target_21' / 'openssl3/include'
    libs = native_dist / 'libs' / arch
    inputs = {
        'libpython3.13.so': _regular(libs / 'libpython3.13.so'),
        'libcrypto.so': _regular(libs / 'libcrypto.so'),
        'Python.h': _regular(python_headers / 'Python.h'),
        'pyconfig.h': _regular(python_headers / 'pyconfig.h'),
        'opensslv.h': _regular(ssl_headers / 'openssl/opensslv.h'),
    }
    source = work / SOURCE_ROOT
    source_hashes = {}
    with tarfile.open(archive, 'r:gz') as tar:
        members = tar.getmembers()
        for name in SOURCE_FILES:
            member_name = f'{SOURCE_ROOT}/{name}'
            matches = [item for item in members if item.name == member_name]
            if len(matches) != 1 or not matches[0].isfile():
                raise ValueError(f'Invalid SQLCipher archive member: {member_name}')
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(matches[0]) as stream, target.open('xb') as output:
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
            source_hashes[name] = sha(target)
    version_script = work / 'exports.map'
    version_script.write_text('{ global: PyInit__sqlite3; local: *; };\n', encoding='ascii')
    output = work / '_sqlite3.so'
    env = {
        'PATH': f'{ndk_bin}:/usr/bin:/bin',
        'TMPDIR': str(work),
        'LANG': 'C',
        'LC_ALL': 'C',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    command = [
        compiler,
        '-shared',
        '-fPIC',
        '-O2',
        f'-I{python_headers}',
        f'-I{ssl_headers}',
        f'-I{source / "src"}',
        f'-I{source / "vendor"}',
        *FLAGS,
        *(source / 'src' / f'{name}.c' for name in SOURCE_NAMES),
        source / 'vendor/sqlite3.c',
        f'-L{libs}',
        f'-Wl,--version-script={version_script}',
        '-Wl,--no-undefined',
        '-lpython3.13',
        '-lcrypto',
        '-lm',
        '-llog',
        '-o',
        output,
    ]
    _run(command, env=env, cwd=work)
    header = _run([readelf, '-h', output], env=env, cwd=work)
    dynamic = _run([readelf, '-d', output], env=env, cwd=work)
    symbols = _run([readelf, '--dyn-syms', '--wide', output], env=env, cwd=work)
    if not (
        re.search(r'Class:\s*ELF64\b', header)
        and re.search(r'Type:\s*DYN\b', header)
        and re.search(r'Machine:\s*' + re.escape(machine) + r'\s*$', header, re.M)
    ):
        raise ValueError('SQLCipher output has the wrong ELF type, class, or machine.')
    needed = re.findall(r'\(NEEDED\).*?\[(.*?)\]', dynamic)
    if set(needed) != NEEDED or len(needed) != len(NEEDED):
        raise ValueError(f'Unexpected SQLCipher dependencies: {needed}')
    exports = []
    for line in symbols.splitlines():
        fields = line.split()
        if (
            len(fields) >= 8
            and fields[4] in ('GLOBAL', 'WEAK')
            and fields[5] in ('DEFAULT', 'PROTECTED')
            and fields[6] != 'UND'
        ):
            exports.append(fields[7])
    if exports != ['PyInit__sqlite3']:
        raise ValueError(f'Unexpected SQLCipher exports: {exports}')
    return output, {
        'source_archive_sha256': SOURCE_SHA256,
        'source_sha256': source_hashes,
        'arch': arch,
        'android_api': 21,
        'elf_class': 'ELF64',
        'elf_type': 'DYN',
        'machine': machine,
        'needed': needed,
        'exports': exports,
        'driver_sha256': sha(output),
        'driver_bytes': output.stat().st_size,
        'input_sha256': {name: sha(path) for name, path in inputs.items()},
        'native_libraries': {name: sha(inputs[name]) for name in ('libpython3.13.so', 'libcrypto.so')},
        'compiler_sha256': sha(compiler),
        'clang_sha256': sha(clang),
        'readelf_sha256': sha(readelf),
        'version_script_sha256': sha(version_script),
        'flags': list(FLAGS),
        'scope': 'Static cross-compilation and ELF inspection only; no Android execution.',
    }
