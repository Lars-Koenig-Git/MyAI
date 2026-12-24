"""Single local Piper synthesis; stdin and output path are supplied by MyAI."""

import sys
from pathlib import Path
import io
import json
import struct
import wave

# Started by file path in an isolated interpreter, so the repository root is added by hand.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from myai.app.configuration import desktop_install_root, desktop_voice_assets

ASSETS = desktop_voice_assets() / 'piper'
arguments = sys.argv[1:]
if sys.platform != 'win32' and desktop_install_root() is None:
    sys.path.insert(0, str(ASSETS / 'python'))
elif sys.platform == 'win32' and len(arguments) in (2, 4) and arguments[0] == '--serve':
    sys.path.insert(0, arguments.pop())
model = ASSETS / 'model/de_DE-thorsten-high.onnx'
if len(arguments) == 3 and arguments[:2] == ['--serve', '--voice']:
    # Another listed voice, checked by MyAI before this process started.
    from myai.app.voice_choices import model_file

    model = model_file(arguments.pop())
    arguments.pop()
    if model is None:
        raise ValueError('unknown voice')
import onnxruntime

onnxruntime.disable_telemetry_events()
from piper import PiperVoice

voice = PiperVoice.load(str(model))
if arguments == ['--serve']:
    # One loaded local voice, no files or retained conversation state. The
    # parent owns this process and kills it on a cancelled request or shutdown.
    while True:
        line = sys.stdin.buffer.readline(32001)
        if not line:
            break
        if not line.endswith(b'\n'):
            raise ValueError('input too long')
        if line == b'\n':
            sys.stdout.buffer.write(struct.pack('!I', 0))
            sys.stdout.buffer.flush()
            continue
        text = json.loads(line)
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError('invalid text')
        audio = io.BytesIO()
        with wave.open(audio, 'wb') as output:
            voice.synthesize_wav(text, output)
        payload = audio.getvalue()
        sys.stdout.buffer.write(struct.pack('!I', len(payload)))
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()
        del text, line, payload, audio, output
elif arguments == ['--wav-stdout']:
    text = sys.stdin.buffer.read(16001).decode('utf-8')
    if not text.strip() or len(text) > 4000:
        raise ValueError('invalid text')
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as output:
        voice.synthesize_wav(text, output)
    sys.stdout.buffer.write(audio.getvalue())
else:
    text = sys.stdin.read(16001)
    if len(text) > 16000:
        raise ValueError('input too long')
    with wave.open(sys.argv[1], 'wb') as output:
        voice.synthesize_wav(text, output)
