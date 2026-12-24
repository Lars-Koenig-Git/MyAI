"""Local model sessions must start with native ORT telemetry disabled."""

import io
from pathlib import Path
import runpy
import sys
from types import ModuleType

import test_assistant_credentials  # isolated synthetic paths


def test_piper_worker_disables_native_telemetry_before_loading_voice(monkeypatch):
    events = []
    ort = ModuleType('onnxruntime')
    ort.disable_telemetry_events = lambda: events.append('disabled')
    piper = ModuleType('piper')

    class Voice:
        @classmethod
        def load(cls, path):
            assert events == ['disabled']
            events.append('voice')
            return cls()

    piper.PiperVoice = Voice
    monkeypatch.setitem(sys.modules, 'onnxruntime', ort)
    monkeypatch.setitem(sys.modules, 'piper', piper)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', ['piper_worker.py', '--serve'])
    monkeypatch.setattr(sys, 'stdin', type('Input', (), {'buffer': io.BytesIO()})())
    runpy.run_path(str(Path(__file__).resolve().parents[1] / 'myai/app/piper_worker.py'))
    assert events == ['disabled', 'voice']


def test_memory_recall_disables_native_telemetry_before_loading_model(monkeypatch):
    from myai import memory_recall

    events = []
    ort = ModuleType('onnxruntime')
    ort.disable_telemetry_events = lambda: events.append('disabled')

    class Options:
        pass

    class Session:
        def __init__(self, path, options, providers):
            assert events == ['disabled'] and providers == ['CPUExecutionProvider']
            events.append('model')

        def get_inputs(self):
            return []

    ort.SessionOptions, ort.InferenceSession = Options, Session
    tokenizers = ModuleType('tokenizers')

    class Tokenizer:
        @staticmethod
        def from_file(path):
            return Tokenizer()

        def enable_truncation(self, limit):
            pass

        def token_to_id(self, token):
            return 0

        def enable_padding(self, **kwargs):
            pass

    tokenizers.Tokenizer = Tokenizer
    monkeypatch.setitem(sys.modules, 'onnxruntime', ort)
    monkeypatch.setitem(sys.modules, 'tokenizers', tokenizers)
    memory_recall._Encoder()
    assert events == ['disabled', 'model']
