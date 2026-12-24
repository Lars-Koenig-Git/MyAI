"""The Android core build modules import each other by plain module name."""

from pathlib import Path
import sys

CORE_BUILD = Path(__file__).resolve().parents[2] / 'tools/android/corebuild'
if str(CORE_BUILD) not in sys.path:
    sys.path.insert(0, str(CORE_BUILD))

# The Android tools and their tests need Linux (fcntl, file modes, POSIX paths).
collect_ignore_glob = ['test_*.py'] if sys.platform == 'win32' else []
