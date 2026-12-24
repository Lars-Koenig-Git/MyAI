"""The entries of a package's catalog „Datenquellen“ (``'sources'`` in the contract): pure data, checked strictly.

The page of the catalog is MyAI's own (``myai/web/js/myaiDataSources.js``); a package only names what it can use. An entry::

    {'id': 'messdienst', 'thema': 'Deine Ideen', 'name': 'Messdienst', 'liefert': 'Zahlen zu deinen Ideen',
     'woerter': 'zahlen messen vergleichen', 'kosten': 'Kostenlos', 'art': 'schluessel', 'dienst': 'messdienst',
     'erfaehrt': 'den Text deiner Idee', 'hilfe': {'text': 'So bekommst du den Schlüssel', 'url': 'https://…'}}

``art`` says how the data comes in, and each art has its own fields (no others are allowed):

* ``datei``: ``braucht`` (what the person needs), ``schritte`` (2 to 3 short steps), optional ``link`` ``{'text', 'url'}`` to the
  right official page; the data is a file the person uploads into a Vorhaben.
* ``offen``: data that needs neither a file nor an access: the tool fetches it with one click (an official statistics office). Same fields as ``datei``
  (``braucht``, 2 to 3 ``schritte``, optional ``link`` to the source); the page says „Ohne Anmeldung“.
* ``schluessel``: ``dienst`` (a service of ``myai.data_services``), ``erfaehrt`` (what the service learns), ``hilfe`` ``{'text',
  'url'}`` (where the person gets the access), optional ``preis`` (what it costs, in words, where the class ``kosten`` is not
  enough), ``preis_hilfe`` (a link to the page that says it, e.g. the free test credit) and ``schritte`` (2 to 3 short steps to
  the access). With ``nur_wenn_da`` the
  entry is shown only while MyAI has that service (the package needs no service for it); it is left out otherwise. The key is typed in the catalog and never goes to the package: the package only learns „verbunden“ or „fehlt“
  (``Values.zugang``). The fields to type come from the service itself (``myai.data_services``), not from the package.
* ``einstellung``: ``dienst`` (``suche`` or ``literatur``: an access that lives in the normal settings), ``erfaehrt``,
  ``text`` (one sentence where it is set up); the page leads there with „Dort einrichten“ or „Dort ändern“.

Every text is plain text (never markup); a link is a plain https address of a public host.
"""

import json
import re
import unicodedata
from urllib.parse import urlsplit

from . import data

MAX_ENTRIES = 24
COSTS = ('Kostenlos', 'Kostet Geld', 'Je nach Dienst')
ARTS = ('datei', 'offen', 'schluessel', 'einstellung')
SETTINGS = ('suche', 'literatur')  # the accesses the settings already hold (myaiConnections.js READERS)
_COMMON = {'id', 'thema', 'name', 'liefert', 'woerter', 'kosten', 'art'}
_FIELDS = {
    'datei': {'braucht', 'schritte', 'link'},
    'offen': {'braucht', 'schritte', 'link'},
    'schluessel': {'dienst', 'erfaehrt', 'hilfe', 'preis', 'preis_hilfe', 'schritte', 'nur_wenn_da'},
    'einstellung': {'dienst', 'erfaehrt', 'text'},
}
_REQUIRED = {'datei': {'braucht', 'schritte'}, 'offen': {'braucht', 'schritte'}, 'schluessel': {'dienst', 'erfaehrt', 'hilfe'},
             'einstellung': {'dienst', 'erfaehrt', 'text'}}  # fmt: skip
_REFUSED = frozenset({'Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})
_HOST = re.compile(r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+')


def _text(value, most, *, empty=False):
    if type(value) is not str or len(value) > most or (not value and not empty) or value != value.strip():
        raise ValueError('sources')
    if any(unicodedata.category(char) in _REFUSED for char in value) or '<' in value or '>' in value:
        raise ValueError('sources')
    return value


def _link(raw):
    if type(raw) is not dict or raw.keys() != {'text', 'url'}:
        raise ValueError('sources')
    url = _text(raw['url'], 200)
    parts = urlsplit(url)
    if (
        parts.scheme != 'https'
        or parts.username is not None
        or parts.password is not None
        or parts.port is not None
        or not _HOST.fullmatch(parts.hostname or '')
        or parts.hostname.rsplit('.', 1)[1].isdigit()  # an address such as 127.0.0.1 is no public host name
        or any(char.isspace() or ord(char) > 126 for char in url)
    ):
        raise ValueError('sources')
    return {'text': _text(raw['text'], 60), 'url': url}


def _steps(raw):
    if type(raw) not in (list, tuple) or not 2 <= len(raw) <= 3:
        raise ValueError('sources')
    return [_text(step, 200) for step in raw]


def _entry(raw, services):
    if type(raw) is not dict or 'art' not in raw or raw['art'] not in ARTS:
        raise ValueError('sources')
    art = raw['art']
    if not _COMMON | _REQUIRED[art] <= raw.keys() <= _COMMON | _FIELDS[art]:
        raise ValueError('sources')
    if type(raw['id']) is not str or not data.KEY_RE.fullmatch(raw['id']) or raw['kosten'] not in COSTS:
        raise ValueError('sources')
    entry = {
        'id': raw['id'],
        'thema': _text(raw['thema'], 40),
        'name': _text(raw['name'], 40),
        'liefert': _text(raw['liefert'], 160),
        'woerter': _text(raw['woerter'], 200, empty=True),
        'kosten': raw['kosten'],
        'art': art,
    }
    if art in ('datei', 'offen'):
        entry['braucht'] = _text(raw['braucht'], 120)
        entry['schritte'] = _steps(raw['schritte'])
        if 'link' in raw:
            entry['link'] = _link(raw['link'])
        return entry
    dienst = raw['dienst']
    optional = raw.get('nur_wenn_da', False)
    if art == 'schluessel' and (type(optional) is not bool or (dienst not in services and not optional)):
        raise ValueError('sources')
    if art == 'einstellung' and dienst not in SETTINGS:
        raise ValueError('sources')
    entry['dienst'] = dienst
    entry['erfaehrt'] = _text(raw['erfaehrt'], 160)
    if art == 'schluessel':
        entry['hilfe'] = _link(raw['hilfe'])
        if 'preis' in raw:
            entry['preis'] = _text(raw['preis'], 200)
        if 'preis_hilfe' in raw:
            entry['preis_hilfe'] = _link(raw['preis_hilfe'])
        if 'schritte' in raw:
            entry['schritte'] = _steps(raw['schritte'])
        if optional:
            entry['nur_wenn_da'] = True
    else:
        entry['text'] = _text(raw['text'], 160)
    return entry


def validate(raw):
    """The checked entries as a tuple of plain dicts (copied out by ``listing``); ``ValueError`` for anything that is not exactly this form."""
    from myai import data_services

    if type(raw) not in (list, tuple) or not 1 <= len(raw) <= MAX_ENTRIES:
        raise ValueError('sources')
    entries = [_entry(item, data_services.SERVICES) for item in raw]
    if len({entry['id'] for entry in entries}) != len(entries):
        raise ValueError('sources')
    # Each service of a key stands in the catalog once: its key is typed at one place only.
    keyed = [entry['dienst'] for entry in entries if entry['art'] == 'schluessel']
    if len(set(keyed)) != len(keyed):
        raise ValueError('sources')
    return tuple(entries)


def keyed(sources):
    """The data services a package's entries name for a key: what ``Values.zugang`` may be asked about."""
    return frozenset(entry['dienst'] for entry in sources if entry['art'] == 'schluessel')


def listing(sources):
    """The entries as plain JSON for the page (a copy); an entry for a service that MyAI does not have is left out."""
    from myai import data_services

    shown = [
        {key: value for key, value in entry.items() if key != 'nur_wenn_da'}
        for entry in sources
        if not entry.get('nur_wenn_da') or entry['dienst'] in data_services.SERVICES
    ]
    return json.loads(json.dumps(shown))
