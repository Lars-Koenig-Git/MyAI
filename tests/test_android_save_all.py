"""Ablage F: „Alle Dateien speichern“ am Handy. The app takes the list once, then each file once, and files them
under Documents/MyAI with the folders of the PC. Synthetic files only, the data under tmp_path."""

from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_assistant_credentials  # noqa: F401 - synthetic MyAI environment, before any myai import
from myai import android_downloads
from myai.base.database import Base, Document, DocumentVersion
from myai.library import documents
from test_library_store import KASSE, OWNER, ablage, in_project, upload  # noqa: F401


@pytest.fixture
def phone(ablage, monkeypatch):  # noqa: F811
    handler, sessions, home, _ = ablage
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setattr(android_downloads, '_series', {})
    monkeypatch.setattr(android_downloads, 'require_user', lambda request: request.headers.get('x-test-user') or None)
    engine = sessions.kw['bind']
    for model in (Document, DocumentVersion):
        Base.metadata.tables[model.__tablename__].create(engine, checkfirst=True)
    documents.connect(handler)
    app = FastAPI()
    app.include_router(android_downloads.router)
    return handler, sessions, TestClient(app)


def start(client, user=OWNER):
    return client.post('/api/myai/assistant/downloads/all', headers={'X-Test-User': user})


def test_all_files_go_with_the_folders_of_the_pc_each_once(phone):
    handler, sessions, client = phone
    in_project(sessions, upload(handler), 'Café')
    in_project(sessions, upload(handler, b'andere Kasse\n'), 'Café')  # same name in the same folder
    in_project(sessions, upload(handler, b'<script>alert(1)</script>', 'seite.html'), 'Café', title='seite.html')
    # A page its project title names otherwise: its stored name says it is a page.
    in_project(sessions, upload(handler, b'<script>alert(2)</script>', 'preise.html'), 'Café', title='preise.csv')
    with sessions.begin() as db:
        db.add(Document(id='d1', owner=OWNER, title='Brief', language='markdown', current_content='# Hallo'))
        db.add(Document(id='d2', owner='bert', title='Fremd', language='markdown', current_content='Nicht meins'))

    started = start(client)
    assert started.status_code == 200 and started.json()['count'] == 3
    assert started.json()['left_out'] == ['preise.csv', 'seite.html'] and started.json()['left_out_count'] == 2
    key = started.json()['id']
    listed = client.get(f'/api/myai/assistant/downloads/all/{key}', headers={'X-Test-User': OWNER})
    files = listed.json()['files']
    assert [('/'.join(item['folder']), item['name']) for item in files] == [
        ('Dokumente', 'Brief.html'),  # a document's cleaned copy
        ('Projekte/Café', 'kasse.csv'),
        ('Projekte/Café', 'kasse (2).csv'),
    ]  # the attachment „seite.html“ stays in MyAI: a page as it came is never handed out
    assert client.get(f'/api/myai/assistant/downloads/all/{key}', headers={'X-Test-User': OWNER}).status_code == 404

    got = {}
    for number, item in enumerate(files):
        taken = client.get(f'/api/myai/assistant/downloads/all/{key}/{number}', headers={'X-Test-User': OWNER})
        assert taken.status_code == 200
        assert taken.headers['content-disposition'] == "attachment; filename*=UTF-8''" + quote(item['name'], safe='')
        got[item['name']] = taken.content
        again = client.get(f'/api/myai/assistant/downloads/all/{key}/{number}', headers={'X-Test-User': OWNER})
        assert again.status_code == 404
    assert sorted([got['kasse.csv'], got['kasse (2).csv']]) == sorted([KASSE, b'andere Kasse\n'])
    assert b'<h1>Hallo</h1>' in got['Brief.html'] and b'<script' not in got['Brief.html']


def test_only_the_person_who_manages_the_phone_and_only_on_the_phone(phone, monkeypatch):
    handler, sessions, client = phone
    in_project(sessions, upload(handler), 'Café')
    assert start(client, 'bert').status_code == 403
    assert client.post('/api/myai/assistant/downloads/all').status_code == 401
    key = start(client).json()['id']
    assert client.get(f'/api/myai/assistant/downloads/all/{key}', headers={'X-Test-User': 'bert'}).status_code == 404
    assert client.get(f'/api/myai/assistant/downloads/all/{key}/0', headers={'X-Test-User': 'bert'}).status_code == 404
    newer = start(client).json()['id']  # a new tap starts again: the older series is gone
    assert client.get(f'/api/myai/assistant/downloads/all/{key}', headers={'X-Test-User': OWNER}).status_code == 404
    assert client.get(f'/api/myai/assistant/downloads/all/{newer}', headers={'X-Test-User': OWNER}).status_code == 200
    monkeypatch.setenv('MYAI_RUNTIME', 'desktop')
    assert start(client).status_code == 404


def test_the_local_app_lets_the_series_through(monkeypatch):
    from myai.app.boundary import DemoBoundary

    app = FastAPI()

    @app.api_route('/{rest:path}', methods=['GET', 'POST'])
    def reached(rest: str):
        return {'reached': rest}

    app.add_middleware(DemoBoundary)
    monkeypatch.setenv('APP_PORT', '8765')
    some = 'A' * 43
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        assert client.post('/api/myai/assistant/downloads/all').status_code == 200
        assert client.get(f'/api/myai/assistant/downloads/all/{some}').status_code == 200
        assert client.get(f'/api/myai/assistant/downloads/all/{some}/3').status_code == 200
