"""P1: ein Auftrag (start_work) läuft mit der Persönlichkeit weiter, die ihn gestartet hat."""

import asyncio
import json

from test_agent_work_integration import body, frame_call, setup  # noqa: F401
from test_assistant_credentials import database, request  # noqa: F401
from test_context_memory_flow import _events
from test_persona_rights import persona, template
import myai.assistant as assistant
from myai import agent_work as work, agent_work_context, agent_work_routes as routes, persona_rights


def test_a_task_started_by_a_personality_resumes_only_as_that_personality(setup, monkeypatch):  # noqa: F811
    from myai.api import prefs_routes

    prefs_routes._save_for_user(
        'alice',
        {'persona_templates': [template('user-pruefer', 'Prüfer', {'web': False}), template('user-h', 'Helfer')]},
    )
    seen = []

    async def exercise():
        async def model(candidates, messages, **kwargs):
            if agent_work_context.current.get():
                seen.append((persona_rights.current.get() or {}).get('name'))
                if 'Am liebsten Bonn' not in json.dumps(messages, ensure_ascii=False):
                    yield frame_call(
                        'ask_user', {'question': 'Welche Stadt?', 'options': [{'label': 'Bonn'}, {'label': 'Köln'}]}
                    )
                else:
                    yield 'data: {"delta":"Erledigt."}\n\n'
            elif not any(message.get('role') == 'tool' for message in messages):
                yield frame_call('start_work', {'goal': 'Vergleiche fiktive Hotels.'})
            else:
                yield 'data: {"delta":"Der Auftrag läuft."}\n\n'
            yield 'data: [DONE]\n\n'

        monkeypatch.setattr('myai.engine.agent_loop.stream_llm_with_fallback', model)
        started = await assistant.chat(
            request(
                'alice',
                {'provider': 'together', 'message': 'Vergleiche fiktive Hotels.', 'persona': persona('Prüfer')},
            )
        )
        events = _events([chunk async for chunk in started.body_iterator])
        queued = next(e['data'] for e in events if e.get('type') == 'work_state')
        if tasks := tuple(routes._background.values()):
            await asyncio.wait_for(asyncio.gather(*tasks), 4)
        waiting = work.get('alice', queued['id'])
        assert waiting['turn_status'] == 'waiting'
        # The browser has Helfer selected now (or nobody): the task still answers as Prüfer.
        for number, (chosen, answer) in enumerate(((persona('Helfer'), 'Bonn?'), (None, 'Am liebsten Bonn'))):
            data = body(waiting, f'antwort-{number}', answer, persona=chosen)
            resumed = await routes.run_work(waiting['id'], request('alice', data))
            _ = [chunk async for chunk in resumed.body_iterator]
            waiting = work.get('alice', waiting['id'])
        assert waiting['state'] == 'done'

    asyncio.run(exercise())
    assert len(seen) == 3 and set(seen) == {'Prüfer'}, seen
