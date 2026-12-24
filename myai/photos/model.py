"""The local image-text model of the photo search (SigLIP 2, ONNX, CPU).

One vector per photo and one per search sentence lie in the same space; their
dot product says how well a photo fits the sentence. The model files are fixed
in docs/photo-search-runtime.json (size and SHA-256) and are checked before the
first load; nothing is downloaded here.
"""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import threading

from myai.app.configuration import ROOT, photo_model_directory

MANIFEST = ROOT / 'docs/photo-search-runtime.json'
FORMAT = 'myai-photo-search-runtime-v1'
DIMENSION = 768
IMAGE_SIZE = 224
# SigLIP 2 reads at most 64 tokens of a sentence; its tokenizer pads to them.
MAX_TOKENS = 64
# Few threads: indexing runs in the background and must not slow the PC down. A sentence uses them inside the
# model; photos are split between as many threads of the caller, so they run at the caller's priority.
THREADS = 2
# Two vectors every search needs, computed once (tools/photo_eval/directions.py): „background“, the mean of
# everyday words, and „screenshot“, from a photo towards a screenshot.
DIRECTIONS = Path(__file__).with_name('directions.json')
_ROLES = ('vision', 'text', 'tokenizer')
_lock = threading.Lock()
_encoder = None
_directions = {}


class ModelMissing(RuntimeError):
    """The model files are not set up (or do not match the manifest)."""


def manifest():
    data = json.loads(MANIFEST.read_text(encoding='utf-8'))
    if data.get('format') != FORMAT or data.get('dimension') != DIMENSION:
        raise ModelMissing('Ungültiges Modellmanifest')
    return data


def model_id():
    """Identity stored next to every vector: a new model or variant means new vectors."""
    data = manifest()
    return f"{data['model']}:{data['variant']}:{data['source']['revision'][:12]}"


def _files(directory=None):
    directory = Path(directory or photo_model_directory())
    base = directory.resolve()
    roles = {}
    for item in manifest()['files']:
        name, expected = item['path'], item['sha256']
        if not isinstance(name, str) or Path(name).name != name or name in ('.', '..'):
            raise ModelMissing('Ungültiger Modellpfad')
        if not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected):
            raise ModelMissing('Ungültiger Modellhash')
        path = directory / name
        if path.is_symlink() or path.resolve().parent != base or not path.is_file():
            raise ModelMissing('Modelldatei fehlt')
        if path.stat().st_size != item['bytes']:
            raise ModelMissing('Ungültige Modellgröße')
        if item.get('role') in _ROLES:
            roles[item['role']] = path
    if set(roles) != set(_ROLES):
        raise ModelMissing('Modelldateien fehlen')
    return roles


def verify_file(path):
    """The file is still exactly the one in the manifest (size and SHA-256); else ModelMissing."""
    path = Path(path)
    for item in manifest()['files']:
        if item['path'] == path.name:
            if path.is_symlink() or not path.is_file() or path.stat().st_size != item['bytes']:
                raise ModelMissing('Modelldatei fehlt')
            with path.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                    raise ModelMissing('Ungültiger Modellhash')
            return
    raise ModelMissing('Unbekannte Modelldatei')


def ready():
    """Whether the search can run here, without loading weights or using the network."""
    if os.environ.get('MYAI_RUNTIME') == 'android':
        return False
    if any(importlib.util.find_spec(name) is None for name in ('onnxruntime', 'numpy', 'tokenizers', 'PIL')):
        return False
    try:
        _files()
    except (ModelMissing, OSError, ValueError, KeyError):
        return False
    return True


def pixels(images):
    """SigLIP input: RGB, scaled to 224 x 224 (bilinear), values from -1 to 1."""
    import numpy as np
    from PIL import Image

    batch = np.empty((len(images), 3, IMAGE_SIZE, IMAGE_SIZE), dtype=np.float32)
    for index, image in enumerate(images):
        small = image.convert('RGB').resize((IMAGE_SIZE, IMAGE_SIZE), Image.Resampling.BILINEAR)
        batch[index] = (np.asarray(small, dtype=np.float32).transpose(2, 0, 1) / 127.5) - 1.0
    return batch


class Encoder:
    """Image and text towers of SigLIP 2; vectors are L2-normalised float32.

    Each tower is loaded on first use and can be unloaded when idle. The image tower has no threads of its
    own: it runs in the threads that call it, few photos at normal and many at low priority (photos/index.py).
    """

    def __init__(self, vision, text, tokenizer, threads=THREADS, verify=None):
        import numpy as np
        from tokenizers import Tokenizer

        self._paths = {'vision': vision, 'text': text}
        # Checks a tower's file against the manifest before every load (also after unloading).
        self._verify = verify
        self._threads = threads
        self._sessions = {}
        self._used = {}
        self._session_lock = threading.Lock()
        self._tokenizer = Tokenizer.from_file(str(tokenizer))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.enable_padding(pad_id=0, pad_token='<pad>', length=MAX_TOKENS)
        self._np = np

    def _session(self, tower):
        import time

        with self._session_lock:
            session = self._sessions.get(tower)
            if session is None:
                import onnxruntime as ort

                if self._verify is not None:
                    self._verify(self._paths[tower])

                ort.disable_telemetry_events()
                options = ort.SessionOptions()
                options.intra_op_num_threads = self._threads if tower == 'text' else 1
                options.inter_op_num_threads = 1
                options.log_severity_level = 3
                # Waiting model threads sleep instead of spinning on a core.
                options.add_session_config_entry('session.intra_op.allow_spinning', '0')
                session = ort.InferenceSession(str(self._paths[tower]), options, providers=['CPUExecutionProvider'])
                self._sessions[tower] = session
            self._used[tower] = time.monotonic()
            return session

    def unload_idle(self, seconds):
        """Free the memory of towers unused for that long (about 0.4 and 1.2 GB)."""
        import time

        with self._session_lock:
            for tower, used in list(self._used.items()):
                if time.monotonic() - used > seconds:
                    self._sessions.pop(tower, None)
                    self._used.pop(tower, None)

    def _normalise(self, vectors):
        vectors = vectors.astype(self._np.float32)
        return vectors / self._np.maximum(self._np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)

    def images(self, images, pool=None):
        """One vector per picture; pool: an executor whose THREADS threads share the work."""
        if not images:
            return self._np.zeros((0, DIMENSION), dtype=self._np.float32)
        session = self._session('vision')

        def run(some):
            return session.run(['pooler_output'], {'pixel_values': pixels(some)})[0]

        if pool is None:
            return self._normalise(run(images))
        step = -(-len(images) // self._threads)
        parts = [images[start : start + step] for start in range(0, len(images), step)]
        return self._normalise(self._np.concatenate(list(pool.map(run, parts))))

    def texts(self, texts):
        # The SigLIP 2 tokenizer is used in lower case.
        ids = [encoding.ids for encoding in self._tokenizer.encode_batch([text.lower() for text in texts])]
        output = self._session('text').run(['pooler_output'], {'input_ids': self._np.array(ids, dtype=self._np.int64)})[
            0
        ]
        return self._normalise(output)


def encoder():
    """The shared encoder; every file is checked against the manifest before it is loaded (the two large
    ones when their tower is first used, so the first photo does not wait for the text model)."""
    global _encoder
    with _lock:
        if _encoder is None:
            if os.environ.get('MYAI_RUNTIME') == 'android':
                raise ModelMissing('Fotosuche läuft noch nicht auf dem Handy')
            roles = _files()
            verify_file(roles['tokenizer'])
            _encoder = Encoder(roles['vision'], roles['text'], roles['tokenizer'], verify=verify_file)
        return _encoder


def mean_difference(words):
    """The mean vector of words['plus'] less the one of words['minus'], computed with the model."""
    import numpy as np

    zero = np.zeros(DIMENSION, dtype=np.float32)
    plus, minus = (encoder().texts(words[side]).mean(axis=0) if words[side] else zero for side in ('plus', 'minus'))
    return plus - minus


def direction(name):
    """One of DIRECTIONS: taken from the file, or computed when the file belongs to another model."""
    import numpy as np

    key = (model_id(), name)
    with _lock:
        vector = _directions.get(key)
    if vector is None:
        stored = json.loads(DIRECTIONS.read_text(encoding='utf-8'))
        words = stored['directions'][name]
        if stored['model'] == key[0]:
            vector = np.frombuffer(base64.b64decode(words['vector']), dtype=np.float16).astype(np.float32)
        else:
            vector = mean_difference(words)
        with _lock:
            _directions[key] = vector
    return vector


def unload_idle(seconds):
    """Free the towers nobody used for that long; the next use loads them again."""
    with _lock:
        loaded = _encoder
    if loaded is not None:
        loaded.unload_idle(seconds)
