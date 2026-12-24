"""Portable, owner-scoped skill bundles for direct device sync.

This adapter does not write files. The caller must serialize all skill access,
revalidate and journal the returned transitions before committing its baseline.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections import defaultdict
from itertools import chain
import os
import re
from pathlib import Path

from myai.base.atomic_io import read_file_bytes
from myai.backup_files import BackupFilesError, _parse_skill_frontmatter, _read_skill_frontmatter, _rewrite_skill_owner
from myai.services.memory.skill_format import slugify

from myai.app.backup_journal import _is_link

_SLUG = re.compile(r'[a-z0-9][a-z0-9_-]{0,59}\Z')
_PLACEHOLDER = 'myai-sync-owner'
MAX_SKILL_BYTES = 400_000


def _identity(value):
    if not isinstance(value, str):
        raise ValueError('invalid skill identity')
    parts = value.split('/')
    if len(parts) != 2 or not all(_SLUG.fullmatch(part) and slugify(part) == part for part in parts):
        raise ValueError('invalid skill identity')
    return value


def _owner(owner):
    if not isinstance(owner, str) or not owner or len(owner) > 256 or '\n' in owner or '\r' in owner:
        raise ValueError('invalid skill owner')


def _validate(raw, ident, owner):
    if not isinstance(raw, bytes) or len(raw) > MAX_SKILL_BYTES or b'\r' in raw:
        raise ValueError('invalid skill bytes')
    try:
        text = raw.decode('utf-8', errors='strict')
        if not re.match(r'\A---\n', text) or not re.search(r'(?m)^---$', text[4:]):
            raise ValueError('invalid frontmatter boundary')
        fm = _parse_skill_frontmatter(text)
        category, name = _identity(ident).split('/')
        if fm.get('owner') != owner or fm.get('name') != name or fm.get('category') != category:
            raise ValueError('skill metadata mismatch')
        # Require an unambiguous owner line that the shared backup rewrite can replace.
        boundary = text.find('\n---', 3)
        lines = text[3:boundary].splitlines()
        if sum(bool(re.match(r'^owner\s*:', line)) for line in lines) != 1:
            raise ValueError('invalid skill owner line')
    except (BackupFilesError, UnicodeError) as exc:
        raise ValueError('invalid skill metadata') from exc
    return text


def _root(manager):
    root = Path(manager.skills_root)
    data = Path(manager.data_dir)
    if _is_link(data) or not data.is_dir() or root != data / 'skills' or _is_link(root) or not root.is_dir():
        raise ValueError('unsafe skills root')
    return root


def _paths(root, ident):
    category, name = _identity(ident).split('/')
    return root / category, root / category / name, root / category / name / 'SKILL.md'


def _candidates(root, limit):
    result = set()
    for category in os.scandir(root):
        if (
            not _SLUG.fullmatch(category.name)
            or _is_link(Path(category.path))
            or not category.is_dir(follow_symlinks=False)
        ):
            continue
        for name in os.scandir(category.path):
            if (
                _SLUG.fullmatch(name.name)
                and slugify(category.name) == category.name
                and slugify(name.name) == name.name
            ):
                result.add(category.name + '/' + name.name)
                if len(result) > 2 * limit:
                    raise ValueError('skill inventory limit exceeded')
    return result


def _name_collision(root, ident, *, replacing=()):
    category, name = _identity(ident).split('/')
    for candidate in os.scandir(root):
        if candidate.name == category or not _SLUG.fullmatch(candidate.name):
            continue
        if _is_link(Path(candidate.path)):
            # We cannot safely inspect whether a matching name is beneath it.
            return True
        if not candidate.is_dir(follow_symlinks=False):
            continue
        other = Path(candidate.path) / name
        if candidate.name + '/' + name in replacing:
            continue
        if other.exists() or _is_link(other):
            return True
    return False


def _check(manager, owner, limit):
    _owner(owner)
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid skill limit')
    return _root(manager)


def identifiers(manager, owner, *, limit):
    root = _check(manager, owner, limit)
    # Include candidates with an owned header even if the bundle is unsafe.
    result = []
    for ident in sorted(_candidates(root, limit)):
        category, directory, path = _paths(root, ident)
        if any(_is_link(part) for part in (category, directory, path)):
            continue
        try:
            if _read_skill_frontmatter(path).get('owner') == owner:
                result.append(ident)
        except (OSError, ValueError, BackupFilesError):
            continue
    if len(result) > limit:
        raise ValueError('skill inventory limit exceeded')
    return result


def _legacy_skills_exist(manager):
    legacy = Path(manager.data_dir) / 'skills.json'
    return legacy.exists() or _is_link(legacy)


MAX_RESOURCE_BYTES = 128 * 1024
MAX_RESOURCES = 32
MAX_RESOURCE_DEPTH = 8
_MAX_BASE64_LENGTH = 4 * ((MAX_RESOURCE_BYTES + 2) // 3)
_COMPONENT = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z')
_WIN_DEVICE = re.compile(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?\Z', re.I)


def validate_bundle_identity(ident):
    ident = _identity(ident)
    if any(_WIN_DEVICE.fullmatch(part) for part in ident.split('/')):
        raise ValueError('skill name is not portable')
    return ident


def validate_resource_path(path):
    """Validate a portable, relative bundle path; return it unchanged."""
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError('invalid resource path')
    parts = path.split('/')
    if (
        len(parts) > MAX_RESOURCE_DEPTH
        or any(not _COMPONENT.fullmatch(part) or part.endswith('.') or _WIN_DEVICE.fullmatch(part) for part in parts)
        or any(part.casefold() == 'skill.md' for part in parts)
    ):
        raise ValueError('invalid resource path')
    return path


def _as_text(content):
    if b'\0' not in content:
        try:
            return content.decode('utf-8')
        except UnicodeError:
            pass
    return None


def validate_files(files):
    """Validate an owned bundle snapshot; None represents an absent bundle."""
    if files is None:
        return None
    if not isinstance(files, dict) or 'SKILL.md' not in files or len(files) > MAX_RESOURCES + 1:
        raise ValueError('invalid skill files')
    total = 0
    for path, content in files.items():
        if path != 'SKILL.md':
            validate_resource_path(path)
        if not isinstance(content, bytes):
            raise ValueError('invalid skill file bytes')
        if path != 'SKILL.md' and len(content) > MAX_RESOURCE_BYTES:
            raise ValueError('resource too large')
        if path == 'SKILL.md' and _as_text(content) is None:
            raise ValueError('invalid skill file text')
        total += len(content)
    if total > MAX_SKILL_BYTES:
        raise ValueError('skill bundle too large')
    validate_transition_paths(files, None)
    return files


def validate_transition_paths(before, after):
    """Reject case-only and file/directory transitions across platforms."""
    seen = {}
    for path in set(before or {}) | set(after or {}):
        parts = path.split('/')
        for index in range(1, len(parts) + 1):
            spelling = '/'.join(parts[:index])
            value = spelling, index == len(parts)
            if seen.setdefault(spelling.casefold(), value) != value:
                raise ValueError('skill path collision')


def _decode_resources(values):
    try:
        files = {'SKILL.md': values['markdown'].encode('utf-8')}
        for path, content in values.get('resources', {}).items():
            validate_resource_path(path)
            if not isinstance(content, str) or len(content) > MAX_RESOURCE_BYTES:
                raise ValueError('invalid resource text')
            raw = content.encode('utf-8')
            if b'\0' in raw:
                raise ValueError('invalid resource text')
            files[path] = raw
        for path, encoded in values.get('binary_resources', {}).items():
            validate_resource_path(path)
            if path in files or not isinstance(encoded, str) or len(encoded) > _MAX_BASE64_LENGTH:
                raise ValueError('invalid binary resource')
            raw = base64.b64decode(encoded, validate=True)
            if _as_text(raw) is not None or base64.b64encode(raw).decode('ascii') != encoded:
                raise ValueError('noncanonical binary resource')
            files[path] = raw
        return files
    except (UnicodeError, binascii.Error) as exc:
        raise ValueError('invalid skill encoding') from exc


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'kind', 'id', 'values'} or record['kind'] != 'skill':
        raise ValueError('invalid skill record')
    ident = validate_bundle_identity(record['id'])
    values = record['values']
    groups = {'resources', 'binary_resources'}
    if not isinstance(values, dict) or 'markdown' not in values or set(values) - {'markdown'} - groups:
        raise ValueError('invalid skill fields')
    present = groups.intersection(values)
    if (
        not isinstance(values['markdown'], str)
        or len(values['markdown']) > MAX_SKILL_BYTES
        or any(not isinstance(values[group], dict) or not values[group] for group in present)
        or sum(len(values[group]) for group in present) > MAX_RESOURCES
    ):
        raise ValueError('invalid skill fields')
    files = _decode_resources(values)
    validate_files(files)
    _validate(files['SKILL.md'], ident, _PLACEHOLDER)
    result = {'markdown': values['markdown']}
    for group in sorted(present):
        result[group] = dict(sorted(values[group].items()))
    return {'kind': 'skill', 'id': ident, 'values': result}


def _record(ident, files, owner):
    validate_files(files)
    raw = files['SKILL.md']
    _validate(raw, ident, owner)
    try:
        portable = _rewrite_skill_owner(raw, owner, _PLACEHOLDER)
    except BackupFilesError as exc:
        raise ValueError('owner cannot be normalized') from exc
    values = {'markdown': portable.decode('utf-8')}
    for path, content in files.items():
        if path == 'SKILL.md':
            continue
        text = _as_text(content)
        if text is None:
            values.setdefault('binary_resources', {})[path] = base64.b64encode(content).decode('ascii')
        else:
            values.setdefault('resources', {})[path] = text
    return normalize({'kind': 'skill', 'id': ident, 'values': values})


def _current(root, ident, owner):
    """Return (state, snapshot); inspect the owner before any resource bytes."""
    category, directory, path = _paths(root, ident)
    for part in (category, directory):
        if _is_link(part):
            return 'blocked', None
        if not part.exists():
            return 'missing', None
        if not part.is_dir():
            return 'blocked', None
    try:
        if _is_link(path) or not path.is_file() or _read_skill_frontmatter(path).get('owner') != owner:
            return 'blocked', None
        files = {'SKILL.md': read_file_bytes(path, limit=MAX_SKILL_BYTES)}

        def walk(base, prefix=''):
            with os.scandir(base) as entries:
                first = next(entries, None)
                if first is None:
                    raise ValueError('empty resource directory')
                for entry in chain((first,), entries):
                    rel = prefix + entry.name
                    if rel == 'SKILL.md':
                        continue
                    validate_resource_path(rel)
                    entry_path = Path(entry.path)
                    if _is_link(entry_path):
                        raise ValueError('linked resource')
                    if entry.is_dir(follow_symlinks=False):
                        if len(rel.split('/')) >= MAX_RESOURCE_DEPTH:
                            raise ValueError('resource depth exceeded')
                        walk(entry_path, rel + '/')
                    elif entry.is_file(follow_symlinks=False):
                        if len(files) > MAX_RESOURCES:
                            raise ValueError('too many resources')
                        files[rel] = read_file_bytes(entry_path, limit=MAX_RESOURCE_BYTES)
                    else:
                        raise ValueError('unsafe resource')

        walk(directory)
        _record(ident, files, owner)
        return 'present', files
    except (OSError, ValueError, BackupFilesError):
        return 'blocked', None


def export_with_blocked(manager, owner, *, limit, known_ids=(), byte_budget=None, priority=()):
    root = _check(manager, owner, limit)
    if byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0):
        raise ValueError('invalid skill byte budget')
    known = {_identity(x) for x in known_ids}
    if len(known) > limit:
        raise ValueError('skill inventory limit exceeded')
    owned = set(identifiers(manager, owner, limit=limit))
    positions = {_identity(x): i for i, x in enumerate(priority)}
    records, blocked = [], set()
    for ident in sorted(owned | known, key=lambda x: (positions.get(x, len(positions)), x)):
        try:
            validate_bundle_identity(ident)
        except ValueError:
            blocked.add(ident)
            continue
        state, files = _current(root, ident, owner)
        # A missing old identity can be one half of an owner's category move.
        # An unreadable or foreign sibling still blocks that deletion.
        replacing = owned if state == 'missing' else ()
        if state == 'blocked' or _name_collision(root, ident, replacing=replacing):
            blocked.add(ident)
        elif state == 'present':
            record = _record(ident, files, owner)
            size = len(json.dumps(record, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            if byte_budget is not None and size > byte_budget:
                blocked.add(ident)
            else:
                records.append(record)
                if byte_budget is not None:
                    byte_budget -= size
        elif _legacy_skills_exist(manager):
            # An unexamined legacy store may contain the supposedly deleted skill.
            blocked.add(ident)
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('skill export limit exceeded')
    return records, sorted(blocked)


def prepare_changes(manager, owner, changes):
    _owner(owner)
    root = _root(manager)
    if not isinstance(changes, (list, tuple)):
        raise ValueError('invalid skill changes')
    seen = set()
    grouped = defaultdict(list)
    for change in changes:
        if not isinstance(change, (list, tuple)) or len(change) != 2:
            raise ValueError('invalid skill change')
        before, after = change
        if before is None and after is None:
            raise ValueError('empty skill change')
        before = normalize(before) if before is not None else None
        after = normalize(after) if after is not None else None
        ident = (before or after)['id']
        name = ident.split('/')[1]
        if ident in seen or (after is not None and after['id'] != ident):
            raise ValueError('duplicate or changed skill identity')
        seen.add(ident)
        grouped[name].append((ident, before, after))

    transitions, rejected = [], set()
    for group in grouped.values():
        identities = {ident for ident, _, _ in group}
        moving = (
            len(group) == 2
            and sum(before is None for _, before, _ in group) == 1
            and sum(after is None for _, _, after in group) == 1
        )
        if len(group) > 1 and not moving:
            rejected.update(identities)
            continue
        prepared = [_prepare_change(manager, root, owner, change, identities if moving else ()) for change in group]
        if any(item is None for item in prepared):
            rejected.update(identities)
        else:
            transitions.extend(prepared)
    return transitions, rejected


def _prepare_change(manager, root, owner, change, replacing):
    ident, before, after = change
    state, files = _current(root, ident, owner)
    if state == 'blocked' or _name_collision(root, ident, replacing=replacing):
        return None
    if state == 'missing' and (before is not None or _legacy_skills_exist(manager)):
        return None
    if state == 'present' and _record(ident, files, owner) != before:
        return None
    try:
        next_files = None
        if after:
            next_files = _decode_resources(after['values'])
            next_raw = _rewrite_skill_owner(next_files['SKILL.md'], _PLACEHOLDER, owner)
            _validate(next_raw, ident, owner)
            next_files['SKILL.md'] = next_raw
            validate_files(next_files)
        validate_transition_paths(files, next_files)
    except (BackupFilesError, ValueError, UnicodeError):
        return None
    return ident, files, next_files
