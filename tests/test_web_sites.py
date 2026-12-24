"""Einstellungen → Websuche: „Nie besuchen“ and „Nur bestimmte Seiten besuchen“ (one check for every page read)."""

import test_assistant_credentials  # noqa: F401 - the synthetic assistant test environment
from assistant_patch import patch_assistant
from test_assistant_credentials import database  # noqa: F401 - fixture
import asyncio
from contextlib import contextmanager
import json
from types import SimpleNamespace

import httpx
import pytest

import myai.assistant as assistant
from myai import backup_archive, web_access, web_sites
from myai.assistant_context import approved_model, web_request
from myai.base.middleware import INTERNAL_TOOL_HEADER


@pytest.fixture
def lists(monkeypatch):
    stored = {}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: dict(stored) if owner == 'alice' else {})
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: True)
    return stored


@pytest.fixture
def authority(lists):
    token = approved_model.set(('https://synthetic.invalid', 'synthetic'))
    request = {'enabled': True, 'active': True, 'owner': 'alice', 'message': 'Segelboote https://public.example/'}
    web_token = web_request.set(request)
    yield request
    web_request.reset(web_token)
    approved_model.reset(token)


@pytest.fixture
def network(monkeypatch):
    """Synthetic web: every connection is recorded, redirects come from ``routes``."""
    entered, routes = [], {}

    @contextmanager
    def scope(url, **kwargs):
        entered.append(url)
        yield SimpleNamespace(addresses={'93.184.216.34'})

    def handler(request):
        url = str(request.url)
        if url in routes:
            return httpx.Response(302, headers={'location': routes[url]})
        page = f'<main>Seite {url}</main>'.encode()
        return httpx.Response(200, headers={'content-type': 'text/html'}, stream=httpx.ByteStream(page))

    monkeypatch.setattr(web_access, 'network_access', scope)
    monkeypatch.setattr(web_access, '_PinnedTransport', lambda ip: httpx.MockTransport(handler))
    return entered, routes


def test_entries_are_normalised_for_laypeople():
    assert web_sites.entry('HTTPS://WWW.Heise.DE:443/') == 'heise.de'
    assert web_sites.entry(' heise.de. ') == 'heise.de'
    assert web_sites.entry('http://www.heise.de/Thema/') == 'heise.de/thema'
    assert web_sites.entry('münchen.de') == web_sites.entry('xn--mnchen-3ya.de') == 'xn--mnchen-3ya.de'
    assert web_sites.entry('https://93.184.216.34/x') == '93.184.216.34/x'
    for bad in ('heise', 'ftp://heise.de', 'heise .de', 'https://user:pw@heise.de', '*.heise.de', '', 'a' * 301):
        with pytest.raises(ValueError):
            web_sites.entry(bad)


def test_subdomains_and_pages_below_count_but_lookalikes_do_not():
    assert web_sites.covers('heise.de', 'https://heise.de/')
    assert web_sites.covers('heise.de', 'https://sub.HEISE.de./news?x=1')
    assert web_sites.covers('www.heise.de', 'https://heise.de/xyz')
    assert web_sites.covers('heise.de/xyz', 'https://www.heise.de/xyz/artikel')
    assert web_sites.covers('münchen.de', 'https://www.xn--mnchen-3ya.de/rathaus')
    assert not web_sites.covers('heise.de', 'https://notheise.de/')
    assert not web_sites.covers('heise.de', 'https://heise.de.evil.example/')
    assert not web_sites.covers('heise.de/xyz', 'https://heise.de/xyzabc')
    assert not web_sites.covers('heise.de/xyz', 'https://heise.de/')


def test_never_visit_and_only_allowed_sites(lists):
    assert web_sites.refusal('https://heise.de/', 'alice') is None
    lists['myai_web_never'] = ['heise.de']
    assert 'Nie besuchen' in web_sites.refusal('https://www.heise.de/news', 'alice')
    lists.update(myai_web_only=True, myai_web_allowed=['example.org'])
    assert web_sites.refusal('https://docs.example.org/a', 'alice') is None
    assert 'Nur bestimmte Seiten besuchen' in web_sites.refusal('https://public.example/', 'alice')
    # „Nie besuchen“ wins over an allowed entry.
    lists['myai_web_allowed'].append('heise.de')
    assert 'Nie besuchen' in web_sites.refusal('https://heise.de/', 'alice')
    # An automation's own sites narrow further.
    lists.update(myai_web_only=False)
    assert 'Automation' in web_sites.refusal('https://public.example/', 'alice', ('shop.example',))
    assert web_sites.refusal('https://www.shop.example/p/1', 'alice', ('shop.example',)) is None
    # A broken stored list refuses every page instead of allowing it.
    lists['myai_web_never'] = 'heise.de'
    with pytest.raises(PermissionError, match='nicht lesbar'):
        web_sites.refusal('https://public.example/', 'alice')


def test_redirect_to_a_never_visited_site_stops_before_connecting(authority, lists, network):
    entered, routes = network
    lists['myai_web_never'] = ['blocked.example']
    routes['https://public.example/'] = 'https://sub.blocked.example/page'
    result = asyncio.run(web_access.execute_fetch('{"url":"https://public.example/"}', {}))
    assert result['exit_code'] == 1
    assert 'leitete weiter' in result['error'] and 'blocked.example' in result['error']
    assert entered == ['https://public.example/']
    # The person's own link to a never visited site is not opened either.
    authority['message'] = 'Lies https://blocked.example/x'
    result = asyncio.run(web_access.execute_fetch('{"url":"https://blocked.example/x"}', {}))
    assert result['exit_code'] == 1 and 'Nie besuchen' in result['error'] and len(entered) == 1


def test_search_drops_refused_hits_before_the_model_sees_them(authority, lists, monkeypatch):
    hits = [
        {'title': 'Gut', 'url': 'https://public.example/a', 'snippet': 'a'},
        {'title': 'Gesperrt', 'url': 'https://news.blocked.example/b', 'snippet': 'b'},
    ]
    monkeypatch.setattr(web_access, '_search_route', lambda owner: ('brave', 'synthetic-key'))
    monkeypatch.setattr(web_access, '_lookup', lambda *args: (list(hits), None))
    lists['myai_web_never'] = ['blocked.example']
    result = asyncio.run(web_access.execute_search('{"query":"Segelboote"}', {}))
    assert result['exit_code'] == 0
    assert [source['url'] for source in result['sources']] == ['https://public.example/a']
    assert 'blocked.example' not in result['output'] and authority['urls'] == {'https://public.example/a'}
    # A later change of the lists also holds for hits already in this turn's cache.
    lists['myai_web_never'].append('public.example')
    result = asyncio.run(web_access.execute_search('{"query":"Segelboote"}', {}))
    assert result['exit_code'] == 1 and 'nicht besucht' in result['error']


def test_automation_reads_only_its_own_sites(lists, network, monkeypatch):
    entered, routes = network
    monkeypatch.setattr(web_access, 'web_enabled_for', lambda owner: True)
    sites = web_sites.run_sites(['shop.example', 'https://www.example.org/preise'])
    assert web_access.page_digest('alice', 'https://shop.example/produkt', sites)
    routes['https://shop.example/weg'] = 'https://elsewhere.example/'
    with pytest.raises(PermissionError, match='Automation'):
        web_access.page_digest('alice', 'https://shop.example/weg', sites)
    lists['myai_web_never'] = ['shop.example']
    with pytest.raises(PermissionError, match='Nie besuchen'):
        web_access.page_digest('alice', 'https://shop.example/produkt', sites)
    assert entered == ['https://shop.example/produkt', 'https://shop.example/weg']


def test_automation_sites_are_checked_like_the_lists_and_reach_the_run(monkeypatch):
    from myai import schedules

    assert schedules._site('WWW.Heise.DE.') == 'heise.de'
    assert schedules._site('shop.example/produkt/1') == 'https://shop.example/produkt/1'
    with pytest.raises(Exception):
        schedules._site('kein-name')
    monkeypatch.setattr(schedules, '_model', lambda owner, item, prefs: {'provider': 'p', 'model': 'm'})
    monkeypatch.setattr(schedules, '_last_look', lambda item: None)
    monkeypatch.setattr(schedules, '_personality', lambda item, prefs: None)
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: True)
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {})
    item = {
        'title': 'Preise',
        'request': 'Neue Preise?',
        'sites': 'heise.de\nhttps://shop.example/p',
        'research': 'web',
    }
    body = schedules._chat_body(
        'alice', {**item, 'id': 'plan-1', 'repeat': 'once', 'timezone_name': 'Europe/Berlin'}, 'chat-1'
    )
    assert body['web_sites'] == ['heise.de', 'https://shop.example/p']
    assert web_sites.run_sites(body['web_sites']) == ('heise.de', 'shop.example/p')
    with pytest.raises(ValueError):
        web_sites.run_sites(['kein name'])


def test_research_never_reads_or_cites_a_refused_site(authority, lists, network, monkeypatch):
    import myai.deep_research_bridge as bridge

    entered, _ = network
    lists['myai_web_never'] = ['blocked.example']
    monkeypatch.setattr(bridge, 'search_available', lambda owner: True)
    monkeypatch.setattr(web_access, '_search_route', lambda owner: ('brave', 'synthetic-key'))
    monkeypatch.setattr(
        web_access,
        '_lookup',
        lambda *args: (
            [
                {'title': 'Gesperrt', 'url': 'https://blocked.example/boote', 'snippet': 'x'},
                {'title': 'Offen', 'url': 'https://public.example/boote', 'snippet': 'y'},
            ],
            None,
        ),
    )

    async def model(url, model, messages, **kwargs):
        prompt = messages[1]['content']
        if 'research strategist' in prompt:
            response = '{"sub_questions":["Segelboote"]}'
        elif 'Classify this' in prompt:
            response = 'general'
        elif 'planning web searches' in prompt:
            response = json.dumps(['Segelboote'])
        elif len(messages) > 2 and 'webpage' in str(messages[2]).lower():
            response = '{"summary":"Ein öffentlicher Fakt.","evidence":"Beleg"}'
        elif 'deciding whether' in prompt:
            response = 'YES — ausreichend.'
        else:
            response = 'Bericht mit Quelle.'
        yield 'data: ' + json.dumps({'delta': response}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(bridge, 'stream_llm', model)
    record = {'base_url': 'https://synthetic.invalid', 'model': 'synthetic', 'key': 'synthetic-key'}
    result = asyncio.run(bridge.run_deep_research('alice', record, 'Segelboote'))
    assert result['exit_code'] == 0, result
    assert [source['url'] for source in result['sources']] == ['https://public.example/boote']
    assert entered == ['https://public.example/boote']


def _request(owner, body=None, headers=None):
    async def get_json():
        return body

    return SimpleNamespace(state=SimpleNamespace(current_user=owner), json=get_json, headers=headers or {})


def test_only_the_person_changes_the_lists_in_the_settings(monkeypatch, tmp_path):
    from fastapi import HTTPException

    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    body = {'never': ['WWW.Heise.de', 'heise.de/', 'münchen.de'], 'only': True, 'allowed': ['example.org/Doku/']}
    saved = asyncio.run(web_sites.save_web_sites(_request('alice', body)))
    assert saved == {'never': ['heise.de', 'xn--mnchen-3ya.de'], 'only': True, 'allowed': ['example.org/doku']}
    assert web_sites.get_web_sites(_request('alice')) == saved
    assert web_sites.get_web_sites(_request('bob')) == {'never': [], 'only': False, 'allowed': []}
    for request, status in (
        (_request('alice', body, {INTERNAL_TOOL_HEADER: 'x'}), 403),
        (_request('alice', {**body, 'never': ['kein name']}), 422),
        (_request('alice', {**body, 'extra': 1}), 422),
        (_request('alice', {**body, 'never': ['a.de'] * 201}), 422),
    ):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(web_sites.save_web_sites(request))
        assert caught.value.status_code == status
    token = _request('alice', body)
    token.state.api_token = True
    with pytest.raises(HTTPException):
        asyncio.run(web_sites.save_web_sites(token))
    assert web_sites.get_web_sites(_request('alice')) == saved


def test_lists_go_into_backups():
    assert set(web_sites.KEYS) <= backup_archive._PREF_KEYS
    assert web_sites.valid_stored({'myai_web_never': ['heise.de'], 'myai_web_only': False})
    for broken in ({'myai_web_never': 'heise.de'}, {'myai_web_only': 'ja'}, {'myai_web_allowed': ['kein name']}):
        assert not web_sites.valid_stored(broken)


def test_an_automation_run_carries_its_sites_into_every_web_tool(monkeypatch, database):
    import myai.engine.agent_loop as loop
    from test_assistant_credentials import request, save

    save('alice', 'openai', 'gpt-synthetic', 'fake-key')
    calls, seen = [], []

    async def fake_model(candidates, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            call = {'id': 'search', 'name': 'web_search', 'arguments': json.dumps({'query': 'aktuelle Preise'})}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    async def fake_execute(block, **kwargs):
        seen.append(dict(web_request.get()))
        return ('web_search', {'response': 'synthetic source', 'exit_code': 0})

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', fake_model)
    monkeypatch.setattr(loop, 'execute_tool_block', fake_execute)

    async def run(body):
        response = await assistant.chat(request('alice', body))
        return [chunk async for chunk in response.body_iterator]

    body = {'provider': 'openai', 'message': 'aktuelle Preise', 'context': {'web': True}}
    asyncio.run(run({**body, 'web_sites': ['WWW.Shop.example', 'https://example.org/preise']}))
    assert seen[-1]['sites'] == ('shop.example', 'example.org/preise')
    with pytest.raises(Exception, match='Seitenliste'):
        asyncio.run(run({**body, 'web_sites': 'shop.example'}))


def test_addresses_that_cannot_be_matched_are_refused(lists):
    lists['myai_web_never'] = ['1.2.3.4', 'heise.de']
    for url in ('https://16909060/', 'https://0x1020304/', 'https://01.02.03.04/', 'https://1.2.772/'):
        assert 'keiner Webseite eindeutig' in web_sites.refusal(url, 'alice'), url
    assert 'Nie besuchen' in web_sites.refusal('https://1.2.3.4/x', 'alice')
    assert 'Nie besuchen' in web_sites.refusal('https://a_b.heise.de/', 'alice')
    assert web_sites.refusal('https://a_b.example.org/', 'alice') is None


def test_an_ip_address_on_the_list_counts_for_the_resolved_address(authority, lists, network, monkeypatch):
    entered, routes = network
    requested = []
    real = web_access._PinnedTransport
    monkeypatch.setattr(web_access, '_PinnedTransport', lambda ip: requested.append(ip) or real(ip))
    lists['myai_web_never'] = ['93.184.216.34']
    with pytest.raises(PermissionError, match='Nie besuchen'):
        web_access._download('https://public.example/')
    assert entered == ['https://public.example/'] and not requested
    # The same after a redirect to a name that resolves there.
    routes['https://public.example/'] = 'https://other.example/'
    lists['myai_web_never'] = ['other.example']
    with pytest.raises(PermissionError, match='leitete weiter'):
        web_access._download('https://public.example/')


def test_paths_are_compared_and_fetched_as_the_server_sees_them(lists):
    for url in (
        'https://heise.de/x/../geheim',
        'https://heise.de//geheim',
        'https://heise.de/./geheim',
        'https://heise.de/geheim;x',
        'https://heise.de/x/%2e%2e/geheim/',
    ):
        assert web_sites.covers('heise.de/geheim', url), url
    assert not web_sites.covers('heise.de/thema', 'https://heise.de/thema/../privat')
    lists.update(myai_web_only=True, myai_web_allowed=['heise.de/thema'])
    assert 'Nur bestimmte Seiten' in web_sites.refusal('https://heise.de/thema/../privat', 'alice')
    assert web_sites.clean_path('/a//b/./c/../d/') == '/a/b/d/' and web_sites.clean_path('') == '/'
    assert web_access._url('https://heise.de/thema/..//privat') == 'https://heise.de/privat'


def test_entry_length_counts_the_typed_text_and_backups_hold_normalised_entries():
    with pytest.raises(ValueError):
        web_sites.entry(' ' * 10 + 'heise.de' + ' ' * 300)
    assert not web_sites.valid_stored({'myai_web_never': ['WWW.heise.de']})
    assert not web_sites.valid_stored({'myai_web_never': ['heise.de', 'heise.de']})


def test_without_the_request_bound_web_there_is_no_other_way_out():
    from myai.engine.agent_tools.web_tools import WebFetchTool, WebSearchTool
    from myai.engine.deep_research import DeepResearcher

    for tool in (WebSearchTool(), WebFetchTool()):
        assert asyncio.run(tool.execute('{"url":"https://example.org/"}', {}))['exit_code'] == 1
    with pytest.raises(ValueError):
        DeepResearcher('m', llm_callback=lambda *a, **k: None)


def test_a_page_that_hangs_is_passed_over(authority, monkeypatch):
    import threading

    release = threading.Event()
    monkeypatch.setattr(web_access, 'PAGE_SECONDS', 0.05)
    monkeypatch.setattr(web_access, '_read_page', lambda url: release.wait(5))

    async def fetch():
        result = await web_access.execute_fetch('{"url":"https://public.example/"}', {})
        release.set()
        return result

    result = asyncio.run(fetch())
    assert result['exit_code'] == 1 and 'konnte nicht gelesen werden' in result['error']
