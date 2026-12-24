"""Screenshots for the README of the exported source; the development repository never holds them.

``--screenshots DIR`` of tools/prepare_public_source.py names a folder with exactly sixteen PNG files
(four views, each for the computer and for the phone, in the light and in the dark theme). The exporter copies them to docs/screenshots/
of the export and replaces <!-- screenshots --> in its README by a gallery. An export made from a
public checkout without that option keeps the images that checkout already carries.
"""

import os
from pathlib import Path
import re

FOLDER = 'docs/screenshots'
MARKER = '<!-- screenshots -->'
END = '<!-- /screenshots -->'
VIEWS = (
    ('chat', 'Chat mit Recherche und Quellen'),
    ('projekt', 'Projekt'),
    ('dokument', 'Dokument'),
    ('todo', 'To-do'),
)
THEMES = ('hell', 'dunkel')
NAMES = tuple(f'{view}-{device}-{theme}.png' for view, _ in VIEWS for device in ('pc', 'mobil') for theme in THEMES)
MAX_BYTES = 5_000_000
PNG = b'\x89PNG\r\n\x1a\n'
_BLOCK = re.compile(re.escape(MARKER) + '(?:.*?' + re.escape(END) + ')?', re.DOTALL)


def _width(name, content):
    """Pixel width from the PNG header; refuses anything that is not a plain PNG within the size limit."""
    if not content.startswith(PNG) or content[12:16] != b'IHDR' or len(content) > MAX_BYTES:
        raise ValueError(f'Screenshot ist kein PNG oder zu groß (höchstens {MAX_BYTES // 1_000_000} MB): {name}')
    return int.from_bytes(content[16:20], 'big')


def read(directory):
    """{name: bytes} of a folder that holds exactly the sixteen screenshots, each a regular PNG file."""
    directory = Path(os.path.abspath(directory))
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f'Screenshot-Ordner fehlt oder ist ein Link: {directory}')
    found = {entry.name for entry in directory.iterdir()}
    if found != set(NAMES):
        problems = [f'fehlt: {name}' for name in NAMES if name not in found]
        problems += [f'unerwartet: {name}' for name in sorted(found - set(NAMES))]
        raise ValueError('Screenshot-Ordner braucht genau diese sechzehn Dateien (' + ', '.join(problems) + ')')
    images = {}
    for name in NAMES:
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Screenshot ist keine einfache Datei: {name}')
        images[name] = path.read_bytes()
    widths = {name: _width(name, content) for name, content in images.items()}
    for view, _ in VIEWS:
        for theme in THEMES:
            if widths[f'{view}-pc-{theme}.png'] <= widths[f'{view}-mobil-{theme}.png']:
                raise ValueError(f'{view}-{theme}: das Handy-Bild muss schmaler sein als das Computer-Bild')
    return images


def carried(root):
    """The screenshots a public checkout already holds; skip the development tree with its separate README."""
    root = Path(root)
    folder = root / FOLDER
    if (root / 'docs/public/README.md').exists() or not folder.exists():
        return {}
    return read(folder)


def _table(device, place, width):
    """One table of the folded part: every view on this device, light beside dark."""
    rows = ''.join(
        f'| {title} | '
        + ' | '.join(
            f'<img src="{FOLDER}/{view}-{device}-{theme}.png" alt="{title} {place}, {theme}" width="{width}">'
            for theme in THEMES
        )
        + ' |\n'
        for view, title in VIEWS
    )
    return f'| Ansicht {place} | Hell | Dunkel |\n| --- | --- | --- |\n{rows}\n'


def gallery():
    """The README gallery: the chat light on the computer and dark on the phone, every view in both themes folded."""
    return (
        f'{MARKER}\n'
        '<p align="center">\n'
        f'  <img src="{FOLDER}/chat-pc-hell.png" alt="MyAI am Computer im hellen Design: ein Chat mit einer '
        'Recherche, unter der Antwort stehen die Quellen" width="75%">\n'
        f'  <img src="{FOLDER}/chat-mobil-dunkel.png" alt="Derselbe Chat auf dem Handy im dunklen Design" '
        'width="21.6%">\n'
        '</p>\n\n'
        '<details>\n'
        '<summary>Alle Ansichten, hell und dunkel: Chat, Projekt, Dokument und To-do</summary>\n\n'
        f'{_table("pc", "am Computer", 400)}'
        f'{_table("mobil", "auf dem Handy", 200)}'
        '</details>\n\n'
        '*Alle Bilder zeigen erfundene Beispiele, keine echten Konten oder Nachrichten. '
        'Die Handy-Bilder zeigen MyAI in einem Browserfenster von 390 Pixeln Breite.*\n'
        f'{END}'
    )


def with_gallery(readme):
    """README text with its single <!-- screenshots --> place (or an earlier gallery) replaced."""
    if len(_BLOCK.findall(readme)) != 1:
        raise ValueError(f'Die README braucht genau eine Stelle {MARKER} für die Screenshots')
    return _BLOCK.sub(lambda _: gallery(), readme)
