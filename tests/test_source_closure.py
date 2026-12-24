"""The export check names every file a selected test or tool needs but the selection lacks."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from source_closure import missing


def _write(root, name, text=''):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _selected(*names):
    return {name: name for name in names}


def test_helper_conftest_loaded_file_folder_and_script_import(tmp_path):
    _write(
        tmp_path,
        'tests/test_a.py',
        'import helper\nfrom pathlib import Path\nP = Path("tools") / "run.py"\n',
    )
    _write(tmp_path, 'tests/helper.py')
    _write(tmp_path, 'tests/conftest.py')
    _write(tmp_path, 'tools/run.py')
    assert missing(tmp_path, _selected('tests/test_a.py')) == [
        'tests/test_a.py braucht tests/conftest.py',
        'tests/test_a.py braucht tests/helper.py',
        'tests/test_a.py braucht tools/run.py',
    ]
    carried = _selected('tests/test_a.py', 'tests/helper.py', 'tests/conftest.py', 'tools/run.py')
    assert missing(tmp_path, carried) == []


def test_folder_the_code_reads_from_needs_one_selected_file(tmp_path):
    _write(tmp_path, 'tests/test_a.py', 'P = Path(__file__) / "tests/data/sample"\n')
    _write(tmp_path, 'tests/data/sample/one.txt')
    assert missing(tmp_path, _selected('tests/test_a.py')) == ['tests/test_a.py braucht tests/data/sample/']
    assert missing(tmp_path, _selected('tests/test_a.py', 'tests/data/sample/one.txt')) == []


def test_javascript_test_needs_the_modules_it_imports(tmp_path):
    _write(tmp_path, 'tests/a.test.mjs', "import {x} from '../myai/web/x.js';\nimport {y} from './support/y.mjs';\n")
    _write(tmp_path, 'myai/web/x.js')
    _write(tmp_path, 'tests/support/y.mjs')
    assert missing(tmp_path, _selected('tests/a.test.mjs', 'myai/web/x.js')) == [
        'tests/a.test.mjs braucht tests/support/y.mjs'
    ]


def test_mapped_source_counts_as_carried(tmp_path):
    _write(tmp_path, 'tests/test_a.py', 'Q = "docs/public/README.md"\n')
    _write(tmp_path, 'tests/conftest.py')
    _write(tmp_path, 'docs/public/README.md')
    files = {**_selected('tests/test_a.py', 'tests/conftest.py'), 'docs/public/README.md': 'README.md'}
    assert missing(tmp_path, files) == []


def test_files_the_exporter_writes_itself_count_as_carried(tmp_path):
    _write(tmp_path, 'tests/test_a.py', 'P = "docs/screenshots/chat-pc.png"\nQ = "SOURCE_FILES.txt"\n')
    _write(tmp_path, 'docs/screenshots/chat-pc.png')
    _write(tmp_path, 'SOURCE_FILES.txt')
    assert len(missing(tmp_path, _selected('tests/test_a.py'))) == 2
    generated = ['SOURCE_FILES.txt', 'docs/screenshots/chat-pc.png']
    assert missing(tmp_path, _selected('tests/test_a.py'), generated) == []


def test_module_imported_by_name_from_a_folder_is_needed(tmp_path):
    _write(tmp_path, 'tests/test_a.py', 'from tools import helper\nfrom tools.pack import run\n')
    _write(tmp_path, 'tools/helper.py')
    _write(tmp_path, 'tools/pack/run.py')
    assert missing(tmp_path, _selected('tests/test_a.py')) == [
        'tests/test_a.py braucht tools/helper.py',
        'tests/test_a.py braucht tools/pack/run.py',
    ]
