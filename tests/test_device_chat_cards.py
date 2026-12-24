"""N1 a: Chats mit Karten gleichen sich ab."""

import copy
import json
import time
from datetime import datetime, timedelta

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401
from myai.action_log import chat_log
from myai.app import device_chat_cards as cards
from myai.app import device_chat_export as chat_export
from myai.app import device_chat_metadata as chat_metadata
from myai.app import device_chat_normalize as chat_normalize
from myai.app import device_chat_records as records
import myai.assistant as assistant
from assistant_patch import patch_assistant
from myai import action_log, chat_versions
from myai.base import database as core_database
from myai.base.database import ChatMessage, ChatMessageVersion, Session
from myai.filemaker import tool as filemaker
from myai.engine.tools.calendar import _calendar_chat_cards, _calendar_chat_row

SID = 'cards-chat'
START = datetime(2026, 12, 1, 9, 0, 0)


def patch_file_chat(monkeypatch, device):
    """The chat's file tool works on this device's data."""
    monkeypatch.setattr(core_database, 'SessionLocal', device['sessions'])
    monkeypatch.setattr(action_log, 'SessionLocal', device['sessions'])


def _event(tool, card=None, **extra):
    event = {
        'round': 1,
        'tool': tool,
        'desc': tool,
        'command': '{"action":"list"}',
        'output': 'Erledigt.',
        'exit_code': 0,
        'status': 'completed',
        **extra,
    }
    if card is not None:
        event['chat_cards'] = card
    return event


def _todo_card():
    return {'kind': 'todo', 'ids': ['note-1', 'note-2']}


def _calendar_card():
    row = _calendar_chat_row(
        {
            'uid': 'termin-1',
            'summary': 'Zahnarzt',
            'dtstart': '2026-12-03T09:00:00',
            'dtend': '2026-12-03T09:30:00',
            'location': 'Praxis am Markt',
            'calendar': 'Privat',
            'source': 'local',
        },
        action='list',
        status='found',
    )
    return _calendar_chat_cards([row])


def _mail_card():
    return {
        'kind': 'mail',
        'accounts': ['konto-1'],
        'filters': {'query': 'Rechnung', 'sender': '', 'folder': 'INBOX', 'unread': False, 'since': ''},
        'limit': 10,
    }


def _literature_card():
    work = {
        'id': 'W123',
        'title': 'Fasten und Schlaf',
        'authors': ['A. Muster', 'B. Beispiel'],
        'year': 2024,
        'journal': 'Schlafforschung',
        'cited_by': 12,
        'doi': '10.1234/fasten',
        'free_url': 'https://example.org/fasten.pdf',
        'url': 'https://openalex.org/W123',
        'preprint': False,
    }
    return {'kind': 'literature', 'works': [work], 'total': 1}


def _answer_metadata(number=0):
    """One answer with all four kinds of card, an undo link and the personality that answered."""
    todo = _event('manage_todos', _todo_card(), myai_log=chat_log('log-%d' % number, 'Aufgabe angelegt', 'note-1'))
    return {
        'tool_events': [
            todo,
            _event('manage_calendar', _calendar_card()),
            _event('manage_mail', _mail_card(), command='{"action":"search"}'),
            _event('search_literature', _literature_card(), command='{"query":"Fasten"}'),
        ],
        'round_texts': ['', 'Hier ist alles zusammen.'],
        'persona_name': 'Mia',
    }


def _wire(metadata):
    """What the record carries: the undo link stays on its device."""
    carried = copy.deepcopy(metadata)
    cards.strip_local(carried)
    return carried


def _chat(device, *, messages=2, with_cards=1):
    with device['sessions'].begin() as db:
        db.add(
            Session(
                id=SID,
                owner=device['owner'],
                name='Woche planen',
                model='synthetic',
                endpoint_url='',
                headers={},
                mode='chat',
                created_at=START,
                last_message_at=START,
            )
        )
        cards_left = with_cards
        for number in range(messages):
            role = 'user' if number % 2 == 0 else 'assistant'
            metadata = None
            if role == 'assistant' and cards_left:
                metadata = _answer_metadata(number)
                cards_left -= 1
            db.add(
                ChatMessage(
                    id='m%04d' % number,
                    session_id=SID,
                    role=role,
                    content=f'Frage {number}: Was steht diese Woche an?'
                    if role == 'user'
                    else 'Hier ist alles zusammen.',
                    meta_data=json.dumps(metadata) if metadata else None,
                    timestamp=START + timedelta(seconds=number),
                )
            )


def _stored(device, message_id):
    with device['sessions']() as db:
        row = db.get(ChatMessage, message_id)
        return None if row is None else json.loads(row.meta_data) if row.meta_data else {}


def _record(metadata):
    return {
        'id': SID,
        'kind': 'chat',
        'values': {
            'name': 'Woche planen',
            'model': 'synthetic',
            'folder': None,
            'mode': 'chat',
            'archived': False,
            'is_important': False,
            'created_at': START.isoformat(),
            'last_message_at': START.isoformat(),
            'total_input_tokens': 0,
            'total_output_tokens': 0,
            'messages': [
                {
                    'id': 'q',
                    'role': 'user',
                    'content': 'Was steht an?',
                    'metadata': {},
                    'timestamp': START.isoformat(),
                },
                {
                    'id': 'a',
                    'role': 'assistant',
                    'content': 'Hier ist alles zusammen.',
                    'metadata': metadata,
                    'timestamp': (START + timedelta(seconds=1)).isoformat(),
                },
            ],
        },
    }


def test_a_chat_with_cards_is_portable():
    record = _record(_wire(_answer_metadata()))
    assert records.normalize(record)['values']['messages'][1]['metadata'] == (_wire(_answer_metadata()))


def _broken(change):
    metadata = _wire(_answer_metadata())
    change(metadata)
    return _record(metadata)


@pytest.mark.parametrize(
    'change',
    [
        lambda m: m['tool_events'][0]['chat_cards'].update(kind='unbekannt'),
        lambda m: m['tool_events'][0]['chat_cards'].update(ids=['x'] * 300),
        lambda m: m['tool_events'][3]['chat_cards']['works'][0].update(free_url='javascript:alert(1)'),
        lambda m: m['tool_events'][3]['chat_cards']['works'][0].update(title='x' * (cards.MAX_TEXT + 1)),
        lambda m: m['tool_events'][3]['chat_cards']['works'][0].update(title='/api/uploads/geheim.pdf'),
        lambda m: m['tool_events'][2]['chat_cards'].update(filters={'a': {'b': {'c': {'d': {'e': {'f': 1}}}}}}),
        lambda m: m['tool_events'][2]['chat_cards'].update(limit=float('nan')),
        lambda m: m['tool_events'][0].update(mail_draft={'to': ['x@example.org']}),
        lambda m: m.update(persona_name='x' * 101),
        lambda m: m.update(unbekannt=True),
    ],
)
def test_cards_are_checked_strictly(change):
    with pytest.raises(ValueError):
        records.normalize(_broken(change))


def test_the_call_and_result_of_a_step_travel_with_the_answer_and_are_checked():
    """The model history of both devices is built from them (assistant_model_context._earlier_steps)."""
    metadata = _wire(_answer_metadata())
    metadata['tool_events'][1].update(call='{"action":"list_events"}', result='Termine: keine', guard=True)
    assert records.normalize(_record(copy.deepcopy(metadata)))['values']['messages'][1]['metadata'] == metadata
    for change in (
        lambda m: m['tool_events'][1].update(guard=False),
        lambda m: m['tool_events'][1].update(call=['x']),
        lambda m: m['tool_events'][1].update(result='x' * 32_001),
        lambda m: m['tool_events'][1].update(call='x'),
        lambda m: m['tool_events'][1].update(call=json.dumps({'text': 'x' * 16_000})),
        lambda m: m['tool_events'][1].update(call_id='zu-lang-oder-falsch'),
        lambda m: m['tool_events'][1].update(said='x' * 16_001),
        # The result of a foreign tool comes guarded, or it is not taken.
        lambda m: (
            m['tool_events'][1].update(tool='manage_documents', desc='manage_documents'),
            m['tool_events'][1].pop('guard'),
        ),
    ):
        broken = copy.deepcopy(metadata)
        change(broken)
        with pytest.raises(ValueError):
            records.normalize(_record(broken))


def test_angle_brackets_and_a_long_mail_draft_are_text():
    """No card is ever shown as HTML: „<Ihr Name>“ in a draft or „<b>“ in a title is plain text. A mail draft may
    have 20 000 characters (mail_tool._draft), umlauts and all."""
    metadata = _wire(_answer_metadata())
    metadata['tool_events'][3]['chat_cards']['works'][0]['title'] = 'Wenn a < b und <b>c</b> > d'
    metadata['tool_events'][2]['mail_draft'] = {
        'to': 'anna@example.org',
        'subject': 'Termin',
        'body': 'Liebe Anna,\n' + 'ä' * 19_900 + '\nViele Grüße\n<Ihr Name>',
    }
    stored = records.normalize(_record(metadata))
    assert stored['values']['messages'][1]['metadata'] == metadata


def test_a_card_that_does_not_pass_stays_back_and_the_chat_goes(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone)
    with phone['sessions'].begin() as db:
        row = db.get(ChatMessage, 'm0001')
        metadata = json.loads(row.meta_data)
        metadata['tool_events'][0]['chat_cards']['kind'] = 'unbekannt'
        metadata['persona_name'] = 'x' * 200
        row.meta_data = json.dumps(metadata)
    _exchange(devices, {}, monkeypatch)
    expected = _wire(_answer_metadata(1))
    del expected['tool_events'][0]['chat_cards'], expected['persona_name']
    assert _stored(desktop, 'm0001') == expected
    # The other device moves the answer; the phone keeps its own card, the one that did not pass, too.
    patch_assistant(monkeypatch, 'SessionLocal', desktop['sessions'])
    started = chat_versions.start('desktop', SID, 'm0000')
    with desktop['sessions'].begin() as db:
        db.add(ChatMessage(id='neu', session_id=SID, role='user', content='Anders', timestamp=START + timedelta(1)))
    assert chat_versions.undo('desktop', started) is False
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _anywhere(phone, 'm0001') == metadata


def test_two_devices_carry_the_cards_and_keep_the_undo_link_on_its_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone)
    _exchange(devices, {}, monkeypatch)
    assert _stored(desktop, 'm0001') == _wire(_answer_metadata(1))
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Woche am Desktop geplant'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    with phone['sessions']() as db:
        assert db.get(Session, SID).name == 'Woche am Desktop geplant'
    # The phone keeps its own „Rückgängig“.
    assert _stored(phone, 'm0001') == _answer_metadata(1)


def test_what_the_model_thought_and_cost_stays_on_its_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    local = {'thinking': 'Erst das Wetter prüfen.', 'cost': {'usd': 0.02, 'requests': 3}}
    _chat(phone)
    with phone['sessions'].begin() as db:
        row = db.get(ChatMessage, 'm0001')
        row.meta_data = json.dumps({**_answer_metadata(1), **local})
    _exchange(devices, {}, monkeypatch)
    assert _stored(desktop, 'm0001') == _wire(_answer_metadata(1))
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Am Desktop umbenannt'
        row = db.get(ChatMessage, 'm0001')
        row.content += ' Ergänzt.'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _stored(phone, 'm0001') == {**_answer_metadata(1), **local}


def test_a_chat_syncs_whatever_a_question_took_along(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone)
    skill = {'type': 'skill', 'id': 'einkauf', 'name': 'einkauf', 'own': True}
    memories = [{'type': 'memory', 'id': f'm{i}', 'name': 'Erinnerung'} for i in range(100)]
    receipt = [skill, *memories]
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0000').meta_data = json.dumps({'context_receipt': receipt})
    _exchange(devices, {}, monkeypatch)
    assert _stored(desktop, 'm0000')['context_receipt'] == memories[: cards.MAX_RECEIPTS]
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Am Desktop umbenannt'
        db.get(ChatMessage, 'm0000').content += ' Ergänzt.'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _stored(phone, 'm0000')['context_receipt'] == receipt


@pytest.mark.parametrize(
    'receipt',
    [
        {'type': 'calendar', 'id': 'termin'},
        {'type': 'note', 'id': 'zettel'},
        {'type': 'skill', 'id': 'gelernt', 'name': 'gelernt'},
    ],
)
def test_a_question_with_what_others_may_have_written_never_travels_without_its_mark(devices, monkeypatch, receipt):  # noqa: F811
    from myai.web_addresses import only_own_words

    phone, desktop = devices
    _chat(phone)
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0000').meta_data = json.dumps({'context_receipt': [receipt]})
    assert not only_own_words([{'role': 'user', 'content': 'x', 'metadata': {'context_receipt': [receipt]}}], [], 'x')
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions']() as db:
        assert db.get(Session, SID) is None  # the chat stays here, as a whole
    with phone['sessions']() as db:
        assert json.loads(db.get(ChatMessage, 'm0000').meta_data) == {'context_receipt': [receipt]}


def test_contacts_and_photo_searches_stay_on_their_device(devices, monkeypatch):  # noqa: F811
    """„Welche Nummer hat Anna?“ and „/fotos …“: the chat travels, the names and search words do not."""
    phone, desktop = devices
    own = _answer_metadata(1)
    own['tool_events'] += [
        _event('manage_contacts', command='{"action":"find","name":"Anna"}'),
        _event('search_photos', {'kind': 'photos', 'query': 'Hund'}, command='{"query":"Hund"}'),
    ]
    only = {'tool_events': own['tool_events'][-2:], 'round_texts': ['', 'Da sind sie.']}
    search = {'photo_search': {'query': 'Urlaub am See'}}
    _chat(phone, messages=6)
    with phone['sessions'].begin() as db:
        for identifier, metadata in (('m0001', own), ('m0003', only), ('m0005', search)):
            db.get(ChatMessage, identifier).meta_data = json.dumps(metadata)
    _exchange(devices, {}, monkeypatch)
    assert [event['tool'] for event in _stored(desktop, 'm0001')['tool_events']] == [
        'manage_todos',
        'manage_calendar',
        'manage_mail',
        'search_literature',
    ]
    assert _stored(desktop, 'm0003') == {} and _stored(desktop, 'm0005') == {}
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Am Desktop umbenannt'
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert [_stored(phone, key) for key in ('m0001', 'm0003', 'm0005')] == [own, only, search]


def _anywhere(device, message_id):
    """The stored metadata of a message, shown or in a stored version."""
    with device['sessions']() as db:
        row = db.get(ChatMessage, message_id)
        if row is not None:
            return json.loads(row.meta_data) if row.meta_data else {}
        for version in db.query(ChatMessageVersion).filter_by(session_id=SID):
            for item in chat_versions.stored_messages(version.messages):
                if item['id'] == message_id:
                    return json.loads(item['metadata']) if item['metadata'] else {}


def test_a_message_moved_on_the_other_device_keeps_what_that_device_cannot_carry(devices, monkeypatch):  # noqa: F811
    """The other device edits the question: the answer with its cards moves into a stored version and back.
    What a device cannot carry, the cards and the „Rückgängig“ of this device, stays here."""
    phone, desktop = devices
    _chat(phone)
    _exchange(devices, {}, monkeypatch)
    patch_assistant(monkeypatch, 'SessionLocal', desktop['sessions'])
    started = chat_versions.start('desktop', SID, 'm0000')
    with desktop['sessions'].begin() as db:
        for number, role in enumerate(('user', 'assistant')):
            db.add(
                ChatMessage(
                    id=f'neu{number}',
                    session_id=SID,
                    role=role,
                    content='Anders gefragt' if role == 'user' else 'Anders geantwortet',
                    timestamp=START + timedelta(seconds=10 + number),
                )
            )
    assert chat_versions.undo('desktop', started) is False
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    with phone['sessions']() as db:
        assert db.get(ChatMessage, 'm0001') is None
    assert _anywhere(phone, 'm0001') == _answer_metadata(1)
    # Back to the first version on the other device: the answer is shown again here, with everything.
    with desktop['sessions']() as db:
        (stored,) = db.query(ChatMessageVersion.id).filter_by(session_id=SID).all()
    chat_versions.show('desktop', SID, stored.id)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _stored(phone, 'm0001') == _answer_metadata(1)


def _plan():
    return {
        'kind': 'literature_plan',
        'id': 'a' * 32,
        'state': 'ready',
        'original': 'Hilft Fasten dem Gedächtnis?',
        'question': 'Hilft Fasten dem Gedächtnis?',
        'year_from': None,
        'year_to': None,
        'language': 'de',
        'minutes': 3,
        'cost': 'estimate',
        'euros': 1.2,
        'confirm': True,
        'model_tag': 'synthetic',
    }


def _planned(device):
    planned = {'tool_events': [_event('search_literature', _plan(), command='')]}
    with device['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps(planned)
    return planned


def test_a_literature_plan_shows_on_the_other_device_without_its_start(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone, with_cards=0)
    plan, planned = _plan(), _planned(phone)
    _exchange(devices, {}, monkeypatch)
    # The other device shows the plan; its receipt says it was planned elsewhere. The phone keeps its start.
    arrived = _stored(desktop, 'm0001')
    assert arrived['tool_events'][0]['chat_cards'] == plan and arrived['tool_events'][0]['elsewhere'] is True
    assert _stored(phone, 'm0001') == planned
    # The mark stays on its device: the next sync agrees and changes nothing on the phone.
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    assert _stored(phone, 'm0001') == planned and _stored(desktop, 'm0001') == arrived


def test_a_plan_gets_its_mark_also_when_it_arrives_later_or_changed(devices, monkeypatch):  # noqa: F811
    """The answer came first to a device without the plan; later it gets the plan:
    it starts only where it was planned. The same when the planning device changes the receipt later."""
    phone, desktop = devices
    _chat(phone, with_cards=0)
    _exchange(devices, {}, monkeypatch)
    planned = _planned(phone)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _stored(desktop, 'm0001')['tool_events'][0]['elsewhere'] is True
    assert _stored(phone, 'm0001') == planned
    # The phone changes the receipt (its plan, a new estimate): on the desktop it still starts only on the phone.
    planned['tool_events'][0]['chat_cards']['minutes'] = 5
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps(planned)
    _exchange(devices, {}, monkeypatch, paired=True)
    arrived = _stored(desktop, 'm0001')['tool_events'][0]
    assert arrived['chat_cards']['minutes'] == 5 and arrived['elsewhere'] is True
    assert _stored(phone, 'm0001') == planned


@pytest.mark.parametrize(
    'changed', [{'question': 'Hilft Fasten beim Abnehmen?'}, {'confirm': False}, {'euros': 0.01}, {}]
)
def test_only_the_very_same_plan_stays_startable_here(changed):
    """A peer may send this device's plan id with another question, cost or without the question over 1 €."""
    own = {'tool_events': [_event('search_literature', _plan(), command='')]}
    incoming = {'tool_events': [_event('search_literature', {**_plan(), **changed}, command='')]}
    event = cards.arrived(incoming, own)['tool_events'][0]
    assert event.get('elsewhere') is (True if changed else None)


SEARCHES = {'subtopics': ['Merkfähigkeit'], 'searches': [{'kind': 'core', 'query': 'fasting AND memory'}]}


def test_what_a_plan_searches_for_travels_and_no_device_loses_any(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone, with_cards=0)
    planned = {'tool_events': [_event('search_literature', {**_plan(), **SEARCHES}, command='')]}
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps(planned)
    _exchange(devices, {}, monkeypatch)
    # The desktop writes the message again: the phone's own plan keeps its fields and its start.
    with desktop['sessions'].begin() as db:
        row = db.get(ChatMessage, 'm0001')
        row.content += ' Nachtrag.'
        again = json.loads(row.meta_data)
        again['tool_events'].append(_event('search_literature', command='später'))
        row.meta_data = json.dumps(again)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    held = _stored(phone, 'm0001')['tool_events']
    assert len(held) == 2 and held[0]['chat_cards'] == {**_plan(), **SEARCHES} and 'elsewhere' not in held[0]
    # Both devices carry it: the desktop gets the whole plan, still to be started on the phone only.
    _exchange(devices, {}, monkeypatch, paired=True)
    event = _stored(desktop, 'm0001')['tool_events'][0]
    assert event['chat_cards'] == {**_plan(), **SEARCHES} and event['elsewhere'] is True
    assert _stored(phone, 'm0001')['tool_events'] == held
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]


def test_a_real_sized_chat_with_300_messages_and_40_cards_syncs(devices, monkeypatch, capsys):  # noqa: F811
    phone, desktop = devices
    _chat(phone, messages=300, with_cards=40)
    with phone['sessions']() as db:
        size = len(json.dumps(records.export_with_blocked(db, 'phone', limit=10)[0]))
    started = time.monotonic()
    states = _exchange(devices, {}, monkeypatch)
    took = time.monotonic() - started
    assert [state['result']['excluded'] for state in states] == [0, 0]
    with desktop['sessions']() as db:
        assert db.query(ChatMessage).filter_by(session_id=SID).count() == 300
        rows = db.query(ChatMessage).filter(ChatMessage.session_id == SID, ChatMessage.meta_data.isnot(None)).all()
        assert sum('chat_cards' in row.meta_data for row in rows) == 40
    assert size < 1024 * 1024 and took < 10
    with capsys.disabled():
        print(f'\n300 Nachrichten, 40 Karten: {size / 1024:.0f} KiB, Abgleich {took:.2f} s')


def test_a_chat_over_a_sync_limit_stays_here_and_the_device_view_names_it(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone, messages=60)
    for module in (chat_metadata, chat_normalize, chat_export):  # the modules that read the limit
        monkeypatch.setattr(module, '_MAX_MESSAGES', 50)
    states = _exchange(devices, {}, monkeypatch)
    assert [state['result'].get('too_large') for state in states] == [['Woche planen'], None]
    with desktop['sessions']() as db:
        assert db.get(Session, SID) is None
    # Smaller again (a part deleted): it travels, and the note goes.
    with phone['sessions'].begin() as db:
        for row in db.query(ChatMessage).filter_by(session_id=SID).order_by(ChatMessage.id).limit(20):
            db.delete(row)
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert all('too_large' not in state['result'] for state in states)
    with desktop['sessions']() as db:
        assert db.query(ChatMessage).filter_by(session_id=SID).count() == 40


def test_a_chat_with_very_much_looked_up_travels_with_less_of_its_oldest_results(devices, monkeypatch):  # noqa: F811
    """The limit of 4 MiB: the texts and the newest results travel whole, the summary still fits, nothing is lost here."""
    from myai import conversation_context
    from myai.assistant_model_context import _history_for_model

    phone, desktop = devices
    _chat(phone, messages=80, with_cards=0)
    with phone['sessions'].begin() as db:
        rows = db.query(ChatMessage).filter_by(session_id=SID).order_by(ChatMessage.id).all()
        for row in rows:
            if row.role != 'assistant':
                continue
            steps = [
                {
                    **_event('web_fetch', command='{}', output='Gelesen.'),
                    'call': '{"url":"https://uni.example/"}',
                    'result': f'{row.id} {n} ' + 'ä' * 31_000,
                    'guard': True,
                    'call_id': f'{row.id[1:]}{n:05}',
                }
                for n in range(4)
            ]
            row.meta_data = json.dumps({'tool_events': steps}, ensure_ascii=False)
        history = [
            {'id': row.id, 'role': row.role, 'content': row.content, 'metadata': json.loads(row.meta_data or '{}')}
            for row in rows
        ]
        mark = {
            'version': conversation_context.CHECKPOINT_VERSION,
            'through_id': 'm0003',
            'prefix_hash': conversation_context._prefix_hash(history[:4]),
            'summary': 'Zusammenfassung',
        }
        stored = json.loads(rows[3].meta_data)
        rows[3].meta_data = json.dumps({**stored, conversation_context.CHECKPOINT: mark}, ensure_ascii=False)
        assert sum(len((row.meta_data or '').encode()) for row in rows) > 8 * 1024 * 1024
        before = {row.id: row.meta_data for row in rows}
    states = _exchange(devices, {}, monkeypatch)
    assert all('too_large' not in state['result'] and not state['result']['conflicts'] for state in states)
    with phone['sessions']() as db:
        assert {row.id: row.meta_data for row in db.query(ChatMessage).filter_by(session_id=SID)} == before
    with desktop['sessions']() as db:
        rows = db.query(ChatMessage).filter_by(session_id=SID).order_by(ChatMessage.id).all()
        there = [
            {'id': row.id, 'role': row.role, 'content': row.content, 'metadata': json.loads(row.meta_data or '{}')}
            for row in rows
        ]
    assert [row['content'] for row in there] == [row['content'] for row in history]
    assert there[-1]['metadata'] == history[-1]['metadata']
    oldest = there[1]['metadata']['tool_events'][0]
    assert len(oldest['result']) <= 800 and oldest['guard'] and oldest['call_id'] == '000100000'
    assert all(message.get('content') for message in _history_for_model(there) if message['role'] == 'tool')
    index, summary = conversation_context._checkpoint(there)
    assert index == 3 and summary['summary'] == 'Zusammenfassung'
    # Both devices agree from now on.
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    with desktop['sessions']() as db, phone['sessions']() as own:
        here = records.export_with_blocked(own, 'phone', limit=10)[0]
        assert records.export_with_blocked(db, 'desktop', limit=10)[0] == here


def test_local_chart_tracks_only_the_original_answer(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone)
    chart = [{'title': 'Umsatz nach Tagen', 'points': [{'label': 'Montag', 'value': 12}]}]
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps({**_answer_metadata(1), 'charts': chart})
    _exchange(devices, {}, monkeypatch)
    assert 'charts' not in _stored(desktop, 'm0001')
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Umbenannt'
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _stored(phone, 'm0001')['charts'] == chart
    with desktop['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').content = 'Ein anderer Bericht.'
    _exchange(devices, {}, monkeypatch, paired=True)
    assert 'charts' not in _stored(phone, 'm0001')


def test_local_ask_user_card_stays_on_source_device_during_sync(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _chat(phone)
    ask_event = {
        'round': 1,
        'desc': 'ask_user',
        'tool': 'ask_user',
        'command': '{"question": "Welche Farbe?", "options": [{"label": "Rot"}, {"label": "Blau"}]}',
        'output': 'Asked the user: Welche Farbe?',
        'exit_code': 0,
        'status': 'completed',
        'ask_user': {
            'question': 'Welche Farbe?',
            'options': [{'label': 'Rot'}, {'label': 'Blau'}],
            'multi': False,
        },
    }
    meta = {**_answer_metadata(1), 'tool_events': [ask_event]}
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps(meta)
    states = _exchange(devices, {}, monkeypatch)
    assert [state['result']['excluded'] for state in states] == [0, 0]
    desktop_event = _stored(desktop, 'm0001')['tool_events'][0]
    assert desktop_event['tool'] == 'ask_user' and 'ask_user' not in desktop_event
    with desktop['sessions'].begin() as db:
        db.get(Session, SID).name = 'Umbenannt'
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _stored(phone, 'm0001')['tool_events'][0]['ask_user'] == ask_event['ask_user']


def test_the_button_under_a_package_answer_travels_and_nothing_else_with_it():
    """14c: „In der Tabelle zeigen“ (``package_view``) geht mit dem Chat auf die anderen Geräte; mit einem fremden
    Feld oder einem Steuerzeichen bleibt die Karte auf ihrem Gerät, der Chat geht trotzdem."""
    card = {'kind': 'package_view', 'package': 'beispiel', 'project': 'p-1', 'label': 'In der Tabelle zeigen',
            'state': {'quelle': 'a' * 64, 'blatt_id': '0', 'name': 'kasse.csv', 'schluessel': 'wochentag',
                      'auswahl': {'v': 1, 'zeilen': ['data'], 'filter': [{'col': 4, 'teil': 'minute', 'op': 'bereich',
                                                                          'bis': 720}]},
                      'rechnung': {'art': 'summe'}, 'darstellung': {'art': 'saeule'}}}  # fmt: skip
    cards.check_card(card, lambda text, high: None)
    for spoil in ({'extra': 1}, {'label': 'Zeigen\x07'}):
        with pytest.raises(ValueError):
            cards.check_card({**card, **spoil}, lambda text, high: None)
    metadata = {'tool_events': [{'tool': 'project_action', 'exit_code': 0, 'chat_cards': {**card, 'extra': 1}}]}
    cards.drop_invalid(metadata, lambda text, high: None)
    assert 'chat_cards' not in metadata['tool_events'][0]


def test_a_file_taken_back_is_taken_back_on_the_other_device_too(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    patch_file_chat(monkeypatch, phone)
    _chat(phone, with_cards=0)
    turn = {'owner': 'phone', 'handler': phone['uploads'].handler, 'files': {}}
    first = filemaker.make('phone', SID, {'kind': 'pdf', 'title': 'Plan', 'sections': [{'text': 'Alt'}]}, turn)
    newer = {'file_id': first['chat_cards']['id'], 'sections': [{'text': 'Neu'}]}
    made = [first, filemaker.make('phone', SID, newer, turn)]
    with phone['sessions'].begin() as db:
        db.get(ChatMessage, 'm0001').meta_data = json.dumps(
            {
                'tool_events': [
                    _event('make_file', result['chat_cards'], myai_log=result['myai_log']) for result in made
                ],
                'round_texts': ['', 'Fertig.'],
            }
        )
    _exchange(devices, {}, monkeypatch)
    patch_file_chat(monkeypatch, desktop)
    assert [card['version'] for card in filemaker.cards('desktop', SID)] == [1, 2]
    patch_file_chat(monkeypatch, phone)
    action_log.undo('phone', made[1]['myai_log']['id'])
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert [state['result']['conflicts'] for state in states] == [0, 0]
    for device in (phone, desktop):
        patch_file_chat(monkeypatch, device)
        assert [card['version'] for card in filemaker.cards(device['owner'], SID)] == [1]
        assert len(_stored(device, 'm0001')['tool_events']) == 2
