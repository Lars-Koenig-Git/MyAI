"""The question before sending: only a mail the person wrote alone may skip it, and only if they said so."""

import pytest
from pydantic import ValidationError

from test_mail_imap import ADDRESS, client, connect, server  # noqa: F401  shared fixtures
from myai import document_collaboration, mail_compose  # noqa: E402
from myai.app.composer_drafts import MailDraft  # noqa: E402

DRAFT = {
    'to': ['bob@example.org'],
    'cc': [],
    'bcc': [],
    'subject': 'Hallo',
    'html': '<p>Mein <strong>eigener</strong> Text</p>',
}


@pytest.fixture(autouse=True)
def compose(monkeypatch, tmp_path, client):  # noqa: F811
    from myai.api import prefs_routes

    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    monkeypatch.setattr(mail_compose, '_mails', type(mail_compose._mails)())
    client.app.include_router(mail_compose.router)


def _new(client, **values):  # noqa: F811
    response = client.post('/api/myai/mail/compose', json=values)
    assert response.status_code == 201, response.text
    return response.json()['id']


def _stage(client, account, **values):  # noqa: F811
    response = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json={**DRAFT, **values})
    assert response.status_code == 201, response.text
    return response.json()


def _question(client, account, compose_id=None):  # noqa: F811
    staged = _stage(client, account, **({'compose_id': compose_id} if compose_id else {}))
    question = staged['question']
    assert set(question) == {'written', 'ask_own', 'ask'}
    assert question['ask_own'] is client.get('/api/myai/mail/send-question').json()['ask']
    return question['written'], question['ask']


def test_the_tick_counts_only_for_mails_the_person_wrote_alone(client, server):  # noqa: F811
    account = connect(client, send=True).json()['id']
    mine, drafted = _new(client), _new(client)
    mail_compose.mark('alice', drafted)
    # Until the person ticks „Nicht wieder fragen“ every mail asks.
    assert client.get('/api/myai/mail/send-question').json() == {'ask': True}
    assert _question(client, account, mine) == ('own', True)
    assert _question(client, account, drafted) == ('myai', True)
    assert client.put('/api/myai/mail/send-question', json={'ask': False}).json() == {'ask': False}
    assert client.get('/api/myai/mail/send-question').json() == {'ask': False}
    # Now only the own mail goes without the question. A mail MyAI drafted asks as before, and so
    # does everything the server cannot vouch for: no id, an id it never gave out, someone else's.
    assert _question(client, account, mine) == ('own', False)
    assert _question(client, account, drafted) == ('myai', True)
    assert _question(client, account) == ('unknown', True)
    assert _question(client, account, '0' * 32) == ('unknown', True)
    client.owner['name'] = 'bob'
    foreign = _new(client)
    client.owner['name'] = 'alice'
    assert _question(client, account, foreign) == ('unknown', True)
    # The setting belongs to one person.
    client.owner['name'] = 'bob'
    assert client.get('/api/myai/mail/send-question').json() == {'ask': True}
    client.owner['name'] = 'alice'
    # Switched on again in the settings: the own mail asks again.
    assert client.put('/api/myai/mail/send-question', json={'ask': True}).json() == {'ask': True}
    assert _question(client, account, mine) == ('own', True)
    for bad in ({'ask': 'false'}, {'ask': 0}, {}, {'ask': False, 'written': 'own'}):
        assert client.put('/api/myai/mail/send-question', json=bad).status_code == 422


def test_the_window_cannot_say_who_writes_the_mail(client, server):  # noqa: F811
    account = connect(client, send=True).json()['id']
    client.put('/api/myai/mail/send-question', json={'ask': False})
    # The request for an id carries nothing; whatever the window adds is refused.
    for claim in ({'myai': False}, {'myai': True}, {'own': True}, {'written': 'own'}, {'id': 'a' * 32}):
        assert client.post('/api/myai/mail/compose', json=claim).status_code == 422
    # Nor does the mail itself: no field of the send request makes it the person's own.
    for claim in ({'written': 'own'}, {'own': True}, {'ask': False}, {'question': {'ask': False}}):
        response = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json={**DRAFT, **claim})
        assert response.status_code == 422, claim
    # A mail MyAI filled in comes without an id, and so it asks.
    assert _question(client, account) == ('unknown', True)
    assert _question(client, account, _new(client)) == ('own', False)


def test_the_id_changes_neither_the_fixed_mail_nor_its_confirmation(client, server):  # noqa: F811
    account = connect(client, send=True).json()['id']
    client.put('/api/myai/mail/send-question', json={'ask': False})
    plain, staged = _stage(client, account), _stage(client, account, compose_id=_new(client))
    assert staged['question']['ask'] is False and plain['question']['ask'] is True
    # The same mail, the same check value: the id is no part of what gets sent.
    stored = client.get(f"/api/myai/mail/send-approvals/{staged['id']}").json()
    assert stored == {key: value for key, value in staged.items() if key != 'question'}
    fixed = {key: value for key, value in DRAFT.items() if key != 'html'}
    fixed.update(body='Mein eigener Text', html=DRAFT['html'], account_id=account)
    assert staged['snapshot'] == plain['snapshot'] == fixed
    assert staged['digest'] == plain['digest']
    assert 'compose_id' not in str(staged)
    confirm = f"/api/myai/mail/send-approvals/{staged['id']}/confirm"
    # Without the question the server still sends nothing before its own confirmation step.
    assert server['sent'] == []
    assert client.post(confirm, json={'digest': '0' * 64}).status_code == 409 and server['sent'] == []
    assert client.post(confirm, json={'digest': staged['digest']}).json()['status'] == 'sent'
    assert client.post(confirm, json={'digest': staged['digest']}).json()['status'] == 'sent'
    assert len(server['sent']) == 1
    for bad in ('x' * 32, 'A' * 32, '0' * 31, 7):
        response = client.post(f'/api/myai/mail/accounts/{account}/send-approvals', json={**DRAFT, 'compose_id': bad})
        assert response.status_code == 422


def test_polishing_with_myai_marks_the_mail_for_good(client, server, monkeypatch):  # noqa: F811
    account = connect(client, send=True).json()['id']
    client.put('/api/myai/mail/send-question', json={'ask': False})
    mine, other = _new(client), _new(client)
    seen = []

    async def write(owner, body):
        # Marked before the model answers: a proposal the person copies by hand counts too.
        seen.append((owner, body.instruction, mail_compose.written(owner, mine), set(body.model_dump())))
        return 'Besserer Text'

    monkeypatch.setattr(document_collaboration, '_write_text', write)
    monkeypatch.setattr(document_collaboration, '_document_owner', lambda request: client.owner['name'])
    model = {'provider': 'ollama', 'model': 'm', 'base_url': 'http://127.0.0.1:1', 'instruction': 'Überarbeite: Text'}
    assert _question(client, account, mine) == ('own', False)
    polished = client.post('/api/myai/mail/compose/polish', json={**model, 'compose_id': mine})
    assert polished.status_code == 200 and polished.json() == {'content': 'Besserer Text'}
    assert seen == [
        ('alice', 'Überarbeite: Text', 'myai', {'provider', 'model', 'base_url', 'model_role', 'instruction'})
    ]
    assert _question(client, account, mine) == ('myai', True)
    assert _question(client, account, other) == ('own', False)
    # Without an id the text is polished all the same; such a mail asks anyway.
    assert client.post('/api/myai/mail/compose/polish', json=model).status_code == 200
    assert client.post('/api/myai/mail/compose/polish', json={**model, 'compose_id': 'nope'}).status_code == 422
    # Nobody else marks this person's mail, and no call takes a mark away again.
    client.owner['name'] = 'bob'
    assert client.post('/api/myai/mail/compose/polish', json={**model, 'compose_id': other}).status_code == 200
    client.owner['name'] = 'alice'
    assert _question(client, account, other) == ('own', False)
    assert client.post('/api/myai/mail/compose', json={'myai': False, 'id': mine}).status_code == 422
    assert _question(client, account, mine) == ('myai', True)


def test_a_forgotten_id_asks(monkeypatch):
    monkeypatch.setattr(mail_compose, '_LIMIT', 2)
    first, second, third = (mail_compose.issue('alice') for _ in range(3))
    assert [mail_compose.written('alice', item) for item in (first, second, third)] == ['unknown', 'own', 'own']
    assert (
        mail_compose.question('alice', first)['written'] == 'unknown' and mail_compose.question('alice', first)['ask']
    )
    assert mail_compose.written('alice', None) == mail_compose.written('alice', ['x']) == 'unknown'
    mail_compose.mark('alice', 'unknown')  # nothing to mark, nothing breaks


def test_one_profile_cannot_push_out_the_ids_of_another(monkeypatch):
    monkeypatch.setattr(mail_compose, '_LIMIT', 3)
    mine = mail_compose.issue('alice')
    theirs = [mail_compose.issue('bob') for _ in range(50)]
    assert mail_compose.written('alice', mine) == 'own'
    # Each profile keeps its own newest ids, and nobody reads or marks another profile's.
    assert [mail_compose.written('bob', item) for item in theirs[-4:]] == ['unknown', 'own', 'own', 'own']
    assert mail_compose.written('bob', mine) == mail_compose.written('alice', theirs[-1]) == 'unknown'
    mail_compose.mark('bob', mine)
    assert mail_compose.written('alice', mine) == 'own'
    assert {owner: len(ids) for owner, ids in mail_compose._mails.items()} == {'alice': 1, 'bob': 3}


def test_an_answer_shows_whom_it_really_goes_to(client, server):  # noqa: F811
    account = connect(client).json()['id']
    base = f'/api/myai/mail/accounts/{account}'
    newest = client.get(base + '/messages').json()['messages'][0]
    asked = {'message_id': newest['id']}
    # Without the right to send there is nothing to answer with.
    assert client.get(base + '/reply-recipients', params=asked).status_code == 409
    assert client.post(base + '/send-access').status_code == 200
    for everyone in (False, True):
        shown = client.get(base + '/reply-recipients', params={**asked, 'reply_all': everyone})
        assert shown.status_code == 200, shown.text
        staged = client.post(
            base + '/send-approvals',
            json={'reply_to_message_id': newest['id'], 'html': '<p>Danke!</p>', 'reply_all': everyone},
        ).json()
        # Exactly the people the server then fixes for this answer.
        assert shown.json() == {key: staged['snapshot'][key] for key in ('to', 'cc', 'subject')}
        assert shown.json()['to'] and ADDRESS not in shown.json()['to'] + shown.json()['cc']
    client.owner['name'] = 'bob'
    assert client.get(base + '/reply-recipients', params=asked).status_code == 404


def test_a_saved_mail_draft_keeps_its_id():
    draft = {'account': '', 'to': '', 'cc': '', 'bcc': '', 'subject': '', 'body': 'Text'}
    assert MailDraft.model_validate({**draft, 'compose_id': 'a' * 32}).compose_id == 'a' * 32
    assert MailDraft.model_validate(draft).compose_id is None
    with pytest.raises(ValidationError):
        MailDraft.model_validate({**draft, 'compose_id': 'nope'})
    # The editor's drafts say that their text is Markdown; a draft from before the editor does not.
    assert MailDraft.model_validate({**draft, 'body_format': 'markdown'}).body_format == 'markdown'
    assert MailDraft.model_validate(draft).body_format is None
    with pytest.raises(ValidationError):
        MailDraft.model_validate({**draft, 'body_format': 'html'})
