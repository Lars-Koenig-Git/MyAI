"""Routes of the project folders: each person sees only their own, folders that are too wide or private are refused,
a change goes read → look → write → take back, commands only look, and every refusal is German. Everything runs against
a real database and real folders through the real functions."""

from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from myai import coding_routes as routes, coding_workspace as cw
from myai.base import secret_storage
from myai.base.auth import AuthManager
import myai.base.database as core_database

BASE = '/api/myai/coding'
REPOSITORY = Path(__file__).resolve().parent.parent
APP = 'def main():\n    return 1\n'
NEW = 'def main():\n    return 2\n'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'test-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))  # no Git settings of the person who runs the tests
    engine = create_engine(f'sqlite:///{tmp_path / "coding.sqlite"}')
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        routes.init_store(db)
        routes.init_store(db)  # a second start changes nothing
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


class Person:
    name = 'alice'


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes._owner] = lambda: Person.name
    Person.name = 'alice'
    with TestClient(app) as test_client:
        yield test_client


def as_person(name):
    Person.name = name


def make_project(folder):
    (folder / 'src').mkdir(parents=True)
    (folder / 'src' / 'app.py').write_text(APP, encoding='utf-8')
    (folder / 'README.md').write_text('# Projekt\n', encoding='utf-8')
    return folder


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path / 'project')


def add(client, path, label='Mein Projekt'):
    answer = client.post(f'{BASE}/workspaces', json={'label': label, 'path': str(path)})
    assert answer.status_code == 200, answer.text
    return answer.json()['id']


def post(client, ws_id, action, **body):
    return client.post(f'{BASE}/workspaces/{ws_id}/{action}', json=body)


def change(client, ws_id, rel_path, content):
    """Looks at a change and writes it; returns the answer of ``apply``."""
    proposal = post(client, ws_id, 'propose', rel_path=rel_path, new_content=content)
    assert proposal.status_code == 200, proposal.text
    seen = proposal.json()
    return post(
        client,
        ws_id,
        'apply',
        rel_path=rel_path,
        expected_before_sha256=seen['before_sha256'],
        expected_new_content=content,
        existed=seen['existed'],
    )


def refused(answer, status):
    assert answer.status_code == status, answer.text
    detail = answer.json()['detail']
    assert isinstance(detail, str) and detail
    return detail


def rows(database, model):
    with database() as db:
        return db.scalars(select(model)).all()


# --- Project folders ---


def test_add_list_and_remove_without_touching_files(client, project, database):
    ws_id = add(client, project, '  Seite  ')
    listed = client.get(f'{BASE}/workspaces').json()
    assert listed == {'workspaces': [{'id': ws_id, 'label': 'Seite', 'path': str(project.resolve())}]}
    assert change(client, ws_id, 'src/app.py', NEW).status_code == 200
    assert client.delete(f'{BASE}/workspaces/{ws_id}').json() == {'removed': True}
    assert client.get(f'{BASE}/workspaces').json() == {'workspaces': []}
    assert rows(database, routes.CodingUndoRecord) == []
    assert (project / 'src' / 'app.py').read_text() == NEW and (project / 'README.md').exists()
    refused(client.delete(f'{BASE}/workspaces/{ws_id}'), 404)


@pytest.mark.parametrize('path', ['/', '/etc', '/usr/lib', 'relativ', '', '//server/freigabe', '\\\\server\\freigabe'])
def test_too_wide_or_unclear_folders_are_refused(client, path, database):
    answer = client.post(f'{BASE}/workspaces', json={'label': 'x', 'path': path})
    assert answer.status_code in (400, 403, 404) and answer.json()['detail']
    assert rows(database, routes.CodingWorkspace) == []


def test_private_folders_home_and_links_to_them_are_refused(client, tmp_path, monkeypatch, database):
    data = tmp_path / 'data'
    (data / 'sub').mkdir(parents=True)
    monkeypatch.setattr(cw, '_myai_data_dir', lambda: data)
    (tmp_path / 'home').mkdir()
    private = [data / 'sub', tmp_path / 'home', tmp_path]
    for name in ('runtime-data', '.ssh', '.git'):
        (tmp_path / name / 'inside').mkdir(parents=True)
        private += [tmp_path / name, tmp_path / name / 'inside']
    (tmp_path / 'harmlos').symlink_to(tmp_path / '.ssh', target_is_directory=True)
    private.append(tmp_path / 'harmlos')
    for path in private:
        refused(client.post(f'{BASE}/workspaces', json={'label': 'x', 'path': str(path)}), 403)
    assert rows(database, routes.CodingWorkspace) == []


def test_duplicate_folder_name_and_limit(client, tmp_path, project):
    add(client, project)
    again = client.post(f'{BASE}/workspaces', json={'label': 'y', 'path': str(project) + '/.'})
    assert 'schon' in refused(again, 409)
    for label in ('', '   ', 'x' * 81):
        refused(client.post(f'{BASE}/workspaces', json={'label': label, 'path': str(project)}), 422)
    for index in range(routes.MAX_WORKSPACES - 1):
        (tmp_path / f'p{index}').mkdir()
        add(client, tmp_path / f'p{index}')
    (tmp_path / 'zuviel').mkdir()
    full = client.post(f'{BASE}/workspaces', json={'label': 'x', 'path': str(tmp_path / 'zuviel')})
    assert '20' in refused(full, 409)
    as_person('bob')
    add(client, tmp_path / 'zuviel')  # the limit is per person


def test_a_folder_swapped_for_a_link_is_not_followed(client, tmp_path, project):
    ws_id = add(client, project)
    other = make_project(tmp_path / 'other')
    project.rename(tmp_path / 'project-alt')
    project.symlink_to(other, target_is_directory=True)
    refused(post(client, ws_id, 'read', rel_path='src/app.py'), 409)
    refused(post(client, ws_id, 'command', argv=['git', 'status']), 409)


# --- Owners ---


def test_every_route_keeps_the_people_apart(client, project, database):
    ws_id = add(client, project)
    undo_id = change(client, ws_id, 'src/app.py', NEW).json()['undo_id']
    as_person('bob')
    assert client.get(f'{BASE}/workspaces').json() == {'workspaces': []}
    calls = [
        client.delete(f'{BASE}/workspaces/{ws_id}'),
        client.get(f'{BASE}/workspaces/{ws_id}/files'),
        post(client, ws_id, 'read', rel_path='src/app.py'),
        post(client, ws_id, 'propose', rel_path='src/app.py', new_content='x\n'),
        post(client, ws_id, 'apply', rel_path='src/neu.py', expected_new_content='x\n', existed=False),
        post(client, ws_id, 'undo', undo_id=undo_id),
        post(client, ws_id, 'command', argv=['git', 'status']),
    ]
    for answer in calls:
        refused(answer, 404)
    # Also with the same folder of their own, another person's change stays theirs.
    own = add(client, project)
    refused(post(client, own, 'undo', undo_id=undo_id), 404)
    assert (project / 'src' / 'app.py').read_text() == NEW and not (project / 'src' / 'neu.py').exists()
    as_person('alice')
    assert post(client, ws_id, 'undo', undo_id=undo_id).status_code == 200


@pytest.fixture
def signed_in(tmp_path, project):
    """The routes with their real owner check and the real account store; ``ask(account)`` signs in with exactly that
    stored account (None: there is no such account) and returns the answers of a route that reads and one that runs."""
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    app = FastAPI()
    app.include_router(routes.router)

    @app.middleware('http')
    async def sign_in(request, call_next):
        request.state.current_user = request.headers.get('x-test-user')
        return await call_next(request)

    def ask(account, user='kim', manager=True):
        auth = tmp_path / 'auth.json'
        auth.write_text(json.dumps({'users': {} if account is None else {'kim': account}}))
        app.state.auth_manager = AuthManager(str(auth)) if manager else None
        with TestClient(app) as http:
            headers = {'x-test-user': user} if user else {}
            return (
                http.get(f'{BASE}/workspaces', headers=headers),
                http.post(f'{BASE}/workspaces', headers=headers, json={'label': 'x', 'path': str(project)}),
            )

    return ask


def _account(**more):
    return {'password_hash': 'x', 'is_admin': False, **more}


@pytest.mark.parametrize(
    'account',
    [
        None,
        _account(),
        _account(privileges={}),
        *(
            _account(privileges={'can_use_bash': value})
            for value in (None, False, 0, 1, '', 'false', 'true', 'False', [], ['x'], {})
        ),
        _account(is_admin='false'),
        _account(is_admin=1),
        _account(privileges='can_use_bash'),
    ],
)
def test_only_the_exact_right_to_run_commands_gets_in(signed_in, account, database):
    for answer in signed_in(account):
        assert 'Befehle' in refused(answer, 403)
    assert rows(database, routes.CodingWorkspace) == []


@pytest.mark.parametrize('account', [_account(privileges={'can_use_bash': True}), _account(is_admin=True)])
def test_the_right_to_run_commands_and_admins_get_in(signed_in, account):
    assert [answer.status_code for answer in signed_in(account)] == [200, 200]


def test_without_an_account_store_or_a_sign_in_nobody_gets_in(signed_in, database):
    allowed = _account(privileges={'can_use_bash': True})
    for answer in signed_in(allowed, manager=False):
        assert 'Befehle' in refused(answer, 403)
    for answer in signed_in(allowed, user=None):
        refused(answer, 401)
    assert rows(database, routes.CodingWorkspace) == []


@pytest.mark.parametrize('error', [KeyError('x'), OSError('x'), ValueError('x')])
def test_an_account_store_that_fails_lets_nobody_in(error):
    class Broken:
        users = {'kim': {}}

        def get_privileges(self, user):
            raise error

    assert routes._may_run_commands(Broken(), 'kim') is False


def test_forget_owner_removes_only_that_persons_rows(client, project, database):
    ws_id = add(client, project)
    change(client, ws_id, 'src/app.py', NEW)
    as_person('bob')
    add(client, project)
    with database.begin() as db:
        assert routes.forget_owner(db, 'alice') == 2
        assert routes.forget_owner(db, 'alice') == 0
    assert [row.owner for row in rows(database, routes.CodingWorkspace)] == ['bob']
    assert rows(database, routes.CodingUndoRecord) == []
    with database() as db, pytest.raises(ValueError):
        routes.forget_owner(db, '  ')
    assert (project / 'src' / 'app.py').read_text() == NEW


# --- Read, look, write, take back ---


def test_read_propose_apply_undo(client, project, database):
    ws_id = add(client, project)
    assert client.get(f'{BASE}/workspaces/{ws_id}/files').json() == {
        'files': ['README.md', 'src/app.py'],
        'truncated': False,
    }
    assert client.get(f'{BASE}/workspaces/{ws_id}/files', params={'max_entries': 1}).json()['truncated'] is True
    read = post(client, ws_id, 'read', rel_path='src/app.py').json()
    assert read == {'path': 'src/app.py', 'content': APP, 'redacted': False}

    proposal = post(client, ws_id, 'propose', rel_path='src/app.py', new_content=NEW).json()
    assert '+    return 2\n' in proposal['diff'] and proposal['existed'] is True
    assert (project / 'src' / 'app.py').read_text() == APP  # looking writes nothing
    assert rows(database, routes.CodingUndoRecord) == []

    applied = change(client, ws_id, 'src/app.py', NEW).json()
    assert applied['path'] == 'src/app.py' and applied['undo_until'].endswith('Z')
    assert (project / 'src' / 'app.py').read_text() == NEW
    with database() as db:  # the earlier text is not readable in the database file
        stored = db.execute(text('SELECT before_content FROM coding_undo_records')).scalar_one()
    assert stored.startswith('enc:') and 'return 1' not in stored

    undone = post(client, ws_id, 'undo', undo_id=applied['undo_id'])
    assert undone.json() == {'path': 'src/app.py', 'removed': False, 'restored': True}
    assert (project / 'src' / 'app.py').read_text() == APP
    assert rows(database, routes.CodingUndoRecord) == []
    refused(post(client, ws_id, 'undo', undo_id=applied['undo_id']), 404)


def test_a_new_file_and_an_empty_or_encrypted_looking_text_come_back(client, project):
    ws_id = add(client, project)
    made = change(client, ws_id, 'src/neu.py', 'x = 1\n').json()
    assert post(client, ws_id, 'undo', undo_id=made['undo_id']).json()['removed'] is True
    assert not (project / 'src' / 'neu.py').exists()
    for before in ('', 'enc:sieht-nur-so-aus\n'):
        (project / 'notiz.txt').write_text(before)
        done = change(client, ws_id, 'notiz.txt', 'neu\n').json()
        assert post(client, ws_id, 'undo', undo_id=done['undo_id']).status_code == 200
        assert (project / 'notiz.txt').read_text() == before


def test_changes_in_between_are_a_conflict(client, project, database):
    ws_id = add(client, project)
    target = project / 'src' / 'app.py'
    proposal = post(client, ws_id, 'propose', rel_path='src/app.py', new_content=NEW).json()
    target.write_text('vom Menschen\n')
    body = {'rel_path': 'src/app.py', 'expected_new_content': NEW, 'existed': True}
    refused(post(client, ws_id, 'apply', expected_before_sha256=proposal['before_sha256'], **body), 409)
    assert target.read_text() == 'vom Menschen\n' and rows(database, routes.CodingUndoRecord) == []

    undo_id = change(client, ws_id, 'src/app.py', NEW).json()['undo_id']
    target.write_text(NEW + 'und von Hand weiter\n')
    refused(post(client, ws_id, 'undo', undo_id=undo_id), 409)
    assert target.read_text() == NEW + 'und von Hand weiter\n'
    target.write_text(NEW)  # as MyAI left it again: the change is still kept
    assert post(client, ws_id, 'undo', undo_id=undo_id).status_code == 200
    assert target.read_text() == 'vom Menschen\n'


def test_a_change_that_cannot_be_kept_is_taken_back(client, project, monkeypatch):
    ws_id = add(client, project)

    def broken(*args):
        raise OSError('Datenträger voll')

    monkeypatch.setattr(routes, '_keep_change', broken)
    refused(change(client, ws_id, 'src/app.py', NEW), 409)
    assert (project / 'src' / 'app.py').read_text() == APP


def test_changes_are_kept_for_a_day_and_only_the_newest(client, project, database, monkeypatch):
    ws_id = add(client, project)
    monkeypatch.setattr(routes, 'MAX_UNDO', 3)
    ids = [change(client, ws_id, 'src/app.py', f'stand {index}\n').json()['undo_id'] for index in range(5)]
    assert {row.id for row in rows(database, routes.CodingUndoRecord)} == set(ids[-3:])
    with database.begin() as db:
        for row in db.scalars(select(routes.CodingUndoRecord)):
            row.created_at -= timedelta(hours=25)
    refused(post(client, ws_id, 'undo', undo_id=ids[-1]), 404)
    last = change(client, ws_id, 'src/app.py', 'heute\n').json()['undo_id']
    assert [row.id for row in rows(database, routes.CodingUndoRecord)] == [last]


def test_private_outside_and_unreadable_files_are_refused(client, project):
    ws_id = add(client, project)
    (project / '.env').write_text('API_KEY=abc')
    (project / 'bild.png').write_bytes(b'\x89PNG\x00')
    for rel, status in (('.env', 403), ('../x', 403), ('.git/config', 403), ('fehlt.py', 404), ('bild.png', 422)):
        refused(post(client, ws_id, 'read', rel_path=rel), status)
    refused(post(client, ws_id, 'propose', rel_path='.env', new_content='x'), 403)
    refused(post(client, ws_id, 'apply', rel_path='.env', expected_new_content='x', existed=True), 403)
    refused(post(client, ws_id, 'read', rel_path='a' * 5000), 409)
    refused(client.get(f'{BASE}/workspaces/{ws_id}/files', params={'max_entries': 0}), 400)


def test_secrets_are_hidden_and_the_hidden_view_is_never_written_back(client, project):
    ws_id = add(client, project)
    secret = 'sk-test1234567890abcdef12345'
    address = 'https://kim:geheimwort@example.invalid/x'
    before = f'api_key = "{secret}"\nurl = "{address}"\nzahl = 1\n'
    (project / 'einstellungen.py').write_text(before)
    read = post(client, ws_id, 'read', rel_path='einstellungen.py').json()
    assert read['redacted'] is True and secret not in read['content'] and 'geheimwort' not in read['content']

    for content in (
        read['content'].replace('zahl = 1', 'zahl = 2'),
        before.replace(address, 'https://example.invalid/x'),
    ):
        refused(post(client, ws_id, 'propose', rel_path='einstellungen.py', new_content=content), 422)
        refused(
            post(client, ws_id, 'apply', rel_path='einstellungen.py', expected_new_content=content, existed=True), 422
        )
    assert (project / 'einstellungen.py').read_text() == before

    proposal = post(
        client, ws_id, 'propose', rel_path='einstellungen.py', new_content=before.replace('zahl = 1', 'zahl = 2')
    )
    assert proposal.status_code == 200 and proposal.json()['redacted'] is True
    assert secret not in proposal.text and 'geheimwort' not in proposal.text


# --- Commands ---


def test_a_checking_command_runs_and_its_output_has_no_secrets(client, project):
    ws_id = add(client, project)
    subprocess.run(['git', 'init', '-q', str(project)], check=True)
    (project / 'token=ghp_abcdefghijklmnopqrstuvwx0123').write_text('x')
    answer = post(client, ws_id, 'command', argv=['git', 'status', '--short'], timeout_seconds=20)
    assert answer.status_code == 200, answer.text
    assert answer.json()['exit_code'] == 0 and 'README.md' in answer.json()['stdout']
    assert 'ghp_abcdefghijklmnopqrstuvwx0123' not in answer.text


@pytest.mark.parametrize(
    'argv',
    [
        ['pytest'],
        ['python3', '-m', 'pytest', '-q'],
        ['node', '--test'],
        ['rm', '-rf', '.'],
        ['bash', '-c', 'echo'],
        ['git', 'push'],
        ['git', 'log', '--format=%G?'],
        ['ruff', 'check', '--fix'],
    ],
)
def test_commands_that_run_project_code_or_write_are_refused(client, project, argv):
    ws_id = add(client, project)
    (project / 'test_x.py').write_text('open("lief", "w")\n')
    detail = refused(post(client, ws_id, 'command', argv=argv), 403)
    if argv[0] in ('pytest', 'python3', 'node'):
        assert 'noch nicht erlauben' in detail
    assert not (project / 'lief').exists()


def test_the_request_cannot_allow_project_code(client, project):
    ws_id = add(client, project)
    refused(post(client, ws_id, 'command', argv=['pytest'], allow_project_code=True), 422)
    for body in ({}, {'argv': 'git status'}, {'argv': ['git', 'status'], 'timeout_seconds': '5'}):
        refused(post(client, ws_id, 'command', **body), 422)
    refused(post(client, ws_id, 'command', argv=['git', 'status'], timeout_seconds=10_000), 400)
    refused(client.post(f'{BASE}/workspaces', content=b'{kaputt'), 422)
    refused(client.post(f'{BASE}/workspaces', content=json.dumps({'label': 'x', 'path': '\ud800'})), 422)


def test_a_command_the_guard_blocks_is_refused_in_german(client, project, monkeypatch):
    ws_id = add(client, project)
    subprocess.run(['git', 'init', '-q', str(project)], check=True)

    def blocked(*args, **kwargs):
        raise PermissionError('Unterprozesse sind deaktiviert')

    monkeypatch.setattr(cw.subprocess, 'Popen', blocked)
    assert 'darf' in refused(post(client, ws_id, 'command', argv=['git', 'status']), 403)


# --- With the guard of the running application ---


_GUARDED = '''
import os, sys
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai import coding_routes as routes
from myai.app.guard import install_demo_guard
from myai.base import secret_storage
import myai.base.database as core_database

base = Path(sys.argv[1])
project = base / 'home' / 'projekt'
secret_storage.configure(base / 'test-key')
engine = create_engine(f'sqlite:///{base / "guard.sqlite"}')
core_database.SessionLocal = sessionmaker(bind=engine)
with core_database.SessionLocal.begin() as db:
    routes.init_store(db)
install_demo_guard()

try:
    (project / 'src' / 'app.py').read_text()
except PermissionError:
    print('closed')
ws = routes.add_workspace(routes.WorkspaceInput(label='x', path=str(project)), 'alice')['id']
print(routes.files_route(ws, 'alice', max_entries=10)['files'])
print(routes.read_route(ws, routes.ReadInput(rel_path='src/app.py'), 'alice')['content'].strip())
for rel, new in (('src/app.py', 'neu'), ('src/dazu.py', 'dazu')):
    seen = routes.propose_route(ws, routes.ProposeInput(rel_path=rel, new_content=new), 'alice')
    body = routes.ApplyInput(
        rel_path=rel,
        expected_before_sha256=seen['before_sha256'],
        expected_new_content=new,
        existed=seen['existed'],
    )
    done = routes.apply_route(ws, body, 'alice')
    print(routes.undo_route(ws, routes.UndoInput(undo_id=done['undo_id']), 'alice')['path'])
shown = routes.command_route(ws, routes.CommandInput(argv=['git', 'show', 'HEAD:src/app.py']), 'alice')
print(shown['exit_code'], shown['stdout'].splitlines()[0])
try:
    (project / 'src' / 'app.py').write_text('ohne Freigabe')
except PermissionError:
    print('closed again')
'''


@pytest.mark.skipif(sys.platform != 'linux', reason='the guard resolves open folders through /proc')
def test_the_folder_is_only_open_while_a_route_works_in_it(tmp_path):
    project = make_project(tmp_path / 'home' / 'projekt')
    git = ['git', '-C', str(project), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
    for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'Anfang']):
        subprocess.run([*git, *args], check=True, env={**os.environ, 'HOME': str(tmp_path / 'home')})
    env = {**os.environ, 'HOME': str(tmp_path / 'home'), 'ODYSSEUS_DATA_DIR': str(tmp_path / 'data')}
    env['PYTHONPATH'] = str(REPOSITORY)
    done = subprocess.run(
        [sys.executable, '-c', _GUARDED, str(tmp_path)],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        'closed',
        "['README.md', 'src/app.py']",
        'def main():',
        '    return 1',
        'src/app.py',
        'src/dazu.py',
        '0 def main():',
        'closed again',
    ]
    assert (project / 'src' / 'app.py').read_text() == APP and not (project / 'src' / 'dazu.py').exists()
