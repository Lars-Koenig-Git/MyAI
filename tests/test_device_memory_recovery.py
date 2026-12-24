import threading
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import test_assistant_credentials  # establishes the repository's Odysseus import path
import myai.base.secret_storage as secrets
from myai.app import device_memory_recovery as recovery


class Manager:
    def __init__(self, path):
        self.memory_file = str(path)
        self.transaction = threading.RLock()


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets, "_fernet", Fernet(Fernet.generate_key()))
    engine = create_engine("sqlite:///:memory:")
    sessions = sessionmaker(bind=engine, autoflush=False)
    memory = tmp_path / "memory.json"
    memory.write_bytes(b'[{"id":"m1","owner":"alice","text":"old"}]')
    manager = Manager(memory)
    yield sessions, manager, engine
    engine.dispose()


def stage(profile, after):
    sessions, manager, _engine = profile
    before = recovery.read_memory_bytes(manager)
    with sessions.begin() as db:
        recovery.stage_memory_sync(db, manager, before, after)
    return before


def test_restart_finishes_committed_intent_before_json_write(profile):
    sessions, manager, _engine = profile
    before = recovery.read_memory_bytes(manager)
    after = b'[{"id":"m1","owner":"alice","text":"synced","extra":{"v":2}}]'

    # The enclosing DB transaction commits the intent alongside the baseline.
    with sessions.begin() as db:
        recovery.stage_memory_sync(db, manager, before, after)
    assert recovery.pending_memory_sync(sessions)
    assert Path(manager.memory_file).read_bytes() == before

    assert recovery.finish_memory_sync(sessions, manager)
    assert Path(manager.memory_file).read_bytes() == after
    assert not recovery.pending_memory_sync(sessions)


def test_restart_cleans_intent_after_json_replace_before_cleanup(profile):
    sessions, manager, _engine = profile
    before = recovery.read_memory_bytes(manager)
    after = b'[{"id":"m1","owner":"alice","text":"already replaced"}]'
    stage(profile, after)

    # Simulate process death after the atomic replace but before row deletion.
    Path(manager.memory_file).write_bytes(after)
    assert recovery.pending_memory_sync(sessions)
    assert recovery.finish_memory_sync(sessions, manager)
    assert Path(manager.memory_file).read_bytes() == after
    assert not recovery.pending_memory_sync(sessions)
    assert before != after


def test_write_error_keeps_intent_for_next_startup(profile, monkeypatch):
    sessions, manager, _engine = profile
    after = b'[{"id":"m1","owner":"alice","text":"retry"}]'
    before = stage(profile, after)

    def fail_write(_path, _payload):
        raise OSError("synthetic interrupted write")

    with monkeypatch.context() as patcher:
        patcher.setattr(recovery, "atomic_write_bytes", fail_write)
        with pytest.raises(recovery.MemorySyncRecoveryError, match="finish writing"):
            recovery.finish_memory_sync(sessions, manager)
        assert Path(manager.memory_file).read_bytes() == before
        assert recovery.pending_memory_sync(sessions)

    assert recovery.finish_memory_sync(sessions, manager)
    assert Path(manager.memory_file).read_bytes() == after
    assert not recovery.pending_memory_sync(sessions)


def test_conflict_is_fail_closed_and_leaves_file_and_intent(profile):
    sessions, manager, _engine = profile
    after = b'[{"id":"m1","owner":"alice","text":"sync result"}]'
    stage(profile, after)
    intervening = b'[{"id":"m1","owner":"alice","text":"independent edit"}]'
    Path(manager.memory_file).write_bytes(intervening)

    with pytest.raises(recovery.MemorySyncRecoveryError, match="left it untouched"):
        recovery.finish_memory_sync(sessions, manager)
    assert Path(manager.memory_file).read_bytes() == intervening
    assert recovery.pending_memory_sync(sessions)


def test_strict_reader_rejects_corrupt_memory_instead_of_treating_it_as_empty(profile):
    _sessions, manager, _engine = profile
    original = Path(manager.memory_file).read_bytes()
    for invalid in (b"", b"not json", b"{}", b"[{\"id\":1,\"id\":2}]", b"[NaN]"):
        Path(manager.memory_file).write_bytes(invalid)
        with pytest.raises(recovery.MemorySyncRecoveryError):
            recovery.read_memory_bytes(manager)
    Path(manager.memory_file).write_bytes(original)


def test_stage_rejects_changed_file_and_oversized_snapshots(profile):
    sessions, manager, _engine = profile
    changed = b'[{"id":"m1","owner":"alice","text":"changed"}]'
    Path(manager.memory_file).write_bytes(changed)
    with sessions.begin() as db, pytest.raises(recovery.MemorySyncRecoveryError, match="changed before"):
        recovery.stage_memory_sync(db, manager, b'[]', b'[]')
    assert not recovery.pending_memory_sync(sessions)
    with pytest.raises(recovery.MemorySyncRecoveryError, match="size limit"):
        recovery.read_memory_bytes(manager, max_bytes=1)


def test_pending_check_handles_pre_feature_database(profile):
    sessions, _manager, _engine = profile
    assert recovery.pending_memory_sync(sessions) is False


def test_startup_replays_preference_intent_without_replacing_other_file(profile):
    sessions, manager, _engine = profile
    prefs = Path(manager.memory_file).with_name('user_prefs.json')
    memory_after = b'[{"id":"m1","owner":"alice","text":"synced"}]'
    prefs_after = b'{"_users":{"alice":{"myai_memory_threshold":0.72}}}'
    with sessions.begin() as db:
        recovery.stage_memory_sync(db, manager, recovery.read_memory_bytes(manager), memory_after)
        recovery.stage_preference_sync(db, prefs, recovery.read_preferences_bytes(prefs), prefs_after)
    assert not prefs.exists()
    assert recovery.pending_preference_sync(sessions)
    assert recovery.finish_preference_sync(sessions, prefs)
    assert prefs.read_bytes() == prefs_after
    assert not recovery.pending_preference_sync(sessions)
    assert recovery.pending_memory_sync(sessions)
    assert recovery.finish_memory_sync(sessions, manager)
