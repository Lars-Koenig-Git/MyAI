"""Nachfassen: only the exact sender and a real link to the sent mail count; an inbox-only search is named."""

import asyncio

import pytest

import test_assistant_credentials  # noqa: F401  prepare the synthetic import settings
from myai import mail_followup, mail_imap
from myai.mail_search import Filters
from tools import imap_fixture

BOX = 'mail-' + '1' * 64
ANNA = 'anna@example.org'
SENT = {'account': BOX, 'id': 'sent-1', 'message_id': '<frage@myai>', 'thread': '', 'subject': 'Angebot'}
SPOOFS = (
    'notanna@example.org',
    'evil-anna@example.org',
    'anna@example.org.evil.org',
    '"anna@example.org" <attacker@evil.org>',
    'Anna <attacker@evil.org>, Anna <anna@example.org>',
)


@pytest.fixture
def server(monkeypatch):
    state = imap_fixture.new_state()
    imap_fixture.install(mail_imap, state, monkeypatch.setattr)
    return state


def box():
    return mail_imap.Mailbox(
        imap=mail_imap.server('imap.example-mail.de', 993, 'ssl'),
        smtp=mail_imap.server('smtp.example-mail.de', 587, 'starttls'),
        user=imap_fixture.ADDRESS,
        password=imap_fixture.PASSWORD,
        address=imap_fixture.ADDRESS,
    )


def test_the_imap_search_keeps_only_the_exact_sender(server):
    server['folders']['INBOX'] = [
        {'raw': imap_fixture.mail(number, f'Mail {number}', sender=sender), 'seen': False}
        for number, sender in enumerate((*SPOOFS, 'Anna <ANNA@example.org>'), 1)
    ]
    rows, _ = mail_imap.page(box(), Filters(sender=ANNA, folder='all'), 25)
    assert [row['subject'] for row in rows] == [f'Mail {len(SPOOFS) + 1}']
    # The server did find every look-alike: only the exact check keeps them out.
    assert server['searches']


def test_an_imap_mailbox_without_a_folder_for_all_mail_is_named(server):
    assert mail_imap.covers_all_mail(box()) is False
    server['special']['Alle'] = '\\All'
    server['folders']['Alle'] = []
    assert mail_imap.covers_all_mail(box()) is True


def look(monkeypatch, rows, heads, *, covered=True):
    async def page(owner, account_id, filters, limit, continuation=None):
        return rows, None

    async def head(owner, account_id, message_id):
        empty = {'message_id': '', 'answers': [], 'thread': '', 'subject': '', 'received': ''}
        return {**empty, **heads.get(message_id, {})}

    async def covers(owner, account_id):
        if isinstance(covered, Exception):
            raise covered
        return covered

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    monkeypatch.setattr(mail_followup, '_head', head)
    monkeypatch.setattr(mail_followup, '_covers_all', covers)
    monkeypatch.setattr(mail_followup, 'mailboxes', lambda owner: [(BOX, 'Privat')])
    since = None
    return lambda mail=SENT: asyncio.run(mail_followup.check('alice', ANNA, since, mail))


FORGED = {'answers': ['<frage@myai>'], 'thread': 't1'}


@pytest.mark.parametrize('sender', SPOOFS[:-1])
def test_a_forged_answer_from_someone_else_counts_for_nothing(monkeypatch, sender):
    run = look(monkeypatch, [{'id': 'm1', 'from': sender}], {'m1': FORGED})
    found = run({**SENT, 'thread': 't1'})
    assert (found.answered, found.seen, found.unread) == (False, False, [])
    # Without a sent mail to hold on to a look-alike is no mail from the address either.
    assert run(None).seen is False


def test_the_exact_sender_with_a_real_link_is_the_answer(monkeypatch):
    for head in ({'answers': ['<x@y>', '<frage@myai>']}, {'thread': 't1'}):
        run = look(monkeypatch, [{'id': 'm1', 'from': 'Anna <ANNA@example.org>'}], {'m1': head})
        found = run({**SENT, 'thread': 't1'})
        assert found.answered and found.seen


def test_the_exact_sender_without_a_link_is_only_a_mail_from_her(monkeypatch):
    run = look(monkeypatch, [{'id': 'm1', 'from': ANNA}], {'m1': {'answers': ['<andere@x>'], 'thread': 't2'}})
    found = run({**SENT, 'thread': 't1'})
    assert (found.answered, found.seen, found.unread) == (False, True, [])


def test_the_awaited_mail_itself_is_no_answer(monkeypatch):
    run = look(monkeypatch, [{'id': 'm1', 'from': ANNA}], {'m1': {'message_id': '<frage@myai>', 'thread': 't1'}})
    assert run({**SENT, 'thread': 't1'}).answered is False


@pytest.mark.parametrize('covered', [False, OSError('weg')])
def test_a_search_of_the_inbox_alone_claims_no_missing_answer(monkeypatch, covered):
    run = look(monkeypatch, [], {}, covered=covered)
    found = run()
    assert (found.answered, found.unread) == (False, ['Privat'])
    # An answer found in the inbox is still an answer.
    run = look(monkeypatch, [{'id': 'm1', 'from': ANNA}], {'m1': {'answers': ['<frage@myai>']}}, covered=covered)
    assert run().answered is True
