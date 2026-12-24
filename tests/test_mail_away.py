"""Abwesenheit (Paket C): MyAI answers new mail by itself, against the synthetic IMAP/SMTP server of the tests.

One test per rule of the brief: approval checked by the server, each sender once, lists, automatic mail, noreply,
own addresses, outside the period, the hourly limit, a changed text without a new approval, paused. No network, no
real mailbox, no model.
"""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime
import hashlib
from pathlib import Path
import json
import smtplib
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401  prepare the synthetic import settings
from myai.base.database import EmailAccount, PendingExternalAction  # noqa: E402
from myai import (  # noqa: E402
    assistant,
    mail_accounts,
    mail_away,
    mail_imap,
    mail_send,
    mail_send_approval,
    mail_signature,
)
from myai.base import secret_storage  # noqa: E402
from tools import imap_fixture  # noqa: E402

ADDRESS, PASSWORD = imap_fixture.ADDRESS, imap_fixture.PASSWORD
TEXT = 'Vielen Dank für Ihre Nachricht.\nIch bin bis einschließlich 31.12. nicht erreichbar.\n\nViele Grüße'
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def server(monkeypatch):
    state = imap_fixture.new_state()
    state['folders']['INBOX'] = []
    imap_fixture.install(mail_imap, state, monkeypatch.setattr)
    return state


@pytest.fixture
def client(monkeypatch, tmp_path, server):
    engine = create_engine('sqlite:///' + str(tmp_path / 'away.sqlite3'))
    sessions = sessionmaker(bind=engine)
    EmailAccount.__table__.create(engine)
    PendingExternalAction.__table__.create(engine)
    for module in (mail_accounts, mail_send, mail_send_approval, mail_away):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    monkeypatch.setattr(mail_away, '_cycle', asyncio.Lock())
    switches = {'paused': set(), 'reading': True}
    monkeypatch.setattr(mail_away, 'paused', lambda owner: owner in switches['paused'])
    monkeypatch.setattr(mail_away, 'paused_owners', lambda: set(switches['paused']))
    monkeypatch.setattr(mail_away, 'mail_reading_allowed', lambda owner: switches['reading'])
    mail_imap.KNOWN['example-mail.de'] = (
        ('imap.example-mail.de', 993, 'ssl'),
        ('smtp.example-mail.de', 587, 'starttls'),
    )
    app = FastAPI()
    for router in (mail_accounts.router, mail_send.router, mail_away.router):
        app.include_router(router)
    app.dependency_overrides[assistant._owner] = lambda: 'alice'
    app.dependency_overrides[mail_accounts._owner] = lambda: 'alice'
    with TestClient(app, base_url='http://127.0.0.1:8765') as test_client:
        test_client.sessions = sessions
        test_client.switches = switches
        yield test_client
    mail_imap.KNOWN.pop('example-mail.de', None)


def connect(client, send=True):
    response = client.post('/api/myai/mail/imap/connect', json={'address': ADDRESS, 'password': PASSWORD, 'send': send})
    assert response.status_code == 201, response.text
    return response.json()['id']


def period(start=-1, end=48):
    now = datetime.now(timezone.utc)
    return (now + timedelta(minutes=start)).isoformat(), (now + timedelta(hours=end)).isoformat()


def set_up(client, account, *, text=TEXT, start=-1, end=48):
    begin, until = period(start, end)
    body = {'account_id': account, 'start': begin, 'end': until, 'text': text}
    checked = client.post('/api/myai/mail/away/check', json=body)
    assert checked.status_code == 200, checked.text
    made = client.post(
        '/api/myai/mail/away', json={**body, 'id': checked.json()['id'], 'approval': checked.json()['approval']}
    )
    assert made.status_code == 201, made.text
    return made.json()


def arrive(server, sender='Anna <anna@example.org>', subject='Projektplan', *, minutes=0, seconds=2, **headers):
    """A new mail in the inbox; minutes: when the server received it, relative to now."""
    # The server notes whole seconds: a mail of this very moment is a second later than the approval.
    moment = datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=seconds)
    message = EmailMessage()
    if sender is not None:
        message['From'] = sender
    message['To'] = ADDRESS
    message['Subject'] = subject
    message['Date'] = format_datetime(moment)
    number = len(server['folders']['INBOX']) + 1
    message['Message-ID'] = f'<away{number}@example.org>'
    for name, value in headers.items():
        message[name.replace('_', '-')] = value
    message.set_content('Hallo Jonas, wie geht es dem Plan?')
    server['folders']['INBOX'].append({'raw': message.as_bytes(), 'seen': False, 'internal': moment.timestamp()})


def tick(client, seconds=40):
    # The scan reads mail up to 30 seconds ago; the tests let the clock run that far (or further).
    later = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    original = mail_away._now
    mail_away._now = lambda: later
    try:
        with client.sessions() as db:
            for row in db.query(PendingExternalAction).filter_by(domain=mail_away.AWAY):
                settings = json.loads(row.payload)
                settings.pop('last_check', None)
                row.payload = json.dumps(settings)
            db.commit()
        asyncio.run(mail_away.background_tick(lambda owner: owner == 'alice'))
    finally:
        mail_away._now = original


def sent(server):
    return [BytesParser(policy=policy.default).parsebytes(data) for _, _, data in server['sent']]


def listed(client):
    return client.get('/api/myai/mail/away').json()['away']


# ---- Setting it up ----------------------------------------------------------------------------------------------


def test_setting_up_needs_the_send_right_and_the_approval_the_server_made(client, server):
    account = connect(client, send=False)
    begin, until = period()
    body = {'account_id': account, 'start': begin, 'end': until, 'text': TEXT}
    missing = client.post('/api/myai/mail/away/check', json=body)
    assert missing.status_code == 409 and 'Was darf MyAI?' in missing.json()['detail']
    assert client.post(f'/api/myai/mail/accounts/{account}/send-access').json() == {'send_enabled': True}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    assert checked['sender'] == ADDRESS and len(checked['approval']) == 64
    # Without the approval, with one for another text or another automation: nothing is set up.
    for wrong in (
        {'approval': '0' * 64, 'id': checked['id']},
        {'approval': checked['approval'], 'id': checked['id'], 'text': TEXT + ' Anders.'},
        {'approval': checked['approval'], 'id': 'f' * 32},
    ):
        refused = client.post('/api/myai/mail/away', json={**body, **wrong})
        assert refused.status_code == 409, refused.text
    assert listed(client) == []
    made = client.post('/api/myai/mail/away', json={**body, 'id': checked['id'], 'approval': checked['approval']})
    assert made.status_code == 201
    [item] = listed(client)
    assert item['enabled'] and item['sent'] == 0 and item['text'] == TEXT and not item['over']
    # One per mailbox at a time; nothing is sent while setting up.
    again = client.post('/api/myai/mail/away/check', json=body)
    assert again.status_code == 409 and 'schon eine Abwesenheit' in again.json()['detail']
    assert server['sent'] == []


def test_the_period_must_make_sense(client):
    account = connect(client)
    now = datetime.now(timezone.utc)
    for start, end, word in (
        (now, now - timedelta(hours=1), 'nach dem Beginn'),
        (now - timedelta(days=3), now - timedelta(days=1), 'Vergangenheit'),
        (now, now + timedelta(days=120), 'höchstens'),
    ):
        response = client.post(
            '/api/myai/mail/away/check',
            json={'account_id': account, 'start': start.isoformat(), 'end': end.isoformat(), 'text': TEXT},
        )
        assert response.status_code == 422 and word in response.json()['detail'], response.text
    naive = client.post(
        '/api/myai/mail/away/check',
        json={'account_id': account, 'start': '2026-12-20T08:00', 'end': '2026-12-31T23:59', 'text': TEXT},
    )
    assert naive.status_code == 422


# ---- Answering ---------------------------------------------------------------------------------------------------


def test_each_sender_gets_the_fixed_answer_once_marked_as_automatic(client, server):
    account = connect(client)
    set_up(client, account)
    arrive(server)
    tick(client)
    [answer] = sent(server)
    assert str(answer['To']) == 'anna@example.org' and str(answer['From']) == ADDRESS
    # A fixed subject: never the one of the mail it answers.
    assert str(answer['Subject']) == 'Abwesend'
    assert answer['Auto-Submitted'] == 'auto-replied' and answer['X-Auto-Response-Suppress'] == 'All'
    assert answer['In-Reply-To'] == '<away1@example.org>'
    plain = answer.get_body(('plain',)).get_content().replace('\r\n', '\n')
    assert plain.startswith('Vielen Dank für Ihre Nachricht.\nIch bin bis einschließlich 31.12. nicht erreichbar.')
    # The second mail of the same sender, also with another spelling of the address: no second answer.
    arrive(server, sender='ANNA@Example.org', subject='Noch etwas')
    arrive(server, sender='Anna <anna+news@example.org>', subject='Und noch etwas')
    arrive(server, sender='Bob <bob@example.org>', subject='Frage')
    tick(client)
    tick(client)
    assert [str(mail['To']) for mail in sent(server)] == ['anna@example.org', 'bob@example.org']
    [item] = listed(client)
    assert item['sent'] == 2 and item['enabled']
    # The approved answer goes through the send ledger like every mail.
    with client.sessions() as db:
        statuses = [row.status for row in db.query(PendingExternalAction).filter_by(domain='managed_mail_send')]
    assert statuses == ['sent', 'sent']


@pytest.mark.parametrize(
    'sender, headers, why',
    [
        ('Liste <news@example.org>', {'List_Id': '<news.example.org>'}, 'list'),
        ('Liste <news@example.org>', {'List_Unsubscribe': '<mailto:off@example.org>'}, 'list'),
        ('Rundbrief <info@example.org>', {'Precedence': 'bulk'}, 'list'),
        ('Robot <robot@example.org>', {'Auto_Submitted': 'auto-generated'}, 'automatic'),
        ('Kollege <kollege@example.org>', {'Auto_Submitted': 'auto-replied'}, 'automatic'),
        ('Exchange <ex@example.org>', {'X_Auto_Response_Suppress': 'OOF, AutoReply'}, 'automatic'),
        ('Shop <noreply@shop.example>', {}, 'noreply'),
        ('Shop <no-reply@shop.example>', {}, 'noreply'),
        ('MAILER-DAEMON <mailer-daemon@example.org>', {}, 'noreply'),
        ('Postmaster <postmaster@example.org>', {}, 'noreply'),
        ('Ich <jonas@example-mail.de>', {}, 'own'),
        ('Ich <jonas+test@example-mail.de>', {}, 'own'),
        ('Ich <JONAS@EXAMPLE-MAIL.DE>', {}, 'own'),
        ('Shop <no-reply+abc@shop.example>', {}, 'noreply'),
        ('Anna <anna@example.org>', {'Return_Path': '<>'}, 'bounce'),
        ('Anna <anna@example.org>', {'X_Spam_Flag': 'YES'}, 'spam'),
        ('kaputt', {}, 'sender'),
        (None, {}, 'sender'),
    ],
)
def test_no_answer_to_lists_automatic_mail_noreply_own_addresses_or_unclear_senders(
    client, server, sender, headers, why
):
    account = connect(client)
    set_up(client, account)
    arrive(server, sender=sender, **headers)
    tick(client)
    assert server['sent'] == []
    with client.sessions() as db:
        [item] = db.query(PendingExternalAction).filter_by(domain='managed_mail_away_item').all()
        assert item.status == 'skipped' and json.loads(item.payload)['note'] == why


def test_auto_submitted_no_is_a_person(client, server):
    account = connect(client)
    set_up(client, account)
    arrive(server, Auto_Submitted='no')
    tick(client)
    assert len(server['sent']) == 1


def test_no_answer_outside_the_period(client, server):
    account = connect(client)
    # Mail that came before the approval stays unanswered, even if the period began earlier.
    arrive(server, sender='Alt <alt@example.org>', minutes=-30)
    set_up(client, account, start=-120)
    tick(client)
    assert server['sent'] == []
    # A period that has not begun answers nothing yet.
    client.delete(f"/api/myai/mail/away/{listed(client)[0]['id']}")
    set_up(client, account, start=60, end=48)
    arrive(server, sender='Neu <neu@example.org>')
    tick(client)
    assert server['sent'] == []
    # After the end it is over by itself and stays off.
    with client.sessions() as db:
        row = db.query(PendingExternalAction).filter_by(domain=mail_away.AWAY).one()
        settings = json.loads(row.payload)
        settings['end'] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        row.payload = json.dumps(settings)
        db.commit()
    tick(client)
    [item] = listed(client)
    assert item['over'] and not item['enabled'] and server['sent'] == []
    switched = client.patch(f"/api/myai/mail/away/{item['id']}", json={'enabled': True})
    assert switched.status_code == 409 and 'vorbei' in switched.json()['detail']


def test_the_hourly_limit_waits_for_the_next_hour_and_stays_on(client, server, monkeypatch):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 2)
    account = connect(client)
    set_up(client, account)
    for number in range(4):
        arrive(server, sender=f'Person {number} <person{number}@example.org>')
    tick(client)
    assert len(server['sent']) == 2
    [item] = listed(client)
    # A flood of mail does not switch it off: it waits and says so.
    assert item['enabled'] and item['error'].startswith('Wartet:') and 'nächsten Stunde' in item['error']
    assert item['sent'] == 2
    tick(client, seconds=600)
    assert len(server['sent']) == 2
    # An hour on, the waiting mail is answered by itself.
    tick(client, seconds=3700)
    assert len(server['sent']) == 4 and listed(client)[0]['error'] is None


def test_the_daily_limit_waits_for_the_next_day(client, server, monkeypatch):
    monkeypatch.setattr(mail_away, 'DAY_LIMIT', 2)
    account = connect(client)
    set_up(client, account)
    for number in range(3):
        arrive(server, sender=f'Person {number} <person{number}@example.org>')
    tick(client)
    assert len(server['sent']) == 2
    [item] = listed(client)
    assert item['enabled'] and item['error'].startswith('Wartet:') and '24 Stunden' in item['error']
    tick(client, seconds=3700)
    assert len(server['sent']) == 2
    tick(client, seconds=86400 + 120)
    assert len(server['sent']) == 3


def marks(client, address=None):
    """The answers the limits count: (mailbox, age in seconds), oldest first; address: only that mailbox's."""
    wanted = mail_away.mailbox_key(address) if address else None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with client.sessions() as db:
        rows = (
            db.query(PendingExternalAction)
            .filter_by(domain=mail_away._WINDOW)
            .order_by(PendingExternalAction.created_at)
        )
        return [
            (row.session_id, (now - row.created_at).total_seconds()) for row in rows if wanted in (None, row.session_id)
        ]


def note(client, address, ago, *, count=1, status='sent'):
    """Answers that went out `ago` seconds ago (before this test began), as the limits remember them."""
    moment = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=ago)
    with client.sessions() as db:
        for _ in range(count):
            db.add(
                PendingExternalAction(
                    id=uuid.uuid4().hex,
                    owner='alice',
                    session_id=mail_away.mailbox_key(address),
                    domain=mail_away._WINDOW,
                    action='old',
                    payload='{}',
                    status=status,
                    created_at=moment,
                )
            )
        db.commit()


@pytest.mark.parametrize(('limit', 'span'), [('HOUR_LIMIT', 3600), ('DAY_LIMIT', 86400)])
def test_the_limit_is_a_sliding_window_old_answers_drop_off_one_by_one(client, server, monkeypatch, limit, span):
    monkeypatch.setattr(mail_away, limit, 2)
    account = connect(client)
    set_up(client, account)
    # One answer leaves the window in a minute and a half, the other much later.
    note(client, ADDRESS, span - 100)
    note(client, ADDRESS, 50)
    for number in range(5):
        arrive(server, sender=f'Person {number} <person{number}@example.org>')
    tick(client)
    assert server['sent'] == []
    assert listed(client)[0]['error'].startswith('Wartet:')
    # The older one is past the window: exactly one place is free.
    tick(client, 150)
    assert len(server['sent']) == 1
    # Everything of the window has gone by (the answer just sent too): two places are free again, no more.
    tick(client, span + 400)
    assert len(server['sent']) == 3
    assert listed(client)[0]['error'].startswith('Wartet:')


@pytest.mark.parametrize(('limit', 'span'), [('HOUR_LIMIT', 3600), ('DAY_LIMIT', 86400)])
def test_editing_switching_or_setting_up_anew_never_empties_the_window(client, server, monkeypatch, limit, span):
    monkeypatch.setattr(mail_away, limit, 2)
    account = connect(client)
    made = set_up(client, account)
    arrive(server, sender='Anna <anna@example.org>')
    arrive(server, sender='Bert <bert@example.org>')
    tick(client)
    assert len(server['sent']) == 2
    # Off and on again.
    assert client.patch(f"/api/myai/mail/away/{made['id']}", json={'enabled': False}).status_code == 200
    assert client.patch(f"/api/myai/mail/away/{made['id']}", json={'enabled': True}).status_code == 200
    # Edited with a new approval.
    body = {'account_id': account, 'start': made['start'], 'end': made['end'], 'text': 'Neu', 'id': made['id']}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    changed = client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': checked['approval']})
    assert changed.status_code == 200 and changed.json()['enabled']
    arrive(server, sender='Cora <cora@example.org>', seconds=10)
    tick(client)
    assert len(server['sent']) == 2
    assert listed(client)[0]['error'].startswith('Wartet:')
    # Deleted and set up anew.
    assert client.delete(f"/api/myai/mail/away/{made['id']}").status_code == 200
    assert len(marks(client, ADDRESS)) == 2  # the answers stay remembered
    set_up(client, account)
    arrive(server, sender='Dora <dora@example.org>', seconds=10)
    tick(client)
    assert len(server['sent']) == 2
    assert listed(client)[0]['error'].startswith('Wartet:') and listed(client)[0]['sent'] == 0
    # Only time frees the places: both waiting mails (Cora's and Dora's) are answered then.
    tick(client, span + 120)
    assert len(server['sent']) == 4


def test_every_mailbox_has_its_own_window(client, server, monkeypatch):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 2)
    other = 'other@example.org'
    note(client, other, 60, count=2)  # another mailbox is at its limit
    account = connect(client)
    made = set_up(client, account)
    arrive(server, sender='Anna <anna@example.org>')
    arrive(server, sender='Bert <bert@example.org>')
    arrive(server, sender='Cora <cora@example.org>')
    tick(client)
    # Not blocked by the other one, and not using up its places.
    assert len(server['sent']) == 2 and len(marks(client, ADDRESS)) == 2 and len(marks(client, other)) == 2
    # Changing or removing this automation leaves the other mailbox's answers alone.
    body = {'account_id': account, 'start': made['start'], 'end': made['end'], 'text': 'Neu', 'id': made['id']}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    assert (
        client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': checked['approval']}).status_code
        == 200
    )
    assert client.delete(f"/api/myai/mail/away/{made['id']}").status_code == 200
    assert len(marks(client, other)) == 2 and len(marks(client, ADDRESS)) == 2


def test_deleting_the_rule_before_connecting_the_mailbox_anew_keeps_the_window(client, server, signatures, monkeypatch):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 2)
    old_sign_in(client)
    made = set_up(client, OLD)
    note(client, ADDRESS, 600, count=2)
    assert client.delete(f"/api/myai/mail/away/{made['id']}").status_code == 200
    assert listed(client) == [] and len(marks(client, ADDRESS)) == 2
    # No rule to move: the new connection still has the same mailbox, so the same places are used up.
    new = reconnect(client)
    assert new['moved']['away'] is None and new['id'] != OLD
    set_up(client, new['id'])
    arrive(server, sender='Anna <anna@example.org>')
    tick(client)
    assert server['sent'] == [] and listed(client)[0]['error'].startswith('Wartet:')
    assert len(marks(client, ADDRESS)) == 2


def test_an_answer_still_being_sent_counts_however_old_it_is(client, server, monkeypatch):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 1)
    monkeypatch.setattr(mail_away, 'DAY_LIMIT', 1)
    account = connect(client)
    set_up(client, account)
    note(client, ADDRESS, 90000, status='sending')
    arrive(server, sender='Anna <anna@example.org>')
    tick(client)
    assert server['sent'] == [] and listed(client)[0]['error'].startswith('Wartet:')
    # Not forgotten by the pruning of the tick either, until it is settled.
    assert [status for status in window_statuses(client)] == ['sending']
    with client.sessions() as db:
        db.query(PendingExternalAction).filter_by(domain=mail_away._WINDOW).update({'status': 'sent'})
        db.commit()
    tick(client, 150)  # the waiting mail is looked at again after the minute it was told to wait
    assert len(server['sent']) == 1 and window_statuses(client) == ['sent']  # the old place was pruned once settled


def window_statuses(client):
    with client.sessions() as db:
        return [row.status for row in db.query(PendingExternalAction).filter_by(domain=mail_away._WINDOW)]


@pytest.mark.parametrize('outcome', ['sent', 'unknown'])
def test_the_window_runs_from_when_the_send_was_settled(client, server, monkeypatch, outcome):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 1)
    account = connect(client)
    made = set_up(client, account)
    with client.sessions() as db:
        settings = json.loads(db.get(PendingExternalAction, made['id']).payload)
    claimed, identity = mail_away._claim('alice', account, made['id'], settings, 'anna@example.org')
    assert claimed is None
    # A slow send: two hours went by since the claim.
    with client.sessions() as db:
        db.query(PendingExternalAction).filter_by(domain=mail_away._WINDOW).update(
            {'created_at': datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)}
        )
        db.commit()
    assert mail_away._claim('alice', account, made['id'], settings, 'bert@example.org')[0] == 'limit'
    mail_away._settle('alice', identity, outcome)
    [(_, age)] = marks(client, ADDRESS)
    assert age < 60 and window_statuses(client) == [outcome]
    assert mail_away._claim('alice', account, made['id'], settings, 'bert@example.org')[0] == 'limit'


def test_forgetting_a_person_takes_every_away_row_and_leaves_others(client):
    with client.sessions() as db:
        for owner in ('alice', 'bob'):
            for domain in (mail_away.AWAY, mail_away._ITEM, mail_away._SENDER, mail_away._WINDOW, 'other_domain'):
                db.add(
                    PendingExternalAction(
                        id=uuid.uuid4().hex, owner=owner, session_id='x', domain=domain, action='a', payload='{}'
                    )
                )
        db.commit()
        mail_away.forget_owner(db, 'alice')
        db.commit()
        left = {(row.owner, row.domain) for row in db.query(PendingExternalAction)}
    assert left == {('alice', 'other_domain')} | {
        ('bob', domain)
        for domain in (mail_away.AWAY, mail_away._ITEM, mail_away._SENDER, mail_away._WINDOW, 'other_domain')
    }


def test_the_window_follows_the_mailbox_connected_anew(client, server, signatures):
    old_sign_in(client)
    signatures[OLD] = '<p>Jonas</p>'
    set_up(client, OLD)
    note(client, ADDRESS, 600, count=3)
    new = reconnect(client)
    assert new['moved']['away'] == 'moved'
    assert len(marks(client, ADDRESS)) == 3


def test_answers_older_than_a_day_are_forgotten(client, server):
    account = connect(client)
    set_up(client, account)
    other = 'other@example.org'
    note(client, ADDRESS, 86400 + 60, count=3)
    note(client, other, 90000)
    note(client, ADDRESS, 7200)
    tick(client)
    # By the tick of every mailbox, with or without mail; what still counts for the day stays.
    assert [round(age, -2) for _, age in marks(client)] == [7200]
    arrive(server)
    tick(client)
    assert len(marks(client, ADDRESS)) == 2


def test_answers_trying_to_pass_the_limit_together_stay_within_it(client, server, monkeypatch):
    monkeypatch.setattr(mail_away, 'HOUR_LIMIT', 3)
    account = connect(client)
    made = set_up(client, account)
    with client.sessions() as db:
        settings = json.loads(db.get(PendingExternalAction, made['id']).payload)
    addresses = [
        f'person{number}@example.org' for number in range(20)
    ] * 2  # twice each: the second one is no new answer
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda address: mail_away._claim('alice', account, made['id'], settings, address)[0], addresses)
        )
    assert results.count(None) == 3
    assert set(results) <= {None, 'limit', 'answered'}
    assert len(marks(client, ADDRESS)) == 3
    # An answer that did not leave gives its place back; one that may have left keeps it.
    with client.sessions() as db:
        [first, second, third] = db.query(PendingExternalAction).filter_by(domain=mail_away._SENDER).all()
        identities = [first.id, second.id, third.id]
    mail_away._settle('alice', identities[0], None)
    mail_away._settle('alice', identities[1], 'unknown')
    mail_away._settle('alice', identities[2], 'sent')
    assert len(marks(client, ADDRESS)) == 2
    assert mail_away._claim('alice', account, made['id'], settings, 'new@example.org')[0] is None
    assert mail_away._claim('alice', account, made['id'], settings, 'newer@example.org')[0] == 'limit'


def test_the_answer_goes_only_to_the_from_address_with_a_fixed_subject(client, server):
    """Reply-To and the subject come from anyone: neither decides where the answer goes or what it says."""
    account = connect(client)
    set_up(client, account)
    arrive(server, sender='Mallory <mallory@evil.example>', subject='Kauf jetzt', Reply_To='victim+1@example.org')
    arrive(server, sender='Mallory <mallory@evil.example>', subject='Kauf jetzt', Reply_To='victim+2@example.org')
    arrive(server, sender='victim+1@example.org', subject='Kauf jetzt')
    arrive(server, sender='Victim+2@Example.org', subject='Kauf jetzt')
    tick(client)
    tick(client)
    answers = sent(server)
    # One answer to Mallory (not to the Reply-To) and one to the victim's own mail, whichever spelling came first.
    keys = sorted(mail_away.sender_key(recipients[0]) for _, recipients, _ in server['sent'])
    assert keys == ['mallory@evil.example', 'victim@example.org'] and len(answers) == 2
    assert {str(mail['Subject']) for mail in answers} == {'Abwesend'}
    assert all('Kauf' not in mail.as_string() for mail in answers)


def test_an_outlook_answer_goes_as_a_new_mail_to_exactly_the_sender():
    """Outlook's /reply could address the answer itself (to a Reply-To): an Abwesenheit goes by sendMail in MIME."""
    row = {
        'id': 'm1',
        'from': {'emailAddress': {'address': 'mallory@evil.example'}},
        'replyTo': [{'emailAddress': {'address': 'victim@example.org'}}],
        'subject': 'Kauf jetzt',
        'internetMessageId': '<m1@evil.example>',
    }
    source = mail_send._outlook_reply(row, 'm1', sender=ADDRESS, to_sender=True)
    snapshot = {
        **source,
        'account_id': 'mail-' + 'a' * 64,
        'bcc': [],
        'body': 'Bin weg.',
        'html': '<p>Bin weg.</p>',
        'subject': mail_send.AWAY_SUBJECT,
        'auto': True,
    }
    assert mail_send_approval._validate(snapshot)['reply']['in_reply_to'] == '<m1@evil.example>'
    endpoint, body = mail_send._outbound('microsoft', ADDRESS, snapshot)
    assert endpoint == mail_send.GRAPH + '/sendMail' and '/reply' not in endpoint
    message = BytesParser(policy=policy.default).parsebytes(base64.b64decode(body))
    assert str(message['To']) == 'mallory@evil.example' and message['Cc'] is None
    assert str(message['Subject']) == 'Abwesend' and message['Auto-Submitted'] == 'auto-replied'
    assert message['In-Reply-To'] == '<m1@evil.example>' and message['References'] == '<m1@evil.example>'
    # A confirmed answer by hand stays as it was: Outlook's /reply.
    manual = mail_send._outlook_reply(row, 'm1', sender=ADDRESS)
    assert manual['to'] == ['victim@example.org'] and 'in_reply_to' not in manual['reply']
    endpoint, _ = mail_send._outbound(
        'microsoft', ADDRESS, {**manual, 'bcc': [], 'body': 'Hallo', 'html': '<p>Hallo</p>'}
    )
    assert endpoint.endswith('/messages/m1/reply')


def test_one_spelling_per_sender():
    assert mail_away.sender_key('Ａnna+Reise@Example.ORG') == 'anna@example.org'
    assert mail_away.sender_key('ANNA@example.org') == mail_away.sender_key('anna+1@example.org')
    assert mail_away.sender_key('+x@example.org') == '+x@example.org'


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_gmail_and_outlook_heads_answer_only_the_from_address(provider):
    """The same rule on the other two ways of reading a mail's head and of building the answer."""
    reply_to = 'victim+1@example.org'
    if provider == 'google':
        row = {
            'id': 'm1',
            'threadId': 't1',
            'labelIds': ['INBOX'],
            'internalDate': str(int(datetime.now(timezone.utc).timestamp() * 1000)),
            'payload': {
                'headers': [
                    {'name': 'From', 'value': 'Mallory <mallory@evil.example>'},
                    {'name': 'Reply-To', 'value': reply_to},
                    {'name': 'Subject', 'value': 'Kauf jetzt'},
                    {'name': 'Message-ID', 'value': '<m1@evil.example>'},
                ]
            },
        }
        source = mail_send._gmail_reply(row, 'm1', sender=ADDRESS, to_sender=True)
    else:
        row = {
            'id': 'm1',
            'receivedDateTime': datetime.now(timezone.utc).isoformat(),
            'from': {'emailAddress': {'address': 'mallory@evil.example'}},
            'replyTo': [{'emailAddress': {'address': reply_to}}],
            'subject': 'Kauf jetzt',
            'internetMessageHeaders': [
                {'name': 'From', 'value': 'Mallory <mallory@evil.example>'},
                {'name': 'Reply-To', 'value': reply_to},
            ],
        }
        source = mail_send._outlook_reply(row, 'm1', sender=ADDRESS, to_sender=True)
    assert source['to'] == ['mallory@evil.example'] and source['cc'] == []

    async def fake_get(provider_, access, *, message_id=None, params=None):
        return row

    original = mail_away._get
    mail_away._get = fake_get
    try:
        info = asyncio.run(mail_away._read_headers(provider, 'token', 'm1'))
    finally:
        mail_away._get = original
    assert 'reply-to' not in info['headers']
    now = datetime.now(timezone.utc)
    settings = {'answer_from': (now - timedelta(minutes=5)).isoformat(), 'end': (now + timedelta(hours=1)).isoformat()}
    assert mail_away.decide(info, settings, {ADDRESS}) == (None, 'mallory@evil.example')


def test_a_changed_text_without_a_new_approval_sends_nothing(client, server):
    account = connect(client)
    made = set_up(client, account)
    # Changing the text needs a new approval through the form …
    begin, until = made['start'], made['end']
    body = {'account_id': account, 'start': begin, 'end': until, 'text': 'Anderer Text', 'id': made['id']}
    with client.sessions() as db:
        old = json.loads(db.get(PendingExternalAction, made['id']).payload)['approval']
    refused = client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': old})
    assert refused.status_code == 409
    # … and a text changed past it (another program, a fault) is never sent: the server checks the approval.
    with client.sessions() as db:
        row = db.get(PendingExternalAction, made['id'])
        settings = json.loads(row.payload)
        settings['text'] = 'Untergeschobener Text'
        row.payload = json.dumps(settings)
        db.commit()
    arrive(server)
    tick(client)
    assert server['sent'] == []
    [item] = listed(client)
    assert not item['enabled'] and item['error'] == mail_away.NOT_APPROVED
    # With a new approval the new text goes out, to mail from then on (a few seconds later here, so that Anna's
    # mail lies clearly before it).
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    later, original = datetime.now(timezone.utc) + timedelta(seconds=5), mail_away._now
    mail_away._now = lambda: later
    try:
        changed = client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': checked['approval']})
    finally:
        mail_away._now = original
    assert changed.status_code == 200 and changed.json()['enabled']
    arrive(server, sender='Bob <bob@example.org>', seconds=10)
    tick(client)
    [answer] = sent(server)
    assert str(answer['To']) == 'bob@example.org'
    assert answer.get_body(('plain',)).get_content().startswith('Anderer Text')


def test_another_sender_address_of_the_mailbox_needs_a_new_approval(client, server):
    account = connect(client)
    set_up(client, account)
    with client.sessions() as db:
        grant = db.get(EmailAccount, mail_accounts._send_id(account))
        grant.from_address = 'anders@example-mail.de'
        db.commit()
    arrive(server)
    tick(client)
    assert server['sent'] == [] and listed(client)[0]['error'] == mail_away.NOT_APPROVED


def test_a_changed_signature_needs_a_new_approval(client, server, monkeypatch):
    account = connect(client)
    made = set_up(client, account)
    monkeypatch.setattr(mail_signature, 'get', lambda owner, account_id: ('Neu', '<p>Neu</p>'))
    arrive(server)
    tick(client)
    assert server['sent'] == []
    [item] = listed(client)
    assert not item['enabled'] and item['error'] == mail_away.NOT_APPROVED
    # Confirmed again with the new signature: it runs and the signature goes along.
    body = {'account_id': account, 'start': made['start'], 'end': made['end'], 'text': TEXT, 'id': made['id']}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    later, original = datetime.now(timezone.utc) + timedelta(seconds=5), mail_away._now
    mail_away._now = lambda: later
    try:
        changed = client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': checked['approval']})
    finally:
        mail_away._now = original
    assert changed.status_code == 200 and changed.json()['enabled']
    arrive(server, sender='Bob <bob@example.org>', seconds=10)
    tick(client)
    [answer] = sent(server)
    assert 'Neu' in answer.get_body(('plain',)).get_content()


def test_editing_a_paused_abwesenheit_keeps_it_paused(client, server):
    account = connect(client)
    made = set_up(client, account)
    client.patch(f"/api/myai/mail/away/{made['id']}", json={'enabled': False})
    body = {'account_id': account, 'start': made['start'], 'end': made['end'], 'text': 'Neu', 'id': made['id']}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    changed = client.put(f"/api/myai/mail/away/{made['id']}", json={**body, 'approval': checked['approval']})
    assert changed.status_code == 200 and changed.json()['enabled'] is False
    arrive(server)
    tick(client)
    assert server['sent'] == []


def test_paused_on_its_own_or_with_all_answers_nothing_and_catches_up_after(client, server):
    account = connect(client)
    made = set_up(client, account)
    assert client.patch(f"/api/myai/mail/away/{made['id']}", json={'enabled': False}).json()['enabled'] is False
    arrive(server)
    tick(client)
    assert server['sent'] == []
    assert client.patch(f"/api/myai/mail/away/{made['id']}", json={'enabled': True}).json()['enabled'] is True
    client.switches['paused'].add('alice')  # „Alle anhalten“
    tick(client)
    assert server['sent'] == []
    client.switches['paused'].clear()
    tick(client)
    assert [str(mail['To']) for mail in sent(server)] == ['anna@example.org']


def test_reading_off_waits_and_says_why(client, server):
    account = connect(client)
    set_up(client, account)
    client.switches['reading'] = False
    arrive(server)
    tick(client)
    assert server['sent'] == [] and listed(client)[0]['error'] == mail_away.READING_OFF


def test_without_the_send_right_it_waits_and_answers_once_it_is_back(client, server):
    account = connect(client)
    set_up(client, account)
    assert client.delete(f'/api/myai/mail/accounts/{account}/send-access').json() == {'send_enabled': False}
    arrive(server)
    tick(client)
    assert server['sent'] == []
    error = listed(client)[0]['error']
    assert error.startswith('Wartet:') and 'Was darf MyAI?' in error
    with client.sessions() as db:
        assert db.query(PendingExternalAction).filter_by(domain='managed_mail_away_sender').count() == 0
    client.post(f'/api/myai/mail/accounts/{account}/send-access')
    # Allowed again with the same address: the approval still fits, the waiting mail is answered.
    with client.sessions() as db:
        row = db.query(PendingExternalAction).filter_by(domain=mail_away.AWAY).one()
        settings = json.loads(row.payload)
        settings.pop('retry_at')
        row.payload = json.dumps(settings)
        db.commit()
    tick(client)
    assert len(server['sent']) == 1


@pytest.mark.parametrize('broken', ['connection', 'cancelled'])
def test_an_interrupted_answer_is_never_sent_twice(client, server, broken):
    """Through the real send ledger: the SMTP server took the mail, then the line broke (or MyAI was stopped)."""
    account = connect(client)
    set_up(client, account)
    arrive(server)

    def sendmail(self, sender, recipients, data):
        self.server['sent'].append((sender, list(recipients), data))
        if broken == 'connection':
            raise smtplib.SMTPServerDisconnected('connection lost')
        raise asyncio.CancelledError()

    working = imap_fixture.FakeSmtp.sendmail
    imap_fixture.FakeSmtp.sendmail = sendmail
    try:
        if broken == 'connection':
            tick(client)
        else:
            with pytest.raises(asyncio.CancelledError):
                tick(client)
    finally:
        imap_fixture.FakeSmtp.sendmail = working
    with client.sessions() as db:
        [claim] = db.query(PendingExternalAction).filter_by(domain='managed_mail_away_sender').all()
        [ledger] = db.query(PendingExternalAction).filter_by(domain='managed_mail_send').all()
        assert claim.status == 'unknown' and ledger.status == 'unknown'
    # It may have left: the same sender (any spelling) never gets it again.
    arrive(server, sender='anna+2@example.org', subject='Nochmal')
    tick(client)
    tick(client)
    assert len(server['sent']) == 1


def test_disconnecting_the_mailbox_removes_its_abwesenheit(client, server):
    account = connect(client)
    set_up(client, account)
    arrive(server)
    tick(client)
    assert client.delete(f'/api/myai/mail/accounts/{account}').status_code == 200
    with client.sessions() as db:
        assert (
            db.query(PendingExternalAction)
            .filter(
                PendingExternalAction.domain.in_(
                    ('managed_mail_away', 'managed_mail_away_item', 'managed_mail_away_sender')
                )
            )
            .count()
            == 0
        )


# ---- Where it lives ----------------------------------------------------------------------------------------------


def test_the_approval_stays_on_this_device():
    """Neither a backup nor the device sync carries the table, so the approval never sends on another device."""
    from myai import backup_archive

    assert PendingExternalAction.__tablename__ not in backup_archive._COLLECTIONS
    for path in (ROOT / 'myai' / 'app').glob('device_*.py'):
        assert 'managed_mail_away' not in path.read_text(encoding='utf-8'), path.name


def test_the_send_ledger_accepts_an_automatic_mark_only_on_an_answer(client):
    account = connect(client)
    base = {'account_id': account, 'to': ['anna@example.org'], 'cc': [], 'bcc': [], 'subject': 'Abwesend', 'body': 'x'}
    with pytest.raises(mail_send_approval.ApprovalError):
        mail_send_approval._validate({**base, 'auto': True})
    reply = {'provider': 'imap', 'message_id': '1-7-494e424f58', 'in_reply_to': '<a@b.c>', 'references': ['<a@b.c>']}
    with pytest.raises(mail_send_approval.ApprovalError):
        mail_send_approval._validate({**base, 'reply': reply, 'auto': 'yes'})
    assert mail_send_approval._validate({**base, 'reply': reply, 'auto': True})['auto'] is True
    assert mail_send.AWAY_SUBJECT == 'Abwesend'


# ---- The same mailbox connected anew: Google's sign-in, then an app password ------------------------------------

OLD = 'mail-' + 'a' * 64


@pytest.fixture
def signatures(monkeypatch):
    kept = {}
    monkeypatch.setattr(
        mail_signature, 'get', lambda owner, account: ('x', kept[account]) if kept.get(account) else ('', '')
    )
    monkeypatch.setattr(mail_signature, 'put', lambda owner, account, html: kept.update({account: html}))
    return kept


def old_sign_in(client, sender=ADDRESS):
    with client.sessions() as db:
        for id_, name in ((OLD, ADDRESS.upper()), (mail_accounts._grant_id(OLD, 'send'), 'MyAI Mailversand')):
            db.add(
                EmailAccount(
                    id=id_, owner='alice', name=name, enabled=True, oauth_provider='google', from_address=sender
                )
            )
        db.commit()


def reconnect(client, **values):
    body = {'address': ADDRESS, 'password': PASSWORD, 'send': True, **values}
    response = client.post('/api/myai/mail/imap/connect', json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_abwesenheit_goes_on_in_the_mailbox_connected_anew_and_answers_nobody_twice(client, server, signatures):
    old_sign_in(client)
    signatures[OLD] = '<p>Jonas</p>'
    away = set_up(client, OLD)
    with client.sessions() as db:
        key = hashlib.sha256(json.dumps(['away-sender', away['id'], 'anna@example.org']).encode()).hexdigest()
        for id_, domain, status in ((key, mail_away._SENDER, 'sent'), ('alt', mail_away._ITEM, 'queued')):
            db.add(
                PendingExternalAction(
                    id=id_, owner='alice', session_id=OLD, domain=domain, action=away['id'], status=status, payload='{}'
                )
            )
        db.commit()
    arrive(server, 'Cora <cora@example.org>', minutes=-30)  # before: no belated answer
    new = reconnect(client)
    assert new['moved'] == {'rules': 0, 'away': 'moved'} and signatures[new['id']] == '<p>Jonas</p>'
    arrive(server, 'Anna <anna@example.org>')
    arrive(server, 'Bert <bert@example.org>')
    tick(client)
    tick(client, 80)
    assert [mail['To'] for mail in sent(server)] == ['bert@example.org']
    [item] = listed(client)
    assert item['account_id'] == new['id'] and item['enabled'] and item['sent'] == 2 and not item['error']
    # The old account goes without taking it along.
    with client.sessions() as db:
        mail_away.forget_account(db, 'alice', OLD)
        db.commit()
    assert len(listed(client)) == 1


def test_abwesenheit_asks_again_when_something_approved_differs(client, server, signatures):
    old_sign_in(client)
    set_up(client, OLD)
    signatures[OLD] = '<p>Nachträglich geändert</p>'
    new = reconnect(client)
    assert new['moved']['away'] == 'confirm'
    arrive(server)
    tick(client)
    [item] = listed(client)
    assert not sent(server) and not item['enabled'] and item['error'] == mail_away.NOT_APPROVED
    refused = client.patch(f"/api/myai/mail/away/{item['id']}", json={'enabled': True})
    assert refused.status_code == 409
    # Confirmed again for the new mailbox, it runs.
    body = {key: item[key] for key in ('account_id', 'start', 'end', 'text', 'id')}
    checked = client.post('/api/myai/mail/away/check', json=body).json()
    saved = client.put(f"/api/myai/mail/away/{item['id']}", json={**body, 'approval': checked['approval']})
    assert saved.status_code == 200 and saved.json()['enabled'], saved.text


def test_abwesenheit_of_another_address_or_without_the_send_right_stays(client, server, signatures):
    old_sign_in(client)
    set_up(client, OLD)
    assert reconnect(client, send=False)['moved']['away'] == 'stays'
    [item] = listed(client)
    assert item['account_id'] == OLD
    with client.sessions() as db:
        db.get(EmailAccount, OLD).name = 'andere@example.org'
        db.commit()
    assert reconnect(client)['moved']['away'] is None
