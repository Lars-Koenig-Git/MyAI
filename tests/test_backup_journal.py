import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from myai.app import backup_journal as journal


def setup_store(root):
    db = sqlite3.connect(root / 'app.db')
    db.execute('create table facts (value text)')
    db.execute("insert into facts values ('before')")
    db.commit()
    db.close()
    (root / 'memory.json').write_text('before')


def value(root):
    db = sqlite3.connect(root / 'app.db')
    try:
        return db.execute('select value from facts').fetchall()
    finally:
        db.close()


def mutate(root):
    db = sqlite3.connect(root / 'app.db')
    db.execute("update facts set value = 'after'")
    db.commit()
    db.close()
    (root / 'memory.json').write_text('after')
    (root / 'new.txt').write_text('new')


def test_success_and_normal_error_restore_db_and_files(tmp_path):
    setup_store(tmp_path)
    with pytest.raises(RuntimeError):
        with journal.transaction(tmp_path, ['memory.json', 'new.txt']):
            mutate(tmp_path)
            raise RuntimeError('synthetic failure')
    assert value(tmp_path) == [('before',)]
    assert (tmp_path / 'memory.json').read_text() == 'before'
    assert not (tmp_path / 'new.txt').exists()
    assert not list((tmp_path / journal.DIRECTORY).iterdir())
    with journal.transaction(tmp_path, ['memory.json', 'new.txt']):
        mutate(tmp_path)
    assert value(tmp_path) == [('after',)]
    assert (tmp_path / 'new.txt').read_text() == 'new'
    assert not list((tmp_path / journal.DIRECTORY).iterdir())


@pytest.mark.parametrize('stage', ['database', 'files', 'committed'])
def test_real_process_exit_recovered_before_app_import(tmp_path, stage):
    setup_store(tmp_path)
    code = '''
import os, sqlite3, sys
from pathlib import Path
from myai.app import backup_journal as j
root=Path(sys.argv[1]);stage=sys.argv[2]
if stage=='committed':
 original=j._mark
 def mark(path,name):
  original(path,name)
  if name=='COMMITTED':
   os._exit(17)
 j._mark=mark
with j.transaction(root,['memory.json','new.txt']):
 db=sqlite3.connect(root/'app.db')
 db.execute("update facts set value='after'");db.commit();db.close()
 if stage=='database':os._exit(17)
 (root/'memory.json').write_text('after');(root/'new.txt').write_text('new')
 if stage=='files':os._exit(17)
'''
    result = subprocess.run(
        [sys.executable, '-c', code, str(tmp_path), stage], cwd=Path(__file__).resolve().parents[1], timeout=10
    )
    assert result.returncode == 17
    journal.recover_pending_restores(tmp_path)
    journal.recover_pending_restores(tmp_path)
    if stage == 'committed':
        assert value(tmp_path) == [('after',)] and (tmp_path / 'memory.json').read_text() == 'after'
    else:
        assert value(tmp_path) == [('before',)] and (tmp_path / 'memory.json').read_text() == 'before'
        assert not (tmp_path / 'new.txt').exists()
    assert not list((tmp_path / journal.DIRECTORY).iterdir())


def test_invalid_path_symlink_and_unfinished_journal_fail_closed(tmp_path):
    setup_store(tmp_path)
    for path in ('../outside', 'app.db', 'app.db-wal'):
        with pytest.raises(journal.JournalError):
            with journal.transaction(tmp_path, [path]):
                pytest.fail('invalid target admitted')
    (tmp_path / 'link').symlink_to(tmp_path / 'memory.json')
    with pytest.raises(journal.JournalError):
        with journal.transaction(tmp_path, ['link']):
            pytest.fail('symlink admitted')
    base = tmp_path / journal.DIRECTORY
    bad = base / 'tx-bad'
    bad.mkdir()
    (bad / 'PREPARED').write_text('1')
    (bad / 'plan.json').write_text('{}')
    with pytest.raises(journal.JournalError):
        journal.recover_pending_restores(tmp_path)
    assert value(tmp_path) == [('before',)]


def test_commit_marker_sync_failure_never_starts_rollback(tmp_path, monkeypatch):
    setup_store(tmp_path)
    original = journal._mark

    def mark(directory, name):
        original(directory, name)
        if name == 'COMMITTED':
            raise OSError('synthetic post-commit sync failure')

    monkeypatch.setattr(journal, '_mark', mark)
    with pytest.raises(OSError):
        with journal.transaction(tmp_path, ['memory.json', 'new.txt']):
            mutate(tmp_path)
    assert value(tmp_path) == [('after',)]
    journal.recover_pending_restores(tmp_path)
    assert value(tmp_path) == [('after',)] and (tmp_path / 'new.txt').read_text() == 'new'


def test_interrupted_cleanup_is_safe_to_repeat_without_plan(tmp_path, monkeypatch):
    setup_store(tmp_path)
    original = journal.shutil.rmtree

    def partially_remove(directory):
        (directory / 'plan.json').unlink(missing_ok=True)
        (directory / 'PREPARED').unlink(missing_ok=True)
        raise OSError('synthetic cleanup interruption')

    monkeypatch.setattr(journal.shutil, 'rmtree', partially_remove)
    with pytest.raises(OSError):
        with journal.transaction(tmp_path, ['memory.json', 'new.txt']):
            mutate(tmp_path)
    monkeypatch.setattr(journal.shutil, 'rmtree', original)
    journal.recover_pending_restores(tmp_path)
    assert value(tmp_path) == [('after',)]
    assert not list((tmp_path / journal.DIRECTORY).iterdir())
