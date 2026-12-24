"""The Android meaning-search bridge must tokenize and embed exactly like the desktop.

Builds platforms/android/memory_recall for the host against the desktop
onnxruntime library and compares it with `tokenizers` and myai.memory_recall's
desktop encoder. Skipped where the model files are not set up.
"""

import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import zipfile

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/android'))
import memory_assets  # noqa: E402
from myai import memory_recall  # noqa: E402
from myai.app.android_recall import TABLE, Bridge  # noqa: E402

MODEL = ROOT / 'runtime-assets/memory/model'
AAR = ROOT / 'runtime-assets/android-memory' / memory_assets.ORT_AAR
DATA = ROOT / 'tools/memory_eval/de_synthetic.json'


def _texts():
    data = json.loads(DATA.read_text(encoding='utf-8'))
    texts = [query['q'] for query in data['queries']] + list(data['memories'].values())
    texts += [
        '',
        ' ',
        '  doppelte  Leerzeichen ',
        'Tab\tund\nZeilen\n\n',
        'Emoji 😀🎉, 漢字 und Ελληνικά',
        'Sondertoken <eos> mitten <|turn> drin<bos>',
        'nul\x00zeichen',
        'ß ẞ é é',
        'https://example.org/pfad?x=1&y=2',
        'lang ' * 400,
    ]
    rnd = random.Random(7)
    alphabet = 'abcdefghijklmnopqrstuvwxyzäöüßABCÄÖÜ 0123456789.,;:!?-_()[]{}<>|"\'/\\\n\t😀漢é€'
    texts += [''.join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 200))) for _ in range(500)]
    return texts


@pytest.fixture(scope='module')
def bridge(tmp_path_factory):
    import onnxruntime

    if not (MODEL / 'model_q4.onnx').is_file() or not AAR.is_file() or shutil.which('g++') is None:
        pytest.skip('Meaning-search model, onnxruntime AAR or host compiler not set up')
    work = tmp_path_factory.mktemp('recall-bridge')
    with zipfile.ZipFile(AAR) as archive:
        for member in archive.namelist():
            if member.startswith('headers/') and member.endswith('.h'):
                (work / Path(member).name).write_bytes(archive.read(member))
    library = next((Path(onnxruntime.__file__).parent / 'capi').glob('libonnxruntime.so.*'))
    # The wheel's library has the soname libonnxruntime.so.1.
    (work / 'libonnxruntime.so.1').symlink_to(library)
    output = work / 'libmyai_recall.so'
    subprocess.run(
        [
            'g++',
            '-O2',
            '-std=c++17',
            '-shared',
            '-fPIC',
            f'-I{work}',
            str(ROOT / 'platforms/android/memory_recall/recall_bridge.cpp'),
            str(work / 'libonnxruntime.so.1'),
            f'-Wl,-rpath,{work}',
            '-o',
            str(output),
        ],
        check=True,
        timeout=300,
    )
    shutil.copyfile(MODEL / 'tokenizer.json', work / 'tokenizer.json')
    (work / TABLE).write_bytes(memory_assets.tokenizer_table(work / 'tokenizer.json'))
    return Bridge(
        output,
        MODEL / 'model_q4.onnx',
        work / 'tokenizer.json',
        threads=2,
        max_tokens=memory_recall._MAX_MODEL_TOKENS,
    )


def test_native_tokenizer_matches_hugging_face(bridge):
    from tokenizers import Tokenizer

    reference = Tokenizer.from_file(str(MODEL / 'tokenizer.json'))
    reference.no_truncation()
    for text in _texts():
        for special in (False, True):
            assert (
                bridge.encode(text, add_special_tokens=special).ids
                == reference.encode(text, add_special_tokens=special).ids
            ), repr(text[:60])
        ids = reference.encode(text, add_special_tokens=False).ids
        for part in (ids, ids[: len(ids) // 2], ids[1:]):
            assert bridge.decode(part) == reference.decode(part, skip_special_tokens=True), repr(text[:60])


def test_native_vectors_match_the_desktop_encoder(bridge):
    texts = _texts()[:40] + ['lang ' * 400]
    desktop = memory_recall._Encoder().encode(texts, 10)
    native = memory_recall._AndroidEncoder(bridge).encode(texts, 10)
    assert native.shape == desktop.shape
    assert float(np.min(np.sum(native * desktop, axis=1))) > 0.9999


def test_table_belongs_to_its_tokenizer_and_is_intact(tmp_path, bridge):
    tokenizer = tmp_path / 'tokenizer.json'
    shutil.copyfile(MODEL / 'tokenizer.json', tokenizer)
    good = memory_assets.tokenizer_table(tokenizer)
    flipped = bytearray(good)
    flipped[-20] ^= 1  # a damaged body behind a correct tokenizer digest
    for table in (b'MYAITOK2' + b'\0' * 64, bytes(flipped), b'MYAITOK1' + good[8:]):
        (tmp_path / TABLE).write_bytes(table)
        with pytest.raises(ValueError, match='does not match'):
            Bridge(bridge._library._name, MODEL / 'model_q4.onnx', tokenizer, threads=1, max_tokens=256)


def test_native_calls_refuse_invalid_numbers(bridge):
    import ctypes

    library, handle = bridge._library, bridge._handle
    out = (ctypes.c_int32 * 4)()
    text = ctypes.create_string_buffer(8)
    assert library.myai_recall_tokens(handle, b'abc', -1, 1, out, 4) == -1
    assert library.myai_recall_tokens(handle, b'abc', 3, 1, out, -1) == -1
    assert library.myai_recall_tokens(handle, None, 3, 1, out, 4) == -1
    assert library.myai_recall_decode(handle, out, -1, text, 8) == -1
    assert library.myai_recall_decode(handle, out, 1, text, -5) == -1
    assert library.myai_recall_embed(handle, b'abc', -1, (ctypes.c_float * 768)()) == -1
    table = memory_assets.tokenizer_table(MODEL / 'tokenizer.json')
    for threads, max_tokens in ((1, 0), (1, 1), (0, 256)):
        assert not library.myai_recall_open(
            str(MODEL / 'model_q4.onnx').encode(), table, len(table), threads, max_tokens
        )
    with pytest.raises(ValueError, match='Invalid token id'):
        bridge.decode([2**32 + 5])


def test_table_is_deterministic_and_refuses_other_tokenizers(tmp_path):
    if not (MODEL / 'tokenizer.json').is_file():
        pytest.skip('Meaning-search model not set up')
    first = memory_assets.tokenizer_table(MODEL / 'tokenizer.json')
    assert first == memory_assets.tokenizer_table(MODEL / 'tokenizer.json')
    other = json.loads((MODEL / 'tokenizer.json').read_text(encoding='utf-8'))
    other['normalizer'] = {'type': 'NFC'}
    (tmp_path / 'tokenizer.json').write_text(json.dumps(other), encoding='utf-8')
    with pytest.raises(ValueError, match='Unsupported tokenizer'):
        memory_assets.tokenizer_table(tmp_path / 'tokenizer.json')
