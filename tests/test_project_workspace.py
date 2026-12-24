"""O1, „Projekt als Arbeitsort“: folders for a project's files, the project's files under Dokumente (P1),
device sync (protocol 34) and backup."""

import copy
import json
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from test_assistant_credentials import database  # noqa: F401
from assistant_patch import patch_assistant
from test_device_attachment_sync import _exchange, devices  # noqa: F401
from test_project_folders import _run, app, _project_items  # noqa: F401
from myai import assistant, backup_archive
from myai import project_workspace as shelf
from myai.app import device_project_records as records
from myai.app.device_sync_merge import digest
from myai.base.database import Base, ChatMessage, Document, Project, ProjectSource, Session

OLD = datetime(2025, 1, 2, 3, 4, 5)


def _source(db, project, source_id, title):
    db.add(
        ProjectSource(
            id=source_id,
            project_id=project,
            kind='file',
            reference=f'{source_id}.txt',
            title=title,
            content=f'Text von {title}',
            attachment={'attachment_id': f'{source_id}.txt', 'name': title, 'mime': 'text/plain', 'size': 10},
            truncated=False,
        )
    )


def _places(project):
    """Where each file lies as stored (None: the top, kept so that no other device moves it back)."""
    return {item: place['folder'] for item, place in shelf.stored(project)['places'].items()}


def _files(app, owner='alice'):  # noqa: F811
    return _run(app, lambda client: client.get('/api/projects/umzug/files', headers={'x-user': owner}))


def test_folders_hold_files_and_documents_and_stay_with_their_owner(app):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        _source(db, 'umzug', 'mietvertrag', 'Mietvertrag.txt')
        _source(db, 'bobs', 'bob-datei', 'Geheim.txt')
        db.add(
            Document(id='checkliste', owner='alice', title='Checkliste', current_content='Kisten', project_id='umzug')
        )
        db.add(Document(id='frei', owner='alice', title='Ohne Projekt', current_content='x'))

    async def exercise(client):
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert listed['folders'] == [] and listed['project'] == {'id': 'umzug', 'name': 'Umzug'}
        assert [(item['id'], item['kind'], item['folder']) for item in listed['files']] == [
            ('checkliste', 'document', None),
            ('mietvertrag', 'file', None),
        ], 'by name'
        folder = (await client.post('/api/projects/umzug/folders', json={'name': '  Verträge   2026 '})).json()
        assert folder['name'] == 'Verträge 2026' and folder['id'].startswith('f')
        assert (await client.post('/api/projects/umzug/folders', json={'name': 'verträge 2026'})).status_code == 409
        for bad in ('x\u0007', 'Ver\u200ftr\u00e4ge', 'Zeile\u2028zwei', 'Absatz\u2029zwei', '\u200b'):
            assert (await client.post('/api/projects/umzug/folders', json={'name': bad})).status_code == 422, bad
        # The same name typed in another Unicode form is the same name.
        composed = await client.post(
            '/api/projects/umzug/folders', json={'name': 'Verträge 2026'.replace('ä', 'a\u0308')}
        )
        assert composed.status_code == 409
        for item in ('mietvertrag', 'checkliste'):
            moved = await client.put(f'/api/projects/umzug/files/{item}/folder', json={'folder': folder['id']})
            assert moved.json() == {'folder': folder['id']}
        # Only the project's own files can go into its folders; a folder must exist.
        assert (
            await client.put('/api/projects/umzug/files/frei/folder', json={'folder': folder['id']})
        ).status_code == 404
        assert (
            await client.put('/api/projects/umzug/files/bob-datei/folder', json={'folder': None})
        ).status_code == 404
        assert (
            await client.put('/api/projects/umzug/files/checkliste/folder', json={'folder': 'fnichtda12'})
        ).status_code == 404
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert {item['id']: item['folder'] for item in listed['files']} == {
            'mietvertrag': folder['id'],
            'checkliste': folder['id'],
        }
        renamed = await client.patch(f'/api/projects/umzug/folders/{folder["id"]}', json={'name': 'Verträge'})
        assert renamed.json() == {'id': folder['id'], 'name': 'Verträge'}
        assert (
            await client.put('/api/projects/umzug/files/checkliste/folder', json={'folder': None})
        ).status_code == 200

        # Another person sees and changes nothing of it.
        bob = {'x-user': 'bob'}
        assert (await client.get('/api/projects/umzug/files', headers=bob)).status_code == 404
        assert (await client.post('/api/projects/umzug/folders', json={'name': 'Bob'}, headers=bob)).status_code == 404
        assert (
            await client.patch(f'/api/projects/umzug/folders/{folder["id"]}', json={'name': 'B'}, headers=bob)
        ).status_code == 404
        assert (await client.delete(f'/api/projects/umzug/folders/{folder["id"]}', headers=bob)).status_code == 404
        assert (
            await client.put('/api/projects/umzug/files/mietvertrag/folder', json={'folder': None}, headers=bob)
        ).status_code == 404
        assert (await client.get('/api/projects/bobs/files')).status_code == 404

        # Deleting a folder keeps its files at the top; „Rückgängig“ brings folder and files back.
        removed = (await client.delete(f'/api/projects/umzug/folders/{folder["id"]}')).json()
        assert removed == {'id': folder['id'], 'name': 'Verträge', 'items': ['mietvertrag']}
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert listed['folders'] == [] and all(item['folder'] is None for item in listed['files'])
        back = await client.post(
            '/api/projects/umzug/folders', json={'name': 'Verträge', 'id': folder['id'], 'items': removed['items']}
        )
        assert back.json() == {'id': folder['id'], 'name': 'Verträge'}
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert {item['id']: item['folder'] for item in listed['files']} == {
            'mietvertrag': folder['id'],
            'checkliste': None,
        }
        assert (
            await client.post('/api/projects/umzug/folders', json={'name': 'Neu', 'id': folder['id']})
        ).status_code == 409
        return folder

    folder = _run(app, exercise)
    with assistant.SessionLocal() as db:
        project = db.get(Project, 'umzug')
        assert shelf.folders(project) == [{'id': folder['id'], 'name': 'Verträge'}]
        assert _places(project) == {'mietvertrag': folder['id'], 'checkliste': None}
        assert db.get(Project, 'bobs').workspace is None


def test_a_file_out_of_sight_keeps_its_folder_and_one_in_another_project_leaves_it(app):  # noqa: F811
    """Archived, in the trash or not yet arrived: the place stays. Moved to another project: it goes (review)."""
    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='steuer', owner='alice', name='Steuer'))
        db.add(Document(id='checkliste', owner='alice', title='Checkliste', current_content='x', project_id='umzug'))
        db.add(Document(id='angebot', owner='alice', title='Angebot', current_content='x', project_id='umzug'))

    async def exercise(client):
        a = (await client.post('/api/projects/umzug/folders', json={'name': 'A'})).json()
        for item in ('checkliste', 'angebot'):
            await client.put(f'/api/projects/umzug/files/{item}/folder', json={'folder': a['id']})
        with assistant.SessionLocal.begin() as db:
            db.get(Document, 'checkliste').archived = True
            db.get(Document, 'angebot').is_active = False
        b = (await client.post('/api/projects/umzug/folders', json={'name': 'B'})).json()
        await client.patch(f'/api/projects/umzug/folders/{b["id"]}', json={'name': 'B2'})
        assert (await client.get('/api/projects/umzug/files')).json()['files'] == []
        with assistant.SessionLocal.begin() as db:
            db.get(Document, 'checkliste').archived = False
            db.get(Document, 'angebot').is_active = True
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert {item['id']: item['folder'] for item in listed['files']} == {'checkliste': a['id'], 'angebot': a['id']}
        # Into another project and back: there and here it lies at the top.
        assert (await client.post('/api/document/angebot/project', json={'project_id': 'steuer'})).status_code == 200
        assert (await client.post('/api/document/angebot/project', json={'project_id': 'umzug'})).status_code == 200
        listed = (await client.get('/api/projects/umzug/files')).json()
        assert {item['id']: item['folder'] for item in listed['files']} == {'checkliste': a['id'], 'angebot': None}

    _run(app, exercise)


def test_the_file_search_of_a_project_folder_takes_percent_and_underscore_as_letters(app):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        _source(db, 'umzug', 'rabatt', '20% Rabatt.txt')
        _source(db, 'umzug', 'liste', 'Liste_2026.txt')
        _source(db, 'umzug', 'andere', 'Andere 2026.txt')

    async def exercise(client):
        async def found(search):
            listed = await client.get('/api/documents/library', params={'project': 'umzug', 'search': search})
            return [row['id'] for row in listed.json()['files']]

        assert await found('%') == ['rabatt']
        assert await found('_') == ['liste']
        assert await found('e_2') == ['liste']

    _run(app, exercise)


def test_removing_a_file_names_its_folder_for_undo_and_the_last_folder_leaves_no_trace(app):  # noqa: F811
    from types import SimpleNamespace

    from myai.api import project_routes

    with assistant.SessionLocal.begin() as db:
        _source(db, 'umzug', 'mietvertrag', 'Mietvertrag.txt')

    async def exercise(client):
        folder = (await client.post('/api/projects/umzug/folders', json={'name': 'Verträge'})).json()
        await client.put('/api/projects/umzug/files/mietvertrag/folder', json={'folder': folder['id']})
        removed = (await client.delete('/api/projects/umzug/sources/mietvertrag')).json()
        assert removed == {'removed': True, 'kind': 'file', 'reference': 'mietvertrag.txt', 'folder': folder['id']}
        assert (await client.get('/api/projects/umzug/files')).json()['files'] == []
        return folder

    folder = _run(app, exercise)
    with assistant.SessionLocal() as db:
        project = db.get(Project, 'umzug')
        assert shelf.folders(project) == [folder] and _places(project) == {'mietvertrag': None}
    # „Rückgängig“ adds the file anew (new identifier) into the same folder.
    request = SimpleNamespace(owner='alice', app=SimpleNamespace(state=SimpleNamespace(upload_handler=None)))

    def values(handler, owner, reference, pictures=False):
        ref = {
            'type': 'attachment_ref',
            'attachment_id': reference,
            'name': 'Mietvertrag.txt',
            'mime': 'text/plain',
            'size': 10,
            'checksum_sha256': '0' * 64,
        }
        return {'title': 'Mietvertrag.txt', 'content': 'Text', 'truncated': False, 'attachment': ref}

    original = project_routes.sources.file_values
    project_routes.sources.file_values = values
    project_routes.require_privilege, saved = (
        (lambda request, *_, **__: request.owner),
        project_routes.require_privilege,
    )
    try:
        again = project_routes.create_source(
            'umzug',
            project_routes.ProjectSourceWrite(kind='file', reference='a' * 32 + '.txt', folder=folder['id']),
            request,
        )
        gone = project_routes.create_source(
            'umzug',
            project_routes.ProjectSourceWrite(kind='file', reference='b' * 32 + '.txt', folder='fweg123456'),
            request,
        )
    finally:
        project_routes.sources.file_values = original
        project_routes.require_privilege = saved
    with assistant.SessionLocal() as db:
        places = _places(db.get(Project, 'umzug'))
        assert places == {again['id']: folder['id'], 'mietvertrag': None} and gone['id'] not in places

    async def last(client):
        assert (await client.delete(f'/api/projects/umzug/folders/{folder["id"]}')).status_code == 200

    _run(app, last)
    with assistant.SessionLocal() as db:
        project = db.get(Project, 'umzug')
        assert shelf.folders(project) == [] and shelf.folder_of(project, again['id']) is None
        # The deleted folder stays as a mark, so a device that still has it does not bring it back.
        assert shelf.stored(project)['folders'][folder['id']]['gone'] is True


def test_stored_folders_and_pins_are_checked():
    folder = {'fabc12345': {'name': 'A', 'at': 5, 'gone': False}}
    good = {'folders': folder, 'places': {'datei-1': {'folder': 'fabc12345', 'at': 6}}, 'pinned': {}}
    assert shelf.normalize(good) == good
    assert shelf.normalize(None) is None
    assert shelf.normalize({'folders': {}, 'places': {}, 'pinned': {}}) is None
    pins = {'folders': {}, 'places': {}, 'pinned': {'chat-1': {'on': True, 'at': 1}}}
    assert shelf.normalize(pins) == pins
    gone = {'fabc12345': {'name': 'A', 'at': 5, 'gone': True}}
    assert shelf.normalize({'folders': gone, 'places': {'d': {'folder': 'fabc12345', 'at': 2}}, 'pinned': {}})
    for bad in (
        [],
        {'folders': {}, 'places': {}},
        {'folders': folder, 'places': {'datei': {'folder': 'fandere123', 'at': 1}}, 'pinned': {}},
        {'folders': {'x': {'name': 'A', 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': ' A', 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A' * 81, 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A\u200e', 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'a\u0308', 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A', 'at': 1, 'gone': 0}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A', 'at': True, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A', 'at': 0, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A', 'at': 2**53, 'gone': False}}, 'places': {}, 'pinned': {}},
        {'folders': {'fabc12345': {'name': 'A', 'at': 1, 'gone': False, 'farbe': 'rot'}}, 'places': {}, 'pinned': {}},
        {'folders': {}, 'places': {'datei': {'folder': 'fabc12345', 'at': 1}}, 'pinned': {}},
        {'folders': folder, 'places': {'../x': {'folder': 'fabc12345', 'at': 1}}, 'pinned': {}},
        {
            'folders': {
                f'f{n:08d}': {'name': f'O{n}', 'at': 1, 'gone': True} for n in range(shelf.MAX_FOLDER_ENTRIES + 1)
            },
            'places': {},
            'pinned': {},
        },
        {'folders': {}, 'places': {}, 'pinned': {'../chat': {'on': True, 'at': 1}}},
        {'folders': {}, 'places': {}, 'pinned': {'chat': {'on': 'ja', 'at': 1}}},
        {'folders': {}, 'places': {}, 'pinned': ['chat-1']},
    ):
        with pytest.raises(ValueError):
            shelf.normalize(bad)


def test_two_arrangements_join_the_same_whichever_way_and_the_later_change_counts():
    def folder(name, at, gone=False):
        return {'name': name, 'at': at, 'gone': gone}

    pc = {
        'folders': {'fvertrag01': folder('Verträge', 10), 'falt000001': folder('Alt', 30, True)},
        'places': {'mietvertrag': {'folder': 'fvertrag01', 'at': 11}, 'packliste': {'folder': None, 'at': 40}},
        'pinned': {'chat-a': {'on': True, 'at': 12}},
    }
    phone = {
        'folders': {
            'fvertrag01': folder('Mietverträge', 20),
            'falt000001': folder('Alt', 5),
            'fangebot01': folder('Angebote', 21),
        },
        'places': {'packliste': {'folder': 'fangebot01', 'at': 22}, 'angebot': {'folder': 'fangebot01', 'at': 23}},
        'pinned': {'chat-a': {'on': False, 'at': 13}, 'chat-b': {'on': True, 'at': 14}},
    }
    joined = shelf.merge(pc, phone)
    assert joined == shelf.merge(phone, pc), 'the same on both devices'
    assert shelf.merge(joined, pc) == joined == shelf.merge(joined, phone), 'joining again changes nothing'
    assert shelf.merge(None, joined) == joined and shelf.merge(pc, None) == shelf.normalize(pc)
    assert joined['folders'] == {
        'fvertrag01': folder('Mietverträge', 20),  # renamed later
        'falt000001': folder('Alt', 30, True),  # deleted later than the other device last saw it: stays deleted
        'fangebot01': folder('Angebote', 21),  # new on one device: now on both
    }
    assert joined['places'] == {
        'mietvertrag': {'folder': 'fvertrag01', 'at': 11},
        'packliste': {'folder': None, 'at': 40},  # moved to the top later
        'angebot': {'folder': 'fangebot01', 'at': 23},
    }
    assert joined['pinned'] == {'chat-a': {'on': False, 'at': 13}, 'chat-b': {'on': True, 'at': 14}}
    assert shelf.mark(joined) == shelf.mark(shelf.merge(phone, pc)) != shelf.mark(pc)
    # More than the limit after joining: what no longer shows anything goes first, the same on both sides.
    many = {
        'folders': {f'f{n:08d}': folder(f'O{n}', n + 1, True) for n in range(shelf.MAX_FOLDER_ENTRIES)},
        'places': {},
        'pinned': {},
    }
    crowded = shelf.merge(many, phone)
    assert len(crowded['folders']) == shelf.MAX_FOLDER_ENTRIES and crowded == shelf.merge(phone, many)
    assert {'fvertrag01', 'falt000001', 'fangebot01'} <= set(crowded['folders']) and 'f00000000' not in crowded[
        'folders'
    ]


def test_project_files_lie_in_the_documents_folder_of_their_project(app):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        _source(db, 'umzug', 'mietvertrag', 'Mietvertrag.txt')
        _source(db, 'umzug', 'angebot', 'Angebot Köln.txt')
        _source(db, 'bobs', 'bob-datei', 'Geheim.txt')
        db.add(
            Document(
                id='checkliste',
                owner='alice',
                title='Checkliste',
                current_content='Kisten',
                project_id='umzug',
                is_active=True,
            )
        )

    async def exercise(client):
        folder = (await client.get('/api/documents/library', params={'project': 'umzug'})).json()
        assert folder['folders']['projects'] == {'umzug': 3}, 'one document and two files'
        assert folder['folders']['all'] == 1, 'files are no documents: „Alle“ counts the documents'
        assert [row['title'] for row in folder['documents']] == ['Checkliste']
        assert [(row['id'], row['title'], row['href']) for row in folder['files']] == [
            ('angebot', 'Angebot Köln.txt', '/api/upload/angebot.txt'),
            ('mietvertrag', 'Mietvertrag.txt', '/api/upload/mietvertrag.txt'),
        ]
        found = (await client.get('/api/documents/library', params={'project': 'umzug', 'search': 'köln'})).json()
        assert [row['id'] for row in found['files']] == ['angebot']
        assert (await client.get('/api/documents/library')).json()['files'] == [], 'only in the project folder'
        assert (await client.get('/api/documents/library', params={'project': 'bobs'})).json()['files'] == []
        assert (await client.get('/api/documents/library', params={'project': 'umzug', 'offset': 20})).json()[
            'files'
        ] == []

    _run(app, exercise)


def _folders(device, value):
    with device['sessions'].begin() as db:
        db.get(Project, 'umzug').workspace = value


def _held(device):
    with device['sessions']() as db:
        project = db.get(Project, 'umzug')
        return project and (project.name, project.workspace)


FOLDERS = {
    'folders': {'fvertrag01': {'name': 'Verträge', 'at': 1_000, 'gone': False}},
    'places': {'packliste': {'folder': 'fvertrag01', 'at': 1_001}},
    'pinned': {'kisten-chat': {'on': True, 'at': 1_002}},
    'hidden': {'': {'on': False, 'at': 1_003}, 'website': {'on': True, 'at': 1_004}},
}


def test_two_new_devices_carry_the_folders_both_ways(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project_items(desktop)
    _folders(desktop, FOLDERS)
    _exchange(devices, {}, monkeypatch)
    assert _held(phone) == ('Umzug', FOLDERS)
    renamed = copy.deepcopy(FOLDERS)
    renamed['folders']['fvertrag01'] = {'name': 'Mietverträge', 'at': 2_000, 'gone': False}
    renamed['folders']['fangebot01'] = {'name': 'Angebote', 'at': 2_001, 'gone': False}
    _folders(phone, renamed)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(desktop) == ('Umzug', renamed)
    # A folder deleted on one device is gone on the other one too, and stays gone.
    gone = copy.deepcopy(renamed)
    gone['folders']['fvertrag01'] = {'name': 'Mietverträge', 'at': 3_000, 'gone': True}
    _folders(desktop, gone)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(phone) == _held(desktop) == ('Umzug', gone)


def _arrange(device, change):
    with device['sessions'].begin() as db:
        return change(db.get(Project, 'umzug'))


def test_two_devices_arranging_at_the_same_time_keep_both_and_the_project_keeps_syncing(devices, monkeypatch):  # noqa: F811
    """Folders made on both devices before they sync do not stop the project at a conflict (review W1)."""
    phone, desktop = devices
    _project_items(desktop)
    _exchange(devices, {}, monkeypatch)
    present = {'packliste'}
    a = _arrange(desktop, lambda project: shelf.add_folder(project, 'Verträge', items=['packliste'], present=present))
    b = _arrange(phone, lambda project: shelf.add_folder(project, 'Angebote'))
    _arrange(phone, lambda project: shelf.pin(project, 'kisten-chat', True, {'kisten-chat'}))
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    for device in devices:
        held = _arrange(
            device,
            lambda project: (
                shelf.folders(project),
                shelf.folder_of(project, 'packliste'),
                shelf.pinned_chats(project),
            ),
        )
        assert held == (sorted([a, b], key=lambda folder: folder['name']), a['id'], ['kisten-chat']), device['owner']
    assert _held(phone) == _held(desktop)
    # Afterwards the project itself still travels: a new instruction on the desktop reaches the phone.
    with desktop['sessions'].begin() as db:
        db.get(Project, 'umzug').instructions = 'Immer die Kosten nennen.'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    with phone['sessions']() as db:
        assert db.get(Project, 'umzug').instructions == 'Immer die Kosten nennen.'
    # Deleting on one device while the other still has the folder: it does not come back.
    _arrange(desktop, lambda project: shelf.remove_folder(project, a['id'], present))
    _arrange(phone, lambda project: shelf.rename_folder(project, b['id'], 'Angebote 2026'))
    for _ in range(2):
        states = _exchange(devices, {}, monkeypatch, paired=True)
        assert [state['result']['conflicts'] for state in states] == [0, 0]
    for device in devices:
        held = _arrange(device, lambda project: (shelf.folders(project), shelf.folder_of(project, 'packliste')))
        assert held == ([{'id': b['id'], 'name': 'Angebote 2026'}], None), device['owner']


def test_a_project_without_folders_keeps_its_record_and_hash():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        db.add(Project(id='umzug', owner='alice', name='Umzug', created_at=OLD, updated_at=OLD))
        db.commit()
        assert records.WORKSPACE not in records.export_with_blocked(db, 'alice', limit=10)[0][0]['values']
        db.get(Project, 'umzug').workspace = FOLDERS
        db.commit()
        new = records.export_with_blocked(db, 'alice', limit=10)[0]
        assert new[0]['values'][records.WORKSPACE] == FOLDERS
        bare = {**new[0]['values']}
        del bare[records.WORKSPACE]
        old = [{**new[0], 'values': bare}]
        for bad in (
            None,
            {'folders': {}, 'places': {}, 'pinned': {}},
            {'folders': {'f': {'name': '', 'at': 1, 'gone': False}}, 'places': {}, 'pinned': {}},
        ):
            broken = {**new[0], 'values': {**new[0]['values'], records.WORKSPACE: bad}}
            with pytest.raises(ValueError):
                records.normalize(broken)
        assert records.current(db, 'alice', new[0]) == 'same'
        # The folders are joined after the sync, they make no project different (and change no hash).
        assert records.current(db, 'alice', old[0]) == 'same'
        assert digest(old[0]) == digest(new[0])
    engine.dispose()


def test_the_backup_carries_the_folders_through_restore(tmp_path):
    from test_backup_archive import NoFiles

    def database():
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        return engine, sessionmaker(bind=engine)()

    def restored(payload, name):
        engine, target = database()
        folder = tmp_path / name
        folder.mkdir()
        (folder / 'memory.json').write_text('[]')
        (folder / 'user_prefs.json').write_text('{"_users": {}}')
        backup_archive.prepare_restore(payload, 'carol', session=target, data_dir=folder, files_helper=NoFiles).apply()
        project = target.query(Project).one()
        found = (project.owner, project.name, project.workspace)
        target.close()
        engine.dispose()
        return found

    engine, db = database()
    db.add(Project(id='umzug', owner='alice', name='Umzug', workspace=FOLDERS))
    db.commit()
    (tmp_path / 'memory.json').write_text('[]')
    (tmp_path / 'user_prefs.json').write_text('{"_users": {}}')
    archive = backup_archive.collect('alice', session=db, data_dir=tmp_path, files_helper=NoFiles)
    db.close()
    engine.dispose()
    assert archive['version'] == 19 and archive['records']['projects'][0]['workspace'] == FOLDERS
    assert restored(archive, 'neu') == ('carol', 'Umzug', FOLDERS)
    for change in (
        lambda row: row.pop('workspace'),
        lambda row: row.update(
            workspace={
                'folders': {'fvertrag01': {'name': 'A', 'at': 1, 'gone': False}},
                'places': {'x': {'folder': 'fweg123456', 'at': 1}},
                'pinned': {},
            }
        ),
    ):
        broken = copy.deepcopy(archive)
        change(broken['records']['projects'][0])
        with pytest.raises(backup_archive.ArchiveError):
            backup_archive.validate(broken)


def test_a_project_chat_finds_the_documents_filed_in_the_project():
    """O1: besides its sources, a chat of the project searches the documents and notes filed in it."""
    from myai.project_sources import project_context

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        db.add_all(
            [
                Project(id='umzug', owner='alice', name='Umzug'),
                Project(id='steuer', owner='alice', name='Steuer'),
                Document(
                    id='angebot',
                    owner='alice',
                    title='Angebot',
                    project_id='umzug',
                    is_active=True,
                    current_content='Die Umzugsfirma Kranich verlangt 1180 Euro.',
                ),
                Document(
                    id='andere',
                    owner='alice',
                    title='Andere',
                    project_id='steuer',
                    is_active=True,
                    current_content='Die Umzugsfirma Kranich wurde abgesetzt.',
                ),
                Document(
                    id='alt',
                    owner='alice',
                    title='Alt',
                    project_id='umzug',
                    is_active=False,
                    current_content='Umzugsfirma Kranich im Papierkorb.',
                ),
                Document(
                    id='fremd',
                    owner='bob',
                    title='Fremd',
                    project_id='umzug',
                    is_active=True,
                    current_content='Umzugsfirma Kranich von Bob.',
                ),
            ]
        )
        db.commit()
        messages, receipts = project_context(db, db.get(Project, 'umzug'), 'alice', None, 'Was kostet Kranich?', False)
    assert [item['id'] for item in receipts] == ['angebot']
    assert '1180 Euro' in str(messages) and 'abgesetzt' not in str(messages) and 'Bob' not in str(messages)
    engine.dispose()


def test_a_chat_without_memory_is_no_source_for_another_chat_of_the_project(monkeypatch):
    """N1 f: the project's other chats go along as sources, but not one that runs „Nichts über mich mitgeben“."""
    from myai import about_me
    from myai.project_sources import project_context

    page = about_me.empty()
    page['quiet']['ruhig'] = {'on': True, 'at': 5}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {about_me.PREF: page})
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        db.add(Project(id='umzug', owner='alice', name='Umzug'))
        for chat in ('offen', 'ruhig', 'jetzt'):
            db.add(Session(id=chat, owner='alice', name=f'Chat {chat}', model='', endpoint_url='', folder='Umzug'))
            db.add(ChatMessage(id=f'{chat}-1', session_id=chat, role='user', content=f'Kranich im Chat {chat}'))
        db.commit()
        messages, receipts = project_context(
            db, db.get(Project, 'umzug'), 'alice', 'jetzt', 'Was kostet Kranich?', True
        )
    sent = json.dumps(messages, ensure_ascii=False)
    assert 'im Chat offen' in sent and 'im Chat ruhig' not in sent and 'im Chat jetzt' not in sent
    engine.dispose()


def test_chats_of_the_project_can_be_pinned_in_its_bar(app):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        db.add(
            Session(
                id='zweiter', owner='alice', name='Wohnungssuche', model='', endpoint_url='', headers={}, folder='Umzug'
            )
        )

    async def exercise(client):
        pin = lambda chat, pinned=True, **extra: client.put(
            f'/api/projects/umzug/chats/{chat}/pin', json={'pinned': pinned}, **extra
        )
        assert (await pin('zweiter')).json() == {'pinned': ['zweiter']}
        assert (await pin('umzug-chat')).json() == {'pinned': ['zweiter', 'umzug-chat']}
        assert (await pin('zweiter')).json() == {'pinned': ['umzug-chat', 'zweiter']}, 'pinned again goes last'
        listed = {item['name']: item for item in (await client.get('/api/projects')).json()}
        assert listed['Umzug']['pinned'] == ['umzug-chat', 'zweiter']
        # Only chats of this project, only by its owner.
        assert (await pin('loose-chat')).status_code == 404
        assert (await pin('zweiter', headers={'x-user': 'bob'})).status_code == 404
        assert (await pin('zweiter', False)).json() == {'pinned': ['umzug-chat']}
        assert (await pin('umzug-chat', False)).json() == {'pinned': []}

    _run(app, exercise)
    with assistant.SessionLocal() as db:
        assert shelf.pinned_chats(db.get(Project, 'umzug')) == [], 'nothing pinned any more'


def test_an_earlier_version_says_so_in_this_devices_time():
    from datetime import timedelta, timezone

    from myai.project_workspace import earlier_words

    when = datetime(2026, 12, 14, 17, 40, tzinfo=timezone.utc)
    local = when.astimezone()
    assert earlier_words('kasse.csv', when) == {
        'title': 'kasse.csv · Frühere Fassung',
        'line': f'Frühere Fassung vom {local.day}.{local.month}., {local:%H:%M}',
    }
    berlin = timezone(timedelta(hours=1))
    assert earlier_words('a.txt', datetime(2026, 3, 5, 8, 5, tzinfo=berlin).astimezone())['line'].endswith(
        datetime(2026, 3, 5, 8, 5, tzinfo=berlin).astimezone().strftime('%H:%M')
    )
    assert earlier_words('a.txt', None) == {'title': 'a.txt · Frühere Fassung', 'line': 'Frühere Fassung'}


LOOK = {
    'kopf': 'Café am Markt',
    'fuss': 'Markt 1 · 20095 Hamburg',
    'schrift': 'Arial',
    'logo': 'logo-quelle',
    'at': 5_000,
    'logo_at': 5_000,
}


def _with_look(state=None, **look):
    return {**(state or {'folders': {}, 'places': {}, 'pinned': {}}), 'look': {**LOOK, **look}}


def test_the_look_of_word_and_pdf_is_checked_and_joined_by_its_time():
    assert shelf.normalize(_with_look()) == _with_look()
    assert shelf.normalize({'folders': {}, 'places': {}, 'pinned': {}, 'look': None}) is None
    empty = {'kopf': '', 'fuss': '', 'schrift': '', 'logo': ''}
    assert shelf.normalize(_with_look(**empty))['look'] == {**empty, 'at': 5_000, 'logo_at': 5_000}, (
        'an empty look stays as an entry'
    )
    for bad in (
        _with_look(kopf='K' * 121),
        _with_look(fuss='a\nb'),
        _with_look(kopf='a‎b'),
        _with_look(schrift='Comic Sans'),
        _with_look(logo='../x'),
        _with_look(logo=None),
        _with_look(at=0),
        _with_look(logo_at=0),
        {**_with_look(), 'look': {k: v for k, v in LOOK.items() if k != 'at'}},
        {**_with_look(), 'look': {k: v for k, v in LOOK.items() if k != 'logo_at'}},
        {**_with_look(), 'look': {**LOOK, 'farbe': 'rot'}},
    ):
        with pytest.raises(ValueError):
            shelf.normalize(bad)
    pc, phone = _with_look(kopf='PC', at=10, logo_at=10), _with_look(kopf='Handy', at=20, logo='', logo_at=20)
    joined = shelf.merge(pc, phone)
    assert joined == shelf.merge(phone, pc) and joined['look']['kopf'] == 'Handy' and joined['look']['logo'] == ''
    assert shelf.merge(joined, pc) == joined
    same_time = shelf.merge(_with_look(kopf='A', at=7), _with_look(kopf='B', at=7))
    assert same_time == shelf.merge(_with_look(kopf='B', at=7), _with_look(kopf='A', at=7))
    # A device that never set a look takes the other's, and the arrangement around it is joined as before.
    other = {'folders': {}, 'places': {}, 'pinned': {'chat-1': {'on': True, 'at': 3}}}
    assert shelf.merge(other, pc)['look']['kopf'] == 'PC' and shelf.merge(other, pc)['pinned'] == other['pinned']
    assert shelf.mark(pc) != shelf.mark(phone)


def test_a_new_logo_on_one_device_and_a_new_kopfzeile_on_the_other_both_stay():
    # B chose a new logo (its own time), A changed only the Kopfzeile later and still has the old logo with its old time.
    b = _with_look(kopf='Alt', at=10, logo='neues-logo', logo_at=30)
    a = _with_look(kopf='Neu von A', at=20, logo='altes-logo', logo_at=10)
    joined = shelf.merge(a, b)
    assert joined == shelf.merge(b, a) and shelf.merge(joined, a) == joined == shelf.merge(joined, b)
    assert (joined['look']['kopf'], joined['look']['logo']) == ('Neu von A', 'neues-logo')
    assert (joined['look']['at'], joined['look']['logo_at']) == (20, 30) and shelf.look_time(joined['look']) == 30
    # A logo removed later than another device's choice stays removed.
    assert shelf.merge(a, _with_look(logo='', logo_at=40))['look']['logo'] == ''


def test_the_look_travels_between_devices_and_the_later_one_wins(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project_items(desktop)
    _folders(desktop, _with_look(FOLDERS, at=2_000))
    _exchange(devices, {}, monkeypatch)
    assert _held(phone) == ('Umzug', _with_look(FOLDERS, at=2_000))
    _folders(phone, _with_look(FOLDERS, kopf='Neu vom Handy', at=3_000))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(desktop) == _held(phone) == ('Umzug', _with_look(FOLDERS, kopf='Neu vom Handy', at=3_000))


def test_the_backup_carries_the_look_through_restore(tmp_path):
    from test_backup_archive import NoFiles

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(Project(id='umzug', owner='alice', name='Umzug', workspace=_with_look()))
    db.commit()
    (tmp_path / 'memory.json').write_text('[]')
    (tmp_path / 'user_prefs.json').write_text('{"_users": {}}')
    archive = backup_archive.collect('alice', session=db, data_dir=tmp_path, files_helper=NoFiles)
    assert archive['records']['projects'][0]['workspace'] == _with_look()
    broken = copy.deepcopy(archive)
    broken['records']['projects'][0]['workspace']['look']['schrift'] = 'Comic Sans'
    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.validate(broken)
    db.close()
    engine.dispose()


def test_pages_taken_out_of_the_list_come_back_and_join(app):  # noqa: F811
    async def exercise(client):
        async def hide(pages, hidden, owner='alice'):
            return await client.post(
                '/api/projects/umzug/hidden-pages', json={'pages': pages, 'hidden': hidden}, headers={'x-user': owner}
            )

        assert (await hide(['influencer', '', 'myai:files'], True)).json() == {
            'hidden_pages': ['', 'influencer', 'myai:files']
        }
        assert (await hide(['', 'influencer'], False)).json() == {'hidden_pages': ['myai:files']}
        assert (await hide(['myai:settings'], True)).status_code == 422
        assert (await hide([], True)).status_code == 422
        assert (await hide(['website'], True, owner='bob')).status_code == 404
        listed = (await client.get('/api/projects?areas=true', headers={'x-user': 'alice'})).json()
        assert next(item for item in listed if item['id'] == 'umzug')['hidden_pages'] == ['myai:files']

    _run(app, exercise)
    empty = {'folders': {}, 'places': {}, 'pinned': {}}
    mine = {**empty, 'hidden': {'website': {'on': True, 'at': 5}, 'social': {'on': True, 'at': 5}}}
    theirs = {**empty, 'hidden': {'website': {'on': False, 'at': 6}, '': {'on': True, 'at': 2}}}
    joined = shelf.merge(mine, theirs)
    assert joined == shelf.merge(theirs, mine)
    assert joined['hidden'] == {
        '': {'on': True, 'at': 2},
        'social': mine['hidden']['social'],
        'website': theirs['hidden']['website'],
    }
    for wrong in ({'Website': {'on': True, 'at': 1}}, {'website': {'on': 1, 'at': 1}}, {'website': {'on': True}}, []):
        with pytest.raises(ValueError):
            shelf.normalize({**empty, 'hidden': wrong})
