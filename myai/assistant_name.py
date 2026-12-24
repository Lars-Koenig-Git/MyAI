"""U4: the assistant's name in one place (users may call MyAI what they like).

The name is plain: letters, digits, spaces and hyphens, at most 30 characters,
so it may appear in prompts, the interface, spoken wake words and desktop notices.
"""

import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictStr

router = APIRouter(prefix='/api/myai/assistant/name')
DEFAULT = 'MyAI'
PREFERENCE = 'myai_assistant_name'
_VALID = re.compile(r"[0-9A-Za-zÄÖÜäöüßÀ-ÿ][0-9A-Za-zÄÖÜäöüßÀ-ÿ \-]{0,29}")


def clean(value):
    name = ' '.join(str(value or '').split()) if isinstance(value, str) else ''
    return name if _VALID.fullmatch(name) else None


def name_for(owner):
    """The owner's chosen name, or MyAI."""
    if not owner:
        return DEFAULT
    from myai.assistant import _owner_preferences

    try:
        return clean(_owner_preferences(owner).get(PREFERENCE)) or DEFAULT
    except (OSError, ValueError):
        return DEFAULT


class NameInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr


@router.get('')
def read_name(request: Request):
    from myai.assistant import _owner

    return {'name': name_for(_owner(request)), 'default': DEFAULT}


@router.put('')
def save_name(body: NameInput, request: Request):
    from myai.assistant import _lock, _owner
    from myai.api.prefs_routes import _update_for_user

    owner = _owner(request)
    name = clean(body.name) if body.name.strip() else DEFAULT
    if name is None:
        raise HTTPException(
            422, 'Bitte einen Namen aus Buchstaben, Ziffern, Leerzeichen oder Bindestrich (höchstens 30 Zeichen).'
        )
    with _lock:
        _update_for_user(owner, lambda prefs: prefs.update({PREFERENCE: name}), inherit_legacy=False)
    return {'name': name, 'default': DEFAULT}
