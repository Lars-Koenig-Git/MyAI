"""Move legacy written notes into the document library, leaving stable links."""

from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import or_

from myai.base.database import Document, DocumentVersion, Note, Session


ALIAS = "document_alias"
TASK_LANES = ("todo", "doing", "done")
TEXT_TYPES = ("note", "draw", "drawing")


def document_id(note_id):
    return str(uuid5(NAMESPACE_URL, f"myai:legacy-note:{note_id}"))


def is_written_note(note_type, status=None, due_date=None, items=None):
    return (
        (note_type or "note") in TEXT_TYPES
        and status not in TASK_LANES
        and not due_date
        and items in (None, "", "[]", "null")
    )


def _content(note):
    content = note.content or ""
    if not note.image_url or note.image_url in content:
        return content
    if note.image_url.startswith("/api/upload/"):
        image = note.image_url.replace("(", "%28").replace(")", "%29")
        return f"{content}\n\n![Bild]({image})".lstrip("\n")
    # Retain an older external image reference as text. Opening the
    # migrated document must not load an external tracking image.
    return f"{content}\n\nBildadresse: `{note.image_url.replace(chr(96), '')}`".lstrip("\n")


def migrate(db, owner=None, *, note_id=None):
    """Stage migration in the caller's transaction, including backup restore."""
    candidates = db.query(Note).filter(
        Note.owner.is_not(None),
        Note.owner != "",
        or_(Note.note_type.in_(TEXT_TYPES), Note.note_type.is_(None)),
        or_(Note.board_status.is_(None), ~Note.board_status.in_(TASK_LANES)),
        or_(Note.due_date.is_(None), Note.due_date == ""),
        or_(Note.items.is_(None), Note.items.in_(("", "[]", "null"))),
    )
    if owner is not None:
        candidates = candidates.filter(Note.owner == owner)
    if note_id is not None:
        candidates = candidates.filter(Note.id == note_id)
    for note in candidates.yield_per(128):
        identifier = document_id(note.id)
        doc = db.get(Document, identifier)
        if doc and doc.owner != note.owner:
            # Do not consume the original if the destination ID is occupied.
            continue
        content = _content(note)
        if not doc:
            chat = db.get(Session, note.session_id) if note.session_id else None
            link = chat.id if chat and chat.owner == note.owner and chat.name not in ("Nobody", "Incognito") else None
            doc = Document(
                id=identifier,
                owner=note.owner,
                session_id=link,
                title=note.title or "Unbenannte Notiz",
                language="markdown",
                current_content=content,
                version_count=1,
                is_active=True,
                archived=bool(note.archived),
                project_id=note.project_id,
                created_at=note.created_at,
                updated_at=note.updated_at,
            )
            db.add(doc)
            db.flush()
            db.add(
                DocumentVersion(
                    id=str(uuid5(NAMESPACE_URL, f"myai:legacy-note-version:{note.id}")),
                    document_id=identifier,
                    version_number=1,
                    content=content,
                    summary="Aus Notes übernommen",
                    source="ai" if note.source == "agent" else "user",
                    created_at=note.created_at,
                )
            )
        elif (
            content != doc.current_content
            and not db.query(DocumentVersion.id).filter_by(document_id=identifier, content=content).first()
        ):
            # A peer may still bring an older note after receiving its
            # document. Preserve a differing text as history, not as a copy
            # in the library or as an overwrite of the current edit.
            number = doc.version_count or 1
            db.add_all(
                [
                    DocumentVersion(
                        id=str(uuid5(NAMESPACE_URL, f"{identifier}:legacy:{number + 1}")),
                        document_id=identifier,
                        version_number=number + 1,
                        content=content,
                        summary="Abweichende frühere Notiz vom anderen Gerät",
                        source="user",
                    ),
                    DocumentVersion(
                        id=str(uuid5(NAMESPACE_URL, f"{identifier}:legacy:{number + 2}")),
                        document_id=identifier,
                        version_number=number + 2,
                        content=doc.current_content,
                        summary="Aktuelle Fassung beibehalten",
                        source="user",
                    ),
                ]
            )
            doc.version_count = number + 2
        note.note_type = ALIAS
        note.content = None
        note.items = None
        # Keep ID and remaining legacy metadata for old links, older peers
        # and backups. It is never an editable note or a second copy of text.


def resolve(db, owner, old_id):
    """Resolve an old #note link, including full IDs on newly paired devices."""
    note = db.get(Note, old_id)
    if note is None and len(old_id) >= 8:
        candidates = (
            db.query(Note).filter(Note.owner == owner, Note.id.startswith(old_id, autoescape=True)).limit(2).all()
        )
        note = candidates[0] if len(candidates) == 1 else None
    if note and note.owner != owner:
        return None
    identifier = document_id(note.id if note else old_id)
    doc = db.get(Document, identifier)
    if doc and doc.owner == owner and doc.is_active:
        return {"document_id": doc.id}
    if (
        note
        and note.note_type != ALIAS
        and not is_written_note(note.note_type, note.board_status, note.due_date, note.items)
    ):
        return {"task_id": note.id}
    return None
