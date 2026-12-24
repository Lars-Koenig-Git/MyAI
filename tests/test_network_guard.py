"""Real loopback sockets exercise the trusted-code outbound boundary."""

import os
from pathlib import Path
import subprocess
import sys

from myai.app.configuration import ASSISTANT_MARKER, local_environment


def _child_system_environment():
    names = ('HOME', 'PATH', 'SystemRoot', 'WINDIR', 'USERPROFILE', 'TEMP', 'TMP')
    return {name: os.environ[name] for name in names if name in os.environ}


def test_localhost_resolution_requires_loopback_only(monkeypatch):
    import pytest
    from myai.app import network

    monkeypatch.setattr(
        network.socket,
        'getaddrinfo',
        lambda *args, **kwargs: [(2, 1, 6, '', ('127.0.0.1', 11434)), (2, 1, 6, '', ('192.0.2.20', 11434))],
    )
    with pytest.raises(PermissionError):
        with network.network_access('http://localhost:11434/api/chat'):
            pytest.fail('a local model must never resolve to a remote device')


def test_assistant_workspace_is_marked(tmp_path, monkeypatch):
    from myai.app import configuration

    monkeypatch.setattr(configuration, "ROOT", tmp_path)
    folder = tmp_path / "runtime-data" / "assistant"
    local_environment(folder, 8765)
    assert (folder / ASSISTANT_MARKER).is_file()


def test_transport_scope_allows_only_exact_destination_and_expires():
    code = '''
import contextvars
import socket
from myai.app.guard import install_demo_guard
from myai.app.network import network_access
listener = socket.socket()
listener.bind(('127.0.0.1', 0))
listener.listen(5)
port = listener.getsockname()[1]
install_demo_guard(allow_model_network=True)
def denied(action):
    try: action()
    except PermissionError: return
    raise AssertionError('Unexpected network access')
denied(lambda: socket.getaddrinfo('127.0.0.1', port))
with network_access(f'http://127.0.0.1:{port}/v1/chat/completions'):
    with socket.socket() as client:
        client.connect(('127.0.0.1', port))
        accepted, _ = listener.accept()
        accepted.close()
    denied(lambda: socket.getaddrinfo('example.invalid', 443))
    denied(lambda: socket.socket().connect(('127.0.0.1', port + 1)))
    if hasattr(socket, 'AF_UNIX'):
        with socket.socket(socket.AF_UNIX) as local:
            denied(lambda: local.connect('/synthetic-not-a-socket'))
    copied = contextvars.copy_context()
denied(lambda: copied.run(socket.getaddrinfo, '127.0.0.1', port))
denied(lambda: socket.getaddrinfo('127.0.0.1', port))
for url in ['http://example.invalid/v1', 'https://user:pass@example.invalid/v1',
            'file:///tmp/model', 'https://example.invalid/#fragment']:
    try:
        with network_access(url): pass
    except ValueError: pass
    else: raise AssertionError('Invalid endpoint accepted')
listener.close()
print('scoped network passed')
'''
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=_child_system_environment(),
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "scoped network passed"


def test_async_httpx_dns_keeps_scope_but_next_request_requires_approval():
    code = '''
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import httpx
from myai.app.guard import install_demo_guard
from myai.app.network import ContextThreadPoolExecutor, network_access
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', '2')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(b'ok')
    def log_message(self, *args): pass
server = HTTPServer(('127.0.0.1', 0), Handler)
worker = threading.Thread(target=server.serve_forever, daemon=True)
worker.start()
url = f'http://localhost:{server.server_port}/synthetic'
async def check():
    # Uvicorn creates the event loop before importing the guarded application.
    install_demo_guard(allow_model_network=True)
    asyncio.get_running_loop().set_default_executor(ContextThreadPoolExecutor())
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        with network_access(url):
            response = await client.get(url)
        assert response.text == 'ok'
        try: await client.get(url)
        except (PermissionError, httpx.ConnectError): pass
        else: raise AssertionError('Next request unexpectedly allowed')
try: asyncio.run(check())
finally:
    server.shutdown()
    server.server_close()
    worker.join(timeout=3)
print('async network passed')
'''
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=_child_system_environment(),
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "async network passed"


def test_folder_of_the_retired_function_trial_is_refused(tmp_path):
    import pytest

    from myai.app import configuration

    folder = tmp_path / "old-trial"
    folder.mkdir()
    (folder / configuration.RETIRED_DEMO_MARKER).touch()
    (folder / ASSISTANT_MARKER).touch()
    with pytest.raises(ValueError, match="Funktionsversuch"):
        configuration.validate_data_directory(folder)
    with pytest.raises(ValueError, match="Funktionsversuch"):
        local_environment(folder, 8765)
    (folder / configuration.RETIRED_DEMO_MARKER).unlink()
    assert configuration.validate_data_directory(folder) == folder.resolve()
