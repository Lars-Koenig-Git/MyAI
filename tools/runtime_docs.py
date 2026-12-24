"""The files in docs/ that MyAI reads while it runs; both packages carry all of them.

The desktop package (tools/prepare_public_source.py) and the APK
(tools/android/package_app.py) take this one list. check() compares it with
every literal ``docs/…`` path in MyAI's runtime code, so a new data file that
the code reads but no package carries stops the build instead of failing on a
device (Lead, 3.12.: vad-runtime.json and voice-choices.json were missing).
"""

from pathlib import Path
import re

RUNTIME_DOCS = (
    'docs/memory-runtime.json',
    'docs/photo-faces-runtime.json',
    'docs/photo-search-runtime.json',
    'docs/vad-runtime.json',
    'docs/voice-choices.json',
    'docs/voice-linux.json',
    'docs/voice-runtime.json',
    'docs/voice-windows.json',
)
# Manifests of optional photo models that are set up by hand (myai/photos/caption.py and people.py). No model is
# chosen yet, so the files do not exist and the features say what is missing. As soon as one is in docs/, check() wants
# it in the package: move it to RUNTIME_DOCS then.
NOT_YET_THERE = ('docs/photo-caption-runtime.json',)
# Desktop setup steps that run from the unpacked package on the person's computer.
INSTALL_TOOLS = (
    'tools/install_desktop_release.py',
    'tools/install_linux_desktop.py',
    'tools/prepare_memory_runtime.py',
    'tools/prepare_photo_faces.py',
    'tools/prepare_photo_runtime.py',
    'tools/prepare_windows_voice.py',
)
# 'docs/name' as one string, or ROOT / 'docs' / 'name'.
_READ = re.compile(r"""['"]docs/([^'"\s]+)['"]|['"]docs['"]\s*/\s*['"]([^'"\s]+)['"]""")


def runtime_code(root):
    """MyAI's own code that runs in an installed package or its setup (relative names)."""
    root = Path(root)
    names = ['run_myai.py', *INSTALL_TOOLS]
    names += [p.relative_to(root).as_posix() for p in (root / 'myai').rglob('*.py')]
    android = root / 'platforms/android'
    names += [p.relative_to(root).as_posix() for p in android.rglob('*') if p.suffix in {'.py', '.java'}]
    return sorted(name for name in names if '__pycache__' not in name)


def reads(root, names):
    """{'docs/…': first file that reads it} for every literal docs path in the given files."""
    found = {}
    for name in names:
        text = (Path(root) / name).read_text(encoding='utf-8', errors='replace')
        for match in _READ.finditer(text):
            found.setdefault('docs/' + (match.group(1) or match.group(2)), name)
    return found


def check(root, packaged):
    """Refuse a package that lacks a docs file its runtime code reads."""
    root = Path(root)
    found = reads(root, runtime_code(root))
    missing = sorted(
        f'{path} (gelesen in {name})'
        for path, name in found.items()
        if path not in packaged and (path not in NOT_YET_THERE or (root / path).exists())
    )
    if missing:
        raise ValueError('Paket ohne Datei, die MyAI beim Laufen liest: ' + ', '.join(missing))
    for path in RUNTIME_DOCS:
        if (root / path).is_symlink() or not (root / path).is_file():
            raise ValueError('Laufzeitdatei fehlt: ' + path)
