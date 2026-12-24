"""Local address-book records with stable IDs and owner-bound changes."""

import json
import re

from myai.base.database import Contact
from sqlalchemy import or_


_FIELDS = {'name', 'emails', 'phones', 'address'}


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', value) is not None


def normalize(record):
    if (
        not isinstance(record, dict)
        or set(record) != {'kind', 'id', 'values'}
        or record['kind'] != 'contact'
        or not _identifier(record['id'])
    ):
        raise ValueError('Invalid contact identity')
    values = record['values']
    if not isinstance(values, dict) or set(values) != _FIELDS:
        raise ValueError('Invalid contact fields')
    values = dict(values)
    for key, limit in (('name', 500), ('address', 3000)):
        value = values[key]
        if not isinstance(value, str) or len(value) > limit or '\0' in value:
            raise ValueError('Invalid contact text')
        value.encode('utf-8')
    for key in ('emails', 'phones'):
        entries = values[key]
        if (
            not isinstance(entries, list)
            or len(entries) > 20
            or any(
                not isinstance(entry, str) or not 0 < len(entry) <= 500 or entry.strip() != entry or '\0' in entry
                for entry in entries
            )
            or len(set(entries)) != len(entries)
        ):
            raise ValueError('Invalid contact addresses or numbers')
        for entry in entries:
            entry.encode('utf-8')
        values[key] = list(entries)
    if not any(values.values()):
        raise ValueError('Empty contact')
    return {'kind': 'contact', 'id': record['id'], 'values': values}


def _record(row):
    if row.source not in ('local', '', None):
        raise ValueError('Contact source stays on this device')
    return normalize(
        {
            'kind': 'contact',
            'id': row.id,
            'values': {
                'name': row.name or '',
                'address': row.address or '',
                'emails': json.loads(row.emails or '[]'),
                'phones': json.loads(row.phones or '[]'),
            },
        }
    )


def _owned(db, owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('Contact owner required')
    return db.query(Contact).filter(Contact.owner == owner)


def _portable(db, owner):
    return _owned(db, owner).filter(or_(Contact.source.in_(('local', '')), Contact.source.is_(None)))


def identifiers(db, owner, *, limit):
    rows = _portable(db, owner).with_entities(Contact.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('Contact inventory limit exceeded')
    return [identifier for (identifier,) in rows if _identifier(identifier)]


def export_with_blocked(db, owner, *, limit, known_ids=(), byte_budget, priority=()):
    rows = _portable(db, owner).populate_existing().order_by(Contact.id).limit(2 * limit + 1).all()
    if len(rows) > 2 * limit:
        raise ValueError('Contact inventory limit exceeded')
    positions = {identifier: index for index, identifier in enumerate(priority)}
    rows.sort(key=lambda row: positions.get(row.id, len(positions)))
    remaining = set(known_ids) - {row.id for row in rows}
    blocked = set()
    unknown = sorted(remaining)
    for start in range(0, len(unknown), 256):
        blocked.update(
            identifier for (identifier,) in db.query(Contact.id).filter(Contact.id.in_(unknown[start : start + 256]))
        )
    records = []
    for row in rows:
        if not _identifier(row.id):
            continue
        try:
            record = _record(row)
            size = len(json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
            if size <= byte_budget and len(records) < limit:
                records.append(record)
                byte_budget -= size
                continue
        except (ValueError, TypeError):
            pass
        blocked.add(row.id)
    if len(blocked) > limit:
        raise ValueError('Contact inventory limit exceeded')
    return records, sorted(blocked)


def apply_change(db, owner, existing, incoming):
    if existing is None and incoming is None:
        raise ValueError('Change requires a contact')
    before = normalize(existing) if existing is not None else None
    after = normalize(incoming) if incoming is not None else None
    identifier = (before or after)['id']
    if after is not None and after['id'] != identifier:
        raise ValueError('Contact identity cannot change')
    owned = _owned(db, owner)
    row = db.query(Contact).filter(Contact.id == identifier).populate_existing().one_or_none()
    if row is not None and row.owner != owner:
        return False
    try:
        if (_record(row) if row else None) != before:
            return False
    except (ValueError, TypeError):
        return False
    match = (
        None
        if row is None
        else owned.filter(*(column == getattr(row, column.key) for column in Contact.__table__.columns))
    )
    if after is None:
        changed = match.delete(synchronize_session=False)
        if changed:
            db.expunge(row)
        return changed == 1
    values = dict(after['values'])
    for key in ('emails', 'phones'):
        values[key] = json.dumps(values[key], ensure_ascii=False)
    if row is None:
        db.add(Contact(id=identifier, owner=owner, source='local', **values))
        return True
    changed = match.update(values, synchronize_session=False)
    if changed:
        db.expire(row)
    return changed == 1
