#!/usr/bin/env python3
"""Plan or run one disposable, isolated AOSP emulator probe.

No physical devices, host ADB server, user profiles, external network or MyAI
runtime are mounted. Default is a read-only plan; VM boot is explicitly opted in.
This controller neither installs nor starts an APK.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

INSIDE = '--inside' in sys.argv
ROOT = Path(__file__).resolve().parents[3] if not INSIDE else Path('/not-mounted')
CORE = ROOT / '.work/android/core-build'
TOOLS = CORE / 'emulator-tools'
PLATFORM = ROOT / '.work/android/platform-tools'
PLATFORM_ZIP = ROOT / '.work/android/platform-tools-linux.zip'
PLATFORM_SHA256 = 'd230f13842f60f782a8645f9c813f8f845bf36089ea7289f28c48f17979313f1'
BWRAP = '/usr/bin/bwrap'
SERIAL = 'emulator-5554'
PORT = '5039'
RUN_MARKER = '.myai-emulator-run-v1'


def hash_file(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as src:
        while chunk := src.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def no_symlinks(path):
    path = Path(os.path.abspath(path))
    if any(x.is_symlink() for x in (*reversed(path.parents), path)):
        raise ValueError('Symlink im Pfad nicht erlaubt')
    return path


def verify_platform(archive=PLATFORM_ZIP, directory=PLATFORM):
    """Bind all extracted ADB package files to the previously recorded ZIP."""
    archive, directory = no_symlinks(archive), no_symlinks(directory)
    if not archive.is_file() or hash_file(archive) != PLATFORM_SHA256:
        raise ValueError('Platform-Tools-Archiv stimmt nicht')
    expected = set()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = Path(info.filename).parts
            if len(parts) < 2 or parts[0] != 'platform-tools' or '..' in parts or info.filename.startswith('/'):
                raise ValueError('Ungültiger Platform-Tools-Archivpfad')
            rel = Path(*parts[1:])
            expected.add(rel.as_posix())
            target = no_symlinks(directory / rel)
            if not target.is_file() or target.stat().st_size != info.file_size:
                raise ValueError('Platform-Tools-Datei fehlt oder ist verändert')
            with zf.open(info) as source, target.open('rb') as saved:
                while True:
                    a, b = source.read(1024 * 1024), saved.read(1024 * 1024)
                    if a != b:
                        raise ValueError('Platform-Tools-Datei stimmt nicht')
                    if not a:
                        break
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob('*') if p.is_file()}
    if actual != expected or not os.access(directory / 'adb', os.X_OK):
        raise ValueError('Platform-Tools-Bestand stimmt nicht')
    return hash_file(directory / 'adb')


def verify_inputs():
    import provision_emulator as pe
    import provision_toolchain as pt

    no_symlinks(TOOLS)
    expected = {'format': 'myai-emulator-tools-v1', 'pin_sha256': pe._pin_digest()}
    marker = no_symlinks(TOOLS / pe.MARKER)
    if not marker.is_file() or json.loads(marker.read_text()) != expected:
        raise ValueError('Emulator-Cache nicht gebunden')
    details = {}
    for name, item in pe.read_plan().items():
        archive = no_symlinks(TOOLS / 'archives' / Path(pe.PACKAGES[name]['path']).name)
        extracted = no_symlinks(TOOLS / 'extracted' / name)
        sha = pt._hash_file(archive, item['bytes'], item['sha1_publisher'])
        if not sha or not pt._verify_extraction(extracted, sha, archive):
            raise ValueError('Emulator-Archiv oder Inhalt verändert: ' + name)
        details[name] = sha
    details['adb_sha256'] = verify_platform()
    return details


def host_resources():
    if not Path(BWRAP).is_file() or not os.access('/dev/kvm', os.R_OK | os.W_OK):
        raise RuntimeError('Sandbox oder KVM nicht verfügbar')
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 0)
    if cpus < 2:
        raise RuntimeError('Mindestens zwei verfügbare CPUs nötig')
    free_disk = shutil.disk_usage(CORE).free
    if free_disk < 8 * 1024**3:
        raise RuntimeError('Zu wenig Speicherplatz für den Emulator')
    values = {
        line.split(':', 1)[0]: line.split(':', 1)[1].strip()
        for line in Path('/proc/meminfo').read_text().splitlines()
        if ':' in line
    }
    available = int(values['MemAvailable'].split()[0]) * 1024
    if available < 3 * 1024**3:
        raise RuntimeError('Zu wenig verfügbarer Hauptspeicher für den Emulator')
    cgroup_headroom = None
    try:
        raw = Path('/sys/fs/cgroup/memory.max').read_text().strip()
        if raw != 'max':
            cgroup_headroom = int(raw) - int(Path('/sys/fs/cgroup/memory.current').read_text().strip())
            if cgroup_headroom < 3 * 1024**3:
                raise RuntimeError('Zu wenig freier cgroup-Speicher für den Emulator')
    except FileNotFoundError:
        pass
    return {
        'available_cpus': cpus,
        'available_memory_bytes': available,
        'cgroup_memory_headroom': cgroup_headroom,
        'vcpu': 2,
        'ram_mb': 2048,
        'free_disk_bytes': free_disk,
    }


def bwrap_command(work):
    command = [
        BWRAP,
        '--unshare-user',
        '--unshare-pid',
        '--unshare-net',
        '--unshare-ipc',
        '--unshare-uts',
        '--die-with-parent',
        '--new-session',
        '--ro-bind',
        '/usr',
        '/usr',
        '--ro-bind',
        '/bin',
        '/bin',
        '--ro-bind',
        '/lib',
        '/lib',
        '--ro-bind',
        '/lib64',
        '/lib64',
        '--proc',
        '/proc',
        '--dev',
        '/dev',
        '--dev-bind',
        '/dev/kvm',
        '/dev/kvm',
        '--tmpfs',
        '/tmp',
        '--dir',
        '/home',
        '--dir',
        '/root',
        '--dir',
        '/run',
        '--dir',
        '/work',
        '--bind',
        str(work),
        '/work',
        '--dir',
        '/etc',
        '--ro-bind',
        str(work / 'passwd'),
        '/etc/passwd',
        '--ro-bind',
        str(work / 'group'),
        '/etc/group',
        '--dir',
        '/opt',
        '--ro-bind',
        str(TOOLS / 'extracted/emulator_linux_x64/emulator'),
        '/opt/emulator',
        '--ro-bind',
        str(TOOLS / 'extracted/api35_default_x86_64/x86_64'),
        '/opt/image',
        '--ro-bind',
        str(PLATFORM),
        '/opt/platform-tools',
        '--ro-bind',
        str(Path(__file__).resolve()),
        '/opt/controller.py',
    ]
    command += [
        '--clearenv',
        '--setenv',
        'PATH',
        '/usr/bin:/bin',
        '--setenv',
        'LANG',
        'C.UTF-8',
        '--setenv',
        'ANDROID_AVD_HOME',
        '/work/avd',
        '--setenv',
        'ANDROID_USER_HOME',
        '/work/android-user',
        '--setenv',
        'ANDROID_ADB_SERVER_PORT',
        PORT,
        '--setenv',
        'QT_QPA_PLATFORM',
        'offscreen',
        '--chdir',
        '/work',
        '/usr/bin/python3',
        '-B',
        '/opt/controller.py',
        '--inside',
    ]
    return command


def prepare_work(base):
    base = no_symlinks(base)
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = base / RUN_MARKER
    if marker.is_symlink():
        raise ValueError('Ungültiger Arbeitsbereich')
    if not marker.exists():
        if any(base.iterdir()):
            raise ValueError('Fremder Arbeitsbereich')
        marker.write_text('myai-emulator-runs-v1\n')
    elif marker.read_text() != 'myai-emulator-runs-v1\n':
        raise ValueError('Arbeitsmarkierung stimmt nicht')
    work = Path(tempfile.mkdtemp(prefix='run-', dir=base))
    for name in ('avd', 'android-user', 'account-home'):
        (work / name).mkdir(mode=0o700)
    avd = work / 'avd/myai.avd'
    avd.mkdir()
    (work / 'avd/myai.ini').write_text(
        'avd.ini.encoding=UTF-8\npath=/work/avd/myai.avd\npath.rel=avd/myai.avd\ntarget=android-35\n'
    )
    (avd / 'config.ini').write_text(
        'AvdId=myai\nabi.type=x86_64\nhw.cpu.arch=x86_64\nhw.cpu.ncore=2\nhw.ramSize=2048\nhw.gpu.enabled=yes\nhw.gpu.mode=swiftshader_indirect\nimage.sysdir.1=/opt/image/\ntag.id=default\n'
    )
    (work / 'passwd').write_text(f'myai:x:{os.getuid()}:{os.getgid()}:Synthetic:/work/account-home:/bin/sh\n')
    (work / 'group').write_text(f'myai:x:{os.getgid()}:\n')
    return work


def _loopback_up():
    import fcntl
    import socket
    import struct

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        request = struct.pack('16sh14s', b'lo', 0, b'')
        flags = struct.unpack('16sh14s', fcntl.ioctl(sock.fileno(), 0x8913, request))[1]
        if not flags & 1:
            fcntl.ioctl(sock.fileno(), 0x8914, struct.pack('16sh14s', b'lo', flags | 1, b''))


def _stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def _check_inside():
    import socket

    if (
        Path('/dev/bus/usb').exists()
        or Path('/sys').exists()
        or not Path('/dev/kvm').exists()
        or not Path('/work/passwd').is_file()
        or os.environ.get('ANDROID_ADB_SERVER_PORT') != PORT
    ):
        raise RuntimeError('Isolationsbedingungen fehlen')
    _loopback_up()
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise RuntimeError('Privates Netzwerk enthält unerwartete Schnittstellen')


def _wait_adb(process):
    import socket

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('Isolierter ADB-Server beendet')
        try:
            with socket.create_connection(('127.0.0.1', int(PORT)), timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise TimeoutError('Isolierter ADB-Server nicht bereit')


def inside(after_boot=None):
    _check_inside()
    emu = adb = None
    result = {'serial': SERIAL, 'booted': False}
    try:
        with open('/work/adb.log', 'wb') as adblog, open('/work/emulator.log', 'wb') as emulog:
            adb = subprocess.Popen(
                ['/opt/platform-tools/adb', '-P', PORT, 'server', 'nodaemon'], stdout=adblog, stderr=subprocess.STDOUT
            )
            _wait_adb(adb)
            emu = subprocess.Popen(
                [
                    '/opt/emulator/emulator',
                    '-avd',
                    'myai',
                    '-sysdir',
                    '/opt/image',
                    '-datadir',
                    '/work/avd/myai.avd',
                    '-port',
                    '5554',
                    '-no-window',
                    '-no-audio',
                    '-no-snapshot',
                    '-no-boot-anim',
                    '-gpu',
                    'swiftshader_indirect',
                    '-cores',
                    '2',
                    '-memory',
                    '2048',
                ],
                stdout=emulog,
                stderr=subprocess.STDOUT,
            )
            deadline = time.monotonic() + 480

            def prop(name):
                return subprocess.run(
                    ['/opt/platform-tools/adb', '-P', PORT, '-s', SERIAL, 'shell', 'getprop', name],
                    capture_output=True,
                    text=True,
                    timeout=8,
                ).stdout.strip()

            while time.monotonic() < deadline:
                if emu.poll() is not None or adb.poll() is not None:
                    raise RuntimeError('Emulator oder isolierter ADB-Server beendet')
                if prop('sys.boot_completed') == '1':
                    break
                time.sleep(2)
            else:
                raise TimeoutError('Emulator-Bootzeit überschritten')
            sdk, abi = prop('ro.build.version.sdk'), prop('ro.product.cpu.abi')
            if sdk != '35' or abi != 'x86_64':
                raise RuntimeError('Emulator-SDK oder ABI stimmen nicht')
            result.update(booted=True, sdk=sdk, abi=abi)
            listed = subprocess.run(
                ['/opt/platform-tools/adb', '-P', PORT, 'devices'],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            devices = [
                line.split()
                for line in listed.stdout.splitlines()
                if line.strip() and not line.startswith('List of devices') and not line.startswith('*')
            ]
            if devices != [[SERIAL, 'device']]:
                raise RuntimeError('Isolierter ADB-Server meldet unerwartete Geräte')
            result['private_devices'] = [SERIAL]
            if after_boot is not None:
                # Optional synthetic runtime check in this same private VM.
                # Default boot-only controller still installs/starts no APK.
                result['runtime_probe'] = after_boot()

    finally:
        _stop(emu)
        _stop(adb)
    return result


def main():
    if INSIDE:
        try:
            print(json.dumps(inside(), ensure_ascii=False))
            return 0
        except Exception as exc:
            print(json.dumps({'error': str(exc)}, ensure_ascii=False))
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--boot-probe', action='store_true')
    args = parser.parse_args()
    if not args.boot_probe:
        print(
            json.dumps(
                {
                    'status': 'plan_only',
                    'serial': SERIAL,
                    'private_adb_port': PORT,
                    'cpu': 2,
                    'ram_mb': 2048,
                    'sources': [
                        'https://developer.android.com/studio/run/emulator-commandline',
                        'https://developer.android.com/tools/adb',
                    ],
                    'no_emulator_started': True,
                },
                indent=2,
            )
        )
        return 0
    try:
        resources = host_resources()
        inputs = verify_inputs()
        work = prepare_work(CORE / 'emulator-runs')
        result = subprocess.run(
            bwrap_command(work), capture_output=True, text=True, timeout=600, env={'PATH': '/usr/bin:/bin'}
        )
        report = {
            'exit_code': result.returncode,
            'stdout': result.stdout[-10000:],
            'stderr': result.stderr[-10000:],
            'resources': resources,
            'inputs': inputs,
            'work': str(work),
            'sandbox': 'bwrap private user/pid/net/ipc/uts; no USB/sysfs',
        }
        (work / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if result.returncode == 0 else 1
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired, zipfile.BadZipFile) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
