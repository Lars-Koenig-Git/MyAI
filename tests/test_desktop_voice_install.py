"""Install only verified public speech inputs and reuse them across releases."""

import hashlib
import json
import subprocess
import sys

import pytest

from myai.app import configuration, voice_assets_install as setup, voice_process


def pin(data):
    return {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def test_linux_avx2_requires_supported_flags_on_every_cpu(tmp_path):
    cpuinfo = tmp_path / 'cpuinfo'
    assert not voice_process.linux_avx2_supported(cpuinfo)
    full = 'flags : sse4_2 avx avx2 bmi2 fma f16c'
    cpuinfo.write_text(full + '\n' + full + '\n')
    assert voice_process.linux_avx2_supported(cpuinfo)
    cpuinfo.write_text(full + '\nflags : sse4_2 avx bmi2 fma f16c\n')
    assert not voice_process.linux_avx2_supported(cpuinfo)


def test_voice_assets_use_stable_install_directory(monkeypatch, tmp_path):
    original = tmp_path / 'checkout'
    monkeypatch.setattr(configuration, 'ROOT', original)
    assert configuration.desktop_voice_assets() == original / 'runtime-assets/voice'
    installed = tmp_path / 'MyAI'
    previous = None
    for version in ('10301', '10302'):
        root = installed / 'releases' / version
        root.mkdir(parents=True)
        (root / 'DESKTOP-RELEASE.json').write_text('{}')
        (root / 'docs').mkdir()
        model_pins = root / 'docs/voice-runtime.json'
        model_pins.write_text(
            json.dumps({'files': [{'path': name, **pin(name.encode())} for name in configuration.DESKTOP_VOICE_MODELS]})
        )
        monkeypatch.setattr(configuration, 'ROOT', root)
        assets = configuration.desktop_voice_assets()
        assert assets.parent == installed / 'voice'
        assert previous is None or previous == assets
        previous = assets
    model_pins.write_text(json.dumps({'files': [{'path': 'ggml-small-q5_1.bin', **pin(b'new public model')}]}))
    assert configuration.desktop_voice_assets() != previous


def test_verified_voice_file_reused_without_source(monkeypatch, tmp_path):
    offline = tmp_path / 'cache'
    offline.mkdir()
    data = b'synthetic public speech file'
    name = 'model.bin'
    (offline / name).write_bytes(data)
    destination = tmp_path / 'persistent' / 'voice' / name
    setup.write_verified(destination, pin(data), 'https://example.test/fixture', offline)
    (offline / name).unlink()
    monkeypatch.setattr(setup, 'build_opener', lambda *_: pytest.fail('valid asset must not download'))
    setup.write_verified(destination, pin(data), 'https://example.test/fixture', None)
    assert destination.read_bytes() == data


@pytest.mark.parametrize('invalid', [b'short', b'type', b'synthetic copy with trailing bytes'])
def test_failed_asset_never_replaces_existing_file(tmp_path, invalid):
    offline = tmp_path / 'cache'
    offline.mkdir()
    (offline / 'model.bin').write_bytes(invalid)
    destination = tmp_path / 'private-target' / 'model.bin'
    destination.parent.mkdir()
    destination.write_bytes(b'previous')
    with pytest.raises(ValueError, match='Sprachdatei'):
        setup.write_verified(destination, pin(b'good'), 'https://example.test/fixture', offline)
    assert destination.read_bytes() == b'previous'
    assert list(destination.parent.iterdir()) == [destination]


def test_asset_link_denied_before_read_or_replace(monkeypatch, tmp_path):
    target = tmp_path / 'model.bin'
    try:
        target.symlink_to(tmp_path / 'foreign.bin')
    except OSError:
        pytest.skip('creating symlinks is unavailable')
    monkeypatch.setattr(setup, 'build_opener', lambda *_: pytest.fail('linked path must not download'))
    with pytest.raises(ValueError, match='verlinkt'):
        setup.write_verified(target, pin(b'artificial'), 'https://example.test/fixture', None)
    with pytest.raises(PermissionError, match='verlinkt'):
        voice_process._verify(target)


def test_guard_allows_only_pinned_asset_reads(tmp_path):
    code = '''
from pathlib import Path
import sys
from myai.app import guard
home = Path(sys.argv[1]).resolve()
Path.home = classmethod(lambda cls: home)
guard.ASSETS = home / 'voice' / 'pinned'
guard.MANAGED = True
guard.ASSETS.mkdir(parents=True)
model = guard.ASSETS / 'model'
foreign = guard.ASSETS / 'foreign'
neighbor = home / 'private'
for file in (model, foreign, neighbor):
    file.write_text('synthetic')
guard.installed_voice_paths = lambda: {guard.ASSETS, model}
guard.install_demo_guard()
assert model.read_text() == 'synthetic'
for action in (foreign.read_text, neighbor.read_text, lambda: model.write_text('changed')):
    try:
        action()
    except PermissionError:
        pass
    else:
        raise AssertionError('unauthorized file access')
'''
    child = subprocess.run(
        [sys.executable, '-B', '-c', code, str(tmp_path)], capture_output=True, text=True, timeout=35
    )
    assert child.returncode == 0, child.stderr
