"""E3 on Android: the APK carries exactly the pinned Silero VAD files (Lead, 3.12.)."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/android'))
import vad_assets  # noqa: E402


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def repo(tmp_path):
    """A tiny repository with a pinned manifest and matching prepared files."""
    root = tmp_path / 'repo'
    (root / 'docs/voice-notices').mkdir(parents=True)
    for name in vad_assets.NOTICES:
        (root / 'docs/voice-notices' / name).write_text('MIT License\n')
    source = root / 'runtime-assets/vad'
    source.mkdir(parents=True)
    rows = []
    for name, content in (('ort.wasm.min.mjs', b'export {}'), ('silero_vad.onnx', b'synthetic model')):
        (source / name).write_bytes(content)
        rows.append({'path': name, 'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()})
    (root / 'docs/vad-runtime.json').write_text(json.dumps({'files': rows}))
    return root


def test_the_app_gets_the_pinned_files_where_the_server_serves_them(repo, tmp_path):
    from myai.app import voice_vad

    app = tmp_path / 'app'
    result = vad_assets.stage(repo, app, sha)
    staged = app / 'runtime-assets/vad'
    assert sorted(path.name for path in staged.iterdir()) == ['notices', 'ort.wasm.min.mjs', 'silero_vad.onnx']
    assert sorted((staged / 'notices').iterdir()) == sorted(staged / 'notices' / name for name in vad_assets.NOTICES)
    assert result['files'] == {
        row['path']: row['sha256'] for row in json.loads((repo / 'docs/vad-runtime.json').read_text())['files']
    }
    assert result['manifest_sha256'] == sha(repo / 'docs/vad-runtime.json')
    # On the phone MyAI's ROOT is the app folder; the server looks exactly there.
    assert voice_vad._root().relative_to(voice_vad.ROOT) == Path('runtime-assets/vad')


def test_missing_changed_or_linked_files_stop_the_package(repo, tmp_path):
    source = repo / 'runtime-assets/vad'
    (source / 'silero_vad.onnx').write_bytes(b'synthetic modeL')
    with pytest.raises(ValueError, match='weicht ab: silero_vad.onnx'):
        vad_assets.stage(repo, tmp_path / 'changed', sha)
    (source / 'silero_vad.onnx').unlink()
    with pytest.raises(ValueError, match='silero_vad.onnx'):
        vad_assets.stage(repo, tmp_path / 'missing', sha)
    real = tmp_path / 'elsewhere'
    source.rename(real)
    source.symlink_to(real)
    with pytest.raises(ValueError, match='prepare_vad_runtime'):
        vad_assets.stage(repo, tmp_path / 'linked', sha)


def test_the_real_manifest_is_what_the_package_checks():
    rows = json.loads((ROOT / 'docs/vad-runtime.json').read_text())['files']
    assert {row['path'] for row in rows} >= {'ort.wasm.min.mjs', 'ort-wasm-simd-threaded.wasm', 'silero_vad.onnx'}
    if all((ROOT / 'runtime-assets/vad' / row['path']).is_file() for row in rows):
        assert all(sha(ROOT / 'runtime-assets/vad' / row['path']) == row['sha256'] for row in rows)
