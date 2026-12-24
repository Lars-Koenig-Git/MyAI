"""Three-way merge decisions for portable MyAI records.

Each device retains the hashes of the last agreed records. A record is advanced
only from a common hash. An absent current record is a deletion if both devices
previously agreed it existed. The code does not choose a winner for concurrent
edits or for peer histories that disagree.
"""

import hashlib
import json
from dataclasses import dataclass

_UNKNOWN = object()


def identity(record):
    kind = record['kind']
    family = 'note' if kind == 'task' else kind
    return family, record['id']


def digest(record):
    if record is None:
        return None
    values = record['values']
    if record['kind'] == 'calendar':
        # The ID controls where the local event lives. Existing local calendar
        # labels and colors are kept even if they differ between devices.
        # The project an appointment is filed in (protocol 30) counts only while it is set, so an
        # appointment without a project keeps the hash it had before.
        project = {'project_id': values['project_id']} if 'project_id' in values else {}
        values = {'calendar_id': values['calendar']['id'], 'event': values['event'], **project}
    elif record['kind'] == 'project' and {'literature', 'workspace', 'sheet', 'packages', 'tables'} & set(values):
        # Literatur 3, protocol 32: a project's literature collection is joined work by work after the
        # sync and is no part of the project itself. The project keeps the hash it has without one.
        # O1, protocol 34: the same for its folders and pinned chats, joined entry by entry.
        # O1 Paket 2, protocol 35: and for its sheet, joined line by line.
        # Umbaupaket 12, protocol 40: and for the values add-ons keep in it, joined key by key.
        # 14a (A2), protocol 43: and for how its tables are read, joined table by table.
        joined = ('literature', 'workspace', 'sheet', 'packages', 'tables')
        values = {key: value for key, value in values.items() if key not in joined}
    elif record['kind'] == 'preference' and record['id'] in ('about-me', 'prompts'):
        # O1 Paket 2, protocol 35: the page „Über dich“ is joined entry by entry after the sync; two devices never
        # disagree about it, so it is never a conflict. Protocol 39: the same for the prompts the person changed.
        values = {}
    elif record['kind'] == 'chat' and 'deleted' in values:
        # CA2b: what a device knows to be deleted is no part of the conversation. Two devices with
        # the same conversation agree, also when the deletion reached one of them through an older
        # device that passes no such list on.
        values = {key: value for key, value in values.items() if key != 'deleted'}
    value = {'kind': record['kind'], 'id': record['id'], 'values': values}
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':')).encode(
        'utf-8'
    )
    return hashlib.sha256(encoded).hexdigest()


def _same_migrated_text(left, right):
    """A previously synced note may have different local storage dates."""
    if not left or not right or left['kind'] != 'document' or right['kind'] != 'document':
        return False
    a, b = left['values'], right['values']
    if (
        a.get('version_count') != 1
        or b.get('version_count') != 1
        or a.get('proposals')
        or b.get('proposals')
        or len(a['versions']) != 1
        or len(b['versions']) != 1
        or a['versions'][0]['summary'] != 'Aus Notes übernommen'
    ):
        return False
    if a.get('session_id') and b.get('session_id') and a['session_id'] != b['session_id']:
        return False
    record_fields = {'created_at', 'updated_at', 'versions', 'session_id'}
    version_fields = {'created_at', 'source'}
    return {k: v for k, v in a.items() if k not in record_fields} == {
        k: v for k, v in b.items() if k not in record_fields
    } and {k: v for k, v in a['versions'][0].items() if k not in version_fields} == {
        k: v for k, v in b['versions'][0].items() if k not in version_fields
    }


@dataclass(frozen=True)
class Plan:
    changes: tuple
    conflicts: tuple
    baseline: dict


def shared_bases(local, remote, local_pending, remote_pending, *, local_current=None, remote_current=None):
    """A staged hash becomes common after the peer reports the same hash."""
    left = dict(local)
    right = dict(remote)
    a_staged, b_staged = local_pending or {}, remote_pending or {}
    observed_local, observed_remote = local_current or {}, remote_current or {}
    for key in local.keys() | remote.keys() | a_staged.keys() | b_staged.keys():
        a, b = local.get(key, _UNKNOWN), remote.get(key, _UNKNOWN)
        x, y = a_staged.get(key, _UNKNOWN), b_staged.get(key, _UNKNOWN)
        if x == y and x is not _UNKNOWN:
            agreed = x
        else:
            overlaps = (
                {value for value, other in ((x, b), (a, y)) if value is not _UNKNOWN and value == other}
                if a != b
                else set()
            )
            # One device can commit a pending transition before its peer is
            # interrupted. The peer's unchanged record proves that transition
            # even if its local history was never saved. Absence is not proof.
            for staged, actual in ((x, observed_remote.get(key)), (y, observed_local.get(key))):
                if staged not in (_UNKNOWN, None) and staged == actual:
                    overlaps.add(staged)
            if len(overlaps) != 1:
                continue
            agreed = overlaps.pop()
        left[key] = right[key] = agreed
    return left, right


def plan(local, remote, *, local_base, remote_base, blocked=()):
    """Compute this device's changes and the proposed common base."""
    local = {identity(record): record for record in local}
    remote = {identity(record): record for record in remote}
    blocked = set(blocked)
    changes = []
    conflicts = []
    baseline = dict(local_base)
    for key in sorted(local.keys() | remote.keys() | local_base.keys() | remote_base.keys()):
        if key in blocked:
            continue
        a, b = local.get(key), remote.get(key)
        a_digest, b_digest = digest(a), digest(b)
        if a_digest == b_digest:
            if a is not None or key in local_base or key in remote_base:
                baseline[key] = a_digest
            continue
        from_local, from_remote = local_base.get(key, _UNKNOWN), remote_base.get(key, _UNKNOWN)
        if from_local != from_remote:
            conflicts.append(key)
            continue
        common = None if from_local is _UNKNOWN else from_local
        if a_digest == common:
            changes.append((a, b))
            baseline[key] = b_digest
        elif b_digest == common:
            baseline[key] = a_digest
        elif _same_migrated_text(a, b):
            # Preserve any original chat linkage and AI origin, then prefer
            # the earlier date. Both devices choose the same record.
            chosen = min(
                (a, b),
                key=lambda r: (
                    not r['values'].get('session_id'),
                    r['values']['versions'][0]['source'] != 'ai',
                    r['values']['created_at'],
                    digest(r),
                ),
            )
            if chosen is b:
                changes.append((a, b))
            baseline[key] = digest(chosen)
        else:
            conflicts.append(key)
    return Plan(tuple(changes), tuple(conflicts), baseline)
