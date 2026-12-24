"""Owner-bound raster files for the direct gallery record exchange."""

from collections import OrderedDict
from contextlib import suppress
import hashlib
import os
import re
import stat
from pathlib import Path
from tempfile import mkstemp
from threading import Lock
import time

from myai.base.atomic_io import encode_file
from myai.base.database import GalleryImage

from myai.app import brain_json
from myai.app.backup_journal import _is_link, _sync_dir
from myai.base.attachment_refs import MAX_ATTACHMENT_BYTES, normalize_ref


_EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp'}
_REF_FIELDS = {'type', 'attachment_id', 'gallery_id', 'name', 'mime', 'size', 'checksum_sha256'}
_GALLERY_FILENAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.(?i:png|jpe?g|gif|webp)\Z')
_MANAGED_FILENAME = re.compile(r'a11a[0-9a-f]{60}\.(?:png|jpg|gif|webp)\Z')
_REFERENCE_CACHE = 2048
_STAGING_RETENTION = 48 * 3600


def _attachment_id(gallery_id):
    return hashlib.sha256(b'MyAI gallery attachment\0' + gallery_id.encode('ascii')).hexdigest()[:32]


def normalize_gallery_ref(value):
    ref = normalize_ref(value)
    if set(ref) != _REF_FIELDS or ref['mime'] not in _EXTENSIONS:
        raise ValueError('Invalid gallery attachment fields')
    identifier = _attachment_id(ref['gallery_id'])
    if ref['attachment_id'] != identifier or ref['name'] != f"{identifier}.{_EXTENSIONS[ref['mime']]}":
        raise ValueError('Invalid gallery attachment identity')
    return ref


def is_device_gallery_filename(filename):
    return isinstance(filename, str) and _MANAGED_FILENAME.fullmatch(filename) is not None


def _managed_filename(owner, ref):
    identity = '\0'.join((owner, ref['gallery_id'], ref['checksum_sha256'])).encode('utf-8')
    suffix = hashlib.sha256(b'MyAI gallery file\0' + identity).hexdigest()[:60]
    return f"a11a{suffix}.{_EXTENSIONS[ref['mime']]}"


def _raster_mime(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _matches(ref, data):
    return (
        isinstance(data, bytes)
        and len(data) == ref['size']
        and _raster_mime(data) == ref['mime']
        and hashlib.sha256(data).hexdigest() == ref['checksum_sha256']
    )


def _valid_owner(owner):
    return isinstance(owner, str) and bool(owner.strip()) and '\0' not in owner


class DeviceGalleryFiles:
    def __init__(self, sessions, root):
        self.sessions = sessions
        self.staging_root = Path(os.path.abspath(root))
        self._revisions = OrderedDict()
        self._cache_lock = Lock()

    def _path(self, filename):
        """Where a picture's bytes lie: in the MyAI-Ordner once the Ablage filed it there (Teil D), else here."""
        from myai.api.gallery import gallery_files

        found = gallery_files.located(filename)
        return found if found is not None else self.staging_root / filename

    def _file_stat(self, filename):
        if not isinstance(filename, str) or not _GALLERY_FILENAME.fullmatch(filename):
            return None
        path = self._path(filename)
        if _is_link(self.staging_root) or _is_link(path):
            return None
        info = path.lstat()
        return info if stat.S_ISREG(info.st_mode) else None

    def _read_file(self, filename):
        try:
            if self._file_stat(filename) is not None:
                return brain_json.read(self._path(filename), limit=MAX_ATTACHMENT_BYTES)
        except (OSError, ValueError):
            pass
        return None

    def _signature(self, filename):
        info = self._file_stat(filename)
        if info is None:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def _revision(self, filename):
        signature = self._signature(filename)
        if signature is None:
            return None
        with self._cache_lock:
            cached = self._revisions.get(filename)
            if cached is not None and cached[0] == signature:
                self._revisions.move_to_end(filename)
                return cached[1]
        data = self._read_file(filename)
        if data is None or (mime := _raster_mime(data)) is None or signature != self._signature(filename):
            return None
        revision = mime, len(data), hashlib.sha256(data).hexdigest()
        with self._cache_lock:
            self._revisions[filename] = signature, revision
            self._revisions.move_to_end(filename)
            if len(self._revisions) > _REFERENCE_CACHE:
                self._revisions.popitem(last=False)
        return revision

    def reference(self, owner, row):
        """Derive the revision from the current file and keep its local path private."""
        if not _valid_owner(owner) or row is None or row.owner != owner or row.is_active is not True:
            return None
        try:
            revision = self._revision(row.filename)
            if revision is None:
                return None
            mime, size, checksum = revision
            identifier = _attachment_id(row.id)
            return normalize_gallery_ref(
                {
                    'type': 'attachment_ref',
                    'attachment_id': identifier,
                    'gallery_id': row.id,
                    'name': f'{identifier}.{_EXTENSIONS[mime]}',
                    'mime': mime,
                    'size': size,
                    'checksum_sha256': checksum,
                }
            )
        except (AttributeError, OSError, ValueError):
            return None

    def read(self, owner, ref):
        """Serve only the exact bytes currently referenced by an active owned row."""
        if not _valid_owner(owner):
            return None
        try:
            ref = normalize_gallery_ref(ref)
            with self.sessions() as db:
                row = db.get(GalleryImage, ref['gallery_id'])
                if row is None or row.owner != owner or row.is_active is not True:
                    return None
                data = self._read_file(row.filename)
                return data if _matches(ref, data) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _may_bind(db, gallery_id, filename):
        return (
            db.query(GalleryImage.id)
            .filter(
                GalleryImage.filename == filename,
                GalleryImage.id != gallery_id,
            )
            .first()
            is None
        )

    def _filename(self, db, owner, ref):
        row = db.get(GalleryImage, ref['gallery_id'])
        if row is not None:
            if row.owner != owner:
                return None
            if row.is_active is True and _matches(ref, self._read_file(row.filename)):
                return row.filename
        filename = _managed_filename(owner, ref)
        if _matches(ref, self._read_file(filename)) and self._may_bind(db, ref['gallery_id'], filename):
            # An interrupted import may have published the directory entry
            # before it could make that entry durable.
            self._sync_staging_root()
            return filename
        return None

    def filename(self, owner, ref, *, db=None):
        """Find verified bytes the caller may bind within its record transaction."""
        if not _valid_owner(owner):
            return None
        try:
            ref = normalize_gallery_ref(ref)
            if db is not None:
                return self._filename(db, owner, ref)
            with self.sessions() as session:
                return self._filename(session, owner, ref)
        except (OSError, ValueError):
            return None

    def available(self, owner, ref, *, db=None):
        return self.filename(owner, ref, db=db) is not None

    def reserve(self, owner, ref, *, db=None):
        return self.available(owner, ref, db=db)

    def import_file(self, owner, ref, data):
        """Publish verified, immutable bytes before a row can reference them."""
        if not _valid_owner(owner):
            return False
        try:
            ref = normalize_gallery_ref(ref)
            if not _matches(ref, data):
                return False
            filename = _managed_filename(owner, ref)
            with self.sessions() as db:
                row = db.get(GalleryImage, ref['gallery_id'])
                if (row is not None and row.owner != owner) or not self._may_bind(db, ref['gallery_id'], filename):
                    return False
            root = self.staging_root
            if _is_link(root):
                return False
            root.mkdir(mode=0o700, exist_ok=True)
            path = root / filename
            if not os.path.lexists(path):
                if self._stage(path, data):
                    self._record_receive_copy(filename)
            if self._read_file(filename) != data:
                return False
            self._sync_staging_root()
            return True
        except (OSError, ValueError):
            return False

    def discard_retired(self, db, owner, filename):
        """Remove an explicitly retired owned file while the caller holds the database writer lock."""
        if not _valid_owner(owner) or not is_device_gallery_filename(filename):
            return False
        binding = db.query(GalleryImage).filter_by(filename=filename).one_or_none()
        if binding is not None and (binding.is_active or binding.owner != owner):
            return False
        try:
            if self._file_stat(filename) is None:
                return False
            (self.staging_root / filename).unlink()
            _sync_dir(self.staging_root)
            return True
        except (OSError, ValueError):
            return False

    def _sync_staging_root(self):
        _sync_dir(self.staging_root)
        _sync_dir(self.staging_root.parent)

    def _receipt_directory(self, *, create):
        root = self.staging_root / '.paired-sync'
        receipts = root / 'gallery-receive-copies'
        for directory in (root, receipts):
            if _is_link(directory):
                raise ValueError('Unsafe gallery receipt directory')
            if create:
                directory.mkdir(mode=0o700, exist_ok=True)
        return receipts

    def _record_receive_copy(self, filename):
        # Keep the evidence separate from the actual gallery files. A matching
        # basename alone does not establish that this app created the file.
        with suppress(OSError, ValueError):
            receipts = self._receipt_directory(create=True)
            with (receipts / filename).open('xb'):
                pass
            _sync_dir(receipts)

    def prune_abandoned(self):
        """At host startup, discard expired receive copies never bound to a gallery row."""
        root = self.staging_root
        if _is_link(root) or not root.is_dir():
            return
        try:
            receipts = self._receipt_directory(create=False)
        except ValueError:
            return
        if not receipts.is_dir():
            return
        expired = time.time() - _STAGING_RETENTION
        pending = []
        for receipt in receipts.iterdir():
            if not is_device_gallery_filename(receipt.name) or _is_link(receipt) or not receipt.is_file():
                continue
            try:
                info = self._file_stat(receipt.name)
            except FileNotFoundError:
                with suppress(OSError):
                    receipt.unlink(missing_ok=True)
                continue
            if info is not None:
                pending.append((receipt, info.st_mtime < expired))
        with self.sessions() as db:
            for start in range(0, len(pending), 256):
                batch = pending[start : start + 256]
                bound = {
                    name
                    for (name,) in db.query(GalleryImage.filename)
                    .filter(GalleryImage.filename.in_([receipt.name for receipt, _ in batch]))
                    .all()
                }
                for receipt, outdated in batch:
                    with suppress(OSError):
                        if receipt.name in bound:
                            receipt.unlink(missing_ok=True)
                        elif outdated:
                            (root / receipt.name).unlink(missing_ok=True)
                            receipt.unlink(missing_ok=True)
            if pending:
                with suppress(OSError):
                    _sync_dir(root)
                    _sync_dir(receipts)

    @staticmethod
    def _stage(path, data):
        payload = encode_file(path, data)
        descriptor, name = mkstemp(prefix='.myai-write-', dir=path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, 'wb') as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            try:
                if os.name == 'nt':
                    # On Windows rename fails if the target exists.
                    temporary.rename(path)
                else:
                    os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                return False
            return True
        finally:
            temporary.unlink(missing_ok=True)
