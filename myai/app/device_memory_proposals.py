"""Validate stored proposal receipts against their containing conversation."""

from copy import deepcopy
import hashlib
import re

_ID = re.compile(r'[A-Za-z0-9_.-]{1,256}\Z')
_HASH = re.compile(r'[0-9a-f]{64}\Z')
_BASE = {'id', 'text', 'category', 'character', 'source_message_id', 'status'}
_REVIEW = {'origin', 'kind', 'source_hash'}
_TYPES = {
    'preference': 'preference',
    'setting': 'preference',
    'wish': 'fact',
    'goal': 'fact',
    'friend': 'contact',
    'family': 'contact',
    'work_contact': 'contact',
    'fact': 'fact',
}
_CATEGORIES = {'fact', 'event', 'contact', 'preference'}
_MAX_TEXT_BYTES = 256 * 1024


def _identity(value):
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in {'.', '..'}:
        raise ValueError('invalid proposal identity')


def normalize_proposals(messages):
    """Return a copy of normalized messages after validating all proposal receipts.

    The caller must first validate message identities, roles, content and metadata,
    and must supply the entire conversation, not a page or a partial selection.
    """
    if not isinstance(messages, list):
        raise ValueError('invalid conversation')
    clean = deepcopy(messages)
    by_id = {}
    for message in clean:
        if not isinstance(message, dict) or not isinstance(message.get('metadata'), dict):
            raise ValueError('invalid message')
        ident = message.get('id')
        _identity(ident)
        if (
            ident in by_id
            or message.get('role') not in ('user', 'assistant')
            or not isinstance(message.get('content'), str)
        ):
            raise ValueError('invalid conversation message')
        by_id[ident] = message
    seen = set()
    for message in clean:
        metadata = message['metadata']
        if 'memory_proposals' not in metadata:
            continue
        proposals = metadata['memory_proposals']
        if not isinstance(proposals, list) or len(proposals) > 3:
            raise ValueError('invalid proposal list')
        for proposal in proposals:
            if not isinstance(proposal, dict):
                raise ValueError('invalid proposal')
            review = proposal.get('origin') == 'background_review'
            expected = _BASE | _REVIEW if review else _BASE
            if 'replaces_id' in proposal and proposal.get('status') == 'accepted':
                _identity(proposal['replaces_id'])
                if proposal['replaces_id'] == proposal.get('id'):
                    raise ValueError('self-replacing proposal')
                expected = expected | {'replaces_id'}
            if set(proposal) != expected:
                raise ValueError('unsupported proposal fields')
            _identity(proposal['id'])
            _identity(proposal['source_message_id'])
            if proposal['id'] in seen:
                raise ValueError('duplicate proposal identity')
            seen.add(proposal['id'])
            text = proposal['text']
            if (
                not isinstance(text, str)
                or text != text.strip()
                or len(text) < 5
                or len(text.encode('utf-8')) > _MAX_TEXT_BYTES
            ):
                raise ValueError('invalid proposal text')
            if (
                not isinstance(proposal['category'], str)
                or proposal['category'] not in _CATEGORIES
                or not isinstance(proposal['status'], str)
                or proposal['status'] not in {'pending', 'accepted', 'rejected'}
            ):
                raise ValueError('invalid proposal state or category')
            character = proposal['character']
            if not isinstance(character, str) or len(character.encode('utf-8')) > 4096:
                raise ValueError('invalid proposal character')
            source = by_id.get(proposal['source_message_id'])
            if source is None or source['role'] != 'user' or text not in source['content']:
                raise ValueError('invalid proposal source')
            if review:
                if (
                    message['role'] != 'user'
                    or source is not message
                    or not isinstance(proposal['kind'], str)
                    or proposal['kind'] not in _TYPES
                    or _TYPES[proposal['kind']] != proposal['category']
                    or not isinstance(proposal['source_hash'], str)
                    or not _HASH.fullmatch(proposal['source_hash'])
                    or hashlib.sha256(source['content'].encode('utf-8')).hexdigest() != proposal['source_hash']
                    or len(text) > 300
                    or len(source['content']) > 1000
                ):
                    raise ValueError('invalid review proposal evidence')
                sentences = [
                    part.strip()
                    for part in re.split(r'(?<=[.!?])\s+|\n+', source['content'])
                    if not part.rstrip().endswith('?')
                ]
                if text not in sentences and text not in [part.rstrip('.!') for part in sentences]:
                    raise ValueError('invalid review proposal quote')
            elif message['role'] != 'assistant':
                raise ValueError('invalid inline proposal location')
    return clean
