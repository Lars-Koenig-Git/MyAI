"""Read chats from the database into the device sync format: export, one chat, comparison."""

import json

from sqlalchemy import LargeBinary, cast, func, inspect
from sqlalchemy.orm import defer

from myai.base.database import (
    ChatDeletedMessage,
    ChatMessage,
    ChatMessageVersion,
    GalleryImage,
    Project,
    Session,
    TrashEntry,
)
from myai.chat_versions import stored_messages
from myai.conversation_context import CHECKPOINT, _checkpoint, _prefix_hash
from myai.engine import kept_steps
from myai.trash import CHAT, chat_in_trash

from myai.app import device_chat_cards as cards
from myai.app.device_attachment_refs import every_message
from myai.app.device_chat_fields import (
    AUTOMATION_TAG,
    DELETED,
    PRIVATE_CHAT_NAMES,
    TRASHED,
    TooLarge,
    VERSIONS,
    _CHAT_FIELDS,
    _MAX_CHAT_BYTES,
    _MAX_DELETED,
    _MAX_MESSAGES,
    _MAX_VERSIONS,
    _chunks,
    _owner,
    _text,
    _unique_pairs,
    _wire_size,
)
from myai.app.device_chat_normalize import normalize
from myai.app.device_chat_links import _canonical_gallery_links, _gallery_allowed, _linked_ids, _references_allowed

_CHAT_COLUMNS = _CHAT_FIELDS - {'messages'}
# So much of a chat is read; what its steps hold beyond the limit of the sync stays on this device (_fit).
_MAX_STORED_BYTES = 8 * _MAX_CHAT_BYTES


def _active_chats(owner):
    from myai.assistant import _active_sessions
    from myai.engine.agent_runs import _RUNS

    from myai.chat_versions import replacing

    active = _active_sessions.copy()
    active.update(identifier for identifier, run in _RUNS.copy().items() if run.status == 'running')
    # CA1: between hiding the shown version and saving the one that replaces it.
    active.update(replacing.copy())
    return active


def _message_sizes():
    return (
        func.count(ChatMessage.id),
        func.sum(
            func.length(cast(ChatMessage.content, LargeBinary))
            + func.coalesce(func.length(cast(ChatMessage.meta_data, LargeBinary)), 0)
        ),
    )


def _rows(db, identifier, measured=None):
    """``measured``: the count and size of the messages when already asked for all chats at once."""
    query = db.query(ChatMessage).filter_by(session_id=identifier)
    # Bound database reads before materializing text and serialized metadata.
    count, size = measured or query.with_entities(*_message_sizes()).one()
    if count > _MAX_MESSAGES or (size or 0) > _MAX_STORED_BYTES:
        raise TooLarge('chat exceeds sync limit')
    return query.populate_existing().order_by(ChatMessage.timestamp, ChatMessage.id).all()


def _version_rows(db, identifier, tables):
    """The stored versions of a chat (CA1), bounded like its messages."""
    if ChatMessageVersion.__tablename__ not in tables:
        return []
    query = db.query(ChatMessageVersion).filter_by(session_id=identifier)
    count, size = query.with_entities(
        func.count(ChatMessageVersion.id), func.sum(func.length(cast(ChatMessageVersion.messages, LargeBinary)))
    ).one()
    if count > _MAX_VERSIONS or (size or 0) > _MAX_STORED_BYTES:
        raise TooLarge('chat exceeds sync limit')
    return query.populate_existing().order_by(ChatMessageVersion.id).all()


def _deleted_rows(db, identifier, tables):
    """The identifiers deleted in a chat (CA2b), sorted."""
    if ChatDeletedMessage.__tablename__ not in tables:
        return []
    rows = db.query(ChatDeletedMessage.message_id).filter_by(session_id=identifier).limit(_MAX_DELETED + 1).all()
    if len(rows) > _MAX_DELETED:
        raise TooLarge('chat exceeds sync limit')
    return sorted(key for (key,) in rows)


def _trashed(db, identifier, tables):
    return TrashEntry.__tablename__ in tables and chat_in_trash(db, identifier)


def _fit(values):
    """A chat over the limit goes with less of what its tools brought: of other versions first, then of the oldest
    answers. Its texts all go, or the chat stays here (TooLarge). The same chat always gives the same record."""
    over = _wire_size(values) - (_MAX_CHAT_BYTES - 64 * 1024)
    if over <= 0:
        return
    shown = values['messages']
    until, summary = _checkpoint(shown)
    for left in (kept_steps.LEAST_CHARS, 0):
        for message in [*(m for item in values.get(VERSIONS, ()) for m in item['messages']), *shown]:
            events = message['metadata'].get('tool_events') if isinstance(message['metadata'], dict) else None
            for event in events if isinstance(events, list) else ():
                if over <= 0:
                    break
                if not isinstance(event, dict) or not isinstance(event.get('result'), str):
                    continue
                before = _wire_size(event)
                if left:
                    event.update(kept_steps.shortened({'result': event['result']}, len(event['result']) - left))
                else:
                    del event['result']
                over -= before - _wire_size(event)
    if summary:
        # The summary still stands for the same messages; the other device checks it against what it gets.
        marked = shown[until]['metadata']
        marked[CHECKPOINT] = {**summary, 'prefix_hash': _prefix_hash(shown[: until + 1])}
    if over > 0 and _wire_size(values) > _MAX_CHAT_BYTES:
        raise TooLarge('chat exceeds sync limit')


def _record(chat, rows, *, projects=None, gallery_db=None, versions=None, deleted=None, trashed=False):
    if chat.rag or chat.crew_member_id is not None:
        raise ValueError('unsupported local conversation settings')
    values = {key: getattr(chat, key) for key in _CHAT_COLUMNS}
    if values['folder'] and projects is not None:
        project_id = projects.get(values['folder'])
        if project_id is None:
            raise ValueError('chat has no owned project')
        values['folder'] = project_id
    for key in ('created_at', 'last_message_at'):
        if values[key] is not None:
            values[key] = values[key].isoformat()
    for key in ('total_input_tokens', 'total_output_tokens'):
        if values[key] is None:
            values[key] = 0

    def wire(identifier, role, content, stored, timestamp):
        metadata = json.loads(stored, object_pairs_hook=_unique_pairs) if stored else {}
        if isinstance(metadata, dict):
            # The automation tag (feedback „Passt so“ / „Bitte anders“) belongs to the schedule on this device.
            metadata.pop(AUTOMATION_TAG, None)
            # N1 a: „Rückgängig“ and open questions point into this device's action log.
            cards.strip_local(metadata)
            # A card that does not pass stays here; the chat goes without it.
            cards.drop_invalid(metadata, _text)
        if role == 'assistant' and isinstance(metadata, dict) and metadata.get('response_status') == 'incomplete':
            # Earlier local builds used a flag that the device protocol does not carry.
            del metadata['response_status']
            metadata['stopped'] = True
        return {'id': identifier, 'role': role, 'content': content, 'metadata': metadata, 'timestamp': timestamp}

    values['messages'] = [
        wire(
            row.id,
            row.role,
            row.content,
            row.meta_data,
            row.timestamp.isoformat() if row.timestamp is not None else None,
        )
        for row in rows
    ]
    if versions:
        values[VERSIONS] = [
            {
                'id': version.id,
                'parent': version.parent_id,
                'position': version.position,
                'messages': [
                    wire(item['id'], item['role'], item['content'], item['metadata'], item['timestamp'])
                    for item in stored_messages(version.messages)
                ],
            }
            for version in versions
        ]
    if deleted:
        values[DELETED] = list(deleted)
    if trashed:
        values[TRASHED] = True
    _fit(values)
    if gallery_db is not None:
        _canonical_gallery_links(gallery_db, chat, list(every_message({'values': values})))
    return normalize({'id': chat.id, 'kind': 'chat', 'values': values})


def _present(db, tables):
    """Asked once for all chats: the sizes of their messages and which chats have versions, deleted messages, a place
    in the trash or a picture at all. Most have none; asking each chat for each of them took a year of data ten seconds."""

    def chats_in(table, column, *conditions):
        if table.__tablename__ not in tables:
            return set()
        return {key for (key,) in db.query(column).filter(*conditions).distinct()}

    return {
        'sizes': {
            key: (count, size)
            for key, count, size in db.query(ChatMessage.session_id, *_message_sizes()).group_by(ChatMessage.session_id)
        },
        'versions': chats_in(ChatMessageVersion, ChatMessageVersion.session_id),
        'deleted': chats_in(ChatDeletedMessage, ChatDeletedMessage.session_id),
        'trash': chats_in(TrashEntry, TrashEntry.item_id, TrashEntry.kind == CHAT),
        'pictures': chats_in(GalleryImage, GalleryImage.session_id),
    }


def identifiers(db, owner, *, limit):
    _owner(owner)
    rows = (
        db.query(Session.id)
        .filter(Session.owner == owner, ~func.trim(Session.name).in_(PRIVATE_CHAT_NAMES))
        .order_by(Session.id)
        .limit(limit + 1)
        .all()
    )
    if len(rows) > limit:
        raise ValueError('chat inventory limit exceeded')
    return [identifier for (identifier,) in rows]


def export_with_blocked(
    db,
    owner,
    *,
    limit,
    known_ids=(),
    byte_budget=None,
    priority=(),
    work_links=(),
    too_large=None,
):
    """Export owned chats and block known identities with unsupported local state.

    ``too_large``: a set that gets the chats over a limit of the sync (N1 a: the device view names them).
    """
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')
    if byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0):
        raise ValueError('invalid chat byte budget')
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN')
    tables = set(inspect(connection).get_table_names())
    if not {Session.__tablename__, ChatMessage.__tablename__} <= tables:
        raise ValueError('chat schema unavailable')
    projects = dict(db.query(Project.name, Project.id).filter_by(owner=owner))
    owned = (
        db.query(Session)
        .filter(Session.owner == owner, ~func.trim(Session.name).in_(PRIVATE_CHAT_NAMES))
        .options(defer(Session.headers), defer(Session.endpoint_url))
        .populate_existing()
        .order_by(Session.id)
        .limit(2 * limit + 1)
        .all()
    )
    if len(owned) > 2 * limit:
        raise ValueError('chat export limit exceeded')
    if priority:
        positions = {identifier: index for index, identifier in enumerate(priority)}
        owned.sort(key=lambda chat: (positions.get(chat.id, len(positions)), chat.id))
    identifiers = {chat.id for chat in owned}
    known_ids = set(known_ids) - identifiers
    linked = _linked_ids(db, tables, identifiers | known_ids, owner, work_links=work_links)
    active = _active_chats(owner)
    blocked = (linked | active) & known_ids
    for chunk in _chunks(known_ids):
        blocked.update(key for (key,) in db.query(Session.id).filter(Session.id.in_(chunk)))
        blocked.update(
            key for (key,) in db.query(ChatMessage.session_id).filter(ChatMessage.session_id.in_(chunk)).distinct()
        )
    records = []
    present = _present(db, tables)
    for chat in owned:
        if chat.id in linked or chat.id in active or byte_budget == 0:
            blocked.add(chat.id)
            continue
        try:
            record = _record(
                chat,
                _rows(db, chat.id, present['sizes'].get(chat.id, (0, 0))),
                projects=projects,
                gallery_db=(db),
                versions=_version_rows(db, chat.id, tables) if chat.id in present['versions'] else [],
                deleted=_deleted_rows(db, chat.id, tables) if chat.id in present['deleted'] else [],
                trashed=chat.id in present['trash'],
            )
            pictures = chat.id in present['pictures'] or GalleryImage.__tablename__ not in tables
            if pictures and not _gallery_allowed(db, owner, record, tables):
                raise ValueError('unsupported gallery relation')
            if not _references_allowed(db, owner, record, tables):
                raise ValueError('private conversation reference')
        except (ValueError, RecursionError) as error:
            blocked.add(chat.id)
            if too_large is not None and isinstance(error, TooLarge):
                too_large.add(chat.id)
            continue
        if byte_budget is not None:
            size = _wire_size(record)
            if size > byte_budget:
                blocked.add(chat.id)
                continue
            byte_budget -= size
        records.append(record)
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('chat export limit exceeded')
    return records, sorted(blocked)


def _snapshot(db, owner, identifier, tables, *, work_links=()):
    chat = (
        db.query(Session)
        .filter_by(id=identifier)
        .options(defer(Session.headers), defer(Session.endpoint_url))
        .populate_existing()
        .one_or_none()
    )
    if (
        (chat is not None and chat.owner != owner)
        or identifier in _active_chats(owner)
        or identifier in _linked_ids(db, tables, (identifier,), owner, work_links=work_links)
    ):
        return 'blocked', chat, [], None
    try:
        rows = _rows(db, identifier)
        if chat is None:
            gallery = (GalleryImage.__tablename__ in tables) and (
                db.query(GalleryImage.id).filter_by(session_id=identifier).first()
            )
            return ('blocked' if rows or gallery else 'missing'), None, [], None
        projects = None
        projects = dict(db.query(Project.name, Project.id).filter_by(owner=owner, name=chat.folder))
        record = _record(
            chat,
            rows,
            projects=projects,
            gallery_db=(db),
            versions=(_version_rows(db, identifier, tables)),
            deleted=(_deleted_rows(db, identifier, tables)),
            trashed=_trashed(db, identifier, tables),
        )
        if not _gallery_allowed(db, owner, record, tables):
            raise ValueError('unsupported gallery relation')
        if not _references_allowed(db, owner, record, tables):
            raise ValueError('private conversation reference')
        return 'present', chat, rows, record
    except (ValueError, RecursionError):
        return 'blocked', chat, [], None


def current(db, owner, record):
    _owner(owner)
    record = normalize(record)
    tables = set(inspect(db.connection()).get_table_names())
    status, _, _, stored = _snapshot(db, owner, record['id'], tables)
    if status != 'present':
        return status
    return 'same' if stored == record else 'different'
