"""U7: one password for the account on every device, before the profile is opened.

No database import here: the desktop starter and the Android dialog use this
before the profile database exists in the process.

A device's database key is only ever wrapped by passwords typed on this device
(`.myai-database-key`, brain_key). Each device publishes its unlock salt
(public): the envelope salt, or for a profile without envelope the bcrypt salt
of its account password. A password change elsewhere arrives as a change
record made for exactly this device:

    k(password) = the key this device derives from a password with its salt
                  (scrypt as in brain_key, or bcrypt for auth.json)
    record.ct   = AES-256-GCM(SHA-256(k(new)), k(old)),
                  AAD = generation, account, sender pin, target pin, scheme, salt

The old password is never in a record. A record is adopted only when the
typed password opens it and the k(old) inside opens this device (unwraps its
envelope or equals its stored hash), walking back over several records if
this device missed some (one key derivation, the rest is AES). A forged record
cannot contain the right k(old), so it is never adopted; until a record is
adopted the device's own password keeps working.

Records are hints: at most one per (generation, sending device), only from
that device itself, above the adopted generation, dropped on adoption and
after 30 days.

Files in the profile folder:

* `.myai-database-key`; while a change is not confirmed also `.myai-database-key.prev`
  and `auth.json.prev`: both go back together if the database does not open.
* `.myai-password-changes`: adopted generation, the hints and a pending
  adoption, written in one atomic step.
"""

import hashlib
import json
import os
import re
import time

import bcrypt
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from myai.app import backup_journal, brain_key

KEY_FILE = '.myai-database-key'
PREV_FILE = KEY_FILE + '.prev'
CHANGES_FILE = '.myai-password-changes'
AUTH_FILE = 'auth.json'
AUTH_PREV = AUTH_FILE + '.prev'
_PURPOSE = b'MyAI password change v2\0'
MAX_GENERATION = 2**62
PER_SENDER = 8  # hints kept per sending device: one device cannot push out another's records
MAX_SENDERS = 16
MAX_STEPS = 4 * PER_SENDER * MAX_SENDERS  # AES trials only; the one key derivation is per unlock
EXPIRE_SECONDS = 30 * 86400
_DEVICES = {'pc': 'PC', 'phone': 'Handy'}
_SCHEMES = ('envelope', 'bcrypt')
# A bcrypt salt as bcrypt itself writes it, with a cost that stays fast (a peer must not make a change hang).
_BCRYPT_SALT = re.compile(r'\$2[ab]\$(0[4-9]|1[0-4])\$[./A-Za-z0-9]{22}')

CHANGED_ELSEWHERE = (
    'Dein MyAI-Passwort wurde auf „{device}“ geändert. Gib das neue Passwort ein. Das alte gilt hier nicht mehr.'
)
NEWER_KNOWN = (
    'Dein MyAI-Passwort wurde auf „{device}“ geändert. Gib beim nächsten Mal das neue ein, dann gilt es auch hier.'
)
CONFLICT = (
    'Dein Passwort wurde auf zwei Geräten fast gleichzeitig geändert. Ändere es bitte noch einmal auf einem Gerät.'
)
ACCOUNT_ONLY = (
    'Dieses Gerät ist noch mit deinem früheren Passwort geschützt. Gib das frühere Passwort einmal ein. '
    'Danach öffnet dein jetziges Passwort MyAI auch hier.'
)
WRONG = 'MyAI-Passwort falsch. Versuch es noch einmal.'


# ---------------------------------------------------------------- small file helpers


def _write(path, data):
    temporary = path.with_name(path.name + '.tmp')
    temporary.unlink(missing_ok=True)
    backup_journal._write(temporary, data)
    temporary.replace(path)
    backup_journal._sync_dir(path.parent)


def _identity(raw):
    start = len(brain_key.MAGIC) + len(brain_key.VERSION)
    return raw[start : start + brain_key.ID_BYTES]


def _envelope(path):
    raw = path.read_bytes()
    if len(raw) != brain_key.ENVELOPE_BYTES:
        raise ValueError('damaged envelope')
    return raw


def _opens(path, password):
    """The database key if this envelope opens with the password, else None."""
    try:
        raw = _envelope(path)
        return brain_key.unwrap(raw, _identity(raw), password)
    except (OSError, ValueError, TypeError):
        return None


def device_name(kind):
    return _DEVICES.get(kind, 'einem anderen Gerät')


# ---------------------------------------------------------------- unlock salt and derived keys


def _auth_hash(directory):
    try:
        users = json.loads((directory / AUTH_FILE).read_text(encoding='utf-8')).get('users', {})
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(users, dict) or len(users) != 1:
        return None
    (user,) = users.values()
    value = user.get('password_hash') if isinstance(user, dict) else None
    return value if isinstance(value, str) else None


def unlock_info(directory):
    """This device's public unlock salt: what another device needs to address a change record here."""
    envelope = directory / KEY_FILE
    if envelope.exists():
        try:
            return {'scheme': 'envelope', 'salt': brain_key.envelope_salt(_envelope(envelope)).hex()}
        except (OSError, ValueError):
            return None
    stored = _auth_hash(directory)
    if stored and stored.startswith('$2') and len(stored) == 60:
        return {'scheme': 'bcrypt', 'salt': stored[:29]}
    return None


def valid_unlock(value):
    try:
        if not isinstance(value, dict) or set(value) != {'scheme', 'salt'} or value['scheme'] not in _SCHEMES:
            return False
        if value['scheme'] == 'envelope':
            return len(bytes.fromhex(value['salt'])) == brain_key.SALT_BYTES
        return isinstance(value['salt'], str) and _BCRYPT_SALT.fullmatch(value['salt']) is not None
    except (TypeError, ValueError):
        return False


def derive(unlock, password):
    """k(password) for a device with this unlock salt; raises ValueError for unusable input."""
    if unlock['scheme'] == 'envelope':
        return brain_key.password_kek(password, bytes.fromhex(unlock['salt']))
    return bcrypt.hashpw(password.encode('utf-8'), unlock['salt'].encode('ascii'))


def _record_key(k):
    return hashlib.sha256(_PURPOSE + k).digest()


# ---------------------------------------------------------------- change records


def _aad(record):
    fields = [record[name] for name in ('generation', 'account', 'sender', 'sender_device', 'target', 'scheme', 'salt')]
    return _PURPOSE + json.dumps(fields, separators=(',', ':')).encode('utf-8')


def make_record(account, generation, sender, sender_device, target, unlock, old_password, new_password):
    """The record for one target device. Contains k(old) for that device, never the old password."""
    record = {
        'generation': generation,
        'account': account,
        'sender': sender,
        'sender_device': sender_device,
        'target': target,
        'scheme': unlock['scheme'],
        'salt': unlock['salt'],
        'nonce': os.urandom(12).hex(),
    }
    sealed = AESGCM(_record_key(derive(unlock, new_password))).encrypt(
        bytes.fromhex(record['nonce']), derive(unlock, old_password), _aad(record)
    )
    return {**record, 'ct': sealed.hex()}


def open_record(record, k_new):
    """k(old) inside, if `k_new` is k(new password) for this record's target; else ValueError."""
    try:
        return AESGCM(_record_key(k_new)).decrypt(
            bytes.fromhex(record['nonce']), bytes.fromhex(record['ct']), _aad(record)
        )
    except (InvalidTag, ValueError):
        raise ValueError('record does not open') from None


def _pin(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def valid_record(value):
    """Shape only; a valid record is still just a hint."""
    try:
        return (
            isinstance(value, dict)
            and set(value)
            == {'generation', 'account', 'sender', 'sender_device', 'target', 'scheme', 'salt', 'nonce', 'ct'}
            and type(value['generation']) is int
            and 0 < value['generation'] < MAX_GENERATION
            and isinstance(value['account'], str)
            and 0 < len(value['account']) <= 100
            and _pin(value['sender'])
            and _pin(value['target'])
            and value['sender'] != value['target']
            and value['sender_device'] in _DEVICES
            and valid_unlock({'scheme': value['scheme'], 'salt': value['salt']})
            and len(bytes.fromhex(value['nonce'])) == 12
            and 17 <= len(bytes.fromhex(value['ct'])) <= 256
        )
    except (TypeError, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- state file


def load(directory):
    try:
        value = json.loads((directory / CHANGES_FILE).read_text(encoding='utf-8'))
    except (OSError, ValueError, AttributeError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    adopted = value.get('adopted')
    records = value.get('records')
    return {
        'adopted': adopted if type(adopted) is int and 0 <= adopted < MAX_GENERATION else 0,
        'adopted_from': value.get('adopted_from') if value.get('adopted_from') in _DEVICES else None,
        'adopted_by': value.get('adopted_by') if _pin(value.get('adopted_by')) else None,
        'records': [
            item
            for item in records
            if isinstance(item, dict)
            and valid_record(item.get('record'))
            and type(item.get('received')) in (int, float)
        ]
        if isinstance(records, list)
        else [],
        'pending': value.get('pending') if isinstance(value.get('pending'), dict) else None,
        'notice': value.get('notice') if isinstance(value.get('notice'), dict) else None,
        'conflict': value.get('conflict') if isinstance(value.get('conflict'), dict) else None,
    }


def save(directory, state):
    _write(directory / CHANGES_FILE, json.dumps(state, separators=(',', ':')).encode('utf-8'))


def _tidy(state, now):
    """Only hints above the adopted generation, younger than 30 days, a few per sending device."""
    live = [
        item
        for item in state['records']
        if item['record']['generation'] > state['adopted'] and now - item['received'] < EXPIRE_SECONDS
    ]
    by_sender = {}
    for item in sorted(live, key=lambda item: -item['record']['generation']):
        by_sender.setdefault(item['record']['sender'], []).append(item)
    senders = sorted(by_sender.values(), key=lambda items: -max(item['received'] for item in items))[:MAX_SENDERS]
    state['records'] = [item for items in senders for item in items[:PER_SENDER]]


def add_records(directory, records, *, account, own_pin, sender_pin, now=None):
    """Hints from one paired device of the account (the TLS-authenticated sender).

    Each sender fills only its own slots: one record per (generation, sender).
    Returns the records that fill a new slot. A record at this device's own
    generation from another device means two changes crossed: noted as conflict.
    """
    now = time.time() if now is None else now
    state = load(directory)
    added, changed = [], False
    for record in records:
        if (
            not valid_record(record)
            or record['account'] != account
            or record['sender'] != sender_pin
            or record['target'] != own_pin
        ):
            continue
        if record['generation'] <= state['adopted']:
            crossed = record['generation'] == state['adopted'] and state['adopted_by'] != sender_pin
            if crossed and state['adopted'] > 0 and state['conflict'] is None:
                state['conflict'] = {'generation': record['generation'], 'device': record['sender_device']}
                changed = True
            continue
        slot = [
            item
            for item in state['records']
            if item['record']['generation'] == record['generation'] and item['record']['sender'] == sender_pin
        ]
        if slot and slot[0]['record'] == record:
            continue
        for item in slot:
            state['records'].remove(item)
        state['records'].append({'record': record, 'received': now})
        if not slot:
            added.append(record)  # one notice per sending device and generation, even if it sends again
        changed = True
    if changed:
        _tidy(state, now)
        save(directory, state)
    kept = {item['record']['ct'] for item in state['records']}
    return [record for record in added if record['ct'] in kept]


def newer(directory):
    state = load(directory)
    return [item['record'] for item in state['records'] if item['record']['generation'] > state['adopted']]


def set_adopted(directory, generation, device=None):
    """A new device starts at the generation of the device it joined."""
    state = load(directory)
    if generation > state['adopted']:
        state['adopted'], state['adopted_from'], state['adopted_by'] = generation, device, None
        _tidy(state, time.time())
        save(directory, state)


def mark_changed(directory, generation):
    """This device changed its password to `generation` (after its records were made)."""
    state = load(directory)
    state['adopted'], state['adopted_from'], state['adopted_by'], state['conflict'] = generation, None, None, None
    _tidy(state, time.time())
    save(directory, state)


def find_chain(directory, typed):
    """k(current) reached from the typed password through this device's records, or None.

    Returns (record, k_current). One key derivation for the typed password,
    then at most MAX_STEPS AES trials.
    """
    unlock = unlock_info(directory)
    state = load(directory)
    if unlock is None:
        return None
    records = [
        record
        for record in newer(directory)
        if record['scheme'] == unlock['scheme'] and record['salt'] == unlock['salt']
    ]
    if not records:
        return None
    try:
        k_typed = derive(unlock, typed)
    except ValueError:
        return None
    opens = _current_check(directory, unlock)
    steps = [0]

    def walk(k, below):
        for record in sorted(records, key=lambda item: -item['generation']):
            if not state['adopted'] < record['generation'] < below or steps[0] >= MAX_STEPS:
                continue
            steps[0] += 1
            try:
                k_old = open_record(record, k)
            except ValueError:
                continue
            if opens(k_old):
                return k_old
            deeper = walk(k_old, record['generation'])
            if deeper is not None:
                return deeper
        return None

    for record in sorted(records, key=lambda item: -item['generation']):
        if steps[0] >= MAX_STEPS:
            break
        steps[0] += 1
        try:
            k_old = open_record(record, k_typed)
        except ValueError:
            continue
        current = k_old if opens(k_old) else walk(k_old, record['generation'])
        if current is not None:
            return record, current
    return None


def _current_check(directory, unlock):
    if unlock['scheme'] == 'envelope':
        raw = _envelope(directory / KEY_FILE)

        def opens(k):
            try:
                brain_key.unwrap_with_kek(raw, k)
                return True
            except ValueError:
                return False

        return opens
    stored = (_auth_hash(directory) or '').encode('ascii')
    return lambda k: bool(stored) and k == stored


# ---------------------------------------------------------------- envelope and auth.json


def replace_envelope(directory, new_raw):
    """New envelope in place; the old one stays as .prev until confirm_open()."""
    envelope, prev = directory / KEY_FILE, directory / PREV_FILE
    if not prev.exists():
        _write(prev, envelope.read_bytes())
    _write(envelope, new_raw)


def drop_prev(directory):
    (directory / PREV_FILE).unlink(missing_ok=True)
    backup_journal._sync_dir(directory)


def restore_prev(directory):
    prev = directory / PREV_FILE
    if prev.exists():
        prev.replace(directory / KEY_FILE)
        backup_journal._sync_dir(directory)


def rewrap(directory, old_password, new_password):
    """Same database key, new password; checked before it counts. Keeps .prev."""
    raw = _envelope(directory / KEY_FILE)
    identity = _identity(raw)
    database_key = brain_key.unwrap(raw, identity, old_password)
    _replace_checked(directory, identity, database_key, new_password)


def _replace_checked(directory, identity, database_key, new_password):
    replaced = brain_key.wrap(database_key, identity, new_password)
    if brain_key.unwrap(replaced, identity, new_password) != database_key:
        raise ValueError('rewrapped envelope does not open')
    replace_envelope(directory, replaced)


def keep_auth_previous(directory):
    path = directory / AUTH_FILE
    if path.exists() and not (directory / AUTH_PREV).exists():
        _write(directory / AUTH_PREV, path.read_bytes())


def account_password_matches(directory, password):
    stored = _auth_hash(directory)
    try:
        return bool(stored) and bcrypt.checkpw(password.encode('utf-8'), stored.encode('utf-8'))
    except ValueError:
        return False


def set_account_password(directory, password, *, keep_previous=False):
    """The account password in auth.json (one user only), written atomically. Before the server reads it."""
    path = directory / AUTH_FILE
    if not path.exists():
        return
    config = json.loads(path.read_bytes())
    users = config.get('users', {})
    if len(users) != 1:
        raise ValueError('not a single-account profile')
    if keep_previous:
        keep_auth_previous(directory)
    (user,) = users.values()
    user['password_hash'] = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
    _write(path, json.dumps(config, indent=2).encode('utf-8'))


# ---------------------------------------------------------------- adoption


def begin_adoption(directory, record, k_current, password):
    """Mark pending, then the new envelope (old one kept as .prev). auth.json follows in finish_adoption."""
    state = load(directory)
    state['pending'] = {
        'adopted': state['adopted'],
        'adopted_from': state['adopted_from'],
        'generation': record['generation'],
        'device': record['sender_device'],
        'sender': record['sender'],
    }
    save(directory, state)
    envelope = directory / KEY_FILE
    if envelope.exists():
        raw = _envelope(envelope)
        database_key = brain_key.unwrap_with_kek(raw, k_current)
        _replace_checked(directory, _identity(raw), database_key, password)


def finish_adoption(directory, password, set_hash=None):
    """auth.json for the new password (old kept as auth.json.prev), then the generation. Idempotent."""
    state = load(directory)
    pending = state['pending']
    if pending is None:
        return False
    keep_auth_previous(directory)
    if set_hash is not None:
        set_hash(password)
    elif not account_password_matches(directory, password):
        set_account_password(directory, password)
    state['adopted'], state['adopted_from'] = pending['generation'], pending.get('device')
    state['adopted_by'] = pending.get('sender') if _pin(pending.get('sender')) else None
    state['notice'] = {'generation': pending['generation'], 'device': pending.get('device')}
    _tidy(state, time.time())
    save(directory, state)
    return True


def _envelope_changed(directory):
    try:
        return (directory / PREV_FILE).read_bytes() != (directory / KEY_FILE).read_bytes()
    except OSError:
        return False


def _resume_pending(directory, state, password):
    """After a crash: finish only if the new envelope really replaced the old one, else forget it."""
    pending = state['pending']
    protected = (directory / KEY_FILE).exists()
    done = type(pending.get('generation')) is int and (_envelope_changed(directory) if protected else False)
    if done:
        finish_adoption(directory, password)
    else:
        state['pending'] = None
        save(directory, state)


def confirm_open(directory):
    """The database really opened with the current envelope: the previous ones can go."""
    drop_prev(directory)
    (directory / AUTH_PREV).unlink(missing_ok=True)
    state = load(directory)
    if state['pending'] is not None:
        state['pending'] = None
        save(directory, state)


def rollback(directory):
    """Back to the envelope and auth.json before an unconfirmed change."""
    restore_prev(directory)
    if (directory / AUTH_PREV).exists():
        (directory / AUTH_PREV).replace(directory / AUTH_FILE)
        backup_journal._sync_dir(directory)
    state = load(directory)
    if state['pending'] is not None:
        state['adopted'] = state['pending'].get('adopted', state['adopted'])
        state['adopted_from'] = state['pending'].get('adopted_from')
        state['pending'] = state['notice'] = None
        save(directory, state)


# ---------------------------------------------------------------- unlock decision


def prepare_unlock(directory, password):
    """Decide what the typed password means before the protected profile opens.

    Returns 'ok', 'ok-newer' (opens; a newer password from another device is
    known but not yet typed here), 'changed' (the newer password: adopted now),
    'old' (no longer opens: the password was changed and adopted here),
    'account-only' (the account password, but this profile still has an older
    one) or 'wrong'. The device's own password always opens until a record was
    adopted.
    """
    envelope = directory / KEY_FILE
    if not envelope.exists():
        return 'ok'  # An unfinished first setup: the normal unlock decides.
    state = load(directory)
    if _opens(envelope, password) is not None:
        if state['pending'] is not None:
            _resume_pending(directory, state, password)
        return 'ok-newer' if newer(directory) else 'ok'
    found = find_chain(directory, password)
    if found is not None:
        record, k_current = found
        begin_adoption(directory, record, k_current, password)
        finish_adoption(directory, password)
        return 'changed'
    if _opens(directory / PREV_FILE, password) is not None:
        rollback(directory)  # A change or adoption that did not finish: the earlier password still holds.
        return 'ok'
    if account_password_matches(directory, password):
        return 'account-only'
    return 'old' if state['adopted_from'] else 'wrong'


def profile_password_opens(directory, password):
    """Only a check: whether this is the password of this device's profile (current or unfinished change)."""
    return any(_opens(directory / name, password) is not None for name in (KEY_FILE, PREV_FILE))


def adopt_account_password(directory, profile_password, account_password):
    """Profile and account password differed (before U7): from now on the account password opens it."""
    rewrap(directory, profile_password, account_password)


def message(outcome, directory=None):
    state = load(directory) if directory is not None else {'adopted_from': None}
    device = device_name(state['adopted_from'])
    if outcome == 'old':
        return 'MyAI-Passwort falsch. ' + CHANGED_ELSEWHERE.format(device=device)
    return {'account-only': ACCOUNT_ONLY, 'wrong': WRONG}.get(outcome)


def newer_notice(directory):
    """One plain sentence while a newer password from another device is known, or two changes crossed."""
    state = load(directory)
    if state['conflict'] is not None:
        return CONFLICT
    records = newer(directory)
    if not records:
        return None
    return NEWER_KNOWN.format(device=device_name(max(records, key=lambda r: r['generation'])['sender_device']))
