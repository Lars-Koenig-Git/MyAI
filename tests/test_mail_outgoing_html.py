"""HTML part and text part of an outgoing mail (mail editor, 6.12.): only what a mail may hold."""

import json
import time
from pathlib import Path

import pytest

from myai import mail_html, mail_send

CASES = json.loads((Path(__file__).parent / 'data' / 'mail_html_cases.json').read_text('utf-8'))


def test_the_windows_own_html_stays_exactly_and_gives_the_text_part():
    # The same cases as tests/myai_mail_text.test.mjs: mailHtml in the browser writes this HTML.
    assert len(CASES) >= 5
    for case in CASES:
        assert mail_html.sanitize(case['html']) == case['html'], case['name']
        assert mail_html.text(mail_html.parse(case['html'])) == case['text'], case['name']


def test_only_the_windows_own_form_is_read():
    for html in (
        '<p onclick="x()">a</p>',
        '<p style="color:red">a</p>',
        '<p>a<script>alert(1)</script></p>',
        '<img src="https://tracker.example/p.gif">',
        '<p><a href="javascript:x()">t</a></p>',
        '<p><a href="https://a.example" target="_blank">u</a></p>',
        '<p><a href=" https://a.example">u</a></p>',
        '<p><a href="https://a.example/&quot;x">u</a></p>',
        '<p><a>ohne Ziel</a></p>',
        '<p><b>fett?</b></p>',
        '<p><!-- Kommentar --></p>',
        '<ol start="03"><li>x</li></ol>',
        '<ol start="1"><li>x</li></ol>',
        '<table border="1"><tr><td>z</td></tr></table>',
        '<table><tbody><tr><td>z</td></tr></tbody></table>',
        # Text and HTML must say the same: no text where the text part has no place for it.
        '<table>geheim<tr><td>a</td></tr></table>',
        # Half a character pair (a cut emoji) cannot be written as UTF-8.
        '<p>\ud83d einsam</p>',
        '<ul>lose<li>a</li></ul>',
        'Text ohne Absatz',
        '<p><p>a</p></p>',
        # Never a link inside a link; a closing tag closes only the element it belongs to.
        '<p><a href="https://evil.example"><a href="https://bank.example">x</a></a></p>',
        '<p><strong>a</p></strong>',
        '<p><strong>a</strong>',
        '</p>',
        '<p>a<br/>b</p>',
        '<hr></hr>',
        '<P>a</P>',
        '<p>a & b</p>',
        '<p>"a"</p>',
        '<p>&nbsp;</p>',
        '<p>a\x00b</p>',
        '<p>a\rb</p>',
    ):
        try:
            mail_html.parse(html)
        except mail_html.Invalid:
            continue
        raise AssertionError(html)
    assert mail_html.sanitize('<ol start="12"><li>a</li></ol>') == '<ol start="12"><li>a</li></ol>'


def test_reading_is_quick_and_never_too_deep():
    # Gegenbeispiele der Prüfung (6.12.): before, each of them held the whole server for seconds to minutes.
    hostile = (
        '<a ' * 100000,
        '<s>' * 42857 + '</a>' * 42857,
        '<!--' * 75000,
        '<p>' + '<em>' * 500 + 'x',
        '<p>' + '<s>' * 500 + 'x',
        '<blockquote>' * 60 + '<p>x</p>' + '</blockquote>' * 60,
        '<p>' + '<br/>' * 60000 + '</p>',
    )
    for html in hostile:
        started = time.process_time()
        with pytest.raises(mail_html.Invalid):
            mail_html.compose(html[: mail_send.MAX_OWN_HTML])
        assert time.process_time() - started < 3, html[:20]
    # The largest mail the window may send, as deep as it may be, still reads in a few seconds at most (before the fix: minutes).
    deep = '<blockquote>' * 49 + '<p>' + 'x' * 1000 + '</p>' + '</blockquote>' * 49
    long = ('<p>Hallo <strong>Anna</strong>, <a href="https://example.org/">hier</a></p>' * 4000)[
        : mail_send.MAX_OWN_HTML
    ]
    long = long[: long.rindex('</p>') + 4]
    for html in (deep, long):
        started = time.process_time()
        assert mail_html.compose(html)[2] == html
        assert time.process_time() - started < 3


def test_text_part_reads_like_the_mail():
    tree = mail_html.parse(
        '<p>Hallo\xa0Anna,<br>  zweite   Zeile</p><ul><li><p>eins</p><ol><li>a</li><li>b</li></ol></li></ul>'
        '<p><a href="mailto:anna@example.org">anna@example.org</a> <a href="https://example.org">Seite</a></p>'
        '<blockquote><p>alt</p><p>älter</p></blockquote><pre>  eingerückt\n  bleibt</pre>'
    )
    assert mail_html.text(tree) == (
        'Hallo\xa0Anna,\nzweite Zeile\n\n- eins\n  1. a\n  2. b\n\nanna@example.org Seite <https://example.org>'
        '\n\n> alt\n>\n> älter\n\n  eingerückt\n  bleibt'
    )


def test_signature_and_quote_go_into_both_parts_the_same_way():
    quote = '\n\n---------- Ursprüngliche Nachricht ----------\nVon: Klara <k@example.test>\nBetreff: Termin\n\nPasst\nDienstag?'
    own, text, html = mail_html.compose(
        '<p>Ja, <strong>passt</strong>.</p>', ('Viele Grüße\nJonas', '<p>Viele Grüße<br><em>Jonas</em></p>'), quote
    )
    assert own == 'Ja, passt.'
    assert text == (
        'Ja, passt.\n\n-- \nViele Grüße\nJonas\n\n---------- Ursprüngliche Nachricht ----------\n'
        'Von: Klara <k@example.test>\nBetreff: Termin\n\nPasst\nDienstag?'
    )
    assert html == (
        '<p>Ja, <strong>passt</strong>.</p><p>-- </p><p>Viele Grüße<br><em>Jonas</em></p>'
        '<p>---------- Ursprüngliche Nachricht ----------<br>Von: Klara &lt;k@example.test&gt;<br>Betreff: Termin</p>'
        '<blockquote><p>Passt<br>Dienstag?</p></blockquote>'
    )
    assert mail_html.compose('', ('', ''), '') == ('', '', '')
    # A forward without own text starts with the signature.
    assert mail_html.compose('<p> </p>', ('Jonas', '<p>Jonas</p>'), '')[1:] == (
        '-- \nJonas',
        '<p> </p><p>-- </p><p>Jonas</p>',
    )
    # The quote is made uniform once and used as it was checked: its first line is the marker, whole.
    assert mail_html.quote('\r\n\r\n---------- Ursprüngliche Nachricht ----------\r\nVon: a\x00\rb') == (
        '---------- Ursprüngliche Nachricht ----------\nVon: a\nb'
    )
    assert mail_html.quote('') == ''
    for bad in ('\n\nirgendein Text', '---------- Ursprüngliche Nachricht ----------Beliebiger Text', 'x\n' + quote):
        with pytest.raises(mail_html.Invalid):
            mail_html.compose('<p>a</p>', ('', ''), bad)
