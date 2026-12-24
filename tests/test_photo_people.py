"""Fotos, Ereignisse und Personen (myai.photos.people): events from dates and places, faces only when switched on.

The face model is replaced by a detector that returns fixed boxes and vectors; no model file is downloaded or loaded.
"""

from datetime import datetime, timedelta, timezone
import io
import json
import math

from PIL import Image
import pytest
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import sessionmaker

from myai.photos import people
from myai.photos.people import PhotoFace, PhotoPerson


def sha(number):
    return f'{number:064x}'


def photo(number, when, place=None, country=None):
    return {'sha256': sha(number), 'taken_at': when, 'place': place, 'country': country}


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}')
    with sessionmaker(bind=engine)() as session:
        people.init_store(session)
        session.commit()
        yield session


def _on(db, *owners):
    for owner in owners:
        people.set_enabled(db, owner, True)


def _face(db, owner, number, vector, box=(0.1, 0.1, 0.2, 0.2)):
    return people.save_faces(db, owner, sha(number), [{'box': list(box), 'embedding': vector}])[0]


def _count(db, model, owner):
    return db.execute(select(func.count()).select_from(model).where(model.owner == owner)).scalar()


# ---- Ereignisse ----


def test_one_day_is_one_event_with_date_label_and_middle_cover():
    day = datetime(2026, 8, 12, 9)
    events = people.group_events([photo(n, day + timedelta(hours=n)) for n in range(1, 4)])
    assert len(events) == 1
    event = events[0]
    assert event['label'] == '12.08.2026' and event['place'] is None and event['count'] == 3
    assert event['start'] == '2026-08-12T10:00:00' and event['end'] == '2026-08-12T12:00:00'
    assert event['photos'] == [sha(1), sha(2), sha(3)] and event['cover'] == sha(2)
    assert event['event_id'].startswith('ev-') and len(event['event_id']) == 19


def test_trip_over_several_days_carries_the_most_common_place():
    start = datetime(2026, 8, 12, 10)
    trip = [photo(n, start + timedelta(hours=8 * n), 'Berlin') for n in range(7)]
    trip.append(photo(9, start + timedelta(hours=9), 'Potsdam'))
    events = people.group_events(trip)
    assert [event['label'] for event in events] == ['Berlin · 12.–14.08.2026']
    assert events[0]['count'] == 8


def test_event_id_is_the_same_for_the_same_photos_in_any_order():
    photos = [photo(n, datetime(2026, 1, 1, n)) for n in range(1, 5)]
    assert people.group_events(photos) == people.group_events(list(reversed(photos)))


def test_a_long_gap_starts_a_new_event_and_labels_span_months_and_years():
    photos = [
        photo(1, datetime(2026, 8, 30, 20), country='IT'),
        photo(2, datetime(2026, 9, 1, 8), country='IT'),
        photo(3, datetime(2026, 12, 31, 22)),
        photo(4, datetime(2027, 1, 1, 1)),
    ]
    by_day = [photo(n, datetime(2026, 8, 30, 20) + timedelta(hours=12 * (n - 1))) for n in (1, 2, 3, 4)]
    assert [len(event['photos']) for event in people.group_events(by_day)] == [4]
    events = people.group_events(photos)
    assert [event['count'] for event in events] == [1, 1, 2]
    assert events[2]['label'] == '31.12.2026–01.01.2027'
    events = people.group_events(photos, gap_hours=48)
    assert events[0]['label'] == 'Italien · 30.08.–01.09.2026'


def test_max_days_splits_a_long_run_of_photos():
    photos = [photo(n, datetime(2026, 3, 1, 12) + timedelta(hours=12 * n)) for n in range(40)]
    events = people.group_events(photos, max_days=7)
    assert [event['count'] for event in events] == [13, 14, 13]
    for event in events:
        start, end = datetime.fromisoformat(event['start']), datetime.fromisoformat(event['end'])
        assert (end.date() - start.date()).days < 7


def test_missing_and_broken_dates_and_hashes_are_left_out_cleanly():
    photos = [
        photo(1, None),
        photo(2, 'kein Datum'),
        photo(3, '2026-05-01T10:00:00'),
        photo(4, datetime(2026, 5, 1, 9, tzinfo=timezone.utc)),
        {'sha256': 'nicht-hex', 'taken_at': datetime(2026, 5, 1)},
        photo(3, datetime(2026, 6, 1)),
    ]
    events = people.group_events(photos)
    assert len(events) == 1 and events[0]['photos'] == [sha(4), sha(3)]
    assert people.group_events([]) == []
    assert people.group_events([photo(1, None)]) == []
    with pytest.raises(ValueError):
        people.group_events([], gap_hours=0)
    with pytest.raises(ValueError):
        people.group_events([], max_days=0)


def test_rows_with_attributes_work_like_dicts():
    class Row:
        def __init__(self, number):
            self.sha256, self.taken_at, self.place, self.country = sha(number), datetime(2026, 2, 2), 'Köln', 'DE'

    assert people.group_events([Row(1)])[0]['label'] == 'Köln · 02.02.2026'


# ---- opt-in ----


def test_people_are_off_until_switched_on_and_every_face_operation_refuses(db):
    assert people.is_enabled(db, 'alice') is False
    calls = [
        lambda: people.require_enabled(db, 'alice'),
        lambda: people.detect_faces(db, 'alice', b'', detector=object()),
        lambda: people.save_faces(db, 'alice', sha(1), []),
        lambda: people.faces_in_photo(db, 'alice', sha(1)),
        lambda: people.cluster_unassigned(db, 'alice'),
        lambda: people.create_person(db, 'alice', 'Anna'),
        lambda: people.rename_person(db, 'alice', 'x', 'Anna'),
        lambda: people.delete_person(db, 'alice', 'x'),
        lambda: people.merge_people(db, 'alice', 'x', ['y']),
        lambda: people.assign_face(db, 'alice', 'x', 'y'),
        lambda: people.unassign_face(db, 'alice', 'x'),
        lambda: people.photos_of_person(db, 'alice', 'x'),
        lambda: people.list_people(db, 'alice'),
    ]
    for call in calls:
        with pytest.raises(people.PeopleOff, match='Personen sind ausgeschaltet'):
            call()
    assert people.people_by_photo(db, 'alice', [sha(1)]) == {}


def test_switching_off_with_wipe_removes_every_face_and_person_of_that_owner_only(db):
    _on(db, 'alice', 'bob')
    for owner in ('alice', 'bob'):
        face = _face(db, owner, 1, [1, 0, 0])
        people.create_person(db, owner, 'Anna', faces=[face])
    result = people.set_enabled(db, 'alice', False, wipe=True)
    assert result == {'enabled': False, 'removed': {'faces': 1, 'people': 1}}
    assert _count(db, PhotoFace, 'alice') == 0 and _count(db, PhotoPerson, 'alice') == 0
    assert _count(db, PhotoFace, 'bob') == 1 and _count(db, PhotoPerson, 'bob') == 1
    assert people.list_people(db, 'bob')[0]['faces'] == 1


def test_switching_off_wipes_faces_and_people_unless_asked_to_keep_them(db):
    _on(db, 'alice')
    people.create_person(db, 'alice', 'Anna', faces=[_face(db, 'alice', 1, [1, 0])])
    assert people.set_enabled(db, 'alice', False)['removed'] == {'faces': 1, 'people': 1}
    assert _count(db, PhotoFace, 'alice') == 0 and _count(db, PhotoPerson, 'alice') == 0


def test_switching_off_with_wipe_false_hides_and_switching_on_shows_again(db):
    _on(db, 'alice')
    people.create_person(db, 'alice', 'Anna', faces=[_face(db, 'alice', 1, [1, 0])])
    assert people.set_enabled(db, 'alice', False, wipe=False)['removed'] == {'faces': 0, 'people': 0}
    with pytest.raises(people.PeopleOff):
        people.list_people(db, 'alice')
    people.set_enabled(db, 'alice', True)
    assert [person['name'] for person in people.list_people(db, 'alice')] == ['Anna']
    with pytest.raises(ValueError):
        people.set_enabled(db, 'alice', True, wipe=True)
    with pytest.raises(ValueError):
        people.set_enabled(db, 'alice', 'ja')


def test_deleting_the_search_index_removes_faces_and_descriptions_and_keeps_the_names(db):
    from myai.base.database import Base
    from myai.photos import caption, index

    Base.metadata.create_all(db.get_bind())
    _on(db, 'alice', 'bob')
    for owner in ('alice', 'bob'):
        people.create_person(db, owner, 'Anna', faces=[_face(db, owner, 1, [1, 0])])
        caption.save_caption(db, owner, sha(1), 'Ein Hund.')
    index.delete_index(db, 'alice')
    assert _count(db, PhotoFace, 'alice') == 0 and _count(db, PhotoPerson, 'alice') == 1
    assert caption.caption_of(db, 'alice', sha(1)) == ''
    assert _count(db, PhotoFace, 'bob') == 1 and caption.caption_of(db, 'bob', sha(1)) == 'Ein Hund.'


def test_init_store_creates_the_three_tables_and_can_run_twice(db):
    people.init_store(db)
    names = set(inspect(db.connection()).get_table_names())
    assert {'photo_people_settings', 'photo_people', 'photo_faces'} <= names


# ---- detection ----


class Detector:
    def __init__(self, faces):
        self.found, self.pictures = faces, []

    def faces(self, picture):
        self.pictures.append(picture.size)
        return self.found


def _png(size=(200, 100)):
    stream = io.BytesIO()
    Image.new('RGB', size, 'white').save(stream, 'PNG')
    return stream.getvalue()


def test_detect_faces_gives_boxes_as_parts_of_the_picture_and_unit_vectors(db, tmp_path):
    _on(db, 'alice')
    detector = Detector(
        [
            {'box': [20, 10, 40, 50], 'embedding': [3, 4]},
            {'box': [180, 80, 40, 40], 'embedding': [1, 0]},  # reaches over the edge: cut to the picture
            {'box': [500, 10, 10, 10], 'embedding': [1, 0]},  # outside the picture
            {'box': [10, 10, 10, 10], 'embedding': [math.nan, 1]},
            {'box': [10, 10, 10, 10]},
        ]
    )
    path = tmp_path / 'gruppe.png'
    path.write_bytes(_png())
    faces = people.detect_faces(db, 'alice', path, detector=detector)
    assert detector.pictures == [(200, 100)]
    assert faces == [
        {'box': [0.1, 0.1, 0.2, 0.5], 'embedding': [0.6, 0.8]},
        {'box': [0.9, 0.8, 0.1, 0.2], 'embedding': [1.0, 0.0]},
    ]
    assert people.detect_faces(db, 'alice', _png(), detector=Detector([])) == []


def test_available_says_honestly_what_is_missing_and_downloads_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(people, 'MANIFEST', tmp_path / 'fehlt.json')
    status = people.available()
    assert status['ready'] is False and status['engine'] == 'faces' and status['reason']
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert people.available()['reason'] == 'Personen laufen nur auf dem PC'


def test_manifest_needs_the_format_and_a_known_model_with_its_licence(tmp_path):
    path = tmp_path / 'm.json'
    path.write_text(json.dumps({'format': people.FORMAT, 'model': 'opencv-zoo/yunet-sface', 'license': 'mit'}))
    with pytest.raises(people.FacesMissing, match='Lizenz'):
        people.manifest(path)
    path.write_text(
        json.dumps({'format': people.FORMAT, 'model': 'opencv-zoo/yunet-sface', 'license': 'mit+apache-2.0'})
    )
    assert people.manifest(path)['model'] == 'opencv-zoo/yunet-sface'


@pytest.mark.parametrize('data', [{}, {'model': 'unbekannt/modell'}, {'model': ['x']}, {'license': 'mit'}])
def test_manifest_refuses_an_unknown_model_even_without_a_licence(tmp_path, data):
    path = tmp_path / 'm.json'
    path.write_text(json.dumps({'format': people.FORMAT, **data}))
    with pytest.raises(people.FacesMissing, match='Lizenz'):
        people.manifest(path)


def test_save_faces_keeps_named_faces_and_replaces_the_others(db):
    _on(db, 'alice')
    first = people.save_faces(
        db,
        'alice',
        sha(1),
        [{'box': [0.1, 0.1, 0.2, 0.2], 'embedding': [1, 0]}, {'box': [0.6, 0.1, 0.2, 0.2], 'embedding': [0, 1]}],
    )
    anna = people.create_person(db, 'alice', 'Anna', faces=[first[0]])
    again = people.save_faces(
        db,
        'alice',
        sha(1),
        [{'box': [0.11, 0.1, 0.2, 0.2], 'embedding': [1, 0]}, {'box': [0.6, 0.1, 0.2, 0.2], 'embedding': [0, 1]}],
    )
    assert len(again) == 1 and again[0] not in first
    faces = people.faces_in_photo(db, 'alice', sha(1))
    assert sorted(face['person_id'] or '' for face in faces) == ['', anna['id']]
    assert all('embedding' not in face for face in faces)
    with pytest.raises(ValueError, match='passen nicht'):
        people.save_faces(db, 'alice', sha(2), [{'box': [0, 0, 0.5, 0.5], 'embedding': [1, 0, 0]}])
    for box in ([0, 0, 0, 0.5], [0.8, 0, 0.5, 0.5], [0, 0, 1], ['a', 0, 1, 1]):
        with pytest.raises(ValueError, match='Gesichtsrahmen'):
            people.save_faces(db, 'alice', sha(2), [{'box': box}])
    with pytest.raises(ValueError):
        people.save_faces(db, 'alice', 'kein-foto', [])


# ---- grouping ----


def test_cluster_groups_similar_faces_and_leaves_named_people_alone(db):
    _on(db, 'alice', 'bob')
    named = _face(db, 'alice', 1, [1, 0, 0])
    anna = people.create_person(db, 'alice', 'Anna', faces=[named])
    a = [_face(db, 'alice', n, [1, 0.05 * n, 0]) for n in (2, 3, 4)]
    b = [_face(db, 'alice', n, [0, 0.1, 1]) for n in (5, 6)]
    _face(db, 'alice', 7, [0, 1, 0])  # alone: no group
    _face(db, 'bob', 8, [1, 0, 0])
    groups = people.cluster_unassigned(db, 'alice')
    assert [group['faces'] for group in groups] == [a, b]
    assert groups[0]['photos'] == [sha(2), sha(3), sha(4)]
    assert groups[0]['suggested_person'] == anna['id'] and groups[0]['similarity'] > 0.9
    assert groups[1]['suggested_person'] is None and groups[1]['similarity'] is None
    assert people.photos_of_person(db, 'alice', anna['id']) == [sha(1)]
    assert people.cluster_unassigned(db, 'bob') == []
    assert len(people.cluster_unassigned(db, 'alice', min_size=1)) == 3
    for threshold in (0, 1.5, 'hoch', True):
        with pytest.raises(ValueError):
            people.cluster_unassigned(db, 'alice', threshold=threshold)


def _pair(cosine):
    """Two synthetic face descriptions with exactly this cosine similarity."""
    return [1.0, 0.0], [cosine, math.sqrt(1 - cosine * cosine)]


def test_the_threshold_is_the_one_opencv_documents_for_sface():
    assert people.SFACE_THRESHOLD == 0.363
    # The documented L2 limit between unit vectors (1.128) says the same.
    assert math.sqrt(2 - 2 * people.SFACE_THRESHOLD) == pytest.approx(1.128, abs=0.001)


@pytest.mark.parametrize('cosine', [0.37, 0.45, 0.55, 0.70])
def test_faces_as_alike_as_the_same_person_form_one_group_and_suggest_the_name(db, cosine):
    _on(db, 'alice')
    first, second = _pair(cosine)
    faces = [_face(db, 'alice', 1, first), _face(db, 'alice', 2, second)]
    assert [group['faces'] for group in people.cluster_unassigned(db, 'alice')] == [faces]
    anna = people.create_person(db, 'alice', 'Anna', faces=[faces[0]])
    group = people.cluster_unassigned(db, 'alice', min_size=1)[0]
    assert group['suggested_person'] == anna['id'] and group['similarity'] == pytest.approx(cosine, abs=1e-4)


@pytest.mark.parametrize('cosine', [0.0, 0.10, 0.25, 0.35])
def test_faces_as_unlike_as_different_people_stay_apart_without_a_suggestion(db, cosine):
    _on(db, 'alice')
    first, second = _pair(cosine)
    faces = [_face(db, 'alice', 1, first), _face(db, 'alice', 2, second)]
    assert [group['faces'] for group in people.cluster_unassigned(db, 'alice', min_size=1)] == [[faces[0]], [faces[1]]]
    people.create_person(db, 'alice', 'Anna', faces=[faces[0]])
    group = people.cluster_unassigned(db, 'alice', min_size=1)[0]
    assert group['suggested_person'] is None and group['similarity'] is None


def test_mixed_photos_of_two_people_are_sorted_into_two_groups(db):
    """Within one person every pair is 0.5 alike, across the two 0.1 (their own directions are 0.2 alike)."""
    _on(db, 'alice')
    directions = ([1.0, 0.0], [0.2, math.sqrt(0.96)])

    def shot(person, number):
        own = [0.0] * 8
        own[number] = math.sqrt(0.5)
        return [math.sqrt(0.5) * value for value in directions[person]] + own

    anna, ben = [], []
    for number in range(3):
        anna.append(_face(db, 'alice', 2 * number + 1, shot(0, 2 * number)))
        ben.append(_face(db, 'alice', 2 * number + 2, shot(1, 2 * number + 1)))
    assert [group['faces'] for group in people.cluster_unassigned(db, 'alice')] == [anna, ben]


def test_cluster_rejects_vectors_of_different_lengths_and_broken_ones(db):
    _on(db, 'alice')
    _face(db, 'alice', 1, [1, 0])
    db.add(PhotoFace(id='x' * 32, owner='alice', sha256=sha(2), box='[0, 0, 1, 1]', embedding=people._pack([1, 0, 0])))
    db.flush()
    with pytest.raises(ValueError, match='passen nicht'):
        people.cluster_unassigned(db, 'alice')
    db.get(PhotoFace, 'x' * 32).embedding = people._pack([math.inf, 0])
    db.flush()
    with pytest.raises(ValueError, match='Ungültige'):
        people.cluster_unassigned(db, 'alice')
    for vector in ([1], [0, 0], [math.nan, 1], 'ab', [1, 'x']):
        with pytest.raises(ValueError):
            people.save_faces(db, 'alice', sha(3), [{'box': [0, 0, 0.5, 0.5], 'embedding': vector}])


# ---- people ----


def test_create_rename_assign_and_photos_of_person(db):
    _on(db, 'alice')
    faces = [_face(db, 'alice', n, [1, 0]) for n in (1, 2)]
    anna = people.create_person(db, 'alice', '  Anna \n Müller ')
    assert anna['name'] == 'Anna Müller'
    for face in faces:
        people.assign_face(db, 'alice', face, anna['id'])
    people.save_faces(db, 'alice', sha(1), [{'box': [0.5, 0.5, 0.2, 0.2], 'embedding': [0, 1]}])
    assert people.photos_of_person(db, 'alice', anna['id']) == [sha(1), sha(2)]
    assert people.rename_person(db, 'alice', anna['id'], 'Anni') == {'id': anna['id'], 'name': 'Anni'}
    people.unassign_face(db, 'alice', faces[1])
    assert people.photos_of_person(db, 'alice', anna['id']) == [sha(1)]
    assert people.list_people(db, 'alice') == [
        {'id': anna['id'], 'name': 'Anni', 'faces': 1, 'photos': 1, 'cover': sha(1)}
    ]
    for name in ('', '   ', 'x' * 81, None, 'a\x00b'):
        with pytest.raises(ValueError, match='Namen'):
            people.create_person(db, 'alice', name)
    with pytest.raises(people.NotFound):
        people.assign_face(db, 'alice', 'fehlt', anna['id'])
    with pytest.raises(people.NotFound):
        people.assign_face(db, 'alice', faces[0], 'fehlt')


def test_merge_moves_every_face_and_removes_the_others(db):
    _on(db, 'alice')
    anna = people.create_person(db, 'alice', 'Anna', faces=[_face(db, 'alice', 1, [1, 0])])
    anni = people.create_person(db, 'alice', 'Anni', faces=[_face(db, 'alice', 2, [1, 0])])
    mama = people.create_person(db, 'alice', 'Mama', faces=[_face(db, 'alice', 3, [1, 0])])
    assert people.merge_people(db, 'alice', anna['id'], [anni['id'], mama['id'], anni['id']]) == anna
    assert people.photos_of_person(db, 'alice', anna['id']) == [sha(1), sha(2), sha(3)]
    assert [person['name'] for person in people.list_people(db, 'alice')] == ['Anna']
    with pytest.raises(ValueError):
        people.merge_people(db, 'alice', anna['id'], [anna['id']])
    with pytest.raises(ValueError):
        people.merge_people(db, 'alice', anna['id'], [])


def test_delete_person_keeps_the_faces_without_a_person(db):
    _on(db, 'alice')
    face = _face(db, 'alice', 1, [1, 0])
    anna = people.create_person(db, 'alice', 'Anna', faces=[face])
    assert people.delete_person(db, 'alice', anna['id']) == 1
    assert people.faces_in_photo(db, 'alice', sha(1))[0]['person_id'] is None


def test_owners_never_see_or_change_each_others_people_and_faces(db):
    _on(db, 'alice', 'bob')
    bob_face = _face(db, 'bob', 1, [1, 0])
    bob = people.create_person(db, 'bob', 'Bob', faces=[bob_face])
    alice_face = _face(db, 'alice', 1, [1, 0])
    alice = people.create_person(db, 'alice', 'Anna')
    with pytest.raises(people.NotFound):
        people.create_person(db, 'alice', 'Dieb', faces=[bob_face])
    for call in (
        lambda: people.rename_person(db, 'alice', bob['id'], 'X'),
        lambda: people.delete_person(db, 'alice', bob['id']),
        lambda: people.merge_people(db, 'alice', alice['id'], [bob['id']]),
        lambda: people.merge_people(db, 'alice', bob['id'], [alice['id']]),
        lambda: people.assign_face(db, 'alice', bob_face, alice['id']),
        lambda: people.assign_face(db, 'alice', alice_face, bob['id']),
        lambda: people.unassign_face(db, 'alice', bob_face),
        lambda: people.photos_of_person(db, 'alice', bob['id']),
    ):
        with pytest.raises(people.NotFound):
            call()
    assert [person['name'] for person in people.list_people(db, 'alice')] == ['Anna']
    assert [face['id'] for face in people.faces_in_photo(db, 'alice', sha(1))] == [alice_face]
    assert people.people_by_photo(db, 'alice', [sha(1)]) == {}
    assert people.people_by_photo(db, 'bob', [sha(1)]) == {sha(1): [bob['id']]}
    assert people.list_people(db, 'bob')[0] == {
        'id': bob['id'],
        'name': 'Bob',
        'faces': 1,
        'photos': 1,
        'cover': sha(1),
    }
    people.set_enabled(db, 'alice', False, wipe=True)
    assert people.photos_of_person(db, 'bob', bob['id']) == [sha(1)]


def test_forget_owner_removes_all_biometric_rows_and_the_setting(db):
    _on(db, 'alice', 'bob')
    people.create_person(db, 'alice', 'Anna', faces=[_face(db, 'alice', 1, [1, 0]), _face(db, 'alice', 2, [0, 1])])
    _face(db, 'alice', 3, [1, 1])
    _face(db, 'bob', 1, [1, 0])
    assert people.forget_owner(db, 'alice') == {'faces': 3, 'people': 1}
    assert people.is_enabled(db, 'alice') is False
    assert _count(db, PhotoFace, 'alice') == 0 and _count(db, PhotoPerson, 'alice') == 0
    assert _count(db, PhotoFace, 'bob') == 1 and people.is_enabled(db, 'bob')


# ---- summary for the phone ----


def test_mobile_index_contract_carries_only_the_allowed_small_fields(db):
    _on(db, 'alice')
    anna = people.create_person(db, 'alice', 'Anna', faces=[_face(db, 'alice', 1, [0.3, 0.7, 0.1])])
    rows = [
        {**photo(1, datetime(2026, 8, 12, 10), 'Berlin', 'DE'), 'gps_lat': 52.5, 'relpath': 'a.jpg', 'embedding': [1]},
        photo(2, datetime(2026, 8, 12, 11), 'Berlin', 'DE'),
        photo(3, None),
    ]
    summary = people.mobile_index_contract(
        rows,
        labels={sha(1): ['urlaub', ' urlaub ', '', 5]},
        people=people.people_by_photo(db, 'alice', [sha(1), sha(2), sha(3)]),
    )
    assert summary['format'] == 'myai-photo-mobile-index-v1'
    first = summary['photos'][0]
    assert set(first) == {'sha256', 'taken_at', 'place', 'country', 'labels', 'person_ids', 'event_id'}
    assert first['labels'] == ['urlaub'] and first['person_ids'] == [anna['id']]
    assert first['event_id'] == summary['events'][0]['event_id'] == summary['photos'][1]['event_id']
    assert summary['photos'][2] == {
        'sha256': sha(3),
        'taken_at': None,
        'place': None,
        'country': None,
        'labels': [],
        'person_ids': [],
        'event_id': None,
    }
    assert set(summary['events'][0]) == {'event_id', 'label', 'place', 'count', 'start', 'end', 'cover'}
    text = json.dumps(summary)
    for secret in ('embedding', 'box', 'gps', 'relpath', 'Anna', '0.3'):
        assert secret not in text
    people.set_enabled(db, 'alice', False)
    off = people.mobile_index_contract(rows, people=people.people_by_photo(db, 'alice', [sha(1)]))
    assert off['photos'][0]['person_ids'] == []
