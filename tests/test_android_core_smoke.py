"""Synthetic isolation and honest platform checks for the Android core probe."""

import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/android/corebuild/core_smoke.py'
SPEC = importlib.util.spec_from_file_location('android_core_smoke_test', SCRIPT)
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)
PYTHON = Path(sys.executable)


def test_real_core_in_fresh_process_and_no_existing_store_access(tmp_path, monkeypatch):
    parent = tmp_path / 'app-private'
    parent.mkdir()
    existing = parent / 'app.db'
    existing.write_bytes(b'original unrelated sentinel')
    # Parent interpreter may already contain unrelated or real app modules. They
    # must never be consulted by the isolated child interpreter.
    poison = types.ModuleType('myai.base.database')
    poison.SessionLocal = lambda: pytest.fail('parent database was touched')
    monkeypatch.setitem(sys.modules, 'myai.base.database', poison)
    result = smoke.run(parent, ROOT, python_executable=PYTHON)
    assert result['all_stages_passed'], result
    assert result['stages']['memory']['owner_filter_verified']
    assert result['stages']['database']['canonical_owner_filter_verified']
    assert result['stages']['chat_import']['canonical_history_and_owner_verified']
    assert result['network_guard_verified']
    assert result['platform']['system'] == 'Linux'
    assert result['android_runtime_verified'] is False
    assert result['stages']['chat_import']['synthetic_stream_tested'] is False
    assert len(result['sources']['myai/engine/memory.py']['sha256']) == 64
    assert existing.read_bytes() == b'original unrelated sentinel'
    assert list(parent.iterdir()) == [existing]


def test_failed_subprocess_is_honest_and_cleans_temp(tmp_path):
    result = smoke.run(tmp_path, ROOT, python_executable=tmp_path / 'missing-python')
    assert not result['all_stages_passed']
    assert result['android_runtime_verified'] is False
    assert 'worker_error' in result
    assert list(tmp_path.iterdir()) == []


def test_existing_or_unmarked_store_rejected_by_worker(tmp_path, monkeypatch):
    (tmp_path / 'app.db').write_bytes(b'not a synthetic store')
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + str(tmp_path / 'app.db'))
    with pytest.raises(ValueError):
        smoke._worker(tmp_path, ROOT)
    (tmp_path / smoke.MARKER).write_text('SYNTHETIC ONLY\n', encoding='utf-8')
    with pytest.raises(ValueError):
        smoke._worker(tmp_path, ROOT)
    assert (tmp_path / 'app.db').read_bytes() == b'not a synthetic store'


def test_worker_rejects_cached_product_modules_before_loading_any_data(tmp_path, monkeypatch):
    (tmp_path / smoke.MARKER).write_text('SYNTHETIC ONLY\n', encoding='utf-8')
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + str(tmp_path / 'app.db'))
    monkeypatch.setitem(sys.modules, 'myai.base.database', types.ModuleType('myai.base.database'))
    monkeypatch.setattr(
        smoke.sys, 'addaudithook', lambda hook: pytest.fail('Worker progressed past cached-engine guard')
    )
    with pytest.raises(ValueError, match='fresh interpreter'):
        smoke._worker(tmp_path, ROOT)
    assert sorted(p.name for p in tmp_path.iterdir()) == [smoke.MARKER]


def test_worker_rejects_other_existing_files_before_import_or_network_guard(tmp_path, monkeypatch):
    (tmp_path / smoke.MARKER).write_text('SYNTHETIC ONLY\n', encoding='utf-8')
    original = b'{"synthetic_unrelated":true}'
    (tmp_path / 'user_prefs.json').write_bytes(original)
    monkeypatch.setattr(smoke.sys, 'addaudithook', lambda hook: pytest.fail('Existing directory was used'))
    with pytest.raises(ValueError, match='fresh marked'):
        smoke._worker(tmp_path, ROOT)
    assert (tmp_path / 'user_prefs.json').read_bytes() == original


def test_cli_reports_failure_with_nonzero_exit_and_keeps_diagnostics(tmp_path):
    empty_app = tmp_path / 'empty-app'
    empty_app.mkdir()
    result = subprocess.run(
        [str(PYTHON), str(SCRIPT), '--private-base', str(tmp_path), '--app-path', str(empty_app)],
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert result.returncode != 0
    report = json.loads(result.stdout)
    assert not report['all_stages_passed'] and not report['android_runtime_verified']
    assert report['stages']['memory']['status'] == 'failed'
    assert list(tmp_path.iterdir()) == [empty_app]
