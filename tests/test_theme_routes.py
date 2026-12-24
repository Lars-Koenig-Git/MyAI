"""Routes of the look customizer: owner isolation, reading and wishing without saving, apply → undo → reset, and
friendly German refusals. Everything runs against a real database through the real functions."""

import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import myai.base.database as core_database
from myai import theme_customizer as tc, theme_routes as routes

BASE = '/api/myai/assistant/theme'
SCRIPT = Path(__file__).resolve().parent.parent / 'myai' / 'web' / 'js' / 'myaiThemeWish.js'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "theme.sqlite"}')
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        tc.init_store(db)
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


class Person:
    name = 'alice'


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes._owner] = lambda: Person.name
    Person.name = 'alice'
    with TestClient(app) as test_client:
        yield test_client


def as_person(name):
    Person.name = name


def stored(database, owner):
    with database() as db:
        return tc.get_theme(db, owner), tc.can_undo(db, owner)


def test_read_gives_default_look_ready_for_the_page(client):
    answer = client.get(BASE + '/')
    assert answer.status_code == 200
    body = answer.json()
    assert body['theme'] == tc.DEFAULT_THEME
    assert body['can_undo'] is False
    assert set(body['css_vars']) == tc.ALLOWED_VARS
    assert body['layout'] == {'color_scheme': 'dark', 'density_class': None, 'font_scale': 1.0}
    assert set(body['presets']) == set(tc.PRESETS)
    assert client.get(BASE).json() == body  # with and without the trailing slash


def test_device_brightness_matters_for_mode_system(client, database):
    client.post(BASE + '/apply', json={'patch': {'mode': 'system'}})
    assert client.get(BASE, params={'dark': 'false'}).json()['layout']['color_scheme'] == 'light'
    assert client.get(BASE, params={'dark': 'true'}).json()['layout']['color_scheme'] == 'dark'


def test_preview_and_wish_never_save(client, database):
    preview = client.post(BASE + '/preview', json={'patch': {'radius': 'round', 'density': 'compact'}})
    assert preview.status_code == 200
    body = preview.json()
    assert body['theme']['radius'] == 'round'
    assert body['css_vars']['--radius-scale'] == '1.5'
    assert body['layout']['density_class'] == 'density-compact'
    assert body['summary']
    wish = client.post(BASE + '/wish', json={'text': 'etwas wärmer und runder'})
    assert wish.status_code == 200
    answer = wish.json()
    assert answer['patch']['surface_tone'] == 'warm'
    assert answer['preview']['radius'] == 'round'
    assert answer['css_vars']['--radius-scale'] == '1.5'
    assert answer['layout']['color_scheme'] == 'dark'
    assert 'Erst dann übernehme ich es' in answer['summary']
    assert stored(database, 'alice') == (tc.DEFAULT_THEME, False)
    with database() as db:
        assert db.get(tc.ThemeSetting, 'alice') is None  # not even a row


def test_wish_for_undo_and_reset_only_says_so(client):
    client.post(BASE + '/apply', json={'patch': {'radius': 'sharp'}})
    assert client.post(BASE + '/wish', json={'text': 'wie vorher'}).json()['action'] == 'undo'
    assert client.post(BASE + '/wish', json={'text': 'Standard'}).json()['action'] == 'reset'
    assert client.get(BASE).json()['theme']['radius'] == 'sharp'  # neither was carried out


def test_apply_undo_reset(client, database):
    first = client.post(BASE + '/apply', json={'patch': {'surface_tone': 'warm'}}).json()
    assert first['theme']['surface_tone'] == 'warm'
    assert first['can_undo'] is True
    assert first['css_vars']['--bg'] == tc.to_css_vars(first['theme'])['--bg']
    second = client.post(BASE + '/apply', json={'patch': {'density': 'spacious'}}).json()
    assert second['theme']['surface_tone'] == 'warm'  # fields left out stay
    assert second['layout']['density_class'] == 'density-spacious'
    undone = client.post(BASE + '/undo').json()
    assert undone['theme'] == first['theme']
    assert undone['can_undo'] is False
    nothing = client.post(BASE + '/undo')
    assert nothing.status_code == 422
    assert 'rückgängig' in nothing.json()['detail']
    reset = client.post(BASE + '/reset').json()
    assert reset['theme'] == tc.DEFAULT_THEME
    assert reset['can_undo'] is True  # the reset itself can be taken back
    back = client.post(BASE + '/undo').json()
    assert back['theme'] == first['theme']
    assert stored(database, 'alice')[0] == first['theme']


def test_reset_on_default_is_harmless(client):
    answer = client.post(BASE + '/reset').json()
    assert answer['theme'] == tc.DEFAULT_THEME
    assert answer['can_undo'] is False


def test_each_person_has_their_own_look(client, database):
    client.post(BASE + '/apply', json={'patch': {'accent': 'orange', 'radius': 'sharp'}})
    as_person('bob')
    assert client.get(BASE).json()['theme'] == tc.DEFAULT_THEME
    assert client.post(BASE + '/undo').status_code == 422  # alice's undo is not bob's
    client.post(BASE + '/apply', json={'patch': {'mode': 'light'}})
    client.post(BASE + '/reset')
    assert stored(database, 'bob')[0] == tc.DEFAULT_THEME
    as_person('alice')
    mine = client.get(BASE).json()
    assert mine['theme']['accent'] == 'orange'
    assert mine['theme']['mode'] == 'dark'
    assert mine['can_undo'] is True


def test_missing_login_is_refused(database):
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as anonymous:
        for method, path in (('get', ''), ('post', '/undo'), ('post', '/reset')):
            answer = getattr(anonymous, method)(BASE + path)
            assert answer.status_code in (401, 403), (path, answer.status_code)
    assert stored(database, 'alice') == (tc.DEFAULT_THEME, False)


@pytest.mark.parametrize('path', ['/preview', '/apply'])
def test_bad_values_are_refused_in_german_and_change_nothing(client, database, path):
    for patch in (
        {'accent': '#12345'},
        {'accent': 'javascript:alert(1)'},
        {'accent': '#zzzzzz'},
        {'radius': 'huge'},
        {'font_scale': 3},
        {'color': 'red'},
    ):
        answer = client.post(BASE + path, json={'patch': patch})
        assert answer.status_code == 422, patch
        detail = answer.json()['detail']
        assert isinstance(detail, str) and detail and 'Traceback' not in detail
        assert 'javascript' not in detail
    assert stored(database, 'alice') == (tc.DEFAULT_THEME, False)


@pytest.mark.parametrize('path', ['/preview', '/apply'])
def test_hard_to_read_colour_gives_a_readable_suggestion(client, database, path):
    answer = client.post(BASE + path, json={'patch': {'accent': '#101010'}})
    assert answer.status_code == 422
    body = answer.json()
    assert 'schwer zu erkennen' in body['detail']
    assert re.fullmatch(r'#[0-9a-f]{6}|[a-zäöüß]+', body['suggestion'])
    ok = client.post(BASE + path, json={'patch': {'accent': body['suggestion']}})
    assert ok.status_code == 200
    assert stored(database, 'alice')[0]['accent'] == (body['suggestion'] if path == '/apply' else 'türkis')


def test_wish_length_is_limited(client, database):
    assert client.post(BASE + '/wish', json={'text': 'a' * routes.MAX_WISH}).status_code == 200
    answer = client.post(BASE + '/wish', json={'text': 'a' * (routes.MAX_WISH + 1)})
    assert answer.status_code == 422
    assert 'zu lang' in answer.json()['detail']
    assert client.post(BASE + '/wish', json={'text': 5}).status_code == 422
    assert stored(database, 'alice') == (tc.DEFAULT_THEME, False)


def test_unknown_fields_in_the_body_are_refused(client):
    assert client.post(BASE + '/apply', json={'patch': {}, 'owner': 'bob'}).status_code == 422
    assert client.post(BASE + '/wish', json={'text': 'wärmer', 'owner': 'bob'}).status_code == 422


def test_frontend_helper_is_safe_by_construction():
    source = SCRIPT.read_text(encoding='utf-8')
    for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'eval(', 'cssText', 'setAttribute(\'style\''):
        assert forbidden not in source
    names = set(re.findall(r"'(--[a-z-]+)'", source))
    assert names == tc.ALLOWED_VARS
    for label in ('Übernehmen', 'Rückgängig', 'Abbrechen'):
        assert f"'{label}'" in source
