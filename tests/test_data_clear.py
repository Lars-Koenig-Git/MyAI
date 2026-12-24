"""Bereich leeren (B2): memories go completely, only the person's, without undo copies."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant
from test_assistant_credentials import database  # noqa: E402, F401

import json  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai import action_log, data_clear  # noqa: E402
from myai.engine.memory import MemoryManager  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "app.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    monkeypatch.setattr(action_log, 'SessionLocal', sessions)
    manager = MemoryManager(str(tmp_path))
    manager.save(
        [
            {'id': 'a1', 'owner': 'alice', 'text': 'Alice mag Tee'},
            {'id': 'a2', 'owner': 'alice', 'text': 'Alice wohnt in Bremen'},
            {'id': 'b1', 'owner': 'bob', 'text': 'Bob mag Kaffee'},
        ]
    )
    monkeypatch.setattr('myai.engine.ai_interaction._memory_manager', manager)
    yield manager
    engine.dispose()


def test_clearing_memories_removes_only_the_persons_and_their_undo_copies(store):
    action_log.logged('alice', action_log.MEMORY, 'delete', 'Erinnerung gelöscht', before={'text': 'Alice geheim'})
    action_log.logged('bob', action_log.MEMORY, 'delete', 'Erinnerung gelöscht', before={'text': 'Bob geheim'})
    assert data_clear.clear_memories('alice') == 2
    assert [entry['owner'] for entry in store.load_all()] == ['bob']
    with action_log.SessionLocal() as db:
        from myai.base.database import PendingExternalAction

        payloads = {row.owner: row.payload for row in db.query(PendingExternalAction)}
    assert 'Alice geheim' not in payloads['alice'] and 'Bob geheim' in payloads['bob']
    assert data_clear.clear_memories('alice') == 0


def test_the_route_needs_the_typed_confirmation(store, monkeypatch):
    patch_assistant(monkeypatch, '_owner', lambda request: 'alice')
    with pytest.raises(HTTPException) as refused:
        data_clear.clear_memories_route(data_clear.ClearInput(confirm='ja'), None)
    assert refused.value.status_code == 422 and len(store.load_all()) == 3
    assert data_clear.clear_memories_route(data_clear.ClearInput(confirm='LEEREN'), None) == {'removed': 2}
    assert json.dumps(store.load_all()).count('alice') == 0


def test_an_undo_waiting_during_the_clear_brings_nothing_back(store):
    from myai.base.database import PendingExternalAction

    entry, _ = action_log.logged(
        'alice', action_log.MEMORY, 'delete', 'Erinnerung gelöscht', before={'id': 'z', 'owner': 'alice', 'text': 'Alt'}
    )
    generation = action_log.memory_cleared.get('alice', 0)
    data_clear.clear_memories('alice')
    assert action_log.memory_cleared['alice'] == generation + 1
    with pytest.raises(HTTPException) as refused:
        action_log._replace_memory('alice', None, {'id': 'z', 'owner': 'alice', 'text': 'Alt'}, generation=generation)
    assert refused.value.status_code == 409 and [entry['id'] for entry in store.load_all()] == ['b1']
    with action_log.SessionLocal() as db:
        row = db.get(PendingExternalAction, entry)
        assert 'Alt' not in row.payload and row.status == 'expired'
    # Other areas keep their undo data.
    other, _ = action_log.logged('alice', action_log.TODO, 'add', 'Aufgabe angelegt', after={'title': 'Bleibt'})
    data_clear.clear_memories('alice')
    with action_log.SessionLocal() as db:
        assert 'Bleibt' in db.get(PendingExternalAction, other).payload


def test_clearing_signatures_removes_only_the_persons_saved_signatures(store, monkeypatch):
    from myai.base.database import Signature

    with core_database.SessionLocal.begin() as db:
        for number, owner in enumerate(('alice', 'alice', 'bob')):
            db.add(Signature(id=f'{number:032x}', owner=owner, name='Unterschrift', data_png='AAAA', width=3, height=2))
    from types import SimpleNamespace

    from myai import pdf_routes
    from myai.base.middleware import INTERNAL_TOOL_HEADER

    rights = {'can_use_documents': True}

    def require(request, privilege, *, fail_closed):
        assert fail_closed is True
        if not rights[privilege]:
            raise HTTPException(403, 'Keine Berechtigung')

    monkeypatch.setattr(pdf_routes, '_owner', lambda request: 'alice')
    monkeypatch.setattr(pdf_routes, 'require_privilege', require)
    page = SimpleNamespace(headers={})
    clear = data_clear.clear_signatures_route
    with pytest.raises(HTTPException) as refused:
        clear(data_clear.ClearInput(confirm='ja'), page)
    assert refused.value.status_code == 422
    # A tool call of a model and a person without the right to documents reach nothing.
    with pytest.raises(HTTPException) as tool:
        clear(data_clear.ClearInput(confirm='LEEREN'), SimpleNamespace(headers={INTERNAL_TOOL_HEADER: 'x'}))
    assert tool.value.status_code == 401
    rights['can_use_documents'] = False
    with pytest.raises(HTTPException) as barred:
        clear(data_clear.ClearInput(confirm='LEEREN'), page)
    assert barred.value.status_code == 403
    with core_database.SessionLocal() as db:
        assert db.query(Signature).count() == 3
    rights['can_use_documents'] = True
    assert clear(data_clear.ClearInput(confirm='LEEREN'), page) == {'removed': 2}
    with core_database.SessionLocal() as db:
        assert [row.owner for row in db.query(Signature)] == ['bob']
    assert clear(data_clear.ClearInput(confirm='LEEREN'), page) == {'removed': 0}


def test_the_clear_page_offers_the_signatures_in_plain_words():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / 'myai/web/js/myaiDataClear.js').read_text(encoding='utf-8')
    assert "signatures: 'Alle gespeicherten Unterschriften'" in source
    assert "signatures: onServer('signatures')" in source
    areas = source[source.index('const AREAS = {') : source.index('};')]
    assert areas.index('gallery:') < areas.index('signatures:') < areas.index('usage:')


def test_clearing_chats_and_documents_says_they_go_to_the_trash():
    """Papierkorb: „Bereich leeren → Chats/Dokumente“ legt in den Papierkorb und sagt das ehrlich."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / 'myai/web/js/myaiDataClear.js').read_text(encoding='utf-8')
    assert "'Die Chats kommen in den Papierkorb und verschwinden nach 30 Tagen.'" in source
    assert "'Die Dokumente kommen in den Papierkorb und verschwinden nach 30 Tagen.'" in source
    assert "const TRASH_AREAS = new Set(['chats', 'documents']);" in source
    assert "TRASH_AREAS.has(area) ? 'in den Papierkorb gelegt' : 'gelöscht'" in source
    areas = source[source.index('const AREAS = {') : source.index('};')]
    for key in ('documents:', 'projects:', 'attachments:'):
        assert key in areas


# ---------------------------------------------------------------- Paket 3c: documents, attachments, counts


def _clear_app(monkeypatch, rights=None):
    """The data routes with a signed-in person (header x-user) and the right to documents as given."""
    from test_trash import _app

    app = _app(monkeypatch)
    rights = rights if rights is not None else {'can_use_documents': True}

    class Auth:
        def get_privileges(self, user):
            return dict(rights)

    app.state.auth_manager = Auth()
    app.include_router(data_clear.router)
    return app


def test_all_documents_go_to_the_trash_like_one_and_only_the_persons(monkeypatch, database):  # noqa: F811
    from datetime import timedelta

    from test_trash import _call, _document
    import myai.assistant as assistant
    from myai.base.database import Document, TrashEntry, utcnow_naive

    app = _clear_app(monkeypatch)
    for identifier in ('d1', 'd2'):
        _document('alice', identifier)
    _document('alice', 'archived')
    _document('bob', 'b1')
    future = utcnow_naive() + timedelta(hours=1)
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'archived').archived = True
        db.get(Document, 'd2').updated_at = future  # a clock that ran ahead: the change time still grows
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/documents').json() == {'count': 3}
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/documents', user='bob').json() == {'count': 1}
    refused = _call(app, 'POST', '/api/myai/assistant/data/clear/documents', json={'confirm': 'ja'})
    assert refused.status_code == 422
    done = _call(app, 'POST', '/api/myai/assistant/data/clear/documents', json={'confirm': 'LEEREN'})
    assert done.json() == {'removed': 3}
    with assistant.SessionLocal() as db:
        state = {row.id: (row.is_active, row.archived) for row in db.query(Document)}
        assert state == {'d1': (False, False), 'd2': (False, False), 'archived': (False, True), 'b1': (True, False)}
        assert db.get(Document, 'd2').updated_at > future
        assert {row.item_id for row in db.query(TrashEntry)} == {'d1', 'd2', 'archived'}
    # The Papierkorb lists them with their 30 days, and „Zurückholen“ works as for one.
    listing = _call(app, 'GET', '/api/documents/library/removed').json()['documents']
    assert sorted(item['id'] for item in listing) == ['archived', 'd1', 'd2']
    assert {item['days_left'] for item in listing} == {30}
    revision = next(item['revision'] for item in listing if item['id'] == 'd1')
    back = _call(app, 'POST', '/api/document/d1/restore-removed', json={'expected_revision': revision})
    assert back.status_code == 200
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/documents').json() == {'count': 1}


def _tool_call(app, url, headers):
    import asyncio

    import httpx

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://myai.test') as client:
            return await client.post(url, headers=headers, json={'confirm': 'LEEREN'})

    return asyncio.run(run())


def test_another_person_or_a_model_tool_clears_nothing(monkeypatch, database):  # noqa: F811
    from test_trash import _call, _chat, _document
    from myai.base.middleware import INTERNAL_TOOL_HEADER

    rights = {'can_use_documents': True}
    app = _clear_app(monkeypatch, rights)
    _document('alice', 'd1')
    _chat('alice', 'c1', metadata={'attachment_refs': [{'attachment_id': 'a' * 32 + '.pdf', 'name': 'Brief.pdf'}]})
    for area in ('documents', 'attachments'):
        url = f'/api/myai/assistant/data/clear/{area}'
        tool = _tool_call(app, url, {'x-user': 'alice', INTERNAL_TOOL_HEADER: 'x'})
        assert tool.status_code == 401
        # Bob clears his own (nothing): Alice's stay.
        assert _call(app, 'POST', url, user='bob', json={'confirm': 'LEEREN'}).json()['removed'] == 0
    rights['can_use_documents'] = False
    for area in ('documents', 'attachments'):
        url = f'/api/myai/assistant/data/clear/{area}'
        assert _call(app, 'POST', url, json={'confirm': 'LEEREN'}).status_code == 403
        assert _call(app, 'GET', url).status_code == 403
    rights['can_use_documents'] = True
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/documents').json() == {'count': 1}
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/attachments').json() == {'count': 1}
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/nothing').status_code == 404


def test_a_message_without_its_files_says_so():
    ref = {'type': 'attachment_ref', 'attachment_id': 'a' * 32 + '.pdf', 'name': 'Rechnung [Mai].pdf'}
    receipt = {'type': 'attachment', 'id': ref['attachment_id'], 'name': 'Rechnung [Mai].pdf', 'truncated': False}
    other = {'type': 'project', 'id': 'umzug', 'name': 'Umzug', 'truncated': False}
    content, stored, ids = data_clear.without_attachments(
        'Bitte lies das.', json.dumps({'attachment_refs': [ref], 'context_receipt': [receipt, other], 'model': 'm'})
    )
    assert content == 'Bitte lies das.\n\n[Anhang gelöscht: Rechnung (Mai).pdf]'
    assert json.loads(stored) == {'context_receipt': [other], 'model': 'm'}
    assert ids == {ref['attachment_id']}
    # An older chat kept the file in the text of the question.
    legacy = (
        f'Schau mal\n[Attachment: alt.txt | id={"b" * 32}.txt | mime=text/plain]\n[Attachment description: ein Text]'
    )
    content, stored, ids = data_clear.without_attachments(legacy, None)
    assert content == 'Schau mal\n\n[Anhang gelöscht: alt.txt]' and stored is None and ids == {'b' * 32 + '.txt'}
    # Only a file: the line is all that is left.
    assert data_clear.without_attachments('', json.dumps({'attachment_refs': [ref]}))[0] == (
        '[Anhang gelöscht: Rechnung (Mai).pdf]'
    )
    assert data_clear.without_attachments('Nur Text', json.dumps({'model': 'm'})) is None
    assert data_clear.without_attachments('Nur Text', None) is None


def test_all_attachments_leave_chats_and_projects_and_needed_files_stay(monkeypatch, database):  # noqa: F811
    from test_trash import _MANAGER, _call, _chat, _document
    import myai.assistant as assistant
    from myai.base.database import ChatMessage, ChatMessageVersion, Project, ProjectSource
    from myai import chat_delete

    app = _clear_app(monkeypatch)
    chat_file, version_file, needed, project_file = 'a' * 32 + '.pdf', 'b' * 32 + '.png', 'c' * 32 + '.pdf', 'd' * 32
    refs = [{'attachment_id': chat_file, 'name': 'Brief.pdf'}, {'attachment_id': needed, 'name': 'Formular.pdf'}]
    _chat('alice', 'c1', metadata={'attachment_refs': refs})
    _chat('alice', 'plain')
    _chat('bob', 'b1', metadata={'attachment_refs': [{'attachment_id': 'e' * 32, 'name': 'Bobs.txt'}]})
    stored = {'attachment_refs': [{'attachment_id': version_file, 'name': 'Foto.png'}]}
    with assistant.SessionLocal.begin() as db:
        db.add(
            ChatMessageVersion(
                id='v1',
                session_id='c1',
                parent_id=None,
                position=1,
                messages=json.dumps(
                    [{'id': 'old', 'role': 'user', 'content': 'Alt', 'metadata': json.dumps(stored), 'timestamp': None}]
                ),
            )
        )
        db.add(Project(id='p1', owner='alice', name='Umzug'))
        db.add(
            ProjectSource(
                id='s1',
                project_id='p1',
                kind='file',
                reference=project_file,
                title='Plan',
                content='Plan',
                attachment={},
            )
        )
        db.add(ProjectSource(id='s2', project_id='p1', kind='answer', reference='m1', title='Antwort', content='x'))
    # A saved PDF form still needs its file: it stays and the answer says so.
    _document('alice', 'form', f'<!-- pdf_source upload_id="{needed}" -->')
    _MANAGER.sessions['c1'] = object()
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/attachments').json() == {'count': 4}

    class Handler:
        upload_dir = str(database.url.database).rsplit('/', 1)[0] + '/uploads'

    removed = []
    monkeypatch.setattr(
        chat_delete, 'remove_files', lambda owner, files, handler, sessions=None: removed.append((owner, set(files)))
    )
    monkeypatch.setattr('myai.backup_archive._stores', lambda data_dir: (None, [], None))
    app.state.upload_handler = Handler()
    done = _call(app, 'POST', '/api/myai/assistant/data/clear/attachments', json={'confirm': 'LEEREN'}).json()
    # Four files were named; the PDF form still needs one, so three go.
    assert done == {'removed': 3, 'kept': 1, 'busy': 0}
    assert removed == [('alice', {chat_file, version_file, project_file})]
    with assistant.SessionLocal() as db:
        first = db.get(ChatMessage, 'c1-0')
        assert first.content == 'Frage\n\n[Anhang gelöscht: Brief.pdf]\n[Anhang gelöscht: Formular.pdf]'
        assert first.meta_data is None
        kept = json.loads(db.get(ChatMessageVersion, 'v1').messages)[0]
        assert kept['content'] == 'Alt\n\n[Anhang gelöscht: Foto.png]' and kept['metadata'] is None
        assert [row.id for row in db.query(ProjectSource)] == ['s2']
        assert 'Bobs.txt' in db.get(ChatMessage, 'b1-0').meta_data
        assert db.get(ChatMessage, 'plain-0').content == 'Frage'
    assert 'c1' not in _MANAGER.sessions  # the chat cache reads the changed chat anew
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/attachments').json() == {'count': 0}


def test_a_chat_being_answered_keeps_its_attachments(monkeypatch, database):  # noqa: F811
    from test_trash import _call, _chat
    import myai.assistant as assistant

    app = _clear_app(monkeypatch)
    _chat('alice', 'c1', metadata={'attachment_refs': [{'attachment_id': 'a' * 32, 'name': 'x.txt'}]})
    assistant._active_sessions.add('c1')
    try:
        done = _call(app, 'POST', '/api/myai/assistant/data/clear/attachments', json={'confirm': 'LEEREN'}).json()
    finally:
        assistant._active_sessions.discard('c1')
    assert done == {'removed': 0, 'kept': 0, 'busy': 1}
    assert _call(app, 'GET', '/api/myai/assistant/data/clear/attachments').json() == {'count': 1}
