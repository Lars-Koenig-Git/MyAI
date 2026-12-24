"""Synthetic draft storage, authorization, scope and revision checks."""

import json
import re

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # set up the synthetic import settings
from myai.base.database import Session as ChatSession
from myai.app import composer_drafts as drafts


def test_drafts_are_owner_bound_and_compare_and_swap(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}')

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _record):
        connection.execute('PRAGMA foreign_keys=ON')

    ChatSession.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        drafts.init_store(db)
        for ident, owner, name, mode in [
            ('normal', 'alice', 'Chat', 'chat'),
            ('research', 'alice', 'Research', 'research'),
            ('private', 'alice', ' Incognito ', 'chat'),
            ('foreign', 'bob', 'Chat', 'chat'),
        ]:
            db.add(ChatSession(id=ident, owner=owner, name=name, mode=mode, model='m', endpoint_url=''))
    monkeypatch.setattr(drafts, 'SessionLocal', sessions)

    class Auth:
        def get_username_for_token(self, token):
            return {'alice-token': 'alice', 'bob-token': 'bob'}.get(token)

    app = FastAPI()
    app.state.auth_manager = Auth()
    app.include_router(drafts.router)

    def owner(request: Request):
        return request.headers.get('X-Owner', '')

    app.dependency_overrides[drafts._owner] = owner
    path = '/api/myai/assistant/composer-draft'
    alice = TestClient(app, headers={'X-Owner': 'alice'}, cookies={'odysseus_session': 'alice-token'})
    bob = TestClient(app, headers={'X-Owner': 'bob'}, cookies={'odysseus_session': 'bob-token'})
    denied = TestClient(app, headers={'X-Owner': 'alice'})

    def put(client, text, revision=None, session=None, **ordering):
        return client.put(path, json={'session_id': session, 'text': text, 'expected_revision': revision, **ordering})

    wrong_cookie = TestClient(app, headers={'X-Owner': 'alice'}, cookies={'odysseus_session': 'bob-token'})
    assert wrong_cookie.get(path).status_code == 401
    assert denied.get(path).status_code == 401
    assert denied.put(path, json={}).status_code == 401
    assert alice.get(path).json() == {'text': '', 'revision': None}
    first = put(alice, 'ungesendet').json()
    assert re.fullmatch('[0-9a-f]{32}', first['revision'])
    assert bob.get(path).json() == {'text': '', 'revision': None}
    assert put(alice, 'alt').status_code == 409
    clear = put(alice, '', first['revision']).json()
    assert clear['revision'] != first['revision']
    assert put(alice, 'spät', first['revision']).status_code == 409
    assert alice.get(path).json() == clear
    for invalid in ('private', 'foreign', 'missing'):
        assert alice.get(path, params={'session_id': invalid}).status_code == 404
        assert put(alice, 'x', session=invalid).status_code == 404
    for valid in ('normal', 'research'):
        result = put(alice, valid, session=valid)
        assert result.status_code == 200
        assert alice.get(path, params={'session_id': valid}).json() == result.json()
    mail = {
        'account': 'mail-' + 'a' * 64,
        'to': 'example@example.test',
        'cc': '',
        'bcc': '',
        'subject': 'Unsent mail',
        'body': 'Mail draft marker',
    }
    mail_scope = {'kind': 'mail', 'session_id': 'normal'}
    write = {'session_id': 'normal', 'text': json.dumps(mail), 'expected_revision': None}
    stored_mail = alice.put(path, params={'kind': 'mail'}, json=write)
    assert stored_mail.status_code == 200
    assert alice.get(path, params=mail_scope).json() == stored_mail.json()
    assert alice.get(path, params={'session_id': 'normal'}).json()['text'] == 'normal'
    assert bob.get(path, params=mail_scope).status_code == 404
    assert alice.put(path, params={'kind': 'mail'}, json=write).status_code == 409
    mail_with_send = {**mail, 'send_approval_id': 'a' * 32}
    recovered = alice.put(
        path,
        params={'kind': 'mail'},
        json={**write, 'text': json.dumps(mail_with_send), 'expected_revision': stored_mail.json()['revision']},
    )
    assert recovered.status_code == 200
    assert json.loads(alice.get(path, params=mail_scope).json()['text']) == mail_with_send
    invalid_send = {**mail, 'send_approval_id': 'https://example.test/foreign'}
    assert alice.put(path, params={'kind': 'mail'}, json={**write, 'text': json.dumps(invalid_send)}).status_code == 422
    invalid = {**mail, 'attachments': ['wrong-scope']}
    assert alice.put(path, params={'kind': 'mail'}, json={**write, 'text': json.dumps(invalid)}).status_code == 422
    # The mail area keeps its own draft (U5 Nr. 36), also a reply to a mail; it belongs to no chat.
    reply = {**mail, 'reply': {'message_id': 'synthetic-mail', 'all': True, 'label': 'Klara', 'subject': 'Termin'}}
    mailbox = alice.put(path, params={'kind': 'mailbox'}, json={**write, 'session_id': None, 'text': json.dumps(reply)})
    assert mailbox.status_code == 200
    assert json.loads(alice.get(path, params={'kind': 'mailbox'}).json()['text']) == reply
    assert alice.get(path, params={'kind': 'mail'}).json() == {'text': '', 'revision': None}
    assert bob.get(path, params={'kind': 'mailbox'}).json() == {'text': '', 'revision': None}
    assert alice.get(path, params={'kind': 'mailbox', 'session_id': 'normal'}).status_code == 404
    # A forward keeps its quote apart from the own text and remembers the files to attach again.
    forward = {
        **mail,
        'mode': 'forward',
        'quote': '\n\n---------- Weitergeleitete Nachricht ----------\nAlt',
        'attachment_names': ['Plan.pdf'],
    }
    forward_write = {
        **write,
        'session_id': None,
        'text': json.dumps(forward),
        'expected_revision': mailbox.json()['revision'],
    }
    assert alice.put(path, params={'kind': 'mailbox'}, json=forward_write).status_code == 200
    assert json.loads(alice.get(path, params={'kind': 'mailbox'}).json()['text']) == forward
    for wrong_extra in ({'mode': 'send'}, {'attachment_names': ['']}, {'attachment_names': ['a'] * 9}, {'quote': 1}):
        text = json.dumps({**mail, **wrong_extra})
        assert (
            alice.put(path, params={'kind': 'mailbox'}, json={**write, 'session_id': None, 'text': text}).status_code
            == 422
        )
    for wrong in (
        {'message_id': '', 'all': False, 'label': '', 'subject': ''},
        {'message_id': 'x', 'all': 'yes', 'label': '', 'subject': ''},
        {'message_id': 'x', 'all': False, 'label': '', 'subject': '', 'to': 'x'},
    ):
        text = json.dumps({**mail, 'reply': wrong})
        assert (
            alice.put(path, params={'kind': 'mailbox'}, json={**write, 'session_id': None, 'text': text}).status_code
            == 422
        )
    # Longer than one message (20 000), so a long paste survives a reload until it is attached.
    assert put(alice, 'ü' * 100000, clear['revision']).status_code == 200
    assert put(alice, 'a' * 100001).status_code == 422
    assert put(alice, 'a', 'F' * 32).status_code == 422
    assert put(alice, 'a', writer='a' * 32).status_code == 422
    assert put(alice, 'a', writer='a' * 32, sequence=True).status_code == 422
    stored = alice.get(path, params={'session_id': 'research'}).json()
    first_writer = {'session': 'research', 'writer': 'a' * 32}
    kept = put(alice, 'latest', stored['revision'], sequence=2, **first_writer)
    assert kept.status_code == 200
    assert put(alice, 'delayed', stored['revision'], sequence=1, **first_writer).status_code == 409
    newer = put(alice, 'pagehide', stored['revision'], sequence=3, **first_writer)
    assert newer.status_code == 200
    other = put(alice, 'other tab', newer.json()['revision'], session='research', writer='b' * 32, sequence=1)
    assert other.status_code == 200
    assert put(alice, 'stale tab', newer.json()['revision'], sequence=4, **first_writer).status_code == 409
    new_chat = {'session': 'normal', 'writer': 'c' * 32}
    assert put(alice, 'duplicate', sequence=1, **new_chat).status_code == 409
    assert alice.put(path, content=b' ' * 524289).status_code == 413
    with sessions.begin() as db:
        db.execute(delete(ChatSession).where(ChatSession.id == 'normal'))
    with sessions() as db:
        assert db.get(drafts.ComposerDraft, ('alice', 'session:normal')) is None
        assert db.get(drafts.ComposerDraft, ('alice', 'mail:session:normal')) is None
        assert (
            db.scalar(select(drafts.ComposerDraft).where(drafts.ComposerDraft.scope == 'session:research')) is not None
        )
    engine.dispose()


def test_draft_uses_protected_database(tmp_path):
    import pytest

    cipher = pytest.importorskip('sqlcipher3')
    from myai.app.brain_database import _connect

    path = tmp_path / 'encrypted.db'
    key = bytes(range(32))
    engine = create_engine('sqlite://', creator=lambda: _connect(path, cipher=cipher, key=key, create=True))
    ChatSession.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        drafts.init_store(db)
        db.add(
            drafts.ComposerDraft(
                owner='alice', scope='new', session_id=None, text='synthetic confidential draft', revision='a' * 32
            )
        )
    engine.dispose()
    assert b'synthetic confidential draft' not in path.read_bytes()
    engine = create_engine('sqlite://', creator=lambda: _connect(path, cipher=cipher, key=key))
    with sessionmaker(bind=engine)() as db:
        assert db.get(drafts.ComposerDraft, ('alice', 'new')).text == 'synthetic confidential draft'
    engine.dispose()
