"""Das Chat-Werkzeug ``suggest_theme``: nur eine Vorschau, nie gespeichert. Alles gegen eine echte Datenbank."""

import asyncio
import json

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from myai import theme_customizer as tc, theme_tool

OWNER = 'lea'


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}')
    make = sessionmaker(bind=engine)
    with make() as session:
        tc.init_store(session)
        session.commit()
    return make


@pytest.fixture
def db(sessions):
    """A session that notes every statement which would change something."""
    engine = create_engine(sessions.kw['bind'].url)  # its own, so that only its statements are noted
    with sessionmaker(bind=engine)() as session:
        writes = []

        def note(_conn, _cursor, statement, *_):
            if not statement.lstrip().upper().startswith(('SELECT', 'PRAGMA')):
                writes.append(statement)

        event.listen(engine, 'before_cursor_execute', note)
        yield session
        assert writes == []
        assert not session.new and not session.dirty and not session.deleted


def stored(sessions, *changes):
    with sessions() as session, session.begin():
        for change in changes:
            tc.apply_theme(session, OWNER, change)


def suggest(db, **kwargs):
    return theme_tool.handle_suggest_theme(db, OWNER, **kwargs)


def test_wish_proposes_in_german_and_stores_nothing(db):
    result = suggest(db, wish_text='etwas wärmer und kompakter')
    assert result['ok'] and result['action'] is None and result['can_undo'] is False
    assert result['patch'] == {'surface_tone': 'warm', 'density': 'compact'}
    assert result['summary'].startswith('Ich würde warme Flächen und kompaktere Abstände einstellen.')
    assert result['css_vars']['--bg'] == '#221d19'
    assert result['layout']['density_class'] == 'density-compact'
    assert tc.get_theme(db, OWNER) == tc.DEFAULT_THEME


def test_patch_builds_on_the_saved_look(sessions, db):
    stored(sessions, {'surface_tone': 'warm'})
    result = suggest(db, patch={'accent': 'Blau', 'mode': 'system'}, prefers_dark=False)
    assert result['patch'] == {'accent': 'blau', 'mode': 'system'}
    assert result['summary'].startswith('Ich würde ') and 'die Hauptfarbe Blau' in result['summary']
    assert result['css_vars']['--bg'] == '#f3eee7'
    assert result['layout']['color_scheme'] == 'light'
    assert suggest(db, patch={'surface_tone': 'warm'})['summary'] == 'Das ist schon so eingestellt.'


def test_hard_to_read_colour_is_refused_with_a_readable_one(db):
    result = suggest(db, patch={'accent': '#101010'})
    assert result['ok'] is False and 'schwer zu erkennen' in result['error']
    assert set(result) == {'ok', 'error', 'suggestion'}
    assert suggest(db, patch={'accent': result['suggestion']})['ok']


@pytest.mark.parametrize('patch', [{'css': 'body{}'}, {'accent': 'url(x)'}, {'mode': 'neon'}, 'dark', ['mode']])
def test_unknown_or_unsafe_patch_is_refused_without_echo(db, patch):
    result = suggest(db, patch=patch)
    assert result['ok'] is False and 'suggestion' not in result
    assert not any(word in result['error'] for word in ('body', 'url(', 'neon'))


def test_wish_length_and_empty_input(db):
    assert suggest(db, wish_text='blau ' + 'a' * 295)['ok']
    assert 'höchstens 300 Zeichen' in suggest(db, wish_text='a' * 301)['error']
    assert 'höchstens 300 Zeichen' in suggest(db, wish_text='a' * 301, patch={'mode': 'light'})['error']
    for kwargs in ({}, {'wish_text': '  '}, {'patch': {}}, {'wish_text': 7}):
        assert suggest(db, **kwargs)['ok'] is False


def test_undo_and_reset_are_only_proposed(sessions, db):
    assert suggest(db, wish_text='wie vorher')['error'] == 'Es gibt nichts, was sich rückgängig machen lässt.'
    stored(sessions, {'surface_tone': 'warm'})
    undo = suggest(db, wish_text='wie vorher')
    assert undo['action'] == 'undo' and undo['patch'] == {} and undo['can_undo']
    reset = suggest(db, wish_text='zurücksetzen')
    assert reset['action'] == 'reset' and reset['patch'] == {'surface_tone': 'cool'}
    assert tc.get_theme(db, OWNER)['surface_tone'] == 'warm'


def test_tool_call_from_the_agent_loop(sessions, monkeypatch):
    from myai.base import database

    monkeypatch.setattr(database, 'SessionLocal', sessions)

    def call(content):
        return asyncio.run(theme_tool.tool(content, OWNER))

    done = call(json.dumps({'wish_text': 'heller'}))
    assert done['exit_code'] == 0 and done['theme_preview']['patch'] == {'mode': 'light'}
    assert 'noch nichts gespeichert' in done['output']
    assert 'Lesbar wäre #' in call(json.dumps({'patch': {'accent': '#101010'}}))['error']
    for bad in ('kein json', '[]', json.dumps({'owner': 'max'})):
        assert call(bad)['exit_code'] == 1
    with sessions() as session:
        assert session.query(tc.ThemeSetting).count() == 0


def test_schema_follows_the_tool_contract():
    function = theme_tool.SCHEMA['function']
    assert theme_tool.SCHEMA['type'] == 'function' and function['name'] == 'suggest_theme'
    assert 'Speichert NIE' in function['description'] and '„Übernehmen“' in function['description']
    assert set(function['parameters']['properties']['patch']['properties']) == set(tc.FIELDS)
