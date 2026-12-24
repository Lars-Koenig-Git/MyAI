"""The README of an export shows the screenshots it is given, and only those."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import source_screenshots as shots


def png(width):
    """The start of a PNG file: signature and header chunk with the given pixel width."""
    return (
        shots.PNG
        + (13).to_bytes(4, 'big')
        + b'IHDR'
        + width.to_bytes(4, 'big')
        + (600).to_bytes(4, 'big')
        + b'\x08\x02\0\0\0'
    )


def folder(tmp_path, **override):
    directory = tmp_path / 'pictures'
    directory.mkdir()
    for name in shots.NAMES:
        (directory / name).write_bytes(override.get(name, png(390 if '-mobil-' in name else 1280)))
    return directory


def test_reads_exactly_the_sixteen_pictures(tmp_path):
    images = shots.read(folder(tmp_path))
    assert sorted(images) == sorted(
        f'{part}-{theme}.png'
        for part in (
            ['chat-pc', 'chat-mobil', 'projekt-pc', 'projekt-mobil']
            + ['dokument-pc', 'dokument-mobil', 'todo-pc', 'todo-mobil']
        )
        for theme in ('hell', 'dunkel')
    )


def test_refuses_missing_extra_linked_oversized_and_swapped_pictures(tmp_path):
    directory = folder(tmp_path)
    (directory / 'todo-mobil-dunkel.png').unlink()
    with pytest.raises(ValueError, match='fehlt: todo-mobil-dunkel.png'):
        shots.read(directory)
    (directory / 'todo-mobil-dunkel.png').write_bytes(png(390))
    (directory / 'extra.png').write_bytes(png(10))
    with pytest.raises(ValueError, match='unerwartet: extra.png'):
        shots.read(directory)
    (directory / 'extra.png').unlink()
    (directory / 'chat-pc-hell.png').write_bytes(b'not a png')
    with pytest.raises(ValueError, match='kein PNG'):
        shots.read(directory)
    (directory / 'chat-pc-hell.png').write_bytes(png(1280) + b'\0' * shots.MAX_BYTES)
    with pytest.raises(ValueError, match='zu groß'):
        shots.read(directory)
    (directory / 'chat-pc-hell.png').unlink()
    (directory / 'chat-pc-hell.png').symlink_to(directory / 'todo-pc-hell.png')
    with pytest.raises(ValueError, match='einfache Datei'):
        shots.read(directory)
    (directory / 'chat-pc-hell.png').unlink()
    (directory / 'chat-pc-hell.png').write_bytes(png(200))
    with pytest.raises(ValueError, match='schmaler'):
        shots.read(directory)


def test_gallery_has_light_and_dark_chat_on_top_folded_rest_alt_texts_and_notes():
    text = shots.gallery()
    assert text.startswith(shots.MARKER) and text.endswith(shots.END)
    top, folded = text.split('<details>')
    assert 'chat-pc-hell.png' in top and 'chat-mobil-dunkel.png' in top
    for name in shots.NAMES:
        assert f'src="docs/screenshots/{name}"' in folded
    assert text.count('alt="') == 18 and 'alt=""' not in text
    assert 'erfundene Beispiele' in text and '390 Pixeln' in text


def test_gallery_replaces_the_marker_or_an_earlier_gallery_once():
    first = shots.with_gallery('# MyAI\n\n' + shots.MARKER + '\n\nWeiter\n')
    assert shots.MARKER in first and '<details>' in first and first.endswith('Weiter\n')
    assert shots.with_gallery(first) == first
    with pytest.raises(ValueError, match='genau eine Stelle'):
        shots.with_gallery('# MyAI\n')
    with pytest.raises(ValueError, match='genau eine Stelle'):
        shots.with_gallery(shots.MARKER + '\n' + shots.MARKER + '\n')


def test_public_copy_and_git_checkout_carry_pictures_but_development_tree_does_not(tmp_path):
    public = tmp_path / 'public'
    public.mkdir()
    assert shots.carried(public) == {}
    target = public / shots.FOLDER
    target.parent.mkdir(parents=True)
    target.mkdir()
    for name in shots.NAMES:
        (target / name).write_bytes(png(390 if '-mobil-' in name else 1280))
    assert sorted(shots.carried(public)) == sorted(shots.NAMES)
    (public / '.git').mkdir()
    assert sorted(shots.carried(public)) == sorted(shots.NAMES)
    (public / 'docs/public').mkdir()
    (public / 'docs/public/README.md').touch()
    assert shots.carried(public) == {}
