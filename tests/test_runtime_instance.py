from pathlib import Path
import os
import subprocess
import sys

import pytest
from myai.app import runtime_instance


def test_second_server_cannot_open_live_data_folder_and_exit_releases_it(tmp_path):
    code = "from myai.app.runtime_instance import acquire;import sys;acquire(sys.argv[1]);print('ready',flush=True);input()"
    process = subprocess.Popen(
        [sys.executable, '-c', code, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline().strip() == 'ready'
        with pytest.raises(RuntimeError, match='andere'):
            runtime_instance.acquire(tmp_path)
    finally:
        process.communicate('\n', timeout=5)
        process.stdout.close()
    try:
        runtime_instance.acquire(tmp_path)
        lock = tmp_path / '.myai-runtime.lock'
        assert lock.is_file()
        if os.name == 'posix':
            assert lock.stat().st_mode & 0o777 == 0o600
    finally:
        runtime_instance.close()
    assert lock.exists()


def test_same_process_cannot_acquire_twice_and_close_releases(tmp_path):
    try:
        runtime_instance.acquire(tmp_path)
        with pytest.raises(RuntimeError):
            runtime_instance.acquire(tmp_path)
    finally:
        runtime_instance.close()
    try:
        runtime_instance.acquire(tmp_path)
    finally:
        runtime_instance.close()


def test_interactive_start_takes_over_from_a_background_process(tmp_path):
    program = '''
import asyncio
from pathlib import Path
import sys
from myai.app import background_once, runtime_instance

async def mail(_):
    print('ready', flush=True)
    try:
        await asyncio.Future()
    finally:
        print('yielded', flush=True)

directory = Path(sys.argv[1])
background_once._process_due_mail = mail
with runtime_instance.foreground_gate(directory):
    runtime_instance.acquire(directory)
try:
    asyncio.run(background_once._mail_until_foreground(directory, lambda _: True))
finally:
    runtime_instance.close()
'''
    root = Path(__file__).resolve().parents[1]
    with subprocess.Popen(
        [sys.executable, '-B', '-c', program, str(tmp_path)],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as worker:
        try:
            assert worker.stdout.readline().strip() == 'ready'
            with runtime_instance.foreground_start(tmp_path, timeout=5):
                runtime_instance.acquire(tmp_path)
                try:
                    with pytest.raises(runtime_instance.ProfileBusyError):
                        with runtime_instance.foreground_gate(tmp_path):
                            pytest.fail('a second timer must wait for the app to close')
                finally:
                    runtime_instance.close()
            output, errors = worker.communicate(timeout=5)
            assert worker.returncode == 0, errors
            assert output.strip() == 'yielded'
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)


def test_lock_file_symlink_is_rejected_without_changing_target(tmp_path):
    target = tmp_path / 'target'
    target.write_text('unchanged')
    lock = tmp_path / '.myai-runtime.lock'
    try:
        lock.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('Symlinks unavailable on this system')
    with pytest.raises(RuntimeError):
        runtime_instance.acquire(tmp_path)
    assert target.read_text() == 'unchanged'


@pytest.mark.skipif(os.name != 'posix', reason='POSIX hard-link and mode check')
def test_hard_link_is_rejected_before_changing_target_permissions(tmp_path):
    target = tmp_path / 'target'
    target.write_text('unchanged')
    target.chmod(0o644)
    os.link(target, tmp_path / '.myai-runtime.lock')
    with pytest.raises(RuntimeError):
        runtime_instance.acquire(tmp_path)
    assert target.stat().st_mode & 0o777 == 0o644


def test_open_failure_does_not_leave_a_lock(tmp_path):
    missing = tmp_path / 'missing'
    with pytest.raises(RuntimeError):
        runtime_instance.acquire(missing)
    missing.mkdir()
    try:
        runtime_instance.acquire(missing)
    finally:
        runtime_instance.close()


@pytest.mark.skipif(os.name != 'posix', reason='POSIX descriptor cleanup')
def test_interrupt_is_preserved_and_descriptor_closed(monkeypatch, tmp_path):
    closed = []
    original_close = os.close

    def interrupt(*_):
        raise KeyboardInterrupt

    def close(descriptor):
        closed.append(descriptor)
        original_close(descriptor)

    monkeypatch.setattr(runtime_instance.fcntl, 'flock', interrupt)
    monkeypatch.setattr(runtime_instance.os, 'close', close)
    with pytest.raises(KeyboardInterrupt):
        runtime_instance.acquire(tmp_path)
    assert len(closed) == 1
    with pytest.raises(OSError):
        os.fstat(closed[0])
