"""Literatur 3: the literature collection in the device sync (protocol 32) and towards older devices."""

import copy
from datetime import datetime
import itertools
import json
from random import Random

import pytest

from test_device_attachment_sync import _exchange, devices  # noqa: F401
from myai import literature_collection as collection
from myai.app import device_project_records as records
from myai.app import device_records
from myai.app import device_sync_operation as operation
from myai.app.device_sync_merge import digest
from myai.app.device_sync_store import read_peer
from myai.base.database import (
    Project,
    ProjectLiterature,
    ProjectLiteratureRemoved,
    ProjectLiteratureSearch,
)

OLD = datetime(2025, 1, 2, 3, 4, 5)
REVIEW = 'a' * 32


def _work(number, **changes):
    work = {
        'openalex_id': f'W{number}',
        'dois': [f'10.5555/synthetic.{number}'],
        'title': f'Fasting and memory {number}',
        'authors': ['Mara Beispiel', 'Jon Probe'],
        'more_authors': False,
        'year': 2020,
        'journal': 'Journal of Synthetic Studies',
        'volume': '1',
        'issue': '',
        'first_page': '',
        'last_page': '',
        'work_type': 'article',
        'cited_by': 3,
        'abstract': 'Fasting improved recall.',
        'level': 'abstract',
        'free_url': '',
        'license': '',
        'preprint': False,
        'retracted': False,
        'model_note': 3,
        'model_reason': 'Passt.',
        'model_study': 'rct',
        'source_kind': 'review',
        'source_id': REVIEW,
        'source_label': 'Hilft Fasten?',
        'added_at': '2026-12-01T10:00:00',
        'kept_after': None,
        'thumb': 0,
        'user_note': '',
        'changed_at': '2026-12-01T10:00:00',
    }
    work.update(changes)
    return work


def _search(position=0, **changes):
    search = {
        'review_id': REVIEW,
        'position': position,
        'question': 'Hilft Fasten?',
        'query': f'fasting AND memory {position}',
        'kind': 'core',
        'filter': 'type:article|review|preprint',
        'year_from': 2015,
        'year_to': None,
        'searched_on': '2026-12-01',
        'total': 40,
    }
    search.update(changes)
    return search


def _state(works=(), removed=(), searches=()):
    return collection.normalize_state({'works': list(works), 'removed': list(removed), 'searches': list(searches)})


# Joining two collections -------------------------------------------------------------------------------------


def test_joining_takes_what_is_missing_and_never_deletes_what_one_side_lacks():
    here = _state([_work(1), _work(2)], searches=[_search()])
    there = _state([_work(2), _work(3)])
    empty = _state()
    joined = collection.merge_states(here, there)
    assert [work['openalex_id'] for work in joined['works']] == ['W1', 'W2', 'W3']
    assert joined['searches'] == [_search()] and joined['removed'] == []
    assert collection.merge_states(here, empty) == here == collection.merge_states(empty, here)


def test_joining_is_the_same_on_both_devices_and_settles():
    states = [
        _state([_work(1, thumb=1, changed_at='2026-12-02T08:00:00'), _work(2)], [['W5', '2026-12-03T00:00:00']]),
        _state([_work(1, user_note='Notiz', changed_at='2026-12-02T09:00:00'), _work(5)], searches=[_search()]),
        _state(
            [_work(2, abstract='', level='title', model_note=None, model_reason='', model_study=''), _work(4)],
            [['W1', '2026-12-01T00:00:00'], ['W5', '2026-12-02T00:00:00']],
        ),
    ]
    for a, b in itertools.permutations(states, 2):
        joined = collection.merge_states(a, b)
        assert joined == collection.merge_states(b, a)
        assert collection.merge_states(joined, a) == joined == collection.merge_states(joined, b)
        assert collection.normalize_state(copy.deepcopy(joined)) == joined
    # Three devices end with the same collection in whatever order they meet.
    ends = set()
    for first, second, third in itertools.permutations(states, 3):
        ends.add(json.dumps(collection.merge_states(collection.merge_states(first, second), third), sort_keys=True))
    assert len(ends) == 1


def test_of_two_copies_the_fuller_description_and_the_later_thumb_stay():
    plain = _work(1, abstract='', level='title', authors=['Beispiel'], more_authors=True, thumb=-1)
    plain.update(changed_at='2026-12-05T10:00:00', user_note='spät', added_at='2026-12-04T00:00:00')
    plain.update(model_note=None, model_reason='', model_study='', source_kind='search', source_id='', source_label='x')
    full = _work(1, thumb=1, user_note='früh', changed_at='2026-12-03T10:00:00')
    (joined,) = collection.merge_states(_state([plain]), _state([full], searches=[_search()]))['works']
    assert joined['abstract'] == 'Fasting improved recall.' and joined['authors'] == ['Mara Beispiel', 'Jon Probe']
    assert (joined['model_note'], joined['source_kind'], joined['source_id']) == (3, 'review', REVIEW)
    assert (joined['thumb'], joined['user_note'], joined['changed_at']) == (-1, 'spät', '2026-12-05T10:00:00')
    assert joined['added_at'] == '2026-12-01T10:00:00'


def test_every_part_of_a_work_has_its_own_winner_and_a_missing_abstract_is_no_other_description():
    # One device sent the work without its abstract but knows more authors; the other has the abstract.
    short = _work(1, authors=['Mara Beispiel'], more_authors=True, title='Fasting and memory')
    long = _work(1, authors=['Mara Beispiel', 'Jon Probe', 'Li Wei'], abstract='', level='title', thumb=1)
    long.update(changed_at='2026-12-02T00:00:00', added_at='2026-11-30T00:00:00')
    for a, b in ((short, long), (long, short)):
        (joined,) = collection.merge_states(_state([a]), _state([b]))['works']
        assert joined['authors'] == long['authors'] and joined['title'] == long['title']
        assert (joined['abstract'], joined['level']) == ('Fasting improved recall.', 'abstract')
        assert (joined['thumb'], joined['changed_at'], joined['added_at']) == (1, long['changed_at'], long['added_at'])
        assert list(joined) == list(collection.WORK_FIELDS)
    # Thumb and note changed at the same second on two devices: one of them wins, the same one everywhere.
    up, down = _work(1, thumb=1), _work(1, thumb=-1, user_note='nein')
    ends = {collection.merge_states(_state([a]), _state([b]))['works'][0]['thumb'] for a, b in ((up, down), (down, up))}
    assert len(ends) == 1


def test_a_work_taken_in_again_replaces_the_removed_copy_whole_in_whatever_order_devices_meet():
    removal = '2026-12-05T12:00:00'
    old = _state([_work(1, thumb=1, user_note='alt', changed_at='2026-12-09T00:00:00')], searches=[_search()])
    gone = _state(removed=[['W1', removal]])
    plain = {'model_note': None, 'model_reason': '', 'model_study': ''}
    again = _state([_work(1, kept_after=removal, source_kind='search', source_id='', source_label='fasting', **plain)])
    ends = set()
    for first, second, third in itertools.permutations((old, gone, again), 3):
        join = collection.merge_states
        ends.add(json.dumps(join(join(first, second), third), sort_keys=True))
        ends.add(json.dumps(join(first, join(second, third)), sort_keys=True))
    # The copy the removal took away does not give its thumb, note or search strings to the new one.
    assert ends == {json.dumps(again, sort_keys=True)}


def _random_state(random):
    """Any collection over three works, also one no device would write (a work next to its own removal)."""
    times = [f'2026-12-0{day}T00:00:00' for day in range(1, 6)]
    reviews = {REVIEW: [_search(0), _search(1)], 'b' * 32: [_search(0, review_id='b' * 32, query='other')]}
    works, held = [], set()
    for number in random.sample((1, 2, 3), random.randint(0, 3)):
        source = random.choice([None, *reviews])
        abstract = random.choice(['', 'One abstract.', 'Another abstract.'])
        work = _work(
            number,
            title=random.choice(['Fasting', 'Fasting and memory']),
            authors=random.choice([['A One'], ['A One', 'B Two'], ['A One', 'C Three'], []]),
            cited_by=random.choice([3, 4]),
            abstract=abstract,
            level='abstract' if abstract else 'title',
            model_note=random.choice([None, 2, 3]),
            source_kind='review' if source else 'search',
            source_id=source or '',
            added_at=random.choice(times),
            kept_after=random.choice([None, None, *times]),
            thumb=random.choice([-1, 0, 1]),
            user_note=random.choice(['', 'eins', 'zwei']),
            changed_at=random.choice(times),
        )
        works.append(work)
        held.add(source)
    removed = [[f'W{number}', random.choice(times)] for number in random.sample((1, 2, 3, 4), random.randint(0, 3))]
    # As this program writes it: a work from a Literaturrecherche comes with all its search strings.
    held.update(random.sample(sorted(reviews), random.randint(0, 1)))
    searches = [search for review in sorted(held - {None}) for search in reviews[review]]
    return _state(works, removed, searches)


def test_joining_gives_the_same_collection_in_every_order_and_grouping():
    random = Random(20261206)
    join = collection.merge_states
    empty = _state()
    differing = 0
    for _ in range(1500):
        a, b, c = (_random_state(random) for _ in range(3))
        ab = join(a, b)
        assert ab == join(b, a)
        assert join(ab, c) == join(a, join(b, c)) == join(join(a, c), b)
        assert join(ab, ab) == ab == join(ab, a) == join(ab, b) == join(ab, empty)
        assert collection.normalize_state(copy.deepcopy(ab)) == ab
        # Joined, no work stands next to its own removal.
        assert not {work['openalex_id'] for work in ab['works']} & {entry[0] for entry in ab['removed']}
        differing += ab != join(a, empty)
    assert differing > 1000


def test_a_removal_takes_the_work_away_unless_it_was_taken_in_again_knowing_that_removal():
    gone = [['W1', '2026-12-05T12:00:00']]
    # Whatever the clocks say about when the work was taken in or changed: removed is removed.
    late = _work(1, added_at='2030-01-01T00:00:00', changed_at='2030-01-01T00:00:00', thumb=1)
    joined = collection.merge_states(_state([late, _work(2)], searches=[_search()]), _state(removed=gone))
    assert [work['openalex_id'] for work in joined['works']] == ['W2'] and joined['removed'] == gone
    # Taken in again after that removal: the work stays everywhere and the removal is no longer needed.
    again = _work(1, kept_after='2026-12-05T12:00:00', added_at='2020-01-01T00:00:00')
    joined = collection.merge_states(_state([again]), _state(removed=gone))
    assert [work['openalex_id'] for work in joined['works']] == ['W1'] and joined['removed'] == []
    # A device that still has the old copy does not bring the removal back, and the old copy does not hurt.
    stale = collection.merge_states(joined, _state([_work(1)]))
    assert stale['works'][0]['kept_after'] == '2026-12-05T12:00:00' and stale['removed'] == []
    # A later removal (stamped after the one that was overridden) takes it away again.
    later = collection.merge_states(joined, _state(removed=[['W1', '2026-12-05T12:00:01']]))
    assert later['works'] == [] and later['removed'] == [['W1', '2026-12-05T12:00:01']]
    # Of two removals of the same work the later time is kept.
    both = collection.merge_states(_state(removed=gone), _state(removed=[['W1', '2026-12-06T00:00:00']]))
    assert both['removed'] == [['W1', '2026-12-06T00:00:00']]


def test_search_strings_go_with_the_last_work_of_their_literaturrecherche():
    searches = [_search(0), _search(1)]
    here = _state([_work(1)], searches=searches)
    assert collection.merge_states(here, _state())['searches'] == searches
    assert collection.merge_states(here, _state(removed=[['W1', '2026-12-05T12:00:00']]))['searches'] == []
    other = _work(2, source_kind='search', source_id='', source_label='fasting')
    assert collection.merge_states(_state([other], searches=searches), _state())['searches'] == []


@pytest.mark.parametrize(
    'change',
    [
        {'openalex_id': 'X1'},
        {'title': ''},
        {'title': 'x' * 301},
        {'title': 'Zeile\nzwei'},
        {'dois': ['10.5555/A']},
        {'dois': ['10.1/a'] * 2},
        {'dois': [f'10.5555/x{n}' for n in range(6)]},
        {'authors': ['x'] * 31},
        {'authors': ['']},
        {'year': 99999},
        {'year': True},
        {'cited_by': -1},
        {'abstract': 'x' * 3003},
        {'level': 'title'},
        {'level': 'fulltext'},
        {'free_url': 'http://example.org/x'},
        {'free_url': 'https://user:pw@example.org/x'},
        {'free_url': 'javascript:alert(1)'},
        {'license': 'cc by'},
        {'work_type': 'book'},
        {'model_note': 4},
        {'model_study': 'guess'},
        {'source_kind': 'mail'},
        {'source_id': '../x'},
        {'thumb': 2},
        {'thumb': True},
        {'user_note': 'x' * 2001},
        {'user_note': 'a\x00b'},
        {'added_at': '2026-12-01'},
        {'changed_at': '2026-12-01T10:00:00+01:00'},
        {'kept_after': 'bald'},
        {'added_at': '9000-01-01T00:00:00'},
        {'changed_at': '9999-12-31T23:59:59'},
        {'kept_after': '9999-12-31T23:59:59'},
        {'preprint': 1},
        {'owner': 'mallory'},
    ],
)
def test_a_collection_from_another_device_is_checked_field_by_field(change):
    work = _work(1)
    work.update(change)
    with pytest.raises(ValueError):
        _state([work])


def test_lists_that_are_too_long_doubled_or_malformed_are_refused():
    for bad in (
        {'works': [_work(1), _work(1)], 'removed': [], 'searches': []},
        {'works': [], 'removed': [['W1', '2026-12-01T00:00:00']] * 2, 'searches': []},
        {'works': [], 'removed': [['W1']], 'searches': []},
        {'works': [], 'removed': [['../x', '2026-12-01T00:00:00']], 'searches': []},
        {'works': [], 'removed': [['W1', '9999-12-31T23:59:59']], 'searches': []},
        {'works': [], 'removed': [], 'searches': [_search(), _search()]},
        {'works': [], 'removed': [], 'searches': [_search(query='')]},
        {'works': [], 'removed': [], 'searches': [_search(searched_on='gestern')]},
        {'works': [], 'removed': []},
        {'works': {}, 'removed': [], 'searches': []},
        {'works': [_work(n) for n in range(collection.MAX_SYNCED_WORKS + 1)], 'removed': [], 'searches': []},
        [],
    ):
        with pytest.raises(ValueError):
            collection.normalize_state(bad)


# Two devices ---------------------------------------------------------------------------------------------------


def _project(device, name='Fasten', identifier='fasten'):
    with device['sessions'].begin() as db:
        db.add(Project(id=identifier, owner=device['owner'], name=name, created_at=OLD, updated_at=OLD))


def _put(device, state, project='fasten'):
    with device['sessions'].begin() as db:
        collection.apply_state(
            db, device['owner'], project, collection.merge_states(collection.state(db, project), state)
        )


def _held(device, project='fasten'):
    with device['sessions']() as db:
        return collection.state(db, project)


def _ids(device, project='fasten'):
    return [work['openalex_id'] for work in _held(device, project)['works']]


def _row(device, number, project='fasten'):
    with device['sessions']() as db:
        row = db.query(ProjectLiterature).filter_by(project_id=project, openalex_id=f'W{number}').one()
        db.expunge(row)
        return row


def test_two_devices_add_change_remove_and_take_in_again(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, _state([_work(1), _work(2)], searches=[_search(0), _search(1)]))
    _exchange(devices, {}, monkeypatch)
    assert _held(phone) == _held(desktop) and _ids(phone) == ['W1', 'W2']
    assert _row(phone, 1).owner == 'phone', 'each device stores the works under its own account'
    assert len(_held(phone)['searches']) == 2
    # The phone adds a work, the desktop another one, and each changes a different work: nothing collides.
    _put(phone, _state([_work(3)]))
    _put(desktop, _state([_work(4)]))
    with phone['sessions'].begin() as db:
        collection.change(db, 'phone', 'fasten', _row(phone, 1).id, thumb=1)
    with desktop['sessions'].begin() as db:
        collection.change(db, 'desktop', 'fasten', _row(desktop, 2).id, note='Für Kapitel 2')
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert all(state['result']['conflicts'] == 0 for state in states)
    assert _held(phone) == _held(desktop) and _ids(desktop) == ['W1', 'W2', 'W3', 'W4']
    assert _row(desktop, 1).thumb == 1 and _row(phone, 2).user_note == 'Für Kapitel 2'
    # Both change the same work: the later change stays, on both devices, without a question.
    with phone['sessions'].begin() as db:
        collection.change(db, 'phone', 'fasten', _row(phone, 3).id, note='vom Handy')
    with desktop['sessions'].begin() as db:
        collection.change(db, 'desktop', 'fasten', _row(desktop, 3).id, note='vom PC')
        db.query(ProjectLiterature).filter_by(openalex_id='W3').update({'changed_at': datetime(2099, 1, 1)})
    states = _exchange(devices, {}, monkeypatch, paired=True)
    assert all(state['result']['conflicts'] == 0 for state in states)
    assert _row(phone, 3).user_note == _row(desktop, 3).user_note == 'vom PC'
    # A change made on the phone afterwards wins although the phone's clock is far behind that time.
    with phone['sessions'].begin() as db:
        collection.change(db, 'phone', 'fasten', _row(phone, 3).id, note='danach am Handy')
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _row(desktop, 3).user_note == 'danach am Handy'
    # Removed on the desktop: gone on the phone, which keeps the id as removed too.
    with desktop['sessions'].begin() as db:
        collection.remove(db, 'desktop', 'fasten', _row(desktop, 1).id)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _ids(phone) == ['W2', 'W3', 'W4'] == _ids(desktop)
    assert [entry[0] for entry in _held(phone)['removed']] == ['W1'] and _held(phone) == _held(desktop)
    # Nothing left to exchange: the devices agree without sending their records again.
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(phone) == _held(desktop)
    # Taken in again on the phone, on purpose: it comes back on the desktop and stays.
    removed_at = _held(phone)['removed'][0][1]
    _put(phone, _state([_work(1, kept_after=removed_at)]))
    _exchange(devices, {}, monkeypatch, paired=True)
    assert (
        _ids(desktop) == ['W1', 'W2', 'W3', 'W4'] and _held(desktop)['removed'] == [] and _held(phone) == _held(desktop)
    )
    # A collection never raises the protocol the two devices need: an older build could still sync the rest.


def test_a_removal_reaches_a_device_that_changed_the_work_meanwhile(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _put(desktop, _state([_work(1), _work(2)]))
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        collection.remove(db, 'desktop', 'fasten', _row(desktop, 1).id)
    with phone['sessions'].begin() as db:
        collection.change(db, 'phone', 'fasten', _row(phone, 1).id, note='noch schnell notiert')
        db.query(ProjectLiterature).filter_by(openalex_id='W1').update({'changed_at': datetime(2099, 1, 1)})
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _ids(phone) == ['W2'] == _ids(desktop)


def test_a_deleted_project_takes_its_collection_along_on_the_other_device(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Zweites', 'zweites')
    _put(desktop, _state([_work(1)], searches=[_search()]))
    _put(desktop, _state([_work(2)]), 'zweites')
    _exchange(devices, {}, monkeypatch)
    assert _ids(phone) == ['W1'] and _ids(phone, 'zweites') == ['W2']
    with desktop['sessions'].begin() as db:
        collection.forget_project(db, 'desktop', 'fasten')
        db.delete(db.get(Project, 'fasten'))
    # The phone took a work in meanwhile; the project is deleted all the same, like its other changes.
    _exchange(devices, {}, monkeypatch, paired=True)
    with phone['sessions']() as db:
        assert db.get(Project, 'fasten') is None
        assert db.query(ProjectLiterature).filter_by(project_id='fasten').count() == 0
        assert db.query(ProjectLiteratureSearch).count() == 0
    assert _ids(phone, 'zweites') == ['W2'] == _ids(desktop, 'zweites')


def _large(note='wichtig'):
    return _state([_work(number, abstract='x' * 3000, thumb=1, user_note=note) for number in range(1, 40)])


def _watched(monkeypatch, budget):
    """A small budget for projects and their collections; (the sizes of all project parts sent, the turn to set)."""
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', budget)
    sent, turn = [], {'now': 0}
    exchange, negotiate = operation.exchange_records, operation.negotiate_priority

    def exchange_records(conn, *, local, **kwargs):
        sent.append(sum(records._size(record) for record in local['records'] if record['kind'] == 'project'))
        return exchange(conn, local=local, **kwargs)

    monkeypatch.setattr(operation, 'exchange_records', exchange_records)
    monkeypatch.setattr(
        operation, 'negotiate_priority', lambda conn, **kwargs: negotiate(conn, **{**kwargs, 'turn': turn['now']})
    )
    return sent, turn


def test_two_large_collections_take_turns_within_the_budget_of_the_projects(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Zweites', 'zweites')
    _put(desktop, _large())
    _put(desktop, _large(), 'zweites')
    # Room for the two projects and one of the collections without its abstracts, not for both.
    sent, turn = _watched(monkeypatch, 40_000)
    states = _exchange(devices, {}, monkeypatch)
    assert all(state['result']['excluded'] == 0 for state in states)
    with phone['sessions']() as db:
        assert {row.name for row in db.query(Project)} == {'Fasten', 'Zweites'}
    assert len(_ids(phone)) == 39 and _ids(phone, 'zweites') == [], 'the second one waits for its turn'
    assert {(work['abstract'], work['level'], work['thumb'], work['user_note']) for work in _held(phone)['works']} == {
        ('', 'title', 1, 'wichtig')
    }, 'descriptions, thumbs and notes arrive; the abstracts stay behind'
    # While it is not the second one's turn the devices agree on what they compare and send nothing
    # (the sync after one that changed something always confirms it once more).
    _exchange(devices, {}, monkeypatch, paired=True)
    rounds = len(sent)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert len(sent) == rounds and _ids(phone, 'zweites') == []
    # The next sync starts one project further: now the second collection travels.
    turn['now'] = 1
    _exchange(devices, {}, monkeypatch, paired=True)
    assert len(sent) > rounds and len(_ids(phone, 'zweites')) == 39
    assert _held(desktop) == _large() == _held(desktop, 'zweites'), 'nothing is lost where the collections are'
    # Both devices hold both collections: whoever's turn it is, no sync sends the records again, although
    # the desktop has abstracts the phone has not.
    _exchange(devices, {}, monkeypatch, paired=True)
    rounds = len(sent)
    for now in (2, 3, 4, 5):
        turn['now'] = now
        _exchange(devices, {}, monkeypatch, paired=True)
    assert len(sent) == rounds
    # A change made on the phone arrives and takes no abstract away.
    with phone['sessions'].begin() as db:
        collection.change(db, 'phone', 'zweites', _row(phone, 2, 'zweites').id, thumb=-1)
    _exchange(devices, {}, monkeypatch, paired=True)
    there = {work['openalex_id']: work for work in _held(desktop, 'zweites')['works']}
    assert there['W2']['thumb'] == -1 and all(work['abstract'] == 'x' * 3000 for work in there.values())
    assert max(sent) <= 40_000, 'projects and collections together never take more than the projects may'
    # With room for everything the next change brings the abstracts along, and both hold the same.
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', 4 * 1024 * 1024)
    for project in ('fasten', 'zweites'):
        with desktop['sessions'].begin() as db:
            collection.change(db, 'desktop', project, _row(desktop, 3, project).id, note='neu')
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(phone) == _held(desktop) and _held(phone, 'zweites') == _held(desktop, 'zweites')
    assert _held(phone)['works'][0]['abstract'] == 'x' * 3000


def test_a_collection_that_does_not_fit_at_all_stays_out_and_its_project_still_travels(devices, monkeypatch):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    _project(desktop, 'Zweites', 'zweites')
    _put(desktop, _large())
    _put(desktop, _state([_work(1)]), 'zweites')
    # Not even alone and without its abstracts does the first collection fit.
    sent, turn = _watched(monkeypatch, 10_000)
    states = _exchange(devices, {}, monkeypatch)
    assert all(state['result']['excluded'] == 0 for state in states)
    with phone['sessions']() as db:
        assert {row.name for row in db.query(Project)} == {'Fasten', 'Zweites'}
    assert _ids(phone) == [] and _ids(phone, 'zweites') == ['W1']
    assert _held(desktop) == _large(), 'nothing is lost where the collection is'
    _exchange(devices, {}, monkeypatch, paired=True)
    rounds = len(sent)
    for now in (0, 1):
        turn['now'] = now
        _exchange(devices, {}, monkeypatch, paired=True)
    assert len(sent) == rounds and max(sent) <= 10_000, 'and the devices do not send their records again for it'
    monkeypatch.setattr(device_records, '_PROJECT_FRAME_BUDGET', 4 * 1024 * 1024)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _held(phone) == _held(desktop) and len(_ids(phone)) == 39


def test_room_goes_to_the_collections_in_the_order_of_the_sync_and_abstracts_come_last(devices):  # noqa: F811
    _, desktop = devices
    for name in ('a', 'b', 'c'):
        _project(desktop, name.upper(), name)
        _put(desktop, _large(), name)

    def export(budget, priority=()):
        with desktop['sessions']() as db:
            found, blocked = records.export_with_blocked(db, 'desktop', limit=10, byte_budget=budget, priority=priority)
        assert blocked == [] and sorted(record['id'] for record in found) == ['a', 'b', 'c']
        assert budget is None or sum(records._size(record) for record in found) <= budget
        return {
            record['id']: bool(record['values']['literature']['works'][0]['abstract'])
            for record in found
            if 'literature' in record['values']
        }

    plain = records._size(records._without_abstracts(_large()))
    whole = records._size(_large())
    assert export(None) == {'a': True, 'b': True, 'c': True}
    assert export(2 * plain + 2000) == {'a': False, 'b': False}
    assert export(2 * plain + 2000, ('c', 'a', 'b')) == {'c': False, 'a': False}
    assert export(2 * plain + 2000, ('b', 'c', 'a')) == {'b': False, 'c': False}
    # All three fit without abstracts; what is left goes to the abstracts of the first one in turn.
    assert export(2 * plain + whole + 2000, ('b', 'c', 'a')) == {'b': True, 'c': False, 'a': False}
    assert export(2000) == {} and export(3 * whole + 2000) == {'a': True, 'b': True, 'c': True}
    # What the devices compare is the same with and without abstracts.
    assert records.literature_mark(_large()) == records.literature_mark(records._without_abstracts(_large()))
    assert records.literature_mark(_large()) != records.literature_mark(_large('anders'))


def test_the_project_record_carries_the_collection_only_while_there_is_one_and_outside_its_hash(devices):  # noqa: F811
    phone, desktop = devices
    _project(desktop)
    with desktop['sessions'].begin() as db:
        (plain,), _ = records.export_with_blocked(db, 'desktop', limit=10)
    assert records.LITERATURE not in plain['values']
    _put(desktop, _state([_work(1)], [['W9', '2026-12-01T00:00:00']], [_search()]))
    with desktop['sessions'].begin() as db:
        (new,), _ = records.export_with_blocked(db, 'desktop', limit=10)
        assert records.current(db, 'desktop', new) == 'same'
    assert digest(new) == digest(plain) and set(new['values']) - set(plain['values']) == {'literature'}
    assert new['values']['literature'] == _held(desktop)
    for bad in ({'works': [], 'removed': [], 'searches': []}, {'works': [{'openalex_id': 'W1'}]}, 'alles'):
        broken = copy.deepcopy(new)
        broken['values']['literature'] = bad
        with pytest.raises(ValueError):
            records.normalize(broken)
    # Applying a project record writes the project only; the collection is joined afterwards, never replaced.
    changed = copy.deepcopy(new)
    changed['values']['instructions'] = 'Kurz antworten'
    changed['values']['literature'] = _state([_work(7)])
    _project(phone)
    _put(phone, _state([_work(5)]))
    with phone['sessions'].begin() as db:
        (mine,), _ = records.export_with_blocked(db, 'phone', limit=10)
        assert records.apply_change(db, 'phone', mine, changed)
    assert _ids(phone) == ['W5']
    with phone['sessions'].begin() as db:
        assert db.get(Project, 'fasten').instructions == 'Kurz antworten'
        assert collection.merge_into(db, 'phone', 'fasten', changed['values']['literature']) is True
        assert collection.merge_into(db, 'phone', 'fasten', changed['values']['literature']) is False
        assert collection.merge_into(db, 'phone', 'unbekannt', changed['values']['literature']) is False
        assert collection.merge_into(db, 'desktop', 'fasten', changed['values']['literature']) is False
    assert _ids(phone) == ['W5', 'W7']


def test_an_undone_removal_stays_undone_on_both_devices(devices, monkeypatch):  # noqa: F811
    """„Rückgängig“ after the removal had reached the other device already: the work comes back there too."""
    phone, desktop = devices
    _project(desktop)
    _put(desktop, _state([_work(1), _work(2)], searches=[_search(0), _search(1)]))
    _exchange(devices, {}, monkeypatch)
    with desktop['sessions'].begin() as db:
        collection.change(db, 'desktop', 'fasten', _row(desktop, 1).id, thumb=1, note='Für Kapitel 2')
        key = collection.remove(db, 'desktop', 'fasten', _row(desktop, 1).id)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _ids(phone) == ['W2'] == _ids(desktop)
    with desktop['sessions'].begin() as db:
        collection.restore(db, 'desktop', 'fasten', key)
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _ids(phone) == ['W1', 'W2'] == _ids(desktop) and _held(phone) == _held(desktop)
    assert _held(phone)['removed'] == []
    assert (_row(phone, 1).thumb, _row(phone, 1).user_note) == (1, 'Für Kapitel 2')
    # And again in the other order: the phone syncs first, the desktop's undo still wins.
    _exchange(devices, {}, monkeypatch, paired=True)
    assert _ids(phone) == ['W1', 'W2'] == _ids(desktop)
