"""The source exporter rejects unexpected inputs and never overwrites output."""

from pathlib import Path
import stat
import sys
from zipfile import ZipFile

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import prepare_public_source as exporter


LISTING = ''.join(name + '\n' for name in ('licenses/LICENSE', 'myai/app/core.py', 'myai/assistant.py'))


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir()
    (root / 'myai/app').mkdir(parents=True)
    (root / 'myai/app/core.py').write_text('print("synthetic")\n')
    (root / 'myai/assistant.py').write_text('print("synthetic")\n')
    licenses = root / 'licenses'
    licenses.mkdir()
    (licenses / 'LICENSE').write_text('synthetic license\n')
    (root / 'myai/data').mkdir()
    (root / 'myai/data/app.db').write_text('local app data\n')
    (root / 'myai/.env').write_text('SYNTHETIC=1\n')
    (root / 'SOURCE_FILES.txt').write_text(LISTING)
    (root / 'readme-source').write_text('public text\n')
    monkeypatch.setattr(exporter, 'ROOT_FILES', ())
    monkeypatch.setattr(exporter, 'MAPPED_FILES', {'readme-source': 'README.md'})
    monkeypatch.setattr(exporter, 'ANDROID_FILES', ())
    return root


def test_export_selection_mapping_permissions_and_no_overwrite(source, tmp_path):
    original = source / 'myai/app/core.py'
    original.chmod(0o755)
    (source / 'myai/app/ignored.pyc').write_bytes(b'compiled')
    files = exporter.selection(source)
    assert files['readme-source'] == 'README.md'
    assert 'myai/app/ignored.pyc' not in files
    assert 'licenses/LICENSE' in files
    assert 'myai/data/app.db' not in files
    assert 'myai/.env' not in files
    output = tmp_path / 'result'
    exporter.export(source, output, files)
    assert (output / 'README.md').read_text() == 'public text\n'
    assert stat.S_IMODE((output / 'myai/app/core.py').stat().st_mode) == stat.S_IMODE(original.stat().st_mode)
    assert (output / 'SOURCE_FILES.txt').read_text() == ''.join(sorted(LISTING.splitlines(keepends=True)))
    assert exporter.selection(output)['licenses/LICENSE'] == 'licenses/LICENSE'
    with pytest.raises(FileExistsError):
        exporter.export(source, output, files)
    assert (output / 'README.md').read_text() == 'public text\n'


def test_rejects_links_in_the_packages(source, tmp_path):
    licence = source / 'licenses/LICENSE'
    licence.unlink()
    licence.symlink_to(tmp_path / 'outside')
    with pytest.raises(ValueError, match='symlink'):
        exporter.selection(source)


def test_rejects_private_key_without_printing_body(source):
    body = 'A' * 64
    (source / 'readme-source').write_text('-----BEGIN PRIVATE KEY-----\n' + body + '\n-----END PRIVATE KEY-----')
    with pytest.raises(ValueError, match='suspicious content') as exc:
        exporter.selection(source)
    assert body not in str(exc.value)


def test_rejects_destination_inside_source_and_symlink_ancestor(source, tmp_path):
    files = exporter.selection(source)
    with pytest.raises(ValueError, match='outside'):
        exporter.export(source, source / 'output', files)
    link = tmp_path / 'link'
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        exporter.export(source, link / 'result', files)


def test_reproducible_source_zip_preserves_names_bytes_and_executable_mode(source, tmp_path):
    original = source / 'myai/app/core.py'
    original.chmod(0o755)
    files = exporter.selection(source)
    first, second = tmp_path / 'first.zip', tmp_path / 'second.zip'
    exporter.export_zip(source, first, files)
    exporter.export_zip(source, second, files)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted('MyAI/' + name for name in files.values())
        assert archive.read('MyAI/README.md') == (source / 'readme-source').read_bytes()
        assert stat.S_IMODE(archive.getinfo('MyAI/myai/app/core.py').external_attr >> 16) == stat.S_IMODE(
            original.stat().st_mode
        )
    with pytest.raises(FileExistsError):
        exporter.export_zip(source, first, files)


def test_pinned_webassembly_needs_its_recorded_checksum(source):
    import hashlib
    import json

    wasm = source / 'myai/web/lib/demo/decoder.wasm'
    wasm.parent.mkdir(parents=True)
    wasm.write_bytes(b'\0asm\1\0\0\0synthetic')
    digest = hashlib.sha256(wasm.read_bytes()).hexdigest()
    (source / 'licenses/web').mkdir()
    (source / 'licenses/web/SOURCES.json').write_text(
        json.dumps({'components': [{'assets': {'static/lib/demo/decoder.wasm': digest}}]})
    )
    listing = source / 'SOURCE_FILES.txt'
    listing.write_text(listing.read_text() + 'myai/web/lib/demo/decoder.wasm\n')
    assert 'myai/web/lib/demo/decoder.wasm' in exporter.selection(source)
    wasm.write_bytes(b'\0asm\1\0\0\0changed')
    with pytest.raises(ValueError, match='suspicious content'):
        exporter.selection(source)


def _pictures(tmp_path):
    from test_source_screenshots import folder

    return folder(tmp_path)


def test_screenshots_fill_the_readme_place_and_land_in_docs_screenshots(source, tmp_path):
    import source_screenshots as shots

    (source / 'readme-source').write_text('# MyAI\n\n' + shots.MARKER + '\n\nWeiter\n')
    files = exporter.selection(source)
    output = tmp_path / 'result'
    exporter.export(source, output, files, shots.read(_pictures(tmp_path)), gallery=True)
    readme = (output / 'README.md').read_text()
    assert '<details>' in readme and 'docs/screenshots/chat-pc-hell.png' in readme and readme.endswith('Weiter\n')
    assert sorted(p.name for p in (output / 'docs/screenshots').iterdir()) == sorted(shots.NAMES)
    assert (source / 'readme-source').read_text().count(shots.MARKER) == 1
    assert 'docs/screenshots' not in (output / 'SOURCE_FILES.txt').read_text()


def test_without_the_option_the_readme_and_the_files_stay_as_they_are(source, tmp_path):
    import source_screenshots as shots

    (source / 'readme-source').write_text(shots.MARKER + '\n')
    output = tmp_path / 'result'
    exporter.export(source, output, exporter.selection(source))
    assert (output / 'README.md').read_text() == shots.MARKER + '\n'
    assert not (output / 'docs/screenshots').exists()


def test_screenshots_without_a_readme_place_leave_no_output(source, tmp_path):
    import source_screenshots as shots

    output = tmp_path / 'result'
    with pytest.raises(ValueError, match='genau eine Stelle'):
        exporter.export(source, output, exporter.selection(source), shots.read(_pictures(tmp_path)), gallery=True)
    assert not output.exists()


def test_a_public_checkout_keeps_its_pictures_on_the_next_export(source, tmp_path):
    import source_screenshots as shots

    first = tmp_path / 'first'
    (source / 'readme-source').write_text(shots.MARKER + '\n')
    exporter.export(source, first, exporter.selection(source), shots.read(_pictures(tmp_path)), gallery=True)
    # The first export has no Git: it is the public checkout of the next export.
    second = tmp_path / 'second'
    images = shots.carried(first)
    exporter.export(first, second, exporter.selection(first), images)
    assert (second / 'README.md').read_text() == (first / 'README.md').read_text()
    assert sorted(p.name for p in (second / 'docs/screenshots').iterdir()) == sorted(shots.NAMES)


def test_screenshots_need_the_output_option(tmp_path, capsys):
    assert exporter.main(['--list', '--screenshots', str(tmp_path)]) == 1
    assert '--screenshots needs --output' in capsys.readouterr().err
