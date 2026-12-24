"""Ehrliche Auskunft über MyAI selbst (Marktprüfung 3.12., Liste 1 Nr. 3, 9 und 11).

„Was hast du heute gemacht?“ and „Worauf hast du Zugriff?“ are answered from
MyAI's own records, never by the model: models like to invent what they did or
may do. The protocol (``myai.action_log``) says what MyAI changed; the rights,
the connected mailboxes and calendars, the web switch and the model settings
say what it may do and what leaves the device.

The chat answers such a question without the model: the saved answer is one
sentence built from counts, its metadata only names the kind of card and the
time span. The card itself loads these reports when it is shown. Neither holds
a key, a token, mail text or anything read from outside, and only the person's
own typed question starts it, so read content can neither trigger nor fake it.

The start page asks ``readiness`` which ideas can start at once and which lead
to a setup step first.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import ipaddress
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix='/api/myai/assistant/self')

ACCESS = 'access'
ACTIVITY = 'activity'
TODAY, YESTERDAY, RECENT = 'today', 'yesterday', 'recent'
_LONGEST_QUESTION = 160
_FILL = r'(?:\s+(?:eigentlich|alles|genau|überhaupt|denn|so))*'
_PREFIX = r'(?:(?:sag\s+mal|und|also|kurz|bitte)[\s,]+)*'
_WHEN = (
    r'heute|gestern|zuletzt|bisher|schon|alles|so|eigentlich|für\s+mich|diese\s+woche|'
    r'in\s+letzter\s+zeit|in\s+den\s+letzten\s+tagen'
)
_DONE = r'gemacht|erledigt|getan|geändert'
# Only these make clear the question is about MyAI's own actions, not about the last answer.
_CLEAR_SPAN = re.compile(
    r'\b(?:heute|gestern|für\s+mich|diese\s+woche|in\s+letzter\s+zeit|in\s+den\s+letzten\s+tagen|today|yesterday|for\s+me)\b'
)
_ACTIVITY = re.compile(
    _PREFIX + rf'(?:was\s+hast\s+du(?P<a>(?:\s+(?:{_WHEN}))+)\s+(?:{_DONE})'
    rf'|zeig(?:e)?\s+mir,?\s+was\s+du(?P<b>(?:\s+(?:{_WHEN}))+)\s+(?:{_DONE})\s+hast'
    r'|what\s+(?:did\s+you\s+do\s+(?P<c>today|yesterday)|have\s+you\s+done(?P<d>\s+for\s+me(?:\s+today)?)))',
    re.I,
)


def _access_pattern(name):
    names = sorted({'myai', re.escape(name.lower())} if name else {'myai'}, key=len, reverse=True)
    who = '|'.join(names)
    return re.compile(
        _PREFIX + rf'(?:(?:worauf|auf\s+was)\s+hast\s+du{_FILL}\s+zugriff'
        r'(?:\s+(?:auf|bei)\s+meine[nm]?\s+(?:daten|gerät|konten|computer|handy|pc))?'
        rf'|welche\s+(?:zugriffe|rechte|berechtigungen)\s+hast\s+du{_FILL}'
        rf'|was\s+darfst\s+du{_FILL}(?:\s+(?:tun|machen))?'
        rf'|was\s+darf\s+(?:{who}){_FILL}(?:\s+(?:tun|machen))?'
        rf'|(?:worauf|auf\s+was)\s+hat\s+(?:{who}){_FILL}\s+zugriff'
        r'|welche\s+daten\s+verlassen\s+(?:mein|das|dieses)\s+(?:gerät|handy|computer|pc)'
        r'|what\s+(?:do\s+you\s+have\s+access\s+to|can\s+you\s+access|are\s+you\s+allowed\s+to\s+do))'
        rf'(?:,?\s+(?:{who}))?',
        re.I,
    )


def question_kind(message, name=''):
    """('access', None), ('activity', span) or None, only for an unambiguous question.

    A plain „Was hast du gemacht?“ may be about the last answer, so a time
    word or „für mich“ is needed; anything longer, multi-line or otherwise
    worded goes to the model as usual.
    """
    if not isinstance(message, str):
        return None
    question = ' '.join(message.split())
    if not question or len(question) > _LONGEST_QUESTION or '\n' in message.strip():
        return None
    question = question.rstrip(' ?!.').strip()
    if _access_pattern(name or '').fullmatch(question):
        return ACCESS, None
    if match := _ACTIVITY.fullmatch(question):
        words = ' '.join(filter(None, match.group('a', 'b', 'c', 'd'))).lower()
        if not _CLEAR_SPAN.search(words):
            return None  # „Was hast du alles geändert?“ may be about a text in this chat
        if 'gestern' in words or 'yesterday' in words:
            return ACTIVITY, YESTERDAY
        if 'heute' in words or 'today' in words:
            return ACTIVITY, TODAY
        return ACTIVITY, RECENT
    return None


# Time spans ----------------------------------------------------------------------


def _zone(name):
    if name:
        from myai.engine.user_time import resolve_user_timezone

        try:
            return resolve_user_timezone(name)
        except (ValueError, KeyError, OSError):
            pass
    return datetime.now().astimezone().tzinfo


def span_bounds(span, timezone_name=None, *, now=None):
    """Naive UTC (start, end) of a span in the person's time zone, as the protocol stores times."""
    from myai.action_log import UNDO_DAYS

    zone = _zone(timezone_name)
    now = (now or datetime.now(timezone.utc)).astimezone(zone)
    midnight = datetime.combine(now.date(), time(), zone)
    start, end = {
        TODAY: (midnight, now + timedelta(seconds=1)),
        YESTERDAY: (midnight - timedelta(days=1), midnight),
    }.get(span, (now - timedelta(days=UNDO_DAYS), now + timedelta(seconds=1)))

    def utc(value):
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    return utc(start), utc(end)


_SPAN_TEXT = {TODAY: 'Heute', YESTERDAY: 'Gestern', RECENT: 'In den letzten 7 Tagen'}


def _parse(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment


# Was hast du gemacht? ----------------------------------------------------------------

_DONE_STATES = {'ausgeführt', 'rückgängig gemacht'}
# What waits for the person, by where they decide it.
_WAITING_STATES = {'wartet auf deine Freigabe', 'wartet auf deine Erlaubnis'}
_MAIL_DOMAINS = {'managed_mail_send', 'mail_action'}
# Spoken and English summaries name kinds, never an entry's own text.
_KINDS = {
    'local_todo': ('eine', 'Aufgabe', 'Aufgaben'),
    'local_calendar': ('einen', 'Termin', 'Termine'),
    'local_memory': ('eine', 'Erinnerung', 'Erinnerungen'),
    'local_document': ('ein', 'Dokument', 'Dokumente'),
    'local_file': ('eine', 'Datei', 'Dateien'),
    'local_schedule': ('eine', 'Automation', 'Automationen'),
    'local_contact': ('einen', 'Kontakt', 'Kontakte'),
    'local_package': ('eine', 'Änderung', 'Änderungen'),
    'local_board': ('eine', 'Kachel', 'Kacheln'),
    'local_table': ('eine', 'Tabellenansicht', 'Tabellenansichten'),
}
_KINDS_EN = {
    'local_todo': ('a', 'task', 'tasks'),
    'local_calendar': ('an', 'appointment', 'appointments'),
    'local_memory': ('a', 'memory', 'memories'),
    'local_document': ('a', 'document', 'documents'),
    'local_file': ('a', 'file', 'files'),
    'local_schedule': ('an', 'automation', 'automations'),
    'local_contact': ('a', 'contact', 'contacts'),
    'local_package': ('a', 'change', 'changes'),
    'local_board': ('a', 'tile', 'tiles'),
    'local_table': ('a', 'table view', 'table views'),
}


def _join_request(app_state, owner):
    """Whether a new device waits for this person's „Zulassen?“ right now (U7); False when unknown.

    A new device always joins the account of this device's only profile
    (``JoinService.owner``, None with several profiles), so the request counts
    only for that profile, never for every profile signed in here.
    """
    service = getattr(app_state, 'account_join', None) if app_state is not None else None
    try:
        return bool(service is not None and service.requests.pending()) and service.owner() == owner
    except Exception:
        return False


def activity_report(owner, since, until, app_state=None):
    """What MyAI changed between two naive UTC times, newest first, from the protocol.

    Only the areas MyAI changes itself (to-dos, its calendar, memories,
    documents, automations) count and show; device and key events do not.
    An entry belongs to the span it was made in, so a later undo keeps it there.
    Questions („Darf ich …?“) are not actions. Waiting requests are counted
    wherever they are in time, by where the person decides them.
    """
    from myai.action_log import ASK, DOMAINS, PENDING, entries

    items = []
    waiting = {'protocol': 0, 'mail': 0, 'device': 1 if _join_request(app_state, owner) else 0}
    for entry in entries(owner, limit=100):
        area = entry.get('area')
        if entry.get('can_answer') or entry.get('can_confirm'):
            waiting['protocol'] += 1
        elif entry.get('status') in _WAITING_STATES and area in _MAIL_DOMAINS:
            waiting['mail'] += 1
        elif entry.get('status') in _WAITING_STATES and area in ('calendar', 'calendar_write'):
            waiting['protocol'] += 1
        if area not in DOMAINS or entry.get('action') == ASK:
            continue
        made = _parse(entry.get('created'))
        if made is None or not since <= made < until:
            continue
        items.append(
            {
                'id': entry['id'],
                'area': area,
                'at': made.replace(microsecond=0).isoformat() + 'Z',
                'text': entry.get('summary') or 'Änderung',
                'status': entry.get('status') or '',
                'can_undo': bool(entry.get('can_undo')),
                'undone': entry.get('status') == 'rückgängig gemacht',
                'waiting': entry.get('status') == action_status(PENDING),
            }
        )
    items.sort(key=lambda item: item['at'], reverse=True)
    return {'items': items, 'waiting': {**waiting, 'total': sum(waiting.values())}}


def action_status(status):
    from myai.action_log import STATUS_TEXT

    return STATUS_TEXT.get(status, status)


def _done(report):
    return [item for item in report['items'] if item['status'] in _DONE_STATES]


def _count(number, kind, language='de'):
    if language == 'en':
        article, one, many = _KINDS_EN.get(kind, ('a', 'change', 'changes'))
    else:
        article, one, many = _KINDS.get(kind, ('eine', 'Änderung', 'Änderungen'))
    return f'{article} {one}' if number == 1 else f'{number} {many}'


def _kinds(done, language='de'):
    """„eine Aufgabe und 2 Termine“: kinds and counts, never an entry's own text."""
    kinds = {}
    for item in done:
        kinds[item['area']] = kinds.get(item['area'], 0) + 1
    return _listing([_count(n, kind, language) for kind, n in kinds.items()], 'and' if language == 'en' else 'und')


def _listing(parts, last='und'):
    return ', '.join(parts[:-1]) + f' {last} ' + parts[-1] if len(parts) > 1 else parts[0]


def activity_sentence(span, report, *, spoken=False, language='de'):
    """Plain sentences from counts only: the saved chat answer, also what is read aloud."""
    done = _done(report)
    waiting = report['waiting']['total'] if isinstance(report['waiting'], dict) else report['waiting']
    if language == 'en':
        when = {TODAY: 'Today', YESTERDAY: 'Yesterday'}.get(span, 'In the last 7 days')
        if not done:
            sentence = f'{when} I changed nothing for you.'
        elif spoken:
            sentence = f'{when} I created or changed {_kinds(done, "en")}.'
        else:
            sentence = f'{when} I did {len(done)} {"thing" if len(done) == 1 else "things"} for you; the list is below.'
        if waiting:
            sentence += f' {waiting} {"request is" if waiting == 1 else "requests are"} waiting for your approval.'
        return sentence
    when = _SPAN_TEXT.get(span, _SPAN_TEXT[RECENT])
    if not report['items']:
        sentence = f'{when} habe ich nichts für dich geändert.'
    elif not done:
        sentence = f'{when} habe ich nichts erledigt. Was im Protokoll steht, siehst du hier.'
    elif spoken:
        sentence = f'{when} habe ich {_kinds(done)} angelegt oder geändert.'
    elif len(done) == 1:
        sentence = f'{when} habe ich eine Sache für dich erledigt. Hier steht sie, direkt aus dem Protokoll.'
    else:
        sentence = f'{when} habe ich {len(done)} Dinge für dich erledigt. Hier stehen sie, direkt aus dem Protokoll.'
    if waiting:
        sentence += f' {waiting} {"Anfragen warten" if waiting != 1 else "Anfrage wartet"} auf deine Freigabe.'
    return sentence


async def fixed_answer(owner, report, *, spoken=False, language='de', app_state=None):
    """The saved chat answer for a self-report card: built from data, never from the model."""
    from myai.assistant_name import name_for

    language = 'en' if language == 'en' else 'de'
    if report.get('kind') == ACTIVITY:
        since, until = _parse(report.get('since')), _parse(report.get('until'))
        found = activity_report(owner, since, until, app_state)
        return activity_sentence(report.get('span'), found, spoken=spoken, language=language)
    name = name_for(owner)
    if language == 'en':
        return f'This is how {name} is set up right now, straight from your settings:'
    if spoken:
        return access_spoken(await access_report(owner, app_state), name)
    return access_sentence(name)


# Worauf hast du Zugriff? -----------------------------------------------------------

# The four states of a right (U5 B), worded as in Einstellungen → Protokoll und Rechte.
STATE_TEXT = {'ask': 'Fragt beim ersten Mal', 'yes': 'Darf ändern', 'read': 'Nur lesen', 'no': 'Gar nicht'}
MEMORY_TEXT = {'yes': 'An', 'read': 'Aus'}  # a plain switch there
RIGHTS = (
    ('myai_allow_todos', 'Aufgaben'),
    ('myai_allow_calendar', 'Termine im Kalender von {name}'),
    ('myai_allow_documents', 'Dokumente anlegen'),
    ('myai_memory_writes', 'Sich etwas merken'),
    ('myai_allow_schedules', 'Automationen anlegen und löschen'),
    ('myai_allow_contacts', 'Kontakte nachschlagen und anlegen'),
)
_MAIL_PROVIDERS = {'google': 'Google', 'microsoft': 'Microsoft', 'imap': 'anderes Postfach'}
_CALENDAR_PROVIDERS = {
    'google': 'Google',
    'microsoft': 'Microsoft',
    'caldav': 'Kalender-Konto',
    'ics': 'Kalender-Adresse',
}


def _state(prefs, key):
    from myai.permission_ask import KEYS as ASKED, clean

    value = clean(prefs, key)
    if key == 'myai_memory_writes':
        # Nothing to ask once and no „Gar nicht“: reading memories is the switch under „Wissen und Verhalten“.
        return 'yes' if value in (None, True) else 'read'
    if key not in ASKED:
        return 'yes' if value in (None, True) else 'no'
    return {None: 'ask', True: 'yes', 'read': 'read'}.get(value, 'no')


def where(provider, base_url):
    """Where a model runs, for people: on this phone, this device, the home network or the internet."""
    from myai import phone_model

    if provider == phone_model.PROVIDER:
        return 'phone'
    try:
        host = (urlsplit(base_url).hostname or '').rstrip('.').lower()
    except (TypeError, ValueError):
        return 'internet'
    if host in ('localhost', 'localhost.localdomain') or host.endswith('.localhost'):
        return 'device'
    if host.endswith(('.local', '.lan', '.home.arpa')):
        return 'home'
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return 'internet'
    if address.is_loopback:
        return 'device'
    return 'home' if address.is_private or address.is_link_local else 'internet'


_WHERE_TEXT = {
    'phone': 'läuft auf diesem Handy',
    'device': 'läuft auf diesem Gerät',
    'home': 'läuft in deinem Heimnetz',
}


def _models(owner):
    from myai import assistant, phone_model

    rows = []
    for provider in assistant._PROVIDER_SPECS:
        if provider == phone_model.PROVIDER and not phone_model.on_phone():
            continue
        public = assistant._public_provider(owner, provider)
        if not public['chat_ready']:
            continue
        place = where(provider, public['base_url'])
        label = public['label']
        where_text = _WHERE_TEXT.get(place, f'bei {label} im Internet')
        if provider == 'custom' and place == 'internet':
            host = urlsplit(public['base_url']).hostname or ''
            label = f'{label} ({host})' if host else label
            where_text = 'läuft auf deinem Server im Internet'
        rows.append(
            {
                'provider': provider,
                'label': label,
                'model': str(public['model'] or ''),
                'where': place,
                'where_text': where_text,
            }
        )
    return rows


async def _mailboxes(owner):
    from myai.mail_accounts import accounts

    try:
        listed = (await accounts(owner))['accounts']
    except Exception:  # an unreadable mail store shows as „keins verbunden“, never as an error card
        return []
    return [
        {
            'label': str(item.get('label') or 'Postfach'),
            'provider': _MAIL_PROVIDERS.get(item.get('provider'), 'Postfach'),
            # Drafts need only reading (myai.mail_tool); sending is its own grant, always after a click.
            'send': bool(item.get('send_enabled')) and not item.get('send_reconnect'),
            'tidy': bool(item.get('modify_enabled')) and not item.get('modify_reconnect'),
        }
        for item in listed
    ]


def _calendars(owner):
    from myai.calendar_connectors import list_accounts
    from myai.calendar_write_access import list_targets

    try:
        accounts = [item for item in list_accounts(owner) if item.get('enabled', True)]
        writable = {item['account_id'] for item in list_targets(owner) if item.get('authorized')}
    except Exception:
        return []
    return [
        {
            'label': str(item.get('label') or item.get('account_email') or 'Kalender'),
            'provider': _CALENDAR_PROVIDERS.get(item.get('provider'), 'Kalender'),
            'prepare': item.get('id') in writable,
        }
        for item in accounts
    ]


def _drive_backup(owner):
    import os

    if os.environ.get('MYAI_RUNTIME') == 'android':
        return False
    try:
        from myai.drive_backup import _load

        _client, data, refresh = _load(owner)
    except Exception:
        return False
    return bool(refresh and data.get('sub'))


def _paired_devices(owner, app_state=None):
    """Names of the devices this one syncs with (U6/U7): „Handy“, „PC“, with a short code when alike."""
    try:
        import myai.base.database as database
        from myai.app import device_key_transfer as keys
        from myai.app.device_sync_store import list_peers

        with database.SessionLocal() as db:
            peers = list_peers(db, owner)
    except Exception:
        return []
    runner = getattr(app_state, 'device_sync', None) if app_state is not None else None
    names = []
    for peer in peers:
        kind = keys._kinds.get((owner, peer['pin_hex']))
        if kind is None and runner is not None:
            kind = (runner.result(owner, peer['pin_hex']) or {}).get('peer_device')
        names.append({'phone': 'Handy', 'pc': 'PC'}.get(kind, 'weiteres Gerät'))
    return [
        f'{name} ({peers[index]["pin_hex"][:6]})' if names.count(name) > 1 else name for index, name in enumerate(names)
    ]


def _services(owner):
    """Services connected under „Verbindungen“: name, host and what MyAI may do there; never a sign-in."""
    from myai.app import mcp_rules, mcp_store

    try:
        rows = mcp_store.all_of(owner)
    except Exception:
        return []
    services = []
    for _, name, config in rows:
        allowed = [t for t in config['tools'] if mcp_rules.mode(config, t) in (mcp_rules.READ, mcp_rules.ASK)]
        rights = [
            label
            for label, reading in (('lesen', True), ('ändern', False))
            if any(mcp_rules.reads(config, tool) is reading for tool in allowed)
        ]
        try:
            host = urlsplit(str(config.get('endpoint') or '')).hostname or ''
        except ValueError:
            host = ''
        services.append(
            {
                'label': str(name or host or 'Dienst')[:120],
                'host': host,
                'granted': len(allowed),
                'rights': rights,
            }
        )
    return services


def _image_model(owner):
    """The model chosen for „Bilder erzeugen“ (myai.role_images), if any."""
    from myai import assistant
    from myai.model_roles import resolve_role

    try:
        record = resolve_role(owner, 'images', inherit_chat=False)
    except Exception:
        return None
    if not record:
        return None
    label = assistant._PROVIDER_SPECS.get(record['provider'], {}).get('label') or record['provider']
    place = where(record['provider'], record['base_url'])
    return {
        'provider': record['provider'],
        'label': label,
        'model': str(record['model'] or ''),
        'use': 'Bilder erzeugen',
        'where': place,
        'where_text': _WHERE_TEXT.get(place, f'bei {label} im Internet'),
    }


def _mail_model_sentence(owner, on_device):
    """Which model reads mail (myai.mail_model): this device only, a chosen mail model, or the chat model."""
    if on_device:
        return 'Mails liest nur das Modell auf diesem Gerät.'
    from myai.model_roles import resolve_role

    try:
        record = resolve_role(owner, 'mail', inherit_chat=False)
    except Exception:
        record = None
    if record:
        place = where(record['provider'], record['base_url'])
        if place != 'internet':
            return f'Mails liest das Modell „{record["model"]}“; es {_WHERE_TEXT[place]}.'
        return f'Mails liest das Modell „{record["model"]}“ im Internet.'
    return 'Wenn du nach Mails fragst, gehen die gelesenen Mails an das Chatmodell.'


_SEARCH_LEAVES = {
    'brave': 'Suchanfragen gehen an den Suchdienst Brave.',
    'shared': 'Suchanfragen gehen an den gemeinsamen Suchdienst.',
    'openrouter': 'Suchanfragen gehen an OpenRouter.',
    'tavily': 'Suchanfragen gehen an den Suchdienst Tavily.',
    'searxng': 'Suchanfragen gehen an deinen SearXNG-Dienst.',
}


async def access_report(owner, app_state=None):
    """What MyAI may do and what leaves the device, from the settings only.

    No keys, tokens, passwords or mail content: only names the person chose or
    connected (mailbox address, calendar name, model name) and switches.
    """
    from myai.assistant import _owner_preferences
    from myai.assistant_name import name_for
    from myai.assistant_context import web_enabled_for
    from myai.context_preferences import MAIL_ON_DEVICE
    from myai.mail_accounts import mail_reading_allowed
    from myai.search_settings import search_route

    prefs = _owner_preferences(owner)
    name = name_for(owner)
    models = _models(owner)
    mail_read = mail_reading_allowed(owner)
    mailboxes = await _mailboxes(owner)
    calendars = _calendars(owner)
    web = web_enabled_for(owner)
    # EI1: derselbe Suchweg wie „Verbindungen“ und „Websuche“ (search_settings.search_route), auch über OpenRouter.
    route = search_route(owner)
    search = route[0] if route else None
    memory = prefs.get('memory_enabled', True) is not False
    devices = _paired_devices(owner, app_state)
    services = _services(owner)
    image = _image_model(owner)

    leaves = []
    outside = [model for model in models if model['where'] == 'internet']
    if outside:
        names = ', '.join(dict.fromkeys(model['label'] for model in outside))
        found = [*(['Erinnerungen'] if memory else []), 'Dokumente', *(['Mails'] if mailboxes and mail_read else [])]
        found = ', '.join(found[:-1]) + ' oder ' + found[-1] if len(found) > 1 else found[0]
        leaves.append(
            f'Was du im Chat schreibst, geht mit dem, was {name} dazu heraussucht (z. B. {found}), '
            f'an {names} im Internet.'
        )
    elif models:
        leaves.append('Deine Chats verlassen das Gerät nicht: das Modell läuft bei dir.')
    if mailboxes and mail_read:
        leaves.append(_mail_model_sentence(owner, prefs.get(MAIL_ON_DEVICE) is True))
    if web and search:
        leaves.append(_SEARCH_LEAVES[search])
    if web:
        leaves.append(f'Webseiten, die {name} für dich liest, lädt es direkt aus dem Internet.')
    if image and image['where'] == 'internet':
        leaves.append(f'Bildwünsche gehen an {image["label"]} im Internet.')
    for service in services:
        if service['granted']:
            leaves.append(
                f'Wenn {name} „{service["label"]}“ nutzt, gehen die Angaben dafür an '
                f'{service["host"] or "diesen Dienst"}. Geändert oder gesendet wird dort erst nach deinem Klick.'
            )
    if devices:
        leaves.append(
            f'Deine Daten und Schlüssel werden mit deinen verbundenen Geräten abgeglichen: {_listing(devices)}.'
        )
    if _drive_backup(owner):
        leaves.append('Sicherungen gehen verschlüsselt in dein Google Drive.')
    leaves.append(f'Deine gespeicherten Schlüssel und Passwörter gibt {name} nie an ein Modell weiter.')

    return {
        'name': name,
        'rights': [
            {
                'key': key,
                'label': label.format(name=name),
                'state': _state(prefs, key),
                'text': (MEMORY_TEXT if key == 'myai_memory_writes' else STATE_TEXT)[_state(prefs, key)],
            }
            for key, label in RIGHTS
        ],
        'memory': memory,
        'mail': {'read': mail_read, 'accounts': mailboxes},
        'calendars': calendars,
        'web': {'on': web, 'search': bool(web and search)},
        'models': [*({**model, 'use': 'Chat'} for model in models), *([image] if image else [])],
        'services': services,
        'devices': devices,
        'leaves': leaves,
    }


def access_sentence(name='MyAI'):
    return f'So ist {name} gerade eingestellt, direkt aus deinen Einstellungen:'


def access_spoken(report, name='MyAI'):
    """A few spoken sentences with the main points, built from the report (voice mode)."""
    by_state = {}
    for right in report['rights']:
        by_state.setdefault(right['state'], []).append(right['label'])
    parts = []
    if by_state.get('yes'):
        parts.append(f'Ändern darf ich: {_listing(by_state["yes"])}.')
    if by_state.get('read'):
        parts.append(f'Nur lesen: {_listing(by_state["read"])}.')
    if by_state.get('ask'):
        parts.append(f'Beim ersten Mal frage ich bei: {_listing(by_state["ask"])}.')
    boxes = len(report['mail']['accounts'])
    if not boxes:
        parts.append('Kein Postfach ist verbunden.')
    else:
        parts.append(
            f'{"Ein Postfach ist" if boxes == 1 else f"{boxes} Postfächer sind"} verbunden; '
            f'Mails lesen ist {"an" if report["mail"]["read"] else "aus"}, senden nur nach deinem Klick '
            '(Ausnahme: eine Abwesenheit, die du eingerichtet hast).'
        )
    parts.append(f'Das Web ist {"an" if report["web"]["on"] else "aus"}.')
    chat = [model for model in report['models'] if model.get('use') == 'Chat']
    if chat:
        parts.append(f'Das Chatmodell {chat[0]["where_text"]}.')
    if report.get('devices'):
        parts.append(f'Abgeglichen wird mit: {_listing(report["devices"])}.')
    return f'So ist {name} eingestellt. ' + ' '.join(parts) + ' Alles Weitere steht in der Karte.'


# Start page ------------------------------------------------------------------------


def readiness(owner):
    """Which start ideas can run now: a chat model, a mailbox it may read, the web."""
    from myai.assistant_context import web_enabled_for
    from myai.mail_accounts import mail_reading_allowed
    from myai.search_settings import search_available
    from myai.base.database import EmailAccount
    from myai import mail_accounts

    with mail_accounts.SessionLocal() as db:
        mailbox = (
            db.query(EmailAccount.id).filter_by(owner=owner, enabled=True).filter(EmailAccount.id.like('mail-%')).all()
        )
    mailbox = any(mail_accounts._ACCOUNT_ID.fullmatch(row.id) for row in mailbox)
    return {
        'provider': bool(_models(owner)),
        'mailbox': mailbox,
        'mail_read': mail_reading_allowed(owner),
        'web': web_enabled_for(owner),
        'search': search_available(owner),
    }


# Routes ----------------------------------------------------------------------------


def _owner(request):
    from myai.assistant import _owner as require_owner

    return require_owner(request)


@router.get('/start')
def start_readiness(request: Request):
    return readiness(_owner(request))


@router.get('/access')
async def access(request: Request):
    return await access_report(_owner(request), request.app.state)


@router.get('/activity')
def activity(
    request: Request,
    since: str = Query(..., max_length=40),
    until: str = Query(..., max_length=40),
):
    owner = _owner(request)
    start, end = _parse(since), _parse(until)
    if start is None or end is None or end <= start or end - start > timedelta(days=8):
        raise HTTPException(422, 'Ungültiger Zeitraum')
    return activity_report(owner, start, end, request.app.state)
