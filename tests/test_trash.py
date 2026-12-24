"""Papierkorb (D7, D8, C3): Gelöschtes bleibt 30 Tage, dann geht es; Endgültig löschen und Leeren auf Wunsch."""

import asyncio
import json
import threading
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from test_assistant_credentials import database, request  # noqa: F401
from test_chat_versions import SID, chat  # noqa: F401
import myai.assistant as assistant
from myai import chat_delete, trash
from myai.api import document_routes, session_routes
from myai.base.database import (
    Base,
    ChatMessage,
    Document,
    DocumentVersion,
    Session,
    TrashEntry,
    utcnow_naive,
)
from myai.engine import session_search


class _Manager:
    """The in-memory chat cache the session routes keep; a trashed chat leaves it."""

    def __init__(self):
        self.sessions = {}

    def delete_session(self, session_id):
        return self.sessions.pop(session_id, None) is not None


_MANAGER = _Manager()
_SESSION_ROUTER = []


def _app(monkeypatch):
    # Every table, as in a real profile (the chat fixture creates only the chat tables).
    Base.metadata.create_all(assistant.SessionLocal.kw['bind'], checkfirst=True)
    monkeypatch.setattr(document_routes, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(session_routes, 'SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr(session_search, 'SessionLocal', assistant.SessionLocal)
    if not _SESSION_ROUTER:
        # The session routes live on one module router; set them up once for this test process.
        _SESSION_ROUTER.append(session_routes.setup_session_routes(_MANAGER, {}))
    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {'can_use_documents': True}

    app.state.auth_manager = Auth()
    app.state.upload_handler = None
    app.state.session_manager = _MANAGER

    @app.middleware('http')
    async def identity(http_request: Request, call_next):
        http_request.state.current_user = http_request.headers.get('x-user', 'alice')
        http_request.state.api_token = False
        return await call_next(http_request)

    app.include_router(document_routes.setup_document_routes(None, None))
    app.include_router(_SESSION_ROUTER[0])
    app.include_router(trash.router)
    return app


def _call(app, method, url, user='alice', **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://myai.test') as client:
            return await client.request(method, url, headers={'x-user': user}, **kwargs)

    return asyncio.run(run())


def _chat(owner, sid, *, starred=False, texts=('Frage', 'Antwort'), metadata=None):
    with assistant.SessionLocal.begin() as db:
        db.add(
            Session(
                id=sid,
                owner=owner,
                name=f'Chat {sid}',
                endpoint_url='',
                model='synthetic',
                headers={},
                is_important=starred,
                message_count=0,  # like MyAI's own chats: the count is not kept, the messages are there
            )
        )
        for index, text in enumerate(texts):
            db.add(
                ChatMessage(
                    id=f'{sid}-{index}',
                    session_id=sid,
                    role='user' if index % 2 == 0 else 'assistant',
                    content=text,
                    meta_data=json.dumps(metadata) if metadata and index == 0 else None,
                )
            )


def _document(owner, identifier, text='Einkaufsliste: Trauben'):
    with assistant.SessionLocal.begin() as db:
        db.add(Document(id=identifier, owner=owner, title=f'Dok {identifier}', current_content=text, version_count=1))
        db.add(
            DocumentVersion(
                id=f'{identifier}-v1', document_id=identifier, version_number=1, content=text, source='user'
            )
        )


def _age(kind, identifier, days):
    with assistant.SessionLocal.begin() as db:
        db.get(TrashEntry, (kind, identifier)).deleted_at = utcnow_naive() - timedelta(days=days)


def _exists(model, identifier):
    with assistant.SessionLocal() as db:
        return db.get(model, identifier) is not None


def _listed(owner='alice'):
    return [item['id'] for item in assistant.sessions(request(owner))['sessions']]


def test_a_deleted_chat_lies_in_the_trash_hidden_everywhere_until_it_comes_back(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    _chat('alice', 'c1', texts=('Wann ist das Sommerfest?', 'Am Samstag.'))
    _chat('alice', 'c2')
    _MANAGER.sessions['c1'] = object()

    gone = _call(app, 'DELETE', '/api/session/c1')
    assert gone.status_code == 200 and gone.json()['status'] == 'trashed'
    assert 'c1' not in _MANAGER.sessions
    # Nowhere: chat list, search, opening it, writing into it.
    assert _listed() == ['c2']
    hits = session_search.search_session_messages('Sommerfest', owner='alice', restrict_owner=True)
    assert hits == []
    with pytest.raises(HTTPException) as opened:
        assistant.session_history('c1', request('alice'))
    assert opened.value.status_code == 404
    with pytest.raises(HTTPException) as written:
        assistant._require_writable_chat('alice', 'c1')
    assert written.value.status_code == 409 and 'Papierkorb' in written.value.detail
    # But in the trash, with its 30 days.
    listing = _call(app, 'GET', '/api/myai/trash/chats').json()
    assert [(item['id'], item['days_left']) for item in listing['chats']] == [('c1', 30)]

    back = _call(app, 'POST', '/api/myai/trash/chats/c1/restore')
    assert back.status_code == 200
    assert sorted(_listed()) == ['c1', 'c2']
    assert [
        hit.session_id
        for hit in session_search.search_session_messages('Sommerfest', owner='alice', restrict_owner=True)
    ] == ['c1']
    assert _call(app, 'GET', '/api/myai/trash/chats').json()['chats'] == []


def test_sending_into_a_chat_in_the_trash_is_refused(chat):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        trash.trash_chat(db, 'alice', SID)
    with pytest.raises(HTTPException) as refused:
        chat(message='Noch was?')
    assert refused.value.status_code == 409 and 'Papierkorb' in refused.value.detail
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessage).filter_by(session_id=SID).count() == 4


def test_a_starred_chat_stays_and_says_so_in_german(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    _chat('alice', 'star', starred=True)
    response = _call(app, 'DELETE', '/api/session/star')
    assert response.status_code == 403
    assert response.json()['detail'] == trash.STARRED
    assert _listed() == ['star']


def test_deleting_for_good_says_what_goes_and_keeps_saved_documents(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    refs = [
        {'attachment_id': 'a' * 32 + '.pdf', 'name': 'Rechnung.pdf'},
        {'attachment_id': 'b' * 32 + '.txt', 'name': 'x.txt'},
    ]
    _chat('alice', 'c1', metadata={'attachment_refs': refs})
    _document('alice', 'saved')
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'saved').session_id = 'c1'
    assert _call(app, 'DELETE', '/api/session/c1').status_code == 200
    preview = _call(app, 'GET', '/api/myai/trash/chats/c1').json()
    assert preview == {'attachments': 2, 'pictures': 0, 'documents': 1}

    removed = []
    monkeypatch.setattr(
        chat_delete, 'remove_files', lambda owner, files, handler, sessions=None: removed.append((owner, set(files)))
    )
    assert _call(app, 'DELETE', '/api/myai/trash/chats/c1').status_code == 200
    assert not _exists(Session, 'c1') and not _exists(TrashEntry, ('chat', 'c1'))
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessage).filter_by(session_id='c1').count() == 0
        assert db.get(Document, 'saved').session_id is None  # the saved document stays
    assert removed == [('alice', {ref['attachment_id'] for ref in refs})]
    assert _call(app, 'DELETE', '/api/myai/trash/chats/c1').status_code == 404


def test_documents_go_to_the_trash_come_back_and_go_for_good(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    _document('alice', 'd1', 'Brief mit /api/upload/' + 'c' * 32 + '.png')
    revision = _call(app, 'GET', '/api/document/d1').json()['revision']
    removed = _call(app, 'DELETE', '/api/document/d1/user-delete', json={'expected_revision': revision})
    assert removed.status_code == 200
    listing = _call(app, 'GET', '/api/documents/library/removed').json()
    assert listing['days'] == 30
    assert [(item['id'], item['days_left']) for item in listing['documents']] == [('d1', 30)]

    back = _call(
        app, 'POST', '/api/document/d1/restore-removed', json={'expected_revision': removed.json()['revision']}
    )
    assert back.status_code == 200 and not _exists(TrashEntry, ('document', 'd1'))
    # A document that is not in the trash cannot be deleted for good.
    assert _call(app, 'DELETE', '/api/myai/trash/documents/d1').status_code == 404

    again = _call(app, 'DELETE', '/api/document/d1/user-delete', json={'expected_revision': back.json()['revision']})
    assert again.status_code == 200
    files = []
    monkeypatch.setattr(
        chat_delete, 'remove_files', lambda owner, found, handler, sessions=None: files.append(set(found))
    )
    assert _call(app, 'DELETE', '/api/myai/trash/documents/d1').status_code == 200
    assert not _exists(Document, 'd1') and not _exists(DocumentVersion, 'd1-v1')
    assert not _exists(TrashEntry, ('document', 'd1'))
    assert files == [{'c' * 32 + '.png'}]


def test_after_30_days_it_goes_and_a_younger_one_stays(monkeypatch, database):  # noqa: F811
    _app(monkeypatch)
    monkeypatch.setattr(chat_delete, 'remove_files', lambda *args, **kwargs: 0)
    for sid in ('old-chat', 'young-chat'):
        _chat('alice', sid)
        with assistant.SessionLocal.begin() as db:
            trash.trash_chat(db, 'alice', sid)
    for identifier in ('old-doc', 'young-doc'):
        _document('alice', identifier)
        with assistant.SessionLocal.begin() as db:
            db.get(Document, identifier).is_active = False
            trash.mark(db, 'alice', trash.DOCUMENT, identifier)
    _age('chat', 'old-chat', 31)
    _age('document', 'old-doc', 31)
    _age('chat', 'young-chat', 29)
    _age('document', 'young-doc', 29)

    assert trash.purge_due() == 2
    assert not _exists(Session, 'old-chat') and not _exists(Document, 'old-doc')
    assert _exists(Session, 'young-chat') and _exists(Document, 'young-doc')
    # The clock moves on two days (artificially): now the younger ones go too.
    assert trash.purge_due(now=utcnow_naive() + timedelta(days=2)) == 2
    assert not _exists(Session, 'young-chat') and not _exists(Document, 'young-doc')
    with assistant.SessionLocal() as db:
        assert db.query(TrashEntry).count() == 0


def test_a_document_deleted_before_the_trash_existed_gets_its_30_days_from_now(monkeypatch, database):  # noqa: F811
    _app(monkeypatch)
    _document('alice', 'legacy')
    with assistant.SessionLocal.begin() as db:
        doc = db.get(Document, 'legacy')
        doc.is_active = False
        doc.updated_at = utcnow_naive() - timedelta(days=400)
    assert trash.purge_due() == 0
    assert _exists(Document, 'legacy')
    with assistant.SessionLocal() as db:
        entry = db.get(TrashEntry, ('document', 'legacy'))
        assert entry.owner == 'alice' and trash.days_left(entry.deleted_at) == 30


def test_the_regular_pass_never_runs_twice_and_a_busy_chat_stays_whole(monkeypatch, database):  # noqa: F811
    _app(monkeypatch)
    _chat('alice', 'busy')
    with assistant.SessionLocal.begin() as db:
        trash.trash_chat(db, 'alice', 'busy')
    _age('chat', 'busy', 40)
    # A second pass while one runs does nothing.
    assert trash._pass.acquire(blocking=False)
    try:
        assert trash.purge_due() is None
    finally:
        trash._pass.release()
    # An answer is being written into it right now: it stays for the next pass, whole.
    assistant._active_sessions.add('busy')
    try:
        assert trash.purge_due() == 0
    finally:
        assistant._active_sessions.discard('busy')
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessage).filter_by(session_id='busy').count() == 2
    # A failure in the middle leaves the chat as it was.
    monkeypatch.setattr(
        'myai.base.session_manager.finish_chat_deletion', lambda *args: (_ for _ in ()).throw(RuntimeError('kaputt'))
    )
    original = trash.unmark

    def failing(db, kind, identifier):
        original(db, kind, identifier)
        raise RuntimeError('mitten drin')

    monkeypatch.setattr(trash, 'unmark', failing)
    assert trash.purge_due() == 0
    assert _exists(Session, 'busy') and _exists(TrashEntry, ('chat', 'busy'))
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessage).filter_by(session_id='busy').count() == 2


def test_a_locked_database_never_ends_the_regular_pass(monkeypatch, database):  # noqa: F811
    from sqlalchemy.exc import OperationalError

    _app(monkeypatch)
    _chat('alice', 'old')
    with assistant.SessionLocal.begin() as db:
        trash.trash_chat(db, 'alice', 'old')
    _age('chat', 'old', 40)
    locked = OperationalError('BEGIN IMMEDIATE', {}, Exception('database is locked'))
    real_heal = trash._heal
    monkeypatch.setattr(trash, '_heal', lambda db: (_ for _ in ()).throw(locked))
    # The pass itself says nothing went, keeps everything and frees the way for the next one.
    assert trash.purge_due() is None
    assert _exists(Session, 'old') and trash._pass.acquire(blocking=False)
    trash._pass.release()
    monkeypatch.setattr(trash, '_heal', real_heal)
    assert trash.purge_due() == 1 and not _exists(Session, 'old')

    # The loop: an error in one pass is logged, the next pass comes, only ``stop`` ends it, quietly.
    calls, stop = [], []

    def flaky(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError('database is locked')
        if len(calls) == 3:
            stop[0].set()
        return 0

    monkeypatch.setattr(trash, 'purge_due', flaky)

    async def run():
        stop.append(asyncio.Event())
        await asyncio.wait_for(trash.keep_empty(stop[0], every=0.01), timeout=5)

    asyncio.run(run())
    assert len(calls) == 3


def test_another_person_can_do_nothing_with_my_trash(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    _chat('alice', 'mine')
    _document('alice', 'doc')
    assert _call(app, 'DELETE', '/api/session/mine').status_code == 200
    revision = _call(app, 'GET', '/api/document/doc').json()['revision']
    assert (
        _call(app, 'DELETE', '/api/document/doc/user-delete', json={'expected_revision': revision}).status_code == 200
    )

    assert _call(app, 'DELETE', '/api/session/mine', user='bob').status_code == 404
    assert _call(app, 'GET', '/api/myai/trash/chats', user='bob').json()['chats'] == []
    assert _call(app, 'GET', '/api/documents/library/removed', user='bob').json()['documents'] == []
    for method, url in (
        ('POST', '/api/myai/trash/chats/mine/restore'),
        ('GET', '/api/myai/trash/chats/mine'),
        ('DELETE', '/api/myai/trash/chats/mine'),
        ('DELETE', '/api/myai/trash/documents/doc'),
    ):
        assert _call(app, method, url, user='bob').status_code == 404, url
    emptied = _call(app, 'POST', '/api/myai/trash/empty', user='bob', json={'confirm': 'LEEREN'})
    assert emptied.json() == {'deleted': 0, 'kept': 0}
    assert _exists(Session, 'mine') and _exists(Document, 'doc')
    assert _exists(TrashEntry, ('chat', 'mine'))


def test_emptying_the_trash_takes_everything_of_this_person(monkeypatch, database):  # noqa: F811
    app = _app(monkeypatch)
    monkeypatch.setattr(chat_delete, 'remove_files', lambda *args, **kwargs: 0)
    _chat('alice', 'a1')
    _chat('bob', 'b1')
    _document('alice', 'ad')
    for owner, sid in (('alice', 'a1'), ('bob', 'b1')):
        assert _call(app, 'DELETE', f'/api/session/{sid}', user=owner).status_code == 200
    revision = _call(app, 'GET', '/api/document/ad').json()['revision']
    _call(app, 'DELETE', '/api/document/ad/user-delete', json={'expected_revision': revision})
    assert _call(app, 'POST', '/api/myai/trash/empty', json={'confirm': 'ja'}).status_code == 422
    emptied = _call(app, 'POST', '/api/myai/trash/empty', json={'confirm': 'LEEREN'})
    assert emptied.json() == {'deleted': 2, 'kept': 0}
    assert not _exists(Session, 'a1') and not _exists(Document, 'ad')
    assert _exists(Session, 'b1') and _exists(TrashEntry, ('chat', 'b1'))


def test_two_passes_at_the_same_moment_delete_once(monkeypatch, database):  # noqa: F811
    _app(monkeypatch)
    monkeypatch.setattr(chat_delete, 'remove_files', lambda *args, **kwargs: 0)
    _document('alice', 'race')
    with assistant.SessionLocal.begin() as db:
        db.get(Document, 'race').is_active = False
        trash.mark(db, 'alice', trash.DOCUMENT, 'race', utcnow_naive() - timedelta(days=45))
    results = []
    threads = [threading.Thread(target=lambda: results.append(trash.purge_due())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(result or 0 for result in results) == [0, 1]
    assert not _exists(Document, 'race')
