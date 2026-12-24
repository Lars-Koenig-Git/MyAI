"""Select the database before recovery, SQLAlchemy and the application load."""

from contextlib import closing
from functools import partial
import hashlib
import hmac
import os
from pathlib import Path
import re
import sys

from myai.app import backup_journal, brain_key, profile_password
from myai.app.backup_crypto import MAX_PASSWORD_UTF8_BYTES, generate_key
from myai.app.configuration import ASSISTANT_MARKER, PRIVATE_TEMP, is_link
from myai.app.profile_signin import ACCOUNT_PIPE_ENV, MAX_ACCOUNT_INPUT_BYTES, SignIn, decode_account

KEY_FILE = '.myai-database-key'
STAGING = '.myai-database-init'
DB_NAME = 'app.db'
TEMP_KEY = 'key.tmp'
TEMP_DATABASE = 'database.tmp'
SQLITE_HEADER = b'SQLite format 3\0'
CREATE_ENV = 'MYAI_CREATE_ENCRYPTED_DATABASE'
PASSWORD_PIPE_ENV = 'MYAI_DATABASE_PASSWORD_PIPE'

_database = None
_opener = None
_android_prompt = None
_android_join_prompt = None
_android_notice = None


class DatabaseProfileError(ValueError):
    pass


class UnlockCancelled(Exception):
    pass


def _exists(path):
    if backup_journal._is_link(path):
        raise DatabaseProfileError('Datenbank und Schlüssel müssen direkt im gewählten Datenordner liegen.')
    return path.exists()


def _is_encrypted(path):
    if not path.is_file():
        raise DatabaseProfileError('Die Datenbankadresse zeigt auf keine Datei.')
    with path.open('rb') as source:
        header = source.read(len(SQLITE_HEADER))
    return bool(header and header != SQLITE_HEADER)


def _empty_profile_layout(directory):
    from myai.app.runtime_instance import FOREGROUND_LOCK, RUNTIME_LOCK

    return not directory.exists() or all(
        item.name in {ASSISTANT_MARKER, RUNTIME_LOCK, FOREGROUND_LOCK, STAGING} or _private_temp(item)
        for item in directory.iterdir()
    )


def _private_temp(item):
    """The launcher's own temporary folder (configuration.private_temp_directory) holds no profile data."""
    return item.name == PRIVATE_TEMP and not is_link(item) and item.is_dir()


def needs_protected_setup(directory):
    """Whether a managed launcher can initialize the profile from its start dialog."""
    if not _empty_profile_layout(directory):
        return False
    stage = directory / STAGING
    return not _exists(stage) or not _exists(stage / KEY_FILE)


def profile_mode(directory, *, create=False):
    """Read the format without loading a driver, creating a DB or trying a key."""
    database, envelope, stage = (directory / name for name in (DB_NAME, KEY_FILE, STAGING))
    has_db, has_envelope, has_stage = (_exists(path) for path in (database, envelope, stage))
    if create and not _empty_profile_layout(directory):
        raise DatabaseProfileError(
            'Die verschlüsselte Datenbank kann nur in einem leeren MyAI-Profil eingerichtet werden.'
        )
    if has_db and _is_encrypted(database) != has_envelope:
        raise DatabaseProfileError('Datenbankformat und MyAI-Schlüsseldatei passen nicht zusammen.')
    if has_db and has_stage and not has_envelope:
        raise DatabaseProfileError('Die vorhandene Datenbank passt nicht zur begonnenen Einrichtung.')
    if has_envelope and not envelope.is_file():
        raise DatabaseProfileError('Die MyAI-Schlüsseladresse zeigt auf keine Datei.')
    if has_envelope and not has_db and not has_stage:
        raise DatabaseProfileError('Die verschlüsselte Datenbankdatei fehlt.')
    if has_stage and (
        not stage.is_dir()
        or any(
            item.name not in {KEY_FILE, DB_NAME, TEMP_KEY, TEMP_DATABASE, TEMP_DATABASE + '-journal'}
            for item in stage.iterdir()
        )
    ):
        raise DatabaseProfileError('Die Einrichtung der verschlüsselten Datenbank ist unvollständig.')
    return 'encrypted' if create or has_envelope or has_stage else 'sqlite'


def _read_envelope(path):
    if not _exists(path) or not path.is_file():
        raise DatabaseProfileError('Die MyAI-Schlüsseldatei fehlt.')
    with path.open('rb') as source:
        raw = source.read(brain_key.ENVELOPE_BYTES + 1)
    identity_offset = len(brain_key.MAGIC) + len(brain_key.VERSION)
    if len(raw) != brain_key.ENVELOPE_BYTES:
        raise DatabaseProfileError('Die MyAI-Schlüsseldatei ist beschädigt.')
    return raw, raw[identity_offset : identity_offset + brain_key.ID_BYTES]


# So long one write waits for another (a sync stores a year of data in one piece) before it fails.
BUSY_SECONDS = 30


def _connect(path, *, cipher, key, read_only=False, create=False):
    mode = 'ro' if read_only else 'rwc' if create else 'rw'
    connection = cipher.connect(
        path.as_uri() + '?mode=' + mode, uri=True, check_same_thread=False, timeout=BUSY_SECONDS
    )
    try:
        # Only the hex of a 32-byte generated key goes in the PRAGMA.
        connection.execute(f"""PRAGMA key = "x'{key.hex()}'" """)
        connection.execute('PRAGMA temp_store = MEMORY')
        connection.execute('PRAGMA foreign_keys = ON')
        # CA2b: what is deleted is overwritten in the file (SQLCipher leaves this off by default).
        connection.execute('PRAGMA secure_delete = ON')
        if not connection.execute('PRAGMA cipher_version').fetchone():
            raise DatabaseProfileError('Der lokale Treiber unterstützt SQLCipher nicht.')
        connection.execute('SELECT count(*) FROM sqlite_schema')
        return connection
    except BaseException:
        connection.close()
        raise


def unlock(directory, password, *, create=False):
    from sqlcipher3 import dbapi2 as cipher

    database, envelope, stage = (directory / name for name in (DB_NAME, KEY_FILE, STAGING))
    staged_key, staged_db = stage / KEY_FILE, stage / DB_NAME
    temp_key, temp_db = stage / TEMP_KEY, stage / TEMP_DATABASE
    try:
        if create or stage.is_dir():
            if not stage.exists():
                stage.mkdir(mode=0o700)
                backup_journal._sync_dir(directory)
            if not _exists(envelope) and not _exists(staged_key):
                if _exists(staged_db) or _exists(temp_db):
                    raise DatabaseProfileError('Die Einrichtung der verschlüsselten Datenbank ist unvollständig.')
                if not create:
                    raise DatabaseProfileError('Die Einrichtung bitte mit --create-encrypted-database fortsetzen.')
                raw = brain_key.wrap(generate_key(), os.urandom(brain_key.ID_BYTES), password)
                if _exists(temp_key):
                    temp_key.unlink()  # Interrupted before publishing the first key.
                backup_journal._write(temp_key, raw)
                temp_key.replace(staged_key)
                backup_journal._sync_dir(stage)
        raw, identity = _read_envelope(envelope if _exists(envelope) else staged_key)
        key = brain_key.unwrap(raw, identity, password)
        opener = partial(_connect, cipher=cipher, key=key)
        if not _exists(database):
            if not _exists(staged_db):
                if _exists(envelope):
                    raise DatabaseProfileError('Die verschlüsselte Datenbankdatei fehlt.')
                # These paths only exist before the app opens the profile.
                for path in (temp_db, temp_db.with_name(TEMP_DATABASE + '-journal')):
                    if _exists(path):
                        path.unlink()
                with closing(opener(temp_db, create=True)) as connection:
                    connection.execute('PRAGMA user_version = 0')
                    connection.commit()
                backup_journal._sync_file(temp_db)
                temp_db.replace(staged_db)
                backup_journal._sync_dir(stage)
            with closing(opener(staged_db)):
                if not _is_encrypted(staged_db):
                    raise DatabaseProfileError('Die vorbereitete Datenbank ist nicht verschlüsselt.')
            if not _exists(envelope):
                staged_key.replace(envelope)
                backup_journal._sync_dir(directory)
                backup_journal._sync_dir(stage)
            staged_db.replace(database)
            backup_journal._sync_dir(directory)
            backup_journal._sync_dir(stage)
        # The authenticated driver must read the existing DB before any migration.
        with closing(opener(database, read_only=True)):
            pass
        if stage.is_dir() and not any(stage.iterdir()):
            stage.rmdir()
            backup_journal._sync_dir(directory)
        return cipher, opener, key
    except DatabaseProfileError:
        raise
    except (ValueError, cipher.DatabaseError):
        raise DatabaseProfileError('MyAI-Passwort falsch oder verschlüsselte Datenbank beschädigt.') from None


def profile_protected():
    return _database is not None


def begin_password_change(old_password, new_password):
    """U7: the database key wrapped for the new password; the old envelope stays as .prev.

    Returns False for unprotected profiles. Finish with end_password_change(),
    or undo_password_change() if the account change did not happen.
    """
    if _database is None:
        return False
    try:
        profile_password.rewrap(_database[0].parent, old_password, new_password)
    except (TypeError, ValueError, OSError):
        raise DatabaseProfileError('Das bisherige Passwort passt nicht zu diesem Profil.') from None
    return True


def end_password_change():
    if _database is not None:
        profile_password.drop_prev(_database[0].parent)


def undo_password_change():
    if _database is not None:
        profile_password.restore_prev(_database[0].parent)


def use_android_prompt(prompt, join_prompt=None, notice=None):
    """Register the native process-local prompts before the Android server import.

    U7: prompt may answer with account_join_start.JoinRequest (with the QR link
    that opened MyAI, if any); then join_prompt (device name or None, message)
    asks for the account password, or answers JoinLink for a QR code scanned meanwhile.
    """
    global _android_prompt, _android_join_prompt, _android_notice
    if os.environ.get('MYAI_RUNTIME') != 'android':
        raise RuntimeError('Der native Passwortdialog ist nur für die Android-App verfügbar.')
    _android_prompt = prompt
    _android_join_prompt = join_prompt
    _android_notice = notice


def _open_profile(directory, password, *, create):
    global _database, _opener
    if not create:
        _resolve_password(directory, password)
    try:
        cipher, _opener, key = unlock(directory, password, create=create)
    except ImportError:
        raise DatabaseProfileError('Der lokale SQLCipher-Treiber fehlt. MyAI-Setup erneut ausführen.') from None
    _database = (directory / DB_NAME, cipher)
    profile_password.confirm_open(directory)  # U7: the database opened: earlier envelopes can go.
    from myai.app.brain_json import configure

    configure(directory, key)


class AccountOnly(DatabaseProfileError):
    """The typed password is the account password; this profile still has an earlier one."""


def _resolve_password(directory, password):
    """U7: a password changed on another device, an unfinished change, or an older profile password."""
    try:
        outcome = profile_password.prepare_unlock(directory, password)
    except (OSError, ValueError):
        raise DatabaseProfileError('Die MyAI-Schlüsseldatei ist beschädigt.') from None
    if outcome == 'account-only':
        raise AccountOnly(profile_password.ACCOUNT_ONLY)
    if outcome in ('old', 'wrong'):
        raise DatabaseProfileError(profile_password.message(outcome, directory))


def _join_android(directory, join_prompt, request):
    """U7: join the account; on replace, this device's old data moves aside first."""
    from myai.app.account_join_start import join_before_start, move_profile_aside

    if join_prompt is None:
        return None
    if request.replace and not profile_password.profile_password_opens(directory, request.current or ''):
        raise DatabaseProfileError('Dein jetziges MyAI-Passwort stimmt nicht. Ohne es wird nichts ersetzt.')
    credentials = join_before_start(join_prompt, replace=request.replace, notice=_android_notice, link=request.link)
    if credentials is None:
        return None
    if request.replace:
        try:
            credentials.join['previous'] = str(move_profile_aside(directory))
        except ValueError as exc:
            raise DatabaseProfileError(str(exc)) from None
    _open_profile(directory, credentials.password, create=True)
    return credentials


def _prepare_android(directory, prompt, join_prompt=None):
    from myai.app.account_join_start import JoinRequest

    mode = profile_mode(directory)
    stage = directory / STAGING
    empty = mode == 'sqlite' and all(
        path.name in {ASSISTANT_MARKER, '.myai-runtime.lock', '.host'} or _private_temp(path)
        for path in directory.iterdir()
    )
    if mode == 'sqlite' and not empty:
        return
    create = empty or not (_exists(directory / KEY_FILE) or _exists(stage / KEY_FILE))
    error = ''
    while True:
        try:
            password = prompt(create, error)
        except ValueError as exc:
            error = str(exc)
            continue
        if isinstance(password, JoinRequest):
            try:
                joined = _join_android(directory, join_prompt, password)
            except DatabaseProfileError as exc:
                error = str(exc)
                continue
            if joined is not None:
                return joined
            error = ''
            continue
        if password is None or (not password and not empty):
            raise UnlockCancelled()
        if not password:
            return
        try:
            credentials = password if isinstance(password, SignIn) else SignIn(password.decode('utf-8'))
            _open_profile(directory, credentials.password, create=create)
            return credentials
        except UnicodeError:
            error = 'Das MyAI-Passwort konnte nicht gelesen werden.'
        except AccountOnly as exc:
            error = _adopt_android(directory, prompt, credentials.password, str(exc))
            if error is None:
                _open_profile(directory, credentials.password, create=False)
                return credentials
        except DatabaseProfileError as exc:
            error = str(exc)


def _adopt_android(directory, prompt, account_password, question):
    """Ask once for the earlier profile password; afterwards the account password opens this device."""
    earlier = prompt(False, question)
    if earlier is None:  # „MyAI schließen“ closes here too, as the button says
        raise UnlockCancelled()
    if not earlier or not isinstance(earlier, bytes):
        return ''
    try:
        profile_password.adopt_account_password(directory, earlier.decode('utf-8'), account_password)
    except (UnicodeError, ValueError, OSError):
        return 'Das frühere Passwort stimmt nicht. Gib zuerst dein jetziges Passwort ein.'
    return None


def prepare(directory):
    """Runs once under the existing application instance lock, before app import."""
    global _android_prompt
    create = os.environ.pop(CREATE_ENV, None) == '1'
    has_pipe = os.environ.pop(PASSWORD_PIPE_ENV, None) == '1'
    has_account = os.environ.pop(ACCOUNT_PIPE_ENV, None) == '1'
    from myai.app.account_join_start import recover_profile_move

    recover_profile_move(directory)
    if _android_prompt is not None:
        prompt, _android_prompt = _android_prompt, None
        return _prepare_android(directory, prompt, _android_join_prompt)
    if profile_mode(directory, create=create) == 'sqlite':
        return
    if not has_pipe:
        raise DatabaseProfileError('Zum Entsperren der Datenbank MyAI über den Desktop-Starter öffnen.')
    try:
        if has_account:
            credentials = decode_account(sys.stdin.buffer.read(MAX_ACCOUNT_INPUT_BYTES + 1))
        else:
            credentials = SignIn(sys.stdin.buffer.read(MAX_PASSWORD_UTF8_BYTES + 1).decode('utf-8'))
    except (AttributeError, UnicodeError):
        raise DatabaseProfileError('Das MyAI-Passwort konnte nicht gelesen werden.') from None
    _open_profile(directory, credentials.password, create=create)
    return credentials


def engine_options():
    if _database is None:
        return None
    path, cipher = _database
    # What a person wrote never stands in an error text (and so in the log of a start).
    return {'module': cipher, 'creator': partial(_opener, path), 'hide_parameters': True}


def database_settings():
    """P05: where the application database lives and how it connects: (url, data folder, options).

    A folder holding a protected profile (key file or begun setup) is only opened after prepare()
    unlocked it; an ordinary SQLite connection there would read nothing or create an unprotected store.
    """
    from pathlib import Path

    from myai.base.database import normalize_sqlite_url
    from myai.engine.constants import DATA_DIR
    from myai.engine.runtime_paths import get_app_root

    directory = Path(DATA_DIR)
    url = normalize_sqlite_url(os.getenv('DATABASE_URL', f"sqlite:///{directory / DB_NAME}"), get_app_root())
    options = engine_options()
    if options is None and any(_exists(directory / name) for name in (KEY_FILE, STAGING)):
        raise DatabaseProfileError('Die geschützte Datenbank ist noch nicht entsperrt.')
    return url, directory, options


def open_database():
    """Open the application database with the settings of this profile and bring it up to date.

    Once open (by the server after unlocking, or a tool or test with its synthetic store), it stays the
    store of this process; a later call returns that connection.
    """
    from myai.base import database

    if database.database_open():
        return database.engine
    url, directory, options = database_settings()
    return database.open_database(url, data_dir=directory, engine_options=options)


def upgrade_media():
    if _database is not None:
        from myai.app import brain_json

        path, _ = _database
        with closing(_opener(path)) as connection:
            brain_json.upgrade_media(path.parent, connection)


TABLE_KEY_PURPOSE = b'myai/tables/prepared/v4\x00'
_TABLE_ID = re.compile(r'[0-9a-f]{32}')


def table_key(prepared):
    """14a A3: the key of one prepared table file (``<prepared>.sqlite``), derived from the profile's key and the
    file's id; None in an unprotected profile. A child process that prepares the file gets this key only, never the
    profile's (``myai.tables.worker``)."""
    if _opener is None:
        return None
    if type(prepared) is not str or not _TABLE_ID.fullmatch(prepared):
        raise ValueError('Unbekannte Tabellenkennung')
    return hmac.new(_opener.keywords['key'], TABLE_KEY_PURPOSE + prepared.encode('ascii'), hashlib.sha256).digest()


def table_opener():
    """14a: how a prepared table file opens (``myai.tables.store``): ``opener(path, read_only=False, create=False)``.

    In a protected profile SQLCipher with the file's own key (``table_key`` of the id its name begins with: the
    prepared file, its part file while it is written), like the database itself and the backup journal; in an
    unprotected (test or development) profile plain SQLite, like everything else there.
    """
    if _opener is not None:
        cipher = _opener.keywords['cipher']

        def protected(path, *, read_only=False, create=False):
            key = table_key(Path(path).name.split('.', 1)[0])
            return _connect(Path(path), cipher=cipher, key=key, read_only=read_only, create=create)

        return protected

    def plain(path, *, read_only=False, create=False):
        import sqlite3

        mode = 'ro' if read_only else 'rwc' if create else 'rw'
        return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, check_same_thread=False)

    return plain


def journal_opener():
    if _opener is None:
        return backup_journal._open_sqlite

    # Journal snapshots may create one new encrypted database, but must not
    # recreate a missing live database during rollback.
    def open_database(path, *, read_only=False):
        try:
            return _opener(path, read_only=read_only, create=not read_only and path != _database[0])
        except _database[1].DatabaseError:
            raise backup_journal.JournalError(
                'Die verschlüsselte Rückrollkopie konnte nicht geöffnet werden.'
            ) from None

    return open_database
