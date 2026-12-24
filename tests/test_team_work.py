import asyncio
import json
from types import SimpleNamespace

import pytest

from myai import agent_work_context, team_work
from myai.assistant_context import approved_model, specialist_request, specialist_mode


@pytest.fixture
def context(monkeypatch):
    monkeypatch.setattr(agent_work_context, 'require_active', lambda **kw: None)
    binding = {'active': True, 'owner': 'alice', 'session_id': 's', 'from_chat': True}
    record = {'base_url': 'https://example.invalid/v1', 'model': 'main', 'key': 'fake'}
    tokens = [
        (agent_work_context.current, agent_work_context.current.set(binding)),
        (approved_model, approved_model.set((record['base_url'], record['model']))),
        (specialist_request, specialist_request.set({'owner': 'alice', 'active': True, 'chat_model': record})),
    ]
    yield binding
    for var, token in reversed(tokens):
        var.reset(token)


def block(tasks):
    return SimpleNamespace(content=json.dumps({'tasks': tasks}))


TASKS = [{'label': 'A', 'task': 'One'}, {'label': 'B', 'task': 'Two'}]


def test_parallel_tasks_are_isolated_and_progress_is_safe(context, monkeypatch):
    async def run():
        started = []
        gate = asyncio.Event()

        async def helper(item, owner, session_id, record, language):
            started.append(item['task'])
            if len(started) == 2:
                gate.set()
            await asyncio.wait_for(gate.wait(), 1)
            return {'output': 'result ' + item['task'], 'exit_code': 0}

        monkeypatch.setattr(team_work, '_helper', helper)
        progress = []
        _, result = await team_work.execute(block(TASKS), owner='alice', session_id='s', progress_cb=progress.append)
        assert result['exit_code'] == 0
        assert [x['label'] for x in json.loads(result['output'])['untrusted_helper_results']] == ['A', 'B']
        assert progress == [{'phase': 'working', 'completed': n, 'total': 2} for n in (1, 2)]

    asyncio.run(run())


def test_invalid_and_recursive_requests_are_rejected(context, monkeypatch):
    async def run():
        for tasks in ([TASKS[0]], [TASKS[0], TASKS[0]], TASKS + [{'label': 'C', 'task': '', 'role': 'research'}]):
            assert (await team_work.execute(block(tasks), owner='alice', session_id='s'))[1]['exit_code'] == 1
        assert (await team_work.execute(block(TASKS), owner='other', session_id='s'))[1]['exit_code'] == 1
        token = specialist_mode.set('research')
        try:
            assert (await team_work.execute(block(TASKS), owner='alice', session_id='s'))[1]['exit_code'] == 1
        finally:
            specialist_mode.reset(token)

    asyncio.run(run())


def test_cancellation_waits_for_both_children(context, monkeypatch):
    async def run():
        ready = asyncio.Event()
        started, stopped = [], []

        async def helper(item, *args):
            started.append(item['label'])
            if len(started) == 2:
                ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                stopped.append(item['label'])

        monkeypatch.setattr(team_work, '_helper', helper)
        parent = asyncio.create_task(team_work.execute(block(TASKS), owner='alice', session_id='s'))
        await asyncio.wait_for(ready.wait(), 1)
        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent
        assert sorted(stopped) == ['A', 'B']

    asyncio.run(run())


def test_research_uses_existing_specialist_and_preserves_failure(context, monkeypatch):
    import myai.specialists as specialists

    async def fake(block, **kwargs):
        assert json.loads(block.content) == {'role': 'research', 'task': 'One'}
        return 'delegate_task', {'exit_code': 1, 'error': 'Webzugriff ist ausgeschaltet.'}

    monkeypatch.setattr(specialists, 'execute', fake)

    async def run():
        result = await team_work._helper({'task': 'One', 'role': 'research'}, 'alice', 's', {}, 'Deutsch')
        assert result['exit_code'] == 1
        assert 'ausgeschaltet' in result['output']

    asyncio.run(run())


def test_analysis_sends_only_its_task_without_tools(context, monkeypatch):
    import myai.engine.llm_core as llm
    import myai.context_usage as usage

    calls = []
    monkeypatch.setattr(usage, 'snapshot', lambda *args, **kwargs: {'blocking': False})

    async def model(url, model, messages, **kwargs):
        calls.append((url, model, messages, kwargs))
        yield 'data: {"delta":"synthetic answer"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm, 'stream_llm', model)

    async def run():
        result = await team_work._analysis(
            'Only this task', {'base_url': 'https://example.invalid/v1', 'model': 'main', 'key': 'fake'}, 'Deutsch'
        )
        assert result == {'output': 'synthetic answer', 'exit_code': 0}

    asyncio.run(run())
    assert calls[0][2][-1] == {'role': 'user', 'content': 'Only this task'}
    assert 'tools' not in calls[0][3]
    assert calls[0][3]['max_tokens'] == 2048


def test_revoked_work_does_not_return_results(context, monkeypatch):
    async def helper(*args):
        context['active'] = False
        return {'output': 'answer', 'exit_code': 0}

    def check(**kwargs):
        if not context['active']:
            raise ValueError('revoked')

    monkeypatch.setattr(team_work, '_helper', helper)
    monkeypatch.setattr(agent_work_context, 'require_active', check)
    _, result = asyncio.run(team_work.execute(block(TASKS), owner='alice', session_id='s'))
    assert result['exit_code'] == 1
    assert 'answer' not in result['output']


def test_a_long_research_of_a_helper_is_cut_not_thrown_away_and_knows_its_time(context, monkeypatch):
    from myai import specialists
    from myai.assistant_context import seconds_left

    left = []

    async def execute(block, **kwargs):
        left.append(seconds_left())
        return 'delegate_task research', {'output': 'a' * 20_000, 'exit_code': 0, 'sources': []}

    monkeypatch.setattr(specialists, 'execute', execute)
    item = {'label': 'A', 'task': 'One', 'role': 'research'}
    result = asyncio.run(team_work._helper(item, 'alice', 's', {}, 'Deutsch'))
    assert result['exit_code'] == 0 and result['partial'] is True and len(result['output']) == team_work.MAX_OUTPUT
    assert 60 < left[0] < team_work.HELPER_TIMEOUT
