"""Synthetic regression for MyAI chat search; no running server or account."""

from pathlib import Path

import pytest
import test_assistant_credentials  # synthetic imports and isolated environment
from assistant_patch import patch_assistant
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import json

from myai.app.boundary import DemoBoundary
from myai.base.database import ChatMessage, ChatMessageVersion, Project, Session, TrashEntry
from myai.engine import session_search

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///' + str(tmp_path / 'search.sqlite'))
    Session.__table__.create(engine)
    ChatMessage.__table__.create(engine)
    ChatMessageVersion.__table__.create(engine)
    TrashEntry.__table__.create(engine)
    Project.__table__.create(engine)  # the chat list names the area of a chat in a Vorhaben
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(session_search, 'SessionLocal', factory)
    with factory() as db:
        for sid, owner, archived in [
            ('alice', 'alice', False),
            ('bob', 'bob', False),
            ('legacy', None, False),
            ('archived', 'alice', True),
        ]:
            db.add(
                Session(
                    id=sid,
                    name=sid,
                    owner=owner,
                    archived=archived,
                    endpoint_url='https://example.invalid',
                    model='fictional',
                )
            )
            db.add(ChatMessage(id='msg-' + sid, session_id=sid, role='user', content='synthetic marmalade ' + sid))
        db.commit()
    yield engine
    engine.dispose()


def test_existing_search_is_owner_scoped_with_and_without_fts(store):
    def search(owner):
        return session_search.search_session_messages(
            'marmalade', owner=owner, restrict_owner=True, include_legacy_owner=False, context_messages=0
        )

    assert [r.session_id for r in search('alice')] == ['alice']
    assert [r.session_id for r in search('bob')] == ['bob']
    with store.begin() as db:
        db.execute(text('CREATE VIRTUAL TABLE chat_messages_fts USING fts5(content, message_id UNINDEXED)'))
        db.execute(text('INSERT INTO chat_messages_fts(content, message_id) SELECT content, id FROM chat_messages'))
    assert [r.session_id for r in search('alice')] == ['alice']
    assert [r.session_id for r in search('bob')] == ['bob']


def make_client(monkeypatch):
    app = FastAPI()

    @app.middleware('http')
    async def synthetic_login(request: Request, call_next):
        request.state.current_user = 'alice'
        return await call_next(request)

    monkeypatch.setenv('APP_PORT', '8765')
    app.add_middleware(DemoBoundary)
    return TestClient(app, base_url='http://127.0.0.1:8765')


def test_old_global_search_stays_blocked_in_assistant_mode(store, monkeypatch):
    client = make_client(monkeypatch)
    response = client.get('/api/search', params={'q': 'marmalade', 'limit': 8})
    assert response.status_code == 503
    assert response.json()['error'] == 'DEMO_UNAVAILABLE'


def myai_client(monkeypatch):
    from myai import assistant, context_preferences

    app = FastAPI()
    app.include_router(assistant.router)
    app.include_router(context_preferences.router)

    @app.middleware('http')
    async def synthetic_login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-synthetic-user')
        request.state.api_token = request.headers.get('x-synthetic-token') == '1'
        return await call_next(request)

    monkeypatch.setenv('APP_PORT', '8765')
    monkeypatch.setenv('AUTH_ENABLED', 'true')
    monkeypatch.setenv('LOCALHOST_BYPASS', 'false')
    app.add_middleware(DemoBoundary)
    return TestClient(app, base_url='http://127.0.0.1:8765')


def test_myai_search_returns_only_current_owner_and_never_extra_context(store, monkeypatch):
    client = myai_client(monkeypatch)
    for owner in ('alice', 'bob'):
        response = client.get(
            '/api/myai/assistant/conversations/search',
            params={'q': 'marmalade', 'limit': 8},
            headers={'x-synthetic-user': owner},
        )
        assert response.status_code == 200, (response.status_code, response.json())
        data = response.json()
        assert [item['session_id'] for item in data] == [owner]
        assert data[0]['context_before'] == [] and data[0]['context_after'] == []
        assert 'marmalade' in data[0]['content_snippet']
    assert (
        client.get(
            '/api/myai/assistant/conversations/search', params={'q': '  '}, headers={'x-synthetic-user': 'alice'}
        ).json()
        == []
    )
    assert (
        client.get(
            '/api/myai/assistant/conversations/search',
            params={'q': 'marmalade', 'limit': 101},
            headers={'x-synthetic-user': 'alice'},
        ).status_code
        == 422
    )


def _earlier_version(db, version_id, session_id, texts):
    db.add(
        ChatMessageVersion(
            id=version_id,
            session_id=session_id,
            parent_id=None,
            position=1,
            messages=json.dumps(
                [
                    {
                        'id': f'{version_id}-{number}',
                        'role': 'user' if number % 2 == 0 else 'assistant',
                        'content': content,
                        'metadata': None,
                        'timestamp': '2026-12-01T09:00:00',
                    }
                    for number, content in enumerate(texts)
                ],
                ensure_ascii=False,
            ),
        )
    )


def test_search_finds_text_only_an_earlier_version_has_and_says_which(store, monkeypatch):
    """N1 f: an edited question or an answer written anew stays findable; the hit names its version."""
    with sessionmaker(bind=store).begin() as db:
        _earlier_version(db, 'v-alice', 'alice', ['Wo gibt es Quittenbrot?', 'Quittenbrot gibt es am Markt.'])
        # The same words in the shown chat as well: no second hit for the version.
        _earlier_version(db, 'v-same', 'alice', ['synthetic marmalade alice'])
        _earlier_version(db, 'v-bob', 'bob', ['Quittenbrot von Bob'])
        _earlier_version(db, 'v-archived', 'archived', ['Quittenbrot im Archiv'])
        db.add(Session(id='gone', name='gone', owner='alice', endpoint_url='x', model='m'))
        _earlier_version(db, 'v-gone', 'gone', ['Quittenbrot im Papierkorb'])
        db.add(TrashEntry(kind='chat', item_id='gone', owner='alice'))
    client = myai_client(monkeypatch)
    headers = {'x-synthetic-user': 'alice'}
    hits = client.get('/api/myai/assistant/conversations/search', params={'q': 'Quittenbrot'}, headers=headers).json()
    assert [(hit['session_id'], hit['version_id'], hit['earlier_version']) for hit in hits] == [
        ('alice', 'v-alice', True)
    ]
    assert hits[0]['message_id'] == 'v-alice-0' and 'Quittenbrot' in hits[0]['content_snippet']
    assert hits[0]['timestamp'].startswith('2026-12-01T09:00:00')
    # The shown version has its own hit without the mark; a version repeating it adds nothing.
    shown = client.get('/api/myai/assistant/conversations/search', params={'q': 'marmalade'}, headers=headers).json()
    assert [(hit['session_id'], 'earlier_version' in hit) for hit in shown] == [('alice', False)]
    # The model's tool sees the shown version only.
    assert session_search.search_session_messages('Quittenbrot', owner='alice', context_messages=0) == []


def test_myai_search_requires_browser_login_and_rejects_api_tokens(store, monkeypatch):
    client = myai_client(monkeypatch)
    path = '/api/myai/assistant/conversations/search?q=marmalade'
    assert client.get(path).status_code == 401
    assert client.get(path, headers={'x-synthetic-user': 'alice', 'x-synthetic-token': '1'}).status_code == 403


def test_frontend_scope_and_partial_auth_error_before_runtime_hydrates():
    import shutil
    import subprocess

    node = shutil.which('node')
    if not node:
        pytest.skip('Node is not installed')
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[1], 'utf8')
  .replace(/^import .*;$/gm, '')
  .replace(/export default searchChatModule;/, '')
  .replace(/export /g, '');
const calls = [];
const container = {innerHTML: '', querySelectorAll: () => []};
global.document = {
  getElementById: id => id === 'search-results' ? container : null,
};
global.uiModule = {esc: s => String(s)};
global.sessionModule = {};
global.isTask = item => item.note_type === 'todo';
global.pdfSource = () => null;
global.pdfText = text => text;
global.excerpt = text => String(text || '');
global.listUrls = (card) => card.accounts.map(account => ({account, url: `/api/myai/mail/accounts/${account.id}/messages?query=${encodeURIComponent(card.filters.query)}`}));
global.mergeMessages = (lists, limit) => lists.flatMap(({account, messages}) => (messages || []).map(m => ({...m, accountId: account.id}))).slice(0, limit);
global.Intl = Intl;
const MAILBOX = 'mail-' + 'a'.repeat(64);
let mailboxes = [{id: MAILBOX, label: 'Postfach'}, {id: '../evil'}];
let releaseMail = () => {};
let mailGate = Promise.resolve();
const signals = [];
global.fetch = async (url, options = {}) => {
  calls.push(url);
  signals.push(options.signal);
  if (url.includes('/messages')) await mailGate;
  if (url.startsWith('/api/myai/assistant/conversations/search')) return {ok: false, status: 401};
  if (url.startsWith('/api/notes')) return {ok: true, json: async () => ({notes: [{id:'task', title:'synthetic task', note_type:'todo'}]})};
  if (url.startsWith('/api/documents/library')) return {ok: true, json: async () => ({documents: [{id:'document', title:'synthetic document'}]})};
  if (url.startsWith('/api/calendar/search')) return {ok: true, json: async () => ({events: [{uid:'event', summary:'synthetic event', calendar:'Personal'}]})};
  if (url === '/api/myai/mail/accounts') return {ok: true, json: async () => ({accounts: mailboxes})};
  if (url.startsWith('/api/myai/mail/accounts/mail-')) return {ok: true, json: async () => ({messages: [{id:'mail', subject:'synthetic mail', from:'Klara'}]})};
  if (url.startsWith('/api/myai/contacts?q=synthetic')) return {ok: true, json: async () => ({results: [{id:'contact', name:'synthetic contact', emails:['k@example.org'], phones:[]}]})};
  if (url === '/api/memory') return {ok: true, json: async () => ({memory: [{id:'memory', text:'Synthetic memory', timestamp: 1700000000}, {id:'other', text:'unrelated'}]})};
  throw new Error('Unexpected request: ' + url);
};
const api = Function(source + '\nreturn {searchAll, renderResults};')();
(async () => {
  // K5: the local hits are shown before the mailboxes answer.
  mailGate = new Promise(resolve => { releaseMail = resolve; });
  const search = new AbortController();
  let early = null;
  const pending = api.searchAll('synthetic', {signal: search.signal, onLocal: local => { early = local; }});
  for (let i = 0; i < 20 && !early; i++) await new Promise(resolve => setTimeout(resolve, 5));
  assert.ok(early, 'local hits come before mail');
  assert.deepEqual(early.items.map(item => item.id), ['document', 'task', 'event', 'contact', 'memory']);
  api.renderResults(early.items, 'synthetic', early.failed, {pending: true});
  assert.match(container.innerHTML, /Mail wird noch durchsucht/);
  releaseMail();
  const found = await pending;
  assert.ok(signals.every(signal => signal === search.signal), 'every request can be cancelled by a newer search');
  assert.equal(calls.length, 8);
  assert.ok(!calls.some(url => url.includes('evil')));
  assert.ok(calls.some(url => url.startsWith('/api/myai/assistant/conversations/search')));
  assert.deepEqual(found.failed, [{type: 'chat', status: 401}]);
  assert.deepEqual(found.items.map(item => item.id), ['document', 'task', 'event', 'contact', 'memory', 'mail']);
  assert.deepEqual(found.notes, []);
  assert.match(found.items.find(item => item.id === 'event').snippet, /Privat/);
  assert.doesNotMatch(found.items.find(item => item.id === 'event').snippet, /Personal/);
  api.renderResults(found.items, 'synthetic', found.failed);
  assert.doesNotMatch(container.innerHTML, /Suche in Chats/);
  assert.match(container.innerHTML, /Anmeldung prüfen/);
  assert.match(container.innerHTML, /Nicht verfügbar: Chats/);
  assert.match(container.innerHTML, /synthetic/);
  for (const label of ['Mail', 'Kontakte', 'Erinnerungen']) assert.match(container.innerHTML, new RegExp(`search-group-header">${label}<`));
  assert.doesNotMatch(container.innerHTML, /noch durchsucht/);
  // From the fifth mailbox on, the search says it looked only in the first four.
  mailboxes = [1, 2, 3, 4, 5].map(n => ({id: 'mail-' + String(n).repeat(64), label: 'Postfach ' + n}));
  calls.length = 0;
  const many = await api.searchAll('synthetic');
  assert.equal(calls.filter(url => url.includes('/messages')).length, 4);
  assert.deepEqual(many.notes, ['Mail: nur die ersten 4 Postfächer durchsucht.']);
  api.renderResults(many.items, 'synthetic', many.failed, {notes: many.notes});
  assert.match(container.innerHTML, /nur die ersten 4 Postfächer/);
})().catch(err => { console.error(err); process.exitCode = 1; });
'''
    result = subprocess.run(
        [node, '-e', script, str(ROOT / 'myai/web/js/search-chat.js')],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_saved_times_say_they_are_utc(store, monkeypatch):
    # Naive UTC read as local time showed 10:09 for 11:09 and "1h ago" for new chats.
    from datetime import datetime

    from myai import assistant

    patch_assistant(monkeypatch, 'SessionLocal', session_search.SessionLocal)
    stamp = datetime(2026, 12, 2, 10, 9)
    with session_search.SessionLocal() as db:
        db.get(ChatMessage, 'msg-alice').timestamp = stamp
        chat = db.get(Session, 'alice')
        chat.created_at = chat.updated_at = chat.last_message_at = stamp
        db.commit()
        message = assistant._message_dict(db.get(ChatMessage, 'msg-alice'), True)
    utc = '2026-12-02T10:09:00+00:00'
    assert message['timestamp'] == utc
    unsaved = ChatMessage(role='user', content='x')
    assert assistant._message_dict(unsaved, True)['timestamp'] is None
    assert 'timestamp' not in assistant._message_dict(unsaved, False)
    client = myai_client(monkeypatch)
    headers = {'x-synthetic-user': 'alice'}
    [hit] = client.get('/api/myai/assistant/conversations/search', params={'q': 'marmalade'}, headers=headers).json()
    assert hit['timestamp'] == utc
    [listed] = client.get('/api/myai/assistant/sessions', headers=headers).json()['sessions']
    assert listed['created_at'] == listed['updated_at'] == listed['last_message_at'] == utc


def test_a_chat_in_a_vorhaben_names_its_area_in_the_list_and_the_search(store, monkeypatch):
    """Umbaupaket 13b: lists and search mark a chat filed in a Vorhaben with its add-on's area, no other chat."""
    patch_assistant(monkeypatch, 'SessionLocal', session_search.SessionLocal)
    with session_search.SessionLocal.begin() as db:
        db.add(Project(id='toepferei', owner='alice', name='Töpferei', package_id='beispiel'))
        db.add(Project(id='haus', owner='alice', name='Haus'))
        db.add(Project(id='bobs', owner='bob', name='Töpferei', package_id='beispiel'))
        db.get(Session, 'alice').folder = 'Töpferei'
        db.add(Session(id='house', name='house', owner='alice', folder='Haus', endpoint_url='x', model='m'))
        db.add(ChatMessage(id='msg-house', session_id='house', role='user', content='synthetic marmalade house'))
        db.get(Session, 'bob').folder = 'Töpferei'
    client = myai_client(monkeypatch)
    for person, expected in (('alice', {'alice': 'beispiel', 'house': None}), ('bob', {'bob': 'beispiel'})):
        headers = {'x-synthetic-user': person}
        listed = client.get('/api/myai/assistant/sessions', headers=headers).json()['sessions']
        assert {chat['id']: chat['area'] for chat in listed} == expected
        hits = client.get('/api/myai/assistant/conversations/search', params={'q': 'marmalade'}, headers=headers)
        assert {hit['session_id']: hit['area'] for hit in hits.json()} == expected
