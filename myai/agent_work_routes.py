"""Explicit, owner-bound saved work over the existing chat and model choices."""

import asyncio
from contextlib import aclosing
from contextvars import Context
import json
from types import SimpleNamespace
import uuid

from fastapi import APIRouter, HTTPException, Request
from starlette.responses import StreamingResponse

from myai import agent_work, agent_work_context as context
from myai.assistant import _owner

router = APIRouter(prefix='/api/myai/assistant')
PROCESS_ID = str(uuid.uuid4())
_background = {}  # (owner, work id) -> the task running it here
MOST_RUNNING = 2
CONTINUE = 'Mach dort weiter, wo du aufgehört hast.'
_app = None
_loop = None
_owner_exists = None
_closing = False  # MyAI ends: what runs stays as it is and goes on at the next start
START_SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'start_work',
        'description': 'Start one saved, read-only task in the background. It shows its progress and answers in this chat.',
        'parameters': {
            'type': 'object',
            'properties': {'goal': {'type': 'string', 'description': 'What the user asked for, in short.'}},
            'required': ['goal'],
            'additionalProperties': False,
        },
    },
}


async def _body(request):
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültiger Auftragsinhalt') from None
    if not isinstance(body, dict):
        raise HTTPException(422, 'Ungültiger Auftragsinhalt')
    return body


def _state(work):
    return 'data: ' + json.dumps({'type': 'work_state', 'data': work}, ensure_ascii=False) + '\n\n'


def _cleanup(binding, result='Ausführung unterbrochen.'):
    if _closing:
        context.detach(binding)
        return
    try:
        agent_work.interrupt(*context.arguments(binding), result=result)
    except HTTPException as error:
        if error.status_code != 404:
            raise
    finally:
        context.detach(binding)


class WorkResponse(StreamingResponse):
    """Release a claimed work lease even if disconnect precedes body iteration."""

    def __init__(self, body, binding):
        super().__init__(body, media_type='text/event-stream')
        self.binding = binding

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            _cleanup(self.binding)


@router.get('/work')
async def list_work(request: Request):
    return {'items': agent_work.list_work(_owner(request))}


@router.post('/work')
async def create_work(request: Request):
    owner = _owner(request)
    body = await _body(request)
    if set(body) - {'request_id', 'goal', 'done_when', 'parent_session_id'}:
        raise HTTPException(422, 'Unbekannte Auftragsfelder')
    if isinstance(body.get('request_id'), str) and body['request_id'].startswith(agent_work.CHAT_CREATION_PREFIX):
        raise HTTPException(422, 'Reservierte Anfragekennung')
    return agent_work.create(
        owner, body.get('goal'), body.get('done_when', ''), body.get('request_id'), body.get('parent_session_id')
    )


@router.get('/work/{work_id}')
async def get_work(work_id: str, request: Request):
    return agent_work.get(_owner(request), work_id)


@router.get('/sessions/{session_id}/work')
async def conversation_work(session_id: str, request: Request):
    return {'items': agent_work.list_work(_owner(request), session_id)}


@router.post('/work/{work_id}/run')
async def run_work(work_id: str, request: Request):
    return await _run(work_id, request)


async def _run(work_id, request, *, by_myai=False):
    """One turn of a saved job. ``by_myai``: MyAI goes on by itself, so the words are not the person's own."""
    owner = _owner(request)
    body = await _body(request)
    work = agent_work.get(owner, work_id)
    text = body.get('input', '')
    if not isinstance(text, str) or len(text) > 8000:
        raise HTTPException(422, 'Bitte eine begrenzte Antwort für diesen Auftrag eingeben.')
    goal_by_model = by_myai or not text.strip() and work['from_chat']
    if not text.strip():
        if work['turn_status'] == 'queued':
            text = work['goal']
        else:
            raise HTTPException(422, 'Bitte ausdrücklich sagen, wie der Auftrag fortgesetzt werden soll.')
    payload = dict(body, input=text)
    previous_question = work.get('question')
    work, run_id, duplicate = agent_work.claim(
        owner, work_id, body.get('expected_revision'), body.get('request_id'), payload, PROCESS_ID
    )
    if duplicate:

        async def existing():
            yield _state(work)
            yield 'data: [DONE]\n\n'

        return StreamingResponse(existing(), media_type='text/event-stream')
    binding = {
        'owner': owner,
        'id': work_id,
        'run_id': run_id,
        'revision': work['revision'],
        'active': True,
        'from_chat': work['from_chat'],
        'goal_by_model': goal_by_model,
        'by_myai': by_myai,
        'previous_question': previous_question,
        'parent_session_id': work.get('parent_session_id'),
        'session_id': work['session_id'],
    }
    context.attach(binding)
    # Only authenticated server code can attach a work lease to a normal chat.
    job_only = {'request_id', 'expected_revision', 'input', 'despite_unclear'}
    chat_body = {key: value for key, value in body.items() if key not in job_only}
    chat_body.update(message=text, session_id=work['session_id'])

    class BoundRequest:
        state = request.state

        async def json(self):
            return chat_body

        def __getattr__(self, name):
            return getattr(request, name)

    token = context.current.set(binding)
    try:
        from myai.assistant import _clean_persona, chat

        # P1: the work answers as the personality that started it, never as the one chosen in the browser now.
        offered = body.get('persona')
        _clean_persona(offered)  # only a valid personality is fixed
        chat_body['persona'] = agent_work.fixed_persona(owner, work_id, offered)

        response = await chat(BoundRequest())
    except HTTPException as error:
        # The reason stays with the job: one started from a chat has nobody waiting for this answer.
        _cleanup(binding, str(error.detail))
        raise
    except BaseException:
        _cleanup(binding)
        raise
    finally:
        context.current.reset(token)

    async def output():
        binding['task'] = asyncio.current_task()
        errors, text_parts, done = [], [], False
        try:
            yield _state(work)
            async with aclosing(response.body_iterator) as stream:
                async for chunk in stream:
                    if not binding['active']:
                        break
                    value = chunk.decode() if isinstance(chunk, bytes) else chunk
                    for line in value.splitlines():
                        if line == 'data: [DONE]':
                            done = True
                        elif line.startswith('data: '):
                            try:
                                event = json.loads(line[6:])
                            except ValueError:
                                continue
                            if isinstance(event.get('delta'), str):
                                text_parts.append(event['delta'])
                            if event.get('error'):
                                errors.append(str(event['error']))
                    # The wrapper publishes its authoritative saved state before DONE.
                    if value.strip() != 'data: [DONE]':
                        yield chunk
            if binding['active']:
                result = ''.join(text_parts) or '\n'.join(errors)
                agent_work.finish(
                    *context.arguments(binding),
                    success=done and not errors,
                    result=result[:40000],
                    clear_question=not binding.get('question_received'),
                    partial=binding.get('partial', False),
                )
            yield _state(agent_work.get(owner, work_id))
            yield 'data: [DONE]\n\n'
        except asyncio.CancelledError:
            raise
        finally:
            _cleanup(binding)

    return WorkResponse(output(), binding)


class _Request:
    """The owner's own request of a job that goes on without a browser, handed to the normal run."""

    def __init__(self, app, owner, body):
        self.app = app
        self.state = SimpleNamespace(current_user=owner, api_token=False)
        self.cookies, self.headers, self._body = {}, {}, body

    async def json(self):
        return self._body

    async def is_disconnected(self):
        return False


def _start(owner, work_id, app, validate=None):
    """Run a queued job in this process."""
    key = (owner, work_id)

    async def consume():
        started_at = None
        try:
            taken = agent_work.take_run(owner, work_id)
            if not taken:
                return
            saved, message, started_at = taken
            if validate and not validate():
                agent_work.pause(owner, work_id)
                return
            work = agent_work.get(owner, work_id)
            by_myai = not message and work['applied_revision'] > 0
            payload = {
                **saved,
                'input': CONTINUE if by_myai else message,
                'expected_revision': started_at,
                'request_id': f'auto:{PROCESS_ID}:{started_at}',
            }
            from myai.run_lifecycle import is_running

            for _ in range(100):  # the turn that was just stopped in this chat ends first
                if not is_running(owner, work['session_id']):
                    break
                await asyncio.sleep(0.05)
            response = await _run(work_id, _Request(app, owner, payload), by_myai=by_myai)
            async with aclosing(response.body_iterator) as stream:
                async for _ in stream:
                    pass
        except HTTPException:
            # The run releases claimed leases on preflight errors and keeps the reason.
            pass
        finally:
            _background.pop(key, None)
            launch_queued(owner, app=app, done=(work_id, started_at))

    _background[key] = asyncio.create_task(consume(), context=Context())


def over_budget(owner, work_id):
    """Whether the monthly cap stops this job: reached, and the person has not said „Weiter“ past it this month."""
    from myai.usage_costs import _month, cap_reached

    return cap_reached(owner) and not agent_work.cap_allowed(owner, work_id, _month())


def set_aside_chat(owner, session_id):
    """The chat goes into the Papierkorb (its delete route runs in a thread): its jobs stop for now."""
    for work_id in agent_work.pause_for_session(owner, session_id):
        context.revoke(owner, work_id)


def set_aside_trashed(owner):
    """The same for chats that another device has put into the Papierkorb (after a sync)."""
    for session_id in agent_work.trashed_chats(owner):
        set_aside_chat(owner, session_id)


def launch_queued(owner=None, *, app=None, done=(None, None)):
    """Start what waits to run, as far as each person has room. Reads only when nothing waits.

    ``done``: the job that has just ended with this revision; if it is still queued as it was, it is not tried again."""
    app = app or _app
    if _closing:
        return
    from myai.automation_pause import paused

    for who, work_id in agent_work.queued(owner):
        if (who, work_id) in _background or sum(key[0] == who for key in _background) >= MOST_RUNNING:
            continue
        if _owner_exists and not _owner_exists(who):
            continue
        if work_id == done[0] and agent_work.get(who, work_id)['revision'] == done[1]:
            continue
        if paused(who):
            agent_work.held(who, work_id)
            continue
        if over_budget(who, work_id):
            agent_work.pause(who, work_id, reason=agent_work.CAP_REACHED)
            continue
        _start(who, work_id, app)


def start(app, owner_exists=None):
    """At the start of the server, after the database and the accounts: what a restart interrupted goes on."""
    global _app, _loop, _owner_exists, _closing
    _app, _loop, _owner_exists, _closing = app, asyncio.get_running_loop(), owner_exists, False
    launch_queued()


def soon(owner):
    """From another thread (the pause switch over the device sync): start what waits."""
    if _loop is not None and _loop.is_running():
        _loop.call_soon_threadsafe(launch_queued, owner)


def launch_from_chat(owner, session_id, message_id, goal, message, request, model_body, validate):
    """Start a bound child chat and consume its existing work stream in this process."""
    from myai.automation_pause import paused
    from myai.automation_sources import NO_WORK
    from myai.schedules import running

    if running.get():
        raise HTTPException(409, NO_WORK)
    if sum(key[0] == owner for key in _background) >= MOST_RUNNING:
        raise HTTPException(409, 'Es laufen bereits zwei Aufträge. Bitte warte oder stoppe einen davon.')
    creation = agent_work.CHAT_CREATION_PREFIX + message_id
    work = agent_work.create(owner, goal, '', creation, session_id)
    if work['turn_status'] != 'queued' or (owner, work['id']) in _background:
        return work
    agent_work.save_run(owner, work['id'], model_body, message)
    if paused(owner):
        return agent_work.held(owner, work['id'])
    _start(owner, work['id'], getattr(request, 'app', None), validate)
    return work


async def _end_turn(owner, work):
    """What runs for this job right now ends; the job's own state says what comes next."""
    from myai.run_lifecycle import cancel_owned_run

    context.revoke(owner, work['id'])
    await cancel_owned_run(owner, work['session_id'])
    task = _background.get((owner, work['id']))
    if task and task is not asyncio.current_task():
        await asyncio.wait({task}, timeout=5)


async def pause_owned(owner, work_id):
    work, changed = agent_work.pause(owner, work_id)
    if changed:
        await _end_turn(owner, work)
    return work


async def hold(owner):
    """„Alle anhalten“: every job of this person that runs or waits to start is set aside."""
    for work in agent_work.list_work(owner):
        if work['state'] == 'open' and work['turn_status'] in ('running', 'queued'):
            held, changed = agent_work.pause(owner, work['id'], held=True)
            if changed:
                await _end_turn(owner, held)


async def shutdown_background():
    global _closing
    _closing = True
    tasks = tuple(_background.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _background.clear()


async def stop_owned(owner, work_id, expected_revision=None):
    # Durable invalidation precedes cancellation of any running coroutine.
    work = agent_work.stop(owner, work_id, expected_revision)
    context.revoke(owner, work_id)
    from myai.permission_ask import lapse_job_cards

    lapse_job_cards(owner, work_id)
    from myai.run_lifecycle import cancel_owned_run

    await cancel_owned_run(owner, work['session_id'])
    launch_queued(owner)
    return work


@router.post('/work/{work_id}/pause')
async def pause_work(work_id: str, request: Request):
    return await pause_owned(_owner(request), work_id)


@router.post('/work/{work_id}/continue')
async def continue_work(work_id: str, request: Request):
    """„Weiter“, an answer or new directions: the job goes on in the background, with what the person said."""
    owner = _owner(request)
    body = await _body(request)
    fields = {'input', 'expected_revision', 'despite_unclear'}
    if set(body) - fields or not isinstance(body.get('input', ''), str):
        raise HTTPException(422, 'Unbekannte Auftragsfelder')
    from myai.usage_costs import _month, cap_reached

    work = agent_work.queue(
        owner,
        work_id,
        body.get('input', '').strip(),
        expected=body.get('expected_revision'),
        despite_unclear=body.get('despite_unclear'),
        cap_month=_month() if cap_reached(owner) else None,  # by hand: on purpose past the cap
    )
    await _end_turn(owner, work)
    from myai.automation_pause import paused

    if paused(owner):
        return agent_work.held(owner, work_id)  # „Alle fortsetzen“ starts it
    launch_queued(owner, app=getattr(request, 'app', None))
    return agent_work.get(owner, work_id)


@router.post('/work/{work_id}/stop')
async def stop_work(work_id: str, request: Request):
    owner = _owner(request)
    body = await _body(request)
    if set(body) - {'expected_revision'}:
        raise HTTPException(422, 'Unbekannte Abbruchfelder')
    return await stop_owned(owner, work_id, body.get('expected_revision'))


@router.post('/sessions/{session_id}/end')
async def end_conversation(session_id: str, request: Request):
    owner = _owner(request)
    from myai.assistant import _history

    _history(owner, session_id)  # Existing owner check; no second authorization store.
    from myai.run_lifecycle import cancel_owned_run

    await cancel_owned_run(owner, session_id)
    stopped = []
    own = context.for_session(owner, session_id)
    if own:
        await stop_owned(owner, own)
        stopped.append(own)
    for work in agent_work.list_work(owner, session_id):
        if work['parent_session_id'] == session_id and work['state'] == 'open':
            await stop_owned(owner, work['id'])
            stopped.append(work['id'])
    return {'stopped': stopped}
