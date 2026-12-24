"""Own one local Windows speech process with cancellable, framed pipe I/O."""

from concurrent.futures import Future
from contextlib import suppress
import struct
import subprocess
import threading
import time

from myai.app.voice_process import voice_execution
from myai.app.voice_process import windows_voice_environment


class WindowsVoiceWorker:
    def __init__(self, command, *, cwd=None, response_limit, failure, idle_seconds=120):
        self.command = command
        self.cwd = cwd
        self.response_limit = response_limit
        self.failure = failure
        self.idle_seconds = idle_seconds
        self.lock = threading.Lock()
        self.process = None
        self.idle = None

    def _stop_locked(self):
        if self.idle is not None:
            self.idle.cancel()
            self.idle = None
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait()
        return process

    @staticmethod
    def _close_pipes(process):
        if process is not None:
            with suppress(OSError):
                process.stdin.close()
            process.stdout.close()

    def close(self):
        with self.lock:
            self._close_pipes(self._stop_locked())

    def _release_when_idle(self):
        with self.lock:
            if self.idle is threading.current_thread():
                self._close_pipes(self._stop_locked())

    def _exchange(self, process, packet, result):
        try:
            process.stdin.write(packet)
            process.stdin.flush()
            header = process.stdout.read(4)
            if len(header) != 4:
                raise OSError('Incomplete speech reply')
            (size,) = struct.unpack('!I', header)
            if size > self.response_limit:
                raise OSError('Speech reply too large')
            data = process.stdout.read(size)
            if len(data) != size:
                raise OSError('Incomplete speech reply')
            result.set_result(data)
        except Exception as exc:
            result.set_exception(exc)

    def request(self, packet, cancel):
        from myai.app.voice import VoiceError

        with self.lock:
            if cancel is not None and cancel.is_set():
                raise VoiceError('Sprachverarbeitung wurde gestoppt.')
            if self.idle is not None:
                self.idle.cancel()
                self.idle = None
            io_thread = None
            try:
                if self.process is None or self.process.poll() is not None:
                    self._close_pipes(self._stop_locked())
                    command = self.command()
                    with voice_execution():
                        self.process = subprocess.Popen(
                            command,
                            executable=command[0],
                            cwd=self.cwd,
                            env=windows_voice_environment(),
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW,
                        )
                # A Windows pipe can block in a write until the model loads.
                # Terminating the actual interpreter unblocks the exchange.
                result = Future()
                io_thread = threading.Thread(target=self._exchange, args=(self.process, packet, result), daemon=True)
                io_thread.start()
                deadline = time.monotonic() + 90
                while True:
                    if cancel is not None and cancel.is_set():
                        raise VoiceError('Sprachverarbeitung wurde gestoppt.')
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise VoiceError('Lokale Sprachverarbeitung dauerte zu lange.')
                    try:
                        data = result.result(timeout=min(0.05, remaining))
                    except TimeoutError:
                        continue
                    if cancel is not None and cancel.is_set():
                        raise VoiceError('Sprachverarbeitung wurde gestoppt.')
                    break
            except BaseException as exc:
                process = self._stop_locked()
                if io_thread is not None and io_thread.ident is not None:
                    io_thread.join()
                self._close_pipes(process)
                if isinstance(exc, OSError):
                    raise VoiceError(self.failure) from None
                raise
            io_thread.join()
            self.idle = threading.Timer(self.idle_seconds, self._release_when_idle)
            self.idle.daemon = True
            self.idle.start()
            return data
