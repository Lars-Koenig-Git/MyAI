from copy import deepcopy

import pytest
import test_assistant_credentials  # initializes the synthetic test environment
from myai.app import device_preference_records as prefs


def persona(name='Test'):
    return {
        'name': name,
        'system_prompt': '',
        'inject_prefix': '',
        'inject_suffix': '',
        'enabled': True,
        'temperature': 1.0,
        'max_tokens': 0,
    }


def record(identifier, value):
    return {'id': identifier, 'kind': 'preference', 'values': {'value': value}}


def test_export_is_explicit_allowlisted_and_sorted():
    source = {
        'persona_custom': {'name': 'Test'},
        'persona_templates': [dict(persona('B'), id='user-b')],
        'myai_memory_threshold': 0.4,
        'myai_context_auto_compact': False,
        'memory_enabled': True,
        'key': 'synthetic secret',
    }
    records, blocked = prefs.export_with_blocked(source, limit=10)
    assert not blocked
    assert [r['id'] for r in records] == [
        'myai_context_auto_compact',
        'myai_memory_threshold',
        'persona_custom',
        'user-b',
    ]
    assert records[2]['values']['value'] == persona()
    assert all(prefs.normalize(r) == r for r in records)
    assert prefs.export_with_blocked({}, limit=10) == ([], [])


@pytest.mark.parametrize(
    'identifier,value',
    [
        ('myai_memory_threshold', True),
        ('myai_memory_threshold', float('nan')),
        ('myai_memory_threshold', 10**1000),
        ('myai_context_compact_at', 1),
        ('myai_memory_context_chars', 1000.5),
        ('myai_context_auto_compact', 1),
        ('persona_custom', {'name': '\ud800'}),
        ('persona_custom', {'name': 'Test', 'extra': 1}),
    ],
)
def test_invalid_local_values_are_blocked(identifier, value):
    assert prefs.export_with_blocked({identifier: value}, limit=10) == ([], [identifier])


def test_malformed_and_duplicate_templates_never_become_deletions():
    template = dict(persona(), id='user-a')
    source = {'persona_templates': [template, deepcopy(template), {'id': 'user-b', 'name': '\ud800'}, 3]}
    assert prefs.export_with_blocked(source, limit=10, known_ids=['user-a', 'user-b', 'user-c']) == (
        [],
        ['user-a', 'user-b', 'user-c'],
    )
    assert prefs.export_with_blocked({'persona_templates': 'bad'}, limit=10, known_ids=['user-a']) == ([], ['user-a'])


def test_remote_canonical_validation_and_identity():
    p = persona()
    for bad in [
        record('persona_custom', {'name': 'partial'}),
        record('persona_custom', dict(p, id='user-a')),
        record('user-a', dict(p, id='user-b')),
        record('user-a', dict(p, id='user-a', extra=1)),
        record('user-a', dict(persona(' '), id='user-a')),
        record('memory_enabled', True),
        record('user-../bad', p),
    ]:
        with pytest.raises(ValueError):
            prefs.normalize(bad)


def test_apply_comparisons_deletion_and_preserve_malformed_siblings():
    a, b = dict(persona('A'), id='user-a'), dict(persona('B'), id='user-b')
    source = {
        'other': {'unknown': 1},
        'persona_templates': [a, {'id': 'user-b', 'enabled': 'bad'}, 42],
        'myai_context_auto_compact': False,
    }
    before = deepcopy(source)
    actual_a = record('user-a', a)
    updated_a = record('user-a', dict(persona('New'), id='user-a'))
    result, rejected = prefs.apply_batch(
        source,
        [
            (actual_a, updated_a),
            (record('user-b', b), None),
            (record('myai_context_auto_compact', False), None),
            (None, record('user-c', dict(persona('C'), id='user-c'))),
        ],
    )
    assert rejected == {'user-b', 'user-c'}
    assert result['persona_templates'] == [updated_a['values']['value'], before['persona_templates'][1], 42]
    assert 'myai_context_auto_compact' not in result and result['other'] == before['other']
    assert source == before
    result, rejected = prefs.apply_batch(result, [(updated_a, None)])
    assert not rejected and result['persona_templates'] == before['persona_templates'][1:]


def test_invalid_comparand_and_duplicate_changes_do_not_mutate():
    source = {'myai_memory_threshold': 0.5}
    with pytest.raises(ValueError):
        prefs.apply_batch(
            source, [(record('myai_memory_threshold', 0.5), None), (None, record('myai_memory_threshold', 0.3))]
        )
    result, rejected = prefs.apply_batch(source, [(record('myai_memory_threshold', 0.4), None)])
    assert rejected == {'myai_memory_threshold'} and result == source


def test_limits_are_explicit_and_bounded():
    with pytest.raises(ValueError):
        prefs.export_with_blocked({'persona_templates': [None] * 21}, limit=10)
    with pytest.raises(ValueError):
        prefs.export_with_blocked({}, limit=1, known_ids=['user-a', 'user-b'])
    with pytest.raises(ValueError):
        prefs.export_with_blocked({}, limit=True)


def test_personality_rights_travel_with_the_template_from_protocol_36_only():

    plain = dict(persona('Helfer'), id='user-helfer')
    limited = dict(persona('Prüfer'), id='user-pruefer', rights={'calendar': 'read', 'mail': False})
    source = {'persona_templates': [plain, limited]}
    records, blocked = prefs.export_with_blocked(source, limit=10)
    assert not blocked and [r['id'] for r in records] == ['user-helfer', 'user-pruefer']
    assert records[1]['values']['value']['rights'] == {'calendar': 'read', 'mail': False}
    assert prefs.normalize(records[1]) == records[1]
    for rights in ({'mail': True}, {}, {'calendar': 'read', 'mail': 0}, {'web': 'read'}):
        with pytest.raises(ValueError):
            prefs.normalize(record('user-pruefer', {**limited, 'rights': rights}))
    # A stale copy without rights never overwrites the restricted personality.
    earlier = record('user-pruefer', {key: value for key, value in limited.items() if key != 'rights'})
    loosened = record('user-pruefer', dict(earlier['values']['value'], system_prompt='Anders.'))
    result, rejected = prefs.apply_batch(source, [(earlier, loosened)])
    assert rejected == {'user-pruefer'} and result['persona_templates'][1] == limited
    result, rejected = prefs.apply_batch(source, [(None, loosened)])
    assert rejected == {'user-pruefer'} and result['persona_templates'] == [plain, limited]
    # Between two current devices the rights change like the rest of the template.
    stricter = record('user-pruefer', dict(limited, rights={'calendar': False, 'mail': False}))
    result, rejected = prefs.apply_batch(source, [(records[1], stricter)])
    assert not rejected and result['persona_templates'][1]['rights'] == {'calendar': False, 'mail': False}
    # Unreadable rights stay on this device.
    broken = {'persona_templates': [dict(limited, rights={'mail': 'ja'})]}
    assert prefs.export_with_blocked(broken, limit=10) == ([], ['user-pruefer'])


def test_earlier_chats_travel_from_protocol_39_only():
    source = {'myai_previous_chats': False, 'myai_context_auto_compact': True}
    wanted = record('myai_previous_chats', False)
    assert wanted in prefs.export_with_blocked(source, limit=10)[0]
    assert prefs.apply_batch({}, [(None, wanted)]) == ({'myai_previous_chats': False}, set())
    assert prefs.normalize(wanted) == wanted
    with pytest.raises(ValueError):
        prefs.normalize(record('myai_previous_chats', 'nein'))
