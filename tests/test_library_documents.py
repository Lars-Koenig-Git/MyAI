"""Ablage Teil E: Dokumente als Lesekopie im MyAI-Ordner. Nur erfundene Dokumente, Ordner unter tmp_path."""

from datetime import datetime
import os
import threading

import pytest

import test_assistant_credentials  # noqa: F401 - synthetic MyAI environment, before any myai import
from myai.base.database import Base, Document, DocumentVersion, Project
from myai.library import documents, move, store, uploads
from test_library_store import OWNER, ablage, choose, files_below  # noqa: F401


@pytest.fixture
def docs(ablage):  # noqa: F811
    handler, sessions, home, _ = ablage
    engine = sessions.kw['bind']
    for model in (Document, DocumentVersion):
        Base.metadata.tables[model.__tablename__].create(engine, checkfirst=True)
    documents.connect(handler)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    choose(handler, folder)
    yield sessions, folder


def write(sessions, ident='d1', **values):
    with sessions.begin() as db:
        doc = db.get(Document, ident)
        if doc is None:
            doc = Document(id=ident, owner=OWNER, title='Brief an Vermieter', language='markdown', current_content='')
            db.add(doc)
        for key, value in values.items():
            setattr(doc, key, value)
    store.wait()


def read(folder, relative):
    return (folder / relative).read_text(encoding='utf-8')


def test_a_saved_document_lies_as_a_clean_page_and_follows_every_save(docs):
    sessions, folder = docs
    write(sessions, current_content='# Kündigung\n\nSehr geehrte Frau **Berg**,<script>alert(1)</script>\n\n'
          '<a href="javascript:alert(1)" onclick="x()">hier</a> ![Bild](/api/upload/nichtda.png)')  # fmt: skip
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']
    page = read(folder, 'Dokumente/Brief an Vermieter.html')
    assert '<title>Brief an Vermieter</title>' in page and '<h1>Kündigung</h1>' in page
    assert '<strong>Berg</strong>' in page
    assert 'script' not in page.split('</style>')[1] and 'javascript:' not in page and 'onclick' not in page
    assert '/api/upload/' not in page  # nichts lädt von außerhalb der Datei
    write(sessions, current_content='# Kündigung\n\nNeuer Text.')
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']
    assert 'Neuer Text.' in read(folder, 'Dokumente/Brief an Vermieter.html')
    assert store.entry(documents.KIND, 'd1')['state'] == store.DA


def test_renaming_and_filing_in_a_project_take_the_copy_along(docs):
    sessions, folder = docs
    write(sessions, current_content='Text')
    write(sessions, title='Brief neu')
    assert files_below(folder) == ['Dokumente/Brief neu.html']
    with sessions.begin() as db:
        db.add(Project(id='p1', owner=OWNER, name='Café/Bar'))
    write(sessions, project_id='p1')
    assert files_below(folder) == ['Projekte/Café Bar/Brief neu.html']


def test_renaming_a_project_takes_its_documents_along_at_once(docs):
    sessions, folder = docs
    with sessions.begin() as db:
        db.add(Project(id='p1', owner=OWNER, name='Café'))
    write(sessions, project_id='p1')
    assert files_below(folder) == ['Projekte/Café/Brief an Vermieter.html']
    with sessions.begin() as db:
        db.query(Project).filter_by(name='Café').update({'name': 'Bar: neu'})
    uploads.follow_project(OWNER, 'Café', 'Bar: neu')
    store.wait()
    assert files_below(folder) == ['Projekte/Bar neu/Brief an Vermieter.html']
    assert sorted(path.name for path in (folder / 'Projekte').iterdir()) == ['Bar neu']  # no empty old folder
    write(sessions, project_id=None, title='Brief')
    assert files_below(folder) == ['Dokumente/Brief.html'] and not (folder / 'Projekte').exists()


def test_two_documents_named_alike_keep_their_own_numbers(docs):
    sessions, folder = docs
    write(sessions, 'd1', current_content='eins')
    write(sessions, 'd2', current_content='zwei')
    write(sessions, 'd2', current_content='zwei, geändert')
    assert files_below(folder) == ['Dokumente/Brief an Vermieter (2).html', 'Dokumente/Brief an Vermieter.html']
    assert 'zwei, geändert' in read(folder, 'Dokumente/Brief an Vermieter (2).html')


def test_a_copy_changed_outside_is_put_aside_never_written_over(docs):
    sessions, folder = docs
    write(sessions, current_content='Original')
    copy = folder / 'Dokumente' / 'Brief an Vermieter.html'
    copy.write_text('<p>Von Hand geändert</p>', encoding='utf-8')
    assert documents.outside('d1') is None  # eine Seite wird nicht zurückgelesen
    write(sessions, current_content='Weiter in MyAI')
    when = datetime.fromtimestamp((folder / 'Dokumente').stat().st_mtime)
    aside = f'Dokumente/Brief an Vermieter (geändert am {when.day}.{when.month}.).html'
    assert files_below(folder) == [aside, 'Dokumente/Brief an Vermieter.html']
    assert read(folder, aside) == '<p>Von Hand geändert</p>'
    assert 'Weiter in MyAI' in read(folder, 'Dokumente/Brief an Vermieter.html')


def test_a_code_copy_changed_outside_is_offered_and_taken_without_a_copy_aside(docs):
    sessions, folder = docs
    write(sessions, title='Auswertung', language='python', current_content='print(1)\n')
    copy = folder / 'Dokumente' / 'Auswertung.py'
    assert copy.read_bytes() == b'print(1)\n'
    copy.write_bytes(b'print(2)\r\n')
    os.utime(copy, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns + 5_000_000))
    found = documents.outside('d1')
    assert found['text'] == 'print(2)\r\n' and documents.outside_changed(['d1', 'd2']) == {'d1'}
    write(sessions, current_content=found['text'])  # „Übernehmen“: die Fassung von außen gilt
    assert files_below(folder) == ['Dokumente/Auswertung.py'] and copy.read_bytes() == b'print(2)\r\n'
    assert documents.outside('d1') is None and store.entry(documents.KIND, 'd1')['sha256'] == found['sha256']


def test_javascript_lies_as_text_so_a_double_click_on_windows_runs_nothing(docs):
    sessions, folder = docs
    write(sessions, title='app.js', language='javascript', current_content='alert(1)\n')
    assert files_below(folder) == ['Dokumente/app.js.txt']
    copy = folder / 'Dokumente' / 'app.js.txt'
    copy.write_bytes(b'alert(2)\n')
    os.utime(copy, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns + 5_000_000))
    assert documents.outside('d1')['text'] == 'alert(2)\n'  # still code: „Übernehmen“ is offered


def test_data_is_only_the_source_of_a_picture(docs):
    sessions, folder = docs
    picture = 'data:image/png;base64,iVBORw0KGgo='
    write(sessions, language='html', current_content=(
        '<a href="data:text/html,<script>alert(1)</script>">eins</a> <a href=" DATA:text/html;base64,PHNjcmlwdD4=">zwei</a>'
        f'<img src="{picture}" alt="Bild"><img src="data:text/html;base64,PHNjcmlwdD4=" alt="kein Bild">'
        '<a href="https://example.org/">drei</a>'))  # fmt: skip
    page = read(folder, 'Dokumente/Brief an Vermieter.html').split('</style>')[1]
    assert page.lower().count('data:') == 1 and f'<img src="{picture}" alt="Bild">' in page
    assert '<a rel="noopener noreferrer">eins</a>' in page and '<a rel="noopener noreferrer">zwei</a>' in page
    assert 'href="https://example.org/"' in page


def test_a_copy_that_is_what_the_document_holds_now_is_no_outside_change(docs, monkeypatch):
    sessions, folder = docs
    write(sessions, title='Auswertung', language='python', current_content='print(1)\n')
    copy = folder / 'Dokumente' / 'Auswertung.py'
    monkeypatch.setattr(store, 'later', lambda *args: None)  # the save is still on its way to the folder
    write(sessions, current_content='print(2)\n')
    copy.write_bytes(b'print(2)\n')  # the new copy lies there, not yet noted
    assert documents.outside('d1') is None
    copy.write_bytes(b'print(3)\n')
    os.utime(copy, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns + 5_000_000))  # tmpfs: a coarse clock
    assert documents.outside('d1')['text'] == 'print(3)\n'


def test_papierkorb_takes_the_copy_out_and_back_and_deleting_for_good_removes_it(docs):
    sessions, folder = docs
    write(sessions, current_content='Text')
    write(sessions, is_active=False)
    assert files_below(folder) == []
    write(sessions, is_active=True)
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']
    with sessions.begin() as db:
        db.delete(db.get(Document, 'd1'))
    store.wait()
    assert files_below(folder) == [] and store.entry(documents.KIND, 'd1') is None


def test_a_bulk_update_by_id_is_followed_too(docs):
    sessions, folder = docs
    write(sessions, current_content='alt')
    with sessions.begin() as db:
        db.query(Document).filter(Document.id == 'd1').update({Document.current_content: 'neu per Sammelbefehl'})
    store.wait()
    assert 'neu per Sammelbefehl' in read(folder, 'Dokumente/Brief an Vermieter.html')


def test_a_copy_deleted_outside_is_written_again_at_the_next_save(docs):
    sessions, folder = docs
    write(sessions, current_content='Text')
    (folder / 'Dokumente' / 'Brief an Vermieter.html').unlink()
    write(sessions, current_content='Text 2')
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']


def test_only_in_myai_and_other_accounts_keep_no_copy(ablage):  # noqa: F811
    handler, sessions, home, _ = ablage
    engine = sessions.kw['bind']
    for model in (Document, DocumentVersion):
        Base.metadata.tables[model.__tablename__].create(engine, checkfirst=True)
    documents.connect(handler)
    write(sessions, current_content='Text')  # noch kein Ort gewählt: „Nur in MyAI“
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    assert not folder.exists() and store.entry(documents.KIND, 'd1') is None
    choose(handler, folder)  # der Umzug legt auch die Dokumente ab
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']
    write(sessions, 'fremd', owner='bert', current_content='Nicht meins')
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html']


def test_a_document_saved_during_the_move_follows_to_the_new_place(ablage, monkeypatch):  # noqa: F811
    handler, sessions, home, _ = ablage
    engine = sessions.kw['bind']
    for model in (Document, DocumentVersion):
        Base.metadata.tables[model.__tablename__].create(engine, checkfirst=True)
    documents.connect(handler)
    write(sessions, current_content='Erster Text')  # „Nur in MyAI“
    held, taking = threading.Event(), move._take

    def slow(*args):
        held.wait(10)
        return taking(*args)

    monkeypatch.setattr(move, '_take', slow)
    folder = home.resolve() / 'Dokumente' / 'MyAI'
    job = move.start(handler, folder=str(folder))
    assert move.running()
    with sessions.begin() as db:  # gespeichert, während der Umzug läuft
        db.add(Document(id='d2', owner=OWNER, title='Einkaufsliste', language='markdown', current_content='Milch'))
    held.set()
    job.thread.join(10)
    store.wait()
    assert files_below(folder) == ['Dokumente/Brief an Vermieter.html', 'Dokumente/Einkaufsliste.html']


def test_the_list_says_in_folder_and_changed_outside_and_takes_it_with_undo(docs, monkeypatch):
    import asyncio

    import httpx
    from fastapi import FastAPI, Request

    from myai.api import document_routes
    from myai.base.database import ChatMessage, DocumentProposal, ProjectSource
    from myai.library import show

    sessions, folder = docs
    engine = sessions.kw['bind']
    for model in (DocumentProposal, ChatMessage, ProjectSource):
        Base.metadata.tables[model.__tablename__].create(engine, checkfirst=True)
    monkeypatch.setattr(document_routes, 'SessionLocal', sessions)
    shown = []
    monkeypatch.setattr(show, 'show', lambda path=None: shown.append(path) or True)
    write(sessions, title='Auswertung', language='python', current_content='print(1)\n', version_count=1)
    with sessions.begin() as db:
        db.add(DocumentVersion(id='v1', document_id='d1', version_number=1, content='print(1)\n', source='user'))
    store.wait()

    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {'can_use_documents': True}

    app.state.auth_manager = Auth()

    @app.middleware('http')
    async def identity(request: Request, call_next):
        request.state.current_user = OWNER
        request.state.api_token = False
        return await call_next(request)

    app.include_router(document_routes.setup_document_routes(None))
    copy = folder / 'Dokumente' / 'Auswertung.py'

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            listed = (await client.get('/api/documents/library')).json()['documents'][0]
            assert listed['in_folder'] is True and listed['changed_outside'] is False
            assert (await client.post('/api/document/d1/show')).json() == {'ok': True}
            assert shown == [str(copy)]

            copy.write_bytes(b'print(2)\n')
            os.utime(copy, ns=(copy.stat().st_atime_ns, copy.stat().st_mtime_ns + 5_000_000))
            doc = (await client.get('/api/document/d1')).json()
            assert doc['changed_outside'] is True
            taken = await client.post('/api/document/d1/outside', json={'expected_revision': doc['revision']})
            assert taken.status_code == 200, taken.text
            taken = taken.json()
            assert taken['current_content'] == 'print(2)\n' and taken['undo_version'] == 1
            store.wait()
            assert (await client.get('/api/document/d1')).json()['changed_outside'] is False
            again = await client.post('/api/document/d1/outside', json={'expected_revision': taken['revision']})
            assert again.status_code == 409

            undo = await client.post('/api/document/d1/restore/1', json={'expected_revision': taken['revision']})
            assert undo.status_code == 200 and undo.json()['current_content'] == 'print(1)\n'
            store.wait()
            assert copy.read_bytes() == b'print(1)\n' and files_below(folder) == ['Dokumente/Auswertung.py']

    asyncio.run(exercise())


def test_the_local_app_lets_the_two_document_routes_through(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.app.boundary import DemoBoundary

    app = FastAPI()

    @app.api_route('/{rest:path}', methods=['GET', 'POST'])
    def reached(rest: str):
        return {'reached': rest}

    app.add_middleware(DemoBoundary)
    monkeypatch.setenv('APP_PORT', '8765')
    some_id = '0b5c3d2e-1f4a-4b6c-8d7e-9f0a1b2c3d4e'
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        for name in ('show', 'outside'):
            assert client.post(f'/api/document/{some_id}/{name}').status_code == 200, name
            assert client.get(f'/api/document/{some_id}/{name}').status_code == 503, name
