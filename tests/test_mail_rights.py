"""U5 E: "Was darf MyAI mit deinen Mails?" in one step, on synthetic providers only.

The three ticks set the existing rights: the switch "Mails lesen" for MyAI's
model, and per mailbox the grant rows for sending and for tidying up. Rights
ticked when a mailbox is connected join that one sign-in.
"""

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from test_mail_change import change
from test_mail_imap import client, connect, server  # noqa: F401  shared IMAP fixtures
from test_managed_mail_send import mail_app  # noqa: F401  fake Gmail and Outlook
from myai.base.database import EmailAccount
from myai import context_preferences, mail_accounts, mail_change

SCOPES = {
    'google': {
        'read': 'https://www.googleapis.com/auth/gmail.readonly',
        'send': 'https://www.googleapis.com/auth/gmail.send',
        'modify': 'https://www.googleapis.com/auth/gmail.modify',
    },
    'microsoft': {'read': 'Mail.Read', 'send': 'Mail.Send', 'modify': 'Mail.ReadWrite'},
}


def listed(client, account):
    return next(row for row in client.get('/api/myai/mail/accounts').json()['accounts'] if row['id'] == account)


def sign_in(client, started, code, **checks):
    params = parse_qs(urlsplit(started.json()['authorization_url']).query)
    path = urlsplit(params['redirect_uri'][0]).path
    done = client.get(path, params={'state': params['state'][0], 'code': code}, follow_redirects=False)
    assert done.status_code == 307, done.text
    return params['scope'][0].split(), parse_qs(urlsplit(done.headers['location']).query)


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_connecting_asks_for_the_ticked_rights_in_the_same_sign_in(mail_app, provider):  # noqa: F811
    client, ids, _, wire, state = mail_app
    account = ids[provider]
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))
    names = SCOPES[provider]
    state['scope_override'] = ' '.join(names.values())
    started = client.post(f'/api/myai/mail/oauth/{provider}/start', params=[('also', 'modify'), ('also', 'send')])
    scopes, result = sign_in(client, started, 'combined-key')  # the fake grants what scope_override says
    assert {names['read'], names['send'], names['modify']} <= set(scopes)
    assert result == {
        'myai_workspace': ['mail'],
        'mail_connected': ['1'],
        'mail_send_connected': ['1'],
        'mail_modify_connected': ['1'],
    }
    row = listed(client, account)
    assert row['send_enabled'] and row['modify_enabled'] and not wire
    with mail_accounts.SessionLocal() as db:
        grants = {item.id for item in db.query(EmailAccount).filter(EmailAccount.id.like('mail-%')).all()}
    # Each right keeps its own row and can be taken back alone.
    assert grants >= {account, mail_accounts._grant_id(account, 'send'), mail_accounts._grant_id(account, 'modify')}
    assert client.delete(f'/api/myai/mail/accounts/{account}/modify-access').json() == {'modify_enabled': False}
    row = listed(client, account)
    assert row['send_enabled'] and not row['modify_enabled']
    assert change(client, account, 'archive').status_code == 409


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_a_right_the_provider_left_out_stays_off_and_is_reported(mail_app, provider):  # noqa: F811
    client, ids, _, _, state = mail_app
    account = ids[provider]
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))
    names = SCOPES[provider]
    state['scope_override'] = f"{names['read']} {names['send']}"  # Google lets people untick single rights
    started = client.post(f'/api/myai/mail/oauth/{provider}/start', params=[('also', 'send'), ('also', 'modify')])
    _, result = sign_in(client, started, 'combined-key')
    assert (
        result['mail_connected'] == ['1'] and result['mail_partial'] == ['1'] and 'mail_modify_connected' not in result
    )
    row = listed(client, account)
    assert row['send_enabled'] and not row['modify_enabled']


def test_without_ticks_only_reading_is_asked_and_unknown_rights_are_refused(mail_app):  # noqa: F811
    client, ids, _, _, state = mail_app
    account = ids['google']
    with mail_accounts.SessionLocal.begin() as db:
        db.delete(db.get(EmailAccount, account))
    started = client.post('/api/myai/mail/oauth/google/start')
    scopes, result = sign_in(client, started, 'fake-read-key')
    assert not any('send' in scope or 'modify' in scope for scope in scopes)
    assert result == {'myai_workspace': ['mail'], 'mail_connected': ['1']}
    assert client.post('/api/myai/mail/oauth/google/start', params={'also': 'delete-everything'}).status_code == 422
    assert client.post('/api/myai/mail/oauth/google/start', params={'also': 'read'}).status_code == 422


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_later_change_asks_send_and_tidy_up_in_one_sign_in_without_reading(mail_app, provider):  # noqa: F811
    client, ids, _, _, state = mail_app
    account = ids[provider]
    names = SCOPES[provider]
    state['scope_override'] = f"{names['send']} {names['modify']}"
    started = client.post(f'/api/myai/mail/accounts/{account}/send-access', params={'also': 'modify'})
    scopes, result = sign_in(client, started, 'fake-send-key')
    assert names['read'] not in scopes and {names['send'], names['modify']} <= set(scopes)
    assert result['mail_send_connected'] == ['1'] and result['mail_modify_connected'] == ['1']
    row = listed(client, account)
    assert row['send_enabled'] and row['modify_enabled']
    # The same right twice is no extra right.
    again = client.post(f'/api/myai/mail/accounts/{account}/modify-access', params={'also': 'modify'})
    assert 'send' not in parse_qs(urlsplit(again.json()['authorization_url']).query)['scope'][0]


def test_imap_rights_follow_the_ticks_without_a_sign_in(client, server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mail_change, 'SessionLocal', client.sessions)
    client.app.include_router(mail_change.router)
    account = connect(client, send=False, modify=True).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    [row] = client.get('/api/myai/mail/accounts').json()['accounts']
    assert not row['send_enabled'] and row['modify_enabled']
    assert client.post(base + '/send-access', params={'also': 'modify'}).json() == {
        'send_enabled': True,
        'modify_enabled': True,
    }
    assert client.delete(base + '/modify-access').json() == {'modify_enabled': False}
    assert change(client, account, 'read', 'x').status_code == 409
    [row] = client.get('/api/myai/mail/accounts').json()['accounts']
    assert row['send_enabled'] and not row['modify_enabled']
    # Connecting a known mailbox again (new password) switches nothing back on or off.
    again = connect(client, send=False, modify=True).json()
    assert again['rights_kept'] and again['send_enabled'] and not again['modify_enabled']


def test_reading_switched_off_stops_the_mail_window_model_too(mail_app, monkeypatch):  # noqa: F811
    client, ids, *_ = mail_app
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: {'myai_allow_mail': False})
    account = ids['google']
    for path, body in (
        ('assist', {'message_id': 'm1', 'action': 'summary'}),
        ('chat', {'message_ids': ['m1'], 'question': 'Was steht darin?'}),
    ):
        refused = client.post(f'/api/myai/mail/accounts/{account}/{path}', json=body)
        assert refused.status_code == 409 and 'Was darf MyAI' in refused.json()['detail']


def test_android_asks_for_one_right_per_sign_in(mail_app, monkeypatch):  # noqa: F811
    client, ids, *_ = mail_app
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    account = ids['microsoft']
    both = client.post(f'/api/myai/mail/accounts/{account}/modify-access', params={'also': 'send'})
    assert both.status_code == 409 and 'einzeln' in both.json()['detail']
    with pytest.raises(ValueError):
        mail_accounts._login_url('microsoft', None, 'alice', native=True, also=('send',))


def test_connecting_a_known_mailbox_again_keeps_its_rights(mail_app):  # noqa: F811
    client, ids, _, _, state = mail_app
    account = ids['google']  # already connected, without send or tidy-up
    names = SCOPES['google']
    state['scope_override'] = ' '.join(names.values())
    started = client.post('/api/myai/mail/oauth/google/start', params=[('also', 'send'), ('also', 'modify')])
    _, result = sign_in(client, started, 'combined-key')
    assert result == {'myai_workspace': ['mail'], 'mail_connected': ['1']}
    row = listed(client, account)
    assert not row['send_enabled'] and not row['modify_enabled']


def test_taking_a_right_back_stops_open_sign_ins_that_ask_for_it(mail_app):  # noqa: F811
    client, ids, *_ = mail_app
    account = ids['microsoft']
    client.post(f'/api/myai/mail/accounts/{account}/send-access', params={'also': 'modify'})
    assert ('alice', 'microsoft', 'send') in mail_accounts._logins
    client.delete(f'/api/myai/mail/accounts/{account}/modify-access')
    assert ('alice', 'microsoft', 'send') not in mail_accounts._logins
    client.post(f'/api/myai/mail/accounts/{account}/send-access')
    client.delete(f'/api/myai/mail/accounts/{account}/modify-access')
    assert ('alice', 'microsoft', 'send') in mail_accounts._logins  # asks only for sending: stays


def test_reading_off_stops_every_model_read_path(mail_app, monkeypatch):  # noqa: F811
    from fastapi import HTTPException

    from myai import mail_workflows, schedules

    client, ids, *_ = mail_app
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: {'myai_allow_mail': False})
    assert not mail_accounts.mail_reading_allowed('alice')
    # Chat mail question (mail card) and its endpoint.
    with pytest.raises(HTTPException) as refused:
        mail_accounts.require_mail_reading('alice')
    assert refused.value.status_code == 409 and 'Was darf MyAI' in refused.value.detail
    # Mail rules wait with a clear note; follow-ups wait as well.
    result = asyncio.run(mail_workflows._run_rule('alice', ids['google'], 'r', {}, lambda: None))
    assert result['paused'] == mail_workflows.RULES_PAUSED and 'Pausiert' in result['paused']
    row = SimpleNamespace(id='r', status='enabled', error=None)
    view = mail_workflows._rule_view(row, {'sender': 'a@b.c', 'draft': True, 'task': False, 'calendar': False}, False)
    assert view['error'].startswith('Pausiert: MyAI darf deine Mails nicht lesen')
    assert schedules.FOLLOW_UP_PAUSED.startswith('Pausiert')


def test_disconnecting_clears_the_briefing_and_a_failure_there_does_not_reach_the_person(mail_app, monkeypatch):  # noqa: F811
    client, ids, _, _, _ = mail_app
    forgotten = []
    monkeypatch.setattr('myai.app.briefing_schedule.forget_mail', forgotten.append)
    assert client.delete(f"/api/myai/mail/accounts/{ids['google']}").json() == {'deleted': True}
    assert len(forgotten) == 1

    def broken(owner):
        raise RuntimeError('Datenbank gesperrt')

    monkeypatch.setattr('myai.app.briefing_schedule.forget_mail', broken)
    assert client.delete(f"/api/myai/mail/accounts/{ids['microsoft']}").json() == {'deleted': True}
