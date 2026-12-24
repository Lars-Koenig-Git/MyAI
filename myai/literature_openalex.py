"""Fachliteratur über OpenAlex: one access for the chat tool and later steps.

The key lives in the owner-scoped, encrypted endpoint store (search_settings, service ``openalex``).
It goes only to api.openalex.org, in the Authorization header (help.openalex.org/api/authentication:
header and ``api_key=`` work alike), never in an address, a log, an answer or a model message. The one
exception is a full text (Literatur 4) from content.openalex.org, whose help page names only ``api_key=``:
there the key goes in the address as well, which never leaves ``_send``.
Requests with the same key go one after another with at least a second between them; a 429 that asks
for a short wait is waited out once. No redirect is followed. One call (waiting, sending, reading) ends
after DEADLINE seconds as „nicht erreichbar“; while it waits, an ended answer or web off stops it.
"""

import hashlib
import ipaddress
import json
import re
import threading
import time
import uuid
import zlib
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

from myai.app.network import network_access
from myai.services.search.content import _PinnedTransport

BASE_URL = 'https://api.openalex.org'
WORKS_URL = BASE_URL + '/works'
RATE_URL = BASE_URL + '/rate-limit'
KEYS_URL = BASE_URL + '/api-keys'
SIGNUP_URL = 'https://openalex.org/signup'
# Literatur 4: OpenAlex's own copy of a free full text as GROBID XML (help.openalex.org/access/fulltext).
CONTENT_URL = 'https://content.openalex.org/works/'
FULLTEXT_BYTES = 8 * 1024 * 1024  # one XML file, unpacked; GROBID files of long articles stay far below
FULLTEXT_USD = 0.01  # what OpenAlex counts for one downloaded file (help.openalex.org/access/pricing)
MAX_WORKS = 5  # as many cards as the web search shows
REVIEW_PAGE = 50  # works per search of the Literaturrecherche (Literatur 2)
REVIEW_BYTES = 6 * 1024 * 1024  # one such page: fifty works with abstract and all their places
ABSTRACT_CHARS = 1200  # per work, for the model
COLLECTION_PAGE = 50  # works per request when a collection takes works over (Literatur 3)
COLLECTION_ABSTRACT = 3000  # characters of an abstract kept in a collection
COLLECTION_AUTHORS = 30  # names kept with a work; a longer list is marked as cut
TIMEOUT = 10
MAX_BYTES = 1024 * 1024
MIN_GAP = 1.0  # seconds between two requests (help.openalex.org: searches one after another)
MAX_WAIT = 5  # longest Retry-After that is waited out once
DEADLINE = 20  # seconds for one call, waiting and reading included
STEP = 0.25  # waiting happens in small steps, each one asks whether the answer still runs
SORTS = {'relevance': None, 'newest': 'publication_date:desc', 'most_cited': 'cited_by_count:desc'}
_SELECT = (
    'id,doi,display_name,publication_year,authorships,primary_location,open_access,cited_by_count,type,'
    'abstract_inverted_index'
)
_REVIEW_SELECT = _SELECT + ',locations,is_retracted,language'
_COLLECTION_SELECT = _REVIEW_SELECT + ',biblio,best_oa_location'
# Describes the program and its licence; no name, no address, nothing about the person.
USER_AGENT = 'MyAI/1.0 (personal assistant; +https://www.gnu.org/licenses/agpl-3.0.html)'

MESSAGES = {
    'rejected': 'OpenAlex kennt diesen Schlüssel nicht. Bitte prüfe ihn unter „Websuche“ → „Fachliteratur“.',
    'not_activated': 'Der Schlüssel ist noch nicht freigeschaltet. Klick den Link in der E-Mail von OpenAlex, '
    'dann funktioniert er.',
    'limit': 'OpenAlex meldet gerade zu viele Anfragen. Bitte gleich noch einmal versuchen.',
    'daily': 'Das kostenlose Tagesguthaben des OpenAlex-Schlüssels ist aufgebraucht. '
    'Es wird um Mitternacht (UTC) erneuert.',
    'unreachable': 'OpenAlex ist gerade nicht erreichbar. Bitte später noch einmal versuchen.',
    'invalid': 'OpenAlex hat keine gültige Antwort geliefert.',
    'email': 'OpenAlex nimmt diese E-Mail-Adresse nicht an. Bitte prüfe sie.',
    'too_many_keys': 'Heute wurden aus diesem Netz schon zu viele Schlüssel angefordert. '
    'Leg den Schlüssel selbst auf openalex.org an.',
    'key_exists': 'Für diese Adresse gibt es schon einen angeforderten Schlüssel. Du kannst ihn auf '
    'openalex.org unter „API key“ widerrufen und hier neu anfordern, oder deinen eigenen Schlüssel von dort eintragen.',
    'pending': 'Für diese Adresse wartet schon ein Schlüssel. Klick den Link in der E-Mail von OpenAlex.',
    'none': 'OpenAlex hat diesen Volltext nicht.',
}


class OpenAlexError(Exception):
    """A refusal or failure in plain words; never carries the key or an address with it."""

    def __init__(self, kind):
        super().__init__(MESSAGES[kind])
        self.kind = kind


_sleep = time.sleep
# Per key (as a hash, never the key itself): its lock and the time of its last request. Another account's
# key never waits behind this one.
_registry = threading.Lock()
_keys = {}


def _slot(key):
    name = hashlib.sha256((key or '').encode()).hexdigest()
    with _registry:
        return _keys.setdefault(name, {'gate': threading.Lock(), 'last': 0.0})


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise OpenAlexError('unreachable')
    return left


def _pause(seconds, authorize, deadline):
    """Waits in small steps; the answer can stop it in between, the deadline ends it."""
    while seconds > 0:
        authorize()
        if seconds > _left(deadline):
            raise OpenAlexError('unreachable')
        step = min(STEP, seconds)
        _sleep(step)
        seconds -= step


def _unpacked(body, encoding, limit):
    """A gzip body (content.openalex.org sends XML so) unpacked, never larger than ``limit``."""
    if encoding in ('', 'identity'):
        return body
    if encoding != 'gzip':
        raise OpenAlexError('invalid')
    unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        data = unpack.decompress(body, limit + 1)
    except zlib.error:
        raise OpenAlexError('invalid') from None
    if len(data) > limit or unpack.unconsumed_tail or not unpack.eof:
        raise OpenAlexError('invalid')  # too large, or cut off before its end
    return data


def _send(method, url, *, key=None, payload=None, headers=None, authorize, deadline, limit=MAX_BYTES):
    """One request to api.openalex.org (or a full text from content.openalex.org): pinned address, no proxy,
    no redirect, capped body."""
    content = url.startswith(CONTENT_URL)
    if not url.startswith(BASE_URL + '/') and not content:
        raise PermissionError('Der OpenAlex-Zugang erreicht nur api.openalex.org.')
    authorize()
    with network_access(url, public_only=True) as access:
        authorize()
        address = ipaddress.ip_address(sorted(access.addresses)[0])
        sent = {'Accept': 'application/json', 'Accept-Encoding': 'identity', 'User-Agent': USER_AGENT}
        sent.update(headers or {})
        if key:
            sent['Authorization'] = f'Bearer {key}'
        with httpx.Client(
            transport=_PinnedTransport(address),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(min(TIMEOUT, _left(deadline))),
            headers=sent,
        ) as client:
            with client.stream(method, url, json=payload) as response:
                if response.is_redirect and content:
                    raise OpenAlexError('invalid')  # a full text comes from OpenAlex itself or not at all
                if response.is_redirect:
                    raise PermissionError('OpenAlex hat die Anfrage umgeleitet; sie wird nicht weitergereicht.')
                encoding = response.headers.get('content-encoding', 'identity').strip().lower()
                if encoding not in ('', 'identity') and not content:
                    raise OpenAlexError('invalid')
                body = b''
                for chunk in response.iter_raw():
                    authorize()
                    _left(deadline)
                    body += chunk
                    if len(body) > limit:
                        raise OpenAlexError('invalid')
                return response.status_code, response.headers, _unpacked(body, encoding, limit)


def _wait_seconds(headers):
    try:
        value = int(str(headers.get('retry-after', '')).strip())
    except ValueError:
        return None
    return value if 0 <= value <= 3600 else None


def _request(method, url, *, key=None, payload=None, headers=None, authorize, retry=True, limit=MAX_BYTES, raw=False):
    """(status, text): one key's requests one after another; network trouble becomes ``unreachable``.

    ``raw``: the body as bytes (a full text), not as text."""
    deadline = time.monotonic() + DEADLINE
    slot = _slot(key)
    while not slot['gate'].acquire(timeout=STEP):
        authorize()
        _left(deadline)
    try:
        for attempt in (0, 1):
            _pause(slot['last'] + MIN_GAP - time.monotonic(), authorize, deadline)
            try:
                status, answer, body = _send(
                    method,
                    url,
                    key=key,
                    payload=payload,
                    headers=headers,
                    authorize=authorize,
                    deadline=deadline,
                    limit=limit,
                )
            except PermissionError:
                raise  # web off, turn over, key changed or a redirect: said as it is, never „nicht erreichbar“
            except (httpx.HTTPError, OSError):
                raise OpenAlexError('unreachable') from None
            finally:
                slot['last'] = time.monotonic()
            text = body.decode('utf-8', errors='replace') if not raw or status != 200 else ''
            if status == 429 and 'daily_budget' in text:
                raise OpenAlexError('daily')
            seconds = _wait_seconds(answer) if status == 429 else None
            if retry and attempt == 0 and seconds is not None and seconds <= MAX_WAIT:
                _pause(seconds, authorize, deadline)
                continue
            return status, (body if raw and status == 200 else text)
    finally:
        slot['gate'].release()


def _json(text):
    try:
        data = json.loads(text)
    except ValueError:
        raise OpenAlexError('invalid') from None
    if not isinstance(data, dict):
        raise OpenAlexError('invalid')
    return data


def _refusal(status, text):
    if status == 401:
        return OpenAlexError('rejected')
    if status == 403:
        return OpenAlexError('not_activated' if 'key_not_activated' in text else 'rejected')
    if status == 429:
        return OpenAlexError('limit')
    if status >= 500:
        return OpenAlexError('unreachable')
    return OpenAlexError('invalid')


def check_key(key, authorize):
    """One free request (/rate-limit does not use the daily budget): {'ok', 'kind', 'message'}."""
    try:
        status, text = _request('GET', RATE_URL, key=key, authorize=authorize)
        if status != 200:
            raise _refusal(status, text)
        _json(text)
    except OpenAlexError as error:
        return {'ok': False, 'kind': error.kind, 'message': str(error)}
    return {'ok': True, 'kind': 'ok', 'message': 'Verbindung bestätigt. OpenAlex hat den Schlüssel angenommen.'}


def request_key(email, authorize):
    """Ask OpenAlex for a key for this address (POST /api-keys); the address goes nowhere else.

    OpenAlex mails the address a link; the key works once the person clicks it.
    """
    status, text = _request(
        'POST',
        KEYS_URL,
        payload={'email': email, 'agent': 'MyAI'},
        headers={'Content-Type': 'application/json', 'Idempotency-Key': str(uuid.uuid4())},
        authorize=authorize,
        retry=False,
    )
    if status in (200, 201):
        key = _json(text).get('api_key')
        if not isinstance(key, str) or not 8 <= len(key) <= 4096 or any(not 33 <= ord(c) <= 126 for c in key):
            raise OpenAlexError('invalid')
        return key
    if status == 400:
        raise OpenAlexError('email')
    if status == 429:
        raise OpenAlexError('too_many_keys')
    if status == 409:
        raise OpenAlexError('pending' if 'activation_pending' in text else 'key_exists')
    raise _refusal(status, text)


def _plain(value, limit):
    text = BeautifulSoup(str(value or ''), 'html.parser').get_text(' ', strip=True)
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())
    return text[:limit]


def abstract_text(index, limit=ABSTRACT_CHARS):
    """The abstract from OpenAlex's inverted index ({word: [positions]}), cut at ``limit`` characters."""
    if not isinstance(index, dict):
        return ''
    places = {}
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for position in positions[:500]:
            if type(position) is int and 0 <= position < 20000:
                places[position] = word
    text = _plain(' '.join(places[position] for position in sorted(places)), 20000)
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(' ', 1)[0] + ' …'


def _link(value):
    from myai.web_access import _url

    try:
        return _url(value) if isinstance(value, str) and value.startswith('https://') else None
    except ValueError:
        return None


def _authors(authorships):
    names = (
        [
            item['author']['display_name']
            for item in authorships
            if isinstance(item, dict)
            and isinstance(item.get('author'), dict)
            and isinstance(item['author'].get('display_name'), str)
            and item['author']['display_name'].strip()
        ]
        if isinstance(authorships, list)
        else []
    )
    if not names:
        return ''
    last = _plain(names[0], 120).split(' ')[-1]
    return f'{last} et al.' if len(names) > 1 else last


def work(row):
    """One work as card and model data, or None without a title."""
    if not isinstance(row, dict):
        return None
    title = _plain(row.get('display_name'), 300)
    if not title:
        return None
    primary = row.get('primary_location') if isinstance(row.get('primary_location'), dict) else {}
    source = primary.get('source') if isinstance(primary.get('source'), dict) else {}
    access = row.get('open_access') if isinstance(row.get('open_access'), dict) else {}
    year = row.get('publication_year')
    cited = row.get('cited_by_count')
    doi = row.get('doi') if isinstance(row.get('doi'), str) and row['doi'].startswith('https://doi.org/10.') else None
    doi = _link(doi)
    free = _link(access.get('oa_url')) if access.get('is_oa') is True else None
    found = _WORK_ID.fullmatch(row['id']) if isinstance(row.get('id'), str) else None
    return {
        'id': found.group(1) if found else None,
        'title': title,
        'authors': _authors(row.get('authorships')),
        'year': year if type(year) is int and 1000 <= year <= 3000 else None,
        'journal': _plain(source.get('display_name'), 200),
        'cited_by': cited if type(cited) is int and cited >= 0 else 0,
        'doi': doi,
        'free_url': free,
        'url': doi or _link(primary.get('landing_page_url')) or _link(row.get('id')),
        'preprint': row.get('type') == 'preprint',
        'abstract': abstract_text(row.get('abstract_inverted_index')),
    }


def search_url(query, *, year_from=None, year_to=None, open_access_only=False, sort='relevance'):
    filters = ['is_retracted:false']
    if open_access_only:
        filters.append('open_access.is_oa:true')
    if year_from is not None:
        filters.append(f'from_publication_date:{year_from}-01-01')
    if year_to is not None:
        filters.append(f'to_publication_date:{year_to}-12-31')
    params = {
        'search.title_and_abstract': query,
        'filter': ','.join(filters),
        'per_page': MAX_WORKS,
        'select': _SELECT,
    }
    if SORTS[sort]:
        params['sort'] = SORTS[sort]
    return WORKS_URL + '?' + urlencode(params)


def search_works(key, url, authorize):
    """{'total', 'works'} for one prepared search address (search_url)."""
    status, text = _request('GET', url, key=key, authorize=authorize)
    if status != 200:
        raise _refusal(status, text)
    data = _json(text)
    rows = data.get('results')
    meta = data.get('meta') if isinstance(data.get('meta'), dict) else {}
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    works = [item for item in map(work, rows) if item][:MAX_WORKS]
    total = meta.get('count')
    return {'total': total if type(total) is int and total >= len(works) else len(works), 'works': works}


# Literaturrecherche (Literatur 2): fifty works per search, with everything the merging needs. --------------------

_WORK_ID = re.compile(r'https://openalex\.org/(W[0-9]{1,15})')  # ASCII digits only: „W١٢“ is no id
_DOI = re.compile(r'(?:https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/\S{1,200})', re.I)


def _doi_name(value):
    """'10.1234/abc' from a DOI or a doi.org address, lower case; None for anything else."""
    found = _DOI.fullmatch(value.strip()) if isinstance(value, str) else None
    return found.group(1).lower() if found else None


def _names(authorships):
    return [
        _plain(item['author']['display_name'], 120)
        for item in (authorships if isinstance(authorships, list) else [])
        if isinstance(item, dict)
        and isinstance(item.get('author'), dict)
        and isinstance(item['author'].get('display_name'), str)
        and item['author']['display_name'].strip()
    ]


# The kinds of sources that publish (help.openalex.org/api-entities/sources/source-object, field „type“);
# the others are „repository“, „metadata“ and „other“.
_PUBLISHED_IN = ('journal', 'conference', 'book series', 'ebook platform')


def review_work(row):
    """One work for the Literaturrecherche: the card data plus id, all DOIs, versions and flags."""
    base = work(row)
    if not base or not base['id']:
        return None
    places = (
        [item for item in row.get('locations') or [] if isinstance(item, dict)]
        if isinstance(row.get('locations'), list)
        else []
    )
    dois = {_doi_name(row.get('doi'))}
    for place in places[:60]:
        dois.update((_doi_name(place.get('doi')), _doi_name(place.get('landing_page_url'))))
    names = _names(row.get('authorships'))
    # „veröffentlichte Fassung“: a place in a journal, at a conference or in a book. The marks „publishedVersion“
    # and „is_published“ are not enough: OpenAlex also sets them for places on preprint servers.
    published = any(
        isinstance(place.get('source'), dict) and place['source'].get('type') in _PUBLISHED_IN for place in places
    )
    kind = row.get('type') if row.get('type') in ('article', 'review', 'preprint') else 'article'
    return {
        **base,
        'dois': sorted(doi for doi in dois if doi),
        'names': names[:3] + (['et al.'] if len(names) > 3 else []),
        'first_author': names[0].split(' ')[-1].casefold() if names else '',
        'type': kind,
        # A preprint whose published version OpenAlex already knows counts as published.
        'preprint': kind == 'preprint' and not published,
        'retracted': row.get('is_retracted') is True,
    }


def _review_filters(year_from, year_to):
    """The same kinds of works and the same period for all requests of a Literaturrecherche."""
    filters = ['type:article|review|preprint']
    if year_from is not None:
        filters.append(f'from_publication_date:{year_from}-01-01')
    if year_to is not None:
        filters.append(f'to_publication_date:{year_to}-12-31')
    return filters


def review_url(query, *, year_from=None, year_to=None, page=1):
    """The address of one search of the Literaturrecherche: title and abstract, fifty works, by relevance.

    Retracted works are not filtered here: the code removes and counts them.
    """
    params = {
        'search.title_and_abstract': query,
        'filter': ','.join(_review_filters(year_from, year_to)),
        'per_page': REVIEW_PAGE,
        'page': page,
        'select': _REVIEW_SELECT,
    }
    return WORKS_URL + '?' + urlencode(params)


def review_works(key, url, authorize):
    """{'total', 'works'} for one search address of the Literaturrecherche (review_url)."""
    status, text = _request('GET', url, key=key, authorize=authorize, limit=REVIEW_BYTES)
    if status != 200:
        raise _refusal(status, text)
    data = _json(text)
    rows = data.get('results')
    meta = data.get('meta') if isinstance(data.get('meta'), dict) else {}
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    works = [item for item in map(review_work, rows[:REVIEW_PAGE]) if item]
    total = meta.get('count')
    return {'total': total if type(total) is int and total >= len(works) else len(works), 'works': works}


# Literatursammlung (Literatur 3): the works a collection takes over, asked for by their ids alone. ----------------


def _short(value, limit=40):
    return _plain(value, limit) if isinstance(value, (str, int)) and not isinstance(value, bool) else ''


def collection_work(row):
    """One work as a collection keeps it: all DOIs, the names, volume and pages, licence, abstract, flags."""
    base = review_work(row)
    if not base:
        return None
    names = _names(row.get('authorships'))
    biblio = row.get('biblio') if isinstance(row.get('biblio'), dict) else {}
    places = [row.get('best_oa_location'), row.get('primary_location')]
    licence = next(
        (
            place['license'].lower()
            for place in places
            if isinstance(place, dict)
            and isinstance(place.get('license'), str)
            and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+-]{0,39}', place['license'])
        ),
        '',
    )
    return {
        **{key: base[key] for key in ('id', 'dois', 'title', 'year', 'journal', 'type', 'cited_by', 'doi')},
        **{key: base[key] for key in ('free_url', 'preprint', 'retracted')},
        'authors': names[:COLLECTION_AUTHORS],
        'more_authors': len(names) > COLLECTION_AUTHORS,
        'volume': _short(biblio.get('volume')),
        'issue': _short(biblio.get('issue')),
        'first_page': _short(biblio.get('first_page')),
        'last_page': _short(biblio.get('last_page')),
        'license': licence,
        'abstract': abstract_text(row.get('abstract_inverted_index'), COLLECTION_ABSTRACT),
    }


def collection_url(ids):
    """The address that asks for exactly these works (at most COLLECTION_PAGE OpenAlex ids, nothing else)."""
    ids = list(ids)
    if not ids or len(ids) > COLLECTION_PAGE or not all(re.fullmatch(r'W[0-9]{1,15}', item) for item in ids):
        raise ValueError('invalid work ids')
    params = {'filter': 'ids.openalex:' + '|'.join(ids), 'per_page': COLLECTION_PAGE, 'select': _COLLECTION_SELECT}
    return WORKS_URL + '?' + urlencode(params)


def collection_works(key, url, authorize):
    """{OpenAlex id: work} for one address of collection_url; a work OpenAlex does not return is missing."""
    status, text = _request('GET', url, key=key, authorize=authorize, limit=REVIEW_BYTES)
    if status != 200:
        raise _refusal(status, text)
    rows = _json(text).get('results')
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    works = [item for item in map(collection_work, rows[:COLLECTION_PAGE]) if item]
    return {item['id']: item for item in works}


# Literatur 5: following the citations of the best works (one round), by ids and filters alone. --------------------

SNOWBALL_PAGE = 100  # works per id request (an OR filter takes up to 100 values)
CITING_PAGE = 50  # later works that cite one work, the most cited first
REFERENCES_SCANNED = 2000  # entries of one reference list looked at; a longer one is no reference list
LIST_USD = 0.0001  # what OpenAlex counts for one list or filter request (help.openalex.org/access/pricing)
_ID = re.compile(r'W[0-9]{1,15}')


def _checked_ids(ids, most):
    ids = list(ids)
    if not ids or len(ids) > most or not all(isinstance(item, str) and _ID.fullmatch(item) for item in ids):
        raise ValueError('invalid work ids')
    return ids


def references_url(ids):
    """The address that asks for the reference lists of these works (ids only, nothing else)."""
    ids = _checked_ids(ids, COLLECTION_PAGE)
    params = {'filter': 'ids.openalex:' + '|'.join(ids), 'per_page': COLLECTION_PAGE, 'select': 'id,referenced_works'}
    return WORKS_URL + '?' + urlencode(params)


def references(key, ids, authorize):
    """{OpenAlex id: [ids of the works it cites, in OpenAlex's order]} for these works; ids checked strictly."""
    status, text = _request('GET', references_url(ids), key=key, authorize=authorize, limit=REVIEW_BYTES)
    if status != 200:
        raise _refusal(status, text)
    rows = _json(text).get('results')
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    wanted, found = set(ids), {}
    for row in rows[:COLLECTION_PAGE]:
        own = _WORK_ID.fullmatch(row['id']) if isinstance(row, dict) and isinstance(row.get('id'), str) else None
        if not own or own.group(1) not in wanted:
            continue
        listed = row.get('referenced_works') if isinstance(row.get('referenced_works'), list) else []
        cited = []
        for value in listed[:REFERENCES_SCANNED]:
            match = _WORK_ID.fullmatch(value) if isinstance(value, str) else None
            if match and match.group(1) not in cited and match.group(1) != own.group(1):
                cited.append(match.group(1))
        found[own.group(1)] = cited
    return found


def by_ids_url(ids, *, year_from=None, year_to=None):
    """The address that asks for exactly these works (at most SNOWBALL_PAGE), of the kinds and period of the run."""
    ids = _checked_ids(ids, SNOWBALL_PAGE)
    filters = ['ids.openalex:' + '|'.join(ids), *_review_filters(year_from, year_to)]
    params = {'filter': ','.join(filters), 'per_page': SNOWBALL_PAGE, 'select': _REVIEW_SELECT}
    return WORKS_URL + '?' + urlencode(params)


def citing_url(work_id, *, year_from=None, year_to=None):
    """The address of the later works that cite this one (``cites:``), the most cited first."""
    (work_id,) = _checked_ids([work_id], 1)
    params = {
        'filter': ','.join([f'cites:{work_id}', *_review_filters(year_from, year_to)]),
        'sort': SORTS['most_cited'],
        'per_page': CITING_PAGE,
        'select': _REVIEW_SELECT,
    }
    return WORKS_URL + '?' + urlencode(params)


def snowball_works(key, url, authorize, most):
    """The works of one address of by_ids_url or citing_url, as the Literaturrecherche reads them."""
    status, text = _request('GET', url, key=key, authorize=authorize, limit=2 * REVIEW_BYTES)
    if status != 200:
        raise _refusal(status, text)
    rows = _json(text).get('results')
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    return [item for item in map(review_work, rows[:most]) if item]


# Literatur 4: the free full texts OpenAlex keeps itself (GROBID XML), nothing from publishers. ----------------------


def content_url(ids):
    """The address that asks which of these works OpenAlex has as GROBID XML (ids only, no search)."""
    ids = list(ids)
    if not ids or len(ids) > COLLECTION_PAGE or not all(re.fullmatch(r'W[0-9]{1,15}', item) for item in ids):
        raise ValueError('invalid work ids')
    params = {
        'filter': 'ids.openalex:' + '|'.join(ids) + ',has_content.grobid_xml:true',
        'per_page': COLLECTION_PAGE,
        'select': 'id',
    }
    return WORKS_URL + '?' + urlencode(params)


def with_content(key, ids, authorize):
    """The ids of these works whose full text OpenAlex has as GROBID XML (one list request)."""
    status, text = _request('GET', content_url(ids), key=key, authorize=authorize)
    if status != 200:
        raise _refusal(status, text)
    rows = _json(text).get('results')
    if not isinstance(rows, list):
        raise OpenAlexError('invalid')
    found = {_WORK_ID.fullmatch(row['id']) for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)}
    return {match.group(1) for match in found if match} & set(ids)


def fulltext(key, work_id, authorize):
    """The GROBID XML of one work as bytes (unpacked, at most FULLTEXT_BYTES); OpenAlex counts it as a download.

    Raises OpenAlexError: ``none`` when OpenAlex has no such file, otherwise as every request."""
    if not isinstance(work_id, str) or not re.fullmatch(r'W[0-9]{1,15}', work_id):
        raise ValueError('invalid work id')
    url = CONTENT_URL + work_id + '.grobid-xml?' + urlencode({'api_key': key})
    status, body = _request(
        'GET',
        url,
        key=key,
        headers={'Accept': 'application/xml', 'Accept-Encoding': 'gzip'},
        authorize=authorize,
        limit=FULLTEXT_BYTES,
        raw=True,
    )
    if status == 404:
        raise OpenAlexError('none')
    if status != 200:
        raise _refusal(status, body)
    return body
