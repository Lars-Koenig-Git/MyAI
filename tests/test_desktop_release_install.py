"""Versioned desktop install with artificial packages and profiles."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from myai.app import configuration

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import install_desktop_release as installer
import prepare_public_source as exporter


def package(tmp_path, version, *, update=None):
    source = tmp_path / f'package-{version}'
    files = {name: str(version).encode() for name in installer.REQUIRED}
    files.update(update or {})
    for name, content in files.items():
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    receipt = {
        'format': 1,
        'version': version,
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    (source / installer.MANIFEST).write_text(json.dumps(receipt), encoding='utf-8')
    return source


def test_retry_upgrade_keeps_profile_launcher_and_other_version(tmp_path, monkeypatch):
    root = tmp_path / 'MyAI installation'
    installed = []
    monkeypatch.setattr(installer, 'setup_dependencies', lambda release, wheels: installed.append(release.name))
    first = package(tmp_path, 101)
    launcher, version = installer.install(first, root)
    assert version == 101
    assert installer.active_version(launcher) == 101
    assert installer.install(first, root) == (launcher, 101)
    assert installed == ['101']
    profile = root / 'assistant'
    profile.mkdir()
    local_note = profile / 'synthetic-profile'
    local_note.write_text('keep me')
    registered = root / configuration.MAIL_REGISTRATION
    registered.write_text('{"google":{"client_id":"synthetic-google"},"microsoft":{"client_id":"synthetic-microsoft"}}')
    calendar_registration = root / configuration.CALENDAR_REGISTRATION
    calendar_registration.write_text('{"microsoft":{"client_id":"synthetic-calendar-microsoft"}}')
    for provider in ('GOOGLE', 'MICROSOFT'):
        for connection in ('MAIL', 'CALENDAR'):
            monkeypatch.delenv(f'MYAI_{connection}_{provider}_CLIENT_ID', raising=False)
    monkeypatch.setattr(configuration, 'ROOT', root / 'releases/101')
    initial_registration = configuration._environment(profile, 8765)
    assert initial_registration['GOOGLE_MAIL_OAUTH_CLIENT_ID'] == 'synthetic-google'
    assert initial_registration['MICROSOFT_MAIL_OAUTH_CLIENT_ID'] == 'synthetic-microsoft'
    assert initial_registration['GOOGLE_CALENDAR_OAUTH_CLIENT_ID'] == 'synthetic-google'
    assert initial_registration['MICROSOFT_CALENDAR_OAUTH_CLIENT_ID'] == 'synthetic-calendar-microsoft'
    launcher_before = launcher.read_bytes()
    second = package(tmp_path, 102)

    def broken(release, wheelhouse):
        assert release.name == '102'
        raise subprocess.CalledProcessError(9, 'artificial-pip')

    with monkeypatch.context() as check:
        check.setattr(installer, 'setup_dependencies', broken)
        with pytest.raises(subprocess.CalledProcessError):
            installer.install(second, root)
    assert launcher.read_bytes() == launcher_before
    assert local_note.read_text() == 'keep me'
    assert installer.install(second, root) == (launcher, 102)
    assert installer.active_version(launcher) == 102
    assert local_note.read_text() == 'keep me'
    monkeypatch.setattr(configuration, 'ROOT', root / 'releases/102')
    updated_registration = configuration._environment(profile, 8765)
    for provider in ('GOOGLE', 'MICROSOFT'):
        for connection in ('MAIL', 'CALENDAR'):
            name = f'{provider}_{connection}_OAUTH_CLIENT_ID'
            assert updated_registration[name] == initial_registration[name]
    assert not (root / 'releases/102' / registered.name).exists()
    assert not (root / 'releases/102' / calendar_registration.name).exists()
    assert (root / 'releases/101/run_myai.py').read_bytes() == b'101'
    assert (root / 'releases/102/run_myai.py').read_bytes() == b'102'
    assert installed == ['101', '102']
    with pytest.raises(ValueError, match='neuere'):
        installer.install(first, root)


def test_start_menu_icon_stays_beside_the_launcher_across_updates(tmp_path, monkeypatch):
    root = tmp_path / 'installation'
    monkeypatch.setattr(installer, 'setup_dependencies', lambda *_: None)
    icon = root / 'myai.ico'
    first = package(tmp_path, 101, update={installer.ICON: b'icon 101'})
    launcher, _ = installer.install(first, root)
    assert icon.parent == launcher.parent
    assert icon.read_bytes() == b'icon 101'
    icon.unlink()
    installer.install(first, root)  # running the setup again restores it
    assert icon.read_bytes() == b'icon 101'
    installer.install(package(tmp_path, 102, update={installer.ICON: b'icon 102'}), root)
    assert icon.read_bytes() == b'icon 102'
    # The entry script looks for the icon under exactly these two paths.
    script = (exporter.ROOT / 'tools/install_windows_desktop.ps1').read_text(encoding='utf-8')
    windows_path = installer.ICON.replace('/', '\\')
    assert f"$icon = Join-Path $root '{windows_path}'" in script
    assert f"$icon = Join-Path $root '{icon.name}'" in script
    assert script.count('$shortcut.IconLocation = "$icon,0"') == 2  # new entry and existing entry
    assert (exporter.ROOT / installer.ICON).is_file()


def test_tampered_package_cannot_activate(tmp_path, monkeypatch):
    root = tmp_path / 'installation'
    source = package(tmp_path, 101)
    (source / 'run_myai.py').write_text('altered')
    monkeypatch.setattr(installer, 'setup_dependencies', lambda *_: pytest.fail('must validate before dependencies'))
    with pytest.raises(ValueError, match='verändert'):
        installer.install(source, root)
    assert not (root / 'releases/101').exists()
    assert not list(root.glob('start-myai.*'))


def test_current_source_selection_can_be_installed_without_exporting_a_copy():
    files = exporter.selection(exporter.ROOT)
    installer.validate_payload_paths(files.values())
    assert 'mail-oauth.json' not in files.values()
    assert 'calendar-oauth.json' not in files.values()


def test_missing_desktop_component_stops_export_and_install(tmp_path):
    source = package(tmp_path, 101)
    required = 'myai/app/background_once.py'
    selected = {name: name for name in installer.REQUIRED if name != required}
    output = tmp_path / 'desktop.zip'
    with pytest.raises(ValueError, match=required):
        exporter.export_zip(source, output, selected, desktop_version=101)
    assert not output.exists()

    receipt = source / installer.MANIFEST
    data = json.loads(receipt.read_bytes())
    del data['files'][required]
    receipt.write_text(json.dumps(data))
    destination = tmp_path / 'installed'
    with pytest.raises(ValueError, match=required):
        installer.install(source, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    'name',
    [
        'tools/../../assistant/data',
        'tools/CON.py',
        'tools/../run_myai.py',
        'run_MYAI.py',
        'runtime-data/assistant/private',
        'tools/run.py:alt',
        'desktop-release.json',
        '.VENV',
    ],
)
def test_package_paths_are_portable_and_stay_in_release(tmp_path, name):
    source = package(tmp_path, 101)
    receipt = source / installer.MANIFEST
    data = json.loads(receipt.read_bytes())
    data['files'][name] = '0' * 64
    receipt.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Paketpfad'):
        installer.manifest_files(source)


def test_foreign_launcher_and_install_lock_are_respected(tmp_path, monkeypatch):
    root = tmp_path / 'install-root'
    root.mkdir()
    launcher = root / ('start-myai.cmd' if sys.platform == 'win32' else 'start-myai.sh')
    launcher.write_bytes(b'other launcher')
    source = package(tmp_path, 101)
    monkeypatch.setattr(installer, 'setup_dependencies', lambda *_: pytest.fail('must validate before dependencies'))
    with pytest.raises(ValueError, match='andere Datei'):
        installer.install(source, root)
    assert launcher.read_bytes() == b'other launcher'
    with installer.install_lock(root):
        with pytest.raises(ValueError, match='bereits installiert'):
            installer.install(source, root)


def test_linux_xdg_menu_rejects_relative_directory(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_DATA_HOME', 'relative/menu')
    with pytest.raises(ValueError, match='absoluter Pfad'):
        installer.linux_data_home()
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path))
    assert installer.linux_data_home() == tmp_path


@pytest.mark.parametrize('component', ['voice', 'memory'])
def test_optional_assets_are_applied_before_activation_and_can_be_installed_later(tmp_path, monkeypatch, component):
    root = tmp_path / 'installation'
    first = package(tmp_path, 101)
    second = package(tmp_path, 102)
    monkeypatch.setattr(installer, 'setup_dependencies', lambda *_: None)
    launcher, _ = installer.install(first, root)
    calls = []

    def prepare(release, cache):
        calls.append(release.name)
        assert installer.active_version(launcher) == 101
        if release.name == '102':
            raise ValueError('bad synthetic asset')

    monkeypatch.setattr(installer, f'setup_{component}', prepare)
    options = {f'with_{component}': True}
    installer.install(first, root, **options)
    with pytest.raises(ValueError, match='bad synthetic asset'):
        installer.install(second, root, **options)
    assert installer.active_version(launcher) == 101
    assert calls == ['101', '102']


def test_versioned_releases_share_verified_memory_model_files(tmp_path):
    root = Path(__file__).resolve().parents[1]
    install_root = tmp_path / 'install'
    cache = tmp_path / 'cache'
    cache.mkdir()
    content = b'synthetic search model'
    (cache / 'model.onnx').write_bytes(content)
    manifest = {
        'model': 'test',
        'source': {'repo': 'test', 'revision': 'test'},
        'files': [{'path': 'model.onnx', 'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}],
    }

    old_model = None
    for version, local_cache in [('101', cache), ('102', tmp_path / 'unavailable-cache'), ('103', cache)]:
        release = install_root / 'releases' / version
        for name in (
            'tools/prepare_memory_runtime.py',
            'myai/app/__init__.py',
            'myai/app/configuration.py',
            'myai/terminal.py',
        ):
            target = release / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / name, target)
        (release / installer.MANIFEST).write_text('{}', encoding='utf-8')
        (release / 'docs').mkdir()
        if version == '103':
            manifest['files'][0]['sha256'] = '0' * 64
        manifest_data = json.dumps(manifest).encode()
        (release / 'docs/memory-runtime.json').write_bytes(manifest_data)
        result = subprocess.run(
            [sys.executable, '-B', str(release / 'tools/prepare_memory_runtime.py'), '--cache-dir', str(local_cache)],
            cwd=release,
            capture_output=True,
        )
        assert (result.returncode == 0) == (version != '103'), result.stderr
        assert not (release / 'runtime-assets').exists()
        model_identity = hashlib.sha256(manifest_data).hexdigest()[:24]
        model = install_root / 'runtime-assets/memory/models' / model_identity / 'model.onnx'
        if version == '101':
            old_model = model
        assert old_model.read_bytes() == content
        if version == '102':
            assert model == old_model
        if version == '103':
            assert not model.exists()


def test_update_with_a_new_search_model_is_reported(tmp_path):
    root, release = tmp_path / 'install', tmp_path / 'install/releases/102'
    (release / 'docs').mkdir(parents=True)
    (release / 'docs/memory-runtime.json').write_bytes(b'{"model": "new"}')
    assert not installer.memory_model_missing(root, release)  # never set up: no notice
    (root / 'runtime-assets/memory/models/older-model').mkdir(parents=True)
    assert installer.memory_model_missing(root, release)
    identity = hashlib.sha256(b'{"model": "new"}').hexdigest()[:24]
    (root / 'runtime-assets/memory/models' / identity).mkdir()
    assert not installer.memory_model_missing(root, release)
