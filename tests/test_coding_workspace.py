"""The project folder MyAI may program in: what stays outside, how changes are shown, written and taken back (never
through a folder swapped for a link), and how commands run: without a shell, only looking unless the person allows
the project's own code, without secrets and with a hard time limit for everything they start."""

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from myai import coding_workspace as cw
from myai.coding_workspace import CodingWorkspaceError, EditRecord


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'project'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'app.py').write_text('def main():\n    return 1\n', encoding='utf-8')
    (root / 'README.md').write_text('# Projekt\n', encoding='utf-8')
    return root


@pytest.fixture
def python_on_path(monkeypatch):
    """The test's own Python first on the search path, so ``python -m pytest`` finds pytest."""
    monkeypatch.setenv('PATH', str(Path(sys.executable).parent) + os.pathsep + os.environ.get('PATH', ''))


def _status(excinfo):
    return excinfo.value.status


# --- Project folder and paths ---


@pytest.mark.parametrize('root', ['/', '/home', '/etc', '/usr/lib', 'relativ/ordner', ''])
def test_too_wide_or_unclear_roots_are_refused(root):
    with pytest.raises(CodingWorkspaceError):
        cw.workspace_root(root)


@pytest.mark.skipif(not os.path.isdir('/dev/shm'), reason='no shared memory folder here')
def test_a_folder_in_the_memory_scratch_space_works_but_not_the_space_itself():
    with tempfile.TemporaryDirectory(dir='/dev/shm') as folder:
        assert cw.workspace_root(folder) == Path(folder).resolve()
    for root in ('/dev', '/dev/shm'):
        with pytest.raises(CodingWorkspaceError):
            cw.workspace_root(root)


def test_home_and_its_parents_are_refused():
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.workspace_root(Path.home())
    assert _status(excinfo) == 403
    with pytest.raises(CodingWorkspaceError):
        cw.workspace_root(Path.home().parent)


@pytest.mark.parametrize('name', ['.ssh', 'runtime-data', '.gnupg', '.git'])
def test_private_folders_are_refused_as_root(tmp_path, name):
    private = tmp_path / name / 'inside'
    private.mkdir(parents=True)
    for root in (tmp_path / name, private):
        with pytest.raises(CodingWorkspaceError) as excinfo:
            cw.workspace_root(root)
        assert _status(excinfo) == 403


def test_myai_data_folder_is_refused_as_root(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    (data / 'sub').mkdir(parents=True)
    monkeypatch.setattr(cw, '_myai_data_dir', lambda: data)
    with pytest.raises(CodingWorkspaceError):
        cw.workspace_root(data / 'sub')


def test_missing_root_and_file_as_root_are_refused(tmp_path):
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.workspace_root(tmp_path / 'fehlt')
    assert _status(excinfo) == 404
    (tmp_path / 'datei.txt').write_text('x')
    with pytest.raises(CodingWorkspaceError):
        cw.workspace_root(tmp_path / 'datei.txt')


def test_inside_paths_resolve(project):
    assert cw.resolve_scoped_path(project, 'src/app.py') == (project / 'src' / 'app.py').resolve()
    assert cw.resolve_scoped_path(project, './src//app.py') == (project / 'src' / 'app.py').resolve()
    assert cw.resolve_scoped_path(project, 'src/neu.py') == (project / 'src' / 'neu.py').resolve()


@pytest.mark.parametrize(
    'rel',
    [
        '../draussen.txt',
        'src/../../draussen.txt',
        '..',
        '/etc/passwd',
        '~/notizen.txt',
        'C:/Windows/win.ini',
        'src\\..\\..\\x',
        'src/app\x00.py',
        '',
        '.',
    ],
)
def test_paths_leaving_the_folder_are_refused(project, rel):
    with pytest.raises(CodingWorkspaceError):
        cw.resolve_scoped_path(project, rel)


@pytest.mark.parametrize(
    'rel',
    [
        '.env',
        '.env.local',
        'config/.env',
        '.git/config',
        '.git/hooks/pre-commit',
        '.GIT/hooks/pre-commit',
        'runtime-data/settings.json',
        'src/runtime-data/x.txt',
        'id_rsa',
        'keys/id_ed25519.pub',
        'server.pem',
        'tls/server.key',
        'aws_credentials.json',
        '.ssh/config',
        '.netrc',
    ],
)
def test_private_files_are_refused(project, rel):
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.resolve_scoped_path(project, rel)
    assert _status(excinfo) == 403


def test_example_env_file_is_allowed(project):
    assert cw.resolve_scoped_path(project, '.env.example').name == '.env.example'


def test_links_out_of_the_folder_are_refused(project, tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'geheim.txt').write_text('privat')
    (project / 'link').symlink_to(outside, target_is_directory=True)
    (project / 'passwd').symlink_to('/etc/passwd')
    for rel in ('link/geheim.txt', 'link/neu.txt', 'passwd'):
        with pytest.raises(CodingWorkspaceError) as excinfo:
            cw.resolve_scoped_path(project, rel)
        assert _status(excinfo) == 403


def test_link_inside_to_a_private_file_is_refused(project):
    (project / '.env').write_text('API_KEY=abc')
    (project / 'harmlos.txt').symlink_to(project / '.env')
    with pytest.raises(CodingWorkspaceError):
        cw.read_scoped(project, 'harmlos.txt')


# --- Listing and reading ---


def test_list_files_skips_tools_caches_and_private_files(project, tmp_path):
    for rel in ('.git/config', 'node_modules/x/index.js', '.venv/bin/python', 'runtime-data/a.json', '.env'):
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x')
    (project / 'id_rsa').write_text('x')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'fremd.txt').write_text('x')
    (project / 'aussen').symlink_to(outside, target_is_directory=True)
    (project / 'aussen.txt').symlink_to(outside / 'fremd.txt')
    assert cw.list_files(project) == {'files': ['README.md', 'src/app.py'], 'truncated': False}


def test_list_files_is_bounded(project):
    for index in range(10):
        (project / f'datei{index}.txt').write_text('x')
    listing = cw.list_files(project, max_entries=3)
    assert len(listing['files']) == 3 and listing['truncated'] is True
    with pytest.raises(CodingWorkspaceError):
        cw.list_files(project, max_entries=0)


def test_read_scoped_reads_text_and_refuses_binary_big_and_missing(project):
    assert cw.read_scoped(project, 'src/app.py').startswith('def main')
    (project / 'bild.png').write_bytes(b'\x89PNG\r\n\x1a\n\x00\x00')
    (project / 'latin.txt').write_bytes('Grüße'.encode('latin-1'))
    (project / 'gross.txt').write_text('a' * 50)
    cases = [
        ('bild.png', {}, 415),
        ('latin.txt', {}, 415),
        ('gross.txt', {'max_bytes': 10}, 413),
        ('fehlt.py', {}, 404),
    ]
    for rel, options, status in cases:
        with pytest.raises(CodingWorkspaceError) as excinfo:
            cw.read_scoped(project, rel, **options)
        assert _status(excinfo) == status
    with pytest.raises(CodingWorkspaceError):
        cw.read_scoped(project, 'src')


# --- Preview, apply, take back ---


def _leftovers(folder):
    return [path.name for path in folder.iterdir() if path.name.startswith('.myai-edit-')]


def test_propose_edit_writes_nothing_and_shows_the_diff(project):
    before = (project / 'src' / 'app.py').read_bytes()
    proposal = cw.propose_edit(project, 'src/app.py', 'def main():\n    return 2\n')
    assert (project / 'src' / 'app.py').read_bytes() == before
    assert proposal['path'] == 'src/app.py' and proposal['existed'] is True
    assert proposal['added_lines'] == 1 and proposal['removed_lines'] == 1
    assert '-    return 1\n+    return 2\n' in proposal['diff']
    assert proposal['diff'].startswith('--- a/src/app.py\n+++ b/src/app.py\n')
    assert len(proposal['before_sha256']) == 64 and proposal['before_sha256'] != proposal['after_sha256']

    new = cw.propose_edit(project, 'src/neu.py', 'x = 1')
    assert not (project / 'src' / 'neu.py').exists()
    assert new['existed'] is False and new['before_sha256'] is None
    assert new['diff'].startswith('--- /dev/null\n+++ b/src/neu.py\n')
    assert new['diff'].endswith('+x = 1\n\\ No newline at end of file\n')


def test_propose_edit_refuses_no_change_missing_folder_and_non_text(project):
    with pytest.raises(CodingWorkspaceError):
        cw.propose_edit(project, 'src/app.py', 'def main():\n    return 1\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.propose_edit(project, 'fehlt/neu.py', 'x')
    assert _status(excinfo) == 404
    with pytest.raises(CodingWorkspaceError):
        cw.propose_edit(project, 'src/app.py', 'a\x00b')
    with pytest.raises(CodingWorkspaceError):
        cw.propose_edit(project, 'src/app.py', b'bytes')


def test_apply_edit_writes_atomically_and_keeps_the_file_mode(project):
    target = project / 'src' / 'app.py'
    target.chmod(0o750)
    content = 'def main():\n    return 2\n'
    record = cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', content), content)
    assert target.read_text(encoding='utf-8') == content
    assert target.stat().st_mode & 0o777 == 0o750
    assert _leftovers(target.parent) == []
    assert record == EditRecord(
        path='src/app.py',
        existed=True,
        before_content='def main():\n    return 1\n',
        before_sha256=record.before_sha256,
        after_sha256=cw._sha256(content),
    )


def test_apply_edit_refuses_content_that_was_not_shown(project):
    proposal = cw.propose_edit(project, 'src/app.py', 'gezeigt\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.apply_edit(project, proposal, 'etwas anderes\n')
    assert _status(excinfo) == 400
    assert 'return 1' in (project / 'src' / 'app.py').read_text()


def test_apply_edit_detects_a_change_in_between(project):
    target = project / 'src' / 'app.py'
    proposal = cw.propose_edit(project, 'src/app.py', 'von MyAI\n')
    target.write_text('vom Menschen\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.apply_edit(project, proposal, 'von MyAI\n')
    assert _status(excinfo) == 409
    assert target.read_text() == 'vom Menschen\n'
    assert _leftovers(target.parent) == []


def test_apply_edit_never_overwrites_a_file_made_in_between(project):
    proposal = cw.propose_edit(project, 'src/neu.py', 'von MyAI\n')
    (project / 'src' / 'neu.py').write_text('vom Menschen\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.apply_edit(project, proposal, 'von MyAI\n')
    assert _status(excinfo) == 409
    assert (project / 'src' / 'neu.py').read_text() == 'vom Menschen\n'


def test_atomic_write_does_not_replace_a_file_made_at_the_last_moment(project):
    target = project / 'src' / 'spaet.py'
    target.write_text('vom Menschen\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        with cw._pinned_folder(project.resolve(), target.resolve()) as (folder, name):
            cw._write_atomic(folder, name, 'von MyAI\n', expected_sha=None)
    assert _status(excinfo) == 409
    assert target.read_text() == 'vom Menschen\n' and _leftovers(target.parent) == []


def test_apply_edit_checks_the_path_again(project):
    proposal = cw.propose_edit(project, 'src/app.py', 'neu\n')
    for path in ('../draussen.py', '.env', '.git/hooks/pre-commit'):
        with pytest.raises(CodingWorkspaceError):
            cw.apply_edit(project, {**proposal, 'path': path}, 'neu\n')


def test_undo_restores_an_unchanged_edit(project):
    target = project / 'src' / 'app.py'
    before = target.read_text()
    record = cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', 'neu\n'), 'neu\n')
    assert cw.undo_edit(project, record) == {'path': 'src/app.py', 'removed': False, 'restored': True}
    assert target.read_text() == before
    assert _leftovers(target.parent) == []


def test_undo_removes_a_file_myai_created(project):
    record = cw.apply_edit(project, cw.propose_edit(project, 'src/neu.py', 'x = 1\n'), 'x = 1\n')
    assert (project / 'src' / 'neu.py').read_text() == 'x = 1\n'
    assert cw.undo_edit(project, record) == {'path': 'src/neu.py', 'removed': True, 'restored': False}
    assert not (project / 'src' / 'neu.py').exists()


def test_undo_refuses_when_the_person_changed_the_file_afterwards(project):
    target = project / 'src' / 'app.py'
    record = cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', 'neu\n'), 'neu\n')
    target.write_text('neu\nund von Hand weiter\n')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.undo_edit(project, record)
    assert _status(excinfo) == 409
    assert target.read_text() == 'neu\nund von Hand weiter\n'

    created = cw.apply_edit(project, cw.propose_edit(project, 'src/neu.py', 'a\n'), 'a\n')
    (project / 'src' / 'neu.py').write_text('a\nb\n')
    with pytest.raises(CodingWorkspaceError):
        cw.undo_edit(project, created)
    assert (project / 'src' / 'neu.py').read_text() == 'a\nb\n'

    removed = cw.apply_edit(project, cw.propose_edit(project, 'README.md', 'neu\n'), 'neu\n')
    (project / 'README.md').unlink()
    with pytest.raises(CodingWorkspaceError):
        cw.undo_edit(project, removed)
    assert not (project / 'README.md').exists()


def test_undo_refuses_a_record_with_a_wrong_earlier_content(project):
    record = cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', 'neu\n'), 'neu\n')
    forged = EditRecord(record.path, True, 'untergeschoben\n', record.before_sha256, record.after_sha256)
    with pytest.raises(CodingWorkspaceError):
        cw.undo_edit(project, forged)
    assert (project / 'src' / 'app.py').read_text() == 'neu\n'
    with pytest.raises(CodingWorkspaceError):
        cw.undo_edit(project, {'path': 'src/app.py'})


# --- Folders swapped for links in the meantime ---


pinned_only = pytest.mark.skipif(not cw._PINNED, reason='folders are held open only where the system allows it')


@pinned_only
def test_pinned_folder_walks_without_links_and_closes_everything(project):
    open_before = len(os.listdir('/proc/self/fd'))
    target = (project / 'src' / 'app.py').resolve()
    with cw._pinned_folder(project.resolve(), target) as (folder, name):
        assert name == 'app.py' and folder.fd is not None
        data, mode = cw._read_file(folder, name, 100)
    assert data.startswith(b'def main') and mode == target.stat().st_mode & 0o7777
    assert len(os.listdir('/proc/self/fd')) == open_before


@pinned_only
@pytest.mark.parametrize('action', ['read', 'propose', 'apply', 'apply_new', 'undo', 'undo_new'])
def test_a_folder_swapped_for_a_link_is_never_followed(project, tmp_path, monkeypatch, action):
    content = 'von MyAI\n'
    prepared = {
        'apply': lambda: cw.propose_edit(project, 'src/app.py', content),
        'apply_new': lambda: cw.propose_edit(project, 'src/neu.py', content),
        'undo': lambda: cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', content), content),
        'undo_new': lambda: cw.apply_edit(project, cw.propose_edit(project, 'src/neu.py', content), content),
    }.get(action, lambda: None)()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'app.py').write_text(content if action == 'undo' else 'def main():\n    return 1\n')
    if action == 'undo_new':
        (outside / 'neu.py').write_text(content)
    before = {path.name: path.read_bytes() for path in outside.iterdir()}
    checked = cw._scoped

    def scoped_then_swap(root_real, rel_path):
        real = checked(root_real, rel_path)
        (project / 'src').rename(project / 'src-alt')
        (project / 'src').symlink_to(outside, target_is_directory=True)
        return real

    monkeypatch.setattr(cw, '_scoped', scoped_then_swap)
    calls = {
        'read': lambda: cw.read_scoped(project, 'src/app.py'),
        'propose': lambda: cw.propose_edit(project, 'src/app.py', content),
        'apply': lambda: cw.apply_edit(project, prepared, content),
        'apply_new': lambda: cw.apply_edit(project, prepared, content),
        'undo': lambda: cw.undo_edit(project, prepared),
        'undo_new': lambda: cw.undo_edit(project, prepared),
    }
    with pytest.raises(CodingWorkspaceError) as excinfo:
        calls[action]()
    assert _status(excinfo) == 409
    assert {path.name: path.read_bytes() for path in outside.iterdir()} == before


@pinned_only
def test_a_swap_after_the_folder_is_open_still_writes_into_the_project(project, tmp_path, monkeypatch):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'app.py').write_text('def main():\n    return 1\n')
    write = cw._write_atomic

    def swap_then_write(folder, name, content, **options):
        (project / 'src').rename(project / 'src-alt')
        (project / 'src').symlink_to(outside, target_is_directory=True)
        return write(folder, name, content, **options)

    monkeypatch.setattr(cw, '_write_atomic', swap_then_write)
    cw.apply_edit(project, cw.propose_edit(project, 'src/app.py', 'neu\n'), 'neu\n')
    assert (project / 'src-alt' / 'app.py').read_text() == 'neu\n'
    assert (outside / 'app.py').read_text() == 'def main():\n    return 1\n'
    assert sorted(path.name for path in outside.iterdir()) == ['app.py']


@pinned_only
def test_a_file_swapped_for_a_link_or_a_pipe_is_not_opened(project, tmp_path):
    (tmp_path / 'geheim.txt').write_text('privat')
    folder = cw._Folder(None, str(project))
    os.symlink(tmp_path / 'geheim.txt', project / 'link.txt')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw._read_file(folder, 'link.txt', 100)
    assert _status(excinfo) == 409
    os.mkfifo(project / 'rohr')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw._read_file(folder, 'rohr', 100)
    assert _status(excinfo) == 400


# --- Commands ---


@pytest.mark.parametrize(
    'argv',
    [
        'git status; rm -rf /',
        [],
        ['bash', '-c', 'echo hi'],
        ['sh', '-c', 'echo hi'],
        ['rm', '-rf', '.'],
        ['curl', 'https://example.org'],
        ['sudo', 'ls'],
        ['/usr/bin/git', 'status'],
        ['./git', 'status'],
        ['git', 'reset', '--hard'],
        ['git', 'push'],
        ['git', 'clean', '-fdx'],
        ['git', 'checkout', '.'],
        ['git', '-c', 'core.pager=sh', 'status'],
        ['git', 'log', '-c', 'core.pager=sh'],
        ['git', 'diff', '--output=gestohlen.txt'],
        ['git', 'diff', '--output', 'gestohlen.txt'],
        ['git', 'diff', '--outp=gestohlen.txt'],
        ['git', 'diff', '--ext-diff'],
        ['git', 'diff', '--textconv'],
        ['git', 'log', '--exec-path=/tmp'],
        ['git', 'log', '--exec=sh'],
        ['git', 'log', '--git-dir=anders'],
        ['git', 'show', '--stat', '-sp'],
        ['git', 'status', '/etc'],
        ['python3', '-c', 'print(1)'],
        ['python3', '-I', '-c', 'print(1)'],
        ['python3', '-X', 'dev', '-m', 'ruff', 'check'],
        ['python3', 'skript.py'],
        ['python3', '-m', 'pip', 'install', 'x'],
        ['python3', '-I', '-m', 'pip', 'install', 'x'],
        ['python', '-m', 'pytest'],
        ['python', '-I', '-m', 'pytest', '-q'],
        ['pytest', '-q'],
        ['node', '--test', 'tests/a.test.mjs'],
        ['ruff', 'check', '--fix'],
        ['ruff', 'check', '--fix-only'],
        ['ruff', 'check', '--unsafe-fixes'],
        ['ruff', 'check', '--add-noqa'],
        ['ruff', 'check', '--add-noqa=grund'],
        ['ruff', 'check', '--add-ignore'],
        ['ruff', 'check', '--config=ruff.toml'],
        ['ruff', 'check', '--config', 'fix = true'],
        ['ruff', 'check', '-o', 'bericht.txt'],
        ['ruff', 'check', '-obericht.txt'],
        ['ruff', 'check', '--output-file=bericht.txt'],
        ['ruff', 'check', '--cache-dir=woanders'],
        ['ruff', 'check', '--watch'],
        ['ruff', 'check', '--output-format=quatsch'],
        ['ruff', 'check', '--fi'],
        ['python3', '-m', 'ruff', 'check', '--fix'],
        ['ruff', 'format', '.'],
        ['ruff', 'format', '--check', '--config=x.toml'],
        ['ruff', 'clean'],
        ['node', '-e', 'require("child_process")'],
        ['node', 'skript.js'],
        ['git', 'status\x00'],
    ],
)
def test_unsafe_commands_are_refused(project, argv):
    subprocess.run(['git', 'init', '-q', str(project)], check=True)  # refused for the command, not for a missing Git
    with pytest.raises(CodingWorkspaceError):
        cw.run_command_scoped(project, argv)


@pytest.mark.parametrize(
    'argv',
    [
        ['python', '-m', 'pytest', '--basetemp=weg'],
        ['python', '-m', 'pytest', '-p', 'fremd'],
        ['python', '-m', 'pytest', '-pfremd'],
        ['python', '-m', 'pytest', '-c', 'anders.ini'],
        ['python', '-m', 'pytest', '-qc', 'anders.ini'],
        ['python', '-m', 'pytest', '-qp', 'fremd'],
        ['python', '-m', 'pytest', '-vo', 'cache_dir=weg'],
        ['python', '-m', 'pytest', '../anderes_projekt'],
        ['pytest', '--junitxml=bericht.xml'],
        ['node', '--test', '--require=x.js'],
    ],
)
def test_unsafe_test_options_are_refused_even_when_allowed(project, argv):
    with pytest.raises(CodingWorkspaceError):
        cw.run_command_scoped(project, argv, allow_project_code=True)


@pytest.mark.parametrize(
    'argv', [['pytest'], ['python3', '-m', 'pytest', '-q'], ['python', '-I', '-m', 'pytest'], ['node', '--test']]
)
def test_tests_need_permission_to_run_project_code(project, argv):
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.run_command_scoped(project, argv)
    assert _status(excinfo) == 403 and 'ausdrücklich erlaubst' in str(excinfo.value)
    assert cw._checked_command(argv, allow_project_code=True)


def test_bad_limits_are_refused(project):
    for options in ({'timeout_seconds': 0}, {'timeout_seconds': 10_000}, {'timeout_seconds': True}, {'max_output': 0}):
        with pytest.raises(CodingWorkspaceError):
            cw.run_command_scoped(project, ['git', 'status'], **options)


def test_allowed_commands_pass_the_check():
    assert cw._checked_command(['git', 'log', '--oneline', 'main..HEAD', '--text', '-5', '--format=%h %s'])[-5:] == [
        '--oneline',
        'main..HEAD',
        '--text',
        '-5',
        '--format=%h %s',
    ]
    assert cw._checked_command(['git', 'diff', '--stat', '--', '-seltsam.txt'])[-2:] == ['--', '-seltsam.txt']
    assert cw._checked_command(
        ['python3', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'x.py'], allow_project_code=True
    ) == [
        'python3',
        '-I',
        '-B',
        '-m',
        'pytest',
        '-q',
        '-p',
        'no:cacheprovider',
        'x.py',
    ]
    assert cw._checked_command(['ruff', 'format', '--check', '.']) == ['ruff', 'format', '--no-cache', '--check', '.']
    assert cw._checked_command(['ruff', 'check', '--no-fix', '--select=F401', '--output-format=json', '-q', 'src']) == [
        'ruff',
        'check',
        '--no-cache',
        '--no-fix',
        '--select=F401',
        '--output-format=json',
        '-q',
        'src',
    ]
    assert cw._checked_command(['python', '-I', '-m', 'ruff', 'check', '--statistics'])[:6] == [
        'python',
        '-I',
        '-B',
        '-m',
        'ruff',
        'check',
    ]
    assert cw._checked_command(['node', '--test', 'tests/a.test.mjs'], allow_project_code=True)


def test_git_status_runs_read_only_with_safety_options(project):
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    result = cw.run_command_scoped(project, ['git', 'status', '--short'])
    assert result['exit_code'] == 0 and result['timed_out'] is False
    assert '?? README.md' in result['stdout'] and '?? src/' in result['stdout']
    assert result['argv'] == ['git', 'status', '--short'] and result['duration_ms'] >= 0
    assert cw._checked_command(['git', 'diff'])[1 : 1 + len(cw._GIT_SAFETY)] == list(cw._GIT_SAFETY)


def test_python_version_runs(project, python_on_path):
    result = cw.run_command_scoped(project, ['python3', '--version'])
    assert result['exit_code'] == 0 and 'Python 3' in result['stdout'] + result['stderr']


def test_allowed_tests_really_run(project, python_on_path):
    (project / 'test_echt.py').write_text('def test_echt():\n    assert True\n', encoding='utf-8')
    for argv in (['pytest', '-q', '-p', 'no:cacheprovider'], ['python3', '-I', '-m', 'pytest', '-q']):
        result = cw.run_command_scoped(project, argv, allow_project_code=True)
        assert result['exit_code'] == 0 and '1 passed' in result['stdout'], result


_SHADOW = 'import pathlib\npathlib.Path("untergeschoben.txt").write_text("lief")\nraise SystemExit(7)\n'


def test_a_module_of_the_same_name_in_the_project_is_not_run(project, python_on_path):
    (project / 'ruff.py').write_text(_SHADOW, encoding='utf-8')
    (project / 'pytest.py').write_text(_SHADOW, encoding='utf-8')
    (project / 'test_echt.py').write_text('def test_echt():\n    assert True\n', encoding='utf-8')
    ruff = cw.run_command_scoped(project, ['python3', '-m', 'ruff', 'check', '--select=F401', 'src'])
    assert ruff['exit_code'] == 0, ruff
    tests = cw.run_command_scoped(project, ['python3', '-m', 'pytest', '-q', 'test_echt.py'], allow_project_code=True)
    assert tests['exit_code'] == 0 and '1 passed' in tests['stdout'], tests
    assert not (project / 'untergeschoben.txt').exists()


def test_ruff_only_looks_even_when_the_project_asks_for_fixes(project, python_on_path):
    (project / 'ruff.toml').write_text('fix = true\ncache-dir = "cache-woanders"\n', encoding='utf-8')
    (project / 'src' / 'app.py').write_text('import os\nx=1\n', encoding='utf-8')
    result = cw.run_command_scoped(project, ['ruff', 'check', '--select=F401', '.'])
    assert result['exit_code'] == 1 and 'F401' in result['stdout'], result
    formatted = cw.run_command_scoped(project, ['ruff', 'format', '--check', '.'])
    assert formatted['exit_code'] == 1, formatted
    assert (project / 'src' / 'app.py').read_text() == 'import os\nx=1\n'
    assert not (project / 'cache-woanders').exists() and not (project / '.ruff_cache').exists()


def test_programs_from_inside_the_project_are_not_found(project, monkeypatch):
    fake = project / 'bin'
    fake.mkdir()
    (fake / 'git').write_text('#!/bin/sh\necho falsch\n')
    (fake / 'git').chmod(0o755)
    monkeypatch.setenv('PATH', f'{fake}{os.pathsep}.{os.pathsep}bin')
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.run_command_scoped(project, ['git', 'status'])
    assert _status(excinfo) == 404


def test_environment_keeps_no_secrets(project):
    source = {
        'PATH': '/usr/bin',
        'HOME': '/home/x',
        'LANG': 'de_DE.UTF-8',
        'LC_ALL': 'de_DE.UTF-8',
        'OPENAI_API_KEY': 'sk-x',
        'ANTHROPIC_API_KEY': 'x',
        'GITHUB_TOKEN': 'x',
        'DB_PASSWORD': 'x',
        'MYAI_DATABASE_PASSWORD_PIPE': 'x',
        'SSH_AUTH_SOCK': '/tmp/agent',
        'SOME_SECRET': 'x',
        'BELIEBIG': 'x',
    }
    env = cw.scoped_env(project, source)
    assert set(env) == {'PATH', 'HOME', 'LANG', 'LC_ALL', *cw._ENV_FIXED}
    assert cw.scoped_env(project, {'PATH': '/usr/bin', 'TMP_TOKEN': 'x'}).get('TMP_TOKEN') is None


def test_command_gets_no_secrets_and_its_output_is_scrubbed(project, python_on_path, monkeypatch):
    for name in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'DB_PASSWORD', 'MY_SERVICE_SECRET', 'CLOUD_AUTH'):
        monkeypatch.setenv(name, 'streng-geheim-123')
    (project / 'test_env.py').write_text(
        'import os\n'
        'def test_env():\n'
        '    print("ENV=" + ",".join(sorted(os.environ)))\n'
        '    print("WERTE=" + ",".join(v for v in os.environ.values() if "geheim" in v))\n'
        '    print("api_key=sk-test1234567890abcdef12345")\n'
        '    print("Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123")\n',
        encoding='utf-8',
    )
    result = cw.run_command_scoped(
        project, ['python3', '-m', 'pytest', '-q', '-s', '-p', 'no:cacheprovider'], allow_project_code=True
    )
    assert result['exit_code'] == 0, result
    assert 'ENV=' in result['stdout'] and 'WERTE=\n' in result['stdout']
    for name in ('OPENAI_API_KEY', 'GITHUB_TOKEN', 'DB_PASSWORD', 'MY_SERVICE_SECRET', 'CLOUD_AUTH'):
        assert name not in result['stdout']
    assert 'sk-test1234567890abcdef12345' not in result['stdout']
    assert 'abcdefghijklmnopqrstuvwxyz0123' not in result['stdout']


def test_output_is_capped(project, python_on_path):
    (project / 'test_laut.py').write_text('def test_laut():\n    print("x" * 200_000)\n', encoding='utf-8')
    result = cw.run_command_scoped(
        project, ['python3', '-m', 'pytest', '-q', '-s'], max_output=2_000, allow_project_code=True
    )
    assert result['exit_code'] == 0
    assert len(result['stdout']) <= 2_000 and 'gekürzt' in result['stdout']


def _dead(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        return Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].startswith('Z')
    except OSError:
        return True


def _all_dead(pids, wait=3.0):
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if all(_dead(pid) for pid in pids):
            return True
        time.sleep(0.05)
    return False


_HANGING_TREE = '''import os, signal, subprocess, sys, time

GRANDCHILD = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)"
CHILD = (
    "import subprocess, sys, time; "
    f"g = subprocess.Popen([sys.executable, '-c', {GRANDCHILD!r}]); "
    "open('pids.txt', 'a').write(str(g.pid) + chr(10)); time.sleep(600)"
)


def test_haengt():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    open('pids.txt', 'a').write(str(os.getpid()) + chr(10))
    child = subprocess.Popen([sys.executable, '-c', CHILD])
    open('pids.txt', 'a').write(str(child.pid) + chr(10))
    time.sleep(600)
'''


@pytest.mark.skipif(os.name == 'nt', reason='process groups are a POSIX feature; Windows uses taskkill /T')
def test_timeout_hard_kills_the_whole_process_tree(project, python_on_path):
    (project / 'test_haengt.py').write_text(_HANGING_TREE, encoding='utf-8')
    # On a busy computer the three processes may need more than four seconds to start at all.
    for limit in (4, 30):
        (project / 'pids.txt').write_text('')
        started = time.monotonic()
        result = cw.run_command_scoped(
            project, ['python3', '-m', 'pytest', '-q', '-s'], timeout_seconds=limit, allow_project_code=True
        )
        took = time.monotonic() - started
        pids = [int(line) for line in (project / 'pids.txt').read_text().split()]
        if len(pids) == 3:
            break
    assert result['timed_out'] is True
    assert result['exit_code'] == -signal.SIGKILL
    assert took < limit + cw.KILL_GRACE_SECONDS + 3
    assert len(pids) == 3, 'test runner, child and grandchild should have started'
    assert _all_dead(pids)


_LEFT_BEHIND = '''import subprocess, sys


def test_laesst_etwas_laufen():
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
    open('pids.txt', 'w').write(str(p.pid))
'''


@pytest.mark.skipif(os.name == 'nt', reason='process groups are a POSIX feature; Windows uses taskkill /T')
def test_processes_left_behind_after_a_normal_end_are_ended(project, python_on_path):
    (project / 'test_rest.py').write_text(_LEFT_BEHIND, encoding='utf-8')
    started = time.monotonic()
    result = cw.run_command_scoped(
        project, ['python3', '-m', 'pytest', '-q'], timeout_seconds=30, allow_project_code=True
    )
    assert result['exit_code'] == 0 and result['timed_out'] is False
    assert time.monotonic() - started < 15
    assert _all_dead([int((project / 'pids.txt').read_text())])


# --- Git: signature checks and a project's own .git/config ---


@pytest.mark.parametrize(
    'value',
    [
        '%G?',
        '%GG',
        '%GS',
        '%GK',
        '%GT',
        '%GF',
        '%GP',
        '%G%',
        '%%G',
        '%%GG',
        '%h %G?',
        '%+G?',
        '%-GS',
        '% GK',
        '%<(10)%G?',
        'format:%GS',
        'tformat:%h%GG',
    ],
)
@pytest.mark.parametrize('option', ['--format', '--pretty'])
def test_signature_placeholders_are_refused(option, value):
    for sub in ('log', 'show'):
        with pytest.raises(CodingWorkspaceError) as excinfo:
            cw._checked_command(['git', sub, f'{option}={value}'])
        assert _status(excinfo) == 403 and '%G' in str(excinfo.value)


@pytest.mark.parametrize('value', ['meins', 'one', 'sig'])
def test_layouts_the_project_could_define_are_refused(value):
    for option in ('--format', '--pretty'):
        with pytest.raises(CodingWorkspaceError) as excinfo:
            cw._checked_command(['git', 'log', f'{option}={value}'])
        assert _status(excinfo) == 403 and 'format:' in str(excinfo.value)


@pytest.mark.parametrize('value', ['oneline', 'fuller', 'reference', '%h %s', '%g G', 'format:Stand', 'tformat:%an'])
def test_harmless_layouts_pass(value):
    assert cw._checked_command(['git', 'log', f'--pretty={value}'])[-1] == f'--pretty={value}'


def test_git_safety_names_every_program_setting():
    settings = [cw._GIT_SAFETY[i + 1] for i, part in enumerate(cw._GIT_SAFETY) if part == '-c']
    for wanted in (
        'core.hooksPath=/dev/null',
        'gpg.program=false',
        'gpg.ssh.program=false',
        'core.fsmonitor=false',
        'core.pager=cat',
        'core.editor=false',
        'core.sshCommand=false',
        'credential.helper=',
        'diff.external=',
        'log.showSignature=false',
    ):
        assert wanted in settings


def _git(folder, *args, data=None):
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
    command = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-C', str(folder), *args]
    return subprocess.run(command, check=True, capture_output=True, text=True, env=env, input=data).stdout.strip()


@pytest.fixture
def hostile(project, tmp_path, monkeypatch):
    """A repository whose configuration wants to start a program wherever Git allows one; each leaves a mark."""
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))  # no settings of the person who runs the tests
    marks = tmp_path / 'marks'
    marks.mkdir()

    def program(name, body='cat'):
        script = tmp_path / f'{name}.sh'
        script.write_text(f'#!/bin/sh\ntouch "{marks}/{name}"\n{body}\n')
        script.chmod(0o755)
        return str(script)

    _git(project, 'init', '-q')
    (project / '.gitattributes').write_text('*.py filter=evil diff=evil\n*.md filter=in.clu.ded\n')
    _git(project, 'add', '.')
    _git(project, 'commit', '-qm', 'Anfang')
    head = _git(project, 'cat-file', 'commit', 'HEAD')
    signed = head.replace('\n\n', '\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n\n')
    commit = _git(project, 'hash-object', '-t', 'commit', '-w', '--stdin', data=signed + '\n')
    _git(project, 'update-ref', 'HEAD', commit)
    hooks = tmp_path / 'hooks'
    hooks.mkdir()
    (hooks / 'post-index-change').symlink_to(program('hook', 'exit 0'))
    included = tmp_path / 'included.cfg'
    included.write_text(f'[filter "in.clu.ded"]\n\tclean = {program("included-filter")}\n')
    with (project / '.git' / 'config').open('a') as config:
        config.write(
            f'[core]\n\tfsmonitor = {program("fsmonitor", "exit 0")}\n\thooksPath = {hooks}\n'
            f'\tpager = {program("pager")}\n\tsshCommand = {program("ssh")}\n'
            f'[diff]\n\texternal = {program("external")}\n'
            f'[diff "evil"]\n\tcommand = {program("driver")}\n\ttextconv = {program("textconv")}\n'
            f'[filter "evil"]\n\tclean = {program("clean")}\n\trequired = true\n'
            f'[gpg]\n\tprogram = {program("gpg", "exit 1")}\n'
            '[log]\n\tshowSignature = true\n'
            '[format]\n\tpretty = %G?\n'
            '[pretty]\n\tsig = %GG\n'
            f'[include]\n\tpath = {included}\n'
        )
    # Changed files, so status and diff have to look at their content.
    (project / 'src' / 'app.py').write_text('def main():\n    return 3\n')
    (project / 'README.md').write_text('# Anders\n')
    return project, marks


@pytest.mark.skipif(os.name == 'nt', reason='the planted programs are shell scripts')
@pytest.mark.parametrize(
    'argv',
    [
        ['git', 'status'],
        ['git', 'diff'],
        ['git', 'diff', '--stat'],
        ['git', 'log'],
        ['git', 'log', '-p'],
        ['git', 'log', '--pretty=fuller'],
        ['git', 'show'],
        ['git', 'show', '--format=%h %s'],
    ],
)
def test_a_hostile_git_config_starts_no_program(hostile, argv):
    project, marks = hostile
    result = cw.run_command_scoped(project, argv)
    assert result['exit_code'] == 0, result
    assert sorted(path.name for path in marks.iterdir()) == []


@pytest.mark.skipif(os.name == 'nt', reason='the planted programs are shell scripts')
def test_the_planted_programs_would_run_without_the_protection(hostile):
    project, marks = hostile
    for args in (['status'], ['diff'], ['show', '-s']):
        subprocess.run(['git', '-C', str(project), *args], capture_output=True, check=False)
    ran = {path.name for path in marks.iterdir()}
    assert {'fsmonitor', 'clean', 'included-filter', 'gpg'} <= ran, ran


@pytest.mark.skipif(os.name == 'nt', reason='the planted programs are shell scripts')
def test_missing_objects_are_not_fetched_with_a_program(project, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    mark = tmp_path / 'fetched'
    _git(project, 'init', '-q')
    _git(project, 'add', '.')
    _git(project, 'commit', '-qm', 'Anfang')
    blob = _git(project, 'rev-parse', 'HEAD:README.md')
    (project / '.git' / 'objects' / blob[:2] / blob[2:]).unlink()
    for setting, value in (
        ('core.repositoryformatversion', '1'),
        ('extensions.partialClone', 'origin'),
        ('remote.origin.promisor', 'true'),
        ('remote.origin.url', f'ext::sh -c touch% {mark}'),
        ('protocol.ext.allow', 'always'),
    ):
        _git(project, 'config', setting, value)
    cw.run_command_scoped(project, ['git', 'log', '-p'])
    assert not mark.exists()


@pytest.mark.skipif(os.name == 'nt', reason='the planted programs are shell scripts')
def test_core_worktree_cannot_point_git_at_another_folder(project, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 'fremd.txt').write_text('nicht aus dem Projekt\n')
    _git(project, 'init', '-q')
    _git(project, 'config', 'core.worktree', str(elsewhere))
    result = cw.run_command_scoped(project, ['git', 'status', '--short'])
    assert result['exit_code'] == 0, result
    assert 'README.md' in result['stdout'] and 'fremd.txt' not in result['stdout']


def test_a_bare_repository_planted_as_the_folder_is_not_used(tmp_path):
    bare = tmp_path / 'bare'
    subprocess.run(['git', 'init', '-q', '--bare', str(bare)], check=True)
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.run_command_scoped(bare, ['git', 'log'])
    assert _status(excinfo) == 409


# --- The one program the guard of the running application may let through ---


def test_only_the_checked_program_is_approved_for_the_guard(project):
    seen = []
    active = [True]

    def watch(event, args):
        if active[0] and event == 'subprocess.Popen':
            seen.append((cw.audit_coding_process(args), args[1]))

    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    sys.addaudithook(watch)
    try:
        cw.run_command_scoped(project, ['git', 'status'])
        subprocess.run(['git', '--version'], capture_output=True, check=True)
    finally:
        active[0] = False
    assert [approved for approved, _argv in seen] == [True, True, False]  # git config, git status, someone else's


def test_another_program_meanwhile_is_refused(project):
    with cw._start_approved(['/usr/bin/git', 'status'], str(project)):
        assert cw.audit_coding_process(('/usr/bin/git', ['/usr/bin/git', 'status'], str(project), None))
        for args in (
            ('/bin/sh', ['/bin/sh'], str(project), None),
            ('/usr/bin/git', ['/usr/bin/git', 'push'], str(project), None),
            ('/usr/bin/git', ['/usr/bin/git', 'status'], '/', None),
        ):
            with pytest.raises(PermissionError):
                cw.audit_coding_process(args)
    assert cw.audit_coding_process(('/bin/sh', ['/bin/sh'], '/', None)) is False


# --- Git: only the project's own repository, no private file, no settings from outside ---


def _refused_git(project, argv):
    with pytest.raises(CodingWorkspaceError) as excinfo:
        cw.run_command_scoped(project, argv)
    return _status(excinfo)


def _commit(folder, message):
    _git(folder, 'add', '-A', '-f')
    _git(folder, 'commit', '-qm', message)
    return _git(folder, 'rev-parse', 'HEAD')


@pytest.fixture
def secrets_repo(project):
    """A repository whose history, index and working tree hold private files; every private line says „GEHEIM“."""
    _git(project, 'init', '-q', '-b', 'main')
    (project / 'ok.py').write_text('wert = 1\n')
    _commit(project, 'Anfang')
    (project / 'sub' / '.ssh').mkdir(parents=True)
    private = ('.env', 'sub/secret.key', 'sub/.ssh/config', 'Credentials.JSON', 'id_rsa_alt')
    for name in private:
        (project / name).write_text(f'GEHEIM eins {name}\n')
    only_private = _commit(project, 'nur privat')
    _git(project, 'checkout', '-q', '-b', 'seite')
    (project / '.env').write_text('GEHEIM seite\n')
    (project / 'seite.py').write_text('s = 1\n')
    _commit(project, 'Seite')
    _git(project, 'checkout', '-q', 'main')
    (project / '.env').write_text('GEHEIM haupt\n')
    (project / 'ok.py').write_text('wert = 2\n')
    _commit(project, 'Haupt')
    subprocess.run(['git', '-C', str(project), 'merge', '-q', 'seite'], capture_output=True, check=False)
    (project / '.env').write_text('GEHEIM geloest\n')
    _commit(project, 'Zusammen')
    _git(project, 'tag', 'blob', 'HEAD:.env')
    (project / '.env').write_text('GEHEIM vorgemerkt\n')
    _git(project, 'add', '.env')
    (project / '.env').write_text('GEHEIM jetzt\n')
    (project / 'sub' / 'secret.key').write_text('GEHEIM jetzt\n')
    (project / 'ok.py').write_text('wert = 3\n')
    return project, only_private


@pytest.mark.parametrize(
    'argv',
    [
        ['git', 'show'],
        ['git', 'show', 'HEAD~1'],
        ['git', 'show', 'main'],
        ['git', 'show', 'main~3..main'],
        ['git', 'show', 'HEAD', '--stat', '--text'],
        ['git', 'show', '--', '.'],
        ['git', 'diff'],
        ['git', 'diff', '.'],
        ['git', 'diff', '--cached'],
        ['git', 'diff', 'HEAD'],
        ['git', 'diff', 'HEAD~3', 'HEAD'],
        ['git', 'diff', 'HEAD~2...seite'],
        ['git', 'diff', '--', 'sub'],
        ['git', 'log', '-p'],
        ['git', 'log', '-p', '--all'],
        ['git', 'log', '-U3', '--all', '--text'],
        ['git', 'log', '--word-diff', '--check'],
        ['git', 'log', '-p', '--', 'sub'],
        ['git', 'log', '--raw', '--stat', '--all'],
        ['git', 'log', '-p', '^HEAD~3', 'HEAD'],
        ['git', 'status', '--porcelain=v2'],
    ],
)
def test_git_prints_no_private_file(secrets_repo, argv):
    project, _ = secrets_repo
    result = cw.run_command_scoped(project, argv)
    assert result['exit_code'] == 0, result
    assert 'GEHEIM' not in result['stdout'] + result['stderr']


def test_git_refuses_to_name_a_private_file_or_an_object_that_is_no_commit(secrets_repo):
    project, only_private = secrets_repo
    blob = _git(project, 'rev-parse', 'HEAD:.env')
    for revision in (
        'HEAD:.env',
        'HEAD:.ENV',
        'HEAD:./.env',
        'HEAD:sub/secret.key',
        'HEAD:sub/.ssh/config',
        f'{only_private}:.env',
        ':.env',
        ':0:.env',
        ':/nur privat',
        'HEAD:.git/config',
        'HEAD::(top).env',
        blob,
        blob[:12],
        'blob',
        'HEAD^{tree}',
    ):
        assert _refused_git(project, ['git', 'show', revision]) in (403, 404), revision
    for argv in (
        ['git', 'diff', 'HEAD:.env', 'HEAD~1:.env'],
        ['git', 'diff', blob, 'ok.py'],
        ['git', 'diff', '.env'],
        ['git', 'diff', '--', 'sub/secret.key'],
        ['git', 'log', '-p', '--', '.env'],
        ['git', 'log', '-p', '--', ':(top).env'],
        ['git', 'show', 'HEAD', '--', '.env'],
        ['git', 'show', '--all'],
        ['git', 'log', '-p', '--full-diff', '--', 'ok.py'],
        ['git', 'log', '-p', '--follow', '--', 'ok.py'],
    ):
        assert _refused_git(project, argv) in (403, 404), argv


def test_a_replacement_ref_does_not_show_a_private_file_under_another_name(secrets_repo):
    project, _ = secrets_repo
    _git(project, 'replace', _git(project, 'rev-parse', 'HEAD:ok.py'), _git(project, 'rev-parse', 'HEAD:.env'))
    assert 'GEHEIM' in _git(project, 'show', 'HEAD:ok.py')  # it would, without the protection
    for argv in (['git', 'show', 'HEAD:ok.py'], ['git', 'diff'], ['git', 'log', '-p']):
        assert 'GEHEIM' not in cw.run_command_scoped(project, argv)['stdout'], argv


def test_a_note_does_not_show_a_private_file(secrets_repo):
    project, _ = secrets_repo
    _git(project, 'notes', 'add', '-f', '-F', '.env', 'HEAD')
    assert 'GEHEIM' in _git(project, 'log', '-p', '--all')  # it would, without the protection
    for argv in (['git', 'log', '-p', '--all'], ['git', 'log', '--all', '-p', '--all'], ['git', 'show', 'HEAD']):
        result = cw.run_command_scoped(project, argv)
        assert result['exit_code'] == 0 and 'GEHEIM' not in result['stdout'], (argv, result)
    for argv in (
        ['git', 'show', 'refs/notes/commits'],
        ['git', 'show', _git(project, 'rev-parse', 'refs/notes/commits')],
        ['git', 'log', '-p', 'notes/commits'],
        ['git', 'diff', 'HEAD', 'refs/notes/commits'],
        ['git', 'diff', 'HEAD..refs/notes/commits'],
    ):
        assert _refused_git(project, argv) in (403, 404), argv


def test_git_still_shows_the_project(secrets_repo):
    project, only_private = secrets_repo

    def out(*argv):
        result = cw.run_command_scoped(project, ['git', *argv])
        assert result['exit_code'] == 0, result
        return result['stdout']

    assert 'GEHEIM' in _git(project, 'show', 'HEAD:.env')  # the secrets are really there
    assert out('show', 'HEAD:ok.py') == 'wert = 2\n'
    assert out('show', 'HEAD~1:ok.py', 'HEAD:seite.py').endswith('s = 1\n')
    assert 'ok.py' in out('status', '--short') and '.env' in out('status', '--short')  # names are no secret
    for argv in (('diff',), ('diff', 'ok.py'), ('diff', '--', 'ok.py')):
        assert '-wert = 2\n+wert = 3' in out(*argv)
    assert out('log', '-n', '1', '--format=%s') == 'Zusammen\n'
    assert out('log', '-1', '--format=%s') == 'Zusammen\n'
    # Commits that only touched private files stay in the history.
    saved = _git(project, 'log', '--format=%s').splitlines()
    assert sorted(out('log', '--format=%s').splitlines()) == sorted(saved)
    assert 'nur privat' in out('show', only_private) and 'diff --git' not in out('show', only_private)
    assert out('log', '--format=%s', '--', 'seite.py') == 'Seite\n'
    assert '+wert = 2' in out('log', '-p', 'ok.py')
    assert out('log', '--format=%s', 'main~1..main').count('\n') >= 1


def test_git_show_needs_a_saved_state(project):
    _git(project, 'init', '-q')
    assert _refused_git(project, ['git', 'show']) == 404


def test_git_refuses_a_folder_inside_a_bigger_repository(secrets_repo):
    project, _ = secrets_repo
    inner = project / 'src'
    for argv in (['git', 'status'], ['git', 'log', '-p'], ['git', 'show', 'HEAD:ok.py']):
        assert _refused_git(inner, argv) == 409
    # A „.git“ folder that is no repository must not send Git looking further up.
    (inner / '.git').mkdir()
    result = cw.run_command_scoped(inner, ['git', 'log'])
    assert result['exit_code'] != 0 and 'not a git repository' in result['stderr'] and not result['stdout']


@pytest.mark.parametrize('how', ['link', 'file', 'commondir', 'alternates', 'http-alternates', 'objects', 'config'])
def test_git_refuses_a_repository_that_points_elsewhere(project, tmp_path, how):
    other = tmp_path / 'other'
    other.mkdir()
    _git(other, 'init', '-q')
    (other / 'fremd.txt').write_text('GEHEIM fremd\n')
    _commit(other, 'fremd')
    git_dir = project / '.git'
    if how == 'link':
        git_dir.symlink_to(other / '.git', target_is_directory=True)
    elif how == 'file':
        git_dir.write_text(f'gitdir: {other / ".git"}\n')
    else:
        _git(project, 'init', '-q')
        if how == 'commondir':
            (git_dir / 'commondir').write_text(f'{other / ".git"}\n')
        elif how in ('alternates', 'http-alternates'):
            (git_dir / 'objects' / 'info' / how).write_text(f'{other / ".git" / "objects"}\n')
        elif how == 'objects':
            (git_dir / 'objects').rename(tmp_path / 'weg')
            (git_dir / 'objects').symlink_to(other / '.git' / 'objects', target_is_directory=True)
        else:
            (git_dir / 'config').unlink()
            (git_dir / 'config').symlink_to(other / '.git' / 'config')
    for argv in (['git', 'status'], ['git', 'log', '-p']):
        assert _refused_git(project, argv) == 403


def test_links_among_the_switched_off_hooks_do_not_stop_git(project, tmp_path):
    _git(project, 'init', '-q')
    (project / '.git' / 'hooks' / 'pre-commit').symlink_to(tmp_path / 'irgendwo')
    assert cw.run_command_scoped(project, ['git', 'status'])['exit_code'] == 0


@pytest.mark.skipif(os.name == 'nt', reason='the planted program is a shell script')
def test_git_reads_no_settings_of_the_person_or_the_system(project, tmp_path, monkeypatch):
    home, mark = tmp_path / 'home', tmp_path / 'mark'
    (home / '.config' / 'git').mkdir(parents=True)
    script = tmp_path / 'filter.sh'
    script.write_text(f'#!/bin/sh\ntouch "{mark}"\ncat\n')
    script.chmod(0o755)
    (home / '.gitconfig').write_text(f'[filter "mine"]\n\tclean = {script}\n')
    (home / '.config' / 'git' / 'attributes').write_text('*.md filter=mine\n')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / '.config'))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(home / '.gitconfig'))
    monkeypatch.setenv('GIT_CONFIG_PARAMETERS', f"'filter.mine.clean={script}'")
    _git(project, 'init', '-q')
    (project / '.gitattributes').write_text('*.py filter=mine\n')
    _commit(project, 'Anfang')
    (project / 'src' / 'app.py').write_text('def main():\n    return 3\n')
    (project / 'README.md').write_text('# Anders\n')
    mark.unlink(missing_ok=True)  # the test's own setup ran Git with these settings

    real, started = subprocess.Popen, []

    def recording(*args, **kwargs):
        started.append(kwargs['env'])
        return real(*args, **kwargs)

    monkeypatch.setattr(cw.subprocess, 'Popen', recording)
    for argv in (['git', 'status'], ['git', 'diff'], ['git', 'log', '-p']):
        assert cw.run_command_scoped(project, argv)['exit_code'] == 0
    monkeypatch.setattr(cw.subprocess, 'Popen', real)
    assert not mark.exists() and started
    for env in started:
        assert env['GIT_CONFIG_NOSYSTEM'] == '1' and env['GIT_ATTR_NOSYSTEM'] == '1'
        assert env['GIT_CONFIG_GLOBAL'] == env['HOME'] == env['XDG_CONFIG_HOME'] == os.devnull
        assert env['GIT_CEILING_DIRECTORIES'] == str(project.resolve().parent)
        assert 'GIT_CONFIG_PARAMETERS' not in env
    monkeypatch.delenv('GIT_CONFIG_PARAMETERS')
    subprocess.run(['git', '-C', str(project), 'status'], capture_output=True, check=True)
    assert mark.exists()  # it would, without the protection
