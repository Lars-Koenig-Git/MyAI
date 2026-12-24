"""Finds and describes faces with YuNet and SFace (OpenCV Zoo, ONNX, CPU): the runtime for ``myai.photos.people``.

YuNet (MIT) gives each face a box and five points (eyes, nose, corners of the mouth). The face is turned and scaled
so that these points lie where SFace (Apache-2.0) expects them; SFace makes 128 numbers of it that are close for the
same person. Preparation and decoding follow OpenCV's ``FaceDetectorYN`` and ``FaceRecognizerSF`` (Apache-2.0), with
numpy and Pillow instead of OpenCV.

The files are those of ``docs/photo-faces-runtime.json``, set up by ``tools/prepare_photo_faces.py`` and checked by
``people`` before they are loaded. Nothing is downloaded here.
"""

from myai.photos import people

DETECTOR = 'face_detection_yunet_2023mar.onnx'
RECOGNIZER = 'face_recognition_sface_2021dec.onnx'
# The YuNet file has a fixed input; larger pictures are scaled down to it, smaller ones get a black margin.
INPUT_SIZE = 640
STRIDES = (8, 16, 32)
# The values OpenCV uses by default: how sure YuNet must be, and from which overlap two boxes are the same face.
MIN_SCORE = 0.9
MAX_OVERLAP = 0.3
FACE_SIZE = 112
# Where SFace expects the five points in its 112 x 112 picture, in YuNet's order.
POINTS = ((38.2946, 51.6963), (73.5318, 51.5014), (56.0252, 71.7366), (41.5493, 92.3655), (70.7299, 92.2041))


def _decode(outputs):
    """YuNet's raw outputs (by name) as boxes [x, y, w, h], points (n, 5, 2) and scores, the surest first."""
    import numpy as np

    boxes, points, scores = [], [], []
    for stride in STRIDES:
        cls, obj = (outputs[f'{name}_{stride}'].reshape(-1).clip(0, 1) for name in ('cls', 'obj'))
        score = np.sqrt(cls * obj)
        chosen = np.flatnonzero(score >= MIN_SCORE)
        cell = np.stack((chosen % (INPUT_SIZE // stride), chosen // (INPUT_SIZE // stride)), axis=1)
        box = outputs[f'bbox_{stride}'].reshape(-1, 4)[chosen]
        size = np.exp(box[:, 2:]) * stride
        boxes.append(np.concatenate(((box[:, :2] + cell) * stride - size / 2, size), axis=1))
        points.append((outputs[f'kps_{stride}'].reshape(-1, 5, 2)[chosen] + cell[:, None]) * stride)
        scores.append(score[chosen])
    boxes, points, scores = (np.concatenate(parts) for parts in (boxes, points, scores))
    order = np.argsort(-scores, kind='stable')
    return boxes[order], points[order], scores[order]


def _distinct(boxes):
    """Indexes of the boxes that do not cover a surer one (``boxes``: the surest first), at most MAX_FACES."""
    kept = []
    for index, box in enumerate(boxes):
        if all(people._overlap(box, boxes[other]) <= MAX_OVERLAP for other in kept):
            kept.append(index)
            if len(kept) == people.MAX_FACES:
                break
    return kept


def _aligned(picture, points):
    """The face as SFace wants it: 112 x 112, turned and scaled so that its five points fit POINTS best."""
    import numpy as np
    from PIL import Image

    # Turning, scaling and moving in the plane is one complex factor and offset; fitted by least squares.
    found = points[:, 0] + 1j * points[:, 1]
    wanted = np.array([complex(x, y) for x, y in POINTS])
    centred = found - found.mean()
    factor = (centred.conj() * (wanted - wanted.mean())).sum() / (abs(centred) ** 2).sum()
    # Pillow asks for the way back, from the small picture to the photo, and counts from pixel corners, not centres.
    back = 1 / factor
    offset = found.mean() - wanted.mean() * back + 0.5 * (1 + 1j) * (1 - back)
    return picture.transform(
        (FACE_SIZE, FACE_SIZE),
        Image.Transform.AFFINE,
        (back.real, -back.imag, offset.real, back.imag, back.real, offset.imag),
        Image.Resampling.BILINEAR,
    )


class Detector:
    """Both models, loaded once; ``people`` lets one picture in at a time."""

    def __init__(self, paths, threads):
        import onnxruntime as ort

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        # Waiting model threads sleep instead of spinning on a core.
        options.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self._yunet, self._sface = (
            ort.InferenceSession(str(paths[name]), options, providers=['CPUExecutionProvider'])
            for name in (DETECTOR, RECOGNIZER)
        )

    def _find(self, picture):
        """[(box, points)] in pixels of the picture."""
        import numpy as np
        from PIL import Image

        scale = min(1.0, INPUT_SIZE / max(picture.size))
        width, height = (max(1, round(side * scale)) for side in picture.size)
        small = picture if scale == 1 else picture.resize((width, height), Image.Resampling.BILINEAR)
        pixels = np.zeros((1, 3, INPUT_SIZE, INPUT_SIZE), dtype=np.float32)
        # YuNet takes blue, green, red from 0 to 255.
        pixels[0, :, :height, :width] = np.asarray(small)[:, :, ::-1].transpose(2, 0, 1)
        names = [output.name for output in self._yunet.get_outputs()]
        boxes, points, _ = _decode(dict(zip(names, self._yunet.run(names, {'input': pixels}))))
        ratio = np.array([picture.width / width, picture.height / height])
        return [(boxes[index] * np.tile(ratio, 2), points[index] * ratio) for index in _distinct(boxes)]

    def _describe(self, face):
        import numpy as np

        # SFace takes red, green, blue from 0 to 255.
        pixels = np.asarray(face, dtype=np.float32).transpose(2, 0, 1)[None]
        vector = self._sface.run(['fc1'], {'data': pixels})[0][0]
        return vector / np.linalg.norm(vector)

    def faces(self, picture):
        """[{'box': [x, y, w, h] in pixels, inside the picture, 'embedding': 128 floats at unit length}]"""
        picture = picture.convert('RGB')
        result = []
        for (x, y, w, h), points in self._find(picture):
            left, top = max(x, 0.0), max(y, 0.0)
            right, bottom = min(x + w, picture.width), min(y + h, picture.height)
            if right <= left or bottom <= top:
                continue
            box = [float(value) for value in (left, top, right - left, bottom - top)]
            result.append({'box': box, 'embedding': self._describe(_aligned(picture, points)).tolist()})
        return result


def register():
    """Gives ``people`` this runtime when everything it needs is here; returns whether it is ready.

    Without the files, without the packages or on the phone nothing is registered and ``people.available()`` says
    what is missing. No model is loaded before the first picture."""
    people.set_runtime(Detector)
    if people.available()['ready']:
        return True
    people.set_runtime(None)
    return False
