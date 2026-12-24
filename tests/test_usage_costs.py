"""Guthaben und Verbrauch: credit check with synthetic OpenRouter answers and local cost counting."""

import asyncio
import json
from contextlib import nullcontext

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from test_assistant_credentials import database, request, save  # noqa: E402,F401
from myai import assistant, schedules, usage_costs  # noqa: E402
from myai.api import prefs_routes  # noqa: E402

OPENROUTER = 'https://openrouter.ai/api/v1'


@pytest.fixture(autouse=True)
def costs_database(monkeypatch, tmp_path, database):
    engine = create_engine(f'sqlite:///{tmp_path / "costs.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    monkeypatch.setattr(core_database, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    usage_costs.forget_account()
    yield engine
    usage_costs.forget_account()
    engine.dispose()


def fake_openrouter(monkeypatch, answers):
    """answers: list of (status, body bytes) or 'offline'; returns the recorded calls."""
    calls = []

    class Response:
        def __init__(self, answer):
            self.answer = answer
            self.status_code = answer[0] if isinstance(answer, tuple) else 200

        async def __aenter__(self):
            if self.answer == 'offline':
                raise httpx.ConnectError('synthetic offline')
            return self

        async def __aexit__(self, *args):
            pass

        async def aiter_bytes(self):
            body = self.answer[1]
            for start in range(0, len(body), 1000):
                yield body[start : start + 1000]

    class Client:
        def __init__(self, **kwargs):
            calls.append({'client': kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def stream(self, method, url, **kwargs):
            calls[-1].update(method=method, url=url, headers=kwargs.get('headers'))
            return Response(answers.pop(0))

    monkeypatch.setattr('httpx.AsyncClient', Client)
    monkeypatch.setattr('myai.app.network.network_access', lambda url: nullcontext())
    return calls


def key_answer(**data):
    return 200, json.dumps({'data': data}).encode()


def account(owner='alice'):
    return asyncio.run(usage_costs.openrouter_account(owner))


def test_key_values_are_checked_before_use():
    clean = usage_costs.parse_key(
        {
            'data': {
                'is_free_tier': False,
                'limit': 10,
                'limit_remaining': 7.2,
                'usage_monthly': 2.8,
                'free_model_daily_requests': {'used': 3, 'limit': 50, 'remaining': 47},
            }
        }
    )
    assert clean == {
        'free_tier': False,
        'limit': 10.0,
        'limit_remaining': 7.2,
        'usage_monthly': 2.8,
        'free_requests': {'used': 3, 'limit': 50, 'remaining': 47},
    }
    broken = usage_costs.parse_key(
        {
            'data': {
                'is_free_tier': 'yes',
                'limit': float('inf'),
                'limit_remaining': float('nan'),
                'usage_monthly': True,
                'free_model_daily_requests': {'used': 1.5, 'limit': 50, 'remaining': '49'},
            }
        }
    )
    assert broken == {
        'free_tier': False,
        'limit': None,
        'limit_remaining': None,
        'usage_monthly': None,
        'free_requests': None,
    }
    for payload in (
        None,
        [],
        {'data': 'x'},
        {'data': {'limit_remaining': '7.20'}},
        {'data': {'limit_remaining': 1e30}},
    ):
        assert usage_costs.parse_key(payload)['limit_remaining'] is None
    # A key may overspend a little: a negative rest stays a number and counts as empty.
    assert usage_costs.parse_key({'data': {'limit_remaining': -0.25}})['limit_remaining'] == -0.25


def test_credit_is_asked_only_from_openrouter_and_at_most_every_few_minutes(monkeypatch):
    save('alice', 'openrouter', 'google/gemini-synthetic-flash', 'synthetic-key')
    calls = fake_openrouter(
        monkeypatch,
        [
            key_answer(limit=10, limit_remaining=0.6, usage_monthly=9.4, is_free_tier=False),
            key_answer(limit=10, limit_remaining=5, usage_monthly=5, is_free_tier=False),
        ],
    )
    view = account()
    assert view == {
        'state': 'ok',
        'free_tier': False,
        'remaining': 0.6,
        'limit': 10.0,
        'month': 9.4,
        'free_requests': None,
        'low': True,
        'empty': False,
        'free_low': False,
    }
    assert calls == [
        {
            'client': {'trust_env': False, 'follow_redirects': False, 'timeout': 10.0},
            'method': 'GET',
            'url': 'https://openrouter.ai/api/v1/key',
            'headers': {'Authorization': 'Bearer synthetic-key'},
        }
    ]
    assert account() == view and len(calls) == 1, 'the second look within five minutes uses the saved answer'
    # A key change goes through the provider check (myai.assistant._save with checked_key) and starts afresh.
    usage_costs._payment['alice'] = usage_costs.time.monotonic()
    assistant._save(
        'alice',
        {'provider': 'openrouter', 'model': 'google/gemini-synthetic-flash', 'api_key': 'other-synthetic-key'},
        checked_key=True,
    )
    assert asyncio.run(usage_costs.openrouter_account('alice', ask=False)) is None, 'nothing of the old key is shown'
    assert not usage_costs.payment_required('alice'), "the old key's empty account says nothing about the new one"
    assert account()['remaining'] == 5.0 and len(calls) == 2, 'another key is asked anew'
    assert account('bob') is None, 'without an OpenRouter key nothing is asked'
    assert len(calls) == 2


@pytest.mark.parametrize(
    ('answer', 'words'),
    [
        ((401, b'{"error":{"message":"User not found."}}'), 'kennt den gespeicherten Schlüssel nicht mehr'),
        ('offline', 'Keine Verbindung zu OpenRouter'),
        ((429, b'{}'), 'zu viele Anfragen'),
        ((200, b'{"data": {"limit_remaining": NaN, "limit": Infinity}}'), None),
        ((200, b'not json'), 'nennt das Guthaben gerade nicht'),
        ((200, b'{"data": {"label": "' + b'x' * 70_000 + b'"}}'), 'nennt das Guthaben gerade nicht'),
        ((302, b''), 'nennt das Guthaben gerade nicht'),
    ],
)
def test_credit_errors_and_broken_numbers_never_show_as_amounts(monkeypatch, answer, words):
    save('alice', 'openrouter', 'synthetic/helper:free', 'synthetic-key')
    fake_openrouter(monkeypatch, [answer])
    view = account()
    if words is None:
        assert view['state'] == 'ok' and view['remaining'] is None and view['limit'] is None and not view['low']
    else:
        assert view == {'state': 'error', 'message': view['message']} and words in view['message']
        assert 'synthetic-key' not in json.dumps(view)


def test_free_use_shows_the_daily_requests_instead_of_an_amount(monkeypatch):
    save('alice', 'openrouter', 'synthetic/helper:free', 'synthetic-key')
    fake_openrouter(
        monkeypatch,
        [
            key_answer(
                is_free_tier=True,
                limit=None,
                limit_remaining=None,
                usage_monthly=0,
                free_model_daily_requests={'used': 44, 'limit': 50, 'remaining': 6},
            )
        ],
    )
    view = account()
    assert view['free_tier'] and view['remaining'] is None and view['free_low'] and not view['low']
    assert view['free_requests'] == {'used': 44, 'limit': 50, 'remaining': 6}


def note(owner, url, model, usage, automation=None):
    paying = usage_costs.payer.set(owner)
    running = schedules.running.set(automation)
    try:
        usage_costs.note(url, model, usage)
    finally:
        schedules.running.reset(running)
        usage_costs.payer.reset(paying)


def test_costs_add_up_per_month_chat_and_automation():
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1000, 'completion_tokens': 100, 'cost': 0.25})
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 0.15}, 'plan-1')
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 0.25}, 'plan-1')
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 0.05}, 'plan-2')
    note('bob', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 9.0}, 'plan-1')
    summary = usage_costs.month_summary('alice')
    assert summary['all'] == {'usd': 0.7, 'answers': 4, 'unknown': 0, 'estimated': 0}
    assert summary['chats']['usd'] == 0.25 and summary['automations']['usd'] == pytest.approx(0.45)
    plans = usage_costs.by_automation('alice')
    assert plans['plan-1']['usd'] == pytest.approx(0.4) and plans['plan-1']['answers'] == 2
    assert plans['plan-2']['usd'] == 0.05
    assert usage_costs.by_automation('bob')['plan-1']['usd'] == 9.0
    # Another month counts on its own.
    usage_costs.add('alice', 'openrouter', 'paid/model', 'reported', 1, 1, 3.0, automation='plan-1', month='2020-01')
    assert usage_costs.by_automation('alice')['plan-1']['usd'] == pytest.approx(0.4)
    assert usage_costs.by_automation('alice', '2020-01')['plan-1']['usd'] == 3.0
    # Only twelve months stay: the next count removes older ones.
    usage_costs.add('alice', 'openrouter', 'paid/model', 'reported', 1, 1, 1.0, month='2026-01')
    assert usage_costs.by_automation('alice', '2020-01') == {}
    assert usage_costs._oldest_kept('2026-12') == '2026-01' and usage_costs._oldest_kept('2026-03') == '2025-04'


def test_learning_and_mail_rules_count_on_their_own(monkeypatch):
    """KS2: „Automatisch lernen“ and the mail rules count under their own mark, as part of the automations."""
    usage = {'prompt_tokens': 10, 'completion_tokens': 1}
    for mark, cost in ((usage_costs.LEARN, 0.2), (usage_costs.MAIL, 0.1), (usage_costs.MAIL, 0.05)):
        token = usage_costs.source.set(mark)
        try:
            note('alice', OPENROUTER, 'paid/model', {**usage, 'cost': cost})
        finally:
            usage_costs.source.reset(token)
    # An automation of the list stays its own, whatever else is set around it.
    token = usage_costs.source.set(usage_costs.MAIL)
    try:
        note('alice', OPENROUTER, 'paid/model', {**usage, 'cost': 0.4}, 'plan-1')
    finally:
        usage_costs.source.reset(token)
    note('alice', OPENROUTER, 'paid/model', {**usage, 'cost': 1.0})  # a chat
    summary = usage_costs.month_summary('alice')
    assert summary['learn']['usd'] == 0.2 and summary['learn']['answers'] == 1
    assert summary['mail']['usd'] == pytest.approx(0.15) and summary['mail']['answers'] == 2
    assert summary['automations']['usd'] == pytest.approx(0.75) and summary['chats']['usd'] == 1.0
    assert usage_costs.by_automation('alice')['plan-1']['usd'] == 0.4
    # Anything else set as a mark is not taken.
    token = usage_costs.source.set('~fremd')
    try:
        note('alice', OPENROUTER, 'paid/model', {**usage, 'cost': 2.0})
    finally:
        usage_costs.source.reset(token)
    assert usage_costs.month_summary('alice')['chats']['usd'] == 3.0


async def _learn_and_mail_marks(monkeypatch):
    from myai.engine import llm_core
    from myai import mail_chat, mail_workflows, upkeep

    seen = []

    async def stream(url, model, messages, **kwargs):
        seen.append(('learn', usage_costs.source.get()))
        yield 'data: ' + json.dumps({'delta': '{"lines": {}}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, 'stream_llm', stream)
    record = {'provider': 'openai', 'base_url': 'https://api.openai.com/v1', 'model': 'synthetic-small', 'key': 'k'}
    await upkeep.ask('alice', record, 'Regeln', 'Material', {'x': 1})

    async def answer(owner, messages, record):
        seen.append(('mail', usage_costs.source.get()))
        return {'text': '{"draft": "", "task": "", "task_quote": ""}'}

    async def model(owner):
        return {'kind': 'cloud'}

    monkeypatch.setattr(mail_workflows, 'local_mail_answer', answer, raising=False)
    monkeypatch.setattr(mail_chat, 'local_mail_answer', answer)
    monkeypatch.setattr(mail_workflows, '_offline_model', model)
    monkeypatch.setattr(mail_workflows, 'current', lambda owner, record: True)
    await mail_workflows._prepare_model('alice', {'draft': True, 'task': False}, 'Hallo', 'Text', lambda: None)
    return seen, usage_costs.source.get()


def test_the_learning_look_and_the_mail_rule_set_their_mark(monkeypatch):
    seen, after = asyncio.run(_learn_and_mail_marks(monkeypatch))
    assert seen == [('learn', usage_costs.LEARN), ('mail', usage_costs.MAIL)] and after == ''


def test_only_numbers_are_kept(costs_database):
    note(
        'alice',
        OPENROUTER,
        'paid/model',
        {
            'prompt_tokens': 5,
            'completion_tokens': 2,
            'cost': 0.01,
            'content': 'Geheimer Text',
            'prompt': 'Noch geheimer',
        },
    )
    with costs_database.connect() as connection:
        rows = connection.exec_driver_sql('select * from myai_usage_costs').fetchall()
    assert len(rows) == 1 and 'geheim' not in json.dumps([list(map(str, row)) for row in rows]).lower()


def test_broken_reported_costs_fall_back_to_list_prices_or_unknown():
    for bad in (float('nan'), float('inf'), -1, True, '0.5', 5000):
        note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1000, 'completion_tokens': 1000, 'cost': bad})
    summary = usage_costs.month_summary('alice')['all']
    assert summary == {'usd': 0.0, 'answers': 6, 'unknown': 6, 'estimated': 0}
    usage_costs.save_prices(
        'alice',
        usage_costs.catalog_prices(
            [
                {'id': 'paid/model', 'pricing': {'prompt': '0.000001', 'completion': '0.000002'}},
                {'id': 'openai/gpt-synthetic', 'pricing': {'prompt': '0.000003', 'completion': '0.00001'}},
                {'id': 'broken', 'pricing': {'prompt': 'NaN', 'completion': '0'}},
                {'id': 'twice', 'pricing': {'prompt': '0.1', 'completion': '0'}},
                {'id': 'twice', 'pricing': {'prompt': '0.2', 'completion': '0'}},
            ],
            ['paid/model', 'openai/gpt-synthetic', 'broken', 'twice'],
        ),
    )
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1000, 'completion_tokens': 1000, 'cost': float('nan')})
    # A direct provider is estimated when OpenRouter lists the same model.
    note('alice', 'https://api.openai.com/v1', 'gpt-synthetic', {'prompt_tokens': 1000, 'completion_tokens': 100})
    note('alice', 'https://api.openai.com/v1', 'gpt-unlisted', {'prompt_tokens': 1000, 'completion_tokens': 100})
    summary = usage_costs.month_summary('alice')
    assert summary['providers']['openrouter']['usd'] == pytest.approx(0.003)
    assert summary['providers']['openai'] == {'usd': pytest.approx(0.004), 'answers': 2, 'unknown': 1, 'estimated': 1}


def test_local_models_cost_nothing_and_other_servers_are_unknown():
    for url in (
        'http://127.0.0.1:11434/v1',
        'http://localhost:8080/v1',
        'http://192.168.1.20:11434/v1',
        'http://nas.local:8080/v1',
    ):
        note('alice', url, 'qwen3', {'prompt_tokens': 10, 'completion_tokens': 10})
    assert usage_costs.month_summary('alice')['all']['answers'] == 0
    note('alice', 'https://models.example.org/v1', 'own', {'prompt_tokens': 10, 'completion_tokens': 10, 'cost': 1})
    assert usage_costs.month_summary('alice')['providers'] == {
        'custom': {'usd': 0.0, 'answers': 1, 'unknown': 1, 'estimated': 0}
    }, 'a cost field only counts from openrouter.ai'
    paying = usage_costs.payer.set(None)
    try:
        usage_costs.note(OPENROUTER, 'paid/model', {'cost': 1})
    finally:
        usage_costs.payer.reset(paying)
    assert usage_costs.month_summary('alice')['all']['answers'] == 1, 'without a payer nothing is counted'


def test_automation_list_and_settings_show_this_months_costs(monkeypatch):
    schedules.create(
        'alice',
        schedules.definition(
            {'title': 'Nachrichten', 'request': 'Was gibt es Neues?', 'repeat': 'daily', 'time': '08:00'},
            'Europe/Berlin',
        ),
    )
    [item] = schedules.list_schedules('alice')
    assert item['cost_month'] is None
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 0.4}, item['id'])
    [item] = schedules.list_schedules('alice')
    assert item['cost_month'] == {'usd': 0.4, 'answers': 1, 'unknown': 0, 'estimated': 0}
    save('alice', 'openrouter', 'paid/model', 'synthetic-key')
    fake_openrouter(monkeypatch, [key_answer(limit=None, limit_remaining=None, usage_monthly=1.2, is_free_tier=False)])
    result = asyncio.run(usage_costs.costs(request('alice'), open=True))
    assert result['device']['automations']['usd'] == 0.4 and result['openrouter']['month'] == 1.2
    assert result['openrouter']['remaining'] is None and not result['openrouter']['low']
    assert result['credits_page'] == 'https://openrouter.ai/settings/credits'
    assert result['keys_page'] == 'https://openrouter.ai/settings/keys' and result['payment_required'] is False
    # A deleted automation's counts stay in the month, under no automation's name.
    schedules.delete('alice', item['id'])
    assert schedules.list_schedules('alice') == []
    assert set(usage_costs.by_automation('alice')) == {usage_costs.DELETED}
    assert usage_costs.month_summary('alice')['automations']['usd'] == 0.4


def test_a_real_chat_answer_counts_the_cost_openrouter_reports(monkeypatch):
    from contextlib import contextmanager

    import myai.app.network as network
    from myai import assistant

    save('alice', 'openrouter', 'paid/model', 'synthetic-key')
    usage = {'prompt_tokens': 1200, 'completion_tokens': 80, 'total_tokens': 1280, 'cost': 0.0042}

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        assert req.url.host == 'openrouter.ai'
        frames = [
            {'choices': [{'delta': {'content': 'Antwort'}}]},
            {'choices': [{'delta': {}, 'finish_reason': 'stop'}], 'usage': usage},
        ]
        text = ''.join('data: ' + json.dumps(frame) + '\n\n' for frame in frames) + 'data: [DONE]\n\n'
        return httpx.Response(200, text=text, headers={'content-type': 'text/event-stream'})

    client = httpx.AsyncClient
    monkeypatch.setattr(network, 'network_access', fake_network)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))

    async def run():
        response = await assistant.chat(request('alice', {'provider': 'openrouter', 'message': 'Hallo'}))
        return [chunk async for chunk in response.body_iterator]

    events = asyncio.run(run())
    assert not any('"error"' in chunk for chunk in events), events
    summary = usage_costs.month_summary('alice')
    assert summary['chats'] == {'usd': 0.0042, 'answers': 1, 'unknown': 0, 'estimated': 0}
    assert summary['automations']['answers'] == 0
    assert usage_costs.payer.get() is None


def test_openrouter_is_asked_by_itself_only_while_in_use(monkeypatch):
    save('alice', 'openrouter', 'paid/model', 'synthetic-key')
    calls = fake_openrouter(
        monkeypatch, [key_answer(limit=10, limit_remaining=4, is_free_tier=False) for _ in range(4)]
    )
    assert asyncio.run(usage_costs.costs(request('alice')))['openrouter'] is None and calls == []
    assert asyncio.run(usage_costs.costs(request('alice'), chat='openai'))['openrouter'] is None and calls == []
    # Einstellungen → Modelle open: asked; afterwards the known answer is shown without asking again.
    assert asyncio.run(usage_costs.costs(request('alice'), open=True))['openrouter']['remaining'] == 4.0
    assert asyncio.run(usage_costs.costs(request('alice')))['openrouter']['remaining'] == 4.0 and len(calls) == 1
    usage_costs.forget_account()
    assert asyncio.run(usage_costs.costs(request('alice'), chat='openrouter'))['openrouter'] and len(calls) == 2
    usage_costs.forget_account()
    from myai.api.prefs_routes import _update_for_user

    _update_for_user(
        'alice', lambda prefs: prefs.update(myai_persona_models={'user-analyst': 'openrouter'}), inherit_legacy=False
    )
    assert usage_costs.in_use('alice') and not usage_costs.in_use('bob')
    assert asyncio.run(usage_costs.costs(request('alice')))['openrouter'] and len(calls) == 3


def test_an_automation_on_openrouter_counts_as_in_use():
    schedules.create(
        'alice',
        schedules.definition(
            {
                'title': 'Preise',
                'request': 'Was kostet es?',
                'repeat': 'daily',
                'time': '08:00',
                'provider': 'openrouter',
            },
            'Europe/Berlin',
        ),
    )
    assert usage_costs.in_use('alice')


def test_parallel_looks_ask_once_and_failures_wait_longer(monkeypatch):
    save('alice', 'openrouter', 'paid/model', 'synthetic-key')
    calls = fake_openrouter(
        monkeypatch, [key_answer(limit=10, limit_remaining=4, is_free_tier=False), 'offline', 'offline']
    )

    async def both():
        return await asyncio.gather(usage_costs.openrouter_account('alice'), usage_costs.openrouter_account('alice'))

    first, second = asyncio.run(both())
    assert first == second and len(calls) == 1, 'two looks at the same time ask OpenRouter once'
    usage_costs.forget_account()
    assert account()['state'] == 'error'
    assert usage_costs._accounts['alice']['until'] - usage_costs.time.monotonic() <= usage_costs.ERROR_SECONDS
    usage_costs._accounts['alice']['until'] = 0
    assert account()['state'] == 'error' and len(calls) == 3
    assert usage_costs._accounts['alice']['until'] - usage_costs.time.monotonic() > usage_costs.ERROR_SECONDS, (
        'from the second failure in a row MyAI waits five minutes'
    )


def test_own_networks_cost_nothing():
    for url in ('http://100.101.102.103:11434/v1', 'http://[fd00::1]:8080/v1', 'http://169.254.1.1/v1'):
        assert usage_costs.provider_for(url) is None, url
    assert usage_costs.provider_for('https://8.8.8.8/v1') == 'custom'
    assert usage_costs.provider_for(OPENROUTER) == 'openrouter'


def test_prices_are_kept_apart_from_preferences():
    from myai.assistant import _owner_preferences

    usage_costs.save_prices('alice', {'paid/model': [0.000001, 0.000002]})
    assert not any('price' in key for key in _owner_preferences('alice'))
    assert usage_costs.estimate('alice', 'openrouter', 'paid/model', 1000, 1000) == pytest.approx(0.003)
    assert usage_costs.estimate('bob', 'openrouter', 'paid/model', 1000, 1000) is None


def _stream(monkeypatch, frames, *, status=200):
    from contextlib import contextmanager

    import myai.app.network as network
    from myai.assistant_context import approved_model
    from myai.engine import llm_core

    @contextmanager
    def fake_network(url):
        yield

    def handler(req):
        if status != 200:
            return httpx.Response(status, json={'error': {'code': status, 'message': 'Insufficient credits'}})
        text = ''.join('data: ' + json.dumps(frame) + '\n\n' for frame in frames)
        return httpx.Response(200, text=text, headers={'content-type': 'text/event-stream'})

    client = httpx.AsyncClient
    monkeypatch.setattr(network, 'network_access', fake_network)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))

    async def run(stop_after=None, before_end=None):
        approval = approved_model.set((OPENROUTER, 'paid/model'))
        paying = usage_costs.payer.set('alice')
        seen = []
        try:
            stream = llm_core.stream_llm(
                OPENROUTER,
                'paid/model',
                [{'role': 'user', 'content': 'x' * 400}],
                headers={'Authorization': 'Bearer synthetic-key'},
            )
            async for chunk in stream:
                seen.append(chunk)
                if before_end and chunk.startswith('data: [DONE]'):
                    before_end()
                if stop_after and len(seen) >= stop_after:
                    break
            await stream.aclose()
        finally:
            usage_costs.payer.reset(paying)
            approved_model.reset(approval)
        return seen

    return run


def test_a_stopped_answer_counts_with_tokens_so_far(monkeypatch):
    usage_costs.save_prices('alice', {'paid/model': [0.000001, 0.000002]})
    frames = [{'choices': [{'delta': {'content': 'a' * 40}}]}, {'choices': [{'delta': {'content': 'b' * 40}}]}]
    run = _stream(monkeypatch, frames)
    asyncio.run(run(stop_after=1))
    summary = usage_costs.month_summary('alice')['all']
    assert summary['answers'] == 1 and summary['estimated'] == 1
    # About 100 input tokens (400 characters) and 10 output tokens (40 characters) at the list price.
    assert summary['usd'] == pytest.approx(100 * 0.000001 + 10 * 0.000002, rel=0.2)


def test_an_answer_with_usage_counts_once(monkeypatch):
    usage = {'prompt_tokens': 100, 'completion_tokens': 10, 'cost': 0.5}
    frames = [
        {'choices': [{'delta': {'content': 'Antwort'}}]},
        {'choices': [{'delta': {}, 'finish_reason': 'stop'}], 'usage': usage},
    ]
    run = _stream(monkeypatch, frames + [])
    asyncio.run(run())
    assert usage_costs.month_summary('alice')['all'] == {'usd': 0.5, 'answers': 1, 'unknown': 0, 'estimated': 0}


def test_an_answer_without_a_usage_counts_before_it_ends(monkeypatch):
    # Its message is saved at its end, with what it cost.
    text = {'choices': [{'delta': {'content': 'Antwort'}}]}
    counted = {}
    run = _stream(monkeypatch, [text, {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}])
    with usage_costs.counting(counted):
        asyncio.run(run(before_end=lambda: counted.update(at_end=usage_costs.receipt(counted))))
    assert counted['at_end'] == {'usd': 0.0, 'requests': 1, 'unknown': 1}
    assert usage_costs.month_summary('alice')['all']['answers'] == 1


def test_openrouter_402_shows_until_an_answer_is_charged(monkeypatch):
    run = _stream(monkeypatch, [], status=402)
    chunks = asyncio.run(run())
    assert any(chunk.startswith('event: error') for chunk in chunks)
    assert usage_costs.payment_required('alice') and not usage_costs.payment_required('bob')
    assert usage_costs.month_summary('alice')['all']['answers'] == 0, 'a refused request costs nothing'
    assert asyncio.run(usage_costs.costs(request('alice')))['payment_required'] is True
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    assert not usage_costs.payment_required('alice')


def test_background_work_and_images_pay_too(monkeypatch):
    from myai import role_images, skill_learning, upkeep
    from myai.engine import llm_core

    seen = []

    async def fake_stream(url, model, messages, **kwargs):
        seen.append(usage_costs.payer.get())
        yield 'data: {"delta": "[]"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(llm_core, 'stream_llm', fake_stream)
    monkeypatch.setattr('myai.context_usage.snapshot', lambda *args, **kwargs: {'blocking': False})
    record = {'base_url': OPENROUTER, 'model': 'paid/model', 'key': 'synthetic-key'}
    with pytest.raises(ValueError):  # the synthetic answer is none; only who pays matters here
        asyncio.run(upkeep.ask('alice', record, 'a', 'b', {}))
    with pytest.raises(ValueError):
        asyncio.run(skill_learning._learn(record, {'request': 'a', 'answer': 'b', 'tools': []}, 'alice'))
    assert seen == ['alice', 'alice'] and usage_costs.payer.get() is None
    asyncio.run(
        role_images._count_cost(
            'alice',
            {'base_url': 'https://api.openai.com/v1'},
            'gpt-image-synthetic',
            {'usage': {'input_tokens': 10, 'output_tokens': 4000}},
        )
    )
    assert usage_costs.month_summary('alice')['providers']['openai'] == {
        'usd': 0.0,
        'answers': 1,
        'unknown': 1,
        'estimated': 0,
    }, 'image tokens are never priced as text'


def test_bereich_leeren_removes_the_counts():
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    note('bob', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})

    async def body():
        return {'confirm': 'LEEREN'}

    from types import SimpleNamespace

    alice = SimpleNamespace(state=SimpleNamespace(current_user='alice'), json=body)
    assert asyncio.run(usage_costs.clear_usage(alice)) == {'removed': 1}
    assert usage_costs.month_summary('alice')['all']['answers'] == 0
    assert usage_costs.month_summary('bob')['all']['answers'] == 1


def test_the_route_refuses_other_sites(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from myai.app.boundary import DemoBoundary

    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(is_configured=True, is_admin=lambda user: False)
    app.include_router(usage_costs.router)

    @app.middleware('http')
    async def sign_in(request: Request, call_next):
        request.state.current_user = request.headers.get('x-test-owner')
        return await call_next(request)

    app.add_middleware(DemoBoundary)
    monkeypatch.setenv('APP_PORT', '8765')
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        alice = {'x-test-owner': 'alice'}
        assert client.get('/api/myai/assistant/costs', headers=alice).status_code == 200
        other = client.get('/api/myai/assistant/costs', headers={**alice, 'origin': 'http://evil.example'})
        assert (other.status_code, other.json()['error']) == (403, 'SAME_ORIGIN_REQUIRED')
        cross = client.get('/api/myai/assistant/costs', headers={**alice, 'sec-fetch-site': 'cross-site'})
        assert cross.status_code == 403
        clear = client.post(
            '/api/myai/assistant/data/clear/usage',
            headers={**alice, 'origin': 'http://evil.example'},
            json={'confirm': 'LEEREN'},
        )
        assert clear.status_code == 403


def test_a_free_answer_does_not_end_the_402_note():
    usage_costs._payment['alice'] = usage_costs.time.monotonic()
    note('alice', OPENROUTER, 'free/model:free', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0})
    assert usage_costs.payment_required('alice'), 'a free model answers without credit'
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.002})
    assert not usage_costs.payment_required('alice')


def test_a_view_asked_long_ago_is_not_shown_without_asking(monkeypatch):
    save('alice', 'openrouter', 'paid/model', 'synthetic-key')
    fake_openrouter(monkeypatch, [key_answer(limit=10, limit_remaining=4, is_free_tier=False)])
    assert asyncio.run(usage_costs.openrouter_account('alice'))['remaining'] == 4.0
    assert asyncio.run(usage_costs.openrouter_account('alice', ask=False))['remaining'] == 4.0
    usage_costs._accounts['alice']['at'] -= usage_costs.STALE_SECONDS + 1
    assert asyncio.run(usage_costs.openrouter_account('alice', ask=False)) is None


def test_pictures_in_a_stopped_request_are_no_text_tokens():
    picture = 'data:image/png;base64,' + 'A' * 400_000
    meter = usage_costs.Meter(
        OPENROUTER,
        'paid/model',
        [
            {'role': 'system', 'content': 's' * 40},
            {
                'role': 'user',
                'content': [{'type': 'text', 'text': 't' * 40}, {'type': 'image_url', 'image_url': {'url': picture}}],
            },
        ],
    )
    assert meter.input_tokens == 20


def test_a_deleted_person_takes_counts_and_prices_along(costs_database):
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    note('bob', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    usage_costs.save_prices('alice', {'paid/model': [0.000001, 0.000002]})
    usage_costs._payment['alice'] = usage_costs.time.monotonic()
    usage_costs.forget_owner('alice')
    with costs_database.connect() as connection:
        owners = {row[0] for row in connection.exec_driver_sql('select owner from myai_usage_costs')}
        prices = connection.exec_driver_sql('select count(*) from myai_usage_prices').scalar()
    assert owners == {'bob'} and prices == 0 and not usage_costs.payment_required('alice')


def test_the_admin_route_deletes_a_persons_counts(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai.api.auth_routes import setup_auth_routes

    note('bob', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 1, 'completion_tokens': 1, 'cost': 0.01})
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'alice' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'alice',
        delete_user=lambda username, requesting: username.strip().lower() == 'bob',
    )
    app = FastAPI()
    app.include_router(setup_auth_routes(manager))
    with TestClient(app) as client:
        client.cookies.set('odysseus_session', 'admin-session')
        assert client.request('DELETE', '/api/auth/users', json={'username': 'Bob'}).json() == {'ok': True}
    assert usage_costs.month_summary('bob')['all']['answers'] == 0
    assert usage_costs.month_summary('alice')['all']['answers'] == 1


def test_the_admin_route_also_deletes_a_persons_monthly_limits_for_paid_data(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from myai import data_budget
    from myai.api.auth_routes import setup_auth_routes

    data_budget.set_limit('bob', 'messdienst', 5_000_000)
    data_budget.set_limit('alice', 'messdienst', 5_000_000)
    data_budget.settle(data_budget.reserve('bob', 'messdienst', 24_000), 24_000)
    manager = SimpleNamespace(
        get_username_for_token=lambda token: 'alice' if token == 'admin-session' else None,
        is_admin=lambda user: user == 'alice',
        delete_user=lambda username, requesting: username.strip().lower() == 'bob',
    )
    app = FastAPI()
    app.include_router(setup_auth_routes(manager))
    with TestClient(app) as client:
        client.cookies.set('odysseus_session', 'admin-session')
        assert client.request('DELETE', '/api/auth/users', json={'username': 'Bob'}).json() == {'ok': True}
    assert (
        data_budget.limit_of('bob', 'messdienst') is None and data_budget.state('bob', 'messdienst')['ausgegeben'] == 0
    )
    assert data_budget.limit_of('alice', 'messdienst') == 5_000_000


def test_together_list_prices_estimate_its_answers_and_keep_openrouters():
    usage_costs.save_prices('alice', {'paid/model': [0.000001, 0.000002]})
    # Together names dollars per million tokens; 0/0 and broken rows never became a price (model_catalog).
    usage_costs.save_prices(
        'alice', usage_costs.together_prices({'Qwen/Qwen3.8-Flash': [0.15, 0.47], 'bad': [True, 1]}), 'together'
    )
    together = 'https://api.together.xyz/v1'
    note('alice', together, 'Qwen/Qwen3.8-Flash', {'prompt_tokens': 10000, 'completion_tokens': 1000})
    note('alice', together, 'unlisted/model', {'prompt_tokens': 10000, 'completion_tokens': 1000})
    summary = usage_costs.month_summary('alice')['all']
    assert summary['estimated'] == 1 and summary['unknown'] == 1
    assert summary['usd'] == pytest.approx(10000 * 0.15e-6 + 1000 * 0.47e-6)
    # A newer OpenRouter list replaces only OpenRouter's prices, and the other way round.
    usage_costs.save_prices('alice', {'other/model': [0.000001, 0.000001]})
    assert usage_costs.estimate('alice', 'together', 'Qwen/Qwen3.8-Flash', 1000000, 0) == pytest.approx(0.15)
    assert usage_costs.estimate('alice', 'openrouter', 'paid/model', 1000, 1000) is None
    usage_costs.save_prices('alice', {}, 'together')
    assert usage_costs.estimate('alice', 'together', 'Qwen/Qwen3.8-Flash', 1000000, 0) is None
    assert usage_costs.estimate('alice', 'openrouter', 'other/model', 1000000, 0) == pytest.approx(1.0)
    # The prefix of an own list is never an OpenRouter model.
    assert (
        usage_costs.catalog_prices(
            [{'id': '@together/x', 'pricing': {'prompt': '0.1', 'completion': '0.1'}}], ['@together/x']
        )
        == {}
    )


def test_answers_counted_before_the_price_was_known_get_their_estimate_later():
    together = 'https://api.together.xyz/v1'
    note('alice', together, 'Qwen/Qwen3.8-Flash', {'prompt_tokens': 10000, 'completion_tokens': 1000})
    note('alice', together, 'Qwen/Qwen3.8-Flash', {'prompt_tokens': 10000, 'completion_tokens': 1000})
    assert usage_costs.month_summary('alice')['all'] == {'usd': 0.0, 'answers': 2, 'unknown': 2, 'estimated': 0}
    usage_costs.save_prices('alice', usage_costs.together_prices({'Qwen/Qwen3.8-Flash': [0.15, 0.47]}), 'together')
    note('alice', together, 'Qwen/Qwen3.8-Flash', {'prompt_tokens': 10000, 'completion_tokens': 1000})
    summary = usage_costs.month_summary('alice')['all']
    assert summary['answers'] == summary['estimated'] == 3 and summary['unknown'] == 0
    assert summary['usd'] == pytest.approx(3 * (10000 * 0.15e-6 + 1000 * 0.47e-6))


def test_the_costs_page_asks_together_for_its_prices_once_a_day(monkeypatch):
    note('alice', 'https://api.together.xyz/v1', 'Qwen/Qwen3.8-Flash', {'prompt_tokens': 1000000})
    asked = []

    async def fetch(target, key, limit):
        asked.append((target, key))
        return [{'id': 'Qwen/Qwen3.8-Flash', 'type': 'chat', 'pricing': {'input': 0.15, 'output': 0.47}}], 200

    monkeypatch.setattr(usage_costs, '_fetch', fetch)
    usage_costs.forget_account()
    # Without a key of the person nothing is asked; a page without a chat or the settings asks for nothing either.
    assert asyncio.run(usage_costs.costs(request('alice'), open=True))['device']['all']['unknown'] == 1
    save('alice', 'together', 'Qwen/Qwen3.8-Flash', 'synthetic-key')
    asyncio.run(usage_costs.costs(request('alice')))
    assert asked == []
    shown = asyncio.run(usage_costs.costs(request('alice'), chat='together'))['device']['all']
    assert shown['unknown'] == 0 and shown['usd'] == pytest.approx(0.15)
    assert asked == [('https://api.together.xyz/v1/models', 'synthetic-key')]
    # A model the list does not name stays unknown, and the list is not asked for again and again.
    note('alice', 'https://api.together.xyz/v1', 'unlisted/model', {'prompt_tokens': 10})
    asyncio.run(usage_costs.costs(request('alice'), open=True))
    assert len(asked) == 1


def test_a_direct_providers_prices_come_from_the_public_list_without_any_key(monkeypatch):
    asked = []

    async def fetch(target, key, limit):
        asked.append((target, key))
        price = {'prompt': '0.000003', 'completion': '0.000015', 'input_cache_read': '0.0000003'}
        return {'data': [{'id': 'anthropic/claude-synthetic-4.5', 'pricing': price}]}, 200

    monkeypatch.setattr(usage_costs, '_fetch', fetch)
    usage_costs.forget_account()
    save('alice', 'anthropic', 'claude-synthetic-4-5-20250929', 'synthetic-key')
    asyncio.run(usage_costs.costs(request('alice'), chat='anthropic'))
    asyncio.run(usage_costs.costs(request('alice'), chat='anthropic'))
    assert asked == [(OPENROUTER + '/models', None)]
    # The release date and the dash in the version are only another spelling of the same model.
    for name in ('claude-synthetic-4-5-20250929', 'claude-synthetic-4-5', 'claude-synthetic-4.5'):
        assert usage_costs.estimate('alice', 'anthropic', name, 1000, 100) == pytest.approx(0.0045)
    assert usage_costs.estimate('alice', 'anthropic', 'claude-synthetic-4', 1000, 100) is None


@pytest.mark.parametrize(
    ('url', 'usage'),
    [
        # Together AI, OpenAI and the like, DeepSeek: the cached part is in prompt_tokens.
        ('https://api.together.xyz/v1', {'prompt_tokens': 10000, 'cached_tokens': 9000}),
        (
            'https://api.together.xyz/v1',
            {'prompt_tokens': 10000, 'prompt_tokens_details': {'cached_tokens': 9000}},
        ),
        ('https://api.deepseek.com/v1', {'prompt_tokens': 10000, 'prompt_cache_hit_tokens': 9000}),
        # Anthropic counts it apart.
        ('https://api.anthropic.com', {'input_tokens': 1000, 'cache_read_input_tokens': 9000}),
    ],
)
def test_what_comes_from_the_cache_costs_less(url, usage):
    provider = usage_costs.provider_for(url)
    assert provider not in (None, 'custom')
    listed = usage_costs._listed_names(provider, 'some/model')[0]
    usage_costs.save_prices('alice', {'some': [1, 1]})
    with_cache = {listed.removeprefix('@together/'): [0.3e-6, 1.2e-6, 0.006e-6]}
    usage_costs.save_prices('alice', with_cache, 'together' if provider == 'together' else 'openrouter')
    output = {'completion_tokens': 100} if 'prompt_tokens' in usage else {'output_tokens': 100}
    note('alice', url, 'some/model', {**usage, **output})
    full = {**usage, **output}
    expected = 1000 * 0.3e-6 + 9000 * 0.006e-6 + 100 * 1.2e-6
    assert usage_costs.month_summary('alice')['all']['usd'] == pytest.approx(expected, abs=1e-6), full
    # Without a known cache price the full price counts (Anthropic's is documented: a tenth).
    usage_costs.clear('alice')
    usage_costs.save_prices(
        'alice',
        {name: entry[:2] for name, entry in with_cache.items()},
        'together' if provider == 'together' else 'openrouter',
    )
    note('alice', url, 'some/model', {**usage, **output})
    cached = 9000 * 0.3e-6 * (0.1 if provider == 'anthropic' else 1)
    expected = 1000 * 0.3e-6 + cached + 100 * 1.2e-6
    assert usage_costs.month_summary('alice')['all']['usd'] == pytest.approx(expected, abs=1e-6)


def test_broken_token_counts_never_make_an_answer_cheaper_or_negative():
    tokens = usage_costs._tokens
    assert tokens({'prompt_tokens': 10, 'cached_tokens': 99, 'completion_tokens': 5}) == (10, 5, 10, 0)
    assert tokens({'prompt_tokens': 10, 'prompt_tokens_details': 'x', 'cached_tokens': True}) == (10, 0, 0, 0)
    assert tokens({'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 3}) == (10, 5, 0, 0)
    # Thinking that is only in the total (Gemini, Grok) is paid for as well.
    assert tokens({'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 100}) == (10, 90, 0, 0)
    assert tokens({'input_tokens': 10, 'cache_creation_input_tokens': 40, 'output_tokens': 5}) == (50, 5, 0, 40)


def test_a_usage_that_grows_in_the_stream_counts_once_with_its_last_word(monkeypatch):
    text = {'choices': [{'delta': {'content': 'Hallo'}}]}
    growing = [{'choices': [{'delta': {}}], 'usage': {'prompt_tokens': 10, 'cost': cost}} for cost in (0.001, 0.002)]
    run = _stream(monkeypatch, [text, *growing, {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}])
    asyncio.run(run())
    summary = usage_costs.month_summary('alice')['all']
    assert summary['answers'] == 1 and summary['usd'] == pytest.approx(0.002)


def test_an_inner_piece_of_work_counts_for_the_outer_one_too():
    with usage_costs.counting({}) as outer:
        note('alice', OPENROUTER, 'paid/model', {'cost': 0.01})
        with usage_costs.counting({}) as inner:
            note('alice', OPENROUTER, 'paid/model', {'cost': 0.02})
            note('alice', 'http://localhost:11434/v1', 'own', {'prompt_tokens': 5})
    note('alice', OPENROUTER, 'paid/model', {'cost': 0.04})
    assert inner == {'cost': 0.02, 'reported': 1, 'free': 1}
    assert outer == {'cost': pytest.approx(0.03), 'reported': 2, 'free': 1}


def test_the_cap_counts_only_what_it_can_stop_and_goes_with_the_person():
    assert usage_costs.cap_state('alice') == {'limit': None, 'spent': 0.0, 'unknown': 0, 'reached': False}
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 0.4}, 'plan-1')
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1}, 'plan-1')
    note('alice', OPENROUTER, 'paid/model', {'prompt_tokens': 10, 'completion_tokens': 1, 'cost': 9.0})
    usage_costs.add('alice', 'openrouter', 'paid/model', 'reported', 1, 1, 9.0, automation=usage_costs.LEARN)
    usage_costs.add('alice', 'openrouter', 'paid/model', 'reported', 1, 1, 9.0, automation='plan-1', month='2020-01')
    usage_costs.set_cap('alice', 0.5)
    assert usage_costs.cap_state('alice') == {'limit': 0.5, 'spent': 0.4, 'unknown': 1, 'reached': False}
    record = {'provider': 'openrouter', 'model': 'paid/model', 'base_url': OPENROUTER}
    assert usage_costs.over_cap('alice', 'automation', record) == ''  # no price known: nothing is guessed
    # What a deleted automation cost was still spent.
    usage_costs.fold_deleted('alice', 'plan-1')
    usage_costs.set_cap('alice', 0.4)
    assert usage_costs.cap_state('alice')['reached']
    assert usage_costs.over_cap('alice', 'automation', record).startswith('Deine Monatsgrenze von 40 Cent')
    assert usage_costs.over_cap('bob', 'automation', record) == ''
    for bad in (-0.01, float('nan'), float('inf'), True, '5', usage_costs.MAX_CAP + 1):
        with pytest.raises(ValueError):
            usage_costs.set_cap('alice', bad)
    assert usage_costs.cap_state('alice')['limit'] == 0.4
    assert [usage_costs._exact(usd) for usd in (0, 0.5, 5.0, 2.5)] == ['0 Cent', '50 Cent', '5 $', '2,50 $']
    usage_costs.forget_owner('alice')
    assert usage_costs.cap_state('alice')['limit'] is None
