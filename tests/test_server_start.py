"""P06: one start function puts MyAI's start steps in order; importing the server does nothing.

All data here is synthetic: a fresh MyAI folder per test with a small SQLite table and test files.
"""

import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from myai.app import backup_journal, configuration, device_wipe, runtime_instance

ROOT = Path(__file__).resolve().parents[1]


def profile(tmp_path, port=19861):
    data = tmp_path / 'data'
    env = configuration.local_environment(data, port)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return data, env


def run(code, env, *args, timeout=90):
    return subprocess.run(
        [sys.executable, '-c', code, *map(str, args)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def facts(data):
    with sqlite3.connect(data / 'app.db') as db:
        return db.execute('select value from facts').fetchall()


def tables(data):
    with sqlite3.connect(data / 'app.db') as db:
        return {row[0] for row in db.execute("select name from sqlite_master where type = 'table'")}


def store(data):
    with sqlite3.connect(data / 'app.db') as db:
        db.execute('create table facts (value text)')
        db.execute("insert into facts values ('before')")
    (data / 'memory.json').write_text('before')


def test_importing_the_server_locks_deletes_and_opens_nothing(tmp_path):
    data, env = profile(tmp_path)
    leftover = data / configuration.PRIVATE_TEMP / 'leftover-key'
    leftover.parent.mkdir(exist_ok=True)
    leftover.write_text('synthetic')
    (data / device_wipe.MARKER).write_text('1')
    store(data)
    database = (data / 'app.db').read_bytes()
    before = sorted(path.name for path in data.iterdir())
    code = '''
import os, sys
from pathlib import Path
import myai.app.server
from myai.app import runtime_instance
# No lock: this process can take the profile lock itself (flock refuses a second holder, also in one process).
os.close(runtime_instance._lock(Path(sys.argv[1]) / runtime_instance.RUNTIME_LOCK))
assert 'myai.app.application' not in sys.modules, 'the application was built'
assert 'myai.base.database' not in sys.modules or not sys.modules['myai.base.database'].database_open()
from myai.app import brain_database
assert brain_database.engine_options() is None
print('nothing done')
'''
    result = run(code, env, data)
    assert result.returncode == 0, result.stderr[-3000:]
    assert 'nothing done' in result.stdout
    assert leftover.read_text() == 'synthetic'
    assert (data / device_wipe.MARKER).is_file()
    assert (data / 'app.db').read_bytes() == database
    assert sorted(path.name for path in data.iterdir() if path.name != runtime_instance.RUNTIME_LOCK) == before
    # Not even the MyAI environment is checked: a plain import works anywhere.
    bare = {'PATH': env['PATH'], 'PYTHONDONTWRITEBYTECODE': '1'}
    if 'SYSTEMROOT' in os.environ:  # Windows opens no socket without it
        bare['SYSTEMROOT'] = os.environ['SYSTEMROOT']
    result = run('import myai.app.server', bare)
    assert result.returncode == 0, result.stderr[-3000:]


def test_start_runs_the_steps_in_their_order_once(tmp_path, monkeypatch):
    from myai.app import server

    (tmp_path / 'app.db').write_bytes(b'')
    order = []

    def step(name, result=None):
        def record(*args, **kwargs):
            order.append(name)
            return result

        return record

    monkeypatch.setattr(server, '_started', False)
    monkeypatch.setattr(server, 'require_demo_environment', step('environment', tmp_path))
    for name, label in (
        ('acquire', 'lock'),
        ('clear_private_temp', 'temporary files'),
        ('finish_device_wipe', 'deletion'),
        ('prepare', 'unlock'),
        ('recover_pending_restores', 'restore'),
        ('verify_files', 'files'),
        ('upgrade_media', 'media'),
        ('install_demo_guard', 'guard'),
        ('open_database', 'database'),
        ('_finish_device_syncs', 'device syncs'),
    ):
        monkeypatch.setattr(server, name, step(label))
    monkeypatch.setattr(server, 'journal_opener', lambda: None)
    assert server.start() == (tmp_path, None)
    assert order == [
        'environment',
        'lock',
        'temporary files',
        'deletion',
        'unlock',
        'restore',
        'files',
        'media',
        'guard',
        'database',
        'device syncs',
    ]
    with pytest.raises(RuntimeError, match='schon gestartet'):
        server.start()
    assert len(order) == 11


def interrupt_restore(data):
    """A real restore that ends with the process after the database was changed (as a crash would)."""
    code = '''
import os, sqlite3, sys
from pathlib import Path
from myai.app import backup_journal
root = Path(sys.argv[1])
with backup_journal.transaction(root, ['memory.json']):
    with sqlite3.connect(root / 'app.db') as db:
        db.execute("update facts set value = 'after'")
    (root / 'memory.json').write_text('after')
    os._exit(17)
'''
    assert run(code, {'PATH': '/usr/bin:/bin'}, data).returncode == 17
    assert facts(data) == [('after',)]


def test_an_interrupted_restore_is_rolled_back_before_the_database_opens(tmp_path):
    data, env = profile(tmp_path)
    store(data)
    interrupt_restore(data)
    code = '''
import sqlite3, sys
from pathlib import Path
from myai.app import server
data = Path(sys.argv[1])
real = server.open_database

def opening():
    with sqlite3.connect(data / 'app.db') as db:
        print('seen at opening:', db.execute('select value from facts').fetchall())
    print('memory at opening:', (data / 'memory.json').read_text())
    return real()

server.open_database = opening
server.start()
'''
    result = run(code, env, data)
    assert result.returncode == 0, result.stderr[-3000:]
    assert "seen at opening: [('before',)]" in result.stdout
    assert 'memory at opening: before' in result.stdout
    assert not list((data / backup_journal.DIRECTORY).iterdir())
    assert facts(data) == [('before',)] and 'sessions' in tables(data)


def test_a_corrupt_restore_journal_stops_the_pc_start_before_any_data_is_read(tmp_path):
    data, env = profile(tmp_path, 19862)
    store(data)
    interrupt_restore(data)
    plan = next((data / backup_journal.DIRECTORY).iterdir()) / 'plan.json'
    plan.write_text('{}')
    database = (data / 'app.db').read_bytes()
    # The PC launcher's command (myai/app/launcher.py run_server).
    command = [sys.executable, '-B', '-m', 'uvicorn', '--factory', 'myai.app.server:create_app', '--port', '19862']
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode != 0
    assert 'Das Wiederherstellungsjournal ist beschädigt; Appstart angehalten.' in result.stderr
    assert 'Application startup complete' not in result.stderr
    assert (data / 'app.db').read_bytes() == database
    assert tables(data) == {'facts'} and facts(data) == [('after',)]
    assert (data / 'memory.json').read_text() == 'after'


def test_the_windows_server_starts_myai_through_the_factory(monkeypatch):
    """Windows builds the event loop first, then uvicorn calls the start function once while loading."""
    import asyncio

    from myai.app import windows_server

    seen = []

    class Server:
        def __init__(self, config):
            seen.append(config)

        async def serve(self):
            seen.append('served')

    monkeypatch.setattr(windows_server.uvicorn, 'Server', Server)
    monkeypatch.setenv('APP_PORT', '19863')
    monkeypatch.delenv(windows_server.LAUNCHER_HANDLE_ENV, raising=False)
    asyncio.run(windows_server.serve())
    config, served = seen
    assert served == 'served'
    assert config.app == 'myai.app.server:create_app' and config.factory is True
