#!/usr/bin/env python3
"""Prepare the pinned public image-text model of the photo search; never loads personal data."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
from myai.app.configuration import photo_model_directory  # noqa: E402
from prepare_memory_runtime import prepare  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir', type=Path, help='Use verified files from this directory without a download')
    args = parser.parse_args()
    prepare(ROOT / 'docs/photo-search-runtime.json', photo_model_directory(), args.cache_dir)


if __name__ == '__main__':
    main()
