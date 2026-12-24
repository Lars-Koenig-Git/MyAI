"""Which project a chat, document or to-do belongs to, and which kind of project it is.

``project_id`` on a document or to-do names the owner's project folder. It has
no foreign key: a project that is unknown on this device (deleted, or not yet
arrived from another device) simply means "Ohne Projekt", so nothing is lost.

A project is either a normal one or, with ``package_id`` set, a „Vorhaben“ in the area of that add-on (Umbaupaket
13). Both are the same technique (chats by ``Session.folder`` = name, files, board, sheet), and names stay unique per
person over both kinds. Only where projects are offered or listed do they part, and that is decided here:
``NORMAL`` for every list and choice of normal projects, ``area_names`` for chat folders, ``area_projects`` and the
writes below for the add-on's own area. The kind is set when the project is made and never changes.
"""

import logging

from sqlalchemy import update

from myai.base.database import Document, Note, Project, Session

MAX_NAME = 120
SYSTEM_NAMES = frozenset({'Assistant', 'Tasks'})
NORMAL = Project.package_id.is_(None)


class ProjectError(ValueError):
    """A refused project change, with the HTTP status that fits it."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def clean_name(value):
    """The name as it is stored: spaces folded, 1 to 120 characters, never one MyAI uses itself."""
    name = ' '.join(str(value or '').strip().split())
    if not name:
        raise ProjectError(400, 'Gib dem Projekt einen Namen.')
    if len(name) > MAX_NAME:
        raise ProjectError(400, f'Ein Name hat höchstens {MAX_NAME} Zeichen.')
    if name in SYSTEM_NAMES:
        raise ProjectError(400, 'Diesen Namen nutzt MyAI selbst. Wähle bitte einen anderen.')
    return name


def area_names(db, owner):
    """Name → area of the person's projects in an add-on's area: chats filed there are in no normal project."""
    return dict(
        db.query(Project.name, Project.package_id).filter(Project.owner == owner, Project.package_id.isnot(None))
    )


def chat_areas(db, owner, session_ids):
    """Session id → area for the person's chats filed in a Vorhaben (search hits, lists)."""
    names = area_names(db, owner)
    if not names or not session_ids:
        return {}
    rows = db.query(Session.id, Session.folder).filter(Session.owner == owner, Session.id.in_(set(session_ids)))
    return {session_id: names[folder] for session_id, folder in rows if folder in names}


def area_projects(db, owner, package_id):
    """The person's projects in the add-on's area, by name."""
    return (
        db.query(Project)
        .filter(Project.owner == owner, Project.package_id == package_id)
        .order_by(Project.name, Project.id)
        .all()
    )


def area_project(db, owner, package_id, project_id):
    """One of the person's projects in exactly this add-on's area; anything else is unknown to the add-on."""
    if not isinstance(project_id, str) or not project_id or len(project_id) > 256:
        raise ProjectError(404, 'Dieses Vorhaben gibt es nicht.')
    project = db.query(Project).filter_by(id=project_id, owner=owner).one_or_none()
    if project is None or project.package_id != package_id:
        raise ProjectError(404, 'Dieses Vorhaben gibt es nicht.')
    return project


def project_for(db, owner, project_id, package_id):
    """Whether this person owns the Vorhaben in this add-on's area."""
    found = db.query(Project.package_id).filter(Project.id == project_id, Project.owner == owner).first()
    return package_id is not None and found is not None and found[0] == package_id


def _taken(db, owner, name, own=None):
    project = db.query(Project.id).filter(Project.owner == owner, Project.name == name)
    if own is not None:
        project = project.filter(Project.id != own)
    return project.first() is not None or db.query(Session.id).filter_by(owner=owner, folder=name).first() is not None


def find_or_add(db, owner, name):
    """„Neues Projekt“ or a chat folder from before projects became one: a normal project of that name.

    A Vorhaben of that name is no normal project and is never handed out here.
    """
    name = clean_name(name)
    project = db.query(Project).filter(Project.owner == owner, Project.name == name).first()
    if project is not None and project.package_id is not None:
        raise ProjectError(409, 'Diesen Namen gibt es schon. Wähle bitte einen anderen.')
    if project is None:
        import uuid

        project = Project(id=str(uuid.uuid4()), owner=owner, name=name)
        db.add(project)
    return project


def add_project(db, owner, name, *, package_id=None, project_id=None):
    """A new, empty project (``package_id``: a Vorhaben). Its name must be free among all of the person's projects and
    chats: unlike ``find_or_add`` it never takes over a chat folder of that name."""
    import uuid

    name = clean_name(name)
    if _taken(db, owner, name):
        raise ProjectError(409, 'Diesen Namen gibt es schon. Wähle bitte einen anderen.')
    project = Project(id=project_id or str(uuid.uuid4()), owner=owner, name=name, package_id=package_id)
    db.add(project)
    db.flush()
    return project


def add_area_project(db, owner, package_id, name, *, project_id=None):
    """A new, empty Vorhaben in the add-on's area."""
    return add_project(db, owner, name, package_id=package_id, project_id=project_id)


def name_taken(db, owner, name):
    """Whether a project or a chat folder of this person already has the name."""
    return _taken(db, owner, name)


def rename(db, owner, old_name, new_name):
    """Rename a project of either kind and every chat filed in it together; returns how many chats moved."""
    old_name, new_name = clean_name(old_name), clean_name(new_name)
    if old_name == new_name:
        return 0
    if _taken(db, owner, new_name):
        raise ProjectError(409, 'Ein Projekt mit diesem Namen gibt es schon.')
    project = db.query(Project).filter(Project.owner == owner, Project.name == old_name).first()
    if project is not None:
        project.name = new_name
    moved = (
        db.query(Session)
        .filter(Session.folder == old_name, Session.owner == owner)
        .update({Session.folder: new_name}, synchronize_session=False)
    )
    if project is None and not moved:
        raise ProjectError(404, 'Dieses Projekt gibt es nicht mehr.')
    return int(moved or 0)


def remove(db, owner, name):
    """Delete a project of either kind; its chats, documents and to-dos stay and go to "Ohne Projekt".

    What MyAI remembered for it (sources, filed appointments, literature, add-on values, how its tables are
    read) goes with it. Returns the
    project's id (None for a bare chat folder) and the references of its uploaded files, which the caller tidies
    away after the commit (``project_sources.release_file``).
    """
    from myai import literature_collection, project_overview, project_sources
    from myai.app.packages import data as package_data
    from myai.base.database import ProjectSource
    from myai.tables import store as table_store

    name = clean_name(name)
    project = db.query(Project).filter_by(owner=owner, name=name).one_or_none()
    files = []
    if project is not None:
        project_overview.forget_project(db, owner, project)
        literature_collection.forget_project(db, owner, project.id)
        package_data.forget_project(db, owner, project.id)
        table_store.forget_kept(db, project_id=project.id)  # its table files and how they are read (14a)
    # Chats leave the project as they are (their change time stays).
    db.query(Session).filter(Session.owner == owner, Session.folder == name).update(
        {Session.folder: None, Session.updated_at: Session.updated_at, Session.last_accessed: Session.last_accessed},
        synchronize_session=False,
    )
    if project is None:
        return None, files
    release_project(db, owner, project.id)
    files = [row.reference for row in project_sources.sources_for(db, project.id).filter_by(kind='file')]
    project_sources.release_versions(db, project.id)
    db.query(ProjectSource).filter_by(project_id=project.id).delete()
    db.delete(project)
    return project.id, files


def chat_project(db, owner, session_id):
    """The project of the owner's chat, or None. New items written there are filed with it."""
    if not owner or not isinstance(session_id, str) or not session_id:
        return None
    folder = db.query(Session.folder).filter(Session.id == session_id, Session.owner == owner).scalar()
    name = (folder or '').strip()
    if not name:
        return None
    return db.query(Project.id).filter(Project.owner == owner, Project.name == name).scalar()


def owned_project(db, owner, project_id):
    """``project_id`` if it is one of the owner's projects; None stays None; anything else raises ValueError."""
    if project_id is None:
        return None
    if not isinstance(project_id, str) or not project_id or len(project_id) > 256:
        raise ValueError('Dieses Projekt gibt es nicht.')
    if db.query(Project.id).filter(Project.id == project_id, Project.owner == owner).first() is None:
        raise ValueError('Dieses Projekt gibt es nicht.')
    return project_id


def project_allowed(db, owner, project_id):
    """Device sync: an incoming project must not be another owner's project here."""
    if project_id is None:
        return True
    stored = db.query(Project.owner).filter(Project.id == project_id).scalar()
    return stored is None or stored == owner


def file_item(db, owner, model, item_id, project_id):
    """File one owned document or to-do in a project (None: "Ohne Projekt").

    Filing is not an edit: the change time stays, so "Zuletzt" keeps showing
    what was last written. Returns False if the item is not the owner's.
    """
    if model not in (Document, Note):
        raise ValueError('unsupported item')
    project_id = owned_project(db, owner, project_id)
    result = db.execute(
        update(model)
        .where(model.id == item_id, model.owner == owner)
        .values(project_id=project_id, updated_at=model.updated_at)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def release_project(db, owner, project_id):
    """A deleted project's documents and to-dos go to "Ohne Projekt", unchanged otherwise."""
    if not project_id:
        return
    for model in (Document, Note):
        db.execute(
            update(model)
            .where(model.owner == owner, model.project_id == project_id)
            .values(project_id=None, updated_at=model.updated_at)
            .execution_options(synchronize_session=False)
        )


def after_remove(owner, project_id, files, upload_handler):
    """After ``remove`` is committed: files uploaded only for the project are tidied away, its excerpt switch goes."""
    from myai import project_overview, project_sources

    for reference in files:
        project_sources.release_file(upload_handler, owner, reference)
    try:
        from myai.tables import store as tables

        tables.tidy()  # the project's prepared tables went with it (ondelete CASCADE); their files go now
    except Exception:
        logging.getLogger(__name__).warning('Prepared tables of a deleted project stay for now.', exc_info=True)
    if project_id:
        # The project's excerpt switch goes with it; what no switch covers any more is deleted.
        project_overview.set_excerpts(owner, project_id, False)
