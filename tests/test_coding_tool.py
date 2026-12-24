"""Das Chat-Werkzeug ``coding_workspace``: nur mit genau dem Befehlsrecht und eigenem Projektordner, nie ein Schreibzugriff,
Schlüssel bleiben verdeckt. Alles gegen echte Ordner, eine echte Datenbank und die echten Konten."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai import coding_routes as routes, coding_tool, coding_workspace as cw, specialists
from myai.base import secret_storage
from myai.base.auth import AuthManager
import myai.base.database as core_database

APP = 'def main():\n    return 1\n'
NEW = 'def main():\n    return 2\n'
SECRET = 'hunter2-geheim'
KEY = 'ghp_' + 'a1B2' * 8
MAY = {'can_use_bash': True}


def _account(**more):
    return {'password_hash': 'x', 'is_admin': False, **more}


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'test-key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    engine = create_engine(f'sqlite:///{tmp_path / "coding.sqlite"}')
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        routes.init_store(db)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


@pytest.fixture
def accounts(monkeypatch, tmp_path):
    """Sets the stored accounts of the running application; ``None`` stands for an application without accounts."""

    def use(users):
        path = tmp_path / 'auth.json'
        path.write_text(json.dumps({'users': users or {}}))
        manager = None if users is None else AuthManager(str(path))
        app = SimpleNamespace(state=SimpleNamespace(auth_manager=manager))
        monkeypatch.setitem(sys.modules, 'myai.app.application', SimpleNamespace(app=app))

    use({'alice': _account(privileges=MAY), 'bob': _account(privileges=MAY)})
    return use


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / 'project'
    (folder / 'src').mkdir(parents=True)
    (folder / 'src' / 'app.py').write_text(APP, encoding='utf-8')
    (folder / 'config.ini').write_text(f'name = seite\npassword = {SECRET}\n', encoding='utf-8')
    (folder / '.env').write_text('X=1\n', encoding='utf-8')
    subprocess.run(['git', 'init', '-q', str(folder)], check=True)
    return folder


@pytest.fixture
def ws(accounts, project):
    return register('alice', project)


def register(owner, folder, label='Seite'):
    return routes.add_workspace(routes.WorkspaceInput(label=label, path=str(folder)), owner=owner)['id']


def call(action, owner='alice', **values):
    return asyncio.run(coding_tool.tool(json.dumps({'action': action, **values}), owner))


def state(folder):
    return {
        str(path.relative_to(folder)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob('*'))
        if path.is_file()
    }


# --- Who gets it ---


def test_offered_only_with_the_right_and_an_own_folder(accounts, project):
    assert coding_tool.offered('alice') is False
    register('alice', project)
    assert coding_tool.offered('alice') is True
    assert coding_tool.offered('bob') is False
    for nobody in (None, '', 'carol', 7, ['alice']):
        assert coding_tool.offered(nobody) is False
    accounts({'alice': _account(is_admin=True)})
    assert coding_tool.offered('alice') is True


def test_the_project_folder_is_offered_in_the_chat_whether_or_not_photos_are(accounts, project, monkeypatch):
    register('alice', project)
    monkeypatch.setattr('myai.photo_chat.offered', lambda: False)
    token = specialists.specialist_request.set({'owner': 'alice', 'mode': 'chat'})
    try:
        offered = specialists.allowed_tools()
    finally:
        specialists.specialist_request.reset(token)
    assert coding_tool.TOOL in offered and 'manage_photos' not in offered


@pytest.mark.parametrize(
    'account',
    [
        _account(),
        *(_account(privileges={'can_use_bash': value}) for value in (None, False, 0, 1, '', 'true', [], ['x'], {})),
        _account(is_admin='false'),
        _account(is_admin=1),
        _account(privileges='can_use_bash'),
    ],
)
def test_anything_but_exactly_true_is_refused_also_when_called(ws, accounts, account):
    accounts({'alice': account})
    assert coding_tool.offered('alice') is False
    refused = call('list_workspaces')
    assert refused['exit_code'] == 1 and 'Befehle ausführen darf' in refused['error']


def test_without_accounts_or_a_running_application_or_database_nobody_gets_it(ws, accounts, monkeypatch):
    accounts(None)
    assert coding_tool.offered('alice') is False
    monkeypatch.delitem(sys.modules, 'myai.app.application')
    assert coding_tool.offered('alice') is False
    assert 'myai.app.application' not in sys.modules
    accounts({'alice': _account(privileges=MAY)})
    assert coding_tool.offered('alice') is True

    def broken():
        raise OSError('Datenbank weg')

    monkeypatch.setattr(core_database, 'SessionLocal', broken)
    assert coding_tool.offered('alice') is False


def test_another_persons_folder_is_not_there(ws, project):
    register('bob', project)
    for action, more in (
        ('list_files', {}),
        ('read_file', {'rel_path': 'src/app.py'}),
        ('run_check', {'check': 'git_status'}),
        ('propose_edit', {'rel_path': 'src/app.py', 'new_content': NEW}),
    ):
        for workspace_id in (ws, 'f' * 32, str(project)):
            answer = call(action, owner='bob', workspace_id=workspace_id, **more)
            assert answer == {'error': 'Diesen Projektordner gibt es nicht.', 'exit_code': 1}
    assert ws not in call('list_workspaces', owner='bob')['output']


# --- Looking and proposing, never writing ---


def test_list_read_check_and_propose_never_write(ws, project):
    before = state(project)
    listed = json.loads(call('list_workspaces')['output'])
    assert listed == {'workspaces': [{'id': ws, 'label': 'Seite'}]}
    assert call('list_files', workspace_id=ws)['output'].split('\n') == ['config.ini', 'src/app.py']
    assert APP in call('read_file', workspace_id=ws, rel_path='src/app.py')['output']
    assert 'src/' in call('run_check', workspace_id=ws, check='git_status')['output']
    assert call('run_check', workspace_id=ws, check='git_diff')['output'].endswith('Keine Ausgabe.')
    assert call('propose_edit', workspace_id=ws, rel_path='src/app.py', new_content=NEW)['exit_code'] == 0
    assert call('propose_edit', workspace_id=ws, rel_path='src/neu.py', new_content=NEW)['exit_code'] == 0
    assert state(project) == before


def test_checks_only_look_and_only_those_on_the_list(ws, monkeypatch):
    seen = []

    def run(root, argv, **options):
        seen.append((argv, options['allow_project_code']))
        return {'exit_code': 1, 'timed_out': False, 'stdout': f'token = {KEY}\n', 'stderr': ''}

    monkeypatch.setattr(cw, 'run_command_scoped', run)
    for check in coding_tool.CHECKS:
        answer = call('run_check', workspace_id=ws, check=check)
        assert answer['exit_code'] == 0 and 'fertig mit Code 1' in answer['output'] and KEY not in answer['output']
    assert seen == [
        (['git', 'status'], False),
        (['git', 'diff'], False),
        (['git', 'log', '-n', '10', '--oneline'], False),
        (['ruff', 'check'], False),
    ]
    for check in ('pytest', 'git push', ''):
        assert 'gibt es nicht' in call('run_check', workspace_id=ws, check=check)['error']
    assert len(seen) == 4


def test_a_proposal_carries_what_the_card_needs_and_applies_as_shown(ws, project):
    answer = call('propose_edit', workspace_id=ws, rel_path='./src/app.py', new_content=NEW)
    proposal = answer['coding_proposal']
    assert len(proposal.pop('proposal_id')) == 32
    diff = proposal.pop('diff')
    assert '-    return 1\n' in diff and '+    return 2\n' in diff
    assert proposal == {
        'workspace_id': ws,
        'workspace_label': 'Seite',
        'rel_path': 'src/app.py',
        'redacted': False,
        'before_sha256': hashlib.sha256(APP.encode()).hexdigest(),
        'after_sha256': hashlib.sha256(NEW.encode()).hexdigest(),
        'existed': True,
        'new_content': NEW,
        'summary': 'Änderung: 1 Zeile neu, 1 Zeile weg.',
    }
    assert 'noch nichts gespeichert' in answer['output']

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes._owner] = lambda: 'alice'
    with TestClient(app) as client:
        base = f'/api/myai/coding/workspaces/{ws}'
        body = {
            'rel_path': proposal['rel_path'],
            'expected_before_sha256': proposal['before_sha256'],
            'expected_new_content': proposal['new_content'],
            'existed': proposal['existed'],
        }
        applied = client.post(f'{base}/apply', json=body)
        assert applied.status_code == 200 and applied.json()['after_sha256'] == proposal['after_sha256']
        assert (project / 'src' / 'app.py').read_text() == NEW
        assert client.post(f'{base}/apply', json=body).status_code == 409
        assert client.post(f'{base}/undo', json={'undo_id': applied.json()['undo_id']}).status_code == 200
    assert (project / 'src' / 'app.py').read_text() == APP


def test_a_new_file_and_windows_line_ends(ws, project):
    fresh = call('propose_edit', workspace_id=ws, rel_path='src/neu.py', new_content=NEW)['coding_proposal']
    assert fresh['existed'] is False and fresh['before_sha256'] is None and fresh['summary'] == 'Neue Datei: 2 Zeilen.'
    (project / 'win.txt').write_bytes(b'eins\r\nzwei\r\n')
    kept = call('propose_edit', workspace_id=ws, rel_path='win.txt', new_content='eins\ndrei\n')['coding_proposal']
    assert kept['new_content'] == 'eins\r\ndrei\r\n' and '1 Zeile neu, 1 Zeile weg' in kept['summary']


@pytest.mark.parametrize(
    'rel_path', ['../aussen.txt', '/etc/passwd', '.env', '.git/config', 'link.txt', 'C:/x', '~/x', '', 'src']
)
def test_paths_outside_private_files_and_folders_are_refused(ws, project, tmp_path, rel_path):
    (tmp_path / 'aussen.txt').write_text('draussen')
    os.symlink(tmp_path / 'aussen.txt', project / 'link.txt')
    for action, more in (('read_file', {}), ('propose_edit', {'new_content': 'x\n'})):
        answer = call(action, workspace_id=ws, rel_path=rel_path, **more)
        assert answer['exit_code'] == 1 and answer['error'] and 'draussen' not in str(answer)


# --- Secrets and size ---


def test_secrets_are_hidden_and_a_placeholder_never_becomes_a_proposal(ws):
    read = call('read_file', workspace_id=ws, rel_path='config.ini')['output']
    assert SECRET not in read and '[entfernt]' in read and 'verdeckt' in read
    seen = 'name = laden\npassword = [entfernt]\n'
    for rel_path in ('config.ini', 'neu.ini'):
        answer = call('propose_edit', workspace_id=ws, rel_path=rel_path, new_content=seen)
        assert set(answer) == {'error', 'exit_code'} and 'Platzhalter' in answer['error']
    clipped = call('propose_edit', workspace_id=ws, rel_path='src/app.py', new_content='a\n[… gekürzt …]\nb\n')
    assert 'gekürzt' in clipped['error']
    key = call('propose_edit', workspace_id=ws, rel_path='src/app.py', new_content=f'KEY = "{KEY}"\n')
    assert 'Schlüssel' in key['error'] and KEY not in str(key)


def test_a_file_with_secrets_is_refused_for_chat_proposals(ws):
    answer = call('propose_edit', workspace_id=ws, rel_path='config.ini', new_content='name = laden\n')
    assert answer['exit_code'] == 1 and SECRET not in str(answer) and 'Passwörter oder Schlüssel' in answer['error']
    unchanged = call(
        'propose_edit', workspace_id=ws, rel_path='src/app.py', new_content='password = "super-secret-value"\n'
    )
    assert unchanged['exit_code'] == 1 and 'super-secret-value' not in str(unchanged)


def test_huge_proposals_and_files_are_refused(ws, project):
    most = coding_tool.MAX_CONTENT_CHARS
    big = call('propose_edit', workspace_id=ws, rel_path='gross.txt', new_content='a' * (most + 1))
    assert set(big) == {'error', 'exit_code'} and 'zu groß' in big['error']
    assert call('propose_edit', workspace_id=ws, rel_path='gross.txt', new_content='a' * most)['exit_code'] == 0
    many = call('propose_edit', workspace_id=ws, rel_path='viele.txt', new_content='a\n' * (most // 2))
    assert many['exit_code'] == 0 and len(many['coding_proposal']['diff']) <= coding_tool.MAX_DIFF_CHARS
    (project / 'viele.txt').write_text('b\n' * (most // 2))
    both = call('propose_edit', workspace_id=ws, rel_path='viele.txt', new_content='a\n' * (most // 2))
    assert 'zu groß' in both['error']
    # Read only in part: what the model saw must not replace the whole file.
    (project / 'lang.txt').write_text('z' * (most + 10))
    part = call('read_file', workspace_id=ws, rel_path='lang.txt')['output']
    assert part.count('z') < most + 10 and 'Nur die ersten' in part
    assert 'zu groß' in call('propose_edit', workspace_id=ws, rel_path='lang.txt', new_content='z\n')['error']


# --- The contract with the agent loop ---


@pytest.mark.parametrize(
    'content',
    [
        '',
        'kein json',
        '[]',
        '{"action": "apply"}',
        '{"action": ["read_file"]}',
        '{"action": "list_files"}',
        '{"action": "list_workspaces", "path": "/etc"}',
        '{"action": "run_check", "workspace_id": "x", "check": "git_status", "argv": ["ls"]}',
        '{"action": "list_files", "workspace_id": {"id": 1}}',
    ],
)
def test_bad_calls_get_one_german_sentence(ws, content):
    answer = asyncio.run(coding_tool.tool(content, 'alice'))
    assert set(answer) == {'error', 'exit_code'} and answer['exit_code'] == 1


def test_unpaired_surrogates_are_refused(ws):
    answer = call('propose_edit', workspace_id=ws, rel_path='src/app.py', new_content='\ud800\n')
    assert set(answer) == {'error', 'exit_code'}


def test_schema_follows_the_tool_contract():
    function = coding_tool.SCHEMA['function']
    assert coding_tool.TOOL == function['name'] == 'coding_workspace'
    assert 'Schreibt NIE' in function['description'] and '„Übernehmen“' in function['description']
    properties = function['parameters']['properties']
    assert properties['action']['enum'] == list(coding_tool._ACTIONS) == list(coding_tool._FIELDS)
    assert {name for fields in coding_tool._FIELDS.values() for name in fields} == set(properties) - {'action'}
