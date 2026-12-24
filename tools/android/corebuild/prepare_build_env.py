#!/usr/bin/env python3
"""Plan and optionally prepare an isolated, unbuilt p4a host environment.

This program performs no downloads, native builds, package installs, SDK license
acceptance or rustup mutation. The caller must separately resolve and verify
all build artifacts and licenses before starting any future build.
"""

from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE = ROOT / '.work/android/core-build/host-env'
P4A_COMMIT = '58d21141f17c889bf8585f5665921d72028f8831'
P4A_SDIST_SHA256 = '64df210c491c29a70a13803821f98cf774dcc24aa082f85f19852f13f277431a'
RUST_TARGET = 'aarch64-linux-android'
RUST_TARGETS = (RUST_TARGET, 'x86_64-linux-android')
ABI_BY_RUST_TARGET = {RUST_TARGET: 'arm64-v8a', 'x86_64-linux-android': 'x86_64'}
GNU = {
    'm4': (
        '1.4.21',
        'f25c6ab51548a73a75558742fb031e0625d6485fe5f9155949d6486a2408ab66',
        'https://lists.gnu.org/archive/html/info-gnu/2026-02/msg00004.html',
    ),
    'autoconf': (
        '2.72',
        'ba885c1319578d6c94d46e9b0dceb4014caafe2490e437a0dbca3f270a223f5a',
        'https://lists.gnu.org/archive/html/autotools-announce/2023-12/msg00003.html',
    ),
    'automake': (
        '1.17',
        '8920c1fc411e13b90bf704ef9db6f29d540e76d232cb3b2c9f4dc4cc599bd990',
        'https://lists.gnu.org/archive/html/autotools-announce/2024-07/msg00000.html',
    ),
    'libtool': (
        '2.5.4',
        'f81f5860666b0bc7d84baddefa60d1cb9fa6fceb2398cc3baca6afaa60266675',
        'https://lists.gnu.org/archive/html/info-gnu/2024-11/msg00002.html',
    ),
}


def target_present(sysroot: Path, target: str = RUST_TARGET) -> bool:
    if target not in RUST_TARGETS:
        raise ValueError('Unzulässiges Rust-Target')
    path = sysroot / 'lib/rustlib' / target / 'lib'
    return path.is_dir() and any(path.glob('libstd-*.rlib'))


def isolated_env(cache: Path, sysroot: Path) -> dict[str, str]:
    """Construct an allowlist; do not propagate HOME, credentials or proxy vars."""
    cache = cache.resolve()
    sysroot = sysroot.resolve()
    work = cache / 'host-python'
    return {
        'PATH': os.pathsep.join(
            map(
                str,
                [work / 'bin', work / 'venv/bin', cache / 'host/bin', sysroot / 'bin', Path('/usr/bin'), Path('/bin')],
            )
        ),
        'RUSTC': str(sysroot / 'bin/rustc'),
        'CARGO': str(sysroot / 'bin/cargo'),
        'CARGO_HOME': str(work / 'cargo'),
        'GRADLE_USER_HOME': str(work / 'gradle'),
        'ANDROID_SDK_HOME': str(work / 'android-config'),
        'ANDROID_USER_HOME': str(work / 'android-user'),
        'XDG_CACHE_HOME': str(work / 'xdg-cache'),
        'XDG_CONFIG_HOME': str(work / 'xdg-config'),
        'PIP_CACHE_DIR': str(work / 'pip-cache'),
        'PIP_CONFIG_FILE': os.devnull,
        'PIP_NO_INPUT': '1',
        'PIP_KEYRING_PROVIDER': 'disabled',
        'NETRC': os.devnull,
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_TERMINAL_PROMPT': '0',
        'PYTHONNOUSERSITE': '1',
        'LANG': 'C.UTF-8',
    }


def rustup_wrapper(sysroot: Path, target: str = RUST_TARGET) -> str:
    if target not in RUST_TARGETS:
        raise ValueError('Unzulässiges Rust-Target')
    target_dir = sysroot.resolve() / 'lib/rustlib' / target / 'lib'
    return (
        '#!/bin/sh\nset -eu\n'
        'if [ "$#" -eq 3 ] && [ "$1" = target ] && [ "$2" = add ] && '
        f'[ "$3" = {shlex.quote(target)} ]; then\n'
        f'  for f in {shlex.quote(str(target_dir))}/libstd-*.rlib; do\n'
        '    if [ -f "$f" ]; then printf "%s\\n" "Target already present; no rustup mutation performed."; exit 0; fi\n'
        '  done\nfi\nprintf "%s\\n" "Refusing rustup: target not verified or unsupported operation." >&2\nexit 1\n'
    )


def plan(cache: Path, python: Path, sysroot: Path, *, target: str = RUST_TARGET) -> dict:
    cache, python, sysroot = cache.resolve(), python.resolve(), sysroot.resolve()
    abi = ABI_BY_RUST_TARGET[target]
    gnu = []
    for name, (version, digest, source) in GNU.items():
        filename = f'{name}-{version}.tar.xz'
        gnu.append(
            {
                'name': name,
                'version': version,
                'url': f'https://ftp.gnu.org/gnu/{name}/{filename}',
                'sha256': digest,
                'source': source,
                'license': 'GPL-3.0-or-later; verify individual archive license and exceptions',
                'destination': str(cache.parent / 'host-tools/archives' / filename),
            }
        )
    return {
        'status': 'preparation_only_not_built',
        'cache': str(cache),
        'python': str(python),
        'rust_sysroot': str(sysroot),
        'rust_target': target,
        'rust_target_std_present': target_present(sysroot, target),
        'p4a': {
            'commit': P4A_COMMIT,
            'release': '2026.5.9',
            'sdist_sha256': P4A_SDIST_SHA256,
            'sdist_url': 'https://files.pythonhosted.org/packages/49/c8/8774f981bc3f8e1aaedc611534c30ad1a66debdef6da371d0f624efa7a6a/python_for_android-2026.5.9.tar.gz',
            'license': 'MIT',
            'source': 'https://pypi.org/pypi/python-for-android/2026.5.9/json',
        },
        'target': {
            'abi': abi,
            'python': '3.13.4',
            'hostpython': '3.13.4',
            'sqlite3': 'p4a pinned recipe default',
            'pydantic_core': '2.50.4',
            'pydantic': '2.14.3',
        },
        'gnu_sources': gnu,
        'gnu_order': ['m4', 'autoconf', 'automake', 'libtool'],
        'environment': isolated_env(cache, sysroot),
        'host_requirements': [
            'appdirs',
            'colorama>=0.3.3',
            'jinja2',
            'sh>=2,<3',
            'meson',
            'ninja',
            'build',
            'toml',
            'packaging',
            'setuptools',
            'wheel~=0.43.0',
        ],
        'additional_constraints': [
            'pydantic-core 2.50.4 build-system requires maturin>=1.16.0,<2',
            'Cython and all transitive host dependencies require compatible pins, hashes and licenses before installation.',
            'p4a sdist hash and recipe commit are separately identified; byte identity of the whole source trees is not asserted.',
            'The bundled p4a recipe invokes rustup target add; the project-local guard only accepts that exact already-installed target.',
            'The wrapper checks target standard-library presence, not that an Android cross-build works.',
            'SDK/NDK, API, license grants, Rust crate dependencies and Python 3.13 patch behavior remain to be checked.',
            'Unset HOME is intentional; tools that fall back to account home must be audited before execution.',
            'GNU checksums are publisher release metadata; archive signatures and licenses have not been verified locally.',
        ],
        'candidate_only': [
            'p4a',
            'create',
            '--dist_name=myai-core-probe',
            '--bootstrap=service_only',
            '--requirements=python3==3.13.4,hostpython3==3.13.4,sqlite3,pydantic-core==2.50.4,pydantic==2.14.3',
            '--arch=' + abi,
            '--ndk-api=21',
            '--android-api=35',
            '--storage-dir=' + str(cache / 'p4a-build'),
        ],
        'no_downloads': True,
        'no_build_started': True,
        'source_docs': [
            'https://python-for-android.readthedocs.io/en/v2026.05.09/quickstart.html',
            'https://raw.githubusercontent.com/kivy/python-for-android/' + P4A_COMMIT + '/setup.py',
            'https://raw.githubusercontent.com/kivy/python-for-android/' + P4A_COMMIT + '/pythonforandroid/recipe.py',
            'https://pypi.org/pypi/pydantic-core/2.50.4/json',
        ],
    }


def _validated_cache(cache: Path) -> Path:
    """Reject outside paths and symlink components before any mutation."""
    cache = Path(cache)
    if '..' in cache.parts:
        raise ValueError('Parent traversal is not allowed')
    absolute = Path(os.path.abspath(cache))
    allowed = Path(os.path.abspath(DEFAULT_CACHE))
    if absolute != allowed:
        raise ValueError('Only the dedicated project host-env cache is allowed')
    for component in (*reversed(absolute.parents), absolute):
        if component.is_symlink():
            raise ValueError('Symlink component in cache path')
    return absolute


def prepare(cache: Path, python: Path, sysroot: Path, *, target: str = RUST_TARGET):
    """Create only a new venv/cache and scoped rustup guard; never overwrite."""
    cache = _validated_cache(cache)
    work = cache / 'host-python'
    if work.is_symlink() or work.exists():
        raise ValueError('Host Python workspace already exists; no overwrite')
    if not python.is_file() or not target_present(sysroot, target):
        raise ValueError('Python or installed Rust target unavailable')
    check = subprocess.run(
        [str(python), '-c', 'import sys; print(".".join(map(str,sys.version_info[:3])))'],
        capture_output=True,
        text=True,
        check=True,
        env={'PATH': '/usr/bin:/bin'},
    )
    if check.stdout.strip() != '3.13.4':
        raise ValueError('Exact Python 3.13.4 required')
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    work.mkdir(mode=0o700)
    for part in (
        'bin',
        'cargo',
        'gradle',
        'android-config',
        'android-user',
        'xdg-cache',
        'xdg-config',
        'xdg-data',
        'xdg-state',
        'pip-cache',
        'tmp',
    ):
        (work / part).mkdir(mode=0o700)
    wrapper = work / 'bin/rustup'
    wrapper.write_text(rustup_wrapper(sysroot, target), encoding='utf-8')
    wrapper.chmod(0o700)
    try:
        subprocess.run([str(python), '-m', 'venv', str(work / 'venv')], check=True, env=isolated_env(cache, sysroot))
    except Exception as exc:
        raise RuntimeError(
            f'Host setup incomplete at {work}; inspect and remove only this owned workspace before retry'
        ) from exc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cache', type=Path, default=DEFAULT_CACHE)
    parser.add_argument('--python', type=Path, required=True)
    parser.add_argument('--rust-sysroot', type=Path, required=True)
    parser.add_argument('--rust-target', choices=RUST_TARGETS, default=RUST_TARGET)
    parser.add_argument(
        '--prepare', action='store_true', help='create a new isolated cache and venv; no downloads/build'
    )
    args = parser.parse_args()
    if args.prepare:
        prepare(args.cache, args.python, args.rust_sysroot, target=args.rust_target)
    print(
        json.dumps(
            plan(args.cache, args.python, args.rust_sysroot, target=args.rust_target), ensure_ascii=False, indent=2
        )
    )


if __name__ == '__main__':
    main()
