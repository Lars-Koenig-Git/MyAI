"""Tabellen als Grundfunktion: die Wege der Seite für Tabellendateien und Tabellenbefehle in jedem Projekt der Person.

Nur angemeldete Browser (nie ein Werkzeug, ``_browser``). Der Inhalt steht in ``myai.tables.lauf`` (Befehle) und
``myai.tables.ablauf`` (Dateien, Öffnen, Herunterladen); hier wird nur angenommen, gewartet und geantwortet.
"""

from time import monotonic
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from myai.app.packages.routes import _browser
from myai.tables import ablauf, jobs, lauf
from myai.tables.befehle import deutung
from myai.tables.prepare import TableError
from myai.tables.use import UseError

router = APIRouter(prefix='/api/myai/tables/projects/{project_id}')

# Wie lange ein Befehl ohne Thread auf einen Vorgang wartet, den er braucht, bevor er mit 409 und dem Vorgang antwortet.
COMMAND_WAIT_SECONDS = 1.0
# Eine Tabellendatei kommt als Strom von Bytes (kein Formular), ein Mebibyte nach dem anderen weitergereicht.
TABLE_FILE_PIECE = 1024 * 1024


class Run(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    input: dict[str, Any]


class Open(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    upload: str
    sheet: int | None = None


def _answer(call, *args):
    try:
        return call(*args)
    except UseError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get('/commands')
def commands(project_id: str, owner: str = Depends(_browser)):
    """Welche Tabellenbefehle es gibt (für die Seite: Name und Beschreibung)."""
    _answer(lauf.pruefen, owner, project_id)
    with deutung.in_bereich(lauf.bereich(owner, project_id)):
        items = [{'id': c.id, 'name': c.name, 'description': c.description} for c in lauf.befehle().values()]
    return {'items': items}


@router.post('/commands/{command}')
async def command(project_id: str, command: str, body: Run, request: Request, owner: str = Depends(_browser)):
    """Ein Tabellenbefehl. Braucht er eine Tabelle, deren Datei oder Lesart gerade gemacht wird, wartet er kurz auf
    den Vorgang, ohne einen Thread zu halten, und läuft dann noch einmal; nach ``COMMAND_WAIT_SECONDS`` antwortet er
    mit 409 und dem Vorgang (``preparing``), dem die Seite mit Fortschritt und „Abbrechen“ folgt."""
    extensions = request.app.state.packages.extensions
    await run_in_threadpool(extensions.prepare)
    # Wie im Chat: die Kacheln der Erweiterungen der Person, damit Platz und Grenze der Pinnwand stimmen.
    listings = await run_in_threadpool(extensions.listings, owner)
    args = (owner, project_id, command, body.input)
    deadline = monotonic() + COMMAND_WAIT_SECONDS
    while True:
        try:
            return await run_in_threadpool(lambda: lauf.run(*args, listings=listings))
        except UseError as exc:
            if exc.preparing is None:
                raise HTTPException(exc.status, str(exc)) from None
            job = jobs.find(owner, project_id, exc.preparing['job'])
            if job is None or not await job.finished(deadline - monotonic()):
                return JSONResponse({'detail': str(exc), 'preparing': exc.preparing}, 409)
            if job.state != 'done':
                raise HTTPException(job.status or 409, job.message) from None


@router.post('/tables')
async def open_table(project_id: str, body: Open, request: Request, owner: str = Depends(_browser)):
    """Eine hochgeladene Datei des Projekts als Tabelle; derselbe Vorgang wie ``tables/imports``, hier abgewartet."""
    uploads = getattr(request.app.state, 'upload_handler', None)
    job = await run_in_threadpool(_answer, ablauf.start_import, owner, project_id, body.upload, body.sheet, uploads)
    await job.finished()
    if job.state != 'done':
        raise HTTPException(job.status or 409, job.message)
    return job.result


@router.post('/table-files')
async def accept_table_file(
    project_id: str, name: str, request: Request, revision: str | None = None, owner: str = Depends(_browser)
):
    """Eine CSV- oder Excel-Datei für den Tabellenordner des Projekts, als Körper der Anfrage (Name in ``name``).
    Vor dem ersten Byte abgelehnt, wo die Größe bekannt ist; bis 4 MB liegt sie bei den Anhängen, eine größere in
    Teilen auf diesem PC (``myai.tables.files``). Mit ``revision`` („Datei zuordnen“) bleibt nur genau diese Datei."""
    declared = request.headers.get('content-length')
    declared = int(declared) if declared and declared.isdigit() else None
    receiving, clean = await run_in_threadpool(_answer, ablauf.receive_table_file, owner, project_id, name, declared)
    try:
        piece = bytearray()
        try:
            async for chunk in request.stream():
                piece += chunk
                if len(piece) >= TABLE_FILE_PIECE:
                    await run_in_threadpool(receiving.add, bytes(piece))
                    piece.clear()
            if piece:
                await run_in_threadpool(receiving.add, bytes(piece))
        except TableError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        uploads = getattr(request.app.state, 'upload_handler', None)
        client = request.client.host if request.client else 'local'
        args = (owner, project_id, clean, receiving, uploads, client, revision)
        return await run_in_threadpool(_answer, ablauf.accept_table_file, *args)
    finally:
        await run_in_threadpool(receiving.close)


@router.post('/tables/imports')
def start_import(project_id: str, body: Open, request: Request, owner: str = Depends(_browser)):
    """Eine Datei des Projekts in einem Vorgang als Tabelle öffnen: die Antwort kommt sofort, die Seite folgt dem Vorgang."""
    uploads = getattr(request.app.state, 'upload_handler', None)
    return ablauf.job_status(_answer(ablauf.start_import, owner, project_id, body.upload, body.sheet, uploads))


@router.get('/tables/imports/{job}')
def import_status(project_id: str, job: str, owner: str = Depends(_browser)):
    """Wie weit ein Tabellenvorgang ist und wie er ausging; die Seite fragt alle halbe Sekunde."""
    return _answer(ablauf.import_status, owner, project_id, job)


@router.get('/tables/imports/{job}/file')
def export_file(project_id: str, job: str, owner: str = Depends(_browser)):
    """Die fertige Datei eines Herunterladens, Teil für Teil gelesen."""
    name, kind, size, parts = _answer(ablauf.export_file, owner, project_id, job)
    return StreamingResponse(parts, media_type=kind, headers={
        'Content-Disposition': f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        'Content-Length': str(size),
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
    })  # fmt: skip


@router.delete('/tables/imports/{job}')
def cancel_import(project_id: str, job: str, owner: str = Depends(_browser)):
    """„Abbrechen“ eines Tabellenvorgangs: nichts davon bleibt."""
    return _answer(ablauf.cancel_import, owner, project_id, job)
