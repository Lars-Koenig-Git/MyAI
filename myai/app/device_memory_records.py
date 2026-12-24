"""Portable confirmed memory records; no storage, locking or transport side effects.

The caller must hold the MemoryManager transaction across reading and saving the
entire returned list. Replacement chains are validated and transferred as complete aggregates.
Local usage counts never enter portable records.
"""

from copy import deepcopy
import re
import json

_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}\Z')
_REQUIRED = {'text', 'timestamp', 'source', 'category'}
_OPTIONAL = {
    'session_id',
    'proposal_id',
    'character',
    'kind',
    'source_message_id',
    'replaces_id',
    'superseded_by',
    'superseded_at',
    'pinned',
    'superseded_entry_deleted',
    'replacement_origin_deleted',
}
_STORED = _REQUIRED | _OPTIONAL | {'id', 'owner', 'uses'}
_MAX_TEXT = 256 * 1024


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('owner required')


def _identity(value):
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in {'.', '..'}:
        raise ValueError('invalid memory identity')
    return value


def _limit(limit):
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid limit')


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'kind', 'id', 'values'} or record['kind'] != 'memory':
        raise ValueError('invalid memory record')
    ident = _identity(record['id'])
    values = record['values']
    if not isinstance(values, dict) or not _REQUIRED <= values.keys() or set(values) - _REQUIRED - _OPTIONAL:
        raise ValueError('invalid memory fields')
    values = dict(values)
    for key in ('text', 'category'):
        value = values[key]
        if not isinstance(value, str) or not value.strip() or len(value.encode('utf-8')) > _MAX_TEXT:
            raise ValueError('invalid memory text')
    if type(values['timestamp']) is not int or not 0 <= values['timestamp'] < 2**63:
        raise ValueError('invalid memory timestamp')
    if values['source'] not in ('user', 'ai_agent', 'confirmed_proposal', 'auto', 'unknown'):
        raise ValueError('unsupported memory source')
    if 'pinned' in values and type(values['pinned']) is not bool:
        raise ValueError('invalid memory pin')
    for marker, reference in (
        ('superseded_entry_deleted', 'superseded_by'),
        ('replacement_origin_deleted', 'replaces_id'),
    ):
        if marker in values and (values[marker] is not True or reference not in values):
            raise ValueError('invalid deleted replacement marker')
    for key in ('session_id', 'proposal_id', 'source_message_id', 'replaces_id', 'superseded_by'):
        if key in values:
            _identity(values[key])
    for key in ('character', 'kind'):
        if key in values and (not isinstance(values[key], str) or len(values[key].encode('utf-8')) > 4096):
            raise ValueError('invalid memory provenance')
    if ('superseded_by' in values) != ('superseded_at' in values):
        raise ValueError('incomplete replacement provenance')
    if 'superseded_at' in values and (
        type(values['superseded_at']) is not int or not 0 <= values['superseded_at'] < 2**63
    ):
        raise ValueError('invalid replacement timestamp')
    if values.get('replaces_id') == ident or values.get('superseded_by') == ident:
        raise ValueError('self-replacing memory')
    if values['source'] == 'confirmed_proposal':
        if values.get('proposal_id') != ident or not values.get('session_id') or 'character' not in values:
            raise ValueError('incomplete confirmed proposal provenance')
        if ('kind' in values) != ('source_message_id' in values):
            raise ValueError('incomplete review provenance')
    elif {'proposal_id', 'kind', 'source_message_id'} & values.keys():
        raise ValueError('unexpected proposal provenance')
    return {'kind': 'memory', 'id': ident, 'values': values}


def _record(entry):
    if not isinstance(entry, dict) or set(entry) - _STORED:
        raise ValueError('unsupported stored memory')
    return normalize(
        {
            'kind': 'memory',
            'id': entry.get('id'),
            'values': {key: entry[key] for key in _REQUIRED | _OPTIONAL if key in entry},
        }
    )


def _index(entries):
    if not isinstance(entries, list):
        raise ValueError('entries must be a list')
    index = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get('id'), str):
            index.setdefault(entry['id'], []).append(entry)
    return index


def _components(index):
    """Include every claimant and reference, including malformed/foreign rows."""
    graph = {ident: set() for ident in index}
    for ident, entries in index.items():
        for entry in entries:
            for field in ('replaces_id', 'superseded_by'):
                other = entry.get(field)
                if isinstance(other, str) and other:
                    graph.setdefault(other, set()).add(ident)
                    graph[ident].add(other)
    result = {}
    for ident in graph:
        if ident in result:
            continue
        component, pending = set(), [ident]
        while pending:
            current = pending.pop()
            if current not in component:
                component.add(current)
                pending.extend(graph[current] - component)
        for current in component:
            result[current] = component
    return result


def _valid_component(index, component, owner):
    characters = set()
    edges = set()
    for ident in component:
        matches = index.get(ident, [])
        if not matches:
            continue
        if len(matches) != 1 or matches[0].get('owner') != owner:
            return False
        row = matches[0]
        try:
            _record(row)
        except (ValueError, UnicodeError):
            return False
        characters.add(row.get('character', ''))
        previous, following = row.get('replaces_id'), row.get('superseded_by')
        for other, reciprocal, marker, edge in (
            (previous, 'superseded_by', 'replacement_origin_deleted', (previous, ident)),
            (following, 'replaces_id', 'superseded_entry_deleted', (ident, following)),
        ):
            if other is None:
                continue
            matches_other = index.get(other, [])
            if matches_other:
                if marker in row or len(matches_other) != 1 or matches_other[0].get(reciprocal) != ident:
                    return False
            elif row.get(marker) is not True:
                return False
            edges.add(edge)
    incoming = {ident: 0 for ident in component}
    outgoing = {ident: 0 for ident in component}
    for source, target in edges:
        outgoing[source] += 1
        incoming[target] += 1
    return (
        len(characters) == 1
        and all(n <= 1 for n in incoming.values())
        and all(n <= 1 for n in outgoing.values())
        and sum(n == 0 for n in incoming.values()) == 1
        and len(edges) == len(component) - 1
    )


def source_keys(record):
    """Return stable source references for the caller's ownership checks."""
    values = normalize(record)['values']
    return {key: values[key] for key in ('session_id', 'source_message_id', 'proposal_id') if key in values}


def linked_identities(records, identifiers):
    rows = [{'id': record['id'], **record['values']} for record in records]
    components = _components(_index(rows))
    return {related for ident in identifiers for related in components.get(ident, {ident})}


def identifiers(entries, owner, *, limit):
    _owner(owner)
    _limit(limit)
    ids = set()
    for entry in entries:
        if isinstance(entry, dict) and entry.get('owner') == owner:
            ids.add(_identity(entry.get('id')))
    if len(ids) > limit:
        raise ValueError('memory inventory limit exceeded')
    return sorted(ids)


def export_with_blocked(entries, owner, *, limit, known_ids=(), byte_budget=None, priority=()):
    _owner(owner)
    _limit(limit)
    if byte_budget is not None and (type(byte_budget) is not int or byte_budget < 0):
        raise ValueError('invalid memory byte budget')
    index = _index(entries)
    components = _components(index)
    owned = identifiers(entries, owner, limit=limit)
    owned_set = set(owned)
    blocked, records, visited = set(), [], set()
    positions = {ident: i for i, ident in enumerate(priority)}
    ordered = sorted(owned, key=lambda ident: (positions.get(ident, len(positions)), ident))
    for ident in ordered:
        if ident in visited:
            continue
        component = components[ident]
        visited.update(component)
        if not _valid_component(index, component, owner):
            blocked.update(component & owned_set)
            continue
        group = [_record(index[item][0]) for item in sorted(component) if item in index]
        size = sum(
            len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))
            for record in group
        )
        if byte_budget is not None and size > byte_budget:
            blocked.update(component & owned_set)
            continue
        if byte_budget is not None:
            byte_budget -= size
        records.extend(group)
    for ident in known_ids:
        _identity(ident)
        if ident not in owned_set and ident in components and not _valid_component(index, components[ident], owner):
            blocked.add(ident)
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('memory export limit exceeded')
    return records, sorted(blocked)


def apply_batch(entries, owner, changes):
    """Apply independent changes, atomically per replacement component.

    Return a new full list and conflict IDs. A failed member rejects its entire
    connected component; unrelated changes can succeed. The caller persists the
    returned list under the manager's lock and journals only successful changes.
    """
    _owner(owner)
    index = _index(entries)
    if not isinstance(changes, (list, tuple)):
        raise ValueError('invalid changes')
    normalized, seen, conflicts = {}, set(), set()
    for change in changes:
        if not isinstance(change, (tuple, list)) or len(change) != 2:
            raise ValueError('invalid change')
        existing, incoming = change
        if existing is None and incoming is None:
            raise ValueError('change requires a memory')
        existing = normalize(existing) if existing is not None else None
        incoming = normalize(incoming) if incoming is not None else None
        ident = (existing or incoming)['id']
        if incoming is not None and incoming['id'] != ident:
            raise ValueError('memory identity cannot change')
        if ident in seen:
            raise ValueError('duplicate change')
        seen.add(ident)
        normalized[ident] = (existing, incoming)

    # Union the current and desired edges; a change cannot detach a bad chain
    # or commit half a chain merely by removing its reference.
    graph_rows = list(entries)
    for ident, (existing, incoming) in normalized.items():
        for record in (existing, incoming):
            if record:
                graph_rows.append({'id': ident, **record['values']})
    components = _components(_index(graph_rows))
    current_components = _components(index)
    processed = set()
    accepted = set()
    for ident in normalized:
        if ident in processed:
            continue
        component = components[ident]
        changed = component & seen
        processed.update(changed)
        valid = True
        current_component = component & index.keys()
        # Validate each chain once, even for large batches.
        checked = set()
        for item in current_component:
            if item not in checked:
                chain = current_components[item]
                checked.update(chain)
                if not _valid_component(index, chain, owner):
                    valid = False
        for item in changed:
            existing, incoming = normalized[item]
            matches = index.get(item, [])
            actual = None
            if len(matches) > 1 or (matches and matches[0].get('owner') != owner):
                valid = False
            elif matches:
                try:
                    actual = _record(matches[0])
                except (ValueError, UnicodeError):
                    valid = False
            if actual != existing:
                valid = False
        proposed = {key: index[key] for key in current_component}
        for item in changed:
            incoming = normalized[item][1]
            if incoming is None:
                proposed.pop(item, None)
            else:
                proposed[item] = [{'id': item, 'owner': owner, **incoming['values']}]
        proposed_components = _components(proposed)
        checked.clear()
        for item in proposed:
            if item not in checked:
                chain = proposed_components[item]
                checked.update(chain)
                if not _valid_component(proposed, chain, owner):
                    valid = False
        if valid:
            accepted.update(changed)
        else:
            conflicts.update(changed)

    replacements = {}
    for ident in normalized:
        if ident not in accepted:
            continue
        incoming = normalized[ident][1]
        matches = index.get(ident, [])
        if incoming is None:
            replacements[ident] = None
        else:
            uses = deepcopy(matches[0].get('uses', 0)) if matches else 0
            replacements[ident] = {'id': ident, 'owner': owner, **incoming['values'], 'uses': uses}
    result = []
    for entry in entries:
        ident = entry.get('id') if isinstance(entry, dict) else None
        if ident in replacements:
            value = replacements.pop(ident)
            if value is not None:
                result.append(value)
        else:
            result.append(deepcopy(entry))
    result.extend(item for item in replacements.values() if item is not None)
    return result, sorted(conflicts)


def apply_change(entries, owner, existing, incoming):
    return apply_batch(entries, owner, [(existing, incoming)])
