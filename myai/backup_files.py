"""Owner-scoped file collection and staged restore for backup archives.

The adapter follows only the upload index, owner-filtered GalleryImage rows,
and skill bundles whose SKILL.md frontmatter names the requested owner. It
never walks the application data directory or reads foreign skill bundles.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from myai.base.atomic_io import encode_file, protects_file, read_file_bytes
from myai.engine.upload_limits import MAX_UPLOAD_INDEX_BYTES


_METADATA_VERSION = 4
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_FILE_BYTES = 48 * 1024 * 1024
MAX_FILES = 512
MAX_SKILL_HEADER_BYTES = 64 * 1024
MAX_LEGACY_SKILLS_BYTES = 16 * 1024 * 1024
_LOGICAL_ID = re.compile(r"[A-Za-z0-9_-]{1,128}(?:\.[A-Za-z0-9]{1,16})?\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}\Z")
_FILE_FIELDS = frozenset({"kind", "logical_id", "sha256", "content_base64"})
_IMAGE_REFERENCE = re.compile(
    r"(?:/api/generated-image/|/api/myai/assistant/images/)([A-Za-z0-9][A-Za-z0-9._-]{0,254})"
    r"(?=$|[\s\"'<>\[\](){},;!?:&#]|\.(?![A-Za-z0-9]))"
)
_IMAGE_ID_REFERENCE = re.compile(
    r"/api/myai/assistant/images/by-id/([A-Za-z0-9][A-Za-z0-9._-]{0,254})"
    r"(?=$|[\s\"'<>\[\](){},;!?:&#]|\.(?![A-Za-z0-9]))"
)


class BackupFilesError(ValueError):
    """Owner-scoped file data is missing, corrupt, or unsafe."""


class RestoreConflict(BackupFilesError):
    """A restore destination is already occupied (caller may return HTTP 409)."""


@dataclass(frozen=True)
class RestorePlan:
    data_root: Path
    mutable_paths: tuple[Path, ...]
    _writes: tuple[tuple[Path, bytes, bool], ...]

    def apply(self) -> None:
        """Apply staged bytes after the caller journals every mutable path."""
        for path, content, replace_existing in self._writes:
            _reject_symlink_components(self.data_root, path)
            content = encode_file(path, content)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                raise BackupFilesError("restore path became a symlink")
            if replace_existing:
                with open(path, "wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
            else:
                with open(path, "xb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())


def collect_files(
    owner: str,
    *,
    data_dir: str | os.PathLike[str],
    records: Mapping[str, Any],
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Collect only indexed uploads, owned gallery images, and owned skills."""
    _require_owner(owner)
    root = _data_root(data_dir)
    files: list[dict[str, str]] = []
    metadata: dict[str, Any] = {
        "version": _METADATA_VERSION,
        "source_owner": owner,
        "uploads": {},
        "generated_images": {},
        "skill_bundles": [],
        "skill_usage": {},
    }
    # Skills first: they always go in. A file over MAX_FILE_BYTES, or one that no longer fits (MAX_FILES,
    # MAX_TOTAL_FILE_BYTES), is left out and named (``left_out``, ``left_out_images``), never the whole backup.
    budget = _Budget()

    skills_root = root / "skills"
    for category, name, skill_dir, frontmatter in _owned_skill_dirs(skills_root, owner):
        if frontmatter.get("name") != name or frontmatter.get("category") != category:
            raise BackupFilesError("skill metadata does not match its indexed path")
        bundle_id = _bundle_id(category, name)
        bundle = {"bundle_id": bundle_id, "category": category, "name": name, "files": {}}
        for rel, path in _walk_owned_bundle(skill_dir):
            content = _read_bounded(path)
            if rel == "SKILL.md":
                _validate_skill_owner(content, owner)
            logical_id = _skill_file_id(owner, bundle_id, rel)
            if logical_id in bundle["files"]:
                raise BackupFilesError("duplicate skill bundle file")
            budget.charge(len(content))
            files.append(_file_entry("skill_bundle", logical_id, content))
            bundle["files"][logical_id] = rel
        if "SKILL.md" not in bundle["files"].values():
            raise BackupFilesError("owned skill bundle has no SKILL.md")
        metadata["skill_bundles"].append(bundle)

    upload_root = root / "uploads"
    upload_index = upload_root / "uploads.json"
    _reject_symlink_components(root, upload_index)
    _reject_missing_live_upload_index_backup(upload_index)
    if upload_index.exists() or upload_index.is_symlink():
        index = _read_upload_index(upload_index)
        _validate_upload_index_entries(index, upload_root)
        seen_uploads: set[str] = set()
        seen_paths: set[str] = set()
        left_out: dict[str, dict[str, Any]] = {}
        for storage_key, row in index.items():
            if not isinstance(row, dict) or row.get("owner") != owner:
                continue
            ident = row.get("id")
            if not _is_upload_id(ident):
                raise BackupFilesError("invalid owned upload index entry")
            vision_path = upload_root / ".vision" / (ident + ".txt")
            _reject_symlink_components(root, vision_path)
            if ident in seen_uploads:
                raise BackupFilesError("duplicate owned upload identifier")
            seen_uploads.add(ident)
            # Ablage: a file in the person's MyAI-Ordner is read there; its place in the backup stays the row's.
            # One that was changed or removed there, or whose folder is away, is left out and named.
            name = _metadata_text(row.get("original_name") or row.get("name") or ident, "upload name", 512)
            if _too_large(row.get("size")):
                left_out[ident] = _left(row, name, LEFT_LARGE)
                continue
            try:
                located = _located("upload", ident)
            except _LeftOut as gone:
                left_out[ident] = _left(row, name, gone.reason)
                continue
            if located is None and _without_file(upload_root, row, ident):
                left_out[ident] = _left(row, name, row["left_out"])  # restored without it: still left out
                continue
            if located is not None and _size_of(located) != row.get("size"):
                left_out[ident] = _left(row, name, LEFT_CHANGED)  # grown or cut in the folder: never read
                continue
            if located is not None:
                rel = _safe_relative(_indexed_relative(upload_root, row.get("path"), ident))
                path = located
            else:
                path = _resolve_indexed_source(upload_root, row.get("path"), ident)
                rel = _safe_relative(path.relative_to(upload_root).as_posix())
            if rel in seen_paths:
                raise BackupFilesError("duplicate owned upload path")
            seen_paths.add(rel)
            content = _read_bounded(path)
            digest = hashlib.sha256(content).hexdigest()
            expected = row.get("checksum_sha256") or row.get("hash")
            if located is not None and isinstance(expected, str) and digest != expected:
                seen_paths.discard(rel)
                left_out[ident] = _left(row, name, LEFT_CHANGED)
                continue
            if not isinstance(expected, str) or not _SHA256.fullmatch(expected) or digest != expected:
                raise BackupFilesError("owned upload checksum mismatch")
            if row.get("hash") not in (None, digest) or row.get("checksum_sha256") not in (None, digest):
                raise BackupFilesError("owned upload checksum metadata disagrees")
            if type(row.get("size")) is not int or row.get("size") != len(content):
                raise BackupFilesError("owned upload size mismatch")
            if storage_key != f"{owner}:{digest}":
                raise BackupFilesError("owned upload index key is not canonical")
            vision = _read_bounded(vision_path) if vision_path.exists() else None
            if vision is not None:
                _validate_vision_text(vision)
            if not budget.fits(len(content) + len(vision or b""), 1 + (vision is not None)):
                seen_paths.discard(rel)
                left_out[ident] = _left(row, name, LEFT_FULL)
                continue
            budget.take(len(content) + len(vision or b""), 1 + (vision is not None))
            files.append(_file_entry("upload", ident, content))
            metadata["uploads"][ident] = {
                "relative_path": rel,
                "name": name,
                "stored_name": _metadata_text(row.get("name") or ident, "stored upload name", 512),
                "mime": _metadata_text(row.get("mime") or "application/octet-stream", "upload mime", 255),
                "uploaded_at": _optional_text(row.get("uploaded_at"), "uploaded_at", 128),
                "created_at": _optional_text(row.get("created_at"), "created_at", 128),
                "last_accessed": _optional_text(row.get("last_accessed"), "last_accessed", 128),
                "width": _optional_int(row.get("width"), "upload width"),
                "height": _optional_int(row.get("height"), "upload height"),
                "aliases": _upload_aliases(row),
            }
            if vision is not None:
                metadata["uploads"][ident]["has_vision"] = True
                files.append(_file_entry("upload_vision", ident, vision))

        if left_out:
            metadata["left_out"] = left_out

    from myai.api.gallery import gallery_files

    gallery_rows = _gallery_rows(records, owner)
    left_images: dict[str, dict[str, str]] = {}
    for ident, row in gallery_rows.items():
        if row.get("is_active") is False:
            continue
        filename = row["filename"]
        name = image_name(row)
        try:
            located = _located(gallery_files.KIND, ident)
        except _LeftOut as gone:
            left_images[ident] = {"name": name, "reason": gone.reason}
            continue
        image_path = located or _resolve_child(root / "generated_images", filename)
        if located is not None and type(row.get("file_size")) is int and _size_of(located) != row["file_size"]:
            left_images[ident] = {"name": name, "reason": LEFT_CHANGED}  # changed in the MyAI-Ordner: never read
            continue
        if _too_large(_size_of(image_path)):
            left_images[ident] = {"name": name, "reason": LEFT_LARGE}
            continue
        content = _read_bounded(image_path)
        digest = hashlib.sha256(content).hexdigest()
        expected = row.get("file_hash")
        size = row.get("file_size")
        if located is not None and ((expected and expected != digest) or (size is not None and size != len(content))):
            left_images[ident] = {"name": name, "reason": LEFT_CHANGED}  # changed in the MyAI-Ordner
            continue
        if expected and (not isinstance(expected, str) or not _SHA256.fullmatch(expected) or expected != digest):
            raise BackupFilesError("owned generated image checksum mismatch")
        if size is not None and (type(size) is not int or size != len(content)):
            raise BackupFilesError("owned generated image size mismatch")
        if not budget.fits(len(content)):
            left_images[ident] = {"name": name, "reason": LEFT_FULL}
            continue
        budget.take(len(content))
        files.append(_file_entry("generated_image", ident, content))
        metadata["generated_images"][ident] = {"filename": filename}
    if left_images:
        metadata["left_out_images"] = left_images
    _check_legacy_skill_store(root, owner, restoring=False)
    metadata["skill_usage"] = _check_skill_usage_store(root, owner, restoring=False)
    _validate_missing_upload_references(records, _named_upload_ids(metadata))
    _validate_missing_image_references(
        records,
        {row["filename"] for row in gallery_rows.values()},
        set(gallery_rows),
    )
    return files, metadata


def left_out_preview(
    owner: str,
    *,
    data_dir: str | os.PathLike[str],
    images: list[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """What ``collect_files`` would leave out now, without reading a file: ``[{name, reason, kind}]`` (``kind``:
    "file" or "image") in the same order and with the same limits; sizes from the upload index, the gallery
    (``images``: its active rows) and the disk, a file changed in the MyAI-Ordner as the Ablage last saw it."""
    from myai.library import store

    _require_owner(owner)
    root = _data_root(data_dir)
    budget = _Budget()
    for _category, _name, skill_dir, _frontmatter in _owned_skill_dirs(root / "skills", owner):
        for _rel, path in _walk_owned_bundle(skill_dir):
            budget.take(_size_of(path) or 0)
    found = []
    upload_root = root / "uploads"
    index_path = upload_root / "uploads.json"
    index = _read_upload_index(index_path) if index_path.exists() else {}
    for row in index.values():
        if not isinstance(row, dict) or row.get("owner") != owner or not _is_upload_id(row.get("id")):
            continue
        ident = row["id"]
        size = row["size"] if type(row.get("size")) is int else 0
        vision = _size_of(upload_root / ".vision" / (ident + ".txt"))
        if store.locate("upload", ident) is None and _without_file(upload_root, row, ident):
            reason = row["left_out"]  # restored without its file
        else:
            reason = _foreseen("upload", ident, size, size + (vision or 0), 1 + (vision is not None), budget)
        if reason:
            name = str(row.get("original_name") or row.get("name") or ident)[:512]
            found.append({"name": name, "reason": reason, "kind": "file"})
    from myai.api.gallery import gallery_files

    for row in images:
        size = row.get("file_size")
        if type(size) is not int:
            size = _size_of(root / "generated_images" / str(row.get("filename"))) or 0
        reason = _foreseen(gallery_files.KIND, row["id"], size, size, 1, budget)
        if reason:
            found.append({"name": image_name(row), "reason": reason, "kind": "image"})
    return found


def _foreseen(kind: str, ident: str, size: int, need: int, count: int, budget: _Budget) -> str | None:
    """Why a file would be left out (``left_out_preview``), or None: it goes in, and the budget counts it."""
    from myai.library import store

    if _too_large(size):
        return LEFT_LARGE
    try:
        located = _located(kind, ident)
    except _LeftOut as gone:
        return gone.reason
    if located is not None and (
        (store.entry(kind, ident) or {}).get("state") == store.GEAENDERT or _size_of(located) != size
    ):
        return LEFT_CHANGED
    if not budget.fits(need, count):
        return LEFT_FULL
    budget.take(need, count)
    return None


def left_out_files(metadata: Mapping[str, Any]) -> list[dict[str, str]]:
    """The files a backup left out, as its ``file_metadata`` names them: ``[{name, reason, kind}]``."""
    found = [
        {"name": info["name"], "reason": info["reason"], "kind": "file"}
        for info in metadata.get("left_out", {}).values()
    ]
    found += [
        {"name": info["name"], "reason": info["reason"], "kind": "image"}
        for info in metadata.get("left_out_images", {}).values()
    ]
    return found


def prepare_files(
    files: list[dict[str, Any]],
    owner: str,
    *,
    data_dir: str | os.PathLike[str],
    records: Mapping[str, Any],
) -> RestorePlan:
    """Validate all file references and stage writes below a new data root."""
    _require_owner(owner)
    root = _data_root(data_dir)
    metadata, source_owner, decoded = _validated_inputs(files, records)

    writes: list[tuple[Path, bytes, bool]] = []
    planned: set[Path] = set()
    existing_skill_usage = _check_existing_target_skills(root, owner)
    uploads_index = root / "uploads" / "uploads.json"
    _reject_symlink_components(root, uploads_index)
    _reject_missing_live_upload_index_backup(uploads_index)
    current_index = _read_upload_index(uploads_index) if uploads_index.exists() or uploads_index.is_symlink() else {}
    _validate_upload_index_entries(current_index, uploads_index.parent)
    if any(row.get("owner") == owner for row in current_index.values()):
        raise RestoreConflict("target already has uploads")
    incoming_upload_ids = _named_upload_ids(metadata)
    if any(incoming_upload_ids.intersection(_upload_row_ids(row)) for row in current_index.values()):
        raise RestoreConflict("upload identifier is already in use")
    index_rows = dict(current_index)
    for ident, info in metadata["uploads"].items():
        content = decoded[("upload", ident)]
        rel = _safe_relative(info["relative_path"])
        if PurePosixPath(rel).name != ident:
            raise BackupFilesError("upload path does not match its identifier")
        target = _resolve_destination(root / "uploads", rel)
        _reserve_new_path(root, target, planned)
        vision_path = root / "uploads" / ".vision" / (ident + ".txt")
        _reject_symlink_components(root, vision_path)
        if vision_path.exists() or vision_path.is_symlink():
            raise RestoreConflict("target upload vision text already exists")
        if info.get("has_vision") is True:
            _reserve_new_path(root, vision_path, planned)
            writes.append((vision_path, decoded[("upload_vision", ident)], False))
        digest = hashlib.sha256(content).hexdigest()
        storage_key = f"{owner}:{digest}"
        if storage_key in index_rows:
            raise RestoreConflict("upload index key is already in use")
        row = {
            "id": ident,
            "path": str(target),
            "mime": info["mime"],
            "size": len(content),
            "name": info["stored_name"],
            "hash": digest,
            "checksum_sha256": digest,
            "original_name": info["name"],
            "uploaded_at": info.get("uploaded_at") or "",
            "created_at": info.get("created_at") or info.get("uploaded_at") or "",
            "last_accessed": info.get("last_accessed") or info.get("uploaded_at") or "",
            "owner": owner,
        }
        if info.get("aliases"):
            row["aliases"] = list(info["aliases"])
        if info.get("width") is not None:
            row["width"] = info["width"]
        if info.get("height") is not None:
            row["height"] = info["height"]
        index_rows[storage_key] = row
        writes.append((target, content, False))
    for ident, info in metadata.get("left_out", {}).items():
        # Its row without the file: „Datei fehlt“ until „Ordner übernehmen“ finds the bytes (``myai.library.move``).
        target = _resolve_destination(root / "uploads", f"{LEFT_OUT_FOLDER}/{ident}")
        _reserve_new_path(root, target, planned)
        storage_key = f"{owner}:{info['sha256']}"
        if storage_key in index_rows:
            raise RestoreConflict("upload index key is already in use")
        row = {
            "id": ident,
            "path": str(target),
            "mime": info["mime"],
            "size": info["size"],
            "name": info["name"],
            "hash": info["sha256"],
            "checksum_sha256": info["sha256"],
            "original_name": info["name"],
            "uploaded_at": "",
            "created_at": "",
            "last_accessed": "",
            "owner": owner,
            "left_out": info["reason"],
        }
        if info["aliases"]:
            row["aliases"] = list(info["aliases"])
        index_rows[storage_key] = row
    if metadata["uploads"] or metadata.get("left_out"):
        _reserve_index_path(root, uploads_index, planned)
        index_bytes = json.dumps(index_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(index_bytes) > MAX_UPLOAD_INDEX_BYTES:
            raise BackupFilesError("restored upload index exceeds the size limit")
        writes.append((uploads_index, index_bytes, uploads_index.exists()))

    if metadata["skill_usage"]:
        usage_path = root / "skills" / "_usage.json"
        _reject_symlink_components(root, usage_path)
        usage_rows = dict(existing_skill_usage)
        for name, entry in metadata["skill_usage"].items():
            key = _skill_usage_key(owner, name)
            if key in usage_rows:
                raise RestoreConflict("skill usage key is already in use")
            usage_rows[key] = entry
        usage_bytes = json.dumps(usage_rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(usage_bytes) > MAX_UPLOAD_INDEX_BYTES:
            raise BackupFilesError("restored skill usage store exceeds the size limit")
        writes.append((usage_path, usage_bytes, usage_path.exists()))

    for row in records["gallery_images"]:
        target = _resolve_destination(root / "generated_images", row["filename"])
        _reserve_new_path(root, target, planned)
        key = ("generated_image", row["id"])
        if key in decoded:
            writes.append((target, decoded[key], False))
        elif target.exists():
            # A tombstone cannot acquire unrelated bytes already at this path.
            raise RestoreConflict("gallery tombstone filename is already in use")

    for bundle in metadata["skill_bundles"]:
        category = _safe_slug(bundle["category"])
        name = _safe_slug(bundle["name"])
        bundle_root = root / "skills" / category / name
        members = bundle["files"]
        skill_md_count = 0
        for logical_id, rel in members.items():
            rel = _safe_relative(rel)
            content = decoded[("skill_bundle", logical_id)]
            if rel == "SKILL.md":
                skill_md_count += 1
                content = _rewrite_skill_owner(content, source_owner, owner)
            target = _resolve_destination(bundle_root, rel)
            _reserve_new_path(root, target, planned)
            writes.append((target, content, False))
        if skill_md_count != 1:
            raise BackupFilesError("skill bundle must contain exactly one SKILL.md")

    _validate_plan_conflicts(writes)
    mutable_paths = tuple(path for path, _content, _replace in writes)
    return RestorePlan(data_root=root, mutable_paths=mutable_paths, _writes=tuple(writes))


def _require_owner(owner: str) -> None:
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 256:
        raise BackupFilesError("invalid owner")


def _is_upload_id(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    from myai.engine.upload_handler import is_valid_upload_id

    return is_valid_upload_id(value)


def _data_root(value: str | os.PathLike[str]) -> Path:
    root = Path(value)
    if root.is_symlink() or not root.is_dir():
        raise BackupFilesError("invalid data directory")
    return root.resolve()


def _read_upload_index(path: Path) -> dict[str, Any]:
    data_root = path.parent.parent
    _reject_symlink_components(data_root, path)
    if path.is_symlink():
        raise BackupFilesError("upload index is a symlink")
    try:
        raw = read_file_bytes(path, limit=MAX_UPLOAD_INDEX_BYTES)
    except (OSError, ValueError) as exc:
        raise BackupFilesError("upload index is unreadable") from exc
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError, BackupFilesError, RecursionError) as exc:
        raise BackupFilesError("upload index is corrupt") from exc
    if not isinstance(data, dict):
        raise BackupFilesError("upload index is not an object")
    return data


def _reject_missing_live_upload_index_backup(path: Path) -> None:
    """Do not silently skip an index that UploadHandler would recover from .bak."""
    if path.exists() or path.is_symlink():
        return
    backup = path.with_name(path.name + ".bak")
    try:
        backup.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise BackupFilesError("upload index backup is unreadable") from exc
    raise BackupFilesError("live upload index is missing while its backup exists")


def _validate_upload_index_entries(index: Mapping[str, Any], upload_root: Path) -> None:
    seen_ids: set[str] = set()
    seen_upload_ids: set[str] = set()
    for key, row in index.items():
        if not isinstance(key, str) or not key or not isinstance(row, dict):
            raise BackupFilesError("upload index contains an invalid entry")
        ident = row.get("id")
        if not _is_upload_id(ident) or ident in seen_ids:
            raise BackupFilesError("upload index contains an invalid or duplicate identifier")
        seen_ids.add(ident)
        aliases = _upload_aliases(row)
        row_ids = [ident, *aliases]
        if len(set(row_ids)) != len(row_ids) or any(upload_id in seen_upload_ids for upload_id in row_ids):
            raise BackupFilesError("upload index contains duplicate upload identifiers or aliases")
        seen_upload_ids.update(row_ids)
        owner = row.get("owner")
        if owner not in (None, ""):
            _require_owner(owner)
        digest = row.get("hash") or row.get("checksum_sha256")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise BackupFilesError("upload index contains an invalid checksum")
        if row.get("hash") not in (None, digest) or row.get("checksum_sha256") not in (None, digest):
            raise BackupFilesError("upload index checksums disagree")
        size = row.get("size")
        if type(size) is not int or size < 0:
            raise BackupFilesError("upload index contains an invalid size")
        stored_path = row.get("path")
        if not isinstance(stored_path, str) or not stored_path:
            raise BackupFilesError("upload index contains an invalid path")
        path = Path(stored_path)
        if not path.is_absolute():
            path = upload_root / path
        try:
            relative = path.relative_to(upload_root)
        except ValueError:
            raise BackupFilesError("upload index path leaves its store") from None
        rel = PurePosixPath(relative.as_posix())
        if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts) or rel.name != ident:
            raise BackupFilesError("upload index path is malformed")
        _reject_symlink_components(upload_root.parent, path)
        expected_key = f"{owner}:{digest}" if isinstance(owner, str) and owner else digest
        if key != expected_key:
            raise BackupFilesError("upload index key does not match its row")


def _check_legacy_skill_store(root: Path, owner: str, *, restoring: bool) -> None:
    path = root / "skills.json"
    _reject_symlink_components(root, path)
    if not path.exists():
        return
    if path.is_symlink():
        raise BackupFilesError("legacy skills store is a symlink")
    try:
        raw = read_file_bytes(path, limit=MAX_LEGACY_SKILLS_BYTES)
        if len(raw) > MAX_LEGACY_SKILLS_BYTES:
            raise BackupFilesError("legacy skills store exceeds the size limit")
        rows = json.loads(raw, object_pairs_hook=_unique_pairs)
    except BackupFilesError:
        raise
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise BackupFilesError("legacy skills store is corrupt") from exc
    if not isinstance(rows, list):
        raise BackupFilesError("legacy skills store is not a list")
    has_unmigrated_data = False
    for row in rows:
        if not isinstance(row, dict):
            raise BackupFilesError("legacy skills store contains an invalid entry")
        legacy_owner = row.get("owner")
        if legacy_owner in (None, ""):
            has_unmigrated_data = True
        elif not isinstance(legacy_owner, str) or len(legacy_owner) > 256:
            raise BackupFilesError("legacy skills store contains an invalid owner")
        elif legacy_owner == owner:
            has_unmigrated_data = True
    if has_unmigrated_data:
        if restoring:
            raise RestoreConflict("target has legacy or ownerless skills")
        raise BackupFilesError("legacy or ownerless skills need migration before backup")


def _check_skill_usage_store(root: Path, owner: str, *, restoring: bool) -> dict[str, Any]:
    path = root / "skills" / "_usage.json"
    _reject_symlink_components(root, path)
    if not path.exists():
        return {}
    if path.is_symlink():
        raise BackupFilesError("skill usage store is a symlink")
    try:
        raw = read_file_bytes(path, limit=MAX_UPLOAD_INDEX_BYTES)
        if len(raw) > MAX_UPLOAD_INDEX_BYTES:
            raise BackupFilesError("skill usage store exceeds the size limit")
        usage = json.loads(raw, object_pairs_hook=_unique_pairs)
    except BackupFilesError:
        raise
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise BackupFilesError("skill usage store is corrupt") from exc
    if not isinstance(usage, dict):
        raise BackupFilesError("skill usage store is not an object")
    owned_usage: dict[str, Any] = {}
    foreign_usage: dict[str, Any] = {}
    for key, value in usage.items():
        if not isinstance(key, str) or not key or not isinstance(value, dict):
            raise BackupFilesError("skill usage store contains an invalid entry")
        if key.startswith(owner + "::"):
            name = key[len(owner) + 2 :]
            prefix = owner
        else:
            prefix, separator, name = key.rpartition("::")
            if not separator:
                if restoring:
                    raise RestoreConflict("target has ownerless skill usage data")
                raise BackupFilesError("ownerless skill usage data needs migration")
        if not prefix or len(prefix) > 256 or not _SAFE_SLUG.fullmatch(name):
            raise BackupFilesError("skill usage store contains an invalid key")
        if prefix == owner:
            if restoring:
                raise RestoreConflict("target already has skill usage data")
            owned_usage[name] = value
        elif restoring:
            foreign_usage[key] = value
    return foreign_usage if restoring else owned_usage


def _check_existing_target_skills(root: Path, owner: str) -> dict[str, Any]:
    skill_root = root / "skills"
    if any(_owned_skill_dirs(skill_root, owner)):
        raise RestoreConflict("target already has skills")
    _check_legacy_skill_store(root, owner, restoring=True)
    return _check_skill_usage_store(root, owner, restoring=True)


def _skill_usage_key(owner: str, name: str) -> str:
    from myai.services.memory.skills import SkillsManager

    return SkillsManager._usage_key(name, owner)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BackupFilesError("duplicate upload index key")
        result[key] = value
    return result


def _upload_aliases(row: Mapping[str, Any]) -> list[str]:
    """Return the sync aliases of an upload, if any."""
    aliases = row.get("aliases", [])
    if not isinstance(aliases, list) or any(not _is_upload_id(alias) for alias in aliases):
        raise BackupFilesError("upload index contains invalid aliases")
    if len(set(aliases)) != len(aliases):
        raise BackupFilesError("upload index contains duplicate upload aliases")
    return aliases


def _upload_row_ids(row: Mapping[str, Any]) -> set[str]:
    ident = row.get("id")
    if not isinstance(ident, str):
        return set()
    return {ident, *_upload_aliases(row)}


def _backup_upload_ids(metadata: Mapping[str, Any]) -> set[str]:
    result: set[str] = set()
    for ident, info in metadata.get("uploads", {}).items():
        result.add(ident)
        result.update(info.get("aliases", []))
    return result


# Ablage: why a file of the person's MyAI-Ordner is not in a backup (``file_metadata.left_out``).
LEFT_CHANGED, LEFT_MISSING, LEFT_AWAY, LEFT_CLOUD = "geändert", "fehlt", "nicht erreichbar", "nur in der Cloud"
# Ablage F: over MAX_FILE_BYTES (``groß``), or no room left in the backup (``voll``: MAX_FILES, MAX_TOTAL_FILE_BYTES).
LEFT_LARGE, LEFT_FULL = "groß", "voll"
LEFT_REASONS = (LEFT_CHANGED, LEFT_MISSING, LEFT_AWAY, LEFT_CLOUD, LEFT_LARGE, LEFT_FULL)


class _LeftOut(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _named_upload_ids(metadata: Mapping[str, Any]) -> set[str]:
    """The uploads a backup has, and those it names as left out: a chat may still name them."""
    result = _backup_upload_ids(metadata)
    for ident, info in metadata.get("left_out", {}).items():
        result.add(ident)
        result.update(info.get("aliases", []))
    return result


class _Budget:
    """How many files and bytes a backup holds so far (MAX_FILES, MAX_TOTAL_FILE_BYTES)."""

    def __init__(self) -> None:
        self.count = 0
        self.total = 0

    def fits(self, size: int, count: int = 1) -> bool:
        return self.count + count <= MAX_FILES and self.total + size <= MAX_TOTAL_FILE_BYTES

    def take(self, size: int, count: int = 1) -> None:
        self.count += count
        self.total += size

    def charge(self, size: int) -> None:
        """A file that must go in (a skill): no room is an error."""
        _check_file_budget(self.count + 1, self.total + size)
        self.take(size)


# Where a restore keeps the row of an upload the backup left out: no file lies there until „Ordner übernehmen“
# finds its bytes in the old MyAI-Ordner (the row's ``left_out`` names why it is missing).
LEFT_OUT_FOLDER = "ausgelassen"


def _left(row: Mapping[str, Any], name: str, reason: str) -> dict[str, Any]:
    """A left-out upload as ``file_metadata.left_out`` keeps it: enough for a row without its file after a
    restore (MyAI's version: SHA-256 and size), so that its bytes can be found again."""
    return {
        "name": name,
        "reason": reason,
        "aliases": _upload_aliases(row),
        "sha256": row.get("checksum_sha256") or row.get("hash"),
        "size": row.get("size"),
        "mime": _metadata_text(row.get("mime") or "application/octet-stream", "upload mime", 255),
    }


def _without_file(upload_root: Path, row: Mapping[str, Any], ident: str) -> bool:
    """A row a restore wrote without its file (``left_out``) whose file is still not there."""
    if row.get("left_out") not in LEFT_REASONS:
        return False
    return not (upload_root / _indexed_relative(upload_root, row.get("path"), ident)).exists()


def _too_large(size: Any) -> bool:
    return type(size) is int and size > MAX_FILE_BYTES


def _size_of(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def image_name(row: Mapping[str, Any]) -> str:
    """A gallery picture as the gallery names it (its ``prompt``), else its stored file name."""
    shown = " ".join(str(row.get("prompt") or "").split())[:200]
    return shown or str(row.get("filename") or "Bild")[:200]


def _located(kind: str, ident: str) -> Path | None:
    """The file in the person's MyAI-Ordner (``myai.library``), or None; _LeftOut if it is not there."""
    from myai.library import cloud, place, store

    found = store.locate(kind, ident)
    if found is None:
        return None
    if place.status()[0] != place.REACHABLE:
        raise _LeftOut(LEFT_AWAY)
    if not store.holds(found) or not found.is_file():
        raise _LeftOut(LEFT_MISSING)
    if cloud.online_only(found):
        raise _LeftOut(LEFT_CLOUD)  # a backup never fetches a placeholder from the cloud
    return found


def _indexed_relative(root: Path, value: Any, ident: str) -> str:
    if not isinstance(value, str) or not value:
        raise BackupFilesError("owned upload has no indexed path")
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    try:
        rel = PurePosixPath(path.relative_to(root).as_posix())
    except ValueError:
        raise BackupFilesError("indexed upload path is outside uploads") from None
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts) or rel.name != ident:
        raise BackupFilesError("invalid indexed upload path")
    return rel.as_posix()


def _resolve_indexed_source(root: Path, value: Any, ident: str) -> Path:
    if not isinstance(value, str) or not value:
        raise BackupFilesError("owned upload has no indexed path")
    root_real = root.resolve()
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    try:
        rel = path.relative_to(root)
    except ValueError:
        raise BackupFilesError("indexed upload path is outside uploads") from None
    rel = PurePosixPath(rel.as_posix())
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts) or rel.name != ident:
        raise BackupFilesError("invalid indexed upload path")
    _reject_symlink_components(root, path)
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise BackupFilesError("indexed upload is missing") from exc
    if not _is_inside(root_real, resolved):
        raise BackupFilesError("indexed upload path is outside uploads")
    if not resolved.is_file():
        raise BackupFilesError("indexed upload is not a regular file")
    return resolved


def _resolve_child(root: Path, filename: str) -> Path:
    if root.is_symlink():
        raise BackupFilesError("file store is a symlink")
    path = root / filename
    return _resolve_existing_path(root, path)


def _resolve_existing_path(root: Path, path: Path) -> Path:
    try:
        root_real = root.resolve(strict=True)
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise BackupFilesError("referenced file is missing") from exc
    if not _is_inside(root_real, resolved):
        raise BackupFilesError("referenced file is outside its store")
    _reject_symlink_components(root, path)
    if not resolved.is_file():
        raise BackupFilesError("referenced path is not a regular file")
    return resolved


def _reject_symlink_components(root: Path, path: Path) -> None:
    root_abs = Path(os.path.abspath(root))
    path_abs = Path(os.path.abspath(path))
    try:
        rel = path_abs.relative_to(root_abs)
    except ValueError:
        raise BackupFilesError("path is outside its store") from None
    current = root_abs
    if current.is_symlink():
        raise BackupFilesError("store path is a symlink")
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            raise BackupFilesError("file path contains a symlink")


def _is_inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _read_bounded(path: Path) -> bytes:
    try:
        if protects_file(path):
            return read_file_bytes(path, limit=MAX_FILE_BYTES)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise BackupFilesError("referenced path is not a regular file")
            content = handle.read(MAX_FILE_BYTES + 1)
    except BackupFilesError:
        raise
    except (OSError, ValueError) as exc:
        raise BackupFilesError("referenced file is unreadable") from exc
    if len(content) > MAX_FILE_BYTES:
        raise BackupFilesError("referenced file exceeds the size limit")
    return content


def _file_entry(kind: str, ident: str, content: bytes) -> dict[str, str]:
    return {
        "kind": kind,
        "logical_id": ident,
        "sha256": hashlib.sha256(content).hexdigest(),
        "content_base64": base64.b64encode(content).decode("ascii"),
    }


def _validate_vision_text(content: bytes) -> None:
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BackupFilesError("upload vision text is not UTF-8") from exc


def _check_file_budget(count: int, total: int) -> None:
    if count > MAX_FILES or total > MAX_TOTAL_FILE_BYTES:
        raise BackupFilesError("backup file payload exceeds the size limit")


def _metadata_text(value: Any, label: str, cap: int) -> str:
    if not isinstance(value, str) or len(value) > cap or "\x00" in value:
        raise BackupFilesError(f"invalid {label}")
    return value


def _optional_text(value: Any, label: str, cap: int) -> str | None:
    if value is None:
        return None
    return _metadata_text(value, label, cap)


def _optional_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise BackupFilesError(f"invalid {label}")
    return value


def _safe_filename(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 255 or value in ("", ".", ".."):
        raise BackupFilesError("invalid filename")
    if Path(value).name != value or "/" in value or "\\" in value or "\x00" in value:
        raise BackupFilesError("invalid filename")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}", value):
        raise BackupFilesError("invalid filename")
    return value


def _safe_relative(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024 or "\\" in value or "\x00" in value:
        raise BackupFilesError("invalid relative file path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise BackupFilesError("invalid relative file path")
    if path.as_posix() != value or any(
        len(part.encode("utf-8")) > 255
        or part[-1:] in {".", " "}
        or any(ord(char) < 32 or char in '<>:"|?*' for char in part)
        for part in path.parts
    ):
        raise BackupFilesError("invalid relative file path")
    return value


def _safe_slug(value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_SLUG.fullmatch(value):
        raise BackupFilesError("invalid skill slug")
    return value


def _read_skill_frontmatter(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise BackupFilesError("skill metadata is missing or unsafe")
    try:
        if protects_file(path):
            # AES-GCM authenticates the entire file before its header can be read.
            import io

            handle = io.BytesIO(_read_bounded(path))
        else:
            handle = open(path, "rb")
        with handle:
            raw = bytearray()
            closed = False
            while len(raw) <= MAX_SKILL_HEADER_BYTES:
                line = handle.readline(MAX_SKILL_HEADER_BYTES + 1 - len(raw))
                if not line:
                    break
                raw.extend(line)
                if line.rstrip(b"\r\n") == b"---" and len(raw) > len(line):
                    closed = True
                    break
    except OSError as exc:
        raise BackupFilesError("skill metadata is unreadable") from exc
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BackupFilesError("skill metadata is not UTF-8") from exc
    if not text.startswith("---") or not closed or "\n---" not in text[3:]:
        if len(raw) > MAX_SKILL_HEADER_BYTES:
            raise BackupFilesError("skill metadata exceeds the size limit")
        raise BackupFilesError("skill metadata frontmatter is missing or corrupt")
    frontmatter = _parse_skill_frontmatter(text)
    if (
        not isinstance(frontmatter, dict)
        or not isinstance(frontmatter.get("owner"), str)
        or not frontmatter.get("owner")
    ):
        raise BackupFilesError("skill metadata has no owner")
    return frontmatter


def _owned_skill_dirs(root: Path, owner: str):
    if not root.exists() and not root.is_symlink():
        return
    if root.is_symlink() or not root.is_dir():
        raise BackupFilesError("skills store is unsafe")
    found: list[tuple[Path, tuple[str, ...], dict[str, Any]]] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(name for name in dirs if not (current_path / name).is_symlink())
        if "SKILL.md" not in files:
            continue
        skill_file = current_path / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            raise BackupFilesError("skill metadata is unsafe")
        parts = skill_file.relative_to(root).parts
        # Read only the bounded frontmatter needed to identify ownership. In
        # particular, never open the body of a foreign, noncanonical skill.
        fm = _read_skill_frontmatter(skill_file)
        found.append((skill_file, parts, fm))

    owned: list[tuple[str, str, Path, dict[str, Any]]] = []
    for skill_file, parts, fm in found:
        canonical = (
            len(parts) == 3
            and parts[-1] == "SKILL.md"
            and bool(_SAFE_SLUG.fullmatch(parts[0]))
            and bool(_SAFE_SLUG.fullmatch(parts[1]))
        )
        if fm.get("owner") != owner:
            continue
        if not canonical:
            raise BackupFilesError("owned skill has a noncanonical or nested SKILL.md path")
        category, name = parts[:2]
        owned.append((category, name, skill_file.parent, fm))

    for _category, _name, skill_dir, _fm in owned:
        for skill_file, _parts, _frontmatter in found:
            if skill_file != skill_dir / "SKILL.md" and skill_file.is_relative_to(skill_dir):
                raise BackupFilesError("owned skill bundle contains a nested SKILL.md")
    yield from owned


def _walk_owned_bundle(root: Path):
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs.sort()
        files.sort()
        for directory in list(dirs):
            path = current_path / directory
            if path.is_symlink():
                raise BackupFilesError("owned skill bundle contains a symlink")
        for filename in files:
            path = current_path / filename
            if path.is_symlink() or not path.is_file():
                raise BackupFilesError("owned skill bundle contains an unsafe file")
            rel = _safe_relative(path.relative_to(root).as_posix())
            yield rel, path


def _bundle_id(category: str, name: str) -> str:
    return hashlib.sha256(f"{category}\0{name}".encode("utf-8")).hexdigest()


def _skill_file_id(owner: str, bundle_id: str, rel: str) -> str:
    return hashlib.sha256(f"{owner}\0{bundle_id}\0{rel}".encode("utf-8")).hexdigest()


def _validate_skill_owner(content: bytes, owner: str) -> None:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BackupFilesError("skill metadata is not UTF-8") from exc
    if len(content) > MAX_FILE_BYTES:
        raise BackupFilesError("skill metadata is too large")
    frontmatter = _parse_skill_frontmatter(text)
    if frontmatter.get("owner") != owner:
        raise BackupFilesError("skill owner mismatch")


def _validate_metadata(metadata: Any) -> str:
    if not isinstance(metadata, dict) or set(metadata) - {"left_out", "left_out_images"} != {
        "version",
        "source_owner",
        "uploads",
        "generated_images",
        "skill_bundles",
        "skill_usage",
    }:
        raise BackupFilesError("invalid file metadata")
    _validate_left_out(metadata.get("left_out", {}), metadata.get("uploads"))
    _validate_unique_upload_ids(metadata)
    _validate_left_out_images(metadata.get("left_out_images", {}), metadata.get("generated_images"))
    if type(metadata["version"]) is not int or metadata["version"] != _METADATA_VERSION:
        raise BackupFilesError("unsupported file metadata version")
    source_owner = metadata["source_owner"]
    _require_owner(source_owner)
    if (
        not isinstance(metadata["uploads"], dict)
        or not isinstance(metadata["generated_images"], dict)
        or not isinstance(metadata["skill_bundles"], list)
        or not isinstance(metadata["skill_usage"], dict)
    ):
        raise BackupFilesError("invalid file metadata collections")
    if any(not isinstance(bundle, dict) for bundle in metadata["skill_bundles"]):
        raise BackupFilesError("invalid skill bundle metadata")
    file_count = len(metadata["uploads"]) + len(metadata["generated_images"])
    file_count += sum(len(bundle.get("files", {})) for bundle in metadata["skill_bundles"])
    if file_count > MAX_FILES:
        raise BackupFilesError("too many backup files")
    usage_size = 0
    for name, value in metadata["skill_usage"].items():
        _safe_slug(name)
        if not isinstance(value, dict):
            raise BackupFilesError("invalid skill usage metadata")
        try:
            encoded = json.dumps(value, ensure_ascii=True, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise BackupFilesError("invalid skill usage metadata") from exc
        usage_size += len(encoded) + len(name.encode("utf-8"))
        if usage_size > MAX_UPLOAD_INDEX_BYTES:
            raise BackupFilesError("skill usage metadata exceeds the size limit")
    return source_owner


def validate_files(files: Any, *, records: Mapping[str, Any], source_owner: str | None = None) -> None:
    """Validate all file entries and references without reading the target store."""
    _validated_inputs(files, records, source_owner=source_owner)


def _validated_inputs(files: Any, records: Mapping[str, Any], *, source_owner: str | None = None):
    if not isinstance(records, Mapping):
        raise BackupFilesError("invalid backup records")
    metadata = records.get("file_metadata")
    record_owner = _validate_metadata(metadata)
    if source_owner is not None and record_owner != source_owner:
        raise BackupFilesError("file metadata source owner mismatch")
    for table in ("sessions", "projects", "notes", "calendars", "documents", "gallery_albums"):
        rows = records.get(table, [])
        if not isinstance(rows, list):
            raise BackupFilesError("invalid owner record list")
        for row in rows:
            if not isinstance(row, dict) or row.get("owner") != record_owner:
                raise BackupFilesError("file metadata source owner mismatch")
    decoded = _decode_file_entries(files)
    _validate_metadata_files(metadata, decoded)
    gallery_rows = _validate_gallery_records(records, record_owner, decoded)
    _validate_skill_payloads(metadata, decoded, record_owner)
    _validate_missing_upload_references(records, _named_upload_ids(metadata))
    _validate_missing_image_references(
        records,
        {row["filename"] for row in gallery_rows.values()},
        set(gallery_rows),
    )
    return metadata, record_owner, decoded


def _decode_file_entries(files: Any) -> dict[tuple[str, str], bytes]:
    if not isinstance(files, list) or len(files) > MAX_FILES:
        raise BackupFilesError("invalid backup file list")
    decoded: dict[tuple[str, str], bytes] = {}
    total = 0
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != _FILE_FIELDS:
            raise BackupFilesError("invalid backup file entry")
        kind, ident = entry["kind"], entry["logical_id"]
        digest, encoded = entry["sha256"], entry["content_base64"]
        if (
            not isinstance(kind, str)
            or kind not in {"upload", "upload_vision", "generated_image", "skill_bundle"}
            or not isinstance(ident, str)
            or not _LOGICAL_ID.fullmatch(ident)
        ):
            raise BackupFilesError("invalid backup file identifier")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or not isinstance(encoded, str):
            raise BackupFilesError("invalid backup file integrity metadata")
        if len(encoded) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise BackupFilesError("backup file exceeds the size limit")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BackupFilesError("invalid backup file encoding") from exc
        if len(content) > MAX_FILE_BYTES or hashlib.sha256(content).hexdigest() != digest:
            raise BackupFilesError("backup file integrity check failed")
        key = (kind, ident)
        if key in decoded:
            raise BackupFilesError("duplicate backup file identifier")
        decoded[key] = content
        total += len(content)
        _check_file_budget(len(decoded), total)
    return decoded


def _validate_metadata_files(metadata: dict[str, Any], decoded: dict[tuple[str, str], bytes]) -> None:
    expected: set[tuple[str, str]] = set()
    upload_fields = {
        "relative_path",
        "name",
        "stored_name",
        "mime",
        "uploaded_at",
        "created_at",
        "last_accessed",
        "width",
        "height",
        "aliases",
    }
    for ident, info in metadata["uploads"].items():
        if not _is_upload_id(ident) or not isinstance(info, dict):
            raise BackupFilesError("invalid upload file metadata")
        _upload_aliases(info)
        if set(info) == upload_fields | {"has_vision"}:
            key = ("upload_vision", ident)
            if info["has_vision"] is not True or key not in decoded:
                raise BackupFilesError("invalid upload vision metadata")
            _validate_vision_text(decoded[key])
            expected.add(key)
        elif set(info) != upload_fields:
            raise BackupFilesError("invalid upload file metadata")
        rel = _safe_relative(info["relative_path"])
        if PurePosixPath(rel).name != ident:
            raise BackupFilesError("upload identifier/path mismatch")
        for key, cap in (("name", 512), ("stored_name", 512), ("mime", 255)):
            _metadata_text(info[key], f"upload {key}", cap)
        for key in ("uploaded_at", "created_at", "last_accessed"):
            _optional_text(info[key], key, 128)
        _optional_int(info["width"], "upload width")
        _optional_int(info["height"], "upload height")
        expected.add(("upload", ident))

    for ident, info in metadata["generated_images"].items():
        if (
            not isinstance(ident, str)
            or not _LOGICAL_ID.fullmatch(ident)
            or not isinstance(info, dict)
            or set(info) != {"filename"}
        ):
            raise BackupFilesError("invalid generated image metadata")
        _safe_filename(info["filename"])
        expected.add(("generated_image", ident))

    seen_bundles: set[str] = set()
    for bundle in metadata["skill_bundles"]:
        if not isinstance(bundle, dict) or set(bundle) != {"bundle_id", "category", "name", "files"}:
            raise BackupFilesError("invalid skill bundle metadata")
        bundle_id = bundle["bundle_id"]
        category = _safe_slug(bundle["category"])
        name = _safe_slug(bundle["name"])
        if not isinstance(bundle_id, str) or bundle_id != _bundle_id(category, name) or bundle_id in seen_bundles:
            raise BackupFilesError("invalid or duplicate skill bundle identifier")
        seen_bundles.add(bundle_id)
        members = bundle["files"]
        if not isinstance(members, dict) or not members:
            raise BackupFilesError("empty skill bundle")
        paths: set[str] = set()
        has_skill_md = False
        for ident, rel in members.items():
            if not isinstance(ident, str) or not _LOGICAL_ID.fullmatch(ident):
                raise BackupFilesError("invalid skill bundle file identifier")
            rel = _safe_relative(rel)
            if PurePosixPath(rel).name == "SKILL.md" and rel != "SKILL.md":
                raise BackupFilesError("skill bundle contains a nested SKILL.md")
            if ident != _skill_file_id(metadata["source_owner"], bundle_id, rel):
                raise BackupFilesError("skill file identifier does not match its metadata")
            if rel in paths:
                raise BackupFilesError("duplicate skill bundle relative path")
            paths.add(rel)
            has_skill_md |= rel == "SKILL.md"
            expected.add(("skill_bundle", ident))
        if not has_skill_md:
            raise BackupFilesError("skill bundle lacks SKILL.md")

    if expected != set(decoded):
        raise BackupFilesError("backup files do not match file metadata")


def _validate_skill_payloads(
    metadata: dict[str, Any], decoded: dict[tuple[str, str], bytes], source_owner: str
) -> None:
    for bundle in metadata["skill_bundles"]:
        for ident, rel in bundle["files"].items():
            if rel == "SKILL.md":
                _validate_skill_owner(decoded[("skill_bundle", ident)], source_owner)


def _gallery_rows(records: Mapping[str, Any], owner: str) -> dict[str, dict[str, Any]]:
    rows = records.get("gallery_images")
    if not isinstance(rows, list):
        raise BackupFilesError("gallery image records are missing")
    by_id = {}
    filenames = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("owner") != owner:
            raise BackupFilesError("gallery image owner mismatch")
        ident = row.get("id")
        if not isinstance(ident, str) or not _LOGICAL_ID.fullmatch(ident) or ident in by_id:
            raise BackupFilesError("invalid or duplicate gallery image record")
        filename = _safe_filename(row.get("filename"))
        if filename in filenames:
            raise BackupFilesError("duplicate gallery image filename")
        filenames.add(filename)
        by_id[ident] = row
    return by_id


def _validate_gallery_records(
    records: Mapping[str, Any], source_owner: str, decoded: dict[tuple[str, str], bytes]
) -> dict[str, dict]:
    by_id = _gallery_rows(records, source_owner)
    file_metadata = records["file_metadata"]
    expected_ids = {ident for ident, row in by_id.items() if row.get("is_active") is not False}
    left_out = set(file_metadata.get("left_out_images", {}))
    if not left_out <= expected_ids:
        raise BackupFilesError("a left out image is no active gallery record")
    if expected_ids - left_out != {ident for kind, ident in decoded if kind == "generated_image"}:
        raise BackupFilesError("gallery records and image files do not match")
    for ident, info in file_metadata["generated_images"].items():
        row = by_id[ident]
        if row.get("filename") != info["filename"]:
            raise BackupFilesError("gallery image filename mismatch")
        content = decoded[("generated_image", ident)]
        if row.get("file_hash") and row["file_hash"] != hashlib.sha256(content).hexdigest():
            raise BackupFilesError("gallery image checksum mismatch")
        if row.get("file_size") is not None and (type(row["file_size"]) is not int or row["file_size"] != len(content)):
            raise BackupFilesError("gallery image size mismatch")
    # A known owner-scoped deletion keeps historical links meaningful even
    # though opening the deleted image still returns 404 after a restore.
    return by_id


def _version_messages(table: str, row: Any) -> list[Any]:
    """CA1: the messages kept in a stored chat version are checked like the shown ones."""
    if table != "chat_message_versions" or not isinstance(row, dict):
        return [row]
    from myai.chat_versions import stored_messages

    try:
        return [
            {"content": item["content"], "meta_data": item["metadata"]} for item in stored_messages(row["messages"])
        ]
    except (KeyError, ValueError):
        raise BackupFilesError("invalid stored chat version") from None


def referenced_upload_ids(records: Mapping[str, Any]) -> set[str]:
    """Every uploaded file the records of a backup refer to (chats, versions, notes, memories, project sources).

    Also used where a file is removed (myai.chat_delete): a file this finds must stay, or no backup could be made.
    """
    from myai.engine.upload_handler import extract_internal_upload_ids
    from myai.base.attachment_refs import attachment_refs_from_metadata

    referenced: set[str] = set()
    for table, rows in records.items():
        if table in {"file_metadata", "preferences"}:
            continue
        if not isinstance(rows, list):
            continue
        for row in (item for stored in rows for item in _version_messages(table, stored)):
            if not isinstance(row, dict):
                raise BackupFilesError("invalid record for file reference check")
            if table == "project_sources":
                if row.get("kind") == "file":
                    referenced.add(row["reference"])
                continue
            for field, value in row.items():
                if field in {"meta_data", "metadata", "items"} and isinstance(value, str) and value:
                    try:
                        value = json.loads(value)
                    except (json.JSONDecodeError, RecursionError):
                        if field in {"meta_data", "metadata"}:
                            raise BackupFilesError("invalid message metadata with file references") from None
                if field in {"meta_data", "metadata"} and isinstance(value, dict):
                    value.pop("thinking", None)  # what a model thought names files, it does not hold them
                    referenced.update(
                        str(ref.get("attachment_id") or "").strip()
                        for ref in attachment_refs_from_metadata(value)
                        if ref.get("attachment_id")
                    )
                referenced.update(extract_internal_upload_ids(value))
    return referenced


def _validate_left_out(left_out: Any, uploads: Any) -> None:
    """``left_out``: {upload id: {name, reason, aliases, sha256, size, mime}} – never an upload the backup also
    has; a restore writes its row without the file."""
    if not isinstance(left_out, dict) or len(left_out) > 100_000:
        raise BackupFilesError("invalid left out uploads")
    for ident, info in left_out.items():
        if (
            not _is_upload_id(ident)
            or (isinstance(uploads, dict) and ident in uploads)
            or not isinstance(info, dict)
            or set(info) != {"name", "reason", "aliases", "sha256", "size", "mime"}
            or not isinstance(info["name"], str)
            or len(info["name"]) > 512
            or info["reason"] not in LEFT_REASONS
            or not isinstance(info["aliases"], list)
            or any(not _is_upload_id(alias) for alias in info["aliases"])
            or not isinstance(info["sha256"], str)
            or not _SHA256.fullmatch(info["sha256"])
            or type(info["size"]) is not int
            or info["size"] < 0
            or not isinstance(info["mime"], str)
            or len(info["mime"]) > 255
        ):
            raise BackupFilesError("invalid left out uploads")


def _validate_unique_upload_ids(metadata: Mapping[str, Any]) -> None:
    """Every identifier and alias of an upload, included or left out, names one file only."""
    named: list[Any] = []
    for group in ("uploads", "left_out"):
        entries = metadata.get(group, {})
        if not isinstance(entries, dict):
            continue
        for ident, info in entries.items():
            named.append(ident)
            aliases = info.get("aliases", []) if isinstance(info, dict) else []
            named.extend(aliases if isinstance(aliases, list) else [])
    if any(not isinstance(ident, str) for ident in named) or len(set(named)) != len(named):
        raise BackupFilesError("duplicate upload identifiers or aliases in file metadata")


def _validate_left_out_images(left_out: Any, images: Any) -> None:
    """``left_out_images``: {gallery image id: {name, reason}} – an active picture of the records whose file the
    backup does not have (never one it also has)."""
    if not isinstance(left_out, dict) or len(left_out) > 100_000:
        raise BackupFilesError("invalid left out images")
    for ident, info in left_out.items():
        if (
            not isinstance(ident, str)
            or not _LOGICAL_ID.fullmatch(ident)
            or (isinstance(images, dict) and ident in images)
            or not isinstance(info, dict)
            or set(info) != {"name", "reason"}
            or not isinstance(info["name"], str)
            or len(info["name"]) > 512
            or info["reason"] not in LEFT_REASONS
        ):
            raise BackupFilesError("invalid left out images")


def _validate_missing_upload_references(records: Mapping[str, Any], upload_ids: set[str]) -> None:
    if not referenced_upload_ids(records) <= upload_ids:
        raise BackupFilesError("a referenced upload file is missing")


def _validate_missing_image_references(records: Mapping[str, Any], filenames: set[str], ids: set[str]) -> None:
    references: set[str] = set()
    id_references: set[str] = set()
    for table, rows in records.items():
        if table in {"file_metadata", "preferences"} or not isinstance(rows, list):
            continue
        for row in (item for stored in rows for item in _version_messages(table, stored)):
            if not isinstance(row, dict):
                continue
            for field, value in row.items():
                if field in {"meta_data", "metadata", "items"} and isinstance(value, str) and value:
                    try:
                        value = json.loads(value)
                    except (json.JSONDecodeError, RecursionError):
                        if field in {"meta_data", "metadata"}:
                            raise BackupFilesError("invalid message metadata with image references") from None
                if field in {"meta_data", "metadata"} and isinstance(value, dict):
                    value.pop("thinking", None)
                references.update(_extract_image_references(value, _IMAGE_REFERENCE))
                id_references.update(_extract_image_references(value, _IMAGE_ID_REFERENCE))
    if not references <= filenames or not id_references <= ids:
        raise BackupFilesError("a referenced generated image is missing")


def _extract_image_references(value: Any, pattern: re.Pattern) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_extract_image_references(item, pattern) for item in value.values())) if value else set()
    if isinstance(value, (list, tuple, set)):
        return set().union(*(_extract_image_references(item, pattern) for item in value)) if value else set()
    if not isinstance(value, str) or not value:
        return set()
    return set(pattern.findall(value))


def _resolve_destination(base: Path, relative: str) -> Path:
    relative = _safe_relative(relative)
    target = base.joinpath(*PurePosixPath(relative).parts)
    try:
        target.relative_to(base)
    except ValueError:
        raise BackupFilesError("restore path leaves its destination") from None
    return target


def _reserve_new_path(root: Path, target: Path, planned: set[Path]) -> None:
    target_abs = Path(os.path.abspath(target))
    root_abs = Path(os.path.abspath(root))
    try:
        target_abs.relative_to(root_abs)
    except ValueError:
        raise BackupFilesError("restore path leaves data directory") from None
    if target_abs in planned:
        raise BackupFilesError("duplicate restore destination")
    planned.add(target_abs)
    current = root_abs
    if current.is_symlink():
        raise BackupFilesError("data directory path is a symlink")
    for part in target_abs.relative_to(root_abs).parts:
        current = current / part
        if current.is_symlink():
            raise BackupFilesError("restore path contains a symlink")


def _reserve_index_path(root: Path, path: Path, planned: set[Path]) -> None:
    target_abs = Path(os.path.abspath(path))
    if target_abs in planned:
        raise BackupFilesError("duplicate restore destination")
    planned.add(target_abs)
    _reject_symlink_components(root, target_abs)


def _validate_plan_conflicts(writes: list[tuple[Path, bytes, bool]]) -> None:
    for path, _content, replace_existing in writes:
        if path.exists() and not replace_existing:
            raise RestoreConflict("restore file already exists")
        if path.is_symlink():
            raise BackupFilesError("restore destination is a symlink")


def _rewrite_skill_owner(content: bytes, source_owner: str, target_owner: str) -> bytes:
    _validate_skill_owner(content, source_owner)
    text = content.decode("utf-8")
    boundary = text.find("\n---", 3)
    if boundary < 0:
        raise BackupFilesError("skill metadata frontmatter is missing")
    header, body = text[:boundary], text[boundary:]
    frontmatter = _parse_skill_frontmatter(text)
    if frontmatter.get("owner") != source_owner:
        raise BackupFilesError("skill owner mismatch")
    lines = header.splitlines()
    found = False
    if "\n" in target_owner or "\r" in target_owner:
        raise BackupFilesError("target owner cannot be represented in skill metadata")
    if '"' not in target_owner:
        encoded_owner = f'"{target_owner}"'
    elif "'" not in target_owner:
        # The application parser removes the surrounding quote characters but
        # does not decode escapes, so choose a delimiter that is absent.
        encoded_owner = f"'{target_owner}'"
    else:
        raise BackupFilesError("target owner cannot be represented in skill metadata")
    for index, line in enumerate(lines):
        if re.match(r"^owner\s*:", line):
            lines[index] = f"owner: {encoded_owner}"
            found = True
            break
    if not found:
        raise BackupFilesError("skill metadata owner is missing")
    rewritten = "\n".join(lines) + body
    # Keep this check tied to the actual SkillsManager format parser. Its
    # quoted-scalar behavior intentionally differs from json.loads.
    from myai.services.memory.skill_format import parse_frontmatter

    parsed, _body = parse_frontmatter(rewritten)
    if parsed.get("owner") != target_owner:
        raise BackupFilesError("target owner cannot be represented in skill metadata")
    return rewritten.encode("utf-8")


def _parse_skill_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        raise BackupFilesError("skill metadata frontmatter is missing or corrupt")
    end = text.find("\n---", 3)
    if end < 0:
        raise BackupFilesError("skill metadata frontmatter is missing or corrupt")
    if end > MAX_SKILL_HEADER_BYTES:
        raise BackupFilesError("skill metadata exceeds the size limit")
    seen: set[str] = set()
    for line in text[3:end].lstrip("\n").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$", line)
        if not match:
            continue
        key, _raw = match.groups()
        if key in seen:
            raise BackupFilesError("duplicate skill metadata key")
        seen.add(key)

    # The SkillsManager parser defines the stored format's actual scalar
    # semantics (including its quote stripping and literal backslashes).
    from myai.services.memory.skill_format import parse_frontmatter

    try:
        result, _body = parse_frontmatter(text)
    except Exception as exc:
        raise BackupFilesError("skill metadata frontmatter is corrupt") from exc
    return result
