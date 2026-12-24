"""Every request in a chat starts like the one before, so that the provider reads that start from its cache."""

import asyncio
import json
from datetime import datetime as real_datetime, timezone

import pytest

import myai.engine.agent_loop as loop
from myai.engine import llm_core, user_time
from test_assistant_credentials import database, save  # noqa: F401 - fixture
from test_context_memory_flow import _isolate
from test_parallel_chats import ask, saved

NOTES = '[Von MyAI, nicht von der Person geschrieben:]'


@pytest.fixture
def sent(monkeypatch, tmp_path, database):  # noqa: F811 - fixture
    """What goes to the provider: the messages with the one system message, and the tools."""
    _isolate(monkeypatch, tmp_path)
    requests = []

    async def model(candidates, messages, **kwargs):
        sanitized = llm_core._sanitize_llm_messages(messages)
        requests.append((llm_core._one_system_message(sanitized), json.dumps(kwargs.get('tools'))))
        yield 'data: ' + json.dumps({'delta': f'Antwort {len(requests)}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    return requests


def at(monkeypatch, hour, minute, day=10):
    class Clock(real_datetime):
        @classmethod
        def now(cls, tz=None):
            moment = real_datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(user_time, 'datetime', Clock)


@pytest.mark.parametrize('second', ['Und übermorgen?', 'Nutz die Arbeitsweise und merke sie dir als neue Arbeitsweise'])
def test_the_next_minute_changes_nothing_before_the_new_message(sent, monkeypatch, second):
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    fields = {'timezone': 'Europe/Berlin', 'context': {'web': True}}
    at(monkeypatch, 9, 12)
    first_events = asyncio.run(ask('Was steht morgen an?', **fields))
    at(monkeypatch, 10, 47, day=11)
    asyncio.run(ask(second, session_id=saved(first_events), **fields))

    (first, first_tools), (then, then_tools) = sent
    assert first_tools == then_tools and first_tools != 'null'
    # Alike: the one system message, and everything up to the message that is new in each request.
    assert [item['role'] for item in first].count('system') == 1 and first[0]['role'] == 'system'
    assert then[: len(first) - 1] == first[:-1]
    assert [item['role'] for item in then[len(first) - 1 :]] == ['user', 'assistant', 'user']
    assert then[len(first) - 1]['content'] == 'Was steht morgen an?'
    # The time still reaches the model, right before the words of the person.
    for request, clock, words in ((first, '10:12', 'Was steht morgen an?'), (then, '11:47', second)):
        newest = request[-1]['content']
        assert newest.startswith(NOTES) and newest.endswith('[Nachricht der Person:]\n' + words)
        assert 'Heute ist ' in newest and clock in newest.replace(' Uhr', '')
        assert 'Heute ist ' not in json.dumps(request[:-1])


def test_the_time_stands_before_the_words_of_a_message_with_pictures_too():
    picture = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,eA=='}}
    words = {'type': 'text', 'text': 'Was ist das?'}
    messages = [{'role': 'user', 'content': [words, picture]}]
    (message,) = loop._with_turn_notes(messages, ['Zeit'])
    assert message['content'][1:] == [words, picture] and message['content'][0]['text'].startswith(NOTES)
    assert messages == [{'role': 'user', 'content': [words, picture]}]
    # Without a message of the person the notes stand for themselves.
    assert loop._with_turn_notes([], ['Zeit']) == [{'role': 'user', 'content': NOTES + '\nZeit'}]
