"""Dokumente als Lesekopie (Ablage, Teil E): after every save a document lies in the MyAI-Ordner as a file.

The database stays the truth (versions, proposals, device sync); the folder gets a copy to read without MyAI:

- Text, Markdown and HTML become ``Titel.html`` (Markdown → HTML by ``markdown``, cleaned by ``nh3``; pictures of
  the person's own uploads are taken in as data, nothing loads from elsewhere). It opens in the browser and in Word.
- Code becomes a text file with its ending (``Auswertung.py``).
- A document of a project lies in ``Projekte/<Projekt>/``, any other in ``Dokumente/``. Renamed or moved into a
  project, the copy follows at the next write; a copy that would only get a number („Brief (2).html“) stays where it
  is.
- Changed outside MyAI: a code copy is offered as a new version („Außerhalb geändert – als neue Fassung
  übernehmen?“, ``outside`` and ``take_outside``); any copy is never written over silently: before the next write it
  is put aside as „Titel (geändert am 14.12.).html“.
- „Nur in MyAI“ keeps no copy; a document in the Papierkorb leaves the folder (a copy changed outside stays), one
  deleted for good goes with it. A PDF document is its upload, which the Ablage files already.

Writes follow every commit that touched a document, whatever wrote it (editor, writing tools, device sync,
backup), on the Ablage worker (``store.later``), so a save never waits for the folder. Only the account that manages
this device (``uploads.keeper``) has copies, as for uploads.
"""

from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import html
import logging
import os
import re
import threading
import uuid

from myai.library import names, place, store, uploads

KIND = 'document'
DOCUMENTS = 'Dokumente'
# Code is copied as text under its usual ending; everything else is a page (``.html``).
CODE = {
    'python': 'py',
    'javascript': 'js',
    'typescript': 'ts',
    'json': 'json',
    'csv': 'csv',
    'sql': 'sql',
    'yaml': 'yaml',
    'yml': 'yml',
    'toml': 'toml',
    'ini': 'ini',
    'xml': 'xml',
    'css': 'css',
    'bash': 'sh',
    'shell': 'sh',
    'sh': 'sh',
    'powershell': 'ps1',
    'java': 'java',
    'c': 'c',
    'cpp': 'cpp',
    'csharp': 'cs',
    'go': 'go',
    'rust': 'rs',
    'ruby': 'rb',
    'php': 'php',
    'r': 'r',
}
# Endings Windows runs on a double click by itself (Windows Script Host, batch, HTML application): MyAI files
# these copies on its own, so they get „.txt“ behind (``Rechner.js.txt``) and open as text.
RUNS_ON_WINDOWS = frozenset({'js', 'jse', 'vbs', 'vbe', 'wsf', 'wsh', 'hta', 'bat', 'cmd'})
MAX_OUTSIDE_BYTES = 1024 * 1024  # a code copy read back as a new version
MAX_PICTURE_BYTES = 4 * 1024 * 1024
MAX_PICTURES_BYTES = 12 * 1024 * 1024
PICTURES = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'gif': 'image/gif', 'webp': 'image/webp'}
_UPLOAD_SRC = re.compile(r'(src=["\'])/api/upload/([A-Za-z0-9._-]{8,200})(["\'])')
PAGE_STYLE = (
    'body{margin:0;background:#fff;color:#1b1b1b;font:16px/1.6 system-ui,"Segoe UI",sans-serif}'
    'article{max-width:46rem;margin:0 auto;padding:2.5rem 1.5rem}'
    'img{max-width:100%;height:auto}table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.3rem .6rem}'
    'pre{white-space:pre-wrap;background:#f4f4f4;padding:.8rem;border-radius:4px}code{font-family:Consolas,monospace}'
)
_TAGS = {
    'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'code', 'dd', 'del', 'div', 'dl', 'dt', 'em', 'h1', 'h2', 'h3',
    'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd', 'li', 'mark', 'ol', 'p', 'pre', 's', 'small', 'span', 'strong',
    'sub', 'sup', 'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
}  # fmt: skip
_ATTRIBUTES = {'a': {'href', 'title'}, 'img': {'src', 'alt', 'title'}, 'td': {'colspan', 'rowspan'},
               'th': {'colspan', 'rowspan'}, 'ol': {'start'}}  # fmt: skip

log = logging.getLogger(__name__)
_SEEN = 'myai_documents_touched'
_connected = {'done': False, 'handler': None}
_connect_lock = threading.Lock()


# ---------------------------------------------------------------- what the copy is


def _pdf(content):
    from myai.engine.pdf_source import find_source_upload_id

    return bool(find_source_upload_id(content))


def ending(doc):
    """The ending of the copy (``html`` or the code's), or None when the document has no copy of its own."""
    language = (doc.language or '').strip().lower()
    if _pdf(doc.current_content or ''):
        return None
    end = CODE.get(language, 'html')
    return f'{end}.txt' if end in RUNS_ON_WINDOWS else end


def _named(title, end):
    title = ' '.join(str(title or '').split()) or 'Ohne Titel'
    if title == 'Untitled':
        title = 'Ohne Titel'
    for known in (end, end.removesuffix('.txt')):
        if title.casefold().endswith(f'.{known}'):
            title = title[: -len(known) - 1].rstrip() or 'Ohne Titel'
            break
    return names.file(f'{title}.{end}')


def _picture(handler, owner, ident, budget):
    """One of the person's own uploaded pictures as data, or None."""
    from myai.base.atomic_io import read_file_bytes

    if handler is None or not handler.validate_upload_id(ident):
        return None
    info = handler.get_upload_info(ident)
    if not info or info.get('owner') != owner:
        return None
    kind = PICTURES.get(str(info.get('name') or ident).rsplit('.', 1)[-1].lower())
    path = info.get('path')
    if kind is None or not isinstance(path, str) or not handler._inside_upload_dir(path):
        return None
    try:
        data = read_file_bytes(path, limit=min(MAX_PICTURE_BYTES, budget[0]))
    except (OSError, ValueError):
        return None
    budget[0] -= len(data)
    return f'data:{kind};base64,{base64.b64encode(data).decode("ascii")}'


def _pictures(body, owner):
    handler = _connected['handler']
    budget = [MAX_PICTURES_BYTES]

    def inline(found):
        data = _picture(handler, owner, found.group(2), budget) if budget[0] > 0 else None
        return f'{found.group(1)}{data}{found.group(3)}' if data else found.group(0)

    return _UPLOAD_SRC.sub(inline, body)


_DATA_PICTURE = re.compile(r'data:image/(?:png|jpeg|gif|webp|svg\+xml);base64,[A-Za-z0-9+/=\s]*\Z', re.IGNORECASE)


def _only_pictures_as_data(element, attribute, value):
    """``data:`` only as the source of a picture (an embedded image), never as a link or anything else."""
    if value.lstrip().lower().startswith('data:'):
        return value if element == 'img' and attribute == 'src' and _DATA_PICTURE.match(value.strip()) else None
    return value


def _clean(body):
    import nh3

    return nh3.clean(
        body,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=_only_pictures_as_data,
        url_schemes={'http', 'https', 'mailto', 'data'},
        url_relative='deny',
        link_rel='noopener noreferrer',
        strip_comments=True,
    )


def _body(doc):
    import markdown

    content = doc.current_content or ''
    language = (doc.language or '').strip().lower()
    if language == 'svg':
        picture = base64.b64encode(content.encode('utf-8')).decode('ascii')
        return f'<p><img src="data:image/svg+xml;base64,{picture}" alt="{html.escape(doc.title or "")}"></p>'
    if language == 'html':
        return content
    if language == 'text':
        blocks = [block for block in re.split(r'\n\s*\n', content.replace('\r\n', '\n')) if block.strip()]
        return ''.join(f'<p>{html.escape(block).replace(chr(10), "<br>")}</p>' for block in blocks)
    return markdown.markdown(content, extensions=['extra', 'sane_lists'], output_format='html')


def render(doc):
    """The bytes of the copy of ``doc`` (``ending(doc)`` must not be None)."""
    end = ending(doc)
    if end != 'html':
        return (doc.current_content or '').encode('utf-8')
    body = _clean(_pictures(_body(doc), doc.owner))
    title = html.escape(' '.join(str(doc.title or '').split()) or 'Ohne Titel')
    page = (
        '<!DOCTYPE html>\n<html lang="de">\n<head>\n<meta charset="utf-8">\n'
        f'<meta name="generator" content="MyAI">\n<title>{title}</title>\n<style>{PAGE_STYLE}</style>\n'
        f'</head>\n<body>\n<article>\n{body}\n</article>\n</body>\n</html>\n'
    )
    return page.encode('utf-8')


def wish(db, doc):
    """Where the copy belongs: ``Projekte/<Projekt>/Titel.html`` or ``Dokumente/Titel.html``."""
    from myai.base.database import Project

    name = _named(doc.title, ending(doc))
    project = db.get(Project, doc.project_id) if doc.project_id else None
    if project is not None and project.owner == doc.owner:
        return (names.PROJECTS, names.folder(project.name), name)
    return (DOCUMENTS, name)


def _wanted(doc):
    """Whether ``doc`` has a copy in the folder: the device's account, not in the Papierkorb, not a PDF."""
    return (
        doc is not None
        and bool(doc.owner)
        and doc.owner == uploads.keeper()
        and doc.is_active is not False
        and ending(doc) is not None
    )


# ---------------------------------------------------------------- the store's hooks


def internal(ident):
    """The document's „copy in MyAI“: its rendering, made from the database (nothing to keep or drop)."""
    from myai.base.database import Document, SessionLocal

    with SessionLocal() as db:
        doc = db.get(Document, ident) if isinstance(ident, str) else None
        # Also in the Papierkorb: ``withdraw`` compares the folder's copy with it before taking it out.
        if doc is None or not doc.owner or doc.owner != uploads.keeper() or ending(doc) is None:
            return None
        data = render(doc)
    return store.Internal(
        hashlib.sha256(data).hexdigest(),
        read=lambda: data,
        put=lambda _data: None,
        drop=lambda: None,
        present=lambda: True,
        size=len(data),
    )


def plan(db):
    """Every document that has a copy in the folder: (owner, ident, wish)."""
    from myai.base.database import Document

    from sqlalchemy import inspect

    owner = uploads.keeper()
    if not owner or not inspect(db.get_bind()).has_table(Document.__tablename__):
        return []  # a profile without documents yet
    found = []
    for doc in db.query(Document).filter(Document.owner == owner, Document.is_active.isnot(False)):
        if ending(doc) is not None:
            found.append((owner, doc.id, wish(db, doc)))
    return found


# ---------------------------------------------------------------- writing after a save


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path):
    try:
        with open(path, 'rb') as reader:
            return reader.read(store.MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None


def _numbered_like(name, wanted):
    """Whether ``name`` is ``wanted`` or ``wanted`` with a number („Brief (2).html“)."""
    if names.same(name, wanted):
        return True
    stem, dot, end = wanted.rpartition('.')
    pattern = rf'{re.escape(stem)} \(\d+\)\.{re.escape(end)}' if dot and stem else rf'{re.escape(wanted)} \(\d+\)'
    return re.fullmatch(pattern, name, flags=re.IGNORECASE) is not None


def _same_place(relative, wanted):
    parts = relative.split('/')
    return (
        len(parts) == len(wanted)
        and all(names.same(one, other) for one, other in zip(parts[:-1], wanted[:-1]))
        and _numbered_like(parts[-1], wanted[-1])
    )


def aside_name(name, when):
    """„Brief.html“ changed on 14.12. → „Brief (geändert am 14.12.).html“."""
    stem, dot, end = name.rpartition('.')
    note = f'geändert am {when.day}.{when.month}.'
    return f'{stem} ({note}).{end}' if dot and stem else f'{name} ({note})'


def _put_aside(path):
    """The copy the person changed goes beside, under a free name; it is never written over."""
    when = datetime.fromtimestamp(path.stat().st_mtime)
    directory = path.parent
    target = names.free(aside_name(path.name, when), [entry.name for entry in os.scandir(directory)])
    os.rename(path, directory / target)
    log.info('Ablage: eine außen geänderte Lesekopie liegt jetzt daneben.')
    return target


def _write_over(folder, relative, data, sha256):
    """MyAI's own, unchanged copy at ``relative`` gets the new bytes: written beside (room, SHA-256 checked) and
    put in its place in one step."""
    parts = relative.split('/')
    hidden = (*parts[:-1], f'.myai-kopie-{uuid.uuid4().hex}')
    written = store.write_into(folder, hidden, data, sha256, reuse=False)
    try:
        os.replace(store.at(folder, written), store.at(folder, relative))
    finally:
        store.at(folder, written).unlink(missing_ok=True)


def follow(ident):
    """Bring the copy of one document to its state after a commit (on the Ablage worker)."""
    from myai.base.database import Document, SessionLocal

    folder = place.current().folder
    if folder is None:
        return
    with SessionLocal() as db:
        doc = db.get(Document, ident)
        wanted = _wanted(doc)
        if wanted:
            owner, wanted_at, data = doc.owner, wish(db, doc), render(doc)
        exists = doc is not None
    known = store.entry(KIND, ident)
    if not wanted:
        if known is not None:
            store.withdraw(KIND, ident) if exists else store.forget(KIND, ident)
        return
    if known is None or known['state'] == store.WARTET:
        store.file(KIND, ident, owner, wanted_at)
        return
    if place.status()[0] != place.REACHABLE:
        return
    path = store.at(folder, known['path'])
    current = _read(path) if known['state'] != store.FEHLT else None
    sha256 = _sha(data)
    if current is None:
        # Gone from the folder: the copy is written again (it is only a copy; MyAI keeps the document).
        store.release(KIND, ident)
        store.file(KIND, ident, owner, wanted_at)
        return
    found = _sha(current)
    in_place = _same_place(known['path'], wanted_at)
    if found == sha256 and in_place:
        if known['sha256'] != sha256 or known['state'] != store.DA:
            store.claim(KIND, ident, owner, known['path'], sha256)
        return
    if found != known['sha256'] and found != sha256:
        _put_aside(path)
        store.release(KIND, ident)
        store.file(KIND, ident, owner, wanted_at)
        return
    moved = tuple(known['path'].split('/')[:-1]) != tuple(wanted_at[:-1])
    if not in_place and moved and found == known['sha256'] and store.relocate(KIND, ident, wanted_at):
        # Into another folder (a project, a renamed project): the copy moves there, the emptied folder goes.
        known = store.entry(KIND, ident)
        path = store.at(folder, known['path'])
        in_place = _same_place(known['path'], wanted_at)
        if in_place and found == sha256:
            return
    if in_place:
        _write_over(folder, known['path'], data, sha256)
        store.claim(KIND, ident, owner, known['path'], sha256)
        return
    # Renamed: the new copy first, then MyAI's old one goes.
    relative = store.write_into(folder, wanted_at, data, sha256)
    if _sha(_read(path) or b'') == found:
        path.unlink(missing_ok=True)
    store.claim(KIND, ident, owner, relative, sha256)


def follow_many(identifiers):
    from myai.library import move

    # Saved while the folder changes: the copy follows once the move is through, at the new place (the move's own
    # list was made before this save).
    job = move.current() if move.running() else None
    if job is not None and job.thread is not None and job.thread is not threading.current_thread():
        job.thread.join()
    for ident in sorted(set(identifiers)):
        try:
            follow(ident)
        except OSError as error:
            log.warning('Ablage: die Lesekopie eines Dokuments bleibt beim alten Stand (%s).', type(error).__name__)


def follow_project(owner, project_names):
    """A project was renamed (``uploads.follow_project``): its documents' copies move to its new folder."""
    from myai.base.database import Document, LibraryFile, Project, SessionLocal

    found = set()
    with SessionLocal() as db:
        for name in project_names:
            prefix = f'{names.PROJECTS}/{names.folder(name)}/'
            found.update(
                ident
                for (ident,) in db.query(LibraryFile.ident).filter(
                    LibraryFile.kind == KIND, LibraryFile.owner == owner, LibraryFile.path.startswith(prefix)
                )
            )
            found.update(
                ident
                for (ident,) in db.query(Document.id)
                .join(Project, Project.id == Document.project_id)
                .filter(Project.owner == owner, Project.name == name, Document.owner == owner)
            )
    if found:
        store.later(follow_many, found)


# ---------------------------------------------------------------- changed outside (code copies)


def outside(ident):
    """A code copy the person changed outside MyAI: ``{'text', 'sha256', 'name'}``, else None."""
    known = store.entry(KIND, ident)
    folder = place.current().folder
    if known is None or known['state'] != store.DA or folder is None or place.status()[0] != place.REACHABLE:
        return None
    if known['path'].rsplit('.', 1)[-1] == 'html':
        return None
    path = store.at(folder, known['path'])
    try:
        info = path.stat()
        if info.st_size == known['size'] and info.st_mtime_ns == known['mtime_ns']:
            return None
        if info.st_size > MAX_OUTSIDE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    sha256 = _sha(data)
    if sha256 == known['sha256'] or sha256 == _now(ident):
        # The file is just what MyAI writes for the document now (a save on its way to the folder).
        return None
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    return {'text': text, 'sha256': sha256, 'name': path.name}


def _now(ident):
    """The SHA-256 of what the document's copy holds now, or None."""
    from myai.base.database import Document, SessionLocal

    with SessionLocal() as db:
        doc = db.get(Document, ident)
        return _sha(render(doc)) if _wanted(doc) else None


def outside_changed(identifiers):
    """Which of these documents have a code copy changed outside MyAI."""
    if place.current().folder is None:
        return set()
    return {ident for ident in identifiers if outside(ident) is not None}


def states(identifiers):
    """For the document list: ``{ident: {'in_folder': True, 'changed_outside': bool}}`` for copies in the folder."""
    if place.current().folder is None:
        return {}
    found = {}
    for ident in identifiers:
        known = store.entry(KIND, ident)
        if known is not None and known['state'] == store.DA:
            found[ident] = {'in_folder': True, 'changed_outside': outside(ident) is not None}
    return found


def located(ident):
    """The copy's path in the folder, or None („Im Ordner zeigen“)."""
    return store.locate(KIND, ident)


# ---------------------------------------------------------------- after every commit


def _quiet(listener):
    """A listener on every session of MyAI never breaks a commit: what fails is only logged."""

    def guarded(*args):
        try:
            listener(*args)
        except Exception:
            log.warning('Ablage: die Lesekopie eines Dokuments folgt nicht.', exc_info=True)

    return guarded


@_quiet
def _touched(session, _flush):
    from myai.base.database import Document

    found = {item.id for item in (*session.new, *session.dirty, *session.deleted) if isinstance(item, Document)}
    if found:
        session.info.setdefault(_SEEN, set()).update(found)


def _ids_in(clause):
    """The document ids a bulk statement names (``Document.id == x`` or ``Document.id.in_(…)``), or None."""
    from sqlalchemy.sql import operators, visitors

    from myai.base.database import Document

    column = Document.__table__.c.id
    found = set()
    for item in visitors.iterate(clause) if clause is not None else ():
        left = getattr(item, 'left', None)
        if left is None or not getattr(left, 'compare', None) or not left.compare(column):
            continue
        right = item.right
        if item.operator is operators.eq and hasattr(right, 'value'):
            found.add(right.value)
        elif item.operator is operators.in_op and hasattr(right, 'value') and isinstance(right.value, (list, tuple)):
            found.update(right.value)
    return found or None


@_quiet
def _bulk(state):
    from myai.base.database import Document

    if not (state.is_update or state.is_delete):
        return
    mapper = state.bind_mapper
    if mapper is None or mapper.class_ is not Document:
        return
    found = _ids_in(getattr(state.statement, 'whereclause', None))
    if found:
        state.session.info.setdefault(_SEEN, set()).update(str(item) for item in found)
    else:
        log.warning(
            'Ablage: ein Sammelbefehl an Dokumenten ohne Kennung; die Lesekopien folgen beim nächsten Speichern.'
        )


@_quiet
def _committed(session):
    found = session.info.pop(_SEEN, None)
    # Also while „Nur in MyAI“: a move to a folder may be under way (``follow`` looks at the place itself).
    if found:
        store.later(follow_many, found)


@_quiet
def _rolled_back(session):
    session.info.pop(_SEEN, None)


def connect(handler=None):
    """Once at start (``setup_document_routes``): documents hang into the Ablage and follow every commit."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    with _connect_lock:
        if handler is not None:
            _connected['handler'] = handler
        if _connected['done']:
            return
        store.register_kind(KIND, internal, plan=plan)
        uploads.also_follow_project(follow_project)
        event.listen(Session, 'after_flush', _touched)
        event.listen(Session, 'do_orm_execute', _bulk)
        event.listen(Session, 'after_commit', _committed)
        event.listen(Session, 'after_rollback', _rolled_back)
        _connected['done'] = True
