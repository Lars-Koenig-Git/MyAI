"""Umbaupaket 13b: Vorhaben, the projects in an add-on's own area, apart from normal projects. Synthetic data only."""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request

from test_assistant_credentials import database  # noqa: F401
from myai import assistant, project_items
from myai.api import document_routes, project_routes
from myai.app.packages import store
from myai.app.packages.extensions import ExtensionError
from myai.app.packages.routes import router as package_router
from myai.base.database import (
    Document,
    DocumentVersion,
    Note,
    Project,
    ProjectChatMail,
    ProjectEvent,
    ProjectFileVersion,
    ProjectSource,
    Session,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools' / 'packages'))
from build_package import build  # noqa: E402

SOURCE = Path(__file__).parent / 'data' / 'package-ideen'
API = '/api/myai/extensions'
NAMES = """
def umbenennen(daten, eingabe):
    daten.rename_project(eingabe['ziel'], eingabe['name'])
    return {'ok': True}


def anlegen(daten, eingabe):
    daten.add_project(eingabe['name'])
    return {'ok': True}


def register():
    text = {'type': 'string', 'maxLength': 256}
    done = {'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok']}
    return {
        'contract': 2,
        'area': {'name': 'Namen', 'icon': 'web/icon.svg'},
        'tiles': [{'id': 'zaehler', 'name': 'Namen'}],
        'commands': [
            {'id': 'umbenennen', 'name': 'Umbenennen', 'description': 'Benennt ein Vorhaben um.',
             'input': {'type': 'object', 'properties': {'ziel': text, 'name': text}, 'required': ['ziel', 'name']},
             'output': done, 'run': umbenennen},
            {'id': 'anlegen', 'name': 'Anlegen', 'description': 'Legt ein Vorhaben an.',
             'input': {'type': 'object', 'properties': {'name': text}, 'required': ['name']},
             'output': done, 'run': anlegen},
        ],
        'web': 'web/start.js',
    }
"""


def _chat(identifier, owner, folder):
    return Session(id=identifier, owner=owner, name=identifier, model='', endpoint_url='', headers={}, folder=folder)


@pytest.fixture
def world(tmp_path, monkeypatch, database):  # noqa: F811
    from myai.base import database as core

    for model in (
        Project,
        ProjectSource,
        ProjectFileVersion,
        ProjectEvent,
        ProjectChatMail,
        Document,
        DocumentVersion,
        Note,
    ):
        model.__table__.create(database, checkfirst=True)
    monkeypatch.setattr(core, 'SessionLocal', assistant.SessionLocal)
    for module in (document_routes, project_routes):
        monkeypatch.setattr(module, 'SessionLocal', assistant.SessionLocal)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes_raw()
    served = {}

    def source(key, name, entry=None):
        folder = tmp_path / f'source-{key}'
        if not folder.exists():
            shutil.copytree(SOURCE, folder)
            (folder / 'package.json').write_text(
                json.dumps({'id': key, 'name': name, 'version': 1, 'min_app': 1, 'max_app': 999999}), encoding='utf-8'
            )
            if entry is not None:
                shutil.rmtree(folder / 'python')
                (folder / 'entry.py').write_text(entry, encoding='utf-8')
        return folder

    offers = {
        'ideen': ('Ideenzähler', None),
        'andere': ('Andere Ideen', None),
        'namen': ('Namen', NAMES),
    }
    packages = tmp_path / 'packages'
    packages.mkdir()
    manager = store.PackageStore(
        packages,
        5,
        tuple(store.Offer(key, name, f'https://example.invalid/{key}', public) for key, (name, _) in offers.items()),
        lambda url: served[url.rsplit('/', 1)[1]],
    )

    def put(key='ideen', action='install'):
        name, entry = offers[key]
        served[key] = build(source(key, name, entry), signer, 1)
        return manager.change(key, action)

    for key in offers:
        put(key)
        for person in ('alice', 'bob'):
            manager.extensions.grant(person, key, 1, True)
    app = FastAPI()
    app.state.packages = manager
    app.state.upload_handler = None
    app.state.auth_manager = SimpleNamespace(
        is_admin=lambda owner: False,
        get_username_for_token=lambda token: token,
        get_privileges=lambda user: {'can_use_documents': True},
    )

    @app.middleware('http')
    async def identity(request: Request, call_next):
        person = request.cookies.get('odysseus_session') or request.headers.get('x-user', 'alice')
        request.state.current_user = person
        request.state.api_token = False
        return await call_next(request)

    app.include_router(project_routes.router)
    app.include_router(document_routes.setup_document_routes(None))
    app.include_router(package_router)
    return SimpleNamespace(store=manager, use=manager.extensions, put=put, app=app)


def _call(app, method, path, person='alice', **options):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url='http://test', cookies={'odysseus_session': person}
        ) as client:
            return await client.request(method, path, **options)

    return asyncio.run(run())


def _refused(status, call, *args):
    with pytest.raises(ExtensionError) as refused:
        call(*args)
    assert refused.value.status == status, refused.value
    return str(refused.value)


def test_fifty_vorhaben_stay_apart_from_normal_projects_in_every_list(world):
    with assistant.SessionLocal.begin() as db:
        for number in range(7):
            db.add(Project(id=f'normal-{number}', owner='alice', name=f'Projekt {number}'))
        db.add(_chat('loose', 'alice', 'Alter Ordner'))
    made = [world.use.add_project('alice', 'ideen', 1, f'Vorhaben {number:02}') for number in range(50)]
    with assistant.SessionLocal.begin() as db:
        db.add(_chat('in-vorhaben', 'alice', 'Vorhaben 03'))
        db.add(Document(id='doc-v', owner='alice', title='Plan', current_content='x', project_id=made[3]['id']))
        db.add(Document(id='doc-n', owner='alice', title='Liste', current_content='y', project_id='normal-1'))

    normal = _call(world.app, 'GET', '/api/projects').json()
    # Seven projects and the bare chat folder; no Vorhaben and not the folder of the chat filed in one.
    assert sorted(item['name'] for item in normal) == ['Alter Ordner', *(f'Projekt {n}' for n in range(7))]
    assert {item['area'] for item in normal} == {None}
    assert len(world.use.area_projects('alice', 'ideen')) == 50
    assert [item['name'] for item in world.use.area_projects('alice', 'ideen')][:2] == ['Vorhaben 00', 'Vorhaben 01']
    looked_up = _call(world.app, 'GET', '/api/projects?areas=true').json()
    assert len(looked_up) == 58
    found = next(item for item in looked_up if item['name'] == 'Vorhaben 03')
    assert found['area'] == 'ideen' and found['chat_count'] == 1

    # Documents of a Vorhaben carry its area, normal ones none.
    library = _call(world.app, 'GET', '/api/documents/library').json()['documents']
    assert {doc['title']: doc['project_area'] for doc in library} == {'Plan': 'ideen', 'Liste': None}

    # „Neues Projekt“ or a folder name never hands out a Vorhaben; renaming onto one is refused.
    refused = _call(world.app, 'POST', '/api/projects', json={'name': 'Vorhaben 07'})
    assert refused.status_code == 409 and 'Namen gibt es schon' in refused.json()['detail']
    assert _call(world.app, 'POST', '/api/projects', json={'name': 'Alter Ordner'}).json()['area'] is None
    assert (
        _call(world.app, 'POST', '/api/projects/rename', json={'old_name': 'Projekt 1', 'new_name': 'Vorhaben 07'})
    ).status_code == 409
    # A Vorhaben gets no new normal project of the same name from another person either.
    assert _call(world.app, 'POST', '/api/projects', json={'name': 'Vorhaben 07'}, person='bob').json()['area'] is None


def test_an_appointment_in_a_vorhaben_names_its_area(world):
    made = world.use.add_project('alice', 'ideen', 1, 'Markt')
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='haus', owner='alice', name='Haus'))
        db.add(ProjectEvent(event_uid='markt', owner='alice', project_id=made['id']))
        db.add(ProjectEvent(event_uid='arzt', owner='alice', project_id='haus'))

    def filed(uid):
        return _call(world.app, 'GET', '/api/projects/event-project', params={'uid': uid}).json()['project']

    assert filed('markt') == {'id': made['id'], 'name': 'Markt', 'area': 'ideen'}
    assert filed('arzt') == {'id': 'haus', 'name': 'Haus'}


def test_a_package_sees_and_changes_only_its_own_vorhaben(world):
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='normal', owner='alice', name='Haus'))
    mine = world.use.add_project('alice', 'ideen', 1, '  Töpferei   bekannter machen ')
    assert mine['name'] == 'Töpferei bekannter machen'
    other = world.use.add_project('alice', 'andere', 1, 'Fremdes Vorhaben')
    assert world.use.area_projects('alice', 'ideen') == [mine]
    assert world.use.area_projects('alice', 'andere') == [other]
    # The second account sees nothing, and a name another kind of project holds says only that it is taken.
    assert world.use.area_projects('bob', 'ideen') == []
    assert 'Namen gibt es schon' in _refused(409, world.use.add_project, 'alice', 'ideen', 1, 'Haus')
    _refused(409, world.use.add_project, 'alice', 'ideen', 1, 'Fremdes Vorhaben')
    _refused(400, world.use.add_project, 'alice', 'ideen', 1, '   ')
    _refused(400, world.use.add_project, 'alice', 'ideen', 1, 'Assistant')
    # Normal projects, another package's Vorhaben and other people's are unknown to the package.
    for project_id, person in (('normal', 'alice'), (other['id'], 'alice'), (mine['id'], 'bob')):
        _refused(404, world.use.rename_project, person, 'ideen', 1, project_id, 'Neu')
        _refused(404, world.use.remove_project, person, 'ideen', 1, project_id)
    renamed = world.use.rename_project('alice', 'ideen', 1, mine['id'], 'Töpferei')
    assert renamed == {'id': mine['id'], 'name': 'Töpferei'}
    world.use.grant('alice', 'ideen', 1, False)
    _refused(403, world.use.area_projects, 'alice', 'ideen')
    _refused(403, world.use.add_project, 'alice', 'ideen', 1, 'Noch eins')
    world.use.grant('alice', 'ideen', 1, True)
    _refused(409, world.use.add_project, 'alice', 'ideen', 2, 'Falsche Fassung')

    # Deleting goes the way a project is deleted: chats and documents stay, without a project.
    with assistant.SessionLocal.begin() as db:
        db.add(_chat('chat-t', 'alice', 'Töpferei'))
        db.add(Document(id='doc-t', owner='alice', title='Plan', current_content='x', project_id=mine['id']))
    assert world.use.remove_project('alice', 'ideen', 1, mine['id']) == {'deleted': True}
    assert world.use.area_projects('alice', 'ideen') == []
    with assistant.SessionLocal() as db:
        assert db.get(Session, 'chat-t').folder is None
        assert db.get(Document, 'doc-t').project_id is None
        assert {row.id for row in db.query(Project)} == {'normal', other['id']}


def test_package_commands_work_only_in_the_projects_of_their_kind(world):
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='normal', owner='alice', name='Haus'))
    mine = world.use.add_project('alice', 'ideen', 1, 'Ideen sammeln')
    other = world.use.add_project('alice', 'andere', 1, 'Woanders')
    run = world.use.command
    assert run('alice', 'ideen', mine['id'], 1, 'zaehlen', {'schritt': 2})['output']['zaehler'] == 2
    for project_id in ('normal', other['id']):
        _refused(404, run, 'alice', 'ideen', project_id, 1, 'stand', {})
    _refused(404, run, 'bob', 'ideen', mine['id'], 1, 'stand', {})

    # In Python a command reads and adds the Vorhaben of its own area only, kept with its values.
    listed = run('alice', 'ideen', mine['id'], 1, 'vorhaben', {})
    assert listed == {'output': {'vorhaben': [mine]}, 'changed': False}
    added = run('alice', 'ideen', mine['id'], 1, 'anlegen', {'name': 'Aus dem Chat'})
    assert added['changed'] and [item['name'] for item in added['output']['vorhaben']] == [
        'Aus dem Chat',
        'Ideen sammeln',
    ]
    assert [item['name'] for item in world.use.area_projects('alice', 'ideen')] == ['Aus dem Chat', 'Ideen sammeln']
    _refused(409, run, 'alice', 'ideen', mine['id'], 1, 'anlegen', {'name': 'Haus'})
    assert len(world.use.area_projects('alice', 'ideen')) == 2


def _meanwhile(monkeypatch, change):
    """``change`` runs once after the command and before its result is stored, as a click on another device would."""
    from myai.app.packages import schema

    fits = schema.fits

    def checked(spec, value):
        if value == {'ok': True} and not getattr(checked, 'done', False):
            checked.done = True
            change()
        return fits(spec, value)

    monkeypatch.setattr(schema, 'fits', checked)


@pytest.mark.parametrize('kind', ['normal', 'other area'])
def test_a_command_renames_only_the_vorhaben_it_was_given(world, monkeypatch, kind):
    """Deleted meanwhile and its name given to another project: the command renames nothing."""
    here = world.use.add_project('alice', 'namen', 1, 'Offen')
    target = world.use.add_project('alice', 'namen', 1, 'Ziel')

    def change():
        world.use.remove_project('alice', 'namen', 1, target['id'])
        if kind == 'normal':
            with assistant.SessionLocal.begin() as db:
                project_items.find_or_add(db, 'alice', 'Ziel')
        else:
            world.use.add_project('alice', 'ideen', 1, 'Ziel')

    _meanwhile(monkeypatch, change)
    message = _refused(
        404,
        world.use.command,
        'alice',
        'namen',
        here['id'],
        1,
        'umbenennen',
        {'ziel': target['id'], 'name': 'Gekapert'},
    )
    assert message == 'Dieses Vorhaben gibt es nicht.'
    with assistant.SessionLocal() as db:
        assert {row.name: row.package_id for row in db.query(Project)} == {
            'Offen': 'namen',
            'Ziel': None if kind == 'normal' else 'ideen',
        }
    # Without anything in between the command renames its own Vorhaben, with its chats.
    with assistant.SessionLocal.begin() as db:
        db.add(_chat('chat-offen', 'alice', 'Offen'))
    assert world.use.command('alice', 'namen', here['id'], 1, 'umbenennen', {'ziel': here['id'], 'name': 'Neu'})[
        'changed'
    ]
    with assistant.SessionLocal() as db:
        assert db.get(Project, here['id']).name == 'Neu' and db.get(Session, 'chat-offen').folder == 'Neu'


def test_a_name_taken_while_the_command_ran_is_refused_clearly(world, monkeypatch):
    here = world.use.add_project('alice', 'namen', 1, 'Offen')

    def change():
        with assistant.SessionLocal.begin() as db:
            db.add(Project(id='spaeter', owner='alice', name='Neu'))
        # As if the other project were written between MyAI's check and its own write.
        monkeypatch.setattr(project_items, '_taken', lambda *args, **kwargs: False)

    _meanwhile(monkeypatch, change)
    message = _refused(409, world.use.command, 'alice', 'namen', here['id'], 1, 'anlegen', {'name': 'Neu'})
    assert message == 'Diesen Namen gibt es schon. Wähle bitte einen anderen.'
    assert [item['name'] for item in world.use.area_projects('alice', 'namen')] == ['Offen']


def test_the_browser_routes_and_the_count_in_the_package_list(world):
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='normal', owner='alice', name='Haus'))
    base = API + '/ideen/area/projects'
    made = _call(world.app, 'POST', base, json={'version': 1, 'name': 'Sommerfest'})
    assert made.status_code == 200, made.text
    project = made.json()
    assert _call(world.app, 'GET', base).json() == {'projects': [project]}
    assert _call(world.app, 'GET', base, person='bob').json() == {'projects': []}
    assert _call(world.app, 'PUT', base + '/normal', json={'version': 1, 'name': 'X'}).status_code == 404
    assert _call(world.app, 'PUT', base + '/' + project['id'], json={'version': 1, 'name': 'Fest'}).json()['name'] == (
        'Fest'
    )
    assert _call(world.app, 'DELETE', base + '/normal?version=1').status_code == 404
    entries = {item['id']: item for item in _call(world.app, 'GET', API + '/data').json()['items']}
    assert entries['ideen'] == {'id': 'ideen', 'entries': 0, 'projects': 1}
    assert _call(world.app, 'DELETE', base + '/' + project['id'] + '?version=1').json() == {'deleted': True}
    assert _call(world.app, 'GET', base).json() == {'projects': []}


def test_vorhaben_outlive_the_package_and_come_back_with_it(world):
    mine = world.use.add_project('alice', 'ideen', 1, 'Bleibt')
    world.use.command('alice', 'ideen', mine['id'], 1, 'zaehlen', {'schritt': 3})
    world.store.change('ideen', 'remove')
    _refused(409, world.use.area_projects, 'alice', 'ideen')
    # Nowhere among the normal projects, but kept and counted in the package list.
    assert _call(world.app, 'GET', '/api/projects').json() == []
    assert {item['id']: item['projects'] for item in world.use.entries('alice')}['ideen'] == 1
    with assistant.SessionLocal() as db:
        assert [row.name for row in project_items.area_projects(db, 'alice', 'ideen')] == ['Bleibt']
    world.put('ideen')
    world.use.grant('alice', 'ideen', 1, True)
    assert world.use.area_projects('alice', 'ideen') == [mine]
    assert world.use.command('alice', 'ideen', mine['id'], 1, 'stand', {})['output']['zaehler'] == 3


def test_the_boundary_lets_the_area_addresses_through():
    import re

    from myai.app import boundary

    source = Path(boundary.__file__).read_text(encoding='utf-8')
    patterns = [re.compile(pattern) for pattern in re.findall(r"r'(/api/myai/extensions/[^']+)'", source)]
    allowed = lambda path: any(pattern.fullmatch(path) for pattern in patterns)  # noqa: E731
    assert allowed('/api/myai/extensions/ideen/area/projects')
    assert allowed('/api/myai/extensions/ideen/area/projects/0f1e-2d3c')
    assert not allowed('/api/myai/extensions/ideen/area/projects/a/b')
    assert not allowed('/api/myai/extensions/Ideen/area/projects')


def test_the_boundary_lets_the_steps_of_a_run_through(monkeypatch):
    """Die eine Adresse für alle Läufe und die Liste für „Automationen“; ein fremdes Paket-Kürzel nicht."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.app.boundary import DemoBoundary

    app = FastAPI()
    app.add_api_route('/api/myai/extensions/{p}/projects/{q}/runs/{r}/{s}', lambda: {}, methods=['POST', 'PUT'])
    app.add_api_route('/api/myai/extensions/{p}/runs/{r}/{s}', lambda: {}, methods=['POST'])
    app.add_api_route('/api/myai/extensions/runs', lambda: {}, methods=['GET'])
    monkeypatch.setenv('APP_PORT', '8765')
    app.add_middleware(DemoBoundary)
    client = TestClient(app, base_url='http://127.0.0.1:8765')
    base = '/api/myai/extensions/ideen/projects/abc-1/runs/sammeln/start'
    assert client.post(base).status_code == 200
    assert client.post('/api/myai/extensions/ideen/runs/sammeln/suche').status_code == 200
    assert client.get('/api/myai/extensions/runs').status_code == 200
    assert client.put(base).status_code == 503
    assert client.post(base.replace('ideen', 'Ideen')).status_code == 503
