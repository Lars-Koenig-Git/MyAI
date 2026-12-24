"""Bounded, owner-bound documents and their history for direct device sync.

A document and every version form one record. The caller owns the transaction.
Unsupported or locally linked records are blocked, never presented as absent.
"""

import json
import re
from datetime import datetime
from uuid import uuid4

from sqlalchemy import LargeBinary, cast, func, inspect, null, text, update

from myai.base.database import (
    Document,
    DocumentEditorRecovery,
    DocumentProposal,
    DocumentVersion,
    PendingExternalAction,
    Session,
    TrashEntry,
)
from myai.engine.upload_handler import extract_internal_upload_ids

from myai.project_items import project_allowed

from myai.app.device_chat_records import PRIVATE_CHAT_NAMES
from myai.app.device_document_references import canonical_ref, content_ids
from myai.app.document_proposal_fields import validate_saved_proposal

_FIELDS = {
    'title',
    'language',
    'current_content',
    'version_count',
    'is_active',
    'archived',
    'tidy_verdict',
    'created_at',
    'updated_at',
    'versions',
}
_MAIL_SOURCE_FIELDS = ('source_email_uid', 'source_email_folder', 'source_email_account_id', 'source_email_message_id')
_VERSION_FIELDS = {'id', 'version_number', 'content', 'summary', 'source', 'created_at'}
_PROPOSAL_FIELDS = {
    'id',
    'revision',
    'start',
    'end',
    'original',
    'replacement',
    'state',
    'applied_revision',
    'created_at',
}
_MAX_BYTES = 4 * 1024 * 1024
_MAX_VERSIONS = 10000
_CHUNK = 256
_LOCAL = re.compile(
    r'(?i)\b(?:file:/{1,3}|data:[^;\s]+;base64,)|'
    r'(?<![\w/])/(?:api/(?:uploads?|gallery|documents)|uploads|saved_images)/|'
    r'<!--\s*pdf(?:_form)?_source\b|\[Attachment: [^\r\n]*\| id='
)


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('owner required')


def _identity(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', value) or value in ('.', '..'):
        raise ValueError('invalid document identity')


def _date(value, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value:
        raise ValueError('invalid document timestamp')
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is not None:
        raise ValueError('invalid document timestamp')
    return stamp.isoformat()


def _text(value, *, optional=False, limit=_MAX_BYTES):
    if value is None and optional:
        return
    if not isinstance(value, str) or len(value.encode('utf-8')) > limit:
        raise ValueError('invalid document text')
    if _LOCAL.search(value) or extract_internal_upload_ids(value):
        raise ValueError('local document attachment')


def _wire_size(record):
    return len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))


def _proposal_texts(proposals):
    for proposal in proposals:
        yield proposal['original']
        yield proposal['replacement']


def _normalize_proposals(proposals):
    if not isinstance(proposals, list) or len(proposals) > _MAX_VERSIONS:
        raise ValueError('invalid document proposals')
    clean = {}
    for proposal in proposals:
        if not isinstance(proposal, dict) or set(proposal) != _PROPOSAL_FIELDS:
            raise ValueError('invalid document proposal')
        identifier = proposal['id']
        _identity(identifier)
        if identifier in clean:
            raise ValueError('duplicate document proposal')
        validate_saved_proposal(proposal)
        clean[identifier] = {**proposal, 'created_at': _date(proposal['created_at'], required=True)}
    return [clean[key] for key in sorted(clean)]


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'} or record['kind'] != 'document':
        raise ValueError('invalid document record')
    _identity(record['id'])
    values = record['values']
    allowed = [_FIELDS]
    allowed.append(_FIELDS | {'session_id'})
    allowed += [fields | {'attachment_refs'} for fields in allowed]
    allowed += [fields | {'proposals'} for fields in allowed]
    # Protocol 28: the project folder travels only while it is set.
    allowed += [fields | {'project_id'} for fields in allowed]
    if not isinstance(values, dict) or set(values) not in allowed:
        raise ValueError('invalid document fields')
    values = dict(values)
    if 'session_id' in values:
        _identity(values['session_id'])
    if 'project_id' in values:
        _identity(values['project_id'])
    for key, optional, limit in (
        ('title', False, 4096),
        ('language', True, 256),
        ('current_content', False, _MAX_BYTES),
        ('tidy_verdict', True, 256),
    ):
        if key == 'current_content':
            if not isinstance(values[key], str) or len(values[key].encode('utf-8')) > limit:
                raise ValueError('invalid document text')
        else:
            _text(values[key], optional=optional, limit=limit)
    attachment_ids = content_ids(values['current_content'], _LOCAL)
    if type(values['version_count']) is not int or not 1 <= values['version_count'] < 2**31:
        raise ValueError('invalid document version count')
    if any(type(values[k]) is not bool for k in ('is_active', 'archived')):
        raise ValueError('invalid document flags')
    for key in ('created_at', 'updated_at'):
        values[key] = _date(values[key], required=True)
    versions = values['versions']
    if not isinstance(versions, list) or len(versions) > _MAX_VERSIONS:
        raise ValueError('invalid document versions')
    ids, numbers, clean = set(), set(), []
    for version in versions:
        if not isinstance(version, dict) or set(version) != _VERSION_FIELDS:
            raise ValueError('invalid document version')
        v = dict(version)
        _identity(v['id'])
        number = v['version_number']
        if v['id'] in ids or type(number) is not int or not 1 <= number <= values['version_count'] or number in numbers:
            raise ValueError('duplicate or invalid document version')
        ids.add(v['id'])
        numbers.add(number)
        if not isinstance(v['content'], str) or len(v['content'].encode('utf-8')) > _MAX_BYTES:
            raise ValueError('invalid document text')
        attachment_ids.update(content_ids(v['content'], _LOCAL))
        _text(v['summary'], optional=True, limit=4096)
        _text(v['source'], optional=True, limit=256)
        v['created_at'] = _date(v['created_at'])
        clean.append(v)
    values['versions'] = sorted(clean, key=lambda v: (v['version_number'], v['id']))
    proposals = _normalize_proposals(values.pop('proposals', []))
    for body in _proposal_texts(proposals):
        if not content_ids(body, _LOCAL) <= attachment_ids:
            raise ValueError('proposal attachment is not part of saved document history')
    if proposals:
        values['proposals'] = proposals
    refs = values.get('attachment_refs', [])
    if not isinstance(refs, list) or len(refs) > _MAX_VERSIONS:
        raise ValueError('invalid document attachments')
    refs = [canonical_ref(ref) for ref in refs]
    ref_ids = [ref['attachment_id'] for ref in refs]
    if len(set(ref_ids)) != len(ref_ids) or set(ref_ids) != attachment_ids:
        raise ValueError('document attachment references do not match content')
    if refs:
        values['attachment_refs'] = sorted(refs, key=lambda ref: ref['attachment_id'])
    else:
        values.pop('attachment_refs', None)
    result = {'id': record['id'], 'kind': 'document', 'values': values}
    if _wire_size(result) > _MAX_BYTES:
        raise ValueError('document exceeds sync limit')
    return result


def _chunks(items):
    items = tuple(items)
    for pos in range(0, len(items), _CHUNK):
        yield items[pos : pos + _CHUNK]


def _active(identifier):
    from myai.engine.agent_tools.document_tools import get_active_document

    return get_active_document() == identifier


def _foreign_keys(db, tables):
    known = db.info.get('document_foreign_keys')  # the tables do not change while a session is open
    if known is not None and known[0] == tables:
        return known[1]
    inspector = inspect(db.connection())
    # Sync updates the document in place. Device-local editor recovery keeps
    # its original revision and survives an incoming update or soft deletion.
    managed = {DocumentVersion.__tablename__, DocumentProposal.__tablename__, DocumentEditorRecovery.__tablename__}
    found = [
        (table, fk)
        for table in tables - managed
        for fk in inspector.get_foreign_keys(table)
        if fk.get("referred_table") == Document.__tablename__
    ]
    db.info['document_foreign_keys'] = set(tables), found
    return found


def _action_links(db, owner, tables):
    if PendingExternalAction.__tablename__ not in tables:
        return False, set()
    from myai.action_log import DOMAINS

    safe_domains = {
        # An open entry of MyAI's own protocol never keeps a document from travelling.
        *DOMAINS,
        'calendar',
        'calendar_write',
        'mail_action',
        'managed_mail_send',
        'managed_mail_rule',
        'managed_mail_workflow_result',
    }
    non_document_tools = {
        'manage_notes',
        'manage_todos',
        'manage_tasks',
        'manage_memory',
        'manage_settings',
        'manage_endpoints',
        'manage_mcp',
        'manage_webhooks',
        'manage_tokens',
    }
    query = db.query(PendingExternalAction).filter(
        PendingExternalAction.owner == owner,
        PendingExternalAction.status.in_(['pending', 'executing']),
        PendingExternalAction.domain.not_in(safe_domains),
    )
    count, size = query.with_entities(
        func.count(PendingExternalAction.id),
        func.sum(func.coalesce(func.length(cast(PendingExternalAction.payload, LargeBinary)), 0)),
    ).one()
    if count > 10000 or (size or 0) > _MAX_BYTES:
        return True, set()
    linked = set()
    for row in query:
        if row.domain in safe_domains:
            continue
        if row.domain != 'workspace_action':
            return True, set()
        try:
            payload = json.loads(row.payload)
            tool = payload['tool']
            if tool in non_document_tools:
                continue
            if tool not in {
                'manage_documents',
                'create_document',
                'update_document',
                'edit_document',
                'suggest_document',
            }:
                return True, set()
            args = json.loads(payload['content'])
            if not isinstance(args, dict):
                return True, set()
            target = args.get('document_id') or args.get('doc_id') or args.get('id') or args.get('uid')
            if not isinstance(target, str) or not target:
                return True, set()
            linked.add(target)
        except (ValueError, TypeError, KeyError, RecursionError):
            return True, set()
    return False, linked


def _present(db, foreign_keys):
    """Asked once for all documents: which of them have suggestions and which another table points at. Most have
    neither; asking each document for each of them took a year of data seconds."""
    prep = db.connection().dialect.identifier_preparer
    pointed = set()
    for table, fk in foreign_keys:
        cols = fk.get('constrained_columns') or []
        if fk.get('referred_columns') != ['id'] or len(cols) != 1:
            continue  # ``_linked`` answers for these without a look at the rows
        found = db.execute(text(f'SELECT DISTINCT {prep.quote(cols[0])} FROM {prep.quote(table)}'))
        pointed.update(key for (key,) in found)
    return {'pointed': pointed, 'proposals': {key for (key,) in db.query(DocumentProposal.document_id).distinct()}}


def _linked(db, identifier, tables, foreign_keys, action_links, present=None):
    unknown, linked = action_links
    if unknown or identifier in linked:
        return True
    # Future schema relations must not be lost through a cascading delete.
    for table, fk in foreign_keys:
        cols = fk.get('constrained_columns') or []
        targets = fk.get('referred_columns') or []
        if cols and targets == ['id'] and len(cols) == 1:
            if present is not None and identifier not in present['pointed']:
                continue
            prep = db.connection().dialect.identifier_preparer
            sql = f'SELECT 1 FROM {prep.quote(table)} WHERE {prep.quote(cols[0])} = :id LIMIT 1'
            if db.execute(text(sql), {'id': identifier}).first():
                return True
        else:
            return True
    return _active(identifier)


def _rows(db, identifier):
    query = db.query(DocumentVersion).filter_by(document_id=identifier)
    count, size = query.with_entities(
        func.count(DocumentVersion.id),
        func.sum(
            func.coalesce(func.length(cast(DocumentVersion.content, LargeBinary)), 0)
            + func.coalesce(func.length(cast(DocumentVersion.summary, LargeBinary)), 0)
            + func.coalesce(func.length(cast(DocumentVersion.source, LargeBinary)), 0)
        ),
    ).one()
    if count > _MAX_VERSIONS or (size or 0) > _MAX_BYTES:
        raise ValueError('document exceeds sync limit')
    return query.populate_existing().order_by(DocumentVersion.version_number, DocumentVersion.id).all()


def _proposals(db, identifier, owner):
    query = db.query(DocumentProposal).filter_by(document_id=identifier)
    fields = _PROPOSAL_FIELDS - {'start', 'end', 'created_at'}
    text_bytes = sum(
        func.coalesce(func.length(cast(getattr(DocumentProposal, field), LargeBinary)), 0) for field in fields
    )
    count, foreign, size = query.with_entities(
        func.count(DocumentProposal.id),
        func.count().filter(DocumentProposal.owner.is_distinct_from(owner)),
        func.sum(text_bytes),
    ).one()
    if foreign or count > _MAX_VERSIONS or (size or 0) > _MAX_BYTES:
        raise ValueError('document proposals cannot be synchronized')
    return query.populate_existing().order_by(DocumentProposal.id).all()


def _record(doc, rows, proposals, *, upload_store):
    if any(getattr(doc, key) is not None for key in _MAIL_SOURCE_FIELDS):
        raise ValueError('linked document')
    values = {key: getattr(doc, key) for key in _FIELDS - {'versions'}}
    if doc.session_id is not None:
        values['session_id'] = doc.session_id
    if doc.project_id is not None:
        values['project_id'] = doc.project_id
    for key in ('created_at', 'updated_at'):
        values[key] = values[key].isoformat() if values[key] is not None else None
    values['versions'] = []
    for row in rows:
        version = {key: getattr(row, key) for key in _VERSION_FIELDS}
        version['created_at'] = version['created_at'].isoformat() if version['created_at'] is not None else None
        values['versions'].append(version)
    if proposals:
        values['proposals'] = [
            {
                **{key: getattr(row, key) for key in _PROPOSAL_FIELDS - {'created_at'}},
                'created_at': row.created_at.isoformat() if row.created_at is not None else None,
            }
            for row in proposals
        ]
    ids = content_ids(values['current_content'], _LOCAL)
    for version in values['versions']:
        ids.update(content_ids(version['content'], _LOCAL))
    if ids:
        if upload_store is None:
            raise ValueError('document attachment storage unavailable')
        values['attachment_refs'] = [
            canonical_ref(upload_store.document_reference(doc.owner, ident)) for ident in sorted(ids)
        ]
    return normalize({'id': doc.id, 'kind': 'document', 'values': values})


def identifiers(db, owner, *, limit):
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')
    rows = db.query(Document.id).filter_by(owner=owner).order_by(Document.id).limit(limit + 1).all()
    if len(rows) > limit:
        raise ValueError('document inventory limit exceeded')
    return [row[0] for row in rows]


def _owns_regular_chat(db, owner, session_id):
    row = db.query(Session.owner, Session.name, Session.mode).filter(Session.id == session_id).first()
    return row is not None and _regular_chat_scope(owner, *row)


def _regular_chat_scope(owner, chat_owner, name, mode):
    return (
        chat_owner == owner
        and isinstance(name, str)
        and name.strip() not in PRIVATE_CHAT_NAMES
        and mode in (None, 'chat')
    )


def references_allowed(db, owner, identifiers):
    """A historical ID can be absent, but must not resolve to private or foreign data."""
    for chunk in _chunks(identifiers):
        rows = (
            db.query(
                Document.owner,
                Document.session_id,
                Session.owner,
                Session.name,
                Session.mode,
                *(getattr(Document, name).is_not(None) for name in _MAIL_SOURCE_FIELDS),
            )
            .outerjoin(Session, Session.id == Document.session_id)
            .filter(Document.id.in_(chunk))
        )
        for document_owner, session_id, chat_owner, name, mode, *mail_fields in rows:
            if (
                document_owner != owner
                or any(mail_fields)
                or (session_id is not None and not _regular_chat_scope(owner, chat_owner, name, mode))
            ):
                return False
    return True


def _snapshot(db, owner, identifier, tables, foreign_keys=None, action_links=None, *, upload_store=None, present=None):
    # Query size before loading an untrusted document body.
    size = (
        db.query(
            sum(
                func.coalesce(func.length(cast(getattr(Document, name), LargeBinary)), 0)
                for name in ('title', 'language', 'current_content', 'tidy_verdict', *_MAIL_SOURCE_FIELDS)
            )
        )
        .filter_by(id=identifier)
        .scalar()
    )
    if size is not None and size > _MAX_BYTES:
        return 'blocked', None, [], [], None
    doc = db.query(Document).filter_by(id=identifier).populate_existing().one_or_none()
    if foreign_keys is None:
        foreign_keys = _foreign_keys(db, tables)
    if action_links is None:
        action_links = _action_links(db, owner, tables)
    if (doc is not None and doc.owner != owner) or _linked(db, identifier, tables, foreign_keys, action_links, present):
        return 'blocked', doc, [], [], None
    if doc is not None and doc.session_id is not None and (not _owns_regular_chat(db, owner, doc.session_id)):
        return 'blocked', doc, [], [], None
    try:
        rows = _rows(db, identifier)
        if DocumentProposal.__tablename__ not in tables:
            raise ValueError('document proposal schema unavailable')
        proposals = _proposals(db, identifier, owner) if present is None or identifier in present['proposals'] else []
        if doc is None:
            orphan_editor = (DocumentEditorRecovery.__tablename__ in tables) and (
                db.query(DocumentEditorRecovery.document_id).filter_by(document_id=identifier).first()
            )
            return ('blocked' if rows or proposals or orphan_editor else 'missing'), None, [], [], None
        record = _record(doc, rows, proposals, upload_store=upload_store)
        return 'present', doc, rows, proposals, record
    except (ValueError, RecursionError):
        return 'blocked', doc, [], [], None


def export_with_blocked(db, owner, *, limit, known_ids=(), byte_budget=None, priority=(), upload_store=None):
    _owner(owner)
    if (
        type(limit) is not int
        or limit < 1
        or (byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0))
    ):
        raise ValueError('invalid document export limit')
    known = set(known_ids)
    if len(known) > limit:
        raise ValueError('document export limit exceeded')
    for identifier in known:
        _identity(identifier)
    conn = db.connection()
    if conn.dialect.name == 'sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN')
    tables = set(inspect(conn).get_table_names())
    if not {Document.__tablename__, DocumentVersion.__tablename__} <= tables:
        raise ValueError('document schema unavailable')
    if DocumentProposal.__tablename__ not in tables:
        raise ValueError('document proposal schema unavailable')
    ids = [row[0] for row in db.query(Document.id).filter_by(owner=owner).order_by(Document.id).limit(2 * limit + 1)]
    if len(ids) > 2 * limit:
        raise ValueError('document export limit exceeded')
    positions = {identifier: i for i, identifier in enumerate(priority)}
    ids.sort(key=lambda identifier: (positions.get(identifier, len(positions)), identifier))
    records, blocked = [], set()
    foreign_keys = _foreign_keys(db, tables)
    action_links = _action_links(db, owner, tables)
    present = _present(db, foreign_keys)
    for identifier in ids + sorted(known - set(ids)):
        status, _, _, _, record = _snapshot(
            db, owner, identifier, tables, foreign_keys, action_links, upload_store=upload_store, present=present
        )
        if status == 'missing':
            continue
        if status != 'present' or byte_budget == 0:
            blocked.add(identifier)
            continue
        size = _wire_size(record)
        if byte_budget is not None and size > byte_budget:
            blocked.add(identifier)
            continue
        records.append(record)
        if byte_budget is not None:
            byte_budget -= size
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('document export limit exceeded')
    return records, sorted(blocked)


def current(db, owner, record, *, upload_store=None):
    _owner(owner)
    record = normalize(record)
    status, _, _, _, actual = _snapshot(
        db,
        owner,
        record['id'],
        set(inspect(db.connection()).get_table_names()),
        upload_store=upload_store,
    )
    return ('same' if actual == record else 'different') if status == 'present' else status


def _proposal_updates_allowed(current, incoming):
    for before in current:
        after = incoming.get(before['id'])
        if after is None:
            return False
        if before == after:
            continue
        # A saved proposal is immutable until decided. A closed proposal may
        # not be brought back by an old copy of the peer's data.
        if before['state'] != 'pending' or after['state'] == 'pending':
            return False
        if any(after[field] != before[field] for field in ('revision', 'start', 'end', 'created_at')):
            return False
    return True


def _write_connection(db):
    conn = db.connection()
    if conn.dialect.name == 'sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
    return conn


def apply_reviewed_change(db, owner, existing, incoming, *, upload_store=None):
    """Apply the chosen version only after keeping the exact saved local branch."""
    if (existing is None) or (incoming is None):
        return False
    existing = normalize(existing)
    values = dict(existing['values'])
    suffix = ' (lokale Fassung)'
    title_limit = 4096 - len(suffix.encode('utf-8'))
    values['title'] = values['title'].encode('utf-8')[:title_limit].decode('utf-8', errors='ignore') + suffix
    values['versions'] = [{**row, 'id': str(uuid4())} for row in values['versions']]
    if 'proposals' in values:
        values['proposals'] = [{**row, 'id': uuid4().hex} for row in values['proposals']]
    branch = {'kind': 'document', 'id': str(uuid4()), 'values': values}
    if _wire_size(branch) > _MAX_BYTES:
        values['title'] = existing['values']['title']
        if _wire_size(branch) > _MAX_BYTES:
            return False
    refs = values.get('attachment_refs', ())
    if refs and (upload_store is None or any(not upload_store.reserve(owner, ref) for ref in refs)):
        return False
    _write_connection(db)
    with db.begin_nested() as savepoint:
        applied = apply_change(db, owner, None, branch, upload_store=upload_store) and apply_change(
            db, owner, existing, incoming, upload_store=upload_store, _replace_saved_history=True
        )
        if not applied:
            savepoint.rollback()
    return applied


def apply_change(db, owner, existing, incoming, *, upload_store=None, _replace_saved_history=False):
    """A document deleted for good on the other device goes here too, but only if it lies here in the
    Papierkorb exactly as both devices last agreed (myai.trash)."""
    _owner(owner)
    if existing is None and incoming is None:
        raise ValueError('change requires a document')
    existing = normalize(existing) if existing is not None else None
    incoming = normalize(incoming) if incoming is not None else None
    # Organizer removal is a reversible state on the document itself. An
    # absent row on the peer cannot authorize purging local editing history,
    # unless both devices agreed it lies in the trash.
    if incoming is None and (existing['values']['is_active'] is not False):
        return False
    identifier = (existing or incoming)['id']
    if incoming is not None and incoming['id'] != identifier:
        raise ValueError('document identity cannot change')
    conn = _write_connection(db)
    tables = set(inspect(conn).get_table_names())
    status, doc, rows, proposal_rows, actual = _snapshot(db, owner, identifier, tables, upload_store=upload_store)
    if status == 'blocked' or actual != existing:
        return False
    if incoming is None:
        from myai.trash import DOCUMENT, unmark

        for row in proposal_rows:
            db.delete(row)
        db.delete(doc)
        unmark(db, DOCUMENT, identifier)
        return True
    values = dict(incoming['values'])
    refs = values.pop('attachment_refs', [])
    if refs and (upload_store is None or any(not upload_store.available(owner, ref) for ref in refs)):
        return False
    session_id = values.get('session_id')
    if session_id is not None and not _owns_regular_chat(db, owner, session_id):
        return False
    values['session_id'] = session_id
    # Absent means "Ohne Projekt" on the other device. Older peers never
    # send it; without with_projects the stored project stays untouched.
    values['project_id'] = values.get('project_id')
    if not project_allowed(db, owner, values['project_id']):
        return False
    versions = {v['id']: v for v in values.pop('versions')}
    previous = {row.id: row for row in rows}
    # Existing history cannot disappear on a normal edit. A coalesced manual
    # edit may update its existing version, but not change that version's ID.
    if not _replace_saved_history and (
        not previous.keys() <= versions.keys()
        or any(versions[key]['version_number'] != row.version_number for key, row in previous.items())
    ):
        return False
    for chunk in _chunks(versions.keys() - previous.keys()):
        if db.query(DocumentVersion.id).filter(DocumentVersion.id.in_(chunk)).first():
            return False
    proposals = {item['id']: item for item in values.pop('proposals', ())}
    previous_proposals = {row.id: row for row in proposal_rows}
    if (
        not _replace_saved_history
        and actual is not None
        and not _proposal_updates_allowed(actual['values'].get('proposals', ()), proposals)
    ):
        return False
    for chunk in _chunks(proposals.keys() - previous_proposals.keys()):
        if db.query(DocumentProposal.id).filter(DocumentProposal.id.in_(chunk)).first():
            return False
    for key in ('created_at', 'updated_at'):
        values[key] = datetime.fromisoformat(values[key])
    if doc is None:
        doc = Document(id=identifier, owner=owner, **values)
        db.add(doc)
        db.flush()
    else:
        db.execute(update(Document).where(Document.id == identifier, Document.owner == owner).values(**values))
    if TrashEntry.__tablename__ in tables:
        from myai.trash import DOCUMENT, mark, unmark

        # Papierkorb: deleted on the other device, this device counts its own 30 days from now on.
        if values['is_active']:
            unmark(db, DOCUMENT, identifier)
        else:
            mark(db, owner, DOCUMENT, identifier)
    if _replace_saved_history:
        for key in previous.keys() - versions.keys():
            db.delete(previous[key])
        for key in previous_proposals.keys() - proposals.keys():
            db.delete(previous_proposals[key])
    for key, version in versions.items():
        row = previous.get(key)
        if row is None:
            row = DocumentVersion(id=key, document_id=identifier)
            db.add(row)
        row.version_number = version['version_number']
        row.content = version['content']
        row.summary = version['summary']
        row.source = version['source']
        row.created_at = datetime.fromisoformat(version['created_at']) if version['created_at'] is not None else null()
    for key, proposal in proposals.items():
        row = previous_proposals.get(key)
        if row is None:
            row = DocumentProposal(id=key, document_id=identifier, owner=owner)
            db.add(row)
        for field in _PROPOSAL_FIELDS - {'id', 'created_at'}:
            setattr(row, field, proposal[field])
        row.created_at = datetime.fromisoformat(proposal['created_at'])
    return True
