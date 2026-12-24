"""Add-on data and permissions outlive restarts; data outlives updates and removal. Synthetic data only."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import asyncio  # noqa: E402
from time import perf_counter  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from myai.api import project_routes  # noqa: E402
from myai.app.packages import data  # noqa: E402
from myai.base import database  # noqa: E402
from myai.base.middleware import INTERNAL_TOOL_HEADER  # noqa: E402
from test_package_extensions import API, ENTRY, _as, _refused, client, probe, world, seed_values, count, stand  # noqa: E402,F401


@pytest.fixture
def projects(tmp_path, monkeypatch):
    """Every table of MyAI in one synthetic database, three Vorhaben of two people."""
    engine = create_engine('sqlite:///' + str(tmp_path / 'projects.db'))
    database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        for identifier, owner in (('garden', 'alice'), ('house', 'alice'), ('boat', 'bob')):
            db.add(database.Project(id=identifier, owner=owner, name=identifier.title(), package_id="test"))
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    monkeypatch.setattr(project_routes, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


def _rows(sessions, **where):
    with sessions() as db:
        query = select(func.count()).select_from(database.PackageData).filter_by(**where)
        return db.execute(query).scalar()


def _grants(sessions, **where):
    with sessions() as db:
        return db.execute(select(func.count()).select_from(database.PackageGrant).filter_by(**where)).scalar()


def _counted(world, owner='alice', project='garden', times=3):
    world.use.grant(owner, 'test', world.store.load('test').version, True)
    for _ in range(times):
        values = count(world.use, owner, 'test', project, world.store.load('test').version, 'a')
    return values


def test_values_and_the_permission_survive_a_restart(world, projects):
    world.put()
    assert _counted(world) == {'a': 3, 'b': 0}
    for _ in range(2):
        restarted = world.opened().extensions
        assert restarted.listings('alice')[0]['granted'] is True
        assert stand(restarted, 'alice', 'test', 'garden') == {'a': 3, 'b': 0}
    assert count(restarted, 'alice', 'test', 'garden', 1, 'b') == {'a': 3, 'b': 1}
    assert restarted.listings('bob')[0]['granted'] is False


def test_removal_and_update_keep_the_values_but_end_the_permission(world, projects):
    world.put()
    _counted(world)
    world.store.change('test', 'remove')
    assert _rows(projects, owner='alice') == 1 and _grants(projects) == 0
    world.put()
    assert world.use.listings('alice')[0]['granted'] is False
    _refused(403, stand, world.use, 'alice', 'test', 'garden')
    world.use.grant('alice', 'test', 1, True)
    assert stand(world.use, 'alice', 'test', 'garden') == {'a': 3, 'b': 0}

    before = _stored(projects, 'alice')
    world.put('update', version=2)
    assert world.opened().extensions.listings('alice')[0]['granted'] is False
    world.use.grant('alice', 'test', 2, True)
    assert stand(world.use, 'alice', 'test', 'garden', 2) == {'a': 3, 'b': 0}
    assert _stored(projects, 'alice') == before


def test_another_account_sees_none_of_the_values(world, projects):
    world.put()
    _counted(world)
    _counted(world, project='house', times=1)
    assert _rows(projects, owner='alice') == 2
    assert _rows(projects, owner='bob') == 0
    world.use.grant('bob', 'test', 1, True)
    assert stand(world.use, 'bob', 'test', 'boat') == {'a': 0, 'b': 0}
    for project in ('garden', 'house'):
        _refused(404, stand, world.use, 'bob', 'test', project)
    assert _rows(projects, owner='bob') == 0


def _call(app, method, url, user='alice'):
    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            return await client.request(method, url, headers={'x-user': user})

    return asyncio.run(send())


def test_deleting_the_project_deletes_its_values_only(world, projects):
    world.put()
    _counted(world)
    _counted(world, project='house', times=1)
    app = FastAPI()

    @app.middleware('http')
    async def identity(http: Request, call_next):
        http.state.current_user = http.headers['x-user']
        http.state.api_token = False
        return await call_next(http)

    app.include_router(project_routes.router)
    assert _call(app, 'DELETE', '/api/projects/by-name/Garden').json()['deleted'] is True
    assert _rows(projects, project_id='garden') == 0
    assert stand(world.use, 'alice', 'test', 'house') == {'a': 1, 'b': 0}
    # Without the explicit cleanup the database still removes them with their project.
    _counted(world, project='house', times=1)
    with projects.begin() as db:
        db.delete(db.get(database.Project, 'house'))
    assert _rows(projects) == 0


def test_a_deleted_account_takes_its_values_and_permissions_along(world, projects):
    from types import SimpleNamespace

    from myai import action_log
    from myai.api.auth_routes import setup_auth_routes
    from myai.base.database import PendingExternalAction

    world.put()
    _counted(world)
    _counted(world, owner='bob', project='boat', times=2)
    alice_entry, _ = action_log.logged(
        'alice',
        action_log.PACKAGE,
        'test:cmd',
        'Aktion',
        before={'package_id': 'test', 'values': {'secret': 'Geheim'}},
        after={'package_id': 'test', 'values': {'secret': None}},
    )
    bob_entry, _ = action_log.logged(
        'bob',
        action_log.PACKAGE,
        'test:cmd',
        'Aktion',
        before={'package_id': 'test', 'values': {'secret': 'Bleibt'}},
        after={'package_id': 'test', 'values': {'secret': None}},
    )
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'admin' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'admin',
        delete_user=lambda username, requesting: username.strip().lower() == 'alice',
    )
    app = FastAPI()
    app.state.packages = world.store
    app.include_router(setup_auth_routes(manager))
    with TestClient(app) as client:
        client.cookies.set('odysseus_session', 'admin-session')
        assert client.request('DELETE', '/api/auth/users', json={'username': 'Alice'}).json() == {'ok': True}
    assert _rows(projects, owner='alice') == 0 and _grants(projects, owner='alice') == 0
    assert _rows(projects, owner='bob') == 1 and _grants(projects, owner='bob') == 1
    assert stand(world.use, 'bob', 'test', 'boat') == {'a': 2, 'b': 0}
    with projects() as db:
        alice_row = db.get(PendingExternalAction, alice_entry)
        bob_row = db.get(PendingExternalAction, bob_entry)
        assert alice_row.status == 'expired' and 'Geheim' not in alice_row.payload
        assert bob_row.status == 'executed' and 'Bleibt' in bob_row.payload


def test_an_account_is_not_deleted_while_its_permissions_cannot_be_withdrawn(world, projects, monkeypatch):
    from types import SimpleNamespace

    from myai.api.auth_routes import setup_auth_routes

    world.put()
    _counted(world)
    deleted = []
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'admin' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'admin',
        delete_user=lambda username, requesting: deleted.append(username) or True,
    )

    def locked(*args, **kwargs):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(world.use, 'forget_grants', locked)
    app = FastAPI()
    app.state.packages = world.store
    app.include_router(setup_auth_routes(manager))
    with TestClient(app, raise_server_exceptions=False) as client:
        client.cookies.set('odysseus_session', 'admin-session')
        assert client.request('DELETE', '/api/auth/users', json={'username': 'alice'}).status_code == 500
    assert deleted == [] and _grants(projects, owner='alice') == 1


def test_a_renamed_account_keeps_its_values_but_not_its_permission(world, projects, tmp_path):
    from myai.api.auth_routes import setup_auth_routes
    from myai.base.auth import AuthManager

    world.put()
    _counted(world)
    with projects.begin() as db:  # 14a: a table opened in the Vorhaben moves with the account like the other rows
        db.add(database.ProjectTable(id='t' * 32, owner='alice', project_id='garden', name='kasse.csv', revision='r' * 64,
                                     sheet=0, sheet_key='', uploads=['u.csv'], prepared='p' * 32))  # fmt: skip
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1') and auth.create_user('alice', 'Testpasswort1')
    app = FastAPI()
    app.state.packages = world.store
    app.include_router(setup_auth_routes(auth))
    with TestClient(app) as client:
        client.cookies.set('odysseus_session', auth.create_session('admin', 'Testpasswort1'))
        assert client.put('/api/auth/users/alice/rename', json={'username': 'Alina'}).status_code == 200
    assert _rows(projects, owner='alice') == 0 and _rows(projects, owner='alina') == 1
    with projects() as db:
        assert [row.owner for row in db.query(database.ProjectTable)] == ['alina']
    assert _grants(projects) == 0
    assert world.use.listings('alina')[0]['granted'] is False
    world.use.grant('alina', 'test', 1, True)
    with projects() as db:
        assert data.stored(db, 'alina', 'test', 'garden')[1] == {'a': 3}
    _refused(404, stand, world.use, 'alice', 'test', 'garden')


@pytest.mark.parametrize('stored, installed', [(1, 2), (2, 1)])
def test_a_different_format_is_never_read_or_overwritten(world, projects, stored, installed):
    def entry(version):
        return ENTRY.replace("'contract': 2,", f"'contract': 2, 'data_version': {version},")

    world.put(entry=entry(stored))
    _counted(world)
    before = _stored(projects, 'alice')
    world.put('update', version=2, entry=entry(installed))
    world.use.grant('alice', 'test', 2, True)
    _refused(409, stand, world.use, 'alice', 'test', 'garden', 2)
    _refused(409, count, world.use, 'alice', 'test', 'garden', 2, 'a')
    assert _stored(projects, 'alice') == before
    with projects() as db:
        with pytest.raises(data.DataError):
            data.put(db, 'alice', 'test', 'garden', installed, 'a', 0)
    assert count(world.use, 'alice', 'test', 'house', 2, 'a') == {'a': 1, 'b': 0}


@pytest.mark.parametrize(
    'fields',
    [
        "'data_version': 0,",
        "'data_version': True,",
        "'data_version': '2',",
        "'extra': 1,",
    ],
)
def test_the_data_version_is_checked_when_the_add_on_registers(world, fields):
    with pytest.raises(Exception, match='starten'):
        world.put(entry=ENTRY.replace("'contract': 2,", "'contract': 2, " + fields))
    assert world.store.load('test') is None


def test_mixed_formats_are_never_passed_to_a_command(world, projects, probe):
    world.put()
    _counted(world)
    with projects.begin() as db:
        seed_values(db, 'alice', 'test', 'garden', 2, {'b': 5})
    before = _stored(projects, 'alice')
    probe.during = lambda: pytest.fail('A command saw incompatible values')
    _refused(409, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    with projects() as db, pytest.raises(data.DataError):
        data.put(db, 'alice', 'test', 'garden', 2, 'b', 0)
    assert _stored(projects, 'alice') == before


def test_values_are_bounded_json_with_plain_keys(projects):
    with projects.begin() as db:
        for key, value in (('A', 1), ('a' * 33, 1), (1, 1), ('a', float('nan')), ('a', 'x' * 5000), ('a', {1, 2})):
            with pytest.raises(data.DataError):
                data.put(db, 'alice', 'test', 'garden', 1, key, value)
        data.put(db, 'alice', 'test', 'garden', 1, 'note', {'text': 'Grüße', 'list': [1, 2.5, None, True]})
    with projects() as db:
        assert data.stored(db, 'alice', 'test', 'garden') == (
            1,
            {'note': {'text': 'Grüße', 'list': [1, 2.5, None, True]}},
        )


def test_a_full_comparison_of_the_competition_fits_into_the_values_of_one_vorhaben(projects):
    """Paket 16a: höchstens 12 Anbieter, 12 Spalten und 12 mal 12 Felder (a-…, s-…, z-…) bleiben weit unter den 1.000
    Schlüsseln, und ein Feld an seiner Grenze (1.000 Byte) bleibt weit unter den 4 KB je Wert."""
    anbieter = {f'a-{n:05d}'[:7]: {'n': f'Anbieter {n}', 'o': n} for n in range(12)}
    spalten = {f's-{n:05d}'[:7]: {'n': f'Spalte {n}', 'o': n} for n in range(12)}
    feld = {
        'w': 'ä' * 80,
        'k': 'beleg',
        'q': {'von': 'hand', 'url': 'https://x.example/' + 'b' * 170, 'stelle': 'ä' * 120},
    }
    felder = {f'z-{a[2:]}-{s[2:]}': feld for a in anbieter for s in spalten}
    assert len(anbieter) + len(spalten) + len(felder) == 168 < data.MAX_KEYS
    assert all(data.KEY_RE.fullmatch(key) for key in (*anbieter, *spalten, *felder))
    with projects.begin() as db:
        for key, value in {**anbieter, **spalten, **felder}.items():
            data.put(db, 'alice', 'test', 'garden', 1, key, value)
    with projects() as db:
        version, stored = data.stored(db, 'alice', 'test', 'garden')
    assert version == 1 and len(stored) == 168
    assert len(data.encode(feld).encode()) < data.MAX_VALUE_BYTES // 3


def test_fifteen_thousand_values_are_written_and_read_back(projects, capsys):
    with projects.begin() as db:
        db.add_all(database.Project(id=f'p{number:02d}', owner='alice', name=f'P{number:02d}') for number in range(50))
    started = perf_counter()
    for number in range(50):
        with projects.begin() as db:
            values = {f'k{key:03d}': {'n': number * 1000 + key} for key in range(300)}
            seed_values(db, 'alice', 'test', f'p{number:02d}', 1, values)
    written = perf_counter() - started
    started = perf_counter()
    with projects.begin() as db:
        for key in range(300):
            data.put(db, 'alice', 'test', 'p00', 1, f'k{key:03d}', {'n': key})
    changed = perf_counter() - started
    started = perf_counter()
    total = 0
    for number in range(50):
        with projects() as db:
            version, values = data.stored(db, 'alice', 'test', f'p{number:02d}')
        assert version == 1 and len(values) == 300 and values['k299'] == {'n': number * 1000 + 299}
        total += len(values)
    read = perf_counter() - started
    assert total == 15_000 == _rows(projects, owner='alice')
    assert _rows(projects, owner='bob') == 0
    with capsys.disabled():
        print(f'\n15.000 Paketwerte: anlegen {written:.2f} s, lesen {read:.2f} s, 300 einzeln ändern {changed:.2f} s')


def _stored(projects, owner, package='test'):
    with projects() as db:
        return [
            (row.project_id, row.key, row.data_version, row.value, row.changed_at)
            for row in db.scalars(
                select(database.PackageData)
                .filter_by(owner=owner, package_id=package)
                .order_by(database.PackageData.project_id, database.PackageData.key)
            )
        ]


def _entries(client, person):
    _as(client, person)
    return {item['id']: item['entries'] for item in client.get(API + '/data').json()['items']}


def test_each_person_sees_only_their_own_count_for_every_offered_package(world, client, projects):
    world.put()
    assert _entries(client, 'alice') == {'test': 0, 'other': 0}
    _counted(world)
    count(world.use, 'alice', 'test', 'garden', 1, 'b')
    _counted(world, project='house', times=1)
    _counted(world, owner='bob', project='boat', times=2)
    assert _entries(client, 'alice') == {'test': 3, 'other': 0}
    assert _entries(client, 'bob') == {'test': 1, 'other': 0}
    assert _entries(client, 'carol') == {'test': 0, 'other': 0}
    # The count does not need the add-on: removed or never installed, the values are still there.
    world.store.change('test', 'remove')
    assert world.store.load('test') is None
    assert _entries(client, 'alice') == {'test': 3, 'other': 0}


def test_the_count_and_the_deletion_need_a_signed_in_browser_and_an_offered_package(world, client, projects):
    world.put()
    _counted(world)
    client.cookies.clear()
    assert client.get(API + '/data').status_code in (401, 403)
    assert client.delete(API + '/test/data').status_code in (401, 403)
    _as(client, 'alice')
    assert client.get(API + '/data', headers={INTERNAL_TOOL_HEADER: '1'}).status_code == 403
    assert client.delete(API + '/unknown/data').status_code == 404
    assert client.post(API + '/unknown/data/restore', json={'token': 'x'}).status_code == 404
    assert client.delete(API + '/test/data', headers={INTERNAL_TOOL_HEADER: '1'}).status_code == 403
    assert _rows(projects, owner='alice') == 1


def test_deleting_removes_only_this_persons_values_of_this_package_and_keeps_the_permission(world, client, projects):
    world.put()
    world.put(key='other')
    _counted(world)
    _counted(world, project='house', times=2)
    _counted(world, owner='bob', project='boat', times=1)
    world.use.grant('alice', 'other', 1, True)
    with projects.begin() as db:
        db.add(database.Project(id='elsewhere', name='Elsewhere', owner='alice', package_id='other'))
    count(world.use, 'alice', 'other', 'elsewhere', 1, 'b')
    _as(client, 'alice')
    assert client.delete(API + '/test/data').json()['erased'] == 2
    assert _entries(client, 'alice') == {'test': 0, 'other': 1}
    assert _entries(client, 'bob') == {'test': 1, 'other': 0}
    assert _grants(projects, owner='alice') == 2
    assert world.use.listings('alice')[0]['granted'] is True
    assert world.store.load('test') is not None
    assert stand(world.use, 'alice', 'test', 'garden') == {'a': 0, 'b': 0}
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 1, 'b': 0}


def test_another_account_cannot_delete_or_bring_back_the_values_of_a_person(world, client, projects):
    world.put()
    _counted(world)
    world.use.grant('bob', 'test', 1, True)
    _as(client, 'bob')
    assert client.delete(API + '/test/data').json() == {'erased': 0, 'undo': None}
    assert _rows(projects, owner='alice') == 1
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    assert undo and _rows(projects, owner='alice') == 0
    _as(client, 'bob')
    assert client.post(API + '/test/data/restore', json={'token': undo}).status_code == 409
    assert _rows(projects, owner='alice') == 0 and _rows(projects, owner='bob') == 0
    _as(client, 'alice')
    assert client.post(API + '/test/data/restore', json={'token': 'wrong'}).status_code == 409
    assert client.post(API + '/test/data/restore', json={'token': 1}).status_code == 422
    assert client.post(API + '/test/data/restore', json={'token': undo}).json() == {'restored': 1}


def test_undo_brings_back_exactly_the_old_state_once(world, client, projects):
    world.put()
    _counted(world)
    count(world.use, 'alice', 'test', 'garden', 1, 'b')
    _counted(world, project='house', times=2)
    before = _stored(projects, 'alice')
    assert len(before) == 3
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    assert _stored(projects, 'alice') == []
    # While it can be undone the deletion stays on this device: the other devices get no mark yet (H5).
    with projects() as db:
        assert 'test' in data.marks(db, 'alice') and data.shared_marks(db, 'alice') == {}
    assert client.post(API + '/test/data/restore', json={'token': undo}).json() == {'restored': 3}
    # Every value exactly as it was, its time included, and no mark is left (tests/test_package_sync.py).
    assert _stored(projects, 'alice') == before
    with projects() as db:
        assert data.marks(db, 'alice') == {}
    assert stand(world.use, 'alice', 'test', 'garden') == {'a': 3, 'b': 1}
    assert client.post(API + '/test/data/restore', json={'token': undo}).status_code == 409
    # Deleted again, the first token is void and the new one works.
    again = client.delete(API + '/test/data').json()['undo']
    assert again != undo
    assert client.post(API + '/test/data/restore', json={'token': undo}).status_code == 409
    assert client.post(API + '/test/data/restore', json={'token': again}).json() == {'restored': 3}


def test_an_open_undo_moves_with_a_renamed_account(world, client, projects):
    world.put()
    _counted(world)
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    world.use.forget_grants('alice', 'alina')
    assert ('alice', 'test') not in world.use._undo
    assert world.use._undo[('alina', 'test')][0] == undo
    # The rows of the account move as the sign-in route moves them: the held deletion goes along.
    with projects.begin() as db:
        for mapper in database.Base.registry.mappers:
            if hasattr(mapper.class_, 'owner'):
                db.query(mapper.class_).filter(mapper.class_.owner == 'alice').update({'owner': 'alina'})
    with projects() as db:
        assert 'test' in data.marks(db, 'alina') and data.shared_marks(db, 'alina') == {}
    assert world.use.restore('alina', 'test', undo) == {'restored': 1}
    with projects() as db:
        assert data.stored(db, 'alina', 'test', 'garden')[1] == {'a': 3}


def test_undo_is_refused_once_newer_values_exist_or_the_time_is_up(world, client, projects, monkeypatch):
    from myai.app.packages import extensions

    world.put()
    _counted(world)
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 1, 'b': 0}
    refused = client.post(API + '/test/data/restore', json={'token': undo})
    assert refused.status_code == 409 and 'neue Daten' in refused.json()['detail']
    assert _stored(projects, 'alice')[0][3] == '1', 'the newer value is untouched'
    undo = client.delete(API + '/test/data').json()['undo']
    now = extensions.monotonic()
    monkeypatch.setattr(extensions, 'monotonic', lambda: now + extensions.UNDO_SECONDS + 1)
    assert client.post(API + '/test/data/restore', json={'token': undo}).status_code == 409
    assert _stored(projects, 'alice') == []


def test_undo_leaves_out_values_of_a_project_that_has_gone_since(world, client, projects):
    world.put()
    _counted(world)
    _counted(world, project='house', times=1)
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    with projects.begin() as db:
        db.delete(db.get(database.Project, 'house'))
    assert client.post(API + '/test/data/restore', json={'token': undo}).json() == {'restored': 1}
    assert [row[0] for row in _stored(projects, 'alice')] == ['garden']


def test_a_deleted_account_cannot_bring_values_back(world, client, projects):
    world.put()
    _counted(world)
    _as(client, 'alice')
    undo = client.delete(API + '/test/data').json()['undo']
    world.use.forget_owner('alice')
    assert client.post(API + '/test/data/restore', json={'token': undo}).status_code == 409
    assert _rows(projects, owner='alice') == 0


def test_a_command_running_during_the_deletion_stores_nothing_afterwards(world, projects, probe):
    world.put()
    _counted(world, times=2)
    probe.during = lambda: world.use.erase('alice', 'test')
    _refused(409, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    probe.during = lambda: None
    assert _stored(projects, 'alice') == [], 'no half state: the deletion holds, the command wrote nothing'
    assert count(world.use, 'alice', 'test', 'garden', 1, 'a') == {'a': 1, 'b': 0}


def test_only_the_latest_deletion_can_be_undone(world, projects):
    world.put()
    _counted(world)
    first = world.use.erase('alice', 'test')['undo']
    _counted(world, times=2)
    second = world.use.erase('alice', 'test')['undo']
    _refused(409, world.use.restore, 'alice', 'test', first)
    assert world.use.restore('alice', 'test', second) == {'restored': 1}
    assert [row[3] for row in _stored(projects, 'alice')] == ['2']


def test_sync_cannot_write_a_new_version_during_deletion_or_undo(world, projects, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    world.put()
    _counted(world)
    checked = []

    def sync_can_write():
        if not data.GUARD.acquire(blocking=False):
            return False
        data.GUARD.release()
        return True

    def protected(operation):
        def run(*args, **kwargs):
            result = operation(*args, **kwargs)
            with ThreadPoolExecutor(max_workers=1) as pool:
                assert not pool.submit(sync_can_write).result()
            checked.append(operation.__name__)
            return result

        return run

    monkeypatch.setattr(data, 'erase', protected(data.erase))
    undo = world.use.erase('alice', 'test')['undo']
    monkeypatch.setattr(data, 'entries', protected(data.entries))
    assert world.use.restore('alice', 'test', undo) == {'restored': 1}
    assert checked == ['erase', 'entries']


def test_a_command_running_during_the_undo_stores_nothing_either(world, projects, probe):
    world.put()
    _counted(world, times=2)
    undo = world.use.erase('alice', 'test')['undo']
    probe.during = lambda: world.use.restore('alice', 'test', undo)
    _refused(409, count, world.use, 'alice', 'test', 'garden', 1, 'a')
    assert [row[3] for row in _stored(projects, 'alice')] == ['2']


def test_a_failing_deletion_leaves_every_value(world, projects, monkeypatch):
    world.put()
    _counted(world)
    original = data.erase

    def interrupted(db, *args):
        original(db, *args)  # the rows are gone, then the disk fails before the commit
        raise OperationalError('DELETE', {}, OSError('synthetic disk failure'))

    monkeypatch.setattr(data, 'erase', interrupted)
    _refused(503, world.use.erase, 'alice', 'test')
    monkeypatch.setattr(data, 'erase', original)
    assert [row[3] for row in _stored(projects, 'alice')] == ['3']
    _refused(409, world.use.restore, 'alice', 'test', 'nothing deleted')


def test_chat_explains_incompatible_values(world, client, projects):
    import asyncio
    from types import SimpleNamespace

    from myai.project_action import prepare
    from myai.turn_rights import turn_rights

    world.put()
    _counted(world)
    world.put('update', version=2, entry=ENTRY.replace("'contract': 2,", "'contract': 2, 'data_version': 2,"))
    world.use.grant('alice', 'test', 2, True)
    request = SimpleNamespace(
        app=client.app, state=SimpleNamespace(), cookies={'odysseus_session': 'alice'}, headers={}
    )
    pending = {'mode': 'chat', 'project_name': 'Garden', 'user_message': 'Zählen'}
    asyncio.run(prepare(request, 'alice', pending))
    with turn_rights('alice', 'chat', pending, {}, request=request):
        result = request.state.project_action.execute('{"target":"test:stand"}', 'alice')
    assert result['exit_code'] == 1
    assert 'passen nicht' in result['error'] and 'unverändert' in result['error']


def test_the_demo_boundary_lets_the_three_routes_through_and_nothing_nearby(world, projects, monkeypatch):
    from types import SimpleNamespace

    from myai.app.boundary import DemoBoundary
    from myai.app.packages.routes import router

    world.put()
    _counted(world)
    app = FastAPI()
    app.state.packages = world.store
    app.state.auth_manager = SimpleNamespace(get_username_for_token=lambda token: token)

    @app.middleware('http')
    async def session(request: Request, call_next):
        request.state.current_user = request.cookies.get('odysseus_session')
        return await call_next(request)

    monkeypatch.setenv('APP_PORT', '9012')
    app.add_middleware(DemoBoundary)
    app.include_router(router)
    with TestClient(app, base_url='http://localhost:9012') as client:
        client.cookies.set('odysseus_session', 'alice')
        assert client.get(API + '/data').json()['items'][0] == {'id': 'test', 'entries': 1, 'projects': 2}
        undo = client.delete(API + '/test/data').json()['undo']
        assert client.post(API + '/test/data/restore', json={'token': undo}).json() == {'restored': 1}
        assert client.put(API + '/test/data').status_code == 503
        assert client.delete(API + '/test/data/restore').status_code == 503
        assert client.get(API + '/test/data').status_code == 503


def test_values_of_an_add_on_nobody_offers_any_more_can_still_be_deleted_and_brought_back(world, client):
    world.put()
    world.use.grant('alice', 'test', 1, True)
    count(world.use, 'alice', 'test', 'garden', 1, 'a')
    world.store.change('test', 'remove')
    del world.store.fixed['test']
    assert 'test' not in world.store.offers
    _as(client, 'bob')
    assert client.delete(API + '/test/data').status_code == 404  # none of theirs
    _as(client, 'alice')
    assert _entries(client, 'alice')['test'] == 1
    undo = client.delete(API + '/test/data').json()['undo']
    assert _entries(client, 'alice')['test'] == 0  # the Vorhaben themselves stay
    assert client.post(API + '/test/data/restore', json={'token': undo}).json() == {'restored': 1}
    assert client.delete(API + '/test/data').json()['erased'] == 1
