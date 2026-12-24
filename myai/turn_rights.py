"""What the model may use in one chat turn: the rights its tools and its instructions are read from.

One place for the answer (``assistant_chat_run``) and for the preview on the page „Wissen und Verhalten“ (``turn_preview``), so the
preview shows what the answer would get.
"""

from contextlib import contextmanager
from dataclasses import dataclass


@dataclass
class TurnRights:
    specialist: dict
    chat_search: dict
    memory: dict


def web_rights(owner, session_id, pending, *, enabled):
    work = pending.get('saved_work') or {}
    rights = {
        'enabled': enabled,
        # The goal of a job or a clicked choice label written by the model is not the person's own message.
        'message': ''
        if work.get('goal_by_model') or pending.get('choice_from_card')
        else pending.get('user_message', ''),
        'language': pending.get('response_language'),
        'owner': owner,
        'active': True,
        # The chat whose addresses may be opened (web_addresses); a job's own chat can hold a goal
        # the model wrote, so there the chat it came from counts.
        'session_id': work.get('parent_session_id') if work else session_id,
        'known_addresses': bool(pending.get('known_addresses')),
    }
    if pending.get('web_sites'):
        # „Nur auf bestimmten Seiten“ of an automation (web_sites.check_page).
        rights['sites'] = pending['web_sites']
    return rights


@contextmanager
def turn_rights(
    owner,
    session_id,
    pending,
    web_authority,
    *,
    source_message_id=None,
    service_turn=None,
    start_work=None,
    request=None,
):
    """The rights of this turn for everything that runs inside; they end with it."""
    from myai import agent_work_context, chat_files, persona_rights
    from myai.app.mcp_chat import authority as service_authority
    from myai.assistant_context import specialist_request, web_request
    from myai.calendar_chat_preview import turn as calendar_turn
    from myai.conversation_search import MAX_READS, MAX_SEARCHES, authority as conversation_authority
    from myai.base.attachment_refs import AttachmentTool, attachment_tool
    from myai.engine.tools.calendar import local_calendar_only
    from myai.engine.user_time import bind_user_timezone
    from myai.memory_access import memory_authority
    from myai.permission_ask import refused as change_refused
    from myai.schedules import running as schedule_running

    specialist = {
        "owner": owner,
        "active": True,
        'plain_text': not pending.get('attachment_refs') and not pending.get('context_receipt'),
        "roles": pending.get("specialist_roles", {}),
        "chat_model": pending.get("chat_model"),
        "mode": pending.get("mode", "chat"),
        'require_research_override': pending.get('model_role') == 'deep_research',
        'own_research_model': pending.get('own_research_model') is True,
        'private_context': bool(
            pending.get('attachment_refs') or pending.get('context_receipt') or pending.get('history')
        ),
        "language_instruction": pending.get("language_instruction", "Antworte auf Deutsch."),
    }
    if (
        request is not None
        and specialist['mode'] == 'chat'
        and not pending.get('saved_work')
        and not pending.get('choice_from_card')
        and not pending.get('self_report')
        and not schedule_running.get()
    ):
        if action := getattr(getattr(request, 'state', None), 'project_action', None):
            specialist['project_action'] = action
    if start_work is not None:
        specialist['start_work'] = start_work
    chat_search = {
        'owner': owner,
        'session_id': session_id,
        'project_name': pending.get('project_name'),
        'active': pending.get('mode', 'chat') == 'chat',
        # „Frühere Chats“ is a right of its own; the summarised part of this chat can always be read again.
        'other_chats': bool(pending.get('previous_chats')),
        'remaining': MAX_SEARCHES,
        'matches': {},
        'reads_left': MAX_READS,
        'compacted_through': (pending.get('checkpoint') or {}).get('through_id'),
    }
    memory = {
        "owner": owner,
        "active": True,
        "session_id": session_id,
        "message": "" if pending.get("choice_from_card") else pending.get("user_message", ""),
        "read_enabled": bool(pending.get("memory_read_enabled")),
        # A job from a chat reads memories; what to keep the person says in a chat.
        "write_enabled": bool(pending.get("memory_write_enabled"))
        and not (pending.get('saved_work') or {}).get('from_chat'),
        "persona_name": pending.get("memory_persona_name", ""),
        'source_message_id': source_message_id,
        'own_messages': pending.get('own_messages', []),
        'foreign': bool(pending.get('foreign_context')),
        'foreign_earlier': bool(pending.get('foreign_earlier')),
        'history': pending['history'] if pending.get('history_active') else [],
    }
    work = pending.get('saved_work')
    files = {**(pending.get('chat_files') or {}), 'active': True}
    values = [
        (web_request, web_authority),
        # P1: the answering personality's own rights hold for every tool call of this turn.
        (persona_rights.current, pending.get('persona_limits')),
        (specialist_request, specialist),
        (service_authority, service_turn),
        (conversation_authority, chat_search),
        (memory_authority, memory),
        (chat_files.authority, files),
        (attachment_tool, AttachmentTool(chat_files.schema(pending), chat_files.execute)),
        (agent_work_context.current, work),
        (local_calendar_only, True),
    ]
    tokens = []
    try:
        for variable, value in values:
            tokens.append((variable, variable.set(value)))
        enters_appointments = (
            pending.get('mode') == 'chat'
            and not work
            and not schedule_running.get()
            and not pending.get('self_report')
            # P1, U5 B: who may not change appointments enters none, in a connected calendar neither.
            and persona_rights.allows('calendar')
            and change_refused(owner, 'calendar') is None
        )
        tokens.append((calendar_turn, calendar_turn.set({} if enters_appointments else None)))
        with bind_user_timezone(pending.get("timezone")):
            yield TurnRights(specialist, chat_search, memory)
    finally:
        for rights in (web_authority, specialist, chat_search, memory, files):
            rights['active'] = False
        for variable, token in reversed(tokens):
            variable.reset(token)
