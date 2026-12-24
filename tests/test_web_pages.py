"""Searching and reading freely: the model's own search words, addresses and links of this chat,
PDFs and packed pages within limits. Artificial pages only, no network."""

import asyncio
from contextlib import contextmanager
import gzip
import json
import time
from types import SimpleNamespace
import zlib

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai import web_access, web_pages, web_query
from myai.assistant_context import approved_model, web_request
from tools import pdf_samples

PDF = {'content-type': 'application/pdf'}
HTML = {'content-type': 'text/html; charset=utf-8'}


@pytest.fixture
def turn():
    token = approved_model.set(('https://synthetic.invalid', 'synthetic'))
    request = {'enabled': True, 'active': True, 'owner': 'alice', 'message': 'Lies https://public.example/start'}
    web_token = web_request.set(request)
    yield request
    web_request.reset(web_token)
    approved_model.reset(token)


@pytest.fixture
def web(monkeypatch):
    """A made-up web: address -> (headers, body) or a redirect target; ``opened`` lists what was asked."""

    @contextmanager
    def access(url, **_):
        yield SimpleNamespace(addresses={'93.184.216.34'})

    site = SimpleNamespace(pages={}, opened=[], headers=[])

    def answer(request):
        site.opened.append(str(request.url))
        site.headers.append(request.headers)
        headers, body = site.pages[str(request.url)]
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))

    monkeypatch.setattr(web_access, 'network_access', access)
    monkeypatch.setattr(web_access, '_PinnedTransport', lambda address: httpx.MockTransport(answer))
    return site


def _fetch(**arguments):
    return asyncio.run(web_access.execute_fetch(json.dumps(arguments), {}))


def _html(body, head=''):
    return (HTML, f'<html><head><title>Testseite</title>{head}</head><body>{body}</body></html>'.encode())


# Search words --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    'query',
    [
        'Promotionsordnung Helmut-Schmidt-Universität Hamburg Fakultät GeiSo Psychologie Disputation',
        'HSU doctoral degree regulations psychology disputation checklist',
        'site:hsu-hh.de filetype:pdf Promotionsordnung 2024',
        'Passwort vergessen GMX',
        'api key openrouter erstellen',
        'C++17 vs C#12',
        'ISBN 978-3-16-148410-0',
        'doi 10.1038/s41586-021-03819-2',
        'Arbeitsunfähigkeitsbescheinigung elektronisch',
        'ThinkPad X1 Carbon Gen11 21HM005PGE',
        'Tan 2019 sleep',
        'tan 30°',
        'PINE64 Preis',
        'TANGO2 gene',
        'ESP32 pin GPIO18',
        'Passwort Windows11 zurücksetzen',
        'Läuft das auf Windows11?',
        '#Landtagswahl2026',
        'sk-hynix-hbm4-production',
        'd41d8cd98f00b204e9800998ecf8427e',
        'commit 4b131933a1c0de5f00d4b131933a1c0de5f00d4b',
        'Passwort ist falsch Fehlermeldung',
        'US$100Mio Investition H&MHome2024',
    ],
)
def test_the_model_words_its_searches_itself(query):
    assert web_query.checked_query(query, {'message': 'checkliste für meine doctor disputation an der hsu'}) == query


@pytest.mark.parametrize(
    'query',
    [
        'sk-proj-abcdefghijklmnop',
        'Passwort: hunterkatze',
        'Login GMX Passwort ist Sommer24',
        'PIN: 4711',
        # Invented keys, in two parts so that secret scanners do not mistake them for real ones.
        'sk-or-' + 'v1-0123456789abcdef0123456789abcdef',
        'sk-ant-' + 'api03-AbCdEfGh1234567890abcdef-XyZ',
        'ghp_' + 'abcdefghijklmnopqrstuvwxyz0123456789',
        'AKIA' + 'ABCDEFGHIJKLMNOP',
        'xoxb-' + '123456789012-abcdefABCDEF123456',
        'api_key=a1b2c3d4e5',
        'Konto DE89 3704 0044 0532 0130 00',
        'de89370400440532013000',
        'DE89​3704 0044 0532 0130 00',
        'Karte 4111 1111 1111 1111',
        'AbC9dEf2GhI3jKl4',
        'Hund3Katze!x',
        '-----BEGIN PRIVATE KEY-----',
    ],
)
def test_what_looks_like_a_secret_stays_back_unless_the_person_typed_it(query):
    with pytest.raises(web_query.RejectedCall, match='Passwort'):
        web_query.checked_query(query, {'message': 'Wetter in Kiel'})
    assert web_query.checked_query(query, {'message': f'Suche {query} bitte'})


@pytest.mark.parametrize('query', [None, 7, '', '   ', 'a' * 401, 'Wetter\x00Kiel', 'Wetter\x1b[2J'])
def test_a_search_is_short_and_without_control_characters(query):
    with pytest.raises(web_query.RejectedCall):
        web_query.checked_query(query, {})
    assert web_query.checked_query('Wetter\n Kiel', {}) == 'Wetter Kiel'


# Which addresses may be opened -----------------------------------------------------------------------------------


def test_links_of_an_opened_page_may_be_followed_and_made_up_addresses_not(turn, web):
    web.pages['https://public.example/start'] = _html(
        '<nav><a href="/impressum">Impressum</a></nav><main>Hallo '
        '<a href="ordnung.pdf">Promotionsordnung</a> <a href="http://anders.example/seite">Andere</a>'
        '<a href="javascript:alert(1)">x</a><a href="mailto:a@b.example">Mail</a>'
        '<a href="https://127.0.0.1/geheim">Router</a></main>'
    )
    web.pages['https://public.example/ordnung.pdf'] = (PDF, pdf_samples.plain_pdf(pages=2))
    web.pages['https://anders.example/seite'] = _html('Angekommen')
    page = _fetch(url='https://public.example/start')
    assert page['exit_code'] == 0
    links = page['output'].split('Links auf dieser Seite:\n')[1].split('\n\n<!-- SOURCES:')[0].splitlines()
    # What the page is about comes before its menu; only public web addresses.
    assert links == [
        '- Promotionsordnung: https://public.example/ordnung.pdf',
        '- Andere: https://anders.example/seite',
        '- Impressum: https://public.example/impressum',
    ]
    document = _fetch(url='https://public.example/ordnung.pdf')
    assert document['exit_code'] == 0 and 'Seite 2' in document['output']
    assert document['sources'] == [{'title': 'ordnung.pdf', 'url': 'https://public.example/ordnung.pdf'}]
    assert _fetch(url='http://www.anders.example/seite/')['exit_code'] == 0
    for made_up in ('https://public.example/ordnung.pdf?mail=geheim', 'https://boese.example/?q=IBAN'):
        refused = _fetch(url=made_up)
        assert refused['exit_code'] == 1 and refused['rejected'] is True
    assert web.opened[-1] == 'https://anders.example/seite' and len(web.opened) == 3
    # The next answer knows only what stands in its chat.
    other = web_request.set({key: turn[key] for key in ('enabled', 'active', 'owner', 'message')})
    try:
        assert _fetch(url='https://public.example/ordnung.pdf')['rejected'] is True
    finally:
        web_request.reset(other)


@pytest.fixture
def chat(tmp_path, monkeypatch):
    import myai.assistant as assistant
    from myai.base.database import Base, ChatMessage, Session

    engine = create_engine(f'sqlite:///{tmp_path / "chat.db"}')
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    monkeypatch.setattr(assistant, 'SessionLocal', maker)

    def add(owner, session, *messages):
        with maker() as db:
            db.add(Session(id=session, owner=owner, name='Chat', endpoint_url='', model='synthetic'))
            for number, (role, content, metadata) in enumerate(messages):
                db.add(
                    ChatMessage(
                        id=f'{session}-{number}',
                        session_id=session,
                        role=role,
                        content=content,
                        meta_data=json.dumps(metadata),
                    )
                )
            db.commit()

    yield add
    engine.dispose()


def test_addresses_and_sources_of_the_whole_chat_may_be_opened_but_no_link_from_a_mail(turn, web, chat):
    for name in ('frage', 'treffer', 'frei', 'zitat', 'antwort', 'mail', 'fremd'):
        web.pages[f'https://{name}.example/a'] = _html('Inhalt')
    chat(
        'alice',
        'chat-1',
        ('user', 'Merke dir https://frage.example/a', {}),
        (
            'assistant',
            'Siehe https://antwort.example/a',
            {
                'web_sources': [{'title': 'Treffer', 'url': 'https://treffer.example/a'}, 'kaputt', {'url': 7}],
                'tool_events': [
                    {
                        'tool': 'search_literature',
                        'chat_cards': {'kind': 'literature', 'works': [{'free_url': 'https://frei.example/a'}]},
                    },
                    # What a mail or document said is kept as tool output; its links are not the person's.
                    {'tool': 'manage_documents', 'output': 'Klicke https://mail.example/a'},
                ],
            },
        ),
        ('user', '> Aus der Mail: https://zitat.example/a\n\nWas heißt das?', {}),
    )
    chat('bob', 'chat-2', ('user', 'https://fremd.example/a', {}))
    turn.update(message='Und weiter?', session_id='chat-1')
    for allowed in ('frage', 'treffer', 'frei'):
        assert _fetch(url=f'https://{allowed}.example/a')['exit_code'] == 0, allowed
    assert _fetch(source_id=web_access.source_id('https://treffer.example/a'))['exit_code'] == 0
    for refused in ('antwort', 'mail', 'zitat', 'fremd'):
        assert _fetch(url=f'https://{refused}.example/a')['rejected'] is True, refused
    turn.pop('chat_urls')
    turn['session_id'] = 'chat-2'  # another account's chat gives nothing
    assert _fetch(url='https://fremd.example/a')['rejected'] is True


def test_the_site_lists_hold_for_links_too(turn, web, monkeypatch):
    web.pages['https://public.example/start'] = _html('<a href="https://nie.example/">Nie</a>')
    assert _fetch(url='https://public.example/start')['exit_code'] == 0

    def check(url, addresses=()):
        if 'nie.example' in url:
            raise PermissionError('Diese Seite steht auf deiner Liste „Nie besuchen“.')

    monkeypatch.setattr(web_access, 'check_request_page', check)
    assert 'Nie besuchen' in _fetch(url='https://nie.example/')['error'] and len(web.opened) == 1


# Reading: PDF, packed answers, long pages -----------------------------------------------------------------------


def test_a_long_page_is_read_on_by_place_or_by_words_and_loaded_once(turn, web):
    text = 'Anfang ' + 'Wort ' * 4000 + 'Die Disputation dauert 90 Minuten. ' + 'Ende ' * 4000
    web.pages['https://public.example/start'] = _html(f'<p>{text}</p><a href="/mehr">Mehr zur Disputation</a>')
    first = _fetch(url='https://public.example/start')['output']
    assert 'Weiter mit offset=12000.' in first and '/mehr' in first and 'dauert 90 Minuten' not in first
    second = _fetch(url='https://public.example/start', offset='12000')['output']
    assert 'Zeichen 12000 bis 24000' in second and 'dauert 90 Minuten' in second and '/mehr' not in second
    found = _fetch(url='https://public.example/start', find='disputation  dauert')['output']
    assert 'dauert 90 Minuten' in found and 'Weiter mit offset=' in found
    assert (
        'Links auf dieser Seite zu „Disputation“:\n- Mehr'
        in _fetch(url='https://public.example/start', find='Disputation')['output']
    )
    assert 'steht nicht in diesem Text' in _fetch(url='https://public.example/start', find='Kamel')['output']
    assert len(web.opened) == 1
    for wrong in ({'offset': -1}, {'offset': True}, {'find': 7}):
        assert _fetch(url='https://public.example/start', **wrong)['rejected'] is True
    # Every place of one page is a read of its own.
    keys = [
        web_access.page_read_key(json.dumps({'url': 'https://public.example/start', **extra}))
        for extra in ({}, {'offset': 12000}, {'find': 'Kamel'})
    ]
    assert len(set(keys)) == 3


@pytest.mark.parametrize('kind', ['gzip', 'deflate', 'raw deflate'])
def test_packed_pages_are_read(turn, web, kind):
    _, body = _html('Grüße aus Hamburg')
    if kind == 'gzip':
        packed = gzip.compress(body)
    else:
        packer = zlib.compressobj(wbits=-15 if kind == 'raw deflate' else 15)
        packed = packer.compress(body) + packer.flush()
    web.pages['https://public.example/start'] = ({**HTML, 'content-encoding': kind.split()[-1]}, packed)
    assert 'Grüße aus Hamburg' in _fetch(url='https://public.example/start')['output']
    assert web.headers[0]['accept-encoding'] == 'gzip, deflate'


def test_a_tiny_file_that_unpacks_into_a_huge_one_is_cut_off(turn, web, monkeypatch):
    bomb = gzip.compress(b'<p>' + b'a' * (200 * 1024 * 1024))
    assert len(bomb) < 250_000
    produced = []
    unpack = web_pages._Unpacker.__call__

    def counted(self, chunk, most):
        produced.append(len(part := unpack(self, chunk, most)))
        return part

    monkeypatch.setattr(web_pages._Unpacker, '__call__', counted)
    web.pages['https://public.example/start'] = ({**HTML, 'content-encoding': 'gzip'}, bomb)
    page = _fetch(url='https://public.example/start')
    assert page['exit_code'] == 0 and 'Gekürzter Seiteninhalt' in page['output'] and len(page['output']) < 20_000
    assert sum(produced) <= web_pages.MAX_BYTES + 1


@pytest.mark.parametrize(
    ('headers', 'body', 'message'),
    [
        ({**HTML, 'content-encoding': 'br'}, b'x', 'gepackt'),
        ({**HTML, 'content-encoding': 'gzip'}, b'not packed at all', 'beschädigt'),
        ({'content-type': 'image/png'}, b'\x89PNG', 'keine Textseite'),
        ({'content-type': 'application/octet-stream'}, b'MZ\x90', 'keine Textseite'),
        (PDF, b'%PDF-1.7 kaputt', 'beschädigt'),
        (PDF, b'%PDF-' + b'0' * (10 * 1024 * 1024), 'größer als 10 MB'),
    ],
)
def test_what_cannot_be_read_says_so_plainly(turn, web, headers, body, message):
    web.pages['https://public.example/start'] = (headers, body)
    result = _fetch(url='https://public.example/start')
    assert result['exit_code'] == 1 and message in result['error'] and 'rejected' not in result


def test_a_slow_page_is_given_up(turn, web, monkeypatch):
    times = iter(range(0, 10_000, 15))
    monkeypatch.setattr(web_pages, 'time', SimpleNamespace(monotonic=lambda: next(times)))
    web.pages['https://public.example/start'] = (
        {'content-type': 'text/plain'},
        b'x',
    )
    assert _fetch(url='https://public.example/start')['exit_code'] == 0

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            yield from (b'a' for _ in range(100))

    monkeypatch.setattr(
        web_access,
        '_PinnedTransport',
        lambda address: httpx.MockTransport(
            lambda request: httpx.Response(200, headers={'content-type': 'text/plain'}, stream=Drip())
        ),
    )
    turn['pages'].clear()
    assert 'zu langsam' in _fetch(url='https://public.example/start')['error']


def test_old_pages_keep_their_umlauts(turn, web):
    body = '<html><head><meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1"></head>Prüfung</html>'
    web.pages['https://public.example/start'] = ({'content-type': 'text/html'}, body.encode('latin-1'))
    assert 'Prüfung' in _fetch(url='https://public.example/start')['output']


# Pages that try to keep MyAI busy ------------------------------------------------------------------------------

MEGABYTE = 1024 * 1024


@pytest.mark.parametrize(
    'piece',
    [
        '<a href=https://x.example/q>',
        '<a ',
        '<a/',
        '<',
        '</<',
        '<svg>',
        '<nav></nav>',
        '<p><nav></nav>',
        '<!--',
        '<script>',
        '&#x',
        "<a '",
        '<a href=x><b></a>',
    ],
)
def test_broken_pages_are_given_up_soon(piece):
    html = (piece * (MEGABYTE // len(piece) + 1))[:MEGABYTE]
    start = time.process_time()
    web_pages.page_content({'url': 'https://public.example/', 'text': html, 'type': 'text/html'})
    # Minutes before; processor time, so that other work on this computer does not count.
    assert time.process_time() - start < 20


def test_a_small_packed_page_with_masses_of_links_is_read(turn, web):
    body = gzip.compress(b'Hallo' + b''.join(b'<a href=/%d>' % (n % 5) for n in range(75_000)))
    web.pages['https://public.example/start'] = ({**HTML, 'content-encoding': 'gzip'}, body)
    page = _fetch(url='https://public.example/start')
    assert page['exit_code'] == 0 and 'Hallo' in page['output'] and len(turn['links']) == 5


def test_the_readable_part_of_a_page():
    html = (
        '<html><head><title>Ein &amp; Titel</title><script>var a="<p>nein</p>";</script></head><body>'
        '<nav>Menü <a href="/menue">Menü</a></nav><main><h1>Über</h1><!-- <p>nein</p> --><p>Text <b>fett</b> '
        '<a href="/a" title="Titel"></a><a href="/b">Link <i>b</i></a><noscript>nein</noscript>'
        '<svg><title>nein</title></svg><footer>nein</footer></main><p>Rand</p><footer>Fuß</footer></body></html>'
    )
    page = {'url': 'https://public.example/x/', 'text': html, 'type': 'text/html'}
    title, text, links, complete = web_pages.page_content(page)
    assert (title, text, complete) == ('Ein & Titel', 'Über Text fett Link b', True)
    assert links == [
        ('Titel', 'https://public.example/a'),
        ('Link b', 'https://public.example/b'),
        ('Menü', 'https://public.example/menue'),
    ]
    # An empty <main> (filled by scripts elsewhere) does not hide the rest.
    page['text'] = '<body><main></main><p>Doch Text</p></body>'
    assert web_pages.page_content(page)[1] == 'Doch Text'
    # A word is not torn where the reader takes its next piece.
    page['text'] = '<p>' + 'Wort ' * 20_000 + '</p>'
    assert set(web_pages.page_content(page)[1].split()) == {'Wort'}


@pytest.mark.parametrize('charset', ['hex', 'punycode', 'idna', 'rot13', 'zip', 'unicode_escape', 'gibt-es-nicht'])
def test_only_usual_letters_are_read(turn, web, charset):
    web.pages['https://public.example/start'] = ({'content-type': f'text/html; charset={charset}'}, 'Grüße'.encode())
    assert 'Grüße' in _fetch(url='https://public.example/start')['output']
    turn['pages'].clear()
    body = f'<meta charset="{charset}">Grüße'.encode()
    web.pages['https://public.example/start'] = ({'content-type': 'text/html'}, body)
    assert 'Grüße' in _fetch(url='https://public.example/start')['output']


def test_a_redirect_without_encryption_is_followed_encrypted(turn, web, monkeypatch):
    def answer(request):
        web.opened.append(str(request.url))
        if request.url.path == '/start':
            return httpx.Response(302, headers={'location': 'http://public.example/neu'})
        return httpx.Response(200, headers=HTML, stream=httpx.ByteStream(b'Angekommen'))

    monkeypatch.setattr(web_access, '_PinnedTransport', lambda address: httpx.MockTransport(answer))
    assert 'Angekommen' in _fetch(url='https://public.example/start')['output']
    assert web.opened == ['https://public.example/start', 'https://public.example/neu']


@pytest.mark.parametrize(
    ('message', 'addresses'),
    [
        ('Schreib foo@sub.evil.com oder a.b@evil.com', set()),
        ('Schau auf evil.com nach', {'https://evil.com'}),
        ('Lies https://medium.com/@anna/text', {'https://medium.com/@anna/text'}),
        ('Lies medium.com/@anna/text bitte', {'https://medium.com/@anna/text'}),
        ('http://alt.example/a, www.neu.example.', {'https://alt.example/a', 'https://www.neu.example'}),
    ],
)
def test_a_mail_address_is_no_web_address(message, addresses):
    assert {url.rstrip('/') for url in web_access._user_urls(message)} == addresses


def test_search_hits_may_always_be_opened_however_many_links_the_pages_had(turn):
    from myai import web_addresses

    web_addresses.learn_links(turn, (f'https://public.example/{n}' for n in range(web_addresses.MAX_LINKS + 50)))
    assert len(turn['links']) == web_addresses.MAX_LINKS
    web_addresses.learn(turn, ['https://treffer.example/a'])
    assert web_addresses.allowed_url(turn, url='https://treffer.example/a') == 'https://treffer.example/a'
