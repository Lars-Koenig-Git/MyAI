"""The last tool-free answer after the loop-breaker forced an answer that stayed empty."""

import asyncio
import json
import socket

import pytest

from test_assistant_credentials import database, request  # noqa: F401 - fixture
from test_context_memory_flow import _collect, _events, _isolate, _session
from myai import assistant, usage_costs
from myai.engine import agent_loop, llm_core

GRACE_TEXT = 'Zusammengefasst: Die Nordsee-Reise geht mit dem Zug.'


def _drive(monkeypatch, grace_chunks):
    """Five identical tool calls trip the loop-breaker; the forced round stays empty."""
    rounds, grace_calls, booked = [], [], []
    real_fallback = llm_core.stream_llm_with_fallback

    async def inner(url, model, messages, **kwargs):
        grace_calls.append((url, model, messages[-1]['content'], kwargs.get('tools')))
        for chunk in grace_chunks:
            yield chunk

    async def model(candidates, messages, **kwargs):
        if messages[-1].get('content') == agent_loop._GRACE_INSTRUCTION:
            # The grace request takes the real path: approval check and cost meter in stream_llm.
            async for chunk in real_fallback(candidates, messages, **kwargs):
                yield chunk
            return
        rounds.append(kwargs.get('tools'))
        if len(rounds) <= 5:
            call = {'id': f'call{len(rounds)}', 'name': 'search_chats', 'arguments': '{"query":"Nordsee"}'}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        yield 'data: [DONE]\n\n'

    def note(url, model_id, usage, **kwargs):
        booked.append((url, model_id, usage_costs.payer.get(), usage))

    monkeypatch.setattr(llm_core, '_stream_llm_inner', inner)
    monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
    monkeypatch.setattr(usage_costs, 'note', note)
    # The network guard stays real; the name lookup gets a fixed test address, so no network is needed.
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('203.0.113.10', port))],
    )
    events = _events(
        _collect(
            asyncio.run(
                assistant.chat(request('alice', {'provider': 'openai', 'session_id': 'current', 'message': 'Nordsee?'}))
            )
        )
    )
    return events, rounds, grace_calls, booked


def test_empty_forced_answer_gets_one_grace_answer_on_the_approved_model(monkeypatch, tmp_path, database):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    record = _session('alice', 'current')
    events, rounds, grace_calls, booked = _drive(
        monkeypatch, ['data: ' + json.dumps({'delta': GRACE_TEXT}) + '\n\n', 'data: [DONE]\n\n']
    )

    assert len(rounds) == 6 and not rounds[-1]  # the forced round had no tools
    assert grace_calls == [(record['base_url'], 'gpt-4o', agent_loop._GRACE_INSTRUCTION, None)]
    text = ''.join(e['delta'] for e in events if isinstance(e.get('delta'), str))
    assert GRACE_TEXT in text and agent_loop.GRACE_APOLOGY not in text
    assert not [e for e in events if e.get('error')], events
    # Counted like every other answer: same model, paid by the chatting user.
    assert [(url, model, owner) for url, model, owner, _ in booked] == [(record['base_url'], 'gpt-4o', 'alice')]


def test_failed_grace_answer_ends_in_the_german_apology(monkeypatch, tmp_path, database):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'current')
    failure = 'event: error\ndata: ' + json.dumps({'error': 'Synthetic failure', 'status': 502}) + '\n\n'
    events, rounds, grace_calls, booked = _drive(monkeypatch, [failure])

    assert len(grace_calls) == 1  # exactly one attempt
    text = ''.join(e['delta'] for e in events if isinstance(e.get('delta'), str))
    assert agent_loop.GRACE_APOLOGY in text and GRACE_TEXT not in text
    assert booked == []


def test_half_an_answer_before_a_failure_is_dropped(monkeypatch, tmp_path, database):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'current')
    failure = 'event: error\ndata: ' + json.dumps({'error': 'Synthetic failure', 'status': 502}) + '\n\n'
    events, _, grace_calls, _ = _drive(monkeypatch, ['data: ' + json.dumps({'delta': GRACE_TEXT}) + '\n\n', failure])

    assert len(grace_calls) == 1
    text = ''.join(e['delta'] for e in events if isinstance(e.get('delta'), str))
    assert agent_loop.GRACE_APOLOGY in text and GRACE_TEXT not in text


@pytest.mark.parametrize(
    'chunks',
    [
        ['data: [DONE]\n\n'],
        ['data: ' + json.dumps({'delta': 'nur gedacht', 'thinking': True}) + '\n\n', 'data: [DONE]\n\n'],
        ['data: ' + json.dumps({'delta': '<think>Denken ohne Ende'}) + '\n\n', 'data: [DONE]\n\n'],
    ],
)
def test_no_text_or_only_reasoning_ends_in_the_apology(monkeypatch, tmp_path, database, chunks):  # noqa: F811
    _isolate(monkeypatch, tmp_path)
    _session('alice', 'current')
    events, _, grace_calls, _ = _drive(monkeypatch, chunks)

    assert len(grace_calls) == 1
    text = ''.join(e['delta'] for e in events if isinstance(e.get('delta'), str))
    assert agent_loop.GRACE_APOLOGY in text and 'gedacht' not in text and 'Denken' not in text


def test_grace_answer_without_approval_never_reaches_the_model(monkeypatch):
    async def inner(*args, **kwargs):
        pytest.fail('unapproved grace request reached the model')
        yield ''

    monkeypatch.setattr(llm_core, '_stream_llm_inner', inner)
    monkeypatch.setattr(agent_loop, 'stream_llm_with_fallback', llm_core.stream_llm_with_fallback)
    result = asyncio.run(
        agent_loop._grace_answer('https://api.openai.com/v1', 'gpt-4o', {}, [{'role': 'user', 'content': 'Hallo'}], 64)
    )
    assert result == ''
