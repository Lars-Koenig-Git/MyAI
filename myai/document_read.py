"""Owner-scoped library operations for the restricted assistant."""

import json
import re

from sqlalchemy import or_
from myai.base.database import Document, Session, SessionLocal
from myai.context_usage import reading_chars
from myai.api.document_helpers import add_document, document_revision
from myai.engine.tool_utils import get_upload_handler
from myai.engine.upload_handler import extract_internal_upload_ids, reserve_upload_references

SCHEMA = {
    "type": "function",
    "function": {
        "name": "manage_documents",
        "description": (
            "The user's documents: find, read, create a new one, or propose a change the user reviews in the editor. "
            "Fields per action: search: query. read: document_id, optional offset, query, revision. read_many: documents. "
            "create: title, content. propose: document_id, revision, find, replacement. No other fields."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "read", "read_many", "create", "propose"],
                },
                "query": {
                    "type": "string",
                    "description": "For search: words in titles or text. For read: a literal phrase to locate within this document.",
                },
                "document_id": {"type": "string"},
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Character offset. With a query, start looking for matches at this offset.",
                },
                "documents": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "description": "For read_many: read up to five known documents in one call. Continue only unfinished documents using their next_offset and revision.",
                    "items": {
                        "type": "object",
                        "required": ["document_id"],
                        "additionalProperties": False,
                        "properties": {
                            "document_id": {"type": "string"},
                            "offset": {"type": "integer", "minimum": 0},
                            "revision": {"type": "string"},
                        },
                    },
                },
                "title": {"type": "string", "description": "Document title to create"},
                "content": {"type": "string", "description": "Markdown body to create"},
                "revision": {
                    "type": "string",
                    "description": (
                        "Exact revision from the selected document context or a read. Required for propose. "
                        "For read optional: with it, a document edited in the meantime is reported instead of read."
                    ),
                },
                "find": {
                    "type": "string",
                    "description": "Unique exact text to replace. Include surrounding text if necessary.",
                },
                "replacement": {
                    "type": "string",
                    "description": "For propose: replacement text, with source links when relevant.",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


# Only for automations and jobs, where nobody sits at the screen: the order itself must ask for the document.
_CREATE = re.compile(
    r"\b(?:erstell\w*|mach\w*|schreib\w*|entwirf\w*|notier\w*|anlegen|leg\w*|create|make|write|draft|save|take)\b", re.I
)
_TEXT = re.compile(
    r"\b(?:notiz\w*|notier\w*|dokument\w*|entwurf|text|bericht|artikel|\w*plan|projektbeschreibung|"
    r"protokoll|brief|notes?|documents?|draft|report|article|word(?:datei|dokument)?|docx|pdf(?:datei|dokument)?)\b",
    re.I,
)
_EDIT = re.compile(
    r"\b(?:änder\w*|ergänz\w*|bearbeit\w*|überarbeit\w*|aktualisier\w*|kürz\w*|erweiter\w*|füg\w*|ersetz\w*|update|edit|add|replace|revise|rewrite|shorten|extend|append)\b",
    re.I,
)
_READ_ALL = re.compile(
    r"^\s*(?:(?:please )?read (?:them all|all(?: (?:of )?them)?)|(?:bitte )?lies (?:sie )?alle)"
    r"(?=\s*(?:[,.!?]|$|and\b|und\b))",
    re.I,
)
_DOCUMENT_LINK = re.compile(
    r"\]\((?:https?://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?/)?#document-([\w-]{1,200})\)", re.ASCII
)


def offered_documents(message, previous):
    """Resolve an explicit 'read all' against the immediately preceding reply."""
    if previous.get('role') != 'assistant' or not _READ_ALL.match(message):
        return []
    identifiers = list(dict.fromkeys(_DOCUMENT_LINK.findall(previous.get('content') or '')))
    return identifiers if 2 <= len(identifiers) <= 5 else []


_MOST_OFFSET = 10000000
# Per action: the fields it needs and the fields it may also carry; anything else is refused with its name.
_FIELDS = {
    'search': (('query',), ()),
    'read': (('document_id',), ('offset', 'query', 'revision')),
    'read_many': (('documents',), ()),
    'create': (('title', 'content'), ()),
    'propose': (('document_id', 'revision', 'find', 'replacement'), ()),
}
_ITEM_FIELDS = (('document_id',), ('offset', 'revision'))
_TEXT_LIMITS = {
    'query': 200,
    'document_id': 200,
    'revision': 64,
    'title': 180,
    'content': 100000,
    'find': 12000,
}


def _bounded(value, length):
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= length


def _value_problem(field, value):
    """What is wrong with one field's value, or None."""
    if field == 'offset':
        ok = type(value) is int and 0 <= value <= _MOST_OFFSET
        return None if ok else f'„offset“ muss eine ganze Zahl von 0 bis {_MOST_OFFSET} sein.'
    if field == 'replacement':
        return (
            None
            if isinstance(value, str) and len(value) <= 18000
            else '„replacement“ muss ein Text bis 18000 Zeichen sein.'
        )
    return (
        None
        if _bounded(value, _TEXT_LIMITS[field])
        else f'„{field}“ muss ein nichtleerer Text bis {_TEXT_LIMITS[field]} Zeichen sein.'
    )


def _fields_problem(args, required, optional, where=''):
    unknown = sorted(set(args) - set(required) - set(optional))
    if unknown:
        names = ', '.join(key for key in unknown[:3] if re.fullmatch(r'[a-zA-Z_]{1,32}', key))
        return f'{where}Unbekannte Felder: {names}.' if names else f'{where}Bitte nur die erlaubten Felder verwenden.'
    missing = [field for field in required if field not in args]
    if missing:
        return f'{where}Es fehlt: {", ".join(missing)}.'
    for field in (*required, *optional):
        if field in args and field not in ('action', 'documents') and (problem := _value_problem(field, args[field])):
            return where + problem
    return None


def _documents_problem(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 5:
        return '„documents“ muss eine Liste mit 1 bis 5 Einträgen sein.'
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict):
            return f'documents[{number}] muss ein Objekt mit „document_id“ sein.'
        if problem := _fields_problem(item, *_ITEM_FIELDS, where=f'documents[{number}]: '):
            return problem
    if len({item['document_id'] for item in items}) != len(items):
        return 'Jedes Dokument darf in „documents“ nur einmal stehen.'
    return None


def request_problem(args):
    """Why a request cannot be run, in words that show the model how to correct it; None when it is valid."""
    if not isinstance(args, dict):
        return 'Die Eingabe muss ein JSON-Objekt mit „action“ sein.'
    action = args.get('action')
    if not isinstance(action, str) or action not in _FIELDS:
        return f'„action“ muss eines von {", ".join(_FIELDS)} sein.'
    required, optional = _FIELDS[action]
    problem = _fields_problem(args, ('action', *required), optional)
    if problem is None and action == 'read_many':
        problem = _documents_problem(args['documents'])
    if problem is None:
        return None
    allowed = ', '.join([*required, *(f'{field} (optional)' for field in optional)])
    if action in ('create', 'propose'):
        return f'{problem} Für {action}: {allowed}. Es wurde nichts geändert.'
    return f'{problem} Für {action}: {allowed}.'


def repeats_prefetched_pages(content, prefetched):
    """A repeated first page is already present as a source, with or without its revision."""
    try:
        args = json.loads(content)
    except ValueError:
        return False
    if not isinstance(args, dict) or args.get('action') != 'read_many' or set(args) != {'action', 'documents'}:
        return False
    items = args['documents']
    if not isinstance(items, list) or not 1 <= len(items) <= 5:
        return False
    return all(
        isinstance(item, dict)
        and _fields_problem(item, *_ITEM_FIELDS) is None
        and item.get('offset', 0) == 0
        and item['document_id'] in prefetched
        and item.get('revision', prefetched[item['document_id']]) == prefetched[item['document_id']]
        for item in items
    )


def _read_result(document, content, offset, length, revision):
    end = min(offset + length, len(content))
    return {
        'id': document.id,
        'title': (document.title or '')[:100],
        'content': content[offset:end],
        'revision': revision,
        'offset': offset,
        'next_offset': end if end < len(content) else None,
        'total_chars': len(content),
        'truncated': offset > 0 or end < len(content),
    }


def _read_many(query, requested):
    ids = [item['document_id'] for item in requested]
    rows = {document.id: document for document in query.filter(Document.id.in_(ids)).all()}
    documents = []
    piece = reading_chars()
    allowance = min(piece, max(30000, 2 * piece) // len(ids))
    for item in requested:
        document_id = item['document_id']
        document = rows.get(document_id)
        if document is None:
            documents.append({'id': document_id, 'status': 'not_found'})
            continue
        revision = document_revision(document)
        if item.get('revision', revision) != revision:
            documents.append({'id': document_id, 'status': 'revision_changed'})
            continue
        documents.append(
            _read_result(document, document.current_content or '', item.get('offset', 0), allowance, revision)
        )
    return documents


def requests_edit(message):
    return bool(_EDIT.search(message))


def requests_create(message):
    return bool(_CREATE.search(message) and _TEXT.search(message))


def _create(db, owner, session_id, title, content):
    if reserve_upload_references(get_upload_handler(), owner, content):
        return 'manage_documents', {'error': 'Ein verlinkter Anhang ist nicht verfügbar.', 'exit_code': 1}
    doc = add_document(
        db,
        owner=owner,
        session_id=session_id,
        title=title.strip(),
        content=content,
        language='markdown',
        source='ai',
    )
    db.commit()
    # Logged with undo (A1); the undo removes it softly like the library does.
    from myai.action_log import document_created

    log, line = document_created(owner, doc.id, doc.title, document_revision(doc))
    result = {'id': doc.id, 'title': doc.title, 'created': True, 'protocol': line}
    return 'manage_documents', {
        'output': json.dumps(result, ensure_ascii=False),
        'document_id': doc.id,
        'document_created': True,
        'exit_code': 0,
        **({'myai_log': log} if log else {}),
    }


def create(owner, session_id, title, content):
    """A new document the person allowed on the card (U5 B), checked again like in the chat."""
    from myai.document_permissions import documents_allowed

    if not isinstance(owner, str) or not owner or not documents_allowed(owner):
        return 'manage_documents', {'error': 'Dokumentzugriff ist nicht erlaubt.', 'exit_code': 1}
    db = SessionLocal()
    try:
        if not session_id or not db.query(Session.id).filter_by(id=session_id, owner=owner).first():
            return 'manage_documents', {
                'error': 'Das Gespräch zu diesem Dokument gibt es nicht mehr.',
                'exit_code': 1,
            }
        return _create(db, owner, session_id, title, content)
    finally:
        db.close()


def execute(block, owner=None, *, session_id=None, user_message=""):
    def fail(message):
        return 'manage_documents', {'error': message, 'exit_code': 1}

    if not isinstance(owner, str) or not owner:
        return fail('Dokumentzugriff benötigt einen Besitzer.')
    from myai.document_permissions import documents_allowed
    from myai.permission_ask import _background

    if not documents_allowed(owner):
        return fail('Dokumentzugriff ist nicht erlaubt.')
    try:
        args = json.loads(block.content)
    except (ValueError, TypeError):
        return fail(
            'Ungültige Dokumentaktion: Die Eingabe ist kein gültiges JSON-Objekt mit „action“. Es wurde nichts geändert.'
        )
    if problem := request_problem(args):
        return fail(f'Ungültige Dokumentaktion: {problem}')
    action = args['action']
    asked = {'create': requests_create, 'propose': requests_edit}.get(action)
    from myai.agent_work_context import from_chat_job

    from myai.agent_work_context import current

    if (current.get() or {}).get('goal_by_model'):
        user_message = ''  # the model's words are not the person's order
    # A job from a chat creates only by card (needs_asking); a suggestion is stored at once, so it must be asked for.
    if asked and _background() and not (from_chat_job() and action == 'create') and not asked(user_message):
        return fail('In einer Automation oder einem Auftrag geht das nur, wenn der Auftrag es ausdrücklich verlangt.')
    db = SessionLocal()
    try:
        q = db.query(Document).filter(
            Document.owner == owner,
            Document.is_active.is_(True),
            or_(Document.archived.is_(False), Document.archived.is_(None)),
        )
        if action == 'create':
            if not session_id or not db.query(Session.id).filter_by(id=session_id, owner=owner).first():
                return fail('Dieses Gespräch konnte dem Dokument nicht zugeordnet werden.')
            from myai.permission_ask import needs_asking, refused, stage_document

            # U5 B: the first new document waits for „Darf ich …?“; „nur lesen“ creates nothing.
            if needs_asking(owner, 'documents'):
                return 'manage_documents', stage_document(owner, session_id, args['title'], args['content'])
            if (blocked := refused(owner, 'documents')) is not None:
                return 'manage_documents', blocked
            return _create(db, owner, session_id, args['title'], args['content'])
        if action == 'search':
            words = args['query'].split()
            for word in words:
                # Treat wildcard characters literally, not as a broad query.
                word = word.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                term = '%' + word + '%'
                q = q.filter(
                    or_(Document.title.ilike(term, escape='\\'), Document.current_content.ilike(term, escape='\\'))
                )
            rows = q.order_by(Document.updated_at.desc(), Document.id).limit(6).all()
            preview_pattern = re.compile('|'.join(map(re.escape, words)), re.IGNORECASE)
            documents = []
            for d in rows[:5]:
                content = d.current_content or ''
                match = preview_pattern.search(content)
                start = max(0, match.start() - 40) if match else 0
                documents.append(
                    {
                        'id': d.id,
                        'title': (d.title or '')[:100],
                        'link': '#document-' + d.id,
                        'preview': content[start : start + 240],
                        'preview_offset': start,
                    }
                )
            result = {'documents': documents, 'truncated': len(rows) > 5}
        elif action == 'read_many':
            documents = _read_many(q, args['documents'])
            count = sum('content' in document for document in documents)
            display = (
                f'Abschnitte aus {count} von {len(documents)} Dokumenten gelesen.'
                if any(document.get('next_offset') is not None for document in documents)
                else f'{count} von {len(documents)} Dokumenten gelesen.'
            )
            return 'manage_documents', {
                'output': json.dumps({'documents': documents}, ensure_ascii=False),
                'display_output': display,
                'exit_code': 0,
            }
        elif action == 'read':
            d = q.filter(Document.id == args['document_id']).first()
            if not d:
                return fail('Dokument nicht gefunden.')
            revision = document_revision(d)
            if args.get('revision', revision) != revision:
                return fail('Das Dokument wurde inzwischen geändert. Lies es ohne „revision“ neu, ab Anfang.')
            content = d.current_content or ''
            offset = args.get('offset', 0)
            query = args.get('query')
            match_data = {}
            if query:
                pattern = re.compile(re.escape(query.strip()), re.IGNORECASE)
                match = pattern.search(content, offset) if offset < len(content) else None
                if not match:
                    return 'manage_documents', {
                        'output': json.dumps({'id': d.id, 'match_found': False}),
                        'display_output': 'Suchtext im Dokument nicht gefunden.',
                        'exit_code': 0,
                    }
                later_match = pattern.search(content, match.end())
                match_data = {
                    'match_found': True,
                    'match_offset': match.start(),
                    'next_match_offset': later_match.start() if later_match else None,
                }
                offset = max(0, match.start() - 500)
            result = {**_read_result(d, content, offset, reading_chars(), revision), **match_data}
            return 'manage_documents', {
                'output': json.dumps(result, ensure_ascii=False),
                'display_output': 'Dokumentabschnitt gelesen.' if result['truncated'] else 'Dokument gelesen.',
                'exit_code': 0,
            }
        else:
            from myai.document_collaboration import _editable_document, store_proposal

            d = _editable_document(db, args['document_id'], owner)
            if document_revision(d) != args['revision']:
                return fail('Das Dokument wurde inzwischen geändert. Lies die aktuelle Fassung.')
            original, replacement = args['find'], args['replacement']
            content = d.current_content or ''
            position = content.find(original)
            if position == -1 or content.find(original, position + 1) != -1 or replacement == original:
                return fail('Wähle eine eindeutige Textstelle und eine konkrete Änderung.')
            if extract_internal_upload_ids(original) != extract_internal_upload_ids(replacement):
                return fail('Anhänge lassen sich in Dokumentvorschlägen nicht verändern.')
            start = len(content[:position].encode('utf-16-le')) // 2
            end = start + len(original.encode('utf-16-le')) // 2
            proposal = store_proposal(db, owner, d, args['revision'], start, end, original, replacement)
            result = {'id': d.id, 'proposal_id': proposal.id, 'state': proposal.state}
            return 'manage_documents', {
                'output': json.dumps(result),
                'document_id': d.id,
                'document_proposal': True,
                'exit_code': 0,
            }
        return 'manage_documents', {'output': json.dumps(result, ensure_ascii=False), 'exit_code': 0}
    except Exception:
        return fail('Die Dokumentaktion konnte nicht ausgeführt werden.')
    finally:
        db.close()
