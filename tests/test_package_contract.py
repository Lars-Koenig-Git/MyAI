"""Add-ons of contract version 2: own modules, own page files, named commands on checked JSON. Synthetic data only."""

import asyncio
import importlib
import importlib.util
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from myai import assistant  # noqa: F401 - first, as the server does
from myai.app.packages import schema, store
from myai.app.packages.format import PackageError, verify_package
from myai.app.packages.routes import router
from myai.base.middleware import INTERNAL_TOOL_HEADER

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools' / 'packages'))
from build_package import build, main as build_main, new_key, read_key  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from test_package_extensions import _as, _refused, probe, projects  # noqa: E402,F401

SOURCE = Path(__file__).parent / 'data' / 'package-ideen'
API = '/api/myai/extensions'
EMPTY = {'zaehler': 0, 'mal': 0, 'zuletzt': 0}


@pytest.fixture
def ideas(tmp_path, probe, projects):
    from myai.base import database

    # Umbaupaket 13: a package of contract 2 works only in the Vorhaben of its own area.
    with database.SessionLocal() as db:
        db.query(database.Project).filter_by(package_id='test').update({database.Project.package_id: 'ideen'})
        db.commit()
    signer = Ed25519PrivateKey.generate()
    offer = store.Offer('ideen', 'Ideenzähler', 'https://example.invalid/ideen', signer.public_key().public_bytes_raw())
    served = {}

    def source(**changes):
        """A copy of the example with some files replaced (None removes one)."""
        folder = tmp_path / f'source-{len(served)}-{len(changes)}-{id(changes)}'
        shutil.copytree(SOURCE, folder)
        for name, text in changes.items():
            path = folder / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
        return folder

    packages = tmp_path / 'packages'
    packages.mkdir()
    manager = store.PackageStore(packages, 5, (offer,), lambda url: served['raw'])

    def put(action='install', version=1, raw=None, **changes):
        served['raw'] = raw if raw is not None else build(source(**changes), signer, version)
        return manager.change('ideen', action)

    return SimpleNamespace(store=manager, use=manager.extensions, put=put, source=source, signer=signer, dir=packages)


@pytest.fixture
def client(ideas):
    app = FastAPI()
    app.state.packages = ideas.store
    app.state.auth_manager = SimpleNamespace(is_admin=lambda owner: False, get_username_for_token=lambda token: token)

    @app.middleware('http')
    async def session(request, call_next):
        request.state.current_user = request.cookies.get('odysseus_session') or request.headers.get('x-test-user')
        return await call_next(request)

    app.include_router(router)
    with TestClient(app) as browser:
        yield browser


def _signed(folder, signer, version=1):
    """Every file of ``folder`` signed as it is, without the checks of the build tool."""
    import base64
    import json

    files = {
        path.relative_to(folder).as_posix(): base64.b64encode(path.read_bytes()).decode()
        for path in sorted(folder.rglob('*'))
        if path.is_file() and path.name != 'package.json'
    }
    fields = json.loads((folder / 'package.json').read_text(encoding='utf-8'))
    payload = json.dumps(dict(format=1, **dict(fields, version=version), files=files)).encode()
    return signer.sign(payload) + payload


def _run(use, name='zaehlen', given=None, owner='alice', project='garden', version=1):
    return use.command(owner, 'ideen', project, version, name, {'schritt': 1} if given is None else given)['output']


# ------------------------------------------------------------------ building


def test_the_build_tool_signs_a_package_that_myai_reads_and_refuses_after_any_change(tmp_path, capsys):
    key_file = tmp_path / 'key.pem'
    assert build_main(['--new-key', str(key_file)]) == 0
    assert key_file.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        new_key(key_file)
    out = tmp_path / 'ideen.myai'
    assert build_main([str(SOURCE), '--key', str(key_file), '--out', str(out), '--version', '3']) == 0
    public = read_key(key_file).public_key().public_bytes_raw()
    assert public.hex() in capsys.readouterr().out
    raw = out.read_bytes()
    package = verify_package(raw, public_key=public, app_version=5, expected_id='ideen')
    assert package.version == 3
    assert set(package.files) == {'entry.py', 'python/rechnen.py', 'web/start.js', 'web/icon.svg'}
    assert package.files['python/rechnen.py'] == (SOURCE / 'python/rechnen.py').read_bytes()
    changed = bytearray(raw)
    changed[-40] ^= 1
    with pytest.raises(PackageError, match='signatur'):
        verify_package(bytes(changed), public_key=public, app_version=5, expected_id='ideen')
    with pytest.raises(FileExistsError):
        build_main([str(SOURCE), '--key', str(key_file), '--out', str(out)])


def test_a_changed_package_is_not_installed_and_none_of_its_code_runs(ideas, probe):
    raw = bytearray(
        build(ideas.source(**{'python/rechnen.py': 'import package_probe\npackage_probe.during()\n'}), ideas.signer)
    )
    raw[-10] ^= 1
    probe.during = lambda: pytest.fail('code of a changed package ran')
    with pytest.raises(PackageError, match='signatur'):
        ideas.put(raw=bytes(raw))
    assert list(ideas.dir.iterdir()) == []
    assert ideas.use.listings('alice') == []


# ------------------------------------------------------------------ modules


def test_the_modules_of_a_package_are_its_own_and_gone_after_removal(ideas):
    later = """
from . import rechnen

def spaeter(daten, eingabe):
    from .werkzeuge import summe
    return {'summe': summe.zusammen(rechnen.dazu(1, 1), 3)}
"""
    entry = (SOURCE / 'entry.py').read_text(encoding='utf-8')
    entry = entry.replace('from . import rechnen\n', later).replace(
        "        'web': 'web/start.js',",
        "        'web': 'web/start.js',\n        'connections': ['Beispielverbindung'],",
    )
    entry = entry.replace(
        "            {\n                'id': 'stand',",
        "            {'id': 'spaeter', 'name': 'Später', 'description': 'Lädt ein Modul erst beim Aufruf.',"
        " 'input': {'type': 'object'}, 'output': {'type': 'object', 'properties': {'summe': {'type': 'integer'}},"
        " 'required': ['summe']}, 'run': spaeter},\n            {\n                'id': 'stand',",
    )
    ideas.put(
        **{
            'entry.py': entry,
            'python/werkzeuge/__init__.py': '',
            'python/werkzeuge/summe.py': 'def zusammen(a, b):\n    return a + b\n',
        }
    )
    ideas.use.grant('alice', 'ideen', 1, True)
    assert _run(ideas.use, 'spaeter', {}) == {'summe': 5}
    assert not [name for name in sys.modules if name.startswith('myai_addon_') or name in ('rechnen', 'werkzeuge')]
    for name in ('myai_addon_ideen', 'myai_addon_ideen.rechnen', 'rechnen', 'werkzeuge.summe'):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)
        assert importlib.util.find_spec(name.partition('.')[0]) is None
    assert [path.name for path in ideas.dir.rglob('*') if not path.is_dir()] == ['addon-ideen.myai']
    assert ideas.use.listings('alice')[0]['connections'] == ['Beispielverbindung']

    (registration,) = [found for _, found in ideas.use._registered.values()]
    command = registration.commands['spaeter']
    ideas.store.change('ideen', 'remove')
    with pytest.raises(ImportError):
        command.run(None, {})
    _refused(409, _run, ideas.use, 'stand', {})


@pytest.mark.parametrize(
    'changes',
    [
        {'python/rechnen.py': 'def dazu(:'},
        {'python/notiz.txt': 'kein Modul'},
        {'python/2fach.py': ''},
        {'web/notiz.txt': 'nur Text'},
        {'web/Glühbirne 1.svg': '<svg/>'},
        {'web/.versteckt.js': ''},
        {
            'entry.py': (SOURCE / 'entry.py')
            .read_text(encoding='utf-8')
            .replace("'web/icon.svg'", "'web/Glühbirne 1.svg'"),
            'web/Glühbirne 1.svg': '<svg/>',
        },
        {'web/icon.svg': None},
        {'web/start.js': None},
        {
            'entry.py': (SOURCE / 'entry.py')
            .read_text(encoding='utf-8')
            .replace("'input': {'type': 'object'}", "'input': {'type': 'string'}")
        },
        {'entry.py': (SOURCE / 'entry.py').read_text(encoding='utf-8').replace("'minimum': 1", "'pattern': '.*'")},
        {'entry.py': (SOURCE / 'entry.py').read_text(encoding='utf-8').replace("'id': 'stand'", "'id': 'zaehlen'")},
        {'entry.py': (SOURCE / 'entry.py').read_text(encoding='utf-8').replace("'id': 'verlauf'", "'id': 'zaehler'")},
        {
            'entry.py': (SOURCE / 'entry.py')
            .read_text(encoding='utf-8')
            .replace("'icon': 'web/icon.svg'", "'icon': 'entry.py'")
        },
        {'entry.py': (SOURCE / 'entry.py').read_text(encoding='utf-8').replace("'contract': 2", "'contract': 3")},
    ],
)
def test_a_package_with_an_unusable_part_is_refused_whole(ideas, changes):
    # Signed without the build tool's own checks: MyAI refuses on its own.
    with pytest.raises(PackageError, match='starten'):
        ideas.put(raw=_signed(ideas.source(**changes), ideas.signer))
    assert ideas.store.load('ideen') is None


# ------------------------------------------------------------------ commands


def test_commands_check_their_input_and_output_and_keep_nothing_from_a_failure(ideas):
    entry = (SOURCE / 'entry.py').read_text(encoding='utf-8')
    ideas.put(
        **{
            'entry.py': entry.replace(
                "return stand(daten, {})", "return {'zaehler': 'viele'} if schritt == 7 else stand(daten, {})"
            )
        }
    )
    _refused(403, _run, ideas.use)
    ideas.use.grant('alice', 'ideen', 1, True)
    assert _run(ideas.use, 'stand', {}) == EMPTY
    for given in (
        {'schritt': 0},
        {'schritt': 11},
        {'schritt': '2'},
        {'schritt': 2.0},
        {'schritt': True},
        {'mehr': 1},
        [],
    ):
        _refused(400, _run, ideas.use, 'zaehlen', given)
    _refused(404, _run, ideas.use, 'unbekannt', {})
    _refused(502, _run, ideas.use, 'zaehlen', {'schritt': 7})
    assert _run(ideas.use, 'stand', {}) == EMPTY
    assert _run(ideas.use, 'zaehlen', {'schritt': 3}) == {'zaehler': 3, 'mal': 1, 'zuletzt': 3}
    assert _run(ideas.use, 'zaehlen', {}) == {'zaehler': 4, 'mal': 2, 'zuletzt': 1}
    _refused(409, lambda: _run(ideas.use, 'stand', {}, version=2))


def test_a_kind_of_tile_allowed_more_than_once_keeps_one_value_per_tile(ideas):
    # 13c: the package says which kinds may be pinned more than once; each tile has its own id and its own value.
    ideas.put()
    ideas.use.grant('alice', 'ideen', 1, True)
    (item,) = ideas.use.listings('alice')
    assert [tile.get('multiple', False) for tile in item['tiles']] == [False, False, True]
    _run(ideas.use, 'zettel-schreiben', {'kachel': '0a1b2c3d', 'text': 'Lampions'})
    _run(ideas.use, 'zettel-schreiben', {'kachel': '9f8e7d6c', 'text': 'Kuchenbuffet'})
    assert _run(ideas.use, 'zettel', {'kachel': '0a1b2c3d'})['text'] == 'Lampions'
    assert _run(ideas.use, 'zettel', {'kachel': '9f8e7d6c'})['text'] == 'Kuchenbuffet'
    # Each says when its own text changed („Stand: …“); a tile without text has none.
    assert _run(ideas.use, 'zettel', {'kachel': '9f8e7d6c'})['stand'].endswith('Z')
    assert _run(ideas.use, 'zettel', {'kachel': '11111111'}) == {'text': ''}
    _refused(400, _run, ideas.use, 'zettel', {'kachel': 'zu-lang-9'})
    _refused(502, _run, ideas.use, 'zettel', {'kachel': '../../xy'})
    entry = (SOURCE / 'entry.py').read_text(encoding='utf-8')
    with pytest.raises(PackageError, match='starten'):
        ideas.put(
            'update',
            version=2,
            raw=_signed(
                ideas.source(**{'entry.py': entry.replace("'multiple': True", "'multiple': 'ja'")}), ideas.signer, 2
            ),
        )


@pytest.mark.parametrize(
    'meanwhile, status',
    [
        (lambda ideas: ideas.use.grant('alice', 'ideen', 1, False), 403),
        (lambda ideas: ideas.put('update', version=2), 409),
        (lambda ideas: ideas.store.change('ideen', 'remove'), 409),
    ],
)
def test_a_running_command_keeps_nothing_once_its_permission_ends(ideas, probe, meanwhile, status):
    entry = (SOURCE / 'entry.py').read_text(encoding='utf-8')
    entry = entry.replace('from . import rechnen', 'from . import rechnen\nimport package_probe')
    ideas.put(**{'entry.py': entry.replace("    daten.set('mal'", "    package_probe.during()\n    daten.set('mal'")})
    ideas.use.grant('alice', 'ideen', 1, True)
    probe.during = lambda: meanwhile(ideas)
    _refused(status, _run, ideas.use)
    probe.during = lambda: None
    # Nobody offers „other“, but the person still has a Vorhaben of it.
    assert ideas.use.entries('alice') == [
        {'id': 'ideen', 'entries': 0, 'projects': 2},
        {'id': 'other', 'entries': 0, 'projects': 1},
    ]


def test_values_are_json_per_person_and_project_and_outlive_removal(ideas):
    ideas.put()
    for owner in ('alice', 'bob'):
        ideas.use.grant(owner, 'ideen', 1, True)
    _run(ideas.use, given={'schritt': 2})
    assert _run(ideas.use, 'stand', {}, project='house') == EMPTY
    assert _run(ideas.use, 'stand', {}, owner='bob', project='boat') == EMPTY
    _refused(404, lambda: _run(ideas.use, 'stand', {}, owner='bob', project='garden'))
    ideas.store.change('ideen', 'remove')
    ideas.put()
    ideas.use.grant('alice', 'ideen', 1, True)
    assert _run(ideas.use, 'stand', {}) == {'zaehler': 2, 'mal': 1, 'zuletzt': 2}


# ------------------------------------------------------------------ HTTP: commands and page files


def test_click_and_chat_change_the_same_values_and_lose_access_together(ideas, client):
    from myai.engine.agent_loop import _myai_tool_schemas
    from myai.project_action import prepare
    from myai.turn_rights import turn_rights

    ideas.put()
    _as(client, 'alice')
    path = API + '/ideen/projects/garden/commands/'
    assert client.post(path + 'zaehlen', json={'version': 1, 'input': {'schritt': 1}}).status_code == 403
    assert client.post(API + '/ideen/grant', json={'version': 1, 'granted': True}).json() == {'granted': True}
    (item,) = client.get(API).json()['items']
    assert item == {
        'id': 'ideen',
        'name': 'Ideenzähler',
        'version': 1,
        'contract': 2,
        'area': {'name': 'Ideen', 'icon': API + '/ideen/web/1/icon.svg'},
        'tiles': [
            {'id': 'zaehler', 'name': 'Ideen'},
            {'id': 'verlauf', 'name': 'Ideen-Verlauf'},
            {'id': 'zettel', 'name': 'Ideenzettel', 'multiple': True},
        ],
        'commands': [
            {
                'id': 'stand',
                'name': 'Stand zeigen',
                'description': 'Zeigt, wie viele Ideen in diesem Projekt gezählt sind.',
                'input': {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False},
                'output': item['commands'][0]['output'],
            },
            *item['commands'][1:],
        ],
        'connections': [],
        'web': API + '/ideen/web/1/start.js',
        'granted': True,
    }
    assert item['commands'][1]['input']['properties']['schritt']['maximum'] == 10
    clicked = client.post(path + 'zaehlen', json={'version': 1, 'input': {'schritt': 2}})
    assert clicked.json() == {'output': {'zaehler': 2, 'mal': 1, 'zuletzt': 2}, 'changed': True}
    assert client.post(path + 'zaehlen', json={'version': 1, 'input': {'schritt': 20}}).status_code == 400
    assert client.post(path + 'zaehlen', json={'version': 1, 'input': 'x'}).status_code == 422
    assert (
        client.post(path + 'zaehlen', json={'version': 1, 'input': {}}, headers={INTERNAL_TOOL_HEADER: 'x'}).status_code
        == 403
    )

    request = SimpleNamespace(
        app=client.app, state=SimpleNamespace(), cookies={'odysseus_session': 'alice'}, headers={}
    )
    pending = {'mode': 'chat', 'project_name': 'garden', 'user_message': 'Zähl weiter'}
    asyncio.run(prepare(request, 'alice', pending))
    with turn_rights('alice', 'chat', pending, {}, request=request):
        (tool,) = _myai_tool_schemas({'project_action'})
        parameters = tool['function']['parameters']
        assert [
            target for target in parameters['properties']['target']['enum'] if not target.startswith('tabellen:')
        ] == [
            'ideen:stand',
            'ideen:zaehlen',
            'ideen:vorhaben',
            'ideen:anlegen',
            'ideen:zettel',
            'ideen:zettel-schreiben',
            'myai:pinnwand',  # 13c: the project's pinboard, wherever the chat has project commands
        ]
        assert 'Zählt die Ideen in diesem Projekt weiter' in tool['function']['description']
        assert '"maximum":10' in tool['function']['description']
        execute = request.state.project_action.execute
        assert execute('{"target":"ideen:zaehlen","input":{"schritt":11}}', 'alice')['exit_code'] == 1
        assert execute('{"target":"ideen:zaehlen","input":{"schritt":3}}', 'alice') == {
            'exit_code': 0,
            'output': '{"ideen:zaehlen": {"zaehler": 5, "mal": 2, "zuletzt": 3}}',
        }
        assert execute('{"target":"ideen:zaehlen"}', 'alice')['exit_code'] == 0
        assert client.post(path + 'stand', json={'version': 1, 'input': {}}).json()['output']['zaehler'] == 6
        assert client.post(API + '/ideen/grant', json={'version': 1, 'granted': False}).json() == {'granted': False}
        assert execute('{"target":"ideen:stand","input":{}}', 'alice')['exit_code'] == 1
        assert client.post(path + 'stand', json={'version': 1, 'input': {}}).status_code == 403

    _as(client, 'bob')
    assert client.post(API + '/ideen/grant', json={'version': 1, 'granted': True}).is_success
    assert client.post(path + 'stand', json={'version': 1, 'input': {}}).status_code == 404
    boat = API + '/ideen/projects/boat/commands/stand'
    assert client.post(boat, json={'version': 1, 'input': {}}).json() == {'output': EMPTY, 'changed': False}


def test_page_files_only_for_signed_in_people_and_the_installed_version(ideas, client):
    web = API + '/ideen/web/'
    assert client.get(web + '1/start.js').status_code == 401
    _as(client, 'alice')
    assert client.get(web + '1/start.js').status_code == 404
    ideas.put(**{'web/stil.css': 'p{}', 'web/bild.png': 'png', 'web/teil/mehr.json': '{}'})
    script = client.get(web + '1/start.js')
    assert script.status_code == 200
    assert script.content == (SOURCE / 'web/start.js').read_bytes()
    assert script.headers['content-type'] == 'text/javascript; charset=utf-8'
    assert script.headers['x-content-type-options'] == 'nosniff'
    assert script.headers['content-disposition'] == 'attachment'
    assert client.get(web + '1/icon.svg').headers['content-type'] == 'image/svg+xml'
    assert client.get(web + '1/stil.css').headers['content-type'].startswith('text/css')
    assert client.get(web + '1/bild.png').headers['content-type'] == 'image/png'
    assert client.get(web + '1/teil/mehr.json').headers['content-type'] == 'application/json'
    for wrong in (
        '1/notiz.txt',
        '1/teil/fehlt.json',
        '1/fehlt.js',
        '2/start.js',
        '0/start.js',
        'eins/start.js',
        '1/../entry.py',
        '1/%2e%2e/entry.py',
        '1/..%2fentry.py',
        '1/../python/rechnen.py',
        '1/',
        '1/web/start.js',
    ):
        assert client.get(web + wrong).status_code == 404, wrong
    assert client.get(web + '1/start.js', headers={INTERNAL_TOOL_HEADER: 'x'}).status_code == 403
    ideas.store.change('ideen', 'remove')
    assert client.get(web + '1/start.js').status_code == 404


def test_the_boundary_lets_only_the_command_and_page_file_addresses_through():
    import re

    from myai.app import boundary

    source = Path(boundary.__file__).read_text(encoding='utf-8')
    # Adjacent literals are one pattern.
    joined = re.sub(r"'\s*\n\s*r'", '', source)
    patterns = [re.compile(pattern) for pattern in re.findall(r"r'(/api/myai/(?:extensions|tables)/[^']+)'", joined)]
    allowed = lambda path: any(pattern.fullmatch(path) for pattern in patterns)  # noqa: E731
    assert allowed('/api/myai/extensions/ideen/projects/p-1/commands/zaehlen')
    assert not allowed('/api/myai/extensions/ideen/projects/p-1')
    assert allowed('/api/myai/extensions/ideen/web/12/teil/start.js')
    assert not allowed('/api/myai/extensions/ideen/web/0/start.js')
    assert not allowed('/api/myai/extensions/ideen/web/1/a%2fb.js')
    assert not allowed('/api/myai/extensions/ideen/projects/p/commands/Zaehlen')
    assert allowed('/api/myai/extensions/ideen/projects/p-1/runs/sammeln/start')
    assert allowed('/api/myai/extensions/ideen/runs/sammeln/suche')
    assert not allowed('/api/myai/extensions/ideen/projects/p-1/runs/sammeln')
    assert not allowed('/api/myai/extensions/Ideen/projects/p-1/runs/sammeln/start')
    assert allowed('/api/myai/tables/projects/p-1/tables') and allowed('/api/myai/tables/projects/p-1/table-files')
    assert allowed('/api/myai/tables/projects/p-1/commands/tabelle-stand')
    assert not allowed('/api/myai/tables/projects/p-1/tables/x') and not allowed('/api/myai/tables/p-1/tables')


# ------------------------------------------------------------------ descriptions


def test_only_bounded_descriptions_and_values_are_accepted():
    given = schema.checked(
        {
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'maxLength': 5},
                'liste': {'type': 'array', 'items': {'type': 'number', 'minimum': 0}, 'maxItems': 2},
                'art': {'type': 'string', 'enum': ['a', 'b']},
                'an': {'type': 'boolean'},
            },
            'required': ['name'],
        }
    )
    assert schema.fits(given, {'name': 'abc', 'liste': [1, 2.5], 'art': 'a', 'an': False})
    for value in (
        {},
        {'name': 'abcdef'},
        {'name': 'a', 'liste': [1, 2, 3]},
        {'name': 'a', 'liste': [-1]},
        {'name': 'a', 'liste': [float('nan')]},
        {'name': 'a', 'art': 'c'},
        {'name': 'a', 'an': 0},
        {'name': 'a', 'mehr': 1},
        {'name': 'a', 1: 2},
    ):
        assert not schema.fits(given, value), value
    assert not schema.fits(schema.checked({'type': 'string'}), 'x' * 4097)
    assert not schema.fits(
        schema.checked({'type': 'array', 'items': {'type': 'string'}, 'maxItems': 1000}), ['x' * 20] * 900
    )
    deep = {'type': 'integer'}
    for _ in range(8):
        deep = {'type': 'array', 'items': deep, 'maxItems': 1}
    for wrong in (
        {'type': ['string', 'null']},
        {'type': 'array', 'items': {'type': 'string'}},
        {'type': 'object', 'required': ['x']},
        {'type': 'string', 'pattern': 'a'},
        {'type': 'integer', 'minimum': 1.5},
        {'type': 'integer', 'minimum': 2, 'maximum': 1},
        {'type': 'object', 'additionalProperties': True},
        {'type': 'string', 'description': ''},
        deep,
    ):
        with pytest.raises(schema.SchemaError):
            schema.checked(wrong)


def test_t13_each_command_names_what_it_may_do_with_tables():
    """Paket 14a (T13): ``tables`` je Befehl, 'read' oder 'change'; ändern nur außerhalb des Chats und nur mit dem
    Tabellenrecht des Pakets."""
    from myai.app.packages.contract import registration

    def raw(allowed=True, **command):
        item = {'id': 'lesen', 'name': 'Lesen', 'description': 'Liest.', 'input': {'type': 'object'},
                'output': {'type': 'object'}, 'run': lambda _d, _i: {}, **command}  # fmt: skip
        return {
            'contract': 2,
            'area': {'name': 'Test', 'icon': 'web/icon.svg'},
            'tiles': [{'id': 'eins', 'name': 'Eins'}],
            'commands': [item],
            **({'tables': True} if allowed else {}),
        }

    files = {'web/icon.svg': b'<svg/>'}
    assert registration(raw(), files).commands['lesen'].tables is None
    assert registration(raw(tables='read'), files).commands['lesen'].tables == 'read'
    assert registration(raw(tables='change', chat=False), files).commands['lesen'].tables == 'change'
    for wrong in (
        raw(tables='change'),  # ändern nur auf der Seite, nie im Chat
        raw(tables='write', chat=False),
        raw(False, tables='read'),  # ohne Tabellenrecht des Pakets
        raw(tables=True),
    ):
        with pytest.raises(ValueError, match='tables'):
            registration(wrong, files)


def test_an_add_on_names_the_values_a_copy_leaves_behind_and_has_at_most_40_commands():
    from myai.app.packages.contract import registration

    def raw(count=1, **more):
        command = {'name': 'Lesen', 'description': 'Liest.', 'input': {'type': 'object'}, 'output': {'type': 'object'},
                   'run': lambda _d, _i: {}}  # fmt: skip
        return {
            'contract': 2,
            'area': {'name': 'Test', 'icon': 'web/icon.svg'},
            'tiles': [{'id': 'eins', 'name': 'Eins'}],
            'commands': [{'id': f'lesen-{number}', **command} for number in range(count)],
            **more,
        }

    files = {'web/icon.svg': b'<svg/>'}
    assert registration(raw(), files).not_copied == ()
    assert registration(raw(not_copied=['w-', 'fest']), files).not_copied == ('w-', 'fest')
    for wrong in ('w-', [''], ['W-'], [1], ['a'] * 25):
        with pytest.raises(ValueError, match='not_copied'):
            registration(raw(not_copied=wrong), files)
    assert len(registration(raw(40), files).commands) == 40
    with pytest.raises(ValueError, match='commands'):
        registration(raw(41), files)


def test_an_add_on_names_its_runs_on_a_command_only_for_its_page():
    from myai.app.packages.contract import registration

    async def los(_run, _input):
        return {}

    def raw(**more):
        command = {'name': 'Sammeln', 'description': 'Sammelt.', 'input': {'type': 'object'}, 'output': {'type': 'object'},
                   'run': lambda _d, _i: {}}  # fmt: skip
        return {
            'contract': 2,
            'area': {'name': 'Test', 'icon': 'web/icon.svg'},
            'tiles': [{'id': 'eins', 'name': 'Eins'}],
            'commands': [{'id': 'sammeln', 'chat': False, **command}, {'id': 'lesen', **command}],
            **more,
        }

    files = {'web/icon.svg': b'<svg/>'}
    run = {'id': 'sammeln', 'command': 'sammeln', 'steps': {'start': {'run': los}}}
    assert not registration(raw(), files).runs
    assert list(registration(raw(runs=[run]), files).runs) == ['sammeln']
    for wrong in (
        {**run, 'command': 'lesen'},  # the chat would get it
        {**run, 'command': 'fehlt'},
        {**run, 'shares': 'fehlt'},
        {**run, 'steps': {}},
        {**run, 'steps': {'stand': {'run': los}}},  # MyAI's own step
        {**run, 'steps': {'start': {'run': lambda _r, _i: {}}}},
        {**run, 'seconds': 100000},
        {**run, 'mehr': 1},
    ):
        with pytest.raises(ValueError, match='runs'):
            registration(raw(runs=[wrong]), files)
    week = {'id': 'woche', 'command': 'sammeln', 'shares': 'sammeln', 'steps': {'start': {'run': los, 'stays': True}}}
    both = registration(
        raw(runs=[week, {**run, 'seconds': 700, 'late': 'Zu lange.', 'cancelled': 'Halt.'}]), files
    ).runs
    # A run that takes another one's place has its limits, unless it names its own.
    assert (both['woche'].seconds, both['woche'].late, both['woche'].cancelled) == (700, 'Zu lange.', 'Halt.')
    assert both['woche'].steps['start'].stays
    assert registration(raw(runs=[{**week, 'seconds': 5}, run]), files).runs['woche'].seconds == 5
    chain = {**run, 'id': 'dritter', 'shares': 'woche'}
    for wrong in ([], 'sammeln', None, [run, run], [run, week, chain]):
        with pytest.raises(ValueError, match='runs'):
            registration(raw(runs=wrong), files)


def test_a_checked_package_is_reused_only_for_exactly_the_same_bytes_on_disk(ideas, client, monkeypatch):
    import os

    checks = []
    original = store.verify_package
    monkeypatch.setattr(store, 'verify_package', lambda raw, **given: checks.append(1) or original(raw, **given))
    ideas.put()
    _as(client, 'alice')
    script = API + '/ideen/web/1/start.js'
    assert client.get(script).status_code == 200
    checks.clear()
    for _ in range(3):
        assert client.get(script).status_code == 200
    assert checks == []

    # The same length and time stamp, one changed byte: never served from the earlier check.
    path = ideas.dir / 'addon-ideen.myai'
    raw, stat = path.read_bytes(), path.stat()
    changed = bytearray(raw)
    changed[-20] ^= 1
    path.write_bytes(bytes(changed))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert client.get(script).status_code == 404
    assert ideas.use.listings('alice') == []

    # A different, validly signed file put in place: its own check, its own content.
    path.write_bytes(build(ideas.source(**{'web/start.js': 'export default () => {};\n'}), ideas.signer, 1))
    assert client.get(script).content == b'export default () => {};\n'
    path.write_bytes(raw)
    assert client.get(script).content == (SOURCE / 'web/start.js').read_bytes()

    # Every change through the store forgets the check.
    checks.clear()
    ideas.put('update', version=2)
    assert ideas.store._verified == {}
    assert client.get(API + '/ideen/web/2/start.js').status_code == 200
    assert client.get(script).status_code == 404
    ideas.store.change('ideen', 'remove')
    assert ideas.store._verified == {}
    assert client.get(API + '/ideen/web/2/start.js').status_code == 404


# ------------------------------------------------------------------ review findings (13a)


def test_removal_never_waits_for_a_module_that_is_still_being_imported(ideas, probe):
    import threading
    import time

    gate = threading.Event()
    probe.during = lambda: gate.wait(5)
    entry = (SOURCE / 'entry.py').read_text(encoding='utf-8')
    entry = entry.replace(
        'def stand(daten, _eingabe):\n', 'def stand(daten, _eingabe):\n    from . import langsam  # noqa\n'
    )
    ideas.put(**{'entry.py': entry, 'python/langsam.py': 'import package_probe\npackage_probe.during()\n'})
    ideas.use.grant('alice', 'ideen', 1, True)
    ended = {}

    def command():
        try:
            _run(ideas.use, 'stand', {})
        except PackageError as exc:
            ended['status'] = exc.status

    running = threading.Thread(target=command)
    running.start()
    time.sleep(0.2)
    removal = threading.Thread(target=lambda: ideas.store.change('ideen', 'remove'))
    removal.start()
    removal.join(2)
    assert not removal.is_alive(), 'the removal waited for package code'
    assert ideas.use._lock.acquire(timeout=0.5)
    ideas.use._lock.release()
    assert ideas.use.listings('alice') == []
    gate.set()
    running.join(5)
    assert ended == {'status': 409}


def test_code_read_before_a_removal_never_runs_and_stays_unregistered(ideas, probe, monkeypatch):
    import threading

    ran = []
    entry = 'import package_probe\npackage_probe.during()\n' + (SOURCE / 'entry.py').read_text(encoding='utf-8')
    ideas.put(**{'entry.py': entry})
    probe.during = lambda: ran.append('entry ran')
    read, resume = threading.Event(), threading.Event()
    load = ideas.store.load

    def slow(package_id):
        package = load(package_id)
        if threading.current_thread().name == 'slow':
            read.set()
            resume.wait(5)
        return package

    monkeypatch.setattr(ideas.store, 'load', slow)
    ideas.use._registered.clear()
    found = {}
    reader = threading.Thread(target=lambda: found.setdefault('items', ideas.use.listings('alice')), name='slow')
    reader.start()
    assert read.wait(5)
    ideas.store.change('ideen', 'remove')
    resume.set()
    reader.join(5)
    assert ran == []
    assert found['items'] == []
    assert ideas.use._registered == {}


def test_the_build_tool_packs_only_package_files_and_keeps_keys_out(tmp_path, capsys):
    import subprocess

    from cryptography.hazmat.primitives import serialization

    source = tmp_path / 'quelle'
    shutil.copytree(SOURCE, source)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    for name, content in (('.env', 'GEHEIM=x'), ('entry.py~', 'alt'), ('web/.versteckt.js', ''), ('python/a.pyc', '')):
        (source / name).write_text(content)
    (source / '__pycache__').mkdir()
    (source / '__pycache__/entry.cpython-313.pyc').write_bytes(b'x')
    package = verify_package(
        build(source, key), public_key=key.public_key().public_bytes_raw(), app_version=5, expected_id='ideen'
    )
    assert set(package.files) == {'entry.py', 'python/rechnen.py', 'web/start.js', 'web/icon.svg'}

    for name in ('schluessel.pem', 'notiz.txt', 'web/Glühbirne 1.svg', 'python/2fach.py'):
        (source / name).write_bytes(pem if name.endswith('.pem') else b'x')
        with pytest.raises(ValueError, match='gehört nicht'):
            build(source, key)
        (source / name).unlink()
    (source / 'schluessel.pem').write_bytes(pem)
    with pytest.raises(SystemExit):
        build_main([str(source), '--key', str(source / 'schluessel.pem'), '--out', str(tmp_path / 'p.myai')])
    assert 'Quellordner' in capsys.readouterr().err
    assert not (tmp_path / 'p.myai').exists()

    work = tmp_path / 'arbeitsbaum'
    work.mkdir()
    subprocess.run(['git', '-C', str(work), 'init', '-q'], check=True)
    with pytest.raises(ValueError, match='Git'):
        new_key(work / 'schluessel.pem')
    assert not (work / 'schluessel.pem').exists()
    (work / '.gitignore').write_text('*.pem\n')
    new_key(work / 'schluessel.pem')
    assert read_key(work / 'schluessel.pem')


def test_page_file_names_are_the_ones_the_access_check_lets_through():
    import re

    from myai.app import boundary
    from myai.app.packages import contract

    source = Path(boundary.__file__).read_text(encoding='utf-8')
    (pattern,) = [re.compile(found) for found in re.findall(r"r'(/api/myai/extensions/[^']+/web/[^']+)'", source)]
    for name in ('start.js', 'teil/mehr.json', 'a-b_c.1.css', 'x.png'):
        assert contract.web_type('web/' + name)
        assert pattern.fullmatch('/api/myai/extensions/ideen/web/1/' + name)
    for name in (
        'Glühbirne.svg',
        'a b.js',
        '.versteckt.js',
        'a/../b.js',
        'teil/.x.js',
        'a%2fb.js',
        'readme.txt',
        '.js',
    ):
        assert contract.web_type('web/' + name) is None, name


def test_an_emptied_value_reads_as_missing_and_reaches_other_devices_as_a_stamped_value():
    from myai.app.packages.extensions import Values

    values = Values({'zaehler': 1, 'notiz': 'x'})
    values.set('zaehler', None)
    assert values.get('zaehler', 0) == 0
    assert values.keys() == ['notiz']
    assert values.changed == {'zaehler': None}
    assert Values({'zaehler': None}).get('zaehler', 7) == 7
