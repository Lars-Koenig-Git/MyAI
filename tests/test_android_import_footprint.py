"""Synthetic desktop tests; no Android SDK, device or user state involved."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'android_import_footprint', ROOT / 'tools/android/corebuild/import_footprint.py'
)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def test_desktop_worker_is_fresh_isolated_and_cleans_up(tmp_path, monkeypatch):
    python = ROOT / '.venv/bin/python'
    if not python.is_file():
        pytest.skip('Separate product interpreter unavailable')
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', '/synthetic-forbidden-parent-env')
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///synthetic-forbidden-parent-env')
    monkeypatch.setenv('MYAI_FAKE_SECRET', 'never-forwarded')
    report = probe.run(python, private_base=tmp_path)
    assert report['all_stages_passed'] and report['guard_verified']
    assert report['platform']['python'] == '3.13.4'
    assert list(report['stages']) == ['memory', 'database', 'agent_and_assistant']
    assert all(x['status'] == 'passed' for x in report['stages'].values())
    assert 'pydantic_core._pydantic_core' in report['all_extensions']
    assert report['distributions']['pydantic_core'] == '2.50.4'
    assert not list(tmp_path.iterdir())


def test_worker_refuses_unmarked_or_nonempty_directory(tmp_path, monkeypatch):
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + str(tmp_path / 'app.db'))
    with pytest.raises(ValueError, match='marked'):
        probe.worker(tmp_path, probe.APP)
    (tmp_path / probe.MARKER).write_text('synthetic')
    (tmp_path / 'unexpected').write_text('do not touch')
    with pytest.raises(ValueError, match='marked'):
        probe.worker(tmp_path, probe.APP)
    assert (tmp_path / 'unexpected').read_text() == 'do not touch'


def test_worker_refuses_wrong_app_before_any_import(tmp_path, monkeypatch):
    (tmp_path / probe.MARKER).write_text('synthetic')
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + str(tmp_path / 'app.db'))
    with pytest.raises(ValueError, match='paths'):
        probe.worker(tmp_path, tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == [probe.MARKER]
