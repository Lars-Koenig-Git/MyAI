"""Zwei geänderte Fassungen eines Chats fügen sich zusammen (N1 a, protocol 36).

Two devices that change the same chat before they meet (one pages ‹ 1/2 ›, the other writes a new answer, both
page at once, one renames the chat while the other writes) used to keep their own copy for good: a conflict without
a hint, and the chat never synced again. From protocol 36 on both devices join the two copies the same way and store
the result; the next sync agrees.

The join goes part by part: each setting of the chat (name, project, trash, mark …), the conversation it shows with
its stored versions, and each message both copies hold. The settings of the last state both devices agreed on are
stored with its hash (device_sync_store.DeviceChatBase): against them, what only one device changed counts, however
large the chat. For the conversation and the messages the join finds that state among the mixes of both copies (only
its hash is known), within a bound of work. Where nothing is known the trash counts when one device put the chat
there, and otherwise the copy that was active last (ties: the larger hash).

The conversation keeps every message of both copies. The leading one shows what it shows; what only the other copy
holds becomes stored versions at the place it had there: after the same message, in the next free place. A message
deleted on either device stays deleted. Same copies, same result, whichever device computes it.
"""

import copy
import hashlib
import json
import uuid

from myai.app.device_chat_records import DELETED, TRASHED, VERSIONS, normalize
from myai.app.device_sync_merge import digest

_SPACE = uuid.UUID('7a0f3c52-6d0e-4a55-9a51-2f2b8a1c9e41')
_CONVERSATION = frozenset({'messages', VERSIONS, DELETED})
# What changes with every message written: one part with the conversation's shape, so that the search stays small.
_ACTIVITY = frozenset({'last_message_at', 'total_input_tokens', 'total_output_tokens'})
_STRUCTURE = ('structure', None)
_MISSING = object()
# Finding the agreed state tries every mix of the parts that differ: at most this many record bytes hashed per chat.
_SEARCH_BYTES = 32 * 1024 * 1024
_MAX_PARTS = 12


def _rank(record):
    values = record['values']
    return (values['last_message_at'] or values['created_at'], digest(record))


def _free(taken, parent):
    place = 1
    while (parent, place) in taken:
        place += 1
    return place


def _messages(record):
    values = record['values']
    found = {message['id']: message for message in values['messages']}
    for item in values.get(VERSIONS, ()):
        found.update((message['id'], message) for message in item['messages'])
    return found


def _structure(values):
    return (
        [message['id'] for message in values['messages']],
        [
            (item['id'], item['parent'], item['position'], [message['id'] for message in item['messages']])
            for item in values.get(VERSIONS, ())
        ],
    )


def settings(record):
    """The small settings of a chat: everything but its conversation (device_sync_store.DeviceChatBase)."""
    return {key: value for key, value in record['values'].items() if key not in _CONVERSATION}


def settings_mark(value):
    """The hash of stored settings: both devices tell each other which they hold (protocol 36, ``chat_bases``)."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _parts(lead, follow, known=False):
    """What differs between the two copies: settings (unless ``known`` from the stored agreed state), the
    conversation's shape, messages both hold."""
    a, b = lead['values'], follow['values']
    if known:
        parts = [_STRUCTURE] if _structure(a) != _structure(b) else []
    else:
        parts = [
            ('field', key)
            for key in sorted((a.keys() | b.keys()) - _CONVERSATION - _ACTIVITY)
            if a.get(key, _MISSING) != b.get(key, _MISSING)
        ]
        if _structure(a) != _structure(b) or any(a.get(key) != b.get(key) for key in _ACTIVITY):
            parts.append(_STRUCTURE)
    mine, theirs = _messages(lead), _messages(follow)
    parts += [('message', key) for key in sorted(mine.keys() & theirs.keys()) if mine[key] != theirs[key]]
    return parts


def _mix(lead, follow, taken, known=None):
    """The copy made of ``taken[part]`` for each part that differs and of the lead for the rest; with the settings
    ``known`` from the agreed state."""
    copies = {id(lead): _messages(lead), id(follow): _messages(follow)}
    shape = taken.get(_STRUCTURE, lead)['values']
    values = dict(known) if known is not None else {}
    for key in (lead['values'].keys() | follow['values'].keys()) - _CONVERSATION if known is None else ():
        source = shape if key in _ACTIVITY else taken.get(('field', key), lead)['values']
        if key in source:
            values[key] = source[key]

    def message(item):
        source = taken.get(('message', item['id']))
        return copies[id(source)].get(item['id'], item) if source is not None else item

    values['messages'] = [message(item) for item in shape['messages']]
    versions = [{**item, 'messages': [message(m) for m in item['messages']]} for item in shape.get(VERSIONS, ())]
    if versions:
        values[VERSIONS] = versions
    return {'id': lead['id'], 'kind': 'chat', 'values': values}


def _changed(lead, follow, parts, base, known=None):
    """Which copy changed each part since the agreed state ``base`` (a hash); None when no mix has that hash."""
    if not base or not parts or len(parts) > _MAX_PARTS:
        return None
    size = len(json.dumps(lead, ensure_ascii=False)) + len(json.dumps(follow, ensure_ascii=False))
    if size * 2 ** len(parts) > _SEARCH_BYTES:
        return None
    for mask in range(2 ** len(parts)):
        taken = {part: follow if mask >> index & 1 else lead for index, part in enumerate(parts)}
        if digest(_mix(lead, follow, taken, known)) == base:
            # The agreed state held the value of one copy: the other copy changed that part.
            return {part: lead if source is follow else follow for part, source in taken.items()}
    return None


def _three_way(lead, follow, known):
    """Each setting against the agreed one: what only one device changed counts, when both did the newer copy."""
    a, b, values = lead['values'], follow['values'], {}
    for key in (a.keys() | b.keys() | known.keys()) - _CONVERSATION:
        mine, theirs, agreed = a.get(key, _MISSING), b.get(key, _MISSING), known.get(key, _MISSING)
        value = theirs if mine == agreed else mine
        if value is not _MISSING:
            values[key] = copy.deepcopy(value)
    return values


def join(one, other, base=None, known=None):
    """The joined chat record, normalized; None when the two cannot be joined safely (they stay a conflict).

    ``base``: the hash of the last state both devices agreed on, when they agree on one; ``known``: the settings of
    that state (``settings``), when this device stored them."""
    lead, follow = sorted((one, other), key=_rank, reverse=True)
    parts = _parts(lead, follow, known is not None)
    changed = _changed(lead, follow, parts, base, known)

    def winner(part):
        return changed[part] if changed is not None else lead

    if known is not None:
        values = _three_way(lead, follow, known)
    else:
        # Without the agreed settings: what the search found, else the newer copy, and the trash when one device
        # put the chat there.
        values = {}
        for key in (lead['values'].keys() | follow['values'].keys()) - _CONVERSATION:
            part = _STRUCTURE if key in _ACTIVITY else ('field', key)
            source = winner(part) if part in parts else lead
            if changed is None and key == TRASHED and part in parts:
                source = lead if TRASHED in lead['values'] else follow
            if key in source['values']:
                values[key] = copy.deepcopy(source['values'][key])
    # The conversation: the copy that changed its shape leads it.
    first, second = (follow, lead) if _STRUCTURE in parts and winner(_STRUCTURE) is follow else (lead, follow)
    gone = set(one['values'].get(DELETED, ())) | set(other['values'].get(DELETED, ()))
    values['messages'] = [copy.deepcopy(m) for m in first['values']['messages'] if m['id'] not in gone]
    versions = []
    for item in first['values'].get(VERSIONS, ()):
        kept = [copy.deepcopy(message) for message in item['messages'] if message['id'] not in gone]
        if kept:
            versions.append({**item, 'messages': kept})
    held = {message['id'] for message in values['messages']}
    held.update(message['id'] for item in versions for message in item['messages'])
    names = {item['id'] for item in versions}
    places = {(item['parent'], item['position']) for item in versions}

    def keep(parent, messages, identity=None):
        if identity is None or identity in names:
            identity = str(uuid.uuid5(_SPACE, lead['id'] + '\0' + '\0'.join(message['id'] for message in messages)))
        place = _free(places, parent)
        names.add(identity)
        places.add((parent, place))
        held.update(message['id'] for message in messages)
        versions.append({'id': identity, 'parent': parent, 'position': place, 'messages': messages})

    # The other copy's shown conversation: each run of messages only it holds, after the message before it.
    run, parent, previous = [], None, None
    for message in second['values']['messages']:
        if message['id'] in held or message['id'] in gone:
            if run:
                keep(parent, run)
                run = []
        else:
            if not run:
                parent = previous
            run.append(copy.deepcopy(message))
        previous = message['id']
    if run:
        keep(parent, run)
    # Its stored versions: what is not held yet, at its own place (and under its own identity, if it is free).
    for item in sorted(second['values'].get(VERSIONS, ()), key=lambda item: item['id']):
        missing = [copy.deepcopy(m) for m in item['messages'] if m['id'] not in held and m['id'] not in gone]
        if missing:
            keep(item['parent'], missing, item['id'] if len(missing) == len(item['messages']) else None)
    if any(item['parent'] is not None and item['parent'] not in held for item in versions):
        return None  # a version after a deleted message: leave it to the person's devices as it is
    # A message both copies hold: the one that changed it counts (a decision on a proposal, a mark …).
    copies = {id(lead): _messages(lead), id(follow): _messages(follow)}

    def settled(message):
        part = ('message', message['id'])
        return copy.deepcopy(copies[id(winner(part))][message['id']]) if part in parts else message

    values['messages'] = [settled(message) for message in values['messages']]
    for item in versions:
        item['messages'] = [settled(message) for message in item['messages']]
    if versions:
        values[VERSIONS] = versions
    if gone:
        values[DELETED] = sorted(gone)
    try:
        return normalize({'id': lead['id'], 'kind': 'chat', 'values': values})
    except (ValueError, RecursionError):
        return None
