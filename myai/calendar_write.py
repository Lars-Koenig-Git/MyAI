"""Exact, owner-bound confirmations for external personal appointments."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
import hashlib
import json
import re
import secrets
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
import httpx
from pydantic import BaseModel, Field, StrictBool, StrictStr

from myai.base.database import CalendarEvent, PendingExternalAction, SessionLocal
from myai import calendar_write_access as access
from myai.assistant import _owner
from myai.calendar_connectors import sync_account
from myai.calendar_write_transport import CalendarWriteClient


router = APIRouter(prefix="/api/myai/calendar/write")
_DOMAIN = access.DOMAIN
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})\Z")
_ETAG = re.compile(r'"[\x21\x23-\x7e]{1,512}"\Z')


class Appointment(BaseModel, extra="forbid"):
    summary: StrictStr = Field(min_length=1, max_length=256)
    dtstart: StrictStr = Field(max_length=35)
    dtend: StrictStr = Field(max_length=35)
    all_day: StrictBool = False
    description: StrictStr = Field(default="", max_length=10000)
    location: StrictStr = Field(default="", max_length=500)


class PreviewRequest(BaseModel, extra="forbid"):
    action: Literal["create", "update", "delete"]
    uid: StrictStr | None = Field(default=None, min_length=1, max_length=256)
    event: Appointment | None = None


class Confirmation(BaseModel, extra="forbid"):
    digest: StrictStr = Field(pattern=r"^[a-f0-9]{64}$")


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("ascii")).hexdigest()


def _appointment(raw: Appointment):
    summary = raw.summary.strip()
    if not summary or any(ord(c) < 32 for c in summary + raw.location):
        raise ValueError("Der Termin braucht einen gültigen Titel und Ort.")
    if any(ord(c) < 32 and c not in "\t\n\r" for c in raw.description):
        raise ValueError("Die Terminbeschreibung enthält unzulässige Zeichen.")
    for value in (summary, raw.location, raw.description):
        value.encode("utf-8")
    if raw.all_day:
        if not _DAY.fullmatch(raw.dtstart) or not _DAY.fullmatch(raw.dtend):
            raise ValueError("Ganztägige Termine brauchen ein Start- und Enddatum.")
        first, last = date.fromisoformat(raw.dtstart), date.fromisoformat(raw.dtend)
        start, end = {"date": first.isoformat()}, {"date": last.isoformat()}
    else:
        if not _TIME.fullmatch(raw.dtstart) or not _TIME.fullmatch(raw.dtend):
            raise ValueError("Start und Ende brauchen eine Uhrzeit mit Zeitzone.")
        first, last = (datetime.fromisoformat(text).astimezone(timezone.utc) for text in (raw.dtstart, raw.dtend))
        start, end = (
            {"dateTime": instant.isoformat().replace("+00:00", "Z"), "timeZone": "UTC"} for instant in (first, last)
        )
    if last <= first:
        raise ValueError("Das Terminende muss nach dem Start liegen.")
    return {"title": summary, "description": raw.description, "location": raw.location, "start": start, "end": end}


def _current_google(response, event_id):
    original = response.json()
    if (
        not isinstance(original, dict)
        or original.get("id") != event_id
        or original.get("eventType") != "default"
        or original.get("status") not in {"confirmed", "tentative"}
        or not isinstance(original.get("organizer"), dict)
        or original["organizer"].get("self") is not True
        or ("attendees" in original and original["attendees"] != [])
        or any(
            original.get(key)
            for key in (
                "attendeesOmitted",
                "recurrence",
                "recurringEventId",
                "originalStartTime",
                "attachments",
                "conferenceData",
                "hangoutLink",
                "locked",
            )
        )
    ):
        raise ValueError("Dieser Termin hat Gäste, eine Serie oder besondere Anbieterdaten.")
    before_start, before_end = original.get("start"), original.get("end")
    if not isinstance(before_start, dict) or not isinstance(before_end, dict):
        raise ValueError("Die ursprünglichen Termindaten sind unvollständig.")
    all_day = "date" in before_start
    field = "date" if all_day else "dateTime"
    if field not in before_start or field not in before_end or ("date" in before_end) != all_day:
        raise ValueError("Die ursprünglichen Zeiten sind unvollständig.")
    etag = original.get("etag") or response.headers.get("etag")
    if not isinstance(etag, str) or not _ETAG.fullmatch(etag) or response.headers.get("etag", etag) != etag:
        raise ValueError("Der Anbieter hat keine eindeutige Terminversion geliefert.")
    event = _appointment(
        Appointment(
            summary=original.get("summary"),
            dtstart=before_start[field],
            dtend=before_end[field],
            all_day=all_day,
            description=original.get("description", ""),
            location=original.get("location", ""),
        )
    )
    return event, etag


async def _observe(client, granted, event_id):
    try:
        response = await client.get(granted["token"], granted["remote_id"], event_id)
        if response.status_code in {404, 410}:
            raise HTTPException(409, "Der Termin ist beim Anbieter nicht mehr verfügbar.")
        response.raise_for_status()
        return _current_google(response, event_id)
    except (httpx.HTTPError, OSError) as error:
        raise HTTPException(502, "Der ursprüngliche Termin konnte nicht geprüft werden.") from error
    except (ValueError, KeyError, TypeError):
        raise HTTPException(
            422,
            "Bearbeiten und Löschen stehen für eigene Einzeltermine ohne Gäste, Anhänge oder Onlinebesprechung zur Verfügung.",
        ) from None


def _row(db, owner, preview_id):
    row = db.query(PendingExternalAction).filter_by(id=preview_id, owner=owner, domain=_DOMAIN).one_or_none()
    if row is None:
        raise HTTPException(404, "Terminvorschau nicht gefunden.")
    return row


def _data(row):
    try:
        data = json.loads(row.payload)
        original = data["snapshot"]
        digest = data["digest"]
        if not secrets.compare_digest(digest, _digest(original)) or original["action"] != row.action:
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(409, "Die gespeicherte Terminvorschau ist ungültig.") from None
    return data


def _view(row, data):
    visible = {key: data["snapshot"][key] for key in ("action", "calendar", "account", "provider", "current", "event")}
    return {"id": row.id, "digest": data["digest"], "status": row.status, **visible}


def _transition(db, row, to):
    return (
        db.query(PendingExternalAction)
        .filter_by(
            id=row.id,
            owner=row.owner,
            domain=_DOMAIN,
            status=row.status,
            updated_at=row.updated_at,
        )
        .update(
            {"status": to, "decided_at": datetime.now(timezone.utc).replace(tzinfo=None)}, synchronize_session=False
        )
    )


@router.get("/targets")
def targets(owner=Depends(_owner)):
    return {"targets": access.list_targets(owner)}


@router.get("/targets/{calendar_id}/authorize")
def authorize(calendar_id: str, request: Request, owner=Depends(_owner)):
    return access.authorize(owner, calendar_id, request)


@router.get("/oauth/{provider}/callback")
async def callback(
    provider: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    owner=Depends(_owner),
):
    return await access.callback(provider, owner=owner, request=request, code=code, state=state, error=error)


@router.delete("/targets/{calendar_id}")
def revoke(calendar_id: str, owner=Depends(_owner)):
    return access.revoke(owner, calendar_id)


@router.post("/targets/{calendar_id}/previews", status_code=201)
async def stage(calendar_id: str, body: PreviewRequest, owner=Depends(_owner)):
    if (body.uid is None) != (body.action == "create") or (body.event is None) != (body.action == "delete"):
        raise HTTPException(422, "Bitte die Angaben zum Termin vervollständigen.")
    try:
        event = _appointment(body.event) if body.event is not None else None
    except (ValueError, OverflowError) as error:
        raise HTTPException(422, str(error)) from None
    granted = await access.write_access(owner, calendar_id)
    if granted is None:
        raise HTTPException(403, "Für diesen Kalender ist keine Schreibfreigabe eingerichtet.")
    provider = granted["provider"]
    event_id = etag = current = None
    if body.action != "create":
        if provider != "google":
            raise HTTPException(
                422,
                "Ändern und Löschen stehen für Google-Kalender zur Verfügung. Bei Microsoft kannst du neue Termine anlegen.",
            )
        with SessionLocal() as db:
            row = db.query(CalendarEvent).filter_by(uid=body.uid, calendar_id=calendar_id).one_or_none()
            event_id = row.remote_id if row is not None else None
        if not event_id:
            raise HTTPException(404, "Der Termin wurde im freigegebenen Kalender nicht gefunden.")
        current, etag = await _observe(CalendarWriteClient(provider), granted, event_id)
    snapshot = {
        "action": body.action,
        "calendar_id": calendar_id,
        "remote_calendar": granted["remote_id"],
        "calendar": granted["name"],
        "account": granted["account_label"],
        "provider": provider,
        "account_id": granted["account_id"],
        "grant": granted["version"],
        "remote_event": event_id,
        "etag": etag,
        "current": current,
        "event": event,
    }
    data = {"snapshot": snapshot, "digest": _digest(snapshot)}
    with SessionLocal.begin() as db:
        if not access.assert_current(db, owner, calendar_id, granted["version"], token=granted["token"]):
            raise HTTPException(409, "Die Schreibfreigabe hat sich geändert.")
        row = PendingExternalAction(
            id=uuid4().hex, owner=owner, domain=_DOMAIN, action=body.action, status="pending", payload=_canonical(data)
        )
        db.add(row)
        return _view(row, data)


@router.get("/previews/{preview_id}")
def status(preview_id: str, owner=Depends(_owner)):
    with SessionLocal() as db:
        row = _row(db, owner, preview_id)
        return _view(row, _data(row))


@router.delete("/previews/{preview_id}")
def cancel(preview_id: str, owner=Depends(_owner)):
    with SessionLocal.begin() as db:
        row = _row(db, owner, preview_id)
        if row.status != "pending" or _transition(db, row, "cancelled") != 1:
            raise HTTPException(409, "Die Vorschau wird bereits verarbeitet oder ist abgeschlossen.")
    return {"status": "cancelled"}


def _outcome(response, action, event_id):
    if response.status_code in {404, 409, 410, 412}:
        return "conflict"
    if response.status_code in {400, 401, 403, 405, 413, 415, 422, 429}:
        return "failed"
    if action == "delete" and response.status_code == 204:
        return "accepted"
    if action != "delete" and response.status_code in {200, 201}:
        try:
            identity = response.json().get("id")
        except (ValueError, AttributeError):
            return "unknown"
        if isinstance(identity, str) and identity and (event_id is None or event_id == identity):
            return "accepted"
    return "unknown"


@router.post("/previews/{preview_id}/confirm")
async def confirm(preview_id: str, confirmation: Confirmation, owner=Depends(_owner)):
    with SessionLocal() as db:
        row = _row(db, owner, preview_id)
        data = _data(row)
        if not secrets.compare_digest(confirmation.digest, data["digest"]):
            raise HTTPException(409, "Die Bestätigung passt zu einer anderen Vorschau.")
        if row.status != "pending":
            return _view(row, data)
    snapshot = data["snapshot"]
    granted = await access.write_access(owner, snapshot["calendar_id"], version=snapshot["grant"])
    if granted is None or (granted["remote_id"], granted["account_id"], granted["provider"]) != (
        snapshot["remote_calendar"],
        snapshot["account_id"],
        snapshot["provider"],
    ):
        raise HTTPException(409, "Der freigegebene Kalender hat sich geändert.")
    client = CalendarWriteClient(granted["provider"])
    event_id, etag, action = snapshot["remote_event"], snapshot["etag"], snapshot["action"]
    if action != "create":
        if granted["provider"] != "google":
            raise HTTPException(422, "Diese Aktion ist für den Anbieter nicht verfügbar.")
        if await _observe(client, granted, event_id) != (snapshot["current"], etag):
            raise HTTPException(409, "Der Termin hat sich beim Anbieter geändert. Öffne eine neue Vorschau.")
    with SessionLocal.begin() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        row = _row(db, owner, preview_id)
        if row.status != "pending":
            return _view(row, _data(row))
        if not access.assert_current(db, owner, snapshot["calendar_id"], snapshot["grant"], token=granted["token"]):
            raise HTTPException(409, "Die Schreibfreigabe hat sich geändert.")
        if _transition(db, row, "executing") != 1:
            raise HTTPException(409, "Die Vorschau wird bereits verarbeitet.")
    outcome = "unknown"
    try:
        async with asyncio.timeout(25):
            args = (granted["token"], snapshot["remote_calendar"])
            if action == "create":
                response = await client.create(*args, preview_id, snapshot["event"])
            elif action == "update":
                response = await client.update(*args, event_id, etag, snapshot["event"])
            else:
                response = await client.delete(*args, event_id, etag)
            expected_id = preview_id if action == "create" and granted["provider"] == "google" else event_id
            outcome = _outcome(response, action, expected_id)
    except (httpx.HTTPError, OSError, ValueError, TimeoutError):
        pass
    finally:
        with SessionLocal.begin() as db:
            row = _row(db, owner, preview_id)
            if row.status == "executing":
                _transition(db, row, outcome)
    result = status(preview_id, owner)
    if outcome == "accepted":
        try:
            async with asyncio.timeout(15):
                refreshed = await sync_account(owner, snapshot["account_id"])
            result["refreshed"] = refreshed.get("ok") is True
        except (httpx.HTTPError, HTTPException, OSError, ValueError, TimeoutError):
            result["refreshed"] = False
    return result


def recover_interrupted():
    """Leave interrupted provider writes as unknown without replaying them."""
    with SessionLocal.begin() as db:
        db.query(PendingExternalAction).filter_by(domain=_DOMAIN, status="executing").update(
            {"status": "unknown"}, synchronize_session=False
        )
