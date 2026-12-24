"""Single-process quiescence of existing API readers/writers during a snapshot."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from threading import RLock
import json


class BackupBusy(ValueError):
    pass


class BackupGate:
    def __init__(self):
        self._lock = RLock()
        self._readers = 0
        self._exclusive = False
        self.restart_required = False

    @contextmanager
    def request(self):
        with self._lock:
            if self.restart_required:
                raise BackupBusy('Bitte MyAI ganz schließen und neu starten, bevor du weitermachst.')
            if self._exclusive:
                raise BackupBusy('Sicherung oder Wiederherstellung läuft. Bitte kurz warten.')
            self._readers += 1
        try:
            yield
        finally:
            with self._lock:
                self._readers -= 1

    @asynccontextmanager
    async def exclusive(self, *, grace_seconds=0.5):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace_seconds
        while True:
            with self._lock:
                if self.restart_required:
                    raise BackupBusy(
                        'Bitte MyAI ganz schließen und neu starten, damit die Wiederherstellung geladen wird.'
                    )
                if not self._exclusive and not self._readers:
                    self._exclusive = True
                    break
                remaining = deadline - loop.time()
                if self._exclusive or remaining <= 0:
                    raise BackupBusy('MyAI ist gerade noch beschäftigt. Warte einen Moment und versuch es noch einmal.')
            # A client can receive the last response bytes before its lease
            # ends. Let short requests finish while keeping the snapshot exclusive.
            await asyncio.sleep(min(0.025, remaining))
        try:
            yield
        finally:
            with self._lock:
                self._exclusive = False

    def require_restart(self):
        with self._lock:
            self.restart_required = True


gate = BackupGate()


class BackupGateMiddleware:
    # These routes acquire exclusive access internally after authentication.
    OPERATIONS = {
        '/api/myai/assistant/backup/create',
        '/api/myai/assistant/backup/restore',
        '/api/myai/assistant/backup/verify',
        '/api/myai/assistant/backup/file',
        '/api/myai/assistant/backup/file/verify',
        '/api/myai/assistant/backup/file/restore',
    }

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        if (
            scope['type'] != 'http'
            or not path.startswith('/api/')
            or path in self.OPERATIONS
            or path in {'/api/health', '/api/auth/status', '/api/myai/assistant/backup/status'}
        ):
            return await self.app(scope, receive, send)
        try:
            with gate.request():
                # Hold the lease until the entire response, including SSE,
                # ends. No snapshot can overlap chat/tool/file mutations.
                return await self.app(scope, receive, send)
        except BackupBusy as exc:
            body = json.dumps({'detail': str(exc)}, ensure_ascii=False).encode()
            await send(
                {
                    'type': 'http.response.start',
                    'status': 409,
                    'headers': [(b'content-type', b'application/json; charset=utf-8'), (b'cache-control', b'no-store')],
                }
            )
            await send({'type': 'http.response.body', 'body': body})
