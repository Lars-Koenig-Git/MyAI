# app.py — slim orchestrator
import mimetypes
import os
import sys
import asyncio
import time

# On Windows, asyncio.create_subprocess_exec/shell require the ProactorEventLoop.
# When started via `python -m uvicorn` from a terminal, uvicorn sets this
# automatically. But the VS Code debugger (and other non-uvicorn entrypoints)
# use the default SelectorEventLoop, which raises NotImplementedError on any
# subprocess call. Force ProactorEventLoop here so the right loop is always
# used, regardless of how the process is launched.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())


def register_static_mime_types() -> None:
    """Force stable JS module MIME types across platforms.

    Some native Windows setups inherit stale/incorrect registry mappings for
    ``.js``/``.mjs``, which can make Starlette serve ES modules with a non-JS
    ``Content-Type`` and cause the UI to load but fail on click. Re-register the
    standard MIME types at startup so static assets are served consistently.
    """

    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("application/javascript", ".mjs")


register_static_mime_types()

# Windows: force HuggingFace/fastembed to COPY model files instead of symlinking.
# On a network-share/UNC data dir Windows can't follow HF's symlinks ([WinError
# 1463]), so the ONNX embedding model fails to load. huggingface_hub reads this
# at import time, so set it before anything pulls it in. (Mirrored in
# src/embeddings.py for non-server entrypoints.)
if os.name == "nt":
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from dotenv import load_dotenv

# encoding="utf-8-sig" tolerates a UTF-8 BOM in .env — a common Windows gotcha
# when the file is saved from Notepad. Without this, the first key parses as
# "﻿AUTH_ENABLED" instead of "AUTH_ENABLED", so AUTH_ENABLED=false (etc.)
# is silently ignored and the user is unexpectedly forced to log in (issue #142).
# utf-8-sig reads plain UTF-8 (no BOM) identically, so this is safe everywhere.
# The isolated demo must not discover a founder's parent-directory .env file.
if os.environ.get("MYAI_SYNTHETIC_DEMO") != "1":
    load_dotenv(encoding="utf-8-sig")

import asyncio
import logging
import secrets
from datetime import datetime, timezone
from typing import Dict

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware

# Core imports
from myai.engine.constants import (
    BASE_DIR,
    STATIC_DIR,
    SESSIONS_FILE,
    REQUEST_TIMEOUT,
    OPENAI_API_KEY,
)
from myai.base.middleware import SecurityHeadersMiddleware, is_cors_preflight
from myai.base.auth import AuthManager
from myai.base.exceptions import (
    SessionNotFoundError,
    InvalidFileUploadError,
    LLMServiceError,
    WebSearchError,
)

from myai.engine.app_helpers import abs_join, serve_html_with_nonce
from starlette.responses import RedirectResponse

# ========= LOGGING =========
import logging.handlers
from myai.base import log_brake
from myai.engine.constants import DATA_DIR

_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
# pypdf writes a line per step of a strange PDF, also as errors (tens of thousands in seconds);
# MyAI reports a failed PDF itself, so pypdf's own lines stay out of the log.
logging.getLogger('pypdf').setLevel(logging.CRITICAL)

# Clear existing handlers to avoid duplicates
for _h in list(_root_logger.handlers):
    _root_logger.removeHandler(_h)

_console_h = logging.StreamHandler()
_console_h.setFormatter(_formatter)
log_brake.attach(_console_h)
_root_logger.addHandler(_console_h)

from myai.app import brain_database as _local_brain

if _local_brain.engine_options() is None:
    try:
        _log_dir = os.path.join(DATA_DIR, "logs")
        os.makedirs(_log_dir, exist_ok=True)
        _log_file = os.path.join(_log_dir, "app.log")

        # Odysseus runs a single worker. RotatingFileHandler is process-local.
        _file_h = logging.handlers.RotatingFileHandler(
            _log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        _file_h.setFormatter(_formatter)
        log_brake.attach(_file_h)
        _root_logger.addHandler(_file_h)
    except Exception as e:
        _root_logger.warning(f"Failed to initialize file logging handler (falling back to console-only): {e}")

logger = logging.getLogger(__name__)

# P05: the database opens here, not when a module is imported. The server opened it already after
# unlocking the profile; this call then keeps that connection.
_local_brain.open_database()

# ========= APP =========
# Lifespan is defined below (after all helpers it references are in scope)
# and passed to FastAPI so we can use the modern context-manager lifecycle
# instead of the deprecated @app.on_event("startup"/"shutdown") decorators.
app = FastAPI(
    title="AI Chat Application",
    description="Comprehensive AI chat with memory, research, and multi-modal capabilities",
    version="1.0.0",
)

# ========= CORS =========
CORS_ALLOW_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
allowed_origins = os.getenv("ALLOWED_ORIGINS", "http://localhost,http://127.0.0.1").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=CORS_ALLOW_METHODS,
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "X-API-Key",
        "X-Auth-Token",
        "X-Odysseus-Internal-Token",
        "X-Odysseus-Owner",
        "X-Requested-With",
        "X-TZ-Offset",
    ],
)

# ========= RESPONSE COMPRESSION (gzip) =========
# The frontend's text assets (style.css, index.html, the JS bundles) shipped
# uncompressed on every cold load. gzip cuts CSS/JS/HTML by ~75-85% on the wire
# with no behavioural change. Starlette's GZipMiddleware excludes
# `text/event-stream` by default, so the SSE streams (chat, shell, research,
# model-probe — all served with media_type="text/event-stream") are never
# compressed or buffered; only complete bodies over minimum_size are. The
# security-header middleware composes cleanly on top.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)

# ========= SECURITY HEADERS MIDDLEWARE =========
app.add_middleware(SecurityHeadersMiddleware)


# ========= REQUEST TIMEOUT (FALLBACK FOR HUNG HANDLERS) =========
# If a single request takes longer than REQUEST_HARD_TIMEOUT, abort it and
# return 504 instead of holding the event loop hostage. Whitelisted paths
# (streaming, long-running shell exec, research) are exempt because they
# legitimately stay open. Without this, a single hung subprocess.run or
# missing-timeout httpx call locks up the entire server for everyone.
import asyncio as _asyncio
from starlette.middleware.base import BaseHTTPMiddleware as _BaseHTTPMiddleware
from starlette.responses import JSONResponse as _JSONResponse

REQUEST_HARD_TIMEOUT = float(os.getenv("REQUEST_HARD_TIMEOUT", "45"))
LOCAL_TRANSCRIPTION_TIMEOUT = 120.0
_TIMEOUT_EXEMPT_PREFIXES = (
    "/api/chat",  # streaming
    "/api/research",  # multi-minute jobs
    "/api/model/download",  # tmux setup may run pip installs
    "/api/model/probe",  # SSE; iterates models with up to 8s timeout each
    "/api/model-endpoints",  # /probe sub-route also iterates models
    "/api/upload",  # large files
    "/api/image",  # diffusion proxies (inpaint/harmonize/upscale/etc.) — own 120s httpx timeout
    "/api/memory/audit",  # retains own 120s LLM inactivity timeout
)


class _RequestTimeoutMiddleware(_BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path or ""
        if any(path.startswith(p) for p in _TIMEOUT_EXEMPT_PREFIXES):
            return await call_next(request)
        timeout = REQUEST_HARD_TIMEOUT
        if request.method == "POST" and path == "/api/myai/voice/transcribe":
            timeout = max(timeout, LOCAL_TRANSCRIPTION_TIMEOUT)
        if request.method == "POST" and path == "/api/auth/myai-join":
            timeout = max(timeout, 180.0)  # MyAI U7: the person on the other device confirms first (2 min).
        if request.method == "POST" and path == "/api/myai/assistant/chat":
            # A cold local memory search has a 110 s deadline before streaming.
            timeout = max(timeout, 120.0)
        if request.method == "POST" and (
            path in ("/api/myai/documents/drafts", "/api/myai/mail/compose/polish")
            or (path.startswith("/api/myai/documents/") and path.endswith("/proposals"))
        ):
            timeout = max(timeout, 125.0)  # The writing service enforces its own 120 s deadline.
        try:
            return await _asyncio.wait_for(call_next(request), timeout=timeout)
        except _asyncio.TimeoutError:
            return _JSONResponse(
                {"detail": f"Request exceeded {timeout:.0f}s timeout"},
                status_code=504,
            )


class _SlowRequestLogMiddleware(_BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = getattr(response, "status_code", 0) or 0
            return response
        finally:
            elapsed = time.perf_counter() - start
            try:
                threshold = float(os.getenv("ODYSSEUS_SLOW_REQUEST_LOG_SECONDS", "0.75") or "0.75")
            except Exception:
                threshold = 0.75
            if elapsed >= threshold:
                logging.getLogger("app.slow_request").warning(
                    "slow_request method=%s path=%s status=%s elapsed=%.3fs",
                    request.method,
                    request.url.path,
                    status,
                    elapsed,
                )


app.add_middleware(_RequestTimeoutMiddleware)
app.add_middleware(_SlowRequestLogMiddleware)

# ========= AUTH =========
from myai.api.auth_routes import setup_auth_routes, SESSION_COOKIE

auth_manager = AuthManager()
app.state.auth_manager = auth_manager
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "true").lower() != "false"
LOCALHOST_BYPASS = os.getenv("LOCALHOST_BYPASS", "false").lower() == "true"
if LOCALHOST_BYPASS:
    logger.warning(
        "LOCALHOST_BYPASS is enabled, loopback requests bypass authentication. Do not expose this instance to a network."
    )

if AUTH_ENABLED:
    AUTH_EXEMPT_EXACT = {
        "/api/auth/setup",
        "/api/auth/signup",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/status",
        "/api/auth/policy",
        "/api/auth/features",
        "/api/auth/settings",
        "/api/auth/integrations/presets",
        # MyAI U7: sign in on a new device with the account from another device (first start only).
        "/api/auth/myai-join/search",
        "/api/auth/myai-join/link",  # MyAI U7: the QR code from „Gerät hinzufügen“ names the device
        "/api/auth/myai-join",
        "/api/health",
        "/api/version",
        # The return from a connected service's sign-in page; its one-time state names whose sign-in it is.
        "/api/myai/assistant/mcp/oauth/callback",
        "/login",
    }
    AUTH_EXEMPT_PREFIXES = ["/static"]

    def _is_auth_exempt(path: str) -> bool:
        if path in AUTH_EXEMPT_EXACT:
            return True
        return any(path.startswith(p) for p in AUTH_EXEMPT_PREFIXES)

    # Headers that prove a request was forwarded by a proxy/tunnel (cloudflared,
    # nginx, Caddy, Tailscale Funnel, …). cloudflared connects to the app FROM
    # 127.0.0.1, so without this check every tunneled request would look like
    # loopback and could bypass auth.
    _PROXY_FWD_HEADERS = (
        "cf-connecting-ip",
        "cf-ray",
        "cf-visitor",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-real-ip",
        "forwarded",
    )

    def _is_trusted_loopback(request: Request) -> bool:
        """True ONLY for a DIRECT loopback connection with no proxy/tunnel
        forwarding headers. A bare ``client.host in ('127.0.0.1','::1')`` check is
        unsafe behind a Cloudflare tunnel / reverse proxy: those connect from
        loopback, so a remote visitor would otherwise inherit local trust and
        slip past LOCALHOST_BYPASS or spoof the internal-tool path. Odysseus's own
        in-process agent loopback calls carry none of these headers, so they still
        qualify."""
        host = request.client.host if request.client else None
        if host not in ("127.0.0.1", "::1"):
            return False
        for _h in _PROXY_FWD_HEADERS:
            if request.headers.get(_h):
                return False
        return True

    class AuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            path = request.url.path
            # A genuine CORS preflight (OPTIONS + Access-Control-Request-Method)
            # carries no credentials by design and must reach CORSMiddleware to be
            # answered. AuthMiddleware is the outermost middleware, so gating the
            # preflight on auth 401s it before CORS can respond -- which blocks
            # every cross-origin browser/WebView client before the real request
            # is sent. Let real preflights through (only OPTIONS w/ the ACRM
            # header; never a credentialed request).
            if is_cors_preflight(request.method, request.headers):
                return await call_next(request)
            if _is_auth_exempt(path):
                return await call_next(request)
            # In-process internal-tool token bypass. Used by the agent
            # tool layer when it HTTP-loopbacks to admin-gated routes
            # (no admin cookie available in that context). Restricted to
            # loopback clients + matching token to keep it locked down.
            try:
                from myai.base.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN as _ITT, INTERNAL_TOOL_USER

                _hdr = request.headers.get(INTERNAL_TOOL_HEADER)
                if _hdr and secrets.compare_digest(_hdr, _ITT) and _is_trusted_loopback(request):
                    # Impersonation: when the agent's loopback call sets
                    # X-Odysseus-Owner, attribute the request to that user only
                    # if they exist. Authorization checks remain separate; this
                    # is just owner attribution for notes/calendar/etc.
                    _impersonate = (request.headers.get("X-Odysseus-Owner") or "").strip()
                    _auth_mgr = getattr(request.app.state, "auth_manager", None) or auth_manager
                    if _impersonate and _impersonate in getattr(_auth_mgr, "users", {}):
                        request.state.current_user = _impersonate
                    else:
                        request.state.current_user = INTERNAL_TOOL_USER
                    request.state.api_token = False
                    return await call_next(request)
            except Exception as _e:
                logger.warning("Internal tool auth header check failed", exc_info=_e)
            # Allow DIRECT localhost requests (internal service calls from
            # heartbeats etc.). Tunnel/proxy-forwarded requests are excluded by
            # _is_trusted_loopback so LOCALHOST_BYPASS can't be abused over a
            # Cloudflare tunnel / reverse proxy. Keep LOCALHOST_BYPASS=false for
            # network-exposed deployments regardless.
            if LOCALHOST_BYPASS and _is_trusted_loopback(request):
                return await call_next(request)
            if not auth_manager.is_configured:
                # No users yet — redirect to login for first-time setup
                if not path.startswith("/api/"):
                    return RedirectResponse(url="/login", status_code=302)
                return JSONResponse(status_code=401, content={"error": "Setup required"})

            # --- Cookie-based session auth ---
            token = request.cookies.get(SESSION_COOKIE)
            if not auth_manager.validate_token(token):
                if path.startswith("/api/"):
                    return JSONResponse(status_code=401, content={"error": "Not authenticated"})
                return RedirectResponse(url="/login", status_code=302)

            # Attach current username to request state for downstream routes
            request.state.current_user = auth_manager.get_username_for_token(token)
            request.state.api_token = False
            return await call_next(request)

    app.add_middleware(AuthMiddleware)
    logger.info("Auth middleware enabled (AUTH_ENABLED=true)")
else:
    logger.info("Auth middleware disabled (set AUTH_ENABLED=true to enable)")

# ========= STATIC FILES =========
os.makedirs(STATIC_DIR, exist_ok=True)


class _RevalidatingStatic(StaticFiles):
    """Serve static assets normally, but force the browser to REVALIDATE
    source files (.js/.css/.html) on every load instead of serving a stale
    copy from disk cache. The app ships raw ES modules with no build step or
    versioned URLs, so browsers were caching modules across deploys — a code
    change wouldn't appear without a manual hard-refresh. `no-cache` keeps the
    cached bytes but requires a conditional request; unchanged files still
    return a cheap 304 (ETag/Last-Modified are preserved)."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if path.endswith((".js", ".css", ".html")):
            resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/static", _RevalidatingStatic(directory=STATIC_DIR), name="static")


# ========= GENERATED IMAGES =========
@app.get("/api/generated-image/{filename}")
async def serve_generated_image(filename: str, request: Request):
    """Serve generated images from the data directory."""
    from starlette.concurrency import run_in_threadpool
    from myai.api.gallery.gallery_routes import serve_myai_gallery_image

    return await run_in_threadpool(serve_myai_gallery_image, filename, request)


# ========= IMPORT CONFIG =========

# ========= COMPONENT INITIALIZATION =========
from myai.engine.app_initializer import initialize_managers

components = initialize_managers(BASE_DIR)

session_manager = components["session_manager"]
from myai.engine.assistant_log import set_session_manager as _set_asst_sm

_set_asst_sm(session_manager)
# Set the global session manager singleton (used by myai.base.models.Session.add_message)
from myai.base.models import set_session_manager_instance

set_session_manager_instance(session_manager)
app.state.session_manager = session_manager
memory_manager = components["memory_manager"]
app.state.memory_manager = memory_manager
upload_handler = components["upload_handler"]
app.state.upload_handler = upload_handler
# Ablage: where the person's files lie (their MyAI-Ordner or MyAI's own store).
from myai.library import move as library_move, uploads as library_uploads  # noqa: E402

library_uploads.connect(upload_handler, account=lambda: library_uploads.managing_account(auth_manager))
from myai.tables import store as table_store  # noqa: E402

# 14a: a prepared table that is missing is rebuilt from its original upload.
table_store.use_uploads(upload_handler)
preset_manager = components["preset_manager"]
model_discovery = components["model_discovery"]
skills_manager = components["skills_manager"]


# ========= EXCEPTION HANDLERS =========
@app.exception_handler(SessionNotFoundError)
async def session_not_found_handler(request: Request, exc: SessionNotFoundError):
    return JSONResponse(status_code=404, content={"error": "SESSION_NOT_FOUND", "message": str(exc)})


@app.exception_handler(InvalidFileUploadError)
async def invalid_file_upload_handler(request: Request, exc: InvalidFileUploadError):
    return JSONResponse(status_code=400, content={"error": "INVALID_FILE_UPLOAD", "message": str(exc)})


@app.exception_handler(LLMServiceError)
async def llm_service_error_handler(request: Request, exc: LLMServiceError):
    return JSONResponse(status_code=502, content={"error": "LLM_SERVICE_ERROR", "message": str(exc)})


@app.exception_handler(WebSearchError)
async def web_search_error_handler(request: Request, exc: WebSearchError):
    return JSONResponse(status_code=502, content={"error": "WEB_SEARCH_ERROR", "message": str(exc)})


# ========= INCLUDE ROUTERS =========

# MyAI product shell.  This profile contains capabilities and public UI policy
# only; account state remains owned by the existing scoped feature routes.
from myai.routes import router as myai_router

app.include_router(myai_router)

# Auth
auth_router = setup_auth_routes(auth_manager)
app.include_router(auth_router)


# Uploads
from myai.api.upload_routes import setup_upload_routes

app.include_router(setup_upload_routes(upload_handler))

# Sessions
from myai.api.session_routes import setup_session_routes

session_config = {"REQUEST_TIMEOUT": REQUEST_TIMEOUT, "OPENAI_API_KEY": OPENAI_API_KEY, "SESSIONS_FILE": SESSIONS_FILE}
app.include_router(
    setup_session_routes(
        session_manager,
        session_config,
        upload_handler=upload_handler,
    )
)

# Projects keep their shared instructions/background separate from individual
# chat transcripts while reusing the established session-folder assignment.
from myai.api.project_routes import router as project_router

app.include_router(project_router)

# Memory
from myai.api.memory.memory_routes import setup_memory_routes

memory_router = setup_memory_routes(memory_manager, session_manager)
app.include_router(memory_router)
from myai.api.skills_routes import setup_skills_routes

app.include_router(setup_skills_routes(skills_manager))

# Models
from myai.api.model_routes import setup_model_routes

app.include_router(setup_model_routes(model_discovery))

# Documents (artifacts/canvas)
from myai.api.document_routes import setup_document_routes

document_router = setup_document_routes(session_manager, upload_handler)
app.include_router(document_router)

# Gallery (image library)
from myai.api.gallery.gallery_routes import setup_gallery_routes

app.include_router(setup_gallery_routes())

# Calendar (CalDAV)
from myai.api.calendar_routes import setup_calendar_routes

calendar_router = setup_calendar_routes(upload_handler=upload_handler)
app.include_router(calendar_router)

# User Preferences
from myai.api.prefs_routes import setup_prefs_routes

app.include_router(setup_prefs_routes())


# AI Interaction tools (debates, pipelines, self-managing AI, UI control)
from myai.engine.ai_interaction import (
    set_session_manager as set_ai_session_manager,
    set_memory_manager as set_ai_memory_manager,
)

set_ai_session_manager(session_manager)
set_ai_memory_manager(memory_manager)
logger.info("AI interaction tools initialized (session, memory)")

# Notes (Google Keep-style notes/todos)
from myai.api.note.note_routes import setup_note_routes

app.include_router(setup_note_routes(upload_handler=upload_handler))

# The former MyDL earnings prototype is not part of standalone MyAI.

# ========= ROUTES (kept in app.py) =========


@app.get("/")
async def serve_index(request: Request):
    static_path = abs_join(STATIC_DIR, "index.html")
    if os.path.exists(static_path):
        return serve_html_with_nonce(request, static_path)
    # No static bundle — fall back to a root-level index.html if one is shipped.
    # If neither exists, serve_html_with_nonce logs it and returns a generic 500:
    # a missing index.html is a broken deployment (server fault), not a client
    # "not found". This keeps the app-shell route consistent with the other
    # bundled-template routes instead of mislabelling the fault as a 404.
    return serve_html_with_nonce(request, abs_join(BASE_DIR, "index.html"))


@app.get("/notes")
async def serve_notes(request: Request):
    return await serve_index(request)


@app.get("/calendar")
async def serve_calendar(request: Request):
    return await serve_index(request)


# Per-tool deep-link routes — all serve the same SPA, the JS auto-opens
# the matching modal based on window.location.pathname. Each route also
# gets a unique favicon + page title via inline script in index.html so
# bookmarks render with tool-specific icons.
@app.get("/email")
async def serve_email(request: Request):
    return await serve_index(request)


@app.get("/memory")
async def serve_memory(request: Request):
    return await serve_index(request)


@app.get("/gallery")
async def serve_gallery(request: Request):
    return await serve_index(request)


@app.get("/tasks")
async def serve_tasks(request: Request):
    return await serve_index(request)


@app.get("/library")
async def serve_library(request: Request):
    return await serve_index(request)


@app.get("/backgrounds")
async def serve_backgrounds(request: Request):
    """Sandbox page for prototyping background effects. No auth required."""
    return serve_html_with_nonce(request, abs_join(STATIC_DIR, "backgrounds.html"))


@app.get("/login")
async def serve_login(request: Request):
    if not AUTH_ENABLED:
        return RedirectResponse(url="/", status_code=302)
    return serve_html_with_nonce(request, abs_join(STATIC_DIR, "login.html"))


@app.get("/api/version")
async def get_version():
    from myai.app.configuration import product_version
    from myai.engine.constants import APP_VERSION

    # "version" is the version of the base the code came from; "app" is MyAI's own build number.
    return {"version": APP_VERSION, "app": product_version()}


@app.get("/api/health")
async def health_check() -> Dict[str, str]:
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}


# ========= LIFECYCLE =========


@asynccontextmanager
async def _lifespan(app):
    """Run the local-notes migration before the first request."""
    logger.info("Application starting up...")
    from myai.base.database import SessionLocal
    from myai.legacy_notes import migrate

    with SessionLocal.begin() as db:
        if db.bind.dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        migrate(db)
    try:
        # Ablage: finish or take back a move that a crash interrupted, then file what waits; then look at what
        # the person changed in the MyAI-Ordner meanwhile, and again every few minutes (Teil B).
        library_move.start_up(upload_handler)
        from myai.library import scan as library_scan, store as library_store

        library_store.later(library_scan.scan, upload_handler)
        library_scan.start_periodic(upload_handler)
    except Exception:
        logger.warning("The Ablage could not start", exc_info=True)
    try:
        # 14a: part files of an interrupted table import, tables whose files are gone (deleted project, restore).
        table_store.forget_unreachable()
    except Exception:
        logger.warning("Prepared tables could not be tidied", exc_info=True)
    logger.info("Application startup complete")
    yield
    logger.info("Application shutdown complete")


app.router.lifespan_context = _lifespan


if __name__ == "__main__":
    import uvicorn

    bind_host = os.getenv("APP_BIND", "127.0.0.1")
    bind_port = int(os.getenv("APP_PORT", "7000"))

    uvicorn.run(app, host=bind_host, port=bind_port, log_level="info")
