"""Ehrliche Auskunft über MyAI selbst: „Was hast du heute gemacht?“ and „Worauf hast du Zugriff?“
come from the protocol and the settings, never from the model."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import test_assistant_credentials  # noqa: F401  synthetic environment and import path

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import myai.base.database as core_database  # noqa: E402
from myai.base.database import EmailAccount, PendingExternalAction  # noqa: E402
from myai import action_log, assistant, mail_accounts, search_settings, self_report  # noqa: E402
from myai.api import prefs_routes  # noqa: E402
from test_assistant_credentials import request, save  # noqa: E402
from assistant_patch import patch_assistant  # noqa: E402

SECRET = 'synthetic-secret-key-4711'


@pytest.fixture(autouse=True)
def database(monkeypatch, tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "self.sqlite"}')
    core_database.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    for module in (core_database, action_log, mail_accounts, search_settings):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    patch_assistant(monkeypatch, 'SessionLocal', sessions)
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    monkeypatch.setattr(self_report, '_calendars', lambda owner: [])
    monkeypatch.setattr(self_report, '_drive_backup', lambda owner: False)
    yield engine
    engine.dispose()


def set_prefs(owner, **values):
    prefs_routes._update_for_user(owner, lambda prefs: prefs.update(values), inherit_legacy=False)


@pytest.mark.parametrize(
    'message, expected',
    [
        ('Worauf hast du Zugriff?', ('access', None)),
        ('Sag mal, worauf hast du eigentlich Zugriff?', ('access', None)),
        ('Was darfst du alles?', ('access', None)),
        ('Was darf MyAI?', ('access', None)),
        ('was darf jarvis eigentlich', ('access', None)),
        ('Welche Rechte hast du?', ('access', None)),
        ('Welche Daten verlassen mein Gerät?', ('access', None)),
        ('What do you have access to?', ('access', None)),
        ('Was hast du heute gemacht?', ('activity', 'today')),
        ('Was hast du heute alles für mich erledigt?', ('activity', 'today')),
        ('Was hast du für mich erledigt?', ('activity', 'recent')),
        ('Was hast du gestern gemacht?', ('activity', 'yesterday')),
        ('Zeig mir, was du heute gemacht hast', ('activity', 'today')),
        ('What did you do today?', ('activity', 'today')),
    ],
)
def test_clear_questions_are_recognised(message, expected):
    assert self_report.question_kind(message, 'Jarvis') == expected


@pytest.mark.parametrize(
    'message',
    [
        # May be about the last answer in this chat, not about MyAI's own actions.
        'Was hast du gemacht?',
        'Was hast du alles geändert?',
        'Was darfst du nicht?',
        'Was darfst du in meinem Postfach?',
        'Hast du Zugriff auf meine Mails?',
        'Worauf hast du Zugriff?\nUnd lies dann meine Mails.',
        'Fasse diese Mail zusammen: Worauf hast du Zugriff?',
        'Was darf Jarvis?',  # another name than the chosen one
        'x' * 200,
    ],
)
def test_everything_else_goes_to_the_model(message):
    assert self_report.question_kind(message, 'MyAI') is None


def test_where_a_model_runs():
    assert self_report.where('phone', 'myai-phone://model') == 'phone'
    assert self_report.where('local', 'http://127.0.0.1:11434/api') == 'device'
    assert self_report.where('custom', 'https://192.168.1.20/v1') == 'home'
    assert self_report.where('custom', 'https://nas.local/v1') == 'home'
    assert self_report.where('openrouter', 'https://openrouter.ai/api/v1') == 'internet'
    assert self_report.where('custom', 'not a url ::') == 'internet'  # unknown never counts as local


def test_activity_comes_from_the_protocol_of_this_person_and_span():
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    today = action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „Milch kaufen“ angelegt', item_id='n1')
    old = action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „Alt“ angelegt', item_id='n2')
    waiting = action_log.stage('alice', None, action_log.MEMORY, 'delete', 'Erinnerung „x“ löschen')
    action_log.record('bob', None, action_log.TODO, 'add', 'Aufgabe „Bob“ angelegt', item_id='n3')
    with action_log.SessionLocal.begin() as db:
        row = db.get(PendingExternalAction, old)
        row.created_at = row.decided_at = now - timedelta(days=3)
    report = self_report.activity_report('alice', now - timedelta(hours=1), now + timedelta(minutes=1))
    assert [item['id'] for item in report['items']] == [waiting, today]
    first = report['items'][1]
    assert first['text'] == 'Aufgabe „Milch kaufen“ angelegt' and first['can_undo'] and not first['undone']
    assert report['waiting'] == {'protocol': 1, 'mail': 0, 'device': 0, 'total': 1}
    assert self_report.activity_sentence('today', report) == (
        'Heute habe ich eine Sache für dich erledigt. Hier steht sie, direkt aus dem Protokoll. '
        '1 Anfrage wartet auf deine Freigabe.'
    )
    week = self_report.activity_report('alice', now - timedelta(days=7), now + timedelta(minutes=1))
    assert {item['id'] for item in week['items']} == {today, old, waiting}
    assert self_report.activity_report('carol', now - timedelta(days=7), now)['items'] == []
    assert self_report.activity_sentence('yesterday', {'items': [], 'waiting': {'total': 0}}) == (
        'Gestern habe ich nichts für dich geändert.'
    )
    # Read aloud: kinds and counts, never an entry's own text; English when the chat answers in English.
    assert self_report.activity_sentence('today', report, spoken=True) == (
        'Heute habe ich eine Aufgabe angelegt oder geändert. 1 Anfrage wartet auf deine Freigabe.'
    )
    assert self_report.activity_sentence('today', report, language='en') == (
        'Today I did 1 thing for you; the list is below. 1 request is waiting for your approval.'
    )
    assert self_report.activity_sentence('today', report, spoken=True, language='en') == (
        'Today I created or changed a task. 1 request is waiting for your approval.'
    )


def test_english_spoken_answer_names_the_kinds_and_counts_requests_right():
    done = [
        {'area': area, 'status': 'ausgeführt'}
        for area in ('local_todo', 'local_calendar', 'local_calendar', 'local_schedule')
    ]
    report = {'items': done, 'waiting': {'total': 2}}
    assert self_report.activity_sentence('yesterday', report, spoken=True, language='en') == (
        'Yesterday I created or changed a task, 2 appointments and an automation. '
        '2 requests are waiting for your approval.'
    )
    nothing = {'items': [], 'waiting': {'total': 0}}
    assert (
        self_report.activity_sentence('today', nothing, spoken=True, language='en')
        == 'Today I changed nothing for you.'
    )


def external(owner, domain, status, summary='x', created=None):
    entry = uuid4().hex
    with action_log.SessionLocal.begin() as db:
        db.add(
            PendingExternalAction(
                id=entry,
                owner=owner,
                domain=domain,
                action='send',
                payload=json.dumps({'summary': summary, 'snapshot': {'to': ['a@example.org'], 'subject': 'S'}}),
                status=status,
                **({'created_at': created} if created else {}),
            )
        )
    return entry


class _Requests:
    def __init__(self, open_request):
        self.open_request = open_request

    def pending(self):
        return {'id': 'r'} if self.open_request else None


def test_only_own_areas_count_and_every_waiting_request_is_found():
    from types import SimpleNamespace

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    task = action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „A“ angelegt', item_id='n1')
    external('alice', 'device_key', 'done', 'Anthropic-Schlüssel an den PC gesendet')
    external('alice', 'device_setup', 'done', 'Neues Gerät zugelassen: PC.')
    external('alice', 'managed_mail_send', 'pending')
    external('alice', 'managed_mail_send', 'sent')
    # Made yesterday, decided today: it belongs to yesterday.
    old = action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „Alt“ angelegt', item_id='n2')
    with action_log.SessionLocal.begin() as db:
        db.get(PendingExternalAction, old).created_at = now - timedelta(days=1)
    joining = SimpleNamespace(account_join=SimpleNamespace(requests=_Requests(True), owner=lambda: 'alice'))
    report = self_report.activity_report('alice', now - timedelta(hours=1), now + timedelta(minutes=1), joining)
    assert [item['id'] for item in report['items']] == [task]
    assert report['waiting'] == {'protocol': 0, 'mail': 1, 'device': 1, 'total': 2}
    assert self_report.activity_sentence('today', report).startswith('Heute habe ich eine Sache für dich erledigt.')


def test_a_new_device_request_counts_only_for_the_profile_it_joins():
    from types import SimpleNamespace

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def device(owner, joins):
        state = SimpleNamespace(account_join=SimpleNamespace(requests=_Requests(True), owner=lambda: joins))
        return self_report.activity_report(owner, now - timedelta(hours=1), now, state)['waiting']['device']

    assert device('alice', 'alice') == 1
    assert device('bob', 'alice') == 0  # another profile signed in on the same device
    assert device('alice', None) == 0  # several profiles: no new device can join, nobody is asked


def test_an_undone_change_stays_in_its_day_and_questions_are_not_actions(monkeypatch):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    entry = action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „X“ angelegt', item_id='n1')
    with action_log.SessionLocal.begin() as db:
        db.add(
            PendingExternalAction(
                id=uuid4().hex,
                owner='alice',
                domain=action_log.TODO,
                action=action_log.ASK,
                payload=json.dumps({'summary': 'Aufgabe „Y“ anlegen', 'question': 'Darf ich?'}),
                status='pending',
            )
        )
    until = now + timedelta(seconds=5)
    # The undo time lies after the asked span; the change still belongs to it.
    monkeypatch.setattr(action_log, '_now', lambda: now + timedelta(minutes=10))
    with action_log.SessionLocal.begin() as db:
        db.get(PendingExternalAction, entry).decided_at = now + timedelta(minutes=10)
        db.get(PendingExternalAction, entry).status = action_log.UNDONE
    report = self_report.activity_report('alice', now - timedelta(minutes=1), until)
    [item] = report['items']
    assert item['id'] == entry and item['undone'] and not item['can_undo']
    assert report['waiting']['protocol'] == 1


def test_span_bounds_follow_the_persons_time_zone():
    now = datetime(2026, 12, 3, 0, 30, tzinfo=timezone.utc)  # already 3 December in Berlin, 01:30
    start, end = self_report.span_bounds('today', 'Europe/Berlin', now=now)
    assert start == datetime(2026, 12, 2, 23, 0) and end > datetime(2026, 12, 3, 0, 30)
    start, end = self_report.span_bounds('yesterday', 'Europe/Berlin', now=now)
    assert (start, end) == (datetime(2026, 12, 1, 23, 0), datetime(2026, 12, 2, 23, 0))
    start, _ = self_report.span_bounds('recent', 'Europe/Berlin', now=now)
    assert start == datetime(2026, 11, 26, 0, 30)


def mailbox(owner, address):
    with action_log.SessionLocal.begin() as db:
        db.add(EmailAccount(id='mail-' + 'a' * 64, owner=owner, name=address, oauth_provider='imap', enabled=True))


def test_access_card_shows_the_real_settings_and_no_secret(monkeypatch):
    save('alice', 'openai', 'gpt-synthetic', SECRET)
    mailbox('alice', 'alice@example.org')
    set_prefs(
        'alice',
        myai_allow_todos=True,
        myai_allow_calendar='read',
        myai_allow_documents=False,
        myai_allow_mail=True,
        myai_web_enabled=False,
        myai_assistant_name='Jarvis',
    )
    report = asyncio.run(self_report.access_report('alice'))
    assert report['name'] == 'Jarvis'
    states = {right['key']: (right['state'], right['text']) for right in report['rights']}
    assert states == {
        'myai_allow_todos': ('yes', 'Darf ändern'),
        'myai_allow_calendar': ('read', 'Nur lesen'),
        'myai_allow_documents': ('no', 'Gar nicht'),
        'myai_memory_writes': ('yes', 'An'),
        'myai_allow_schedules': ('yes', 'Darf ändern'),
        'myai_allow_contacts': ('yes', 'Darf ändern'),
    }
    assert report['rights'][1]['label'] == 'Termine im Kalender von Jarvis'
    assert report['mail'] == {
        'read': True,
        'accounts': [{'label': 'alice@example.org', 'provider': 'anderes Postfach', 'send': False, 'tidy': False}],
    }
    assert report['web'] == {'on': False, 'search': False}
    [model] = report['models']
    assert model['model'] == 'gpt-synthetic' and model['where'] == 'internet' and model['use'] == 'Chat'
    assert report['services'] == [] and report['devices'] == []
    assert model['where_text'] == f'bei {model["label"]} im Internet'
    assert any('im Internet' in line and 'Mails' in line for line in report['leaves'])
    assert any('gelesenen Mails an das Chatmodell' in line for line in report['leaves'])
    assert not any('Suchanfragen' in line or 'Webseiten' in line for line in report['leaves'])
    assert SECRET not in json.dumps(report, ensure_ascii=False)


def test_access_card_says_the_same_search_as_connections(monkeypatch):
    """EI1: a search over OpenRouter counts as set up, as „Verbindungen“ and „Websuche“ say."""
    set_prefs('alice', myai_web_enabled=True)
    monkeypatch.setattr(search_settings, 'search_route', lambda owner: ('openrouter', 'synthetic-openrouter'))
    report = asyncio.run(self_report.access_report('alice'))
    assert report['web'] == {'on': True, 'search': True}
    assert 'Suchanfragen gehen an OpenRouter.' in report['leaves']
    assert 'synthetic-openrouter' not in json.dumps(report, ensure_ascii=False)
    monkeypatch.setattr(search_settings, 'search_route', lambda owner: None)
    assert asyncio.run(self_report.access_report('alice'))['web'] == {'on': True, 'search': False}


def test_access_card_names_an_own_server_in_plain_words():
    asyncio.run(
        assistant.save_provider(
            request('alice', {'provider': 'custom', 'model': 'bonsai-27b', 'base_url': 'https://ki.example.org/v1'})
        )
    )
    [model] = asyncio.run(self_report.access_report('alice'))['models']
    # Funktionsprüfung 3.12.: no „API“ on the card a layperson reads.
    assert model['label'] == 'Eigener Server (ki.example.org)' and 'API' not in json.dumps(model)
    assert model['where_text'] == 'läuft auf deinem Server im Internet'


def test_access_card_names_services_image_model_and_synced_devices(monkeypatch):
    from myai.base.database import Integration
    from myai.app import device_key_transfer, device_sync_store

    tools = [
        {'name': name, 'title': name, 'description': '', 'inputSchema': {'type': 'object'}, 'annotations': hints}
        for name, hints in (('list_notes', {'readOnlyHint': True}), ('create_note', {}))
    ]
    save('alice', 'openai', 'gpt-synthetic', SECRET)
    with action_log.SessionLocal.begin() as db:
        db.add(
            Integration(
                id='a' * 32,
                owner='alice',
                name='Notizdienst',
                type='myai_mcp',
                enabled=True,
                config={
                    'endpoint': 'https://notes.example.org/mcp',
                    'auth': 'key',
                    'secret': 'enc:' + SECRET,
                    'tools': tools,
                    'accepted': {tool['name']: tool for tool in tools},
                    'choice': {},
                    'revision': 'b' * 32,
                },
            )
        )
    monkeypatch.setattr(
        'myai.model_roles.resolve_role',
        lambda owner, role, **kwargs: (
            {
                'provider': 'openai',
                'model': 'image-synthetic',
                'base_url': 'https://api.openai.com/v1',
                'key': SECRET,
            }
            if role == 'images'
            else None
        ),
    )
    monkeypatch.setattr(
        device_sync_store, 'list_peers', lambda db, owner: [{'pin_hex': 'c' * 64}, {'pin_hex': 'd' * 64}]
    )
    monkeypatch.setattr(device_key_transfer, '_kinds', {('alice', 'c' * 64): 'phone'})
    report = asyncio.run(self_report.access_report('alice'))
    assert report['services'] == [
        {'label': 'Notizdienst', 'host': 'notes.example.org', 'granted': 2, 'rights': ['lesen', 'ändern']}
    ]
    assert report['devices'] == ['Handy', 'weiteres Gerät']
    image = report['models'][-1]
    assert (image['use'], image['model'], image['where']) == ('Bilder erzeugen', 'image-synthetic', 'internet')
    leaves = ' '.join(report['leaves'])
    assert 'Bildwünsche gehen an' in leaves and 'notes.example.org' in leaves
    assert 'mit deinen verbundenen Geräten abgeglichen: Handy und weiteres Gerät.' in leaves
    assert SECRET not in json.dumps(report, ensure_ascii=False)
    spoken = self_report.access_spoken(report)
    assert spoken.startswith('So ist MyAI eingestellt.') and 'Kein Postfach ist verbunden.' in spoken
    assert 'Abgeglichen wird mit: Handy und weiteres Gerät.' in spoken


def test_access_card_without_anything_connected():
    set_prefs('alice', myai_allow_mail=False, myai_memory_writes=False, myai_web_enabled=False)
    report = asyncio.run(self_report.access_report('alice'))
    assert report['models'] == [] and report['mail'] == {'read': False, 'accounts': []}
    assert {right['key']: right['state'] for right in report['rights']}['myai_memory_writes'] == 'read'
    assert report['leaves'] == ['Deine gespeicherten Schlüssel und Passwörter gibt MyAI nie an ein Modell weiter.']


def test_start_page_readiness():
    assert self_report.readiness('alice') == {
        'provider': False,
        'mailbox': False,
        'mail_read': True,
        'web': True,
        'search': False,
    }
    save('alice', 'openai', 'gpt-synthetic', SECRET)
    mailbox('alice', 'alice@example.org')
    set_prefs('alice', myai_allow_mail=False, myai_web_enabled=False)
    assert self_report.readiness('alice') == {
        'provider': True,
        'mailbox': True,
        'mail_read': False,
        'web': False,
        'search': False,
    }


def submit(body, owner='alice'):
    async def run():
        reply = await assistant.chat(request(owner, body))
        return [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]

    return asyncio.run(run())


def test_questions_are_answered_without_the_model_as_a_saved_card(monkeypatch):
    save('alice', 'openai', 'gpt-synthetic', SECRET)
    action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „Milch kaufen“ angelegt', item_id='n1')

    async def model(*args, **kwargs):
        pytest.fail('The model must not answer questions about MyAI itself.')
        yield ''

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', model)
    turn = str(uuid4())
    body = {
        'provider': 'openai',
        'message': 'Was hast du heute gemacht?',
        'client_turn_id': turn,
        'timezone': 'Europe/Berlin',
    }
    frames = submit(body)
    session = next(frame['session_id'] for frame in frames if 'session_id' in frame)
    messages = assistant.session_history(session, request('alice'))['messages']
    assert [row['role'] for row in messages] == ['user', 'assistant']
    answer = messages[-1]
    assert answer['content'] == 'Heute habe ich eine Sache für dich erledigt. Hier steht sie, direkt aus dem Protokoll.'
    report = answer['metadata']['self_report']
    assert report['kind'] == 'activity' and report['span'] == 'today'
    assert report['since'].endswith('Z') and report['until'].endswith('Z')
    # Neither the saved answer nor its metadata carries the protocol text.
    assert 'Milch' not in json.dumps(answer, ensure_ascii=False)
    assert submit(body)[0]['type'] == 'turn_already_saved'

    frames = submit({'provider': 'openai', 'message': 'Worauf hast du Zugriff?', 'session_id': session})
    messages = assistant.session_history(session, request('alice'))['messages']
    assert messages[-1]['metadata']['self_report'] == {'kind': 'access'}
    assert messages[-1]['content'] == 'So ist MyAI gerade eingestellt, direkt aus deinen Einstellungen:'
    assert SECRET not in json.dumps(messages, ensure_ascii=False)

    frames = submit(
        {'provider': 'openai', 'message': 'Was hast du heute gemacht?', 'session_id': session, 'spoken': True}
    )
    spoken = assistant.session_history(session, request('alice'))['messages'][-1]['content']
    assert spoken == 'Heute habe ich eine Aufgabe angelegt oder geändert.'
    english = submit({'provider': 'openai', 'message': 'What did you do today?', 'response_language': 'auto'})
    session = next(frame['session_id'] for frame in english if 'session_id' in frame)
    assert assistant.session_history(session, request('alice'))['messages'][-1]['content'].startswith(
        'Today I did 1 thing'
    )


def test_a_new_chat_from_a_project_stays_in_the_project(monkeypatch):
    save('alice', 'openai', 'gpt-synthetic', SECRET)
    seen = {}

    def sources(owner, scope, session_id, attachments):
        seen['scope'] = scope
        return {'project_name': 'Umzug'}

    monkeypatch.setattr('myai.context_sources.resolve_sources', sources)
    frames = submit({'provider': 'openai', 'message': 'Worauf hast du Zugriff?', 'context': {'project': True}})
    session = next(frame['session_id'] for frame in frames if 'session_id' in frame)
    assert seen['scope'] == {'project': True}
    with assistant.SessionLocal() as db:
        from myai.base.database import Session

        assert db.get(Session, session).folder == 'Umzug'


def test_routes_are_owner_scoped_and_check_the_span():
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(self_report.router)

    @app.middleware('http')
    async def login(request: Request, call_next):
        request.state.current_user = request.headers.get('x-user')
        return await call_next(request)

    client = TestClient(app)
    action_log.record('alice', None, action_log.TODO, 'add', 'Aufgabe „A“ angelegt', item_id='n1')
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    span = {
        'since': (now - timedelta(hours=1)).isoformat() + 'Z',
        'until': (now + timedelta(minutes=1)).isoformat() + 'Z',
    }
    assert (
        len(client.get('/api/myai/assistant/self/activity', params=span, headers={'x-user': 'alice'}).json()['items'])
        == 1
    )
    assert client.get('/api/myai/assistant/self/activity', params=span, headers={'x-user': 'bob'}).json()['items'] == []
    wide = {**span, 'since': (now - timedelta(days=30)).isoformat() + 'Z'}
    assert client.get('/api/myai/assistant/self/activity', params=wide, headers={'x-user': 'alice'}).status_code == 422
    assert client.get('/api/myai/assistant/self/access').status_code == 401
    assert client.get('/api/myai/assistant/self/start', headers={'x-user': 'alice'}).json()['provider'] is False
