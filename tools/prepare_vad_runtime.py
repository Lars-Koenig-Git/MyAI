"""Load the pinned Silero VAD runtime into runtime-assets/vad (E3).

Only the files, URLs, sizes and SHA-256 from docs/vad-runtime.json; nothing else
is trusted. With --cache a folder with the same file names is used offline.
"""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from myai.app import voice_vad  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, help='offline folder with the pinned files')
    args = parser.parse_args()
    cache = args.cache.resolve() if args.cache else None
    voice_vad.install(cache)
    missing = [name for name in voice_vad.files() if voice_vad.checked(name) is None]
    if missing:
        raise SystemExit('Nicht geprüft: ' + ', '.join(missing))
    print('Sprechpausen-Erkennung (Silero VAD) liegt geprüft unter', voice_vad.VAD_ROOT)


if __name__ == '__main__':
    main()
