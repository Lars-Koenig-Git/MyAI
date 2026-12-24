"""Start the native Windows event loop before loading the guarded app."""

import asyncio
from contextlib import suppress
import os
import subprocess

import uvicorn


LAUNCHER_HANDLE_ENV = 'MYAI_WINDOWS_LAUNCHER_HANDLE'


def start_process(command, *, env, **options):
    """Pass the Windows server a wait-only handle to this launcher."""
    import win32api
    from win32con import SYNCHRONIZE

    current = win32api.GetCurrentProcess()
    launcher = win32api.DuplicateHandle(current, current, current, SYNCHRONIZE, True, 0)
    try:
        handle = int(launcher)
        startup = subprocess.STARTUPINFO(lpAttributeList={'handle_list': [handle]})
        return subprocess.Popen(
            command, env={**env, LAUNCHER_HANDLE_ENV: str(handle)}, startupinfo=startup, close_fds=True, **options
        )
    finally:
        launcher.Close()


async def _stop_when_launcher_exits(server, handle):
    import win32event

    try:
        while win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_TIMEOUT:
            await asyncio.sleep(0.2)
    finally:
        server.should_exit = True


async def serve():
    config = uvicorn.Config(
        'myai.app.server:create_app',
        factory=True,
        host='127.0.0.1',
        port=int(os.environ['APP_PORT']),
        access_log=False,
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    inherited = os.environ.pop(LAUNCHER_HANDLE_ENV, None)
    if inherited is None:
        await server.serve()
        return

    import win32api
    import win32event

    handle = int(inherited)
    try:
        # Only this server needs the handle. Later helper processes do not.
        os.set_handle_inheritable(handle, False)
        if win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_OBJECT_0:
            return
        watcher = asyncio.create_task(_stop_when_launcher_exits(server, handle))
        try:
            await server.serve()
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
    finally:
        win32api.CloseHandle(handle)


if __name__ == '__main__':
    # Windows asyncio creates a loopback socket pair as part of loop creation.
    # Uvicorn's CLI would start MyAI (and enable its network guard) first.
    asyncio.run(serve())
