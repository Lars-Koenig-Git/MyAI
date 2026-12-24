"""Portable records and framed exchange for the direct device sync."""

import hashlib
import json
import re
from collections import defaultdict

from myai import project_sheet, project_workspace
from myai.base.database import ChatMessage, GalleryImage, Session
from sqlalchemy import case, func, true

from myai.app.direct_note_session import SYNC_VERSION
from myai.app import device_calendar_catalog as calendar_catalog
from myai.app import device_calendar_records as calendars
from myai.app import device_chat_records as chats
from myai.app import device_contact_records as contacts
from myai.app import device_document_records as documents
from myai.app import device_gallery_records as gallery
from myai.app import device_memory_records as memories
from myai.app import device_note_records as notes
from myai.app import device_preference_records as preferences
from myai.app import device_project_records as projects
from myai.app import device_skill_bundle_records as skill_bundles
from myai.app import device_work_records as work
from myai.app.device_attachment_refs import every_message
from myai.app.packages import data_sync
from myai.app.device_sync_merge import digest, identity
from myai.app.direct_note_preview import exchange_message

_MODULES = {
    'note': notes,
    'task': notes,
    'calendar': calendars,
    'chat': chats,
    'project': projects,
    'document': documents,
    'memory': memories,
    'preference': preferences,
    'gallery': gallery,
    'gallery_album': gallery,
    'skill': skill_bundles,
    'work': work,
    'contact': contacts,
    'calendar_catalog': calendar_catalog,
}
_HISTORY_FAMILIES = frozenset(_MODULES) - {'task'}
_LIMIT = 10000
_MAX_SYNC_FRAME = 32 * 1024 * 1024
_CHAT_FRAME_BUDGET = 8 * 1024 * 1024
_PROJECT_FRAME_BUDGET = 4 * 1024 * 1024
_DOCUMENT_FRAME_BUDGET = 8 * 1024 * 1024
_MEMORY_FRAME_BUDGET = 4 * 1024 * 1024
_PREFERENCE_FRAME_BUDGET = 1024 * 1024
_GALLERY_FRAME_BUDGET = 1024 * 1024  # per gallery family; bytes use the separate chunk stream
_SKILL_FRAME_BUDGET = 1024 * 1024
_CONTACT_FRAME_BUDGET = 1024 * 1024
_CALENDAR_FRAME_BUDGET = 1024 * 1024
_FIELDS = {'version', 'records', 'excluded', 'blocked', 'baseline', 'pending'}
# N1 a, protocol 36: which agreed chat settings a device holds, [chat id, hash of the agreed chat, hash of the
# settings]; stored settings count only where both devices hold the same (device_chat_merge).
CHAT_BASES = 'chat_bases'


def _key(parts):
    family, identifier = parts
    if (
        not isinstance(family, str)
        or family not in _HISTORY_FAMILIES
        or not isinstance(identifier, str)
        or not identifier.strip()
        or len(identifier) > 256
        or any(ord(char) < 32 for char in identifier)
    ):
        raise ValueError('Invalid record key')
    if family == 'preference':
        preferences.check_identifier(identifier)
    return family, identifier


def normalize_packet(value):
    modules = _MODULES
    if (
        not isinstance(value, dict)
        or set(value) != (_FIELDS | {CHAT_BASES})
        or type(value['version']) is not int
        or value['version'] != SYNC_VERSION
        or type(value['excluded']) is not int
        or not 0 <= value['excluded'] <= 1_000_000
    ):
        raise ValueError('Invalid transfer message')
    raw = value['records']
    max_entries = _LIMIT * len(_HISTORY_FAMILIES)
    if not isinstance(raw, list) or len(raw) > max_entries:
        raise ValueError('Invalid record count')
    records = []
    seen = set()
    calendar_details = {}
    for record in raw:
        kind = record.get('kind') if isinstance(record, dict) else None
        module = modules.get(kind) if isinstance(kind, str) else None
        if module is None:
            raise ValueError('Unsupported record kind')
        canonical = module.normalize(record)
        key = identity(canonical)
        if key in seen:
            raise ValueError('Duplicate record')
        seen.add(key)
        if kind == 'calendar':
            calendar = canonical['values']['calendar']
            if calendar_details.setdefault(calendar['id'], calendar) != calendar:
                raise ValueError('Conflicting calendar data')
        records.append(canonical)
    catalog = {record['id']: record['values'] for record in records if record['kind'] == 'calendar_catalog'}
    for identifier, details in calendar_details.items():
        if catalog.get(identifier) != {'name': details['name'], 'color': details['color']}:
            raise ValueError('Calendar event is missing its catalog entry')
    work_sessions = set()
    for record in records:
        if record['kind'] != 'work':
            continue
        session = record['values']['session_id']
        if session in work_sessions or not all(('chat', key) in seen for key in work.linked_chats(record)):
            raise ValueError('Work conversations are incomplete or ambiguous')
        work_sessions.add(session)
    _check_gallery_links(records, seen)
    raw_blocked = value['blocked']
    if not isinstance(raw_blocked, list) or len(raw_blocked) > max_entries:
        raise ValueError('Invalid sync inventory')
    blocked = set()
    for raw in raw_blocked:
        if not isinstance(raw, list) or len(raw) != 2:
            raise ValueError('Invalid blocked record')
        key = _key(raw)
        if key in blocked or key in seen:
            raise ValueError('Duplicate record')
        blocked.add(key)
    baseline = _normalize_hashes(value['baseline'])
    pending = None if value['pending'] is None else _normalize_hashes(value['pending'])
    packet = {
        'version': SYNC_VERSION,
        'records': records,
        'excluded': value['excluded'],
        'blocked': [list(key) for key in sorted(blocked)],
        'baseline': baseline,
        'pending': pending,
    }
    packet[CHAT_BASES] = _chat_bases(value[CHAT_BASES], 2 * max_entries)
    return packet


def _chat_bases(raw, limit):
    if not isinstance(raw, list) or len(raw) > limit:
        raise ValueError('Invalid chat bases')
    seen = set()
    for entry in raw:
        if (
            not isinstance(entry, list)
            or len(entry) != 3
            or not isinstance(entry[0], str)
            or not 0 < len(entry[0]) <= 256
            or not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) for value in entry[1:])
            or (entry[0], entry[1]) in seen
        ):
            raise ValueError('Invalid chat bases')
        seen.add((entry[0], entry[1]))
    return sorted(raw)


def _normalize_hashes(raw_entries):
    if not isinstance(raw_entries, list) or len(raw_entries) > _LIMIT * len(_HISTORY_FAMILIES):
        raise ValueError('Invalid sync history')
    hashes = {}
    for raw in raw_entries:
        if not isinstance(raw, list) or len(raw) != 3:
            raise ValueError('Invalid baseline record')
        key = _key(raw[:2])
        digest = raw[2]
        if key in hashes or (
            digest is not None and (not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest))
        ):
            raise ValueError('Invalid baseline record')
        hashes[key] = digest
    return [[*key, digest] for key, digest in sorted(hashes.items())]


def _check_gallery_links(records, seen):
    gallery_images = {record['id']: record['values'] for record in records if record['kind'] == 'gallery'}
    for values in gallery_images.values():
        if (session := values.get('session_id')) and ('chat', session) not in seen:
            raise ValueError('Gallery conversation is incomplete')
    for record in records:
        if record['kind'] == 'chat':
            for identifier in chats.gallery_receipts(record):
                image = gallery_images.get(identifier)
                if image is None or not chats.gallery_binding(
                    record['id'], image.get('session_id'), image['is_active']
                ):
                    raise ValueError('Gallery receipt does not match its image')
        elif record['kind'] == 'gallery_album':
            cover = record['values']['cover_id']
            if cover is not None and cover not in gallery_images:
                raise ValueError('Gallery album cover is incomplete')


def _components(edges):
    neighbors = defaultdict(set)
    for left, right in edges:
        neighbors[left].add(right)
        neighbors[right].add(left)
    pending = set(neighbors)
    while pending:
        group = set()
        queue = [pending.pop()]
        while queue:
            key = queue.pop()
            if key not in group:
                group.add(key)
                queue.extend(neighbors[key] - group)
        pending.difference_update(group)
        yield group


def _gallery_edges(records):
    for record in records:
        kind, identifier = identity(record)
        values = record['values']
        if kind == 'gallery' and (session := values.get('session_id')):
            yield (kind, identifier), ('chat', session)
        elif kind == 'gallery_album' and (cover := values['cover_id']) is not None:
            yield (kind, identifier), ('gallery', cover)
        elif kind == 'chat':
            for image in chats.gallery_receipts(record):
                yield (kind, identifier), ('gallery', image)


def related_record_groups(records, *, additional_edges=(), blocked=(), changing_calendars=()):
    edges = list(additional_edges)
    edges.extend(_gallery_edges(records))
    skills_by_name = defaultdict(set)
    for key in blocked:
        if key[0] == 'skill':
            skills_by_name[key[1].rsplit('/', 1)[-1]].add(key)
    for record in records:
        if record['kind'] == 'work':
            edges.extend((('work', record['id']), ('chat', session)) for session in work.linked_chats(record))
        elif record['kind'] == 'skill':
            skills_by_name[record['id'].rsplit('/', 1)[-1]].add(identity(record))
        elif record['kind'] == 'calendar':
            identifier = record['values']['calendar']['id']
            if identifier in changing_calendars:
                edges.append((identity(record), ('calendar_catalog', identifier)))
    for keys in skills_by_name.values():
        if len(keys) > 1:
            anchor = keys.pop()
            edges.extend((anchor, key) for key in keys)
    return list(_components(edges))


def _owned_gallery_edges(db, owner):
    rows = (
        db.query(GalleryImage.id, GalleryImage.session_id)
        .filter(
            GalleryImage.owner == owner,
            GalleryImage.session_id.is_not(None),
        )
        .limit(2 * _LIMIT + 1)
        .all()
    )
    if len(rows) > 2 * _LIMIT:
        raise ValueError('Linked gallery inventory limit exceeded')
    return [(('gallery', image), ('chat', session)) for image, session in rows]


def _check_turn(index, initiator):
    valid = index is None if initiator else type(index) is int and 0 <= index < 2**63
    if not valid:
        raise ValueError('Invalid transfer rotation')


def _check_identifiers(family, values):
    if not isinstance(values, list) or len(values) > 2 * _LIMIT:
        raise ValueError('Invalid transfer inventory')
    for identifier in values:
        _key((family, identifier))


def _rotation(local, remote, turn):
    sequence = sorted(set(local).union(remote))
    if not sequence:
        return ()
    start = turn % len(sequence)
    return sequence[start:] + sequence[:start]


def _known(family, baseline, pending):
    return {identifier for kind, identifier in baseline.keys() | (pending or {}).keys() if kind == family}


def _identifiers(db, owner, baseline, pending, family, adapter):
    result = _known(family, baseline, pending).union(adapter.identifiers(db, owner, limit=2 * _LIMIT))
    if len(result) > 2 * _LIMIT:
        raise ValueError('Transfer inventory limit exceeded')
    return result


def priority_inventory(db, owner, baseline, pending, *, memory_entries=None, owner_prefs=None, skills_manager=None):
    adapters = {'chat': chats}
    adapters.update(project=projects, document=documents)
    adapters['work'] = work
    adapters['contact'] = contacts
    adapters['calendar_catalog'] = calendar_catalog
    inventory = {
        family: _identifiers(db, owner, baseline, pending, family, adapter) for family, adapter in adapters.items()
    }
    known = _known('memory', baseline, pending)
    inventory['memory'] = known.union(memories.identifiers(memory_entries, owner, limit=2 * _LIMIT))
    if len(inventory['memory']) > 2 * _LIMIT:
        raise ValueError('Memory inventory limit exceeded')
    known = _known('preference', baseline, pending)
    records, blocked = (
        ([], []) if owner_prefs is None else preferences.export_with_blocked(owner_prefs, limit=_LIMIT, known_ids=known)
    )
    inventory['preference'] = known.union(blocked, (record['id'] for record in records))
    for family in ('gallery', 'gallery_album'):
        known = _known(family, baseline, pending)
        inventory[family] = known.union(gallery.identifiers(db, owner, limit=2 * _LIMIT, family=family))
        if len(inventory[family]) > 2 * _LIMIT:
            raise ValueError('Gallery inventory limit exceeded')
    inventory['skill'] = _known('skill', baseline, pending).union(
        skill_bundles.identifiers(skills_manager, owner, limit=2 * _LIMIT)
    )
    if len(inventory['skill']) > 2 * _LIMIT:
        raise ValueError('Skill inventory limit exceeded')
    return inventory


def negotiate_priority(conn, *, local, initiator, turn, peer_fingerprint, check_access):
    connection = {'peer_fingerprint': peer_fingerprint, 'check_access': check_access, 'initiator': initiator}

    def parse(value):
        if (
            not isinstance(value, dict)
            or set(value) != {'version', 'inventory', 'turn'}
            or type(value['version']) is not int
            or value['version'] != SYNC_VERSION
            or not isinstance(value['inventory'], dict)
            or set(value['inventory']) != set(local)
        ):
            raise ValueError('Invalid transfer inventory')
        for family, identifiers in value['inventory'].items():
            _check_identifiers(family, identifiers)
        _check_turn(value['turn'], initiator)
        return value

    remote = exchange_message(
        conn,
        **connection,
        max_frame=_MAX_SYNC_FRAME,
        parse=parse,
        message={
            'version': SYNC_VERSION,
            'inventory': {family: sorted(ids) for family, ids in local.items()},
            'turn': turn if initiator else None,
        },
    )
    index = turn if initiator else remote['turn']
    return {family: _rotation(ids, remote['inventory'][family], index) for family, ids in local.items()}


def _matching_rows(query, column, identifiers):
    identifiers = tuple(identifiers)
    for start in range(0, len(identifiers), 256):
        yield from query.filter(column.in_(identifiers[start : start + 256]))


def _proposal_locations(db, identifiers):
    matches = defaultdict(list)
    if not identifiers:
        return matches
    valid = case((func.json_valid(ChatMessage.meta_data), ChatMessage.meta_data), else_='{}')
    proposals = func.json_each(valid, '$.memory_proposals').table_valued('value', 'type', joins_implicitly=True)
    proposal = case((proposals.c.type == 'object', proposals.c.value), else_='{}')
    identity = func.json_extract(proposal, '$.id')
    query = (
        db.query(identity, Session.owner, ChatMessage.session_id)
        .select_from(ChatMessage)
        .outerjoin(Session, Session.id == ChatMessage.session_id)
        .join(proposals, true())
        .filter(ChatMessage.meta_data.contains('"memory_proposals"'))
    )
    for identifier, owner, chat_id in _matching_rows(query, identity, identifiers):
        matches[identifier].append((owner, chat_id))
    return matches


def memory_source_conflicts(db, owner, records):
    """Preserve missing historical references while rejecting occupied foreign IDs."""
    sources = {record['id']: memories.source_keys(record) for record in records}
    sessions = {
        ident: (user, name)
        for ident, user, name in _matching_rows(
            db.query(Session.id, Session.owner, Session.name),
            Session.id,
            {source['session_id'] for source in sources.values() if 'session_id' in source},
        )
    }
    messages = {
        ident: (chat_id, role)
        for ident, chat_id, role in _matching_rows(
            db.query(ChatMessage.id, ChatMessage.session_id, ChatMessage.role),
            ChatMessage.id,
            {source['source_message_id'] for source in sources.values() if 'source_message_id' in source},
        )
    }
    proposals = _proposal_locations(db, {s['proposal_id'] for s in sources.values() if 'proposal_id' in s})
    conflicts = set()
    for identifier, source in sources.items():
        session = source.get('session_id')
        message = source.get('source_message_id')
        if session in sessions and (
            sessions[session][0] != owner or (sessions[session][1] or '').strip() in chats.PRIVATE_CHAT_NAMES
        ):
            conflicts.add(identifier)
        if message in messages and messages[message] != (session, 'user'):
            conflicts.add(identifier)
        matches = proposals.get(source.get('proposal_id'), [])
        if matches and matches != [(owner, session)]:
            conflicts.add(identifier)
    return conflicts


def chat_proposal_conflicts(db, owner, records, memory_entries):
    claims = defaultdict(set)
    for record in records:
        for message in every_message(record):
            for proposal in message['metadata'].get('memory_proposals', []):
                claims[proposal['id']].add(record['id'])
    if not claims:
        return set()
    locations = _proposal_locations(db, claims)
    memory_claims = defaultdict(list)
    for entry in memory_entries:
        ids = {value for key in ('id', 'proposal_id') if isinstance(value := entry.get(key), str)}
        for identifier in ids & claims.keys():
            memory_claims[identifier].append((entry.get('owner'), entry.get('session_id'), entry.get('proposal_id')))
    conflicts = set()
    for identifier, chat_ids in claims.items():
        found = locations.get(identifier, [])
        if len(chat_ids) != 1:
            conflicts.update(chat_ids)
            continue
        (chat_id,) = chat_ids
        memories_found = memory_claims[identifier]
        if (found and found != [(owner, chat_id)]) or (
            memories_found and memories_found != [(owner, chat_id, identifier)]
        ):
            conflicts.add(chat_id)
    return conflicts


def capture(
    db,
    owner,
    baseline,
    pending=None,
    *,
    priority=None,
    memory_entries=None,
    owner_prefs=None,
    upload_store=None,
    gallery_store=None,
    skills_manager=None,
    too_large=None,
    packages_waiting=None,
    tables_waiting=None,
):
    """This device's packet. ``too_large``: a set that gets the chats over a limit of the sync;
    ``packages_waiting`` one that gets the projects whose add-on values wait for a later sync, ``tables_waiting``
    those whose readings of tables wait."""
    modules = _MODULES
    local_notes, notes_blocked = notes.export_with_blocked(
        db,
        owner,
        limit=_LIMIT,
        upload_store=upload_store,
        known_ids=_known('note', baseline, pending),
    )
    local_events, events_blocked = calendars.export_with_blocked(db, owner, limit=_LIMIT)
    blocked = [['note', identifier] for identifier in notes_blocked]
    blocked.extend(['calendar', identifier] for identifier in events_blocked)
    records = local_notes + local_events
    priority = priority or {}
    local_work, work_blocked = work.export_with_blocked(
        db,
        owner,
        limit=_LIMIT,
        known_ids=_known('work', baseline, pending),
        byte_budget=work.WORK_RECORD_MAX_BYTES,
        priority=priority.get('work', ()),
    )
    blocked.extend(['work', identifier] for identifier in work_blocked)
    options = {}
    if local_work:
        options['work_links'] = {record['id'] for record in local_work}
    local_chats, chats_blocked = chats.export_with_blocked(
        db,
        owner,
        limit=_LIMIT,
        known_ids=_known('chat', baseline, pending),
        byte_budget=_CHAT_FRAME_BUDGET,
        priority=priority.get('chat', ()),
        too_large=too_large,
        **options,
    )
    records.extend(local_chats)
    blocked.extend(['chat', identifier] for identifier in chats_blocked)
    for family, adapter, budget in (
        ('project', projects, _PROJECT_FRAME_BUDGET),
        ('document', documents, _DOCUMENT_FRAME_BUDGET),
    ):
        options = {}
        if family == 'document':
            options['upload_store'] = upload_store
        if family == 'project':
            options['packages_waiting'] = packages_waiting
            options['tables_waiting'] = tables_waiting
        local_records, excluded_ids = adapter.export_with_blocked(
            db,
            owner,
            limit=_LIMIT,
            known_ids=_known(family, baseline, pending),
            byte_budget=budget,
            priority=priority.get(family, ()),
            **options,
        )
        records.extend(local_records)
        blocked.extend([family, identifier] for identifier in excluded_ids)
    blocked_chats = chat_proposal_conflicts(db, owner, local_chats, memory_entries)
    if blocked_chats:
        records = [record for record in records if record['kind'] != 'chat' or record['id'] not in blocked_chats]
        blocked.extend(['chat', identifier] for identifier in blocked_chats)
    local_memories, memories_blocked = memories.export_with_blocked(
        memory_entries,
        owner,
        limit=_LIMIT,
        known_ids=_known('memory', baseline, pending),
        byte_budget=_MEMORY_FRAME_BUDGET,
        priority=priority.get('memory', ()),
    )
    source_conflicts = memory_source_conflicts(db, owner, local_memories)
    blocked_sources = memories.linked_identities(local_memories, source_conflicts) if source_conflicts else set()
    records.extend(record for record in local_memories if record['id'] not in blocked_sources)
    blocked.extend(['memory', identifier] for identifier in set(memories_blocked) | blocked_sources)
    known = _known('preference', baseline, pending)
    order = priority.get('preference', ())
    # A legacy flat store cannot accept an owner slot without changing what
    # existing callers see. Block even newly advertised remote settings.
    local_prefs, prefs_blocked = (
        ([], list(known.union(order)))
        if owner_prefs is None
        else (preferences.export_with_blocked(owner_prefs, limit=_LIMIT, known_ids=known))
    )
    positions = {identifier: index for index, identifier in enumerate(order)}
    local_prefs.sort(key=lambda record: positions.get(record['id'], len(positions)))
    remaining = _PREFERENCE_FRAME_BUDGET
    for record in local_prefs:
        size = len(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')) + 1
        if size <= remaining:
            records.append(record)
            remaining -= size
        else:
            prefs_blocked.append(record['id'])
    blocked.extend(['preference', identifier] for identifier in prefs_blocked)
    for family in ('gallery', 'gallery_album'):
        local_gallery, gallery_blocked = gallery.export_with_blocked(
            db,
            owner,
            family=family,
            gallery_store=gallery_store,
            limit=_LIMIT,
            known_ids=_known(family, baseline, pending),
            byte_budget=_GALLERY_FRAME_BUDGET,
            priority=priority.get(family, ()),
        )
        records.extend(local_gallery)
        blocked.extend([family, identifier] for identifier in gallery_blocked)
    local_skills, skills_blocked = modules['skill'].export_with_blocked(
        skills_manager,
        owner,
        limit=_LIMIT,
        known_ids=_known('skill', baseline, pending),
        byte_budget=_SKILL_FRAME_BUDGET,
        priority=priority.get('skill', ()),
    )
    records.extend(local_skills)
    blocked.extend(['skill', identifier] for identifier in skills_blocked)
    local_contacts, contacts_blocked = contacts.export_with_blocked(
        db,
        owner,
        limit=_LIMIT,
        known_ids=_known('contact', baseline, pending),
        byte_budget=_CONTACT_FRAME_BUDGET,
        priority=priority.get('contact', ()),
    )
    records.extend(local_contacts)
    blocked.extend(['contact', identifier] for identifier in contacts_blocked)
    family = 'calendar_catalog'
    local_catalog, catalog_blocked = calendar_catalog.export_with_blocked(
        db,
        owner,
        limit=_LIMIT,
        known_ids=_known(family, baseline, pending),
        byte_budget=_CALENDAR_FRAME_BUDGET,
        priority=priority.get(family, ()),
    )
    selected = {record['id'] for record in local_catalog}
    incomplete = {event['id'] for event in local_events if event['values']['calendar']['id'] not in selected}
    records = [record for record in records if record['kind'] != 'calendar' or record['id'] not in incomplete]
    records.extend(local_catalog)
    blocked.extend([family, identifier] for identifier in catalog_blocked)
    blocked.extend(['calendar', identifier] for identifier in incomplete)
    records.extend(local_work)
    selected = {identity(record) for record in records}
    extra = _owned_gallery_edges(db, owner)
    related = related_record_groups(records, additional_edges=extra)
    incomplete = set().union(*(group & selected for group in related if group - selected))
    records = [record for record in records if identity(record) not in incomplete]
    blocked.extend(list(key) for key in incomplete)
    packet = normalize_packet(
        {
            'version': SYNC_VERSION,
            'records': records,
            'blocked': blocked,
            'excluded': len(blocked),
            'baseline': [[*key, digest] for key, digest in baseline.items()],
            'pending': None if pending is None else [[*key, digest] for key, digest in pending.items()],
            # Filled by the sync from its store of agreed chat settings (device_sync_operation).
            CHAT_BASES: [],
        },
    )
    return packet


def _ready():
    return {'version': SYNC_VERSION, 'intent': 'sync'}


def assert_history_supported(peer):
    """Refuse a downgrade before it can discard or mis-hash newer history."""
    if peer is None:
        return
    for field in ('baseline', 'pending'):
        history = peer.get(field)
        if history is None:
            continue
        if any(not isinstance(key, tuple) or len(key) != 2 or key[0] not in _HISTORY_FAMILIES for key in history):
            raise ValueError('Peer history requires a newer sync protocol')


def _confirm_mode(value):
    if not isinstance(value, dict) or type(value.get('version')) is not int or value != _ready():
        raise ValueError('Both devices must choose sync')


def confirm_sync_mode(conn, *, peer_fingerprint, initiator, check_access):
    transfer = {'peer_fingerprint': peer_fingerprint, 'initiator': initiator, 'check_access': check_access}
    # A device choosing the old metadata-only comparison never receives text,
    # even if the other user accidentally starts a full transfer.
    ready = _ready()
    exchange_message(conn, message=ready, parse=_confirm_mode, **transfer)


def exchange_records(conn, *, peer_fingerprint, local, initiator, check_access):
    normalize_packet(local)
    return exchange_message(
        conn,
        message=local,
        parse=normalize_packet,
        peer_fingerprint=peer_fingerprint,
        initiator=initiator,
        check_access=check_access,
        max_frame=_MAX_SYNC_FRAME,
    )


def same_settled_inventory(conn, *, peer_fingerprint, local, initiator, check_access):
    """The hash of the inventory both devices hold and agreed on, or '' when there is something to sync."""
    current = {identity(record): digest(record) for record in local['records']}
    baseline = history_of(local, 'baseline')
    blocked = {tuple(key) for key in local['blocked']}
    settled = local['pending'] is None and all(
        current.get(key) == baseline.get(key) for key in (current.keys() | baseline.keys()) - blocked
    )
    canonical = [[*key, value] for key, value in sorted(current.items())]
    inventory = [canonical, local['baseline'], local['blocked']]
    # CA2b: what was deleted in a chat is no part of its hash. Devices that hold the same chats but
    # know of different deletions exchange their records once, so both know all of them.
    inventory.append(
        [
            [record['id'], record['values'][chats.DELETED]]
            for record in local['records']
            if record['kind'] == 'chat' and chats.DELETED in record['values']
        ]
    )
    # Literatur 3: a project's literature collection is no part of its hash either. Devices whose
    # collections differ exchange their records, and each joins the other's into its own. Abstracts
    # do not count here: a device may hold some it has no room to send (device_project_records).
    inventory.append(
        [
            [record['id'], projects.literature_mark(record['values'][projects.LITERATURE])]
            for record in local['records']
            if record['kind'] == 'project' and projects.LITERATURE in record['values']
        ]
    )
    # O1: the same for how each project is arranged (folders, pinned chats); devices that arranged a project
    # differently exchange their records and each joins the other's arrangement into its own.
    inventory.append(
        [
            [record['id'], project_workspace.mark(record['values'][projects.WORKSPACE])]
            for record in local['records']
            if record['kind'] == 'project' and projects.WORKSPACE in record['values']
        ]
    )
    # O1 Paket 2: the same for each project's sheet, joined line by line.
    inventory.append(
        [
            [record['id'], project_sheet.mark(record['values'][projects.SHEET])]
            for record in local['records']
            if record['kind'] == 'project' and projects.SHEET in record['values']
        ]
    )
    # And the page „Über dich“, joined entry by entry; its hash never differs (device_sync_merge.digest).
    from myai import about_me

    inventory.append(
        [
            about_me.mark(record['values']['value'])
            for record in local['records']
            if record['kind'] == 'preference' and record['id'] == preferences.ABOUT
        ]
    )
    # Page „Wissen und Verhalten“: the prompts the person changed, joined entry by entry.
    from myai import prompts

    inventory.append(
        [
            prompts.mark(record['values']['value'])
            for record in local['records']
            if record['kind'] == 'preference' and record['id'] == preferences.PROMPTS
        ]
    )
    # Umbaupaket 12: the values add-ons keep in each project, joined key by key; deletion marks go along.
    inventory.append(
        [
            [record['id'], data_sync.mark(record['values'][projects.PACKAGES])]
            for record in local['records']
            if record['kind'] == 'project' and projects.PACKAGES in record['values']
        ]
    )
    # 14a (A2): how each project's tables are read, joined table by table.
    from myai.tables import sync as table_sync

    inventory.append(
        [
            [record['id'], table_sync.mark(record['values'][projects.TABLES])]
            for record in local['records']
            if record['kind'] == 'project' and projects.TABLES in record['values']
        ]
    )
    stamp = {
        'version': SYNC_VERSION,
        'settled': settled,
        'hash': hashlib.sha256(
            json.dumps(inventory, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        ).hexdigest(),
    }

    def parse(value):
        if (
            not isinstance(value, dict)
            or set(value) != set(stamp)
            or type(value['version']) is not int
            or value['version'] != SYNC_VERSION
            or type(value['settled']) is not bool
            or not isinstance(value['hash'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', value['hash'])
        ):
            raise ValueError('Invalid sync inventory proof')
        return value

    remote = exchange_message(
        conn,
        message=stamp,
        parse=parse,
        peer_fingerprint=peer_fingerprint,
        initiator=initiator,
        check_access=check_access,
    )
    return stamp['hash'] if settled and remote == stamp else ''


def history_of(packet, key):
    value = packet[key]
    return None if value is None else {(family, identifier): digest for family, identifier, digest in value}


def _unlinking_from(before, after):
    if before and after and before['kind'] == 'document':
        source = before['values'].get('session_id')
        if source != after['values'].get('session_id'):
            return source


def _write_groups(changes):
    project_writes, regular_writes, project_removals = [], [], []
    chat_writes = []
    gallery_writes = []
    chat_removals = {before['id']: [] for before, after in changes if (after is None) and (before['kind'] == 'chat')}
    for before, after in changes:
        change = (before, after)
        kind, identifier = identity(after or before)
        if kind == 'project':
            (project_writes if after is not None else project_removals).append((change,))
        elif kind == 'chat':
            if after is None:
                continue
            chat_writes.append((change,))
        elif kind in ('gallery', 'gallery_album'):
            gallery_writes.append(change)
        elif (parent := _unlinking_from(before, after)) in chat_removals:
            chat_removals[parent].append(change)
        else:
            regular_writes.append((change,))
    removals = [
        tuple([*chat_removals[before['id']], (before, after)])
        for before, after in changes
        if after is None and before['kind'] == 'chat' and before['id'] in chat_removals
    ]
    return project_writes + chat_writes + regular_writes + removals + project_removals + _gallery_groups(gallery_writes)


def _gallery_groups(changes):
    """Stage linked album, membership and cover changes in one savepoint."""
    by_key = {identity(after or before): (before, after) for before, after in changes}
    links = {key: set() for key in by_key}
    for key, change in by_key.items():
        family, field = ('gallery_album', 'album_id') if key[0] == 'gallery' else ('gallery', 'cover_id')
        for record in change:
            other = (family, record['values'].get(field)) if record is not None else None
            if other in links:
                links[key].add(other)
                links[other].add(key)
    groups = []
    unvisited = set(by_key)
    for key in by_key:
        if key not in unvisited:
            continue
        remaining = [key]
        component = []
        while remaining:
            item = remaining.pop()
            if item not in unvisited:
                continue
            unvisited.remove(item)
            component.append(by_key[item])
            remaining.extend(links[item] & unvisited)
        groups.append(tuple(sorted(component, key=_gallery_write_order)))
    return groups


def _gallery_write_order(change):
    before, after = change
    kind, identifier = identity(after or before)
    order = 1 if kind == 'gallery' else 0 if after is not None else 2
    return order, identifier


def _linked_write_groups(groups, related):
    index = {identity(after or before): number for number, group in enumerate(groups) for before, after in group}
    edges = []
    for keys in related:
        positions = {index[key] for key in keys if key in index}
        if len(positions) > 1:
            anchor = positions.pop()
            edges.extend((anchor, number) for number in positions)
    components = {min(group): sorted(group) for group in _components(edges)}
    merged = {number for grouping in components.values() for number in grouping[1:]}
    for number, group in enumerate(groups):
        if number in components:
            combined = (change for index in components[number] for change in groups[index])
            yield tuple(sorted(combined, key=_linked_write_order))
        elif number not in merged:
            yield group


def _linked_write_order(change):
    before, after = change
    kind, identifier = identity(after or before)
    if kind == 'calendar_catalog':
        return (9 if after is None else 0), identifier
    orders = (
        {'work': 0, 'chat': 6, 'gallery_album': 7}
        if after is None
        else {'chat': 1, 'gallery_album': 2, 'gallery': 4, 'work': 8}
    )
    return orders.get(kind, 3), identifier


def stage_changes(
    db,
    owner,
    changes,
    *,
    retain_links=(),
    link_targets=None,
    upload_store=None,
    gallery_store=None,
    work_groups=(),
    reviewed_documents=(),
):
    totals = {'added': 0, 'updated': 0, 'removed': 0}
    rejected = set()
    modules = _MODULES
    accepted_work = {identifier for group in work_groups for kind, identifier in group if kind == 'work'}

    def apply(before, after):
        if _unlinking_from(before, after) in retain_links:
            return False
        kind = (after or before)['kind']
        if (kind == 'document') and (after is not None):
            target = after['values'].get('session_id')
            previous = before['values'].get('session_id') if before else None
            if (
                target is not None
                and target != previous
                and (('chat', target) in rejected or (link_targets is not None and target not in link_targets))
            ):
                return False
        options = {}
        if kind == 'chat' and accepted_work:
            options['work_links'] = accepted_work
        if kind == 'document':
            options['upload_store'] = upload_store
        if kind in ('note', 'task'):
            options['upload_store'] = upload_store
        if kind == 'calendar':
            options['require_catalog'] = True
        if kind in ('gallery', 'gallery_album'):
            options['gallery_store'] = gallery_store
            if kind == 'gallery_album':
                options['defer_cover'] = True
        if (kind == 'document') and ((after or before)['id'] in reviewed_documents):
            applied = documents.apply_reviewed_change(db, owner, before, after, **options)
        else:
            applied = modules[kind].apply_change(db, owner, before, after, **options)
        if isinstance(applied, dict):
            applied = applied['status'] in {'added', 'updated', 'deleted'}
        if applied:
            db.flush()
        return applied

    write_groups = _write_groups(list(changes))
    write_groups = _linked_write_groups(write_groups, work_groups)
    for group in write_groups:
        gallery_group = any((after or before)['kind'] in ('gallery', 'gallery_album') for before, after in group)
        chat_gallery_check = any(
            after is not None and after['kind'] == 'chat' and chats.gallery_receipts(after) for _, after in group
        )
        if len(group) == 1 and not gallery_group and not chat_gallery_check:
            before, after = group[0]
            applied = apply(before, after)
        else:
            # Related records roll back together if a local dependency vetoes the change.
            connection = db.connection()
            if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
                connection.exec_driver_sql('BEGIN IMMEDIATE')
            with db.begin_nested() as savepoint:
                applied = all(apply(before, after) for before, after in group)
                if applied and gallery_group:
                    applied = gallery.covers_valid(
                        db, owner, (after for _, after in group if after), gallery_store=gallery_store
                    )
                if applied and chat_gallery_check:
                    applied = all(
                        chats.gallery_links_valid(db, owner, after)
                        for _, after in group
                        if after is not None and after['kind'] == 'chat'
                    )
                if not applied:
                    savepoint.rollback()
        if not applied:
            rejected.update(identity(after or before) for before, after in group)
            continue
        for before, after in group:
            key = 'added' if before is None else 'removed' if after is None else 'updated'
            totals[key] += 1
            if after and after['kind'] == 'document' and after['id'] in reviewed_documents:
                totals['added'] += 1
    return totals, rejected
