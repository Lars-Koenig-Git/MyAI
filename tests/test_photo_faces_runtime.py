"""YuNet and SFace as runtime of the face detection (myai.photos.faces_runtime) and their setup tool.

The model files are in no test: the sessions return prepared numbers, the setup tool copies small stand-in files.
"""

import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from myai.photos import faces_runtime, people

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import prepare_photo_faces  # noqa: E402

CONTENT = {faces_runtime.DETECTOR: b'finder', faces_runtime.RECOGNIZER: b'describer'}


def outputs(*faces):
    """YuNet's raw outputs with a face per (stride, column, row, score, width, height, points in pixels)."""
    result = {}
    for stride in faces_runtime.STRIDES:
        cells = (faces_runtime.INPUT_SIZE // stride) ** 2
        for name, width in (('cls', 1), ('obj', 1), ('bbox', 4), ('kps', 10)):
            result[f'{name}_{stride}'] = np.zeros((1, cells, width), dtype=np.float32)
    for stride, column, row, score, width, height, points in faces:
        cell = row * (faces_runtime.INPUT_SIZE // stride) + column
        result[f'cls_{stride}'][0, cell] = result[f'obj_{stride}'][0, cell] = score
        result[f'bbox_{stride}'][0, cell] = [0, 0, np.log(width / stride), np.log(height / stride)]
        result[f'kps_{stride}'][0, cell] = (np.array(points) / stride - [column, row]).reshape(-1)
    return result


class Finder:
    def __init__(self, *faces):
        self.outputs, self.pixels = outputs(*faces), None

    def get_outputs(self):
        return [type('Output', (), {'name': name}) for name in self.outputs]

    def run(self, names, inputs):
        self.pixels = inputs['input']
        return [self.outputs[name] for name in names]


class Describer:
    def __init__(self):
        self.pixels = []

    def run(self, names, inputs):
        self.pixels.append(inputs['data'])
        return [np.arange(1, 129, dtype=np.float32)[None]]


def detector(*faces):
    made = object.__new__(faces_runtime.Detector)
    made._yunet, made._sface = Finder(*faces), Describer()
    return made


def points_at(x, y, scale=1.0):
    return [(x + px * scale, y + py * scale) for px, py in faces_runtime.POINTS]


# ---- pictures in, faces out ----


def test_a_large_picture_is_scaled_for_yunet_and_the_box_scaled_back():
    made = detector((16, 10, 5, 0.95, 64, 80, points_at(130, 40, 0.5)))
    (face,) = made.faces(Image.new('RGB', (1280, 640), (10, 20, 30)))
    # Middle of the box: cell (10, 5) of 16 pixels, at half size.
    assert face['box'] == pytest.approx([256, 80, 128, 160], abs=1e-3)
    pixels = made._yunet.pixels
    assert pixels.shape == (1, 3, 640, 640) and pixels.dtype == np.float32
    assert pixels[0, :, 0, 0].tolist() == [30, 20, 10]  # blue, green, red
    assert pixels[0, :, 319, 639].tolist() == [30, 20, 10] and not pixels[0, :, 320:].any()
    assert len(face['embedding']) == 128 and np.linalg.norm(face['embedding']) == pytest.approx(1)
    (described,) = made._sface.pixels
    assert described.shape == (1, 3, 112, 112) and described.dtype == np.float32
    assert described[0, :, 56, 56].tolist() == [10, 20, 30]  # red, green, blue


def test_unsure_faces_and_second_boxes_of_a_face_are_left_out_and_the_surest_comes_first():
    points = points_at(100, 100)
    made = detector(
        (8, 20, 20, 0.92, 60, 60, points),
        (8, 21, 20, 0.97, 60, 60, points),
        (32, 10, 10, 0.99, 90, 90, points),
        (16, 30, 5, 0.89, 60, 60, points),
    )
    found = made.faces(Image.new('L', (640, 640)))
    assert [face['box'] for face in found] == [pytest.approx([275, 275, 90, 90]), pytest.approx([138, 130, 60, 60])]


def test_boxes_end_at_the_picture_and_faces_outside_it_are_left_out():
    points = points_at(0, 0)
    made = detector((8, 1, 1, 0.95, 40, 40, points), (8, 70, 70, 0.95, 40, 40, points))
    found = made.faces(Image.new('RGB', (100, 60)))
    assert [face['box'] for face in found] == [pytest.approx([0, 0, 28, 28], abs=1e-4)]
    assert detector().faces(Image.new('RGB', (1, 2000))) == []


@pytest.mark.parametrize('degrees', [0, 25, -90, 180])
def test_a_turned_and_scaled_face_is_brought_to_the_points_sface_expects(degrees):
    turn = 2.5 * np.exp(1j * np.radians(degrees))
    wanted = np.array([complex(x, y) for x, y in faces_runtime.POINTS])
    found = (wanted - wanted.mean()) * turn + complex(300, 260)
    rows, columns = np.mgrid[:520, :600]
    light = sum(np.exp(-((columns - point.real) ** 2 + (rows - point.imag) ** 2) / 32) for point in found)
    picture = Image.fromarray((light * 255).clip(0, 255).astype(np.uint8)).convert('RGB')
    face = np.asarray(faces_runtime._aligned(picture, np.stack((found.real, found.imag), axis=1)).convert('L'))
    assert face.shape == (112, 112)
    rows, columns = np.mgrid[:112, :112]
    for x, y in faces_runtime.POINTS:
        light = np.where((abs(columns - x) < 7) & (abs(rows - y) < 7), face, 0).astype(float)
        assert (light * columns).sum() / light.sum() == pytest.approx(x, abs=0.05)
        assert (light * rows).sum() / light.sum() == pytest.approx(y, abs=0.05)


def test_people_takes_the_faces_as_they_come(tmp_path):
    path = tmp_path / 'foto.png'
    Image.new('RGB', (640, 320)).save(path)
    with sessionmaker(bind=create_engine('sqlite://'))() as db:
        people.init_store(db)
        people.set_enabled(db, 'anna', True)
        made = detector((16, 10, 10, 0.95, 64, 80, points_at(130, 120, 0.5)))
        found = people.detect_faces(db, 'anna', path, detector=made)
        assert found[0]['box'] == pytest.approx([0.2, 0.375, 0.1, 0.25], abs=1e-5)
        assert len(people.save_faces(db, 'anna', '0' * 64, found)) == 1


# ---- files and registration ----


def test_the_manifest_names_exactly_the_two_public_files():
    data = people.manifest()
    assert [row['path'] for row in data['files']] == [faces_runtime.DETECTOR, faces_runtime.RECOGNIZER]
    assert [row['license'] for row in data['files']] == ['mit', 'apache-2.0']
    prefix = f'https://github.com/opencv/opencv_zoo/raw/{data["source"]["revision"]}/'
    assert all(row['url'] == prefix + row['source'] for row in data['files'])


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A manifest with small stand-in files, a folder that has them and the still empty model folder."""
    data = people.manifest()
    cache = tmp_path / 'cache'
    cache.mkdir()
    for row in data['files']:
        content = CONTENT[row['path']]
        row.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        (cache / row['path']).write_bytes(content)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data))
    target = tmp_path / 'models' / 'faces'
    monkeypatch.setattr(people, 'MANIFEST', path)
    monkeypatch.setattr(people, 'model_directory', lambda: target)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    yield cache, target
    people.set_runtime(None)


def test_register_only_when_the_files_are_there_and_loads_nothing(setup, monkeypatch):
    cache, target = setup
    monkeypatch.setattr(faces_runtime.Detector, '__init__', lambda *_: pytest.fail('loaded'))
    assert faces_runtime.register() is False
    assert people._factory is None and people.available()['reason'] == 'Modelldatei fehlt'
    prepare_photo_faces.prepare(target, cache)
    assert faces_runtime.register() is True
    assert people.available() == {'ready': True, 'engine': 'faces', 'reason': ''}
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert faces_runtime.register() is False and people._factory is None


def test_register_says_no_without_the_packages(setup, monkeypatch):
    cache, target = setup
    prepare_photo_faces.prepare(target, cache)
    monkeypatch.setattr(people, '_PACKAGES', ('onnxruntime_fehlt',))
    assert faces_runtime.register() is False and 'Pakete' in people.available()['reason']


def test_broken_model_files_are_reported_and_not_tried_again(setup):
    cache, target = setup
    prepare_photo_faces.prepare(target, cache)
    assert faces_runtime.register() is True
    with pytest.raises(people.FacesMissing, match='nicht gestartet'):
        people._engine()  # the stand-in files are no models
    assert people.available()['ready'] is False


def test_the_setup_tool_keeps_good_files_and_refuses_changed_ones(setup, monkeypatch):
    cache, target = setup
    monkeypatch.setattr(prepare_photo_faces, 'download', lambda *_: pytest.fail('download'))
    assert sorted(prepare_photo_faces.prepare(target, cache)) == sorted(CONTENT)
    prepare_photo_faces.prepare(target)  # everything is there: no download
    (target / faces_runtime.DETECTOR).unlink()
    (cache / faces_runtime.DETECTOR).write_bytes(b'FINDER')
    with pytest.raises(ValueError, match='geprüften Stand'):
        prepare_photo_faces.prepare(target, cache)
    assert [path.name for path in target.iterdir()] == [faces_runtime.RECOGNIZER]
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    with pytest.raises(ValueError, match='nur auf dem PC'):
        prepare_photo_faces.prepare(target, cache)


def test_the_setup_tool_loads_only_from_the_pinned_place(setup, monkeypatch):
    _, target = setup
    monkeypatch.setattr(prepare_photo_faces, 'download', lambda *_: pytest.fail('download'))
    data = json.loads(people.MANIFEST.read_text())
    data['files'][0]['url'] = 'https://example.org/' + faces_runtime.DETECTOR
    people.MANIFEST.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='öffentliche Modellquelle'):
        prepare_photo_faces.prepare(target)
