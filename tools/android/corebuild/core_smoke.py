#!/usr/bin/env python3
"""Synthetic staged smoke test of the existing MyAI Python core.

This runs in a fresh temporary directory and a separate Python process. Android
embedding must provide an actual executable Python and extracted public assets;
a desktop pass is not an Android or phone acceptance test.
"""

import argparse
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_APP = ROOT
DEFAULT_PARENT = ROOT / '.work' / 'android-core-smoke'
MARKER = '.myai-android-core-synthetic-v1'
SOURCE_FILES = (
    'myai/engine/memory.py',
    'myai/engine/agent_loop.py',
    'myai/engine/llm_core.py',
    'myai/base/database.py',
    'myai/assistant.py',
    'myai/product_profile.py',
    'myai/app/product_profile.json',
    'myai/service_info.py',
    'myai/app/service_info.json',
    'myai/web/index.html',
)


def _block_network(event, args):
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
        'os.spawn',
    }:
        raise PermissionError('Synthetic core smoke: network and subprocesses disabled')


def _source_hashes(app):
    result = {}
    for relative in SOURCE_FILES:
        path = app / relative
        try:
            result[relative] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        except (FileNotFoundError, OSError):
            result[relative] = {'missing': True}
    return result


def _worker(scratch, app):
    scratch = Path(scratch).resolve(strict=True)
    app = Path(app).resolve(strict=True)
    if (
        (scratch / MARKER).is_symlink()
        or not (scratch / MARKER).is_file()
        or {path.name for path in scratch.iterdir()} != {MARKER}
    ):
        raise ValueError('Worker requires a fresh marked synthetic directory')
    if os.environ.get('ODYSSEUS_DATA_DIR') != str(scratch) or os.environ.get('DATABASE_URL') != 'sqlite:///' + str(
        scratch / 'app.db'
    ):
        raise ValueError('Worker paths must point to its synthetic directory')
    if any(name in sys.modules for name in ('myai.engine.constants', 'myai.base.database', 'myai.assistant')):
        raise ValueError('Worker requires a fresh interpreter without cached product data modules')
    sys.addaudithook(_block_network)
    import socket

    try:
        socket.getaddrinfo('synthetic.invalid', 443)
    except PermissionError:
        blocked = True
    else:
        raise RuntimeError('Synthetic network guard did not block DNS')
    try:
        with socket.socket() as probe:
            probe.connect(('192.0.2.1', 443))
    except PermissionError:
        pass
    else:
        raise RuntimeError('Synthetic network guard did not block sockets')
    sys.path.insert(0, str(app))
    report = {
        'platform': {
            'system': platform.system(),
            'machine': platform.machine(),
            'python': platform.python_version(),
            'android_api': getattr(sys, 'getandroidapilevel', lambda: None)(),
        },
        'network_guard_verified': blocked,
        'sources': _source_hashes(app),
        'stages': {},
        'limitations': [
            'Synthetic data only; no actual model request or server was started.',
            'A Python subprocess and extracted public bundle assets must be available.',
            'A desktop result does not verify Android or Galaxy S21 hardware.',
        ],
    }

    def stage(name, function):
        try:
            details = function()
            report['stages'][name] = {'status': 'passed', **details}
        except Exception as exc:
            report['stages'][name] = {'status': 'failed', 'error_type': type(exc).__name__, 'error': str(exc)[:600]}

    def memory():
        from myai.engine.memory import MemoryManager

        manager = MemoryManager(str(scratch))
        rows = [
            manager.add_entry('Synthetic alpha fact', owner='alice'),
            manager.add_entry('Synthetic beta fact', owner='bob'),
        ]
        manager.save(rows)
        a, b = manager.load(owner='alice'), manager.load(owner='bob')
        if [x['text'] for x in a] != ['Synthetic alpha fact'] or [x['text'] for x in b] != ['Synthetic beta fact']:
            raise AssertionError('Owner filtering failed')
        return {'owner_filter_verified': True}

    def database():
        import sqlite3

        with sqlite3.connect(scratch / 'stdlib.sqlite') as con:
            if con.execute('select 2 + 2').fetchone()[0] != 4:
                raise AssertionError('sqlite failed')
        from myai.base import database as store

        store.open_database(os.environ['DATABASE_URL'], data_dir=scratch)
        from myai.base.database import Session, ChatMessage, SessionLocal, DATABASE_URL

        if DATABASE_URL != 'sqlite:///' + str(scratch / 'app.db'):
            raise AssertionError('Unexpected canonical database path')
        db = SessionLocal()
        try:
            db.add_all(
                [
                    Session(
                        id='session-a',
                        owner='alice',
                        name='Synthetic A',
                        endpoint_url='https://invalid.example',
                        model='fixture',
                    ),
                    Session(
                        id='session-b',
                        owner='bob',
                        name='Synthetic B',
                        endpoint_url='https://invalid.example',
                        model='fixture',
                    ),
                ]
            )
            db.flush()
            db.add_all(
                [
                    ChatMessage(id='a-user', session_id='session-a', role='user', content='Synthetic question'),
                    ChatMessage(id='a-reply', session_id='session-a', role='assistant', content='Synthetic answer'),
                    ChatMessage(id='b-user', session_id='session-b', role='user', content='Synthetic foreign'),
                ]
            )
            db.commit()
            own = (
                db.query(ChatMessage)
                .join(Session, ChatMessage.session_id == Session.id)
                .filter(Session.owner == 'alice')
                .all()
            )
            if {x.id for x in own} != {'a-user', 'a-reply'}:
                raise AssertionError('Owner-scoped chat rows failed')
        finally:
            db.close()
        return {'sqlite_verified': True, 'canonical_owner_filter_verified': True}

    def chat_import():
        import myai.engine.agent_loop as loop
        import myai.assistant as assistant

        if not callable(loop.stream_agent_loop):
            raise AssertionError('Existing agent loop unavailable')
        history = assistant._history('alice', 'session-a')
        if {row['content'] for row in history} != {'Synthetic question', 'Synthetic answer'}:
            raise AssertionError('Canonical conversation not readable')
        try:
            assistant._history('bob', 'session-a')
        except Exception as exc:
            if getattr(exc, 'status_code', None) != 404:
                raise
        else:
            raise AssertionError('Cross-owner chat history exposed')
        return {
            'agent_loop_imported': True,
            'canonical_history_and_owner_verified': True,
            'synthetic_stream_tested': False,
        }

    with redirect_stdout(io.StringIO()):
        stage('memory', memory)
        stage('database', database)
        stage('chat_import', chat_import)
    report['android_runtime_verified'] = bool(
        report['platform']['android_api'] is not None
        and all(x['status'] == 'passed' for x in report['stages'].values())
    )
    report['all_stages_passed'] = all(x['status'] == 'passed' for x in report['stages'].values())
    return report


def run(private_base, app_path=DEFAULT_APP, *, python_executable=None):
    """Run only in a new temporary child of an explicitly supplied private base.

    Embedded Android may not expose a standalone interpreter: in that case the
    subprocess launch is reported as unavailable, never as an Android pass.
    """
    base = Path(private_base).resolve(strict=True)
    app = Path(app_path).resolve(strict=True)
    if not base.is_dir() or not app.is_dir():
        raise ValueError('Both supplied paths must be directories')
    executable = str(python_executable or sys.executable)
    with tempfile.TemporaryDirectory(prefix='myai-synthetic-', dir=base) as tmp:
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
        try:
            result = subprocess.run(
                [executable, str(Path(__file__).resolve()), '--worker', str(scratch), str(app)],
                env=env,
                cwd=scratch,
                text=True,
                capture_output=True,
                timeout=90,
                check=False,
            )
            if result.returncode:
                raise RuntimeError('Worker exited %s: %s' % (result.returncode, result.stderr[-1000:]))
            return json.loads(result.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError, RuntimeError) as exc:
            return {
                'all_stages_passed': False,
                'android_runtime_verified': False,
                'worker_error': '%s: %s' % (type(exc).__name__, str(exc)[:1000]),
                'platform': {'system': platform.system(), 'machine': platform.machine()},
                'limitations': ['Worker did not complete; Android embedding requires an executable Python subprocess.'],
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--private-base', type=Path, default=DEFAULT_PARENT)
    parser.add_argument('--app-path', type=Path, default=DEFAULT_APP)
    parser.add_argument('--worker', nargs=2, metavar=('SCRATCH', 'APP'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        try:
            print(json.dumps(_worker(*args.worker), ensure_ascii=False))
            return 0
        except Exception as exc:
            print('Synthetic worker failed: %s' % exc, file=sys.stderr)
            return 1
    if args.private_base == DEFAULT_PARENT:
        DEFAULT_PARENT.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = run(args.private_base, args.app_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get('all_stages_passed') else 1


if __name__ == '__main__':
    raise SystemExit(main())
