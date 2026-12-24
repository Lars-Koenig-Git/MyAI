"""N1 a: SQLCipher kommt in jeden Bau und jede Einrichtung nur gegen eine festgelegte sha256, sonst Abbruch.

Desktop (Linux, Windows, installiertes Paket, Entwicklung): pip mit ``--require-hashes`` und
``requirements-brain-db.lock``; pip bricht bei einer abweichenden Datei ab. Android: das Quellarchiv, der gebaute
Treiber und die nativen Bibliotheken je ABI (tools/android/sqlcipher-build-inputs.json).
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import install_desktop_release as installer  # noqa: E402

_SHA = re.compile(r'[0-9a-f]{64}\Z')


def test_every_sqlcipher_wheel_of_the_desktop_is_pinned():
    lines = [line for line in (ROOT / 'requirements-brain-db.lock').read_text().splitlines() if line.strip()]
    pinned = [line for line in lines if not line.startswith('#')]
    assert len(pinned) == 2  # Linux x64 / Python 3.13 and Windows x64 / Python 3.14
    for line in pinned:
        assert re.fullmatch(r'sqlcipher3==[0-9.]+ ; .+ --hash=sha256:[0-9a-f]{64}', line), line


@pytest.mark.parametrize(
    'path, pattern',
    [
        pytest.param(
            'Makefile',
            r'--require-hashes[^\n]*\\\n[^\n]*-r requirements-brain-db\.lock',
            marks=pytest.mark.skipif(not (ROOT / 'Makefile').exists(), reason='the public source has no Makefile'),
        ),
        ('setup_myai_linux.sh', r'--require-hashes \\\n(?:[^\n]*\\\n)*[^\n]*requirements-brain-db\.lock'),
        ('setup_myai_windows.cmd', r'--require-hashes [^\n]*requirements-brain-db\.lock'),
    ],
)
def test_every_desktop_setup_installs_sqlcipher_only_against_its_pin(path, pattern):
    text = (ROOT / path).read_text()
    assert re.search(pattern, text), path
    assert '--only-binary=:all:' in text


def test_the_installed_package_refuses_a_file_that_does_not_match_with_a_clear_message(tmp_path, monkeypatch):
    calls = []

    class Builder:
        def __init__(self, **kwargs):
            pass

        def create(self, path):
            pass

    def pip(command, **kwargs):
        calls.append(command)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(installer.venv, 'EnvBuilder', Builder)
    monkeypatch.setattr(installer.subprocess, 'run', pip)
    with pytest.raises(ValueError, match='festgelegten Prüfsumme.*bisherige MyAI-Version bleibt aktiv'):
        installer.setup_dependencies(tmp_path, None)
    (command,) = calls
    assert '--require-hashes' in command and '--only-binary=:all:' in command
    assert command[command.index('requirements-brain-db.lock') - 1] == '-r'


def test_android_pins_the_source_the_driver_and_the_native_libraries():
    sys.path.insert(0, str(ROOT / 'tools/android'))
    import build_sqlcipher

    inputs = json.loads((ROOT / 'tools/android/sqlcipher-build-inputs.json').read_text())
    assert inputs['source']['sdist_sha256'] == build_sqlcipher.SOURCE_SHA256
    assert inputs['architectures']
    for arch in inputs['architectures'].values():
        assert _SHA.fullmatch(arch['driver_sha256'])
        assert arch['native_libraries'] and all(_SHA.fullmatch(value) for value in arch['native_libraries'].values())
