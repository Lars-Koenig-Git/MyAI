"""Tabellen in MyAI ohne jede Erweiterung: die Welt der Kerntests (ein Projekt der Person, die Tabellenwege, keine
Pakete) und was sie dazu brauchen. Nur synthetische Testdaten. Die Tests des Beispiel-Pakets nehmen ``tables``,
``_open``, ``_status``, ``_done`` und ``_board`` ebenfalls von hier."""

import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_assistant_credentials import database  # noqa: F401
from myai import action_log, assistant, context_sources
from myai.api import project_routes
from myai.app.packages import store
from myai.app.packages.routes import router as package_router
from myai.app.table_routes import router as table_router
from myai.base.database import (
    Document,
    DocumentVersion,
    Note,
    PendingExternalAction,
    Project,
    ProjectChatMail,
    ProjectEvent,
    ProjectFileVersion,
    ProjectSource,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools' / 'packages'))
from build_package import build  # noqa: E402

TABLES = '/api/myai/tables'
ALLE_ARTEN = ['above', 'check', 'data', 'header', 'note', 'open', 'skip']


def _welt(tmp_path, monkeypatch, database, angebote=(), geliefert=None):  # noqa: F811
    """Die Welt der Kerntests; ``angebote`` sind die Pakete, die es zu installieren gibt (``geliefert``: Kennung -> Bytes)."""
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
        PendingExternalAction,
    ):
        model.__table__.create(database, checkfirst=True)
    monkeypatch.setattr(core, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(action_log, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(context_sources, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(project_routes, 'SessionLocal', assistant.SessionLocal)
    packages_dir = tmp_path / 'packages'
    packages_dir.mkdir()
    manager = store.PackageStore(packages_dir, 5, angebote, lambda url: (geliefert or {})[url.rsplit('/', 1)[1]]())
    app = FastAPI()
    app.state.packages = manager
    app.state.auth_manager = SimpleNamespace(
        is_admin=lambda owner: owner == 'alice',
        get_username_for_token=lambda token: token,
    )

    @app.middleware('http')
    async def session(request, call_next):
        request.state.current_user = request.cookies.get('odysseus_session') or request.headers.get('x-test-user')
        return await call_next(request)

    app.include_router(package_router)
    app.include_router(table_router)
    app.include_router(project_routes.router)
    app.include_router(action_log.router)

    def as_user(client, owner):
        client.cookies.set('odysseus_session', owner)
        client.headers['x-test-user'] = owner

    with TestClient(app) as client:
        yield SimpleNamespace(
            app=app, client=client, store=manager, use=manager.extensions, as_user=lambda owner: as_user(client, owner)
        )


@pytest.fixture
def world(tmp_path, monkeypatch, database):  # noqa: F811
    """Eine Person („alice“ meldet sich mit ``as_user`` an), ihre Projekte und die Tabellenwege; kein Paket ist da."""
    yield from _welt(tmp_path, monkeypatch, database)


def _anmelden(world, owner='alice'):
    world.as_user(owner)


def _vorhaben(world, name):
    """Ein Projekt der angemeldeten Person (heißt so, weil die Erweiterungen „Vorhaben“ sagen)."""
    return world.client.post('/api/projects', json={'name': name}).json()['id']


def _cmd(world, project_id, command, data, *, follow=True):
    """A command as the page runs it: while it answers with a job (opening, building, understanding a table), follow
    that job to its end and ask again; how long the job takes never decides. ``follow=False``: the first answer."""
    for _ in range(5):
        answer = world.client.post(f'{TABLES}/projects/{project_id}/commands/{command}', json={'input': data})
        if not follow or answer.status_code != 409 or 'preparing' not in answer.json():
            return answer
        _done(world, project_id, answer.json()['preparing']['job'])
    raise AssertionError('Immer wieder ein Vorgang.')


class _Uploads:
    """The parts of the upload handler the tables read; synthetic files in a test folder."""

    def __init__(self, root):
        self.root = root
        self.rows = {}

    def add(self, owner, data, name):
        upload = f'{len(self.rows):032x}.{name.rsplit(".", 1)[1]}'
        (self.root / upload).write_bytes(data)
        self.rows[upload] = {'path': str(self.root / upload), 'owner': owner}
        return upload

    def validate_upload_id(self, upload):
        return upload in self.rows

    def reserve_upload(self, upload, *, owner, allow_admin=False):
        row = self.rows.get(upload)
        return dict(row) if row and row['owner'] == owner else None

    def _inside_upload_dir(self, path):
        return str(path).startswith(str(self.root))


@pytest.fixture
def tables(world, tmp_path, monkeypatch):
    import sqlite3
    from uuid import uuid4

    from myai.base.database import (
        ProjectTable,
        ProjectTableChoice,
        ProjectTableCleared,
        ProjectTableCopy,
        ProjectTableFile,
        ProjectTableReading,
        ProjectTableResult,
        ProjectTableUpdate,
        ProjectTableView,
        ProjectTableViewVersion,
    )
    from myai.tables import store as table_store
    from tools import table_samples

    for model in (ProjectTable, ProjectTableChoice, ProjectTableReading, ProjectTableCleared, ProjectTableUpdate,
                  ProjectTableFile, ProjectTableCopy, ProjectTableView, ProjectTableViewVersion,
                  ProjectTableResult):  # fmt: skip
        model.__table__.create(assistant.SessionLocal().get_bind(), checkfirst=True)
    monkeypatch.setattr(table_store, 'folder', lambda: tmp_path / 'tables')

    def opener(path, *, read_only=False, create=False):
        mode = 'ro' if read_only else 'rwc' if create else 'rw'
        return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True)

    monkeypatch.setattr(table_store, '_opener', lambda: opener)
    monkeypatch.setattr(table_store, '_line', table_store._Line())
    (tmp_path / 'uploads').mkdir()
    uploads = _Uploads(tmp_path / 'uploads')
    world.app.state.upload_handler = uploads
    table_store.withdraw()

    def file(owner, project_id, name, data):
        upload = uploads.add(owner, data, name)
        with assistant.SessionLocal() as db, db.begin():
            db.add(ProjectSource(id=str(uuid4()), project_id=project_id, kind='file', reference=upload, title=name))
        return upload

    yield SimpleNamespace(file=file, samples=table_samples, store=table_store)
    table_store.withdraw()


def _open(world, project_id, upload, sheet=None):
    body = {'upload': upload} | ({} if sheet is None else {'sheet': sheet})
    return world.client.post(f'{TABLES}/projects/{project_id}/tables', json=body)


def _status(world, project, job, **headers):
    return world.client.get(f'{TABLES}/projects/{project}/tables/imports/{job}', headers=headers)


def _until(check, seconds=30, step=0.01):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(step)
    raise AssertionError('Nicht rechtzeitig.')


def _done(world, project, job, seconds=60):
    """The job's last state, once it ended (``seconds`` only stops a job that hangs)."""
    from myai.tables import jobs

    return _until(lambda: (lambda shown: shown if shown['state'] in jobs.FINISHED else None)(
        _status(world, project, job).json()), seconds)  # fmt: skip


def _board(project_id):
    from myai import project_workspace as shelf
    from myai.base.database import Project

    with assistant.SessionLocal() as db:
        entries = shelf.board(db.get(Project, project_id)) or {}
    return [tile for tile, entry in sorted(entries.items(), key=lambda item: item[1]['pos']) if entry['on']]


def _behalten(world, cafe, key, wahl, auftrag='klick-0001', **mehr):
    return _cmd(world, cafe, 'ansicht-behalten', {'tabelle': key, 'schluessel': wahl['schluessel'],
                                                 'auswahl': wahl['auswahl'], 'rechnung': wahl['rechnung'],
                                                 'darstellung': wahl['darstellung'], 'auftrag': auftrag, **mehr})  # fmt: skip


def _cafe(world, tables, **art):
    """Das Café-Projekt der angemeldeten Person mit ``kasse.csv`` als Tabelle: (Projekt, Zugriffsschlüssel)."""
    _anmelden(world, 'alice')
    cafe = _vorhaben(world, 'Café am Markt')
    upload = tables.file('alice', cafe, 'kasse.csv', tables.samples.cafe_csv(**art))
    key = _open(world, cafe, upload).json()['table']['access']
    return cafe, key


IDEEN = """
def stand(daten, _eingabe):
    return {'ok': True}

def register():
    return {
        'contract': 2,
        'area': {'name': 'Ideen', 'icon': 'web/icon.svg'},
        'tiles': [
            {'id': 'website', 'name': 'Website prüfen', 'tool': 'Ist deine Seite gut zu finden?'},
            {'id': 'notiz', 'name': 'Notiz zum Vorhaben', 'multiple': True},
        ],
        'commands': [
            {'id': 'stand', 'name': 'Stand', 'description': 'Zeigt den Stand.', 'input': {'type': 'object'},
             'output': {'type': 'object', 'properties': {'ok': {'type': 'boolean'}}, 'required': ['ok']},
             'run': stand},
        ],
    }
"""


@pytest.fixture
def world_mit_paket(tmp_path, monkeypatch, database):  # noqa: F811
    """Wie ``world``, dazu ein erfundenes Paket „ideen“ (ein Bereich mit zwei Kacheln), das die Person installieren kann."""
    quelle = tmp_path / 'ideen-quelle'
    (quelle / 'web').mkdir(parents=True)
    (quelle / 'package.json').write_text(
        json.dumps({'id': 'ideen', 'name': 'Ideen', 'version': 1, 'min_app': 1, 'max_app': 999999}), encoding='utf-8'
    )
    (quelle / 'entry.py').write_text(IDEEN, encoding='utf-8')
    (quelle / 'web' / 'icon.svg').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"/>', encoding='utf-8'
    )
    signer = Ed25519PrivateKey.generate()
    angebote = (store.Offer('ideen', 'Ideen', 'https://example.invalid/ideen', signer.public_key().public_bytes_raw()),)
    yield from _welt(tmp_path, monkeypatch, database, angebote, {'ideen': lambda: build(quelle, signer)})


def _paket_installieren(world, paket, owner='alice'):
    world.store.change(paket, 'install')
    world.use.grant(owner, paket, 1, True)
