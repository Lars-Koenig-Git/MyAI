"""U7: what this device keeps about its account, inside the profile database.

* AccountVerifier: salt and w = scrypt(password, salt) for the one account, so
  another device can join with the password (account_join). w is as sensitive
  as a password hash: it is stored encrypted like API keys (EncryptedText), and
  protected profiles keep the whole database in SQLCipher. `password_ref` says
  which stored password hash it was made for, so a changed password makes it
  stale instead of wrong.
* AccountPeer: paired devices that joined with the account password. Only
  they receive keys without a click.
* AccountKeyState: per account device and key name, a digest of the key that
  device is known to hold, so a key is sent again only after it changed. The
  digest is stored encrypted like the keys themselves.
* JoinLockout: wrong join passwords on this device, so a restart does not
  reset the count (account_join.Lockout).
"""

import hashlib
import hmac
from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, Float, Integer, String, Text

from myai.base.database import Base, EncryptedText


class AccountVerifier(Base):
    __tablename__ = 'myai_account_verifier'
    owner = Column(String, primary_key=True)
    salt_hex = Column(String(32), nullable=False)
    secret = Column(EncryptedText, nullable=False)
    password_ref = Column(String(64), nullable=False)


class AccountPeer(Base):
    __tablename__ = 'myai_account_peer'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    joined_at = Column(DateTime, nullable=False)
    kind = Column(String(16), nullable=True)  # what the device said it is: 'pc' or 'phone'
    confirmed_at = Column(DateTime, nullable=True)  # first authenticated sync session after the join
    unlock_scheme = Column(String(16), nullable=True)  # its public unlock salt, for change records to it
    unlock_salt = Column(String(64), nullable=True)
    adopted = Column(Integer, nullable=True)  # the password generation it said it has


class AccountKeyState(Base):
    __tablename__ = 'myai_account_key_state'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    name = Column(String(64), primary_key=True)
    digest = Column(EncryptedText, nullable=False)


class PasswordRecordOut(Base):
    """A password change record made here for one account device, sent until that device has it."""

    __tablename__ = 'myai_password_record_out'
    owner = Column(String, primary_key=True)
    target = Column(String(64), primary_key=True)
    generation = Column(Integer, primary_key=True)
    record = Column(Text, nullable=False)
    created = Column(Float, nullable=False)


class JoinLockout(Base):
    __tablename__ = 'myai_join_lockout'
    id = Column(Integer, primary_key=True)
    failures = Column(Integer, nullable=False, default=0)
    last = Column(Float, nullable=False, default=0.0)
    off = Column(Boolean, nullable=False, default=False)


def init_store(db):
    for table in (AccountVerifier, AccountPeer, AccountKeyState, PasswordRecordOut, JoinLockout):
        table.__table__.create(db.connection(), checkfirst=True)


def password_ref(password_hash):
    return hashlib.sha256(password_hash.encode('utf-8')).hexdigest()


def save_verifier(db, owner, password_hash, verifier):
    """Keep ``verifier`` (salt, w from ``account_join.new_verifier``) for the password with this hash. Computing it
    takes seconds (scrypt): the caller does that outside the backup gate, ``current_verifier`` tells whether it must."""
    salt, secret = verifier
    row = db.get(AccountVerifier, owner)
    if row is None:
        row = AccountVerifier(owner=owner)
        db.add(row)
    row.salt_hex, row.secret, row.password_ref = salt.hex(), secret.hex(), password_ref(password_hash)


def current_verifier(db, owner, password_hash):
    """(salt, w) if the verifier belongs to the current password, else None."""
    row = db.get(AccountVerifier, owner)
    if row is None or not hmac.compare_digest(row.password_ref, password_ref(password_hash)):
        return None
    return bytes.fromhex(row.salt_hex), bytes.fromhex(row.secret)


def mark_account_peer(db, owner, pin, kind=None):
    if db.get(AccountPeer, (owner, pin)) is None:
        db.add(AccountPeer(owner=owner, pin_hex=pin, kind=kind, joined_at=datetime.now(UTC).replace(tzinfo=None)))


def is_account_peer(db, owner, pin):
    return db.get(AccountPeer, (owner, pin)) is not None


def account_peers(db, owner):
    return {row.pin_hex: row.kind for row in db.query(AccountPeer).filter_by(owner=owner)}


def forget_peer(db, owner, pin):
    db.query(AccountKeyState).filter_by(owner=owner, pin_hex=pin).delete(synchronize_session=False)
    db.query(AccountPeer).filter_by(owner=owner, pin_hex=pin).delete(synchronize_session=False)


def key_digest(pin, name, key):
    """Never the key: a digest bound to one device and one key name."""
    return hashlib.sha256(
        b'MyAI account key v1\0' + bytes.fromhex(pin) + name.encode() + b'\0' + key.encode()
    ).hexdigest()


def delivered(db, owner, pin):
    return {row.name: row.digest for row in db.query(AccountKeyState).filter_by(owner=owner, pin_hex=pin)}


def set_delivered(db, owner, pin, name, key):
    row = db.get(AccountKeyState, (owner, pin, name))
    if row is None:
        db.add(AccountKeyState(owner=owner, pin_hex=pin, name=name, digest=key_digest(pin, name, key)))
    else:
        row.digest = key_digest(pin, name, key)


def confirm_peer(db, owner, pin):
    row = db.get(AccountPeer, (owner, pin))
    if row is not None and row.confirmed_at is None:
        row.confirmed_at = datetime.now(UTC).replace(tzinfo=None)


def unconfirmed_before(db, owner, cutoff):
    """Account devices that never completed a sync session since they joined before `cutoff`."""
    rows = db.query(AccountPeer).filter(
        AccountPeer.owner == owner, AccountPeer.confirmed_at.is_(None), AccountPeer.joined_at < cutoff
    )
    return [row.pin_hex for row in rows]


def load_lockout(db):
    row = db.get(JoinLockout, 1)
    return (
        {'failures': 0, 'last': 0.0, 'off': False}
        if row is None
        else {'failures': row.failures, 'last': row.last, 'off': row.off}
    )


def save_lockout(db, state):
    row = db.get(JoinLockout, 1)
    if row is None:
        row = JoinLockout(id=1)
        db.add(row)
    row.failures, row.last, row.off = state['failures'], state['last'], state['off']
