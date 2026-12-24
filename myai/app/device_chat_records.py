"""Portable text conversations for the authenticated device sync.

This module stores one change of a chat (apply_change). Its parts: device_chat_fields (limits and
field checks), device_chat_metadata (message metadata), device_chat_normalize (the record check),
device_chat_links (ties to other records) and device_chat_export (reading chats). The names other
modules took from here stay available here.
"""

import json
from datetime import datetime

from sqlalchemy import case, delete, func, inspect, null, text, update

from myai.base.database import (
    ChatDeletedMessage,
    ChatMessage,
    ChatMessageVersion,
    Document,
    GalleryImage,
    Project,
    Session,
    TrashEntry,
)
from myai.chat_versions import stored_messages
from myai.conversation_context import CHECKPOINT
from myai.phone_notices import MARK as NOTICE, arrived as notice_arrived
from myai.trash import CHAT as TRASH_CHAT, mark as mark_trashed, unmark as unmark_trashed

from myai.app import device_chat_cards as cards
from myai.app.device_chat_fields import AUTOMATION_TAG, DELETED, TRASHED, VERSIONS, _chunks, _owner, _text
from myai.app.device_chat_normalize import normalize
from myai.app.device_chat_links import _gallery_allowed, _references_allowed
from myai.app.device_chat_export import _snapshot, _version_rows
from myai.app.device_chat_fields import (  # noqa: F401 - the former names of this module stay available
    PRIVATE_CHAT_NAMES,
    RESEARCH_REPORT_FIELDS,
    TooLarge,
    WEB_RECEIPTS,
    WEB_SOURCES,
    _MAX_CHAT_BYTES,
    _identity,
    _research_url,
    _wire_size,
    portable_research_report,
)
from myai.conversation_search import NAME as SEARCH_CHATS  # noqa: F401 - the former names of this module stay available
from myai.app.device_chat_links import (  # noqa: F401 - the former names of this module stay available
    gallery_binding,
    gallery_links_valid,
    gallery_receipts,
)
from myai.app.device_chat_export import (  # noqa: F401 - the former names of this module stay available
    _active_chats,
    current,
    export_with_blocked,
    identifiers,
)


def chat_write_guard():
    """Acquire before the local write transaction and release after commit."""
    from myai.assistant import _lock

    return _lock


def _stored_tag(metadata):
    """This device's automation tag in the stored metadata text of a message, if any."""
    try:
        stored = json.loads(metadata) if metadata else None
    except ValueError:
        return None
    return stored.get(AUTOMATION_TAG) if isinstance(stored, dict) else None


def _stored_metadata(metadata):
    """The stored metadata text of a message as a dict; None when it cannot be read."""
    try:
        stored = json.loads(metadata) if metadata else {}
    except ValueError:
        return None
    return stored if isinstance(stored, dict) else None


def apply_change(db, owner, existing, incoming, *, work_links=()):
    """Stage one aggregate change, with the caller responsible for commit/rollback."""
    _owner(owner)
    if existing is None and incoming is None:
        raise ValueError('change requires a chat')
    existing = None if existing is None else normalize(existing)
    incoming = None if incoming is None else normalize(incoming)
    identifier = (existing or incoming)['id']
    if incoming is not None and incoming['id'] != identifier:
        raise ValueError('chat identity cannot change')
    connection = db.connection()
    # The product caller takes this write reservation before checking the whole
    # sync snapshot. Keep the check and mutations atomic for direct callers too.
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    tables = set(inspect(connection).get_table_names())
    status, chat, rows, actual = _snapshot(db, owner, identifier, tables, work_links=work_links)
    if status == 'blocked' or actual != existing:
        return False
    if (incoming is not None) and (not _gallery_allowed(db, owner, incoming, tables)):
        return False
    if incoming is not None:
        try:
            if not _references_allowed(db, owner, incoming, tables):
                return False
        except (ValueError, RecursionError):
            return False
    if incoming is None:
        if (GalleryImage.__tablename__ in tables) and (
            db.query(GalleryImage.id).filter_by(session_id=identifier).first()
        ):
            return False
        # The same sync transaction must apply the peer's document changes
        # first. A local edit or newly linked document must survive.
        if (Document.__tablename__ in tables) and (db.query(Document.id).filter_by(session_id=identifier).first()):
            return False
        try:
            has_headers = bool(chat.headers)
        except ValueError:
            return False
        if has_headers:
            return False
        db.execute(delete(ChatMessage).where(ChatMessage.session_id == identifier))
        if ChatMessageVersion.__tablename__ in tables:
            # The versions go with their chat.
            db.execute(delete(ChatMessageVersion).where(ChatMessageVersion.session_id == identifier))
        if ChatDeletedMessage.__tablename__ in tables:
            db.execute(delete(ChatDeletedMessage).where(ChatDeletedMessage.session_id == identifier))
        if 'myai_history_state' in tables:
            db.execute(text('DELETE FROM myai_history_state WHERE session_id = :id'), {'id': identifier})
        from myai.project_overview import forget_chat

        forget_chat(db, owner, identifier)
        db.execute(delete(Session).where(Session.id == identifier, Session.owner == owner))
        from myai.app.device_sync_store import forget_chat_bases

        forget_chat_bases(db, identifier)
        if TrashEntry.__tablename__ in tables:
            unmark_trashed(db, TRASH_CHAT, identifier)
        return True

    values = dict(incoming['values'])
    if values['folder']:
        target = db.query(Project.name).filter_by(owner=owner, id=values['folder']).one_or_none()
        if target is None:
            return False
        values['folder'] = target.name
    messages = {item['id']: item for item in values.pop('messages')}
    versions = {item['id']: item for item in values.pop(VERSIONS, ())}
    peer_deleted = set(values.pop(DELETED, ()))
    trashed = values.pop(TRASHED, False)
    if TrashEntry.__tablename__ not in tables:
        return False
    has_checkpoint = any(CHECKPOINT in item['metadata'] for item in messages.values())
    previous = {row.id: row for row in rows}
    arriving = messages.keys() | {message['id'] for item in versions.values() for message in item['messages']}
    has_deleted = ChatDeletedMessage.__tablename__ in tables
    if has_deleted:
        from myai.chat_delete import deleted_ids

        if not arriving.isdisjoint(deleted_ids(db, identifier)):
            # CA2b: what was deleted in this chat is never stored again, whatever protocol the peer speaks.
            return False
    for chunk in _chunks(arriving - previous.keys()):
        if db.query(ChatMessage.id).filter(ChatMessage.id.in_(chunk)).first() is not None:
            return False
        if ChatMessageVersion.__tablename__ in tables:
            # A stored version of another chat keeps the message: shown again, it would be there twice.
            valid = case((func.json_valid(ChatMessageVersion.messages), ChatMessageVersion.messages), else_='[]')
            items = func.json_each(valid).table_valued('value', 'type', joins_implicitly=True)
            held = func.json_extract(case((items.c.type == 'object', items.c.value), else_='{}'), '$.id')
            if (
                db.query(held)
                .select_from(ChatMessageVersion, items)
                .filter(ChatMessageVersion.session_id != identifier, held.in_(chunk))
                .first()
                is not None
            ):
                return False
    stored_versions = {}
    if ChatMessageVersion.__tablename__ not in tables:
        return False
    stored_versions = {row.id: row for row in _version_rows(db, identifier, tables)}
    for chunk in _chunks(versions.keys() - stored_versions.keys()):
        if db.query(ChatMessageVersion.id).filter(ChatMessageVersion.id.in_(chunk)).first() is not None:
            return False
    # The automation tag never travels: a message that moves between the shown conversation and a
    # stored version keeps this device's own.
    tags = {row.id: _stored_tag(row.meta_data) for row in rows}
    for row in stored_versions.values():
        tags.update((item['id'], _stored_tag(item['metadata'])) for item in stored_messages(row.messages))
    tags = {key: tag for key, tag in tags.items() if tag is not None}
    # N1 a: what the peer cannot carry stays with a message it moved or wrote again (device_chat_cards.keep_own).
    own = {row.id: (row.content, _stored_metadata(row.meta_data)) for row in rows}
    for row in stored_versions.values():
        for item in stored_messages(row.messages):
            own[item['id']] = (item['content'], _stored_metadata(item['metadata']))

    def keep_own(message):
        content, local = own.get(message['id'], (None, None))
        kept = cards.keep_own(message['metadata'], local, _text)
        if content != message['content'] or message['role'] != 'assistant':
            kept.pop('charts', None)
        return kept

    for key in ('created_at', 'last_message_at'):
        value = values[key]
        values[key] = datetime.fromisoformat(value) if value is not None else None
    values['message_count'] = len(messages)
    moved = chat is not None and (chat.folder or None) != (values['folder'] or None)
    if chat is None:
        activity = values['last_message_at'] or values['created_at']
        db.add(
            Session(
                id=identifier,
                owner=owner,
                endpoint_url='',
                headers={},
                last_accessed=activity,
                updated_at=activity,
                **values,
            )
        )
        db.flush()
    else:
        # Local model selection is coupled to the device's endpoint and headers.
        # If the remote update changed the displayed model, don't bind a new
        # model to that endpoint implicitly.
        if values['model'] != chat.model:
            try:
                if chat.endpoint_url or chat.headers:
                    return False
            except ValueError:
                return False
        db.execute(
            update(Session)
            .where(Session.id == identifier, Session.owner == owner)
            .values(
                **values,
                last_accessed=chat.last_accessed,
                updated_at=chat.updated_at,
            )
        )

    previous_messages = {item['id']: item for item in actual['values']['messages']} if actual else {}
    for message_id in previous.keys() - messages.keys():
        db.delete(previous[message_id])
    for message_id, message in messages.items():
        earlier = previous_messages.get(message_id)
        if message == earlier:
            if not has_checkpoint:
                continue
            # Older versions sorted metadata keys on write. A checkpoint also
            # hashes the model-facing JSON text of earlier source receipts,
            # where key order matters even when the dictionaries compare equal.
            receipt = message['metadata'].get('context_receipt')
            stored_receipt = earlier['metadata'].get('context_receipt')
            if json.dumps(receipt) == json.dumps(stored_receipt):
                continue
        row = previous.get(message_id)
        metadata = keep_own(message)
        if row is None:
            row = ChatMessage(id=message_id, session_id=identifier)
            db.add(row)
        # The automation tag (with the person's feedback) never travels: keep this device's own.
        if message_id in tags:
            metadata = {**metadata, AUTOMATION_TAG: tags[message_id]}
        row.role = message['role']
        row.content = message['content']
        # Let the normal chat reader validate the transferred prefix against
        # the stored messages. Its checkpoint index and revision stay local.
        row.meta_data = json.dumps(metadata, ensure_ascii=False, sort_keys=False) if metadata else None
        timestamp = message['timestamp']
        row.timestamp = datetime.fromisoformat(timestamp) if timestamp is not None else null()
        if (NOTICE in message['metadata']) and (message['role'] == 'assistant'):
            # Hinweis aufs Handy: a mark that is new or changed here, also on a message that came earlier
            # without it. The device's own answer coming back carries the mark it already has.
            notice_arrived(db, owner, identifier, message, earlier, tables)
    unchanged = {item['id']: item for item in actual['values'].get(VERSIONS, ())} if actual else {}
    for version_id in stored_versions.keys() - versions.keys():
        db.delete(stored_versions[version_id])
    for version_id, version in versions.items():
        if unchanged.get(version_id) == version:
            continue
        row = stored_versions.get(version_id)
        if row is None:
            row = ChatMessageVersion(id=version_id, session_id=identifier)
            db.add(row)
        row.parent_id = version['parent']
        row.position = version['position']
        stored = []
        for message in version['messages']:
            metadata = keep_own(message)
            if message['id'] in tags:
                metadata = {**metadata, AUTOMATION_TAG: tags[message['id']]}
            stored.append({**message, 'metadata': json.dumps(metadata, ensure_ascii=False) if metadata else None})
        row.messages = json.dumps(stored, ensure_ascii=False)
    if has_deleted:
        # A list of deleted messages works in its own chat only: one that names a message of this chat
        # from another chat (only a faulty device sent it) gives way, so that this chat can be stored,
        # synced and backed up. The message cannot come back in that other chat: it lives here now.
        for chunk in _chunks(arriving):
            db.execute(delete(ChatDeletedMessage).where(ChatDeletedMessage.message_id.in_(chunk)))
    if peer_deleted:
        from myai.chat_delete import remember

        # CA2b: this device knows from now on what the other one deleted, and keeps what it knew.
        if not has_deleted or not remember(db, identifier, peer_deleted):
            return False
        held = previous.keys() | {
            item['id'] for row in stored_versions.values() for item in stored_messages(row.messages)
        }
        if not held.isdisjoint(peer_deleted):
            from myai.chat_delete import after_peer_deletion

            db.flush()
            summarized = {key for key, message in messages.items() if CHECKPOINT in message['metadata']}
            after_peer_deletion(db, owner, identifier, peer_deleted, summarized)
    # Papierkorb: in the trash as on the other device; this device counts its own 30 days from now.
    if trashed:
        mark_trashed(db, owner, TRASH_CHAT, identifier)
    else:
        unmark_trashed(db, TRASH_CHAT, identifier)
    if chat is not None and moved:
        # AF3: the chat changed or left its project: excerpts that no project switch covers any more go.
        from myai.project_overview import prune_excerpts

        db.flush()
        prune_excerpts(db, owner)
    return True
