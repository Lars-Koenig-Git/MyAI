"""CA2b: was gelöscht ist, steht nicht mehr in der Datenbankdatei – auch nicht im Suchindex."""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401  only the established synthetic import setup
from assistant_patch import patch_assistant
import myai.assistant as assistant
import myai.base.database as database
from myai import chat_delete
from myai.base.database import Base, ChatMessage, ChatMessageVersion, Session

SID = 'storage-chat'
WORD, VERSION_WORD, KEPT = 'Zitronenfalterwort', 'Fassungsgeheimnis', 'Bleibewort'
START = datetime(2026, 12, 1, 9)


def _cipher_library(path):
    """The library the protected database uses, here without a key so that the file can be read."""
    cipher = pytest.importorskip('sqlcipher3').dbapi2

    def connect():
        connection = cipher.connect(str(path), check_same_thread=False)
        # The settings of myai.app.brain_database._connect, without the key.
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA secure_delete = ON')
        return connection

    return create_engine('sqlite:///' + str(path), module=cipher, creator=connect)


@pytest.fixture
def store(tmp_path, monkeypatch, request):
    path = tmp_path / 'storage.db'
    engine = _cipher_library(path) if request.param == 'cipher library' else create_engine('sqlite:///' + str(path))
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, 'engine', engine)
    # The search index as the application creates it at start.
    database._migrate_chat_messages_fts()
    sessions = sessionmaker(bind=engine)
    patch_assistant(monkeypatch, 'SessionLocal', sessions)
    with sessions.begin() as db:
        db.add(Session(id=SID, owner='alice', name='Speicher', model='synthetic', endpoint_url='', mode='chat'))
        db.flush()
        turns = [(f'Frage {n} {KEPT}', f'Antwort {n} {KEPT} ' + 'Füllsatz. ' * 40) for n in range(1, 30)]
        turns.insert(14, (f'Mein {WORD} bleibt geheim', f'Antwort zum {WORD}. ' * 30))
        for number, (question, answer) in enumerate(turns):
            for offset, (role, content) in enumerate((('user', question), ('assistant', answer))):
                db.add(
                    ChatMessage(
                        id=f'{role[0]}{number}',
                        session_id=SID,
                        role=role,
                        content=content,
                        timestamp=START + timedelta(minutes=2 * number + offset),
                    )
                )
        earlier = [
            {
                'id': 'earlier-question',
                'role': 'user',
                'content': f'Mein {VERSION_WORD} stand hier zuerst',
                'metadata': None,
                'timestamp': (START + timedelta(minutes=28)).isoformat(),
            }
        ]
        # Another version of the question that will be deleted: it hangs at the answer before it.
        db.add(
            ChatMessageVersion(id='earlier', session_id=SID, parent_id='a13', position=1, messages=json.dumps(earlier))
        )
    yield path, engine, sessions
    engine.dispose()


def _in_file(path, engine, word):
    """Whether any file of the database still holds the word, in any spelling."""
    engine.dispose()
    raw = b''.join(item.read_bytes() for item in sorted(path.parent.glob(path.name + '*')))
    return word.lower().encode() in raw.lower()


def _found(sessions, word):
    with sessions() as db:
        return db.execute(
            text('SELECT count(*) FROM chat_messages_fts WHERE chat_messages_fts MATCH :word'), {'word': word}
        ).scalar()


def _index_overwrites(sessions):
    with sessions() as db:
        return db.execute(text("SELECT v FROM chat_messages_fts_config WHERE k = 'secure-delete'")).scalar()


def _as_older_sqlite(sessions):
    """SQLite before 3.42 cannot let the index overwrite: the same state, set by hand."""
    with sessions.begin() as db:
        db.execute(text("INSERT INTO chat_messages_fts(chat_messages_fts, rank) VALUES('secure-delete', 0)"))
    assert not _index_overwrites(sessions)


@pytest.mark.parametrize('store', ['sqlite', 'cipher library'], indirect=True)
@pytest.mark.parametrize('older', [False, True], ids=['index overwrites', 'index written anew'])
def test_the_deleted_words_are_in_no_byte_of_the_database_file(store, older):
    path, engine, sessions = store
    with sessions() as db:
        assert db.execute(text('PRAGMA secure_delete')).scalar() == 1
    if older:
        _as_older_sqlite(sessions)
    else:
        assert _index_overwrites(sessions) == 1
    assert _in_file(path, engine, WORD) and _in_file(path, engine, VERSION_WORD) and _found(sessions, WORD) == 2

    assert chat_delete.delete('alice', SID, 'a14')['kind'] == 'pair'

    assert _found(sessions, WORD) == 0 and _found(sessions, KEPT) == 58
    assert not _in_file(path, engine, WORD)
    assert not _in_file(path, engine, VERSION_WORD)
    assert _in_file(path, engine, KEPT)
    with sessions() as db:
        assert db.execute(text('PRAGMA integrity_check')).scalar() == 'ok'
        assert db.execute(text("INSERT INTO chat_messages_fts(chat_messages_fts) VALUES('integrity-check')")).rowcount


@pytest.mark.parametrize('store', ['sqlite'], indirect=True)
def test_without_the_extra_step_the_search_index_would_keep_the_word(store, monkeypatch):
    """The control: this is what the file check above has to catch."""
    path, engine, sessions = store
    _as_older_sqlite(sessions)
    monkeypatch.setattr(chat_delete, '_scrub_search_index', lambda db: None)
    chat_delete.delete('alice', SID, 'a14')
    assert _found(sessions, WORD) == 0
    assert _in_file(path, engine, WORD)


def test_the_protected_database_overwrites_what_it_deletes(tmp_path, monkeypatch):
    """SQLCipher leaves this off by default; its file is encrypted, so only the setting can be read."""
    pytest.importorskip('sqlcipher3')
    from myai.app import brain_database

    cipher, opener, _ = brain_database.unlock(tmp_path, 'Synthetic local profile password', create=True)
    path = tmp_path / brain_database.DB_NAME
    engine = create_engine('sqlite:///' + str(path), module=cipher, creator=lambda: opener(path))
    try:
        Base.metadata.create_all(engine)
        monkeypatch.setattr(database, 'engine', engine)
        database._migrate_chat_messages_fts()
        sessions = sessionmaker(bind=engine)
        with sessions() as db:
            assert db.execute(text('PRAGMA secure_delete')).scalar() == 1
        assert _index_overwrites(sessions) == 1
        assert path.read_bytes()[:16] != b'SQLite format 3\0'
    finally:
        engine.dispose()
