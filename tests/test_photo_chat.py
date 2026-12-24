"""Fotosuche im Chat: „/fotos“ stays on the device, the model gets only a number."""

import test_assistant_credentials  # noqa: F401  synthetic environment and import path
from assistant_patch import patch_assistant

import asyncio  # noqa: E402
import json  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai import photo_chat  # noqa: E402
from myai.app import device_photo_link  # noqa: E402
from myai.assistant_context import specialist_request  # noqa: E402
from myai.assistant_model_context import _history_for_model  # noqa: E402
from myai.base.database import ChatMessage, Project, Session  # noqa: E402
from myai.photos import index, model, search  # noqa: E402


@pytest.fixture(autouse=True)
def chats(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "chats.sqlite"}', connect_args={'check_same_thread': False})
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    monkeypatch.setattr(photo_chat, 'SessionLocal', sessions)
    patch_assistant(monkeypatch, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


def save(text='Urlaub am See', session_id=None, project=None, owner='alice'):
    return photo_chat._save(owner, session_id, project, photo_chat._query(text))


def test_the_search_is_kept_and_no_model_gets_its_words(chats):
    saved = save()
    with chats() as db:
        chat, message = db.get(Session, saved['session_id']), db.get(ChatMessage, saved['message_id'])
        assert (chat.owner, chat.name, chat.message_count) == ('alice', 'Fotosuche', 1)
        assert (message.role, message.content) == ('assistant', photo_chat.TEXT)
        assert json.loads(message.meta_data) == {'photo_search': {'query': 'Urlaub am See'}}
    again = save('Hund', saved['session_id'])
    assert again['session_id'] == saved['session_id']
    from myai.conversation_context import load_history

    history = load_history('alice', saved['session_id'])
    assert len(history) == 2 and [row['metadata']['photo_search']['query'] for row in history] == [
        'Urlaub am See',
        'Hund',
    ]
    sent = _history_for_model([*history, {'role': 'user', 'content': 'Hallo', 'metadata': {}}])
    assert [item['content'] for item in sent] == ['Hallo']


def test_a_search_comes_after_the_last_message_and_into_the_project(chats):
    from datetime import datetime

    with chats.begin() as db:
        db.add(Project(id='p', owner='alice', name='Garten'))
    saved = save(project='Garten')
    with chats.begin() as db:
        assert db.get(Session, saved['session_id']).folder == 'Garten'
        db.get(ChatMessage, saved['message_id']).timestamp = datetime(2100, 1, 1)
    later = save('Rosen', saved['session_id'])
    with chats() as db:
        assert db.get(ChatMessage, later['message_id']).timestamp > datetime(2100, 1, 1)
        assert db.get(Session, save(project='Fremd')['session_id']).folder is None


def test_only_the_own_free_chat_takes_a_search(chats):
    from myai.assistant_base import _active_sessions

    saved = save()
    for owner, key, status in (('bob', saved['session_id'], 404), ('alice', 'fehlt', 404)):
        with pytest.raises(HTTPException) as refused:
            save(session_id=key, owner=owner)
        assert refused.value.status_code == status
    _active_sessions.add(saved['session_id'])
    try:
        with pytest.raises(HTTPException) as refused:
            save(session_id=saved['session_id'])
        assert refused.value.status_code == 409
    finally:
        _active_sessions.discard(saved['session_id'])


@pytest.mark.parametrize('text', ['', '   ', 'x' * 301, 'a\x00b', None, 7])
def test_unusable_words_are_refused(text):
    with pytest.raises(HTTPException):
        photo_chat._query(text)


def test_joined_emojis_are_words_like_others():
    for text in ('👩‍👩‍👧‍👦 am See', '🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f', '❤️'):
        assert photo_chat._query(text) == text
    with pytest.raises(HTTPException) as refused:
        photo_chat._query('a\x00b')
    assert 'unlesbar' in refused.value.detail
    with pytest.raises(HTTPException):
        photo_chat._query('links\u202erechts')


def test_the_first_real_question_names_the_chat(chats):
    key = save()['session_id']
    with chats.begin() as db:
        photo_chat.name_by_question(db, 'bob', key, 'Fremd')
        assert db.get(Session, key).name == 'Fotosuche'
        photo_chat.name_by_question(db, 'alice', key, 'Wie wird das Wetter? ' * 5)
        assert db.get(Session, key).name == ('Wie wird das Wetter? ' * 5)[:60]
        db.add(ChatMessage(id='q', session_id=key, role='user', content='Wie wird das Wetter?'))
        db.get(Session, key).name = 'Fotosuche'
    with chats.begin() as db:
        photo_chat.name_by_question(db, 'alice', key, 'Und morgen?')
        assert db.get(Session, key).name == 'Fotosuche', 'a name the person gave later stays'


def test_a_photo_search_is_nothing_foreign():
    from myai.memory_access import read_foreign
    from myai.web_addresses import brings_foreign, only_own_words, own_answer

    command = {'role': 'assistant', 'content': photo_chat.TEXT, 'metadata': {'photo_search': {'query': 'See'}}}
    asked = {
        'context_usage': {},
        'tool_events': [{'tool': 'search_photos', 'exit_code': 0, 'output': '3 Fotos gefunden.'}],
    }
    assert own_answer(asked) and not brings_foreign('search_photos', {'exit_code': 0})
    assert not read_foreign([command]) and only_own_words([command], [], 'Hallo')
    assert not own_answer({'photo_search': {}, 'web_sources': []})


# The tool --------------------------------------------------------------------------------------------------------


@pytest.fixture
def person():
    token = specialist_request.set({'owner': 'alice', 'active': True, 'mode': 'chat'})
    yield
    specialist_request.reset(token)


def run(query='Hund'):
    return photo_chat.tool(json.dumps({'query': query}), 'alice')


def photos(monkeypatch, *, total=0, folders=1, waiting=0, error=None):
    monkeypatch.setattr(index, 'status', lambda db, owner: {'folders': [{}] * folders, 'photos': folders})

    def found(db, owner, text, **options):
        if error:
            raise error
        return {'items': [{'key': 'f:1', 'name': 'Hund/geheim.jpg'}], 'total': total, 'waiting': waiting}

    monkeypatch.setattr(search, 'search', found)


def test_the_model_gets_the_number_and_nothing_else(person, monkeypatch):
    photos(monkeypatch, total=23)
    result = run()
    assert result['output'].startswith('23 Fotos gefunden.') and result['chat_cards'] == {
        'kind': 'photos',
        'query': 'Hund',
    }
    from myai.engine.agent_loop import _model_result

    given = json.dumps(_model_result('search_photos', result))
    assert 'geheim' not in given and 'f:1' not in given and 'chat_cards' not in given


@pytest.mark.parametrize(
    ('state', 'says'),
    [
        ({'total': 1}, '1 Foto gefunden'),
        ({'total': 0}, 'Keine passenden Fotos'),
        ({'total': 0, 'waiting': 5}, 'noch vorbereitet'),
        ({'folders': 0}, 'noch kein Fotoordner'),
        ({'error': model.ModelMissing('x')}, 'noch nicht eingerichtet'),
    ],
)
def test_it_says_honestly_why_there_is_nothing(person, monkeypatch, state, says):
    photos(monkeypatch, **state)
    result = run()
    assert result['exit_code'] == 0 and says in result['output']
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    asked = []

    def ask(sessions, owner, message):
        asked.append(message['text'])
        return {'ok': True, 'total': 2, 'waiting': 0}, None

    monkeypatch.setattr(device_photo_link, 'ask', ask)
    assert '2 Fotos gefunden' in run()['output'] and asked

    def away(*args):
        raise device_photo_link.Unreachable('unreachable')

    monkeypatch.setattr(device_photo_link, 'ask', away)
    assert 'nicht erreichbar' in run()['output']

    def busy(*args):
        raise device_photo_link.Unreachable('busy')

    for answer in (busy, lambda *args: ({'ok': False, 'error': 'busy'}, None)):
        monkeypatch.setattr(device_photo_link, 'ask', answer)
        output = run()['output']
        assert output.startswith('Der PC ist gerade beschäftigt. Frag gleich noch einmal. ')
        assert 'verbunden' not in output


def test_only_with_the_person_in_the_chat(person, monkeypatch):
    from myai import specialists
    from myai.schedules import running

    photos(monkeypatch, total=3)
    assert 'search_photos' in specialists.allowed_tools()
    token = running.set(True)
    try:
        assert 'search_photos' not in specialists.allowed_tools()
        assert run()['exit_code'] == 1
    finally:
        running.reset(token)


def test_a_failing_search_never_ends_the_turn(person, monkeypatch):
    photos(monkeypatch, error=RuntimeError('geheimer Pfad /home/x'))
    result = run()
    assert result['exit_code'] == 1 and 'geheim' not in result['error']


def test_the_route_refuses_strange_requests(monkeypatch):
    class Request:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    monkeypatch.setattr(photo_chat, '_owner', lambda request: 'alice')
    for body in (None, [], {'text': 'x', 'mehr': 1}, {'text': 'x', 'session_id': 5}, {'text': ''}):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(photo_chat.save_search(Request(body)))
        assert refused.value.status_code == 422
