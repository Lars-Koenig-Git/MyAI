"""Run signed add-on code only for its own person, project and version. Synthetic data only."""

import base64
import json
import sys
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai.app.packages import store
from myai.app.packages.extensions import ExtensionError
from myai.app.packages.format import PackageError
from myai.app.packages.routes import router
from myai.base import database
from myai.tables.use import MAX_TABLE_CHANGES
from myai.base.middleware import INTERNAL_TOOL_HEADER

API = '/api/myai/extensions'
ENTRY = """
import package_probe

def stand(data, given):
    return {key: data.get(key, 0) for key in ('a', 'b')}

def run(data, given):
    package_probe.during()
    key = given['key']
    data.set(key, data.get(key, 0) + 1)
    return stand(data, {})

def register():
    package_probe.registered.append(__name__)
    output = {'type': 'object', 'properties': {'a': {'type': 'integer'}, 'b': {'type': 'integer'}},
              'required': ['a', 'b']}
    return {
        'contract': 2,
        'area': {'name': 'Beispielbereich', 'icon': 'web/icon.svg'},
        'tiles': [{'id': 'stand', 'name': 'Zwei Zähler'}],
        'commands': [
            {'id': 'stand', 'name': 'Stand', 'description': 'Zeigt den Stand.',
             'input': {'type': 'object'}, 'output': output, 'run': stand},
            {'id': 'zaehlen', 'name': 'Zählen', 'description': 'Zählt eins dazu.',
             'input': {'type': 'object', 'properties': {'key': {'type': 'string', 'enum': ['a', 'b']}},
                       'required': ['key']}, 'output': output, 'run': run},
        ],
    }
"""


def stand(use, owner, package, project, version=1):
    return use.command(owner, package, project, version, 'stand', {})['output']


def count(use, owner, package, project, version, key):
    return use.command(owner, package, project, version, 'zaehlen', {'key': key})['output']


def seed_values(db, owner, package, project, version, values):
    """Populate large synthetic fixtures in one transaction."""
    from myai.app.packages import data

    data._tables(db)
    now = database.utcnow_naive()
    db.add_all(
        database.PackageData(
            owner=owner,
            package_id=package,
            project_id=project,
            key=key,
            value=data.encode(value),
            data_version=version,
            changed_at=now,
        )
        for key, value in values.items()
    )
    db.flush()


@pytest.fixture
def probe(monkeypatch):
    module = SimpleNamespace(registered=[], during=lambda: None)
    monkeypatch.setitem(sys.modules, 'package_probe', module)
    return module


@pytest.fixture
def projects(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///' + str(tmp_path / 'projects.db'))
    database.Project.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as db:
        for identifier, owner in (('garden', 'alice'), ('house', 'alice'), ('boat', 'bob')):
            db.add(database.Project(id=identifier, owner=owner, name=identifier, package_id="test"))
        db.add(database.Project(id="elsewhere", owner="alice", name="Elsewhere", package_id="other"))
        db.commit()
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    yield
    engine.dispose()


@pytest.fixture
def world(tmp_path, probe, projects):
    signer = Ed25519PrivateKey.generate()
    offers = tuple(
        store.Offer(key, name, f'https://example.invalid/{key}', signer.public_key().public_bytes_raw())
        for key, name in (('test', 'Beispiel'), ('other', 'Anderes'))
    )
    served = {}

    def signed(version=1, entry=ENTRY, key='test'):
        files = {'readme.txt': ''}
        if entry is not None:
            files['web/icon.svg'] = base64.b64encode(b'<svg/>').decode()
            files['entry.py'] = base64.b64encode(entry.encode()).decode()
        name = {'test': 'Beispiel', 'other': 'Anderes'}[key]
        data = dict(format=1, id=key, name=name, version=version, min_app=1, max_app=9, files=files)
        payload = json.dumps(data).encode()
        return signer.sign(payload) + payload

    def opened():
        return store.PackageStore(tmp_path, 5, offers, lambda url: served[url.rsplit('/', 1)[1]])

    manager = opened()

    def put(action='install', key='test', **fields):
        served[key] = signed(key=key, **fields)
        return manager.change(key, action)

    return SimpleNamespace(store=manager, use=manager.extensions, put=put, signed=signed, opened=opened)


@pytest.fixture
def client(world):
    app = FastAPI()
    app.state.packages = world.store
    app.state.auth_manager = SimpleNamespace(
        is_admin=lambda owner: owner == 'admin', get_username_for_token=lambda token: token
    )

    @app.middleware('http')
    async def session(request, call_next):
        request.state.current_user = request.cookies.get('odysseus_session') or request.headers.get('x-test-user')
        return await call_next(request)

    app.include_router(router)
    with TestClient(app) as browser:
        yield browser


def _as(client, person):
    client.cookies.clear()
    client.cookies.set('odysseus_session', person)


def _refused(status, call, *args):
    with pytest.raises(ExtensionError) as refused:
        call(*args)
    assert refused.value.status == status


def test_each_person_uses_only_their_own_projects_after_granting(world, client, probe):
    world.put()
    base = API + '/test/projects/garden'
    path = base + '/commands/zaehlen'
    command = {'version': 1, 'input': {'key': 'a'}}
    assert client.get(API).status_code == 401
    assert client.get(API, headers={'x-test-user': 'alice'}).status_code == 403

    _as(client, 'alice')
    (item,) = client.get(API).json()['items']
    assert item['contract'] == 2 and item['granted'] is False
    assert client.get(base).status_code == 404
    assert client.post(path, json=command).status_code == 403
    assert client.post(API + '/test/grant', json={'version': 2, 'granted': True}).status_code == 409
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': 'yes'}).status_code == 422
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': True}).json() == {'granted': True}
    assert client.get(API).json()['items'][0]['granted'] is True
    assert client.post(path, json=command).json() == {'output': {'a': 1, 'b': 0}, 'changed': True}
    assert client.post(path, json={'version': 1, 'input': {'key': 'c'}}).status_code == 400
    assert client.post(path, json={**command, 'version': 2}).status_code == 409
    assert stand(world.use, 'alice', 'test', 'house') == {'a': 0, 'b': 0}
    assert client.post(path, json=command, headers={INTERNAL_TOOL_HEADER: 'test'}).status_code == 403
    for foreign in ('boat', 'missing', 'elsewhere'):
        assert client.post(f'{API}/test/projects/{foreign}/commands/zaehlen', json=command).status_code == 404
    # Bob is not an administrator, needs their own permission and never reaches Alice's project.
    _as(client, 'bob')
    assert client.get(API).json()['items'][0]['granted'] is False
    _refused(403, stand, world.use, 'bob', 'test', 'boat')
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': True}).is_success
    assert stand(world.use, 'bob', 'test', 'boat') == {'a': 0, 'b': 0}
    assert client.post(path, json=command).status_code == 404
    assert client.get('/api/myai/packages').status_code == 403

    _as(client, 'alice')
    assert client.post(API + '/test/grant', json={'version': 1, 'granted': False}).json() == {'granted': False}
    assert client.post(path, json=command).status_code == 403
    assert stand(world.use, 'bob', 'test', 'boat') == {'a': 0, 'b': 0}
    _refused(401, stand, world.use, '', 'test', 'garden')


@pytest.mark.parametrize(
    'broken',
    [
        'def register(:',
        'raise RuntimeError("synthetic")',
        'raise SystemExit(3)',
        'x = 1',
        'def register():\n    return {}',
        ENTRY.replace("'run': run", "'run': None"),
        ENTRY.replace("'id': 'zaehlen'", "'id': 'stand'"),
        ENTRY.replace("'Zwei Zähler'", "''"),
        ENTRY.replace("'contract': 2,", ''),
        ENTRY.replace("'contract': 2,", "'contract': 2.0,"),
    ],
)
def test_a_broken_entry_is_refused_before_it_replaces_anything(world, broken, tmp_path):
    with pytest.raises(PackageError, match='starten'):
        world.put(entry=broken)
    assert world.store.load('test') is None
    world.put()
    world.use.grant('alice', 'test', 1, True)
    count(world.use, 'alice', 'test', 'garden', 1, 'a')
    installed = (tmp_path / 'addon-test.myai').read_bytes()
    with pytest.raises(PackageError, match='starten'):
        world.put('update', version=2, entry=broken)
    assert (tmp_path / 'addon-test.myai').read_bytes() == installed
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 2, 'b': 0}


def test_update_and_removal_void_permissions_and_earlier_commands_but_keep_the_data(world):
    world.put()
    world.use.grant('alice', 'test', 1, True)
    count(world.use, 'alice', 'test', 'garden', 1, 'a')

    world.put('update', version=2)
    assert world.use.listings('alice')[0]['granted'] is False
    _refused(403, stand, world.use, 'alice', 'test', 'garden', 2)
    _refused(409, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    _refused(409, world.use.grant, 'alice', 'test', 1, True)
    world.use.grant('alice', 'test', 2, True)
    assert stand(world.use, 'alice', 'test', 'garden', 2) == {'a': 1, 'b': 0}

    world.store.change('test', 'remove')
    assert world.use.listings('alice') == []
    _refused(409, stand, world.use, 'alice', 'test', 'garden')
    _refused(409, count, world.use, 'alice', 'test', 'garden', 2, 'a')
    world.put(version=2)
    _refused(403, count, world.use, 'alice', 'test', 'garden', 2, 'a')
    world.use.grant('alice', 'test', 2, True)
    assert count(world.use, 'alice', 'test', 'garden', 2, 'a') == {'a': 2, 'b': 0}


@pytest.mark.parametrize(
    'meanwhile, status',
    [
        (lambda world: world.use.grant('alice', 'test', 1, False), 403),
        (lambda world: [world.use.grant('alice', 'test', 1, given) for given in (False, True)], 403),
        (lambda world: world.put('update', version=2), 409),
        (lambda world: world.store.change('test', 'remove'), 409),
    ],
)
def test_a_running_action_loses_its_result_with_its_permission(world, probe, meanwhile, status):
    world.put()
    world.use.grant('alice', 'test', 1, True)
    probe.during = lambda: meanwhile(world)
    _refused(status, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    probe.during = lambda: None
    if status == 403:
        world.use.grant('alice', 'test', 1, True)
        assert stand(world.use, 'alice', 'test', 'garden') == {'a': 0, 'b': 0}


def test_entry_registers_once_per_store_and_version(world, probe):
    world.put()
    for _ in range(3):
        world.use.listings('alice')
        world.use.grant('alice', 'test', 1, True)
        count(world.use, 'alice', 'test', 'garden', 1, 'a')
    assert probe.registered == ['myai_addon_test']
    world.put('update', version=2)
    world.use.listings('alice')
    world.use.listings('bob')
    assert len(probe.registered) == 2
    restarted = world.opened()
    restarted.extensions.listings('alice')
    restarted.extensions.listings('alice')
    assert len(probe.registered) == 3
    assert restarted.extensions.listings('alice')[0]['granted'] is False
    assert 'myai_addon_test' not in sys.modules


def test_failures_stay_in_their_package(world, probe, tmp_path):
    world.put(key='other')
    world.put()
    for key in ('test', 'other'):
        world.use.grant('alice', key, 1, True)

    def fail():
        raise SystemExit(1)

    probe.during = fail
    _refused(502, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    probe.during = lambda: None
    assert stand(world.use, 'alice', 'test', 'garden') == {'a': 0, 'b': 0}
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 1, 'b': 0}

    # Bytes that reached the disk without the install check: unreadable, then signed but broken.
    for raw in (b'damaged', world.signed(entry='raise RuntimeError()')):
        (tmp_path / 'addon-test.myai').write_bytes(raw)
        assert [item['id'] for item in world.use.listings('alice')] == ['other']
        assert count(world.use, 'alice', 'other', 'elsewhere', 1, 'b')['b'] >= 1


def test_data_packages_stay_valid_and_offer_no_action(world):
    world.put(entry=None)
    assert world.store.load('test').files == {'readme.txt': b''}
    assert world.store.listings()[0]['version'] == 1
    assert world.use.listings('alice') == []
    _refused(404, world.use.grant, 'alice', 'test', 1, True)
    _refused(404, world.use.grant, 'alice', 'unknown', 1, True)
    world.put('update', version=2)
    assert world.use.listings('alice')[0]['version'] == 2
    world.put('update', version=3, entry=None)
    assert world.use.listings('alice') == []


def test_chat_uses_the_same_command_and_loses_access_even_during_a_turn(world, client):
    import asyncio

    from myai.project_action import prepare
    from myai.engine.agent_loop import _myai_tool_schemas
    from myai.turn_rights import turn_rights
    from myai.specialists import allowed_tools

    request = SimpleNamespace(
        app=client.app, state=SimpleNamespace(), cookies={'odysseus_session': 'alice'}, headers={}
    )
    pending = {'mode': 'chat', 'project_name': 'garden', 'user_message': 'Aktualisieren'}
    world.put()
    _as(client, 'alice')
    asyncio.run(prepare(request, 'alice', pending))
    assert not any(
        target.startswith('test:')
        for target in request.state.project_action.schema['function']['parameters']['properties']['target']['enum']
    )  # ohne Erlaubnis nur MyAIs eigene Ziele
    world.use.grant('alice', 'test', 1, True)
    asyncio.run(prepare(request, 'alice', pending))
    command = '{"target":"test:zaehlen","input":{"key":"a"}}'
    path = API + '/test/projects/garden/commands/zaehlen'
    assert client.post(path, json={'version': 1, 'input': {'key': 'a'}}).json()['output']['a'] == 1
    with turn_rights('alice', 'chat', pending, {}, request=request):
        assert 'project_action' in allowed_tools()
        (schema,) = _myai_tool_schemas({'project_action'})
        assert [
            target
            for target in schema['function']['parameters']['properties']['target']['enum']
            if not target.startswith('tabellen:')
        ] == [
            'test:stand',
            'test:zaehlen',
            'myai:pinnwand',
        ]
        execute = request.state.project_action.execute
        assert execute(command, 'bob')['exit_code'] == 1
        assert execute('{"target":"test:zaehlen","input":{"key":"a"},"project":"boat"}', 'alice')['exit_code'] == 1
        assert execute(command, 'alice')['exit_code'] == 0
        assert stand(world.use, 'alice', 'test', 'garden') == {'a': 2, 'b': 0}
        world.use.grant('alice', 'test', 1, False)
        assert execute(command, 'alice')['exit_code'] == 1
        assert client.post(path, json={'version': 1, 'input': {'key': 'a'}}).status_code == 403
    world.use.grant('alice', 'test', 1, True)
    assert execute(command, 'alice')['exit_code'] == 1
    with turn_rights('alice', 'chat', dict(pending, choice_from_card=True), {}, request=request):
        assert 'project_action' not in allowed_tools()
    asyncio.run(prepare(request, 'alice', dict(pending, project_name='boat')))
    assert request.state.project_action is None


def test_reused_account_names_start_without_access_or_previous_values(world):
    world.put()
    use = world.use
    for owner in ('alice', 'bob'):
        use.grant(owner, 'test', 1, True)
    count(use, 'alice', 'test', 'garden', 1, 'a')
    count(use, 'bob', 'test', 'boat', 1, 'b')
    use.forget_owner('alice')
    assert not use.listings('alice')[0]['granted']
    assert use.listings('bob')[0]['granted']
    _refused(403, use.grant, 'alice', 'test', 1, True, lambda: False)
    use.grant('alice', 'test', 1, True)
    assert stand(use, 'alice', 'test', 'garden') == {'a': 0, 'b': 0}
    assert stand(use, 'bob', 'test', 'boat') == {'a': 0, 'b': 1}


def test_existing_chat_cannot_be_redirected_by_a_project_name_or_after_it_moves(world, client):
    import asyncio

    from myai.project_action import prepare
    from myai.turn_rights import turn_rights

    with database.SessionLocal() as db:
        database.Session.__table__.create(db.get_bind(), checkfirst=True)
        db.add(database.Session(id='c', owner='alice', name='Plan', folder='garden', endpoint_url='', model='test'))
        db.commit()
    world.put()
    world.use.grant('alice', 'test', 1, True)
    request = SimpleNamespace(
        app=client.app, state=SimpleNamespace(), cookies={'odysseus_session': 'alice'}, headers={}
    )
    pending = {'mode': 'chat', 'project_name': 'house', 'session_id': 'c'}
    asyncio.run(prepare(request, 'alice', pending))
    with turn_rights('alice', 'c', pending, {}, request=request):
        execute = request.state.project_action.execute
        assert execute('{"target":"test:zaehlen","input":{"key":"a"}}', 'alice')['exit_code'] == 0
        with database.SessionLocal() as db:
            db.get(database.Session, 'c').folder = 'house'
            db.commit()
        assert execute('{"target":"test:zaehlen","input":{"key":"a"}}', 'alice')['exit_code'] == 1
        assert stand(world.use, 'alice', 'test', 'garden')['a'] == 1
        assert stand(world.use, 'alice', 'test', 'house')['a'] == 0


def test_t13_a_table_command_changes_readings_only_with_the_change_right(monkeypatch):
    """Paket 14a (T13): ein lesender Befehl liest nur; ein ändernder legt höchstens vier Änderungen ab, die erst mit
    dem Befehl gespeichert werden, und erfährt, welche Lesarten ohne Datei dafür Platz machen."""
    from myai.app.packages import extensions
    from myai.tables import store as table_store

    asked = []

    class Table:
        access = 'k' * 24

        def keeping(self, body, expected):
            asked.append(('keeping', body, expected))
            return SimpleNamespace(dropped=['alt.csv'])

        def pointing(self, identity, expected):
            asked.append(('pointing', identity, expected))
            return SimpleNamespace(dropped=[])

        def window(self, *args):
            asked.append(('window', *args))
            return {'rows': []}

        def rows_of(self, *args):
            asked.append(('rows_of', *args))
            return []

        def summary(self, col):
            asked.append(('summary', col))
            return {'col': col}

    monkeypatch.setattr(table_store, 'table', lambda *scope: Table())
    scope = ('alice', 'beispiel', 'p-1')
    for refused in (lambda: extensions.Values({}).tables(), lambda: extensions.Values({}).table('k' * 24)):
        with pytest.raises(ExtensionError) as no_right:
            refused()
        assert no_right.value.status == 403
    reader = extensions.Values({}, tables=scope, right='read')
    for change in (lambda use: use.keep({}, 'x'), lambda use: use.point('', 'x')):
        with pytest.raises(ExtensionError) as read_only:
            change(reader.table('k' * 24))
        assert read_only.value.status == 403
    assert asked == [] and reader.table_changes == []
    # 14b: Zeilen in Fenstern liest auch ein nur lesender Befehl, ebenso Zeilen einiger Arten („Einzeln“, A2).
    ordnung = [{'col': 7, 'teil': 'wert', 'ab': True}]
    assert reader.table('k' * 24).window({'v': 1}, ordnung, ende=True) == {'rows': []}
    assert asked.pop() == ('window', {'v': 1}, ordnung, None, 'vor', None, True, 200, None)
    assert reader.table('k' * 24).rows_of(['open'], 1, 200, 80) == [] and asked.pop() == (
        'rows_of',
        ['open'],
        1,
        200,
        80,
    )
    assert reader.table('k' * 24).summary(7) == {'col': 7} and asked.pop() == ('summary', 7)
    changer = extensions.Values({}, tables=scope, right='change')
    use = changer.table('k' * 24)
    assert use.keep({'v': 1}, 'a' * 64) == ['alt.csv']
    for _ in range(MAX_TABLE_CHANGES - 1):
        assert use.point('', 'a' * 64) == []
    with pytest.raises(ValueError):
        use.point('', 'a' * 64)
    assert len(changer.table_changes) == MAX_TABLE_CHANGES and asked[0] == ('keeping', {'v': 1}, 'a' * 64)


def test_what_an_add_on_adds_to_the_reading_plan_survives_its_update_and_goes_with_its_removal(world):
    from myai.tables.befehle import deutung

    entry = ENTRY.replace(
        "'commands': [", "'tables': True, 'reading': {'words': {'betrag': ['probewort']}},\n        'commands': ["
    )

    def known():
        with deutung.in_bereich('test'):
            return any('probewort' in role['words'] for role in deutung.plan()['roles'] if role['name'] == 'betrag')

    world.put(entry=entry)
    world.use.prepare()
    assert known()
    assert not any('probewort' in role['words'] for role in deutung.plan()['roles'] if role['name'] == 'betrag')
    with deutung.in_bereich('other'):
        assert not any('probewort' in role['words'] for role in deutung.plan()['roles'] if role['name'] == 'betrag')
    world.put('update', version=2, entry=entry)
    world.use.prepare()
    assert known()
    world.put('update', version=3, entry=ENTRY)
    world.use.prepare()
    assert not known()
    world.put('update', version=4, entry=entry)
    world.use.prepare()
    assert known()
    world.put('remove')
    world.use.prepare()
    assert not known()
