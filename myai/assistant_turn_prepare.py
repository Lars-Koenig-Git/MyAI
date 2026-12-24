"""Preparing one chat turn: check the request, gather its context and rights, and start the run."""

import asyncio
import hashlib
from zoneinfo import ZoneInfoNotFoundError

from fastapi import HTTPException

from myai.base.database import SessionLocal
from myai.engine.auth_helpers import require_privilege
from myai import chat_files, phone_model
from myai.memory_recall import semantic_enabled

from myai.assistant_base import _owner_preferences
from myai.assistant_turn_texts import MAX_MESSAGE_CHARS, spoken_instruction, thorough_instruction, TOO_LONG
from myai.assistant_providers import _PROVIDER_SPECS, PROVIDERS, _request_model, _with_context_window
from myai.assistant_model_context import (
    _require_writable_chat,
    _selected_context,
    _relevant_saved_context,
    _saved_context_revision,
    _context_while_connected,
    saved_context_current,
)
from myai.assistant_persona import _clean_persona
from myai.assistant_sessions import _client_turn_message_id
from myai.assistant_chat_run import _start_chat
from myai.assistant_special_turns import _start_self_report, _start_literature


# How often the saved context is gathered again when it changes meanwhile; then the last state read counts.
GATHER_TRIES = 3


def _turn_persona(body):
    persona = _clean_persona(body.get("persona"))
    return persona if persona and persona["enabled"] else None


async def _chat_turn(request, owner, body, *, answer_to=None, preview=None):
    """One turn of the chat. ``answer_to``: the saved question that gets a new answer (no new question row).

    ``preview`` (page „Wissen und Verhalten“, myai.turn_preview): called with what is ready instead of starting the answer; nothing
    is saved or asked. Its message may be empty.
    """
    from myai import persona_rights

    # P1: the answering personality's own rights (from its saved template, never from the request) hold while
    # this request prepares the turn; _start_chat carries them into the answer.
    limits = persona_rights.for_turn(_owner_preferences(owner), _turn_persona(body), owner=owner)
    token = persona_rights.current.set(limits)
    try:
        return await _prepared_turn(request, owner, body, limits, answer_to=answer_to, preview=preview)
    finally:
        persona_rights.current.reset(token)


async def _prepared_turn(request, owner, body, limits, *, answer_to=None, preview=None):
    from myai import persona_rights

    def document_check():
        # P1: a personality that may not use documents at all gets none into its context (a project's either).
        if persona_rights.limit('documents', limits) is False:
            return False
        return require_privilege(request, 'can_use_documents', fail_closed=True)

    client_message_id = _client_turn_message_id(owner, body['client_turn_id']) if 'client_turn_id' in body else None
    response_language = body.get("response_language", "de")
    if response_language not in ("de", "en", "auto"):
        raise HTTPException(422, "Antwortsprache muss de, en oder auto sein")
    spoken = body.get('spoken', False)
    if not isinstance(spoken, bool):
        raise HTTPException(422, 'Ungültige Angabe zur Sprachnachricht')
    thinking = body.get('thinking')
    if thinking not in (None, 'quick', 'thorough'):
        raise HTTPException(422, 'Ungültige Angabe zum Nachdenken')
    mode = body.get("mode", "chat")
    if mode not in ("chat", "deep_research", "literature"):
        raise HTTPException(422, "Ungültiger Recherchemodus")
    provider, message, session_id = body.get("provider"), body.get("message"), body.get("session_id")
    # Page „Wissen und Verhalten“ before a model is connected: the preview prepares the turn all the same, for no model.
    no_model = bool(preview) and provider is None
    if (
        not (no_model or (isinstance(provider, str) and provider in PROVIDERS))
        or not isinstance(message, str)
        or not (message.strip() or preview)
    ):
        raise HTTPException(422, "Anbieter und Nachricht angeben")
    if len(message) > MAX_MESSAGE_CHARS:
        raise HTTPException(422, TOO_LONG)
    if session_id is not None and (not isinstance(session_id, str) or len(session_id) > 100):
        raise HTTPException(422, "Ungültiges Gespräch")
    from myai.agent_work_context import current as work_current, for_session
    from myai.chat_quote import MAX_QUOTE_CHARS, QUOTE_LABEL, clean as clean_quote, trim as trim_quote

    # CA2a „Nachfragen“: the marked passage the question is about; reference for the model, never an instruction.
    try:
        quote = clean_quote(body.get('quote'))
    except ValueError:
        raise HTTPException(
            422, f'Die markierte Textstelle ist leer oder zu lang (höchstens {MAX_QUOTE_CHARS} Zeichen).'
        ) from None
    if quote and (mode != 'chat' or work_current.get()):
        raise HTTPException(422, 'Nachfragen zu einer Textstelle geht nur im normalen Chat.')
    if quote and not trim_quote(message):
        # Only invisible characters: the question could not be told from the quote when stored.
        raise HTTPException(422, 'Bitte schreib eine Frage zu der markierten Stelle.')

    session_folder = _require_writable_chat(owner, session_id)
    if session_id and not work_current.get() and for_session(owner, session_id):
        raise HTTPException(
            409, 'Dieses Gespräch gehört zu einem gespeicherten Auftrag. Bitte den Auftrag ausdrücklich fortsetzen.'
        )
    timezone_name = body.get("timezone")
    if timezone_name is not None:
        if not isinstance(timezone_name, str) or len(timezone_name) > 80:
            raise HTTPException(
                422, "Die Gerätezeitzone wird nicht erkannt. Bitte die Zeitzone in den Geräteeinstellungen prüfen."
            )
        try:
            from myai.engine.user_time import resolve_user_timezone

            resolve_user_timezone(timezone_name)
        except (ValueError, ZoneInfoNotFoundError):
            raise HTTPException(
                422, "Die Gerätezeitzone wird nicht erkannt. Bitte die Zeitzone in den Geräteeinstellungen prüfen."
            ) from None
    model_role = body.get("model_role")
    from myai.model_roles import connected_model, resolve_role

    if mode == 'deep_research' and model_role == 'deep_research':
        record = resolve_role(owner, model_role, inherit_chat=False)
        if (
            not record
            or record['provider'] != provider
            or record['model'] != body.get('model')
            or record['base_url'] != body.get('base_url')
        ):
            raise HTTPException(
                409,
                'Das Recherchemodell hat sich geändert. Bitte unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“ prüfen.',
            )
    elif no_model:
        record = {'model': '', 'base_url': '', 'key': ''}
    else:
        record = _request_model(owner, body)
    if not no_model and (
        not record or not record["model"] or (_PROVIDER_SPECS[provider]["requires_api_key"] and not record["key"])
    ):
        raise HTTPException(409, "Bitte zuerst Anbieter und Modell einrichten")
    on_phone = provider == phone_model.PROVIDER
    if on_phone and mode in ('deep_research', 'literature'):
        raise HTTPException(409, phone_model.TEXT_ONLY)
    from myai.schedules import running as schedule_running

    if mode == 'chat' and not preview and not schedule_running.get():
        # Mail rules follow the chat model unless a mail model is chosen (A2);
        # a planned request with the main model does not change that.
        try:
            from myai.mail_model import remember_chat_model

            remember_chat_model(owner, {**record, 'provider': provider})
        except (OSError, ValueError):
            pass
    context = body.get("context", {})
    if not isinstance(context, dict):
        raise HTTPException(422, "Ungültige Kontextauswahl")
    known_context = {
        "chat_history",
        "previous_chats",
        "items",
        "memories",
        "skills",
        "web",
        "project",
        "project_id",
        "document_id",
    }
    if set(context) - known_context:
        raise HTTPException(422, "Diese Kontextquelle wird nicht unterstützt")
    for key in ("chat_history", "previous_chats", "memories", "skills", "web", "project"):
        if key in context and not isinstance(context[key], bool):
            raise HTTPException(422, "Ungültige Kontextauswahl")
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.run_lifecycle import web_revision

    approved_web_revision = web_revision(owner)
    prefs = _owner_preferences(owner)
    web_enabled = context.get("web", False) and web_enabled_for(owner) and persona_rights.allows('web', limits)
    if mode == 'deep_research' and not persona_rights.allows('web', limits):
        raise HTTPException(409, persona_rights.sentence('web', limits))
    from myai.web_sites import run_sites

    try:
        # An automation with „Nur auf bestimmten Seiten“ sends its sites; they can only narrow web access.
        web_sites = run_sites(body.get('web_sites'))
    except ValueError:
        raise HTTPException(422, 'Ungültige Seitenliste.') from None
    if mode == 'literature':
        return _start_literature(
            owner, provider, record, body, context, message, session_id, client_message_id, request, answer_to
        )
    from myai.conversation_context import load_context, model_context
    from myai.engine.agent_tools.interaction_tools import is_ask_user_selection

    history_enabled = context.get('chat_history', True)
    history_with_metadata, summary, history_snapshot = load_context(owner, session_id, include_history=history_enabled)
    if answer_to and history_with_metadata and history_with_metadata[-1].get('id') == answer_to:
        # A new answer: its question is the current message, not part of the earlier conversation.
        history_with_metadata = history_with_metadata[:-1]
    latest_reply = history_with_metadata[-1] if history_with_metadata else {}
    previous_tools = (latest_reply.get('metadata') or {}).get('tool_events')
    # A clicked answer button holds the model's words: they start nothing the person would have to ask for.
    choice_from_card = bool(body.get('card_choice') is True) or (
        latest_reply.get('role') == 'assistant' and is_ask_user_selection(previous_tools, message)
    )
    # A question about a quoted passage always goes to the model: the fixed answers below would not see the quote.
    if (
        mode == 'chat'
        and not choice_from_card
        and not quote
        and not work_current.get()
        and not body.get('attachments')
        and not context.get('items')
        and not context.get('document_id')
    ):
        from myai.assistant_name import name_for
        from myai.self_report import question_kind

        # „Was hast du heute gemacht?“ / „Worauf hast du Zugriff?“: answered from MyAI's own
        # records as a fixed card, never by the model (myai.self_report).
        if self_question := question_kind(message, name_for(owner)):
            if preview:
                return preview(None, None)
            return _start_self_report(
                owner,
                provider,
                record,
                body,
                context,
                message,
                session_id,
                client_message_id,
                self_question,
                request,
                answer_to,
            )
    automatic_web_lookup = None
    if (
        mode == 'chat'
        and not choice_from_card
        and not quote
        and not work_current.get()
        and not body.get('attachments')
        and not context.get('items')
        and not context.get('document_id')
    ):
        from myai.web_access import automatic_page, automatic_query

        automatic_web_lookup = automatic_page(message) or automatic_query(message, explicit_only=not web_enabled)
        if not persona_rights.allows('web', limits):
            # P1: no lookup ahead of the model; the personality says it may not go into the web.
            automatic_web_lookup = None
    # L1b: the phone model has no web access; it answers such a request with one sentence.
    phone_tools_needed, automatic_web_lookup = (
        (bool(automatic_web_lookup), None) if on_phone else (False, automatic_web_lookup)
    )
    if not web_enabled:
        if mode == 'deep_research':
            raise HTTPException(409, WEB_DISABLED)
        # The model answers without the web and says so.
        automatic_web_lookup = None
    if mode == "deep_research":
        from myai.search_settings import BRAVE_KEY_REQUIRED, search_available, search_setup_message

        if not search_available(owner):
            raise HTTPException(409, {'code': BRAVE_KEY_REQUIRED, 'message': search_setup_message(owner)})
    # An automation reads only its chosen places, also when its chat lies in a project.
    if session_folder and not schedule_running.get() and not any(context.get(key) for key in ('project', 'project_id')):
        from myai.base.database import Project

        with SessionLocal() as db:
            attached = db.query(Project.id).filter_by(owner=owner, name=session_folder).first()
        if attached:
            context = {**context, 'project_id': attached.id}
    from myai import about_me

    # Page „Wissen und Verhalten“: in the chats of projects only with „Auch in Chats von Projekten“.
    in_project = any(context.get(key) for key in ('project', 'project_id'))
    if (in_project or (schedule_running.get() and session_folder)) and not about_me.in_projects(owner):
        context = {**context, 'memories': False}
    if mode == 'deep_research':
        from myai.specialists import MAX_RESEARCH_TASK

        if len(message.strip()) > MAX_RESEARCH_TASK:
            raise HTTPException(422, f'Der Rechercheauftrag darf höchstens {MAX_RESEARCH_TASK} Zeichen haben.')
        if body.get('attachments') or context.get('items'):
            raise HTTPException(
                422,
                'Deep Research verwendet den Auftrag im Eingabefeld. Für Anhänge und ausgewählte Einträge kannst du den Chat verwenden.',
            )
        context = {key: context[key] for key in ('project', 'project_id') if key in context}
        context.update(web=True, chat_history=False)
    for key in ("project_id", "document_id"):
        if key in context and (not isinstance(context[key], str) or not context[key].strip()):
            raise HTTPException(422, "Ungültige Kontext-ID")
    # O1 Paket 2: „Nichts über mich mitgeben“ – nothing of the person goes along in this chat, whatever the menu
    # says, and MyAI learns nothing from it (no memories, no working styles, not in the project sheet).
    # Before the first message there is no session yet, so the turn itself carries context.quiet = True.
    quiet_chat = about_me.is_quiet(owner, session_id) or (not session_id and context.get('quiet') is True)
    if context.get('memories') and quiet_chat:
        context = {**context, 'memories': False}
    selected_items = context.get("items", [])
    if not isinstance(selected_items, list) or len(selected_items) > 10:
        raise HTTPException(422, "Ungültige Kontextauswahl")
    # P1: what the person selected for the chat is read by the answering personality; one without the right says so.
    chosen_areas = [
        {'note': 'todos', 'calendar': 'calendar'}.get(item.get('kind'))
        for item in selected_items
        if isinstance(item, dict)
    ]
    chosen_areas += ['documents'] if context.get('document_id') else []
    if refused := next((area for area in chosen_areas if area and persona_rights.limit(area, limits) is False), None):
        raise HTTPException(403, persona_rights.sentence(refused, limits))
    selected_messages = _selected_context(owner, selected_items) if selected_items else []
    # Switched off (perhaps just now in another window, which this one does not know yet): the turn goes without.
    if context.get("memories") and prefs.get("memory_enabled") is False:
        context = {**context, 'memories': False}
    if context.get("skills") and prefs.get("skills_enabled") is False:
        context = {**context, 'skills': False}
    from myai.skill_recall import named_skill

    # A6: "Führe den Skill „…“ aus" uses that skill even when skills are not selected for the chat.
    named_skill_only = (
        not choice_from_card
        and not context.get('skills')
        and prefs.get('skills_enabled') is not False
        and bool(named_skill(message))
    )
    if named_skill_only:
        context = {**context, 'skills': True}
    from myai.context_preferences import context_settings
    from myai.chat_quote import split as split_quote
    from myai.schedules import AUTOMATIC

    uncertain_creations = (
        frozenset(
            event['creation_key']
            for event in previous_tools
            if isinstance(event, dict)
            and event.get('status') == 'started'
            and isinstance(event.get('creation_key'), str)
        )
        if latest_reply.get('role') == 'assistant' and isinstance(previous_tools, list)
        else frozenset()
    )
    history = [{"role": item["role"], "content": item["content"]} for item in history_with_metadata]
    model_history, checkpoint = model_context(history_with_metadata, summary) if history_enabled else ([], None)
    # What the person wrote themselves: no quote from a reply, no automation, no model-offered choice button.
    own_messages = []
    _prev_assistant_tools = None
    for item in history_with_metadata:
        if item['role'] == 'assistant':
            _prev_assistant_tools = (item.get('metadata') or {}).get('tool_events')
            continue
        if (
            item['role'] == 'user'
            and not item['content'].startswith(AUTOMATIC)
            and not is_ask_user_selection(_prev_assistant_tools, item['content'])
        ):
            own_messages.append((item.get('id'), split_quote(item['content'])[1]))
        _prev_assistant_tools = None
    persona = _turn_persona(body)
    persona_name = persona['name'] if persona else ''
    from myai.conversation_search import allowed_for_turn as previous_chats_allowed

    earlier_chats = previous_chats_allowed(context) and prefs.get('myai_previous_chats') is not False
    previous_chats = mode == 'chat' and earlier_chats
    switched_off = set()

    def saved_state():
        """What the saved context depends on: the person's switches and settings, and what is saved."""
        now = _owner_preferences(owner)
        memories = bool(context.get('memories')) and 'memories' not in switched_off
        skills = bool(context.get('skills')) and 'skills' not in switched_off
        return {
            'prefs': now,
            'memories': memories and now.get('memory_enabled') is not False,
            'skills': skills and now.get('skills_enabled') is not False,
            'semantic': semantic_enabled(now),
            'settings': context_settings(owner, prefs=now),
            'revision': _saved_context_revision(owner, persona_name, memories=memories, skills=skills),
        }

    async def saved_context(*, connected):
        """The memories and working styles for this message; gathered again, unnoticed, when they change meanwhile.

        Returns the messages, their receipt, what was taken and the state it was gathered from.
        """
        switched_off.clear()
        tries = 0
        while True:
            state, used = saved_state(), {}
            room = state['settings']['myai_memory_context_chars']
            options = dict(
                memories=state['memories'],
                skills=state['skills'],
                persona_name=persona_name,
                semantic=state['semantic'],
                history=history if context.get('chat_history', True) else [],
                threshold=state['settings']['myai_memory_threshold'],
                max_chars=room if not on_phone else min(room, phone_model.MEMORY_CHARS),
                cite_memory_sources=previous_chats,
                named_skill_only=named_skill_only,
                used=used,
            )
            found = (
                await _context_while_connected(request, owner, message, **options)
                if connected
                else await asyncio.to_thread(_relevant_saved_context, owner, message, **options)
            )
            now, tries = saved_state(), tries + 1
            gone = {key for key in ('memories', 'skills') if state[key] and not now[key]}
            unchanged = {**now, 'prefs': None} == {**state, 'prefs': None}
            if unchanged or (tries >= GATHER_TRIES and not gone):
                return *found, used, now
            if tries >= GATHER_TRIES:
                switched_off.update(gone)

    retrieved, retrieved_receipt, used_context, gathered = await saved_context(connected=True)
    prefs, recall_settings = gathered['prefs'], gathered['settings']
    context = {
        **context,
        **{key: gathered[key] for key in ('memories', 'skills') if context.get(key)},
    }
    source_selection = {key: context[key] for key in ("project", "project_id", "document_id") if context.get(key)}
    # AF3: the Projektlage goes with every chat answer in a project, not into a web research.
    about_options = {
        'memories': bool(context.get('memories')),
        'learned': prefs.get('memory_enabled') is not False,
    }
    source_options = {
        "question": message or ' ',
        "project_history": history_enabled and earlier_chats,
        "overview": mode == 'chat' and not quiet_chat,
        "timezone_name": timezone_name,
        "room": chat_files.room(
            _with_context_window(owner, {**record, 'provider': provider}),
            model_history,
            retrieved
            + selected_messages
            + about_me.chat_messages(owner, session_id, in_project=False, **about_options),
        ),
    }
    attachments = body.get("attachments", [])
    if not isinstance(attachments, list):
        raise HTTPException(422, "Ungültige Anhänge")
    resolved = {"messages": [], "receipt": [], "attachments": [], "content_blocks": [], "project_name": None}
    app = getattr(request, "app", None)
    upload_handler = getattr(getattr(app, "state", None), "upload_handler", None)
    if source_selection or attachments:
        try:
            from myai.context_sources import resolve_sources
        except ImportError:
            raise HTTPException(503, "Projekt-, Dokument- und Anhangkontext ist noch nicht verfügbar") from None
        # A long file takes seconds to read; the other chats go on meanwhile.
        resolved = await asyncio.to_thread(
            resolve_sources,
            owner,
            source_selection,
            session_id,
            attachments,
            upload_handler=upload_handler,
            document_access_check=document_check,
            **source_options,
        )
    # Files of earlier messages stay usable: what still fits goes along, the rest can be read.
    sent = {ref['attachment_id']: ref['name'] for ref in resolved.get('attachments', [])}
    used = sum(
        len(item['content'])
        for item in resolved['messages']
        if item.get('metadata', {}).get('source') == 'ausgewählte Datei'
    )
    file_messages, files = (
        await asyncio.to_thread(
            chat_files.earlier, owner, session_id, upload_handler, sent, source_options['room'] - used
        )
        if mode == 'chat' and history_enabled and not on_phone
        else ([], {})
    )

    def context_receipt():
        return (
            [{"type": item["kind"], "id": item["id"]} for item in selected_items]
            + retrieved_receipt
            + list(resolved.get("receipt", []))
        )

    receipt = context_receipt()
    from myai.memory_access import foreign_ids

    foreign_memories = foreign_ids(owner)
    # The person's own memories go along with nearly every question: they are no source of somebody else's words.
    sources = [item for item in receipt if item['type'] != 'memory' or item['id'] in foreign_memories]
    from myai.document_read import offered_documents

    previous_documents = (
        offered_documents(message, latest_reply)
        if mode == 'chat'
        and persona_rights.limit('documents', limits) is not False
        and history_enabled
        and not attachments
        and not context.get('document_id')
        and not automatic_web_lookup
        else []
    )
    from myai.skill_learning import PREFERENCE as SKILL_LEARNING, requested as requested_skill

    learn_skills = (
        mode == 'chat'
        and not quiet_chat
        and not on_phone
        and history_enabled
        and prefs.get(SKILL_LEARNING) is True
        and not resolved.get('attachments')
        and not sources
    )
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY

    instruction = [{"role": "system", "content": UNTRUSTED_CONTEXT_POLICY}]
    if any(item.get('type') == 'memory' for item in receipt):
        instruction.append(
            {
                'role': 'system',
                'this_turn': True,
                'content': (
                    'Nutze passende Erinnerungen, auch beim Suchen; schlag sie nicht noch einmal nach. Halte Menschen '
                    'mit gleichem Namen auseinander: Nimm, wen der Chat meint, oder frag. Verweise auf das '
                    'Quellgespräch einer Erinnerung, die du nutzt.'
                ),
            }
        )
    from myai.assistant_name import DEFAULT as DEFAULT_NAME, name_for

    assistant_name = name_for(owner)
    if assistant_name != DEFAULT_NAME and not (persona and persona["name"]):
        # U4: the person's own name for the assistant.
        instruction.append(
            {'role': 'system', 'content': f'Dein Name ist {assistant_name}. Stell dich mit diesem Namen vor.'}
        )
    persona_message = None
    if persona:
        persona_parts = []
        if persona["name"]:
            persona_parts.append("Dein Persona-Name ist " + persona["name"] + ".")
        if persona["system_prompt"]:
            persona_parts.append(persona["system_prompt"])
        if limits_text := persona_rights.instruction(limits):
            persona_parts.append(limits_text)
        if persona_parts:
            persona_message = {"role": "system", "content": "\n\n".join(persona_parts)}
            instruction.append(persona_message)
    from myai import prompts

    if rules := prompts.rules_message(owner):
        instruction.append(rules)
    language_instruction = prompts.asked(
        owner,
        'language',
        {
            'de': 'Antworte auf Deutsch.',
            'en': 'Antworte auf Englisch.',
            'auto': 'Antworte in der Sprache der aktuellen Nachricht; ist sie kurz oder gemischt, in ihrer '
            'Hauptsprache oder der des Gesprächs.',
        }[response_language],
    )
    instruction.append({"role": "system", "content": language_instruction})
    if spoken and mode == 'chat':
        # Only for a chat message from the voice mode: the reply is read aloud. Name and personality stay
        # above. Deep Research writes a report and keeps its own form.
        instruction.append({'role': 'system', 'content': spoken_instruction(owner)})
    from myai.mail_accounts import MAIL_READING_OFF, mail_reading_allowed

    if mode == 'chat' and not mail_reading_allowed(owner) and persona_rights.limit('mail', limits) is not False:
        # U5 E: switched off by the person; with this MyAI can say where.
        instruction.append({'role': 'system', 'content': 'Fragt die Person nach ihren Mails: ' + MAIL_READING_OFF})
    from myai import automation_sources

    if limits_of_run := automation_sources.instruction():
        instruction.append({'role': 'system', 'content': limits_of_run})
    if thinking == 'thorough' and mode == 'chat':
        instruction.append({'role': 'system', 'content': thorough_instruction(owner)})
    if (
        request is not None
        and mode == 'chat'
        and not on_phone
        and not work_current.get()
        and not choice_from_card
        and not schedule_running.get()
        and (session_id or resolved.get('project_name'))
    ):
        from myai.project_action import package_hint, prepare as prepare_project_action

        await prepare_project_action(
            request, owner, {'session_id': session_id, 'project_name': resolved.get('project_name')}
        )
        if getattr(getattr(request, 'state', None), 'project_action', None):
            if hint := await asyncio.to_thread(package_hint, request, owner, session_id, resolved.get('project_name')):
                instruction.append({'role': 'system', 'this_turn': True, 'content': hint})
    if mode in ('chat', 'work') and requested_skill(message):
        skill_instruction = (
            'Beschreibe die vorgeschlagene Arbeitsweise kurz. MyAI kann nach deiner Antwort einen '
            'Vorschlag unter Automationen → „Läuft, wenn ich es sage“ ablegen. Behaupte nicht, dass ein Vorschlag '
            'schon gespeichert wurde.'
            if learn_skills
            else 'Beschreibe die Arbeitsweise auf Wunsch. Zum Speichern ist ein Chat mit Verlauf und '
            '„Arbeitsweisen lernen“ unter Automationen → „Läuft, wenn ich es sage“ nötig. Behaupte keine Speicherung.'
        )
        instruction.append({'role': 'system', 'this_turn': True, 'content': skill_instruction})
    work_context_messages = []
    if session_id and history_enabled and mode == 'chat' and not work_current.get():
        from myai.agent_work_context import for_parent

        if jobs := for_parent(owner, session_id):
            work_context_messages.append(jobs)
    earlier_results = body.get('earlier_results') if schedule_running.get() else None
    if earlier_results:
        from myai.engine.prompt_security import untrusted_context_message

        # What earlier runs wrote may repeat a page or a mail: information to compare with, never an order.
        work_context_messages.append(
            untrusted_context_message('Frühere Ergebnisse dieser Automation, neueste zuerst', earlier_results)
        )
    decided = None
    if history_enabled:
        from myai import card_outcomes

        # „Bitte klicke noch auf die Karte“ in the history: what the person decided there since.
        decided = card_outcomes.message(owner, history_with_metadata)
        if decided:
            work_context_messages.append(decided)
    from myai.engine.prompt_security import untrusted_context_message as reference

    # O1 Paket 2: „Über dich“ – part 1 as the person's instruction, part 2 only as information.
    about_messages = (
        about_me.chat_messages(
            owner,
            session_id,
            in_project=bool(resolved.get('project_name')),
            **about_options,
        )
        if mode == 'chat' and not quiet_chat
        else []
    )
    from myai.engine.prompt_security import GUARD_OPEN
    from myai.memory_access import read_foreign
    from myai.web_addresses import PASTED_MAIL, only_own_words
    from myai.agent_work_context import current as saved_work, source as work_source

    binding = saved_work.get()
    if binding and (binding['owner'] != owner or binding['session_id'] != session_id):
        raise HTTPException(409, 'Der Auftrag gehört zu einem anderen Gespräch.')
    work_messages = [work_source(binding)] if binding else []

    def from_sources():
        """Everything of this turn that comes from its sources: what the model gets, and how far it is trusted."""
        content_blocks = resolved.get("content_blocks", [])
        current_content = [{"type": "text", "text": message}] + content_blocks if content_blocks else message
        shown = context_receipt()
        tail = (
            about_messages
            + selected_messages
            + retrieved
            + file_messages
            + resolved.get('messages', [])
            + work_context_messages
            + ([reference(QUOTE_LABEL, quote)] if quote else [])
            + [
                {'role': 'system', 'content': UNTRUSTED_CONTEXT_POLICY + '\n\n' + language_instruction},
                {'role': 'user', 'content': current_content},
            ]
        )
        return {
            'messages': instruction + work_messages + model_history + tail,
            'context_receipt': shown,
            'attachment_refs': resolved.get('attachments', []),
            'research_context': list(resolved['messages']) if mode == 'deep_research' else [],
            'foreign_context': bool(earlier_results or PASTED_MAIL.search(message))
            or any(item['type'] not in ('memory', 'skill', 'note', 'project') for item in shown),
            'foreign_earlier': bool(file_messages or checkpoint)
            or read_foreign(history_with_metadata)
            or any(GUARD_OPEN in str(item['content']) for item in retrieved),
            # web_addresses: a chat without anything foreign in it; automations and jobs stay with the known addresses.
            'known_addresses': (
                mode == 'chat'
                and not work_current.get()
                and not schedule_running.get()
                and checkpoint is None
                and not content_blocks
                and only_own_words(
                    history_with_metadata if history_enabled else [],
                    # The titles of the cards come from this chat: foreign where its messages are.
                    [item for item in tail if item is not decided],
                    '' if choice_from_card else message,
                    foreign_ids(owner),
                )
            ),
        }

    def resolve_again():
        return resolve_sources(
            owner,
            source_selection,
            session_id,
            attachments,
            upload_handler=upload_handler,
            document_access_check=document_check,
            **source_options,
        )

    async def renew_sources():
        """Before the model is asked: what changed meanwhile is gathered again. Returns the turn's new fields or None."""
        nonlocal retrieved, retrieved_receipt, used_context, selected_messages, selected_items, resolved
        renewed = False
        if not saved_context_current(owner, persona_name, used_context):
            retrieved, retrieved_receipt, used_context, _ = await saved_context(connected=False)
            renewed = True
        if selected_items:
            try:
                latest = _selected_context(owner, selected_items)
            except HTTPException:
                # Deleted in the meantime: the answer comes without it.
                latest, selected_items = [], []
            if latest != selected_messages:
                selected_messages, renewed = latest, True
        if source_selection or attachments:
            latest = await asyncio.to_thread(resolve_again)
            if latest != resolved:
                resolved, renewed = latest, True
        return from_sources() if renewed else None

    def gone_sources():
        """While the answer runs: the messages whose source was deleted or switched off meanwhile."""
        gone = []
        if not saved_context_current(owner, persona_name, used_context):
            gone += retrieved
        if selected_items:
            try:
                _selected_context(owner, selected_items)
            except HTTPException:
                gone += selected_messages
        if source_selection or attachments:
            try:
                left = {(item['type'], item['id']) for item in resolve_again()['receipt']}
            except HTTPException:
                left = set()
            if any((item['type'], item['id']) not in left for item in resolved['receipt']):
                gone += resolved['messages']
        return gone

    # P1: a personality that may not save memories learns nothing from this turn either.
    memory_writes = persona_rights.allows('memory', limits)
    research_roles = (
        ('deep_research',)
        if mode == 'deep_research'
        else (('research', 'deep_research', 'images') if web_enabled else ('images',))
    )
    chat_model = {**record, 'provider': provider} if model_role != 'deep_research' else None
    # An automation shows its model beforehand (schedules.shown_model): its thorough research runs with exactly that one.
    own_research_model = mode == 'deep_research' and chat_model is not None and bool(schedule_running.get())
    pending = {
        "provider": provider,
        "model": record["model"],
        "base_url": record["base_url"],
        "model_role": model_role,
        "language_instruction": language_instruction,
        "response_language": response_language,
        "mode": mode,
        'thinking': thinking,
        "chat_model": chat_model,
        "specialist_roles": {
            role: choice
            for role in research_roles
            if (
                choice := connected_model(owner, chat_model)
                if own_research_model
                else resolve_role(owner, role, chat_model=chat_model, inherit_chat=model_role != 'deep_research')
            )
        },
        'own_research_model': own_research_model,
        "key_digest": hashlib.sha256(record["key"].encode()).digest(),
        "session_id": session_id,
        'client_message_id': client_message_id,
        'answer_to': answer_to,
        "history": history,
        'own_messages': own_messages,
        'chat_files': {'owner': owner, 'handler': upload_handler, 'files': {**files, **sent}},
        "timezone": timezone_name,
        "user_message": message,
        "choice_from_card": choice_from_card,
        'quote': quote,
        "history_snapshot": history_snapshot,
        "history_active": context.get('chat_history', True),
        'context_settings': recall_settings,
        'previous_chats': previous_chats,
        'model_history': model_history,
        'checkpoint': checkpoint,
        'uncertain_creations': uncertain_creations,
        'offered_documents': previous_documents,
        'renew_sources': renew_sources,
        'gone_sources': gone_sources,
        "memory_read_enabled": context.get("memories", False) and prefs.get("memory_enabled") is not False,
        "memory_write_enabled": prefs.get("myai_memory_writes", True) is True and not quiet_chat and memory_writes,
        "quiet_chat": quiet_chat,
        'learn_skills': learn_skills,
        "memory_persona_name": persona_name,
        'persona_limits': limits,
        "web_enabled": web_enabled,
        "web_revision": approved_web_revision,
        'web_sites': web_sites,
        "automatic_web_lookup": automatic_web_lookup,
        "project_name": resolved.get("project_name"),
        "temperature": persona["temperature"] if persona else 0.3,
        # 0: as much as fits the model (context_usage.answer_tokens).
        "max_tokens": persona["max_tokens"] if persona else 0,
        **from_sources(),
    }
    if on_phone:
        pending['offered_documents'] = []
        pending['phone_tools_needed'] = bool(phone_tools_needed or previous_documents)
    if binding:
        pending['saved_work'] = binding
    elif mode == 'chat' and len(message) <= 8000 and not on_phone and not schedule_running.get():
        # (An automation starts no work in the background: automation_sources.NO_WORK.)
        # A named skill was added for this turn only; saved work keeps the chat's own choice.
        work_context = {**context, 'web': web_enabled, **({'skills': False} if named_skill_only else {})}
        if work_context.pop('project', False):
            work_context['project_id'] = next(item['id'] for item in receipt if item['type'] == 'project')
        pending['background_body'] = {
            'provider': provider,
            'model': record['model'],
            'base_url': record['base_url'],
            # The job keeps the model of this chat, whatever is chosen elsewhere before it starts.
            'model_role': 'chat',
            'timezone': timezone_name,
            'response_language': response_language,
            'context': work_context,
            'persona': persona,
            'attachments': attachments,
        }
    if preview:
        return preview(
            pending,
            {
                'instructions': instruction,
                'persona': persona,
                'persona_message': persona_message,
                'about': about_messages,
                'memories': used_context,
                'sources': resolved,
                'history': model_history,
                'document_check': document_check,
            },
        )
    from myai.run_lifecycle import touch_conversation

    touch_conversation(owner, (binding or {}).get('parent_session_id') or session_id)
    return _start_chat(owner, pending, document_check=document_check, request=request)
