"""Android inference adapters behind the existing local voice routes."""

import base64
import ctypes
from functools import lru_cache
import io
import os
from pathlib import Path
import textwrap
import wave

from myai.app.configuration import ROOT

ASSETS = ROOT / 'runtime-assets/android-voice'
WHISPER_MODEL = ASSETS / 'ggml-small-q5_1.bin'
THORSTEN = ASSETS / 'thorsten'
CANCEL_CALLBACK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)
_thorsten = None
_warm_thorsten = None


def bind_thorsten():
    from jnius import autoclass

    # Resolve the Java app class on the Java-created Python host thread.
    # Python executor threads attach to the JVM with a different class loader.
    global _thorsten, _warm_thorsten
    adapter = autoclass('org.kivy.android.LocalSpeech')
    _thorsten = adapter.thorsten
    _warm_thorsten = adapter.warmThorsten


def readiness():
    directory = os.environ.get('MYAI_ANDROID_NATIVE_LIBS')
    if not directory:
        return False, False
    libraries = Path(directory)
    if (THORSTEN / 'medium.onnx').is_file():
        voice_model_available = (THORSTEN / 'piper-settings.json').is_file()
    else:
        voice_model_available = any((THORSTEN / name).is_file() for name in ('voice.onnx', 'de_DE-thorsten-high.onnx'))
    return (
        (libraries / 'libmyai_whisper.so').is_file() and WHISPER_MODEL.is_file(),
        (libraries / 'libsherpa-onnx-jni.so').is_file()
        and voice_model_available
        and all((THORSTEN / name).is_file() for name in ('tokens.txt', 'espeak-ng-data/de_dict')),
    )


@lru_cache(maxsize=1)
def _whisper():
    # Keep the model warm. The voice route owns a single processing slot
    # across cancellations and ensures the native context is never used twice.
    library = ctypes.CDLL(str(Path(os.environ['MYAI_ANDROID_NATIVE_LIBS']) / 'libmyai_whisper.so'))
    library.myai_whisper_create.argtypes = (ctypes.c_char_p,)
    library.myai_whisper_create.restype = ctypes.c_void_p
    library.myai_whisper_transcribe.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int16),
        ctypes.c_int,
        ctypes.c_char_p,
        CANCEL_CALLBACK,
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
    )
    library.myai_whisper_transcribe.restype = ctypes.c_int
    context = library.myai_whisper_create(os.fsencode(WHISPER_MODEL))
    if not context:
        raise RuntimeError('Whisper initialization failed')
    return library, context


def transcribe(samples, language, cancel):
    library, context = _whisper()
    count = len(samples) // 2
    pcm = (ctypes.c_int16 * count).from_buffer_copy(samples)
    output = ctypes.create_string_buffer(16 * 1024)
    aborted = CANCEL_CALLBACK(lambda _: int(cancel is not None and cancel.is_set()))
    result = library.myai_whisper_transcribe(
        context,
        pcm,
        count,
        language.encode('ascii'),
        aborted,
        None,
        output,
        len(output),
    )
    if result:
        raise RuntimeError('Whisper inference did not complete')
    return output.value.decode('utf-8', errors='replace')


def warmup(*, cancel=None):
    if cancel is None or not cancel.is_set():
        _whisper()


def warmup_reply(*, cancel=None):
    if _warm_thorsten is not None and (cancel is None or not cancel.is_set()):
        _warm_thorsten(str(THORSTEN))


def synthesize(text, cancel):
    # Most requests are one sentence. Bound unusually long phrases so a
    # disconnected request can release the slot between native calls.
    if _thorsten is None:
        raise RuntimeError('Thorsten adapter unavailable')
    frames = bytearray()
    for phrase in textwrap.wrap(text, width=240):
        if cancel is not None and cancel.is_set():
            raise RuntimeError('Synthesis cancelled')
        if not any(character.isalnum() for character in phrase):
            continue
        frames.extend(base64.b64decode(_thorsten(str(THORSTEN), phrase), validate=True))
        if len(frames) > 22050 * 120 * 2:
            raise RuntimeError('Synthesis output too long')
    if cancel is not None and cancel.is_set():
        raise RuntimeError('Synthesis cancelled')
    if not frames:
        raise RuntimeError('Synthesis produced no audio')
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setparams((1, 2, 22050, 0, 'NONE', 'not compressed'))
        audio.writeframes(frames)
    return output.getvalue()
