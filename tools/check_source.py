#!/usr/bin/env python3
"""Export the source and run the Python and JavaScript tests in the exported copy.

On Windows the Python part runs WINDOWS_TESTS (tools/source_tests.py), elsewhere the complete suite.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from source_tests import WINDOWS_TESTS


ROOT = Path(__file__).resolve().parents[1]


def check(source, *options):
    """Run pytest and node --test in the copy; both always run, the result is non-zero if either failed."""
    source = Path(source)
    tests = WINDOWS_TESTS if sys.platform == 'win32' else ()
    python = subprocess.run(
        (sys.executable, '-m', 'pytest', '-q', *options, *tests), cwd=source, check=False
    ).returncode
    node = shutil.which('node')
    scripts = sorted(path.relative_to(source).as_posix() for path in (source / 'tests').glob('*.test.mjs'))
    if node is None or not scripts:
        print('Node.js fehlt oder der Export hat keine JavaScript-Tests.', file=sys.stderr)
        return python or 1
    # The tests call Python tools with the Python of this run and read their output as UTF-8.
    env = {**os.environ, 'MYAI_PYTHON': sys.executable, 'PYTHONIOENCODING': 'utf-8'}
    javascript = subprocess.run((node, '--test', *scripts), cwd=source, env=env, check=False).returncode
    return python or javascript


def main():
    exporter = ROOT / 'tools/prepare_public_source.py'
    if not exporter.is_file():
        return check(ROOT)
    windows = sys.platform == 'win32'
    # The usual temporary folder on Windows lies below AppData, where MyAI refuses to keep a person's files.
    place = ROOT.parent if windows else None
    with TemporaryDirectory(prefix='myai-', dir=place, ignore_cleanup_errors=windows) as temp:
        options = ()
        if windows:
            options = (f'--basetemp={Path(temp) / "b"}',)  # a short path: Windows limits the length
            scratch = Path(temp) / 't'
            scratch.mkdir()
            os.environ['TEMP'] = os.environ['TMP'] = str(scratch)
        source = Path(temp) / 'MyAI'
        result = subprocess.run((sys.executable, str(exporter), '--output', str(source)), cwd=ROOT, check=False)
        return result.returncode or check(source, *options)


if __name__ == '__main__':
    raise SystemExit(main())
