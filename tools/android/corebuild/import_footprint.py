#!/usr/bin/env python3
"""Measure native imports on desktop in a fresh, synthetic MyAI process.

Imports and synthetic checks do not verify Android, actual requests or optional
features. The probe never connects to network or starts child processes inside
its worker; no application state or real user data are used.
"""

import argparse
from contextlib import redirect_stdout
import hashlib
import importlib.machinery
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT
MARKER = '.myai-import-footprint-synthetic-v1'


def block(event, args):
    if event in {
        'socket.connect',
        'socket.sendto',
        'socket.sendmsg',
        'socket.getaddrinfo',
        'socket.gethostbyname',
        'socket.gethostbyaddr',
        'socket.bind',
        'subprocess.Popen',
        'os.system',
        'os.posix_spawn',
        'os.posix_spawnp',
        'os.spawn',
        'os.exec',
        'os.fork',
        'os.forkpty',
    }:
        raise PermissionError('Synthetic worker: network and subprocesses disabled')


def extensions():
    """Inspect actual native extension loaders, independent of filename suffixes."""
    found = {}
    for name, module in list(sys.modules.items()):
        spec = getattr(module, '__spec__', None)
        if not spec or not isinstance(spec.loader, importlib.machinery.ExtensionFileLoader):
            continue
        path = Path(spec.origin) if isinstance(spec.origin, str) else None
        if not path or not path.is_file():
            continue
        found[name] = {'file': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    return found


def worker(scratch, app):
    scratch, app = Path(scratch).resolve(strict=True), Path(app).resolve(strict=True)
    if app != APP.resolve() or not scratch.is_dir() or (scratch / MARKER).is_symlink():
        raise ValueError('Invalid synthetic worker paths')
    if {p.name for p in scratch.iterdir()} != {MARKER} or not (scratch / MARKER).is_file():
        raise ValueError('Worker directory must be new and marked')
    if os.environ.get('ODYSSEUS_DATA_DIR') != str(scratch) or os.environ.get('DATABASE_URL') != 'sqlite:///' + str(
        scratch / 'app.db'
    ):
        raise ValueError('Worker data path must be synthetic')
    if any(n in sys.modules for n in ('myai.engine.constants', 'myai.base.database', 'myai.assistant')):
        raise ValueError('Product modules were already imported')
    sys.addaudithook(block)
    import socket

    def connect_probe():
        with socket.socket() as sock:
            sock.connect(('192.0.2.1', 443))

    for action in (
        lambda: socket.getaddrinfo('synthetic.invalid', 443),
        connect_probe,
        lambda: subprocess.run(['/bin/true']),
    ):
        try:
            action()
        except PermissionError:
            pass
        else:
            raise RuntimeError('Network/subprocess guard did not block action')
    sys.path.insert(0, str(app))
    baseline = extensions()
    stages = {}

    def stage(label, function):
        before = extensions()
        function()
        after = extensions()
        stages[label] = {'status': 'passed', 'new_extensions': {k: v for k, v in after.items() if k not in before}}

    def memory():
        from myai.engine.memory import MemoryManager

        manager = MemoryManager(str(scratch))
        manager.save([manager.add_entry('Synthetic only', owner='alice')])
        assert len(manager.load(owner='alice')) == 1 and not manager.load(owner='bob')

    def database():
        from myai.base import database as store

        store.open_database(os.environ['DATABASE_URL'], data_dir=scratch)
        from myai.base.database import Session, ChatMessage, SessionLocal, DATABASE_URL

        assert DATABASE_URL == 'sqlite:///' + str(scratch / 'app.db')
        db = SessionLocal()
        try:
            db.add(
                Session(
                    id='s', owner='alice', name='Synthetic', endpoint_url='https://invalid.example', model='fixture'
                )
            )
            db.flush()
            db.add(ChatMessage(id='m', session_id='s', role='user', content='Synthetic message'))
            db.commit()
        finally:
            db.close()

    def agent_assistant():
        import myai.engine.agent_loop as loop
        import myai.assistant as assistant

        assert callable(loop.stream_agent_loop)
        assert assistant._history('alice', 's') == [{'role': 'user', 'content': 'Synthetic message'}]
        try:
            assistant._history('bob', 's')
        except Exception as exc:
            if getattr(exc, 'status_code', None) != 404:
                raise
        else:
            raise AssertionError('Owner isolation failed')

    with redirect_stdout(io.StringIO()):
        stage('memory', memory)
        stage('database', database)
        stage('agent_and_assistant', agent_assistant)
    native = extensions()
    packages = importlib.metadata.packages_distributions()
    distributions = {}
    for module in list(sys.modules):
        name = module.split('.')[0]
        for package in packages.get(name, []):
            try:
                distributions[package] = importlib.metadata.version(package)
            except importlib.metadata.PackageNotFoundError:
                pass
    return {
        'platform': {'system': platform.system(), 'machine': platform.machine(), 'python': platform.python_version()},
        'guard_verified': True,
        'baseline_extensions': baseline,
        'stages': stages,
        'all_extensions': native,
        'distributions': dict(sorted(distributions.items())),
        'all_stages_passed': True,
        'limitations': [
            'Desktop import and synthetic checks only; no Android build, device or model request.',
            'Loaded extension != proven feature behavior; not loaded != unnecessary for optional features.',
            'No cloud access, real account, private store or user server was used.',
        ],
    }


def run(python_executable, *, private_base=None):
    """Launch a single fresh interpreter; temporary data is removed on return."""
    with tempfile.TemporaryDirectory(prefix='myai-native-import-', dir=private_base) as tmp:
        scratch = Path(tmp).resolve()
        (scratch / MARKER).write_text('SYNTHETIC ONLY\n', encoding='utf-8')
        env = {
            'PATH': os.defpath,
            'LANG': 'C.UTF-8',
            'PYTHONNOUSERSITE': '1',
            'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHON_DOTENV_DISABLED': '1',
            'MYAI_SYNTHETIC_DEMO': '1',
            'ODYSSEUS_DATA_DIR': str(scratch),
            'DATABASE_URL': 'sqlite:///' + str(scratch / 'app.db'),
            'ODYSSEUS_INPROCESS_POLLERS': '0',
            'ODYSSEUS_INPROCESS_TASKS': '0',
            'ODYSSEUS_STARTUP_WARMUPS': '0',
            'ODYSSEUS_MODEL_KEEPALIVE': '0',
            'HF_HUB_OFFLINE': '1',
            'TRANSFORMERS_OFFLINE': '1',
        }
        result = subprocess.run(
            [str(python_executable), '-B', str(Path(__file__).resolve()), '--worker', str(scratch), str(APP)],
            cwd=scratch,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode:
            raise RuntimeError('Worker fehlgeschlagen: ' + result.stderr[-1200:])
        return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', type=Path, default=ROOT / '.venv/bin/python')
    parser.add_argument('--worker', nargs=2, metavar=('SCRATCH', 'APP'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(*args.worker), ensure_ascii=False))
    else:
        print(json.dumps(run(args.python), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
