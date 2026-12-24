import io
import math
import os
import struct
import subprocess
from pathlib import Path
import wave

import pytest

from myai.app import voice
from myai.app import voice_process


def replace_transcription(monkeypatch, run):
    if os.name == 'nt':
        from myai.app import whisper_windows

        monkeypatch.setattr(
            whisper_windows, 'transcribe', lambda samples, language, **kw: run(samples, language, **kw).decode()
        )
    else:
        monkeypatch.setattr(voice, '_run', run)


def wav(seconds=1, rate=16000, signal=False):
    data = io.BytesIO()
    with wave.open(data, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        samples = bytearray(b'\0\0' * (rate * seconds))
        if signal:
            for i in range(rate * seconds):
                struct.pack_into('<h', samples, i * 2, int(1000 * math.sin(2 * math.pi * 440 * i / rate)))
        audio.writeframes(samples)
    return data.getvalue()


def test_invalid_audio_is_rejected_before_running(monkeypatch):
    replace_transcription(monkeypatch, lambda *a, **k: pytest.fail('unexpected process'))
    for data in (b'not a wav', wav(rate=8000), wav(seconds=31)):
        with pytest.raises(voice.VoiceError):
            voice.transcribe(data)
    with pytest.raises(voice.VoiceError):
        voice.transcribe(wav(), 'eng')
    with pytest.raises(voice.VoiceError, match='8 Sekunden'):
        voice.transcribe(wav(seconds=9, signal=True), standby=True)


def test_android_medium_voice_requires_its_packaged_parameters(monkeypatch, tmp_path):
    from myai.app import voice_android

    monkeypatch.setenv('MYAI_ANDROID_NATIVE_LIBS', str(tmp_path))
    monkeypatch.setattr(voice_android, 'THORSTEN', tmp_path)
    (tmp_path / 'espeak-ng-data').mkdir()
    for name in ('libsherpa-onnx-jni.so', 'tokens.txt', 'espeak-ng-data/de_dict', 'voice.onnx'):
        (tmp_path / name).touch()
    assert voice_android.readiness()[1]
    (tmp_path / 'medium.onnx').touch()
    assert not voice_android.readiness()[1]
    (tmp_path / 'piper-settings.json').touch()
    assert voice_android.readiness()[1]


def test_android_warmups_load_models_without_recognizing_or_synthesizing(monkeypatch):
    from threading import Event
    from myai.app import voice_android

    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setattr(voice_android, 'readiness', lambda: (True, True))
    calls = []
    monkeypatch.setattr(voice_android, '_whisper', lambda: calls.append('whisper'))
    monkeypatch.setattr(voice_android, '_warm_thorsten', lambda path: calls.append(path))
    monkeypatch.setattr(voice_android, '_thorsten', lambda *_: pytest.fail('warmup should not synthesize audio'))
    cancel = Event()
    voice.warmup(cancel=cancel)
    voice.warmup_reply(cancel=cancel)
    cancel.set()
    voice.warmup(cancel=cancel)
    voice.warmup_reply(cancel=cancel)
    assert calls == ['whisper', str(voice_android.THORSTEN)]


@pytest.mark.skipif(os.name == 'nt', reason='Linux CLI receives audio via stdin')
@pytest.mark.parametrize(('standby', 'seconds', 'threads'), [(True, 1, '4'), (False, 12, '4')])
def test_linux_audio_is_passed_to_whisper_without_a_file(monkeypatch, tmp_path, standby, seconds, threads):
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True})
    monkeypatch.setattr(voice, 'whisper_threads', lambda: 8)
    monkeypatch.setattr(voice, '_temp_root', lambda: pytest.fail('recording must never need a temporary file'))
    monkeypatch.setattr(voice_process, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice_process, '_verify', lambda _: None)
    data = wav(seconds=seconds, signal=True)

    def run(argv, **kwargs):
        assert argv[argv.index('-f') + 1] == '-'
        assert argv[-1] == '-otxt'
        assert argv[argv.index('-t') + 1] == threads
        assert argv[argv.index('-bs') + 1] == argv[argv.index('-bo') + 1] == '1'
        assert kwargs['stdin'].read() == data
        with voice_process.voice_execution():
            voice_process.audit_voice_process((argv[0], argv, None, kwargs['env']))
        return b'Jarvis.'

    monkeypatch.setattr(voice, '_run', run)
    assert voice.transcribe(data, standby=standby) == 'Jarvis.'
    assert not list(tmp_path.iterdir())


def test_temp_audio_cleanup_and_private_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True, 'tts': True})

    def run(args, **kwargs):
        if str(voice.PIPER_WORKER) in args:
            assert kwargs['input'] == 'Hallo'.encode()
            if os.name == 'nt':
                assert args == voice_process.windows_piper_command()
                return wav()
            path = Path(args[-1])
            assert path.stat().st_mode & 0o777 == 0o600
            path.write_bytes(wav())
            return b''
        pytest.fail('unexpected process')

    monkeypatch.setattr(voice, '_run', run)
    assert voice.synthesize('Hallo').startswith(b'RIFF')
    assert_no_audio_files(tmp_path)


def assert_no_audio_files(data):
    temporary = data / 'voice-tmp'
    if os.name == 'nt':
        assert not temporary.exists()
    else:
        assert not temporary.exists() or not list(temporary.iterdir())


@pytest.mark.parametrize(('cpus', 'expected'), [(1, 1), (2, 2), (4, 4), (8, 8), (22, 8)])
def test_whisper_threads_respect_affinity_and_cap(monkeypatch, cpus, expected):
    monkeypatch.setattr(voice_process.os, 'sched_getaffinity', lambda _: set(range(cpus)), raising=False)
    assert voice_process.whisper_threads() == expected


def test_whisper_threads_fallback_when_affinity_unavailable(monkeypatch):
    def unavailable(_):
        raise OSError('unavailable')

    monkeypatch.setattr(voice_process.os, 'sched_getaffinity', unavailable, raising=False)
    monkeypatch.setattr(voice_process.os, 'cpu_count', lambda: 2)
    assert voice_process.whisper_threads() == 2
    monkeypatch.setattr(voice_process.os, 'cpu_count', lambda: None)
    assert voice_process.whisper_threads() == 4


def test_short_whisper_context_keeps_full_window_for_long_turns():
    assert voice_process.whisper_audio_context(5 * 16000) == 768
    assert voice_process.whisper_audio_context(5 * 16000 + 1) == 0


@pytest.mark.skipif(os.name == 'nt', reason='Linux OpenMP thread cap')
@pytest.mark.parametrize('language', ['en', 'auto'])
def test_linux_multilingual_transcription_uses_four_threads_at_most(monkeypatch, tmp_path, language):
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice, 'whisper_threads', lambda: 8)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True})

    def transcribe(argv, **_):
        assert argv[argv.index('-l') + 1] == language
        assert argv[argv.index('-t') + 1] == '4'
        assert argv[-3:] == ['-ac', '768', '-otxt']
        return b'Open my calendar.'

    monkeypatch.setattr(voice, '_run', transcribe)
    assert voice.transcribe(wav(signal=True), language) == 'Open my calendar.'


def test_whisper_thread_choice_matches_process_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(voice_process.os, 'sched_getaffinity', lambda _: set(range(22)), raising=False)
    monkeypatch.setattr(voice_process, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice_process, '_verify', lambda _: None)
    monkeypatch.setattr(voice_process, 'verify_windows_whisper', lambda: None)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True})
    if os.name == 'nt':
        command = voice_process.windows_whisper_command(voice_process.whisper_threads())
        monkeypatch.setattr(
            voice_process.os, 'sched_getaffinity', lambda _: pytest.fail('queried twice'), raising=False
        )
        assert command[-1] == '8'

        def audit(args, cwd):
            with voice_process.voice_execution():
                voice_process.audit_voice_process(
                    (args[0], subprocess.list2cmdline(args), str(cwd), voice_process.windows_voice_environment())
                )

        directory = voice_process.WINDOWS_WHISPER_DIR
        audit(command, directory)
        for invalid in ('0', '-1', '64', '08', '8 --help'):
            with pytest.raises(PermissionError):
                audit(command[:-1] + [invalid], directory)
        with pytest.raises(PermissionError):
            audit(command, tmp_path)
        with pytest.raises(PermissionError):
            audit(command[:-2] + [str(tmp_path / 'other.py'), '8'], directory)
        return

    def audit(argv, kwargs):
        voice_process.audit_voice_process((argv[0], argv, kwargs.get('cwd'), kwargs['env']))

    def run(argv, **kwargs):
        assert argv[argv.index('-t') + 1] == '4'
        # A later CPU-affinity change must not invalidate the chosen bounded
        # process arguments or trigger a second hardware query in the guard.
        monkeypatch.setattr(
            voice_process.os, 'sched_getaffinity', lambda _: pytest.fail('queried twice'), raising=False
        )
        with voice_process.voice_execution():
            audit(argv, kwargs)
        for invalid in ('0', '-1', '64', '08', '8 --help'):
            altered = list(argv)
            altered[altered.index('-t') + 1] = invalid
            with voice_process.voice_execution(), pytest.raises(PermissionError):
                audit(altered, kwargs)
        beam = list(argv)
        beam[beam.index('-bs') + 1] = '5'
        for altered in (argv[:-2] + ['769', '-otxt'], argv + ['--help'], beam):
            with voice_process.voice_execution(), pytest.raises(PermissionError):
                audit(altered, kwargs)
        return b'Hallo'

    monkeypatch.setattr(voice, '_run', run)
    assert voice.transcribe(wav(signal=True)) == 'Hallo'


def test_cleanup_on_error(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True, 'tts': True})

    def fail(*args, **kwargs):
        raise voice.VoiceError('failed')

    replace_transcription(monkeypatch, fail)
    with pytest.raises(voice.VoiceError):
        voice.transcribe(wav(signal=True))
    assert_no_audio_files(tmp_path)


def test_cancel_stops_real_whisper_and_removes_audio(monkeypatch, tmp_path):
    import threading

    if not voice.status()['stt']:
        pytest.skip('local voice assets are not installed')
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    cancel = threading.Event()
    original = subprocess.Popen
    processes = []

    def start(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        cancel.set()
        return process

    monkeypatch.setattr(voice.subprocess, 'Popen', start)
    with pytest.raises(voice.VoiceError, match='gestoppt'):
        voice.transcribe(wav(signal=True), cancel=cancel)
    assert processes and processes[0].poll() is not None
    assert_no_audio_files(tmp_path)


@pytest.mark.skipif(os.name != 'nt', reason='native Windows Whisper worker')
def test_windows_whisper_reuse_cancel_and_idle_cleanup(monkeypatch):
    import threading
    from myai.app import whisper_windows

    if not voice.status()['stt']:
        pytest.skip('local Windows voice assets are not installed')
    whisper_windows.close()
    try:
        voice.warmup()
        worker = whisper_windows._worker.process
        voice.warmup()
        assert whisper_windows._worker.process is worker and worker.poll() is None

        cancel = threading.Event()
        exchange = whisper_windows._worker._exchange

        def stop_at_exchange(*args):
            cancel.set()
            exchange(*args)

        with monkeypatch.context() as patch:
            patch.setattr(whisper_windows._worker, '_exchange', stop_at_exchange)
            with pytest.raises(voice.VoiceError, match='gestoppt'):
                voice.transcribe(wav(signal=True), cancel=cancel)
        assert worker.poll() is not None

        monkeypatch.setattr(whisper_windows._worker, 'idle_seconds', 0.1)
        voice.warmup()
        next_worker = whisper_windows._worker.process
        assert next_worker is not worker
        next_worker.wait(timeout=4)
        assert whisper_windows._worker.process is None
    finally:
        whisper_windows.close()


@pytest.mark.skipif(os.name != 'nt', reason='native Windows Piper worker')
def test_windows_piper_reuse_cancel_and_idle_cleanup(monkeypatch):
    import threading
    from myai.app import piper_live

    if not voice.status()['tts']:
        pytest.skip('local Windows Piper assets are not installed')
    piper_live.close()
    worker = piper_live._windows_worker('thorsten')
    try:
        voice.warmup_reply()
        original = worker.process
        assert voice.synthesize_live('Der Termin ist morgen.').startswith(b'RIFF')
        assert worker.process is original and original.poll() is None
        event = threading.Event()
        exchange = worker._exchange

        def cancel_during_io(*args):
            event.set()
            exchange(*args)

        with monkeypatch.context() as patch:
            patch.setattr(worker, '_exchange', cancel_during_io)
            with pytest.raises(voice.VoiceError, match='gestoppt'):
                voice.synthesize_live('Die alte Antwort wird abgebrochen.', cancel=event)
        assert original.poll() is not None
        monkeypatch.setattr(worker, 'idle_seconds', 0.1)
        assert voice.synthesize_live('Hier ist die neue Antwort.').startswith(b'RIFF')
        replacement = worker.process
        assert replacement is not None and replacement is not original
        replacement.wait(timeout=4)
        assert worker.process is None
    finally:
        worker.close()


@pytest.mark.skipif(os.name == 'nt', reason='Linux Piper worker')
def test_linux_piper_warmup_reuses_worker_and_cancel_closes_it(monkeypatch):
    import threading
    from myai.app import piper_live

    if not voice.status()['tts']:
        pytest.skip('local Linux Piper assets are not installed')
    piper_live.close()
    try:
        voice.warmup_reply()
        worker = piper_live._processes.get('thorsten')
        assert worker is not None and worker.poll() is None
        voice.warmup_reply()
        assert voice.synthesize_live('Der Termin ist morgen.').startswith(b'RIFF')
        assert piper_live._processes.get('thorsten') is worker

        cancel = threading.Event()
        write = os.write

        def stop_after_write(descriptor, data):
            written = write(descriptor, data)
            if descriptor == worker.stdin.fileno():
                cancel.set()
            return written

        with monkeypatch.context() as patch:
            patch.setattr(os, 'write', stop_after_write)
            with pytest.raises(voice.VoiceError, match='gestoppt'):
                voice.warmup_reply(cancel=cancel)
        assert worker.poll() is not None
        assert voice.synthesize_live('Hier ist die neue Antwort.').startswith(b'RIFF')
        assert piper_live._processes.get('thorsten') is not worker
    finally:
        piper_live.close()


def test_disconnect_keeps_slot_until_thread_finishes(monkeypatch):
    import asyncio
    import threading
    import sys

    from myai.app import voice_routes

    async def scenario():
        monkeypatch.setattr(voice_routes, '_recognition', asyncio.Semaphore(1))
        entered, release = threading.Event(), threading.Event()
        second_entered = threading.Event()

        def slow(*, cancel):
            entered.set()
            release.wait(3)
            assert cancel.is_set()

        def second(*, cancel):
            second_entered.set()
            return 'done'

        class Request:
            def __init__(self, disconnect):
                self.disconnect = disconnect

            async def receive(self):
                while not self.disconnect or not entered.is_set():
                    await asyncio.sleep(0.01)
                return {'type': 'http.disconnect'}

        first = asyncio.create_task(voice_routes._execute(Request(True), 'stt', slow))
        try:
            with pytest.raises(voice_routes.HTTPException) as exc:
                await asyncio.wait_for(first, 2)
            assert exc.value.status_code == 499
            next_task = asyncio.create_task(voice_routes._execute(Request(False), 'stt', second))
            await asyncio.sleep(0.15)
            assert not second_entered.is_set()
            release.set()
            assert await asyncio.wait_for(next_task, 2) == 'done'
        finally:
            release.set()

    asyncio.run(scenario())


def test_silence_skips_whisper(monkeypatch):
    replace_transcription(monkeypatch, lambda *args, **kwargs: pytest.fail('unexpected process'))
    assert voice.transcribe(wav()) == ''


@pytest.mark.parametrize(
    ('output', 'expected'),
    [
        ('[MUSIK] [MUSIK]', ''),
        ('[Music]\n[BLANK_AUDIO]', ''),
        ('[silence] [STILLE]', ''),
        ('Notiz Musikunterricht am Freitag.', 'Notiz Musikunterricht am Freitag.'),
        ('[MUSIK] Notiz Musikunterricht', '[MUSIK] Notiz Musikunterricht'),
        ('(Musik) *Applaus*', ''),
        ('♪ Musik ♪', ''),
        # Invented subtitle credits for noise are dropped; real sentences with the same words stay.
        ('Untertitel der Amara.org-Community', ''),
        ('Untertitelung aufgrund der Amara.org-Community', ''),
        ('Untertitel im Auftrag des ZDF für funk, 2017', ''),
        ('Untertitel von Stephanie Geiges', ''),
        ('Vielen Dank fürs Zuschauen!', ''),
        ('Copyright WDR 2021', ''),
        ('Thanks for watching.', ''),
        ('Such mir die Untertitel von dem Film.', 'Such mir die Untertitel von dem Film.'),
        ('Danke fürs Zuschauen beim Konzert, sag das Anna.', 'Danke fürs Zuschauen beim Konzert, sag das Anna.'),
        ('Vielen Dank.', 'Vielen Dank.'),
    ],
)
def test_only_known_annotation_outputs_are_empty(monkeypatch, tmp_path, output, expected):
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    monkeypatch.setattr(voice, 'status', lambda: {'stt': True, 'tts': True})
    replace_transcription(monkeypatch, lambda *args, **kwargs: output.encode())
    assert voice.transcribe(wav(signal=True)) == expected


def test_cancel_stops_real_piper_and_removes_audio(monkeypatch, tmp_path):
    import threading

    if not voice.status()['tts']:
        pytest.skip('local Piper assets are not installed')
    monkeypatch.setattr(voice, 'require_demo_environment', lambda: tmp_path)
    cancel = threading.Event()
    original = subprocess.Popen
    processes = []

    def start(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        cancel.set()
        return process

    monkeypatch.setattr(voice.subprocess, 'Popen', start)
    with pytest.raises(voice.VoiceError, match='gestoppt'):
        voice.synthesize('Ein synthetischer Test.', cancel=cancel)
    assert processes and processes[0].poll() is not None
    assert_no_audio_files(tmp_path)


def test_disconnect_watcher_is_cleaned_after_success_and_request_cancellation(monkeypatch):
    import asyncio
    import threading

    from myai.app import voice_routes

    async def scenario():
        monkeypatch.setattr(voice_routes, '_speech', asyncio.Semaphore(1))
        stopped = asyncio.Event()

        class Request:
            async def receive(self):
                try:
                    await asyncio.Future()
                finally:
                    stopped.set()

        def immediate(*, cancel):
            return 'ok'

        assert await voice_routes._execute(Request(), 'tts', immediate) == 'ok'
        assert stopped.is_set()
        stopped.clear()
        started, release, cancelled = threading.Event(), threading.Event(), threading.Event()

        def slow(*, cancel):
            started.set()
            release.wait(3)
            if cancel.is_set():
                cancelled.set()

        running = asyncio.create_task(voice_routes._execute(Request(), 'tts', slow))
        try:
            while not started.is_set():
                await asyncio.sleep(0.01)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            assert stopped.is_set()
            assert voice_routes._speech.locked()
            release.set()
            for _ in range(100):
                if cancelled.is_set() and not voice_routes._speech.locked():
                    break
                await asyncio.sleep(0.01)
            assert cancelled.is_set() and not voice_routes._speech.locked()
        finally:
            release.set()

    asyncio.run(scenario())


@pytest.mark.parametrize('android', [False, True])
def test_recognition_does_not_wait_behind_the_voice_on_the_desktop(monkeypatch, android):
    import asyncio
    import threading

    from myai.app import voice_routes

    if android:
        monkeypatch.setenv('MYAI_RUNTIME', 'android')
    else:
        monkeypatch.delenv('MYAI_RUNTIME', raising=False)

    async def scenario():
        monkeypatch.setattr(voice_routes, '_recognition', asyncio.Semaphore(1))
        monkeypatch.setattr(voice_routes, '_speech', asyncio.Semaphore(1))
        speaking, release, heard = threading.Event(), threading.Event(), threading.Event()

        def synthesize(*, cancel):
            speaking.set()
            release.wait(3)
            return b'RIFF'

        def transcribe(*, cancel):
            heard.set()
            return 'Stopp'

        class Request:
            async def receive(self):
                await asyncio.Future()

        voice_task = asyncio.create_task(voice_routes._execute(Request(), 'tts', synthesize))
        try:
            while not speaking.is_set():
                await asyncio.sleep(0.01)
            recognition = asyncio.create_task(voice_routes._execute(Request(), 'stt', transcribe))
            await asyncio.sleep(0.2)
            # Desktop: the interruption is recognized while the sentence is still prepared.
            # Android: one shared slot until the S21 shows both at once are fine.
            assert heard.is_set() is not android
            release.set()
            assert await asyncio.wait_for(recognition, 3) == 'Stopp'
            assert await asyncio.wait_for(voice_task, 3) == b'RIFF'
        finally:
            release.set()

    asyncio.run(scenario())
