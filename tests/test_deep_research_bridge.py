import test_assistant_credentials  # Configure the synthetic assistant test environment.
import asyncio
import json
from types import SimpleNamespace

import pytest

from myai.assistant_context import approved_model, web_request
import myai.deep_research_bridge as bridge

RECORD = {'base_url': 'https://model.example/v1', 'model': 'research-model', 'key': 'synthetic-key'}


async def run_bound(owner='alice', record=RECORD, message='Segelboote', task='Segelboote', **kwargs):
    model_token = approved_model.set((RECORD['base_url'], RECORD['model']))
    web_token = web_request.set({'owner': 'alice', 'enabled': True, 'active': True, 'message': message, 'urls': set()})
    try:
        return await bridge.run_deep_research(owner, record, task, **kwargs)
    finally:
        web_request.reset(web_token)
        approved_model.reset(model_token)


def test_real_researcher_two_rounds_and_sources(monkeypatch):
    calls, searches, progress = [], [], []
    monkeypatch.setattr(bridge, 'search_available', lambda owner: owner == 'alice')

    async def model(url, model, messages, **kwargs):
        assert (url, model) == (RECORD['base_url'], RECORD['model'])
        assert kwargs['headers'] and 'synthetic-key' in str(kwargs['headers'])
        assert messages[0]['content'].endswith('Deutsch')
        calls.append(messages)
        prompt = messages[1]['content']
        if 'research strategist' in prompt:
            response = '{"sub_questions":["Segelboote"]}'
        elif 'Classify this' in prompt:
            response = 'general'
        elif 'planning web searches' in prompt:
            response = json.dumps(['Segelboote' if not searches else 'Segelboote aktuell'])
        elif len(messages) > 2 and 'webpage' in str(messages[2]).lower():
            response = '{"summary":"Ein öffentlicher Fakt.","evidence":"Beleg"}'
        elif 'updating an evolving' in prompt:
            response = 'Bericht mit Quelle.'
        elif 'deciding whether' in prompt:
            response = 'YES — ausreichend.'
        else:
            response = 'Abschlussbericht mit Quelle.'
        yield 'data: ' + json.dumps({'delta': response}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def search(content, ctx):
        query = json.loads(content)['query']
        searches.append(query)
        return {'exit_code': 0, 'sources': [{'url': f'https://example.org/{len(searches)}', 'title': 'Quelle'}]}

    async def fetch(content, ctx):
        url = json.loads(content)['url']
        return {'exit_code': 0, 'output': 'Öffentlicher Seitentext', 'sources': [{'url': url, 'title': 'Quelle'}]}

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', search)
    monkeypatch.setattr(bridge, 'execute_fetch', fetch)
    result = asyncio.run(run_bound(language_instruction='Deutsch', progress=progress.append))
    assert result['exit_code'] == 0, result
    assert len(searches) == 2 and len(result['sources']) == 2
    assert result['stats']['Rounds'] == 2 and 'Abschlussbericht' in result['output']
    assert {'planning', 'searching', 'reading', 'analyzing', 'writing'} <= {p['phase'] for p in progress}
    assert len(calls) >= 9


def test_duplicate_queries_and_unchanged_evidence_do_not_repeat_work(monkeypatch):
    searches, fetched, syntheses = [], [], []
    url = 'https://example.org/sailing'
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)

    async def model(_url, _name, messages, **kwargs):
        prompt = messages[1]['content']
        if 'planning web searches' in prompt:
            response = (
                '["Segelboote", "  Segelboote ", "Segelboote"]'
                if not searches
                else '["Segelboote", "Segelboote aktuell", "Segelboote aktuell"]'
            )
        elif len(messages) > 2 and 'webpage' in str(messages[2]).lower():
            response = '{"summary":"Ein öffentlicher Fakt.","evidence":"Beleg"}'
        elif 'updating an evolving' in prompt:
            syntheses.append(prompt)
            response = 'Zwischenbericht mit Quelle.'
        elif 'deciding whether' in prompt:
            response = 'YES'
        else:
            response = f'Bericht mit Quelle {url}.'
        yield 'data: ' + json.dumps({'delta': response}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def search(content, _ctx):
        searches.append(json.loads(content)['query'])
        return {'exit_code': 0, 'sources': [{'url': url, 'title': 'Segelboote'}]}

    async def fetch(content, _ctx):
        fetched.append(json.loads(content)['url'])
        return {'exit_code': 0, 'output': 'Öffentlicher Seitentext', 'sources': [{'url': url}]}

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', search)
    monkeypatch.setattr(bridge, 'execute_fetch', fetch)
    result = asyncio.run(run_bound(message='Segelboote aktuell'))
    assert result['exit_code'] == 0 and url in result['output']
    assert searches == ['Segelboote', 'Segelboote aktuell']
    assert fetched == [url] and len(syntheses) == 1


@pytest.mark.parametrize('failure, expected_fetches', [('recovers', 2), ('transient', 2), ('permanent', 1)])
def test_rediscovered_page_gets_at_most_one_retry(monkeypatch, failure, expected_fetches):
    searches, fetched = [], []
    url = 'https://example.org/sailing'
    stable_url = 'https://example.org/boatyard'
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)

    async def model(_url, _name, messages, **kwargs):
        prompt = messages[1]['content']
        if 'planning web searches' in prompt:
            response = json.dumps([f'Segelboote {len(searches)}'])
        elif len(messages) > 2 and 'webpage' in str(messages[2]).lower():
            response = '{"summary":"Ein öffentlicher Fakt.","evidence":"Beleg"}'
        elif 'deciding whether' in prompt:
            response = 'YES' if failure == 'recovers' else 'NO'
        else:
            response = 'Bericht mit Quelle.'
        yield 'data: ' + json.dumps({'delta': response}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def search(content, _ctx):
        searches.append(json.loads(content)['query'])
        return {'exit_code': 0, 'sources': [{'url': source} for source in (url, url, stable_url)]}

    async def fetch(content, _ctx):
        source = json.loads(content)['url']
        fetched.append(source)
        if source == url and (failure != 'recovers' or fetched.count(url) == 1):
            return {'exit_code': 1, 'error': 'Abruf fehlgeschlagen', 'retryable': failure != 'permanent'}
        return {'exit_code': 0, 'output': 'Öffentlicher Seitentext'}

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', search)
    monkeypatch.setattr(bridge, 'execute_fetch', fetch)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 0, result
    assert fetched.count(url) == expected_fetches and fetched.count(stable_url) == 1
    assert result['stats']['URLs'] == 2
    assert len(searches) == (2 if failure == 'recovers' else 3)
    expected_sources = {stable_url, url} if failure == 'recovers' else {stable_url}
    assert {source['url'] for source in result['sources']} == expected_sources
    assert result['partial'] is (failure != 'recovers')
    assert ('Abruf fehlgeschlagen' in result['output']) is (failure != 'recovers')


@pytest.mark.parametrize('case', ['owner', 'target', 'disabled', 'key'])
def test_preflight_never_calls_model(monkeypatch, case):
    monkeypatch.setattr(bridge, 'search_available', lambda owner: case != 'key')

    async def forbidden(*a, **kw):
        raise AssertionError('model must not be called')
        yield

    monkeypatch.setattr(bridge, 'stream_llm', forbidden)

    async def go():
        mt = approved_model.set((RECORD['base_url'], RECORD['model']))
        wt = web_request.set({'owner': 'alice', 'enabled': case != 'disabled', 'message': 'Segelboote'})
        try:
            return await bridge.run_deep_research(
                'bob' if case == 'owner' else 'alice',
                {**RECORD, 'model': 'other'} if case == 'target' else RECORD,
                'Segelboote',
            )
        finally:
            web_request.reset(wt)
            approved_model.reset(mt)

    assert asyncio.run(go())['exit_code'] == 1


def test_a_secret_in_a_query_of_the_research_never_reaches_the_network(monkeypatch):
    import myai.search_settings as settings
    import myai.web_access as web

    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    monkeypatch.setattr(settings, 'search_choice', lambda owner: 'brave' if owner == 'alice' else None)
    monkeypatch.setattr(settings, 'read_search_key', lambda owner: 'key')
    monkeypatch.setattr(web, '_download', lambda *a: pytest.fail('must not access network'))

    async def model(*a, **kw):
        prompt = a[2][1]['content']
        result = '["Passwort: geheimes-wort"]' if 'planning web searches' in prompt else 'general'
        yield 'data: ' + json.dumps({'delta': result}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(bridge, 'stream_llm', model)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 1 and 'Passwort' in result['error']


def test_revoked_research_callback_cannot_start_another_model_request(monkeypatch):
    from myai.assistant_context import WEB_DISABLED

    class Researcher:
        def __init__(self, *args, llm_callback, **kwargs):
            self.llm = llm_callback

        async def research(self, task, prior_findings=None):
            web_request.get()['active'] = False
            return await self.llm([{'role': 'user', 'content': task}], 0, 100, 2)

    monkeypatch.setattr(bridge, 'DeepResearcher', Researcher)
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    monkeypatch.setattr(bridge, 'stream_llm', lambda *a, **kw: pytest.fail('revoked research called the model'))
    assert asyncio.run(run_bound()) == {'error': WEB_DISABLED, 'exit_code': 1, 'sources': []}


def test_cancel_waits_for_parallel_search_cleanup(monkeypatch):
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    started, cleaned = [], []

    async def model(*a, **kw):
        prompt = a[2][1]['content']
        answer = '["Segelboote", "Segelboote aktuell"]' if 'planning web searches' in prompt else 'general'
        yield 'data: ' + json.dumps({'delta': answer}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def search(content, ctx):
        started.append(content)
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.append(content)

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', search)

    async def go():
        task = asyncio.create_task(run_bound())
        while len(started) < 2:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(cleaned) == 2

    asyncio.run(go())


def test_empty_model_and_search_failure_are_not_success(monkeypatch):
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)

    async def empty_model(*a, **kw):
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(bridge, 'stream_llm', empty_model)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 1 and 'Modell' in result['error']

    async def model(*a, **kw):
        prompt = a[2][1]['content']
        answer = '["Segelboote"]' if 'planning web searches' in prompt else 'general'
        yield 'data: ' + json.dumps({'delta': answer}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def failed_search(*a):
        return {'exit_code': 1, 'error': 'Brave ist nicht erreichbar'}

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', failed_search)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 1 and result['error'] == 'Brave ist nicht erreichbar'


def test_research_model_error_uses_provider_status_without_returning_raw_content(monkeypatch):
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)

    async def rejected(*a, **kw):
        yield 'event: error\ndata: {"status":429,"raw":"untrusted-provider-data"}\n\n'

    monkeypatch.setattr(bridge, 'stream_llm', rejected)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 1
    assert 'Kontingent' in result['error'] and 'untrusted-provider-data' not in result['error']


def test_the_planner_gets_the_task_and_words_its_searches_itself(monkeypatch):
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    captured = []

    async def model(*a, **kw):
        prompt = a[2][1]['content']
        if 'planning web searches' in prompt:
            captured.append(prompt)
            answer = '[]'
        else:
            answer = 'general'
        yield 'data: ' + json.dumps({'delta': answer}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(bridge, 'stream_llm', model)
    result = asyncio.run(run_bound(message='Segelboote privateswort', task='Segelboote Regatta'))
    assert result['exit_code'] == 1 and 'keine Suchanfragen erstellt' in result['error']
    assert 'Segelboote Regatta' in captured[0] and 'privateswort' not in captured[0]
    assert 'Allowed words' not in captured[0]


@pytest.mark.parametrize(
    ('scenario', 'reason', 'partial'),
    [
        ('round_limit', 'round_limit', True),
        ('time_limit', 'time_limit', True),
        ('enough_at_limit', 'enough_evidence', False),
    ],
)
def test_completion_reason_and_partial_with_real_researcher(monkeypatch, scenario, reason, partial):
    original = bridge.DeepResearcher

    class LimitedResearcher(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.max_rounds = 2

        def _time_exceeded(self):
            return scenario == 'time_limit' and self.round_count > 1

    monkeypatch.setattr(bridge, 'DeepResearcher', LimitedResearcher)
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    searches = []
    conclusion = '\n\nFazit mit [Quelle](https://example.org/1).'
    report_at_cap = ('Wort ' * (bridge.MAX_MODEL_OUTPUT_CHARS // 5))[
        : bridge.MAX_MODEL_OUTPUT_CHARS - len(conclusion)
    ] + conclusion

    async def model(*a, **kw):
        prompt = a[2][1]['content']
        if 'planning web searches' in prompt:
            answer = json.dumps(['Segelboote' if not searches else 'Segelboote aktuell'])
        elif len(a[2]) > 2 and 'webpage' in str(a[2][2]).lower():
            answer = '{"summary":"Verwertbarer Fakt", "evidence":"Beleg"}'
        elif 'updating an evolving' in prompt:
            answer = 'Quellenbericht'
        elif 'deciding whether' in prompt:
            answer = 'YES' if scenario == 'enough_at_limit' else 'NO'
        elif 'Write a research report answering' in prompt:
            answer = report_at_cap
        else:
            answer = 'general'
        yield 'data: ' + json.dumps({'delta': answer}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def search(content, ctx):
        searches.append(content)
        return {'exit_code': 0, 'sources': [{'url': f'https://example.org/{len(searches)}', 'title': 'Quelle'}]}

    async def fetch(content, ctx):
        return {'exit_code': 0, 'output': 'Öffentlicher Text', 'sources': []}

    monkeypatch.setattr(bridge, 'stream_llm', model)
    monkeypatch.setattr(bridge, 'execute_search', search)
    monkeypatch.setattr(bridge, 'execute_fetch', fetch)
    result = asyncio.run(run_bound())
    assert result['exit_code'] == 0, result
    assert result['completion_reason'] == reason
    assert result['stats']['Completion reason'] == reason
    assert result['partial'] is partial
    assert result['output'].startswith('Hinweis:') is partial
    assert len(result['sources']) == (1 if scenario == 'time_limit' else 2)
    assert result['output'].endswith(report_at_cap)


@pytest.mark.parametrize(('left', 'most', 'rounds'), [(None, 900, 900), (720, 720, 480), (200, 200, 130)])
def test_a_research_from_the_chat_ends_within_the_time_left(monkeypatch, left, most, rounds):
    times = []

    class Researcher:
        def __init__(self, *args, max_time, llm_callback, search_callback, **kwargs):
            times.append(max_time)
            self.llm, self.search = llm_callback, search_callback

        async def research(self, *args, **kwargs):
            clock[0] = most + 1
            assert await self.search('Segelboote') == []
            with pytest.raises(TimeoutError):
                await self.llm([], 0.3, 100, 60)
            raise RuntimeError

    clock = [0]
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    monkeypatch.setattr(bridge, 'seconds_left', lambda: left)
    monkeypatch.setattr(bridge, 'DeepResearcher', Researcher)
    monkeypatch.setattr(bridge, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(bridge, 'execute_search', lambda *args: pytest.fail('too late for a search'))
    monkeypatch.setattr(bridge, 'stream_llm', lambda *args, **kwargs: pytest.fail('too late for the model'))
    assert asyncio.run(run_bound())['exit_code'] == 1
    assert times == [rounds]
