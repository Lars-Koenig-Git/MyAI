"""L1b: the model loaded on this phone answers in the chat like any other model.

After „Laden“ and „Verwenden“ the phone model must be in the
chat's model picker, not only behind private helpers. It is the provider
'phone' („Auf diesem Handy“). It runs in-process through
myai.app.android_local_model, one bounded answer at a time. The answer is
shown word by word as the engine writes it (S21 test 3.12.: 43–85 s for one
answer, all at once felt broken).

A model of one or two billion parameters cannot call tools reliably. MyAI
sends it none and answers a request that needs the calendar, mail, tasks or
the web with one plain sentence instead.

The model stays on this phone: the provider is not shared with paired devices
(model_setup.shared_provider), and a role that points at it stays here.
"""

import asyncio
import os
import re
import threading

from fastapi import HTTPException

PROVIDER = 'phone'
LABEL = 'Auf diesem Handy'
# Not a network address: nothing is sent anywhere. model_setup.on_device()
# reads it as "this device only".
BASE_URL = 'myai-phone:'
SPEC = {
    'id': PROVIDER,
    'label': LABEL,
    'base_url': BASE_URL,
    'requires_api_key': False,
    'description': 'Ein geladenes Modell, das direkt auf diesem Handy läuft',
    'key_url': '',
    'key_placeholder': '',
}
TEXT_ONLY = (
    'Das Modell auf diesem Handy kann nur schreiben und antworten. '
    'Für Kalender, Mail, Aufgaben und Websuche wähle ein Cloudmodell.'
)
NOT_IN_USE = (
    'Das Modell auf diesem Handy ist gerade nicht eingeschaltet. '
    'Bitte unter Einstellungen → Modelle → Lokale Modelle „Verwenden“ wählen.'
)
TOO_LONG = 'Die Nachricht ist zu lang für das Modell auf diesem Handy. Bitte kürzer fassen oder ein Cloudmodell wählen.'
FAILED = 'Das Modell auf diesem Handy konnte gerade nicht antworten. Bitte noch einmal senden.'
# What always goes along; what the person may change of it stands in myai.prompts („phone“).
FIXED = (
    'Du läufst direkt auf dem Handy der Person. Du hast keinen Zugriff auf Kalender, Mails, Aufgaben, Erinnerungen oder das Internet '
    'und kannst nichts speichern, senden oder nachschlagen. Behaupte nie, so etwas getan zu haben. '
    f'Wenn die Person so etwas möchte, antworte nur: {TEXT_ONLY}'
)
_ROLES = ('system', 'user', 'assistant')
MEMORY_CHARS = 2000  # so much of what MyAI remembers is offered to the model on the phone
_MARGIN = 160  # tokens kept free: the estimate is rough and the chat template adds some
_THINK = re.compile(r'<think>.*?(?:</think>|\Z)', re.DOTALL)
# Requests that need a tool. A wrong "yes" costs one sentence; a wrong "no"
# lets a small model pretend, so the system prompt covers the rest.
_NEEDS_TOOLS = re.compile(
    r'(?:'
    r'\b(?:mein\w*|im|in\s+den|in\s+meinen?|zum|aus\s+dem)\s+(?:google-|outlook-)?kalender'
    r'|\b(?:trag\w*|leg\w*|erstell\w*|plan\w*|verschieb\w*|lösch\w*)\b[^.?!]{0,50}\btermin'
    r'|\btermin\w*\b[^.?!]{0,50}\b(?:ein(?:tragen|trägst)|an(?:legen|legst)|erstellen|verschieben|löschen|absagen)'
    r'|\bwas\s+steht\s+(?:heute|morgen|diese\s+woche|am\s+\w+)\s+an\b'
    r'|\b(?:posteingang|postfach|inbox)\b'
    r'|\b(?:meine|neue|neuen|ungelesene|ungelesenen|letzte|letzten)\s+(?:e-?)?mails?\b'
    r'|\b(?:schick|sende|send|verschick|beantworte)\w*\b[^.?!]{0,60}\b(?:e-?)?mails?\b'
    r'|\b(?:e-?)?mails?\b[^.?!]{0,60}\b(?:ab)?(?:schicken|senden|verschicken)\b'
    r'|\b(?:meine|offene[n]?)\s+(?:aufgaben|to-?dos?)\b'
    r'|\b(?:neue|lege?|leg|erstell\w*|füg\w*|setz\w*|notier\w*)\b[^.?!]{0,50}\b(?:aufgabe|to-?do)'
    r'|\b(?:auf|in)\s+(?:meine|die)\s+(?:to-?do-?|aufgaben)?liste\b'
    r'|\berinner\w*\s+mich\b|\bremind\s+me\b'
    r'|\bmerk\w*\s+(?:dir|es\s+dir)\b'
    r'|\b(?:such|recherchier|google)\w*\b[^.?!]{0,40}\b(?:im\s+)?(?:internet|netz|web)\b'
    r'|\bwebsuche\b'
    r')',
    re.IGNORECASE,
)


def unsupported(feature):
    """A plain refusal for a feature the phone model cannot do (yet)."""
    return HTTPException(
        409, f'{feature} geht mit dem Modell auf diesem Handy nicht. Bitte dafür ein Cloudmodell wählen.'
    )


def on_phone():
    return os.environ.get('MYAI_RUNTIME') == 'android'


def _runtime():
    from myai.app import android_local_model

    return android_local_model


def _name(model_id):
    from myai.local_models import BY_ID

    return BY_ID[model_id].name


def model_id(name):
    """The listed id of a model this phone can run, by the name the chat shows."""
    if not isinstance(name, str):
        return None
    return next((item for item in _runtime().phone_models() if _name(item) == name), None)


def record(owner):
    """The provider record of the phone model in use, or None (read_provider's shape)."""
    if not on_phone():
        return None
    runtime = _runtime()
    embedded = runtime.record(owner)
    if embedded is None:
        return None
    installed = runtime.status(owner)['installed_models']
    return {
        'model': _name(embedded['model_id']),
        'key': '',
        'base_url': BASE_URL,
        'models': [_name(item) for item in installed],
    }


def with_window(record):
    """The phone engine's fixed window; a setting cannot make it larger."""
    return {**record, 'context_window': _runtime().CONTEXT_LENGTH}


def save(owner, settings):
    """Pick an installed phone model in the chat picker; no address and no key."""
    if 'expected_base_url' in settings and settings['expected_base_url'] != BASE_URL:
        raise HTTPException(409, 'Anbieteradresse hat sich geändert. Bitte erneut auswählen.')
    if settings.get('base_url') not in (None, BASE_URL):
        raise HTTPException(422, 'Die Adresse des Handy-Modells kann nicht geändert werden')
    if settings.get('api_key'):
        raise HTTPException(422, 'Das Modell auf diesem Handy braucht keinen Schlüssel')
    name = settings.get('model')
    if name is None:
        if record(owner) is None:
            raise HTTPException(409, NOT_IN_USE)
        return
    chosen = model_id(name)
    if chosen is None or not on_phone():
        raise HTTPException(422, 'Dieses Modell läuft nicht auf diesem Handy')
    _runtime().set_enabled(owner, True, chosen)


def stop(owner):
    """„Nicht mehr verwenden“: the model leaves the chat and the private helpers."""
    from myai import assistant
    from myai.model_roles import invalidate_provider

    with assistant._lock:
        invalidate_provider(owner, PROVIDER)
    _runtime().set_enabled(owner, False)


def adopt_as_main(owner, provider, model, base_url):
    """Make a model just chosen with „Verwenden“ the chat model if nothing else works.

    A main role on the same provider follows the new model; a working other
    main model or another ready provider is never replaced. Returns True if
    the model is now the main model.
    """
    from myai import assistant
    from myai.model_roles import _PREF_KEY, _saved, resolve_role
    from myai.api.prefs_routes import _update_for_user

    binding = {'provider': provider, 'model': model, 'base_url': base_url}
    with assistant._lock:
        main = _saved(owner).get('main')
        if not (isinstance(main, dict) and main.get('provider') == provider):
            if resolve_role(owner, 'main', inherit_chat=False) is not None:
                return False
            if any(
                assistant._public_provider(owner, other)['chat_ready']
                for other in assistant._PROVIDER_SPECS
                if other != provider and (other != PROVIDER or on_phone())
            ):
                return False
        if main == binding:
            return True

        def update(prefs):
            roles = prefs.get(_PREF_KEY)
            prefs[_PREF_KEY] = {**(roles if isinstance(roles, dict) else {}), 'main': binding}

        _update_for_user(owner, update, inherit_legacy=False)
    return True


def needs_tools(message):
    return isinstance(message, str) and bool(_NEEDS_TOOLS.search(message))


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(
            item['text']
            for item in content
            if isinstance(item, dict) and item.get('type') == 'text' and isinstance(item.get('text'), str)
        )
    return ''


def has_images(messages):
    """The newest message of the person carries pictures; the phone's models read text only."""
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get('role') == 'user':
            content = message.get('content')
            return isinstance(content, list) and any(
                isinstance(item, dict) and item.get('type') in ('image_url', 'image') for item in content
            )
    return False


def prepare(messages, model, *, max_tokens, owner=None):
    """Messages that fit the phone's window: one system message, the newest turns, then what else fits.

    Returns (messages, max_tokens). The current message always stays; 413 if even that does not fit. Next come the
    newest turns of the chat; memories and other sources (they carry a ``source``) get the room that is left, and one
    that is too large for it is skipped.
    """
    from myai.engine.model_context import estimate_tokens
    from myai.prompts import asked

    runtime = _runtime()
    systems, turns = [asked(owner, 'phone', after=FIXED)], []
    # Qwen3-based models think aloud first; on a phone that costs the whole answer.
    switch = '\n/no_think' if model.startswith(('qwen3', 'bonsai')) else ''
    for message in messages:
        role, text = message.get('role'), _text(message.get('content')).replace('\x00', '').strip()
        if role not in _ROLES or not text:
            continue
        if role == 'system':
            if text not in systems:
                systems.append(text)
        else:
            source = bool((message.get('metadata') or {}).get('source'))
            turns.append((source, {'role': role, 'content': text}))
    if not turns or turns[-1][1]['role'] != 'user':
        raise HTTPException(422, 'Bitte eine Nachricht eingeben.')
    reply = max(64, min(max_tokens, runtime.MAX_OUTPUT_TOKENS))
    budget = runtime.CONTEXT_LENGTH - reply - _MARGIN

    def chosen(places):
        system = {'role': 'system', 'content': '\n\n'.join(systems) + switch}
        return [system, *(turns[place][1] for place in sorted(places))]

    def fits(places):
        items = chosen(places)
        data = [len(item['content'].encode()) for item in items]
        return (
            estimate_tokens(items) <= budget
            and len(items) <= runtime.MAX_MESSAGES
            and max(data) <= runtime.MAX_MESSAGE_BYTES
            and sum(data) <= runtime.MAX_PROMPT_BYTES
        )

    last = len(turns) - 1
    kept = [last]
    while not fits(kept):
        # Instructions (a personality, own rules) yield before the question does, the longest first.
        if len(systems) == 1:
            raise HTTPException(413, TOO_LONG)
        systems.remove(max(systems[1:], key=len))
    talk = [place for place in range(last) if not turns[place][0]]
    for place in reversed(talk):
        if not fits([place, *kept]):
            break
        kept.insert(0, place)
    while turns[kept[0]][1]['role'] != 'user':  # a reply without its question confuses small models
        kept.pop(0)
    for place in range(last - 1, -1, -1):
        if turns[place][0] and fits([place, *kept]):
            kept.append(place)
    return chosen(kept), reply


def _visible(text):
    """What may be shown of the text so far: no thinking, no half-written „<think>“."""
    shown = _THINK.sub('', text).lstrip()
    for size in range(min(len(shown), len('<think>') - 1), 0, -1):
        if '<think>'.startswith(shown[-size:]):
            return shown[:-size]
    return shown


def _event(value):
    import json

    return 'data: ' + json.dumps(value, ensure_ascii=False) + '\n\n'


async def stream(owner, model_name, messages, *, max_tokens, user_message, tools_needed=False):
    """The chat turn on this phone, as events of the agent loop's form.

    Errors raise HTTPException with a plain sentence; the chat keeps any part
    already shown. Cancelling the consumer stops the native answer.
    """
    from myai.context_usage import snapshot

    if has_images(messages):
        from myai.context_sources import NO_IMAGES

        yield _event({'delta': NO_IMAGES})
        yield 'data: [DONE]\n\n'
        return
    if tools_needed or needs_tools(user_message):
        yield _event({'delta': TEXT_ONLY})
        yield 'data: [DONE]\n\n'
        return
    runtime = _runtime()
    current = runtime.record(owner)
    if current is None or _name(current['model_id']) != model_name:
        raise HTTPException(409, NOT_IN_USE)
    prepared, reply = prepare(messages, current['model_id'], max_tokens=max_tokens, owner=owner)
    target = with_window({'provider': PROVIDER, 'base_url': BASE_URL, 'model': model_name})
    yield _event({'type': 'context_usage', 'data': snapshot(prepared, target, max_tokens=reply, phase='request')})
    yield _event({'type': 'model_progress', 'text': f'{model_name} schreibt auf diesem Handy …'})
    cancel = threading.Event()
    loop = asyncio.get_running_loop()
    arrived = asyncio.Queue()

    def on_text(text):  # the engine's thread, after each token
        loop.call_soon_threadsafe(arrived.put_nowait, text)

    sent = ''
    for attempt in range(2):
        job = asyncio.ensure_future(
            runtime.answer(owner, current, prepared, max_tokens=reply, cancel=cancel, on_text=on_text)
        )
        try:
            while not (job.done() and arrived.empty()):
                waiting = asyncio.ensure_future(arrived.get())
                await asyncio.wait({job, waiting}, return_when=asyncio.FIRST_COMPLETED)
                if not waiting.done():
                    waiting.cancel()
                    continue
                shown = _visible(waiting.result())
                if shown.startswith(sent) and len(shown) > len(sent):
                    yield _event({'delta': shown[len(sent) :]})
                    sent = shown
            text = job.result()
            break
        except HTTPException as error:
            if error.status_code == 413 and attempt == 0 and len(prepared) > 2 and not sent:
                # The engine counted more tokens than estimated: keep only the question.
                prepared = [prepared[0], prepared[-1]]
                continue
            if error.status_code == 499:
                raise HTTPException(499, 'Antwort abgebrochen.') from None
            if error.status_code == 413:
                raise HTTPException(413, TOO_LONG) from None
            if error.status_code == 409:
                raise HTTPException(409, NOT_IN_USE) from None
            raise HTTPException(502, FAILED) from None
        finally:
            if not job.done():  # the person stopped or left: stop the engine too
                cancel.set()
                job.cancel()
    text = _THINK.sub('', text).strip()
    if not text and not sent:
        raise HTTPException(502, FAILED)
    if text.startswith(sent) and len(text) > len(sent):
        yield _event({'delta': text[len(sent) :]})
    yield 'data: [DONE]\n\n'
