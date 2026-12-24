"""Only Git-tracked files of myai/ and licenses/ are exported and packaged."""

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from source_files import source_files, write_listing


def _write(path, text='synthetic\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_git_checkout_lists_only_tracked_files_of_the_packages(tmp_path):
    _write(tmp_path / 'myai/app/application.py')
    _write(tmp_path / 'myai/web/app.js')
    _write(tmp_path / 'licenses/ACKNOWLEDGMENTS.md')
    _write(tmp_path / 'tools/other.py')
    # Sources of add-ons are no part of MyAI (tools/source_files.py).
    _write(tmp_path / 'packages/example/entry.py')
    _write(tmp_path / '.gitignore', '*.log\n.env\n')
    subprocess.run(['git', '-C', str(tmp_path), 'init', '-q'], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    _write(tmp_path / 'myai/web/debug.log')
    _write(tmp_path / 'myai/.env')
    _write(tmp_path / 'myai/untracked.py')
    assert source_files(tmp_path) == ['licenses/ACKNOWLEDGMENTS.md', 'myai/app/application.py', 'myai/web/app.js']


def test_broken_git_checkout_is_refused(tmp_path):
    (tmp_path / '.git').write_text('gitdir: missing\n')
    with pytest.raises(ValueError, match='git ls-files failed'):
        source_files(tmp_path)


def test_copy_without_git_uses_only_the_exported_listing(tmp_path):
    _write(tmp_path / 'myai/app/application.py')
    _write(tmp_path / 'myai/.env')
    _write(tmp_path / 'myai/logs/app.log')
    with pytest.raises(ValueError, match='source selection unknown'):
        source_files(tmp_path)
    write_listing(tmp_path, ['myai/app/application.py'])
    assert source_files(tmp_path) == ['myai/app/application.py']
    with pytest.raises(FileExistsError):
        write_listing(tmp_path, ['myai/app/application.py'])
