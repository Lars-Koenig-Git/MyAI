"""Local, profile-bound device identities and agreed peer hashes.

Call init_store on the current database connection before using the store. All
operations belong to the caller's transaction. Competing inserts can raise an
IntegrityError at flush; the caller must roll back and retry or report conflict.
"""

import json
import re

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from sqlalchemy import Column, Integer, String, Text, inspect

from myai.app import tailnet
from myai.base.database import Base, EncryptedText


class DeviceIdentity(Base):
    __tablename__ = 'myai_device_sync_identity'
    owner = Column(String, primary_key=True)
    certificate = Column(Text, nullable=False)
    private_key = Column(EncryptedText, nullable=False)
    pin_hex = Column(String(64), nullable=False)


class DevicePeer(Base):
    __tablename__ = 'myai_device_sync_peer'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    certificate = Column(Text, nullable=False)
    baseline_json = Column(Text, nullable=False)
    pending_json = Column(Text, nullable=True)
    choices_json = Column(Text, nullable=True)
    role = Column(String, nullable=False)
    host = Column(String, nullable=False)
    port = Column(Integer, nullable=False)
    revision = Column(Integer, nullable=False)


class DeviceAway(Base):
    """The paired device's address in Tailscale, kept beside its home address and never in place of it."""

    __tablename__ = 'myai_device_sync_away'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    host = Column(String, nullable=False)
    # „<own address> <its address>“ of the last checked connection through Tailscale; either one new: unproven.
    proven = Column(String, nullable=True)


class DeviceChatBase(Base):
    """N1 a: the small settings of a chat (name, project, mark, trash …) in a state both devices agreed on, under the
    hash of that state. A chat both devices changed is joined setting by setting against them (device_chat_merge),
    however large its conversation. Rows exist only for the agreed and the staged hash of a chat."""

    __tablename__ = 'myai_device_sync_chat_base'
    owner = Column(String, primary_key=True)
    pin_hex = Column(String(64), primary_key=True)
    chat_id = Column(String, primary_key=True)
    digest = Column(String(64), primary_key=True)
    settings_json = Column(Text, nullable=False)


def init_store(db):
    from myai.app import account_store

    DeviceIdentity.__table__.create(db.connection(), checkfirst=True)
    DevicePeer.__table__.create(db.connection(), checkfirst=True)
    # N1 a: an older database gets the table of agreed chat settings; it fills with the next sync.
    DeviceChatBase.__table__.create(db.connection(), checkfirst=True)
    DeviceAway.__table__.create(db.connection(), checkfirst=True)
    account_store.init_store(db)  # U7: which paired devices belong to the same account


def _owner(owner):
    if not isinstance(owner, str) or not owner or len(owner) > 256:
        raise ValueError('invalid owner')


def _pin(pin):
    if isinstance(pin, bytes):
        pin = pin.hex()
    if not isinstance(pin, str) or not re.fullmatch('[0-9a-f]{64}', pin):
        raise ValueError('invalid pin')
    return pin


def _certificate(pem, pin):
    if not isinstance(pem, str) or len(pem) > 16384:
        raise ValueError('invalid certificate')
    try:
        cert = x509.load_pem_x509_certificate(pem.encode('ascii'))
    except (ValueError, UnicodeError):
        raise ValueError('invalid certificate') from None
    if cert.fingerprint(hashes.SHA256()).hex() != _pin(pin):
        raise ValueError('certificate pin mismatch')
    return cert


def _validated_identity(cert_pem, key, pin):
    pin = _pin(pin)
    cert = _certificate(cert_pem, pin)
    if not isinstance(key, bytes) or len(key) > 16384:
        raise ValueError('invalid private key')
    try:
        private = serialization.load_pem_private_key(key, password=None)
        public = private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        expected = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        key.decode('ascii')
    except (ValueError, TypeError, UnicodeError):
        raise ValueError('invalid private key') from None
    if public != expected:
        raise ValueError('identity key mismatch')
    return cert_pem, key, bytes.fromhex(pin)


def get_identity(db, owner, factory):
    _owner(owner)
    db.flush()
    row = db.query(DeviceIdentity).filter_by(owner=owner).populate_existing().one_or_none()
    if row is None:
        cert, key, pin = _validated_identity(*factory())
        db.add(DeviceIdentity(owner=owner, certificate=cert, private_key=key.decode('ascii'), pin_hex=pin.hex()))
        return cert, key, pin
    return _validated_identity(row.certificate, row.private_key.encode('ascii'), row.pin_hex)


def _baseline(value):
    if not isinstance(value, dict) or len(value) > 130000:
        raise ValueError('invalid baseline')
    rows = []
    for key, digest in value.items():
        if (
            not isinstance(key, tuple)
            or len(key) != 2
            or key[0]
            not in (
                'note',
                'calendar',
                'chat',
                'project',
                'document',
                'memory',
                'preference',
                'gallery',
                'gallery_album',
                'skill',
                'work',
                'contact',
                'calendar_catalog',
            )
            or not isinstance(key[1], str)
            or not key[1]
            or len(key[1]) > 256
        ):
            raise ValueError('invalid baseline identity')
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
            raise ValueError('invalid baseline digest')
        rows.append([key[0], key[1], digest])
    return json.dumps(sorted(rows), ensure_ascii=False, separators=(',', ':'))


def _decode_baseline(encoded):
    try:
        entries = json.loads(encoded)
        if not isinstance(entries, list):
            raise ValueError()
        result = {}
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != 3 or (entry[0], entry[1]) in result:
                raise ValueError()
            result[(entry[0], entry[1])] = entry[2]
        _baseline(result)
        return result
    except (ValueError, TypeError):
        raise ValueError('invalid stored baseline') from None


def _unpack(row):
    result = _decode_baseline(row.baseline_json)
    pending = None if row.pending_json is None else _decode_baseline(row.pending_json)
    choices = {} if row.choices_json is None else _decode_baseline(row.choices_json)
    _choices(choices)
    _certificate(row.certificate, row.pin_hex)
    return {
        'certificate': row.certificate,
        'pin_hex': row.pin_hex,
        'baseline': result,
        'pending': pending,
        'choices': choices,
        'role': row.role,
        'host': row.host,
        'port': row.port,
        'revision': row.revision,
    }


def read_peer(db, owner, pin_hex):
    _owner(owner)
    pin_hex = _pin(pin_hex)
    db.flush()
    row = db.query(DevicePeer).filter_by(owner=owner, pin_hex=pin_hex).populate_existing().one_or_none()
    return None if row is None else _unpack(row)


def list_peers(db, owner):
    _owner(owner)
    db.flush()
    return [
        _unpack(row)
        for row in db.query(DevicePeer).filter_by(owner=owner).populate_existing().order_by(DevicePeer.pin_hex).all()
    ]


def _choices(value):
    encoded = _baseline(value)
    # A calendar removal can relate the events from both 10,000-event snapshots.
    if len(value) > 20024 or any(
        key[0] not in ('note', 'calendar', 'contact', 'calendar_catalog', 'document') or token is None
        for key, token in value.items()
    ):
        raise ValueError('invalid conflict choices')
    return encoded if value else None


def save_peer(db, owner, peer_cert, pin_hex, baseline, *, expected, role, host, port, pending=None, choices=None):
    _owner(owner)
    pin_hex = _pin(pin_hex)
    _certificate(peer_cert, pin_hex)
    packed = _baseline(baseline)
    packed_pending = None if pending is None else _baseline(pending)
    packed_choices = _choices(choices if choices is not None else (expected or {}).get('choices', {}))
    if (
        role not in ('listen', 'connect')
        or not isinstance(host, str)
        or not host
        or len(host) > 255
        or any(ord(c) < 33 for c in host)
    ):
        raise ValueError('invalid peer address')
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('invalid peer port')
    previous = read_peer(db, owner, pin_hex)
    if previous != expected:
        raise ValueError('peer configuration changed')
    if previous is None:
        row = DevicePeer(
            owner=owner,
            pin_hex=pin_hex,
            certificate=peer_cert,
            baseline_json=packed,
            pending_json=packed_pending,
            choices_json=packed_choices,
            role=role,
            host=host,
            port=port,
            revision=1,
        )
        db.add(row)
        return _unpack(row)
    values = {
        'certificate': peer_cert,
        'baseline_json': packed,
        'pending_json': packed_pending,
        'choices_json': packed_choices,
        'role': role,
        'host': host,
        'port': port,
        'revision': previous['revision'] + 1,
    }
    changed = (
        db.query(DevicePeer)
        .filter_by(owner=owner, pin_hex=pin_hex, revision=previous['revision'])
        .update(values, synchronize_session=False)
    )
    if changed != 1:
        raise ValueError('peer configuration changed')
    return read_peer(db, owner, pin_hex)


def remove_peer(db, owner, pin_hex, *, expected):
    previous = read_peer(db, owner, pin_hex)
    if previous is None or previous != expected:
        return False
    changed = (
        db.query(DevicePeer)
        .filter_by(owner=owner, pin_hex=_pin(pin_hex), revision=previous['revision'])
        .delete(synchronize_session=False)
    )
    if changed == 1 and _has_chat_bases(db):
        db.query(DeviceChatBase).filter_by(owner=owner, pin_hex=_pin(pin_hex)).delete(synchronize_session=False)
    if changed == 1:
        db.query(DeviceAway).filter_by(owner=owner, pin_hex=_pin(pin_hex)).delete(synchronize_session=False)
    return changed == 1


def _away_row(db, owner, pin_hex):
    _owner(owner)
    return db.query(DeviceAway).filter_by(owner=owner, pin_hex=_pin(pin_hex)).populate_existing().one_or_none()


def read_away(db, owner, pin_hex):
    row = _away_row(db, owner, pin_hex)
    return None if row is None else tailnet.address(row.host)


def read_away_proof(db, owner, pin_hex):
    row = _away_row(db, owner, pin_hex)
    return None if row is None else row.proven


def prove_away(db, owner, pin_hex, mine, theirs):
    """A checked connection went between these two Tailscale addresses. Writes only what changed."""
    row = _away_row(db, owner, pin_hex)
    if row is not None and row.host == theirs and row.proven != f'{mine} {theirs}':
        row.proven = f'{mine} {theirs}'


def remember_away(db, owner, pin_hex, host):
    """Writes only what changed: going home and away again never writes."""
    if tailnet.address(host) != host:
        raise ValueError('invalid away address')
    if read_away(db, owner, pin_hex) != host:
        db.merge(DeviceAway(owner=owner, pin_hex=_pin(pin_hex), host=host))


def _has_chat_bases(db):
    return inspect(db.connection()).has_table(DeviceChatBase.__tablename__)


def forget_chat_bases(db, chat_id):
    """A chat deleted for good: its stored settings (with its name) go at once, for every paired device."""
    if _has_chat_bases(db):
        db.query(DeviceChatBase).filter_by(chat_id=chat_id).delete(synchronize_session=False)


def read_chat_bases(db, owner, pin_hex):
    """{(chat id, hash): settings} of the states this device agreed on with that peer."""
    _owner(owner)
    if not _has_chat_bases(db):
        return {}
    found = {}
    for row in db.query(DeviceChatBase).filter_by(owner=owner, pin_hex=_pin(pin_hex)):
        try:
            settings = json.loads(row.settings_json)
        except ValueError:
            continue
        if isinstance(settings, dict):
            found[(row.chat_id, row.digest)] = settings
    return found


def remember_chat_bases(db, owner, pin_hex, kept, new):
    """Keep the rows whose (chat id, hash) is in ``kept`` and add ``new`` {(chat id, hash): settings}."""
    _owner(owner)
    pin = _pin(pin_hex)
    if not _has_chat_bases(db):
        return
    stored = {
        (chat_id, value)
        for chat_id, value in db.query(DeviceChatBase.chat_id, DeviceChatBase.digest).filter_by(
            owner=owner, pin_hex=pin
        )
    }
    for chat_id, value in stored - set(kept):
        db.query(DeviceChatBase).filter_by(owner=owner, pin_hex=pin, chat_id=chat_id, digest=value).delete(
            synchronize_session=False
        )
    for (chat_id, value), settings in new.items():
        if (chat_id, value) not in stored:
            db.add(
                DeviceChatBase(
                    owner=owner,
                    pin_hex=pin,
                    chat_id=chat_id,
                    digest=value,
                    settings_json=json.dumps(settings, ensure_ascii=False, sort_keys=True),
                )
            )
