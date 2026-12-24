import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

from tools.android import voice_assets


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.mark.parametrize('voice', ['high', 'scratch-release', 'scratch-rebuilt', 'scratch-rebuilt-runtime', 'medium'])
def test_prepared_voice_inputs_are_pinned_and_staged_with_runtime_names(tmp_path, monkeypatch, voice):
    root = tmp_path / 'checkout'
    source = root / 'platforms/android'
    (source / 'voice_notices').mkdir(parents=True)
    (source / 'voice_notices/notice').write_text('notice')
    (source / 'voice_notices/ONNXRUNTIME-LICENSE.txt').write_text('old license')
    (source / 'voice_notices/ONNXRUNTIME-ThirdPartyNotices.txt').write_text('old notices')
    (source / 'voice_whisper').mkdir()
    (source / 'voice_whisper/WHISPER-LICENSE.txt').write_text('license')
    (source / 'LocalSpeech.java').write_text('java')
    prepared = tmp_path / 'prepared'
    prepared.mkdir()
    aar = prepared / 'renamed.aar'
    with zipfile.ZipFile(aar, 'w') as archive:
        archive.writestr('classes.jar', b'jar')
        archive.writestr('jni/x86_64/libsherpa-onnx-jni.so', b'native')
    thorsten = prepared / 'renamed.tar.bz2'
    with tarfile.open(thorsten, 'w:bz2') as archive:
        for name, content in {'de_DE-thorsten-high.onnx': b'voice', 'espeak-ng-data/de_dict': b'phonemes'}.items():
            info = tarfile.TarInfo(voice_assets.THORSTEN + '/' + name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    espeak_data = prepared / 'phoneme-data.tar.bz2'
    with tarfile.open(espeak_data, 'w:bz2') as archive:
        info = tarfile.TarInfo('espeak-ng-data/de_dict')
        info.size = len(b'phonemes')
        archive.addfile(info, io.BytesIO(b'phonemes'))
    espeak_pins = tmp_path / 'espeak-pins.json'
    rebuilt_espeak = voice in ('scratch-rebuilt', 'scratch-rebuilt-runtime', 'medium')
    espeak_pins.write_text(json.dumps({'output_sha256': digest(espeak_data) if rebuilt_espeak else 'unused'}))
    monkeypatch.setattr(voice_assets, 'ESPEAK_PINS', espeak_pins)
    model = prepared / 'model'
    model.write_bytes(b'model')
    kotlin = prepared / 'kotlin'
    kotlin.write_bytes(b'kotlin')
    whisper = prepared / 'whisper'
    whisper.write_bytes(b'whisper')
    card = prepared / 'card'
    card.write_text('model card')
    (root / 'docs').mkdir()
    (root / 'docs/voice-runtime.json').write_text(
        json.dumps(
            {
                'files': [
                    {'path': 'notices/MODEL_CARD.md', 'sha256': digest(card)},
                ]
            }
        )
    )
    monkeypatch.setattr(
        voice_assets,
        'PINS',
        {
            voice_assets.SHERPA: digest(aar),
            voice_assets.THORSTEN + '.tar.bz2': digest(thorsten),
            voice_assets.ESPEAK_DATA: digest(espeak_data) if voice == 'scratch-release' else 'unused',
            'ggml-small-q5_1.bin': digest(model),
            voice_assets.KOTLIN.name: digest(kotlin),
        },
    )
    monkeypatch.setattr(voice_assets, 'WHISPER', {'x86_64': digest(whisper)})
    work = tmp_path / 'work'
    work.mkdir()
    dist = tmp_path / 'dist'
    (dist / 'libs/x86_64').mkdir(parents=True)
    (dist / 'src/main/java/org/kivy/android').mkdir(parents=True)
    app = tmp_path / 'app'
    app.mkdir()
    kwargs = dict(aar=aar, model=model, kotlin=kotlin, whisper=whisper, model_card=card)
    drift_checks = [model, card]
    if voice != 'high':
        variant = 'medium' if voice == 'medium' else 'scratch'
        voice_dir = tmp_path / variant
        voice_dir.mkdir()
        voice_files = {'tokens.txt': b'tokens', 'MODEL_CARD': variant.encode()}
        if variant == 'medium':
            voice_files.update(
                {
                    'medium.onnx': b'medium voice',
                    'UPSTREAM-README.md': b'upstream readme',
                    'piper-settings.json': b'{"noise_scale": 0.5, "noise_w": 0.333, "length_scale": 1.0}',
                }
            )
        else:
            voice_files['voice.onnx'] = b'scratch voice'
        for name, content in voice_files.items():
            (voice_dir / name).write_bytes(content)
        pins = tmp_path / f'{variant}-pins.json'
        pins.write_text(json.dumps({'outputs': {name: digest(voice_dir / name) for name in voice_files}}))
        monkeypatch.setattr(voice_assets, variant.upper() + '_PINS', pins)
        kwargs.update({variant: voice_dir, 'espeak_data': espeak_data})
        drift_checks.extend(voice_dir / name for name in voice_files)
        drift_checks.append(espeak_data)
    else:
        kwargs['thorsten'] = thorsten
    with_runtime = voice in ('scratch-rebuilt-runtime', 'medium')
    runtime_libs = {'libsherpa-onnx-jni.so': b'new sherpa', 'libonnxruntime.so': b'new runtime'}
    runtime_notices = {'ONNXRUNTIME-LICENSE': b'new license', 'ONNXRUNTIME-ThirdPartyNotices.txt': b'new notices'}
    if with_runtime:
        runtime = tmp_path / 'runtime'
        (runtime / 'notices').mkdir(parents=True)
        for name, data in runtime_libs.items():
            (runtime / name).write_bytes(data)
        for name, data in runtime_notices.items():
            (runtime / 'notices' / name).write_bytes(data)
        runtime_pins = tmp_path / 'runtime-pins.json'
        runtime_pins.write_text(
            json.dumps(
                {
                    'outputs': {'x86_64': {name: digest(runtime / name) for name in runtime_libs}},
                    'notices': {name: digest(runtime / 'notices' / name) for name in runtime_notices},
                }
            )
        )
        monkeypatch.setattr(voice_assets, 'RUNTIME_PINS', runtime_pins)
        kwargs['runtime'] = runtime
        drift_checks.extend((runtime / 'libonnxruntime.so', runtime / 'notices/ONNXRUNTIME-LICENSE'))
    result = voice_assets.stage(root, tmp_path, 'x86_64', work, dist, app, digest, **kwargs)
    assert (app / 'runtime-assets/android-voice/ggml-small-q5_1.bin').read_bytes() == b'model'
    assert (dist / 'libs/x86_64/libmyai_whisper.so').read_bytes() == b'whisper'
    assert (work / voice_assets.KOTLIN.name).read_bytes() == b'kotlin'
    assert result['inputs'][str(aar)] == digest(aar)
    assert result['inputs'][str(card)] == digest(card)
    staged = app / 'runtime-assets/android-voice/thorsten'
    assert (staged / 'espeak-ng-data/de_dict').read_bytes() == b'phonemes'
    if voice != 'high':
        for name, content in voice_files.items():
            assert (staged / name).read_bytes() == content
        assert not (staged / 'de_DE-thorsten-high.onnx').exists()
        assert (staged / 'piper-settings.json').exists() == (variant == 'medium')
        assert (staged / 'voice.onnx').exists() == (variant == 'scratch')
        assert str(thorsten) not in result['inputs']
        assert result['inputs'][str(espeak_data)] == digest(espeak_data)
        assert result['tts_voice'] == 'thorsten-' + variant
        assert result[variant + '_pins_sha256'] == digest(pins)
        if rebuilt_espeak:
            assert result['espeak_data_build_pins_sha256'] == digest(espeak_pins)
        else:
            assert 'espeak_data_build_pins_sha256' not in result
    else:
        assert (staged / 'de_DE-thorsten-high.onnx').read_bytes() == b'voice'
    if with_runtime:
        for name, data in runtime_libs.items():
            assert (dist / 'libs/x86_64' / name).read_bytes() == data
        notices = app / 'runtime-assets/android-voice/notices'
        for name, data in runtime_notices.items():
            assert (notices / name).read_bytes() == data
        assert not (notices / 'ONNXRUNTIME-LICENSE.txt').exists()
        assert (notices / 'SHERPA-RUNTIME-BUILD-INPUTS.json').read_bytes() == runtime_pins.read_bytes()
        assert result['runtime_build_pins_sha256'] == digest(runtime_pins)
        assert result['onnxruntime_native_sha256'] == digest(runtime / 'libonnxruntime.so')
    else:
        assert (dist / 'libs/x86_64/libsherpa-onnx-jni.so').read_bytes() == b'native'
        assert not (dist / 'libs/x86_64/libonnxruntime.so').exists()

    for asset in drift_checks:
        original = asset.read_bytes()
        other_app = tmp_path / ('other-' + asset.name)
        other_app.mkdir()
        asset.write_bytes(b'drift')
        with pytest.raises(ValueError, match='asset missing or different'):
            voice_assets.stage(root, tmp_path, 'x86_64', work, dist, other_app, digest, **kwargs)
        asset.write_bytes(original)
