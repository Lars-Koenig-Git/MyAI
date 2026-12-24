"""Fotosuche, Bildbeschreibung (myai.photos.caption): short texts of a local model, kept apart from labels and OCR.

The real model is replaced by a reader that knows its pictures by size; no model file is downloaded or loaded.
"""

import hashlib
import io
import json
from PIL import Image
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from myai.photos import caption, files

GOOD = 'a' * 64


class Reader:
    """Stands in for the model: the description of a picture is known by its size; a size in ``broken`` fails."""

    def __init__(self, texts=None, broken=()):
        self.texts, self.broken, self.pictures = texts or {}, set(broken), []

    def caption(self, picture):
        self.pictures.append(picture)
        if picture.size in self.broken:
            raise ValueError('kaputt')
        return self.texts.get(picture.size, '')


def _png(size=(40, 30), colour='white'):
    stream = io.BytesIO()
    Image.new('RGB', size, colour).save(stream, 'PNG')
    return stream.getvalue()


def _jpeg(size=(64, 48), orientation=None):
    stream = io.BytesIO()
    image = Image.new('RGB', size, 'red')
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    image.save(stream, 'JPEG', exif=exif)
    return stream.getvalue()


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "profile.sqlite"}')
    with sessionmaker(bind=engine)() as session:
        caption.init_store(session)
        session.commit()
        yield session


# ---- describe ----


def test_describe_cleans_the_text_of_the_reader():
    reader = Reader({(40, 30): '  Ein Hund\x00 liegt\n\n auf\t einer\u200b Wiese.  '})
    assert caption.describe(_png(), reader=reader) == 'Ein Hund liegt auf einer Wiese.'


def test_describe_cuts_at_max_chars_and_never_ends_in_a_space():
    reader = Reader({(40, 30): 'wort ' * 200})
    text = caption.describe(_png(), reader=reader)
    assert len(text) <= caption.MAX_CHARS and not text.endswith(' ')
    assert caption.describe(_png(), max_chars=9, reader=reader) == 'wort wort'
    assert caption.describe(_png(), max_chars=0, reader=reader) == ''


def test_describe_takes_bytes_paths_and_pictures(tmp_path):
    reader = Reader({(40, 30): 'Ein Haus'})
    path = tmp_path / 'haus.png'
    path.write_bytes(_png())
    assert caption.describe(path, reader=reader) == 'Ein Haus'
    assert caption.describe(str(path), reader=reader) == 'Ein Haus'
    assert caption.describe(bytearray(_png()), reader=reader) == 'Ein Haus'
    assert caption.describe(Image.new('RGB', (40, 30)), reader=reader) == 'Ein Haus'


def test_describe_decodes_through_the_safe_reader_upright_and_small():
    reader = Reader()
    caption.describe(_jpeg((3000, 1000), orientation=6), reader=reader)
    seen = reader.pictures[-1]
    assert seen.mode == 'RGB' and max(seen.size) <= caption.MAX_SIDE
    assert seen.size[1] > seen.size[0]  # EXIF rotation applied: the wide photo stands upright
    big = Image.new('RGB', (2000, 1000))
    caption.describe(big, reader=reader)
    assert max(reader.pictures[-1].size) <= caption.MAX_SIDE and big.size == (2000, 1000)


def test_describe_refuses_what_files_refuses(monkeypatch, tmp_path):
    reader = Reader()
    with pytest.raises(files.Unreadable):
        caption.describe(b'kein bild', reader=reader)
    monkeypatch.setattr(files, 'MAX_PIXELS_WHOLE', 100)
    with pytest.raises(files.NotYet):  # decompression bomb: refused before any pixel is decoded
        caption.describe(_png((50, 50)), reader=reader)
    link = tmp_path / 'link.png'
    link.symlink_to(tmp_path / 'ziel.png')
    (tmp_path / 'ziel.png').write_bytes(_png())
    with pytest.raises(OSError):  # a link is not followed
        caption.describe(link, reader=reader)
    assert reader.pictures == []


def test_describe_without_a_model_says_missing(monkeypatch):
    monkeypatch.setattr(caption, 'available', lambda: {'ready': False, 'engine': 'caption', 'reason': 'fehlt'})
    monkeypatch.setattr(caption, '_engine', None)
    with pytest.raises(caption.CaptionMissing, match='fehlt'):
        caption.describe(_png())


# ---- available, manifest, files ----


def _model(tmp_path, *, model='microsoft/Florence-2-base', licence='mit', payload=b'weights'):
    directory = tmp_path / 'caption'
    directory.mkdir()
    (directory / 'decoder.onnx').write_bytes(payload)
    data = {
        'format': caption.FORMAT,
        'model': model,
        'license': licence,
        'files': [{'path': 'decoder.onnx', 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}],
    }
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps(data), encoding='utf-8')
    return directory, manifest, data


@pytest.fixture
def clean_state(monkeypatch):
    monkeypatch.setattr(caption, '_engine', None)
    monkeypatch.setattr(caption, '_factory', None)
    monkeypatch.setattr(caption, '_failed', False)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)


def test_available_reports_missing_honestly(clean_state, monkeypatch, tmp_path):
    monkeypatch.setattr(caption, 'MANIFEST', tmp_path / 'gibt-es-nicht.json')
    monkeypatch.setattr(caption, 'model_directory', lambda: tmp_path / 'leer')
    status = caption.available()
    assert status == {'ready': False, 'engine': caption.ENGINE, 'reason': 'Beschreibung des Bildmodells fehlt'}
    assert caption.ready() is False
    with pytest.raises(caption.CaptionMissing):
        caption.engine()


def test_available_names_each_missing_part_then_is_ready(clean_state, monkeypatch, tmp_path):
    directory, manifest, _ = _model(tmp_path)
    monkeypatch.setattr(caption, 'MANIFEST', manifest)
    monkeypatch.setattr(caption, 'model_directory', lambda: directory)
    assert caption.available()['reason'] == 'Laufzeit der Bildbeschreibung ist nicht eingerichtet'
    caption.set_runtime(lambda paths, threads: Reader())
    assert caption.available() == {'ready': True, 'engine': caption.ENGINE, 'reason': ''}
    (directory / 'decoder.onnx').unlink()
    assert caption.available() == {'ready': False, 'engine': caption.ENGINE, 'reason': 'Modelldatei fehlt'}
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert 'Handy' in caption.available()['reason']


def test_engine_checks_hashes_then_builds_the_reader_once(clean_state, monkeypatch, tmp_path):
    directory, manifest, _ = _model(tmp_path)
    monkeypatch.setattr(caption, 'MANIFEST', manifest)
    monkeypatch.setattr(caption, 'model_directory', lambda: directory)
    calls = []
    reader = Reader()
    caption.set_runtime(lambda paths, threads: calls.append((sorted(paths), threads)) or reader)
    assert caption.engine() is reader and caption.engine() is reader
    assert calls == [(['decoder.onnx'], caption.THREADS)] and caption.THREADS == 2


def test_engine_refuses_a_changed_file_and_remembers_a_failed_start(clean_state, monkeypatch, tmp_path):
    directory, manifest, data = _model(tmp_path)
    monkeypatch.setattr(caption, 'MANIFEST', manifest)
    monkeypatch.setattr(caption, 'model_directory', lambda: directory)
    caption.set_runtime(lambda paths, threads: Reader())
    (directory / 'decoder.onnx').write_bytes(b'weighTs')  # same size, other content
    with pytest.raises(caption.CaptionMissing, match='Modellhash'):
        caption.engine()
    (directory / 'decoder.onnx').write_bytes(b'weights')

    def broken(paths, threads):
        raise RuntimeError('geheim: /pfad/zum/modell')

    caption.set_runtime(broken)
    with pytest.raises(caption.CaptionMissing) as error:
        caption.engine()
    assert 'geheim' not in str(error.value)
    assert caption.available()['reason'] == 'Bildbeschreibung konnte nicht gestartet werden'


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        ({'format': 'anderes'}, 'Ungültiges Modellmanifest'),
        ({'model': 'unbekannt/modell'}, 'Modell oder ungültige Lizenz'),
        ({'license': 'apache-2.0'}, 'Modell oder ungültige Lizenz'),  # Florence-2-base is MIT
    ],
)
def test_manifest_rejects_wrong_format_model_and_licence(tmp_path, change, message):
    _, manifest, data = _model(tmp_path)
    manifest.write_text(json.dumps({**data, **change}), encoding='utf-8')
    with pytest.raises(caption.CaptionMissing, match=message):
        caption.manifest(manifest)
    manifest.write_text('kein json', encoding='utf-8')
    with pytest.raises(caption.CaptionMissing):
        caption.manifest(manifest)


@pytest.mark.parametrize(
    'data', [{'model': None, 'license': None}, {'model': 'unbekannt/modell', 'license': None}, {'model': ['x']}]
)
def test_manifest_refuses_an_unknown_model_without_a_licence(tmp_path, data):
    _, manifest, base = _model(tmp_path)
    for name in ('model', 'license'):
        base.pop(name, None)
    manifest.write_text(json.dumps({**base, **data}), encoding='utf-8')
    with pytest.raises(caption.CaptionMissing, match='Lizenz'):
        caption.manifest(manifest)


def test_manifest_accepts_both_models(tmp_path):
    _, manifest, _ = _model(tmp_path, model='vikhyatk/moondream2', licence='apache-2.0')
    assert caption.manifest(manifest)['model'] == 'vikhyatk/moondream2'
    assert caption.manifest(manifest)['license'] == 'apache-2.0'


def test_verify_files_returns_every_file(tmp_path):
    directory, _, data = _model(tmp_path)
    found = caption.verify_files(data, directory, hashes=True)
    assert found == {'decoder.onnx': directory / 'decoder.onnx'}


def test_verify_files_rejects_symlinks(tmp_path):
    directory, _, data = _model(tmp_path)
    real = tmp_path / 'draussen.onnx'
    real.write_bytes(b'weights')
    (directory / 'decoder.onnx').unlink()
    (directory / 'decoder.onnx').symlink_to(real)
    with pytest.raises(caption.CaptionMissing, match='Modelldatei fehlt'):
        caption.verify_files(data, directory)


@pytest.mark.parametrize('sha', ['', 'A' * 64, 'a' * 63, 'g' * 64, None, 5])
def test_verify_files_rejects_bad_hash_formats(tmp_path, sha):
    directory, _, data = _model(tmp_path)
    data['files'][0]['sha256'] = sha
    with pytest.raises(caption.CaptionMissing, match='Modellhash'):
        caption.verify_files(data, directory)


def test_verify_files_rejects_a_wrong_hash_only_when_hashing(tmp_path):
    directory, _, data = _model(tmp_path)
    data['files'][0]['sha256'] = GOOD
    assert caption.verify_files(data, directory)  # the cheap check does not read the file
    with pytest.raises(caption.CaptionMissing, match='Modellhash'):
        caption.verify_files(data, directory, hashes=True)


@pytest.mark.parametrize('size', [3, 8, 0, -1, True, None, '7'])
def test_verify_files_rejects_mismatched_sizes(tmp_path, size):
    directory, _, data = _model(tmp_path)
    data['files'][0]['bytes'] = size
    with pytest.raises(caption.CaptionMissing, match='Modellgröße'):
        caption.verify_files(data, directory)


@pytest.mark.parametrize('name', ['../decoder.onnx', 'unter/decoder.onnx', '/etc/passwd', '..', '.', '', None, 7])
def test_verify_files_rejects_path_traversal(tmp_path, name):
    directory, _, data = _model(tmp_path)
    (tmp_path / 'draussen.onnx').write_bytes(b'weights')
    data['files'][0]['path'] = name
    with pytest.raises(caption.CaptionMissing, match='Modellpfad'):
        caption.verify_files(data, directory)


def test_verify_files_rejects_duplicates_empty_lists_and_other_shapes(tmp_path):
    directory, _, data = _model(tmp_path)
    with pytest.raises(caption.CaptionMissing, match='Modellpfad'):
        caption.verify_files({'files': data['files'] * 2}, directory)
    for files_value in ([], None, 'decoder.onnx', {'path': 'x'}):
        with pytest.raises(caption.CaptionMissing, match='Modelldateien fehlen'):
            caption.verify_files({'files': files_value}, directory)
    with pytest.raises(caption.CaptionMissing, match='Ungültiges Modellmanifest'):
        caption.verify_files({'files': ['decoder.onnx']}, directory)


def test_verify_files_rejects_a_missing_file_and_a_folder(tmp_path):
    directory, _, data = _model(tmp_path)
    (directory / 'decoder.onnx').unlink()
    with pytest.raises(caption.CaptionMissing, match='Modelldatei fehlt'):
        caption.verify_files(data, directory)
    (directory / 'decoder.onnx').mkdir()
    with pytest.raises(caption.CaptionMissing, match='Modelldatei fehlt'):
        caption.verify_files(data, directory)


# ---- compare_quality ----


def _samples():
    return [
        {'source': _png((40, 30)), 'expect': ['Hund', 'Wiese'], 'avoid': ['Katze']},
        {'source': _png((41, 30)), 'expect': ['Strand', 'Meer', 'Sonne'], 'avoid': ['Schnee', 'Berg']},
        {'source': _png((42, 30)), 'expect': ['Haus']},
        {'source': _png((43, 30)), 'expect': ['Auto'], 'avoid': ['Fahrrad']},
    ]


def test_compare_quality_measures_recall_false_details_time_and_length():
    reader = Reader(
        {
            (40, 30): 'Ein Hund und eine Katze auf der Wiese',
            (41, 30): 'Strand mit MEER, kein Berggipfel, aber Berg-Blick',
            (42, 30): '',
            (43, 30): 'Das Autohaus',  # „Auto“ is no whole word here
        },
        broken=[(43, 30)],
    )
    ticks = iter(range(0, 1000, 10))  # every picture takes 10 ms of the fake clock
    result = caption.compare_quality(_samples(), reader, clock=lambda: next(ticks) / 1000)
    # Sample four fails in the reader: it counts as failed, its word as a miss, and not in the timing.
    assert result['pictures'] == 4 and result['failed'] == 1
    assert result['recall'] == pytest.approx(4 / 7)  # Hund, Wiese, Strand, Meer of 2 + 3 + 1 + 1 expected words
    assert result['false_details'] == 2  # Katze, Berg
    assert result['ms_per_picture'] == pytest.approx(10)
    assert result['peak_chars'] == len('Strand mit MEER, kein Berggipfel, aber Berg-Blick')
    assert [one['hit'] for one in result['results']] == [['Hund', 'Wiese'], ['Strand', 'Meer'], [], []]
    assert [one['false'] for one in result['results']] == [['Katze'], ['Berg'], [], []]
    assert result['results'][3]['error'] == 'ValueError' and result['results'][0]['error'] == ''


def test_compare_quality_finds_phrases_whole_and_ignores_case_and_punctuation():
    reader = Reader({(40, 30): 'Ein Mann im Rollstuhl, blauer-Himmel!'})
    samples = [{'source': _png(), 'expect': ['blauer Himmel', 'Roll', 'ROLLSTUHL', ''], 'avoid': ['Mann im']}]
    result = caption.compare_quality(samples, reader)
    assert result['results'][0]['hit'] == ['blauer Himmel', 'ROLLSTUHL']
    assert result['results'][0]['false'] == ['Mann im']
    assert result['recall'] == pytest.approx(2 / 4)


def test_compare_quality_with_nothing_to_measure_is_zero_not_an_error():
    assert caption.compare_quality([], Reader()) == {
        'pictures': 0,
        'failed': 0,
        'recall': 0.0,
        'false_details': 0,
        'ms_per_picture': 0.0,
        'peak_chars': 0,
        'results': [],
    }
    result = caption.compare_quality([{'source': b'kein bild'}], Reader())
    assert result['failed'] == 1 and result['results'][0]['error'] == 'Unreadable' and result['ms_per_picture'] == 0.0


# ---- storage ----


def test_store_keeps_one_description_per_owner_and_content(db):
    caption.save_caption(db, 'anna', 'a' * 64, ' Ein  Hund ')
    caption.save_caption(db, 'anna', 'a' * 64, 'Ein Hund am Strand', engine='florence')
    caption.save_caption(db, 'ben', 'a' * 64, 'Eine Katze')
    assert caption.caption_of(db, 'anna', 'a' * 64) == 'Ein Hund am Strand'
    assert caption.caption_of(db, 'ben', 'a' * 64) == 'Eine Katze'
    assert caption.caption_of(db, 'anna', 'b' * 64) == ''
    rows = db.execute(select(caption.PhotoCaption.owner, caption.PhotoCaption.engine)).all()
    assert sorted(rows) == [('anna', 'florence'), ('ben', 'caption')]


def test_store_caps_the_stored_text_and_takes_empty_as_looked(db):
    caption.save_caption(db, 'anna', 'a' * 64, 'x' * 5000)
    caption.save_caption(db, 'anna', 'b' * 64, '')
    assert len(caption.caption_of(db, 'anna', 'a' * 64)) == caption.MAX_CHARS
    assert caption.caption_of(db, 'anna', 'b' * 64) == ''
    assert caption.captions_for(db, 'anna', ['a' * 64, 'b' * 64]) == {'a' * 64: 'x' * caption.MAX_CHARS}
    assert db.execute(select(caption.PhotoCaption.sha256).where(caption.PhotoCaption.text == '')).scalars().all() == [
        'b' * 64
    ]


def test_captions_for_is_owner_scoped_deduplicated_and_batched(db):
    shas = [f'{number:064x}' for number in range(1200)]
    for sha in shas:
        caption.save_caption(db, 'anna', sha, f'Bild {sha[-4:]}')
    caption.save_caption(db, 'ben', shas[0], 'Bens Bild')
    found = caption.captions_for(db, 'anna', shas + shas[:5])
    assert len(found) == 1200 and found[shas[0]] == 'Bild 0000'
    assert caption.captions_for(db, 'ben', shas) == {shas[0]: 'Bens Bild'}
    assert caption.captions_for(db, 'carla', shas) == {} and caption.captions_for(db, 'anna', []) == {}


def test_delete_caption_touches_only_the_owner_and_content(db):
    for owner in ('anna', 'ben'):
        for sha in ('a' * 64, 'b' * 64):
            caption.save_caption(db, owner, sha, f'{owner} {sha[0]}')
    caption.delete_caption(db, 'anna', 'a' * 64)
    caption.delete_caption(db, 'carla', 'b' * 64)  # nothing of carla's: nothing happens
    assert caption.caption_of(db, 'anna', 'a' * 64) == ''
    assert caption.caption_of(db, 'anna', 'b' * 64) == 'anna b'
    assert caption.caption_of(db, 'ben', 'a' * 64) == 'ben a'


def test_forget_owner_removes_all_of_one_owner_and_nothing_else(db):
    for owner in ('anna', 'ben'):
        for sha in ('a' * 64, 'b' * 64, 'c' * 64):
            caption.save_caption(db, owner, sha, f'{owner} {sha[0]}')
    assert caption.forget_owner(db, 'anna') == 3
    assert caption.forget_owner(db, 'anna') == 0
    assert caption.captions_for(db, 'anna', ['a' * 64, 'b' * 64, 'c' * 64]) == {}
    assert len(caption.captions_for(db, 'ben', ['a' * 64, 'b' * 64, 'c' * 64])) == 3


def test_init_store_is_repeatable_and_leaves_labels_and_texts_alone(db):
    caption.init_store(db)
    names = set(inspect(db.connection()).get_table_names())
    assert 'photo_captions' in names and not {'photo_labels', 'photo_texts'} & names
    caption.save_caption(db, 'anna', 'a' * 64, 'Ein Hund')
    caption.init_store(db)
    assert caption.caption_of(db, 'anna', 'a' * 64) == 'Ein Hund'
