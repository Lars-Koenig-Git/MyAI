"""Portable, owner-bound note records for the direct device transfer.

Export counts unsupported records rather than silently losing their contents.
The caller owns the transaction and must handle concurrent insert conflicts.
"""

import json
import re

from myai.base.database import Note
from myai.project_items import project_allowed

from myai.app.device_document_references import canonical_ref

_FIELDS = {
    "title",
    "content",
    "items",
    "note_type",
    "color",
    "label",
    "pinned",
    "archived",
    "due_date",
    "sort_order",
    "repeat",
    "board_status",
}
_ITEM_FIELDS = {"id", "text", "done"}
# These are local UI/agent links, not portable checklist content.
_ITEM_LOCAL = {"agent_session_id", "agent_session_title", "agent_status", "agent_stream_completed_at"}
_IMAGE_PREFIX = "/api/upload/"


def _owner(owner):
    if not isinstance(owner, str) or not owner:
        raise ValueError("owner required")


def _image_ref(value):
    reference = canonical_ref(value)
    if not reference["mime"].startswith("image/"):
        raise ValueError("invalid note image type")
    return reference


def _project(value):
    # Protocol 28: the project folder travels only while it is set.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", value) or value in (".", ".."):
        raise ValueError("invalid note project")


def normalize(record):
    if not isinstance(record, dict) or set(record) != {"kind", "id", "values"}:
        raise ValueError("invalid note record")
    kind, ident, values = record["kind"], record["id"], record["values"]
    if (
        kind not in ("note", "task")
        or not isinstance(ident, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", ident)
        or ident in (".", "..")
    ):
        raise ValueError("invalid note identity")
    allowed = [_FIELDS, _FIELDS | {"image_ref"}]
    allowed += [fields | {"project_id"} for fields in allowed]
    if not isinstance(values, dict) or set(values) not in allowed:
        raise ValueError("invalid note fields")
    values = dict(values)
    if "image_ref" in values:
        values["image_ref"] = _image_ref(values["image_ref"])
    if "project_id" in values:
        _project(values["project_id"])
    for key in ("title", "content", "color", "label", "due_date"):
        if values[key] is not None and not isinstance(values[key], str):
            raise ValueError("invalid note text")
    if values["note_type"] not in ("note", "checklist", "todo", "goal"):
        raise ValueError("unsupported note type")
    if values["board_status"] not in (None, "notes", "todo", "doing", "done"):
        raise ValueError("invalid board status")
    if values["repeat"] not in (None, "none", "daily", "weekly", "monthly", "yearly"):
        raise ValueError("invalid repeat")
    if any(type(values[k]) is not bool for k in ("pinned", "archived")):
        raise ValueError("invalid note flags")
    if type(values["sort_order"]) is not int or not -(2**31) <= values["sort_order"] < 2**31:
        raise ValueError("invalid sort order")
    items = values["items"]
    if items is not None:
        if not isinstance(items, list):
            raise ValueError("invalid checklist")
        clean = []
        seen_ids = set()
        for item in items:
            if not isinstance(item, dict) or not set(item) <= _ITEM_FIELDS or not {"text", "done"} <= set(item):
                raise ValueError("invalid checklist item")
            if not isinstance(item["text"], str) or type(item["done"]) is not bool:
                raise ValueError("invalid checklist item")
            if "id" in item and (not isinstance(item["id"], str) or not item["id"]):
                raise ValueError("invalid checklist item id")
            if "id" in item:
                if item["id"] in seen_ids:
                    raise ValueError("duplicate checklist item id")
                seen_ids.add(item["id"])
            clean.append(dict(item))
        values["items"] = clean
    expected = (
        "task"
        if values["note_type"] in ("checklist", "todo", "goal") or values["board_status"] in ("todo", "doing", "done")
        else "note"
    )
    if kind != expected:
        raise ValueError("inconsistent note kind")
    return {"kind": kind, "id": ident, "values": values}


def _record(note, *, upload_store=None):
    try:
        items = json.loads(note.items) if note.items else None
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid stored checklist") from exc
    if isinstance(items, list):
        cleaned = []
        for item in items:
            if not isinstance(item, dict) or set(item) - _ITEM_FIELDS - _ITEM_LOCAL:
                raise ValueError("unsupported stored checklist item")
            cleaned.append({k: v for k, v in item.items() if k in _ITEM_FIELDS})
        items = cleaned
    values = {key: getattr(note, key) for key in _FIELDS if key != "items"}
    values["items"] = items
    # Database defaults in older profiles may be null.
    for key, default in (("pinned", False), ("archived", False), ("sort_order", 0), ("note_type", "note")):
        if values[key] is None:
            values[key] = default
    kind = (
        "task"
        if values["note_type"] in ("checklist", "todo", "goal") or values["board_status"] in ("todo", "doing", "done")
        else "note"
    )
    if note.image_url:
        if (upload_store is None) or (not note.image_url.startswith(_IMAGE_PREFIX)):
            raise ValueError("note has an unsupported image attachment")
        identifier = note.image_url.removeprefix(_IMAGE_PREFIX)
        # The index supplies the durable identity. Verified bytes can be
        # repaired from a paired device when they are missing locally.
        values["image_ref"] = upload_store.document_reference(note.owner, identifier)
    if note.project_id is not None:
        values["project_id"] = note.project_id
    return normalize({"kind": kind, "id": note.id, "values": values})


def export_with_blocked(db, owner, *, limit: int, upload_store=None, known_ids=()):
    """Return portable records and IDs that must never be treated as deletions."""
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError("invalid limit")
    records, blocked = [], []
    from myai.legacy_notes import ALIAS

    known_ids = set(known_ids)
    notes = db.query(Note).filter(Note.owner == owner).order_by(Note.id).yield_per(128)
    for note in notes:
        if note.note_type == ALIAS and note.id not in known_ids:
            continue
        try:
            record = _record(note, upload_store=upload_store)
        except ValueError:
            blocked.append(note.id)
            continue
        records.append(record)
        if len(records) > limit or len(blocked) > limit:
            raise ValueError("note export limit exceeded")
    return records, blocked


def export_records(db, owner, *, limit: int):
    records, blocked = export_with_blocked(db, owner, limit=limit)
    return records, len(blocked)


def current(db, owner, record, *, upload_store=None):
    _owner(owner)
    record = normalize(record)
    note = db.query(Note).filter(Note.id == record["id"]).one_or_none()
    if note is None:
        return "missing"
    if note.owner != owner:
        return "blocked"
    try:
        stored = _record(note, upload_store=upload_store)
        return "same" if stored == record else "different"
    except ValueError:
        return "blocked"


def _write_values(record, owner, upload_store, db=None):
    values = dict(record["values"])
    # Absent means "Ohne Projekt" on the other device. Older peers never
    # send it; without with_projects the stored project stays untouched.
    values.setdefault("project_id", None)
    if not project_allowed(db, owner, values["project_id"]):
        return None
    reference = values.pop("image_ref", None)
    if reference is not None and (upload_store is None or not upload_store.available(owner, reference)):
        return None
    values["image_url"] = _IMAGE_PREFIX + reference["attachment_id"] if reference else None
    return values


def add_missing(db, owner, record, *, upload_store=None):
    record = normalize(record)
    options = dict(upload_store=upload_store)
    if current(db, owner, record, **options) != "missing":
        raise ValueError("note is no longer missing")
    values = _write_values(record, owner, upload_store, db)
    if values is None:
        return False
    values["items"] = json.dumps(values["items"], ensure_ascii=False) if values["items"] is not None else None
    db.add(Note(id=record["id"], owner=owner, **values))
    return True


def _has_local_metadata(note):
    """A deletion must not destroy data excluded from the portable record."""
    if any(getattr(note, key) for key in ("session_id", "agent_session_id", "ai_classification", "ai_content_hash")):
        return True
    if note.source not in (None, "", "user"):
        return True
    if note.items:
        try:
            items = json.loads(note.items)
        except (ValueError, TypeError):
            return True
        if isinstance(items, list) and any(
            isinstance(item, dict) and any(item.get(key) for key in _ITEM_LOCAL) for item in items
        ):
            return True
    return False


def apply_change(db, owner, existing, incoming, *, upload_store=None):
    """Apply one change if the owned row still exactly matches the expected state.

    Returns False on conflict. The caller owns commit/rollback, and must handle
    an integrity error from a competing insertion by rolling back the transaction.
    """
    _owner(owner)
    if existing is None and incoming is None:
        raise ValueError("change requires a record")
    options = dict(upload_store=upload_store)
    if existing is not None:
        existing = normalize(existing)
    if incoming is not None:
        incoming = normalize(incoming)
    if existing is not None and incoming is not None and existing["id"] != incoming["id"]:
        raise ValueError("record identity cannot change")
    if existing is None:
        if current(db, owner, incoming, **options) != "missing":
            return False
        return add_missing(db, owner, incoming, **options)
    note = db.query(Note).filter(Note.id == existing["id"]).one_or_none()
    if note is None or note.owner != owner:
        return False
    try:
        if _record(note, **options) != existing:
            return False
    except ValueError:
        return False
    if incoming is None and _has_local_metadata(note):
        return False
    # Include every stored column, including timestamps and local metadata, in
    # the compare-and-swap to detect concurrent edits after the read.
    conditions = [column == getattr(note, column.key) for column in Note.__table__.columns]
    query = db.query(Note).filter(*conditions)
    if incoming is None:
        changed = query.delete(synchronize_session=False)
    else:
        values = _write_values(incoming, owner, upload_store, db)
        if values is None:
            return False
        # Preserve checklist-local links by stable item ID, when the item survives.
        old_items = json.loads(note.items) if note.items else []
        incoming_ids = {item.get("id") for item in (values["items"] or []) if item.get("id")}
        for item in old_items:
            if isinstance(item, dict) and any(item.get(k) for k in _ITEM_LOCAL):
                if not item.get("id") or item["id"] not in incoming_ids:
                    return False
        local_by_id = {
            item["id"]: {k: item[k] for k in _ITEM_LOCAL if k in item}
            for item in old_items
            if isinstance(item, dict) and item.get("id")
        }
        if values["items"] is not None:
            values["items"] = [dict(item, **local_by_id.get(item.get("id"), {})) for item in values["items"]]
            values["items"] = json.dumps(values["items"], ensure_ascii=False)
        changed = query.update(values, synchronize_session=False)
    if changed:
        if incoming is None:
            db.expunge(note)
        else:
            db.expire(note)
    return changed == 1
