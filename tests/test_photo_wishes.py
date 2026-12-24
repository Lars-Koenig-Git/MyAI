"""Fotosuche, Foto B: gallery pictures are prepared at once, colours, „ohne …“ and what the sentence asks for.

Uses the small colour model of test_photo_search.py; test_real_model_* needs the real SigLIP 2 files.
"""

import hashlib
import io
import os
import threading
import time

from PIL import Image
import pytest
from sqlalchemy import select

from test_photo_search import COLOURS, _add, _jpeg, _run_until_idle, store  # noqa: F401 - the fixture
from myai.base.database import GalleryImage, PhotoColours, PhotoFile, PhotoVector
from myai.photos import colours, index, model, search, wording


@pytest.fixture
def gallery(store, monkeypatch, tmp_path):  # noqa: F811
    """add(name, colour) puts a picture into the Galerie like an upload does; returns its id."""
    from myai.api.gallery import gallery_routes

    sessions, _, _ = store
    folder = tmp_path / 'generated_images'
    folder.mkdir()
    monkeypatch.setattr(gallery_routes, 'GALLERY_IMAGE_DIR', folder)

    def add(name, colour='rot', *, data=None, owner='anna'):
        if data is None:
            stream = io.BytesIO()
            size = (20 + len(list(folder.iterdir())), 20)
            Image.new('RGB', size, COLOURS[colour]).save(stream, 'PNG' if name.endswith('.png') else 'JPEG')
            data = stream.getvalue()
        from myai.base.atomic_io import atomic_write_bytes

        atomic_write_bytes(folder / name, data)
        with sessions.begin() as db:
            db.add(
                GalleryImage(
                    id=name,
                    filename=name,
                    owner=owner,
                    file_hash=hashlib.sha256(data).hexdigest(),
                    is_active=True,
                )
            )
        return f'g:{name}'

    return add


def _found(sessions, text, owner='anna'):
    with sessions() as db:
        return [item['key'] for item in search.search(db, owner, text)['items']]


def _status(sessions, owner='anna'):
    with sessions() as db:
        return index.status(db, owner)


def test_an_uploaded_picture_is_found_within_seconds_without_anyone_waking_the_worker(store, gallery, monkeypatch):  # noqa: F811
    sessions, _, _ = store
    worker = index.Worker()
    monkeypatch.setattr(index, 'worker', worker)
    worker.start()
    try:
        # Both threads found nothing to do and sleep for up to a minute.
        deadline = time.monotonic() + 5
        while any(wake.is_set() for wake in worker._wake.values()) and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        before = _status(sessions)['version']
        started = time.monotonic()
        key = gallery('neu.png', 'rot')
        while not (found := _found(sessions, 'tomate')) and time.monotonic() - started < 10:
            time.sleep(0.05)
        assert found == [key] and time.monotonic() - started < 10
        # The open search sees by the version that it has to look again.
        assert _status(sessions)['version'] != before
    finally:
        worker.stop(timeout=10)


@pytest.mark.skipif(not hasattr(os, 'setpriority'), reason='Linux')
def test_few_pictures_run_at_normal_priority_and_many_at_low(store, gallery, monkeypatch):  # noqa: F811
    sessions, home, colour_model = store
    seen, original = [], colour_model.images

    def images(pictures, pool=None):
        name = threading.current_thread().name
        in_pool = pool.submit(lambda: os.getpriority(os.PRIO_PROCESS, threading.get_native_id())).result()
        seen.append((name, os.getpriority(os.PRIO_PROCESS, threading.get_native_id()), in_pool))
        return original(pictures)

    monkeypatch.setattr(colour_model, 'images', images)
    monkeypatch.setattr(index, 'FEW', 10)
    for number in range(25):
        _jpeg(home / 'Bilder' / f'{number}.jpg', 'rot', size=(30 + number, 30))
    _add(sessions, 'anna', home / 'Bilder')
    gallery('neu.png', 'blau')
    normal = os.getpriority(os.PRIO_PROCESS, threading.get_native_id())
    worker = index.Worker()
    worker.start()
    try:
        deadline = time.monotonic() + 30
        while _status(sessions)['prepared'] < 26 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _status(sessions)['prepared'] == 26
    finally:
        worker.stop(timeout=10)
    lanes = {name.rsplit('-', 1)[-1]: (own, pool) for name, own, pool in seen}
    # 25 folder photos are many: low priority; the last ten and the gallery picture are few.
    assert lanes == {'few': (normal, normal), 'many': (19, 19)}


def test_a_new_gallery_picture_comes_before_a_whole_folder(store, gallery, monkeypatch):  # noqa: F811
    sessions, home, _ = store
    monkeypatch.setattr(index, 'FEW', 2)
    for number in range(20):
        _jpeg(home / 'Bilder' / f'{number}.jpg', 'blau', size=(30 + number, 30))
    _add(sessions, 'anna', home / 'Bilder')
    worker = index.Worker()
    assert worker.step('many') is False  # a folder just chosen is looked through by the quick thread
    assert worker.step('few') is True
    assert worker.step('few') is False and worker._wake['many'].is_set()
    assert worker.step('many') is True
    key = gallery('neu.png', 'rot')
    assert worker.step('many') is True and _found(sessions, 'tomate') == []
    assert worker.step('few') is True and _found(sessions, 'tomate') == [key]
    # The same photos are not read by both threads at once.
    rows = worker._take(worker._waiting_files, 'anna', model.model_id(), None)
    again = worker._take(worker._waiting_files, 'anna', model.model_id(), None)
    assert rows and not {row[0] for row in rows} & {row[0] for row in again}


def test_pictures_that_cannot_be_read_do_not_count_as_waiting_and_block_nothing(store, gallery):  # noqa: F811
    sessions, _, _ = store
    for number in range(12):
        gallery(f'film{number}.mp4', data=b'\0\0\0\x18ftypmp42' + bytes([number]))
    for number in range(12):
        # A HEIC sent in the chat is stored under the name .png.
        gallery(f'kaputt{number}.png', data=b'\0\0\0\x18ftypheic' + bytes([number]))
    key = gallery('neu.png', 'rot')
    assert _status(sessions)['waiting'] == 13  # not yet known which of them are broken
    _run_until_idle()
    state = _status(sessions)
    assert (state['photos'], state['prepared'], state['waiting']) == (1, 1, 0)
    with sessions() as db:
        result = search.search(db, 'anna', 'wiese')
        assert result['items'] == [] and result['waiting'] == 0
        assert [item['key'] for item in search.search(db, 'anna', '')['items']] == [key]


def _due_now(monkeypatch):
    """Photos put off for later are tried again at the next step."""
    monkeypatch.setattr(index, 'TRY_AGAIN_SECONDS', (0,))
    for waiting in index._put_off.values():
        for key, (tries, _) in waiting.items():
            waiting[key] = (tries, 0)


def _states(sessions):
    with sessions() as db:
        return dict(db.execute(select(PhotoFile.relpath, PhotoFile.state)).all())


@pytest.mark.parametrize('problem', [MemoryError, PermissionError, OSError])
def test_a_folder_photo_that_cannot_be_read_just_now_is_tried_again_and_stops_no_other(store, monkeypatch, problem):  # noqa: F811
    sessions, home, _ = store
    _jpeg(home / 'Bilder' / 'a.jpg', 'rot')
    _jpeg(home / 'Bilder' / 'b.jpg', 'blau')
    original = index.files.read_bytes

    def read_bytes(path, *limit):
        if path.name == 'a.jpg':
            raise problem
        return original(path, *limit)

    monkeypatch.setattr(index.files, 'read_bytes', read_bytes)
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    assert _states(sessions) == {'a.jpg': 'new', 'b.jpg': 'ok'}
    assert _status(sessions)['waiting'] == 1 and 0 < index._next_try(60) <= 5
    # Three tries in vain: no longer „wird vorbereitet“ …
    for _ in range(2):
        for key in list(index._put_off['anna']):
            index._try_later('anna', key)
    assert _status(sessions)['waiting'] == 0
    # … but found as soon as it can be read again.
    monkeypatch.setattr(index.files, 'read_bytes', original)
    _due_now(monkeypatch)
    _run_until_idle()
    assert _states(sessions) == {'a.jpg': 'ok', 'b.jpg': 'ok'} and len(_found(sessions, 'tomate')) == 1
    assert index.out_of_reach('anna') == set()


def test_photos_on_an_unplugged_drive_stay_searchable_and_get_their_colours_later(store, monkeypatch):  # noqa: F811
    """After the update every photo is read once more for its colours; the drive may not be plugged in then."""
    sessions, home, _ = store
    for number in range(20):
        _jpeg(home / 'Platte' / f'{number}.jpg', 'rot', size=(30 + number, 30))
    _jpeg(home / 'Bilder' / 'hier.jpg', 'rot', size=(99, 30))
    _add(sessions, 'anna', home / 'Bilder')
    with sessions.begin() as db:
        index.add_folder(db, 'anna', str(home / 'Platte'))
    _run_until_idle()
    with sessions.begin() as db:
        db.execute(PhotoColours.__table__.delete())
    index._bump('anna')
    (home / 'Platte').rename(home / 'abgezogen')
    calls, original = [], index.files.read_bytes
    monkeypatch.setattr(
        index.files, 'read_bytes', lambda path, *limit: calls.append(path.name) or original(path, *limit)
    )
    _run_until_idle()
    # The other folder goes on; nothing of the missing one was even tried.
    assert calls == ['hier.jpg'] and set(_states(sessions).values()) == {'ok'}
    assert len(_found(sessions, 'tomate')) == 21 and len(_found(sessions, 'rot')) == 1
    with sessions() as db:
        assert search.search(db, 'anna', 'rot')['waiting'] == 0 and index.status(db, 'anna')['waiting'] == 0
    (home / 'abgezogen').rename(home / 'Platte')
    _run_until_idle()
    assert len(_found(sessions, 'rot')) == 21

    # The drive is pulled out in the middle of it.
    with sessions.begin() as db:
        db.execute(PhotoColours.__table__.delete())
    worker = index.Worker()
    rows = worker._take(worker._waiting_files, 'anna', model.model_id(), None)
    (home / 'Platte').rename(home / 'abgezogen')
    index.process_files('anna', rows, model.encoder(), model.model_id())
    assert set(_states(sessions).values()) == {'ok'}


def test_photos_once_taken_for_unreadable_come_back_with_the_next_look(store):  # noqa: F811
    sessions, home, _ = store
    _jpeg(home / 'Bilder' / 'a.jpg', 'rot')
    (home / 'Bilder' / 'kaputt.jpg').write_bytes(b'\xff\xd8\xff' + b'\0' * 200)
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    with sessions.begin() as db:
        db.execute(PhotoFile.__table__.update().values(state='unreadable'))
    for _ in range(2):
        with sessions.begin() as db:
            db.execute(index.PhotoIndexState.__table__.update().values(scanned_at=None))
        _run_until_idle()
        assert _states(sessions) == {'a.jpg': 'ok', 'kaputt.jpg': 'unreadable'}
    # The broken one was read once more, not at every look.
    assert len(index._second_chance) == 2


def test_a_gallery_picture_whose_file_comes_late_is_not_hidden(store, gallery, monkeypatch, tmp_path):  # noqa: F811
    sessions, _, _ = store
    key = gallery('spaet.png', 'rot')
    file = tmp_path / 'generated_images' / 'spaet.png'
    data = file.read_bytes()
    file.unlink()
    _run_until_idle()
    assert _found(sessions, '') == [key] and _found(sessions, 'tomate') == []
    file.write_bytes(data)
    _due_now(monkeypatch)
    _run_until_idle()
    assert _found(sessions, 'tomate') == [key]

    # Two rows with the same content, the file of the newer one is missing: the other one is found.
    with sessions.begin() as db:
        db.execute(PhotoVector.__table__.delete())
        row = db.execute(select(GalleryImage)).scalar_one()
        db.add(GalleryImage(id='doppelt', filename='weg.png', owner='anna', file_hash=row.file_hash, is_active=True))
    index._bump('anna')
    _run_until_idle()
    assert len(_found(sessions, 'tomate')) == 1 and _status(sessions)['waiting'] == 0


@pytest.mark.parametrize('paused', [False, True])
def test_a_deleted_gallery_picture_leaves_nothing_in_the_index(store, gallery, paused):  # noqa: F811
    sessions, _, _ = store
    gone = gallery('weg.png', 'rot')
    gallery('bleibt.png', 'blau')
    _run_until_idle()
    with sessions.begin() as db:
        index.set_paused(db, 'anna', paused)
    assert _found(sessions, 'tomate') == [gone]
    with sessions.begin() as db:
        db.get(GalleryImage, 'weg.png').is_active = False
    _run_until_idle()
    with sessions() as db:
        kept_hash = db.get(GalleryImage, 'bleibt.png').file_hash
        assert db.execute(select(PhotoVector.sha256)).scalars().all() == [kept_hash]
        assert db.execute(select(PhotoColours.sha256)).scalars().all() == [kept_hash]
    with sessions.begin() as db:
        db.delete(db.get(GalleryImage, 'bleibt.png'))
    _run_until_idle()
    with sessions() as db:
        assert db.execute(select(PhotoVector)).first() is None and _found(sessions, '') == []
    # Leftovers of an earlier run go when MyAI starts.
    with sessions.begin() as db:
        db.add(PhotoColours(owner='anna', sha256='0' * 64, version=1, shares=bytes(colours.LENGTH)))
    worker = index.Worker()
    worker.start()
    worker.stop(timeout=10)
    index.Worker().step()
    with sessions() as db:
        assert db.execute(select(PhotoColours)).first() is None


@pytest.mark.parametrize('meanwhile', ['deleted', 'deleted and resumed', 'paused', 'picture deleted'])
def test_a_batch_stores_nothing_the_person_deleted_meanwhile(store, gallery, monkeypatch, meanwhile):  # noqa: F811
    sessions, home, colour_model = store
    gallery('neu.png', 'rot')
    original = colour_model.images

    def images(pictures, pool=None):
        with sessions.begin() as db:
            if meanwhile == 'paused':
                index.set_paused(db, 'anna', True)
            elif meanwhile == 'picture deleted':
                db.get(GalleryImage, 'neu.png').is_active = False
            else:
                index.delete_index(db, 'anna')
        if meanwhile == 'deleted and resumed':
            with sessions.begin() as db:
                index.set_paused(db, 'anna', False)
        return original(pictures)

    monkeypatch.setattr(colour_model, 'images', images)
    assert index.Worker().step() is True
    with sessions() as db:
        assert db.execute(select(PhotoVector)).first() is None and db.execute(select(PhotoColours)).first() is None


def test_both_threads_may_store_the_same_photo(store):  # noqa: F811
    import numpy as np

    sessions, _, _ = store
    vector = np.ones(model.DIMENSION, dtype=np.float32)
    with sessions() as db:
        for _ in range(2):
            index._store(db, 'anna', 'farben:1', [('a' * 64, vector)], [('a' * 64, bytes(colours.LENGTH))])
            db.expire_all()
        assert len(db.execute(select(PhotoVector)).all()) == 1 and len(db.execute(select(PhotoColours)).all()) == 1


def test_the_log_names_no_photo(store, monkeypatch, caplog):  # noqa: F811
    from sqlalchemy.exc import IntegrityError

    worker = index.Worker()

    def step(*_):
        worker.stop()
        raise IntegrityError('INSERT', {'relpath': 'geheim.jpg'}, Exception('geheim.jpg'))

    monkeypatch.setattr(worker, 'step', step)
    worker._run('few')
    assert 'IntegrityError' in caplog.text and 'geheim' not in caplog.text


def test_gallery_pictures_of_a_protected_profile_are_found(store, gallery, monkeypatch, tmp_path):  # noqa: F811
    """In the installed program the Galerie's files are encrypted; the search must read them like the Galerie."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from myai.app import brain_json

    sessions, _, _ = store
    monkeypatch.setattr(brain_json, '_directory', tmp_path)
    monkeypatch.setattr(brain_json, '_codec', AESGCM(bytes(32)))
    key = gallery('geheim.png', 'rot')
    assert (tmp_path / 'generated_images' / 'geheim.png').read_bytes().startswith(brain_json.MAGIC)
    _run_until_idle()
    assert _status(sessions)['waiting'] == 0
    assert _found(sessions, 'tomate') == [key] and _found(sessions, 'rot') == [key]


def test_colours_are_searched_ordered_and_deleted_with_the_index(store, gallery, monkeypatch):  # noqa: F811
    sessions, _, _ = store
    red, green, blue = gallery('rot.png', 'rot'), gallery('gruen.png', 'grün'), gallery('blau.png', 'blau')
    stream = io.BytesIO()
    small = Image.new('RGB', (100, 100), (20, 60, 230))
    small.paste((220, 30, 30), (0, 0, 100, 30))
    small.save(stream, 'PNG')
    mixed = gallery('gemischt.png', data=stream.getvalue())
    _run_until_idle()
    for text in ('rot', 'rote Bilder', 'etwas rotes', 'Zeig mir bitte alle roten Fotos', 'red pictures'):
        assert _found(sessions, text) == [red, mixed], text
    assert _found(sessions, 'grün') == [green]
    assert _found(sessions, 'rot und blau') == [mixed]
    assert set(_found(sessions, 'rote oder blaue bilder')) == {red, blue, mixed}
    assert set(_found(sessions, 'nicht rot')) == {green, blue}
    assert _found(sessions, 'schwarzweiß') == []
    # A motif decides what is found, the colour only what comes first.
    monkeypatch.setattr(search, 'SHOW_GAP', 0.3)
    assert _found(sessions, 'meer') == [blue, mixed]
    monkeypatch.setattr(search, 'COLOUR_LIFT', 1)
    assert _found(sessions, 'rotes wasser') == [mixed, blue]
    with sessions.begin() as db:
        index.delete_index(db, 'anna')
    with sessions() as db:
        assert db.execute(select(PhotoColours)).first() is None


def test_photos_prepared_before_colours_existed_get_them_without_the_model(store, gallery):  # noqa: F811
    sessions, _, colour_model = store
    key = gallery('rot.png', 'rot')
    _run_until_idle()
    with sessions.begin() as db:
        db.execute(PhotoColours.__table__.delete())
    index._bump('anna')
    with sessions() as db:
        result = search.search(db, 'anna', 'rot')
        # Honest: one photo is not looked at yet; the motif is found all the same.
        assert result['items'] == [] and result['waiting'] == 1
        assert [i['key'] for i in search.search(db, 'anna', 'tomate')['items']] == [key]
    assert _status(sessions)['waiting'] == 0
    calls = colour_model.image_calls
    _run_until_idle()
    assert _found(sessions, 'rot') == [key] and colour_model.image_calls == calls
    # A new way of measuring (VERSION) measures every photo again.
    with sessions.begin() as db:
        db.execute(PhotoColours.__table__.update().values(version=colours.VERSION - 1))
    index._bump('anna')
    assert _found(sessions, 'rot') == []
    _run_until_idle()
    assert _found(sessions, 'rot') == [key]


def test_colours_of_photos_that_are_gone_go_too_and_stay_the_owners(store):  # noqa: F811
    sessions, home, _ = store
    _jpeg(home / 'Bilder' / 'a.jpg', 'rot')
    folder = _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    assert len(_found(sessions, 'rot')) == 1 and _found(sessions, 'rot', owner='bert') == []
    with sessions.begin() as db:
        index.remove_folder(db, 'anna', folder)
    with sessions() as db:
        assert db.execute(select(PhotoColours)).first() is None and db.execute(select(PhotoVector)).first() is None


def test_unwanted_motifs_drop_out_of_searches_and_albums(store, gallery):  # noqa: F811
    from myai.base.database import PhotoAlbum

    sessions, _, _ = store
    red, green, blue = gallery('rot.png', 'rot'), gallery('gruen.png', 'grün'), gallery('blau.png', 'blau')
    _run_until_idle()
    assert set(_found(sessions, 'ohne tomate')) == {green, blue}
    assert set(_found(sessions, 'Fotos, auf denen keine Tomate und keine Wiese zu sehen sind')) == {blue}
    assert _found(sessions, 'tomate aber ohne wiese') == [red]
    assert _found(sessions, 'tomate ohne tomate') == []
    with sessions.begin() as db:
        db.add(PhotoAlbum(id='album', owner='anna', name='Ohne Rot', query='nicht rot'))
    with sessions() as db:
        assert {item['key'] for item in search.album_items(db, 'anna', 'album')} == {green, blue}


WISHES = {
    'natur': dict(motif='natur'),
    'natur aber ohne menschen': dict(motif='natur', without=('menschen',)),
    'Bilder mit Menschen': dict(motif='menschen'),
    'Zeig mir bitte alle Fotos von meinem Hund': dict(motif='hund'),
    'hund nicht am strand': dict(motif='hund', without=('strand',)),
    'berge, kein schnee': dict(motif='berge', without=('schnee',)),
    'natur ohne menschen, hunde und autos': dict(motif='natur', without=('menschen', 'hunde', 'autos')),
    'keine menschen, aber hunde': dict(motif='hunde', without=('menschen',)),
    'Wald ohne Menschen und mit Hund': dict(motif='wald mit hund', without=('menschen',)),
    'Fotos, auf denen keine Menschen zu sehen sind': dict(without=('menschen',)),
    'menschenleerer Strand': dict(motif='strand', without=('menschen',)),
    'dog not on the beach': dict(motif='dog', without=('beach',)),
    'strand ohne ende': dict(motif='strand ohne ende'),
    'nicht nur berge': dict(motif='nicht nur berge'),
    'nicht': dict(motif='nicht'),
    'rot': dict(colours=('rot',)),
    'blaue Bilder': dict(colours=('blau',)),
    'bläulich': dict(colours=('blau',)),
    'blau-weiß': dict(colours=('blau', 'weiß')),
    'schwarz-weiße Fotos': dict(colours=('schwarzweiß',)),
    'Schwarz weiß': dict(colours=('schwarzweiß',)),
    'black and white photos': dict(colours=('schwarzweiß',)),
    'schwarz-weiße Katze': dict(motif='katze', colours=('schwarz', 'weiß')),
    'rotes Auto': dict(motif='auto', spoken='rotes auto', colours=('rot',)),
    'auto, nicht rot': dict(motif='auto', without_colours=('rot',)),
    'Rotwein': dict(motif='rotwein'),
    'Grünkohl': dict(motif='grünkohl'),
    'Goldener Retriever': dict(motif='goldener retriever'),
    'Rotes Kreuz': dict(motif='rotes kreuz'),
    'grüner Tee': dict(motif='grüner tee'),
    'Orangen': dict(motif='orangen'),
    'schwarze Menschen': dict(motif='schwarze menschen'),
    'Schwarzwald': dict(motif='schwarzwald'),
    'Bild an der Wand': dict(motif='bild an der wand'),
    'fotos am strand': dict(motif='am strand'),
    'bilder ohne menschen am strand': dict(motif='am strand', without=('menschen',)),
    'fotos ohne personen in den bergen': dict(motif='in den bergen', without=('personen',)),
    'strand ohne menschen im winter': dict(motif='strand im winter', without=('menschen',)),
    'bilder ohne autos und menschen am strand': dict(motif='am strand', without=('autos', 'menschen')),
    'keine menschen am strand': dict(motif='am strand', without=('menschen',)),
    'keine menschen, natur': dict(motif='natur', without=('menschen',)),
    'keine menschen, hunde oder katzen': dict(without=('menschen', 'hunde', 'katzen')),
    'ohne menschen, hunde und katzen': dict(without=('menschen', 'hunde', 'katzen')),
    'fotos, auf denen niemand ist': dict(without=('menschen',)),
    'bilder, auf denen man keine menschen sieht': dict(without=('menschen',)),
    'fotos, auf denen keine menschen im hintergrund sind': dict(without=('menschen',)),
    'natur (ohne menschen)': dict(motif='natur', without=('menschen',)),
    'natur aber es sollen keine menschen drauf sein': dict(motif='natur', without=('menschen',)),
    'natur, aber es dürfen keine menschen drauf sein': dict(motif='natur', without=('menschen',)),
    'natur ganz ohne menschen': dict(motif='natur', without=('menschen',)),
    'natur komplett ohne menschen': dict(motif='natur', without=('menschen',)),
    'kannst du mir bilder von katzen zeigen': dict(motif='katzen'),
    'kannst du mir bilder von katzen raussuchen?': dict(motif='katzen'),
    'ich möchte bilder vom meer sehen': dict(motif='meer'),
    'ich würde gerne bilder vom meer sehen': dict(motif='meer'),
    'ich würde gerne berge ohne schnee sehen': dict(motif='berge', without=('schnee',)),
    'rote oder blaue bilder': dict(colours=('rot', 'blau'), either_colour=True),
    'rote oder blaue autos': dict(motif='autos', colours=('rot', 'blau'), either_colour=True),
    'rot und blau': dict(colours=('rot', 'blau'), either_colour=False),
    'schwarzweißfotos': dict(colours=('schwarzweiß',)),
    'Schwarz-Weiß-Bilder': dict(colours=('schwarzweiß',)),
    'man on a bike': dict(motif='man on a bike'),
    'Bildschirmfotos': dict(screenshots=True),
    'hund ohne screenshots': dict(motif='hund', screenshots=False),
    'alle Bilder': dict(),
    '„“': dict(),
    '': dict(),
}


@pytest.mark.parametrize('text', WISHES)
def test_what_a_sentence_asks_for(text):
    wish = wording.understand(text)
    expected = dict(motif='', colours=(), without=(), without_colours=(), screenshots=None)
    expected.update(WISHES[text])
    expected.setdefault('spoken', expected['motif'])
    assert {name: getattr(wish, name) for name in expected if name != 'spoken'} == {
        name: value for name, value in expected.items() if name != 'spoken'
    }
    if 'spoken' in WISHES[text]:
        assert wish.spoken == expected['spoken']


@pytest.mark.parametrize(
    'word', ['nicht ', 'ohne ', 'zeig mir ', 'bilder mit ', 'rot ', ', ', 'und ', 'aber und ', '  ']
)
def test_endless_sentences_are_understood_quickly(word):
    started = time.monotonic()
    wording.understand(word * (search.MAX_QUERY // len(word)))
    wording.understand(word * (search.MAX_QUERY // len(word)) + 'x')
    assert time.monotonic() - started < 0.5


def test_colours_of_a_picture():
    def shares(colour):
        values = colours.measure(Image.new('RGB', (40, 30), colour))
        assert len(values) == colours.LENGTH
        return {name: value / 255 for name, value in zip((*colours.NAMES, 'stärke'), values) if value > 2}

    for name, colour in {
        'rot': (200, 30, 30),
        'orange': (245, 140, 20),
        'gelb': (250, 220, 40),
        'grün': (40, 150, 50),
        'türkis': (40, 190, 190),
        'blau': (40, 80, 200),
        'lila': (130, 50, 180),
        'rosa': (245, 150, 190),
        'braun': (110, 70, 40),
        'schwarz': (10, 10, 12),
        'grau': (128, 128, 128),
        'weiß': (250, 250, 250),
    }.items():
        assert shares(colour)[name] == 1.0, name
    assert 'stärke' not in shares((128, 128, 128))
    # Skin and sand are no colour anyone searches for.
    assert not set(shares((225, 185, 160))) & {'rot', 'orange', 'gelb', 'rosa'}
    # A one-pixel picture and a very long one are measured too.
    for size in ((1, 1), (2000, 1)):
        assert len(colours.measure(Image.new('RGB', size))) == colours.LENGTH


@pytest.mark.skipif(not model.ready(), reason='SigLIP 2 files not set up (tools/prepare_photo_runtime.py)')
def test_real_model_directions_belong_to_the_model_in_use(monkeypatch):
    import json

    import numpy as np

    stored = json.loads(model.DIRECTIONS.read_text(encoding='utf-8'))
    assert stored['model'] == model.model_id(), 'run tools/photo_eval/directions.py'
    for identity in (stored['model'], 'anderes'):  # of another model they are computed from the words
        monkeypatch.setattr(model, '_directions', {})
        monkeypatch.setattr(model, 'model_id', lambda: identity)
        for name, words in stored['directions'].items():
            assert np.abs(model.direction(name) - model.mean_difference(words)).max() < 1e-3
