#!/usr/bin/env python3
"""Run a synthetic full ASGI text chat with selected native imports unavailable.

Each scenario has a separate child and disposable data. This is a desktop
fallback experiment, not an Android test; model HTTP is replaced in-process.
"""

import hashlib
import importlib.abc
import importlib.machinery
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
GROUPS = {
    'pillow': ('PIL',),
    'lxml': ('lxml',),
    'numpy': ('numpy',),
    'greenlet': ('greenlet',),
    'jh2': ('jh2',),
    'charset-normalizer': ('charset_normalizer',),
    'sqlalchemy-c': ('sqlalchemy.cyextension',),
}


class BlockNative(importlib.abc.MetaPathFinder):
    def __init__(self, groups, path):
        self.prefixes = tuple(p for group in groups for p in GROUPS[group])
        self.path = path

    def find_spec(self, fullname, path=None, target=None):
        if not any(fullname == p or fullname.startswith(p + '.') for p in self.prefixes):
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec and isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
            record = {'blocked': fullname, 'stack': traceback.format_stack(limit=14)[:-1]}
            with open(self.path, 'a', encoding='utf-8') as stream:
                stream.write(json.dumps(record) + '\n')
            raise ModuleNotFoundError('Synthetic missing native module: ' + fullname, name=fullname)
        return None


def serve(port, groups, audit):
    sys.meta_path.insert(0, BlockNative(groups, audit))
    import httpx
    import uvicorn
    from contextlib import contextmanager
    from myai.app.server import create_app

    app = create_app()
    from myai.app import network
    from myai.engine import llm_core

    @contextmanager
    def synthetic_network(url, *, public_only=False):
        assert url == 'https://api.openai.com/v1/chat/completions'
        yield

    async def response(request):
        assert str(request.url) == 'https://api.openai.com/v1/chat/completions'
        assert request.headers.get('authorization') == 'Bearer synthetic-key'
        frame = {'choices': [{'delta': {'content': 'Synthetische Sperrprobe erfolgreich.'}}]}
        return httpx.Response(
            200,
            text='data: ' + json.dumps(frame) + '\n\ndata: [DONE]\n\n',
            headers={'content-type': 'text/event-stream'},
        )

    real_client = httpx.AsyncClient

    def synthetic_client(*args, **kwargs):
        assert kwargs.get('trust_env') is False and kwargs.get('follow_redirects') is False
        return real_client(*args, transport=httpx.MockTransport(response), **kwargs)

    network.network_access = synthetic_network
    llm_core.httpx.AsyncClient = synthetic_client
    uvicorn.run(app, host='127.0.0.1', port=port, access_log=False)


def scenario(groups):
    import httpx
    from myai.app.configuration import local_environment

    with tempfile.TemporaryDirectory(prefix='myai-import-block-') as tmp:
        root = Path(tmp)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        env = local_environment(root / 'data', port)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        audit = root / 'blocked.jsonl'
        logpath = root / 'log'
        stage = 'startup'
        problem = None
        with logpath.open('w+', encoding='utf-8') as log:
            process = subprocess.Popen(
                [sys.executable, __file__, '--serve', str(port), ','.join(groups), str(audit)],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=30) as c:
                    deadline = time.monotonic() + 35
                    while True:
                        if process.poll() is not None:
                            raise RuntimeError(f'host exited during startup ({process.returncode})')
                        if time.monotonic() >= deadline:
                            raise TimeoutError('host startup timed out')
                        try:
                            if c.get('/api/health').status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        time.sleep(0.1)
                    stage = 'authentication'

                    def request(method, url, **kwargs):
                        r = c.request(method, url, **kwargs)
                        if not r.is_success:
                            raise RuntimeError(f'{method} {url}: HTTP {r.status_code}: {r.text[:500]}')
                        return r

                    cred = {'username': 'block-probe@myai.invalid', 'password': 'synthetic-block-probe-password'}
                    request('POST', '/api/auth/setup', json=cred)
                    request('POST', '/api/auth/login', json=cred)
                    request('GET', '/')
                    request(
                        'POST',
                        '/api/myai/assistant/providers',
                        json={'provider': 'openai', 'model': 'synthetic-model', 'api_key': 'synthetic-key'},
                    )
                    stage = 'text_chat'
                    chat = request(
                        'POST',
                        '/api/myai/assistant/chat',
                        json={'provider': 'openai', 'message': 'Synthetische Sperrprobe', 'timezone': 'Europe/Berlin'},
                    )
                    frames = [
                        json.loads(x[6:])
                        for x in chat.text.splitlines()
                        if x.startswith('data: ') and x != 'data: [DONE]'
                    ]
                    assert not any('error' in f for f in frames), frames
                    assert any('Synthetische Sperrprobe erfolgreich.' in str(f.get('delta', '')) for f in frames), (
                        frames
                    )
                    stage = 'shutdown'
                process.send_signal(signal.SIGINT)
                process.wait(timeout=15)
                if process.returncode:
                    raise RuntimeError(f'host exit {process.returncode}')
                stage = 'passed'
            except Exception as exc:
                problem = f'{type(exc).__name__}: {exc}'
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
            log.flush()
            log.seek(0)
            output = log.read()
        blocks = [json.loads(x) for x in audit.read_text().splitlines()] if audit.exists() else []
        return {
            'groups': groups,
            'status': 'passed' if stage == 'passed' else 'failed',
            'stage': stage,
            'problem': problem,
            'blocked_attempts': blocks,
            'log_tail': output[-9000:] if problem else '',
            'startup_complete': 'Application startup complete.' in output,
            'shutdown_complete': 'Application shutdown complete.' in output,
        }


def main():
    runs = [scenario([])]
    runs.extend(scenario([group]) for group in GROUPS)
    runs.append(scenario([group for group in GROUPS if group not in ('pillow', 'numpy')]))
    runs.append(scenario(list(GROUPS)))
    return {
        'scope': 'Desktop ASGI full import and one synthetic model chat. Only native extension loaders are blocked in named modules; pure Python package components remain.',
        'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'results': runs,
        'limitations': [
            'No Android execution, native build, audio, real provider, user data, or device.',
            'Only the exercised import/chat paths are tested; future lazy imports and optional capabilities are not.',
            'Extensions not actually attempted under a block provide no fallback evidence.',
            'Model network is replaced in-process; no network/real model qualification.',
            'Released ephemeral loopback port has a bind race.',
        ],
    }


if __name__ == '__main__':
    if len(sys.argv) == 5 and sys.argv[1] == '--serve':
        serve(int(sys.argv[2]), [x for x in sys.argv[3].split(',') if x], sys.argv[4])
    else:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
