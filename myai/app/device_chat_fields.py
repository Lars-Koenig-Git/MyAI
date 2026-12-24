"""Limits, field names and the plain field checks of a chat in the device sync."""

import ipaddress
import json
import re
from datetime import datetime
from urllib.parse import urlsplit

_CHAT_FIELDS = {
    'name',
    'model',
    'folder',
    'mode',
    'archived',
    'is_important',
    'created_at',
    'last_message_at',
    'total_input_tokens',
    'total_output_tokens',
    'messages',
}
_MESSAGE_FIELDS = {'id', 'role', 'content', 'metadata', 'timestamp'}
# CA1, protocol 29: the versions a chat does not show right now travel only while there are any.
VERSIONS = 'versions'
_VERSION_FIELDS = {'id', 'parent', 'position', 'messages'}
_MAX_VERSIONS = 1000
# CA2b, protocol 31: the identifiers of messages the person deleted in this chat, only while there are
# any. They are no part of the chat's hash (device_sync_merge.digest): two devices that hold the same
# conversation agree, whichever of them knows about a deletion.
DELETED = 'deleted'
# Papierkorb, protocol 33: the chat lies in the trash (myai.trash). The field exists only then and is part
# of the hash, so deleting and bringing back travel as changes. An older peer does not get such a chat.
TRASHED = 'trashed'
_MAX_DELETED = 10_000
AUTOMATION_TAG = 'automation'
_MAX_MESSAGES = 10_000
_MAX_CHAT_BYTES = 4 * 1024 * 1024
_CHUNK_SIZE = 256
PRIVATE_CHAT_NAMES = ('Nobody', 'Incognito')
_LOCAL_MEDIA = re.compile(
    r'(?i)\b(?:file:/{1,3}|data:[^;\s]+;base64,)|'
    r'(?<![\w/])/(?:api/(?:upload[s]?|gallery|documents)|uploads|saved_images)/|'
    r'\[Attachment: [^\r\n]*\| id=|\[inline media omitted from persisted history\]|'
    r'\[\d+ inline media payloads? omitted\]'
)
_LOCAL_GALLERY_URL = re.compile(r'(?i)/(?:api/generated-image|api/myai/assistant/images)/')
_IMAGE_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')
_IMAGE_ROUTE = '/api/myai/assistant/images/'
_IMAGE_RECEIPT_FIELDS = {'image_id', 'image_url', 'image_prompt', 'image_model', 'image_size', 'image_quality'}
WEB_RECEIPTS = frozenset({'web_search', 'web_fetch'})
WEB_SOURCES = 'web_sources'
RESEARCH_REPORT_FIELDS = frozenset({'research', 'research_sources', 'research_findings'})


class TooLarge(ValueError):
    """N1 a: the chat is over a limit of the sync (messages, versions, deletions, bytes); it stays on its device."""


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('owner required')


def _identity(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', value) or value in {'.', '..'}:
        raise ValueError('invalid chat identity')


def _text(value, limit):
    if not isinstance(value, str) or len(value.encode('utf-8')) > limit or _LOCAL_MEDIA.search(value):
        raise ValueError('unsupported chat text')
    return value


def _label(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r'[A-Za-z0-9_./:@ +()-]{0,256}', value)
        or '://' in value
        or value.lstrip().lower().startswith(('/', '.', 'file:'))
    ):
        raise ValueError('unsupported chat label')
    return value


def _research_url(value, *, web_source=False):
    _text(value, 16_384 if web_source else 4096)
    if len(value) > 4096 or any(ord(character) < 33 or character == '\\' for character in value):
        raise ValueError('invalid research source URL')
    url = urlsplit(value)
    host = (url.hostname or '').lower().encode('idna').decode('ascii').rstrip('.')
    port = {'http': 80, 'https': 443}.get(url.scheme)
    if (
        port is None
        or url.port not in (None, port)
        or url.username is not None
        or url.password is not None
        or host in {'localhost', 'metadata'}
        or host.endswith(('.localhost', '.local', '.internal', '.lan'))
    ):
        raise ValueError('invalid research source URL')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        label = r'[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?' if web_source else r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?'
        if not re.fullmatch(rf'(?:{label}\.)+[a-z][a-z0-9-]*', host):
            raise ValueError('invalid research source host') from None
    else:
        if not address.is_global or address.is_multicast or getattr(address, 'ipv4_mapped', None):
            raise ValueError('invalid research source host')


def _validate_research_report(metadata):
    if metadata.get('research') is not True:
        raise ValueError('invalid research report')
    for group in ('research_sources', 'research_findings'):
        if group not in metadata:
            continue
        rows = metadata[group]
        if not isinstance(rows, list) or len(rows) > 256:
            raise ValueError('invalid research source count')
        for row in rows:
            fields = {'url', 'title', 'summary'} if group == 'research_findings' else {'url', 'title'}
            allowed = (fields, fields | {'image'}) if group == 'research_sources' else (fields,)
            if not isinstance(row, dict) or set(row) not in allowed:
                raise ValueError('invalid research source')
            _text(row['title'], 4096)
            _research_url(row['url'])
            if 'summary' in row:
                _text(row['summary'], 64 * 1024)
            if 'image' in row:
                _research_url(row['image'])


def _validate_web_sources(sources):
    if not isinstance(sources, list) or not 1 <= len(sources) <= 256:
        raise ValueError('invalid web source count')
    for source in sources:
        if not isinstance(source, dict) or set(source) not in ({'title', 'url'}, {'title', 'url', 'snippet'}):
            raise ValueError('invalid web source')
        _text(source['title'], 4096)
        _research_url(source['url'], web_source=True)
        if 'snippet' in source:
            _text(source['snippet'], 16_384)


def portable_research_report(content, metadata):
    """Select the report fields that can be carried into a new conversation."""
    from myai.base.session_manager import _parse_msg_content

    if not isinstance(metadata, dict) or not _text(content, _MAX_CHAT_BYTES).strip():
        raise ValueError('missing research report')
    if _LOCAL_GALLERY_URL.search(content) or not isinstance(_parse_msg_content(content), str):
        raise ValueError('unsupported research report text')
    report = {key: metadata[key] for key in RESEARCH_REPORT_FIELDS if key in metadata}
    _validate_research_report(report)
    if _wire_size({'content': content, 'metadata': report}) > _MAX_CHAT_BYTES - 4096:
        raise ValueError('research report too large to copy')
    return report


def _date(value, *, metadata=False):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40 or 'T' not in value:
        raise ValueError('invalid chat timestamp')
    stamp = datetime.fromisoformat(value)
    if metadata:
        return value
    if stamp.tzinfo is not None:
        raise ValueError('invalid database timestamp')
    return stamp.isoformat()


def _count(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError('invalid chat counter')
    return value


def _wire_size(record):
    return len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))


def _chunks(items):
    items = tuple(items)
    for start in range(0, len(items), _CHUNK_SIZE):
        yield items[start : start + _CHUNK_SIZE]


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate stored message metadata')
    return result
