#!/usr/bin/env python3
"""Install a versioned MyAI desktop release for the current user."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import venv

from install_linux_desktop import install_entry
from runtime_docs import RUNTIME_DOCS


SOURCE = Path(__file__).resolve().parents[1]
MANIFEST = 'DESKTOP-RELEASE.json'
PAYLOAD_ROOTS = {
    '.github',
    'docs',
    'licenses',
    'myai',
    'platforms',
    'speech-binaries',
    'tests',
    'tools',
}
LINUX_SPEECH_BINARY = 'speech-binaries/whisper-cli-linux-x64'
LINUX_SPEECH_AVX2_BINARY = LINUX_SPEECH_BINARY + '-avx2'
ICON = 'myai/web/icons/myai.ico'
REQUIRED = {
    'run_myai.py',
    'requirements-demo.lock',
    'requirements-windows.lock',
    'requirements-brain-db.lock',
    'requirements-desktop-voice-linux.lock',
    'tools/install_desktop_release.py',
    'tools/install_windows_desktop.ps1',
    *RUNTIME_DOCS,
    'tools/prepare_memory_runtime.py',
    'tools/prepare_photo_faces.py',
    'tools/prepare_photo_runtime.py',
    'myai/app/server.py',
    'myai/app/boundary.py',
    'myai/app/background_once.py',
    'myai/app/briefing_schedule.py',
    'myai/app/desktop_background.py',
    'myai/app/runtime_instance.py',
    'myai/assistant.py',
    'myai/mail_accounts.py',
    'myai/mail_chat.py',
    'myai/mail_workflows.py',
    'myai/web_access.py',
    'myai/search_settings.py',
    'myai/deep_research_bridge.py',
    'myai/web/index.html',
    'myai/web/js/myaiAssistant.js',
    'myai/web/js/myaiMailWindow.js',
    'myai/web/js/myaiChatDocuments.js',
    'myai/web/js/myaiContext.js',
    'myai/web/js/myaiVoice.js',
    ICON,
}


def release_version(value):
    if not re.fullmatch(r'[1-9][0-9]{0,8}', str(value)):
        raise ValueError('Ungültige MyAI-Releaseversion.')
    return int(value)


def file_digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def reject_link(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError(f'Ein MyAI-Installationspfad ist verlinkt: {path}')


def validate_payload_paths(names):
    seen = set()
    for name in names:
        parts = PurePosixPath(name).parts
        folded = name.casefold()
        if (
            not re.fullmatch(r'[A-Za-z0-9_.@/+\-]+', name)
            or not parts
            or '/'.join(parts) != name
            or any(part in {'.', '..', '/'} or ntpath.isreserved(part) for part in parts)
            or folded in seen
            or folded == MANIFEST.casefold()
            or folded.startswith('.venv')
            or (len(parts) > 1 and parts[0] not in PAYLOAD_ROOTS)
        ):
            raise ValueError(f'Ungültiger Desktop-Paketpfad: {name}')
        seen.add(folded)
    missing = REQUIRED.difference(names)
    if missing:
        raise ValueError('Im Desktop-Paket fehlen erforderliche Dateien: ' + ', '.join(sorted(missing)))


def manifest_files(source):
    manifest = source / MANIFEST
    reject_link(manifest)
    if not manifest.is_file() or manifest.stat().st_size > 1024 * 1024:
        raise ValueError('Die Desktop-Release-Dateiliste fehlt oder ist ungültig. Bitte das Desktop-Paket entpacken.')
    receipt = manifest.read_bytes()
    data = json.loads(receipt)
    if not isinstance(data, dict) or data.get('format') != 1 or not isinstance(data.get('files'), dict):
        raise ValueError('Unbekanntes Desktop-Paketformat.')
    files = data['files']
    validate_payload_paths(files)
    for name, digest in files.items():
        if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError(f'Ungültiger Hash für die Desktop-Paketdatei: {name}')
    return release_version(data.get('version')), files, receipt


def checked_payload(root, name, digest):
    path = root
    for part in name.split('/'):
        path = path / part
        reject_link(path)
    if not path.is_file() or file_digest(path) != digest:
        raise ValueError(f'Die geprüfte Paketdatei fehlt oder wurde verändert: {name}')
    return path


@contextmanager
def install_lock(root):
    path = root / '.install.lock'
    reject_link(path)
    with path.open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError('MyAI wird bereits installiert. Warte, bis die andere Installation fertig ist.') from error
        yield


def windows_launcher(version):
    # The Start menu passes no options: pythonw starts MyAI without a terminal window and this file ends at once.
    # With options (--install-voice, --check) it stays a terminal program that shows its messages.
    return (
        f'@rem MyAI-Desktop-Release {version}\r\n@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
        f'set "MYAI_RELEASE=%~dp0releases\\{version}"\r\n'
        'if not "%~1"=="" goto terminal\r\n'
        'start "" "%MYAI_RELEASE%\\.venv\\Scripts\\pythonw.exe" -X utf8 -B "%MYAI_RELEASE%\\run_myai.py" '
        '--data-dir "%~dp0assistant" --open-browser --password-dialog --protect-new-profile\r\n'
        'exit /b\r\n'
        ':terminal\r\n'
        '"%MYAI_RELEASE%\\.venv\\Scripts\\python.exe" -X utf8 -B "%MYAI_RELEASE%\\run_myai.py" '
        '--data-dir "%~dp0assistant" --open-browser --password-dialog --protect-new-profile %*\r\n'
    ).encode()


def former_windows_launcher(version):
    """What releases up to 10400 installed (always with a terminal window): recognised, so an update replaces it."""
    return (
        f'@rem MyAI-Desktop-Release {version}\r\n@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
        f'set "MYAI_RELEASE=%~dp0releases\\{version}"\r\n'
        '"%MYAI_RELEASE%\\.venv\\Scripts\\python.exe" -X utf8 -B "%MYAI_RELEASE%\\run_myai.py" '
        '--data-dir "%~dp0assistant" --open-browser --password-dialog --protect-new-profile %*\r\n'
    ).encode()


def linux_launcher(version):
    return (
        f'#!/bin/sh\n# MyAI-Desktop-Release {version}\nset -eu\n'
        'MYAI_INSTALL=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)\n'
        f'MYAI_RELEASE="$MYAI_INSTALL/releases/{version}"\n'
        'exec "$MYAI_RELEASE/.venv/bin/python" -B "$MYAI_RELEASE/run_myai.py" '
        '--data-dir "$MYAI_INSTALL/assistant" --open-browser --password-dialog --protect-new-profile "$@"\n'
    ).encode()


def launcher_bytes(version):
    return windows_launcher(version) if os.name == 'nt' else linux_launcher(version)


def known_launcher(content, version):
    return content == launcher_bytes(version) or (os.name == 'nt' and content == former_windows_launcher(version))


def active_version(launcher):
    reject_link(launcher)
    if not launcher.exists():
        return 0
    if launcher.is_file() and launcher.stat().st_size <= 1024:
        content = launcher.read_bytes()
        match = re.search(rb'MyAI-Desktop-Release ([1-9][0-9]{0,8})\r?\n', content)
        if match and known_launcher(content, int(match[1])):
            return int(match[1])
    raise ValueError(f'Der Startpfad ist bereits durch eine andere Datei belegt: {launcher}')


def setup_dependencies(release, wheelhouse):
    env_dir = release / '.venv'
    reject_link(env_dir)
    venv.EnvBuilder(with_pip=True).create(env_dir)
    python = env_dir / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    pip = [str(python), '-B', '-I', '-m', 'pip', '--isolated']
    index = (
        ['--no-index', '--find-links', str(wheelhouse)] if wheelhouse else ['--index-url', 'https://pypi.org/simple']
    )
    locks = (
        ['-r', 'requirements-windows.lock']
        if os.name == 'nt'
        else ['-r', 'requirements-demo.lock', '-r', 'requirements-desktop-voice-linux.lock']
    )
    # Every package, SQLCipher for the encrypted database included, only as the wheel with its pinned sha256.
    try:
        subprocess.run(
            [
                *pip,
                'install',
                '--disable-pip-version-check',
                '--no-cache-dir',
                '--no-compile',
                '--only-binary=:all:',
                '--require-hashes',
                *index,
                *locks,
                '-r',
                'requirements-brain-db.lock',
            ],
            cwd=release,
            check=True,
        )
    except subprocess.CalledProcessError:
        raise ValueError(
            'Die Python-Pakete (darunter SQLCipher für die verschlüsselte Datenbank) ließen sich nicht geprüft '
            'installieren: Eine Datei passt nicht zu ihrer festgelegten Prüfsumme, oder die Verbindung fehlt. '
            'Die bisherige MyAI-Version bleibt aktiv.'
        ) from None
    subprocess.run([*pip, 'check'], cwd=release, check=True)
    with tempfile.TemporaryDirectory(prefix='myai-probe-', dir=release.parent) as scratch:
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        subprocess.run(
            [
                str(python),
                '-X',
                'utf8',
                '-B',
                'run_myai.py',
                '--check',
                '--json',
                '--protect-new-profile',
                '--port',
                str(port),
                '--data-dir',
                str(Path(scratch) / 'assistant'),
            ],
            cwd=release,
            check=True,
        )
    # MyAI itself never writes compiled files (-B). Without them every start translates all of it anew, for seconds.
    code = ['myai', 'run_myai.py', '.venv/Lib' if os.name == 'nt' else '.venv/lib']
    subprocess.run([str(python), '-I', '-m', 'compileall', '-qq', '-j', '4', *code], cwd=release, check=False)


def setup_voice(release, cache):
    python = release / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
    args = ['--voice-cache', str(cache)] if cache is not None else []
    subprocess.run([str(python), '-X', 'utf8', '-B', 'run_myai.py', '--install-voice', *args], cwd=release, check=True)


def setup_memory(release, cache):
    python = release / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
    args = ['--cache-dir', str(cache)] if cache is not None else []
    subprocess.run([str(python), '-X', 'utf8', '-B', 'tools/prepare_memory_runtime.py', *args], cwd=release, check=True)


def setup_photos(release, cache):
    python = release / ('.venv/Scripts/python.exe' if os.name == 'nt' else '.venv/bin/python')
    args = ['--cache-dir', str(cache)] if cache is not None else []
    subprocess.run([str(python), '-X', 'utf8', '-B', 'tools/prepare_photo_runtime.py', *args], cwd=release, check=True)


def memory_model_missing(root, release):
    """True when an earlier release had a search model but this release's model is not set up."""
    models = root / 'runtime-assets/memory/models'
    identity = hashlib.sha256((release / 'docs/memory-runtime.json').read_bytes()).hexdigest()[:24]
    earlier = models.is_dir() and any(path.is_dir() for path in models.iterdir())
    return earlier and not (models / identity).is_dir()


def stage_release(source, release, files, receipt):
    reject_link(release)
    if release.exists():
        existing = release / MANIFEST
        reject_link(existing)
        if not existing.is_file() or existing.read_bytes() != receipt:
            raise ValueError(f'Diese Releaseversion ist bereits mit einem anderen Paket belegt: {release.name}')
        for name, digest in files.items():
            checked_payload(release, name, digest)
        return
    with tempfile.TemporaryDirectory(prefix='myai-stage-', dir=release.parent) as scratch:
        stage = Path(scratch) / 'release'
        stage.mkdir()
        for name, digest in files.items():
            path = checked_payload(source, name, digest)
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            checked_payload(stage, name, digest)
            if name in (LINUX_SPEECH_BINARY, LINUX_SPEECH_AVX2_BINARY):
                target.chmod(0o755)
        (stage / MANIFEST).write_bytes(receipt)
        stage.rename(release)


def install(
    source,
    root,
    wheelhouse=None,
    *,
    with_voice=False,
    voice_cache=None,
    with_memory=False,
    memory_cache=None,
    with_photos=False,
    photo_cache=None,
):
    version, files, receipt = manifest_files(source)
    reject_link(root)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    launcher = root / ('start-myai.cmd' if os.name == 'nt' else 'start-myai.sh')
    with install_lock(root):
        active = active_version(launcher)
        if active > version:
            raise ValueError('Eine neuere MyAI-Version ist bereits aktiv.')
        releases = root / 'releases'
        reject_link(releases)
        releases.mkdir(exist_ok=True)
        release = releases / str(version)
        if active == version and not release.exists():
            raise ValueError('Die aktive Releaseversion fehlt. Stelle den Installationsordner wieder her.')
        stage_release(source, release, files, receipt)
        if active != version:
            setup_dependencies(release, wheelhouse)
        if with_voice:
            setup_voice(release, voice_cache)
        if with_memory:
            setup_memory(release, memory_cache)
        if with_photos:
            setup_photos(release, photo_cache)
        with tempfile.TemporaryDirectory(prefix='myai-launch-', dir=root) as scratch:
            # Beside the launcher, not inside a release: the Start menu entry keeps one icon path across updates.
            icon = Path(scratch) / Path(ICON).name
            shutil.copyfile(release / ICON, icon)
            icon.replace(root / icon.name)
            if active != version:
                prepared = Path(scratch) / launcher.name
                prepared.write_bytes(launcher_bytes(version))
                prepared.chmod(0o700)
                prepared.replace(launcher)
        if not with_memory and memory_model_missing(root, release):
            print(
                'Hinweis: Diese Version nutzt ein neues Suchmodell für die Bedeutungssuche. '
                'Bis du das Setup mit --with-memory erneut ausführst, sucht MyAI Erinnerungen nach Wörtern.',
                flush=True,
            )
    return launcher, version


def install_shortcut(launcher, version, menu_dir):
    if os.name == 'nt':
        script = launcher.parent / 'releases' / str(version) / 'tools/install_windows_desktop.ps1'
        command = [
            'powershell.exe',
            '-NoProfile',
            '-ExecutionPolicy',
            'Bypass',
            '-File',
            str(script),
            '-InstalledLauncher',
            str(launcher),
        ]
        if menu_dir:
            command.extend(['-ProgramsPath', str(menu_dir)])
        subprocess.run(command, check=True)
    else:
        menu = menu_dir or linux_data_home() / 'applications'
        install_entry(launcher, menu / 'myai-installed.desktop', 'MyAI (installiert)')


def linux_data_home():
    path = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    if not path.is_absolute():
        raise ValueError('XDG_DATA_HOME muss ein absoluter Pfad sein.')
    return path


def default_root():
    if os.name == 'nt':
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            raise ValueError('Windows-Ordner LOCALAPPDATA fehlt.')
        return Path(local) / 'MyAI'
    return linux_data_home() / 'myai'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install-root', type=Path, help='Absoluter Zielordner für Programm und Profil')
    parser.add_argument('--menu-dir', type=Path, help='Absoluter Zielordner für den Menüeintrag')
    parser.add_argument(
        '--wheelhouse', type=Path, help='Absoluter Ordner mit geprüften Python-Paketen für Offline-Installation'
    )
    parser.add_argument('--with-voice', action='store_true', help='Lokale Spracherkennung und Thorsten einrichten')
    parser.add_argument('--voice-cache', type=Path, help='Absoluter Offline-Ordner mit Original-Sprachdateien')
    parser.add_argument('--with-memory', action='store_true', help='Lokales Modell für die Bedeutungssuche einrichten')
    parser.add_argument('--memory-cache', type=Path, help='Absoluter Offline-Ordner mit den Dateien des Suchmodells')
    parser.add_argument('--with-photos', action='store_true', help='Lokales Bildmodell für die Fotosuche einrichten')
    parser.add_argument('--photo-cache', type=Path, help='Absoluter Offline-Ordner mit den Dateien des Bildmodells')
    args = parser.parse_args()
    try:
        expected = (3, 14) if os.name == 'nt' else (3, 13)
        if (
            sys.platform not in {'win32', 'linux'}
            or sys.maxsize <= 2**32
            or platform.machine().lower() not in {'x86_64', 'amd64'}
            or sys.version_info[:2] != expected
        ):
            raise ValueError(f'Dieses Paket benötigt Windows oder Linux x64 mit Python {expected[0]}.{expected[1]}.')
        root = args.install_root or default_root()
        paths = (root, args.menu_dir, args.wheelhouse, args.voice_cache, args.memory_cache, args.photo_cache)
        if any(path is not None and not path.is_absolute() for path in paths):
            raise ValueError('Installations-, Menü- und Cachepfade müssen absolut sein.')
        if args.voice_cache is not None and not args.with_voice:
            raise ValueError('--voice-cache benötigt --with-voice.')
        if args.memory_cache is not None and not args.with_memory:
            raise ValueError('--memory-cache benötigt --with-memory.')
        if args.photo_cache is not None and not args.with_photos:
            raise ValueError('--photo-cache benötigt --with-photos.')
        if os.name == 'nt' and root.drive.startswith('\\\\'):
            raise ValueError('Wähle unter Windows ein lokales Laufwerk für die Installation.')
        if os.name != 'nt' and args.menu_dir is None:
            linux_data_home()
        if root.resolve().is_relative_to(SOURCE):
            raise ValueError('Wähle einen Installationsordner außerhalb des entpackten Pakets.')
        launcher, version = install(
            SOURCE,
            root,
            args.wheelhouse,
            with_voice=args.with_voice,
            voice_cache=args.voice_cache,
            with_memory=args.with_memory,
            memory_cache=args.memory_cache,
            with_photos=args.with_photos,
            photo_cache=args.photo_cache,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'MyAI-Einrichtung fehlgeschlagen: {error}\n')
    print(f'MyAI {version} ist eingerichtet. Starter: {launcher}', flush=True)
    try:
        install_shortcut(launcher, version, args.menu_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Menüeintrag fehlgeschlagen: {error}\nMyAI lässt sich über den genannten Starter öffnen.\n')


if __name__ == '__main__':
    main()
