"""CA2b: „Löschen“ nimmt eine Frage und ihre Antwort mit ihren anderen Fassungen aus dem Chat."""

import json

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from test_assistant_credentials import database, request  # noqa: F401
from test_chat_versions import SID, chat, ids, said, shown, texts  # noqa: F401
import myai.assistant as assistant
from myai import chat_delete, chat_versions
from myai.base.database import ChatDeletedMessage, ChatMessage, ChatMessageVersion, Session


def remove(message_id, owner='alice', named=None):
    """„Löschen“ as the page does it: with what the question before it named."""
    if named is None:
        found = assistant.message_deletion(SID, message_id, request(owner))
        named = {'message_ids': found['message_ids'], 'versions': found['versions']}
    return assistant.delete_message(SID, message_id, request(owner), named)


def asked(message_id, owner='alice'):
    return assistant.message_deletion(SID, message_id, request(owner))


def gone():
    with assistant.SessionLocal() as db:
        return set(chat_delete.deleted_ids(db, SID))


def stored():
    with assistant.SessionLocal() as db:
        return sorted(
            (
                (row.parent_id, [item['id'] for item in chat_versions.stored_messages(row.messages)])
                for row in db.query(ChatMessageVersion).filter_by(session_id=SID)
            ),
            key=lambda item: (item[0] or '', item[1]),
        )


def test_question_and_answer_go_and_the_model_no_longer_gets_them(chat):  # noqa: F811
    before = ids()
    assert asked(before[3]) == {'kind': 'pair', 'message_ids': before[2:], 'versions': 0, 'images': False}
    # The answer and its question name the same pair.
    assert asked(before[2])['message_ids'] == before[2:]
    assert remove(before[3]) == {'kind': 'pair', 'deleted': sorted(before[2:])}
    assert texts() == ['Frage eins', 'Antwort eins']
    assert gone() == set(before[2:])
    with assistant.SessionLocal() as db:
        row = db.get(Session, SID)
        assert row.message_count == 2
        assert row.last_message_at == db.get(ChatMessage, before[1]).timestamp
    chat(message='Was weißt du noch?')
    prompt = json.dumps(chat.prompts[0], ensure_ascii=False)
    assert said(chat.prompts[0]) == ['Frage eins', 'Antwort eins', 'Was weißt du noch?']
    assert 'Frage zwei' not in prompt and 'Antwort zwei' not in prompt
    # Gone is gone: a second „Löschen“ finds nothing, and the turn of the deleted question is used up.
    with pytest.raises(HTTPException) as again:
        remove(before[3])
    assert again.value.status_code == 404
    assert assistant._turn_receipt('alice', before[2]) == {
        'session_id': SID,
        'user_message_id': before[2],
        'archived': True,
    }
    assert assistant._turn_receipt('bob', before[2]) is None


def test_a_pair_in_the_middle_goes_and_what_follows_stays(chat):  # noqa: F811
    before = ids()
    remove(before[0])
    assert ids() == before[2:] and texts() == ['Frage zwei', 'Antwort zwei']
    chat(message='Und jetzt?')
    assert said(chat.prompts[0]) == ['Frage zwei', 'Antwort zwei', 'Und jetzt?']


def test_other_versions_of_the_question_and_of_the_answer_go_with_all_that_followed_there(chat):  # noqa: F811
    before = ids()
    chat(message='Frage zwei, anders', new_version_of=before[2])
    chat(message='Und weiter?')
    edited = ids()
    assert texts() == [
        'Frage eins',
        'Antwort eins',
        'Frage zwei, anders',
        'Neue Antwort 1',
        'Und weiter?',
        'Neue Antwort 2',
    ]
    # Another answer to the edited question: everything from that answer on becomes a version.
    chat(new_version_of=edited[3])
    assert texts()[2:] == ['Frage zwei, anders', 'Neue Antwort 3']
    assert stored() == sorted([(before[1], before[2:]), (edited[2], edited[3:])])
    now = ids()
    assert asked(now[3]) == {'kind': 'pair', 'message_ids': now[2:], 'versions': 2, 'images': False}

    remove(now[2])
    assert texts() == ['Frage eins', 'Antwort eins'] and all('versions' not in m for m in shown())
    assert stored() == []
    # Every message of the deleted versions is deleted, also what followed only there.
    assert gone() == {*before[2:], *edited[2:], *now[2:]}
    with assistant.SessionLocal() as db:
        left = ' '.join(row.content for row in db.query(ChatMessage)) + ' '.join(
            row.messages for row in db.query(ChatMessageVersion)
        )
    assert 'Frage zwei' not in left and 'Und weiter?' not in left and 'Neue Antwort' not in left


def test_versions_of_the_message_after_the_pair_stay_and_follow_the_message_before(chat):  # noqa: F811
    before = ids()
    chat(message='Frage zwei, anders', new_version_of=before[2])
    assert stored() == [(before[1], before[2:])]
    remove(before[0])
    now = shown()
    assert [m['content'] for m in now] == ['Frage zwei, anders', 'Neue Antwort 1']
    # The versions of the second question hang at the start of the chat now.
    assert stored() == [(None, before[2:])]
    assert now[0]['versions']['current'] == 2 and now[0]['versions']['total'] == 2
    assistant.show_version(SID, now[0]['versions']['previous'], request('alice'))
    assert texts() == ['Frage zwei', 'Antwort zwei']
    assert gone() == set(before[:2])


def test_a_version_inside_a_deleted_version_goes_and_inner_versions_of_what_stays_are_kept(chat):  # noqa: F811
    before = ids()
    chat(message='Frage eins, anders', new_version_of=before[0])
    chat(message='Und weiter?')
    inner = ids()
    chat(new_version_of=inner[3])
    # Back to the first version: the second one, with its inner version, is stored.
    assistant.show_version(SID, shown()[0]['versions']['previous'], request('alice'))
    assert ids() == before and len(stored()) == 2
    remove(before[1])
    # The first question went with its other version; that version held „Und weiter?“ and its two answers.
    assert texts() == ['Frage zwei', 'Antwort zwei'] and stored() == []
    assert {*inner, *before[:2]} <= gone()
    assert all('versions' not in m for m in shown())


def test_a_question_without_answer_and_a_line_of_myai_go_alone(chat):  # noqa: F811
    with assistant.SessionLocal.begin() as db:
        db.add(ChatMessage(id='line', session_id=SID, role='assistant', content='Nichts Neues'))
        db.add(ChatMessage(id='open', session_id=SID, role='user', content='Noch ohne Antwort'))
    before = ids()
    assert before[-2:] == ['line', 'open']
    assert asked('open') == {'kind': 'question', 'message_ids': ['open'], 'versions': 0, 'images': False}
    # The line follows an answer, not a question: it goes alone.
    assert asked('line')['kind'] == 'answer' and asked('line')['message_ids'] == ['line']
    remove('line')
    assert ids() == [*before[:4], 'open']
    remove('open')
    assert ids() == before[:4]
    # The answer goes with its question and with the lines that follow before the next question.
    with assistant.SessionLocal.begin() as db:
        db.add(ChatMessage(id='line2', session_id=SID, role='assistant', content='Dokument ist bereit'))
    assert asked(before[3])['message_ids'] == [*before[2:4], 'line2']


def test_a_summary_that_covers_the_deleted_pair_goes_and_an_earlier_one_stays(chat):  # noqa: F811
    before = ids()
    summary = {'version': 1, 'through_id': None, 'prefix_hash': '0' * 64, 'summary': 'Es ging um Frage eins.'}
    with assistant.SessionLocal.begin() as db:
        for identifier in (before[1], before[3]):
            mark = {'myai_compaction': {**summary, 'through_id': identifier}, 'model': 'synthetic'}
            db.get(ChatMessage, identifier).meta_data = json.dumps(mark)
    chat(message='Dritte Frage')
    third = ids()
    with assistant.SessionLocal.begin() as db:
        mark = {'myai_compaction': {**summary, 'through_id': third[5]}}
        db.get(ChatMessage, third[5]).meta_data = json.dumps(mark)
    remove(third[2])
    with assistant.SessionLocal() as db:
        early, late = db.get(ChatMessage, third[1]), db.get(ChatMessage, third[5])
        assert 'myai_compaction' in json.loads(early.meta_data)
        assert late.meta_data is None
    remove(third[0])
    with assistant.SessionLocal() as db:
        assert 'Es ging um' not in ' '.join(row.meta_data or '' for row in db.query(ChatMessage))
    assert assistant.session_history(SID, request('alice'))['compaction'] is None


def test_a_proposal_that_quotes_a_deleted_question_goes_and_the_summary_in_a_kept_version_too(chat):  # noqa: F811
    before = ids()
    proposal = {'id': 'p1', 'text': 'Frage eins', 'source_message_id': before[0], 'status': 'pending'}
    other = {'id': 'p2', 'text': 'Frage zwei', 'source_message_id': before[2], 'status': 'pending'}
    with assistant.SessionLocal.begin() as db:
        db.get(ChatMessage, before[3]).meta_data = json.dumps(
            {'memory_proposals': [proposal, other], 'myai_compaction': {'summary': 'Alles über Frage eins.'}}
        )
    # „Neue Antwort“ stores the answer with the proposals and the summary as a version.
    chat(new_version_of=before[3])
    remove(before[0])
    with assistant.SessionLocal() as db:
        version = chat_versions.stored_messages(db.query(ChatMessageVersion).one().messages)
    assert json.loads(version[0]['metadata']) == {'memory_proposals': [other]}


def test_only_the_owner_deletes_and_not_while_the_chat_is_answered(chat):  # noqa: F811
    before = ids()
    for call in (remove, asked):
        with pytest.raises(HTTPException) as other:
            call(before[3], owner='bob')
        assert other.value.status_code == 404
    assistant._active_sessions.add(SID)
    with pytest.raises(HTTPException) as busy:
        remove(before[3])
    assert busy.value.status_code == 409 and busy.value.detail == chat_versions.BUSY
    assistant._active_sessions.discard(SID)
    with pytest.raises(HTTPException) as unknown:
        remove('unbekannt')
    assert unknown.value.status_code == 404
    assert ids() == before and gone() == set()
    with assistant.SessionLocal.begin() as db:
        db.get(Session, SID).mode = 'research'
    with pytest.raises(HTTPException) as report:
        remove(before[3])
    assert report.value.status_code == 409 and ids() == before


def test_the_identifiers_go_with_their_chat(chat):  # noqa: F811
    before = ids()
    remove(before[3])
    with assistant.SessionLocal.begin() as db:
        assert db.query(ChatDeletedMessage).count() == 2
        db.execute(delete(Session).where(Session.id == SID))
    with assistant.SessionLocal() as db:
        assert db.query(ChatDeletedMessage).count() == 0


def _name(value=None):
    with assistant.SessionLocal.begin() as db:
        row = db.get(Session, SID)
        if value is not None:
            row.name = value
        return row.name


def test_a_chat_named_after_a_deleted_question_is_named_after_the_next_one(chat):  # noqa: F811
    before = ids()
    _name('Frage eins')
    remove(before[2])
    assert _name() == 'Frage eins', 'the first question is still there'
    remove(before[0])
    assert texts() == [] and _name() == chat_delete.EMPTY_NAME == 'Neuer Chat'


def test_the_name_follows_the_first_question_that_stays_without_its_quote(chat):  # noqa: F811
    before = ids()
    long = 'Eine sehr lange zweite Frage, die weit über sechzig Zeichen hinausgeht und abgeschnitten wird'
    with assistant.SessionLocal.begin() as db:
        db.get(ChatMessage, before[2]).content = '> Antwort eins\n\n' + long
    _name('Frage eins')
    remove(before[1])
    assert _name() == long[:60]


@pytest.mark.parametrize('place', ['shown', 'in another version'])
def test_the_name_from_a_question_that_begins_with_a_typed_quote_line_goes_too(chat, place):  # noqa: F811
    """A chat is named after what the person sent. Lines typed with „>“ are part of that, and stored like a quote."""
    from myai.chat_quote import split

    before = ids()
    typed = '> das habe ich selbst getippt\n\nUnd dazu meine eigentliche Frage'
    assert split(typed) == ('das habe ich selbst getippt', 'Und dazu meine eigentliche Frage')
    if place == 'shown':
        with assistant.SessionLocal.begin() as db:
            db.get(ChatMessage, before[0]).content = typed
    else:
        chat(message='Frage eins, anders', new_version_of=before[0])
        with assistant.SessionLocal.begin() as db:
            version = db.query(ChatMessageVersion).filter_by(session_id=SID).one()
            earlier = json.loads(version.messages)
            earlier[0]['content'] = typed
            version.messages = json.dumps(earlier, ensure_ascii=False)
    # As ``myai.assistant`` names a new chat: the first 60 characters of what was sent.
    _name(typed[:60])
    remove(ids()[0])
    # The second question stays where the first one was shown; its other version takes all with it.
    assert _name() == ('Frage zwei' if place == 'shown' else chat_delete.EMPTY_NAME)
    assert 'selbst getippt' not in json.dumps([_name(), texts(), stored()], ensure_ascii=False)


def test_a_name_the_person_chose_stays_and_a_name_from_an_earlier_version_goes(chat):  # noqa: F811
    before = ids()
    _name('Urlaub 2027')
    remove(before[0])
    assert _name() == 'Urlaub 2027'
    # The chat is still called after the question as it was first asked; that version goes too.
    now = ids()
    _name('Frage zwei')
    chat(message='Frage zwei, anders', new_version_of=now[0])
    assert _name() == 'Frage zwei' and texts()[0] == 'Frage zwei, anders'
    chat(message='Dritte Frage')
    remove(ids()[0])
    assert _name() == 'Dritte Frage'
    left = json.dumps([_name(), texts(), stored()], ensure_ascii=False)
    assert 'Frage zwei' not in left


def test_more_deleted_than_a_chat_can_hold_deletes_nothing(chat, monkeypatch):  # noqa: F811
    before = ids()
    remove(before[3])
    monkeypatch.setattr(chat_delete, 'MAX_DELETED', 3)
    with pytest.raises(HTTPException) as full:
        remove(before[1])
    assert full.value.status_code == 409 and 'ganzen Chat' in full.value.detail
    assert ids() == before[:2] and gone() == set(before[2:]) and _name() is not None
    # The same when another device brings the list: nothing goes, nothing is kept by halves.
    assert chat_delete.sweep('alice', {SID: before[:2]}, sessions=assistant.SessionLocal) == 0
    assert ids() == before[:2] and gone() == set(before[2:])


def test_what_another_device_deleted_waits_for_a_running_answer_and_spares_other_kinds_of_chat(chat):  # noqa: F811
    before = ids()

    def swept():
        return chat_delete.sweep('alice', {SID: before[2:]}, sessions=assistant.SessionLocal)

    assistant._active_sessions.add(SID)
    try:
        assert swept() == 0 and ids() == before and gone() == set()
    finally:
        assistant._active_sessions.discard(SID)
    # A research report (or a saved task) keeps every message, as with the person's own „Löschen“.
    with assistant.SessionLocal.begin() as db:
        db.get(Session, SID).mode = 'research'
    assert swept() == 0 and ids() == before and gone() == set()
    with assistant.SessionLocal.begin() as db:
        db.get(Session, SID).mode = 'chat'
    assert swept() == 1 and ids() == before[:2] and gone() == set(before[2:])
    # Once more changes nothing.
    assert swept() == 0 and ids() == before[:2]


def test_what_another_device_deleted_spares_the_conversation_of_a_saved_task(chat):  # noqa: F811
    """There only the whole conversation is deleted: neither a list of another device nor „Löschen“ takes a message."""
    from myai.base.database import AgentWork

    before = ids()

    def task(owner):
        return AgentWork(
            id='saved-task',
            owner=owner,
            session_id=SID,
            title='Auftrag',
            goal='Etwas erledigen',
            creation_id='synthetic-request',
            creation_digest='c' * 64,
        )

    with assistant.SessionLocal.begin() as db:
        db.add(task('alice'))
    assert chat_delete.sweep('alice', {SID: before[2:]}, sessions=assistant.SessionLocal) == 0
    assert ids() == before and gone() == set()
    with pytest.raises(HTTPException) as refused:
        remove(before[2], named={'message_ids': before[2:], 'versions': 0})
    assert (refused.value.status_code, refused.value.detail) == (
        409,
        'Dieses Gespräch gehört zu einem gespeicherten Auftrag.',
    )
    assert ids() == before and gone() == set()
    # Without the task it is a normal chat again and the same list is taken.
    with assistant.SessionLocal.begin() as db:
        db.query(AgentWork).delete()
    assert chat_delete.sweep('alice', {SID: before[2:]}, sessions=assistant.SessionLocal) == 1
    assert ids() == before[:2] and gone() == set(before[2:])


def test_only_what_the_question_named_is_deleted(chat):  # noqa: F811
    before = ids()
    named = {'message_ids': before[2:], 'versions': 0}
    # Meanwhile the question got another version (on another device, say): the pair is not the same.
    chat(message='Frage zwei, anders', new_version_of=before[2])
    now = ids()
    for stale in (named, {'message_ids': now[2:], 'versions': 0}, {'message_ids': now[3:], 'versions': 1}):
        with pytest.raises(HTTPException) as changed:
            remove(now[2], named=stale)
        assert changed.value.status_code == 409 and changed.value.detail == chat_delete.CHANGED
        assert 'noch einmal auf „Löschen“' in changed.value.detail
    assert ids() == now and gone() == set() and len(stored()) == 1
    for wrong in (
        {},
        {'message_ids': now[2:]},
        {'message_ids': [], 'versions': 1},
        {'message_ids': 'x', 'versions': 0},
    ):
        with pytest.raises(HTTPException) as invalid:
            remove(now[2], named=wrong)
        assert invalid.value.status_code == 422
    assert remove(now[2], named={'message_ids': now[2:], 'versions': 1})['kind'] == 'pair'
    assert ids() == before[:2] and stored() == []
