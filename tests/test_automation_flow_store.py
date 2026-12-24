"""Phase 8A: where flows are kept, draft and active version, owner scoping and the routes of the flow editor."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import dataclasses
from datetime import datetime, timedelta, timezone
import json
import threading
import time

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import myai.base.database as core_database
from myai import automation_flow, automation_flow_runner, automation_flow_store as store
from myai import automation_pause, schedules, trash, usage_costs
from myai.automation_flow_store import AutomationFlow, AutomationFlowChat, AutomationFlowRun, AutomationFlowSeen
from myai.base.database import ChatMessage, Document, Session

BASE = '/api/myai/assistant/flows'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "flows.sqlite"}')
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        store.init_store(db)
        store.init_store(db)  # a second start finds the table and leaves it
    monkeypatch.setattr(core_database, 'SessionLocal', sessions)
    yield sessions
    engine.dispose()


class Person:
    name = 'alice'
    privileges = {'can_use_documents': True}


class Accounts:
    def __init__(self):
        self.users = {'alice': {}, 'bob': {}}

    def get_privileges(self, owner):
        if owner not in self.users:
            return {'can_use_documents': True}  # like the real store: a missing account shows the default rights
        assert owner == Person.name
        if Person.privileges is None:
            raise RuntimeError('no account')
        return Person.privileges


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(store.router)
    app.state.auth_manager = Accounts()
    app.dependency_overrides[store._owner] = lambda: Person.name
    Person.name, Person.privileges = 'alice', {'can_use_documents': True}
    with TestClient(app) as test_client:
        yield test_client


def as_person(name):
    Person.name = name


def flow(**changes):
    base = {
        'version': 1,
        'name': 'Rechnungen',
        'trigger': {'kind': 'mail', 'filter': {'sender_domain': 'bank.de'}},
        'steps': [
            {'id': 'mails', 'kind': 'source', 'place': 'mail'},
            {'id': 'wichtig', 'kind': 'filter', 'input': 'mails', 'match': {'subject_contains': 'Rechnung'}},
            {'id': 'melden', 'kind': 'output', 'target': 'notice', 'text': '{{steps.wichtig.output.count}} neu'},
        ],
    }
    base.update(changes)
    return base


def follows(automation, name='Folge'):
    return flow(name=name, trigger={'kind': 'automation_finished', 'automation': automation})


def create(client, body=None):
    answer = client.post(BASE, json={'flow': body or flow()})
    assert answer.status_code == 201, answer.text
    return answer.json()


def activated(client, body=None):
    made = create(client, body)
    answer = client.post(f'{BASE}/{made["id"]}/activate')
    assert answer.status_code == 200, answer.text
    return answer.json()


def rows(database):
    with database() as db:
        return [(row.owner, row.id) for row in db.query(AutomationFlow).order_by(AutomationFlow.owner)]


# ---------------------------------------------------------------- Draft and active version


def test_a_new_flow_is_a_checked_draft(client):
    made = create(client, flow(state='active', revision=7))
    assert made['active'] is None and made['revision'] == 1
    assert made['draft']['state'] == 'draft' and made['draft']['revision'] == 1
    assert made['draft']['limits']['max_items'] == 20  # normalised by the check
    assert client.get(f'{BASE}/{made["id"]}').json() == made
    [listed] = client.get(BASE).json()['flows']
    assert listed == {
        'id': made['id'],
        'name': 'Rechnungen',
        'state': 'draft',
        'revision': 1,
        'has_draft': True,
        'trigger_summary': 'neue Mail mit Filter',
        'step_count': 3,
        'updated_at': made['updated_at'],
        'next_run_at': None,
        'last_run': None,
    }


def test_editing_the_draft_never_changes_the_active_version(client):
    on = activated(client)
    assert on['draft'] is None and on['revision'] == 2
    assert on['active']['state'] == 'active' and on['active']['revision'] == 2
    active = copy.deepcopy(on['active'])
    edited = client.put(f'{BASE}/{on["id"]}/draft', json={'flow': flow(name='Neu', state='active')}).json()
    assert edited['active'] == active and edited['revision'] == 2
    assert edited['draft']['name'] == 'Neu' and edited['draft']['state'] == 'draft'
    [listed] = client.get(BASE).json()['flows']
    assert listed['state'] == 'active' and listed['has_draft'] and listed['name'] == 'Neu'
    assert client.get(f'{BASE}/{on["id"]}/diff').json() == {'changes': ['Name: „Rechnungen“ → „Neu“']}
    # A broken draft is refused and the stored one stays.
    broken = client.put(f'{BASE}/{on["id"]}/draft', json={'flow': flow(steps=[])})
    assert broken.status_code == 422 and 'mindestens einen Schritt' in broken.json()['detail']
    assert client.get(f'{BASE}/{on["id"]}').json()['draft']['name'] == 'Neu'
    again = client.post(f'{BASE}/{on["id"]}/activate').json()
    assert again['active']['name'] == 'Neu' and again['revision'] == 3 and again['draft'] is None


def test_discarding_a_draft_keeps_the_active_version(client):
    on = activated(client)
    client.put(f'{BASE}/{on["id"]}/draft', json={'flow': flow(name='Verworfen')})
    kept = client.post(f'{BASE}/{on["id"]}/discard-draft').json()
    assert kept['draft'] is None and kept['active'] == on['active'] and kept['revision'] == 2
    assert client.get(f'{BASE}/{on["id"]}/diff').json() == {'changes': []}
    assert client.post(f'{BASE}/{on["id"]}/activate').status_code == 409  # nothing to switch on
    never = create(client)
    refused = client.post(f'{BASE}/{never["id"]}/discard-draft')
    assert refused.status_code == 409 and 'noch nie eingeschaltet' in refused.json()['detail']


def test_the_diff_of_a_new_flow_says_what_it_would_do(client):
    made = create(client)
    assert client.get(f'{BASE}/{made["id"]}/diff').json() == {
        'changes': ['Neuer Ablauf „Rechnungen“: 3 Schritte, startet neue Mail mit Filter.']
    }


def test_the_list_is_newest_first_and_delete_removes(client, database):
    first, second = create(client, flow(name='Eins')), create(client, flow(name='Zwei'))
    assert [item['name'] for item in client.get(BASE).json()['flows']] == ['Zwei', 'Eins']
    client.put(f'{BASE}/{first["id"]}/draft', json={'flow': flow(name='Eins neu')})
    assert [item['name'] for item in client.get(BASE).json()['flows']] == ['Eins neu', 'Zwei']
    assert client.delete(f'{BASE}/{first["id"]}').json() == {'deleted': True}
    assert client.get(f'{BASE}/{first["id"]}').status_code == 404
    assert rows(database) == [('alice', second['id'])]


# ---------------------------------------------------------------- Owner scoping


def test_another_person_never_reaches_a_flow(client, database):
    on = activated(client)
    client.put(f'{BASE}/{on["id"]}/draft', json={'flow': flow(name='Entwurf')})
    as_person('bob')
    path = f'{BASE}/{on["id"]}'
    answers = [
        client.get(path),
        client.put(f'{path}/draft', json={'flow': flow(name='Bob')}),
        client.post(f'{path}/activate'),
        client.post(f'{path}/discard-draft'),
        client.get(f'{path}/diff'),
        client.post(f'{path}/simulate', json={'sample': None}),
        client.get(f'{path}/export'),
        client.delete(path),
    ]
    assert [answer.status_code for answer in answers] == [404] * len(answers)
    assert {answer.json()['detail'] for answer in answers} == {'Diesen Ablauf gibt es nicht.'}
    assert client.get(BASE).json() == {'flows': []}
    as_person('alice')
    kept = client.get(path).json()
    assert kept['draft']['name'] == 'Entwurf' and kept['active'] == on['active']
    assert rows(database) == [('alice', on['id'])]


def test_forget_owner_removes_only_that_persons_flows(client, database):
    create(client)
    as_person('bob')
    bobs = create(client)
    with database.begin() as db:
        store.forget_owner(db, 'alice')
    assert rows(database) == [('bob', bobs['id'])]


def test_a_person_has_at_most_fifty_flows(client, monkeypatch):
    monkeypatch.setattr(store, 'MAX_FLOWS', 3)
    for _ in range(3):
        create(client)
    over = client.post(BASE, json={'flow': flow()})
    assert over.status_code == 409 and 'schon 3 Abläufe' in over.json()['detail']
    text = client.get(f'{BASE}/{client.get(BASE).json()["flows"][0]["id"]}/export').json()['json']
    assert client.post(f'{BASE}/import', json={'json': text}).status_code == 409
    as_person('bob')  # the cap counts per person
    create(client)


def test_the_cap_is_fifty():
    assert store.MAX_FLOWS == 50


# ---------------------------------------------------------------- Chains


def test_activate_refuses_flows_that_start_each_other_in_a_circle(client):
    first = activated(client)
    second = activated(client, follows(first['id'], 'Zweite'))
    loop = client.put(f'{BASE}/{first["id"]}/draft', json={'flow': follows(second['id'], 'Erste')}).json()
    refused = client.post(f'{BASE}/{loop["id"]}/activate')
    assert refused.status_code == 422 and 'im Kreis' in refused.json()['detail']
    kept = client.get(f'{BASE}/{first["id"]}').json()
    assert kept['active'] == first['active'] and kept['draft']['name'] == 'Erste' and kept['revision'] == 2


def test_activate_refuses_chains_that_are_too_long(client):
    previous = activated(client)
    for number in range(automation_flow.MAX_CHAIN_DEPTH):
        previous = activated(client, follows(previous['id'], f'Stufe {number}'))
    too_long = create(client, follows(previous['id'], 'Zu weit'))
    refused = client.post(f'{BASE}/{too_long["id"]}/activate')
    assert refused.status_code == 422 and 'nacheinander' in refused.json()['detail']


def test_chains_only_count_the_persons_own_active_flows(client):
    as_person('bob')
    bobs = create(client)
    as_person('alice')
    # A draft that follows bob's id never reaches bob's flow, and drafts do not count as links.
    activated(client, follows(bobs['id']))
    draft = create(client)
    activated(client, follows(draft['id']))


# ---------------------------------------------------------------- Export, import, test run and check


def test_export_leaves_out_secrets_and_import_is_always_a_new_draft(client):
    on = activated(client, flow(name='Zugang: password=hunter2'))
    text = client.get(f'{BASE}/{on["id"]}/export').json()['json']
    assert 'hunter2' not in text and '"state": "active"' in text
    imported = client.post(f'{BASE}/import', json={'json': text})
    assert imported.status_code == 201
    made = imported.json()
    assert made['id'] != on['id'] and made['active'] is None and made['revision'] == 1
    assert made['draft']['state'] == 'draft' and made['draft']['revision'] == 1
    assert len(client.get(BASE).json()['flows']) == 2


@pytest.mark.parametrize(
    ('text', 'words'),
    [
        (json.dumps({**flow(), 'password': 'geheim'}), 'Zugangsdaten'),
        (json.dumps({**flow(), 'unbekannt': 1}), 'unbekannt'),
        (json.dumps(flow(name='x' * 70_000)), 'zu groß'),
        ('{"version": 1,', 'kein gültiger Ablauf'),
    ],
)
def test_import_refuses_secrets_unknown_keys_and_oversized_files(client, text, words):
    refused = client.post(f'{BASE}/import', json={'json': text})
    assert refused.status_code == 422 and words in refused.json()['detail']
    assert client.get(BASE).json() == {'flows': []}


def test_import_takes_only_the_json_text(client):
    assert client.post(f'{BASE}/import', json={'json': {'version': 1}}).status_code == 422
    assert client.post(f'{BASE}/import', json={'json': '{}', 'owner': 'bob'}).status_code == 422


def test_simulate_runs_on_sample_data_without_reading_or_writing(client, monkeypatch, database):
    made = create(client)

    def never(*args, **kwargs):
        raise AssertionError('Ein Testlauf liest und schreibt nichts.')

    monkeypatch.setattr('socket.socket.connect', never)
    before = client.get(f'{BASE}/{made["id"]}').json()
    sample = {'steps': {'mails': [{'subject': 'Rechnung März'}, {'subject': 'Hallo'}]}}
    answer = client.post(f'{BASE}/{made["id"]}/simulate', json={'sample': sample}).json()
    assert [entry['id'] for entry in answer['trace']] == ['mails', 'wichtig', 'melden']
    assert answer['trace'][2]['output']['text'] == '1 neu'
    assert answer['summary'] == '3 von 3 Schritten liefen. Nichts gelesen, nichts geschrieben.'
    assert client.get(f'{BASE}/{made["id"]}').json() == before
    empty = client.post(f'{BASE}/{made["id"]}/simulate').json()
    assert empty['trace'][0]['note'] == 'Keine Testdaten angegeben, also leer.'
    bad = client.post(f'{BASE}/{made["id"]}/simulate', json={'sample': {'falsch': 1}})
    assert bad.status_code == 422
    huge = client.post(f'{BASE}/{made["id"]}/simulate', json={'sample': {'trigger': {'x': 'y' * 300_000}}})
    assert huge.status_code == 422 and 'zu groß' in huge.json()['detail']


def test_preview_checks_without_saving_and_never_fails(client):
    good = client.post(f'{BASE}/preview', json={'flow': flow()}).json()
    assert good == {
        'valid': True,
        'errors': [],
        'order': ['mails', 'wichtig', 'melden'],
        'trigger_summary': 'neue Mail mit Filter',
    }
    bad = client.post(f'{BASE}/preview', json={'flow': flow(version=2)}).json()
    assert bad['valid'] is False and bad['errors'] == ['Diese Fassung eines Ablaufs kennt MyAI nicht.']
    for odd in ({}, {'version': 1, 'trigger': [], 'steps': 'x'}, flow(steps=[{'id': 'a', 'kind': 'output'}])):
        answer = client.post(f'{BASE}/preview', json={'flow': odd})
        assert answer.status_code == 200 and answer.json()['valid'] is False
    assert client.get(BASE).json() == {'flows': []}


def test_bodies_are_strict(client):
    assert client.post(BASE, json={'flow': flow(), 'owner': 'bob'}).status_code == 422
    assert client.post(BASE, json={'flow': 'x'}).status_code == 422
    assert client.get(f'{BASE}/{"x" * 40}').status_code == 422


# ---------------------------------------------------------------- „Jetzt ausführen“


@pytest.fixture
def everything(database):
    """The tables a run reads and writes, next to the flows."""
    with database() as db:
        core_database.Base.metadata.create_all(db.connection())
        db.commit()


@pytest.fixture
def notices(monkeypatch):
    told = []
    monkeypatch.setattr('myai.app.desktop_notice.notify_desktop', lambda **kwargs: told.append(kwargs))
    return told


def says(target='chat', text='Hallo {{trigger.name}}', **changes):
    steps = [{'id': 'sagen', 'kind': 'output', 'target': target, 'text': text}]
    return flow(name='Gruß', trigger={'kind': 'manual'}, steps=steps, **changes)


def run(client, made, **body):
    return client.post(f'{BASE}/{made["id"]}/run', json=body)


def kept(database, model):
    with database() as db:
        return db.query(model).all()


def test_run_refuses_unknown_foreign_and_never_active_flows(everything, client, database):
    assert run(client, {'id': 'gibt-es-nicht'}).status_code == 404
    draft = run(client, create(client, says()))
    assert draft.status_code == 409 and draft.json()['detail'] == 'Schalte den Ablauf zuerst ein.'
    made = activated(client, says())
    as_person('bob')
    foreign = run(client, made)
    assert foreign.status_code == 404 and foreign.json()['detail'] == 'Diesen Ablauf gibt es nicht.'
    assert kept(database, ChatMessage) == []


def test_run_uses_the_active_version_and_one_chat(everything, client, database, notices):
    made = activated(client, says())
    client.put(f'{BASE}/{made["id"]}/draft', json={'flow': says(text='Entwurf')})
    answer = run(client, made, trigger_input={'name': 'Ada password=hunter2geheim'})
    assert answer.status_code == 200
    result = answer.json()
    assert set(result) == {'state', 'outcome', 'reason', 'steps', 'new_keys'}
    assert (result['state'], result['outcome']) == ('succeeded', 'result')
    assert 'hunter2geheim' not in answer.text
    assert client.post(f'{BASE}/{made["id"]}/run').status_code == 200  # the body may be left out
    [chat], messages = kept(database, Session), kept(database, ChatMessage)
    assert (chat.name, chat.owner) == ('Gruß', 'alice')
    assert len(messages) == 2 and messages[0].content.startswith('Hallo Ada')
    assert 'hunter2geheim' not in messages[0].content
    assert notices == []


def test_run_starts_a_new_chat_when_the_old_one_is_in_the_trash(everything, client, database):
    made = activated(client, says())
    run(client, made)
    [first] = kept(database, Session)
    with database.begin() as db:
        trash.mark(db, 'alice', trash.CHAT, first.id)
    run(client, made)
    [place] = kept(database, AutomationFlowChat)
    assert place.session_id != first.id and len(kept(database, Session)) == 2
    client.delete(f'{BASE}/{made["id"]}')
    assert kept(database, AutomationFlowChat) == []


@pytest.mark.parametrize('target', ['chat', 'document', 'notice'])
def test_dry_run_writes_nothing(everything, client, database, notices, target):
    made = activated(client, says(target))
    result = run(client, made, dry_run=True, trigger_input={'name': 'Ada'}).json()
    assert result['state'] == 'succeeded'
    assert result['steps'][0]['outputs']['text'] == 'Hallo Ada'
    assert result['steps'][0]['outputs']['written'] is False
    for model in (Session, ChatMessage, Document, AutomationFlowChat):
        assert kept(database, model) == []
    assert notices == []


def test_run_writes_a_document_and_a_notice(everything, client, database, notices):
    assert run(client, activated(client, says('document', 'Text'))).json()['state'] == 'succeeded'
    assert [document.title for document in kept(database, Document)] == ['Gruß']
    assert run(client, activated(client, says('notice', 'Text'))).json()['state'] == 'succeeded'
    assert len(notices) == 1


@pytest.mark.parametrize('privileges', [{'can_use_documents': False}, {'can_use_documents': 1}, {}, 'x', None])
def test_run_writes_no_document_without_a_clear_right(everything, client, database, privileges):
    made = activated(client, says('document', 'Text'))
    Person.privileges = privileges
    result = run(client, made).json()
    assert result['state'] == 'needs_user' and result['reason'] == 'Dein Konto darf keine Dokumente nutzen.'
    assert kept(database, Document) == []


def test_run_without_accounts_writes_no_document(everything, client, database):
    made = activated(client, says('document', 'Text'))
    del client.app.state.auth_manager
    assert run(client, made).json()['state'] == 'needs_user'
    assert kept(database, Document) == []


OUTPUTS = ['chat', 'document', 'notice']


def forget_account(client, made, database):
    del client.app.state.auth_manager.users['alice']


def lose_accounts(client, made, database):
    del client.app.state.auth_manager


def forget_flow(client, made, database):
    assert client.delete(f'{BASE}/{made["id"]}').status_code == 200


def switch_off(client, made, database):
    with database.begin() as db:
        db.get(AutomationFlow, made['id']).active = ''


GONE = [forget_account, lose_accounts, forget_flow, switch_off]


def summarized(target):
    steps = [
        {'id': 'termine', 'kind': 'source', 'place': 'calendar'},
        {'id': 'kurz', 'kind': 'transform', 'input': 'termine', 'action': 'summarize'},
        {'id': 'sagen', 'kind': 'output', 'target': target, 'text': '{{steps.kurz.output.text}}'},
    ]
    return flow(trigger={'kind': 'manual'}, steps=steps)


@pytest.fixture
def summary(monkeypatch):
    """A made-up model; ``during`` holds what happens while it answers."""
    record = {'provider': 'openrouter', 'model': 'm', 'base_url': 'https://openrouter.ai/api/v1', 'key': 'k'}
    monkeypatch.setattr(automation_flow_runner, 'configured_model', lambda owner: record)
    during, asked = [], []

    async def ask_model(record, messages, **_options):
        asked.append(record)
        for happens in during:
            happens()
        return 'Kurz.'

    monkeypatch.setattr('myai.literature_terms.ask_model', ask_model)
    return during, asked


@pytest.mark.parametrize('target', OUTPUTS)
@pytest.mark.parametrize('gone', GONE)
def test_nothing_is_written_once_account_or_flow_is_gone_mid_run(
    everything, client, database, notices, summary, gone, target
):
    during, asked = summary
    made = activated(client, summarized(target))
    during.append(lambda: gone(client, made, database))
    result = run(client, made).json()
    assert len(asked) == 1 and result['steps'][1]['state'] == 'succeeded'
    assert result['state'] == ('needs_user' if target == 'document' else 'failed') and result['outcome'] == 'nothing'
    for model in (Session, ChatMessage, Document):
        assert kept(database, model) == []
    assert notices == []


@pytest.mark.parametrize('gone', GONE)
def test_documents_are_not_read_once_account_or_flow_is_gone_mid_run(everything, client, database, summary, gone):
    during, _asked = summary
    body = summarized('chat')
    documents = {'id': 'docs', 'kind': 'source', 'place': 'documents', 'needs': ['kurz']}
    body['steps'][2:] = [documents, {**body['steps'][2], 'text': '{{steps.docs.output.count}}'}]
    made = activated(client, body)
    during.append(lambda: gone(client, made, database))
    result = run(client, made).json()
    [entry] = [entry for entry in result['steps'] if entry['id'] == 'docs']
    assert entry['state'] == 'needs_user' and entry['error'] == 'Dein Konto darf keine Dokumente nutzen.'


def test_an_account_deleted_while_its_right_is_read_does_not_count(everything, client, database):
    made = activated(client, says('document', 'Text'))
    accounts = client.app.state.auth_manager

    def deleted_meanwhile(owner):
        accounts.users.pop(owner, None)
        return {'can_use_documents': True}

    accounts.get_privileges = deleted_meanwhile
    assert run(client, made).json()['state'] == 'needs_user'
    assert kept(database, Document) == []


def test_a_run_without_word_of_the_account_writes_nothing(everything, client, database):
    made = activated(client, says())
    assert store.run_active_flow('alice', made['id'], documents_allowed=True)['state'] == 'failed'
    assert kept(database, Session) == kept(database, ChatMessage) == []


def test_a_flow_runs_only_once_at_a_time(everything, client, database, summary):
    during, asked = summary
    started, go_on = threading.Event(), threading.Event()
    made, other = activated(client, summarized('chat')), activated(client, says(text='Anderer'))

    def wait():
        started.set()
        assert go_on.wait(10)

    during.append(wait)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(run, client, made)
        try:
            assert started.wait(10)
            second = run(client, made)
            assert second.status_code == 409 and second.json()['detail'] == 'Dieser Ablauf läuft gerade schon.'
            during.clear()
            assert run(client, made, dry_run=True).json()['state'] == 'succeeded'  # a test run writes nothing
            assert run(client, other).json()['state'] == 'succeeded'
        finally:
            go_on.set()
        assert first.result(10).json()['state'] == 'succeeded'
    assert len(asked) == 2  # the first run and the test run
    assert sorted(message.content for message in kept(database, ChatMessage)) == ['Anderer', 'Kurz.']
    assert store._running == set()
    assert run(client, made).json()['state'] == 'succeeded'


def test_a_test_run_does_not_hold_up_a_real_one(everything, client, monkeypatch):
    made, inner = activated(client, says()), []

    def run_flow(owner, flow, *, dry_run, **_options):
        if dry_run:
            inner.append(store.run_active_flow(owner, made['id']))
        return {'dry_run': dry_run}

    monkeypatch.setattr(store, 'run_flow', run_flow)
    assert run(client, made, dry_run=True).json() == {'dry_run': True}
    assert inner == [{'dry_run': False}]


def test_a_run_that_breaks_lets_the_next_one_start(everything, client, monkeypatch):
    made = activated(client, says())

    def broken(*_args, **_options):
        raise RuntimeError('boom')

    with monkeypatch.context() as patch:
        patch.setattr(store, 'run_flow', broken)
        with pytest.raises(RuntimeError, match='boom'):
            store.run_active_flow('alice', made['id'])
    with pytest.raises(HTTPException):
        store.run_active_flow('alice', 'gibt-es-nicht')
    assert store._running == set()
    assert run(client, made).json()['state'] == 'succeeded'


def test_run_hands_on_seen_keys_and_counts_for_the_flow(everything, client, monkeypatch):
    made, seen = activated(client, says()), {}

    def run_flow(owner, flow, **options):
        seen.update(options, owner=owner, running=schedules.running.get())
        return {'steps': []}

    monkeypatch.setattr(store, 'run_flow', run_flow)
    assert run(client, made, seen_keys=['a']).status_code == 200
    assert (seen['owner'], seen['seen_keys'], seen['running']) == ('alice', ['a'], made['id'])
    assert schedules.running.get() is None


def test_a_summary_counts_under_the_monthly_cap(everything, client, database, monkeypatch):
    """The step's own thread still knows which automation pays."""
    record = {'provider': 'openrouter', 'model': 'm', 'base_url': 'https://openrouter.ai/api/v1', 'key': 'k'}
    monkeypatch.setattr(automation_flow_runner, 'configured_model', lambda owner: record)

    async def ask_model(record, messages, **_options):
        usage_costs.note(record['base_url'], record['model'], {'prompt_tokens': 1, 'cost': 0.5})
        return 'Kurz.'

    monkeypatch.setattr('myai.literature_terms.ask_model', ask_model)
    steps = [
        {'id': 'termine', 'kind': 'source', 'place': 'calendar'},
        {'id': 'kurz', 'kind': 'transform', 'input': 'termine', 'action': 'summarize'},
        {'id': 'sagen', 'kind': 'output', 'target': 'chat', 'text': '{{steps.kurz.output.text}}'},
    ]
    made = activated(client, flow(trigger={'kind': 'manual'}, steps=steps))
    result = run(client, made).json()
    assert result['state'] == 'succeeded', result
    assert usage_costs.by_automation('alice')[made['id']]['usd'] == 0.5
    assert usage_costs._held == {}
    usage_costs.set_cap('alice', 0.4)
    over = run(client, made).json()
    assert over['state'] == 'needs_user' and 'Monatsgrenze' in over['reason']
    assert len(kept(database, ChatMessage)) == 1


@pytest.mark.parametrize(
    'body',
    [
        {'trigger_input': {'text': 'x' * store.MAX_SAMPLE_BYTES}},
        {'seen_keys': ['x' * (store.MAX_KEY_CHARS + 1)]},
        {'seen_keys': ['x'] * (store.MAX_SEEN_KEYS + 1)},
    ],
)
def test_run_refuses_too_much_input(everything, client, database, body):
    answer = run(client, activated(client, says()), **body)
    assert answer.status_code == 422 and 'zu groß' in answer.json()['detail']
    assert kept(database, ChatMessage) == []


def test_run_refuses_unreadable_or_unknown_input(everything, client):
    made = activated(client, says())
    url = f'{BASE}/{made["id"]}/run'
    broken = client.post(
        url, content=b'{"trigger_input": {"a": "\\ud800"}}', headers={'content-type': 'application/json'}
    )
    assert broken.status_code == 422
    assert run(client, made, dry_run='nein').status_code == 422
    assert run(client, made, owner='bob').status_code == 422


# ---------------------------------------------------------------- Seen feed entries


def feed_flow():
    steps = [
        {'id': 'neues', 'kind': 'source', 'place': 'feed', 'url': 'https://beispiel.de/feed'},
        {'id': 'liste', 'kind': 'transform', 'input': 'neues', 'action': 'format', 'template': '{{item.title}}'},
        {'id': 'sagen', 'kind': 'output', 'target': 'chat', 'text': 'Neu: {{steps.liste.output.text}}'},
    ]
    return flow(name='Feed', trigger={'kind': 'manual'}, steps=steps)


@pytest.fixture
def feed(monkeypatch):
    """A made-up feed; append to it to publish more."""
    titles = ['Eins', 'Zwei']

    def read(*_args, **_options):
        items = ''.join(f'<item><title>{t}</title><guid>{t}</guid></item>' for t in titles)
        return f'<rss version="2.0"><channel><title>F</title>{items}</channel></rss>'.encode()

    original = automation_flow_runner.default_adapters

    def adapters(*args, **options):
        return dataclasses.replace(original(*args, **options), fetch_feed=read, check_right=lambda place: '')

    monkeypatch.setattr(store, 'default_adapters', adapters)
    return titles


def seen(database):
    return [row.entry_key for row in kept(database, AutomationFlowSeen)]


def said(result):
    return result['steps'][-1]['outputs']['text']


def test_a_second_run_takes_only_new_feed_entries(everything, client, database, feed):
    made = activated(client, feed_flow())
    first = run(client, made).json()
    assert said(first) == 'Neu: Eins\nZwei' and len(seen(database)) == 2
    second = run(client, made).json()
    assert (second['state'], second['outcome'], second['reason']) == ('succeeded', 'nothing', 'Nichts Neues')
    assert second['new_keys'] == [] and len(kept(database, ChatMessage)) == 1
    feed.append('Drei')
    assert said(store.run_active_flow('alice', made['id'], account_exists=True)) == 'Neu: Drei'
    assert len(seen(database)) == 3
    # What the caller hands in counts instead of what was kept, and nothing is kept twice.
    assert said(run(client, made, seen_keys=[]).json()) == 'Neu: Eins\nZwei\nDrei'
    assert len(seen(database)) == 3


def test_a_test_run_shows_what_a_real_run_would_take_and_keeps_nothing(everything, client, database, feed):
    made = activated(client, feed_flow())
    assert len(run(client, made, dry_run=True).json()['new_keys']) == 2
    assert seen(database) == []
    run(client, made)
    assert run(client, made, dry_run=True).json()['reason'] == 'Nichts Neues'
    feed.append('Drei')
    assert said(run(client, made, dry_run=True).json()) == 'Neu: Drei'
    assert len(run(client, made, dry_run=True, seen_keys=[]).json()['new_keys']) == 3
    assert len(seen(database)) == 2


@pytest.mark.parametrize('state', ['failed', 'needs_user', 'outcome_unclear', 'succeeded', 'partial'])
def test_only_a_run_that_worked_keeps_its_entries(everything, client, database, monkeypatch, state):
    made = activated(client, says())
    monkeypatch.setattr(store, 'run_flow', lambda *_a, **_o: {'state': state, 'new_keys': ['a', 'a', 'b']})
    run(client, made)
    assert seen(database) == (['a', 'b'] if state in ('succeeded', 'partial') else [])


def test_only_the_newest_entries_are_kept(everything, client, database, monkeypatch):
    assert store.KEPT_SEEN_KEYS == 500
    monkeypatch.setattr(store, 'KEPT_SEEN_KEYS', 3)
    made, other = activated(client, says()), activated(client, says())
    store._keep_seen('alice', other['id'], ['x'])
    store._keep_seen('alice', made['id'], ['a', 'b'])
    store._keep_seen('alice', made['id'], ['c', 'd'])
    assert store._seen_keys('alice', made['id']) == ['b', 'c', 'd']
    assert store._seen_keys('alice', other['id']) == ['x']
    assert store._seen_keys('bob', made['id']) == []


def test_delete_and_forget_owner_remove_the_seen_entries(everything, client, database):
    made, other = activated(client, says()), activated(client, says())
    as_person('bob')
    bobs = activated(client, says())
    for owner, one in (('alice', made), ('alice', other), ('bob', bobs)):
        store._keep_seen(owner, one['id'], [one['id']])
    as_person('alice')
    client.delete(f'{BASE}/{made["id"]}')
    assert sorted(seen(database)) == sorted([other['id'], bobs['id']])
    store._keep_seen('alice', made['id'], ['spät'])  # a run that ends after its flow was deleted
    with database.begin() as db:
        store.forget_owner(db, 'alice')
    assert seen(database) == [bobs['id']]
    assert [run.flow_id for run in kept(database, AutomationFlowRun)] == [bobs['id']]


def test_an_account_deleted_as_its_chat_is_made_leaves_no_empty_chat(everything, client, database, monkeypatch):
    made = activated(client, says())
    lock = store._lock

    def deleted_meanwhile(db):
        lock(db)
        client.app.state.auth_manager.users.pop('alice', None)

    monkeypatch.setattr(store, '_lock', deleted_meanwhile)
    result = run(client, made).json()
    assert result['state'] == 'failed' and 'gibt es nicht mehr' in result['reason']
    assert kept(database, Session) == kept(database, AutomationFlowChat) == []


# ---------------------------------------------------------------- Starting by itself


@pytest.fixture
def berlin(monkeypatch):
    """This device's clock."""
    with monkeypatch.context() as patch:
        patch.setenv('TZ', 'Europe/Berlin')
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def app(everything, client, database, monkeypatch):
    """The accounts the background asks, and the table of „Alle anhalten“."""
    with database.begin() as db:
        automation_pause.init_store(db)
    monkeypatch.setattr(store, '_app', lambda: client.app)
    return client.app


def due(database, flow_id, **changes):
    """Make a flow due now."""
    with database.begin() as db:
        entry = db.get(AutomationFlowRun, flow_id)
        entry.next_run_at = store._now()
        for name, value in changes.items():
            setattr(entry, name, value)


def state_of(database, flow_id):
    with database() as db:
        return db.get(AutomationFlowRun, flow_id)


def on_schedule(**trigger):
    return {**says(text='Hallo'), 'trigger': {'kind': 'schedule', 'repeat': 'daily', 'time': '07:30', **trigger}}


def on_feed(**changes):
    return {**feed_flow(), 'trigger': {'kind': 'feed', 'url': 'https://beispiel.de/feed'}, **changes}


@pytest.mark.parametrize(
    ('trigger', 'after', 'expected'),
    [
        ({'repeat': 'daily', 'time': '07:30'}, '2026-12-22T06:29', '2026-12-22T06:30'),
        ({'repeat': 'daily', 'time': '07:30'}, '2026-12-22T06:30', '2026-12-23T06:30'),
        ({'repeat': 'daily'}, '2026-07-01T12:00', '2026-07-02T06:00'),  # 08:00 in summer
        ({'repeat': 'daily', 'time': '02:30'}, '2026-03-28T12:00', '2026-03-29T01:00'),  # the hour that is skipped
        ({'repeat': 'daily', 'time': '02:30'}, '2026-10-24T12:00', '2026-10-25T00:30'),  # the hour that comes twice
        ({'repeat': 'hourly'}, '2026-12-22T06:30', '2026-12-22T07:00'),
        ({'repeat': 'hourly', 'time': '08:45'}, '2026-12-22T06:30', '2026-12-22T06:45'),
        ({'repeat': 'weekdays', 'time': '07:30'}, '2026-12-25T07:00', '2026-12-28T06:30'),
        ({'repeat': 'weekly', 'time': '07:30'}, '2026-12-22T07:00', '2026-12-28T06:30'),
        ({'repeat': 'monthly', 'time': '07:30'}, '2026-12-01T07:00', '2027-01-01T06:30'),
        ({'repeat': 'weekly', 'weekday': 2, 'time': '07:30'}, '2026-12-22T07:00', '2026-12-23T06:30'),
        ({'repeat': 'weekly', 'weekday': 1, 'time': '07:30'}, '2026-12-22T06:30', '2026-12-29T06:30'),
        ({'repeat': 'monthly', 'day': 28, 'time': '07:30'}, '2026-12-22T07:00', '2026-12-28T06:30'),
        ({'repeat': 'monthly', 'day': 15, 'time': '07:30'}, '2027-03-15T07:00', '2027-04-15T05:30'),  # summer time
    ],
)
def test_the_next_start_of_a_schedule_follows_the_clock_here(berlin, trigger, after, expected):
    upcoming = store._next_start({'kind': 'schedule', **trigger}, datetime.fromisoformat(after))
    assert upcoming == datetime.fromisoformat(expected)


def test_only_a_changed_trigger_moves_the_next_start(client, database):
    made = activated(client, on_schedule())
    assert made['next_run_at'] and made['last_run'] is None
    due(database, made['id'])
    waiting = client.get(f'{BASE}/{made["id"]}').json()['next_run_at']
    for body, same in ((on_schedule() | {'name': 'Neu'}, True), (on_schedule(time='09:00'), False)):
        client.put(f'{BASE}/{made["id"]}/draft', json={'flow': body})
        now = client.post(f'{BASE}/{made["id"]}/activate').json()['next_run_at']
        assert (now == waiting) is same
    assert activated(client, says())['next_run_at'] is None


def test_a_due_schedule_runs_once_and_says_how_it_ended(app, client, database):
    made, later, by_hand = activated(client, on_schedule()), activated(client, on_schedule()), activated(client, says())
    assert store.run_due_flows() == []
    due(database, made['id'])
    [ran] = store.run_due_flows()
    assert ran == {'flow_id': made['id'], 'state': 'succeeded', 'outcome': 'result', 'reason': ''}
    assert store.run_due_flows() == []
    listed = {item['id']: item for item in client.get(BASE).json()['flows']}
    last = listed[made['id']]['last_run']
    assert (last['state'], last['outcome'], last['reason']) == ('succeeded', 'result', '') and last['at']
    assert client.get(f'{BASE}/{made["id"]}').json()['last_run'] == last
    assert listed[later['id']]['last_run'] is listed[by_hand['id']]['last_run'] is None
    assert listed[made['id']]['next_run_at'] > last['at']
    assert len(store.run_due_flows(now=datetime.now(timezone.utc) + timedelta(days=2), limit=1)) == 1
    assert len(kept(database, ChatMessage)) == 2


def broken_accounts(app):
    class Broken:
        @property
        def users(self):
            raise RuntimeError('unreadable')

    app.state.auth_manager = Broken()


@pytest.mark.parametrize(
    'lose',
    [
        lambda app: app.state.auth_manager.users.pop('alice'),
        lambda app: delattr(app.state, 'auth_manager'),
        broken_accounts,
    ],
)
def test_without_a_clear_account_nothing_runs(app, client, database, lose):
    made = activated(client, on_schedule())
    due(database, made['id'])
    lose(app)
    assert store.run_due_flows() == []
    assert kept(database, ChatMessage) == [] and state_of(database, made['id']).last_run_at is None


def test_a_background_run_asks_for_the_documents_right(app, client, database):
    body = on_schedule()
    body['steps'][0]['target'] = 'document'
    made = activated(client, body)
    Person.privileges = {'can_use_documents': False}
    due(database, made['id'])
    assert store.run_due_flows()[0]['state'] == 'needs_user'
    Person.privileges = {'can_use_documents': True}
    due(database, made['id'])
    assert store.run_due_flows()[0]['state'] == 'succeeded' and len(kept(database, Document)) == 1


def test_a_start_during_the_pause_is_not_made_up(app, client, database):
    made = activated(client, on_schedule())
    due(database, made['id'])
    with database.begin() as db:
        db.add(automation_pause.AutomationPause(owner='alice', since=store._now()))
    assert store.run_due_flows() == []
    with database.begin() as db:
        db.query(automation_pause.AutomationPause).delete()
    assert store.run_due_flows() == [] and kept(database, ChatMessage) == []
    assert state_of(database, made['id']).next_run_at > store._now()


def test_a_flow_runs_by_itself_only_so_often_a_day(app, client, database):
    made = activated(client, {**on_schedule(repeat='hourly'), 'limits': {'max_runs_per_day': 2}})
    for expected in (1, 1, 0):
        due(database, made['id'])
        assert len(store.run_due_flows()) == expected
    upcoming = state_of(database, made['id']).next_run_at
    assert store._today(upcoming) > store._today(store._now())
    due(database, made['id'], day='2000-01-01')
    assert len(store.run_due_flows()) == 1  # a new day counts anew
    assert run(client, made).status_code == 200


def test_a_flow_running_by_hand_is_left_alone(app, client, database):
    made = activated(client, on_schedule())
    due(database, made['id'])
    with store._only_run('alice', made['id']):
        assert store.run_due_flows() == []
    assert state_of(database, made['id']).last_run_at is None


def test_a_broken_run_is_noted_without_secrets_and_the_next_one_still_runs(app, client, database, monkeypatch):
    first, second = activated(client, on_schedule()), activated(client, on_schedule())
    due(database, first['id'])
    due(database, second['id'])

    def run_flow(owner, flow, **_options):
        if schedules.running.get() == first['id']:
            raise RuntimeError('password=hunter2geheim')
        return {
            'state': 'failed',
            'outcome': 'nothing',
            'reason': 'password=hunter2geheim',
            'steps': [],
            'new_keys': [],
        }

    monkeypatch.setattr(store, 'run_flow', run_flow)
    assert len(store.run_due_flows()) == 2
    assert state_of(database, first['id']).last_reason == 'Der Lauf ist abgebrochen.'
    assert state_of(database, second['id']).last_state == 'failed'
    assert 'hunter2geheim' not in state_of(database, second['id']).last_reason


def test_a_feed_trigger_runs_only_for_new_entries(app, client, database, feed):
    made = activated(client, on_feed())
    assert timedelta(0) < state_of(database, made['id']).next_run_at - store._now() <= timedelta(minutes=60)
    outcomes = []
    for title in (None, None, 'Drei'):
        feed.extend([title] if title else [])
        due(database, made['id'])
        outcomes += [entry['outcome'] for entry in store.run_due_flows()]
    assert outcomes == ['result', 'nothing', 'result']
    assert [message.content for message in kept(database, ChatMessage)] == ['Neu: Eins\nZwei', 'Neu: Drei']
    assert state_of(database, made['id']).day_runs == 2  # looking without finding anything does not count


def test_a_feed_trigger_hands_the_entry_to_steps_that_read_nothing(app, client, database, feed):
    steps = [{'id': 'sagen', 'kind': 'output', 'target': 'chat', 'text': '{{trigger.count}}: {{trigger.title}}'}]
    made = activated(client, on_feed(steps=steps))
    for _ in range(2):
        due(database, made['id'])
        store.run_due_flows()
    assert [message.content for message in kept(database, ChatMessage)] == ['2: Eins']


def test_entries_over_the_steps_limit_come_next_time(app, client, database, feed):
    body = on_feed()
    body['steps'][0]['limit'] = 1
    made = activated(client, body)
    for _ in range(3):
        due(database, made['id'])
        store.run_due_flows()
    assert [message.content for message in kept(database, ChatMessage)] == ['Neu: Eins', 'Neu: Zwei']


def test_a_failed_run_keeps_the_entry_for_the_next_look(app, client, database, feed, monkeypatch):
    steps = [{'id': 'sagen', 'kind': 'output', 'target': 'document', 'text': '{{trigger.title}}'}]
    made = activated(client, on_feed(steps=steps))
    with monkeypatch.context() as patch:
        patch.setattr('myai.api.document_helpers.add_document', lambda *_a, **_o: 1 / 0)
        due(database, made['id'])
        assert store.run_due_flows()[0]['state'] == 'failed'
    due(database, made['id'])
    assert store.run_due_flows()[0]['state'] == 'succeeded'


def test_a_mail_trigger_runs_for_new_mail_that_passes_its_filter(app, client, database, monkeypatch):
    now = datetime.now(timezone.utc)
    mails, asked = [], []

    def mail(number, sender, minutes):
        date = (now + timedelta(minutes=minutes)).isoformat()
        mails.insert(0, {'id': str(number), 'sender': sender, 'subject': f'Mail {number}', 'date': date})

    def read_mail(query, folder, limit):
        asked.append(folder)
        return list(mails)

    original, right = automation_flow_runner.default_adapters, ['']

    def adapters(*args, **options):
        return dataclasses.replace(original(*args, **options), read_mail=read_mail, check_right=lambda place: right[0])

    monkeypatch.setattr(store, 'default_adapters', adapters)
    steps = [{'id': 'sagen', 'kind': 'output', 'target': 'chat', 'text': '{{trigger.subject}}'}]
    made = activated(client, flow(steps=steps))

    def look():
        due(database, made['id'])
        [ran] = store.run_due_flows()
        return ran['state'], ran['outcome']

    mail(1, 'post@bank.de', -60)  # from before the trigger was switched on
    mail(2, 'shop@laden.de', 1)
    assert look() == ('succeeded', 'nothing')
    mail(3, 'post@bank.de', 1)
    right[0] = 'MyAI darf deine Mails gerade nicht lesen.'
    assert look() == ('needs_user', 'nothing')
    right[0] = ''
    assert look() == ('succeeded', 'result') and look() == ('succeeded', 'nothing')
    assert [message.content for message in kept(database, ChatMessage)] == ['Mail 3']
    assert set(asked) == {'inbox'}


def test_a_flow_follows_another_one_and_no_further_than_allowed(app, client, database):
    first = activated(client, says(text='Eins'))
    second = activated(
        client, {**says(text='Zwei'), 'trigger': {'kind': 'automation_finished', 'automation': first['id']}}
    )
    third = activated(
        client, {**says(text='Drei'), 'trigger': {'kind': 'automation_finished', 'automation': second['id']}}
    )
    run(client, first, dry_run=True)
    assert store.run_due_flows() == []
    run(client, first)
    assert [entry['flow_id'] for entry in store.run_due_flows()] == [second['id']]
    [refused] = store.run_due_flows()  # by default only one flow may follow
    assert refused['flow_id'] == third['id'] and 'Zu viele Automationen' in refused['reason']
    assert [message.content for message in kept(database, ChatMessage)] == ['Eins', 'Zwei']
    assert store.run_due_flows() == []


def test_a_look_that_found_nothing_starts_no_follower(app, client, database, feed):
    first = activated(client, on_feed())
    second = activated(client, {**says(), 'trigger': {'kind': 'automation_finished', 'automation': first['id']}})
    started = []
    for _ in range(2):
        due(database, first['id'])
        started += [entry['flow_id'] for _ in range(2) for entry in store.run_due_flows()]
    assert started == [first['id'], second['id'], first['id']]


def test_the_background_loop_runs_what_is_due_and_ends(app, client, database):
    made = activated(client, on_schedule())
    due(database, made['id'])

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(store.run_background(stop))
        async with asyncio.timeout(10):
            while state_of(database, made['id']).last_run_at is None:
                await asyncio.sleep(0.02)
            stop.set()
            await task

    asyncio.run(scenario())
    assert len(kept(database, ChatMessage)) == 1


def test_the_background_loop_waits_for_a_backup_and_outlives_an_error(monkeypatch):
    from myai.app.backup_gate import gate

    monkeypatch.setattr(store, 'POLL_SECONDS', 0.01)
    calls = []

    async def scenario():
        stop = asyncio.Event()

        def run_due_flows(*, limit):
            calls.append(limit)
            if len(calls) == 1:
                raise RuntimeError('boom')
            stop_loop.call_soon_threadsafe(stop.set)
            return []

        stop_loop = asyncio.get_running_loop()
        monkeypatch.setattr(store, 'run_due_flows', run_due_flows)
        async with asyncio.timeout(10):
            async with gate.exclusive():
                task = asyncio.create_task(store.run_background(stop))
                await asyncio.sleep(0.05)
                assert calls == []
            await task

    asyncio.run(scenario())
    assert calls == [1, 1]
