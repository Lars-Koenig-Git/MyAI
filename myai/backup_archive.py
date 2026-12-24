"""Owner-scoped existing data export and restore planning.

The caller provides authentication, exclusive quiescence and a durable restore
journal. The file adapter validates and stages owned file-backed data. No cloud
I/O or encryption belongs in this module.
"""

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path
import re

from myai.app.document_proposal_fields import validate_saved_proposal

FORMAT = "myai-user-data"
VERSION = 19
_PACKAGE_TABLE = "package_data"
_ERASED_TABLE = "package_erased"
_PACKAGE_TABLES = (_PACKAGE_TABLE, _ERASED_TABLE)
_LABEL_TABLE = "photo_labels"  # the person's own words for photos, keyed by content (no owner-wide id)
_CHOICE_TABLE = "project_table_choices"
_READING_TABLE = "project_table_readings"
_CLEARED_TABLE = "project_table_cleared"  # when the person last cleared all files, per project
_FILE_TABLE = "project_table_files"
_UPDATE_TABLE = "project_table_updates"
_COPY_TABLE = "project_table_copies"  # only where a normal file's bytes lie among the archive's uploads
_VIEW_TABLE = "project_table_views"  # 14c: the views kept of tables, their versions and results
_VIEW_VERSION_TABLE = "project_table_view_versions"
_RESULT_TABLE = "project_table_results"
_PROJECT_PARTS = (_CHOICE_TABLE, _READING_TABLE, _CLEARED_TABLE, _FILE_TABLE, _UPDATE_TABLE, _VIEW_TABLE,
                  _VIEW_VERSION_TABLE, _RESULT_TABLE)  # fmt: skip
_TABLE_PARTS = (*_PROJECT_PARTS, _COPY_TABLE)
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_FILES = 512
MAX_RECORDS_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}(?:\.[A-Za-z0-9]{1,16})?\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_KINDS = frozenset({"upload", "upload_vision", "generated_image", "skill_bundle"})


class ArchiveError(ValueError):
    """The supplied archive is malformed or exceeds an envelope limit."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveError("duplicate JSON key")
        result[key] = value
    return result


def _finite_constant(_value):
    raise ArchiveError("non-finite JSON number")


def validate_envelope(raw):
    """Parse and check the envelope, returning data and decoded file bytes.

    Logical identifiers are opaque; they are never destination file paths.
    Record contents remain untrusted and require a separate schema validator.
    Neither this function nor successful validation authorizes a restore.
    """
    if not isinstance(raw, bytes) or len(raw) > MAX_ARCHIVE_BYTES:
        raise ArchiveError("invalid archive size or type")
    try:
        obj = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_finite_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ArchiveError("invalid archive JSON") from exc
    if not isinstance(obj, dict) or set(obj) != {"format", "version", "source_owner", "manifest", "records", "files"}:
        raise ArchiveError("invalid envelope fields")
    if obj["format"] != FORMAT or type(obj["version"]) is not int or obj["version"] != VERSION:
        raise ArchiveError("unsupported archive format")
    if not isinstance(obj["source_owner"], str) or not obj["source_owner"] or len(obj["source_owner"]) > 256:
        raise ArchiveError("invalid source owner")
    expected = {"included", "excluded", "omitted_files"}
    if not isinstance(obj["manifest"], dict) or set(obj["manifest"]) != expected:
        raise ArchiveError("invalid manifest")
    for key in ("included", "excluded"):
        value = obj["manifest"][key]
        if (
            not isinstance(value, list)
            or len(value) > 128
            or any(not isinstance(v, str) or not v or len(v) > 128 for v in value)
            or len(set(value)) != len(value)
        ):
            raise ArchiveError("invalid manifest entries")
    if set(obj["manifest"]["included"]) & set(obj["manifest"]["excluded"]):
        raise ArchiveError("contradictory manifest")
    if not isinstance(obj["records"], dict):
        raise ArchiveError("invalid records")
    try:
        records_size = len(json.dumps(obj["records"], ensure_ascii=True, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ArchiveError("invalid records") from exc
    if records_size > MAX_RECORDS_BYTES:
        raise ArchiveError("records too large")
    files = obj["files"]
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise ArchiveError("invalid file count")
    decoded = {}
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"kind", "logical_id", "sha256", "content_base64"}:
            raise ArchiveError("invalid file entry")
        kind, ident, digest, content = (entry[k] for k in ("kind", "logical_id", "sha256", "content_base64"))
        if (
            not isinstance(kind, str)
            or kind not in _KINDS
            or not isinstance(ident, str)
            or not _ID.fullmatch(ident)
            or not isinstance(digest, str)
            or not _HASH.fullmatch(digest)
            or not isinstance(content, str)
            or len(content) > 4 * ((MAX_FILE_BYTES + 2) // 3)
        ):
            raise ArchiveError("invalid file metadata")
        key = (kind, ident)
        if key in decoded:
            raise ArchiveError("duplicate file identifier")
        try:
            data = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ArchiveError("invalid file encoding") from exc
        if len(data) > MAX_FILE_BYTES or hashlib.sha256(data).hexdigest() != digest:
            raise ArchiveError("file integrity check failed")
        decoded[key] = data
    return obj, decoded


# The calling boundary authenticates the target account and must stop concurrent
# readers and writers before collect/prepare/apply. The caller also journals all
# mutable_paths and the SQLite database before invoking apply().
class RestoreConflict(ArchiveError):
    """The target is nonempty or an identifier is already in use (HTTP 409)."""


class UnsupportedData(ArchiveError):
    """Data needs a file/reference adapter or a migration not yet available."""


@dataclass(frozen=True)
class RestorePlan:
    mutable_paths: tuple
    apply: object


_PREF_KEYS = frozenset(
    {
        "memory_enabled",
        "skills_enabled",
        "myai_memory_writes",
        "myai_memory_semantic",
        "myai_memory_threshold",
        "myai_memory_context_chars",
        "myai_context_auto_compact",
        "myai_context_compact_at",
        "myai_context_windows",
        "persona_custom",
        "persona_templates",
        "myai_model_roles",
        "myai_assistant_name",
        "myai_persona_models",
        # Web access off stays off after a restore, and the chosen search service stays chosen.
        "myai_web_enabled",
        "myai_search_provider",
        "myai_searxng_url",
        # The site lists under Websuche („Nie besuchen“, „Nur bestimmte Seiten besuchen“).
        "myai_web_never",
        "myai_web_only",
        "myai_web_allowed",
        # The page „Über dich“ (myai.about_me), checked like the device sync does.
        "myai_about_me",
        # Page „Wissen und Verhalten“: may MyAI look things up in the earlier chats?
        "myai_previous_chats",
        # Page „Wissen und Verhalten“: the prompts the person changed (myai.prompts), checked like the device sync does.
        "myai_prompts",
    }
)
_WORK_TABLES = ("agent_work", "agent_work_inputs")
_LITERATURE_TABLES = ("project_literature", "project_literature_searches", "project_literature_removed")
_TABLES = (
    "sessions",
    "chat_messages",
    "projects",
    "notes",
    "calendars",
    "calendar_events",
    "documents",
    "document_versions",
    "gallery_albums",
    "gallery_images",
    *_WORK_TABLES,
    "contacts",
    "document_proposals",
    "project_sources",
    "chat_message_versions",
    "project_events",
    "chat_deleted_messages",
    *_LITERATURE_TABLES,
    "photo_albums",
    "photo_album_excluded",
)
_COLLECTIONS = _TABLES + _PACKAGE_TABLES + _TABLE_PARTS + (_LABEL_TABLE,)
_EXCLUDED = frozenset(
    {
        "credentials",
        "local_auth",
        "global_configuration",
        "oauth_tokens",
        "session_headers",
        "session_endpoint_url",
        "external_calendars",
        "external_contacts",
        "device_editor_drafts",
        "unlisted_preferences",
    }
)


def _models():
    from myai.base.database import (
        Session,
        ChatMessage,
        Project,
        Note,
        CalendarCal,
        CalendarEvent,
        Document,
        DocumentVersion,
        GalleryAlbum,
        GalleryImage,
        AgentWork,
        AgentWorkInput,
        Contact,
        DocumentProposal,
        ProjectEvent,
        ProjectSource,
        ChatMessageVersion,
        ChatDeletedMessage,
        ProjectLiterature,
        ProjectLiteratureSearch,
        ProjectLiteratureRemoved,
        PhotoAlbum,
        PhotoAlbumExcluded,
    )

    return dict(
        zip(
            _TABLES,
            (
                Session,
                ChatMessage,
                Project,
                Note,
                CalendarCal,
                CalendarEvent,
                Document,
                DocumentVersion,
                GalleryAlbum,
                GalleryImage,
                AgentWork,
                AgentWorkInput,
                Contact,
                DocumentProposal,
                ProjectSource,
                ChatMessageVersion,
                ProjectEvent,
                ChatDeletedMessage,
                ProjectLiterature,
                ProjectLiteratureSearch,
                ProjectLiteratureRemoved,
                PhotoAlbum,
                PhotoAlbumExcluded,
            ),
        )
    )


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 256:
        raise ArchiveError("invalid authenticated owner")


def _read_json(path, empty):
    from myai.base.atomic_io import read_json_bytes

    if path.is_symlink():
        raise ArchiveError("store is a symlink")
    if not path.exists():
        return empty
    try:
        data = read_json_bytes(path)
        if len(data) > MAX_RECORDS_BYTES:
            raise ArchiveError("store too large")
        return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_finite_constant)
    except ArchiveError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise ArchiveError("unreadable or corrupt store") from exc


def _stores(data_dir):
    base = Path(data_dir)
    if base.is_symlink() or not base.is_dir():
        raise ArchiveError("invalid data directory")
    memories = _read_json(base / "memory.json", [])
    prefs = _read_json(base / "user_prefs.json", {"_users": {}})
    if not isinstance(memories, list) or any(not isinstance(m, dict) for m in memories):
        raise ArchiveError("invalid memory store")
    if any(not isinstance(m.get("owner"), str) or not m["owner"].strip() for m in memories):
        raise UnsupportedData("ownerless memories require migration")
    if not isinstance(prefs, dict) or (prefs and (set(prefs) != {"_users"} or not isinstance(prefs["_users"], dict))):
        raise UnsupportedData("legacy or invalid preferences require migration")
    users = prefs.get("_users", {})
    if any(not isinstance(k, str) or not k.strip() or not isinstance(v, dict) for k, v in users.items()):
        raise ArchiveError("invalid user preferences")
    return base, memories, users


# Columns that belong to this device only and never go into a backup.
_LOCAL_COLUMNS = {
    "project_table_files": {"came"},
    "agent_work": {"persona"},
    "sessions": {"headers", "endpoint_url"},
}


def _attributes(model):
    # Attribute names differ from SQL names for e.g. ChatMessage.meta_data.
    from sqlalchemy import inspect

    local = _LOCAL_COLUMNS.get(model.__tablename__, set())
    return {prop.key: prop.columns[0] for prop in inspect(model).column_attrs if prop.key not in local}


def _row(row):
    values = {}
    for key, column in _attributes(type(row)).items():
        value = getattr(row, key)
        values[key] = value.isoformat() if isinstance(value, datetime) else value
    return values


def _trashed_chats(session):
    """The chats in the Papierkorb (myai_trash); none in a database from before it."""
    from sqlalchemy import inspect as inspect_db

    from myai.base.database import TrashEntry

    if not inspect_db(session.connection()).has_table(TrashEntry.__tablename__):
        return set()
    return {key for (key,) in session.query(TrashEntry.item_id).filter(TrashEntry.kind == "chat")}


def _select_records(session, owner, *, with_trash=False):
    """What a backup of this account carries.

    Chats in the Papierkorb are not part of it: their messages and versions stay out,
    whatever names them (a document, picture, note or agent work saved from the chat) keeps itself
    but loses the link. ``with_trash`` keeps them, for the look whether a file is still named.
    """
    from sqlalchemy import or_

    m = _models()
    owned = {}
    trashed = set() if with_trash else _trashed_chats(session)

    def has_unassigned(model):
        # Empty strings are a real legacy default (e.g. Project.owner), and
        # whitespace-only owners are just as ambiguous as SQL NULL.
        return any(
            not isinstance(value, str) or not value.strip() for (value,) in session.query(model.owner).distinct().all()
        )

    for name in ("sessions", "projects", "notes", "documents", "gallery_albums", "gallery_images"):
        model = m[name]
        if has_unassigned(model):
            raise UnsupportedData("ownerless records require migration")
        owned[name] = session.query(model).filter(model.owner == owner).all()
    owned["sessions"] = [row for row in owned["sessions"] if row.id not in trashed]
    cal = m["calendars"]
    if has_unassigned(cal):
        raise UnsupportedData("ownerless calendars require migration")
    # External calendars are expressly excluded; no remote account data is read.
    owned["calendars"] = session.query(cal).filter(cal.owner == owner, cal.source == "local").all()
    contact = m["contacts"]
    owned["contacts"] = (
        session.query(contact)
        .filter(
            contact.owner == owner,
            or_(contact.source.in_(("local", "")), contact.source.is_(None)),
        )
        .all()
    )
    proposal = m["document_proposals"]
    owned["document_proposals"] = session.query(proposal).filter(proposal.owner == owner).all()

    def ids(name):
        return [r.id for r in owned[name]]

    for name, field, parents in (
        ("chat_messages", "session_id", "sessions"),
        ("chat_message_versions", "session_id", "sessions"),
        ("chat_deleted_messages", "session_id", "sessions"),
        ("project_sources", "project_id", "projects"),
        ("calendar_events", "calendar_id", "calendars"),
        ("document_versions", "document_id", "documents"),
    ):
        model = m[name]
        owned[name] = session.query(model).filter(getattr(model, field).in_(ids(parents))).all()
    for name in _WORK_TABLES:
        model = m[name]
        if has_unassigned(model):
            raise UnsupportedData("ownerless agent work requires migration")
        owned[name] = session.query(model).filter(model.owner == owner).all()
    # The work of a chat in the Papierkorb goes with it; work started from it stays, without the link.
    owned["agent_work"] = [row for row in owned["agent_work"] if row.session_id not in trashed]
    kept_work = {row.id for row in owned["agent_work"]}
    owned["agent_work_inputs"] = [row for row in owned["agent_work_inputs"] if row.work_id in kept_work]
    # Only filings of archived appointments (local calendars) in the person's own projects.
    filing = m["project_events"]
    event_ids = {row.uid for row in owned["calendar_events"]}
    owned["project_events"] = [
        row
        for row in session.query(filing).filter(filing.owner == owner, filing.project_id.in_(ids("projects"))).all()
        if row.event_uid in event_ids
    ]
    for name in _LITERATURE_TABLES:
        model = m[name]
        owned[name] = (
            session.query(model)
            .filter(model.owner == owner, model.project_id.in_(ids("projects")))
            .order_by(model.project_id, model.id)
            .all()
        )
    # Deleted albums stay on the device as tombstones for sync; the archive carries only live ones.
    albums = m["photo_albums"]
    owned["photo_albums"] = (
        session.query(albums).filter(albums.owner == owner, albums.deleted_at.is_(None)).order_by(albums.id).all()
    )
    excluded = m["photo_album_excluded"]
    owned["photo_album_excluded"] = (
        session.query(excluded)
        .filter(excluded.owner == owner, excluded.album_id.in_(ids("photo_albums")))
        .order_by(excluded.id)
        .all()
    )
    records = {name: [_row(row) for row in owned[name]] for name in _TABLES}
    # A project unknown here means "Ohne Projekt" in MyAI; the archive says so.
    project_ids = set(ids("projects"))
    for name in ("documents", "notes"):
        for row in records[name]:
            if row["project_id"] not in project_ids:
                row["project_id"] = None
    for name, fields in (
        ("documents", ("session_id",)),
        ("gallery_images", ("session_id",)),
        ("notes", ("session_id", "agent_session_id")),
        ("agent_work", ("parent_session_id",)),
    ):
        for row in records[name]:
            for field in fields:
                if row[field] in trashed:
                    row[field] = None
    for row in records["contacts"]:
        if row["source"] is None:
            row["source"] = "local"
    for row in records["agent_work"]:
        _stop_work(row)
    return records


def _stop_work(row):
    # A snapshot can never transfer a live process lease. A pending write may
    # already have happened even if the archived run did not report its result.
    if row["turn_status"] in ("running", "queued") or row["run_id"] or row["process_id"]:
        row["turn_status"] = "interrupted"
    elif row["turn_status"] == "held":
        row["turn_status"] = "paused"
    pending = row["pending_tool"]
    # Only the list of what must not be repeated (the person went on) leaves nothing open.
    if pending is not None and (
        not isinstance(pending, dict) or set(pending) != {"unclear"} and pending.get("effectful") is not False
    ):
        row["uncertain_action"] = True
    row["run_id"] = row["process_id"] = None


def _validate_work(records, ids):
    work_by_id = {row["id"]: row for row in records["agent_work"]}
    sessions, creations = set(), set()
    for row in work_by_id.values():
        for field in ("session_id", "parent_session_id"):
            value = row[field]
            if field == "parent_session_id" and value is None:
                continue
            if not isinstance(value, str) or value not in ids["sessions"]:
                raise ArchiveError("dangling or foreign work session")
        if row["session_id"] in sessions:
            raise ArchiveError("duplicate work session")
        sessions.add(row["session_id"])
        creation = row["creation_id"]
        if not isinstance(creation, str) or not creation.strip() or len(creation) > 128 or creation in creations:
            raise ArchiveError("invalid or duplicate work creation identifier")
        creations.add(creation)
        if not isinstance(row["creation_digest"], str) or not _HASH.fullmatch(row["creation_digest"]):
            raise ArchiveError("invalid work digest")
        for field, limit, required in (
            ("title", 60, False),
            ("goal", 8000, True),
            ("done_when", 8000, False),
            ("now_text", 8000, False),
            ("plan", 8192, False),
            ("result", 64000, False),
        ):
            value = row[field]
            if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
                raise ArchiveError("invalid work text")
        if row["state"] not in ("open", "done", "cancelled") or row["turn_status"] not in (
            None,
            "running",
            "queued",
            "waiting",
            "failed",
            "interrupted",
            "partial",
            "paused",
            "held",
        ):
            raise ArchiveError("invalid work state")
        if (
            any(type(row[k]) is not int or not 0 <= row[k] < 2**63 for k in ("revision", "applied_revision"))
            or row["applied_revision"] > row["revision"]
        ):
            raise ArchiveError("invalid work revision")
        if type(row["uncertain_action"]) is not bool:
            raise ArchiveError("invalid work uncertainty")
        for field in ("run_id", "process_id"):
            if row[field] is not None and (not isinstance(row[field], str) or not row[field] or len(row[field]) > 128):
                raise ArchiveError("invalid work lease")
        for field in ("question", "pending_tool"):
            value = row[field]
            if value is not None and (not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=True)) > 16384):
                raise ArchiveError("invalid work metadata")
        pending = row["pending_tool"]
        if pending is not None and "unclear" in pending:
            unclear = pending["unclear"]
            if not isinstance(unclear, list) or not all(isinstance(h, str) and _HASH.fullmatch(h) for h in unclear):
                raise ArchiveError("invalid pending tool classification")
            pending = {key: value for key, value in pending.items() if key != "unclear"} or None
        if pending is not None:
            if (
                set(pending) != {"name", "command_hash", "description", "effectful"}
                or not isinstance(pending["name"], str)
                or not pending["name"].strip()
                or len(pending["name"]) > 128
                or pending["description"] != pending["name"]
                or not isinstance(pending["command_hash"], str)
                or not _HASH.fullmatch(pending["command_hash"])
                or type(pending["effectful"]) is not bool
            ):
                raise ArchiveError("invalid pending tool classification")
    requests, revisions = set(), set()
    for row in records["agent_work_inputs"]:
        work = work_by_id.get(row["work_id"]) if isinstance(row["work_id"], str) else None
        if work is None:
            raise ArchiveError("dangling or foreign work input")
        req = row["request_id"]
        key = (row["work_id"], req) if isinstance(req, str) else None
        if key is None or not req.strip() or len(req) > 128 or key in requests:
            raise ArchiveError("invalid or duplicate work request")
        requests.add(key)
        if not isinstance(row["payload_digest"], str) or not _HASH.fullmatch(row["payload_digest"]):
            raise ArchiveError("invalid input digest")
        if not isinstance(row["text"], str) or len(row["text"]) > 8000:
            raise ArchiveError("invalid input text")
        revision = row["revision"]
        if (
            type(revision) is not int
            or not 1 <= revision <= work["applied_revision"]
            or (row["work_id"], revision) in revisions
        ):
            raise ArchiveError("invalid input revision")
        revisions.add((row["work_id"], revision))


def _validate_records(records, source_owner):
    expected = set(_COLLECTIONS) | {"memories", "preferences", "file_metadata"}
    if not isinstance(records, dict) or set(records) != expected:
        raise ArchiveError("invalid record collections")
    m = _models()
    ids = {}
    for name in _TABLES:
        rows = records[name]
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ArchiveError("invalid table records")
        attrs = _attributes(m[name])
        pkey = next(k for k, col in attrs.items() if col.primary_key)
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(attrs):
                raise ArchiveError("invalid table fields")
            ident = row[pkey]
            if not isinstance(ident, str) or not ident or len(ident) > 256 or ident in seen:
                raise ArchiveError("invalid or duplicate record identifier")
            seen.add(ident)
            if "owner" in row and row["owner"] != source_owner:
                raise ArchiveError("record owner mismatch")
        ids[name] = seen
    _validate_work(records, ids)
    for row in records["contacts"]:
        _validate_contact(row)
    for row in records["document_proposals"]:
        try:
            validate_saved_proposal(row)
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
    project_names = [row['name'] for row in records['projects']]
    if any(not isinstance(name, str) for name in project_names) or len(set(project_names)) != len(project_names):
        raise ArchiveError('invalid or duplicate project name')
    from myai.app.packages.format import PACKAGE_ID_RE
    from myai.project_sheet import normalize as normalize_sheet
    from myai.project_workspace import normalize as normalize_workspace

    for row in records['projects']:
        try:
            row['workspace'] = normalize_workspace(row['workspace'])
            row['sheet'] = normalize_sheet(row['sheet'])
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
        area = row['package_id']
        if area is not None and (not isinstance(area, str) or not PACKAGE_ID_RE.fullmatch(area)):
            raise ArchiveError('invalid project area')
    from collections import defaultdict
    from myai.project_sources import normalize_sources

    grouped = defaultdict(list)
    for row in records["project_sources"]:
        if row["project_id"] not in ids["projects"]:
            raise ArchiveError("project source has no owned project")
        grouped[row["project_id"]].append({key: value for key, value in row.items() if key != "project_id"})
    for sources in grouped.values():
        try:
            normalize_sources(sources)
        except ValueError as exc:
            raise ArchiveError(str(exc)) from exc
    if any(row["source"] != "local" for row in records["calendars"]):
        raise ArchiveError("external calendar in archive")
    if any(
        any(row[key] is not None for key in ('account_id', 'caldav_base_url', 'remote_id'))
        for row in records['calendars']
    ):
        raise UnsupportedData('local calendar has external account references')
    references = [
        ("chat_messages", "session_id", "sessions", False),
        ("calendar_events", "calendar_id", "calendars", False),
        ("document_versions", "document_id", "documents", False),
        ("documents", "session_id", "sessions", True),
        ("gallery_images", "session_id", "sessions", True),
        ("notes", "session_id", "sessions", True),
        ("notes", "agent_session_id", "sessions", True),
        ("documents", "project_id", "projects", True),
        ("notes", "project_id", "projects", True),
        ("chat_message_versions", "session_id", "sessions", False),
        ("chat_deleted_messages", "session_id", "sessions", False),
        ("gallery_images", "album_id", "gallery_albums", True),
        ("gallery_albums", "cover_id", "gallery_images", True),
        ("document_proposals", "document_id", "documents", False),
        ("project_events", "project_id", "projects", False),
        ("project_events", "event_uid", "calendar_events", False),
        ("photo_album_excluded", "album_id", "photo_albums", False),
    ]
    held = _validate_chat_versions(records, ids)
    if not ids["chat_deleted_messages"].isdisjoint(ids["chat_messages"] | held):
        raise ArchiveError("deleted chat message in archive")
    from myai.literature_collection import check_stored

    references.extend((name, "project_id", "projects", False) for name in _LITERATURE_TABLES)
    try:
        check_stored(*(records[name] for name in _LITERATURE_TABLES))
    except ValueError as exc:
        raise ArchiveError("invalid literature collection") from exc
    _validate_photo_albums(records)
    _validate_photo_labels(records[_LABEL_TABLE], source_owner)
    _validate_package_data(records[_PACKAGE_TABLE], source_owner, ids["projects"])
    _validate_package_erased(records[_ERASED_TABLE], source_owner)
    metadata = records["file_metadata"] if isinstance(records["file_metadata"], dict) else {}
    uploads = metadata.get("uploads") if isinstance(metadata.get("uploads"), dict) else {}
    _validate_tables(*(records[name] for name in _TABLE_PARTS), source_owner, ids["projects"], set(uploads))
    for name, field, parent, nullable in references:
        for row in records[name]:
            value = row[field]
            if value is None and nullable:
                continue
            if not isinstance(value, str) or value not in ids[parent]:
                raise ArchiveError("dangling or foreign record reference")
    if any(row["crew_member_id"] is not None for row in records["sessions"]):
        raise UnsupportedData("session crew references require additional handling")
    memories = records["memories"]
    if not isinstance(memories, list) or any(
        not isinstance(v, dict) or v.get("owner") != source_owner for v in memories
    ):
        raise ArchiveError("invalid owner memories")
    memory_ids = [item.get("id") for item in memories]
    if any(not isinstance(ident, str) or not ident or len(ident) > 256 for ident in memory_ids) or len(
        set(memory_ids)
    ) != len(memory_ids):
        raise ArchiveError("invalid or duplicate memory identifier")
    prefs = records["preferences"]
    if not isinstance(prefs, dict) or not set(prefs) <= _PREF_KEYS:
        raise ArchiveError("invalid preference fields")
    from myai.web_sites import valid_stored

    if not valid_stored(prefs):
        raise ArchiveError("invalid site lists")
    from myai import persona_rights

    templates = prefs.get("persona_templates", [])
    for item in templates if isinstance(templates, list) else []:
        if isinstance(item, dict) and "rights" in item:
            try:
                rights = persona_rights.clean(item["rights"])
            except ValueError:
                raise ArchiveError("invalid personality rights") from None
            if not rights or rights != item["rights"]:
                raise ArchiveError("invalid personality rights")
    if "myai_about_me" in prefs:
        from myai import about_me

        try:
            if about_me.normalize(prefs["myai_about_me"]) != prefs["myai_about_me"]:
                raise ValueError("not canonical")
        except ValueError:
            raise ArchiveError("invalid page about the person") from None
    if "myai_prompts" in prefs:
        from myai import prompts

        try:
            if not prefs["myai_prompts"] or prompts.normalize(prefs["myai_prompts"]) != prefs["myai_prompts"]:
                raise ValueError("not canonical")
        except ValueError:
            raise ArchiveError("invalid prompts") from None


def _validate_package_data(rows, source_owner, projects):
    """Values only as myai.app.packages.data writes them, in projects of this archive. No add-on is loaded."""
    from myai.app.packages import data
    from myai.app.packages.format import PACKAGE_ID_RE
    from myai.base.database import PackageData

    if not isinstance(rows, list) or len(rows) > 100000:
        raise ArchiveError("invalid add-on data records")
    fields = set(_attributes(PackageData))
    groups = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != fields:
            raise ArchiveError("invalid add-on data fields")
        if row["owner"] != source_owner:
            raise ArchiveError("record owner mismatch")
        package, project, key, version = row["package_id"], row["project_id"], row["key"], row["data_version"]
        if not isinstance(package, str) or not PACKAGE_ID_RE.fullmatch(package):
            raise ArchiveError("invalid add-on data package")
        if not isinstance(project, str) or project not in projects:
            raise ArchiveError("dangling or foreign record reference")
        if not isinstance(key, str) or not data.KEY_RE.fullmatch(key):
            raise ArchiveError("invalid add-on data key")
        if type(version) is not int or not 1 <= version <= data.MAX_DATA_VERSION:
            raise ArchiveError("invalid add-on data version")
        _package_time(row["changed_at"])
        try:
            data.check_stored(row["value"])
        except data.DataError:
            raise ArchiveError("invalid add-on data value") from None
        group = groups.setdefault((package, project), (version, set()))
        if group[0] != version:
            raise ArchiveError("mixed add-on data versions")
        if key in group[1]:
            raise ArchiveError("duplicate add-on data key")
        group[1].add(key)
        if len(group[1]) > data.MAX_KEYS:
            raise ArchiveError("too many add-on data keys")


def _package_time(value):
    """A time of add-on data as the device sync accepts it (myai.app.packages.data.in_range)."""
    from myai.app.packages import data

    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) and len(value) <= 64 else None
    except ValueError:
        stamp = None
    if stamp is None or stamp.tzinfo is not None or not data.in_range(stamp):
        raise ArchiveError("invalid add-on data date")


def _validate_package_erased(rows, source_owner):
    """Only final deletions of all values of an add-on travel with the backup."""
    from myai.app.packages import data
    from myai.app.packages.format import PACKAGE_ID_RE

    if not isinstance(rows, list) or len(rows) > data.MAX_ERASED:
        raise ArchiveError("invalid add-on deletion records")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"owner", "package_id", "erased_at"}:
            raise ArchiveError("invalid add-on deletion fields")
        if row["owner"] != source_owner:
            raise ArchiveError("record owner mismatch")
        package = row["package_id"]
        if not isinstance(package, str) or not PACKAGE_ID_RE.fullmatch(package) or package in seen:
            raise ArchiveError("invalid add-on deletion package")
        seen.add(package)
        _package_time(row["erased_at"])


def _table_models():
    from myai.base.database import (
        ProjectTableChoice,
        ProjectTableCleared,
        ProjectTableCopy,
        ProjectTableFile,
        ProjectTableReading,
        ProjectTableResult,
        ProjectTableUpdate,
        ProjectTableView,
        ProjectTableViewVersion,
    )

    models = (ProjectTableChoice, ProjectTableReading, ProjectTableCleared, ProjectTableFile, ProjectTableUpdate,
              ProjectTableView, ProjectTableViewVersion, ProjectTableResult, ProjectTableCopy)  # fmt: skip
    return dict(zip(_TABLE_PARTS, models))


def _validate_tables(choices, readings, cleared, kept, updates, views, versions, results, copies, source_owner,
                     projects, uploads):  # fmt: skip
    """Tables of projects only as myai.tables writes them, per project of this archive within the same limits and
    checks as the device sync (myai.tables.sync.normalize): canonical bodies, ids that are their hashes, every
    reading with its table, every followed version present, files whose name, size and reference fit, nothing from
    before the project's mark. A copy row names one of the archive's uploads (``uploads``) for a normal file that is
    here, with its reference."""
    from myai.tables import reading, sync

    models = _table_models()
    references = _table_copies(copies, models[_COPY_TABLE], source_owner, uploads)
    parts = {}
    held_versions = {}
    for rows, what in zip((choices, readings, cleared, kept, updates, views, versions, results), _PROJECT_PARTS):
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ArchiveError("invalid table reading records")
        fields = set(_attributes(models[what]))
        for row in rows:
            if not isinstance(row, dict) or set(row) != fields:
                raise ArchiveError("invalid table reading fields")
            if row["owner"] != source_owner:
                raise ArchiveError("record owner mismatch")
            if not isinstance(row["project_id"], str) or row["project_id"] not in projects:
                raise ArchiveError("dangling or foreign record reference")
            part = parts.setdefault(row["project_id"], {**{name: [] for name in sync.LISTS}, "cleared": 0})
            if what == _CLEARED_TABLE:
                if part["cleared"]:
                    raise ArchiveError("duplicate table reading mark")
                part["cleared"] = row["at"]
            elif what == _CHOICE_TABLE:
                current = row["current"]
                if current == "" or (current is not None and not isinstance(current, str)):
                    raise ArchiveError("invalid table reading choice")
                part["choices"].append({"revision": row["revision"], "sheet": row["sheet_key"], "name": row["name"],
                                        "current": current or "", "at": row["at"]})  # fmt: skip
            elif what == _FILE_TABLE:
                item = {key: row[key] for key in fields - {"owner", "project_id"}}
                normal = row["state"] == "here" and row["large"] is False
                part["files"].append({**item, "attachment": references.get(row["revision"]) if normal else None})
            elif what == _VIEW_TABLE:
                part["views"].append({"id": row["id"], "tile": row["tile"], "current": row["current"],
                                      "at": row["at"], "versions": []})  # fmt: skip
            elif what == _VIEW_VERSION_TABLE:
                held_versions.setdefault((row["project_id"], row["view_id"]), []).append(
                    {"id": row["id"], "body": _view_body(row["body"]), "at": row["at"]}
                )
            elif what == _RESULT_TABLE:
                part["results"].append({"id": row["id"], "view": row["view_id"], "revision": row["revision"],
                                        "body": _view_body(row["body"]), "at": row["at"]})  # fmt: skip
            elif what == _UPDATE_TABLE:
                part["updates"].append({"revision": row["revision"], "sheet": row["sheet_key"],
                                        "to_revision": row["to_revision"], "to_sheet": row["to_sheet_key"],
                                        "at": row["at"]})  # fmt: skip
            else:
                part["readings"].append({"id": row["id"], "body": _reading_body(row, reading), "at": row["at"]})
    for (project_id, view_id), found in held_versions.items():
        view = next((item for item in parts[project_id]["views"] if item["id"] == view_id), None)
        if view is None:
            raise ArchiveError("table view version without its view")
        view["versions"] = sorted(found, key=lambda item: str(item["id"]))
    sizes = set()
    for part in parts.values():
        part["views"].sort(key=lambda item: str(item["id"]))
        part["results"].sort(key=lambda item: (str(item["view"]), str(item["revision"])))
        part["choices"].sort(key=lambda item: (str(item["revision"]), str(item["sheet"])))
        part["readings"].sort(key=lambda item: str(item["id"]))
        part["files"].sort(key=lambda item: str(item["revision"]))
        part["updates"].sort(key=lambda item: (str(item["revision"]), str(item["sheet"])))
        try:
            sync.normalize(part)
        except (ValueError, TypeError):
            raise ArchiveError("invalid table reading") from None
        sizes |= {(item["revision"], item["size"]) for item in part["files"] if item["attachment"] is not None}
    if {(revision, ref["size"]) for revision, ref in references.items()} != sizes:
        raise ArchiveError("table file copy without its file")


def _view_body(text):
    """A stored view version or result as its canonical text holds it, or None (refused by the check)."""
    from myai.tables import views

    try:
        body = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return body if body is not None and views.canonical(body) == text else None


def _reading_body(row, reading):
    try:
        body = json.loads(row["body"]) if isinstance(row["body"], str) else None
        canonical = body is not None and reading.canonical(body) == row["body"]
    except (ValueError, TypeError, RecursionError):
        canonical = False
    if not canonical or not isinstance(body, dict) or body.get("source") != {"revision": row["revision"],
                                                                              "sheet": row["sheet_key"]}:  # fmt: skip
        raise ArchiveError("invalid table reading")
    return body


def _table_copies(rows, model, source_owner, uploads):
    """``{revision: reference}`` of the copy rows: each names an upload of the archive with its reference."""
    from myai.base.attachment_refs import normalize_ref

    if not isinstance(rows, list) or len(rows) > 100000:
        raise ArchiveError("invalid table file copies")
    fields = set(_attributes(model))
    references = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != fields or row["owner"] != source_owner:
            raise ArchiveError("invalid table file copy")
        place = row["place"]
        if not isinstance(place, str) or not place.startswith("upload:") or place[7:] not in uploads:
            raise ArchiveError("table file copy without its upload")
        try:
            reference = normalize_ref(json.loads(row["attachment"]))
        except (TypeError, ValueError, RecursionError):
            raise ArchiveError("invalid table file copy") from None
        if (
            row["absent"] is not False
            or row["revision"] in references
            or reference["attachment_id"] != place[7:]
            or reference["checksum_sha256"] != row["revision"]
            or reference["size"] != row["size"]
        ):
            raise ArchiveError("invalid table file copy")
        references[row["revision"]] = reference
    return references


def omitted_files(records):
    """The table files a version 16 archive leaves out (the manifest's ``omitted_files``), by project and file: each
    file that is here and either over 4 MB (``large``) or without its bytes among the archive's uploads (``missing``:
    an upload that was gone). A restore makes each wait for „Datei zuordnen“."""
    copied = {row["revision"] for row in records[_COPY_TABLE]}
    found = []
    for row in records[_FILE_TABLE]:
        if row["state"] != "here" or (not row["large"] and row["revision"] in copied):
            continue
        found.append({"project": row["project_id"], "name": row["name"], "size": row["size"],
                      "revision": row["revision"], "reason": "large" if row["large"] else "missing"})  # fmt: skip
    return sorted(found, key=lambda item: (item["project"], item["revision"]))


def _validate_photo_albums(records):
    from myai.photos.search import MAX_QUERY, FilterError, clean_filters

    for row in records["photo_albums"]:
        if not isinstance(row["name"], str) or not row["name"].strip() or len(row["name"]) > 200:
            raise ArchiveError("invalid photo album name")
        if not isinstance(row["query"], str) or len(row["query"]) > MAX_QUERY or row["deleted_at"] is not None:
            raise ArchiveError("invalid photo album")
        try:
            filters = json.loads(row["filters"]) if isinstance(row["filters"], str) else None
            if clean_filters(filters) != filters:
                raise FilterError("filters")
        except (ValueError, TypeError, RecursionError, FilterError) as exc:
            raise ArchiveError("invalid photo album filters") from exc
    pairs = set()
    for row in records["photo_album_excluded"]:
        if not isinstance(row["sha256"], str) or not _HASH.fullmatch(row["sha256"]):
            raise ArchiveError("invalid excluded photo")
        if (row["album_id"], row["sha256"]) in pairs:
            raise ArchiveError("duplicate excluded photo")
        pairs.add((row["album_id"], row["sha256"]))


def _validate_photo_labels(rows, source_owner):
    from myai.photos import labels

    if not isinstance(rows, list) or len(rows) > 1_000_000:
        raise ArchiveError("invalid photo labels")
    seen = set()
    per_photo = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"owner", "sha256", "label", "created_at"}:
            raise ArchiveError("invalid photo label fields")
        if row["owner"] != source_owner:
            raise ArchiveError("record owner mismatch")
        if not isinstance(row["sha256"], str) or not _HASH.fullmatch(row["sha256"]):
            raise ArchiveError("invalid photo label")
        try:
            canonical = labels.clean(row["label"])
        except labels.LabelError as exc:
            raise ArchiveError("invalid photo label") from exc
        if canonical != row["label"]:
            raise ArchiveError("invalid photo label")
        key = (row["sha256"], row["label"])
        if key in seen:
            raise ArchiveError("duplicate photo label")
        seen.add(key)
        per_photo[row["sha256"]] = per_photo.get(row["sha256"], 0) + 1
        if per_photo[row["sha256"]] > labels.MAX_LABELS:
            raise ArchiveError("too many photo labels")


def _validate_chat_versions(records, ids):
    from myai.chat_versions import stored_messages

    held = set()
    for row in records["chat_message_versions"]:
        if type(row["position"]) is not int or not 1 <= row["position"] <= 1000:
            raise ArchiveError("invalid chat version position")
        if row["parent_id"] is not None and (not isinstance(row["parent_id"], str) or len(row["parent_id"]) > 256):
            raise ArchiveError("invalid chat version parent")
        try:
            messages = stored_messages(row["messages"])
        except ValueError as exc:
            raise ArchiveError("invalid chat version messages") from exc
        for message in messages:
            # Shown again, these become chat messages: their identifiers must be free.
            if len(message["id"]) > 256 or message["id"] in held or message["id"] in ids["chat_messages"]:
                raise ArchiveError("duplicate message identifier in chat version")
            held.add(message["id"])
    return held


def _validate_contact(row):
    if row["source"] not in ("local", ""):
        raise ArchiveError("external contact in archive")
    # The contact API also reads old raw strings. Keep these and ordinary
    # text exactly as stored rather than applying device-sync normalization.
    for field in ("emails", "phones"):
        try:
            entries = json.loads(row[field])
        except json.JSONDecodeError:
            continue
        except (TypeError, ValueError, RecursionError) as exc:
            raise ArchiveError("invalid contact addresses or numbers") from exc
        if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
            raise ArchiveError("invalid contact addresses or numbers")


def collect(owner, *, session, data_dir, files_helper=None):
    """Build a plaintext snapshot under caller-enforced exclusive quiescence.

    Caller must supply an authenticated owner and an adapter for all file-backed
    content. No cloud I/O or encryption occurs here.
    """
    _owner(owner)
    _, memories, users = _stores(data_dir)
    records = _select_records(session, owner)
    records["memories"] = [m.copy() for m in memories if m.get("owner") == owner]
    records["preferences"] = {k: v for k, v in users.get(owner, {}).items() if k in _PREF_KEYS}
    if "myai_prompts" in records["preferences"]:
        from myai import prompts

        # An entry that cannot be read here stays out, the others go along.
        records["preferences"]["myai_prompts"] = prompts.readable(records["preferences"]["myai_prompts"])
        if not records["preferences"]["myai_prompts"]:
            del records["preferences"]["myai_prompts"]
    if files_helper is None:
        raise UnsupportedData("file and skill adapter required")
    files, records["file_metadata"] = files_helper.collect_files(owner, data_dir=data_dir, records=records)
    from myai.app.packages import data as package_data
    from myai.tables import sync as table_sync

    project_ids = {row["id"] for row in records["projects"]}
    records[_PACKAGE_TABLE] = [_row(row) for row in package_data.owned(session, owner) if row.project_id in project_ids]
    records[_ERASED_TABLE] = [_row(row) for row in package_data.erased(session, owner)]
    from myai.base.database import PhotoLabel

    own = session.query(PhotoLabel).filter(PhotoLabel.owner == owner)
    records[_LABEL_TABLE] = [
        _row(row) for row in own.order_by(PhotoLabel.sha256, PhotoLabel.created_at, PhotoLabel.label)
    ]
    if table_sync.has_tables(session):
        records.update(_collect_tables(session, owner, project_ids, records["file_metadata"]))
    else:
        records.update({name: [] for name in _TABLE_PARTS})
    obj = {
        "format": FORMAT,
        "version": VERSION,
        "source_owner": owner,
        "manifest": {
            "included": list(_COLLECTIONS) + ["memories", "preferences", "files"],
            "excluded": sorted(_EXCLUDED),
            "omitted_files": omitted_files(records),
        },
        "records": records,
        "files": files,
    }
    return validate(obj)


def _collect_tables(session, owner, project_ids, metadata):
    """The tables of the person's projects as version 16 holds them; a project whose part would not pass the check
    leaves out only its tables, as in the device sync. Copy rows only for normal files whose bytes are among the
    collected uploads (``metadata``)."""
    from myai.base.database import ProjectTableCopy

    uploads = set((metadata or {}).get("uploads") or {})
    copies = {
        row.revision: _row(row)
        for row in session.query(ProjectTableCopy).filter_by(owner=owner, absent=False)
        if row.attachment and row.place.startswith("upload:") and row.place[7:] in uploads
    }
    models = _table_models()
    kept = {name: [] for name in _TABLE_PARTS}
    used = set()
    for project_id in sorted(project_ids):
        held = [
            [_row(row) for row in session.query(models[name]).filter_by(owner=owner, project_id=project_id)]
            for name in _PROJECT_PARTS
        ]
        normal = {row["revision"] for row in held[3] if row["state"] == "here" and not row["large"]}
        mine = [copies[revision] for revision in sorted(normal & copies.keys())]
        try:
            _validate_tables(*held, mine, owner, project_ids, uploads)
        except ArchiveError:
            logging.getLogger(__name__).warning("Die Tabellen eines Projekts bleiben außerhalb der Sicherung.")
            continue
        for name, rows in zip(_PROJECT_PARTS, held):
            kept[name] += rows
        used |= {row["revision"] for row in mine}
    kept[_COPY_TABLE] = [copies[revision] for revision in sorted(used)]
    return kept


def left_out_tables(owner, *, session):
    """The table files a backup would leave out (``omitted_files``), for the backup dialog: ``[{name, size, reason}]``,
    large ones (never in a backup) and normal ones whose bytes are not on this device."""
    from myai.tables import sync as table_sync

    if not table_sync.has_tables(session):
        return []
    copies = {
        row.revision
        for row in session.query(table_sync.ProjectTableCopy).filter_by(owner=owner, absent=False)
        if row.attachment and row.place.startswith("upload:")
    }
    rows = session.query(table_sync.ProjectTableFile).filter_by(owner=owner, state="here")
    return [
        {"name": row.name, "size": row.size, "reason": "large" if row.large else "missing"}
        for row in rows.order_by(table_sync.ProjectTableFile.name)
        if row.large or row.revision not in copies
    ]


def left_out_files(owner, *, session, data_dir):
    """The files of uploads and the gallery a backup would leave out now (``backup_files.left_out_preview``), for
    the backup dialog: ``[{name, reason, kind}]``."""
    from myai import backup_files

    m = _models()
    images = [
        {"id": row.id, "filename": row.filename, "file_size": row.file_size, "prompt": row.prompt}
        for row in session.query(m["gallery_images"]).filter_by(owner=owner, is_active=True)
    ]
    return backup_files.left_out_preview(owner, data_dir=data_dir, images=images)


def overview(owner, *, session, data_dir):
    """Count what a backup would hold, in the rows collect() takes, without reading their contents.

    The backup dialog says „Chats 12 · Dokumente 30 · Erinnerungen 8“ before anything is sealed.
    """
    from sqlalchemy import func, or_, select

    _owner(owner)
    _, memories, _ = _stores(data_dir)
    m = _models()

    def count(model, *conditions):
        return session.query(func.count()).select_from(model).filter(*conditions).scalar() or 0

    calendars, events, albums = m["calendars"], m["calendar_events"], m["photo_albums"]
    local = select(calendars.id).where(calendars.owner == owner, calendars.source == "local")
    counts = {
        name: count(m[name], m[name].owner == owner)
        for name in ("sessions", "documents", "notes", "projects", "gallery_albums")
    }
    counts["calendar_events"] = count(events, events.calendar_id.in_(local))
    counts["photo_albums"] = count(albums, albums.owner == owner, albums.deleted_at.is_(None))
    # SI1: the contacts collect() takes, i.e. the ones kept in MyAI, not those of a connected account.
    contacts = m["contacts"]
    counts["contacts"] = count(
        contacts, contacts.owner == owner, or_(contacts.source.in_(("local", "")), contacts.source.is_(None))
    )
    counts["memories"] = sum(1 for memory in memories if memory.get("owner") == owner)
    return counts


def _construct(model, row, owner):
    from sqlalchemy import Boolean, DateTime, Float, Integer, String, null

    # _validate_records checked the fields. Here only their types count.
    attrs = _attributes(model)
    out = {}
    for key, value in row.items():
        column = attrs[key]
        if key == "owner":
            value = owner
        if value is None:
            if not column.nullable and not column.primary_key:
                raise ArchiveError("null in required field")
            if model.__tablename__ == "gallery_albums" and column.default is not None:
                value = null()
        elif isinstance(column.type, DateTime):
            if not isinstance(value, str) or len(value) > 64:
                raise ArchiveError("invalid date")
            try:
                value = datetime.fromisoformat(value)
            except ValueError as exc:
                raise ArchiveError("invalid date") from exc
            if value.tzinfo is not None:
                raise ArchiveError("unexpected timezone in database date")
        elif isinstance(column.type, Boolean):
            if type(value) is not bool:
                raise ArchiveError("invalid boolean")
        elif isinstance(column.type, Integer):
            if type(value) is not int or not -(2**63) <= value < 2**63:
                raise ArchiveError("invalid integer")
        elif isinstance(column.type, Float):
            if type(value) not in (int, float):
                raise ArchiveError("invalid number")
        elif isinstance(column.type, String):
            if not isinstance(value, str):
                raise ArchiveError("invalid text")
        out[key] = value
    if model.__tablename__ == "sessions":
        out.update(headers={}, endpoint_url="")
    return model(**out)


def _atomic_json(path, data):
    if path.is_symlink():
        raise ArchiveError("store is a symlink")
    from myai.base.atomic_io import atomic_write_json

    atomic_write_json(path, data, ensure_ascii=False, allow_nan=False)


def _empty_target(session, models, owner, memories, users):
    if any(m.get("owner") == owner for m in memories) or users.get(owner):
        raise RestoreConflict("target has existing memories or preferences")
    for name in (
        "sessions",
        "projects",
        "notes",
        "documents",
        "gallery_albums",
        "gallery_images",
        "agent_work",
        "agent_work_inputs",
        "contacts",
        "document_proposals",
        "photo_albums",
    ):
        model = models[name]
        if session.query(model).filter(model.owner == owner).first() is not None:
            raise RestoreConflict("target already has data")
    from myai.base.database import PhotoLabel

    if session.query(PhotoLabel).filter(PhotoLabel.owner == owner).first() is not None:
        raise RestoreConflict("target already has data")
    from myai.app.packages import data as package_data

    if (
        package_data.owned(session, owner)
        or package_data.erased(session, owner)
        or package_data.held_marks(session, owner)
    ):
        raise RestoreConflict("target already has add-on data")
    calendars = session.query(models["calendars"]).filter_by(owner=owner).all()
    if len(calendars) > 1:
        raise RestoreConflict("target has existing calendars")
    if calendars:
        c = calendars[0]
        events = session.query(models["calendar_events"]).filter_by(calendar_id=c.id).first()
        if (
            c.name != "Personal"
            or c.color != "#5b8abf"
            or c.source != "local"
            or c.account_id is not None
            or c.caldav_base_url is not None
            or c.remote_id is not None
            or c.read_only
            or events is not None
        ):
            raise RestoreConflict("target has an existing calendar")
        return c
    return None


def _add_on_projects(areas, with_values):
    return {'vorhaben': len(areas), 'projects': len(with_values - areas)}


def add_ons(records):
    """What an archive holds of add-ons: its Vorhaben, and the other projects with add-on values.

    Both are projects the archive counts anyway, each one once. The add-ons themselves are never in it.
    """
    areas = {row['id'] for row in records['projects'] if row['package_id']}
    return _add_on_projects(areas, {row['project_id'] for row in records[_PACKAGE_TABLE]})


def add_on_overview(owner, *, session):
    """add_ons() for what collect() would take now, without reading the values."""
    from myai.app.packages import data as package_data
    from myai.base.database import Project

    _owner(owner)
    projects = dict(session.query(Project.id, Project.package_id).filter(Project.owner == owner).all())
    areas = {project_id for project_id, area in projects.items() if area}
    return _add_on_projects(areas, package_data.projects_with_values(session, owner) & projects.keys())


def validate(payload):
    """Validate envelope and supported DB records; files need the file adapter."""
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError) as exc:
        raise ArchiveError("invalid payload") from exc
    obj, _ = validate_envelope(raw)
    source = obj["source_owner"]
    _owner(source)
    _validate_records(obj["records"], source)
    metadata = obj['records']['file_metadata']
    if isinstance(metadata, dict) and metadata and metadata.get('source_owner') != source:
        raise ArchiveError('file metadata source owner mismatch')
    if set(obj["manifest"]["excluded"]) != _EXCLUDED:
        raise ArchiveError("unexpected exclusions")
    if set(obj["manifest"]["included"]) != set(_COLLECTIONS) | {"memories", "preferences", "files"}:
        raise ArchiveError("unexpected inclusions")
    models = _models()
    for name in _TABLES:
        model = models[name]
        for row in obj["records"][name]:
            _construct(model, row, source)
    from myai.base.database import PackageData, PackageErased, PhotoLabel

    for row in obj["records"][_LABEL_TABLE]:
        _construct(PhotoLabel, row, source)
    for row in obj["records"][_PACKAGE_TABLE]:
        _construct(PackageData, row, source)
    for row in obj["records"][_ERASED_TABLE]:
        _construct(PackageErased, row, source)
    if obj["manifest"]["omitted_files"] != omitted_files(obj["records"]):
        raise ArchiveError("unexpected omitted files")
    for name, model in _table_models().items():
        for row in obj["records"][name]:
            _construct(model, row, source)
    return obj


def prepare_restore(payload, owner, *, session, data_dir, files_helper=None):
    """Validate and prepare a restore. The caller MUST journal before apply.

    Caller authenticates the existing target account, holds global quiescence,
    protects the DB and every returned mutable path with its crash journal, and
    marks that journal committed only after apply returns. This plan alone does
    not guarantee crash safety. No account is created by this function.
    """
    from myai.base.database import DocumentEditorRecovery

    _owner(owner)
    if files_helper is None:
        raise UnsupportedData("file and skill adapter required")
    obj = validate(payload)
    records = obj["records"]
    for row in records["agent_work"]:
        _stop_work(row)
    base, memories, users = _stores(data_dir)
    models = _models()
    empty_calendar = _empty_target(session, models, owner, memories, users)
    staged = {}
    for name in _TABLES:
        model = models[name]
        attrs = _attributes(model)
        pk = next(k for k, col in attrs.items() if col.primary_key)
        staged[name] = []
        for row in records[name]:
            existing = session.get(model, row[pk])
            if existing is not None and not (name == 'calendars' and existing is empty_calendar):
                raise RestoreConflict("record identifier collision")
            staged[name].append(_construct(model, row, owner))
    # Add-on values need no installed add-on: they wait in their projects until it is installed again.
    from myai.base.database import PackageData, PackageErased, PhotoLabel

    from myai.app.packages import data as package_data

    # A backup holds no values with a time limit; one from elsewhere cannot bring them back either.
    staged_packages = [
        _construct(PackageData, row, owner)
        for row in records[_PACKAGE_TABLE]
        if not str(row.get("key", "")).startswith(package_data.SHORT)
    ]
    staged_packages += [_construct(PackageErased, row, owner) for row in records[_ERASED_TABLE]]
    staged_packages += [_construct(PhotoLabel, row, owner) for row in records[_LABEL_TABLE]]
    # Tables of projects: a normal file's bytes come with the uploads; a large one was left out and waits for
    # „Datei zuordnen“ (an absent copy: „War nicht in der Sicherung.“); readings wait for their files.
    for name, model in _table_models().items():
        staged_packages += [_construct(model, row, owner) for row in records[name]]
    from myai.base.database import ProjectTableCopy

    left_out = {item["revision"]: item["size"] for item in obj["manifest"]["omitted_files"]}
    staged_packages += [
        ProjectTableCopy(owner=owner, revision=revision, place="", size=size, absent=True, attachment=None)
        for revision, size in sorted(left_out.items())
    ]
    copied = [row["revision"] for row in records[_COPY_TABLE]] + list(left_out)
    gallery_names = [r["filename"] for r in records["gallery_images"]]
    if len(gallery_names) != len(set(gallery_names)):
        raise ArchiveError("duplicate gallery filename")
    document_ids = [row["id"] for row in records["documents"]]
    from myai.chat_versions import stored_messages

    reference_checks = (
        (
            models["chat_messages"].id,
            [item["id"] for row in records["chat_message_versions"] for item in stored_messages(row["messages"])],
            "restored chat version would bind an existing message",
        ),
        (
            models["chat_messages"].id,
            [row["message_id"] for row in records["chat_deleted_messages"]],
            "restored deletion would name an existing message",
        ),
        (
            models["chat_deleted_messages"].message_id,
            [row["id"] for row in records["chat_messages"]]
            + [item["id"] for row in records["chat_message_versions"] for item in stored_messages(row["messages"])],
            "restored chat message was deleted here",
        ),
        (models["gallery_images"].filename, gallery_names, "gallery filename collision"),
        (
            models["gallery_images"].album_id,
            [row["id"] for row in records["gallery_albums"]],
            "restored gallery record would bind an existing reference",
        ),
        (
            models["gallery_albums"].cover_id,
            [row["id"] for row in records["gallery_images"]],
            "restored gallery record would bind an existing reference",
        ),
        (models["document_proposals"].document_id, document_ids, "restored document would bind an existing proposal"),
        (DocumentEditorRecovery.document_id, document_ids, "restored document would bind an existing editor draft"),
    )
    for column, values, conflict in reference_checks:
        for start in range(0, len(values), 256):
            if session.query(column).filter(column.in_(values[start : start + 256])).first():
                raise RestoreConflict(conflict)
    if copied:
        held = session.query(ProjectTableCopy.revision).filter_by(owner=owner)
        if held.filter(ProjectTableCopy.revision.in_(copied)).first():
            raise RestoreConflict("restored table file is already here")
    memory_ids = {m.get("id") for m in memories if m.get("id") is not None}
    new_memory_ids = []
    for item in records["memories"]:
        ident = item.get("id")
        if not isinstance(ident, str) or not ident or ident in memory_ids or ident in new_memory_ids:
            raise RestoreConflict("memory identifier collision or invalid identifier")
        new_memory_ids.append(ident)
    file_plan = files_helper.prepare_files(obj["files"], owner, data_dir=data_dir, records=records)
    memory_path = base / "memory.json"
    prefs_path = base / "user_prefs.json"
    paths = (memory_path, prefs_path, *file_plan.mutable_paths)

    def apply():
        # The journal, not this function, rolls back cross-store failures/crashes.
        try:
            if empty_calendar is not None and staged['calendars']:
                # Replace only the proven pristine placeholder, within the
                # caller's journal. Otherwise it could become the default
                # instead of one of the restored calendars.
                session.delete(empty_calendar)
                session.flush()
            for name in _TABLES:
                session.add_all(staged[name])
                session.flush()
            session.add_all(staged_packages)
            session.flush()
            from myai.legacy_notes import migrate

            migrate(session, owner)
            new_memories = memories + [{**item, "owner": owner} for item in records["memories"]]
            new_users = dict(users)
            new_users[owner] = records["preferences"]
            _atomic_json(memory_path, new_memories)
            _atomic_json(prefs_path, {"_users": new_users})
            file_plan.apply()
            session.commit()
        except BaseException:
            session.rollback()
            raise

    return RestorePlan(tuple(paths), apply)
