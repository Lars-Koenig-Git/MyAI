"""Owner-scoped terminal agent work for direct device sync.

The caller coordinates related chat and receipt records and owns the transaction.
"""

import json
from collections import defaultdict
from datetime import datetime

from sqlalchemy import LargeBinary, cast, func, update

from myai.base.database import AgentWork, AgentWorkInput, AgentWorkRun, Session
from myai.backup_archive import ArchiveError, _validate_work
from myai.app.device_chat_records import _identity, _owner

_WORK = {
    'session_id',
    'parent_session_id',
    'creation_id',
    'creation_digest',
    'title',
    'goal',
    'done_when',
    'now_text',
    'plan',
    'question',
    'result',
    'state',
    'turn_status',
    'revision',
    'applied_revision',
    'created_at',
    'updated_at',
}
_INPUT = {'id', 'request_id', 'payload_digest', 'revision', 'text', 'created_at'}
_MAX_INPUTS = 10000
WORK_RECORD_MAX_BYTES = 1024 * 1024


def linked_chats(record):
    return {value for key in ('session_id', 'parent_session_id') if (value := record['values'][key]) is not None}


def related_groups(records):
    """Keep work and all of its conversations together, including shared parents."""
    edges = defaultdict(set)
    for record in records:
        if record['kind'] != 'work':
            continue
        work = ('work', record['id'])
        for identifier in linked_chats(record):
            chat = ('chat', identifier)
            edges[work].add(chat)
            edges[chat].add(work)
    pending = set(edges)
    while pending:
        group = set()
        neighbors = [pending.pop()]
        while neighbors:
            key = neighbors.pop()
            if key in group:
                continue
            group.add(key)
            neighbors.extend(edges[key] - group)
        pending.difference_update(group)
        yield group


def _date(value):
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value:
        raise ValueError('invalid work timestamp')
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError('invalid work timestamp') from exc
    if stamp.tzinfo is not None:
        raise ValueError('invalid work timestamp')
    return stamp.isoformat()


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'} or record['kind'] != 'work':
        raise ValueError('invalid work record')
    _identity(record['id'])
    values = record['values']
    if not isinstance(values, dict) or set(values) != _WORK | {'inputs'}:
        raise ValueError('invalid work fields')
    values = dict(values)
    _identity(values['session_id'])
    if values['parent_session_id'] is not None:
        _identity(values['parent_session_id'])
        if values['parent_session_id'] == values['session_id']:
            raise ValueError('work cannot be its own parent')
    if values['state'] not in ('done', 'cancelled') or values['turn_status'] is not None:
        raise ValueError('work is not terminal')
    for key in ('created_at', 'updated_at'):
        values[key] = _date(values[key])
    inputs = values['inputs']
    if not isinstance(inputs, list) or len(inputs) > _MAX_INPUTS:
        raise ValueError('invalid work inputs')
    inputs = [dict(item) if isinstance(item, dict) else item for item in inputs]
    seen = set()
    for item in inputs:
        if not isinstance(item, dict) or set(item) != _INPUT:
            raise ValueError('invalid work input fields')
        _identity(item['id'])
        if item['id'] in seen:
            raise ValueError('duplicate work input')
        seen.add(item['id'])
        item['created_at'] = _date(item['created_at'])
    row = {
        **{k: values[k] for k in _WORK},
        'id': record['id'],
        'run_id': None,
        'process_id': None,
        'uncertain_action': False,
        'pending_tool': None,
    }
    archive_inputs = [{**item, 'work_id': record['id']} for item in inputs]
    try:
        _validate_work(
            {'agent_work': [row], 'agent_work_inputs': archive_inputs},
            {'sessions': {values['session_id'], values['parent_session_id']}},
        )
        body = json.dumps(values, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        if len(body) > WORK_RECORD_MAX_BYTES:
            raise ValueError('work exceeds the sync limit')
    except (ArchiveError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError('invalid work content') from exc
    inputs.sort(key=lambda item: item['revision'])
    values['inputs'] = inputs
    return {'id': record['id'], 'kind': 'work', 'values': values}


def _record(db, row, owner):
    if (
        row.owner != owner
        or row.state not in ('done', 'cancelled')
        or row.uncertain_action is not False
        or any(value is not None for value in (row.turn_status, row.run_id, row.process_id, row.pending_tool))
    ):
        raise ValueError('unsupported work')
    for sid in (row.session_id, row.parent_session_id):
        if sid is not None and db.query(Session.id).filter_by(id=sid, owner=owner).first() is None:
            raise ValueError('foreign work session')
    query = db.query(AgentWorkInput).filter_by(work_id=row.id)
    count, size = query.with_entities(
        func.count(AgentWorkInput.id), func.sum(func.length(cast(AgentWorkInput.text, LargeBinary)))
    ).one()
    if count > _MAX_INPUTS or (size or 0) > WORK_RECORD_MAX_BYTES:
        raise ValueError('work inputs exceed the sync limit')
    inputs = query.all()
    if any(item.owner != owner for item in inputs):
        raise ValueError('foreign work input')
    values = {key: getattr(row, key) for key in _WORK}
    for key in ('created_at', 'updated_at'):
        values[key] = values[key].isoformat() if values[key] is not None else None
    values['inputs'] = [
        {
            **{key: getattr(item, key) for key in _INPUT - {'created_at'}},
            'created_at': item.created_at.isoformat() if item.created_at else None,
        }
        for item in inputs
    ]
    return normalize({'id': row.id, 'kind': 'work', 'values': values})


def identifiers(db, owner, *, limit):
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')
    rows = db.query(AgentWork.id).filter_by(owner=owner).order_by(AgentWork.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('work inventory limit exceeded')
    return [identifier for (identifier,) in rows]


def export_with_blocked(db, owner, *, limit, known_ids=(), byte_budget=None, priority=()):
    _owner(owner)
    if (
        type(limit) is not int
        or limit < 1
        or (byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0))
    ):
        raise ValueError('invalid work export limit')
    known = set(known_ids)
    for identifier in known:
        _identity(identifier)
    if len(known) > limit:
        raise ValueError('work export limit exceeded')
    rows = (
        db.query(AgentWork).filter_by(owner=owner).populate_existing().order_by(AgentWork.id).limit(2 * limit + 1).all()
    )
    if len(rows) > 2 * limit:
        raise ValueError('work export limit exceeded')
    positions = {identifier: index for index, identifier in enumerate(priority)}
    rows.sort(key=lambda row: (positions.get(row.id, len(positions)), row.id))
    records, blocked = [], set()
    for row in rows:
        try:
            record = _record(db, row, owner)
            size = len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
            if byte_budget is not None and size > byte_budget:
                blocked.add(row.id)
                continue
            if byte_budget is not None:
                byte_budget -= size
            records.append(record)
        except (ValueError, UnicodeError):
            blocked.add(row.id)
    remaining = list(known - {row.id for row in rows})
    for start in range(0, len(remaining), 256):
        blocked.update(
            identifier
            for (identifier,) in db.query(AgentWork.id).filter(AgentWork.id.in_(remaining[start : start + 256]))
        )
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('work export limit exceeded')
    return records, sorted(blocked)


def apply_change(db, owner, before, after):
    """Stage an exact checked change; the caller commits or rolls back."""
    _owner(owner)
    if before is None and after is None:
        raise ValueError('change requires work')
    before = normalize(before) if before is not None else None
    after = normalize(after) if after is not None else None
    identifier = (before or after)['id']
    if after is not None and after['id'] != identifier:
        raise ValueError('work identity cannot change')
    if before is not None and after is not None:
        for key in ('session_id', 'creation_id', 'creation_digest', 'created_at'):
            if before['values'][key] != after['values'][key]:
                raise ValueError('work creation identity cannot change')
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    with db.no_autoflush:
        row = db.query(AgentWork).filter_by(id=identifier).populate_existing().one_or_none()
        if row is not None and row.owner != owner:
            return False
        try:
            actual = _record(db, row, owner) if row is not None else None
        except (ValueError, UnicodeError):
            return False
        if actual != before:
            return False
        if after is not None:
            values = after['values']
            for sid in (values['session_id'], values['parent_session_id']):
                if sid is not None and db.query(Session.id).filter_by(id=sid, owner=owner).first() is None:
                    return False
            if (
                db.query(AgentWork.id)
                .filter(AgentWork.id != identifier, AgentWork.session_id == values['session_id'])
                .first()
            ):
                return False
            if (
                db.query(AgentWork.id)
                .filter(AgentWork.id != identifier, AgentWork.creation_id == values['creation_id'])
                .first()
            ):
                return False
            for item in values['inputs']:
                collision = db.query(AgentWorkInput).filter_by(id=item['id']).first()
                if collision is not None and (collision.owner != owner or collision.work_id != identifier):
                    return False
        if row is not None:
            db.query(AgentWorkInput).filter_by(work_id=identifier).delete(synchronize_session='fetch')
            if after is None or after['values']['state'] != 'open':
                db.query(AgentWorkRun).filter_by(work_id=identifier).delete(synchronize_session='fetch')
        if after is None:
            db.delete(row)
        else:
            values = dict(after['values'])
            inputs = values.pop('inputs')
            for key in ('created_at', 'updated_at'):
                values[key] = datetime.fromisoformat(values[key])
            if row is None:
                row = AgentWork(
                    id=identifier,
                    owner=owner,
                    run_id=None,
                    process_id=None,
                    uncertain_action=False,
                    pending_tool=None,
                    **values,
                )
                db.add(row)
            else:
                db.execute(
                    update(AgentWork)
                    .where(AgentWork.id == identifier, AgentWork.owner == owner)
                    .values(**values)
                    .execution_options(synchronize_session='fetch')
                )
                db.expire(row)
            db.flush()
            for item in inputs:
                item = dict(item)
                item['created_at'] = datetime.fromisoformat(item['created_at'])
                db.add(AgentWorkInput(owner=owner, work_id=identifier, **item))
            db.flush()
    return True
