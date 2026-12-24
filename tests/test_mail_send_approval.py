"""Synthetic preview ledger tests; no provider transport is installed or called."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from myai.base.database import EmailAccount, PendingExternalAction
from myai import mail_send_approval as ledger
from myai.base import secret_storage


@pytest.fixture
def store(monkeypatch, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'mail.db'), connect_args={'check_same_thread': False})
    EmailAccount.__table__.create(engine)
    PendingExternalAction.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(ledger, 'SessionLocal', sessions)
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    account = 'mail-' + 'a' * 64
    with sessions() as db:
        db.add(EmailAccount(id=account, owner='alice', name='Synthetic', enabled=True, oauth_provider='google'))
        db.commit()
    snapshot = {
        'account_id': account,
        'to': ['one@example.test'],
        'cc': [],
        'bcc': ['two@example.test'],
        'subject': 'Synthetischer Betreff',
        'body': 'Synthetischer Mailtext',
    }
    yield sessions, snapshot, engine
    engine.dispose()


def test_preview_is_exact_durable_encrypted_and_owner_bound(store):
    sessions, snapshot, engine = store
    preview = ledger.stage('alice', snapshot)
    snapshot['to'].append('late@example.test')
    assert preview['snapshot']['to'] == ['one@example.test']
    assert ledger.get('alice', preview['id']) == preview
    with pytest.raises(ledger.ApprovalError):
        ledger.get('bob', preview['id'])
    with engine.connect() as db:
        raw = db.execute(text('select payload from pending_external_actions')).scalar_one()
        assert 'Synthetischer Mailtext' not in raw and 'one@example.test' not in raw
    with pytest.raises(HTTPException):
        ledger.stage('bob', snapshot)


def test_digest_claim_exactly_once_and_confirmed_finish(store):
    sessions, snapshot, _ = store
    preview = ledger.stage('alice', snapshot)
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', preview['id'], 'f' * 64)
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('bob', preview['id'], preview['digest'])
    attempt = ledger.begin('alice', preview['id'], preview['digest'])
    assert attempt['snapshot'] == snapshot
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', preview['id'], preview['digest'])
    with pytest.raises(ledger.ApprovalError):
        ledger.finish('alice', preview['id'], 'f' * 64, 'sent')
    assert ledger.finish('alice', preview['id'], attempt['attempt'], 'sent') == 'sent'
    assert ledger.get('alice', preview['id'])['status'] == 'sent'
    with pytest.raises(ledger.ApprovalError):
        ledger.finish('alice', preview['id'], attempt['attempt'], 'sent')


def test_two_concurrent_approvals_cannot_both_claim(store):
    sessions, snapshot, _ = store
    preview = ledger.stage('alice', snapshot)

    def claim():
        try:
            return ledger.begin('alice', preview['id'], preview['digest'])
        except ledger.ApprovalError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: claim(), range(2)))
    assert sum(result is not None for result in results) == 1


@pytest.mark.parametrize('outcome', ['failed', 'unknown'])
def test_failure_and_unknown_remain_distinct_and_never_replay(store, outcome):
    sessions, snapshot, _ = store
    preview = ledger.stage('alice', snapshot)
    attempt = ledger.begin('alice', preview['id'], preview['digest'])
    ledger.finish('alice', preview['id'], attempt['attempt'], outcome)
    assert ledger.get('alice', preview['id'])['status'] == outcome
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', preview['id'], preview['digest'])


def test_restart_recovery_never_replays_or_changes_other_domains(store):
    sessions, snapshot, _ = store
    preview = ledger.stage('alice', snapshot)
    attempt = ledger.begin('alice', preview['id'], preview['digest'])
    with sessions() as db:
        db.add(
            PendingExternalAction(
                id='other', owner='alice', domain='mail_action', action='send', payload='{}', status='executing'
            )
        )
        db.commit()
    assert ledger.recover_interrupted() == 1
    assert ledger.recover_interrupted() == 0
    assert ledger.get('alice', preview['id'])['status'] == 'unknown'
    with pytest.raises(ledger.ApprovalError):
        ledger.finish('alice', preview['id'], attempt['attempt'], 'sent')
    with sessions() as db:
        assert db.get(PendingExternalAction, 'other').status == 'executing'


def test_cancel_account_removal_and_tampered_snapshot(store):
    sessions, snapshot, _ = store
    preview = ledger.stage('alice', snapshot)
    with pytest.raises(ledger.ApprovalError):
        ledger.cancel('bob', preview['id'])
    ledger.cancel('alice', preview['id'])
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', preview['id'], preview['digest'])
    preview = ledger.stage('alice', snapshot)
    with sessions() as db:
        row = db.get(PendingExternalAction, preview['id'])
        payload = json.loads(row.payload)
        payload['snapshot']['body'] = 'Manipuliert'
        row.payload = json.dumps(payload)
        db.commit()
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', preview['id'], preview['digest'])
    preview = ledger.stage('alice', snapshot)
    with sessions() as db:
        db.get(EmailAccount, snapshot['account_id']).enabled = False
        db.commit()
    with pytest.raises(HTTPException):
        ledger.begin('alice', preview['id'], preview['digest'])


@pytest.mark.parametrize(
    'field,value',
    [
        ('to', []),
        ('to', ['a@example.test\nBcc:x']),
        ('subject', 'test\r\nBcc: x'),
        ('body', 'x' * 100001),
        ('cc', ['a@example.test'] * 51),
        ('extra', 'attachment'),
    ],
)
def test_invalid_or_unsupported_snapshot_fails_closed(store, field, value):
    sessions, snapshot, _ = store
    snapshot[field] = value
    with pytest.raises(ledger.ApprovalError):
        ledger.stage('alice', snapshot)
    with sessions() as db:
        assert db.query(PendingExternalAction).count() == 0


def test_html_part_is_held_and_part_of_the_digest(store):
    sessions, snapshot, engine = store
    plain = ledger.stage('alice', snapshot)
    formatted = ledger.stage('alice', {**snapshot, 'html': '<p>Synthetischer <strong>Mailtext</strong></p>'})
    assert formatted['snapshot']['html'] == '<p>Synthetischer <strong>Mailtext</strong></p>'
    # The same text with another HTML part is another mail: another digest, never interchangeable.
    assert formatted['digest'] != plain['digest']
    with pytest.raises(ledger.ApprovalError):
        ledger.begin('alice', formatted['id'], plain['digest'])
    assert (
        ledger.begin('alice', formatted['id'], formatted['digest'])['snapshot']['html'] == formatted['snapshot']['html']
    )
    with engine.connect() as db:
        assert 'Mailtext</strong>' not in ' '.join(
            db.execute(text('select payload from pending_external_actions')).scalars()
        )
    for bad in (None, 1, ['<p>x</p>'], 'x' * (ledger.MAX_HTML + 1)):
        with pytest.raises(ledger.ApprovalError):
            ledger.stage('alice', {**snapshot, 'html': bad})
