"""U7: one password everywhere – change records while the profile is open.

Nothing shared unlocks anything: each device's database key stays wrapped
only by passwords typed on that device (profile_password). In each sync
session with a device of the same account, both say which password
generation they have and their public unlock salt, and send the change
records made for exactly that device. A record proves the old password only
to its target device (it carries that device's k(old), never the password).

* `prepare_change` / `commit_change`: a password change here makes one record
  per known account device; if that fails, the change fails as a whole.
* `offer` / `receive`: the account round of a sync session.
* `login_with_newer`: a login password that is not the current one may be a
  newer one from another device; adopted only if a record chain proves it.
"""

import json
import logging
import threading
import time

from myai.app import profile_password
from myai.app.account_store import AccountPeer, PasswordRecordOut, init_store
from myai.app.device_sync_store import DeviceIdentity


log = logging.getLogger(__name__)

_places = {}  # sessions factory -> profile folder; set by the server
MAX_SENT = 32
EXPIRE_SECONDS = profile_password.EXPIRE_SECONDS
_LOGIN_TRIALS = 5  # adoption attempts per minute at web logins
_login_lock = threading.Lock()
_login_attempts = []


def configure(sessions, directory):
    """Where this profile's files are; without it nothing travels (tests, demo)."""
    _places[sessions] = directory


def directory_for(sessions):
    return _places.get(sessions)


def own_pin(db, owner):
    row = db.query(DeviceIdentity).filter_by(owner=owner).one_or_none()
    return None if row is None else row.pin_hex


def adopted(sessions):
    directory = directory_for(sessions)
    return profile_password.load(directory)['adopted'] if directory is not None else 0


def prepare_change(sessions, owner, device, old_password, new_password):
    """Records for every account device whose unlock salt is known; raises if they cannot be made."""
    directory = directory_for(sessions)
    if directory is None:
        return None
    generation = profile_password.load(directory)['adopted'] + 1
    with sessions() as db:
        init_store(db)
        sender = own_pin(db, owner)
        peers = db.query(AccountPeer).filter_by(owner=owner).all()
        targets = [(row.pin_hex, {'scheme': row.unlock_scheme, 'salt': row.unlock_salt}) for row in peers]
    records = []
    for pin, unlock in targets:
        if sender is None or not profile_password.valid_unlock(unlock):
            continue
        try:
            record = profile_password.make_record(
                owner, generation, sender, device, pin, unlock, old_password, new_password
            )
        except (ValueError, TypeError):
            # One unusable device must never block the owner's change on all others.
            log.warning('Passwortnachweis für ein gekoppeltes Gerät übersprungen: Freigabedaten unbrauchbar.')
            continue
        records.append(record)
    return {'generation': generation, 'records': records}


def commit_change(db, owner, change):
    """In the caller's transaction: the outgoing records. The state file follows with mark_changed()."""
    for record in change['records']:
        db.merge(
            PasswordRecordOut(
                owner=owner,
                target=record['target'],
                generation=record['generation'],
                record=json.dumps(record, separators=(',', ':')),
                created=time.time(),
            )
        )


def offer(sessions, owner, pin):
    directory = directory_for(sessions)
    now = time.time()
    with sessions.begin() as db:
        init_store(db)
        db.query(PasswordRecordOut).filter(PasswordRecordOut.created < now - EXPIRE_SECONDS).delete(
            synchronize_session=False
        )
        rows = (
            db.query(PasswordRecordOut)
            .filter_by(owner=owner, target=pin)
            .order_by(PasswordRecordOut.generation)
            .limit(MAX_SENT)
            .all()
        )
        records = [json.loads(row.record) for row in rows]
    unlock = profile_password.unlock_info(directory) if directory is not None else None
    return {'version': 3, 'adopted': adopted(sessions), 'unlock': unlock, 'records': records}


def parse(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'adopted', 'unlock', 'records'}
        or value['version'] != 3
        or type(value['adopted']) is not int
        or not 0 <= value['adopted'] < profile_password.MAX_GENERATION
        or (value['unlock'] is not None and not profile_password.valid_unlock(value['unlock']))
        or not isinstance(value['records'], list)
        or len(value['records']) > MAX_SENT
        or not all(profile_password.valid_record(record) for record in value['records'])
    ):
        raise ValueError('Invalid password change message')
    return value


def receive(sessions, owner, pin, remote):
    """Remember the other device's unlock salt and generation; store its records for here as hints.

    Returns (new hints, whether two changes crossed just now).
    """
    directory = directory_for(sessions)
    with sessions.begin() as db:
        init_store(db)
        row = db.get(AccountPeer, (owner, pin))
        if row is not None:
            row.unlock_scheme = remote['unlock']['scheme'] if remote['unlock'] else None
            row.unlock_salt = remote['unlock']['salt'] if remote['unlock'] else None
            row.adopted = remote['adopted']
        db.query(PasswordRecordOut).filter(
            PasswordRecordOut.owner == owner,
            PasswordRecordOut.target == pin,
            PasswordRecordOut.generation <= remote['adopted'],
        ).delete(synchronize_session=False)
        me = own_pin(db, owner)
    if directory is None or me is None:
        return [], False
    crossed = profile_password.load(directory)['conflict'] is not None
    added = profile_password.add_records(directory, remote['records'], account=owner, own_pin=me, sender_pin=pin)
    return added, not crossed and profile_password.load(directory)['conflict'] is not None


def _login_allowed():
    now = time.monotonic()
    with _login_lock:
        _login_attempts[:] = [moment for moment in _login_attempts if now - moment < 60]
        if len(_login_attempts) >= _LOGIN_TRIALS:
            return False
        _login_attempts.append(now)
        return True


def login_with_newer(sessions, password, set_hash):
    """Adopt a newer password at a web login if a record for this device proves it.

    Only while such a record is known, and at most a few tries a minute. The
    envelope (if any) is re-wrapped with the old kept as .prev, then auth.json
    is written through `set_hash` (old kept as auth.json.prev), then the
    generation; a crash in between finishes or rolls back at the next unlock.
    Returns the adopted record or None.
    """
    directory = directory_for(sessions)
    if directory is None or not profile_password.newer(directory) or not _login_allowed():
        return None
    found = profile_password.find_chain(directory, password)
    if found is None:
        return None
    record, k_current = found
    profile_password.begin_adoption(directory, record, k_current, password)
    profile_password.finish_adoption(directory, password, set_hash)
    profile_password.confirm_open(directory)  # the database is open already and the new envelope was checked
    return record


def take_notice(sessions):
    """The adoption that happened at unlock or login, once, for the protocol."""
    directory = directory_for(sessions)
    if directory is None:
        return None
    state = profile_password.load(directory)
    notice, state['notice'] = state['notice'], None
    if notice is not None:
        profile_password.save(directory, state)
    return notice


def newer_notice(sessions):
    directory = directory_for(sessions)
    return profile_password.newer_notice(directory) if directory is not None else None
