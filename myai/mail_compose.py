"""Whose text is in the mail window: decides whether „Senden“ asks once more first.

Nothing about sending itself changes: the server still fixes the exact mail and sends only that
confirmed mail (mail_send). This module only answers whether the window has to show its question
„Diese Mail jetzt senden?“ before confirming:

* A mail MyAI drafted or changed always asks.
* A mail the person wrote alone asks until they tick „Nicht wieder fragen“; the setting is theirs
  to switch on again.

„Wrote alone“ is not something the window can claim. It asks for an id only when the person
starts a mail themselves and nothing from MyAI is filled in (Neue Mail, Antworten, Weiterleiten,
the mail button of a contact); the request carries no statement about who writes. „Mit MyAI
überarbeiten“ marks the id here before the model is asked, and a mark never goes away. A mail
that starts with anything MyAI filled in (text, recipient or subject) gets no id at all. No id,
or one this server does not know (another profile, a restart, an older draft), is not the
person's own mail: in doubt the window asks. The ids live in memory only; nothing is stored.
"""

import secrets
from collections import OrderedDict
from threading import Lock

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from myai.assistant import _owner
from myai.document_collaboration import DraftRequest

router = APIRouter(prefix='/api/myai/mail', tags=['myai-mail'])
PREFERENCE = 'myai_mail_ask_before_own_send'
ID_PATTERN = r'^[a-f0-9]{32}$'
# For each person the newest ids; an older one is forgotten, and a forgotten id asks.
_LIMIT = 200
_lock = Lock()
# owner -> {id: MyAI changed the text}
_mails = {}


def issue(owner):
    """A new id for a mail the person starts themselves."""
    compose_id = secrets.token_hex(16)
    with _lock:
        mine = _mails.setdefault(owner, OrderedDict())
        mine[compose_id] = False
        while len(mine) > _LIMIT:
            mine.popitem(last=False)
    return compose_id


def mark(owner, compose_id):
    """MyAI changes the text of this mail."""
    with _lock:
        mine = _mails.get(owner)
        if mine and compose_id in mine:
            mine[compose_id] = True


def written(owner, compose_id):
    """'own': a known id of this owner that no MyAI function touched; else 'myai' or 'unknown'."""
    with _lock:
        mine = _mails.get(owner)
        if not mine or not isinstance(compose_id, str) or compose_id not in mine:
            return 'unknown'
        return 'own' if mine[compose_id] is False else 'myai'


def asks(owner):
    """The person's setting: ask before sending their own mails (anything but a stored False)."""
    from myai.assistant import _owner_preferences

    try:
        return _owner_preferences(owner).get(PREFERENCE) is not False
    except (OSError, ValueError):
        return True


def question(owner, compose_id):
    """What „Senden“ tells the window: who wrote the mail, the person's setting, and whether to ask."""
    by, wanted = written(owner, compose_id), asks(owner)
    return {'written': by, 'ask_own': wanted, 'ask': by != 'own' or wanted}


class Start(BaseModel):
    """Nothing to say: the window cannot state who writes the mail."""

    model_config = ConfigDict(extra='forbid')


class Polish(DraftRequest):
    compose_id: str | None = Field(default=None, pattern=ID_PATTERN)


class Question(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ask: StrictBool


@router.post('/compose', status_code=201)
def start_mail(body: Start, owner=Depends(_owner)):
    return {'id': issue(owner)}


@router.post('/compose/polish')
async def polish_mail(request: Request, body: Polish):
    """„Mit MyAI überarbeiten“ in the mail window: the same writing service as for documents."""
    from myai.assistant import _await_connected
    from myai.document_collaboration import _document_owner, _write_text

    owner = _document_owner(request)
    # Marked before the model is asked: the proposal may reach the mail in any way.
    if body.compose_id:
        mark(owner, body.compose_id)
    text = DraftRequest(**body.model_dump(exclude={'compose_id'}))
    return {'content': await _await_connected(request, _write_text(owner, text))}


@router.get('/send-question')
def read_question(owner=Depends(_owner)):
    return {'ask': asks(owner)}


@router.put('/send-question')
def save_question(body: Question, owner=Depends(_owner)):
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock as prefs_lock

    with prefs_lock:
        _update_for_user(owner, lambda prefs: prefs.update({PREFERENCE: body.ask}), inherit_legacy=False)
    return {'ask': body.ask}
