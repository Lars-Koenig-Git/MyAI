"""Recognize speech with the installed Windows Whisper worker."""

import atexit
import struct

from myai.app.voice_process import WINDOWS_WHISPER_DIR, whisper_threads, windows_whisper_command
from myai.app.windows_voice_worker import WindowsVoiceWorker

_worker = WindowsVoiceWorker(
    lambda: windows_whisper_command(whisper_threads()),
    cwd=str(WINDOWS_WHISPER_DIR),
    response_limit=16 * 1024,
    failure='Lokale Spracherkennung ist fehlgeschlagen.',
)


def close():
    _worker.close()


def warmup(*, cancel=None):
    _worker.request(struct.pack('!I', 0), cancel)


def transcribe(samples, language, *, prompt='', cancel=None):
    # Packet: language letter, length of the recognition hint (2 bytes), the hint, 16-bit samples.
    hint = prompt.encode('utf-8')
    packet = language[:1].encode('ascii') + struct.pack('!H', len(hint)) + hint + samples
    return _worker.request(struct.pack('!I', len(packet)) + packet, cancel).decode('utf-8', errors='replace')


atexit.register(close)
