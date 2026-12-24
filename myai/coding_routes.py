"""Routes of the project folders MyAI may program in (``myai.coding_workspace``): register a folder, list and read its
files, look at a change, write it, take it back, run a checking command.

Who may: a signed-in person who may run commands on this device (``can_use_bash``, admins always), because a chosen
folder is read and written with MyAI's own rights. Every folder and every change belongs to exactly one person;
another person's is „not there“. Removing a folder here only forgets it, its files stay as they are.

Commands only look: tests (pytest, node --test) would run the project's own code and there is no card yet on which the
person could allow that, so ``allow_project_code`` is never set over HTTP.

What is shown goes through ``without_secrets``. Such a view must not be written back: a change that would put a hidden
value's replacement into the file is refused.
"""

from datetime import timedelta
import secrets
import threading

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, StrictBool, StrictFloat, StrictInt, StrictStr
from sqlalchemy import Boolean, Column, DateTime, String, Text, UniqueConstraint, delete, func, select

from myai import coding_workspace as cw
from myai.app.guard import folder_reads, folder_writes
import myai.base.database as _database
from myai.base.database import Base, EncryptedText, utcnow_naive
from myai.engine.kept_steps import GONE, without_secrets

MAX_WORKSPACES = 20
MAX_LABEL = 80
MAX_UNDO = 50
UNDO_TIME = timedelta(hours=24)
_adding = threading.Lock()  # so two requests at once cannot both pass the limit


class CodingWorkspace(Base):
    """A project folder one person chose."""

    __tablename__ = 'coding_workspaces'
    __table_args__ = (UniqueConstraint('owner', 'path'),)
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    label = Column(String(MAX_LABEL), nullable=False)
    path = Column(Text, nullable=False)  # the real path, as it was when chosen
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class CodingUndoRecord(Base):
    """One change MyAI wrote, kept for a day so exactly it can be taken back."""

    __tablename__ = 'coding_undo_records'
    id = Column(String(32), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    workspace_id = Column(String(32), nullable=False, index=True)
    path = Column(Text, nullable=False)
    existed = Column(Boolean, nullable=False)
    # The file's earlier text, encrypted at rest; stored behind „=“ so a text that itself looks encrypted stays itself.
    before_content = Column(EncryptedText, nullable=True)
    before_sha256 = Column(String(64), nullable=True)
    after_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


def init_store(db):
    CodingWorkspace.__table__.create(db.connection(), checkfirst=True)
    CodingUndoRecord.__table__.create(db.connection(), checkfirst=True)


def forget_owner(db, owner) -> int:
    """A deleted account: its folders and changes go with it (never a file on disk); returns how many rows."""
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('Person fehlt.')
    return sum(
        db.execute(delete(model).where(model.owner == owner)).rowcount for model in (CodingUndoRecord, CodingWorkspace)
    )


def _db():
    return _database.SessionLocal()


def _refusal(message, status):
    return JSONResponse({'detail': message}, status_code=status)


class _GermanRefusals(APIRoute):
    """Every refusal of these routes is one German sentence in ``detail``."""

    def get_route_handler(self):
        handle = super().get_route_handler()

        async def guarded(request: Request):
            try:
                return await handle(request)
            except cw.ProjectCodeNotAllowed:
                return _refusal(
                    'Tests starten Code aus dem Projekt. Das lässt sich hier noch nicht erlauben, '
                    'deshalb startet MyAI sie nicht.',
                    403,
                )
            except cw.CodingWorkspaceError as error:
                return _refusal(str(error), 422 if error.status in (413, 415) else error.status)
            except (RequestValidationError, UnicodeError):
                return _refusal('Diese Angaben sind unvollständig oder falsch.', 422)
            except PermissionError:
                return _refusal('MyAI darf das auf diesem Gerät gerade nicht.', 403)
            except OSError:
                return _refusal('MyAI konnte die Datei oder den Ordner nicht benutzen.', 409)

        return guarded


router = APIRouter(prefix='/api/myai/coding', route_class=_GermanRefusals)


def _may_run_commands(manager, owner) -> bool:
    """Only a known account whose right is exactly True: anything missing, unreadable or of another type says no."""
    try:
        account = manager.users.get(owner)
        # get_privileges takes any true-looking „is_admin“ for an admin, also the text "false".
        if not isinstance(account, dict) or not isinstance(account.get('is_admin', False), bool):
            return False
        return manager.get_privileges(owner).get('can_use_bash') is True
    except Exception:
        return False


def _owner(request: Request):
    from myai.assistant import _owner as owner_of

    owner = owner_of(request)
    if not _may_run_commands(getattr(request.app.state, 'auth_manager', None), owner):
        raise HTTPException(403, 'Projektordner darf nur nutzen, wer auf diesem Gerät Befehle ausführen darf.')
    return owner


class _Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class WorkspaceInput(_Input):
    label: StrictStr
    path: StrictStr


class ReadInput(_Input):
    rel_path: StrictStr


class ProposeInput(_Input):
    rel_path: StrictStr
    new_content: StrictStr


class ApplyInput(_Input):
    rel_path: StrictStr
    expected_before_sha256: StrictStr | None = None
    expected_new_content: StrictStr
    existed: StrictBool


class UndoInput(_Input):
    undo_id: StrictStr


class CommandInput(_Input):
    argv: list[StrictStr]
    timeout_seconds: StrictInt | StrictFloat = 30


def _shown_workspace(row):
    return {'id': row.id, 'label': row.label, 'path': row.path}


def _workspace(db, owner, ws_id):
    row = db.get(CodingWorkspace, ws_id)
    if row is None or row.owner != owner:
        raise cw.CodingWorkspaceError('Diesen Projektordner gibt es nicht.', 404)
    return row


def _root(owner, ws_id):
    """The folder of one of the person's workspaces, checked again: it must still be the very folder they chose."""
    with _db() as db:
        chosen = _workspace(db, owner, ws_id).path
    real = cw.workspace_root(chosen)
    if str(real) != chosen:
        raise cw.CodingWorkspaceError(
            'Dieser Ordner führt jetzt woanders hin. Bitte entferne ihn und füge ihn neu hinzu.', 409
        )
    return real


def _refuse_hidden_written_back(root, rel_path, new_content):
    """A read hides secrets. Writing that view back would replace the real value, so such a change is refused."""
    try:
        current = cw.read_scoped(root, rel_path, max_bytes=cw.MAX_EDIT_BYTES)
    except cw.CodingWorkspaceError as error:
        if error.status == 404:
            return
        raise
    lines, new_lines = set(current.splitlines()), set(new_content.splitlines())
    hidden = {without_secrets(line) for line in lines if without_secrets(line) != line}
    if new_content.count(GONE) > current.count(GONE) or (hidden & new_lines) - lines:
        raise cw.CodingWorkspaceError(
            'Der neue Inhalt würde verdeckte Passwörter oder Schlüssel durch Platzhalter ersetzen. '
            'Solche Stellen ändert MyAI hier nicht.',
            422,
        )


@router.get('/workspaces')
def list_workspaces(owner=Depends(_owner)):
    with _db() as db:
        rows = db.scalars(
            select(CodingWorkspace)
            .where(CodingWorkspace.owner == owner)
            .order_by(CodingWorkspace.created_at, CodingWorkspace.id)
        )
        return {'workspaces': [_shown_workspace(row) for row in rows]}


@router.post('/workspaces')
def add_workspace(body: WorkspaceInput, owner=Depends(_owner)):
    label = body.label.strip()
    if not 0 < len(label) <= MAX_LABEL:
        raise cw.CodingWorkspaceError(f'Bitte gib dem Ordner einen Namen mit höchstens {MAX_LABEL} Zeichen.', 422)
    path = body.path.strip()
    # Looking at a network share could already reach out over the network.
    if len(path) > 4096 or path.startswith(('\\\\', '//')):
        raise cw.CodingWorkspaceError('Bitte wähle einen Ordner auf diesem Gerät.')
    real = str(cw.workspace_root(path))
    with _adding, _db() as db, db.begin():
        mine = CodingWorkspace.owner == owner
        if db.scalar(select(CodingWorkspace.id).where(mine, CodingWorkspace.path == real)):
            raise cw.CodingWorkspaceError('Diesen Ordner hast du schon hinzugefügt.', 409)
        if db.scalar(select(func.count()).select_from(CodingWorkspace).where(mine)) >= MAX_WORKSPACES:
            raise cw.CodingWorkspaceError(
                f'Mehr als {MAX_WORKSPACES} Projektordner gehen nicht. Bitte entferne zuerst einen.', 409
            )
        row = CodingWorkspace(id=secrets.token_hex(16), owner=owner, label=label, path=real)
        db.add(row)
        return _shown_workspace(row)


@router.delete('/workspaces/{ws_id}')
def remove_workspace(ws_id: str, owner=Depends(_owner)):
    with _db() as db, db.begin():
        row = _workspace(db, owner, ws_id)
        db.execute(
            delete(CodingUndoRecord).where(CodingUndoRecord.owner == owner, CodingUndoRecord.workspace_id == ws_id)
        )
        db.delete(row)
    return {'removed': True}


@router.get('/workspaces/{ws_id}/files')
def files_route(ws_id: str, owner=Depends(_owner), max_entries: int = Query(200)):
    root = _root(owner, ws_id)
    with folder_reads(root):
        return cw.list_files(root, max_entries=max_entries)


@router.post('/workspaces/{ws_id}/read')
def read_route(ws_id: str, body: ReadInput, owner=Depends(_owner)):
    root = _root(owner, ws_id)
    with folder_reads(root):
        content = cw.read_scoped(root, body.rel_path)
    shown = without_secrets(content)
    return {'path': body.rel_path, 'content': shown, 'redacted': shown != content}


@router.post('/workspaces/{ws_id}/propose')
def propose_route(ws_id: str, body: ProposeInput, owner=Depends(_owner)):
    root = _root(owner, ws_id)
    with folder_reads(root):
        proposal = cw.propose_edit(root, body.rel_path, body.new_content)
        _refuse_hidden_written_back(root, body.rel_path, body.new_content)
    shown = without_secrets(proposal['diff'])
    return {**proposal, 'diff': shown, 'redacted': shown != proposal['diff']}


def _keep_change(owner, ws_id, record):
    """Saves what undo needs; older than a day goes, and only the newest changes of a folder stay."""
    now = utcnow_naive()
    row = CodingUndoRecord(
        id=secrets.token_hex(16),
        owner=owner,
        workspace_id=ws_id,
        path=record.path,
        existed=record.existed,
        before_content=None if record.before_content is None else '=' + record.before_content,
        before_sha256=record.before_sha256,
        after_sha256=record.after_sha256,
        created_at=now,
    )
    with _db() as db, db.begin():
        _workspace(db, owner, ws_id)  # removed in the meantime: nothing to keep
        db.execute(delete(CodingUndoRecord).where(CodingUndoRecord.created_at < now - UNDO_TIME))
        db.add(row)
        db.flush()
        older = db.scalars(
            select(CodingUndoRecord.id)
            .where(CodingUndoRecord.owner == owner, CodingUndoRecord.workspace_id == ws_id)
            .order_by(CodingUndoRecord.created_at.desc(), CodingUndoRecord.id)
            .offset(MAX_UNDO)
        ).all()
        if older:
            db.execute(delete(CodingUndoRecord).where(CodingUndoRecord.id.in_(older)))
        return row.id, now + UNDO_TIME


@router.post('/workspaces/{ws_id}/apply')
def apply_route(ws_id: str, body: ApplyInput, owner=Depends(_owner)):
    root = _root(owner, ws_id)
    content = body.expected_new_content
    proposal = {
        'path': body.rel_path,
        'existed': body.existed,
        'before_sha256': body.expected_before_sha256,
        'after_sha256': cw._sha256(content),
    }
    with folder_writes(root):
        if body.existed:
            _refuse_hidden_written_back(root, body.rel_path, content)
        record = cw.apply_edit(root, proposal, content)
        try:
            undo_id, until = _keep_change(owner, ws_id, record)
        except Exception:
            cw.undo_edit(root, record)  # never leave a change behind that cannot be taken back
            raise
    return {
        'undo_id': undo_id,
        'path': record.path,
        'existed': record.existed,
        'after_sha256': record.after_sha256,
        'undo_until': until.isoformat() + 'Z',
    }


@router.post('/workspaces/{ws_id}/undo')
def undo_route(ws_id: str, body: UndoInput, owner=Depends(_owner)):
    root = _root(owner, ws_id)
    with _db() as db:
        row = db.get(CodingUndoRecord, body.undo_id)
        if (
            row is None
            or row.owner != owner
            or row.workspace_id != ws_id
            or row.created_at < utcnow_naive() - UNDO_TIME
        ):
            raise cw.CodingWorkspaceError('Diese Änderung lässt sich nicht mehr zurücknehmen.', 404)
        record = cw.EditRecord(
            path=row.path,
            existed=row.existed,
            before_content=None if row.before_content is None else row.before_content[1:],
            before_sha256=row.before_sha256,
            after_sha256=row.after_sha256,
        )
    with folder_writes(root):
        result = cw.undo_edit(root, record)
    with _db() as db, db.begin():
        db.execute(delete(CodingUndoRecord).where(CodingUndoRecord.id == body.undo_id))
    return result


@router.post('/workspaces/{ws_id}/command')
def command_route(ws_id: str, body: CommandInput, owner=Depends(_owner)):
    root = _root(owner, ws_id)
    # Never allow_project_code here: nothing yet asks the person whether this project's code may run.
    # Before Git, MyAI looks through the project's „.git“ folder itself, so the folder is open for reading.
    with folder_reads(root):
        result = cw.run_command_scoped(root, body.argv, timeout_seconds=body.timeout_seconds, allow_project_code=False)
    return {**result, 'argv': [without_secrets(arg) for arg in result['argv']]}
