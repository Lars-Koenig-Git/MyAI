#!/usr/bin/env python3
"""Extend the verified core cache with the pinned MyAI native dependencies.

No build by default. Original distributions and successful receipts are kept.
The new dist shares the existing architecture's build cache under its lock.
"""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import re
import runpy
import signal
import stat
import shutil
import subprocess
import sys
import tempfile

import run_core_build as core

RECIPES = core.ROOT / 'tools/android/corebuild/product_recipes'
SOURCES = core.ROOT / 'tools/android/product-recipe-inputs.json'
WHEELS = core.CORE / 'product-build-wheels/wheelhouse'
REVISION = 3  # numpy for local meaning search (r2: explicit libpython link for cryptography).
DIST = 'myai-product-probe-r3'
PINS = {'bcrypt': '5.0.0', 'cffi': '2.1.1', 'cryptography': '50.0.2', 'numpy': '2.5.4', 'pycparser': '3.12'}


def inventory(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Erwarteter realer Cache-/Distributionsordner fehlt')
    result = {}
    for p in [root, *sorted(root.rglob('*'))]:
        details = p.lstat()
        row = {'mode': stat.S_IMODE(details.st_mode)}
        if p.is_symlink():
            row.update(type='symlink', target=os.readlink(p))
        elif p.is_file():
            row.update(type='file', sha256=core._sha(p), bytes=details.st_size)
        elif p.is_dir():
            row.update(type='directory')
        else:
            raise ValueError('Unbekannter Dateityp im eigenen Cache')
        result[str(p.relative_to(root))] = row
    return result


def run_child(command, env, work, output, descriptors, on_start):
    """Keep cache locks in our child; clean its group before reaping on abort."""
    proc = None

    def terminate_signal(_number, _frame):
        raise KeyboardInterrupt('Build terminated')

    previous = signal.signal(signal.SIGTERM, terminate_signal)
    try:
        proc = subprocess.Popen(
            command,
            env=env,
            cwd=work,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            pass_fds=descriptors,
        )
        on_start(proc.pid)
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        return proc.wait()
    except BaseException:
        if proc is not None:
            # Do not reap the leader before addressing its group: an unreaped
            # leader reserves the PID/PGID even if it has already exited.
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass
            proc.wait()
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)


def reset_generated_helper(shared, work):
    """Recreate only p4a's verified generated pip venv on each product build.

    venv/ensurepip can overlay pip 25 on a cached pip 26 and leave both sets of
    files. Keep the real host interpreter and all target libraries intact.
    """
    helper = shared / 'p4a/build/venv'
    if not os.path.lexists(helper):
        return None
    core.provision._no_symlink_parents(helper)
    config = helper / 'pyvenv.cfg'
    expected_home = shared / 'p4a/build/other_builds/hostpython3/desktop/hostpython3/native-build/root/usr/local/bin'
    if (
        config.is_symlink()
        or not config.is_file()
        or ('home = ' + str(expected_home)) not in config.read_text().splitlines()
        or 'version = 3.13.4' not in config.read_text().splitlines()
    ):
        raise ValueError('Kein eindeutig erzeugtes p4a-Hilfsvenv; nicht entfernt')
    record = {
        'scope': 'Generated p4a pip helper only; original host interpreter, dist and product data retained.',
        'path': str(helper),
        'files': inventory(helper),
    }
    folder = work / 'helper-resets'
    if folder.is_symlink():
        raise ValueError('Ungültiger Hilfsvenv-Belegpfad')
    folder.mkdir(mode=0o700, exist_ok=True)
    proof = folder / (str(len(list(folder.glob('*.json'))) + 1) + '.json')
    with proof.open('x') as stream:
        json.dump(record, stream, indent=2)
    shutil.rmtree(helper)
    return {'proof': str(proof), 'sha256': core._sha(proof), 'removed': str(helper)}


def native(arch):
    if arch not in core.ARCH_TARGETS:
        raise ValueError('Unzulässige Architektur')
    return core.CORE / ('product-native-' + arch + '-r' + str(REVISION))


def args_for(arch):
    args = core._p4a_args(arch)
    lock = (core.ROOT / 'requirements-demo.lock').read_text()
    for name, version in PINS.items():
        if not re.search(r'^' + re.escape(name) + r'==' + re.escape(version) + r'(?:\s|$)', lock, re.M):
            raise ValueError('Produkt-Pin verändert: ' + name)
    args = [
        (
            '--dist-name=' + DIST
            if arg.startswith('--dist-name=')
            else arg + ',' + ','.join(n + '==' + v for n, v in PINS.items())
            if arg.startswith('--requirements=')
            else arg
        )
        for arg in args
    ]
    return args + ['--local-recipes=' + str(RECIPES), '--skip-prebuilt']


def checked_recipes():
    meta = json.loads(SOURCES.read_text())
    if meta['p4a']['commit'] != core.host.P4A_COMMIT or {p['name']: p['version'] for p in meta['packages']} != PINS:
        raise ValueError('Rezeptpins stimmen nicht mit Quellenbeleg überein')
    files = [p for p in RECIPES.rglob('*') if p.is_file() and '__pycache__' not in p.parts]
    if len(files) < 4 or any(p.is_symlink() for p in files):
        raise ValueError('Lokale Rezepte fehlen oder enthalten Symlinks')
    for row in meta['packages']:
        text = (core.ROOT / row['recipe']).read_text()
        if (
            repr(row['sdist_url']) not in text
            or repr(row['sdist_sha256']) not in text
            or not row['sdist_url'].startswith('https://files.pythonhosted.org/packages/')
        ):
            raise ValueError('Rezeptquelle stimmt nicht: ' + row['name'])
    return files


def checked_wheels():
    meta = json.loads(core.BUILD_WHEEL_PINS.read_text(encoding='utf-8'))['product']
    rows = meta['files']
    if not isinstance(rows, dict) or not rows:
        raise ValueError('Host-Wheelmanifest fehlt')
    expected = set(rows)
    actual = {p.name for p in WHEELS.iterdir()}
    if expected != actual:
        raise ValueError('Host-Wheelbestand verändert')
    for name, digest in rows.items():
        p = WHEELS / name
        if Path(name).name != name or not name.endswith('.whl') or p.is_symlink() or core._sha(p) != digest:
            raise ValueError('Host-Wheel stimmt nicht: ' + name)
    return meta


def child(arch):
    if os.environ.get('MYAI_PRODUCT_BUILD_CHILD') != '1':
        raise ValueError('Interner Build ohne Autorität')
    cpus = sorted(os.sched_getaffinity(0))[: core.CPU_LIMIT]
    os.sched_setaffinity(0, set(cpus))
    multiprocessing.cpu_count = lambda: core.CPU_LIMIT
    sys.addaudithook(core._audit_exec)
    import pythonforandroid.build as p4a_build
    from pythonforandroid.recipe import Recipe

    p4a_build.get_available_apis = core._local_sdk_apis
    wheelhouse, _ = core._android_recipe_wheels()
    core._adapt_android_factory(Recipe, wheelhouse)
    sys.argv = ['pythonforandroid.toolchain', *args_for(arch)]
    runpy.run_module('pythonforandroid.toolchain', run_name='__main__')


def build(arch, sysroot, retry_failed=False):
    sys.path.insert(0, str(core.ROOT / 'tools/android'))
    from product_distribution import make_product_manifest

    work, shared = native(arch), core._native_for(arch)
    core._check_paths(shared)
    rust, env = core._check_host(sysroot, work, core.ARCH_TARGETS[arch])
    sources = core._check_sources()
    toolchain = core._verified_inputs()
    recipe_files = checked_recipes()
    wheels = checked_wheels()
    core._native_dir(work)
    shared_fd = os.open(shared / '.lock', os.O_RDWR | os.O_NOFOLLOW)
    own_fd = None
    try:
        own_fd = os.open(work / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(shared_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(own_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = core._archive_failed_attempt(work) if retry_failed else None
        receipt, log = work / 'build-receipt.json', work / 'build.log'
        manifest = work / 'dist-manifest.json'
        if any(os.path.lexists(path) for path in (receipt, log, manifest)):
            raise ValueError('Kein Überschreiben bestehender Buildbelege')
        helper_reset = reset_generated_helper(shared, work)
        guard = core._job_guard(work, rust, core.ARCH_TARGETS[arch], env)
        env.update(MYAI_PRODUCT_BUILD_CHILD='1', PIP_NO_INDEX='1', PIP_FIND_LINKS=str(WHEELS))
        # Only the original pydantic-core source override is inherited from the
        # known minimal environment; ambient URL/P4A overrides never enter it.
        wheelhouse, wheelrows = core._android_recipe_wheels()
        snapshot = core._snapshot_sources(work, wheelhouse, wheelrows, guard)
        manifest_code = core.ROOT / 'tools/android'
        extra = [
            Path(__file__).resolve(),
            SOURCES,
            core.BUILD_WHEEL_PINS,
            manifest_code / 'product_distribution.py',
            manifest_code / 'p4a_distribution.py',
            *recipe_files,
            *WHEELS.iterdir(),
        ]
        archive = work / 'product-inputs'
        if archive.is_symlink():
            raise ValueError('Ungültiger Produktquellenpfad')
        archive.mkdir(mode=0o700, exist_ok=True)
        for p in extra:
            if p.is_symlink() or not p.is_file():
                raise ValueError('Ungültiger Produkteingang')
            content = p.read_bytes()
            digest = core._sha(p)
            dest = archive / digest
            if dest.is_symlink():
                raise ValueError('Ungültiges Produktquellenarchiv')
            if not dest.exists():
                with dest.open('xb') as stream:
                    stream.write(content)
            snapshot[str(p)] = {'sha256': digest, 'archived': str(dest)}
        # Bind the actually reused generated inputs too. This is a cache
        # inventory, not a claim that those files are fresh publisher sources.
        cache = shared / 'p4a'
        cached = inventory(cache)
        cache_manifest = archive / ('cache-before-' + str(len(list(archive.glob('cache-before-*.json'))) + 1) + '.json')
        with cache_manifest.open('x') as output:
            json.dump(cached, output, indent=2)
        old_dist = shared / 'p4a/dists/myai-core-probe'
        old_dist_hashes = inventory(old_dist)
        command = [str(core.PYTHON), str(Path(__file__).resolve()), '--child', '--arch', arch]
        data = {
            'status': 'starting',
            'started_utc': datetime.now(timezone.utc).isoformat(),
            'arch': arch,
            'build_revision': REVISION,
            'command': command,
            'p4a_args': args_for(arch),
            'rust_sysroot': str(rust),
            'input_snapshot': snapshot,
            'python_core': '3.13.4',
            'pydantic_core': '2.50.4',
            'pydantic': '2.14.3',
            'product_native_pins': PINS,
            'p4a_sources': sources,
            'toolchain': toolchain,
            'host_wheels': wheels,
            'previous_attempt': previous,
            'generated_helper_reset': helper_reset,
            'reused_cache_manifest': str(cache_manifest),
            'reused_cache_manifest_sha256': core._sha(cache_manifest),
            'original_core_dist_before': old_dist_hashes,
            'scope': 'Native MyAI dependency build only; no product APK or Android runtime claim.',
            'limitations': [
                'Rust crates and source recipes may download public sources.',
                'PEP517 host wheel resolution is restricted to the checked wheelhouse.',
                'SIGTERM and Python exceptions clean our process group; forced parent SIGKILL can leave the lock-holding child and requires inspection before retry.',
                'No SDKmanager/ADB/license acceptance; Python exec guard is not an OS sandbox.',
            ],
        }
        receipt.write_text(json.dumps(data, indent=2) + '\n')
        with log.open('x') as output:

            def on_start(pid):
                data.update(status='running', pid=pid)
                receipt.write_text(json.dumps(data, indent=2) + '\n')

            try:
                code = run_child(command, env, work, output, (shared_fd, own_fd), on_start)
            except BaseException:
                data.update(
                    status='failed',
                    exit_code=130,
                    interrupted=True,
                    finished_utc=datetime.now(timezone.utc).isoformat(),
                )
                receipt.write_text(json.dumps(data, indent=2) + '\n')
                raise
        drift = core._source_drift(snapshot)
        after_dist = inventory(old_dist)
        if after_dist != old_dist_hashes:
            drift.append('original myai-core-probe distribution changed')
        data.update(
            status='succeeded' if code == 0 and not drift else 'failed',
            exit_code=code or int(bool(drift)),
            source_drift=drift,
            finished_utc=datetime.now(timezone.utc).isoformat(),
        )
        receipt_bytes = (json.dumps(data, indent=2) + '\n').encode('utf-8')
        if data['exit_code'] == 0:
            try:
                payload = make_product_manifest(
                    shared / 'p4a/dists' / DIST, arch, receipt_bytes, native_pins=PINS, dist_name=DIST, sdk=core.SDK
                )
                # A successful receipt is required to consume this manifest. Keep
                # the pre-completion receipt until the manifest is fully written.
                with tempfile.NamedTemporaryFile(mode='w', dir=work, encoding='utf-8') as output:
                    json.dump(payload, output, indent=2)
                    output.write('\n')
                    output.flush()
                    os.fsync(output.fileno())
                    os.link(output.name, manifest, follow_symlinks=False)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                data.update(status='failed', exit_code=1, distribution_validation_error=str(error))
                receipt_bytes = (json.dumps(data, indent=2) + '\n').encode('utf-8')
        receipt.write_bytes(receipt_bytes)
        return data['exit_code']
    finally:
        if own_fd is not None:
            os.close(own_fd)
        os.close(shared_fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--arch', choices=tuple(core.ARCH_TARGETS), default='x86_64')
    p.add_argument('--rust-sysroot', type=Path)
    p.add_argument('--build', action='store_true')
    p.add_argument('--retry-failed', action='store_true')
    p.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.child:
        child(a.arch)
        return 0
    if not a.build:
        checked_recipes()
        print(json.dumps({'status': 'plan_only', 'p4a_args': args_for(a.arch), 'no_build_started': True}, indent=2))
        return 0
    if not a.rust_sysroot:
        p.error('--build requires --rust-sysroot')
    return build(a.arch, a.rust_sysroot, a.retry_failed)


if __name__ == '__main__':
    raise SystemExit(main())
