import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import emulator_probe as probe


def test_bwrap_binds_only_public_inputs_and_private_work(tmp_path):
    work = tmp_path / 'run'
    work.mkdir()
    command = probe.bwrap_command(work)
    assert command.count('--unshare-net') == command.count('--unshare-pid') == 1
    assert command.count('--dev-bind') == 1
    dev = command.index('--dev-bind')
    assert command[dev + 1 : dev + 3] == ['/dev/kvm', '/dev/kvm']
    assert '/sys' not in command and '/dev/bus/usb' not in command
    assert command.count('--bind') == 1
    bind = command.index('--bind')
    assert command[bind + 1 : bind + 3] == [str(work), '/work']
    assert '--clearenv' in command and 'HOME' not in command and 'ADB_VENDOR_KEYS' not in command
    assert command[-4:] == ['/usr/bin/python3', '-B', '/opt/controller.py', '--inside']
    assert '/opt/platform-tools' in command and '/opt/image' in command
    assert '/opt/probe-debug.apk' not in command


def test_plan_does_not_launch_process(monkeypatch, capsys):
    monkeypatch.setattr(probe.sys, 'argv', ['emulator_probe.py'])
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail('unexpected process'))
    assert probe.main() == 0
    assert json.loads(capsys.readouterr().out)['no_emulator_started']


def test_private_work_requires_marker_and_refuses_symlink(tmp_path):
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    (foreign / 'file').write_text('untouched')
    with pytest.raises(ValueError):
        probe.prepare_work(foreign)
    alias = tmp_path / 'alias'
    alias.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError):
        probe.prepare_work(alias)
    work = probe.prepare_work(tmp_path / 'owned')
    assert work.parent == tmp_path / 'owned'
    assert (work / 'passwd').read_text().startswith('myai:')
    config = (work / 'avd/myai.avd/config.ini').read_text()
    assert 'hw.cpu.ncore=2' in config and 'hw.ramSize=2048' in config
    assert 'image.sysdir.1=/opt/image/' in config
    assert (foreign / 'file').read_text() == 'untouched'


class FakeProcess:
    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.finished = False
        self.terminated = False

    def poll(self):
        return 0 if self.finished else None

    def terminate(self):
        self.terminated = True
        self.finished = True

    def wait(self, timeout):
        return 0

    def kill(self):
        self.finished = True


def test_inside_exact_serial_properties_and_cleanup(monkeypatch):
    monkeypatch.setattr(probe, '_check_inside', lambda: None)
    monkeypatch.setattr(probe, '_wait_adb', lambda p: None)
    processes = []
    commands = []

    def popen(argv, **kwargs):
        proc = FakeProcess(argv, **kwargs)
        processes.append(proc)
        return proc

    def run(argv, **kwargs):
        commands.append(argv)
        value = {'sys.boot_completed': '1', 'ro.build.version.sdk': '35', 'ro.product.cpu.abi': 'x86_64'}.get(argv[-1])
        if argv[-1] == 'devices':
            value = 'List of devices attached\nemulator-5554\tdevice\n'
        return SimpleNamespace(stdout=value, returncode=0)

    monkeypatch.setattr(probe.subprocess, 'Popen', popen)
    monkeypatch.setattr(probe.subprocess, 'run', run)
    monkeypatch.setattr('builtins.open', lambda *a, **k: io.BytesIO())
    result = probe.inside()
    assert result['booted'] and result['private_devices'] == ['emulator-5554']
    assert processes[0].argv == ['/opt/platform-tools/adb', '-P', '5039', 'server', 'nodaemon']
    assert all(p.terminated for p in processes)
    assert all(command[:3] == ['/opt/platform-tools/adb', '-P', '5039'] for command in commands)
    assert all(command[3:5] == ['-s', 'emulator-5554'] for command in commands if command[-1] != 'devices')
    assert {'-no-window', '-no-audio', '-no-snapshot', '-gpu', 'swiftshader_indirect'} <= set(processes[1].argv)


def test_unexpected_private_device_fails_and_cleans_up(monkeypatch):
    monkeypatch.setattr(probe, '_check_inside', lambda: None)
    monkeypatch.setattr(probe, '_wait_adb', lambda p: None)
    processes = []

    def popen(argv, **kwargs):
        p = FakeProcess(argv, **kwargs)
        processes.append(p)
        return p

    def run(argv, **kwargs):
        result = {
            'sys.boot_completed': '1',
            'ro.build.version.sdk': '35',
            'ro.product.cpu.abi': 'x86_64',
            'devices': 'List of devices attached\nemulator-5554\tdevice\nunknown\tdevice\n',
        }[argv[-1]]
        return SimpleNamespace(stdout=result, returncode=0)

    monkeypatch.setattr(probe.subprocess, 'Popen', popen)
    monkeypatch.setattr(probe.subprocess, 'run', run)
    monkeypatch.setattr('builtins.open', lambda *a, **k: io.BytesIO())
    with pytest.raises(RuntimeError, match='unerwartete Geräte'):
        probe.inside()
    assert all(p.terminated for p in processes)


def test_platform_archive_mismatch_fails_before_zip_read(tmp_path):
    archive = tmp_path / 'bad.zip'
    archive.write_bytes(b'not a zip')
    directory = tmp_path / 'dir'
    directory.mkdir()
    with pytest.raises(ValueError, match='Archiv'):
        probe.verify_platform(archive, directory)


def test_apk_argument_is_not_exposed(monkeypatch):
    monkeypatch.setattr(probe.sys, 'argv', ['emulator_probe.py', '--apk', '/tmp/anything.apk'])
    with pytest.raises(SystemExit) as exc:
        probe.main()
    assert exc.value.code == 2


def test_process_cleanup_escalates_only_own_handle():
    class Stubborn(FakeProcess):
        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            if not self.finished:
                raise subprocess.TimeoutExpired('synthetic', timeout)
            return 0

    proc = Stubborn(['synthetic'])
    probe._stop(proc)
    assert proc.terminated and proc.finished
