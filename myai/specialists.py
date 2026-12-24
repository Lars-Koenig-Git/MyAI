"""Role-bound delegation through the existing restricted agent loop.

No detached sessions, ambient provider discovery or additional data access.
"""

import asyncio
from contextlib import aclosing
import hashlib
import json
import re
import secrets
import copy

from fastapi import HTTPException

from myai.assistant_context import (
    WEB_DISABLED,
    active_web_request,
    approved_model,
    connection_check,
    seconds_left,
    specialist_request,
    specialist_mode,
    web_request,
)


SCHEMA = {
    "type": "function",
    "function": {
        "name": "delegate_task",
        "description": "Give a task to one of the listed helpers. It finishes after this task; no background updates.",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["research", "deep_research", "images"]},
                "task": {"type": "string", "description": "Self-contained task with only the necessary context."},
            },
            "required": ["role", "task"],
            "additionalProperties": False,
        },
    },
}

_SOCIAL_TURN = re.compile(
    r"(?:hallo|hi|hey|moin|guten (?:morgen|tag|abend)|hello|good (?:morning|evening)|"
    r"danke(?: schön| sehr)?|vielen dank|thanks(?: a lot)?|thank you|"
    r"(?:hallo|hi|hey)[,.! ]+wie geht(?:'|’)?s(?: dir)?|wie geht es dir|how are you)[.!? ]*",
    re.I,
)
_RESEARCH_ROLES = {'research', 'deep_research'}
MAX_RESEARCH_TASK = 8000
RESEARCH_ROUNDS = 15
RESEARCH_TOOL_CALLS = 30
RESEARCH_SECONDS = 6 * 60
WRITING_SECONDS = 90  # of the time left, for the result
MAX_RESEARCH_ANSWER = 24000


def can_search(owner):
    """Whether a search service is set up: without one the model gets no web search and is told so."""
    from myai.search_settings import search_available

    return search_available(owner)


def _available_roles(authority):
    roles = authority.get("roles", {})
    if not roles.keys() & _RESEARCH_ROLES:
        return roles
    owner = authority.get("owner")
    from myai.literature_tool import available as literature_available

    without = set()
    web = active_web_request(owner)
    if web is None:
        without = _RESEARCH_ROLES
    elif not can_search(web['owner']):
        # A helper that cannot search finds nothing; the literature alone is enough for „research“.
        without = {'deep_research'} if literature_available(web['owner']) else _RESEARCH_ROLES
    return {role: record for role, record in roles.items() if role not in without}


def tool_schema():
    schema = copy.deepcopy(SCHEMA)
    authority = specialist_request.get() or {}
    roles = list(_available_roles(authority))
    if authority.get("mode") == "deep_research":
        roles = [role for role in roles if role == "deep_research"]
    schema["function"]["parameters"]["properties"]["role"]["enum"] = roles
    return schema


def allowed_tools():
    """Discovery and execution share the same task-local allowlist."""
    allowed = set() if specialist_mode.get() else {"manage_todos", "manage_calendar"}
    if not specialist_mode.get():
        from myai.schedules import TOOL as SCHEDULES, running as schedule_running

        # Zeitpläne (A3); a planned request itself plans nothing further.
        if not schedule_running.get():
            allowed.add(SCHEDULES)
        from myai.document_permissions import documents_allowed

        if documents_allowed():
            allowed.add("manage_documents")
        from myai.memory_access import available_actions
        from myai.conversation_search import NAME, other_chats, summarised

        if available_actions():
            allowed.add("manage_memory")
        if other_chats() or summarised():
            allowed.add(NAME)
        from myai.app.mcp_chat import NAME as SERVICE_TOOL, offered as services_offered

        if (specialist_request.get() or {}).get('project_action'):
            allowed.add('project_action')
        if services_offered():
            allowed.add(SERVICE_TOOL)
        from myai import chat_files

        if chat_files.available():
            allowed.add(chat_files.TOOL)
        from myai.mail_tool import TOOL as MAIL_TOOL, offered as mail_offered

        # Mail im Chat (A2): reading only while mail follows the chat model, else only showing the search.
        if mail_offered((specialist_request.get() or {}).get('owner')):
            allowed.add(MAIL_TOOL)
        if (specialist_request.get() or {}).get('owner'):
            from myai.contact_tool import TOOL as CONTACT_TOOL
            from myai.photo_chat import TOOL as PHOTO_TOOL, offered as photos_offered
            from myai.theme_tool import TOOL as THEME_TOOL
            from myai.coding_tool import TOOL as CODING_TOOL, offered as coding_offered

            allowed.add(CONTACT_TOOL)
            allowed.add(THEME_TOOL)
            from myai.filemaker.tool import TOOL as FILE_TOOL

            # Fertige Dateien: the right is the one for new documents (context_preferences, persona_rights).
            allowed.add(FILE_TOOL)
            if photos_offered():
                allowed.add(PHOTO_TOOL)
            if coding_offered(specialist_request.get()['owner']):
                allowed.add(CODING_TOOL)
    if active_web_request() is not None:
        allowed.add("web_fetch")
        if can_search(active_web_request()['owner']):
            allowed.add("web_search")
        from myai.literature_tool import TOOL as LITERATURE, available as literature_available

        # Fachliteratur (Literatur 1): in the chat and for its research helper (N1 c), with web access and a
        # saved OpenAlex key.
        if specialist_mode.get() in (None, 'research') and literature_available(active_web_request()['owner']):
            allowed.add(LITERATURE)
            if not specialist_mode.get() and (specialist_request.get() or {}).get('mode') == 'chat':
                from myai.literature_review import PLAN_TOOL

                # N1 c: a skill or the person asks for a Literaturrecherche; the chat prepares only its plan.
                allowed.add(PLAN_TOOL)
    authority = specialist_request.get()
    if not specialist_mode.get():
        from myai.context_preferences import blocked_tools

        # Rechte je Bereich (A1): a switched-off area is neither offered nor run.
        allowed.difference_update(blocked_tools((authority or {}).get('owner')))
    from myai.agent_work_context import READING_TOOLS, current

    turn = web_request.get() or {}
    if (
        not specialist_mode.get()
        and not current.get()
        and authority
        and authority.get('mode') == 'chat'
        and authority.get('plain_text')
        and _SOCIAL_TURN.fullmatch(turn.get('message', '').strip())
    ):
        return frozenset()
    if not specialist_mode.get() and authority and authority.get("active") and _available_roles(authority):
        allowed.add("delegate_task")
    if not specialist_mode.get() and authority and authority.get("mode") == "deep_research":
        allowed.intersection_update({"delegate_task"})
    if not specialist_mode.get():
        from myai.schedules import running as schedule_running

        binding = current.get()
        if binding:
            if binding.get('from_chat'):
                allowed.intersection_update(READING_TOOLS)
            allowed.update({'ask_user', 'update_plan', 'delegate_team'})
        else:
            if authority and authority.get('active') and authority.get('mode') == 'chat' and not schedule_running.get():
                allowed.add('ask_user')
            if authority and authority.get('start_work'):
                allowed.add('start_work')
    from myai.automation_sources import narrowed

    # An automation uses only the places the person chose for it; that holds for its helpers too.
    return frozenset(narrowed(allowed))


def mode_instructions():
    """What holds because the person chose „Deep Research“, or ''."""
    if (specialist_request.get() or {}).get('mode') != 'deep_research':
        return ''
    return (
        'Die Person hat „Deep Research“ gewählt. Ruf für diese Frage delegate_task mit der Rolle deep_research auf. '
        'Gib dann dessen Bericht mit den Quellen wieder, auch was darin unsicher oder unvollständig ist.'
    )


def instructions(owner=None):
    """What the model is told about the helpers: for a helper its task, else which helpers there are."""
    if specialist_mode.get():
        from myai.literature_tool import TOOL as LITERATURE
        from myai.prompts import asked

        return asked(
            owner,
            'research',
            'Du bist der Helfer für diese eine Recherche. Du hast nur die Werkzeuge fürs Internet'
            + (f' und für Studien und Fachartikel {LITERATURE}' if LITERATURE in allowed_tools() else '')
            + '. Du kannst nichts anderes lesen, nichts ändern und niemanden beauftragen. Dein Ergebnis geht an '
            'MyAI zurück.',
        )
    roles = _available_roles(specialist_request.get() or {})
    if not roles:
        return ''
    available = '; '.join(f"{role}: {record['model']} ({record['provider']})" for role, record in roles.items())
    return (
        f'Helfer für delegate_task: {available}. '
        + (
            ''
            if 'images' in roles
            else 'Für neue Bilder ist kein Modell gewählt; das geht unter Einstellungen → Modelle → „Für einzelne '
            'Aufgaben ein anderes Modell wählen“. '
        )
        + 'Ein gezeigtes Bild anzusehen ist kein Auftrag, eines zu machen.'
    )


async def execute(
    block, owner=None, session_id=None, progress_cb=None, *, final_context=(), current_final_context=None
):
    authority = specialist_request.get()

    def fail(text):
        return ("delegate_task", {"error": text, "exit_code": 1})

    if (
        not authority
        or not authority.get("active")
        or authority.get("owner") != owner
        or specialist_mode.get()
        or not approved_model.get()
    ):
        return fail("Für diesen Auftrag ist keine Delegation erlaubt.")
    try:
        args = json.loads(block.content)
        if (
            not isinstance(args, dict)
            or set(args) != {"role", "task"}
            or args["role"] not in {"research", "deep_research", "images"}
            or not isinstance(args["task"], str)
            or not args["task"].strip()
            or len(args["task"]) > MAX_RESEARCH_TASK
        ):
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        return fail("Bitte Rolle und einen konkreten, begrenzten Auftrag angeben.")
    role = args["role"]
    if authority.get("mode") == "deep_research" and role != "deep_research":
        return fail("Im gewählten Deep-Research-Modus ist nur der Deep-Research-Auftrag erlaubt.")
    if role in _RESEARCH_ROLES and active_web_request(owner) is None:
        return fail(WEB_DISABLED)
    expected = authority.get("roles", {}).get(role)
    from myai.model_roles import connected_model, resolve_role

    if authority.get('own_research_model'):
        record = connected_model(owner, authority.get('chat_model'))
    else:
        record = resolve_role(
            owner,
            role,
            chat_model=authority.get("chat_model"),
            inherit_chat=not (role == 'deep_research' and authority.get('require_research_override')),
        )
    if role == "images" and not expected:
        return fail(
            "Bitte unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“ ein Bildmodell auswählen. Danach wird es bei Bildaufträgen automatisch verwendet."
        )
    if (
        not expected
        or not record
        or any(record.get(key) != expected.get(key) for key in ("provider", "model", "base_url", "api"))
        or not secrets.compare_digest(
            hashlib.sha256(record["key"].encode()).digest(), hashlib.sha256(expected["key"].encode()).digest()
        )
    ):
        return fail("Modellrolle fehlt oder hat sich geändert. Bitte Auswahl prüfen und erneut senden.")
    from myai.assistant_model_context import _model_unchanged

    def require_connection():
        if not _model_unchanged(owner, record, record):
            raise HTTPException(409, 'Modell oder Anbieter wurde geändert. Bitte erneut senden.')

    token = approved_model.set((record["base_url"], record["model"]))
    # The helper may use another provider than the chat: its own connection counts for its requests.
    check_token = connection_check.set(require_connection)
    mode_token = specialist_mode.set(role)
    try:
        if role == "images":
            from myai.role_images import generate_image

            result = await generate_image(owner, record, args["task"], session_id)
            return "delegate_task images", result
        if role == "deep_research":
            from myai.deep_research_bridge import run_deep_research

            result = await run_deep_research(
                owner,
                record,
                args["task"],
                language_instruction=authority.get("language_instruction", "Antworte auf Deutsch."),
                progress=progress_cb,
                final_context=final_context,
                current_final_context=current_final_context,
            )
            return "delegate_task deep_research", result
        from myai.context_usage import answer_tokens, window_info
        from myai.engine.agent_loop import stream_agent_loop
        from myai.engine.endpoint_resolver import build_headers
        from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY
        from myai.search_settings import BRAVE_KEY_REQUIRED, search_setup_message
        from myai.literature_tool import TOOL as LITERATURE, joined_cards

        messages = [
            {
                "role": "system",
                "content": UNTRUSTED_CONTEXT_POLICY
                + "\n"
                + authority.get("language_instruction", "Antworte auf Deutsch."),
            },
            {"role": "user", "content": args["task"]},
        ]
        window = window_info(record)[0]
        parts, sources, completed = [], [], False
        unfinished = False  # stopped at a limit; what was found by then still counts
        search_key_missing = False
        left = seconds_left()
        seconds = RESEARCH_SECONDS
        if left is not None:
            seconds = max(1, min(seconds, left - min(WRITING_SECONDS, left * 0.35)))
        literature = []  # the cards of „Fachliteratur suchen“, shown as one card under the answer
        try:
            async with asyncio.timeout(left):
                async with aclosing(
                    stream_agent_loop(
                        record["base_url"],
                        record["model"],
                        messages,
                        headers=build_headers(record["key"], record["base_url"]),
                        owner=owner,
                        max_rounds=RESEARCH_ROUNDS,
                        max_tool_calls=RESEARCH_TOOL_CALLS,
                        max_seconds=seconds,
                        max_tokens=answer_tokens(record["model"], record["base_url"], window),
                        context_length=window or 0,
                    )
                ) as stream:
                    async for chunk in stream:
                        if chunk.startswith("event: error"):
                            try:
                                detail = json.loads(chunk.partition('\ndata: ')[2])
                            except ValueError:
                                detail = None
                            if isinstance(detail, dict) and detail.get('code') == 'incomplete_output':
                                unfinished = completed = True
                                break
                            return fail("Recherchemodell hat die Anfrage abgelehnt oder ist nicht erreichbar.")
                        if chunk.startswith("data: [DONE]"):
                            completed = True
                            continue
                        if not chunk.startswith("data: "):
                            continue
                        try:
                            event = json.loads(chunk[6:])
                        except ValueError:
                            continue
                        if event.get("error"):
                            return fail("Recherchemodell konnte den Auftrag nicht abschließen.")
                        if event.get('type') == 'tool_output' and event.get('code') == BRAVE_KEY_REQUIRED:
                            search_key_missing = True
                        if (
                            event.get('type') == 'tool_output'
                            and event.get('tool') == LITERATURE
                            and event.get('exit_code') == 0
                            and isinstance(event.get('chat_cards'), dict)
                        ):
                            literature.append(event['chat_cards'])
                        if event.get("type") in {"rounds_exhausted", "budget_exceeded", "model_failed"}:
                            unfinished = True
                            continue
                        if isinstance(event.get("delta"), str) and not event.get("thinking"):
                            parts.append(event["delta"])
                            if sum(map(len, parts)) > MAX_RESEARCH_ANSWER:
                                unfinished = completed = True
                                break
                        if event.get("type") == "web_sources" and isinstance(event.get("data"), list):
                            for item in event["data"]:
                                if (
                                    isinstance(item, dict)
                                    and isinstance(item.get("url"), str)
                                    and len(sources) < 20
                                    and not any(s["url"] == item["url"] for s in sources)
                                ):
                                    sources.append({key: item[key] for key in ("title", "url") if key in item})
        except TimeoutError:
            unfinished = completed = True  # what was found by then still counts
        if search_key_missing and (not completed or not ''.join(parts).strip() or not sources):
            return "delegate_task research", {
                'exit_code': 1,
                'error': search_setup_message(owner),
                'code': BRAVE_KEY_REQUIRED,
            }
        answer = ''.join(parts).strip()[:MAX_RESEARCH_ANSWER]
        if unfinished and not answer and sources:
            answer = 'Gefundene Quellen:\n' + '\n'.join(f"- {s.get('title') or s['url']}: {s['url']}" for s in sources)
        if not completed or not answer:
            return fail("Recherchemodell hat kein vollständiges Ergebnis geliefert.")
        cards = joined_cards(literature)
        if not sources and not cards:
            return fail('Die Recherche hat keine bestätigten Webquellen geliefert.')
        result = {"output": answer, "exit_code": 0, "sources": sources}
        if cards:
            result['chat_cards'] = cards
        if search_key_missing or unfinished:
            hint = 'Hinweis: Die Recherche ist unvollständig. '
            if search_key_missing:
                hint += search_setup_message(owner)
                result['code'] = BRAVE_KEY_REQUIRED
            result.update(output=hint.strip() + '\n\n' + answer, partial=True)
        return "delegate_task research", result
    except TimeoutError:
        return fail("Der Spezialistenauftrag hat zu lange gedauert und wurde beendet.")
    except asyncio.CancelledError:
        raise
    except Exception as error:
        from myai.role_images import ImageGenerationError

        if isinstance(error, ImageGenerationError):
            return fail(str(error))
        return fail("Spezialistenauftrag fehlgeschlagen. Bitte Modell und Anbieter prüfen.")
    finally:
        specialist_mode.reset(mode_token)
        connection_check.reset(check_token)
        approved_model.reset(token)


async def stream_explicit_research(task, owner, session_id, *, final_context=(), current_final_context=None):
    """Use the saved research role for an explicit request and emit chat activity."""
    from myai.engine.agent_tools import ToolBlock

    tool = 'delegate_task'

    def event(kind, **fields):
        return 'data: ' + json.dumps({'type': kind, **fields}, ensure_ascii=False) + '\n\n'

    command = 'Deep Research'
    yield event('tool_start', tool=tool, command=command, round=1)
    progress = asyncio.Queue()
    block = ToolBlock(tool, json.dumps({'role': 'deep_research', 'task': task}))

    async def run():
        try:
            _, result = await execute(
                block,
                owner=owner,
                session_id=session_id,
                progress_cb=progress.put_nowait,
                final_context=final_context,
                current_final_context=current_final_context,
            )
            return result
        finally:
            progress.put_nowait(None)

    worker = asyncio.create_task(run())
    try:
        while (update := await progress.get()) is not None:
            yield event('tool_progress', tool=tool, **update)
        result = await worker
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    if result.get('sources'):
        yield event('web_sources', data=result['sources'])
    report = result.get('output') if result.get('exit_code') == 0 else None
    yield event(
        'tool_output',
        tool=tool,
        command=command,
        exit_code=result['exit_code'],
        output='Der Bericht steht im Chat.' if report else result.get('error', 'Die Recherche wurde unterbrochen.'),
        research_report=report,
        code=result.get('code'),
        **({'chat_cards': result['chat_cards']} if report and result.get('chat_cards') else {}),
    )
    yield 'data: [DONE]\n\n'
