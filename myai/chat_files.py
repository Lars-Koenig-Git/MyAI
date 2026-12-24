"""Files of a chat: their whole text, as much of it as fits the model, and reading on in later messages.

A file stays usable for the whole chat: what fits goes along again with every message, the rest is listed
and read with ``read_attachment`` (next piece, or a passage by its words). Only files of this chat, only
their text, always as foreign text. A picture is seen only with the message it came with.
"""

import json
import os
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar

from fastapi import HTTPException

from myai.base.atomic_io import read_file_bytes
from myai.context_usage import readable_tokens, reading_chars
from myai.base.attachment_refs import upload_display_name
from myai.engine.markitdown_runtime import extract_chat_office
from myai.engine.model_context import estimate_tokens
from myai.engine.prompt_security import untrusted_context_message
from myai.engine.text_decode import AmbiguousEncoding, decode_text
from myai.engine.upload_limits import get_chat_upload_max_bytes
from myai.library import cloud

TOOL = 'read_attachment'
MAX_FILES = 20  # the newest of a chat
MAX_CHARS = 1_000_000  # of one file
MAX_PAGES = 500
MAX_PDF_SECONDS = 20.0
MAX_PDF_CONTENT = 32 * 1024 * 1024
MAX_FIND = 200
_MAX_SECONDS = 20.0  # for preparing the earlier files of one message
_MAX_KEPT = 4_000_000  # characters of file texts in memory

# The files this turn may read on in: {'owner', 'handler', 'files': {id: name}}.
authority = ContextVar('myai_chat_files', default=None)

SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': 'Read on or search in a file of this chat.',
        'parameters': {
            'type': 'object',
            'properties': {
                'file_id': {'type': 'string'},
                'offset': {'type': 'integer', 'minimum': 0, 'description': 'Character offset, from next_offset.'},
                'find': {'type': 'string', 'description': 'Words to find, read from there.'},
            },
            'required': ['file_id'],
            'additionalProperties': False,
        },
    },
}


def schema(pending):
    """Offer chart calculation only for tables of an ordinary chat."""
    from copy import deepcopy

    files = (pending.get('chat_files') or {}).get('files', {})
    if (
        pending.get('mode', 'chat') != 'chat'
        or pending.get('saved_work')
        or not any(name.lower().endswith(('.xlsx', '.csv')) for name in files.values())
    ):
        return SCHEMA
    result = deepcopy(SCHEMA)
    result['function']['parameters']['properties']['chart'] = {
        'type': 'object',
        'description': 'Für eine Grafik aus der ganzen Tabelle. Spalten genau wie in der Datei angeben.',
        'properties': {
            'title': {'type': 'string'},
            'category': {'type': 'string'},
            'operation': {'type': 'string', 'enum': ['count', 'sum']},
            'value': {'type': 'string', 'description': 'Nur bei sum, eine Spalte mit ganzen Zahlen ab null.'},
            'sheet': {'type': 'string', 'description': 'Blattname bei mehreren Tabellenblättern.'},
        },
        'required': ['title', 'category', 'operation'],
        'additionalProperties': False,
    }
    return result


_texts = OrderedDict()
_texts_lock = threading.Lock()


def _error(message, status=400):
    raise HTTPException(status_code=status, detail=message)


def room(record, history, saved=()):
    """How many characters of files go along with one message to this model.

    Next to ``history``, which MyAI sums up when it gets long, and ``saved``: memories and what it knows of the person.
    """
    from myai.engine.llm_core import _is_ollama_native_url

    tokens = readable_tokens(record)
    # MyAI's own instructions and the list of its tools, which a local model gets only in short.
    own = 2500 if _is_ollama_native_url(record['base_url']) else 5500
    left = tokens - own - estimate_tokens(list(saved)) - min(estimate_tokens(history), tokens * 0.4)
    return max(600, min(100_000, int(min(tokens * 0.35, left * 0.8) / 0.3)))


def load(path, size=None):
    """The bytes of a stored file, within the upload limit."""
    limit = get_chat_upload_max_bytes()
    if (size if type(size) is int else os.path.getsize(path)) > limit:
        _error('Die Anlage ist zu groß.', 413)
    try:
        return read_file_bytes(path, limit=limit)
    except (OSError, ValueError):
        if cloud.online_only(path):
            _error(cloud.ONLY_ONLINE, 503)  # a cloud placeholder, and no connection to fetch it
        _error('Die Anlage konnte nicht gelesen werden.', 503)


def _extract(name, kind, data, limit=MAX_CHARS):
    if kind == 'pdf':
        from myai.pdf_fill import PdfError, extract_text

        try:
            return extract_text(
                data,
                pages=MAX_PAGES,
                chars=MAX_CHARS,
                seconds=MAX_PDF_SECONDS,
                content=MAX_PDF_CONTENT,
                size=get_chat_upload_max_bytes(),
            )
        except PdfError as error:
            _error(f'{name}: {error}', error.status)
    if kind == 'office':
        try:
            return extract_chat_office(data, os.path.splitext(name.lower())[1], limit)
        except ValueError:
            _error(f'{name}: Das Dokument konnte nicht gelesen werden oder ist zu groß.')
    if name.lower().endswith('.csv'):
        from myai.engine.csv_reader import decode_csv

        try:
            text = decode_csv(data)
        except AmbiguousEncoding as error:
            _error(f'{name}: {error}')
        except ValueError:
            _error(f'{name}: Die CSV-Datei konnte nicht gelesen werden.')
    else:
        text = decode_text(data)
    return text[:MAX_CHARS], len(text) > MAX_CHARS


def text_of(path, name, kind, size=None, *, prefix_limit=None):
    """``(text, cut)`` of a PDF, Office or text file; kept in memory, so a long file is read only once."""
    stat = os.stat(path)
    limit = MAX_CHARS
    if prefix_limit is not None and name.lower().endswith('.xlsx'):
        limit = min(MAX_CHARS, prefix_limit)
    key = (path, stat.st_mtime_ns, stat.st_size, kind, limit)
    with _texts_lock:
        if key in _texts:
            _texts.move_to_end(key)
            return _texts[key]
    found = _extract(name, kind, load(path, size), limit)
    with _texts_lock:
        _texts[key] = found
        while len(_texts) > 1 and sum(len(text) for text, _ in _texts.values()) > _MAX_KEPT:
            _texts.popitem(last=False)
    return found


def shares(lengths, total):
    """How much of each text goes along: short ones whole, long ones share the rest evenly."""
    result, left = [0] * len(lengths), max(0, total)
    waiting = sorted(range(len(lengths)), key=lambda index: lengths[index])
    for done, index in enumerate(waiting):
        result[index] = min(lengths[index], left // (len(waiting) - done))
        left -= result[index]
    return result


def message(name, file_id, text, cut, share):
    """One file for the model: its text or how it begins."""
    part = text[:share]
    note = ''
    if len(part) < len(text):
        total = '' if cut else f' von {len(text)}'
        note = f'\n\n[Gekürzt: {len(part)}{total} Zeichen. Weiter mit {TOOL}, file_id {file_id}]'
    elif cut:
        note = '\n\n[Der Rest der Datei ließ sich nicht lesen.]'
    return untrusted_context_message('ausgewählte Datei', f'{name}\n{part}{note}')


def _rows(owner, handler, identifiers):
    """The stored uploads of this person, read without touching them."""
    try:
        rows = handler.rows_of(owner, [item for item in identifiers if handler.validate_upload_id(item)])
    except Exception:
        return {}
    found = {}
    for ident, row in rows.items():
        # Ablage: the bytes may lie in the person's MyAI-Ordner (myai.library); the row keeps MyAI's own path.
        path = handler.stored_path(row)
        if isinstance(path, str) and handler._inside_upload_dir(path) and os.path.isfile(path):
            found[ident] = {**row, 'path': path}
    return found


def _attached(owner, session_id):
    """The ids of the files attached in this chat, newest first."""
    from myai.base.database import ChatMessage, Session
    from myai.assistant import SessionLocal

    found = {}
    with SessionLocal() as db:
        rows = (
            db.query(ChatMessage.meta_data)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(Session.id == session_id, Session.owner == owner, ChatMessage.role == 'user')
            .filter(ChatMessage.meta_data.contains('"attachment_refs"'))
            .order_by(ChatMessage.timestamp.desc().nulls_last(), ChatMessage.id.desc())
        )
        for (raw,) in rows.yield_per(64):
            try:
                refs = json.loads(raw).get('attachment_refs')
            except (ValueError, TypeError, AttributeError):
                continue
            for ref in refs if isinstance(refs, list) else ():
                ident = ref.get('attachment_id') if isinstance(ref, dict) else None
                if isinstance(ident, str):
                    found[ident] = None
            if len(found) >= MAX_FILES:
                break
    return list(found)[:MAX_FILES]


def _kind(row):
    from myai.context_sources import classify_chat_attachment

    name = upload_display_name(row)
    return name, classify_chat_attachment(name, row.get('mime') or '')


def earlier(owner, session_id, handler, current, left):
    """``(messages, {id: name})`` of the files from earlier messages of this chat.

    What fits into ``left`` characters goes along whole, newest first; the rest is listed.
    """
    if not session_id or handler is None:
        return [], {}
    identifiers = [ident for ident in _attached(owner, session_id) if ident not in current]
    rows = _rows(owner, handler, identifiers) if identifiers else {}
    messages, listed, files = [], [], {}
    deadline = time.monotonic() + _MAX_SECONDS
    for ident in identifiers:
        if ident not in rows:
            continue
        name, kind = _kind(rows[ident])
        if kind == 'image':
            listed.append(f'- {name} (Bild, nur mit seiner Nachricht zu sehen)')
            continue
        if kind is None:
            continue
        files[ident] = name
        if cloud.online_only(rows[ident]['path']):
            # Ablage B: MyAI does not fetch it from the cloud by itself; read when it is asked for.
            listed.append(f'- {name} (file_id {ident}, liegt gerade nur in der Cloud, lesen mit {TOOL})')
            continue
        try:
            text, cut = text_of(rows[ident]['path'], name, kind) if time.monotonic() < deadline else (None, False)
        except HTTPException:
            del files[ident]
            continue
        if text is None:
            listed.append(f'- {name} (file_id {ident})')
        elif not text.strip():
            del files[ident]
            listed.append(f'- {name} (eingescannt, nur mit seiner Nachricht zu sehen)')
        elif len(text) <= left:
            left -= len(text)
            messages.append(message(name, ident, text, cut, len(text)))
        else:
            listed.append(f'- {name} (file_id {ident}, {len(text)} Zeichen, lesen mit {TOOL})')
    if listed:
        messages.append(untrusted_context_message('Frühere Dateien dieses Chats', '\n'.join(listed)))
    return messages, files


def available():
    turn = authority.get()
    return bool(isinstance(turn, dict) and turn.get('active') and turn.get('files'))


def execute(content, owner):
    """One piece of a file of this chat."""

    def fail(text):
        return {'error': text, 'exit_code': 1, 'rejected': True}

    turn = authority.get()
    if not available() or turn['owner'] != owner:
        return fail('In diesem Chat gibt es keine Datei zum Lesen.')
    try:
        args = json.loads(content)
    except ValueError:
        args = None
    if not isinstance(args, dict) or set(args) - {'file_id', 'offset', 'find', 'chart'}:
        return fail('Ungültige Angabe. Erlaubt sind file_id, offset, find und chart.')
    wanted, offset, find = args.get('file_id'), args.get('offset') or 0, args.get('find')
    files = turn['files']
    matches = [ident for ident, name in files.items() if wanted in (ident, name)]
    if not matches and wanted is None and len(files) == 1:
        matches = list(files)
    if len(matches) != 1:
        return fail('Diese Datei gibt es hier nicht. Dateien: ' + '; '.join(f'{n} ({i})' for i, n in files.items()))
    if type(offset) is not int or offset < 0 or not (find is None or isinstance(find, str) and len(find) <= MAX_FIND):
        return fail('Ungültige Angabe für offset oder find.')
    ident = matches[0]
    row = _rows(owner, turn['handler'], [ident]).get(ident)
    if row is None:
        return fail('Diese Datei ist nicht mehr da.')
    name, kind = _kind(row)
    if 'chart' in args:
        from myai.base.attachment_refs import attachment_tool
        from myai.engine.charts import chart_data

        service = attachment_tool.get()
        if not service or not service.charts or not name.lower().endswith(('.csv', '.xlsx')):
            return fail('Hier ist keine Grafik verfügbar.')
        if set(args) != {'file_id', 'chart'} or not isinstance(args['chart'], dict):
            return fail('Für eine Grafik bitte nur Datei und Grafikangaben senden.')
        try:
            chart = chart_data(load(row['path']), name, args['chart'])
        except (ValueError, HTTPException):
            return fail(
                'Bitte prüfe Blatt, Spalten und Rechenart. Summen brauchen ganze Zahlen ab null mit derselben Einheit und ohne Formeln.'
            )
        return {
            'chart': {**chart, 'file': name},
            'output': json.dumps(chart, ensure_ascii=False),
            'display_output': f'Grafik aus „{name}“ erstellt.',
            'exit_code': 0,
        }
    try:
        text, cut = text_of(row['path'], name, kind)
    except HTTPException as error:
        return {'error': str(error.detail), 'exit_code': 1}
    result = {'file': name, 'file_id': ident, 'total_chars': len(text)}
    words = (find or '').split()
    if words:
        pattern = re.compile(r'\s+'.join(map(re.escape, words)), re.IGNORECASE)
        match = pattern.search(text, offset)
        if match is None:
            return {
                'output': json.dumps({**result, 'match_found': False}, ensure_ascii=False),
                'display_output': 'Die Stelle steht nicht in der Datei.',
                'exit_code': 0,
            }
        later = pattern.search(text, match.end())
        result.update(match_offset=match.start(), next_match_offset=later.start() if later else None)
        offset = max(0, match.start() - 500)
    end = min(offset + reading_chars(), len(text))
    result.update(offset=offset, next_offset=end if end < len(text) else None, content=text[offset:end])
    if cut and end >= len(text):
        result['note'] = 'The rest of this file could not be read.'
    return {
        'output': json.dumps(result, ensure_ascii=False),
        'display_output': f'In „{name}“ gelesen.',
        'exit_code': 0,
    }
