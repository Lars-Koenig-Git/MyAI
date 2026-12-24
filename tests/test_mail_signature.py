"""Signature per mailbox (M4f), on the synthetic IMAP mailbox; no network."""

from email import policy
from email.parser import BytesParser

import pytest

from test_mail_imap import client, connect, server  # noqa: F401  shared fixtures
from myai import mail_signature  # noqa: E402


@pytest.fixture(autouse=True)
def prefs(monkeypatch, tmp_path):
    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))


def test_signature_goes_into_preview_and_sent_mail(client, server):  # noqa: F811
    account = connect(client, send=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    assert client.get(base + '/signature').json() == {'text': '', 'html': ''}
    # Only the editor's own form; anything else is refused, never repaired.
    refused = client.put(base + '/signature', json={'html': '<p>Viele Grüße</p><script>x</script>'})
    assert refused.status_code == 422 and client.get(base + '/signature').json()['html'] == ''
    saved = client.put(base + '/signature', json={'html': '<p>Viele Grüße<br><strong>Mia Muster</strong></p>'})
    assert saved.json() == {
        'text': 'Viele Grüße\nMia Muster',
        'html': '<p>Viele Grüße<br><strong>Mia Muster</strong></p>',
    }
    quote = '\n\n---------- Weitergeleitete Nachricht ----------\nVon: Anna\n\nAlt'
    staged = client.post(
        base + '/send-approvals',
        json={
            'to': ['bob@example.org'],
            'cc': [],
            'bcc': [],
            'subject': 'Hallo',
            'html': '<p><em>Text</em></p>',
            'quote': quote,
        },
    ).json()
    # The preview shows exactly what leaves: the signature above the forwarded mail, in both parts.
    assert staged['snapshot']['body'] == (
        'Text\n\n-- \nViele Grüße\nMia Muster\n\n---------- Weitergeleitete Nachricht ----------\nVon: Anna\n\nAlt'
    )
    assert staged['snapshot']['html'] == (
        '<p><em>Text</em></p><p>-- </p><p>Viele Grüße<br><strong>Mia Muster</strong></p>'
        '<p>---------- Weitergeleitete Nachricht ----------<br>Von: Anna</p><blockquote><p>Alt</p></blockquote>'
    )
    client.post(f"/api/myai/mail/send-approvals/{staged['id']}/confirm", json={'digest': staged['digest']})
    sent = BytesParser(policy=policy.default).parsebytes(server['sent'][-1][2])
    for kind, key in (('plain', 'body'), ('html', 'html')):
        assert sent.get_body((kind,)).get_content().replace('\r\n', '\n').rstrip() == staged['snapshot'][key]


def test_signature_is_per_owner_and_mailbox_and_goes_with_the_mailbox(client):  # noqa: F811
    account = connect(client, send=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    client.put(base + '/signature', json={'html': '<p>Jonas</p>'})
    client.owner['name'] = 'bob'
    assert client.get(base + '/signature').status_code == 404
    assert client.put(base + '/signature', json={'html': '<p>Bob</p>'}).status_code == 404
    client.owner['name'] = 'alice'
    assert client.put(base + '/signature', json={'html': f'<p>{"x" * 2001}</p>'}).status_code == 422
    assert client.put(base + '/signature', json={'html': '<p>a\x00b</p>'}).status_code == 422
    assert client.put(base + '/signature', json={'html': 'x' * 20001}).status_code == 422
    assert mail_signature.get('alice', account) == ('Jonas', '<p>Jonas</p>')
    # An empty editor removes the signature.
    assert client.put(base + '/signature', json={'html': '<p> </p>'}).json() == {'text': '', 'html': ''}
    assert mail_signature.get('alice', account) == ('', '')
    client.put(base + '/signature', json={'html': '<p>Jonas</p>'})
    client.delete(base)
    assert mail_signature.get('alice', account) == ('', '')


def test_a_signature_from_before_formatting_stays_plain_text(client):  # noqa: F811
    from myai.api import prefs_routes

    account = connect(client, send=True).json()['id']
    prefs_routes._update_for_user(
        'alice', lambda p: p.update({mail_signature.KEY: {account: 'Gruß\n<Jonas> & Co'}}), inherit_legacy=False
    )
    assert mail_signature.get('alice', account) == ('Gruß\n<Jonas> & Co', '<p>Gruß<br>&lt;Jonas&gt; &amp; Co</p>')
    for bad in ('a\x00b', {'html': 1}, {'html': '<p>x</p>', 'text': 'y'}, ['x'], 'x' * 2001):
        prefs_routes._update_for_user(
            'alice', lambda p, bad=bad: p.update({mail_signature.KEY: {account: bad}}), inherit_legacy=False
        )
        assert mail_signature.get('alice', account) == ('', ''), bad


def test_too_long_with_signature(client):  # noqa: F811
    account = connect(client, send=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    client.put(base + '/signature', json={'html': '<p>Jonas</p>'})
    long = client.post(
        base + '/send-approvals',
        json={'to': ['bob@example.org'], 'cc': [], 'bcc': [], 'subject': 'x', 'html': f'<p>{"a" * 99995}</p>'},
    )
    assert long.status_code == 422 and 'Signatur' in long.json()['detail']
    # Only the quoted mail the window writes may stand under the text, and an answer needs own text.
    bad = client.post(
        base + '/send-approvals',
        json={'to': ['bob@example.org'], 'cc': [], 'bcc': [], 'subject': 'x', 'html': '<p>a</p>', 'quote': 'Fremdes'},
    )
    assert bad.status_code == 422 and 'Zitat' in bad.json()['detail']
    newest = client.get(base + '/messages', params={'limit': 1}).json()['messages'][0]
    empty = client.post(base + '/send-approvals', json={'reply_to_message_id': newest['id'], 'html': '<p> <br></p>'})
    assert empty.status_code == 422 and 'Antworttext' in empty.json()['detail']


def test_only_the_editors_html_and_quickly(client):  # noqa: F811
    import time

    account = connect(client, send=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    mail = {'to': ['bob@example.org'], 'cc': [], 'bcc': [], 'subject': 'x'}
    # Gegenbeispiele der Prüfung (6.12.): too deep, not the window's form, control characters, a
    # marker that is not a whole line; each answered at once with 422, never a stalled server or 500.
    for html in ('<p>' + '<em>' * 500 + 'x', '<a ' * 8000, '<p>a\x00b</p>', '<table>geheim<tr><td>a</td></tr></table>'):
        started = time.perf_counter()
        answer = client.post(base + '/send-approvals', json={**mail, 'html': html})
        assert answer.status_code == 422 and answer.json()['detail'] == 'Der Text der Mail ist ungültig.', html[:20]
        assert time.perf_counter() - started < 1
    marker = client.post(
        base + '/send-approvals',
        json={**mail, 'html': '<p>a</p>', 'quote': '---------- Ursprüngliche Nachricht ----------Beliebiger Text'},
    )
    assert marker.status_code == 422 and 'Zitat' in marker.json()['detail']
    for html in ('<p>' + '<s>' * 500 + 'x', '<a ' * 6600):
        started = time.perf_counter()
        answer = client.put(base + '/signature', json={'html': html})
        assert answer.status_code == 422 and answer.json()['detail'] == 'Die Signatur ist ungültig.'
        assert time.perf_counter() - started < 1
