"""Gmail with an app password over IMAP, against a Gmail-like fake server; no network, no real mailbox."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging

import pytest

from test_mail_imap import client, server  # noqa: F401  shared IMAP fixtures
from myai import mail_accounts, mail_change, mail_imap, mail_workflows  # noqa: E402
from myai.base.database import EmailAccount, PendingExternalAction  # noqa: E402
from myai.mail_search import Filters  # noqa: E402
from tools import imap_fixture  # noqa: E402

ADDRESS, PASSWORD = imap_fixture.GMAIL_ADDRESS, imap_fixture.GMAIL_PASSWORD
AS_COPIED = 'abcd efgh ijkl mnop '
Gmail = imap_fixture.FakeGmail


@pytest.fixture
def gmail(client, server, monkeypatch):  # noqa: F811
    state = imap_fixture.new_gmail_state()
    imap_fixture.install(mail_imap, server, monkeypatch.setattr, gmail=state)
    monkeypatch.setattr(mail_change, 'SessionLocal', client.sessions)
    client.app.include_router(mail_change.router)
    return state


def connect(client, **values):  # noqa: F811
    return client.post('/api/myai/mail/imap/connect', json={'address': ADDRESS, 'password': AS_COPIED, **values})


@pytest.fixture
def base(client, gmail):  # noqa: F811
    response = connect(client, send=True, modify=True)
    assert response.status_code == 201, response.text
    return f"/api/myai/mail/accounts/{response.json()['id']}"


def subjects(client, base, **params):  # noqa: F811
    response = client.get(base + '/messages', params=params)
    assert response.status_code == 200, response.text
    return [row['subject'] for row in response.json()['messages']]


def message(client, base, subject, **params):  # noqa: F811
    rows = client.get(base + '/messages', params=params).json()['messages']
    return next(row for row in rows if row['subject'] == subject)


def change(client, base, action, message_id, origin=None):  # noqa: F811
    body = {'message_id': message_id, 'action': action, **({'origin': origin} if origin else {})}
    response = client.post(base + '/messages/change', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def places(gmail, subject):
    """Under which labels the Gmail-like server holds this mail now."""
    return sorted(
        name
        for name, items in gmail['folders'].items()
        for item in items
        if not item.get('gone') and f'Subject: {subject}'.encode() in item['raw']
    )


def test_the_app_password_works_as_copied_and_is_stored_encrypted_without_spaces(client, gmail):  # noqa: F811
    response = connect(client)
    assert response.status_code == 201, response.text
    assert gmail['targets'] == [('imap.gmail.com', 993, 'ssl'), ('smtp.gmail.com', 465, 'ssl')]
    with client.sessions() as db:
        row = db.get(EmailAccount, response.json()['id'])
        assert PASSWORD not in row.imap_password and mail_imap.from_row(row).password == PASSWORD
        assert row.smtp_password == ''


def test_only_an_app_password_loses_its_spaces():
    def clean(host, password):
        return mail_imap.clean_password(mail_imap.server(host, 993, 'ssl'), password)

    assert clean('imap.gmail.com', ' abcd efgh ijkl mnop\n') == PASSWORD
    assert clean('imap.mail.me.com', ' abcd-efgh-ijkl-mnop ') == 'abcd-efgh-ijkl-mnop'
    # Not the form of an app password, or a provider without them: exactly as typed.
    assert clean('imap.gmail.com', ' mein Passwort 1 ') == ' mein Passwort 1 '
    assert clean('imap.gmx.net', 'Haus Baum Auto Hund') == 'Haus Baum Auto Hund'


def test_googles_own_password_gets_a_plain_sentence_and_shows_up_nowhere(client, gmail, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    refused = connect(client, password='mein-google-passwort')
    assert refused.status_code == 422
    assert refused.json()['detail'] == (
        'Google hat das Passwort nicht angenommen. Nimm die 16 Buchstaben von der Passwort-Seite, '
        'nicht dein Google-Passwort.'
    )
    gmail['login'] = (ADDRESS, 'anders')
    gmail['refusal'] = '[ALERT] Your account is not enabled for IMAP use. Please visit your settings'
    assert 'Firma oder Uni' in connect(client).json()['detail']
    gmail['refusal'] = '[ALERT] Too many simultaneous connections. (Failure)'
    assert connect(client).status_code == 502
    for secret in ('mein-google-passwort', PASSWORD, AS_COPIED):
        assert secret not in caplog.text and secret not in refused.text


def test_a_password_google_no_longer_takes_is_said_in_the_mailbox(client, gmail, base):  # noqa: F811
    gmail['login'] = (ADDRESS, 'neu')
    listed = client.get(base + '/messages')
    assert listed.status_code == 422 and '16 Buchstaben' in listed.json()['detail']


@pytest.mark.parametrize(
    ('address', 'provider'),
    [
        ('myai-test-42@gmail.com', 'gmail'),
        ('myai-test-42@GoogleMail.com', 'gmail'),
        ('myai-test-42@gmx.de', 'gmx'),
        ('myai-test-42@web.de', 'webde'),
        ('myai-test-42@icloud.com', 'icloud'),
        ('myai-test-42@t-online.de', 'telekom'),
        ('myai-test-42@outlook.com', 'microsoft'),
        ('myai-test-42@hotmail.de', 'microsoft'),
        ('myai-test-42@live.com', 'microsoft'),
        ('myai-test-42@posteo.de', 'other'),
    ],
)
def test_the_address_alone_tells_whose_mailbox_it_is(client, address, provider):  # noqa: F811
    found = client.post('/api/myai/mail/imap/lookup', json={'address': address})
    assert found.json() == {'provider': provider, 'servers_known': True}


def test_the_lookup_follows_the_public_list_and_admits_what_it_does_not_know(client, monkeypatch):  # noqa: F811
    hosts = {'uni.example': 'imap.gmail.com', 'firma.example': 'outlook.office365.com', 'verein.example': 'mx.example'}

    async def listed(name):
        host = hosts.get(name)
        return (mail_imap.server(host, 993, 'ssl'), mail_imap.server(host, 465, 'ssl')) if host else None

    monkeypatch.setattr(mail_imap, '_thunderbird', listed)

    def lookup(address):
        return client.post('/api/myai/mail/imap/lookup', json={'address': address})

    assert lookup('a@uni.example').json()['provider'] == 'gmail'
    assert lookup('a@firma.example').json()['provider'] == 'microsoft'
    assert lookup('a@verein.example').json() == {'provider': 'other', 'servers_known': True}
    assert lookup('a@weg.example').json() == {'provider': 'other', 'servers_known': False}
    assert lookup('keine adresse').status_code == 422
    asked = client.post('/api/myai/mail/imap/connect', json={'address': 'a@weg.example', 'password': 'x'})
    assert 'Rechenzentrum' in asked.json()['detail']['message']


def test_all_shows_the_archived_and_sent_mails_but_no_trash_or_spam(client, gmail, base):  # noqa: F811
    assert subjects(client, base, folder='inbox') == ['Projektplan Müller', 'Rechnung vom Gärtner']
    assert sorted(subjects(client, base, folder='all')) == [
        'Archivierte Reise',
        'Gesendeter Gruß',
        'Projektplan Müller',
        'Rechnung vom Gärtner',
    ]
    assert subjects(client, base, folder='sentitems') == ['Gesendeter Gruß']
    # The search of the mail window looks in all of it, with umlauts as well.
    assert subjects(client, base, folder='all', query='reise') == ['Archivierte Reise']
    assert subjects(client, base, folder='all', query='gärtner') == ['Rechnung vom Gärtner']
    # Several words are looked for one by one, wherever they stand in the mail.
    assert subjects(client, base, folder='all', query='reise archivierte') == ['Archivierte Reise']
    assert subjects(client, base, folder='all', query='gärtner rechnung') == ['Rechnung vom Gärtner']
    assert subjects(client, base, folder='all', query='reise rechnung') == []
    assert subjects(client, base, folder='all', query='gruß', subject='Gesendeter Gruß') == ['Gesendeter Gruß']
    assert subjects(client, base, folder='all', query='gruß', subject='Gärtner') == []
    gmail['abilities'].append('no-umlauts')
    refused = client.get(base + '/messages', params={'query': 'gärtner'})
    assert refused.status_code == 422 and 'Umlaute' in refused.json()['detail']


def test_archive_and_undo_from_the_inbox(client, gmail, base):  # noqa: F811
    row = message(client, base, 'Projektplan Müller', folder='inbox')
    # „Archiv“ is a label the person made; the mail must not land there.
    undo = change(client, base, 'archive', row['id'])['undo']
    assert subjects(client, base, folder='inbox') == ['Rechnung vom Gärtner']
    assert 'Projektplan Müller' in subjects(client, base, folder='all') and not gmail['folders']['Archiv']
    change(client, base, 'restore', undo['message_id'], undo['origin'])
    assert subjects(client, base, folder='inbox') == ['Projektplan Müller', 'Rechnung vom Gärtner']
    assert len(subjects(client, base, folder='all')) == 4


def test_a_mail_opened_under_all_is_archived_and_deleted_like_in_the_inbox(client, gmail, base):  # noqa: F811
    inbox_mail = 'Rechnung vom Gärtner'
    row = message(client, base, inbox_mail, folder='all')
    undo = change(client, base, 'archive', row['id'])['undo']
    assert inbox_mail not in subjects(client, base, folder='inbox')
    change(client, base, 'restore', undo['message_id'], undo['origin'])
    assert inbox_mail in subjects(client, base, folder='inbox')
    # Deleted under „Alle“, undone: back in the inbox, where it was.
    row = message(client, base, inbox_mail, folder='all')
    undo = change(client, base, 'delete', row['id'])['undo']
    assert inbox_mail not in subjects(client, base, folder='all') + subjects(client, base, folder='inbox')
    change(client, base, 'restore', undo['message_id'], undo['origin'])
    assert inbox_mail in subjects(client, base, folder='inbox') and inbox_mail in subjects(client, base, folder='all')
    # Already archived: nothing to archive; deleted and undone it is back under „Alle“ only.
    row = message(client, base, 'Archivierte Reise', folder='all')
    assert change(client, base, 'archive', row['id'])['changed'] is False
    undo = change(client, base, 'delete', row['id'])['undo']
    assert places(gmail, 'Archivierte Reise') == [Gmail.TRASH]
    change(client, base, 'restore', undo['message_id'], undo['origin'])
    assert places(gmail, 'Archivierte Reise') == [Gmail.ALL]


def test_read_and_unread_hold_in_every_folder(client, gmail, base):  # noqa: F811
    row = message(client, base, 'Projektplan Müller', folder='all')
    assert row['unread'] and subjects(client, base, folder='inbox', unread=True) == ['Projektplan Müller']
    change(client, base, 'read', row['id'])
    assert subjects(client, base, folder='inbox', unread=True) == []
    change(client, base, 'unread', row['id'])
    assert subjects(client, base, folder='inbox', unread=True) == ['Projektplan Müller']


def test_open_attachments_and_reply_leave_one_sent_copy(client, gmail, base):  # noqa: F811
    row = message(client, base, 'Projektplan Müller', folder='all')
    opened = client.get(base + '/messages/read', params={'message_id': row['id']}).json()
    assert opened['body'].startswith('Hallo Jonas') and '<script' not in opened['body_html']
    [file] = client.get(base + '/messages/attachments', params={'message_id': row['id']}).json()['attachments']
    download = client.get(
        base + '/messages/attachments/download', params={'message_id': row['id'], 'attachment_id': file['id']}
    )
    assert download.content == b'Inhalt 123'
    staged = client.post(base + '/send-approvals', json={'reply_to_message_id': row['id'], 'html': '<p>Danke!</p>'})
    approval = staged.json()
    sent = client.post(f"/api/myai/mail/send-approvals/{approval['id']}/confirm", json={'digest': approval['digest']})
    assert sent.json()['status'] == 'sent'
    # The fake Gmail fails on a copy MyAI would file itself; it keeps exactly its own.
    assert len(gmail['sent']) == 1 and subjects(client, base, folder='sentitems').count('AW: Projektplan Müller') == 1


def test_a_hidden_gmail_folder_is_named_with_the_way_to_show_it(client, gmail, base, monkeypatch):  # noqa: F811
    folders = {name: flags for name, flags in Gmail.FOLDERS.items() if name not in (Gmail.ALL, Gmail.TRASH)}
    monkeypatch.setattr(Gmail, 'FOLDERS', folders)
    gmail['folders'].pop('Archiv')
    monkeypatch.delitem(folders, 'Archiv')
    row = message(client, base, 'Projektplan Müller', folder='all')  # then „Alle“ is what the inbox holds
    for action, name in (('archive', 'Alle Nachrichten'), ('delete', 'Papierkorb')):
        refused = client.post(base + '/messages/change', json={'message_id': row['id'], 'action': action})
        assert refused.status_code == 409 and f'„{name}“' in refused.json()['detail']


def test_a_huge_folder_is_asked_only_for_its_newest_mails(client, gmail, base, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mail_imap, 'MAX_SCAN', 3)
    newest = subjects(client, base, folder='all')
    assert len(newest) == 3 and gmail['searches'][-1][0] == '2:*'
    # A search looks through all of it.
    assert subjects(client, base, folder='all', query='reise') == ['Archivierte Reise']


def test_mails_of_today_reach_the_mail_rules(client, gmail, base):  # noqa: F811
    """A rule looks at the minutes since its last look; IMAP itself only compares whole days."""
    now = datetime.now(timezone.utc)
    for subject, minutes in (('Eben', 3), ('Vorhin', 45)):
        # The sender's own date does not count, only when Gmail received it.
        raw = imap_fixture.mail(7, subject).replace(
            b'Mon, 07 Dec 2026 09:00:00 +0100', b'Tue, 01 Dec 2026 09:00:00 +0000'
        )
        moment = (now - timedelta(minutes=minutes)).timestamp()
        imap_fixture.gmail_deliver(gmail, raw, 'INBOX', internal=moment)
    account = base.rsplit('/', 1)[1]
    period = Filters(sender='anna@example.org', folder='inbox', start=now - timedelta(minutes=10), end=now)
    rows, following = asyncio.run(mail_accounts.message_page('alice', account, period, 15))
    assert [row['subject'] for row in rows] == ['Eben'] and following is None
    read = asyncio.run(mail_accounts.read_message(account, rows[0]['id'], 'alice'))
    assert datetime.fromisoformat(read['received']) >= period.start


def test_special_folders_are_taken_by_their_mark_and_not_by_their_name():
    class Conn:
        def list(self):
            return 'OK', [
                b'(\\HasNoChildren \\Junk) "/" "Archiv"',
                b'(\\HasNoChildren) "/" "Papierkorb"',
                b'(\\HasNoChildren \\Trash) "/" "M&APw-ll"',
                b'(\\Noselect \\HasChildren) "/" "Sent"',
                b'(\\HasNoChildren) "/" "Gesendet"',
            ]

    assert mail_imap.folder(Conn(), 'trash') == 'M&APw-ll'
    assert mail_imap.folder(Conn(), 'archive') is None
    assert mail_imap.folder(Conn(), 'sentitems') == 'Gesendet'
    assert mail_imap.folder(Conn(), 'all') == 'INBOX'


def test_an_old_google_sign_in_for_the_same_mailbox_stays_and_is_told_apart(client, gmail):  # noqa: F811
    old = 'mail-' + 'a' * 64
    with client.sessions() as db:
        db.add(
            EmailAccount(id=old, owner='alice', name='Jonas.Beispiel@Gmail.com', enabled=True, oauth_provider='google')
        )
        db.commit()
    new = connect(client).json()['id']
    labels = {item['id']: item['label'] for item in client.get('/api/myai/mail/accounts').json()['accounts']}
    assert labels == {old: 'Jonas.Beispiel@Gmail.com (alte Anmeldung)', new: ADDRESS}


def test_mail_rules_of_the_old_sign_in_go_on_and_no_mail_is_worked_on_twice(client, gmail, monkeypatch):  # noqa: F811
    now = datetime.now(timezone.utc)
    old = 'mail-' + 'a' * 64
    monkeypatch.setattr(mail_workflows, 'SessionLocal', client.sessions)
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    monkeypatch.setattr(mail_workflows, 'mail_reading_allowed', lambda owner: True)
    monkeypatch.setattr(mail_workflows, 'paused', lambda owner: False)
    monkeypatch.setattr(mail_workflows, 'paused_owners', lambda: set())
    client.app.include_router(mail_workflows.router)
    asked = []

    async def prepare(owner, rule, subject, text, authorize):
        asked.append(subject)
        return {'draft': 'Danke.'}

    monkeypatch.setattr(mail_workflows, '_prepare_model', prepare)
    ids = {}
    # Minutes ago each mail came. The old connection's last run ended 7 minutes ago (it leaves out the last 30
    # seconds), noted its mails 6.5 minutes ago and broke off after the 15 newest.
    page = [(f'Seite {number}', 9 - number / 10) for number in range(1, 21)]
    handed = {'Erledigt': ('done', 18), 'Wartet': ('queued', 11)}
    handed |= {subject: ('done', 6.5) for subject, _ in page[5:]}
    for subject, came in (('Erledigt', 20), ('Wartet', 12), *page, ('Lücke', 6.7), ('Neu', 4)):
        ids[subject] = format(1870000000000000000 + gmail['msgid'] + 1, 'x')  # as Google's own sign-in names it
        raw = imap_fixture.mail(1, subject).replace(b'<m1@', f'<m{gmail["msgid"]}@'.encode())
        imap_fixture.gmail_deliver(gmail, raw, 'INBOX', internal=(now - timedelta(minutes=came)).timestamp())
    with client.sessions() as db:
        db.add(EmailAccount(id=old, owner='alice', name=ADDRESS.upper(), enabled=True, oauth_provider='google'))
        db.commit()
    made = client.post(
        f'/api/myai/mail/accounts/{old}/workflows',
        json={'sender': 'anna@example.org', 'draft': True, 'background': True},
    )
    assert made.status_code == 200, made.text
    rule = made.json()['id']
    with client.sessions() as db:
        row = db.get(PendingExternalAction, rule)
        settings = json.loads(row.payload)
        settings.update(
            started=(now - timedelta(hours=1)).isoformat(),
            through=(now - timedelta(minutes=10)).isoformat(),
            read_reconnect=True,
            continuation='alt',
            scan_end=now.isoformat(),
        )
        row.payload = json.dumps(settings)
        for subject, (status, noted) in handed.items():
            db.add(
                PendingExternalAction(
                    id=mail_workflows._result_id(rule, ids[subject]),
                    owner='alice',
                    session_id=old,
                    domain='managed_mail_workflow_result',
                    action=rule,
                    payload=json.dumps({'message_id': ids[subject], 'subject': subject, 'from': 'anna@example.org'}),
                    status=status,
                    created_at=(now - timedelta(minutes=noted)).replace(tzinfo=None),
                )
            )
        db.commit()
    response = connect(client).json()
    assert response['moved'] == {'rules': 1, 'away': None}
    new = response['id']
    for _ in range(12):
        with client.sessions() as db:  # as if the time until the next look were over
            row = db.get(PendingExternalAction, rule)
            row.payload = json.dumps({k: v for k, v in json.loads(row.payload).items() if k != 'last_check'})
            db.commit()
        asyncio.run(mail_workflows.background_check(lambda owner: owner == 'alice'))
    # Each mail nobody had looked at: exactly once; those of the old connection not again.
    assert sorted(asked) == sorted(['Lücke', 'Neu', 'Wartet', *(subject for subject, _ in page[:5])])
    state = client.get(f'/api/myai/mail/accounts/{new}/workflows').json()
    assert [item['id'] for item in state['rules']] == [rule] and not state['read_reconnect']
    with client.sessions() as db:
        results = db.query(PendingExternalAction).filter_by(session_id=new, action=rule).all()
        assert sorted(json.loads(item.payload)['subject'] for item in results) == sorted(ids)
        assert {item.status for item in results} == {'done'}
        # Once the time before the move is behind it, nothing more is compared.
        row = db.get(PendingExternalAction, rule)
        settings = {**json.loads(row.payload), 'moved': (now - timedelta(hours=1)).isoformat()}
        settings.pop('last_check')
        row.payload = json.dumps(settings)
        db.commit()
    asyncio.run(mail_workflows.background_check(lambda owner: owner == 'alice'))
    with client.sessions() as db:
        assert 'moved' not in json.loads(db.get(PendingExternalAction, rule).payload)
    # An earlier result still opens its mail, and removing the old account takes nothing along.
    opened = client.get(f'/api/myai/mail/accounts/{new}/messages/read', params={'message_id': ids['Erledigt']})
    assert opened.status_code == 200 and opened.json()['subject'] == 'Erledigt'
    # Its buttons work as well.
    base = f'/api/myai/mail/accounts/{new}'
    assert client.post(base + '/modify-access').json() == {'modify_enabled': True}
    change(client, base, 'unread', ids['Erledigt'])
    assert not next(item for item in gmail['folders']['INBOX'] if b'Subject: Erledigt' in item['raw'])['seen']
    for action in ('archive', 'delete'):
        undo = change(client, base, action, ids['Erledigt'])['undo']
        assert 'INBOX' not in places(gmail, 'Erledigt')
        change(client, base, 'restore', undo['message_id'], undo['origin'])
        assert places(gmail, 'Erledigt') == ['INBOX', Gmail.ALL]
    with client.sessions() as db:
        mail_workflows.disconnect_workflows(db, 'alice', old)
        db.commit()
    assert len(client.get(f'/api/myai/mail/accounts/{new}/workflows').json()['rules']) == 1


def test_a_rule_the_new_mailbox_has_already_is_not_doubled(client, gmail, monkeypatch):  # noqa: F811
    old = 'mail-' + 'a' * 64
    monkeypatch.setattr(mail_workflows, 'SessionLocal', client.sessions)
    client.app.include_router(mail_workflows.router)
    new = connect(client).json()['id']
    with client.sessions() as db:
        db.add(EmailAccount(id=old, owner='alice', name=ADDRESS, enabled=True, oauth_provider='google'))
        db.add(
            EmailAccount(
                id='mail-' + 'b' * 64, owner='alice', name='x@gmail.com', enabled=True, oauth_provider='google'
            )
        )
        db.add(EmailAccount(id='mail-' + 'c' * 64, owner='bert', name=ADDRESS, enabled=True, oauth_provider='google'))
        db.commit()
    for account in (old, new, 'mail-' + 'b' * 64):
        rule = {'sender': 'anna@example.org', 'draft': True}
        assert client.post(f'/api/myai/mail/accounts/{account}/workflows', json=rule).status_code == 200
    assert connect(client).json()['moved']['rules'] == 0
    for account in (old, new, 'mail-' + 'b' * 64):
        assert len(client.get(f'/api/myai/mail/accounts/{account}/workflows').json()['rules']) == 1


def test_a_refused_password_is_renewed_in_the_same_mailbox(client, gmail):  # noqa: F811
    account = connect(client, send=True).json()['id']
    gmail['login'] = (ADDRESS, 'qrstuvwxyzabcdef')
    refused = client.get(f'/api/myai/mail/accounts/{account}/messages')
    assert refused.status_code == 422 and refused.headers['X-MyAI-Mail-Reconnect'] == 'password'
    gmail['refusal'] = '[ALERT] Too many simultaneous connections'
    busy = client.get(f'/api/myai/mail/accounts/{account}/messages')
    assert busy.status_code == 502 and 'X-MyAI-Mail-Reconnect' not in busy.headers
    again = connect(client, password='qrst uvwx yzab cdef').json()
    assert again['id'] == account and again['rights_kept'] and again['send_enabled'] and not again['modify_enabled']
    assert len(client.get('/api/myai/mail/accounts').json()['accounts']) == 1


def test_renewing_the_password_needs_no_server_settings_again(client, monkeypatch):  # noqa: F811
    async def nothing(address):
        return None

    monkeypatch.setattr(mail_imap, 'discover', nothing)
    address = 'jonas@uni.example'
    servers = {
        'imap': {'host': 'mail.uni.example', 'port': 143, 'tls': 'starttls'},
        'smtp': {'host': 'smtp.uni.example', 'port': 465, 'tls': 'ssl'},
    }
    login = {'address': address, 'password': imap_fixture.PASSWORD}
    first = client.post('/api/myai/mail/imap/connect', json={**login, **servers, 'user': imap_fixture.ADDRESS})
    assert first.status_code == 201, first.text
    found = client.post('/api/myai/mail/imap/lookup', json={'address': address}).json()
    assert found == {'provider': 'other', 'servers_known': True}
    again = client.post('/api/myai/mail/imap/connect', json=login)
    assert again.status_code == 201 and again.json()['id'] == first.json()['id']
    with client.sessions() as db:
        row = db.get(EmailAccount, first.json()['id'])
        assert (row.imap_host, row.imap_user, row.smtp_host) == (
            'mail.uni.example',
            imap_fixture.ADDRESS,
            'smtp.uni.example',
        )
