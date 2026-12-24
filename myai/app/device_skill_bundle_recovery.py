"""Crash recovery for an approved, owner-scoped whole-skill transition.

Caller holds the SkillsManager transaction and its existing access gate while
staging and finishing. Stage in the same DB transaction as the sync baseline.
"""

import base64
import json
import os
from pathlib import Path

from sqlalchemy import Column, Integer, inspect

from myai.base.atomic_io import atomic_write_bytes, read_file_bytes
from myai.base.database import Base, EncryptedText
from myai.backup_files import _read_skill_frontmatter
from myai.app.backup_journal import _is_link, _sync_dir
from myai.app import device_skill_bundle_records as codec

_MAX_JOURNAL_BYTES = 16 * 1024 * 1024


class SkillBundleSyncRecoveryError(RuntimeError):
    pass


class DeviceSkillBundleIntent(Base):
    __tablename__ = 'myai_device_skill_bundle_intent'
    id = Column(Integer, primary_key=True)
    payload = Column(EncryptedText, nullable=False)


def _validate_changes(owner, changes):
    codec._owner(owner)
    if not isinstance(changes, (list, tuple)):
        raise ValueError('invalid changes')
    result, seen = [], set()
    for item in changes:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            raise ValueError('invalid transition')
        ident, before, after = item
        codec.validate_bundle_identity(ident)
        if ident in seen or before == after:
            raise ValueError('duplicate or empty transition')
        seen.add(ident)
        for files in (before, after):
            if files is not None:
                codec.validate_files(files)
                codec._validate(files['SKILL.md'], ident, owner)
        codec.validate_transition_paths(before, after)
        result.append((ident, before, after))
    return sorted(result, key=lambda x: x[0])


def _encode(files):
    return None if files is None else {k: base64.b64encode(v).decode('ascii') for k, v in sorted(files.items())}


def _decode(files):
    if files is None:
        return None
    if not isinstance(files, dict):
        raise ValueError('invalid stored snapshot')
    return {k: base64.b64decode(v, validate=True) for k, v in files.items()}


def _rows(db):
    if not inspect(db.connection()).has_table(DeviceSkillBundleIntent.__tablename__):
        return []
    return db.query(DeviceSkillBundleIntent).all()


def _scan(root, ident, owner, allowed, allowed_dirs):
    """Scan only this bundle, rejecting links, unexpected files and directories."""
    category, name = ident.split('/')
    cat, bundle = root / category, root / category / name
    for d in (cat, bundle):
        if _is_link(d) or (d.exists() and not d.is_dir()):
            raise ValueError('unsafe skill directory')
    if not bundle.exists():
        return {}
    # Check ownership before reading resource contents.
    metadata = bundle / 'SKILL.md'
    if _is_link(metadata) or (metadata.exists() and not metadata.is_file()):
        raise ValueError('unsafe metadata')
    files = {}
    if metadata.exists():
        if 'SKILL.md' not in allowed:
            raise ValueError('untracked metadata')
        if _read_skill_frontmatter(metadata).get('owner') != owner:
            raise ValueError('foreign skill owner')
        raw = read_file_bytes(metadata, limit=codec.MAX_SKILL_BYTES)
        codec._validate(raw, ident, owner)
        files['SKILL.md'] = raw
    for directory, names, filenames in os.walk(bundle, followlinks=False):
        base = Path(directory)
        for name in names:
            p = base / name
            rel = p.relative_to(bundle).as_posix()
            if _is_link(p) or not p.is_dir():
                raise ValueError('unsafe directory')
            if rel not in allowed_dirs:
                raise ValueError('untracked directory')
        for name in filenames:
            p = base / name
            rel = p.relative_to(bundle).as_posix()
            if rel not in allowed or _is_link(p) or not p.is_file():
                raise ValueError('untracked or unsafe file')
            if 'SKILL.md' not in files:
                raise ValueError('bundle resources lack owner metadata')
            if rel != 'SKILL.md':
                files[rel] = read_file_bytes(p, limit=codec.MAX_RESOURCE_BYTES)
    return files


def _operations(changes):
    ops = []
    for ident, before, after in changes:
        before, after = before or {}, after or {}
        for path in sorted(set(before) | set(after)):
            old, new = before.get(path), after.get(path)
            if old == new:
                continue
            # Header is installed first, removed last. Resource removals precede writes.
            priority = (
                0 if path == 'SKILL.md' and new is not None else 3 if path == 'SKILL.md' else 1 if new is None else 2
            )
            ops.append((priority, ident, path, old, new))
    return sorted(ops, key=lambda op: (op[0], op[1], op[2]))


def _safe_dirs(files):
    return {'/'.join(parts[:i]) for path in files for parts in [path.split('/')] for i in range(1, len(parts))}


def _mkdir(root, path):
    relative = path.relative_to(root)
    current = root
    for part in relative.parts:
        nxt = current / part
        if _is_link(nxt) or (nxt.exists() and not nxt.is_dir()):
            raise ValueError('unsafe directory')
        if not nxt.exists():
            nxt.mkdir()
            _sync_dir(current)
        current = nxt


def _cleanup(bundle, dirs, *, remove_bundle):
    for rel in sorted(dirs, key=lambda p: (-len(p.split('/')), p)):
        path = bundle / rel
        if _is_link(path) or (path.exists() and not path.is_dir()):
            raise ValueError('unsafe cleanup directory')
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                if not path.is_dir() or not any(path.iterdir()):
                    raise
            else:
                _sync_dir(path.parent)
    if remove_bundle and bundle.is_dir():
        bundle.rmdir()
        _sync_dir(bundle.parent)


def stage_bundle_sync(db, manager, owner, changes):
    """Validate the entire transition and journal it inside the caller's transaction."""
    try:
        changes = _validate_changes(owner, changes)
        if not changes:
            return
        root = codec._root(manager)
        if _rows(db):
            raise ValueError('a previous bundle sync needs recovery')
        entries = []
        for ident, before, after in changes:
            allowed = set(before or {})
            files = _scan(root, ident, owner, allowed, _safe_dirs(allowed))
            if files != (before or {}):
                raise ValueError('bundle changed before sync commit')
            if before is None and (root / ident).exists():
                raise ValueError('destination bundle already exists')
            entries.append({'id': ident, 'before': _encode(before), 'after': _encode(after)})
        payload = json.dumps({'version': 2, 'owner': owner, 'changes': entries}, separators=(',', ':'), sort_keys=True)
        if len(payload.encode('utf-8')) > _MAX_JOURNAL_BYTES:
            raise ValueError('bundle sync journal exceeds its byte budget')
        DeviceSkillBundleIntent.__table__.create(db.connection(), checkfirst=True)
        db.add(DeviceSkillBundleIntent(id=1, payload=payload))
        db.flush()
    except SkillBundleSyncRecoveryError:
        raise
    except Exception as exc:
        raise SkillBundleSyncRecoveryError('Could not stage synchronized skill bundles') from exc


def finish_bundle_sync(sessions, manager):
    """Replay only an exact prefix of the deterministic, committed transition."""
    try:
        with sessions.begin() as db:
            rows = _rows(db)
            if not rows:
                return False
            if len(rows) != 1 or rows[0].id != 1:
                raise ValueError('invalid journal')
            raw_payload = rows[0].payload
            if len(raw_payload.encode('utf-8')) > _MAX_JOURNAL_BYTES:
                raise ValueError('bundle sync journal exceeds its byte budget')
            payload = json.loads(raw_payload)
            if (
                not isinstance(payload, dict)
                or set(payload) != {'version', 'owner', 'changes'}
                or type(payload['version']) is not int
                or payload['version'] != 2
                or not isinstance(payload['changes'], list)
            ):
                raise ValueError('invalid journal')
            owner = payload['owner']
            entries = payload['changes']
            if any(not isinstance(e, dict) or set(e) != {'id', 'before', 'after'} for e in entries):
                raise ValueError('invalid journal entry')
            changes = _validate_changes(owner, [(e['id'], _decode(e['before']), _decode(e['after'])) for e in entries])
            if not changes or [x[0] for x in changes] != [e['id'] for e in entries]:
                raise ValueError('invalid journal order')
            root = codec._root(manager)
            actual, expected, dirsets = {}, {}, {}
            for ident, before, after in changes:
                allowed = set(before or {}) | set(after or {})
                allowed_dirs = _safe_dirs(allowed)
                files = _scan(root, ident, owner, allowed, allowed_dirs)
                actual.update({(ident, p): files.get(p) for p in allowed})
                expected.update({(ident, p): (before or {}).get(p) for p in allowed})
                dirsets[ident] = allowed_dirs
            ops = _operations(changes)
            # Find an actual global operation prefix. No file is modified until
            # every bundle and its metadata have passed the whole-state CAS.
            mismatches = sum(actual[key] != value for key, value in expected.items())
            prefix = 0 if mismatches == 0 else None
            for index, (_, ident, path, old, new) in enumerate(ops, 1):
                observed = actual[(ident, path)]
                mismatches += (observed != new) - (observed != old)
                if mismatches == 0:
                    prefix = index
            if prefix is None:
                raise ValueError('unexplained partial bundle transition')
            for _, ident, rel, old, new in ops[prefix:]:
                bundle = root / ident
                path = bundle / rel
                # Revalidate all components and the individual file before use.
                for component in [
                    root / ident.split('/')[0],
                    bundle,
                    *[bundle / '/'.join(rel.split('/')[:i]) for i in range(1, len(rel.split('/')))],
                    path,
                ]:
                    if _is_link(component):
                        raise ValueError('unsafe path')
                current = read_file_bytes(path, limit=codec.MAX_SKILL_BYTES) if path.exists() else None
                if current != old:
                    raise ValueError('bundle changed during recovery')
                if new is None:
                    path.unlink()
                    _sync_dir(path.parent)
                else:
                    _mkdir(root, path.parent)
                    atomic_write_bytes(path, new)
                    _sync_dir(path.parent)
            for ident, _, after in changes:
                bundle = root / ident
                _cleanup(bundle, dirsets[ident] - _safe_dirs(after or {}), remove_bundle=after is None)
            db.delete(rows[0])
            return True
    except SkillBundleSyncRecoveryError:
        raise
    except Exception as exc:
        raise SkillBundleSyncRecoveryError('Could not finish synchronized skill bundles') from exc
