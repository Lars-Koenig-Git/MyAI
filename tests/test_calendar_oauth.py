"""Check both provider login flows without using a real account or network."""

from contextlib import contextmanager
import asyncio
import base64
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from test_assistant_credentials import database
from test_calendar_import_scope import setup_calendar
from myai.base.database import CalendarAccount, CalendarEvent
from myai import calendar_connectors as connectors, calendar_transport, mail_accounts
from myai.app import configuration
from myai.routes import router
from myai.engine.auth_helpers import require_user


@pytest.fixture
def oauth(monkeypatch, setup_calendar):
    monkeypatch.setattr(connectors, "_logins", {})
    monkeypatch.setattr(connectors, "_google_android_grants", {})
    monkeypatch.delenv("MYAI_RUNTIME", raising=False)
    monkeypatch.setenv("GOOGLE_CALENDAR_OAUTH_CLIENT_ID", "synthetic-google")
    monkeypatch.setenv("MICROSOFT_CALENDAR_OAUTH_CLIENT_ID", "synthetic-microsoft")
    monkeypatch.setenv("MICROSOFT_OAUTH_TENANT", "common")
    app = FastAPI()
    app.include_router(router)

    def authenticate(request: Request):
        cookie = request.cookies.get("odysseus_session")
        if not cookie:
            raise HTTPException(401)
        return "bob" if cookie == "bob-session" else "alice"

    app.dependency_overrides[require_user] = authenticate
    with TestClient(app, base_url="http://127.0.0.1:8765", follow_redirects=False) as client:
        yield client


def start(client, provider="google", *, session="alice-session"):
    response = client.get(
        f"/api/myai/calendar/oauth/{provider}/authorize",
        headers={"Cookie": f"odysseus_session={session}"},
    )
    assert response.status_code == 307
    assert response.headers["referrer-policy"] == "no-referrer"
    return parse_qs(urlsplit(response.headers["location"]).query, strict_parsing=True)


def callback(client, query, *, session="alice-session", redirect=None):
    return client.get(
        redirect or query["redirect_uri"][0],
        headers={"Cookie": f"odysseus_session={session}"} if session else {},
        params={"code": "synthetic-code", "state": query["state"][0]},
    )


def provider_mock(monkeypatch, provider, query, *, grant=True):
    exchanges = []
    active = []

    @contextmanager
    def network(url, *, public_only):
        assert public_only
        active.append(httpx.URL(url))
        try:
            yield
        finally:
            active.pop()

    def exchange(request):
        assert len(active) == 1
        assert (active[0].scheme, active[0].host, active[0].path) == (
            request.url.scheme,
            request.url.host,
            request.url.path,
        )
        exchanges.append(request)
        if request.method == "POST":
            form = parse_qs(request.content.decode())
            digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
            assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == query["code_challenge"][0]
            assert form["redirect_uri"] == query["redirect_uri"]
            if query["redirect_uri"][0].startswith("msal"):
                assert "client_secret" not in form
                assert form["client_id"] == query["client_id"]
            scope = query["scope"][0] if grant else "openid profile email User.Read"
            return httpx.Response(
                200,
                json={
                    "scope": scope,
                    "access_token": "synthetic-access",
                    "refresh_token": "synthetic-refresh",
                    "expires_in": 3600,
                },
            )
        assert request.headers["Authorization"] == "Bearer synthetic-access"
        path = request.url.path
        if path.endswith("/calendarList"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "personal", "summary": "Privat", "accessRole": "owner"},
                        {"id": "work", "summary": "Arbeit", "accessRole": "owner"},
                    ]
                },
            )
        if path == "/v1.0/me/calendars":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {"id": "personal", "name": "Privat", "canEdit": True},
                        {"id": "work", "name": "Arbeit", "canEdit": True},
                    ]
                },
            )
        if path.endswith(("/events", "/calendarView/delta")):
            assert "/personal/" in path, "An unselected calendar was contacted"
            start = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
            end = start + timedelta(hours=1)
            if provider == "google":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "test-event",
                                "summary": "Synthetischer Termin",
                                "start": {"dateTime": start.isoformat()},
                                "end": {"dateTime": end.isoformat()},
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "test-event",
                            "subject": "Synthetischer Termin",
                            "start": {"dateTime": start.isoformat(), "timeZone": "UTC"},
                            "end": {"dateTime": end.isoformat(), "timeZone": "UTC"},
                        }
                    ]
                },
            )
        profile = {"email": "calendar@example.test"} if provider == "google" else {"mail": "calendar@example.test"}
        return httpx.Response(200, json={"id": "provider-account", **profile})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(calendar_transport, "network_access", network)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(exchange), **kwargs)
    )
    return exchanges


@pytest.mark.parametrize(
    "provider,hosts",
    [
        ("google", ["oauth2.googleapis.com", "www.googleapis.com"]),
        ("microsoft", ["login.microsoftonline.com", "graph.microsoft.com"]),
    ],
)
def test_oauth_binds_provider_session_and_pkce_without_importing(
    oauth, setup_calendar, monkeypatch, tmp_path, provider, hosts
):
    release = tmp_path / 'releases' / '10402'
    release.mkdir(parents=True)
    (release / 'DESKTOP-RELEASE.json').touch()
    registration = tmp_path / configuration.MAIL_REGISTRATION
    mail_client = f'installed-{provider}-client'
    fields = {'client_id': mail_client}
    if provider == 'google':
        fields['client_secret'] = 'installed-google-test-value'
    registration.write_text(json.dumps({provider: fields}), encoding='utf-8')
    registration.chmod(0o600)
    monkeypatch.setattr(configuration, 'ROOT', release)
    for connection in ('MAIL', 'CALENDAR'):
        monkeypatch.delenv(f'MYAI_{connection}_{provider.upper()}_CLIENT_ID', raising=False)
    env = configuration.local_environment(tmp_path / 'assistant', 8765)
    monkeypatch.setattr(os, 'environ', env)

    query = start(oauth, provider)
    assert query["client_id"] == [mail_client]
    assert query["redirect_uri"] == [f"http://127.0.0.1:8765/api/myai/calendar/oauth/{provider}/callback"]
    assert query["code_challenge_method"] == ["S256"]
    scopes = query["scope"][0].split()
    assert all("gmail" not in scope and "Mail." not in scope for scope in scopes)
    assert "https://www.googleapis.com/auth/calendar" not in scopes
    assert "Calendars.ReadWrite" not in scopes
    assert "code_verifier" not in query
    calls = provider_mock(monkeypatch, provider, query)
    assert callback(oauth, query, session=None).status_code == 401
    assert "invalid_state" in callback(oauth, query, session="alice-other-session").headers["location"]
    assert "invalid_state" in callback(oauth, query, session="bob-session").headers["location"]
    other = "microsoft" if provider == "google" else "google"
    wrong_provider = query["redirect_uri"][0].replace(f"/{provider}/callback", f"/{other}/callback")
    assert "invalid_state" in callback(oauth, query, redirect=wrong_provider).headers["location"]
    assert not calls

    response = callback(oauth, query)
    assert response.status_code == 303
    assert "calendar_oauth_success=1" in response.headers["location"]
    assert response.headers["cache-control"] == "no-store"
    assert "invalid_state" in callback(oauth, query).headers["location"]
    assert [request.url.host for request in calls] == hosts
    exchanged = parse_qs(calls[0].content.decode())
    assert exchanged['client_id'] == [mail_client]
    if provider == 'google':
        assert exchanged['client_secret'] == ['installed-google-test-value']
    else:
        assert 'client_secret' not in exchanged

    with connectors.SessionLocal() as db:
        account = db.query(CalendarAccount).filter_by(account_email="calendar@example.test").one()
        assert (account.provider, account.owner, account.enabled) == (provider, "alice", False)
        assert db.query(CalendarEvent).count() == 0
    with setup_calendar.connect() as db:
        raw = db.execute(text("SELECT oauth_refresh_token FROM calendar_accounts WHERE id LIKE 'oauth-%'")).scalar_one()
        assert raw.startswith("enc:") and "synthetic-refresh" not in raw


def test_calendar_only_provider_registration_stays_separate_from_mail(oauth, monkeypatch):
    for provider in ('google', 'microsoft'):
        upper = provider.upper()
        monkeypatch.delenv(f'{upper}_OAUTH_CLIENT_ID', raising=False)
        monkeypatch.delenv(f'{upper}_MAIL_OAUTH_CLIENT_ID', raising=False)
        monkeypatch.delenv(f'MYAI_MAIL_{upper}_CLIENT_ID', raising=False)
        assert connectors.connector_readiness()[provider]['configured']
        assert not mail_accounts._mail_available(provider)
        monkeypatch.setenv(f'{upper}_OAUTH_CLIENT_ID', 'legacy-client')
        monkeypatch.setenv(f'{upper}_OAUTH_CLIENT_SECRET', 'legacy-test-value')
        monkeypatch.delenv(f'{upper}_CALENDAR_OAUTH_CLIENT_SECRET', raising=False)
        assert connectors._provider_config(provider)['client_secret'] == ''
        assert mail_accounts._config(provider)['client_secret'] == 'legacy-test-value'


def test_new_attempt_replaces_old_and_refused_scope_never_saves_account(oauth, monkeypatch):
    previous = start(oauth)
    current = start(oauth)
    calls = provider_mock(monkeypatch, "google", current, grant=False)
    assert "invalid_state" in callback(oauth, previous).headers["location"]
    assert not calls
    assert "token_exchange_failed" in callback(oauth, current).headers["location"]
    assert [request.method for request in calls] == ["POST"]
    with connectors.SessionLocal() as db:
        assert db.query(CalendarAccount).count() == 1


def test_login_rejects_untrusted_loopback_host(oauth):
    response = oauth.get(
        "/api/myai/calendar/oauth/google/authorize",
        headers={"Cookie": "odysseus_session=alice-session", "Host": "example.test"},
    )
    assert response.status_code == 422
    assert not connectors._logins


def test_android_microsoft_return_requires_both_cookies_and_consumes_once(oauth, monkeypatch):
    identifier = "12345678-1234-4234-a234-123456789abc"
    native = "/api/myai/calendar/native/microsoft"
    owner_cookie = "odysseus_session=alice-session"
    capability = "myai_shell_cap=synthetic-capability"
    alice = {"Cookie": f"{capability}; {owner_cookie}"}
    assert oauth.post(native + "/start", headers=alice).status_code == 503
    monkeypatch.setenv("MYAI_RUNTIME", "android")
    monkeypatch.setenv("MYAI_ANDROID_MICROSOFT_CALENDAR_CLIENT_ID", identifier)
    monkeypatch.setenv("MICROSOFT_CALENDAR_OAUTH_CLIENT_SECRET", "synthetic-desktop-secret")
    guard = run_path(str(Path(__file__).resolve().parents[1] / "platforms/android/shell_capability.py"))["guard"]
    guarded = guard(oauth.app, "synthetic-capability")
    with TestClient(guarded, base_url="http://127.0.0.1:8765", follow_redirects=False) as app:
        assert app.post(native + "/start", headers={"Cookie": owner_cookie}).status_code == 403
        assert app.post(native + "/start", headers={"Cookie": capability}).status_code == 401
        readiness = app.get("/api/myai/calendar/connectors", headers=alice).json()["readiness"]
        assert not readiness["google"]["configured"] and readiness["microsoft"]["configured"]
        result = app.post(native + "/start", headers=alice)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        query = parse_qs(urlsplit(result.json()["authorize"]).query)
        redirect = f"msal{identifier}://auth"
        assert query["redirect_uri"] == [redirect]
        assert query["client_id"] == [identifier]
        assert query["code_challenge_method"] == ["S256"]
        assert "Calendars.ReadWrite" not in query["scope"][0]
        calls = provider_mock(monkeypatch, "microsoft", query)
        data = redirect + "?" + urlencode({"state": query["state"][0], "code": "synthetic-code"})
        finish = native + "/callback"
        assert app.post(finish, content=data, headers={"Cookie": owner_cookie}).status_code == 403
        assert app.get("/api/myai/calendar/oauth/microsoft/callback", headers=alice).status_code == 409
        for session in ("alice-other-session", "bob-session"):
            headers = {"Cookie": f"{capability}; odysseus_session={session}"}
            assert "invalid_state" in app.post(finish, headers=headers, content=data).headers["location"]
        assert "invalid_state" in app.post(finish, headers=alice, content=data + "&code=duplicate").headers["location"]
        assert (
            "invalid_state"
            in app.post(finish, headers=alice, content=data.replace("://auth", "://other")).headers["location"]
        )
        assert app.post(finish, headers=alice, content="X" * 8193).status_code == 413
        assert not calls

        response = app.post(finish, headers=alice, content=data)
        assert response.status_code == 303 and response.headers["cache-control"] == "no-store"
        assert "calendar_oauth_success=1" in response.headers["location"]
        assert "synthetic-code" not in response.headers["location"]
        assert "invalid_state" in app.post(finish, headers=alice, content=data).headers["location"]
        assert len(calls) == 2
    with connectors.SessionLocal() as db:
        account = db.query(CalendarAccount).filter_by(provider="microsoft").one()
        assert account.owner == "alice" and not account.enabled
        assert db.query(CalendarEvent).count() == 0
        account_id = account.id
        account.oauth_token_expiry = "0"
        db.commit()

    class Refresh:
        async def post(self, url, *, data):
            assert url == "https://login.microsoftonline.com/common/oauth2/v2.0/token"
            assert data == {
                "client_id": identifier,
                "grant_type": "refresh_token",
                "refresh_token": "synthetic-refresh",
            }
            return httpx.Response(
                200, json={"access_token": "synthetic-new", "expires_in": 3600}, request=httpx.Request("POST", url)
            )

    assert asyncio.run(
        connectors._access_token(account_id, "alice", token_client=Refresh(), require_enabled=False)
    ) == ("microsoft", "synthetic-new")


def test_android_microsoft_cancel_expiry_and_worker_restart(oauth, monkeypatch):
    monkeypatch.setenv("MYAI_RUNTIME", "android")
    monkeypatch.setenv("MYAI_ANDROID_MICROSOFT_CALENDAR_CLIENT_ID", "12345678-1234-4234-a234-123456789abc")
    native = "/api/myai/calendar/native/microsoft"
    headers = {"Cookie": "odysseus_session=alice-session"}
    for action, expected in (("cancel", "provider_error"), ("expire", "invalid_state"), ("restart", "invalid_state")):
        response = oauth.post(native + "/start", headers=headers)
        query = parse_qs(urlsplit(response.json()["authorize"]).query)
        login = connectors._logins[("alice", "microsoft")]
        if action == "expire":
            login.expires = 0
        if action == "restart":
            connectors._logins.clear()
        body = (
            query["redirect_uri"][0]
            + "?"
            + urlencode(
                {
                    "state": query["state"][0],
                    "error": "access_denied",
                    "error_description": "private-provider-text",
                }
            )
        )
        result = oauth.post(native + "/callback", headers=headers, content=body)
        assert result.status_code == 303 and expected in result.headers["location"]
        assert "private-provider-text" not in result.headers["location"]
        assert "invalid_state" in oauth.post(native + "/callback", headers=headers, content=body).headers["location"]


def test_microsoft_account_is_not_saved_after_local_session_revocation(oauth, monkeypatch):
    monkeypatch.setenv("MYAI_RUNTIME", "android")
    monkeypatch.setenv("MYAI_ANDROID_MICROSOFT_CALENDAR_CLIENT_ID", "12345678-1234-4234-a234-123456789abc")
    base = "/api/myai/calendar/native/microsoft"
    headers = {"Cookie": "odysseus_session=alice-session"}
    started = oauth.post(base + "/start", headers=headers)
    query = parse_qs(urlsplit(started.json()["authorize"]).query)
    exchanges = provider_mock(monkeypatch, "microsoft", query)
    oauth.app.state.auth_manager = SimpleNamespace(
        get_username_for_token=lambda token: "alice" if token == "alice-session" and not exchanges else None,
    )
    body = query["redirect_uri"][0] + "?" + urlencode({"state": query["state"][0], "code": "synthetic-code"})
    result = oauth.post(base + "/callback", headers=headers, content=body)
    assert result.status_code == 303 and "invalid_state" in result.headers["location"]
    assert len(exchanges) == 2
    with connectors.SessionLocal() as db:
        assert db.query(CalendarAccount).filter_by(provider="microsoft").count() == 0


def test_android_google_grant_reuses_read_connector_without_a_refresh_token(oauth, monkeypatch):
    monkeypatch.setenv("MYAI_RUNTIME", "android")
    base = "/api/myai/calendar/native/google"
    alice = {"Cookie": "odysseus_session=alice-session"}
    assert oauth.post(base + "/start", headers=alice).status_code == 503
    monkeypatch.setenv("MYAI_ANDROID_GOOGLE_CALENDAR", "1")
    assert oauth.get("/api/myai/calendar/connectors", headers=alice).json()["readiness"]["google"]["configured"]
    started = oauth.post(base + "/start", headers=alice)
    assert started.status_code == 200 and started.headers["cache-control"] == "no-store"
    state = started.json()["request_id"]
    assert len(state) == 43
    calls = provider_mock(monkeypatch, "google", {})
    payload = {"request_id": state, "access_token": "synthetic-access", "scopes": list(connectors.GOOGLE_CALENDAR_READ)}
    wrong_session = {"Cookie": "odysseus_session=alice-other-session"}
    finish = base + "/callback"
    assert "invalid_state" in oauth.post(finish, headers=wrong_session, json=payload).headers["location"]
    assert (
        "invalid_state"
        in oauth.post(finish, headers={"Cookie": "odysseus_session=bob-session"}, json=payload).headers["location"]
    )
    assert not calls
    result = oauth.post(finish, headers=alice, json=payload)
    assert result.status_code == 303 and "calendar_oauth_success=1" in result.headers["location"]
    assert "synthetic-access" not in result.headers["location"]
    assert "invalid_state" in oauth.post(finish, headers=alice, json=payload).headers["location"]
    assert [(call.method, call.url.path) for call in calls] == [("GET", "/oauth2/v2/userinfo")]
    with connectors.SessionLocal() as db:
        account = db.query(CalendarAccount).filter(CalendarAccount.id.startswith("oauth-")).one()
        assert (account.provider, account.owner, account.enabled) == ("google", "alice", False)
        assert not account.oauth_refresh_token
        assert db.query(CalendarEvent).count() == 0
        account_id = account.id

    selection = f"/api/myai/calendar/connectors/{account_id}/selection"
    assert oauth.put(selection, headers=alice, json={"calendar_ids": ["personal"]}).json()["ok"]
    with connectors.SessionLocal() as db:
        db.get(CalendarAccount, account_id).oauth_token_expiry = "1"
        db.commit()
    request_count = len(calls)
    expired = asyncio.run(connectors.sync_account("alice", account_id))
    assert expired == {
        "ok": False,
        "error": "Google-Kalender braucht eine neue Freigabe. Öffne „Google Kalender“ erneut.",
    }
    account_status = oauth.get("/api/myai/calendar/connectors", headers=alice).json()["accounts"][0]
    assert account_status["last_sync_error"] == expired["error"]
    assert len(calls) == request_count

    payload["request_id"] = oauth.post(base + "/start", headers=alice).json()["request_id"]
    renewed = oauth.post(finish, headers=alice, json=payload)
    assert parse_qs(urlsplit(renewed.headers["location"]).query)["calendar_oauth_account"] == [account_id]
    calendars = oauth.get(selection, headers=alice).json()["calendars"]
    assert [calendar["id"] for calendar in calendars if calendar["selected"]] == ["personal"]


def test_android_google_declined_scopes_and_cancel_are_single_use(oauth, monkeypatch):
    monkeypatch.setenv("MYAI_RUNTIME", "android")
    monkeypatch.setenv("MYAI_ANDROID_GOOGLE_CALENDAR", "1")
    base = "/api/myai/calendar/native/google"
    headers = {"Cookie": "odysseus_session=alice-session"}
    calls = provider_mock(monkeypatch, "google", {})
    for result in ({"error": "access_denied"}, {"access_token": "synthetic-access", "scopes": ["openid"]}):
        started = oauth.post(base + "/start", headers=headers)
        body = {"request_id": started.json()["request_id"], **result}
        received = oauth.post(base + "/callback", headers=headers, json=body)
        assert received.status_code == 303 and "provider_error" in received.headers["location"]
        assert "invalid_state" in oauth.post(base + "/callback", headers=headers, json=body).headers["location"]
    assert not calls


@pytest.mark.parametrize("provider", ["google", "microsoft"])
def test_only_selected_calendars_are_read_and_deselection_removes_copies(
    oauth,
    monkeypatch,
    provider,
):
    query = start(oauth, provider)
    calls = provider_mock(monkeypatch, provider, query)
    response = callback(oauth, query)
    account_id = parse_qs(urlsplit(response.headers["location"]).query)["calendar_oauth_account"][0]
    route = f"/api/myai/calendar/connectors/{account_id}"
    path = route + "/selection"
    alice = {"Cookie": "odysseus_session=alice-session"}
    bob = {"Cookie": "odysseus_session=bob-session"}
    assert oauth.get(path, headers=bob).status_code == 404
    assert oauth.put(path, headers=bob, json={"calendar_ids": ["personal"]}).status_code == 404
    assert len(calls) == 2

    catalog = oauth.get(path, headers=alice).json()["calendars"]
    assert catalog == [
        {"id": "personal", "name": "Privat", "selected": False},
        {"id": "work", "name": "Arbeit", "selected": False},
    ]
    assert oauth.put(path, headers=alice, json={"calendar_ids": ["unknown"]}).status_code == 422
    assert oauth.put(path, headers=alice, json={"calendar_ids": ["personal"], "write": True}).status_code == 422
    selected = oauth.put(path, headers=alice, json={"calendar_ids": ["personal"]}).json()
    assert selected["ok"] and selected["imported"] == 1
    with connectors.SessionLocal() as db:
        item = db.query(CalendarEvent).one()
        assert item.summary == "Synthetischer Termin"
        assert item.calendar.read_only and item.calendar.remote_id == "personal"
    assert oauth.get(path, headers=alice).json()["calendars"][0]["selected"] is True
    assert all(call.method == "GET" for call in calls[1:])
    assert sum("/personal/" in call.url.path for call in calls) == 1

    call_count = len(calls)
    assert oauth.put(path, headers=alice, json={"calendar_ids": []}).json()["ok"]
    with connectors.SessionLocal() as db:
        assert db.query(CalendarEvent).count() == 0
        assert not db.get(CalendarAccount, account_id).enabled
    assert oauth.delete(route, headers=bob).status_code == 404
    assert oauth.delete(route, headers=alice).status_code == 200
    assert oauth.get(path, headers=alice).status_code == 404
    assert len(calls) == call_count
