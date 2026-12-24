"""Owner-scoped project sources and bounded retrieval for the current turn."""

from __future__ import annotations

from io import BytesIO
import logging
from pathlib import Path
import re
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func

from myai.engine.text_decode import AmbiguousEncoding
from myai.base.atomic_io import read_file_bytes
from myai.base.database import ChatMessage, Document, Project, ProjectSource, Session, not_in_trash
from myai.base.attachment_refs import attachment_ref, normalize_ref, upload_display_name
from myai.engine.prompt_security import untrusted_context_message

MAX_SOURCES = 24
MAX_SOURCE_CHARS = 60_000
MAX_SOURCE_BYTES = 4 * 1024 * 1024
MAX_CONTEXT_CHARS = 7500
MAX_FILED_DOCUMENTS = 40
# A picture of a Vorhaben (Auftritte, Paket 16b) is a file without text: nothing of it ever goes to the model. Pictures
# do not count among the ``MAX_SOURCES`` files; they have their own limit (the add-on's limit of ads).
MAX_PICTURES = 60
IMAGE_MIMES = frozenset({'image/png', 'image/jpeg', 'image/gif', 'image/webp'})
_SOURCE_FIELDS = {'id', 'kind', 'reference', 'title', 'content', 'attachment', 'truncated'}
_WORD = re.compile(r'[^\W_]{3,}', re.UNICODE)
_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}\Z')
_COMMON = frozenset(
    'bitte kannst können möchte mach mache einen eine einer einem eines oder und was wie wer wann warum wo welche welchen welcher welches steht stehen zeige sag mir alle vorherigen früheren chats projekt datei dokument together could would should please about tell what does for from the and are that this with where when show file document project chats'.split()
)
_PROJECT_OVERVIEW = re.compile(
    r'\b(?:projektquellen|projektdateien|projektunterlagen|project sources|project files)\b', re.IGNORECASE
)


def get_project(db, owner, project_id):
    project = db.query(Project).filter_by(id=project_id, owner=owner).one_or_none()
    if project is None:
        raise HTTPException(404, 'Projekt nicht gefunden.')
    return project


def normalize_source(row):
    if not isinstance(row, dict) or set(row) != _SOURCE_FIELDS:
        raise ValueError('Ungültige Projektquelle.')
    if row['kind'] not in ('file', 'document', 'answer'):
        raise ValueError('Unbekannte Projektquelle.')
    for name in ('id', 'reference'):
        if not isinstance(row[name], str) or not _ID.fullmatch(row[name]) or row[name] in ('.', '..'):
            raise ValueError('Ungültige Quellenkennung.')
    title, content = row['title'], row['content']
    if not isinstance(title, str) or not 0 < len(title) <= 255 or any(ord(char) < 32 for char in title):
        raise ValueError('Ungültiger Quellentitel.')
    if not isinstance(content, str) or len(content) > MAX_SOURCE_CHARS or type(row['truncated']) is not bool:
        raise ValueError('Ungültiger Quelltext.')
    title.encode('utf-8')
    content.encode('utf-8')
    if row['kind'] == 'file':
        ref = normalize_ref(row['attachment'])
        if ref['attachment_id'] != row['reference'] or ref['size'] > MAX_SOURCE_BYTES:
            raise ValueError('Ungültiger Projektanhang.')
    elif row['attachment'] is not None or (row['kind'] == 'document' and (content or row['truncated'])):
        raise ValueError('Ungültige Dokumentreferenz.')
    if is_picture(row):
        if content or row['truncated']:
            raise ValueError('Ein Bild hat keinen Text.')
    elif row['kind'] != 'document' and not content.strip():
        raise ValueError('Die Quelle enthält keinen lesbaren Text.')
    return dict(row)


def is_picture(row):
    """Whether the source (a row or a record) is a picture kept as a file of the Vorhaben."""
    attachment = row['attachment'] if isinstance(row, dict) else row.attachment
    kind = row['kind'] if isinstance(row, dict) else row.kind
    return kind == 'file' and isinstance(attachment, dict) and attachment.get('mime') in IMAGE_MIMES


def normalize_sources(rows):
    if not isinstance(rows, list) or len(rows) > MAX_SOURCES + MAX_PICTURES:
        raise ValueError('Zu viele Projektquellen.')
    clean = [normalize_source(row) for row in rows]
    pictures = sum(1 for row in clean if is_picture(row))
    if pictures > MAX_PICTURES or len(clean) - pictures > MAX_SOURCES:
        raise ValueError('Zu viele Projektquellen.')
    if len({row['id'] for row in clean}) != len(clean) or len(
        {(row['kind'], row['reference']) for row in clean}
    ) != len(clean):
        raise ValueError('Doppelte Projektquelle.')
    return sorted(clean, key=lambda row: row['id'])


def source_values(source):
    return {key: getattr(source, key) for key in sorted(_SOURCE_FIELDS)}


def sources_for(db, project_id):
    return db.query(ProjectSource).filter_by(project_id=project_id).order_by(ProjectSource.id)


def public_source(source, document=None):
    return {
        'id': source.id,
        'kind': source.kind,
        'title': document.title if document else source.title,
        'href': f'/api/upload/{source.reference}'
        if source.kind == 'file'
        else (f'#document-{source.reference}' if source.kind == 'document' and document else None),
        'available': source.kind != 'document' or document is not None,
        'truncated': source.truncated,
    }


def owned_documents(db, owner, identifiers):
    return {
        doc.id: doc
        for doc in db.query(Document)
        .filter(Document.owner == owner, Document.id.in_(identifiers), Document.archived.is_not(True))
        .all()
    }


def file_values(handler, owner, identifier, pictures=False):
    """The values of an upload as a file of a project. ``pictures`` (only a Vorhaben of an add-on, only the way the add-on
    stores a picture, ``host.storeImage``): the upload must be a picture (PNG, JPEG, WebP, GIF) by its bytes and is
    kept as a file without text. Otherwise only text, PDF and Office files are taken; a photo is refused."""
    from myai.context_sources import classify_chat_attachment
    from myai.engine.markitdown_runtime import extract_chat_office

    info = (
        handler.reserve_upload(identifier, owner=owner, allow_admin=False)
        if handler and handler.validate_upload_id(identifier)
        else None
    )
    if not info or not info.get('path') or info.get('owner') != owner or not handler._inside_upload_dir(info['path']):
        raise HTTPException(404, 'Datei nicht gefunden.')
    try:
        ref = normalize_ref({**attachment_ref(info), 'name': upload_display_name(info)})
        if ref['size'] > MAX_SOURCE_BYTES:
            raise HTTPException(413, 'Projektdateien dürfen höchstens 4 MB groß sein.')
        kind = classify_chat_attachment(ref['name'], ref['mime'])
        if pictures:
            return _picture_values(info, ref)
        if kind == 'image':
            raise HTTPException(415, 'Fotos lassen sich hier nicht ablegen. Nimm eine PDF-, Office- oder Textdatei.')
        if kind not in ('text', 'pdf', 'office'):
            raise HTTPException(415, 'Für Projektquellen bitte PDF, moderne Office-Dateien oder Textdateien verwenden.')
        data = read_file_bytes(info['path'], limit=MAX_SOURCE_BYTES)
        if kind == 'office':
            content, truncated = extract_chat_office(data, Path(ref['name']).suffix.lower(), MAX_SOURCE_CHARS)
        elif kind == 'pdf':
            from pypdf import PdfReader

            reader = PdfReader(BytesIO(data))
            if len(reader.pages) > 80:
                raise HTTPException(413, 'Projekt-PDFs dürfen höchstens 80 Seiten haben.')
            pages, remaining = [], MAX_SOURCE_CHARS + 1
            for index, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or '').strip()
                if text:
                    entry = f'Seite {index}\n{text}'[:remaining]
                    pages.append(entry)
                    remaining -= len(entry) + 2
                    if remaining <= 0:
                        break
            content = '\n\n'.join(pages)
            truncated = remaining <= 0
        elif ref['name'].lower().endswith('.csv'):
            from myai.engine.csv_reader import decode_csv

            content = decode_csv(data)
            truncated = len(content) > MAX_SOURCE_CHARS
        else:
            from charset_normalizer import from_bytes

            best = from_bytes(data).best()
            content = data.decode('utf-8', errors='replace') if best is None else str(best)
            truncated = len(content) > MAX_SOURCE_CHARS
    except AmbiguousEncoding as error:
        raise HTTPException(422, str(error)) from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, 'Der Text dieser Projektdatei konnte nicht gelesen werden.') from None
    return {'title': ref['name'], 'content': content[:MAX_SOURCE_CHARS], 'attachment': ref, 'truncated': truncated}


def _picture_values(info, ref):
    """A picture as a file of a Vorhaben: judged by its bytes (type and a readable picture), never by name."""
    from myai.image_clean import ImageError, clean_image, sniff

    data = read_file_bytes(info['path'], limit=MAX_SOURCE_BYTES)
    if sniff(data) not in IMAGE_MIMES or sniff(data) != ref['mime']:
        raise HTTPException(415, 'Das ist kein Bild (PNG, JPEG, WebP oder GIF).')
    try:
        clean_image(data)
    except ImageError as error:
        raise HTTPException(415, str(error)) from None
    return {'title': ref['name'], 'content': '', 'attachment': ref, 'truncated': False}


def release_file(handler, owner, identifier):
    """After „Aus dem Projekt entfernen“: the upload may be tidied away later, never while it can come back.

    The file is marked as used now, then noted for ``chat_delete.tidy``. That looks at it only once
    ``RECENT_USE`` (a day) is over, far beyond the message with „Rückgängig“, and keeps it if
    anything still names it (a chat, a backup, the project again). „Rückgängig“ adds the source
    anew; reserving the file for it takes the note away. Whatever fails here keeps the file.
    """
    if handler is None or not handler.validate_upload_id(identifier):
        return False
    file_changed(handler, owner, identifier)
    try:
        if not handler.reserve_upload(identifier, owner=owner, allow_admin=False):
            return False
        return handler.note_released(identifier, owner=owner)
    except Exception:
        logging.getLogger(__name__).warning('Eine entfernte Projektdatei bleibt liegen.', exc_info=True)
        return False


def file_changed(handler, owner, identifier):
    """Ablage: the file joined or left a project; it goes where it belongs in the MyAI-Ordner now."""
    library = getattr(handler, 'library', None)
    if library is not None:
        library.changed(owner, [identifier], gone=True)


def file_sources(db, owner, identifier):
    """Ablage: the projects of this person that hold the upload as a file, oldest first: [(project, source)]."""
    return (
        db.query(Project, ProjectSource)
        .join(ProjectSource, ProjectSource.project_id == Project.id)
        .filter(Project.owner == owner, ProjectSource.kind == 'file', ProjectSource.reference == identifier)
        .order_by(Project.created_at, ProjectSource.id)
        .all()
    )


def _file_fields(source):
    return {
        'title': source.title,
        'content': source.content,
        'attachment': dict(source.attachment or {}),
        'truncated': source.truncated,
    }


def rename_file(source, name):
    """Ablage: the person renamed the file in the MyAI-Ordner; the project shows the new name."""
    name = name[:255]
    source.title = name
    source.attachment = {**dict(source.attachment or {}), 'name': name}


def take_version(source, identifier, values):
    """Ablage: the person changed the file in the MyAI-Ordner; it is a new file (``identifier``, read anew with
    ``file_values``) in the same place of the project. The one before stays as its earlier version."""
    from sqlalchemy.orm import object_session

    db = object_session(source)
    if db is not None and source.reference != identifier:
        note_version(db, source.project_id, source.id, source.reference, now=identifier)
    source.reference = identifier
    source.title = values['title']
    source.content = values['content']
    source.attachment = values['attachment']
    source.truncated = values['truncated']


def note_version(db, project_id, source_id, upload, *, now=None, at=None):
    """``upload`` is the earlier version of the source ``source_id`` (``ProjectFileVersion``); ``now`` the source's
    file from now on (default: what it names). Only the newest earlier version is kept: the one it replaces goes
    (``release_versions``)."""
    import time

    from myai.base.database import ProjectFileVersion

    if now is None:
        now = db.query(ProjectSource.reference).filter_by(id=source_id).scalar()
    release_versions(db, project_id, source_id=source_id, but=upload, keep={now})
    if upload == now:
        return
    at = time.time_ns() // 1000 if at is None else at
    found = db.get(ProjectFileVersion, (source_id, upload))
    if found is None:
        db.add(ProjectFileVersion(source_id=source_id, upload=upload, project_id=project_id, at=at))
    else:
        found.at = at


def release_versions(db, project_id, *, source_id=None, but=None, keep=()):
    """The earlier versions of the project (of one source, all ``but`` one) go: after the commit their files are
    released like a file taken out of the project (``release_file``), except what still is a project's file
    (``keep``). Called before a source or the project goes; their versions would go with them unreleased."""
    from myai.base.database import ProjectFileVersion

    rows = db.query(ProjectFileVersion).filter(ProjectFileVersion.project_id == project_id)
    if source_id is not None:
        rows = rows.filter(ProjectFileVersion.source_id == source_id)
    if but is not None:
        rows = rows.filter(ProjectFileVersion.upload != but)
    gone = set()
    for row in rows.all():
        gone.add(row.upload)
        db.delete(row)
    _release_later(db, project_id, gone, keep)


def _release_later(db, project_id, uploads, keep=()):
    gone = set(uploads) - set(keep)
    owner = db.query(Project.owner).filter_by(id=project_id).scalar()
    if not gone or not owner:
        return
    from sqlalchemy import event

    from myai.engine.tool_utils import get_upload_handler

    def release(_session):
        for upload in sorted(gone):
            release_file(get_upload_handler(), owner, upload)

    event.listen(db, 'after_commit', release, once=True)


def versions(db, project_id):
    """{source id: [earlier uploads, newest first]} of a project's files."""
    from myai.base.database import ProjectFileVersion

    found = {}
    rows = db.query(ProjectFileVersion).filter_by(project_id=project_id).order_by(ProjectFileVersion.at.desc())
    for row in rows:
        found.setdefault(row.source_id, []).append(row.upload)
    return found


def version_rows(db, project_id):
    """The earlier versions of a project's files as they are stored: [(source id, upload, at)]."""
    from myai.base.database import ProjectFileVersion

    return [
        (row.source_id, row.upload, row.at) for row in db.query(ProjectFileVersion).filter_by(project_id=project_id)
    ]


def keep_versions(db, project_id, before, changed):
    """After a project's sources were written anew (the device sync): the earlier versions (``before``, from
    ``version_rows``) stay with their sources; a source whose file changed (``changed``: {id: (old, new)}) gets its
    old file as the earlier version. One whose source went is released (``release_versions``)."""
    from myai.base.database import ProjectFileVersion

    present = {row.id: row.reference for row in db.query(ProjectSource).filter_by(project_id=project_id)}
    for source_id, upload, at in before:
        if present.get(source_id) not in (None, upload) and db.get(ProjectFileVersion, (source_id, upload)) is None:
            db.add(ProjectFileVersion(source_id=source_id, upload=upload, project_id=project_id, at=at))
    db.flush()
    for source_id, (old, new) in changed.items():
        if present.get(source_id) == new:
            note_version(db, project_id, source_id, old, now=new)
    gone = {upload for source_id, upload, _ in before if source_id not in present}
    if gone:
        _release_later(db, project_id, gone, keep=set(present.values()))


def move_file(db, source, target, folder_id=None):
    """Ablage: the person moved the file into another project's folder. The same file, now in ``target`` (in
    ``folder_id``); returns the new source. The old one goes, with its place among the old project's folders."""
    from myai import project_workspace as shelf

    old = db.get(Project, source.project_id)
    fields = _file_fields(source)
    reference = source.reference
    earlier = versions(db, source.project_id).get(source.id, [])
    if old is not None and shelf.folder_of(old, source.id):
        shelf.forget(old, source.id)
    db.delete(source)
    db.flush()
    row = add_source(db, target, 'file', reference, fields)
    db.flush()
    for upload in reversed(earlier):
        note_version(db, target.id, row.id, upload)
    if folder_id:
        shelf.place(target, row.id, folder_id, present={row.id})
    db.flush()
    return row


def add_source(db, project, kind, reference, values):
    existing = sources_for(db, project.id).filter_by(kind=kind, reference=reference).one_or_none()
    if existing:
        return existing
    picture = is_picture({'kind': kind, 'attachment': (values or {}).get('attachment')})
    held = sum(1 for row in sources_for(db, project.id) if is_picture(row) == picture)
    if picture and held >= MAX_PICTURES:
        raise HTTPException(
            409,
            f'In einem Vorhaben haben bis zu {MAX_PICTURES} Bilder Platz. Nimm erst eines weg, das du nicht mehr brauchst.',
        )
    if not picture and held >= MAX_SOURCES:
        raise HTTPException(
            409,
            f'In einem Projekt haben bis zu {MAX_SOURCES} hochgeladene Dateien, gemerkte Antworten und Dokumente '
            'unter „Immer dabei“ zusammen Platz. Entferne zuerst etwas, das du nicht mehr brauchst.',
        )
    try:
        row = normalize_source(
            {
                'id': str(uuid4()),
                'kind': kind,
                'reference': reference,
                'content': '',
                'attachment': None,
                'truncated': False,
                **values,
            }
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    source = ProjectSource(project_id=project.id, **row)
    db.add(source)
    db.flush()
    return source


def _terms(text):
    return set(_WORD.findall(text.casefold())) - _COMMON


def project_context(db, project, owner, session_id, question, history, skip=()):
    """Find matching excerpts without expanding the shared conversation history.

    ``skip``: sources that already go along whole (myai.project_sheet.always_messages).
    """
    terms = _terms(question)
    overview = _PROJECT_OVERVIEW.search(question) is not None
    if not terms and not overview:
        return [], []
    rows = sources_for(db, project.id).all()
    documents = owned_documents(db, owner, [row.reference for row in rows if row.kind == 'document'])
    candidates = []

    def consider(title, content, identifier, link='', truncated=False, weight=0):
        if not content:
            return
        title_terms = _terms(title)
        title_score = 2 * len(terms & title_terms)
        title_score += sum(
            1 for term in terms - title_terms if len(term) >= 5 and any(term in keyword for keyword in title_terms)
        )
        for offset in range(0, min(len(content), MAX_SOURCE_CHARS), 1200):
            span = content[max(0, offset - 160) : offset + 1200]
            body_score = len(terms & _terms(span))
            if not (body_score or ((title_score or (overview and weight)) and offset == 0)):
                continue
            cropped = truncated or offset > 0 or offset + 1200 < len(content)
            candidates.append((body_score + title_score + weight, title, identifier, offset, link, span, cropped))

    for row in rows:
        if row.id in skip or (row.kind == 'document' and row.reference not in documents):
            continue
        doc = documents.get(row.reference) if row.kind == 'document' else None
        title = doc.title if doc else row.title
        content = doc.current_content if doc else row.content
        link = public_source(row, doc)['href'] or ''
        consider(title, content, row.id, link, row.truncated, weight=1)

    # O1: a chat of the project knows the documents and notes filed in it as well, not only its sources.
    linked = [row.reference for row in rows if row.kind == 'document']
    filed = (
        db.query(Document)
        .filter(
            Document.owner == owner,
            Document.project_id == project.id,
            Document.is_active.is_(True),
            Document.archived.is_not(True),
            Document.id.not_in(linked),
        )
        .order_by(Document.updated_at.desc(), Document.id)
        .limit(MAX_FILED_DOCUMENTS)
        .all()
    )
    for doc in filed:
        consider(doc.title or 'Ohne Titel', doc.current_content or '', doc.id, f'#document-{doc.id}', weight=1)

    if history:
        from myai.about_me import quiet_chats

        archived = Session.archived.is_not(True)
        recent = (
            db.query(ChatMessage.id, Session.name, func.substr(ChatMessage.content, 1, 5000))
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(
                Session.owner == owner,
                Session.folder == project.name,
                archived,
                not_in_trash(Session.id),
                Session.id != (session_id or ''),
                # N1 f: a chat with „Nichts über mich mitgeben“ is no source for another chat.
                Session.id.not_in(quiet_chats(owner)),
                ChatMessage.role == 'user',
                ~Session.name.like('SFT trace batch%'),
                ~func.trim(Session.name, ' \t\n\r\u00a0\u2003').in_(('Nobody', 'Incognito')),
            )
            .order_by(ChatMessage.timestamp.desc(), ChatMessage.id)
            .limit(60)
            .all()
        )
        for identifier, name, content in recent:
            consider(f'Projektchat – {name}', content, identifier)

    candidates.sort(key=lambda item: (-item[0], item[1].casefold(), item[2], item[3]))
    messages, receipts, selected = [], [], set()
    budget = MAX_CONTEXT_CHARS
    for _, title, identifier, offset, link, text, truncated in candidates:
        if identifier in selected:
            continue
        prefix = f'{title}\n{link}\n' if link else f'{title}\n'
        available = budget - len(prefix)
        truncated = truncated or len(text) > available
        text = text[:available]
        if not text:
            break
        messages.append(untrusted_context_message('Projektquelle', prefix + text))
        receipts.append({'type': 'project_source', 'id': identifier, 'name': title[:255], 'truncated': truncated})
        budget -= len(prefix) + len(text)
        selected.add(identifier)
        if budget < 300 or len(selected) >= 5:
            break
    return messages, receipts
