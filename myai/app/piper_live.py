"""Reuse the installed Piper voice between foreground sentences, not chats."""

import atexit
import json
import os
import selectors
import struct
import subprocess
import sys
import threading
import time

from myai.app.configuration import ROOT
from myai.app.voice_process import voice_execution
from myai.app.voice_process import windows_piper_live_command
from myai.app.windows_voice_worker import WindowsVoiceWorker

_lock = threading.Lock()
DEFAULT = 'thorsten'
# One warm worker per voice, at most two (a German and an English one).
_processes = {}
MAX_WAV_BYTES = 32 * 1024 * 1024
_windows = {} if os.name == 'nt' else None


def _windows_worker(voice):
    with _lock:
        worker = _windows.get(voice)
        if worker is None:
            while len(_windows) >= 2:
                _windows.pop(next(iter(_windows))).close()
            worker = _windows[voice] = WindowsVoiceWorker(
                lambda: windows_piper_live_command(None if voice == DEFAULT else voice),
                response_limit=MAX_WAV_BYTES,
                failure='Lokale Sprachausgabe ist fehlgeschlagen.',
                # Loading the voice is the long wait before the first word; it stays ready for a while.
                idle_seconds=15 * 60,
            )
        return worker


def _close_locked(voice=None):
    for key in [voice] if voice is not None else list(_processes):
        _stop(_processes.pop(key, None))


def _stop(process):
    if process is None:
        return
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    for pipe in (process.stdin, process.stdout):
        if pipe:
            pipe.close()


def close():
    if _windows is not None:
        for worker in _windows.values():
            worker.close()
        _windows.clear()
        return
    with _lock:
        _close_locked()


def close_voice(voice):
    """Stop the worker of one voice, e.g. before its files are removed."""
    if _windows is not None:
        with _lock:
            worker = _windows.pop(voice, None)
        if worker is not None:
            worker.close()
        return
    with _lock:
        _close_locked(voice)


def warmup(*, cancel=None, voice=DEFAULT):
    _request(b'\n', warmup=True, cancel=cancel, voice=voice)


def synthesize(text, *, cancel=None, voice=DEFAULT):
    request = (json.dumps(text, ensure_ascii=False) + '\n').encode('utf-8')
    return _request(request, warmup=False, cancel=cancel, voice=voice)


def _request(request, *, warmup, cancel, voice=DEFAULT):
    from myai.app.voice import VoiceError

    if _windows is not None:
        worker = _windows_worker(voice)
        audio = worker.request(request, cancel)
        if not warmup and (len(audio) < 44 or audio[:4] != b'RIFF' or audio[8:12] != b'WAVE'):
            close_voice(voice)
            raise VoiceError('Ungültige lokale Sprachausgabe.')
        return audio
    with _lock:
        try:
            if cancel is not None and cancel.is_set():
                raise VoiceError('Sprachverarbeitung wurde gestoppt.')
            _process = _processes.get(voice)
            if _process is None or _process.poll() is not None:
                _close_locked(voice)
                while len(_processes) >= 2:
                    _close_locked(next(iter(_processes)))
                chosen = [] if voice == DEFAULT else ['--voice', voice]
                with voice_execution():
                    _process = _processes[voice] = subprocess.Popen(
                        [sys.executable, '-I', '-B', str(ROOT / 'myai/app/piper_worker.py'), '--serve', *chosen],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        env={'PATH': '/usr/bin:/bin'},
                        start_new_session=True,
                        bufsize=0,
                    )
            # Model loading can stall before the worker reads stdin. Writing a
            # whole multibyte sentence to a blocking pipe would bypass both the
            # cancellation flag and timeout while holding the process lock.
            deadline = time.monotonic() + 90
            os.set_blocking(_process.stdin.fileno(), False)
            with selectors.DefaultSelector() as writable:
                writable.register(_process.stdin, selectors.EVENT_WRITE)
                sent = 0
                while sent < len(request):
                    if cancel is not None and cancel.is_set():
                        raise VoiceError('Sprachverarbeitung wurde gestoppt.')
                    if time.monotonic() >= deadline:
                        raise VoiceError('Lokale Sprachverarbeitung dauerte zu lange.')
                    if not writable.select(timeout=0.05):
                        continue
                    try:
                        sent += os.write(_process.stdin.fileno(), request[sent : sent + 4096])
                    except BlockingIOError:
                        continue
            del request
            with selectors.DefaultSelector() as selector:
                selector.register(_process.stdout, selectors.EVENT_READ)
                packet = bytearray()
                size = None
                while True:
                    if cancel is not None and cancel.is_set():
                        raise VoiceError('Sprachverarbeitung wurde gestoppt.')
                    if time.monotonic() >= deadline:
                        raise VoiceError('Lokale Sprachverarbeitung dauerte zu lange.')
                    if not selector.select(timeout=0.05):
                        continue
                    chunk = os.read(_process.stdout.fileno(), 65536)
                    if not chunk:
                        raise VoiceError('Lokale Sprachausgabe ist fehlgeschlagen.')
                    packet.extend(chunk)
                    if size is None and len(packet) >= 4:
                        size = struct.unpack('!I', packet[:4])[0]
                        if warmup and size == 0 and len(packet) == 4:
                            return b''
                        if warmup or size < 44 or size > MAX_WAV_BYTES:
                            raise VoiceError('Ungültige lokale Sprachausgabe.')
                    if size is not None and len(packet) >= size + 4:
                        if len(packet) != size + 4 or packet[4:8] != b'RIFF' or packet[12:16] != b'WAVE':
                            raise VoiceError('Ungültige lokale Sprachausgabe.')
                        return bytes(packet[4:])
        except BaseException as exc:
            _close_locked(voice)
            if isinstance(exc, (OSError, PermissionError)):
                raise VoiceError('Lokale Sprachausgabe konnte nicht gestartet werden.') from None
            raise


atexit.register(close)
