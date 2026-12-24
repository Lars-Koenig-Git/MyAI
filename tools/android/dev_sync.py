"""Bring changed MyAI source files onto a test build in seconds, without a new APK.

Works only with a debuggable build made with `package_app.py --dev-reload`
(see platforms/android/dev_reload.py). Copies exactly the files the APK packages
from myai/ and licenses/ plus a manifest of their SHA-256
digests through `run-as` into the app's private folder. Web files take effect
on the next page load (the open page reloads by itself); after Python changes
the app is restarted.

    .venv/bin/python -B tools/android/dev_sync.py --adb ADB [--serial S]           # once
    .venv/bin/python -B tools/android/dev_sync.py --adb ADB [--serial S] --watch   # on every save
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1]))
import product_distribution  # noqa: E402
from source_files import source_files as tracked_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = 'org.myai.assistant.acceptance'
TRANSFER = '/data/local/tmp/myai-dev-sync'
FORMAT = 'myai-dev-source-v1'
STATIC = 'myai/web/'


def source_files(root=ROOT):
    """Relative app path -> repository file, the same set package_app.py packages."""
    return {name: root / name for name in product_distribution.app_sources(tracked_files(root), root)}


def _sha(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stage(staging, root=ROOT):
    """Mirror the source set into staging; returns (manifest, changed names)."""
    old_path = staging / 'manifest.json'
    old = json.loads(old_path.read_text(encoding='utf-8'))['files'] if old_path.is_file() else {}
    files = {}
    for name, source in sorted(source_files(root).items()):
        digest = _sha(source)
        files[name] = digest
        target = staging / name
        if old.get(name) != digest or not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    for name in set(old) - set(files):
        (staging / name).unlink(missing_ok=True)
    changed = sorted(name for name in set(old) | set(files) if old.get(name) != files.get(name))
    return {'format': FORMAT, 'files': files}, changed


class Device:
    def __init__(self, adb, serial):
        self.base = [adb, *(['-s', serial] if serial else [])]
        self.windows = adb.endswith('.exe')

    def local(self, path):
        # Windows adb.exe (for the S21 under WSL) needs Windows paths.
        if not self.windows:
            return str(path)
        return subprocess.run(['wslpath', '-w', str(path)], check=True, capture_output=True, text=True).stdout.strip()

    def adb(self, *args):
        return subprocess.run([*self.base, *args], check=True, capture_output=True, text=True).stdout


def push(device, package, staging, manifest):
    """Copy the staged tree into files/dev-source of the debuggable app; the manifest last."""
    device.adb('shell', 'mkdir', '-p', TRANSFER)
    roots = sorted({Path(name).parts[0] for name in manifest['files']})
    device.adb('push', '--sync', *(device.local(staging / name) for name in roots), TRANSFER + '/')
    pending = staging / 'manifest.json.new'
    pending.write_text(json.dumps(manifest, sort_keys=True), encoding='utf-8')
    device.adb('push', device.local(pending), TRANSFER + '/manifest.json')
    # run-as only works for debuggable builds; the shell user reads, the app user writes.
    device.adb(
        'shell',
        f'cd {TRANSFER} && tar -cf - {" ".join(roots)} | run-as {package} sh -c '
        "'mkdir -p files/dev-source && tar -xf - -C files/dev-source'"
        f' && cat {TRANSFER}/manifest.json | run-as {package} sh -c '
        "'cat > files/dev-source/manifest.json.new && mv files/dev-source/manifest.json.new files/dev-source/manifest.json'",
    )
    pending.replace(staging / 'manifest.json')


def applied(device, package, manifest, names, wait=6):
    """True once the app's run folder holds exactly the synced web files."""
    paths = ' '.join(f'files/dev-root/{name}' for name in names)
    deadline = time.monotonic() + wait
    while True:
        try:
            output = device.adb('shell', f'run-as {package} sha256sum {paths}')
        except subprocess.CalledProcessError:
            output = ''
        found = {
            line.split()[1].removeprefix('files/dev-root/'): line.split()[0]
            for line in output.splitlines()
            if line.strip()
        }
        if all(found.get(name) == manifest['files'][name] for name in names):
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)


def sync(device, package, staging, *, restart=False):
    start = time.monotonic()
    staging.mkdir(parents=True, exist_ok=True)
    manifest, changed = stage(staging)
    if changed or restart:
        push(device, package, staging, manifest)
    python = [name for name in changed if not name.startswith(STATIC)]
    if restart or python:
        device.adb('shell', 'am', 'force-stop', package)
        device.adb('shell', 'monkey', '-p', package, '-c', 'android.intent.category.LAUNCHER', '1')
    seconds = time.monotonic() - start
    if not changed and not restart:
        print('Nichts geändert.')
    elif restart or python:
        print(f'{len(changed)} Dateien übertragen, App neu gestartet ({seconds:.1f} s).')
    elif applied(device, package, manifest, [name for name in changed if name in manifest['files']]):
        print(
            f'{len(changed)} Webdateien übertragen und von der App übernommen; die offene Seite lädt neu ({seconds:.1f} s).'
        )
    else:
        # Only an open page asks for the files; say so instead of claiming success.
        print(
            f'{len(changed)} Webdateien übertragen, aber noch nicht übernommen. '
            'App öffnen oder ganz schließen und neu öffnen.'
        )
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--adb', required=True)
    parser.add_argument('--serial')
    parser.add_argument('--package', default=PACKAGE, choices=(PACKAGE, 'org.myai.assistant'))
    parser.add_argument('--restart', action='store_true', help='restart the app even without Python changes')
    parser.add_argument('--watch', action='store_true', help='keep syncing after each save')
    args = parser.parse_args()
    device = Device(args.adb, args.serial)
    staging = ROOT / '.work/android/dev-sync' / args.package
    sync(device, args.package, staging, restart=args.restart)
    while args.watch:
        time.sleep(1)
        sync_needed = any(
            not (staging / name).is_file() or path.stat().st_mtime_ns > (staging / name).stat().st_mtime_ns
            for name, path in source_files().items()
        )
        if sync_needed:
            sync(device, args.package, staging)


if __name__ == '__main__':
    main()
