#!/usr/bin/env python3
"""Isolated minimal p4a probe; --plan is default, --build explicitly starts it.

This is a disposable build experiment, not MyAI app code or an Android runtime
acceptance test. No SDK license acceptance, SDK manager or ADB is performed.
"""

import argparse
import fcntl
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

import prepare_build_env as host
import provision_toolchain as provision

ROOT = Path(__file__).resolve().parents[3]
CORE = ROOT / '.work/android/core-build'
HOST = CORE / 'host-env'
TOOLCHAIN = CORE / 'toolchain'
SDK = CORE / 'sdk'
NATIVE = CORE / 'native'
PYTHON = HOST / 'host-python/venv/bin/python'
PACKAGING_PINS = None
BUILD_WHEEL_PINS = ROOT / 'tools/android/build-wheel-inputs.json'
MARKER = '.myai-p4a-core-probe-v1.json'
CPU_LIMIT = 4
ARCH_TARGETS = {'arm64-v8a': 'aarch64-linux-android', 'x86_64': 'x86_64-linux-android'}
PRODUCT_PINS = {
    'pydantic-core': ('pydantic_core', '2.50.4'),
    'pydantic': ('pydantic', '2.14.3'),
    'annotated-types': ('annotated-types', '0.8.0'),
    'typing-extensions': ('typing_extensions', '4.16.0'),
    'typing-inspection': ('typing-inspection', '0.4.5'),
    'six': ('six', '1.17.0'),
}
SDK_MAP = {
    'platforms/android-35': 'platforms-android-35/android-35',
    'build-tools/35.0.0': 'build-tools-35.0.0/android-15',
    'cmdline-tools/latest': 'cmdline-tools-19.0/cmdline-tools',
    'ndk/28.2.13676358': 'ndk-28.2.13676358/android-ndk-r28c',
}
SOURCE_MAP = {
    'recipe_framework': 'recipe.py',
    'recipe:python3': 'recipes/python3/__init__.py',
    'recipe:hostpython3': 'recipes/hostpython3/__init__.py',
    'recipe:pydantic-core': 'recipes/pydantic-core/__init__.py',
}
BUILD_PY_SHA256 = 'f6ce64e8df7f6f1e332cd8592ce2e0dd53afdb9db2821a90453fea3c98f4e5a8'


def configure_packaging(cache, pins):
    """Select the already prepared cache in an offline package process."""
    global CORE, HOST, TOOLCHAIN, SDK, NATIVE, PYTHON, PACKAGING_PINS
    cache = Path(cache).absolute()
    provision._no_symlink_parents(cache)
    CORE = cache
    HOST = CORE / 'host-env'
    TOOLCHAIN = CORE / 'toolchain'
    SDK = CORE / 'sdk'
    NATIVE = CORE / 'native'
    PYTHON = HOST / 'host-python/venv/bin/python'
    PACKAGING_PINS = pins


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _native_for(arch):
    if arch not in ARCH_TARGETS:
        raise ValueError('Unzulässige Architektur')
    return NATIVE if arch == 'arm64-v8a' else CORE / 'native-x86_64'


def _check_paths(native=None):
    for path in (CORE, HOST, TOOLCHAIN, SDK, native or NATIVE):
        provision._no_symlink_parents(path)
    if not CORE.is_dir() or not HOST.is_dir() or not TOOLCHAIN.is_dir():
        raise ValueError('Projektgebundener Toolchain-Cache fehlt')


def _verified_inputs():
    plan = provision.load_plan(PACKAGING_PINS or provision.BUILD_PINS)
    marker = json.loads((TOOLCHAIN / provision.MARKER).read_text(encoding='utf-8'))
    if marker != {'format': 'myai-android-toolchain-v1', 'pin_sha256': provision._pin_digest()}:
        raise ValueError('Toolchainmarker stimmt nicht')
    result = {}
    for key, item in plan.items():
        name = item['url'].removeprefix(provision.BASE)
        archive = TOOLCHAIN / 'archives' / name
        tree = TOOLCHAIN / 'extracted' / key.replace(';', '-')
        if archive.is_symlink() or tree.is_symlink():
            raise ValueError('Ungültiges Toolchainziel')
        sha = provision._hash_file(archive, item['bytes'], item['sha1_publisher'])
        verified = sha and provision._verify_extraction(tree, sha, archive)
        if sha and not verified and key == 'ndk;28.2.13676358':
            tools_dir = str(ROOT / 'tools/android')
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            from sdk_metadata import clean_ndk_python_bytecode

            clean_ndk_python_bytecode(tree)
            verified = provision._verify_extraction(tree, sha, archive)
        if not verified:
            raise ValueError('Toolchainarchiv oder Extraktion ist nicht verifiziert: ' + key)
        result[key] = {'sha256': sha, 'bytes': item['bytes'], 'publisher_sha1': item['sha1_publisher']}
    return result


def _check_sources():
    meta = json.loads((PACKAGING_PINS or provision.BUILD_PINS).read_text(encoding='utf-8'))['p4a']
    if meta['pin']['commit'] != host.P4A_COMMIT:
        raise ValueError('p4a-Quellpin stimmt nicht')
    site = HOST / 'host-python/venv/lib/python3.13/site-packages/pythonforandroid'
    sources = {}
    for name, relative in SOURCE_MAP.items():
        filename = site / relative
        digest = _sha(filename)
        if digest != meta['sources'][name]['sha256']:
            raise ValueError('Installierte p4a-Quelle stimmt nicht: ' + relative)
        sources[relative] = digest
    build_hash = _sha(site / 'build.py')
    if build_hash != BUILD_PY_SHA256:
        raise ValueError('Installiertes p4a build.py stimmt nicht mit Git-Pin überein')
    sources['build.py'] = build_hash
    return sources


def _check_host(sysroot, native=None, target=host.RUST_TARGET):
    native = native or NATIVE
    sysroot = Path(sysroot).resolve(strict=True)
    if not host.target_present(sysroot, target) or not all(
        (sysroot / 'bin' / name).is_file() for name in ('cargo', 'rustc')
    ):
        raise ValueError('Explizites Rust-Sysroot oder Android-Target fehlt')
    if not PYTHON.is_file():
        raise ValueError('Isoliertes Host-Python fehlt')
    env = host.isolated_env(HOST, sysroot)
    env.update(
        {
            'XDG_DATA_HOME': str(HOST / 'host-python/xdg-data'),
            'XDG_STATE_HOME': str(HOST / 'host-python/xdg-state'),
            'TMPDIR': str(HOST / 'host-python/tmp'),
            'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHONPYCACHEPREFIX': str(native / 'python-cache'),
            'ANDROID_SDK_ROOT': str(SDK),
            'ANDROID_HOME': str(SDK),
            'CMAKE_BUILD_PARALLEL_LEVEL': '4',
            'CARGO_BUILD_JOBS': '4',
            'MAKEFLAGS': '-j4',
            'MAX_JOBS': '4',
        }
    )
    # The GitHub tag referenced by the generic recipe is not available for
    # this published version. Use its exact PyPI source distribution through
    # p4a's existing URL override and built-in SHA-256 verification instead.
    metadata_file = PACKAGING_PINS or provision.BUILD_PINS
    metadata = json.loads(metadata_file.read_text(encoding='utf-8'))
    package = metadata['source_pins']['package_metadata']['pydantic_core_pypi']
    if package['version'] != PRODUCT_PINS['pydantic-core'][1] or len(package['source_distributions']) != 1:
        raise ValueError('Pydantic-Core-Quellpin stimmt nicht')
    source = package['source_distributions'][0]
    if not source['url'].startswith('https://files.pythonhosted.org/packages/') or not re.fullmatch(
        r'[0-9a-f]{64}', source['sha256_publisher']
    ):
        raise ValueError('Pydantic-Core-Quelladresse oder Hash ungültig')
    env['URL_pydantic-core'] = source['url'] + '#sha256=' + source['sha256_publisher']
    for name in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'TMPDIR'):
        p = Path(env[name])
        provision._no_symlink_parents(p)
        if not p.is_dir():
            raise ValueError(name + ' fehlt')
    for name in ('autoconf', 'automake', 'autoreconf', 'libtool', 'libtoolize', 'm4'):
        if not (HOST / 'host/bin' / name).is_file():
            raise ValueError('Hostwerkzeug fehlt: ' + name)
    proc = subprocess.run([str(PYTHON), '--version'], env=env, text=True, capture_output=True, timeout=15)
    if proc.returncode or proc.stdout.strip() != 'Python 3.13.4':
        raise ValueError('Host-Python muss exakt 3.13.4 sein')
    return sysroot, env


def _android_recipe_wheels():
    """Validate the private PEP517 wheelhouse against recorded publisher hashes."""
    path = CORE / 'android-recipe-build/wheelhouse'
    provision._no_symlink_parents(path)
    record = json.loads(BUILD_WHEEL_PINS.read_text(encoding='utf-8'))['recipe']
    if record['pins'] != {'Cython': '3.0.12', 'setuptools': '84.2.1'}:
        raise ValueError('Android-Rezept-Bauversionen stimmen nicht')
    expected = record['files']
    if not isinstance(expected, dict) or len(expected) != 2 or set(x.name for x in path.iterdir()) != set(expected):
        raise ValueError('Android-Rezept-Wheelhouse unvollständig oder verändert')
    for name, digest in expected.items():
        if Path(name).name != name or not name.endswith('.whl') or (path / name).is_symlink():
            raise ValueError('Ungültiges Rezept-Wheel')
        if not re.fullmatch(r'[0-9a-f]{64}', digest) or _sha(path / name) != digest:
            raise ValueError('Rezept-Wheel-Prüfsumme stimmt nicht')
    return path, expected


def _adapt_android_factory(recipe_class, wheelhouse):
    """Keep p4a recipe discovery; adapt only the returned Android instance."""
    from android_build_metadata import enhance_android_recipe

    original = recipe_class.get_recipe.__func__

    def get_recipe(cls, name, ctx):
        recipe = original(cls, name, ctx)
        if name.lower() == 'android':
            enhance_android_recipe(recipe, wheelhouse)
        return recipe

    recipe_class.get_recipe = classmethod(get_recipe)


def _sdk_layout():
    extracted = TOOLCHAIN / 'extracted'
    for relative in SDK_MAP.values():
        target = extracted / relative
        if target.is_symlink() or not target.is_dir():
            raise ValueError('SDK-Paketwurzel fehlt: ' + relative)

    def check(path):
        marker = path / MARKER
        if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != {'kind': 'sdk-layout-v1'}:
            raise ValueError('Fremdes SDK-Layout')
        for name, rel in SDK_MAP.items():
            link = path / name
            if not link.is_symlink() or link.resolve() != (extracted / rel).resolve():
                raise ValueError('SDK-Verknüpfung stimmt nicht: ' + name)

    if SDK.exists():
        check(SDK)
        return
    tmp = Path(tempfile.mkdtemp(prefix='.sdk-layout-', dir=CORE))
    try:
        for name, rel in SDK_MAP.items():
            link = tmp / name
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.relpath(extracted / rel, link.parent), link)
        (tmp / MARKER).write_text(json.dumps({'kind': 'sdk-layout-v1'}) + '\n', encoding='utf-8')
        check(tmp)
        os.rename(tmp, SDK)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def _native_dir(native=None):
    native = native or NATIVE
    if native.exists():
        if (
            native.is_symlink()
            or (native / MARKER).is_symlink()
            or not (native / MARKER).is_file()
            or json.loads((native / MARKER).read_text()) != {'kind': 'native-core-probe-v1'}
        ):
            raise ValueError('Fremder nativer Arbeitsbereich')
    else:
        native.mkdir(mode=0o700)
        (native / MARKER).write_text(json.dumps({'kind': 'native-core-probe-v1'}) + '\n', encoding='utf-8')


def _p4a_args(arch='arm64-v8a'):
    native = _native_for(arch)
    lock = (ROOT / 'requirements-demo.lock').read_text(encoding='utf-8')
    for _, (name, version) in PRODUCT_PINS.items():
        if not re.search(r'^' + re.escape(name) + r'==' + re.escape(version) + r'(?:\s|$)', lock, re.M):
            raise ValueError('Produkt-Pin wurde verändert: ' + name)
    packages = ','.join(f'{name}=={version}' for name, (_, version) in PRODUCT_PINS.items())
    return [
        'create',
        '--dist-name=myai-core-probe',
        '--bootstrap=service_only',
        '--arch=' + arch,
        '--requirements=python3==3.13.4,hostpython3==3.13.4,sqlite3,' + packages,
        '--android-api=35',
        '--ndk-api=21',
        '--sdk-dir=' + str(SDK),
        '--ndk-dir=' + str(SDK / 'ndk/28.2.13676358'),
        '--storage-dir=' + str(native / 'p4a'),
    ]


def _allow_exec(executable, args):
    executable = os.fsdecode(executable)
    name = Path(executable).name.lower()
    if name in {'sdkmanager', 'sdkmanager.bat', 'avdmanager', 'avdmanager.bat', 'adb', 'adb.exe'}:
        return False
    return True


def _audit_exec(event, args):
    if event == 'os.system':
        raise PermissionError('Shell-Aufruf über os.system ist nicht erlaubt')
    if event in {'subprocess.Popen', 'os.exec', 'os.posix_spawn'}:
        if not _allow_exec(args[0], args[1]):
            raise PermissionError('SDKmanager, ADB oder nicht autorisierter avdmanager-Aufruf abgelehnt')
    if event == 'os.spawn' and not _allow_exec(args[1], args[2]):
        raise PermissionError('SDKmanager, ADB oder nicht autorisierter avdmanager-Aufruf abgelehnt')


def _local_sdk_apis(sdk_dir):
    """Use the already verified local platform; never query SDK repositories."""
    if Path(sdk_dir).resolve() != SDK.resolve():
        raise ValueError('Nicht freigegebenes SDK')
    platform_dir = SDK / 'platforms/android-35'
    expected = TOOLCHAIN / 'extracted' / SDK_MAP['platforms/android-35']
    if not platform_dir.is_symlink() or platform_dir.resolve() != expected.resolve():
        raise ValueError('SDK-Plattform stimmt nicht mit der geprüften Extraktion überein')
    props, jar = platform_dir / 'source.properties', platform_dir / 'android.jar'
    if props.is_symlink() or jar.is_symlink():
        raise ValueError('Ungültige SDK-Plattformdateien')
    lines = props.read_text(encoding='utf-8').splitlines()
    api_lines = [line for line in lines if line.startswith('AndroidVersion.ApiLevel=')]
    if api_lines != ['AndroidVersion.ApiLevel=35'] or not jar.is_file():
        raise ValueError('Verifizierte Android-35-Plattform ist unvollständig')
    return [35]


def _child(arch='arm64-v8a'):
    if not os.environ.get('MYAI_P4A_BUILD_CHILD') == '1':
        raise RuntimeError('Interner Build-Child benötigt explizite Autorität')
    if hasattr(os, 'sched_getaffinity'):
        cpus = sorted(os.sched_getaffinity(0))[:CPU_LIMIT]
        if not cpus:
            raise RuntimeError('Keine CPU verfügbar')
        os.sched_setaffinity(0, set(cpus))
    multiprocessing.cpu_count = lambda: CPU_LIMIT
    sys.addaudithook(_audit_exec)
    import pythonforandroid.build as p4a_build

    p4a_build.get_available_apis = _local_sdk_apis
    from pythonforandroid.recipe import Recipe

    wheelhouse, _ = _android_recipe_wheels()
    _adapt_android_factory(Recipe, wheelhouse)
    print('MyAI wrapper: multiprocessing.cpu_count=4; CPU affinity capped at 4 where supported.', flush=True)
    print('MyAI wrapper: API discovery uses verified local Android-35 platform, no avdmanager.', flush=True)
    sys.argv = ['pythonforandroid.toolchain', *_p4a_args(arch)]
    runpy.run_module('pythonforandroid.toolchain', run_name='__main__')


def _archive_failed_attempt(native=None):
    """Archive a finished failed receipt and log without replacing any path."""
    native = native or NATIVE
    receipt, log = native / 'build-receipt.json', native / 'build.log'
    if any(path.is_symlink() or not path.is_file() for path in (receipt, log)):
        raise ValueError('Fehlgeschlagener Beleg oder Log fehlt')
    previous = json.loads(receipt.read_text(encoding='utf-8'))
    code, pid = previous.get('exit_code'), previous.get('pid')
    if previous.get('status') != 'failed' or type(code) is not int or code == 0:
        raise ValueError('Nur ein abgeschlossener fehlgeschlagener Lauf darf wiederholt werden')
    if type(pid) is not int or pid <= 0:
        raise ValueError('Vorheriger Prozess ist nicht eindeutig')
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        pass
    except PermissionError:
        raise ValueError('Vorheriger Prozess ist möglicherweise noch aktiv') from None
    else:
        raise ValueError('Vorheriger Prozess ist möglicherweise noch aktiv')
    parent = native / 'attempts'
    if parent.is_symlink():
        raise ValueError('Ungültiger Versuchsspeicher')
    parent.mkdir(mode=0o700, exist_ok=True)
    existing = [x.name for x in parent.iterdir()]
    if any(
        not x.isdigit()
        or len(x) != 3
        or not (parent / x).is_dir()
        or (parent / x).is_symlink()
        or set(y.name for y in (parent / x).iterdir()) != {'build.log', 'build-receipt.json'}
        or any(
            (parent / x / name).is_symlink() or not (parent / x / name).is_file()
            for name in ('build.log', 'build-receipt.json')
        )
        for x in existing
    ):
        raise ValueError('Ungültiger oder unvollständiger Versuchsspeicher')
    number = max([int(x) for x in existing], default=0) + 1
    if number > 999:
        raise ValueError('Zu viele Versuche')
    dest = parent / f'{number:03d}'
    hashes = {'log_sha256': _sha(log), 'receipt_sha256': _sha(receipt)}
    dest.mkdir(mode=0o700)
    # Exclusive hard links preserve the exact bytes; an interruption never
    # overwrites either prior record. Partial attempts are refused on retry.
    os.link(log, dest / 'build.log', follow_symlinks=False)
    os.link(receipt, dest / 'build-receipt.json', follow_symlinks=False)
    if (
        _sha(dest / 'build.log') != hashes['log_sha256']
        or _sha(dest / 'build-receipt.json') != hashes['receipt_sha256']
    ):
        raise ValueError('Archivierter Versuch stimmt nicht')
    log.unlink()
    receipt.unlink()
    return {'directory': str(dest), **hashes}


def _snapshot_sources(native, recipe_wheelhouse, recipe_wheels, guard):
    files = [
        Path(__file__).resolve(),
        Path(host.__file__).resolve(),
        Path(provision.__file__).resolve(),
        ROOT / 'tools/android/corebuild/android_build_metadata.py',
        ROOT / 'requirements-demo.lock',
        ROOT / 'tools/android/corebuild/android-recipe-build.lock',
        ROOT / 'tools/android/corebuild/host-build-requirements.lock',
        provision.BUILD_PINS,
        BUILD_WHEEL_PINS,
        ROOT / 'tools/android/sdk_metadata.py',
        guard,
    ]
    site = HOST / 'host-python/venv/lib/python3.13/site-packages/pythonforandroid'
    files.extend(site / x for x in [*SOURCE_MAP.values(), 'build.py'])
    files.extend(recipe_wheelhouse / name for name in sorted(recipe_wheels))
    parent = native / 'input-attempts'
    if parent.is_symlink():
        raise ValueError('Ungültiger Quellenarchivpfad')
    parent.mkdir(mode=0o700, exist_ok=True)
    existing = [x.name for x in parent.iterdir()]
    if any(not x.isdigit() or len(x) != 3 or (parent / x).is_symlink() or not (parent / x).is_dir() for x in existing):
        raise ValueError('Ungültiges Quellenarchiv')
    number = max([int(x) for x in existing], default=0) + 1
    if number > 999:
        raise ValueError('Zu viele Quellenarchive')
    dest = parent / f'{number:03d}'
    dest.mkdir(mode=0o700)
    hashes = {}
    for index, path in enumerate(files):
        if path.is_symlink() or not path.is_file():
            raise ValueError('Ungültige Quelldatei: ' + str(path))
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        archived = dest / f'{index:03d}-{path.name}'
        with archived.open('xb') as output:
            output.write(content)
        hashes[str(path)] = {'sha256': digest, 'archived': str(archived), 'source_mode': path.stat().st_mode & 0o777}
    (dest / 'manifest.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf-8')
    return hashes


def _source_drift(snapshot):
    changed = []
    for name, item in snapshot.items():
        try:
            path = Path(name)
            if (
                path.is_symlink()
                or _sha(path) != item['sha256']
                or _sha(item['archived']) != item['sha256']
                or (item.get('source_mode') is not None and path.stat().st_mode & 0o777 != item['source_mode'])
            ):
                changed.append(name)
        except OSError:
            changed.append(name)
    return changed


def _job_guard(native, rust, target, env):
    folder = native / 'bin'
    if folder.is_symlink():
        raise ValueError('Ungültiger Guardpfad')
    folder.mkdir(mode=0o700, exist_ok=True)
    wrapper = folder / 'rustup'
    text = host.rustup_wrapper(rust, target)
    if wrapper.is_symlink():
        raise ValueError('Ungültiger Rustup-Guard')
    if wrapper.exists():
        if not wrapper.is_file() or wrapper.read_text() != text or wrapper.stat().st_mode & 0o777 != 0o700:
            raise ValueError('Rustup-Guard stimmt nicht')
    else:
        with wrapper.open('x', encoding='utf-8') as out:
            out.write(text)
        wrapper.chmod(0o700)
    env['PATH'] = str(folder) + os.pathsep + env['PATH']
    return wrapper


def build(sysroot, *, retry_failed=False, arch='arm64-v8a'):
    native = _native_for(arch)
    _check_paths(native)
    rust, env = _check_host(sysroot, native, ARCH_TARGETS[arch])
    sources = _check_sources()
    recipe_wheelhouse, recipe_wheels = _android_recipe_wheels()
    toolchain = _verified_inputs()
    _sdk_layout()
    _native_dir(native)
    lock_path = native / '.lock'
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log = native / 'build.log'
        receipt = native / 'build-receipt.json'
        if log.is_symlink() or receipt.is_symlink():
            raise ValueError('Buildbeleg oder Log ist ein Symlink')
        if retry_failed:
            prior = _archive_failed_attempt(native)
        elif log.exists() or receipt.exists():
            raise ValueError('Ein Buildbeleg existiert bereits; kein automatischer Neustart')
        else:
            prior = None
        guard = _job_guard(native, rust, ARCH_TARGETS[arch], env)
        snapshot = _snapshot_sources(native, recipe_wheelhouse, recipe_wheels, guard)
        env['MYAI_P4A_BUILD_CHILD'] = '1'
        command = [str(PYTHON), str(Path(__file__).resolve()), '--child', '--arch', arch]
        data = {
            'status': 'starting',
            'started_utc': datetime.now(timezone.utc).isoformat(),
            'command': command,
            'p4a_args': _p4a_args(arch),
            'rust_sysroot': str(rust),
            'arch': arch,
            'rust_target': ARCH_TARGETS[arch],
            'guard_sha256': _sha(guard),
            'input_snapshot': snapshot,
            'environment': env,
            'toolchain': toolchain,
            'p4a_sources': sources,
            'launcher_sha256': _sha(__file__),
            'prepare_env_sha256': _sha(host.__file__),
            'product_lock_sha256': _sha(ROOT / 'requirements-demo.lock'),
            'android_build_pins_sha256': _sha(provision.BUILD_PINS),
            'android_build_metadata_sha256': _sha(ROOT / 'tools/android/corebuild/android_build_metadata.py'),
            'android_recipe_build_lock_sha256': _sha(ROOT / 'tools/android/corebuild/android-recipe-build.lock'),
            'android_recipe_build_wheels': recipe_wheels,
            'android_build_metadata_adapter': 'Only Android recipe generated sources receive declared, offline pinned Cython/setuptools PEP517 requirements after the original prebuild.',
            'host_requirements_lock_sha256': _sha(ROOT / 'tools/android/corebuild/host-build-requirements.lock'),
            'python_core': '3.13.4',
            'pydantic_core': '2.50.4',
            'pydantic': '2.14.3',
            'developer_wrapper': 'Child caps CPU affinity and overrides multiprocessing.cpu_count to 4 before importing p4a; SDK API discovery reads verified local Android 35 metadata.',
            'previous_attempt': prior,
            'limitations': [
                'Not a MyAI product build or Android device test.',
                'Five p4a source files are bound to the Git pin; no whole-tree identity asserted.',
                'p4a and transitive source/build dependencies may download; licenses and actual provenance require review.',
                'Direct SDKmanager/ADB calls are blocked by Python subprocess and exec audit events; subprocess descendants are not an OS sandbox.',
                'SDK API discovery is overridden to use verified local files; no avdmanager or license acceptance is needed.',
            ],
        }
        receipt.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        with log.open('x', encoding='utf-8') as output:
            process = subprocess.Popen(command, env=env, cwd=native, stdout=output, stderr=subprocess.STDOUT)
            data.update(status='running', pid=process.pid)
            receipt.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            code = process.wait()
        drift = _source_drift(snapshot)
        data.update(
            status='succeeded' if code == 0 and not drift else 'failed',
            exit_code=code if code else (1 if drift else 0),
            process_exit_code=code,
            source_drift=drift,
            finished_utc=datetime.now(timezone.utc).isoformat(),
        )
        receipt.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return data['exit_code']
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rust-sysroot', type=Path)
    parser.add_argument('--build', action='store_true')
    parser.add_argument('--retry-failed', action='store_true')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--arch', choices=tuple(ARCH_TARGETS), default='arm64-v8a')
    args = parser.parse_args()
    if args.child:
        _child(args.arch)
        return 0
    if not args.build:
        if args.retry_failed:
            parser.error('--retry-failed requires --build')
        print(
            json.dumps(
                {
                    'status': 'plan_only',
                    'requires_explicit_rust_sysroot': True,
                    'p4a_args': _p4a_args(args.arch),
                    'sdk_links': SDK_MAP,
                    'cpu_limit': CPU_LIMIT,
                    'no_build_started': True,
                },
                indent=2,
            )
        )
        return 0
    if args.rust_sysroot is None:
        parser.error('--build requires --rust-sysroot')
    try:
        return build(args.rust_sysroot, retry_failed=args.retry_failed, arch=args.arch)
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        print('Build nicht gestartet:', error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
