"""Copy a closed, ordinary MyAI profile into separately protected storage."""

from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory

from myai.app import backup_journal, brain_database, brain_json, brain_key, runtime_instance
from myai.app.backup_crypto import generate_key
from myai.app.configuration import ASSISTANT_MARKER, validate_data_directory


# Additional active configuration. Its format is preserved in the copy.
CONFIG_FILES = ('features.json', 'integrations.json', 'presets.json', 'settings.json', 'skills.json')
FILE_LIMIT = brain_json.MAX_MEDIA_MIGRATION_BYTES
INDEX_LIMIT = 16 * 1024 * 1024


def _copy_database(source, destination, key):
    try:
        from sqlcipher3 import dbapi2 as cipher
    except ImportError:
        raise ValueError('Der lokale SQLCipher-Treiber fehlt. MyAI-Setup erneut ausführen.') from None

    try:
        with closing(cipher.connect(source.as_uri() + '?mode=ro', uri=True)) as conn:
            conn.execute('PRAGMA temp_store = MEMORY')
            if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('Die bisherige MyAI-Datenbank ist beschädigt.')
            if conn.execute('PRAGMA user_version').fetchone() != (0,):
                raise ValueError('Diese MyAI-Version unterstützt das Datenbankformat der Quelle nicht.')
            conn.execute(
                f"""ATTACH DATABASE ? AS protected KEY "x'{key.hex()}'" """, (destination.as_uri() + '?mode=rwc',)
            )
            conn.execute("SELECT sqlcipher_export('protected')").fetchone()
            conn.execute('DETACH DATABASE protected')
        with closing(brain_database._connect(destination, cipher=cipher, key=key)) as protected:
            if protected.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('Die geschützte Kopie konnte nicht geprüft werden.')
            protected.execute(f'PRAGMA user_version = {brain_json.MEDIA_VERSION}')
            protected.commit()
    except cipher.DatabaseError:
        raise ValueError('Die MyAI-Datenbank konnte nicht vollständig kopiert werden.') from None
    backup_journal._sync_file(destination)


def _rebase_upload_index(raw, source, target):
    rows = json.loads(raw)
    if not isinstance(rows, dict):
        raise ValueError('Das Upload-Verzeichnis der Quelle ist ungültig.')
    upload_root = source / 'uploads'
    for row in rows.values():
        if not isinstance(row, dict) or not isinstance(row.get('path'), str):
            raise ValueError('Ein Upload in der Quelle hat keinen gültigen Dateipfad.')
        path = Path(row['path'])
        if not path.is_absolute() or not path.is_relative_to(upload_root) or '..' in path.parts:
            raise ValueError('Ein Upload in der Quelle verweist aus dem Datenordner hinaus.')
        row['path'] = str(target / 'uploads' / path.relative_to(upload_root))
    encoded = json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(encoded) > INDEX_LIMIT:
        raise ValueError('Das Upload-Verzeichnis ist für das geschützte Profil zu groß.')
    return encoded


def _copy_file(source, stage, target, relative):
    path = source / relative
    if backup_journal._is_link(path):
        raise ValueError('MyAI kopiert keine Dateiverknüpfungen aus dem Profil.')
    is_index = relative.as_posix() in {'uploads/uploads.json', 'uploads/uploads.json.bak'}
    raw = brain_json.read_bounded(path, INDEX_LIMIT if is_index else FILE_LIMIT)
    if is_index:
        raw = _rebase_upload_index(raw, source, target)
    output = stage / relative
    backup_journal._write(output, brain_json.encode(output, raw))


def _copy_directory(source, stage, target, relative):
    path = source / relative
    details = path.lstat()
    if backup_journal._is_link(path) or not stat.S_ISDIR(details.st_mode):
        raise ValueError('Ein MyAI-Datenordner ist keine reguläre Verzeichnisadresse.')
    (stage / relative).mkdir(mode=0o700)
    for item in path.iterdir():
        child = relative / item.name
        if item.is_dir() and not backup_journal._is_link(item):
            _copy_directory(source, stage, target, child)
        else:
            _copy_file(source, stage, target, child)
    backup_journal._sync_dir(stage / relative)


def _publish(stage, target):
    backup_journal._write(stage / ASSISTANT_MARKER, b'')
    backup_journal._sync_dir(stage)
    if os.name == 'nt':
        stage.rename(target)  # Windows os.rename refuses an occupied destination.
    elif sys.platform.startswith('linux'):
        # Linux os.rename can replace an empty directory. Require an atomic
        # no-replace rename to preserve a target created by another process.
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename = libc.renameat2
        except AttributeError:
            raise ValueError('Dieses Linux unterstützt die sichere Veröffentlichung noch nicht.') from None
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        at_current_directory = -100
        no_replace = 1
        if rename(at_current_directory, os.fsencode(stage), at_current_directory, os.fsencode(target), no_replace):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), target)
    else:
        raise ValueError('Die geschützte Profilkopie wird auf Linux und Windows unterstützt.')
    backup_journal._sync_dir(target.parent)


def copy_profile(source, target, password):
    source = validate_data_directory(source)
    if os.path.lexists(target):
        raise ValueError('Der Zielordner ist bereits vorhanden.')
    target = target.resolve()
    if target.is_relative_to(source) or source.is_relative_to(target) or target.exists() or not target.parent.is_dir():
        raise ValueError('Wähle einen neuen Zielordner neben oder außerhalb des bisherigen Profils.')
    database = source / brain_database.DB_NAME
    if not (source / ASSISTANT_MARKER).is_file() or not database.is_file():
        raise ValueError('Der Quellordner enthält kein bestehendes MyAI-Profil.')
    runtime_instance.acquire(source)
    try:
        if brain_database.profile_mode(source) != 'sqlite':
            raise ValueError('Diese Funktion kopiert ein gewöhnliches MyAI-Profil.')
        journal = source / backup_journal.DIRECTORY
        if backup_journal._is_link(journal) or (journal.exists() and any(journal.iterdir())):
            raise ValueError('Bitte die Rücksicherung im bisherigen Profil zuerst abschließen.')
        key = generate_key()
        envelope = brain_key.wrap(key, os.urandom(brain_key.ID_BYTES), password)
        with TemporaryDirectory(prefix='.myai-profilkopie-', dir=target.parent) as temporary:
            stage = Path(temporary)
            brain_json.configure(stage, key)
            _copy_database(database, stage / brain_database.DB_NAME, key)
            backup_journal._write(stage / brain_database.KEY_FILE, envelope)
            for name in (*brain_json.PROTECTED, brain_json.APP_KEY, *CONFIG_FILES):
                if os.path.lexists(source / name):
                    _copy_file(source, stage, target, Path(name))
            for name in (*brain_json.MEDIA_DIRECTORIES, 'skills'):
                if os.path.lexists(source / name):
                    _copy_directory(source, stage, target, Path(name))
            brain_json.verify_files(stage)
            backup_journal._sync_dir(stage)
            _publish(stage, target)
    finally:
        runtime_instance.close()
