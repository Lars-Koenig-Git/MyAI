"""The Linux setup entry point can be exercised without downloads or user data."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux setup entry point')
def test_setup_creates_and_repairs_private_environment_and_menu_entry(tmp_path):
    release = tmp_path / 'MyAI release $ percent% `spaces`'
    (release / 'tools').mkdir(parents=True)
    (release / 'run_myai.py').write_text('# synthetic release host\n')
    (release / 'requirements-demo.lock').write_text('# synthetic lock\n')
    (release / 'requirements-brain-db.lock').write_text('# synthetic lock\n')
    shutil.copy(ROOT / 'tools/install_linux_desktop.py', release / 'tools')
    setup = release / 'setup_myai_linux.sh'
    shutil.copy(ROOT / 'setup_myai_linux.sh', setup)
    setup.chmod(0o755)
    launcher = release / 'start_myai.sh'
    launcher.write_text('#!/bin/sh\nexit 0\n')
    launcher.chmod(0o644)  # extracted archive did not preserve the executable bit

    bin_dir = tmp_path / 'synthetic commands'
    bin_dir.mkdir()
    operation_log = tmp_path / 'operations.log'
    python_shim = bin_dir / 'python3.13'
    python_shim.write_text('''#!/usr/bin/env python3
import os
from pathlib import Path
import subprocess
import sys

args = sys.argv[1:]
with open(os.environ['MYAI_TEST_LOG'], 'a', encoding='utf-8') as log:
    log.write(repr(args) + '\\n')
if args[:2] == ['-m', 'venv']:
    python = Path(args[2]) / 'bin/python'
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("""#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
with open(os.environ['MYAI_TEST_LOG'], 'a', encoding='utf-8') as log:
    log.write(repr(args) + '\\\\n')
if args[:2] == ['-m', 'pip']:
    raise SystemExit(0)
if args[:1] == ['-c']:
    raise SystemExit(0)
if len(args) >= 2 and args[0] == '-B' and args[1].endswith('install_linux_desktop.py'):
    raise SystemExit(subprocess.call([os.environ['MYAI_TEST_REAL_PYTHON'], *args[1:]]))
raise SystemExit('unexpected synthetic venv call: ' + repr(args))
""")
    python.chmod(0o755)
elif args and args[0] == '-c':
    pass
else:
    raise SystemExit('unexpected synthetic system Python call: ' + repr(args))
''')
    python_shim.chmod(0o755)

    data_home = tmp_path / 'xdg data with spaces'
    env = os.environ.copy()
    env.update(
        {
            'PATH': str(bin_dir) + os.pathsep + env.get('PATH', ''),
            'XDG_DATA_HOME': str(data_home),
            'MYAI_TEST_LOG': str(operation_log),
            'MYAI_TEST_REAL_PYTHON': sys.executable,
        }
    )

    first = subprocess.run([str(setup)], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=20)
    assert first.returncode == 0, first.stdout + first.stderr
    assert 'MyAI Linux ist eingerichtet.' in first.stdout
    assert os.access(launcher, os.X_OK)

    desktop_entry = data_home / 'applications/myai-local.desktop'
    installed = desktop_entry.read_text(encoding='utf-8')
    assert 'Exec=/bin/sh "' in installed
    assert 'MyAI release ' in installed and 'start_myai.sh"\nTerminal=true' in installed
    assert 'percent%%' in installed  # desktop-entry field codes are escaped

    # A second setup is the repair/restart path: it rechecks dependencies and
    # recognizes its existing menu entry without replacing it.
    second = subprocess.run([str(setup)], cwd=tmp_path, env=env, text=True, capture_output=True, timeout=20)
    assert second.returncode == 0, second.stdout + second.stderr
    assert 'bereits im Anwendungsmenü eingerichtet' in second.stdout
    assert 'MyAI Linux ist eingerichtet.' in second.stdout
    assert desktop_entry.read_text(encoding='utf-8') == installed

    calls = operation_log.read_text(encoding='utf-8')
    assert calls.count("['-m', 'venv'") == 1
    assert calls.count("'-m', 'pip', '--isolated', 'install'") == 2
    assert calls.count("'-m', 'pip', '--isolated', 'check'") == 2
    assert calls.count('install_linux_desktop.py') == 2
