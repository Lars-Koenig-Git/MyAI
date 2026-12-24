"""Shared local browser return and PKCE helpers for desktop account flows."""

import base64
import hashlib
import secrets

from fastapi import HTTPException, Request


def session_fingerprint(request: Request) -> bytes:
    cookie = request.cookies.get("odysseus_session")
    if not cookie:
        raise HTTPException(401, "Anmeldung erforderlich")
    return hashlib.sha256(cookie.encode()).digest()


def loopback_redirect(request: Request, callback: str) -> str:
    server = request.scope.get("server")
    if (
        not server
        or server[0] not in ("127.0.0.1", "localhost")
        or not isinstance(server[1], int)
        or not 1 <= server[1] <= 65535
    ):
        raise HTTPException(400, "Lokaler Rückruf nicht verfügbar")
    origin = f"http://127.0.0.1:{server[1]}"
    if request.headers.get("host") != f"127.0.0.1:{server[1]}":
        raise HTTPException(422, f"Bitte MyAI unter {origin} öffnen und erneut anmelden.")
    return origin + callback


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
