"""The model that reads, summarises and drafts mail for the owner (A2).

Mail may use the cloud chat model; it is the default and needs no
extra warning. Under "Für einzelne Aufgaben ein anderes Modell wählen" the person can pick another model
for mail only, or the model on this device, without touching the chat. Order:

1. "only this device" (the private local or built-in model), or the saved
   mail role; if the choice is unavailable, mail stops instead of falling
   back: a chosen local model must never become the cloud,
2. the chat model of this request,
3. the saved main role, then the chat model used last,
4. the private local model, as before A2.

Records here contain credentials; use them only inside an authorized request.
"""

import re

from fastapi import HTTPException

from myai import offline_model

LAST_CHAT = 'myai_last_chat_model'
ON_DEVICE = 'myai_mail_on_device'
_SOURCE = '_mail_source'
_DEVICE = 'device'
_ROLE = 'role'
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


def remember_chat_model(owner, record):
    """Keep the chat model of the last turn, so mail rules can follow it."""
    from myai import assistant
    from myai.api.prefs_routes import _update_for_user

    binding = {key: record.get(key) for key in ('provider', 'model', 'base_url')}
    if not all(isinstance(value, str) and value for value in binding.values()):
        return
    with assistant._lock:
        if assistant._owner_preferences(owner).get(LAST_CHAT) == binding:
            return
        _update_for_user(owner, lambda prefs: prefs.update({LAST_CHAT: binding}), inherit_legacy=False)


def _prefs(owner):
    """Strict read: an unreadable settings file must not drop a private choice."""
    from myai.api.prefs_routes import _load

    try:
        prefs = _load(strict=True).get('_users', {}).get(owner, {})
    except (OSError, ValueError):
        raise HTTPException(409, 'Die Einstellungen sind gerade nicht lesbar. Mail wartet.') from None
    return prefs if isinstance(prefs, dict) else {}


def _valid_chat_model(binding):
    if not isinstance(binding, dict):
        return None
    model = binding.get('model')
    if not isinstance(model, str) or not model.strip() or len(model) > 120 or _CONTROL.search(model):
        return None
    return binding


def _source(owner, chat_model=None):
    """Which choice applies: _DEVICE, _ROLE, a provider binding, or None."""
    from myai import assistant

    with assistant._lock:
        prefs = _prefs(owner)
    if prefs.get(ON_DEVICE) is True:
        return _DEVICE
    roles = prefs.get('myai_model_roles')
    roles = roles if isinstance(roles, dict) else {}
    if roles.get('mail') is not None:
        return _ROLE
    last = prefs.get(LAST_CHAT)
    for candidate in (_valid_chat_model(chat_model), roles.get('main'), last):
        if candidate:
            return {key: candidate.get(key) for key in ('provider', 'model', 'base_url')}
    return None


def _record(owner, source):
    from myai.model_roles import _connection, resolve_role

    if source == _ROLE:
        record = resolve_role(owner, 'mail', inherit_chat=False)
        if record is None:
            raise HTTPException(
                409,
                'Das gewählte Mail-Modell ist nicht verfügbar. Bitte unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“ prüfen.',
            )
        return record
    return _connection(owner, source) if isinstance(source, dict) else None


def resolve(owner, chat_model=None):
    """The mail model record, or None to use the private local model."""
    source = _source(owner, chat_model)
    if source == _DEVICE:
        return None
    if source == _ROLE:
        return _record(owner, source)
    # The chat model, main role or last chat model: the first that is usable.
    from myai import assistant
    from myai.model_roles import _connection

    with assistant._lock:
        prefs = _prefs(owner)
    roles = prefs.get('myai_model_roles') if isinstance(prefs.get('myai_model_roles'), dict) else {}
    for candidate in (_valid_chat_model(chat_model), roles.get('main'), prefs.get(LAST_CHAT)):
        record = _connection(owner, candidate) if candidate else None
        if record is not None:
            # L1b: the chat model on this phone is the private model; it answers in-process.
            return None if record['provider'] == 'phone' else record
    return None


async def get(owner, chat_model=None):
    record = resolve(owner, chat_model)
    if record is None:
        # Only this device, or nothing else set up: the private model as before.
        return await offline_model.get(owner)
    if record['provider'] == 'local':
        # A local mail model keeps the same checks as before: this device, cloud off.
        await offline_model.get(owner)
    source = (
        _ROLE
        if _source(owner, chat_model) == _ROLE
        else {key: record[key] for key in ('provider', 'model', 'base_url')}
    )
    return {**record, _SOURCE: source}


def current(owner, record):
    """True while the record still matches the choice it was made from.

    A record from the chat model stays valid when the person later switches
    the chat model; a running mail rule then finishes with the model it began.
    """
    if _SOURCE not in record:
        return offline_model.current(owner, record)
    source = record[_SOURCE]
    try:
        if source != _ROLE and _source(owner) in (_DEVICE, _ROLE):
            return False  # a private or dedicated mail model was chosen meanwhile
        latest = _record(owner, source)
    except HTTPException:
        return False
    return latest is not None and {**latest, _SOURCE: source} == record
