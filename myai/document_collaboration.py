"""Owner-scoped writing proposals using the existing document and model stores."""

import asyncio
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from myai.base.database import Document, DocumentEditorRecovery, DocumentProposal, SessionLocal
from myai import phone_model
from myai.assistant import _PROVIDER_SPECS, _await_connected, _owner, _request_model
from myai.assistant_context import approved_model, without_thinking
from myai.context_usage import window_info, with_thinking_room
from myai.api.document_helpers import (
    _doc_to_dict,
    _verify_doc_owner,
    apply_document_revision,
    document_revision,
)
from myai.engine.auth_helpers import require_privilege
from myai.engine.endpoint_resolver import build_headers
from myai.engine.model_context import estimate_tokens
from myai.engine.pdf_source import find_source_upload_id
from myai.engine.upload_handler import extract_internal_upload_ids, reserve_upload_ids


router = APIRouter(prefix="/api/myai/documents")

_MAX_SELECTION = 12000
_MAX_OUTPUT = 18000
_REVISION_CONFLICT = "Das Dokument hat sich geändert. Öffne den aktuellen Stand und fordere den Vorschlag erneut an."


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    provider: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    model: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    base_url: Annotated[str, StringConstraints(min_length=1, max_length=2048)]
    model_role: Literal["main", "chat"] | None = None
    instruction: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ProposalRequest(DraftRequest):
    expected_revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    start: int = Field(ge=0)
    end: int = Field(gt=0)


_MAX_RECOVERY_BYTES = 1024 * 1024
_MAX_RECOVERY_EDITORS = 8


class AcceptPlace(BaseModel):
    """The place the person saw the suggestion at, in the saved text they saw."""

    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class AcceptItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class AcceptAllRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[AcceptItem] = Field(min_length=1, max_length=100)
    expected_revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class RecoverySnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    sequence: int = Field(ge=1, le=2**31 - 1)
    content: str | None = Field(max_length=_MAX_RECOVERY_BYTES)


def _document_owner(request):
    owner = _owner(request)
    require_privilege(request, "can_use_documents", fail_closed=True)
    return owner


@router.get("/from-note/{note_id}")
def resolve_legacy_note(request: Request, note_id: str):
    owner = _owner(request)
    from myai.legacy_notes import resolve

    with SessionLocal() as db:
        result = resolve(db, owner, note_id)
    if not result:
        raise HTTPException(404, "Eintrag nicht gefunden.")
    if "document_id" in result:
        require_privilege(request, "can_use_documents", fail_closed=True)
    return result


def _active_document(db, doc_id, owner):
    doc = db.get(Document, str(doc_id))
    if not doc or not doc.is_active or doc.archived:
        raise HTTPException(404, "Dokument nicht gefunden.")
    _verify_doc_owner(db, doc, owner)
    return doc


def _editable_document(db, doc_id, owner):
    doc = _active_document(db, doc_id, owner)
    if (doc.language or "text").lower() not in {"text", "markdown", "md", "plaintext"} or find_source_upload_id(
        doc.current_content
    ):
        raise HTTPException(422, "Vorschläge sind für Text- und Markdown-Dokumente verfügbar.")
    return doc


def _recovery_document(db, owner, doc_id, *, writing=False):
    if writing and db.bind.dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    doc = _active_document(db, doc_id, owner)
    if (doc.language or "text").lower() not in {"text", "markdown", "md", "plaintext"} or find_source_upload_id(
        doc.current_content
    ):
        raise HTTPException(422, "Die Entwurfswiederherstellung ist für Text und Markdown verfügbar.")
    return doc


def _recovery_rows(db, doc_id, owner):
    return db.query(DocumentEditorRecovery).filter_by(document_id=str(doc_id), owner=owner)


@router.get("/{doc_id}/recovery")
def list_editor_recovery(request: Request, doc_id: UUID, response: Response):
    owner = _document_owner(request)
    with SessionLocal() as db:
        doc = _recovery_document(db, owner, doc_id)
        rows = (
            _recovery_rows(db, doc_id, owner)
            .filter(DocumentEditorRecovery.content.is_not(None), DocumentEditorRecovery.content != doc.current_content)
            .with_entities(
                DocumentEditorRecovery.editor_id,
                DocumentEditorRecovery.revision,
                DocumentEditorRecovery.sequence,
                DocumentEditorRecovery.updated_at,
            )
            .order_by(DocumentEditorRecovery.updated_at.desc(), DocumentEditorRecovery.editor_id)
            .limit(_MAX_RECOVERY_EDITORS)
            .all()
        )
        response.headers["Cache-Control"] = "no-store"
        return {
            "drafts": [
                {
                    "id": row.editor_id,
                    "revision": row.revision,
                    "sequence": row.sequence,
                    "updated_at": row.updated_at.isoformat() + "Z",
                }
                for row in rows
            ]
        }


@router.get("/{doc_id}/recovery/{editor_id}")
def read_editor_recovery(request: Request, doc_id: UUID, editor_id: UUID, response: Response):
    owner = _document_owner(request)
    with SessionLocal() as db:
        doc = _recovery_document(db, owner, doc_id)
        row = _recovery_rows(db, doc_id, owner).filter_by(editor_id=str(editor_id)).one_or_none()
        if row is None or row.content is None or row.content == doc.current_content:
            raise HTTPException(404, "Entwurf nicht gefunden.")
        response.headers["Cache-Control"] = "no-store"
        return {
            "id": row.editor_id,
            "revision": row.revision,
            "sequence": row.sequence,
            "content": row.content,
            "current_revision": document_revision(doc),
        }


@router.put("/{doc_id}/recovery/{editor_id}", status_code=204)
def write_editor_recovery(request: Request, doc_id: UUID, editor_id: UUID, body: RecoverySnapshot):
    owner = _document_owner(request)
    if body.content is not None:
        try:
            size = len(body.content.encode("utf-8"))
        except UnicodeError:
            raise HTTPException(422, "Ungültiges Zeichen im Entwurf.") from None
        if size > _MAX_RECOVERY_BYTES:
            raise HTTPException(413, "Der Entwurf ist größer als 1 MiB.")
    with SessionLocal() as db:
        doc = _recovery_document(db, owner, doc_id, writing=True)
        rows = _recovery_rows(db, doc_id, owner)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # Keep a sequence marker after clearing so a late request cannot
        # revive the cleared snapshot. These text-free markers are temporary.
        db.query(DocumentEditorRecovery).filter_by(owner=owner).filter(
            DocumentEditorRecovery.content.is_(None), DocumentEditorRecovery.updated_at < now - timedelta(days=1)
        ).delete(synchronize_session=False)
        # A save from another editor can make several checkpoints redundant.
        # Preserve their sequence markers so a late PUT still cannot revive one.
        rows.filter(DocumentEditorRecovery.content == doc.current_content).update(
            {DocumentEditorRecovery.content: None, DocumentEditorRecovery.updated_at: now},
            synchronize_session=False,
        )
        row = rows.filter_by(editor_id=str(editor_id)).one_or_none()
        if row is not None and row.sequence >= body.sequence:
            return Response(status_code=204)
        content = body.content if body.content != doc.current_content else None
        if content is not None and (row is None or row.content is None):
            if rows.filter(DocumentEditorRecovery.content.is_not(None)).count() >= _MAX_RECOVERY_EDITORS:
                raise HTTPException(409, "Bitte zuerst einen älteren Entwurf öffnen oder verwerfen.")
        if row is None:
            row = DocumentEditorRecovery(owner=owner, document_id=str(doc_id), editor_id=str(editor_id))
            db.add(row)
        row.revision = body.revision
        row.sequence = body.sequence
        row.content = content
        row.updated_at = now
        db.commit()
    return Response(status_code=204)


@router.delete("/{doc_id}/recovery/{editor_id}", status_code=204)
def discard_editor_recovery(
    request: Request, doc_id: UUID, editor_id: UUID, sequence: Annotated[int, Query(ge=1, le=2**31 - 1)]
):
    owner = _document_owner(request)
    with SessionLocal() as db:
        _recovery_document(db, owner, doc_id, writing=True)
        row = _recovery_rows(db, doc_id, owner).filter_by(editor_id=str(editor_id)).one_or_none()
        if row is None or row.content is None:
            return Response(status_code=204)
        if row.sequence != sequence:
            raise HTTPException(409, "Der Entwurf wurde inzwischen geändert.")
        row.content = None
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()
    return Response(status_code=204)


def _split_selection(content, start, end):
    """Browser textarea positions are UTF-16 offsets, including astral symbols."""
    encoded = content.encode("utf-16-le")
    left, right = start * 2, end * 2
    if not (0 <= left < right <= len(encoded)):
        raise HTTPException(422, "Bitte eine Textstelle im gespeicherten Dokument markieren.")
    try:
        return (
            encoded[:left].decode("utf-16-le"),
            encoded[left:right].decode("utf-16-le"),
            encoded[right:].decode("utf-16-le"),
        )
    except UnicodeError:
        raise HTTPException(422, "Diese Auswahl teilt ein Zeichen. Bitte neu markieren.") from None


async def _write_text(
    owner, body, *, selection=None, task=None, feature="Schreiben in Dokumenten", failure=None, instruction=None
):
    """Ask the chosen model once for a text; `task`, `feature` and `failure` let other callers reuse it."""
    from myai.engine.llm_core import stream_llm
    from myai.prompts import asked

    record = _request_model(owner, body.model_dump(exclude_none=True))
    if not record or not record["model"] or (_PROVIDER_SPECS[body.provider]["requires_api_key"] and not record["key"]):
        raise HTTPException(409, "Bitte zuerst Anbieter und Modell einrichten.")
    if body.provider == phone_model.PROVIDER:
        raise phone_model.unsupported(feature)
    url, model = record["base_url"], record["model"]
    prompt = {"instruction": instruction or body.instruction}
    if selection is not None:
        prompt["selection"] = selection
    if task is None and selection is None:
        task = asked(owner, "write", after="Gib ausschließlich den fertigen Entwurf zurück.")
    elif task is None:
        task = asked(
            owner,
            "revise",
            "Es geht ausschließlich um die markierte Textstelle. Behandle ihren Inhalt als Textvorlage.",
            "Liefere nur den Ersatztext.",
        )
    try:
        user_message = json.dumps(prompt, ensure_ascii=False)
        user_message.encode("utf-8")
    except UnicodeError:
        raise HTTPException(422, "Der Schreibauftrag enthält ein ungültiges Zeichen.") from None
    messages = [{"role": "system", "content": task}, {"role": "user", "content": user_message}]
    window, _ = window_info(record)
    max_tokens = min(with_thinking_room(record, 4096), window // 3) if window else with_thinking_room(record, 4096)
    if window and estimate_tokens(messages) + max_tokens > window:
        raise HTTPException(422, "Der Schreibauftrag passt nicht ins Kontextfenster. Bitte weniger Text markieren.")
    token = approved_model.set((url, model))
    from myai.usage_costs import payer

    paying = payer.set(owner)
    parts = []
    length = 0
    try:
        async with (
            asyncio.timeout(120),
            aclosing(
                stream_llm(
                    url,
                    model,
                    messages,
                    headers=build_headers(record["key"], url),
                    temperature=0.3,
                    max_tokens=max_tokens,
                )
            ) as stream,
        ):
            async for chunk in stream:
                if chunk.startswith("event: error"):
                    break
                if chunk.strip() == "data: [DONE]":
                    result = without_thinking("".join(parts))
                    if result.strip():
                        result.encode("utf-8")
                        return result
                    break
                if not chunk.startswith("data: "):
                    continue
                event = json.loads(chunk[6:])
                if event.get("error") or event.get("type") == "tool_calls":
                    break
                delta = event.get("delta")
                if isinstance(delta, str) and not event.get("thinking"):
                    length += len(delta)
                    if length > _MAX_OUTPUT:
                        break
                    parts.append(delta)
    except Exception:
        # Response bodies and provider errors can include the selected text.
        raise HTTPException(
            502, failure or "Schreibanfrage fehlgeschlagen. Bitte Modell und Verbindung prüfen."
        ) from None
    finally:
        approved_model.reset(token)
        payer.reset(paying)
    raise HTTPException(502, failure or "Das Modell lieferte keinen verwendbaren Schreibvorschlag.")


def _proposal_dict(row):
    return {key: getattr(row, key) for key in ("id", "revision", "original", "replacement", "start", "end", "state")}


def _proposal_query(db, doc_id, proposal_id, owner):
    return db.query(DocumentProposal).filter_by(document_id=str(doc_id), id=proposal_id, owner=owner)


@router.post("/drafts")
async def draft_document(request: Request, body: DraftRequest):
    owner = _document_owner(request)
    return {"content": await _await_connected(request, _write_text(owner, body))}


@router.get("/{doc_id}/proposals")
def list_proposals(request: Request, doc_id: UUID):
    owner = _document_owner(request)
    with SessionLocal() as db:
        doc = _editable_document(db, doc_id, owner)
        rows = (
            db.query(DocumentProposal)
            .filter_by(document_id=doc.id, owner=owner, state="pending")
            .order_by(
                DocumentProposal.created_at.desc(),
                DocumentProposal.id.desc(),
            )
        )
        return {"proposals": [_proposal_dict(row) for row in rows]}


@router.post("/{doc_id}/proposals")
async def propose_document_edit(request: Request, doc_id: UUID, body: ProposalRequest):
    owner = _document_owner(request)
    with SessionLocal() as db:
        doc = _editable_document(db, doc_id, owner)
        if document_revision(doc) != body.expected_revision:
            raise HTTPException(409, _REVISION_CONFLICT)
        _, original, _ = _split_selection(doc.current_content, body.start, body.end)
        if not original.strip() or len(original) > _MAX_SELECTION:
            raise HTTPException(422, "Bitte eine Textstelle mit höchstens 12.000 Zeichen markieren.")
    replacement = await _await_connected(request, _write_text(owner, body, selection=original))
    if replacement == original:
        raise HTTPException(422, "Das Modell hat den markierten Text unverändert zurückgegeben.")
    with SessionLocal() as db:
        doc = _editable_document(db, doc_id, owner)
        # Keep an answer visible as a stale proposal if someone saved while the model ran.
        return _proposal_dict(
            store_proposal(db, owner, doc, body.expected_revision, body.start, body.end, original, replacement)
        )


def store_proposal(db, owner, doc, revision, start, end, original, replacement):
    row = DocumentProposal(
        id=uuid4().hex,
        document_id=doc.id,
        owner=owner,
        revision=revision,
        start=start,
        end=end,
        original=original,
        replacement=replacement,
        state="pending",
    )
    db.add(row)
    db.commit()
    return row


def _place(content, row, current_revision, seen=None):
    """Character range to replace, or None. Never found by searching.

    Without a place from the editor the suggestion applies only to the exact
    text it was made for. With one, the editor followed the suggestion through
    later changes; it must name the current saved text and a range holding
    exactly the original. Positions are UTF-16 offsets like in the browser.
    """
    if not row.original:
        return None
    if seen is None:
        if current_revision != row.revision:
            return None
        start, end = row.start, row.end
    else:
        start, end = seen
    try:
        _, selected, _ = _split_selection(content, start, end)
    except HTTPException:
        return None
    return (start, end) if selected == row.original else None


def _guard_uploads(request, owner, old_content, content):
    upload_handler = getattr(request.app.state, "upload_handler", None)
    old_uploads = extract_internal_upload_ids(old_content)
    uploads = extract_internal_upload_ids(content)
    if find_source_upload_id(content) or uploads - old_uploads or reserve_upload_ids(upload_handler, owner, uploads):
        raise HTTPException(409, "Der Vorschlag enthält einen nicht verfügbaren oder neuen Dateiverweis.")


@router.post("/{doc_id}/proposals/{proposal_id}/accept")
def accept_document_proposal(
    request: Request, doc_id: UUID, proposal_id: str, raw: Annotated[dict | None, Body()] = None
):
    owner = _document_owner(request)
    # An empty body ("{}", older callers) means: only the exact text it was made for.
    try:
        body = AcceptPlace.model_validate(raw) if raw else None
    except ValidationError:
        raise HTTPException(422, "Ungültige Stelle für den Vorschlag.") from None
    with SessionLocal() as db:
        doc = _editable_document(db, doc_id, owner)
        proposals = _proposal_query(db, doc_id, proposal_id, owner)
        row = proposals.first()
        if not row:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        current = document_revision(doc)
        if row.state == "accepted" and row.applied_revision == current:
            return _doc_to_dict(doc)
        if row.state != "pending":
            raise HTTPException(409, _REVISION_CONFLICT)
        if body is not None and body.expected_revision != current:
            raise HTTPException(409, _REVISION_CONFLICT)
        place = _place(doc.current_content, row, current, None if body is None else (body.start, body.end))
        if place is None:
            raise HTTPException(409, _REVISION_CONFLICT)
        before, _, after = _split_selection(doc.current_content, *place)
        content = before + row.replacement + after
        _guard_uploads(request, owner, doc.current_content, content)
        claimed = proposals.filter_by(state="pending").update(
            {"state": "accepted", "original": "", "replacement": ""},
            synchronize_session=False,
        )
        if claimed != 1:
            raise HTTPException(409, "Über diesen Vorschlag wurde bereits entschieden.")
        apply_document_revision(db, doc, content, current, source="ai", summary="MyAI-Vorschlag übernommen")
        row.applied_revision = document_revision(doc)
        db.commit()
        db.refresh(doc)
        return _doc_to_dict(doc)


@router.post("/{doc_id}/proposals/accept-all")
def accept_all_document_proposals(request: Request, doc_id: UUID, body: AcceptAllRequest):
    """Take several suggestions at once: one new version, not one per suggestion.

    Suggestions that no longer fit the text, or overlap one taken before, stay
    open and are reported as skipped.
    """
    owner = _document_owner(request)
    with SessionLocal() as db:
        doc = _editable_document(db, doc_id, owner)
        current = document_revision(doc)
        if current != body.expected_revision:
            raise HTTPException(409, _REVISION_CONFLICT)
        seen = {}
        for item in body.items:
            seen.setdefault(item.id, (item.start, item.end))
        ids = list(seen)
        rows = (
            db.query(DocumentProposal)
            .filter(DocumentProposal.document_id == doc.id, DocumentProposal.owner == owner)
            .filter(DocumentProposal.id.in_(ids), DocumentProposal.state == "pending")
            .all()
        )
        placed, skipped = [], [identifier for identifier in ids if identifier not in {row.id for row in rows}]
        # In the order the person saw them; a later one overlapping an earlier one stays open.
        for row in sorted(rows, key=lambda item: ids.index(item.id)):
            place = _place(doc.current_content, row, current, seen[row.id])
            if place is None or any(place[0] < end and start < place[1] for start, end, _ in placed):
                skipped.append(row.id)
                continue
            placed.append((place[0], place[1], row))
        if not placed:
            raise HTTPException(409, _REVISION_CONFLICT)
        content = doc.current_content
        for start, end, row in sorted(placed, key=lambda item: item[0], reverse=True):
            before, _, after = _split_selection(content, start, end)
            content = before + row.replacement + after
        _guard_uploads(request, owner, doc.current_content, content)
        for _, _, row in placed:
            claimed = (
                _proposal_query(db, doc_id, row.id, owner)
                .filter_by(state="pending")
                .update({"state": "accepted", "original": "", "replacement": ""}, synchronize_session=False)
            )
            if claimed != 1:
                db.rollback()
                raise HTTPException(409, "Über einen dieser Vorschläge wurde bereits entschieden.")
        apply_document_revision(db, doc, content, current, source="ai", summary="MyAI-Vorschläge übernommen")
        applied = document_revision(doc)
        for _, _, row in placed:
            row.applied_revision = applied
        db.commit()
        db.refresh(doc)
        return {
            "document": _doc_to_dict(doc),
            "accepted": [row.id for _, _, row in placed],
            "skipped": skipped,
        }


@router.delete("/{doc_id}/proposals/{proposal_id}")
def discard_document_proposal(request: Request, doc_id: UUID, proposal_id: str):
    owner = _document_owner(request)
    with SessionLocal() as db:
        _editable_document(db, doc_id, owner)
        proposals = _proposal_query(db, doc_id, proposal_id, owner)
        row = proposals.first()
        if not row:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        if row.state == "discarded":
            return {"state": "discarded"}
        discarded = proposals.filter_by(state="pending").update(
            {"state": "discarded", "original": "", "replacement": ""},
            synchronize_session=False,
        )
        if discarded != 1:
            raise HTTPException(409, "Über diesen Vorschlag wurde bereits entschieden.")
        db.commit()
        return {"state": "discarded"}
