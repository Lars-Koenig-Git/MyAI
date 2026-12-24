import os
from pathlib import Path
import subprocess
import sys

import pytest

from myai.app import configuration


def test_environment_does_not_inherit_cloud_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(configuration, 'ROOT', tmp_path)
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'synthetic-secret')
    monkeypatch.setenv('HTTP_PROXY', 'http://synthetic.invalid')
    env = configuration.local_environment(tmp_path / 'runtime-data' / 'example', 8765)
    assert 'ANTHROPIC_API_KEY' not in env
    assert 'HTTP_PROXY' not in env
    assert env['AUTH_ENABLED'] == 'true'
    assert env.get('HOME') == os.environ.get('HOME')


def test_unmarked_data_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(configuration, 'ROOT', tmp_path)
    folder = tmp_path / 'runtime-data' / 'unmarked'
    folder.mkdir(parents=True)
    (folder / 'synthetic.txt').write_text('Existing unmarked content')
    with pytest.raises(ValueError):
        configuration.local_environment(folder, 8765)


def test_demo_guard_rejects_network_children_and_reference_reads():
    root = Path(__file__).resolve().parents[1]
    code = '''
import socket, subprocess
from pathlib import Path
from myai.app.guard import install_demo_guard
install_demo_guard()
actions = [lambda: socket.socket().connect(('127.0.0.1', 9)),
           lambda: socket.getaddrinfo('example.invalid', 443),
           lambda: subprocess.run(['/bin/true']),
           lambda: (Path.home() / 'myai-outside-test' / 'example.txt').read_text()]
for action in actions:
    try: action()
    except PermissionError: pass
    else: raise AssertionError('Blocked action unexpectedly allowed')
print('guard passed')
'''
    names = ('HOME', 'PATH', 'SystemRoot', 'WINDIR', 'USERPROFILE', 'TEMP', 'TMP')
    env = {name: os.environ[name] for name in names if name in os.environ}
    result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'guard passed'
