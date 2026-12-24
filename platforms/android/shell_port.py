"""Bind a stable private-origin port for the Android app."""

import json
import os
from pathlib import Path
import socket


def bind_stable(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('Ungültige Portdatei')
    persisted = path.exists()
    if persisted:
        data = json.loads(path.read_text(encoding='utf-8'))
        port = data.get('port') if isinstance(data, dict) and set(data) == {'port'} else None
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError('Gespeicherter lokaler Port ist ungültig')
    else:
        port = 0
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError as exc:
            raise RuntimeError('Der gespeicherte lokale MyAI-Port ist belegt; die App kann nicht starten.') from exc
        sock.listen(64)
        actual = sock.getsockname()[1]
        if not persisted:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump({'port': actual}, f)
                f.flush()
                os.fsync(f.fileno())
        sock.setblocking(False)
        return sock, actual
    except BaseException:
        sock.close()
        raise
