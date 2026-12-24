"""Fotosuche, the routes of the optional extras: status, events, text and descriptions, Personen (myai.photos.routes).

Synthetic photos and face vectors only, with the profile and colour model of test_photo_search.py.
"""

import pytest
from sqlalchemy import func, select

from test_photo_search import _add, _client, _jpeg, _run_until_idle, owner_from_header, store  # noqa: F401 - fixtures
from myai.base.database import PhotoFile
from myai.photos import caption, ocr, people

OFF = 'Personen-Erkennung ist ausgeschaltet.'
BOX = [0.1, 0.1, 0.3, 0.3]


@pytest.fixture
def profile(store, owner_from_header):  # noqa: F811
    """Anna with three photos (two on one summer day in München, one in winter), Bert with one of his own."""
    sessions, home, _ = store
    with sessions.begin() as db:
        caption.init_store(db)
        people.init_store(db)
    _jpeg(home / 'Bilder' / 'a.jpg', 'rot', taken='2023:07:14 18:30:00', gps=(48.137, 11.575))
    _jpeg(home / 'Bilder' / 'b.jpg', 'grün', taken='2023:07:14 20:00:00', gps=(48.137, 11.575))
    _jpeg(home / 'Bilder' / 'c.jpg', 'blau', taken='2023:12:24 17:00:00')
    _jpeg(home / 'Berts' / 'd.jpg', 'rot', taken='2022:01:01 10:00:00', size=(80, 60))
    _add(sessions, 'anna', home / 'Bilder')
    _add(sessions, 'bert', home / 'Berts')
    _run_until_idle('anna')
    _run_until_idle('bert')
    with sessions() as db:
        shas = {row.relpath[0]: row.sha256 for row in db.execute(select(PhotoFile.relpath, PhotoFile.sha256))}
    return sessions, _client(store)[0], _client(store, owner='bert')[0], shas


def _count(sessions, table, owner='anna'):
    with sessions() as db:
        return db.execute(select(func.count()).select_from(table).where(table.owner == owner)).scalar()


def _switch(client, enabled, **more):
    answer = client.post('/api/photos/people/settings', json={'enabled': enabled, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _face(sessions, sha, owner='anna'):
    with sessions.begin() as db:
        return people.save_faces(db, owner, sha, [{'box': BOX, 'embedding': [1.0, 0.0]}])[0]


def test_extras_status_says_what_works_without_loading_anything(profile, monkeypatch):
    _, anna, _, _ = profile

    def never():
        raise AssertionError('a status must not start a model')

    monkeypatch.setattr(ocr, 'engine', never)
    monkeypatch.setattr(caption, 'engine', never)
    monkeypatch.setattr(ocr, 'available', lambda: {'ready': True, 'engine': ocr.ENGINE, 'reason': ''})
    monkeypatch.setattr(caption, 'available', lambda: {'ready': False, 'engine': caption.ENGINE, 'reason': 'fehlt'})
    monkeypatch.setattr(people, 'available', lambda: {'ready': False, 'engine': 'faces', 'reason': 'fehlt auch'})
    assert anna.get('/api/photos/extras/status').json() == {
        'ocr': {'ready': True, 'engine': ocr.ENGINE, 'reason': ''},
        'caption': {'ready': False, 'engine': caption.ENGINE, 'reason': 'Auf diesem PC nicht eingerichtet: fehlt'},
        'people': {'available': False, 'enabled': False, 'reason': 'Auf diesem PC nicht eingerichtet: fehlt auch'},
    }
    _switch(anna, True)
    assert anna.get('/api/photos/extras/status').json()['people']['enabled'] is True


def test_events_group_the_owners_photos_by_date_and_place(profile):
    _, anna, bert, shas = profile
    events = anna.get('/api/photos/events').json()['events']
    assert [(event['label'], event['photos']) for event in events] == [
        ('München · 14.07.2023', [shas['a'], shas['b']]),
        ('24.12.2023', [shas['c']]),
    ]
    assert [event['photos'] for event in bert.get('/api/photos/events').json()['events']] == [[shas['d']]]
    short = anna.get('/api/photos/events', params={'gap_hours': '1'}).json()['events']
    assert [event['count'] for event in short] == [1, 1, 1]
    long = anna.get('/api/photos/events', params={'gap_hours': '8760', 'max_days': '366'}).json()['events']
    assert [event['count'] for event in long] == [3]


@pytest.mark.parametrize(
    'params',
    [
        {'gap_hours': '0'},
        {'gap_hours': 'nan'},
        {'gap_hours': 'inf'},
        {'gap_hours': '1e300'},
        {'gap_hours': 'bald'},
        {'max_days': '0'},
        {'max_days': '1.5'},
        {'max_days': '100000'},
    ],
)
def test_events_refuse_impossible_periods(profile, params):
    answer = profile[1].get('/api/photos/events', params=params)
    assert (answer.status_code, answer.json()['detail']) == (422, 'Ungültiger Zeitraum')


def test_text_and_description_only_for_the_owner_of_the_photo(profile):
    sessions, anna, bert, shas = profile
    with sessions.begin() as db:
        ocr.save_text(db, 'anna', shas['a'], 'Rechnung 42')
        caption.save_caption(db, 'anna', shas['a'], 'Ein roter Teller')
    assert anna.get(f'/api/photos/text/{shas["a"]}').json() == {'sha256': shas['a'], 'text': 'Rechnung 42'}
    assert anna.get(f'/api/photos/caption/{shas["a"]}').json() == {'sha256': shas['a'], 'caption': 'Ein roter Teller'}
    assert anna.get(f'/api/photos/text/{shas["b"]}').json()['text'] == ''
    assert anna.get(f'/api/photos/caption/{shas["b"]}').json()['caption'] == ''
    for kind in ('text', 'caption'):
        assert bert.get(f'/api/photos/{kind}/{shas["a"]}').status_code == 404
        assert anna.get(f'/api/photos/{kind}/{"0" * 64}').status_code == 404
        assert anna.get(f'/api/photos/{kind}/falsch').status_code == 400


def test_people_are_off_until_switched_on(profile):
    sessions, anna, _, _ = profile
    assert anna.get('/api/photos/people/settings').json() == {'enabled': False}
    assert anna.get('/api/photos/people').json() == {'enabled': False, 'people': []}
    for method, path, body in (
        ('post', '/api/photos/people', {'name': 'Mia'}),
        ('patch', '/api/photos/people/x', {'name': 'Mia'}),
        ('post', '/api/photos/people/merge', {'source_id': 'x', 'target_id': 'y'}),
        ('post', '/api/photos/people/assign', {'face_id': 'x', 'person_id': 'y'}),
        ('post', '/api/photos/people/unassign', {'face_id': 'x'}),
    ):
        answer = getattr(anna, method)(path, json=body)
        assert (answer.status_code, answer.json()['detail']) == (409, OFF), path
    for path in ('/api/photos/people/x/photos', '/api/photos/people/unassigned', f'/api/photos/faces/{"0" * 64}'):
        answer = anna.get(path)
        assert (answer.status_code, answer.json()['detail']) == (409, OFF), path
    assert _count(sessions, people.PhotoPerson) == 0


def test_name_assign_rename_merge_and_switching_off_deletes(profile):
    sessions, anna, _, shas = profile
    assert _switch(anna, True) == {'enabled': True, 'removed': {'faces': 0, 'people': 0}}
    mia = anna.post('/api/photos/people', json={'name': '  Mia '}).json()
    other = anna.post('/api/photos/people', json={'name': 'Mia 2'}).json()
    assert mia['name'] == 'Mia'
    renamed = anna.patch(f'/api/photos/people/{other["id"]}', json={'name': 'Maria'}).json()
    assert renamed == {'id': other['id'], 'name': 'Maria'}
    first, second = _face(sessions, shas['a']), _face(sessions, shas['b'])
    for face, person in ((first, mia), (second, other)):
        assert anna.post('/api/photos/people/assign', json={'face_id': face, 'person_id': person['id']}).json() == {
            'ok': True
        }
    merged = anna.post('/api/photos/people/merge', json={'source_id': other['id'], 'target_id': mia['id']})
    assert merged.json() == mia
    assert anna.get(f'/api/photos/people/{mia["id"]}/photos').json() == {'photos': [shas['a'], shas['b']]}
    assert anna.get('/api/photos/people').json() == {
        'enabled': True,
        'people': [{**mia, 'faces': 2, 'photos': 2, 'cover': shas['a']}],
    }
    assert anna.post('/api/photos/people/unassign', json={'face_id': second}).json() == {'ok': True}
    assert anna.get(f'/api/photos/people/{mia["id"]}/photos').json() == {'photos': [shas['a']]}
    # Without „wipe“ in the request, switching off deletes.
    assert _switch(anna, False) == {'enabled': False, 'removed': {'faces': 2, 'people': 1}}
    assert _count(sessions, people.PhotoFace) == _count(sessions, people.PhotoPerson) == 0
    assert anna.get('/api/photos/people').json() == {'enabled': False, 'people': []}


def test_switching_off_without_wiping_only_hides(profile):
    sessions, anna, _, shas = profile
    _switch(anna, True)
    anna.post('/api/photos/people', json={'name': 'Mia'})
    _face(sessions, shas['a'])
    assert _switch(anna, False, wipe=False)['removed'] == {'faces': 0, 'people': 0}
    assert anna.get('/api/photos/people').json() == {'enabled': False, 'people': []}
    assert _count(sessions, people.PhotoFace) == _count(sessions, people.PhotoPerson) == 1
    _switch(anna, True)
    assert [person['name'] for person in anna.get('/api/photos/people').json()['people']] == ['Mia']


def test_nobody_reaches_another_persons_people_or_faces(profile):
    sessions, anna, bert, shas = profile
    _switch(anna, True)
    mia = anna.post('/api/photos/people', json={'name': 'Mia'}).json()
    face = _face(sessions, shas['a'])
    anna.post('/api/photos/people/assign', json={'face_id': face, 'person_id': mia['id']})
    assert bert.get('/api/photos/people').json() == {'enabled': False, 'people': []}
    assert bert.get(f'/api/photos/people/{mia["id"]}/photos').status_code == 409
    _switch(bert, True)
    ben = bert.post('/api/photos/people', json={'name': 'Ben'}).json()
    assert bert.get('/api/photos/people').json()['people'] == [{**ben, 'faces': 0, 'photos': 0, 'cover': None}]
    for answer in (
        bert.patch(f'/api/photos/people/{mia["id"]}', json={'name': 'Meins'}),
        bert.get(f'/api/photos/people/{mia["id"]}/photos'),
        bert.post('/api/photos/people/merge', json={'source_id': mia['id'], 'target_id': ben['id']}),
        bert.post('/api/photos/people/merge', json={'source_id': ben['id'], 'target_id': mia['id']}),
        bert.post('/api/photos/people/assign', json={'face_id': face, 'person_id': ben['id']}),
        bert.post('/api/photos/people/unassign', json={'face_id': face}),
    ):
        assert answer.status_code == 404
        assert answer.json()['detail'] in ('Person nicht gefunden.', 'Gesicht nicht gefunden.')
    _switch(bert, False)
    assert anna.get(f'/api/photos/people/{mia["id"]}/photos').json() == {'photos': [shas['a']]}


def test_bad_people_requests_are_answered_plainly(profile):
    _, anna, _, _ = profile
    for body in ({}, {'enabled': 'ja'}, {'enabled': False, 'wipe': 'nein'}):
        assert anna.post('/api/photos/people/settings', json=body).status_code == 422
    _switch(anna, True)
    mia = anna.post('/api/photos/people', json={'name': 'Mia'}).json()
    empty = anna.post('/api/photos/people', json={'name': '  '})
    assert (empty.status_code, empty.json()['detail']) == (422, 'Bitte einen Namen eingeben.')
    same = anna.post('/api/photos/people/merge', json={'source_id': mia['id'], 'target_id': mia['id']})
    assert same.status_code == 422
    assert anna.post('/api/photos/people/assign', json={'face_id': 7}).status_code == 422
    assert anna.post('/api/photos/people', content=b'kein json').status_code == 400


def test_removing_a_person_keeps_the_faces_and_only_for_their_owner(profile):
    sessions, anna, bert, _ = profile
    _switch(anna, True)
    _switch(bert, True)
    mia = anna.post('/api/photos/people', json={'name': 'Mia'}).json()
    face = _face(sessions, 'c' * 64)
    anna.post('/api/photos/people/assign', json={'face_id': face, 'person_id': mia['id']})
    assert bert.delete(f'/api/photos/people/{mia["id"]}').status_code == 404
    assert anna.delete(f'/api/photos/people/{mia["id"]}').json() == {'ok': True, 'faces': 1}
    assert _count(sessions, people.PhotoPerson) == 0
    assert _count(sessions, people.PhotoFace) == 1


def test_faces_of_a_photo_only_for_its_owner_and_without_vectors(profile):
    sessions, anna, bert, shas = profile
    _switch(anna, True)
    _switch(bert, True)
    face = _face(sessions, shas['a'])
    assert anna.get(f'/api/photos/faces/{shas["a"]}').json() == {
        'sha256': shas['a'],
        'faces': [{'id': face, 'box': BOX, 'person_id': None}],
    }
    assert anna.get(f'/api/photos/faces/{shas["b"]}').json() == {'sha256': shas['b'], 'faces': []}
    for answer in (bert.get(f'/api/photos/faces/{shas["a"]}'), anna.get(f'/api/photos/faces/{"0" * 64}')):
        assert (answer.status_code, answer.json()['detail']) == (404, 'Foto nicht gefunden')
    assert anna.get('/api/photos/faces/falsch').status_code == 400


def test_unassigned_faces_are_only_suggested(profile):
    sessions, anna, bert, shas = profile
    _switch(anna, True)
    _switch(bert, True)
    assert anna.get('/api/photos/people/unassigned').json() == {'groups': []}
    first, second = _face(sessions, shas['a']), _face(sessions, shas['b'])
    group = {
        'faces': [first, second],
        'photos': [shas['a'], shas['b']],
        'suggested_person': None,
        'similarity': None,
        'suggested_name': None,
    }
    assert anna.get('/api/photos/people/unassigned').json() == {'groups': [group]}
    mia = anna.post('/api/photos/people', json={'name': 'Mia'}).json()
    anna.post('/api/photos/people/assign', json={'face_id': _face(sessions, shas['c']), 'person_id': mia['id']})
    suggested = anna.get('/api/photos/people/unassigned').json()['groups']
    assert suggested == [{**group, 'suggested_person': mia['id'], 'suggested_name': 'Mia', 'similarity': 1.0}]
    # A suggestion assigns nothing, and nobody else sees it.
    assert anna.get(f'/api/photos/people/{mia["id"]}/photos').json() == {'photos': [shas['c']]}
    assert bert.get('/api/photos/people/unassigned').json() == {'groups': []}
