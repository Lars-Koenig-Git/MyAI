"""A chosen project folder MyAI may program in: read, preview a change, apply it, take it back, run checks.

Everything stays inside the folder the person picked. Paths that leave it, keys and passwords, Git internals and
MyAI's own data are refused. A change is first shown as a diff and only written when it still fits the file as it is
then; taking a change back only happens while the file is still exactly as MyAI left it, so work the person did in
between is never overwritten.

On Linux and macOS (POSIX) reading and writing go folder by folder from the project folder, never through a link
(``O_NOFOLLOW``), and the folder of the file stays open (``dir_fd``) while MyAI works in it, so swapping a folder for a
link cannot lead elsewhere. Windows has no such calls: there the path is only checked with ``realpath`` before the file
is used, which leaves a small window in which a folder swapped for a link would be followed.

Commands run without a shell, from a short list of checking tools with a short list of options each, without secrets
in their environment, and with a hard time limit for the whole process tree. Git and ruff only look and never write.
Tests (pytest, node --test) run the project's own code with the person's rights; the environment filter does not
fence in files. So they only run when the caller says so with ``allow_project_code=True``.

Git runs only where the project folder itself is the top of a repository that keeps everything in its own ``.git``, and
never reads the person's or the system's Git settings. So that it prints no private file: it gets revisions only as full
commit ids it was asked for first (never a blob or tree by its id), file paths only behind ``--``, and every diff leaves
the private names out.

Git starts programs that a project's own ``.git/config`` names, also while it only looks. MyAI switches them off on the
command line: hooks, fsmonitor, pager, editor, ssh, passwords, external diffs, signature checks and fetching missing
objects. ``filter.<name>.clean`` cannot be switched off for all names at once, so MyAI first reads which filters the
project's configuration names and empties each of them. All this covers what Git offers today; it is no fence around a
hostile repository. So Git only runs in a folder the person chose as their project.
"""

import difflib
import hashlib
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath, PureWindowsPath

from myai.engine.kept_steps import CLIP_HINT, clip, without_secrets
from myai.engine.settings_scrub import is_secret_key

MAX_READ_BYTES = 200_000
MAX_EDIT_BYTES = 1_000_000
MAX_LIST_ENTRIES = 5_000
MAX_TIMEOUT_SECONDS = 600
MAX_OUTPUT_CHARS = 1_000_000
KILL_GRACE_SECONDS = 2.0
READER_JOIN_SECONDS = 5.0

# Folders a listing never enters; their contents are tools, caches or private data, not the project's code.
_SKIPPED_DIRS = frozenset({'.git', 'node_modules', '.venv', 'venv', '__pycache__', '.mypy_cache', '.ruff_cache'})
# Folders that hold keys, sign-ins or personal data: never inside a workspace, never a workspace themselves.
_PRIVATE_DIRS = frozenset(
    {'runtime-data', 'user-data', '.local-preserved', '.ssh', '.gnupg', '.aws', '.azure', '.kube', '.docker'}
)
_PRIVATE_SUFFIXES = ('.pem', '.key', '.jks', '.keystore', '.p12', '.pfx', '.pkcs12', '.kdbx', '.ppk')
_PRIVATE_NAMES = frozenset({'.netrc', '_netrc', '.pgpass', '.npmrc', '.pypirc', 'serviceaccount.json'})
_PRIVATE_PREFIXES = ('id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519')
_UNSAFE_ROOT_PARTS = _PRIVATE_DIRS | {'.git', '.config'}
_SYSTEM_DIRS = ('/etc', '/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/boot', '/dev', '/proc', '/sys', '/run')
_TOP_DIRS = ('/', '/tmp', '/var', '/home', '/root', '/mnt', '/media', '/opt', '/srv', '/Users', '/Volumes', '/dev/shm')
# Scratch space in memory, like /tmp: a folder inside it may be a project, although /dev is the system's.
_SCRATCH_IN_SYSTEM = '/dev/shm/'

_ENV_KEPT = frozenset(
    {
        'PATH',
        'HOME',
        'USER',
        'LOGNAME',
        'LANG',
        'LANGUAGE',
        'TERM',
        'TZ',
        'TMPDIR',
        'TMP',
        'TEMP',
        'SYSTEMROOT',
        'SYSTEMDRIVE',
        'WINDIR',
        'COMSPEC',
        'PATHEXT',
        'USERPROFILE',
        'VIRTUAL_ENV',
    }
)
_ENV_SECRET_WORDS = ('KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'PASSWD', 'PASS', 'AUTH', 'CREDENTIAL', 'COOKIE', 'PRIVATE')
# Variables of AI and cloud providers carry keys and endpoints under names a word list may miss.
_ENV_SECRET_PREFIXES = (
    'MYAI_',
    'ODYSSEUS_',
    'OPENAI_',
    'ANTHROPIC_',
    'AZURE_',
    'AWS_',
    'GOOGLE_',
    'GEMINI_',
    'MISTRAL_',
    'GROQ_',
    'COHERE_',
    'DEEPSEEK_',
    'OPENROUTER_',
    'HF_',
    'HUGGING',
    'GH_',
    'GITHUB_',
    'GITLAB_',
)
_ENV_FIXED = {
    'GIT_TERMINAL_PROMPT': '0',
    'GIT_PAGER': 'cat',
    'PAGER': 'cat',
    'GIT_OPTIONAL_LOCKS': '0',
    'NO_COLOR': '1',
    'PYTHONDONTWRITEBYTECODE': '1',
    'PYTHONIOENCODING': 'utf-8',
}

_GIT_READ_ONLY = frozenset({'status', 'diff', 'log', 'show'})
# Git options that only change what is shown. Everything else is refused, also shortenings and grouped short options,
# so nothing can write a file (--output), start a program (--ext-diff, --textconv) or point Git elsewhere.
_GIT_FLAGS = frozenset(
    {
        '--',
        '-p',
        '-u',
        '-s',
        '-b',
        '-w',
        '-n',
        '-M',
        '--patch',
        '--no-patch',
        '--raw',
        '--stat',
        '--shortstat',
        '--numstat',
        '--summary',
        '--name-only',
        '--name-status',
        '--cached',
        '--staged',
        '--text',
        '--check',
        '--minimal',
        '--patience',
        '--histogram',
        '--word-diff',
        '--ignore-all-space',
        '--ignore-space-change',
        '--find-renames',
        '--no-renames',
        '--exit-code',
        '--quiet',
        '--no-color',
        '--oneline',
        '--graph',
        '--decorate',
        '--no-decorate',
        '--abbrev-commit',
        '--all',
        '--reverse',
        '--first-parent',
        '--merges',
        '--no-merges',
        '--relative-date',
        '--short',
        '--long',
        '--branch',
        '--porcelain',
        '--ignored',
        '--show-stash',
        '--ahead-behind',
        '--no-ahead-behind',
    }
)
_GIT_VALUED = {
    name: None
    for name in (
        '--max-count',
        '--skip',
        '--since',
        '--after',
        '--until',
        '--before',
        '--author',
        '--committer',
        '--grep',
        '--format',
        '--pretty',
        '--date',
        '--abbrev',
        '--unified',
        '--diff-filter',
        '--word-diff',
        '--untracked-files',
        '--ignored',
        '--porcelain',
        '--decorate',
    )
}
_GIT_NUMBERED = re.compile(r'-U?[0-9]+')  # -5 (last five), -U3 (lines around a change)
# The layouts Git itself knows. Any other bare name is one the project's configuration may define as it likes.
_GIT_LAYOUTS = frozenset(
    {'oneline', 'short', 'medium', 'full', 'fuller', 'reference', 'email', 'raw', 'mboxrd'},
)
# %G? %GG %GS … (also as %+G, %-G, % G): Git checks the signature for them by starting a program. %%G is refused too.
_GIT_SIGNATURE = re.compile(r'%[-+ ]?G')
# Given on the command line, these are stronger than the project's configuration.
_GIT_SAFETY = (
    '--no-pager',
    *(
        part
        for setting in (
            'core.fsmonitor=false',
            'core.pager=cat',
            'core.editor=false',
            'core.sshCommand=false',
            'core.askPass=',
            'core.hooksPath=/dev/null',
            f'core.attributesFile={os.devnull}',
            'credential.helper=',
            'diff.external=',
            'diff.submodule=short',
            'status.submoduleSummary=false',
            'log.showSignature=false',
            'format.pretty=medium',
            'gpg.program=false',
            'gpg.openpgp.program=false',
            'gpg.x509.program=false',
            'gpg.ssh.program=false',
            'protocol.ext.allow=never',
            'safe.bareRepository=explicit',
        )
        for part in ('-c', setting)
    ),
)
_GIT_ENV = {
    # No transport is allowed, so a repository with missing objects cannot make Git fetch them with a program of its own.
    'GIT_ALLOW_PROTOCOL': 'none',
    'GIT_NO_LAZY_FETCH': '1',
    # Never the person's or the system's settings: a project's .gitattributes could pick a filter defined there. An
    # older Git that does not know GIT_CONFIG_GLOBAL finds nothing in such a home either.
    'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_ATTR_NOSYSTEM': '1',
    'HOME': os.devnull,
    'XDG_CONFIG_HOME': os.devnull,
    # A replacement ref could show a private file's content under another name.
    'GIT_NO_REPLACE_OBJECTS': '1',
}
_GIT_ID = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
_PYTEST_REFUSED = (
    '--basetemp',
    '--rootdir',
    '--confcutdir',
    '--override-ini',
    '--junitxml',
    '--junit-xml',
    '--pastebin',
    '--pdb',
    '--pdbcls',
    '--trace',
    '--debug',
    '-c',
    '-o',
)
# ruff only checks: no option that fixes, writes a report or a cache, or reads another configuration.
_RUFF_SHARED_FLAGS = frozenset(
    {'--no-cache', '--quiet', '-q', '--silent', '--preview', '--no-preview', '--isolated', '--diff'}
    | {'--respect-gitignore', '--force-exclude'}
)
_RUFF_FLAGS = {
    'check': _RUFF_SHARED_FLAGS | {'--no-fix', '--statistics', '--show-fixes', '--exit-zero', '--show-files'},
    'format': _RUFF_SHARED_FLAGS | {'--check'},
}
_RUFF_FORMATS = frozenset(
    {'concise', 'full', 'json', 'json-lines', 'junit', 'grouped', 'github', 'gitlab', 'pylint', 'rdjson', 'sarif'}
)
_RUFF_SHARED_VALUED = {
    '--output-format': _RUFF_FORMATS,
    '--target-version': None,
    '--line-length': None,
    '--exclude': None,
    '--extend-exclude': None,
}
_RUFF_VALUED = {
    'check': {**_RUFF_SHARED_VALUED, '--select': None, '--ignore': None, '--extend-select': None},
    'format': _RUFF_SHARED_VALUED,
}
# Settled each time: a project's configuration may ask for fixes (fix = true) or a cache folder elsewhere.
_RUFF_ALWAYS = {'check': ('--no-fix', '--no-cache'), 'format': ('--no-cache',)}


class CodingWorkspaceError(Exception):
    """A request MyAI refuses; ``status`` says how, like an HTTP status (400, 403, 404, 409, 413, 415)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ProjectCodeNotAllowed(CodingWorkspaceError):
    """Tests run the project's own code; the caller did not say the person allowed that."""


@dataclass(frozen=True)
class EditRecord:
    """What MyAI changed in one file, so exactly this change can be taken back."""

    path: str
    existed: bool
    before_content: str | None
    before_sha256: str | None
    after_sha256: str


def _sha256(data):
    return hashlib.sha256(data.encode('utf-8') if isinstance(data, str) else data).hexdigest()


def _is_private_name(name):
    lower = name.lower()
    if lower in _PRIVATE_DIRS or lower in _PRIVATE_NAMES:
        return True
    if lower == '.env' or (lower.startswith('.env.') and not lower.endswith('.example')):
        return True
    if lower.endswith(_PRIVATE_SUFFIXES) or lower.startswith(_PRIVATE_PREFIXES):
        return True
    return 'credential' in lower or lower.endswith('-oauth.json')


# The names of ``_is_private_name`` as Git pathspecs that leave them out of a diff, as files and as folders. A pathspec
# cannot make an exception, so Git also leaves out ``.env.example``.
_GIT_HIDDEN = tuple(
    f':(exclude,icase,glob)**/{name}{below}'
    for name in sorted(
        _PRIVATE_DIRS
        | _PRIVATE_NAMES
        | {'.env', '.env.*', '*credential*', '*-oauth.json'}
        | {f'*{suffix}' for suffix in _PRIVATE_SUFFIXES}
        | {f'{prefix}*' for prefix in _PRIVATE_PREFIXES}
    )
    for below in ('', '/**')
)


def _myai_data_dir():
    from myai.engine.constants import DATA_DIR

    return Path(os.path.realpath(DATA_DIR))


def workspace_root(root):
    """The real path of a chosen project folder, or an error if it is missing or too wide or private to work in."""
    if not isinstance(root, (str, os.PathLike)) or not str(root) or '\x00' in str(root):
        raise CodingWorkspaceError('Bitte wähle einen Projektordner.')
    given = Path(root).expanduser()
    if not given.is_absolute():
        raise CodingWorkspaceError('Der Projektordner muss mit vollem Pfad angegeben sein.')
    real = Path(os.path.realpath(given))
    if not real.is_dir():
        raise CodingWorkspaceError('Diesen Projektordner gibt es nicht.', 404)
    home = Path(os.path.realpath(Path.home()))
    data = _myai_data_dir()
    text = real.as_posix()
    too_wide = (
        real == Path(real.anchor)
        or text in _TOP_DIRS
        or real.parent == Path('/mnt')
        or home.is_relative_to(real)
        or not text.startswith(_SCRATCH_IN_SYSTEM)
        and any(text == top or text.startswith(top + '/') for top in _SYSTEM_DIRS)
    )
    if too_wide:
        raise CodingWorkspaceError('Dieser Ordner ist zu umfassend. Bitte wähle einen einzelnen Projektordner.', 403)
    if real.is_relative_to(data) or any(_is_private_name(part) or part in _UNSAFE_ROOT_PARTS for part in real.parts):
        raise CodingWorkspaceError('In diesem Ordner liegen private Daten. MyAI programmiert dort nicht.', 403)
    return real


def _relative_parts(rel_path):
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise CodingWorkspaceError('Bitte gib eine Datei im Projektordner an.')
    if '\x00' in rel_path or '\\' in rel_path:
        raise CodingWorkspaceError('Dieser Dateiname ist nicht erlaubt.')
    if PurePosixPath(rel_path).is_absolute() or PureWindowsPath(rel_path).drive or rel_path.startswith('~'):
        raise CodingWorkspaceError('Bitte gib den Pfad innerhalb des Projektordners an, nicht vom Laufwerk aus.')
    parts = [part for part in rel_path.split('/') if part not in ('', '.')]
    if not parts:
        raise CodingWorkspaceError('Bitte gib eine Datei im Projektordner an.')
    if '..' in parts:
        raise CodingWorkspaceError('Der Pfad führt aus dem Projektordner hinaus.', 403)
    return parts


def _refuse_private(parts):
    if any(part.lower() == '.git' for part in parts):
        raise CodingWorkspaceError('Die Git-Verwaltung des Projekts ändert und liest MyAI nicht.', 403)
    if any(_is_private_name(part) for part in parts):
        raise CodingWorkspaceError('Diese Datei kann Schlüssel oder Passwörter enthalten. MyAI öffnet sie nicht.', 403)


def _scoped(root_real, rel_path):
    parts = _relative_parts(rel_path)
    _refuse_private(parts)
    real = Path(os.path.realpath(root_real.joinpath(*parts)))
    if real == root_real or not real.is_relative_to(root_real):
        raise CodingWorkspaceError('Der Pfad führt aus dem Projektordner hinaus.', 403)
    # A link inside the folder may still point at a private file of the folder.
    _refuse_private(real.relative_to(root_real).parts)
    if real.is_relative_to(_myai_data_dir()):
        raise CodingWorkspaceError('Dort liegen MyAIs eigene Daten. MyAI programmiert dort nicht.', 403)
    return real


def resolve_scoped_path(root, rel_path):
    """The real path of ``rel_path`` inside the project folder ``root``; anything outside or private is refused."""
    return _scoped(workspace_root(root), rel_path)


def _display_path(root_real, real):
    return real.relative_to(root_real).as_posix()


def list_files(root, *, max_entries=200):
    """The project's files as paths relative to ``root``, sorted, without tools, caches and private files."""
    root_real = workspace_root(root)
    if not isinstance(max_entries, int) or isinstance(max_entries, bool) or not 0 < max_entries <= MAX_LIST_ENTRIES:
        raise CodingWorkspaceError(f'Es lassen sich 1 bis {MAX_LIST_ENTRIES} Dateien auf einmal auflisten.')
    data = _myai_data_dir()
    files = []
    truncated = False
    for current, dirs, names in os.walk(root_real, followlinks=False):
        here = Path(current)
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in _SKIPPED_DIRS
            and not _is_private_name(name)
            and not (here / name).is_symlink()
            and not (here / name).is_relative_to(data)
        )
        for name in sorted(names):
            if _is_private_name(name):
                continue
            path = here / name
            real = Path(os.path.realpath(path))
            if not real.is_relative_to(root_real) or not real.is_file():
                continue
            if any(_is_private_name(part) or part.lower() == '.git' for part in real.relative_to(root_real).parts):
                continue
            if len(files) >= max_entries:
                truncated = True
                break
            files.append(_display_path(root_real, path))
        if truncated:
            break
    return {'files': sorted(files), 'truncated': truncated}


_NOFOLLOW = getattr(os, 'O_NOFOLLOW', 0)
_OPEN_COMMON = _NOFOLLOW | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_BINARY', 0)
_DIR_FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | _OPEN_COMMON
# O_NONBLOCK: a named pipe in place of a file must not leave MyAI waiting; it is refused as "not a file" right after.
_READ_FLAGS = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | _OPEN_COMMON
_TEMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _OPEN_COMMON
# Systems that can open a file relative to an open folder (Linux, macOS) hold each folder open; others go by path.
_PINNED = os.name == 'posix' and {os.open, os.stat, os.unlink, os.link, os.rename} <= os.supports_dir_fd


def _swapped():
    return CodingWorkspaceError(
        'Ein Ordner oder eine Datei wurde gerade gegen eine Verknüpfung getauscht. MyAI folgt ihr nicht.', 409
    )


@dataclass(frozen=True)
class _Folder:
    """The folder of one file: held open (``fd``) where the system allows it, else known by its path."""

    fd: int | None
    path: str

    def at(self, name):
        """``name`` as the file functions take it together with ``dir_fd=self.fd``."""
        return name if self.fd is not None else os.path.join(self.path, name)


@contextmanager
def _pinned_folder(root_real, real):
    """Opens the folders from the project folder down to the folder of ``real`` one by one, never through a link,
    and keeps the last one open; yields that folder and the file's name in it. ``real`` is already resolved, so a
    link found on the way was put there in the meantime and is refused."""
    parts = real.relative_to(root_real).parts
    if not _PINNED:
        parent = real.parent
        if not parent.is_dir():
            raise CodingWorkspaceError('Den Ordner für diese Datei gibt es nicht.', 404)
        if Path(os.path.realpath(parent)) != parent:
            raise _swapped()
        yield _Folder(None, str(parent)), parts[-1]
        return
    fds = []
    try:
        try:
            fds.append(os.open(root_real, _DIR_FLAGS))
        except OSError:
            raise _swapped() from None
        for part in parts[:-1]:
            try:
                fds.append(os.open(part, _DIR_FLAGS, dir_fd=fds[-1]))
            except FileNotFoundError:
                raise CodingWorkspaceError('Den Ordner für diese Datei gibt es nicht.', 404) from None
            except OSError:
                raise _swapped() from None
        yield _Folder(fds[-1], str(real.parent)), parts[-1]
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _read_file(folder, name, max_bytes):
    """``(bytes, mode)`` of the regular file ``name`` in ``folder``, at most ``max_bytes + 1`` bytes, or None if
    there is nothing by that name. A link, a folder or a device in its place is refused."""
    try:
        fd = os.open(folder.at(name), _READ_FLAGS, dir_fd=folder.fd)
    except FileNotFoundError:
        return None
    except PermissionError:
        raise CodingWorkspaceError('Diese Datei darf MyAI nicht öffnen.', 403) from None
    except OSError:
        raise _swapped() from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise CodingWorkspaceError('Das ist keine Datei.', 400)
        chunks = []
        left = max_bytes + 1
        while left > 0 and (chunk := os.read(fd, min(left, 1 << 20))):
            chunks.append(chunk)
            left -= len(chunk)
        return b''.join(chunks), stat.S_IMODE(info.st_mode)
    finally:
        os.close(fd)


def _present(folder, name):
    try:
        os.stat(folder.at(name), dir_fd=folder.fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _as_text(data, max_bytes):
    if len(data) > max_bytes:
        raise CodingWorkspaceError('Diese Datei ist zu groß, um sie hier zu öffnen.', 413)
    if b'\x00' in data:
        raise CodingWorkspaceError('Das ist keine Textdatei.', 415)
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        raise CodingWorkspaceError('Das ist keine Textdatei in UTF-8.', 415) from None


def read_scoped(root, rel_path, *, max_bytes=MAX_READ_BYTES):
    """The text of one file in the project folder; binary, oversized and private files are refused."""
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not 0 < max_bytes <= MAX_EDIT_BYTES:
        raise CodingWorkspaceError(f'Es lassen sich höchstens {MAX_EDIT_BYTES} Bytes auf einmal lesen.')
    root_real = workspace_root(root)
    real = _scoped(root_real, rel_path)
    with _pinned_folder(root_real, real) as (folder, name):
        found = _read_file(folder, name, max_bytes)
    if found is None:
        raise CodingWorkspaceError('Diese Datei gibt es nicht.', 404)
    return _as_text(found[0], max_bytes)


def _live_sha256(folder, name):
    """The SHA-256 of the file as it is now, or None if it is not there. Larger files than MAX_EDIT_BYTES are never
    MyAI's, so their fingerprint (of the beginning) cannot match one MyAI expects."""
    found = _read_file(folder, name, MAX_EDIT_BYTES)
    return None if found is None else _sha256(found[0])


def _diff(rel, before, after, existed):
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f'a/{rel}' if existed else '/dev/null',
        tofile=f'b/{rel}',
    )
    out = []
    added = removed = 0
    for line in lines:
        if line.startswith('+') and not line.startswith('+++'):
            added += 1
        elif line.startswith('-') and not line.startswith('---'):
            removed += 1
        out.append(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n')
    return ''.join(out), added, removed


def _check_content(content):
    if not isinstance(content, str):
        raise CodingWorkspaceError('Der neue Inhalt muss Text sein.')
    if '\x00' in content:
        raise CodingWorkspaceError('Der neue Inhalt ist kein reiner Text.', 415)
    if len(content.encode('utf-8')) > MAX_EDIT_BYTES:
        raise CodingWorkspaceError('Der neue Inhalt ist zu groß.', 413)


def propose_edit(root, rel_path, new_content):
    """A preview of writing ``new_content`` to ``rel_path``: the diff and the fingerprints before and after.

    Nothing is written. The proposal is what ``apply_edit`` later needs to write exactly this change.
    """
    root_real = workspace_root(root)
    real = _scoped(root_real, rel_path)
    _check_content(new_content)
    with _pinned_folder(root_real, real) as (folder, name):
        found = _read_file(folder, name, MAX_EDIT_BYTES)
    existed = found is not None
    before = _as_text(found[0], MAX_EDIT_BYTES) if existed else ''
    if existed and before == new_content:
        raise CodingWorkspaceError('Die Datei hat schon diesen Inhalt.')
    rel = _display_path(root_real, real)
    diff, added, removed = _diff(rel, before, new_content, existed)
    return {
        'path': rel,
        'diff': diff,
        'before_sha256': _sha256(found[0]) if existed else None,
        'after_sha256': _sha256(new_content),
        'existed': existed,
        'added_lines': added,
        'removed_lines': removed,
    }


def _conflict(message):
    return CodingWorkspaceError(message, 409)


def _make_temp(folder):
    for _ in range(100):
        temp = f'.myai-edit-{secrets.token_hex(8)}.tmp'
        try:
            return temp, os.open(folder.at(temp), _TEMP_FLAGS, 0o600, dir_fd=folder.fd)
        except FileExistsError:
            continue
    raise CodingWorkspaceError('MyAI konnte die Änderung nicht vorbereiten. Bitte noch einmal versuchen.', 409)


def _write_atomic(folder, name, content, *, expected_sha, mode=None):
    """Writes ``content`` as ``name`` in the open ``folder`` via a temporary file next to it, but only if the file
    still has ``expected_sha`` (None: there must be nothing by that name). A new file never replaces one made in the
    meantime."""
    temp, fd = _make_temp(folder)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(content.encode('utf-8'))
            out.flush()
            if mode is not None and os.chmod in os.supports_fd:
                os.chmod(out.fileno(), mode)
            elif mode is not None:
                os.chmod(folder.at(temp), mode, dir_fd=folder.fd)
            os.fsync(out.fileno())
        if expected_sha is None:
            try:
                os.link(folder.at(temp), folder.at(name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
            except FileExistsError:
                raise _conflict('In der Zwischenzeit ist dort eine Datei entstanden. Bitte die Änderung neu ansehen.')
        else:
            if _live_sha256(folder, name) != expected_sha:
                raise _conflict('Die Datei wurde in der Zwischenzeit verändert. Bitte die Änderung neu ansehen.')
            os.replace(folder.at(temp), folder.at(name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
    finally:
        try:
            os.unlink(folder.at(temp), dir_fd=folder.fd)
        except FileNotFoundError:
            pass


def apply_edit(root, proposal, expected_new_content):
    """Writes the change ``propose_edit`` showed, if the file is still as it was then; returns what to undo."""
    if not isinstance(proposal, dict) or not isinstance(proposal.get('path'), str):
        raise CodingWorkspaceError('Diese Änderung ist unvollständig.')
    root_real = workspace_root(root)
    real = _scoped(root_real, proposal['path'])
    _check_content(expected_new_content)
    after_sha = proposal.get('after_sha256')
    if _sha256(expected_new_content) != after_sha:
        raise CodingWorkspaceError('Der Inhalt passt nicht zur gezeigten Änderung.')
    existed = proposal.get('existed')
    before_sha = proposal.get('before_sha256')
    if existed is not True and existed is not False or (existed and not isinstance(before_sha, str)):
        raise CodingWorkspaceError('Diese Änderung ist unvollständig.')
    with _pinned_folder(root_real, real) as (folder, name):
        if existed:
            found = _read_file(folder, name, MAX_EDIT_BYTES)
            if found is None or _sha256(found[0]) != before_sha:
                raise _conflict('Die Datei wurde in der Zwischenzeit verändert. Bitte die Änderung neu ansehen.')
            before_content, mode = _as_text(found[0], MAX_EDIT_BYTES), found[1]
        else:
            if _present(folder, name):
                raise _conflict('In der Zwischenzeit ist dort eine Datei entstanden. Bitte die Änderung neu ansehen.')
            before_content, mode, before_sha = None, None, None
        _write_atomic(folder, name, expected_new_content, expected_sha=before_sha, mode=mode)
    return EditRecord(
        path=_display_path(root_real, real),
        existed=existed,
        before_content=before_content,
        before_sha256=before_sha,
        after_sha256=after_sha,
    )


def undo_edit(root, record):
    """Takes back one change of MyAI, but only while the file is still exactly as MyAI left it."""
    if not isinstance(record, EditRecord):
        raise CodingWorkspaceError('Diese Änderung lässt sich nicht zurücknehmen.')
    root_real = workspace_root(root)
    real = _scoped(root_real, record.path)
    rel = _display_path(root_real, real)
    with _pinned_folder(root_real, real) as (folder, name):
        found = _read_file(folder, name, MAX_EDIT_BYTES)
        if found is None or _sha256(found[0]) != record.after_sha256:
            raise _conflict('Die Datei wurde danach verändert. MyAI nimmt die Änderung nicht zurück, damit sie bleibt.')
        if not record.existed:
            os.unlink(folder.at(name), dir_fd=folder.fd)
            return {'path': rel, 'removed': True, 'restored': False}
        if not isinstance(record.before_content, str) or _sha256(record.before_content) != record.before_sha256:
            raise CodingWorkspaceError('Der frühere Inhalt dieser Datei fehlt. MyAI nimmt die Änderung nicht zurück.')
        _write_atomic(folder, name, record.before_content, expected_sha=record.after_sha256, mode=found[1])
    return {'path': rel, 'removed': False, 'restored': True}


def _secret_env_name(name):
    upper = name.upper()
    return is_secret_key(name) or upper.startswith(_ENV_SECRET_PREFIXES) or any(w in upper for w in _ENV_SECRET_WORDS)


def _search_path(root_real, raw):
    """The program search path without relative entries and without folders of the project itself."""
    kept = []
    for entry in (raw or '').split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        if Path(os.path.realpath(entry)).is_relative_to(root_real):
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def scoped_env(root_real, source=None):
    """The environment for a command: a short list of harmless variables, none of them secret."""
    source = os.environ if source is None else source
    env = {
        key: value
        for key, value in source.items()
        if (key.upper() in _ENV_KEPT or key.upper().startswith('LC_')) and not _secret_env_name(key)
    }
    env['PATH'] = _search_path(root_real, source.get('PATH', ''))
    env.update(_ENV_FIXED)
    return env


def _refuse_option(args, refused, tool):
    """Refuses the options in ``refused``, also short ones with their value joined (``-cX``) or grouped (``-qc``)."""
    shorts = [opt[1] for opt in refused if len(opt) == 2]
    for arg in args:
        name = arg.split('=', 1)[0]
        joined = not name.startswith('--') and (
            any(name.startswith('-' + short) for short in shorts)
            or (name[1:].isalpha() and any(short in name[1:] for short in shorts))
        )
        if name in refused or joined:
            raise CodingWorkspaceError(f'Diese Einstellung von {tool} ist hier nicht erlaubt: {name}', 403)


def _allow_options(args, flags, valued, tool, *, numbered=None):
    """Lets through only the options in ``flags`` and ``--name=value`` for the names in ``valued`` (with the
    allowed values, or None for any). Every other argument with a leading dash is refused, so unknown, shortened and
    grouped options never reach the program. After ``--`` (if allowed) only file names follow."""
    for arg in args:
        if arg == '--' and '--' in flags:
            return
        if not arg.startswith('-'):
            continue
        name, has_value, value = arg.partition('=')
        allowed = valued.get(name, ()) if has_value else ()
        if (not has_value and arg in flags) or (has_value and value and (allowed is None or value in allowed)):
            continue
        if numbered is not None and numbered.fullmatch(arg):
            continue
        raise CodingWorkspaceError(f'Diese Einstellung von {tool} ist hier nicht erlaubt: {name}', 403)


def _check_path_args(args):
    for arg in args:
        value = arg.split('=', 1)[1] if arg.startswith('-') and '=' in arg else arg
        if value.startswith(('/', '~')) or PureWindowsPath(value).drive or '..' in value.replace('\\', '/').split('/'):
            raise CodingWorkspaceError('Befehle dürfen nur Dateien im Projektordner nennen.', 403)


def _require_project_code(allow_project_code, tool):
    if allow_project_code is not True:
        raise ProjectCodeNotAllowed(
            f'{tool} startet Code aus dem Projekt, mit deinen Rechten auf diesem Gerät. '
            'Das macht MyAI nur, wenn du es ausdrücklich erlaubst.',
            403,
        )


def _check_pytest(args):
    _refuse_option(args, _PYTEST_REFUSED, 'pytest')
    for index, arg in enumerate(args):
        grouped = arg.startswith('-') and not arg.startswith('--') and arg[1:].isalpha() and 'p' in arg[2:]
        if arg.startswith('-p') or grouped:
            plugin = args[index + 1] if arg == '-p' and index + 1 < len(args) else arg[2:]
            if grouped or not plugin.startswith('no:'):
                raise CodingWorkspaceError('Zusätzliche pytest-Erweiterungen sind hier nicht erlaubt.', 403)


def _checked_ruff(args):
    """ruff's arguments after the check: only looking, never fixing or writing, also against the project's
    configuration; the options that make sure of that are added."""
    if args in (['--version'], ['version']):
        return args
    if not args or args[0] not in _RUFF_FLAGS:
        raise CodingWorkspaceError('ruff ist hier nur zum Prüfen erlaubt (check oder format --check).', 403)
    sub, rest = args[0], args[1:]
    _allow_options(rest, _RUFF_FLAGS[sub], _RUFF_VALUED[sub], 'ruff')
    if sub == 'format' and not ('--check' in rest or '--diff' in rest):
        raise CodingWorkspaceError('ruff format ist hier nur mit --check oder --diff erlaubt.', 403)
    return [sub, *(opt for opt in _RUFF_ALWAYS[sub] if opt not in rest), *rest]


def _check_git_layout(args):
    """``--format`` and ``--pretty``: only Git's own layouts or a written-out one, never one that checks a
    signature."""
    for arg in args:
        if arg == '--':
            return
        name, has_value, value = arg.partition('=')
        if name not in ('--format', '--pretty') or not has_value:
            continue
        if _GIT_SIGNATURE.search(value):
            raise CodingWorkspaceError(
                'Angaben mit %G prüfen Unterschriften und starten dafür ein Programm. Das ist hier nicht erlaubt.', 403
            )
        if not (value in _GIT_LAYOUTS or value.startswith(('format:', 'tformat:')) or '%' in value):
            raise CodingWorkspaceError(
                'Diese Ausgabeform von Git ist hier nicht erlaubt: nur die eingebauten wie oneline oder fuller, '
                'oder eine ausgeschriebene mit format:.',
                403,
            )


def _checked_command(argv, *, allow_project_code=False):
    """The command after the allowlist check, with the safety options added; the program name still bare."""
    program, args = argv[0], list(argv[1:])
    _check_path_args(args)
    if program == 'git':
        if not args or args[0] not in _GIT_READ_ONLY:
            raise CodingWorkspaceError('Git ist hier nur zum Ansehen erlaubt: status, diff, log oder show.', 403)
        _allow_options(args[1:], _GIT_FLAGS, _GIT_VALUED, 'git', numbered=_GIT_NUMBERED)
        _check_git_layout(args[1:])
        extra = ['--no-ext-diff', '--no-textconv'] if args[0] in ('diff', 'show', 'log') else []
        if args[0] in ('show', 'log'):
            extra.append('--no-notes')  # a note may hold any object of the repository
        # Looking into a submodule's files would start Git there, with that folder's own configuration.
        if args[0] in ('status', 'diff'):
            extra.append('--ignore-submodules=dirty')
        return ['git', *_GIT_SAFETY, args[0], *extra, *args[1:]]
    if program == 'pytest':
        _require_project_code(allow_project_code, 'pytest')
        _check_pytest(args)
        return ['pytest', *args]
    if program == 'ruff':
        return ['ruff', *_checked_ruff(args)]
    if program == 'node':
        if args in (['--version'], ['-v']):
            return ['node', *args]
        if not args or args[0] != '--test' or any(arg.startswith('-') for arg in args[1:]):
            raise CodingWorkspaceError('node ist hier nur für --version oder --test mit Dateien erlaubt.', 403)
        _require_project_code(allow_project_code, 'node --test')
        return ['node', *args]
    if program in ('python', 'python3'):
        if args in (['--version'], ['-V']):
            return [program, *args]
        rest = args[1:] if args[:1] == ['-I'] else args
        if len(rest) >= 2 and rest[0] == '-m' and rest[1] in ('pytest', 'ruff'):
            module, tool_args = rest[1], rest[2:]
            if module == 'pytest':
                _require_project_code(allow_project_code, 'pytest')
                _check_pytest(tool_args)
            else:
                tool_args = _checked_ruff(tool_args)
            # -I: only the installed module, never a file of the same name in the project folder; no user site, no
            # PYTHON* variables. -B in place of PYTHONDONTWRITEBYTECODE, which -I ignores.
            return [program, '-I', '-B', '-m', module, *tool_args]
        raise CodingWorkspaceError('Python ist hier nur für -m pytest, -m ruff oder --version erlaubt.', 403)
    raise CodingWorkspaceError(f'Das Programm „{program}“ darf MyAI hier nicht ausführen.', 403)


_starting = threading.local()


@contextmanager
def _start_approved(argv, folder):
    """While this block runs, ``audit_coding_process`` lets this thread start exactly ``argv`` in ``folder``."""
    _starting.approved = (list(argv), folder)
    try:
        yield
    finally:
        _starting.approved = None


def audit_coding_process(args):
    """For ``myai.app.guard``: True for exactly the program MyAI is starting here right now in this thread, False
    when none is being started; anything else while one is being started is refused."""
    approved = getattr(_starting, 'approved', None)
    if approved is None:
        return False
    executable, argv, cwd, _env = args
    wanted, folder = approved
    if executable != wanted[0] or list(argv or ()) != wanted or cwd != folder:
        raise PermissionError('Nur der geprüfte Befehl im Projektordner ist erlaubt.')
    return True


def _git_elsewhere():
    return CodingWorkspaceError(
        'Die Git-Verwaltung dieses Ordners zeigt an einen anderen Ort. Dort führt MyAI Git nicht aus.', 403
    )


def _require_repository(root_real):
    """The project folder must itself be the top of a repository whose data all lies in its own ``.git`` folder."""
    git_dir = root_real / '.git'
    if not os.path.lexists(git_dir):
        raise CodingWorkspaceError(
            'Git geht nur, wenn der Projektordner selbst die oberste Ebene eines Git-Projekts ist.', 409
        )
    # A link, or a „.git“ file that names a folder somewhere else.
    if Path(os.path.realpath(git_dir)) != git_dir or not git_dir.is_dir():
        raise _git_elsewhere()
    indirections = ('commondir', 'objects/info/alternates', 'objects/info/http-alternates')
    if any(os.path.lexists(git_dir / name) for name in indirections):
        raise _git_elsewhere()

    def unreadable(error):
        raise error

    for current, dirs, names in os.walk(git_dir, onerror=unreadable):
        if Path(current) == git_dir and 'hooks' in dirs:
            dirs.remove('hooks')  # switched off anyway
        if any(os.path.islink(os.path.join(current, name)) for name in (*dirs, *names)):
            raise _git_elsewhere()
    # GIT_CEILING_DIRECTORIES is a list: a folder above with the separator in its name could not be named in it.
    if os.pathsep in str(root_real.parent):
        raise CodingWorkspaceError(
            f'Git geht hier nicht: Ein Ordner über dem Projekt hat „{os.pathsep}“ im Namen.', 409
        )


def _ask_git(executable, root_real, env, args):
    """Runs Git to learn something about the project before the command itself."""
    argv = [executable, *_GIT_SAFETY, *args]
    try:
        with _start_approved(argv, str(root_real)):
            return subprocess.run(
                argv,
                cwd=str(root_real),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
                check=False,
            )
    except subprocess.TimeoutExpired:
        raise CodingWorkspaceError('Git antwortet bei diesem Projekt nicht.', 409) from None


def _git_filters_off(ask):
    """``-c`` settings that empty every filter the project's own Git configuration names (also in files it
    includes). Git would run its ``clean`` or ``process`` program just to see whether a file changed."""
    found = ask(['config', '--includes', '--show-scope', '--null', '--name-only', '--get-regexp', r'^filter\.'])
    if found.returncode not in (0, 1):  # 1: there are none
        raise CodingWorkspaceError('Git kann die Einstellungen dieses Projekts nicht lesen.', 409)
    fields = os.fsdecode(found.stdout).split('\0')
    names = {
        key[len('filter.') : key.rindex('.')]
        for scope, key in zip(fields[::2], fields[1::2], strict=False)
        if scope in ('local', 'worktree') and key.count('.') >= 2
    }
    if any('=' in name for name in names):  # "-c name=value" could not name such a filter
        raise CodingWorkspaceError('Ein Filter in den Git-Einstellungen lässt sich nicht sicher abschalten.', 403)
    return [
        part
        for name in sorted(names)
        for setting in ('clean=', 'smudge=', 'process=', 'required=false')
        for part in ('-c', f'filter.{name}.{setting}')
    ]


def _commit_id(ask, name):
    """The full id of the commit ``name`` stands for, or None if it is none (also for a file or a folder's id) or one
    of the notes: their diffs print what a note holds under a name no filter knows."""
    found = ask(['rev-parse', '--verify', '--quiet', '--end-of-options', f'{name}^{{commit}}'])
    text = os.fsdecode(found.stdout).strip()
    if found.returncode != 0 or not _GIT_ID.fullmatch(text):
        return None
    notes = ask(['for-each-ref', '--count=1', '--contains', text, 'refs/notes'])
    return None if notes.returncode != 0 or notes.stdout.strip() else text


def _revision(ask, text):
    """A commit, ``^commit`` or range, written with full commit ids; None if ``text`` names none."""
    for dots in ('...', '..'):
        if dots in text:
            ids = [_commit_id(ask, side or 'HEAD') for side in text.split(dots, 1)]
            return dots.join(ids) if all(ids) else None
    mark = '^' if text.startswith('^') else ''
    found = _commit_id(ask, text[len(mark) :])
    return mark + found if found else None


def _refuse_private_git_path(path):
    if path.startswith(':') or '\\' in path:  # pathspec magic could point anywhere in the repository
        raise CodingWorkspaceError('Diese Dateiangabe ist hier nicht erlaubt.', 403)
    _refuse_private([part for part in path.split('/') if part not in ('', '.')])


def _contained_git(ask, root_real, sub, args):
    """The arguments of git status, diff, log or show in a form that prints no private file: revisions are commits,
    written as their full ids, one file of a commit (``show commit:path``) only by a harmless path, everything else is
    a path behind ``--``, and diffs leave the private names out."""
    options, revisions, blobs, paths = [], [], [], []
    rest = iter(args)
    for arg in rest:
        if arg == '--':
            paths.extend(rest)
        elif arg.startswith('-'):
            options.append(arg)
            if arg == '-n':
                number = next(rest, '')
                if not number.isdecimal():
                    raise CodingWorkspaceError('Nach -n muss bei Git eine Zahl stehen.')
                options.append(number)
        elif paths or sub == 'status':
            paths.append(arg)
        elif ':' in arg:
            revision, path = arg.split(':', 1)
            commit = _commit_id(ask, revision) if revision and sub == 'show' else None
            if commit is None:
                raise CodingWorkspaceError('Eine einzelne Datei zeigt Git hier nur mit show Stand:Datei.', 403)
            _refuse_private_git_path(path)
            blobs.append(f'{commit}:{path}')
        elif found := _revision(ask, arg):
            revisions.append(found)
        elif os.path.lexists(root_real / arg):
            paths.append(arg)
        else:
            raise CodingWorkspaceError('Git kennt diesen Stand oder diese Datei nicht.', 404)
    for path in paths:
        _refuse_private_git_path(path)
    if sub == 'status':  # names only
        return [*options, '--', *paths]
    if sub == 'show':
        if '--all' in options:  # a tag may name a file's content directly
            raise CodingWorkspaceError('git show --all ist hier nicht erlaubt.', 403)
        if blobs and not revisions:  # exactly these files, no diff
            return [*options, *blobs, '--', *paths]
        if not revisions:
            head = _commit_id(ask, 'HEAD')
            if head is None:
                raise CodingWorkspaceError('Dieses Projekt hat noch keinen gespeicherten Stand.', 404)
            revisions.append(head)
    if sub == 'log':  # --all would walk the notes too; an --exclude holds only up to the next --all
        options = [part for arg in options for part in (('--exclude=refs/notes/*', arg) if arg == '--all' else (arg,))]
    # Leaving names out must not leave out the commits that only touched them.
    whole = ['--full-history', '--sparse'] if sub != 'diff' and not paths else []
    return [*options, *whole, *revisions, *blobs, '--', *paths, *_GIT_HIDDEN]


class _Capture:
    """Reads a stream to its end but keeps only its beginning and its end, so endless output cannot fill memory."""

    def __init__(self, stream, limit):
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0
        self.limit = limit
        self.thread = threading.Thread(target=self._read, args=(stream,), daemon=True)
        self.thread.start()

    def _read(self, stream):
        try:
            while chunk := stream.read(65536):
                self.total += len(chunk)
                room = self.limit - len(self.head)
                if room > 0:
                    self.head += chunk[:room]
                    chunk = chunk[room:]
                if chunk:
                    self.tail += chunk
                    del self.tail[: max(0, len(self.tail) - self.limit)]
        except (OSError, ValueError):
            pass

    def text(self, limit):
        self.thread.join(READER_JOIN_SECONDS)
        head = bytes(self.head).decode('utf-8', 'replace')
        tail = bytes(self.tail).decode('utf-8', 'replace')
        if self.total > len(self.head) + len(self.tail):
            head += CLIP_HINT
        return clip(without_secrets(head + tail), limit)


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill_tree(proc):
    """Ends the command with everything it started: first asks politely, after a short grace it kills."""
    if os.name == 'nt':
        argv = ['taskkill', '/T', '/F', '/PID', str(proc.pid)]
        with _start_approved(argv, None):
            subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        proc.kill()
        return
    pgid = proc.pid
    if not _group_alive(pgid):
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    end = time.monotonic() + KILL_GRACE_SECONDS
    while time.monotonic() < end:
        if proc.poll() is not None and not _group_alive(pgid):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_command_scoped(root, argv, *, timeout_seconds=30, max_output=32_000, allow_project_code=False):
    """Runs one checking command in the project folder, without a shell, and ends its whole process tree in time.

    Tests (pytest, python -m pytest, node --test) run the project's code with the person's rights and are refused
    unless ``allow_project_code`` is True: only set it when the person agreed to run this project's tests.

    Returns ``{argv, exit_code, timed_out, stdout, stderr, duration_ms}``; output is shortened and without secrets.
    """
    root_real = workspace_root(root)
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(arg, str) for arg in argv):
        raise CodingWorkspaceError('Ein Befehl ist eine Liste aus Programmname und Angaben, kein Text für eine Shell.')
    if any('\x00' in arg or len(arg) > 4096 for arg in argv) or len(argv) > 200:
        raise CodingWorkspaceError('Dieser Befehl ist nicht erlaubt.')
    if '/' in argv[0] or '\\' in argv[0]:
        raise CodingWorkspaceError('Bitte nur den Namen des Programms angeben, ohne Pfad.', 403)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        raise CodingWorkspaceError('Die Zeitgrenze muss eine Zahl sein.')
    if not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS:
        raise CodingWorkspaceError(f'Die Zeitgrenze muss zwischen 0 und {MAX_TIMEOUT_SECONDS} Sekunden liegen.')
    if not isinstance(max_output, int) or isinstance(max_output, bool) or not 0 < max_output <= MAX_OUTPUT_CHARS:
        raise CodingWorkspaceError(f'Die Ausgabe darf 1 bis {MAX_OUTPUT_CHARS} Zeichen lang sein.')
    command = _checked_command(list(argv), allow_project_code=allow_project_code)
    env = scoped_env(root_real)
    executable = shutil.which(command[0], path=env['PATH'])
    if not executable:
        raise CodingWorkspaceError(f'Das Programm „{command[0]}“ ist auf diesem Gerät nicht installiert.', 404)
    options = (
        {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == 'nt'
        else {'start_new_session': True, 'close_fds': True}
    )
    if command[0] == 'git':
        _require_repository(root_real)
        env.update(_GIT_ENV)
        env['GIT_WORK_TREE'] = str(root_real)  # not a folder elsewhere named by core.worktree
        env['GIT_CEILING_DIRECTORIES'] = str(root_real.parent)  # never a repository further up
        ask = partial(_ask_git, executable, root_real, env)
        args = list(argv[2:])
        before = command[1 : len(command) - len(args)]  # the safety settings, the subcommand and its fixed options
        command = ['git', *_git_filters_off(ask), *before, *_contained_git(ask, root_real, argv[1], args)]
    full = [executable, *command[1:]]
    started = time.monotonic()
    with _start_approved(full, str(root_real)):
        proc = subprocess.Popen(
            full,
            cwd=str(root_real),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **options,
        )
    out = _Capture(proc.stdout, max_output)
    err = _Capture(proc.stderr, max_output)
    timed_out = False
    try:
        proc.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        # Also after a normal end: whatever the command left running in its group is ended with it.
        _kill_tree(proc)
        proc.wait()
    duration_ms = int((time.monotonic() - started) * 1000)
    stdout, stderr = out.text(max_output), err.text(max_output)
    for stream in (proc.stdout, proc.stderr):
        try:
            stream.close()
        except OSError:
            pass
    return {
        'argv': list(argv),
        'exit_code': proc.returncode,
        'timed_out': timed_out,
        'stdout': stdout,
        'stderr': stderr,
        'duration_ms': duration_ms,
    }
