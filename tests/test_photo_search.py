"""Fotosuche Stufe 1: folders, reading, vectors, search, albums, deleting (myai.photos).

The image-text model is replaced by a small colour model (red, green, blue); everything else runs
through MyAI's own functions on synthetic pictures. test_real_model_* uses the real SigLIP 2 files
when they are set up and is skipped otherwise.
"""

from datetime import datetime
import io
import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401 - synthetic MyAI environment
from myai.base.database import (
    Base,
    GalleryAlbum,
    GalleryImage,
    PhotoAlbum,
    PhotoAlbumExcluded,
    PhotoColours,
    PhotoFile,
    PhotoFolder,
    PhotoIndexState,
    PhotoLabel,
    PhotoText,
    PhotoVector,
    Session,
)
from myai.library import folders
from myai.photos import files, index, model, pictures, places, routes, search

COLOURS = {'rot': (220, 30, 30), 'grün': (30, 200, 40), 'blau': (30, 40, 220)}
# What the colour model knows: motifs, so that they are no colour words of the search itself.
THINGS = {'tomate': 'rot', 'wiese': 'grün', 'meer': 'blau'}


class ColourModel:
    """Stands in for SigLIP 2: a picture is its mean colour, a sentence names what has that colour."""

    def __init__(self):
        import numpy as np

        self.np = np
        self.image_calls = 0

    def _vector(self, rgb):
        vector = self.np.zeros(model.DIMENSION, dtype=self.np.float32)
        vector[:3] = self.np.asarray(rgb, dtype=self.np.float32) - 128
        return vector / self.np.linalg.norm(vector)

    def images(self, images, pool=None):
        self.image_calls += len(images)
        return self.np.stack([self._vector(self.np.asarray(image).reshape(-1, 3).mean(axis=0)) for image in images])

    def texts(self, texts):
        return self.np.stack([self._vector(COLOURS[THINGS.get(text.split()[0].lower(), 'blau')]) for text in texts])


def _jpeg(path, colour, *, taken=None, gps=None, size=(64, 48)):
    image = Image.new('RGB', size, COLOURS[colour])
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
        exif[271] = 'Kamera'
    if gps:
        lat, lng = gps
        exif.get_ifd(0x8825).update(
            {1: 'N', 2: (int(lat), int(lat * 60) % 60, 0.0), 3: 'E', 4: (int(lng), int(lng * 60) % 60, 0.0)}
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, 'JPEG', exif=exif)
    return path


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}', connect_args={'check_same_thread': False})

    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _record):
        connection.execute('PRAGMA foreign_keys=ON')

    for model_class in (
        Session,
        GalleryAlbum,
        GalleryImage,
        PhotoFolder,
        PhotoFile,
        PhotoVector,
        PhotoColours,
        PhotoIndexState,
        PhotoAlbum,
        PhotoAlbumExcluded,
        PhotoLabel,
        PhotoText,
    ):
        Base.metadata.tables[model_class.__tablename__].create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    for module in (index, routes):
        monkeypatch.setattr(module, 'SessionLocal', sessions)
    colours = ColourModel()
    monkeypatch.setattr(model, 'ready', lambda: True)
    monkeypatch.setattr(model, 'model_id', lambda: 'farben:1')
    monkeypatch.setattr(model, 'encoder', lambda: colours)
    monkeypatch.setattr(model, 'direction', lambda name: colours.np.zeros(model.DIMENSION, dtype=colours.np.float32))
    for name, empty in (('_broken', {}), ('_put_off', {}), ('_gone', set()), ('_second_chance', set())):
        monkeypatch.setattr(index, name, empty)
    home = tmp_path / 'home'
    (home / 'Bilder').mkdir(parents=True)
    monkeypatch.setattr(folders, 'home', lambda: home.resolve())
    search._cache.clear()
    search._texts.clear()
    pictures.forget_previews()
    yield sessions, home, colours
    engine.dispose()


def _run_until_idle(owner='anna', limit=50):
    worker = index.Worker()
    for _ in range(limit):
        if not worker.step():
            return
    raise AssertionError('reading did not finish')


def _add(sessions, owner, path, **options):
    with sessions.begin() as db:
        return index.add_folder(db, owner, str(path), **options).id


def test_folder_rules_refuse_system_hidden_own_and_outside_folders(store, tmp_path, monkeypatch):
    _, home, _ = store
    # The test folders may lie below /dev/shm; that one place is no system folder here.
    system = tuple(name for name in folders._POSIX_SYSTEM if not str(tmp_path).startswith(name + '/'))
    monkeypatch.setattr(folders, '_POSIX_SYSTEM', system)
    pictures = home / 'Bilder'
    assert folders.check(str(pictures)) == pictures.resolve()
    (home / '.versteckt').mkdir()
    (home / 'AppData').mkdir()
    (home / 'datei.jpg').write_bytes(b'x')
    os.symlink(pictures, home / 'Verknüpfung')
    outside = tmp_path / 'Speicherkarte'
    outside.mkdir()
    refused = {
        'Bilder': 'Bitte wähle einen Ordner.',
        '': 'Bitte wähle einen Ordner.',
        str(home / 'fehlt'): 'Diesen Ordner gibt es nicht.',
        str(home / 'datei.jpg'): 'keine Datei',
        str(home / '.versteckt'): 'Versteckte Ordner',
        str(home / 'AppData'): 'Versteckte Ordner',
        str(home / 'Verknüpfung'): 'Verknüpfte Ordner',
        str(outside): 'außerhalb deines Benutzerordners',
        '/': 'ganzes Laufwerk',
        '/etc': 'Systemordner',
        '/usr/share': 'Systemordner',
        test_assistant_credentials.DATA.as_posix(): 'MyAI selbst',
        str(Path(index.__file__).parent): 'MyAI selbst',
    }
    for raw, message in refused.items():
        with pytest.raises(folders.FolderRefused, match=message):
            folders.check(raw)
    # A folder outside the home folder only on purpose; a system folder never.
    assert folders.check(str(outside), elsewhere=True) == outside.resolve()
    with pytest.raises(folders.FolderRefused, match='Systemordner'):
        folders.check('/etc', elsewhere=True)


def test_a_folder_is_added_once_and_not_inside_or_around_another(store):
    sessions, home, _ = store
    _add(sessions, 'anna', home / 'Bilder')
    (home / 'Bilder' / 'Urlaub').mkdir()
    for path, message in (
        (home / 'Bilder', 'schon dabei'),
        (home / 'Bilder' / 'Urlaub', 'schon dabei'),
        (home, 'darin ist schon'),
    ):
        with pytest.raises(folders.FolderRefused, match=message):
            _add(sessions, 'anna', path)
    # Another person may add the same folder for themselves.
    _add(sessions, 'bert', home / 'Bilder')


def test_reading_counts_unreadable_files_and_skips_links_and_hidden_folders(store, caplog):
    sessions, home, colours = store
    pictures = home / 'Bilder'
    _jpeg(pictures / 'rot.jpg', 'rot', taken='2023:07:14 18:30:00', gps=(48.14, 11.58))
    _jpeg(pictures / 'Urlaub' / 'blau.jpg', 'blau', taken='2024:08:01 10:00:00')
    _jpeg(pictures / 'Kopie von rot.jpg', 'rot', taken='2023:07:14 18:30:00', gps=(48.14, 11.58))
    _jpeg(pictures / '.versteckt' / 'grün.jpg', 'grün')
    (pictures / 'iphone.HEIC').write_bytes(b'\0\0\0\x18ftypheic')
    (pictures / 'film.mp4').write_bytes(b'\0' * 64)
    (pictures / 'kaputt.jpg').write_bytes(b'\xff\xd8\xff' + b'\0' * 200)
    (pictures / 'notiz.txt').write_text('kein Foto')
    os.symlink(pictures / 'rot.jpg', pictures / 'link.jpg')
    outside = home / 'Anderes'
    _jpeg(outside / 'grün.jpg', 'grün')
    os.symlink(outside, pictures / 'Ordnerlink')
    _add(sessions, 'anna', pictures)
    with caplog.at_level(logging.INFO):
        _run_until_idle()
    with sessions() as db:
        rows = {row.relpath: row for row in db.execute(select(PhotoFile)).scalars()}
        state = index.status(db, 'anna')
        vectors = db.execute(select(PhotoVector)).scalars().all()
    assert sorted(rows) == ['Kopie von rot.jpg', 'Urlaub/blau.jpg', 'film.mp4', 'iphone.HEIC', 'kaputt.jpg', 'rot.jpg']
    assert {name: row.state for name, row in rows.items()} == {
        'Kopie von rot.jpg': 'ok',
        'Urlaub/blau.jpg': 'ok',
        'film.mp4': 'not_yet',
        'iphone.HEIC': 'not_yet',
        'kaputt.jpg': 'unreadable',
        'rot.jpg': 'ok',
    }
    red = rows['rot.jpg']
    assert (red.taken_at, red.place, red.country, red.kind) == (datetime(2023, 7, 14, 18, 30), 'München', 'DE', 'photo')
    # The same content twice is one vector, computed once.
    assert len(vectors) == 2 and colours.image_calls == 2
    assert all(len(row.vector) == model.DIMENSION * 2 for row in vectors)
    assert (state['photos'], state['prepared'], state['waiting'], state['not_yet'], state['unreadable']) == (
        2,
        2,
        0,
        2,
        1,
    )
    assert state['folders'][0]['name'] == 'Bilder'
    # PIL's own messages about the broken file stay out of the log.
    assert not [record for record in caplog.records if record.name.startswith('PIL')]


def test_changed_and_deleted_files_are_read_again_and_vectors_of_gone_photos_go(store):
    sessions, home, colours = store
    pictures = home / 'Bilder'
    red = _jpeg(pictures / 'eins.jpg', 'rot')
    _jpeg(pictures / 'zwei.jpg', 'blau')
    _add(sessions, 'anna', pictures)
    _run_until_idle()
    _jpeg(red, 'grün', size=(80, 60))
    (pictures / 'zwei.jpg').unlink()
    with sessions.begin() as db:
        db.execute(PhotoIndexState.__table__.update().values(scanned_at=None))
    _run_until_idle()
    with sessions() as db:
        rows = db.execute(select(PhotoFile)).scalars().all()
        shas = set(db.execute(select(PhotoVector.sha256)).scalars())
    assert [row.relpath for row in rows] == ['eins.jpg'] and shas == {rows[0].sha256}
    assert colours.image_calls == 3


def test_pause_resume_and_delete_index(store):
    sessions, home, colours = store
    _jpeg(home / 'Bilder' / 'eins.jpg', 'rot')
    _add(sessions, 'anna', home / 'Bilder')
    with sessions.begin() as db:
        index.set_paused(db, 'anna', True)
    assert index.Worker().step() is False
    with sessions.begin() as db:
        index.set_paused(db, 'anna', False)
    _run_until_idle()
    with sessions.begin() as db:
        index.delete_index(db, 'anna')
    with sessions() as db:
        assert db.execute(select(PhotoVector)).first() is None
        assert index.status(db, 'anna')['paused'] is True
        # Everything read from the files goes too (date, place, GPS); the chosen folder stays.
        assert db.execute(select(PhotoFile)).first() is None
        assert db.execute(select(PhotoFolder)).first() is not None
        assert index.status(db, 'anna')['scanning'] is False
    assert index.Worker().step() is False
    with sessions.begin() as db:
        index.set_paused(db, 'anna', False)
    _run_until_idle()
    with sessions() as db:
        assert db.execute(select(PhotoVector)).first() is not None


def test_the_worker_thread_stops_at_once(store):
    sessions, home, _ = store
    worker = index.Worker()
    worker.start()
    threads = list(worker._threads.values())
    assert len(threads) == 2 and all(thread.is_alive() for thread in threads)
    worker.stop(timeout=5)
    assert not any(thread.is_alive() for thread in threads)


def test_search_ranks_by_sentence_and_filters_by_date_place_and_kind(store):
    sessions, home, _ = store
    pictures = home / 'Bilder'
    _jpeg(pictures / 'rot-muenchen.jpg', 'rot', taken='2023:07:14 18:30:00', gps=(48.14, 11.58))
    _jpeg(pictures / 'rot-wien.jpg', 'rot', taken='2024:05:01 09:00:00', gps=(48.2, 16.37))
    _jpeg(pictures / 'blau.jpg', 'blau', taken='2023:01:01 12:00:00')
    Image.new('RGB', (30, 60), COLOURS['grün']).save(pictures / 'Screenshot_2024.png')
    _add(sessions, 'anna', pictures)
    _run_until_idle()
    with sessions() as db:
        found = search.search(db, 'anna', 'tomate')
        assert [item['place'] for item in found['items']] == ['München', 'Wien'] or [
            item['place'] for item in found['items']
        ] == ['Wien', 'München']
        assert found['total'] == 2 and found['waiting'] == 0
        assert {item['country'] for item in found['items']} == {'Deutschland', 'Österreich'}
        assert [i['place'] for i in search.search(db, 'anna', 'tomate', {'from': '2024-01-01'})['items']] == ['Wien']
        assert [i['place'] for i in search.search(db, 'anna', 'tomate', {'country': 'de'})['items']] == ['München']
        assert search.search(db, 'anna', 'tomate', {'to': '2022-12-31'})['items'] == []
        shot = search.search(db, 'anna', '', {'kind': 'screenshot'})['items']
        assert len(shot) == 1 and shot[0]['kind'] == 'screenshot'
        # Without a sentence: newest first.
        newest = search.search(db, 'anna', '')['items']
        assert newest[0]['place'] == 'Wien'
        assert search.search(db, 'bert', 'tomate')['items'] == []
        facets = search.facets(db, 'anna')
        assert facets['years'] == [2024, 2023]
        assert {place['name'] for place in facets['places']} == {'München', 'Wien'}
        for bad in ({'from': 'gestern'}, {'kind': 'video'}, {'country': 'Deutschland'}, {'place': 5}, []):
            with pytest.raises(search.FilterError):
                search.search(db, 'anna', 'tomate', bad)


def test_gallery_pictures_are_found_by_the_same_search(store, monkeypatch, tmp_path):
    sessions, home, _ = store
    from myai.api.gallery import gallery_routes

    gallery = tmp_path / 'generated'
    gallery.mkdir()
    monkeypatch.setattr(gallery_routes, 'GALLERY_IMAGE_DIR', gallery)
    data = io.BytesIO()
    Image.new('RGB', (20, 20), COLOURS['blau']).save(data, 'PNG')
    (gallery / 'abc.png').write_bytes(data.getvalue())
    import hashlib

    with sessions.begin() as db:
        db.add(
            GalleryImage(
                id='bild',
                filename='abc.png',
                owner='anna',
                file_hash=hashlib.sha256(data.getvalue()).hexdigest(),
                is_active=True,
            )
        )
    _run_until_idle()
    with sessions() as db:
        found = search.search(db, 'anna', 'meer')['items']
    assert [(item['key'], item['source']) for item in found] == [('g:bild', 'Galerie')]


ORIGINAL_OWNER = routes._owner


def _client(store, host='127.0.0.1', owner='anna'):
    app = FastAPI()
    app.include_router(routes.router)

    def user(request: Request):
        return request.headers['X-Owner']

    app.dependency_overrides[ORIGINAL_OWNER] = user
    return TestClient(app, headers={'X-Owner': owner}, client=(host, 50000)), app


@pytest.fixture
def owner_from_header(monkeypatch):
    monkeypatch.setattr(routes, '_owner', lambda request: request.headers['X-Owner'])


def _synthetic(store, monkeypatch, fits, blue=None):
    """Photos that fit „tomate“ as `fits` say (and „meer“ as `blue` says), without files: the real search runs on them."""
    sessions, _, colours = store
    np = colours.np
    red = colours.texts(['tomate'])[0]
    sea = colours.texts(['meer'])[0]
    along = float(red @ sea)
    across = np.sqrt(1 - along**2)
    sea_perp = (sea - along * red) / across
    spare = np.zeros(model.DIMENSION, dtype=np.float32)
    spare[10] = 1
    photos, rows = [], []
    for position, fit in enumerate(fits):
        wanted = None if blue is None else blue[position]
        # fit to „tomate“ is `fit`; the share of the sea direction puts the fit to „meer“ at `wanted`.
        beta = 0.0 if wanted is None else (wanted - fit * along) / across
        rest = np.sqrt(max(1 - fit**2 - beta**2, 0))
        rows.append(fit * red + beta * sea_perp + rest * spare)
        photos.append(
            search.Candidate(
                key=f'f:{position}',
                sha256=f'{position:064x}',
                taken=None,
                place=None,
                country=None,
                kind='photo',
                source='Test',
                url='',
                thumb='',
            )
        )
    matrix = np.stack(rows).astype(np.float32)
    positions = {item.sha256: position for position, item in enumerate(photos)}
    shares = np.full((len(photos), 8), -1, dtype=np.float32)
    monkeypatch.setattr(search, 'candidates', lambda db, owner, filters: list(photos))
    monkeypatch.setattr(search, '_index', lambda db, owner, model_id: (positions, matrix, shares))
    return photos


def _album(sessions, query, excluded=()):
    with sessions.begin() as db:
        db.add(PhotoAlbum(id='album', owner='anna', name='Test', query=query, filters='{}'))
        db.flush()
        for number, item in enumerate(excluded):
            db.add(PhotoAlbumExcluded(id=f'x{number}', owner='anna', album_id='album', sha256=item.sha256))


def test_an_album_fills_up_after_the_persons_exclusions_not_before_the_cut_at_500(store, monkeypatch):
    sessions = store[0]
    photos = _synthetic(store, monkeypatch, [1 - number * 0.00005 for number in range(650)])
    _album(sessions, 'tomate', photos[:100])  # the best 100 are the ones the person took out
    with sessions() as db:
        items = search.album_items(db, 'anna', 'album')
        assert [item['sha256'] for item in items] == [item.sha256 for item in photos[100:600]]
        # Searching within the album knows all 550 members, not only the first 500.
        within = search.search(db, 'anna', 'tomate', album_id='album')
        assert within['total'] == 550 and len(within['items']) == 500
        assert photos[640].sha256 in {
            item['sha256'] for item in search.search(db, 'anna', 'tomate', limit=None, album_id='album')['items']
        }


def test_the_best_photo_taken_out_does_not_hold_the_others_back(store, monkeypatch):
    sessions = store[0]
    photos = _synthetic(store, monkeypatch, [1.0, 0.95, 0.94])
    _album(sessions, 'tomate', photos[:1])
    with sessions() as db:
        assert [i['sha256'] for i in search.album_items(db, 'anna', 'album')] == [p.sha256 for p in photos[1:]]
        assert search.search(db, 'anna', 'tomate', strict=True)['total'] == 1  # without the exclusion: only the best


def test_a_filtered_result_stops_when_the_photos_run_out_or_at_the_limit(store, monkeypatch):
    sessions = store[0]
    photos = _synthetic(store, monkeypatch, [1 - number * 0.0001 for number in range(30)])
    _album(sessions, 'tomate', photos[:10])
    with sessions() as db:
        assert len(search.album_items(db, 'anna', 'album')) == 20  # fewer than the 500 asked for: all there are
        assert len(search.album_items(db, 'anna', 'album', limit=5)) == 5
        result = search.search(db, 'anna', 'tomate', exclude={item.sha256 for item in photos[:10]}, limit=5)
        assert len(result['items']) == 5 and result['total'] == 20
        everything = search.search(db, 'anna', 'tomate', exclude={item.sha256 for item in photos}, limit=5)
        assert everything['items'] == [] and everything['total'] == 0


def test_without_names_what_it_dropped_and_what_it_is_unsure_of(store, monkeypatch):
    sessions = store[0]
    # seen (0.06 >= 0.036), unclear (0.03), nothing seen (-0.2), and one just beyond the unclear band (0.02).
    photos = _synthetic(store, monkeypatch, [0.9] * 4, blue=[0.06, 0.03, -0.2, 0.02])
    with sessions() as db:
        for text in ('tomate ohne meer', 'ohne meer'):
            result = search.search(db, 'anna', text)
            assert {item['sha256'] for item in result['items']} == {p.sha256 for p in photos[1:]}
            negation = result['negation']
            assert negation['excluded'] == 1 and negation['unclear'] == 1
            assert (
                'ganz sicher ist das nicht' in negation['note']
                and 'Bei 1 Foto ist sie sich nicht sicher' in negation['note']
            )
        assert 'negation' not in search.search(db, 'anna', 'tomate')


def test_without_never_promises_more_than_the_model_saw(store, monkeypatch):
    sessions = store[0]
    _synthetic(store, monkeypatch, [0.9] * 3, blue=[-0.2, -0.3, -0.1])
    with sessions() as db:
        negation = search.search(db, 'anna', 'tomate ohne meer')['negation']
        assert negation['excluded'] == 0 and negation['unclear'] == 0
        assert 'nicht sicher' not in negation['note'].replace('ganz sicher ist das nicht', '')
        assert 'ganz sicher ist das nicht' in negation['note']  # even with nothing seen: no promise


def test_folders_are_chosen_only_on_this_pc(store, owner_from_header):
    sessions, home, _ = store
    local, _ = _client(store)
    remote, _ = _client(store, host='192.168.1.20')
    proxied = TestClient(
        _client(store)[1], headers={'X-Owner': 'anna', 'X-Forwarded-For': '10.0.0.5'}, client=('127.0.0.1', 1)
    )
    pictures = str(home / 'Bilder')
    for client in (remote, proxied):
        assert client.post('/api/photos/folders', json={'path': pictures}).status_code == 403
        assert client.get('/api/photos/folders/browse', params={'path': pictures}).status_code == 403
        assert client.get('/api/photos/status').json()['can_choose_folders'] is False
    start = local.get('/api/photos/folders/browse').json()
    assert start['folders'][0] == {'name': 'Bilder', 'path': pictures, 'elsewhere': False}
    (home / 'Bilder' / 'Urlaub').mkdir()
    (home / 'Bilder' / '.cache').mkdir()
    listing = local.get('/api/photos/folders/browse', params={'path': pictures}).json()
    assert [entry['name'] for entry in listing['folders']] == ['Urlaub']
    assert local.get('/api/photos/folders/browse', params={'path': '/etc'}).status_code == 400
    added = local.post('/api/photos/folders', json={'path': pictures})
    assert added.status_code == 200 and added.json()['name'] == 'Bilder'
    assert local.post('/api/photos/folders', json={'path': '/etc', 'elsewhere': True}).status_code == 400
    assert remote.delete(f"/api/photos/folders/{added.json()['id']}").status_code == 403
    assert local.delete(f"/api/photos/folders/{added.json()['id']}").json() == {'ok': True}


def test_drives_are_named_plainly_and_only_shown_with_something_on_them(store, monkeypatch, tmp_path):
    # O1 G3: never „/media“ or „/mnt“ in the chooser, and no empty mount places.
    assert folders._POSIX_NAMES == {
        '/media': 'USB-Sticks und Speicherkarten',
        '/mnt': 'Weitere Laufwerke',
        '/run/media': 'USB-Sticks und Laufwerke',
    }
    media, mnt = tmp_path / 'media', tmp_path / 'mnt'
    (media / 'STICK').mkdir(parents=True)
    mnt.mkdir()
    monkeypatch.setattr(folders, '_windows', lambda: False)
    monkeypatch.setattr(folders, '_POSIX_ELSEWHERE', (str(media), str(mnt)))
    monkeypatch.setattr(
        folders, '_POSIX_NAMES', {str(media): 'USB-Sticks und Speicherkarten', str(mnt): 'Weitere Laufwerke'}
    )
    points = folders.starting_points()
    names = [point['name'] for point in points]
    assert 'USB-Sticks und Speicherkarten' in names and 'Weitere Laufwerke' not in names
    assert not any(name.startswith('/') for name in names)


def test_previews_are_small_jpegs_without_place_and_only_for_the_owner(store, owner_from_header):
    sessions, home, _ = store
    _jpeg(home / 'Bilder' / 'gross.jpg', 'rot', taken='2023:07:14 18:30:00', gps=(48.14, 11.58), size=(2000, 1500))
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    with sessions() as db:
        file_id = db.execute(select(PhotoFile.id)).scalar()
    anna, _ = _client(store)
    bert, _ = _client(store, owner='bert')
    small = anna.get(f'/api/photos/file/{file_id}', params={'size': 'small'})
    assert small.status_code == 200 and small.headers['content-type'] == 'image/jpeg'
    with Image.open(io.BytesIO(small.content)) as preview:
        assert max(preview.size) == 320 and not preview.getexif()
    assert bert.get(f'/api/photos/file/{file_id}').status_code == 404
    assert anna.get(f'/api/photos/file/{file_id}', params={'size': 'riesig'}).status_code == 400
    assert anna.get('/api/photos/file/../../etc/passwd').status_code == 404


def test_the_original_photo_is_downloaded_unchanged_and_named_after_its_place_in_the_folder(
    store, owner_from_header, monkeypatch
):
    """Daten verwalten, Paket 2 (G2): the big view names „Urlaub/berge schnee.jpg“; „Herunterladen“ gives the file byte for byte."""
    sessions, home, _ = store
    original = _jpeg(
        home / 'Bilder' / 'Urlaub' / 'Berge im Schnee – Österreich.jpg',
        'blau',
        taken='2023:07:14 18:30:00',
        gps=(47.27, 11.39),
    )
    before = original.read_bytes(), original.stat().st_mtime_ns
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    with sessions() as db:
        (item,) = search.search(db, 'anna', 'meer')['items']
        file_id = db.execute(select(PhotoFile.id)).scalar()
    assert item['name'] == 'Urlaub/Berge im Schnee – Österreich.jpg' and item['source'] == 'Bilder'
    anna, _ = _client(store)
    bert, _ = _client(store, owner='bert')
    got = anna.get(f'/api/photos/file/{file_id}/original')
    assert got.status_code == 200 and got.content == before[0] and got.headers['content-type'] == 'image/jpeg'
    assert (
        got.headers['content-disposition']
        == "attachment; filename*=UTF-8''Berge%20im%20Schnee%20%E2%80%93%20%C3%96sterreich.jpg"
    )
    assert (original.read_bytes(), original.stat().st_mtime_ns) == before
    assert bert.get(f'/api/photos/file/{file_id}/original').status_code == 404
    assert anna.get('/api/photos/file/nicht-da/original').status_code == 404
    # A file above the limit is refused with a reason, not read into memory.
    limit = files.MAX_FILE_BYTES
    monkeypatch.setattr(files, 'MAX_FILE_BYTES', 10)
    refused = anna.get(f'/api/photos/file/{file_id}/original')
    assert refused.status_code == 413 and 'zu groß' in refused.json()['detail']
    monkeypatch.setattr(files, 'MAX_FILE_BYTES', limit)
    # Swapped for something that is not a photo after the folder was read: nothing goes out.
    original.write_bytes(b'synthetic secret text, not a photo')
    assert anna.get(f'/api/photos/file/{file_id}/original').status_code == 404


def test_albums_keep_their_search_exclude_single_photos_and_come_back_after_delete(store, owner_from_header):
    sessions, home, _ = store
    pictures = home / 'Bilder'
    _jpeg(pictures / 'rot1.jpg', 'rot', taken='2023:07:14 18:30:00')
    _jpeg(pictures / 'rot2.jpg', 'rot', size=(50, 50), taken='2024:07:14 18:30:00')
    _jpeg(pictures / 'blau.jpg', 'blau')
    _add(sessions, 'anna', pictures)
    _run_until_idle()
    anna, _ = _client(store)
    bert, _ = _client(store, owner='bert')
    assert anna.post('/api/photos/albums', json={'name': ' ', 'query': 'tomate'}).status_code == 400
    assert anna.post('/api/photos/albums', json={'name': 'Leer'}).status_code == 400
    album = anna.post('/api/photos/albums', json={'name': 'Rotes', 'query': 'tomate'}).json()
    assert album['count'] == 2
    items = anna.get(f"/api/photos/albums/{album['id']}").json()['items']
    assert bert.get(f"/api/photos/albums/{album['id']}").status_code == 404
    assert (
        bert.post(f"/api/photos/albums/{album['id']}/exclude", json={'sha256': items[0]['sha256']}).status_code == 404
    )
    gone = items[0]['sha256']
    assert anna.post(f"/api/photos/albums/{album['id']}/exclude", json={'sha256': gone}).json() == {'ok': True}
    assert anna.post(f"/api/photos/albums/{album['id']}/exclude", json={'sha256': gone}).json() == {'ok': True}
    assert [i['sha256'] for i in anna.get(f"/api/photos/albums/{album['id']}").json()['items']] == [items[1]['sha256']]
    # The excluded photo stays out after the folder is read anew.
    with sessions.begin() as db:
        db.execute(PhotoIndexState.__table__.update().values(scanned_at=None))
    _run_until_idle()
    assert anna.get(f"/api/photos/albums/{album['id']}").json()['count'] == 1
    anna.post(f"/api/photos/albums/{album['id']}/include", json={'sha256': gone})
    assert anna.get(f"/api/photos/albums/{album['id']}").json()['count'] == 2
    # A new photo that fits appears by itself.
    _jpeg(pictures / 'neu' / 'rot3.jpg', 'rot', size=(40, 40))
    with sessions.begin() as db:
        db.execute(PhotoIndexState.__table__.update().values(scanned_at=None))
    _run_until_idle()
    assert anna.get(f"/api/photos/albums/{album['id']}").json()['count'] == 3
    # Search within the album; a filter album without a sentence.
    within = anna.post(
        '/api/photos/search', json={'text': 'tomate', 'album_id': album['id'], 'filters': {'from': '2024-01-01'}}
    )
    assert within.json()['total'] == 1
    dated = anna.post(
        '/api/photos/albums', json={'name': '2023', 'filters': {'from': '2023-01-01', 'to': '2023-12-31'}}
    )
    assert dated.json()['count'] == 1
    assert anna.patch(f"/api/photos/albums/{album['id']}", json={'name': 'Alles Rote'}).json() == {'ok': True}
    assert anna.delete(f"/api/photos/albums/{album['id']}").json() == {'ok': True}
    assert [a['name'] for a in anna.get('/api/photos/albums').json()['albums']] == ['2023']
    with sessions() as db:
        assert db.get(PhotoAlbum, album['id']).deleted_at is not None  # tombstone for later sync
    anna.post(f"/api/photos/albums/{album['id']}/restore")
    assert sorted(a['name'] for a in anna.get('/api/photos/albums').json()['albums']) == ['2023', 'Alles Rote']
    for bad in ('x' * 64, 'ABC', 5):
        assert anna.post(f"/api/photos/albums/{album['id']}/exclude", json={'sha256': bad}).status_code == 400


def test_removing_a_folder_removes_its_files_and_vectors(store):
    sessions, home, _ = store
    _jpeg(home / 'Bilder' / 'eins.jpg', 'rot')
    folder_id = _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    with sessions.begin() as db:
        assert index.remove_folder(db, 'anna', folder_id)
        assert not index.remove_folder(db, 'bert', folder_id)
    with sessions() as db:
        assert db.execute(select(PhotoFile)).first() is None
        assert db.execute(select(PhotoVector)).first() is None


def test_strange_files_are_bounded(tmp_path, monkeypatch):
    big = tmp_path / 'riesig.png'
    Image.new('1', (20000, 20000)).save(big)
    with pytest.raises(files.Unreadable):
        files.describe(files.read_bytes(big), big.name)
    monkeypatch.setattr(files, 'MAX_FILE_BYTES', 100)
    with pytest.raises(files.Unreadable, match='zu groß'):
        files.read_bytes(big, files.MAX_FILE_BYTES)
    link = tmp_path / 'link.png'
    os.symlink(big, link)
    with pytest.raises(OSError):
        files.read_bytes(link)
    text = tmp_path / 'tarnung.jpg'
    text.write_text('<html>kein Bild</html>')
    with pytest.raises(files.Unreadable):
        files.describe(text.read_bytes(), text.name)
    assert logging.getLogger('PIL').level == logging.ERROR


def test_places_name_the_nearest_town_in_german():
    assert places.nearest(48.137, 11.575) == ('München', 'DE')
    assert places.nearest(0.0, -30.0) == (None, None)  # mid-ocean
    assert places.country_name('IT') == 'Italien'


@pytest.mark.skipif(not model.ready(), reason='SigLIP 2 files not set up (tools/prepare_photo_runtime.py)')
def test_real_model_matches_a_german_sentence(monkeypatch):
    monkeypatch.setattr(model, '_encoder', None)
    encoder = model.encoder()
    pictures = [Image.new('RGB', (300, 200), (20, 60, 220)), Image.new('RGB', (300, 200), (230, 30, 30))]
    vectors = encoder.images(pictures)
    sentences = encoder.texts(['ein blaues Bild', 'ein rotes Bild'])
    assert vectors.shape == (2, model.DIMENSION)
    scores = vectors @ sentences.T
    assert scores[0, 0] > scores[0, 1] and scores[1, 1] > scores[1, 0]
    encoder.unload_idle(0)
    assert encoder._sessions == {}
    # Loading again after unloading checks the file again and gives the same vectors.
    assert abs(encoder.images(pictures[:1]) - vectors[:1]).max() < 1e-4


def test_a_model_file_is_checked_again_before_every_load(tmp_path):
    import threading

    checked = []
    encoder = model.Encoder.__new__(model.Encoder)
    encoder._paths = {'vision': tmp_path / 'vision_model_fp16.onnx', 'text': tmp_path / 'text_model_fp16.onnx'}
    encoder._threads, encoder._sessions, encoder._used, encoder._session_lock = 1, {}, {}, threading.Lock()

    def refuse(path):
        checked.append(path.name)
        raise model.ModelMissing('Ungültiger Modellhash')

    encoder._verify = refuse
    with pytest.raises(model.ModelMissing):
        encoder._session('vision')
    assert checked == ['vision_model_fp16.onnx'] and encoder._sessions == {}
    changed = tmp_path / 'tokenizer.json'
    changed.write_text('{}')
    with pytest.raises(model.ModelMissing):
        model.verify_file(changed)


def test_the_app_boundary_lets_exactly_the_photo_routes_through(monkeypatch):
    """The local app answers only listed routes; every photo route is listed, nothing else under /api/photos."""
    import re

    from myai.app.boundary import DemoBoundary

    app = FastAPI()

    @app.api_route('/{rest:path}', methods=['GET', 'POST', 'PATCH', 'DELETE'])
    def reached(rest: str):
        return {'reached': rest}

    app.add_middleware(DemoBoundary)
    monkeypatch.setenv('APP_PORT', '8765')
    some_id = '0b5c3d2e-1f4a-4b6c-8d7e-9f0a1b2c3d4e'
    with TestClient(app, base_url='http://127.0.0.1:8765') as client:
        listed = 0
        for route in routes.router.routes:
            path = re.sub(
                r'\{person_id\}',
                'a' * 32,
                re.sub(r'\{sha256\}', '0' * 64, re.sub(r'\{(?:file_id|album_id|folder_id)\}', some_id, route.path)),
            )
            for method in route.methods:
                listed += 1
                assert client.request(method, path).status_code == 200, (method, route.path)
        assert listed == len([m for r in routes.router.routes for m in r.methods])
        for method, path in (
            ('GET', '/api/photos/file/../../etc'),
            ('GET', '/api/photos/file/abc'),
            ('GET', f'/api/photos/file/{some_id}/original/x'),
            ('POST', '/api/photos/status'),
            ('DELETE', '/api/photos/albums'),
            ('POST', f'/api/photos/albums/{some_id}/share'),
            ('GET', '/api/photos/everything'),
            ('GET', f'/api/photos/similar/{some_id}'),
            ('POST', '/api/photos/labels/0'),
        ):
            assert client.request(method, path).status_code == 503, (method, path)


def test_the_app_guard_opens_only_the_chosen_photo_folder_and_only_for_reading(tmp_path):
    """MyAI keeps personal files closed; the photo code opens one chosen folder for the time it reads it."""
    import subprocess
    import sys

    home = tmp_path / 'home'
    (home / 'Bilder').mkdir(parents=True)
    (home / 'Bilder/berg.jpg').write_bytes(b'jpg')
    (home / 'Dokumente').mkdir()
    (home / 'Dokumente/brief.txt').write_text('privat')
    code = '''
import os
from pathlib import Path
from myai.app.guard import install_demo_guard, folder_reads
from myai.photos import files
install_demo_guard()
home = Path.home()
def refused(action):
    try:
        action()
    except PermissionError:
        return True
    return False
assert refused(lambda: files.read_bytes(home / 'Bilder/berg.jpg'))
with folder_reads(home / 'Bilder'):
    assert files.read_bytes(home / 'Bilder/berg.jpg') == b'jpg'
    assert [entry.name for entry in os.scandir(home / 'Bilder')] == ['berg.jpg']
    assert refused(lambda: (home / 'Bilder/neu.jpg').write_bytes(b'x'))
    assert refused(lambda: (home / 'Dokumente/brief.txt').read_text())
    assert refused(lambda: os.listdir(home / 'Dokumente'))
with folder_reads(home / 'Bilder', listing_only=True):
    assert os.listdir(home / 'Bilder') == ['berg.jpg']
    assert refused(lambda: files.read_bytes(home / 'Bilder/berg.jpg'))
assert refused(lambda: os.listdir(home / 'Bilder'))
# Changing files in home is closed like writing, also inside a photo folder.
import shutil
assert refused(lambda: os.remove(home / 'Dokumente/brief.txt'))
assert refused(lambda: os.rename(home / 'Dokumente/brief.txt', home / 'Dokumente/weg.txt'))
assert refused(lambda: os.mkdir(home / 'Neu'))
assert refused(lambda: os.chmod(home / 'Dokumente/brief.txt', 0o600))
assert refused(lambda: shutil.rmtree(home / 'Dokumente'))
with folder_reads(home / 'Bilder'):
    assert refused(lambda: os.remove(home / 'Bilder/berg.jpg'))
    assert refused(lambda: os.replace(home / 'Bilder/berg.jpg', home / 'Bilder/x.jpg'))
# The permission belongs to the thread running the block, only while it runs.
import asyncio, threading
seen = []
with folder_reads(home / 'Bilder'):
    other = threading.Thread(target=lambda: seen.append(refused(lambda: files.read_bytes(home / 'Bilder/berg.jpg'))))
    other.start(); other.join()
assert seen == [True]
async def later():
    return refused(lambda: files.read_bytes(home / 'Bilder/berg.jpg'))
async def main():
    with folder_reads(home / 'Bilder'):
        task = asyncio.create_task(later())
    return await task
assert asyncio.run(main()) is True
def reader():
    with folder_reads(home / 'Bilder'):
        yield files.read_bytes(home / 'Bilder/berg.jpg')
assert next(iter(reader())) == b'jpg'
assert refused(lambda: files.read_bytes(home / 'Bilder/berg.jpg'))
# MyAI's own folders stay changeable.
import tempfile
own = Path(tempfile.mkdtemp())
(own / 'a').write_text('x'); os.rename(own / 'a', own / 'b'); shutil.rmtree(own)
print('guard passed')
'''
    root = Path(__file__).resolve().parents[1]
    env = {
        name: os.environ[name]
        for name in ('PATH', 'SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR')
        if name in os.environ
    }
    env.update(HOME=str(home), USERPROFILE=str(home))
    result = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'guard passed'


def test_large_pictures_are_counted_not_decoded_and_at_most_two_decode_at_once(
    store, monkeypatch, caplog, owner_from_header
):
    """A small PNG can unpack to hundreds of MB: above 40 megapixels PNG, WebP and GIF are not decoded."""
    import threading
    import zlib

    sessions, home, _ = store

    def png(path, width, height):
        # A valid, highly compressed grey PNG without building the pixels in memory.
        import struct

        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

        rows = zlib.compress(b''.join(b'\0' + bytes(width) for _ in range(height)), 9)
        path.write_bytes(
            b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', rows)
            + chunk(b'IEND', b'')
        )

    png(home / 'Bilder' / 'riesig.png', 8000, 6000)  # 48 megapixels, a few KB on disk
    _jpeg(home / 'Bilder' / 'klein.jpg', 'rot')
    with pytest.raises(files.NotYet):
        files.describe((home / 'Bilder' / 'riesig.png').read_bytes(), 'riesig.png')
    _add(sessions, 'anna', home / 'Bilder')
    with caplog.at_level(logging.INFO, logger='myai.photos.index'):
        _run_until_idle()
    with sessions() as db:
        states = dict(db.execute(select(PhotoFile.relpath, PhotoFile.state)).all())
        assert states == {'riesig.png': 'not_yet', 'klein.jpg': 'ok'}
        assert index.status(db, 'anna')['not_yet'] == 1
    assert str(home) not in caplog.text

    # Previews and background reading share two decoding places.
    inside, most, lock = [0], [0], threading.Lock()
    original = files.picture

    def slow(*args, **kwargs):
        with lock:
            inside[0] += 1
            most[0] = max(most[0], inside[0])
        threading.Event().wait(0.05)
        try:
            return original(*args, **kwargs)
        finally:
            with lock:
                inside[0] -= 1

    monkeypatch.setattr(files, 'picture', slow)
    with sessions() as db:
        file_id = db.execute(select(PhotoFile.id).where(PhotoFile.relpath == 'klein.jpg')).scalar()

    def fetch(size):
        pictures.forget_previews()
        client, _ = _client(store)
        with client:
            assert client.get(f'/api/photos/file/{file_id}', params={'size': size}).status_code == 200

    threads = [threading.Thread(target=fetch, args=(size,)) for size in ('small', 'large') * 4]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most[0] == 2


@pytest.mark.parametrize(
    'raw', ['\\\\server\\share\\Fotos', '//server/share/Fotos', '\\\\?\\C:\\Fotos', '\\\\.\\PhysicalDrive0']
)
def test_network_and_device_paths_are_refused_before_anything_touches_them(raw, monkeypatch):
    def untouched(*args, **kwargs):
        raise AssertionError('the path was touched')

    monkeypatch.setattr(folders, 'Path', untouched)
    monkeypatch.setattr(folders.os, 'scandir', untouched)
    for action in (lambda: folders.check(raw, elsewhere=True), lambda: folders.listing(raw, elsewhere=True)):
        with pytest.raises(folders.FolderRefused, match='Netzwerkordner'):
            action()


def test_the_installed_program_folder_is_one_of_myais_own(store, monkeypatch):
    _, home, _ = store
    install = home / 'AppData-frei' / 'MyAI'
    (install / 'Fotos').mkdir(parents=True)
    monkeypatch.setattr(folders, 'desktop_install_root', lambda: install)
    assert install.resolve() in folders.own_folders()
    with pytest.raises(folders.FolderRefused, match='MyAI selbst'):
        folders.check(str(install / 'Fotos'))


def _red_pair_and_others(store):
    sessions, home, _ = store
    pictures = home / 'Bilder'
    _jpeg(pictures / 'rot1.jpg', 'rot')
    _jpeg(pictures / 'rot2.jpg', 'rot', size=(50, 50))
    _jpeg(pictures / 'blau.jpg', 'blau')
    _add(sessions, 'anna', pictures)
    _run_until_idle()
    with sessions() as db:
        return {Path(row.relpath).stem: row.sha256 for row in db.execute(select(PhotoFile)).scalars()}


def test_similar_photos_come_closest_first_without_the_photo_itself(store, monkeypatch):
    photos = _synthetic(store, monkeypatch, [1.0, 0.99, 0.93, 0.5, 0.2])
    with store[0]() as db:
        result = search.similar(db, 'anna', photos[0].sha256)
        assert [item['sha256'] for item in result['items']] == [photos[1].sha256, photos[2].sha256]
        assert [item['similarity'] for item in result['items']] == ['near', 'near']
        assert result['total'] == 2 and result['waiting'] == 0
        middle = search.similar(db, 'anna', photos[3].sha256)
        assert photos[3].sha256 not in {item['sha256'] for item in middle['items']}
        assert [item['similarity'] for item in search.similar(db, 'anna', photos[2].sha256)['items']][:1] == ['near']
        assert len(search.similar(db, 'anna', photos[0].sha256, limit=1)['items']) == 1
        with pytest.raises(LookupError):
            search.similar(db, 'anna', 'f' * 64)


def test_similar_photos_are_asked_per_person_and_wait_for_unread_photos(store, owner_from_header):
    sessions, _, _ = store
    shas = _red_pair_and_others(store)
    anna, _ = _client(store)
    bert, _ = _client(store, owner='bert')
    found = anna.get(f"/api/photos/similar/{shas['rot1']}").json()
    assert [item['name'] for item in found['items']] == ['rot2.jpg']
    assert found['items'][0]['similarity'] == 'near' and shas['rot1'] not in {i['sha256'] for i in found['items']}
    assert bert.get(f"/api/photos/similar/{shas['rot1']}").status_code == 404  # not his photo
    assert anna.get(f"/api/photos/similar/{'0' * 64}").status_code == 404
    assert anna.get('/api/photos/similar/' + 'X' * 64).status_code == 400
    assert anna.get('/api/photos/similar/abc').status_code == 400
    # Another person's photo of the same content does not show up for the first person either.
    with sessions.begin() as db:
        db.execute(PhotoVector.__table__.delete().where(PhotoVector.sha256 == shas['rot1']))
    search._cache.clear()
    waiting = anna.get(f"/api/photos/similar/{shas['rot1']}").json()
    assert waiting['items'] == [] and waiting['waiting'] == 1


def test_labels_are_cleaned_kept_once_capped_and_only_the_owners(store, owner_from_header):
    sessions, home, _ = store
    shas = _red_pair_and_others(store)
    original = (home / 'Bilder' / 'rot1.jpg').read_bytes()
    anna, _ = _client(store)
    bert, _ = _client(store, owner='bert')
    sha = shas['rot1']
    assert anna.post('/api/photos/labels', json={'sha256': sha, 'label': '  #Hund  am  Strand '}).json() == {
        'labels': ['hund am strand']
    }
    assert anna.post('/api/photos/labels', json={'sha256': sha, 'label': 'HUND AM STRAND'}).json()['labels'] == [
        'hund am strand'
    ]
    assert anna.get(f'/api/photos/labels/{sha}').json() == {'labels': ['hund am strand']}
    for bad in ('', '   ', 'a,b', 'a;b', 'x' * 41, 5, None):
        assert anna.post('/api/photos/labels', json={'sha256': sha, 'label': bad}).status_code == 400
    assert anna.post('/api/photos/labels', json={'sha256': 'abc', 'label': 'x'}).status_code == 400
    assert anna.post('/api/photos/labels', json={'sha256': '0' * 64, 'label': 'x'}).status_code == 404
    for number in range(29):
        assert anna.post('/api/photos/labels', json={'sha256': sha, 'label': f'wort {number}'}).status_code == 200
    full = anna.post('/api/photos/labels', json={'sha256': sha, 'label': 'eines zu viel'})
    assert full.status_code == 400 and '30' in full.json()['detail']
    assert anna.post('/api/photos/labels', json={'sha256': sha, 'label': 'wort 3'}).status_code == 200  # known: no cap
    # Not his photo: nothing to read, add or remove, and nothing of it changed.
    assert bert.get(f'/api/photos/labels/{sha}').status_code == 404
    assert bert.post('/api/photos/labels', json={'sha256': sha, 'label': 'meins'}).status_code == 404
    assert bert.post('/api/photos/labels/remove', json={'sha256': sha, 'label': 'hund am strand'}).status_code == 404
    left = anna.post('/api/photos/labels/remove', json={'sha256': sha, 'label': ' Hund am Strand'}).json()['labels']
    assert len(left) == 29 and 'hund am strand' not in left
    assert (
        anna.post('/api/photos/labels/remove', json={'sha256': sha, 'label': 'gibt es nicht'}).json()['labels'] == left
    )
    # Rückgängig is adding it again.
    assert (
        'hund am strand'
        in anna.post('/api/photos/labels', json={'sha256': sha, 'label': 'hund am strand'}).json()['labels']
    )
    assert (home / 'Bilder' / 'rot1.jpg').read_bytes() == original
    # „Suchindex löschen“ takes what was read from the files, not what the person wrote.
    anna.post('/api/photos/index/delete')
    with sessions() as db:
        assert db.execute(select(PhotoLabel)).scalars().first() is not None


def test_a_label_is_part_of_the_sentence_search_and_leads_the_result(store, owner_from_header):
    shas = _red_pair_and_others(store)
    anna, _ = _client(store)
    before = anna.post('/api/photos/search', json={'text': 'wiese'}).json()
    assert [item['name'] for item in before['items']] == []  # nobody here is green
    anna.post('/api/photos/labels', json={'sha256': shas['blau'], 'label': 'Wiese'})
    after = anna.post('/api/photos/search', json={'text': 'Zeig mir Bilder mit Wiese'}).json()
    assert [(item['name'], item['labels']) for item in after['items']] == [('blau.jpg', ['wiese'])]
    # Without a label the photo is as before, and the labels travel with every item.
    everything = anna.post('/api/photos/search', json={'text': ''}).json()['items']
    assert {item['name']: item['labels'] for item in everything} == {
        'blau.jpg': ['wiese'],
        'rot1.jpg': [],
        'rot2.jpg': [],
    }


def test_labels_rank_in_tiers_next_to_the_model_and_keep_the_without_rules(store, monkeypatch):
    sessions = store[0]
    # Fits to „tomate“: the first two pass the cut-off, the third is far below it; „meer“ only for the last.
    photos = _synthetic(store, monkeypatch, [0.9, 0.895, 0.5, 0.9], blue=[-0.2, -0.2, -0.2, -0.2])
    with sessions() as db:
        assert [item['sha256'] for item in search.search(db, 'anna', 'tomate')['items']] == [
            photos[0].sha256,
            photos[3].sha256,
            photos[1].sha256,
        ]
        # A word the sentence shares with a label only moves a photo up by a little …
        photos[1].labels = ('rote tomate',)
        order = [item['sha256'] for item in search.search(db, 'anna', 'tomate')['items']]
        assert order == [photos[1].sha256, photos[0].sha256, photos[3].sha256]
        # … and never lets one in that the model finds far off.
        photos[2].labels = ('tomatensuppe', 'rote tomate')
        assert photos[2].sha256 not in {item['sha256'] for item in search.search(db, 'anna', 'tomate')['items']}
        # A label that is exactly the motif lets it in, in front of all, with the model's own score unchanged.
        photos[2].labels = ('tomate',)
        found = search.search(db, 'anna', 'tomate')
        assert found['items'][0]['sha256'] == photos[2].sha256 and found['items'][0]['score'] < 0.9
        assert found['total'] == 4
        # „ohne …“ believes a label for certain, and a label in front of the sentence does not outrank it.
        photos[0].labels = ('meer',)
        without = search.search(db, 'anna', 'tomate ohne meer')
        assert photos[0].sha256 not in {item['sha256'] for item in without['items']}
        assert without['negation']['excluded'] == 1 and without['negation']['unclear'] == 0
        photos[0].labels = ('tomate', 'meer')
        assert photos[0].sha256 not in {i['sha256'] for i in search.search(db, 'anna', 'tomate ohne meer')['items']}
        assert photos[0].sha256 not in {i['sha256'] for i in search.search(db, 'anna', 'ohne meer')['items']}


def test_the_description_and_file_name_of_a_picture_move_it_up_and_its_tags_count_as_labels(store, monkeypatch):
    sessions = store[0]
    photos = _synthetic(store, monkeypatch, [0.9, 0.895, 0.5])
    photos[1].description = 'Eine rote Tomate auf dem Tisch'
    photos[2].name = 'Ernte/tomate.jpg'
    photos[2].tags = ('tomate',)
    with sessions() as db:
        order = [item['sha256'] for item in search.search(db, 'anna', 'tomate')['items']]
        assert order == [photos[2].sha256, photos[1].sha256, photos[0].sha256]  # tag: exact; description: a little
        photos[2].tags = ()
        order = [item['sha256'] for item in search.search(db, 'anna', 'tomate')['items']]
        assert order == [photos[1].sha256, photos[0].sha256]  # name and description never let a far-off photo in


def test_exact_matches_are_marked_and_exact_only_drops_visual_guesses(store, monkeypatch):
    sessions = store[0]
    photos = _synthetic(store, monkeypatch, [0.9, 0.895, 0.5])
    photos[2].labels = ('tomate',)
    with sessions() as db:
        mixed = search.search(db, 'anna', 'tomate')
        assert mixed['exact_count'] == 1
        assert [(item['sha256'], item['match']) for item in mixed['items']] == [
            (photos[2].sha256, 'exact'),
            (photos[0].sha256, 'visual'),
            (photos[1].sha256, 'visual'),
        ]
        only = search.search(db, 'anna', 'tomate', exact_only=True)
        assert only['exact_count'] == 1 and only['total'] == 1
        assert [(item['sha256'], item['match']) for item in only['items']] == [(photos[2].sha256, 'exact')]
