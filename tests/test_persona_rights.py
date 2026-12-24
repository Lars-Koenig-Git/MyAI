"""P1: eigene Rechte je Persönlichkeit. Sie kann nur einschränken; geprüft wird bei jedem Werkzeugaufruf."""

import asyncio
import copy
import json

import pytest
from fastapi import HTTPException

from test_assistant_credentials import database, request, save  # noqa: F401
from assistant_patch import patch_assistant
from test_context_memory_flow import _isolate, _messages, _session
import myai.assistant as assistant
from myai import persona_rights
from myai.api.prefs_routes import _update_for_user

SENTENCE = 'Prüfer darf keine Mails und Kontakte lesen. Ändern unter Wissen und Verhalten → Persönlichkeit.'


def template(identifier, name, rights=None):
    item = {
        'id': identifier,
        'name': name,
        'system_prompt': f'Du bist {name}.',
        'inject_prefix': '',
        'inject_suffix': '',
        'temperature': 0.3,
        'max_tokens': 0,
        'enabled': True,
    }
    return {**item, 'rights': rights} if rights else item


def persona(name):
    return {
        'name': name,
        'system_prompt': '',
        'inject_prefix': '',
        'inject_suffix': '',
        'temperature': 1.0,
        'max_tokens': 0,
        'enabled': True,
    }


def limits(**rights):
    return {'name': 'Prüfer', 'rights': persona_rights.clean(rights)}


class Body:
    def __init__(self, value, owner='alice'):
        self.value = value
        self.state = type('State', (), {'current_user': owner})()

    async def json(self):
        return self.value


# Speicherformat und Auflösung ------------------------------------------------------------------------------------


def test_rights_are_only_restrictions_in_a_fixed_form():
    assert persona_rights.clean({'mail': False, 'calendar': 'read'}) == {'calendar': 'read', 'mail': False}
    for bad in ({'mail': True}, {'mail': None}, {'web': 'read'}, {'memory': False}, {'bank': False}, {'mail': 0}, []):
        with pytest.raises(ValueError):
            persona_rights.clean(bad)


def test_the_answering_personality_is_found_by_name_and_the_strictest_wins():
    prefs = {
        'persona_templates': [
            template('user-a', 'Prüfer', {'calendar': 'read'}),
            template('user-b', ' prüfer ', {'calendar': False, 'mail': 'read'}),
            template('user-c', 'Helfer'),
        ]
    }
    assert persona_rights.for_turn(prefs, persona('PRÜFER')) == {
        'name': 'PRÜFER',
        'rights': {'calendar': False, 'mail': 'read'},
    }
    assert persona_rights.for_turn(prefs, persona('Helfer')) is None
    assert persona_rights.for_turn(prefs, None) is None
    assert persona_rights.for_turn(prefs, persona('Unbekannt')) is None
    # Rights that cannot be read restrict everything (fail closed).
    broken = {'persona_templates': [template('user-x', 'Prüfer', {'mail': 'yes'})]}
    assert persona_rights.for_turn(broken, persona('Prüfer'))['rights'] == {
        area: choices[-1] for area, (_, choices) in persona_rights.AREAS.items()
    }


def test_a_personality_never_gets_more_than_myai():
    cap = persona_rights.cap
    assert cap('calendar', True, limits()) is True
    assert cap('calendar', None, limits(calendar='read')) == 'read'
    assert cap('calendar', True, limits(calendar=False)) is False
    assert cap('calendar', False, limits(calendar='read')) is False
    assert cap('calendar', 'read', limits(calendar='read')) == 'read'
    assert persona_rights.effective({'myai_allow_todos': True}, 'myai_allow_todos', limits(todos='read')) == 'read'
    assert persona_rights.blocked_tools(limits(web=False, mail=False)) == {
        'web_search',
        'web_fetch',
        'search_literature',
        'plan_literature_review',
        'manage_mail',
        'manage_contacts',
    }
    assert persona_rights.sentence('mail', limits(mail=False)) == SENTENCE
    assert persona_rights.sentence('mail', limits()) == ''


# Einstellungen und Protokoll ----------------------------------------------------------------------------------------


@pytest.fixture
def stored(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr('myai.action_log.persona_rights_changed', lambda owner, text: logged.append((owner, text)))
    logged = []
    _update_for_user(
        'alice',
        lambda prefs: prefs.update(persona_templates=[template('user-pruefer', 'Prüfer'), template('user-x', 'X')]),
        inherit_legacy=False,
    )
    return logged


def put(value):
    return asyncio.run(persona_rights.set_right(Body(value)))


def test_settings_change_a_right_log_it_and_keep_it_when_the_text_is_edited(stored):
    assert put({'template_id': 'user-pruefer', 'area': 'mail', 'value': 'no'}) == {
        'template_id': 'user-pruefer',
        'rights': {'mail': 'no'},
    }
    put({'template_id': 'user-pruefer', 'area': 'calendar', 'value': 'read'})
    assert stored == [
        ('alice', 'Rechte von „Prüfer“: Mails und Kontakte gar nicht'),
        ('alice', 'Rechte von „Prüfer“: Termine nur lesen, Mails und Kontakte gar nicht'),
    ]
    # Saving the same choice again is no change and no protocol line.
    put({'template_id': 'user-pruefer', 'area': 'calendar', 'value': 'read'})
    assert len(stored) == 2
    shown = persona_rights.get_rights(Body(None))
    assert shown['rights'] == {'user-pruefer': {'calendar': 'read', 'mail': 'no'}, 'user-x': {}}
    assert [item['area'] for item in shown['areas']] == list(persona_rights.AREAS)
    assert next(item for item in shown['areas'] if item['area'] == 'web')['choices'] == ['same', 'no']
    # Editing name, text or style in the persona window keeps what it may do.
    asyncio.run(assistant.save_persona_template(Body({**persona('Prüfer'), 'id': 'user-pruefer'})))
    [kept] = [
        item for item in assistant._owner_preferences('alice')['persona_templates'] if item['id'] == 'user-pruefer'
    ]
    assert kept['rights'] == {'calendar': 'read', 'mail': False}
    put({'template_id': 'user-pruefer', 'area': 'mail', 'value': 'same'})
    put({'template_id': 'user-pruefer', 'area': 'calendar', 'value': 'same'})
    assert stored[-1] == ('alice', 'Rechte von „Prüfer“: wie MyAI')
    [back] = [
        item for item in assistant._owner_preferences('alice')['persona_templates'] if item['id'] == 'user-pruefer'
    ]
    assert 'rights' not in back, 'without a restriction the template looks as before'


def test_settings_refuse_what_does_not_exist(stored):
    for bad, code in (
        ({'template_id': 'user-gone', 'area': 'mail', 'value': 'no'}, 404),
        ({'template_id': 'brainstorm', 'area': 'mail', 'value': 'no'}, 422),
        ({'template_id': 'user-pruefer', 'area': 'web', 'value': 'read'}, 422),
        ({'template_id': 'user-pruefer', 'area': 'mail', 'value': True}, 422),
        ({'template_id': 'user-pruefer', 'area': ['mail'], 'value': 'no'}, 422),
        ({'template_id': 'user-pruefer', 'area': 'mail'}, 422),
    ):
        with pytest.raises(HTTPException) as refused:
            put(bad)
        assert refused.value.status_code == code
    assert stored == []


def test_what_myai_itself_may_not_do_is_greyed_out(stored, monkeypatch):
    _update_for_user('alice', lambda prefs: prefs.update(myai_allow_mail=False), inherit_legacy=False)
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: False)
    areas = {item['area']: item['myai'] for item in persona_rights.get_rights(Body(None))['areas']}
    assert areas == {area: 'no' if area == 'web' else 'yes' for area in persona_rights.AREAS}, 'contacts are left'
    _update_for_user('alice', lambda prefs: prefs.update(myai_allow_contacts=False), inherit_legacy=False)
    areas = {item['area']: item['myai'] for item in persona_rights.get_rights(Body(None))['areas']}
    assert areas == {area: 'no' if area in ('mail', 'web') else 'yes' for area in persona_rights.AREAS}
    # The hint names the menu entry as it is called.
    assert persona_rights.get_rights(Body(None))['where'] == 'Einstellungen → Protokoll und Rechte'


def test_the_protocol_lists_the_change():
    from myai import action_log

    action_log.persona_rights_changed('carol', 'Rechte von „Prüfer“: Mails und Kontakte gar nicht')
    [entry] = action_log.entries('carol')
    assert (entry['summary'], entry['status'], entry['can_undo']) == (
        'Rechte von „Prüfer“: Mails und Kontakte gar nicht',
        'ausgeführt',
        False,
    )


# Geprüft auf dem Server, auf allen Wegen --------------------------------------------------------------------------


@pytest.mark.ask_first
def test_every_gate_follows_the_personality(monkeypatch):
    from myai import context_preferences, mail_tool, specialists
    from myai.assistant_context import active_web_request, specialist_mode, specialist_request, web_request
    from myai.memory_access import authorize, memory_authority
    from myai.permission_ask import refused

    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: {})
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {'myai_allow_calendar': True})
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: True)
    monkeypatch.setattr(mail_tool, 'available', lambda owner: True)
    tokens = [
        specialist_request.set({'owner': 'alice', 'active': True, 'mode': 'chat'}),
        web_request.set({'enabled': True, 'owner': 'alice', 'message': 'x'}),
        memory_authority.set({'owner': 'alice', 'active': True, 'session_id': 's', 'message': 'Merke dir: x'}),
    ]
    try:
        assert {'manage_mail', 'web_search'} <= specialists.allowed_tools()
        with_limits = persona_rights.current.set(limits(mail=False, web=False, calendar='read', memory='read'))
        try:
            # Discovery: neither the chat nor a research helper is offered mail or the web.
            assert not specialists.allowed_tools() & {'manage_mail', 'web_search', 'web_fetch'}
            assert active_web_request() is None
            helper = specialist_mode.set('research')
            try:
                assert not specialists.allowed_tools() & {'web_search', 'web_fetch'}
            finally:
                specialist_mode.reset(helper)
            # Execution: the tool itself refuses, and so do reading the mailbox and every change.
            result = asyncio.run(mail_tool.tool('{"action":"search"}', 'alice'))
            assert result['exit_code'] == 1
            from myai.mail_accounts import mail_reading_allowed

            assert mail_reading_allowed('alice') is False
            from myai.permission_ask import state, answering

            assert refused('alice', 'calendar')['error'].startswith('Prüfer darf Termine nur lesen, nicht ändern.')
            assert authorize('alice', 's', 'add').startswith('Prüfer darf sich nichts merken.')
        finally:
            persona_rights.current.reset(with_limits)
        assert mail_reading_allowed('alice') is True and refused('alice', 'calendar') is None
    finally:
        memory_authority.reset(tokens[2])
        web_request.reset(tokens[1])
        specialist_request.reset(tokens[0])


def test_a_personality_that_may_only_read_mails_prepares_none(monkeypatch):
    from myai import mail_tool

    monkeypatch.setattr(mail_tool, 'available', lambda owner: True)
    monkeypatch.setattr('myai.context_preferences._owner_preferences', lambda owner: {})
    token = persona_rights.current.set(limits(mail='read'))
    try:
        result = asyncio.run(mail_tool.tool('{"action":"draft","mailbox":1,"to":"a@example.org"}', 'alice'))
    finally:
        persona_rights.current.reset(token)
    assert result['exit_code'] == 1 and result['error'].startswith('Prüfer darf Mails und Kontakte nur lesen')


def test_every_call_over_several_rounds_is_checked(monkeypatch):
    import myai.engine.agent_loop as loop

    run = []
    calls = []

    async def todos(content, owner, session_id):
        run.append('manage_todos')
        return {'output': 'Keine offenen Aufgaben.', 'exit_code': 0}

    async def model(candidates, messages, **kwargs):
        calls.append((copy.deepcopy(messages), kwargs.get('tools') or []))
        name, arguments = {1: ('manage_todos', '{"action":"list"}'), 2: ('manage_mail', '{"action":"search"}')}.get(
            len(calls), (None, None)
        )
        if name:
            call = {'id': f'c{len(calls)}', 'name': name, 'arguments': arguments}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: {"delta":"Fertig."}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr('myai.action_log.todo_tool', todos)
    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    monkeypatch.setattr('myai.context_preferences._owner_preferences', lambda owner: {})

    async def turn():
        token = persona_rights.current.set(limits(mail=False))
        try:
            return [
                part
                async for part in loop.stream_agent_loop(
                    'https://api.openai.com/v1', 'gpt-test', [{'role': 'user', 'content': 'x'}], owner='alice'
                )
            ]
        finally:
            persona_rights.current.reset(token)

    asyncio.run(turn())
    assert run == ['manage_todos'], 'the mail call in round two never runs'
    assert SENTENCE in json.dumps(calls[2][0], ensure_ascii=False)


def test_an_automation_with_the_personality_gets_its_rights():
    from myai import schedules

    prefs = {'persona_templates': [template('user-pruefer', 'Prüfer', {'mail': False})]}
    body = schedules._personality({'persona': 'user-pruefer', 'instruction': 'Nur Neues.'}, prefs)
    assert persona_rights.for_turn(prefs, body) == {'name': 'Prüfer', 'rights': {'mail': False}}


# Ganze Chatzüge: zwei Persönlichkeiten in einem Chat, eine eingeschränkt -------------------------------------------


@pytest.fixture
def chat(monkeypatch, tmp_path):
    import myai.engine.agent_loop as loop
    from myai import mail_tool

    _isolate(monkeypatch, tmp_path)
    record = _session('alice', 'two-personas')
    _messages('two-personas', [('user', '@Helfer Hallo'), ('assistant', 'Hallo!')])
    _update_for_user(
        'alice',
        lambda prefs: prefs.update(
            persona_templates=[template('user-pruefer', 'Prüfer', {'mail': False}), template('user-helfer', 'Helfer')]
        ),
        inherit_legacy=False,
    )
    patch_assistant(monkeypatch, '_relevant_saved_context', lambda owner, message, **kwargs: ([], []))
    monkeypatch.setattr(mail_tool, 'available', lambda owner: True)
    reads = []

    async def mailbox(content, owner, timezone_name='Europe/Berlin'):
        reads.append(owner)
        return {'output': 'Eine neue Mail von Anna.', 'exit_code': 0}

    monkeypatch.setattr(mail_tool, 'tool', mailbox)
    sent = []

    async def model(candidates, messages, **kwargs):
        sent.append((copy.deepcopy(messages), [tool['function']['name'] for tool in kwargs.get('tools') or []]))
        if messages[-1]['role'] == 'user':
            call = {'id': f'mail-{len(sent)}', 'name': 'manage_mail', 'arguments': '{"action":"search"}'}
            yield 'data: ' + json.dumps({'type': 'tool_calls', 'calls': [call]}) + '\n\n'
        else:
            yield 'data: ' + json.dumps({'delta': str(messages[-1]['content'])[:200]}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(loop, 'stream_llm_with_fallback', model)
    body = {'provider': 'openai', 'model': 'gpt-4o', 'base_url': record['base_url'], 'session_id': 'two-personas'}

    def send(name, **fields):
        sent.clear()
        reads.clear()

        async def run():
            reply = await assistant.chat(
                request(
                    'alice',
                    {**body, 'message': f'@{name} Was gibt es Neues im Postfach?', 'persona': persona(name), **fields},
                )
            )
            return [json.loads(chunk[6:]) async for chunk in reply.body_iterator if chunk.startswith('data: {')]

        events = asyncio.run(run())
        assert not [event for event in events if event.get('error')], events
        return events

    send.sent, send.reads = sent, reads
    yield send
    assistant._active_sessions.discard('two-personas')


def test_a_personality_without_mail_is_refused_while_the_other_reads(chat):
    chat('Prüfer')
    assert chat.reads == [], 'the mail tool never ran for Prüfer'
    first_messages, offered = chat.sent[0]
    assert 'manage_mail' not in offered
    assert SENTENCE in json.dumps(first_messages, ensure_ascii=False), 'Prüfer knows the sentence to say'
    assert SENTENCE in json.dumps(chat.sent[1][0], ensure_ascii=False), 'the forced call got the sentence back'
    chat('Helfer')
    assert chat.reads == ['alice'] and 'manage_mail' in chat.sent[0][1]
    # Helfer's own instructions name no limit; Prüfer's earlier answer stays in the chat history.
    system = [message for message in chat.sent[0][0] if message['role'] == 'system']
    assert 'Prüfer darf' not in json.dumps(system, ensure_ascii=False)


def test_a_new_answer_of_the_personality_keeps_its_rights(chat):
    chat('Prüfer')
    question = next(
        message['id']
        for message in reversed(assistant.session_history('two-personas', request('alice'))['messages'])
        if message['role'] == 'user'
    )
    chat('Prüfer', new_version_of=question)
    assert chat.reads == [] and 'manage_mail' not in chat.sent[0][1]


def test_a_restriction_saved_during_a_turn_holds_at_the_next_call(stored):
    turn = persona_rights.for_turn(assistant._owner_preferences('alice'), persona('Prüfer'), owner='alice')
    assert turn['rights'] == {} and persona_rights.allows('mail', turn)
    put({'template_id': 'user-pruefer', 'area': 'mail', 'value': 'no'})
    assert persona_rights.blocked_tools(turn) == {'manage_mail', 'manage_contacts'}
    # A loosening holds from the next turn on; the running one keeps what held at its start.
    stricter = persona_rights.for_turn(assistant._owner_preferences('alice'), persona('Prüfer'), owner='alice')
    put({'template_id': 'user-pruefer', 'area': 'mail', 'value': 'same'})
    assert persona_rights.limit('mail', stricter) is False
    assert persona_rights.limit('mail', turn) is None


def test_the_personality_is_found_by_its_id_after_a_rename_and_by_a_name_written_differently():
    prefs = {'persona_templates': [template('user-a', 'Prüferin', {'mail': False}), template('user-c', 'Helfer')]}
    # The chat still sends the old name, but the id of the renamed personality: its rights hold.
    renamed = {**persona('Prüfer'), 'id': 'user-a'}
    assert assistant._clean_persona(renamed)['id'] == 'user-a'
    assert persona_rights.for_turn(prefs, assistant._clean_persona(renamed))['rights'] == {'mail': False}
    # The same name in another Unicode form or with invisible characters is the same personality.
    for written in ('Prüferin', 'Prü​ferin', 'Ｐrüferin', '⁠Prüferin­'):
        assert persona_rights.for_turn(prefs, persona(written))['rights'] == {'mail': False}, written
    # An id never loosens: Helfer's id with Prüferin's name keeps Prüferin's limits.
    assert persona_rights.for_turn(prefs, {**persona('Prüferin'), 'id': 'user-c'})['rights'] == {'mail': False}
    with pytest.raises(HTTPException):
        assistant._clean_persona({**persona('Prüfer'), 'id': '../x'})


def test_a_personality_without_documents_gets_none_read_ahead_or_selected(chat, monkeypatch):
    import myai.document_read as document_read

    _update_for_user(
        'alice',
        lambda prefs: prefs.update(persona_templates=[template('user-pruefer', 'Prüfer', {'documents': False})]),
        inherit_legacy=False,
    )
    monkeypatch.setattr(document_read, 'offered_documents', lambda message, latest: ['doc-1'])
    read = []
    monkeypatch.setattr(document_read, 'execute', lambda block, owner: read.append(owner) or (None, {'exit_code': 1}))
    events = chat('Prüfer')
    assert read == [], 'no document is read ahead for Prüfer'
    assert not [event for event in events if event.get('tool') == 'manage_documents']
    no_documents = 'Prüfer darf keine Dokumente lesen oder anlegen. Ändern unter Wissen und Verhalten → Persönlichkeit.'
    for context in ({'document_id': 'doc-1'}, {'items': [{'kind': 'note', 'id': 'n-1'}]}):
        if 'items' in context:
            _update_for_user(
                'alice',
                lambda prefs: prefs.update(persona_templates=[template('user-pruefer', 'Prüfer', {'todos': False})]),
                inherit_legacy=False,
            )
        with pytest.raises(HTTPException) as refused:
            asyncio.run(
                assistant.chat(
                    request(
                        'alice',
                        {
                            'provider': 'openai',
                            'message': '@Prüfer Fass das zusammen.',
                            'persona': persona('Prüfer'),
                            'context': context,
                        },
                    )
                )
            )
        expected = no_documents if 'document_id' in context else 'Prüfer darf keine Aufgaben lesen oder ändern.'
        assert refused.value.status_code == 403 and refused.value.detail.startswith(expected), refused.value.detail


@pytest.mark.ask_first
def test_what_myai_itself_may_not_do_points_to_its_own_rights_not_to_the_personality(monkeypatch):
    from myai import context_preferences
    from myai.memory_access import authorize, memory_authority
    from myai.permission_ask import refused

    own = {'myai_allow_calendar': 'read', 'myai_allow_todos': False, 'myai_memory_writes': 'read'}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: own)
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: own)
    monkeypatch.setattr('myai.assistant_context.web_enabled_for', lambda owner: True)
    turn = {**limits(calendar='read', todos=False, memory='read', mail=False), 'owner': 'alice'}
    turn['persona'] = {'name': 'Prüfer', 'id': None}
    memory = memory_authority.set({'owner': 'alice', 'active': True, 'session_id': 's', 'message': 'Merke dir: x'})
    token = persona_rights.current.set(turn)
    try:
        calendar = refused('alice', 'calendar')['error']
        assert 'Protokoll' in calendar and 'Persönlichkeiten' not in calendar, calendar
        assert persona_rights.refusal('manage_todos') is None, 'MyAI itself may not: its own refusal answers'
        assert 'Persönlichkeiten' not in authorize('alice', 's', 'add')
        # Where MyAI may, the personality's own sentence stays.
        assert persona_rights.refusal('manage_mail')['error'].startswith('Prüfer darf keine Mails und Kontakte lesen.')
    finally:
        persona_rights.current.reset(token)
        memory_authority.reset(memory)
