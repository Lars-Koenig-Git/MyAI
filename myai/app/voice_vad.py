"""Silero VAD for the browser voice (E3): speech instead of loudness.

The pinned public files from ``docs/vad-runtime.json`` (onnxruntime-web and the
Silero model, both MIT) are served to the signed-in page only after their size
and SHA-256 match. Without them the voice keeps its loudness check.
"""

from functools import lru_cache
import hashlib
import json

from myai.app.configuration import ROOT, desktop_install_root

MANIFEST = ROOT / 'docs/vad-runtime.json'


def _root():
    install = desktop_install_root()
    return install / 'voice-vad' if install is not None else ROOT / 'runtime-assets/vad'


VAD_ROOT = _root()
_verified = {}


@lru_cache(maxsize=1)
def files():
    return {row['path']: row for row in json.loads(MANIFEST.read_text(encoding='utf-8'))['files']}


def checked(name):
    """The path of one pinned file once its content matches; None otherwise."""
    row = files().get(name) if isinstance(name, str) else None
    if row is None:
        return None
    path = VAD_ROOT / row['path']
    try:
        if VAD_ROOT.resolve() != VAD_ROOT or path.is_symlink() or not path.is_file():
            return None
        stat = path.stat()
        if stat.st_size != row['bytes']:
            return None
        key = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino, row['sha256'])
        if _verified.get(path) != key:
            with path.open('rb') as binary:
                if hashlib.file_digest(binary, 'sha256').hexdigest() != row['sha256']:
                    return None
            _verified[path] = key
    except OSError:
        return None
    return path


def install(cache=None):
    """Load the pinned files (or take them from an offline folder); used by the desktop setup."""
    from myai.app.voice_assets_install import write_verified

    for row in files().values():
        write_verified(VAD_ROOT / row['path'], row, row['url'], cache)
