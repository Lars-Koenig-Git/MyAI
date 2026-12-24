"""The Linux shortcut is local, repeatable, and does not replace other files."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / 'My AI $test% `quoted`'
    (root / 'tools').mkdir(parents=True)
    shutil.copy(ROOT / 'tools/install_linux_desktop.py', root / 'tools')
    launcher = root / 'start_myai.sh'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o755)
    return root


def install(root, data):
    env = os.environ.copy()
    env['XDG_DATA_HOME'] = str(data)
    return subprocess.run(
        [sys.executable, str(root / 'tools/install_linux_desktop.py')], env=env, capture_output=True, text=True
    )


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux desktop entry')
def test_install_is_repeatable_and_quotes_exec(checkout, tmp_path):
    data = tmp_path / 'xdg'
    result = install(checkout, data)
    assert result.returncode == 0, result.stderr
    entry = data / 'applications/myai-local.desktop'
    content = entry.read_text()
    assert 'Exec=/bin/sh "' in content and '\\\\$test%% \\\\`quoted\\\\`' in content
    assert 'Terminal=true\n' in content
    assert install(checkout, data).returncode == 0
    assert entry.read_text() == content


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux desktop entry')
def test_existing_or_symlinked_entry_is_not_replaced(checkout, tmp_path):
    data = tmp_path / 'xdg'
    applications = data / 'applications'
    applications.mkdir(parents=True)
    entry = applications / 'myai-local.desktop'
    entry.write_text('other application')
    assert install(checkout, data).returncode == 1
    assert entry.read_text() == 'other application'
    entry.unlink()
    target = tmp_path / 'unrelated'
    target.write_text('untouched')
    entry.symlink_to(target)
    assert install(checkout, data).returncode == 1
    assert target.read_text() == 'untouched'


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux desktop entry')
def test_relative_data_home_and_missing_starter_are_rejected(checkout, tmp_path):
    assert install(checkout, 'relative-path').returncode == 1
    (checkout / 'start_myai.sh').unlink()
    assert install(checkout, tmp_path / 'xdg').returncode == 1
    assert not (tmp_path / 'xdg').exists()
