"""Synthetic production-adapter checks; no emulator, account or audio access."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / 'platforms/android'


def module(name):
    spec = importlib.util.spec_from_file_location('android_app_' + name, ANDROID / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_capability_precedes_setup_and_unconnected_android_backup():
    calls = []

    async def app(scope, receive, send):
        calls.append(scope['path'])
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'ok'})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=module('shell_capability').guard(app, 'synthetic')),
            base_url='http://127.0.0.1',
        ) as client:
            for cookie in ('', 'myai_shell_cap=wrong', 'myai_shell_cap=synthetic; myai_shell_cap=synthetic'):
                assert (await client.post('/api/auth/setup', headers={'cookie': cookie})).status_code == 403
            cookie = {'cookie': 'myai_shell_cap=synthetic'}
            for path in ('status', 'google', 'google/login', 'create', 'restore'):
                result = await client.post('/api/myai/assistant/backup/' + path, headers=cookie)
                assert result.status_code == 503
                assert 'Android' in result.json()['detail']
            assert calls == []
            assert (await client.get('/api/health', headers=cookie)).status_code == 200
            assert calls == ['/api/health']

    asyncio.run(run())


def test_stable_origin_does_not_silently_move_when_occupied(tmp_path):
    path = tmp_path / 'port.json'
    port_module = module('shell_port')
    first, port = port_module.bind_stable(path)
    try:
        with pytest.raises(RuntimeError, match='belegt'):
            port_module.bind_stable(path)
        assert json.loads(path.read_text()) == {'port': port}
    finally:
        first.close()
    reopened, again = port_module.bind_stable(path)
    try:
        assert again == port
    finally:
        reopened.close()


def test_android_adapter_starts_real_host_in_private_home_without_test_transport(tmp_path):
    # A HOME path catches the actual audit boundary; /tmp-only fixtures do not.
    files = tmp_path / 'home' / 'app-files'
    files.mkdir(parents=True)
    script = (
        'import sys; from pathlib import Path; '
        f'sys.path.insert(0, {str(ANDROID)!r}); import main; '
        f'main.run(Path({str(ROOT)!r}), Path({str(files)!r}))'
    )
    env = {
        'PATH': os.defpath,
        'LANG': 'C.UTF-8',
        'HOME': str(tmp_path / 'home'),
        'TZ': 'Pacific/Honolulu',
        'OPENAI_API_KEY': 'synthetic-must-not-be-inherited',
        'HTTPS_PROXY': 'http://proxy.invalid',
    }
    with (tmp_path / 'host.log').open('w') as log:
        child = subprocess.Popen(
            [sys.executable, '-B', '-c', script], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            ready = files / 'myai-data/.host/ready.json'
            deadline = time.monotonic() + 45
            while not ready.is_file():
                assert child.poll() is None, (tmp_path / 'host.log').read_text()[-2000:]
                if time.monotonic() >= deadline:
                    pytest.fail('Android adapter did not publish readiness')
                time.sleep(0.1)
            state = json.loads(ready.read_text())
            origin = 'http://127.0.0.1:' + str(state['port'])
            with httpx.Client(base_url=origin, trust_env=False, timeout=15) as client:
                assert client.get('/api/health').status_code == 403
                client.cookies.set('myai_shell_cap', state['capability'])
                assert client.get('/api/health').status_code == 200
                assert client.get('/api/myai/assistant/providers').status_code == 401
                credentials = {'username': 'android-host@myai.invalid', 'password': 'synthetic-android-host-passphrase'}
                assert client.post('/api/auth/setup', json=credentials).status_code == 200
                assert client.post('/api/auth/login', json=credentials).status_code == 200
                profile = client.get('/api/myai/profile').json()
                assert profile.get('runtime') == {
                    'platform': 'android',
                    'google_drive_backup': False,
                    'local_voice': False,
                    'android_local_model': False,
                }, profile
                assert client.get('/api/myai/assistant/providers').status_code == 200
                assert client.get('/api/myai/assistant/backup/google').status_code == 503
                assert client.get('/api/myai/assistant/backup/status').json()['android_host'] is True
                password = 'synthetic-backup-passphrase'
                saved = client.post(
                    '/api/myai/assistant/backup/file', json={'password': password, 'confirm_password': password}
                )
                assert saved.status_code == 200 and saved.content.startswith(b'MYAIPWBP'), saved.text[:300]
                assert client.get('/api/myai/calendar/write/targets').json() == {'targets': []}
                writer = '/api/myai/calendar/write/targets/extcal-' + '0' * 32
                assert client.get(writer + '/authorize').status_code == 409
            assert 'synthetic-must-not-be-inherited' not in (tmp_path / 'host.log').read_text()
            assert (files / 'myai-data/.myai-local-assistant-v1').is_file()
            assert not (files / 'myai-host').exists()
        finally:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        # Android can kill its app process without a Python finally block.
        # The activity removes stale readiness before a fresh interpreter start.
        assert child.returncode in (0, -15, -9)


def test_private_status_is_atomic_and_does_not_follow_temporary_symlinks(tmp_path):
    host = module('main')
    path = tmp_path / 'ready.json'
    host.write_private(path, {'status': 'ready'})
    assert json.loads(path.read_text()) == {'status': 'ready'}
    assert path.stat().st_mode & 0o777 == 0o600
    unrelated = tmp_path / 'unrelated'
    unrelated.write_text('preserve')
    path.with_suffix('.tmp').symlink_to(unrelated)
    with pytest.raises(OSError):
        host.write_private(path, {'status': 'different'})
    assert unrelated.read_text() == 'preserve'
    assert json.loads(path.read_text()) == {'status': 'ready'}
