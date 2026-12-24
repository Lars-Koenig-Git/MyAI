"""Owner-scoped context switches over the application's existing preferences."""

from fastapi import APIRouter, HTTPException, Request
from myai.assistant import _lock, _owner, _owner_preferences
from myai.memory_recall import DEFAULT_LEVEL
from myai.assistant_context import WEB_PREFERENCE, WEB_PREFERENCE_UNAVAILABLE, read_web_preference
from myai.api.prefs_routes import _update_for_user

router = APIRouter(prefix='/api/myai/assistant/context/preferences')
DEFAULT_COMPACT_AT = 0.95
_DEFAULTS = {
    'memory_enabled': True,
    'skills_enabled': True,
    'myai_memory_writes': True,
    'myai_memory_semantic': True,
    'myai_skill_learning': False,
    # Page „Wissen und Verhalten“: may MyAI look things up in the earlier chats?
    'myai_previous_chats': True,
}
_NUMBERS = {
    'myai_memory_threshold': (DEFAULT_LEVEL, 0.0, 1.0),
    'myai_memory_context_chars': (12000, 1000, 40000),
    'myai_context_compact_at': (DEFAULT_COMPACT_AT, 0.5, DEFAULT_COMPACT_AT),
}
_CONTEXT_DEFAULTS = {'myai_context_auto_compact': True}
# Rechte je Bereich (A1): may the chat change this area at all? Changes it
# makes are reported and logged with undo; memory and external actions keep
# their own switches and approvals. To-dos, calendar and documents
# also know „noch nicht gefragt“ (no key: MyAI asks at the first change)
# and „nur lesen“ ('read'); see myai.permission_ask. Unknown values mean off.
AREAS = {
    'myai_allow_todos': 'manage_todos',
    'myai_allow_calendar': 'manage_calendar',
    'myai_allow_documents': 'manage_documents',
    'myai_allow_schedules': 'manage_schedules',
    # Mail im Chat (A2): read and prepare only; sending stays the person's click.
    'myai_allow_mail': 'manage_mail',
    # Kontakte im Chat: look up, and save after a click; also names as recipients of a mail draft.
    'myai_allow_contacts': 'manage_contacts',
}
# Mail only with the model on this device (A2); off: mail follows the chat model.
MAIL_ON_DEVICE = 'myai_mail_on_device'
_KEYS = set(_DEFAULTS) | set(_NUMBERS) | set(_CONTEXT_DEFAULTS) | set(AREAS) | {WEB_PREFERENCE, MAIL_ON_DEVICE}


def blocked_tools(owner):
    """Chat tools of areas the owner switched off; an unknown value counts as off (fail closed).

    U5 B: „nur lesen“ keeps the tool for reading, its changes are refused in the tool.
    P1: in a turn of a personality, also the areas it may not use at all (myai.persona_rights).
    """
    if not owner:
        return set()
    from myai import persona_rights
    from myai.permission_ask import KEYS as ASKED, clean

    prefs = _owner_preferences(owner)
    blocked = persona_rights.blocked_tools()
    for key, tool in AREAS.items():
        value = clean(prefs, key)
        if value is False or (value == 'read' and key not in ASKED):
            blocked.add(tool)
            if key == 'myai_allow_documents':
                blocked.add('make_file')  # a finished file is a new document too
    return blocked


def context_settings(owner, *, prefs=None):
    import math

    if prefs is None:
        prefs = _owner_preferences(owner)
    result = {key: prefs.get(key, default) is True for key, default in _CONTEXT_DEFAULTS.items()}
    for key, (default, low, high) in _NUMBERS.items():
        value = prefs.get(key, default)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not low <= value <= high
        ):
            value = default
        if key.endswith('_chars'):
            value = int(value)
        result[key] = value
    return result


@router.get('')
def get_preferences(request: Request):
    prefs = _owner_preferences(_owner(request))
    return {key: prefs.get(key, default) is True for key, default in _DEFAULTS.items()}


@router.get('/semantic-status')
def semantic_status(request: Request):
    _owner(request)
    from myai.memory_recall import semantic_status as status

    return status()


@router.get('/retrieval')
def retrieval_preferences(request: Request):
    return context_settings(_owner(request))


@router.get('/{key}')
def get_preference(key: str, request: Request):
    if key not in _KEYS:
        raise HTTPException(404, 'Einstellung nicht gefunden')
    if key == WEB_PREFERENCE:
        try:
            return {'key': key, 'value': read_web_preference(_owner(request))}
        except (OSError, ValueError):
            raise HTTPException(503, WEB_PREFERENCE_UNAVAILABLE) from None
    from myai.permission_ask import KEYS as ASKED

    from myai.permission_ask import clean

    if key in ASKED:
        # None (not asked yet), True, 'read' or False; anything unknown reads as False.
        from myai.permission_ask import renewed

        prefs = _owner_preferences(_owner(request))
        return {'key': key, 'value': clean(prefs, key), 'renewed': renewed(prefs, key)}
    if key in AREAS:
        return {'key': key, 'value': clean(_owner_preferences(_owner(request)), key) in (None, True)}
    if key == MAIL_ON_DEVICE:
        return {'key': key, 'value': _owner_preferences(_owner(request)).get(key) is True}
    values = get_preferences(request) if key in _DEFAULTS else context_settings(_owner(request))
    return {'key': key, 'value': values[key]}


@router.put('/{key}')
async def set_preference(key: str, request: Request):
    owner = _owner(request)
    if key not in _KEYS:
        raise HTTPException(404, 'Einstellung nicht gefunden')
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Einstellung') from None
    if not isinstance(body, dict) or set(body) != {'value'}:
        raise HTTPException(422, 'Ungültige Einstellung')
    value = body['value']
    from myai.permission_ask import KEYS as ASKED, save_right

    if key in ASKED and (value is None or isinstance(value, bool) or value == 'read'):
        # None asks again at the next change, 'read' reads only (U5 B).
        try:
            save_right(owner, key, value)
        except (OSError, ValueError):
            raise HTTPException(503, 'Die lokalen Einstellungen konnten nicht gespeichert werden.') from None
        return {'key': key, 'value': value}
    if key in _NUMBERS:
        import math

        _, low, high = _NUMBERS[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not low <= value <= high
        ):
            raise HTTPException(422, f'Wert muss zwischen {low} und {high} liegen')
        if key.endswith('_chars') and not isinstance(value, int):
            raise HTTPException(422, 'Textbudget muss eine ganze Zahl sein')
    elif not isinstance(value, bool):
        raise HTTPException(422, 'Diese Einstellung muss ein/aus sein')
    if key == 'myai_memory_semantic' and body['value']:
        if not semantic_status(request)['ready']:
            raise HTTPException(
                409,
                'Die lokale Bedeutungssuche ist noch nicht vorbereitet. Bitte das Suchmodell für Erinnerungen einrichten.',
            )
    try:
        with _lock:
            _update_for_user(owner, lambda prefs: prefs.update({key: value}), inherit_legacy=False)
    except (OSError, ValueError):
        detail = (
            WEB_PREFERENCE_UNAVAILABLE
            if key == WEB_PREFERENCE
            else 'Die lokalen Einstellungen konnten nicht gespeichert werden.'
        )
        raise HTTPException(503, detail) from None
    if key == 'myai_memory_semantic':
        from myai.memory_recall import precompute, stop_precompute

        if value:
            precompute(owner)
        else:
            stop_precompute(owner)
    if key == 'myai_allow_mail' and not value:
        # AF3: without „Mails lesen“ MyAI keeps no list of the mails opened in project chats, and every
        # project's excerpt switch goes off: allowing mails again needs a new yes for excerpts.
        from myai.project_overview import forget_mails

        forget_mails(owner)
    if key == WEB_PREFERENCE and not value:
        from myai.run_lifecycle import cancel_web_runs

        cancel_web_runs(owner)
    return {'key': key, 'value': body['value']}
