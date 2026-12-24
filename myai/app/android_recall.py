"""ctypes adapter for the Android meaning-search bridge (platforms/android/memory_recall).

The APK ships libmyai_recall.so, libonnxruntime.so and the EmbeddingGemma 2 files;
this module offers the same encode/decode surface that myai.memory_recall uses
from the desktop `tokenizers` and `onnxruntime` packages.
"""

import ctypes
import hashlib
import os
from pathlib import Path
import threading

LIBRARY = 'libmyai_recall.so'
TABLE = 'tokenizer.myai'
MAGIC = b'MYAITOK2'
_DIMENSION = 768
_INT_MAX = 2**31 - 1


def library_path():
    """The bundled bridge, or None outside an Android build that has it."""
    if os.environ.get('MYAI_RUNTIME') != 'android':
        return None
    directory = os.environ.get('MYAI_ANDROID_NATIVE_LIBS')
    if not directory:
        return None
    path = Path(directory) / LIBRARY
    try:
        return path if path.is_file() and not path.is_symlink() else None
    except OSError:
        return None


def table_bytes(tokenizer_json):
    """The verified tokenizer table next to tokenizer.json; both digests in its header must match."""
    with Path(tokenizer_json).open('rb') as source:
        expected = hashlib.file_digest(source, 'sha256').digest()
    data = Path(tokenizer_json).with_name(TABLE).read_bytes()
    if (
        len(data) <= 72
        or len(data) > _INT_MAX
        or data[:8] != MAGIC
        or data[8:40] != expected
        or data[40:72] != hashlib.sha256(data[72:]).digest()
    ):
        raise ValueError('Tokenizer table does not match tokenizer.json')
    return data


def _load(path):
    library = ctypes.CDLL(str(path))
    library.myai_recall_open.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int)
    library.myai_recall_open.restype = ctypes.c_void_p
    library.myai_recall_close.argtypes = (ctypes.c_void_p,)
    library.myai_recall_close.restype = None
    library.myai_recall_tokens.argtypes = (
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.c_int,
    )
    library.myai_recall_tokens.restype = ctypes.c_int
    library.myai_recall_decode.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int32),
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    )
    library.myai_recall_decode.restype = ctypes.c_int
    library.myai_recall_embed.argtypes = (
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_float),
    )
    library.myai_recall_embed.restype = ctypes.c_int
    return library


class _Encoding:
    def __init__(self, ids):
        self.ids = ids


class Bridge:
    """One native model and tokenizer; calls are serialized."""

    def __init__(self, library, model, tokenizer_json, *, threads, max_tokens):
        # The native side gets exactly the bytes checked here, never the file path.
        table = table_bytes(tokenizer_json)
        self._library = _load(library)
        self._handle = self._library.myai_recall_open(
            str(model).encode(), table, len(table), int(threads), int(max_tokens)
        )
        if not self._handle:
            raise ValueError('Native meaning-search model could not be opened')
        self._lock = threading.Lock()

    def encode(self, text, add_special_tokens=True):
        data = text.encode('utf-8')
        if len(data) > _INT_MAX // 2:
            raise ValueError('Text too long for the native tokenizer')
        capacity = len(data) + 8
        while True:
            buffer = (ctypes.c_int32 * capacity)()
            with self._lock:
                count = self._library.myai_recall_tokens(
                    self._handle, data, len(data), int(add_special_tokens), buffer, capacity
                )
            if count < 0:
                raise ValueError('Native tokenizer failed')
            if count <= capacity:
                return _Encoding(list(buffer[:count]))
            capacity = count

    def decode(self, ids, skip_special_tokens=True):
        if not skip_special_tokens:
            raise ValueError('The native tokenizer always skips special tokens')
        # ctypes would silently wrap out-of-range integers.
        if len(ids) > _INT_MAX // 32 or any(not 0 <= int(i) <= _INT_MAX for i in ids):
            raise ValueError('Invalid token id')
        array = (ctypes.c_int32 * len(ids))(*ids)
        capacity = 16 * len(ids) + 16
        while True:
            buffer = ctypes.create_string_buffer(capacity)
            with self._lock:
                size = self._library.myai_recall_decode(self._handle, array, len(ids), buffer, capacity)
            if size < 0:
                raise ValueError('Native tokenizer failed')
            if size <= capacity:
                return buffer.raw[:size].decode('utf-8')
            capacity = size

    def embed(self, prompts, np):
        result = np.empty((len(prompts), _DIMENSION), dtype=np.float32)
        out = (ctypes.c_float * _DIMENSION)()
        for row, prompt in enumerate(prompts):
            data = prompt.encode('utf-8')
            if len(data) > _INT_MAX:
                raise ValueError('Text too long for the native model')
            with self._lock:
                code = self._library.myai_recall_embed(self._handle, data, len(data), out)
            if code != 0:
                raise ValueError('Native meaning-search model failed')
            result[row] = np.frombuffer(out, dtype=np.float32, count=_DIMENSION)
        return result
