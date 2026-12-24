"""What an answer cost stands with the answer, and a chat knows what its answers cost together."""

import asyncio
import json

import pytest

import myai.engine.agent_loop as loop
from myai import answer_rewrite, assistant, chat_versions, model_roles, run_lifecycle, usage_costs
from myai.base.database import ChatMessage, ChatMessageVersion
from myai.engine import llm_core
from test_assistant_credentials import database, request, save  # noqa: F401 - fixture
from test_context_memory_flow import _isolate, _messages, _session
from test_parallel_chats import ORIGIN, ask, saved

LOCAL = 'http://127.0.0.1:11434/v1'


@pytest.fixture(autouse=True)
def priced(monkeypatch, tmp_path, database):  # noqa: F811 - fixture
    _isolate(monkeypatch, tmp_path)
    save('alice', 'openai', 'gpt-4o', 'synthetic-key')
    usage_costs.save_prices('alice', {'openai/gpt-4o': [0.00001, 0.00002]})


def answering(monkeypatch, *usages, url=ORIGIN):
    """A model that asks for one search after each usage but the last."""
    left = list(usages)

    async def model(candidates, messages, **kwargs):
        await asyncio.to_thread(usage_costs.note, url, 'gpt-4o', left.pop(0))
        if left:
            call = {'id': f'call-{len(left)}', 'name': 'web_search', 'arguments': json.dumps({'query': str(len(left))})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    async def execute(block, **kwargs):
        # A paid search counts for the same answer.
        await asyncio.to_thread(usage_costs.note, usage_costs.OPENROUTER, 'search', {'cost': 0.008}, priced=False)
        return 'web_search', {'response': 'Fund', 'exit_code': 0}

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    monkeypatch.setattr(loop, 'execute_tool_block', execute)


def cost_of(session_id, index=-1):
    messages = assistant.session_history(session_id, request('alice'))['messages']
    return (messages[index].get('metadata') or {}).get('cost')


def test_an_answer_keeps_what_all_its_requests_cost_together(monkeypatch):
    usage = {'prompt_tokens': 1000, 'completion_tokens': 100}
    answering(monkeypatch, usage, usage, {'prompt_tokens': 1000, 'completion_tokens': 500})
    events = asyncio.run(ask('aktuelle Preise', context={'web': True}))
    expected = {
        'usd': pytest.approx(3 * 1000 * 0.00001 + 700 * 0.00002 + 2 * 0.008),
        'requests': 5,
        'estimated': 3,
    }
    assert cost_of(saved(events)) == expected, 'it is still there after the page is loaded again'
    # The page has it without loading the chat again.
    assert [event['metadata']['cost'] for event in events if event.get('metadata')][-1] == expected
    # The next answer counts for itself; the chat adds both up.
    answering(monkeypatch, {'prompt_tokens': 1000, 'completion_tokens': 0, 'total_tokens': 1000})
    asyncio.run(ask('Danke, und sonst?', session_id=saved(events)))
    assert cost_of(saved(events)) == {'usd': pytest.approx(0.01), 'requests': 1, 'estimated': 1}
    assert usage_costs.chat_costs(saved(events), request('alice')) == {
        'usd': pytest.approx(0.03 + 0.014 + 0.016 + 0.01),
        'requests': 6,
        'unknown': 0,
        'answers': 2,
    }
    with pytest.raises(Exception) as refused:
        usage_costs.chat_costs(saved(events), request('mallory'))
    assert refused.value.status_code == 404


def test_unknown_prices_and_own_models_are_kept_as_what_they_are(monkeypatch):
    usage_costs.save_prices('alice', {})
    answering(monkeypatch, {'prompt_tokens': 1000, 'completion_tokens': 100})
    assert cost_of(saved(asyncio.run(ask('Hallo')))) == {'usd': 0.0, 'requests': 1, 'unknown': 1}
    answering(monkeypatch, {'prompt_tokens': 1000, 'completion_tokens': 100}, url=LOCAL)
    assert cost_of(saved(asyncio.run(ask('Hallo')))) == {'usd': 0.0, 'requests': 0}
    # Nothing was asked: nothing is said about it.
    answering(monkeypatch, {})
    monkeypatch.setattr(usage_costs, 'note', lambda *args, **kwargs: None)
    assert cost_of(saved(asyncio.run(ask('Hallo')))) is None


def test_what_is_learned_from_an_answer_afterwards_joins_its_cost():
    _session('alice', 'learned')
    _messages('learned', [('user', 'Frage'), ('assistant', 'Antwort')])
    message = 'learned-msg-001'
    usage_costs.keep('alice', 'learned', message, {'cost': 0.01, 'estimated': 1})
    usage_costs.keep('alice', 'learned', message, {'cost': 0.03, 'estimated': 2, 'unknown': 1}, 0.05)
    assert cost_of('learned') == {'usd': 0.03, 'requests': 3, 'estimated': 2, 'unknown': 1, 'expected': 0.05}
    # Only in the own chat, and never without anything counted.
    usage_costs.keep('mallory', 'learned', message, {'cost': 9.0, 'reported': 1})
    usage_costs.keep('alice', 'learned', message, {})
    usage_costs.keep('alice', 'learned', 'gone', {'cost': 9.0, 'reported': 1})
    assert cost_of('learned')['usd'] == 0.03


def test_earlier_versions_stay_in_the_sum_of_the_chat():
    _session('alice', 'versions')
    _messages('versions', [('user', 'Frage'), ('assistant', 'Antwort')])
    usage_costs.keep('alice', 'versions', 'versions-msg-001', {'cost': 0.02, 'reported': 1})
    receipt = usage_costs.receipt({'cost': 0.01, 'reported': 1})
    with assistant.SessionLocal() as db:
        ChatMessageVersion.__table__.create(db.connection(), checkfirst=True)
        db.commit()
    chat_versions.add_answer('alice', 'versions', 'versions-msg-001', 'Antwort', 'Kurz.', receipt)
    assert cost_of('versions') == {'usd': 0.01, 'requests': 1}
    assert usage_costs.chat_total('alice', 'versions')['usd'] == pytest.approx(0.03)
    # A broken entry never breaks the sum.
    with assistant.SessionLocal() as db:
        row = db.query(ChatMessage).filter_by(session_id='versions', role='user').one()
        row.meta_data = '{"cost": {"usd": "viel", "requests": -4, "unknown": true}}'
        db.commit()
    assert usage_costs.chat_total('alice', 'versions')['usd'] == pytest.approx(0.03)


def test_a_stopped_answer_still_says_what_it_cost(monkeypatch):
    _session('alice', 'stopped')

    async def model(candidates, messages, **kwargs):
        try:
            yield 'data: {"delta":"Ich fange an"}\n\n'
            await asyncio.sleep(60)
        finally:
            # As in llm_core.stream_llm: counted outside the stopped task, a moment later.
            import contextvars

            counting = contextvars.copy_context()
            usage = {'prompt_tokens': 1000, 'completion_tokens': 10}
            asyncio.get_running_loop().run_in_executor(
                None, lambda: counting.run(usage_costs.note, ORIGIN, 'gpt-4o', usage)
            )

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)

    async def scenario():
        running = asyncio.create_task(ask('Frage', session_id='stopped'))
        while not run_lifecycle.is_running('alice', 'stopped'):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        await run_lifecycle.cancel_owned_run('alice', 'stopped')
        await asyncio.wait([running])
        for _ in range(50):
            await asyncio.sleep(0.1)
            if cost_of('stopped'):
                break

    asyncio.run(scenario())
    assert cost_of('stopped') == {'usd': pytest.approx(0.0102), 'requests': 1, 'estimated': 1}


def test_a_rewritten_answer_says_what_the_rewriting_cost(monkeypatch):
    _session('alice', 'rewritten')
    _messages('rewritten', [('user', 'Frage'), ('assistant', 'Eine lange Antwort.')])
    with assistant.SessionLocal() as db:
        ChatMessageVersion.__table__.create(db.connection(), checkfirst=True)
        db.commit()

    async def stream(url, model, messages, **kwargs):
        usage_costs.note(url, model, {'prompt_tokens': 100, 'completion_tokens': 50})
        yield 'data: {"delta":"Kurz."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, 'stream_llm', stream)
    body = answer_rewrite.RewriteRequest(provider='openai', model='gpt-4o', base_url=ORIGIN, how='shorter')

    async def connected():
        await asyncio.sleep(60)

    ask_for_it = request('alice', {})
    ask_for_it._receive = connected
    asyncio.run(answer_rewrite.rewrite_answer('rewritten', 'rewritten-msg-001', ask_for_it, body))
    assert cost_of('rewritten') == {'usd': pytest.approx(0.002), 'requests': 1, 'estimated': 1}


def test_before_a_larger_piece_of_work_an_estimate_is_given(monkeypatch):
    main = {'provider': 'openai', 'model': 'gpt-4o', 'base_url': ORIGIN}
    asyncio.run(model_roles.set_model_roles(request('alice', {'roles': {'main': main}})))
    research = usage_costs.estimated(request('alice'), 'research', **main)
    assert research == {'usd': pytest.approx(180_000 * 0.00001 + 30_000 * 0.00002), 'free': False}
    run = usage_costs.estimated(request('alice'), 'automation')
    assert run == {'usd': pytest.approx(0.33), 'free': False}
    assert usage_costs.estimated(request('alice'), 'automation', provider='openai') == run
    assert usage_costs.estimated(request('alice'), 'automation', deep=True) == research
    # Nothing is invented, and only connected models are asked about.
    nothing = {'usd': None, 'free': False}
    assert (
        usage_costs.estimated(request('alice'), 'research', **{**main, 'base_url': 'https://evil.example'}) == nothing
    )
    assert usage_costs.estimated(request('mallory'), 'automation') == nothing
    usage_costs.save_prices('alice', {})
    assert usage_costs.estimated(request('alice'), 'research', **main) == nothing
    assert usage_costs.expected('alice', 'research', {'base_url': LOCAL, 'model': 'x'}) == {'usd': 0.0, 'free': True}


def test_amounts_are_written_the_same_way_everywhere():
    words = [usage_costs.in_words(usd) for usd in (0, 0.004, 0.005, 0.0149, 0.994, 0.996, 1.2, 12)]
    assert words == [
        'unter 1 Cent',
        'unter 1 Cent',
        'etwa 1 Cent',
        'etwa 1 Cent',
        'etwa 99 Cent',
        'etwa 1,00 $',
        'etwa 1,20 $',
        'etwa 12,00 $',
    ]
    english = [usage_costs.in_words(usd, german=False) for usd in (0.001, 0.01, 0.02, 1.2)]
    assert english == ['less than 1 cent', 'about 1 cent', 'about 2 cents', 'about $1.20']
