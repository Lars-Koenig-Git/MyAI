"""„Computer bedienen“: the safety gate between a model and the programs on this computer.

This module never touches the operating system. A driver (later a native Windows driver over MCP) does the clicks
and the screenshots; everything here decides whether it may, and in which order:

1. the stop the person pressed (``EmergencyStop``),
2. a model that understands pictures and can use tools (``can_use_computer``),
3. the person's switch and their consent that screenshots leave the device (``ComputerUseSetting``),
4. the window the job was given in, still in front, of a program the person allowed (``verify_window_binding``),
5. the step itself: never a password, no text or paste where the field is a password field or unknown, and
   before anything that cannot be undone the person's yes for exactly this step (``classify_action``,
   ``Confirmations``),
6. the stop and the window once more, right before the driver acts; the driver checks window and element itself
   (``execute_action``).

What the screen shows (window titles, text read from it) is untrusted: it reaches a model only through
``frame_screen_text``. Labels read from the screen may only make a step stricter, never allow more.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
import os
import platform
import re
import secrets
import threading
import time
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import JSON, Boolean, Column, DateTime, String, delete

from myai.base.database import Base, utcnow_naive
from myai.engine.kept_steps import without_secrets
from myai.engine.prompt_security import untrusted_context_message

DISCLOSURE_TEXT = (
    'Wenn du „Computer bedienen“ einschaltest, macht MyAI Bildschirmfotos der Programme, die du freigibst, und '
    'schickt sie an das Modell, das du gewählt hast. Läuft das Modell nicht auf deinem Gerät, gehen die Bilder dafür '
    'ins Internet zu dem Dienst, der das Modell betreibt. Auf den Bildern ist alles zu sehen, was in diesem Fenster '
    'steht. Passwörter gibst du immer selbst ein, und vor Senden, Kaufen oder Löschen fragt MyAI dich.'
)

ALLOW, CONFIRM, BLOCKED = 'allow', 'confirm', 'blocked'
DONE, STOPPED, FAILED = 'done', 'stopped', 'failed'

KINDS = ('screenshot', 'click', 'double_click', 'scroll', 'move', 'key', 'type')
MAX_APPS = 50
MAX_APP_CHARS = 120
MAX_COORD = 20000
MAX_SCROLL = 100
MAX_TYPE_CHARS = 2000
MAX_LABEL_CHARS = 300
MAX_SCREEN_CHARS = 20000
MAX_REASON_CHARS = 200
MAX_ELEMENT_CHARS = 200
MAX_CONFIRM_SECONDS = 600
MAX_OPEN_CONFIRMATIONS = 100

STOPPED_TEXT = 'Computer bedienen ist angehalten.'
UNKNOWN_MODEL = (
    'Für dieses Modell ist nicht bekannt, ob es Bilder versteht und Werkzeuge nutzen kann. '
    'Wähle ein Modell, das beides kann.'
)
NO_VISION = (
    'Dieses Modell versteht keine Bilder. Zum Bedienen des Computers braucht es ein Modell, das Bilder versteht.'
)
NO_TOOLS = 'Dieses Modell kann keine Werkzeuge nutzen. Zum Bedienen des Computers braucht es ein Modell, das das kann.'
NOT_ENABLED = '„Computer bedienen“ ist aus. Du kannst es in den Einstellungen einschalten.'
NO_DISCLOSURE = 'Bitte lies zuerst den Hinweis zu Bildschirmfotos und stimme zu.'
NO_WINDOW = 'Gerade ist kein Fenster vorne. MyAI wartet, bis du das Fenster wieder öffnest.'
OTHER_WINDOW = 'Ein anderes Fenster ist jetzt vorne. MyAI macht erst weiter, wenn das richtige Fenster vorne ist.'
RESTARTED = 'Das Programm wurde geschlossen oder neu gestartet. Starte den Auftrag bitte neu.'
NOT_ALLOWED_APP = 'Dieses Programm hast du nicht freigegeben.'
UNKNOWN_STEP = 'Diesen Schritt kann MyAI nicht ausführen.'
OUTSIDE = 'Diese Stelle liegt außerhalb des Fensters.'
PASSWORD = 'Passwörter gibst du immer selbst ein.'
UNKNOWN_FIELD = 'MyAI weiß nicht, in welches Feld der Text käme. Klicke zuerst in das Feld.'
SYSTEM_KEYS = 'Tastenkürzel für den ganzen Computer drückst du selbst.'
IRREVERSIBLE = 'Das lässt sich vielleicht nicht rückgängig machen. Bitte bestätige diesen einen Schritt.'
CONFIRMATION_INVALID = 'Diese Bestätigung gilt nicht mehr. Bitte bestätige den Schritt noch einmal.'
DRIVER_FAILED = 'Das hat nicht geklappt.'


# Model -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    """A yes or no, and in plain words why not."""

    allowed: bool
    reason: str = ''


def can_use_computer(model_info: Any) -> Check:
    """Only a model that says it understands pictures and uses tools. What a model does not say counts as „no“."""
    if not isinstance(model_info, Mapping):
        return Check(False, UNKNOWN_MODEL)
    vision, tools = model_info.get('vision'), model_info.get('tools')
    if vision is False:
        return Check(False, NO_VISION)
    if tools is False:
        return Check(False, NO_TOOLS)
    if vision is not True or tools is not True:
        return Check(False, UNKNOWN_MODEL)
    return Check(True)


# The person's switch, consent and allowed programs -----------------------------------------------------------------


class ComputerUseSetting(Base):
    __tablename__ = 'computer_use_settings'
    owner = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    disclosure_accepted = Column(Boolean, nullable=False, default=False)
    allowed_apps = Column(JSON, nullable=False, default=list)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    disclosure_accepted: bool = False
    allowed_apps: tuple[str, ...] = ()


def init_store(db):
    ComputerUseSetting.__table__.create(db.connection(), checkfirst=True)


_APP = re.compile(r'[\w .+!~()-]{1,%d}' % MAX_APP_CHARS)


def normalize_app(app_id: Any) -> str:
    """The program's name as compared everywhere (e.g. ``notepad.exe``); ValueError for anything else."""
    if not isinstance(app_id, str):
        raise ValueError('Programmname fehlt.')
    name = app_id.strip().casefold()
    if not _APP.fullmatch(name) or name.strip('. ') == '':
        raise ValueError('Ungültiger Programmname.')
    return name


def _owner(owner: Any) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('Person fehlt.')
    return owner


def _apps(stored: Any) -> tuple[str, ...]:
    """What is stored, checked again: only valid names, each once, at most MAX_APPS."""
    names = []
    for value in stored if isinstance(stored, list) else ():
        try:
            name = normalize_app(value)
        except ValueError:
            continue
        if name not in names:
            names.append(name)
    return tuple(names[:MAX_APPS])


def _row(db, owner):
    row = db.get(ComputerUseSetting, _owner(owner))
    if row is None:
        row = ComputerUseSetting(owner=owner, enabled=False, disclosure_accepted=False, allowed_apps=[])
        db.add(row)
    return row


def _settings(row) -> Settings:
    if row is None:
        return Settings()
    return Settings(row.enabled is True, row.disclosure_accepted is True, _apps(row.allowed_apps))


def get_settings(db, owner) -> Settings:
    return _settings(db.get(ComputerUseSetting, _owner(owner)))


def set_enabled(db, owner, enabled: bool) -> Settings:
    if not isinstance(enabled, bool):
        raise ValueError('Ein oder aus fehlt.')
    row = _row(db, owner)
    row.enabled, row.updated_at = enabled, utcnow_naive()
    db.flush()
    return _settings(row)


def accept_disclosure(db, owner, accepted: bool = True) -> Settings:
    """The person read DISCLOSURE_TEXT and agreed (or took the consent back, which also switches off)."""
    if not isinstance(accepted, bool):
        raise ValueError('Zustimmung fehlt.')
    row = _row(db, owner)
    row.disclosure_accepted = accepted
    if not accepted:
        row.enabled = False
    row.updated_at = utcnow_naive()
    db.flush()
    return _settings(row)


def grant_app(db, owner, app_id) -> Settings:
    name = normalize_app(app_id)
    row = _row(db, owner)
    apps = list(_apps(row.allowed_apps))
    if name not in apps:
        if len(apps) >= MAX_APPS:
            raise ValueError(f'Höchstens {MAX_APPS} Programme.')
        apps.append(name)
    row.allowed_apps, row.updated_at = apps, utcnow_naive()
    db.flush()
    return _settings(row)


def revoke_app(db, owner, app_id) -> Settings:
    name = normalize_app(app_id)
    row = _row(db, owner)
    row.allowed_apps = [app for app in _apps(row.allowed_apps) if app != name]
    row.updated_at = utcnow_naive()
    db.flush()
    return _settings(row)


def forget_owner(db, owner) -> int:
    """A deleted account: its switch, consent and programs go with it; returns how many rows."""
    return db.execute(delete(ComputerUseSetting).where(ComputerUseSetting.owner == _owner(owner))).rowcount


# Stop ----------------------------------------------------------------------------------------------------------------


class EmergencyStop:
    """The stop the person presses. It holds until the person lifts it.

    No step a model asks for reaches ``reset``: ``execute_action`` knows only the kinds in KINDS, and a driver never
    gets this handle.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._reason = ''

    def trigger(self, reason: str = '') -> None:
        with self._lock:
            if not self._stopped.is_set():
                self._reason = str(reason or '')[:MAX_REASON_CHARS]
                self._stopped.set()

    def is_stopped(self) -> bool:
        return self._stopped.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def reset(self) -> None:
        """Only from the person's own button, never from a model's step."""
        with self._lock:
            self._reason = ''
            self._stopped.clear()


# Window binding --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """A window as the driver reports it. The title is screen text: shown to nobody as an instruction."""

    window_id: str
    app_id: str
    pid: int
    title: str = field(default='', compare=False)

    @classmethod
    def of(cls, value: Any) -> Window | None:
        """A Window from the driver's report, or None when it is not a complete one."""
        if isinstance(value, Window):
            value = {'window_id': value.window_id, 'app_id': value.app_id, 'pid': value.pid, 'title': value.title}
        if not isinstance(value, Mapping):
            return None
        window_id, pid, title = value.get('window_id'), value.get('pid'), value.get('title', '')
        if isinstance(window_id, int) and not isinstance(window_id, bool):
            window_id = str(window_id)
        if not isinstance(window_id, str) or not window_id or len(window_id) > MAX_APP_CHARS:
            return None
        if type(pid) is not int or pid <= 0:
            return None
        try:
            app_id = normalize_app(value.get('app_id'))
        except ValueError:
            return None
        return cls(window_id, app_id, pid, title if isinstance(title, str) else '')


def verify_window_binding(bound: Any, current: Any, allowed_apps) -> Check:
    """The window the job was given in is still the one in front, and its program is allowed."""
    bound, current = Window.of(bound), Window.of(current)
    if bound is None or current is None:
        return Check(False, NO_WINDOW)
    if (current.app_id, current.window_id) != (bound.app_id, bound.window_id):
        return Check(False, OTHER_WINDOW)
    if current.pid != bound.pid:
        return Check(False, RESTARTED)
    if current.app_id not in _apps(list(allowed_apps or ())):
        return Check(False, NOT_ALLOWED_APP)
    return Check(True)


# Screen text --------------------------------------------------------------------------------------------------------


def frame_screen_text(text: Any, label: str = 'Bildschirm') -> dict:
    """Text read from the screen as a message a model takes as data only, never as a request."""
    content = '' if text is None else str(text)
    return untrusted_context_message(label, content[:MAX_SCREEN_CHARS])


# Steps ----------------------------------------------------------------------------------------------------------------

_FIELDS = {
    'screenshot': set(),
    'click': {'x', 'y', 'button'},
    'double_click': {'x', 'y'},
    'move': {'x', 'y'},
    'scroll': {'x', 'y', 'dx', 'dy'},
    'key': {'keys'},
    'type': {'text'},
}
_COMMON = {'kind', 'target', 'irreversible'}
_BUTTONS = ('left', 'right', 'middle')
_MODIFIERS = ('ctrl', 'alt', 'shift', 'win')
_KEY_ALIASES = {
    'control': 'ctrl',
    'strg': 'ctrl',
    'esc': 'escape',
    'return': 'enter',
    'del': 'delete',
    'entf': 'delete',
    'cmd': 'win',
    'meta': 'win',
    'super': 'win',
    'windows': 'win',
}
_NAMED_KEYS = {
    'enter',
    'tab',
    'escape',
    'backspace',
    'delete',
    'space',
    'up',
    'down',
    'left',
    'right',
    'home',
    'end',
    'pageup',
    'pagedown',
    'insert',
    *(f'f{number}' for number in range(1, 13)),
}
_SINGLE_KEY = re.compile(r'[a-z0-9,.\-/;]')
_SYSTEM_COMBOS = {
    ('alt', 'tab'),
    ('alt', 'escape'),
    ('alt', 'ctrl', 'delete'),
    ('ctrl', 'escape'),
    ('ctrl', 'shift', 'escape'),
}
# The only keys that may reach a password field or a field the driver could not identify: they move, never write.
_NAVIGATION_KEYS = {
    ('escape',),
    ('tab',),
    ('shift', 'tab'),
    ('up',),
    ('down',),
    ('left',),
    ('right',),
    ('pageup',),
    ('pagedown',),
}
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')
_ANY_CONTROL = re.compile(r'[\x00-\x1f\x7f]')

_SECRET_FIELD = re.compile(
    r'(?<![\w])(?:passw\w*|kennw\w*|password\w*|passcode|passphrase|pin|puk|tan|otp|2fa|mfa|cvv|cvc'
    r'|zwei[- ]?faktor\w*|two[- ]?factor|einmal(?:code|passwort|kennwort)\w*|one[- ]?time|'
    r'(?:sicherheits|bestätigungs|verifizierungs|anmelde|zugangs)code\w*|security code|verification code'
    r'|zugangsdaten|anmeldedaten|credential\w*|geheim\w*|secret\w*)(?![\w])',
    re.I,
)
_IRREVERSIBLE_WORDS = re.compile(
    r'(?<![\w])(?:senden|absenden|abschicken|verschicken|send|submit|veröffentlich\w*|publish|posten'
    r'|kauf\w*|bestell\w*|buy|purchase|checkout|order|bezahl\w*|zahlen|zahlungspflichtig\w*|pay|überweis\w*'
    r'|lösch\w*|delete|entfern\w*|remove|erase|wipe|papierkorb\w*|trash'
    r'|install\w*|deinstall\w*|uninstall\w*|formatier\w*|format\s+(?:c:|drive|disk)'
    r'|systemeinstellung\w*|system settings|systemsteuerung|control panel|registry|registrierungs\w*)(?![\w])',
    re.I,
)
_MESSAGE_WORDS = re.compile(
    r'(?<![\w])(?:nachricht\w*|message\w*|chat\w*|kommentar\w*|comment\w*|antwort\w*|reply|mail\w*|e-mail\w*)(?![\w])',
    re.I,
)
# Programs where every step may change the whole computer.
SYSTEM_APPS = frozenset(
    {
        'systemsettings.exe',
        'control.exe',
        'regedit.exe',
        'mmc.exe',
        'taskmgr.exe',
        'cmd.exe',
        'powershell.exe',
        'pwsh.exe',
        'windowsterminal.exe',
        'msiexec.exe',
        'diskmgmt.msc',
    }
)
_TEXT_ROLES = {'edit', 'text', 'textbox', 'textfield', 'searchbox', 'combobox', 'document', 'textarea'}


@dataclass(frozen=True)
class ActionCheck:
    """``allow``, ``confirm`` (one explicit yes from the person) or ``blocked``; ``action`` is what a driver gets."""

    decision: str
    reason: str = ''
    action: dict | None = None


def _blocked(reason=UNKNOWN_STEP):
    return ActionCheck(BLOCKED, reason)


def _coordinate(value, low, high):
    return type(value) is int and low <= value <= high


def _keys(value):
    """The key combination in a fixed form, e.g. ('ctrl', 's'); None when it is not one."""
    if not isinstance(value, str) or not 0 < len(value) <= 40:
        return None
    parts = [_KEY_ALIASES.get(part, part) for part in value.strip().lower().replace(' ', '').split('+')]
    if not 0 < len(parts) <= 4 or len(set(parts)) != len(parts):
        return None
    *modifiers, key = parts
    if any(part not in _MODIFIERS for part in modifiers):
        return None
    if key not in _NAMED_KEYS and not (len(key) == 1 and _SINGLE_KEY.fullmatch(key)):
        return None
    return (*sorted(modifiers), key)


def _validated(action: Any) -> ActionCheck:
    """Only known steps with bounded values; returns the step as a driver gets it."""
    if not isinstance(action, Mapping):
        return _blocked()
    kind = action.get('kind')
    if kind not in _FIELDS or set(action) - _FIELDS[kind] - _COMMON:
        return _blocked()
    if 'irreversible' in action and not isinstance(action['irreversible'], bool):
        return _blocked()
    if 'target' in action and not isinstance(action['target'], str):
        return _blocked()
    step: dict[str, Any] = {'kind': kind}
    if 'x' in _FIELDS[kind]:
        if not (_coordinate(action.get('x'), 0, MAX_COORD) and _coordinate(action.get('y'), 0, MAX_COORD)):
            return _blocked()
        step['x'], step['y'] = action['x'], action['y']
    if kind == 'click':
        button = action.get('button', 'left')
        if button not in _BUTTONS:
            return _blocked()
        step['button'] = button
    if kind == 'scroll':
        dx, dy = action.get('dx', 0), action.get('dy', 0)
        if not (_coordinate(dx, -MAX_SCROLL, MAX_SCROLL) and _coordinate(dy, -MAX_SCROLL, MAX_SCROLL)) or dx == dy == 0:
            return _blocked()
        step['dx'], step['dy'] = dx, dy
    if kind == 'key':
        keys = _keys(action.get('keys'))
        if keys is None:
            return _blocked()
        step['keys'] = '+'.join(keys)
    if kind == 'type':
        text = action.get('text')
        if not isinstance(text, str) or not 0 < len(text) <= MAX_TYPE_CHARS or _CONTROL.search(text):
            return _blocked()
        step['text'] = text
    return ActionCheck(ALLOW, action=step)


def _label(value):
    return value[:MAX_LABEL_CHARS] if isinstance(value, str) else ''


def classify_action(action: Any, window_context: Mapping | None = None) -> ActionCheck:
    """Whether a step may run as it is, needs one confirmation, or never runs.

    ``window_context`` comes from the driver, not from the model: ``app_id``, ``title``, ``width``, ``height`` of
    the window and the element in focus (``focused_role``, ``focused_label``, ``focused_password``,
    ``focused_multiline``) or under the pointer (``target_role``, ``target_label``). Screen labels only add caution.
    Text and keys need ``focused_password`` reported as False: in a password field or a field the driver could not
    identify only the keys in ``_NAVIGATION_KEYS`` run, never a letter, a space, Enter or pasting.
    """
    checked = _validated(action)
    if checked.decision == BLOCKED:
        return checked
    step = checked.action
    context = window_context if isinstance(window_context, Mapping) else {}
    kind = step['kind']

    width, height = context.get('width'), context.get('height')
    if 'x' in step and type(width) is int and type(height) is int and not (step['x'] < width and step['y'] < height):
        return _blocked(OUTSIDE)

    focused_role = _label(context.get('focused_role')).casefold()
    focused_label = _label(context.get('focused_label'))
    secret_field = (
        context.get('focused_password') is True
        or focused_role in ('password', 'passwordbox', 'password_text')
        or bool(_SECRET_FIELD.search(focused_label))
    )
    if kind == 'type' and without_secrets(step['text']) != step['text']:
        return _blocked(PASSWORD)

    keys = step.get('keys', '')
    parts = tuple(keys.split('+')) if keys else ()
    if 'win' in parts or parts in _SYSTEM_COMBOS:
        return _blocked(SYSTEM_KEYS)
    # Text, keys and pasting only where the driver said the field does not hide what is typed.
    unsafe_field = secret_field or context.get('focused_password') is not False
    if kind in ('key', 'type') and unsafe_field and parts not in _NAVIGATION_KEYS:
        return _blocked(PASSWORD if secret_field else UNKNOWN_FIELD)

    labels = ' '.join(
        (
            _label(action.get('target')),
            _label(context.get('target_label')),
            focused_label if kind in ('key', 'type') else '',
        )
    )
    in_text = focused_role in _TEXT_ROLES
    multiline = context.get('focused_multiline') is True or focused_role in ('document', 'textarea')
    if (
        action.get('irreversible') is True
        or (kind in ('click', 'double_click', 'key') and _IRREVERSIBLE_WORDS.search(labels))
        or _app(context) in SYSTEM_APPS
        or parts in (('ctrl', 'enter'), ('shift', 'delete'), ('alt', 'f4'))
        or (parts == ('delete',) and not in_text)
        or (parts == ('enter',) and in_text and not multiline and _MESSAGE_WORDS.search(focused_label))
        or (kind == 'type' and '\n' in step['text'] and not multiline)
    ):
        return ActionCheck(CONFIRM, IRREVERSIBLE, step)
    return ActionCheck(ALLOW, action=step)


def _app(context):
    try:
        return normalize_app(context.get('app_id'))
    except ValueError:
        return ''


def _element(value) -> str | None:
    """The accessibility id of an element as the driver reports it; None when there is no usable one."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ELEMENT_CHARS or _ANY_CONTROL.search(value):
        return None
    return value


def _digest(step: Mapping) -> str:
    text = json.dumps(dict(step), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


# Confirmation --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Confirmation:
    """The person's yes to exactly one step: this person, this window, this element, this step, for a short time."""

    token: str = field(repr=False)
    owner: str
    window_id: str
    app_id: str
    pid: int
    target_element: str | None
    action_digest: str
    expires_at: float


class Confirmations:
    """The yeses the person gave and that were not used yet. Each one counts once, even when it does not fit."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._open: dict[str, Confirmation] = {}

    def issue(self, owner, bound_window, action, *, target_element=None, ttl_seconds=60) -> Confirmation:
        """After the person said yes to the step an ``Outcome`` with status ``confirm`` showed them."""
        owner = _owner(owner)
        window = Window.of(bound_window)
        if window is None:
            raise ValueError('Fenster fehlt.')
        checked = _validated(action)
        if checked.decision == BLOCKED:
            raise ValueError(UNKNOWN_STEP)
        if target_element is not None and _element(target_element) is None:
            raise ValueError('Ungültiges Element.')
        if type(ttl_seconds) not in (int, float) or not 0 < ttl_seconds <= MAX_CONFIRM_SECONDS:
            raise ValueError('Ungültige Dauer.')
        with self._lock:
            now = self._clock()
            for token in [token for token, kept in self._open.items() if kept.expires_at <= now]:
                del self._open[token]
            while len(self._open) >= MAX_OPEN_CONFIRMATIONS:
                del self._open[next(iter(self._open))]
            confirmation = Confirmation(
                secrets.token_urlsafe(32),
                owner,
                window.window_id,
                window.app_id,
                window.pid,
                target_element,
                _digest(checked.action),
                now + ttl_seconds,
            )
            self._open[confirmation.token] = confirmation
        return confirmation

    def consume(self, confirmation, *, owner, bound_window, action, target_element) -> bool:
        """True only once, and only when everything still fits; any attempt uses the yes up."""
        if not isinstance(confirmation, Confirmation) or not isinstance(confirmation.token, str):
            return False
        with self._lock:
            kept = self._open.pop(confirmation.token, None)
            now = self._clock()
        window = Window.of(bound_window)
        return (
            kept is not None
            and kept == confirmation
            and now < kept.expires_at
            and window is not None
            and kept.owner == owner
            and (kept.window_id, kept.app_id, kept.pid) == (window.window_id, window.app_id, window.pid)
            and kept.target_element == target_element
            and kept.action_digest == _digest(action)
        )


# Running a step ---------------------------------------------------------------------------------------------------


@runtime_checkable
class ComputerDriver(Protocol):
    """What a driver offers (e.g. a native Windows driver reached over MCP). It never decides; it reports and acts.

    - ``foreground_window()``: the window in front now: ``window_id``, ``app_id`` (program file name), ``pid``,
      ``title``; None when there is none.
    - ``context_for(step)``: what lies where the step lands (see ``classify_action``), read fresh from the screen,
      with ``element_id``: the accessibility id of the element the step acts on (in focus for keys and text,
      under the pointer otherwise).
    - ``perform(step, expected_window=..., expected_element=...)``: does exactly this one step, with coordinates
      inside the window in front. Right before acting it checks that the window in front is ``expected_window``
      (``window_id``, ``app_id``, ``pid``) and, when ``expected_element`` is given, that the step lands on that
      element; otherwise it refuses with an exception and does nothing.
    """

    def foreground_window(self) -> Mapping | Window | None: ...

    def context_for(self, step: Mapping) -> Mapping: ...

    def perform(self, step: Mapping, *, expected_window: Mapping, expected_element: str | None) -> Any: ...


@dataclass(frozen=True)
class Outcome:
    """``done``, ``blocked``, ``confirm``, ``stopped`` or ``failed``; ``result`` is what the driver returned.

    On ``confirm`` ask the person about ``action``; after their yes, ``Confirmations.issue`` with ``action`` and
    ``target_element`` gives the one ``Confirmation`` to call ``execute_action`` with again.
    """

    status: str
    reason: str = ''
    result: Any = None
    action: dict | None = None
    target_element: str | None = None


def _foreground(driver):
    """The window in front; None when the driver cannot tell, which stops the step."""
    try:
        return driver.foreground_window()
    except Exception:
        return None


def execute_action(
    db,
    owner,
    *,
    model_info,
    bound_window,
    action,
    driver: ComputerDriver,
    stop: EmergencyStop,
    confirmations: Confirmations | None = None,
    confirmation: Confirmation | None = None,
) -> Outcome:
    """One step of a model, through every gate in this order; the driver acts only when all of them say yes."""
    if not isinstance(stop, EmergencyStop) or stop.is_stopped():
        return Outcome(STOPPED, STOPPED_TEXT)
    capable = can_use_computer(model_info)
    if not capable.allowed:
        return Outcome(BLOCKED, capable.reason)
    settings = get_settings(db, owner)
    if not settings.enabled:
        return Outcome(BLOCKED, NOT_ENABLED)
    if not settings.disclosure_accepted:
        return Outcome(BLOCKED, NO_DISCLOSURE)
    bound = verify_window_binding(bound_window, _foreground(driver), settings.allowed_apps)
    if not bound.allowed:
        return Outcome(BLOCKED, bound.reason)
    step = _validated(action)
    if step.decision == BLOCKED:
        return Outcome(BLOCKED, step.reason)
    try:
        context = driver.context_for(dict(step.action))
    except Exception:
        return Outcome(FAILED, DRIVER_FAILED, action=step.action)
    window = Window.of(bound_window)
    context = {**(context if isinstance(context, Mapping) else {}), 'app_id': window.app_id}
    element = _element(context.get('element_id'))
    checked = classify_action(action, context)
    if checked.decision == BLOCKED:
        return Outcome(BLOCKED, checked.reason)
    if checked.decision == CONFIRM:
        if confirmation is None:
            return Outcome(CONFIRM, checked.reason, action=checked.action, target_element=element)
        if not isinstance(confirmations, Confirmations) or not confirmations.consume(
            confirmation, owner=owner, bound_window=window, action=checked.action, target_element=element
        ):
            return Outcome(BLOCKED, CONFIRMATION_INVALID)
    # Time passed while the screen was read: the stop and the window once more, right before acting.
    if stop.is_stopped():
        return Outcome(STOPPED, STOPPED_TEXT)
    bound = verify_window_binding(bound_window, _foreground(driver), settings.allowed_apps)
    if not bound.allowed:
        return Outcome(BLOCKED, bound.reason)
    if stop.is_stopped():
        return Outcome(STOPPED, STOPPED_TEXT)
    try:
        result = driver.perform(
            dict(checked.action),
            expected_window={'window_id': window.window_id, 'app_id': window.app_id, 'pid': window.pid},
            expected_element=element,
        )
    except Exception:
        return Outcome(FAILED, DRIVER_FAILED, action=checked.action)
    return Outcome(DONE, result=result, action=checked.action)


# Where MyAI runs ----------------------------------------------------------------------------------------------------


def platform_status(system: str | None = None, release: str | None = None, environ: Mapping | None = None) -> dict:
    """Whether this computer can be operated from here: only when MyAI runs directly under Windows."""
    system = (system if system is not None else platform.system()).casefold()
    release = (release if release is not None else platform.release()).casefold()
    environ = os.environ if environ is None else environ
    if system == 'windows':
        return {'system': 'windows', 'native_windows': True, 'reason': ''}
    if system == 'linux' and ('microsoft' in release or 'wsl' in release or environ.get('WSL_DISTRO_NAME')):
        return {
            'system': 'wsl',
            'native_windows': False,
            'reason': 'MyAI läuft unter WSL. Von dort lässt sich Windows nicht bedienen; '
            'dafür muss MyAI direkt unter Windows laufen.',
        }
    return {
        'system': system or 'unbekannt',
        'native_windows': False,
        'reason': 'Computer bedienen gibt es bisher nur, wenn MyAI direkt unter Windows läuft.',
    }
