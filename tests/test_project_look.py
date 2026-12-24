"""„Aussehen von Word und PDF“ eines Projekts (myai.project_look): speichern, lesen, Logo als Projektdatei, Rückgängig,
Trennung zwischen Projekten und Besitzern, Kopie. Nur erfundene Daten."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

from io import BytesIO  # noqa: E402
import shutil  # noqa: E402

import pytest  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai import assistant, document_images, project_look, project_sources as sources, project_workspace as shelf  # noqa: E402
from myai.api import project_routes  # noqa: E402
from myai.base.database import Base, Project, ProjectSource  # noqa: E402
from myai.engine.upload_handler import UploadHandler  # noqa: E402
from test_assistant_credentials import database  # noqa: E402,F401

OWNER = 'alice'


@pytest.fixture(scope='module')
def schema(tmp_path_factory):
    path = tmp_path_factory.mktemp('schema') / 'schema.db'
    engine = create_engine('sqlite:///' + str(path))
    Base.metadata.create_all(engine)
    engine.dispose()
    return path


@pytest.fixture
def world(monkeypatch, tmp_path, schema):
    shutil.copy(schema, tmp_path / 'look.db')
    engine = create_engine('sqlite:///' + str(tmp_path / 'look.db'))
    sessions = sessionmaker(bind=engine)
    for module in (core_database, assistant, project_routes):
        monkeypatch.setattr(module, 'SessionLocal', sessions, raising=False)
    monkeypatch.setattr(document_images, 'require_privilege', lambda request, *_a, **_k: request.state.current_user)
    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {'can_use_documents': True}

    app.state.auth_manager = Auth()
    handler = UploadHandler(str(tmp_path), str(tmp_path / 'uploads'))
    handler.file_detector = None
    handler.upload_rate_limit = 1000
    app.state.upload_handler = handler

    @app.middleware('http')
    async def identity(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user', OWNER)
        request.state.api_token = False
        return await call_next(request)

    app.include_router(project_routes.router)
    app.include_router(document_images.router)
    with sessions.begin() as db:
        db.add_all(
            [Project(id='cafe', owner=OWNER, name='Café am Markt'), Project(id='garten', owner=OWNER, name='Garten')]
        )
    yield Shop(TestClient(app), sessions, handler)
    engine.dispose()


def _png(color=(200, 10, 10), size=(24, 16), kind='PNG'):
    from PIL import Image

    made = BytesIO()
    Image.new('RGB', size, color).save(made, kind)
    return made.getvalue()


class Shop:
    def __init__(self, client, sessions, handler):
        self.client, self.sessions, self.handler = client, sessions, handler

    def logo(self, data=None, name='logo.png', user=OWNER, mime='image/png'):
        stored = self.client.post(
            '/api/myai/documents/images', files={'file': (name, data or _png(), mime)}, headers={'x-user': user}
        )
        assert stored.status_code == 200, stored.text
        return stored.json()['id']

    def raw(self, data, name, user=OWNER):
        return self.handler.save_upload(UploadFile(BytesIO(data), filename=name), '127.0.0.1', owner=user)['id']

    def read(self, project='cafe', user=OWNER):
        return self.client.get(f'/api/projects/{project}/look', headers={'x-user': user})

    def save(self, project='cafe', user=OWNER, **values):
        body = {'kopf': '', 'fuss': '', 'schrift': '', 'upload': None, 'expected': 0, **values}
        return self.client.put(f'/api/projects/{project}/look', json=body, headers={'x-user': user})

    def files(self, project='cafe'):
        return self.client.get(f'/api/projects/{project}/files').json()['files']


def test_nothing_is_saved_at_first_and_the_form_values_are_kept_as_typed(world):
    first = world.read().json()
    assert first == {'kopf': '', 'fuss': '', 'schrift': '', 'logo': None, 'at': 0}
    saved = world.save(kopf='  Café   am Markt ', fuss='Markt 1 · Hamburg', schrift='Arial')
    assert saved.status_code == 200, saved.text
    now = saved.json()
    assert (now['kopf'], now['fuss'], now['schrift'], now['logo']) == (
        'Café am Markt',
        'Markt 1 · Hamburg',
        'Arial',
        None,
    )
    assert now['at'] > 0 and world.read().json() == now
    with world.sessions() as db:
        assert shelf.look(db.get(Project, 'cafe'))['kopf'] == 'Café am Markt'


def test_too_long_unprintable_or_unknown_values_are_refused(world):
    for values in (
        {'kopf': 'K' * 121},
        {'fuss': 'a‎b'},
        {'kopf': 'a b'},
        {'schrift': 'Comic Sans'},
    ):
        assert world.save(**values).status_code == 422, values
    assert world.save(kopf='K' * 120, schrift='Times New Roman').status_code == 200
    assert world.read().json()['kopf'] == 'K' * 120


def test_the_logo_is_a_project_file_checked_by_its_bytes(world):
    upload = world.logo()
    saved = world.save(upload=upload)
    assert saved.status_code == 200, saved.text
    logo = saved.json()['logo']
    assert logo['upload'] == upload and logo['name'] == 'logo.png' and logo['mime'] == 'image/png'
    assert [(item['title'], item['upload']) for item in world.files()] == [('logo.png', upload)]
    # Nothing is made twice: the same file again is the same logo.
    again = world.save(upload=upload, expected=saved.json()['at'])
    assert again.json()['logo']['id'] == logo['id'] and len(world.files()) == 1
    # Wrong kind, too big, not a picture, a stranger's file: nothing is saved.
    for refused, upload_id, status in (
        ('GIF', world.logo(_png(kind='GIF'), 'a.gif', mime='image/gif'), 415),
        ('Text', world.raw(b'Das ist kein Bild.', 'logo.png'), 415),
        ('zu groß', world.raw(_png(size=(1400, 1400)) + b'\0' * (1024 * 1024), 'gross.png'), 413),
        ('fremd', world.logo(user='bob'), 404),
    ):
        answer = world.save(upload=upload_id, expected=again.json()['at'])
        assert answer.status_code == status, (refused, answer.text)
    assert world.read().json()['logo']['id'] == logo['id'] and len(world.files()) == 1


def test_a_replaced_or_removed_logo_always_stays_under_files(world):
    old = world.logo()
    first = world.save(kopf='Café', upload=old).json()
    new = world.logo(_png((10, 10, 200)), 'neu.png')
    second = world.save(kopf='Café', upload=new, expected=first['at'])
    assert second.status_code == 200 and {item['upload'] for item in world.files()} == {old, new}
    # „Rückgängig“: the earlier values saved again; nothing is made twice.
    undone = world.save(kopf='Café', upload=old, expected=second.json()['at'])
    assert undone.status_code == 200 and undone.json()['logo']['upload'] == old
    assert {item['upload'] for item in world.files()} == {old, new}
    # Removing the logo leaves its file too; choosing it again is the same file.
    removed = world.save(kopf='Café', upload=None, expected=undone.json()['at'])
    assert removed.json()['logo'] is None and len(world.files()) == 2
    back = world.save(kopf='Café', upload=old, expected=removed.json()['at'])
    assert back.status_code == 200 and back.json()['logo']['upload'] == old and len(world.files()) == 2
    # A change made since is not undone: the form names the time it was opened with.
    stale = world.save(kopf='Anders', expected=undone.json()['at'])
    assert stale.status_code == 409 and world.read().json()['kopf'] == 'Café'


def test_a_file_the_person_put_under_files_stays_when_it_was_the_logo(world):
    # The same bytes have the same upload id: the logo is the person's own file, and taking it away as a logo keeps it.
    own = world.logo()
    values = project_look.check_logo(world.handler, OWNER, own)
    with world.sessions.begin() as db:
        project = db.get(Project, 'cafe')
        added = sources.add_source(db, project, 'file', own, values).id
    first = world.save(upload=own).json()
    assert first['logo']['id'] == added and len(world.files()) == 1
    replaced = world.save(upload=world.logo(_png((1, 2, 3)), 'neu.png'), expected=first['at']).json()
    assert own in {item['upload'] for item in world.files()}
    removed = world.save(upload=None, expected=replaced['at']).json()
    assert removed['logo'] is None and len(world.files()) == 2 and own in {item['upload'] for item in world.files()}


def test_a_logo_taken_out_under_files_is_simply_no_logo_any_more(world):
    saved = world.save(upload=world.logo(), kopf='Café').json()
    source = saved['logo']['id']
    assert world.client.delete(f'/api/projects/cafe/sources/{source}').status_code == 200
    shown = world.read().json()
    assert shown['logo'] is None and shown['kopf'] == 'Café'
    assert world.save(kopf='Café 2', expected=shown['at']).status_code == 200


def test_every_project_has_its_own_look_and_a_stranger_has_none(world):
    cafe = world.save('cafe', kopf='Café', upload=world.logo()).json()
    garten = world.save('garten', kopf='Garten', fuss='Beete 1').json()
    assert world.read('cafe').json() == cafe and world.read('garten').json() == garten
    assert garten['logo'] is None and [item['title'] for item in world.files('garten')] == []
    for call in (world.read('cafe', 'bob'), world.save('cafe', 'bob', kopf='Fremd', expected=cafe['at'])):
        assert call.status_code == 404
    assert world.read('cafe').json() == cafe
    # Another person's file cannot become the logo of mine.
    other = world.logo(user='bob')
    assert world.save('garten', upload=other, expected=garten['at']).status_code == 404
    with world.sessions() as db:
        assert db.query(ProjectSource).filter_by(project_id='garten').count() == 0
