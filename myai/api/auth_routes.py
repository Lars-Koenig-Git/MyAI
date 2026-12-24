"""Authentication routes — login, logout, signup, status, user management."""

from fastapi import APIRouter, Request, Response, HTTPException
from pydantic import BaseModel
from typing import Optional
import asyncio
import logging
import os

import json
import re
from pathlib import Path

from myai.base.atomic_io import atomic_write_bytes, atomic_write_json, read_file_bytes, read_json_bytes
from myai.base.auth import AuthManager, RESERVED_USERNAMES, SetAdminResult, TOKEN_TTL
from myai.engine.constants import DEEP_RESEARCH_DIR, MEMORY_FILE, PASSWORD_MIN_LENGTH, SKILLS_DIR
from myai.engine.rate_limiter import RateLimiter
from myai.engine.settings_scrub import scrub_settings
from myai.engine.settings import (
    load_settings as _load_settings,
    save_settings as _save_settings,
    load_features as _load_features,
    save_features as _save_features,
    DEFAULT_SETTINGS,
)
from myai.engine.integrations import (
    load_integrations,
    add_integration,
    update_integration,
    delete_integration,
    get_integration,
    mask_integration_secret,
    execute_api_call,
    INTEGRATION_PRESETS,
    migrate_from_settings,
)

logger = logging.getLogger(__name__)


def _forget_coding(owner: str) -> None:
    """A deleted person's project folders and kept changes (never files on disk)."""
    from myai.base.database import SessionLocal
    from myai.coding_routes import forget_owner, init_store

    with SessionLocal.begin() as db:
        init_store(db)
        forget_owner(db, owner)


def _forget_terminal(owner: str) -> None:
    """A deleted person's Terminal: the switch, and terminals still running."""
    from myai.base.database import SessionLocal
    from myai.terminal import end_all
    from myai.terminal_routes import forget_owner, init_store

    with SessionLocal.begin() as db:
        init_store(db)
        forget_owner(db, owner)
    end_all(owner)


def _forget_theme(owner: str) -> None:
    """A deleted person's custom theme settings."""
    from myai.base.database import SessionLocal
    from myai.theme_customizer import forget_owner

    with SessionLocal.begin() as db:
        forget_owner(db, owner)


def _forget_computer_use(owner: str) -> None:
    """A deleted person's Computer Use settings and allowed apps."""
    from myai.base.database import SessionLocal
    from myai.computer_use import forget_owner

    with SessionLocal.begin() as db:
        forget_owner(db, owner)


def _forget_photos(owner: str) -> None:
    """A deleted person's photo index, labels, OCR texts, albums and folder choices."""
    from myai.base.database import (
        PhotoAlbum,
        PhotoAlbumExcluded,
        PhotoColours,
        PhotoFile,
        PhotoFolder,
        PhotoIndexState,
        PhotoLabel,
        PhotoText,
        PhotoVector,
        SessionLocal,
    )

    with SessionLocal.begin() as db:
        for model in (
            PhotoAlbumExcluded,
            PhotoAlbum,
            PhotoText,
            PhotoLabel,
            PhotoVector,
            PhotoColours,
            PhotoFile,
            PhotoFolder,
            PhotoIndexState,
        ):
            db.query(model).filter_by(owner=owner).delete(synchronize_session=False)
        from myai.photos import caption, index, people

        caption.init_store(db)
        caption.forget_owner(db, owner)
        index.init_store(db)  # also the tables of myai.photos.people
        people.forget_owner(db, owner)
        index.forget_face_scans(db, owner)


def _forget_flows(owner: str) -> None:
    """A deleted person's flow automations (drafts and active versions)."""
    from myai.automation_flow_store import forget_owner
    from myai.base.database import SessionLocal

    with SessionLocal.begin() as db:
        forget_owner(db, owner)


def _forget_away(owner: str) -> None:
    """A deleted person's Abwesenheit: the approval, the mails looked at, the senders answered and the limits."""
    from myai.base.database import SessionLocal
    from myai.mail_away import forget_owner

    with SessionLocal.begin() as db:
        forget_owner(db, owner)


def _forget_away_notices(owner: str) -> None:
    """A deleted person's „Auch unterwegs melden“, its channel and the channels of other devices."""
    from myai.away_notices import forget_owner, init_store
    from myai.base.database import SessionLocal

    with SessionLocal.begin() as db:
        init_store(db)
        forget_owner(db, owner)


def _forget_mail_watch(owner: str) -> None:
    """A deleted person's mail watcher and what it found."""
    from myai.base.database import SessionLocal
    from myai.mail_watch import forget_owner

    with SessionLocal.begin() as db:
        forget_owner(db, owner)


def _forget_calendars(owner: str) -> None:
    """A deleted person's calendar accounts (with keys and write approvals) and the calendars copied from them."""
    from myai.calendar_connectors import forget_owner

    forget_owner(owner)


def _rename_skill_files(skills_root: Path, old_username: str, new_username: str) -> None:
    """Rename skill ownership through the same protected-file codec as the manager."""
    from myai.services.memory.skill_format import parse_frontmatter

    if any(c in new_username for c in '\r\n') or ('"' in new_username and "'" in new_username):
        raise ValueError('Username cannot be represented in skill metadata')
    quote = '"' if '"' not in new_username else "'"
    for path in skills_root.rglob('SKILL.md'):
        text = read_file_bytes(path, limit=100 * 1024 * 1024).decode('utf-8')
        frontmatter, _ = parse_frontmatter(text)
        if str(frontmatter.get('owner') or '').strip().lower() != old_username:
            continue
        end = text.find('\n---', 3)
        if end < 0:
            raise ValueError('Invalid skill metadata')
        header, body = text[:end], text[end:]
        header, count = re.subn(r'(?m)^owner\s*:[^\r\n]*$', lambda _: f'owner: {quote}{new_username}{quote}', header)
        if count != 1:
            raise ValueError('Invalid skill owner metadata')
        atomic_write_bytes(path, (header + body).encode('utf-8'))
    usage_path = skills_root / '_usage.json'
    if usage_path.is_file():
        usage = json.loads(read_file_bytes(usage_path, limit=100 * 1024 * 1024))
        if isinstance(usage, dict):
            new_usage = {}
            changed = False
            for key, value in usage.items():
                owner_part, sep, skill_part = key.partition('::')
                if sep and owner_part.lower() == old_username:
                    key = new_username + '::' + skill_part
                    changed = True
                new_usage[key] = value
            if changed:
                atomic_write_json(usage_path, new_usage)


class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = True
    totp_code: Optional[str] = None
    startup_ticket: Optional[str] = None


class SetupRequest(BaseModel):
    username: str
    password: str


class SignupRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateUserRequest(BaseModel):
    username: str
    password: str
    is_admin: bool = False


class DeleteUserRequest(BaseModel):
    username: str


class RenameUserRequest(BaseModel):
    username: str


class SetAdminRequest(BaseModel):
    is_admin: bool


class SetOpenRegistrationRequest(BaseModel):
    enabled: bool


SESSION_COOKIE = "odysseus_session"


def setup_auth_routes(auth_manager: AuthManager) -> APIRouter:
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    def _forget_extensions(request, owner, *, renamed=False, new_owner=None):
        """Add-on permissions end with the account name; a deleted account takes its add-on data along."""
        packages = getattr(request.app.state, 'packages', None)
        if packages is not None:
            if renamed:
                packages.extensions.forget_grants(owner, new_owner)
            else:
                packages.extensions.forget_owner(owner)
        else:
            from myai.app.packages import data as package_data
            from myai.app.packages.extensions import _clear_protocol
            from myai.base.database import SessionLocal

            with SessionLocal.begin() as db:
                if renamed:
                    package_data.withdraw(db, owner=owner)
                else:
                    package_data.forget_owner(db, owner)
            if not renamed:
                _clear_protocol(owner)

    def _remembered(request: Request) -> bool:
        """„Auf diesem PC angemeldet bleiben“ (set by the desktop server): the next start asks for no password."""
        remembered = getattr(request.app.state, "signin_remembered", None)
        return remembered is not None and remembered()

    async def _forget(request: Request) -> bool:
        forget = getattr(request.app.state, "forget_signin", None)
        return forget is None or await asyncio.to_thread(forget)

    _login_limiter = RateLimiter(max_requests=15, window_seconds=60)
    _signup_limiter = RateLimiter(max_requests=3, window_seconds=300)
    _setup_limiter = RateLimiter(max_requests=3, window_seconds=300)

    def _get_current_user(request: Request) -> Optional[str]:
        token = request.cookies.get(SESSION_COOKIE)
        return auth_manager.get_username_for_token(token)

    @router.post("/setup")
    async def first_run_setup(body: SetupRequest, request: Request):
        """Create initial admin account. Only works if no accounts exist."""
        if not _setup_limiter.check(request.client.host):
            raise HTTPException(429, "Too many requests — try again later")
        if auth_manager.is_configured:
            raise HTTPException(400, "Already configured")
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if len(body.username.strip()) < 1:
            raise HTTPException(400, "Username is required")
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        ok = await asyncio.to_thread(auth_manager.setup, body.username, body.password)
        if not ok:
            raise HTTPException(500, "Setup failed")
        return {"ok": True, "message": "Admin account created"}

    @router.post("/signup")
    async def signup(body: SignupRequest, request: Request):
        """Create a new user account. Only works if signup is enabled by admin."""
        if not _signup_limiter.check(request.client.host):
            raise HTTPException(429, "Too many requests — try again later")
        if not auth_manager.is_configured:
            raise HTTPException(400, "Run setup first")
        if not auth_manager.signup_enabled:
            raise HTTPException(403, "Registration is disabled. Ask an admin for an account.")
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if len(body.username.strip()) < 1:
            raise HTTPException(400, "Username is required")
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        ok = await asyncio.to_thread(auth_manager.create_user, body.username, body.password, is_admin=False)
        if not ok:
            raise HTTPException(409, "Username already taken")
        return {"ok": True, "message": "Account created"}

    @router.post("/login")
    async def login(body: LoginRequest, request: Request, response: Response):
        if not _login_limiter.check(request.client.host):
            raise HTTPException(429, "Too many requests — try again later")
        if body.startup_ticket is not None:
            redeem = getattr(request.app.state, 'redeem_profile_signin', None)
            origin = f'http://127.0.0.1:{os.environ.get("APP_PORT", "")}'
            if (
                redeem is None
                or request.headers.get('origin') != origin
                or not re.fullmatch(r'[A-Za-z0-9_-]{43}', body.startup_ticket)
            ):
                raise HTTPException(401, "Die Startanmeldung ist nicht verfügbar.")
            session = await asyncio.to_thread(redeem, body.startup_ticket)
            if session is None:
                raise HTTPException(401, "Die Startanmeldung ist nicht mehr verfügbar.")
            username, token = session
        else:
            username = body.username.strip().lower()
            if not username:
                raise HTTPException(400, "Enter your username")
            if not body.password:
                raise HTTPException(400, "Enter your password")
            if not await asyncio.to_thread(auth_manager.verify_password, username, body.password):
                # Keep the same response for an unknown account and a wrong password.
                raise HTTPException(401, "The username or password is incorrect")
            if auth_manager.totp_enabled(username):
                if not body.totp_code:
                    return {"ok": False, "requires_totp": True, "username": username}
                if not auth_manager.totp_verify(username, body.totp_code):
                    raise HTTPException(401, "The verification code is incorrect or expired")
            token = await asyncio.to_thread(auth_manager.create_session_trusted, username)
        if not token:
            raise HTTPException(401, "This account is no longer available")
        cookie_kwargs = dict(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="lax",
            secure=os.getenv("SECURE_COOKIES", "false").lower() == "true",
            path="/",
        )
        if body.remember:
            cookie_kwargs["max_age"] = TOKEN_TTL
        response.set_cookie(**cookie_kwargs)
        return {"ok": True, "username": username}

    @router.post("/logout")
    async def logout(request: Request, response: Response):
        token = request.cookies.get(SESSION_COOKIE)
        forgotten = True
        if token:
            if auth_manager.validate_token(token):
                forgotten = await _forget(request)
            auth_manager.revoke_token(token)
        response.delete_cookie(SESSION_COOKIE, path="/")
        if not forgotten:
            return {
                "ok": True,
                "notice": "Du bist abgemeldet. MyAI konnte aber dein gemerktes Passwort auf diesem PC nicht löschen: "
                "Beim nächsten Start öffnet sich MyAI noch ohne Passwort. Melde dich an und dann noch einmal ab.",
            }
        return {"ok": True}

    @router.delete("/stay-signed-in")
    async def stop_staying_signed_in(request: Request):
        if not _get_current_user(request):
            raise HTTPException(401, "Not authenticated")
        if not await _forget(request):
            raise HTTPException(500, "MyAI konnte dein gemerktes Passwort nicht löschen. Versuch es noch einmal.")
        return {"ok": True}

    @router.get("/status")
    async def auth_status(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        result = auth_manager.status(token)
        result["signup_enabled"] = auth_manager.signup_enabled
        result["stay_signed_in"] = result["authenticated"] and _remembered(request)
        # Include the caller's effective privileges so the frontend can
        # hide / dim UI controls the user isn't allowed to use. Admins get
        # ADMIN_PRIVILEGES (everything on), regular users get their stored
        # set merged with DEFAULT_PRIVILEGES.
        try:
            u = result.get("username")
            if u:
                result["privileges"] = auth_manager.get_privileges(u)
        except Exception:
            pass
        return result

    @router.get("/policy")
    async def auth_policy():
        """Return public auth policy constants for the frontend."""
        return auth_manager.policy()

    @router.post("/change-password")
    async def change_password(body: ChangePasswordRequest, request: Request):
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if len(body.new_password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        current_token = request.cookies.get(SESSION_COOKIE)
        ok = await asyncio.to_thread(auth_manager.change_password, user, body.current_password, body.new_password)
        if not ok:
            raise HTTPException(400, "Current password is incorrect")
        forgotten = await _forget(request)
        await asyncio.to_thread(auth_manager.revoke_user_sessions, user, current_token)
        if not forgotten:
            return {
                "ok": True,
                "notice": "Passwort geändert. Dein altes Passwort ist auf diesem PC noch gemerkt, "
                "weil MyAI es nicht löschen konnte. Es öffnet MyAI nicht mehr.",
            }
        return {"ok": True}

    # ------------------------------------------------------------------
    # Two-factor authentication
    # ------------------------------------------------------------------

    @router.post("/2fa/setup")
    async def totp_setup(request: Request):
        """Generate a TOTP secret and return the QR code URI."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if auth_manager.totp_enabled(user):
            raise HTTPException(400, "2FA is already enabled")
        secret = auth_manager.totp_generate_secret(user)
        if not secret:
            raise HTTPException(500, "Failed to generate secret")
        uri = auth_manager.totp_get_provisioning_uri(user, secret)
        # Generate QR code as base64 PNG
        import qrcode
        import io
        import base64

        qr = qrcode.make(uri, box_size=6, border=2)
        buf = io.BytesIO()
        qr.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {"secret": secret, "uri": uri, "qr_code": f"data:image/png;base64,{qr_b64}"}

    class TotpVerifyRequest(BaseModel):
        code: str

    @router.post("/2fa/confirm")
    async def totp_confirm(body: TotpVerifyRequest, request: Request):
        """Verify a TOTP code to confirm 2FA setup. Returns backup codes."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if not auth_manager.totp_confirm_enable(user, body.code):
            raise HTTPException(400, "Invalid code — try again")
        backup = auth_manager.users.get(user, {}).get("totp_backup_codes", [])
        return {"ok": True, "backup_codes": backup}

    class TotpDisableRequest(BaseModel):
        password: str

    @router.post("/2fa/disable")
    async def totp_disable(body: TotpDisableRequest, request: Request):
        """Disable 2FA. Requires password confirmation."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if not auth_manager.totp_disable(user, body.password):
            raise HTTPException(400, "Invalid password")
        return {"ok": True}

    @router.get("/2fa/status")
    async def totp_status(request: Request):
        """Check if 2FA is enabled for the current user."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        return {"enabled": auth_manager.totp_enabled(user)}

    # Admin-only routes
    @router.get("/users")
    async def list_users(request: Request):
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        return {"users": auth_manager.list_users()}

    @router.post("/users")
    async def admin_create_user(body: CreateUserRequest, request: Request):
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if len(body.username.strip()) < 1:
            raise HTTPException(400, "Username is required")
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        ok = auth_manager.create_user(body.username, body.password, body.is_admin)
        if not ok:
            raise HTTPException(409, "Username already taken")
        return {"ok": True}

    @router.put("/users/{username}/privileges")
    async def update_user_privileges(username: str, request: Request):
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        ok = auth_manager.set_privileges(username, body)
        if not ok:
            raise HTTPException(404, "User not found or is admin")
        privileges = auth_manager.get_privileges(username)
        if privileges.get("can_use_bash") is not True:
            from myai.terminal import end_all

            await asyncio.to_thread(end_all, (username or "").strip().lower())
        return {"ok": True, "privileges": privileges}

    @router.put("/users/{username}/rename")
    async def rename_user(username: str, body: RenameUserRequest, request: Request):
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        old_username = (username or "").strip().lower()
        new_username = (body.username or "").strip().lower()
        if not new_username:
            raise HTTPException(400, "Username required")
        if old_username == new_username:
            # Only the spelling changes („lena“ → „Lena“): the shown name, not the sign-in name (O1, ST1).
            shown = (body.username or "").strip()
            if shown != auth_manager.display_name(old_username) and not auth_manager.set_display_name(
                old_username, shown, user
            ):
                raise HTTPException(400, "Cannot rename user")
            return {"ok": True, "username": new_username, "renamed_self": old_username == user}
        if old_username not in auth_manager.users:
            raise HTTPException(404, "User not found")
        if new_username in auth_manager.users:
            raise HTTPException(409, "Username already taken")

        # Gate on auth first. Every mutation below is contingent on this
        # succeeding — doing it last meant a rejected rename (e.g. reserved
        # username) left file-backed owner fields already rewritten with no
        # way to roll them back.
        # The typed spelling goes along; the auth layer keeps it as the shown name (O1, ST1).
        previous_shown = auth_manager.display_name(old_username)
        ok = auth_manager.rename_user(old_username, (body.username or "").strip(), user)
        if not ok:
            raise HTTPException(400, "Cannot rename user")

        def _rollback_auth_rename() -> bool:
            # On self-rename the admin session has already moved to the new
            # username, so the rollback must authenticate as the new user.
            rollback_user = new_username if user == old_username else user
            try:
                # The old spelling comes back with the old name (O1, ST1).
                return bool(auth_manager.rename_user(new_username, previous_shown, rollback_user))
            except Exception as rollback_err:
                logger.error(
                    "Failed to roll back auth rename %s -> %s after owner migration failure: %s",
                    new_username,
                    old_username,
                    rollback_err,
                )
                return False

        # Usernames are ownership keys for user data. Rename the common
        # owner-scoped DB rows so the account keeps access to its sessions,
        # docs, email accounts, tasks, etc.
        try:
            from sqlalchemy import func
            from myai.base.database import Base, SessionLocal

            # A freed sign-in name must not carry a permission to a future account. The add-on data
            # moves with the other owner rows.
            _forget_extensions(request, old_username, renamed=True, new_owner=new_username)
            db = SessionLocal()
            try:
                for mapper in Base.registry.mappers:
                    model = mapper.class_
                    if not hasattr(model, "owner"):
                        continue
                    (
                        db.query(model)
                        .filter(func.lower(model.owner) == old_username)
                        .update({"owner": new_username}, synchronize_session=False)
                    )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
            # A running Terminal ends: a later account of the old name would see it.
            from myai.terminal import end_all

            await asyncio.to_thread(end_all, old_username)
        except Exception as e:
            logger.error("Failed to rename owner references %s -> %s: %s", old_username, new_username, e)
            if not _rollback_auth_rename():
                logger.error(
                    "Auth rename %s -> %s could not be rolled back after owner migration failure",
                    old_username,
                    new_username,
                )
            raise HTTPException(500, "Failed to rename user data")

        # Per-user prefs are JSON-backed, not SQL-backed.
        try:
            from myai.api.prefs_routes import _load as _load_prefs, _prefs_lock, _save as _save_prefs

            with _prefs_lock:
                prefs = _load_prefs()
                users = prefs.get("_users") if isinstance(prefs, dict) else None
                if isinstance(users, dict):
                    prefs_key = next(
                        (k for k in users if str(k).strip().lower() == old_username),
                        None,
                    )
                    new_taken = any(str(k).strip().lower() == new_username for k in users)
                    if prefs_key is not None and not new_taken:
                        users[new_username] = users.pop(prefs_key)
                        _save_prefs(prefs)
        except Exception as e:
            logger.warning("Failed to rename user prefs %s -> %s: %s", old_username, new_username, e)

        # MyAI: „Alle anhalten“ goes with the name (its wish moved with the prefs above).
        try:
            from myai.automation_pause import renamed as pause_renamed

            await asyncio.to_thread(pause_renamed, old_username, new_username)
        except Exception as e:
            logger.warning("Failed to rename „Alle anhalten“ %s -> %s: %s", old_username, new_username, e)

        # deep_research: each completed report is a standalone JSON file with
        # an `owner` field; a stale owner makes every report invisible to the renamed user.
        try:
            dr_dir = Path(DEEP_RESEARCH_DIR)
            if dr_dir.is_dir():
                for p in dr_dir.glob("*.json"):
                    try:
                        d = json.loads(p.read_text(encoding="utf-8"))
                        if str(d.get("owner", "")).strip().lower() == old_username:
                            d["owner"] = new_username
                            atomic_write_json(str(p), d)
                    except Exception as err:
                        logger.warning("Failed to update research owner in %s: %s", p.name, err)
        except Exception as e:
            logger.warning("Failed to rename research owner references %s -> %s: %s", old_username, new_username, e)

        # memory.json: a flat JSON array where each entry carries an `owner`
        # field. memory_manager.load(owner=user) filters on it, so stale
        # entries disappear from the memory panel.
        try:
            if os.path.isfile(MEMORY_FILE):
                entries = json.loads(read_json_bytes(MEMORY_FILE))
                if isinstance(entries, list):
                    changed = False
                    for entry in entries:
                        if isinstance(entry, dict) and str(entry.get("owner", "")).strip().lower() == old_username:
                            entry["owner"] = new_username
                            changed = True
                    if changed:
                        atomic_write_json(MEMORY_FILE, entries)
        except Exception as e:
            logger.warning("Failed to rename memory.json owner references %s -> %s: %s", old_username, new_username, e)

        # uploads.json: upload rows use owner metadata for access checks and
        # owner-prefixed index keys for dedupe. Rename both so attachments keep
        # resolving after the account username changes.
        try:
            upload_handler = getattr(request.app.state, "upload_handler", None)
            rename_owner = getattr(upload_handler, "rename_owner", None)
            if callable(rename_owner):
                rename_owner(old_username, new_username)
        except Exception as e:
            logger.warning("Failed to rename upload owner references %s -> %s: %s", old_username, new_username, e)

        # skills: SKILL.md frontmatter carries owner: <username>; the usage
        # sidecar (_usage.json) keys entries as owner::skill-name. Both must
        # be updated or the renamed user's Skills panel goes empty.
        try:
            skills_root = Path(SKILLS_DIR)
            if skills_root.is_dir():
                _rename_skill_files(skills_root, old_username, new_username)
        except Exception as e:
            logger.warning("Failed to rename skills owner references %s -> %s: %s", old_username, new_username, e)

        # The in-memory session cache (session_manager.sessions) stores each
        # session's owner at load time. Without this patch the renamed user's
        # sessions are invisible on the next /api/sessions call because
        # get_sessions_for_user does an exact `s.owner == username` comparison
        # against stale in-memory values.
        sm = getattr(request.app.state, "session_manager", None)
        if sm is not None:
            for sess in list(getattr(sm, "sessions", {}).values()):
                if str(getattr(sess, "owner", None) or "").strip().lower() == old_username:
                    sess.owner = new_username

        # The owner-rename loop above updated ApiToken.owner in the DB, but the
        # bearer-token cache still maps each token to the OLD owner. Without
        # refreshing it, the renamed user's API tokens resolve to the old (now
        # non-existent) owner and stop reaching their data until the cache next
        # goes dirty. Invalidate it now, like the token CRUD routes do.
        invalidator = getattr(request.app.state, "invalidate_token_cache", None)
        if callable(invalidator):
            invalidator()
        return {"ok": True, "username": new_username, "renamed_self": old_username == user}

    @router.put("/users/{username}/admin")
    async def set_user_admin(username: str, body: SetAdminRequest, request: Request):
        """Promote/demote a user to/from admin. Admin only.

        The last remaining admin can't be demoted (no lockout). Self-demotion
        is allowed while another admin exists; the `self` flag tells the UI to
        reload the acting user into the normal-user view.
        """
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        result = auth_manager.set_admin(username, body.is_admin, user)
        if result is SetAdminResult.USER_NOT_FOUND:
            raise HTTPException(404, "User not found")
        if result is SetAdminResult.NOT_AUTHORIZED:
            raise HTTPException(403, "Admin only")
        if result is SetAdminResult.LAST_ADMIN:
            raise HTTPException(400, "Cannot demote the last admin")
        target = (username or "").strip().lower()
        return {
            "ok": True,
            "is_admin": body.is_admin,
            "self": target == (user or "").strip().lower(),
        }

    @router.post("/signup-toggle", deprecated=True)
    async def toggle_signup(request: Request):
        """
        Toggle open registration on/off. Admin only.

        DEPRECATED: This endpoint uses toggle semantics which can lead to unsafe state changes.
        Use PUT /open-signup instead.

        This endpoint is kept for backward compatibility and may be removed in future versions.
        """
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        auth_manager.signup_enabled = not auth_manager.signup_enabled
        return {"ok": True, "signup_enabled": auth_manager.signup_enabled}

    @router.put("/open-signup")
    async def set_signup_enabled(body: SetOpenRegistrationRequest, request: Request):
        """Set open signup enabled state. Admin only."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        auth_manager.signup_enabled = body.enabled
        return {"ok": True, "signup_enabled": auth_manager.signup_enabled}

    @router.delete("/users")
    async def admin_delete_user(body: DeleteUserRequest, request: Request):
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")

        def _invalidate_api_token_cache():
            try:
                invalidator = getattr(request.app.state, "invalidate_token_cache", None)
                if invalidator:
                    invalidator()
            except Exception:
                pass

        # MyAI: a freed name must never carry an add-on permission to a later account of the same name, so
        # the permissions go first; when that fails, nothing is deleted.
        await asyncio.to_thread(_forget_extensions, request, body.username.strip().lower(), renamed=True)
        try:
            ok = auth_manager.delete_user(body.username, user)
        except Exception:
            # delete_user can touch ApiToken rows before a later auth-store write
            # fails. Dirty the bearer cache anyway so a partial token purge does
            # not leave already-cached tokens authenticating until restart.
            _invalidate_api_token_cache()
            raise
        if not ok:
            raise HTTPException(400, "Cannot delete user")
        # MyAI: their add-on permissions and add-on data go with them.
        try:
            await asyncio.to_thread(_forget_extensions, request, body.username.strip().lower())
        except Exception:
            logger.warning("Paketdaten des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: what their jobs saved to go on goes with them.
        try:
            from myai import agent_work

            await asyncio.to_thread(agent_work.forget_owner, body.username.strip().lower())
        except Exception:
            logger.warning("Aufträge des gelöschten Benutzers konnten nicht bereinigt werden", exc_info=True)
        # MyAI: the person's usage counts and price list go with them.
        try:
            from myai.usage_costs import forget_owner

            await asyncio.to_thread(forget_owner, body.username.strip().lower())
        except Exception:
            logger.warning("Verbrauchszahlen des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: their monthly limits and spending of paid data services go with them.
        try:
            from myai.data_budget import forget_owner as forget_budget

            await asyncio.to_thread(forget_budget, body.username.strip().lower())
        except Exception:
            logger.warning("Datenbudget des gelöschten Benutzers konnte nicht entfernt werden", exc_info=True)
        # MyAI: the tables they opened and their prepared files.
        try:
            from myai.tables.store import forget_owner as forget_tables

            await asyncio.to_thread(forget_tables, body.username.strip().lower())
        except Exception:
            logger.warning("Tabellen des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: their reminder switch and what was shown to them, too.
        try:
            from myai.reminders import forget_owner as forget_reminders

            await asyncio.to_thread(forget_reminders, body.username.strip().lower())
        except Exception:
            logger.warning("Erinnerungsdaten des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: „Alle anhalten“ of that person goes as well.
        try:
            from myai.automation_pause import forget_owner as forget_pause

            await asyncio.to_thread(forget_pause, body.username.strip().lower())
        except Exception:
            logger.warning("„Alle anhalten“ des gelöschten Benutzers konnte nicht entfernt werden", exc_info=True)
        # MyAI: their signal channel to the phone.
        try:
            await asyncio.to_thread(_forget_away_notices, body.username.strip().lower())
        except Exception:
            logger.warning("Handy-Signal des gelöschten Benutzers konnte nicht entfernt werden", exc_info=True)
        # MyAI: their mail watcher and what it found.
        try:
            await asyncio.to_thread(_forget_mail_watch, body.username.strip().lower())
        except Exception:
            logger.warning("Aufpasser-Daten des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: their automations with every run, so that a new account of the same name inherits none.
        try:
            from myai.schedules import forget_owner as forget_automations

            await asyncio.to_thread(forget_automations, body.username.strip().lower())
        except Exception:
            logger.warning("Automationen des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: and their Abwesenheit, whom it answered and its limits.
        try:
            await asyncio.to_thread(_forget_away, body.username.strip().lower())
        except Exception:
            logger.warning("Abwesenheit des gelöschten Benutzers konnte nicht entfernt werden", exc_info=True)
        # MyAI: and their step-based flow automations.
        try:
            await asyncio.to_thread(_forget_flows, body.username.strip().lower())
        except Exception:
            logger.warning("Abläufe des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: and their photo index, labels, OCR texts and albums (never touches files on disk).
        try:
            await asyncio.to_thread(_forget_photos, body.username.strip().lower())
        except Exception:
            logger.warning("Fotodaten des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: and their Computer Use opt-in and app grants.
        try:
            await asyncio.to_thread(_forget_computer_use, body.username.strip().lower())
        except Exception:
            logger.warning(
                "Computer-Bedienen-Einstellungen des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True
            )
        # MyAI: and their Terminal.
        try:
            await asyncio.to_thread(_forget_terminal, body.username.strip().lower())
        except Exception:
            logger.warning("Terminal des gelöschten Benutzers konnte nicht beendet werden", exc_info=True)
        # MyAI: and their custom theme settings.
        try:
            await asyncio.to_thread(_forget_theme, body.username.strip().lower())
        except Exception:
            logger.warning(
                "Darstellungs-Einstellungen des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True
            )
        # MyAI: and their registered project folders and kept changes (never files on disk).
        try:
            await asyncio.to_thread(_forget_coding, body.username.strip().lower())
        except Exception:
            logger.warning("Projektordner des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # MyAI: and their calendar accounts with the copied calendars and appointments (Google, Microsoft, CalDAV,
        # calendar address); a later account of the same name must not inherit them.
        try:
            await asyncio.to_thread(_forget_calendars, body.username.strip().lower())
        except Exception:
            logger.warning("Kalenderkonten des gelöschten Benutzers konnten nicht entfernt werden", exc_info=True)
        # delete_user removes the user's ApiToken rows, but the bearer-auth
        # middleware serves from an in-memory prefix->token cache that only
        # rebuilds when flagged dirty. Without this, a deleted user's already
        # cached token keeps authenticating until some other token op or a
        # restart clears the cache. Mirror what the token routes do.
        _invalidate_api_token_cache()
        return {"ok": True}

    # ---- Feature visibility (admin-managed) ----

    @router.get("/features")
    async def get_features():
        """Public: returns which UI features are enabled."""
        return _load_features()

    @router.post("/features")
    async def set_features(request: Request):
        """Admin only: update feature toggles."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        current = _load_features()
        for key in current:
            if key in body and isinstance(body[key], bool):
                current[key] = body[key]
        _save_features(current)
        return current

    # ---- App settings (admin-managed) ----

    @router.get("/settings")
    async def get_settings(request: Request):
        """Returns app settings. Admins get the full set; non-admins get
        a scrubbed copy with secret keys blanked. The frontend uses this
        for keybinds + TTS prefs, so it stays callable without admin."""
        user = _get_current_user(request)
        settings = _load_settings()
        if user and auth_manager.is_admin(user):
            return settings
        return scrub_settings(settings)

    @router.post("/settings")
    async def set_settings(request: Request):
        """Admin only: update app settings."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        current = _load_settings()
        # Per-key validation for numeric settings: coerce to int and clamp to a
        # sane range so a bad value can't disable the agent or let it run away.
        _INT_RANGES = {
            "agent_max_rounds": (1, 200),
            "agent_max_tool_calls": (0, 1000),  # 0 = unlimited
        }
        for key in DEFAULT_SETTINGS:
            if key not in body:
                continue
            val = body[key]
            if key in _INT_RANGES:
                lo, hi = _INT_RANGES[key]
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{key} must be an integer")
                val = max(lo, min(val, hi))
            if key == "voice_send_keyword":
                if not isinstance(val, str) or not val.strip():
                    raise HTTPException(400, "voice_send_keyword must be a non-empty string")
                val = val.strip()
                if len(val) > 40:
                    raise HTTPException(400, "voice_send_keyword must be at most 40 characters")
            current[key] = val
        _save_settings(current)
        return current

    # ---- Integrations CRUD ----

    # Run migration on startup
    migrate_from_settings()

    @router.get("/integrations")
    async def list_integrations_route(request: Request):
        """List all integrations (admin only, keys masked)."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        items = load_integrations()
        # Mask API keys for frontend display
        safe = [mask_integration_secret(item) for item in items]
        return {"integrations": safe}

    @router.get("/integrations/presets")
    async def list_presets():
        """List available integration presets."""
        return {
            "presets": {k: {kk: vv for kk, vv in v.items() if kk != "api_key"} for k, v in INTEGRATION_PRESETS.items()}
        }

    @router.post("/integrations")
    async def create_integration(request: Request):
        """Create a new integration (admin only)."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        item = add_integration(body)
        return {"ok": True, "integration": mask_integration_secret(item)}

    @router.put("/integrations/{integration_id}")
    async def update_integration_route(integration_id: str, request: Request):
        """Update an existing integration (admin only)."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        item = update_integration(integration_id, body)
        if not item:
            raise HTTPException(404, "Integration not found")
        return {"ok": True, "integration": mask_integration_secret(item)}

    @router.delete("/integrations/{integration_id}")
    async def delete_integration_route(integration_id: str, request: Request):
        """Delete an integration (admin only)."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        ok = delete_integration(integration_id)
        if not ok:
            raise HTTPException(404, "Integration not found")
        return {"ok": True}

    @router.post("/integrations/{integration_id}/test")
    async def test_integration_route(integration_id: str, request: Request):
        """Test connectivity to an integration (admin only)."""
        user = _get_current_user(request)
        if not user or not auth_manager.is_admin(user):
            raise HTTPException(403, "Admin only")
        integ = get_integration(integration_id)
        if not integ:
            raise HTTPException(404, "Integration not found")
        preset = (integ.get("preset") or integ.get("name", "")).lower()

        # ntfy is special: a GET / proves the server is reachable but
        # publishes nothing, so the user has no way to know whether
        # subscribers will actually receive notifications. Instead, do
        # the real thing — POST a one-line "connectivity test" message
        # to the topic the Reminders panel is configured to use. If the
        # subscriber app is wired up correctly, this is what the green
        # checkmark + a phone ping confirms together.
        if preset == "ntfy":
            import httpx
            from urllib.parse import urlparse

            # Strip any path/query the user accidentally pasted in the
            # base URL (e.g. `http://host:8091/odysseus`) — otherwise
            # the topic gets appended after the path and we publish to
            # `/odysseus/odysseus` (which ntfy 404s on). ntfy itself
            # only ever serves from the root.
            raw_base = (integ.get("base_url") or "").strip()
            parsed = urlparse(raw_base)
            base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else raw_base.rstrip("/")
            settings = _load_settings()
            topic = (settings.get("reminder_ntfy_topic") or "reminders").strip() or "reminders"
            full_url = f"{base}/{topic}"
            api_key = integ.get("api_key", "")
            auth_type = (integ.get("auth_type") or "none").lower()
            headers = {
                "Title": "Odysseus connectivity test",
                "Tags": "white_check_mark",
                "Priority": "default",
            }
            if api_key:
                if auth_type == "bearer":
                    headers["Authorization"] = f"Bearer {api_key}"
                elif auth_type == "header":
                    headers[integ.get("auth_header") or "Authorization"] = api_key
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.post(
                        full_url,
                        content="Connectivity test from Odysseus. If you see this on your phone, ntfy is wired up correctly.",
                        headers=headers,
                    )
                if r.is_success:
                    # Tell the user EXACTLY where it went and what to
                    # subscribe to on their phone, so they can match
                    # without guesswork. The doubled-topic / wrong-host
                    # mistakes are easier to spot when the actual URL
                    # is right there in the success line.
                    return {
                        "ok": True,
                        "message": (
                            f"Sent to {full_url} — on your ntfy app, "
                            f"subscribe to topic \"{topic}\" with server "
                            f"\"{base}\" (or paste the full URL: {full_url})."
                        ),
                    }
                return {"ok": False, "message": f"ntfy returned HTTP {r.status_code} from {full_url}: {r.text[:200]}"}
            except Exception as e:
                hint = ""
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    hint = " If this is Docker Compose ntfy, set NTFY_BIND to that host/Tailscale IP and NTFY_BASE_URL to the same server URL in .env, then recreate ntfy."
                return {"ok": False, "message": f"ntfy publish to {full_url} failed: {e}.{hint}"[:500]}

        if preset == "discord_webhook":
            import httpx

            webhook_url = (integ.get("base_url") or "").strip()
            if not webhook_url:
                return {
                    "ok": False,
                    "message": "No webhook URL set — paste the full Discord webhook URL into the Base URL field.",
                }
            payload = {
                "embeds": [
                    {
                        "title": "Odysseus connectivity test",
                        "description": "If you see this, your Discord Webhook integration is wired up correctly.",
                        "color": 5793266,
                    }
                ]
            }
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.post(webhook_url, json=payload)
                if r.is_success:
                    return {
                        "ok": True,
                        "message": "Test embed sent — check your Discord channel to confirm it arrived.",
                    }
                return {"ok": False, "message": f"Discord returned HTTP {r.status_code}: {r.text[:200]}"}
            except Exception as e:
                return {"ok": False, "message": f"Request failed: {e}"[:400]}

        # All other presets: GET against a known health endpoint.
        # Fall back to detecting from name if preset is missing.
        health_paths = {
            "miniflux": "/v1/me",
            "gitea": "/api/v1/version",
            "linkding": "/api/tags/",
            "homeassistant": "/api/",
            "home assistant": "/api/",
        }
        path = health_paths.get(preset, "/")
        result = await execute_api_call(integration_id, "GET", path)
        if result.get("exit_code", 1) == 0:
            return {"ok": True, "message": "Connection successful"}
        return {"ok": False, "message": (result.get("error") or "Connection failed")[:300]}

    return router
