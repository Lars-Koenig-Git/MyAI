"""Each docs/ file MyAI's runtime code reads is in the desktop package and the APK."""

from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import install_desktop_release as installer  # noqa: E402
import prepare_public_source as exporter  # noqa: E402
import runtime_docs  # noqa: E402


def test_the_list_is_exactly_what_the_runtime_code_reads():
    read = runtime_docs.reads(ROOT, runtime_docs.runtime_code(ROOT))
    assert {'docs/vad-runtime.json', 'docs/voice-choices.json', 'docs/memory-runtime.json'} <= read.keys()
    assert sorted(read) == sorted(runtime_docs.RUNTIME_DOCS + runtime_docs.NOT_YET_THERE)
    assert not [name for name in runtime_docs.NOT_YET_THERE if (ROOT / name).exists()], 'move it to RUNTIME_DOCS'
    runtime_docs.check(ROOT, runtime_docs.RUNTIME_DOCS)


def test_the_desktop_package_carries_and_requires_every_runtime_doc():
    selected = exporter.selection(ROOT)
    runtime_docs.check(ROOT, selected)
    assert set(runtime_docs.RUNTIME_DOCS) <= set(selected.values())
    assert set(runtime_docs.RUNTIME_DOCS) <= installer.REQUIRED
    assert 'tools/runtime_docs.py' in selected


def test_the_apk_stages_every_runtime_doc_next_to_the_code():
    source = (ROOT / 'tools/android/package_app.py').read_text(encoding='utf-8')
    assert 'runtime_docs.check(ROOT, runtime_docs.RUNTIME_DOCS)' in source
    assert 'for name in runtime_docs.RUNTIME_DOCS:' in source


def test_a_new_read_without_package_entry_stops_the_build(tmp_path, monkeypatch):
    for name in runtime_docs.RUNTIME_DOCS:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text('{}')
    (tmp_path / 'myai').mkdir()
    (tmp_path / 'myai/new.py').write_text("A = ROOT / 'docs/new-runtime.json'\nB = ROOT / 'docs' / 'other.json'\n")
    monkeypatch.setattr(runtime_docs, 'runtime_code', lambda root: ['myai/new.py'])
    with pytest.raises(ValueError, match=r'docs/new-runtime\.json \(gelesen in myai/new\.py\).*docs/other\.json'):
        runtime_docs.check(tmp_path, runtime_docs.RUNTIME_DOCS)
    runtime_docs.check(tmp_path, {*runtime_docs.RUNTIME_DOCS, 'docs/new-runtime.json', 'docs/other.json'})
    # A file that may still be missing is demanded like any other once it is there.
    later = runtime_docs.NOT_YET_THERE[0]
    (tmp_path / 'myai/new.py').write_text(f"A = ROOT / '{later}'\n")
    runtime_docs.check(tmp_path, runtime_docs.RUNTIME_DOCS)
    (tmp_path / later).write_text('{}')
    with pytest.raises(ValueError, match=re.escape(later)):
        runtime_docs.check(tmp_path, runtime_docs.RUNTIME_DOCS)
    (tmp_path / 'myai/new.py').write_text("A = ROOT / 'docs/new-runtime.json'\n")
    (tmp_path / 'docs/vad-runtime.json').unlink()
    with pytest.raises(ValueError, match='Laufzeitdatei fehlt: docs/vad-runtime.json'):
        runtime_docs.check(tmp_path, {*runtime_docs.RUNTIME_DOCS, 'docs/new-runtime.json', 'docs/other.json'})
