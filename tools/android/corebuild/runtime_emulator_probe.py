#!/usr/bin/env python3
"""Run the synthetic runtime probe in one isolated API 35 x86_64 emulator."""

import argparse
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys
import time
import tarfile
import zipfile

import emulator_probe as base

INSIDE = '--inside' in sys.argv
PRODUCT = '--product' in sys.argv
PACKAGE = 'org.myai.runtimeprobe'
COMPONENT = PACKAGE + '/org.kivy.android.PythonActivity'
REPORT = 'files/myai-runtime-probe.json'
MAX_APK_BYTES = 256 * 1024 * 1024
SOURCE_FILES = (
    'myai/engine/memory.py',
    'myai/engine/agent_loop.py',
    'myai/engine/llm_core.py',
    'myai/base/database.py',
    'myai/assistant.py',
    'myai/product_profile.py',
    'myai/app/product_profile.json',
    'myai/service_info.py',
    'myai/app/service_info.json',
    'myai/web/index.html',
    'myai/engine/tools/notes.py',
    'myai/engine/tools/calendar.py',
    'myai/base/secret_storage.py',
)
NATIVE_PATTERNS = {
    'bcrypt._bcrypt': r'(?:^|/)bcrypt/_bcrypt[^/]*\.so',
    '_cffi_backend': r'(?:^|/)_cffi_backend[^/]*\.so',
    'cryptography.hazmat.bindings._rust': r'(?:^|/)cryptography/(?:[^/]+/)*_rust[^/]*\.so',
    'pydantic_core._pydantic_core': r'(?:^|/)pydantic_core/_pydantic_core\.so',
}
PRODUCT_BINDING = None


def exact_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def read_provenance(path, expected_sha):
    path = base.no_symlinks(path).resolve(strict=True)
    if not path.is_file() or not exact_sha(expected_sha) or sha256(path) != expected_sha:
        raise ValueError('Provenienz-SHA-256 stimmt nicht')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        raise ValueError('Provenienz wurde beim Lesen verändert')
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('Ungültige Produkt-Provenienz')
        packaged = data['source_files']
        if data.get('arch') != 'x86_64' or not isinstance(packaged, dict):
            raise ValueError('Ungültige Produkt-Provenienz')
        sources = {name: packaged[name] for name in SOURCE_FILES}
        if not all(exact_sha(value) for value in sources.values()):
            raise ValueError('Ungültige Produkt-Quellhashes')
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('Ungültige Produkt-Provenienz') from exc
    return sources


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def inspect_apk(path, product=False):
    """Check the actual packaged native ABI before allocating a VM."""
    if not 0 < path.stat().st_size <= MAX_APK_BYTES:
        raise ValueError('Probe-APK ist leer oder zu groß')
    native_hashes = {}
    bundle_found = False
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            native = [n for n in names if n.startswith('lib/') and n.endswith('.so')]
            if (
                len(names) != len(set(names))
                or len(names) > 10000
                or 'lib/x86_64/libpython3.13.so' not in native
                or any(not n.startswith('lib/x86_64/') for n in native)
            ):
                raise ValueError('Probe-APK hat nicht ausschließlich die erwartete x86_64-ABI')
            for name in native:
                if name == 'lib/x86_64/libpybundle.so':
                    bundle_found = True
                    # p4a intentionally stores its Python tar.gz under a .so
                    # filename. It contains real extension ELFs inside it.
                    with archive.open(name) as stream:
                        try:
                            with tarfile.open(fileobj=stream, mode='r|*') as bundle:
                                total = count = 0
                                core_found = False
                                member_names = set()
                                for member in bundle:
                                    count += 1
                                    total += member.size
                                    if (
                                        count > 10000
                                        or total > MAX_APK_BYTES
                                        or member.name.startswith('/')
                                        or '..' in Path(member.name).parts
                                        or not (member.isdir() or member.isfile())
                                    ):
                                        raise ValueError('Ungültiges p4a-Pythonbundle')
                                    if member.name in member_names:
                                        raise ValueError('Doppelter Pythonbundle-Eintrag')
                                    member_names.add(member.name)
                                    if member.isfile() and member.name.endswith('.so'):
                                        data = bundle.extractfile(member)
                                        header = data.read(20)
                                        if (
                                            len(header) != 20
                                            or header[:6] != b'\x7fELF\x02\x01'
                                            or int.from_bytes(header[18:20], 'little') != 62
                                        ):
                                            raise ValueError('Falsche Architektur im Pythonbundle')
                                        digest = hashlib.sha256(header)
                                        for block in iter(lambda: data.read(1024 * 1024), b''):
                                            digest.update(block)
                                        for module, pattern in NATIVE_PATTERNS.items():
                                            if re.search(pattern, member.name):
                                                if module in native_hashes:
                                                    raise ValueError('Mehrdeutige native Erweiterung im Pythonbundle')
                                                native_hashes[module] = {
                                                    'file': Path(member.name).name,
                                                    'sha256': digest.hexdigest(),
                                                }
                                        if member.name.endswith('/pydantic_core/_pydantic_core.so'):
                                            core_found = True
                                if not core_found:
                                    raise ValueError('Pydantic Core fehlt im Pythonbundle')
                        except tarfile.TarError as exc:
                            raise ValueError('Ungültiges p4a-Pythonbundle') from exc
                    continue
                with archive.open(name) as stream:
                    header = stream.read(20)
                if (
                    len(header) != 20
                    or header[:6] != b'\x7fELF\x02\x01'
                    or int.from_bytes(header[18:20], 'little') != 62
                ):
                    raise ValueError('Probe-APK enthält eine falsche native Architektur')
    except zipfile.BadZipFile as exc:
        raise ValueError('Probe-APK ist kein gültiges ZIP') from exc
    if product and (not bundle_found or set(native_hashes) != set(NATIVE_PATTERNS)):
        raise ValueError('Produkt-Pythonbundle oder native Erweiterungen fehlen')
    return native_hashes


def validate_product_report(report, binding=None):
    if not isinstance(report, dict) or report.get('format') != 'myai-embedded-product-probe-v1':
        raise ValueError('Produkt-Reportformat stimmt nicht')
    platform = report.get('platform')
    stages = report.get('stages')
    expected = {
        'system': 'Android',
        'android_detected': True,
        'sys_platform': 'android',
        'machine': 'x86_64',
        'abi_from_machine': 'x86_64',
        'process_abi_from_elf': 'x86_64',
        'android_runtime_api': 35,
        'python_build_android_api': 21,
        'android_runtime_api_source': 'platform.android_ver',
        'python_version': '3.13.4',
    }
    if (
        not isinstance(platform, dict)
        or any(platform.get(k) != v for k, v in expected.items())
        or report.get('expected_abi') != 'x86_64'
        or not report.get('completed_utc')
    ):
        raise ValueError('Produkt-ABI, API, Python oder Abschluss fehlt')
    if (
        any(
            report.get(k) is not True
            for k in ('all_stages_passed', 'android_runtime_verified', 'guard_verified', 'import_block_verified')
        )
        or report.get('galaxy_s21_verified') is not False
        or report.get('blocked_modules_loaded') != []
    ):
        raise ValueError('Produkt-Prüfungen oder Importgrenze fehlen')
    if (
        not isinstance(stages, dict)
        or set(stages) != {'memory', 'database', 'assistant_and_tools'}
        or any(not isinstance(s, dict) or s.get('status') != 'passed' for s in stages.values())
    ):
        raise ValueError('Produkt-Prüfstufen unvollständig')
    if (
        stages['memory'].get('persisted_owner_filter_verified') is not True
        or stages['database'].get('reopened_history_and_owner_verified') is not True
        or stages['assistant_and_tools'].get('persisted_results_receipts_and_owner_verified') is not True
        or stages['assistant_and_tools'].get('same_session') is not True
        or stages['assistant_and_tools'].get('streamed_tool_calls') != ['manage_notes', 'manage_calendar']
    ):
        raise ValueError('Echte Speicher-/Werkzeugfälle nicht bestätigt')
    sources = report.get('sources')
    if (
        not isinstance(sources, dict)
        or len(sources) != len(SOURCE_FILES)
        or any(
            not isinstance(s, dict) or not re.fullmatch('[a-f0-9]{64}', str(s.get('sha256', '')))
            for s in sources.values()
        )
    ):
        raise ValueError('Produkt-Quellbindung unvollständig')
    if not isinstance(binding, dict) or sources != {k: {'sha256': v} for k, v in binding.get('sources', {}).items()}:
        raise ValueError('Produkt-Quellen stimmen nicht mit der Provenienz überein')
    extensions = report.get('all_extensions')
    native = binding.get('native_hashes')
    if (
        not isinstance(extensions, dict)
        or not isinstance(native, dict)
        or set(native) != set(NATIVE_PATTERNS)
        or any(extensions.get(name) != expected for name, expected in native.items())
    ):
        raise ValueError('Geladene native Erweiterungen stimmen nicht mit der APK überein')
    versions = report.get('imported_distributions')
    if not isinstance(versions, dict):
        raise ValueError('Produkt-Paketversionen fehlen')
    versions = {k.lower().replace('_', '-'): v for k, v in versions.items()}
    pins = {
        'bcrypt': '5.0.0',
        'cffi': '2.1.1',
        'cryptography': '50.0.2',
        'pydantic': '2.14.3',
        'pydantic-core': '2.50.4',
        'sqlalchemy': '2.0.57',
    }
    if any(versions.get(k) != v for k, v in pins.items()):
        raise ValueError('Produkt-Paketversionen stimmen nicht')
    return report


def validate_report(report):
    """Fail closed on incomplete, wrong-ABI, or non-Android runtime evidence."""
    if PRODUCT:
        return validate_product_report(report, PRODUCT_BINDING)
    if not isinstance(report, dict) or report.get('format') != 'myai-p4a-runtime-probe-v1':
        raise ValueError('Runtime-Reportformat stimmt nicht')
    platform = report.get('platform')
    stages = report.get('stages')
    if (
        report.get('expected_abi') != 'x86_64'
        or not isinstance(platform, dict)
        or not isinstance(stages, dict)
        or not isinstance(report.get('completed_utc'), str)
        or not report['completed_utc']
    ):
        raise ValueError('Runtime-Report ist unvollständig')
    if (
        report.get('android_runtime_verified') is not True
        or report.get('all_stages_passed') is not True
        or report.get('arm64_runtime_verified') is not False
        or report.get('galaxy_s21_verified') is not False
    ):
        raise ValueError('Runtime-Report bestätigt nicht genau den Emulatorlauf')
    expected = {
        'android_detected': True,
        'sys_platform': 'android',
        'machine': 'x86_64',
        'abi_from_machine': 'x86_64',
        'process_abi_from_elf': 'x86_64',
        'android_runtime_api': 35,
        'python_build_android_api': 21,
        'android_runtime_api_source': 'platform.android_ver',
        'python_version': '3.13.4',
    }
    if any(platform.get(key) != value for key, value in expected.items()):
        raise ValueError('Android-ABI, API oder Python-Version stimmt nicht')
    if set(stages) != {'pydantic', 'sqlite'}:
        raise ValueError('Unerwartete Runtime-Prüfstufen')
    if any(not isinstance(stage, dict) for stage in stages.values()):
        raise ValueError('Ungültige Runtime-Prüfstufe')
    if (
        stages.get('pydantic', {}).get('status') != 'passed'
        or stages['pydantic'].get('pydantic_version') != '2.14.3'
        or stages['pydantic'].get('pydantic_core_version') != '2.50.4'
    ):
        raise ValueError('Pydantic-Laufzeitprüfung fehlgeschlagen')
    if any(stages['pydantic'].get(key) is not True for key in ('valid_model_accepted', 'invalid_model_rejected')):
        raise ValueError('Pydantic-Validierungsfälle nicht bestätigt')
    if (
        stages.get('sqlite', {}).get('status') != 'passed'
        or stages['sqlite'].get('persisted_and_reopened') is not True
        or stages['sqlite'].get('synthetic_owner_filter_verified') is not True
    ):
        raise ValueError('SQLite-Laufzeitprüfung fehlgeschlagen')
    return report


def _adb(serial, *args, timeout=20, check=True):
    return subprocess.run(
        ['/opt/platform-tools/adb', '-P', base.PORT, '-s', serial, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def _app_logs(serial, pid=None):
    chunks = []
    # SELinux/Jank log traffic from the same PID can hide the earlier Python
    # traceback. Select the actual program tags even when a PID is available.
    log_args = (
        ('logcat', '-d')
        + (('--pid=' + pid,) if pid and pid.isdecimal() else ())
        + (
            '-s',
            'python:*',
            'pythonutil:W',
            'PythonActivity:*',
            'AndroidRuntime:*',
            'System.err:*',
            'ActivityThread:I',
            'Destroy:*',
            'Process:I',
            'libc:F',
        )
    )
    for args in (log_args, ('shell', 'run-as', PACKAGE, 'ls', '-la', 'files')):
        try:
            result = _adb(serial, *args, timeout=8, check=False)
            chunks.append((result.stdout + result.stderr)[-12000:])
        except (OSError, subprocess.SubprocessError) as exc:
            chunks.append(type(exc).__name__)
    return '\n'.join(chunks)[-14000:]


def settle_boot(serial):
    """Let a fresh AOSP profile finish its initial resource-overlay changes.

    The minimal p4a Activity kills its worker on recreation. This fixture does
    not establish production lifecycle handling; it records a stable startup.
    """
    _adb(serial, 'shell', 'wm', 'dismiss-keyguard', timeout=10)
    _adb(serial, 'shell', 'cmd', 'activity', 'wait-for-broadcast-idle', timeout=45)
    started = time.monotonic()
    previous, unchanged_since = None, started
    samples = []
    while time.monotonic() - started < 60:
        snapshot = _adb(serial, 'shell', 'cmd', 'overlay', 'list', '--user', '0', timeout=8).stdout
        digest = hashlib.sha256(snapshot.encode()).hexdigest()
        now = time.monotonic()
        if digest != previous:
            previous, unchanged_since = digest, now
        samples.append({'elapsed_s': now - started, 'overlay_sha256': digest})
        if now - started >= 20 and now - unchanged_since >= 10:
            return {
                'elapsed_s': now - started,
                'quiet_s': now - unchanged_since,
                'samples': samples,
                'limit': 'Fresh AOSP startup fixture; no production Activity/service lifecycle acceptance.',
            }
        time.sleep(2)
    raise TimeoutError('Android-Startkonfiguration wurde nicht stabil')


def after_boot():
    serial = base.SERIAL
    result = {'package': PACKAGE, 'status': 'failed'}
    installed = False
    pid = None
    try:
        _adb(serial, 'install', '-r', '/opt/probe.apk', timeout=120)
        installed = True
        if PRODUCT:
            result['boot_stabilization'] = settle_boot(serial)
        _adb(serial, 'shell', 'am', 'start', '-W', '-n', COMPONENT, timeout=30)
        process = _adb(serial, 'shell', 'pidof', PACKAGE, timeout=8, check=False).stdout.strip()
        if process.isdecimal():
            pid = process
        deadline = time.monotonic() + 90
        last_error = None
        while time.monotonic() < deadline:
            if Path('/opt/platform-tools/adb').exists():
                probe = _adb(serial, 'shell', 'run-as', PACKAGE, 'cat', REPORT, timeout=8, check=False)
                if probe.returncode == 0:
                    try:
                        payload = json.loads(probe.stdout)
                        result['runtime_report'] = payload
                        validate_report(payload)
                        result.update(status='passed', runtime_report=payload)
                        return result
                    except json.JSONDecodeError as exc:
                        last_error = str(exc)
                elif pid and not _adb(serial, 'shell', 'pidof', PACKAGE, timeout=8, check=False).stdout.strip():
                    raise RuntimeError('Probe-Prozess vor Abschlussbericht beendet')
            time.sleep(2)
        raise TimeoutError(last_error or 'Runtime-Report wurde nicht rechtzeitig geschrieben')
    except (OSError, subprocess.SubprocessError, ValueError, TimeoutError) as exc:
        result.update(error_type=type(exc).__name__, error=str(exc)[:500], app_logs=_app_logs(serial, pid))
        return result
    finally:
        try:
            _adb(serial, 'shell', 'am', 'force-stop', PACKAGE, timeout=10, check=False)
            if installed:
                _adb(serial, 'uninstall', PACKAGE, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def bwrap_command(work, apk):
    command = base.bwrap_command(work)
    old = ['--ro-bind', str(Path(base.__file__).resolve()), '/opt/controller.py']
    index = next((i for i in range(len(command) - len(old) + 1) if command[i : i + len(old)] == old), None)
    if index is None:
        raise ValueError('Unerwartete Basis-Sandbox')
    command[index : index + len(old)] = [
        '--ro-bind',
        str(Path(base.__file__).resolve()),
        '/opt/emulator_probe.py',
        '--ro-bind',
        str(Path(__file__).resolve()),
        '/opt/runtime_emulator_probe.py',
        '--ro-bind',
        str(Path(apk).resolve()),
        '/opt/probe.apk',
    ]
    command[-4:] = ['/usr/bin/python3', '-B', '/opt/runtime_emulator_probe.py', '--inside']
    if PRODUCT:
        command[-4:-4] = ['--ro-bind', str((work / 'product-binding.json').resolve()), '/opt/product-binding.json']
        command.append('--product')
    return command


def inside():
    # Reuse the boot controller's exact isolation and device-identity checks.
    global PRODUCT_BINDING
    if PRODUCT:
        PRODUCT_BINDING = json.loads(Path('/opt/product-binding.json').read_text())
    return base.inside(after_boot=after_boot)


def run(apk, expected_sha, provenance=None, provenance_sha=None):
    apk = base.no_symlinks(apk).resolve(strict=True)
    if not apk.is_file() or len(expected_sha) != 64 or any(c not in '0123456789abcdef' for c in expected_sha):
        raise ValueError('APK oder exakter SHA-256 fehlt')
    actual_sha = sha256(apk)
    if actual_sha != expected_sha:
        raise ValueError('APK-SHA-256 stimmt nicht')
    sources = read_provenance(provenance, provenance_sha) if PRODUCT and provenance is not None else None
    if PRODUCT and sources is None:
        raise ValueError('Produkt-Provenienz und exakter SHA-256 fehlen')
    native_hashes = inspect_apk(apk, product=PRODUCT)
    resources = base.host_resources()
    inputs = base.verify_inputs()
    work = base.prepare_work(base.CORE / 'emulator-runs')
    copied = work / 'probe.apk'
    with apk.open('rb') as source, copied.open('xb') as target:
        count = 0
        while block := source.read(1024 * 1024):
            count += len(block)
            if count > MAX_APK_BYTES:
                raise ValueError('Probe-APK wurde beim Kopieren vergrößert')
            target.write(block)
    if sha256(copied) != expected_sha:
        raise ValueError('Probe-APK wurde während der Vorbereitung verändert')
    if inspect_apk(copied, product=PRODUCT) != native_hashes:
        raise ValueError('Native APK-Dateien wurden während der Vorbereitung verändert')
    binding = None
    if PRODUCT:
        # Re-read and hash the source provenance after copying the APK.
        if read_provenance(provenance, provenance_sha) != sources:
            raise ValueError('Provenienz wurde während der Vorbereitung verändert')
        binding = {
            'apk_sha256': actual_sha,
            'provenance_sha256': provenance_sha,
            'sources': sources,
            'native_hashes': native_hashes,
        }
        binding_file = work / 'product-binding.json'
        binding_file.write_text(json.dumps(binding, sort_keys=True) + '\n')
        binding_file.chmod(0o444)
    copied.chmod(0o444)
    command = bwrap_command(work, copied)
    try:
        # 480s boot + 120s install + 30s start + 90s report + cleanup margin.
        completed = subprocess.run(command, capture_output=True, text=True, timeout=900, env={'PATH': '/usr/bin:/bin'})
    except subprocess.TimeoutExpired as exc:
        failure = {
            'status': 'failed',
            'error': 'Sandbox-Gesamtzeit überschritten',
            'apk_sha256': actual_sha,
            'timeout_seconds': 900,
            'claim': 'Kein Laufzeit- oder Gerätenachweis aus diesem abgebrochenen Versuch.',
        }
        if binding is not None:
            failure['product_binding'] = binding
        (work / 'runtime-result.json').write_text(json.dumps(failure, indent=2) + '\n')
        raise RuntimeError('Sandbox-Gesamtzeit überschritten; Fehlerbeleg gespeichert') from exc
    try:
        guest = json.loads(completed.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        guest = {
            'error': 'Guest lieferte keinen kompakten JSON-Bericht',
            'controller_stderr': completed.stderr[-6000:],
            'controller_stdout': completed.stdout[-2000:],
        }
    report = {
        'status': 'passed'
        if completed.returncode == 0 and guest.get('runtime_probe', {}).get('status') == 'passed'
        else 'failed',
        'exit_code': completed.returncode,
        'apk_sha256': actual_sha,
        'inputs': inputs,
        'resources': resources,
        'sandbox': 'private bwrap user/pid/net/ipc/uts; no USB/sysfs; loopback only',
        'claim': 'Isolierter synthetischer x86_64-Laufzeittest; kein Galaxy-S21- oder Produktnachweis.',
        'result': guest,
    }
    if binding is not None:
        report['product_binding'] = binding
    (work / 'runtime-result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['status'] == 'passed' else 1


def main():
    if INSIDE:
        try:
            print(json.dumps(inside(), ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({'error': str(exc)[:500]}, ensure_ascii=False))
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-probe', action='store_true')
    parser.add_argument('--product', action='store_true', help='validate the embedded MyAI product probe')
    parser.add_argument('--apk', type=Path)
    parser.add_argument('--apk-sha256')
    parser.add_argument('--provenance', type=Path)
    parser.add_argument('--provenance-sha256')
    args = parser.parse_args()
    if args.product and (not args.provenance or not args.provenance_sha256):
        parser.error('--product benötigt --provenance und --provenance-sha256')
    if not args.run_probe:
        print(
            json.dumps(
                {
                    'status': 'plan_only',
                    'arch': 'x86_64',
                    'requires': ['--run-probe', '--apk', '--apk-sha256 EXACT'],
                    'no_emulator_started': True,
                },
                indent=2,
            )
        )
        return 0
    if not args.apk or not args.apk_sha256:
        parser.error('--run-probe benötigt --apk und --apk-sha256')
    try:
        return run(args.apk, args.apk_sha256, args.provenance, args.provenance_sha256)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'failed', 'error': str(exc)[:500]}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
