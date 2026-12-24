import asyncio
import select
import subprocess
import sys

import pytest

from myai.app.mcp_transport import _endpoint, connection


# The peer opens its own socket and says its port once it listens: no free-port guess, no fixed wait for the start
# (importing the SDK alone takes seconds when other tests run alongside).
SERVER = '''
import socket
from mcp.server.mcpserver import MCPServer
import uvicorn
server = MCPServer("synthetic")
@server.tool()
def add(a: int, b: int) -> int:
    return a + b
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
sock.listen()
print(sock.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config(server.streamable_http_app(), log_level="error")).run(sockets=[sock])
'''


@pytest.fixture
def peer():
    proc = subprocess.Popen([sys.executable, '-c', SERVER], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        # The line comes when the peer listens, or nothing when it ended; the limit only stops a hung start.
        ready, _, _ = select.select([proc.stdout], [], [], 120)
        port = proc.stdout.readline().strip() if ready else ''
        if not port.isdigit():
            proc.kill()
            proc.wait(timeout=10)
            raise RuntimeError('synthetic MCP server did not start: ' + proc.stderr.read()[-2000:])
        yield f'http://127.0.0.1:{port}/mcp'
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        proc.stdout.close()
        proc.stderr.close()


def test_sdk_peer_discovery_call_and_revocation(peer):
    async def run():
        enabled = [True]

        def authorize():
            if not enabled[0]:
                raise PermissionError('revoked')

        async with connection(peer, None, authorize) as session:
            tools = await session.list_tools()
            assert [item['name'] for item in tools] == ['add']
            assert tools[0]['inputSchema']['properties']['a']['type'] == 'integer'
            answer = await session.call_tool('add', {'a': 2, 'b': 3})
            assert answer['isError'] is False
            assert '5' in str(answer['content'])
            enabled[0] = False
            with pytest.raises(PermissionError):
                await session.call_tool('add', {'a': 1, 'b': 2})

    asyncio.run(run())


@pytest.mark.parametrize(
    'url',
    [
        'http://example.com/mcp',
        'https://u:p@example.com/mcp',
        'https://example.com/mcp?token=x',
        'http://192.168.1.1/mcp',
    ],
)
def test_reject_bad_endpoint(url):
    with pytest.raises(ValueError):
        _endpoint(url)


def test_private_https_denied():
    async def run():
        with pytest.raises(ValueError):
            async with connection('https://192.168.1.1/mcp', None, lambda: None):
                pass

    asyncio.run(run())


def test_stream_size_limit():
    from myai.app.mcp_transport import _LimitedStream, MAX_BODY

    class Stream:
        async def __aiter__(self):
            yield b'x' * MAX_BODY
            yield b'x'

        async def aclose(self):
            pass

    async def run():
        with pytest.raises(ValueError):
            async for _ in _LimitedStream(Stream()):
                pass

    asyncio.run(run())


def test_paginated_discovery_and_repeated_cursor():
    from mcp import types
    from myai.app.mcp_transport import _Session

    class Fake:
        def __init__(self, repeat=False):
            self.repeat = repeat

        async def list_tools(self, *, params):
            cursor = params.cursor if params else None
            return types.ListToolsResult(
                tools=[types.Tool(name='first' if not cursor else 'second', inputSchema={'type': 'object'})],
                nextCursor='next' if not cursor or self.repeat else None,
            )

    async def run():
        tools = await _Session(Fake(), lambda: None).list_tools()
        assert [tool['name'] for tool in tools] == ['first', 'second']
        with pytest.raises(ValueError, match='Fortsetzung'):
            await _Session(Fake(repeat=True), lambda: None).list_tools()

    asyncio.run(run())
