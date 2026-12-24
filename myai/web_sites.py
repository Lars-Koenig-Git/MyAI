"""Seiten, die MyAI nie besucht, und die erlaubten Seiten (Einstellungen → Websuche).

Two lists of the person's own: „Nie besuchen“ and, only while „Nur bestimmte Seiten besuchen“ is on,
„Erlaubte Seiten“. An entry is a site („heise.de“) or a whole address („heise.de/thema“); subdomains
and pages below count too. Spelling is normalised (case, www., IDN to Punycode, port, scheme, a final
dot), so no placeholder syntax is needed.

``check_page`` is the one check: web_access and youtube call it on every hop of every page MyAI reads
(the first address, each redirect, each request of the YouTube transcript), and the web search drops
hits it refuses before the model sees them. An automation with „Nur auf bestimmten Seiten“ narrows the
run further through its own list (``sites`` in the run's web authority); „Nie besuchen“ always wins.
Requests to the chosen search service itself are not page visits.

Only the signed-in person changes the lists, here in the settings; requests with the internal tool
header or an API token are refused, and no model tool writes them. The lists go into backups (archive
version 11) and, from protocol 36 on, the device sync (myai.app.device_preference_records: changed on both devices,
both take the stricter join).
"""

import ipaddress
import re
from urllib.parse import unquote, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request

from myai.base.middleware import INTERNAL_TOOL_HEADER

NEVER = 'myai_web_never'
ONLY = 'myai_web_only'
ALLOWED = 'myai_web_allowed'
KEYS = (NEVER, ONLY, ALLOWED)
MAX_ENTRIES = 200
MAX_ENTRY = 300
# Labels may hold an underscore (some real hosts do); a top-level label is never all digits, so numeric
# short forms of an IP address (16909060, 0x1020304, 1.2.772, 01.02.03.04) are no host here.
_HOST = re.compile(r'(?=.{1,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})')
MAX_ADDRESS = 4096
_PLACE = 'Einstellungen → Websuche'

router = APIRouter()


def clean_path(path):
    """A path as the server sees it: repeated slashes joined, „.“ and „..“ resolved (checked = fetched)."""
    raw = re.sub(r'/{2,}', '/', path or '/')
    kept = []
    for segment in raw.split('/'):
        plain = unquote(segment)
        if plain in ('', '.'):
            continue
        if plain == '..':
            if kept:
                kept.pop()
            continue
        kept.append(segment)
    last = unquote(raw.rsplit('/', 1)[-1])
    trailing = kept and (raw.endswith('/') or last in ('.', '..'))
    return '/' + '/'.join(kept) + ('/' if trailing else '')


def _host_and_path(value, limit=MAX_ADDRESS):
    """(host, path) of a site or address, normalised; raises ValueError."""
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('too long')
    value = value.strip()
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(value)
    if not re.match(r'[a-z][a-z0-9+.-]*://', value, re.I):
        value = 'https://' + value
    try:
        parts = urlsplit(value)
        host = (parts.hostname or '').rstrip('.')
        parts.port  # noqa: B018 - raises ValueError on a broken port
    except ValueError:
        raise ValueError(value) from None
    if parts.scheme.lower() not in ('http', 'https') or parts.username is not None or parts.password is not None:
        raise ValueError(value)
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        try:
            host = host.encode('idna').decode('ascii').lower()
        except UnicodeError:
            raise ValueError(value) from None
        if host.startswith('www.'):
            host = host[4:]
        if not _HOST.fullmatch(host):
            raise ValueError(value)
    # Decoded, without „;parameters“ in a segment, dot segments resolved: „/x/../geheim“ is „/geheim“.
    path = clean_path(re.sub(r';[^/]*', '', unquote(parts.path)))
    return host, path.casefold().rstrip('/')


def entry(value):
    """One list entry as stored: „heise.de“ or „heise.de/thema“; raises ValueError for anything else."""
    host, path = _host_and_path(value, MAX_ENTRY)
    return host + path


def covers(item, url):
    """Whether the list entry covers this address (the site itself, a subdomain or a page below)."""
    try:
        host, path = _host_and_path(url)
        site, _, below = entry(item).partition('/')
    except ValueError:
        return False
    if host != site and not host.endswith('.' + site):
        return False
    below = '/' + below if below else ''
    return not below or path == below or path.startswith(below + '/')


def _clean(values):
    if not isinstance(values, list) or len(values) > MAX_ENTRIES:
        raise ValueError('list')
    return list(dict.fromkeys(entry(value) for value in values))


def read(owner):
    """The person's lists; a broken stored value counts as „nothing allowed“ (fail closed)."""
    from myai.assistant import _owner_preferences

    prefs = _owner_preferences(owner)
    try:
        never = _clean(prefs.get(NEVER, []))
        allowed = _clean(prefs.get(ALLOWED, []))
    except ValueError:
        raise PermissionError(f'Die Seitenlisten unter {_PLACE} sind nicht lesbar. MyAI ruft deshalb keine Seite ab.')
    only = prefs.get(ONLY, False)
    if not isinstance(only, bool):
        raise PermissionError(f'Die Seitenlisten unter {_PLACE} sind nicht lesbar. MyAI ruft deshalb keine Seite ab.')
    return {'never': never, 'only': only, 'allowed': allowed}


def valid_stored(prefs):
    """For restoring a backup: the stored values are exactly what the settings write (normalised entries)."""
    try:
        if any(_clean(prefs.get(key, [])) != prefs.get(key, []) for key in (NEVER, ALLOWED)):
            return False
    except ValueError:
        return False
    return isinstance(prefs.get(ONLY, False), bool)


def _at(url, address):
    """The address with the host replaced by one IP address it resolved to."""
    ip = ipaddress.ip_address(address)
    parts = urlsplit(url)
    return urlunsplit(('https', f'[{ip}]' if ip.version == 6 else str(ip), parts.path, '', ''))


def refusal(url, owner, sites=(), addresses=()):
    """Why MyAI does not open this address, in plain words, or None.

    ``addresses``: the IP addresses the host resolved to; an IP address on „Nie besuchen“ counts for them too.
    """
    if not owner:
        return 'Webzugriff ist für diese Anfrage nicht freigegeben.'
    lists = read(owner)
    try:
        name = _host_and_path(url)[0]
    except ValueError:
        # Fail closed: what cannot be matched against the lists is not opened.
        return 'MyAI öffnet diese Adresse nicht: Sie lässt sich keiner Webseite eindeutig zuordnen.'
    targets = [url, *(_at(url, address) for address in addresses or ())]
    if any(covers(item, target) for item in lists['never'] for target in targets):
        return f'MyAI öffnet {name} nicht: Die Seite steht in deiner Liste „Nie besuchen“ ({_PLACE}).'
    if lists['only'] and not any(covers(item, url) for item in lists['allowed']):
        return (
            f'MyAI öffnet {name} nicht: Unter {_PLACE} ist „Nur bestimmte Seiten besuchen“ eingeschaltet, '
            'und die Seite steht nicht bei den erlaubten Seiten.'
        )
    if sites and not any(covers(item, url) for item in sites):
        return f'MyAI öffnet {name} nicht: Diese Automation sieht nur auf ihren gewählten Seiten nach.'
    return None


def check_page(url, owner, sites=(), addresses=()):
    """The one check before MyAI reads a page; raises PermissionError with the reason.

    Called once before connecting and once with the resolved ``addresses``.
    """
    reason = refusal(url, owner, sites, addresses)
    if reason:
        raise PermissionError(reason)


def check_request_page(url, addresses=()):
    """check_page for the page reads of the current chat or automation run."""
    from myai.assistant_context import active_web_request

    request = active_web_request()
    if request is None:
        from myai.assistant_context import WEB_DISABLED

        raise PermissionError(WEB_DISABLED)
    check_page(url, request.get('owner'), request.get('sites') or (), addresses)


def run_sites(values):
    """An automation's own sites as a run limit (only ever narrows); invalid entries are refused."""
    if not values:
        return ()
    if not isinstance(values, list) or len(values) > MAX_ENTRIES:
        raise ValueError('Ungültige Seitenliste.')
    return tuple(entry(value) for value in values)


# Settings ------------------------------------------------------------------------------------


def _person(request):
    """Only the signed-in person in the browser, never a tool or an API token."""
    from myai.assistant import _owner

    if request.headers.get(INTERNAL_TOOL_HEADER):
        raise HTTPException(403, 'Die Seitenlisten ändert nur die Person selbst in den Einstellungen.')
    return _owner(request)


@router.get('/api/myai/assistant/web-sites')
def get_web_sites(request: Request):
    try:
        return read(_person(request))
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None


@router.put('/api/myai/assistant/web-sites')
async def save_web_sites(request: Request):
    from myai.api.prefs_routes import _update_for_user

    owner = _person(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        body = None
    if not isinstance(body, dict) or set(body) != {'never', 'only', 'allowed'} or not isinstance(body['only'], bool):
        raise HTTPException(422, 'Ungültige Seitenlisten.')
    lists = {}
    for key in ('never', 'allowed'):
        values = body[key]
        if not isinstance(values, list) or len(values) > MAX_ENTRIES:
            raise HTTPException(422, f'Bitte höchstens {MAX_ENTRIES} Seiten je Liste.')
        cleaned = []
        for value in values:
            try:
                cleaned.append(entry(value))
            except ValueError:
                shown = value[:80] if isinstance(value, str) else ''
                raise HTTPException(422, f'„{shown}“ ist keine Webseite wie heise.de.') from None
        lists[key] = list(dict.fromkeys(cleaned))
    stored = {NEVER: lists['never'], ONLY: body['only'], ALLOWED: lists['allowed']}
    _update_for_user(owner, lambda prefs: prefs.update(stored), inherit_legacy=False)
    return {'never': lists['never'], 'only': body['only'], 'allowed': lists['allowed']}
