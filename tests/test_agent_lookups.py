"""Lookups of one round at the same time, and a provider that fails for a moment before it answers."""

import asyncio
import json

import pytest

from test_agent_limits import _calls, _drive, _error, _line, _text, chat, database  # noqa: F401 - fixtures
from myai.engine import agent_loop as loop
from myai.engine.agent_tools import ToolBlock
from myai.engine.llm_core import _retry_after


def _searches(*words):
    return _calls(*[('web_search', {'query': word}) for word in words])


def _once(calls):
    def model(turn, messages, tools):
        yield calls if turn == 1 else _line({'delta': 'Fertig.'})

    return model


def _outputs(events):
    return [event['output'] for event in events if event.get('type') == 'tool_output']


class _Running:
    """How many tools ran at the same time; the first asked for is the last to end."""

    def __init__(self, answer=None):
        self.now = self.most = 0
        self.order, self.answer = [], answer

    async def __call__(self, block):
        self.now += 1
        self.most = max(self.most, self.now)
        self.order.append(('start', block.content))
        try:
            await asyncio.sleep(0.05 / (len(self.order) or 1))
            if self.answer and (result := self.answer(block)):
                return result
            return {'output': f'Ergebnis {block.content}', 'exit_code': 0}
        finally:
            self.now -= 1
            self.order.append(('end', block.content))


# 1.6 ----------------------------------------------------------------------------------------------------------


def test_three_lookups_run_together_and_answer_in_the_order_of_the_calls(monkeypatch):
    running = _Running()
    words = ['eins', 'zwei', 'drei', 'vier']
    events, turns, ran = _drive(monkeypatch, _once(_searches(*words)), tool=running)
    assert running.most == loop.MOST_AT_ONCE == 3 and len(ran) == 4
    assert [text.rsplit(' ', 1)[1] for text in _outputs(events)] == words
    answers = [m for m in turns[1]['messages'] if m['role'] == 'tool']
    called = [call['id'] for m in turns[1]['messages'] for call in m.get('tool_calls', ())]
    assert [m['tool_call_id'] for m in answers] == called and len(set(called)) == 4
    assert all(word in m['content'] for word, m in zip(words, answers))
    # The page sees one step after the other, each with its own beginning and end.
    kinds = [event['type'] for event in events if event.get('type') in ('tool_start', 'tool_output')]
    assert kinds == ['tool_start', 'tool_output'] * 4


@pytest.mark.parametrize('failing', ['zwei', 'eins'])
def test_a_lookup_that_fails_does_not_take_the_others_with_it(monkeypatch, failing):
    def answer(block):
        if block.content == failing:
            raise RuntimeError('intern')

    events, turns, _ = _drive(monkeypatch, _once(_searches('eins', 'zwei', 'drei')), tool=_Running(answer))
    outputs = {text.rsplit(' ', 1)[-1] for text in _outputs(events)}
    assert len(_outputs(events)) == 3 and len({'eins', 'zwei', 'drei'} & outputs) == 2
    codes = [event['exit_code'] for event in events if event.get('type') == 'tool_output']
    assert codes == [int(word == failing) for word in ('eins', 'zwei', 'drei')]
    assert 'intern' not in json.dumps(turns[1]['messages']) and _text(events).strip() == 'Fertig.'


def test_changes_run_alone_and_nothing_overtakes_them(monkeypatch):
    running = _Running()
    monkeypatch.setattr('myai.specialists.allowed_tools', lambda: {'web_search', 'manage_calendar'})
    monkeypatch.setattr('myai.action_log.calendar_tool', lambda content, owner, executed, session: executed)
    write = ('manage_calendar', {'action': 'create_event', 'summary': 'Zahnarzt', 'dtstart': '2026-12-24T15:00:00'})
    calls = _calls(
        *[
            ('web_search', {'query': 'eins'}),
            ('web_search', {'query': 'zwei'}),
            write,
            ('web_search', {'query': 'drei'}),
        ]
    )
    _drive(monkeypatch, _once(calls), tool=running)
    names = [(kind, 'write' if 'Zahnarzt' in content else content) for kind, content in running.order]
    assert running.most == 2
    at = names.index(('start', 'write'))
    assert {('end', 'eins'), ('end', 'zwei')} <= set(names[:at])
    assert names[at + 1] == ('end', 'write') and names[at + 2] == ('start', 'drei')


def test_an_address_an_earlier_lookup_brings_gets_its_turn_after_it(monkeypatch):
    known = set()

    def answer(block):
        if block.tool_type == 'web_search':
            known.add('seite')
        elif 'seite' not in known:
            return {'error': 'Diese Adresse kommt in diesem Chat nicht vor.', 'exit_code': 1, 'rejected': True}

    async def tool(block):
        if block.tool_type == 'web_search':
            await asyncio.sleep(0.03)
        return answer(block) or {'output': 'Inhalt der Seite', 'exit_code': 0}

    calls = _calls(('web_search', {'query': 'eins'}), ('web_fetch', {'url': 'https://uni.example/seite'}))
    events, turns, ran = _drive(monkeypatch, _once(calls), tool=tool)
    assert [block.tool_type for block in ran] == ['web_search', 'web_fetch', 'web_fetch']
    assert 'Inhalt der Seite' in turns[1]['messages'][-1]['content']
    assert not [event for event in events if event.get('rejected')]


def test_the_same_lookup_waits_for_the_first_one_and_the_limit_of_calls_holds(monkeypatch):
    running = _Running()
    _drive(monkeypatch, _once(_searches('eins', 'eins')), tool=running)
    assert running.most == 1
    _, turns, ran = _drive(monkeypatch, _once(_searches('eins', 'zwei', 'drei')), max_tool_calls=2)
    assert len(ran) == 2 and 'used all its tool calls' in str(turns[1]['messages'])


def test_when_the_person_stops_all_running_lookups_stop(monkeypatch):
    stopped = []

    async def tool(block):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stopped.append(block.content)
            raise

    events, _, ran = _drive(monkeypatch, _once(_searches('eins', 'zwei', 'drei')), tool=tool, most=0.3)
    assert events[-1] == {'type': 'cancelled'} and len(ran) == 3 and sorted(stopped) == ['drei', 'eins', 'zwei']


def test_a_found_message_is_read_after_its_search():
    search, read = ToolBlock('search_chats', '{"query":"a"}'), ToolBlock('search_chats', '{"message_id":"m"}')
    page = ToolBlock('web_fetch', '{}')
    assert (
        loop._stands_alone(search, [search]) and loop._stands_alone(read, [read]) and loop._stands_alone(page, [read])
    )
    assert not loop._stands_alone(read, [search, page])


# 1.7 ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def waits(monkeypatch):
    """The seconds MyAI waited before it asked again; nobody waits for real."""
    waited, sleep = [], asyncio.sleep

    async def wait(seconds, *args):
        if seconds >= 1:
            waited.append(seconds)
            seconds = 0
        return await sleep(seconds, *args)

    monkeypatch.setattr(loop.asyncio, 'sleep', wait)
    return waited


@pytest.mark.parametrize(
    'failure, expected',
    [
        ({'status': 503, 'error': 'overloaded'}, [1, 3]),
        ({'status': 502, 'error': 'Network error'}, [1, 3]),
        ({'status': 429, 'text': 'rate limit', 'retry_after': 2.5}, [2.5, 3]),
        ({'status': 429, 'text': 'rate limit', 'retry_after': 900}, [15, 15]),
        ({'status': 502, 'code': 'incomplete_output', 'finish_reason': 'stream_closed'}, [1, 3]),
        # Nothing that waiting would change.
        ({'status': 401, 'text': 'key'}, []),
        ({'status': 400, 'text': 'bad request'}, []),
        ({'status': 429, 'raw': '{"code":"insufficient_quota"}'}, []),
        ({'status': 504, 'error': 'Read timeout'}, []),
        ({'status': 502, 'code': 'incomplete_output', 'finish_reason': 'content_filter'}, []),
        ({'status': 503, 'error': 'Upstream x unreachable (cooldown active)'}, []),
    ],
)
def test_a_passing_failure_at_the_start_is_tried_twice_more(monkeypatch, waits, failure, expected):
    def fails(turn, messages, tools):
        yield _error(**failure)

    _, turns, _ = _drive(monkeypatch, fails)
    assert len(turns) == 1 + len(expected) and waits == expected

    waits.clear()
    _, turns, _ = _drive(
        monkeypatch, lambda turn, *_: iter([_error(**failure) if turn == 1 else _line({'delta': 'Da.'})])
    )
    assert waits == expected[:1]


@pytest.mark.parametrize(
    'before',
    [
        _line({'delta': 'Angefangen'}),
        _line({'delta': 'Ich denke', 'thinking': True}),
        _line({'type': 'tool_call_delta', 'name': 'web_search', 'arg_delta': '{'}),
    ],
)
def test_nothing_is_repeated_after_a_first_word_or_a_begun_call(monkeypatch, waits, before):
    def model(turn, messages, tools):
        yield before
        yield _error(status=503, error='x')

    _, turns, ran = _drive(monkeypatch, model)
    assert len(turns) == 1 and not waits and not ran


def test_no_retry_that_would_end_after_the_time_for_the_answer(monkeypatch, waits):
    def fails(turn, messages, tools):
        yield _error(status=503, error='x')

    _, turns, _ = _drive(monkeypatch, fails, max_seconds=0.5)
    assert len(turns) == 1 and not waits


def test_before_it_asks_again_the_connection_is_checked(monkeypatch, waits):
    checked = []

    def model(turn, messages, tools):
        yield _error(status=503, error='x') if turn == 1 else _line({'delta': 'Da.'})

    events, turns, _ = _drive(monkeypatch, model, myai_validate_continuation=lambda: checked.append(1))
    assert len(turns) == 2 and checked == [1] and _text(events).strip() == 'Da.'


def test_how_long_the_provider_asks_to_wait():
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone

    assert _retry_after({'retry-after': '7'}) == {'retry_after': 7.0}
    later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True)
    assert 55 < _retry_after({'retry-after': later})['retry_after'] <= 60
    for value in ('', 'bald', '-3', '0', 'nan', '999999999'):
        assert _retry_after({'retry-after': value}) == {}


def test_unclear_appointments_are_asked_about_once():
    from myai.prompts import text

    calendar = text(None, 'calendar')
    assert 'trag ihn ungefragt ein' in calendar  # a clear one of the person's own
    assert 'unklar' in calendar and 'trag nichts ein' in calendar and 'frag einmal' in calendar


# The whole way: a real chat -----------------------------------------------------------------------------------


def test_the_next_question_reads_the_answer_as_it_ran(chat, monkeypatch):  # noqa: F811
    from myai import web_access

    download = web_access._download

    def short(url, search_key=None):
        page = {'url': url, 'text': '<main>Fünf Exemplare.</main>', 'type': 'text/html', 'partial': False}
        return download(url, search_key) if search_key else page

    monkeypatch.setattr(web_access, '_download', short)
    seen = {}

    def first(turn, messages, tools):
        if turn == 1:
            yield _line({'delta': 'Ich suche zuerst.'})
            yield _searches('Ordnung 1', 'Ordnung 2')
        elif turn == 2:
            yield _line({'delta': 'Jetzt lese ich.'})
            yield _calls(('web_fetch', {'url': 'https://uni.example/seite-1'}))
        else:
            seen['running'] = [dict(m) for m in messages]
            yield _line({'delta': 'Fünf Exemplare.'})

    events, saved, _ = chat(first)
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    assert saved['content'] == 'Ich suche zuerst.\n\nJetzt lese ich.\n\nFünf Exemplare.'
    assert not any({'call_id', 'in_round', 'said', 'result'} & event.keys() for event in events)

    def second(turn, messages, tools):
        seen['next'] = [dict(m) for m in messages]
        yield _line({'delta': 'Gern.'})

    chat(second, 'Und die Frist?', session_id=sid)

    def steps(messages):
        return [
            (m['role'], m.get('content'), m.get('tool_calls'), m.get('tool_call_id'))
            for m in messages
            if m.get('tool_calls') or m['role'] == 'tool'
        ]

    # Word for word the same, identifiers included: the provider can reuse what it has read.
    assert steps(seen['next']) == steps(seen['running']) and len(steps(seen['next'])) == 5
    assert [m['content'] for m in seen['next'] if m['role'] == 'assistant'][-1] == 'Fünf Exemplare.'


def test_what_earlier_answers_read_never_blocks_the_next_question(chat, monkeypatch):  # noqa: F811
    """Summaries are off and the next model takes in little: the old pages go along shorter, not the question."""
    from myai import context_preferences, context_usage

    def first(turn, messages, tools):
        if turn <= 6:
            # The address is known only once the search beside it is done.
            page = ('web_fetch', {'url': f'https://uni.example/seite-{turn}'})
            yield _calls(('web_search', {'query': f'Ordnung {turn}'}), page)
        else:
            yield _line({'delta': 'Gelesen.'})

    events, saved, _ = chat(first)
    sid = next(event['session_id'] for event in events if 'session_id' in event)
    steps = saved['metadata']['tool_events']
    assert [step['exit_code'] for step in steps] == [0] * 12
    assert 80_000 < sum(len(step['result']) for step in steps) <= 128_000
    settings = context_preferences.context_settings
    off = {'myai_context_auto_compact': False}
    monkeypatch.setattr(
        context_preferences, 'context_settings', lambda *args, **kwargs: {**settings(*args, **kwargs), **off}
    )
    monkeypatch.setattr(context_usage, 'window_info', lambda record: (24_000, 'user_setting'))

    def second(turn, messages, tools):
        yield _line({'delta': 'Gern.'})

    events, saved, turns = chat(second, 'Und die Frist?', session_id=sid)
    assert saved['content'] == 'Gern.' and not [event for event in events if event.get('error')]
    pages = [m['content'] for m in turns[0]['messages'] if m['role'] == 'tool'][1::2]
    assert len(pages) == 6 and all('UNTRUSTED' in page for page in pages) and len(pages[0]) < len(pages[-1])
    assert '[… gekürzt …]' in pages[0]
