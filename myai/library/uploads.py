"""Chat attachments and project files in the Ablage (the store ``upload`` of ``myai.library.store``).

``uploads.json`` keeps its rows and paths as they are: the path there is the file's place in MyAI's own
store (``uploads/…/<id>``), the Eingang and „Nur in MyAI“. Whether the bytes lie in the MyAI-Ordner instead
says ``library_files``. The upload handler asks ``locate`` before it reads a file and tells this bridge when
a file is named by a chat message or a project, when it leaves a project, and when it goes for good.

Where a file goes: a project file to ``Projekte/<Projekt>/<Name>``, an attachment of a project's chat to
``Projekte/<Projekt>/Aus Chats/<Name>``, any other attachment to ``Chats/<Jahr-Monat>/<Name>``. A file that is
uploaded but not yet named by anything waits in MyAI until it is.
"""

from __future__ import annotations

import logging
import os

from myai.library import names, place, store

log = logging.getLogger(__name__)
_keeper = {'account': None}


def keeper():
    """The account that manages this device: only its files go into the MyAI-Ordner, only it may change the
    place (``routes``). There is one person per device; None while there is none."""
    find = _keeper['account']
    try:
        return find() if find is not None else None
    except Exception:
        log.warning('Ablage: wer das Gerät verwaltet, ließ sich nicht klären.', exc_info=True)
        return None


def managing_account(manager):
    """The device's administrator (``AuthManager``), or None."""
    admins = sorted(user['username'] for user in manager.list_users() if user.get('is_admin'))
    return admins[0] if admins else None


def _kept(owner):
    return bool(owner) and owner == keeper()


def states(owner, idents):
    """{upload id: „fehlt“ or „geändert“} for these uploads of ``owner`` (the chat shows it at the file)."""
    return store.states(store.UPLOAD, idents) if _kept(owner) else {}


def named_besides_projects(owner, ident):
    """Whether a chat (not in the Papierkorb) or another part of MyAI (``register_namer``) still names this upload:
    then its row in the Ablage is never given up for a project's new version of the file."""
    from myai.base.database import SessionLocal

    with SessionLocal() as db:
        return UploadFiles._naming_chat(db, owner, {'id': ident}) is not None or ident in _named(db, owner)


_namers = []


def register_namer(namer):
    """Another part of MyAI names uploads for the folder (the tables of a project: ``ProjectTableCopy``):
    ``namer(db, owner) -> {ident: wish}``. ``plan`` and ``_settle`` ask every namer."""
    if namer not in _namers:
        _namers.append(namer)


def _named(db, owner):
    found = {}
    for namer in list(_namers):
        try:
            found.update({ident: tuple(wish) for ident, wish in namer(db, owner).items()})
        except Exception:
            log.warning('Ablage: ein Teil von MyAI sagte nicht, welche Dateien in den Ordner gehören.', exc_info=True)
    return found


def _month(row):
    stamp = str(row.get('uploaded_at') or row.get('created_at') or '')
    return stamp[:7] if len(stamp) >= 7 and stamp[4] == '-' else 'Ohne Datum'


class UploadFiles:
    """The hook the upload handler calls (``UploadHandler.library``)."""

    def __init__(self, handler):
        self.handler = handler
        store.register_kind(store.UPLOAD, self.internal, plan=self.plan, superseded=self.superseded)

    def superseded(self, old, new):
        """``new`` is the newer version of the project file ``old`` (``ProjectFileVersion``) and nothing else names
        ``old`` (no other project, no chat, no namer): the project's id, else None (``store.file``)."""
        from myai.base.database import ProjectFileVersion, ProjectSource, SessionLocal

        owner = keeper()
        with SessionLocal() as db:
            found = (
                db.query(ProjectFileVersion.project_id)
                .join(ProjectSource, ProjectSource.id == ProjectFileVersion.source_id)
                .filter(ProjectFileVersion.upload == old, ProjectSource.kind == 'file', ProjectSource.reference == new)
                .first()
            )
            if found is None or not owner or self._in_project(db, owner, old):
                return None
        return None if named_besides_projects(owner, old) else found[0]

    # ---- for the handler ----

    def _index_row(self, ident):
        from myai.engine.upload_handler import upload_row_has_id

        rows = [row for row in self.handler._load_upload_index().values() if upload_row_has_id(row, ident)]
        return dict(rows[0]) if len(rows) == 1 else None

    def internal(self, ident):
        row = self._index_row(ident)
        if row is None or not isinstance(row.get('path'), str) or not row.get('path'):
            return None
        digest = row.get('checksum_sha256') or row.get('hash')
        return store.Internal.file(row['path'], digest, row.get('size')) if isinstance(digest, str) else None

    def locate(self, row):
        ident = row.get('id') if isinstance(row, dict) else None
        if not isinstance(ident, str):
            return None
        found = store.locate(store.UPLOAD, ident)
        return str(found) if found is not None else None

    def holds(self, path):
        return store.holds(path)

    def referenced(self, owner, identifiers, session_id=None):
        """A chat message names these files: file them (later, on the Ablage worker)."""
        if place.current().folder is None or not _kept(owner):
            return
        store.later(self._file_named, owner, sorted(set(identifiers)), session_id)

    def file_all(self):
        """Every file a store names for the folder that is not there yet (``store.file_all``)."""
        return store.file_all()

    def changed(self, owner, identifiers, *, gone=False):
        """These files may belong elsewhere now (a project renamed, its folders changed): each goes where it
        belongs. With ``gone`` something gave them up (a project, a chat that went into the Papierkorb): one
        that nothing names any more – no chat, no project, no namer – leaves the visible folder. Without
        ``gone`` a file nothing names stays where it is."""
        if place.current().folder is not None and _kept(owner):
            store.later(self._settle, owner, sorted(set(identifiers)), gone)

    def arrived(self, owner, ident):
        """Another device sent the file's bytes: a file not in the folder yet (or waiting) goes where it belongs.
        One the folder has, or that „fehlt“ there, stays as it is."""
        found = store.entry(store.UPLOAD, ident)
        if found is None or found['state'] == store.WARTET:
            self.changed(owner, [ident])

    def forget(self, ident):
        store.forget(store.UPLOAD, ident)

    def rename(self, ident, name):
        """The person renamed the file in the MyAI-Ordner: MyAI shows and files it under the new name."""
        from myai.engine.upload_handler import upload_row_has_id

        handler = self.handler
        stored = os.path.join(handler.upload_dir, 'uploads.json')
        try:
            with handler._index_lock:
                index = dict(handler._load_upload_index(fail_on_error=True))
                keys = [key for key, row in index.items() if upload_row_has_id(row, ident)]
                if len(keys) != 1:
                    return False
                index[keys[0]] = {**index[keys[0]], 'original_name': name}
                handler._atomic_write_json(stored, index, sync_backup=True)
        except (OSError, ValueError):
            log.warning('Ablage: der neue Name einer Datei blieb nur im Ordner.', exc_info=True)
            return False
        return True

    def known(self, ident):
        """Whether the Ablage counts this upload as its own (its file may be missing in the folder)."""
        return isinstance(ident, str) and store.entry(store.UPLOAD, ident) is not None

    def synced(self, row, data):
        """Another device sent this file again while its row says it lies in the folder (``store.synced``)."""
        return store.synced(store.UPLOAD, row.get('id'), data)

    # ---- where a file belongs ----

    def _settle(self, owner, identifiers, gone=False):
        from myai.base.database import SessionLocal

        with SessionLocal() as db:
            named = _named(db, owner)
            plans = {}
            for ident in identifiers:
                row = self._index_row(ident)
                if row is None or row.get('owner') != owner:
                    continue
                session_id = self._naming_chat(db, owner, row)
                if session_id is not None or self._in_project(db, owner, row['id']):
                    plans[row['id']] = self.wish(db, owner, row, session_id or None)
                else:
                    plans[row['id']] = named.get(row['id'])
        for ident, wish in plans.items():
            if wish is None:
                if gone:
                    store.withdraw(store.UPLOAD, ident)
                # Nothing names it, and nothing gave it up: it stays where it is.
            elif store.locate(store.UPLOAD, ident) is None:
                store.file(store.UPLOAD, ident, owner, wish)
            else:
                store.relocate(store.UPLOAD, ident, wish)

    @staticmethod
    def _in_project(db, owner, ident):
        from myai.base.database import Project, ProjectSource

        return (
            db.query(ProjectSource.id)
            .join(Project, Project.id == ProjectSource.project_id)
            .filter(Project.owner == owner, ProjectSource.kind == 'file', ProjectSource.reference == ident)
            .first()
            is not None
        )

    @staticmethod
    def _naming_chat(db, owner, row):
        """A chat (not in the Papierkorb) whose messages name this file: its id, '' if one names it without a
        known chat, None if none does."""
        from sqlalchemy import or_

        from myai.base.database import ChatMessage, Session, not_in_trash
        from myai.chat_delete import _uploads

        identifiers = [row['id'], *(row.get('aliases') or ())]
        query = (
            db.query(ChatMessage.session_id, ChatMessage.content, ChatMessage.meta_data)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(
                Session.owner == owner,
                not_in_trash(Session.id),
                or_(
                    *(ChatMessage.content.contains(ident) for ident in identifiers),
                    *(ChatMessage.meta_data.contains(ident) for ident in identifiers),
                ),
            )
            .order_by(ChatMessage.timestamp)
        )
        for session_id, content, stored in query:
            if set(identifiers) & _uploads(content, stored):
                return session_id
        return None

    def _file_named(self, owner, identifiers, session_id):
        from myai.base.database import SessionLocal

        with SessionLocal() as db:
            wishes = {}
            for ident in identifiers:
                row = self._index_row(ident)
                if row is None or row.get('owner') != owner:
                    continue
                wishes[row['id']] = self.wish(db, owner, row, session_id)
        for ident, wish in wishes.items():
            store.file(store.UPLOAD, ident, owner, wish)

    def wish(self, db, owner, row, session_id=None, chats=None):
        """The parts of the path the file ``row`` should have in the folder."""
        from myai.base.attachment_refs import upload_display_name
        from myai.base.database import Project, ProjectSource, Session

        from myai import project_workspace

        name = upload_display_name(row)
        found = (
            db.query(Project, ProjectSource.id, ProjectSource.title)
            .join(ProjectSource, ProjectSource.project_id == Project.id)
            .filter(Project.owner == owner, ProjectSource.kind == 'file', ProjectSource.reference == row['id'])
            .order_by(Project.created_at)
            .first()
        )
        if found is not None:
            # A project file is named as the project shows it (renamed in the MyAI-Ordner: the new name).
            project, source_id, title = found
            folder = project_workspace.folder_of(project, source_id)
            shown = {item['id']: item['name'] for item in project_workspace.folders(project)}
            return names.in_project(project.name, title or name, (shown[folder],) if folder in shown else ())
        if session_id is None and chats is not None:
            session_id = chats.get(row['id'])
        if session_id:
            folder = db.query(Session.folder).filter_by(id=session_id, owner=owner).scalar()
            if folder and db.query(Project.id).filter_by(owner=owner, name=folder).first():
                return names.from_project_chat(folder, name)
        return names.from_chat(_month(row), name)

    def plan(self, db):
        """Every upload that belongs in the folder, with its wished path: what a project or a chat (not in the
        Papierkorb) or a namer (``register_namer``) names: (owner, ident, wish); files nothing names stay in MyAI.
        Only the files of the account that manages this device (``keeper``)."""
        from myai.base.database import ChatMessage, ProjectSource, Project, Session, not_in_trash
        from myai.chat_delete import _uploads

        stored = os.path.join(self.handler.upload_dir, 'uploads.json')
        exists = os.path.lexists(stored) or os.path.lexists(stored + '.bak')
        index = [dict(row) for row in self.handler._load_upload_index(fail_on_error=exists).values()]
        owner = keeper()
        by_owner = {}
        for row in index:
            if owner and row.get('owner') == owner and isinstance(row.get('id'), str):
                by_owner.setdefault(row['owner'], {})[row['id']] = row
        found = []
        for owner, rows in by_owner.items():
            in_projects = {
                reference
                for (reference,) in db.query(ProjectSource.reference)
                .join(Project, Project.id == ProjectSource.project_id)
                .filter(Project.owner == owner, ProjectSource.kind == 'file')
            }
            chats = {}
            query = (
                db.query(ChatMessage.session_id, ChatMessage.content, ChatMessage.meta_data)
                .join(Session, Session.id == ChatMessage.session_id)
                .filter(Session.owner == owner, not_in_trash(Session.id))
                .order_by(ChatMessage.timestamp)
            )
            for session_id, content, stored in query:
                for ident in _uploads(content, stored):
                    chats.setdefault(ident, session_id)
            aliases = {alias: ident for ident, row in rows.items() for alias in row.get('aliases') or ()}
            for alias, ident in aliases.items():
                if alias in chats:
                    chats.setdefault(ident, chats[alias])
            named = _named(db, owner)
            for ident, row in rows.items():
                if ident in in_projects or ident in chats:
                    wish = self.wish(db, owner, row, chats=chats)
                elif ident in named:
                    wish = named[ident]
                else:
                    continue
                digest = row.get('checksum_sha256') or row.get('hash')
                if not isinstance(digest, str) or not isinstance(row.get('path'), str):
                    continue
                found.append((owner, ident, tuple(wish)))
        return found


_project_followers = []


def also_follow_project(function):
    """Another kind (the documents) follows a renamed project too: ``function(owner, project_names)``, after the
    commit, only while a folder is chosen and for the account that manages this device."""
    if function not in _project_followers:
        _project_followers.append(function)


def follow_project(owner, *project_names):
    """A project was renamed or its folders changed: its files go where they belong now (after the commit)."""
    from myai.base.database import LibraryFile, Project, ProjectSource, SessionLocal
    from myai.engine.tool_utils import get_upload_handler

    library = getattr(get_upload_handler(), 'library', None)
    if library is None or place.current().folder is None or not _kept(owner):
        return
    for function in _project_followers:
        try:
            function(owner, project_names)
        except Exception:
            log.warning('Ablage: ein Projekt nimmt nicht alles mit.', exc_info=True)
    found = set()
    with SessionLocal() as db:
        for name in project_names:
            prefix = f'{names.PROJECTS}/{names.folder(name)}/'
            found.update(
                ident
                for (ident,) in db.query(LibraryFile.ident).filter(
                    LibraryFile.kind == store.UPLOAD, LibraryFile.owner == owner, LibraryFile.path.startswith(prefix)
                )
            )
            found.update(
                reference
                for (reference,) in db.query(ProjectSource.reference)
                .join(Project, Project.id == ProjectSource.project_id)
                .filter(Project.owner == owner, Project.name == name, ProjectSource.kind == 'file')
            )
    if found:
        library.changed(owner, found)


def connect(handler, account=None):
    """Called once at start: the upload handler asks the Ablage from now on. ``account()`` names the account
    that manages this device (``keeper``)."""
    _keeper['account'] = account
    handler.library = UploadFiles(handler)
    return handler.library
