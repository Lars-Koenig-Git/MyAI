"""Hinweis aufs Handy: which runs speak up, no notice twice, and the mark that travels with the device sync."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

from test_schedules import answering, claim_all, database, plan, run_once  # noqa: F401  (autouse database)
from test_device_attachment_sync import _exchange, devices  # noqa: F401
import myai.base.database as core_database
from myai.base.database import ChatMessage, Document, Session
from myai import phone_notices, schedules
from myai.phone_notices import PhoneNotice
from myai.app import device_chat_records as records
from assistant_patch import patch_assistant


@pytest.fixture
def phone(monkeypatch):
    monkeypatch.setenv('MYAI_RUNTIME', 'android')


def marks(owner='alice'):
    """Every marked answer in the owner's chats: (chat, notice)."""
    with core_database.SessionLocal() as db:
        rows = (
            db.query(ChatMessage)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(Session.owner == owner)
            .order_by(ChatMessage.timestamp)
            .all()
        )
        return [
            (row.session_id, json.loads(row.meta_data)['notice'])
            for row in rows
            if row.meta_data and 'notice' in json.loads(row.meta_data)
        ]


def queued(owner='alice'):
    with core_database.SessionLocal() as db:
        return [
            (row.kind, row.title, row.chat, row.document, row.remote)
            for row in db.query(PhoneNotice).filter_by(owner=owner).order_by(PhoneNotice.created_at)
        ]


# Which runs speak up -----------------------------------------------------------


def test_on_the_pc_a_result_is_marked_for_the_phone_but_never_queued(monkeypatch, database):
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    answering(monkeypatch, ['Neu: Modell X ist da.'])
    item, _ = schedules.create('alice', plan(title='KI-Neuigkeiten'))
    assert run_once(item['id']) == 'Erledigt'
    [(chat, notice)] = marks()
    assert notice == {'kind': 'result', 'title': 'KI-Neuigkeiten'}
    assert chat == schedules.list_schedules('alice')[0]['session_id']
    assert queued() == [] and len(database) == 1  # the PC keeps its desktop notice


def test_on_the_phone_the_hinweis_setting_decides(monkeypatch, phone, database):
    answering(monkeypatch, ['Neu: Preis gesenkt.', 'Nichts Neues.', 'Nichts Neues.', 'Ergebnis'])
    news, _ = schedules.create('alice', plan(title='Preise', notify='new', only_new=True))
    assert run_once(news['id']) == 'Erledigt'
    # „Nur bei Neuem“: nothing new, no notice anywhere.
    assert run_once(news['id']) == 'Nichts Neues'
    always, _ = schedules.create('alice', plan(title='Wetter', notify='always', only_new=True))
    assert run_once(always['id']) == 'Nichts Neues'
    never, _ = schedules.create('alice', plan(title='Still', notify='never'))
    assert run_once(never['id']) == 'Erledigt'
    assert [(kind, title) for kind, title, *_ in queued()] == [('result', 'Preise'), ('nothing', 'Wetter')]
    assert [notice['kind'] for _, notice in marks()] == ['result', 'nothing']


def test_a_failed_run_speaks_up_on_this_phone_and_on_the_other_devices(monkeypatch, phone):
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {})
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: False)
    monkeypatch.setattr('myai.model_roles.resolve_role', lambda *args, **kwargs: None)
    item, _ = schedules.create('alice', plan(title='Kaputt', research='off'))
    assert run_once(item['id']).startswith('Fehler')
    [(kind, title, chat, document, remote)] = queued()
    assert (kind, title, document, remote) == ('error', 'Kaputt', '', False) and chat
    # The line in the automation's chat says why and carries the notice to the person's other devices.
    assert marks() == [(chat, {'kind': 'error', 'title': 'Kaputt'})]


def test_a_waiting_question_and_a_document_result_name_their_place(monkeypatch, phone):
    from myai.permission_ask import _hold

    answering(monkeypatch, ['Stand'])
    held_run, _ = schedules.create('alice', plan(title='Aufgaben'))
    original = schedules._run_task

    async def asks(app, item, session_id):
        _hold('Aufgabe „Zahnarzt“ anlegen')
        return await original(app, item, session_id)

    monkeypatch.setattr(schedules, '_run_task', asks)
    assert run_once(held_run['id']).startswith('Wartet auf deine Erlaubnis')
    monkeypatch.setattr(schedules, '_run_task', original)
    answering(monkeypatch, ['Erster Stand'])
    doc_run, _ = schedules.create('alice', plan(title='E-Autos', output='append'))
    assert run_once(doc_run['id']).startswith('Erledigt, im Dokument')
    document_id = schedules.list_schedules('alice')[1]['document_id']
    approval, result = queued()
    assert approval[:2] == ('approval', 'Aufgaben') and approval[3] == ''
    assert result[:2] == ('result', 'E-Autos') and result[3] == document_id
    shown = phone_notices.pending('alice')['notices']
    assert [item['open'] for item in shown] == ['document-' + document_id, 'chat-' + approval[2]]


def test_a_follow_up_without_reply_is_a_reply_notice(monkeypatch, phone):
    from myai.base.database import EmailAccount

    async def page(owner, account_id, filters, limit, continuation=None):
        return [], None

    async def covers(owner, account_id):
        return True

    monkeypatch.setattr('myai.mail_accounts.message_page', page)
    monkeypatch.setattr('myai.mail_followup._covers_all', covers)
    with core_database.SessionLocal() as db:
        db.add(EmailAccount(id='mail-' + '1' * 64, owner='alice', name='Privat', enabled=True))
        db.commit()
    schedules.create(
        'alice',
        schedules.definition(
            {
                'kind': 'reply_check',
                'title': 'Antwort von Anna',
                'sender': 'anna@example.org',
                'date': (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat(),
                'time': '09:00',
            },
            'Europe/Berlin',
        ),
    )
    [claimed] = claim_all(datetime.now(timezone.utc) + timedelta(days=8))
    assert 'keine Antwort' in asyncio.run(schedules.execute(None, claimed))
    [(_, notice)] = marks()
    assert notice == {'kind': 'reply', 'title': 'Antwort von Anna'}
    [shown] = phone_notices.pending('alice')['notices']
    # The sender's address stays in MyAI, never in the notice.
    assert shown['text'] == 'Nachfassen „Antwort von Anna“: Bitte nachsehen.' and 'anna' not in shown['text']


# What the Android shell gets ------------------------------------------------------


def _queue(owner, source, kind='result', title='Preise', chat='chat-1', *, age=timedelta(0), remote=False):
    with core_database.SessionLocal() as db:
        if chat and not db.get(Session, chat):
            db.add(Session(id=chat, owner=owner, name=title, endpoint_url='', model='', headers={}))
        phone_notices._queue(
            db,
            owner,
            source,
            {'kind': kind, 'title': title},
            chat=chat,
            remote=remote,
            created=phone_notices._now() - age,
        )
        db.commit()


def test_the_shell_gets_short_texts_one_group_per_chat_and_confirms_each_once(monkeypatch):
    monkeypatch.setattr('myai.assistant_name.name_for', lambda owner: 'Nova')
    _queue('alice', 'm1', age=timedelta(minutes=5))
    _queue('alice', 'm2', age=timedelta(minutes=2))
    _queue('alice', 'm3', 'approval', 'Aufgaben', 'chat-2', remote=True)
    _queue('bob', 'm4', title='Fremd', chat='chat-3')
    answer = phone_notices.pending('alice')
    assert answer['name'] == 'Nova' and answer['public'] == 'Nova hat etwas für dich.' and answer['wanted']
    question, newest, older = answer['notices']
    assert newest['text'] == older['text'] == '„Preise“ hat ein neues Ergebnis.'
    assert question['text'] == '„Aufgaben“ wartet auf deine Erlaubnis. Antworte auf deinem anderen Gerät.'
    assert newest['group'] == older['group'] != question['group']
    assert newest['open'] == 'chat-chat-1' and question['open'] == 'chat-chat-2'
    assert all(len(item['id']) == 32 for item in answer['notices'])
    # Bob cannot confirm Alice's notices; Alice's confirmation hides them for good.
    assert phone_notices.delivered('bob', [newest['id'], 'x' * 32]) == 0
    assert phone_notices.delivered('alice', [newest['id'], question['id'], older['id']]) == 3
    assert phone_notices.delivered('alice', [newest['id']]) == 0
    assert phone_notices.pending('alice')['notices'] == []
    assert [item['text'] for item in phone_notices.pending('bob')['notices']] == ['„Fremd“ hat ein neues Ergebnis.']


def test_old_notices_are_not_announced_and_go_after_a_week(monkeypatch):
    _queue('alice', 'old', age=phone_notices.FRESH + timedelta(minutes=1))
    _queue('alice', 'ancient', age=phone_notices.KEEP + timedelta(minutes=1))
    answer = phone_notices.pending('alice')
    assert answer['notices'] == [] and answer['wanted'] is False
    with core_database.SessionLocal() as db:
        assert db.query(PhoneNotice).count() == 1  # the week-old one is gone


def test_wanted_follows_the_automations_here(monkeypatch):
    assert phone_notices.pending('alice')['wanted'] is False
    item, _ = schedules.create('alice', plan(title='Still', notify='never'))
    assert phone_notices.pending('alice')['wanted'] is False
    schedules.create('alice', plan(title='Laut', notify='new'))
    assert phone_notices.pending('alice')['wanted'] is True


def test_a_gone_chat_or_document_opens_mymai_without_a_place():
    _queue('alice', 'm1', chat='')
    [shown] = phone_notices.pending('alice')['notices']
    assert shown['open'] == ''
    with core_database.SessionLocal() as db:
        db.add(Session(id='chat-9', owner='alice', name='x', endpoint_url='', model='', headers={}))
        db.add(Document(id='doc-1', owner='alice', title='Weg', current_content='', is_active=False))
        phone_notices._queue(
            db,
            'alice',
            'm9',
            {'kind': 'result', 'title': 'x', 'document': 'doc-1'},
            chat='chat-9',
            remote=False,
            created=phone_notices._now(),
        )
        db.commit()
    assert phone_notices.pending('alice')['notices'][0]['open'] == 'chat-chat-9'


def test_routes_answer_only_the_signed_in_person(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(phone_notices.router)
    app.dependency_overrides[phone_notices._owner] = lambda: 'alice'
    _queue('alice', 'm1')
    client = TestClient(app)
    [shown] = client.get('/api/myai/assistant/phone-notices').json()['notices']
    assert client.post('/api/myai/assistant/phone-notices/delivered', json={'ids': [shown['id']]}).json() == {
        'delivered': 1
    }
    with core_database.SessionLocal() as db:
        db.query(PhoneNotice).update({'seen_at': phone_notices._now()})
        db.commit()
    assert client.get('/api/myai/assistant/phone-notices').json()['withdraw'] == [
        {'id': shown['id'], 'group': shown['group']}
    ]
    client.post('/api/myai/assistant/phone-notices/delivered', json={'ids': [], 'withdrawn': [shown['id']]})
    assert client.get('/api/myai/assistant/phone-notices').json()['withdraw'] == []
    assert client.post('/api/myai/assistant/phone-notices/delivered', json={'ids': ['a'] * 11}).status_code == 422
    assert client.post('/api/myai/assistant/phone-notices/delivered', json={'ids': [], 'x': 1}).status_code == 422


def test_the_mark_is_checked():
    assert phone_notices.check({'kind': 'result', 'title': 'Preise'}) == {'kind': 'result', 'title': 'Preise'}
    for bad in (
        {'kind': 'result'},
        {'kind': 'other', 'title': 'x'},
        {'kind': 'result', 'title': ' '},
        {'kind': 'result', 'title': 'x' * 121},
        {'kind': 'result', 'title': 'a\nb'},
        {'kind': 'result', 'title': 'x', 'text': 'Inhalt'},
        {'kind': 'result', 'title': 'x', 'document': '../x'},
        {'kind': 'result', 'title': 'x', 'seen': False},
        'result',
    ):
        with pytest.raises(ValueError):
            phone_notices.check(bad)
    assert phone_notices.mark_for('result', '  Sehr   lang ' + 'x' * 200)['title'] == ('Sehr lang ' + 'x' * 200)[:120]


# The mark in the device sync ----------------------------------------------------------


def _record(notice, *, minutes_ago=1, chat='auto-chat'):
    sent = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    asked, sent = (sent - timedelta(seconds=30)).isoformat(), sent.isoformat()
    return {
        'id': chat,
        'kind': 'chat',
        'values': {
            'name': 'Preise',
            'model': '',
            'folder': None,
            'mode': None,
            'archived': False,
            'is_important': False,
            'created_at': asked,
            'last_message_at': sent,
            'total_input_tokens': 0,
            'total_output_tokens': 0,
            'messages': [
                {
                    'id': chat + '-ask',
                    'role': 'user',
                    'content': 'Geplanter Auftrag',
                    'metadata': {},
                    'timestamp': asked,
                },
                {
                    'id': chat + '-answer',
                    'role': 'assistant',
                    'content': 'Neu: Preis gesenkt.',
                    'metadata': {'notice': notice},
                    'timestamp': sent,
                },
            ],
        },
    }


def test_the_mark_needs_protocol_27():
    record = _record({'kind': 'result', 'title': 'Preise'})
    assert records.normalize(record)['values']['messages'][1]['metadata'] == {
        'notice': {'kind': 'result', 'title': 'Preise'}
    }
    with pytest.raises(ValueError):
        records.normalize(_record({'kind': 'result', 'title': 'Preise', 'text': 'Geheim'}))


def _apply(record, owner='alice', existing=None):
    with core_database.SessionLocal() as db:
        assert records.apply_change(db, owner, existing, record)
        db.commit()


def test_a_marked_answer_from_the_pc_is_queued_once_and_only_on_the_phone(monkeypatch, phone):
    record = _record({'kind': 'result', 'title': 'Preise'})
    monkeypatch.delenv('MYAI_RUNTIME')
    _apply(record, owner='pc-person')
    assert queued('pc-person') == []
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    record = _record({'kind': 'result', 'title': 'Preise'}, chat='auto-chat-2')
    _apply(record)
    assert queued() == [('result', 'Preise', 'auto-chat-2', '', True)]
    # The same chat again, now with one more line: the known answer adds nothing.
    longer = json.loads(json.dumps(record))
    later = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    longer['values']['messages'].append({**longer['values']['messages'][0], 'id': 'later', 'timestamp': later})
    longer['values']['last_message_at'] = later
    _apply(longer, existing=record)
    assert len(queued()) == 1
    # The phone's own answer coming back from the PC is known as well.
    with core_database.SessionLocal() as db:
        assert db.query(PhoneNotice).count() == 1


def test_an_old_result_from_the_first_pairing_is_not_announced(phone):
    _apply(_record({'kind': 'result', 'title': 'Preise'}, minutes_ago=13 * 60))
    assert queued() == []


def _automation_chat(device, notice):
    sent = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    with device['sessions'].begin() as db:
        db.add(Session(id='pc-automation', owner=device['owner'], name='Preise', model='', endpoint_url='', headers={}))
        db.flush()
        db.add(ChatMessage(id='pc-ask', session_id='pc-automation', role='user', content='Auftrag', timestamp=sent))
        db.add(
            ChatMessage(
                id='pc-answer',
                session_id='pc-automation',
                role='assistant',
                content='Neu: Preis gesenkt.',
                timestamp=sent,
                meta_data=json.dumps({'notice': notice}),
            )
        )


def _notices(device):
    with device['sessions']() as db:
        return [(row.kind, row.title, row.chat, row.remote) for row in db.query(PhoneNotice)]


def test_two_devices_carry_the_mark_with_the_existing_sync(devices, monkeypatch, phone):
    phone_device, desktop = devices
    _automation_chat(desktop, {'kind': 'result', 'title': 'Preise'})
    _exchange(devices, {}, monkeypatch)
    assert _notices(phone_device) == [('result', 'Preise', 'pc-automation', True)]
    assert _notices(desktop) == []
    # Synced again: still one notice.
    _exchange(devices, {}, monkeypatch, paired=True)
    assert len(_notices(phone_device)) == 1


def test_a_mark_that_comes_after_its_message_still_speaks_up_once(phone):
    """The sync may carry the answer before the run marked it."""
    marked = _record({'kind': 'result', 'title': 'Preise'}, chat='late-mark')
    plain = json.loads(json.dumps(marked))
    plain['values']['messages'][1]['metadata'] = {}
    _apply(plain)
    assert queued() == []
    _apply(marked, existing=plain)
    assert queued() == [('result', 'Preise', 'late-mark', '', True)]
    # The mark changing again (read elsewhere, see below) adds nothing.
    seen = json.loads(json.dumps(marked))
    seen['values']['messages'][1]['metadata']['notice']['seen'] = True
    _apply(seen, existing=marked)
    assert len(queued()) == 1


# Read once, gone everywhere -----------------------------------------------------------


def test_opening_the_chat_reads_its_notices_and_the_shell_takes_back_a_shown_one(monkeypatch, phone):
    answering(monkeypatch, ['Neu: Preis gesenkt.'])
    item, _ = schedules.create('alice', plan(title='Preise'))
    run_once(item['id'])
    chat = schedules.list_schedules('alice')[0]['session_id']
    [shown] = phone_notices.pending('alice')['notices']
    phone_notices.delivered('alice', [shown['id']])
    phone_notices.opened('alice', chat)
    answer = phone_notices.pending('alice')
    assert answer['notices'] == [] and answer['withdraw'] == [{'id': shown['id'], 'group': shown['group']}]
    phone_notices.delivered('alice', [], [shown['id']])
    assert phone_notices.pending('alice')['withdraw'] == []
    # This device ran it: the mark says read, for the owner's other devices.
    assert [notice for _, notice in marks()] == [{'kind': 'result', 'title': 'Preise', 'seen': True}]


def test_a_chat_that_did_not_run_here_stays_untouched(monkeypatch):
    """Only the device that ran the automation writes into its chat: no second writer, no sync conflict."""
    _apply(_record({'kind': 'result', 'title': 'Preise'}, chat='from-pc'))
    phone_notices.opened('alice', 'from-pc')
    assert [notice for _, notice in marks()] == [{'kind': 'result', 'title': 'Preise'}]


def test_read_on_the_pc_before_the_phone_got_it_is_never_shown(phone):
    _apply(_record({'kind': 'result', 'title': 'Preise', 'seen': True}, chat='read-on-pc'))
    answer = phone_notices.pending('alice')
    assert answer['notices'] == [] and answer['withdraw'] == [] and queued() == []


def test_read_on_the_pc_takes_the_notice_back_on_the_phone(devices, monkeypatch, phone):
    from myai.schedules import Schedule

    phone_device, desktop = devices
    _automation_chat(desktop, {'kind': 'result', 'title': 'Preise'})
    with desktop['sessions'].begin() as db:
        db.add(
            Schedule(
                id='pc-plan',
                owner='desktop',
                title='Preise',
                kind='task',
                repeat='daily',
                local_time='08:00',
                timezone_name='Europe/Berlin',
                created_at=datetime.now(),
                session_id='pc-automation',
            )
        )
    _exchange(devices, {}, monkeypatch)
    monkeypatch.setattr(core_database, 'SessionLocal', phone_device['sessions'])
    [shown] = phone_notices.pending('phone')['notices']
    phone_notices.delivered('phone', [shown['id']])
    # The person reads the result on the PC; the next sync tells the phone.
    monkeypatch.setattr(core_database, 'SessionLocal', desktop['sessions'])
    phone_notices.opened('desktop', 'pc-automation')
    _exchange(devices, {}, monkeypatch, paired=True)
    monkeypatch.setattr(core_database, 'SessionLocal', phone_device['sessions'])
    assert phone_notices.pending('phone')['withdraw'] == [{'id': shown['id'], 'group': shown['group']}]


def test_opening_a_chat_looks_up_the_tables_once_and_skips_quietly_without_them(monkeypatch, tmp_path, caplog):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import myai.phone_notices as module

    looked = []
    original = module.inspect
    monkeypatch.setattr(module, 'inspect', lambda bind: looked.append(bind) or original(bind))
    for _ in range(3):
        phone_notices.opened('alice', 'chat-1')
    assert len(looked) == 1
    # A profile without the automation tables: nothing happens, no warning, no traceback.
    bare = create_engine(f'sqlite:///{tmp_path / "bare.sqlite"}')
    with bare.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE unrelated (id INTEGER)')
    monkeypatch.setattr(core_database, 'SessionLocal', sessionmaker(bind=bare))
    with caplog.at_level('DEBUG'):
        phone_notices.opened('alice', 'chat-1')
        phone_notices.opened('alice', 'chat-1')
    assert len(looked) == 2 and not [record for record in caplog.records if record.levelno >= 30]
    bare.dispose()


def test_an_automation_chat_with_its_feedback_tag_still_syncs():
    """The tag under a result („Passt so“ / „Bitte anders“) stays on the device that runs the automation."""
    record = _record({'kind': 'result', 'title': 'Preise'}, chat='tagged')
    _apply(record)
    with core_database.SessionLocal() as db:
        row = db.get(ChatMessage, 'tagged-answer')
        meta = json.loads(row.meta_data)
        meta['automation'] = {'id': 'plan-1', 'title': 'Preise', 'feedback': 'good'}
        row.meta_data = json.dumps(meta)
        db.commit()
        exported, blocked = records.export_with_blocked(db, 'alice', limit=10)
    assert blocked == [] and exported[0]['values']['messages'][1]['metadata'] == {
        'notice': {'kind': 'result', 'title': 'Preise'}
    }


def test_the_automation_tag_stays_on_its_device_through_the_sync(devices, monkeypatch):
    """The phone changes the answer (here: edited); the PC keeps its tag and the person's feedback."""
    phone_device, desktop = devices
    tag = {'id': 'pc-plan', 'title': 'Preise', 'feedback': 'good'}
    _automation_chat(desktop, {'kind': 'result', 'title': 'Preise'})
    with desktop['sessions'].begin() as db:
        row = db.get(ChatMessage, 'pc-answer')
        row.meta_data = json.dumps({**json.loads(row.meta_data), 'automation': tag})
    _exchange(devices, {}, monkeypatch)
    with phone_device['sessions'].begin() as db:
        row = db.get(ChatMessage, 'pc-answer')
        meta = json.loads(row.meta_data)
        assert 'automation' not in meta  # the tag never left the PC
        row.content = 'Neu: Preis gesenkt (am Handy berichtigt).'
        row.meta_data = json.dumps({**meta, 'edited': True})
    _exchange(devices, {}, monkeypatch, paired=True)
    with desktop['sessions']() as db:
        row = db.get(ChatMessage, 'pc-answer')
        meta = json.loads(row.meta_data)
    assert row.content == 'Neu: Preis gesenkt (am Handy berichtigt).' and meta['edited'] is True
    assert meta['automation'] == tag and meta['notice'] == {'kind': 'result', 'title': 'Preise'}
    # Nothing is left to exchange: the tag does not make the PC's copy look different.
    _exchange(devices, {}, monkeypatch, paired=True)
    with desktop['sessions']() as db:
        assert json.loads(db.get(ChatMessage, 'pc-answer').meta_data)['automation'] == tag


# Quiet hours (Phase 7 B) -------------------------------------------------------------------


def _clock(monkeypatch, text):
    """MyAI's clock at this local time in Berlin."""
    from zoneinfo import ZoneInfo

    now = datetime.fromisoformat(text).replace(tzinfo=ZoneInfo('Europe/Berlin')).astimezone(timezone.utc)
    monkeypatch.setattr(phone_notices, '_now', lambda: now.replace(tzinfo=None))
    return now.replace(tzinfo=None)


@pytest.mark.parametrize(
    'hours, quiet, loud',
    [
        (('22:00', '07:00'), ['2026-12-21T22:00', '2026-12-22T06:59'], ['2026-12-21T21:59', '2026-12-22T07:00']),
        (('12:00', '14:00'), ['2026-12-21T12:30'], ['2026-12-21T11:59', '2026-12-21T14:00', '2026-12-21T23:00']),
        # The night of the clock change: 02:30 does not exist on 28.3.2027, the window ends right after the gap.
        (('22:00', '02:30'), ['2027-03-28T01:59'], ['2027-03-28T03:00']),
    ],
)
def test_the_quiet_window_follows_the_persons_clock(monkeypatch, hours, quiet, loud):
    phone_notices.set_quiet_hours('alice', *hours, 'Europe/Berlin')
    with core_database.SessionLocal() as db:
        for text in quiet:
            assert phone_notices.quiet_since(db, 'alice', _clock(monkeypatch, text)), text
        for text in loud:
            assert phone_notices.quiet_since(db, 'alice', _clock(monkeypatch, text)) is None, text
        assert phone_notices.quiet_since(db, 'bob') is None


def test_the_phone_waits_for_the_end_of_the_quiet_hours(monkeypatch, phone):
    phone_notices.set_quiet_hours('alice', '19:00', '09:00', 'Europe/Berlin')
    _clock(monkeypatch, '2026-12-21T19:05')
    _queue('alice', 'm1')
    _queue('bob', 'm2')
    assert phone_notices.pending('alice')['notices'] == [] and len(phone_notices.pending('bob')['notices']) == 1
    _clock(monkeypatch, '2026-12-22T08:59')
    assert phone_notices.pending('alice')['notices'] == []
    # Fourteen hours later, and still not too old: it waited because the person wanted it to.
    _clock(monkeypatch, '2026-12-22T09:01')
    [notice] = phone_notices.pending('alice')['notices']
    assert notice['text'] == '„Preise“ hat ein neues Ergebnis.'
    # Read meanwhile: nothing to tell.
    phone_notices.opened('alice', 'chat-1')
    assert phone_notices.pending('alice')['notices'] == []


@pytest.mark.parametrize('read', [False, True])
def test_the_desktop_notice_comes_once_after_the_quiet_hours_unless_all_is_read(monkeypatch, database, read):
    from myai import run_completion

    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    now = datetime.now(timezone.utc)
    start, end = (now - timedelta(hours=1)).strftime('%H:%M'), (now + timedelta(hours=1)).strftime('%H:%M')
    phone_notices.set_quiet_hours('alice', start, end, 'UTC')
    answering(monkeypatch, ['Eins', 'Zwei'])
    first, _ = schedules.create('alice', plan(title='Eins'))
    second, _ = schedules.create('alice', plan(title='Zwei'))
    # The results are made as always, only the notice waits; the mark for the other devices goes along at once.
    assert run_once(first['id']) == run_once(second['id']) == 'Erledigt'
    asyncio.run(run_completion.tell_waiting())
    assert database == [] and len(marks()) == 2
    for item in schedules.list_schedules('alice') if read else ():
        phone_notices.opened('alice', item['session_id'])
    later = phone_notices._now() + timedelta(hours=2)
    monkeypatch.setattr(phone_notices, '_now', lambda: later)
    asyncio.run(run_completion.tell_waiting())
    asyncio.run(run_completion.tell_waiting())
    assert [notice['schedule'] for notice in database] == ([] if read else [True])
