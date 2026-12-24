"""Separate marked local workspaces; never inherit another app's credentials."""

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from myai.terminal import TERMINAL_ENVIRONMENT, pass_on_environment

ROOT = Path(__file__).resolve().parents[2]
ASSISTANT_MARKER = ".myai-local-assistant-v1"
# Mark of the retired function trial; such a folder is never opened as a MyAI profile.
RETIRED_DEMO_MARKER = ".myai-synthetic-demo-v1"
MAIL_REGISTRATION = 'mail-oauth.json'
CALENDAR_REGISTRATION = 'calendar-oauth.json'
# The registration a MyAI release brings along (MyAI's own at Google and Microsoft), in the release folder. Each entry
# must say `freigegeben`: false until the provider has approved MyAI, then true; a missing field means "not approved".
# The person's own registration (a file next to the launcher, or environment variables) never carries the field:
# it is theirs, and the sign-in is offered at once (myai/provider_sign_in.py).
SHIPPED_REGISTRATION = 'shipped-oauth.json'
APPROVED_FIELD = 'freigegeben'
DESKTOP_VOICE_MODELS = (
    'ggml-small-q5_1.bin',
    'piper/model/de_DE-thorsten-high.onnx',
    'piper/model/de_DE-thorsten-high.onnx.json',
    'piper/model/MODEL_CARD',
)


def product_version():
    """The MyAI build number from the VERSION file, empty when it cannot be read."""
    try:
        return (ROOT / 'VERSION').read_text(encoding='ascii').strip()[:20]
    except (OSError, ValueError):
        return ''


def desktop_install_root():
    """Resolve the versioned desktop launcher layout without trusting an environment override."""
    receipt = ROOT / 'DESKTOP-RELEASE.json'
    if ROOT.parent.name == 'releases' and ROOT.name.isascii() and ROOT.name.isdecimal() and receipt.is_file():
        return ROOT.parent.parent
    return None


def _installed_oauth_registration(filename, *, shipped=False):
    root = desktop_install_root()
    if root is None:
        return {}
    from myai.app.backup_journal import _is_link

    path = (ROOT if shipped else root) / filename
    try:
        if _is_link(path):
            raise ValueError
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 8192:
            raise ValueError
        with path.open('rb') as source:
            content = source.read(8193)
        if len(content) > 8192:
            raise ValueError
        data = json.loads(content)
        if not isinstance(data, dict) or set(data) - {'google', 'microsoft'}:
            raise ValueError
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        logging.getLogger(__name__).warning(
            'MyAI konnte die Datei %s nicht lesen. Bitte die Anbieterregistrierung prüfen.', filename
        )
        return {}

    registration = {}
    for provider, fields in data.items():
        allowed = {'client_id', 'client_secret'} if provider == 'google' else {'client_id'}
        if (
            not isinstance(fields, dict)
            or 'client_id' not in fields
            or set(fields) - allowed - ({APPROVED_FIELD} if shipped else set())
            or not isinstance(fields.get(APPROVED_FIELD, False), bool)
            or not all(
                isinstance(value, str) and re.fullmatch(r'[!-~]{1,1024}', value)
                for name, value in fields.items()
                if name != APPROVED_FIELD
            )
        ):
            logging.getLogger(__name__).warning('Ungültige %s-Registrierung in %s.', provider, filename)
            continue
        if (
            'client_secret' in fields
            and not shipped
            and os.name != 'nt'
            and (metadata.st_mode & 0o077 or metadata.st_uid != os.getuid())
        ):
            logging.getLogger(__name__).warning(
                '%s mit Google-Clientsecret muss deinem Konto gehören (chmod 600).', filename
            )
            continue
        # What a release brings along counts as not approved until it says so.
        registration[provider] = {**fields, APPROVED_FIELD: fields.get(APPROVED_FIELD, False)} if shipped else fields
    return registration


def _oauth_registration(connection, provider, installed):
    prefix = f'MYAI_{connection}_{provider.upper()}'
    client_id = os.environ.get(f'{prefix}_CLIENT_ID')
    if not client_id:
        return installed.get(provider, {})
    registration = {'client_id': client_id}
    if provider == 'google' and (client_secret := os.environ.get(f'{prefix}_CLIENT_SECRET')):
        registration['client_secret'] = client_secret
    return registration


def desktop_voice_assets():
    install = desktop_install_root()
    if install is None:
        return ROOT / 'runtime-assets/voice'
    pins = json.loads((ROOT / 'docs/voice-runtime.json').read_text(encoding='utf-8'))['files']
    selected = {row['path']: row['sha256'] for row in pins if row['path'] in DESKTOP_VOICE_MODELS}
    identity = hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()
    return install / 'voice' / identity[:24]


def memory_model_directory():
    install = desktop_install_root()
    if install is None:
        return ROOT / 'runtime-assets/memory/model'
    manifest = ROOT / 'docs/memory-runtime.json'
    identity = hashlib.sha256(manifest.read_bytes()).hexdigest()[:24]
    return install / 'runtime-assets/memory/models' / identity


def photo_model_directory():
    install = desktop_install_root()
    if install is None:
        return ROOT / 'runtime-assets/photos/model'
    identity = hashlib.sha256((ROOT / 'docs/photo-search-runtime.json').read_bytes()).hexdigest()[:24]
    return install / 'runtime-assets/photos/models' / identity


def local_environment(directory: Path, port: int) -> dict[str, str]:
    directory = validate_data_directory(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    (directory / ASSISTANT_MARKER).touch(mode=0o600, exist_ok=True)
    return _environment(directory, port)


def validate_data_directory(directory: Path) -> Path:
    """Validate without creating, adopting or reading stored personal contents."""
    directory = directory.resolve()
    marker_path = directory / ASSISTANT_MARKER
    if marker_path.is_symlink():
        raise ValueError("Datenordner gehört nicht zu diesem MyAI-Modus")
    if os.path.lexists(directory / RETIRED_DEMO_MARKER):
        raise ValueError(
            "Dieser Ordner stammt vom beendeten MyAI-Funktionsversuch und wird nicht geöffnet. "
            "Bitte einen anderen Datenordner wählen."
        )
    if directory.exists() and not directory.is_dir():
        raise ValueError("Der gewählte Datenordner ist keine Ordneradresse")
    if directory.exists() and not marker_path.is_file() and any(directory.iterdir()):
        raise ValueError("Vorhandener unmarkierter Datenordner wird nicht geöffnet")
    return directory


PRIVATE_TEMP = 'tmp'


def is_link(path: Path) -> bool:
    """Symbolic link or Windows reparse point (junction)."""
    from myai.app.backup_journal import _is_link

    return bool(_is_link(path))


def private_temp_directory(directory: Path) -> Path:
    """MyAI's own temporary folder inside the validated data folder; never a link."""
    temporary = directory / PRIVATE_TEMP
    if is_link(temporary) or (temporary.exists() and not temporary.is_dir()):
        raise ValueError('Der Zwischenordner im Datenordner ist keine normale Ordneradresse')
    temporary.mkdir(mode=0o700, exist_ok=True)
    temporary.chmod(0o700)
    return temporary


def clear_private_temp(directory: Path) -> None:
    """Remove what a crashed run left in MyAI's temporary folder (it can hold a sync key file).

    Only while holding the profile lock, before anything of this run uses the folder.
    """
    temporary = directory / PRIVATE_TEMP
    if is_link(temporary) or not temporary.is_dir():
        return
    for child in temporary.iterdir():
        try:
            if child.is_dir() and not is_link(child):
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError as error:
            logging.getLogger(__name__).warning('Zwischendatei nicht entfernt (%s)', type(error).__name__)


def _environment(directory: Path, port: int) -> dict[str, str]:
    # Do not inherit model credentials, proxy settings or another app's config.
    env = {
        name: os.environ[name]
        for name in ("HOME", "SYSTEMROOT", "WINDIR", "USERPROFILE", "HOMEDRIVE", "HOMEPATH")
        if name in os.environ
    }
    temporary = str(private_temp_directory(directory))
    env.update(
        {
            # The guard forbids writing in home outside MyAI's folders, and the Windows temp
            # folder lies in home: without this, Python silently falls back to the shared
            # C:\Windows\Temp for upload spill files and the short-lived sync key files.
            "TEMP": temporary,
            "TMP": temporary,
            "TMPDIR": temporary,
            "PATH": os.pathsep.join(
                (
                    str(ROOT / (".venv/Scripts" if os.name == "nt" else ".venv/bin")),
                    str(Path(sys.executable).parent),
                    os.defpath,
                )
            ),
            "LANG": "C.UTF-8",
            "TZ": "Europe/Berlin",
            # Existing vendor flag; the app has no background jobs of its own.
            "MYAI_SYNTHETIC_DEMO": "1",
            "MYAI_DEMO_DATA_DIR": str(directory),
            "ODYSSEUS_DATA_DIR": str(directory),
            "DATABASE_URL": "sqlite:///" + str(directory / "app.db"),
            "AUTH_ENABLED": "true",
            "LOCALHOST_BYPASS": "false",
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONNOUSERSITE": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "APP_PORT": str(port),
            "ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
        }
    )
    from myai.app.desktop_notice import desktop_bus

    if address := desktop_bus():
        env['DBUS_SESSION_BUS_ADDRESS'] = address
    if sys.platform == 'linux':
        for name in ('XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR'):
            if value := os.environ.get(name):
                env[name] = value
    if os.name != 'nt':
        # What the person's Terminal gets back (PATH, display, SSH agent …): fixed names only, never keys.
        env[TERMINAL_ENVIRONMENT] = pass_on_environment()
    for name in ('MYAI_SEARCH_SERVICE_URL', 'MYAI_SEARCH_SERVICE_TOKEN'):
        if value := os.environ.get(name):
            env[name] = value
    # Per provider: environment variables, then the person's own file, then what the release brings along.
    shipped = _installed_oauth_registration(SHIPPED_REGISTRATION, shipped=True)
    mail_registration = {**shipped, **_installed_oauth_registration(MAIL_REGISTRATION)}
    calendar_registration = {**shipped, **_installed_oauth_registration(CALENDAR_REGISTRATION)}
    for provider in ('google', 'microsoft'):
        mail = _oauth_registration('MAIL', provider, mail_registration)
        calendar = _oauth_registration('CALENDAR', provider, calendar_registration) or mail
        for connection, registration in (('MAIL', mail), ('CALENDAR', calendar)):
            for field, value in registration.items():
                if field == APPROVED_FIELD:
                    # Only the pending case is named: the sign-in stays hidden (myai/provider_sign_in.py).
                    if value is False:
                        env[f'{provider.upper()}_{connection}_OAUTH_PENDING'] = '1'
                else:
                    env[f'{provider.upper()}_{connection}_OAUTH_{field.upper()}'] = value
    return env


def require_demo_environment() -> Path:
    raw = os.environ.get("MYAI_DEMO_DATA_DIR", "")
    directory = Path(raw).resolve()
    if (
        os.environ.get("MYAI_SYNTHETIC_DEMO") != "1"
        or not (directory / ASSISTANT_MARKER).is_file()
        or (directory / ASSISTANT_MARKER).is_symlink()
        or os.environ.get("ODYSSEUS_DATA_DIR") != str(directory)
        or os.environ.get("DATABASE_URL") != "sqlite:///" + str(directory / "app.db")
        or os.environ.get("AUTH_ENABLED") != "true"
        or os.environ.get("LOCALHOST_BYPASS") != "false"
    ):
        raise RuntimeError("Bitte über run_myai.py mit passendem MyAI-Datenordner starten")
    return directory
