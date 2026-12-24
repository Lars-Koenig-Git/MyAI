"""Signed-in browsers only: the device administrator changes software, every person uses it."""

from time import monotonic
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from myai.assistant_base import _owner
from myai.base.middleware import INTERNAL_TOOL_HEADER
from .extensions import ExtensionError
from .format import PackageError

admin = APIRouter(prefix='/api/myai/packages')
usage = APIRouter(prefix='/api/myai/extensions')


def _browser(request: Request, response: Response, owner: str = Depends(_owner)):
    response.headers['Cache-Control'] = 'no-store'
    manager = request.app.state.auth_manager
    if (
        INTERNAL_TOOL_HEADER in request.headers
        or manager.get_username_for_token(request.cookies.get('odysseus_session')) != owner
    ):
        raise HTTPException(403, 'Das geht nur angemeldet im Browser.')
    return owner


def _store(request: Request, owner: str = Depends(_browser)):
    if not request.app.state.auth_manager.is_admin(owner):
        raise HTTPException(403, 'Nur die Geräteverwaltung darf Erweiterungen ändern.')
    return request.app.state.packages


@admin.get('')
def packages(store=Depends(_store)):
    return {'items': store.listings()}


@admin.post('/list')
def refresh(store=Depends(_store)):
    """Opening „Erweiterungen“ fetches the list; without it the person sees the last one and a sentence."""
    error = store.refresh()
    return {'items': store.listings(), 'error': error}


@admin.post('/{package_id}/{action}')
def change(package_id: str, action: str, store=Depends(_store)):
    try:
        return {'message': store.change(package_id, action)}
    except PackageError as exc:
        raise HTTPException(400, str(exc)) from None
    except (OSError, ValueError, httpx.HTTPError):
        raise HTTPException(
            503, 'Die Erweiterung konnte nicht geändert werden. Bitte versuche es später erneut.'
        ) from None


class Permission(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int
    granted: bool


class Run(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int
    input: dict[str, Any]


class AreaProject(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int
    name: str


class Undo(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    token: str


def _answer(call, *args):
    try:
        return call(*args)
    except ExtensionError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _missing(exc):
    """The header that names a missing access (``suche``): the page offers its place in the catalog „Datenquellen“."""
    missing = getattr(exc, 'missing', None)
    return {'X-Myai-Missing': missing} if missing else None


# 14a A3: how long a command waits, without a thread, for a table job it needs before it answers 409 with the job.
COMMAND_WAIT_SECONDS = 1.0


@usage.get('')
def extensions(request: Request, owner: str = Depends(_browser)):
    return {'items': _answer(request.app.state.packages.extensions.listings, owner)}


@usage.get('/data')
def stored(request: Request, owner: str = Depends(_browser)):
    """How many values the person has stored for every offered package, installed or not."""
    return {'items': _answer(request.app.state.packages.extensions.entries, owner)}


@usage.delete('/{package_id}/data')
def erase(package_id: str, request: Request, owner: str = Depends(_browser)):
    return _answer(request.app.state.packages.extensions.erase, owner, package_id)


@usage.post('/{package_id}/data/restore')
def restore(package_id: str, body: Undo, request: Request, owner: str = Depends(_browser)):
    return _answer(request.app.state.packages.extensions.restore, owner, package_id, body.token)


@usage.post('/{package_id}/grant')
def grant(package_id: str, body: Permission, request: Request, owner: str = Depends(_browser)):
    use = request.app.state.packages.extensions

    def authenticated():
        return request.app.state.auth_manager.get_username_for_token(request.cookies.get('odysseus_session')) == owner

    return {'granted': _answer(use.grant, owner, package_id, body.version, body.granted, authenticated)}


@usage.post('/{package_id}/projects/{project_id}/commands/{command}')
async def command(
    package_id: str, project_id: str, command: str, body: Run, request: Request, owner: str = Depends(_browser)
):
    """One command of the add-on. A command that reads a table whose prepared file or reading is being made waits
    for that job a moment without holding a thread and runs again; after ``COMMAND_WAIT_SECONDS`` it answers 409
    with the job (``preparing``), which the page follows with progress and „Abbrechen“."""
    from myai.tables import jobs

    use = request.app.state.packages.extensions
    args = (owner, package_id, project_id, body.version, command, body.input)
    deadline = monotonic() + COMMAND_WAIT_SECONDS
    while True:
        try:
            return await run_in_threadpool(use.command, *args)
        except ExtensionError as exc:
            if exc.preparing is None:
                raise HTTPException(exc.status, str(exc)) from None
            job = jobs.find(owner, project_id, exc.preparing['job'])
            if job is None or not await job.finished(deadline - monotonic()):
                return JSONResponse({'detail': str(exc), 'preparing': exc.preparing}, 409)
            if job.state != 'done':
                raise HTTPException(job.status or 409, job.message) from None


class Step(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int
    input: dict[str, Any] = Field(default_factory=dict)


@usage.get('/runs')
async def scheduled(request: Request, owner: str = Depends(_browser)):
    """„Automationen“: the Vorhaben of the person with a scheduled run (never a tool: ``_browser``)."""
    from myai import package_runs

    return {'items': await run_in_threadpool(_answer, package_runs.kind.lines, owner)}


async def _step(package_id, project_id, run, step, body, request, owner):
    """One step of a package's run (``myai.package_runs``). Only the signed-in person in the browser (``_browser``),
    never a tool and never the chat."""
    from myai import package_job, package_runs, upkeep

    if step == package_runs.TICK:
        raise HTTPException(404, 'Diese Erweiterung kann das nicht.')  # only the schedule calls it
    try:
        return await package_runs.call(
            request.app.state.packages, owner, package_id, project_id, run, step, body.input,
            version=body.version, disconnected=request.is_disconnected,
        )  # fmt: skip
    except upkeep.TooSoon:
        raise HTTPException(429, 'Bitte warte einen Moment, bevor du das noch einmal startest.') from None
    except upkeep.Stopped:
        raise HTTPException(409, 'Das wurde angehalten.') from None
    except (package_job.Failed, ExtensionError) as exc:
        raise HTTPException(exc.status, str(exc), headers=_missing(exc)) from None


@usage.post('/{package_id}/projects/{project_id}/runs/{run}/{step}')
async def project_step(
    package_id: str, project_id: str, run: str, step: str, body: Step, request: Request, owner: str = Depends(_browser)
):
    return await _step(package_id, project_id, run, step, body, request, owner)


@usage.post('/{package_id}/runs/{run}/{step}')
async def package_step(
    package_id: str, run: str, step: str, body: Step, request: Request, owner: str = Depends(_browser)
):
    return await _step(package_id, None, run, step, body, request, owner)


@usage.get('/{package_id}/area/projects')
def area_projects(package_id: str, request: Request, owner: str = Depends(_browser)):
    """The person's Vorhaben in the package's own area; normal projects and other areas stay unseen."""
    return {'projects': _answer(request.app.state.packages.extensions.area_projects, owner, package_id)}


@usage.post('/{package_id}/area/projects')
def add_project(package_id: str, body: AreaProject, request: Request, owner: str = Depends(_browser)):
    use = request.app.state.packages.extensions
    return _answer(use.add_project, owner, package_id, body.version, body.name)


@usage.put('/{package_id}/area/projects/{project_id}')
def rename_project(package_id: str, project_id: str, body: AreaProject, request: Request, owner=Depends(_browser)):
    use = request.app.state.packages.extensions
    return _answer(use.rename_project, owner, package_id, body.version, project_id, body.name)


@usage.delete('/{package_id}/area/projects/{project_id}')
def remove_project(package_id: str, project_id: str, version: int, request: Request, owner=Depends(_browser)):
    """Deletes the way a project is deleted; the page offers „Rückgängig“ before it asks (myaiExtensions.js)."""
    use = request.app.state.packages.extensions
    uploads = getattr(request.app.state, 'upload_handler', None)
    return _answer(use.remove_project, owner, package_id, version, project_id, uploads)


@usage.get('/{package_id}/web/{version}/{path:path}')
def web(package_id: str, version: str, path: str, request: Request, owner: str = Depends(_browser)):
    """A file of the add-on's own page part, from the verified bytes of exactly this installed version."""
    if not version.isascii() or not version.isdecimal() or len(version) > 16:
        raise HTTPException(404, 'Diese Datei gibt es nicht.')
    use = request.app.state.packages.extensions
    content, kind = _answer(use.web_file, owner, package_id, int(version), path)
    return Response(
        content,
        media_type=kind,
        headers={
            'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
            # Opened directly, nothing of it runs as a page of MyAI; as a script, style or picture it works as usual.
            'Content-Disposition': 'attachment',
            'Cross-Origin-Resource-Policy': 'same-origin',
        },
    )


router = APIRouter()
router.include_router(admin)
router.include_router(usage)
