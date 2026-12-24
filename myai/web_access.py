"""Bounded public web tools for the existing MyAI agent."""

import asyncio
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import math
import re
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup

from myai.app.network import network_access
from myai.assistant_context import WEB_DISABLED, active_web_request, approved_model, web_enabled_for
from myai.services.search.content import _PinnedTransport
from myai.web_addresses import allowed_url, learn, learn_links
from myai.web_pages import PART, page_content, part_of, read_response, shown_links
from myai.web_query import RejectedCall, checked_query
from myai.web_sites import check_page, check_request_page, clean_path, refusal

MAX_RESULTS = 10
SEARCH_PAUSES = (1.5, 3)  # seconds before a search the service found too soon is sent again
NO_MORE_SEARCHES = 'In dieser Antwort nicht noch einmal suchen.'
MAX_PAGES_KEPT = 16
FOUND_CHARS = 4000  # after the words looked for: so much of the page is what was wanted
BRAVE_SEARCH_URL = 'https://api.search.brave.com/res/v1/web/search'
# Wikimedia (and others) refuse a name without a web address (403, Dez. 2026). Describe what MyAI is
# and give the address of its licence; no name, no mail address, nothing about the person.
USER_AGENT = (
    'MyAI/1.0 (personal assistant; reads single public pages on its user\'s request; '
    '+https://www.gnu.org/licenses/agpl-3.0.html)'
)
# OpenRouter has no search endpoint of its own (Dez. 2026): a small model calls its web search
# tool once and MyAI keeps only the cited sources. Exa: 0,7 US-Cent per search, up to 10 results.
OPENROUTER_CHAT_URL = 'https://openrouter.ai/api/v1/chat/completions'
OPENROUTER_SEARCH_MODEL = 'openai/gpt-5.4-nano'
TAVILY_SEARCH_URL = 'https://api.tavily.com/search'
_SERVICE_NAMES = {
    'openrouter': 'OpenRouter',
    'brave': 'Brave Search',
    'shared': 'MyAI-Suchdienst',
    'tavily': 'Tavily',
    'searxng': 'SearXNG',
}
_PERSONAL_LOOKUP = re.compile(
    r'\b(?:bei mir|ich|mich|mein\w*|dein\w*|unser\w*|my|our|your|privat\w*|intern\w*|'
    r'token|passwort|password|api[-_ ]?key|e?-?mail\w*|notiz\w*)\b',
    re.IGNORECASE,
)
_NEWS_LOOKUP = re.compile(
    r'(?:was (?:sind|gibt es) (?:heute )?(?:die )?(?:(?:aktuelle[n]?|neue[n]?|neueste[n]?) )?(?:nachrichten|schlagzeilen)'
    r'|was gibt es (?:heute|gerade|aktuell) neues'
    r"|(?:what are|show me) (?:the )?(?:latest |current |today['’]s )?(?:news|headlines))"
    r'(?: (?:zu|über|in|aus|on|about|from|for) [\w .+\-]+)?(?: (?:heute|today))?',
    re.IGNORECASE,
)
_WEATHER_LOOKUP = re.compile(
    r'(?:wie (?:ist|wird) (?:das )?wetter(?: (?:heute|morgen))? in '
    r"|(?:what is|what['’]s|how is) (?:the )?weather (?:like )?(?:(?:today|tomorrow) )?in )"
    r'[^\W\d_]+(?:[ .\-][^\W\d_]+){0,6}',
    re.IGNORECASE,
)
_VERSION_LOOKUP = re.compile(
    r'(?:was ist (?:die )?(?:aktuelle|neueste|neuste) version von '
    r"|(?:what is|what['’]s) (?:the )?(?:latest|current) version of )[\w .+\-]+",
    re.IGNORECASE,
)
_OPENING_HOURS_LOOKUP = re.compile(
    r'(?:(?:wie sind|wie lauten) die (?:heutigen )?öffnungszeiten (?:von|für) '
    r"|(?:what are|what['’]re) (?:the )?(?:opening|business) hours (?:of|for) )"
    r"[\w .+\-’']+"
    r"|wann (?:öffnet|schließt) [\w .+\-’']+ (?:heute|morgen)"
    r"|when does [\w .+\-’']+ (?:open|close) (?:today|tomorrow)",
    re.IGNORECASE,
)
_EXPLICIT_SEARCH = re.compile(
    r'(?:bitte |please )?(?:(?:suche|schau) (?:bitte )?(?:im web|im internet|online) nach|'
    r'recherchiere (?:im web|im internet|online) (?:zu|nach)|'
    r'(?:(?:can|could) you (?:please )?)?search (?:the web|online) for) '
    r'(?P<query>[\w .+\-’\']{3,})',
    re.IGNORECASE,
)
_EXPLICIT_SEARCH_QUESTION = re.compile(
    r"(?:kannst|könntest) du (?:bitte )?(?:im web|im internet|online) "
    r"nach (?P<query>[\w .+\-’']{3,}) suchen",
    re.IGNORECASE,
)
_PAGE_REQUEST = re.compile(
    r'(?:bitte |please )?(?:öffne|lies|lese|open|read|summarize|fasse) '
    r'(?:bitte |please )?(?:(?:die seite|diese seite|the page|this page) )?'
    r'(?P<url>https://[a-z0-9.-]+(?:/[a-z0-9._~/+\-]*)?)(?: zusammen)?',
    re.IGNORECASE,
)
_PRIVATE_PAGE = re.compile(
    r'(?:^|/)(?:login|signin|account|profile|private|internal|invite|token|reset|session|calendar|mail)(?:/|$)', re.I
)


def automatic_query(message, *, explicit_only=False):
    """Recognize a short, self-contained public question before calling a model."""
    text = message.strip().rstrip('.?!').strip()
    if not re.fullmatch(r"[\w .+'’\-]{8,160}", text) or re.search(r'\d{6}|\b[A-Za-z0-9_]{25,}\b', text):
        return None
    explicit = _EXPLICIT_SEARCH.fullmatch(text) or _EXPLICIT_SEARCH_QUESTION.fullmatch(text)
    if _PERSONAL_LOOKUP.search(explicit['query'] if explicit else text):
        return None
    if explicit:
        query = explicit['query'].rstrip('. ')
        return {'query': query} if re.search(r'\w', query) else None
    if explicit_only:
        return None
    if _NEWS_LOOKUP.fullmatch(text):
        return {'query': text, 'time_filter': 'day' if re.search(r'\b(?:heute|today)\b', text, re.I) else 'week'}
    if _WEATHER_LOOKUP.fullmatch(text) or _VERSION_LOOKUP.fullmatch(text) or _OPENING_HOURS_LOOKUP.fullmatch(text):
        return {'query': text}
    return None


def automatic_page(message):
    """Open a single plainly public HTTPS link at the user's explicit request."""
    text = message.strip().rstrip('.!').strip()
    match = _PAGE_REQUEST.fullmatch(text) if len(text) <= 320 else None
    if not match:
        return None
    url = match['url']
    parts = urlsplit(url)
    if '.' not in parts.netloc or _PRIVATE_PAGE.search(parts.path) or re.search(r'[A-Za-z0-9]{28,}|\d{8}', url):
        return None
    try:
        return {'url': _url(url)}
    except ValueError:
        return None


def _authority():
    request = active_web_request()
    if not approved_model.get() or request is None:
        raise PermissionError(WEB_DISABLED)
    return request


def _url(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        raise ValueError('Bitte eine öffentliche HTTPS-Adresse angeben.')
    value = value.strip()
    if '://' not in value:
        value = 'https://' + value
    parts = urlsplit(value)
    if (
        parts.scheme != 'https'
        or not parts.hostname
        or parts.port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or any(ord(c) < 33 for c in value)
    ):
        raise ValueError('Webseiten müssen öffentliche HTTPS-Adressen ohne Zugangsdaten sein.')
    host = parts.hostname.lower().rstrip('.')
    if host in {'localhost', 'metadata', 'metadata.google.internal'} or host.endswith(
        ('.localhost', '.local', '.internal', '.lan')
    ):
        raise ValueError('Lokale Netzwerkadressen sind keine öffentliche Webquelle.')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global or address.is_multicast or getattr(address, 'ipv4_mapped', None):
            raise ValueError('Private Netzwerkadressen sind keine öffentliche Webquelle.')
    # The path as checked against the site lists is the path fetched (web_sites.clean_path).
    return urlunsplit((parts.scheme, parts.netloc.lower(), clean_path(parts.path), parts.query, ''))


def encrypted(url):
    """A link without encryption is opened encrypted."""
    return 'https' + url[4:] if url.startswith('http:') else url


# A full address, a mail address (none to open) or a bare domain.
_ADDRESSES = re.compile(
    r'https?://[^\s<>"\]]+|[\w.+-]+@[\w.-]+|(?<![\w@.-])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,63}(?:/[^\s<>"\]]*)?'
)


def _user_urls(message):
    result = set()
    for value in _ADDRESSES.findall(message):
        if '@' in value and '://' not in value and '/' not in value:
            continue
        value = value.rstrip('.,;!?)')
        try:
            result.add(_url(encrypted(value)))
        except ValueError:
            pass
    return result


def _host(url):
    return (urlsplit(url).hostname or url).removeprefix('www.')


def source_id(url):
    return 'web-' + hashlib.sha256(url.encode()).hexdigest()[:16]


HEAD_SECONDS = 20  # so long a website may take in all until the head of its answer is there


class BraveSearchError(httpx.HTTPStatusError):
    def __init__(self, response):
        super().__init__('Brave Search HTTP error', request=response.request, response=response)
        self.code = None
        if response.status_code not in {400, 401, 403, 422, 429}:
            return
        if response.headers.get('content-encoding', 'identity').lower() not in ('', 'identity'):
            return
        try:
            body = (
                response.content[:4097]
                if response.is_stream_consumed
                else next(response.iter_raw(chunk_size=4097), b'')
            )
            if len(body) <= 4096:
                self.code = json.loads(body)['error']['code']
        except (KeyError, TypeError, ValueError, httpx.RequestError):
            pass


def _download(url, search_key=None, *, authorize=_authority, pages=check_request_page, reader=read_response):
    """Reuse the restored DNS-pinned transport, with a fresh authority per hop.

    A page read (no search key) passes the person's site lists on every hop, redirects included. ``reader`` makes
    the result of the last answer (``read_response``: the page's text, an error status raises); the check of own
    pages passes one that only reports the status.
    """
    current = _url(url)
    if search_key and not current.startswith(BRAVE_SEARCH_URL + '?'):
        raise PermissionError('Suchschlüssel darf nur den festen Brave-Suchanschluss erreichen.')

    def check(hop, addresses=()):
        if search_key:
            return
        try:
            pages(current, addresses)
        except PermissionError as exc:
            if not hop:
                raise
            raise PermissionError(f'Die Seite {_host(url)} leitete weiter. {exc}') from None

    for hop in range(4):
        authorize()
        check(hop)
        with network_access(current, public_only=True) as access:
            authorize()
            # Once more with the addresses the host resolved to: an IP address on „Nie besuchen“ counts too.
            check(hop, access.addresses)
            address = ipaddress.ip_address(sorted(access.addresses)[0])
            headers = {
                'User-Agent': USER_AGENT,
                'Accept': 'text/html,application/xhtml+xml,text/plain,application/json,application/pdf',
                'Accept-Encoding': 'identity' if search_key else 'gzip, deflate',
            }
            if search_key:
                headers.update({'X-Subscription-Token': search_key, 'Accept': 'application/json'})
            with httpx.Client(
                transport=_PinnedTransport(address),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(10),
                headers=headers,
            ) as client:
                with client.stream('GET', current, extensions={'head_seconds': HEAD_SECONDS}) as response:
                    if response.is_redirect:
                        if search_key:
                            raise PermissionError(
                                'Brave-Suchanfrage wurde umgeleitet; der Schlüssel wird nicht weitergereicht.'
                            )
                        location = response.headers.get('location')
                        if not location:
                            raise ValueError('Die Webseite lieferte eine Weiterleitung ohne Ziel.')
                        current = _url(encrypted(urljoin(current, location)))
                        continue
                    if search_key and response.is_error:
                        raise BraveSearchError(response)
                    return reader(response, current, authorize)
    raise ValueError('Die Webseite hat zu viele Weiterleitungen.')


def _service_request(method, url, headers, authorize, *, payload=None, public_only=True, timeout=10, addresses=None):
    """One request to the chosen search service only: pinned address, no proxy, no redirect."""
    authorize()
    with network_access(url, public_only=public_only) as access:
        authorize()
        if addresses is not None:
            addresses(url, access.addresses)
        address = ipaddress.ip_address(sorted(access.addresses)[0])
        headers = {'Accept': 'application/json', 'Accept-Encoding': 'identity', **headers}
        with httpx.Client(
            transport=_PinnedTransport(address),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout),
            headers=headers,
        ) as client:
            with client.stream(method, url, json=payload) as response:
                if response.is_redirect:
                    raise PermissionError('Der Suchdienst hat die Anfrage umgeleitet; sie wird nicht weitergereicht.')
                page = read_response(response, url, authorize)
                if page['partial'] or page['type'] != 'application/json':
                    raise ValueError('Der Suchdienst lieferte keine gültige Suchantwort.')
                return page


def _lookup_shared(service, payload, authorize=None):
    from myai.search_settings import read_shared_search

    endpoint, token = service

    def check():
        request = _authority()
        if read_shared_search(request['owner']) != service:
            raise PermissionError('Die Freigabe für den gemeinsamen Suchdienst wurde geändert.')

    try:
        return _service_request(
            'POST', _url(endpoint), {'Authorization': f'Bearer {token}'}, authorize or check, payload=payload
        )
    except PermissionError as exc:
        if 'umgeleitet' in str(exc):
            raise PermissionError('Die Adresse des gemeinsamen Suchdiensts wurde umgeleitet.') from None
        raise


_FRESHNESS_WORDS = {
    'day': 'vom letzten Tag',
    'week': 'der letzten Woche',
    'month': 'des letzten Monats',
    'year': 'des letzten Jahres',
}


def _openrouter_payload(query, language, freshness):
    when = f' Bevorzuge Ergebnisse {_FRESHNESS_WORDS[freshness]}.' if freshness else ''
    return {
        'model': OPENROUTER_SEARCH_MODEL,
        'messages': [
            {
                'role': 'system',
                'content': 'Du bist nur ein Suchhelfer. Rufe die Websuche genau einmal auf, mit der Suchanfrage '
                'des Nutzers wörtlich. Antworte danach nur mit dem Wort „fertig“.'
                + (' Suche nach englischen Quellen.' if language == 'en' else ' Suche bevorzugt deutsche Quellen.')
                + when,
            },
            {'role': 'user', 'content': query},
        ],
        'tools': [
            {
                'type': 'openrouter:web_search',
                'parameters': {'engine': 'exa', 'max_results': MAX_RESULTS, 'max_uses': 1, 'max_characters': 1200},
            }
        ],
        # Little thinking, a short answer: the search and its sources are what counts.
        'reasoning': {'effort': 'low', 'exclude': True},
        'max_tokens': 1000,
        'stream': False,
    }


def _lookup_openrouter(key, payload, authorize):
    return _service_request(
        'POST', OPENROUTER_CHAT_URL, {'Authorization': f'Bearer {key}'}, authorize, payload=payload, timeout=45
    )


def _lookup_tavily(key, payload, authorize):
    return _service_request('POST', TAVILY_SEARCH_URL, {'Authorization': f'Bearer {key}'}, authorize, payload=payload)


def searxng_addresses(url, addresses):
    """Für Entwickler: a SearXNG in the home network is allowed, nothing else private.

    Public and private (home network) addresses pass. This device only when the person typed
    127.0.0.1, ::1 or localhost themselves, never via a name that resolves there. Link-local
    (169.254.x.x, incl. the cloud metadata address), multicast and other special ranges never pass.
    """
    host = (urlsplit(url).hostname or '').lower().rstrip('.')
    try:
        typed_loopback = host == 'localhost' or ipaddress.ip_address(host).is_loopback
    except ValueError:
        typed_loopback = False
    for value in addresses:
        address = ipaddress.ip_address(value)
        # IPv4-mapped (::ffff:a.b.c.d) and 6to4 (2002::/16) carry an IPv4 address: the same rules apply to it.
        address = getattr(address, 'ipv4_mapped', None) or getattr(address, 'sixtofour', None) or address
        if address.is_loopback and typed_loopback:
            continue
        if (
            address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_unspecified
            or address.is_reserved
            or not (address.is_global or address.is_private)
        ):
            raise PermissionError('Diese SearXNG-Adresse zeigt auf ein gesperrtes Netzwerkziel.')


def _lookup_searxng(base_url, params, authorize):
    url = base_url.rstrip('/') + '/search?' + urlencode(params)
    return _service_request('GET', url, {}, authorize, public_only=False, addresses=searxng_addresses)


def _plain_text(value, most):
    return BeautifulSoup(str(value or '')[: 4 * most], 'html.parser').get_text(' ', strip=True)[:most]


def _clean_result(title, url, snippet):
    try:
        url = _url(url)
    except ValueError:
        return None
    return {
        'title': _plain_text(title, 300),
        'url': url,
        'snippet': _plain_text(snippet, 1200),
    }


def _parse_openrouter(page):
    """Only the cited sources; the helper model's own text is never used."""
    data = json.loads(page['text'])
    choices = data.get('choices') if isinstance(data, dict) else None
    message = (
        choices[0].get('message') if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    )
    annotations = message.get('annotations') if isinstance(message, dict) else None
    if not isinstance(annotations, list):
        if isinstance(message, dict):
            return []
        raise ValueError('OpenRouter lieferte keine gültige Suchantwort.')
    results, seen = [], set()
    for item in annotations:
        if not isinstance(item, dict) or item.get('type') != 'url_citation':
            continue
        cite = item.get('url_citation') if isinstance(item.get('url_citation'), dict) else item
        result = _clean_result(cite.get('title') or cite.get('url'), cite.get('url'), cite.get('content'))
        if result and result['url'] not in seen:
            seen.add(result['url'])
            results.append(result)
        if len(results) == MAX_RESULTS:
            break
    return results


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _openrouter_usage(page):
    """What OpenRouter says this search cost, with the few tokens around it."""
    try:
        data = json.loads(page['text'])
    except (TypeError, ValueError):
        return None
    usage = data.get('usage') if isinstance(data, dict) else None
    return usage if isinstance(usage, dict) else None


def _count_search(owner, usage):
    """A paid search counts like an answer (usage_costs), with the cost OpenRouter states."""
    from myai.usage_costs import OPENROUTER, note, payer

    paying = payer.set(owner)
    try:
        note(OPENROUTER, OPENROUTER_SEARCH_MODEL, usage, priced=False)
    except Exception:  # noqa: BLE001 - counting never breaks a search
        import logging

        logging.getLogger(__name__).warning('Kosten einer Websuche konnten nicht gezählt werden.', exc_info=True)
    finally:
        payer.reset(paying)


def _parse_rows(page, key, snippet_field):
    data = json.loads(page['text'])
    rows = data.get(key) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError('Der Suchdienst lieferte keine gültige Trefferliste.')
    results = []
    for row in rows:
        if isinstance(row, dict) and (
            result := _clean_result(row.get('title'), row.get('url'), row.get(snippet_field))
        ):
            results.append(result)
        if len(results) == MAX_RESULTS:
            break
    return results


def _parse_search(page, *, shared=False):
    data = json.loads(page['text'])
    if not isinstance(data, dict) or not isinstance(data.get('web', {}), dict):
        raise ValueError('Der Suchdienst lieferte keine gültige Suchantwort.')
    rows = data.get('results') if shared else (data.get('web') or {}).get('results', [])
    if not isinstance(rows, list):
        raise ValueError('Der Suchdienst lieferte keine gültige Trefferliste.')
    results = []
    for result in rows:
        if not isinstance(result, dict):
            continue
        try:
            url = _url(result.get('url'))
        except ValueError:
            continue
        if shared:
            snippet = str(result.get('snippet') or '')
        else:
            extras = result.get('extra_snippets')
            snippet = ' '.join(
                [str(result.get('description') or ''), *map(str, extras if isinstance(extras, list) else [])]
            )
        results.append(
            {
                'title': _plain_text(result.get('title'), 300),
                'url': url,
                'snippet': _plain_text(snippet, 1200),
            }
        )
        if len(results) == MAX_RESULTS:
            break
    return results


def _arguments(content):
    try:
        value = json.loads(content)
    except (ValueError, TypeError):
        value = None
    return value if isinstance(value, dict) else {}


def _search_limit(response, *, shared):
    if not shared:
        return {
            'error': 'Brave meldet ein Suchlimit. Bitte Kontingent prüfen oder später erneut versuchen.',
            'error_en': 'Brave reported a search limit. Check your quota or try again later.',
            'exit_code': 1,
        }
    kind = response.headers.get('x-myai-search-limit')
    if kind == 'provider':
        return {
            'error': 'Brave begrenzt die Anfragen des gemeinsamen Suchdiensts. Bitte später erneut versuchen.',
            'error_en': 'Brave has rate-limited the shared search service. Try again later.',
            'exit_code': 1,
        }
    error = 'Das Kontingent des gemeinsamen Suchdiensts ist erreicht.'
    error_en = 'The shared search service has reached its quota.'
    if kind == 'daily':
        error += ' Es wird um 00:00 UTC zurückgesetzt.'
        error_en += ' It resets at 00:00 UTC.'
    return {'error': error, 'error_en': error_en, 'exit_code': 1}


def _brave_error(exc):
    status = exc.response.status_code
    code = getattr(exc, 'code', None)
    if status == 401 or code in ('SUBSCRIPTION_TOKEN_INVALID', 'SUBSCRIPTION_TOKEN_MISSING'):
        return 'Brave hat den Suchschlüssel abgelehnt. Bitte prüfe den Schlüssel unter Websuche.'
    if status in (402, 403) or code == 'SUBSCRIPTION_TOKEN_FORBIDDEN':
        return 'Brave erlaubt mit diesem Zugang keine Websuche. Bitte prüfe, ob der Schlüssel zum aktiven Search-Tarif gehört.'
    if status == 429:
        return _search_limit(exc.response, shared=False)['error']
    if status in (400, 422):
        return 'Brave hat die Suchanfrage zurückgewiesen.'
    return 'Brave konnte die Suche derzeit nicht beantworten.'


async def test_brave_connection(owner, key):
    """One explicit probe with a public, fixed query and the same search transport."""

    def authorize():
        if not web_enabled_for(owner):
            raise PermissionError(WEB_DISABLED)

    url = BRAVE_SEARCH_URL + '?' + urlencode({'q': 'Brave Search', 'count': 1})
    try:
        page = await asyncio.to_thread(_download, url, key, authorize=authorize)
        authorize()
        _parse_search(page)
    except httpx.HTTPStatusError as exc:
        return {'ok': False, 'message': _brave_error(exc), 'provider_status': exc.response.status_code}
    except PermissionError as exc:
        return {'ok': False, 'message': str(exc)}
    except (httpx.HTTPError, OSError):
        return {'ok': False, 'message': 'MyAI konnte Brave nicht erreichen. Bitte prüfe die Verbindung.'}
    except ValueError:
        return {'ok': False, 'message': 'Brave hat keine gültige Suchantwort geliefert.'}
    return {'ok': True, 'message': 'Verbindung bestätigt. Brave hat den Schlüssel angenommen.'}


def _service_error(kind, status):
    """Plain words and the next step when the chosen search service refuses."""
    name = _SERVICE_NAMES[kind]
    if kind == 'openrouter':
        if status in (401, 403):
            return 'OpenRouter hat den Schlüssel abgelehnt. Bitte prüfe ihn unter „Modelle“.'
        if status == 402:
            return 'Bei OpenRouter ist kein Guthaben mehr für die Suche. Lade dort Guthaben auf oder wähle einen anderen Suchdienst.'
    if kind == 'tavily':
        if status == 401:
            return 'Tavily hat den Schlüssel abgelehnt. Bitte prüfe ihn unter „Websuche“.'
        if status in (432, 433):
            return 'Das Tavily-Kontingent ist aufgebraucht. Es wird zum Monatsanfang erneuert.'
    if status == 429:
        return f'{name} meldet gerade zu viele Suchen. Bitte später erneut versuchen.'
    if status in (401, 403):
        return f'{name} hat die Suche abgelehnt. Bitte prüfe die Einstellung unter „Websuche“.'
    return f'{name} konnte die Suche derzeit nicht beantworten.'


async def test_tavily_connection(owner, key):
    """One explicit probe with a public, fixed query; Tavily counts it as one search."""

    def authorize():
        if not web_enabled_for(owner):
            raise PermissionError(WEB_DISABLED)

    try:
        page = await asyncio.to_thread(
            _lookup_tavily, key, {'query': 'Tavily', 'max_results': 1, 'search_depth': 'basic'}, authorize
        )
        authorize()
        _parse_rows(page, 'results', 'content')
    except httpx.HTTPStatusError as exc:
        return {'ok': False, 'message': _service_error('tavily', exc.response.status_code)}
    except PermissionError as exc:
        return {'ok': False, 'message': str(exc)}
    except (httpx.HTTPError, OSError):
        return {'ok': False, 'message': 'MyAI konnte Tavily nicht erreichen. Bitte prüfe die Verbindung.'}
    except ValueError:
        return {'ok': False, 'message': 'Tavily hat keine gültige Suchantwort geliefert.'}
    return {'ok': True, 'message': 'Verbindung bestätigt. Tavily hat den Schlüssel angenommen.'}


def _search_route(owner):
    from myai.search_settings import search_route

    return search_route(owner)


def _search_target(content, request, route):
    args = _arguments(content)
    query = checked_query(args.get('query') if args else content.strip().split('\n')[0], request)
    language = 'en' if request.get('language') == 'en' else 'de'
    params = {'q': query, 'count': MAX_RESULTS, 'search_lang': language, 'extra_snippets': 'true'}
    freshness = args.get('time_filter')
    if freshness:
        if not isinstance(freshness, str) or freshness not in {'day', 'week', 'month', 'year'}:
            raise RejectedCall('Als Zeitraum gehen nur day, week, month und year.')
        params['freshness'] = {'day': 'pd', 'week': 'pw', 'month': 'pm', 'year': 'py'}[freshness]
    kind, credential = route
    if kind == 'shared':
        endpoint, credential = credential
    elif kind == 'brave':
        endpoint = 'brave'
    else:
        endpoint = kind
    connection = (endpoint, hashlib.sha256(credential.encode()).digest())
    # The Brave address doubles as the normalised query for every service.
    return (connection, BRAVE_SEARCH_URL + '?' + urlencode(params)), params, freshness


def cached_search_key(content):
    """Find a cache entry only under the currently authorized search connection."""
    request = _authority()
    cache = request.get('search_cache')
    if not cache:
        return None
    route = _search_route(request['owner'])
    if not route:
        return None
    cache_key, _, _ = _search_target(content, request, route)
    return cache_key if cache.get(cache_key) else None  # Only a found result counts as already read.


def _lookup(route, url, params, freshness, check_access):
    """Send the query to the one chosen service; returns parsed sources."""
    kind, credential = route
    query, language = params['q'], params['search_lang']
    if kind == 'brave':
        return _parse_search(_download(url, credential)), None
    if kind == 'shared':
        payload = {'query': query, 'language': language}
        if freshness:
            payload['freshness'] = freshness
        return _parse_search(_lookup_shared(credential, payload), shared=True), None
    if kind == 'openrouter':
        page = _lookup_openrouter(credential, _openrouter_payload(query, language, freshness), check_access)
        return _parse_openrouter(page), _openrouter_usage(page)
    if kind == 'tavily':
        payload = {'query': query, 'max_results': MAX_RESULTS, 'search_depth': 'basic'}
        if freshness:
            payload['time_range'] = freshness
        return _parse_rows(_lookup_tavily(credential, payload, check_access), 'results', 'content'), None
    searx = {'q': query, 'format': 'json', 'language': language}
    if freshness:
        # SearXNG documents day, month and year.
        searx['time_range'] = 'month' if freshness == 'week' else freshness
    return _parse_rows(_lookup_searxng(credential, searx, check_access), 'results', 'content'), None


async def execute_search(content, ctx, *, include_cache_key=False):
    route = None
    try:
        request = _authority()
        from myai.search_settings import BRAVE_KEY_REQUIRED, search_setup_message

        route = _search_route(request['owner'])
        if not route:
            return {'error': search_setup_message(request['owner']), 'code': BRAVE_KEY_REQUIRED, 'exit_code': 1}
        kind = route[0]
        cache_key, params, freshness = _search_target(content, request, route)
        connection, url = cache_key
        provider = {'shared': 'myai-shared'}.get(kind, kind)
        cache = request.setdefault('search_cache', {})
        sources = cache.get(cache_key)
        if sources is None:
            limits = request.setdefault('search_limits', {})
            if connection in limits:
                return limits[connection]

            def check_access():
                _authority()
                if _search_route(request['owner']) != route:
                    raise PermissionError('Die Sucheinstellung wurde gerade geändert. Bitte erneut fragen.')

            for wait in (*SEARCH_PAUSES, None):
                try:
                    sources, usage = await asyncio.to_thread(_lookup, route, url, params, freshness, check_access)
                    if usage:
                        await asyncio.to_thread(_count_search, request['owner'], usage)
                    break
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code != 429:
                        raise
                    check_access()
                    if wait is not None and kind != 'shared':
                        await asyncio.sleep(wait)  # Many allow only one search a second.
                        check_access()
                        continue
                    if kind in ('brave', 'shared'):
                        limited = _search_limit(exc.response, shared=kind == 'shared')
                    else:
                        limited = {'error': _service_error(kind, 429), 'exit_code': 1}
                    limits[connection] = {**limited, 'error': f'{limited["error"]} {NO_MORE_SEARCHES}'}
                    return limits[connection]
            check_access()
            if kind in ('brave', 'tavily'):
                from myai.search_settings import note_key_works

                await asyncio.to_thread(note_key_works, request['owner'], *route)
            # Empty answers count too: the same query in this turn does not pay twice.
            if len(cache) < 60:
                cache[cache_key] = sources
        found = bool(sources)
        # The person's site lists (and an automation's own sites): refused hits never reach the model.
        sources = [
            source for source in sources or () if not refusal(source['url'], request['owner'], request.get('sites'))
        ]
        if found and not sources:
            return {
                'error': 'Alle Treffer stammen von Seiten, die MyAI nach deinen Einstellungen unter '
                '„Websuche“ nicht besucht. Keine aktuellen Fakten erfinden.',
                'exit_code': 1,
            }
        if not sources:
            return {
                'error': 'Die Websuche lieferte keine lesbaren Treffer oder wurde vom Suchanbieter begrenzt. Keine aktuellen Fakten erfinden.',
                'exit_code': 1,
            }
        learn(request, (source['url'] for source in sources))
        output = (
            f'Suchtreffer über {_SERVICE_NAMES[kind]}. Ausschnitte sind noch keine geprüften Seiteninhalte. '
            'Mit source_id kann web_fetch einen Treffer öffnen.\n'
        )
        output += '\n\n'.join(
            f"[{i}] {source['title']}\nsource_id: {source_id(source['url'])}\n{source['url']}\n{source['snippet']}"
            for i, source in enumerate(sources, 1)
        )
        output += '\n\n<!-- SOURCES:' + json.dumps(sources, ensure_ascii=False) + ' -->'
        result = {'output': output, 'sources': sources, 'provider': provider, 'exit_code': 0}
        if include_cache_key and cache_key in cache:
            result['_myai_search_key'] = cache_key
        return result
    except RejectedCall as error:
        return {'error': str(error), 'exit_code': 1, 'rejected': True}
    except (PermissionError, ValueError) as exc:
        return {'error': str(exc), 'exit_code': 1}
    except httpx.HTTPStatusError as exc:
        kind = route[0]
        if kind == 'shared':
            if exc.response.status_code in (401, 403):
                return {
                    'error': 'Der gemeinsame Suchdienst hat den Zugang abgelehnt. Prüfe den Installationsschlüssel unter Websuche.',
                    'error_en': 'The shared search service denied access. Check the installation key in Web Search.',
                    'exit_code': 1,
                }
            return {'error': 'Der gemeinsame Suchdienst konnte die Anfrage nicht annehmen.', 'exit_code': 1}
        if kind == 'brave':
            return {'error': _brave_error(exc), 'exit_code': 1}
        return {'error': _service_error(kind, exc.response.status_code), 'exit_code': 1}
    except (httpx.HTTPError, OSError):
        return {
            'error': 'Die Websuche ist derzeit nicht erreichbar. Kein bestätigtes aktuelles Ergebnis.',
            'exit_code': 1,
        }


def _page_request(content):
    """``(url, offset, find)`` of a web_fetch call, its address allowed for this chat."""
    request = _authority()
    args = _arguments(content) or {'url': content.strip().split('\n')[0]}
    source, url, find = args.get('source_id') or None, args.get('url') or None, args.get('find') or ''
    offset = args.get('offset') or 0
    if isinstance(offset, str) and offset.isdecimal() and len(offset) < 10:
        offset = int(offset)
    if not isinstance(source or url, str) or type(offset) is not int or offset < 0 or not isinstance(find, str):
        raise RejectedCall('Bitte eine source_id oder eine Seitenadresse angeben, dazu wenn nötig offset und find.')
    find = ' '.join(find.split())[:200]
    if source is None:
        try:
            url = _url(encrypted(url))
        except ValueError as error:
            raise RejectedCall(str(error)) from None
    return allowed_url(request, url=url, source=source), offset, find


def page_read_key(content):
    """What one web_fetch call reads: two calls with the same key give the same text."""
    return _page_request(content)


def page_place(content):
    """``(address, start, end)`` of the part a web_fetch call shows of a page loaded in this answer, else None."""
    url, offset, find = _page_request(content)
    request = _authority()
    page = request.get('pages', {}).get(url)
    if page is None:
        return None
    start, end, _ = part_of(page['text'], offset, find, request.get('page_part', PART))
    return (url, start, end) if start < end else None


def stands_above(content, places):
    """Whether what a web_fetch call would show lies in the ``places`` the model already has before it."""
    place = page_place(content)
    if place is None:
        return False
    url, start, end = place
    _, _, find = _page_request(content)
    if find:
        if shown_links(_authority()['pages'][url]['links'], find):
            return False  # It also asks for these links.
        end = min(end, start + FOUND_CHARS)
    for _, known_start, known_end in sorted(known for known in places if known[0] == url):
        if known_start <= start < known_end:
            start = known_end
    return start >= end


def page_digest(owner, url, sites=()):
    """A fingerprint of one page's readable text, read without a model (automations, "Nur Neues").

    The page is read like web_fetch reads it, while the person allows web access, under the same
    site lists and the automation's own sites.
    """

    def allowed():
        from myai.persona_rights import allows

        if not web_enabled_for(owner) or not allows('web'):
            raise PermissionError(WEB_DISABLED)

    page = _download(
        url, authorize=allowed, pages=lambda current, addresses=(): check_page(current, owner, sites, addresses)
    )
    text = page_content(page)[1]
    if not text.strip():
        raise ValueError('Die Webseite enthält keinen lesbaren Text.')
    return hashlib.sha256(' '.join(text.split()).encode()).hexdigest()


def _read_page(url):
    """One page ready to show: its title, readable text and links. Runs beside the chat, not in it."""
    page = _download(url)
    title, text, links, complete = page_content(page)
    if not text.strip():
        raise ValueError(
            'Die Webseite enthält keinen lesbaren Text; möglicherweise ist Anmeldung oder JavaScript nötig.'
        )
    partial = page['partial'] or not complete
    return {'url': page['url'], 'title': title, 'text': text, 'partial': partial, 'links': links}


def _read_video(url, video):
    from myai.youtube import transcript

    # B1: a YouTube link gives its transcript, under the same web permission.
    text, language = transcript(video, _authority)
    text = f"Transkript des YouTube-Videos {video}{f' ({language})' if language else ''}\n\n{text}"
    return {'url': url, 'title': f'YouTube-Video {video}', 'text': text, 'partial': False, 'links': []}


PAGE_SECONDS = 30


def page_of_answer(url, owner=None):
    """The page of ``url`` this answer has read (as asked for or as reached), ``{'text', 'abgerufen', 'url'}``, else None.

    The project chat checks a quote against it (``myai.quote_check``); nothing is fetched here. With ``owner`` only the
    answer of that person counts."""
    request = active_web_request(owner)
    try:
        wanted = _url(url)
    except ValueError:
        return None
    for key, page in ((request or {}).get('pages') or {}).items():
        if wanted in (key, page.get('url')) and page.get('abgerufen'):
            return {'text': page['text'], 'abgerufen': page['abgerufen'], 'url': page.get('url') or key}
    return None


async def execute_fetch(content, ctx):
    try:
        url, offset, find = _page_request(content)
        check_request_page(url)
        from myai.youtube import video_id

        request = _authority()
        pages = request.setdefault('pages', {})
        page = pages.get(url)
        if page is None:
            video = video_id(url)
            # A thread cannot be stopped, but the answer need not wait for a page that hangs.
            page = await asyncio.wait_for(
                asyncio.to_thread(_read_video, url, video) if video else asyncio.to_thread(_read_page, url),
                PAGE_SECONDS,
            )
            _authority()
            page['abgerufen'] = datetime.now(
                timezone.utc
            ).isoformat()  # kept with the page: a source says when it was read
            while len(pages) >= MAX_PAGES_KEPT:
                del pages[next(iter(pages))]
            pages[url] = page
            learn(request, [page['url']])
            learn_links(request, (link for _, link in page['links']))
        from myai.automation_sources import page_read

        page_read(url, page['url'])
        text, total = page['text'], len(page['text'])
        start, end, note = part_of(text, offset, find, request.get('page_part', PART))
        lines = [page['title'], f"Quelle: {page['url']}", f"Abruf: {page['abgerufen']}"]
        if start or end < total:
            lines.append(
                f'Zeichen {start} bis {end} von {total}.' + (f' Weiter mit offset={end}.' if end < total else '')
            )
        if page['partial']:
            lines.append('[Gekürzter Seiteninhalt: Die Seite ist länger, als MyAI sie liest.]')
        if note:
            lines.append(note)
        output = '\n'.join(lines) + '\n\n' + text[start:end]
        links = shown_links(page['links'], find) if find or not start else []
        if links:
            output += '\n\nLinks auf dieser Seite' + (f' zu „{find}“' if find else '') + ':\n' + '\n'.join(links)
        source = {'title': page['title'], 'url': page['url']}
        output += '\n\n<!-- SOURCES:' + json.dumps([source], ensure_ascii=False) + ' -->'
        return {'output': output, 'sources': [source], 'exit_code': 0}
    except RejectedCall as error:
        return {'error': str(error), 'exit_code': 1, 'rejected': True}
    except (PermissionError, ValueError) as exc:
        return {'error': str(exc), 'exit_code': 1}
    except (httpx.HTTPError, OSError) as exc:
        retryable = isinstance(exc, (httpx.TimeoutException, httpx.ReadError))
        if isinstance(exc, httpx.HTTPStatusError):
            retryable = (
                exc.response.status_code in {408, 500, 502, 503, 504} and 'Retry-After' not in exc.response.headers
            )
        missing = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (404, 410)
        return {
            'error': 'Diese Seite gibt es nicht.'
            if missing
            else 'Die Webseite konnte nicht gelesen werden. Inhalt und Aktualität sind nicht bestätigt.',
            'exit_code': 1,
            **({'retryable': True} if retryable else {}),
        }
