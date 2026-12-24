"""Task-local attachment of saved work to the existing assistant execution."""

from contextvars import ContextVar
import json

from fastapi import HTTPException

current = ContextVar('myai_saved_work', default=None)
_active = {}


def attach(binding):
    key = (binding['owner'], binding['id'])
    _active[key] = binding


def detach(binding):
    key = (binding['owner'], binding['id'])
    if _active.get(key) is binding:
        del _active[key]
    binding['active'] = False


def revoke(owner, work_id):
    binding = _active.get((owner, work_id))
    if binding:
        binding['active'] = False
        task = binding.get('task')
        if task and not task.done():
            task.get_loop().call_soon_threadsafe(task.cancel)


def require_active(*, durable=False):
    binding = current.get()
    if not binding:
        return
    if not binding.get('active'):
        raise HTTPException(409, 'Dieser Auftrag wurde beendet oder durch eine neue Revision ersetzt.')
    if durable:
        from myai import agent_work

        if not agent_work.is_current(binding['owner'], binding['id'], binding['run_id'], binding['revision']):
            binding['active'] = False
            raise HTTPException(409, 'Der gespeicherte Auftrag ist nicht mehr aktuell.')


# What a job from a chat may look at: what the chat reads, never more. Changes among these only as a card (from_chat_job).
READING_TOOLS = frozenset(
    {
        'manage_calendar',
        'manage_contacts',
        'manage_documents',
        'manage_mail',
        'manage_memory',
        'manage_todos',
        'read_attachment',
        'search_chats',
        'search_literature',
        'web_fetch',
        'web_search',
    }
)


# The job's state in everyday words while it uses a tool.
_DOING = {
    'manage_calendar': 'Schaut in deinen Kalender.',
    'manage_contacts': 'Schlägt in deinen Kontakten nach.',
    'manage_documents': 'Liest in deinen Dokumenten.',
    'manage_mail': 'Sieht in deine Mails.',
    'manage_memory': 'Sieht im Gedächtnis nach.',
    'manage_todos': 'Schaut in deine Aufgaben.',
    'read_attachment': 'Liest eine Datei.',
    'search_chats': 'Sieht in früheren Chats nach.',
    'search_literature': 'Sucht Fachliteratur.',
    'web_fetch': 'Liest eine Webseite.',
    'web_search': 'Sucht im Web.',
}


def doing(tool):
    return _DOING.get(tool)


def from_chat_job():
    """A job given in a chat is running here: it reads, and whatever it would change waits for the person's click."""
    binding = current.get()
    return bool(binding and binding.get('from_chat'))


def refusal(tool):
    """The tool result when the person has since taken away what a running job would use; None otherwise. Asked at
    every single call, so what is switched off or „Alle anhalten“ holds at once."""
    binding = current.get()
    if not binding:
        return None
    from myai.assistant import _owner_preferences
    from myai.assistant_context import web_enabled_for
    from myai.automation_pause import paused
    from myai.context_preferences import blocked_tools

    owner = binding['owner']
    prefs = _owner_preferences(owner)
    reason = None
    if paused(owner):
        reason = '„Alle anhalten“ ist an.'
    elif tool in blocked_tools(owner):
        reason = 'Diesen Bereich hast du inzwischen abgeschaltet.'
    elif tool == 'manage_memory' and prefs.get('memory_enabled') is False:
        reason = 'Das Gedächtnis ist inzwischen ausgeschaltet.'
    elif tool == 'search_chats' and prefs.get('myai_previous_chats') is False:
        reason = 'Frühere Chats sind inzwischen ausgeschaltet.'
    elif tool in ('web_search', 'web_fetch', 'search_literature') and not web_enabled_for(owner):
        reason = 'Das Internet ist inzwischen ausgeschaltet.'
    if not reason:
        return None
    return {'error': f'{reason} Nichts ausgeführt.', 'exit_code': 1, 'blocked': True}


def arguments(binding):
    return (binding['owner'], binding['id'], binding['run_id'], binding['revision'])


def for_session(owner, session_id):
    if not session_id:
        return None
    from myai.base.database import AgentWork, Session
    from myai.assistant import SessionLocal

    db = SessionLocal()
    try:
        row = (
            db.query(AgentWork.id)
            .join(Session, AgentWork.session_id == Session.id)
            .filter(AgentWork.owner == owner, Session.owner == owner, AgentWork.session_id == session_id)
            .first()
        )
        return row[0] if row else None
    finally:
        db.close()


JOBS_FOR_PARENT = 5
# Characters of each field; the newest job's result may be longer, the next question is mostly about it.
_FIELDS = {'title': 120, 'goal': 1000, 'done_when': 600, 'status': 20, 'now': 600, 'result': 1200}
_NEWEST_RESULT = 4500
# All jobs together, as the JSON the chat gets. Long texts shrink first; what a waiting job asks stays.
TOTAL_CHARS = 12000
_OPTIONS = 8
_FLOOR = 80
_SHRINK = ('result', 'now', 'goal')  # then, only if still too long, what even a waiting job needs
_LAST = ('done_when', 'title')


def _for_parent(work, newest):
    limits = {**_FIELDS, 'result': _NEWEST_RESULT} if newest else _FIELDS
    data = {key: work[key][:limit] for key, limit in limits.items() if work.get(key)}
    question = work.get('question')
    if work['state'] == 'open' and isinstance(question, dict):
        options = [str(option.get('label', ''))[:120] for option in (question.get('options') or ())[:_OPTIONS]]
        data['question'] = {'text': str(question.get('question', ''))[:1000], 'options': options}
    return {**data, 'uncertain_action': work['uncertain_action']}


def _size(jobs):
    return len(json.dumps(jobs, ensure_ascii=False))


def _fit(jobs):
    """Shorten ``jobs`` in place until they fit ``TOTAL_CHARS``: the longest text of a field first, the open
    question of a job and its status are cut only last."""
    for fields in (_SHRINK, _LAST):
        for field in fields:
            for job in sorted(jobs, key=lambda job: len(job.get(field) or ''), reverse=True):
                text = job.get(field) or ''
                over = _size(jobs) - TOTAL_CHARS
                if over <= 0:
                    return
                if len(text) > _FLOOR:
                    # Quotes and line breaks count double in JSON, so cut a little more than the excess.
                    job[field] = text[: max(_FLOOR, len(text) - 2 * over)].rstrip() + '…'
    if _size(jobs) > TOTAL_CHARS:
        for job in sorted(
            jobs, key=lambda job: len(json.dumps(job.get('question') or {}, ensure_ascii=False)), reverse=True
        ):
            question = job.get('question')
            if _size(jobs) <= TOTAL_CHARS or not isinstance(question, dict):
                break
            if len(question.get('options') or ()) > 4:
                question['options'] = question['options'][:4]
        for job in sorted(jobs, key=lambda job: len((job.get('question') or {}).get('text') or ''), reverse=True):
            question = job.get('question')
            over = _size(jobs) - TOTAL_CHARS
            if over <= 0 or not isinstance(question, dict):
                break
            text = question.get('text') or ''
            if len(text) > _FLOOR:
                question['text'] = text[: max(_FLOOR, len(text) - 2 * over)].rstrip() + '…'


def for_parent(owner, session_id):
    """What the jobs given in this chat are doing, as information for its next answer; None without any.

    At most ``JOBS_FOR_PARENT``: first those that need the person, then those at work, then the newest; all
    together at most ``TOTAL_CHARS``."""
    from myai import agent_work
    from myai.engine.prompt_security import untrusted_context_message

    def rank(work):
        if work['state'] != 'open':
            return 2
        return 0 if work['uncertain_action'] or work['turn_status'] in agent_work.RESTING else 1

    works = [work for work in agent_work.list_work(owner, session_id) if work['parent_session_id'] == session_id]
    if not works:
        return None
    chosen = sorted(works, key=rank)[:JOBS_FOR_PARENT]  # list_work is newest first and the sort keeps that
    jobs = [_for_parent(work, work is works[0]) for work in chosen]
    _fit(jobs)
    return untrusted_context_message('Aufträge aus diesem Gespräch', json.dumps(jobs, ensure_ascii=False))


def source(binding):
    from myai import agent_work
    from myai.engine.prompt_security import untrusted_context_message

    work = agent_work.get(binding['owner'], binding['id'])
    data = {key: work.get(key) for key in ('goal', 'done_when', 'now', 'plan', 'question', 'result')}
    if binding.get('previous_question'):
        data['question'] = binding['previous_question']
    # The task's action ledger remains work state when general chat history is
    # disabled or compacted. Never hide a successful write after interruption.
    from myai.conversation_context import load_history

    receipts = []
    for message in load_history(binding['owner'], work['session_id']):
        events = message.get('metadata', {}).get('tool_events', [])
        if not isinstance(events, list):
            continue
        for event in events:
            if (
                not isinstance(event, dict)
                or event.get('status') == 'started'
                or type(event.get('exit_code')) is not int
                or event['exit_code'] != 0
            ):
                continue
            name = event.get('tool')
            if name not in {
                'manage_calendar',
                'manage_contacts',
                'manage_documents',
                'manage_mail',
                'manage_memory',
                'manage_notes',
                'manage_todos',
                'delegate_task',
            }:
                continue
            command = event.get('command', '')
            # A card shown counts like a change made: it is not shown a second time.
            if agent_work._tool(name, command)['effectful'] or event.get('confirmation') or event.get('mail_draft'):
                receipts.append({key: event.get(key) for key in ('tool', 'command', 'output', 'exit_code')})
    if len(json.dumps(receipts, ensure_ascii=False)) > 40000:
        raise HTTPException(
            413,
            'Dieser Auftrag hat zu viele Aktionsbelege für eine sichere Fortsetzung. Bitte prüfe das Ergebnis und beginne einen neuen Auftrag.',
        )
    data['already_completed_actions'] = receipts
    if agent_work.unclear(binding['owner'], binding['id']):
        data['unclear_action'] = 'Eine Aktion ist vielleicht schon ausgeführt. Wiederhole sie nicht; prüfe das Ziel.'
    return untrusted_context_message('Gespeicherter Arbeitsstand dieses Auftrags', json.dumps(data, ensure_ascii=False))
