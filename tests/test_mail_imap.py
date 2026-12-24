"""Anderes Postfach über IMAP/SMTP against an in-memory fake server; no network, no real mailbox."""

from contextlib import contextmanager
from email.message import EmailMessage
from email.parser import BytesParser
from email import policy
import re

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401  prepare the synthetic import settings
from myai.base.database import EmailAccount, PendingExternalAction  # noqa: E402
from myai import (  # noqa: E402
    assistant,
    mail_accounts,
    mail_attachments,
    mail_imap,
    mail_send,
    mail_send_approval,
)
from myai.base import secret_storage  # noqa: E402
from tools import imap_fixture  # noqa: E402

ADDRESS, PASSWORD = imap_fixture.ADDRESS, imap_fixture.PASSWORD


@pytest.fixture
def server(monkeypatch):
    state = imap_fixture.new_state()
    imap_fixture.install(mail_imap, state, monkeypatch.setattr)
    return state


@pytest.fixture
def client(monkeypatch, tmp_path, server):
    engine = create_engine('sqlite:///' + str(tmp_path / 'mail.sqlite3'))
    sessions = sessionmaker(bind=engine)
    EmailAccount.__table__.create(engine)
    PendingExternalAction.__table__.create(engine)
    for module in (mail_accounts, mail_send, mail_send_approval):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    mail_imap.KNOWN['example-mail.de'] = (
        ('imap.example-mail.de', 993, 'ssl'),
        ('smtp.example-mail.de', 587, 'starttls'),
    )
    app = FastAPI()
    for router in (mail_accounts.router, mail_send.router, mail_attachments.router):
        app.include_router(router)
    owner = {'name': 'alice'}
    app.dependency_overrides[assistant._owner] = lambda: owner['name']
    app.dependency_overrides[mail_accounts._owner] = lambda: owner['name']
    with TestClient(app, base_url='http://127.0.0.1:8765') as test_client:
        test_client.owner = owner
        test_client.sessions = sessions
        yield test_client
    mail_imap.KNOWN.pop('example-mail.de', None)


def connect(client, **values):
    return client.post('/api/myai/mail/imap/connect', json={'address': ADDRESS, 'password': PASSWORD, **values})


def test_known_providers_need_only_address_and_password(client, server):
    response = connect(client)
    assert response.status_code == 201, response.text
    account = response.json()['id']
    assert server['targets'][:2] == [('imap.example-mail.de', 993, 'ssl'), ('smtp.example-mail.de', 587, 'starttls')]
    [item] = client.get('/api/myai/mail/accounts').json()['accounts']
    assert item == {
        'id': account,
        'label': ADDRESS,
        'provider': 'imap',
        'send_available': True,
        'send_enabled': False,  # U5 E: no right unless ticked when connecting
        'modify_available': True,
        'modify_enabled': False,
        'read_reconnect': False,
    }
    with client.sessions() as db:
        row = db.get(EmailAccount, account)
        # Stored encrypted, never as plain text.
        assert PASSWORD not in (row.imap_password or '') and row.smtp_password == ''
        assert secret_storage.decrypt(row.imap_password) == PASSWORD


def test_wrong_password_and_sign_in_addresses_are_refused(client, server):
    refused = connect(client, password='falsch')
    # Never 401: the page would take that as "signed out of MyAI" and leave for the login page.
    assert refused.status_code == 422 and 'Prüfe Adresse und Passwort' in refused.json()['detail']
    assert 'falsch' not in refused.text and 'AUTHENTICATIONFAILED' not in refused.text
    for address in ('x@outlook.com', 'x@hotmail.de', 'x@live.co.uk', 'x@msn.com'):
        outlook = client.post('/api/myai/mail/imap/connect', json={'address': address, 'password': 'p'})
        assert outlook.status_code == 409 and 'Microsoft' in outlook.json()['detail']
    with client.sessions() as db:
        assert db.query(EmailAccount).count() == 0


def test_unknown_provider_asks_for_servers(client, monkeypatch):
    async def nothing(address):
        return None

    monkeypatch.setattr(mail_imap, 'discover', nothing)
    asked = client.post('/api/myai/mail/imap/connect', json={'address': 'me@unknown.example', 'password': PASSWORD})
    assert asked.status_code == 409 and asked.json()['detail']['code'] == 'servers_needed'
    manual = client.post(
        '/api/myai/mail/imap/connect',
        json={
            'address': 'me@unknown.example',
            'user': ADDRESS,
            'password': PASSWORD,
            'imap': {'host': 'mail.unknown.example', 'port': 143, 'tls': 'starttls'},
            'smtp': {'host': 'mail.unknown.example', 'port': 465, 'tls': 'ssl'},
        },
    )
    assert manual.status_code == 201, manual.text
    plain = client.post(
        '/api/myai/mail/imap/connect',
        json={
            'address': 'me@unknown.example',
            'password': PASSWORD,
            'imap': {'host': 'mail.unknown.example', 'port': 143, 'tls': 'none'},
            'smtp': {'host': 'mail.unknown.example', 'port': 25, 'tls': 'ssl'},
        },
    )
    assert plain.status_code == 422  # only encrypted connections


def test_list_folders_search_and_read_without_marking_read(client, server):
    account = connect(client).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    page = client.get(base + '/messages', params={'limit': 1}).json()
    [newest] = page['messages']
    assert newest['subject'] == 'Projektplan' and newest['unread'] and newest['has_attachments']
    assert page['more'] and page['next_cursor']
    older = client.get(base + '/messages', params={'limit': 1, 'cursor': page['next_cursor']}).json()
    assert [row['subject'] for row in older['messages']] == ['Rechnung Dezember'] and not older['more']
    found = client.get(base + '/messages', params={'query': 'zahlen'}).json()['messages']
    assert [row['subject'] for row in found] == ['Rechnung Dezember']
    assert client.get(base + '/messages', params={'folder': 'sentitems'}).json()['messages'] == []
    opened = client.get(base + '/messages/read', params={'message_id': newest['id']}).json()
    assert opened['body'].startswith('Hallo Jonas') and '_html' not in opened
    assert opened['body_html'].strip() == '<p>Hallo <b>Jonas</b></p>'
    assert all(server['readonly']) and not server['folders']['INBOX'][1]['seen']
    attachments = client.get(base + '/messages/attachments', params={'message_id': newest['id']}).json()['attachments']
    [item] = attachments
    assert item['name'] == 'Plan.txt'
    download = client.get(
        base + '/messages/attachments/download', params={'message_id': newest['id'], 'attachment_id': item['id']}
    )
    assert download.content == b'Inhalt 123'
    assert client.get(base + '/messages/read', params={'message_id': '9-zz'}).status_code == 404


def test_a_date_search_shows_exactly_the_chosen_days(client, server):
    """Mailsuche 5.12.–5.12. shows the 5th only, not the days around it (the server searches whole days)."""
    server['folders']['INBOX'] = [{'raw': imap_fixture.mail(day, f'Tag {day}'), 'seen': False} for day in (4, 5, 6, 7)]
    account = connect(client).json()['id']
    base = f'/api/myai/mail/accounts/{account}/messages'
    found = client.get(base, params={'since': '2026-12-05', 'until': '2026-12-05'}).json()['messages']
    assert [row['subject'] for row in found] == ['Tag 5']
    # In the person's own time zone the last day ends before midnight of the server's: it still counts.
    found = client.get(base, params={'since': '2026-12-05', 'until': '2026-12-05', 'tz': 'Europe/Berlin'}).json()
    assert [row['subject'] for row in found['messages']] == ['Tag 5']
    found = client.get(base, params={'since': '2026-12-05', 'until': '2026-12-06'}).json()['messages']
    assert sorted(row['subject'] for row in found) == ['Tag 5', 'Tag 6']


def test_the_list_shows_a_preview_line_without_loading_whole_mails(client, server):
    long_text = 'Liebe Grüße aus Köln – der Zug fährt um 9 Uhr. ' * 400
    quoted = '> alte Zeile\n> noch eine\n\nNeue Antwort ganz oben nicht'
    page_html = '<html><head><style>p { color: red }</style></head><body><p>Nur <b>HTML</b> hier</p></body></html>'
    only_html = EmailMessage()
    only_html['From'], only_html['Subject'], only_html['Date'] = (
        'Shop <shop@example.org>',
        'Angebot',
        'Mon, 05 Dec 2026 09:00:00 +0100',
    )
    only_html['Message-ID'] = '<m5@example.org>'
    only_html.set_content(page_html, subtype='html', cte='base64')
    server['folders']['INBOX'] += [
        {'raw': imap_fixture.mail(3, 'Lang', body=long_text), 'seen': True},
        {'raw': imap_fixture.mail(4, 'Zitat', body=quoted), 'seen': True},
        {'raw': only_html.as_bytes(), 'seen': True},
    ]
    account = connect(client).json()['id']
    rows = client.get(f'/api/myai/mail/accounts/{account}/messages', params={'limit': 10}).json()['messages']
    previews = {row['subject']: row.get('preview') for row in rows}
    assert previews['Rechnung Dezember'] == 'Bitte zahlen'
    # A mail with plain text, HTML and a file: the plain text, never the file.
    assert previews['Projektplan'] == 'Hallo Jonas'
    assert (
        previews['Lang'].startswith('Liebe Grüße aus Köln – der Zug')
        and len(previews['Lang']) == mail_imap.PREVIEW_CHARS
    )
    assert previews['Zitat'] == 'Neue Antwort ganz oben nicht'
    assert previews['Angebot'] == 'Nur HTML hier'
    # Only the start of each text part was asked for, in few requests; no mail was loaded whole.
    assert {uid for uid, _, _ in server['partial']} == {1, 2, 3, 4, 5}
    assert all(size <= 8192 for _, _, size in server['partial'])
    assert all(row['id'] and 'body' not in row for row in rows) and all(server['readonly'])
    assert not server['folders']['INBOX'][1]['seen']
    # A server that refuses partial reads still lists the mails, just without the line.
    server['abilities'].append('no-partial')
    rows = client.get(f'/api/myai/mail/accounts/{account}/messages', params={'limit': 10}).json()['messages']
    assert len(rows) == 5 and not any('preview' in row for row in rows)


def test_preview_reads_structures_and_cut_text_safely():
    structure = mail_imap._structure(
        b'7 (UID 9 FLAGS () BODYSTRUCTURE ((("TEXT" "HTML" ("CHARSET" "utf-8") NIL NIL "7BIT" 20 1 NIL NIL NIL)'
        b'("TEXT" "PLAIN" ("CHARSET" "iso-8859-1" "FORMAT" "flowed") NIL NIL "QUOTED-PRINTABLE" 30 2 NIL NIL NIL) '
        b'"ALTERNATIVE" ("BOUNDARY" "b(1)") NIL NIL)("TEXT" "PLAIN" ("NAME" "a \\"b\\".txt") NIL NIL "BASE64" 10 1 NIL '
        b'("ATTACHMENT" ("FILENAME" "a.txt")) NIL) "MIXED" ("BOUNDARY" "x") NIL NIL) BODY[HEADER.FIELDS (FROM)] {3}'
    )
    assert mail_imap._text_part(structure) == ('1.2', 'plain', 'quoted-printable', 'iso-8859-1')
    assert mail_imap._text_part(mail_imap._structure(b'1 (BODYSTRUCTURE ("TEXT" "PLAIN" NIL NIL NIL "7BIT" 5 1))')) == (
        '1',
        'plain',
        '7bit',
        'utf-8',
    )
    for broken in (b'1 (UID 1)', b'1 (BODYSTRUCTURE ("TEXT" "PLAIN" {12}', b'1 (BODYSTRUCTURE ' + b'(' * 40):
        assert mail_imap._text_part(mail_imap._structure(broken)) is None
    assert (
        mail_imap._text_part(mail_imap._structure(b'1 (BODYSTRUCTURE ("IMAGE" "PNG" NIL NIL NIL "BASE64" 5))')) is None
    )
    text = mail_imap._preview_text
    assert text('Grüße aus Köl'.encode('latin-1'), 'plain', '8bit', 'iso-8859-1') == 'Grüße aus Köl'
    assert text(b'Gr=C3=BC=C3=9Fe =C3', 'plain', 'quoted-printable', 'utf-8') == 'Grüße'
    assert text(b'SGFsbG8gV2VsdCE', 'plain', 'base64', 'utf-8') == 'Hallo Wel'
    assert text(b'<p>Hallo</p><script>x()</script><a href="https://exa', 'html', '7bit', 'utf-8') == 'Hallo'
    assert text(b'Hallo', 'plain', '7bit', 'kein-zeichensatz') == ''
    assert text(b'!!!', 'plain', 'base64', 'utf-8') == ''


def test_previews_ask_once_per_part_and_kind_and_decode_each_mail_with_its_own_values():
    asked = []

    class Conn:
        def uid(self, command, uids, what):
            asked.append((command, uids, what))
            if '[1]' in what and '2048' in what:
                return 'OK', [
                    (b'1 (UID 1 BODY[1]<0> {5}', b'Hallo'),
                    b')',
                    (b'2 (BODY[1]<0> {13}', 'Grüße aus Köl'.encode('latin-1')),
                    b' UID 2)',
                    (b'3 (UID 3 BODY[1]<0> {15}', b'SGFsbG8gV2VsdCE'),
                    b')',
                    # A mail nobody asked for is not shown.
                    (b'9 (UID 9 BODY[1]<0> {5}', b'Fremd'),
                    b')',
                ]
            if '[1]' in what:
                return 'OK', [(b'4 (UID 4 BODY[1]<0> {12}', b'<p>Seite</p>'), b')']
            return 'NO', [b'refused']

    parts = {
        1: ('1', 'plain', '7bit', 'utf-8'),
        2: ('1', 'plain', '8bit', 'iso-8859-1'),
        3: ('1', 'plain', 'base64', 'utf-8'),
        4: ('1', 'html', '7bit', 'utf-8'),
        5: ('1.2', 'plain', 'quoted-printable', 'utf-8'),
        6: ('1; DELETE', 'plain', '7bit', 'utf-8'),
    }
    assert mail_imap._previews(Conn(), parts) == {1: 'Hallo', 2: 'Grüße aus Köl', 3: 'Hallo Wel', 4: 'Seite'}
    # Three mails with different encodings share one request; the refused part costs only its own line.
    assert asked == [
        ('FETCH', '1,2,3', '(UID BODY.PEEK[1]<0.2048>)'),
        ('FETCH', '4', '(UID BODY.PEEK[1]<0.8192>)'),
        ('FETCH', '5', '(UID BODY.PEEK[1.2]<0.2048>)'),
    ]


def test_send_and_reply_go_through_the_preview_click(client, server):
    account = connect(client, send=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    staged = client.post(
        base + '/send-approvals',
        json={
            'to': ['bob@example.org'],
            'cc': [],
            'bcc': ['geheim@example.org'],
            'subject': 'Hallo',
            'html': '<p>Text mit <strong>fett</strong></p><ul><li>eins</li></ul>',
        },
    )
    assert staged.status_code == 201, staged.text
    assert server['sent'] == []  # nothing leaves before the click
    approval = staged.json()
    done = client.post(f"/api/myai/mail/send-approvals/{approval['id']}/confirm", json={'digest': approval['digest']})
    assert done.json()['status'] == 'sent', done.text
    [(sender, recipients, data)] = server['sent']
    assert sender == ADDRESS and recipients == ['bob@example.org', 'geheim@example.org']
    assert b'geheim@example.org' not in data  # Bcc only in the envelope
    # Exactly the approved parts: the text part and the HTML part of the preview.
    sent = BytesParser(policy=policy.default).parsebytes(data)
    assert sent.get_content_type() == 'multipart/alternative'
    # SMTP writes line ends as CRLF; the text itself is the approved one.
    plain, html = (sent.get_body((kind,)).get_content().replace('\r\n', '\n').rstrip() for kind in ('plain', 'html'))
    assert plain == approval['snapshot']['body'] == 'Text mit fett\n\n- eins'
    assert html == approval['snapshot']['html']
    assert len(server['folders']['Gesendet']) == 1  # a copy in the sent folder

    newest = client.get(base + '/messages', params={'limit': 1}).json()['messages'][0]
    staged_reply = client.post(
        base + '/send-approvals', json={'reply_to_message_id': newest['id'], 'html': '<p>Danke!</p>'}
    )
    assert staged_reply.status_code == 201, staged_reply.text
    reply = staged_reply.json()
    assert reply['snapshot']['to'] == ['anna@example.org'] and reply['snapshot']['subject'] == 'AW: Projektplan'
    client.post(f"/api/myai/mail/send-approvals/{reply['id']}/confirm", json={'digest': reply['digest']})
    sent = BytesParser(policy=policy.default).parsebytes(server['sent'][-1][2])
    assert sent['In-Reply-To'] == '<m2@example.org>' and sent['Subject'] == 'AW: Projektplan'


def test_other_owners_never_see_the_mailbox(client):
    account = connect(client).json()['id']
    client.owner['name'] = 'bob'
    assert client.get('/api/myai/mail/accounts').json()['accounts'] == []
    assert client.get(f'/api/myai/mail/accounts/{account}/messages').status_code == 404


def test_disconnect_removes_mailbox_and_password(client):
    account = connect(client).json()['id']
    assert client.delete(f'/api/myai/mail/accounts/{account}').status_code == 200
    with client.sessions() as db:
        assert db.query(EmailAccount).count() == 0


def test_search_words_are_quoted_and_line_breaks_refused():
    assert mail_imap._quote('a "b" \\c') == '"a \\"b\\" \\\\c"'
    with pytest.raises(Exception):
        mail_imap._quote('x\r\nA1 DELETE INBOX')
    assert re.fullmatch(r'\d+-\d+-[0-9a-f]+', mail_imap.message_id('INBOX', 7, '3'))


def test_ids_from_before_a_server_reset_open_nothing(client, server):
    account = connect(client).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    newest = client.get(base + '/messages', params={'limit': 1}).json()['messages'][0]
    assert server['logins'][0] == f'"{ADDRESS}"'  # the user name goes quoted
    server['validity'] = 8
    assert client.get(base + '/messages/read', params={'message_id': newest['id']}).status_code == 404


def test_passwords_that_cannot_work_are_refused_before_any_connection(client, server):
    for password in ('pässwort', 'a\r\nA1 LOGOUT', 'enc:abc'):
        assert connect(client, password=password).status_code == 422, password
    assert connect(client, user='x\r\ny').status_code == 422
    assert server['connections'] == 0
    box = mail_imap.Mailbox(imap=None, smtp=None, user='u', password='geheim-123', address='a@b.de')
    assert 'geheim-123' not in repr(box)


def test_server_errors_become_clear_messages(client, server):
    account = connect(client).json()['id']
    stale = mail_imap.message_id('Weg', 1, '7')
    response = client.get(f'/api/myai/mail/accounts/{account}/messages/read', params={'message_id': stale})
    assert response.status_code == 502 and 'Mailserver' in response.json()['detail']


def test_a_server_cannot_flood_memory():
    class Conn:
        def read(self, size):
            return b'x' * size

        def readline(self):
            return b'y' * 1000

    conn = Conn()
    mail_imap._limit(conn)
    with pytest.raises(mail_imap._IMAP_ABORT):
        conn.read(mail_imap.MAX_SESSION_BYTES + 1)
    conn.read(mail_imap.MAX_SESSION_BYTES - 500)
    with pytest.raises(mail_imap._IMAP_ABORT):
        conn.readline()


def test_this_device_is_never_a_mail_server(monkeypatch):
    monkeypatch.setattr(mail_imap.socket, 'getaddrinfo', lambda *a, **k: [(2, 1, 6, '', ('127.0.0.1', 993))])
    with pytest.raises(HTTPException) as refused:
        with mail_imap._network(mail_imap.Server('mail.example.org', 993, 'ssl')):
            pass
    assert refused.value.status_code == 502


def test_sent_mail_has_date_and_id_and_a_late_refusal_counts_as_failed(client, server, monkeypatch):
    recipients, data = mail_send._outbound(
        'imap', ADDRESS, {'to': ['bob@example.org'], 'cc': [], 'bcc': [], 'subject': 'Hi', 'body': 'x'}
    )
    sent = BytesParser(policy=policy.default).parsebytes(data)
    assert sent['Date'] and sent['Message-ID'].endswith('@example-mail.de>')

    def refuse(self, sender, recipients, data):
        raise mail_imap.smtplib.SMTPDataError(554, b'spam')

    monkeypatch.setattr(imap_fixture.FakeSmtp, 'sendmail', refuse)
    box = mail_imap.Mailbox(
        imap=mail_imap.server('imap.example-mail.de', 993, 'ssl'),
        smtp=mail_imap.server('smtp.example-mail.de', 587, 'starttls'),
        user=ADDRESS,
        password=PASSWORD,
        address=ADDRESS,
    )
    assert mail_imap.send(box, recipients, data) == 'failed'


def test_unknown_server_names_give_a_clear_message(monkeypatch):
    def fail(*args, **kwargs):
        raise mail_imap.socket.gaierror('no name')

    monkeypatch.setattr(mail_imap.socket, 'getaddrinfo', fail)
    with pytest.raises(HTTPException) as refused:
        with mail_imap._network(mail_imap.Server('mail.example.org', 993, 'ssl')):
            pass
    assert refused.value.status_code == 502


@pytest.mark.parametrize(
    ('code', 'text', 'status', 'says'),
    [
        (454, b'4.7.0 Too many login attempts, please try again later', 502, 'überlastet'),
        (535, b'5.7.8 Username and Password not accepted', 422, 'nicht angenommen'),
    ],
)
def test_a_busy_sending_server_is_no_wrong_password(client, server, monkeypatch, code, text, status, says):
    def login(self, user, password):
        raise mail_imap.smtplib.SMTPAuthenticationError(code, text)

    monkeypatch.setattr(imap_fixture.FakeSmtp, 'login', login)
    response = connect(client)
    assert response.status_code == status and says in response.json()['detail']
    assert 'login attempts' not in response.text


def test_a_received_date_with_a_made_up_month_is_no_date():
    assert mail_imap._server_time(b'1 (UID 1 INTERNALDATE "01-Xyz-2026 10:00:00 +0000")') is None
    assert mail_imap._server_time(b'1 (UID 1 INTERNALDATE "01-Dec-2026 10:00:00 +0000")').startswith('2026-12-01T10:00')


def test_the_public_list_is_read_only_up_to_a_size_and_a_time(monkeypatch):
    import asyncio
    from contextlib import nullcontext

    import httpx

    from myai.app import network

    sent = []

    class Body(httpx.AsyncByteStream):
        def __init__(self, parts, pause=0):
            self.parts, self.pause = parts, pause

        async def __aiter__(self):
            for part in self.parts:
                await asyncio.sleep(self.pause)
                sent.append(len(part))
                yield part

    def answers(stream):
        sent.clear()
        transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
        original = httpx.AsyncClient
        with monkeypatch.context() as patch:
            patch.setattr(network, 'network_access', lambda *args, **options: nullcontext())
            patch.setattr(httpx, 'AsyncClient', lambda **options: original(transport=transport))
            return asyncio.run(mail_imap._thunderbird('uni.example'))

    server = '<{0} type="{1}"><hostname>m.uni.example</hostname><port>993</port><socketType>SSL</socketType></{0}>'
    listed = '<c>' + server.format('incomingServer', 'imap') + server.format('outgoingServer', 'smtp') + '</c>'
    assert answers(Body([listed.encode()]))[0].host == 'm.uni.example'
    assert answers(Body([b' ' * 50_000] * 1000)) is None
    assert sum(sent) <= mail_imap._LIST_BYTES + 50_000  # stopped, not read to the end
    monkeypatch.setattr(mail_imap, '_LIST_SECONDS', 0.2)
    started = mail_imap.time.monotonic()
    assert answers(Body([b' '] * 1000, pause=0.05)) is None  # each part in time, the whole too slow
    assert mail_imap.time.monotonic() - started < 5
