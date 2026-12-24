"""Eigene Rechte je Persönlichkeit (P1).

Bei jeder eigenen Persönlichkeit lässt sich festlegen, was sie darf, z. B. „Analyst“ darf ins Web und Dokumente
lesen, aber keine Mails lesen und keine Termine ändern. Eine Persönlichkeit kann nur einschränken: sie darf nie mehr
als MyAI selbst (Rechte je Bereich aus A1, Webschalter, „Mails lesen“). Voreinstellung ist „Wie MyAI“.

Speicher: am Ort der Persönlichkeit, in ihrer Vorlage unter ``persona_templates`` als ``rights``, z. B.
``{"calendar": "read", "mail": false}``. Ein fehlender Bereich heißt „Wie MyAI“, ``"read"`` „Nur lesen“, ``false``
„Gar nicht“. Ohne Einschränkung fehlt ``rights`` ganz; die Vorlage sieht dann aus wie bisher. Die Rechte reisen so
mit der Vorlage: Geräteabgleich (``device_preference_records``) und Sicherung.

Geltung: Zu jeder Antwort sucht der Chat die antwortende Persönlichkeit („@Name“, Auswahl am Eingabefeld,
Automation, Wiederholen) über ihren Namen unter den gespeicherten Vorlagen (``for_turn``). Ihre Rechte gelten für
den ganzen Zug (``current``): bei der Werkzeugliste fürs Modell und bei jedem einzelnen Werkzeugaufruf auf dem Server,
auch über mehrere Runden, für Recherche-Helfer und Arbeitsweisen. Fehlt ein Recht, bekommt das Modell genau einen
Satz, den es der Person sagt („Analyst darf keine Mails lesen. Ändern unter …“).
"""

from __future__ import annotations

from contextvars import ContextVar
import unicodedata

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix='/api/myai/assistant/persona/rights')

READ = 'read'
_HIDDEN = {'Cf', 'Cc', 'Co', 'Cn'}  # invisible: format, control, private and unassigned characters
WHERE = 'Wissen und Verhalten → Persönlichkeit'
# Bereich → (dieselben Worte wie die allgemeinen Rechte unter Einstellungen → Protokoll, mögliche Einschränkungen).
AREAS = {
    'todos': ('Aufgaben anlegen, ändern und löschen', (READ, False)),
    'calendar': ('Termine im lokalen Kalender anlegen, ändern und löschen', (READ, False)),
    'documents': ('Dokumente anlegen', (READ, False)),
    'memory': ('Erinnerungen auf deinen Auftrag speichern', (READ,)),
    'schedules': ('Zeitpläne anlegen und löschen', (False,)),
    'web': ('Im Web suchen und Seiten lesen', (False,)),
    # Contacts belong to the mail area: an area of their own would be unknown to older paired devices.
    'mail': ('Mails und Kontakte lesen, Antworten vorbereiten, Kontakte anlegen', (READ, False)),
}
# The A1 rights that know „Nur lesen“ (myai.permission_ask): a persona caps them.
PREFS = {
    'myai_allow_todos': 'todos',
    'myai_allow_calendar': 'calendar',
    'myai_allow_documents': 'documents',
    'myai_memory_writes': 'memory',
}
_TOOLS = {
    'manage_todos': 'todos',
    'manage_calendar': 'calendar',
    'manage_documents': 'documents',
    'make_file': 'documents',
    'manage_memory': 'memory',
    'manage_schedules': 'schedules',
    'manage_mail': 'mail',
    'manage_contacts': 'mail',
    'web_search': 'web',
    'web_fetch': 'web',
    'search_literature': 'web',
    'plan_literature_review': 'web',
}
_NO = {
    'todos': 'keine Aufgaben lesen oder ändern',
    'calendar': 'keine Termine lesen oder ändern',
    'documents': 'keine Dokumente lesen oder anlegen',
    'schedules': 'keine Zeitpläne anlegen oder löschen',
    'web': 'nicht ins Web',
    'mail': 'keine Mails und Kontakte lesen',
}
_ONLY_READ = {
    'todos': 'Aufgaben nur lesen, nicht ändern',
    'calendar': 'Termine nur lesen, nicht ändern',
    'documents': 'Dokumente nur lesen, keine anlegen',
    'memory': 'sich nichts merken',
    'mail': 'Mails und Kontakte nur lesen, nichts vorbereiten oder anlegen',
}
_SHORT = {
    'todos': 'Aufgaben',
    'calendar': 'Termine',
    'documents': 'Dokumente',
    'memory': 'Erinnerungen',
    'schedules': 'Zeitpläne',
    'web': 'Web',
    'mail': 'Mails und Kontakte',
}
CHOICES = {'same': 'Wie MyAI', 'read': 'Nur lesen', 'no': 'Gar nicht'}
_VALUES = {'same': None, 'read': READ, 'no': False}

# The persona answering in this turn: {'name': ..., 'rights': {...}} or None (MyAI itself, or no limit).
current = ContextVar('myai_persona_rights', default=None)


def _canonical(limit):
    """READ or False for a stored limit (only exactly ``false`` or ``"read"``); None for anything else."""
    if limit is False:
        return False
    return READ if isinstance(limit, str) and limit == READ else None


def _name(limit):
    return 'same' if limit is None else 'no' if limit is False else 'read'


def clean(value):
    """Canonical rights (areas in a fixed order); raises ValueError for anything unknown."""
    if not isinstance(value, dict):
        raise ValueError('invalid persona rights')
    for area, limit in value.items():
        if area not in AREAS or _canonical(limit) is None or _canonical(limit) not in AREAS[area][1]:
            raise ValueError('invalid persona right')
    return {area: _canonical(value[area]) for area in AREAS if area in value}


def _strictest(area):
    return AREAS[area][1][-1]


def stored(template):
    """The rights of one saved template; unreadable rights restrict everything (fail closed)."""
    if not isinstance(template, dict) or 'rights' not in template:
        return {}
    try:
        return clean(template['rights'])
    except ValueError:
        return {area: _strictest(area) for area in AREAS}


def _stricter(one, other):
    if one is None or other is None:
        return other if one is None else one
    return False if one is False or other is False else READ


def stricter_rights(one, other):
    """Two devices changed one personality at once: per area the stricter choice of both (the same on both)."""
    return clean({area: limit for area in AREAS if (limit := _stricter(one.get(area), other.get(area))) is not None})


def _key(name):
    """One personality however its name is written: Unicode form (NFKC), invisible characters, spaces, case."""
    if not isinstance(name, str):
        return ''
    visible = ''.join(char for char in unicodedata.normalize('NFKC', name) if unicodedata.category(char) not in _HIDDEN)
    return ' '.join(visible.split()).casefold()


def _resolve(prefs, persona):
    templates = prefs.get('persona_templates', []) if isinstance(prefs, dict) else []
    rights = {}
    for template in templates if isinstance(templates, list) else []:
        if not isinstance(template, dict):
            continue
        if _key(template.get('name')) == _key(persona['name']) or (
            persona.get('id') and template.get('id') == persona.get('id')
        ):
            for area, limit in stored(template).items():
                rights[area] = _stricter(rights.get(area), limit)
    return clean(rights)


def for_turn(prefs, persona, *, owner=None):
    """The limits for a turn of this persona, from the saved templates of the same name (or id).

    The chat, an automation and a new answer send the persona's text; its rights never come from the request.
    Several templates with one name: the strictest wins. With ``owner`` the settings are read again at every
    check: a restriction saved while the turn runs holds from the next tool call on, a loosening from the next turn.
    """
    if not isinstance(persona, dict) or not _key(persona.get('name')):
        return None
    rights = _resolve(prefs, persona)
    name = ' '.join(persona['name'].split())
    if owner is not None:
        return {'name': name, 'rights': rights, 'owner': owner, 'persona': {'name': name, 'id': persona.get('id')}}
    return {'name': name, 'rights': rights} if rights else None


def _limits(limits):
    return current.get() if limits is None else limits


def in_force(limits=None):
    """The restrictions that hold now: those at the start of the turn, narrowed by what is saved now."""
    data = _limits(limits)
    if not data:
        return {}
    held = data.get('rights') or {}
    if not data.get('owner'):
        return held
    from myai.assistant import _owner_preferences

    try:
        now = _resolve(_owner_preferences(data['owner']), data['persona'])
    except Exception:  # noqa: BLE001 - unreadable settings keep the rights of the turn's start
        now = {}
    return {area: value for area in AREAS if (value := _stricter(held.get(area), now.get(area))) is not None}


def limit(area, limits=None):
    """None (wie MyAI), READ or False for this turn's persona."""
    return in_force(limits).get(area)


def allows(area, limits=None):
    return limit(area, limits) is None


def cap(area, value, limits=None):
    """MyAI's own state of an A1 right (None, True, READ, False), narrowed by the persona."""
    narrowed = limit(area, limits)
    if narrowed is None or value is False:
        return value
    return False if narrowed is False else READ


def effective(prefs, key, limits=None):
    from myai.permission_ask import clean as right

    value = right(prefs, key)
    return cap(PREFS[key], value, limits) if key in PREFS else value


def blocked_tools(limits=None):
    """Tools of areas the persona may not use at all."""
    now = in_force(limits)
    return {tool for tool, area in _TOOLS.items() if now.get(area) is False}


def sentence(area, limits=None):
    """The one sentence the persona says about a missing right, or '' when it has the right."""
    narrowed = limit(area, limits)
    if narrowed is None:
        return ''
    text = _NO[area] if narrowed is False else _ONLY_READ[area]
    return f'{_limits(limits)["name"]} darf {text}. Ändern unter {WHERE}.'


def _refusal(text):
    return {'error': f'{text} Nichts ausgeführt. Sag der Person genau diesen Satz.', 'exit_code': 1, 'blocked': True}


def _myai_itself(area, limits, *, change, tool=None):
    """MyAI itself may not do this either: then its own refusal answers and points to „Protokoll und Rechte“,
    not to the personality (changing the personality would not help)."""
    data = _limits(limits)
    owner = (data or {}).get('owner')
    if not owner:
        return False
    token = current.set(None)  # MyAI's own rights, without this personality
    try:
        from myai.context_preferences import blocked_tools as area_blocked

        if area in _myai_cannot(owner) or tool in area_blocked(owner):
            return True
        key = next((key for key, name in PREFS.items() if name == area), None)
        if change and key:
            from myai.assistant import _owner_preferences
            from myai.permission_ask import clean as right

            return right(_owner_preferences(owner), key) not in (None, True)
        return False
    except Exception:  # noqa: BLE001 - unreadable settings: the personality's own sentence stays
        return False
    finally:
        current.reset(token)


def missing(tool, limits=None):
    """The persona's sentence when it is the reason that this tool may not be used at all; '' otherwise."""
    area = _TOOLS.get(tool)
    if area is None or limit(area, limits) is not False or _myai_itself(area, limits, change=False, tool=tool):
        return ''
    return sentence(area, limits)


def refusal(tool, limits=None):
    """The tool result when the persona may not use this tool at all; None otherwise."""
    text = missing(tool, limits)
    return _refusal(text) if text else None


def change_refusal(area, limits=None):
    """The tool result for a change the persona may not make; None when its limit is not the reason."""
    if allows(area, limits) or _myai_itself(area, limits, change=True):
        return None
    return _refusal(sentence(area, limits))


def instruction(limits=None):
    """The system note for the model: what this persona may not do and the sentence to say."""
    lines = [sentence(area, limits) for area in in_force(limits)]
    if not lines:
        return ''
    return (
        'Das darf diese Persönlichkeit nicht, auch wenn MyAI es sonst darf:\n'
        + '\n'.join(f'- {line}' for line in lines)
        + '\nWird so etwas verlangt, antworte nur mit dem passenden Satz und versuche es nicht auf anderem Weg.'
    )


def summary(name, rights):
    """One protocol line: „Rechte von „Analyst“: Mails gar nicht, Termine nur lesen“."""
    parts = [f'{_SHORT[area]} {"gar nicht" if value is False else "nur lesen"}' for area, value in rights.items()]
    return f'Rechte von „{name}“: ' + (', '.join(parts) if parts else 'wie MyAI')


def answering_template(limits=None):
    """The id of the saved personality answering in this turn ('' for MyAI or a personality that is not saved): its
    id when that is saved, else the strictest saved one of its name."""
    data = _limits(limits)
    persona = (data or {}).get('persona')
    if not isinstance(persona, dict) or not data.get('owner'):
        return ''
    from myai.assistant import _owner_preferences

    templates = _owner_preferences(data['owner']).get('persona_templates', [])
    saved = [item for item in templates if isinstance(item, dict)] if isinstance(templates, list) else []
    if persona.get('id') and any(item.get('id') == persona['id'] for item in saved):
        return persona['id']
    named = [item for item in saved if _key(item.get('name')) == _key(persona.get('name'))]
    named.sort(key=lambda item: sum(2 if limit is False else 1 for limit in stored(item).values()), reverse=True)
    return named[0]['id'] if named and isinstance(named[0].get('id'), str) else ''


def _myai_cannot(owner):
    """The areas MyAI itself may not use at all: there a persona cannot get the right either."""
    from myai.assistant import _owner_preferences
    from myai.assistant_context import web_enabled_for
    from myai.context_preferences import blocked_tools as area_blocked
    from myai.permission_ask import clean as right

    prefs = _owner_preferences(owner)
    blocked = area_blocked(owner)
    # An area with several tools (Mails und Kontakte, Web) counts only once none of them is left.
    cannot = {area for area in _TOOLS.values() if all(tool in blocked for tool in _TOOLS if _TOOLS[tool] == area)}
    if right(prefs, 'myai_memory_writes') not in (None, True):
        cannot.add('memory')
    if not web_enabled_for(owner):
        cannot.add('web')
    return cannot


def _owner(request):
    from myai.assistant import _owner as owner

    return owner(request)


@router.get('')
def get_rights(request: Request):
    owner = _owner(request)
    from myai.assistant import _owner_preferences

    prefs = _owner_preferences(owner)
    cannot = _myai_cannot(owner)
    templates = prefs.get('persona_templates', [])
    return {
        'areas': [
            {
                'area': area,
                'label': label,
                'choices': ['same'] + [_name(choice) for choice in limits],
                'myai': 'no' if area in cannot else 'yes',
            }
            for area, (label, limits) in AREAS.items()
        ],
        'choices': CHOICES,
        'rights': {
            item['id']: {area: _name(limit) for area, limit in stored(item).items()}
            for item in (templates if isinstance(templates, list) else [])
            if isinstance(item, dict) and isinstance(item.get('id'), str)
        },
        'where': 'Einstellungen → Protokoll und Rechte',
    }


@router.put('')
async def set_right(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Anfrage') from None
    if not isinstance(body, dict) or set(body) != {'template_id', 'area', 'value'}:
        raise HTTPException(422, 'Ungültige Anfrage')
    template_id, area, value = body['template_id'], body['area'], body['value']
    from myai.model_setup import clean_template_id

    try:
        clean_template_id(template_id)
    except ValueError:
        raise HTTPException(422, 'Ungültige Vorlagen-ID') from None
    if (
        not isinstance(area, str)
        or area not in AREAS
        or not isinstance(value, str)
        or value not in _VALUES
        or (value != 'same' and _VALUES[value] not in AREAS[area][1])
    ):
        raise HTTPException(422, 'Diese Einstellung gibt es nicht')
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock

    changed = {}

    def update(prefs):
        templates = prefs.get('persona_templates', [])
        matches = [
            index
            for index, item in enumerate(templates if isinstance(templates, list) else [])
            if isinstance(item, dict) and item.get('id') == template_id
        ]
        if len(matches) != 1:
            raise HTTPException(404, 'Diese Persönlichkeit gibt es nicht mehr.')
        template = dict(templates[matches[0]])
        rights = stored(template)
        before = dict(rights)
        if value == 'same':
            rights.pop(area, None)
        else:
            rights[area] = _VALUES[value]
        rights = clean(rights)
        if rights:
            template['rights'] = rights
        else:
            template.pop('rights', None)
        templates = list(templates)
        templates[matches[0]] = template
        prefs['persona_templates'] = templates
        changed.update(name=str(template.get('name') or ''), rights=rights, before=before)

    try:
        with _lock:
            _update_for_user(owner, update, inherit_legacy=False)
    except (OSError, ValueError):
        raise HTTPException(503, 'Die lokalen Einstellungen konnten nicht gespeichert werden.') from None
    if changed['rights'] != changed['before']:
        from myai import action_log

        action_log.persona_rights_changed(owner, summary(changed['name'], changed['rights']))
    return {
        'template_id': template_id,
        'rights': {key: _name(limit) for key, limit in changed['rights'].items()},
    }
