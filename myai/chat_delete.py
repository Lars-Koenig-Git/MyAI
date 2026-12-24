"""Löschen im Chat (CA2b): eine Frage und ihre Antwort gehen, auf allen Geräten.

Deleted is what the chat shows at that place: the question with everything up to the next question,
and every other version of that question and of its answers together with all that followed only
there. Versions of the message after the deleted place stay and follow the message before it.

``chat_deleted_messages`` keeps the identifiers of what was deleted, never text. They travel with the
chat in the device sync (protocol 31, outside its hash): a device that still holds such a message
deletes it too, and no device stores one again, whatever an older device or an older backup still has.
"""

import json
import threading
import weakref
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import case, func, inspect, text

from myai.base.database import ChatDeletedMessage, ChatMessage, ChatMessageVersion, GalleryImage, Session
from myai.chat_versions import GONE, _lock, _require_idle, _rows, heal, stored_messages

MAX_DELETED = 10_000
_CHECKPOINT = 'myai_compaction'
# What a chat is called while nothing has been asked in it.
EMPTY_NAME = 'Neuer Chat'
CHANGED = 'Der Chat hat sich gerade geändert. Bitte tippe noch einmal auf „Löschen“.'


def _name_from(content):
    """The name a chat gets by itself from its first question (as ``myai.assistant`` sets it)."""
    from myai.chat_quote import split

    return (split(content)[1] or '')[:60]


def _names_from(content):
    """Every name a chat may have got by itself from this question.

    The name is the beginning of what the person sent. A quote added with „Zitieren“ is not part
    of that, but lines the person typed with „>“ themselves are, and both are stored alike.
    """
    return {_name_from(content), (content or '')[:60]}


@dataclass(frozen=True)
class Forgotten:
    # Every identifier that is deleted in this chat now, also those this device never held.
    ids: frozenset
    # Whether a stored message went.
    changed: bool
    # Files the deleted messages referred to; they go only if nothing else refers to them.
    uploads: frozenset


def _db():
    from myai.assistant import SessionLocal

    return SessionLocal


def _has_table(db):
    return ChatDeletedMessage.__tablename__ in inspect(db.connection()).get_table_names()


def deleted_ids(db, session_id):
    """The identifiers deleted in this chat, sorted."""
    return sorted(
        identifier for (identifier,) in db.query(ChatDeletedMessage.message_id).filter_by(session_id=session_id)
    )


def known(db, identifiers):
    """Those of these identifiers that are deleted, in whatever chat."""
    found, identifiers = set(), list(identifiers)
    for start in range(0, len(identifiers), 256):
        part = identifiers[start : start + 256]
        found.update(
            key for (key,) in db.query(ChatDeletedMessage.message_id).filter(ChatDeletedMessage.message_id.in_(part))
        )
    return found


def elsewhere(db, session_id, identifiers):
    """Those of these identifiers that are a message of another chat, shown there or kept in a version."""
    found, identifiers = set(), list(identifiers)
    valid = case((func.json_valid(ChatMessageVersion.messages), ChatMessageVersion.messages), else_='[]')
    items = func.json_each(valid).table_valued('value', 'type', joins_implicitly=True)
    held = func.json_extract(case((items.c.type == 'object', items.c.value), else_='{}'), '$.id')
    for start in range(0, len(identifiers), 256):
        part = identifiers[start : start + 256]
        shown = db.query(ChatMessage.id).filter(ChatMessage.session_id != session_id, ChatMessage.id.in_(part))
        kept = (
            db.query(held)
            .select_from(ChatMessageVersion, items)
            .filter(ChatMessageVersion.session_id != session_id, held.in_(part))
        )
        found.update(key for (key,) in shown)
        found.update(key for (key,) in kept)
    return found


def remember(db, session_id, identifiers):
    """Keep these identifiers as deleted in this chat; returns False when the chat cannot hold more.

    What is deleted in a chat says nothing about another chat: an identifier that is a message of
    another chat is not kept (only a faulty device sends one).
    """
    new = set(identifiers)
    new -= known(db, new)
    new -= elsewhere(db, session_id, new)
    count = db.query(func.count(ChatDeletedMessage.message_id)).filter_by(session_id=session_id).scalar()
    if count + len(new) > MAX_DELETED:
        return False
    db.add_all(ChatDeletedMessage(session_id=session_id, message_id=identifier) for identifier in sorted(new))
    return True


def deleted_in(db, owner, message_id):
    """The chat of this account in which ``message_id`` was deleted, if any."""
    return (
        db.query(ChatDeletedMessage.session_id)
        .join(Session, Session.id == ChatDeletedMessage.session_id)
        .filter(ChatDeletedMessage.message_id == message_id, Session.owner == owner)
        .scalar()
    )


def _metadata(stored):
    try:
        value = json.loads(stored) if stored else {}
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _uploads(content, stored):
    """The uploaded files one stored message refers to."""
    from myai.base.attachment_refs import attachment_refs_from_metadata
    from myai.engine.upload_handler import extract_internal_upload_ids, is_valid_upload_id

    found = set(extract_internal_upload_ids(content))
    metadata = _metadata(stored)
    if metadata:
        found.update(extract_internal_upload_ids(metadata))
        refs = metadata.get('attachment_refs')
        # MyAI keeps the files of a question as ``attachment_refs``; older chats as ``attachments``.
        for ref in [*(refs if isinstance(refs, list) else ()), *attachment_refs_from_metadata(metadata)]:
            if isinstance(ref, dict):
                found.add(str(ref.get('attachment_id') or '').strip())
    return {identifier for identifier in found if is_valid_upload_id(identifier)}


def _cleaned(stored, gone, *, summary):
    """The stored metadata of a message that stays, without what refers to deleted messages.

    A summary of the conversation (``summary``: this one covers a deleted message) goes, the next turn
    writes a new one; a memory proposal that quotes a deleted question goes too. Returns the text
    unchanged where nothing applies.
    """
    metadata = _metadata(stored)
    if not metadata:
        return stored
    changed = False
    if summary and _CHECKPOINT in metadata:
        del metadata[_CHECKPOINT]
        changed = True
    proposals = metadata.get('memory_proposals')
    if isinstance(proposals, list):
        kept = [item for item in proposals if not (isinstance(item, dict) and item.get('source_message_id') in gone)]
        if len(kept) != len(proposals):
            changed = True
            if kept:
                metadata['memory_proposals'] = kept
            else:
                del metadata['memory_proposals']
    if not changed:
        return stored
    return json.dumps(metadata, ensure_ascii=False) if metadata else None


def _scrub_search_index(db):
    """The search index forgets the words too.

    With FTS5 ``secure-delete`` (SQLite 3.42 and newer, set in ``_migrate_chat_messages_fts``) the index
    overwrites what it removes. Without it the index is written anew, which drops the removed words.
    """
    connection = db.connection()
    if connection.dialect.name != 'sqlite':
        return
    if connection.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'chat_messages_fts_config'")).first() is None:
        return
    secure = connection.execute(text("SELECT v FROM chat_messages_fts_config WHERE k = 'secure-delete'")).scalar()
    if not secure:
        connection.execute(text("INSERT INTO chat_messages_fts(chat_messages_fts) VALUES('optimize')"))


def forget(db, owner, session_id, identifiers):
    """Delete these messages wherever this chat keeps them, with the versions that hang on them.

    Runs in the caller's transaction and under the chat lock. Used alike for the person's own
    „Löschen“ and for what another device deleted.
    """
    gone = {identifier for identifier in identifiers if isinstance(identifier, str) and identifier}
    # A list of deleted messages works in its own chat only.
    gone -= elsewhere(db, session_id, gone)
    rows = _rows(db, session_id)
    place = {row.id: index for index, row in enumerate(rows)}
    versions = []
    for row in db.query(ChatMessageVersion).filter_by(session_id=session_id).order_by(ChatMessageVersion.id):
        try:
            versions.append((row, stored_messages(row.messages)))
        except ValueError:
            versions.append((row, None))

    def follows_deleted(parent):
        if parent is not None and parent not in place:
            # It hangs on a message inside another version.
            return parent in gone
        index = 0 if parent is None else place[parent] + 1
        # A version of a deleted message: the chat shows that message in its place.
        return index < len(rows) and rows[index].id in gone

    doomed = set()
    again = True
    while again:
        again = False
        for row, messages in versions:
            if row.id in doomed:
                continue
            if messages is None:
                # Unreadable: it goes if it may hold a deleted message.
                held = [identifier for identifier in gone if json.dumps(identifier) in (row.messages or '')]
                if not held and not follows_deleted(row.parent_id):
                    continue
                messages = []
            if follows_deleted(row.parent_id) or all(item['id'] in gone for item in messages):
                doomed.add(row.id)
                gone.update(item['id'] for item in messages)
                again = True

    removed = [row for row in rows if row.id in gone]
    changed = bool(removed or doomed) or any(
        item['id'] in gone for row, messages in versions if row.id not in doomed for item in messages or ()
    )
    uploads = set()
    # The names this chat may have got by itself from a question that goes now.
    names = set()
    for row in removed:
        uploads |= _uploads(row.content, row.meta_data)
        if row.role == 'user':
            names |= _names_from(row.content)
        db.delete(row)
    first = min((place[row.id] for row in removed), default=len(rows))
    taken = {}
    for row, _ in versions:
        if row.id not in doomed and row.parent_id not in gone:
            taken.setdefault(row.parent_id, set()).add(row.position)
    for row, messages in versions:
        if row.id in doomed:
            for item in messages or ():
                uploads |= _uploads(item['content'], item['metadata'])
                if item['role'] == 'user':
                    names |= _names_from(item['content'])
            db.delete(row)
            continue
        if row.parent_id in gone:
            # A version of the message after the deleted place: it follows the message before it now.
            index = place[row.parent_id]
            while index >= 0 and rows[index].id in gone:
                index -= 1
            row.parent_id = rows[index].id if index >= 0 else None
            used = taken.setdefault(row.parent_id, set())
            if row.position in used:
                row.position = max(used) + 1
            used.add(row.position)
        if messages is None or not changed:
            continue
        kept = []
        for item in messages:
            if item['id'] in gone:
                uploads |= _uploads(item['content'], item['metadata'])
                if item['role'] == 'user':
                    names |= _names_from(item['content'])
            else:
                # A summary kept in another version may tell what was said at the deleted place.
                kept.append({**item, 'metadata': _cleaned(item['metadata'], gone, summary=True)})
        if kept != messages:
            row.messages = json.dumps(kept, ensure_ascii=False)
    if changed:
        for index, row in enumerate(rows):
            if row.id not in gone:
                # So may a summary written after the deleted place.
                cleaned = _cleaned(row.meta_data, gone, summary=index > first)
                if cleaned != row.meta_data:
                    row.meta_data = cleaned
    if not remember(db, session_id, gone):
        raise HTTPException(409, 'In diesem Chat wurde schon sehr viel gelöscht. Lösche besser den ganzen Chat.')
    if changed:
        from myai.phone_notices import forget_messages

        forget_messages(db, owner, gone)
        db.flush()
        count, last = (
            db.query(func.count(ChatMessage.id), func.max(ChatMessage.timestamp)).filter_by(session_id=session_id).one()
        )
        chat = db.query(Session).filter_by(id=session_id, owner=owner).one()
        chat.message_count = count
        chat.last_message_at = last or chat.created_at
        if chat.name in names:
            # The chat still carries the beginning of a deleted question as its name: it would stay in
            # the list of chats, on every device and in every backup. A name the person chose stays.
            first = next((row for row in rows if row.id not in gone and row.role == 'user'), None)
            chat.name = (_name_from(first.content) if first is not None else '') or EMPTY_NAME
        _scrub_search_index(db)
    db.flush()
    return Forgotten(frozenset(gone), changed, frozenset(uploads))


def after_peer_deletion(db, owner, session_id, gone, summarized):
    """Device sync took a chat in which the other device deleted messages this one held.

    The rows are written already. What this device alone keeps about them goes here: summaries of
    the conversation that the record did not bring (they may tell what was said; ``summarized`` are
    the messages whose summary came with it), the notice on the phone and the words in the search index.
    """
    for row in _rows(db, session_id):
        if row.id not in summarized:
            cleaned = _cleaned(row.meta_data, gone, summary=True)
            if cleaned != row.meta_data:
                row.meta_data = cleaned
    for row in db.query(ChatMessageVersion).filter_by(session_id=session_id):
        try:
            messages = stored_messages(row.messages)
        except ValueError:
            continue
        cleaned = [{**item, 'metadata': _cleaned(item['metadata'], gone, summary=True)} for item in messages]
        if cleaned != messages:
            row.messages = json.dumps(cleaned, ensure_ascii=False)
    from myai.phone_notices import forget_messages

    forget_messages(db, owner, gone)
    db.flush()
    _scrub_search_index(db)


def _turn(rows, message_id):
    """``(start, end, kind)`` of what „Löschen“ at this message deletes; ``end`` is exclusive.

    The question with everything up to the next question; a message of MyAI that does not answer a
    question directly goes alone.
    """
    index = next((i for i, row in enumerate(rows) if row.id == message_id), None)
    if index is None or rows[index].role not in ('user', 'assistant'):
        raise HTTPException(404, GONE)
    if rows[index].role == 'assistant':
        if not index or rows[index - 1].role != 'user':
            return index, index + 1, 'answer'
        index -= 1
    end = index + 1
    while end < len(rows) and rows[end].role != 'user':
        end += 1
    return index, end, 'pair' if end > index + 1 else 'question'


def _require_chat(db, owner, session_id):
    chat = db.query(Session.mode).filter_by(id=session_id, owner=owner).first()
    if chat is None:
        raise HTTPException(404, 'Gespräch nicht gefunden')
    if chat.mode not in (None, 'chat'):
        raise HTTPException(409, 'In diesem Gespräch lässt sich nur der ganze Chat löschen.')


def _has_images(db, owner, session_id, rows):
    """Whether these messages show a picture that also lies in the gallery (it stays there)."""
    found = set()
    for row in rows:
        metadata = _metadata(row.meta_data) or {}
        for ref in metadata.get('attachment_refs') or ():
            if isinstance(ref, dict) and isinstance(ref.get('gallery_id'), str):
                found.add(ref['gallery_id'])
        for event in metadata.get('tool_events') or ():
            if isinstance(event, dict) and isinstance(event.get('image_id'), str):
                found.add(event['image_id'])
    if not found or GalleryImage.__tablename__ not in inspect(db.connection()).get_table_names():
        return False
    return (
        db.query(GalleryImage.id)
        .filter(GalleryImage.id.in_(found), GalleryImage.owner == owner, GalleryImage.is_active.isnot(False))
        .first()
        is not None
    )


def _other_versions(db, session_id, rows, start, end):
    """How many other versions of the question and of its answers go with these messages."""
    parents = {rows[start - 1].id if start else None, *(row.id for row in rows[start : end - 1])}
    return sum(
        1 for (parent,) in db.query(ChatMessageVersion.parent_id).filter_by(session_id=session_id) if parent in parents
    )


def preview(owner, session_id, message_id):
    """What the question before deleting says: which messages go, whether versions and pictures are involved."""
    heal(owner, session_id)
    with _db()() as db:
        _require_chat(db, owner, session_id)
        rows = _rows(db, session_id)
        start, end, kind = _turn(rows, message_id)
        return {
            'kind': kind,
            'message_ids': [row.id for row in rows[start:end]],
            'versions': _other_versions(db, session_id, rows, start, end),
            'images': _has_images(db, owner, session_id, rows[start:end]),
        }


def delete(owner, session_id, message_id, *, upload_handler=None, expected=None):
    """„Löschen“ at a message: its question and answer go with their other versions.

    ``expected``: the ``message_ids`` and ``versions`` the question before it showed (``preview``).
    If the chat has changed since (another device, a new version), nothing is deleted.
    """
    heal(owner, session_id)
    sessions = _db()
    with _lock():
        _require_idle(owner, session_id)
        with sessions.begin() as db:
            _require_chat(db, owner, session_id)
            rows = _rows(db, session_id)
            start, end, kind = _turn(rows, message_id)
            named = [row.id for row in rows[start:end]]
            if expected is not None and expected != {
                'message_ids': named,
                'versions': _other_versions(db, session_id, rows, start, end),
            }:
                raise HTTPException(409, CHANGED)
            done = forget(db, owner, session_id, named)
    # The deletion is saved. Its files go without holding up the other chats, older ones beside it.
    remove_files(owner, done.uploads, upload_handler, sessions)
    tidy_later(upload_handler, owner, sessions=sessions)
    return {'kind': kind, 'deleted': sorted(done.ids)}


def _referenced(owner, identifiers, sessions, data_dir):
    """Which of these uploads of one account anything still names. A look that fails raises.

    One look for all of them, however many. Two parts, and either one keeps a file. The wide one:
    the text of every row of every table and of every memory, whatever account. The exact one:
    what a backup of this account collects as its file references, with the backup's own
    collector, so that the two never drift apart.
    """
    from myai import backup_archive, backup_files

    wanted = set(identifiers)
    if not wanted:
        return set()
    _, memories, _ = backup_archive._stores(data_dir)
    told = json.dumps(memories, ensure_ascii=False)
    found = {name for name in wanted if name in told}
    with (sessions or _db())() as db:
        connection = db.connection()
        if connection.dialect.name != 'sqlite':
            raise RuntimeError('unknown database: file references cannot be looked up')
        for table in inspect(connection).get_table_names():
            # library_files only says where a file lies in the MyAI-Ordner (myai.library); it names nothing.
            if table.startswith(('chat_messages_fts', 'sqlite_')) or table == 'library_files':
                continue
            columns = [
                row[1]
                for row in connection.exec_driver_sql(f'PRAGMA table_info("{table}")')
                if not any(kind in (row[2] or '').upper() for kind in ('INT', 'REAL', 'FLOA', 'DOUB', 'BOOL', 'DATE'))
            ]
            open_names = sorted(wanted - found)
            if not columns or not open_names:
                continue
            as_bytes = [name.encode() for name in open_names]
            chosen = ', '.join(f'"{column}"' for column in columns)
            # Every value is read once and asked for every name: the cost of the database is paid
            # once per look, not once per file.
            for row in connection.exec_driver_sql(f'SELECT {chosen} FROM "{table}"'):
                for value in row:
                    if value is None:
                        continue
                    if isinstance(value, (bytes, bytearray, memoryview)):
                        found.update(name for name, raw in zip(open_names, as_bytes) if raw in bytes(value))
                    else:
                        value = value if isinstance(value, str) else str(value)
                        found.update(name for name in open_names if name in value)
        if wanted - found:
            # A chat in the Papierkorb still names its files: they stay until it goes for good.
            records = backup_archive._select_records(db, owner, with_trash=True)
            records['memories'] = [item for item in memories if item.get('owner') == owner]
            found |= backup_files.referenced_upload_ids(records) & wanted
    return found


def _remove(uploads_by_owner, upload_handler, sessions):
    """Remove the uploads nothing names any more, of each account under its own name.

    The index rows are read first, then everything is looked up in one go without holding the
    upload index (uploading and sending go on meanwhile), and only then each file is removed under
    the index's lock, if its row is still the one that was read. That is as safe against a file
    being taken into use meanwhile as looking under the lock: a file old enough to be removed gets
    a new time in its row whenever it is uploaded again or reserved for a message, so its row has
    changed and it stays; a file used so recently that its row needs no new time is never removed.
    In doubt a file stays: a missing file that something still uses would break every backup.
    The memories lie beside the upload folder, as the backup expects them.
    """
    import logging
    import os

    if upload_handler is None or not any(uploads_by_owner.values()):
        return 0
    log = logging.getLogger(__name__)
    data_dir = os.path.dirname(os.path.abspath(upload_handler.upload_dir))
    removed = 0
    for owner, uploads in sorted(uploads_by_owner.items()):
        try:
            seen = upload_handler.rows_of(owner, sorted(uploads))
            names = {name for row in seen.values() for name in (row['id'], *row['aliases'])}
            named = _referenced(owner, names, sessions, data_dir)
        except Exception:
            # Not "it is named": a file that waits to be tidied would lose its note for good.
            log.warning('Ob eine Datei noch gebraucht wird, ließ sich nicht klären. Sie bleibt.', exc_info=True)
            continue
        for identifier, row in sorted(seen.items()):
            try:
                removed += bool(
                    upload_handler.remove_unreferenced(
                        identifier, owner=owner, referenced=lambda ids: not named.isdisjoint(ids), seen=row
                    )
                )
            except Exception:
                log.warning('Eine Datei zu einer gelöschten Nachricht blieb liegen.', exc_info=True)
    return removed


def remove_files(owner, uploads, upload_handler, sessions=None):
    """After the deletion is saved: uploaded files that nothing refers to any more go too."""
    return _remove({owner: set(uploads)}, upload_handler, sessions)


# What one pass takes; the rest waits for the next occasion.
TIDY_AT_ONCE = 25


def tidy(upload_handler, owner=None, *, sessions=None):
    """Nachräumen: a file that stayed only because it had just been used is looked at again.

    ``remove_files`` leaves such a file noted in the upload index (no name, no text: the time in
    the file's own row). Once its day is over, the same check as then decides: nothing names it
    and nobody used it again, so it goes; something names it, so the note goes and the file stays.
    Whatever goes wrong here stays here: the file stays and the caller goes on. Not while a backup
    is made or restored. Callers start it with ``tidy_later``.
    """
    import logging

    from myai.app.backup_gate import BackupBusy, gate

    try:
        released = getattr(upload_handler, 'released', None)
        due = {}
        for file_owner, identifier in released(owner)[:TIDY_AT_ONCE] if released else ():
            due.setdefault(file_owner, set()).add(identifier)
        if not due:
            return 0
        with gate.request():
            return _remove(due, upload_handler, sessions)
    except BackupBusy:
        pass
    except Exception:
        logging.getLogger(__name__).warning('Das Nachräumen gelöschter Dateien blieb liegen.', exc_info=True)
    return 0


_passes = weakref.WeakKeyDictionary()
_passes_lock = threading.Lock()


def tidy_later(upload_handler, owner=None, *, sessions=None):
    """Start ``tidy`` beside the caller, who does not wait for it: the start of MyAI (every
    account), each „Löschen“ and each device sync (that account).

    At most one pass at a time per upload folder. A call during a pass is made up for once when
    the pass is over, however many calls came. Returns whether a pass was started.
    """
    if upload_handler is None:
        return False
    with _passes_lock:
        state = _passes.setdefault(upload_handler, {'running': False, 'waiting': None})
        if state['running']:
            waiting = state['waiting']
            # Calls for two accounts are made up for with one pass for every account.
            state['waiting'] = (owner if waiting is None or waiting[0] == owner else None, sessions)
            return False
        state['running'] = True

    def run(owner, sessions):
        while True:
            tidy(upload_handler, owner, sessions=sessions)
            with _passes_lock:
                waiting, state['waiting'] = state['waiting'], None
                if waiting is None:
                    state['running'] = False
                    return
            owner, sessions = waiting

    # Not a daemon: a pass that has taken a file out of the index also removes it before MyAI ends.
    threading.Thread(target=run, args=(owner, sessions), name='myai-nachraeumen').start()
    return True


def _has_work(db, owner, session_id):
    """Whether this conversation belongs to a saved task (there, only the whole conversation is deleted)."""
    from myai.base.database import AgentWork

    if AgentWork.__tablename__ not in inspect(db.connection()).get_table_names():
        return False
    return db.query(AgentWork.id).filter_by(owner=owner, session_id=session_id).first() is not None


def sweep(owner, deleted_by_chat, *, sessions=None, upload_handler=None, files=None):
    """After a device sync: what the other device deleted goes here too, also in a chat that did not merge.

    ``deleted_by_chat``: per chat the identifiers the other device has deleted. ``files``: per chat
    the uploads its deleted messages named before the sync. A chat that is being answered right now
    is left for the next sync. Returns the number of chats in which a message went.
    """
    from myai.app.device_chat_records import _active_chats

    changed = 0
    uploads = set()
    for session_id, identifiers in sorted(deleted_by_chat.items()):
        named = set((files or {}).get(session_id, ()))
        try:
            with _lock():
                with (sessions or _db()).begin() as db:
                    if not _has_table(db):
                        break
                    chat = db.query(Session.mode).filter_by(id=session_id, owner=owner).first()
                    # As for the person's own „Löschen“: only in a normal chat. A conversation that
                    # belongs to a research report or a saved task keeps every message.
                    if chat is None or chat.mode not in (None, 'chat') or _has_work(db, owner, session_id):
                        continue
                    if set(identifiers) - set(deleted_ids(db, session_id)):
                        if session_id in _active_chats(owner):
                            continue
                        done = forget(db, owner, session_id, identifiers)
                        named |= done.uploads
                        changed += done.changed
            uploads |= named
        except HTTPException:
            continue
    # One look for the files of every chat, after the chats are saved.
    remove_files(owner, uploads, upload_handler, sessions)
    return changed
