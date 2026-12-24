"""Public MyAI application-shell routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from myai.engine.auth_helpers import require_user
from myai.base.database import Contact, SessionLocal
import csv
import io
import json
import os
import uuid

from myai.calendar_connectors import (
    CALENDAR_LIMIT,
    android_google_authorize,
    android_google_callback,
    android_microsoft_authorize,
    android_microsoft_callback,
    connect_caldav,
    connect_ics,
    connector_readiness,
    delete_account as delete_calendar_account,
    get_calendar_selection,
    list_accounts as list_calendar_accounts,
    oauth_authorize as calendar_oauth_authorize,
    oauth_callback as calendar_oauth_callback,
    save_calendar_selection,
    sync_all_accounts,
)
from myai.product_profile import load_product_profile
from myai.service_info import load_service_info


router = APIRouter(prefix="/api/myai", tags=["myai"])


def _contact_values(value) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            value = [value]
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        cleaned = str(item or "").strip()[:500]
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result[:20]


def _contact_dict(contact: Contact) -> dict:
    return {
        "id": contact.id,
        "uid": contact.id,
        "name": contact.name or "",
        "emails": _contact_values(contact.emails),
        "phones": _contact_values(contact.phones),
        "address": contact.address or "",
        "source": contact.source or "local",
    }


def _clean_contact_payload(data: dict) -> dict:
    name = str(data.get("name") or "").strip()[:300]
    emails = _contact_values(data.get("emails") or data.get("email") or [])
    phones = _contact_values(data.get("phones") or data.get("phone") or [])
    address = str(data.get("address") or "").strip()[:3000]
    if not name and emails:
        name = emails[0].split("@", 1)[0]
    if not name and phones:
        name = phones[0]
    if not (name or emails or phones or address):
        raise HTTPException(400, "Add a name, email address, phone number, or address")
    return {"name": name or "Contact", "emails": emails, "phones": phones, "address": address}


def _contact_owner(request: Request) -> str:
    owner = require_user(request)
    if not owner:
        raise HTTPException(401, "Sign in to manage contacts")
    return owner


@router.get("/profile")
async def get_product_profile() -> JSONResponse:
    """Describe the MyAI shell without exposing account or user state."""

    profile = load_product_profile()
    # Costs, open source and privacy facts of every provider and search service; no user data.
    profile['service_info'] = load_service_info()
    if os.environ.get('MYAI_RUNTIME') == 'android':
        profile['runtime'] = {
            'platform': 'android',
            'google_drive_backup': os.environ.get('MYAI_ANDROID_GOOGLE_DRIVE') == '1',
            'local_voice': os.environ.get('MYAI_ANDROID_VOICE') == '1',
            'android_local_model': bool(os.environ.get('MYAI_ANDROID_LLAMA_LIB')),
        }
    return JSONResponse(
        content=profile,
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/contacts")
async def get_contacts(
    q: str = Query("", max_length=300),
    owner: str = Depends(_contact_owner),
) -> dict:
    db = SessionLocal()
    try:
        query = db.query(Contact).filter(Contact.owner == owner)
        needle = q.strip().lower()
        contacts = [_contact_dict(contact) for contact in query.order_by(Contact.name.asc()).all()]
        if needle:
            contacts = [
                contact
                for contact in contacts
                if needle in contact["name"].lower()
                or any(needle in value.lower() for value in contact["emails"] + contact["phones"])
                or needle in contact["address"].lower()
            ]
        return {"contacts": contacts[:500], "results": contacts[:20], "count": len(contacts)}
    finally:
        db.close()


@router.post("/contacts")
async def create_contact(data: dict, owner: str = Depends(_contact_owner)) -> dict:
    values = _clean_contact_payload(data)
    db = SessionLocal()
    try:
        # Avoid duplicate entries when a compose flow offers to save someone
        # already present in the same owner's address book.
        wanted = {email.lower() for email in values["emails"]}
        if wanted:
            for existing in db.query(Contact).filter(Contact.owner == owner).all():
                if wanted.intersection(email.lower() for email in _contact_values(existing.emails)):
                    return {"ok": True, "success": True, "contact": _contact_dict(existing), "duplicate": True}
        contact = Contact(
            id=str(uuid.uuid4()),
            owner=owner,
            name=values["name"],
            emails=json.dumps(values["emails"]),
            phones=json.dumps(values["phones"]),
            address=values["address"],
            source="local",
        )
        db.add(contact)
        db.commit()
        db.refresh(contact)
        return {"ok": True, "success": True, "contact": _contact_dict(contact)}
    finally:
        db.close()


@router.put("/contacts/{contact_id}")
async def update_contact(contact_id: str, data: dict, owner: str = Depends(_contact_owner)) -> dict:
    values = _clean_contact_payload(data)
    db = SessionLocal()
    try:
        contact = db.query(Contact).filter(Contact.id == contact_id, Contact.owner == owner).first()
        if not contact:
            raise HTTPException(404, "Kontakt nicht gefunden.")
        contact.name = values["name"]
        contact.emails = json.dumps(values["emails"])
        contact.phones = json.dumps(values["phones"])
        contact.address = values["address"]
        db.commit()
        return {"ok": True, "success": True, "contact": _contact_dict(contact)}
    finally:
        db.close()


@router.delete("/contacts/{contact_id}")
async def remove_contact(contact_id: str, owner: str = Depends(_contact_owner)) -> dict:
    db = SessionLocal()
    try:
        contact = db.query(Contact).filter(Contact.id == contact_id, Contact.owner == owner).first()
        if not contact:
            raise HTTPException(404, "Kontakt nicht gefunden.")
        db.delete(contact)
        db.commit()
        return {"ok": True, "success": True}
    finally:
        db.close()


@router.post("/contacts/import")
async def import_contacts(data: dict, owner: str = Depends(_contact_owner)) -> dict:
    raw = str(data.get("vcf") or data.get("csv") or data.get("text") or "")
    if not raw.strip() or len(raw.encode("utf-8")) > 2_000_000:
        raise HTTPException(400, "Choose a vCard or CSV file up to 2 MB")
    rows: list[dict] = []
    if "BEGIN:VCARD" in raw.upper():
        from myai.api.contacts.contacts_routes import _parse_vcards

        rows = _parse_vcards(raw)
    else:
        reader = csv.DictReader(io.StringIO(raw))
        for row in reader:
            lowered = {str(key or "").strip().lower(): value for key, value in row.items()}
            rows.append(
                {
                    "name": lowered.get("name") or lowered.get("full name") or lowered.get("full_name") or "",
                    "emails": [lowered.get("email") or lowered.get("email address") or ""],
                    "phones": [lowered.get("phone") or lowered.get("telephone") or ""],
                    "address": lowered.get("address") or "",
                }
            )
    imported = 0
    for row in rows[:500]:
        try:
            result = await create_contact(row, owner)
            if not result.get("duplicate"):
                imported += 1
        except HTTPException:
            continue
    return {"ok": True, "success": True, "imported": imported, "seen": min(len(rows), 500)}


@router.get("/contacts/export")
async def export_contacts(
    format: str = Query("vcf", pattern="^(vcf|csv)$"),
    owner: str = Depends(_contact_owner),
) -> Response:
    db = SessionLocal()
    try:
        contacts = [
            _contact_dict(row) for row in db.query(Contact).filter(Contact.owner == owner).order_by(Contact.name).all()
        ]
    finally:
        db.close()
    if format == "csv":
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["Name", "Email", "Phone", "Address"])
        for contact in contacts:
            writer.writerow(
                [
                    contact["name"],
                    "; ".join(contact["emails"]),
                    "; ".join(contact["phones"]),
                    contact["address"],
                ]
            )
        content, media, filename = stream.getvalue(), "text/csv; charset=utf-8", "myai-contacts.csv"
    else:
        from myai.api.contacts.contacts_routes import _build_vcard

        cards = [
            _build_vcard(
                contact["name"],
                contact["emails"][0] if contact["emails"] else "",
                contact["id"],
                emails=contact["emails"],
                address=contact["address"],
                phones=contact["phones"],
            )
            for contact in contacts
        ]
        content, media, filename = "\r\n".join(cards), "text/vcard; charset=utf-8", "myai-contacts.vcf"
    return Response(
        content=content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


@router.get("/calendar/connectors")
async def get_calendar_connectors(owner: str = Depends(require_user)) -> dict:
    return {
        "accounts": list_calendar_accounts(owner),
        "readiness": connector_readiness(),
        "platform": "android" if os.environ.get("MYAI_RUNTIME") == "android" else "desktop",
    }


@router.get("/calendar/oauth/{provider}/authorize")
async def authorize_calendar_provider(
    provider: str,
    request: Request,
    owner: str = Depends(require_user),
):
    return calendar_oauth_authorize(provider, owner, request)


@router.post("/calendar/connectors/caldav")
async def add_caldav_connector(request: Request, owner: str = Depends(require_user)) -> JSONResponse:
    # Read a bounded credential payload without including submitted values in
    # FastAPI's validation error response.
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 16 * 1024:
            raise HTTPException(413, "Die Kontodaten sind zu groß.")
        payload.extend(chunk)
    try:
        settings = json.loads(payload)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Die Kontodaten sind ungültig.") from None
    return JSONResponse(await connect_caldav(owner, settings), headers={"Cache-Control": "no-store"})


@router.post("/calendar/connectors/ics")
async def add_ics_connector(request: Request, owner: str = Depends(require_user)) -> JSONResponse:
    # The calendar address is a secret: read a bounded body and keep it out of validation errors.
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 8 * 1024:
            raise HTTPException(413, "Die Kalender-Adresse ist zu lang.")
        payload.extend(chunk)
    try:
        settings = json.loads(payload)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Die Kalender-Adresse ist ungültig.") from None
    return JSONResponse(await connect_ics(owner, settings), headers={"Cache-Control": "no-store"})


@router.get("/calendar/oauth/{provider}/callback")
async def callback_calendar_provider(
    provider: str,
    request: Request,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    owner: str = Depends(require_user),
):
    return await calendar_oauth_callback(
        provider,
        code=code,
        state=state,
        error=error,
        request=request,
        owner=owner,
    )


@router.post("/calendar/native/microsoft/start")
async def start_android_microsoft_calendar(request: Request, owner: str = Depends(require_user)) -> JSONResponse:
    return JSONResponse(
        {"authorize": android_microsoft_authorize(owner, request)},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/calendar/native/microsoft/callback")
async def finish_android_microsoft_calendar(request: Request, owner: str = Depends(require_user)):
    # Keep the provider response out of web history and HTTP request URLs.
    payload = await _read_native_calendar_payload(request, 8192)
    try:
        result = payload.decode("ascii")
    except UnicodeDecodeError:
        raise HTTPException(422, "Die Kalenderantwort ist ungültig.") from None
    return await android_microsoft_callback(result, request, owner)


async def _read_native_calendar_payload(request: Request, limit: int) -> bytearray:
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > limit:
            raise HTTPException(413, "Die Kalenderantwort ist zu groß.")
        payload.extend(chunk)
    return payload


@router.post("/calendar/native/google/start")
async def start_android_google_calendar(request: Request, owner: str = Depends(require_user)) -> JSONResponse:
    return JSONResponse(
        {"request_id": android_google_authorize(owner, request)},
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/calendar/native/google/callback")
async def finish_android_google_calendar(request: Request, owner: str = Depends(require_user)):
    body = await _read_native_calendar_payload(request, 32768)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Die Kalenderantwort ist ungültig.") from None
    if not isinstance(payload, dict) or set(payload) not in (
        {"request_id", "error"},
        {"request_id", "access_token", "scopes"},
    ):
        raise HTTPException(422, "Die Kalenderantwort ist ungültig.")
    return await android_google_callback(payload, request, owner)


class CalendarSelection(BaseModel, extra="forbid"):
    calendar_ids: list[str] = Field(max_length=CALENDAR_LIMIT)


@router.post("/calendar/sync")
async def sync_calendar_connectors(owner: str = Depends(require_user)) -> dict:
    return await sync_all_accounts(owner)


@router.get("/calendar/connectors/{account_id}/selection")
async def read_calendar_selection(account_id: str, owner: str = Depends(require_user)) -> dict:
    return await get_calendar_selection(owner, account_id)


@router.put("/calendar/connectors/{account_id}/selection")
async def update_calendar_selection(
    account_id: str, selection: CalendarSelection, owner: str = Depends(require_user)
) -> dict:
    return await save_calendar_selection(owner, account_id, selection.calendar_ids)


class CalendarTakeover(BaseModel, extra="forbid"):
    zone: str = Field(default="", max_length=80)
    untitled: bool = False


@router.post("/calendar/connectors/{account_id}/takeover")
async def take_over_calendar(account_id: str, wish: CalendarTakeover, owner: str = Depends(require_user)) -> dict:
    from myai.calendar_takeover import take_over

    return await take_over(owner, account_id, wish.zone, wish.untitled)


@router.delete("/calendar/connectors/{account_id}")
async def remove_calendar_connector(account_id: str, owner: str = Depends(require_user)) -> dict:
    if not await delete_calendar_account(owner, account_id):
        raise HTTPException(404, "Kalenderkonto nicht gefunden.")
    return {"ok": True}
