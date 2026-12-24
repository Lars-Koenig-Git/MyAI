"""Synthetic checks that streamed provider output is actually complete."""

import asyncio
import json

import httpx
import pytest


def _chunks(monkeypatch, body, status=200):
    import myai.engine.llm_core as llm
    import myai.engine.model_egress as egress

    monkeypatch.setattr(llm, "_is_host_dead", lambda *_: False)
    monkeypatch.setattr(egress, "authorize_model_request", lambda *args, **kwargs: None)

    def response(_request):
        payload = {'text': body} if isinstance(body, str) else {'stream': body}
        return httpx.Response(status, headers={"content-type": "text/event-stream"}, **payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            monkeypatch.setattr(llm, "_get_http_client", lambda: client)
            return [
                chunk
                async for chunk in llm._stream_llm_inner(
                    "https://api.together.xyz/v1",
                    "synthetic-model",
                    [{"role": "user", "content": "synthetic prompt"}],
                    max_tokens=64,
                )
            ]

    return asyncio.run(run())


def test_output_token_limit_is_reported_as_incomplete(monkeypatch):
    chunks = _chunks(
        monkeypatch,
        'data: {"choices":[{"delta":{"content":"partial answer"},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n',
    )

    assert any('partial answer' in chunk for chunk in chunks)
    assert any(
        chunk.startswith('event: error') and 'incomplete_output' in chunk and '"length"' in chunk for chunk in chunks
    )
    assert not any(chunk.startswith('data: [DONE]') for chunk in chunks)


@pytest.mark.parametrize('usage', ['{"prompt_tokens":5,"completion_tokens":64}', 'null'])
def test_the_limit_counts_also_when_the_last_chunk_carries_the_usage(monkeypatch, usage):
    # Together AI: how the answer ended and what it used stand in the same last chunk.
    chunks = _chunks(
        monkeypatch,
        'data: {"choices":[{"delta":{"content":"partial answer"},"finish_reason":null}],"usage":null}\n\n'
        'data: {"choices":[{"delta":{"content":""},"finish_reason":"length"}],"usage":' + usage + '}\n\n'
        'data: [DONE]\n\n',
    )

    assert any(chunk.startswith('event: error') and '"length"' in chunk for chunk in chunks)
    assert not any(chunk.startswith('data: [DONE]') for chunk in chunks)
    assert any('"type": "usage"' in chunk for chunk in chunks) is (usage != 'null')


def test_clean_eof_without_sse_done_is_reported_as_incomplete(monkeypatch):
    chunks = _chunks(monkeypatch, 'data: {"choices":[{"delta":{"content":"partial answer"},"finish_reason":null}]}\n\n')

    assert any('partial answer' in chunk for chunk in chunks)
    assert any(chunk.startswith('event: error') and 'stream_closed' in chunk for chunk in chunks)
    assert not any(chunk.startswith('data: [DONE]') for chunk in chunks)


def test_truncated_stream_does_not_release_the_tool_call(monkeypatch):
    body = {
        'choices': [
            {
                'delta': {
                    'tool_calls': [
                        {
                            'index': 0,
                            'id': 'test-call',
                            'function': {'name': 'manage_notes', 'arguments': '{}'},
                        }
                    ]
                },
                'finish_reason': None,
            }
        ]
    }
    chunks = _chunks(monkeypatch, 'data: ' + json.dumps(body) + '\n\n')

    assert any(chunk.startswith('event: error') for chunk in chunks)
    assert not any('"type": "tool_calls"' in chunk for chunk in chunks)


def test_length_reports_unfinished_native_action_even_after_visible_text(monkeypatch):
    frames = [
        {'choices': [{'delta': {'content': 'Ich bereite den Entwurf vor.'}}]},
        {
            'choices': [
                {
                    'delta': {
                        'tool_calls': [
                            {
                                'index': 0,
                                'id': 'test-call',
                                'function': {'name': 'manage_documents', 'arguments': '{"action":'},
                            }
                        ]
                    },
                    'finish_reason': 'length',
                }
            ]
        },
    ]
    chunks = _chunks(monkeypatch, ''.join('data: ' + json.dumps(frame) + '\n\n' for frame in frames))
    error = json.loads(chunks[-1].splitlines()[1].removeprefix('data: '))
    assert error['finish_reason'] == 'length' and error['tool_started']
    assert not any('"type": "tool_calls"' in chunk for chunk in chunks)


@pytest.mark.parametrize(
    ('error_type', 'copy'),
    [
        (httpx.ReadError, 'Verbindung zum Modell wurde unterbrochen'),
        (httpx.RemoteProtocolError, 'Verbindung zum Modell wurde unterbrochen'),
        (httpx.ReadTimeout, 'Zeitlimit beim Modellanbieter'),
    ],
)
def test_interrupted_transport_retains_text_and_reports_its_cause(monkeypatch, error_type, copy):
    from myai.assistant import _safe_model_error

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"visible prefix"},"finish_reason":null}]}\n\n'
            raise error_type('synthetic transport error')

    chunks = _chunks(monkeypatch, Interrupted())
    assert any('visible prefix' in chunk for chunk in chunks)
    assert chunks[-1].startswith('event: error')
    assert copy in _safe_model_error(json.loads(chunks[-1].splitlines()[1][6:]))
    assert not any(chunk.startswith('data: [DONE]') for chunk in chunks)


def test_provider_stop_is_a_terminal_signal_with_or_without_sse_done(monkeypatch):
    line = 'data: {"choices":[{"delta":{"content":"complete answer"},"finish_reason":"stop"}]}\n\n'
    for ending in ('', 'data: [DONE]\n\n'):
        chunks = _chunks(monkeypatch, line + ending)
        assert any('complete answer' in chunk for chunk in chunks)
        assert chunks[-1] == 'data: [DONE]\n\n'
        assert not any(chunk.startswith('event: error') for chunk in chunks)


def test_regular_stop_is_preserved_when_the_connection_drops_afterward(monkeypatch):
    class LostTrailer(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"complete answer"},"finish_reason":"stop"}]}\n\n'
            raise httpx.RemoteProtocolError('synthetic missing trailer')

    chunks = _chunks(monkeypatch, LostTrailer())
    assert any('complete answer' in chunk for chunk in chunks)
    assert chunks[-1] == 'data: [DONE]\n\n'
    assert not any(chunk.startswith('event: error') for chunk in chunks)


def test_provider_content_filter_is_incomplete(monkeypatch):
    chunks = _chunks(
        monkeypatch,
        'data: {"choices":[{"delta":{"content":"visible prefix"},"finish_reason":"content_filter"}]}\n\n'
        'data: [DONE]\n\n',
    )
    assert any('visible prefix' in chunk for chunk in chunks)
    assert '"finish_reason":"content_filter"' in chunks[-1]
    assert not any(chunk.startswith('data: [DONE]') for chunk in chunks)


def test_provider_context_rejection_keeps_its_error_code(monkeypatch):
    chunks = _chunks(monkeypatch, json.dumps({'error': {'code': 'context_length_exceeded'}}), status=400)
    event = json.loads(chunks[0].splitlines()[1].removeprefix('data: '))
    assert event['code'] == 'context_length_exceeded'


def test_chat_error_copy_for_incomplete_output_is_specific():
    from myai.assistant import _safe_model_error

    assert 'möglicherweise unvollständig' in _safe_model_error({"code": "incomplete_output", "status": 502})
    assert 'Ausgabelimit' in _safe_model_error({"code": "incomplete_output", "finish_reason": "length"})
    assert 'eingeschränkt' in _safe_model_error({"code": "incomplete_output", "finish_reason": "content_filter"})
    assert 'Kontextfenster' in _safe_model_error({"code": "context_length_exceeded", "status": 400})
    assert 'Zeitlimit' in _safe_model_error({"status": 504})


def test_continuation_keeps_each_numbered_item_once():
    from myai.engine.text_helpers import join_continuation

    prefix = '7. Schutzkleidung\n8.Kompass –'
    rest = '8.Kompass – Hilft bei der Orientierung.\n9. Flasche'
    assert join_continuation(prefix, rest) == prefix + ' Hilft bei der Orientierung.\n9. Flasche'
    assert join_continuation(prefix, '9. Flasche') == prefix + '\n\n9. Flasche'


def test_actual_ollama_context_rejection_is_distinguished_from_an_invalid_request():
    from myai.engine.llm_core import _context_limit_error

    message = 'request (4468 tokens) exceeds the available context size (4096 tokens), try increasing it'
    for url, body in (
        ('http://127.0.0.1:11434/api', {'error': message}),
        ('http://127.0.0.1:11434/v1', {'error': {'message': message}}),
    ):
        assert _context_limit_error(400, json.dumps(body), url)
        assert not _context_limit_error(400, '{"error":"model does not support tools"}', url)
    assert not _context_limit_error(400, json.dumps({'error': message}), 'https://example.com/v1')
