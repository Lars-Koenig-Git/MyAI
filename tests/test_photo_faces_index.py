"""Fotosuche, the optional local extras in the indexer: faces (myai.photos.people) and text (myai.photos.ocr).

The face model is replaced by a detector that knows its pictures by width, the text engine by a reader; everything
else runs through MyAI's own functions on synthetic pictures, with the colour model of test_photo_search.py.
"""

import pytest
from sqlalchemy import select

from test_photo_search import _add, _client, _jpeg, _run_until_idle, owner_from_header, store  # noqa: F401 - fixtures
from myai.base.database import PhotoFile, PhotoText, PhotoVector
from myai.photos import index, ocr, people

# Picture width -> the faces on it (boxes in pixels): one face, two faces, none.
FACES = {
    64: [{'box': [6, 4, 16, 16], 'embedding': [1.0, 0.0]}],
    65: [{'box': [2, 2, 10, 10], 'embedding': [0.0, 1.0]}, {'box': [40, 20, 12, 12], 'embedding': [1.0, 1.0]}],
    66: [],
}
AVAILABLE = people.available


class Detector:
    """Stands in for YuNet/SFace. ``during`` runs while it looks (what a person does meanwhile)."""

    def __init__(self):
        self.calls, self.broken, self.during = 0, set(), None

    def faces(self, picture):
        self.calls += 1
        if self.during:
            self.during()
        if picture.width in self.broken:
            raise RuntimeError('kaputt')
        return FACES[picture.width]


@pytest.fixture
def profile(store, monkeypatch):  # noqa: F811
    """Anna's folder with three pictures; the face model is set up, Personen are still off."""
    sessions, home, _ = store
    detector = Detector()
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    monkeypatch.setattr(people, 'available', lambda: {'ready': True, 'engine': people.ENGINE, 'reason': ''})
    monkeypatch.setattr(people, '_engine', lambda: detector)
    monkeypatch.setattr(ocr, 'available', lambda: {'ready': False, 'engine': ocr.ENGINE, 'reason': 'fehlt'})
    monkeypatch.setattr(index, '_faces_resting_until', 0.0)
    with sessions.begin() as db:
        index.init_store(db)
    for width, name in ((64, 'eins'), (65, 'zwei'), (66, 'keins')):
        _jpeg(home / 'Bilder' / f'{name}.jpg', 'rot', size=(width, 48))
    _add(sessions, 'anna', home / 'Bilder')
    return sessions, detector, home / 'Bilder'


def _switch(sessions, enabled, **options):
    with sessions.begin() as db:
        people.set_enabled(db, 'anna', enabled, **options)


def _faces(sessions):
    """{picture name: number of stored faces}"""
    with sessions() as db:
        rows = db.execute(select(PhotoFile.relpath, PhotoFile.sha256).where(PhotoFile.state == 'ok')).all()
        stored = db.execute(select(people.PhotoFace.sha256)).scalars().all()
        return {relpath.split('.')[0]: stored.count(sha256) for relpath, sha256 in rows}


def _rows(sessions, column):
    with sessions() as db:
        return db.execute(select(column)).scalars().all()


ALL = {'eins': 1, 'zwei': 2, 'keins': 0}
NONE = {'eins': 0, 'zwei': 0, 'keins': 0}


def test_every_photo_is_looked_through_once_also_those_without_faces(profile):
    sessions, detector, _ = profile
    _switch(sessions, True)
    _run_until_idle()
    assert _faces(sessions) == ALL and detector.calls == 3
    assert len(_rows(sessions, index.PhotoFaceScan.sha256)) == 3
    _run_until_idle()
    assert detector.calls == 3


def test_faces_are_looked_for_in_photos_read_before_personen_were_on(profile):
    sessions, detector, _ = profile
    _run_until_idle()
    assert detector.calls == 0 and _faces(sessions) == NONE and len(_rows(sessions, PhotoVector.sha256)) == 3
    _switch(sessions, True)
    _run_until_idle()
    assert detector.calls == 3 and _faces(sessions) == ALL


def test_switching_off_deletes_and_on_again_looks_anew(profile):
    sessions, detector, _ = profile
    _switch(sessions, True)
    _run_until_idle()
    _switch(sessions, False)
    _run_until_idle()
    assert detector.calls == 3 and _faces(sessions) == NONE
    _switch(sessions, True)
    _run_until_idle()
    assert detector.calls == 6 and _faces(sessions) == ALL


def test_switched_off_while_looking_stores_no_face(profile):
    sessions, detector, _ = profile
    _switch(sessions, True)
    detector.during = lambda: _switch(sessions, False)
    _run_until_idle()
    assert detector.calls == 1 and _faces(sessions) == NONE
    assert _rows(sessions, index.PhotoFaceScan.sha256) == []
    assert len(_rows(sessions, PhotoVector.sha256)) == 3  # the search is there all the same


def test_nothing_is_looked_for_without_the_model(profile, monkeypatch):
    sessions, detector, _ = profile
    monkeypatch.setattr(people, 'available', lambda: {'ready': False, 'engine': people.ENGINE, 'reason': 'fehlt'})
    _switch(sessions, True)
    _run_until_idle()
    assert detector.calls == 0 and _faces(sessions) == NONE and len(_rows(sessions, PhotoVector.sha256)) == 3


def test_the_phone_looks_for_nothing(profile, monkeypatch):
    sessions, _, _ = profile
    _switch(sessions, True)
    monkeypatch.setattr(people, 'available', AVAILABLE)
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    with sessions() as db:
        assert index._faces_since(db, 'anna') is None


def test_a_detector_that_fails_on_one_photo_stops_neither_search_nor_reading(profile):
    sessions, detector, _ = profile
    detector.broken = {64}
    _switch(sessions, True)
    _run_until_idle()
    assert _faces(sessions) == {**ALL, 'eins': 0} and detector.calls == 3
    assert len(_rows(sessions, PhotoVector.sha256)) == 3
    _run_until_idle()
    assert detector.calls == 3


def test_a_model_that_cannot_start_is_neither_an_error_nor_a_loop(profile, monkeypatch):
    sessions, _, _ = profile
    calls = []

    def damaged():
        calls.append(1)
        raise people.FacesMissing('Ungültiger Modellhash')

    monkeypatch.setattr(people, '_engine', damaged)
    _switch(sessions, True)
    _run_until_idle()
    assert len(calls) == 1 and _faces(sessions) == NONE
    assert _rows(sessions, index.PhotoFaceScan.sha256) == []  # looked through once the model works
    assert len(_rows(sessions, PhotoVector.sha256)) == 3


def test_vectors_of_another_length_do_not_stop_the_reading(profile):
    sessions, detector, _ = profile
    _switch(sessions, True)
    with sessions.begin() as db:
        people.create_person(
            db,
            'anna',
            'Mia',
            faces=people.save_faces(db, 'anna', 'a' * 64, [{'box': [0, 0, 1, 1], 'embedding': [1, 0, 0]}]),
        )
    _run_until_idle()
    assert detector.calls == 3 and _faces(sessions) == NONE and len(_rows(sessions, PhotoVector.sha256)) == 3


def test_faces_of_removed_photos_go_and_named_ones_stay(profile):
    sessions, _, folder = profile
    _switch(sessions, True)
    _run_until_idle()
    with sessions.begin() as db:
        sha = db.execute(select(PhotoFile.sha256).where(PhotoFile.relpath == 'eins.jpg')).scalar()
        named = [face['id'] for face in people.faces_in_photo(db, 'anna', sha)]
        people.create_person(db, 'anna', 'Mia', faces=named)
    with sessions.begin() as db:
        folder_id = db.execute(select(PhotoFile.folder_id)).scalar()
        assert index.remove_folder(db, 'anna', folder_id)
    assert _rows(sessions, people.PhotoFace.id) == named
    assert _rows(sessions, index.PhotoFaceScan.sha256) == []


def test_deleting_the_index_takes_the_markers_too(profile):
    sessions, _, _ = profile
    _switch(sessions, True)
    _run_until_idle()
    with sessions.begin() as db:
        index.delete_index(db, 'anna')
    assert _rows(sessions, index.PhotoFaceScan.sha256) == [] and _rows(sessions, people.PhotoFace.id) == []


def test_deleting_an_account_takes_its_faces_and_markers_only(profile, monkeypatch):
    from myai.api import auth_routes
    from myai.base import database

    sessions, _, _ = profile
    _switch(sessions, True)
    _run_until_idle()
    with sessions.begin() as db:
        db.add(index.PhotoFaceScan(owner='bob', sha256='b' * 64, since=database.utcnow_naive()))
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    auth_routes._forget_photos('anna')
    assert _rows(sessions, index.PhotoFaceScan.owner) == ['bob']
    assert _rows(sessions, people.PhotoFace.id) == []


def test_text_and_faces_together_and_a_failing_text_engine_stops_neither(profile, monkeypatch):
    sessions, detector, _ = profile

    class Failing:
        def lines(self, picture):
            raise RuntimeError('kaputt')

    monkeypatch.setattr(ocr, 'available', lambda: {'ready': True, 'engine': ocr.ENGINE, 'reason': ''})
    monkeypatch.setattr(ocr, 'engine', Failing)
    _switch(sessions, True)
    _run_until_idle()
    assert _faces(sessions) == ALL and detector.calls == 3
    assert _rows(sessions, PhotoText.text) == ['', '', ''] and len(_rows(sessions, PhotoVector.sha256)) == 3


def test_the_status_says_whether_it_is_this_pc_or_the_phone(profile, monkeypatch, owner_from_header, store):  # noqa: F811
    client = _client(store)[0]
    monkeypatch.setattr(people, 'available', lambda: {'ready': False, 'engine': people.ENGINE, 'reason': 'fehlt'})
    here = client.get('/api/photos/extras/status').json()
    assert here['ocr']['reason'] == 'Auf diesem PC nicht eingerichtet: fehlt'
    assert here['people']['reason'] == 'Auf diesem PC nicht eingerichtet: fehlt'
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    phone = client.get('/api/photos/extras/status').json()
    assert {phone[name]['reason'] for name in ('ocr', 'caption', 'people')} == {
        'Diese Funktion ist nur auf dem PC verfügbar'
    }
