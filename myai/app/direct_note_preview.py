"""Read-only, explicitly paired mTLS note comparison building blocks.

This module does not discover devices, store trust, open listeners, authenticate
app users, or apply changes. The caller must authenticate the local owner and
obtain each exact peer certificate fingerprint through an independently verified
pairing ceremony before calling exchange(). TLS contexts must verify peer certs.
Only note IDs and SHA-256 digests cross the connection, not note contents.
A digest is still sensitive metadata and is sent only to the confirmed peer.
"""

import hashlib
import hmac
import json
import ssl
import struct
from datetime import datetime

from sqlalchemy import inspect

VERSION = 1
MAX_FRAME = 1024 * 1024
MAX_NOTES = 10000
NOTE_FIELDS = frozenset(
    {
        'id',
        'owner',
        'created_at',
        'updated_at',
        'title',
        'content',
        'items',
        'note_type',
        'color',
        'label',
        'pinned',
        'archived',
        'due_date',
        'source',
        'session_id',
        'sort_order',
        'image_url',
        'repeat',
        'board_status',
        'ai_classification',
        'ai_content_hash',
        'agent_session_id',
        'project_id',
    }
)
# Added later: hashed only while set, so older comparisons stay equal.
_OPTIONAL_FIELDS = frozenset({'project_id'})


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 256


def snapshot(session, note_model, *, owner):
    """Hash exactly the selected owner's current notes; never write to the DB.

    The schema is pinned so additions cannot silently disappear from comparisons.
    Owner is excluded from the digest, allowing different local account names. The
    caller is responsible for confirming which local account to pair on each side.
    """
    if not _identifier(owner):
        raise ValueError('Invalid owner')
    attrs = {prop.key for prop in inspect(note_model).column_attrs}
    if attrs != NOTE_FIELDS:
        raise ValueError('Unsupported note schema')
    with session.no_autoflush:
        rows = session.query(note_model).filter(note_model.owner == owner).limit(MAX_NOTES + 1).all()
    if len(rows) > MAX_NOTES:
        raise ValueError('Too many notes')
    result = {}
    for row in rows:
        if not _identifier(row.id) or row.id in result or row.owner != owner:
            raise ValueError('Invalid note')
        values = {}
        for name in sorted(NOTE_FIELDS - {'owner'}):
            value = getattr(row, name)
            if value is None and name in _OPTIONAL_FIELDS:
                continue
            values[name] = value.isoformat() if isinstance(value, datetime) else value
        try:
            data = json.dumps(
                values, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')
            ).encode('utf-8')
        except (TypeError, ValueError, RecursionError):
            raise ValueError('Invalid note values') from None
        result[row.id] = hashlib.sha256(data).hexdigest()
    return result


def _validate_snapshot(value):
    if not isinstance(value, dict) or len(value) > MAX_NOTES:
        raise ValueError('Invalid snapshot')
    for key, digest in value.items():
        if (
            not _identifier(key)
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in '0123456789abcdef' for c in digest)
        ):
            raise ValueError('Invalid snapshot')


def preview(local, remote):
    """No known common base: differences are possible conflicts, never winners."""
    _validate_snapshot(local)
    _validate_snapshot(remote)
    return [
        {'id': key, 'status': 'already_equal' if local.get(key) == remote.get(key) else 'needs_common_base'}
        for key in sorted(local.keys() | remote.keys())
    ]


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def _read_exact(conn, length):
    data = bytearray()
    while len(data) < length:
        part = conn.recv(length - len(data))
        if not part:
            raise ValueError('Truncated frame')
        data.extend(part)
    return bytes(data)


def _receive_message(conn, max_frame=MAX_FRAME):
    size = struct.unpack('!I', _read_exact(conn, 4))[0]
    if not 0 < size <= max_frame:
        raise ValueError('Invalid frame size')
    try:
        value = json.loads(
            _read_exact(conn, size).decode('utf-8'),
            object_pairs_hook=_unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Invalid constant')),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('Invalid frame') from None
    return value


def _note_message(value):
    if (
        not isinstance(value, dict)
        or set(value) != {'version', 'notes'}
        or type(value['version']) is not int
        or value['version'] != VERSION
    ):
        raise ValueError('Unsupported message')
    _validate_snapshot(value['notes'])
    return value['notes']


def _receive(conn):
    return _note_message(_receive_message(conn))


def frame_message(message, max_frame=MAX_FRAME):
    payload = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    if len(payload) > max_frame:
        raise ValueError('Invalid frame size')
    return struct.pack('!I', len(payload)) + payload


def exchange_message(conn, *, peer_fingerprint, message, parse, initiator, check_access=None, max_frame=MAX_FRAME):
    """Exchange one bounded message with the independently confirmed TLS peer."""
    if (
        not isinstance(conn, ssl.SSLSocket)
        or conn.context.verify_mode != ssl.CERT_REQUIRED
        or not isinstance(peer_fingerprint, bytes)
        or len(peer_fingerprint) != 32
        or type(initiator) is not bool
    ):
        raise ValueError('Verified TLS and confirmed peer required')
    cert = conn.getpeercert(binary_form=True)
    if not cert or not hmac.compare_digest(hashlib.sha256(cert).digest(), peer_fingerprint):
        raise ValueError('Unpaired peer')
    frame = frame_message(message, max_frame)
    if initiator:
        if check_access is not None:
            check_access()
        conn.sendall(frame)
        remote = parse(_receive_message(conn, max_frame))
        if check_access is not None:
            check_access()
    else:
        remote = parse(_receive_message(conn, max_frame))
        if check_access is not None:
            check_access()
        conn.sendall(frame)
    return remote


def exchange(conn, *, peer_fingerprint, local, initiator, check_access=None):
    """Compare note metadata over an already mutually verified TLS socket."""
    _validate_snapshot(local)
    remote = exchange_message(
        conn,
        peer_fingerprint=peer_fingerprint,
        message={'version': VERSION, 'notes': local},
        parse=_note_message,
        initiator=initiator,
        check_access=check_access,
    )
    return preview(local, remote)
