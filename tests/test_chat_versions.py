"""CA1: bearbeitete Fragen und neue Antworten ersetzen ab ihrer Stelle; die frühere Fassung bleibt."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
from test_context_memory_flow import _isolate, _messages, _session
import myai.assistant as assistant
from myai import chat_versions
from myai.base.database import ChatMessage, ChatMessageVersion, Session

SID = 'versions-synthetic'


@pytest.fixture
def chat(monkeypatch, tmp_path, database):
    _isolate(monkeypatch, tmp_path)
    record = _session('alice', SID)
    _messages(
        SID,
        [('user', 'Frage eins'), ('assistant', 'Antwort eins'), ('user', 'Frage zwei'), ('assistant', 'Antwort zwei')],
    )
    patch_assistant(monkeypatch, '_relevant_saved_context', lambda owner, message, **kwargs: ([], []))
    prompts = []
    outcome = {'fail': False}

    async def model(url, model_name, messages, **kwargs):
        prompts.append(messages)
        if outcome['fail']:
            raise RuntimeError('unreachable')
        yield 'data: ' + json.dumps({'delta': f'Neue Antwort {len(prompts)}'}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', model)
    body = {'provider': 'openai', 'model': 'gpt-4o', 'base_url': record['base_url'], 'session_id': SID}

    def send(**fields):
        async def run():
            reply = await assistant.chat(request('alice', {**body, **fields}))
            return [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]

        return asyncio.run(run())

    send.prompts, send.outcome, send.body = prompts, outcome, body
    yield send
    chat_versions.replacing.clear()
    assistant._active_sessions.discard(SID)


def shown():
    return assistant.session_history(SID, request('alice'))['messages']


def texts():
    return [message['content'] for message in shown()]


def ids():
    return [message['id'] for message in shown()]


def said(prompt):
    """What the model was given as conversation."""
    return [message['content'] for message in prompt if message['role'] in ('user', 'assistant')]


def test_old_chat_without_versions_loads_unchanged(chat):
    messages = shown()
    assert [m['content'] for m in messages] == ['Frage eins', 'Antwort eins', 'Frage zwei', 'Antwort zwei']
    assert all('versions' not in m for m in messages)
    page = assistant.session_history(SID, request('alice'))
    assert page['replaceable'] is True and page['replacing'] is False


def test_a_page_of_the_chat_says_who_wrote_the_message_before_it(chat):
    """Nacharbeit 7: no „Neue Antwort“ at an answer whose question the server would not find."""
    schedule_line = ChatMessage(id='line', session_id=SID, role='assistant', content='Nichts Neues')
    with assistant.SessionLocal.begin() as db:
        db.add(schedule_line)

    def page(**where):
        found = assistant.session_history(SID, request('alice'), **where)
        return [message['content'] for message in found['messages']], found['role_before'], found['next_before']

    newest, before, cursor = page(limit=1)
    assert (newest, before) == (['Nichts Neues'], 'assistant') and cursor
    older, before, cursor = page(limit=2, before=cursor)
    assert (older, before) == (['Frage zwei', 'Antwort zwei'], 'assistant') and cursor
    oldest, before, cursor = page(limit=2, before=cursor)
    assert (oldest, before, cursor) == (['Frage eins', 'Antwort eins'], None, None)
    assert page(limit=50)[1:] == (None, None)
    # The answer that follows an answer is refused, as the page says.
    with pytest.raises(HTTPException) as refused:
        chat(new_version_of='line')
    assert refused.value.status_code == 409 and texts()[-1] == 'Nichts Neues'


def test_edited_question_replaces_from_there_and_the_old_version_stays(chat):
    before = ids()
    chat(message='Frage zwei, anders', new_version_of=before[2])
    messages = shown()
    assert [m['content'] for m in messages] == ['Frage eins', 'Antwort eins', 'Frage zwei, anders', 'Neue Antwort 1']
    assert messages[2]['versions'] == {
        'current': 2,
        'total': 2,
        'previous': messages[2]['versions']['previous'],
        'next': None,
    }
    assert 'versions' not in messages[3] and 'versions' not in messages[0]
    # The model got only the shown conversation: neither the old question nor its answer.
    assert said(chat.prompts[0]) == ['Frage eins', 'Antwort eins', 'Frage zwei, anders']
    assert 'Antwort zwei' not in json.dumps(chat.prompts[0], ensure_ascii=False)

    answer = assistant.show_version(SID, messages[2]['versions']['previous'], request('alice'))
    assert answer == {'message_id': before[2]}
    back = shown()
    assert [m['id'] for m in back] == before
    assert [m['content'] for m in back] == ['Frage eins', 'Antwort eins', 'Frage zwei', 'Antwort zwei']
    assert back[2]['versions']['current'] == 1 and back[2]['versions']['total'] == 2
    assistant.show_version(SID, back[2]['versions']['next'], request('alice'))
    assert texts()[2:] == ['Frage zwei, anders', 'Neue Antwort 1']


def test_new_answer_keeps_the_question_and_is_a_version_of_the_answer(chat):
    before = ids()
    frames = chat(new_version_of=before[3])
    messages = shown()
    assert [m['id'] for m in messages][:3] == before[:3]
    assert messages[3]['content'] == 'Neue Antwort 1' and messages[3]['id'] != before[3]
    assert messages[3]['versions']['current'] == 2 and 'versions' not in messages[2]
    assert next(frame for frame in frames if frame.get('type') == 'run_started')['user_message_id'] == before[2]
    # The question is asked once, the replaced answer is not part of the conversation.
    assert said(chat.prompts[0]) == ['Frage eins', 'Antwort eins', 'Frage zwei']

    # A third answer; then back to the first one: nothing is lost.
    chat(new_version_of=messages[3]['id'])
    third = shown()[3]
    assert third['versions'] == {'current': 3, 'total': 3, 'previous': third['versions']['previous'], 'next': None}
    assistant.show_version(SID, third['versions']['previous'], request('alice'))
    second = shown()[3]
    assert second['content'] == 'Neue Antwort 1' and second['versions']['current'] == 2
    assistant.show_version(SID, second['versions']['previous'], request('alice'))
    assert ids() == before and shown()[3]['versions']['current'] == 1


def test_what_follows_belongs_to_its_version(chat):
    before = ids()
    chat(message='Frage eins, anders', new_version_of=before[0])
    assert texts() == ['Frage eins, anders', 'Neue Antwort 1']
    chat(message='Und weiter?')
    assert texts() == ['Frage eins, anders', 'Neue Antwort 1', 'Und weiter?', 'Neue Antwort 2']
    assert said(chat.prompts[1]) == ['Frage eins, anders', 'Neue Antwort 1', 'Und weiter?']
    # A version inside the second version.
    inner = ids()
    chat(new_version_of=inner[3])
    assert shown()[3]['versions']['total'] == 2
    first = shown()[0]
    assert first['versions']['current'] == 2
    assistant.show_version(SID, first['versions']['previous'], request('alice'))
    assert ids() == before
    assert all('versions' not in m for m in shown()[1:])
    # Back in the second version its inner versions are there again.
    assistant.show_version(SID, shown()[0]['versions']['next'], request('alice'))
    assert texts()[:3] == ['Frage eins, anders', 'Neue Antwort 1', 'Und weiter?']
    assert shown()[3]['versions'] == {**shown()[3]['versions'], 'current': 2, 'total': 2}


def test_nothing_saved_shows_the_earlier_version_again(chat):
    before = ids()
    chat.outcome['fail'] = True
    frames = chat(message='Geht nicht', new_version_of=before[2])
    assert any('error' in frame for frame in frames)
    assert ids() == before and all('versions' not in m for m in shown())
    chat(new_version_of=before[3])
    assert ids() == before
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessageVersion).count() == 0
    assert not chat_versions.replacing


def test_refused_request_shows_the_earlier_version_again(chat):
    before = ids()
    with pytest.raises(HTTPException):
        chat(message='x', new_version_of=before[2], response_language='xx')
    assert ids() == before and not chat_versions.replacing
    with pytest.raises(HTTPException) as missing:
        chat(message='x', new_version_of='unbekannt')
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as other:
        asyncio.run(
            assistant.chat(
                request('bob', {'provider': 'openai', 'session_id': SID, 'message': 'x', 'new_version_of': before[2]})
            )
        )
    assert other.value.status_code == 404
    assert ids() == before


def test_a_turn_whose_question_became_a_stored_version_is_never_saved_twice(chat):
    """Nacharbeit 2: a second message with that identifier broke every later backup of the account."""
    import uuid

    from myai import backup_archive

    turn = str(uuid.uuid4())
    chat(message='Frage drei', client_turn_id=turn)
    question = ids()[4]
    receipt = {'session_id': SID, 'user_message_id': question}
    assert assistant.saved_turn(turn, request('alice')) == receipt
    chat(message='Frage drei, anders', new_version_of=question)
    assert question not in ids()
    # The browser still remembers the turn (page loaded again) and uses it for the next message.
    archived = {**receipt, 'archived': True}
    assert chat(message='Noch etwas', client_turn_id=turn) == [{'type': 'turn_already_saved', **archived}]
    assert assistant.saved_turn(turn, request('alice')) == archived
    assert 'Noch etwas' not in texts() and question not in ids()
    with pytest.raises(HTTPException) as other:
        assistant.saved_turn(turn, request('bob'))
    assert other.value.status_code == 404
    with assistant.SessionLocal() as db:
        rows = [
            {
                'id': row.id,
                'session_id': row.session_id,
                'parent_id': row.parent_id,
                'position': row.position,
                'messages': row.messages,
            }
            for row in db.query(ChatMessageVersion).filter_by(session_id=SID)
        ]
        shown_ids = {row.id for row in db.query(ChatMessage).filter_by(session_id=SID)}
    backup_archive._validate_chat_versions({'chat_message_versions': rows}, {'chat_messages': shown_ids})
    # Shown again, the question answers for its turn as before.
    assistant.show_version(SID, shown()[4]['versions']['previous'], request('alice'))
    assert assistant.saved_turn(turn, request('alice')) == receipt


def test_no_new_version_while_an_answer_is_running(chat, monkeypatch):
    before = ids()
    patch_assistant(monkeypatch, '_active_sessions', {SID})
    with pytest.raises(HTTPException) as busy:
        chat(message='x', new_version_of=before[2])
    assert busy.value.status_code == 409 and busy.value.detail == chat_versions.BUSY
    patch_assistant(monkeypatch, '_active_sessions', set())
    chat(message='Frage zwei, anders', new_version_of=before[2])
    patch_assistant(monkeypatch, '_active_sessions', {SID})
    with pytest.raises(HTTPException) as switching:
        assistant.show_version(SID, shown()[2]['versions']['previous'], request('alice'))
    assert switching.value.status_code == 409


def test_interrupted_replacement_is_shown_again_when_the_chat_opens(chat):
    before = ids()
    started = chat_versions.start('alice', SID, before[2])
    # While the replacement runs the chat is busy and stays as it is.
    assert texts() == ['Frage eins', 'Antwort eins']
    assert assistant.session_history(SID, request('alice'))['replacing'] is True
    # The process ended before anything was saved.
    chat_versions.replacing.clear()
    assistant._active_sessions.discard(SID)
    assert started.version_id
    assert ids() == before
    with assistant.SessionLocal() as db:
        assert db.query(ChatMessageVersion).count() == 0


def test_after_a_crash_the_version_the_person_was_looking_at_is_shown_again(chat):
    """Nacharbeit 3: not the one in the highest place, the one stored last."""
    before = ids()
    chat(message='Frage zwei B', new_version_of=before[2])
    chat(message='Frage zwei C', new_version_of=ids()[2])
    while previous := shown()[2]['versions']['previous']:
        chat_versions.show('alice', SID, previous)
    looking_at = shown()[2]
    assert looking_at['content'] == 'Frage zwei' and looking_at['versions']['current'] == 1
    chat_versions.start('alice', SID, looking_at['id'])
    # The process ended before anything was saved.
    chat_versions.replacing.clear()
    assistant._active_sessions.discard(SID)
    assert shown()[2] == looking_at and texts() == ['Frage eins', 'Antwort eins', 'Frage zwei', 'Antwort zwei']
    # Versions without a time (from another device, from before the column) count as older, by their place.
    chat_versions.start('alice', SID, looking_at['id'])
    chat_versions.replacing.clear()
    assistant._active_sessions.discard(SID)
    with assistant.SessionLocal.begin() as db:
        for row in db.query(ChatMessageVersion).filter_by(session_id=SID, position=2):
            row.created_at = None
    assert shown()[2] == looking_at
    chat_versions.start('alice', SID, looking_at['id'])
    chat_versions.replacing.clear()
    assistant._active_sessions.discard(SID)
    with assistant.SessionLocal.begin() as db:
        for row in db.query(ChatMessageVersion).filter_by(session_id=SID):
            row.created_at = None
    assert texts()[2] == 'Frage zwei C' and shown()[2]['versions']['current'] == 3


def test_only_a_normal_chat_offers_versions(chat):
    before = ids()
    with assistant.SessionLocal.begin() as db:
        db.get(Session, SID).mode = 'research'
    assert assistant.session_history(SID, request('alice'))['replaceable'] is False
    with pytest.raises(HTTPException) as refused:
        chat(message='x', new_version_of=before[2])
    assert refused.value.status_code == 409
    assert ids() == before and not chat_versions.replacing


def _stored():
    with assistant.SessionLocal() as db:
        return db.query(ChatMessageVersion).filter_by(session_id=SID).count()


def test_while_a_version_is_replaced_nothing_else_is_written_into_the_chat(chat, monkeypatch):
    """Nacharbeit 1: a message from a second tab must not become a version of the edited question."""
    import threading
    import time

    from myai import schedules

    monkeypatch.setattr(schedules._database, 'SessionLocal', assistant.SessionLocal)
    before = ids()
    started = chat_versions.start('alice', SID, before[2])  # tab one: the old version is hidden
    with pytest.raises(HTTPException) as second_tab:
        chat(message='Frage drei aus dem zweiten Reiter')
    # Its page waits and sends the message again by itself.
    assert second_tab.value.status_code == 409 and second_tab.value.detail['code'] == 'CHAT_BUSY'
    # Everything that asks whether the chat is being answered (approved previews, compaction,
    # memory decisions, changes to the chat) sees it as busy.
    assert SID in assistant._active_sessions
    assistant._pending['approved'] = {'owner': 'alice', 'expires': time.monotonic() + 60, 'session_id': SID}
    with pytest.raises(HTTPException) as approved:
        asyncio.run(assistant.execute(request('alice', {'approved': True, 'preview_id': 'approved'})))
    assert approved.value.status_code == 409
    with pytest.raises(HTTPException) as draft:
        with chat_versions.writing(SID, wait=0):
            pass
    assert draft.value.status_code == 409
    # An automation's line waits for the replacement to end.
    line = threading.Thread(target=schedules._post, args=('alice', SID, 'Nichts Neues'))
    line.start()
    line.join(0.3)
    assert line.is_alive() and texts() == ['Frage eins', 'Antwort eins']
    assert chat_versions.undo('alice', started) is True
    line.join(5)
    assert not line.is_alive()
    assert texts() == ['Frage eins', 'Antwort eins', 'Frage zwei', 'Antwort zwei', 'Nichts Neues']
    assert ids()[:4] == before and _stored() == 0
    assert SID not in assistant._active_sessions and not chat_versions.replacing
    # Ending it twice changes nothing, and the chat takes messages again.
    assert chat_versions.undo('alice', started) is False
    chat(message='Frage drei')
    assert texts()[5] == 'Frage drei' and _stored() == 0


def test_a_turn_prepared_before_the_replacement_does_not_write_into_it(chat):
    before = ids()

    async def run():
        reply = await assistant.chat(request('alice', {**chat.body, 'message': 'Frage drei'}))
        started = chat_versions.start('alice', SID, before[2])
        frames = [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]
        return started, frames

    started, frames = asyncio.run(run())
    assert frames[-1] == {'error': 'In diesem Chat entsteht gerade noch eine Antwort.', 'code': 'CHAT_BUSY'}
    assert texts() == ['Frage eins', 'Antwort eins'] and chat_versions.replacing
    assert chat_versions.undo('alice', started) is True
    assert ids() == before and _stored() == 0


def test_an_automation_run_waits_for_the_replacement(chat):
    before = ids()
    started = chat_versions.start('alice', SID, before[2])

    async def run():
        waiting = asyncio.create_task(chat_versions.free(SID))
        await asyncio.sleep(0.25)
        assert not waiting.done()
        chat_versions.undo('alice', started)
        await asyncio.wait_for(waiting, 5)
        with pytest.raises(HTTPException) as late:
            chat_versions.start('alice', SID, before[2])
            await chat_versions.free(SID, wait=0.2)
        assert late.value.status_code == 409

    asyncio.run(run())


def test_the_replacement_ends_when_the_browser_leaves_before_the_answer_starts(chat):
    """Nacharbeit 4: the chat must not stay busy until the next restart."""
    before = ids()

    async def run(spec):
        reply = await assistant.chat(
            request('alice', {**chat.body, 'message': 'Frage zwei, anders', 'new_version_of': before[2]})
        )
        assert chat_versions.replacing and texts() == ['Frage eins', 'Antwort eins']

        async def receive():
            return {'type': 'http.disconnect'}

        async def send(message):
            raise OSError('browser left')

        try:
            await reply({'type': 'http', 'asgi': {'spec_version': spec}}, receive, send)
        except BaseException:  # noqa: BLE001 - whatever the server raises for a lost browser
            pass

    for spec in ('2.4', '2.3'):
        asyncio.run(run(spec))
        assert not chat_versions.replacing and SID not in assistant._active_sessions
        assert ids() == before and _stored() == 0
    chat(message='Frage zwei, anders', new_version_of=before[2])
    assert texts()[2] == 'Frage zwei, anders' and shown()[2]['versions']['total'] == 2
    assert not chat_versions.replacing and SID not in assistant._active_sessions


def test_versions_go_with_the_chat_and_stay_out_of_other_readers(chat):
    before = ids()
    chat(message='Frage zwei, anders', new_version_of=before[2])
    assert [m['content'] for m in assistant._history('alice', SID)] == [
        'Frage eins',
        'Antwort eins',
        'Frage zwei, anders',
        'Neue Antwort 1',
    ]
    with assistant.SessionLocal() as db:
        stored = chat_versions.stored_messages(db.query(ChatMessageVersion).one().messages)
        assert [item['content'] for item in stored] == ['Frage zwei', 'Antwort zwei']
        assert db.query(ChatMessage).filter(ChatMessage.content == 'Antwort zwei').count() == 0
        db.execute(delete(Session).where(Session.id == SID))
        db.commit()
        assert db.query(ChatMessageVersion).count() == 0


def test_a_backup_misses_no_file_of_a_stored_version():
    from myai import backup_files
    from test_backup_files import UPLOAD_ID

    stored = [
        {
            'id': 'q',
            'role': 'user',
            'content': f'Mit Datei odysseus://attachment/{UPLOAD_ID}',
            'metadata': None,
            'timestamp': None,
        }
    ]
    records = {
        'chat_message_versions': [
            {'id': 'v', 'session_id': 's', 'parent_id': None, 'position': 1, 'messages': json.dumps(stored)}
        ]
    }
    backup_files._validate_missing_upload_references(records, {UPLOAD_ID})
    with pytest.raises(backup_files.BackupFilesError, match='missing'):
        backup_files._validate_missing_upload_references(records, set())
    # A file a model only thought of need not exist.
    thought = {'thinking': f'/api/upload/{UPLOAD_ID} und /api/generated-image/weg.png'}
    messages = {'chat_messages': [{'content': 'Hallo', 'meta_data': json.dumps(thought)}]}
    backup_files._validate_missing_upload_references(messages, set())
    backup_files._validate_missing_image_references(messages, set(), set())
    records['chat_message_versions'][0]['messages'] = 'kein JSON'
    with pytest.raises(backup_files.BackupFilesError, match='stored chat version'):
        backup_files._validate_missing_upload_references(records, set())
