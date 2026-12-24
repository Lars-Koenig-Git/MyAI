"""What the person does about a change made outside MyAI (Ablage Teil B): „Datei fehlt“ with „Datei zuordnen“,
„Wieder holen“ („Aus MyAI entfernen“ is the project's „Entfernen“), „Rückgängig“ after MyAI followed a change,
and the answer to „‚Steuer 2026‘ als Projekt anlegen?“.

Nothing here deletes a file in the folder: a file that is taken back out of a project stays where it is, and
MyAI remembers to leave it alone (``scan.leave``).

„Datei zuordnen“ and „Wieder holen“ work for every kind of ``store`` (``kind``; uploads by default): by the
bytes (``store.find``, ``store.claim``) and MyAI's own copy (``store.internal``); what follows a found file is the
kind's ``follow`` (``scan.register``). Other stores add their own „Rückgängig“ with ``register_undo``.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from myai.library import place, scan, store, uploads


class Refused(Exception):
    """Not done; the message is shown to the person."""


_undos = {}


def register_undo(do, undo_it):
    """„Rückgängig“ for actions with ``action['do'] == do`` (kept by ``scan.remember``):
    ``undo_it(handler, owner, action) -> notices``; raise ``Refused`` when it can no longer be done."""
    _undos[do] = undo_it


def _missing(ident, kind=store.UPLOAD):
    found = store.entry(kind, ident)
    if found is None or found['state'] != store.FEHLT:
        raise Refused('Diese Datei fehlt nicht.')
    return found


def _owned_paths(db):
    from myai.base.database import LibraryFile

    return {
        path.casefold()
        for (path,) in db.query(LibraryFile.path).filter(LibraryFile.state.in_((store.DA, store.GEAENDERT)))
    }


def missing(ident, kind=store.UPLOAD):
    """For „Datei fehlt“: where the same bytes lie in the MyAI-Ordner now (not another file's), and whether MyAI
    can put the file back itself („Wieder holen“: MyAI still has its own copy)."""
    from myai.base.database import SessionLocal

    found = _missing(ident, kind)
    with SessionLocal() as db:
        owned = _owned_paths(db)
    folder = place.current().folder
    candidates = [
        {'path': relative, 'display': place.display(store.at(folder, relative))}
        for relative in store.find(found['size'] or 0, found['sha256'])
        if relative.casefold() not in owned
    ]
    copy = store.internal(kind, ident)
    return {'found': candidates, 'restorable': bool(copy is not None and copy.there())}


def assign(handler, owner, ident, relative, kind=store.UPLOAD):
    """„Datei zuordnen“ with a file in the MyAI-Ordner that has exactly the missing file's bytes."""
    found = _missing(ident, kind)
    if relative not in [item['path'] for item in missing(ident, kind)['found']]:
        raise Refused('Diese Datei passt nicht. Wähle eine andere.')
    if not store.claim(kind, ident, owner, relative, found['sha256']):
        raise Refused('Diese Datei passt nicht. Wähle eine andere.')
    follow = scan._hooks.get(kind, {}).get('follow')
    if follow is None or relative == found['path']:
        return []
    with scan.using(handler):
        return list(follow(owner, ident, found['path'], relative) or [])


def assign_other(handler, owner, ident, other):
    """„Datei zuordnen“ with another file (``other``, uploaded by the person): the same bytes are the file come
    back; other bytes – after „Das ist eine andere Fassung. Trotzdem nehmen?“ – become the project's file in
    its place."""
    from myai import project_sources as sources
    from myai.base.database import SessionLocal

    _missing(ident)
    if other == ident:
        return restore(owner, ident)
    with SessionLocal() as db:
        holders = sources.file_sources(db, owner, ident)
    if not holders:
        raise Refused('Eine andere Fassung kann nur eine Projektdatei bekommen.')
    try:
        values = scan._values(handler, owner, other)
    except scan.Refused as reason:
        raise Refused(str(reason)) from None
    with SessionLocal() as db:
        _, source = sources.file_sources(db, owner, ident)[0]
        twin = sources.sources_for(db, source.project_id).filter_by(kind='file', reference=other).first()
        if twin is not None:
            raise Refused(f'Diese Datei ist schon im Projekt: „{twin.title}“.')
        sources.take_version(source, other, values)
        db.commit()
    store.release(store.UPLOAD, ident)
    sources.file_changed(handler, owner, other)
    return []


def restore(owner, ident, kind=store.UPLOAD):
    """„Wieder holen“: MyAI's own copy goes back into the folder, where the file was."""
    found = _missing(ident, kind)
    copy = store.internal(kind, ident)
    if copy is None or not copy.there():
        raise Refused('MyAI hat diese Datei nicht mehr. Ein anderes Gerät bringt sie beim nächsten Abgleich mit.')
    store.release(kind, ident)
    if store.file(kind, ident, owner, tuple(found['path'].split('/'))) != store.DA:
        raise Refused('Die Datei wartet in MyAI und kommt in den Ordner, sobald er bereit ist.')
    return []


def undo(handler, owner, token):
    """„Rückgängig“ after MyAI followed a change."""
    action = scan.undo_action(token)
    undo_it = _undos.get(action.get('do')) if isinstance(action, dict) else None
    if undo_it is None:
        raise Refused('Das lässt sich nicht mehr rückgängig machen.')
    return list(undo_it(handler, owner, action) or [])


def _undo_new(handler, owner, action):
    """The new files leave the project again; they stay in the folder and MyAI leaves them alone."""
    from myai import project_workspace as shelf
    from myai.base.database import Project, ProjectSource, SessionLocal

    folder = place.current().folder
    with SessionLocal() as db:
        project = db.get(Project, action['project'])
        for item in action['items']:
            source = db.get(ProjectSource, item['source'])
            if source is None or project is None or source.project_id != project.id:
                continue
            if shelf.folder_of(project, source.id):
                shelf.forget(project, source.id)
            db.delete(source)
        db.commit()
    for item in action['items']:
        if item.get('known'):
            continue  # a chat's file that was laid into the project's folder: it stays the chat's file
        entry = store.entry(store.UPLOAD, item['ident'])
        if (
            entry is not None
            and entry['path'] == item['relative']
            and not uploads.named_besides_projects(owner, item['ident'])
        ):
            store.release(store.UPLOAD, item['ident'])  # the row goes, the file stays
        if folder is not None:
            try:
                info = store.at(folder, item['relative']).stat()
                scan.leave(item['relative'], info.st_size, info.st_mtime_ns)
            except OSError:
                pass
        try:
            handler.note_released(item['ident'], owner=owner)
        except Exception:
            pass
    return []


def _undo_move(handler, owner, action):
    """The file belongs to its old project again and goes back to its old place in the folder."""
    from myai import project_sources as sources
    from myai.base.database import Project, ProjectSource, SessionLocal

    with SessionLocal() as db:
        source = db.get(ProjectSource, action['source'])
        back = db.get(Project, action['from'])
        if source is None or back is None or back.owner != owner:
            raise Refused('Das lässt sich nicht mehr rückgängig machen.')
        folder_id = action.get('from_folder')
        from myai import project_workspace as shelf

        if folder_id and folder_id not in {item['id'] for item in shelf.folders(back)}:
            folder_id = None
        sources.move_file(db, source, back, folder_id)
        db.commit()
    entry = store.entry(store.UPLOAD, action['ident'])
    if entry is not None and entry['path'] == action['new']:
        store.relocate(store.UPLOAD, action['ident'], tuple(PurePosixPath(action['old']).parts))
    return []


def answer(owner, name, yes):
    """„‚Steuer 2026‘ (12 Dateien) als Projekt anlegen?“ – Ja: the project is made and its files join it."""
    from myai import project_items as kinds
    from myai.base.database import SessionLocal

    if not any(item['name'] == name for item in scan.questions()):
        raise Refused('Diese Frage ist schon beantwortet.')
    if not yes:
        scan.forget_question(name, never=True)
        return []
    with SessionLocal() as db:
        try:
            kinds.find_or_add(db, owner, name)
        except kinds.ProjectError as error:
            raise Refused(str(error)) from None
        db.commit()
    scan.forget_question(name)
    scan.scan()  # its files join it; the notice comes with the project's files
    return []


register_undo('neu', _undo_new)
register_undo('projekt', _undo_move)
