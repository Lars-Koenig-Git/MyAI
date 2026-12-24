"""„Kopie anlegen …“: a project or Vorhaben copied whole (Schritt 3, Teil A2).

One function in one transaction under the write lock (``copy``). It builds on what the device sync already
knows of a project and adds no way of its own to list what belongs to one: the readings, files, views and results
of its tables (``myai.tables.sync`` ``state`` → ``merge_into``), the values of add-ons (``myai.app.packages.data_sync``)
and the arrangement with its pinboard (``myai.project_workspace``) are written into the new project the way a sync
would join them into an empty one. The same function serves a project and a Vorhaben (``package_id`` is taken over).

Copied: instructions and background, sources (a file only as a reference to the same upload, which stays until no one
names it any more, ``chat_delete.tidy``), the tables as above (a large file keeps its ``home``: it stays on the device
it lies on; the tables open here stay open), add-on values, folders and pinboard, and every document with its **current** text only. Documents are new
ones: links to views (``#ansicht-<old project>-…``) and to other copied documents lead to the copy. Titles with the
month of the old name (the old name ends on one) follow the new name's month; the text inside stays.

Not copied: chats and what hangs on them (pinned chats, mails), appointments, to-dos, the literature collection, the
project sheet (it works itself out anew; only „Nur bei Bedarf nachsehen“ per source stays), earlier versions of files and of documents, views taken away, files removed.

``undo`` takes the copy away again with the documents made for it. It only does so while the copy is as it was made
(``token``, a hash over what the person could have added or changed there); otherwise it refuses and removes nothing:
what the person made is never deleted silently. The original is never touched.
"""

import copy as deepcopy
import hashlib
import hmac
import json
import logging
import re
import uuid

from sqlalchemy import func

from myai import project_items as kinds
from myai import project_sheet as sheet
from myai import project_workspace as shelf
from myai.base.database import Document, Note, Project, ProjectEvent, ProjectSource, ProjectTable, Session

MONTHS = (
    'Januar',
    'Februar',
    'März',
    'April',
    'Mai',
    'Juni',
    'Juli',
    'August',
    'September',
    'Oktober',
    'November',
    'Dezember',
)
MAX_DOCUMENTS = 500
NO_PROJECT = 'Dieses Projekt gibt es nicht.'
WORKED_ON = (
    'In der Kopie wurde schon weitergearbeitet. Damit nichts verloren geht, bleibt sie bestehen. '
    'Löschen kannst du sie in den Einstellungen.'
)
GONE = 'Diese Kopie gibt es nicht mehr.'
_LETTER = r'(?<![^\W\d_])'  # not in the middle of a word
_END = re.compile(_LETTER + '(?P<month>' + '|'.join(MONTHS) + r')(?:\s+(?P<year>\d{4}))?\Z', re.IGNORECASE)
_COPY_MARK = re.compile(r'\s*\(Kopie(?: \d+)?\)\Z')
_REVISION = re.compile(r'[0-9a-f]{64}\Z')
_DOCUMENT_LINK = re.compile(r'#document-([\w-]{1,200})', re.ASCII)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------- the name


def _month(text):
    """``(index 0–11, year or None, start of the month in text)`` when the name ends on a month, else None."""
    found = _END.search(text)
    if found is None:
        return None
    index = [month.casefold() for month in MONTHS].index(found.group('month').casefold())
    return index, int(found.group('year')) if found.group('year') else None, found.start()


def _fit(head, tail):
    """``head + tail`` within the length of a name: it is the head that gives way."""
    room = kinds.MAX_NAME - len(tail)
    return (head[:room].rstrip() if len(head) > room else head) + tail


def suggested_name(db, owner, name):
    """The name a copy gets unless the person chooses another: „Café am Markt (Kopie)“, or the next month when the
    name ends on one („… Januar“ → „… Februar“, „Dezember 2026“ → „Januar 2027“), then free among all names."""
    ended = _month(name)
    if ended is not None:
        index, year, start = ended
        later = (index + 1) % 12
        stamp = f' {year + (1 if later == 0 else 0)}' if year is not None else ''
        head = name[:start]
        first, tail = MONTHS[later] + stamp, ''
        for number in range(2, 1000):
            candidate = _fit(head, first + tail)
            if not kinds.name_taken(db, owner, candidate):
                return candidate
            tail = f' ({number})'
        return candidate
    base = _COPY_MARK.sub('', name)
    for number in range(1, 1000):
        candidate = _fit(base, ' (Kopie)' if number == 1 else f' (Kopie {number})')
        if not kinds.name_taken(db, owner, candidate):
            return candidate
    return candidate


def _retitler(old_name, new_name):
    """A function that lets the month of the old name in a document's title follow the month of the new name, or None
    when either name does not end on a month (nothing is then known to follow)."""
    before, after = _month(old_name), _month(new_name)
    if before is None or after is None or before[:2] == after[:2]:
        return None
    (old_month, old_year, _), (new_month, new_year, _) = before, after
    if old_year is not None and new_year is not None:
        step = new_year - old_year
    else:
        step = 1 if new_month < old_month else 0  # a month that comes round is the next year's
    pattern = re.compile(
        _LETTER + '(?P<month>' + MONTHS[old_month] + r')(?:(?P<space>\s+)(?P<year>\d{4}))?(?![^\W\d_])', re.IGNORECASE
    )

    def swap(found):
        year = found.group('year')
        return MONTHS[new_month] + (f'{found.group("space")}{int(year) + step}' if year else '')

    return lambda title: pattern.sub(swap, title)


# ---------------------------------------------------------------- copying


def _refused(status, message):
    return kinds.ProjectError(status, message)


def _own(db, owner, project_id):
    project = (
        db.query(Project).filter_by(id=project_id, owner=owner).populate_existing().one_or_none()
        if isinstance(project_id, str) and 0 < len(project_id) <= 256
        else None
    )
    if project is None:
        raise _refused(404, NO_PROJECT)
    return project


def _documents(db, owner, project):
    found = (
        db.query(Document)
        .filter(
            Document.owner == owner,
            Document.project_id == project.id,
            Document.is_active.is_(True),
            Document.archived.is_not(True),
        )
        .order_by(Document.created_at, Document.id)
        .all()
    )
    if len(found) > MAX_DOCUMENTS:
        raise _refused(
            409,
            f'Dieses Projekt hat mehr als {MAX_DOCUMENTS} Dokumente. So viele lassen sich nicht auf einmal kopieren.',
        )
    return found


_FIRST_HEADING = re.compile(r'^(?P<mark>#{1,6}[ \t]+)(?P<text>.*?)(?P<close>[ \t]*#*[ \t]*)$', re.MULTILINE)


def _retitled_text(text, title, new_title):
    """The text with its first heading renamed to ``new_title`` when that heading was the document's ``title``; the rest
    of the text stays as it is."""
    found = _FIRST_HEADING.search(text or '')
    if title == new_title or found is None or found.group('text').strip() != title.strip():
        return text
    return text[: found.start('text')] + new_title + text[found.end('text') :]


def _copy_documents(db, owner, original, new, retitle):
    """The documents with their current text, as new ones in the copy; ``{old id: new id}``."""
    from myai.api.document_helpers import add_document

    documents = _documents(db, owner, original)
    names = {document.id: str(uuid.uuid4()) for document in documents}

    def relink(text):
        text = (text or '').replace(f'#ansicht-{original.id}-', f'#ansicht-{new.id}-')
        return _DOCUMENT_LINK.sub(lambda found: '#document-' + names.get(found.group(1), found.group(1)), text)

    for document in documents:
        title = document.title or 'Ohne Titel'
        new_title = retitle(title) if retitle else title
        add_document(
            db,
            owner=owner,
            title=new_title,
            content=relink(_retitled_text(document.current_content, title, new_title)),
            language=document.language,
            identifier=names[document.id],
            project_id=new.id,
            project_given=True,
        )
    return names


def _copy_sources(db, original, new, documents, retitle):
    """The sources of the original in the copy, each with an id of its own; ``{old id: new id}``."""
    from myai.project_sources import source_values, sources_for

    moved = {}
    for row in sources_for(db, original.id):
        values = source_values(row)
        values['id'] = moved[row.id] = str(uuid.uuid4())
        if row.kind == 'document':
            values['reference'] = documents.get(row.reference, row.reference)
            if row.reference in documents and retitle:
                values['title'] = retitle(row.title)[:255]
        values['attachment'] = deepcopy.deepcopy(row.attachment)
        db.add(ProjectSource(project_id=new.id, **values))
    db.flush()
    return moved


def _copy_workspace(original, new, sources, documents):
    """Folders (with what lies in them), the pinboard, the hidden pages and the look of Word and PDF; pinned chats stay behind: the chats are not copied."""
    try:
        state = shelf.normalize(original.workspace)
    except ValueError:
        state = None
    if state is None:
        return
    moved = {**documents, **sources}
    kept = {'folders': {key: folder for key, folder in state['folders'].items() if not folder['gone']}, 'pinned': {}}
    # What lies in a folder: a file or document by its new id, a table file by its revision (it has no other).
    kept['places'] = {
        moved.get(item, item): place
        for item, place in state['places'].items()
        if (item in moved or _REVISION.fullmatch(item))
        and (place['folder'] is None or place['folder'] in kept['folders'])
    }
    if state.get(shelf.BOARD):
        kept[shelf.BOARD] = state[shelf.BOARD]
    if state.get(shelf.HIDDEN):
        kept[shelf.HIDDEN] = state[shelf.HIDDEN]
    if state.get(shelf.LOOK):
        # The look is the copy's own from now on: its logo is the copy's file, so removing the original's does not
        # take it away. A logo whose file is gone is left out.
        kept[shelf.LOOK] = {**state[shelf.LOOK], 'logo': sources.get(state[shelf.LOOK]['logo'], '')}
    new.workspace = shelf.normalize(kept)


def _tables(db, owner, original, new, message):
    """How the tables are read, the table directory and the kept views, the way a sync joins them into an empty project:
    without what was taken away (views deleted, files removed, replacements taken back)."""
    from myai.tables import sync as table_sync

    if not table_sync.has_tables(db):
        return {'files': 0, 'views': 0}
    found = table_sync.state(db, owner, original.id)
    if table_sync.is_empty(found):
        return {'files': 0, 'views': 0}
    try:
        part = table_sync.normalize(found)
    except ValueError:
        raise _refused(409, message) from None
    alive = {item['id'] for item in part['views'] if item['current']}
    part = {
        **part,
        'views': [item for item in part['views'] if item['id'] in alive],
        'results': [item for item in part['results'] if item['view'] in alive],
        'files': [item for item in part['files'] if item['state'] == 'here'],
        'updates': [item for item in part['updates'] if item['to_revision']],
        'cleared': 0,
    }
    if table_sync.is_empty(part):
        return {'files': 0, 'views': 0}
    try:
        part = table_sync.normalize(part)
    except ValueError:
        raise _refused(409, message) from None
    dropped = set()
    table_sync.merge_into(db, owner, new.id, part, dropped)
    if dropped:
        raise _refused(409, message)
    return {'files': len(part['files']), 'views': len(part['views'])}


def _open_tables(db, owner, original, new):
    """The tables open in the original are open in the copy, too (they stay on this device, like the original's): a file
    laid into the copy is then compared with them (``myai.tables.carry``), and the views read from them."""
    from myai.tables import store

    for row in db.query(ProjectTable).filter_by(owner=owner, project_id=original.id).order_by(ProjectTable.created_at):
        opened = store.reopened(db, row, new.id)
        if opened is not None:
            db.add(opened)


def _values(db, owner, original, new, message, not_copied):
    """The values the add-ons keep in the project (their deletion marks are the person's, not the project's),
    without those an add-on leaves behind (``not_copied``: add-on -> beginnings of keys); returns the add-ons whose
    values in the new project are not nothing."""
    from myai.app.packages import data, data_sync

    if not data_sync.has_tables(db):
        return set()
    groups = []
    for package, version, rows in data_sync.state(db, owner, original.id)['groups']:
        # Was nur eine Weile behalten werden darf (``data.SHORT``), kommt nie in eine Kopie: sie verlängerte die Zeit nicht,
        # trüge aber Angaben über Personen weiter.
        # Geleerte Werte (``None``) braucht nur der Abgleich des alten Vorhabens: die Kopie beginnt ohne sie.
        kept = [row for row in rows if row[1] is not None and not row[0].startswith((data.SHORT, *not_copied(package)))]
        if kept:
            groups.append([package, version, kept])
    if not groups:
        return set()
    try:
        part = data_sync.normalize({'erased': [], 'groups': groups})
    except ValueError:
        raise _refused(409, message) from None
    crowded = set()
    changed = data_sync.merge_into(db, owner, new.id, part, crowded)
    if crowded:
        raise _refused(409, message)
    return changed


def copy(sessions, owner, project_id, name, not_copied=lambda package_id: ()):
    """Copy the person's project ``project_id`` as a new one called ``name``; returns ``{project, counts, undo}``.

    ``not_copied(package_id)`` gives the beginnings of the keys that add-on leaves behind (``packages.contract``).
    Everything happens in one transaction under the write lock; whatever fails leaves nothing behind."""
    from myai.app.backup_gate import gate
    from myai.app.packages import data

    with data.GUARD, gate.request(), sessions.begin() as db:
        connection = db.connection()
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        original = _own(db, owner, project_id)
        sentence = (
            f'„{original.name}“ lässt sich gerade nicht kopieren: Seine Tabellen oder gespeicherten Werte passen '
            'nicht in ein neues Projekt. Es wurde nichts angelegt.'
        )
        new = kinds.add_project(db, owner, name, package_id=original.package_id)
        new.instructions, new.context = original.instructions or '', original.context or ''
        retitle = _retitler(original.name, new.name)
        documents = _copy_documents(db, owner, original, new, retitle)
        sources = _copy_sources(db, original, new, documents, retitle)
        sheet.copy_modes(original, new, sources)
        tables = _tables(db, owner, original, new, sentence)
        _open_tables(db, owner, original, new)
        changed = _values(db, owner, original, new, sentence, not_copied)
        _copy_workspace(original, new, sources, documents)
        db.flush()
        uploads = [row.reference for row in db.query(ProjectSource).filter_by(project_id=new.id, kind='file')]
        result = {
            'counts': {'files': len(uploads) + tables['files'], 'views': tables['views'], 'documents': len(documents)},
            'undo': mark(db, owner, new),
            'uploads': uploads,
        }
        for package_id in changed:
            data.note_moved(owner, package_id)
        result['project'] = {'id': new.id, 'name': new.name, 'area': new.package_id}
    return result


# ---------------------------------------------------------------- taking the copy away again


def mark(db, owner, project):
    """What the person could have added or changed in the project, as a hash: the documents (with their text), the
    chats, to-dos, appointments, sources, tables, views, add-on values and literature, and the name, instructions,
    background and the look of Word and PDF. The arrangement (folders, pinboard) is left out: opening a project may
    arrange it, and nothing of it is lost with the copy that the person made on purpose."""
    from myai import literature_collection
    from myai.app.packages import data_sync
    from myai.project_sources import source_values, sources_for
    from myai.tables import sync as table_sync

    documents = [
        [
            document.id,
            document.title,
            document.version_count,
            bool(document.is_active),
            bool(document.archived),
            hashlib.sha256((document.current_content or '').encode('utf-8')).hexdigest(),
        ]
        for document in db.query(Document).filter_by(owner=owner, project_id=project.id).order_by(Document.id)
    ]
    parts = [
        project.name,
        project.instructions or '',
        project.context or '',
        shelf.look(project),
        documents,
        db.query(func.count(Session.id)).filter_by(owner=owner, folder=project.name).scalar(),
        db.query(func.count(Note.id)).filter_by(owner=owner, project_id=project.id).scalar(),
        db.query(func.count(ProjectEvent.event_uid)).filter_by(owner=owner, project_id=project.id).scalar(),
        [source_values(row) for row in sources_for(db, project.id)],
        table_sync.mark(table_sync.state(db, owner, project.id)) if table_sync.has_tables(db) else '',
        data_sync.mark({'erased': [], 'groups': data_sync.state(db, owner, project.id)['groups']})
        if data_sync.has_tables(db)
        else '',
        json.dumps(literature_collection.state(db, project.id), sort_keys=True, default=str)
        if literature_collection.has_tables(db)
        else '',
    ]
    plain = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':'))
    return hashlib.sha256(plain.encode('utf-8')).hexdigest()


def undo(sessions, owner, project_id, token, upload_handler=None):
    """Take the copy away with the documents made for it, but only while it is as ``copy`` made it. Refuses (409) when
    the person has worked in it since; removes nothing then. Shared uploads stay as long as anything names them."""
    from myai import trash
    from myai.app.backup_gate import gate
    from myai.app.packages import data
    from myai.chat_delete import remove_files

    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{64}', token):
        raise _refused(409, WORKED_ON)
    with data.GUARD, gate.request(), sessions.begin() as db:
        connection = db.connection()
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        project = db.query(Project).filter_by(id=project_id, owner=owner).populate_existing().one_or_none()
        if project is None:
            raise _refused(404, GONE)
        if not hmac.compare_digest(mark(db, owner, project), token):
            raise _refused(409, WORKED_ON)
        files = set()
        for document in db.query(Document).filter_by(owner=owner, project_id=project.id).all():
            files |= trash.drop_document(db, document)
        db.flush()
        removed, uploads = kinds.remove(db, owner, project.name)
    kinds.after_remove(owner, removed, uploads, upload_handler)
    try:
        remove_files(owner, files, upload_handler, sessions)
    except Exception:
        log.warning('Bilder eines entfernten Dokuments bleiben noch liegen.', exc_info=True)
    return {'removed': True}
