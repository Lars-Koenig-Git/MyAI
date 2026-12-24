"""Recognize only file references emitted by the document editor and PDF import."""

import re

from myai.engine.upload_handler import extract_internal_upload_ids
from myai.base.attachment_refs import DOCUMENT_ATTACHMENT_MIMES, normalize_ref

_ID = r'[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?'
_IMAGE = re.compile(r'!\[[^\[\]\r\n]*\]\(/api/upload/(?P<id>' + _ID + r')\)')
_PDF = re.compile(r'<!--\s*pdf_source\s+upload_id="(?P<id>' + _ID + r')"\s*-->')
_FORM = re.compile(r'<!--\s*pdf_form_source\s+upload_id="(?P<id>' + _ID + r')"(?:\s+fields="\d+")?\s*-->')
_FIELDS = {'type', 'attachment_id', 'name', 'mime', 'size', 'checksum_sha256'}


def content_ids(content, local_pattern):
    """Extract supported references; apply the existing rejection rule to leftovers."""
    if not isinstance(content, str):
        raise ValueError('invalid document text')
    matches = sorted(
        (m for pattern in (_IMAGE, _PDF, _FORM) for m in pattern.finditer(content)), key=lambda m: m.start()
    )
    parts, ids, last = [], set(), 0
    for match in matches:
        if match.start() < last:
            raise ValueError('overlapping document references')
        parts.append(content[last : match.start()])
        # Do not join tokens across removed references.
        parts.append(' ')
        ids.add(match.group('id'))
        last = match.end()
    parts.append(content[last:])
    rest = ''.join(parts)
    if local_pattern.search(rest) or extract_internal_upload_ids(rest):
        raise ValueError('unsupported local document attachment')
    return ids


def canonical_ref(ref):
    if not isinstance(ref, dict) or set(ref) != _FIELDS:
        raise ValueError('invalid document attachment fields')
    ref = normalize_ref(ref)
    if ref['name'] != ref['attachment_id'] or ref['mime'] not in DOCUMENT_ATTACHMENT_MIMES:
        raise ValueError('invalid document attachment metadata')
    return ref
