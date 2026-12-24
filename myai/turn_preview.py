"""„Das bekommt das Modell zu lesen“ (page „Wissen und Verhalten“): what would go along with a question, without asking a model.

The selection is the one of a real message: ``assistant_turn_prepare`` prepares the turn up to its start, the rights
and the system prompt come from the same functions the answer uses (``turn_rights``, ``engine.agent_loop``). Nothing
is saved.
"""

import json
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from myai import about_me, phone_model, prompts
from myai.assistant_base import _owner_preferences
from myai.assistant_model_context import _own_memories, _own_skills, _read_memories

router = APIRouter(prefix='/api/myai/brain', tags=['brain'])

# What always goes along and nobody changes, as the page „System-Prompt“ shows it: key -> (name, why).
LOCKED = {
    'guard': (
        'Schutz vor fremden Befehlen',
        'Damit niemand MyAI über eine Webseite oder eine Mail etwas befehlen kann.',
    ),
    'time': ('Datum und Uhrzeit', 'Damit MyAI weiß, wann „morgen“ ist.'),
    'state': ('Was gerade geht', 'Damit MyAI weiß, was in diesem Chat an ist und was aus.'),
    'format': (
        'So gibt das Modell ein Ergebnis zurück',
        'Damit MyAI versteht, was das Modell tun will. Mit anderen Worten ginge nichts mehr.',
    ),
    'tools': (
        'Werkzeuge',
        'Damit das Modell weiß, wie es Kalender, Mails und alles andere bedient.',
    ),
}
# What MyAI may look up while it answers: (tools, name).
_LOOKUPS = (
    (('web_search', 'web_fetch'), 'Internet'),
    (('manage_calendar',), 'Kalender'),
    (('manage_todos',), 'To-dos'),
    (('manage_documents',), 'Dokumente'),
    (('manage_mail',), 'Mails'),
    (('manage_contacts',), 'Kontakte'),
    (('search_photos',), 'Fotos'),
    (('search_chats',), 'frühere Chats'),
    (('project_action',), 'freigegebene Projektdienste'),
    (('read_attachment',), 'Dateien aus diesem Chat'),
    (('search_literature',), 'Fachartikel'),
)


def _and(names):
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' und ' + names[-1]


def _number(count, one, many):
    return f'1 {one}' if count == 1 else f'{count} {many}'


def _text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(part['text'] if part.get('type') == 'text' else '[Bild]' for part in content)


def _tools(owner, pending):
    """The tools of this turn and whether the model gets them as schemas."""
    from myai.engine.agent_loop import native_tools, turn_tools

    if pending['provider'] == phone_model.PROVIDER:
        return frozenset(), False
    allowed, _policy, disabled = turn_tools(owner)
    return allowed - disabled, native_tools(pending['base_url'], pending['model'])


def _saved(owner, pending):
    """What is saved of the person: memories (those of the answering personality included) and working styles."""
    from myai.engine.constants import DATA_DIR, MEMORY_FILE
    from myai.services.memory.skills import SkillsManager

    memories = _own_memories(_read_memories(Path(MEMORY_FILE)), owner, pending['memory_persona_name'])
    return (
        [entry for entry in memories if not entry.get('superseded_by')],
        _own_skills(SkillsManager(str(DATA_DIR)), owner),
    )


def _on_phone(owner, pending):
    """All a model on the phone gets to read, as one text; None for any other model."""
    if pending['provider'] != phone_model.PROVIDER:
        return None
    try:
        sent, _room = phone_model.prepare(pending['messages'], pending['model'], max_tokens=1024, owner=owner)
    except HTTPException:
        return ''
    return '\n'.join(_text(message['content']) for message in sent)


def _items(owner, pending, parts, sent):
    """The lines of the preview: what goes along, where it belongs and why.

    side 'you' is „Wissen“ (what MyAI knows of the person), 'model' is „Verhalten“ (how it answers, what it may do).
    """
    from myai.assistant_name import name_for

    items = []

    def add(side, name, text='', *, fits=False, kind=''):
        items.append({'side': side, 'kind': kind, 'name': name, 'text': text, 'fits': fits})

    def goes(text):
        return sent is None or text in sent

    add('model', 'System-Prompt', f'Die Regeln von {name_for(owner)}', kind='prompt')
    rules = prompts.text(owner, prompts.RULES)
    if rules and goes(rules):
        add('model', 'Eigene Regeln', rules, kind='mine')
    if (persona := parts['persona']) and goes(persona['system_prompt']):
        add('model', persona['name'] or 'Dein Antwortstil', persona['system_prompt'], kind='persona')
    if parts['about']:
        page = about_me.stored(owner)
        if any(message['role'] == 'system' for message in parts['about']) and goes(page['mine']['text']):
            add('you', 'Von dir geschrieben', page['mine']['text'], kind='mine')
        if any(message['role'] != 'system' for message in parts['about']):
            for line in about_me.sections(page):
                if line['text'] and not line['gone'] and goes(line['text']):
                    add('you', line['text'], kind='memory')
    texts, always = dict(parts['memories'].get('memories', ())), parts['memories'].get('always', ())
    for entry in pending['context_receipt']:
        kind, name = entry['type'], entry.get('name') or ''
        if kind == 'memory':
            fits = sent is not None or entry['id'] not in always
            add('you', texts.get(entry['id'], name), fits=fits, kind='memory')
        elif kind == 'skill':
            add('you', f'Arbeitsweise „{name}“', fits=True, kind='skill')
        elif kind == 'project':
            add('you', f'Projekt „{name}“', 'Anweisungen und Überblick', kind='project')
        elif kind == 'project_source':
            always_sent = str(entry['id']) in parts['sources'].get('always', ())
            add('you', f'„{name}“ aus dem Projekt', fits=not always_sent, kind='document')
        elif kind == 'document':
            add('you', f'Das geöffnete Dokument „{name}“', kind='document')
        else:
            add('you', {'calendar': 'Der gewählte Termin', 'note': 'Das gewählte To-do'}.get(kind, name), kind=kind)
    if pending['offered_documents']:
        add('you', 'Die Dokumente aus der letzten Antwort', fits=True, kind='document')
    if parts['history']:
        add('you', 'Dieser Chat', _number(len(parts['history']), 'Nachricht bisher', 'Nachrichten bisher'), kind='chat')
    if lookup := pending['automatic_web_lookup']:
        target = lookup.get('url') or lookup.get('query')
        add('model', 'Internet', f'Sucht vor der Antwort: „{target}“', fits=True, kind='web')
    return items


def _left_out(owner, pending, question, quiet):
    """One sentence about what stays out, or ''."""
    prefs = _owner_preferences(owner)
    memories, skills = _saved(owner, pending)
    taken = {entry['id'] for entry in pending['context_receipt'] if entry['type'] == 'memory'}
    sentences = len(memories) - len(taken)
    ways = len(skills) - sum(1 for entry in pending['context_receipt'] if entry['type'] == 'skill')
    out, off = [], []
    if quiet:
        off.append('alles über dich')
    elif prefs.get('memory_enabled') is False:
        off.append('was MyAI sich gemerkt hat')
    elif not pending['memory_read_enabled']:
        off.append('alles über dich in Projekten')
    elif sentences > 0:
        out.append(
            _number(sentences, 'anderer Satz über dich', 'andere Sätze über dich')
            if taken
            else _number(sentences, 'Satz über dich', 'Sätze über dich')
        )
    if prefs.get('skills_enabled') is False:
        off.append('Arbeitsweisen')
    elif ways > 0:
        out.append(_number(ways, 'Arbeitsweise', 'Arbeitsweisen'))
    result = ''
    if out:
        one = len(out) == 1 and out[0].startswith('1 ')
        fits = (
            '' if not question else ' Das passt nicht zu dieser Frage.' if one else ' Sie passen nicht zu dieser Frage.'
        )
        result = f'Nicht dabei: {_and(out)}.{fits}'
    if off:
        result += (' ' if result else '') + f'Abgestellt: {_and(off)}.'
    return result


def _lookups(owner, tools):
    from myai.conversation_search import other_chats
    from myai.mail_tool import available as mail_available

    names = [
        name
        for wanted, name in _LOOKUPS
        if tools & set(wanted)
        and (name != 'Mails' or mail_available(owner))
        and (name != 'frühere Chats' or other_chats())
    ]
    return f'Darf es zusätzlich nachsehen: {_and(names)}.' if names else ''


def _tool_texts(tools):
    from myai.engine.agent_loop import _myai_tool_schemas

    return '\n\n'.join(
        f'{item["name"]}: {item.get("description", "")}\n' + json.dumps(item.get('parameters', {}), ensure_ascii=False)
        for item in (schema['function'] for schema in _myai_tool_schemas(tools))
    )


def _locked(pending, tools, native):
    """What goes along with this question that nobody can change: [{'key', 'name', 'why', 'text'}]."""
    from myai.engine.agent_loop import system_prompt_parts
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY
    from myai.engine.user_time import current_datetime_context_message_for_tz, get_user_tz_name

    texts, zone = {'guard': [UNTRUSTED_CONTEXT_POLICY]}, get_user_tz_name()
    if pending['provider'] == phone_model.PROVIDER:
        texts['state'] = [phone_model.FIXED]
    else:
        if tools and zone:
            texts['time'] = [current_datetime_context_message_for_tz(zone)['content']]
        for key, text in system_prompt_parts(tools, zone, native):
            if key in LOCKED:
                texts.setdefault(key, []).append(text)
        if native and tools:
            texts['tools'] = [_tool_texts(tools)]
    return [
        {'key': key, 'name': name, 'why': why, 'text': '\n\n'.join(texts[key])}
        for key, (name, why) in LOCKED.items()
        if key in texts
    ]


def _wording(owner, pending, parts, tools, native):
    """Everything the model reads, in its order: [{'side', 'name', 'text'}]."""
    from myai.engine.agent_loop import _build_system_prompt
    from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY
    from myai.specialists import allowed_tools

    rules = (prompts.rules_message(owner) or {}).get('content')
    messages = pending['messages']
    yours = {id(message) for message in [*parts['about'], *parts['sources']['messages'], *parts['history']]}
    result = []

    def add(side, name, text):
        result.append({'side': side, 'name': name, 'text': text.strip()})

    if pending['provider'] == phone_model.PROVIDER:
        sent, _room = phone_model.prepare(messages, pending['model'], max_tokens=1024, owner=owner)
        for message in sent:
            side = 'model' if message['role'] == 'system' else 'you'
            add(
                side,
                {'system': 'System-Prompt', 'assistant': 'Antwort im Chat'}.get(message['role'], 'Nachricht'),
                _text(message['content']),
            )
        return result
    sent = _build_system_prompt(messages, allowed_tools() - tools, myai_native_tools=native)
    for index, message in enumerate(sent):
        role, source = message['role'], (message.get('metadata') or {}).get('source')
        if index == 0:
            add('model', 'System-Prompt', _text(message['content']))
            continue
        side = 'you' if id(message) in yours or role != 'system' else 'model'
        if index == len(sent) - 1:
            name = 'Deine Frage'
        elif message is parts['persona_message']:
            name = 'Persönlichkeit'
        elif message['content'] == UNTRUSTED_CONTEXT_POLICY:
            name = LOCKED['guard'][0]
        elif message['content'] == rules:
            side, name = 'model', 'Eigene Regeln'
        else:
            name = source or {
                'assistant': 'Antwort im Chat',
                'user': 'Deine Nachricht',
                'system': 'Vorgabe' if side == 'model' else 'Von dir',
            }.get(role, role)
        add(side, name[:1].upper() + name[1:], _text(message['content']))
    if native and tools:
        add('model', 'Werkzeuge', _tool_texts(tools))
    return result


def _preview(owner, session_id, question, request=None):
    def ready(pending, parts):
        from myai.document_permissions import document_access
        from myai.turn_rights import turn_rights, web_rights

        if pending is None:
            # A question about MyAI itself: it answers from its own records (myai.self_report), no model reads anything.
            return {'answers_itself': True}
        chat = session_id or str(uuid.uuid4())
        web = web_rights(owner, chat, pending, enabled=bool(pending['web_enabled']))
        start = (lambda goal: None) if pending.get('background_body') is not None else None
        with (
            document_access(owner, parts['document_check']),
            turn_rights(owner, chat, pending, web, start_work=start, request=request),
        ):
            tools, native = _tools(owner, pending)
            # A model on the phone has little room: what does not fit does not go along (phone_model.prepare).
            sent, shown = _on_phone(owner, pending), pending
            if sent is not None:
                texts = dict(parts['memories'].get('memories', ()))
                shown = {
                    **pending,
                    'context_receipt': [
                        entry
                        for entry in pending['context_receipt']
                        if entry['type'] != 'memory' or texts.get(entry['id'], '').replace('\n', '\n  ') in sent
                    ],
                }
            return {
                # No model is connected yet: how its tools are described is only known with one.
                'no_model': pending['provider'] is None,
                'items': _items(owner, shown, parts, sent),
                'left_out': _left_out(owner, shown, question, about_me.is_quiet(owner, session_id)),
                'lookups': _lookups(owner, tools),
                'locked': _locked(pending, tools, native),
                'wording': _wording(owner, pending, parts, tools, native),
            }

    return ready


@router.post('/preview')
async def preview(request: Request):
    """Body as for a chat message; its ``message`` may be empty (then only what always goes along).

    Without ``provider`` (no model connected yet) it shows what would go along with a message all the same.
    """
    from myai.assistant_turn_prepare import _chat_turn

    owner = about_me._person(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Anfrage') from None
    model = {'provider', 'model', 'base_url', 'model_role'}
    allowed = model | {'message', 'session_id', 'persona', 'context', 'response_language', 'thinking', 'timezone'}
    if not isinstance(body, dict) or set(body) - allowed or (body.get('provider') is None and set(body) & model):
        raise HTTPException(422, 'Ungültige Anfrage')
    question = body.get('message')
    body['message'] = question = question if isinstance(question, str) else ''
    return await _chat_turn(
        request, owner, body, preview=_preview(owner, body.get('session_id'), question.strip(), request)
    )
