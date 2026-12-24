"""Cleanup helpers for images attached to chat sessions."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from myai.engine.constants import GENERATED_IMAGES_DIR

logger = logging.getLogger(__name__)


def _database_models():
    """Import DB models at call time so early import stubs cannot stick here."""
    from myai.base.database import ChatMessage, GalleryImage, SessionLocal

    return ChatMessage, GalleryImage, SessionLocal


def _generated_image_path_for_cleanup(filename: str) -> Path | None:
    if not isinstance(filename, str) or not filename:
        return None
    name = Path(filename).name
    if name != filename or name in {".", ".."}:
        return None
    root = Path(GENERATED_IMAGES_DIR).resolve()
    path = (root / name).resolve()
    try:
        if os.path.commonpath([str(root), str(path)]) != str(root):
            return None
    except Exception:
        return None
    return path


def retire_owned_session_images(db, session_id: str, owner: str) -> tuple[tuple[str, str], ...]:
    """Mark the images actually bound to the owned conversation as deleted."""
    if not owner:
        return ()
    _, GalleryImage, _ = _database_models()
    rows = db.query(GalleryImage).filter_by(owner=owner, session_id=session_id, is_active=True).all()
    for image in rows:
        image.is_active = False
    return tuple((image.id, image.filename) for image in rows)


def unlink_retired_session_images(db, owner: str, retired: tuple[tuple[str, str], ...]) -> None:
    """Remove bytes after commit, while the writer reservation prevents a rebind."""
    if not retired:
        return
    root = Path(GENERATED_IMAGES_DIR)
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        return
    _, GalleryImage, _ = _database_models()
    try:
        connection = db.connection()
        if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        for image_id, filename in retired:
            row = (
                db.query(GalleryImage.id)
                .filter_by(
                    id=image_id,
                    owner=owner,
                    filename=filename,
                    is_active=False,
                )
                .first()
            )
            if row is None:
                continue
            target = root / filename
            path = _generated_image_path_for_cleanup(filename)
            if path is None or target.is_symlink():
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove retired MyAI gallery bytes")
    except Exception:
        logger.warning("Could not clean retired MyAI gallery images", exc_info=True)
    finally:
        db.rollback()
