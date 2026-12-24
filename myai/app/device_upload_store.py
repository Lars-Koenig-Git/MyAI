"""Owner-bound bridge between paired-device transfers and canonical uploads."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import OrderedDict
from datetime import datetime
from io import BytesIO
from pathlib import Path

from myai.base.atomic_io import atomic_write_bytes, protects_file, read_file_bytes
from myai.engine.upload_handler import is_valid_upload_id, secure_filename, upload_row_has_id
from myai.library import cloud

from myai.app.backup_journal import _sync_dir
from myai.base.attachment_refs import DOCUMENT_ATTACHMENT_MIMES


def _compatible_mime(left, right):
    return left == right or (isinstance(left, str) and left.startswith('text/') and right.startswith('text/'))


class DeviceUploadStore:
    def __init__(self, handler):
        self.handler = handler
        self._verified = OrderedDict()

    @property
    def staging_root(self):
        return Path(self.handler.upload_dir)

    def _valid(self, owner, ref, data=None):
        if not isinstance(owner, str) or not owner.strip() or not isinstance(ref, dict):
            return False
        ident, name, mime = (ref.get(k) for k in ('attachment_id', 'name', 'mime'))
        size, digest = ref.get('size'), ref.get('checksum_sha256')
        if not isinstance(ident, str) or not is_valid_upload_id(ident):
            return False
        if not isinstance(name, str) or not name or len(name) > 255 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            return False
        if not isinstance(mime, str) or not re.fullmatch(r'[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+', mime):
            return False
        if type(size) is not int or not 0 < size <= self.handler.max_upload_size:
            return False
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            return False
        if not self.handler.is_safe_file_type(mime, secure_filename(name)):
            return False
        if data is not None:
            if not isinstance(data, bytes) or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                return False
            detected = self.handler.detect_content_type(BytesIO(data), secure_filename(name))
            if not _compatible_mime(detected, mime) or not self.handler.is_safe_file_type(
                detected, secure_filename(name)
            ):
                return False
        return True

    def _safe_path(self, path, canonical_id):
        if not isinstance(path, str) or not os.path.isabs(path) or os.path.basename(path) != canonical_id:
            return False
        root = os.path.abspath(self.handler.upload_dir)
        path = os.path.abspath(path)
        try:
            if os.path.commonpath((root, path)) != root or os.path.islink(root):
                return False
            current = root
            for part in os.path.relpath(path, root).split(os.sep):
                current = os.path.join(current, part)
                if os.path.islink(current) or getattr(os.path, 'isjunction', lambda _: False)(current):
                    return False
            if protects_file(os.path.join(root, 'uploads.json')) and not protects_file(path):
                return False
            return True
        except (OSError, ValueError):
            return False

    def _owned_path(self, row, owner, ref):
        if (
            not isinstance(row, dict)
            or row.get('owner') != owner
            or not isinstance(row.get('id'), str)
            or not is_valid_upload_id(row['id'])
            or row.get('size') != ref['size']
            or not _compatible_mime(row.get('mime'), ref['mime'])
            or row.get('hash') != ref['checksum_sha256']
            or row.get('checksum_sha256', row.get('hash')) != ref['checksum_sha256']
        ):
            return None
        # Ablage: the bytes may lie in the person's MyAI-Ordner; the row keeps the path in MyAI's own store.
        located = self.handler.located(row)
        if located:
            return located if self.handler.library.holds(located) else None
        path = row.get('path')
        return path if self._safe_path(path, row.get('id')) else None

    def _read_row(self, row, owner, ref):
        path = self._owned_path(row, owner, ref)
        if not path or not os.path.isfile(path) or cloud.online_only(path):
            return None  # a cloud placeholder: the sync never fetches it, it goes along once it is on this PC
        data = read_file_bytes(path, limit=self.handler.max_upload_size)
        return data if self._valid(owner, ref, data) else None

    def document_reference(self, owner, identifier):
        """Return durable, owner-checked document metadata even if bytes are missing."""
        if not isinstance(identifier, str) or not is_valid_upload_id(identifier):
            return None
        try:
            with self.handler._index_lock:
                index = self.handler._load_upload_index(fail_on_error=True)
                rows = [row for row in index.values() if upload_row_has_id(row, identifier)]
                if len(rows) != 1:
                    return None
                row = rows[0]
                aliases = row.get('aliases', [])
                if not isinstance(aliases, list) or any(
                    not isinstance(alias, str) or not is_valid_upload_id(alias) for alias in aliases
                ):
                    return None
                mime = row.get('mime')
                if mime not in DOCUMENT_ATTACHMENT_MIMES:
                    return None
                ref = {
                    'type': 'attachment_ref',
                    'attachment_id': identifier,
                    'name': identifier,
                    'mime': mime,
                    'size': row.get('size'),
                    'checksum_sha256': row.get('hash'),
                }
                if not self._valid(owner, ref) or not self._owned_path(row, owner, ref):
                    return None
                return ref
        except (OSError, ValueError, TypeError):
            return None

    def available(self, owner, ref):
        """Verify local bytes once per stable file and expected reference."""
        if not self._valid(owner, ref):
            return False
        try:
            with self.handler._index_lock:
                index = self.handler._load_upload_index(fail_on_error=True)
                rows = [r for r in index.values() if upload_row_has_id(r, ref["attachment_id"])]
                if len(rows) != 1:
                    return False
                path = self._owned_path(rows[0], owner, ref)
                if not path:
                    return False
                info = os.stat(path, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    return False
                signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                key = (path, ref['checksum_sha256'], ref['mime'], secure_filename(ref['name']))
                cached = self._verified.get(key)
                if cached is None or cached[0] != signature:
                    try:
                        valid = self._read_row(rows[0], owner, ref) is not None
                    except ValueError:
                        valid = False
                    self._verified[key] = (signature, valid)
                    if len(self._verified) > 2048:
                        self._verified.popitem(last=False)
                else:
                    valid = cached[1]
                    self._verified.move_to_end(key)
                return valid
        except (OSError, ValueError, TypeError):
            return False

    def read(self, owner, ref):
        if not self._valid(owner, ref):
            return None
        try:
            with self.handler._index_lock:
                index = self.handler._load_upload_index(fail_on_error=True)
                rows = [r for r in index.values() if upload_row_has_id(r, ref['attachment_id'])]
                if len(rows) != 1:
                    return None
                return self._read_row(rows[0], owner, ref)
        except (OSError, ValueError, TypeError):
            return None

    def reserve(self, owner, ref):
        """Retain a verified upload while the caller commits its new reference."""
        if not self.available(owner, ref):
            return False
        # Use the same indexed access touch as local document writes. Even a
        # cleanup that already scanned references sees this recent use under
        # its index lock, or removes the file before our reservation succeeds.
        return self.handler.reserve_upload(ref['attachment_id'], owner=owner) is not None

    def import_file(self, owner, ref, data):
        if not self._valid(owner, ref, data):
            return False
        h = self.handler
        root = os.path.abspath(h.upload_dir)
        index_path = os.path.join(root, 'uploads.json')
        ident, digest = ref['attachment_id'], ref['checksum_sha256']
        brought = False  # the bytes are new here (a new file, or a known one's missing bytes)
        try:
            with h._index_lock:
                exists = os.path.lexists(index_path) or os.path.lexists(index_path + '.bak')
                index = dict(h._load_upload_index(fail_on_error=exists))
                matches = [r for r in index.values() if upload_row_has_id(r, ident)]
                key = f'{owner}:{digest}'
                row = index.get(key)
                if matches and (len(matches) != 1 or row is not matches[0]):
                    return False
                if row is not None:
                    path = self._owned_path(row, owner, ref)
                    aliases = row.get('aliases', [])
                    if (
                        not path
                        or not isinstance(aliases, list)
                        or any(not isinstance(a, str) or not is_valid_upload_id(a) for a in aliases)
                    ):
                        return False
                    library = h.library
                    if library is not None and library.holds(path):
                        # Ablage: the file lies in the person's MyAI-Ordner. Never written over there, nothing
                        # touched while the folder is away (myai.library.store.synced).
                        if not library.synced(row, data):
                            return False
                        if matches and h.RELEASED not in row:
                            return True
                    else:
                        if os.path.lexists(path):
                            if not os.path.isfile(path):
                                return False
                            try:
                                current = self._read_row(row, owner, ref)
                            except ValueError:
                                current = None
                        else:
                            current = None
                        if current is None:
                            # The existing owner, stable ID and original hash have
                            # already been verified. Repair only with those exact bytes.
                            Path(path).parent.mkdir(parents=True, exist_ok=True)
                            atomic_write_bytes(path, data)
                            _sync_dir(Path(path).parent)
                            brought = True
                        elif current != data:
                            return False
                        elif matches and h.RELEASED not in row:
                            return True
                    row = dict(row)
                    if not matches:
                        row['aliases'] = [*aliases, ident]
                    row['last_accessed'] = datetime.now().isoformat()
                    # CA2b: the other device sends the file again, so it no longer waits to be removed.
                    row.pop(h.RELEASED, None)
                    index[key] = row
                else:
                    # Refuse IDs already present on disk, including leftovers from a
                    # failed index write. A retry can verify and reuse such a file.
                    existing = h._find_upload_path(ident)
                    if existing:
                        if (
                            not self._safe_path(existing, ident)
                            or read_file_bytes(existing, limit=h.max_upload_size) != data
                        ):
                            return False
                        path = existing
                    else:
                        path = os.path.abspath(os.path.join(h.get_upload_dir(), ident))
                        if not self._safe_path(path, ident) or os.path.lexists(path):
                            return False
                        atomic_write_bytes(path, data)
                        # Persist the directory entry before publishing the index.
                    _sync_dir(Path(path).parent)
                    now = datetime.now().isoformat()
                    index[key] = {
                        'id': ident,
                        'path': path,
                        'owner': owner,
                        'name': ref['name'],
                        'original_name': ref['name'],
                        'mime': ref['mime'],
                        'size': ref['size'],
                        'hash': digest,
                        'checksum_sha256': digest,
                        'uploaded_at': now,
                        'created_at': now,
                        'last_accessed': now,
                    }
                h._atomic_write_json(index_path, index, sync_backup=True)
                _sync_dir(Path(root))
            if (brought or row is None) and h.library is not None:
                # Ablage: a file another device sent goes where its chat or project wants it (on the worker).
                h.library.arrived(owner, ident)
            return True
        except (OSError, ValueError, TypeError):
            return False
