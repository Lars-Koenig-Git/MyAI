"""Provider and search keys between paired devices.

U6: for a device paired by hand, one key goes to one device only
on a click. The click notes the key's name in memory; the next authenticated
sync session with exactly that device sends it once, after the records. The
receiver never replaces a different key it already has.

U7 (one account, every device): a device that joined with the
account password (account_store.AccountPeer) belongs to the same account, so
its keys stay in sync without clicks. In each session a key goes again only
when its digest differs from what that device is known to hold, and the
receiver replaces its key with the newer one. If both changed the same key
since the last session, the connecting device's key wins on both sides.
Deleting a key stays on that device.

Either way a key travels only inside the pinned mutual-TLS session, never
becomes a sync record, never lands in intents or backups, and there is no way
to ask another device for its keys. The receiver stores it like one the person
typed (encrypted at rest) and the protocol names which key arrived, never its
value.
"""

import hmac
import json
import os
import re
import threading
import time
import uuid
from datetime import UTC, datetime

from myai.base.database import ModelEndpoint, PendingExternalAction

from myai.app import account_password, account_store, profile_password
from myai.app.backup_gate import gate
from myai.app.device_sync_store import list_peers, read_peer
from myai.app.direct_note_preview import exchange_message

SEARCH = 'brave-search'
TAVILY = 'tavily-search'
# Literatur 1: an older device does not know this name and answers „refused“; the other keys go on.
OPENALEX = 'openalex-literature'
# Search keys: name -> (endpoint namespace, fixed address, stored name, label). Same rules for all.
_SEARCH_KEYS = {
    SEARCH: ('search-brave', 'https://api.search.brave.com', 'Brave Search', 'Schlüssel für die Websuche (Brave)'),
    TAVILY: ('search-tavily', 'https://api.tavily.com', 'Tavily', 'Schlüssel für die Websuche (Tavily)'),
    OPENALEX: ('literature-openalex', 'https://api.openalex.org', 'OpenAlex', 'Schlüssel für Fachliteratur (OpenAlex)'),
}
LOG_DOMAIN = 'device_key'
_VERSION = 1
_WAIT_SECONDS = 600
_MAX_OFFERS = 32
_MAX_FRAME = 256 * 1024
_NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}\Z')
# Name and article of the other device as it says it is (never trusted for access).
_DEVICES = {'pc': ('PC', 'den'), 'phone': ('Handy', 'das')}
RESULTS = ('stored', 'same', 'kept', 'refused')
SERVICE_KEY = '-datenquelle'  # how the names of the keys of add-ons' services end
SETUP_DOMAIN = 'device_setup'
_MAX_LOG_ROWS = 8  # refusals per peer and session; an offer cannot fill the protocol
_MAX_PROTOCOL_ROWS = 500  # key and setup entries kept per owner, oldest go first

_lock = threading.Lock()
_waiting = {}  # (owner, pin) -> {name: deadline}; names only, never a key
_outcomes = {}  # (owner, pin) -> {name: (state, unix time)}
_kinds = {}  # (owner, pin) -> what the paired device said it is


def this_device():
    return 'phone' if os.environ.get('MYAI_RUNTIME') == 'android' else 'pc'


def peer_kind(owner, pin):
    """What the paired device said it is at the last key exchange since the start ('pc', 'phone'), or None."""
    with _lock:
        return _kinds.get((owner, pin))


def _assistant():
    from myai import assistant

    return assistant


def _search_keys():
    """``_SEARCH_KEYS`` plus the keys of the data services registered on this device. Such a key is named after its
    service, so only a device that has the same service takes it, and only for the same address."""
    from myai import data_services

    return _SEARCH_KEYS | {
        f'{spec.id}{SERVICE_KEY}': (f'data-{spec.id}', spec.base_url, spec.name, f'Schlüssel für {spec.name}')
        for spec in list(data_services.SERVICES.values())
    }


def label(name):
    """„OpenAI-Schlüssel“, or „Schlüssel für Google Gemini“ for longer names."""
    if name in (keys := _search_keys()):
        return keys[name][3]
    spec = _assistant()._PROVIDER_SPECS.get(name)
    if spec is None:
        return 'Unbekannter Schlüssel'
    text = spec['label']
    return f'{text}-Schlüssel' if ' ' not in text else f'Schlüssel für {text}'


def _provider_row(db, owner, name):
    assistant = _assistant()
    return db.query(ModelEndpoint).filter_by(id=assistant._endpoint_id(owner, name), owner=owner).first()


def _local_key(db, owner, name):
    """(key, base_url, model) this device may send, or None."""
    from myai import model_setup

    if name in (keys := _search_keys()):
        namespace, url = keys[name][:2]
        row = _provider_row(db, owner, namespace)
        if row and row.base_url == url and row.is_enabled is False and row.api_key:
            return row.api_key, url, ''
        return None
    if not model_setup.shared_provider(name):
        return None
    row = _provider_row(db, owner, name)
    if row is None or not row.api_key:
        return None
    try:
        entry = model_setup.clean_setup(name, {'model': '', 'base_url': row.base_url})
    except ValueError:
        return None
    models = _assistant()._models(row.pinned_models)
    return row.api_key, entry['base_url'], models[0] if len(models) == 1 else ''


def local_keys(db, owner):
    """Names and labels of the keys this device holds and may send; no key values."""
    names = [name for name in _assistant()._PROVIDER_SPECS if name != 'local'] + list(_search_keys())
    return [{'name': name, 'label': label(name)} for name in names if _local_key(db, owner, name)]


def queue(db, owner, pin, name):
    """Note one key for one paired device after the person's confirmation."""
    if read_peer(db, owner, pin) is None:
        raise LookupError('not paired')
    if _local_key(db, owner, name) is None:
        raise KeyError(name)
    with _lock:
        _waiting.setdefault((owner, pin), {})[name] = time.monotonic() + _WAIT_SECONDS
        _outcomes.get((owner, pin), {}).pop(name, None)


def forget(owner, pin):
    with _lock:
        _waiting.pop((owner, pin), None)
        _outcomes.pop((owner, pin), None)
        _kinds.pop((owner, pin), None)


def status(owner, pin):
    """{name: state}: waiting, sent (no answer yet), stored, same, kept, refused, missing or expired."""
    now = time.monotonic()
    with _lock:
        waiting = _waiting.get((owner, pin), {})
        for name, deadline in list(waiting.items()):
            if deadline <= now:
                del waiting[name]
                _outcomes.setdefault((owner, pin), {})[name] = ('expired', time.time())
        result = {name: state for name, (state, _) in _outcomes.get((owner, pin), {}).items()}
        result.update(dict.fromkeys(waiting, 'waiting'))
        return result


def who(db, owner, pin, kind=None):
    """(„vom Handy“, „an das Handy“); with a short code if another paired device could read alike."""
    kind = kind or _kinds.get((owner, pin))
    name, article = _DEVICES.get(kind, ('gekoppelte Gerät', 'das'))
    others = [peer['pin_hex'] for peer in list_peers(db, owner) if peer['pin_hex'] != pin]
    if kind not in _DEVICES or any(_kinds.get((owner, other), kind) == kind for other in others):
        name = f'{name} ({pin[:6]})'
    source = f'vom {name}' if kind in _DEVICES else f'vom gekoppelten Gerät ({pin[:6]})'
    return source, f'an {article} {name}'


def _payload(row):
    try:
        value = json.loads(row.payload or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _log(db, owner, action, summary, status_text, *, pin='', domain=LOG_DOMAIN, lasting=False):
    """One protocol entry (never a key).

    A key that really went over (`lasting`) is always logged and never pushed
    out; other entries are skipped if they repeat this peer's last one in the
    area, and only they make room once the protocol is full.
    """
    query = db.query(PendingExternalAction).filter(
        PendingExternalAction.owner == owner, PendingExternalAction.domain == domain
    )
    for row in [] if lasting else query.order_by(PendingExternalAction.created_at.desc()).limit(50):
        previous = _payload(row)
        if previous.get('peer', '') == pin:
            if (previous.get('summary'), row.action, row.status) == (summary, action, status_text):
                return
            break
    db.add(
        PendingExternalAction(
            id=uuid.uuid4().hex,
            owner=owner,
            session_id=None,
            domain=domain,
            action=action,
            payload=json.dumps(
                {'summary': summary, 'peer': pin, **({'lasting': True} if lasting else {})},
                ensure_ascii=False,
                separators=(',', ':'),
            ),
            status=status_text,
            decided_at=datetime.now(UTC).replace(tzinfo=None),
        )
    )
    db.flush()
    both = db.query(PendingExternalAction).filter(
        PendingExternalAction.owner == owner, PendingExternalAction.domain.in_((LOG_DOMAIN, SETUP_DOMAIN))
    )
    for old in both.order_by(PendingExternalAction.created_at.desc()).offset(_MAX_PROTOCOL_ROWS).all():
        if not _payload(old).get('lasting'):
            db.delete(old)


def _valid_key(key, *, search):
    if not isinstance(key, str) or not 0 < len(key) <= 4096 or key != key.strip() or key.startswith('enc:'):
        return False
    if search:
        return re.fullmatch(r'[!-~]+', key) is not None
    return not any(ord(c) < 32 or ord(c) == 127 for c in key)


def _same(stored, key):
    return hmac.compare_digest(stored.encode('utf-8'), key.encode('utf-8'))


def _store_search(db, owner, offer, *, replace=False):
    name, key = offer['name'], offer['key']
    if not _valid_key(key, search=True):
        return 'refused'
    namespace, url, stored_name, _ = _search_keys()[name]
    if offer['base_url'] != url:
        return 'refused'  # A key belongs to the address it was given for.
    row = _provider_row(db, owner, namespace)
    if row is not None and row.base_url != url:
        return 'refused'
    if row is not None and row.api_key:
        if _same(row.api_key, key):
            return 'same'
        if not replace:
            return 'kept'
    if row is None:
        row = ModelEndpoint(
            id=_assistant()._endpoint_id(owner, namespace),
            owner=owner,
            name=stored_name,
            base_url=url,
        )
        db.add(row)
    row.api_key = key
    row.updated_at = datetime.now(UTC).replace(tzinfo=None)
    row.is_enabled = False
    row.pinned_models = '[]'
    row.cached_models = '[]'
    row.model_refresh_mode = 'manual'
    return 'stored'


def _store_provider(db, owner, offer, *, replace=False):
    from myai import model_setup

    name, key = offer['name'], offer['key']
    if not model_setup.shared_provider(name) or not _valid_key(key, search=False):
        return 'refused'
    try:
        base_url = model_setup.clean_setup(name, {'model': '', 'base_url': offer['base_url']})['base_url']
    except ValueError:
        return 'refused'
    row = _provider_row(db, owner, name)
    if row is not None:
        _assistant()._canonicalize_old_openai(row, name)
        if row.api_key and _same(row.api_key, key):
            return 'same'
        if row.api_key and not replace:
            return 'kept'
        if row.base_url != base_url:
            return 'refused'  # A key belongs to the address it was given for.
        row.api_key = key
        row.cached_models = '[]'
        return 'stored'
    try:
        model = model_setup.clean_setup(name, {'model': offer['model'], 'base_url': base_url})['model']
    except ValueError:
        model = ''
    db.add(
        ModelEndpoint(
            id=_assistant()._endpoint_id(owner, name),
            owner=owner,
            name=_assistant()._PROVIDER_SPECS[name]['label'],
            base_url=base_url,
            api_key=key,
            pinned_models=json.dumps([model] if model else []),
            cached_models='[]',
            model_refresh_mode='manual',
        )
    )
    return 'stored'


def receive(db, owner, offers, source, *, pin='', replace=False):
    """Store received keys in the caller's transaction; returns {name: result}.

    `source` reads like „vom Handy“. Every key that arrived is logged; offers
    for unknown names are refused without an entry and other refusals are
    capped per session. `replace` is only for devices of the same account.
    """
    from myai import model_setup

    texts = {
        'stored': ('übernommen', 'done'),
        'same': (': war schon gleich vorhanden', 'done'),
        'kept': ('nicht übernommen: Hier ist schon ein anderer gespeichert', 'declined'),
        'refused': ('abgelehnt: passt nicht zu diesem Gerät', 'declined'),
    }
    results, refusals = {}, 0
    for offer in offers:
        name = offer['name']
        search = name in _search_keys()
        if not search and not model_setup.shared_provider(name):
            results[name] = 'refused'
            continue
        result = (
            _store_search(db, owner, offer, replace=replace)
            if search
            else _store_provider(db, owner, offer, replace=replace)
        )
        results[name] = result
        if result == 'refused':
            if name.endswith(SERVICE_KEY):
                continue  # it comes again with every session
            refusals += 1
            if refusals > _MAX_LOG_ROWS:
                continue
        text, state = texts[result]
        summary = f'{label(name)} {source}{"" if text[0] == ":" else " "}{text}'
        _log(db, owner, 'receive', summary, state, pin=pin, lasting=result == 'stored')
    return results


def log_setup_notices(sessions, owner, pin, notices):
    """Say in the protocol what a paired device changed in the model setup here (never a key)."""
    with gate.request(), sessions.begin() as db:
        source = who(db, owner, pin)[0]
        for kind, provider, value in notices[:_MAX_LOG_ROWS]:
            if kind == 'address':
                summary = f'Adresse für {provider} {source} übernommen: {value}'
            else:
                summary = f'Modell-Einrichtung {source} übernommen: {provider} → {value}'
            _log(db, owner, 'receive', summary, 'done', pin=pin, domain=SETUP_DOMAIN)


def _parse_offers(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'device', 'offers'}
        or value['version'] != _VERSION
        or value['device'] not in _DEVICES
        or not isinstance(value['offers'], list)
        or len(value['offers']) > _MAX_OFFERS
    ):
        raise ValueError('Invalid key offer')
    names = set()
    for offer in value['offers']:
        if (
            not isinstance(offer, dict)
            or set(offer) != {'name', 'key', 'base_url', 'model'}
            or not isinstance(offer['name'], str)
            or not _NAME.fullmatch(offer['name'])
            or offer['name'] in names
            or not isinstance(offer['key'], str)
            or len(offer['key']) > 4096
            or not isinstance(offer['base_url'], str)
            or len(offer['base_url']) > 2048
            or not isinstance(offer['model'], str)
            or len(offer['model']) > 120
        ):
            raise ValueError('Invalid key offer')
        names.add(offer['name'])
    return value


def _changed_for_account(db, owner, pin):
    """U7: names of local keys the account device does not hold in this version yet."""
    known = account_store.delivered(db, owner, pin)
    names = []
    for item in local_keys(db, owner):
        key = _local_key(db, owner, item['name'])[0]
        if known.get(item['name']) != account_store.key_digest(pin, item['name'], key):
            names.append(item['name'])
    return names


def exchange(conn, *, owner, sessions, peer_fingerprint, initiator, check_access):
    """Both devices send what was noted for each other, then report what arrived.

    Returns a summary without any key: the other device's kind and the names
    with their results in both directions.
    """
    pin = peer_fingerprint.hex()
    connection = {'peer_fingerprint': peer_fingerprint, 'initiator': initiator, 'check_access': check_access}
    with _lock:
        now = time.monotonic()
        names = sorted(name for name, deadline in _waiting.get((owner, pin), {}).items() if deadline > now)
    offers = []
    with gate.request(), sessions() as db:
        account = account_store.is_account_peer(db, owner, pin)
        if account:
            names = sorted(set(names) | set(_changed_for_account(db, owner, pin)))
        if read_peer(db, owner, pin) is None:
            names = []  # Unpaired meanwhile: nothing leaves this device.
        for name in names:
            found = _local_key(db, owner, name)
            if found is not None:
                key, base_url, model = found
                offers.append({'name': name, 'key': key, 'base_url': base_url, 'model': model})
    offered = {offer['name'] for offer in offers}
    sent_digests = {offer['name']: account_store.key_digest(pin, offer['name'], offer['key']) for offer in offers}
    with _lock:
        # Sent at most once: without the answer the person sees it went out unconfirmed.
        waiting = _waiting.get((owner, pin), {})
        outcomes = _outcomes.setdefault((owner, pin), {})
        for name in names:
            waiting.pop(name, None)
            outcomes[name] = ('sent' if name in offered else 'missing', time.time())
    remote = exchange_message(
        conn,
        message={'version': _VERSION, 'device': this_device(), 'offers': offers},
        parse=_parse_offers,
        max_frame=_MAX_FRAME,
        **connection,
    )
    offers = None  # Keep the sent keys no longer than needed.
    with _lock:
        _kinds[(owner, pin)] = remote['device']
    received = {}
    if remote['offers']:
        with gate.request(), sessions.begin() as db:
            check_access()
            if read_peer(db, owner, pin) is None:
                received = dict.fromkeys((offer['name'] for offer in remote['offers']), 'refused')
            elif account:
                incoming = remote['offers']
                if initiator:
                    # Both changed the same key: the connecting device's key wins on both sides.
                    incoming = [offer for offer in incoming if offer['name'] not in offered]
                    received = dict.fromkeys((o['name'] for o in remote['offers'] if o['name'] in offered), 'kept')
                received.update(receive(db, owner, incoming, who(db, owner, pin)[0], pin=pin, replace=True))
                for offer in incoming:
                    if received.get(offer['name']) in ('stored', 'same'):
                        account_store.set_delivered(db, owner, pin, offer['name'], offer['key'])
                        sent_digests.pop(offer['name'], None)  # Ours was replaced; nothing new went over.
            else:
                received = receive(db, owner, remote['offers'], who(db, owner, pin)[0], pin=pin)
    remote['offers'] = None

    def parse_results(value):
        if (
            not isinstance(value, dict)
            or set(value) != {'version', 'results'}
            or value['version'] != _VERSION
            or not isinstance(value['results'], dict)
            or set(value['results']) != offered
            or any(result not in RESULTS for result in value['results'].values())
        ):
            raise ValueError('Invalid key results')
        return value['results']

    delivered = exchange_message(
        conn, message={'version': _VERSION, 'results': received}, parse=parse_results, **connection
    )
    with gate.request(), sessions.begin() as db:
        target = who(db, owner, pin)[1]
        if account and read_peer(db, owner, pin) is not None:
            account_store.confirm_peer(db, owner, pin)  # U7: the joined device really connected.
            for name, result in delivered.items():
                # Any definite answer: send this key again only after it changed here. Only the key of an add-on's service goes
                # again after „refused“: the other device may not have that add-on yet.
                later = result == 'refused' and name.endswith(SERVICE_KEY)
                if name in sent_digests and not later:
                    row = db.get(account_store.AccountKeyState, (owner, pin, name))
                    if row is None:
                        db.add(
                            account_store.AccountKeyState(
                                owner=owner, pin_hex=pin, name=name, digest=sent_digests[name]
                            )
                        )
                    else:
                        row.digest = sent_digests[name]
        for name, result in delivered.items():
            if result == 'stored':
                _log(db, owner, 'send', f'{label(name)} {target} gesendet', 'done', pin=pin, lasting=True)
            elif result == 'kept':
                _log(
                    db,
                    owner,
                    'send',
                    f'{label(name)} {target} gesendet; dort ist schon ein anderer gespeichert',
                    'declined',
                    pin=pin,
                )
    with _lock:
        outcomes = _outcomes.setdefault((owner, pin), {})
        for name, result in delivered.items():
            outcomes[name] = (result, time.time())
    if account:
        # U7: password generation, public unlock salt and the change records made for exactly this
        # device (never a password, nothing that unlocks another device).
        theirs = exchange_message(
            conn, message=account_password.offer(sessions, owner, pin), parse=account_password.parse, **connection
        )
        check_access()
        added, crossed = account_password.receive(sessions, owner, pin, theirs)
        if added or crossed:
            with gate.request(), sessions.begin() as db:
                for record in added:  # at most one per sending device and generation
                    device = profile_password.device_name(record['sender_device'])
                    summary = (
                        f'Dein Passwort wurde auf „{device}“ geändert. '
                        'Gib es beim nächsten Öffnen von MyAI hier ein, dann gilt es auch hier.'
                    )
                    _log(db, owner, 'password', summary, 'done', pin=pin, domain=SETUP_DOMAIN, lasting=True)
                if crossed:
                    _log(db, owner, 'password', profile_password.CONFLICT, 'declined', pin=pin, domain=SETUP_DOMAIN)
    return {'peer_device': remote['device'], 'keys_received': received, 'keys_sent': delivered}


def received_notices(db, owner, *, limit=5):
    """The latest keys this device took over from a paired device (summaries only)."""
    rows = (
        db.query(PendingExternalAction)
        .filter(
            PendingExternalAction.owner == owner,
            PendingExternalAction.domain == LOG_DOMAIN,
            PendingExternalAction.action == 'receive',
        )
        .order_by(PendingExternalAction.created_at.desc())
        .limit(limit)
        .all()
    )
    notices = []
    for row in rows:
        try:
            summary = json.loads(row.payload or '{}').get('summary')
        except (TypeError, ValueError, AttributeError):
            continue
        if isinstance(summary, str):
            notices.append({'summary': summary, 'at': row.created_at.isoformat(), 'stored': row.status == 'done'})
    return notices
