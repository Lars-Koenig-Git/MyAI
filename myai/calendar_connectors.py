"""Provider-neutral Google and Microsoft calendar connectors for MyAI.

Remote data is normalized into the existing owner-scoped calendar tables so
the UI and agent tools operate on one model.  OAuth credentials remain
encrypted in ``CalendarAccount``; no connector token is returned to clients.
"""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit, parse_qsl
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from sqlalchemy import or_

from myai.base.database import CalendarAccount, CalendarCal, CalendarEvent, CalendarSyncState, SessionLocal
from myai import ics_feed
from myai.caldav_read import CalDavError, CalDavReadClient, server_url
from myai.calendar_transport import CalendarReadClient, CalendarTokenClient
from myai.desktop_oauth import loopback_redirect, pkce_pair, session_fingerprint
from myai.provider_sign_in import approved as sign_in_approved, offered as sign_in_offered
from myai.api.calendar_routes import FALLBACK_OWNER

logger = logging.getLogger(__name__)

GOOGLE_CALENDAR_READ = (
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.readonly",
)
GOOGLE_SCOPES = " ".join(("openid", "email", "profile", *GOOGLE_CALENDAR_READ))
MICROSOFT_SCOPES = "offline_access User.Read Calendars.Read"
PROVIDERS = {"google", "microsoft"}
MANAGED_PREFIX = "oauth-"
CALDAV_PREFIX = "dav-"
ICS_PREFIX = "ics-"
# A calendar address is asked for at most this often by the background refresh (the provider updates it slowly itself).
ICS_REFRESH_SECONDS = 15 * 60
CALENDAR_LIMIT = 200
_LOGIN_TTL = 600
_LOGIN_LIMIT = 128
_LOGIN_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_login_lock = threading.Lock()


@dataclass
class _CalendarLogin:
    state: str
    session: bytes
    redirect: str
    config: dict[str, str]
    verifier: str
    expires: float
    used: bool = False


@dataclass
class _GoogleAndroidGrant:
    state: str
    session: bytes
    expires: float
    used: bool = False


_ics_attempts: dict[str, float] = {}
# When each account was last read. Written down only with a change, else once in this time: MyAI reads every minute, and
# any write makes the sync with the other devices compare everything again.
_last_read: dict[str, datetime] = {}
_NOTE_READ_AFTER = timedelta(hours=1)
_logins: dict[tuple[str, str], _CalendarLogin] = {}
_google_android_grants: dict[str, _GoogleAndroidGrant] = {}


def calendar_owner(owner: str) -> str:
    return owner or FALLBACK_OWNER


def _microsoft_tenant() -> str:
    return os.environ.get("MICROSOFT_OAUTH_TENANT", "common").strip() or "common"


def _provider_config(provider: str, *, connection: str = "CALENDAR") -> dict[str, str]:
    prefix = f"{provider.upper()}_{connection}_OAUTH"
    if not os.environ.get(f"{prefix}_CLIENT_ID"):
        prefix = f"{provider.upper()}_OAUTH"
    client = {field.lower(): os.environ.get(f"{prefix}_{field}", "") for field in ("CLIENT_ID", "CLIENT_SECRET")}
    if provider == "google":
        return {
            **client,
            "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_url": "https://oauth2.googleapis.com/token",
            "scopes": GOOGLE_SCOPES,
        }
    tenant = _microsoft_tenant()
    return {
        **client,
        "authorize_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        "token_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "scopes": MICROSOFT_SCOPES,
    }


def connector_readiness() -> dict[str, dict[str, bool]]:
    desktop = os.environ.get("MYAI_RUNTIME") != "android"
    providers = {
        provider: {"configured": desktop and bool(_provider_config(provider)["client_id"])}
        for provider in sorted(PROVIDERS)
    }
    if not desktop:
        providers["google"]["configured"] = _android_google_configured()
        providers["microsoft"]["configured"] = bool(_android_microsoft_config())
    for provider in sorted(PROVIDERS):
        providers[provider]["offered"] = sign_in_offered("CALENDAR", provider, providers[provider]["configured"])
    providers["caldav"] = {"configured": True}
    providers["ics"] = {"configured": True}
    return providers


def is_managed_account(account_id):
    return (account_id or "").startswith((MANAGED_PREFIX, CALDAV_PREFIX, ICS_PREFIX))


def _managed_accounts_filter():
    return or_(
        CalendarAccount.id.startswith(MANAGED_PREFIX),
        CalendarAccount.id.startswith(CALDAV_PREFIX),
        CalendarAccount.id.startswith(ICS_PREFIX),
    )


def _read_now(account, note, *, changed=False):
    """The account was read just now; says so in its row only when that is due or anything is different."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    _last_read[account.id] = now
    if changed or _note_due(account):
        account.last_synced_at = now
    account.last_sync_error = note


def _note_due(account):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return account.last_synced_at is None or not timedelta(0) <= now - account.last_synced_at < _NOTE_READ_AFTER


def list_accounts(owner: str) -> list[dict[str, Any]]:
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        rows = db.query(CalendarAccount).filter(
            CalendarAccount.owner == owner, ~CalendarAccount.id.startswith("write-")
        )
        rows = rows.filter(_managed_accounts_filter())
        rows = rows.order_by(CalendarAccount.created_at.asc()).all()
        read = {row.id: _last_read.get(row.id) if row.last_synced_at else None for row in rows}
        accounts = [
            {
                "id": row.id,
                "provider": row.provider,
                "label": row.label,
                "account_email": row.account_email or "",
                "display_name": row.display_name or "",
                "enabled": bool(row.enabled),
                # A calendar address is one calendar: nothing to choose.
                "selectable": is_managed_account(row.id) and row.provider != "ics",
                # Everything of it can become the person's own (myai.calendar_takeover).
                "takeover": bool(row.enabled) and is_managed_account(row.id) and row.provider != "microsoft",
                "last_synced_at": (read[row.id] or row.last_synced_at).isoformat() if row.last_synced_at else None,
                "last_sync_error": row.last_sync_error or "",
            }
            for row in rows
        ]
    finally:
        db.close()

    return accounts


def oauth_authorize(provider: str, owner: str, request: Request) -> RedirectResponse:
    if provider not in PROVIDERS:
        raise HTTPException(404, "Unknown calendar provider")
    _require_offered(provider, owner)
    if os.environ.get("MYAI_RUNTIME") == "android":
        raise HTTPException(409, "Die native Kalenderanmeldung ist auf Android noch nicht verfügbar.")
    config = _provider_config(provider)
    if not config["client_id"]:
        raise HTTPException(400, f"{provider.title()} Calendar sign-in is not enabled on this MyAI installation")
    url = _begin_login(provider, owner, request, config, _redirect_uri(provider, request))
    return RedirectResponse(url, headers=_LOGIN_HEADERS)


def _has_account(owner: str, provider: str) -> bool:
    with SessionLocal() as db:
        return (
            db.query(CalendarAccount.id)
            .filter(
                CalendarAccount.owner == owner,
                CalendarAccount.provider == provider,
                CalendarAccount.id.like(MANAGED_PREFIX + "%"),
            )
            .first()
            is not None
        )


def _require_offered(provider: str, owner: str) -> None:
    """A new calendar sign-in only where it is offered; a connected account can always sign in again (renew)."""
    if not sign_in_approved("CALENDAR", provider) and not _has_account(owner, provider):
        raise HTTPException(409, "Diese Anmeldung gibt es hier noch nicht. Verbinde den Kalender über seine Adresse.")


def _android_microsoft_config() -> dict[str, str] | None:
    client_id = os.environ.get("MYAI_ANDROID_MICROSOFT_CALENDAR_CLIENT_ID", "")
    if os.environ.get("MYAI_RUNTIME") != "android" or not re.fullmatch(
        r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
        client_id,
    ):
        return None
    return {**_provider_config("microsoft"), "client_id": client_id, "client_secret": ""}


def _android_google_configured() -> bool:
    return os.environ.get("MYAI_RUNTIME") == "android" and os.environ.get("MYAI_ANDROID_GOOGLE_CALENDAR") == "1"


def _require_google_android(owner: str, request: Request) -> bytes:
    if not owner:
        raise HTTPException(401, "Anmeldung erforderlich")
    if not _android_google_configured():
        raise HTTPException(503, "Google-Kalender ist in dieser Android-Installation nicht eingerichtet.")
    loopback_redirect(request, "/")
    return session_fingerprint(request)


def android_google_authorize(owner: str, request: Request) -> str:
    _require_offered("google", owner)
    session = _require_google_android(owner, request)
    now = time.monotonic()
    grant = _GoogleAndroidGrant(secrets.token_urlsafe(32), session, now + _LOGIN_TTL)
    with _login_lock:
        for name in [name for name, existing in _google_android_grants.items() if existing.expires <= now]:
            del _google_android_grants[name]
        if owner not in _google_android_grants and len(_google_android_grants) >= _LOGIN_LIMIT:
            raise HTTPException(429, "Zu viele Anmeldeversuche")
        _google_android_grants[owner] = grant
    return grant.state


async def android_google_callback(payload: dict, request: Request, owner: str) -> RedirectResponse:
    session = _require_google_android(owner, request)
    state = payload.get("request_id")
    with _login_lock:
        grant = _google_android_grants.get(owner)
        if (
            not grant
            or grant.used
            or grant.expires <= time.monotonic()
            or not isinstance(state, str)
            or not state.isascii()
            or not secrets.compare_digest(grant.state, state)
            or not secrets.compare_digest(grant.session, session)
        ):
            return _login_result("google", error="invalid_state")
        grant.used = True
    try:
        if payload.get("error") == "services_unavailable":
            return _login_result("google", error="services_unavailable")
        if payload.get("error") == "access_denied":
            return _login_result("google", error="provider_error")
        access, scopes = payload.get("access_token"), payload.get("scopes")
        if (
            not isinstance(access, str)
            or not 1 <= len(access) <= 16384
            or not all(33 <= ord(char) < 127 for char in access)
            or not isinstance(scopes, list)
            or len(scopes) > 64
            or not all(isinstance(scope, str) for scope in scopes)
            or not set(GOOGLE_CALENDAR_READ).issubset(scopes)
        ):
            return _login_result("google", error="provider_error")
        response = await CalendarTokenClient("google").identity(access)
        response.raise_for_status()
        identity = response.json()
        if (
            not isinstance(identity, dict)
            or not isinstance(identity.get("id"), str)
            or not 1 <= len(identity["id"]) <= 255
        ):
            raise ValueError("Invalid provider identity")
        email = identity.get("email")
        email = email.strip()[:320] if isinstance(email, str) and "@" in email else ""
        with _login_lock:
            if (
                _google_android_grants.get(owner) is not grant
                or grant.expires <= time.monotonic()
                or not _android_google_configured()
                or not _local_session_matches(request, owner)
            ):
                return _login_result("google", error="invalid_state")
            # The OS can renew the grant. Only the short-lived access token is
            # used by the existing protected calendar connector on this device.
            if not _may_sign_in(owner, "google", identity["id"]):
                return _login_result("google", error="invalid_state")
            account_id = _save_login(owner, "google", identity["id"], email, "", access, "", 3600)
        return _login_result("google", account_id=account_id)
    except (httpx.HTTPError, ValueError, OSError):
        logger.warning("Google Calendar Android authorization failed")
        return _login_result("google", error="token_exchange_failed")
    finally:
        with _login_lock:
            if _google_android_grants.get(owner) is grant:
                del _google_android_grants[owner]


def _android_microsoft_redirect(config: dict[str, str]) -> str:
    return f"msal{config['client_id']}://auth"


def _begin_login(provider, owner, request, config, redirect_uri) -> str:
    try:
        CalendarTokenClient(provider, tenant=_microsoft_tenant())
    except ValueError:
        raise HTTPException(400, "Ungültiger Microsoft-Mandant") from None
    session = session_fingerprint(request)
    state = secrets.token_urlsafe(32)
    verifier, challenge = pkce_pair()
    now = time.monotonic()
    key = (owner, provider)
    with _login_lock:
        for expired in [item for item, login in _logins.items() if login.expires <= now]:
            del _logins[expired]
        if key not in _logins and len(_logins) >= _LOGIN_LIMIT:
            raise HTTPException(429, "Zu viele Anmeldeversuche")
        _logins[key] = _CalendarLogin(state, session, redirect_uri, config, verifier, now + _LOGIN_TTL)
    params = {
        "client_id": config["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": config["scopes"],
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "consent" if provider == "google" else "select_account",
    }
    if provider == "google":
        params["access_type"] = "offline"
    else:
        params["response_mode"] = "query"
    return f"{config['authorize_url']}?{urlencode(params)}"


def android_microsoft_authorize(owner: str, request: Request) -> str:
    _require_offered("microsoft", owner)
    if not owner:
        raise HTTPException(401, "Anmeldung erforderlich")
    config = _android_microsoft_config()
    if not config:
        raise HTTPException(503, "Microsoft-Kalender ist in dieser Android-Installation nicht eingerichtet.")
    # Context must be the local host. The provider's redirect goes to Android.
    loopback_redirect(request, "/")
    return _begin_login("microsoft", owner, request, config, _android_microsoft_redirect(config))


def _redirect_uri(provider: str, request: Request) -> str:
    return loopback_redirect(request, f"/api/myai/calendar/oauth/{provider}/callback")


def _login_result(provider: str, *, account_id: str = "", error: str = "") -> RedirectResponse:
    params = {"myai_workspace": "calendar", "calendar_oauth_provider": provider}
    if account_id:
        params["calendar_oauth_success"] = "1"
        params["calendar_oauth_account"] = account_id
    else:
        params["calendar_oauth_error"] = error or "connection_failed"
    return RedirectResponse("/?" + urlencode(params), status_code=303, headers=_LOGIN_HEADERS)


async def oauth_callback(
    provider: str,
    *,
    code: str | None,
    state: str | None,
    error: str | None,
    request: Request,
    owner: str,
) -> RedirectResponse:
    if provider not in PROVIDERS:
        raise HTTPException(404, "Unknown calendar provider")
    _require_offered(provider, owner)
    if os.environ.get("MYAI_RUNTIME") == "android":
        raise HTTPException(409, "Diese Rückgabe ist für Desktop-Anmeldungen vorgesehen.")
    return await _finish_login(
        provider, code, state, error, request, owner, _redirect_uri(provider, request), _provider_config(provider)
    )


async def android_microsoft_callback(result: str, request: Request, owner: str) -> RedirectResponse:
    if not owner:
        raise HTTPException(401, "Anmeldung erforderlich")
    config = _android_microsoft_config()
    if not config:
        raise HTTPException(503, "Microsoft-Kalender ist in dieser Android-Installation nicht eingerichtet.")
    loopback_redirect(request, "/")
    redirect = _android_microsoft_redirect(config)
    if not result.startswith(redirect + "?") or "#" in result or len(result) > 8192:
        return _login_result("microsoft", error="invalid_state")
    try:
        params = parse_qsl(
            result.removeprefix(redirect + "?"),
            strict_parsing=True,
            encoding="utf-8",
            errors="strict",
            max_num_fields=12,
        )
    except ValueError:
        return _login_result("microsoft", error="invalid_state")
    values = dict(params)
    if len(values) != len(params):
        return _login_result("microsoft", error="invalid_state")
    return await _finish_login(
        "microsoft", values.get("code"), values.get("state"), values.get("error"), request, owner, redirect, config
    )


async def _finish_login(provider, code, state, error, request, owner, redirect, config):
    session = session_fingerprint(request)
    key = (owner, provider)
    with _login_lock:
        login = _logins.get(key)
        if (
            not login
            or login.used
            or login.expires <= time.monotonic()
            or not state
            or not state.isascii()
            or not secrets.compare_digest(login.state, state)
            or not secrets.compare_digest(login.session, session)
            or login.redirect != redirect
            or login.config != config
        ):
            return _login_result(provider, error="invalid_state")
        login.used = True
    try:
        if error or not code or len(code) > 4096:
            return _login_result(provider, error="provider_error")
        return await _connect_calendar(provider, owner, config, login, code, request)
    except (httpx.HTTPError, ValueError, OSError):
        logger.warning("%s Calendar OAuth exchange failed", provider)
        return _login_result(provider, error="token_exchange_failed")
    finally:
        with _login_lock:
            if _logins.get(key) is login:
                del _logins[key]


def _local_session_matches(request, owner):
    auth = getattr(request.app.state, "auth_manager", None)
    return auth is None or auth.get_username_for_token(request.cookies.get("odysseus_session")) == owner


async def _connect_calendar(provider, owner, config, login, code, request):
    form = {
        "code": code,
        "client_id": config["client_id"],
        "redirect_uri": login.redirect,
        "grant_type": "authorization_code",
        "code_verifier": login.verifier,
    }
    if config["client_secret"]:
        form["client_secret"] = config["client_secret"]
    if provider == "microsoft":
        form["scope"] = config["scopes"]
    client = CalendarTokenClient(provider, tenant=_microsoft_tenant())
    token_response = await client.post(config["token_url"], data=form)
    token_response.raise_for_status()
    tokens = token_response.json()
    access, refresh, expires = _login_tokens(provider, tokens)
    identity_response = await client.identity(access)
    identity_response.raise_for_status()
    identity = identity_response.json()
    if not isinstance(identity, dict):
        raise ValueError("Invalid provider identity")
    subject = identity.get("id")
    label = identity.get("email") if provider == "google" else identity.get("mail") or identity.get("userPrincipalName")
    name = identity.get("name") if provider == "google" else identity.get("displayName")
    if not isinstance(subject, str) or not 1 <= len(subject) <= 255:
        raise ValueError("Missing provider account ID")
    email = label.strip()[:320] if isinstance(label, str) and "@" in label else ""
    display_name = name.strip()[:320] if isinstance(name, str) else ""
    key = (owner, provider)
    with _login_lock:
        # A sign-out or user deletion during the provider request must not
        # complete the connection for a session the host has revoked.
        if not _local_session_matches(request, owner):
            return _login_result(provider, error="invalid_state")
        if (
            _logins.get(key) is not login
            or login.expires <= time.monotonic()
            or (
                _android_microsoft_config()
                if os.environ.get("MYAI_RUNTIME") == "android"
                else _provider_config(provider)
            )
            != config
        ):
            return _login_result(provider, error="invalid_state")
        if not _may_sign_in(owner, provider, subject):
            return _login_result(provider, error="invalid_state")
        account_id = _save_login(owner, provider, subject, email, display_name, access, refresh, expires)
    return _login_result(provider, account_id=account_id)


def _login_tokens(provider, tokens):
    if not isinstance(tokens, dict):
        raise ValueError("Invalid provider token response")
    access, refresh, expires = (tokens.get(key) for key in ("access_token", "refresh_token", "expires_in"))
    if (
        not all(
            isinstance(token, str) and 1 <= len(token) <= 16384 and all(33 <= ord(char) < 127 for char in token)
            for token in (access, refresh)
        )
        or type(expires) is not int
        or not 1 <= expires <= 31536000
    ):
        raise ValueError("Incomplete calendar credentials")
    granted = str(tokens.get("scope", "")).split()
    if provider == "google":
        allowed = set(GOOGLE_CALENDAR_READ).issubset(granted)
    else:
        names = {item.lower().removeprefix("https://graph.microsoft.com/") for item in granted}
        allowed = {"user.read", "calendars.read"}.issubset(names)
    if not allowed:
        raise ValueError("Calendar read permission was declined")
    return access, refresh, expires


def _login_account_id(owner, provider, subject):
    return MANAGED_PREFIX + hashlib.sha256(json.dumps([owner, provider, subject]).encode()).hexdigest()


def _may_sign_in(owner, provider, subject) -> bool:
    """Where the sign-in is not offered yet, it only renews an account that is connected already."""
    if sign_in_approved("CALENDAR", provider):
        return True
    with SessionLocal() as db:
        return (
            db.query(CalendarAccount.id).filter_by(id=_login_account_id(owner, provider, subject), owner=owner).first()
            is not None
        )


def _save_login(owner, provider, subject, email, display_name, access, refresh, expires):
    account_id = _login_account_id(owner, provider, subject)
    db = SessionLocal()
    try:
        row = (
            db.query(CalendarAccount)
            .filter(
                CalendarAccount.id == account_id,
                CalendarAccount.owner == owner,
                CalendarAccount.provider == provider,
            )
            .first()
        )
        if row is None:
            row = CalendarAccount(id=account_id, owner=owner, provider=provider, enabled=False)
            db.add(row)
        row.account_email = email
        row.display_name = display_name
        row.label = email or display_name or provider.title()
        row.oauth_access_token = access
        row.oauth_refresh_token = refresh
        row.oauth_token_expiry = str(int(time.time()) + expires)
        row.last_sync_error = None
        db.commit()
        return account_id
    finally:
        db.close()


async def connect_caldav(owner, settings):
    if not isinstance(settings, dict) or set(settings) != {"url", "username", "password"}:
        raise HTTPException(422, "Serveradresse, Benutzername und App-Passwort sind erforderlich.")
    url, username, password = (settings[key] for key in ("url", "username", "password"))
    if not all(isinstance(value, str) and 0 < len(value) <= 1024 for value in (url, username, password)):
        raise HTTPException(422, "Serveradresse, Benutzername und App-Passwort sind erforderlich.")
    username = username.strip()
    if not username or ":" in username or any(ord(c) < 32 for c in username + password):
        raise HTTPException(422, "Benutzername oder App-Passwort ist ungültig.")
    try:
        url = server_url(url.strip())
        client = CalDavReadClient(url, username, password)
        await client.calendars()
    except CalDavError as error:
        raise HTTPException(422, str(error)) from None
    except PermissionError:
        raise HTTPException(422, "CalDAV benötigt einen öffentlich erreichbaren HTTPS-Server.") from None
    except (OSError, ValueError, httpx.HTTPError):
        raise HTTPException(502, "Der CalDAV-Server ist nicht erreichbar.") from None

    owner = calendar_owner(owner)
    identity = json.dumps([owner, url, username]).encode()
    account_id = CALDAV_PREFIX + hashlib.sha256(identity).hexdigest()
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner, provider="caldav").first()
        if account is None:
            account = CalendarAccount(id=account_id, owner=owner, provider="caldav", enabled=False)
            db.add(account)
        account.account_email = username
        account.label = client.host
        # Use the existing encrypted connector credential slot and keep URL
        # paths (which can include credentials) out of labels and responses.
        account.oauth_access_token = json.dumps([url, username, password])
        account.last_sync_error = None
        db.commit()
    return {"ok": True, "account_id": account_id}


async def _access_token(
    account_id: str, owner: str, *, token_client=None, allow_legacy_refresh=True, require_enabled=True
) -> tuple[str, str] | None:
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        rows = db.query(CalendarAccount).filter(
            CalendarAccount.id == account_id,
            CalendarAccount.owner == owner,
        )
        row = rows.filter(CalendarAccount.enabled.is_(True)).first() if require_enabled else rows.first()
        if not row:
            return None
        provider = row.provider
        token = row.oauth_access_token or ""
        try:
            fresh = bool(token and int(row.oauth_token_expiry or "0") - 60 > time.time())
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            return provider, token
        refresh_token = row.oauth_refresh_token or ""
        initial_revision = _account_revision(row)
        if not refresh_token or (token_client is None and not allow_legacy_refresh):
            return None
        config = (
            _android_microsoft_config()
            if provider == "microsoft" and os.environ.get("MYAI_RUNTIME") == "android"
            else _provider_config(provider)
        )
        if not config:
            return None
        if not config["client_id"] and account_id.startswith(MANAGED_PREFIX):
            return None
        form = {
            "client_id": config["client_id"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if config["client_secret"]:
            form["client_secret"] = config["client_secret"]
        if token_client is not None:
            response = await token_client.post(config["token_url"], data=form)
            response.raise_for_status()
            data = response.json()
        else:
            async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False) as client:
                response = await client.post(config["token_url"], data=form)
                response.raise_for_status()
                data = response.json()
        if not isinstance(data, dict):
            return None
        token = data.get("access_token")
        new_refresh = data.get("refresh_token")
        expires = data.get("expires_in")
        if (
            not isinstance(token, str)
            or not token.strip()
            or len(token) > 16384
            or (
                "refresh_token" in data
                and (not isinstance(new_refresh, str) or not new_refresh.strip() or len(new_refresh) > 16384)
            )
            or isinstance(expires, bool)
            or not isinstance(expires, int)
            or not 1 <= expires <= 31536000
        ):
            return None
        db.refresh(row)
        if _account_revision(row) != initial_revision:
            return None
        row.oauth_access_token = token
        if new_refresh is not None:
            row.oauth_refresh_token = new_refresh
        row.oauth_token_expiry = str(int(time.time()) + expires)
        db.commit()
        return provider, token
    except Exception as exc:
        logger.debug("Calendar token refresh failed (%s)", type(exc).__name__)
        return None
    finally:
        db.close()


# A sync that remembers where it stopped asks only for changes. Its memory is dropped, and the whole window is
# read again, after this many days (the window moves on) or when the provider no longer knows the token.
SYNC_STATE_DAYS = 7


def _state_table(bind):
    CalendarSyncState.__table__.create(bind=bind, checkfirst=True)


def _load_states(owner, calendar_ids):
    """{local calendar id: state} for the calendars that have a usable memory of their last sync."""
    with SessionLocal() as db:
        _state_table(db.get_bind())
        rows = db.query(CalendarSyncState).filter(
            CalendarSyncState.owner == owner, CalendarSyncState.calendar_id.in_(list(calendar_ids))
        )
        states = {}
        for row in rows:
            try:
                value = json.loads(row.state)
            except ValueError:
                continue
            if isinstance(value, dict):
                states[row.calendar_id] = value
        return states


def _fresh(state, kind):
    """The memory of the last sync, when it is of this kind and not older than SYNC_STATE_DAYS."""
    if not isinstance(state, dict) or state.get("kind") != kind:
        return None
    try:
        age = (datetime.now(timezone.utc).date() - date.fromisoformat(state.get("day", ""))).days
    except ValueError:
        return None
    return state if 0 <= age < SYNC_STATE_DAYS else None


def _new_state(kind, **values):
    return {"kind": kind, "day": datetime.now(timezone.utc).date().isoformat(), **values}


def _full_read_day(known, delta):
    """Changes do not renew the memory's day: it stays the day of the last full read, so that a full read follows
    after SYNC_STATE_DAYS and the window that moved on is read again."""
    return {"day": known["day"]} if delta and known else {}


def _forget_states(db, calendar_ids):
    from sqlalchemy import inspect

    if calendar_ids and inspect(db.get_bind()).has_table(CalendarSyncState.__tablename__):
        db.query(CalendarSyncState).filter(CalendarSyncState.calendar_id.in_(list(calendar_ids))).delete(
            synchronize_session=False
        )


def _remove_calendar_copies(db, rows):
    calendar_ids = [item[0] for item in rows.with_entities(CalendarCal.id).all()]
    if calendar_ids:
        from myai.project_overview import forget_calendar_events

        forget_calendar_events(db, calendar_ids)
        _forget_states(db, calendar_ids)
        db.query(CalendarEvent).filter(CalendarEvent.calendar_id.in_(calendar_ids)).delete(synchronize_session=False)
        rows.delete(synchronize_session=False)


async def delete_account(owner: str, account_id: str) -> bool:
    if not is_managed_account(account_id):
        return False
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        row = db.query(CalendarAccount).filter(CalendarAccount.id == account_id, CalendarAccount.owner == owner).first()
        if not row:
            return False
        if (
            row.provider in PROVIDERS
            or (row.provider == "caldav" and row.id.startswith(CALDAV_PREFIX))
            or (row.provider == "ics" and row.id.startswith(ICS_PREFIX))
        ):
            if row.provider in PROVIDERS:
                from myai.calendar_write_access import revoke_targets

                revoke_targets(db, owner, account_id=account_id)
            _remove_calendar_copies(db, _calendar_copies(db, row))
        db.delete(row)
        db.commit()
        _last_read.pop(account_id, None)
        return True
    finally:
        db.close()


def forget_owner(owner: str) -> None:
    """A deleted person's calendar accounts with their keys, the calendars and appointments copied from them, the
    write approvals and delete notes: a later account of the same name starts with none of it."""
    from myai.calendar_write_access import forget_logins
    from myai.project_overview import forget_calendar_events
    from myai.base.database import CalendarDeletedEvent

    owner = calendar_owner(owner)
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        copies = db.query(CalendarCal).filter(CalendarCal.owner == owner, CalendarCal.source != "local")
        calendar_ids = [item[0] for item in copies.with_entities(CalendarCal.id).all()]
        if calendar_ids:
            forget_calendar_events(db, calendar_ids)
            _forget_states(db, calendar_ids)
            db.query(CalendarEvent).filter(CalendarEvent.calendar_id.in_(calendar_ids)).delete(
                synchronize_session=False
            )
            copies.delete(synchronize_session=False)
        db.query(CalendarDeletedEvent).filter(CalendarDeletedEvent.owner == owner).delete(synchronize_session=False)
        accounts = db.query(CalendarAccount).filter(CalendarAccount.owner == owner)
        for account_id in [item[0] for item in accounts.with_entities(CalendarAccount.id).all()]:
            _ics_attempts.pop(account_id, None)
            _last_read.pop(account_id, None)
        accounts.delete(synchronize_session=False)  # the write approvals are accounts of their own kind
        db.commit()
    forget_logins(owner)


def _local_calendar_id(provider: str, account_id: str, remote_id: str) -> str:
    digest = hashlib.sha256(f"{provider}|{account_id}|{remote_id}".encode()).hexdigest()[:32]
    return f"extcal-{digest}"


def _local_event_uid(provider: str, account_id: str, calendar_id: str, remote_id: str) -> str:
    digest = hashlib.sha256(f"{provider}|{account_id}|{calendar_id}|{remote_id}".encode()).hexdigest()[:40]
    return f"extev-{digest}"


def _parse_remote_datetime(value: str, tz_name: str = "") -> tuple[datetime, bool]:
    """Require an unambiguous instant; never invent UTC for an unknown zone."""
    from dateutil.parser import isoparse
    from dateutil.tz import datetime_ambiguous, datetime_exists
    from zoneinfo import ZoneInfo

    parsed = isoparse(value)
    if parsed.tzinfo is None:
        if not tz_name:
            raise ValueError("Missing event timezone")
        parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
        if not datetime_exists(parsed) or datetime_ambiguous(parsed):
            raise ValueError("Ambiguous or nonexistent event time")
    return parsed.astimezone(timezone.utc).replace(tzinfo=None), True


def _normalize_google_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    start = raw.get("start") or {}
    end = raw.get("end") or {}
    all_day = bool(start.get("date"))
    try:
        if all_day:
            start_dt = datetime.combine(date.fromisoformat(start["date"]), datetime.min.time())
            end_dt = datetime.combine(date.fromisoformat(end.get("date") or start["date"]), datetime.min.time())
            is_utc = False
        else:
            start_dt, is_utc = _parse_remote_datetime(start.get("dateTime", ""), start.get("timeZone", ""))
            end_dt, _ = _parse_remote_datetime(end.get("dateTime", ""), end.get("timeZone", ""))
    except Exception:
        return None
    if end_dt <= start_dt:
        return None
    recurrence = next((item[6:] for item in raw.get("recurrence", []) if str(item).startswith("RRULE:")), "")
    attendees = raw.get("attendees") or []
    self_attendee = next((item for item in attendees if item.get("self")), {})
    conference = raw.get("conferenceData") or {}
    entry_points = conference.get("entryPoints") or []
    meeting_url = next((item.get("uri") for item in entry_points if item.get("entryPointType") == "video"), "")
    return {
        "remote_id": str(raw.get("id") or ""),
        "summary": raw.get("summary") or "(No title)",
        "description": raw.get("description") or "",
        "location": raw.get("location") or "",
        "dtstart": start_dt,
        "dtend": end_dt,
        "all_day": all_day,
        "is_utc": is_utc,
        "rrule": recurrence,
        "status": raw.get("status") or "confirmed",
        "organizer": json.dumps(raw.get("organizer") or {}, separators=(",", ":")),
        "attendees": json.dumps(attendees, separators=(",", ":")),
        "response_status": self_attendee.get("responseStatus") or "",
        "online_meeting_url": meeting_url or raw.get("hangoutLink") or "",
        "etag": raw.get("etag") or "",
    }


def _normalize_microsoft_event(raw: dict[str, Any]) -> dict[str, Any] | None:
    start = raw.get("start") or {}
    end = raw.get("end") or {}
    try:
        if raw.get("isAllDay"):
            # Calendar dates are floating, not UTC instants.
            start_dt = datetime.combine(date.fromisoformat(start["dateTime"][:10]), datetime.min.time())
            end_dt = datetime.combine(date.fromisoformat(end["dateTime"][:10]), datetime.min.time())
            is_utc = False
        else:
            start_dt, is_utc = _parse_remote_datetime(start.get("dateTime", ""), start.get("timeZone", ""))
            end_dt, _ = _parse_remote_datetime(end.get("dateTime", ""), end.get("timeZone", ""))
        if end_dt <= start_dt:
            return None
    except Exception:
        return None
    attendees = [
        {
            "email": (item.get("emailAddress") or {}).get("address", ""),
            "displayName": (item.get("emailAddress") or {}).get("name", ""),
            "responseStatus": (item.get("status") or {}).get("response", ""),
            "type": item.get("type", "required"),
        }
        for item in raw.get("attendees") or []
    ]
    organizer = raw.get("organizer") or {}
    online = raw.get("onlineMeeting") or {}
    return {
        "remote_id": str(raw.get("id") or ""),
        "summary": raw.get("subject") or "(No title)",
        "description": (raw.get("body") or {}).get("content") or raw.get("bodyPreview") or "",
        "location": (raw.get("location") or {}).get("displayName") or "",
        "dtstart": start_dt,
        "dtend": end_dt,
        "all_day": bool(raw.get("isAllDay")),
        "is_utc": not bool(raw.get("isAllDay")),
        "rrule": "",
        "status": "cancelled" if raw.get("isCancelled") else "confirmed",
        "organizer": json.dumps(organizer, separators=(",", ":")),
        "attendees": json.dumps(attendees, separators=(",", ":")),
        "response_status": str(raw.get("responseStatus", {}).get("response") or ""),
        "online_meeting_url": online.get("joinUrl") or raw.get("onlineMeetingUrl") or "",
        "etag": raw.get("changeKey") or "",
    }


_PAGE_LIMIT = 100
_ITEM_LIMIT = 25000
_ACCOUNT_DATA_LIMIT = 32 * 1024 * 1024
_BODY_LIMIT = 8 * 1024 * 1024


class CalendarImportError(ValueError):
    """The provider snapshot was incomplete or failed validation."""


def _validated_page_url(candidate: str, initial: str) -> str:
    if not isinstance(candidate, str) or len(candidate) > 8192:
        raise CalendarImportError("Invalid pagination URL")
    page, original = urlsplit(candidate), urlsplit(initial)
    if (
        page.scheme != "https"
        or page.username is not None
        or page.password is not None
        or page.fragment
        or page.hostname != original.hostname
        or page.port not in (None, 443)
        or page.path != original.path
    ):
        raise CalendarImportError("Unexpected pagination destination")
    return candidate


async def _get_all(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, Any] | None = None,
    *,
    budget=None,
    meta: dict[str, str] | None = None,
) -> list[dict]:
    """Read bounded pages from the initial provider origin and exact API path.

    `meta` receives what the provider hands out after its last page to ask for changes only next time:
    Google's `nextSyncToken` or Microsoft's `@odata.deltaLink`."""
    if getattr(client, "follow_redirects", False):
        raise CalendarImportError("Redirects must be disabled")
    initial = urlsplit(url)
    if (
        initial.scheme != "https"
        or initial.hostname not in {"www.googleapis.com", "graph.microsoft.com"}
        or initial.username is not None
        or initial.password is not None
        or initial.fragment
        or initial.port not in (None, 443)
    ):
        raise CalendarImportError("Unexpected provider destination")
    if budget is None:
        budget = {"bytes": 0}
    items, visited = [], set()
    next_url, next_params = url, dict(params or {})
    for _ in range(_PAGE_LIMIT):
        _validated_page_url(next_url, url)
        signature = (next_url, json.dumps(next_params, sort_keys=True))
        if signature in visited:
            raise CalendarImportError("Repeated pagination")
        visited.add(signature)
        async with client.stream("GET", next_url, headers=headers, params=next_params or None) as response:
            response.raise_for_status()
            declared = response.headers.get("content-length")
            if declared and (not declared.isdigit() or int(declared) > _BODY_LIMIT):
                raise CalendarImportError("Page exceeds size limit")
            body = bytearray()
            async for part in response.aiter_bytes():
                budget["bytes"] += len(part)
                if budget["bytes"] > _ACCOUNT_DATA_LIMIT:
                    raise CalendarImportError("Account response exceeds size limit")
                body.extend(part)
                if len(body) > _BODY_LIMIT:
                    raise CalendarImportError("Page exceeds size limit")
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError):
            raise CalendarImportError("Invalid provider page") from None
        if not isinstance(data, dict):
            raise CalendarImportError("Invalid provider page")
        key = "items" if initial.hostname == "www.googleapis.com" else "value"
        page = data.get(key)
        if not isinstance(page, list) or any(not isinstance(x, dict) for x in page):
            raise CalendarImportError("Invalid provider items")
        items.extend(page)
        if len(items) > _ITEM_LIMIT:
            raise CalendarImportError("Too many calendar items")
        graph_next, page_token = data.get("@odata.nextLink"), data.get("nextPageToken")
        for value in (graph_next, page_token):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise CalendarImportError("Invalid pagination value")
        if graph_next is not None and page_token is not None:
            raise CalendarImportError("Ambiguous pagination")
        if graph_next is not None:
            if initial.hostname != "graph.microsoft.com":
                raise CalendarImportError("Unexpected pagination type")
            next_url = _validated_page_url(graph_next, url)
            query = parse_qsl(urlsplit(next_url).query, keep_blank_values=True, strict_parsing=True)
            names = [key for key, _ in query]
            if len(names) != len(set(names)):
                raise CalendarImportError("Duplicate pagination parameter")
            values = dict(query)
            # A delta link carries its own state (`$skiptoken`, `$deltatoken`): Graph does not repeat the start
            # parameters there, so only host and path are checked (_validated_page_url).
            delta_link = initial.path.endswith("/delta")
            original = {key: str(value) for key, value in (params or {}).items()}
            if not delta_link and (
                any(values.get(key) != value for key, value in original.items())
                or any(key not in original and key not in {"$skiptoken", "$skip", "$top"} for key in values)
            ):
                raise CalendarImportError("Pagination changed request scope")
            checked = (
                values if delta_link else {key: values[key] for key in ("$skiptoken", "$skip", "$top") if key in values}
            )
            if any(not value or len(value) > 4096 for value in checked.values()):
                raise CalendarImportError("Invalid pagination parameter")
            next_params = {}
        elif page_token is not None:
            if initial.hostname != "www.googleapis.com" or not isinstance(page_token, str) or len(page_token) > 4096:
                raise CalendarImportError("Invalid page token")
            next_url, next_params = url, {**(params or {}), "pageToken": page_token}
        else:
            if meta is not None:
                token, link = data.get("nextSyncToken"), data.get("@odata.deltaLink")
                if isinstance(token, str) and 0 < len(token) <= 4096:
                    meta["token"] = token
                elif isinstance(link, str) and initial.hostname == "graph.microsoft.com":
                    meta["token"] = _validated_page_url(link, url)
            return items
    raise CalendarImportError("Too many pages")


def _projection_revision(db, owner, account_id):
    """Bind all calendar/event contents; reminder delivery bookkeeping is incidental."""

    def columns(model, excluded):
        return [column for column in model.__table__.columns if column.key not in excluded]

    # Plain rows, not objects: thousands of dates are read twice for every sync.
    calendar_columns = columns(CalendarCal, {"updated_at"})
    calendars = db.query(*calendar_columns).filter_by(owner=owner, account_id=account_id).order_by(CalendarCal.id).all()
    calendar_ids = [row.id for row in calendars]
    event_columns = columns(CalendarEvent, {"updated_at", "last_pinged"})
    events = (
        db.query(*event_columns).filter(CalendarEvent.calendar_id.in_(calendar_ids)).order_by(CalendarEvent.uid).all()
        if calendar_ids
        else []
    )
    value = {
        "calendars": [dict(zip((c.key for c in calendar_columns), row, strict=True)) for row in calendars],
        "events": [dict(zip((c.key for c in event_columns), row, strict=True)) for row in events],
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _account_revision(row):
    return (
        row.id,
        row.owner,
        row.provider,
        row.enabled,
        row.created_at,
        row.updated_at,
        row.oauth_access_token,
        row.oauth_refresh_token,
        row.oauth_token_expiry,
    )


async def _list_remote_calendars(client, provider, headers, *, budget=None):
    url = (
        "https://www.googleapis.com/calendar/v3/users/me/calendarList"
        if provider == "google"
        else "https://graph.microsoft.com/v1.0/me/calendars"
    )
    calendars = await _get_all(client, url, headers, budget=budget)
    if len(calendars) > CALENDAR_LIMIT:
        raise CalendarImportError("Too many calendars")
    result = {}
    for remote in calendars:
        calendar_id = remote.get("id")
        if not isinstance(calendar_id, str) or not 1 <= len(calendar_id) <= 1024 or calendar_id in result:
            raise CalendarImportError("Invalid calendar identity")
        result[calendar_id] = remote
    return result


def _calendar_name(provider, remote):
    name = remote.get("summary") if provider == "google" else remote.get("name")
    return (
        name.strip()[:300]
        if isinstance(name, str) and name.strip()
        else ({"google": "Google Calendar", "microsoft": "Microsoft Calendar", "caldav": "CalDAV"}[provider])
    )


def _managed_account(db, owner, account_id):
    account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner).first()
    if not account or not (
        (account.id.startswith(MANAGED_PREFIX) and account.provider in PROVIDERS)
        or (account.id.startswith(CALDAV_PREFIX) and account.provider == "caldav")
        or (account.id.startswith(ICS_PREFIX) and account.provider == "ics")
    ):
        raise HTTPException(404, "Kalenderkonto wurde nicht gefunden.")
    return account


def _calendar_copies(db, account):
    return db.query(CalendarCal).filter_by(owner=account.owner, account_id=account.id, source=account.provider)


def _caldav_client(credential):
    if not credential:
        raise CalDavError("Bitte das CalDAV-Konto erneut verbinden.")
    return CalDavReadClient(*json.loads(credential))


async def _selection_catalog(owner, account_id):
    with SessionLocal() as db:
        account = _managed_account(db, owner, account_id)
        provider = account.provider
        if provider == "caldav":
            revision = _account_revision(account)
            credential = account.oauth_access_token
    if provider == "caldav":
        try:
            return await _caldav_client(credential).calendars(), revision
        except (httpx.HTTPError, OSError, ValueError):
            raise HTTPException(
                502, "CalDAV-Kalenderliste konnte nicht abgerufen werden. Prüfe Server und App-Passwort."
            ) from None
    credentials = await _access_token(
        account_id, owner, token_client=CalendarTokenClient(provider, tenant=_microsoft_tenant()), require_enabled=False
    )
    if not credentials:
        raise HTTPException(409, "Bitte das Kalenderkonto erneut verbinden.")
    with SessionLocal() as db:
        account = _managed_account(db, owner, account_id)
        if credentials != (account.provider, account.oauth_access_token):
            raise HTTPException(409, "Das Kalenderkonto wurde geändert.")
        revision = _account_revision(account)
    try:
        catalog = await _list_remote_calendars(
            CalendarReadClient(provider), provider, {"Authorization": f"Bearer {credentials[1]}"}
        )
    except (CalendarImportError, httpx.HTTPError, OSError, ValueError):
        raise HTTPException(502, "Die Kalenderliste konnte nicht abgerufen werden.") from None
    return catalog, revision


def _single_calendar(account_id):
    if account_id.startswith(ICS_PREFIX):
        raise HTTPException(404, "Diese Kalender-Adresse ist ein einzelner Kalender.")


async def get_calendar_selection(owner, account_id):
    _single_calendar(account_id)
    catalog, revision = await _selection_catalog(owner, account_id)
    with SessionLocal() as db:
        account = _managed_account(db, owner, account_id)
        if _account_revision(account) != revision:
            raise HTTPException(409, "Das Kalenderkonto wurde geändert.")
        selected = {value for (value,) in _calendar_copies(db, account).with_entities(CalendarCal.remote_id)}
        return {
            "calendars": [
                {"id": key, "name": _calendar_name(account.provider, remote), "selected": key in selected}
                for key, remote in catalog.items()
            ]
        }


async def save_calendar_selection(owner, account_id, ids):
    _single_calendar(account_id)
    if len(ids) > CALENDAR_LIMIT or any(not 1 <= len(value) <= 1024 for value in ids) or len(ids) != len(set(ids)):
        raise HTTPException(422, "Ungültige Kalenderauswahl.")
    catalog, revision = await _selection_catalog(owner, account_id) if ids else ({}, None)
    if not set(ids).issubset(catalog):
        raise HTTPException(422, "Mindestens ein Kalender ist nicht verfügbar.")
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = _managed_account(db, owner, account_id)
        if revision is not None and _account_revision(account) != revision:
            raise HTTPException(409, "Die Kalenderauswahl wurde zwischenzeitlich geändert.")
        copies = _calendar_copies(db, account)
        existing = {value for (value,) in copies.with_entities(CalendarCal.remote_id)}
        if account.provider in PROVIDERS:
            from myai.calendar_write_access import revoke_targets

            selected_ids = {
                row[0] for row in copies.filter(CalendarCal.remote_id.in_(ids)).with_entities(CalendarCal.id)
            }
            revoke_targets(db, owner, account_id=account.id, selected_ids=selected_ids)
        _remove_calendar_copies(db, copies.filter(CalendarCal.remote_id.not_in(ids) | CalendarCal.remote_id.is_(None)))
        for remote_id in ids:
            if remote_id not in existing:
                db.add(
                    CalendarCal(
                        id=_local_calendar_id(account.provider, account.id, remote_id),
                        owner=owner,
                        source=account.provider,
                        account_id=account.id,
                        remote_id=remote_id,
                        name=_calendar_name(account.provider, catalog[remote_id]),
                        read_only=True,
                    )
                )
        account.enabled = bool(ids)
        account.last_sync_error = None
        db.commit()
    return await sync_account(owner, account_id) if ids else {"ok": True, "imported": 0, "updated": 0, "deleted": 0}


def _sync_failed(owner, account_id, revision, message):
    with SessionLocal.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner, enabled=True).first()
        if account and _account_revision(account) == revision and account.last_sync_error != message:
            account.last_sync_error = message
    return {"ok": False, "error": message}


async def sync_account(owner: str, account_id: str, *, request_client=None, token_client=None) -> dict[str, Any]:
    """Fetch a complete account snapshot before atomically applying any changes.

    A caller can inject an HTTP client whose `stream` enforces its own network
    authority. The token refresh path remains the existing connector path.
    """
    if not owner or not account_id:
        return {"ok": False, "error": "Kalenderkonto nicht gefunden."}
    if account_id.startswith(CALDAV_PREFIX):
        return await _sync_caldav_account(owner, account_id)
    if account_id.startswith(ICS_PREFIX):
        return await _sync_ics_account(owner, account_id)
    managed = account_id.startswith(MANAGED_PREFIX)
    if managed:
        with SessionLocal() as db:
            account = _managed_account(db, owner, account_id)
            provider = account.provider
            revision = _account_revision(account)
        request_client = request_client or CalendarReadClient(provider)
        token_client = token_client or CalendarTokenClient(provider, tenant=_microsoft_tenant())
    token_info = await _access_token(
        account_id, owner, token_client=token_client, allow_legacy_refresh=request_client is None
    )
    if not token_info:
        if managed:
            message = (
                "Google-Kalender braucht eine neue Freigabe. Öffne „Google Kalender“ erneut."
                if provider == "google" and os.environ.get("MYAI_RUNTIME") == "android"
                else "Kalender kann nicht gelesen werden. Bitte Zugang prüfen."
            )
            return _sync_failed(owner, account_id, revision, message)
        return {"ok": False, "error": "Reconnect this calendar account"}
    provider, token = token_info
    db = SessionLocal()
    try:
        account = (
            db.query(CalendarAccount).filter_by(id=account_id, owner=owner, provider=provider, enabled=True).first()
        )
        if not account or provider not in PROVIDERS or account.oauth_access_token != token:
            return {"ok": False, "error": "Calendar account changed"}
        revision = _account_revision(account)
        projection_revision = _projection_revision(db, owner, account_id)
        selected = (
            {value for (value,) in _calendar_copies(db, account).with_entities(CalendarCal.remote_id)}
            if managed
            else None
        )
    finally:
        db.close()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    start = datetime.now(timezone.utc) - timedelta(days=365)
    end = datetime.now(timezone.utc) + timedelta(days=730)

    async def fetch(client):
        budget = {"bytes": 0}
        calendars = await _list_remote_calendars(client, provider, headers, budget=budget)
        states = await asyncio.to_thread(
            _load_states, owner, [_local_calendar_id(provider, account_id, value) for value in calendars]
        )
        if managed and not selected.issubset(calendars):
            raise CalendarImportError("A selected calendar is no longer available")
        snapshots, total_events, total_bytes = [], 0, 0
        for calendar_id, remote in calendars.items():
            if managed and calendar_id not in selected:
                continue
            if managed:
                with SessionLocal() as db:
                    current = _managed_account(db, owner, account_id)
                    if (
                        _account_revision(current) != revision
                        or not _calendar_copies(db, current).filter_by(remote_id=calendar_id).first()
                    ):
                        raise CalendarImportError("Calendar selection changed")
            snapshot = await _fetch_remote_calendar(
                client,
                provider,
                headers,
                remote,
                start,
                end,
                budget=budget,
                state=states.get(_local_calendar_id(provider, account_id, calendar_id)),
            )
            total_events += len(snapshot["events"])
            total_bytes += len(json.dumps(snapshot, ensure_ascii=False, default=str).encode("utf-8"))
            if total_bytes > _ACCOUNT_DATA_LIMIT:
                raise CalendarImportError("Calendar snapshot exceeds size limit")
            if total_events > _ITEM_LIMIT:
                raise CalendarImportError("Too many account events")
            snapshots.append(snapshot)
        return snapshots

    try:
        if request_client is not None:
            snapshots = await fetch(request_client)
        else:
            async with httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
                snapshots = await fetch(client)
        return await asyncio.to_thread(
            _apply_account_snapshot, owner, account_id, provider, revision, projection_revision, snapshots, start, end
        )
    except Exception as exc:
        logger.debug("Calendar snapshot not applied (%s)", type(exc).__name__)
        if managed:
            return _sync_failed(
                owner, account_id, revision, "Kalenderabruf unvollständig. Bisherige Termine bleiben erhalten."
            )
        return {
            "ok": False,
            "error": "Kalenderabruf unvollständig oder Konto geändert; bisheriger Stand bleibt erhalten.",
        }


async def _sync_caldav_account(owner, account_id):
    with SessionLocal() as db:
        account = _managed_account(db, owner, account_id)
        if not account.enabled:
            return {"ok": False, "error": "Bitte zuerst einen Kalender auswählen."}
        revision = _account_revision(account)
        projection_revision = _projection_revision(db, owner, account_id)
        selected = {value for (value,) in _calendar_copies(db, account).with_entities(CalendarCal.remote_id)}
        credential = account.oauth_access_token
    start = datetime.now(timezone.utc) - timedelta(days=365)
    end = datetime.now(timezone.utc) + timedelta(days=730)
    try:
        client = _caldav_client(credential)
        states = await asyncio.to_thread(
            _load_states, owner, [_local_calendar_id("caldav", account_id, value) for value in selected]
        )
        calendars = await client.calendars()
        if not selected.issubset(calendars):
            raise CalendarImportError("A selected calendar is no longer available")
        snapshots = []
        total_events = 0
        for remote_id in sorted(selected):
            with SessionLocal() as db:
                current = _managed_account(db, owner, account_id)
                if (
                    _account_revision(current) != revision
                    or not _calendar_copies(db, current).filter_by(remote_id=remote_id).first()
                ):
                    raise CalendarImportError("Calendar selection changed")
            snapshot = await _caldav_snapshot(
                client,
                calendars[remote_id],
                start,
                end,
                states.get(_local_calendar_id("caldav", account_id, remote_id)),
            )
            total_events += len(snapshot["events"])
            if total_events > _ITEM_LIMIT:
                raise CalendarImportError("Too many account events")
            snapshots.append(snapshot)
        return await asyncio.to_thread(
            _apply_account_snapshot, owner, account_id, "caldav", revision, projection_revision, snapshots, start, end
        )
    except Exception as exc:
        logger.debug("CalDAV snapshot not applied (%s)", type(exc).__name__)
        return _sync_failed(
            owner, account_id, revision, "Kalenderabruf unvollständig. Bisherige Termine bleiben erhalten."
        )


async def _caldav_snapshot(client, calendar, start, end, state):
    """Only the changes when the server can name them, else the whole window (and a memory for next time)."""
    known = _fresh(state, "caldav")
    if known:
        snapshot = await client.changes(calendar, known, start, end)
        if snapshot is not None:
            memory = snapshot.pop("memory", None)
            if memory is not None:
                snapshot["state"] = _new_state("caldav", **memory, **_full_read_day(known, True))
            return snapshot
    memory = await client.memory(calendar)
    snapshot = await client.snapshot(calendar, start, end)
    snapshot["delta"] = False
    snapshot["state"] = _new_state("caldav", **memory) if memory else None
    return snapshot


def _ics_window():
    now = datetime.now(timezone.utc)
    return now - timedelta(days=365), now + timedelta(days=730)


def _left_out_note(count):
    if not count:
        return None
    return "Ein Termin konnte nicht gelesen werden." if count == 1 else f"{count} Termine konnten nicht gelesen werden."


async def _ics_snapshot(url, state=None):
    """The calendar behind a calendar address as one snapshot, or None when it is unchanged since `state`; nothing
    is stored here."""
    start, end = _ics_window()
    known = _fresh(state, "ics")
    feed = await ics_feed.fetch(url, known)
    if feed.unchanged:
        return None, start, end, feed
    # The work is bounded, and it runs beside the app so that a heavy calendar never holds it up.
    events, skipped = await asyncio.to_thread(ics_feed.events_between, feed.calendar, start, end)
    snapshot = {
        "id": "feed",
        "name": ics_feed.name_of(feed.calendar) or "Kalender",
        "color": "#5b8abf",
        "events": events,
        "read_only": True,
        "skipped": skipped,
        "state": _new_state("ics", etag=feed.etag, modified=feed.modified, digest=feed.digest, skipped=skipped),
    }
    return snapshot, start, end, feed


async def connect_ics(owner, settings):
    """Subscribe to a calendar address (read only). The address is stored encrypted and never given back."""
    if not isinstance(settings, dict) or set(settings) != {"url"}:
        raise HTTPException(422, "Bitte gib die Kalender-Adresse ein.")
    try:
        url = ics_feed.feed_url(settings["url"])
        snapshot, start, end, _ = await _ics_snapshot(url)
    except ics_feed.IcsError as error:
        raise HTTPException(422, str(error)) from None
    owner = calendar_owner(owner)
    account_id = ICS_PREFIX + hashlib.sha256(json.dumps([owner, url]).encode()).hexdigest()
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner, provider="ics").first()
        if account is None:
            account = CalendarAccount(id=account_id, owner=owner, provider="ics")
            db.add(account)
        account.enabled = True
        account.label = ics_feed.host_of(url)[:200]
        account.account_email = ics_feed.shown(url)
        account.display_name = snapshot["name"]
        account.oauth_access_token = json.dumps([url])
        account.last_sync_error = None
        db.commit()
        revision = _account_revision(account)
        projection_revision = _projection_revision(db, owner, account_id)
    try:
        await asyncio.to_thread(
            _apply_account_snapshot, owner, account_id, "ics", revision, projection_revision, [snapshot], start, end
        )
    except Exception as exc:
        logger.debug("Calendar address not applied (%s)", type(exc).__name__)
        raise HTTPException(500, "Der Kalender konnte nicht gespeichert werden.") from None
    _ics_attempts[account_id] = time.monotonic()
    return {"ok": True, "account_id": account_id, "skipped": snapshot["skipped"]}


async def _sync_ics_account(owner, account_id):
    with SessionLocal() as db:
        account = _managed_account(db, owner, account_id)
        revision = _account_revision(account)
        projection_revision = _projection_revision(db, owner, account_id)
        credential = account.oauth_access_token
    _ics_attempts[account_id] = time.monotonic()
    calendar_id = _local_calendar_id("ics", account_id, "feed")
    try:
        (url,) = json.loads(credential)
        state = (await asyncio.to_thread(_load_states, owner, [calendar_id])).get(calendar_id)
        snapshot, start, end, feed = await _ics_snapshot(url, state)
        if snapshot is None:  # nothing new at the address: nothing to read, nothing to write
            # A new ETag or date for the same text is kept, so that the next ask can be answered by the server.
            moved = feed.etag and (feed.etag, feed.modified) != (state.get("etag"), state.get("modified"))
            renewed = {**state, "etag": feed.etag, "modified": feed.modified} if moved else None
            await asyncio.to_thread(
                _touch_account,
                owner,
                account_id,
                revision,
                _left_out_note(state.get("skipped", 0)),
                calendar_id,
                renewed,
            )
            return {"ok": True, "imported": 0, "updated": 0, "deleted": 0}
        return await asyncio.to_thread(
            _apply_account_snapshot, owner, account_id, "ics", revision, projection_revision, [snapshot], start, end
        )
    except ics_feed.IcsError as error:
        return _sync_failed(owner, account_id, revision, str(error))
    except Exception as exc:
        logger.debug("Calendar address not applied (%s)", type(exc).__name__)
        return _sync_failed(
            owner, account_id, revision, "Kalenderabruf unvollständig. Bisherige Termine bleiben erhalten."
        )


def _touch_account(owner, account_id, revision, note, calendar_id=None, renewed=None):
    """An unchanged calendar address: only the time of the check (and, if it came with new validators, the memory)."""
    with SessionLocal.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = db.query(CalendarAccount).filter_by(id=account_id, owner=owner, enabled=True).first()
        if account and _account_revision(account) == revision:
            _read_now(account, note)
            memory = db.get(CalendarSyncState, calendar_id) if renewed else None
            if memory is not None:
                memory.state = json.dumps(renewed)


async def sync_all_accounts(owner: str, *, due_only: bool = False) -> dict[str, Any]:
    """due_only: the background refresh, which asks a calendar address only every ICS_REFRESH_SECONDS."""
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        rows = db.query(CalendarAccount.id).filter(
            CalendarAccount.owner == owner,
            CalendarAccount.enabled.is_(True),
        )
        rows = rows.filter(_managed_accounts_filter())
        account_ids = [row[0] for row in rows.all()]
    finally:
        db.close()
    if due_only:
        now = time.monotonic()
        account_ids = [
            value
            for value in account_ids
            if not value.startswith(ICS_PREFIX)
            or now - _ics_attempts.get(value, -ICS_REFRESH_SECONDS) >= ICS_REFRESH_SECONDS
        ]
    results = []
    for account_id in account_ids:
        try:
            results.append(await sync_account(owner, account_id))
        except HTTPException as error:
            results.append({"ok": False, "error": error.detail})
    return {
        "ok": all(item.get("ok") for item in results) if results else True,
        "accounts": results,
        "imported": sum(int(item.get("imported", 0)) for item in results),
        "updated": sum(int(item.get("updated", 0)) for item in results),
        "deleted": sum(int(item.get("deleted", 0)) for item in results),
    }


async def _fetch_remote_calendar(client, provider, headers, remote, start, end, *, budget=None, state=None):
    """One calendar of an account: only what changed since `state` when the provider can say so, else the window."""
    remote_id = remote["id"]
    if provider == "google":
        url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(remote_id, safe='')}/events"
        window = {
            "timeMin": start.isoformat().replace("+00:00", "Z"),
            "timeMax": end.isoformat().replace("+00:00", "Z"),
            "singleEvents": "true",
            "showDeleted": "true",
            "maxResults": 2500,
        }
        # Google refuses a window together with a sync token; the changes then come for every date.
        changes = {"singleEvents": "true", "showDeleted": "true", "maxResults": 2500}
        normalize = _normalize_google_event
        color = remote.get("backgroundColor")
        color = color if isinstance(color, str) and re.fullmatch(r"#[A-Fa-f0-9]{6}", color) else "#4285f4"
        read_only = remote.get("accessRole") not in {"owner", "writer"}
    else:
        url = f"https://graph.microsoft.com/v1.0/me/calendars/{quote(remote_id, safe='')}/calendarView/delta"
        window = {
            "startDateTime": start.isoformat(),
            "endDateTime": end.isoformat(),
        }  # Graph's delta query does not support `$select`
        changes = None
        normalize = _normalize_microsoft_event
        color = "#0078d4"
        read_only = remote.get("canEdit") is not True
        headers = {**headers, "Prefer": "odata.maxpagesize=500"}
    meta, delta, raw_events = {}, False, None
    known = _fresh(state, provider)
    if known and known.get("token"):
        try:
            if provider == "google":
                raw_events = await _get_all(
                    client, url, headers, {**changes, "syncToken": known["token"]}, budget=budget, meta=meta
                )
            else:
                link = urlsplit(known["token"])
                base = f"{link.scheme}://{link.netloc}{link.path}"
                raw_events = await _get_all(
                    client, base, headers, dict(parse_qsl(link.query, keep_blank_values=True)), budget=budget, meta=meta
                )
            delta = True
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 410:  # 410: the provider no longer knows the token
                raise
            meta = {}
    if raw_events is None:
        raw_events = await _get_all(client, url, headers, window, budget=budget, meta=meta)
    normalized, seen = {}, set()
    for raw in raw_events:
        event_id = raw.get("id")
        # A full read lists every date once; a list of changes may name one twice: the last entry counts.
        if not isinstance(event_id, str) or not event_id or (event_id in seen and not delta):
            raise CalendarImportError("Invalid event identity")
        seen.add(event_id)
        cancelled = (provider == "google" and raw.get("status") == "cancelled") or (
            provider == "microsoft" and (raw.get("isCancelled") is True or "@removed" in raw)
        )
        item = {"remote_id": event_id, "status": "cancelled"} if cancelled else normalize(raw)
        if not item or item.get("remote_id") != event_id:
            raise CalendarImportError("Invalid event data")
        normalized[event_id] = item
    normalized = list(normalized.values())
    return {
        "id": remote_id,
        "name": _calendar_name(provider, remote),
        "color": color,
        "read_only": read_only,
        "events": normalized,
        "delta": delta,
        "state": _new_state(provider, token=meta["token"], **_full_read_day(known, delta))
        if meta.get("token")
        else None,
    }


def _apply_account_snapshot(owner, account_id, provider, revision, projection_revision, snapshots, start, end):
    """Write a sync into the calendar. A snapshot is the whole window (what it no longer lists is deleted) or, with
    `delta`, only what changed (deleted dates arrive as cancelled items or in `removed_hrefs`). Either way only
    rows that differ are written, and the memory for the next sync (`state`) is saved in the same step."""
    db = SessionLocal()
    imported = updated = deleted = 0
    try:
        _state_table(db.get_bind())
        # Serialize the final account check and projection against concurrent
        # disconnects on the canonical SQLite store.
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        account = (
            db.query(CalendarAccount).filter_by(id=account_id, owner=owner, provider=provider, enabled=True).first()
        )
        if not account or _account_revision(account) != revision:
            raise CalendarImportError("Calendar account changed")
        if _projection_revision(db, owner, account_id) != projection_revision:
            raise CalendarImportError("Calendar data changed")
        note_due = _note_due(account)
        for snap in snapshots:
            before = (imported, updated, deleted)
            remote_id = snap["id"]
            local_id = _local_calendar_id(provider, account_id, remote_id)
            calendar = db.query(CalendarCal).filter_by(id=local_id, owner=owner).first()
            if calendar is None:
                calendar = CalendarCal(
                    id=local_id, owner=owner, name=snap["name"], source=provider, account_id=account_id
                )
                db.add(calendar)
            elif calendar.source != provider or calendar.account_id != account_id or calendar.remote_id != remote_id:
                raise CalendarImportError("Calendar identity conflict")
            calendar.name, calendar.color = snap["name"], snap["color"]
            calendar.read_only = is_managed_account(account.id) or snap["read_only"]
            calendar.remote_id = remote_id
            db.flush()
            delta = bool(snap.get("delta"))
            memory = db.get(CalendarSyncState, local_id)
            news = snap["events"] or snap.get("removed_hrefs") or snap.get("replaced_hrefs")
            if delta and not news and memory is not None and snap.get("state"):
                # Nothing new. Google and Microsoft hand out a new token each time all the same; the old one stays good.
                if note_due or provider not in PROVIDERS:
                    memory.state = json.dumps(snap["state"])
                continue
            seen = set()
            # One read of the stored appointments, then compare in memory: only what changed is written.
            stored = {
                row.remote_id: row
                for row in db.query(CalendarEvent).filter_by(calendar_id=local_id).all()
                if row.remote_id
            }
            window_low, window_high = start.replace(tzinfo=None), end.replace(tzinfo=None)
            for item in snap["events"]:
                item_id = item["remote_id"]
                event = stored.get(item_id)
                if event and event.origin != provider:
                    raise CalendarImportError("Event identity conflict")
                outside = delta and "dtstart" in item and (item["dtend"] < window_low or item["dtstart"] > window_high)
                if item.get("status") == "cancelled" or outside:
                    if event:
                        db.delete(event)
                        del stored[item_id]
                        deleted += 1
                    continue
                seen.add(item_id)
                new_event = event is None
                if new_event:
                    event = CalendarEvent(
                        uid=_local_event_uid(provider, account_id, remote_id, item_id),
                        calendar_id=local_id,
                        remote_id=item_id,
                        origin=provider,
                    )
                    db.add(event)
                    stored[item_id] = event
                    imported += 1
                changed = False
                for key, value in item.items():
                    if key == "remote_id":
                        continue
                    field = "remote_etag" if key == "etag" else key
                    if getattr(event, field) != value:
                        setattr(event, field, value)
                        changed = True
                if changed and not new_event:
                    updated += 1
            if delta:
                # CalDAV names the files that changed or went; their dates are replaced as a whole.
                replaced = set(snap.get("removed_hrefs", ())) | set(snap.get("replaced_hrefs", ()))
                for item_id, event in stored.items():
                    if event.origin == provider and item_id not in seen and event.remote_href in replaced:
                        db.delete(event)
                        deleted += 1
            else:
                for item_id, event in stored.items():
                    # A calendar address hands over the whole calendar: whatever it no longer lists is gone, however
                    # long the appointment. The other accounts only judge what lies inside the asked window.
                    if (
                        event.origin == provider
                        and item_id not in seen
                        and (provider == "ics" or window_low <= event.dtstart <= window_high)
                    ):
                        db.delete(event)
                        deleted += 1
            if snap.get("state") is None:
                if memory is not None:
                    db.delete(memory)
            elif memory is None:
                db.add(CalendarSyncState(calendar_id=local_id, owner=owner, state=json.dumps(snap["state"])))
            else:
                memory.state = json.dumps(snap["state"])
            if before != (imported, updated, deleted):
                calendar.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        note = _left_out_note(sum(snap.get("skipped", 0) for snap in snapshots))
        _read_now(account, note, changed=bool(imported or updated or deleted))
        db.commit()
        return {"ok": True, "imported": imported, "updated": updated, "deleted": deleted}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _google_event_payload(event: CalendarEvent) -> dict[str, Any]:
    if event.all_day:
        start = {"date": event.dtstart.date().isoformat()}
        end = {"date": event.dtend.date().isoformat()}
    else:
        start = {"dateTime": event.dtstart.replace(tzinfo=timezone.utc).isoformat()}
        end = {"dateTime": event.dtend.replace(tzinfo=timezone.utc).isoformat()}
    payload: dict[str, Any] = {
        "summary": event.summary or "",
        "description": event.description or "",
        "location": event.location or "",
        "start": start,
        "end": end,
    }
    if event.rrule:
        payload["recurrence"] = [f"RRULE:{event.rrule}"]
    return payload


def _microsoft_event_payload(event: CalendarEvent) -> dict[str, Any]:
    return {
        "subject": event.summary or "",
        "body": {"contentType": "text", "content": event.description or ""},
        "start": {"dateTime": event.dtstart.replace(tzinfo=timezone.utc).isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": event.dtend.replace(tzinfo=timezone.utc).isoformat(), "timeZone": "UTC"},
        "isAllDay": bool(event.all_day),
        "location": {"displayName": event.location or ""},
    }


async def push_event(owner: str, uid: str, action: str) -> dict[str, Any]:
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        event = (
            db.query(CalendarEvent)
            .join(CalendarCal)
            .filter(
                CalendarEvent.uid == uid,
                CalendarCal.owner == owner,
            )
            .first()
        )
        if not event or not event.calendar or event.calendar.source not in PROVIDERS:
            return {"ok": True, "skipped": True}
        calendar = event.calendar
        if is_managed_account(calendar.account_id):
            return {"ok": False, "error": "Diese Kalenderverbindung erlaubt nur Lesen."}
        snapshot = {
            "account_id": calendar.account_id,
            "provider": calendar.source,
            "calendar_remote_id": calendar.remote_id,
            "event_remote_id": event.remote_id,
            "payload": _google_event_payload(event) if calendar.source == "google" else _microsoft_event_payload(event),
        }
    finally:
        db.close()
    token_info = await _access_token(snapshot["account_id"], owner)
    if not token_info:
        return {"ok": False, "error": "Reconnect this calendar account"}
    provider, token = token_info
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    calendar_remote_id = snapshot["calendar_remote_id"]
    event_remote_id = snapshot["event_remote_id"]
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        if provider == "google":
            base = f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar_remote_id, safe='')}/events"
            if action == "create":
                response = await client.post(base, headers=headers, json=snapshot["payload"])
            else:
                response = await client.patch(
                    f"{base}/{quote(event_remote_id, safe='')}", headers=headers, json=snapshot["payload"]
                )
        else:
            base = f"https://graph.microsoft.com/v1.0/me/calendars/{quote(calendar_remote_id, safe='')}/events"
            if action == "create":
                response = await client.post(base, headers=headers, json=snapshot["payload"])
            else:
                response = await client.patch(
                    f"{base}/{quote(event_remote_id, safe='')}", headers=headers, json=snapshot["payload"]
                )
        response.raise_for_status()
        if action == "create":
            remote_id = str(response.json().get("id") or "")
            if remote_id:
                db = SessionLocal()
                try:
                    row = db.query(CalendarEvent).filter(CalendarEvent.uid == uid).first()
                    if row:
                        row.remote_id = remote_id
                        row.origin = provider
                        db.commit()
                finally:
                    db.close()
    return {"ok": True}


async def delete_remote_event(owner: str, event: CalendarEvent) -> dict[str, Any]:
    calendar = event.calendar
    if not calendar or calendar.source not in PROVIDERS or not event.remote_id:
        return {"ok": True, "skipped": True}
    if is_managed_account(calendar.account_id):
        return {"ok": False, "error": "Diese Kalenderverbindung erlaubt nur Lesen."}
    token_info = await _access_token(calendar.account_id, owner)
    if not token_info:
        return {"ok": False, "error": "Reconnect this calendar account"}
    provider, token = token_info
    if provider == "google":
        url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar.remote_id, safe='')}/events/{quote(event.remote_id, safe='')}"
    else:
        url = f"https://graph.microsoft.com/v1.0/me/calendars/{quote(calendar.remote_id, safe='')}/events/{quote(event.remote_id, safe='')}"
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        response = await client.delete(url, headers={"Authorization": f"Bearer {token}"})
        if response.status_code not in {200, 202, 204, 404, 410}:
            response.raise_for_status()
    return {"ok": True}


async def respond_to_event(owner: str, uid: str, response_status: str) -> dict[str, Any]:
    mapping_google = {"accepted": "accepted", "declined": "declined", "tentative": "tentative"}
    mapping_microsoft = {"accepted": "accept", "declined": "decline", "tentative": "tentativelyAccept"}
    requested = str(response_status or "").strip().lower()
    if requested not in mapping_google:
        return {"ok": False, "error": "Bitte wähle zusagen, vielleicht oder absagen."}
    owner = calendar_owner(owner)
    db = SessionLocal()
    try:
        event = (
            db.query(CalendarEvent)
            .join(CalendarCal)
            .filter(
                CalendarEvent.uid == uid,
                CalendarCal.owner == owner,
            )
            .first()
        )
        if not event or not event.calendar or event.calendar.source not in PROVIDERS or not event.remote_id:
            return {"ok": False, "error": "This invitation is not linked to Google or Microsoft"}
        if is_managed_account(event.calendar.account_id):
            return {"ok": False, "error": "Diese Kalenderverbindung erlaubt nur Lesen."}
        provider = event.calendar.source
        account_id = event.calendar.account_id
        calendar_remote_id = event.calendar.remote_id
        event_remote_id = event.remote_id
    finally:
        db.close()
    token_info = await _access_token(account_id, owner)
    if not token_info:
        return {"ok": False, "error": "Reconnect this calendar account"}
    _, token = token_info
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        if provider == "google":
            url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar_remote_id, safe='')}/events/{quote(event_remote_id, safe='')}"
            current = await client.get(url, headers=headers)
            current.raise_for_status()
            payload = current.json()
            changed = False
            for attendee in payload.get("attendees") or []:
                if attendee.get("self"):
                    attendee["responseStatus"] = mapping_google[requested]
                    changed = True
            if not changed:
                return {"ok": False, "error": "Du stehst nicht in der Teilnehmerliste dieses Termins."}
            response = await client.patch(url, headers=headers, json={"attendees": payload.get("attendees")})
        else:
            action = mapping_microsoft[requested]
            url = f"https://graph.microsoft.com/v1.0/me/events/{quote(event_remote_id, safe='')}/{action}"
            response = await client.post(url, headers=headers, json={"comment": "", "sendResponse": True})
        response.raise_for_status()
    db = SessionLocal()
    try:
        event = db.query(CalendarEvent).filter(CalendarEvent.uid == uid).first()
        if event:
            event.response_status = requested
            db.commit()
    finally:
        db.close()
    return {"ok": True, "response_status": requested}
