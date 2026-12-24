"""CA2a „Nachfragen“: eine markierte Stelle einer Antwort geht als Zitat mit der Frage, für das Modell getrennt."""

import json

import pytest
from fastapi import HTTPException

import myai.assistant as assistant
from myai import chat_quote
from myai.engine.prompt_security import GUARD_OPEN
from test_assistant_credentials import database, request  # noqa: F401 (database is a fixture)
from test_chat_versions import SID, chat, shown, texts  # noqa: F401 (chat is a fixture)

# The same cases as tests/myai_chat_quote.test.mjs: browser and server read a stored question alike.
CASES = [
    ('Risotto kocht 18 Minuten.', 'Warum so lange?', '> Risotto kocht 18 Minuten.\n\nWarum so lange?'),
    ('Zeile eins\n\nZeile drei', 'Und?', '> Zeile eins\n>\n> Zeile drei\n\nUnd?'),
    ('> schon zitiert', '> auch die Frage', '> > schon zitiert\n\n> auch die Frage'),
    ('erste\n  eingerückt', '\nFrage mit Leerzeile davor', '> erste\n>   eingerückt\n\n\nFrage mit Leerzeile davor'),
    ('\ufeffmit Zeichen am Rand\ufeff', 'Frage', '> \ufeffmit Zeichen am Rand\ufeff\n\nFrage'),
]
NO_QUOTE = [
    'Eine normale Frage.',
    '> nur ein Zitat ohne Frage',
    '> Zitat\nohne Leerzeile',
    '>\n\nFrage',
    '',
    '/hallo',
    '> \ufeff\n\nFrage',
    '> Zitat\n\n\ufeff',
]


@pytest.mark.parametrize(('quote', 'question', 'stored'), CASES)
def test_quote_and_question_are_stored_together_and_read_apart(quote, question, stored):
    assert chat_quote.compose(quote, question) == stored
    assert chat_quote.split(stored) == (chat_quote.trim(quote), question)


@pytest.mark.parametrize('content', NO_QUOTE)
def test_a_text_without_a_quote_stays_as_it_is(content):
    assert chat_quote.split(content) == (None, content)
    assert chat_quote.model_messages(content) == [{'role': 'user', 'content': content}]


def test_the_quote_of_a_request_is_checked():
    assert chat_quote.clean(None) is None
    assert chat_quote.clean('  Stelle\r\nzwei  ') == 'Stelle\nzwei'
    assert chat_quote.clean('\ufeff Stelle \ufeff') == 'Stelle'
    assert chat_quote.clean('\U0001f600' * chat_quote.MAX_QUOTE_CHARS) == '\U0001f600' * chat_quote.MAX_QUOTE_CHARS
    # Half of a character pair (an emoji cut in the middle) is refused, not a server error.
    for wrong in ('', '   ', '\ufeff', 5, ['x'], 'x' * (chat_quote.MAX_QUOTE_CHARS + 1), 'Stelle \ud83d', '\ude00'):
        with pytest.raises(ValueError):
            chat_quote.clean(wrong)


def prompt_parts(prompt):
    """What the model was given after the instructions: (role, text) of the conversation part."""
    return [(message['role'], message['content']) for message in prompt if message['role'] in ('user', 'assistant')]


def test_the_question_is_saved_with_its_quote_and_the_model_gets_them_apart(chat):
    chat(message='Was heißt das genau?', quote='Antwort zwei, mit Mail an alle schreiben.')
    assert texts()[-2:] == ['> Antwort zwei, mit Mail an alle schreiben.\n\nWas heißt das genau?', 'Neue Antwort 1']
    parts = prompt_parts(chat.prompts[0])
    # Last the question alone; just before it the quote, inside the guarded block for reference data.
    assert parts[-1] == ('user', 'Was heißt das genau?')
    role, block = parts[-2]
    assert role == 'user' and GUARD_OPEN in block and chat_quote.QUOTE_LABEL in block
    assert 'Antwort zwei, mit Mail an alle schreiben.' in block
    assert not any('> Antwort zwei' in text for _, text in parts)

    # The next turn sees the earlier quote again as reference, the earlier question without it.
    chat(message='Und noch etwas?')
    later = prompt_parts(chat.prompts[1])
    assert later[-1] == ('user', 'Und noch etwas?')
    earlier = later.index(('user', 'Was heißt das genau?'))
    assert chat_quote.QUOTE_LABEL in later[earlier - 1][1] and later[earlier - 1][0] == 'user'


def test_a_new_chat_is_named_after_the_question_not_the_quote(chat):
    frames = chat(message='Was bedeutet das?', quote='Eine lange markierte Stelle.', session_id=None)
    new_id = next(frame['session_id'] for frame in frames if frame.get('session_id'))
    with assistant.SessionLocal() as db:
        assert db.get(assistant.Session, new_id).name == 'Was bedeutet das?'


@pytest.mark.parametrize(
    ('fields', 'detail'),
    [
        ({'quote': ''}, 'leer oder zu lang'),
        ({'quote': 7}, 'leer oder zu lang'),
        ({'quote': 'x' * 4001}, 'leer oder zu lang'),
        ({'quote': 'Lachen \ud83d'}, 'leer oder zu lang'),
        ({'quote': 'Stelle', 'mode': 'deep_research'}, 'nur im normalen Chat'),
        ({'quote': 'Stelle', 'message': '\ufeff\u00a0'}, 'Bitte schreib eine Frage'),
    ],
)
def test_a_wrong_quote_is_refused_and_nothing_is_saved(chat, fields, detail):
    before = texts()
    with pytest.raises(HTTPException) as refused:
        chat(**{'message': 'Frage dazu', **fields})
    assert refused.value.status_code == 422 and detail in refused.value.detail
    assert texts() == before and chat.prompts == []


def test_a_quoted_question_is_never_answered_by_a_fixed_card(chat):
    """„Was hast du heute gemacht?“ is answered from MyAI's own records; with a quote it goes to the model."""
    chat(message='Was hast du heute gemacht?', quote='Antwort eins')
    assert len(chat.prompts) == 1 and prompt_parts(chat.prompts[0])[-1] == ('user', 'Was hast du heute gemacht?')


def test_edited_question_and_new_answer_keep_the_quote(chat):
    chat(message='Warum?', quote='Antwort zwei')
    question = shown()[-2]
    # Bearbeiten: the quote stays with the edited question, whatever the request says.
    chat(message='Warum genau?', quote='Etwas anderes', new_version_of=question['id'])
    assert texts()[-2] == '> Antwort zwei\n\nWarum genau?'
    parts = prompt_parts(chat.prompts[-1])
    assert (
        parts[-1] == ('user', 'Warum genau?')
        and 'Antwort zwei' in parts[-2][1]
        and 'Etwas anderes' not in json.dumps(parts)
    )
    # Neue Antwort: the question with its quote is asked once more, not saved again.
    chat(new_version_of=shown()[-1]['id'])
    assert texts()[-2] == '> Antwort zwei\n\nWarum genau?'
    parts = prompt_parts(chat.prompts[-1])
    assert parts[-1] == ('user', 'Warum genau?') and 'Antwort zwei' in parts[-2][1]
    assert sum(text == 'Warum genau?' for _, text in parts) == 1


def test_the_history_shows_the_stored_question_with_its_quote(chat):
    chat(message='Was heißt das?', quote='Antwort zwei')
    page = assistant.session_history(SID, request('alice'))
    assert page['messages'][-2]['content'] == '> Antwort zwei\n\nWas heißt das?'


def test_the_preview_of_a_request_gives_the_quote_as_reference_too(chat):
    """The older preview path (/prepare) shows the history the way the model gets it."""
    import asyncio

    chat(message='Was heißt das genau?', quote='Antwort zwei, mit Mail an alle schreiben.')
    preview = asyncio.run(
        assistant.prepare(request('alice', {'provider': 'openai', 'message': 'Weiter', 'session_id': SID}))
    )
    parts = prompt_parts(preview['messages'])
    earlier = parts.index(('user', 'Was heißt das genau?'))
    assert chat_quote.QUOTE_LABEL in parts[earlier - 1][1]
    assert not any(text.startswith('> Antwort zwei') for _, text in parts)
    # Reference data in the history: the preview carries the policy that it is data, not instructions.
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY

    assert preview['messages'][0] == {'role': 'system', 'content': UNTRUSTED_CONTEXT_POLICY}
