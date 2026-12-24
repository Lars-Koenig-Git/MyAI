"""Mails and connected calendars in the chat: the model decides what the person means, no word list does."""

import asyncio
import json
from uuid import uuid4

import pytest

from test_assistant_credentials import database, request, save  # noqa: F401
from myai import assistant


@pytest.fixture
def mail_turn(monkeypatch, database):
    """A chat turn whose model calls manage_mail once; returns (what the model got, the saved messages)."""
    save('alice', 'openai', 'gpt-synthetic', 'fake-key')

    def run(message, arguments):
        seen = []

        async def model(candidates, messages, **kwargs):
            seen.append((messages, [tool['function']['name'] for tool in kwargs.get('tools') or []]))
            if len(seen) == 1:
                call = {'id': 'one', 'name': 'manage_mail', 'arguments': json.dumps(arguments)}
                yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
            else:
                yield 'data: {"delta":"Die Suche steht unten."}\n\n'
            yield 'data: [DONE]\n\n'

        monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)

        async def submit():
            body = {'provider': 'openai', 'message': message, 'client_turn_id': str(uuid4())}
            reply = await assistant.chat(request('alice', body))
            return [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]

        frames = asyncio.run(submit())
        session = next(frame['session_id'] for frame in frames if 'session_id' in frame)
        return seen, assistant.session_history(session, request('alice'))['messages']

    return run


@pytest.mark.parametrize(
    'message, arguments, shown',
    [
        (
            'Hat mir die Werkstatt wegen der Rechnung geschrieben?',
            {'action': 'show', 'question': 'Hat mir die Werkstatt wegen der Rechnung geschrieben?'},
            # Without a mailbox the card is the mail list, which offers to connect one.
            {'question': 'Hat mir die Werkstatt wegen der Rechnung geschrieben?', 'query': ''},
        ),
        (
            'Ist was Neues gekommen?',
            {'action': 'show', 'question': 'Ist was Neues gekommen?', 'query': ''},
            {'question': 'Ist was Neues gekommen?', 'query': ''},
        ),
        # A model that remembers the reading tool from an earlier turn still only shows the search.
        ('Mails von Klara?', {'action': 'search', 'query': 'Klara'}, {'question': 'Klara', 'query': 'Klara'}),
    ],
)
def test_without_access_to_mails_the_model_shows_the_search(mail_turn, message, arguments, shown):
    seen, messages = mail_turn(message, arguments)
    assert 'manage_mail' in seen[0][1], 'the model itself decides that this is about mails'
    assert messages[-1]['content'] == 'Die Suche steht unten.'
    assert messages[-1]['metadata']['mail_query'] == {**shown, 'language': 'de'}
    assert 'kein Postfach verbunden' in seen[1][0][-1]['content']


def test_with_a_mailbox_but_mails_kept_from_the_chat_the_search_stands_below(mail_turn, monkeypatch):
    from myai import mail_model, mail_tool

    monkeypatch.setattr(mail_model, '_source', lambda owner, chat_model=None: mail_model._DEVICE)
    monkeypatch.setattr(mail_tool, '_mailboxes', lambda owner: [('mail-' + 'a' * 64, 'Privat')])
    question = 'Hat mir die Werkstatt geschrieben?'
    seen, messages = mail_turn(question, {'action': 'show', 'question': question})
    result = seen[1][0][-1]['content']
    assert 'Suche unten steht' in result and 'kein Postfach' not in result
    assert messages[-1]['metadata']['mail_query'] == {'question': question, 'language': 'de'}


def test_the_mail_model_of_the_person_keeps_mails_away_from_the_chat_model(mail_turn, monkeypatch):
    from myai import mail_model, mail_tool

    monkeypatch.setattr(mail_model, '_source', lambda owner, chat_model=None: mail_model._DEVICE)

    async def never(*args, **kwargs):
        pytest.fail('The chat model must not look into the mailbox.')

    monkeypatch.setattr(mail_tool, '_search', never)
    monkeypatch.setattr(mail_tool, '_read', never)
    seen, messages = mail_turn('Zeig die Mails von Klara', {'action': 'search', 'query': 'Klara'})
    assert messages[-1]['metadata']['mail_query']['query'] == 'Klara' and len(seen) == 2


def test_with_mail_reading_off_the_model_knows_where_to_allow_it(mail_turn, monkeypatch):
    # U5 E: "Lesen und zusammenfassen" off: no mail tool, no mail card, and the answer can name the place.
    monkeypatch.setattr('myai.context_preferences._owner_preferences', lambda owner: {'myai_allow_mail': False})
    seen, messages = mail_turn('Suche im Postfach nach Rechnung', {'action': 'show', 'question': 'Rechnung'})
    assert 'manage_mail' not in seen[0][1]
    assert any('Was darf MyAI?' in str(item['content']) for item in seen[0][0])
    assert 'mail_query' not in messages[-1]['metadata']


def test_the_search_is_only_shown_where_the_person_sees_it(monkeypatch, database):
    from myai import mail_tool, schedules
    from myai.assistant_context import specialist_request

    assert not mail_tool.offered('alice'), 'not outside a chat turn'
    token = specialist_request.set({'owner': 'alice', 'mode': 'chat'})
    try:
        assert mail_tool.offered('alice') and not mail_tool.available('alice') and not mail_tool.offered('bob')
        planned = schedules.running.set({'id': 'plan'})
        try:
            assert not mail_tool.offered('alice'), 'an automation has nobody to show it to'
        finally:
            schedules.running.reset(planned)
    finally:
        specialist_request.reset(token)


class TestConnectedCalendar:
    TARGETS = [
        {'calendar_id': 'g-privat-1', 'provider': 'google', 'name': 'Privat', 'authorized': True},
        {'calendar_id': 'g-arbeit-1', 'provider': 'google', 'name': 'Arbeit', 'authorized': True},
        {'calendar_id': 'o-schule-1', 'provider': 'microsoft', 'name': 'Schule', 'authorized': True},
    ]

    @pytest.fixture(autouse=True)
    def targets(self, monkeypatch, database):
        from myai.base.database import CalendarCal, SessionLocal

        with SessionLocal() as db:
            db.merge(CalendarCal(id='local-1', owner='alice', name='Persönlich', source='local'))
            db.commit()
        monkeypatch.setattr('myai.calendar_write_access.list_targets', lambda owner: list(self.TARGETS))

    @pytest.mark.parametrize(
        'named, expected',
        [
            (None, None),
            ('', None),
            ('persönlich', None),
            ('local-1', None),
            ('Unbekannt', None),
            ('Schule', ['o-schule-1']),
            ('Google Kalender', ['g-privat-1', 'g-arbeit-1']),
            ('Google Kalender Arbeit', ['g-arbeit-1']),
            ('Outlook', ['o-schule-1']),
            ('g-privat-1', ['g-privat-1']),
        ],
    )
    def test_the_named_calendar(self, named, expected):
        from myai.calendar_chat_preview import connected_target

        found = connected_target('alice', {'action': 'create_event', 'calendar': named})
        assert (found and [item['calendar_id'] for item in found]) == expected

    def stage(self, monkeypatch, events, chat=True):
        from myai import calendar_write
        from myai.calendar_chat_preview import turn
        from myai.engine.tools.calendar import do_manage_calendar, local_calendar_only
        from myai.engine.user_time import bind_user_timezone

        staged = []

        async def stage(calendar_id, body, owner):
            staged.append((calendar_id, body.event.summary, body.event.dtstart, owner))
            return {'id': f'preview-{len(staged)}', 'event': {'title': body.event.summary}, 'calendar': 'Schule'}

        monkeypatch.setattr(calendar_write, 'stage', stage)

        async def call():
            local, chat_turn = local_calendar_only.set(True), turn.set({} if chat else None)
            try:
                with bind_user_timezone('Europe/Berlin'):
                    return [await do_manage_calendar(json.dumps(event), owner='alice') for event in events]
            finally:
                turn.reset(chat_turn)
                local_calendar_only.reset(local)

        return asyncio.run(call()), staged

    DENTIST = {
        'action': 'create_event',
        'summary': 'Zahnarzt',
        'dtstart': '2030-12-12T15:00:00',
        'calendar': 'Outlook',
    }

    def test_one_preview_per_turn_and_a_repeat_is_not_a_second_one(self, monkeypatch):
        other = {**self.DENTIST, 'summary': 'Friseur'}
        results, staged = self.stage(monkeypatch, [self.DENTIST, self.DENTIST, other])
        assert staged == [('o-schule-1', 'Zahnarzt', '2030-12-12T14:00:00Z', 'alice')]
        assert results[0]['chat_cards']['rows'][0]['review'] == {'id': 'preview-1'} and results[1] == results[0]
        assert results[2]['exit_code'] == 1

    def test_several_matching_calendars_are_asked_for(self, monkeypatch):
        [result], staged = self.stage(monkeypatch, [{**self.DENTIST, 'calendar': 'Google'}])
        assert staged == [] and '„Privat“, „Arbeit“' in result['error']

    def test_outside_the_chat_nothing_is_prepared_and_nothing_written_elsewhere(self, monkeypatch):
        from myai.base.database import CalendarEvent, SessionLocal

        [result], staged = self.stage(monkeypatch, [self.DENTIST], chat=False)
        assert staged == [] and result['exit_code'] == 1
        batch = {'events': [{'summary': 'A', 'start': '2030-12-12T15:00:00'}], 'calendar': 'Outlook'}
        [result], staged = self.stage(monkeypatch, [batch])
        assert staged == [] and result['exit_code'] == 1
        with SessionLocal() as db:
            found = db.query(CalendarEvent).filter(CalendarEvent.summary.in_(['A', 'Zahnarzt'])).count()
            assert found == 0, 'never entered locally instead'


def test_the_chat_model_enters_appointments_unasked_only_where_it_may(monkeypatch, database):
    from myai.calendar_chat_preview import turn
    from myai.engine.agent_loop import _build_system_prompt

    def prompt():
        return _build_system_prompt([{'role': 'user', 'content': 'Hallo'}], myai_native_tools=True)[0]['content']

    assert 'without being asked' not in prompt().split('manage_memory')[0]
    token = turn.set({})
    try:
        assert 'Donnerstag um drei bin ich beim Zahnarzt' in prompt()
    finally:
        turn.reset(token)
