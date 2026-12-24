import io
import os
import threading
import wave

import pytest

from myai.app import piper_live, voice


@pytest.fixture
def voice_set_up(monkeypatch):
    """The process is faked, so the test needs no voice files on this machine."""
    monkeypatch.setattr(voice, 'status', lambda: {'tts': True})


def test_live_voice_reuses_process_and_cancelling_clears_it():
    if not voice.status()['tts']:
        pytest.skip('local Piper assets not installed')
    piper_live.close()
    try:
        first = voice.synthesize_live('Eine erste synthetische Antwort.')
        process = piper_live._processes.get('thorsten')
        assert process is not None and process.poll() is None
        second = voice.synthesize_live('Und der nächste Satz.')
        assert piper_live._processes.get('thorsten') is process
        for payload in (first, second):
            with wave.open(io.BytesIO(payload)) as audio:
                assert audio.getnchannels() == 1 and audio.getnframes() > 0
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(voice.VoiceError, match='gestoppt'):
            voice.synthesize_live('Darf nicht gesprochen werden.', cancel=cancel)
        assert process.poll() is not None and piper_live._processes.get('thorsten') is None
    finally:
        piper_live.close()


def test_live_validation_rejects_before_waking_voice(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('must not start a voice process')

    monkeypatch.setattr(piper_live, 'synthesize', forbidden)
    for value in (None, '', '  ', 'x' * 4001):
        with pytest.raises(voice.VoiceError):
            voice.synthesize_live(value)


@pytest.mark.skipif(os.name == 'nt', reason='Linux Piper worker')
def test_speech_process_failure_does_not_poison_next_utterance(monkeypatch, voice_set_up):
    piper_live.close()

    def fail(*args, **kwargs):
        raise OSError('synthetic failure')

    monkeypatch.setattr(piper_live.subprocess, 'Popen', fail)
    with pytest.raises(voice.VoiceError, match='konnte nicht gestartet'):
        voice.synthesize_live('Ein synthetischer Test.')
    assert piper_live._processes.get('thorsten') is None


@pytest.mark.skipif(os.name == 'nt', reason='Linux Piper worker')
def test_cancellation_interrupts_full_stdin_pipe_before_worker_reads(monkeypatch, voice_set_up):
    import subprocess
    import sys
    import time

    piper_live.close()
    real_popen = subprocess.Popen
    processes = []

    def stalled(*args, **kwargs):
        process = real_popen(
            [sys.executable, '-I', '-c', 'import signal; signal.pause()'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            start_new_session=True,
        )
        # Match a small Linux pipe; a 4000-character UTF-8 sentence exceeds it.
        import fcntl

        fcntl.fcntl(process.stdin, fcntl.F_SETPIPE_SZ, 4096)
        processes.append(process)
        return process

    monkeypatch.setattr(piper_live.subprocess, 'Popen', stalled)
    cancel = threading.Event()
    timer = threading.Timer(0.15, cancel.set)
    started = time.monotonic()
    timer.start()
    try:
        with pytest.raises(voice.VoiceError, match='gestoppt'):
            voice.synthesize_live('漢' * 4000, cancel=cancel)
        assert time.monotonic() - started < 2
        assert processes[0].poll() is not None and piper_live._processes.get('thorsten') is None
    finally:
        timer.cancel()
        piper_live.close()
