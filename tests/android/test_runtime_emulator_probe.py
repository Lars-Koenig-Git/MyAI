import hashlib
import json
import subprocess
import zipfile
import tarfile
import io
import importlib.util
from types import SimpleNamespace
import pytest
import runtime_emulator_probe as probe


def test_base_bootstrap_recognizes_product_inside_flag(monkeypatch):
    monkeypatch.setattr(probe.sys, 'argv', ['/opt/runtime_emulator_probe.py', '--inside', '--product'])
    spec = importlib.util.spec_from_file_location('isolated_base_bootstrap', probe.base.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.INSIDE and str(module.ROOT) == '/not-mounted'


def test_startup_fixture_waits_for_overlay_quiet_and_times_out_on_changes(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(probe.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(probe.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))

    def adb(_serial, *args, **kwargs):
        return SimpleNamespace(stdout='initial' if now[0] < 8 else 'settled')

    monkeypatch.setattr(probe, '_adb', adb)
    result = probe.settle_boot('emulator-5554')
    assert result['elapsed_s'] >= 20 and result['quiet_s'] >= 10
    now[0] = 0.0
    monkeypatch.setattr(probe, '_adb', lambda *a, **k: SimpleNamespace(stdout=str(now[0])))
    with pytest.raises(TimeoutError):
        probe.settle_boot('emulator-5554')


def report():
    return {
        'format': 'myai-p4a-runtime-probe-v1',
        'expected_abi': 'x86_64',
        'completed_utc': '2026-11-17T12:00:00+00:00',
        'android_runtime_verified': True,
        'arm64_runtime_verified': False,
        'all_stages_passed': True,
        'galaxy_s21_verified': False,
        'platform': {
            'android_detected': True,
            'sys_platform': 'android',
            'system': 'Android',
            'machine': 'x86_64',
            'android_runtime_api_source': 'platform.android_ver',
            'abi_from_machine': 'x86_64',
            'process_abi_from_elf': 'x86_64',
            'android_runtime_api': 35,
            'python_build_android_api': 21,
            'python_version': '3.13.4',
        },
        'stages': {
            'pydantic': {
                'status': 'passed',
                'pydantic_version': '2.14.3',
                'pydantic_core_version': '2.50.4',
                'valid_model_accepted': True,
                'invalid_model_rejected': True,
            },
            'sqlite': {'status': 'passed', 'persisted_and_reopened': True, 'synthetic_owner_filter_verified': True},
        },
    }


def test_report_validation_accepts_only_bound_android_runtime():
    assert probe.validate_report(report())['galaxy_s21_verified'] is False
    for path, value in (
        (('expected_abi',), 'arm64-v8a'),
        (('platform', 'process_abi_from_elf'), 'arm64-v8a'),
        (('platform', 'android_runtime_api'), 34),
        (('platform', 'python_build_android_api'), 35),
        (('android_runtime_verified',), False),
        (('galaxy_s21_verified',), True),
        (('stages', 'sqlite', 'status'), 'failed'),
        (('stages', 'pydantic', 'valid_model_accepted'), False),
        (('stages', 'pydantic', 'invalid_model_rejected'), False),
        (('stages', 'pydantic'), 'invalid'),
    ):
        bad = json.loads(json.dumps(report()))
        target = bad
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        with pytest.raises(ValueError):
            probe.validate_report(bad)


def test_product_report_requires_actual_tools_owners_and_versions(monkeypatch):
    fake = report()
    fake.update(
        format='myai-embedded-product-probe-v1',
        guard_verified=True,
        import_block_verified=True,
        blocked_modules_loaded=[],
        sources={name: {'sha256': 'a' * 64} for name in probe.SOURCE_FILES},
        all_extensions={
            name: {'file': name.rsplit('.', 1)[-1] + '.so', 'sha256': 'b' * 64} for name in probe.NATIVE_PATTERNS
        },
        imported_distributions={
            'bcrypt': '5.0.0',
            'cffi': '2.1.1',
            'cryptography': '50.0.2',
            'pydantic': '2.14.3',
            'pydantic_core': '2.50.4',
            'SQLAlchemy': '2.0.57',
        },
        stages={
            'memory': {'status': 'passed', 'persisted_owner_filter_verified': True},
            'database': {'status': 'passed', 'reopened_history_and_owner_verified': True},
            'assistant_and_tools': {
                'status': 'passed',
                'same_session': True,
                'persisted_results_receipts_and_owner_verified': True,
                'streamed_tool_calls': ['manage_notes', 'manage_calendar'],
            },
        },
    )
    monkeypatch.setattr(probe, 'PRODUCT', True)
    monkeypatch.setattr(
        probe,
        'PRODUCT_BINDING',
        {'sources': {name: 'a' * 64 for name in probe.SOURCE_FILES}, 'native_hashes': fake['all_extensions']},
    )
    assert probe.validate_report(fake) is fake
    for path, value in [
        (('platform', 'sys_platform'), 'linux'),
        (('stages', 'memory', 'persisted_owner_filter_verified'), False),
        (('imported_distributions', 'cryptography'), '46.0.3'),
        (('blocked_modules_loaded',), ['greenlet']),
        (('sources', probe.SOURCE_FILES[0], 'sha256'), 'c' * 64),
        (('all_extensions', '_cffi_backend', 'sha256'), 'c' * 64),
        (('all_extensions', 'bcrypt._bcrypt', 'file'), 'host.so'),
    ]:
        bad = json.loads(json.dumps(fake))
        target = bad
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        with pytest.raises(ValueError):
            probe.validate_report(bad)
    bad = json.loads(json.dumps(fake))
    bad['sources']['wrong/path'] = bad['sources'].pop(probe.SOURCE_FILES[0])
    with pytest.raises(ValueError):
        probe.validate_report(bad)


def test_product_mode_reaches_only_private_vm_controller(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, 'PRODUCT', True)
    work = tmp_path / 'run'
    work.mkdir()
    apk = tmp_path / 'probe.apk'
    apk.write_bytes(b'synthetic')
    command = probe.bwrap_command(work, apk)
    assert command[-2:] == ['--inside', '--product']
    assert '--unshare-net' in command and '--clearenv' in command
    pairs = [command[i + 1 : i + 3] for i, value in enumerate(command[:-1]) if value == '--ro-bind']
    assert [str(work / 'product-binding.json'), '/opt/product-binding.json'] in pairs
    assert '/opt/product-binding.json' not in [
        command[i + 2] for i, value in enumerate(command[:-2]) if value == '--bind'
    ]


def test_runtime_sandbox_mounts_only_owned_inputs_readonly(tmp_path):
    work = tmp_path / 'run'
    work.mkdir()
    apk = tmp_path / 'probe.apk'
    apk.write_bytes(b'synthetic apk')
    command = probe.bwrap_command(work, apk)
    assert command.count('--clearenv') == 1
    assert command.count('--unshare-net') == command.count('--unshare-pid') == 1
    assert command.count('--dev-bind') == 1
    assert command.count('--bind') == 1
    assert command[command.index('--bind') + 1 : command.index('--bind') + 3] == [str(work), '/work']
    assert '--ro-bind' in command
    readonly_pairs = [command[i + 1 : i + 3] for i, value in enumerate(command[:-1]) if value == '--ro-bind']
    assert [str(apk), '/opt/probe.apk'] in readonly_pairs
    assert [str(probe.base.__file__), '/opt/emulator_probe.py'] in readonly_pairs
    assert [str(probe.__file__), '/opt/runtime_emulator_probe.py'] in readonly_pairs
    assert '/sys' not in command and '/dev/bus/usb' not in command
    assert not any('ADB_VENDOR_KEYS' in item or item == 'HOME' for item in command)
    assert command[-4:] == ['/usr/bin/python3', '-B', '/opt/runtime_emulator_probe.py', '--inside']


def test_plan_is_default_and_never_starts_process(monkeypatch, capsys):
    monkeypatch.setattr(probe.sys, 'argv', ['runtime_emulator_probe.py'])
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail('unexpected process'))
    assert probe.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'plan_only' and result['no_emulator_started']


def test_sha_mismatch_is_rejected_before_host_preflight(tmp_path, monkeypatch):
    apk = tmp_path / 'probe.apk'
    apk.write_bytes(b'APK')
    monkeypatch.setattr(probe.base, 'host_resources', lambda: pytest.fail('preflight must not run'))
    with pytest.raises(ValueError, match='SHA-256'):
        probe.run(apk, '0' * 64)


def test_symlink_apk_is_rejected(tmp_path):
    actual = tmp_path / 'actual.apk'
    actual.write_bytes(b'APK')
    alias = tmp_path / 'alias.apk'
    alias.symlink_to(actual)
    with pytest.raises(ValueError, match='Symlink'):
        probe.run(alias, hashlib.sha256(b'APK').hexdigest())


def test_guest_callback_is_passed_to_reused_boot_controller(monkeypatch):
    sentinel = {'status': 'passed'}

    def fake_inside(after_boot=None):
        assert callable(after_boot)
        return {'booted': True, 'runtime_probe': after_boot()}

    monkeypatch.setattr(probe.base, 'inside', fake_inside)
    monkeypatch.setattr(probe, 'after_boot', lambda: sentinel)
    assert probe.inside()['runtime_probe'] == sentinel


def test_apk_abi_check_rejects_wrong_native_bundle_before_vm(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.base, 'host_resources', lambda: pytest.fail('VM preflight must not run'))
    for name, architecture in [('lib/arm64-v8a/libpython3.13.so', 183), ('lib/x86_64/libpython3.13.so', 183)]:
        apk = tmp_path / str(architecture + len(name))
        header = bytearray(20)
        header[:6] = b'\x7fELF\x02\x01'
        header[18:20] = architecture.to_bytes(2, 'little')
        with zipfile.ZipFile(apk, 'w') as archive:
            archive.writestr(name, header)
        with pytest.raises(ValueError, match='ABI|Architektur'):
            probe.run(apk, probe.sha256(apk))


def test_apk_abi_check_accepts_actual_x86_64_headers(tmp_path):
    apk = tmp_path / 'probe.apk'
    header = bytearray(20)
    header[:6] = b'\x7fELF\x02\x01'
    header[18:20] = (62).to_bytes(2, 'little')
    with zipfile.ZipFile(apk, 'w') as archive:
        archive.writestr('lib/x86_64/libpython3.13.so', header)
        archive.writestr('lib/x86_64/libmain.so', header)
    probe.inspect_apk(apk)


def test_p4a_tar_named_as_shared_library_validates_embedded_abi(tmp_path):
    for architecture in (62, 183):
        outer = bytearray(20)
        outer[:6] = b'\x7fELF\x02\x01'
        outer[18:20] = (62).to_bytes(2, 'little')
        inner = bytearray(outer)
        inner[18:20] = architecture.to_bytes(2, 'little')
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode='w:gz') as bundle:
            info = tarfile.TarInfo('_python_bundle/site-packages/pydantic_core/_pydantic_core.so')
            info.size = len(inner)
            bundle.addfile(info, io.BytesIO(inner))
        apk = tmp_path / f'probe-{architecture}.apk'
        with zipfile.ZipFile(apk, 'w') as archive:
            archive.writestr('lib/x86_64/libpython3.13.so', outer)
            archive.writestr('lib/x86_64/libpybundle.so', payload.getvalue())
        if architecture == 62:
            probe.inspect_apk(apk)
        else:
            with pytest.raises(ValueError, match='Architektur'):
                probe.inspect_apk(apk)


def test_product_apk_binds_complete_native_members(tmp_path):
    header = bytearray(20)
    header[:6] = b'\x7fELF\x02\x01'
    header[18:20] = (62).to_bytes(2, 'little')
    members = {
        'bcrypt/_bcrypt.abi3.so': bytes(header) + b'bcrypt',
        '_cffi_backend.so': bytes(header) + b'cffi',
        'cryptography/hazmat/bindings/_rust.abi3.so': bytes(header) + b'rust',
        'pydantic_core/_pydantic_core.so': bytes(header) + b'pydantic',
    }
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w:gz') as bundle:
        for name, data in members.items():
            info = tarfile.TarInfo('_python_bundle/site-packages/' + name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    apk = tmp_path / 'product.apk'
    with zipfile.ZipFile(apk, 'w') as archive:
        archive.writestr('lib/x86_64/libpython3.13.so', header)
        archive.writestr('lib/x86_64/libpybundle.so', payload.getvalue())
    bound = probe.inspect_apk(apk, product=True)
    for module, member in [
        ('bcrypt._bcrypt', 'bcrypt/_bcrypt.abi3.so'),
        ('_cffi_backend', '_cffi_backend.so'),
        ('cryptography.hazmat.bindings._rust', 'cryptography/hazmat/bindings/_rust.abi3.so'),
        ('pydantic_core._pydantic_core', 'pydantic_core/_pydantic_core.so'),
    ]:
        assert bound[module] == {
            'file': member.rsplit('/', 1)[-1],
            'sha256': hashlib.sha256(members[member]).hexdigest(),
        }
    missing = tmp_path / 'missing.apk'
    with zipfile.ZipFile(missing, 'w') as archive:
        archive.writestr('lib/x86_64/libpython3.13.so', header)
    with pytest.raises(ValueError, match='fehlen'):
        probe.inspect_apk(missing, product=True)


def test_product_provenance_requires_exact_hash_and_all_sources(tmp_path):
    path = tmp_path / 'provenance.json'
    path.write_text(json.dumps({'arch': 'x86_64', 'source_files': {name: 'a' * 64 for name in probe.SOURCE_FILES}}))
    digest = probe.sha256(path)
    assert probe.read_provenance(path, digest) == {name: 'a' * 64 for name in probe.SOURCE_FILES}
    with pytest.raises(ValueError, match='SHA-256'):
        probe.read_provenance(path, '0' * 64)
    path.write_text(json.dumps({'arch': 'x86_64', 'source_files': {'wrong/path': 'a' * 64}}))
    with pytest.raises(ValueError, match='Provenienz'):
        probe.read_provenance(path, probe.sha256(path))
