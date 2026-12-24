from copy import deepcopy

import pytest

from myai.app import device_memory_records as memory
from myai.engine.memory import MemoryManager


def entry(ident='m1', **updates):
    return {
        'id': ident,
        'owner': 'alice',
        'text': 'Tee am Morgen',
        'timestamp': 123,
        'source': 'user',
        'category': 'fact',
        'uses': 7,
        **updates,
    }


def test_roundtrip_and_device_local_uses():
    old = [entry(), entry('other', owner='bob')]
    records, blocked = memory.export_with_blocked(old, 'alice', limit=10)
    assert not blocked and 'uses' not in records[0]['values']
    remote = deepcopy(records[0])
    remote['values']['text'] = 'Kaffee am Morgen'
    new, conflicts = memory.apply_change(old, 'alice', records[0], remote)
    assert not conflicts and new[0]['text'] == 'Kaffee am Morgen' and new[0]['uses'] == 7
    assert new[1] == old[1] and old[0]['text'] == 'Tee am Morgen'
    assert memory.export_with_blocked([entry(uses=99)], 'alice', limit=10)[0] == records


def test_confirmed_proposal_provenance_roundtrip_and_insert():
    item = entry(
        'p1',
        source='confirmed_proposal',
        proposal_id='p1',
        session_id='s1',
        source_message_id='msg1',
        kind='preference',
        character='',
    )
    record = memory.export_with_blocked([item], 'alice', limit=10)[0][0]
    result, conflicts = memory.apply_change([], 'alice', None, record)
    assert not conflicts and result == [{**item, 'uses': 0}]
    assert memory.export_with_blocked(result, 'alice', limit=10)[0] == [record]


def test_incomplete_chains_and_unknown_data_are_blocked():
    rows = [
        entry('a', superseded_by='b', superseded_at=124),
        entry('b', replaces_id='missing'),
        entry('c', future_data='x'),
    ]
    records, blocked = memory.export_with_blocked(rows, 'alice', limit=10)
    assert records == [] and blocked == ['a', 'b', 'c']
    old_record = memory.export_with_blocked([entry('a')], 'alice', limit=10)[0][0]
    result, conflicts = memory.apply_change(rows, 'alice', old_record, None)
    assert conflicts == ['a'] and result == rows


def test_collision_and_atomic_conflict():
    existing = entry('one')
    rec = memory.export_with_blocked([existing], 'alice', limit=10)[0][0]
    collision = deepcopy(rec)
    collision['id'] = 'two'
    rows = [existing, entry('two', owner='bob')]
    result, conflicts = memory.apply_batch(rows, 'alice', [(rec, None), (None, collision)])
    assert conflicts == ['two'] and result == [rows[1]]
    assert memory.export_with_blocked(rows, 'alice', limit=10, known_ids=['two'])[1] == ['two']


def test_duplicate_ids_and_foreign_chain_block():
    rows = [entry('a'), entry('a', owner='bob'), entry('x', owner='bob', replaces_id='b'), entry('b')]
    assert memory.export_with_blocked(rows, 'alice', limit=10)[1] == ['a', 'b']


def test_invalid_and_pending_fields_rejected():
    rec = memory.export_with_blocked([entry()], 'alice', limit=10)[0][0]
    for mutate in (
        lambda x: x['values'].update(status='pending'),
        lambda x: x['values'].update(source='suggestion'),
        lambda x: x['values'].update(pinned='yes'),
        lambda x: x['values'].update(source='confirmed_proposal'),
        lambda x: x.update(id='../bad'),
    ):
        bad = deepcopy(rec)
        mutate(bad)
        with pytest.raises(ValueError):
            memory.normalize(bad)
    with pytest.raises(ValueError):
        memory.export_with_blocked([entry()], '', limit=10)


def test_complete_chain_sync_and_atomic_budget():
    old = entry('a')
    initial = memory.export_with_blocked([old], 'alice', limit=10)[0][0]
    a = entry('a', superseded_by='b', superseded_at=124)
    b = entry(
        'b',
        source='confirmed_proposal',
        proposal_id='b',
        session_id='s1',
        character='',
        replaces_id='a',
        superseded_by='c',
        superseded_at=125,
    )
    c = entry('c', source='confirmed_proposal', proposal_id='c', session_id='s1', character='', replaces_id='b')
    records, blocked = memory.export_with_blocked([a, b, c], 'alice', limit=10)
    assert not blocked and [r['id'] for r in records] == ['a', 'b', 'c']
    changes = [(initial, records[0]), (None, records[1]), (None, records[2])]
    result, conflicts = memory.apply_batch([old], 'alice', changes)
    assert not conflicts and memory.export_with_blocked(result, 'alice', limit=10)[0] == records
    assert result[0]['uses'] == 7 and result[1]['uses'] == 0
    partial, conflicts = memory.apply_batch([old], 'alice', changes[:2])
    assert conflicts == ['a', 'b'] and partial == [old]
    assert memory.export_with_blocked([a, b, c, entry('z')], 'alice', limit=10, byte_budget=300, priority=['a'])[1] == [
        'a',
        'b',
        'c',
    ]
    assert memory.source_keys(records[1]) == {'session_id': 's1', 'proposal_id': 'b'}


def test_bad_chain_does_not_block_unrelated_change():
    old = entry('a', superseded_by='missing', superseded_at=42)
    good = entry('z')
    rec = memory.export_with_blocked([good], 'alice', limit=10)[0][0]
    proposed = deepcopy(rec)
    proposed['values']['text'] = 'Geändert'
    a = memory.normalize(
        {'kind': 'memory', 'id': 'a', 'values': {k: v for k, v in old.items() if k not in ('id', 'owner', 'uses')}}
    )
    result, conflicts = memory.apply_batch([old, good], 'alice', [(a, None), (rec, proposed)])
    assert conflicts == ['a'] and result[0] == old and result[1]['text'] == 'Geändert'


@pytest.mark.parametrize('deleted', ['b', 'c'])
def test_real_deletion_roundtrips_chain_to_paired_device(deleted):
    original = [
        entry('a', superseded_by='b', superseded_at=124),
        entry('b', replaces_id='a', superseded_by='c', superseded_at=125),
        entry('c', replaces_id='b'),
    ]
    before, blocked = memory.export_with_blocked(original, 'alice', limit=10)
    assert not blocked
    target = next(row for row in original if row['id'] == deleted)
    local = MemoryManager.without_entry(original, target)
    after, blocked = memory.export_with_blocked(local, 'alice', limit=10, known_ids=[r['id'] for r in before])
    assert not blocked and deleted not in [r['id'] for r in after]
    old = {r['id']: r for r in before}
    new = {r['id']: r for r in after}
    changes = [(old[i], new.get(i)) for i in old if old[i] != new.get(i)]
    remote, conflicts = memory.apply_batch(deepcopy(original), 'alice', changes)
    assert not conflicts
    assert memory.export_with_blocked(remote, 'alice', limit=10)[0] == after
    predecessor = next(row for row in remote if row['id'] == ('a' if deleted == 'b' else 'b'))
    assert predecessor['superseded_by'] == deleted and predecessor['superseded_entry_deleted'] is True
    if deleted == 'b':
        assert next(row for row in remote if row['id'] == 'c')['replacement_origin_deleted'] is True
    assert original == [
        entry('a', superseded_by='b', superseded_at=124),
        entry('b', replaces_id='a', superseded_by='c', superseded_at=125),
        entry('c', replaces_id='b'),
    ]


def test_marked_gap_rejects_foreign_occupant_forks_and_cycles():
    a = entry('a', superseded_by='gone', superseded_at=124, superseded_entry_deleted=True)
    c = entry('c', replaces_id='gone', replacement_origin_deleted=True)
    assert memory.export_with_blocked([a, c], 'alice', limit=10)[1] == []
    for rows in (
        [a, c, entry('gone', owner='bob')],
        [a, c, entry('d', replaces_id='gone', replacement_origin_deleted=True)],
        [
            entry('a', replaces_id='b', superseded_by='b', superseded_at=124),
            entry('b', replaces_id='a', superseded_by='a', superseded_at=125),
        ],
    ):
        records, blocked = memory.export_with_blocked(rows, 'alice', limit=10)
        assert not records and blocked
    for marker in (False, 'yes'):
        malformed = {**a, 'superseded_entry_deleted': marker}
        assert memory.export_with_blocked([malformed], 'alice', limit=10)[1] == ['a']
