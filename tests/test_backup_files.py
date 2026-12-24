from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


import myai.backup_files as backup_files_module
from myai.backup_files import (
    LEFT_FULL,
    LEFT_LARGE,
    BackupFilesError,
    MAX_FILE_BYTES,
    RestoreConflict,
    collect_files,
    left_out_files,
    left_out_preview,
    prepare_files,
    validate_files,
)


SOURCE_OWNER = "source-user"
TARGET_OWNER = "restored-user"
UPLOAD_ID = "a" * 32 + ".txt"
IMAGE_ID = "b3dd170f-a2f0-4bf4-9033-9a64641839e7"


def _skill(path: Path, owner: str, *, name: str = "quick-skill", category: str = "general") -> None:
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: synthetic\ncategory: {category}\nowner: {owner}\n---\n\n# Body\n",
        encoding="utf-8",
    )


def _source_data(root: Path) -> dict:
    root.mkdir()
    upload_dir = root / "uploads" / "2026" / "11" / "10"
    upload_dir.mkdir(parents=True)
    upload_data = b"synthetic upload bytes\x00"
    upload_path = upload_dir / UPLOAD_ID
    upload_path.write_bytes(upload_data)
    upload_hash = hashlib.sha256(upload_data).hexdigest()
    upload_row = {
        "id": UPLOAD_ID,
        "path": str(upload_path),
        "mime": "text/plain",
        "size": len(upload_data),
        "name": "report.txt",
        "hash": upload_hash,
        "checksum_sha256": upload_hash,
        "original_name": "Quarterly report.txt",
        "uploaded_at": "2026-11-10T10:00:00",
        "created_at": "2026-11-10T10:00:00",
        "last_accessed": "2026-11-10T10:00:00",
        "owner": SOURCE_OWNER,
        "client_ip": "192.0.2.10",
    }
    foreign_id = "c" * 32 + ".txt"
    foreign_path = root / "uploads" / "2026" / "11" / "09" / foreign_id
    foreign_path.parent.mkdir(parents=True)
    foreign_data = b"foreign user bytes must not be exported"
    foreign_path.write_bytes(foreign_data)
    foreign_hash = hashlib.sha256(foreign_data).hexdigest()
    foreign_row = {
        "id": foreign_id,
        "path": str(foreign_path),
        "mime": "text/plain",
        "size": len(foreign_data),
        "name": foreign_id,
        "hash": foreign_hash,
        "checksum_sha256": foreign_hash,
        "owner": "other-user",
    }
    (root / "uploads" / "uploads.json").write_text(
        json.dumps({f"{SOURCE_OWNER}:{upload_hash}": upload_row, f"other-user:{foreign_hash}": foreign_row}),
        encoding="utf-8",
    )

    image_data = b"synthetic png bytes"
    image_dir = root / "generated_images"
    image_dir.mkdir()
    filename = "d" * 32 + ".png"
    (image_dir / filename).write_bytes(image_data)
    image_row = {
        "id": IMAGE_ID,
        "filename": filename,
        "owner": SOURCE_OWNER,
        "session_id": None,
        "album_id": None,
        "file_hash": hashlib.sha256(image_data).hexdigest(),
        "file_size": len(image_data),
    }

    skills = root / "skills"
    _skill(skills / "general" / "quick-skill", SOURCE_OWNER)
    (skills / "general" / "quick-skill" / "references").mkdir()
    (skills / "general" / "quick-skill" / "references" / "guide.txt").write_text("own reference", encoding="utf-8")
    foreign = skills / "general" / "foreign-skill"
    _skill(foreign, "other-user", name="foreign-skill")
    (foreign / "secret-link").symlink_to(root / "must-not-read")

    return {
        "gallery_images": [image_row],
        "chat_messages": [
            {
                "content": f"See attachment odysseus://attachment/{UPLOAD_ID}",
                "meta_data": json.dumps({"attachments": [{"id": UPLOAD_ID}]}),
            }
        ],
        "notes": [
            {
                "owner": SOURCE_OWNER,
                "image_url": f"/api/upload/{UPLOAD_ID}",
                "items": json.dumps([{"text": f"Attached /api/upload/{UPLOAD_ID}"}]),
            }
        ],
        "documents": [],
        "document_versions": [],
    }


def test_collect_is_owner_scoped_and_index_bound(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)

    assert {(entry["kind"], entry["logical_id"]) for entry in files} == {
        ("upload", UPLOAD_ID),
        ("generated_image", IMAGE_ID),
    } | {("skill_bundle", ident) for bundle in metadata["skill_bundles"] for ident in bundle["files"]}
    assert len(metadata["skill_bundles"]) == 1
    assert metadata["uploads"][UPLOAD_ID]["name"] == "Quarterly report.txt"
    assert "client_ip" not in json.dumps(metadata)
    assert "foreign" not in {rel for rel in metadata["skill_bundles"][0]["files"].values()}


@pytest.mark.parametrize("version", [1, 2, 3, 4.0, 5])
def test_file_metadata_requires_current_version(tmp_path: Path, version) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    with pytest.raises(BackupFilesError, match="unsupported file metadata version"):
        validate_files(files, records={**records, "file_metadata": {**metadata, "version": version}})


def test_upload_aliases_keep_one_blob_and_all_chat_document_references(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    alias_id = "9" * 32 + ".txt"
    index_path = source_dir / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    upload_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    index[f"{SOURCE_OWNER}:{upload_hash}"]["aliases"] = [alias_id]
    index_path.write_text(json.dumps(index), encoding="utf-8")
    records["chat_messages"].append({"content": f"odysseus://attachment/{alias_id}", "meta_data": None})
    records["documents"] = [{"owner": SOURCE_OWNER, "content": f"See /api/upload/{alias_id}"}]

    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    assert metadata["version"] == 4
    assert metadata["uploads"][UPLOAD_ID]["aliases"] == [alias_id]
    assert [entry["logical_id"] for entry in files if entry["kind"] == "upload"] == [UPLOAD_ID]
    archive_records = {**records, "file_metadata": metadata}
    validate_files(files, records=archive_records, source_owner=SOURCE_OWNER)

    target = tmp_path / "target"
    target.mkdir()
    plan = prepare_files(files, TARGET_OWNER, data_dir=target, records=archive_records)
    plan.apply()
    restored_index = json.loads((target / "uploads" / "uploads.json").read_text(encoding="utf-8"))
    restored = next(row for row in restored_index.values() if row["id"] == UPLOAD_ID)
    assert restored["aliases"] == [alias_id]
    assert Path(restored["path"]).read_bytes() == b"synthetic upload bytes\x00"


@pytest.mark.parametrize("aliases", [["../outside"], ["9" * 32 + ".txt"] * 2])
def test_collect_rejects_invalid_or_duplicate_upload_aliases(tmp_path: Path, aliases: list[str]) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    index_path = data_dir / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    upload_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    index[f"{SOURCE_OWNER}:{upload_hash}"]["aliases"] = aliases
    index_path.write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(BackupFilesError, match="aliases"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_collect_rejects_alias_collision_with_foreign_primary_id(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    index_path = data_dir / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    foreign_id = next(row["id"] for key, row in index.items() if key.startswith("other-user:"))
    upload_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    index[f"{SOURCE_OWNER}:{upload_hash}"]["aliases"] = [foreign_id]
    index_path.write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(BackupFilesError, match="duplicate upload"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_archive_validation_rejects_unsafe_upload_alias(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    index_path = source / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    upload_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    # Construct a valid archive first, then tamper with the serialized metadata
    # to exercise validation independently from source-index validation.
    index[f"{SOURCE_OWNER}:{upload_hash}"]["aliases"] = ["9" * 32 + ".txt"]
    index_path.write_text(json.dumps(index), encoding="utf-8")
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    metadata["uploads"][UPLOAD_ID]["aliases"] = ["../outside"]

    with pytest.raises(BackupFilesError, match="aliases"):
        validate_files(files, records={**records, "file_metadata": metadata}, source_owner=SOURCE_OWNER)


def test_restore_rejects_foreign_target_alias_collision(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    alias_id = "9" * 32 + ".txt"
    index_path = source / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    upload_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    index[f"{SOURCE_OWNER}:{upload_hash}"]["aliases"] = [alias_id]
    index_path.write_text(json.dumps(index), encoding="utf-8")
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)

    target = tmp_path / "target"
    target.mkdir()
    foreign_id = "e" * 32 + ".txt"
    foreign_path = target / "uploads" / "2026" / "10" / "01" / foreign_id
    foreign_path.parent.mkdir(parents=True)
    foreign_path.write_bytes(b"foreign target bytes")
    foreign_hash = hashlib.sha256(b"foreign target bytes").hexdigest()
    foreign_row = {
        "id": foreign_id,
        "aliases": [alias_id],
        "path": str(foreign_path),
        "mime": "text/plain",
        "size": len(b"foreign target bytes"),
        "name": "foreign.txt",
        "hash": foreign_hash,
        "checksum_sha256": foreign_hash,
        "owner": "other-user",
    }
    target_index = target / "uploads" / "uploads.json"
    target_index.write_text(json.dumps({f"other-user:{foreign_hash}": foreign_row}), encoding="utf-8")

    with pytest.raises(RestoreConflict, match="identifier is already in use"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})


def test_prepare_stages_safe_files_and_remaps_owner_and_paths(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    records = {**records, "file_metadata": metadata}
    target_dir = tmp_path / "target"
    target_dir.mkdir()

    plan = prepare_files(files, TARGET_OWNER, data_dir=target_dir, records=records)
    assert len(plan.mutable_paths) == len(files) + 1  # one uploads.json index
    assert all(not path.exists() for path in plan.mutable_paths)
    plan.apply()

    index = json.loads((target_dir / "uploads" / "uploads.json").read_text(encoding="utf-8"))
    restored_upload = next(row for row in index.values() if row["id"] == UPLOAD_ID)
    assert restored_upload["owner"] == TARGET_OWNER
    assert Path(restored_upload["path"]).is_relative_to(target_dir)
    assert Path(restored_upload["path"]).read_bytes() == b"synthetic upload bytes\x00"
    assert "client_ip" not in restored_upload
    assert (target_dir / "generated_images" / ("d" * 32 + ".png")).read_bytes() == b"synthetic png bytes"
    skill = target_dir / "skills" / "general" / "quick-skill" / "SKILL.md"
    assert f"owner: \"{TARGET_OWNER}\"" in skill.read_text(encoding="utf-8")
    assert (skill.parent / "references" / "guide.txt").read_text(encoding="utf-8") == "own reference"


def test_collect_fails_if_owned_indexed_blob_is_missing(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    (data_dir / "uploads" / "2026" / "11" / "10" / UPLOAD_ID).unlink()

    with pytest.raises(BackupFilesError, match="missing|unreadable"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_collect_rejects_symlinked_indexed_blob(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    source = data_dir / "uploads" / "2026" / "11" / "10" / UPLOAD_ID
    content = source.read_bytes()
    source.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(content)
    source.symlink_to(outside)

    with pytest.raises(BackupFilesError, match="symlink"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_upload_index_parent_symlink_fails_before_reading_external_index(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    uploads = data_dir / "uploads"
    uploads.rename(data_dir / "uploads-real")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "uploads.json").write_text("not json", encoding="utf-8")
    uploads.symlink_to(outside, target_is_directory=True)

    with pytest.raises(BackupFilesError, match="symlink"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_preserve_owned_upload_vision_text_and_reject_missing_payload(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    vision = data_dir / "uploads" / ".vision"
    vision.mkdir()
    relative = Path("uploads") / ".vision" / f"{UPLOAD_ID}.txt"
    (data_dir / relative).write_text("user edited content", encoding="utf-8")
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    assert metadata["version"] == 4
    assert metadata["uploads"][UPLOAD_ID]["has_vision"] is True
    records["file_metadata"] = metadata
    target = tmp_path / "target"
    target.mkdir()
    plan = prepare_files(files, TARGET_OWNER, data_dir=target, records=records)
    plan.apply()
    assert (target / relative).read_text(encoding="utf-8") == "user edited content"
    with pytest.raises(BackupFilesError, match="vision metadata"):
        validate_files([item for item in files if item["kind"] != "upload_vision"], records=records)


def test_prepare_rejects_missing_referenced_upload_and_tampered_file(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    target = tmp_path / "target"
    target.mkdir()

    without_upload = [entry for entry in files if entry["kind"] != "upload"]
    with pytest.raises(BackupFilesError, match="match|missing"):
        prepare_files(without_upload, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})

    corrupted = copy.deepcopy(files)
    corrupted[0]["content_base64"] = "YWJj"
    with pytest.raises(BackupFilesError, match="integrity"):
        prepare_files(corrupted, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})


def test_archive_file_validation_is_io_free_and_binds_owner(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    archive_records = {**records, "file_metadata": metadata}
    validate_files(files, records=archive_records, source_owner=SOURCE_OWNER)

    with pytest.raises(BackupFilesError, match="source owner"):
        validate_files(files, records=archive_records, source_owner="different-owner")


def _oversized_upload(data_dir: Path, *, said: int | None = None) -> None:
    upload_path = data_dir / "uploads" / "2026" / "11" / "10" / UPLOAD_ID
    oversized = b"x" * (MAX_FILE_BYTES + 1)
    upload_path.write_bytes(oversized)
    index_path = data_dir / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    original_hash = hashlib.sha256(b"synthetic upload bytes\x00").hexdigest()
    row = index[f"{SOURCE_OWNER}:{original_hash}"]
    row["size"] = len(oversized) if said is None else said
    row["hash"] = row["checksum_sha256"] = hashlib.sha256(oversized).hexdigest()
    index[f"{SOURCE_OWNER}:{row['hash']}"] = index.pop(f"{SOURCE_OWNER}:{original_hash}")
    index_path.write_text(json.dumps(index), encoding="utf-8")


def test_a_file_over_the_limit_is_left_out_and_named_never_truncated(tmp_path: Path) -> None:
    """Ablage F: a file over 16 MB is left out and named (``groß``), the backup is made without it."""
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    _oversized_upload(data_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    assert not any(entry["kind"] == "upload" for entry in files) and metadata["uploads"] == {}
    digest = hashlib.sha256(b"x" * (MAX_FILE_BYTES + 1)).hexdigest()
    assert metadata["left_out"] == {UPLOAD_ID: {"name": "Quarterly report.txt", "reason": LEFT_LARGE, "aliases": [],
                                                "sha256": digest, "size": MAX_FILE_BYTES + 1, "mime": "text/plain"}}  # fmt: skip
    archived = {**records, "file_metadata": metadata}
    validate_files(files, records=archived)
    # Prüfbefund 1: the restore writes its row without the file, so that „Ordner übernehmen“ finds its bytes.
    target = tmp_path / "target"
    target.mkdir()
    prepare_files(files, TARGET_OWNER, data_dir=target, records=archived).apply()
    (row,) = json.loads((target / "uploads" / "uploads.json").read_text(encoding="utf-8")).values()
    assert row["id"] == UPLOAD_ID and row["left_out"] == LEFT_LARGE and row["owner"] == TARGET_OWNER
    assert row["checksum_sha256"] == digest and row["size"] == MAX_FILE_BYTES + 1 and not Path(row["path"]).exists()
    assert Path(row["path"]).parent.name == "ausgelassen"
    files_again, metadata_again = collect_files(TARGET_OWNER, data_dir=target, records={"gallery_images": []})
    assert not any(entry["kind"] == "upload" for entry in files_again)
    assert metadata_again["left_out"][UPLOAD_ID]["reason"] == LEFT_LARGE
    # Nachprüfung B: an alias may not be another file's identifier (the upload store would hold it twice).
    for alias in (UPLOAD_ID, "f" * 32 + ".txt"):
        doubled = {**metadata, "left_out": {UPLOAD_ID: {**metadata["left_out"][UPLOAD_ID], "aliases": [alias]}},
                   "uploads": {"f" * 32 + ".txt": {}} if alias != UPLOAD_ID else {}}  # fmt: skip
        with pytest.raises(BackupFilesError, match="duplicate|invalid"):
            backup_files_module._validate_metadata(doubled)
    for broken in ({"sha256": "x"}, {"size": -1}, {"mime": None}):
        forged = {**metadata, "left_out": {UPLOAD_ID: {**metadata["left_out"][UPLOAD_ID], **broken}}}
        with pytest.raises(BackupFilesError, match="left out"):
            validate_files(files, records={**records, "file_metadata": forged})
    assert left_out_files(metadata) == [{"name": "Quarterly report.txt", "reason": LEFT_LARGE, "kind": "file"}]
    # An index that says it is small: the file is never cut off, the backup stops.
    again = tmp_path / "again"
    records = _source_data(again)
    _oversized_upload(again, said=10)
    with pytest.raises(BackupFilesError, match="size limit"):
        collect_files(SOURCE_OWNER, data_dir=again, records=records)


def test_what_no_longer_fits_is_left_out_skills_always_go_in(tmp_path: Path, monkeypatch) -> None:
    """Past 48 MB together (or 512 files) the next files are left out and named (``voll``); a picture left out
    keeps its gallery row, and a restore writes no file for it."""
    import myai.backup_files as backup_files

    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    files, _ = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    image = records["gallery_images"][0]
    without_image = sum(len(base64.b64decode(entry["content_base64"])) for entry in files) - image["file_size"]
    monkeypatch.setattr(backup_files, "MAX_TOTAL_FILE_BYTES", without_image)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    assert {entry["kind"] for entry in files} == {"upload", "skill_bundle"}
    assert metadata["left_out_images"] == {IMAGE_ID: {"name": image["filename"], "reason": LEFT_FULL}}
    archived = {**records, "file_metadata": metadata}
    validate_files(files, records=archived)
    assert left_out_files(metadata) == [{"name": image["filename"], "reason": LEFT_FULL, "kind": "image"}]
    assert left_out_preview(SOURCE_OWNER, data_dir=data_dir, images=records["gallery_images"]) == [
        {"name": image["filename"], "reason": LEFT_FULL, "kind": "image"}
    ]
    (tmp_path / "target").mkdir()
    plan = prepare_files(files, TARGET_OWNER, data_dir=tmp_path / "target", records=archived)
    plan.apply()
    assert not (tmp_path / "target" / "generated_images" / image["filename"]).exists()
    # Only an active picture of the records the backup does not also have can be named as left out.
    for forged in ({"z" * 8: {"name": "x", "reason": LEFT_FULL}}, {IMAGE_ID: {"name": "x", "reason": "weg"}}):
        with pytest.raises(BackupFilesError):
            validate_files(files, records={**records, "file_metadata": {**metadata, "left_out_images": forged}})
    monkeypatch.setattr(backup_files, "MAX_TOTAL_FILE_BYTES", 10**9)
    full, _ = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    with pytest.raises(BackupFilesError):
        validate_files(full, records=archived)  # the picture is in it after all
    # A picture over 16 MB is left out without being read.
    image["file_size"] = MAX_FILE_BYTES + 1
    (data_dir / "generated_images" / image["filename"]).write_bytes(b"y" * (MAX_FILE_BYTES + 1))
    _, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    assert metadata["left_out_images"][IMAGE_ID]["reason"] == LEFT_LARGE


def test_prepare_rejects_path_traversal_and_existing_uuid_conflicts(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    bad = copy.deepcopy(metadata)
    bad["uploads"][UPLOAD_ID]["relative_path"] = "../../outside/" + UPLOAD_ID
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(BackupFilesError, match="relative|identifier/path"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": bad})

    dest = target / "generated_images"
    dest.mkdir()
    (dest / ("d" * 32 + ".png")).write_bytes(b"old")
    with pytest.raises(RestoreConflict, match="already exists"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})


def test_restore_rejects_any_existing_target_upload_even_with_different_backup_id(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    target = tmp_path / "target"
    target.mkdir()
    blob = target / "uploads" / "2026" / "11" / "01" / ("e" * 32 + ".txt")
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"target own upload")
    digest = hashlib.sha256(b"target own upload").hexdigest()
    index_path = target / "uploads" / "uploads.json"
    original_index = {
        f"{TARGET_OWNER}:{digest}": {
            "id": "e" * 32 + ".txt",
            "path": str(blob),
            "mime": "text/plain",
            "size": len(b"target own upload"),
            "name": "target.txt",
            "hash": digest,
            "checksum_sha256": digest,
            "owner": TARGET_OWNER,
        }
    }
    index_path.write_text(json.dumps(original_index), encoding="utf-8")
    original_bytes = index_path.read_bytes()

    with pytest.raises(RestoreConflict, match="target already has uploads"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})
    assert index_path.read_bytes() == original_bytes
    assert blob.read_bytes() == b"target own upload"


def test_restore_rejects_existing_target_upload_when_backup_has_none(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    blob = target / "uploads" / "2026" / "11" / "01" / ("e" * 32 + ".txt")
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"existing")
    digest = hashlib.sha256(b"existing").hexdigest()
    index_path = target / "uploads" / "uploads.json"
    index = {
        f"{TARGET_OWNER}:{digest}": {
            "id": "e" * 32 + ".txt",
            "path": str(blob),
            "mime": "text/plain",
            "size": 8,
            "name": "existing.txt",
            "hash": digest,
            "checksum_sha256": digest,
            "owner": TARGET_OWNER,
        }
    }
    index_path.write_text(json.dumps(index), encoding="utf-8")
    records = {
        "gallery_images": [],
        "file_metadata": {
            "version": 4,
            "source_owner": SOURCE_OWNER,
            "uploads": {},
            "generated_images": {},
            "skill_bundles": [],
            "skill_usage": {},
        },
    }
    with pytest.raises(RestoreConflict, match="target already has uploads"):
        prepare_files([], TARGET_OWNER, data_dir=target, records=records)


def test_restore_rejects_global_upload_id_collision_and_preserves_foreign_row(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    target = tmp_path / "target"
    target.mkdir()
    foreign_blob = target / "uploads" / "2026" / "10" / "01" / UPLOAD_ID
    foreign_blob.parent.mkdir(parents=True)
    foreign_blob.write_bytes(b"foreign")
    foreign_hash = hashlib.sha256(b"foreign").hexdigest()
    foreign_row = {
        "id": UPLOAD_ID,
        "path": str(foreign_blob),
        "mime": "text/plain",
        "size": 7,
        "name": "foreign.txt",
        "hash": foreign_hash,
        "checksum_sha256": foreign_hash,
        "owner": "other-user",
    }
    index_path = target / "uploads" / "uploads.json"
    original = {f"other-user:{foreign_hash}": foreign_row}
    original_bytes = json.dumps(original, separators=(",", ":")).encode()
    index_path.write_bytes(original_bytes)

    with pytest.raises(RestoreConflict, match="identifier is already in use"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})
    assert index_path.read_bytes() == original_bytes
    assert foreign_blob.read_bytes() == b"foreign"


def test_corrupt_foreign_upload_index_row_fails_closed(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    index_path = data_dir / "uploads" / "uploads.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["other-user:bad"] = {"owner": "other-user", "id": "bad"}
    index_path.write_text(json.dumps(index), encoding="utf-8")
    before = index_path.read_bytes()

    with pytest.raises(BackupFilesError, match="invalid or duplicate identifier"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    assert index_path.read_bytes() == before


def test_valid_foreign_upload_index_row_is_preserved_verbatim_on_restore(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    target = tmp_path / "target"
    target.mkdir()
    foreign_id = "f" * 32 + ".txt"
    foreign_blob = target / "uploads" / "2026" / "10" / "01" / foreign_id
    foreign_blob.parent.mkdir(parents=True)
    foreign_blob.write_bytes(b"foreign target bytes")
    foreign_hash = hashlib.sha256(b"foreign target bytes").hexdigest()
    foreign_row = {
        "id": foreign_id,
        "path": str(foreign_blob),
        "mime": "text/plain",
        "size": len(b"foreign target bytes"),
        "name": "foreign.txt",
        "hash": foreign_hash,
        "checksum_sha256": foreign_hash,
        "owner": "other-user",
    }
    index_path = target / "uploads" / "uploads.json"
    key = f"other-user:{foreign_hash}"
    index_path.write_text(json.dumps({key: foreign_row}), encoding="utf-8")
    plan = prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})
    plan.apply()
    restored = json.loads(index_path.read_text(encoding="utf-8"))
    assert restored[key] == foreign_row
    assert foreign_blob.read_bytes() == b"foreign target bytes"


def test_existing_owned_skill_conflicts_even_when_backup_has_no_skills(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    _skill(target / "skills" / "general" / "another-skill", TARGET_OWNER, name="another-skill")
    records = {
        "gallery_images": [],
        "file_metadata": {
            "version": 4,
            "source_owner": SOURCE_OWNER,
            "uploads": {},
            "generated_images": {},
            "skill_bundles": [],
            "skill_usage": {},
        },
    }
    with pytest.raises(RestoreConflict, match="target already has skills"):
        prepare_files([], TARGET_OWNER, data_dir=target, records=records)


def test_skill_usage_is_owner_scoped_and_remapped_on_restore(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    records = _source_data(source_dir)
    usage_path = source_dir / "skills" / "_usage.json"
    usage_path.write_text(
        json.dumps(
            {
                f"{SOURCE_OWNER}::quick-skill": {"uses": 3, "last_used": 12.5, "audit_verdict": "passed"},
                "other-user::foreign-skill": {"uses": 9, "last_used": 20},
            }
        ),
        encoding="utf-8",
    )
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source_dir, records=records)
    assert metadata["skill_usage"] == {"quick-skill": {"uses": 3, "last_used": 12.5, "audit_verdict": "passed"}}
    archive_records = {**records, "file_metadata": metadata}
    validate_files(files, records=archive_records, source_owner=SOURCE_OWNER)

    target = tmp_path / "target"
    target.mkdir()
    target_usage = target / "skills" / "_usage.json"
    target_usage.parent.mkdir()
    target_usage.write_text(json.dumps({"bob::other-skill": {"uses": 1}}), encoding="utf-8")
    plan = prepare_files(files, TARGET_OWNER, data_dir=target, records=archive_records)
    assert target_usage in plan.mutable_paths
    plan.apply()
    restored = json.loads(target_usage.read_text(encoding="utf-8"))
    assert restored == {
        "bob::other-skill": {"uses": 1},
        f"{TARGET_OWNER}::quick-skill": metadata["skill_usage"]["quick-skill"],
    }


@pytest.mark.parametrize(
    "usage",
    [
        {f"{TARGET_OWNER}::some-skill": {"uses": 1}},
        {"some-skill": {"uses": 1}},
    ],
)
def test_target_owned_or_ownerless_skill_usage_conflicts(tmp_path: Path, usage: dict) -> None:
    target = tmp_path / "target"
    target.mkdir()
    usage_path = target / "skills" / "_usage.json"
    usage_path.parent.mkdir()
    usage_path.write_text(json.dumps(usage), encoding="utf-8")
    records = {
        "gallery_images": [],
        "file_metadata": {
            "version": 4,
            "source_owner": SOURCE_OWNER,
            "uploads": {},
            "generated_images": {},
            "skill_bundles": [],
            "skill_usage": {},
        },
    }
    with pytest.raises(RestoreConflict, match="skill usage"):
        prepare_files([], TARGET_OWNER, data_dir=target, records=records)


def test_legacy_owned_or_ownerless_skill_records_fail_closed(tmp_path: Path) -> None:
    for legacy_row in ({"owner": SOURCE_OWNER, "title": "mine"}, {"title": "ownerless"}):
        data_dir = tmp_path / str(len(list(tmp_path.iterdir())))
        data_dir.mkdir()
        (data_dir / "skills.json").write_text(json.dumps([legacy_row]), encoding="utf-8")
        with pytest.raises(BackupFilesError, match="legacy or ownerless"):
            collect_files(SOURCE_OWNER, data_dir=data_dir, records={"gallery_images": []})


def test_target_legacy_owned_or_ownerless_skills_conflict(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "skills.json").write_text(json.dumps([{"owner": TARGET_OWNER, "title": "legacy"}]), encoding="utf-8")
    records = {
        "gallery_images": [],
        "file_metadata": {
            "version": 4,
            "source_owner": SOURCE_OWNER,
            "uploads": {},
            "generated_images": {},
            "skill_bundles": [],
            "skill_usage": {},
        },
    }
    with pytest.raises(RestoreConflict, match="legacy or ownerless skills"):
        prepare_files([], TARGET_OWNER, data_dir=target, records=records)


def test_corrupt_skill_usage_store_fails_closed(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    usage_path = data_dir / "skills" / "_usage.json"
    usage_path.write_text("{broken", encoding="utf-8")
    with pytest.raises(BackupFilesError, match="corrupt"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_corrupt_owned_skill_metadata_fails_closed(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    skill_md = data_dir / "skills" / "general" / "quick-skill" / "SKILL.md"
    skill_md.write_text("not frontmatter", encoding="utf-8")

    with pytest.raises(BackupFilesError, match="frontmatter"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_missing_generated_image_is_not_silently_omitted(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    (data_dir / "generated_images" / ("d" * 32 + ".png")).unlink()

    with pytest.raises(BackupFilesError, match="missing|unreadable"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_inactive_photo_has_no_payload_and_cannot_bind_existing_file(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    image = records["gallery_images"][0]
    active_files, active_metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    image["is_active"] = False
    records["documents"].append(
        {"owner": SOURCE_OWNER, "current_content": f'![Removed photo](/api/generated-image/{image["filename"]})'}
    )

    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    assert metadata["version"] == 4
    assert metadata["generated_images"] == {}
    assert not any(entry["kind"] == "generated_image" for entry in files)
    archived = {**records, "file_metadata": metadata}
    validate_files(files, records=archived)
    target = tmp_path / "target"
    folder = target / "generated_images"
    folder.mkdir(parents=True)
    photo = folder / image["filename"]
    photo.write_bytes(b"unrelated file")
    with pytest.raises(RestoreConflict, match="tombstone"):
        prepare_files(files, "restored", data_dir=target, records=archived)
    assert photo.read_bytes() == b"unrelated file"
    photo.unlink()
    plan = prepare_files(files, "restored", data_dir=target, records=archived)
    plan.apply()
    assert not photo.exists()

    forged = {**archived, "file_metadata": {**metadata, "generated_images": active_metadata["generated_images"]}}
    with pytest.raises(BackupFilesError, match="gallery records and image files"):
        validate_files(active_files, records=forged)
    image["is_active"] = True
    with pytest.raises(BackupFilesError, match="gallery records and image files"):
        validate_files(files, records=archived)


def test_missing_chat_referenced_generated_image_fails_closed(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    records["chat_messages"].append({"content": "![generated](/api/generated-image/missing.png)", "meta_data": None})

    with pytest.raises(BackupFilesError, match="referenced generated image is missing"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_id_and_legacy_image_references_are_checked_in_backup_and_restore(tmp_path: Path) -> None:
    from myai.app.backup_crypto import open_with_password, seal_with_password

    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    image = records["gallery_images"][0]
    records["chat_messages"].append(
        {
            "content": (f'/api/generated-image/{image["filename"]} /api/myai/assistant/images/{image["filename"]}'),
            "meta_data": json.dumps({"image_url": f"/api/myai/assistant/images/by-id/{IMAGE_ID}"}),
        }
    )
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    archived = {**records, "file_metadata": metadata}
    plaintext = json.dumps({"files": files, "records": archived}).encode()
    envelope = seal_with_password(plaintext, "synthetic password 2026")
    assert IMAGE_ID.encode() not in envelope
    restored = json.loads(open_with_password(envelope, "synthetic password 2026"))
    files, archived = restored["files"], restored["records"]
    validate_files(files, records=archived)
    target = tmp_path / "target"
    target.mkdir()
    prepare_files(files, TARGET_OWNER, data_dir=target, records=archived).apply()
    assert (target / "generated_images" / image["filename"]).read_bytes() == b"synthetic png bytes"
    bad = copy.deepcopy(archived)
    bad["chat_messages"][-1]["meta_data"] = json.dumps({"url": "/api/myai/assistant/images/by-id/unknown"})
    with pytest.raises(BackupFilesError, match="referenced generated image is missing"):
        validate_files(files, records=bad)
    with pytest.raises(BackupFilesError, match="referenced generated image is missing"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=bad)
    records["gallery_images"][0]["is_active"] = False
    files, metadata = collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)
    validate_files(files, records={**records, "file_metadata": metadata})


@pytest.mark.parametrize("reference", ["chat_metadata", "note_image_url"])
def test_missing_structured_chat_or_note_upload_fails_closed(tmp_path: Path, reference: str) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    missing_id = "9" * 32 + ".png"
    if reference == "chat_metadata":
        records["chat_messages"][0]["meta_data"] = json.dumps({"attachments": [{"id": missing_id}]})
    else:
        records["notes"][0]["image_url"] = f"/api/upload/{missing_id}"

    with pytest.raises(BackupFilesError, match="referenced upload file is missing"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_archive_collect_and_restore_integrate_with_real_sqlalchemy(tmp_path: Path) -> None:
    script = r'''
import hashlib
import sys
import json
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai.app.brain_database import open_database
from myai.base.database import Base, GalleryImage, SessionLocal
from myai import backup_archive, backup_files

open_database()
from myai.services.memory.skills import SkillsManager

source_owner = "source-user"
target_owner = "restored-user"
root = Path(sys.argv[1])
source_data = root / "source-data"
target_data = root / "target-data"
source_data.mkdir()
target_data.mkdir()

upload_id = "a" * 32 + ".txt"
upload_data = b"integration upload bytes"
upload_dir = source_data / "uploads" / "2026" / "11" / "10"
upload_dir.mkdir(parents=True)
upload_path = upload_dir / upload_id
upload_path.write_bytes(upload_data)
upload_hash = hashlib.sha256(upload_data).hexdigest()
upload_row = {
    "id": upload_id,
    "path": str(upload_path),
    "mime": "text/plain",
    "size": len(upload_data),
    "name": "source.txt",
    "hash": upload_hash,
    "checksum_sha256": upload_hash,
    "original_name": "Source file.txt",
    "uploaded_at": "2026-11-10T10:00:00",
    "created_at": "2026-11-10T10:00:00",
    "last_accessed": "2026-11-10T10:00:00",
    "owner": source_owner,
}
(source_data / "uploads" / "uploads.json").write_text(
    json.dumps({f"{source_owner}:{upload_hash}": upload_row}), encoding="utf-8"
)

skill_dir = source_data / "skills" / "general" / "backup-demo"
SkillsManager(str(source_data)).add_skill(
    name="backup-demo",
    description="synthetic",
    category="general",
    owner=source_owner,
    source="user",
    status="published",
    when_to_use="synthetic backup integration",
    procedure=["exercise the stored bundle"],
)
(skill_dir / "reference.txt").write_text("synthetic skill reference", encoding="utf-8")

filename = "e" * 32 + ".png"
payload = b"integration image bytes"
images = source_data / "generated_images"
images.mkdir()
(images / filename).write_bytes(payload)
source = SessionLocal()
try:
    source.add(GalleryImage(
        id="f8900fcc-5c33-4e06-b806-5a59f234a7d4",
        filename=filename,
        owner=source_owner,
        prompt="synthetic",
        model="local-test",
        file_hash=hashlib.sha256(payload).hexdigest(),
        file_size=len(payload),
    ))
    source.commit()
    snapshot = backup_archive.collect(
        source_owner, session=source, data_dir=source_data,
        files_helper=backup_files,
    )
finally:
    source.close()

engine = create_engine("sqlite:///:memory:")
Base.metadata.create_all(engine)
target = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
try:
    plan = backup_archive.prepare_restore(
        snapshot, target_owner, session=target, data_dir=target_data,
        files_helper=backup_files,
    )
    plan.apply()
    restored = target.query(GalleryImage).filter_by(owner=target_owner).one()
    assert restored.filename == filename
    assert (target_data / "generated_images" / filename).read_bytes() == payload
    restored_upload_index = json.loads(
        (target_data / "uploads" / "uploads.json").read_text(encoding="utf-8")
    )
    restored_upload = next(row for row in restored_upload_index.values() if row["id"] == upload_id)
    assert restored_upload["owner"] == target_owner
    assert Path(restored_upload["path"]).read_bytes() == upload_data
    restored_skill = target_data / "skills" / "general" / "backup-demo"
    assert 'owner: "restored-user"' in (restored_skill / "SKILL.md").read_text(encoding="utf-8")
    assert (restored_skill / "reference.txt").read_text(encoding="utf-8") == "synthetic skill reference"
finally:
    target.close()
    engine.dispose()
'''
    env = dict(os.environ)
    env["ODYSSEUS_DATA_DIR"] = str(tmp_path / "isolated-runtime-data")
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'isolated-runtime-data' / 'app.db'}"
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(__file__).parents[1],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_missing_live_upload_index_with_backup_fails_closed_on_source(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    live = data_dir / "uploads" / "uploads.json"
    live.rename(live.with_name("uploads.json.bak"))

    with pytest.raises(BackupFilesError, match="live upload index is missing"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_dangling_upload_index_backup_symlink_fails_closed_on_source(tmp_path: Path) -> None:
    data_dir = tmp_path / "source"
    records = _source_data(data_dir)
    live = data_dir / "uploads" / "uploads.json"
    live.unlink()
    live.with_name("uploads.json.bak").symlink_to(tmp_path / "absent-index")

    with pytest.raises(BackupFilesError, match="live upload index is missing"):
        collect_files(SOURCE_OWNER, data_dir=data_dir, records=records)


def test_missing_live_upload_index_with_backup_fails_closed_on_target(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    records = {**records, "file_metadata": metadata}
    target = tmp_path / "target"
    target.mkdir()
    uploads = target / "uploads"
    uploads.mkdir()
    (uploads / "uploads.json.bak").write_text("{}", encoding="utf-8")

    with pytest.raises(BackupFilesError, match="live upload index is missing"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records=records)


def test_dangling_upload_index_backup_symlink_fails_closed_on_target(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    target = tmp_path / "target"
    target.mkdir()
    uploads = target / "uploads"
    uploads.mkdir()
    (uploads / "uploads.json.bak").symlink_to(tmp_path / "absent-index")

    with pytest.raises(BackupFilesError, match="live upload index is missing"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**records, "file_metadata": metadata})


def test_nested_owned_skill_is_rejected_before_bundle_export_and_on_target(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    nested = source / "skills" / "general" / "quick-skill" / "examples" / "nested"
    _skill(nested, SOURCE_OWNER, name="nested", category="general")
    (nested / "private-body.txt").write_text("must not be exported", encoding="utf-8")

    with pytest.raises(BackupFilesError, match="noncanonical or nested|nested SKILL.md"):
        collect_files(SOURCE_OWNER, data_dir=source, records=records)

    # The same owner/layout scan protects an existing restore destination.
    clean_source = tmp_path / "clean-source"
    clean_records = _source_data(clean_source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=clean_source, records=clean_records)
    target = tmp_path / "target"
    target.mkdir()
    _skill(target / "skills" / "general" / "quick-skill" / "nested", TARGET_OWNER, name="nested")
    with pytest.raises(BackupFilesError, match="noncanonical or nested|nested SKILL.md"):
        prepare_files(files, TARGET_OWNER, data_dir=target, records={**clean_records, "file_metadata": metadata})


def test_archive_payload_rejects_nested_skill_md_path(tmp_path: Path) -> None:
    source = tmp_path / "source"
    records = _source_data(source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    bundle = metadata["skill_bundles"][0]
    root_id = next(ident for ident, rel in bundle["files"].items() if rel == "SKILL.md")
    nested_id = hashlib.sha256(f"{SOURCE_OWNER}\0{bundle['bundle_id']}\0nested/SKILL.md".encode("utf-8")).hexdigest()
    bundle["files"][nested_id] = "nested/SKILL.md"
    root_payload = next(entry for entry in files if entry["logical_id"] == root_id)
    files.append({**root_payload, "logical_id": nested_id})

    with pytest.raises(BackupFilesError, match="nested SKILL.md"):
        validate_files(files, records={**records, "file_metadata": metadata}, source_owner=SOURCE_OWNER)


@pytest.mark.parametrize("odd_owner", ["a\\b", 'a"b\\c'])
def test_owner_rewrite_roundtrips_through_real_skills_manager_parser(tmp_path: Path, odd_owner: str) -> None:
    from myai.services.memory.skills import SkillsManager

    source = tmp_path / "source"
    records = _source_data(source)
    files, metadata = collect_files(SOURCE_OWNER, data_dir=source, records=records)
    target = tmp_path / "target"
    target.mkdir()
    plan = prepare_files(files, odd_owner, data_dir=target, records={**records, "file_metadata": metadata})
    plan.apply()
    skill_path = target / "skills" / "general" / "quick-skill" / "SKILL.md"
    parsed = SkillsManager(str(target))._read_skill(str(skill_path))
    assert parsed is not None
    assert parsed.owner == odd_owner

    restored_records = {
        "gallery_images": [{**records["gallery_images"][0], "owner": odd_owner}],
        "chat_messages": [],
        "notes": [],
        "documents": [],
        "document_versions": [],
    }
    exported_again, metadata_again = collect_files(odd_owner, data_dir=target, records=restored_records)
    assert len(metadata_again["skill_bundles"]) == 1
    validate_files(
        exported_again,
        records={**restored_records, "file_metadata": metadata_again},
        source_owner=odd_owner,
    )

    impossible_target = tmp_path / "impossible-target"
    impossible_target.mkdir()
    with pytest.raises(BackupFilesError, match="cannot be represented"):
        prepare_files(
            files, "both'and\"quotes", data_dir=impossible_target, records={**records, "file_metadata": metadata}
        )
