"""Stage local meaning search into the APK. Called by the offline APK packager.

Copies the pinned EmbeddingGemma 2 files (docs/memory-runtime.json), writes the
compact tokenizer table the native bridge reads, builds
platforms/android/memory_recall against the pinned onnxruntime Android AAR and
adds libonnxruntime.so unless the voice runtime already brings the same file.
"""

import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import zipfile

ORT_AAR = 'onnxruntime-android-1.23.2.aar'
RUNTIME_PINS = Path(__file__).with_name('sherpa-runtime-inputs.json')
BRIDGE_FILES = ('recall_bridge.cpp', 'tokenizer.hpp')
LIBRARY = 'libmyai_recall.so'
TABLE = 'tokenizer.myai'
_TARGETS = {'x86_64': 'x86_64', 'arm64-v8a': 'aarch64'}


def tokenizer_table(tokenizer_json):
    """Compact, deterministic form of the Gemma BPE tokenizer for tokenizer.hpp."""
    raw = Path(tokenizer_json).read_bytes()
    data = json.loads(raw)
    model = data['model']
    if (
        model.get('type') != 'BPE'
        or not model.get('byte_fallback')
        or model.get('ignore_merges')
        or model.get('continuing_subword_prefix')
        or model.get('end_of_word_suffix')
        or data.get('normalizer') != {'type': 'Replace', 'pattern': {'String': ' '}, 'content': '▁'}
        or data.get('pre_tokenizer', {}).get('pattern') != {'String': ' '}
    ):
        # tokenizer.hpp implements exactly this tokenizer; anything else needs new code.
        raise ValueError('Unsupported tokenizer for the Android meaning-search bridge')
    vocab = model['vocab']
    pieces = [None] * (max(vocab.values()) + 1)
    for piece, index in vocab.items():
        pieces[index] = piece
    for added in data['added_tokens']:
        if pieces[added['id']] is None:
            pieces[added['id']] = added['content']
    out = bytearray(struct.pack('<I', len(pieces)))
    for piece in pieces:
        encoded = (piece or '').encode('utf-8')
        out += struct.pack('<H', len(encoded)) + encoded
    seen, merges = set(), []
    for left, right in model['merges']:
        pair = (vocab[left], vocab[right])
        if pair not in seen:  # the first rank of a repeated pair wins
            seen.add(pair)
            merges.append((*pair, vocab[left + right]))
    out += struct.pack('<I', len(merges))
    for row in merges:
        out += struct.pack('<III', *row)
    out += struct.pack('<I', len(data['added_tokens']))
    for added in data['added_tokens']:
        encoded = added['content'].encode('utf-8')
        out += struct.pack('<IBH', added['id'], int(added['special']), len(encoded)) + encoded
    out += struct.pack('<III', vocab['<bos>'], vocab['<eos>'], vocab['<unk>'])
    # Header: magic, SHA-256 of tokenizer.json, SHA-256 of the body (both checked on the device).
    return b'MYAITOK2' + hashlib.sha256(raw).digest() + hashlib.sha256(out).digest() + bytes(out)


def build_bridge(compiler, sources, headers, onnxruntime, output):
    """Compile the bridge; static C++ runtime, so only libonnxruntime.so is needed."""
    command = [
        str(compiler),
        '-O2',
        '-fstack-protector-strong',
        '-D_FORTIFY_SOURCE=2',
        '-std=c++17',
        '-shared',
        '-fPIC',
        '-static-libstdc++',
        f'-ffile-prefix-map={sources}=.',
        f'-I{headers}',
        str(sources / 'recall_bridge.cpp'),
        str(onnxruntime),
        '-Wl,--no-undefined',
        '-Wl,-z,relro',
        '-Wl,-z,now',
        '-Wl,-z,max-page-size=16384',
        '-o',
        str(output),
    ]
    subprocess.run(command, check=True, env={'PATH': '/usr/bin:/bin'}, timeout=600)


def _ort(root, arch, work, sha):
    pins = json.loads(RUNTIME_PINS.read_text(encoding='utf-8'))
    aar = root / 'runtime-assets/android-memory' / ORT_AAR
    if aar.is_symlink() or not aar.is_file() or sha(aar) != pins['onnxruntime']['aar_sha256']:
        raise ValueError('Pinned onnxruntime Android AAR missing or different: ' + str(aar))
    target = work / 'memory-onnxruntime'
    (target / 'headers').mkdir(parents=True)
    with zipfile.ZipFile(aar) as archive:
        for member in archive.namelist():
            if member.startswith('headers/') and member.endswith('.h') and Path(member).name == member[8:]:
                (target / member).write_bytes(archive.read(member))
        library = target / 'libonnxruntime.so'
        library.write_bytes(archive.read(f'jni/{arch}/libonnxruntime.so'))
    if sha(library) != pins['outputs'][arch]['libonnxruntime.so']:
        raise ValueError('onnxruntime library in the AAR differs from the pinned build')
    return target / 'headers', library, pins['outputs'][arch]['libonnxruntime.so']


def stage(root, ndk_bin, arch, work, distribution, app, sha):
    manifest_path = root / 'docs/memory-runtime.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    source = root / 'runtime-assets/memory/model'
    target = app / 'runtime-assets/memory/model'
    target.mkdir(parents=True)
    files = {}
    for row in manifest['files']:
        name = row['path']
        path = source / name
        if Path(name).name != name or path.is_symlink() or not path.is_file() or sha(path) != row['sha256']:
            raise ValueError('Meaning-search model file missing or different: ' + name)
        shutil.copyfile(path, target / name)
        files[name] = row['sha256']
    (target / TABLE).write_bytes(tokenizer_table(target / 'tokenizer.json'))

    bridge = root / 'platforms/android/memory_recall'
    for name in BRIDGE_FILES:
        if (bridge / name).is_symlink() or not (bridge / name).is_file():
            raise ValueError('Meaning-search bridge source missing: ' + name)
    headers, onnxruntime, onnxruntime_sha = _ort(root, arch, work, sha)
    libs = distribution / 'libs' / arch
    output = libs / LIBRARY
    if output.exists() or output.is_symlink():
        raise ValueError('Unexpected meaning-search library in the staged Android distribution')
    compiler = Path(ndk_bin) / f'{_TARGETS[arch]}-linux-android21-clang++'
    build_bridge(compiler, bridge, headers, onnxruntime, output)
    shared = libs / 'libonnxruntime.so'
    if shared.is_symlink():
        raise ValueError('Linked onnxruntime library in the staged Android distribution')
    if shared.exists():
        # The source-built voice runtime ships the same pinned file.
        if sha(shared) != onnxruntime_sha:
            raise ValueError('A different onnxruntime library is already staged')
    else:
        shutil.copyfile(onnxruntime, shared)
    return {
        'model': manifest['model'],
        'manifest_sha256': sha(manifest_path),
        'files': files,
        'tokenizer_table_sha256': sha(target / TABLE),
        'bridge_sources': {name: sha(bridge / name) for name in BRIDGE_FILES},
        'library_sha256': sha(output),
        'onnxruntime_sha256': onnxruntime_sha,
    }
