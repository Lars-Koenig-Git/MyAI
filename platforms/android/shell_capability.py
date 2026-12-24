"""Local Android-host capability gate; separate from user authentication."""

import secrets

_BACKUP_ROOT = '/api/myai/assistant/backup'
_FILE_BACKUP_ROUTES = {
    ('GET', '/status'),
    ('GET', '/overview'),
    ('POST', '/file'),
    ('POST', '/file/verify'),
    ('POST', '/file/restore'),
}
_DRIVE_BACKUP_ROUTES = {
    ('GET', '/google'),
    ('DELETE', '/google'),
    ('GET', '/google/files'),
    ('POST', '/create'),
    ('POST', '/verify'),
    ('POST', '/restore'),
    ('POST', '/google/native/start'),
    ('POST', '/google/native/callback'),
}


def guard(app, capability, *, google_drive=False):
    token_bytes = capability.encode('ascii')

    async def guarded(scope, receive, send):
        if scope['type'] in ('http', 'websocket'):
            values = []
            for name, value in scope.get('headers', []):
                if name.lower() == b'cookie':
                    for segment in value.split(b';'):
                        key, sep, token = segment.strip().partition(b'=')
                        if sep and key == b'myai_shell_cap':
                            values.append(token)
            if len(values) != 1 or not secrets.compare_digest(values[0], token_bytes):
                if scope['type'] == 'http':
                    await send(
                        {
                            'type': 'http.response.start',
                            'status': 403,
                            'headers': [(b'content-type', b'text/plain'), (b'cache-control', b'no-store')],
                        }
                    )
                    await send({'type': 'http.response.body', 'body': b'Local host authorization required'})
                else:
                    await send({'type': 'websocket.close', 'code': 1008})
                return
            path = scope.get('path', '')
            if scope['type'] == 'http' and (path == _BACKUP_ROOT or path.startswith(_BACKUP_ROOT + '/')):
                route = (scope.get('method'), path[len(_BACKUP_ROOT) :])
                if route not in _FILE_BACKUP_ROUTES and (not google_drive or route not in _DRIVE_BACKUP_ROUTES):
                    await send(
                        {
                            'type': 'http.response.start',
                            'status': 503,
                            'headers': [(b'content-type', b'application/json'), (b'cache-control', b'no-store')],
                        }
                    )
                    await send(
                        {
                            'type': 'http.response.body',
                            'body': b'{"detail":"Dieser Sicherungsweg ist auf Android nicht aktiv."}',
                        }
                    )
                    return
        await app(scope, receive, send)

    return guarded
