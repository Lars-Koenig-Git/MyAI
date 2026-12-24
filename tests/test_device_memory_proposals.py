import copy
import hashlib

import pytest

from myai.app.device_memory_proposals import normalize_proposals


def conversation(status='pending', review=False):
    text = 'Ich mag Kräutertee.'
    source = {'id': 'user-1', 'role': 'user', 'content': text, 'metadata': {}}
    answer = {'id': 'assistant-1', 'role': 'assistant', 'content': 'Darf ich das merken?', 'metadata': {}}
    proposal = {
        'id': 'proposal-1',
        'source_message_id': source['id'],
        'text': text,
        'category': 'preference',
        'character': '',
        'status': status,
    }
    if review:
        proposal.update(
            origin='background_review', kind='preference', source_hash=hashlib.sha256(text.encode()).hexdigest()
        )
        source['metadata']['memory_proposals'] = [proposal]
    else:
        answer['metadata']['memory_proposals'] = [proposal]
    return [source, answer]


@pytest.mark.parametrize('status', ['pending', 'accepted', 'rejected'])
@pytest.mark.parametrize('review', [False, True])
def test_supported_receipts_are_preserved_without_mutation(status, review):
    messages = conversation(status, review)
    original = copy.deepcopy(messages)
    result = normalize_proposals(messages)
    assert result == original and result is not messages
    result[0]['metadata']['other'] = 1
    assert messages == original


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(id='../../x'),
        lambda p: p.update(source_message_id='missing'),
        lambda p: p.update(text='unrelated text'),
        lambda p: p.update(status='approved'),
        lambda p: p.update(category='other'),
        lambda p: p.update(character='x' * 4097),
        lambda p: p.update(replaces_id='prior-memory'),
        lambda p: p.update(extra='data'),
        lambda p: p.update(origin='other'),
    ],
)
def test_inline_rejects_malformed_or_unresolved_receipts(change):
    messages = conversation()
    change(messages[1]['metadata']['memory_proposals'][0])
    with pytest.raises(ValueError):
        normalize_proposals(messages)


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(kind=[]),
        lambda p: p.update(kind='family'),
        lambda p: p.update(source_hash='0' * 64),
        lambda p: p.update(text='Kräutertee'),
        lambda p: p.update(source_message_id='assistant-1'),
    ],
)
def test_review_rejects_invalid_evidence(change):
    messages = conversation(review=True)
    change(messages[0]['metadata']['memory_proposals'][0])
    with pytest.raises(ValueError):
        normalize_proposals(messages)


def test_source_changes_wrong_location_and_duplicate_ids_are_blocked():
    messages = conversation(review=True)
    messages[0]['content'] += ' Noch etwas.'
    with pytest.raises(ValueError):
        normalize_proposals(messages)
    messages = conversation()
    messages[0]['metadata'] = messages[1]['metadata']
    messages[1]['metadata'] = {}
    with pytest.raises(ValueError):
        normalize_proposals(messages)
    messages = conversation()
    messages[1]['metadata']['memory_proposals'] *= 2
    with pytest.raises(ValueError):
        normalize_proposals(messages)


def test_bad_lists_and_empty_receipt():
    messages = conversation()
    messages[1]['metadata']['memory_proposals'] = []
    assert normalize_proposals(messages) == messages
    for value in (None, {}, [None], [{}] * 4):
        messages[1]['metadata']['memory_proposals'] = value
        with pytest.raises(ValueError):
            normalize_proposals(messages)
