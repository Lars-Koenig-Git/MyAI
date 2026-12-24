"""Nachdenken: „Schnell“ or „Gründlich“, one choice for every model."""

import asyncio
import json
import socket

import httpx
import pytest

from myai.engine import llm_core as llm

ANSWER = 'data: {"choices":[{"delta":{"content":"Antwort"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


@pytest.mark.parametrize(
    ('provider', 'quick', 'thorough'),
    [
        ('openai', {'reasoning_effort': 'low'}, {'reasoning_effort': 'high'}),
        ('mistral', {'reasoning_effort': 'low'}, {'reasoning_effort': 'high'}),
        ('openrouter', {'reasoning': {'effort': 'low'}}, {'reasoning': {'effort': 'high'}}),
        ('anthropic', {'output_config': {'effort': 'low'}}, {'output_config': {'effort': 'high'}}),
        ('ollama', {'think': False}, {'think': True}),
    ],
)
def test_the_choice_in_the_words_of_each_interface(provider, quick, thorough):
    for choice, expected in (('quick', quick), ('thorough', thorough), (None, {})):
        payload = {}
        llm._apply_thinking(payload, provider, 'https://example.test/v1', choice)
        assert payload == expected


def _stream(monkeypatch, replies, *, thinking):
    """The real stream with a provider that answers in turn; returns the request bodies and the chunks."""
    import myai.engine.model_egress as egress
    from myai.assistant_context import approved_model

    monkeypatch.setattr(llm, '_is_host_dead', lambda *_: False)
    monkeypatch.setattr(egress, 'authorize_model_request', lambda *args, **kwargs: None)
    # The network guard stays real; the name lookup gets a fixed test address, so no network is needed.
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('203.0.113.10', port))],
    )
    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        status, text = replies[min(len(bodies), len(replies)) - 1]
        return httpx.Response(status, text=text, headers={'content-type': 'text/event-stream'})

    async def run():
        url, model = 'https://api.together.xyz/v1', 'synthetic-model'
        token = approved_model.set((url, model))
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                monkeypatch.setattr(llm, '_get_http_client', lambda: client)
                return [
                    chunk
                    async for chunk in llm.stream_llm(
                        url, model, [{'role': 'user', 'content': 'Frage'}], max_tokens=64, thinking=thinking
                    )
                ]
        finally:
            approved_model.reset(token)

    return bodies, asyncio.run(run())


@pytest.fixture(autouse=True)
def nothing_learned():
    llm._thinking_refused.clear()
    yield
    llm._thinking_refused.clear()


def test_a_model_that_does_not_know_it_answers_all_the_same_and_is_asked_once(monkeypatch):
    refusal = (400, '{"error":{"message":"Unrecognized request argument supplied: reasoning_effort"}}')
    bodies, chunks = _stream(monkeypatch, [refusal, (200, ANSWER)], thinking='thorough')
    assert [body.get('reasoning_effort') for body in bodies] == ['high', None]
    assert any('Antwort' in chunk for chunk in chunks) and not any('error' in chunk for chunk in chunks)
    bodies, _ = _stream(monkeypatch, [(200, ANSWER)], thinking='quick')
    assert [body.get('reasoning_effort') for body in bodies] == [None]


def test_another_refusal_is_shown_as_before(monkeypatch):
    bodies, chunks = _stream(monkeypatch, [(400, '{"error":{"message":"messages is too long"}}')], thinking='quick')
    assert len(bodies) == 1 and chunks[0].startswith('event: error')


def test_a_refusal_that_stays_is_shown_and_not_remembered(monkeypatch):
    refusal = (400, '{"error":{"message":"The reasoning_content must be passed back"}}')
    bodies, chunks = _stream(monkeypatch, [refusal], thinking='thorough')
    assert len(bodies) == 2 and chunks[-1].startswith('event: error') and not llm._thinking_refused


def test_without_a_choice_nothing_is_sent(monkeypatch):
    bodies, _ = _stream(monkeypatch, [(200, ANSWER)], thinking=None)
    assert 'reasoning_effort' not in bodies[0]
