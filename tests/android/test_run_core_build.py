import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import run_core_build as p


def test_plan_never_mutates_or_starts_build(monkeypatch, capsys):
    monkeypatch.setattr('sys.argv', ['run_core_build.py'])
    monkeypatch.setattr(p, 'build', lambda *_: pytest.fail('Unexpected build'))
    assert p.main() == 0
    assert json.loads(capsys.readouterr().out)['no_build_started']


def test_plan_pins_and_sdkmanager_guard():
    argv = p._p4a_args()
    assert '--arch=arm64-v8a' in argv and '--ndk-api=21' in argv and '--android-api=35' in argv
    assert any('python3==3.13.4,hostpython3==3.13.4' in x and 'pydantic-core==2.50.4' in x for x in argv)
    assert any('six==1.17.0' in x for x in argv)
    avd = str(p.SDK / 'cmdline-tools/latest/bin/avdmanager')
    assert not p._allow_exec(avd, [avd, 'list', 'target'])
    assert not p._allow_exec(avd, [avd, 'create', 'avd'])
    assert not p._allow_exec('/any/sdkmanager', ['/any/sdkmanager', '--licenses'])
    assert not p._allow_exec('/any/adb', ['/any/adb', 'devices'])
    assert p._allow_exec('/usr/bin/make', ['/usr/bin/make'])


def test_sdk_audit_covers_python_exec_paths():
    bad = '/other/sdkmanager'
    for event in ('subprocess.Popen', 'os.exec', 'os.posix_spawn'):
        with pytest.raises(PermissionError):
            p._audit_exec(event, (bad, [bad, '--licenses'], None))
    with pytest.raises(PermissionError):
        p._audit_exec('os.spawn', (0, bad, [bad, '--licenses'], None))
    with pytest.raises(PermissionError):
        p._audit_exec('os.system', (b'sdkmanager --licenses',))
    avd = str(p.SDK / 'cmdline-tools/latest/bin/avdmanager')
    with pytest.raises(PermissionError):
        p._audit_exec('os.exec', (avd, [avd, 'list', 'target'], {}))
    with pytest.raises(PermissionError):
        p._audit_exec('os.exec', (avd, [avd, 'create', 'avd'], {}))


def test_sdk_layout_is_relative_and_checks_existing_targets(tmp_path, monkeypatch):
    core = tmp_path / 'core'
    core.mkdir()
    toolchain = core / 'toolchain'
    extracted = toolchain / 'extracted'
    for relative in p.SDK_MAP.values():
        (extracted / relative).mkdir(parents=True)
    monkeypatch.setattr(p, 'CORE', core)
    monkeypatch.setattr(p, 'TOOLCHAIN', toolchain)
    monkeypatch.setattr(p, 'SDK', core / 'sdk')
    p._sdk_layout()
    for name, relative in p.SDK_MAP.items():
        link = p.SDK / name
        assert link.is_symlink() and not os.path.isabs(os.readlink(link))
        assert link.resolve() == (extracted / relative).resolve()
    p._sdk_layout()
    (p.SDK / 'platforms/android-35').unlink()
    (p.SDK / 'platforms/android-35').symlink_to(tmp_path)
    with pytest.raises(ValueError):
        p._sdk_layout()


def test_foreign_native_directory_rejected(tmp_path, monkeypatch):
    native = tmp_path / 'native'
    native.mkdir()
    (native / 'keep').write_text('sentinel')
    monkeypatch.setattr(p, 'NATIVE', native)
    with pytest.raises(ValueError):
        p._native_dir()
    assert (native / 'keep').read_text() == 'sentinel'


def test_host_version_and_xdg_environment(monkeypatch, tmp_path):
    host = tmp_path / 'host-env'
    sysroot = tmp_path / 'rust'
    (sysroot / 'bin').mkdir(parents=True)
    for name in ('cargo', 'rustc'):
        (sysroot / 'bin' / name).touch()
    (sysroot / 'lib/rustlib/aarch64-linux-android/lib').mkdir(parents=True)
    (sysroot / 'lib/rustlib/aarch64-linux-android/lib/libstd-synthetic.rlib').touch()
    for name in ('xdg-data', 'xdg-state', 'tmp', 'bin'):
        (host / 'host-python' / name).mkdir(parents=True)
    (host / 'host-python/bin/rustup').touch()
    (host / 'host/bin').mkdir(parents=True)
    for name in ('autoconf', 'automake', 'autoreconf', 'libtool', 'libtoolize', 'm4'):
        (host / 'host/bin' / name).touch()
    python = tmp_path / 'python'
    python.touch()
    monkeypatch.setattr(p, 'HOST', host)
    monkeypatch.setattr(p, 'PYTHON', python)
    monkeypatch.setattr(
        p.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout='Python 3.13.4\n', stderr='')
    )
    _, env = p._check_host(sysroot)
    assert all(k not in env for k in ('HOME', 'CODEX_HOME', 'HTTP_PROXY', 'HTTPS_PROXY'))
    assert all(Path(env[k]).is_relative_to(host) for k in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'TMPDIR', 'CARGO_HOME'))
    assert env['CARGO_BUILD_JOBS'] == '4' and env['MAKEFLAGS'] == '-j4'


def test_source_pin_mismatch_rejected(tmp_path, monkeypatch):
    pins = tmp_path / 'prepared-build-pins.json'
    pins.write_text(json.dumps({'p4a': {'pin': {'commit': 'wrong'}}}))
    monkeypatch.setattr(p, 'PACKAGING_PINS', None)
    monkeypatch.setattr(p.provision, 'BUILD_PINS', pins)
    with pytest.raises(ValueError, match='Quellpin'):
        p._check_sources()


def test_local_sdk_target_from_bound_platform_only(tmp_path, monkeypatch):
    core = tmp_path / 'core'
    core.mkdir()
    toolchain = core / 'toolchain'
    extracted = toolchain / 'extracted'
    for relative in p.SDK_MAP.values():
        (extracted / relative).mkdir(parents=True)
    platform = extracted / p.SDK_MAP['platforms/android-35']
    (platform / 'android.jar').write_bytes(b'synthetic')
    (platform / 'source.properties').write_text('Pkg.Revision=2\nAndroidVersion.ApiLevel=35\n')
    monkeypatch.setattr(p, 'CORE', core)
    monkeypatch.setattr(p, 'TOOLCHAIN', toolchain)
    monkeypatch.setattr(p, 'SDK', core / 'sdk')
    p._sdk_layout()
    assert p._local_sdk_apis(p.SDK) == [35]
    (platform / 'source.properties').write_text('AndroidVersion.ApiLevel=34\n')
    with pytest.raises(ValueError):
        p._local_sdk_apis(p.SDK)
    with pytest.raises(ValueError):
        p._local_sdk_apis(tmp_path)


def test_failed_attempt_archived_exactly_and_refuses_running(tmp_path, monkeypatch):
    native = tmp_path / 'native'
    native.mkdir()
    log = native / 'build.log'
    receipt = native / 'build-receipt.json'
    log.write_bytes(b'exact old log\x00')
    old_receipt = json.dumps({'status': 'failed', 'exit_code': 1, 'pid': 777777}).encode()
    receipt.write_bytes(old_receipt)
    monkeypatch.setattr(p, 'NATIVE', native)
    monkeypatch.setattr(p.os, 'kill', lambda *_: (_ for _ in ()).throw(ProcessLookupError()))
    result = p._archive_failed_attempt()
    archived = native / 'attempts/001'
    assert (archived / 'build.log').read_bytes() == b'exact old log\x00'
    assert (archived / 'build-receipt.json').read_bytes() == old_receipt
    assert result['log_sha256'] == p._sha(archived / 'build.log')
    assert result['receipt_sha256'] == p._sha(archived / 'build-receipt.json')
    assert not log.exists() and not receipt.exists()
    log.write_text('running')
    receipt.write_text(json.dumps({'status': 'failed', 'exit_code': 1, 'pid': 123}))
    monkeypatch.setattr(p.os, 'kill', lambda *_: None)
    with pytest.raises(ValueError, match='aktiv'):
        p._archive_failed_attempt()
    assert log.read_text() == 'running' and not (native / 'attempts/002').exists()


@pytest.mark.parametrize('status,code', [('running', 1), ('succeeded', 0), ('failed', 0), ('failed', True)])
def test_reject_retry_for_nonfailed_terminal_receipt(tmp_path, monkeypatch, status, code):
    native = tmp_path / 'native'
    native.mkdir()
    (native / 'build.log').write_text('unchanged')
    (native / 'build-receipt.json').write_text(json.dumps({'status': status, 'exit_code': code, 'pid': 123}))
    monkeypatch.setattr(p, 'NATIVE', native)
    with pytest.raises(ValueError):
        p._archive_failed_attempt()
    assert (native / 'build.log').read_text() == 'unchanged'
    assert not (native / 'attempts').exists()


def test_retry_flag_requires_explicit_build(monkeypatch):
    monkeypatch.setattr('sys.argv', ['run_core_build.py', '--retry-failed'])
    with pytest.raises(SystemExit) as exc:
        p.main()
    assert exc.value.code == 2


def test_retry_cannot_run_while_lock_is_held(tmp_path, monkeypatch):
    import fcntl

    native = tmp_path / 'native'
    native.mkdir()
    log = native / 'build.log'
    receipt = native / 'build-receipt.json'
    log.write_bytes(b'original')
    receipt.write_text(json.dumps({'status': 'failed', 'exit_code': 1, 'pid': 999999}))
    monkeypatch.setattr(p, 'NATIVE', native)
    for name in ('_check_paths', '_sdk_layout', '_native_dir'):
        monkeypatch.setattr(p, name, lambda *args: None)
    monkeypatch.setattr(p, '_check_host', lambda *args: (tmp_path, {}))
    monkeypatch.setattr(p, '_check_sources', lambda: {})
    monkeypatch.setattr(p, '_android_recipe_wheels', lambda: (tmp_path, {}))
    monkeypatch.setattr(p, '_verified_inputs', lambda: {})
    fd = os.open(native / '.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            p.build(tmp_path, retry_failed=True)
        assert log.read_bytes() == b'original' and receipt.is_file()
        assert not (native / 'attempts').exists()
    finally:
        os.close(fd)


def test_x86_uses_separate_native_storage_and_child_args(tmp_path, monkeypatch):
    monkeypatch.setattr(p, 'CORE', tmp_path)
    old_arm = tmp_path / 'native'
    old_arm.mkdir()
    marker = old_arm / 'arm-sentinel'
    marker.write_text('preserve')
    monkeypatch.setattr(p, 'NATIVE', old_arm)
    assert p._native_for('arm64-v8a') == old_arm
    assert p._native_for('x86_64') == tmp_path / 'native-x86_64'
    args = p._p4a_args('x86_64')
    assert '--arch=x86_64' in args and '--arch=arm64-v8a' not in args
    assert '--storage-dir=' + str(tmp_path / 'native-x86_64/p4a') in args
    p._native_dir(p._native_for('x86_64'))
    assert marker.read_text() == 'preserve'
    assert set(x.name for x in old_arm.iterdir()) == {'arm-sentinel'}


def test_per_job_guard_does_not_use_existing_host_guard(tmp_path):
    rust = tmp_path / 'rust'
    for target in p.ARCH_TARGETS.values():
        target_dir = rust / 'lib/rustlib' / target / 'lib'
        target_dir.mkdir(parents=True)
        (target_dir / 'libstd-synthetic.rlib').write_bytes(b'x')
    native = tmp_path / 'native-x86_64'
    native.mkdir()
    env = {'PATH': '/usr/bin:/bin'}
    guard = p._job_guard(native, rust, 'x86_64-linux-android', env)
    assert env['PATH'].split(os.pathsep)[0] == str(native / 'bin')
    assert subprocess.run([str(guard), 'target', 'add', 'x86_64-linux-android']).returncode == 0
    assert subprocess.run([str(guard), 'target', 'add', 'aarch64-linux-android']).returncode != 0


def test_source_drift_checks_both_live_and_snapshot(tmp_path):
    original = tmp_path / 'source'
    original.write_bytes(b'original')
    copy = tmp_path / 'snapshot'
    copy.write_bytes(b'original')
    record = {str(original): {'sha256': p._sha(original), 'archived': str(copy)}}
    assert p._source_drift(record) == []
    original.write_bytes(b'changed')
    assert p._source_drift(record) == [str(original)]
    original.write_bytes(b'original')
    copy.write_bytes(b'changed')
    assert p._source_drift(record) == [str(original)]


def test_x86_child_receipt_and_postbuild_drift_fail_closed(tmp_path, monkeypatch):
    core = tmp_path / 'core'
    core.mkdir()
    arm = core / 'native'
    arm.mkdir()
    (arm / 'keep').write_text('arm unchanged')
    monkeypatch.setattr(p, 'CORE', core)
    monkeypatch.setattr(p, 'NATIVE', arm)
    monkeypatch.setattr(p, '_check_paths', lambda *a: None)
    monkeypatch.setattr(p, '_check_host', lambda *a: (tmp_path, {'PATH': '/usr/bin:/bin'}))
    monkeypatch.setattr(p, '_check_sources', lambda: {})
    monkeypatch.setattr(p, '_android_recipe_wheels', lambda: (tmp_path, {}))
    monkeypatch.setattr(p, '_verified_inputs', lambda: {})
    monkeypatch.setattr(p, '_sdk_layout', lambda: None)
    source = tmp_path / 'source'
    source.write_bytes(b'initial')
    archived = tmp_path / 'archived'
    archived.write_bytes(b'initial')
    snapshot = {str(source): {'sha256': p._sha(source), 'archived': str(archived)}}
    monkeypatch.setattr(p, '_snapshot_sources', lambda *a: snapshot)
    guard = tmp_path / 'guard'
    guard.write_bytes(b'guard')
    monkeypatch.setattr(p, '_job_guard', lambda *a: guard)
    seen = []

    class FakeProcess:
        pid = 123456

        def wait(self):
            source.write_bytes(b'changed')
            return 0

    def start(command, **kwargs):
        seen.append(command)
        return FakeProcess()

    monkeypatch.setattr(p.subprocess, 'Popen', start)
    assert p.build(tmp_path, arch='x86_64') == 1
    report = json.loads((core / 'native-x86_64/build-receipt.json').read_text())
    assert report['status'] == 'failed' and report['process_exit_code'] == 0
    assert report['source_drift'] == [str(source)] and report['arch'] == 'x86_64'
    assert seen[0][-2:] == ['--arch', 'x86_64']
    assert (arm / 'keep').read_text() == 'arm unchanged'
