"""PDFs in MyAI: bring one into the documents, fill it, sign it, keep the signature.

The stored PDF stays as it is; a filled copy is a new stored file with its own
document („… ausgefüllt“ or „… unterschrieben“). The saved signature is a picture kept on this device
only (table `signatures`, encrypted column); it is neither offered to a model
as a tool nor written to a log.
"""

from __future__ import annotations

import base64
import binascii
from io import BytesIO
import os
import re
from typing import Annotated, Literal, Optional
from urllib.parse import quote
import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from myai import pdf_fill, pdf_png, scan_pdf
from myai.assistant import _owner
from myai.base.atomic_io import read_file_bytes
from myai.base.middleware import INTERNAL_TOOL_HEADER
from myai.base.attachment_refs import upload_display_name
from myai.engine.auth_helpers import require_privilege
from myai.engine.pdf_source import find_source_upload_id, render_plain_pdf_markdown

router = APIRouter()

MAX_SIGNATURES = 5
# One request to fill: the answers, the placed pieces and up to five signature pictures.
MAX_FILL_BYTES = 12 * 1024 * 1024
_NO_STORE = {'Cache-Control': 'no-store'}
_PNG_URL = re.compile(r'data:image/png;base64,([A-Za-z0-9+/]+={0,2})\Z')


def _pdf_owner(request: Request) -> str:
    owner = _owner(request)
    # A person's page only: no tool call of a model reaches PDFs or the signature here.
    if request.headers.get(INTERNAL_TOOL_HEADER):
        raise HTTPException(401, 'Anmeldung erforderlich')
    require_privilege(request, 'can_use_documents', fail_closed=True)
    return owner


def _handler(request: Request):
    handler = getattr(request.app.state, 'upload_handler', None)
    if handler is None:
        raise HTTPException(503, 'PDFs können gerade nicht gespeichert werden.')
    return handler


def _stored(request: Request, owner: str, upload_id: str) -> tuple[bytes, dict]:
    """The bytes and index row of one of this person's stored PDFs."""
    handler = _handler(request)
    missing = HTTPException(404, 'Das PDF wurde nicht gefunden.')
    if not handler.validate_upload_id(upload_id):
        raise missing
    # Looking at a file is not taking it into use: a file that waits to be tidied goes on waiting.
    info = handler.get_upload_info(upload_id)
    if not info or info.get('owner') != owner:
        raise missing
    path = info.get('path')
    if (
        not isinstance(path, str)
        or os.path.basename(path) != info.get('id')
        or os.path.islink(path)
        or not handler._inside_upload_dir(path)
        or not os.path.isfile(path)
    ):
        raise missing
    try:
        data = read_file_bytes(path, limit=pdf_fill.MAX_PDF_BYTES)
    except ValueError:
        raise HTTPException(413, 'Das PDF ist größer als 10 MB.') from None
    except FileNotFoundError:
        raise missing from None
    except OSError:
        raise HTTPException(503, 'Das PDF konnte nicht gelesen werden.') from None
    return data, info


def _store(request: Request, owner: str, data: bytes, name: str) -> dict:
    handler = _handler(request)
    if len(data) > min(pdf_fill.MAX_PDF_BYTES, handler.max_upload_size):
        raise HTTPException(413, 'Das PDF ist größer als 10 MB.')
    client = request.client.host if request.client else 'unknown'
    meta = handler.save_upload(UploadFile(BytesIO(data), filename=name), client, owner=owner)
    if meta.get('mime') != 'application/pdf' or meta.get('owner', owner) != owner:
        raise HTTPException(503, 'Das PDF konnte nicht gespeichert werden.')
    return meta


def _title(value: Optional[str], fallback: str = 'PDF') -> str:
    """A document title from a file name or title: one line, no folders, no „.pdf“."""
    text = re.sub(r'[\x00-\x1f\x7f]+', ' ', value or '').replace('\\', '/').rsplit('/', 1)[-1]
    text = re.sub(r'\s+', ' ', re.sub(r'\.pdf\Z', '', text.strip(), flags=re.IGNORECASE)).strip(' .')
    return text[:150] or fallback


def _add_document(request, owner, upload_id, title, text, *, session_id=None, project_id=None, project_given=False):
    from myai.api.document_helpers import _doc_to_dict, add_document
    from myai.base.database import Session as ChatSession, SessionLocal
    from myai.engine.upload_handler import reserve_upload_references

    content = render_plain_pdf_markdown(upload_id, title, text)
    db = SessionLocal()
    try:
        if session_id is not None:
            session = db.get(ChatSession, session_id)
            if session is None or session.owner != owner:
                raise HTTPException(404, 'Der Chat wurde nicht gefunden.')
        if project_given and project_id is not None:
            from myai.project_items import owned_project

            try:
                owned_project(db, owner, project_id)
            except ValueError as error:
                raise HTTPException(404, str(error)) from None
        if reserve_upload_references(_handler(request), owner, content):
            raise HTTPException(409, 'Das PDF ist nicht mehr vorhanden.')
        document = add_document(
            db,
            owner=owner,
            title=title,
            content=content,
            language='markdown',
            session_id=session_id,
            identifier=str(uuid.uuid4()),
            project_id=project_id,
            project_given=project_given,
        )
        db.commit()
        db.refresh(document)
        return _doc_to_dict(document)
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(500, 'Das Dokument konnte nicht angelegt werden.') from None
    finally:
        db.close()


def _fail(error: pdf_fill.PdfError):
    return HTTPException(error.status, str(error))


# ---------------------------------------------------------------------------
# Into the documents


@router.post('/api/documents/import-pdf')
async def import_pdf(request: Request):
    """A PDF from the device becomes a document: the file is stored, its text is readable."""
    owner = _pdf_owner(request)
    async with request.form(max_files=1, max_fields=3) as form:
        file = form.get('file')
        if not isinstance(file, UploadFile):
            raise HTTPException(400, 'Es wurde kein PDF mitgeschickt.')
        session_id, project_id = form.get('session_id'), form.get('project_id')
        if not all(
            value is None or (isinstance(value, str) and 0 < len(value) <= 256) for value in (session_id, project_id)
        ):
            raise HTTPException(422, 'Ungültige Angabe.')
        name = file.filename or ''
        data = await file.read(pdf_fill.MAX_PDF_BYTES + 1)

    def work():
        try:
            text, _ = pdf_fill.extract_text(data)
        except pdf_fill.PdfError as error:
            raise _fail(error) from None
        title = _title(name)
        meta = _store(request, owner, data, title + '.pdf')
        return _add_document(
            request,
            owner,
            meta['id'],
            title,
            text,
            session_id=session_id,
            project_id=project_id,
            project_given=project_id is not None,
        )

    return await run_in_threadpool(work)


# ---------------------------------------------------------------------------
# Fill and sign


class _Piece(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['text', 'cross', 'signature']
    page: int = Field(ge=0, lt=pdf_fill.MAX_PAGES)
    x: float
    y: float
    size: Optional[float] = None
    width: Optional[float] = None
    height: Optional[float] = None
    text: Optional[Annotated[str, Field(max_length=pdf_fill.MAX_TEXT)]] = None
    image: Optional[Annotated[str, Field(max_length=2 * pdf_fill.MAX_SIGNATURE_BYTES)]] = None


class _FillInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    values: dict[Annotated[str, Field(max_length=500)], StrictBool | StrictStr] = Field(
        default_factory=dict, max_length=pdf_fill.MAX_FIELDS
    )
    added: list[_Piece] = Field(default_factory=list, max_length=pdf_fill.MAX_ADDED)
    title: Optional[Annotated[str, Field(max_length=300)]] = None
    # The PDF document this copy was filled from: the copy is filed next to it.
    document_id: Optional[Annotated[str, Field(pattern=r'^[0-9a-fA-F-]{36}$')]] = None
    save: bool = False


def _png(value: Optional[str]) -> bytes:
    match = _PNG_URL.match(value or '')
    if not match:
        raise HTTPException(422, 'Die Unterschrift ist kein brauchbares Bild.')
    try:
        return base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, 'Die Unterschrift ist kein brauchbares Bild.') from None


@router.get('/api/myai/pdf/{upload_id}/fields')
def pdf_fields(upload_id: str, request: Request):
    """Page sizes and fillable fields of a stored PDF."""
    owner = _pdf_owner(request)
    data, info = _stored(request, owner, upload_id)
    try:
        described = pdf_fill.describe(data)
    except pdf_fill.PdfError as error:
        raise _fail(error) from None
    return {**described, 'title': _title(upload_display_name(info))}


def _fill(request, owner, upload_id, body):
    data, info = _stored(request, owner, upload_id)
    added = []
    for piece in body.added:
        entry = piece.model_dump(exclude_none=True)
        if piece.type == 'signature':
            entry['image'] = _png(piece.image)
        added.append(entry)
    project_id, filed = None, False
    if body.document_id:
        from myai.base.database import Document, SessionLocal

        with SessionLocal() as db:
            source = db.get(Document, body.document_id)
            if (
                source is None
                or source.owner != owner
                or find_source_upload_id(source.current_content or '') != upload_id
            ):
                raise HTTPException(404, 'Das Dokument wurde nicht gefunden.')
            project_id, filed = source.project_id, True
    try:
        result, fixed = pdf_fill.fill(data, body.values, added)
        text, _ = pdf_fill.extract_text(result) if body.save else ('', False)
    except pdf_fill.PdfError as error:
        raise _fail(error) from None
    title = _title(body.title or upload_display_name(info))
    if not title.endswith((' ausgefüllt', ' unterschrieben')):
        title += ' unterschrieben' if any(piece.type == 'signature' for piece in body.added) else ' ausgefüllt'
    if not body.save:
        # For a download or a mail: handed over as it is. Nothing of it stays on this device,
        # so a signed copy the person did not keep lies nowhere.
        return Response(
            result,
            media_type='application/pdf',
            headers={
                **_NO_STORE,
                'Content-Disposition': "attachment; filename*=UTF-8''" + quote(title + '.pdf', safe=''),
                'X-Content-Type-Options': 'nosniff',
            },
        )
    meta = _store(request, owner, result, title + '.pdf')
    document = _add_document(request, owner, meta['id'], title, text, project_id=project_id, project_given=filed)
    return {'upload_id': meta['id'], 'name': title + '.pdf', 'fixed': fixed, 'document': document}


@router.post('/api/myai/pdf/{upload_id}/fill')
async def fill_pdf(upload_id: str, request: Request):
    """A filled copy: with `save` a new stored file and document, otherwise the PDF itself. The original stays."""
    owner = _pdf_owner(request)
    too_big = HTTPException(413, 'Das sind zu viele Angaben für ein PDF.')
    try:
        announced = int(request.headers.get('content-length') or 0)
    except ValueError:
        announced = 0
    if announced > MAX_FILL_BYTES:
        raise too_big
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_FILL_BYTES:
            raise too_big
        raw.extend(chunk)
    try:
        body = _FillInput.model_validate_json(bytes(raw))
    except (ValidationError, ValueError):
        raise HTTPException(422, pdf_fill._MISMATCH) from None
    return await run_in_threadpool(_fill, request, owner, upload_id, body)


@router.post('/api/myai/pdf/open')
async def open_pdf_file(request: Request):
    """A PDF that is only looked at and filled (a mail attachment): stored for the view, not kept.

    Nothing refers to this file, so it is noted for tidying at once and goes when its day is over,
    unless something has taken it into use by then (a chat, a document).
    """
    owner = _pdf_owner(request)
    async with request.form(max_files=1, max_fields=1) as form:
        file = form.get('file')
        if not isinstance(file, UploadFile):
            raise HTTPException(400, 'Es wurde kein PDF mitgeschickt.')
        name = file.filename or ''
        data = await file.read(pdf_fill.MAX_PDF_BYTES + 1)

    def work():
        try:
            pdf_fill.open_pdf(data)
        except pdf_fill.PdfError as error:
            raise _fail(error) from None
        title = _title(name)
        meta = _store(request, owner, data, title + '.pdf')
        from myai.chat_delete import tidy_later

        handler = _handler(request)
        handler.note_released(meta['id'], owner=owner)
        # Beside the answer: what waited long enough before goes now (this file waits its day).
        tidy_later(handler, owner)
        return {'upload_id': meta['id'], 'name': title + '.pdf'}

    return await run_in_threadpool(work)


# ---------------------------------------------------------------------------
# Scan: photos of paper become one PDF


@router.post('/api/myai/scan')
async def scan_to_pdf(request: Request):
    """The pages (JPEG, in order) as one PDF for the page to attach or keep; nothing is stored here."""
    _pdf_owner(request)
    try:
        async with request.form(max_files=scan_pdf.MAX_PAGES, max_fields=1) as form:
            title = form.get('title')
            if title is not None and not (isinstance(title, str) and len(title) <= 300):
                raise HTTPException(422, 'Ungültige Angabe.')
            pages = form.getlist('pages')
            if not pages or not all(isinstance(page, UploadFile) for page in pages):
                raise HTTPException(400, scan_pdf.NO_PAGES)
            data = [await page.read(scan_pdf.MAX_PAGE_BYTES + 1) for page in pages]
    except StarletteHTTPException as error:  # the form reader's own refusals come in English
        if error.status_code == 400 and error.detail != scan_pdf.NO_PAGES:
            raise HTTPException(400, scan_pdf.TOO_MANY) from None
        raise
    name = _title(title, 'Scan') + '.pdf'

    def work():
        try:
            return scan_pdf.build_pdf(data, name[:-4])
        except scan_pdf.ScanError as error:
            raise HTTPException(422, str(error)) from None

    pdf = await run_in_threadpool(work)
    return Response(
        pdf,
        media_type='application/pdf',
        headers={**_NO_STORE, 'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
    )


# ---------------------------------------------------------------------------
# The saved signature


class _SignatureInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    image: Annotated[str, Field(max_length=2 * pdf_fill.MAX_SIGNATURE_BYTES)]


def _signature_rows(db, owner):
    from myai.base.database import Signature

    return db.query(Signature).filter(Signature.owner == owner).order_by(Signature.created_at.desc()).all()


@router.get('/api/myai/pdf/signatures')
def list_signatures(request: Request, response: Response):
    owner = _pdf_owner(request)
    from myai.base.database import SessionLocal

    response.headers.update(_NO_STORE)
    with SessionLocal() as db:
        rows = _signature_rows(db, owner)
        return {
            'signatures': [
                {
                    'id': row.id,
                    'image': 'data:image/png;base64,' + row.data_png,
                    'width': row.width,
                    'height': row.height,
                }
                for row in rows
                if row.data_png
            ]
        }


@router.post('/api/myai/pdf/signatures')
def save_signature(body: _SignatureInput, request: Request, response: Response):
    owner = _pdf_owner(request)
    from myai.base.database import SessionLocal, Signature

    try:
        colour, alpha, width, height = pdf_fill.signature_image(_png(body.image))
    except pdf_fill.PdfError as error:
        raise _fail(error) from None
    if not any(alpha):
        raise HTTPException(422, 'Die Unterschrift ist leer.')
    # Stored as a fresh picture: nothing but the drawn lines is kept.
    encoded = base64.b64encode(pdf_png.write_rgba(colour, alpha, width, height)).decode('ascii')
    response.headers.update(_NO_STORE)
    with SessionLocal() as db:
        rows = _signature_rows(db, owner)
        for row in rows[MAX_SIGNATURES - 1 :]:
            db.delete(row)
        row = Signature(
            id=uuid.uuid4().hex, owner=owner, name='Unterschrift', data_png=encoded, width=width, height=height
        )
        db.add(row)
        db.commit()
        return {'id': row.id, 'image': 'data:image/png;base64,' + encoded, 'width': width, 'height': height}


@router.delete('/api/myai/pdf/signatures/{signature_id}')
def delete_signature(signature_id: str, request: Request):
    owner = _pdf_owner(request)
    from myai.base.database import SessionLocal, Signature

    if not re.fullmatch(r'[0-9a-f]{32}', signature_id):
        raise HTTPException(404, 'Die Unterschrift wurde nicht gefunden.')
    with SessionLocal() as db:
        row = db.get(Signature, signature_id)
        if row is None or row.owner != owner:
            raise HTTPException(404, 'Die Unterschrift wurde nicht gefunden.')
        db.delete(row)
        db.commit()
    return {'deleted': True}
