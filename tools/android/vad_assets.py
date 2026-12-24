"""Stage the pinned Silero VAD files into the app (E3; Lead, 3.12.).

The WebView runs the same browser code as the desktop and loads the files from
the app's own MyAI (/api/myai/voice/vad/, checked there again). Only the files,
sizes and SHA-256 from docs/vad-runtime.json are taken; prepare them with
tools/prepare_vad_runtime.py. Called by the offline APK packager.
"""

import json
from pathlib import Path
import shutil

NOTICES = ('ONNXRUNTIME_WEB_LICENSE', 'ONNXRUNTIME_THIRD_PARTY_NOTICES.txt', 'SILERO_VAD_LICENSE')


def stage(root, app, sha, source=None):
    manifest_path = root / 'docs/vad-runtime.json'
    rows = json.loads(manifest_path.read_text(encoding='utf-8'))['files']
    source = Path(source) if source is not None else root / 'runtime-assets/vad'
    if source.is_symlink() or not source.is_dir():
        raise ValueError(
            'Silero-VAD-Dateien fehlen. Bitte zuerst tools/prepare_vad_runtime.py ausführen: ' + str(source)
        )
    target = app / 'runtime-assets/vad'
    target.mkdir(parents=True)
    files = {}
    for row in rows:
        path = source / row['path']
        if path.is_symlink() or not path.is_file() or path.stat().st_size != row['bytes'] or sha(path) != row['sha256']:
            raise ValueError('Silero-VAD-Datei fehlt oder weicht ab: ' + row['path'])
        shutil.copyfile(path, target / row['path'])
        if sha(target / row['path']) != row['sha256']:
            raise ValueError('Silero-VAD-Datei hat sich beim Packen geändert: ' + row['path'])
        files[row['path']] = row['sha256']
    notices = target / 'notices'
    notices.mkdir()
    for name in NOTICES:
        shutil.copyfile(root / 'docs/voice-notices' / name, notices / name)
    return {'manifest_sha256': sha(manifest_path), 'files': files, 'staging_tool_sha256': sha(__file__)}
