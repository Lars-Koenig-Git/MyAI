"""Fotosuche, Texterkennung (myai.photos.ocr): text on screenshots and documents, stored apart from the labels.

The real engine (RapidOCR) is replaced by a reader that knows its pictures by size; everything else runs through
MyAI's own functions on synthetic pictures, with the small colour model of test_photo_search.py.
"""

import hashlib
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest
from sqlalchemy import select

from test_photo_search import _add, _jpeg, _run_until_idle, store  # noqa: F401 - the fixture
from myai.base.database import PhotoLabel, PhotoText
from myai.photos import index, labels, ocr, search

INVOICE = 'Rechnung Nr. RE-2026-042 Betrag 49,90 EUR'
ERROR = 'Fehler:\nERR_CONNECTION_REFUSED   beim Laden der Seite'
REMINDER = 'Mahnung zur Rechnung RE-2026-042'


class Reader:
    """Stands in for RapidOCR: the lines of a picture are known by its size; a size in ``broken`` fails."""

    def __init__(self, texts, broken=()):
        self.texts, self.broken, self.calls = texts, set(broken), 0

    def lines(self, picture):
        self.calls += 1
        if picture.size in self.broken:
            raise ValueError('kaputt')
        return self.texts.get(picture.size, [])


def _png(size=(40, 30)):
    stream = io.BytesIO()
    Image.new('RGB', size, 'white').save(stream, 'PNG')
    return stream.getvalue()


def _setup(store, monkeypatch, texts, *, ready=True, broken=()):  # noqa: F811
    """Three red photos of different sizes; their text is what ``texts`` says. Returns (sessions, shas, reader)."""
    sessions, home, _ = store
    reader = Reader(texts, broken)
    monkeypatch.setattr(ocr, 'available', lambda: {'ready': ready, 'engine': ocr.ENGINE, 'reason': ''})
    monkeypatch.setattr(ocr, 'engine', lambda: reader)
    for number, name in enumerate(('rechnung', 'fehler', 'mahnung', 'leer')):
        _jpeg(home / 'Bilder' / f'{name}.jpg', 'rot', size=(64 + number, 48))
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    return sessions, reader


def _shas(sessions):
    from myai.base.database import PhotoFile

    with sessions() as db:
        return {
            row.relpath.split('.')[0]: row.sha256
            for row in db.execute(select(PhotoFile.relpath, PhotoFile.sha256)).all()
        }


TEXTS = {(64, 48): [INVOICE], (65, 48): [ERROR], (66, 48): [REMINDER]}


def _names(db, text, owner='anna'):
    return [item['name'].split('.')[0] for item in search.search(db, owner, text)['items']]


# ---- setup is reported honestly ----


def test_available_reports_what_is_missing(monkeypatch, tmp_path):
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    package = tmp_path / 'rapidocr_onnxruntime'
    (package / 'models').mkdir(parents=True)

    def spec_of(missing):
        def find_spec(name):
            return None if name in missing else SimpleNamespace(origin=str(package / '__init__.py'))

        return SimpleNamespace(util=SimpleNamespace(find_spec=find_spec))

    monkeypatch.setattr(ocr, 'importlib', spec_of({'rapidocr_onnxruntime'}))
    status = ocr.available()
    assert status['ready'] is False and status['engine'] == ocr.ENGINE
    assert 'rapidocr_onnxruntime' in status['reason'] and not ocr.ready()
    with pytest.raises(ocr.OcrMissing):
        ocr.engine()
    with pytest.raises(ocr.OcrMissing):
        ocr.extract_text(_png())

    monkeypatch.setattr(ocr, 'importlib', spec_of(set()))
    assert ocr.available()['ready'] is False and 'Modelldateien' in ocr.available()['reason']
    for name in ocr._MODELS:
        (package / 'models' / name).write_bytes(b'x')
    assert ocr.available() == {'ready': True, 'engine': ocr.ENGINE, 'reason': ''}

    # The package was removed, but its folder stays because of the text reader in it.
    leftover = SimpleNamespace(util=SimpleNamespace(find_spec=lambda name: SimpleNamespace(origin=None)))
    monkeypatch.setattr(ocr, 'importlib', leftover)
    assert 'rapidocr_onnxruntime' in ocr.available()['reason']

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert ocr.available()['ready'] is False


def test_the_real_engine_is_not_started_when_it_is_not_set_up(monkeypatch):
    monkeypatch.setattr(ocr, 'available', lambda: {'ready': False, 'engine': ocr.ENGINE, 'reason': 'fehlt'})
    monkeypatch.setattr(ocr, '_engine', None)
    with pytest.raises(ocr.OcrMissing, match='fehlt'):
        ocr.engine()


# ---- setting it up (tools/prepare_photo_ocr.py) ----


def _script():
    spec = importlib.util.spec_from_file_location(
        'prepare_photo_ocr', Path(__file__).resolve().parents[1] / 'tools/prepare_photo_ocr.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _nothing_installed(monkeypatch, script, key=('linux', 'x86_64', (3, 13))):
    """A PC of the given kind without the packages; any attempt to start pip fails the test."""
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    monkeypatch.setattr(
        script, 'sys', SimpleNamespace(platform=key[0], version_info=key[2], prefix='v', base_prefix='s')
    )
    monkeypatch.setattr(script.platform, 'machine', lambda: key[1])
    monkeypatch.setattr(script, 'installed', lambda name: None)
    monkeypatch.setattr(script, 'model_directory', lambda: None)

    def no_pip(*args, **kwargs):
        raise AssertionError('nothing may be installed here')

    monkeypatch.setattr(script.subprocess, 'run', no_pip)


def test_the_setup_pins_the_model_files_the_app_looks_for():
    script = _script()
    assert tuple(script.MODELS) == ocr._MODELS
    for name, _, files in (*script.PACKAGES, script.LATIN):
        assert set(files) == set(script.PLATFORMS.values()), name
        assert all(len(sha256) == 64 and 0 < download <= unpacked for download, unpacked, sha256 in files.values())


@pytest.mark.parametrize(
    ('key', 'android', 'words'),
    [
        (('linux', 'x86_64', (3, 13)), True, 'nur auf dem PC'),
        (('android', 'aarch64', (3, 13)), False, 'nur auf dem PC'),
        (('darwin', 'arm64', (3, 13)), False, 'Geprüft sind nur'),
        (('linux', 'x86_64', (3, 12)), False, 'Geprüft sind nur'),
    ],
)
def test_the_setup_refuses_the_phone_and_unknown_systems(monkeypatch, key, android, words):
    script = _script()
    _nothing_installed(monkeypatch, script, key)
    if android:
        monkeypatch.setenv('MYAI_RUNTIME', 'android')
    for argv in (['--check'], ['--install']):
        with pytest.raises(SystemExit, match=words):
            script.main(argv)


def test_checking_shows_the_sizes_and_installs_nothing(monkeypatch, capsys):
    script = _script()
    _nothing_installed(monkeypatch, script)
    with pytest.raises(SystemExit, match='Nicht eingerichtet'):
        script.main([])
    shown = capsys.readouterr().out
    assert 'rapidocr_onnxruntime 1.2.3' in shown and 'opencv-python-headless' in shown
    assert 'zusammen: Download 81.0 MB (81,036,097 Byte), entpackt 193.2 MB' in shown


def test_installing_takes_only_the_pinned_wheels_and_needs_room(monkeypatch):
    script = _script()
    _nothing_installed(monkeypatch, script)
    monkeypatch.setattr(script.importlib.util, 'find_spec', lambda name: SimpleNamespace(origin=None))
    monkeypatch.setattr(script.shutil, 'disk_usage', lambda folder: SimpleNamespace(free=script.RESERVE))
    with pytest.raises(script.Problem, match='Zu wenig Platz'):
        script.install('linux')

    calls = []

    def pip(command):
        calls.append((command, Path(command[-1]).read_text().splitlines()))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(script.shutil, 'disk_usage', lambda folder: SimpleNamespace(free=10**12))
    monkeypatch.setattr(script.subprocess, 'run', pip)
    monkeypatch.setattr(script.sys, 'executable', 'python', raising=False)
    with pytest.raises(script.Problem, match='nicht geprüft installieren'):
        script.install('linux')
    command, requirements = calls[0]
    assert {'--require-hashes', '--no-deps', '--only-binary=:all:', '--isolated'} <= set(command)
    assert len(requirements) == 4 and all(' --hash=sha256:' in line and '==' in line for line in requirements)

    # Another OpenCV brings its own cv2: nothing is installed beside it.
    monkeypatch.setattr(script, 'installed', lambda name: '4.0' if name == 'opencv-python' else None)
    with pytest.raises(script.Problem, match='pip uninstall opencv-python'):
        script.install('linux')
    assert len(calls) == 1


def test_a_changed_model_file_is_noticed(tmp_path):
    script = _script()
    for name in script.MODELS:
        (tmp_path / name).write_bytes(b'not the pinned model')
    assert script.wrong_models(tmp_path) == list(script.MODELS)
    assert script.wrong_models(None) == list(script.MODELS)


def test_the_latin_reader_is_taken_only_as_pinned(monkeypatch, tmp_path):
    script = _script()
    models, cache = tmp_path / 'models', tmp_path / 'cache'
    models.mkdir()
    cache.mkdir()
    with pytest.raises(script.Problem, match='nicht holen'):
        script.fetch_latin(models, cache)
    (cache / script.LATIN_NAME).write_bytes(b'something else')
    with pytest.raises(script.Problem, match='stimmt nicht'):
        script.fetch_latin(models, cache)
    assert not list(models.iterdir())

    monkeypatch.setattr(script, '_LATIN', (14, 14, hashlib.sha256(b'something else').hexdigest()))
    script.fetch_latin(models, cache)
    assert [path.name for path in models.iterdir()] == [script.LATIN_NAME]


def test_only_the_latin_reader_is_fetched_when_the_packages_are_there(monkeypatch, tmp_path):
    script = _script()
    versions = {name: version for name, version, _ in script.PACKAGES}
    monkeypatch.setattr(script, 'installed', versions.get)
    monkeypatch.setattr(script, 'model_directory', lambda: tmp_path)
    monkeypatch.setattr(script, 'wrong_models', lambda directory: [script.LATIN_NAME])
    assert script.pending() == ([], [script.LATIN])
    monkeypatch.setattr(script, 'wrong_models', lambda directory: ['ch_PP-OCRv3_det_infer.onnx'])
    packages, latin = script.pending()
    assert [name for name, _, _ in packages] == ['rapidocr_onnxruntime'] and latin == []


# ---- reading ----


def test_extract_text_cleans_and_caps(monkeypatch):
    reader = Reader({(40, 30): ['  Hallo\tWelt \n', 'ERR\x00OR\x07 code', 'null\u200bbreite', 'Cafe\u0301', '   ']})
    text = ocr.extract_text(_png(), reader=reader)
    assert text == 'Hallo Welt ERROR code nullbreite Café'
    assert ocr.extract_text(_png(), max_chars=11, reader=reader) == 'Hallo Welt'
    assert ocr.extract_text(_png(), max_chars=0, reader=reader) == ''
    # A path or a picture works like bytes; the default cap is 4000 characters.
    assert ocr.extract_text(Image.new('RGB', (40, 30)), reader=reader).startswith('Hallo Welt')
    long = Reader({(40, 30): ['wort ' * 2000]})
    assert len(ocr.extract_text(_png(), reader=long)) <= ocr.MAX_CHARS == 4000
    assert not ocr.extract_text(_png(), reader=long).endswith(' ')


def test_big_pictures_are_scaled_down_before_reading():
    seen = []

    class Looking:
        def lines(self, picture):
            seen.append(picture.size)
            return []

    ocr.extract_text(_png((5000, 1000)), reader=Looking())
    assert seen == [(ocr.MAX_SIDE, 400)]


def test_a_file_that_is_no_picture_raises_and_is_not_swallowed_here(monkeypatch):
    with pytest.raises(Exception):  # noqa: B017 - what PIL says; the indexing decides what to do with it
        ocr.extract_text(b'kein bild', reader=Reader({}))


# ---- storage ----


def test_the_text_of_a_person_is_theirs_alone(store):  # noqa: F811
    sessions = store[0]
    one, two = 'a' * 64, 'b' * 64
    with sessions.begin() as db:
        ocr.save_text(db, 'alice', one, 'Geheimer  Text\x00 von Alice')
        ocr.save_text(db, 'alice', two, '')
    with sessions.begin() as db:
        assert ocr.text_of(db, 'alice', one) == 'Geheimer Text von Alice'
        assert ocr.text_of(db, 'bob', one) == '' and ocr.texts_for(db, 'bob', [one, two]) == {}
        # Bob writing the same content makes his own row; Alice's stays as it was.
        ocr.save_text(db, 'bob', one, 'Bobs Text')
        ocr.save_text(db, 'alice', one, 'Neu von Alice')
    with sessions.begin() as db:
        assert ocr.text_of(db, 'bob', one) == 'Bobs Text'
        assert ocr.texts_for(db, 'alice', [one, two, 'c' * 64]) == {one: 'Neu von Alice'}  # '' = nothing found
        assert ocr.read_by(db, 'alice') == {one, two}
        # Bob deleting his text takes nothing of Alice's.
        ocr.delete_text(db, 'bob', one)
        ocr.delete_text(db, 'bob', two)
    with sessions() as db:
        assert ocr.text_of(db, 'bob', one) == '' and ocr.text_of(db, 'alice', one) == 'Neu von Alice'
        assert len(db.execute(select(PhotoText)).all()) == 2


def test_stored_text_is_capped_and_never_a_label(store):  # noqa: F811
    sessions = store[0]
    sha = 'd' * 64
    with sessions.begin() as db:
        ocr.save_text(db, 'anna', sha, 'x' * 9000)
    with sessions() as db:
        assert len(ocr.text_of(db, 'anna', sha)) == ocr.MAX_CHARS
        assert labels.of_photo(db, 'anna', sha) == [] and labels.count(db, 'anna') == 0
        assert db.execute(select(PhotoLabel)).first() is None


# ---- search ----


def test_an_error_code_or_invoice_number_finds_the_photo_and_shows_where(store, monkeypatch):  # noqa: F811
    sessions, _ = _setup(store, monkeypatch, TEXTS)
    shas = _shas(sessions)
    with sessions() as db:
        assert ocr.text_of(db, 'anna', shas['fehler']) == 'Fehler: ERR_CONNECTION_REFUSED beim Laden der Seite'
        assert ocr.text_of(db, 'anna', shas['leer']) == ''
        # Every spelling of the code: upper or lower case, with the underscores or with spaces.
        for sentence in (
            'ERR_CONNECTION_REFUSED',
            'err connection refused',
            'Zeig mir Bilder mit ERR_CONNECTION_REFUSED',
        ):
            found = search.search(db, 'anna', sentence)
            assert [item['name'] for item in found['items']] == ['fehler.jpg'], sentence
        item = search.search(db, 'anna', 'err_connection_refused')['items'][0]
        assert 'ERR_CONNECTION_REFUSED' in item['ocr_text'] and len(item['ocr_text']) <= ocr.EXCERPT + 2
        # The invoice number is in two documents; both come, the one without that number does not.
        assert sorted(_names(db, 'RE-2026-042')) == ['mahnung', 'rechnung']
        assert _names(db, 'rechnung nr re-2026-042') == ['rechnung']
        # Whole words only: a part of a word is no hit, a number inside another number neither.
        assert _names(db, 'RE-2026-04') == [] and _names(db, 'connection') == ['fehler']
        assert _names(db, 'refus') == []
        # No text, no hit; and a photo's own labels and the text are two different things.
        assert 'ocr_text' not in search.search(db, 'anna', '')['items'][0]


def test_text_hits_are_no_labels_and_come_after_the_persons_own_words(store, monkeypatch):  # noqa: F811
    sessions, _ = _setup(store, monkeypatch, TEXTS)
    shas = _shas(sessions)
    with sessions.begin() as db:
        labels.add(db, 'anna', shas['leer'], 'RE-2026-042')
    with sessions() as db:
        found = search.search(db, 'anna', 'RE-2026-042')['items']
        # The labelled photo leads (its label is exactly the motif); the two text hits follow.
        assert [item['name'].split('.')[0] for item in found][0] == 'leer'
        assert sorted(item['name'].split('.')[0] for item in found[1:]) == ['mahnung', 'rechnung']
        assert 'ocr_text' not in found[0] and 'ocr_text' in found[1]
        # What the text says never appears among the labels, and labels never in the text.
        assert [item['labels'] for item in found] == [['re-2026-042'], [], []]
        assert labels.of_photo(db, 'anna', shas['rechnung']) == []
        assert ocr.text_of(db, 'anna', shas['leer']) == ''
    # Removing the label takes only the label.
    with sessions.begin() as db:
        labels.remove(db, 'anna', shas['leer'], 'RE-2026-042')
    with sessions() as db:
        assert sorted(_names(db, 'RE-2026-042')) == ['mahnung', 'rechnung']
        assert ocr.text_of(db, 'anna', shas['rechnung']) == INVOICE


def test_without_still_wins_over_a_text_hit(store, monkeypatch):  # noqa: F811
    sessions, _ = _setup(store, monkeypatch, TEXTS)
    with sessions() as db:
        # The text of the photo itself says the unwanted word: it goes, the other invoice stays.
        found = search.search(db, 'anna', 'RE-2026-042 ohne Mahnung')
        assert [item['name'] for item in found['items']] == ['rechnung.jpg']
        assert found['negation']['excluded'] >= 1
        assert _names(db, 'RE-2026-042 aber keine Rechnung') == []
        # The model's „ohne“ wins as well (everything here is red): a text hit does not let a photo back in.
        assert _names(db, 'RE-2026-042 ohne tomate') == []
        # Only „ohne“: photos whose text says the word are dropped like those the model sees it on.
        assert sorted(_names(db, 'ohne ERR_CONNECTION_REFUSED')) == ['leer', 'mahnung', 'rechnung']


def test_search_needs_no_text_and_is_unchanged_without_it(store, monkeypatch):  # noqa: F811
    sessions, reader = _setup(store, monkeypatch, TEXTS, ready=False)
    assert reader.calls == 0
    with sessions() as db:
        assert db.execute(select(PhotoText)).first() is None
        assert _names(db, 'RE-2026-042') == [] and _names(db, 'ohne tomate') == []
        assert sorted(_names(db, 'tomate')) == ['fehler', 'leer', 'mahnung', 'rechnung']
        assert all('ocr_text' not in item for item in search.search(db, 'anna', 'tomate')['items'])


def test_another_person_does_not_find_my_text(store, monkeypatch):  # noqa: F811
    sessions, _ = _setup(store, monkeypatch, TEXTS)
    with sessions() as db:
        assert _names(db, 'ERR_CONNECTION_REFUSED', owner='bert') == []
        assert search.search(db, 'bert', 'ERR_CONNECTION_REFUSED')['items'] == []


# ---- indexing ----


def test_indexing_skips_text_recognition_where_it_is_not_set_up(store, monkeypatch):  # noqa: F811
    sessions, reader = _setup(store, monkeypatch, TEXTS, ready=False)
    assert reader.calls == 0
    with sessions() as db:
        from myai.base.database import PhotoVector

        assert len(db.execute(select(PhotoVector)).all()) == 4  # the vectors are there as always
        assert db.execute(select(PhotoText)).first() is None


def test_indexing_reads_every_photo_once_when_it_is_set_up(store, monkeypatch):  # noqa: F811
    sessions, reader = _setup(store, monkeypatch, TEXTS)
    assert reader.calls == 4
    with sessions() as db:
        rows = db.execute(select(PhotoText)).scalars().all()
        assert {row.engine for row in rows} == {ocr.ENGINE} and len(rows) == 4
        assert sorted(bool(row.text) for row in rows) == [False, True, True, True]
    _run_until_idle()
    assert reader.calls == 4  # nothing is read again


def test_a_photo_that_fails_to_read_does_not_stop_the_others_or_come_back(store, monkeypatch):  # noqa: F811
    sessions, reader = _setup(store, monkeypatch, TEXTS, broken={(65, 48)})
    assert reader.calls == 4
    shas = _shas(sessions)
    with sessions() as db:
        assert ocr.text_of(db, 'anna', shas['fehler']) == '' and shas['fehler'] in ocr.read_by(db, 'anna')
        assert sorted(_names(db, 'RE-2026-042')) == ['mahnung', 'rechnung']
    _run_until_idle()
    assert reader.calls == 4


def test_a_text_engine_that_stops_working_is_neither_an_error_nor_a_loop(store, monkeypatch):  # noqa: F811
    sessions, home, _ = store
    state = {'ready': True}

    def engine():
        state['ready'] = False  # as when the engine cannot start: ready() says no from then on
        raise ocr.OcrMissing('Texterkennung konnte nicht gestartet werden')

    monkeypatch.setattr(ocr, 'available', lambda: {'ready': state['ready'], 'engine': ocr.ENGINE, 'reason': ''})
    monkeypatch.setattr(ocr, 'engine', engine)
    _jpeg(home / 'Bilder' / 'a.jpg', 'rot')
    _add(sessions, 'anna', home / 'Bilder')
    _run_until_idle()
    with sessions() as db:
        assert db.execute(select(PhotoText)).first() is None
        assert _names(db, 'tomate') == ['a']


def test_text_is_read_for_photos_that_were_indexed_before_it_was_set_up(store, monkeypatch):  # noqa: F811
    sessions, reader = _setup(store, monkeypatch, TEXTS, ready=False)
    with sessions() as db:
        assert _names(db, 'ERR_CONNECTION_REFUSED') == []
    monkeypatch.setattr(ocr, 'available', lambda: {'ready': True, 'engine': ocr.ENGINE, 'reason': ''})
    _run_until_idle()
    assert reader.calls == 4
    with sessions() as db:
        assert _names(db, 'ERR_CONNECTION_REFUSED') == ['fehler']


def test_deleting_the_index_takes_the_texts_and_pruning_the_texts_of_gone_photos(store, monkeypatch):  # noqa: F811
    sessions, _ = _setup(store, monkeypatch, TEXTS)
    shas = _shas(sessions)
    with sessions.begin() as db:
        ocr.save_text(db, 'anna', 'e' * 64, 'Text eines Fotos, das es nicht mehr gibt')
        index.prune_vectors(db, 'anna')
    with sessions() as db:
        assert ocr.text_of(db, 'anna', 'e' * 64) == '' and ocr.text_of(db, 'anna', shas['rechnung']) == INVOICE
    with sessions.begin() as db:
        index.delete_index(db, 'anna')
    with sessions() as db:
        assert db.execute(select(PhotoText)).first() is None


@pytest.mark.skipif(not ocr.ready(), reason='RapidOCR ist nicht eingerichtet')
@pytest.mark.parametrize(
    'text',
    [
        'Müller Straße: Überweisung für Öl 5 €',
        'Ärger über große Öfen — 129,00 €',
        'RE-2026-042 Testrechnung 129,00 EUR',
        '',
    ],
)
def test_real_engine_reads_german_text(text):
    from PIL import ImageDraw, ImageFont

    font = ImageFont.truetype(Path(__file__).resolve().parents[1] / 'myai/web/fonts/Inter-Regular.woff2', 24)
    picture = Image.new('RGB', (900, 160), 'white')
    ImageDraw.Draw(picture).text((20, 60), text, font=font, fill='black')
    assert ocr.extract_text(picture) == text
