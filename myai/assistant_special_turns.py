"""Turns that do not go to the chat model as they are: answers from the protocol or the settings
(myai.self_report) and the mode „Literaturrecherche“ (myai.literature_review).
"""

import hashlib

from fastapi import HTTPException

from myai.assistant_chat_run import _start_chat


def _start_self_report(
    owner, provider, record, body, context, message, session_id, client_message_id, question, request, answer_to=None
):
    """A saved turn whose answer and card come from the protocol or the settings (myai.self_report)."""
    from myai.context_sources import resolve_sources
    from myai.conversation_context import history_revision
    from myai.run_lifecycle import touch_conversation
    from myai.self_report import ACTIVITY, span_bounds

    kind, span = question
    report = {'kind': kind}
    if kind == ACTIVITY:
        since, until = span_bounds(span, body.get('timezone'))
        report.update(
            span=span,
            since=since.replace(microsecond=0).isoformat() + 'Z',
            until=until.replace(microsecond=0).isoformat() + 'Z',
        )
    language = body.get('response_language', 'de')
    if language == 'auto':
        language = 'en' if message.strip().lower().startswith('what ') else 'de'
    # A new chat started in a project lands in that project, like any other first answer.
    scope = {key: context[key] for key in ('project', 'project_id') if context.get(key)}
    project = resolve_sources(owner, scope, session_id, []) if scope else {}
    touch_conversation(owner, session_id)
    return _start_chat(
        owner,
        {
            'provider': provider,
            'model': record['model'],
            'base_url': record['base_url'],
            'key_digest': hashlib.sha256(record['key'].encode()).digest(),
            'session_id': session_id,
            'client_message_id': client_message_id,
            'answer_to': answer_to,
            'mode': 'chat',
            'history_snapshot': history_revision(owner, session_id) if session_id else None,
            'project_name': project.get('project_name'),
            'timezone': body.get('timezone'),
            # „auto“ follows the question: only the English forms are recognised in English.
            'response_language': language,
            'spoken': body.get('spoken') is True,
            'user_message': message,
            'messages': [{'role': 'user', 'content': message}],
            'self_report': report,
        },
        request=request,
    )


def _start_literature(
    owner, provider, record, body, context, message, session_id, client_message_id, request, answer_to=None
):
    """A turn of the mode „Literaturrecherche“ (myai.literature_review): the plan card or the run itself.

    Nothing of the chat goes to the model in this mode: no history, no memories, no documents.
    """
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.context_sources import resolve_sources
    from myai.conversation_context import history_revision
    from myai.literature_review import prepare_turn
    from myai.run_lifecycle import touch_conversation, web_revision

    if answer_to or body.get('attachments') or context.get('items') or context.get('document_id'):
        raise HTTPException(
            422, 'Die Literaturrecherche verwendet nur die Frage im Eingabefeld. Für alles andere nimm den Chat.'
        )
    approved_web_revision = web_revision(owner)
    if not (context.get('web', False) and web_enabled_for(owner)):
        raise HTTPException(409, WEB_DISABLED)
    job = prepare_turn(owner, body, message, session_id, {**record, 'provider': provider})
    # A new chat started in a project lands in that project, like any other first answer.
    scope = {key: context[key] for key in ('project', 'project_id') if context.get(key)}
    project = resolve_sources(owner, scope, session_id, []) if scope else {}
    touch_conversation(owner, session_id)
    return _start_chat(
        owner,
        {
            'provider': provider,
            'model': record['model'],
            'base_url': record['base_url'],
            'model_role': body.get('model_role'),
            'key_digest': hashlib.sha256(record['key'].encode()).digest(),
            'session_id': session_id,
            'client_message_id': client_message_id,
            'answer_to': None,
            'mode': 'literature',
            'history_snapshot': history_revision(owner, session_id) if session_id else None,
            'project_name': project.get('project_name'),
            'timezone': body.get('timezone'),
            'response_language': body.get('response_language', 'de'),
            'user_message': message,
            'messages': [{'role': 'user', 'content': message}],
            'web_enabled': True,
            'web_revision': approved_web_revision,
            'literature': job,
        },
        request=request,
    )
