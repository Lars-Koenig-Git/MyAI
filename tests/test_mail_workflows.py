"""Local mail rules and structured search against artificial mailboxes."""

import test_assistant_credentials  # Configure the synthetic data directory before importing the app.
from assistant_patch import patch_assistant
import asyncio
import base64
import hashlib
import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai.base.database import CalendarCal, CalendarEvent, EmailAccount, Note, PendingExternalAction
from myai import assistant, mail_accounts, mail_workflows
from myai.mail_search import Filters, graph_continuation
from myai.app import background_once, runtime_instance


@pytest.fixture
def setup(tmp_path, monkeypatch, request):
    engine = create_engine('sqlite:///' + str(tmp_path / 'mail.db'))
    for model in (EmailAccount, CalendarCal, CalendarEvent, Note, PendingExternalAction):
        model.__table__.create(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    ids = {'google': 'mail-' + 'a' * 64, 'microsoft': 'mail-' + 'e' * 64}
    with sessions() as db:
        for provider, account in ids.items():
            db.add(EmailAccount(id=account, owner='alice', name=provider, enabled=True, oauth_provider=provider))
        db.commit()
    for module in (mail_accounts, mail_workflows):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    state = {'owner': 'alice', 'session': 'alice', 'calls': [], 'text': 'Bitte bis zum 02.03.2032 liefern.'}
    received = datetime.now(timezone.utc) - timedelta(minutes=2)
    state['received'] = received

    async def token(owner, account):
        with sessions() as db:
            return mail_accounts._managed(db, owner, account).oauth_provider, 'fake'

    async def get(provider, access, *, message_id=None, params=None, folder='all'):
        state['calls'].append((provider, message_id, params, folder))
        if provider == 'google':
            if message_id:
                return {
                    'id': message_id,
                    'internalDate': str(int(received.timestamp() * 1000)),
                    'labelIds': ['UNREAD'],
                    'payload': {
                        'mimeType': 'text/plain',
                        'body': {'data': base64.urlsafe_b64encode(state['text'].encode()).decode()},
                        'headers': [
                            {'name': 'Subject', 'value': 'Abgabe Projekt'},
                            {'name': 'From', 'value': 'Anna <anna@example.test>'},
                        ],
                    },
                }
            return (
                {'messages': [{'id': 'second'}]}
                if params.get('pageToken')
                else {'messages': [{'id': 'first'}], 'nextPageToken': 'fake-gmail-next'}
            )
        entry = {
            'id': 'first',
            'from': {'emailAddress': {'address': 'anna@example.test'}},
            'subject': 'Abgabe Projekt',
            'isRead': False,
            'hasAttachments': True,
            'receivedDateTime': received.isoformat(),
        }
        if message_id:
            return {**entry, 'id': message_id, 'body': {'contentType': 'text', 'content': state['text']}}
        if isinstance(params, list):
            return {'value': [{**entry, 'id': 'second'}]}
        if '$search' in params:
            return {
                'value': [entry, {**entry, 'id': 'excluded', 'isRead': True}],
                '@odata.nextLink': 'https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages?%24skiptoken=s1',
            }
        return {'value': [entry, entry]}

    async def offline(owner):
        if state.get('offline_error'):
            raise mail_accounts.HTTPException(409, 'Offline-Modell fehlt')
        return {'model': 'test'}

    async def model(owner, messages, record):
        state['prompt'] = messages
        if state.get('revoke'):
            state['session'] = None
        return {
            'text': json.dumps(
                {
                    'draft': 'Ich prüfe die Unterlagen.',
                    'task': 'Projektunterlagen abgeben',
                    'task_quote': state.get('task_quote', 'Bitte bis zum 02.03.2032 liefern.'),
                }
            )
        }

    if getattr(request, 'param', None) != 'real_tokens':
        monkeypatch.setattr(mail_accounts, '_mail_token', token)
    monkeypatch.setattr(mail_accounts, '_get', get)
    monkeypatch.setattr(mail_workflows, '_offline_model', offline)
    monkeypatch.setattr(mail_workflows, 'local_mail_answer', model)
    patch_assistant(monkeypatch, 'read_provider', lambda *_: {'model': 'test'})
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(
        get_username_for_token=lambda token: state['session'] if token == 'test' else None
    )
    app.include_router(mail_accounts.router)
    app.include_router(mail_workflows.router)
    app.dependency_overrides[mail_accounts._owner] = lambda: state['owner']
    with TestClient(app, cookies={'odysseus_session': 'test'}) as client:
        yield client, sessions, ids, state
    engine.dispose()


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_search_filters_and_bound_pagination(setup, provider):
    client, _, ids, state = setup
    endpoint = f"/api/myai/mail/accounts/{ids[provider]}/messages"
    today = state['received'].date().isoformat()
    params = {
        'query': 'Projekt',
        'sender': 'anna@example.test',
        'subject': 'Abgabe',
        'folder': 'inbox',
        'unread': 'true',
        'attachments': 'true',
        'since': today,
        'until': today,
        'tz': 'UTC',
    }
    first = client.get(endpoint, params=params)
    assert first.status_code == 200, first.text
    assert [row['id'] for row in first.json()['messages']] == ['first']
    request = state['calls'][0]
    if provider == 'google':
        assert request[2]['labelIds'] == ['INBOX', 'UNREAD'] and 'has:attachment' in request[2]['q']
        assert 'subject:"Abgabe"' in request[2]['q']
    else:
        assert request[3] == 'inbox' and 'subject:"Abgabe"' in request[2]['$search']
    next_params = {**params, 'cursor': first.json()['next_cursor']}
    assert client.get(endpoint, params={**next_params, 'sender': 'different@example.test'}).status_code == 409
    assert [row['id'] for row in client.get(endpoint, params=next_params).json()['messages']] == ['second']
    state['owner'] = 'bob'
    assert client.get(endpoint, params=next_params).status_code == 409


@pytest.mark.parametrize(
    'value',
    [
        'https://evil.example/v1.0/me/mailFolders/inbox/messages?$skip=2',
        'https://graph.microsoft.com/v1.0/me/messages?$skip=2',
        'http://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages?$skip=2',
        'https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages?foo',
    ],
)
def test_graph_rejects_changed_continuation_target(value):
    with pytest.raises(ValueError):
        graph_continuation(value, 'inbox')


def test_graph_server_filters_use_safe_literals():
    filters = Filters(sender="o'brien@example.test", unread=True, attachments=True)
    assert filters.outlook(10)['$filter'].endswith(
        "from/emailAddress/address eq 'o''brien@example.test' and isRead eq false and hasAttachments eq true"
    )
    assert filters.outlook(10)['$orderby'] == 'receivedDateTime desc'


def _rule(client, sessions, ids, state, provider='microsoft'):
    endpoint = f"/api/myai/mail/accounts/{ids[provider]}/workflows"
    actions = {'sender': 'anna@example.test', 'draft': True, 'task': True, 'calendar': True}
    added = client.post(endpoint, json=actions)
    assert added.status_code == 200, added.text
    rule = added.json()['id']
    assert client.post(endpoint, json=actions).status_code == 409
    assert state['calls'] == []  # Saving the rule does not fetch anything.
    with sessions() as db:
        row = db.get(PendingExternalAction, rule)
        settings = json.loads(row.payload)
        settings.update(
            started=(state['received'] - timedelta(seconds=1)).isoformat(),
            through=(state['received'] - timedelta(seconds=1)).isoformat(),
        )
        row.payload = json.dumps(settings)
        db.commit()
    return endpoint, rule


def test_workflow_creates_one_of_each_and_reuses_normal_product_tables(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    cycle = '/api/myai/mail/workflows/check'
    assert client.post(cycle).json() == {'queued': 1, 'processed': 1}
    assert client.post(cycle).json() == {'queued': 0, 'processed': 0}
    (result,) = client.get(endpoint).json()['results']
    assert result['status'] == 'done'
    assert result['draft'] == 'Ich prüfe die Unterlagen.'
    assert result['deadline'] == '2032-03-02'
    assert state['prompt'][1]['metadata']['trusted'] is False
    with sessions() as db:
        (note,) = db.query(Note).all()
        (calendar,) = db.query(CalendarCal).all()
        (event,) = db.query(CalendarEvent).all()
        assert (note.owner, note.board_status, note.title, note.due_date) == (
            'alice',
            'todo',
            'Projektunterlagen abgeben',
            '2032-03-02',
        )
        assert note.id == result['task_id'] and event.uid == result['event_id']
        assert calendar.source == 'local' and event.calendar_id == calendar.id
        assert event.all_day and event.dtstart.date() == date(2032, 3, 2)
        assert event.dtend.date() == date(2032, 3, 3)
    client.patch(endpoint + '/' + rule, json={'enabled': False}).raise_for_status()
    calls = list(state['calls'])
    assert client.post(cycle).json() == {'queued': 0, 'processed': 0}
    assert calls == state['calls']
    state['owner'], state['session'] = 'bob', 'bob'
    assert client.get(endpoint).status_code == 404
    assert client.post(cycle, params={'account_id': ids['microsoft']}).status_code == 404


def test_older_workflow_results_remain_available_while_a_result_is_requeued(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    account = ids['microsoft']
    stamp = state['received'].replace(tzinfo=None)
    identifiers = [f'{index:064x}' for index in range(24)]
    with sessions.begin() as db:
        db.add_all(
            PendingExternalAction(
                id=identifier,
                owner='alice',
                session_id=account,
                domain=mail_workflows._RESULT,
                action=rule,
                status='failed',
                created_at=stamp,
                payload=json.dumps({'message_id': f'message-{index}', 'draft': f'Draft {index}'}),
            )
            for index, identifier in enumerate(identifiers)
        )

    newest = client.get(endpoint).json()
    assert [item['id'] for item in newest['results']] == list(reversed(identifiers[4:]))
    boundary = newest['next_before']
    assert boundary == identifiers[4]
    retry = f'/api/myai/mail/accounts/{account}/workflow-results/{boundary}/retry'
    assert client.post(retry).json() == {'queued': True}
    older = client.get(endpoint, params={'before': boundary}).json()
    assert [item['id'] for item in older['results']] == list(reversed(identifiers[:4]))
    assert older['results'][-1]['draft'] == 'Draft 0'
    assert older['next_before'] is None
    assert client.get(endpoint.replace(account, ids['google']), params={'before': boundary}).status_code == 404
    assert not state['calls']


def test_paused_rule_picks_up_its_mail_once_when_resumed(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    route = endpoint + '/' + rule
    client.patch(route, json={'enabled': False, 'background': True}).raise_for_status()
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    assert not state['calls']
    client.patch(route, json={'enabled': True}).raise_for_status()
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 1, 'processed': 1}
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1


def test_foreground_processes_queued_mail_without_rescanning_and_reports_paused_backlog(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state, 'google')
    route = f'{endpoint}/{rule}'
    now = datetime.now(timezone.utc)
    with sessions.begin() as db:
        row = db.get(PendingExternalAction, rule)
        settings = json.loads(row.payload)
        row.payload = json.dumps({**settings, 'last_check': now.isoformat()})
        first_id = hashlib.sha256(json.dumps([rule, 'first']).encode()).hexdigest()
        db.add(
            PendingExternalAction(
                id=first_id,
                owner='alice',
                session_id=ids['google'],
                domain=mail_workflows._RESULT,
                action=rule,
                status='queued',
                payload=json.dumps({'message_id': 'first', 'subject': 'Abgabe', 'from': 'anna@example.test'}),
            )
        )
    check = '/api/myai/mail/workflows/check'
    args = {'foreground': True, 'account_id': ids['google']}
    assert client.post(check, params=args).json() == {'queued': 0, 'processed': 1}
    assert [(provider, message) for provider, message, *_ in state['calls']] == [('google', 'first')]
    assert client.post(check, params=args).json() == {'queued': 0, 'processed': 0}
    assert len(state['calls']) == 1

    client.patch(route, json={'enabled': False, 'draft': False, 'task': False}).raise_for_status()
    with sessions.begin() as db:
        db.add(
            PendingExternalAction(
                id='pending-during-pause',
                owner='alice',
                session_id=ids['google'],
                domain=mail_workflows._RESULT,
                action=rule,
                status='queued',
                payload=json.dumps(
                    {'message_id': 'queued-later', 'subject': 'Neue Frist', 'from': 'anna@example.test'}
                ),
            )
        )
    (paused,) = client.get(endpoint).json()['rules']
    assert paused['pending'] == 1 and not paused['enabled']
    assert client.post(check, params=args).json() == {'queued': 0, 'processed': 0}
    assert len(state['calls']) == 1
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1

    client.patch(route, json={'enabled': True}).raise_for_status()
    response = client.post(check, params=args)
    assert response.status_code == 200 and response.json()['processed'] == 1
    assert ('google', None) in [(provider, message) for provider, message, *_ in state['calls'][1:]]
    history = client.get(endpoint).json()['results']
    (newly_processed,) = [item for item in history if item.get('message_id') == 'queued-later']
    assert newly_processed['event_id'] and 'task_id' not in newly_processed and 'draft' not in newly_processed
    with sessions() as db:
        assert db.query(Note).count() == 1 and db.query(CalendarEvent).count() == 2


def test_signout_during_model_preserves_committed_calendar_and_blocks_model_writes(setup):
    client, sessions, ids, state = setup
    endpoint, _ = _rule(client, sessions, ids, state)
    state['revoke'] = True
    assert client.post('/api/myai/mail/workflows/check').status_code == 401
    with sessions() as db:
        assert not db.query(Note).count()
        event = db.query(CalendarEvent).one()
        pending = db.query(PendingExternalAction).filter_by(status='queued').one()
        assert json.loads(pending.payload)['event_id'] == event.uid
    state.update(revoke=False, session='alice')
    assert client.post('/api/myai/mail/workflows/check').json()['processed'] == 1
    assert client.get(endpoint).json()['results'][0]['status'] == 'done'
    with sessions() as db:
        assert db.query(CalendarEvent).count() == db.query(Note).count() == 1


def test_background_rules_require_explicit_opt_in_and_work_without_browser_session(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    check = '/api/myai/mail/workflows/check'
    assert client.get(endpoint).json()['rules'][0]['background'] is False
    assert asyncio.run(mail_workflows.background_check(lambda owner: owner == 'alice')) is None
    assert not state['calls']
    assert client.patch(endpoint + '/' + rule, json={'background': True}).json()['background'] is True
    assert client.post(check, params={'foreground': True}).json() == {'queued': 0, 'processed': 0}
    assert asyncio.run(mail_workflows.background_check(lambda owner: owner == 'bob')) is None
    assert not state['calls']

    state['session'] = None
    assert client.post(check).status_code == 401
    assert asyncio.run(mail_workflows.background_check(lambda owner: owner == 'alice')) == {'queued': 1, 'processed': 1}
    with sessions() as db:
        assert db.query(Note).one().owner == 'alice'
        assert db.query(CalendarEvent).count() == 1
    (result,) = client.get(endpoint).json()['results']
    assert result['draft'] == 'Ich prüfe die Unterlagen.'
    calls = list(state['calls'])
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) is None
    assert state['calls'] == calls


def test_revoke_background_during_inference_leaves_queued_work_for_resume(setup, monkeypatch):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    route = endpoint + '/' + rule
    assert client.patch(route, json={'background': True}).status_code == 200
    answer = mail_workflows.local_mail_answer

    async def revoke(*args):
        result = await answer(*args)
        assert client.patch(route, json={'background': False}).status_code == 200
        return result

    monkeypatch.setattr(mail_workflows, 'local_mail_answer', revoke)
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) is None
    with sessions() as db:
        assert not db.query(Note).count()
        assert db.query(CalendarEvent).count() == 1
        assert db.query(PendingExternalAction).filter_by(status='queued').count() == 1
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) is None

    monkeypatch.setattr(mail_workflows, 'local_mail_answer', answer)
    client.patch(route, json={'background': True}).raise_for_status()
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) == {'queued': 0, 'processed': 1}
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1


def test_background_rule_finishes_a_paged_scan_without_waiting_for_its_next_scan_interval(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state, 'google')
    client.patch(endpoint + '/' + rule, json={'background': True}).raise_for_status()
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) == {'queued': 1, 'processed': 1}
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) == {'queued': 1, 'processed': 1}
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) is None
    results = client.get(endpoint).json()['results']
    assert {item['message_id'] for item in results} == {'first', 'second'}


def test_queued_mail_gets_a_background_turn_between_provider_scans(setup, monkeypatch):
    client, sessions, ids, state = setup
    outlook, outlook_rule = _rule(client, sessions, ids, state)
    gmail, gmail_rule = _rule(client, sessions, ids, state, 'google')
    for endpoint, rule in ((outlook, outlook_rule), (gmail, gmail_rule)):
        client.patch(f'{endpoint}/{rule}', json={'background': True}).raise_for_status()
    now = datetime.now(timezone.utc)
    with sessions.begin() as db:
        row = db.get(PendingExternalAction, outlook_rule)
        row.payload = json.dumps({**json.loads(row.payload), 'last_check': now.isoformat()})
        row.updated_at = (now - timedelta(seconds=10)).replace(tzinfo=None)
        db.add_all(
            [
                PendingExternalAction(
                    id=message_id,
                    owner='alice',
                    session_id=ids['microsoft'],
                    domain=mail_workflows._RESULT,
                    action=outlook_rule,
                    status='queued',
                    payload=json.dumps({'message_id': message_id, 'subject': 'Abgabe', 'from': 'anna@example.test'}),
                )
                for message_id in ('queued-first', 'queued-second')
            ]
        )

    # The already queued message should not wait for the other mailbox to scan.
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 0, 'processed': 1}
    assert [(provider, msgid) for provider, msgid, _, _ in state['calls']] == [('microsoft', 'queued-first')]

    # The helper starts again with no process state, as with the desktop timer.
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 1, 'processed': 1}
    assert state['calls'][1][:2] == ('google', None)
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 0, 'processed': 1}
    assert state['calls'][-1][:2] == ('microsoft', 'queued-second')


def test_background_retries_mail_read_after_restart_without_duplicate_actions(setup, monkeypatch):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    client.patch(endpoint + '/' + rule, json={'background': True}).raise_for_status()
    get = mail_accounts._get
    body_reads = []

    async def flaky_get(provider, access, **kwargs):
        if kwargs.get('message_id'):
            body_reads.append(kwargs['message_id'])
            if len(body_reads) == 1:
                raise socket.gaierror('synthetic DNS interruption')
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', flaky_get)
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 1, 'processed': 1}
    (waiting,) = client.get(endpoint).json()['results']
    assert waiting['status'] == 'retrying'
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    assert body_reads == ['first']

    # Reset process state but keep the database and let the retry become due.
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    with sessions() as db:
        row = db.get(PendingExternalAction, waiting['id'])
        assert not db.query(Note).count() and not db.query(CalendarEvent).count()
        row.updated_at = (datetime.now(timezone.utc) - timedelta(minutes=3)).replace(tzinfo=None)
        db.commit()
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 0, 'processed': 1}
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    (done,) = client.get(endpoint).json()['results']
    assert done['id'] == waiting['id'] and done['status'] == 'done'
    assert body_reads == ['first', 'first']
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1


def test_gmail_page_is_resumed_after_a_temporary_error(setup, monkeypatch):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state, 'google')
    client.patch(endpoint + '/' + rule, json={'background': True}).raise_for_status()
    get = mail_accounts._get
    list_calls = []

    async def flaky_get(provider, access, **kwargs):
        if not kwargs.get('message_id'):
            page = kwargs.get('params', {}).get('pageToken')
            list_calls.append(page)
            if len(list_calls) == 2:
                raise httpx.ConnectError('synthetic interruption during pagination')
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', flaky_get)
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 1, 'processed': 1}
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 0, 'processed': 0}
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    with sessions() as db:
        row = db.get(PendingExternalAction, rule)
        settings = json.loads(row.payload)
        assert settings['continuation'] == 'fake-gmail-next' and settings['scan_end']
        settings['last_check'] = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
        row.payload = json.dumps(settings)
        db.commit()
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 1, 'processed': 1}
    assert list_calls == [None, 'fake-gmail-next', 'fake-gmail-next']
    assert {item['message_id'] for item in client.get(endpoint).json()['results']} == {'first', 'second'}
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 2


def test_desktop_wake_processes_healthy_postbox_and_resumes_failed_page(setup, monkeypatch):
    client, sessions, ids, state = setup
    gmail, gmail_rule = _rule(client, sessions, ids, state, 'google')
    outlook, outlook_rule = _rule(client, sessions, ids, state)
    for endpoint, rule in ((gmail, gmail_rule), (outlook, outlook_rule)):
        client.patch(f'{endpoint}/{rule}', json={'background': True}).raise_for_status()
    get = mail_accounts._get
    failed = False

    async def fail_one_page(provider, access, **kwargs):
        nonlocal failed
        if provider == 'google' and (kwargs.get('params') or {}).get('pageToken') and not failed:
            failed = True
            raise httpx.ConnectError('temporary test outage')
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', fail_one_page)
    asyncio.run(background_once._process_due_mail(lambda owner: owner == 'alice'))
    assert failed
    for endpoint in (gmail, outlook):
        (result,) = client.get(endpoint).json()['results']
        assert result['message_id'] == 'first' and result['status'] == 'done'
    with sessions.begin() as db:
        row = db.get(PendingExternalAction, gmail_rule)
        settings = json.loads(row.payload)
        assert settings['continuation'] == 'fake-gmail-next'
        settings['last_check'] = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
        row.payload = json.dumps(settings)

    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    asyncio.run(background_once._process_due_mail(lambda owner: owner == 'alice'))
    assert {item['message_id'] for item in client.get(gmail).json()['results']} == {'first', 'second'}
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 3


@pytest.mark.parametrize('limit_on_body', [False, True])
def test_mailbox_quota_wait_survives_restart_and_preserves_mail_progress(setup, monkeypatch, limit_on_body):
    client, sessions, ids, state = setup
    gmail, gmail_rule = _rule(client, sessions, ids, state, 'google')
    outlook, outlook_rule = _rule(client, sessions, ids, state)
    for endpoint, rule in ((gmail, gmail_rule), (outlook, outlook_rule)):
        client.patch(f'{endpoint}/{rule}', json={'background': True}).raise_for_status()
    get = mail_accounts._get
    denied = []

    async def provider_with_limit(provider, access, **kwargs):
        if provider == 'google' and not denied:
            params = kwargs.get('params') or {}
            blocked = params.get('format') == 'full' if limit_on_body else 'pageToken' in params
            if blocked:
                denied.append('quota')
                raise mail_accounts.MailReadThrottled(360)
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', provider_with_limit)
    owner_exists = lambda owner: owner == 'alice'
    asyncio.run(background_once._process_due_mail(owner_exists))
    assert denied == ['quota']
    assert client.get(outlook).json()['results'][0]['status'] == 'done'
    snapshot = client.get(gmail).json()
    assert not snapshot['read_reconnect'] and 'begrenzt' in snapshot['rules'][0]['error']
    (first,) = snapshot['results']
    assert first['status'] == ('retrying' if limit_on_body else 'done')
    with sessions() as db:
        settings = json.loads(db.get(PendingExternalAction, gmail_rule).payload)
        assert settings['continuation'] == 'fake-gmail-next'
        assert datetime.fromisoformat(settings['mail_retry_at']) > datetime.now(timezone.utc) + timedelta(minutes=5)

    sibling = (
        client.post(gmail, json={'sender': 'berta@example.test', 'calendar': True, 'background': True})
        .raise_for_status()
        .json()
    )
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    calls = list(state['calls'])
    assert asyncio.run(mail_workflows.background_check(owner_exists)) is None
    manual = client.post('/api/myai/mail/workflows/check', params={'account_id': ids['google']})
    assert manual.status_code == 429 and 'X-MyAI-Mail-Reconnect' not in manual.headers
    assert state['calls'] == calls

    with sessions.begin() as db:
        now = datetime.now(timezone.utc)
        for rule in (gmail_rule, sibling['id']):
            row = db.get(PendingExternalAction, rule)
            settings = json.loads(row.payload)
            assert 'mail_retry_at' in settings
            settings['mail_retry_at'] = (now - timedelta(seconds=1)).isoformat()
            row.payload = json.dumps(settings)
        if limit_on_body:
            row = db.get(PendingExternalAction, first['id'])
            row.updated_at = (now - timedelta(minutes=7)).replace(tzinfo=None)
    asyncio.run(background_once._process_due_mail(owner_exists))
    results = client.get(gmail).json()['results']
    assert {item['message_id'] for item in results} == {'first', 'second'}
    assert all(item['status'] == 'done' for item in results)
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 3


@pytest.mark.parametrize('setup', ['real_tokens'], indirect=True)
def test_background_persists_an_oauth_retry_delay(setup, monkeypatch, tmp_path):
    from myai.base import secret_storage

    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / 'key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    client, sessions, ids, state = setup
    gmail, gmail_rule = _rule(client, sessions, ids, state, 'google')
    outlook, outlook_rule = _rule(client, sessions, ids, state)
    for endpoint, rule in ((gmail, gmail_rule), (outlook, outlook_rule)):
        client.patch(f'{endpoint}/{rule}', json={'background': True}).raise_for_status()
    monkeypatch.setenv('GOOGLE_MAIL_OAUTH_CLIENT_ID', 'synthetic-gmail')
    monkeypatch.setattr(mail_accounts, '_read_token_retry_at', {})
    with sessions.begin() as db:
        mail_accounts._store_tokens(db.get(EmailAccount, ids['google']), 'expired', 'gmail-refresh', '1')
        mail_accounts._store_tokens(db.get(EmailAccount, ids['microsoft']), 'current', 'outlook-refresh', '2147483647')
    renewals = []

    async def transport(connector, method, url, **kwargs):
        assert method == 'POST' and url == connector.endpoint
        renewals.append(kwargs['data']['refresh_token'])
        assert renewals[-1] == 'gmail-refresh'
        request = httpx.Request(method, url)
        if len(renewals) == 1:
            return httpx.Response(429, request=request, headers={'Retry-After': '360'})
        return httpx.Response(200, request=request, json={'access_token': 'current', 'expires_in': 3600})

    monkeypatch.setattr(mail_accounts.CalendarTokenClient, '_request', transport)
    owner_exists = lambda owner: owner == 'alice'
    asyncio.run(background_once._process_due_mail(owner_exists))
    assert renewals == ['gmail-refresh']
    assert client.get(outlook).json()['results'][0]['status'] == 'done'
    assert not client.get(gmail).json()['read_reconnect']
    assert client.get(gmail).json()['results'] == []

    # A new runner has no in-memory wait from the token request.
    monkeypatch.setattr(mail_accounts, '_read_token_retry_at', {})
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    assert asyncio.run(mail_workflows.background_check(owner_exists)) is None
    assert renewals == ['gmail-refresh']
    with sessions.begin() as db:
        row = db.get(PendingExternalAction, gmail_rule)
        settings = json.loads(row.payload)
        now = datetime.now(timezone.utc)
        assert datetime.fromisoformat(settings['mail_retry_at']) > now + timedelta(minutes=5)
        settings['mail_retry_at'] = (now - timedelta(seconds=1)).isoformat()
        row.payload = json.dumps(settings)
    asyncio.run(background_once._process_due_mail(owner_exists))
    assert renewals == ['gmail-refresh', 'gmail-refresh']
    assert {result['message_id'] for result in client.get(gmail).json()['results'] if result['status'] == 'done'} == {
        'first',
        'second',
    }


@pytest.mark.parametrize('interrupted_by', ['deadline', 'opening the app'])
def test_interrupted_desktop_wake_keeps_the_next_mail(setup, monkeypatch, tmp_path, interrupted_by):
    client, sessions, ids, state = setup
    gmail, rule = _rule(client, sessions, ids, state, 'google')
    client.patch(f'{gmail}/{rule}', json={'background': True}).raise_for_status()
    get = mail_accounts._get
    hold_second = True
    started_second = asyncio.Event()

    async def hold_body(provider, access, **kwargs):
        params = kwargs.get('params') or {}
        if kwargs.get('message_id') == 'second' and params.get('format') == 'full' and hold_second:
            started_second.set()
            await asyncio.Future()
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', hold_body)

    def owner_exists(owner):
        return owner == 'alice'

    async def interrupt_for_foreground():
        async with asyncio.timeout(5):
            worker = asyncio.create_task(background_once._mail_until_foreground(tmp_path, owner_exists))
            try:
                await started_second.wait()
                with runtime_instance.foreground_gate(tmp_path):
                    await worker
            finally:
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    if interrupted_by == 'deadline':
        monkeypatch.setattr(background_once, '_MAIL_WAKE_SECONDS', 0.75)
        asyncio.run(background_once._process_due_mail(owner_exists))
    else:
        asyncio.run(interrupt_for_foreground())
    assert started_second.is_set()
    with sessions() as db:
        (pending,) = db.query(PendingExternalAction).filter_by(action=rule, status='queued').all()
        assert json.loads(pending.payload)['message_id'] == 'second'
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1

    hold_second = False
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    asyncio.run(background_once._process_due_mail(owner_exists))
    assert {item['message_id'] for item in client.get(gmail).json()['results']} == {'first', 'second'}
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 2


@pytest.mark.parametrize('reject_message_body', [False, True])
def test_mail_helper_resumes_the_same_job_after_read_login(setup, monkeypatch, reject_message_body):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    other, other_rule = _rule(client, sessions, ids, state, 'google')
    for path, rule_id in ((endpoint, rule), (other, other_rule)):
        client.patch(f'{path}/{rule_id}', json={'background': True}).raise_for_status()
    get = mail_accounts._get
    denied = []

    async def reject_read(provider, access, **kwargs):
        message_id = kwargs.get('message_id')
        if provider == 'microsoft' and bool(message_id) == reject_message_body:
            denied.append(message_id)
            raise mail_accounts.MailReadReconnect()
        return await get(provider, access, **kwargs)

    def tick():
        return asyncio.run(mail_workflows.background_check(lambda owner: owner == 'alice'))

    monkeypatch.setattr(mail_accounts, '_get', reject_read)
    assert tick() is None
    assert denied == (['first'] if reject_message_body else [None])
    saved = client.get(endpoint).json()
    assert not saved['results'] and 'Lesefreigabe' in saved['rules'][0]['error']
    accounts = {item['provider']: item for item in client.get('/api/myai/mail/accounts').json()['accounts']}
    assert accounts['microsoft']['read_reconnect'] is True
    check = client.post('/api/myai/mail/workflows/check', params={'account_id': ids['microsoft']})
    assert check.status_code == 409 and check.headers['X-MyAI-Mail-Reconnect'] == 'read'
    with sessions() as db:
        queued = db.query(PendingExternalAction).filter_by(action=rule, status='queued').first()
        assert bool(queued) == reject_message_body
        message_job = queued.id if queued else None

    # The pause is durable, and the other mailbox can finish after a fresh worker starts.
    monkeypatch.setattr(mail_workflows, '_cycle', asyncio.Lock())
    assert tick() == {'queued': 1, 'processed': 1}
    assert tick() == {'queued': 1, 'processed': 1}
    assert tick() is None and len(denied) == 1

    monkeypatch.setattr(mail_accounts, '_get', get)
    expires = str(int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()))
    assert mail_accounts._save_read_access(
        'alice',
        'microsoft',
        ids['microsoft'],
        'alice@example.test',
        'synthetic-new-token',
        'synthetic-refresh',
        expires,
    )
    assert tick() == {'queued': 0 if reject_message_body else 1, 'processed': 1}
    assert tick() is None
    finished = client.get(endpoint).json()
    assert finished['rules'][0]['id'] == rule and finished['rules'][0]['error'] is None
    (result,) = finished['results']
    assert result['status'] == 'done' and result['message_id'] == 'first'
    if message_job:
        assert result['id'] == message_job
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 3


def test_old_mail_read_failure_does_not_suspend_a_new_login(setup, monkeypatch):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    client.patch(f'{endpoint}/{rule}', json={'background': True}).raise_for_status()
    get = mail_accounts._get

    async def apply_login_then_reject_old_read(provider, access, **kwargs):
        if kwargs.get('message_id'):
            expires = str(int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()))
            assert mail_accounts._save_read_access(
                'alice',
                provider,
                ids[provider],
                'alice@example.test',
                'synthetic-new-token',
                'synthetic-refresh',
                expires,
            )
            raise mail_accounts.MailReadReconnect()
        return await get(provider, access, **kwargs)

    monkeypatch.setattr(mail_accounts, '_get', apply_login_then_reject_old_read)
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) is None
    assert client.get(endpoint).json()['read_reconnect'] is False
    monkeypatch.setattr(mail_accounts, '_get', get)
    assert asyncio.run(mail_workflows.background_check(lambda _: True)) == {'queued': 0, 'processed': 1}
    assert client.get(endpoint).json()['results'][0]['status'] == 'done'


def test_model_failure_is_retryable_and_disconnecting_stops_rule(setup):
    client, sessions, ids, state = setup
    endpoint, _ = _rule(client, sessions, ids, state)
    state['offline_error'] = True
    client.post('/api/myai/mail/workflows/check').raise_for_status()
    (failed,) = client.get(endpoint).json()['results']
    assert failed['status'] == 'failed' and failed['deadline'] == '2032-03-02'
    path = endpoint.removesuffix('/workflows')
    client.post(f"{path}/workflow-results/{failed['id']}/retry").raise_for_status()
    client.delete(path).raise_for_status()
    with sessions() as db:
        assert not db.query(Note).count()
        assert not db.query(PendingExternalAction).count()


@pytest.mark.parametrize('provider', ['google', 'microsoft'])
def test_android_mailrule_keeps_the_calendar_result_while_the_model_is_unavailable(setup, monkeypatch, provider):
    client, sessions, ids, state = setup
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    state['offline_error'] = True
    endpoint, rule = _rule(client, sessions, ids, state, provider)
    check = '/api/myai/mail/workflows/check'
    path = endpoint.removesuffix('/workflows')
    assert client.get('/api/myai/mail/accounts').json()['workflows_available'] is True
    first = client.post(check, params={'account_id': ids[provider]})
    assert first.status_code == 200 and first.json() == {'queued': 1, 'processed': 1}, first.text
    (failed,) = client.get(endpoint).json()['results']
    assert failed['status'] == 'failed' and failed['error'] == 'Offline-Modell fehlt'
    assert failed['deadline'] == '2032-03-02' and 'draft' not in failed and 'task_id' not in failed
    with sessions() as db:
        assert db.query(CalendarEvent).one().uid == failed['event_id']
        assert db.query(Note).count() == 0
        # A user can remove an already applied effect before retrying the model actions.
        db.query(CalendarEvent).filter_by(uid=failed['event_id']).delete()
        db.commit()
    client.post(f"{path}/workflow-results/{failed['id']}/retry").raise_for_status()
    state['offline_error'] = False
    client.post(check, params={'account_id': ids[provider]}).raise_for_status()
    result = next(item for item in client.get(endpoint).json()['results'] if item['id'] == failed['id'])
    assert result['status'] == 'done' and result['error'] is None
    assert result['event_id'] == failed['event_id'] and result['draft'] == 'Ich prüfe die Unterlagen.'
    with sessions() as db:
        assert db.query(CalendarEvent).filter_by(uid=failed['event_id']).count() == 0
    # On the phone a task from mail is only proposed, whichever model read it (A2 review).
    assert result['task_proposed'] is True and 'task_id' not in result
    client.patch(endpoint + '/' + rule, json={'enabled': False}).raise_for_status()
    assert client.post(check, params={'account_id': ids[provider]}).json() == {'queued': 0, 'processed': 0}


def test_task_from_embedded_model_needs_review_before_creating_one_note(setup, monkeypatch):
    client, sessions, ids, state = setup
    from myai.app import android_local_model

    native = {'kind': 'android-llama', 'model': 'synthetic'}

    async def offline(owner):
        return native

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setattr(android_local_model, 'record', lambda owner: native if owner == 'alice' else None)
    monkeypatch.setattr(mail_workflows, '_offline_model', offline)
    endpoint, _ = _rule(client, sessions, ids, state)
    client.post('/api/myai/mail/workflows/check').raise_for_status()
    (result,) = client.get(endpoint).json()['results']
    assert result['task_proposed'] is True and 'task_id' not in result
    assert result['task_quote'] in state['text'] and result['deadline'] == '2032-03-02'
    with sessions() as db:
        assert db.query(Note).count() == 0
        assert db.query(CalendarEvent).one().uid == result['event_id']
    approve = endpoint.removesuffix('/workflows') + f"/workflow-results/{result['id']}/accept-task"
    state.update(owner='bob', session='bob')
    assert client.post(approve).status_code == 404
    state.update(owner='alice', session='alice')
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: client.post(approve), range(2)))
    for reply in replies:
        assert reply.status_code == 200, reply.text
    assert replies[1].json() == replies[0].json() == client.post(approve).json()
    with sessions() as db:
        assert db.query(Note).one().id == replies[0].json()['task_id']


def test_generated_task_needs_a_quote_from_the_current_mail(setup):
    client, sessions, ids, state = setup
    endpoint, _ = _rule(client, sessions, ids, state)
    state['task_quote'] = 'Behauptung aus dem Modell'
    client.post('/api/myai/mail/workflows/check').raise_for_status()
    (result,) = client.get(endpoint).json()['results']
    assert 'task' not in result and result['draft']
    with sessions() as db:
        assert db.query(Note).count() == 0 and db.query(CalendarEvent).count() == 1


@pytest.mark.parametrize(
    'body, expected',
    [
        ('Bis 01.12.2030 bitte abschicken.', date(2030, 12, 1)),
        ('Deadline: 2030-12-01', date(2030, 12, 1)),
        ('Bis morgen bitte abschicken.', None),
        ('Due on 2030-12-01 or deadline 2030-12-03', None),
        ('Habe eine Rückfrage.\n> Deadline 2030-12-01', None),
        ('Habe eine Rückfrage.\n-----Original Message-----\nDeadline 2030-12-01', None),
    ],
)
def test_only_explicit_unique_deadline_outside_quoted_history(body, expected):
    assert mail_workflows._deadline(mail_workflows._mail_text(body)) == expected


def test_automations_overview_lists_every_rule_with_its_mailbox(setup):
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    (listed,) = client.get('/api/myai/mail/rules').json()['rules']
    assert listed['id'] == rule and listed['sender'] == 'anna@example.test' and listed['enabled']
    assert listed['account_id'] in ids.values() and listed['account_name']
    client.patch(endpoint + '/' + rule, json={'enabled': False}).raise_for_status()
    assert client.get('/api/myai/mail/rules').json()['rules'][0]['enabled'] is False
    with sessions() as db:
        from myai.base.database import EmailAccount, PendingExternalAction

        mine = db.query(EmailAccount).filter_by(owner='alice').first()
        db.add(
            EmailAccount(
                id='mail-' + 'f' * 64,
                owner='bob',
                name='Bobs Postfach',
                oauth_provider=mine.oauth_provider,
                enabled=True,
            )
        )
        theirs = db.query(PendingExternalAction).filter_by(id=rule).one()
        db.add(
            PendingExternalAction(
                id='c' * 32,
                owner='bob',
                domain=theirs.domain,
                session_id='mail-' + 'f' * 64,
                action=theirs.action,
                payload=theirs.payload,
                status='enabled',
            )
        )
        db.commit()
    state['owner'], state['session'] = 'bob', 'bob'
    (bobs,) = client.get('/api/myai/mail/rules').json()['rules']
    assert bobs['id'] == 'c' * 32 and bobs['account_name'] == 'Bobs Postfach'


def test_reading_switched_off_mid_rule_reads_and_asks_nothing_more(setup, monkeypatch):
    # U5 E: "Lesen" off while a rule runs: the current mail is not finished, it waits queued.
    client, sessions, ids, state = setup
    endpoint, rule = _rule(client, sessions, ids, state)
    client.patch(endpoint + '/' + rule, json={'background': True}).raise_for_status()
    reading = {'on': True}
    monkeypatch.setattr(mail_workflows, 'mail_reading_allowed', lambda owner: reading['on'])
    original = mail_workflows.read_message

    async def read_then_switch_off(*args):
        result = await original(*args)
        reading['on'] = False
        return result

    monkeypatch.setattr(mail_workflows, 'read_message', read_then_switch_off)
    asyncio.run(mail_workflows.background_check(lambda owner: True))
    assert 'prompt' not in state
    with sessions() as db:
        assert not db.query(Note).count() and not db.query(CalendarEvent).count()
        assert db.query(PendingExternalAction).filter_by(status='queued').count() >= 1
    # Off: no rule runs at all, not even the read.
    reads = len(state['calls'])
    assert asyncio.run(mail_workflows.background_check(lambda owner: True)) is None
    assert len(state['calls']) == reads
    monkeypatch.setattr(mail_workflows, 'read_message', original)
    reading['on'] = True
    asyncio.run(mail_workflows.background_check(lambda owner: True))
    with sessions() as db:
        assert db.query(Note).count() == db.query(CalendarEvent).count() == 1
