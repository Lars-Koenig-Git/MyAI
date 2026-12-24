"""Ablage Teil D: die Bilder der Galerie als echte Dateien im MyAI-Ordner.

``Bilder\\strand.png``, ein Album ist ein Ordner (``Bilder\\Urlaub 2026\\IMG_0412.jpg``). Was die Galerie speichert,
verschiebt oder löscht, folgt nach dem Commit; ein außen geändertes Bild bleibt liegen, ein fehlendes wird nie
gelöscht. Mit „Nur in MyAI“ bleibt alles wie bisher. Nur erfundene Bilder.
"""

import hashlib
from io import BytesIO
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # noqa: F401 - synthetic MyAI environment
from myai.api.gallery import gallery_files, gallery_routes
from myai.app import guard
from myai.base import database
from myai.base.database import Base, GalleryAlbum, GalleryImage, LibraryFile, PhotoFolder, Session
from myai.engine import constants
from myai.library import folders, place, relink, scan, store, uploads
from myai.library.folders import FolderRefused

OWNER = 'anna'


def _png(colour=(200, 40, 40)):
    from PIL import Image

    out = BytesIO()
    Image.new('RGB', (8, 8), colour).save(out, format='PNG')
    return out.getvalue()


@pytest.fixture
def galerie(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}', connect_args={'check_same_thread': False})
    for model in (Session, GalleryAlbum, GalleryImage, LibraryFile, PhotoFolder):
        Base.metadata.tables[model.__tablename__].create(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(database, 'SessionLocal', sessions)
    data = tmp_path / 'data'
    images = data / 'generated_images'
    images.mkdir(parents=True)
    monkeypatch.setattr(constants, 'DATA_DIR', str(data))
    monkeypatch.setattr(folders, 'DATA_DIR', str(data))
    monkeypatch.setattr(gallery_routes, 'GALLERY_IMAGE_DIR', images)
    home = tmp_path / 'home'
    target = home / 'Dokumente' / 'MyAI'
    target.mkdir(parents=True)
    monkeypatch.setattr(folders, 'home', lambda: home.resolve())
    system = tuple(name for name in folders._POSIX_SYSTEM if not str(tmp_path).startswith(name + '/'))
    monkeypatch.setattr(folders, '_POSIX_SYSTEM', system)
    place.forget_cached()
    mark = place.new_mark()
    place.write_mark(target, mark)
    place.save(place.Place(place.FOLDER, target, mark))
    monkeypatch.setitem(uploads._keeper, 'account', lambda: OWNER)
    gallery_files.connect()
    yield sessions, images, target
    store.wait()
    place.forget_cached()
    guard.library_folders()
    engine.dispose()


def _bild(sessions, images, name, data, album=None):
    """Ein Bild, wie die Galerie es speichert: Zeile und eigene Kopie, dann der Commit."""
    filename = f'{uuid.uuid4().hex}.png'
    (images / filename).write_bytes(data)
    ident = str(uuid.uuid4())
    with sessions.begin() as db:
        db.add(GalleryImage(id=ident, filename=filename, prompt=name, model='imported', owner=OWNER, album_id=album,
                            file_hash=hashlib.sha256(data).hexdigest(), file_size=len(data)))  # fmt: skip
    store.wait()
    return ident, filename


def _album(sessions, name):
    ident = str(uuid.uuid4())
    with sessions.begin() as db:
        db.add(GalleryAlbum(id=ident, name=name, owner=OWNER))
    return ident


def test_a_picture_lies_under_bilder_with_its_name_and_is_read_there(galerie):
    sessions, images, target = galerie
    data = _png()
    ident, filename = _bild(sessions, images, 'strand', data)
    datei = target / 'Bilder' / 'strand.png'
    assert datei.read_bytes() == data
    assert not (images / filename).exists()  # MyAIs eigene Kopie geht, die Datei im Ordner ist das Bild
    with sessions() as db:
        row = db.get(GalleryImage, ident)
        assert gallery_files.stored_path(row) == datei and gallery_files.missing(row) is False
    assert gallery_files.located(filename) == datei


def test_an_album_is_a_folder_and_follows_renaming_and_moving(galerie):
    sessions, images, target = galerie
    urlaub = _album(sessions, 'Urlaub 2026')
    ident, _ = _bild(sessions, images, 'IMG_0412.png', _png(), album=urlaub)
    assert (target / 'Bilder' / 'Urlaub 2026' / 'IMG_0412.png').is_file()  # keine zweite Endung

    with sessions.begin() as db:
        db.get(GalleryAlbum, urlaub).name = 'Sommer: Meer'
    store.wait()
    assert not (target / 'Bilder' / 'Urlaub 2026').exists()
    assert (target / 'Bilder' / 'Sommer Meer' / 'IMG_0412.png').is_file()  # „:“ geht nicht in Ordnernamen

    with sessions.begin() as db:
        db.get(GalleryImage, ident).album_id = None
    store.wait()
    assert [path.name for path in (target / 'Bilder').iterdir() if path.is_file()] == ['IMG_0412.png']


def test_deleting_takes_the_file_along_unless_it_was_changed_outside(galerie):
    sessions, images, target = galerie
    eins, _ = _bild(sessions, images, 'eins', _png((1, 2, 3)))
    zwei, _ = _bild(sessions, images, 'zwei', _png((4, 5, 6)))
    (target / 'Bilder' / 'zwei.png').write_bytes(_png((9, 9, 9)))  # außen bearbeitet
    with sessions.begin() as db:
        db.get(GalleryImage, eins).is_active = False
        db.get(GalleryImage, zwei).is_active = False
    store.wait()
    assert not (target / 'Bilder' / 'eins.png').exists()
    assert (target / 'Bilder' / 'zwei.png').read_bytes() == _png((9, 9, 9))  # die Fassung der Person bleibt
    assert store.entry(gallery_files.KIND, eins) is None and store.entry(gallery_files.KIND, zwei) is None


def test_a_picture_gone_from_the_folder_is_missing_and_never_deleted(galerie):
    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'berg', _png())
    (target / 'Bilder' / 'berg.png').unlink()
    with sessions() as db:
        row = db.get(GalleryImage, ident)
        assert gallery_files.missing(row) is True and row.is_active is True


def test_only_in_myai_keeps_the_pictures_in_myai(galerie):
    sessions, images, target = galerie
    place.save(place.Place(place.INTERNAL))
    place.forget_cached()
    data = _png()
    ident, filename = _bild(sessions, images, 'wald', data)
    assert (images / filename).read_bytes() == data and not (target / 'Bilder').exists()
    with sessions() as db:
        row = db.get(GalleryImage, ident)
        assert gallery_files.stored_path(row) == images / filename and gallery_files.missing(row) is False
        # Left out of a backup (Prüfbefund 6): without its own file it is „fehlt“ here too.
        (images / filename).unlink()
        assert gallery_files.missing(row) is True


def test_the_myai_folder_cannot_be_a_photo_folder(galerie):
    _, _, target = galerie
    (target / 'Bilder').mkdir(exist_ok=True)
    with pytest.raises(FolderRefused, match='Seine Bilder zeigt die Galerie schon'):
        folders.pictures(str(target / 'Bilder'))
    with pytest.raises(FolderRefused, match='Seine Bilder zeigt die Galerie schon'):
        folders.pictures(str(target))
    elsewhere = target.parent / 'Urlaub'
    elsewhere.mkdir()
    assert folders.pictures(str(elsewhere)) == elsewhere.resolve()


# ---------------------------------------------------------------- was die Person im Ordner tut (Ablage B)


def _durchsehen(monkeypatch):
    monkeypatch.setattr(scan, 'SETTLING_NS', 0)
    scan.scan()
    store.wait()
    return scan.take(gallery_files.NOTICES)


def _aktiv(sessions):
    with sessions() as db:
        return {row.prompt: row for row in db.query(GalleryImage).filter(GalleryImage.is_active.is_(True))}


def _alben(sessions):
    with sessions() as db:
        return {album.id: album.name for album in db.query(GalleryAlbum)}


def test_a_picture_laid_into_bilder_joins_the_gallery_and_undo_lets_it_be(galerie, monkeypatch):
    sessions, images, target = galerie
    _bild(sessions, images, 'schon da', _png((7, 7, 7)))
    (target / 'Bilder' / 'Urlaub 2026').mkdir(parents=True)
    (target / 'Bilder' / 'Urlaub 2026' / 'IMG_0412.png').write_bytes(_png((10, 20, 30)))
    (target / 'Bilder' / 'möwe.png').write_bytes(_png((30, 20, 10)))
    (target / 'Bilder' / 'liste.txt').write_text('kein Bild')
    (target / 'Bilder' / 'doppelt.png').write_bytes(_png((7, 7, 7)))
    notices = _durchsehen(monkeypatch)
    rows = _aktiv(sessions)
    assert set(rows) == {'schon da', 'IMG_0412', 'möwe'}
    assert _alben(sessions)[rows['IMG_0412'].album_id] == 'Urlaub 2026' and rows['möwe'].album_id is None
    assert store.entry(gallery_files.KIND, rows['IMG_0412'].id)['path'] == 'Bilder/Urlaub 2026/IMG_0412.png'
    assert gallery_files.stored_path(rows['möwe']) == target / 'Bilder' / 'möwe.png'  # die Datei ist das Bild
    texts = [notice['text'] for notice in notices]
    assert '2 neue Bilder in der Galerie.' in texts
    assert '„doppelt.png“ bleibt nur im Ordner. Dasselbe Bild ist schon in der Galerie.' in texts
    assert _durchsehen(monkeypatch) == []  # einmal gesagt, nichts doppelt

    token = next(notice['undo'] for notice in notices if notice['undo'])
    relink.undo(None, OWNER, token)
    assert set(_aktiv(sessions)) == {'schon da'}
    assert (target / 'Bilder' / 'möwe.png').is_file() and (target / 'Bilder' / 'Urlaub 2026' / 'IMG_0412.png').is_file()
    assert _durchsehen(monkeypatch) == [] and set(_aktiv(sessions)) == {'schon da'}  # MyAI lässt sie liegen


def test_a_picture_renamed_or_moved_outside_is_followed_and_the_album_change_undone(galerie, monkeypatch):
    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'strand', _png())
    (target / 'Bilder' / 'Meer').mkdir()
    (target / 'Bilder' / 'strand.png').rename(target / 'Bilder' / 'Meer' / 'Ostsee.png')
    notices = _durchsehen(monkeypatch)
    row = _aktiv(sessions)['Ostsee']
    assert _alben(sessions)[row.album_id] == 'Meer'
    assert [notice['text'] for notice in notices] == ['„strand.png“ heißt jetzt „Ostsee.png“.',
                                                      '„Ostsee.png“ ist jetzt im Album „Meer“.']  # fmt: skip
    assert (target / 'Bilder' / 'Meer' / 'Ostsee.png').is_file()  # MyAI verschiebt nichts zurück

    relink.undo(None, OWNER, notices[1]['undo'])
    store.wait()
    row = _aktiv(sessions)['Ostsee']
    assert row.album_id is None and (target / 'Bilder' / 'Ostsee.png').is_file()
    assert store.entry(gallery_files.KIND, ident)['path'] == 'Bilder/Ostsee.png'


def test_a_picture_changed_outside_is_shown_as_it_is_now(galerie, monkeypatch):
    from PIL import Image

    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'turm', _png())
    out = BytesIO()
    Image.new('RGB', (16, 4), (0, 0, 255)).save(out, format='PNG')
    (target / 'Bilder' / 'turm.png').write_bytes(out.getvalue())
    notices = _durchsehen(monkeypatch)
    assert [notice['text'] for notice in notices] == ['„turm.png“ wurde geändert.']
    row = _aktiv(sessions)['turm']
    assert (row.file_hash, row.width, row.height) == (hashlib.sha256(out.getvalue()).hexdigest(), 16, 4)
    known = store.entry(gallery_files.KIND, ident)
    assert known['state'] == store.DA and known['sha256'] == row.file_hash


def test_renaming_in_the_gallery_renames_the_file(galerie):
    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'alt', _png())
    with sessions.begin() as db:
        db.get(GalleryImage, ident).prompt = 'Neuer Name'
    store.wait()
    assert not (target / 'Bilder' / 'alt.png').exists() and (target / 'Bilder' / 'Neuer Name.png').is_file()


def test_a_missing_picture_is_assigned_where_it_lies_now(galerie, monkeypatch):
    sessions, images, target = galerie
    data = _png((5, 6, 7))
    ident, _ = _bild(sessions, images, 'see', data)
    weg = target.parent / 'see.png'
    (target / 'Bilder' / 'see.png').rename(weg)
    _durchsehen(monkeypatch)
    assert store.entry(gallery_files.KIND, ident)['state'] == store.FEHLT
    (target / 'Bilder' / 'Berge').mkdir()
    weg.rename(target / 'Bilder' / 'Berge' / 'see.png')  # wieder hineingelegt, noch vor dem nächsten Durchsehen
    assert relink.missing(ident, gallery_files.KIND)['found'][0]['path'] == 'Bilder/Berge/see.png'
    relink.assign(None, OWNER, ident, 'Bilder/Berge/see.png', gallery_files.KIND)
    row = _aktiv(sessions)['see']
    assert _alben(sessions)[row.album_id] == 'Berge' and gallery_files.missing(row) is False


def test_opening_the_gallery_looks_at_the_folder_and_says_what_came(galerie, monkeypatch):
    sessions, images, target = galerie
    _bild(sessions, images, 'da', _png((1, 1, 1)))
    monkeypatch.setattr(scan, 'SETTLING_NS', 0)
    (target / 'Bilder' / 'Ferien').mkdir()
    (target / 'Bilder' / 'Ferien' / 'Möwe.png').write_bytes(_png((60, 70, 80)))
    notices = gallery_files.look(None)
    store.wait()
    notices += gallery_files.look(None)
    assert [notice['text'] for notice in notices] == ['„Möwe.png“ ist jetzt in der Galerie.']
    assert 'Möwe' in _aktiv(sessions)


def _neue_fassung(sessions, images, ident, data):
    """Wie der Geräteabgleich ein am anderen PC geändertes Bild bringt: neue Datei in MyAI, neue Prüfsumme."""
    filename = f'{uuid.uuid4().hex}.png'
    (images / filename).write_bytes(data)
    with sessions.begin() as db:
        row = db.get(GalleryImage, ident)
        row.filename, row.file_hash, row.file_size = filename, hashlib.sha256(data).hexdigest(), len(data)
    store.wait()


def test_a_newer_version_from_another_device_takes_the_same_file_without_a_2(galerie):
    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'hafen', _png((1, 1, 1)))
    neu = _png((2, 2, 2))
    _neue_fassung(sessions, images, ident, neu)
    assert sorted(path.name for path in (target / 'Bilder').iterdir()) == ['hafen.png']
    assert (target / 'Bilder' / 'hafen.png').read_bytes() == neu
    known = store.entry(gallery_files.KIND, ident)
    assert known['state'] == store.DA and known['sha256'] == hashlib.sha256(neu).hexdigest()
    texts = [notice['text'] for notice in scan.take(gallery_files.NOTICES)]
    assert texts == ['„hafen.png“ kam in einer neueren Fassung von deinem anderen Gerät.']


def test_a_newer_version_never_writes_over_what_the_person_changed_here(galerie):
    sessions, images, target = galerie
    ident, _ = _bild(sessions, images, 'hafen', _png((1, 1, 1)))
    eigene = _png((9, 9, 9))
    (target / 'Bilder' / 'hafen.png').write_bytes(eigene)  # hier außen bearbeitet
    neu = _png((2, 2, 2))
    _neue_fassung(sessions, images, ident, neu)
    assert (target / 'Bilder' / 'hafen.png').read_bytes() == eigene
    assert (target / 'Bilder' / 'hafen (2).png').read_bytes() == neu
    assert store.entry(gallery_files.KIND, ident)['path'] == 'Bilder/hafen (2).png'
    [text] = [notice['text'] for notice in scan.take(gallery_files.NOTICES)]
    assert 'Weil du die Datei hier geändert hast, liegt die neue daneben: „hafen (2).png“.' in text
