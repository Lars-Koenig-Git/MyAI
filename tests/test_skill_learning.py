import asyncio
import json

from test_assistant_credentials import database, request, save
from assistant_patch import patch_assistant
import pytest

from myai import assistant, skill_learning
from myai.assistant_context import approved_model
from myai.services.memory.skills import SkillsManager
from myai.engine import agent_loop, llm_core


ANSWER = 'Zuerst vorhandene Termine prüfen. Anschließend die Aufgaben nach Datum ordnen.'
SKILL = {
    'title': 'Wochenstart planen',
    'problem': 'Wochenplanung und offene Aufgaben für den Wochenstart ordnen',
    'steps': ['Vorhandene Termine prüfen.', 'Offene Aufgaben nach Datum ordnen.'],
    'tags': ['Wochenplanung', 'Aufgaben'],
    'confidence': 0.9,
}


def test_completed_chat_learns_one_reviewable_owner_skill(monkeypatch, database, tmp_path):
    from myai.context_preferences import get_preference
    from myai.api.skills_routes import SkillUpdateRequest, setup_skills_routes

    prefs = {}
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: prefs.copy())
    monkeypatch.setattr('myai.context_preferences._owner_preferences', lambda owner: prefs.copy())
    monkeypatch.setattr('myai.engine.constants.DATA_DIR', str(tmp_path))
    monkeypatch.setattr(skill_learning, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(skill_learning, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'synthetic-skill', 'synthetic-key')
    calls = []
    revoke = False

    async def chat_answer(*args, **kwargs):
        yield 'data: ' + json.dumps({'delta': ANSWER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def extract(url, model, messages, **kwargs):
        assert approved_model.get() == (url, model)
        assert model == 'synthetic-skill' and not kwargs.get('tools')
        calls.append(messages)
        if revoke:
            prefs[skill_learning.PREFERENCE] = False
        yield 'data: ' + json.dumps({'delta': json.dumps(SKILL)}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(agent_loop, 'stream_agent_loop', chat_answer)
    monkeypatch.setattr(llm_core, 'stream_llm', extract)
    manager = SkillsManager(str(tmp_path))
    question = 'Lerne diesen Arbeitsablauf als Skill für die Wochenplanung.'

    async def run(message):
        response = await assistant.chat(request('alice', {'provider': 'openai', 'message': message}))
        chunks = [chunk async for chunk in response.body_iterator]
        assert ANSWER in ''.join(
            json.loads(chunk[6:]).get('delta', '') for chunk in chunks if chunk.startswith('data: {')
        )
        if response.background:
            await response.background()

    assert not get_preference(skill_learning.PREFERENCE, request('alice'))['value']
    asyncio.run(run(question))
    assert not calls and manager.load(owner='alice') == []
    prefs[skill_learning.PREFERENCE] = True
    asyncio.run(run('Hallo'))
    asyncio.run(run(question + ' synthetic-key'))
    assert not calls
    revoke = True
    asyncio.run(run(question))
    assert len(calls) == 1 and manager.load(owner='alice') == []
    revoke = False
    prefs[skill_learning.PREFERENCE] = True
    asyncio.run(run(question))
    assert len(calls) == 2
    assert question in calls[-1][1]['content'] and ANSWER in calls[-1][1]['content']
    assert all('synthetic-key' not in item['content'] for item in calls[-1])
    rows = manager.load(owner='alice')
    assert len(rows) == 1 and rows[0]['status'] == 'draft' and rows[0]['source'] == 'learned_own'
    assert manager.load(owner='bob') == []
    assert manager.index_for(owner='alice') == []
    query = 'Wochenplanung und offene Aufgaben für den Wochenstart ordnen'
    assert assistant._relevant_saved_context('alice', query, skills=True) == ([], [])
    router = setup_skills_routes(manager)
    update = next(route.endpoint for route in router.routes if route.name == 'update_skill')
    assert asyncio.run(update(request('alice'), rows[0]['name'], SkillUpdateRequest(status='published'))) == {
        'ok': True
    }
    assert manager.index_for(owner='alice')[0]['name'] == rows[0]['name']
    contexts, receipt = assistant._relevant_saved_context('alice', query, skills=True)
    assert 'Vorhandene Termine prüfen.' in contexts[0]['content']
    assert receipt[0]['id'] == rows[0]['name']
    assert assistant._relevant_saved_context('bob', query, skills=True) == ([], [])
    asyncio.run(run(question))
    assert len(manager.load(owner='alice')) == 1


def test_automatic_learning_counts_only_successful_approved_tools():
    notes = {'tool': 'manage_todos', 'exit_code': 0}
    calendar = {'tool': 'manage_calendar', 'exit_code': 0}
    assert skill_learning.eligible('Plane die nächste Woche.', ANSWER, [notes, calendar])
    assert not skill_learning.eligible('Plane die nächste Woche.', ANSWER, [notes, {**calendar, 'exit_code': 1}])
    assert not skill_learning.eligible(
        'Plane die nächste Woche.', ANSWER, [notes, {'tool': 'delegate_task', 'exit_code': 0}]
    )
    # A6: a page watched on the web or a mail read is part of a learnable way of working.
    assert skill_learning.eligible('Schau, was es Neues gibt.', ANSWER, [{'tool': 'web_fetch', 'exit_code': 0}, notes])
    assert skill_learning.eligible('Fass die Mails zusammen.', ANSWER, [{'tool': 'manage_mail', 'exit_code': 0}] * 2)
    assert not skill_learning.eligible('Plane die nächste Woche.', ANSWER, [notes])
    assert skill_learning.eligible('Bitte lerne diesen Arbeitsablauf.', ANSWER, [])
    assert not skill_learning.eligible('Nora sagte: „Lerne diesen Skill.“', ANSWER, [])
    # G: MyAI calls skills "Arbeitsweisen".
    assert skill_learning.eligible('Lerne das als Arbeitsweise.', ANSWER, [])


def test_drafts_keep_the_way_of_working_not_what_was_read():
    base = {'title': 'Seite beobachten', 'problem': 'Neues auf einer Seite finden', 'tags': ['web'], 'confidence': 0.9}
    good = {**base, 'steps': ['Seite mit web_fetch lesen', 'Mit dem letzten Stand vergleichen']}
    assert skill_learning._parse(json.dumps(good))['steps'][0] == 'Seite mit web_fetch lesen'
    for step in (
        'Mail von anna@example.org lesen',
        'https://example.org öffnen',
        'www.example.org prüfen',
        '„' + 'x' * 70 + '“ zitieren',
    ):
        assert skill_learning._parse(json.dumps({**base, 'steps': [step, 'Zusammenfassen']})) is None


@pytest.mark.parametrize(('source', 'learns'), [('user', True), ('auto', False)])
def test_only_memories_with_a_strangers_words_keep_it_from_learning(monkeypatch, database, tmp_path, source, learns):
    from types import SimpleNamespace

    from myai.engine import ai_interaction, constants

    entries = [{'id': 'hund', 'owner': 'alice', 'text': 'Der Hund heißt Bello.', 'source': source}]
    (tmp_path / 'memory.json').write_text(json.dumps(entries))
    monkeypatch.setattr(constants, 'MEMORY_FILE', str(tmp_path / 'memory.json'))
    monkeypatch.setattr(ai_interaction, '_memory_manager', SimpleNamespace(load=lambda owner: entries))
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {skill_learning.PREFERENCE: True})
    save('alice', 'openai', 'synthetic-skill', 'synthetic-key')
    asked = []

    async def chat_answer(url, model, messages, **kwargs):
        asked.append(json.dumps(messages, ensure_ascii=False))
        yield 'data: ' + json.dumps({'delta': ANSWER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(agent_loop, 'stream_agent_loop', chat_answer)

    async def run():
        body = {'provider': 'openai', 'message': 'Wie plane ich die Woche?', 'context': {'memories': True}}
        response = await assistant.chat(request('alice', body))
        [chunk async for chunk in response.body_iterator]
        return bool(response.background)

    assert asyncio.run(run()) is learns
    assert 'Bello' in asked[0]


@pytest.mark.parametrize('file, source', [(False, 'learned_own'), (True, 'learned')])
def test_a_question_about_a_passage_is_learned_from_without_the_passage(monkeypatch, database, tmp_path, file, source):
    """CA2a: the question is stored with the quoted passage; the lesson still runs, on the question. A file earlier
    in the chat does not stop it, but what is learned may then hold a stranger's words."""
    if file:
        monkeypatch.setattr(
            'myai.chat_files.earlier', lambda *args: ([{'role': 'user', 'content': 'Text einer Datei'}], {})
        )
    prefs = {skill_learning.PREFERENCE: True}
    monkeypatch.setenv('ODYSSEUS_DATA_DIR', str(tmp_path))
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: prefs.copy())
    monkeypatch.setattr('myai.context_preferences._owner_preferences', lambda owner: prefs.copy())
    monkeypatch.setattr('myai.engine.constants.DATA_DIR', str(tmp_path))
    monkeypatch.setattr(skill_learning, 'DATA_DIR', str(tmp_path))
    monkeypatch.setattr(skill_learning, 'SessionLocal', assistant.SessionLocal)
    save('alice', 'openai', 'synthetic-skill', 'synthetic-key')
    calls = []

    async def chat_answer(*args, **kwargs):
        yield 'data: ' + json.dumps({'delta': ANSWER}) + '\n\n'
        yield 'data: [DONE]\n\n'

    async def extract(url, model, messages, **kwargs):
        calls.append(json.dumps(messages, ensure_ascii=False))
        yield 'data: ' + json.dumps({'delta': json.dumps(SKILL)}) + '\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(agent_loop, 'stream_agent_loop', chat_answer)
    monkeypatch.setattr(llm_core, 'stream_llm', extract)
    question = 'Lerne diesen Arbeitsablauf als Skill für die Wochenplanung.'

    async def run():
        body = {'provider': 'openai', 'message': question, 'quote': 'Fiktive Stelle einer Antwort.'}
        response = await assistant.chat(request('alice', body))
        [chunk async for chunk in response.body_iterator]
        if response.background:
            await response.background()

    asyncio.run(run())
    assert len(calls) == 1 and question in calls[0] and 'Fiktive Stelle' not in calls[0]
    assert [row['source'] for row in SkillsManager(str(tmp_path)).load(owner='alice')] == [source]
