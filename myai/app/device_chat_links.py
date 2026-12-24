"""A chat's ties to the gallery, documents, conversation search and other local records."""

import json
from collections import defaultdict

from sqlalchemy import case, func, or_

from myai.base.database import (
    AgentWork,
    ChatMessage,
    Comparison,
    CrewMember,
    Document,
    GalleryImage,
    Memory,
    Note,
    PendingExternalAction,
    ScheduledTask,
    Session,
    UserTool,
)
from myai.conversation_search import NAME as SEARCH_CHATS

from myai.app.device_attachment_refs import attachment_refs, every_message
from myai.app.device_chat_fields import (
    PRIVATE_CHAT_NAMES,
    _IMAGE_ID,
    _IMAGE_RECEIPT_FIELDS,
    _IMAGE_ROUTE,
    _chunks,
    _identity,
    _unique_pairs,
)

_LINKS = (
    AgentWork.session_id,
    AgentWork.parent_session_id,
    Comparison.session_id,
    CrewMember.session_id,
    GalleryImage.session_id,
    Memory.session_id,
    Note.session_id,
    Note.agent_session_id,
    PendingExternalAction.session_id,
    ScheduledTask.session_id,
    UserTool.session_id,
    UserTool.scope,
)


def gallery_receipts(record):
    return {
        event['image_id']
        for message in every_message(record)
        for event in message['metadata'].get('tool_events', [])
        if 'image_id' in event
    }


def _search_sources_allowed(db, owner, record):
    sources = {
        (item['session_id'], item['message_id'])
        for message in every_message(record)
        for event in message['metadata'].get('tool_events', ())
        if event['tool'] == SEARCH_CHATS
        for item in event.get('sources', ())
    }
    for ids in _chunks({sid for sid, _ in sources}):
        rows = db.query(Session.owner, Session.name).filter(Session.id.in_(ids))
        if any(user != owner or (name or '').strip() in PRIVATE_CHAT_NAMES for user, name in rows):
            return False
    expected = defaultdict(set)
    for sid, mid in sources:
        expected[mid].add(sid)
    for ids in _chunks(expected):
        rows = db.query(ChatMessage.id, ChatMessage.session_id, ChatMessage.role).filter(ChatMessage.id.in_(ids))
        if any(expected[mid] != {sid} or role not in ('user', 'assistant') for mid, sid, role in rows):
            return False
    return all(len(sessions) == 1 for sessions in expected.values())


def gallery_binding(chat_id, session_id, active):
    return session_id == chat_id or (session_id is None and active is False)


def gallery_links_valid(db, owner, record):
    for chunk in _chunks(gallery_receipts(record)):
        rows = {
            identifier: (session, active)
            for identifier, session, active in db.query(
                GalleryImage.id, GalleryImage.session_id, GalleryImage.is_active
            ).filter(GalleryImage.owner == owner, GalleryImage.id.in_(chunk))
        }
        if any(identifier not in rows or not gallery_binding(record['id'], *rows[identifier]) for identifier in chunk):
            return False
    return True


def _document_references(record):
    for message in every_message(record):
        metadata = message['metadata']
        for receipt in metadata.get('context_receipt', ()):
            if receipt['type'] == 'document':
                yield receipt['id']
        for event in metadata.get('tool_events', ()):
            if event['tool'] != 'manage_documents' or event['status'] != 'completed':
                continue
            command = json.loads(event['command'], object_pairs_hook=_unique_pairs)
            action = command.get('action') if isinstance(command, dict) else None
            if action in ('read', 'propose'):
                identifier = command.get('document_id')
                _identity(identifier)
                yield identifier
            elif action == 'create':
                result = json.loads(event['output'], object_pairs_hook=_unique_pairs)
                identifier = result.get('id') if isinstance(result, dict) else None
                _identity(identifier)
                yield identifier
            elif action == 'search':
                result = json.loads(event['output'], object_pairs_hook=_unique_pairs)
                matches = result.get('documents') if isinstance(result, dict) else None
                if not isinstance(matches, list) or len(matches) > 5:
                    raise ValueError('invalid document search receipt')
                for item in matches:
                    identifier = item.get('id') if isinstance(item, dict) else None
                    _identity(identifier)
                    yield identifier
            else:
                raise ValueError('unsupported document action receipt')


def _references_allowed(db, owner, record, tables):
    from myai.app.device_document_records import references_allowed

    identifiers = set(_document_references(record))
    if identifiers and (Document.__tablename__ not in tables or not references_allowed(db, owner, identifiers)):
        return False
    return _search_sources_allowed(db, owner, record)


def _linked_ids(db, tables, identifiers, owner, *, work_links=()):
    """Identify durable relations without reading the linked records' contents."""
    linked = set()
    work_links = frozenset(work_links)
    for chunk in _chunks(identifiers):
        if Document.__tablename__ in tables:
            documents = db.query(Document.session_id).filter(Document.session_id.in_(chunk))
            documents = documents.filter(or_(Document.owner.is_(None), Document.owner != owner))
            linked.update(key for (key,) in documents.distinct())
        for column in _LINKS:
            if column is GalleryImage.session_id:
                continue
            if column.table.name in tables:
                links = db.query(column).filter(column.in_(chunk))
                if work_links and column.table.name == AgentWork.__tablename__:
                    work = links.add_columns(
                        AgentWork.id,
                        AgentWork.owner,
                        AgentWork.state,
                        AgentWork.turn_status,
                        AgentWork.run_id,
                        AgentWork.process_id,
                        AgentWork.pending_tool,
                        AgentWork.uncertain_action,
                    )
                    for target, identifier, user, state, turn, run, process, pending, uncertain in work:
                        if (
                            identifier not in work_links
                            or user != owner
                            or state not in ('done', 'cancelled')
                            or any(value is not None for value in (turn, run, process, pending))
                            or uncertain
                        ):
                            linked.add(target)
                    continue
                linked.update(key for (key,) in links.distinct())
        if Note.__tablename__ in tables:
            # Older checklist tasks store the session link in the item JSON.
            valid = case((func.json_valid(Note.items), Note.items), else_='[]')
            items = func.json_each(valid).table_valued('value', 'type', joins_implicitly=True)
            obj = case((items.c.type == 'object', items.c.value), else_='{}')
            agent = func.json_extract(obj, '$.agent_session_id')
            linked.update(
                key for (key,) in db.query(agent).select_from(Note, items).filter(agent.in_(chunk)).distinct()
            )
    return linked


def _gallery_allowed(db, owner, record, tables):
    if GalleryImage.__tablename__ not in tables:
        return not gallery_receipts(record)
    return (
        db.query(GalleryImage.id)
        .filter_by(session_id=record['id'])
        .filter(
            GalleryImage.owner.is_distinct_from(owner),
        )
        .first()
        is None
    )
    # The upload route may keep a local gallery copy of an uploaded image.
    # A normal MyAI chat stores the upload ID and hash; it does not need the
    # local gallery copy's ID in order to reopen the original image.
    expected = {
        (ref['checksum_sha256'], ref['size'])
        for ref in attachment_refs(record).values()
        if ref['mime'].startswith('image/')
    }
    for row in db.query(GalleryImage).filter_by(session_id=record['id']):
        if row.owner != owner or row.model != 'chat-upload' or (row.file_hash, row.file_size) not in expected:
            return False
    return True


def _canonical_gallery_links(db, chat, messages):
    events = [
        event
        for message in messages
        if isinstance(message['metadata'], dict) and isinstance(message['metadata'].get('tool_events'), list)
        for event in message['metadata']['tool_events']
        if isinstance(event, dict) and _IMAGE_RECEIPT_FIELDS & event.keys()
    ]
    if not events:
        return
    ids = set()
    for event in events:
        identifier = event.get('image_id')
        if not isinstance(identifier, str) or not _IMAGE_ID.fullmatch(identifier):
            raise ValueError('invalid gallery receipt identity')
        ids.add(identifier)
    rows = {}
    for chunk in _chunks(ids):
        for row in db.query(GalleryImage).filter(GalleryImage.id.in_(chunk), GalleryImage.owner == chat.owner):
            rows[row.id] = row
    for event in events:
        identifier = event['image_id']
        row = rows.get(identifier)
        if row is None or not gallery_binding(chat.id, row.session_id, row.is_active):
            raise ValueError('unbound gallery image')
        canonical = _IMAGE_ROUTE + 'by-id/' + identifier
        if event.get('image_url') not in (canonical, _IMAGE_ROUTE + row.filename):
            raise ValueError('gallery receipt does not verify')
        event['image_url'] = canonical
