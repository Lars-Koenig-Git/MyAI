"""Stage pinned Android speech inputs. Called by the offline APK packager."""

import json
from pathlib import Path
import shutil
import tarfile
import zipfile

SHERPA = 'sherpa-onnx-static-link-onnxruntime-1.12.23.aar'
THORSTEN = 'vits-piper-de_DE-thorsten-high'
ESPEAK_DATA = 'espeak-ng-data.tar.bz2'
KOTLIN = Path(
    'cmdline-tools-19.0/cmdline-tools/lib/external/org/jetbrains/kotlin/kotlin-stdlib/2.1.0/kotlin-stdlib-2.1.0.jar'
)
PINS = {
    SHERPA: 'a051bbb75282302f9b2703001232a4a24a8badd5d42ce2e387fd5fcacb1f7960',
    THORSTEN + '.tar.bz2': 'dd4ed1b0d42c30a1a4862fc2b243e8044d52b8889c9ff3d1e99e92028888bc4a',
    ESPEAK_DATA: '4135ccf82e1f40613491c0874d4945ae9e9c7840933d8e25a6f9e003d9ebf533',
    'ggml-small-q5_1.bin': 'ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb',
    KOTLIN.name: 'd6f91b7b0f306cca299fec74fb7c34e4874d6f5ec5b925a0b4de21901e119c3f',
}
WHISPER = {
    'x86_64': 'd0aa48f65b432c1d5a1f2ee8693f07288aebbab91e38959c524e0ec18ef42f9e',
    'arm64-v8a': 'c2234757ef71fa78d915de2c8d54d943be9e7b544131b8d9bf8b077b90ac4bcb',
}
SCRATCH_PINS = Path(__file__).with_name('scratch-voice-inputs.json')
MEDIUM_PINS = Path(__file__).with_name('medium-voice-inputs.json')
ESPEAK_PINS = Path(__file__).with_name('espeak-data-inputs.json')
RUNTIME_PINS = Path(__file__).with_name('sherpa-runtime-inputs.json')


def _model_card_pin(root):
    manifest = json.loads((root / 'docs/voice-runtime.json').read_text(encoding='utf-8'))
    (digest,) = (item['sha256'] for item in manifest['files'] if item['path'] == 'notices/MODEL_CARD.md')
    return digest


def stage(
    root,
    tools,
    arch,
    work,
    distribution,
    app,
    sha,
    *,
    aar=None,
    thorsten=None,
    model=None,
    kotlin=None,
    whisper=None,
    model_card=None,
    scratch=None,
    espeak_data=None,
    runtime=None,
    medium=None,
):
    prepared = medium if medium is not None else scratch
    if sum(choice is not None for choice in (thorsten, scratch, medium)) > 1:
        raise ValueError('Choose one Thorsten voice archive or prepared voice directory')
    if prepared is None and espeak_data is not None:
        raise ValueError('Standalone eSpeak data requires a prepared Thorsten voice')
    cache = root / 'runtime-assets/android-voice'
    speech = app / 'runtime-assets/android-voice'
    speech.mkdir(parents=True)
    source = root / 'platforms/android'
    libs = distribution / 'libs' / arch
    # The p4a --add-jar copier expects its destination to be a directory.
    (distribution / 'src/main/libs').mkdir(exist_ok=True)
    whisper = Path(whisper) if whisper is not None else cache / 'whisper' / arch / 'libmyai_whisper.so'
    model = Path(model) if model is not None else root / 'runtime-assets/voice/ggml-small-q5_1.bin'
    kotlin = Path(kotlin) if kotlin is not None else tools / KOTLIN
    aar = Path(aar) if aar is not None else cache / SHERPA
    archive_name, archive_path = (
        (ESPEAK_DATA, espeak_data) if prepared is not None else (THORSTEN + '.tar.bz2', thorsten)
    )
    tts = Path(archive_path) if archive_path is not None else cache / archive_name
    model_card = Path(model_card) if model_card is not None else root / 'docs/voice-notices/MODEL_CARD.md'
    tts_hashes = {PINS[archive_name]}
    inputs = [
        (aar, {PINS[SHERPA]}),
        (tts, tts_hashes),
        (model, {PINS['ggml-small-q5_1.bin']}),
        (kotlin, {PINS[KOTLIN.name]}),
        (whisper, {WHISPER[arch]}),
        (model_card, {_model_card_pin(root)}),
    ]
    runtime_libs = {}
    runtime_notices = {}
    if runtime is not None:
        runtime = Path(runtime)
        if runtime.is_symlink() or not runtime.is_dir() or (runtime / 'notices').is_symlink():
            raise ValueError('Missing or linked prepared Android voice runtime directory')
        runtime_pins = json.loads(RUNTIME_PINS.read_text(encoding='utf-8'))
        runtime_libs = runtime_pins['outputs'][arch]
        runtime_notices = runtime_pins['notices']
        inputs.extend((runtime / name, {digest}) for name, digest in runtime_libs.items())
        inputs.extend((runtime / 'notices' / name, {digest}) for name, digest in runtime_notices.items())
    voice_outputs = {}
    if prepared is not None:
        prepared = Path(prepared)
        if prepared.is_symlink() or not prepared.is_dir():
            raise ValueError('Missing or linked prepared Thorsten voice directory')
        voice_manifest = MEDIUM_PINS if medium is not None else SCRATCH_PINS
        voice_pins = json.loads(voice_manifest.read_text(encoding='utf-8'))['outputs']
        espeak_build_sha = json.loads(ESPEAK_PINS.read_text(encoding='utf-8'))['output_sha256']
        tts_hashes.add(espeak_build_sha)
        voice_outputs = {name: prepared / name for name in voice_pins}
        inputs.extend((path, {voice_pins[name]}) for name, path in voice_outputs.items())
    verified = {}
    for path, expected in inputs:
        digest = sha(path) if not path.is_symlink() and path.is_file() else None
        if digest not in expected:
            raise ValueError('Android voice asset missing or different: ' + str(path))
        verified[path] = digest

    jar = work / 'sherpa-onnx-1.12.23.jar'
    sherpa = libs / 'libsherpa-onnx-jni.so'
    aar_members = [('classes.jar', jar)]
    if runtime is None:
        aar_members.append((f'jni/{arch}/{sherpa.name}', sherpa))
    with zipfile.ZipFile(aar) as archive:
        for member, target in aar_members:
            with archive.open(member) as entry, target.open('xb') as output:
                shutil.copyfileobj(entry, output)
    for name, digest in runtime_libs.items():
        with (runtime / name).open('rb') as entry, (libs / name).open('xb') as output:
            shutil.copyfileobj(entry, output)
        if sha(libs / name) != digest:
            raise ValueError('Prepared Android voice runtime changed during packaging: ' + name)
    shutil.copyfile(whisper, libs / 'libmyai_whisper.so')
    shutil.copyfile(model, speech / 'ggml-small-q5_1.bin')
    shutil.copyfile(kotlin, work / KOTLIN.name)
    staged_voice = speech / 'thorsten'
    archive_root = 'espeak-ng-data' if prepared is not None else THORSTEN
    destination = staged_voice if prepared is not None else speech
    with tarfile.open(tts) as archive:
        for member in archive:
            relative = Path(member.name)
            if not relative.parts or relative.parts[0] != archive_root or not (member.isdir() or member.isfile()):
                raise ValueError('Unexpected Android speech archive member')
            if relative.name.endswith('.wav'):
                continue
            archive.extract(member, destination, filter='data')
    if prepared is None:
        (speech / THORSTEN).rename(staged_voice)
    elif not (staged_voice / 'espeak-ng-data/de_dict').is_file():
        raise ValueError('Prepared Thorsten voice requires German eSpeak data')
    for name, path in voice_outputs.items():
        target = staged_voice / name
        shutil.copyfile(path, target)
        if sha(target) != voice_pins[name]:
            raise ValueError('Prepared Thorsten voice input changed during packaging: ' + name)
    target = distribution / 'src/main/java/org/kivy/android/LocalSpeech.java'
    shutil.copyfile(source / target.name, target)
    notices = speech / 'notices'
    shutil.copytree(source / 'voice_notices', notices)
    if runtime is not None:
        (notices / 'ONNXRUNTIME-LICENSE.txt').unlink(missing_ok=True)
        for name, digest in runtime_notices.items():
            shutil.copyfile(runtime / 'notices' / name, notices / name)
            if sha(notices / name) != digest:
                raise ValueError('Prepared Android voice notice changed during packaging: ' + name)
        shutil.copyfile(RUNTIME_PINS, notices / 'SHERPA-RUNTIME-BUILD-INPUTS.json')
    shutil.copyfile(source / 'voice_whisper/WHISPER-LICENSE.txt', notices / 'WHISPER-LICENSE.txt')
    shutil.copyfile(model_card, notices / 'WHISPER-MODEL_CARD.md')
    result = {
        'inputs': {
            str(path.relative_to(root) if path.is_relative_to(root) else path): digest
            for path, digest in verified.items()
        },
        'java_sha256': sha(target),
        'classes_sha256': sha(jar),
        'sherpa_native_sha256': sha(sherpa),
        'staging_tool_sha256': sha(__file__),
    }
    if runtime is not None:
        result['runtime_build_pins_sha256'] = sha(RUNTIME_PINS)
        result['onnxruntime_native_sha256'] = runtime_libs['libonnxruntime.so']
    if prepared is not None:
        variant = 'medium' if medium is not None else 'scratch'
        result['tts_voice'] = 'thorsten-' + variant
        result[variant + '_pins_sha256'] = sha(voice_manifest)
        if verified[tts] == espeak_build_sha:
            result['espeak_data_build_pins_sha256'] = sha(ESPEAK_PINS)
    return result
