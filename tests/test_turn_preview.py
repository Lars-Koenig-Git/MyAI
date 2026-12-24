"""„Das bekommt das Modell zu lesen“ (page „Wissen und Verhalten“, myai.turn_preview): the same selection as a real message."""

import asyncio
import json

import pytest
from fastapi import HTTPException

import myai.assistant as assistant
from myai import about_me, turn_preview, upkeep
from myai.api import prefs_routes
from myai.base.database import CalendarCal, CalendarEvent, Document, EmailAccount, Note, Project
from test_assistant_credentials import database, request as bare_request  # noqa: F401
from test_context_memory_flow import _collect, _isolate, _messages, _session


def request(owner, body):
    result = bare_request(owner, body)
    result.headers = {}
    return result


VEGETARIAN = {'id': 'essen', 'owner': 'alice', 'text': 'Ist Vegetarier.'}


@pytest.fixture
def chat(database, monkeypatch, tmp_path):  # noqa: F811
    for table in (Project, Document, Note, CalendarCal, CalendarEvent, EmailAccount):
        table.__table__.create(database, checkfirst=True)
    memory_file = _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr('myai.engine.constants.DATA_DIR', str(tmp_path))
    record = _session('alice', 'chat')
    sent = []

    async def stream(candidates, messages, **kwargs):
        sent.append((messages, kwargs))
        yield 'data: {"delta":"Synthetische Antwort"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', stream)

    class Chat:
        saved = sent

        @staticmethod
        def remember(*entries):
            memory_file.write_text(json.dumps(entries), encoding='utf-8')

        @staticmethod
        def body(message, **context):
            return {
                'provider': 'openai',
                'model': 'gpt-4o',
                'base_url': record['base_url'],
                'session_id': 'chat',
                'message': message,
                'timezone': 'Europe/Berlin',
                'context': {'memories': True, 'skills': True, **context},
            }

        def preview(self, message, **context):
            return asyncio.run(turn_preview.preview(request('alice', self.body(message, **context))))

        def send(self, message, **context):
            _collect(asyncio.run(assistant.chat(request('alice', self.body(message, **context)))))
            return sent[-1][0]

    return Chat()


def _mine(text):
    about_me.change('alice', lambda state: state.update(mine={'text': text, 'at': upkeep.stamp()}))


def _switch(**values):
    prefs_routes._update_for_user('alice', lambda prefs: prefs.update(values), inherit_legacy=False)


def _names(result, **wanted):
    return [
        item['text'] if item['kind'] == 'mine' else item['name']
        for item in result['items']
        if all(item[key] == value for key, value in wanted.items())
    ]


def test_the_preview_shows_word_for_word_what_a_message_sends(chat):
    _mine('Bitte immer kurz antworten.')
    chat.remember(VEGETARIAN, *({'id': f'm{i}', 'owner': 'alice', 'text': f'Nummer {i}. ' * 30} for i in range(30)))
    _messages('chat', [('user', 'Frühere Frage'), ('assistant', 'Frühere Antwort')])
    before = json.dumps(assistant._history('alice', 'chat', include_metadata=True))
    shown = chat.preview('Was soll ich als Vegetarier kochen?')
    assert chat.saved == [] and json.dumps(assistant._history('alice', 'chat', include_metadata=True)) == before
    sent = chat.send('Was soll ich als Vegetarier kochen?')
    words = [part['text'] for part in shown['wording']]
    text = [turn_preview._text(message['content']).strip() for message in sent]
    # The time in the last message moves on; everything else is the same text in the same order.
    assert words[: len(text) - 1] == text[:-1]
    assert words[len(text) - 1].endswith('Was soll ich als Vegetarier kochen?')
    assert {'Ist Vegetarier.'} == set(_names(shown, fits=True)) and 'Bitte immer kurz antworten.' in _names(
        shown, fits=False
    )
    assert shown['left_out'].startswith('Nicht dabei: 30 andere Sätze über dich.')
    assert 'frühere Chats' in shown['lookups']
    assert 'synthetic-key' not in json.dumps(shown)
    assert [part['key'] for part in shown['locked']][:2] == ['guard', 'time'] and shown['locked'][-1]['key'] == 'tools'


def test_without_a_question_only_what_always_goes_along(chat):
    _mine('Bitte immer kurz antworten.')
    chat.remember(VEGETARIAN, *({'id': f'm{i}', 'owner': 'alice', 'text': f'Nummer {i}. ' * 30} for i in range(30)))
    shown = chat.preview('')
    assert _names(shown) == ['System-Prompt', 'Bitte immer kurz antworten.']
    assert shown['left_out'] == 'Nicht dabei: 31 Sätze über dich.'
    # A small memory goes along whole, with every question.
    chat.remember(VEGETARIAN)
    assert _names(chat.preview(''), kind='memory', fits=False) == ['Ist Vegetarier.']
    with pytest.raises(HTTPException):
        asyncio.run(assistant.chat(request('alice', chat.body(''))))


def test_pinned_memories_always_go_along(chat):
    many = [{'id': f'm{i}', 'owner': 'alice', 'text': f'Nummer {i}. ' * 30} for i in range(30)]
    pinned = {'id': 'fest', 'owner': 'alice', 'text': 'Das Auto steht in Garage 4.', 'pinned': True}
    others = [
        {**pinned, 'id': 'alt', 'text': 'Garage 3.', 'superseded_by': 'fest'},
        {**pinned, 'id': 'fremd', 'text': 'Garage 2.', 'owner': 'bob'},
        {**pinned, 'id': 'rolle', 'text': 'Garage 1.', 'character': 'Kapitän'},
    ]
    chat.remember(*many, pinned, *others)
    for question in ('', 'Wie wird das Wetter?', 'In welcher Garage steht das Auto?'):
        assert _names(chat.preview(question), kind='memory') == ['Das Auto steht in Garage 4.']
    assert _names(chat.preview('Garage?'), kind='memory', fits=False) == ['Das Auto steht in Garage 4.']
    assert 'Garage 4' in json.dumps(chat.send('Wie wird das Wetter?'))
    assert _names(chat.preview('Garage?', memories=False), kind='memory') == []
    about_me.change('alice', lambda state: state['quiet'].update(chat={'on': True, 'at': upkeep.stamp()}))
    assert _names(chat.preview('Garage?'), kind='memory') == []


def test_the_switches_of_the_page_hold_for_the_message_and_the_preview(chat):
    _mine('Bitte immer kurz antworten.')
    chat.remember(VEGETARIAN)
    _switch(memory_enabled=False, myai_previous_chats=False)
    shown = chat.preview('Was essen Vegetarier?', memories=False)
    assert _names(shown, side='you') == ['Bitte immer kurz antworten.']
    assert 'was MyAI sich gemerkt hat' in shown['left_out'] and 'frühere Chats' not in shown['lookups']
    assert 'search_chats' not in json.dumps(shown['wording'])
    _switch(memory_enabled=True)
    about_me.change('alice', lambda state: state['switches'].update(use={'on': False, 'at': upkeep.stamp()}))
    assert _names(chat.preview('Was essen Vegetarier?'), side='you') == ['Ist Vegetarier.']
    # „Nichts über mich mitgeben“ in this chat, whatever the menu of another window says.
    about_me.change('alice', lambda state: state['quiet'].update(chat={'on': True, 'at': upkeep.stamp()}))
    shown = chat.preview('Was essen Vegetarier?')
    assert _names(shown, side='you') == [] and shown['left_out'] == 'Abgestellt: alles über dich.'


def test_in_projects_only_with_the_switch(chat, monkeypatch):
    from datetime import datetime

    from myai.base.database import Session

    with assistant.SessionLocal.begin() as db:
        db.add(Project(id='umzug', owner='alice', name='Umzug', created_at=datetime.now(), updated_at=datetime.now()))
        db.get(Session, 'chat').folder = 'Umzug'
    monkeypatch.setattr('myai.context_sources.SessionLocal', assistant.SessionLocal)
    monkeypatch.setattr('myai.project_overview.overview_message', lambda *args: None)
    monkeypatch.setattr('myai.project_sheet.always_messages', lambda *args: ([], [], set()))
    monkeypatch.setattr('myai.project_sources.project_context', lambda *args, **kwargs: ([], []))
    chat.remember(VEGETARIAN)
    assert 'Ist Vegetarier.' in _names(chat.preview('Was essen Vegetarier?'))
    about_me.change('alice', lambda state: state['switches'].update(projects={'on': False, 'at': upkeep.stamp()}))
    shown = chat.preview('Was essen Vegetarier?')
    assert _names(shown, side='you') == ['Projekt „Umzug“']
    assert 'Vegetarier.' not in json.dumps(chat.send('Was essen Vegetarier?'), ensure_ascii=False)


def test_a_question_about_myai_needs_no_model(chat):
    assert chat.preview('Worauf hast du Zugriff?') == {'answers_itself': True}


def test_without_a_model_the_same_goes_along(chat):
    """Before a model is connected the page shows what a message would bring along, from the same preparation."""
    _mine('Ich wohne in Köln.')
    chat.remember(VEGETARIAN)

    def without(message):
        body = chat.body(message)
        return asyncio.run(
            turn_preview.preview(
                request(
                    'alice', {key: value for key, value in body.items() if key not in ('provider', 'model', 'base_url')}
                )
            )
        )

    for question in ('', 'Was essen Vegetarier?'):
        shown, usual = without(question), chat.preview(question)
        assert shown['no_model'] is True and usual['no_model'] is False
        assert shown['items'] == usual['items'] and shown['left_out'] == usual['left_out']
        assert shown['lookups'] == usual['lookups']
        assert [part['name'] for part in shown['wording']] == [part['name'] for part in usual['wording']]
        assert 'Ich wohne in Köln.' in json.dumps(shown['wording'], ensure_ascii=False)
    assert without('Worauf hast du Zugriff?') == {'answers_itself': True}
    assert not chat.saved, 'no model was asked'
    # A model without a provider is no request of the page.
    with pytest.raises(HTTPException) as refused:
        asyncio.run(turn_preview.preview(request('alice', {'model': 'gpt-4o', 'message': ''})))
    assert refused.value.status_code == 422
    # A real message still needs its model.
    with pytest.raises(HTTPException) as real:
        asyncio.run(assistant.chat(request('alice', {'message': 'Hallo', 'session_id': 'chat'})))
    assert real.value.status_code == 422


def test_only_the_person_themselves(chat):
    stranger = request('alice', chat.body('Hallo'))
    from myai.base.middleware import INTERNAL_TOOL_HEADER

    stranger.headers = {INTERNAL_TOOL_HEADER: 'x'}
    with pytest.raises(HTTPException) as refused:
        asyncio.run(turn_preview.preview(stranger))
    assert refused.value.status_code == 401
    with pytest.raises(HTTPException) as foreign:
        asyncio.run(turn_preview.preview(request('bob', chat.body('Hallo'))))
    assert foreign.value.status_code in (404, 409)
