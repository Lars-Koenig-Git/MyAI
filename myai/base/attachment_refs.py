"""Attachment reference helpers for chat storage and tool manifests.

Live model calls may need provider-specific data URLs for the current turn.
Persisted history and search indexes should keep stable upload references and
human-readable text instead of duplicating raw media bytes.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime
import json
import os
import re
import unicodedata
from typing import Any, Callable, Iterable, NamedTuple


class AttachmentTool(NamedTuple):
    schema: dict
    execute: Callable[[str, str], dict]

    @property
    def charts(self):
        return 'chart' in self.schema['function']['parameters']['properties']


# The chat binds the file tool for one turn, after checking ownership.
attachment_tool = ContextVar('attachment_tool', default=None)


DATA_URL_RE = re.compile(
    r"data:[^;,\s\"']+;base64,[A-Za-z0-9+/=]+",
    re.IGNORECASE,
)

MEDIA_BLOCK_TYPES = {
    "image",
    "image_url",
    "input_image",
    "audio",
    "input_audio",
    "file",
}


_NAME_LIMIT = 200
_FORBIDDEN_NAME_CHARS = re.compile(r'[<>:"|?*]')
# Blank-looking letters that can hide a second extension („bericht.pdfㅤㅤㅤ.exe“).
_BLANK_LOOKALIKES = re.compile('[\u115f\u1160\u2800\u3164\uffa0]')
_WINDOWS_RESERVED = re.compile(r'(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$')
_MARKER_SAFE = str.maketrans({'[': '(', ']': ')', '|': '/'})


def display_filename(name: Any, fallback: str = "Datei") -> str:
    """The file name as the person chose it, safe to show and to offer as a download name.

    Umlauts, ß and spaces stay („Rückmeldung Sommerfest.pdf“). Folders, control and
    direction characters go; the characters Windows forbids in a file name become „_“.
    The stored file itself keeps its cleaned name (secure_filename)."""
    text = unicodedata.normalize("NFC", name if isinstance(name, str) else "")
    text = text.replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(
        " " if char.isspace() else char
        for char in text
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    text = _BLANK_LOOKALIKES.sub(" ", text)
    text = re.sub(r" {2,}", " ", _FORBIDDEN_NAME_CHARS.sub("_", text)).strip(" .")
    if _WINDOWS_RESERVED.match(text):
        text = "_" + text
    if len(text) > _NAME_LIMIT:
        stem, ext = os.path.splitext(text)
        ext = ext if len(ext) <= 16 else ""
        text = stem[: _NAME_LIMIT - len(ext)].rstrip(" .") + ext
    return text or fallback


def upload_display_name(info: Any) -> str:
    """Name to show and download an upload under: the original name, else the stored one."""
    if not isinstance(info, dict):
        return "Datei"
    stored = info.get("name") if isinstance(info.get("name"), str) else ""
    return display_filename(
        info.get("original_name") or stored, display_filename(stored, str(info.get("id") or "Datei"))
    )


def strip_inline_data_urls(text: str) -> str:
    """Replace inline data URLs with a compact marker."""
    if not isinstance(text, str) or ";base64," not in text:
        return text
    return DATA_URL_RE.sub("[inline media omitted from persisted history]", text)


MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
DOCUMENT_ATTACHMENT_MIMES = frozenset({'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'application/pdf'})
_REQUIRED = {'type', 'attachment_id', 'name', 'mime', 'size', 'checksum_sha256'}
_OPTIONAL = {'created_at', 'width', 'height', 'gallery_id'}
_UPLOAD_ID = re.compile(r'[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?\Z')


def normalize_ref(value):
    if not isinstance(value, dict) or not _REQUIRED <= set(value) or set(value) - _REQUIRED - _OPTIONAL:
        raise ValueError('invalid attachment reference fields')
    if (
        value['type'] != 'attachment_ref'
        or not isinstance(value['attachment_id'], str)
        or len(value['attachment_id']) > 256
        or not _UPLOAD_ID.fullmatch(value['attachment_id'])
    ):
        raise ValueError('invalid attachment identity')
    name = value['name']
    if (
        not isinstance(name, str)
        or not 0 < len(name) <= 255
        or len(name.encode('utf-8')) > 4096
        or '/' in name
        or '\\' in name
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
        or name in ('.', '..')
    ):
        raise ValueError('invalid attachment name')
    if (
        not isinstance(value['mime'], str)
        or not re.fullmatch(r'[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+', value['mime'])
        or len(value['mime']) > 256
    ):
        raise ValueError('invalid attachment mime')
    if type(value['size']) is not int or not 0 < value['size'] <= MAX_ATTACHMENT_BYTES:
        raise ValueError('invalid attachment size')
    if not isinstance(value['checksum_sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', value['checksum_sha256']):
        raise ValueError('invalid attachment checksum')
    if 'created_at' in value:
        stamp = value['created_at']
        if not isinstance(stamp, str) or len(stamp) > 40 or 'T' not in stamp:
            raise ValueError('invalid attachment timestamp')
        try:
            datetime.fromisoformat(stamp)
        except ValueError as error:
            raise ValueError('invalid attachment timestamp') from error
    for key in ('width', 'height'):
        if key in value and (type(value[key]) is not int or not 1 <= value[key] <= 100_000):
            raise ValueError('invalid attachment dimensions')
    if 'gallery_id' in value and (
        not isinstance(value['gallery_id'], str)
        or not re.fullmatch(r'[A-Za-z0-9_.-]{1,256}', value['gallery_id'])
        or value['gallery_id'] in ('.', '..')
    ):
        raise ValueError('invalid gallery identity')
    return dict(value)


def attachment_ref(info: dict[str, Any]) -> dict[str, Any]:
    """Return the stable attachment reference shape used outside raw uploads."""
    upload_id = str(info.get("id") or info.get("attachment_id") or "").strip()
    try:
        size = int(info.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    ref = {
        "type": "attachment_ref",
        "attachment_id": upload_id,
        "name": info.get("name") or info.get("original_name") or upload_id,
        "mime": info.get("mime") or "application/octet-stream",
        "size": size,
    }
    checksum = info.get("checksum_sha256") or info.get("sha256") or info.get("hash")
    if checksum:
        ref["checksum_sha256"] = checksum
    created_at = info.get("created_at") or info.get("uploaded_at")
    if created_at:
        ref["created_at"] = created_at
    for key in ("width", "height", "vision", "gallery_id"):
        value = info.get(key)
        if value is not None:
            ref[key] = value
    return ref


def attachment_refs_from_metadata(metadata: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract attachment refs from message metadata."""
    attachments = (metadata or {}).get("attachments") or []
    if not isinstance(attachments, list):
        return []
    refs: list[dict[str, Any]] = []
    for item in attachments:
        if isinstance(item, dict):
            ref = attachment_ref(item)
            if ref.get("attachment_id"):
                refs.append(ref)
    return refs


def _ref_line(ref: dict[str, Any]) -> str:
    # The name comes from the sender (also of a mail): it must not close this marker inside the message text.
    name = str(ref.get('name') or ref.get('attachment_id') or 'upload').translate(_MARKER_SAFE)
    parts = [f"Attachment: {name}"]
    if ref.get("attachment_id"):
        parts.append(f"id={ref['attachment_id']}")
    if ref.get("mime"):
        parts.append(f"mime={ref['mime']}")
    if ref.get("size"):
        parts.append(f"size={ref['size']} bytes")
    if ref.get("checksum_sha256"):
        parts.append(f"sha256={ref['checksum_sha256']}")
    line = "[" + " | ".join(parts) + "]"
    if ref.get("vision"):
        line += f"\n[Attachment description: {str(ref['vision']).strip()}]"
    return line


def _text_from_blocks(blocks: Iterable[Any]) -> str:
    lines: list[str] = []
    omitted_media = 0
    for block in blocks:
        if isinstance(block, str):
            lines.append(strip_inline_data_urls(block))
            continue
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                lines.append(strip_inline_data_urls(text))
        elif block_type == "attachment_ref":
            lines.append(_ref_line(block))
        elif block_type in MEDIA_BLOCK_TYPES:
            omitted_media += 1
        else:
            try:
                encoded = json.dumps(block, ensure_ascii=True, sort_keys=True)
            except TypeError:
                encoded = str(block)
            lines.append(strip_inline_data_urls(encoded))
    if omitted_media:
        plural = "s" if omitted_media != 1 else ""
        lines.append(f"[{omitted_media} inline media payload{plural} omitted]")
    return "\n".join(line for line in lines if line).strip()


def persistable_message_content(
    content: Any,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Return content safe for DB persistence and FTS indexing.

    Multimodal provider blocks are collapsed to readable text plus stable
    attachment reference lines from metadata. This avoids storing base64 media
    in ``chat_messages.content`` while preserving enough context for reloads,
    search, and later turns.
    """
    if isinstance(content, list):
        text = _text_from_blocks(content)
        refs = attachment_refs_from_metadata(metadata)
        ref_lines = [_ref_line(ref) for ref in refs]
        if ref_lines:
            text = "\n".join([part for part in (text, "\n".join(ref_lines)) if part]).strip()
        return text
    if isinstance(content, str):
        return strip_inline_data_urls(content)
    try:
        return strip_inline_data_urls(json.dumps(content, ensure_ascii=True, sort_keys=True))
    except TypeError:
        return strip_inline_data_urls(str(content))


def search_index_text(content: Any) -> str:
    """Best-effort searchable text for legacy stored content."""
    if isinstance(content, str):
        raw = content.strip()
        if raw.startswith("[") and '"type"' in raw:
            try:
                parsed = json.loads(content)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, list):
                return _text_from_blocks(parsed)
        return strip_inline_data_urls(content)
    if isinstance(content, list):
        return _text_from_blocks(content)
    return persistable_message_content(content)
