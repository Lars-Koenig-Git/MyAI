"""The files of MyAI's own code and the licences are the ones Git tracks.

Git records where each file came from and every later change; the Odysseus
starting point is named in NOTICE.md. An exported source copy has no Git, so
the exporter writes the tracked list to SOURCE_FILES.txt; without either the
selection is refused instead of guessing from whatever lies in the folder.
"""

from pathlib import Path
import subprocess

# Code and licence texts that every desktop and Android package carries. No add-on is among them:
# MyAI loads them from their own repositories.
PREFIXES = ('myai/', 'licenses/')
LISTING = 'SOURCE_FILES.txt'


def source_files(root):
    """Return the sorted tracked paths below PREFIXES, relative to the repository root."""
    root = Path(root)
    if (root / '.git').exists():
        try:
            listed = subprocess.run(
                ['git', '-C', str(root), 'ls-files', '-z', '--', *PREFIXES], check=True, capture_output=True
            ).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError('git ls-files failed for the source folders') from exc
        names = [name for name in listed.decode('utf-8').split('\0') if name]
    else:
        listing = root / LISTING
        if listing.is_symlink() or not listing.is_file():
            raise ValueError(f'no Git checkout and no {LISTING}: source selection unknown')
        names = listing.read_text(encoding='utf-8').splitlines()
    return sorted(name for name in names if name.startswith(PREFIXES))


def write_listing(destination, names):
    """Record the exported source selection for a copy that has no Git."""
    with (Path(destination) / LISTING).open('x', encoding='utf-8') as listing:
        listing.write(''.join(name + '\n' for name in sorted(names)))
