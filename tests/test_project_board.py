"""Umbaupaket 13c: the pinboard belongs to the project. Stored on the server with the project's arrangement, joined tile
by tile in the device sync (protocol 45), carried in the backup; click and chat change it the same way. Synthetic data.
"""

import copy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from test_assistant_credentials import database  # noqa: F401
from test_device_attachment_sync import _exchange, devices  # noqa: F401
from test_project_folders import _run, app  # noqa: F401
from tables_welt import _paket_installieren, world_mit_paket  # noqa: F401
from myai import assistant, backup_archive
from myai import project_board as pinboard
from myai import project_workspace as shelf
from myai.app import device_project_records as records
from myai.base.database import Base, Project

BEISPIEL = {
    'id': 'beispiel',
    'contract': 2,
    'tiles': [
        {'id': 'website', 'name': 'Website prüfen', 'tool': 'Ist deine Seite gut zu finden?'},
        {'id': 'notiz', 'name': 'Notiz zum Vorhaben', 'multiple': True},
    ],
}
OTHER = {'id': 'ideen', 'contract': 2, 'tiles': [{'id': 'zaehler', 'name': 'Ideen'}]}


def _project(area=None, workspace=None):
    return Project(id='p', owner='alice', name='P', package_id=area, workspace=workspace)


def _ids(result):
    return [tile['id'] for tile in result['tiles']]


def test_the_kinds_follow_the_project_and_the_default_board_is_not_stored():
    plain, vorhaben = _project(), _project('beispiel')
    listings = [BEISPIEL, OTHER]
    assert list(pinboard.kinds(plain, listings)) == [*pinboard.FIXED, pinboard.TABLE_VIEW]
    assert list(pinboard.kinds(vorhaben, listings)) == [
        *pinboard.FIXED,
        pinboard.TABLE_VIEW,
        'package:beispiel:website',
        'package:beispiel:notiz',
    ]
    known = pinboard.kinds(vorhaben, listings)
    shown = pinboard.shown(vorhaben, known)
    # A new Vorhaben starts with its chats only: the person picks the add-on's tools, files and the rest wait in „Werkzeug hinzufügen“.
    assert _ids(shown) == ['chats']
    assert shown['stored'] is False and vorhaben.workspace is None
    assert [item['kind'] for item in shown['addable']] == [
        'files',
        'calendar',
        'tasks',
        'mail',
        'note',
        'package:beispiel:website',
        'package:beispiel:notiz',
    ]
    # A normal project keeps MyAI's first four.
    assert _ids(pinboard.shown(plain, pinboard.kinds(plain, listings))) == ['chats', 'files', 'calendar', 'tasks']


def test_a_board_stored_before_keeps_its_order_whatever_the_defaults():
    project = _project('beispiel')
    known = pinboard.kinds(project, [BEISPIEL])
    old = ['chats', 'files', 'calendar', 'tasks', 'package:beispiel:website']
    shelf.keep_board(
        project, {kind: {'on': True, 'pos': (n + 1) * pinboard.SPACING, 'at': 1} for n, kind in enumerate(old)}
    )
    assert _ids(pinboard.shown(project, known)) == old


def test_add_move_remove_and_restore_keep_their_place():
    project = _project('beispiel')
    known = pinboard.kinds(project, [BEISPIEL])
    pinboard.change(project, known, 'add', kind='package:beispiel:website', index=0)
    pinboard.change(project, known, 'add', kind='files')
    added = pinboard.change(project, known, 'add', kind='mail', index=1)
    assert added['tile'] == 'mail' and added['index'] == 1 and added['before'] is None
    assert _ids(added) == ['package:beispiel:website', 'mail', 'chats', 'files']
    # Stored now: the default tiles carry the time 1, so that any real change elsewhere counts more.
    stored = shelf.board(project)
    assert stored['chats']['at'] == pinboard.FIRST_AT and stored['mail']['at'] > pinboard.FIRST_AT
    with pytest.raises(HTTPException) as refused:
        pinboard.change(project, known, 'add', kind='mail')
    assert refused.value.status_code == 409
    moved = pinboard.change(project, known, 'move', tile='chats', index=0)
    assert _ids(moved)[0] == 'chats' and moved['index'] == 0
    gone = pinboard.change(project, known, 'remove', tile='files')
    assert gone['index'] == 3 and 'files' not in _ids(gone) and 'files' in [i['kind'] for i in gone['addable']]
    back = pinboard.change(project, known, 'restore', tile='files', index=gone['index'])
    assert _ids(back) == _ids(moved)
    for op, values, status in (
        ('add', {'kind': 'unbekannt'}, 404),
        ('add', {'kind': 'package:ideen:zaehler'}, 404),
        ('move', {'tile': 'note', 'index': 0}, 404),
        ('move', {'tile': '../x', 'index': 0}, 404),
        ('remove', {'tile': 'note'}, 404),
        ('restore', {'tile': 'files'}, 409),
        ('move', {'tile': 'files'}, 422),
        ('drop', {}, 422),
    ):
        with pytest.raises(HTTPException) as refused:
            pinboard.change(project, known, op, **values)
        assert refused.value.status_code == status, (op, values)


def test_a_kind_the_add_on_allows_more_than_once_gets_its_own_ids_and_the_rest_stay_single():
    project = _project('beispiel')
    known = pinboard.kinds(project, [BEISPIEL])
    first = pinboard.change(project, known, 'add', kind='package:beispiel:notiz')
    second = pinboard.change(project, known, 'add', kind='package:beispiel:notiz')
    assert first['tile'] != second['tile']
    for tile in (first['tile'], second['tile']):
        assert tile.startswith('package:beispiel:notiz~') and shelf.TILE_RE.fullmatch(tile)
    assert [tile['kind'] for tile in second['tiles']].count('package:beispiel:notiz') == 2
    # Still offered: a third one may come; „Website prüfen“ is single and stays out of the menu while it is there.
    assert [item['kind'] for item in second['addable']] == [
        'files',
        'calendar',
        'tasks',
        'mail',
        'note',
        'package:beispiel:website',
        'package:beispiel:notiz',
    ]
    pinboard.change(project, known, 'add', kind='package:beispiel:website')
    with pytest.raises(HTTPException):
        pinboard.change(project, known, 'add', kind='package:beispiel:website')


def test_add_offers_the_newest_five_views_off_the_board_and_then_all_views():
    project = _project()
    known = pinboard.kinds(project, [])
    kept = [{'tile': f'tabelle~{index:08x}', 'titel': f'Umsatz {index}', 'datei': 'kasse.csv'} for index in range(7)]
    assert [item['name'] for item in pinboard.shown(project, known)['addable']][-1] != pinboard.ALL_VIEWS
    pinboard.change(project, known, 'add', kind='tabelle', tile=kept[0]['tile'], views=kept)
    addable = pinboard.shown(project, known, kept)['addable']
    offered = [item for item in addable if item['kind'] == 'tabelle']
    assert [item.get('tile') for item in offered] == [item['tile'] for item in kept[1:6]] + [None]
    assert offered[0]['name'] == 'Umsatz 1' and offered[0]['detail'] == 'kasse.csv' and offered[-1]['all'] is True
    with pytest.raises(HTTPException) as again:
        pinboard.change(project, known, 'add', kind='tabelle', tile=kept[0]['tile'], views=kept)
    assert again.value.status_code == 409
    with pytest.raises(HTTPException) as gone:
        pinboard.change(project, known, 'add', kind='tabelle', tile=kept[6]['tile'], views=[])
    assert gone.value.status_code == 404
    assert all(item['kind'] != 'tabelle' for item in pinboard.shown(project, known, [])['addable'])


def test_twenty_tiles_and_more_than_the_limit():
    project = _project('beispiel')
    known = pinboard.kinds(project, [BEISPIEL])
    for _ in range(19):
        pinboard.change(project, known, 'add', kind='package:beispiel:notiz', index=0)
    shown = pinboard.shown(project, known)
    assert len(shown['tiles']) == 20
    # Moving the last to the front again and again leaves no gaps: positions are given anew where there is no room.
    for _ in range(40):
        last = shown['tiles'][-1]['id']
        shown = pinboard.change(project, known, 'move', tile=last, index=0)
        assert _ids(shown)[0] == last and len(shown['tiles']) == 20
    for _ in range(10):
        pinboard.change(project, known, 'add', kind='package:beispiel:notiz')
    full = pinboard.shown(project, known)
    assert len(full['tiles']) == pinboard.MAX_TILES and full['addable'] == []
    with pytest.raises(HTTPException) as refused:
        pinboard.change(project, known, 'add', kind='note')
    assert refused.value.status_code == 409


def test_the_message_brings_a_removed_tile_back_only_while_nothing_changed_it_since():
    project = _project('beispiel')
    known = pinboard.kinds(project, [BEISPIEL])
    pinboard.change(project, known, 'add', kind='files')
    gone = pinboard.change(project, known, 'remove', tile='files')
    stamp = gone['after']['at']
    # Elsewhere the tile came back and went again: the message's undo must not bring it back.
    pinboard.change(project, known, 'restore', tile='files', index=0)
    again = pinboard.change(project, known, 'remove', tile='files')
    with pytest.raises(HTTPException) as refused:
        pinboard.change(project, known, 'restore', tile='files', index=gone['index'], since=stamp)
    assert refused.value.status_code == 409
    back = pinboard.change(project, known, 'restore', tile='files', index=again['index'], since=again['after']['at'])
    assert 'files' in _ids(back)


def test_an_emptied_order_of_this_device_is_taken_over_too():
    project = _project()
    known = pinboard.kinds(project)
    assert _ids(pinboard.change(project, known, 'adopt', order=[])) == []


def test_the_order_of_this_device_is_taken_over_once():
    project = _project('ideen')
    known = pinboard.kinds(project, [OTHER])
    taken = pinboard.change(project, known, 'adopt', order=['tasks', 'unbekannt', 'package:ideen:zaehler', 'tasks'])
    assert _ids(taken) == ['tasks', 'package:ideen:zaehler'] and taken['stored']
    # Once stored, an order kept on another device changes nothing.
    again = pinboard.change(project, known, 'adopt', order=['mail'])
    assert _ids(again) == ['tasks', 'package:ideen:zaehler']


def test_stored_boards_are_checked_and_join_tile_by_tile():
    board = {'chats': {'on': True, 'pos': 1, 'at': 5}}
    value = {'folders': {}, 'places': {}, 'pinned': {}, 'board': board}
    assert shelf.normalize(value) == value
    # An empty board is no board: the arrangement looks as an older device stores it.
    assert shelf.normalize({**value, 'board': {}}) is None
    for bad in (
        {'Chats': {'on': True, 'pos': 1, 'at': 5}},
        {'chats~0a1b2c3': {'on': True, 'pos': 1, 'at': 5}},
        {'package:Beispiel:x': {'on': True, 'pos': 1, 'at': 5}},
        {'chats': {'on': 1, 'pos': 1, 'at': 5}},
        {'chats': {'on': True, 'pos': -1, 'at': 5}},
        {'chats': {'on': True, 'pos': 2**53, 'at': 5}},
        {'chats': {'on': True, 'pos': 1, 'at': 0}},
        {'chats': {'on': True, 'pos': 1, 'at': 5, 'farbe': 'rot'}},
        [],
    ):
        with pytest.raises(ValueError):
            shelf.normalize({**value, 'board': bad})
    pc = {
        'folders': {},
        'places': {},
        'pinned': {},
        'board': {
            'chats': {'on': True, 'pos': 10, 'at': 1},
            'files': {'on': False, 'pos': 20, 'at': 30},
            'mail': {'on': True, 'pos': 15, 'at': 31},
        },
    }
    phone = {
        'folders': {},
        'places': {},
        'pinned': {},
        'board': {
            'chats': {'on': True, 'pos': 40, 'at': 32},
            'files': {'on': True, 'pos': 20, 'at': 1},
            'note': {'on': True, 'pos': 5, 'at': 33},
        },
    }
    joined = shelf.merge(pc, phone)
    assert joined == shelf.merge(phone, pc)
    assert joined['board'] == {
        'chats': {'on': True, 'pos': 40, 'at': 32},  # moved later
        'files': {'on': False, 'pos': 20, 'at': 30},  # removed: does not come back
        'mail': {'on': True, 'pos': 15, 'at': 31},  # pinned on one device, now on both
        'note': {'on': True, 'pos': 5, 'at': 33},
    }


def _board_device(device):
    with device['sessions'].begin() as db:
        db.add(Project(id='umzug', owner=device['owner'], name='Umzug'))


def _change(device, op, **values):
    with device['sessions'].begin() as db:
        project = db.get(Project, 'umzug')
        return pinboard.change(project, pinboard.kinds(project), op, **values)


def _tiles(device):
    with device['sessions']() as db:
        project = db.get(Project, 'umzug')
        return _ids(pinboard.shown(project, pinboard.kinds(project)))


def _workspace(device):
    with device['sessions']() as db:
        return db.get(Project, 'umzug').workspace


def test_two_devices_pinning_at_the_same_time_keep_both_and_a_removed_tile_stays_away(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _board_device(desktop)
    _exchange(devices, {}, monkeypatch)
    assert _tiles(phone) == _tiles(desktop) == ['chats', 'files', 'calendar', 'tasks']
    _change(desktop, 'add', kind='mail')
    _change(phone, 'add', kind='note', index=0)
    _change(phone, 'remove', tile='calendar')
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _tiles(phone) == _tiles(desktop) == ['note', 'chats', 'files', 'tasks', 'mail']
    # The desktop still had the calendar from the default: it does not come back at the next sync either.
    _change(desktop, 'move', tile='mail', index=0)
    for _ in range(2):
        _exchange(devices, {}, monkeypatch, paired=True)
    assert _tiles(phone) == _tiles(desktop) == ['mail', 'note', 'chats', 'files', 'tasks']
    assert _workspace(phone) == _workspace(desktop)


def test_a_board_travels_in_the_project_record_and_counts_as_the_same_project():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    board = {'folders': {}, 'places': {}, 'pinned': {}, 'board': {'chats': {'on': True, 'pos': 1, 'at': 5}}}
    with sessionmaker(bind=engine)() as db:
        db.add(Project(id='umzug', owner='alice', name='Umzug', workspace=board))
        db.commit()
        new = records.export_with_blocked(db, 'alice', limit=10)[0][0]
        assert new['values'][records.WORKSPACE] == board
        assert records.normalize(new) == new
        assert records.current(db, 'alice', new) == 'same'
    engine.dispose()


def test_the_backup_carries_the_board_through_restore(tmp_path):
    from test_backup_archive import NoFiles

    board = {
        'folders': {},
        'places': {},
        'pinned': {},
        'board': {
            'package:beispiel:website': {'on': True, 'pos': 1, 'at': 5},
            'files': {'on': False, 'pos': 2, 'at': 6},
        },
    }

    def database():
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        return engine, sessionmaker(bind=engine)()

    engine, db = database()
    db.add(Project(id='umzug', owner='alice', name='Umzug', workspace=board))
    db.commit()
    (tmp_path / 'memory.json').write_text('[]')
    (tmp_path / 'user_prefs.json').write_text('{"_users": {}}')
    archive = backup_archive.collect('alice', session=db, data_dir=tmp_path, files_helper=NoFiles)
    db.close()
    engine.dispose()
    assert archive['version'] == 19
    assert archive['records']['projects'][0]['workspace'] == board
    engine, target = database()
    folder = tmp_path / 'neu'
    folder.mkdir()
    (folder / 'memory.json').write_text('[]')
    (folder / 'user_prefs.json').write_text('{"_users": {}}')
    backup_archive.prepare_restore(archive, 'carol', session=target, data_dir=folder, files_helper=NoFiles).apply()
    project = target.query(Project).one()
    assert (project.owner, project.workspace) == ('carol', board)
    assert _ids(pinboard.shown(project, pinboard.kinds(project, [BEISPIEL]))) == []  # not a Vorhaben here
    target.close()
    engine.dispose()


def test_the_board_is_the_projects_own_and_another_account_sees_nothing(app):  # noqa: F811
    async def exercise(client):
        path = '/api/projects/umzug/board'
        first = (await client.get(path)).json()
        assert _ids(first) == ['chats', 'files', 'calendar', 'tasks'] and first['stored'] is False
        added = (await client.post(path, json={'op': 'add', 'kind': 'mail', 'index': 0})).json()
        assert added['tile'] == 'mail' and _ids(added)[0] == 'mail' and added['stored'] is True
        assert 'before' not in added
        removed = (await client.post(path, json={'op': 'remove', 'tile': 'files'})).json()
        assert removed['index'] == 2
        back = (await client.post(path, json={'op': 'restore', 'tile': 'files', 'index': 2})).json()
        assert _ids(back) == ['mail', 'chats', 'files', 'calendar', 'tasks']
        assert (await client.post(path, json={'op': 'add', 'kind': 'package:x:y'})).status_code == 404
        assert (await client.post(path, json={'op': 'move', 'tile': 'files', 'index': -1})).status_code == 422
        # Bob's own „Umzug“ has another id; Alice's board is no one else's.
        for method, body in (('GET', None), ('POST', {'op': 'remove', 'tile': 'mail'})):
            response = await client.request(method, path, json=body, headers={'x-user': 'bob'})
            assert response.status_code == 404
        assert _ids((await client.get(path)).json())[0] == 'mail'
        return True

    assert _run(app, exercise)
    with assistant.SessionLocal() as db:
        assert db.get(Project, 'bobs').workspace is None


def test_chat_and_click_change_the_same_board_and_the_chat_can_be_undone(world_mit_paket):  # noqa: F811
    world = world_mit_paket
    import asyncio
    import json
    from types import SimpleNamespace

    from myai.engine.agent_loop import _myai_tool_schemas
    from myai.project_action import prepare
    from myai.turn_rights import turn_rights

    _paket_installieren(world, 'ideen')
    world.as_user('alice')
    vorhaben = world.client.post(
        '/api/myai/extensions/ideen/area/projects', json={'version': 1, 'name': 'Café am Markt'}
    ).json()
    path = f"/api/projects/{vorhaben['id']}/board"
    board = lambda: _ids(world.client.get(path).json())  # noqa: E731
    assert board() == ['chats'], 'a new Vorhaben starts with its chats only'
    for kind, index in (('package:ideen:website', 0), ('files', 2)):
        assert world.client.post(path, json={'op': 'add', 'kind': kind, 'index': index}).status_code == 200
    assert board() == ['package:ideen:website', 'chats', 'files']
    request = SimpleNamespace(app=world.app, state=SimpleNamespace(), cookies={'odysseus_session': 'alice'}, headers={})
    pending = {'mode': 'chat', 'project_name': 'Café am Markt', 'user_message': 'Nimm „Website prüfen“ weg.'}
    asyncio.run(prepare(request, 'alice', pending))

    def chat(**given):
        with turn_rights('alice', 'chat', pending, {}, request=request):
            return request.state.project_action.execute(
                json.dumps({'target': pinboard.TARGET, 'input': given}, ensure_ascii=False), 'alice'
            )

    with turn_rights('alice', 'chat', pending, {}, request=request):
        (schema,) = _myai_tool_schemas({'project_action'})
        assert pinboard.TARGET in schema['function']['parameters']['properties']['target']['enum']
        assert '1. Website prüfen (package:ideen:website)' in schema['function']['description']
    removed = chat(aktion='entfernen', kachel='Website prüfen')
    assert removed['exit_code'] == 0 and removed['myai_log']['summary'] == 'Kachel „Website prüfen“ entfernt'
    assert json.loads(removed['output'])[pinboard.TARGET] == ['Chats', 'Dateien']
    assert board() == ['chats', 'files'], 'the click sees what the chat did'
    # „Rückgängig“ at the chat card brings it back at its place.
    undo = f"/api/myai/assistant/protocol/{removed['myai_log']['id']}/undo"
    undone = world.client.post(undo)
    assert undone.status_code == 200 and undone.json()['board_changed'] is True
    assert board() == ['package:ideen:website', 'chats', 'files']
    for wrong, error in (
        ({'aktion': 'loeschen', 'kachel': 'tasks'}, 'Die Angaben passen nicht zur Pinnwand.'),
        ({'aktion': 'entfernen', 'kachel': 'Wetter'}, 'Diese Kachel gibt es hier nicht.'),
        ({'aktion': 'verschieben', 'kachel': 'tasks'}, 'Zum Verschieben fehlt die Stelle.'),
        ({'aktion': 'verschieben', 'kachel': 'tasks', 'stelle': 0}, 'Die Angaben passen nicht zur Pinnwand.'),
        ({'aktion': 'hinzufuegen', 'kachel': 'Wetter'}, 'Diese Kachel gibt es hier nicht.'),
        ({'aktion': 'hinzufuegen', 'kachel': 'package:ideen:zaehler'}, 'Diese Kachel gibt es hier nicht.'),
    ):
        assert chat(**wrong) == {'exit_code': 1, 'error': error}, wrong
    assert chat(aktion='verschieben', kachel='Dateien', stelle=1)['exit_code'] == 0
    assert board()[0] == 'files'
    # The chat adds a tile, the person removes it by click: the chat's „Rückgängig“ overwrites nothing.
    added = chat(aktion='hinzufuegen', kachel='Mails', stelle=2)
    assert board()[1] == 'mail'
    assert world.client.post(path, json={'op': 'remove', 'tile': 'mail'}).status_code == 200
    conflict = world.client.post(f"/api/myai/assistant/protocol/{added['myai_log']['id']}/undo")
    assert conflict.status_code == 409 and 'mail' not in board()
    # Another account has no project of that id, neither by click nor by chat.
    world.as_user('bob')
    assert world.client.get(path).status_code == 404
    assert world.client.post(path, json={'op': 'add', 'kind': 'mail'}).status_code == 404


def test_a_table_command_on_the_route_knows_the_tiles_of_the_persons_add_ons_like_the_chat(
    world_mit_paket, monkeypatch
):
    from myai.tables import lauf

    world = world_mit_paket
    _paket_installieren(world, 'ideen')
    world.as_user('alice')
    vorhaben = world.client.post('/api/myai/extensions/ideen/area/projects', json={'version': 1, 'name': 'V'}).json()
    seen = []

    def run(owner, project_id, name, given, *, chat=False, listings=()):
        seen.append(listings)
        return {'ok': True}

    monkeypatch.setattr(lauf, 'run', run)
    answer = world.client.post(f'/api/myai/tables/projects/{vorhaben["id"]}/commands/anzeigen', json={'input': {}})
    assert answer.status_code == 200 and len(seen) == 1
    (item,) = [item for item in seen[0] if item['id'] == 'ideen']
    assert [tile['id'] for tile in item['tiles']] == ['website', 'notiz']
