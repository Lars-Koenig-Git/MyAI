"""Datenquellen mit Schlüssel (Einstellungen → Verbindungen): der Zugang zu einem Dienst, der Daten liefert.

Der Schlüssel eines Dienstes liegt wie die Suchschlüssel im verschlüsselten Speicher je Person
(``search_settings``: ``_KEY_SERVICES``, ``read_service_key``); er geht nur an den Dienst selbst, nie in eine Antwort,
ein Protokoll, eine Sicherung, eine Adresse oder an das Modell. Die Seite erfährt nur den Stand (eingetragen, zuletzt
geprüft), eine Erweiterung nur „verbunden“ oder „fehlt“ (``state``).

Ein Dienst ist ein Eintrag in ``SERVICES`` (über ``register`` / ``unregister`` verwaltbar) mit seiner Prüf-Funktion
``check(key, authorize)`` → ``{'ok', 'kind', 'message'}`` (``kind`` ``rejected`` heißt: der Dienst kennt den Zugang
nicht, er wird nicht gespeichert).

Ein Dienst mit mehreren Feldern (``fields``, z. B. Login und API-Passwort) speichert sie als ``feld1:feld2``. Ein
Dienst, der Geld kostet (``limit``), bekommt zusammen mit dem Zugang den Höchstbetrag im Monat (``myai.data_budget``):
ohne ihn gilt der Zugang als nicht da und es gibt keinen Abruf.
"""

import re
from dataclasses import dataclass
from threading import Lock

from fastapi import APIRouter, HTTPException, Request

from myai import data_budget, search_settings
from myai.assistant import _owner

router = APIRouter()
_PATH = '/api/myai/assistant/data-services'
_lock = Lock()


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    check: object  # (key, authorize) -> {'ok', 'kind', 'message'}
    fields: tuple = ()  # ((name, label, secret), …); empty: one field ``api_key``
    limit: bool = False  # costs money: needs the monthly limit (``myai.data_budget``)
    description: str = ''
    base_url: str = ''  # fixed https origin for dynamic service packages
    package_id: str = ''  # which service package registered this entry (empty: built-in)
    adapter: object = None  # optional callable/module bundle for core runners, never exposed to extensions


# Registered by installed service packages (``art: 'dienst'``); empty in a fresh core install.
SERVICES: dict[str, Service] = {}


def register(spec: Service) -> None:
    """Register a data service and its encrypted key slot (used by service packages)."""
    if not spec.base_url.startswith('https://'):
        raise ValueError('Service base_url must use https.')
    with _lock:
        current = SERVICES.get(spec.id)
        if current is not None and current.package_id != spec.package_id:
            raise ValueError(f'Service id {spec.id!r} is already owned by another package.')
        search_settings.register_key_service(
            spec.id,
            namespace=f'data-{spec.id}',
            base_url=spec.base_url,
            name=spec.name,
            check=f'myai_{spec.id}_connection_check',
        )
        SERVICES[spec.id] = spec


def unregister(service_id: str, *, package_id: str = '') -> None:
    """Remove a registered data service (never deletes the person's stored key or spending history)."""
    with _lock:
        current = SERVICES.get(service_id)
        if current is None or (package_id and current.package_id != package_id):
            return
        SERVICES.pop(service_id, None)
        search_settings.unregister_key_service(service_id)


def adapter(service_id: str):
    """Return the service's registered adapter (for MyAI's own runners, never passed to consumer extensions)."""
    with _lock:
        spec = SERVICES.get(service_id)
        return spec.adapter if spec else None


def used_by(service_id: str, extensions=None) -> list[str]:
    """Names of installed/offered extensions that declare or reference ``service_id`` (``Genutzt von: …``)."""
    if extensions is None:
        return []
    store = getattr(extensions, 'store', None)
    if store is None:
        return []
    names = []
    for offer in store.offers.values():
        needs = getattr(offer, 'braucht', ()) or ()
        if service_id in needs:
            names.append(offer.name)
            continue
        try:
            _, loaded = extensions._current(offer.id)
        except Exception:
            continue
        if any(entry.get('art') == 'schluessel' and entry.get('dienst') == service_id for entry in loaded.sources):
            names.append(offer.name)
    return sorted(set(names))


def state(owner, service):
    """``'verbunden'`` when an access is saved for ``service`` (and, for one that costs money, its monthly limit), else
    ``'fehlt'``; the only thing a package learns."""
    spec = SERVICES.get(service)
    if spec is None or not search_settings.service_key_state(owner, service)['configured']:
        return 'fehlt'
    if spec.limit and data_budget.limit_of(owner, service) is None:
        return 'fehlt'
    return 'verbunden'


def key_of(owner, service):
    """The saved key, only for the code that calls the service (a package's runs); None when there is none."""
    if service not in SERVICES:
        return None
    return search_settings.read_service_key(owner, service)


def _status(owner, service, consumers=()):
    from myai.assistant_context import web_enabled_for

    spec = SERVICES[service]
    out = {
        **search_settings.service_key_state(owner, service),
        'id': spec.id,
        'name': spec.name,
        'description': spec.description,
        'limit': spec.limit,
        'used_by': list(consumers),
        'web_enabled': web_enabled_for(owner),
    }
    if spec.fields:
        out['fields'] = [{'name': name, 'label': label, 'secret': secret} for name, label, secret in spec.fields]
    if spec.limit:
        now = data_budget.state(owner, service)
        out['month'] = {
            'limit': None if now['grenze'] is None else data_budget.in_words(now['grenze']),
            'limit_value': None if now['grenze'] is None else data_budget.in_words(now['grenze'])[:-2],
            'spent': data_budget.in_words(now['ausgegeben']),
            'without_answer': now['ohne_antwort'],
            'by_caller': {name: data_budget.in_words(amount) for name, amount in now['by_caller'].items()},
        }
    return out


def _service(name):
    if name not in SERVICES:
        raise HTTPException(404, 'Diesen Dienst gibt es nicht.')
    return SERVICES[name]


@router.get(_PATH)
def get_services(request: Request):
    owner = _owner(request)
    app = getattr(request, 'app', None)
    packages = getattr(getattr(app, 'state', None), 'packages', None)
    extensions = getattr(packages, 'extensions', None)
    if extensions is not None and callable(getattr(extensions, 'prepare', None)):
        extensions.prepare()
    return {'services': {name: _status(owner, name, used_by(name, extensions)) for name in list(SERVICES)}}


_FIELD = re.compile(r'[!-~]{1,200}')


async def _typed(spec, request):
    """``(key, limit in micro-dollars or None)`` of what was typed for ``spec``; 422 with a sentence otherwise."""
    if not spec.fields:
        if not spec.limit:
            return await search_settings.typed_key(request), None
        body = await search_settings._json_body(request, 'Ungültige Anfrage')
        if not isinstance(body, dict) or set(body) != {'api_key', 'grenze'}:
            raise HTTPException(422, 'Bitte alle Felder ausfüllen.')
        text = body['api_key'].strip() if isinstance(body['api_key'], str) else ''
        if not text or text.startswith('enc:') or not _FIELD.fullmatch(text):
            raise HTTPException(422, 'Bitte trag einen gültigen Schlüssel ein.')
        try:
            limit = data_budget.micro_of_text(body['grenze'])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return text, limit
    body = await search_settings._json_body(request, 'Ungültige Anfrage')
    names = [name for name, _, _ in spec.fields]
    if not isinstance(body, dict) or set(body) != set(names) | ({'grenze'} if spec.limit else set()):
        raise HTTPException(422, 'Bitte alle Felder ausfüllen.')
    values = []
    for name, label, _ in spec.fields:
        text = body[name].strip() if isinstance(body[name], str) else ''
        if text.startswith('enc:') or not _FIELD.fullmatch(text) or (name == names[0] and ':' in text):
            raise HTTPException(422, f'Bitte trag bei „{label}“ einen gültigen Wert ein.')
        values.append(text)
    limit = None
    if spec.limit:
        try:
            limit = data_budget.micro_of_text(body['grenze'])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    return ':'.join(values), limit


@router.post(_PATH + '/{service}')
async def save_service_key(service: str, request: Request):
    """Check the typed key at the service before it is kept; a key the service does not know is not saved."""
    spec = _service(service)
    owner = _owner(request)
    key, limit = await _typed(spec, request)
    await search_settings.save_checked_key(owner, spec.id, key, spec.check)
    if limit is not None:
        data_budget.set_limit(owner, spec.id, limit)
    return _status(owner, spec.id)


@router.put(_PATH + '/{service}/limit')
async def save_service_limit(service: str, request: Request):
    """The monthly limit of a service that costs money, changed on its own (the person's decision, nothing else)."""
    spec = _service(service)
    if not spec.limit:
        raise HTTPException(404, 'Dieser Dienst hat keine Monatsgrenze.')
    owner = _owner(request)
    body = await search_settings._json_body(request, 'Ungültige Anfrage')
    if not isinstance(body, dict) or set(body) != {'grenze'}:
        raise HTTPException(422, 'Bitte gib einen Betrag an.')
    try:
        limit = data_budget.micro_of_text(body['grenze'])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    data_budget.set_limit(owner, spec.id, limit)
    return _status(owner, spec.id)


@router.post(_PATH + '/{service}/test')
async def test_service_key(service: str, request: Request):
    spec = _service(service)
    owner = _owner(request)
    await search_settings.test_checked_key(owner, spec.id, spec.check)
    return _status(owner, spec.id)


@router.delete(_PATH + '/{service}')
def delete_service_key(service: str, request: Request):
    spec = _service(service)
    owner = _owner(request)
    search_settings.forget_service_key(owner, spec.id)
    return _status(owner, spec.id)
