"""O1 ST1: the person sees their name as typed; the sign-in name stays the lower-case owner key."""

import json

import pytest

from myai.base.auth import AuthManager


def test_display_name_keeps_the_typed_spelling(tmp_path):
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('  Petra ', 'Testpasswort1')
    assert 'petra' in auth.users
    assert auth.display_name('petra') == 'Petra'
    status = auth.status(auth.create_session('petra', 'Testpasswort1'))
    assert status['username'] == 'petra' and status['display_name'] == 'Petra'
    # The stored spelling survives a restart of the auth store.
    again = AuthManager(str(tmp_path / 'auth.json'))
    assert again.display_name('petra') == 'Petra'


def test_older_accounts_and_renames_show_a_consistent_name(tmp_path):
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1')
    assert auth.create_user('Anna-Lena', 'Testpasswort1')
    auth.users['anna-lena'].pop('display_name')
    assert auth.display_name('anna-lena') == 'anna-lena'
    assert auth.rename_user('anna-lena', 'Lena', 'admin')
    assert auth.display_name('lena') == 'Lena'
    # A spelling that no longer matches the sign-in name is never shown.
    auth.users['lena']['display_name'] = 'Jemand'
    assert auth.display_name('lena') == 'lena'


def test_control_and_direction_characters_never_become_a_name(tmp_path):
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1')
    for name in ('Pe‮tra', 'Pe\ntra', 'Pe\x00tra', 'Pe​tra'):
        assert not auth.create_user(name, 'Testpasswort1'), repr(name)
    assert auth.create_user('Lena', 'Testpasswort1')
    assert not auth.rename_user('lena', 'Le‮na', 'admin')
    assert not auth.set_display_name('lena', 'Le‮na', 'admin')
    assert auth.display_name('lena') == 'Lena'


def _client(auth):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.api.auth_routes import setup_auth_routes

    app = FastAPI()
    app.include_router(setup_auth_routes(auth))
    client = TestClient(app)
    client.cookies.set('odysseus_session', auth.create_session('admin', 'Testpasswort1'))
    return client


def test_renaming_only_the_spelling_changes_the_shown_name(tmp_path):
    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1')
    assert auth.create_user('lena', 'Testpasswort1')
    with _client(auth) as client:
        response = client.put('/api/auth/users/lena/rename', json={'username': 'Lena'})
    assert response.status_code == 200 and response.json()['username'] == 'lena'
    assert auth.display_name('lena') == 'Lena'
    assert AuthManager(str(tmp_path / 'auth.json')).display_name('lena') == 'Lena'
    # Another name is not a spelling: nothing changes.
    assert not auth.set_display_name('lena', 'Lene', 'admin')
    assert not auth.set_display_name('lena', 'LENA', 'lena'), 'only an admin renames'


def test_a_rolled_back_rename_keeps_the_old_spelling(tmp_path, monkeypatch):
    from myai.base import database

    auth = AuthManager(str(tmp_path / 'auth.json'))
    assert auth.setup('Admin', 'Testpasswort1')
    assert auth.create_user('Anna-Lena', 'Testpasswort1')

    def broken():
        raise RuntimeError('synthetic database failure')

    monkeypatch.setattr(database, 'SessionLocal', broken)
    with _client(auth) as client:
        response = client.put('/api/auth/users/anna-lena/rename', json={'username': 'Lena'})
    assert response.status_code == 500
    assert 'anna-lena' in auth.users and 'lena' not in auth.users
    assert auth.display_name('anna-lena') == 'Anna-Lena'


def test_the_first_account_of_a_profile_keeps_the_typed_spelling(tmp_path):
    from myai.app.profile_signin import begin, decode_account, new_account

    signin = new_account('  Petra ', 'Testpasswort1')
    assert signin.new_username == 'petra' and signin.shown_name == 'Petra'
    # The launcher hands the account over as JSON; the spelling survives that too.
    again = decode_account(json.dumps({'username': signin.shown_name, 'password': 'Testpasswort1'}))
    assert again.new_username == 'petra' and again.shown_name == 'Petra'
    auth = AuthManager(str(tmp_path / 'auth.json'))
    begin(auth, 'a' * 43, again)
    assert list(auth.users) == ['petra'] and auth.display_name('petra') == 'Petra'
    with pytest.raises(ValueError):
        new_account('Pe‮tra', 'Testpasswort1')
