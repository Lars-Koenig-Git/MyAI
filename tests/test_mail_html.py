"""Mail HTML for display: allowlist only, no scripts, no remote loads; synthetic data."""

import asyncio
import base64
import sys
import time
from pathlib import Path

from myai import mail_accounts  # noqa: E402

HOSTILE = (
    '<b>Hallo</b><script>steal()</script><img src="https://tracker.example/p.gif">'
    '<img src="data:image/png;base64,AAAA" alt="Logo"><a href="javascript:alert(1)">x</a>'
    '<a href="data:text/html,boom">d</a><a href="https://example.org/">Link</a>'
    '<form action="https://evil.example"><input name="pw"></form><iframe src="https://evil.example"></iframe>'
    '<style>@import url(https://evil.example/a.css)</style><p onclick="steal()" style="color:red">Text</p>'
    '<svg><script>steal()</script></svg><object data="x"></object><!-- hidden -->'
)


def test_only_harmless_markup_stays():
    html = mail_accounts._safe_html(HOSTILE)
    for gone in (
        '<script',
        'steal()',
        'tracker.example',
        'javascript:',
        'data:text',
        '<form',
        '<input',
        '<iframe',
        '<style',
        '@import',
        'onclick',
        '<svg',
        '<object',
        'hidden',
    ):
        assert gone not in html, gone
    assert '<b>Hallo</b>' in html and '<p style="color:red">Text</p>' in html
    assert 'src="data:image/png;base64,AAAA"' in html
    assert '<a href="https://example.org/" target="_blank" rel="noopener noreferrer nofollow">Link</a>' in html


def test_too_large_or_empty_html_falls_back_to_text():
    assert mail_accounts._safe_html('') is None
    assert mail_accounts._safe_html('<p>x</p>' * 100_000) is None


def test_reading_returns_text_for_myai_and_safe_html_for_the_eye(monkeypatch):
    raw = b'<p>Termin <b>Dienstag</b></p><script>x()</script>'

    async def get(provider, access, *, message_id=None, params=None, folder='all', html=False):
        if provider == 'google':
            return {
                'id': 'm1',
                'labelIds': [],
                'payload': {'mimeType': 'text/html', 'body': {'data': base64.urlsafe_b64encode(raw).decode()}},
            }
        return {'id': 'm1', 'body': {'contentType': 'html', 'content': raw.decode()}}

    monkeypatch.setattr(mail_accounts, '_get', get)
    for provider in ('google', 'microsoft'):
        opened = asyncio.run(mail_accounts._read_message(provider, 'token', 'm1', html=True))
        assert 'Termin' in opened['body'] and '<' not in opened['body'] and 'x()' not in opened['body']
        assert opened['body_html'] == '<p>Termin <b>Dienstag</b></p>'
        # MyAI's own reading (summary, questions, rules) never builds the HTML.
        assert 'body_html' not in asyncio.run(mail_accounts._read_message(provider, 'token', 'm1'))


def test_plain_text_mail_has_no_html():
    async def get(provider, access, *, message_id=None, params=None, folder='all', html=False):
        return {'id': 'm1', 'body': {'contentType': 'text', 'content': 'Nur Text'}}

    original = mail_accounts._get
    mail_accounts._get = get
    try:
        opened = asyncio.run(mail_accounts._read_message('microsoft', 'token', 'm1', html=True))
    finally:
        mail_accounts._get = original
    assert opened['body'] == 'Nur Text' and opened['body_html'] is None


def test_links_only_leave_myai_and_styles_load_nothing():
    html = mail_accounts._safe_html(
        '<a href="/api/myai/x">rel</a><a href="//evil.example/x">proto</a><a href="#top">frag</a>'
        '<a href=" data:text/html,x">space</a><a href="da\tta:text/html,x">tab</a><a href="\x01data:x">ctl</a>'
        '<a href="mailto:a@example.org">mail</a><img src=" data:image/png;base64,AA">'
        '<p style="background:url(https://track.example/p)">u</p><p style="background:image-set(\'x\' 1x)">i</p>'
        '<p style="color:blue">ok</p>'
    )
    assert html.count('href=') == 1 and 'href="mailto:a@example.org"' in html
    for gone in ('/api/myai', 'evil.example', '#top', 'data:text', 'track.example', 'image-set'):
        assert gone not in html, gone
    assert 'style="color:blue"' in html and 'data:image/png' in html


def test_deep_markup_shows_as_text_instead_of_stalling():
    assert mail_accounts._safe_html('<div>' * 20000) is None


def test_outlook_asks_for_html_only_for_display(monkeypatch):
    prefers = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def _request(self, method, url, headers):
            prefers.append(headers['Prefer'])

            class Response:
                status_code = 200

                def raise_for_status(self):
                    pass

                def json(self):
                    return {'id': 'm1', 'body': {'contentType': 'text', 'content': 'x'}}

            return Response()

    monkeypatch.setattr(mail_accounts, 'CalendarTokenClient', Client)
    asyncio.run(mail_accounts._read_message('microsoft', 'token', 'm1'))
    asyncio.run(mail_accounts._read_message('microsoft', 'token', 'm1', html=True))
    assert ['body-content-type="text"' in prefers[0], 'body-content-type="html"' in prefers[1]] == [True, True]


# MyAI reads the text of an HTML mail without building a tree of it.
NEWSLETTER = (
    '<!DOCTYPE html PUBLIC "x"><html xmlns:o="urn"><head><title>Angebot</title><style>.a{x}</style>'
    '<!--[if mso]><xml><o:x>1</o:x></xml><![endif]--></head><body><!--[if !mso]><!--><table><tr>'
    '<td>Preis: <b>3&nbsp;&euro;</b><br/>Müller &amp; Söhne<td>Gr&uuml;&szlig;e<o:p></o:p></table><!--<![endif]-->'
    '<nav>Übersicht</nav><footer>Impressum</footer><noscript>n</noscript><template>t</template>'
    '<script>if(a<b){"</p>"}</script><svg><text>Logo</text></svg><pre>  x\n   y</pre>5 < 6'
)


def test_the_text_of_a_mail_is_the_same_as_a_tree_gives():
    from bs4 import BeautifulSoup

    tree = BeautifulSoup(NEWSLETTER, 'html.parser')
    for item in tree(['script', 'style', 'template', 'noscript']):
        item.decompose()
    text = mail_accounts._html_to_text(NEWSLETTER)
    assert text == tree.get_text('\n', strip=True)
    assert 'Preis:\n3\xa0€\nMüller & Söhne\nGrüße' in text and 'Impressum' in text and '<!' not in text


def test_an_empty_comment_or_a_large_picture_hides_no_text():
    assert mail_accounts._html_to_text('<p>Vorn<!--><p>Mitte<!---><p>Ende<!-- weg --!>.') == 'Vorn\nMitte\nEnde\n.'
    picture = '<img alt="Logo" src="data:image/png;base64,' + 'iVBORw0K/+' * 1_000_000 + '">'
    started = time.monotonic()
    assert mail_accounts._html_to_text('<p>Vorn</p>' + picture + '<p>Ende</p>') == 'Vorn\nEnde'
    assert time.monotonic() - started < 3


def test_a_mail_that_is_cut_says_so(monkeypatch):
    monkeypatch.setattr('myai.web_html.MAX_SECONDS', -1)
    assert mail_accounts._html_to_text('<p>Vorn</p>' * 5000).endswith('[Der Rest ließ sich nicht lesen.]')


def test_a_prepared_mail_does_not_keep_myai_busy():
    for markup in (
        '<div>' * 200_000,
        '<b><i>' * 100_000 + '</b></i>' * 100_000,
        '<p ' + 'a="1" ' * 100_000,
        '<!--' * 9999,
    ):
        started = time.monotonic()
        mail_accounts._html_to_text(markup + 'Ende')
        assert time.monotonic() - started < 12  # the reader stops by itself after five seconds


def test_gmail_and_outlook_previews_strip_html_comments_and_keep_plain_text():
    raw = 'Google-Konto im Blick behalten <!--[if !mso]><!----><!--[if false]><!----> Sie erhalten diese Mail'
    assert mail_accounts._preview_text(raw) == 'Google-Konto im Blick behalten Sie erhalten diese Mail'
    assert mail_accounts._preview_text('Hallo &lt;!--[if mso]--&gt;Welt&lt;!--&gt;!') == 'Hallo Welt!'
    assert mail_accounts._preview_text('Abschnitt <!--[if gte mso 9]><xml>hidden') == 'Abschnitt'
    assert mail_accounts._preview_text('Schreib an <test@example.com> wegen 2 < 3') == (
        'Schreib an <test@example.com> wegen 2 < 3'
    )
    gmail = mail_accounts._gmail_meta({'id': 'm1', 'snippet': raw, 'payload': {'headers': []}})
    outlook = mail_accounts._outlook_meta({'id': 'm2', 'bodyPreview': raw})
    assert gmail['preview'] == 'Google-Konto im Blick behalten Sie erhalten diese Mail'
    assert outlook['preview'] == 'Google-Konto im Blick behalten Sie erhalten diese Mail'
